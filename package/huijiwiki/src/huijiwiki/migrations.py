"""huijiwiki 包自己的 schema 迁移。

迁移脚本放在 ``huijiwiki/schema/*.sql``，按文件名排序执行；已应用的版本记在
``huijiwiki_schema_version`` 里。与主库 ``qq_bot`` 的 ``schema_version`` 完全独立，
避免多包并行开发时抢版本号。
"""

from __future__ import annotations

import logging
import re
from importlib import resources
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Iterable

    import asyncpg

logger = logging.getLogger(__name__)

VERSION_TABLE = "huijiwiki_schema_version"
_LEGACY_TABLES = (
    "gbf_character",
    "gbf_ability",
    "gbf_weapon",
    "gbf_summon",
    "gbf_dataset",
)
_NAME_RE = re.compile(r"^(\d+)_")


def load_schema_files() -> list[tuple[str, str]]:
    """读取包内迁移脚本，返回 [(版本号, SQL)]，按版本号升序。"""
    root = resources.files("huijiwiki").joinpath("schema")
    files: list[tuple[str, str]] = []
    for entry in root.iterdir():
        name = entry.name
        if not name.endswith(".sql") or not _NAME_RE.match(name):
            continue
        files.append((name[: -len(".sql")], entry.read_text(encoding="utf-8")))
    files.sort(key=lambda item: int(_NAME_RE.match(item[0]).group(1)))
    return files


async def applied_versions(pool: asyncpg.Pool) -> list[str]:
    """已应用的迁移版本。"""
    await pool.execute(
        f"""
        CREATE TABLE IF NOT EXISTS {VERSION_TABLE} (
            version text PRIMARY KEY,
            applied_at timestamptz NOT NULL DEFAULT now()
        )
        """
    )
    await _comment_version_table(pool)
    rows = await pool.fetch(f"SELECT version FROM {VERSION_TABLE} ORDER BY version")
    return [row["version"] for row in rows]


async def _comment_version_table(pool: asyncpg.Pool) -> None:
    """给版本表补注释（bot 有不变量测试要求新增表/列都有 COMMENT）。"""
    await pool.execute(
        f"""
        COMMENT ON TABLE {VERSION_TABLE} IS
            'huijiwiki 包自管的迁移版本（与主库 schema_version 无关）';
        COMMENT ON COLUMN {VERSION_TABLE}.version IS '迁移脚本名，如 001_init';
        COMMENT ON COLUMN {VERSION_TABLE}.applied_at IS '应用时间'
        """
    )


async def _has_legacy_schema(pool: asyncpg.Pool) -> bool:
    """判断库里是否已有「包内建表时代」建好的表。"""
    for table in _LEGACY_TABLES:
        exists = await pool.fetchval("SELECT to_regclass($1) IS NOT NULL", table)
        if not exists:
            return False
    return True


async def migrate(
    pool: asyncpg.Pool, files: Iterable[tuple[str, str]] | None = None
) -> list[str]:
    """应用尚未执行的迁移，返回本次新应用的版本号（升序）。

    空库会依次建表；已有旧表的库（版本表为空但表都在）会把第一版标记为已应用，
    避免重复执行历史脚本。
    """
    scripts = list(files if files is not None else load_schema_files())
    if not scripts:
        return []
    done = set(await applied_versions(pool))
    newly: list[str] = []

    if not done and await _has_legacy_schema(pool):
        first = scripts[0][0]
        await pool.execute(
            f"INSERT INTO {VERSION_TABLE}(version) VALUES($1) ON CONFLICT DO NOTHING",
            first,
        )
        done.add(first)
        logger.info("检测到旧库结构，迁移 %s 标记为已应用", first)

    for version, sql in scripts:
        if version in done:
            continue
        async with pool.acquire() as conn, conn.transaction():
            await conn.execute(sql)
            await conn.execute(
                f"INSERT INTO {VERSION_TABLE}(version) VALUES($1)", version
            )
        newly.append(version)
        logger.info("已应用迁移 %s", version)
    return newly
