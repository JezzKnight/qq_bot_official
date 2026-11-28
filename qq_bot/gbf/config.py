"""GBF 数据流水线的路径约定。

构建期在 ``data/gbf/`` 下产出 raw（wikitext 原文）、build（版本化产物：角色表 +
缩略图）与 state.json（增量游标）；运行期只读 ``data/gbf/current``。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]

# 数据表页名 → 用途。只抓真正需要的两张，避免一次拉 30 张表。
PAGES = {
    "characters": "Data:角色列表.tabx",
}


@dataclass(frozen=True, slots=True)
class BuildLayout:
    """``data/gbf`` 的目录布局。"""

    root: Path = PROJECT_ROOT / "data" / "gbf"

    @property
    def raw_dir(self) -> Path:
        return self.root / "raw"

    @property
    def builds_dir(self) -> Path:
        return self.root / "build"

    @property
    def current_link(self) -> Path:
        return self.root / "current"

    @property
    def state_file(self) -> Path:
        return self.root / "state.json"

    @property
    def thumbs_dir(self) -> Path:
        return self.root / "thumbs"

    def build_dir(self, version: str) -> Path:
        return self.builds_dir / version

    def ensure_dirs(self) -> None:
        self.raw_dir.mkdir(parents=True, exist_ok=True)
        self.builds_dir.mkdir(parents=True, exist_ok=True)
