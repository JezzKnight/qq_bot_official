"""平台层与 GBF 适配器的离线测试（不发网络请求）。"""

from __future__ import annotations

import asyncio
import json
from typing import TYPE_CHECKING

import pytest

from huijiwiki import BuildLayout, GameSpec, State, TableError, get_game, parse_tabx
from huijiwiki.build import BuildError, sync_images, verify
from huijiwiki.games.gbf import CHAR_THUMB_PATTERN, GBF, parse_page
from huijiwiki.storage import LocalObjectStore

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
                {"name": "rarity"},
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
                "SSR",
            ],
            ["string"] * 9,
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
        parse_page("items", b"{}")


def test_gbf_image_rule_matches_character_thumbs() -> None:
    rule = GBF.catalogs["characters"].image_rule
    assert rule is not None
    match = rule.match("M_3040007000_02.jpg")
    assert match is not None
    assert rule.id_from_match(match) == 3040007000
    assert rule.name_from_match(match) == "3040007000_02.jpg"
    assert rule.match("M_1040622500.jpg") is None
    assert CHAR_THUMB_PATTERN.match("M_3020005000_01.jpg") is not None
    weapon_rule = GBF.catalogs["weapons"].image_rule
    assert weapon_rule is not None
    match = weapon_rule.match("M_1040622500.jpg")
    assert match is not None
    assert weapon_rule.id_from_match(match) == 1040622500
    assert weapon_rule.name_from_match(match) == "1040622500.jpg"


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
    for catalog in GBF.catalogs.values():
        (directory / catalog.record_file).write_text(
            json.dumps([{"id": 1}, {"id": 2}], ensure_ascii=False), encoding="utf-8"
        )
    thumbs = layout.thumbs_dir_for("characters")
    thumbs.mkdir(parents=True, exist_ok=True)
    (thumbs / "1_01.jpg").write_bytes(b"\xff\xd8")
    report = verify(layout, GBF, version)
    assert report["counts"]["characters"] == 2
    assert report["missing_by_catalog"]["characters"] == 1
    assert report["missing_thumbs"] == 5  # 角色缺 1 + 武器缺 2 + 召唤缺 2


def test_verify_without_build_raises(tmp_path: Path) -> None:
    layout = BuildLayout(root=tmp_path / "gbf", spec=GBF)
    with pytest.raises(BuildError, match="构建版本"):
        verify(layout, GBF)


def test_gamespec_is_frozen_and_requires_key() -> None:
    with pytest.raises(TypeError):
        GameSpec(key="x")  # type: ignore[call-arg]


def _tabx(rows: list[dict[str, object]]) -> bytes:
    schema = {"fields": [{"name": key} for key in rows[0]]}
    payload = {"license": "", "schema": schema, "data": rows}
    return json.dumps(payload, ensure_ascii=False).encode()


def test_gbf_parse_weapon_row() -> None:
    payload = _tabx(
        [
            {
                "id": "1040622500",
                "name_chs": "禁圣之魔腕",
                "name_jp": "禁聖の魔腕",
                "series_name": "天司",
                "element": "6",
                "kind": "7",
                "rarity": "SSR",
                "max_hp": "260",
                "max_atk": "2,031",
                "evo4_hp": "315",
                "sk_icon": "skill_evil_6;skill_penetrate_defense_k_6_1",
                "sk_name": "暗之攻刃;破甲",
                "nickname": "魔腕",
            }
        ]
    )
    record = parse_page("weapons", payload)[0]
    assert record["id"] == 1040622500
    assert record["name"] == "禁圣之魔腕"
    assert record["series_name"] == "天司"
    assert record["max_atk"] == "2031"
    assert record["skill_names"] == ["暗之攻刃", "破甲"]
    assert record["aliases"] == ["魔腕"]


def test_gbf_parse_summon_row() -> None:
    payload = _tabx(
        [
            {
                "id": "2010001000",
                "name_chs": "柔风兔",
                "name_jp": "柔風のウサギ",
                "element": "2",
                "rarity": "SSR",
                "skill_name_cn": "风之守护",
                "cv": "内田真礼",
                "max_atk": "700",
            }
        ]
    )
    record = parse_page("summons", payload)[0]
    assert record["id"] == 2010001000
    assert record["name"] == "柔风兔"
    assert record["skill_name_cn"] == "风之守护"
    assert record["cv"] == "内田真礼"


def test_local_store_roundtrip_and_sync(tmp_path: Path) -> None:
    store = LocalObjectStore(tmp_path / "silo")
    layout = BuildLayout(root=tmp_path / "gbf", spec=GBF)
    layout.ensure_dirs()
    thumbs = layout.thumbs_dir_for("characters")
    thumbs.mkdir(parents=True, exist_ok=True)
    (thumbs / "3040007000_01.jpg").write_bytes(b"\xff\xd8jpeg")
    (thumbs / "3040007000_02.jpg").write_bytes(b"\xff\xd8jpeg2")
    sent = asyncio.run(sync_images(store, layout, GBF, catalog="characters"))
    assert sent == {"characters": 2}
    assert (tmp_path / "silo" / "characters" / "M_3040007000_01.jpg").is_file()
    again = asyncio.run(sync_images(store, layout, GBF, catalog="characters"))
    assert again == {"characters": 0}


def test_migrate_legacy_thumbs_moves_flat_files(tmp_path: Path) -> None:
    from huijiwiki.build import _migrate_legacy_thumbs

    layout = BuildLayout(root=tmp_path / "gbf", spec=GBF)
    layout.ensure_dirs()
    (layout.thumbs_dir / "3040007000_01.jpg").write_bytes(b"a")
    (layout.thumbs_dir / "1040622500.jpg").write_bytes(b"b")
    (layout.thumbs_dir / "2010001000.jpg").write_bytes(b"c")
    _migrate_legacy_thumbs(layout, GBF)
    assert (layout.thumbs_dir_for("characters") / "3040007000_01.jpg").is_file()
    assert (layout.thumbs_dir_for("weapons") / "1040622500.jpg").is_file()
    assert (layout.thumbs_dir_for("summons") / "2010001000.jpg").is_file()


def test_parse_page_drops_non_ssr() -> None:
    payload = _tabx(
        [
            {"id": "1040622500", "name_chs": "禁圣之魔腕", "rarity": "SSR"},
            {"id": "1040001000", "name_chs": "旧武器", "rarity": "SR"},
        ]
    )
    rows = parse_page("weapons", payload)
    assert [row["id"] for row in rows] == [1040622500]
