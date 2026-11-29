"""GameKee 平台上的游戏注册表。

新增游戏：在 ``games/`` 下写一个 ``GamekeeSpec`` 模块，然后在 ``GAMES`` 登记。
"""

from __future__ import annotations

from gamekee.adapter import GamekeeSpec
from gamekee.games.bd2 import BD2

GAMES: dict[str, GamekeeSpec] = {spec.key: spec for spec in (BD2,)}


def get_game(key: str) -> GamekeeSpec:
    """按 key 取游戏适配器；未知游戏报 KeyError 并列出可选项。"""
    try:
        return GAMES[key]
    except KeyError:
        msg = f"未知游戏 {key!r}，已注册：{', '.join(sorted(GAMES))}"
        raise KeyError(msg) from None


__all__ = ["BD2", "GAMES", "GamekeeSpec", "get_game"]
