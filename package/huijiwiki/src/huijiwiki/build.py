"""通用增量构建：探测 → 抓表 → 抓缩略图 → 版本化产物。

更新策略：
- 数据表用 MediaWiki ``recentchanges``（只看 Data 命名空间）做探测，一次请求
  就能知道哪些页变了；再对变了的页发 ``If-Modified-Since`` 条件请求，没变 304。
- 图片按文件名枚举（``allimages&aiprefix=...``），只下本地还没有的，游标存在
  ``state.json``，可以随时中断续跑。
"""

from __future__ import annotations

import hashlib
import json
import logging
import shutil
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from huijiwiki.adapter import GameSpec, ImageItem, ImageRule
from huijiwiki.client import HTTP_NOT_MODIFIED
from huijiwiki.config import KEEP_BUILDS, BuildLayout
from huijiwiki.state import PageState, State

if TYPE_CHECKING:
    from huijiwiki.client import WikiClient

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
        stale = "、".join(dict.fromkeys(self.stale_pages))
        if stale:
            return head + "，其中需要重建：" + stale
        return head + "，与已接入的数据表无关"


@dataclass(frozen=True, slots=True)
class PullOptions:
    """一次拉取的开关。"""

    force: bool = False
    with_images: bool = True
    image_limit: int = 200
    refresh_images: bool = False
    #: 是否抓取角色页上的奥义 / 技能 / 被动
    with_abilities: bool = False
    #: 本次最多抓多少个角色页（0 表示不限，建议显式传值）
    ability_limit: int = 0
    #: 无视缓存，重新抓已抓过的角色页
    refresh_abilities: bool = False
    dry_run: bool = False


@dataclass(slots=True)
class PullResult:
    """一次 pull 的结果摘要。"""

    version: str = ""
    records: int = 0
    thumbs: int = 0
    abilities: int = 0
    changed_pages: list[str] = field(default_factory=list)
    dry_run: bool = False

    def describe(self) -> str:
        prefix = "（dry-run）" if self.dry_run else ""
        return (
            f"{prefix}记录 {self.records} 条、缩略图 {self.thumbs} 张、"
            f"角色页 {self.abilities} 个、版本 {self.version or '-'}"
        )


def _now() -> str:
    return datetime.now(tz=UTC).strftime("%Y%m%dT%H%M%SZ")


async def check(client: WikiClient, layout: BuildLayout, spec: GameSpec) -> CheckResult:
    """只问「有没有变」：一次 recentchanges，不下载正文。"""
    state = State.load(layout.state_file)
    changes = await client.recent_changes(
        since=state.rc_cursor, namespace=spec.namespace
    )
    titles = {str(item.get("title", "")) for item in changes}
    stale = [key for key, page in spec.pages.items() if page in titles]
    checked_at = _now()
    if changes:
        state.rc_cursor = str(changes[-1].get("timestamp") or state.rc_cursor or "")
    state.checked_at = checked_at
    state.save(layout.state_file)
    return CheckResult(
        checked_at=checked_at,
        changes=[str(item.get("title", "")) for item in changes],
        stale_pages=stale,
    )


