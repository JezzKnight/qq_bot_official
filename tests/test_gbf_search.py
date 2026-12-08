"""GBF 社区检索：查询规划要覆盖宽查询与 2T/3T 变体。"""

from __future__ import annotations

from qq_bot.tools.gbf_search_tool import build_queries


def test_build_queries_includes_broad_and_speed_variants() -> None:
    queries = build_queries("老七", "速刷蓝箱线")

    assert "碧蓝幻想 老七 速刷蓝箱线 阵容" in queries
    assert "碧蓝幻想 老七 速刷蓝箱线 到线" in queries
    assert "碧蓝幻想 老七 2T 到线 阵容" in queries
    assert "碧蓝幻想 老七 3T 到线 阵容" in queries
    assert any("site:bbs.nga.cn" in query for query in queries)


def test_build_queries_keeps_generic_queries_for_non_speed() -> None:
    queries = build_queries("极巴", "手操")

    assert "碧蓝幻想 极巴 手操 阵容" in queries
    assert "碧蓝幻想 极巴 手操 作业" in queries
    assert "碧蓝幻想 极巴 2T 到线 阵容" not in queries


def test_build_queries_empty_boss() -> None:
    assert build_queries("", "速刷") == []
