"""主模型可调用的 `search` 工具：一次调用完成规划、搜索、重排、按需正文抓取。"""

from __future__ import annotations

import logging
import os

from qq_bot.ai.model_registry import get_registry
from qq_bot.search.deepseek import DeepSeekSearchProvider
from qq_bot.search.pipeline import SearchPipeline
from qq_bot.services import token_usage
from qq_bot.services.client_factory import (
    api_model_name,
    default_model_name,
    get_client_for_model,
)
from qq_bot.tools.context import current_search_tracker
from qq_bot.tools.registry import register_tool

logger = logging.getLogger(__name__)

_pipeline: SearchPipeline | None = None


class SearchUnavailableError(RuntimeError):
    """搜索管线不可用（缺少 API key 等）。"""


async def _get_pipeline() -> SearchPipeline:
    """惰性构建：模块导入期没有 NoneBot driver，不能提前 get_plugin_config。"""
    global _pipeline  # noqa: PLW0603
    if _pipeline is None:
        model = default_model_name()
        client = await get_client_for_model(model)
        spec = get_registry().resolve(model)
        api_key = (os.getenv("DEEPSEEK_API_KEY") or "").strip()
        if not api_key and spec is not None and "deepseek" in spec.base_url:
            api_key = spec.api_key
        provider = DeepSeekSearchProvider(api_key) if api_key else None
        if provider is None:
            raise SearchUnavailableError
        _pipeline = SearchPipeline(
            provider,
            client,
            api_model_name(model),
            usage_recorder=token_usage.record,
        )
    return _pipeline


@register_tool(
    name="search",
    description=(
        "联网搜索，秒级返回带 [S1] 编号的证据摘要。"
        "凡是可能已经变化或你不确定的事实，都先用它查："
        "新闻、赛程与比分、活动与卡池、版本与补丁、价格、天气、新品发布、政策规则、"
        "以及任何具体数字/日期/版本号/名次。"
        "带「最新、现在、今年、最近」的问题必须先查，不要凭印象回答。"
        "query 尽量具体，带对象、时间、地区；结果不足时系统会自动换关键词补查一次。"
        "配队、轴、具体配置这类需要细节的问题用 mode=deep 取正文；"
        "游戏资料（碧蓝幻想、棕色尘埃 2 等）先看本地数据工具，"
        "联网时 query 用 site: 限定在 NGA / 巴哈姆特 / 灰机 wiki / gamekee；"
        "一般事实查询用默认 fast。"
    ),
    parameters={
        "type": "object",
        "properties": {
            "query": {
                "type": "string",
                "description": (
                    "搜索关键词，尽量具体，带时间、对象、地区；不要只写整句问题。"
                ),
            },
            "mode": {
                "type": "string",
                "enum": ["fast", "deep"],
                "description": (
                    "fast=只取摘要，快；deep=取网页正文，适合配队/轴/具体配置。"
                    "默认 fast。"
                ),
            },
        },
        "required": ["query"],
    },
)
async def search(query: str, mode: str = "fast") -> str:
    tracker = current_search_tracker.get()
    if tracker is not None:
        tracker["search_rounds"] += 1

    try:
        pipeline = await _get_pipeline()
        outcome = await pipeline.run(
            query,
            mode=mode,
            force_refresh=False,
        )
    except Exception as exc:
        logger.exception("search 工具失败")
        if tracker is not None:
            tracker["search_error_count"] += 1
        return f"[搜索失败] {exc}"

    if tracker is not None:
        if outcome.items:
            tracker["search_success"] = True
        else:
            tracker["search_error_count"] += 1

    if not outcome.items:
        return f"[搜索失败] {outcome.error or '没有找到有效结果'}"
    if outcome.warnings:
        logger.info("search 警告: %s", "; ".join(outcome.warnings))
    return outcome.context


async def retry_search(query: str) -> str:
    """结果不足时由 turn 直接调用：改写 query 后再搜一轮，返回新的证据上下文。"""
    tracker = current_search_tracker.get()
    if tracker is not None:
        tracker["search_rounds"] += 1

    try:
        pipeline = await _get_pipeline()
        outcome = await pipeline.run_retry(query)
    except Exception:
        logger.exception("search 补查失败")
        if tracker is not None:
            tracker["search_error_count"] += 1
        return ""

    if tracker is not None:
        if outcome.items:
            tracker["search_success"] = True
        else:
            tracker["search_error_count"] += 1
    if not outcome.items:
        logger.info("search 补查无结果 query=%s error=%s", query, outcome.error)
        return ""
    if outcome.warnings:
        logger.info("search 补查警告: %s", "; ".join(outcome.warnings))
    return outcome.context


def reset_search_pipeline() -> None:
    """测试/基准脚本用：清空惰性单例。"""
    global _pipeline  # noqa: PLW0603
    _pipeline = None
