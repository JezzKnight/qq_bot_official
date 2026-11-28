"""把 huijiwiki 包构建出的 ``records.json`` 灌进 PostgreSQL。

分工：
- ``huijiwiki`` 包只负责抓、解析、版本化落盘，不碰数据库；
- 这里负责「产物 → 可查询表」，整表替换，不做逐字段 diff。

``gbf_character`` 的主键是 wiki 的角色 id，``search_text`` 预拼好中/日/英名、
头衔、声优与别名，供 pg_trgm 做模糊检索；``gbf_ability`` 存奥义/技能/被动，
保留保序片段（``segments``）给渲染用。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from pathlib import Path

    import asyncpg

#: 灌入时逐字段覆盖的列（``updated_at`` 用 now()，不进列表）
_CHARACTER_COLUMNS = (
    "character_id",
    "name",
    "name_jp",
    "name_en",
    "title_jp",
    "aliases",
    "search_text",
    "cv",
    "rarity",
    "element",
    "type",
    "race",
    "gender",
    "weapon",
    "max_hp",
    "max_atk",
    "flb_hp",
    "flb_atk",
    "release_date",
    "page",
    "ability_revid",
)

_ABILITY_COLUMNS = (
    "character_id",
    "kind",
    "sort",
    "variant",
    "name_chs",
    "name_jp",
    "icon_file",
    "icon_url",
    "cooldown",
    "cooldown_levels",
    "description",
    "segments",
    "statuses",
)

_UPSERT_CHARACTER = f"""
INSERT INTO gbf_character ({", ".join(_CHARACTER_COLUMNS)})
VALUES ({", ".join(f"${i}" for i in range(1, len(_CHARACTER_COLUMNS) + 1))})
ON CONFLICT (character_id) DO UPDATE SET
{", ".join(f"{col} = EXCLUDED.{col}" for col in _CHARACTER_COLUMNS[1:])},
    updated_at = now()
