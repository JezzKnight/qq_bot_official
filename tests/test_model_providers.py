"""model.yaml 多供应商配置护栏：一份 yaml 里混多家端点，最容易配错名、漏密钥。"""

from __future__ import annotations

import json
from pathlib import Path
from uuid import UUID

import httpx
import pytest

from qq_bot.ai.model_gateway import ModelGateway
from qq_bot.ai.model_registry import ModelRegistry, load_registry
from qq_bot.ai.openai_client import OpenaiCompatClient
from qq_bot.ai.types import ChatMessage

_REPO_ROOT = Path(__file__).resolve().parents[1]
_CONFIG = _REPO_ROOT / "config" / "model.yaml"

# 展示名前缀 → (端点, 密钥环境变量)：前缀是给人看的，必须和配置对得上
_PREFIXES = {
    "sf-": ("https://api.siliconflow.cn/v1", "SILICONFLOW_API_KEY"),
    "oc-": ("https://opencode.ai/inference/go/openai/v1", "OPENCODE_API_KEY"),
}


def _registry() -> ModelRegistry:
    return load_registry(_CONFIG)


def test_every_model_declares_key_env_and_https_endpoint() -> None:
    registry = _registry()
    for name in registry.names():
        spec = registry.get(name)
        assert spec is not None
        assert spec.api_key_env, f"{name} 未声明 api_key_env"
        assert spec.base_url.startswith("https://"), f"{name} 端点必须是 https"
        assert " " not in spec.provider_model, f"{name} 的 model 字段含空格"
        if spec.api_key_env == "OPENCODE_API_KEY":
            assert name.startswith("oc-")
        if spec.api_key_env == "SILICONFLOW_API_KEY":
            assert name.startswith("sf-")


def test_default_model_exists() -> None:
    registry = _registry()
    assert registry.default_model_name in registry.names()


def test_provider_prefix_matches_endpoint_and_key() -> None:
    registry = _registry()
    for prefix, (base_url, key_env) in _PREFIXES.items():
        names = [n for n in registry.names() if n.startswith(prefix)]
        assert names, f"缺少 {prefix} 开头的模型"
        for name in names:
            spec = registry.get(name)
            assert spec is not None
            assert spec.base_url == base_url, f"{name} 端点写错"
            assert spec.api_key_env == key_env, f"{name} 密钥环境变量写错"


def test_siliconflow_keeps_vendor_prefixed_model_id() -> None:
    """硅基流动的 model 字段带厂商前缀，不能被展示名顺手覆盖掉。"""
    registry = _registry()
    spec = registry.get("sf-deepseek-v41-flash")
    assert spec is not None
    assert spec.provider_model == "deepseek-ai/DeepSeek-V4.1-Flash"
    # 展示名与平台字段不同名，两条路都要能解析回同一条配置
    assert registry.resolve("deepseek-ai/DeepSeek-V4.1-Flash") is spec


def test_is_configured_follows_api_key_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """/model 切到没配密钥的模型时要能提前拦住。"""
    registry = _registry()
    monkeypatch.delenv("SILICONFLOW_API_KEY", raising=False)
    assert not registry.is_configured("sf-glm-5.3-flash")

    monkeypatch.setenv("SILICONFLOW_API_KEY", "sk-test")
    assert registry.is_configured("sf-glm-5.3-flash")

    assert not registry.is_configured("没有这个模型")


def test_opencode_go_models_and_parameters() -> None:
    registry = _registry()
    expected = {
        "oc-deepseek-v41-flash": "deepseek-v4.1-flash",
        "oc-glm-5.4": "glm-5.4",
        "oc-qwen4-max": "qwen4-max",
        "oc-gemini-4-argon": "gemini-4-argon",
        "oc-kimi-k3.1-pro": "kimi-k3.1-pro",
        "oc-claude-haiku-5-5": "claude-haiku-5-5",
        "oc-gpt-6-luna": "gpt-6-luna",
    }
    assert registry.get("oc-glm-5.3-flash") is None
    assert registry.get("glm-5.4") is None
    for name, model in expected.items():
        spec = registry.get(name)
        assert spec is not None
        assert spec.provider_model == model
        assert spec.base_url == _PREFIXES["oc-"][0]
        assert spec.api_key_env == "OPENCODE_API_KEY"
        assert spec.supports_message_name == (name not in {
            "oc-gemini-4-argon", "oc-claude-haiku-5-5", "oc-gpt-6-luna"
        })
    for name in ("oc-gemini-4-argon", "oc-kimi-k3.1-pro", "oc-claude-haiku-5-5"):
        assert registry.params_for(name).temperature is None
    assert registry.params_for("oc-glm-5.4").temperature == 1.0


