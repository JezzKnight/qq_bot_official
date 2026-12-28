"""真实隔离仓储与假视觉模型的采集链路验证。"""

from __future__ import annotations

import asyncio
import hashlib
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from PIL import Image

from qq_bot.memory import media_repository
from qq_bot.platform.ports import Incoming, MediaRef, PlatformCaps
from qq_bot.services import media_collection
from qq_bot.video.config import VideoConfig


def _gif() -> bytes:
    first = Image.new("RGB", (32, 32), "red")
    second = Image.new("RGB", (32, 32), "blue")
    buffer = BytesIO()
    first.save(
        buffer,
        format="GIF",
        save_all=True,
        append_images=[second],
        duration=[100, 200],
        loop=0,
    )
    return buffer.getvalue()


def _png(color: str = "red") -> bytes:
    buffer = BytesIO()
    Image.new("RGB", (8, 8), color).save(buffer, format="PNG")
    return buffer.getvalue()


def _analysis(*, reusable: bool = True) -> dict:
    return {
        "is_sticker": reusable,
        "reusable": reusable,
        "name": "蓝红变化",
        "visual_summary": "红色变蓝色",
        "ocr": "",
        "tags": ["变化"],
        "possible_uses": ["变化"],
        "uncertainty": "",
        "initial_meaning": "变化",
    }


async def _message(
    repo, group: str, uid: str, external_id: str, *, content: str = ""
) -> int:
    thread = await repo.ensure_thread("group_member", group, uid)
    return await repo.append(
        thread_id=thread,
        group_id=group,
        sender_id=uid,
        role="user",
        content=content,
        external_id=external_id,
        images=[{"type": "image"}],
    )


def _incoming_refs(  # noqa: PLR0913 -- 构造不同媒体消息场景
    group: str | None,
    uid: str,
    images: list[MediaRef],
    *,
    text: str = "",
    mentions: tuple[str, ...] | None = None,
    reply_to: str | None = None,
) -> Incoming:
    return Incoming(
        user_key=uid,
        group_key=group,
        display_name="测试",
        text=text,
        images=images,
        message_id="m",
        reply=SimpleNamespace(),
        caps=PlatformCaps(
            can_see_all_group_messages=True, can_send_image=True, max_reply_parts=4
        ),
        mentions=mentions,
        reply_to=reply_to,
    )


def _incoming(group: str, uid: str, data: bytes) -> Incoming:
    return _incoming_refs(group, uid, [MediaRef(kind="image", data=data)])


def _patch_collection(
    monkeypatch, tmp_path, vision, *, cfg: VideoConfig | None = None
) -> None:
    monkeypatch.delenv("STICKER_COLLECTION_ENABLED", raising=False)
    monkeypatch.setattr(media_collection, "vision_configured", lambda: True)
    monkeypatch.setattr(media_collection, "sticker_vision_configured", lambda: True)
    monkeypatch.setattr(media_collection, "sticker_vision_config_error", lambda: None)
    monkeypatch.setattr(
        media_collection, "get_video_config", lambda: cfg or VideoConfig()
    )
    monkeypatch.setattr(media_collection, "stickers_dir", lambda: tmp_path)
    monkeypatch.setattr(media_collection, "analyze_media", vision)


async def _wait_completed(repo, sha: str, *, timeout: float = 5.0) -> dict:
    async with asyncio.timeout(timeout):
        while True:
            row = await media_repository.get_asset(repo.pool, sha)
            if row and row["status"] == "completed":
                return row
            await asyncio.sleep(0.05)


async def _wait_missing(path) -> None:
    async with asyncio.timeout(5.0):
        while path.exists():  # noqa: ASYNC110 -- 等待实际文件清理
            await asyncio.sleep(0.05)


