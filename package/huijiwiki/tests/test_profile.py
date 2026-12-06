"""配队画像：否定语境与定位阈值。"""

from __future__ import annotations

from typing import Any

from huijiwiki.games.gbf_profile import build_profile


def _abilities(
    *descriptions: str, kind: str = "skill"
) -> dict[str, list[dict[str, Any]]]:
    return {
        kind: [
            {"name_chs": "", "name_jp": "", "desc": text} for text in descriptions
        ]
    }


def test_negated_heal_is_not_a_heal_tag() -> None:
    profile = build_profile(
        _abilities("自身获得以下状态，持续1回合（回复不可）")
    )
    assert "回复" not in profile["tags"]
    assert "治疗" not in profile["roles"]


def test_healing_received_cap_is_not_a_heal_tag() -> None:
    profile = build_profile(_abilities("我方全体被回复上限+100/150/200"))
    assert "回复" not in profile["tags"]
    assert "治疗" not in profile["roles"]


def test_purify_alone_does_not_make_healer() -> None:
    profile = build_profile(_abilities("净化我方全体的弱体效果"))
    assert "净化" in profile["tags"]
    assert "治疗" not in profile["roles"]


def test_real_heal_assigns_healer() -> None:
    profile = build_profile(_abilities("回复我方全体HP（治疗上限的20%）"))
    assert "回复" in profile["tags"]
    assert "治疗" in profile["roles"]


def test_single_weak_tags_do_not_fill_all_roles() -> None:
    profile = build_profile(
        _abilities(
            "净化我方全体的弱体效果",
            "自身获得嘲讽效果",
            "自身攻击力UP",
            "赋予敌方防御力DOWN",
            "自身攻击后追击",
        )
    )
    assert "治疗" not in profile["roles"]
    assert "辅助" not in profile["roles"]
    assert "输出" not in profile["roles"]


def test_role_count_is_capped_at_three() -> None:
    profile = build_profile(
        _abilities(
            "回复我方全体HP",
            "回复自身HP",
            "自身获得嘲讽与减伤",
            "我方全体攻击力UP与属性攻击UP，并赋予预防盾",
            "赋予敌方防御力DOWN与中毒，并驱散强化效果",
            "自身攻击后追击，且暴击率UP",
        )
    )
    assert len(profile["roles"]) == 3


def test_negated_debuff_is_not_counted() -> None:
    profile = build_profile(_abilities("自身攻击力DOWN无效"))
    assert "弱体赋予" not in profile["tags"]
