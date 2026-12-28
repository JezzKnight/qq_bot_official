"""Collect direct group images and prepare them for vision analysis."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import mimetypes
import os
import tempfile
from collections import deque
from contextlib import suppress
from pathlib import Path
from typing import TYPE_CHECKING, Any

from qq_bot.ai.image_prep import sniff_image_mime
from qq_bot.media.analysis import analyze_media
from qq_bot.media.animation import PreparedMedia, prepare_media
from qq_bot.media.download import download_original
from qq_bot.memory import media_repository
from qq_bot.services.client_factory import (
    sticker_vision_config_error,
    sticker_vision_configured,
    vision_configured,
)
from qq_bot.video.config import VideoConfig, get_video_config

from .sticker_sync import refresh_catalog, stickers_dir

if TYPE_CHECKING:
    from collections.abc import Mapping

    from qq_bot.memory.pg_repo import PgRepository
    from qq_bot.platform.ports import Incoming, MediaRef

logger = logging.getLogger(__name__)

_ENV_COLLECTION_ENABLED = "STICKER_COLLECTION_ENABLED"
_TRUE = frozenset({"1", "true", "yes", "on"})
_FALSE = frozenset({"0", "false", "no", "off"})
_IDLE_SECONDS = 0.5
_NOTE_POLL_SECONDS = 0.05
_MAX_CONTEXT_MESSAGES = 5
_CONTEXT_LIMIT = 200
_MAX_NOTES = 8
_TEXT_LIMIT = 300
_USE_LIMIT = 80
_MAX_USES = 5
_EXTENSIONS = {
    "image/png": "png",
    "image/jpeg": "jpg",
    "image/gif": "gif",
    "image/webp": "webp",
    "image/bmp": "bmp",
    "image/tiff": "tiff",
    "image/avif": "avif",
}


class _State:
    def __init__(self) -> None:
        self.preferred: deque[str] = deque()
        self.workers: list[asyncio.Task[None]] = []
        self.inflight: dict[tuple[int, int], asyncio.Task[str | None]] = {}
        self.wake: asyncio.Event | None = None
        self.download_sem: asyncio.Semaphore | None = None
        self.vision_sem: asyncio.Semaphore | None = None
        self.priority_ingest = 0


_state = _State()


def _clip(value: object, limit: int = _TEXT_LIMIT) -> str:
    if not isinstance(value, str):
        return ""
    text = " ".join(value.split())
    return text[:limit].rstrip() if limit > 0 else ""


def _clip_list(value: object) -> list[str]:
    if not isinstance(value, (list, tuple)):
        return []
    result: list[str] = []
    for item in value:
        text = _clip(item, _USE_LIMIT)
        if text and text not in result:
            result.append(text)
        if len(result) >= _MAX_USES:
            break
    return result


def _retained(analysis: Mapping[str, Any] | None) -> bool:
    return bool(
        analysis
        and analysis.get("is_sticker") is True
        and analysis.get("reusable") is True
    )


def _completed(asset: Mapping[str, Any] | None) -> bool:
    return bool(asset and asset.get("status") == "completed")


def _atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(
        dir=str(path.parent), prefix=f".{path.name}.", suffix=".tmp"
    )
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        Path(tmp).replace(path)
    except BaseException:
        with suppress(OSError):
            Path(tmp).unlink()
        raise


def _resolve_media_path(stored_path: str) -> Path | None:
    if not stored_path:
        return None
    base = stickers_dir().resolve()
    candidate = Path(stored_path)
    resolved = (candidate if candidate.is_absolute() else base / candidate).resolve()
    try:
        resolved.relative_to(base)
    except ValueError:
        return None
    return resolved


def _ensure_semaphores(cfg: VideoConfig) -> tuple[asyncio.Semaphore, asyncio.Semaphore]:
    limit = max(1, cfg.vision_concurrency)
    if _state.vision_sem is None:
        _state.vision_sem = asyncio.Semaphore(limit)
    if _state.download_sem is None:
        _state.download_sem = asyncio.Semaphore(limit)
    return _state.vision_sem, _state.download_sem


def _prioritize(sha: str, *, priority: bool = False) -> None:
    if not sha:
        return
    with suppress(ValueError):
        _state.preferred.remove(sha)
    (_state.preferred.appendleft if priority else _state.preferred.append)(sha)
    if _state.wake is not None:
        _state.wake.set()


async def _refresh_catalog(repo: PgRepository) -> None:
    try:
        await refresh_catalog(repo)
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 -- 外部请求、数据库或后台任务异常降级
        logger.warning("刷新表情包目录失败 error=%s", type(exc).__name__)


def _on_ingest_done(
    key: tuple[int, int], task: asyncio.Task[str | None], *, counted: bool
) -> None:
    if counted and _state.priority_ingest > 0:
        _state.priority_ingest -= 1
    if _state.inflight.get(key) is task:
        _state.inflight.pop(key, None)
    if _state.wake is not None:
        _state.wake.set()


def sticker_collection_enabled() -> bool:
    """后台群图片采集总开关，默认开。"""
    raw = os.getenv(_ENV_COLLECTION_ENABLED, "").strip().lower()
    if not raw or raw in _TRUE:
        return True
    if raw in _FALSE:
        return False
    msg = f"{_ENV_COLLECTION_ENABLED} 必须是布尔值（true/false）: {raw!r}"
    raise ValueError(msg)


def _collection_available() -> bool:
    return sticker_collection_enabled() and sticker_vision_configured()


def start_media_workers(repo: PgRepository | None) -> None:
    if _state.workers and any(not task.done() for task in _state.workers):
        return
    _state.workers.clear()
    if repo is None or not sticker_collection_enabled():
        return
    error = sticker_vision_config_error()
    if error:
        logger.warning("后台图片采集配置有问题: %s", error)
    if not sticker_vision_configured():
        return
    cfg = get_video_config()
    _ensure_semaphores(cfg)
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    _state.wake = asyncio.Event()
    for index in range(max(1, cfg.vision_concurrency)):
        _state.workers.append(
            loop.create_task(_worker_loop(repo), name=f"media-worker-{index}")
        )


async def shutdown_media_workers() -> None:
    tasks = {id(task): task for task in [*_state.workers, *_state.inflight.values()]}
    pending = list(tasks.values())
    _state.workers.clear()
    _state.inflight.clear()
    _state.preferred.clear()
    for task in pending:
        if not task.done():
            task.cancel()
    try:
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
    finally:
        _state.wake = None
        _state.download_sem = None
        _state.vision_sem = None
        _state.priority_ingest = 0


async def _wait_for_work() -> None:
    event = _state.wake
    if event is None:
        await asyncio.sleep(_IDLE_SECONDS)
        return
    event.clear()
    with suppress(asyncio.TimeoutError):
        await asyncio.wait_for(event.wait(), timeout=_IDLE_SECONDS)


async def _worker_loop(repo: PgRepository) -> None:
    while True:
        try:
            claim: dict[str, Any] | None = None
            preferred = _state.preferred.popleft() if _state.preferred else None
            if preferred:
                claim = await media_repository.claim_asset(repo.pool, sha256=preferred)
            if claim is None and _state.priority_ingest > 0:
                await _wait_for_work()
                continue
            if claim is None and not _state.preferred:
                claim = await media_repository.claim_asset(repo.pool)
            if claim is None:
                await _wait_for_work()
                continue
            await _process(repo, claim)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 -- 外部请求、数据库或后台任务异常降级
            logger.warning("媒体后台循环异常 error=%s", type(exc).__name__)
            await asyncio.sleep(_IDLE_SECONDS)


async def _load_raw(ref: MediaRef, cfg: VideoConfig) -> bytes:
    if ref.data:
        raw = bytes(ref.data)
    elif ref.url:
        downloaded = await download_original(ref.url, max_bytes=cfg.max_image_bytes)
        if not downloaded:
            msg = "image download failed"
            raise ValueError(msg)
        raw = bytes(downloaded)
    else:
        msg = "image reference lacks data and url"
        raise ValueError(msg)
    if not raw or len(raw) > cfg.max_image_bytes:
        msg = "image data is empty or too large"
        raise ValueError(msg)
    return raw


def _mime_extension(raw: bytes) -> tuple[str, str]:
    mime = sniff_image_mime(raw, fallback="").strip().lower()
    base = mime.split(";", 1)[0].strip()
    ext = _EXTENSIONS.get(base) or (mimetypes.guess_extension(base) or ".img").lstrip(
        "."
    )
    return mime or "application/octet-stream", ext or "img"


async def _delete_collected_original(repo: PgRepository, path: Path, sha: str) -> None:
    try:
        resolved = await asyncio.to_thread(path.resolve)
        base = await asyncio.to_thread(stickers_dir().resolve)
        if resolved.parent != await asyncio.to_thread((base / "collected").resolve):
            return
        rel_path = resolved.relative_to(base).as_posix()
        in_use = await repo.pool.fetchval(
            "SELECT EXISTS (SELECT 1 FROM stickers WHERE sha256 = $1 OR path = $2)",
            sha,
            rel_path,
        )
        if not in_use:
            await asyncio.to_thread(resolved.unlink)
    except FileNotFoundError:
        return
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 -- 外部请求、数据库或后台任务异常降级
        logger.warning("清理图片原文件失败 error=%s", type(exc).__name__)


def _task_value(task: asyncio.Task[str | None]) -> tuple[bool, str | None]:
    if not task.done() or task.cancelled():
        return False, None
    try:
        return True, task.result()
    except asyncio.CancelledError:
        return False, None
    except Exception:  # noqa: BLE001 -- 外部请求、数据库或后台任务异常降级
        return False, None


async def _ingest_image(
    repo: PgRepository,
    ref: MediaRef,
    message_id: int,
    index: int,
    *,
    priority: bool,
) -> str | None:
    try:
        row = await repo.pool.fetchrow(
            "SELECT asset_sha256 FROM message_media "
            "WHERE message_id = $1 AND attachment_index = $2",
            message_id,
            index,
        )
        if row is not None:
            existing_sha = str(row["asset_sha256"])
            _prioritize(existing_sha, priority=priority)
            return existing_sha
        cfg = get_video_config()
        _, download_sem = _ensure_semaphores(cfg)
        async with download_sem:
            raw = await _load_raw(ref, cfg)
        sha = hashlib.sha256(raw).hexdigest()
        _, ext = _mime_extension(raw)
        rel_path = f"collected/{sha}.{ext}"
        target = stickers_dir() / rel_path
        existing = await media_repository.get_asset(repo.pool, sha)
        wrote = False
        if not _completed(existing):
            await asyncio.to_thread(_atomic_write, target, raw)
            wrote = True
        record = await media_repository.register_asset(
            repo.pool,
            message_id=message_id,
            attachment_index=index,
            sha256=sha,
            path=rel_path,
        )
        actual_sha = str(record["sha256"])
        if wrote:
            try:
                refreshed = await media_repository.get_asset(repo.pool, sha)
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 -- 外部请求、数据库或后台任务异常降级
                refreshed = None
            if _completed(refreshed) and not _retained(
                (refreshed or {}).get("analysis")
            ):
                await _delete_collected_original(repo, target, sha)
        _prioritize(actual_sha, priority=priority)
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 -- 外部请求、数据库或后台任务异常降级
        logger.warning(
            "采集群图片失败 message_id=%s index=%s error=%s",
            message_id,
            index,
            type(exc).__name__,
        )
        return None
    else:
        return actual_sha


def _incoming_is_at(incoming: Incoming) -> bool:
    return bool(incoming.mentions and "self" in incoming.mentions)


def schedule_media(
    repo: PgRepository | None,
    incoming: Incoming,
    message_id: int,
    *,
    priority: bool = False,
) -> list[asyncio.Task[str | None]]:
    if not incoming.is_group or repo is None or not _collection_available():
        return []
    direct = [
        (index, ref)
        for index, ref in enumerate(incoming.images)
        if ref.kind == "image" and not ref.quoted
    ]
    if not direct:
        return []
    start_media_workers(repo)
    if not any(not task.done() for task in _state.workers):
        return []
    effective = priority or _incoming_is_at(incoming)
    tasks: list[asyncio.Task[str | None]] = []
    for index, ref in direct:
        key = (message_id, index)
        task = _state.inflight.get(key)
        counted = False
        if task is None or task.done():
            if effective:
                _state.priority_ingest += 1
                counted = True
            try:
                task = asyncio.create_task(
                    _ingest_image(repo, ref, message_id, index, priority=effective),
                    name=f"media-ingest-{message_id}-{index}",
                )
            except BaseException:
                if counted and _state.priority_ingest > 0:
                    _state.priority_ingest -= 1
                raise
            _state.inflight[key] = task
            task.add_done_callback(
                lambda done, k=key, c=counted: _on_ingest_done(k, done, counted=c)
            )
        tasks.append(task)
    return tasks


async def _analysis_context(repo: PgRepository, sha: str) -> str:
    try:
        row = await repo.pool.fetchrow(
            "SELECT m.id, m.group_id, m.content FROM message_media mm "
            "JOIN messages m ON m.id = mm.message_id "
            "WHERE mm.asset_sha256 = $1 AND m.group_id IS NOT NULL "
            "ORDER BY m.id ASC LIMIT 1",
            sha,
        )
        if row is None:
            return ""
        caption = _clip(row["content"], _CONTEXT_LIMIT)
        earlier_rows = await repo.pool.fetch(
            "SELECT content FROM messages "
            "WHERE group_id = $1 AND id < $2 AND content IS NOT NULL "
            "AND btrim(content) <> '' ORDER BY id DESC LIMIT $3",
            row["group_id"],
            row["id"],
            _MAX_CONTEXT_MESSAGES,
        )
        earlier = [
            text
            for text in (
                _clip(item["content"], _CONTEXT_LIMIT)
                for item in reversed(earlier_rows)
            )
            if text
        ]
        parts: list[str] = []
        if earlier:
            parts.append("此前群消息：\n" + "\n".join(f"- {t}" for t in earlier))
        if caption:
            parts.append(f"首次发送该图片的消息：{caption}")
        return "\n".join(parts)[:1600]
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 -- 外部请求、数据库或后台任务异常降级
        logger.warning(
            "读取图片分析上下文失败 sha=%s error=%s", sha[:12], type(exc).__name__
        )
        return ""


async def _prepare_analysis(
    raw: bytes, cfg: VideoConfig, context: str, *, sticker: bool = False
) -> tuple[PreparedMedia, dict[str, Any]]:
    prepared = await asyncio.to_thread(
        prepare_media,
        raw,
        default_frames=cfg.animation_default_frames,
        max_frames=cfg.animation_max_frames,
        frame_width=cfg.frame_width,
    )
    analysis = await analyze_media(prepared, context=context, sticker=sticker)
    return prepared, analysis


async def _process(repo: PgRepository, claim: dict[str, Any]) -> None:
    sha = str(claim["sha256"])
    claim_id = str(claim["claim_id"])
    try:
        resolved = _resolve_media_path(str(claim["path"]))
        if resolved is None or not await asyncio.to_thread(resolved.is_file):
            msg = "unsafe or missing media path"
            raise FileNotFoundError(msg)  # noqa: TRY301 -- 统一记录任务失败状态
        raw = await asyncio.to_thread(resolved.read_bytes)
        cfg = get_video_config()
        vision_sem, _ = _ensure_semaphores(cfg)
        async with vision_sem:
            context = await _analysis_context(repo, sha)
            prepared, analysis = await _prepare_analysis(
                raw, cfg, context, sticker=True
            )
        if not await media_repository.complete_asset(
            repo.pool,
            sha256=sha,
            claim_id=claim_id,
            mime=prepared.mime,
            width=prepared.width,
            height=prepared.height,
            frame_count=prepared.frame_count,
            duration_ms=prepared.duration_ms,
            analysis=analysis,
        ):
            return
        await _refresh_catalog(repo)
        if not _retained(analysis):
            await _delete_collected_original(repo, resolved, sha)
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 -- 外部请求、数据库或后台任务异常降级
        logger.warning("图片分析失败 sha=%s error=%s", sha[:12], type(exc).__name__)
        try:
            await media_repository.fail_asset(
                repo.pool,
                sha256=sha,
                claim_id=claim_id,
                error=type(exc).__name__,
            )
        except asyncio.CancelledError:
            raise
        except Exception as fail_exc:  # noqa: BLE001 -- 外部请求、数据库或后台任务异常降级
            logger.warning(
                "记录图片分析失败状态出错 sha=%s error=%s",
                sha[:12],
                type(fail_exc).__name__,
            )


def _plain_note(
    index: int, status: str, visual: str = "", sha: str | None = None
) -> dict[str, Any]:
    return {
        "attachment_index": index,
        "asset_sha256": sha,
        "sticker_id": None,
        "kind": "image",
        "mime": None,
        "analysis_status": status,
        "analysis_version": 0,
        "visual_summary": _clip(visual),
        "initial_meaning": "",
        "possible_uses": [],
        "ocr": "",
        "uncertainty": "",
        "duration_ms": None,
    }


def _analysis_note(  # noqa: PLR0913
    index: int,
    sha: str | None,
    analysis: Mapping[str, Any],
    *,
    mime: str | None = None,
    frame_count: int | None = None,
    duration_ms: int | None = None,
    sticker_id: int | None = None,
    version: int = 1,
) -> dict[str, Any]:
    return {
        "attachment_index": index,
        "asset_sha256": sha,
        "sticker_id": sticker_id,
        "kind": "animation" if (frame_count or 0) > 1 else "image",
        "mime": mime,
        "analysis_status": "completed",
        "analysis_version": version,
        "visual_summary": _clip(analysis.get("visual_summary")),
        "initial_meaning": _clip(analysis.get("initial_meaning"), 200),
        "possible_uses": _clip_list(analysis.get("possible_uses")),
        "ocr": _clip(analysis.get("ocr")),
        "uncertainty": _clip(analysis.get("uncertainty")),
        "duration_ms": duration_ms,
    }


def _bound_note(note: Mapping[str, Any], *, index: int | None = None) -> dict[str, Any]:
    raw_status = note.get("analysis_status")
    status = (
        raw_status.strip().lower()
        if isinstance(raw_status, str) and raw_status.strip()
        else "pending"
    )
    if status == "processing":
        status = "pending"
    raw_index = note.get("attachment_index")
    note_index = (
        index if index is not None else (raw_index if isinstance(raw_index, int) else 0)
    )
    kind = note.get("kind")
    return {
        "attachment_index": note_index,
        "asset_sha256": note.get("asset_sha256"),
        "sticker_id": note.get("sticker_id"),
        "kind": kind if kind in {"image", "animation"} else "image",
        "mime": note.get("mime"),
        "analysis_status": status,
        "analysis_version": note.get("analysis_version")
        or (1 if status == "completed" else 0),
        "visual_summary": _clip(note.get("visual_summary")),
        "initial_meaning": _clip(note.get("initial_meaning"), 200),
        "possible_uses": _clip_list(note.get("possible_uses")),
        "ocr": _clip(note.get("ocr")),
        "uncertainty": _clip(note.get("uncertainty")),
        "duration_ms": note.get("duration_ms"),
    }


async def _sticker_id_for_sha(repo: PgRepository, sha: str) -> int | None:
    try:
        value = await repo.pool.fetchval(
            "SELECT id FROM stickers WHERE sha256 = $1 ORDER BY id LIMIT 1", sha
        )
        return value if isinstance(value, int) else None
    except asyncio.CancelledError:
        raise
    except Exception:  # noqa: BLE001 -- 外部请求、数据库或后台任务异常降级
        return None


async def _quote_source_notes(
    repo: PgRepository, incoming: Incoming
) -> list[dict[str, Any]]:
    reply_to = incoming.reply_to
    if reply_to is None or not reply_to.strip():
        return []
    try:
        if incoming.group_key is not None:
            row = await repo.pool.fetchrow(
                "SELECT id FROM messages WHERE group_id = $1 AND external_id = $2 "
                "ORDER BY id DESC LIMIT 1",
                incoming.group_key,
                reply_to,
            )
        else:
            row = await repo.pool.fetchrow(
                "SELECT m.id FROM messages m JOIN threads t ON t.id = m.thread_id "
                "WHERE m.external_id = $1 AND t.user_id = $2 "
                "ORDER BY m.id DESC LIMIT 1",
                reply_to,
                incoming.user_key,
            )
        if row is None:
            return []
        quoted_id = int(row["id"])
        notes_map = await media_repository.message_media_notes(repo.pool, [quoted_id])
        notes = list(notes_map.get(quoted_id) or [])
        notes.sort(key=lambda note: int(note.get("attachment_index") or 0))
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 -- 外部请求、数据库或后台任务异常降级
        logger.warning("读取引用图片说明失败 error=%s", type(exc).__name__)
        return []
    else:
        return notes


async def _ephemeral_note(
    repo: PgRepository | None,
    ref: MediaRef,
    index: int,
    cfg: VideoConfig,
    context: str,
) -> dict[str, Any]:
    _, download_sem = _ensure_semaphores(cfg)
    async with download_sem:
        raw = await _load_raw(ref, cfg)
    sha = hashlib.sha256(raw).hexdigest()
    if repo is not None:
        asset: dict[str, Any] | None = None
        try:
            asset = await media_repository.get_asset(repo.pool, sha)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 -- 外部请求、数据库或后台任务异常降级
            logger.warning("读取已分析图片失败 error=%s", type(exc).__name__)
        if _completed(asset):
            sticker_id = await _sticker_id_for_sha(repo, sha)
            return _analysis_note(
                index,
                sha,
                (asset or {}).get("analysis") or {},
                mime=(asset or {}).get("mime"),
                frame_count=(asset or {}).get("frame_count"),
                duration_ms=(asset or {}).get("duration_ms"),
                sticker_id=sticker_id,
                version=(asset or {}).get("analysis_version") or 1,
            )
    vision_sem, _ = _ensure_semaphores(cfg)
    async with vision_sem:
        prepared, analysis = await _prepare_analysis(raw, cfg, context)
    return _analysis_note(
        index,
        sha,
        analysis,
        mime=prepared.mime,
        frame_count=prepared.frame_count,
        duration_ms=prepared.duration_ms,
    )


async def _safe_ephemeral(
    repo: PgRepository | None,
    ref: MediaRef,
    index: int,
    cfg: VideoConfig,
    context: str,
) -> dict[str, Any]:
    try:
        return await _ephemeral_note(repo, ref, index, cfg, context)
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 -- 外部请求、数据库或后台任务异常降级
        logger.warning("单张图片分析失败 index=%s error=%s", index, type(exc).__name__)
        return _plain_note(index, "failed")


async def _ephemeral_notes(  # noqa: C901, PLR0913 -- 管理当轮任务截止与取消
    repo: PgRepository | None,
    entries: list[tuple[int, MediaRef]],
    *,
    cfg: VideoConfig,
    context: str,
    quote_for_index: dict[int, dict[str, Any]],
    timeout: float,
) -> dict[int, dict[str, Any]]:
    loop = asyncio.get_running_loop()
    deadline = loop.time() + max(0.0, timeout)

    async def one(index: int, ref: MediaRef) -> dict[str, Any]:
        if index in quote_for_index:
            return quote_for_index[index]
        return await _safe_ephemeral(repo, ref, index, cfg, context)

    tasks = {index: asyncio.create_task(one(index, ref)) for index, ref in entries}
    task_set = set(tasks.values())
    try:
        remaining = max(0.0, deadline - loop.time())
        _, pending = await asyncio.wait(task_set, timeout=remaining)
        if pending:
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
    except asyncio.CancelledError:
        for task in task_set:
            if not task.done():
                task.cancel()
        if task_set:
            await asyncio.gather(*task_set, return_exceptions=True)
        raise
    results: dict[int, dict[str, Any]] = {}
    for index, task in tasks.items():
        if task.cancelled():
            results[index] = _plain_note(index, "failed", "图片分析超时")
            continue
        try:
            results[index] = task.result()
        except Exception as exc:  # noqa: BLE001 -- 外部请求、数据库或后台任务异常降级
            logger.warning(
                "单张图片分析失败 index=%s error=%s", index, type(exc).__name__
            )
            results[index] = _plain_note(index, "failed")
    return results


async def _collect_group_notes(  # noqa: C901, PLR0912 -- 汇合多附件状态与截止时限
    repo: PgRepository,
    incoming: Incoming,
    message_id: int,
    direct_entries: list[tuple[int, MediaRef]],
    timeout: float,
) -> dict[int, dict[str, Any]]:
    try:
        scheduled = schedule_media(
            repo, incoming, message_id, priority=not incoming.auto_reply
        )
    except Exception as exc:  # noqa: BLE001 -- 采集失败时仍可读取已有说明
        logger.warning(
            "安排群图片采集失败 message_id=%s error=%s", message_id, type(exc).__name__
        )
        scheduled = []
    indices = [index for index, _ in direct_entries]
    tasks = dict(zip(indices, scheduled, strict=False))
    notes = {index: _plain_note(index, "pending") for index in indices}
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while True:
        remaining = max(0.0, deadline - loop.time())
        try:
            stored = await asyncio.wait_for(
                media_repository.message_media_notes(repo.pool, [message_id]),
                timeout=max(0.01, remaining),
            )
        except TimeoutError:
            break
        except Exception as exc:  # noqa: BLE001 -- 数据库故障不阻断回复
            logger.warning(
                "读取群图片说明失败 message_id=%s error=%s",
                message_id,
                type(exc).__name__,
            )
            break
        for note in stored.get(message_id, []):
            if note["attachment_index"] in notes:
                notes[note["attachment_index"]] = _bound_note(note)
        for index in indices:
            if notes[index]["analysis_status"] in {"completed", "failed"}:
                continue
            task = tasks.get(index)
            if task is None:
                notes[index] = _plain_note(index, "unavailable", "图片暂不可分析")
            elif task.done():
                ok, sha = _task_value(task)
                if not ok or not sha:
                    notes[index] = _plain_note(index, "failed")
        if all(note["analysis_status"] != "pending" for note in notes.values()):
            break
        remaining = deadline - loop.time()
        if remaining <= 0:
            break
        # 任务由后台 worker 持有，轮询状态不会取消共享下载或识图。
        await asyncio.sleep(min(_NOTE_POLL_SECONDS, remaining))
    return notes


async def media_for_reply(
    repo: PgRepository | None, incoming: Incoming, message_id: int | None
) -> list[dict[str, Any]]:
    entries = [
        (index, ref) for index, ref in enumerate(incoming.images) if ref.kind == "image"
    ]
    if not entries:
        return []
    cfg = get_video_config()
    timeout = max(0.0, float(cfg.image_wait_timeout))
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    can_collect = (
        repo is not None and message_id is not None and _collection_available()
    )
    direct = [
        (index, ref)
        for index, ref in entries
        if incoming.is_group and not ref.quoted and can_collect
    ]
    direct_indices = {index for index, _ in direct}
    ephemeral = [(index, ref) for index, ref in entries if index not in direct_indices]
    notes: dict[int, dict[str, Any]] = {}
    if direct and repo is not None and message_id is not None:
        notes.update(
            await _collect_group_notes(repo, incoming, message_id, direct, timeout)
        )
    if ephemeral and not vision_configured():
        notes.update(
            {
                index: _plain_note(index, "unavailable", "视觉模型未配置，无法分析图片")
                for index, _ in ephemeral
            }
        )
    elif ephemeral:
        quote_for_index: dict[int, dict[str, Any]] = {}
        quoted_entries = [(i, ref) for i, ref in ephemeral if ref.quoted]
        if quoted_entries and repo is not None:
            source_notes = []
            with suppress(TimeoutError):
                source_notes = await asyncio.wait_for(
                    _quote_source_notes(repo, incoming),
                    timeout=max(0.0, deadline - loop.time()),
                )
            if len(source_notes) == len(quoted_entries):
                for (index, _), source in zip(
                    quoted_entries, source_notes, strict=True
                ):
                    if source.get("analysis_status") == "completed":
                        quote_for_index[index] = _bound_note(source, index=index)
        notes.update(
            await _ephemeral_notes(
                repo,
                ephemeral,
                cfg=cfg,
                context=_clip(incoming.text, 400),
                quote_for_index=quote_for_index,
                timeout=max(0.0, deadline - loop.time()),
            )
        )
    ordered = [
        _bound_note(notes[index])
        if index in notes
        else _plain_note(index, "unavailable", "图片说明暂不可用")
        for index, _ in entries
    ]
    ordered.sort(key=lambda note: note["attachment_index"])
    return ordered[:_MAX_NOTES]
