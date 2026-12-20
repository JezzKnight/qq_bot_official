"""群摘要压缩：轮次触发 + advisory lock + 幂等写入。

只负责"什么时候压、压哪些、怎么写"，摘要文本由调用方注入：
- 生产：plugins 层用模型生成（memory_compress.py）
- 测试：传一个假实现即可，不需要真的调模型
"""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from . import media_repository
from .memory_config import get_memory_config
from .token_est import estimate_tokens

if TYPE_CHECKING:
    from .memory_config import MemoryConfig
    from .pg_repo import PgRepository
    from .profiles import JointSummary

SummaryFn = Callable[[str | None, list[dict]], Awaitable[str]]
JointSummaryFn = Callable[["SummaryBatch"], Awaitable["JointSummary | None"]]

_LOCK_NAMESPACE = "memory_compress"
_IDENTITY_TAG = re.compile(r"<user identity[^>]*/>\s*")
_REBUILD_LIMIT = 300  # 全量重建时回看的最多消息数，避免无界扫描

_MEDIA_SUMMARY_LIMIT = 400
_MEDIA_OCR_LIMIT = 300
_MEDIA_USE_LIMIT = 60
_MEDIA_USES_LIMIT = 5
_MEDIA_CONTENT_LIMIT = 500


def _bounded_text(value: object, limit: int) -> str:
    text = str(value or "").strip()
    if len(text) > limit:
        return text[:limit] + "…"
    return text


def _compact_media_note(note: dict) -> dict:
    """压缩单条附件说明，只保留理解语境所需字段，隐藏存储信息。"""
    uses = [
        _bounded_text(use, _MEDIA_USE_LIMIT)
        for use in note.get("possible_uses") or []
        if str(use).strip()
    ][:_MEDIA_USES_LIMIT]
    return {
        "attachment_index": note.get("attachment_index"),
        "kind": note.get("kind"),
        "analysis_status": note.get("analysis_status"),
        "visual_summary": _bounded_text(
            note.get("visual_summary"), _MEDIA_SUMMARY_LIMIT
        ),
        "initial_meaning": _bounded_text(
            note.get("initial_meaning"), _MEDIA_SUMMARY_LIMIT
        ),
        "possible_uses": uses,
        "ocr": _bounded_text(note.get("ocr"), _MEDIA_OCR_LIMIT),
        "uncertainty": _bounded_text(note.get("uncertainty"), _MEDIA_OCR_LIMIT),
    }


def _completed_media_observation(
    message_id: int, note: dict
) -> tuple[int, int, int] | None:
    """仅已完成的分析笔记可推进摘要处理版本。"""
    if note.get("analysis_status") != "completed":
        return None
    index = note.get("attachment_index")
    version = note.get("analysis_version")
    if index is None or version is None:
        return None
    try:
        return int(message_id), int(index), int(version)
    except (TypeError, ValueError):
        return None


def _late_media_payload(rows: list[dict], supplied: set[tuple[int, int]]) -> list[dict]:
    result = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        message_id = row.get("message_id")
        index = row.get("attachment_index")
        if (
            message_id is not None
            and index is not None
            and (int(message_id), int(index)) in supplied
        ):
            continue
        sender_id = row.get("sender_id")
        text = _IDENTITY_TAG.sub(
            "", row.get("content") or row.get("text") or "", count=1
        )
        result.append(
            {
                "message_id": message_id,
                "sender_id": str(sender_id) if sender_id else None,
                "time": row.get("observed_at") or row.get("time"),
                "text": _bounded_text(text, _MEDIA_CONTENT_LIMIT),
                **_compact_media_note(row),
            }
        )
    return result


@dataclass(frozen=True)
class CompressOutcome:
    covers_from: int
    covers_to: int
    messages: int
    tokens: int
    rebuilt: bool = False
    profile_updates: int = 0
    rejected_profile_updates: int = 0


