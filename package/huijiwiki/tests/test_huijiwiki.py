"""平台层与 GBF 适配器的离线测试（不发网络请求）。"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest

from huijiwiki import BuildLayout, GameSpec, State, TableError, get_game, parse_tabx
from huijiwiki.build import BuildError, verify
from huijiwiki.games.gbf import GBF, THUMB_PATTERN, parse_page

if TYPE_CHECKING:
    from pathlib import Path


def test_parse_tabx_dict_rows() -> None:
    doc = {
        "schema": {"fields": [{"name": "id"}, {"name": "name"}]},
        "data": [{"id": "1", "name": "a"}, {"id": "2", "name": "b"}],
    }
    rows = parse_tabx(json.dumps(doc).encode())
    assert [r["name"] for r in rows] == ["a", "b"]


def test_parse_tabx_schema_array_rows() -> None:
    doc = {
        "schema": {
            "fields": [
                {"name": "id", "type": "number"},
                {"name": "name_chs", "type": "string"},
                {"name": "element", "type": "number"},
            ]
        },
        "data": [
            ["number", "string", "number"],
            [3040007000, "莉莉", 2],
        ],
    }
    rows = parse_tabx(json.dumps(doc).encode())
    assert len(rows) == 1
    assert rows[0] == {"id": "3040007000", "name_chs": "莉莉", "element": "2"}


def test_parse_tabx_rejects_garbage() -> None:
    with pytest.raises(TableError, match="JSON"):
        parse_tabx(b"\x89PNG")


def test_clean_cell_strips_date_prefix_and_links() -> None:
    from huijiwiki.tabx import clean_cell

    assert clean_cell("##2026-10-20") == "2026-10-20"
    assert clean_cell("[[Premium Draw|卡池]]") == "卡池"


def test_gbf_parse_page_builds_characters() -> None:
    doc = {
        "schema": {
            "fields": [
                {"name": "id"},
                {"name": "name_chs"},
                {"name": "name_jp"},
                {"name": "nickname"},
                {"name": "search_nickname"},
                {"name": "element"},
                {"name": "cv"},
                {"name": "max_hp"},
            ]
        },
        "data": [
            [
                "number",
                "string",
                "string",
                "string",
                "string",
                "number",
                "string",
                "number",
            ],
            [
                3040007000,
                "莉莉",
                "リリィ",
                "莉莉;小莉莉",
                "lily",
                2,
                "井上喜久子",
                "1,200",
            ],
            ["string"] * 8,
        ],
    }
    rows = parse_page("characters", json.dumps(doc).encode())
    assert len(rows) == 1
    record = rows[0]
    assert record["id"] == 3040007000
    assert record["name"] == "莉莉"
    assert record["aliases"] == ["莉莉", "小莉莉", "lily"]
    assert record["max_hp"] == "1200"
    assert record["page"] == "Char/3040007000"
    assert "リリィ" in record["search_text"]
    assert "lily" in record["search_text"]


def test_gbf_parse_page_rejects_unknown_key() -> None:
    with pytest.raises(TableError, match="不认识"):
        parse_page("weapons", b"{}")


def test_gbf_image_rule_matches_character_thumbs() -> None:
    rule = GBF.image_rule
    assert rule is not None
    match = rule.match("M_3040007000_02.jpg")
    assert match is not None
    assert rule.id_from_match(match) == 3040007000
    assert rule.name_from_match(match) == "3040007000_02.jpg"
    assert rule.match("M_1040622500.jpg") is None
    assert THUMB_PATTERN.match("M_3020005000_01.jpg") is not None


def test_get_game_returns_registered_spec_and_rejects_unknown() -> None:
    assert get_game("gbf").key == "gbf"
    with pytest.raises(KeyError, match="未知游戏"):
        get_game("nope")


def test_layout_dirs_are_namespaced(tmp_path: Path) -> None:
    layout = BuildLayout(root=tmp_path / "gbf", spec=GBF)
    layout.ensure_dirs()
    assert layout.raw_dir.is_dir()
    assert layout.builds_dir.is_dir()
    assert layout.thumbs_dir.is_dir()
    assert layout.state_file == tmp_path / "gbf" / "state.json"


def test_state_roundtrip(tmp_path: Path) -> None:
    path = tmp_path / "state.json"
    state = State(rc_cursor="2026-11-28T00:00:00Z", builds=["a", "b"])
    state.save(path)
    loaded = State.load(path)
    assert loaded.rc_cursor == state.rc_cursor
    assert loaded.builds == ["a", "b"]


def test_verify_reports_missing_thumbs(tmp_path: Path) -> None:
    layout = BuildLayout(root=tmp_path / "gbf", spec=GBF)
    layout.ensure_dirs()
    version = "20261128T000000Z"
    directory = layout.build_dir(version)
    directory.mkdir()
    (directory / GBF.record_file).write_text(
        json.dumps([{"id": 1}, {"id": 2}], ensure_ascii=False), encoding="utf-8"
    )
    (layout.thumbs_dir / "1_01.jpg").write_bytes(b"\xff\xd8")
    report = verify(layout, version)
    assert report["records"] == 2
    assert report["missing_thumbs"] == 1
    assert report["missing_ids"] == [2]


def test_verify_without_build_raises(tmp_path: Path) -> None:
    layout = BuildLayout(root=tmp_path / "gbf", spec=GBF)
    with pytest.raises(BuildError, match="构建版本"):
        verify(layout)


def test_gamespec_is_frozen_and_requires_key() -> None:
    with pytest.raises(TypeError):
        GameSpec(key="x")  # type: ignore[call-arg]