@pytest.mark.parametrize("reusable", [True, False])
async def test_collect_duplicate_across_groups_once(
    repo, tmp_path, monkeypatch, reusable
):
    data = _gif()
    digest = hashlib.sha256(data).hexdigest()
    analysis = _analysis(reusable=reusable)
    vision = AsyncMock(return_value=analysis)
    _patch_collection(monkeypatch, tmp_path, vision)
    group_a, group_b = "group-a", "group-b"
    first = await _message(repo, group_a, "u1", "a")
    second = await _message(repo, group_b, "u2", "b")
    media_collection.start_media_workers(repo)
    try:
        jobs = media_collection.schedule_media(
            repo, _incoming(group_a, "u1", data), first
        )
        jobs += media_collection.schedule_media(
            repo, _incoming(group_b, "u2", data), second
        )
        assert jobs
        await asyncio.wait_for(asyncio.gather(*jobs), timeout=5)
        async with asyncio.timeout(10):
            while True:
                row = await media_repository.get_asset(repo.pool, digest)
                if row and row["status"] == "completed":
                    break
                await asyncio.sleep(0.05)
        notes = await media_repository.message_media_notes(repo.pool, [first, second])
        first_sha = notes[first][0]["asset_sha256"]
        second_sha = notes[second][0]["asset_sha256"]
        assert first_sha == second_sha == digest
        assert notes[first][0]["visual_summary"] == "红色变蓝色"
        assert notes[second][0]["kind"] == "animation"
        vision.assert_awaited_once()
        stickers = await repo.list_stickers()
        original = tmp_path / "collected" / f"{digest}.gif"
        if reusable:
            assert len(stickers) == 1 and stickers[0]["sha256"] == digest
            assert (tmp_path / stickers[0]["path"]).read_bytes() == data
            assert stickers[0]["path"].endswith(".gif")
            assert original.read_bytes() == data
        else:
            assert stickers == []
            await _wait_missing(original)
            assert not original.exists()
    finally:
        await media_collection.shutdown_media_workers()


async def test_completed_ordinary_second_group_does_not_restore_original(
    repo, tmp_path, monkeypatch
):
    data = _png()
    digest = hashlib.sha256(data).hexdigest()
    vision = AsyncMock(return_value=_analysis(reusable=False))
    _patch_collection(monkeypatch, tmp_path, vision)
    first = await _message(repo, "group-a", "u1", "a")
    second = await _message(repo, "group-b", "u2", "b")
    original = tmp_path / "collected" / f"{digest}.png"
    media_collection.start_media_workers(repo)
    try:
        jobs = media_collection.schedule_media(
            repo, _incoming("group-a", "u1", data), first
        )
        await asyncio.wait_for(asyncio.gather(*jobs), timeout=5)
        await _wait_completed(repo, digest)
        await _wait_missing(original)
        assert not original.exists()

        again = media_collection.schedule_media(
            repo, _incoming("group-b", "u2", data), second
        )
        await asyncio.wait_for(asyncio.gather(*again), timeout=5)
        notes = await media_repository.message_media_notes(repo.pool, [second])
        assert notes[second][0]["asset_sha256"] == digest
        assert not original.exists()
        vision.assert_awaited_once()
    finally:
        await media_collection.shutdown_media_workers()


async def test_reusable_png_preserves_original_bytes_and_extension(
    repo, tmp_path, monkeypatch
):
    data = _png("green")
    digest = hashlib.sha256(data).hexdigest()
    vision = AsyncMock(return_value=_analysis(reusable=True))
    _patch_collection(monkeypatch, tmp_path, vision)
    message_id = await _message(repo, "group-png", "u1", "png")
    try:
        jobs = media_collection.schedule_media(
            repo, _incoming("group-png", "u1", data), message_id
        )
        await asyncio.wait_for(asyncio.gather(*jobs), timeout=5)
        await _wait_completed(repo, digest)
        notes = await media_repository.message_media_notes(repo.pool, [message_id])
        assert notes[message_id][0]["mime"] == "image/png"
        stickers = await repo.list_stickers()
        assert len(stickers) == 1
        assert stickers[0]["path"] == f"collected/{digest}.png"
        assert (tmp_path / stickers[0]["path"]).read_bytes() == data
    finally:
        await media_collection.shutdown_media_workers()


