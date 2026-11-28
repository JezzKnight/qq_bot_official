"""灰机平台上的游戏注册表。

新增游戏：在 ``games/`` 下写一个 ``GameSpec`` 模块，然后在 ``GAMES`` 登记。
"""

from __future__ import annotations

from huijiwiki.adapter import GameSpec
from huijiwiki.games.gbf import GBF

GAMES: dict[str, GameSpec] = {spec.key: spec for spec in (GBF,)}


def get_game(key: str) -> GameSpec:
    """按 key 取游戏适配器；未知游戏报 KeyError 并列出可选项。"""
    try:
        return GAMES[key]
    except KeyError:
        msg = f"未知游戏 {key!r}，已注册：{', '.join(sorted(GAMES))}"
        raise KeyError(msg) from None


__all__ = ["GAMES", "GBF", "GameSpec", "get_game"]
