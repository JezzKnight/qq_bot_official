"""群聊实发 JSON 与画像选择，测试不连接数据库或模型。"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

from qq_bot.ai.types import ChatMessage, ChatResponse
from qq_bot.chat import turn as turn_mod
from qq_bot.chat.group_context import build_group_payload, pack_group_payload
from qq_bot.memory.assembler import ContextParts
from qq_bot.platform.ports import Incoming, PlatformCaps
from qq_bot.tools.context import current_scope


def _row(category, key, value, *, status="active", origin="observed"):
    return {
        "category": category,
        "key": key,
        "value": value,
        "status": status,
        "origin": origin,
        "group_id": "g1",
    }


def _repo():
    profiles = {
        "u1": [
            _row("communication", "reply.detail", "先说结论", origin="explicit"),
            _row("interaction", "habit", "容易追问", status="candidate"),
            _row("interest", "interest.cs2", "关注 CS2"),
        ],
        "u2": [_row("fact", "fact.cs2", "玩 CS2", origin="explicit")],
        "u3": [_row("communication", "reply.style", "其他人的偏好")],
    }
    return SimpleNamespace(
        list_profile_attributes=AsyncMock(
            side_effect=lambda **kw: profiles.get(kw["user_id"], [])
        ),
        list_memories=AsyncMock(return_value=[]),
        list_names=AsyncMock(return_value=[]),
        list_glossary=AsyncMock(return_value=[]),
        list_members=AsyncMock(
            return_value=[
                {"user_id": "u1", "nickname": "甲", "speaker_kind": "human"},
                {"user_id": "u2", "nickname": "乙", "speaker_kind": "human"},
                {"user_id": "u3", "nickname": "丙", "speaker_kind": "human"},
                {"user_id": "bot-2", "nickname": "哈基米", "speaker_kind": "bot"},
            ]
        ),
    )


def _incoming():
    return Incoming(
        user_key="u1",
        group_key="g1",
        display_name="甲",
        text="@ 乙 CS2 怎么玩",
        images=[],
        message_id="trigger-id",
        reply=SimpleNamespace(),
        caps=PlatformCaps(
            can_see_all_group_messages=True, can_send_image=False, max_reply_parts=4
        ),
        mentions=("self", "u2"),
        reply_to="quoted-id",
        observed_at=datetime(2026, 12, 19, 8, tzinfo=UTC),
    )


def _parts():
    return ContextParts(
        conversation=[
            ChatMessage(
                role="user",
                sender_id="u2",
                sender_name="乙",
                speaker_kind="human",
                content='<user identity id="u2" name="乙"/>\nCS2怎么玩',
                external_id="quoted-id",
                media_types=["image"],
            ),
            ChatMessage(
                role="user",
                sender_id="u3",
                sender_name="丙",
                speaker_kind="human",
                content="吃饭了",
            ),
            ChatMessage(
                role="user",
                sender_id="bot-2",
                sender_name="哈基米",
                speaker_kind="bot",
                content="你好",
            ),
            ChatMessage(role="assistant", speaker_kind="self", content="我看看"),
        ],
        summary="旧摘要",
        notes="[检索记录] 结果",
    )


async def test_group_payload_has_target_and_relevant_confirmed_profiles() -> None:
    repo = _repo()
    payload, aliases = await build_group_payload(
        repo,
        _incoming(),
        _parts(),
        preferred_name="甲",
        memory_enabled=True,
        glossary_enabled=True,
    )
    assert payload["trigger"]["sender_id"] == "u1"
    assert payload["trigger"]["mentions"] == ["self", "u2"]
    assert aliases[payload["trigger"]["reply_to"]] == "quoted-id"
    assert payload["recent_messages"][0]["text"] == "CS2怎么玩"
    assert payload["recent_messages"][0]["media"] == ["image"]
    assert payload["participants"]["bot-2"]["kind"] == "bot"
    assert set(payload["user_profiles"]) == {"u1", "u2"}
    assert [p["key"] for p in payload["user_profiles"]["u1"]] == [
        "reply.detail",
        "interest.cs2",
    ]
    assert payload["user_profiles"]["u2"][0]["key"] == "fact.cs2"


async def test_group_budget_keeps_trigger_and_explicit_reference() -> None:
    payload, _ = await build_group_payload(
        _repo(),
        _incoming(),
        _parts(),
        preferred_name=None,
        memory_enabled=False,
        glossary_enabled=False,
    )
    payload["recent_messages"][1]["text"] = "长" * 2000
    result = json.loads(pack_group_payload(payload, "系统", 350))
    assert result["trigger"]["text"] == _incoming().text
    assert any(
        row["id"] == result["trigger"]["reply_to"] for row in result["recent_messages"]
    )
    assert not any(row["sender_id"] == "u3" for row in result["recent_messages"])


async def test_recall_restricts_lookup_to_members_of_current_group(monkeypatch) -> None:
    import importlib

    module = importlib.import_module("qq_bot.tools.recall_memory")
    repo = _repo()
    monkeypatch.setattr(module, "get_memory", AsyncMock(return_value=repo))
    token = current_scope.set("groups/g1/u1")
    try:
        assert await module.recall_memory("unrelated") == "无法查询该成员的个人画像"
        assert await module.recall_memory("bot-2") == "无法查询该成员的个人画像"
        repo.list_profile_attributes.assert_not_awaited()
        result = json.loads(await module.recall_memory("u2", "CS2"))
        assert result["profile"][0]["key"] == "fact.cs2"
    finally:
        current_scope.reset(token)


async def test_normal_group_turn_sends_system_and_one_json_user_message(
    monkeypatch,
) -> None:
    repo = _repo()
    repo.ensure_thread = AsyncMock(return_value=1)
    repo.preferred_name = AsyncMock(return_value=None)
    repo.refresh_member_name = AsyncMock()
    repo.append = AsyncMock(return_value=10)
    client = SimpleNamespace(chat=AsyncMock(return_value=ChatResponse(content="好呀")))
    incoming = _incoming()
    incoming.reply = SimpleNamespace(
        max_parts=4,
        mention=AsyncMock(),
        text=AsyncMock(),
        passive=AsyncMock(),
        finish=AsyncMock(),
    )
    monkeypatch.setattr(turn_mod, "get_memory", AsyncMock(return_value=repo))
    monkeypatch.setattr(
        turn_mod, "get_client_for_model", AsyncMock(return_value=client)
    )
    monkeypatch.setattr(
        turn_mod, "get_session_model", lambda *_args: "oc-deepseek-v41-flash"
    )
    monkeypatch.setattr(turn_mod, "build_context", AsyncMock(return_value=_parts()))
    monkeypatch.setattr(turn_mod, "catalog_text", lambda: "")
    monkeypatch.setattr(turn_mod, "schedule_compress", lambda *_args: None)
    monkeypatch.setattr(turn_mod, "rewrite_names", AsyncMock(return_value=("好呀", [])))
    config = SimpleNamespace(
        memory_injection_enabled=True,
        glossary_enabled=True,
        max_context_tokens=16384,
        reply_typing_delay=False,
    )
    assert await turn_mod.run_turn(incoming, config=config) == "好呀"
    actual = client.chat.await_args.kwargs["messages"]
    assert [m.role for m in actual] == ["system", "user"]
    context = json.loads(actual[1].content)
    assert context["trigger"]["sender_id"] == "u1" and "u1" in context["user_profiles"]
    assert repo.append.await_args_list[0].kwargs["content"] == incoming.text
