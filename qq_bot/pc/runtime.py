"""组装电脑连接功能，随机器人启动和关闭。

任何启动失败只记日志：机器人其他功能照常，``/pc`` 回复原因。
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING

from nonebot import get_bots
from nonebot.adapters.qq import Bot

from qq_bot.pc.cert import ensure_identity
from qq_bot.pc.config import load_pc_config
from qq_bot.pc.link import PcLink
from qq_bot.pc.notify import Notifier
from qq_bot.pc.service import PcReply, PcService
from qq_bot.services.memory_writing import get_memory

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    import asyncpg

    from qq_bot.pc import store
    from qq_bot.pc.approval import PendingApproval
    from qq_bot.pc.binding import PairTicket
    from qq_bot.pc.config import PcConfig
    from qq_bot.pc.link import BindOutcome
    from qq_bot.pc.notify import SendBot
    from qq_bot.pc.service import PcRequest

logger = logging.getLogger(__name__)

DISABLED = "电脑操作功能没有开启"
NOT_STARTED = "电脑连接服务没有启动"


async def _memory_pool() -> asyncpg.Pool | None:
    """复用记忆库的连接池：迁移已执行，jsonb codec 已注册。"""
    repo = await get_memory()
    return None if repo is None else repo.pool


def _qq_bot(bot_id: str) -> SendBot | None:
    bot = get_bots().get(bot_id)
    return bot if isinstance(bot, Bot) else None


class _Events:
    def __init__(self, notifier: Notifier) -> None:
        self._notifier = notifier

    async def job_finished(self, job: store.Job) -> None:
        await self._notifier.deliver(job)

    async def bind_settled(
        self, ticket: PairTicket, device_name: str, outcome: BindOutcome
    ) -> None:
        await self._notifier.bind_settled(ticket, device_name, outcome)

    async def approval_requested(
        self, pending: PendingApproval, still_open: Callable[[], bool]
    ) -> bool:
        return await self._notifier.ask_approval(pending, still_open)


class PcRuntime:
    def __init__(
        self,
        *,
        load_config: Callable[[], PcConfig] = load_pc_config,
        get_pool: Callable[[], Awaitable[asyncpg.Pool | None]] = _memory_pool,
        get_bot: Callable[[str], SendBot | None] = _qq_bot,
    ) -> None:
        self._load_config = load_config
        self._get_pool = get_pool
        self._get_bot = get_bot
        self._unavailable = NOT_STARTED
        self.link: PcLink | None = None
        self._service: PcService | None = None
        self._notifier: Notifier | None = None
        self._tasks: set[asyncio.Task[None]] = set()
        self._lock = asyncio.Lock()
        self._retry = False  # 配置已开启但服务没起来
        self._closing = False

    async def start(self) -> None:
        self._closing = False
        async with self._lock:
            await self._start_locked()

    async def _retry_start(self) -> None:
        """上次启动没成功（如数据库还没就绪）时再试一次。"""
        if not self._retry:
            return
        async with self._lock:
            if self._retry and not self._closing:
                await self._start_locked()

    async def _start_locked(self) -> None:
        if self._service is not None:
            return
        self._retry = True
        try:
            config = self._load_config()
            if not config.enabled:
                self._retry = False
                self._unavailable = DISABLED
                return
            self._unavailable = NOT_STARTED
            pool = await self._get_pool()
            if pool is None:
                logger.error("电脑连接服务没有启动: 数据库不可用")
                return
            identity = ensure_identity(config.data_dir)
            notifier = Notifier(pool, self._get_bot)
            link = PcLink(config, identity, pool, _Events(notifier))
            try:
                await link.start()
            except BaseException:
                # 被取消时也不能留下监听中的端口
                await link.close()
                raise
        except Exception:
            logger.exception("电脑连接服务启动失败")
            return
        self._retry = False
        self.link = link
        self._notifier = notifier
        self._service = PcService(pool, link)

    async def close(self) -> None:
        self._closing = True
        tasks = list(self._tasks)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        # 等进行中的启动结束，再关它留下的服务
        async with self._lock:
            link, self.link = self.link, None
            self._service = None
            self._notifier = None
            self._retry = False
            self._unavailable = NOT_STARTED
            if link is not None:
                await link.close()

    async def handle(self, request: PcRequest) -> PcReply:
        await self._retry_start()
        if self._service is None:
            return PcReply(self._unavailable)
        return await self._service.handle(request)

    async def confirm(self, reply: PcReply) -> None:
        if self._service is not None:
            await self._service.confirm(reply)

    def bot_connected(self, bot_id: str) -> None:
        """补投该机器人的待发结果；在后台执行，不阻塞连接钩子。"""
        if self._notifier is None and not self._retry:
            return
        task = asyncio.create_task(self._flush(bot_id))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _flush(self, bot_id: str) -> None:
        await self._retry_start()
        notifier = self._notifier
        if notifier is None:
            return
        try:
            await notifier.flush(bot_id)
        except Exception as error:  # noqa: BLE001
            logger.error("补投电脑任务结果失败: %s", type(error).__name__)  # noqa: TRY400


pc_runtime = PcRuntime()
