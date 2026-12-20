"""媒体资产的 PostgreSQL 耐久仓库。

资产以 SHA-256 去重，消息只保存附件到资产的不可覆盖映射。分析任务通过
租约和随机 claim_id 原子领取；完成后原子发布自动收集的表情包。所有
SQL 都使用参数化查询。
"""

from __future__ import annotations

import json
import uuid
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import asyncpg

LEASE_MINUTES = 15
MAX_ATTEMPTS = 3
MAX_BACKOFF_SECONDS = 300
MAX_STICKER_NAME_LENGTH = 32


@asynccontextmanager
async def _connection(db: asyncpg.Pool | asyncpg.Connection):
    """允许传入连接池或已有连接，避免嵌套事务时额外获取连接。"""
    if hasattr(db, "acquire"):
        async with db.acquire() as conn:
            yield conn
    else:
        yield db


def _load_analysis(value: Any) -> dict:
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        try:
            decoded = json.loads(value)
        except (TypeError, ValueError):
            return {}
        return decoded if isinstance(decoded, dict) else {}
    return {}


def _string_list(value: Any) -> list[str]:
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, (list, tuple)):
        return []
    result: list[str] = []
    for item in value:
        if not isinstance(item, str):
            continue
        text = item.strip()
        if text and text not in result:
            result.append(text)
    return result


def _sticker_tags_and_description(analysis: dict) -> tuple[list[str], str]:
    """从视觉摘要与可能用途生成可展示的标签和使用说明。"""
    visual = analysis.get("visual_summary")
    if not visual and isinstance(analysis.get("visual"), dict):
        visual_obj = analysis["visual"]
        visual = visual_obj.get("summary") or visual_obj.get("description")
    visual = str(visual).strip() if visual else ""
    uses = _string_list(analysis.get("possible_uses"))

    raw_tags: list[str] = []
    raw_tags.extend(_string_list(analysis.get("tags")))
    if isinstance(analysis.get("visual"), dict):
        raw_tags.extend(_string_list(analysis["visual"].get("tags")))

    tags: list[str] = []
    for tag in raw_tags + uses + ([visual] if visual else []):
        if tag not in tags:
            tags.append(tag)

    parts: list[str] = []
    if visual:
        parts.append(visual)
    if uses:
        parts.append("可能用途：" + "；".join(uses))
    description = "\n".join(parts) if parts else "自动收集的表情包"
    return tags, description


def _note_fields(row: asyncpg.Record) -> dict:
    analysis = _load_analysis(row["analysis"])
    frame_count = row["frame_count"] or 0
    kind = "animation" if frame_count > 1 else "image"
    return {
        "attachment_index": row["attachment_index"],
        "asset_sha256": row["asset_sha256"],
        "sticker_id": row["sticker_id"],
        "kind": kind,
        "mime": row["mime"],
        "analysis_status": row["status"],
        "analysis_version": row["analysis_version"],
        "visual_summary": analysis.get("visual_summary"),
        "initial_meaning": analysis.get("initial_meaning"),
        "possible_uses": _string_list(analysis.get("possible_uses")),
        "ocr": analysis.get("ocr"),
        "uncertainty": analysis.get("uncertainty"),
        "duration_ms": row["duration_ms"],
    }