async def test_analysis_context_uses_first_caption_and_five_earlier_messages(
    repo, tmp_path, monkeypatch
):
    data = _png("yellow")
    digest = hashlib.sha256(data).hexdigest()
    vision = AsyncMock(return_value=_analysis(reusable=False))
    _patch_collection(monkeypatch, tmp_path, vision)
    for index in range(6):
        await _message(
            repo,
            "group-ctx",
            "u0",
            f"earlier-{index}",
            content=f"earlier message {index}",
        )
    await _message(repo, "other-group", "ux", "other", content="other group secret")
    target = await _message(repo, "group-ctx", "u1", "target", content="target caption")
    media_collection.start_media_workers(repo)
    try:
        jobs = media_collection.schedule_media(
            repo, _incoming("group-ctx", "u1", data), target
        )
        await asyncio.wait_for(asyncio.gather(*jobs), timeout=5)
        await _wait_completed(repo, digest)
        context = vision.await_args.kwargs.get("context") or ""
        assert "target caption" in context
        for index in range(1, 6):
            assert f"earlier message {index}" in context
        assert "earlier message 0" not in context
        assert "other group secret" not in context
        assert len(context) <= 1600
    finally:
        await media_collection.shutdown_media_workers()


async def test_private_image_is_ephemeral_and_reuses_completed_global_digest(
    repo, tmp_path, monkeypatch
):
    data = _png("blue")
    digest = hashlib.sha256(data).hexdigest()
    analysis = _analysis(reusable=False)
    vision = AsyncMock(return_value=analysis)
    _patch_collection(monkeypatch, tmp_path, vision)
    private = _incoming_refs(
        None, "u-private", [MediaRef(kind="image", data=data)], text="看看这个"
    )
    try:
        assert media_collection.schedule_media(repo, private, 999) == []
        notes = await media_collection.media_for_reply(repo, private, None)
        assert len(notes) == 1
        note = notes[0]
        assert note["analysis_status"] == "completed"
        assert note["visual_summary"] == "红色变蓝色"
        assert note["kind"] == "image"
        assert note["attachment_index"] == 0
        assert not (tmp_path / "collected").exists()
        assert await repo.pool.fetchval("SELECT count(*) FROM media_assets") == 0
        assert await repo.pool.fetchval("SELECT count(*) FROM message_media") == 0
        assert await repo.pool.fetchval("SELECT count(*) FROM stickers") == 0
        assert vision.await_count == 1

        group_message = await _message(repo, "group-r", "u2", "r", content="群图")
        await media_repository.register_asset(
            repo.pool,
            message_id=group_message,
            attachment_index=0,
            sha256=digest,
            path=f"collected/{digest}.png",
        )
        claim = await media_repository.claim_asset(repo.pool, sha256=digest)
        assert claim is not None
        assert await media_repository.complete_asset(
            repo.pool,
            sha256=digest,
            claim_id=claim["claim_id"],
            mime="image/png",
            width=8,
            height=8,
            frame_count=1,
            duration_ms=0,
            analysis=analysis,
        )
        reused = await media_collection.media_for_reply(repo, private, None)
        assert reused[0]["analysis_status"] == "completed"
        assert reused[0]["visual_summary"] == "红色变蓝色"
        assert vision.await_count == 1
        assert not (tmp_path / "collected" / f"{digest}.png").exists()
        assert await repo.pool.fetchval("SELECT count(*) FROM media_assets") == 1
        assert await repo.pool.fetchval("SELECT count(*) FROM message_media") == 1
        assert await repo.pool.fetchval("SELECT count(*) FROM stickers") == 0
    finally:
        await media_collection.shutdown_media_workers()


