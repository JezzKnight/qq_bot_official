"""QQ 回复通道：图片内容违规时发一次提示并停止批量发送。"""

from __future__ import annotations

import json
from typing import Any

import pytest
from nonebot.adapters.qq.exception import ActionFailed
from nonebot.drivers import Response

from qq_bot.platform.qqbot.reply import (
    CONTENT_VIOLATION_NOTICE,
    QQReply,
    normalize_typing,
)


class FakeBot:
    def __init__(self) -> None:
        self.sent: list[Any] = []
        self.image_attempts = 0

    async def send(self, _event: Any, seg: Any) -> None:
        if seg.type != "text":
            raise ActionFailed(
                Response(
                    400,
                    content=json.dumps({"code": 40034006, "message": "消息内容违规"}),
                )
            )
        self.sent.append(seg)

    async def send_to_group(self, *, message: Any, **_: Any) -> None:
        if message.type != "text":
            self.image_attempts += 1
            raise ActionFailed(
                Response(
                    400,
                    content=json.dumps({"code": 40034006, "message": "消息内容违规"}),
                )
            )
        self.sent.append(message)


class FakeEvent:
    group_openid = "group-openid"


async def test_image_content_violation_sends_notice_once() -> None:
    bot = FakeBot()
    reply = QQReply(bot, FakeEvent())
    assert await reply.image(b"fake-image", "a.png") is False
    assert await reply.image(b"fake-image", "b.png") is False
    assert bot.image_attempts == 1
    texts = [seg.data.get("text") for seg in bot.sent if seg.type == "text"]
    assert texts == [normalize_typing(CONTENT_VIOLATION_NOTICE)]


class _RecordingBot:
    def __init__(self, failure: Exception | None = None) -> None:
        self.failure = failure
        self.calls: list[tuple[str, str]] = []

    async def send(self, _event: Any, seg: Any) -> None:
        self.calls.append(("passive", seg.type))
        if seg.type != "text" and self.failure is not None:
            raise self.failure

    async def send_to_group(self, *, message: Any, **_: Any) -> None:
        self.calls.append(("active", message.type))


async def test_passive_image_replies_to_the_triggering_message() -> None:
    bot = _RecordingBot()
    assert await QQReply(bot, FakeEvent()).image(b"x", "a.jpg", passive=True)
    assert [api for api, _ in bot.calls] == ["passive"]


@pytest.mark.parametrize("code", [40034006, 40034005])
async def test_failed_passive_image_never_goes_active(code) -> None:
    body = json.dumps({"code": code, "message": "x"})
    bot = _RecordingBot(ActionFailed(Response(400, content=body)))
    reply = QQReply(bot, FakeEvent())
    if code == 40034006:
        assert await reply.image(b"x", "a.jpg", passive=True) is False
    else:
        with pytest.raises(ActionFailed):
            await reply.image(b"x", "a.jpg", passive=True)
    assert {api for api, _ in bot.calls} == {"passive"}


def test_normalize_typing_uses_space_for_chinese_comma() -> None:
    assert normalize_typing("一点还不睡，明天上班不困成狗啊") == (
        "一点还不睡 明天上班不困成狗啊"
    )
    assert normalize_typing("代码里的 foo(a, b) 不动") == "代码里的 foo(a, b) 不动"


def test_normalize_typing_strips_trailing_period() -> None:
    """QQ 里没人打句号：段尾的中文句号去掉，问号感叹号保留。"""
    assert normalize_typing("对不起。") == "对不起"
    assert normalize_typing("我认。") == "我认"
    assert normalize_typing("真的吗？") == "真的吗？"
    assert normalize_typing("是这样！") == "是这样！"


def test_normalize_typing_keeps_ellipsis() -> None:
    assert normalize_typing("等等...") == "等等..."
