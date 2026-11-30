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
    assert misc.label == "新摹写技能"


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
