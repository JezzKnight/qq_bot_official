"""GBF 表格解析与缩略图命名的离线用例。"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest

from qq_bot.gbf.build import BuildLayout
from qq_bot.gbf.images import parse_thumb_name, to_thumb
from qq_bot.gbf.tables import TableError, build_characters, parse_tabx

if TYPE_CHECKING:
    from pathlib import Path


def _tabx(rows: list[dict[str, str]]) -> bytes:
    return json.dumps({"data": rows}, ensure_ascii=False).encode()


def test_parse_tabx_skips_type_row() -> None:
    payload = _tabx(
        [
            {"id": "字符串", "name": "名称"},
            {"id": "3040007000", "name": "莉莉"},
        ]
    )
    rows = parse_tabx(payload)
    assert len(rows) == 1
    assert rows[0]["id"] == "3040007000"


def test_parse_tabx_array_rows_use_schema_names() -> None:
    payload = json.dumps(
        {
            "schema": {
                "fields": [{"name": "id"}, {"name": "name_chs"}, {"name": "element"}]
            },
            "data": [
                [3040007000, "莉莉", "水"],
                ["数值", "字符串", "字符串"],
            ],
        },
        ensure_ascii=False,
    ).encode()
    rows = parse_tabx(payload)
    assert rows == [{"id": "3040007000", "name_chs": "莉莉", "element": "水"}]


def test_parse_tabx_rejects_garbage() -> None:
    with pytest.raises(TableError):
        parse_tabx(b"<html>")


def test_build_characters_cleans_and_indexes() -> None:
    rows = [
        {
            "id": "3040007000",
            "name_chs": "莉莉",
            "name_jp": "リリィ",
            "name_en": "Lily",
            "nickname": "水莉莉;莉莉",
            "search_nickname": "水萝莉",
            "cv": "井口裕香",
            "rarity": "SSR",
            "element": "水",
            "max_hp": "1,200",
            "max_atk": "9,500",
            "release_date": "##2014-03-10",
            "unlock": "[[Premium Draw]]",
        }
    ]
    [char] = build_characters(rows)
    assert char.name == "莉莉"
    assert char.element == "水"
    assert char.aliases == ["水莉莉", "莉莉", "水萝莉"]
    assert char.max_hp == "1200"
    assert char.release_date == "2014-03-10"
    assert "リリィ" in char.search_text
    assert "井口裕香" in char.search_text


def test_build_characters_skips_bad_id() -> None:
    rows = [{"id": "abc", "name_chs": "坏的"}, {"id": "1", "name_chs": "好的"}]
    chars = build_characters(rows)
    assert [c.name for c in chars] == ["好的"]


def test_parse_thumb_name() -> None:
    assert parse_thumb_name("M_3040007000_01.jpg") == (3040007000, 1)
    assert parse_thumb_name("M_3040007000_03.jpg") == (3040007000, 3)
    assert parse_thumb_name("M_1040622500.jpg") is None
    assert parse_thumb_name("Profile_3040007000_01.png") is None


def test_to_thumb_maps_url() -> None:
    thumb = to_thumb(
        {
            "name": "M_3040007000_02.jpg",
            "url": "https://huiji-public.huijistatic.com/gbf/uploads/x/xx/M_3040007000_02.jpg",
            "width": 280,
            "height": 160,
        }
    )
    assert thumb is not None
    assert thumb.filename == "3040007000_02.jpg"
    assert thumb.width == 280


def test_layout_paths(tmp_path: Path) -> None:
    layout = BuildLayout(root=tmp_path)
    assert layout.state_file == tmp_path / "state.json"
    assert layout.build_dir("v1") == tmp_path / "build" / "v1"