async def test_quoted_only_group_image_is_ephemeral_and_reuses_quote_note(
    repo, tmp_path, monkeypatch
):
    data = _png("purple")
    digest = hashlib.sha256(data).hexdigest()
    analysis = _analysis(reusable=False)
    vision = AsyncMock(return_value=analysis)
    _patch_collection(monkeypatch, tmp_path, vision)
    download = AsyncMock(side_effect=AssertionError("不应下载引用图片"))
    monkeypatch.setattr(media_collection, "download_original", download)
    quoted_message = await _message(repo, "group-q", "u1", "quoted-ext", content="原图")
    await media_repository.register_asset(
        repo.pool,
        message_id=quoted_message,
        attachment_index=0,
        sha256=digest,
        path=f"collected/{digest}.png",
    )
    claim = await media_repository.claim_asset(repo.pool, sha256=digest)
    assert claim is not None
    assert await media_repository.complete_asset(
        repo.pool,
        sha256=digest,
        claim_id=claim["claim_id"],
        mime="image/png",
        width=8,
        height=8,
        frame_count=1,
        duration_ms=0,
        analysis=analysis,
    )
    incoming = _incoming_refs(
        "group-q",
        "u2",
        [MediaRef(kind="image", url="https://example.invalid/q.png", quoted=True)],
        text="回复图片",
        reply_to="quoted-ext",
    )
    try:
        assert media_collection.schedule_media(repo, incoming, 123) == []
        notes = await media_collection.media_for_reply(repo, incoming, 123)
        assert len(notes) == 1
        assert notes[0]["analysis_status"] == "completed"
        assert notes[0]["visual_summary"] == "红色变蓝色"
        assert notes[0]["asset_sha256"] == digest
        assert notes[0]["attachment_index"] == 0
        vision.assert_not_awaited()
        download.assert_not_awaited()
        assert await repo.pool.fetchval("SELECT count(*) FROM message_media") == 1
    finally:
        await media_collection.shutdown_media_workers()


async def test_no_vision_config_skips_collection_and_returns_unavailable(
    repo, tmp_path, monkeypatch
):
    data = _png("orange")
    vision = AsyncMock()
    monkeypatch.setattr(media_collection, "vision_configured", lambda: False)
    monkeypatch.setattr(media_collection, "sticker_vision_configured", lambda: False)
    monkeypatch.setattr(media_collection, "get_video_config", VideoConfig)
    monkeypatch.setattr(media_collection, "stickers_dir", lambda: tmp_path)
    monkeypatch.setattr(media_collection, "analyze_media", vision)
    message_id = await _message(repo, "group-nv", "u1", "nv")
    incoming = _incoming("group-nv", "u1", data)
    try:
        assert media_collection.schedule_media(repo, incoming, message_id) == []
        notes = await media_collection.media_for_reply(repo, incoming, message_id)
        assert len(notes) == 1
        assert notes[0]["analysis_status"] == "unavailable"
        assert "未配置" in notes[0]["visual_summary"]
        private = _incoming_refs(
            None, "u2", [MediaRef(kind="image", data=data)], text="私聊"
        )
        private_notes = await media_collection.media_for_reply(repo, private, None)
        assert len(private_notes) == 1
        assert private_notes[0]["analysis_status"] == "unavailable"
        assert "未配置" in private_notes[0]["visual_summary"]
        vision.assert_not_awaited()
        assert await repo.pool.fetchval("SELECT count(*) FROM media_assets") == 0
        assert await repo.pool.fetchval("SELECT count(*) FROM message_media") == 0
        assert not (tmp_path / "collected").exists()
    finally:
        await media_collection.shutdown_media_workers()


async def test_failed_analysis_records_safe_error_and_keeps_original(
    repo, tmp_path, monkeypatch
):
    data = _png("brown")
    digest = hashlib.sha256(data).hexdigest()
    vision = AsyncMock(side_effect=ValueError("secret payload raw-bytes"))
    _patch_collection(monkeypatch, tmp_path, vision)
    message_id = await _message(repo, "group-fail", "u1", "fail")
    original = tmp_path / "collected" / f"{digest}.png"
    media_collection.start_media_workers(repo)
    try:
        jobs = media_collection.schedule_media(
            repo, _incoming("group-fail", "u1", data), message_id
        )
        await asyncio.wait_for(asyncio.gather(*jobs), timeout=5)
        async with asyncio.timeout(5):
            while True:
                row = await media_repository.get_asset(repo.pool, digest)
                if row and row["status"] == "failed":
                    break
                await asyncio.sleep(0.05)
        assert row["attempts"] == 1
        assert row["error"] == "ValueError"
        assert "secret" not in row["error"]
        assert original.read_bytes() == data
        assert await repo.list_stickers() == []
    finally:
        await media_collection.shutdown_media_workers()


