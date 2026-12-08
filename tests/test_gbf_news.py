"""更新记录查询的离线测试：日期归一、要点拼装、配图挑选。"""

from __future__ import annotations

import pytest

from qq_bot.gbf.news import describe, item_thumb_target, normalize_date, thumb_targets


def test_normalize_date_variants() -> None:
    assert normalize_date("2026-11-28") == "2026-11-28"
    assert normalize_date("2026年11月28日") == "2026-11-28"
    assert normalize_date("2026/11/28") == "2026-11-28"
    assert normalize_date("11月28日") is None
    assert normalize_date("2026-02-30") is None
    assert normalize_date("") is None


DAY = {
    "date": "2026-11-30",
    "sections": [
        {
            "title": "新角色",
            "items": [
                {
                    "kind": "character",
                    "id": 3040687000,
                    "count": 1,
                    "label": "",
                    "resolved": True,
                    "name": "泽塔",
                    "element": "火",
                    "rarity": "SSR",
                    "title": "真紅の穿光",
                },
                {
                    "kind": "character",
                    "id": 3040688000,
                    "count": 1,
                    "label": "",
                    "resolved": False,
                },
            ],
        },
        {
            "title": "新武器",
            "items": [
                {
                    "kind": "weapon",
                    "id": 1040622800,
                    "count": 1,
                    "label": "",
                    "resolved": True,
                    "name": "禁圣之魔腕",
                    "element": "暗",
                    "rarity": "SSR",
                    "category": "活动",
                    "weapon_kind": "铳",
                }
            ],
        },
        {
            "title": "新摹写技能",
            "items": [
                {
                    "kind": "misc",
                    "id": None,
                    "count": 3,
                    "label": "新摹写技能",
                    "resolved": False,
                }
            ],
        },
    ],
}


def test_describe_lists_facts() -> None:
    text = describe(DAY)
    assert text.startswith("2026-11-30 的更新记录：")
    assert "【新角色】2 个" in text
    assert "泽塔，火，SSR（称号「真紅の穿光」）" in text
    assert "资料同步中" in text
    assert "禁圣之魔腕，暗，SSR（活动武器，铳）" in text
    assert "【新摹写技能】3 个" in text
    # 没有名字的杂项只报数量，不重复展开
    assert text.count("新摹写技能") == 1


def test_thumb_targets_characters_first() -> None:
    targets = thumb_targets(DAY)
    assert targets[:2] == [
        {"kind": "character", "id": 3040687000, "variant": 1},
        {"kind": "weapon", "id": 1040622800, "variant": None},
    ]
    # 未解析出名字的条目不配图
    assert all(target["id"] != 3040688000 for target in targets)


def test_thumb_targets_limit() -> None:
    assert len(thumb_targets(DAY, limit=1)) == 1


def test_describe_empty_sections() -> None:
    assert describe({"date": "2026-11-28", "sections": []}) == (
        "2026-11-28 的更新记录："
    )


@pytest.mark.parametrize("raw", ["2026-13-01", "abc"])
def test_normalize_date_invalid(raw: str) -> None:
    assert normalize_date(raw) is None


def test_portrait_uses_81_variant() -> None:
    item = {"kind": "portrait", "id": 3040196000, "variant": "81", "resolved": True}
    assert item_thumb_target(item) == {
        "kind": "character",
        "id": 3040196000,
        "variant": 81,
    }


def test_uncap_picks_table_by_id_prefix() -> None:
    character = {"kind": "uncap", "id": 3040687000, "resolved": True}
    weapon = {"kind": "uncap", "id": 1040910000, "resolved": True}
    assert item_thumb_target(character)["kind"] == "character"
    assert item_thumb_target(weapon) == {
        "kind": "weapon",
        "id": 1040910000,
        "variant": None,
    }


def test_text_kinds_have_no_thumb() -> None:
    for kind in ("job", "quest", "raid", "text", "skin"):
        item = {"kind": kind, "id": None, "resolved": True}
        assert item_thumb_target(item) is None
