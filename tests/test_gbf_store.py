"""GBF 目录数据入库与检索（跑在真实 PostgreSQL 测试库上）。"""

from __future__ import annotations

from typing import Any

from qq_bot.gbf.store import find_character, load_catalog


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


async def test_load_catalog_and_search(db) -> None:
    records = [
        _record(
            3040007000,
            "莉莉",
            name_jp="リリィ",
            aliases=["lily"],
            abilities={
                "ougi": [_skill("冰封视象")],
                "skill": [_skill("冰晶结界", 1), _skill("冰封狂风", 2)],
            },
        ),
        _record(3040001000, "露莉亚"),
    ]
    stats = await load_catalog(db, records, data_version="v1")
    assert stats.characters == 2
    assert stats.abilities == 3
    assert stats.deleted == 0

    exact = await find_character(db, "莉莉")
    assert exact[0]["character_id"] == 3040007000

    by_jp = await find_character(db, "リリィ")
    assert by_jp[0]["character_id"] == 3040007000

    by_alias = await find_character(db, "LILY")
    assert by_alias[0]["character_id"] == 3040007000

    fuzzy = await find_character(db, "露莉")
    assert fuzzy and fuzzy[0]["character_id"] == 3040001000

    assert await find_character(db, "") == []


async def test_reload_replaces_stale_rows(db) -> None:
    await load_catalog(db, [_record(100, "甲"), _record(200, "乙")], data_version="v1")
    stats = await load_catalog(
        db,
        [_record(100, "甲", abilities={"skill": [_skill("新技能")]})],
        data_version="v2",
    )
    assert stats.characters == 1
    assert stats.deleted == 1
    assert stats.abilities == 1

    row = await db.fetchrow("SELECT count(*) AS n FROM gbf_character")
    assert row["n"] == 1
    dataset = await db.fetchrow("SELECT data_version, records FROM gbf_dataset")
    assert dataset["data_version"] == "v2"
    assert dataset["records"] == 1


async def test_abilities_are_replaced_not_accumulated(db) -> None:
    base = _record(
        300, "丙", abilities={"skill": [_skill("旧一", 1), _skill("旧二", 2)]}
    )
    await load_catalog(db, [base], data_version="v1")
    newer = _record(300, "丙", abilities={"skill": [_skill("新一", 1)]})
    await load_catalog(db, [newer], data_version="v2")

    names = await db.fetch("SELECT name_chs FROM gbf_ability ORDER BY sort")
    assert [row["name_chs"] for row in names] == ["新一"]


async def test_character_delete_cascades_to_abilities(db) -> None:
    await load_catalog(
        db,
        [_record(400, "丁", abilities={"passive": [_skill("被动")]})],
        data_version="v1",
    )
    await load_catalog(db, [_record(500, "戊")], data_version="v2")
    assert await db.fetchval("SELECT count(*) FROM gbf_ability") == 0
