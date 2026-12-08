"""通用增量构建：探测 → 抓表 → 抓缩略图（可上传对象存储）→ 版本化产物。

更新策略：
- 数据表用 MediaWiki ``recentchanges``（只看 Data 命名空间）做探测，一次请求
  就能知道哪些页变了；再对变了的页发 ``If-Modified-Since`` 条件请求，没变 304。
- 图片按文件名枚举（``allimages&aiprefix=...``），只下本地还没有的，游标存在
  ``state.json``，可以随时中断续跑；配了对象存储就「抓到一张传一张」。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import shutil
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from huijiwiki.adapter import CatalogSpec, GameSpec, ImageItem, ImageRule
from huijiwiki.client import HTTP_NOT_MODIFIED, WikiError
from huijiwiki.config import KEEP_BUILDS, BuildLayout
from huijiwiki.games.gbf_profile import apply_profile
from huijiwiki.state import ImageProgress, PageState, State
from huijiwiki.storage import ObjectStore, StorageError, content_type_for

if TYPE_CHECKING:
    from huijiwiki.client import WikiClient

logger = logging.getLogger(__name__)

#: 一次最多并发挂起多少张待上传图片
_UPLOAD_BATCH = 16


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
    #: 抓到的新图同时上传到该存储（None 表示只落本地）
    upload: ObjectStore | None = None


@dataclass(frozen=True, slots=True)
class PullResult:
    """一次 pull 的结果摘要。"""

    version: str = ""
    counts: dict[str, int] = field(default_factory=dict)
    thumbs: int = 0
    uploaded: int = 0
    abilities: int = 0
    changed_pages: list[str] = field(default_factory=list)
    dry_run: bool = False

    @property
    def records(self) -> int:
        return sum(self.counts.values())

    def describe(self) -> str:
        prefix = "（dry-run）" if self.dry_run else ""
        detail = "、".join(f"{key} {value}" for key, value in self.counts.items())
        return (
            f"{prefix}记录 {self.records} 条（{detail}）、缩略图 {self.thumbs} 张、"
            f"上传 {self.uploaded} 张、角色页 {self.abilities} 个、"
            f"版本 {self.version or '-'}"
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
    stale = [
        key for key, catalog in spec.catalogs.items() if catalog.table_page in titles
    ]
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


def _apply_profiles(records: dict[str, list[dict[str, Any]]]) -> None:
    """给角色记录补上配队画像（roles/tags）。"""
    for record in records.get("characters", []):
        apply_profile(record)


async def pull(
    client: WikiClient,
    layout: BuildLayout,
    spec: GameSpec,
    options: PullOptions | None = None,
) -> PullResult:
    """抓取变化的数据表与缩略图，产出新版本。"""
    opts = options or PullOptions()
    layout.ensure_dirs()
    _migrate_legacy_thumbs(layout, spec)
    state = State.load(layout.state_file)

    records: dict[str, list[dict[str, Any]]] = {}
    fetched: dict[str, PageState] = {}
    changed: list[str] = []
    for key, catalog in spec.catalogs.items():
        payload, page_state = await _fetch_page(
            client,
            layout,
            key,
            catalog.table_page,
            state.pages.get(key),
            force=opts.force,
        )
        fetched[key] = page_state
        changed.append(key)
        records[key] = spec.parse_page(key, payload)

    ability_key = spec.ability_catalog
    if not opts.with_abilities and ability_key and not opts.dry_run:
        _apply_ability_cache(layout, spec, records[ability_key])
    fetched_abilities = 0
    if opts.with_abilities and ability_key and spec.ability_page and not opts.dry_run:
        fetched_abilities = await _fill_abilities(
            client, layout, spec, records[ability_key], state, opts
        )

    _apply_profiles(records)

    thumbs: dict[str, int] = {}
    uploaded = 0
    if opts.with_images and opts.image_limit > 0:
        for key, catalog in spec.catalogs.items():
            if catalog.image_rule is None:
                continue
            ids = _record_ids(records[key], catalog.record_id_field)
            saved, sent = await _pull_images(
                client, layout, catalog, state, ids, opts, upload=opts.upload
            )
            thumbs[key] = saved
            uploaded += sent

    version = _now()
    counts = {key: len(value) for key, value in records.items()}
    if opts.dry_run:
        return PullResult(
            version=version,
            counts=counts,
            thumbs=sum(thumbs.values()),
            uploaded=uploaded,
            abilities=fetched_abilities,
            changed_pages=changed,
            dry_run=True,
        )

    build = layout.build_dir(version)
    build.mkdir(parents=True, exist_ok=True)
    for key, catalog in spec.catalogs.items():
        _write_json(build / catalog.record_file, records[key])
    manifest = {
        "version": version,
        "game": spec.key,
        "built_at": version,
        "counts": counts,
        "thumbs_downloaded": sum(thumbs.values()),
        "thumbs_uploaded": uploaded,
        "abilities_fetched": fetched_abilities,
        "pages": {
            key: {
                "page": spec.catalogs[key].table_page,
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
        counts=counts,
        thumbs=sum(thumbs.values()),
        uploaded=uploaded,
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
    previous = _previous_abilities(layout, spec, spec.ability_catalog or "characters")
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
    layout: BuildLayout, spec: GameSpec, catalog: str
) -> dict[int, dict[str, Any]]:
    """从最近的带能力数据的旧版本里取缓存，避免重复抓 1000 多个角色页。"""
    directory = layout.builds_dir
    if not directory.is_dir():
        return {}
    record_file = spec.catalogs[catalog].record_file
    for build in sorted((d for d in directory.iterdir() if d.is_dir()), reverse=True):
        path = build / record_file
        if not path.is_file():
            # 旧版产物（单目录时代）叫 records.json
            path = build / "records.json"
        if not path.is_file():
            continue
        cache = _read_ability_cache(path)
        if cache:
            return cache
    return {}


def _read_ability_cache(path: Path) -> dict[int, dict[str, Any]]:
    try:
        records = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return {}
    cache: dict[int, dict[str, Any]] = {}
    for record in records:
        if not isinstance(record, dict):
            continue
        raw_id = record.get("id")
        abilities = record.get("abilities")
        if isinstance(raw_id, int) and abilities:
            cache[raw_id] = {
                "abilities": abilities,
                "ability_revid": record.get("ability_revid", 0),
            }
    return cache


def _apply_ability_cache(
    layout: BuildLayout, spec: GameSpec, records: list[dict[str, Any]]
) -> None:
    """本轮不抓角色页时，把历史版本里的技能补回记录，避免整表重灌清空技能。"""
    cache = _previous_abilities(layout, spec, spec.ability_catalog or "characters")
    if not cache:
        return
    restored = 0
    for record in records:
        raw_id = record.get("id")
        if not isinstance(raw_id, int) or record.get("abilities"):
            continue
        cached = cache.get(raw_id)
        if cached:
            record["abilities"] = cached["abilities"]
            record["ability_revid"] = cached.get("ability_revid", 0)
            restored += 1
    if restored:
        logger.info("从历史版本补回 %d 个角色的技能数据", restored)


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


def _record_ids(records: list[dict[str, Any]], field: str) -> set[int]:
    ids: set[int] = set()
    for record in records:
        raw = record.get(field)
        if isinstance(raw, int):
            ids.add(raw)
        elif isinstance(raw, str) and raw.isdigit():
            ids.add(int(raw))
    return ids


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
        payload = response.body or b""
        if not payload.lstrip().startswith(b"{"):
            # action=raw 偶发 200 空 body / 挑战页：退到 api.php 取正文
            try:
                payload = (await client.get_page_content(page)).encode()
            except WikiError as exc:
                if not cached.is_file():
                    msg = f"{page} 取不到正文：{exc}"
                    raise BuildError(msg) from exc
                logger.warning("%s 取不到正文，沿用本地缓存：%s", page, exc)
                payload = cached.read_bytes()
        cached.write_bytes(payload)
    last = response.last_modified or (previous.last_modified if previous else None)
    return payload, PageState(
        last_modified=last,
        fetched_at=_now(),
        sha1=hashlib.sha1(payload).hexdigest(),
    )


async def _pull_images(  # noqa: PLR0913, PLR0917 - 分步函数，参数顺序固定
    client: WikiClient,
    layout: BuildLayout,
    catalog: CatalogSpec,
    state: State,
    known_ids: set[int],
    options: PullOptions,
    *,
    upload: ObjectStore | None,
) -> tuple[int, int]:
    """按 catalog 枚举并下载缺失缩略图，返回 (新下载, 已上传)。"""
    rule = catalog.image_rule
    if rule is None or options.image_limit <= 0:
        return 0, 0
    progress = state.images.setdefault(catalog.key, ImageProgress())
    if progress.complete and not options.refresh_images:
        logger.info("%s：缩略图此前已枚举完成，跳过", catalog.key)
        return 0, 0
    if options.refresh_images:
        progress.last = None
        progress.complete = False
    target_dir = layout.thumbs_dir_for(catalog.key)
    target_dir.mkdir(parents=True, exist_ok=True)
    retried, retried_sent = await _retry_failed(
        client, target_dir, progress, upload=upload, upload_prefix=catalog.key
    )
    saved, sent, scanned, cursor = await _download_new(
        client,
        target_dir,
        rule,
        known_ids,
        start=progress.last,
        limit=options.image_limit,
        failed=progress.failed,
        upload=upload,
        upload_prefix=catalog.key,
    )
    saved += retried
    sent += retried_sent
    progress.last = cursor
    if cursor is None:
        progress.complete = True
    logger.info(
        "%s：扫描 %d 张，新下载 %d 张，上传 %d 张", catalog.key, scanned, saved, sent
    )
    return saved, sent


async def _retry_failed(
    client: WikiClient,
    target_dir: Path,
    progress: ImageProgress,
    *,
    upload: ObjectStore | None,
    upload_prefix: str,
) -> tuple[int, int]:
    """重试上一轮失败的图；成功则从待办里移除。"""
    saved = 0
    sent = 0
    for name, url in list(progress.failed.items()):
        target = target_dir / name
        if target.exists():
            progress.failed.pop(name, None)
            continue
        try:
            data = await client.download_image(url)
        except WikiError as exc:
            logger.warning("缩略图重试仍失败，留待下一轮：%s（%s）", name, exc)
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        progress.failed.pop(name, None)
        saved += 1
        if upload is not None:
            sent += await _upload_one(upload, upload_prefix, name, data)
    return saved, sent


async def _download_new(  # noqa: C901, PLR0913 - 分步函数，参数顺序固定
    client: WikiClient,
    target_dir: Path,
    rule: ImageRule,
    known_ids: set[int],
    *,
    start: str | None,
    limit: int,
    failed: dict[str, str],
    upload: ObjectStore | None,
    upload_prefix: str,
) -> tuple[int, int, int, str | None]:
    """从 ``start`` 起枚举并下载缺失的缩略图。

    返回 (新增下载, 已上传, 扫描, 下一游标)；游标为 None 表示扫完了。
    """
    saved = 0
    sent = 0
    scanned = 0
    cursor = start or rule.prefix
    pending: list[asyncio.Task[int]] = []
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
            try:
                data = await _download_one(client, target_dir, planned)
            except WikiError as exc:
                # 单张图抓失败（网络抖动/代理断流）不该毁掉整轮构建；记进待办，
                # 下一轮开跑时会先重试（枚举游标已经越过它，不能指望重扫）
                failed[planned.local_name] = planned.url
                logger.warning(
                    "缩略图下载失败，记入待重试：%s（%s）", planned.name, exc
                )
                continue
            if data is None:
                continue
            failed.pop(planned.local_name, None)
            saved += 1
            if upload is not None:
                pending.append(
                    asyncio.create_task(
                        _upload_one(upload, upload_prefix, planned.local_name, data)
                    )
                )
                finished = [task for task in pending if task.done()]
                if finished:
                    sent += sum(task.result() for task in finished)
                    pending = [task for task in pending if not task.done()]
                if len(pending) >= _UPLOAD_BATCH:
                    # 只等「最先完成的那批」，避免个别慢上传把整条流水线卡住
                    done, _ = await asyncio.wait(
                        pending, return_when=asyncio.FIRST_COMPLETED
                    )
                    sent += sum(task.result() for task in done)
                    pending = [task for task in pending if not task.done()]
            if saved >= limit:
                break
        if cursor is None:
            break
    if pending:
        sent += sum(await asyncio.gather(*pending))
    return saved, sent, scanned, cursor


async def _download_one(
    client: WikiClient, target_dir: Path, item: ImageItem
) -> bytes | None:
    """下载一张图；已存在则跳过并返回 None。"""
    target = target_dir / item.local_name
    if target.exists():
        return None
    data = await client.download_image(item.url)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)
    return data


async def _upload_one(
    store: ObjectStore, prefix: str, local_name: str, data: bytes
) -> int:
    """上传一张缩略图；失败只告警（留给后续 sync 补传），不打断整个构建。"""
    key = f"{prefix}/M_{local_name}"
    try:
        await store.put(key, data, content_type=content_type_for(key))
    except StorageError as exc:
        logger.warning("上传失败，留给 sync 补传：%s（%s）", key, exc)
        return 0
    return 1


async def sync_images(  # noqa: PLR0913 - 同步接口，参数已尽量收敛
    store: ObjectStore,
    layout: BuildLayout,
    spec: GameSpec,
    *,
    catalog: str | None = None,
    dry_run: bool = False,
    concurrency: int = 8,
) -> dict[str, int]:
    """把本地已有的缩略图补齐到对象存储（一次性迁移与人工兜底都用它）。"""
    result: dict[str, int] = {}
    for key, catalog_spec in spec.catalogs.items():
        if catalog is not None and key != catalog:
            continue
        if catalog_spec.image_rule is None:
            continue
        target_dir = layout.thumbs_dir_for(key)
        if not target_dir.is_dir():
            result[key] = 0
            continue
        local_names = sorted(p.name for p in target_dir.iterdir() if p.is_file())
        remote = set(await store.list(f"{key}/"))
        missing = [name for name in local_names if f"{key}/M_{name}" not in remote]
        sem = asyncio.Semaphore(max(1, concurrency))

        async def push(
            name: str,
            *,
            key: str = key,
            sem: asyncio.Semaphore = sem,
            target_dir: Path = target_dir,
        ) -> int:
            if dry_run:
                return 1
            data = (target_dir / name).read_bytes()
            async with sem:
                return await _upload_one(store, key, name, data)

        sent = (
            sum(await asyncio.gather(*(push(name) for name in missing)))
            if missing
            else 0
        )
        logger.info(
            "%s：本地 %d 张，远端缺失 %d 张，已上传 %d 张",
            key,
            len(local_names),
            len(missing),
            sent,
        )
        result[key] = sent
    return result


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


def _migrate_legacy_thumbs(layout: BuildLayout, spec: GameSpec) -> None:
    """把旧版扁平的 thumbs/*.jpg 按文件名规则挪进各自 catalog 目录。"""
    root = layout.thumbs_dir
    if not root.is_dir():
        return
    rules = {
        catalog.key: catalog.image_rule
        for catalog in spec.catalogs.values()
        if catalog.image_rule is not None
    }
    prefix_digits = {
        catalog.key: catalog.image_prefix.removeprefix("M_")
        for catalog in spec.catalogs.values()
    }
    moved = 0
    for path in root.iterdir():
        if not path.is_file() or not path.name.endswith(".jpg"):
            continue
        for key, rule in rules.items():
            match = rule.pattern.match(f"M_{path.name}")
            if match is None:
                continue
            digits = prefix_digits.get(key, "")
            if digits and not path.name.startswith(digits):
                continue
            target_dir = layout.thumbs_dir_for(key)
            target_dir.mkdir(parents=True, exist_ok=True)
            target = target_dir / path.name
            if not target.exists():
                path.replace(target)
                moved += 1
            else:
                path.unlink()
            break
    if moved:
        logger.info("迁移旧缩略图 %d 张到按目录结构", moved)


def _prune_builds(layout: BuildLayout, state: State) -> None:
    keep = set(state.builds)
    for directory in layout.builds_dir.iterdir():
        if directory.is_dir() and directory.name not in keep:
            shutil.rmtree(directory, ignore_errors=True)


def promote(layout: BuildLayout, version: str) -> None:
    """把 ``current`` 原子地切到指定版本。"""
    directory = layout.build_dir(version)
    if not directory.is_dir() or not list(directory.glob("*.json")):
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


def verify(
    layout: BuildLayout, spec: GameSpec, version: str | None = None
) -> dict[str, Any]:
    """校验某个版本是否完整，并统计各 catalog 的缩略图缺口。"""
    chosen = version or latest_version(layout)
    if chosen is None:
        msg = "还没有任何构建版本"
        raise BuildError(msg)
    directory = layout.build_dir(chosen)
    if not directory.is_dir():
        msg = f"版本不存在：{chosen}"
        raise BuildError(msg)
    catalog_counts: dict[str, int] = {}
    thumb_gaps: dict[str, list[int]] = {}
    for key, catalog in spec.catalogs.items():
        path = directory / catalog.record_file
        if not path.is_file():
            msg = f"版本缺少 {catalog.record_file}：{chosen}"
            raise BuildError(msg)
        records = json.loads(path.read_text(encoding="utf-8"))
        ids = [
            int(item["id"])
            for item in records
            if isinstance(item, dict) and str(item.get("id", "")).isdigit()
        ]
        catalog_counts[key] = len(records)
        thumb_gaps[key] = _missing_thumbs(layout, key, catalog, ids)
    total = sum(len(v) for v in thumb_gaps.values())
    return {
        "version": chosen,
        "counts": catalog_counts,
        "thumb_files": sum(
            1
            for key in thumb_gaps
            if layout.thumbs_dir_for(key).is_dir()
            for _ in layout.thumbs_dir_for(key).iterdir()
        ),
        "missing_thumbs": total,
        "missing_by_catalog": {key: len(v) for key, v in thumb_gaps.items()},
    }


def _missing_thumbs(
    layout: BuildLayout, key: str, catalog: CatalogSpec, ids: list[int]
) -> list[int]:
    if catalog.image_rule is None:
        # 皮肤这类没有缩略图文件，不参与缺口统计
        return []
    covered: set[int] = set()
    directory = layout.thumbs_dir_for(key)
    if directory.is_dir():
        for path in directory.iterdir():
            rule = catalog.image_rule
            match = rule.pattern.match(f"M_{path.name}") if rule else None
            if match is not None:
                covered.add(catalog.image_rule.id_from_match(match))
    return sorted(set(ids) - covered)
