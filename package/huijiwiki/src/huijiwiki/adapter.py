"""游戏适配器：平台层与具体游戏之间的契约。

平台层只认 ``GameSpec``：一个游戏由若干「数据目录（catalog）」组成，
每个 catalog 是一张 tabx 数据表 + 一条记录 id 规则 + 一套缩略图规则。
新增游戏 = 新增一个 ``GameSpec`` 实例 + 注册；新增一类数据 = 加一个 catalog。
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
class CatalogSpec:
    """一类数据：一张数据表 + 一类记录 + 一套缩略图。"""

    key: str
    table_page: str
    #: 产物文件名（版本目录下），如 ``characters.json``
    record_file: str
    record_id_field: str = "id"
    image_rule: ImageRule | None = None
    #: 图片枚举起点（``aiprefix``），用来把不同 id 段隔开，如 ``M_1``
    image_prefix: str = ""


@dataclass(frozen=True, slots=True)
class GameSpec:
    """一个灰机游戏 wiki 的数据契约。"""

    key: str
    host: str
    #: 逻辑名 → 数据目录；顺序即构建顺序
    catalogs: dict[str, CatalogSpec]
    #: 解析某张数据表的原文，返回可 JSON 化的记录
    parse_page: Callable[[str, bytes], list[dict[str, Any]]]
    namespace: int = 3500
    #: 带「奥义/技能/被动」详情页的 catalog（如角色）；为空表示没有
    ability_catalog: str | None = None
    #: 详情页模板（如 ``Char/{id}``）
    ability_page: str | None = None
    #: 解析详情页 HTML，返回 ``{kind: [dict, ...]}`` 结构
    parse_ability_page: Callable[[str], dict[str, list[dict[str, Any]]]] | None = None
    extra: dict[str, Any] = field(default_factory=dict)
