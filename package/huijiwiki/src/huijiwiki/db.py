"""把构建产物灌进 PostgreSQL：建表、整表替换、记录数据版本。

分工：抓取与解析在本包内完成，产物是 ``build/<版本>/records.json``；
查询由调用方（bot）直接读表，本包不提供检索 API。

这里建的表是「可查询的物化视图」，不是真相来源：真相是版本化产物，
所以整表可以随时清空重建，不做逐字段 diff，也不维护业务历史。

``asyncpg`` 是可选依赖（``pip install huijiwiki[db]``），纯抓取用法不需要它。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date as _date
from typing import TYPE_CHECKING, Any

from huijiwiki.feeds.news import NewsDay, page_of
from huijiwiki.migrations import migrate

if TYPE_CHECKING:
    from pathlib import Path

    import asyncpg

    from huijiwiki.config import BuildLayout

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
    "roles",
    "tags",
    "tag_counts",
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
    weapons: int = 0
    summons: int = 0
    deleted: int = 0
    data_version: str = ""

    def describe(self) -> str:
        return (
            f"角色 {self.characters} 条、能力 {self.abilities} 条、"
            f"武器 {self.weapons} 条、召唤石 {self.summons} 条、"
            f"清理 {self.deleted} 条、"
            f"数据版本 {self.data_version}"
        )


_UPSERT_BOSS = """
INSERT INTO gbf_boss (
    boss_key, title, element, level, hp, defense, ct, weak_resist,
    preamble, party_size, rank, drops, boss_id, boss_name, info, updated_at
) VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15, now())
ON CONFLICT (boss_key) DO UPDATE SET
    element = EXCLUDED.element, level = EXCLUDED.level, hp = EXCLUDED.hp,
    defense = EXCLUDED.defense, ct = EXCLUDED.ct,
    weak_resist = EXCLUDED.weak_resist, preamble = EXCLUDED.preamble,
    party_size = EXCLUDED.party_size, rank = EXCLUDED.rank,
    drops = EXCLUDED.drops, boss_id = EXCLUDED.boss_id,
    boss_name = EXCLUDED.boss_name, info = EXCLUDED.info, updated_at = now()
"""

_INSERT_BOSS_ACTION = """
INSERT INTO gbf_boss_action (
    boss_key, sort, phase, trigger, name_chs, name_jp, body
) VALUES ($1,$2,$3,$4,$5,$6,$7)
"""


async def save_boss(
    pool: asyncpg.Pool, boss_key: str, title: str, record: dict[str, Any]
) -> int:
    """保存一个 Boss 页；动作整体替换。返回写入的特动数。"""
    actions = record.get("actions") or []
    async with pool.acquire() as conn, conn.transaction():
        await conn.execute(
            _UPSERT_BOSS,
            boss_key,
            title,
            str(record.get("element") or ""),
            str(record.get("level") or ""),
            str(record.get("hp") or ""),
            str(record.get("defense") or ""),
            str(record.get("ct") or ""),
            list(record.get("weak_resist") or []),
            str(record.get("preamble") or ""),
            str(record.get("party_size") or ""),
            str(record.get("rank") or ""),
            str(record.get("drops") or ""),
            int(record.get("boss_id") or 0),
            str(record.get("boss_name") or ""),
            dict(record.get("info") or {}),
        )
        await conn.execute("DELETE FROM gbf_boss_action WHERE boss_key = $1", boss_key)
        if actions:
            await conn.executemany(
                _INSERT_BOSS_ACTION,
                [
                    (
                        boss_key,
                        int(action.get("sort") or 0),
                        str(action.get("phase") or ""),
                        str(action.get("trigger") or ""),
                        str(action.get("name_chs") or ""),
                        str(action.get("name_jp") or ""),
                        str(action.get("body") or ""),
                    )
                    for action in actions
                ],
            )
    return len(actions)


_UPSERT_JOB = """
INSERT INTO gbf_job (
    job_key, name, jp_cost, desc_chs, base_da, base_ta,
    weapon_id, mastery, level_total, support, info, updated_at
) VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11, now())
ON CONFLICT (job_key) DO UPDATE SET
    name = EXCLUDED.name, jp_cost = EXCLUDED.jp_cost,
    desc_chs = EXCLUDED.desc_chs, base_da = EXCLUDED.base_da,
    base_ta = EXCLUDED.base_ta, weapon_id = EXCLUDED.weapon_id,
    mastery = EXCLUDED.mastery, level_total = EXCLUDED.level_total,
    support = EXCLUDED.support, info = EXCLUDED.info, updated_at = now()
