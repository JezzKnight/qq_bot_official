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
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from pathlib import Path

    import asyncpg

    from huijiwiki.config import BuildLayout

#: 幂等建表；与 bot 仓库曾经用过的 v014 迁移内容一致。
SCHEMA_SQL = """
CREATE EXTENSION IF NOT EXISTS pg_trgm;

CREATE TABLE IF NOT EXISTS gbf_dataset (
    key          TEXT PRIMARY KEY,
    data_version TEXT NOT NULL,
    records      INT NOT NULL,
    built_at     TEXT,
    loaded_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS gbf_character (
    character_id  BIGINT PRIMARY KEY,
    name          TEXT NOT NULL,
    name_jp       TEXT NOT NULL DEFAULT '',
    name_en       TEXT NOT NULL DEFAULT '',
    title_jp      TEXT NOT NULL DEFAULT '',
    aliases       JSONB NOT NULL DEFAULT '[]'::jsonb,
    search_text   TEXT NOT NULL DEFAULT '',
    cv            TEXT NOT NULL DEFAULT '',
    rarity        TEXT NOT NULL DEFAULT '',
    element       TEXT NOT NULL DEFAULT '',
    type          TEXT NOT NULL DEFAULT '',
    race          TEXT NOT NULL DEFAULT '',
    gender        TEXT NOT NULL DEFAULT '',
    weapon        TEXT NOT NULL DEFAULT '',
    max_hp        TEXT NOT NULL DEFAULT '',
    max_atk       TEXT NOT NULL DEFAULT '',
    flb_hp        TEXT NOT NULL DEFAULT '',
    flb_atk       TEXT NOT NULL DEFAULT '',
    release_date  TEXT NOT NULL DEFAULT '',
    page          TEXT NOT NULL DEFAULT '',
    ability_revid BIGINT NOT NULL DEFAULT 0,
    updated_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_gbf_character_search_trgm
    ON gbf_character USING gin (search_text gin_trgm_ops);

CREATE TABLE IF NOT EXISTS gbf_ability (
    ability_id      BIGSERIAL PRIMARY KEY,
    character_id    BIGINT NOT NULL
        REFERENCES gbf_character(character_id) ON DELETE CASCADE,
    kind            TEXT NOT NULL,
    sort            INT NOT NULL,
    variant         TEXT NOT NULL DEFAULT '',
    name_chs        TEXT NOT NULL DEFAULT '',
    name_jp         TEXT NOT NULL DEFAULT '',
    icon_file       TEXT NOT NULL DEFAULT '',
    icon_url        TEXT NOT NULL DEFAULT '',
    cooldown        TEXT NOT NULL DEFAULT '',
    cooldown_levels JSONB NOT NULL DEFAULT '[]'::jsonb,
    description     TEXT NOT NULL DEFAULT '',
    segments        JSONB NOT NULL DEFAULT '[]'::jsonb,
    statuses        JSONB NOT NULL DEFAULT '[]'::jsonb,
    UNIQUE (character_id, kind, sort)
);

CREATE INDEX IF NOT EXISTS idx_gbf_ability_character
    ON gbf_ability (character_id);
CREATE INDEX IF NOT EXISTS idx_gbf_ability_name_trgm
    ON gbf_ability USING gin ((name_chs || ' ' || name_jp) gin_trgm_ops);
CREATE INDEX IF NOT EXISTS idx_gbf_ability_desc_trgm
    ON gbf_ability USING gin (description gin_trgm_ops);

CREATE TABLE IF NOT EXISTS gbf_weapon (
    weapon_id    BIGINT PRIMARY KEY,
    name         TEXT NOT NULL,
    name_jp      TEXT NOT NULL DEFAULT '',
    name_en      TEXT NOT NULL DEFAULT '',
    series_name  TEXT NOT NULL DEFAULT '',
    element      TEXT NOT NULL DEFAULT '',
    kind         TEXT NOT NULL DEFAULT '',
    rarity       TEXT NOT NULL DEFAULT '',
    category     TEXT NOT NULL DEFAULT '',
    max_hp       TEXT NOT NULL DEFAULT '',
    max_atk      TEXT NOT NULL DEFAULT '',
    evo4_hp      TEXT NOT NULL DEFAULT '',
    evo4_atk     TEXT NOT NULL DEFAULT '',
    evo5_hp      TEXT NOT NULL DEFAULT '',
    evo5_atk     TEXT NOT NULL DEFAULT '',
    aliases      JSONB NOT NULL DEFAULT '[]'::jsonb,
    skill_names  JSONB NOT NULL DEFAULT '[]'::jsonb,
    search_text  TEXT NOT NULL DEFAULT '',
    data         JSONB NOT NULL DEFAULT '{}'::jsonb,
    updated_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_gbf_weapon_search_trgm
    ON gbf_weapon USING gin (search_text gin_trgm_ops);

CREATE TABLE IF NOT EXISTS gbf_summon (
    summon_id   BIGINT PRIMARY KEY,
    name        TEXT NOT NULL,
    name_jp     TEXT NOT NULL DEFAULT '',
    name_en     TEXT NOT NULL DEFAULT '',
    element     TEXT NOT NULL DEFAULT '',
    rarity      TEXT NOT NULL DEFAULT '',
    category    TEXT NOT NULL DEFAULT '',
    cv          TEXT NOT NULL DEFAULT '',
    max_hp      TEXT NOT NULL DEFAULT '',
    max_atk     TEXT NOT NULL DEFAULT '',
    aliases     JSONB NOT NULL DEFAULT '[]'::jsonb,
    search_text TEXT NOT NULL DEFAULT '',
    data        JSONB NOT NULL DEFAULT '{}'::jsonb,
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_gbf_summon_search_trgm
    ON gbf_summon USING gin (search_text gin_trgm_ops);
"""

