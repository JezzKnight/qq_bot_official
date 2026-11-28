"""GBF（碧蓝幻想）适配器：角色总表 + 280x160 缩略图。

站点：https://gbf.huijiwiki.com，数据页在 ``Data:`` 命名空间（ns 3500）。
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field

from huijiwiki.adapter import GameSpec, ImageRule
from huijiwiki.games.gbf_pages import abilities_to_json, parse_abilities
from huijiwiki.tabx import TableError, clean_cell, parse_tabx

HOST = "https://gbf.huijiwiki.com"

_SPLIT_ALIAS = re.compile(r"[;|]")

#: ``M_3040007000_01.jpg`` → 角色 3040007000 的第 1 形态缩略图
THUMB_PATTERN = re.compile(r"^M_(\d+)_(\d{2})\.jpg$")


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


def _splits(values: list[str]) -> list[str]:
    seen: list[str] = []
    for raw in values:
        for part in _SPLIT_ALIAS.split(raw or ""):
            name = part.strip()
            if name and name not in seen:
                seen.append(name)
    return seen


def _int_text(value: str) -> str:
    return clean_cell(value).replace(",", "")


def build_characters(rows: list[dict[str, str]]) -> list[Character]:
    """把角色表行转成 ``Character``（字段缺失不报错，保持空串）。"""
    characters: list[Character] = []
    for row in rows:
        raw_id = clean_cell(row.get("id", ""))
        if not raw_id.isdigit():
            continue
        name = clean_cell(row.get("name_chs", "")) or clean_cell(row.get("name_jp", ""))
        character = Character(
            id=int(raw_id),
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
        character.search_text = " ".join(
            part.strip()
            for part in (
                character.name,
                character.name_jp,
                character.name_en,
                character.title_jp,
                character.cv,
                *character.aliases,
            )
            if part and part.strip()
        ).lower()
        characters.append(character)
    return characters


def parse_page(key: str, payload: bytes) -> list[dict[str, object]]:
    """解析 GBF 数据表；未知表直接报错，避免静默写出空数据。"""
    if key != "characters":
        msg = f"GBF 不认识数据表：{key}"
        raise TableError(msg)
    return [character.to_dict() for character in build_characters(parse_tabx(payload))]


def parse_ability_page(html: str) -> dict[str, list[dict[str, object]]]:
    """角色页 HTML → 奥义 / 技能 / 被动。"""
    return abilities_to_json(parse_abilities(html))


def _thumb_id(match: re.Match[str]) -> int:
    return int(match.group(1))


def _thumb_name(match: re.Match[str]) -> str:
    return f"{int(match.group(1))}_{int(match.group(2)):02d}.jpg"


GBF = GameSpec(
    key="gbf",
    host=HOST,
    pages={"characters": "Data:角色列表.tabx"},
    parse_page=parse_page,
    record_id_field="id",
    ability_page="Char/{id}",
    parse_ability_page=parse_ability_page,
    image_rule=ImageRule(
        prefix="M_",
        pattern=THUMB_PATTERN,
        id_from_match=_thumb_id,
        name_from_match=_thumb_name,
    ),
)