async def register_asset(
    pool: asyncpg.Pool,
    *,
    message_id: int,
    attachment_index: int,
    sha256: str,
    path: str,
) -> dict:
    """登记资产并绑定消息附件；同一附件索引首次映射后永不覆盖。"""
    select_mapping = """
        SELECT mm.message_id, mm.attachment_index, mm.asset_sha256,
               ma.path, ma.status, ma.analysis_version,
               mm.summary_processed_version
          FROM message_media mm
          JOIN media_assets ma ON ma.sha256 = mm.asset_sha256
         WHERE mm.message_id = $1 AND mm.attachment_index = $2
    """
    async with _connection(pool) as conn, conn.transaction():
        await conn.fetchval(
            "SELECT id FROM messages WHERE id = $1 FOR UPDATE",
            message_id,
        )
        row = await conn.fetchrow(
            select_mapping,
            message_id,
            attachment_index,
        )
        if row is None:
            await conn.execute(
                """
                INSERT INTO media_assets (sha256, path)
                VALUES ($1, $2)
                ON CONFLICT (sha256) DO NOTHING
                """,
                sha256,
                path,
            )
            await conn.execute(
                """
                INSERT INTO message_media (
                    message_id, attachment_index, asset_sha256
                )
                VALUES ($1, $2, $3)
                ON CONFLICT (message_id, attachment_index) DO NOTHING
                """,
                message_id,
                attachment_index,
                sha256,
            )
            row = await conn.fetchrow(
                select_mapping,
                message_id,
                attachment_index,
            )
    result = dict(row)
    result["sha256"] = result["asset_sha256"]
    return result


async def get_asset(pool: asyncpg.Pool, sha256: str) -> dict | None:
    async with _connection(pool) as conn:
        row = await conn.fetchrow(
            "SELECT * FROM media_assets WHERE sha256 = $1", sha256
        )
    return dict(row) if row is not None else None


async def claim_asset(pool: asyncpg.Pool, *, sha256: str | None = None) -> dict | None:
    """原子领取到期资产；失败、待处理或租约过期的处理中任务可领取。"""
    claim_id = uuid.uuid4().hex
    async with _connection(pool) as conn, conn.transaction():
        await conn.execute(
            """
            UPDATE media_assets
               SET status = 'failed',
                   claim_id = NULL,
                   lease_until = NULL,
                   retry_at = NULL,
                   updated_at = now()
             WHERE status = 'processing'
               AND lease_until IS NOT NULL
               AND lease_until < now()
               AND attempts >= $1
            """,
            MAX_ATTEMPTS,
        )
        row = await conn.fetchrow(
            """
            WITH candidate AS (
                SELECT sha256
                  FROM media_assets
                 WHERE attempts < $3
                   AND (
                        (status IN ('pending', 'failed')
                         AND (retry_at IS NULL OR retry_at <= now()))
                        OR (status = 'processing'
                            AND lease_until IS NOT NULL
                            AND lease_until < now())
                   )
                   AND ($1::text IS NULL OR sha256 = $1)
                   AND EXISTS (
                       SELECT 1
                         FROM message_media mm
                        WHERE mm.asset_sha256 = media_assets.sha256
                   )
                 ORDER BY created_at ASC, sha256 ASC
                 FOR UPDATE SKIP LOCKED
                 LIMIT 1
            )
            UPDATE media_assets ma
               SET status = 'processing',
                   claim_id = $2,
                   attempts = ma.attempts + 1,
                   lease_until = now() + ($4 * interval '1 minute'),
                   retry_at = NULL,
                   error = NULL,
                   updated_at = now()
              FROM candidate c
             WHERE ma.sha256 = c.sha256
            RETURNING ma.*
            """,
            sha256,
            claim_id,
            MAX_ATTEMPTS,
            LEASE_MINUTES,
        )
    return dict(row) if row is not None else None


def _sticker_name_candidates(analysis: dict, sha256: str) -> list[str]:
    raw_name = analysis.get("name")
    base_name = (
        raw_name.strip()[:MAX_STICKER_NAME_LENGTH].strip()
        if isinstance(raw_name, str)
        else ""
    )
    if not base_name:
        base_name = f"collected_{sha256[:12]}"
    candidates = [base_name]
    for length in (8, 12, 16):
        suffix = sha256[:length]
        max_base = max(1, MAX_STICKER_NAME_LENGTH - len(suffix) - 1)
        candidate = f"{base_name[:max_base]}_{suffix}"
        if candidate not in candidates:
            candidates.append(candidate)
    return candidates


