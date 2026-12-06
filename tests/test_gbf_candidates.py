"""配队候选池（P0）：按属性/定位/标签检索 SSR 角色。"""

from __future__ import annotations

from typing import Any

from huijiwiki.db import load_catalog

from qq_bot.gbf.query import find_candidates
from qq_bot.tools.gbf_tool import format_candidates


def _record(
    cid: int,
    name: str,
    *,
    element: str = "水",
    roles: list[str] | None = None,
    tags: list[str] | None = None,
) -> dict[str, Any]:
    return {
        "id": cid,
        "name": name,
        "name_jp": "",
        "name_en": "",
        "title_jp": f"{name}的头衔",
        "aliases": [],
        "search_text": name.lower(),
        "rarity": "SSR",
        "element": element,
        "roles": roles or [],
        "tags": tags or [],
        "tag_counts": {},
        "ability_revid": 0,
        "abilities": {},
    }


async def test_candidates_filter_by_element_and_role(db) -> None:
    await load_catalog(
        db,
        [
            _record(1, "莉莉", roles=["治疗", "辅助"], tags=["回复", "奥义加速"]),
            _record(2, "尤艾尔", element="火", roles=["输出"]),
            _record(3, "罗塞塔", roles=["辅助"], tags=["回复"]),
        ],
        data_version="test",
    )
    rows = await find_candidates(db, element="水", roles=["治疗"])
    assert [row["name"] for row in rows] == ["莉莉"]

    rows = await find_candidates(db, element="水", roles=["辅助"])
    names = [row["name"] for row in rows]
    assert names == ["莉莉", "罗塞塔"]  # 命中 2 个定位的排前面


async def test_candidates_filter_by_tag(db) -> None:
    await load_catalog(
        db,
        [
            _record(1, "莉莉", tags=["回复", "奥义加速"]),
            _record(2, "罗塞塔", tags=["回复"]),
            _record(3, "阿露露麦雅", tags=["追击"]),
        ],
        data_version="test",
    )
    rows = await find_candidates(db, tags=["回复"])
    assert [row["name"] for row in rows] == ["莉莉", "罗塞塔"]


async def test_candidates_without_filters_returns_ssr(db) -> None:
    await load_catalog(
        db,
        [_record(1, "莉莉"), _record(2, "尤艾尔", element="火")],
        data_version="test",
    )
    rows = await find_candidates(db, limit=10)
    assert {row["name"] for row in rows} == {"莉莉", "尤艾尔"}


def test_format_candidates_lists_roles_and_tags() -> None:
    text = format_candidates(
        [
            {
                "name": "莉莉",
                "element": "水",
                "rarity": "SSR",
                "roles": ["治疗", "辅助"],
                "tags": ["回复", "奥义加速", "追击", "暴击", "其他"],
                "title_jp": "氷国の希望",
            }
        ],
        element="水",
        roles=["治疗"],
    )
    assert "按「水、治疗」筛出 1 个 SSR 角色" in text
    assert "- 莉莉（水 SSR · 治疗/辅助） 氷国の希望" in text
    assert "标签：回复、奥义加速、追击、暴击" in text
    assert "gbf_lookup" in text
