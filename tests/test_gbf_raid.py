"""副本攻略库：别名、打法筛选、下位替代与排版。"""

from __future__ import annotations

from typing import Any

from huijiwiki.db import load_catalog, save_boss

from qq_bot.gbf.playbooks import find_raid
from qq_bot.gbf.raid import normalize_playstyle
from qq_bot.gbf.team import build_team, find_alternatives
from qq_bot.tools.gbf_tool import format_alternatives, format_raid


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


async def _seed_siete(db) -> None:
    await save_boss(
        db,
        "Boss/希耶提HL",
        "希耶提HL",
        {
            "element": "风",
            "level": "275",
            "hp": "2,000,000,000",
            "party_size": "6",
            "weak_resist": ["重力", "麻痹"],
            "actions": [],
        },
    )
    await load_catalog(
        db,
        [
            _record(3040381000, "威尔纳斯", "火", ["弱体"], {"追击": 2}),
            _record(3040425000, "帕西瓦尔", "火", [], {}),
            _record(3040440000, "米迦勒", "火", [], {}),
            _record(3040039000, "艾瑟尔", "火", ["弱体"], {"破防": 1}),
            _record(3040027000, "阿妮拉", "火", ["输出"], {"弱体赋予": 1}),
            _record(3040280000, "萨缇洛斯", "火", [], {"复活": 1}),
            _record(3040274000, "莱茵哈撒", "火", ["坦克"], {"回避": 1}),
        ],
        data_version="test",
    )


async def _seed_leviathan(db) -> None:
    await save_boss(
        db,
        "Boss/利维坦·沧溟玛格纳HL",
        "利维坦·沧溟玛格纳HL",
        {
            "element": "水",
            "level": "200",
            "hp": "1,011,600,000",
            "party_size": "18",
            "weak_resist": ["睡眠"],
            "actions": [],
        },
    )
    await load_catalog(
        db,
        [
            _record(3040508000, "奥莉薇尔", "土", ["弱体", "输出"], {"追击": 1}),
            _record(3040444000, "艾米莉亚", "土", [], {"即死回避": 1}),
            _record(3040019000, "阿露露梅娅", "土", [], {"护盾": 1}),
        ],
        data_version="test",
    )


def test_find_raid_aliases() -> None:
    assert find_raid("老七") is not None
    assert find_raid("老七怎么配") is not None
    assert find_raid("老七") is not None and find_raid("老七").title == "希耶提HL"
    assert find_raid("水3.0") is not None
    assert find_raid("极巴") is not None and find_raid("极巴").title == "究极巴哈姆特HL"
    assert find_raid("不存在的副本") is None
    assert find_raid("水") is None


def test_find_raid_new_high_difficulty() -> None:
    assert find_raid("无限").title == "无限HL"
    assert find_raid("齐格飞").element == "土"
    assert find_raid("科斯莫拉").title == "科斯莫斯HL"
    assert find_raid("阿加斯提亚").element == "暗"
    assert find_raid("迪亚斯珀拉").element == "水"


def test_siete_first_turn_does_not_recommend_sun() -> None:
    """老七开场徽记会重置召唤 CD，1T 轴不能写「召唤太阳」。"""
    raid = find_raid("老七")
    assert raid is not None
    play = next(play for play in raid.plays if "1T蓝箱" in play.tags)

    rotation = "\n".join(play.rotation)
    assert "召唤 サン" not in rotation
    assert "召不出太阳" in rotation
    assert any("召唤石使用间隔重置" in line for line in raid.mechanics)


async def test_raid_returns_mechanics_and_playstyles(db) -> None:
    await _seed_siete(db)
    result = await build_team(db, boss="老七", playstyle="速刷")

    assert result["mode"] == "raid"
    assert result["element"] == "火"
    assert result["raid"]["title"] == "希耶提HL"
    assert result["raid"]["mechanics"]
    assert result["plays"]
    assert all("速刷" in play["tags"] for play in result["plays"])
    first = result["plays"][0]
    assert first["variants"]
    variant = first["variants"][0]
    assert variant["job"]
    assert len(variant["members"]) == 3
    assert variant["backline"]


def test_playstyle_aliases() -> None:
    assert "蓝箱" in normalize_playstyle("速刷蓝箱线")
    assert "1T蓝箱" in normalize_playstyle("1T")
    assert "3T蓝箱" in normalize_playstyle("3T 残业")
    assert "残业" in normalize_playstyle("残业")
    assert "solo" in normalize_playstyle("单刷")
    assert "奥义轴" in normalize_playstyle("奥义轴")
    assert "通常轴" in normalize_playstyle("通常轴")
    assert "技伤轴" in normalize_playstyle("技伤")
    assert "减速轴" in normalize_playstyle("减速")
    assert "自发" in normalize_playstyle("自发")
    assert "救援" in normalize_playstyle("修车")
    assert normalize_playstyle(None) == set()


async def test_raid_blue_chest_returns_resolved_variants(db) -> None:
    await _seed_siete(db)
    result = await build_team(db, boss="老七", playstyle="蓝箱")

    assert result["plays"]
    assert all("蓝箱" in play["tags"] for play in result["plays"])
    variants = [variant for play in result["plays"] for variant in play["variants"]]
    assert variants
    assert all(len(variant["members"]) == 3 for variant in variants)
    assert all(variant["backline"] for variant in variants)


