"""GBF 角色数据构建：增量探测 → 抓表 → 抓缩略图 → 版本化产物。

更新策略：
- 数据表用 MediaWiki ``recentchanges``（ns=3500）做探测，一次请求就能知道哪些
  ``Data:`` 页变了；再对变了的页发 ``If-Modified-Since`` 条件请求，没变则 304。
- 图片按文件名枚举（``allimages&aiprefix=M_``），只下本地还没有的，游标存在
  ``state.json``，可以随时中断续跑。
"""

from __future__ import annotations

import hashlib
import json
import logging
import shutil
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

from qq_bot.gbf.client import HTTP_NOT_MODIFIED
from qq_bot.gbf.config import PAGES, BuildLayout
from qq_bot.gbf.images import fetch_thumbs, save_thumb
from qq_bot.gbf.state import PageState, State
from qq_bot.gbf.tables import (
    Character,
    TableError,
    build_characters,
    characters_to_json,
    parse_tabx,
)

if TYPE_CHECKING:
    from qq_bot.gbf.client import GbfClient

logger = logging.getLogger(__name__)


class BuildError(RuntimeError):
    """构建失败（缺数据、产物不一致等）。"""


@dataclass(frozen=True, slots=True)
class CheckResult:
    """一次增量探测的结果。"""

    checked_at: str
    changes: list[str]
    stale_pages: list[str]

    def describe(self) -> str:
        if not self.changes:
            return "Data 命名空间没有新改动"
        unique = list(dict.fromkeys(self.changes))
        head = f"Data 命名空间有 {len(self.changes)} 条改动（{len(unique)} 个页面）"
        if self.stale_pages:
            return (
                head + "，其中需要重建：" + "、".join(dict.fromkeys(self.stale_pages))
            )
        return head + "，与已接入的数据表无关"


@dataclass(slots=True)
class PullResult:
    """一次 pull 的结果摘要。"""

    version: str = ""
    characters: int = 0
    thumbs: int = 0
    changed_pages: list[str] | None = None
    dry_run: bool = False

    def describe(self) -> str:
        prefix = "（dry-run）" if self.dry_run else ""
        return (
            f"{prefix}角色 {self.characters} 个、本次下载缩略图 {self.thumbs} 张、"
            f"版本 {self.version or '-'}"
        )


def _now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _stamp() -> str:
    return datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")


def _sha1(payload: bytes) -> str:
    return hashlib.sha1(payload).hexdigest()


def _latest_timestamp(changes: list[dict[str, object]]) -> str | None:
    stamps = [str(c.get("timestamp", "")) for c in changes if c.get("timestamp")]
    return max(stamps) if stamps else None


async def check(client: GbfClient, layout: BuildLayout) -> CheckResult:
    """只问「有没有变」：一次 recentchanges，不下载正文。"""
    state = State.load(layout.state_file)
    changes = await client.recent_changes(since=state.rc_cursor)
    titles = [str(c.get("title", "")) for c in changes]
    stale = [title for title in titles if title in PAGES.values()]
    state.checked_at = _now()
    state.rc_cursor = _latest_timestamp(changes) or state.rc_cursor
    state.save(layout.state_file)
    return CheckResult(checked_at=state.checked_at, changes=titles, stale_pages=stale)


async def pull(  # noqa: PLR0913 - 构建参数由 CLI 一一对应
    client: GbfClient,
    layout: BuildLayout,
    *,
    force: bool = False,
    with_images: bool = True,
    image_limit: int = 200,
    refresh_images: bool = False,
    dry_run: bool = False,
) -> PullResult:
    """抓取变化的数据表与缩略图，产出新版本。"""
    layout.ensure_dirs()
    state = State.load(layout.state_file)
    result = PullResult(dry_run=dry_run)

    if not force:
        changes = await client.recent_changes(since=state.rc_cursor)
        titles = [str(c.get("title", "")) for c in changes]
        result.changed_pages = titles
        stale = set(titles)
        state.rc_cursor = _latest_timestamp(changes) or state.rc_cursor
        state.checked_at = _now()
    else:
        stale = set(PAGES.values())
        result.changed_pages = sorted(stale)

    raw, fetched = await _fetch_pages(client, layout, state, stale, force=force)

    try:
        rows = parse_tabx(raw["characters"])
    except TableError as exc:
        raise BuildError(str(exc)) from exc
    characters = build_characters(rows)
    if not characters:
        raise BuildError("角色表解析结果为空")
    result.characters = len(characters)

    thumbs = 0
    if with_images and not dry_run and (refresh_images or not state.images_complete):
        thumbs = await _pull_thumbs(
            client, layout, state, {c.id for c in characters}, limit=image_limit
        )
    result.thumbs = thumbs

    if dry_run:
        return result

    state.pages.update(fetched)
    version = _stamp()
    _write_build(layout, version, characters, state)
    result.version = version
    state.save(layout.state_file)
    promote(layout, version)
    return result


def _read_raw(layout: BuildLayout, key: str) -> bytes:
    path = layout.raw_dir / f"{key}.tabx"
    if not path.is_file():
        raise BuildError(f"缺少缓存的原始数据：{path}")
    return path.read_bytes()


