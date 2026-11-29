"""平台级常量与产物目录布局。"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from huijiwiki.adapter import GameSpec

#: 数据表所在的 MediaWiki 命名空间（``Data:``）
DATA_NAMESPACE = 3500

#: 最多保留多少个构建版本
KEEP_BUILDS = 4


@dataclass(slots=True)
class BuildLayout:
    """一次构建的磁盘布局（多个游戏共用同一套规则）。"""

    root: Path = Path("data/gbf")
    spec: GameSpec | None = None

    @property
    def raw_dir(self) -> Path:
        """数据表原文缓存（供 304 复用）。"""
        return self.root / "raw"

    @property
    def builds_dir(self) -> Path:
        """所有版本目录。"""
        return self.root / "build"

    @property
    def current_link(self) -> Path:
        """指向当前版本的软链接。"""
        return self.root / "current"

    @property
    def state_file(self) -> Path:
        """增量状态文件。"""
        return self.root / "state.json"

    @property
    def thumbs_dir(self) -> Path:
        """缩略图缓存根目录，下面按 catalog 分子目录。"""
        return self.root / "thumbs"

    def thumbs_dir_for(self, catalog: str) -> Path:
        """某个 catalog 的缩略图目录。"""
        return self.thumbs_dir / catalog

    def build_dir(self, version: str) -> Path:
        """指定版本的产物目录。"""
        return self.builds_dir / version

    def ensure_dirs(self) -> None:
        """创建必需目录。"""
        self.root.mkdir(parents=True, exist_ok=True)
        self.raw_dir.mkdir(exist_ok=True)
        self.builds_dir.mkdir(exist_ok=True)
        self.thumbs_dir.mkdir(exist_ok=True)