async def test_message_name_capability_preserves_identity_content(monkeypatch) -> None:
    from qq_bot.services import client_factory

    registry = _registry()
    gateway = ModelGateway()
    monkeypatch.setattr(client_factory, "get_registry", lambda: registry)
    monkeypatch.setattr(client_factory, "_gateway", gateway)
    monkeypatch.setenv("OPENCODE_API_KEY", "test-key")
    requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(json.loads(request.content))
        return httpx.Response(200, json={
            "model": "test-model",
            "choices": [{"message": {"content": "OK"}, "finish_reason": "stop"}],
        })

    messages = [
        ChatMessage(role="system", content="当前发言人是成员乙"),
        ChatMessage(role="user", sender_name="成员甲", sender_id="A",
                    content='<user identity id="A" name="成员甲"/>\n历史消息'),
        ChatMessage(role="user", sender_name="成员乙", sender_id="B",
                    content='<user identity id="B" name="成员乙"/>\n当前消息'),
    ]
    try:
        for name in (
            "oc-gemini-4-argon", "oc-claude-haiku-5-5", "oc-gpt-6-luna",
            "oc-deepseek-v41-flash",
        ):
            client = await client_factory.get_client_for_model(name)
            await client.close()
            client._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
            await client.chat(messages, model=registry.api_name(name))
    finally:
        await gateway.close_all()

    for payload in requests[:3]:
        assert all("name" not in message for message in payload["messages"])
        assert [m["content"] for m in payload["messages"]] == [
            m.content for m in messages
        ]
    assert requests[3]["messages"][1]["name"] == "成员甲"
    assert requests[3]["messages"][2]["name"] == "成员乙"


@pytest.mark.parametrize("status,body", [
    (400, {"error": {"message": "messages[1].name unsupported"}}),
    (200, {"error": {"message": "upstream failed"}}),
    (502, None),
    (200, {"choices": [{}]}),
])
async def test_api_error_has_no_assistant_content(status, body) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        if body is None:
            return httpx.Response(status, text="Bad gateway")
        return httpx.Response(status, json=body)

    client = OpenaiCompatClient(_PREFIXES["oc-"][0], "test-key")
    await client.close()
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as transport:
        client._client = transport
        response = await client.chat([ChatMessage(role="user", content="hello")])
    assert response.error
    assert response.content is None


async def test_opencode_go_session_header_and_request_parameters() -> None:
    requests = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={
            "model": "test-model",
            "choices": [{"message": {"content": "OK"}, "finish_reason": "stop"}],
        })

    messages = [ChatMessage(role="user", content="OK")]
    go = OpenaiCompatClient(_PREFIXES["oc-"][0], "test-key")
    await go.close()
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as transport:
        go._client = transport
        for session_id in ("group_one", "group_one", "user_two", None, None):
            response = await go.chat(messages, session_id=session_id, temperature=None)
            assert response.content == "OK"

    sessions = [request.headers["x-opencode-session"] for request in requests]
    assert sessions[0] == sessions[1]
    assert len(set(sessions)) == 4
    assert all(str(UUID(session)) == session for session in sessions)
    assert all(
        str(request.url) == f"{_PREFIXES['oc-'][0]}/chat/completions"
        and request.headers["user-agent"].startswith("python-httpx/")
        and "temperature" not in json.loads(request.content)
        for request in requests
    )

    other = OpenaiCompatClient("https://opencode.ai/inference/openai/v1", "test-key")
    await other.close()
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as transport:
        other._client = transport
        await other.chat(messages, session_id="group_one", temperature=1.0)
    assert "x-opencode-session" not in requests[-1].headers
    assert json.loads(requests[-1].content)["temperature"] == 1.0
