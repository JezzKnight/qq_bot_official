"""迁移器与 schema 的结构性验证。"""

from __future__ import annotations

import asyncpg

from qq_bot.memory import migrate
from qq_bot.memory.dsn import database_url, parse_database_url
from qq_bot.memory.migrate import apply_migrations

EXPECTED_TABLES = {
    "users",
    "group_members",
    "user_names",
    "threads",
    "messages",
    "group_summaries",
    "memories",
    "glossary_terms",
    "stickers",
    "video_notes",
    "media_assets",
    "message_media",
    "schema_version",
    "user_profile_attributes",
    "user_profile_evidence",
    "group_profile_progress",
    "pc_devices",
    "pc_bindings",
    "pc_jobs",
}


async def test_migrations_create_all_tables(db) -> None:
    rows = await db.fetch("SELECT tablename FROM pg_tables WHERE schemaname='public'")
    assert EXPECTED_TABLES <= {r["tablename"] for r in rows}


async def test_schema_version_is_latest(db) -> None:
    assert await db.fetchval("SELECT max(version) FROM schema_version") == 18


async def test_migrations_idempotent(db) -> None:
    assert await apply_migrations(db) == 18


async def test_all_tables_and_columns_have_comments(db) -> None:
    """新增表/字段必须写注释（v004 之后的不变量）。"""
    missing_tables = await db.fetch(
        """
        SELECT c.relname FROM pg_class c
          JOIN pg_namespace n ON n.oid = c.relnamespace
         WHERE n.nspname = 'public' AND c.relkind = 'r'
           AND obj_description(c.oid) IS NULL
        """
    )
    missing_columns = await db.fetch(
        """
        SELECT c.relname, a.attname
          FROM pg_class c
          JOIN pg_namespace n ON n.oid = c.relnamespace
          JOIN pg_attribute a ON a.attrelid = c.oid
         WHERE n.nspname = 'public' AND c.relkind = 'r'
           AND a.attnum > 0 AND NOT a.attisdropped
           AND col_description(c.oid, a.attnum) IS NULL
        """
    )
    assert missing_tables == [], [r["relname"] for r in missing_tables]
    assert missing_columns == [], [dict(r) for r in missing_columns]


async def test_upgrade_from_v015_rebuilds_only_the_pc_tables(monkeypatch) -> None:
    url = parse_database_url(database_url())
    name = "qq_bot_test_upgrade"
    admin = await asyncpg.connect(url.render(database="postgres"))
    try:
        await admin.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        await admin.execute(f'CREATE DATABASE "{name}"')
        pool = await asyncpg.create_pool(
            url.render(database=name), min_size=1, max_size=1
        )
        try:
            every = migrate._migrations()
            monkeypatch.setattr(
                migrate, "_migrations", lambda: [m for m in every if m[0] <= 15]
            )
            assert await apply_migrations(pool) == 15
            await pool.execute(
                "INSERT INTO pc_devices (bot_id, user_openid, name, token_hash)"
                " VALUES ('b', 'u', 'pc', 'h')"
            )
            await pool.execute(
                "INSERT INTO pc_jobs (id, device_id, program, title, action,"
                " state, origin_msg_id) VALUES ('j', 1, 'p', 't', 'a', 'pending', 'm')"
            )
            await pool.execute(
                "INSERT INTO glossary_terms (group_id, term, term_key, definition)"
                " VALUES (1, 'x', 'x', 'y')"
            )
            monkeypatch.setattr(migrate, "_migrations", lambda: every)

            assert await apply_migrations(pool) == 18
            assert await apply_migrations(pool) == 18

            for table in ("pc_devices", "pc_bindings", "pc_jobs"):
                assert await pool.fetchval(f"SELECT count(*) FROM {table}") == 0
            assert await pool.fetchval("SELECT count(*) FROM glossary_terms") == 1
            columns = await pool.fetch(
                "SELECT table_name, column_name FROM information_schema.columns"
                " WHERE table_name IN ('pc_devices', 'pc_bindings', 'pc_jobs')"
            )
            found = {(r["table_name"], r["column_name"]) for r in columns}
            assert ("pc_bindings", "group_openid") in found
            assert ("pc_jobs", "binding_id") in found
            assert ("pc_devices", "user_openid") not in found
            assert ("pc_devices", "bot_id") not in found
            indexes = await pool.fetch(
                "SELECT indexname FROM pg_indexes WHERE tablename='pc_bindings'"
            )
            assert {
                "ux_pc_bindings_device_identity",
                "ix_pc_bindings_identity",
            } <= {r["indexname"] for r in indexes}
        finally:
            await pool.close()
    finally:
        await admin.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        await admin.close()


