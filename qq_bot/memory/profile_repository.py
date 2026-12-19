"""画像属性与来源证据的 PostgreSQL 持久化。调用者负责事务边界。"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from qq_bot.memory.memory_config import get_memory_config
from qq_bot.memory.profiles import observed_is_active

if TYPE_CHECKING:
    import asyncpg

    from qq_bot.memory.profiles import ProfileUpdate


async def list_attributes(
    conn: asyncpg.Connection | asyncpg.Pool,
    *,
    user_id: str,
    group_id: str | None,
    include_inactive: bool = False,
) -> list[dict[str, Any]]:
    config = get_memory_config().profiles
    rows = await conn.fetch(
        """
        SELECT a.*, coalesce(e.support_count, 0) AS support_count,
               coalesce(e.independent_batch_count, 0) AS independent_batch_count
          FROM user_profile_attributes a
          LEFT JOIN LATERAL (
            SELECT count(DISTINCT message_id) FILTER (WHERE polarity='support')
                       AS support_count,
                   count(DISTINCT batch_id) FILTER (WHERE polarity='support')
                       AS independent_batch_count
              FROM user_profile_evidence WHERE attribute_id=a.id
          ) e ON true
         WHERE a.user_id=$1 AND (a.group_id IS NULL OR a.group_id=$2)
           AND ($3::boolean OR (a.status='active' AND (a.origin<>'observed'
                OR a.last_evidence_at >= now()-make_interval(days => $4))))
         ORDER BY (a.status='active') DESC, (a.origin='explicit') DESC,
                  (a.group_id IS NOT NULL) DESC,
                  (a.last_evidence_at >= now()-make_interval(days => $5))
                      DESC NULLS LAST,
                  a.last_evidence_at DESC NULLS LAST, a.id DESC
        """,
        user_id,
        group_id,
        include_inactive,
        config.observed_stale_days,
        config.observed_deprioritize_days,
    )
    # 即使在内部回读模式，过期的观察型属性也不应作为生效画像展示。
    result = [dict(row) for row in rows]
    if include_inactive:
        from datetime import UTC, datetime, timedelta

        cutoff = datetime.now(UTC) - timedelta(days=config.observed_stale_days)
        for row in result:
            if (
                row["origin"] == "observed"
                and row["status"] == "active"
                and row["last_evidence_at"] is not None
                and row["last_evidence_at"] < cutoff
            ):
                row["status"] = "inactive"
    return result


async def lock_user(conn: asyncpg.Connection, user_id: str) -> None:
    await conn.execute(
        "SELECT pg_advisory_xact_lock(hashtext('user_profile'), hashtext($1::text))",
        user_id,
    )


async def _source_rows(
    conn: asyncpg.Connection, group_id: str | None, update: ProfileUpdate
) -> list[dict[str, Any]]:
    rows = await conn.fetch(
        """
        SELECT id, coalesce(observed_at, created_at) AS observed_at
          FROM messages
         WHERE id=ANY($1::bigint[]) AND group_id IS NOT DISTINCT FROM $2::text
           AND sender_id=$3 AND role='user' AND speaker_kind='human'
        """,
        list(update.evidence_ids),
        group_id,
        update.user_id,
    )
    return [dict(row) for row in rows] if len(rows) == len(update.evidence_ids) else []


async def _attribute_rows(
    conn: asyncpg.Connection, user_id: str, group_id: str | None, key: str
) -> list[dict[str, Any]]:
    rows = await conn.fetch(
        """
        SELECT * FROM user_profile_attributes
         WHERE user_id=$1 AND group_id IS NOT DISTINCT FROM $2::text AND key=$3
         ORDER BY id DESC FOR UPDATE
        """,
        user_id,
        group_id,
        key,
    )
    return [dict(row) for row in rows]


async def _write_evidence(  # noqa: PLR0913 -- 每条证据的归属与来源独立校验
    conn: asyncpg.Connection,
    attr_id: int,
    sources: list[dict],
    *,
    batch_id: str,
    origin: str,
    polarity: str,
) -> bool:
    changed = False
    for source in sources:
        result = await conn.execute(
            """
            INSERT INTO user_profile_evidence
                (attribute_id,message_id,batch_id,polarity,source_kind,observed_at)
            SELECT $1,$2,$3,$4,$5,$6
             WHERE NOT EXISTS (SELECT 1 FROM user_profile_evidence
                               WHERE attribute_id=$1 AND message_id=$2)
            ON CONFLICT DO NOTHING
            """,
            attr_id,
            source["id"],
            batch_id,
            polarity,
            origin,
            source["observed_at"],
        )
        changed |= result == "INSERT 0 1"
    if changed:
        await conn.execute(
            """
            UPDATE user_profile_attributes SET
                last_evidence_at=greatest(last_evidence_at,$2), updated_at=now()
             WHERE id=$1
            """,
            attr_id,
            max(s["observed_at"] for s in sources),
        )
    return changed


async def _evidence_ready(
    conn: asyncpg.Connection, attr_id: int, polarity: str
) -> bool:
    rows = await conn.fetch(
        """
        SELECT message_id, batch_id, polarity, source_kind, observed_at
          FROM user_profile_evidence WHERE attribute_id=$1 AND polarity=$2
        """,
        attr_id,
        polarity,
    )
    # 晋升和反例均要求独立的观察证据；纯函数使用 support 的统一口径。
    evidence = [dict(row) | {"polarity": "support"} for row in rows]
    config = get_memory_config().profiles
    return observed_is_active(
        evidence,
        min_messages=config.observation_min_messages,
        min_batches=config.observation_min_batches,
        min_days=config.observation_min_days,
    )


async def _activate(  # noqa: PLR0913 -- 精确更新指定作用域的同键属性
    conn: asyncpg.Connection,
    attr_id: int,
    *,
    user_id: str,
    scope: str | None,
    key: str,
    origin: str,
    previous_id: int | None,
) -> None:
    await conn.execute(
        """
        UPDATE user_profile_attributes SET status='superseded', updated_at=now()
         WHERE user_id=$1 AND group_id IS NOT DISTINCT FROM $2::text
           AND key=$3 AND status='active' AND id<>$4
        """,
        user_id,
        scope,
        key,
        attr_id,
    )
    await conn.execute(
        """
        UPDATE user_profile_attributes
           SET status='active', origin=$2, supersedes_id=coalesce(supersedes_id,$3),
               updated_at=now()
         WHERE id=$1
        """,
        attr_id,
        origin,
        previous_id,
    )


async def _apply_counterevidence(
    conn: asyncpg.Connection,
    update: ProfileUpdate,
    target: dict,
    sources: list[dict],
    batch_id: str,
) -> bool:
    if target["status"] in {"withdrawn", "superseded"}:
        return False
    changed = await _write_evidence(
        conn,
        target["id"],
        sources,
        batch_id=batch_id,
        origin=update.origin,
        polarity="contradict",
    )
    if not changed:
        return False
    if update.origin == "explicit":
        status = "withdrawn" if update.operation == "withdraw" else "inactive"
    elif target["origin"] == "observed" and await _evidence_ready(
        conn, target["id"], "contradict"
    ):
        status = "inactive"
    else:
        return True
    await conn.execute(
        "UPDATE user_profile_attributes SET status=$2, updated_at=now() WHERE id=$1",
        target["id"],
        status,
    )
    return True


async def _new_sources(
    conn: asyncpg.Connection, rows: list[dict], sources: list[dict]
) -> list[dict]:
    if not rows:
        return sources
    used = await conn.fetch(
        "SELECT DISTINCT message_id FROM user_profile_evidence "
        "WHERE attribute_id=ANY($1::bigint[])",
        [row["id"] for row in rows],
    )
    ids = {row["message_id"] for row in used}
    return [source for source in sources if source["id"] not in ids]


async def _apply_support(  # noqa: PLR0913 -- 同一属性更新需要独立的来源及作用域信息
    conn: asyncpg.Connection,
    update: ProfileUpdate,
    scope: str | None,
    rows: list[dict],
    sources: list[dict],
    *,
    batch_id: str,
) -> bool:
    active = next((row for row in rows if row["status"] == "active"), None)
    withdrawn = next((row for row in rows if row["status"] == "withdrawn"), None)
    if (
        withdrawn
        and update.origin == "observed"
        and (not active or active["id"] < withdrawn["id"])
    ):
        return False
    if withdrawn and withdrawn["last_evidence_at"] is not None:
        sources = [
            s for s in sources if s["observed_at"] > withdrawn["last_evidence_at"]
        ]
    # 同一句明确纠正可反驳旧值并支持新值，重复校验应限定到相同属性值。
    sources = await _new_sources(
        conn, [row for row in rows if row["value"] == update.value], sources
    )
    if not sources:
        return False
    matching = next(
        (
            row
            for row in rows
            if row["value"] == update.value and row["status"] in {"active", "candidate"}
        ),
        None,
    )
    if matching is None:
        attr_id = await conn.fetchval(
            """
            INSERT INTO user_profile_attributes
                (user_id,group_id,category,key,value,origin,status)
            VALUES ($1,$2,$3,$4,$5,$6,'candidate') RETURNING id
            """,
            update.user_id,
            scope,
            update.category,
            update.key,
            update.value,
            update.origin,
        )
    else:
        attr_id = matching["id"]
    changed = await _write_evidence(
        conn,
        attr_id,
        sources,
        batch_id=batch_id,
        origin=update.origin,
        polarity="support",
    )
    if not changed:
        return False
    can_promote = update.origin == "explicit" or (
        (not active or active["origin"] != "explicit")
        and await _evidence_ready(conn, attr_id, "support")
    )
    if can_promote:
        previous_id = active["id"] if active and active["id"] != attr_id else None
        await _activate(
            conn,
            attr_id,
            user_id=update.user_id,
            scope=scope,
            key=update.key,
            origin=update.origin,
            previous_id=previous_id,
        )
    return True


async def apply_update(
    conn: asyncpg.Connection,
    *,
    group_id: str | None,
    update: ProfileUpdate,
    batch_id: str,
    global_scope: bool = False,
) -> bool:
    """在已持有成员事务锁时更新属性。返回是否增加了有效证据。"""
    sources = await _source_rows(conn, group_id, update)
    if not sources:
        return False
    scope = None if global_scope else group_id
    target = None
    if update.attribute_id is not None:
        row = await conn.fetchrow(
            "SELECT * FROM user_profile_attributes WHERE id=$1 FOR UPDATE",
            update.attribute_id,
        )
        if (
            row is None
            or row["user_id"] != update.user_id
            or row["key"] != update.key
            or row["group_id"] not in (None, group_id)
        ):
            return False
        target = dict(row)
        if update.origin == "explicit":
            scope = target["group_id"]
        elif target["group_id"] != scope:
            return False  # 群内观察不能修正全局画像
    if update.operation in {"withdraw", "contradict"}:
        if target is None or (
            update.operation == "withdraw" and update.origin != "explicit"
        ):
            return False
        return await _apply_counterevidence(conn, update, target, sources, batch_id)
    rows = await _attribute_rows(conn, update.user_id, scope, update.key)
    if (
        not rows
        and scope is not None
        and target is None
        and update.origin == "explicit"
    ):
        global_rows = await _attribute_rows(conn, update.user_id, None, update.key)
        if any(
            row["status"] == "active" and row["value"] == update.value
            for row in global_rows
        ):
            scope, rows = None, global_rows
    return await _apply_support(conn, update, scope, rows, sources, batch_id=batch_id)