"""

_INSERT_JOB_SKILL = """
INSERT INTO gbf_job_skill (
    job_key, kind, sort, name_chs, name_jp, icon, cd, description, learn, category
) VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10)
"""


async def save_job(pool: asyncpg.Pool, job_key: str, record: dict[str, Any]) -> int:
    """保存一个职业页；技能整体替换。返回技能数。"""
    skills = record.get("skills") or []
    async with pool.acquire() as conn, conn.transaction():
        await conn.execute(
            _UPSERT_JOB,
            job_key,
            job_key,
            str(record.get("jp_cost") or ""),
            str(record.get("desc_chs") or ""),
            str(record.get("base_da") or ""),
            str(record.get("base_ta") or ""),
            str(record.get("weapon_id") or ""),
            str(record.get("mastery") or ""),
            str(record.get("level_total") or ""),
            str(record.get("support") or ""),
            dict(record.get("info") or {}),
        )
        await conn.execute("DELETE FROM gbf_job_skill WHERE job_key = $1", job_key)
        if skills:
            await conn.executemany(
                _INSERT_JOB_SKILL,
                [
                    (
                        job_key,
                        str(skill.get("kind") or "normal"),
                        int(skill.get("sort") or 0),
                        str(skill.get("name_chs") or skill.get("name") or ""),
                        str(skill.get("name") or ""),
                        str(skill.get("icon") or ""),
                        str(skill.get("cd") or ""),
                        str(skill.get("desc") or ""),
                        str(skill.get("learn") or ""),
                        str(skill.get("category") or ""),
                    )
                    for skill in skills
                ],
            )
    return len(skills)


async def ensure_schema(pool: asyncpg.Pool) -> list[str]:
    """应用包内迁移（幂等）。返回本次新应用的版本号。"""
    return await migrate(pool)


_REPROFILE_UPDATE = """
UPDATE gbf_character
SET roles = $2, tags = $3, tag_counts = $4, updated_at = now()
WHERE character_id = $1
"""


async def reprofile_characters(pool: asyncpg.Pool) -> int:
    """按最新画像规则重算 roles/tags/tag_counts（不重新抓取）。

    连接池需要与 CLI / bot 一致，把 jsonb 编码交给 codec。
    """
    from huijiwiki.games.gbf_profile import build_profile

    rows = await pool.fetch(
        """
        SELECT c.character_id, a.kind, a.name_chs, a.name_jp, a.description
        FROM gbf_character c
        LEFT JOIN gbf_ability a ON a.character_id = c.character_id
        ORDER BY c.character_id, a.kind, a.sort
        """
    )
    grouped: dict[int, dict[str, list[dict[str, Any]]]] = {}
    for row in rows:
        abilities = grouped.setdefault(int(row["character_id"]), {})
        if row["kind"] is None:
            continue
        abilities.setdefault(str(row["kind"]), []).append(
            {
                "name_chs": row["name_chs"] or "",
                "name_jp": row["name_jp"] or "",
                "desc": row["description"] or "",
            }
        )
    async with pool.acquire() as conn, conn.transaction():
        for character_id, abilities in grouped.items():
            profile = build_profile(abilities)
            await conn.execute(
                _REPROFILE_UPDATE,
                character_id,
                profile["roles"],
                profile["tags"],
                profile["tag_counts"],
            )
    return len(grouped)


def load_records(records_path: Path) -> list[dict[str, Any]]:
    """读产物文件，返回记录列表。"""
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
        list(record.get("roles") or []),
        list(record.get("tags") or []),
        dict(record.get("tag_counts") or {}),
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


_WEAPON_COLUMNS = (
    "weapon_id",
    "name",
    "name_jp",
    "name_en",
    "series_name",
    "element",
    "kind",
    "rarity",
    "category",
    "max_hp",
    "max_atk",
    "evo4_hp",
    "evo4_atk",
    "evo5_hp",
    "evo5_atk",
    "aliases",
    "skill_names",
    "search_text",
    "data",
)

_UPSERT_WEAPON = f"""
INSERT INTO gbf_weapon ({", ".join(_WEAPON_COLUMNS)})
VALUES ({", ".join(f"${i}" for i in range(1, len(_WEAPON_COLUMNS) + 1))})
ON CONFLICT (weapon_id) DO UPDATE SET
{", ".join(f"{col} = EXCLUDED.{col}" for col in _WEAPON_COLUMNS[1:])},
    updated_at = now()
