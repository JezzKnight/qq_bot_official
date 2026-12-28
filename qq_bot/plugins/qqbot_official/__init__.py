"""QQ 开放平台接入（官方 API）。

接线层：事件 → Incoming → 平台无关的 run_turn。
启用方式：配置 `.env` 的 `QQ_BOTS` 后运行 `./run_bot.sh`。
"""

import asyncio
import logging
import os
import time
from dataclasses import replace
from pathlib import Path
from typing import Any

from nonebot import get_driver, get_plugin_config, on_message, on_notice
from nonebot.adapters.qq import (
    Bot,
    C2CMessageCreateEvent,
    GroupMessageCreateEvent,
    InteractionCreateEvent,
    MessageSegment,
)
from nonebot.adapters.qq.event import QQMessageEvent
from nonebot.adapters.qq.models.qq import PostGroupMessagesReturn
from nonebot.message import event_preprocessor
from nonebot.plugin import PluginMetadata
from nonebot.rule import Rule
from nonebot.typing import T_State

from qq_bot.ai.model_registry import get_registry
from qq_bot.chat import conversation, passive_window, presence
from qq_bot.chat.autotrigger import maybe_autotrigger
from qq_bot.chat.commands import parse_command
from qq_bot.chat.conversation_config import get_conversation_config
from qq_bot.chat.turn import run_turn
from qq_bot.memory.memory_config import get_memory_config
from qq_bot.pc.runtime import pc_runtime
from qq_bot.platform.ports import Incoming
from qq_bot.platform.qqbot.incoming import (
    from_event as qq_from_event,
)
from qq_bot.platform.qqbot.incoming import (
    is_group_trigger,
)
from qq_bot.platform.qqbot.reply import QQReply
from qq_bot.platform.qqbot.sampling import AtReplaySampler, recording_replies
from qq_bot.services.config import AiChatConfig
from qq_bot.services.media_collection import (
    schedule_media,
    shutdown_media_workers,
    start_media_workers,
    sticker_collection_enabled,
)
from qq_bot.services.memory_compress import schedule_compress
from qq_bot.services.memory_writing import get_memory
from qq_bot.services.session_store import set_session_model
from qq_bot.services.sticker_sync import sync_stickers

from .commands import handle_command

logger = logging.getLogger(__name__)


def _has_direct_image(incoming: Incoming) -> bool:
    return any(ref.kind == "image" and not ref.quoted for ref in incoming.images)


__plugin_meta__ = PluginMetadata(
    name="QQ 官方机器人对话",
    description="QQ 开放平台（官方 API）的 AI 对话接入",
    usage="在群里 @机器人 或在私聊中发消息",
    supported_adapters={"~qq"},
)


async def _is_group_at(event: QQMessageEvent) -> bool:
    return is_group_trigger(event)


async def _is_c2c(event: QQMessageEvent) -> bool:
    return isinstance(event, C2CMessageCreateEvent)


def _plain_text(event: QQMessageEvent) -> str:
    try:
        return event.get_message().extract_plain_text().strip()
    except ValueError:
        return ""


async def _is_command(event: QQMessageEvent) -> bool:
    return _plain_text(event).startswith("/")


command_matcher = on_message(rule=Rule(_is_command), priority=5, block=True)


async def _is_model_button(event: InteractionCreateEvent) -> bool:
    data = event.data.resolved.button_data or ""
    return data.startswith("model:")


model_button_matcher = on_notice(rule=Rule(_is_model_button), priority=5, block=True)
driver = get_driver()


@driver.on_startup
async def _sync_stickers_on_startup() -> None:
    """QQ 模式不加载 ai_chat 插件，启动时手动同步表情库，保证 send_sticker 可用。"""
    sticker_collection_enabled()  # 开关值非法时直接启动失败
    try:
        count = await sync_stickers()
        logger.info("QQ 模式表情包库已同步：%s 个", count)
        logger.info(
            "群摘要触发阈值：%s 条",
            get_memory_config().compression.trigger_turns,
        )
    except Exception:
        logger.exception("QQ 模式表情包同步失败")
    try:
        repo = await get_memory()
        if repo is not None:
            start_media_workers(repo)
    except Exception:
        logger.exception("QQ 模式媒体采集 worker 启动失败")


@driver.on_shutdown
async def _shutdown_media_on_shutdown() -> None:
    try:
        await shutdown_media_workers()
        logger.info("QQ 模式媒体采集 worker 已关闭")
    except Exception:
        logger.exception("QQ 模式媒体采集 worker 关闭失败")


@driver.on_startup
async def _start_pc_on_startup() -> None:
    await pc_runtime.start()


