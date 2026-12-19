"""画像候选校验、证据累计与联合摘要的回归验证。"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from qq_bot.ai.types import ChatResponse
from qq_bot.memory.compress import SummaryBatch, compress_if_needed
from qq_bot.memory.memory_config import CompressionConfig, MemoryConfig, ShortTermConfig
from qq_bot.memory.profiles import observed_is_active, parse_joint_summary


def _update(**changes):
    return {
        "user_id": "u1",
        "attribute_id": None,
        "category": "interaction",
        "key": "habit.follow_up",
        "value": "喜欢追问依据",
        "origin": "observed",
        "operation": "support",
        "evidence_message_ids": ["m2", "m2"],
    } | changes


def test_profile_candidates_require_current_own_human_evidence() -> None:
    messages = [
        {"id": 1, "sender_id": "u1", "role": "user", "speaker_kind": "human"},
        {"id": 2, "sender_id": "u1", "role": "user", "speaker_kind": "human"},
        {"id": 3, "sender_id": "u2", "role": "user", "speaker_kind": "human"},
        {"id": 4, "sender_id": "u1", "role": "user", "speaker_kind": "bot"},
    ]
    updates = [
        _update(),
        _update(evidence_message_ids=["m1"]),
        _update(evidence_message_ids=["m3"]),
        _update(evidence_message_ids=["m4"]),
        _update(evidence_message_ids=["m999"]),
        _update(origin="observed", operation="withdraw"),
        _update(value="另一种不同的说法"),
        _update(key="wrong_key"),
    ]
    result = parse_joint_summary(
        json.dumps({"group_summary": "测试", "profile_updates": updates}),
        group_id="g1",
        messages=messages,
        profile_after=1,
        existing=[],
    )
    assert result.group_summary == "测试"
    assert len(result.profile_updates) == 1
    assert result.profile_updates[0].evidence_ids == (2,)
    assert result.rejected_count == 7


@pytest.mark.parametrize(
    "raw", ["坏 JSON", "{}", '{"group_summary":"", "profile_updates":[]}']
)
def test_invalid_joint_summary_is_rejected(raw) -> None:
    with pytest.raises(ValueError):
        parse_joint_summary(
            raw, group_id="g1", messages=[], profile_after=0, existing=[]
        )


def test_observation_requires_distinct_evidence_batches_and_dates() -> None:
    now = datetime(2026, 12, 19, 8, tzinfo=UTC)
    rows = [
        {
            "message_id": n,
            "batch_id": "b1",
            "observed_at": now,
            "polarity": "support",
            "source_kind": "observed",
        }
        for n in range(3)
    ]
    assert not observed_is_active(rows)
    assert not observed_is_active([rows[0], rows[0], rows[0]])
    rows[-1] = rows[-1] | {"batch_id": "b2", "observed_at": now + timedelta(days=1)}
    assert observed_is_active(rows)


def test_repeated_copy_in_one_batch_is_one_evidence() -> None:
    messages = [
        {
            "id": n,
            "sender_id": "u1",
            "role": "user",
            "speaker_kind": "human",
            "content": "为什么",
        }
        for n in (1, 2, 3)
    ]
    result = parse_joint_summary(
        json.dumps(
            {
                "group_summary": "测试",
                "profile_updates": [_update(evidence_message_ids=["m1", "m2", "m3"])],
            }
        ),
        group_id="g1",
        messages=messages,
        profile_after=0,
        existing=[],
    )
    assert result.profile_updates[0].evidence_ids == (1,)


async def test_summary_model_uses_one_structured_joint_request(monkeypatch) -> None:
    from qq_bot.services import memory_compress

    batch = SummaryBatch(
        group_id="g1",
        batch_id="g1:1-2",
        previous=None,
        previous_covers_to=0,
        covers_from=1,
        covers_to=2,
        profile_after=0,
        rebuilt=False,
        messages=[
            {
                "id": 1,
                "sender_id": "b1",
                "role": "user",
                "speaker_kind": "bot",
                "content": "你好",
            },
            {
                "id": 2,
                "sender_id": "u1",
                "role": "user",
                "speaker_kind": "human",
                "content": "为什么？",
            },
        ],
        existing=[],
    )
    response = json.dumps({"group_summary": "群友追问", "profile_updates": [_update()]})
    client = SimpleNamespace(
        chat=AsyncMock(return_value=ChatResponse(content=response))
    )
    monkeypatch.setattr(
        memory_compress, "get_client_for_model", AsyncMock(return_value=client)
    )
    result = await memory_compress.summarize_joint_with_model(batch)
    client.chat.assert_awaited_once()
    messages = client.chat.await_args.kwargs["messages"]
    assert [msg.role for msg in messages] == ["system", "user"]
    payload = json.loads(messages[-1].content)
    assert [row["profile_evidence_eligible"] for row in payload["messages"]] == [
        False,
        True,
    ]
    assert result is not None and result.profile_updates[0].evidence_ids == (2,)


async def test_joint_summary_promotes_across_batches_without_rebuild_double_count(
    repo,
) -> None:
    gid, uid = "profile-group", "profile-user"
    thread = await repo.ensure_thread("group_member", gid, uid)
    first_day = datetime(2026, 12, 19, 8, tzinfo=UTC)
    config = MemoryConfig(
        short_term=ShortTermConfig(conversation_window=2),
        compression=CompressionConfig(trigger_turns=3, full_rebuild_every=1),
    )

    async def seed(count, when):
        for n in range(count):
            await repo.append(
                thread_id=thread,
                group_id=gid,
                sender_id=uid,
                sender_name="测试成员",
                role="user",
                content=f"为什么 {n}",
                observed_at=when + timedelta(minutes=n),
            )

    async def summarize(batch):
        refs = [
            f"m{row['id']}" for row in batch.messages if row["id"] > batch.profile_after
        ]
        existing_id = batch.existing[0]["id"] if batch.existing else None
        data = {
            "group_summary": "一段聊天",
            "profile_updates": [
                _update(
                    user_id=uid, attribute_id=existing_id, evidence_message_ids=refs
                )
            ],
        }
        return parse_joint_summary(
            json.dumps(data),
            group_id=gid,
            messages=batch.messages,
            profile_after=batch.profile_after,
            existing=batch.existing,
        )

    await seed(5, first_day)
    first = await compress_if_needed(
        repo, group_id=gid, config=config, summarize_joint=summarize
    )
    assert first is not None and first.profile_updates == 1
    rows = await repo.list_profile_attributes(
        user_id=uid, group_id=gid, include_inactive=True
    )
    assert rows[0]["status"] == "candidate" and rows[0]["support_count"] == 3
    await seed(3, first_day + timedelta(days=1))
    second = await compress_if_needed(
        repo, group_id=gid, config=config, summarize_joint=summarize
    )
    assert second is not None and second.rebuilt
    rows = await repo.list_profile_attributes(user_id=uid, group_id=gid)
    assert rows[0]["status"] == "active" and rows[0]["support_count"] == 6
    assert rows[0]["independent_batch_count"] == 2
    assert await repo.profile_progress(gid) == second.covers_to
    assert (
        await compress_if_needed(
            repo, group_id=gid, config=config, summarize_joint=summarize
        )
        is None
    )


async def test_explicit_profile_correction_and_withdraw_preserve_evidence(repo) -> None:
    uid, gid = "profile-explicit", "profile-group"
    thread = await repo.ensure_thread("group_member", gid, uid)
    when = datetime(2026, 12, 19, 8, tzinfo=UTC)

    async def statement(text, n):
        return await repo.append(
            thread_id=thread,
            group_id=gid,
            sender_id=uid,
            sender_name="测试",
            role="user",
            content=text,
            observed_at=when + timedelta(minutes=n),
        )

    async def save(text, mid):
        return await repo.save_explicit_profile(
            user_id=uid,
            group_id=gid,
            key="reply.detail",
            category="communication",
            value=text,
            source_message_id=mid,
        )

    first = await statement("以后说简短一点", 1)
    assert await save("简短", first) == "created"
    assert await save("简短", first) == "unchanged"
    # 联合摘要再分析回复工具已经保存过的同一条明确声明，不建立重复群内属性。
    result = parse_joint_summary(
        json.dumps(
            {
                "group_summary": "成员偏好简短回复",
                "profile_updates": [
                    _update(
                        user_id=uid,
                        category="communication",
                        key="reply.detail",
                        value="简短",
                        origin="explicit",
                        evidence_message_ids=[f"m{first}"],
                    )
                ],
            }
        ),
        group_id=gid,
        messages=[
            {"id": first, "sender_id": uid, "role": "user", "speaker_kind": "human"}
        ],
        profile_after=0,
        existing=[],
    )
    assert (
        await repo.commit_joint_summary(
            group_id=gid,
            expected_summary_to=0,
            profile_after=0,
            covers_from=first,
            covers_to=first,
            result=result,
            batch_id="duplicate",
        )
        == 0
    )
    assert len(await repo.list_profile_attributes(user_id=uid, group_id=gid)) == 1
    second = await statement("以后说详细一点", 2)
    assert await save("详细", second) == "updated"
    active = await repo.list_profile_attributes(user_id=uid, group_id=gid)
    assert len(active) == 1 and active[0]["value"] == "详细"
    third = await statement("这条偏好不用记了", 3)
    assert await save("", third) == "deleted"
    assert await repo.list_profile_attributes(user_id=uid, group_id=gid) == []
    assert await save("详细", second) == "unchanged"
    assert await repo.list_profile_attributes(user_id=uid, group_id=gid) == []


async def test_joint_summary_rolls_back_if_profile_write_fails(
    repo, monkeypatch
) -> None:
    from qq_bot.memory import profile_repository

    gid, uid = "rollback-group", "rollback-user"
    tid = await repo.ensure_thread("group_member", gid, uid)
    mid = await repo.append(
        thread_id=tid, group_id=gid, sender_id=uid, role="user", content="为什么"
    )
    result = parse_joint_summary(
        json.dumps(
            {
                "group_summary": "测试",
                "profile_updates": [
                    _update(user_id=uid, evidence_message_ids=[f"m{mid}"])
                ],
            }
        ),
        group_id=gid,
        messages=[
            {"id": mid, "role": "user", "speaker_kind": "human", "sender_id": uid}
        ],
        profile_after=0,
        existing=[],
    )

    async def broken(*_args, **_kwargs):
        msg = "test rollback"
        raise RuntimeError(msg)

    monkeypatch.setattr(profile_repository, "apply_update", broken)
    with pytest.raises(RuntimeError, match="test rollback"):
        await repo.commit_joint_summary(
            group_id=gid,
            expected_summary_to=0,
            profile_after=0,
            covers_from=mid,
            covers_to=mid,
            result=result,
            batch_id="b1",
        )
    assert await repo.latest_covers_to(gid) == 0
    assert await repo.profile_progress(gid) == 0
    assert await repo.list_profile_attributes(user_id=uid, group_id=gid) == []


async def test_visible_history_excludes_internal_rows_and_messages_after_trigger(
    repo,
) -> None:
    gid, uid = "visible-group", "visible-user"
    tid = await repo.ensure_thread("group_member", gid, uid)
    now = datetime(2026, 12, 19, 8, tzinfo=UTC)
    await repo.append(
        thread_id=tid,
        group_id=gid,
        sender_id=uid,
        role="user",
        content="较早",
        observed_at=now,
        external_id="m-before",
        mentions=["self"],
        images=[{"type": "image"}],
    )
    await repo.append(
        thread_id=tid,
        group_id=gid,
        sender_id=None,
        role="assistant",
        content=None,
        observed_at=now,
        llm_calls=1,
    )
    await repo.append(
        thread_id=tid,
        group_id=gid,
        sender_id=None,
        role="assistant",
        content="[视频分析记录] 内部记录",
        observed_at=now,
    )
    await repo.append(
        thread_id=tid,
        group_id=gid,
        sender_id="external-bot",
        role="user",
        content="机器人发言",
        speaker_kind="bot",
        observed_at=now,
    )
    await repo.append(
        thread_id=tid,
        group_id=gid,
        sender_id=uid,
        role="user",
        content="较晚",
        observed_at=now + timedelta(seconds=2),
    )
    history = await repo.recent_group_visible_messages(
        gid, before=now + timedelta(seconds=1)
    )
    assert [m.content for m in history] == ["较早", "机器人发言"]
    assert [m.speaker_kind for m in history] == ["human", "bot"]
    assert history[0].mentions == ["self"]
    assert history[0].media_types == ["image"]
    assert await repo.count_user_messages_since(gid, 0) == 2
