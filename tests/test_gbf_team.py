"""配队推荐：需求解析、组队打分、下位替代。"""

from __future__ import annotations

from typing import Any

from huijiwiki.db import load_catalog, save_boss, save_job

from qq_bot.gbf.team import (
    _as_list,
    _boss_required_tags,
    _counts,
    _is_excluded,
    _match_name,
    build_team,
    find_alternatives,
)


def _record(
    cid: int,
    name: str,
    element: str,
    roles: list[str],
    tag_counts: dict[str, int],
) -> dict[str, Any]:
    return {
        "id": cid,
        "name": name,
        "name_jp": "",
        "name_en": "",
        "title_jp": "",
        "aliases": [],
        "search_text": name.lower(),
        "rarity": "SSR",
        "element": element,
        "roles": roles,
        "tags": sorted(tag_counts, key=lambda tag: (-tag_counts[tag], tag)),
        "tag_counts": tag_counts,
        "abilities": {},
    }


async def _load_water_team(db) -> None:
    await load_catalog(
        db,
        [
            _record(1, "莉莉", "水", ["治疗"], {"回复": 2, "净化": 1}),
            _record(2, "卡塔莉娜", "水", ["坦克"], {"嘲讽": 1, "减伤": 2}),
            _record(3, "罗塞塔", "水", ["辅助"], {"攻刃": 2, "预防盾": 1}),
            _record(4, "席尔瓦", "水", ["输出"], {"追击": 2, "暴击": 1}),
            _record(5, "尤艾尔", "火", ["输出"], {"追击": 2}),
        ],
        data_version="test",
    )


async def test_team_covers_needs_and_excludes(db) -> None:
    await _load_water_team(db)
    await save_job(db, "剑圣", {"support": "攻击力 +50%，持续3回合", "skills": []})

    result = await build_team(db, element="水", exclude=["席尔瓦"])

    names = [member["name"] for member in result["members"]]
    assert len(names) == 3
    assert "席尔瓦" not in names
    assert "莉莉" in names
    assert {member["element"] for member in result["members"]} == {"水"}
    assert result["job"]["name"] == "剑圣"


async def test_boss_sets_counter_element_and_requirements(db) -> None:
    await save_boss(
        db,
        "Boss/光龙HL",
        "光龙HL",
        {
            "element": "光",
            "weak_resist": ["麻痹"],
            "actions": [
                {
                    "sort": 0,
                    "phase": "",
                    "trigger": "满豆1",
                    "name_chs": "雷击",
                    "name_jp": "",
                    "body": "随机目标多段伤害\n赋予单体麻痹2回合",
                }
            ],
        },
    )
    await load_catalog(
        db,
        [
            _record(1, "暗奶", "暗", ["治疗"], {"回复": 2, "净化": 1}),
            _record(2, "光奶", "光", ["治疗"], {"回复": 2, "净化": 1}),
            _record(3, "暗坦", "暗", ["坦克"], {"减伤": 2}),
            _record(4, "暗辅", "暗", ["辅助"], {"攻刃": 2}),
            _record(5, "暗输", "暗", ["输出"], {"追击": 2, "暴击": 1}),
        ],
        data_version="test",
    )

    result = await build_team(db, boss="光龙HL")

    assert result["element"] == "暗"
    assert "净化" in result["boss"]["required_tags"]
    assert "减伤" in result["boss"]["required_tags"]
    assert {member["element"] for member in result["members"]} == {"暗"}
    assert any("补足机制需求" in member["reason"] for member in result["members"])


async def test_missing_boss_falls_back_to_explicit_element(db) -> None:
    await _load_water_team(db)
    result = await build_team(db, boss="不存在的Boss", element="水")
    assert result["boss"] is None
    assert any("不存在的Boss" in note for note in result["assumptions"])


async def test_must_include_off_element_character(db) -> None:
    await _load_water_team(db)
    result = await build_team(db, element="水", must_include=["尤艾尔"])
    names = [member["name"] for member in result["members"]]
    assert "尤艾尔" in names
    assert any("尤艾尔" in note for note in result["assumptions"])


async def test_alternatives_rank_same_role_and_note_loss(db) -> None:
    await load_catalog(
        db,
        [
            _record(1, "水奶", "水", ["治疗"], {"回复": 2, "净化": 1}),
            _record(2, "苏丝雅", "水", ["治疗"], {"回复": 1, "净化": 1}),
            _record(3, "罗塞塔", "水", ["辅助"], {"回复": 1}),
            _record(4, "火奶", "火", ["治疗"], {"回复": 2}),
        ],
        data_version="test",
    )

    result = await find_alternatives(db, "水奶", limit=2)

    assert result["target"]["name"] == "水奶"
    assert result["alternatives"][0]["name"] == "苏丝雅"
    assert result["alternatives"][0]["missing_tags"] == []


