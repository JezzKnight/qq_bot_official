"""Boss 页解析：BOSS信息 + 特动表（参数式 / 表格式）。"""

from __future__ import annotations

from huijiwiki.feeds.boss import parse_boss_page

PREVIEW_STYLE = """{{BOSS信息
|属性颜色=土属性
|等级=200
|门票={{item|43|#1}}
|参战人数=30
|Rank=150
|主要掉落={{item|27}} 阿卡姆水晶
}}
{{特动表
|属性=土
|头=ガレヲン
|防=18
|HP=504,000,000
|CT=◆◆
|弱耐={{s|重力}}{{s|魅惑}}
|前说明={{s|无视cut}}
|阶段数=2
|阶段1=100%~41%
|阶段2=40%~0%
|满豆1={{预兆|特动中文=岛投掷|效果=全体2.5倍土属性伤害}}
|满豆2={{预兆|特动中文=扑打|效果=全体1倍土属性伤害
赋予{{s|奥义值-20%}}}}
}}
"""

TABLE_STYLE = """{{特动表
|头=四大天司
|HP=760,000,000
}}
{|class='wikitable'
|-
|{{特动|光炎}}{{N}}&{{OD}}
全体火属性伤害
|-
|{{特动|大地冲击III|Earth Crash III}}{{OD}}
三连击
|}
"""


def test_parse_preview_style() -> None:
    record = parse_boss_page(PREVIEW_STYLE)
    assert record["element"] == "土"
    assert record["level"] == "200"
    assert record["hp"] == "504,000,000"
    assert record["ct"] == "◆◆"
    assert record["defense"] == "18"
    assert record["weak_resist"] == ["重力", "魅惑"]
    assert record["party_size"] == "30"
    names = [action["name_chs"] for action in record["actions"]]
    assert names == ["岛投掷", "扑打"]
    assert record["actions"][0]["phase"] == ""
    assert "2.5倍土属性伤害" in record["actions"][0]["body"]


def test_parse_table_style_uses_trigger_templates() -> None:
    record = parse_boss_page(TABLE_STYLE)
    names = [action["name_chs"] for action in record["actions"]]
    assert "光炎" in names
    assert "大地冲击III" in names
    first = record["actions"][names.index("光炎")]
    assert "全体火属性伤害" in first["body"]


def test_parse_empty_page() -> None:
    record = parse_boss_page("普通文字，没有模板")
    assert record["actions"] == []
    assert record["hp"] == ""


def test_parse_preview_style_sets_trigger() -> None:
    record = parse_boss_page(PREVIEW_STYLE)
    assert [action["trigger"] for action in record["actions"]] == ["满豆1", "满豆2"]


def test_flatten_strips_nested_unknown_templates() -> None:
    from huijiwiki.feeds.boss import flatten

    text = flatten("{{预兆|特动中文=X|效果=获得{{未知模板|y}}效果}}")
    assert "{{" not in text
