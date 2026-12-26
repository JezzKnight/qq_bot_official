"""``/pc`` 在指令插件里的接线：身份与群聊标志的传递、回复失败时的处理。"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from nonebot.adapters.qq.exception import ActionFailed, NetworkError
from nonebot.drivers import Response

from qq_bot.pc.binding import Identity
from qq_bot.pc.service import PcReply, PcRequest

CARRIED = PcReply("本次回复", "旧结果", ("j1",))


def _rejected() -> ActionFailed:
    return ActionFailed(Response(400, content=b'{"code": 40034006}'))


@pytest.fixture
def commands():
    import nonebot

    nonebot.init(_env_file=None)
    from qq_bot.plugins.qqbot_official import commands as module

    return module


def _setup(
    commands, monkeypatch, result: PcReply, *, group: str | None = None
) -> SimpleNamespace:
    runtime = SimpleNamespace(
        handle=AsyncMock(return_value=result), confirm=AsyncMock()
    )
    incoming = SimpleNamespace(user_key="openid", group_key=group, message_id="m1")
    monkeypatch.setattr(commands, "pc_runtime", runtime)
    monkeypatch.setattr(commands, "qq_from_event", lambda *_a, **_k: incoming)
    return runtime


def _event(text: str) -> SimpleNamespace:
    message = SimpleNamespace(extract_plain_text=lambda: text)
    return SimpleNamespace(get_message=lambda: message)


@pytest.mark.parametrize(("group", "expected"), [(None, ""), ("g1", "g1")])
async def test_identity_comes_from_the_event(
    commands, monkeypatch, group, expected
) -> None:
    runtime = _setup(commands, monkeypatch, PcReply("好"), group=group)
    reply = SimpleNamespace(passive=AsyncMock())
    await commands.handle_command(_event("/pc run demo"), reply, None, bot_id="b9")
    runtime.handle.assert_awaited_once_with(
        PcRequest(Identity("b9", expected, "openid"), "m1", "run demo")
    )
    reply.passive.assert_awaited_once_with("好")


async def test_empty_reply_is_not_sent(commands, monkeypatch) -> None:
    runtime = _setup(commands, monkeypatch, PcReply(""))
    reply = SimpleNamespace(passive=AsyncMock())
    await commands._pc(None, reply, "", "b9")
    reply.passive.assert_not_awaited()
    runtime.confirm.assert_not_awaited()


async def test_carried_results_are_sent_with_body(commands, monkeypatch) -> None:
    runtime = _setup(commands, monkeypatch, CARRIED)
    reply = SimpleNamespace(passive=AsyncMock())
    await commands._pc(None, reply, "", "b9")
    reply.passive.assert_awaited_once_with("旧结果\n\n本次回复")
    runtime.confirm.assert_awaited_once_with(CARRIED)


async def test_rejected_carried_results_are_dropped(commands, monkeypatch) -> None:
    runtime = _setup(commands, monkeypatch, CARRIED)
    reply = SimpleNamespace(passive=AsyncMock(side_effect=[_rejected(), None]))
    await commands._pc(None, reply, "", "b9")
    assert [call.args[0] for call in reply.passive.await_args_list] == [
        "旧结果\n\n本次回复",
        "本次回复",
    ]
    runtime.confirm.assert_awaited_once_with(CARRIED)


@pytest.mark.parametrize(
    ("result", "failure"),
    [
        (CARRIED, NetworkError("x")),
        (CARRIED, TimeoutError()),
        (PcReply("本次回复"), _rejected()),
    ],
)
async def test_unsent_reply_is_not_confirmed(
    commands, monkeypatch, result, failure
) -> None:
    runtime = _setup(commands, monkeypatch, result)
    reply = SimpleNamespace(passive=AsyncMock(side_effect=failure))
    with pytest.raises(type(failure)):
        await commands._pc(None, reply, "", "b9")
    assert reply.passive.await_count == 1
    runtime.confirm.assert_not_awaited()


SHOT = PcReply("", image=b"jpeg")


@pytest.mark.parametrize("sent", [True, False])
async def test_screenshot_is_sent_as_image(commands, monkeypatch, sent) -> None:
    _setup(commands, monkeypatch, SHOT)
    # False 表示内容违规，image() 自己提示过了
    reply = SimpleNamespace(passive=AsyncMock(), image=AsyncMock(return_value=sent))
    await commands._pc(None, reply, "shot", "b9")
    reply.image.assert_awaited_once_with(b"jpeg", "screenshot.jpg", passive=True)
    reply.passive.assert_not_awaited()


@pytest.mark.parametrize("failure", [_rejected(), NetworkError("x")])
async def test_failed_screenshot_is_told(commands, monkeypatch, failure) -> None:
    _setup(commands, monkeypatch, SHOT)
    reply = SimpleNamespace(passive=AsyncMock(), image=AsyncMock(side_effect=failure))
    await commands._pc(None, reply, "shot", "b9")
    reply.passive.assert_awaited_once_with("截图发送失败 稍后再试")


async def test_timed_out_screenshot_may_have_been_sent(commands, monkeypatch) -> None:
    # 超时时图可能已经送达，不能说“发送失败”
    _setup(commands, monkeypatch, SHOT)
    reply = SimpleNamespace(
        passive=AsyncMock(), image=AsyncMock(side_effect=TimeoutError())
    )
    await commands._pc(None, reply, "shot", "b9")
    reply.passive.assert_awaited_once_with("发送超时 可能已发出")


@pytest.mark.parametrize(
    ("text", "recorded"), [("/pc ai 打开记事本", False), ("/whoami", True)]
)
@pytest.mark.usefixtures("commands")
async def test_pc_text_is_never_stored_with_its_image(
    monkeypatch, text, recorded
) -> None:
    from qq_bot.plugins import qqbot_official as plugin

    record = AsyncMock()
    monkeypatch.setattr(plugin, "_record_early_direct_image", record)
    monkeypatch.setattr(plugin, "get_memory", AsyncMock(return_value=None))
    monkeypatch.setattr(plugin, "handle_command", AsyncMock())
    monkeypatch.setattr(plugin, "qq_from_event", lambda *_a, **_k: None)
    event = _event(text)
    event.group_openid = "g1"
    await plugin.handle_cmd(SimpleNamespace(self_id="b"), event, {})
    assert record.await_count == int(recorded)