async def test_alternatives_respect_exclude(db) -> None:
    await load_catalog(
        db,
        [
            _record(1, "水奶", "水", ["治疗"], {"回复": 2, "净化": 1}),
            _record(2, "苏丝雅", "水", ["治疗"], {"回复": 1, "净化": 1}),
            _record(3, "罗塞塔", "水", ["辅助"], {"回复": 1}),
        ],
        data_version="test",
    )

    result = await find_alternatives(db, "水奶", exclude=["苏丝雅"], limit=2)

    names = [item["name"] for item in result["alternatives"]]
    assert "苏丝雅" not in names
    assert names[0] == "罗塞塔"
    assert "净化" in result["alternatives"][0]["missing_tags"]


async def test_unknown_character_returns_empty(db) -> None:
    result = await find_alternatives(db, "查无此人")
    assert result["target"] is None
    assert result["alternatives"] == []


def test_counts_parses_legacy_json_string() -> None:
    assert _counts({"tag_counts": '{"回复": 2}'}) == {"回复": 2}


def test_as_list_parses_legacy_json_string() -> None:
    assert _as_list('["麻痹", "魅惑"]') == ["麻痹", "魅惑"]
    assert _as_list(["麻痹"]) == ["麻痹"]
    assert _as_list(None) == []


def test_boss_immunity_does_not_add_requirements() -> None:
    tags = _boss_required_tags([{"body": "自身攻击力DOWN无效，麻痹免疫"}])
    assert "净化" not in tags
    assert "预防盾" not in tags
    assert "弱体免疫" not in tags


def test_boss_use_count_does_not_require_combo() -> None:
    tags = _boss_required_tags([{"body": "技能使用次数+1"}])
    assert "连击" not in tags
    assert "追击" not in tags
    assert "必TA" not in tags


def test_boss_damage_count_requires_combo() -> None:
    tags = _boss_required_tags([{"body": "一回合内造成99次伤害"}])
    assert "连击" in tags


def test_boss_ougi_seal_adds_ougi_haste() -> None:
    tags = _boss_required_tags([{"body": "赋予奥义封印"}])
    assert "奥义加速" in tags


def test_is_excluded_does_not_expand_short_names() -> None:
    assert not _is_excluded({"name": "夏"}, ["夏露露"])
    assert _is_excluded({"name": "夏露露"}, ["夏露露"])
    assert _is_excluded({"name": "夏露露（泳装）"}, ["夏露露"])


def test_match_name_does_not_shrink_longer_names() -> None:
    assert _match_name([{"name": "莉莉"}], "莉莉娅") is None
    assert _match_name([{"name": "莉莉（水）"}], "莉莉") is not None


async def test_alternatives_explicit_element_does_not_cross_elements(db) -> None:
    await load_catalog(
        db,
        [
            _record(1, "莉莉", "水", ["治疗"], {"回复": 2}),
            _record(2, "火奶", "火", ["治疗"], {"回复": 2}),
        ],
        data_version="test",
    )
    result = await find_alternatives(db, "莉莉", element="土")
    assert result["alternatives"] == []


async def test_team_caps_every_role_at_two(db) -> None:
    await load_catalog(
        db,
        [
            _record(1, "米1", "水", ["治疗", "输出"], {"回复": 2}),
            _record(2, "米2", "水", ["辅助", "输出"], {"攻刃": 2}),
            _record(3, "米3", "水", ["坦克", "输出"], {"减伤": 2}),
            _record(4, "米4", "水", ["弱体", "输出"], {"破防": 2}),
        ],
        data_version="test",
    )
    result = await build_team(db, element="水")
    counts: dict[str, int] = {}
    for member in result["members"]:
        for role in member["roles"]:
            counts[role] = counts.get(role, 0) + 1
    assert all(count <= 2 for count in counts.values())


async def test_job_prefers_offense_when_no_gap(db) -> None:
    await _load_water_team(db)
    await save_job(db, "侍", {"support": "DA UP，持续3回合", "skills": []})
    await save_job(db, "剑圣", {"support": "攻击力 +50%，持续3回合", "skills": []})
    await save_job(db, "主教", {"support": "回复力 +50%，持续3回合", "skills": []})

    result = await build_team(db, element="水")

    assert result["job"]["name"] == "剑圣"