@driver.on_shutdown
async def _close_pc_on_shutdown() -> None:
    try:
        await pc_runtime.close()
    except Exception:
        logger.exception("电脑连接服务关闭失败")


@driver.on_bot_connect
async def _flush_pc_on_connect(bot: Bot) -> None:
    pc_runtime.bot_connected(bot.self_id)


_FULL_GROUP = os.getenv("QQ_GROUP_FULL_MESSAGES", "false").strip().lower() in {
    "1",
    "true",
    "yes",
    "on",
}
_AT_SAMPLER = (
    AtReplaySampler(Path("data/at-samples"), full_group_messages=_FULL_GROUP)
    if os.getenv("QQ_AT_SAMPLING_ENABLED", "").strip().lower()
    in {"1", "true", "yes", "on"}
    else None
)
_SAMPLE_STATE_KEY = "qq_at_replay_sample"


@event_preprocessor
async def _sample_group_event(
    bot: Bot, event: GroupMessageCreateEvent, state: T_State
) -> None:
    if _AT_SAMPLER is None:
        return
    try:
        sample = _AT_SAMPLER.receive(bot.self_id, event)
        if sample is not None:
            state[_SAMPLE_STATE_KEY] = sample
    except Exception as exc:  # noqa: BLE001 —— 采样异常不能导致 NoneBot 忽略事件
        logger.warning("QQ 群消息采样失败 error=%s", type(exc).__name__)


@Bot.on_called_api
async def _sample_group_send(
    bot: Bot, exception: Exception | None, api: str, data: dict[str, Any], result: Any
) -> None:
    if (
        _AT_SAMPLER is not None
        and api == "post_group_messages"
        and exception is None
        and isinstance(result, PostGroupMessagesReturn)
    ):
        try:
            _AT_SAMPLER.sent(bot.self_id, data, result)
        except Exception as exc:  # noqa: BLE001 —— 采样异常不能改变 QQ 发送结果
            logger.warning("QQ 群回复采样失败 error=%s", type(exc).__name__)


async def _is_full_group(event: QQMessageEvent) -> bool:
    """只处理未 @ 机器人的普通群消息（@ 消息由 AI matcher 处理，避免重复落库）。"""
    return isinstance(event, GroupMessageCreateEvent) and not is_group_trigger(event)


group_matcher = on_message(rule=Rule(_is_group_at), priority=10, block=True)
c2c_matcher = on_message(rule=Rule(_is_c2c), priority=10, block=True)


def _event_mentions(event: QQMessageEvent, bot_id: str) -> tuple[tuple[str, ...], bool]:
    """解析出 @ 的 openid 序列与是否 @ 了 bot。"""
    structured = getattr(event, "mentions", None)
    if structured is not None:
        return (
            tuple(
                str(mention.member_openid)
                for mention in structured
                if getattr(mention, "member_openid", None)
            ),
            is_group_trigger(event),
        )
    mentions: list[str] = []
    mention_bot = False
    try:
        segments = event.get_message()
    except Exception:  # noqa: BLE001 —— 解析失败按没有 @ 处理
        return (), False
    for segment in segments:
        if segment.type not in {"mention_user", "mention", "at"}:
            continue
        data = segment.data or {}
        uid = str(data.get("user_id") or data.get("qq") or "")
        if uid:
            mentions.append(uid)
        # 全量消息模式下平台用 is_bot / is_you 标出「@ 的是机器人」
        if data.get("is_bot") or data.get("is_you") or (uid and uid == bot_id):
            mention_bot = True
    if not mention_bot:
        for mention in getattr(event, "mentions", None) or []:
            if getattr(mention, "is_you", False):
                mention_bot = True
                break
    return tuple(mentions), mention_bot


async def _rebuild_conversation(group_key: str) -> None:
    """进程启动后按群回填最近窗口；失败只记日志。"""
    try:
        memory = await get_memory()
        if memory is None:
            return
        rows = await memory.recent_group_messages(group_key)
        conversation.manager.rebuild(group_key, rows)
        logger.info("presence rebuild group=%s rows=%d", group_key, len(rows))
    except Exception:
        logger.exception("presence 重建失败 group=%s", group_key)


async def _observe_conversation(
    bot: Bot, event: QQMessageEvent, incoming: Incoming
) -> bool:
    """把群消息喂给会话图；本群首次出现时先从数据库回填。返回是否 @ 了 bot。"""
    if not incoming.group_key or not get_conversation_config().graph_enabled:
        return False
    bot_id = str(getattr(bot, "self_id", "") or "")
    if bot_id:
        conversation.manager.bind_bot(bot_id)
    if conversation.manager.needs_rebuild(incoming.group_key):
        await _rebuild_conversation(incoming.group_key)
        conversation.manager.mark_rebuilt(incoming.group_key)
    mentions, mention_bot = _event_mentions(event, bot_id)
    conversation.manager.observe(
        group_key=incoming.group_key,
        user_key=incoming.user_key,
        name=incoming.display_name or "群成员",
        text=incoming.text,
        message_id=incoming.message_id,
        mentions=mentions,
        mention_bot=mention_bot,
        at=time.monotonic(),
    )
    return mention_bot


