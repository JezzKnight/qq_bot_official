"""包内迁移：需要 ``DATABASE_URL`` 指向可写 PostgreSQL，缺省跳过。"""

from __future__ import annotations

import os
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import pytest

from huijiwiki.migrations import VERSION_TABLE, load_schema_files, migrate

pytestmark = pytest.mark.skipif(
    not os.environ.get("DATABASE_URL"), reason="需要 DATABASE_URL 指向可写 PostgreSQL"
)

ADOPT_DB = "qq_bot_huijiwiki_adopt_test"
ORDER_DB = "qq_bot_huijiwiki_order_test"


def _database_url(database: str) -> str:
    parts = urlsplit(os.environ["DATABASE_URL"])
    return urlunsplit(parts._replace(path=f"/{database}"))


async def _recreate(pool_admin: Any, database: str) -> None:
    await pool_admin.execute(f'DROP DATABASE IF EXISTS "{database}" WITH (FORCE)')
    await pool_admin.execute(f'CREATE DATABASE "{database}"')


@pytest.fixture
async def admin():
    import asyncpg

    conn = await asyncpg.connect(_database_url("postgres"))
    try:
        yield conn
    finally:
        await conn.close()


@pytest.fixture
async def make_pool(admin):
    import asyncpg

    created: list[str] = []

    async def factory(database: str):
        await _recreate(admin, database)
        created.append(database)
        return await asyncpg.create_pool(
            _database_url(database), min_size=1, max_size=2
        )

    yield factory
    for database in created:
        await admin.execute(f'DROP DATABASE IF EXISTS "{database}" WITH (FORCE)')


def test_schema_files_are_loaded() -> None:
    files = load_schema_files()
    assert files and files[0][0] == "001_init"
    assert "gbf_character" in files[0][1]


async def test_fresh_database_applies_all(make_pool) -> None:
    pool = await make_pool(ORDER_DB)
    try:
        applied = await migrate(pool)
        assert applied == [version for version, _ in load_schema_files()]
        versions = await pool.fetch(f"SELECT version FROM {VERSION_TABLE}")
        assert {row["version"] for row in versions} == set(applied)
        assert await pool.fetchval("SELECT to_regclass('gbf_character') IS NOT NULL")
        # 再跑一次不应重复应用
        assert await migrate(pool) == []
    finally:
        await pool.close()


async def test_legacy_database_is_adopted(make_pool) -> None:
    pool = await make_pool(ADOPT_DB)
    try:
        # 模拟「包内建表时代」的库：001 的表已存在，但没有版本表
        files = load_schema_files()
        await pool.execute(files[0][1])
        applied = await migrate(pool)
        # 001 被认定为已应用，其余版本照常执行
        assert applied == [version for version, _ in files if version != files[0][0]]
        count = await pool.fetchval(f"SELECT count(*) FROM {VERSION_TABLE}")
        assert count == len(files)
    finally:
        await pool.close()


async def test_migrations_run_in_order(make_pool) -> None:
    pool = await make_pool("qq_bot_huijiwiki_inject_test")
    try:
        files = [
            ("001_alpha", "CREATE TABLE alpha (id int)"),
            ("002_beta", "CREATE TABLE beta (id int)"),
        ]
        assert await migrate(pool, files) == ["001_alpha", "002_beta"]
        files.append(("003_gamma", "CREATE TABLE gamma (id int)"))
        assert await migrate(pool, files) == ["003_gamma"]
        assert await pool.fetchval("SELECT to_regclass('gamma') IS NOT NULL")
    finally:
        await pool.close()
