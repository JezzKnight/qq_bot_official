"""GBF 角色缩略图（``M_{charId}_{nn}.jpg``，280x160，自带金框/SSR/属性徽章）。

按风控口径只发这套小图，不碰 ``Profile_*`` 全身立绘。
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pathlib import Path

    from gbf_client.client import GbfClient

logger = logging.getLogger(__name__)

THUMB_PATTERN = re.compile(r"^M_(\d+)_(\d{2})\.jpg$")


@dataclass(frozen=True, slots=True)
class Thumb:
    """一张角色缩略图的引用。"""

    char_id: int
    variant: int
    name: str
    url: str
    width: int = 0
    height: int = 0

    @property
    def filename(self) -> str:
        return f"{self.char_id}_{self.variant:02d}.jpg"


def parse_thumb_name(name: str) -> tuple[int, int] | None:
    """``M_3040007000_01.jpg`` → ``(3040007000, 1)``；武器缩略图不匹配。"""
    match = THUMB_PATTERN.match(name or "")
    if match is None:
        return None
    return int(match.group(1)), int(match.group(2))


def to_thumb(item: dict[str, object]) -> Thumb | None:
    """把 allimages 条目转成 ``Thumb``（不是角色缩略图则返回 None）。"""
    name = str(item.get("name", ""))
    parsed = parse_thumb_name(name)
    if parsed is None:
        return None
    url = str(item.get("url", ""))
    if not url:
        return None
    return Thumb(
        char_id=parsed[0],
        variant=parsed[1],
        name=name,
        url=url,
        width=_as_int(item.get("width")),
        height=_as_int(item.get("height")),
    )


def _as_int(value: object) -> int:
    try:
        return int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return 0


async def fetch_thumbs(
    client: GbfClient,
    known_ids: set[int],
    *,
    start: str | None = None,
    limit: int = 200,
    batch: int = 50,
) -> tuple[list[Thumb], str | None]:
    """枚举 ``M_`` 前缀图片，返回命中已知角色的前 ``limit`` 张与下一页起点。"""
    collected: list[Thumb] = []
    seen: set[str] = set()
    cursor = start
    while len(collected) < limit:
        items, cursor = await client.all_images(prefix="M_", start=cursor, limit=batch)
        if not items:
            return collected, None
        for item in items:
            thumb = to_thumb(item)
            if (
                thumb is not None
                and thumb.char_id in known_ids
                and thumb.name not in seen
            ):
                seen.add(thumb.name)
                collected.append(thumb)
                if len(collected) >= limit:
                    return collected, thumb.name
        if cursor is None:
            return collected, None
    return collected, cursor


def save_thumb(directory: Path, thumb: Thumb, payload: bytes) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / thumb.filename
    tmp = path.with_suffix(".part")
    tmp.write_bytes(payload)
    tmp.replace(path)
    return path
