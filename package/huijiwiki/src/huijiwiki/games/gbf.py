"""GBF（碧蓝幻想）适配器：角色 / 武器 / 召唤石三套数据 + 280x160 缩略图。

站点：https://gbf.huijiwiki.com，数据页在 ``Data:`` 命名空间（ns 3500）。
三类记录的 id 段不同（角色 3、武器 1、召唤 2），缩略图文件名也因此可以区分：
- 角色 ``M_<角色id>_<形态>.jpg``
- 武器 ``M_<武器id>.jpg``
- 召唤石 ``M_<召唤id>.jpg``
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field

from huijiwiki.adapter import CatalogSpec, GameSpec, ImageRule
from huijiwiki.games.gbf_pages import abilities_to_json, parse_abilities
from huijiwiki.tabx import TableError, clean_cell, parse_tabx

HOST = "https://gbf.huijiwiki.com"

_SPLIT_ALIAS = re.compile(r"[;|]")

#: ``M_3040007000_01.jpg`` → 角色 3040007000 的第 1 形态缩略图
CHAR_THUMB_PATTERN = re.compile(r"^M_(\d+)_(\d{2})\.jpg$")
#: ``M_1040622500.jpg`` → 武器（id 以 1 开头）或召唤石（id 以 2 开头）缩略图
ITEM_THUMB_PATTERN = re.compile(r"^M_(\d+)\.jpg$")


def _splits(values: list[str]) -> list[str]:
    seen: list[str] = []
    for raw in values:
        for part in _SPLIT_ALIAS.split(raw or ""):
            name = part.strip()
            if name and name not in seen:
                seen.append(name)
    return seen


_MIN_ID_LEN = 6


def _valid_id(raw: str) -> int | None:
    """过滤表头/类型行：真实 id 至少 ``_MIN_ID_LEN`` 位数字。"""
    text = clean_cell(raw)
    if not text.isdigit() or len(text) < _MIN_ID_LEN:
        return None
    return int(text)


def _int_text(value: str) -> str:
    return clean_cell(value).replace(",", "")


def _search_text(*parts: str) -> str:
    return " ".join(part.strip() for part in parts if part and part.strip()).lower()


@dataclass(slots=True)
class Character:
    """一个可查询的角色条目。"""

    id: int
    name: str
    name_jp: str = ""
    name_en: str = ""
    title_jp: str = ""
    aliases: list[str] = field(default_factory=list)
    cv: str = ""
    rarity: str = ""
    element: str = ""
    type: str = ""
    race: str = ""
    gender: str = ""
    weapon: str = ""
    max_hp: str = ""
    max_atk: str = ""
    flb_hp: str = ""
    flb_atk: str = ""
    release_date: str = ""
    page: str = ""
    search_text: str = ""

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


@dataclass(slots=True)
class Weapon:
    """一把武器（缩略图 ``M_<id>.jpg``）。"""

    id: int
    name: str
    name_jp: str = ""
    name_en: str = ""
    title_jp: str = ""
    series_name: str = ""
    aliases: list[str] = field(default_factory=list)
    element: str = ""
    kind: str = ""
    rarity: str = ""
    category: str = ""
    awaken: str = ""
    max_hp: str = ""
    max_atk: str = ""
    evo4_hp: str = ""
    evo4_atk: str = ""
    evo5_hp: str = ""
    evo5_atk: str = ""
    max_evo: str = ""
    is_archaic: str = ""
    has_transcendence: str = ""
    skill_icons: list[str] = field(default_factory=list)
    skill_names: list[str] = field(default_factory=list)
    release_date: str = ""
    star4_date: str = ""
    star5_date: str = ""
    search_text: str = ""

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


@dataclass(slots=True)
class Summon:
    """一只召唤石（缩略图 ``M_<id>.jpg``）。"""

    id: int
    name: str
    name_jp: str = ""
    name_en: str = ""
    aliases: list[str] = field(default_factory=list)
    cv: str = ""
    rarity: str = ""
    element: str = ""
    category: str = ""
    tag: str = ""
    max_hp: str = ""
    max_atk: str = ""
    evo4_hp: str = ""
    evo4_atk: str = ""
    evo5_hp: str = ""
    evo5_atk: str = ""
    transcendence_hp: str = ""
    transcendence_atk: str = ""
    base_evo: str = ""
    max_evo: str = ""
    has_transcendence: str = ""
    skill_name_cn: str = ""
    skill_name_jp: str = ""
    release_date: str = ""
    star4_date: str = ""
    star5_date: str = ""
    search_text: str = ""

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


def build_characters(rows: list[dict[str, str]]) -> list[Character]:
    """把角色表行转成 ``Character``（字段缺失不报错，保持空串）。"""
    characters: list[Character] = []
    for row in rows:
        raw_id = _valid_id(row.get("id", ""))
        if raw_id is None:
            continue
        name = clean_cell(row.get("name_chs", "")) or clean_cell(row.get("name_jp", ""))
        character = Character(
            id=raw_id,
            name=name,
            name_jp=clean_cell(row.get("name_jp", "")),
            name_en=clean_cell(row.get("name_en", "")),
            title_jp=clean_cell(row.get("title_jp", "")),
            aliases=_splits([row.get("nickname", ""), row.get("search_nickname", "")]),
            cv=clean_cell(row.get("cv", "")),
            rarity=clean_cell(row.get("rarity", "")),
            element=clean_cell(row.get("element", "")),
            type=clean_cell(row.get("type", "")),
            race=clean_cell(row.get("race", "")),
            gender=clean_cell(row.get("gender", "")),
            weapon=clean_cell(row.get("weapon", "")),
            max_hp=_int_text(row.get("max_hp", "")),
            max_atk=_int_text(row.get("max_atk", "")),
            flb_hp=_int_text(row.get("flb_hp", "")),
            flb_atk=_int_text(row.get("flb_atk", "")),
            release_date=clean_cell(row.get("release_date", "")),
            page=f"Char/{raw_id}",
        )
        character.search_text = _search_text(
            character.name,
            character.name_jp,
            character.name_en,
            character.title_jp,
            character.cv,
            *character.aliases,
        )
        characters.append(character)
    return characters


def build_weapons(rows: list[dict[str, str]]) -> list[Weapon]:
    """把武器表行转成 ``Weapon``。"""
    weapons: list[Weapon] = []
    for row in rows:
        raw_id = _valid_id(row.get("id", ""))
        if raw_id is None:
            continue
        weapon = Weapon(
            id=raw_id,
            name=clean_cell(row.get("name_chs", ""))
            or clean_cell(row.get("name_jp", "")),
            name_jp=clean_cell(row.get("name_jp", "")),
            name_en=clean_cell(row.get("name_en", "")),
            title_jp=clean_cell(row.get("title_jp", "")),
            series_name=clean_cell(row.get("series_name", "")),
            aliases=_splits([row.get("nickname", ""), row.get("search_nickname", "")]),
            element=clean_cell(row.get("element", "")),
            kind=clean_cell(row.get("kind", "")),
            rarity=clean_cell(row.get("rarity", "")),
            category=clean_cell(row.get("category", "")),
            awaken=clean_cell(row.get("awaken", "")),
            max_hp=_int_text(row.get("max_hp", "")),
            max_atk=_int_text(row.get("max_atk", "")),
            evo4_hp=_int_text(row.get("evo4_hp", "")),
            evo4_atk=_int_text(row.get("evo4_atk", "")),
            evo5_hp=_int_text(row.get("evo5_hp", "")),
            evo5_atk=_int_text(row.get("evo5_atk", "")),
            max_evo=clean_cell(row.get("max_evo", "")),
            is_archaic=clean_cell(row.get("is_archaic", "")),
            has_transcendence=clean_cell(row.get("has_transcendence", "")),
            skill_icons=_splits([row.get("sk_icon", "")]),
            skill_names=_splits([row.get("sk_name", "")]),
            release_date=clean_cell(row.get("release_date", "")),
            star4_date=clean_cell(row.get("star4_date", "")),
            star5_date=clean_cell(row.get("star5_date", "")),
        )
        weapon.search_text = _search_text(
            weapon.name,
            weapon.name_jp,
            weapon.name_en,
            weapon.title_jp,
            weapon.series_name,
            *weapon.aliases,
        )
        weapons.append(weapon)
    return weapons


def build_summons(rows: list[dict[str, str]]) -> list[Summon]:
    """把召唤石表行转成 ``Summon``。"""
    summons: list[Summon] = []
    for row in rows:
        raw_id = _valid_id(row.get("id", ""))
        if raw_id is None:
            continue
        summon = Summon(
            id=raw_id,
            name=clean_cell(row.get("name_chs", ""))
            or clean_cell(row.get("name_jp", "")),
            name_jp=clean_cell(row.get("name_jp", "")),
            name_en=clean_cell(row.get("name_en", "")),
            aliases=_splits([row.get("nickname", ""), row.get("search_nickname", "")]),
            cv=clean_cell(row.get("cv", "")),
            rarity=clean_cell(row.get("rarity", "")),
            element=clean_cell(row.get("element", "")),
            category=clean_cell(row.get("category", "")),
            tag=clean_cell(row.get("tag", "")),
            max_hp=_int_text(row.get("max_hp", "")),
            max_atk=_int_text(row.get("max_atk", "")),
            evo4_hp=_int_text(row.get("evo4_hp", "")),
            evo4_atk=_int_text(row.get("evo4_atk", "")),
            evo5_hp=_int_text(row.get("evo5_hp", "")),
            evo5_atk=_int_text(row.get("evo5_atk", "")),
            transcendence_hp=_int_text(row.get("transcendence_hp", "")),
            transcendence_atk=_int_text(row.get("transcendence_atk", "")),
            base_evo=clean_cell(row.get("base_evo", "")),
            max_evo=clean_cell(row.get("max_evo", "")),
            has_transcendence=clean_cell(row.get("has_transcendence", "")),
            skill_name_cn=clean_cell(row.get("skill_name_cn", "")),
            skill_name_jp=clean_cell(row.get("skill_name_jp", "")),
            release_date=clean_cell(row.get("release_date", "")),
            star4_date=clean_cell(row.get("star4_date", "")),
            star5_date=clean_cell(row.get("star5_date", "")),
        )
        summon.search_text = _search_text(
            summon.name,
            summon.name_jp,
            summon.name_en,
            summon.skill_name_cn,
            *summon.aliases,
        )
        summons.append(summon)
    return summons


SSR_VALUES = frozenset({"SSR", "4"})


def _ssr_only(records: list[dict[str, object]]) -> list[dict[str, object]]:
    """只保留 SSR：角色/召唤石是 ``SSR``，武器是数字稀有度 4。"""
    return [
        record for record in records if str(record.get("rarity") or "") in SSR_VALUES
    ]


def parse_page(key: str, payload: bytes) -> list[dict[str, object]]:
    """解析 GBF 数据表；未知表直接报错，避免静默写出空数据。"""
    if key not in GBF.catalogs:
        msg = f"GBF 不认识数据表：{key}"
        raise TableError(msg)
    rows = parse_tabx(payload)
    if key == "characters":
        return _ssr_only([character.to_dict() for character in build_characters(rows)])
    if key == "weapons":
        return _ssr_only([weapon.to_dict() for weapon in build_weapons(rows)])
    return _ssr_only([summon.to_dict() for summon in build_summons(rows)])


def parse_ability_page(html: str) -> dict[str, list[dict[str, object]]]:
    """角色页 HTML → 奥义 / 技能 / 被动。"""
    return abilities_to_json(parse_abilities(html))


def _char_thumb_id(match: re.Match[str]) -> int:
    return int(match.group(1))


def _char_thumb_name(match: re.Match[str]) -> str:
    return f"{int(match.group(1))}_{int(match.group(2)):02d}.jpg"


def _item_thumb_id(match: re.Match[str]) -> int:
    return int(match.group(1))


def _item_thumb_name(match: re.Match[str]) -> str:
    return f"{int(match.group(1))}.jpg"


def _upload_key(catalog: str, local_name: str) -> str:
    return f"{catalog}/M_{local_name}"


GBF = GameSpec(
    key="gbf",
    host=HOST,
    catalogs={
        "characters": CatalogSpec(
            key="characters",
            table_page="Data:角色列表.tabx",
            record_file="characters.json",
            image_rule=ImageRule(
                prefix="M_3",
                pattern=CHAR_THUMB_PATTERN,
                id_from_match=_char_thumb_id,
                name_from_match=_char_thumb_name,
            ),
            image_prefix="M_3",
        ),
        "weapons": CatalogSpec(
            key="weapons",
            table_page="Data:武器列表.tabx",
            record_file="weapons.json",
            image_rule=ImageRule(
                prefix="M_1",
                pattern=ITEM_THUMB_PATTERN,
                id_from_match=_item_thumb_id,
                name_from_match=_item_thumb_name,
            ),
            image_prefix="M_1",
        ),
        "summons": CatalogSpec(
            key="summons",
            table_page="Data:召唤石列表.tabx",
            record_file="summons.json",
            image_rule=ImageRule(
                prefix="M_2",
                pattern=ITEM_THUMB_PATTERN,
                id_from_match=_item_thumb_id,
                name_from_match=_item_thumb_name,
            ),
            image_prefix="M_2",
        ),
    },
    parse_page=parse_page,
    ability_catalog="characters",
    ability_page="Char/{id}",
    parse_ability_page=parse_ability_page,
)
