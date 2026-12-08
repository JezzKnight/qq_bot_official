"""GBF 专属子代理：独立提示词 + 独立工具集，由主 agent 通过 `gbf_agent` 调用。"""

from __future__ import annotations

from typing import Any

from prompts.service import prompt_service
from qq_bot.agents.base import BaseSubAgent, UsageRecorder


class GbfSubAgent(BaseSubAgent):
    """只处理《碧蓝幻想》相关问题的子 agent。"""

    agent_name = "gbf"

    def __init__(  # noqa: PLR0913, PLR0917 - 参数与基类保持一致
        self,
        client: Any,
        tools: list[dict],
        model: str,
        tool_registry: dict[str, dict],
        usage_recorder: UsageRecorder | None = None,
        max_rounds: int = 8,
    ) -> None:
        super().__init__(
            client=client,
            tools=tools,
            model=model,
            tool_registry=tool_registry,
            usage_recorder=usage_recorder,
        )
        self.max_rounds = max_rounds
        self.system_prompt = prompt_service.get_agent_prompt("gbf")

    def _build_task_prompt(self, *, question: str, context: str = "") -> str:
        question = (question or "").strip()
        context = (context or "").strip()
        parts: list[str] = []
        if context:
            parts.append(f"## 对话上下文\n{context}")
        parts.append(
            "## 用户问题\n"
            + (question or "用户没有提供具体问题，请根据对话上下文判断。")
        )
        return "\n\n".join(parts)
