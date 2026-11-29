"""灰机（huijiwiki）平台数据客户端。

一个平台包，多个游戏共用：平台层负责 MediaWiki 访问、表格解析、增量探测与
版本化产物；每个游戏只提供一个 ``GameSpec``（见 ``huijiwiki.adapter``）。

快速开始::

    from huijiwiki import WikiClient, BuildLayout, get_game, pull

    spec = get_game("gbf")
    async with WikiClient(spec) as client:
        layout = BuildLayout(root=Path("data/gbf"), spec=spec)
        print((await pull(client, layout, spec)).describe())
"""

from __future__ import annotations

from huijiwiki.adapter import CatalogSpec, GameSpec, ImageItem, ImageRule
from huijiwiki.build import (
    BuildError,
    CheckResult,
    PullOptions,
    PullResult,
    check,
    latest_version,
    promote,
    pull,
    sync_images,
    verify,
)
from huijiwiki.client import WikiClient
from huijiwiki.config import DATA_NAMESPACE, KEEP_BUILDS, BuildLayout
from huijiwiki.games import GAMES, get_game
from huijiwiki.scheduler import refresh_once, spawn_refresh_task, start_refresh_task
from huijiwiki.state import ImageProgress, PageState, State
from huijiwiki.storage import (
    LocalObjectStore,
    ObjectStore,
    S3ObjectStore,
    StorageSettings,
    open_store,
)
from huijiwiki.tabx import TableError, clean_cell, parse_tabx

__version__ = "0.1.0"

__all__ = [
    "DATA_NAMESPACE",
    "GAMES",
    "KEEP_BUILDS",
    "BuildError",
    "BuildLayout",
    "CatalogSpec",
    "CheckResult",
    "GameSpec",
    "ImageItem",
    "ImageProgress",
    "ImageRule",
    "LocalObjectStore",
    "ObjectStore",
    "PageState",
    "PullOptions",
    "PullResult",
    "S3ObjectStore",
    "State",
    "StorageSettings",
    "TableError",
    "WikiClient",
    "__version__",
    "check",
    "clean_cell",
    "get_game",
    "latest_version",
    "open_store",
    "parse_tabx",
    "promote",
    "pull",
    "refresh_once",
    "spawn_refresh_task",
    "start_refresh_task",
    "sync_images",
    "verify",
]