async def test_media_for_reply_times_out_pending_without_cancelling_shared_analysis(
    repo, tmp_path, monkeypatch
):
    data = _png("cyan")
    digest = hashlib.sha256(data).hexdigest()
    started = asyncio.Event()
    release = asyncio.Event()

    async def slow_vision(prepared, *, context="", sticker=False):  # noqa: ARG001 -- 模拟视觉接口
        started.set()
        await release.wait()
        return _analysis(reusable=False)

    cfg = VideoConfig(image_wait_timeout=0.15)
    _patch_collection(monkeypatch, tmp_path, slow_vision, cfg=cfg)
    message_id = await _message(repo, "group-slow", "u1", "slow")
    incoming = _incoming("group-slow", "u1", data)
    media_collection.start_media_workers(repo)
    try:
        notes = await media_collection.media_for_reply(repo, incoming, message_id)
        assert len(notes) == 1
        assert notes[0]["analysis_status"] in {"pending", "processing"}
        await asyncio.wait_for(started.wait(), timeout=2.0)
        assert not release.is_set()
        row = await media_repository.get_asset(repo.pool, digest)
        assert row is not None
        assert row["status"] in {"pending", "processing"}
        release.set()
        await _wait_completed(repo, digest)
    finally:
        release.set()
        await media_collection.shutdown_media_workers()


async def test_ingest_cancellation_propagates_without_registering(
    repo, tmp_path, monkeypatch
):
    data = _png("white")
    started = asyncio.Event()
    release = asyncio.Event()

    async def slow_download(url, *, max_bytes=0):  # noqa: ARG001 -- 模拟下载接口
        started.set()
        await release.wait()
        return data

    vision = AsyncMock(return_value=_analysis(reusable=False))
    _patch_collection(monkeypatch, tmp_path, vision)
    monkeypatch.setattr(media_collection, "download_original", slow_download)
    message_id = await _message(repo, "group-cancel", "u1", "cancel")
    incoming = _incoming_refs(
        "group-cancel",
        "u1",
        [MediaRef(kind="image", url="https://example.invalid/c.png")],
    )
    media_collection.start_media_workers(repo)
    try:
        jobs = media_collection.schedule_media(repo, incoming, message_id)
        assert len(jobs) == 1
        await asyncio.wait_for(started.wait(), timeout=2.0)
        jobs[0].cancel()
        with pytest.raises(asyncio.CancelledError):
            await jobs[0]
        assert await repo.pool.fetchval("SELECT count(*) FROM media_assets") == 0
        assert await repo.pool.fetchval("SELECT count(*) FROM message_media") == 0
        assert not (tmp_path / "collected").exists()
    finally:
        release.set()
        await media_collection.shutdown_media_workers()


def _set_vision_env(monkeypatch, prefix: str, *, model: str = "m") -> None:
    monkeypatch.setenv(f"{prefix}_BASE_URL", "https://models.example/v1")
    monkeypatch.setenv(f"{prefix}_API_KEY", "unit-test")
    monkeypatch.setenv(f"{prefix}_MODEL", model)


def _patch_env_collection(monkeypatch, tmp_path, vision, *, configured: tuple) -> None:
    """按真实环境变量决定配置是否可用，只替换文件目录与识图请求。"""
    monkeypatch.delenv("STICKER_COLLECTION_ENABLED", raising=False)
    for prefix in ("VISION", "STICKER_VISION"):
        for key in ("BASE_URL", "API_KEY", "MODEL"):
            monkeypatch.setenv(f"{prefix}_{key}", "")
    for prefix in configured:
        _set_vision_env(monkeypatch, prefix)
    monkeypatch.setattr(media_collection, "get_video_config", VideoConfig)
    monkeypatch.setattr(media_collection, "stickers_dir", lambda: tmp_path)
    monkeypatch.setattr(media_collection, "analyze_media", vision)


