"""GBF 数据集（.tabx）解析：把 wiki 的表格 JSON 变成可检索的角色记录。"""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field
from typing import Any

_DATE_PREFIX = re.compile(r"^##")
_WIKILINK = re.compile(r"\[\[(?:[^|\]]*\|)?([^\]]+)\]\]")
_SPLIT_ALIAS = re.compile(r"[;|]")


class TableError(ValueError):
    """表格内容不是预期的 .tabx JSON。"""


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


def parse_tabx(payload: bytes) -> list[dict[str, str]]:
    """解析 ``Data:xxx.tabx`` 的 raw JSON。

    行有两种形态：字典（武器表）与数组（角色表，列名在 ``schema.fields``）。
    首行可能是「类型行」（单元格是「数值/字符串」），按 id 是否为整数剔除。
    """
    try:
        doc = json.loads(payload)
    except json.JSONDecodeError as exc:
        msg = f".tabx 不是合法 JSON：{exc}"
        raise TableError(msg) from exc
    rows = doc.get("data")
    if not isinstance(rows, list) or not rows:
        msg = ".tabx 缺少 data 数组"
        raise TableError(msg)
    fields = [
        str(field.get("name", ""))
        for field in (doc.get("schema") or {}).get("fields", [])
        if isinstance(field, dict)
    ]
    parsed: list[dict[str, str]] = []
    for row in rows:
        mapped = _row_to_dict(row, fields)
        if mapped is None:
            continue
        if not _cell(mapped.get("id", "")).isdigit():
            continue
        parsed.append({key: _cell(value) for key, value in mapped.items()})
    return parsed


def _row_to_dict(row: object, fields: list[str]) -> dict[str, object] | None:
    if isinstance(row, dict):
        return row
    if isinstance(row, list) and fields:
        return dict(zip(fields, row, strict=False))
    return None


def _cell(value: Any) -> str:
    if value is None:
        return ""
    text = str(value).strip()
    return _DATE_PREFIX.sub("", _WIKILINK.sub(r"\1", text)).strip()


def _splits(values: list[str]) -> list[str]:
    seen: list[str] = []
    for raw in values:
        for part in _SPLIT_ALIAS.split(raw or ""):
            name = part.strip()
            if name and name not in seen:
                seen.append(name)
    return seen


def _int_text(value: str) -> str:
    return _cell(value).replace(",", "")


def build_characters(rows: list[dict[str, str]]) -> list[Character]:
    """把角色表行转成 ``Character``（字段缺失不报错，保持空串）。"""
    characters: list[Character] = []
    for row in rows:
        raw_id = _cell(row.get("id", ""))
        if not raw_id.isdigit():
            continue
        aliases = _splits([row.get("nickname", ""), row.get("search_nickname", "")])
        name = _cell(row.get("name_chs", "")) or _cell(row.get("name_jp", ""))
        char = Character(
            id=int(raw_id),
            name=name,
            name_jp=_cell(row.get("name_jp", "")),
            name_en=_cell(row.get("name_en", "")),
            title_jp=_cell(row.get("title_jp", "")),
            aliases=aliases,
            cv=_cell(row.get("cv", "")),
            rarity=_cell(row.get("rarity", "")),
            element=_cell(row.get("element", "")),
            type=_cell(row.get("type", "")),
            race=_cell(row.get("race", "")),
            gender=_cell(row.get("gender", "")),
            weapon=_cell(row.get("weapon", "")),
            max_hp=_int_text(row.get("max_hp", "")),
            max_atk=_int_text(row.get("max_atk", "")),
            flb_hp=_int_text(row.get("flb_hp", "")),
            flb_atk=_int_text(row.get("flb_atk", "")),
            release_date=_cell(row.get("release_date", "")),
            page=f"Char/{raw_id}",
        )
        char.search_text = _search_text(char)
        characters.append(char)
    return characters


def _search_text(char: Character) -> str:
    parts = [
        char.name,
        char.name_jp,
        char.name_en,
        char.title_jp,
        char.cv,
        *char.aliases,
    ]
    return " ".join(p.strip() for p in parts if p and p.strip()).lower()


def characters_to_json(characters: list[Character]) -> str:
    return json.dumps([asdict(c) for c in characters], ensure_ascii=False, indent=1)
