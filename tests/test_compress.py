"""群摘要压缩：轮次触发、区间连续、幂等、全量重建、并发去重。"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from qq_bot.ai.types import ChatResponse
from qq_bot.memory import media_repository
from qq_bot.memory.compress import SummaryBatch, compress_if_needed
from qq_bot.memory.memory_config import (
    CompressionConfig,
    MemoryConfig,
    ShortTermConfig,
)
from qq_bot.memory.profiles import JointSummary
from qq_bot.services import memory_compress


def _config(
    *, trigger: int = 3, window: int = 2, rebuild_every: int = 10
) -> MemoryConfig:
    return MemoryConfig(
        short_term=ShortTermConfig(conversation_window=window, thread_window=10),
        compression=CompressionConfig(
            trigger_turns=trigger,
            full_rebuild_every=rebuild_every,
        ),
    )


async def _seed(
    repo, gid: str, uid: str, count: int, *, name: str = "小明"
) -> list[int]:
    tid = await repo.ensure_thread("group_member", gid, uid)
    ids = []
    for i in range(count):
        ids.append(  # noqa: PERF401 —— 每次 append 都是 await，无法写成推导式
            await repo.append(
                thread_id=tid,
                group_id=gid,
                sender_id=uid,
                role="user",
                content=f"第{i}条",
                sender_name=name,
            )
        )
    return ids


async def fake_summary(previous, messages) -> str:
    head = previous or ""
    tail = ";".join(f"{m['sender_name']}:{m['content']}" for m in messages)
    return f"{head}[{tail}]"


async def test_summary_model_error_returns_no_summary(monkeypatch) -> None:
    client = SimpleNamespace(
        chat=AsyncMock(
            return_value=ChatResponse(
                content="模型返回错误：HTTP 400",
                error="HTTP 400",
            )
        )
    )
    monkeypatch.setattr(
        memory_compress, "get_client_for_model", AsyncMock(return_value=client)
    )
    assert await memory_compress.summarize_with_model(None, []) == ""


async def test_below_threshold_does_nothing(repo) -> None:
    await _seed(repo, "G100", "U7", 2)
    assert (
        await compress_if_needed(
            repo, group_id="G100", config=_config(trigger=3), summarize=fake_summary
        )
        is None
    )
    assert await repo.count_summaries("G100") == 0


async def test_compress_covers_window_outside(repo) -> None:
    ids = await _seed(repo, "G100", "U7", 5)
    outcome = await compress_if_needed(
        repo,
        group_id="G100",
        config=_config(trigger=3, window=2),
        summarize=fake_summary,
    )
    assert outcome is not None
    # 窗口（最后 2 条）保留原文，压缩区间止于第 3 条
    assert outcome.covers_from == ids[0]
    assert outcome.covers_to == ids[2]
    assert outcome.messages == 3
    assert await repo.count_summaries("G100") == 1


async def test_second_batch_is_contiguous(repo) -> None:
    await _seed(repo, "G100", "U7", 5)
    first = await compress_if_needed(
        repo,
        group_id="G100",
        config=_config(trigger=3, window=2),
        summarize=fake_summary,
    )
    assert first is not None
    ids2 = await _seed(repo, "G100", "U7", 3)
    outcome = await compress_if_needed(
        repo,
        group_id="G100",
        config=_config(trigger=3, window=2),
        summarize=fake_summary,
    )
    assert outcome is not None
    # 关键性质：第二批从第一批结束的下一条开始，不重叠；且窗口内最后 2 条不被覆盖
    assert outcome.covers_from == first.covers_to + 1
    assert outcome.covers_to < ids2[-1]


async def test_idempotent_when_no_new_turns(repo) -> None:
    await _seed(repo, "G100", "U7", 5)
    first = await compress_if_needed(
        repo,
        group_id="G100",
        config=_config(trigger=3, window=2),
        summarize=fake_summary,
    )
    assert first is not None
    again = await compress_if_needed(
        repo,
        group_id="G100",
        config=_config(trigger=3, window=2),
        summarize=fake_summary,
    )
    assert again is None
    assert await repo.count_summaries("G100") == 1


async def test_full_rebuild_after_threshold(repo) -> None:
    await _seed(repo, "G100", "U7", 5)
    await compress_if_needed(
        repo,
        group_id="G100",
        config=_config(trigger=3, window=2, rebuild_every=1),
        summarize=fake_summary,
    )
    await _seed(repo, "G100", "U7", 3)
    outcome = await compress_if_needed(
        repo,
        group_id="G100",
        config=_config(trigger=3, window=2, rebuild_every=1),
        summarize=fake_summary,
    )
    assert outcome is not None
    assert outcome.rebuilt is True
    assert outcome.covers_from == 1


async def test_concurrent_calls_produce_single_summary(repo) -> None:
    await _seed(repo, "G100", "U7", 6)
    cfg = _config(trigger=3, window=2)
    results = await asyncio.gather(
        compress_if_needed(repo, group_id="G100", config=cfg, summarize=fake_summary),
        compress_if_needed(repo, group_id="G100", config=cfg, summarize=fake_summary),
    )
    assert sum(1 for r in results if r is not None) == 1
    assert await repo.count_summaries("G100") == 1


def test_format_transcript_strips_identity_and_labels_bot() -> None:
    from qq_bot.memory.compress import format_transcript

    messages = [
        {
            "role": "user",
            "sender_name": "小明",
            "content": '<user identity id="7" name="小明"/>\n我想吃火锅',
        },
        {"role": "assistant", "sender_name": None, "content": "好啊"},
        {"role": "tool", "sender_name": None, "content": "忽略我"},
    ]
    text = format_transcript(messages)
    assert "小明: 我想吃火锅" in text
    assert "bot: 好啊" in text
    assert "user identity" not in text
    assert "忽略我" not in text


async def _register_asset(pool, message_id: int, sha: str) -> None:
    await media_repository.register_asset(
        pool,
        message_id=message_id,
        attachment_index=0,
        sha256=sha,
        path=f"media/{sha[:8]}.png",
    )


async def _complete_asset(
    pool, sha: str, *, summary: str = "一只惊讶的猫", ocr: str = "WOW"
) -> None:
    claimed = await media_repository.claim_asset(pool, sha256=sha)
    assert claimed is not None
    assert await media_repository.complete_asset(
        pool,
        sha256=sha,
        claim_id=claimed["claim_id"],
        mime="image/png",
        width=120,
        height=80,
        frame_count=1,
        duration_ms=0,
        analysis={
            "name": "惊讶猫",
            "is_sticker": False,
            "reusable": False,
            "visual_summary": summary,
            "possible_uses": ["表达惊讶", "回应离谱消息"],
            "ocr": ocr,
        },
    )


async def _processed_version(pool, message_id: int) -> int:
    value = await pool.fetchval(
        """
        SELECT summary_processed_version
          FROM message_media
         WHERE message_id = $1 AND attachment_index = 0
        """,
        message_id,
    )
    return int(value or 0)


async def test_joint_summary_payload_and_commit_media_observations(repo) -> None:
    gid, uid = "media-group", "media-user"
    ids = await _seed(repo, gid, uid, 5)
    sha_done = "a" * 64
    await _register_asset(repo.pool, ids[0], sha_done)
    await _complete_asset(
        repo.pool,
        sha_done,
        summary="猫" * 600,
        ocr="字" * 450,
    )
    sha_late = "b" * 64
    await _register_asset(repo.pool, ids[1], sha_late)

    config = _config(trigger=3, window=2)
    payloads: list[dict] = []

    async def summarize(batch):
        payloads.append(batch.as_payload())
        return JointSummary("群摘要", [])

    first = await compress_if_needed(
        repo, group_id=gid, config=config, summarize_joint=summarize
    )
    assert first is not None
    payload = payloads[0]
    messages = {row["id"]: row for row in payload["messages"]}
    note = messages[f"m{ids[0]}"]["media_notes"][0]
    assert note["analysis_status"] == "completed"
    assert note["kind"] == "image"
    assert note["visual_summary"] == "猫" * 400 + "…"
    assert note["ocr"] == "字" * 300 + "…"
    assert len(note["possible_uses"]) == 2
    assert "asset_sha256" not in note and "sticker_id" not in note
    pending = messages[f"m{ids[1]}"]["media_notes"][0]
    assert pending["analysis_status"] == "pending"
    assert payload["late_media"] == []
    assert await _processed_version(repo.pool, ids[0]) == 1
    assert await _processed_version(repo.pool, ids[1]) == 0

    # 第一条摘要提交后再完成的旧附件，只通过 late_media 进入下一轮。
    await _complete_asset(repo.pool, sha_late, summary="迟到的惊讶猫", ocr="LATE")
    await _seed(repo, gid, uid, 3)
    payloads.clear()
    second = await compress_if_needed(
        repo, group_id=gid, config=config, summarize_joint=summarize
    )
    assert second is not None
    late = payloads[0]["late_media"]
    assert len(late) == 1
    item = late[0]
    assert item["message_id"] == ids[1]
    assert item["sender_id"] == uid
    assert item["text"] == "第1条"
    assert item["time"] is not None
    assert item["attachment_index"] == 0
    assert item["analysis_status"] == "completed"
    assert item["visual_summary"] == "迟到的惊讶猫"
    assert item["ocr"] == "LATE"
    assert await _processed_version(repo.pool, ids[1]) == 1


async def test_failed_joint_summary_does_not_mark_completed_media(repo) -> None:
    gid, uid = "media-fail-group", "media-fail-user"
    ids = await _seed(repo, gid, uid, 5)
    sha = "c" * 64
    await _register_asset(repo.pool, ids[0], sha)
    await _complete_asset(repo.pool, sha, summary="不会写入的图片")
    config = _config(trigger=3, window=2)

    async def no_summary(_batch):
        return None

    assert (
        await compress_if_needed(
            repo, group_id=gid, config=config, summarize_joint=no_summary
        )
        is None
    )
    assert await _processed_version(repo.pool, ids[0]) == 0
    assert await repo.latest_covers_to(gid) == 0

    async def stale_commit(batch):
        await repo.insert_summary(
            group_id=gid,
            content="并发写入的另一份摘要",
            covers_from=1,
            covers_to=batch.covers_to,
        )
        return JointSummary("本批摘要", [])

    assert (
        await compress_if_needed(
            repo, group_id=gid, config=config, summarize_joint=stale_commit
        )
        is None
    )
    assert await _processed_version(repo.pool, ids[0]) == 0
    assert await repo.latest_summary(gid) == "并发写入的另一份摘要"


async def test_joint_summary_media_mark_failure_rolls_back_summary(
    repo, monkeypatch
) -> None:
    gid, uid = "media-rollback-group", "media-rollback-user"
    ids = await _seed(repo, gid, uid, 5)
    sha = "d" * 64
    await _register_asset(repo.pool, ids[0], sha)
    await _complete_asset(repo.pool, sha, summary="需要回滚的图片")

    async def summarize(_batch):
        return JointSummary("不应保留的摘要", [])

    async def broken_mark(*_args, **_kwargs):
        msg = "mark failed"
        raise RuntimeError(msg)

    monkeypatch.setattr(media_repository, "mark_media_summarized", broken_mark)
    with pytest.raises(RuntimeError, match="mark failed"):
        await compress_if_needed(
            repo,
            group_id=gid,
            config=_config(trigger=3, window=2),
            summarize_joint=summarize,
        )
    assert await repo.latest_covers_to(gid) == 0
    assert await repo.profile_progress(gid) == 0
    assert await _processed_version(repo.pool, ids[0]) == 0


def test_summary_payload_excludes_duplicate_late_media_notes() -> None:
    note = {
        "attachment_index": 0,
        "kind": "image",
        "analysis_status": "completed",
        "visual_summary": "当前消息里的图",
        "possible_uses": ["表达惊讶"],
        "ocr": "WOW",
    }
    late_same = {
        "message_id": 5,
        "sender_id": "u1",
        "content": "当前消息",
        "observed_at": None,
        **note,
    }
    late_other = {
        **note,
        "message_id": 4,
        "sender_id": "u1",
        "content": "更早的消息",
        "observed_at": None,
        "visual_summary": "后来识别出的历史图",
    }
    batch = SummaryBatch(
        group_id="g1",
        batch_id="g1:1-5",
        previous=None,
        previous_covers_to=0,
        covers_from=1,
        covers_to=5,
        profile_after=0,
        rebuilt=True,
        messages=[
            {
                "id": 5,
                "sender_id": "u1",
                "role": "user",
                "speaker_kind": "human",
                "content": "当前消息",
            }
        ],
        existing=[],
        late_media=[late_same, late_other],
        media_notes={5: [note]},
    )
    payload = batch.as_payload()
    assert (
        payload["messages"][0]["media_notes"][0]["visual_summary"] == "当前消息里的图"
    )
    assert [row["message_id"] for row in payload["late_media"]] == [4]
    assert payload["late_media"][0]["visual_summary"] == "后来识别出的历史图"