#: 给每张表、每一列写注释：bot 仓库有「新增表/字段必须写注释」的不变量测试
COMMENTS_SQL = """
COMMENT ON TABLE gbf_dataset IS '最近一次灌入的产物版本';
COMMENT ON COLUMN gbf_dataset.key IS '固定为 gbf';
COMMENT ON COLUMN gbf_dataset.data_version IS '产物版本号（build 目录名）';
COMMENT ON COLUMN gbf_dataset.records IS '灌入的角色数';
COMMENT ON COLUMN gbf_dataset.built_at IS '产物构建时间';
COMMENT ON COLUMN gbf_dataset.loaded_at IS '灌入时间';

COMMENT ON TABLE gbf_character IS 'GBF 角色（可查询物化视图，真相是版本化产物）';
COMMENT ON COLUMN gbf_character.character_id IS '灰机 wiki 的角色 id';
COMMENT ON COLUMN gbf_character.name IS '中文名';
COMMENT ON COLUMN gbf_character.name_jp IS '日文名';
COMMENT ON COLUMN gbf_character.name_en IS '英文名';
COMMENT ON COLUMN gbf_character.title_jp IS '日文头衔';
COMMENT ON COLUMN gbf_character.aliases IS '玩家常用别名数组';
COMMENT ON COLUMN gbf_character.search_text IS '检索文本（中/日/英名+声优+别名）';
COMMENT ON COLUMN gbf_character.cv IS '声优';
COMMENT ON COLUMN gbf_character.rarity IS '稀有度（SSR/SR/R）';
COMMENT ON COLUMN gbf_character.element IS '属性';
COMMENT ON COLUMN gbf_character.type IS '类型';
COMMENT ON COLUMN gbf_character.race IS '种族';
COMMENT ON COLUMN gbf_character.gender IS '性别';
COMMENT ON COLUMN gbf_character.weapon IS '得意武器';
COMMENT ON COLUMN gbf_character.max_hp IS '初始最大 HP';
COMMENT ON COLUMN gbf_character.max_atk IS '初始最大攻击力';
COMMENT ON COLUMN gbf_character.flb_hp IS '满破 HP';
COMMENT ON COLUMN gbf_character.flb_atk IS '满破攻击力';
COMMENT ON COLUMN gbf_character.release_date IS '实装日期';
COMMENT ON COLUMN gbf_character.page IS '角色页标题（Char/{id}）';
COMMENT ON COLUMN gbf_character.ability_revid IS '角色页 revid；0 表示还没抓技能';
COMMENT ON COLUMN gbf_character.updated_at IS '最后一次灌入该行的时间';

COMMENT ON TABLE gbf_ability IS '角色奥义 / 技能 / 被动';
COMMENT ON COLUMN gbf_ability.ability_id IS '自增主键';
COMMENT ON COLUMN gbf_ability.character_id IS '所属角色';
COMMENT ON COLUMN gbf_ability.kind IS 'ougi 奥义 / skill 技能 / passive 被动';
COMMENT ON COLUMN gbf_ability.sort IS '页面内的展示顺序';
COMMENT ON COLUMN gbf_ability.variant IS '变体（同名技能的强化版等）';
COMMENT ON COLUMN gbf_ability.name_chs IS '中文名（可能为空，只剩日文名）';
COMMENT ON COLUMN gbf_ability.name_jp IS '日文名';
COMMENT ON COLUMN gbf_ability.icon_file IS '技能图标文件名';
COMMENT ON COLUMN gbf_ability.icon_url IS '技能图标原图地址';
COMMENT ON COLUMN gbf_ability.cooldown IS '使用间隔（原文，如「7回合」）';
COMMENT ON COLUMN gbf_ability.cooldown_levels IS '按等级变化的冷却，[{label, value}]';
COMMENT ON COLUMN gbf_ability.description IS '效果描述纯文本（表格已压平）';
COMMENT ON COLUMN gbf_ability.segments IS '保序片段（正文/换行/状态图标）';
COMMENT ON COLUMN gbf_ability.statuses IS '描述里引用的状态效果 [{tag, name, icon}]';

COMMENT ON TABLE gbf_weapon IS 'GBF 武器（可查询物化视图，完整字段在 data 列）';
COMMENT ON COLUMN gbf_weapon.weapon_id IS '灰机 wiki 的武器 id';
COMMENT ON COLUMN gbf_weapon.name IS '中文名';
COMMENT ON COLUMN gbf_weapon.name_jp IS '日文名';
COMMENT ON COLUMN gbf_weapon.name_en IS '英文名';
COMMENT ON COLUMN gbf_weapon.series_name IS '系列名';
COMMENT ON COLUMN gbf_weapon.element IS '属性';
COMMENT ON COLUMN gbf_weapon.kind IS '武器种类编号';
COMMENT ON COLUMN gbf_weapon.rarity IS '稀有度（SSR/SR/R）';
COMMENT ON COLUMN gbf_weapon.category IS '分类';
COMMENT ON COLUMN gbf_weapon.max_hp IS '满破前最大 HP';
COMMENT ON COLUMN gbf_weapon.max_atk IS '满破前最大攻击力';
COMMENT ON COLUMN gbf_weapon.evo4_hp IS '四突 HP';
COMMENT ON COLUMN gbf_weapon.evo4_atk IS '四突攻击力';
COMMENT ON COLUMN gbf_weapon.evo5_hp IS '五突 HP';
COMMENT ON COLUMN gbf_weapon.evo5_atk IS '五突攻击力';
COMMENT ON COLUMN gbf_weapon.aliases IS '玩家常用别名数组';
COMMENT ON COLUMN gbf_weapon.skill_names IS '技能名数组（对应 sk_name 字段）';
COMMENT ON COLUMN gbf_weapon.search_text IS '检索文本（中/日/英名+系列名+别名）';
COMMENT ON COLUMN gbf_weapon.data IS '原始记录 JSON（含技能图标等未单列字段）';
COMMENT ON COLUMN gbf_weapon.updated_at IS '最后一次灌入该行的时间';

COMMENT ON TABLE gbf_summon IS 'GBF 召唤石（可查询物化视图，完整字段在 data 列）';
COMMENT ON COLUMN gbf_summon.summon_id IS '灰机 wiki 的召唤石 id';
COMMENT ON COLUMN gbf_summon.name IS '中文名';
COMMENT ON COLUMN gbf_summon.name_jp IS '日文名';
COMMENT ON COLUMN gbf_summon.name_en IS '英文名';
COMMENT ON COLUMN gbf_summon.element IS '属性';
COMMENT ON COLUMN gbf_summon.rarity IS '稀有度（SSR/SR/R）';
COMMENT ON COLUMN gbf_summon.category IS '分类';
COMMENT ON COLUMN gbf_summon.cv IS '声优';
COMMENT ON COLUMN gbf_summon.max_hp IS '满破前最大 HP';
COMMENT ON COLUMN gbf_summon.max_atk IS '满破前最大攻击力';
COMMENT ON COLUMN gbf_summon.aliases IS '玩家常用别名数组';
COMMENT ON COLUMN gbf_summon.search_text IS '检索文本（中/日/英名+别名）';
COMMENT ON COLUMN gbf_summon.data IS '原始记录 JSON（含召唤效果、突破数值等）';
COMMENT ON COLUMN gbf_summon.updated_at IS '最后一次灌入该行的时间';
"""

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
    weapons: int = 0
    summons: int = 0
    deleted: int = 0
    data_version: str = ""

    def describe(self) -> str:
        return (
            f"角色 {self.characters} 条、能力 {self.abilities} 条、"
            f"武器 {self.weapons} 条、召唤石 {self.summons} 条、"
            f"清理 {self.deleted} 条、数据版本 {self.data_version}"
        )


async def ensure_schema(pool: asyncpg.Pool) -> None:
    """建表（幂等）。需要连接账号有 CREATE EXTENSION 权限。"""
    await pool.execute(SCHEMA_SQL)
    await pool.execute(COMMENTS_SQL)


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
                    "DELETE FROM gbf_ability "
                    "WHERE character_id = ANY($1::bigint[])",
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
