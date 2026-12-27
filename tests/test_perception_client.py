"""感知、对话、视觉三组配置互相隔离，按真实 OpenAI 兼容请求检查。"""

import json
from unittest.mock import Mock

import httpx
import pytest

from qq_bot.ai.model_gateway import ModelGateway
from qq_bot.ai.types import ChatMessage
from qq_bot.chat import judge, relevance
from qq_bot.services import client_factory


def _set_config(monkeypatch, prefix, model):
    monkeypatch.setenv(f"{prefix}_BASE_URL", "https://models.example/v1/")
    monkeypatch.setenv(f"{prefix}_API_KEY", "unit-test")
    monkeypatch.setenv(f"{prefix}_MODEL", model)


@pytest.mark.parametrize("missing", ["all", "BASE_URL", "API_KEY", "MODEL"])
async def test_incomplete_perception_keeps_rules_without_model_fallback(
    monkeypatch, missing
):
    _set_config(monkeypatch, "VISION", "image-model")
    _set_config(monkeypatch, "PERCEPTION", "group-model")
    for key in ("BASE_URL", "API_KEY", "MODEL"):
        if missing in ("all", key):
            monkeypatch.setenv(f"PERCEPTION_{key}", "  ")
    gateway = Mock()
    registry = Mock()
    monkeypatch.setattr(client_factory, "_gateway", gateway)
    monkeypatch.setattr(client_factory, "get_registry", registry)
    assert (
        await relevance.classify("大肥鱼 在吗", "大肥鱼") is relevance.KeywordKind.CALL
    )
    assert (
        await relevance.classify("今天大肥鱼没说话", "大肥鱼")
        is relevance.KeywordKind.HOMONYM
    )
    assert await judge.judge_in_window(text="在吗") is judge.JudgeAction.PASS
    assert (
        await relevance.generate_transition(
            keyword="大肥鱼", text="今天大肥鱼没说话", nick="小明"
        )
        is None
    )
    gateway.get_client.assert_not_called()
    registry.assert_not_called()


@pytest.mark.parametrize("same_endpoint", [False, True])
async def test_perception_routing_uses_api_ids_independently_of_chat_and_vision(
    monkeypatch, same_endpoint
):
    gateway = ModelGateway()
    monkeypatch.setattr(client_factory, "_gateway", gateway)
    registry = Mock(side_effect=AssertionError("独立感知和视觉不应读取会话模型注册表"))
    monkeypatch.setattr(client_factory, "get_registry", registry)
    _set_config(monkeypatch, "VISION", "vision-id")
    _set_config(monkeypatch, "PERCEPTION", "custom/perception-id")
    if not same_endpoint:
        monkeypatch.setenv("PERCEPTION_BASE_URL", "https://perception.example/api/")
        monkeypatch.setenv("PERCEPTION_API_KEY", "perception-test-key")
    requests = []
    answers = iter(["REPLY", "ABOUT", "在说啥呢？", "识图成功"])

    async def send(_client, request, **_kwargs):
        requests.append(
            (
                str(request.url),
                request.headers["Authorization"],
                json.loads(request.content)["model"],
            )
        )
        return httpx.Response(
            200,
            request=request,
            json={
                "choices": [
                    {"message": {"content": next(answers)}, "finish_reason": "stop"}
                ]
            },
        )

    monkeypatch.setattr(httpx.AsyncClient, "send", send)
    try:
        assert await judge.judge_in_window(text="在吗") is judge.JudgeAction.REPLY
        assert (
            await relevance.classify("今天大肥鱼没说话", "大肥鱼")
            is relevance.KeywordKind.ABOUT
        )
        assert (
            await relevance.generate_transition(
                keyword="大肥鱼", text="今天大肥鱼没说话", nick="小明"
            )
            == "在说啥呢？"
        )
        client, model = await client_factory.get_vision_client()
        await client.chat([ChatMessage(role="user", content="识图")], model=model)
    finally:
        await gateway.close_all()

    endpoint = "https://models.example/v1/chat/completions"
    auth = "Bearer unit-test"
    perception = (
        endpoint
        if same_endpoint
        else "https://perception.example/api/chat/completions",
        auth if same_endpoint else "Bearer perception-test-key",
        "custom/perception-id",
    )
    assert requests == [perception] * 3 + [(endpoint, auth, "vision-id")]
    registry.assert_not_called()