async def _publish_collected_sticker(
    conn: asyncpg.Connection, *, sha256: str, path: str, analysis: dict
) -> int | None:
    """发布收集表情包；已有同 SHA 记录（尤其 manual）保持不动。"""
    existing = await conn.fetchval("SELECT id FROM stickers WHERE sha256 = $1", sha256)
    if existing is not None:
        return int(existing)

    tags, description = _sticker_tags_and_description(analysis)
    for name in _sticker_name_candidates(analysis, sha256):
        sticker_id = await conn.fetchval(
            """
            INSERT INTO stickers (sha256, path, name, tags, description, source)
            VALUES ($1, $2, $3, $4, $5, 'collected')
            ON CONFLICT DO NOTHING
            RETURNING id
            """,
            sha256,
            path,
            name,
            tags,
            description,
        )
        if sticker_id is not None:
            return int(sticker_id)
        existing = await conn.fetchval(
            "SELECT id FROM stickers WHERE sha256 = $1", sha256
        )
        if existing is not None:
            return int(existing)
    return None


async def complete_asset(  # noqa: PLR0913
    pool: asyncpg.Pool,
    *,
    sha256: str,
    claim_id: str,
    mime: str,
    width: int,
    height: int,
    frame_count: int,
    duration_ms: int,
    analysis: dict,
) -> bool:
    """校验领取所有权，完成分析并原子发布符合条件的收集表情包。"""
    analysis = _load_analysis(analysis)
    async with _connection(pool) as conn, conn.transaction():
        row = await conn.fetchrow(
            """
            SELECT path, status, claim_id
              FROM media_assets
             WHERE sha256 = $1
             FOR UPDATE
            """,
            sha256,
        )
        if row is None or row["status"] != "processing" or row["claim_id"] != claim_id:
            return False

        await conn.execute(
            """
            UPDATE media_assets
               SET mime = $2,
                   width = $3,
                   height = $4,
                   frame_count = $5,
                   duration_ms = $6,
                   analysis = $7::jsonb,
                   status = 'completed',
                   analysis_version = 1,
                   lease_until = NULL,
                   claim_id = NULL,
                   retry_at = NULL,
                   error = NULL,
                   updated_at = now()
             WHERE sha256 = $1
            """,
            sha256,
            mime,
            width,
            height,
            frame_count,
            duration_ms,
            analysis,
        )

        if analysis.get("is_sticker") is True and analysis.get("reusable") is True:
            has_group_observation = await conn.fetchval(
                """
                SELECT EXISTS (
                    SELECT 1
                      FROM message_media mm
                      JOIN messages m ON m.id = mm.message_id
                     WHERE mm.asset_sha256 = $1
                       AND m.group_id IS NOT NULL
                )
                """,
                sha256,
            )
            if has_group_observation:
                await _publish_collected_sticker(
                    conn,
                    sha256=sha256,
                    path=row["path"],
                    analysis=analysis,
                )
    return True


async def fail_asset(
    pool: asyncpg.Pool, *, sha256: str, claim_id: str, error: str
) -> bool:
    """校验领取所有权后记录失败；最多三次尝试并带有限退避。"""
    async with _connection(pool) as conn, conn.transaction():
        row = await conn.fetchrow(
            """
            SELECT status, claim_id, attempts
              FROM media_assets
             WHERE sha256 = $1
             FOR UPDATE
            """,
            sha256,
        )
        if row is None or row["status"] != "processing" or row["claim_id"] != claim_id:
            return False

        attempts = int(row["attempts"])
        if attempts >= MAX_ATTEMPTS:
            await conn.execute(
                """
                UPDATE media_assets
                   SET status = 'failed',
                       error = $2,
                       lease_until = NULL,
                       claim_id = NULL,
                       retry_at = NULL,
                       updated_at = now()
                 WHERE sha256 = $1
                """,
                sha256,
                error,
            )
        else:
            backoff = min(MAX_BACKOFF_SECONDS, 30 * (2 ** max(0, attempts - 1)))
            await conn.execute(
                """
                UPDATE media_assets
                   SET status = 'failed',
                       error = $2,
                       lease_until = NULL,
                       claim_id = NULL,
                       retry_at = now() + ($3 * interval '1 second'),
                       updated_at = now()
                 WHERE sha256 = $1
                """,
                sha256,
                error,
                backoff,
            )
    return True


