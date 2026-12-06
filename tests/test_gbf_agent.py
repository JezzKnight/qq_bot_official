"""GBF 子代理：提示词、参数拼装与工具循环。"""

from __future__ import annotations

from typing import Any

import qq_bot.chat.turn as turn_mod
from qq_bot.agents.gbf import GbfSubAgent
from qq_bot.ai.types import ChatResponse
from qq_bot.tools import TOOLS


class _FakeClient:
    def __init__(self, responses: list[ChatResponse]) -> None:
        self.responses = responses
        self.calls: list[dict[str, Any]] = []

    async def chat(self, **kwargs: Any) -> ChatResponse:
        self.calls.append(kwargs)
        return self.responses.pop(0)


def _agent(client: _FakeClient, registry: dict[str, dict]) -> GbfSubAgent:
    return GbfSubAgent(
        client=client,
        tools=[],
        model="fake-model",
        tool_registry=registry,
        max_rounds=2,
    )


def test_agent_prompt_mentions_gbf_and_uses_context() -> None:
    agent = _agent(_FakeClient([]), {})
    assert "碧蓝幻想" in agent.system_prompt

    prompt = agent._build_task_prompt(
        question="老七怎么配队", context="用户没有帕西瓦尔"
    )
    assert "老七怎么配队" in prompt
    assert "用户没有帕西瓦尔" in prompt


async def test_agent_execute_calls_tool_then_returns_answer() -> None:
    client = _FakeClient(
        [
            ChatResponse(
                tool_calls=[
                    {
                        "id": "call-1",
                        "type": "function",
                        "function": {
                            "name": "gbf_lookup",
                            "arguments": '{"query": "莉莉"}',
                        },
                    }
                ]
            ),
            ChatResponse(content="莉莉是水属性治疗角色。"),
        ]
    )
    seen: list[dict[str, Any]] = []

    async def fake_lookup(**kwargs: Any) -> str:
        seen.append(kwargs)
        return "莉莉：水/治疗"

    result = await _agent(
        client, {"gbf_lookup": {"func": fake_lookup}}
    ).execute(fail_msg="失败", question="莉莉是谁")

    assert result == "莉莉是水属性治疗角色。"
    assert seen == [{"query": "莉莉"}]
    # 第二轮不再带 tools，强制收卷
    assert client.calls[0]["tools"] == []
    assert client.calls[1]["tools"] is None


def test_gbf_agent_tool_description_routes_all_gbf_topics() -> None:
    description = TOOLS["gbf_agent"]["description"]
    assert "所有与 GBF 游戏相关" in description
    assert "专属子代理" in description


def test_agent_tools_are_retrieval_first() -> None:
    from qq_bot.tools.gbf_agent_tool import _AGENT_TOOLS

    assert "gbf_boss" in _AGENT_TOOLS
    assert "gbf_search" in _AGENT_TOOLS
    assert "search" in _AGENT_TOOLS
    assert "gbf_team" not in _AGENT_TOOLS
    assert "gbf_alternatives" not in _AGENT_TOOLS


def test_gbf_tool_names_switch_with_agent_flag(monkeypatch) -> None:
    class _Cfg:
        def __init__(self, *, enabled: bool) -> None:
            self.agent_enabled = enabled

    monkeypatch.setattr(turn_mod, "get_gbf_config", lambda: _Cfg(enabled=True))
    assert turn_mod.gbf_tool_names() == ["gbf_agent"]

    monkeypatch.setattr(turn_mod, "get_gbf_config", lambda: _Cfg(enabled=False))
    names = turn_mod.gbf_tool_names()
    assert "gbf_lookup" in names
    assert "gbf_agent" not in names
