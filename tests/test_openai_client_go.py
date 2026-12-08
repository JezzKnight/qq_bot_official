"""OpenCode Go 端点需要 x-opencode-session；普通 OpenAI 兼容端点不受影响。"""

from __future__ import annotations

import httpx

from qq_bot.ai.openai_client import OpenaiCompatClient
from qq_bot.ai.types import ChatMessage


def _response() -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "model": "deepseek-v4.1-flash",
            "choices": [
                {
                    "message": {"role": "assistant", "content": "ok"},
                    "finish_reason": "stop",
                }
            ],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1},
        },
    )


async def _call(client: OpenaiCompatClient, **kwargs):
    return await client.chat(
        [ChatMessage(role="user", content="hi")],
        **kwargs,
    )


async def test_go_endpoint_sends_session_header_and_user_agent() -> None:
    seen: dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["session"] = request.headers.get("x-opencode-session", "")
        seen["ua"] = request.headers.get("user-agent", "")
        return _response()

    client = OpenaiCompatClient(
        "https://opencode.ai/inference/go/v1", "test-key"
    )
    await client._client.aclose()
    client._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))

    response = await _call(client, session_id="group_abc")

    assert response.content == "ok"
    assert seen["session"] == "group_abc"
    assert seen["ua"] == "qq-bot/1.0"
    await client.close()


async def test_go_endpoint_falls_back_to_client_session() -> None:
    sessions: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sessions.append(request.headers.get("x-opencode-session", ""))
        return _response()

    client = OpenaiCompatClient(
        "https://opencode.ai/inference/go/v1", "test-key"
    )
    await client._client.aclose()
    client._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))

    await _call(client)
    await _call(client)

    assert sessions[0] == sessions[1]
    assert sessions[0]
    await client.close()


async def test_regular_endpoint_does_not_send_go_header() -> None:
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers.get("x-opencode-session", ""))
        return _response()

    client = OpenaiCompatClient("https://api.deepseek.com", "test-key")
    await client._client.aclose()
    client._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))

    await _call(client, session_id="group_abc")

    assert seen == [""]
    await client.close()