async def _assert_answered_without_collecting(repo, tmp_path, vision) -> None:
    data = _png("teal")
    message_id = await _message(repo, "group-off", "u1", "off")
    incoming = _incoming("group-off", "u1", data)
    media_collection.start_media_workers(repo)
    try:
        assert media_collection.schedule_media(repo, incoming, message_id) == []
        vision.assert_not_awaited()
        notes = await media_collection.media_for_reply(repo, incoming, message_id)
        assert notes[0]["analysis_status"] == "completed"
        assert notes[0]["visual_summary"] == "红色变蓝色"
        vision.assert_awaited_once()
        assert vision.await_args.kwargs.get("sticker", False) is False
        assert not (tmp_path / "collected").exists()
        for table in ("media_assets", "message_media", "stickers"):
            assert await repo.pool.fetchval(f"SELECT count(*) FROM {table}") == 0
    finally:
        await media_collection.shutdown_media_workers()


@pytest.mark.parametrize("value", ["false", "0", "no", " OFF "])
async def test_disabled_collection_analyzes_on_reply_only(
    repo, tmp_path, monkeypatch, value
):
    vision = AsyncMock(return_value=_analysis(reusable=True))
    _patch_env_collection(monkeypatch, tmp_path, vision, configured=("VISION",))
    monkeypatch.setenv("STICKER_COLLECTION_ENABLED", value)
    claim = AsyncMock(side_effect=AssertionError("关闭后不应启动 worker"))
    monkeypatch.setattr(media_repository, "claim_asset", claim)
    await _assert_answered_without_collecting(repo, tmp_path, vision)
    claim.assert_not_awaited()


async def test_partial_sticker_config_does_not_collect_and_logs_missing(
    repo, tmp_path, monkeypatch, caplog
):
    vision = AsyncMock(return_value=_analysis(reusable=True))
    _patch_env_collection(monkeypatch, tmp_path, vision, configured=("VISION",))
    monkeypatch.setenv("STICKER_VISION_MODEL", "only-model")
    await _assert_answered_without_collecting(repo, tmp_path, vision)
    assert "STICKER_VISION_API_KEY" in caplog.text


async def test_sticker_config_alone_collects_but_cannot_read_private_images(
    repo, tmp_path, monkeypatch
):
    data = _png("navy")
    digest = hashlib.sha256(data).hexdigest()
    vision = AsyncMock(return_value=_analysis(reusable=True))
    _patch_env_collection(monkeypatch, tmp_path, vision, configured=("STICKER_VISION",))
    message_id = await _message(repo, "group-s", "u1", "s")
    try:
        notes = await media_collection.media_for_reply(
            repo, _incoming("group-s", "u1", data), message_id
        )
        await _wait_completed(repo, digest)
        assert notes[0]["asset_sha256"] == digest
        assert vision.await_args.kwargs["sticker"] is True
        assert len(await repo.list_stickers()) == 1
        private = _incoming_refs(
            None, "u2", [MediaRef(kind="image", data=_png("gray"))], text="私聊"
        )
        private_notes = await media_collection.media_for_reply(repo, private, None)
        assert private_notes[0]["analysis_status"] == "unavailable"
        assert "未配置" in private_notes[0]["visual_summary"]
        vision.assert_awaited_once()
    finally:
        await media_collection.shutdown_media_workers()


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("", True), ("true", True), ("1", True), ("on", True), ("off", False)],
)
def test_sticker_collection_switch_values(monkeypatch, raw, expected):
    monkeypatch.setenv("STICKER_COLLECTION_ENABLED", raw)
    assert media_collection.sticker_collection_enabled() is expected


def test_sticker_collection_switch_rejects_unknown_value(monkeypatch):
    monkeypatch.setenv("STICKER_COLLECTION_ENABLED", "flase")
    with pytest.raises(ValueError, match="STICKER_COLLECTION_ENABLED"):
        media_collection.sticker_collection_enabled()
