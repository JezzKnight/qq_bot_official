"""棕色尘埃 2（BD2）适配器：角色总表 → 角色/变体记录。

总表结构：``{"role": [{"star": "5星", "children": [角色…]}], "pet": [...]}``；
每个角色自带 ``skin`` 列表（变体），变体里带 ``skills``/``strengthen`` 与图片地址。
"""

from __future__ import annotations

import json
from typing import Any

from gamekee.adapter import GamekeeSpec
from gamekee.client import absolute_url

DATASET_URL = "https://api-cdn.gamekee.com/wiki2.0/pro/50118/bd2roles/data.json"


class Bd2Error(RuntimeError):
    """总表结构不符合预期。"""


def _text(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


def _url(value: object) -> str:
    return absolute_url(_text(value))


def _skillset(value: object) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _skin_record(skin: dict[str, Any], role_name: str) -> dict[str, Any]:
    return {
        "id": skin.get("id"),
        "role_name": _text(skin.get("role_name")) or role_name,
        "name": _text(skin.get("name")),
        "name_code": _text(skin.get("name_code")),
        "star": _text(skin.get("star")),
        "attr": _text(skin.get("attr")),
        "t_live": _text(skin.get("t_live")),
        "is_initial": _text(skin.get("is_initial")),
        "end_at": skin.get("end_at"),
        "icon": _url(skin.get("icon")),
        "image": _url(skin.get("image")),
        "image_full": _url(skin.get("image_full")),
        "image_limit": _url(skin.get("image_limit")),
        "skill_icon": _url(skin.get("skill_icon")),
        "skill_name": _text(skin.get("skill_name")),
        "skills": _skillset(skin.get("skills")),
        "strengthen": _skillset(skin.get("strengthen")),
    }


def _role_record(role: dict[str, Any]) -> dict[str, Any]:
    name = _text(role.get("name"))
    skins = role.get("skin")
    raw_skins = skins if isinstance(skins, list) else []
    skin_records = [
        _skin_record(skin, name) for skin in raw_skins if isinstance(skin, dict)
    ]
    return {
        "id": role.get("id"),
        "content_id": role.get("content_id"),
        "name": name,
        "star": _text(role.get("star")),
        "attr": _text(role.get("attr")),
        "damage": _text(role.get("damage")),
        "position": _text(role.get("position")),
        "birthday": _text(role.get("birthday")),
        "icon": _url(role.get("icon")),
        "icon_1": _url(role.get("icon_1")),
        "updated_at": role.get("updated_at"),
        "end_at": role.get("end_at"),
        "skins": skin_records,
    }


def parse_dataset(payload: bytes) -> list[dict[str, Any]]:
    """总表 → 角色记录列表（变体嵌在 ``skins`` 里）。"""
    try:
        doc = json.loads(payload)
    except json.JSONDecodeError as exc:
        msg = f"总表不是合法 JSON：{exc}"
        raise Bd2Error(msg) from exc
    if not isinstance(doc, dict):
        msg = "总表顶层不是对象"
        raise Bd2Error(msg)
    roles: list[dict[str, Any]] = []
    groups = doc.get("role")
    if isinstance(groups, list):
        for group in groups:
            if not isinstance(group, dict):
                continue
            group_star = _text(group.get("star"))
            children = group.get("children")
            if not isinstance(children, list):
                continue
            for role in children:
                if not isinstance(role, dict) or not role.get("id"):
                    continue
                record = _role_record(role)
                record["star"] = record["star"] or group_star
                roles.append(record)
    if not roles:
        msg = "总表里没有解析出角色"
        raise Bd2Error(msg)
    return roles


BD2 = GamekeeSpec(
    key="bd2",
    alias="zsca2",
    title="棕色尘埃2",
    dataset_url=DATASET_URL,
    parse_page=parse_dataset,
    game_id=50118,
)
