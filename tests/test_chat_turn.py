"""run_turn：私聊/群聊主链路（假客户端 + 真实测试库）。"""

from __future__ import annotations

import dataclasses
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from qq_bot.ai.types import ChatResponse
from qq_bot.chat import turn as turn_mod
from qq_bot.memory.assembler import ContextParts
from qq_bot.platform.ports import Incoming, PlatformCaps
from qq_bot.platform.qqbot.incoming import QQ_CAPS


class FakeReply:
    max_parts = 1000

    def __init__(self) -> None:
        self.sent: list[tuple[str, str]] = []
        self.finished = False

    async def text(self, content: str) -> None:
        self.sent.append(("text", content))

    async def passive(self, content: str) -> None:
        self.sent.append(("passive", content))

    async def mention(self, user_key: str, content: str) -> None:
        self.sent.append(("mention", f"{user_key}|{content}"))

    async def image(self, _data: bytes, name: str = "") -> None:
        self.sent.append(("image", name))

    async def finish(self) -> None:
        self.finished = True


class FakeClient:
    def __init__(self, content: str) -> None:
        self.content = content
        self.calls = 0

    async def chat(self, **kwargs):  # noqa: ARG002
        self.calls += 1
        return ChatResponse(
            content=self.content,
            tool_calls=None,
            reasoning_content=None,
            prompt_tokens=10,
            cached_tokens=0,
            completion_tokens=3,
        )


def _config() -> SimpleNamespace:
    return SimpleNamespace(
        memory_injection_enabled=False,
        glossary_enabled=False,
        max_context_tokens=4000,
        reply_typing_delay=False,
        bot_self_id="999",
    )


@pytest.fixture
def patched(monkeypatch, repo):
    client = FakeClient("你好呀")
    monkeypatch.setattr(turn_mod, "get_memory", lambda: _async_value(repo))
    monkeypatch.setattr(
        turn_mod, "get_client_for_model", lambda _m: _async_value(client)
    )
    monkeypatch.setattr(turn_mod, "default_model_name", lambda: "test-model")
    monkeypatch.setattr(
        turn_mod,
        "get_model_params",
        lambda _m: SimpleNamespace(temperature=0.7, max_tokens=100),
    )
    monkeypatch.setattr(turn_mod, "get_session_model", lambda _s, _d: "test-model")
    monkeypatch.setattr(turn_mod, "catalog_text", lambda: "")
    monkeypatch.setattr(
        turn_mod, "build_private_injection", lambda _uid: _async_value("")
    )
    monkeypatch.setattr(turn_mod, "schedule_compress", lambda _gid: None)
    return client


def _async_value(value):
    async def _inner(*_args, **_kwargs):
        return value

    return _inner()


def _incoming(reply: FakeReply, *, group: str | None = None) -> Incoming:
    return Incoming(
        user_key="openid-12345",
        group_key=group,
        display_name="测试用户",
        text="你好",
        images=[],
        message_id="1",
        reply=reply,
        caps=QQ_CAPS,
    )


@pytest.mark.parametrize("after_tool", [False, True])
async def test_failed_turn_keeps_usage_and_user_without_error_dialogue(
    monkeypatch,
    after_tool,
) -> None:
    repo = SimpleNamespace(
        ensure_thread=AsyncMock(return_value=1),
        preferred_name=AsyncMock(return_value=None),
        append=AsyncMock(),
        refresh_member_name=AsyncMock(),
        list_names=AsyncMock(return_value=[]),
        list_members=AsyncMock(return_value=[]),
    )
    responses = []
    if after_tool:
        responses.append(
            ChatResponse(
                tool_calls=[
                    {
                        "id": "call-test",
                        "type": "function",
                        "function": {"name": "search", "arguments": '{"query":"测试"}'},
                    }
                ],
                prompt_tokens=10,
                completion_tokens=3,
            )
        )
    responses.append(ChatResponse(error="messages[1].name unsupported"))
    client = SimpleNamespace(chat=AsyncMock(side_effect=responses))
    monkeypatch.setattr(turn_mod, "get_memory", AsyncMock(return_value=repo))
    monkeypatch.setattr(
        turn_mod, "get_client_for_model", AsyncMock(return_value=client)
    )
    monkeypatch.setattr(turn_mod, "get_session_model", lambda *_args: "test-model")
    monkeypatch.setattr(
        turn_mod, "build_context", AsyncMock(return_value=ContextParts())
    )
    monkeypatch.setattr(turn_mod, "catalog_text", lambda: "")
    monkeypatch.setattr(turn_mod, "schedule_compress", lambda *_args: None)
    monkeypatch.setitem(
        turn_mod.TOOLS["search"], "func", AsyncMock(return_value="测试结果")
    )

    reply = FakeReply()
    body = await turn_mod.run_turn(
        _incoming(reply, group="group-test"), config=_config()
    )
    assert not body
    assert reply.finished
    assert reply.sent == [("mention", f"openid-12345|{turn_mod.FALLBACK_TEXT}")]
    rows = [call.kwargs for call in repo.append.await_args_list]
    assert [row["role"] for row in rows] == ["user", "assistant"]
    assert "你好" in rows[0]["content"]
    assert rows[1]["content"] is None
    assert rows[1]["prompt_tokens"] == (10 if after_tool else 0)
    assert rows[1]["completion_tokens"] == (3 if after_tool else 0)
    assert rows[1]["llm_calls"] == (2 if after_tool else 1)


