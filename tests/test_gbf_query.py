"""GBF 目录数据的只读查询（入库由 huijiwiki 包负责，这里直接用夹具灌数据）。"""

from __future__ import annotations

from typing import Any

from huijiwiki.db import load_catalog

from qq_bot.gbf.query import fetch_abilities, fetch_character, find_character


def _record(
    cid: int,
    name: str,
    *,
    name_jp: str = "",
    aliases: list[str] | None = None,
    abilities: dict[str, list[dict[str, Any]]] | None = None,
) -> dict[str, Any]:
    return {
        "id": cid,
        "name": name,
        "name_jp": name_jp,
        "name_en": "",
        "title_jp": "",
        "aliases": aliases or [],
        "search_text": " ".join([name, name_jp, *(aliases or [])]).lower(),
        "rarity": "SSR",
        "element": "水",
        "ability_revid": 100 if abilities else 0,
        "abilities": abilities or {},
    }


def _skill(name: str, index: int = 1) -> dict[str, Any]:
    return {
        "sort": index,
        "name_chs": name,
        "name_jp": "",
        "cooldown": "7回合",
        "desc": f"{name} 的效果说明",
        "segments": [{"t": "text", "text": f"{name} 的效果说明"}],
        "statuses": [],
    }


async def test_find_character_exact_jp_alias_and_fuzzy(db) -> None:
    await load_catalog(
        db,
        [
            _record(
                3040007000,
                "莉莉",
                name_jp="リリィ",
                aliases=["lily"],
                abilities={"ougi": [_skill("冰封视象")]},
            ),
            _record(3040001000, "露莉亚"),
        ],
        data_version="v1",
    )

    assert (await find_character(db, "莉莉"))[0]["character_id"] == 3040007000
    assert (await find_character(db, "リリィ"))[0]["character_id"] == 3040007000
    assert (await find_character(db, "LILY"))[0]["character_id"] == 3040007000
    assert (await find_character(db, "露莉"))[0]["character_id"] == 3040001000
    assert await find_character(db, "") == []


async def test_fetch_character_includes_abilities(db) -> None:
    await load_catalog(
        db,
        [
            _record(
                3040007000,
                "莉莉",
                abilities={
                    "ougi": [_skill("冰封视象")],
                    "skill": [_skill("冰晶结界", 1), _skill("冰封狂风", 2)],
                },
            )
        ],
        data_version="v1",
    )

    character = await fetch_character(db, 3040007000)
    assert character is not None
    assert character["name"] == "莉莉"
    assert [item["name_chs"] for item in character["abilities"]] == [
        "冰封视象",
        "冰晶结界",
        "冰封狂风",
    ]
    assert await fetch_character(db, 999) is None

    skills = await fetch_abilities(db, 3040007000)
    assert len(skills) == 3
    assert skills[0]["cooldown"] == "7回合"
