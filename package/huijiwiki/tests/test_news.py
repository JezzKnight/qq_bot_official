"""新闻页解析的离线测试（不联网）。"""

from __future__ import annotations

import pytest

from huijiwiki.feeds.news import page_of, parse_news_page

SAMPLE = """<noinclude>{{更新记录}}</noinclude>
===2026年11月30日===
{{更新标题|新角色}}
{{列表
|{{Item|3040687000|m}}
|{{Item|3040688000|m}}
}}
{{更新标题|新武器}}
{{列表
|{{Item|1040622800|m}}
|{{Item|1040221800|m}}
}}
{{更新标题|新摹写技能}}
{{列表
|[[file:Learning_ability_201.png|link=摹写技能#摹写技能列表]]
|[[file:Learning_ability_202.png|link=摹写技能#摹写技能列表]]
|[[file:Learning_ability_203.png|link=摹写技能#摹写技能列表]]
}}
<noinclude>{{更新记录|结束}}</noinclude>
"""


def test_parse_sections_and_kinds() -> None:
    day = parse_news_page(SAMPLE, date="2026-11-30")
    assert [section.title for section in day.sections] == [
        "新角色",
        "新武器",
        "新摹写技能",
    ]
    characters = day.sections[0].items
    assert [(item.kind, item.item_id) for item in characters] == [
        ("character", 3040687000),
        ("character", 3040688000),
    ]
    weapons = day.sections[1].items
    assert [item.kind for item in weapons] == ["weapon", "weapon"]


def test_parse_misc_counts_files() -> None:
    day = parse_news_page(SAMPLE, date="2026-11-30")
    misc = day.sections[2].items[0]
    assert misc.kind == "misc"
    assert misc.count == 3
    assert misc.label == "摹写技能"  # 链接里的 #锚点会被去掉


def test_parse_dedupes_ids() -> None:
    text = "{{更新标题|新武器}}{{列表|{{Item|1040622800|m}}|{{Item|1040622800|m}}}}"
    day = parse_news_page(text, date="2026-11-28")
    assert len(day.sections[0].items) == 1


def test_parse_empty_page_raises() -> None:
    with pytest.raises(ValueError, match="没有可识别"):
        parse_news_page("<noinclude>{{更新记录}}</noinclude>", date="2026-11-28")


def test_page_of_builds_title() -> None:
    assert page_of("2026-11-30") == "News/2026/1130"
    with pytest.raises(ValueError, match="YYYY-MM-DD"):
        page_of("2026-11")


MULTI = """===2021年3月10日===
{{更新标题|新武器}}
{{列表|{{Item|1030108700|m}}}}
{{更新标题|新职业}}
{{列表|[[file:s_280301.jpg|link=假面舞者]]}}
{{更新标题|新皮肤}}
{{列表|{{Item|3710162000|m}}}}
{{更新标题|新立绘}}
{{列表|{{Item|3040196000|n=湿婆|m|pos=81}}}}
{{更新标题|新副本}}
{{列表|{{raid|305331|m2}}}}
{{更新标题|新形态}}
{{列表|{{Item|1040001000_un|m}}}}
{{更新标题|新上限解放}}
{{列表|{{Item|1040910000|n=一期一振|m}}}}
{{更新标题|整体}}
*商店库存{{Item|黑钢}}增加1个
"""


def test_parse_all_section_kinds() -> None:
    day = parse_news_page(MULTI, date="2021-03-10")
    kinds = {
        section.title: [
            (item.kind, item.item_id, item.name_hint, item.variant)
            for item in section.items
        ]
        for section in day.sections
    }
    assert kinds["新武器"] == [("weapon", 1030108700, "", "")]
    assert kinds["新职业"] == [("job", None, "", "")]  # 名字在链接里
    assert day.sections[1].items[0].label == "假面舞者"
    assert kinds["新皮肤"] == [("skin", 3710162000, "", "")]
    assert kinds["新立绘"] == [("portrait", 3040196000, "湿婆", "81")]
    assert kinds["新副本"] == [("raid", 305331, "", "")]
    assert kinds["新形态"] == [("form", 1040001000, "", "un")]
    assert kinds["新上限解放"] == [("uncap", 1040910000, "一期一振", "")]
    assert kinds["整体"] == [("text", None, "", "")]
    assert day.sections[-1].items[0].label == "商店库存黑钢增加1个"
