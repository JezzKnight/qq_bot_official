"""GameKee 平台与 BD2 适配器的离线测试（不发网络请求）。"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest

from gamekee import GamekeeError, GamekeeSpec, absolute_url, get_game, webp_url
from gamekee.build import load_state, read_records, save_state
from gamekee.games.bd2 import BD2, Bd2Error, parse_dataset

if TYPE_CHECKING:
    from pathlib import Path

SAMPLE = {
    "role": [
        {
            "star": "5星",
            "children": [
                {
                    "id": 632282,
                    "content_id": 678097,
                    "name": "提尔",
                    "star": "5星",
                    "attr": "风",
                    "damage": "物理",
                    "position": "输出",
                    "birthday": "7月10日",
                    "icon": "//cdnimg-v2.gamekee.com/a.png",
                    "icon_1": "//cdnimg-v2.gamekee.com/b.png",
                    "end_at": 0,
                    "skin": [
                        {
                            "id": 201,
                            "name": "澄心无邪兔女郎",
                            "name_code": "678097-2",
                            "attr": "风",
                            "t_live": "T1.5",
                            "is_initial": "",
                            "image": "//cdnimg-v2.gamekee.com/c.png",
                            "image_full": "",
                            "skills": {"normal": {"name": "斩击"}},
                            "strengthen": {},
                        }
                    ],
                }
            ],
        }
    ],
    "pet": [],
}


def test_parse_dataset_flattens_roles_and_skins() -> None:
    roles = parse_dataset(json.dumps(SAMPLE).encode())
    assert len(roles) == 1
    role = roles[0]
    assert role["id"] == 632282
    assert role["content_id"] == 678097
    assert role["star"] == "5星"
    assert role["icon"] == "https://cdnimg-v2.gamekee.com/a.png"
    assert len(role["skins"]) == 1
    skin = role["skins"][0]
    assert skin["name"] == "澄心无邪兔女郎"
    assert skin["t_live"] == "T1.5"
    assert skin["skills"] == {"normal": {"name": "斩击"}}


def test_parse_dataset_uses_group_star_when_role_missing() -> None:
    payload = {
        "role": [
            {
                "star": "4星",
                "children": [{"id": 1, "name": "x", "star": ""}],
            }
        ]
    }
    roles = parse_dataset(json.dumps(payload).encode())
    assert roles[0]["star"] == "4星"


def test_parse_dataset_rejects_bad_payloads() -> None:
    with pytest.raises(Bd2Error, match="JSON"):
        parse_dataset(b"not json")
    with pytest.raises(Bd2Error, match="没有解析出角色"):
        parse_dataset(b'{"role": []}')


def test_absolute_and_webp_urls() -> None:
    assert absolute_url("//a.com/x.png") == "https://a.com/x.png"
    assert absolute_url("https://a.com/x.png") == "https://a.com/x.png"
    assert webp_url("https://a.com/x.png") == (
        "https://a.com/x.png?x-oss-process=image/format,webp"
    )
    assert webp_url("https://a.com/x.png?v=1").endswith(
        "v=1&x-oss-process=image/format,webp"
    )


def test_get_game_registry() -> None:
    assert get_game("bd2").key == "bd2"
    with pytest.raises(KeyError, match="未知游戏"):
        get_game("nope")


def test_state_roundtrip_and_missing_records(tmp_path: Path) -> None:
    root = tmp_path / "bd2"
    save_state(root, {"etag": "abc", "builds": ["v1"]})
    assert load_state(root)["etag"] == "abc"
    with pytest.raises(GamekeeError, match="还没有构建版本"):
        read_records(root, BD2)


def test_spec_requires_parse_function() -> None:
    with pytest.raises(TypeError):
        GamekeeSpec(key="x")  # type: ignore[call-arg]
