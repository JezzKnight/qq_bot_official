"""GBF 目录数据的只读查询。

入库由 ``huijiwiki`` 包负责（``huijiwiki --game gbf load``），这里只读：

- ``find_character``：名字 / 日文名 / 别名精确命中，否则按 trigram 相似度排序；
- ``fetch_abilities``：某个角色的奥义 / 技能 / 被动（按 kind、sort 排好）；
- ``fetch_character``：单条角色 + 技能，给渲染/回答用。
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import asyncpg


async def find_character(
    pool: asyncpg.Pool,
    query: str,
    *,
    limit: int = 5,
    element: str | None = None,
    rarity: str | None = None,
) -> list[dict[str, Any]]:
    """按名字/别名做检索：先精确命中，再按 trigram 相似度排序。

    ``element``（中文属性，如「风」）与 ``rarity``（SSR/SR/R）用来在同名多版本里
    收窄——用户追问「风的那个」「水SR」时由工具传入。
    """
    text = (query or "").strip().lower()
    if not text:
        return []
    element = (element or "").strip() or None
    rarity = (rarity or "").strip().upper() or None
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT character_id, name, name_jp, name_en, title_jp, element, rarity
            FROM gbf_character
            WHERE (
                       lower(name) = $1
                       OR lower(name_jp) = $1
                       OR EXISTS (
                           SELECT 1 FROM jsonb_array_elements_text(aliases) AS alias
                           WHERE lower(alias) = $1
                       )
                   )
              AND ($3::text IS NULL OR element = $3)
              AND ($4::text IS NULL OR rarity = $4)
            ORDER BY CASE rarity
                         WHEN 'SSR' THEN 4 WHEN 'SR' THEN 3 WHEN 'R' THEN 2 ELSE 1
                     END DESC, character_id
            LIMIT $2
            """,
            text,
            limit,
            element,
            rarity,
        )
        if rows:
            return [dict(row) for row in rows]
        rows = await conn.fetch(
            """
            SELECT character_id, name, name_jp, name_en, title_jp, element, rarity,
                   similarity(search_text, $1) AS score
            FROM gbf_character
            WHERE search_text % $1
              AND ($3::text IS NULL OR element = $3)
              AND ($4::text IS NULL OR rarity = $4)
            ORDER BY score DESC, character_id
            LIMIT $2
            """,
            text,
            limit,
            element,
            rarity,
        )
        return [dict(row) for row in rows]


async def fetch_character(
    pool: asyncpg.Pool, character_id: int
) -> dict[str, Any] | None:
    """取单个角色（含奥义/技能/被动），没有则返回 ``None``。"""
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            """
            SELECT *
            FROM gbf_character
            WHERE character_id = $1
            """,
            character_id,
        )
        if row is None:
            return None
        abilities = await conn.fetch(
            """
            SELECT kind, sort, variant, name_chs, name_jp, icon_file, icon_url,
                   cooldown, cooldown_levels, description, segments, statuses
            FROM gbf_ability
            WHERE character_id = $1
            ORDER BY kind, sort
            """,
            character_id,
        )
    payload = dict(row)
    payload["abilities"] = [dict(item) for item in abilities]
    return payload


async def fetch_abilities(
    pool: asyncpg.Pool, character_id: int
) -> list[dict[str, Any]]:
    """只取技能列表（回答技能类问题用）。"""
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT kind, sort, variant, name_chs, name_jp, icon_file, icon_url,
                   cooldown, cooldown_levels, description, segments, statuses
            FROM gbf_ability
            WHERE character_id = $1
            ORDER BY kind, sort
            """,
            character_id,
        )
    return [dict(row) for row in rows]


#: 武器/召唤石各自的表名与主键列
ITEM_TABLES: dict[str, tuple[str, str]] = {
    "weapon": ("gbf_weapon", "weapon_id"),
    "summon": ("gbf_summon", "summon_id"),
}


async def find_item(
    pool: asyncpg.Pool, kind: str, query: str, *, limit: int = 5
) -> list[dict[str, Any]]:
    """按名字/别名检索武器或召唤石，先精确命中再按相似度排序。"""
    table, id_column = ITEM_TABLES[kind]
    text = (query or "").strip().lower()
    if not text:
        return []
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            f"""
            SELECT {id_column} AS item_id, name, name_jp, name_en, element,
                   rarity, aliases
            FROM {table}
            WHERE lower(name) = $1
               OR lower(name_jp) = $1
               OR EXISTS (
                   SELECT 1 FROM jsonb_array_elements_text(aliases) AS alias
                   WHERE lower(alias) = $1
               )
            ORDER BY NULLIF(rarity, '')::int DESC NULLS LAST, {id_column}
            LIMIT $2
            """,
            text,
            limit,
        )
        if rows:
            return [dict(row) for row in rows]
        rows = await conn.fetch(
            f"""
            SELECT {id_column} AS item_id, name, name_jp, name_en, element,
                   rarity, aliases, similarity(search_text, $1) AS score
            FROM {table}
            WHERE search_text % $1
            ORDER BY score DESC, {id_column}
            LIMIT $2
            """,
            text,
            limit,
        )
        return [dict(row) for row in rows]


async def fetch_item(
    pool: asyncpg.Pool, kind: str, item_id: int
) -> dict[str, Any] | None:
    """取单把武器/单只召唤石（含原始字段 data）。"""
    table, id_column = ITEM_TABLES[kind]
    async with pool.acquire() as conn:
        row = await conn.fetchrow(
            f"SELECT * FROM {table} WHERE {id_column} = $1",
            item_id,
        )
    return dict(row) if row is not None else None
