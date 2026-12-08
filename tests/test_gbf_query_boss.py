"""Boss / 职业查询：配队需求解析的只读入口。"""

from __future__ import annotations

from huijiwiki.db import save_boss, save_job

from qq_bot.gbf.query import fetch_boss, fetch_job, find_boss, find_job


async def test_find_boss_exact_and_fetch_actions(db) -> None:
    await save_boss(
        db,
        "Boss/光龙HL",
        "光龙HL",
        {
            "element": "光",
            "level": "200",
            "hp": "480,000,000",
            "weak_resist": ["麻痹"],
            "info": {"门票": "x"},
            "actions": [
                {
                    "sort": 0,
                    "phase": "",
                    "trigger": "满豆1",
                    "name_chs": "雷击",
                    "name_jp": "",
                    "body": "随机目标多段伤害\n赋予单体麻痹2回合",
                }
            ],
        },
    )
    rows = await find_boss(db, "光龙HL")
    assert rows[0]["boss_key"] == "Boss/光龙HL"
    boss = await fetch_boss(db, "Boss/光龙HL")
    assert boss is not None
    assert boss["weak_resist"] == ["麻痹"]
    assert boss["actions"][0]["name_chs"] == "雷击"
    assert boss["actions"][0]["trigger"] == "满豆1"


async def test_find_boss_partial_name(db) -> None:
    await save_boss(db, "Boss/光龙HL", "光龙HL", {"element": "光", "actions": []})
    await save_boss(db, "Boss/暗龙HL", "暗龙HL", {"element": "暗", "actions": []})
    rows = await find_boss(db, "光龙")
    assert [row["title"] for row in rows] == ["光龙HL"]


async def test_find_job_and_fetch_skills(db) -> None:
    await save_job(
        db,
        "剑圣",
        {
            "support": "攻击力 +50%，持续3回合",
            "base_da": "10%",
            "base_ta": "5%",
            "info": {"职业武器": "剑"},
            "skills": [
                {
                    "kind": "normal",
                    "sort": 0,
                    "name": "剑圣之证",
                    "name_chs": "剑圣之证",
                    "description": "攻击力UP",
                    "category": "主动技能",
                }
            ],
        },
    )
    rows = await find_job(db, "剑圣")
    assert rows[0]["job_key"] == "剑圣"
    job = await fetch_job(db, "剑圣")
    assert job is not None
    assert job["support"] == "攻击力 +50%，持续3回合"
    assert job["skills"][0]["name_chs"] == "剑圣之证"
