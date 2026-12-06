"""增量状态：最近更改游标、各数据页的 Last-Modified、各目录的图片枚举进度。"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from pathlib import Path

logger = logging.getLogger(__name__)


@dataclass(slots=True)
class PageState:
    """一张数据表上次成功抓取时的元信息。"""

    last_modified: str | None = None
    fetched_at: str | None = None
    sha1: str = ""


@dataclass(slots=True)
class ImageProgress:
    """某个 catalog 的图片枚举进度（可以中断续跑）。"""

    last: str | None = None
    complete: bool = False
    #: 下载失败过的图：本地文件名 → 远程 URL，下一轮优先重试
    failed: dict[str, str] = field(default_factory=dict)


@dataclass(slots=True)
class State:
    """``<产物目录>/state.json`` 的内容。"""

    rc_cursor: str | None = None
    checked_at: str | None = None
    pages: dict[str, PageState] = field(default_factory=dict)
    images: dict[str, ImageProgress] = field(default_factory=dict)
    #: 角色页（奥义/技能/被动）增量探测游标
    abilities_cursor: str | None = None
    builds: list[str] = field(default_factory=list)

    @classmethod
    def load(cls, path: Path) -> State:
        if not path.is_file():
            return cls()
        try:
            doc: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError) as exc:
            logger.warning("状态文件损坏，按空状态处理：%s", exc)
            return cls()
        pages = {
            str(key): PageState(
                last_modified=value.get("last_modified"),
                fetched_at=value.get("fetched_at"),
                sha1=str(value.get("sha1", "")),
            )
            for key, value in (doc.get("pages") or {}).items()
            if isinstance(value, dict)
        }
        images = {
            str(key): ImageProgress(
                last=value.get("last"),
                complete=bool(value.get("complete", False)),
                failed={
                    str(name): str(url)
                    for name, url in (value.get("failed") or {}).items()
                },
            )
            for key, value in (doc.get("images") or {}).items()
            if isinstance(value, dict)
        }
        # 兼容旧版单目录状态：扁平字段归到 characters
        if "characters" not in images and (
            doc.get("images_last") is not None or doc.get("images_complete")
        ):
            images["characters"] = ImageProgress(
                last=doc.get("images_last"),
                complete=bool(doc.get("images_complete", False)),
            )
        return cls(
            rc_cursor=doc.get("rc_cursor"),
            checked_at=doc.get("checked_at"),
            pages=pages,
            images=images,
            abilities_cursor=doc.get("abilities_cursor"),
            builds=[str(v) for v in doc.get("builds", [])],
        )

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        doc = {
            "rc_cursor": self.rc_cursor,
            "checked_at": self.checked_at,
            "pages": {
                key: {
                    "last_modified": value.last_modified,
                    "fetched_at": value.fetched_at,
                    "sha1": value.sha1,
                }
                for key, value in self.pages.items()
            },
            "images": {
                key: {
                    "last": value.last,
                    "complete": value.complete,
                    "failed": value.failed,
                }
                for key, value in self.images.items()
            },
            "abilities_cursor": self.abilities_cursor,
            "builds": self.builds,
        }
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(path)
