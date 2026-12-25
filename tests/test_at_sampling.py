"""Regression coverage for the offline group @ replay samples."""

from __future__ import annotations

import asyncio
import json

from nonebot.adapters.qq import GroupAtMessageCreateEvent, GroupMessageCreateEvent
from nonebot.adapters.qq.message import Message, MessageSegment
from nonebot.adapters.qq.models.common import MessageMarkdown, MessageReference
from nonebot.adapters.qq.models.qq import (
    GroupMemberAuthor,
    GroupMentionUser,
    PostGroupMessagesReturn,
)

from qq_bot.platform.qqbot.sampling import (
    AtReplaySampler,
    recording_replies,
    skip_sampling,
)


def group_event(message_id, *, group="g", text="hello", at=False, bot=False, **kwargs):
    cls = GroupAtMessageCreateEvent if at else GroupMessageCreateEvent
    return cls(
        id=message_id,
        content=text,
        timestamp="2026-12-17T14:00:00+00:00",
        group_id=group,
        group_openid=group,
        author=GroupMemberAuthor(
            id="sender", member_openid="sender", member_role="member", bot=bot
        ),
        **kwargs,
    )


def load_sample(sample):
    return json.loads(sample.path.read_text(encoding="utf-8"))


def test_only_at_snapshots_thirty_preceding_group_messages(tmp_path):
    sampler = AtReplaySampler(tmp_path, full_group_messages=True)
    for i in range(31):
        assert sampler.receive("bot", group_event(f"m{i}")) is None
    sampler.receive("bot", group_event("another-group", group="other"))
    sampler.receive("other-bot", group_event("another-account"))
    sampler.sent(
        "bot",
        {"group_openid": "g", "content": "previous bot text"},
        PostGroupMessagesReturn(id="bot-text"),
    )
    assert not list(tmp_path.glob("*.json"))

    sample = sampler.receive("bot", group_event("trigger", at=True, text="ask"))
    assert sample is not None
    sampler.receive("bot", group_event("after-trigger"))

    record = load_sample(sample)
    assert record["trigger"]["text"] == "ask"
    assert record["trigger"]["mentions_bot"] is True
    assert [m["message_id"] for m in record["history"]] == [
        *(f"m{i}" for i in range(2, 31)),
        "bot-text",
    ]
    assert record["history"][-1]["speaker_kind"] == "bot"
    assert record["replies"] == []


def test_full_group_mentions_distinguish_other_bots_and_automatic_quote(tmp_path):
    sampler = AtReplaySampler(tmp_path, full_group_messages=True)

    def mention(*, is_you):
        return GroupMentionUser(
            scope="single",
            bot=True,
            id="mentioned",
            is_you=is_you,
            member_openid="mentioned",
            username="mentioned bot",
        )

    assert sampler.receive("bot", group_event("name", text="hey bot")) is None
    assert (
        sampler.receive("bot", group_event("other", mentions=[mention(is_you=False)]))
        is None
    )
    assert (
        sampler.receive("bot", group_event("other-bot-sender", at=True, bot=True))
        is None
    )
    quoted = group_event(
        "quote-only", mentions=[mention(is_you=True)], message_type=103
    )
    quoted.original_message = Message("the adapter removed the automatic mention")
    assert sampler.receive("bot", quoted) is None
    assert not list(tmp_path.glob("*.json"))

    explicit = group_event("real-at", mentions=[mention(is_you=True)], message_type=103)
    segment = MessageSegment.mention_user("bot")
    segment.data["is_bot"] = True
    explicit.original_message = Message(segment)
    sample = sampler.receive("bot", explicit)
    assert sample is not None
    assert load_sample(sample)["trigger"]["mentions"] == ["mentioned"]


async def test_replies_stay_with_their_own_trigger_and_keep_the_wire_content(tmp_path):
    sampler = AtReplaySampler(tmp_path, full_group_messages=True)
    first = sampler.receive("bot", group_event("first", at=True))
    second = sampler.receive("bot", group_event("second", at=True))
    assert first is not None and second is not None

    async def send(sample, message_id, **data):
        with recording_replies(sample):
            await asyncio.sleep(0)
            sampler.sent(
                "bot",
                {"group_openid": "g", **data},
                PostGroupMessagesReturn(id=message_id),
            )

    await asyncio.gather(
        send(
            first,
            "quoted",
            content="wire content",
            message_reference=MessageReference(message_id="m0"),
        ),
        send(second, "md", markdown=MessageMarkdown(content="**markdown**")),
    )
    await send(first, "quoted", content="already recorded")
    await send(first, None, media={"file_info": "opaque-upload-metadata"}, msg_type=7)
    await send(None, "unsolicited", content="ordinary group reply")

    recorded_first = load_sample(first)["replies"]
    assert [m["text"] for m in recorded_first] == ["wire content", ""]
    assert recorded_first[0]["reference_message_id"] == "m0"
    assert recorded_first[1]["media_types"] == ["media"]
    assert "opaque-upload-metadata" not in first.path.read_text(encoding="utf-8")
    assert [m["text"] for m in load_sample(second)["replies"]] == ["**markdown**"]


def test_duplicate_event_after_restart_preserves_the_existing_sample(tmp_path):
    sampler = AtReplaySampler(tmp_path, full_group_messages=False)
    event = group_event("trigger", at=True)
    sample = sampler.receive("bot", event)
    assert sample is not None
    with recording_replies(sample):
        sampler.sent(
            "bot",
            {"group_openid": "g", "content": "original"},
            PostGroupMessagesReturn(id="reply"),
        )
    original = sample.path.read_bytes()

    restarted = AtReplaySampler(tmp_path, full_group_messages=True)
    assert restarted.receive("bot", event) is None
    assert sample.path.read_bytes() == original
    assert len(list(tmp_path.iterdir())) == 1


def test_unwritable_sample_folder_still_observes_the_message(tmp_path):
    unavailable = tmp_path / "file"
    unavailable.touch()
    sampler = AtReplaySampler(unavailable, full_group_messages=True)
    assert sampler.receive("bot", group_event("trigger", at=True)) is None
    assert unavailable.is_file()


def test_pc_messages_and_replies_are_not_sampled(tmp_path):
    sampler = AtReplaySampler(tmp_path, full_group_messages=True)
    for message_id, text, at in (
        ("pc1", "/pc bind K7M4-QX2P", True),
        ("pc2", " /PC shot", False),
    ):
        assert sampler.receive("bot", group_event(message_id, text=text, at=at)) is None
    with skip_sampling():
        sampler.sent(
            "bot",
            {"group_openid": "g", "content": "你的标识 abc123"},
            PostGroupMessagesReturn(id="reply", timestamp=None),
        )
    sample = sampler.receive("bot", group_event("trigger", at=True, text="ask"))
    assert sample is not None
    assert load_sample(sample)["history"] == []
    assert list(tmp_path.iterdir()) == [sample.path]