async def pull(
    client: WikiClient,
    layout: BuildLayout,
    spec: GameSpec,
    options: PullOptions | None = None,
) -> PullResult:
    """抓取变化的数据表与缩略图，产出新版本。"""
    opts = options or PullOptions()
    layout.ensure_dirs()
    state = State.load(layout.state_file)
    payloads, fetched, changed = await _fetch_pages(
        client, layout, spec, state, force=opts.force
    )

    records: list[dict[str, Any]] = []
    for key, payload in payloads.items():
        records.extend(spec.parse_page(key, payload))
    ids = _record_ids(records, spec)

    fetched_abilities = 0
    if opts.with_abilities and spec.ability_page and not opts.dry_run:
        fetched_abilities = await _fill_abilities(
            client, layout, spec, records, state, opts
        )

    thumbs = 0
    if opts.with_images and spec.image_rule is not None:
        thumbs = await _pull_images(
            client,
            layout,
            spec,
            state,
            ids,
            limit=opts.image_limit,
            refresh=opts.refresh_images,
        )

    version = _now()
    if opts.dry_run:
        return PullResult(
            version=version,
            records=len(records),
            thumbs=thumbs,
            abilities=fetched_abilities,
            changed_pages=changed,
            dry_run=True,
        )

    build = layout.build_dir(version)
    build.mkdir(parents=True, exist_ok=True)
    _write_json(build / spec.record_file, records)
    manifest = {
        "version": version,
        "game": spec.key,
        "built_at": version,
        "records": len(records),
        "thumbs_downloaded": thumbs,
        "abilities_fetched": fetched_abilities,
        "pages": {
            key: {
                "page": spec.pages[key],
                "last_modified": page.last_modified,
                "sha1": page.sha1,
            }
            for key, page in fetched.items()
        },
    }
    _write_json(build / "manifest.json", manifest)

    state.pages.update(fetched)
    state.builds.append(version)
    state.builds = state.builds[-KEEP_BUILDS:]
    _prune_builds(layout, state)
    state.save(layout.state_file)
    promote(layout, version)
    return PullResult(
        version=version,
        records=len(records),
        thumbs=thumbs,
        abilities=fetched_abilities,
        changed_pages=changed,
    )


async def _fill_abilities(  # noqa: PLR0913, PLR0917 - 分步函数，参数顺序固定
    client: WikiClient,
    layout: BuildLayout,
    spec: GameSpec,
    records: list[dict[str, Any]],
    state: State,
    options: PullOptions,
) -> int:
    """给记录补上奥义 / 技能 / 被动：能复用上一版结果就复用，只抓缺失或变了的。"""
    previous = _previous_abilities(layout, spec)
    changed = await _changed_ability_ids(client, state)
    fetched = 0
    limit = options.ability_limit or len(records)
    page = spec.ability_page or ""
    parse = spec.parse_ability_page
    if parse is None:
        msg = f"{spec.key} 声明了 ability_page 却没有 parse_ability_page"
        raise BuildError(msg)
    ordered = [r for r in records if _as_int(r.get("id")) in changed]
    ordered += [r for r in records if _as_int(r.get("id")) not in changed]
    for record in ordered:
        raw_id = record.get("id")
        if not isinstance(raw_id, int):
            continue
        cached = previous.get(raw_id)
        has_fresh = bool(record.get("abilities"))
        if not options.refresh_abilities and raw_id not in changed and cached:
            record.setdefault("abilities", cached["abilities"])
            record.setdefault("ability_revid", cached.get("ability_revid", 0))
            continue
        if fetched >= limit or (has_fresh and raw_id not in changed):
            continue
        parsed = await client.parse_page(page.format(id=raw_id))
        record["abilities"] = parse(parsed.html)
        record["ability_revid"] = parsed.revid
        fetched += 1
        logger.info(
            "角色页 %s：奥义 %d / 技能 %d / 被动 %d",
            raw_id,
            *_counts(record["abilities"]),
        )
    if fetched:
        state.abilities_cursor = _now()
    return fetched


def _counts(payload: dict[str, list[dict[str, Any]]]) -> tuple[int, int, int]:
    return (
        len(payload.get("ougi") or []),
        len(payload.get("skill") or []),
        len(payload.get("passive") or []),
    )


def _previous_abilities(
    layout: BuildLayout, spec: GameSpec
) -> dict[int, dict[str, Any]]:
    """上一版 ``records.json`` 里已抓好的能力，用来跨构建复用。"""
    version = latest_version(layout)
    if version is None:
        return {}
    path = layout.build_dir(version) / spec.record_file
    if not path.is_file():
        return {}
    try:
        records = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return {}
    cache: dict[int, dict[str, Any]] = {}
    for record in records:
        raw_id = record.get("id") if isinstance(record, dict) else None
        abilities = record.get("abilities") if isinstance(record, dict) else None
        if isinstance(raw_id, int) and abilities:
            cache[raw_id] = {
                "abilities": abilities,
                "ability_revid": record.get("ability_revid", 0),
            }
    return cache


