"""pytest 夹具：真实 PostgreSQL 的隔离测试库（qq_bot_test）。

与生产库 qq_bot 完全隔离：session 级重建库并跑迁移，function 级清表。
"""

from __future__ import annotations

import json
from pathlib import Path

import asyncpg
import pytest_asyncio
from dotenv import load_dotenv

from qq_bot.memory.dsn import database_url, parse_database_url

ROOT = Path(__file__).resolve().parents[1]
load_dotenv(ROOT / ".env")

TEST_DB = "qq_bot_test"


def _dsn(database: str) -> str:
    """把 DATABASE_URL 的库名换成测试库。"""
    return parse_database_url(database_url()).render(database=database)


async def _recreate_database() -> None:
    admin = await asyncpg.connect(_dsn("postgres"))
    try:
        await admin.execute(f'DROP DATABASE IF EXISTS "{TEST_DB}" WITH (FORCE)')
        await admin.execute(f'CREATE DATABASE "{TEST_DB}"')
    finally:
        await admin.close()


async def _init_conn(conn: asyncpg.Connection) -> None:
    """与生产 PgRepository 一致，让 jsonb 列直传/直取 dict。"""
    await conn.set_type_codec(
        "jsonb", encoder=json.dumps, decoder=json.loads, schema="pg_catalog"
    )


@pytest_asyncio.fixture(scope="session")
async def pg_pool():
    await _recreate_database()
    pool = await asyncpg.create_pool(
        _dsn(TEST_DB), min_size=1, max_size=4, init=_init_conn
    )
    from huijiwiki.db import ensure_schema

    from qq_bot.memory.migrate import apply_migrations

    await apply_migrations(pool)
    # GBF 表由 huijiwiki 包负责建（入库也在那边），测试库需要先建好
    await ensure_schema(pool)
    yield pool
    await pool.close()


@pytest_asyncio.fixture
async def db(pg_pool):
    """函数级隔离：用完清空所有业务表（保留 schema 与版本）。"""
    yield pg_pool
    async with pg_pool.acquire() as conn:
        await conn.execute(
            "TRUNCATE messages, threads, user_names, group_members, users, "
            "group_summaries, memories, glossary_terms, stickers, video_notes, "
            "gbf_character, gbf_ability, gbf_dataset, "
            "gbf_boss, gbf_boss_action, gbf_job, gbf_job_skill "
            "RESTART IDENTITY CASCADE"
        )


@pytest_asyncio.fixture
async def repo(pg_pool):
    """PgRepository 实例；用完清空业务表。"""
    from qq_bot.memory.pg_repo import PgRepository

    yield PgRepository(pg_pool)
    async with pg_pool.acquire() as conn:
        await conn.execute(
            "TRUNCATE messages, threads, user_names, group_members, users, "
            "group_summaries, memories, glossary_terms, stickers, video_notes, "
            "gbf_character, gbf_ability, gbf_dataset, "
            "gbf_boss, gbf_boss_action, gbf_job, gbf_job_skill "
            "RESTART IDENTITY CASCADE"
        )
