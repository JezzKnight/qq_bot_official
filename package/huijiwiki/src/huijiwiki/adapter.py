"""游戏适配器：平台层与具体游戏之间的契约。

平台层只认 ``GameSpec``：它声明站点、数据页、解析函数与缩略图规则。
新增游戏 = 新增一个 ``GameSpec`` 实例 + 注册。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import re
    from collections.abc import Callable
    from typing import Any


@dataclass(frozen=True, slots=True)
class ImageRule:
    """一类可做缩略图的图片：文件名 → 记录 id + 本地文件名。"""

    prefix: str
    pattern: re.Pattern[str]
    id_from_match: Callable[[re.Match[str]], int]
    name_from_match: Callable[[re.Match[str]], str]

    def match(self, filename: str) -> re.Match[str] | None:
        return self.pattern.match(filename or "")


@dataclass(frozen=True, slots=True)
class ImageItem:
    """枚举到的一张缩略图。"""

    name: str
    url: str
    record_id: int
    local_name: str
    width: int = 0
    height: int = 0


@dataclass(frozen=True, slots=True)
class GameSpec:
    """一个灰机游戏 wiki 的数据契约。"""

    key: str
    host: str
    #: 数据表页名：逻辑名 → 页面标题（如 ``characters`` → ``Data:角色列表.tabx``）
    pages: dict[str, str]
    #: 解析某张数据表的原文，返回可 JSON 化的记录
    parse_page: Callable[[str, bytes], list[dict[str, Any]]]
    #: 记录里表示唯一 id 的字段名
    record_id_field: str
    namespace: int = 3500
    image_rule: ImageRule | None = None
    #: 角色详情页模板（如 ``Char/{id}``）；为空表示该游戏没有可额外交付的详情页
    ability_page: str | None = None
    #: 解析详情页 HTML，返回 ``{kind: [dict, ...]}`` 结构
    parse_ability_page: Callable[[str], dict[str, list[dict[str, Any]]]] | None = None
    #: 产物文件名（同一目录下不同游戏的布局相同，靠目录区分左右）
    record_file: str = "records.json"
    extra: dict[str, Any] = field(default_factory=dict)