"""

_SUMMON_COLUMNS = (
    "summon_id",
    "name",
    "name_jp",
    "name_en",
    "element",
    "rarity",
    "category",
    "cv",
    "max_hp",
    "max_atk",
    "aliases",
    "search_text",
    "data",
)

_UPSERT_SUMMON = f"""
INSERT INTO gbf_summon ({", ".join(_SUMMON_COLUMNS)})
VALUES ({", ".join(f"${i}" for i in range(1, len(_SUMMON_COLUMNS) + 1))})
ON CONFLICT (summon_id) DO UPDATE SET
{", ".join(f"{col} = EXCLUDED.{col}" for col in _SUMMON_COLUMNS[1:])},
    updated_at = now()
"""


def _weapon_row(record: dict[str, Any]) -> tuple[Any, ...]:
    return (
        int(record["id"]),
        str(record.get("name") or ""),
        str(record.get("name_jp") or ""),
        str(record.get("name_en") or ""),
        str(record.get("series_name") or ""),
        str(record.get("element") or ""),
        str(record.get("kind") or ""),
        str(record.get("rarity") or ""),
        str(record.get("category") or ""),
        str(record.get("max_hp") or ""),
        str(record.get("max_atk") or ""),
        str(record.get("evo4_hp") or ""),
        str(record.get("evo4_atk") or ""),
        str(record.get("evo5_hp") or ""),
        str(record.get("evo5_atk") or ""),
        list(record.get("aliases") or []),
        list(record.get("skill_names") or []),
        str(record.get("search_text") or ""),
        record,
    )


def _summon_row(record: dict[str, Any]) -> tuple[Any, ...]:
    return (
        int(record["id"]),
        str(record.get("name") or ""),
        str(record.get("name_jp") or ""),
        str(record.get("name_en") or ""),
        str(record.get("element") or ""),
        str(record.get("rarity") or ""),
        str(record.get("category") or ""),
        str(record.get("cv") or ""),
        str(record.get("max_hp") or ""),
        str(record.get("max_atk") or ""),
        list(record.get("aliases") or []),
        str(record.get("search_text") or ""),
        record,
    )


async def _load_weapons(conn: asyncpg.Connection, records: list[dict[str, Any]]) -> int:
    rows = [_weapon_row(record) for record in records if _has_id(record)]
    if rows:
        await conn.executemany(_UPSERT_WEAPON, rows)
        await conn.execute(
            "DELETE FROM gbf_weapon WHERE NOT (weapon_id = ANY($1::bigint[]))",
            [row[0] for row in rows],
        )
    else:
        await conn.execute("DELETE FROM gbf_weapon")
    return len(rows)


async def _load_summons(conn: asyncpg.Connection, records: list[dict[str, Any]]) -> int:
    rows = [_summon_row(record) for record in records if _has_id(record)]
    if rows:
        await conn.executemany(_UPSERT_SUMMON, rows)
        await conn.execute(
            "DELETE FROM gbf_summon WHERE NOT (summon_id = ANY($1::bigint[]))",
            [row[0] for row in rows],
        )
    else:
        await conn.execute("DELETE FROM gbf_summon")
    return len(rows)


async def load_catalog(
    pool: asyncpg.Pool,
    records: list[dict[str, Any]],
    *,
    data_version: str,
    built_at: str | None = None,
) -> LoadStats:
    """整表替换角色与能力；``data_version`` 记在 ``gbf_dataset``。"""
    characters = [_character_row(record) for record in records if _has_id(record)]
    ids = [row[0] for row in characters]
    abilities = [
        row for record in records if _has_id(record) for row in _ability_rows(record)
    ]
    # 输入里一个技能都没有时（例如只拉表的轻量构建），不动库里的技能，避免误清空
    carries_abilities = bool(abilities) or any("abilities" in r for r in records)
    async with pool.acquire() as conn, conn.transaction():
        if characters:
            await conn.executemany(_UPSERT_CHARACTER, characters)
        if ids:
            deleted = await conn.execute(
                "DELETE FROM gbf_character "
                "WHERE NOT (character_id = ANY($1::bigint[]))",
                ids,
            )
            if carries_abilities:
                await conn.execute(
                    "DELETE FROM gbf_ability WHERE character_id = ANY($1::bigint[])",
                    ids,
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


async def _read_manifest_built_at(directory: Path) -> str | None:
    manifest = directory / "manifest.json"
    if not manifest.is_file():
        return None
    try:
        return json.loads(manifest.read_text(encoding="utf-8")).get("built_at")
    except (json.JSONDecodeError, OSError):
        return None


async def load_build(
    pool: asyncpg.Pool, layout: BuildLayout, version: str | None = None
) -> LoadStats:
    """把 ``layout`` 里指定版本（默认 ``current``）的产物灌进数据库。"""
    if version is None:
        current = layout.current_link
        if not current.exists():
            msg = f"{layout.root} 下没有 current（先跑 huijiwiki pull）"
            raise FileNotFoundError(msg)
        directory = current.resolve()
    else:
        directory = layout.build_dir(version)
    characters_path = directory / "characters.json"
    if not characters_path.is_file():
        msg = f"{characters_path} 不存在"
        raise FileNotFoundError(msg)
    characters = load_records(characters_path)
    weapons_path = directory / "weapons.json"
    summons_path = directory / "summons.json"
    weapons = load_records(weapons_path) if weapons_path.is_file() else []
    summons = load_records(summons_path) if summons_path.is_file() else []
    built_at = await _read_manifest_built_at(directory)
    stats = await load_catalog(
        pool, characters, data_version=directory.name, built_at=built_at
    )
    async with pool.acquire() as conn, conn.transaction():
        weapons_loaded = await _load_weapons(conn, weapons)
        summons_loaded = await _load_summons(conn, summons)
    return LoadStats(
        characters=stats.characters,
        abilities=stats.abilities,
        weapons=weapons_loaded,
        summons=summons_loaded,
        deleted=stats.deleted,
        data_version=stats.data_version,
    )


def _has_id(record: dict[str, Any]) -> bool:
    try:
        int(record["id"])
    except (KeyError, TypeError, ValueError):
        return False
    return True


_INSERT_NEWS_ITEM = """
INSERT INTO gbf_news_item
    (news_date, section, section_sort, sort, kind, item_id, count,
     label, name_hint, variant)
