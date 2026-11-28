"""GBF 角色页解析：fixture 来自真实页面（莉莉 3040007000）。"""

from __future__ import annotations

from pathlib import Path

from huijiwiki.games.gbf import parse_ability_page
from huijiwiki.games.gbf_pages import parse_abilities

FIXTURE = Path(__file__).parent / "fixtures" / "char_3040007000.html"


def _html() -> str:
    return FIXTURE.read_text(encoding="utf-8")


def test_sections_split_into_kinds() -> None:
    payload = parse_abilities(_html())
    assert set(payload) == {"ougi", "skill", "passive"}
    assert len(payload["ougi"]) == 2
    assert len(payload["skill"]) == 3
    assert len(payload["passive"]) == 3


def test_names_prefer_chinese_and_fall_back_to_japanese() -> None:
    abilities = parse_abilities(_html())["skill"]
    first = abilities[0]
    assert first.name_chs == "冰晶结界"
    assert first.name_jp == "氷晶結界"
    # name_chs 的 tooltips 不应该污染中文名
    assert "氷晶" not in first.name_chs


def test_cooldown_labels_are_structured() -> None:
    first = parse_abilities(_html())["skill"][0]
    assert first.cooldown.startswith("初期 10回合")
    labels = [item["label"] for item in first.cooldown_levels]
    assert any("55级" in label or "90级" in label for label in labels)
    assert all(item["value"] for item in first.cooldown_levels)


def test_segments_keep_inline_status_icons_in_order() -> None:
    skill = parse_abilities(_html())["skill"][0]
    kinds = [piece["t"] for piece in skill.segments]
    assert "status" in kinds
    status_at = kinds.index("status")
    assert kinds[status_at - 1] == "text"
    # 保序片段拼回去应该等于纯文本
    rebuilt = "".join(
        piece["text"]
        if piece["t"] == "text"
        else piece["name"]
        if piece["t"] == "status"
        else "\n"
        for piece in skill.segments
    )
    assert rebuilt.replace("\n", "") == skill.desc.replace("\n", "")


def test_icons_are_absolute_urls() -> None:
    first = parse_abilities(_html())["ougi"][0]
    assert first.icon_url.startswith("https://")
    assert first.icon_file.endswith((".png", ".jpg"))


def test_parse_ability_page_is_json_ready() -> None:
    payload = parse_ability_page(_html())
    assert isinstance(payload["skill"][0], dict)
    assert payload["skill"][0]["kind"] == "skill"
    assert payload["skill"][0]["sort"] == 1