async def test_private_turn_persists_and_replies(patched) -> None:  # noqa: ARG001
    reply = FakeReply()
    await turn_mod.run_turn(_incoming(reply), config=_config())
    assert reply.finished is True
    assert ("text", "你好呀") in reply.sent
    rows = await patched_repo_rows()
    assert [r["role"] for r in rows] == ["user", "assistant"]
    assert rows[1]["content"] == "你好呀"


async def test_group_turn_mentions_sender(patched) -> None:  # noqa: ARG001
    reply = FakeReply()
    await turn_mod.run_turn(_incoming(reply, group="795245301"), config=_config())
    assert reply.finished is True
    assert reply.sent[0][0] == "mention"
    assert reply.sent[0][1].startswith("openid-12345|")


class RetryClient:
    def __init__(self) -> None:
        self.responses = [
            ChatResponse(
                content=None,
                tool_calls=[
                    {
                        "id": "call-1",
                        "type": "function",
                        "function": {
                            "name": "search",
                            "arguments": '{"query": "赛马娘 2026年11月 大赛"}',
                        },
                    }
                ],
                reasoning_content=None,
                prompt_tokens=10,
                cached_tokens=0,
                completion_tokens=3,
            ),
            ChatResponse(
                content="没查到 2026 年 11 月的可靠资料",
                tool_calls=None,
                reasoning_content=None,
                prompt_tokens=10,
                cached_tokens=0,
                completion_tokens=3,
            ),
            ChatResponse(
                content="补查后的答案",
                tool_calls=None,
                reasoning_content=None,
                prompt_tokens=10,
                cached_tokens=0,
                completion_tokens=3,
            ),
        ]

    async def chat(self, **_kwargs):
        return self.responses.pop(0)


async def test_turn_retries_once_after_insufficient_search(
    patched,  # noqa: ARG001
    monkeypatch,
) -> None:
    client = RetryClient()
    retry_calls: list[str] = []
    retry_snapshots: list[tuple[tuple[str, str], ...]] = []

    async def fake_search(**_kwargs):
        return "[S1] 旧证据"

    async def fake_retry(query: str) -> str:
        retry_calls.append(query)
        retry_snapshots.append(tuple(reply.sent))
        return "[S1] 新证据：2026年11月是 LoH"

    monkeypatch.setattr(
        turn_mod, "get_client_for_model", lambda _m: _async_value(client)
    )
    monkeypatch.setattr(turn_mod, "get_tools_schema", lambda *_names: [])
    monkeypatch.setattr(turn_mod, "TOOLS", {"search": {"func": fake_search}})
    monkeypatch.setattr(turn_mod, "retry_search", fake_retry)

    reply = FakeReply()
    result = await turn_mod.run_turn(_incoming(reply), config=_config())

    assert result == "补查后的答案"
    assert retry_calls == ["赛马娘 2026年11月 大赛"]
    assert retry_snapshots == [(("passive", "这个我得好好查查"),)]
    assert reply.sent[0] == ("passive", "这个我得好好查查")
    assert ("text", "补查后的答案") in reply.sent
    assert reply.sent.index(("passive", "这个我得好好查查")) < reply.sent.index(
        ("text", "补查后的答案")
    )


async def patched_repo_rows():
    # 借助 turn_mod.get_memory 的返回值拿仓储（fixture 已把它指向 repo）
    repo = await turn_mod.get_memory()
    return await repo.pool.fetch("SELECT role, content FROM messages ORDER BY id")


def test_compression_skipped_without_full_group_access() -> None:
    incoming = dataclasses.replace(
        _incoming(FakeReply()),
        caps=PlatformCaps(
            can_see_all_group_messages=False,
            can_send_image=True,
            max_reply_parts=4,
        ),
    )
    assert turn_mod._compression_scheduler(incoming) is None


def test_compression_enabled_with_full_group_access() -> None:
    incoming = dataclasses.replace(
        _incoming(FakeReply()),
        caps=PlatformCaps(
            can_see_all_group_messages=True,
            can_send_image=True,
            max_reply_parts=4,
        ),
    )
    assert turn_mod._compression_scheduler(incoming) is not None


