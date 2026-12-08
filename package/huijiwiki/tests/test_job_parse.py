"""主角职业页解析：职业信息 + 主角技能。"""

from __future__ import annotations

from huijiwiki.feeds.job import parse_job_page

PAGE = """{{职业信息
|职业中文名=剑圣
|职业日文名=剣聖
|职业英文名=Sword Master
|所需JP=2500
|说明中文=使用刀剑的进阶职业
|职业武器=1040001000
|基础DA=5%
|基础TA=3%
|精通奖励={{s|攻击力UP}}
|级别奖励总计=HP+500
|应援效果=全体攻击力+5%
}}
{{主角技能
|s=1
|name=剑神解放
|name_chs=剑神解放
|cd=10回合
|desc=自身攻击力大幅UP
}}
{{主角技能
|s=2
|name=剑神共鸣
|cd={{label|由主手武器决定}}
|desc=队伍全体连击率UP
}}
==Limit技能==
{{主角技能
|name=斩钉截铁
|name_chs=斩钉截铁
|cd=6回合
|desc=单体伤害
}}
"""


def test_parse_job_info() -> None:
    record = parse_job_page(PAGE)
    assert record["jp_cost"] == "2500"
    assert record["desc_chs"] == "使用刀剑的进阶职业"
    assert record["base_da"] == "5%"
    assert record["weapon_id"] == "1040001000"
    assert record["mastery"] == "攻击力UP"


def test_parse_job_skills() -> None:
    record = parse_job_page(PAGE)
    skills = record["skills"]
    assert [skill["kind"] for skill in skills] == ["normal", "normal", "limit"]
    assert skills[0]["name_chs"] == "剑神解放"
    assert skills[0]["cd"] == "10回合"
    assert skills[1]["name"] == "剑神共鸣"
    assert skills[1]["cd"] == "由主手武器决定"
    assert skills[2]["name_chs"] == "斩钉截铁"