async def message_media_notes(
    conn_or_pool: asyncpg.Pool | asyncpg.Connection,
    message_ids: list[int],
) -> dict[int, list[dict]]:
    """返回指定消息的附件说明；不含路径或 URL，pending/failed 同样可见。"""
    notes: dict[int, list[dict]] = {int(mid): [] for mid in message_ids}
    if not message_ids:
        return notes

    async with _connection(conn_or_pool) as conn:
        rows = await conn.fetch(
            """
            SELECT mm.message_id, mm.attachment_index, mm.asset_sha256,
                   ma.mime, ma.frame_count, ma.duration_ms, ma.analysis,
                   ma.status, ma.analysis_version,
                   s.id AS sticker_id
              FROM message_media mm
              JOIN media_assets ma ON ma.sha256 = mm.asset_sha256
              LEFT JOIN stickers s ON s.sha256 = mm.asset_sha256
             WHERE mm.message_id = ANY($1::bigint[])
             ORDER BY mm.message_id ASC, mm.attachment_index ASC
            """,
            [int(mid) for mid in message_ids],
        )
    for row in rows:
        notes[int(row["message_id"])].append(_note_fields(row))
    return notes


async def late_media_notes(
    conn_or_pool: asyncpg.Pool | asyncpg.Connection,
    group_id: str,
    through: int,
    limit: int = 30,
) -> list[dict]:
    """返回群内消息 ID 不超过 through、资产已完成但摘要版本落后的附件。"""
    if limit <= 0:
        return []
    async with _connection(conn_or_pool) as conn:
        rows = await conn.fetch(
            """
            SELECT m.id AS message_id,
                   m.sender_id,
                   m.content,
                   COALESCE(m.observed_at, m.created_at) AS observed_at,
                   mm.attachment_index, mm.asset_sha256,
                   ma.mime, ma.frame_count, ma.duration_ms, ma.analysis,
                   ma.status, ma.analysis_version,
                   s.id AS sticker_id
              FROM message_media mm
              JOIN messages m ON m.id = mm.message_id
              JOIN media_assets ma ON ma.sha256 = mm.asset_sha256
              LEFT JOIN stickers s ON s.sha256 = mm.asset_sha256
             WHERE m.group_id = $1
               AND m.id <= $2
               AND ma.status = 'completed'
               AND mm.summary_processed_version < ma.analysis_version
             ORDER BY m.id ASC, mm.attachment_index ASC
             LIMIT $3
            """,
            group_id,
            int(through),
            int(limit),
        )
    result: list[dict] = []
    for row in rows:
        item = {
            "message_id": int(row["message_id"]),
            "sender_id": row["sender_id"],
            "content": row["content"],
            "observed_at": row["observed_at"],
        }
        item.update(_note_fields(row))
        result.append(item)
    return result


async def mark_media_summarized(
    conn: asyncpg.Pool | asyncpg.Connection,
    observations: list[tuple[int, int, int]],
) -> int:
    """仅把选中的消息附件推进到对应的已完成分析版本。"""
    if not observations:
        return 0
    updated = 0
    async with _connection(conn) as active:
        for message_id, attachment_index, analysis_version in observations:
            found = await active.fetchval(
                """
                UPDATE message_media mm
                   SET summary_processed_version = $3
                 WHERE mm.message_id = $1
                   AND mm.attachment_index = $2
                   AND mm.summary_processed_version < $3
                   AND EXISTS (
                       SELECT 1
                         FROM media_assets ma
                        WHERE ma.sha256 = mm.asset_sha256
                          AND ma.status = 'completed'
                          AND ma.analysis_version = $3
                   )
                RETURNING 1
                """,
                int(message_id),
                int(attachment_index),
                int(analysis_version),
            )
            if found is not None:
                updated += 1
    return updated