"""

_INSERT_ABILITY = f"""
INSERT INTO gbf_ability ({", ".join(_ABILITY_COLUMNS)})
VALUES ({", ".join(f"${i}" for i in range(1, len(_ABILITY_COLUMNS) + 1))})
"""


@dataclass(frozen=True, slots=True)
class LoadStats:
    """一次灌入的统计。"""

    characters: int
    abilities: int
    deleted: int
    data_version: str

    def describe(self) -> str:
        return (
            f"角色 {self.characters} 条、能力 {self.abilities} 条、"
            f"清理 {self.deleted} 条、数据版本 {self.data_version}"
        )


def load_records(records_path: Path) -> list[dict[str, Any]]:
    """读产物文件，返回记录列表（也用于测试离线构造）。"""
    payload = json.loads(records_path.read_text(encoding="utf-8"))
    if not isinstance(payload, list):
        msg = f"{records_path} 不是记录数组"
        raise TypeError(msg)
    return [item for item in payload if isinstance(item, dict)]


def _character_row(record: dict[str, Any]) -> tuple[Any, ...]:
    return (
        int(record["id"]),
        str(record.get("name") or ""),
        str(record.get("name_jp") or ""),
        str(record.get("name_en") or ""),
        str(record.get("title_jp") or ""),
        list(record.get("aliases") or []),
        str(record.get("search_text") or ""),
        str(record.get("cv") or ""),
        str(record.get("rarity") or ""),
        str(record.get("element") or ""),
        str(record.get("type") or ""),
        str(record.get("race") or ""),
        str(record.get("gender") or ""),
        str(record.get("weapon") or ""),
        str(record.get("max_hp") or ""),
        str(record.get("max_atk") or ""),
        str(record.get("flb_hp") or ""),
        str(record.get("flb_atk") or ""),
        str(record.get("release_date") or ""),
        str(record.get("page") or ""),
        int(record.get("ability_revid") or 0),
    )


def _ability_rows(record: dict[str, Any]) -> list[tuple[Any, ...]]:
    character_id = int(record["id"])
    abilities = record.get("abilities") or {}
    rows: list[tuple[Any, ...]] = []
    if not isinstance(abilities, dict):
        return rows
    for kind, items in abilities.items():
        for item in items or []:
            if not isinstance(item, dict):
                continue
            rows.append(
                (
                    character_id,
                    str(kind),
                    int(item.get("sort") or 0),
                    str(item.get("variant") or ""),
                    str(item.get("name_chs") or ""),
                    str(item.get("name_jp") or ""),
                    str(item.get("icon_file") or ""),
                    str(item.get("icon_url") or ""),
                    str(item.get("cooldown") or ""),
                    list(item.get("cooldown_levels") or []),
                    str(item.get("desc") or ""),
                    list(item.get("segments") or []),
                    list(item.get("statuses") or []),
                )
            )
    return rows


async def load_catalog(
    pool: asyncpg.Pool,
    records: list[dict[str, Any]],
    *,
    data_version: str,
    built_at: str | None = None,
) -> LoadStats:
    """整表替换角色与能力；``data_version`` 记录在 ``gbf_dataset``。"""
    characters = [_character_row(record) for record in records if _has_id(record)]
    ids = [row[0] for row in characters]
    abilities = [
        row for record in records if _has_id(record) for row in _ability_rows(record)
    ]
    async with pool.acquire() as conn, conn.transaction():
        if characters:
            await conn.executemany(_UPSERT_CHARACTER, characters)
        if ids:
            deleted = await conn.execute(
                "DELETE FROM gbf_character "
                "WHERE NOT (character_id = ANY($1::bigint[]))",
                ids,
            )
            await conn.execute(
                "DELETE FROM gbf_ability WHERE character_id = ANY($1::bigint[])", ids
            )
        else:
            deleted = await conn.execute("DELETE FROM gbf_character")
        if abilities:
            await conn.executemany(_INSERT_ABILITY, abilities)
        await conn.execute(
            """
            INSERT INTO gbf_dataset (key, data_version, records, built_at)
            VALUES ('gbf', $1, $2, $3)
            ON CONFLICT (key) DO UPDATE SET
                data_version = EXCLUDED.data_version,
                records = EXCLUDED.records,
                built_at = EXCLUDED.built_at,
                loaded_at = now()
            """,
            data_version,
            len(characters),
            built_at,
        )
    removed = int(str(deleted).split()[-1]) if isinstance(deleted, str) else 0
    return LoadStats(
        characters=len(characters),
        abilities=len(abilities),
        deleted=removed,
        data_version=data_version,
    )


def _has_id(record: dict[str, Any]) -> bool:
    try:
        int(record["id"])
    except (KeyError, TypeError, ValueError):
        return False
    return True


async def find_character(
    pool: asyncpg.Pool, query: str, *, limit: int = 5
) -> list[dict[str, Any]]:
    """按名字/别名做检索：先精确命中，再按 trigram 相似度排序。"""
    text = (query or "").strip().lower()
    if not text:
        return []
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT character_id, name, name_jp, name_en, title_jp, element, rarity
            FROM gbf_character
            WHERE lower(name) = $1
               OR lower(name_jp) = $1
               OR EXISTS (
                   SELECT 1 FROM jsonb_array_elements_text(aliases) AS alias
                   WHERE lower(alias) = $1
               )
            ORDER BY character_id
            LIMIT $2
            """,
            text,
            limit,
        )
        if rows:
            return [dict(row) for row in rows]
        rows = await conn.fetch(
            """
            SELECT character_id, name, name_jp, name_en, title_jp, element, rarity,
                   similarity(search_text, $1) AS score
            FROM gbf_character
            WHERE search_text % $1
            ORDER BY score DESC, character_id
            LIMIT $2
            """,
            text,
            limit,
        )
        return [dict(row) for row in rows]