class QuoteReply(FakeReply):
    def __init__(self) -> None:
        super().__init__()
        self.quoted: list[tuple[str, str]] = []

    async def quote(self, message_id: str, content: str) -> None:
        self.quoted.append((message_id, content))


def _observe_pair(group: str) -> None:
    from qq_bot.chat import conversation

    conversation.manager.reset()
    conversation.manager.observe(
        group_key=group,
        user_key="openid-a",
        name="小明",
        text="今晚吃什么",
        message_id="m1",
        at=100.0,
    )
    conversation.manager.observe(
        group_key=group,
        user_key="openid-b",
        name="AMelax",
        text="随便",
        message_id="m2",
        at=101.0,
    )


async def test_auto_quote_when_newer_message_arrived(patched) -> None:  # noqa: ARG001
    group = "795245302"
    _observe_pair(group)
    reply = QuoteReply()
    incoming = dataclasses.replace(
        _incoming(reply, group=group), message_id="m1", auto_reply=True
    )
    config = _config()
    config.quote_reply_enabled = True
    config.quote_race_enabled = True
    config.query_markdown_enabled = False
    try:
        await turn_mod.run_turn(incoming, config=config)
    finally:
        from qq_bot.chat import conversation

        conversation.manager.reset()
    assert reply.quoted == [("m1", "你好呀")]
    assert ("text", "你好呀") not in reply.sent


async def test_no_auto_quote_when_trigger_is_latest(patched) -> None:  # noqa: ARG001
    group = "795245303"
    _observe_pair(group)
    reply = QuoteReply()
    incoming = dataclasses.replace(
        _incoming(reply, group=group), message_id="m2", auto_reply=True
    )
    config = _config()
    config.quote_reply_enabled = True
    config.quote_race_enabled = True
    config.query_markdown_enabled = False
    try:
        await turn_mod.run_turn(incoming, config=config)
    finally:
        from qq_bot.chat import conversation

        conversation.manager.reset()
    assert reply.quoted == []
    assert any(kind in ("text", "mention") for kind, _ in reply.sent)


async def test_turn_rewrites_alias_to_preferred(patched, repo) -> None:
    from qq_bot.memory.naming import set_my_name

    group = "795245305"
    await repo.upsert_members(
        group, [{"user_id": "U7", "card": "张三", "nickname": "zs"}]
    )
    await set_my_name(repo, user_id="U7", group_id=group, name="狗哥")
    patched.content = "叫张三来"
    reply = FakeReply()
    await turn_mod.run_turn(_incoming(reply, group=group), config=_config())
    assert ("mention", "openid-12345|叫狗哥来") in reply.sent


def _media_turn_repo(append_return: int = 42) -> SimpleNamespace:
    return SimpleNamespace(
        ensure_thread=AsyncMock(return_value=1),
        preferred_name=AsyncMock(return_value=None),
        refresh_member_name=AsyncMock(),
        append=AsyncMock(return_value=append_return),
        message_id_for_external=AsyncMock(return_value=77),
        list_profile_attributes=AsyncMock(return_value=[]),
        list_memories=AsyncMock(return_value=[]),
        list_glossary=AsyncMock(return_value=[]),
        list_members=AsyncMock(return_value=[]),
        list_names=AsyncMock(return_value=[]),
        list_stickers=AsyncMock(return_value=[]),
    )


def _patch_media_turn(monkeypatch, repo, notes):
    client = SimpleNamespace(
        chat=AsyncMock(
            return_value=ChatResponse(
                content="好呀",
                prompt_tokens=10,
                cached_tokens=0,
                completion_tokens=3,
            )
        )
    )
    monkeypatch.setattr(turn_mod, "get_memory", AsyncMock(return_value=repo))
    monkeypatch.setattr(
        turn_mod, "get_client_for_model", AsyncMock(return_value=client)
    )
    monkeypatch.setattr(turn_mod, "get_session_model", lambda *_a: "test-model")
    monkeypatch.setattr(turn_mod, "default_model_name", lambda: "test-model")
    monkeypatch.setattr(
        turn_mod,
        "get_model_params",
        lambda _m: SimpleNamespace(temperature=0.7, max_tokens=100),
    )
    monkeypatch.setattr(
        turn_mod, "build_context", AsyncMock(return_value=ContextParts())
    )
    monkeypatch.setattr(turn_mod, "catalog_for_context", AsyncMock(return_value=""))
    monkeypatch.setattr(turn_mod, "catalog_text", lambda: "")
    monkeypatch.setattr(turn_mod, "schedule_compress", lambda _g: None)
    monkeypatch.setattr(turn_mod, "rewrite_names", AsyncMock(return_value=("好呀", [])))
    monkeypatch.setattr(turn_mod, "build_private_injection", AsyncMock(return_value=""))
    monkeypatch.setattr(
        turn_mod,
        "get_video_config",
        lambda: SimpleNamespace(enabled=False, background_enabled=False),
    )
    monkeypatch.setattr(
        turn_mod, "media_for_reply", AsyncMock(return_value=list(notes))
    )
    return client