def _carry_last_message(incoming: Incoming) -> Incoming | None:
    """空 @ 时把该用户上一条有内容的消息捡回来，当作本轮输入。"""
    group_key = incoming.group_key
    if not group_key:
        return None
    node = conversation.manager.last_user_node(
        group_key, incoming.user_key, now=time.monotonic()
    )
    if node is None:
        return None
    message_id = node.mid if not node.mid.startswith("db:") else incoming.message_id
    return replace(
        incoming,
        text=node.text,
        message_id=message_id,
        trigger_message_id=incoming.message_id,
        hint="（用户刚才发了这句，紧接着只 @ 了你一下，想让你回应它）",
    )


async def _record_early_direct_image(
    bot: Bot, event: QQMessageEvent, incoming: Incoming
) -> None:
    """早退的 @ 路径（指令/空消息/静默）也要把附带直接图片落库并安排采集。"""
    if not incoming.group_key or not _has_direct_image(incoming):
        return
    try:
        await _record_full_message(bot, event, incoming=incoming)
    except Exception:
        logger.exception("早退路径图片消息落库失败 group=%s", incoming.group_key)


async def _dispatch(bot: Bot, event: QQMessageEvent) -> None:  # noqa: C901
    incoming = qq_from_event(event, reply=QQReply(bot, event))
    config = get_plugin_config(AiChatConfig)
    conv_config = get_conversation_config()
    mention_bot = False
    if incoming.group_key:
        mention_bot = await _observe_conversation(bot, event, incoming)
    carried: Incoming | None = None
    if not incoming.text and not incoming.images:
        if not incoming.group_key or not mention_bot:
            await _record_early_direct_image(bot, event, incoming)
            await bot.send(event, MessageSegment.text("你发了个空消息 我没看懂"))
            return
        # 空 @：多半是在催上一条没被接的话，先把它捞回来
        carried = _carry_last_message(incoming)
        if carried is None:
            await _record_early_direct_image(bot, event, incoming)
            presence.manager.open_window(
                incoming.group_key,
                config=conv_config.presence,
                now=time.monotonic(),
                reason="passive_empty",
            )
            await bot.send(event, MessageSegment.text("在 你说"))
            return

    if incoming.group_key:
        # 登记被动窗口：@ 这一轮按最保守口径记账（假设 4 段已用满）。
        passive_window.register(
            incoming.group_key,
            incoming.reply,
            window_seconds=passive_window.WINDOW_SECONDS,
        )
        # 静默词 / 静默解除：@ 路径不参与 0-1，但要把状态机喂饱。
        decision = presence.manager.observe_passive(
            group_key=incoming.group_key,
            user_key=incoming.user_key,
            text=incoming.text,
            message_id=incoming.message_id,
            config=conv_config.presence,
            now=time.monotonic(),
        )
        if decision.action is presence.Action.MUTE_ACK:
            # 只回执，不再走完整 turn：用户要的是「闭嘴」，不是解释。
            await _record_early_direct_image(bot, event, incoming)
            await incoming.reply.passive(decision.ack or "好")
            return
    turn_incoming = carried or incoming
    try:
        body = await asyncio.wait_for(
            run_turn(turn_incoming, config=config), timeout=120
        )
    except asyncio.TimeoutError:
        logger.exception("QQ turn timeout after 120s")
    except Exception:
        logger.exception("QQ 官方路径处理失败")
        await bot.send(event, MessageSegment.text("我这边卡了一下 稍后再试"))
    else:
        if incoming.group_key:
            now = time.monotonic()
            presence.manager.note_passive(incoming.group_key, now=now)
            presence.manager.open_window(
                incoming.group_key,
                config=conv_config.presence,
                now=now,
            )
            conversation.manager.note_bot(incoming.group_key, body or "", at=now)