async def test_raid_new_playstyle_returns_variants(db) -> None:
    result = await build_team(db, boss="齐格飞", playstyle="技伤")

    assert result["mode"] == "raid"
    assert result["plays"]
    assert all("技伤轴" in play["tags"] for play in result["plays"])
    variant = result["plays"][0]["variants"][0]
    assert len(variant["members"]) == 3
    assert variant["backline"]


async def test_raid_exclude_uses_curated_substitute(db) -> None:
    await _seed_siete(db)
    result = await build_team(
        db,
        boss="老七",
        playstyle="通常轴",
        exclude=["威尔纳斯", "帕西瓦尔"],
    )

    play = result["plays"][0]
    names = [member["name"] for member in play["members"]]
    assert "威尔纳斯" not in names
    assert "艾瑟尔" in names
    assert any("艾瑟尔" in warning for warning in play["warnings"])
    assert any("没有下位替代" in warning for warning in play["warnings"])


async def test_raid_fa_filter_only_returns_fa_plays(db) -> None:
    await _seed_leviathan(db)
    result = await build_team(db, boss="水3.0", playstyle="FA")

    assert result["plays"]
    assert all("FA" in play["tags"] for play in result["plays"])
    assert len(result["plays"]) >= 2


async def test_raid_off_element_warns(db) -> None:
    await _seed_siete(db)
    result = await build_team(db, boss="老七", element="水")
    assert any("通常用火属性" in note for note in result["assumptions"])


async def test_unknown_raid_falls_back_to_generic(db) -> None:
    result = await build_team(db, boss="光龙HL", playstyle="FA")
    assert result.get("mode") != "raid"
    assert any("还没有攻略库" in note for note in result["assumptions"])


async def test_alternatives_use_curated_raid_substitutes(db) -> None:
    await _seed_siete(db)
    result = await find_alternatives(db, "威尔纳斯")

    names = [item["name"] for item in result["alternatives"]]
    assert "艾瑟尔" in names
    assert "美杜莎" in names
    assert "希耶提HL" in result["source"]
    text = format_alternatives(result)
    assert "按攻略库" in text
    assert "艾瑟尔" in text


async def test_alternatives_respect_explicit_other_element(db) -> None:
    await _seed_siete(db)
    result = await find_alternatives(db, "威尔纳斯", element="水")
    assert "source" not in result
    assert result["alternatives"] == []


async def test_alternatives_report_no_curated_substitute(db) -> None:
    await _seed_siete(db)
    result = await find_alternatives(db, "帕西瓦尔")

    assert result["alternatives"] == []
    assert "没有下位替代" in result["note"]
    assert "没有下位替代" in format_alternatives(result)


def test_format_raid_renders_template() -> None:
    text = format_raid(
        {
            "raid": {
                "title": "希耶提HL",
                "difficulty": "高难",
                "element": "风",
                "level": "275",
                "party_size": 6,
                "hp": "20亿",
                "weak_resist": ["麻痹"],
                "mechanics": ["剑光最大 5 层"],
                "counter": "火",
            },
            "plays": [
                {
                    "name": "通常轴（狂战士）",
                    "tags": ["速刷", "手操"],
                    "summary": "高 DPT 通常轴",
                    "job": "狂战士",
                    "job_note": "主手虚诈之挂链",
                    "members": [
                        {
                            "name": "威尔纳斯",
                            "element": "火",
                            "roles": ["弱体"],
                            "why": "超高 DPT",
                        }
                    ],
                    "backline": [
                        {"name": "萨缇洛斯", "element": "火", "roles": []}
                    ],
                    "warnings": ["「米迦勒」→「阿妮拉」"],
                    "rotation": ["起手暖机"],
                    "checks": ["7777 万 DPT"],
                    "tips": ["可当 FA 骨架"],
                }
            ],
            "extra": [{"name": "帕西瓦尔"}],
            "assumptions": ["按全图鉴推荐"],
        }
    )

    assert "希耶提HL" in text
    assert "剑光最大 5 层" in text
    assert "打法：通常轴（狂战士）" in text
    assert "主角：狂战士" in text
    assert "威尔纳斯" in text
    assert "后排" in text
    assert "调整" in text
    assert "额外要求：帕西瓦尔" in text


def test_format_raid_renders_variants() -> None:
    text = format_raid(
        {
            "raid": {"title": "希耶提HL", "element": "风", "counter": "火"},
            "plays": [
                {
                    "name": "1T 蓝箱 FA（最速到线）",
                    "tags": ["速刷", "蓝箱", "1T蓝箱"],
                    "summary": "1T 到 400 万贡献线",
                    "variants": [
                        {
                            "name": "神石 起源枪兵（ルミナス槍）",
                            "job": "起源枪兵",
                            "note": "1T 到线",
                            "members": [
                                {"name": "泽塔", "element": "火", "roles": []},
                                {"name": "帕西瓦尔", "element": "火", "roles": []},
                            ],
                            "backline": [
                                {"name": "芙劳", "element": "火", "roles": []}
                            ],
                            "warnings": [],
                        }
                    ],
                }
            ],
            "assumptions": [],
        }
    )

    assert "编成：神石 起源枪兵（ルミナス槍）（起源枪兵）" in text
    assert "泽塔" in text
    assert "后排：芙劳" in text