@dataclass(frozen=True)
class SummaryBatch:
    group_id: str
    batch_id: str
    previous: str | None
    previous_covers_to: int
    covers_from: int
    covers_to: int
    profile_after: int
    rebuilt: bool
    messages: list[dict]
    existing: list[dict]
    late_media: list[dict] = field(default_factory=list)
    media_notes: dict[int, list[dict]] = field(default_factory=dict)

    def as_payload(self) -> dict:
        participants: dict[str, dict] = {}
        messages = []
        supplied_media: set[tuple[int, int]] = set()
        aliases = {
            row["external_id"]: f"m{row['id']}"
            for row in self.messages
            if row.get("external_id")
        }
        for row in self.messages:
            uid = "self" if row["role"] == "assistant" else row.get("sender_id")
            kind = (
                "self"
                if row["role"] == "assistant"
                else row.get("speaker_kind", "unknown")
            )
            if uid:
                participants[str(uid)] = {
                    "id": str(uid),
                    "name": row.get("sender_name")
                    or ("大肥鱼" if uid == "self" else "群成员"),
                    "kind": kind,
                }
            row_notes = self.media_notes.get(row["id"])
            if row_notes is None:
                row_notes = row.get("media_notes") or []
            media_notes = []
            for note in row_notes:
                if not isinstance(note, dict):
                    continue
                media_notes.append(_compact_media_note(note))
                index = note.get("attachment_index")
                if index is not None:
                    supplied_media.add((int(row["id"]), int(index)))
            messages.append(
                {
                    "id": f"m{row['id']}",
                    "sender_id": str(uid) if uid else None,
                    "time": row.get("observed_at") or row.get("created_at"),
                    "text": _IDENTITY_TAG.sub("", row.get("content") or "", count=1),
                    "mentions": row.get("mentions"),
                    "reply_to": aliases.get(row.get("reply_to")),
                    "media": [
                        item["type"]
                        for item in row.get("images") or []
                        if isinstance(item, dict) and isinstance(item.get("type"), str)
                    ],
                    "media_notes": media_notes,
                    "profile_evidence_eligible": (
                        row["id"] > self.profile_after
                        and row["role"] == "user"
                        and kind == "human"
                    ),
                }
            )
        profiles: dict[str, list[dict]] = {}
        for row in self.existing:
            items = profiles.setdefault(str(row["user_id"]), [])
            if len(items) >= get_memory_config().profiles.summary_profile_limit:
                continue
            item = {
                key: row.get(key)
                for key in (
                    "category",
                    "key",
                    "value",
                    "origin",
                    "status",
                    "group_id",
                    "support_count",
                    "independent_batch_count",
                    "last_evidence_at",
                )
            }
            item["attribute_id"] = row["id"]
            items.append(item)
        return {
            "batch": {
                "id": self.batch_id,
                "group_id": self.group_id,
                "covers_from": self.covers_from,
                "covers_to": self.covers_to,
                "profile_new_after": self.profile_after,
                "mode": "rebuild" if self.rebuilt else "incremental",
            },
            "previous_summary": {
                "text": self.previous,
                "covers_to": self.previous_covers_to,
            },
            "participants": list(participants.values()),
            "previous_profiles": profiles,
            "messages": messages,
            "late_media": _late_media_payload(self.late_media, supplied_media),
        }


def format_transcript(messages: list[dict]) -> str:
    """把消息转成「发言人: 内容」的纯文本；去掉身份标签，节省 token。"""
    lines: list[str] = []
    for msg in messages:
        content = _IDENTITY_TAG.sub("", msg.get("content") or "").strip()
        if not content:
            continue
        if msg["role"] == "assistant":
            lines.append(f"bot: {content}")
        elif msg["role"] == "user":
            lines.append(f"{msg.get('sender_name') or '某成员'}: {content}")
    return "\n".join(lines)


async def compress_if_needed(
    repo: PgRepository,
    *,
    group_id: str,
    config: MemoryConfig,
    summarize: SummaryFn | None = None,
    summarize_joint: JointSummaryFn | None = None,
) -> CompressOutcome | None:
    """按轮次触发压缩；未达阈值/无待压内容/拿不到锁时返回 None。"""
    last_covered = await repo.latest_covers_to(group_id)
    pending_turns = await repo.count_user_messages_since(group_id, last_covered)
    if pending_turns < config.compression.trigger_turns:
        return None

    # 窗口内保持原文；窗口边界在锁内再校验一次
    cutoff = await repo.cutoff_for_window(
        group_id, config.short_term.conversation_window
    )
    if cutoff <= last_covered:
        return None

    async with repo.pool.acquire() as conn:
        locked = await conn.fetchval(
            "SELECT pg_try_advisory_lock(hashtext($1::text), hashtext($2::text))",
            _LOCK_NAMESPACE,
            str(group_id),
        )
        if not locked:
            return None
        try:
            return await _compress_locked(
                repo,
                group_id=group_id,
                cutoff=cutoff,
                config=config,
                summarize=summarize,
                summarize_joint=summarize_joint,
            )
        finally:
            await conn.fetchval(
                "SELECT pg_advisory_unlock(hashtext($1::text), hashtext($2::text))",
                _LOCK_NAMESPACE,
                str(group_id),
            )


