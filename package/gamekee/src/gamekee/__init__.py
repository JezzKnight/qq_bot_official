"""GameKee 平台数据客户端（多游戏）。

GameKee 用同一套 API 承载多个游戏 wiki：请求靠 ``game-alias`` 头区分游戏，
总表由 ``/v1/bdRoster/query-role-list-json`` 指路，``api-cdn`` 上的 JSON 需要
根路径 Referer。平台层只认 ``GamekeeSpec``，游戏层只负责解析。

快速开始::

    from gamekee import GamekeeClient, get_game

    spec = get_game("bd2")
    async with GamekeeClient(spec.alias) as client:
        fetched = await client.fetch_dataset(spec.dataset_url)
        roles = spec.parse_page(fetched.body or b"{}")
"""

from __future__ import annotations

from gamekee.adapter import GamekeeSpec
from gamekee.client import (
    DEFAULT_ALIAS,
    DEFAULT_GAME_ID,
    DatasetFetch,
    GamekeeClient,
    GamekeeError,
    absolute_url,
    webp_url,
)
from gamekee.games import GAMES, get_game

__version__ = "0.1.0"

__all__ = [
    "DEFAULT_ALIAS",
    "DEFAULT_GAME_ID",
    "GAMES",
    "DatasetFetch",
    "GamekeeClient",
    "GamekeeError",
    "GamekeeSpec",
    "__version__",
    "absolute_url",
    "get_game",
    "webp_url",
]
