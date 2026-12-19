"""群摘要压缩的插件层：模型调用、异步调度、启动补扫。

存储逻辑在 qq_bot/memory/compress.py；这里只负责"用哪个模型、什么时候跑、失败怎么办"。
"""

from __future__ import annotations

import asyncio
import json
import logging

from prompts.service import prompt_service
from qq_bot.ai.types import ChatMessage
from qq_bot.memory.compress import (
    CompressOutcome,
    SummaryBatch,
    compress_if_needed,
    format_transcript,
)
from qq_bot.memory.memory_config import get_memory_config
from qq_bot.memory.profiles import JointSummary, parse_joint_summary

from .client_factory import api_model_name, get_client_for_model
from .memory_writing import get_memory

logger = logging.getLogger(__name__)

# 同群去重 + 持有任务引用（否则 create_task 的返回值没人引用会被 GC 警告）
_inflight: set[str] = set()
_tasks: set[asyncio.Task] = set()


async def _request_summary(payload: dict) -> str:
    """复用现有低成本模型，一次发送联合摘要数据。"""
    cfg = get_memory_config()
    client = await get_client_for_model(cfg.compression.model)
    system_prompt = prompt_service.get_agent_prompt("memory_summary")
    response = await client.chat(
        messages=[
            ChatMessage(role="system", content=system_prompt),
            ChatMessage(
                role="user",
                content=json.dumps(
                    payload, ensure_ascii=False, default=str, separators=(",", ":")
                ),
            ),
        ],
        model=api_model_name(cfg.compression.model),
        temperature=0.3,
    )
    if response.error:
        return ""
    return (response.content or "").strip()


async def summarize_with_model(previous: str | None, messages: list[dict]) -> str:
    """兼容只读取摘要的调用者，不为旧输入生成画像。"""
    raw = await _request_summary(
        {"previous_summary": previous, "messages": format_transcript(messages)}
    )
    if not raw:
        return ""
    try:
        return parse_joint_summary(
            raw, group_id="", messages=[], profile_after=0, existing=[]
        ).group_summary
    except (ValueError, TypeError):
        logger.warning("群摘要响应格式无效，跳过本轮")
        return ""


async def summarize_joint_with_model(batch: SummaryBatch) -> JointSummary | None:
    raw = await _request_summary(batch.as_payload())
    if not raw:
        return None
    try:
        return parse_joint_summary(
            raw,
            group_id=batch.group_id,
            messages=batch.messages,
            profile_after=batch.profile_after,
            existing=batch.existing,
        )
    except (ValueError, TypeError):
        logger.warning(
            "联合摘要结构无效 group=%s batch=%s", batch.group_id, batch.batch_id
        )
        return None


async def compress_group(group_id: str) -> CompressOutcome | None:
    repo = await get_memory()
    if repo is None:
        return None
    return await compress_if_needed(
        repo,
        group_id=group_id,
        config=get_memory_config(),
        summarize_joint=summarize_joint_with_model,
    )


def schedule_compress(group_id: str) -> None:
    """落库后异步触发；同群已有任务在跑则跳过。"""
    if group_id in _inflight:
        return
    _inflight.add(group_id)
    task = asyncio.create_task(_run(group_id))
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)


async def _run(group_id: str) -> None:
    try:
        outcome = await compress_group(group_id)
        if outcome is not None:
            logger.info(
                "群摘要已更新 group=%s 覆盖 %s..%s"
                "（%s 条 / %s tokens / 重建=%s / 画像=%s / 拒绝=%s）",
                group_id,
                outcome.covers_from,
                outcome.covers_to,
                outcome.messages,
                outcome.tokens,
                outcome.rebuilt,
                outcome.profile_updates,
                outcome.rejected_profile_updates,
            )
    except Exception:
        logger.exception("群摘要压缩失败 group=%s", group_id)
    finally:
        _inflight.discard(group_id)


async def sweep_active_groups() -> None:
    """启动补扫：把停机期间积压的群各自排一次压缩（不阻塞启动）。"""
    repo = await get_memory()
    if repo is None:
        return
    groups = await repo.active_group_ids(days=7)
    for group_id in groups:
        schedule_compress(group_id)
    if groups:
        logger.info("启动补扫：%d 个活跃群已排入摘要检查", len(groups))


def schedule_sweep() -> None:
    """在 startup 里 fire-and-forget，失败只记日志。"""
    task = asyncio.create_task(sweep_active_groups())
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)


async def shutdown() -> None:
    """取消尚未完成的压缩任务。

    否则连接池关闭后这些任务还会访问 PG，日志里会出现
    ``asyncpg.InterfaceError: pool is closing`` 的噪音错误。
    """
    tasks = list(_tasks)
    for task in tasks:
        task.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)
    _tasks.clear()
    _inflight.clear()