async def _compress_locked(  # noqa: PLR0913 -- 摘要模型入口和覆盖窗口各自独立
    repo: PgRepository,
    *,
    group_id: str,
    cutoff: int,
    config: MemoryConfig,
    summarize: SummaryFn | None,
    summarize_joint: JointSummaryFn | None,
) -> CompressOutcome | None:
    """持锁后的实际压缩：重读游标 → 取批次 → 摘要 → 幂等写入。"""
    last_covered = await repo.latest_covers_to(group_id)
    if cutoff <= last_covered:
        return None

    rebuilt = False
    summary_count = await repo.count_summaries(group_id)
    if summary_count >= config.compression.full_rebuild_every:
        # 全量重建：用最近若干原文重写，抵消多次增量累积的损耗
        messages = await repo.group_messages_for_rebuild(
            group_id, cutoff, _REBUILD_LIMIT
        )
        previous = None
        rebuilt = True
    else:
        messages = await repo.group_messages_between(group_id, last_covered, cutoff)
        previous = await repo.latest_summary(group_id)

    if not messages:
        return None

    if summarize_joint is not None:
        return await _compress_joint(
            repo,
            group_id=group_id,
            cutoff=cutoff,
            last_covered=last_covered,
            messages=messages,
            previous=previous,
            rebuilt=rebuilt,
            summarize=summarize_joint,
        )
    if summarize is None:
        msg = "未配置群摘要模型"
        raise ValueError(msg)
    raw = await summarize(previous, messages)
    content = raw.strip()
    if not content:
        return None

    covers_from = 1 if rebuilt else messages[0]["id"]
    covers_to = messages[-1]["id"]
    times = await repo.message_time_range(group_id, covers_from, covers_to)
    await repo.insert_summary(
        group_id=group_id,
        content=content,
        covers_from=covers_from,
        covers_to=covers_to,
        covers_from_at=times[0] if times else None,
        covers_to_at=times[1] if times else None,
    )
    return CompressOutcome(
        covers_from=covers_from,
        covers_to=messages[-1]["id"],
        messages=len(messages),
        tokens=estimate_tokens(content),
        rebuilt=rebuilt,
    )


async def _compress_joint(  # noqa: PLR0913 -- 摘要与画像有各自覆盖范围
    repo: PgRepository,
    *,
    group_id: str,
    cutoff: int,
    last_covered: int,
    messages: list[dict],
    previous: str | None,
    rebuilt: bool,
    summarize: JointSummaryFn,
) -> CompressOutcome | None:
    profile_after = await repo.profile_progress(group_id)
    # 重建可能只回看最后 300 条，但画像进度不能越过未读取的新消息。
    if rebuilt or profile_after < last_covered:
        new_rows = await repo.group_messages_between(group_id, profile_after, cutoff)
        combined = {row["id"]: row for row in (*messages, *new_rows)}
        messages = sorted(combined.values(), key=lambda row: row["id"])
    covers_from = 1 if rebuilt else max(messages[0]["id"], last_covered + 1)
    covers_to = messages[-1]["id"]
    notes = await media_repository.message_media_notes(
        repo.pool, [int(row["id"]) for row in messages]
    )
    supplied_media = {
        (int(message_id), int(note["attachment_index"]))
        for message_id, items in notes.items()
        for note in items
        if note.get("attachment_index") is not None
    }
    late_rows = await media_repository.late_media_notes(
        repo.pool, group_id, last_covered, limit=30
    )
    late_media = [
        row
        for row in late_rows
        if (int(row["message_id"]), int(row["attachment_index"])) not in supplied_media
    ]
    observations: dict[tuple[int, int], int] = {}
    for message_id, items in notes.items():
        for note in items:
            observation = _completed_media_observation(int(message_id), note)
            if observation is not None:
                observations[(observation[0], observation[1])] = observation[2]
    for row in late_media:
        observation = _completed_media_observation(int(row["message_id"]), row)
        if observation is not None:
            observations[(observation[0], observation[1])] = observation[2]
    media_observations = [
        (message_id, index, version)
        for (message_id, index), version in sorted(observations.items())
    ]
    affected = sorted(
        {
            str(row["sender_id"])
            for row in messages
            if row["id"] > profile_after
            and row["role"] == "user"
            and row.get("speaker_kind") == "human"
            and row.get("sender_id")
        }
    )
    existing = []
    for uid in affected:
        existing.extend(
            await repo.list_profile_attributes(
                user_id=uid,
                group_id=group_id,
                include_inactive=True,
            )
        )
    batch = SummaryBatch(
        group_id=group_id,
        batch_id=f"{group_id}:{last_covered + 1}-{covers_to}",
        previous=previous,
        previous_covers_to=last_covered,
        covers_from=covers_from,
        covers_to=covers_to,
        profile_after=profile_after,
        rebuilt=rebuilt,
        messages=messages,
        existing=existing,
        late_media=late_media,
        media_notes=notes,
    )
    result = await summarize(batch)
    if result is None or not result.group_summary.strip():
        return None
    times = await repo.message_time_range(group_id, covers_from, covers_to)
    applied = await repo.commit_joint_summary(
        group_id=group_id,
        expected_summary_to=last_covered,
        profile_after=profile_after,
        covers_from=covers_from,
        covers_to=covers_to,
        result=result,
        batch_id=batch.batch_id,
        covers_from_at=times[0] if times else None,
        covers_to_at=times[1] if times else None,
        media_observations=media_observations,
    )
    if applied is None:
        return None
    return CompressOutcome(
        covers_from=covers_from,
        covers_to=covers_to,
        messages=len(messages),
        tokens=estimate_tokens(result.group_summary),
        rebuilt=rebuilt,
        profile_updates=applied,
        rejected_profile_updates=result.rejected_count,
    )