async def _changed_ability_ids(client: WikiClient, state: State) -> set[int]:
    """主命名空间里 ``Char/...`` 的改动 → 需要重抓的角色 id。"""
    if not state.abilities_cursor:
        return set()
    changes = await client.recent_changes(since=state.abilities_cursor, namespace=0)
    ids: set[int] = set()
    for item in changes:
        title = str(item.get("title", ""))
        prefix, _, suffix = title.partition("/")
        if prefix == "Char" and suffix.isdigit():
            ids.add(int(suffix))
    return ids


def _record_ids(records: list[dict[str, Any]], spec: GameSpec) -> set[int]:
    ids: set[int] = set()
    for record in records:
        raw = record.get(spec.record_id_field)
        if isinstance(raw, int):
            ids.add(raw)
        elif isinstance(raw, str) and raw.isdigit():
            ids.add(int(raw))
    return ids


async def _fetch_pages(
    client: WikiClient,
    layout: BuildLayout,
    spec: GameSpec,
    state: State,
    *,
    force: bool,
) -> tuple[dict[str, bytes], dict[str, PageState], list[str]]:
    """按需抓数据表原文：未变动的读本地缓存，变动的走条件请求。"""
    payloads: dict[str, bytes] = {}
    fetched: dict[str, PageState] = {}
    changed: list[str] = []
    for key, page in spec.pages.items():
        payload, page_state = await _fetch_page(
            client, layout, key, page, state.pages.get(key), force=force
        )
        payloads[key] = payload
        fetched[key] = page_state
        changed.append(key)
    return payloads, fetched, changed


async def _fetch_page(  # noqa: PLR0913 - 分步函数，参数顺序固定
    client: WikiClient,
    layout: BuildLayout,
    key: str,
    page: str,
    previous: PageState | None,
    *,
    force: bool,
) -> tuple[bytes, PageState]:
    cached = layout.raw_dir / f"{key}.tabx"
    last_modified = None if force else (previous.last_modified if previous else None)
    response = await client.get_raw(page, last_modified=last_modified)
    if response.status == HTTP_NOT_MODIFIED:
        if not cached.is_file():
            msg = f"{page} 返回 304 但本地没有缓存：{cached}"
            raise BuildError(msg)
        payload = cached.read_bytes()
    else:
        if response.body is None:
            msg = f"{page} 返回空内容（HTTP {response.status}）"
            raise BuildError(msg)
        payload = response.body
        cached.write_bytes(payload)
    last = response.last_modified or (previous.last_modified if previous else None)
    return payload, PageState(
        last_modified=last,
        fetched_at=_now(),
        sha1=hashlib.sha1(payload).hexdigest(),
    )


async def _pull_images(  # noqa: PLR0913 - 分步函数，参数顺序固定
    client: WikiClient,
    layout: BuildLayout,
    spec: GameSpec,
    state: State,
    known_ids: set[int],
    *,
    limit: int,
    refresh: bool,
) -> int:
    rule = spec.image_rule
    if rule is None or limit <= 0:
        return 0
    if state.images_complete and not refresh:
        logger.info("缩略图此前已枚举完成，跳过（--refresh-images 可重扫）")
        return 0
    layout.thumbs_dir.mkdir(parents=True, exist_ok=True)
    if refresh:
        state.images_last = None
        state.images_complete = False
    saved, scanned, cursor = await _download_new(
        client, layout, rule, known_ids, start=state.images_last, limit=limit
    )
    state.images_last = cursor
    if cursor is None:
        state.images_complete = True
    logger.info("缩略图：扫描 %d 张，新下载 %d 张", scanned, saved)
    return saved


