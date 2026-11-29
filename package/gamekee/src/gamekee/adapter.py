"""游戏适配器：GameKee 平台层与具体游戏之间的契约。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Callable


@dataclass(frozen=True, slots=True)
class GamekeeSpec:
    """一个 GameKee 游戏的数据契约。"""

    key: str
    alias: str
    title: str
    #: 总表固定地址（``api-cdn``）；已知的直接写死可省一次 roster 请求
    dataset_url: str
    #: 解析总表原文，返回可 JSON 化的记录
    parse_page: Callable[[bytes], list[dict[str, Any]]]
    game_id: int = 50118
    #: 产物文件名
    record_file: str = "records.json"
