"""配队工具的输出排版。"""

from __future__ import annotations

from qq_bot.tools.gbf_tool import format_alternatives, format_team


def test_format_team_includes_boss_job_members_and_assumptions() -> None:
    result = {
        "element": "暗",
        "boss": {
            "title": "光龙HL",
            "element": "光",
            "required_tags": ["净化", "减伤"],
            "resisted": ["麻痹"],
        },
        "job": {"name": "圣骑士", "support": "防御力 +30%", "reason": "补坦克"},
        "members": [
            {
                "name": "莉莉",
                "element": "暗",
                "roles": ["治疗", "弱体"],
                "tags": ["回复", "净化"],
                "reason": "治疗/弱体；补足机制需求：净化",
            },
            {
                "name": "卡塔莉娜",
                "element": "暗",
                "roles": ["坦克"],
                "tags": ["嘲讽", "减伤"],
                "reason": "坦克；补足机制需求：减伤",
            },
        ],
        "substitute": {
            "name": "苏丝雅",
            "element": "暗",
            "roles": ["治疗"],
            "tags": ["回复"],
            "reason": "替补；治疗",
        },
        "assumptions": ["按全图鉴推荐，不考虑你的实际持有角色。"],
    }

    text = format_team(result)

    assert "【暗队 · 针对光龙HL】" in text
    assert "机制需求：净化、减伤" in text
    assert "主角：圣骑士（补坦克）" in text
    assert "莉莉" in text
    assert "替补：苏丝雅" in text
    assert "按全图鉴推荐" in text


def test_format_team_without_boss_or_job() -> None:
    text = format_team(
        {
            "element": None,
            "boss": None,
            "job": None,
            "members": [],
            "substitute": None,
            "assumptions": [],
        }
    )
    assert "【通用队】" in text


def test_format_alternatives_notes_missing_tags() -> None:
    result = {
        "target": {"name": "莉莉", "element": "水", "roles": ["治疗"], "tags": []},
        "alternatives": [
            {
                "name": "罗塞塔",
                "element": "水",
                "roles": ["辅助"],
                "shared_tags": ["回复"],
                "missing_tags": ["净化"],
                "reason": "同为辅助；保留回复，缺净化",
            }
        ],
    }
    text = format_alternatives(result)
    assert "「莉莉」的替代" in text
    assert "罗塞塔" in text
    assert "缺净化" in text


def test_format_alternatives_unknown_target() -> None:
    text = format_alternatives({"target": None, "alternatives": []})
    assert "没有找到" in text