async def _download_new(  # noqa: PLR0913 - 分步函数，参数顺序固定
    client: WikiClient,
    layout: BuildLayout,
    rule: ImageRule,
    known_ids: set[int],
    *,
    start: str | None,
    limit: int,
) -> tuple[int, int, str | None]:
    """从 ``start`` 起枚举并下载缺失的缩略图，返回 (新增, 扫描, 下一游标)。"""
    saved = 0
    scanned = 0
    cursor = start or rule.prefix
    while saved < limit:
        items, cursor = await client.all_images(
            prefix=rule.prefix, start=cursor, limit=50
        )
        scanned += len(items)
        if not items:
            break
        for item in items:
            planned = _plan_image(item, rule, known_ids)
            if planned is None:
                continue
            saved += await _download_one(client, layout, planned)
            if saved >= limit:
                break
        if cursor is None:
            break
    return saved, scanned, cursor


async def _download_one(
    client: WikiClient, layout: BuildLayout, item: ImageItem
) -> int:
    target = layout.thumbs_dir / item.local_name
    if target.exists():
        return 0
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(await client.download_image(item.url))
    return 1


def _plan_image(
    item: dict[str, Any], rule: ImageRule, known_ids: set[int]
) -> ImageItem | None:
    name = str(item.get("name", ""))
    match = rule.match(name)
    if match is None:
        return None
    record_id = rule.id_from_match(match)
    if record_id not in known_ids:
        return None
    url = str(item.get("url", ""))
    if not url:
        return None
    return ImageItem(
        name=name,
        url=url,
        record_id=record_id,
        local_name=rule.name_from_match(match),
        width=_as_int(item.get("width")),
        height=_as_int(item.get("height")),
    )


def _as_int(value: object) -> int:
    try:
        return int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return 0


def _write_json(path: Path, payload: Any) -> None:
    tmp = path.with_suffix(path.suffix + ".part")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(path)


def _prune_builds(layout: BuildLayout, state: State) -> None:
    keep = set(state.builds)
    for directory in layout.builds_dir.iterdir():
        if directory.is_dir() and directory.name not in keep:
            shutil.rmtree(directory, ignore_errors=True)


def promote(layout: BuildLayout, version: str) -> None:
    """把 ``current`` 原子地切到指定版本。"""
    directory = layout.build_dir(version)
    if not directory.is_dir() or not list(directory.glob("records.json")):
        msg = f"版本不存在或不完整：{version}"
        raise BuildError(msg)
    target = layout.current_link
    staging = layout.root / f".current.{version}.tmp"
    if staging.is_symlink():
        staging.unlink()
    staging.symlink_to(Path("build") / version, target_is_directory=True)
    staging.replace(target)


def latest_version(layout: BuildLayout) -> str | None:
    directory = layout.builds_dir
    if not directory.is_dir():
        return None
    builds = sorted(d.name for d in directory.iterdir() if d.is_dir())
    return builds[-1] if builds else None


def _missing_thumbs(layout: BuildLayout, ids: list[int]) -> list[int]:
    covered: set[int] = set()
    if layout.thumbs_dir.is_dir():
        for path in layout.thumbs_dir.iterdir():
            prefix = path.name.split("_", 1)[0]
            if prefix.isdigit():
                covered.add(int(prefix))
    return sorted(set(ids) - covered)


def verify(layout: BuildLayout, version: str | None = None) -> dict[str, Any]:
    """校验某个版本是否完整，并统计缩略图缺口。"""
    chosen = version or latest_version(layout)
    if chosen is None:
        msg = "还没有任何构建版本"
        raise BuildError(msg)
    directory = layout.build_dir(chosen)
    record_files = list(directory.glob("records.json")) if directory.is_dir() else []
    if not record_files:
        msg = f"版本不存在或不完整：{chosen}"
        raise BuildError(msg)
    records = json.loads(record_files[0].read_text(encoding="utf-8"))
    ids = [
        int(item["id"])
        for item in records
        if isinstance(item, dict) and str(item.get("id", "")).isdigit()
    ]
    missing = _missing_thumbs(layout, ids)
    return {
        "version": chosen,
        "records": len(records),
        "missing_thumbs": len(missing),
        "missing_ids": missing[:50],
    }