async def test_turn_group_media_notes_structure_and_single_persist(
    monkeypatch,
) -> None:
    import json

    from qq_bot.platform.ports import MediaRef

    repo = _media_turn_repo()
    notes = [{"visual_summary": "一只红猫", "uncertainty": "轮廓略糊"}]
    client = _patch_media_turn(monkeypatch, repo, notes)
    incoming = dataclasses.replace(
        _incoming(FakeReply(), group="g-media"),
        images=[MediaRef(kind="image", url="https://example.com/a.png")],
    )
    config = _config()
    config.quote_reply_enabled = False
    config.quote_race_enabled = False
    config.name_rewrite_enabled = False

    assert await turn_mod.run_turn(incoming, config=config) == "好呀"

    assert turn_mod.media_for_reply.await_args.args[1] is incoming
    assert turn_mod.media_for_reply.await_args.args[2] == 42
    messages = client.chat.await_args.kwargs["messages"]
    assert [m.role for m in messages] == ["system", "user"]
    assert messages[1].images is None
    payload = json.loads(messages[1].content)
    assert payload["trigger"]["media_notes"] == notes
    user_rows = [
        call.kwargs
        for call in repo.append.await_args_list
        if call.kwargs.get("role") == "user"
    ]
    assert len(user_rows) == 1
    assert user_rows[0]["external_id"] == incoming.message_id


async def test_turn_private_media_notes_in_user_text_with_boundaries(
    monkeypatch,
) -> None:
    from qq_bot.platform.ports import MediaRef

    repo = _media_turn_repo()
    notes = [{"visual_summary": "蓝色小鲸鱼", "uncertainty": "文字看不清"}]
    client = _patch_media_turn(monkeypatch, repo, notes)
    incoming = dataclasses.replace(
        _incoming(FakeReply()),
        images=[MediaRef(kind="image", data=b"fake")],
    )
    config = _config()
    config.quote_reply_enabled = False
    config.quote_race_enabled = False
    config.name_rewrite_enabled = False

    assert await turn_mod.run_turn(incoming, config=config) == "好呀"

    content = client.chat.await_args.kwargs["messages"][1].content
    assert "蓝色小鲸鱼" in content and "文字看不清" in content
    assert "<media_analysis>" in content and "</media_analysis>" in content
    user_rows = [
        call.kwargs
        for call in repo.append.await_args_list
        if call.kwargs.get("role") == "user"
    ]
    assert len(user_rows) == 1
    assert "蓝色小鲸鱼" not in user_rows[0]["content"]


async def test_turn_pending_sticker_filename_and_recorded_name(monkeypatch) -> None:
    from qq_bot.tools.context import current_pending_sticker

    repo = _media_turn_repo()
    _patch_media_turn(monkeypatch, repo, [])
    original_persist_user = turn_mod.persist_user

    async def persist_user_then_sticker(*args, **kwargs):
        saved = await original_persist_user(*args, **kwargs)
        current_pending_sticker.set(("跳舞", b"GIF89a", "dance.gif"))
        return saved

    monkeypatch.setattr(turn_mod, "persist_user", persist_user_then_sticker)
    reply = FakeReply()
    incoming = _incoming(reply)
    config = _config()
    config.quote_reply_enabled = False
    config.quote_race_enabled = False
    config.name_rewrite_enabled = False

    await turn_mod.run_turn(incoming, config=config)

    assert ("image", "dance.gif") in reply.sent
    assistant_rows = [
        call.kwargs
        for call in repo.append.await_args_list
        if call.kwargs.get("role") == "assistant"
    ]
    assert assistant_rows[-1]["images"] == [{"type": "sticker", "name": "跳舞"}]


async def test_turn_keeps_search_stickers_when_catalog_has_no_match(
    monkeypatch,
) -> None:
    repo = _media_turn_repo()
    repo.list_stickers = AsyncMock(
        return_value=[{"name": "新表情", "tags": [], "description": ""}]
    )
    _patch_media_turn(monkeypatch, repo, [])
    captured: list[tuple[str, ...]] = []

    def fake_schema(*names):
        captured.append(names)
        return []

    monkeypatch.setattr(turn_mod, "get_tools_schema", fake_schema)
    config = _config()
    config.quote_reply_enabled = False
    config.quote_race_enabled = False
    config.name_rewrite_enabled = False
    await turn_mod.run_turn(_incoming(FakeReply()), config=config)

    assert captured
    assert "search_stickers" in captured[0]
    assert "send_sticker" in captured[0]
