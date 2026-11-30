"""GBF 查询工具的文字排版（纯函数，不连库）。"""

from __future__ import annotations

from typing import TYPE_CHECKING

from qq_bot.gbf.images import CATALOGS, s3_key, thumb_name
from qq_bot.services.gbf_config import GbfConfig
from qq_bot.tools.context import current_pending_images, queue_image
from qq_bot.tools.gbf_tool import format_character, format_summon, format_weapon

if TYPE_CHECKING:
    from pathlib import Path


def test_format_character_groups_abilities() -> None:
    row = {
        "name": "莉莉",
        "title_jp": "氷国の希望",
        "element": "水",
        "rarity": "SSR",
        "cv": "井口裕香",
        "max_hp": "1580",
        "max_atk": "6500",
        "flb_hp": "1876",
        "flb_atk": "7720",
        "abilities": [
            {"kind": "ougi", "name_chs": "冰封视象", "description": "造成4.5倍伤害"},
            {
                "kind": "skill",
                "name_chs": "冰晶结界",
                "cooldown": "10回合",
                "description": "减伤",
            },
            {"kind": "passive", "name_chs": "闪耀", "description": "防御+5%"},
        ],
    }
    text = format_character(row)
    assert "## 莉莉（氷国の希望）" in text
    assert "水 / SSR" in text
    assert "### 奥义" in text and "### 技能" in text and "### 被动" in text
    assert "冰晶结界（CD 10回合）" in text


def test_format_weapon_hides_zero_stats() -> None:
    row = {
        "name": "禁圣之魔腕",
        "series_name": "禁禍武器",
        "element": "6",
        "kind": "7",
        "rarity": "4",
        "max_hp": "260",
        "max_atk": "2031",
        "evo4_hp": "315",
        "evo4_atk": "2453",
        "evo5_hp": "0",
        "evo5_atk": "0",
        "skill_names": ["奥义强化", "贯穿"],
    }
    text = format_weapon(row)
    assert "暗 / 铳 / SSR" in text
    assert "4★ HP 315" in text
    assert "5★" not in text  # 0/0 不展示
    assert "- 贯穿" in text


def test_format_summon_reads_nested_stats() -> None:
    row = {
        "name": "柔风兔",
        "element": "4",
        "rarity": "1",
        "category": "金币",
        "max_hp": "140",
        "max_atk": "350",
        "data": {"evo4_hp": "0", "evo4_atk": "0", "skill_name_cn": "召唤风兔"},
    }
    text = format_summon(row)
    assert "风 / N / 金币" in text
    assert "4★" not in text
    assert "召唤效果：召唤风兔" in text


def test_thumb_name_per_kind() -> None:
    assert thumb_name("character", 3040007000, 2) == "3040007000_02.jpg"
    assert thumb_name("weapon", 1040622500) == "1040622500.jpg"
    assert thumb_name("summon", 2010001000) == "2010001000.jpg"
    assert set(CATALOGS) == {"character", "weapon", "summon"}


def test_s3_key_keeps_wiki_prefix(tmp_path: Path) -> None:
    """上传用的是 ``M_`` 开头的 wiki 文件名，读取必须一致。"""
    config = GbfConfig(
        enabled=True,
        interval_hours=6.0,
        data_dir=tmp_path,
        storage_backend="s3",
        s3_endpoint="http://example.invalid:9000",
        s3_bucket="game",
        s3_region="us-east-1",
        s3_prefix="gbf",
    )
    character = s3_key(config, "character", 3040147000, 1)
    assert character == "gbf/characters/M_3040147000_01.jpg"
    assert s3_key(config, "weapon", 1040622500) == "gbf/weapons/M_1040622500.jpg"
    assert s3_key(config, "summon", 2010001000) == "gbf/summons/M_2010001000.jpg"


def test_queue_image_dedupes_and_caps() -> None:
    """同一轮同一张图只入队一次，超过上限丢弃。"""
    current_pending_images.set([])
    queue_image("a.jpg", b"1")
    queue_image("a.jpg", b"1")
    for i in range(10):
        queue_image(f"{i}.jpg", b"x")
    pending = current_pending_images.get() or []
    assert [name for name, _ in pending].count("a.jpg") == 1
    assert len(pending) == 6
