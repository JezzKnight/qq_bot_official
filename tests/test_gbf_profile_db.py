"""画像重算：直接从 gbf_ability 重新生成 roles/tags/tag_counts。"""

from __future__ import annotations

from typing import Any

from huijiwiki.db import load_catalog, reprofile_characters


def _record(
    cid: int,
    name: str,
    *descriptions: str,
    roles: list[str] | None = None,
    tags: list[str] | None = None,
) -> dict[str, Any]:
    return {
        "id": cid,
        "name": name,
        "name_jp": "",
        "name_en": "",
        "title_jp": "",
        "aliases": [],
        "search_text": name.lower(),
        "rarity": "SSR",
        "element": "水",
        "roles": roles or ["治疗"],
        "tags": tags or ["回复"],
        "tag_counts": {"回复": 1},
        "abilities": {
            "skill": [
                {"sort": index, "name_chs": "", "desc": text}
                for index, text in enumerate(descriptions)
            ]
        },
    }


async def test_reprofile_removes_negated_heal(db) -> None:
    await load_catalog(
        db,
        [_record(1, "席尔瓦", "自身获得以下状态，持续1回合（回复不可）")],
        data_version="test",
    )
    updated = await reprofile_characters(db)
    assert updated == 1
    row = await db.fetchrow(
        """
        SELECT roles, tags, tag_counts, jsonb_typeof(tag_counts) AS kind
        FROM gbf_character WHERE character_id = 1
        """
    )
    assert "治疗" not in row["roles"]
    assert "回复" not in row["tags"]
    assert row["tag_counts"] == {}
    assert row["kind"] == "object"


async def test_reprofile_assigns_healer_from_real_heal(db) -> None:
    await load_catalog(
        db,
        [
            _record(
                1,
                "莉莉",
                "回复我方全体HP（治疗上限的20%）",
                roles=[],
                tags=[],
            )
        ],
        data_version="test",
    )
    await reprofile_characters(db)
    row = await db.fetchrow(
        "SELECT roles, tags, tag_counts FROM gbf_character WHERE character_id = 1"
    )
    assert "治疗" in row["roles"]
    assert "回复" in row["tags"]
    assert row["tag_counts"] == {"回复": 1}