async def test_upgrade_from_v016_keeps_jobs(monkeypatch) -> None:
    url = parse_database_url(database_url())
    name = "qq_bot_test_upgrade_v016"
    admin = await asyncpg.connect(url.render(database="postgres"))
    try:
        await admin.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        await admin.execute(f'CREATE DATABASE "{name}"')
        pool = await asyncpg.create_pool(
            url.render(database=name), min_size=1, max_size=1
        )
        try:
            every = migrate._migrations()
            monkeypatch.setattr(
                migrate, "_migrations", lambda: [m for m in every if m[0] <= 16]
            )
            assert await apply_migrations(pool) == 16
            await pool.execute(
                "INSERT INTO pc_devices (name, token_hash) VALUES ('pc', 'h')"
            )
            await pool.execute(
                "INSERT INTO pc_bindings (device_id, bot_id, openid)"
                " VALUES (1, 'b', 'u')"
            )
            await pool.execute(
                "INSERT INTO pc_jobs (id, device_id, binding_id, program, title,"
                " action, state, summary, origin_msg_id)"
                " VALUES ('j', 1, 1, 'p', 't', 'a', 'succeeded', 'old', 'm')"
            )
            monkeypatch.setattr(migrate, "_migrations", lambda: every)

            assert await apply_migrations(pool) == 18

            row = await pool.fetchrow(
                "SELECT summary, result, unverified, reply_msg_id, reply_at,"
                " is_ai, duration_ms, usage, estimated_cost_cny, pricing_snapshot"
                " FROM pc_jobs WHERE id='j'"
            )
            assert dict(row) == {
                "summary": "old",
                "result": "",
                "unverified": False,
                "reply_msg_id": "",
                "reply_at": None,
                "is_ai": False,
                "duration_ms": None,
                "usage": None,
                "estimated_cost_cny": None,
                "pricing_snapshot": None,
            }
        finally:
            await pool.close()
    finally:
        await admin.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        await admin.close()


async def test_upgrade_from_v017_keeps_prompt_fields(monkeypatch) -> None:
    url = parse_database_url(database_url())
    name = "qq_bot_test_upgrade_v017"
    admin = await asyncpg.connect(url.render(database="postgres"))
    try:
        await admin.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        await admin.execute(f'CREATE DATABASE "{name}"')
        pool = await asyncpg.create_pool(
            url.render(database=name), min_size=1, max_size=1
        )
        try:
            every = migrate._migrations()
            monkeypatch.setattr(
                migrate, "_migrations", lambda: [m for m in every if m[0] <= 17]
            )
            assert await apply_migrations(pool) == 17
            await pool.execute(
                "INSERT INTO pc_devices (name, token_hash) VALUES ('pc', 'h')"
            )
            await pool.execute(
                "INSERT INTO pc_bindings (device_id, bot_id, openid)"
                " VALUES (1, 'b', 'u')"
            )
            await pool.execute(
                "INSERT INTO pc_jobs (id, device_id, binding_id, program, title,"
                " action, state, summary, origin_msg_id, result, unverified,"
                " reply_msg_id, reply_at)"
                " VALUES ('j', 1, 1, 'p', 't', 'a', 'succeeded', 'old', 'm',"
                " 'done', true, 'r', now())"
            )
            monkeypatch.setattr(migrate, "_migrations", lambda: every)

            assert await apply_migrations(pool) == 18

            row = await pool.fetchrow(
                "SELECT summary, result, unverified, reply_msg_id, reply_at,"
                " is_ai, duration_ms, usage, estimated_cost_cny, pricing_snapshot"
                " FROM pc_jobs WHERE id='j'"
            )
            assert (row["summary"], row["result"], row["unverified"]) == (
                "old",
                "done",
                True,
            )
            assert row["reply_msg_id"] == "r"
            assert row["reply_at"] is not None
            assert row["is_ai"] is False
            assert row["duration_ms"] is None
            assert row["usage"] is None
            assert row["estimated_cost_cny"] is None
            assert row["pricing_snapshot"] is None
        finally:
            await pool.close()
    finally:
        await admin.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        await admin.close()