def _write_raw(layout: BuildLayout, key: str, payload: bytes) -> None:
    layout.raw_dir.mkdir(parents=True, exist_ok=True)
    (layout.raw_dir / f"{key}.tabx").write_bytes(payload)


async def _fetch_pages(
    client: GbfClient,
    layout: BuildLayout,
    state: State,
    stale: set[str],
    *,
    force: bool,
) -> tuple[dict[str, bytes], dict[str, PageState]]:
    """按需抓数据表原文：未变动的直接读本地缓存，变动的走条件请求。"""
    raw: dict[str, bytes] = {}
    fetched: dict[str, PageState] = {}
    for key, page in PAGES.items():
        cached = state.pages.get(page)
        if page not in stale and cached is not None and cached.sha1:
            raw[key] = _read_raw(layout, key)
            fetched[page] = cached
            continue
        snapshot = await client.get_raw(
            page,
            last_modified=None if force else (cached.last_modified if cached else None),
        )
        if snapshot.status == HTTP_NOT_MODIFIED and cached is not None:
            raw[key] = _read_raw(layout, key)
            fetched[page] = cached
            continue
        if snapshot.body is None:
            msg = f"{page} 返回空响应"
            raise BuildError(msg)
        raw[key] = snapshot.body
        _write_raw(layout, key, snapshot.body)
        fetched[page] = PageState(
            last_modified=snapshot.last_modified,
            fetched_at=_now(),
            sha1=_sha1(snapshot.body),
        )
    return raw, fetched


async def _pull_thumbs(
    client: GbfClient,
    layout: BuildLayout,
    state: State,
    known_ids: set[int],
    *,
    limit: int,
) -> int:
    if limit <= 0:
        return 0
    layout.thumbs_dir.mkdir(parents=True, exist_ok=True)
    # 角色 id 都是 3 开头，从 M_3 起跳可直接跳过几千张武器缩略图。
    thumbs, next_cursor = await fetch_thumbs(
        client, known_ids, start=state.images_last or "M_3", limit=limit
    )
    saved = 0
    for thumb in thumbs:
        path = layout.thumbs_dir / thumb.filename
        if path.is_file():
            continue
        payload = await client.download_image(thumb.url)
        save_thumb(layout.thumbs_dir, thumb, payload)
        saved += 1
    if next_cursor:
        state.images_last = next_cursor
    else:
        # 一轮枚举走完：标记完成，之后的 pull 不再扫图片，除非显式 --refresh-images。
        state.images_last = None
        state.images_complete = True
    logger.info("缩略图：枚举 %d 张，新下载 %d 张", len(thumbs), saved)
    return saved


def _write_build(
    layout: BuildLayout,
    version: str,
    characters: list[Character],
    state: State,
) -> None:
    directory = layout.build_dir(version)
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "characters.json").write_text(
        characters_to_json(characters), encoding="utf-8"
    )
    manifest = {
        "version": version,
        "built_at": _now(),
        "pages": {
            page: {"last_modified": value.last_modified, "sha1": value.sha1}
            for page, value in state.pages.items()
        },
        "counts": {
            "characters": len(characters),
            "thumbs": len(list(layout.thumbs_dir.glob("*.jpg")))
            if layout.thumbs_dir.is_dir()
            else 0,
        },
    }
    (directory / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8"
    )
    state.builds.append(version)
    # 只保留最近 4 个版本，磁盘上同步清理更老的产物。
    state.builds = state.builds[-4:]
    for old in layout.builds_dir.iterdir():
        if old.is_dir() and old.name not in state.builds:
            shutil.rmtree(old, ignore_errors=True)


def promote(layout: BuildLayout, version: str) -> Path:
    """把 ``current`` 原子指向指定版本。"""
    directory = layout.build_dir(version)
    if not (directory / "characters.json").is_file():
        msg = f"版本不存在或不完整：{version}"
        raise BuildError(msg)
    target = layout.current_link
    tmp = target.with_name(".current.tmp")
    if tmp.is_symlink() or tmp.exists():
        tmp.unlink()
    tmp.symlink_to(Path("build") / version, target_is_directory=True)
    tmp.replace(target)
    return directory


def latest_version(layout: BuildLayout) -> str | None:
    if not layout.builds_dir.is_dir():
        return None
    versions = sorted(p.name for p in layout.builds_dir.iterdir() if p.is_dir())
    return versions[-1] if versions else None


def verify(layout: BuildLayout, version: str | None = None) -> dict[str, object]:
    """检查某版本产物是否完整。"""
    version = version or latest_version(layout)
    if version is None:
        raise BuildError("还没有任何构建版本")
    directory = layout.build_dir(version)
    characters_path = directory / "characters.json"
    if not characters_path.is_file():
        msg = f"{version} 缺少 characters.json"
        raise BuildError(msg)
    characters = json.loads(characters_path.read_text(encoding="utf-8"))
    if not isinstance(characters, list) or not characters:
        msg = f"{version} 角色表为空"
        raise BuildError(msg)
    missing = [
        c["id"]
        for c in characters
        if not (layout.thumbs_dir / f"{c['id']}_01.jpg").is_file()
    ]
    return {
        "version": version,
        "characters": len(characters),
        "missing_thumbs": len(missing),
        "missing_ids": missing[:10],
    }
