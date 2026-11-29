"""入库测试：需要 ``DATABASE_URL`` 指向可写的 PostgreSQL，缺省则跳过。

测试会在该服务器上另建 ``qq_bot_huijiwiki_test`` 库，不碰业务库。
"""

from __future__ import annotations

import json
import os
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import pytest

pytestmark = pytest.mark.skipif(
    not os.environ.get("DATABASE_URL"), reason="需要 DATABASE_URL 指向可写 PostgreSQL"
)

TEST_DB = "qq_bot_huijiwiki_test"


def _database_url(database: str) -> str:
    parts = urlsplit(os.environ["DATABASE_URL"])
    return urlunsplit(parts._replace(path=f"/{database}"))


def _admin_url() -> str:
    return _database_url("postgres")


async def _init_conn(conn: Any) -> None:
    await conn.set_type_codec(
        "jsonb", encoder=json.dumps, decoder=json.loads, schema="pg_catalog"
    )


@pytest.fixture(scope="module")
async def pool():
    import asyncpg

    from huijiwiki.db import ensure_schema

    admin = await asyncpg.connect(_admin_url())
    try:
        await admin.execute(f'DROP DATABASE IF EXISTS "{TEST_DB}" WITH (FORCE)')
        await admin.execute(f'CREATE DATABASE "{TEST_DB}"')
    finally:
        await admin.close()
    pool = await asyncpg.create_pool(
        _database_url(TEST_DB), min_size=1, max_size=2, init=_init_conn
    )
    await ensure_schema(pool)
    yield pool
    await pool.close()
    admin = await asyncpg.connect(_admin_url())
    try:
        await admin.execute(f'DROP DATABASE IF EXISTS "{TEST_DB}" WITH (FORCE)')
    finally:
        await admin.close()


@pytest.fixture(autouse=True)
async def _clean(pool) -> None:
    await pool.execute("TRUNCATE gbf_ability, gbf_character, gbf_dataset CASCADE")


def _record(
    cid: int, name: str, *, abilities: dict[str, list[dict[str, Any]]] | None = None
):
    return {
        "id": cid,
        "name": name,
        "name_jp": "",
        "abilities": abilities or {},
        "ability_revid": 1 if abilities else 0,
    }


def _skill(name: str, index: int = 1) -> dict[str, Any]:
    return {"sort": index, "name_chs": name, "desc": f"{name} 说明", "segments": []}


async def test_load_catalog_reports_counts(pool) -> None:
    from huijiwiki.db import load_catalog

    stats = await load_catalog(
        pool,
        [
            _record(
                1, "甲", abilities={"skill": [_skill("技能一"), _skill("技能二", 2)]}
            ),
            _record(2, "乙"),
        ],
        data_version="v1",
    )
    assert stats.characters == 2
    assert stats.abilities == 2
    assert stats.deleted == 0
    assert "v1" in stats.describe()


async def test_reload_replaces_stale_rows(pool) -> None:
    from huijiwiki.db import load_catalog

    await load_catalog(pool, [_record(1, "甲"), _record(2, "乙")], data_version="v1")
    stats = await load_catalog(pool, [_record(1, "甲")], data_version="v2")
    assert stats.characters == 1
    assert stats.deleted == 1
    assert await pool.fetchval("SELECT count(*) FROM gbf_character") == 1
    assert await pool.fetchval("SELECT data_version FROM gbf_dataset") == "v2"


async def test_abilities_replaced_not_accumulated(pool) -> None:
    from huijiwiki.db import load_catalog

    await load_catalog(
        pool,
        [_record(3, "丙", abilities={"skill": [_skill("旧一"), _skill("旧二", 2)]})],
        data_version="v1",
    )
    await load_catalog(
        pool,
        [_record(3, "丙", abilities={"skill": [_skill("新一")]})],
        data_version="v2",
    )
    names = await pool.fetch("SELECT name_chs FROM gbf_ability ORDER BY sort")
    assert [row["name_chs"] for row in names] == ["新一"]


async def test_load_build_reads_current_version(pool, tmp_path) -> None:
    from huijiwiki.config import BuildLayout
    from huijiwiki.db import load_build

    layout = BuildLayout(root=tmp_path)
    (layout.raw_dir).mkdir(parents=True, exist_ok=True)
    layout.ensure_dirs()
    build = layout.build_dir("V1")
    build.mkdir(parents=True)
    (build / "characters.json").write_text(
        json.dumps([_record(7, "丁")], ensure_ascii=False), encoding="utf-8"
    )
    (build / "manifest.json").write_text(
        json.dumps({"built_at": "V1"}, ensure_ascii=False), encoding="utf-8"
    )
    layout.current_link.symlink_to(layout.build_dir("V1"), target_is_directory=True)

    stats = await load_build(pool, layout)
    assert stats.data_version == "V1"
    assert await pool.fetchval("SELECT built_at FROM gbf_dataset") == "V1"