VALUES ($1::date, $2, $3, $4, $5, $6, $7, $8, $9, $10)
"""

_UPSERT_NEWS_PAGE = """
INSERT INTO gbf_news_page (news_date, title, fetched_at)
VALUES ($1, $2, now())
ON CONFLICT (news_date) DO UPDATE SET
    title = EXCLUDED.title,
    fetched_at = now()
"""


def _day(value: str) -> _date:
    """``2026-11-30`` → ``date``（asyncpg 不接受字符串直接绑 date 列）。"""
    return _date.fromisoformat(value)


async def save_news_day(pool: asyncpg.Pool, day: NewsDay) -> int:
    """整日覆盖式写入一条更新记录；返回写入的条目数。"""
    rows: list[tuple[Any, ...]] = []
    for section_sort, section in enumerate(day.sections):
        for sort, item in enumerate(section.items):
            rows.append(
                (
                    _day(day.date),
                    section.title,
                    section_sort,
                    sort,
                    item.kind,
                    item.item_id,
                    item.count,
                    item.label,
                    item.name_hint,
                    item.variant,
                )
            )
    async with pool.acquire() as conn, conn.transaction():
        await conn.execute(_UPSERT_NEWS_PAGE, _day(day.date), page_of(day.date))
        await conn.execute(
            "DELETE FROM gbf_news_item WHERE news_date = $1", _day(day.date)
        )
        if rows:
            await conn.executemany(_INSERT_NEWS_ITEM, rows)
    return len(rows)


async def has_news_day(pool: asyncpg.Pool, date: str) -> bool:
    """这一天是否已经入库。"""
    exists = await pool.fetchval(
        "SELECT EXISTS (SELECT 1 FROM gbf_news_page WHERE news_date = $1)",
        _day(date),
    )
    return bool(exists)


async def news_dates(pool: asyncpg.Pool, *, limit: int = 10) -> list[str]:
    """库里已有的更新日期，最新在前。"""
    rows = await pool.fetch(
        "SELECT to_char(news_date, 'YYYY-MM-DD') AS day FROM gbf_news_page "
        "ORDER BY news_date DESC LIMIT $1",
        limit,
    )
    return [row["day"] for row in rows]


async def load_news_day(pool: asyncpg.Pool, date: str) -> dict[str, Any] | None:
    """读一条更新记录（只含 id，不含名字）。"""
    rows = await pool.fetch(
        "SELECT section, section_sort, sort, kind, item_id, count, label "
        "FROM gbf_news_item WHERE news_date = $1 "
        "ORDER BY section_sort, sort",
        _day(date),
    )
    if not rows:
        return None
    sections: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None
    for row in rows:
        if current is None or current["title"] != row["section"]:
            current = {"title": row["section"], "items": []}
            sections.append(current)
        current["items"].append(
            {
                "kind": row["kind"],
                "id": row["item_id"],
                "count": row["count"],
                "label": row["label"],
            }
        )
    return {"date": date, "sections": sections}
