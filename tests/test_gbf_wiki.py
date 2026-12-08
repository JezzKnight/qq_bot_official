"""副本 wiki 原文取数与排版：只测纯函数，不联网。"""

from __future__ import annotations

from qq_bot.gbf.names import resolve_raid_title
from qq_bot.gbf.wiki import WikiSection, extract_sections
from qq_bot.tools.gbf_boss_tool import format_boss


def test_resolve_raid_title_aliases() -> None:
    assert resolve_raid_title("老七") == "希耶提HL"
    assert resolve_raid_title("柯姐") == "科斯莫斯HL"
    assert resolve_raid_title("水机神") == "迪亚斯珀拉HL"
    assert resolve_raid_title("希耶提HL") == "希耶提HL"


def test_extract_sections_does_not_duplicate_nested_text() -> None:
    html = """
    <div class="mw-parser-output">
      <h2>攻略简述</h2>
      <p>开场会重置召唤 CD。</p>
      <h3>攻略配队</h3>
      <p>通常轴使用狂战士。</p>
      <p>奥义轴使用剑豪。</p>
    </div>
    """
    sections = extract_sections(html)

    assert [section.title for section in sections] == ["攻略简述", "攻略配队"]
    assert sections[0].text == "开场会重置召唤 CD。"
    assert "通常轴" in sections[1].text
    assert "奥义轴" in sections[1].text


def test_format_boss_includes_actions_and_source() -> None:
    boss = {
        "element": "风",
        "level": "200",
        "hp": "20亿",
        "party_size": "6",
        "weak_resist": ["麻痹"],
        "preamble": "开场锁血 10%。",
        "actions": [
            {
                "trigger": "满豆",
                "phase": "",
                "name_chs": "无限造物",
                "body": "造成大量伤害。",
            }
        ],
    }
    sections = (
        WikiSection(level=2, title="攻略简述", text="需要高 DPT。"),
        WikiSection(level=3, title="攻略配队", text="通常轴 / 奥义轴。"),
    )

    text = format_boss(title="希耶提HL", boss=boss, sections=sections)

    assert "风属性" in text
    assert "无限造物" in text
    assert "需要高 DPT" in text
    assert "通常轴 / 奥义轴" in text
    assert "来源：https://gbf.huijiwiki.com/wiki/Boss/希耶提HL" in text