async def _record_full_message(  # noqa: C901 -- 落库和图片、摘要调度
    bot: Bot,
    event: QQMessageEvent,
    *,
    incoming: Incoming | None = None,
) -> None:
    """把群内普通消息写入该成员的线程，供群窗口/摘要使用；不触发 AI。

    ``incoming`` 允许调用方传入已构造好的对象：同一条消息既要落库又要判自动
    接话，构造两次纯属浪费。
    """
    author = getattr(event, "author", None)
    if getattr(author, "bot", False) and str(
        getattr(author, "id", None) or getattr(author, "member_openid", "")
    ) == str(bot.self_id):
        return  # 本 Bot 回复由发送路径记录；其他 Bot 也是群聊语境的一部分。
    if incoming is None:
        incoming = qq_from_event(event, reply=QQReply(bot, event))
    if not incoming.text and not incoming.images:
        return
    repo = await get_memory()
    if repo is None or incoming.group_key is None:
        return
    uid = incoming.user_key
    gid = incoming.group_key
    if incoming.display_name:
        try:
            await repo.refresh_member_name(
                group_id=gid,
                user_id=uid,
                card="",
                nickname=incoming.display_name,
                speaker_kind=incoming.speaker_kind,
            )
        except Exception:
            logger.debug("QQ 成员名刷新失败", exc_info=True)
    content = incoming.text
    if incoming.images:
        content += f"\n[图片 x{len(incoming.images)}]"
    thread_id = await repo.ensure_thread("group_member", gid, uid)
    name = incoming.display_name or "群成员"
    message_id = await repo.append(
        thread_id=thread_id,
        group_id=gid,
        sender_id=uid,
        role="user",
        content=content,
        sender_name=name,
        external_id=incoming.message_id,
        speaker_kind=incoming.speaker_kind,
        mentions=list(incoming.mentions) if incoming.mentions is not None else None,
        reply_to=incoming.reply_to,
        observed_at=incoming.observed_at,
        images=[{"type": ref.kind} for ref in incoming.images] or None,
    )
    if not message_id and incoming.message_id:
        try:
            message_id = await repo.message_id_for_external(
                thread_id, incoming.message_id
            )
        except Exception:
            logger.warning("无法回查群消息的数据库 ID", exc_info=True)
            message_id = None
    if _has_direct_image(incoming) and message_id:
        schedule_media(repo, incoming, int(message_id))
    schedule_compress(gid)


if _FULL_GROUP:
    full_matcher = on_message(rule=Rule(_is_full_group), priority=7, block=False)

    @full_matcher.handle()
    async def handle_full_message(bot: Bot, event: QQMessageEvent) -> None:
        config = get_plugin_config(AiChatConfig)
        incoming = qq_from_event(event, reply=QQReply(bot, event))
        await _observe_conversation(bot, event, incoming)
        await _record_full_message(bot, event, incoming=incoming)
        conv_config = get_conversation_config()
        if conv_config.enabled:
            await maybe_autotrigger(
                bot,
                event,
                config=config,
                presence_config=conv_config.presence,
                incoming=incoming,
            )


@command_matcher.handle()
async def handle_cmd(bot: Bot, event: QQMessageEvent, state: T_State) -> None:
    repo = await get_memory()
    reply = QQReply(bot, event)
    # /pc 的消息带配对码和给电脑的话，附了图片也不落库
    if (
        getattr(event, "group_openid", None)
        and parse_command(_plain_text(event))[0] != "pc"
    ):
        incoming = qq_from_event(event, reply=reply)
        await _record_early_direct_image(bot, event, incoming)
    # 不在这里拦截 None：/reboot 不依赖记忆库，仍然可用
    with recording_replies(state.get(_SAMPLE_STATE_KEY)):
        await handle_command(event, reply, repo, bot_id=bot.self_id)


@model_button_matcher.handle()
async def handle_model_button(bot: Bot, event: InteractionCreateEvent) -> None:
    data = event.data.resolved.button_data or ""
    model = data.partition(":")[2]

    if model not in get_registry().names():
        await bot.put_interaction(interaction_id=event.id, code=1)
        await bot.send(event, MessageSegment.text("这个模型不在了"))
        return

    if event.group_openid:
        session_id = f"group_{event.group_openid}"
    elif event.user_openid:
        session_id = f"user_{event.user_openid}"
    else:
        await bot.put_interaction(interaction_id=event.id, code=1)
        await bot.send(event, MessageSegment.text("无法确定当前会话"))
        return

    set_session_model(session_id, model)
    # ACK 结束客户端 loading；面板本身不删，由平台保留
    await bot.put_interaction(interaction_id=event.id, code=0)
    await bot.send(event, MessageSegment.text(f"已切换到 {model}"))


@group_matcher.handle()
async def handle_group_at(bot: Bot, event: QQMessageEvent, state: T_State) -> None:
    with recording_replies(state.get(_SAMPLE_STATE_KEY)):
        await _dispatch(bot, event)


@c2c_matcher.handle()
async def handle_c2c(bot: Bot, event: C2CMessageCreateEvent) -> None:
    await _dispatch(bot, event)
