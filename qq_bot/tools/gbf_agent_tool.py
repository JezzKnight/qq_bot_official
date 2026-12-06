"""主 agent 的 `gbf_agent` 工具：把所有 GBF 话题交给独立子代理。"""

from __future__ import annotations

from qq_bot.agents.gbf import GbfSubAgent
from qq_bot.services import token_usage
from qq_bot.services.client_factory import (
    api_model_name,
    default_model_name,
    get_client_for_model,
)
from qq_bot.services.gbf_config import get_gbf_config

from .registry import TOOLS, get_tools_schema, register_tool

_AGENT_TOOLS = (
    "gbf_lookup",
    "gbf_candidates",
    "gbf_team",
    "gbf_alternatives",
    "gbf_news",
    "search",
)


@register_tool(
    name="gbf_agent",
    description=(
        "《碧蓝幻想》(GBF) 专属子代理。\n\n"
        "## 何时调用\n"
        "所有与 GBF 游戏相关的问题或话题都必须调用这个子代理处理，"
        "包括但不限于：角色/武器/召唤石查询、配队、副本机制、活动与更新、"
        "刷本打法、下位替代、NGA 最新作业。不要在主 agent 里直接回答 GBF 问题。\n\n"
        "## 规则\n"
        "- question 传用户的完整问题，尽量保留原话、副本名、打法、角色名和限制条件。\n"
        "- context 传必要的对话上下文（例如用户之前说没有哪些角色）。\n"
        "- 子代理会自己调用 GBF 结构化工具和联网检索，"
        "主 agent 不需要再调 gbf_* 工具。\n"
        "- 如果问题其实与 GBF 无关，不要调用。"
    ),
    parameters={
        "type": "object",
        "properties": {
            "question": {
                "type": "string",
                "description": "用户关于 GBF 的完整问题或话题。",
            },
            "context": {
                "type": "string",
                "description": "可选：必要的对话上下文、用户已有角色/缺失角色等。",
            },
        },
        "required": ["question"],
    },
)
async def gbf_agent(question: str, context: str = "") -> str:
    config = get_gbf_config()
    if not config.agent_enabled:
        return "GBF 子代理未启用，请直接使用 GBF 工具或稍后再试。"

    model = config.agent_model or default_model_name()
    client = await get_client_for_model(model)
    agent = GbfSubAgent(
        client=client,
        tools=get_tools_schema(*_AGENT_TOOLS),
        model=api_model_name(model),
        tool_registry=TOOLS,
        usage_recorder=token_usage.record,
        max_rounds=config.agent_max_rounds,
    )
    return await agent.execute(
        fail_msg="GBF 子代理暂时无法完成回答，请稍后重试。",
        question=question,
        context=context,
    )
