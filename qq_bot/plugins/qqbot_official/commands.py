"""QQ 官方平台的指令处理（help / reset / usage / model / whoami / reboot / balance）"""

from __future__ import annotations

import asyncio
import logging
import os
from datetime import datetime
from typing import TYPE_CHECKING, Any, cast
from zoneinfo import ZoneInfo

import httpx
from nonebot import get_plugin_config
from nonebot.adapters.qq.exception import ActionFailed, AuditException

from qq_bot.ai.model_registry import get_registry
from qq_bot.chat.commands import parse_command
from qq_bot.chat.usage import format_usage, memory_stats_line
from qq_bot.pc.binding import Identity
from qq_bot.pc.runtime import pc_runtime
from qq_bot.pc.service import PcRequest
from qq_bot.platform.qqbot.incoming import from_event as qq_from_event
from qq_bot.platform.qqbot.sampling import skip_sampling
from qq_bot.services.client_factory import default_model_name
from qq_bot.services.config import AiChatConfig
from qq_bot.services.session_store import get_session_model, set_session_model

if TYPE_CHECKING:
    from qq_bot.pc.service import PcReply
    from qq_bot.platform.ports import ReplyTarget
    from qq_bot.platform.qqbot.reply import QQReply

logger = logging.getLogger(__name__)

HELP_TEXT = """能用这些指令
/help 显示本帮助
/reset 清除你自己的对话记忆
/reset all 清空本群摘要和所有成员的记忆（仅管理员）
/usage 查看今日 token 用量
/balance 查看 DeepSeek 余额
/model [模型名] 查看或切换模型
/whoami 查看机器人记录的你的信息
/pc 操作自己绑定的电脑（/pc ai <一句话> 让电脑上的 AI 操作）
/reboot 重启机器人（仅管理员）"""

DEEPSEEK_BALANCE_URL = "https://api.deepseek.com/user/balance"
BALANCE_TIMEOUT = 10.0
# 已下线的群摘要清理参数：必须显式拒绝，不能落回个人 /reset 误清个人记忆
_RETIRED_GROUP_RESET_MODES = frozenset({"group", "群", "群摘要"})


async def handle_command(
    event: Any, reply: QQReply, repo: Any, *, bot_id: str = ""
) -> None:
    """解析并执行指令；未知指令给友好提示。"""
    try:
        text = event.get_message().extract_plain_text()
    except ValueError:
        text = ""
    name, args = parse_command(text)

    if name in ("", "help"):
        await reply.passive(HELP_TEXT)
    elif name in ("reset", "clear", "重置对话", "清除记忆"):
        await _reset(event, reply, repo, args)
    elif name in ("usage", "用量", "今日用量", "今日token"):
        await _usage(reply, repo)
    elif name in ("balance", "余额"):
        await _balance(reply)
    elif name in ("model", "模型", "切换模型"):
        await _model(event, reply, args)
    elif name in ("whoami", "我是谁"):
        await _whoami(event, reply, repo)
    elif name in ("reboot", "重启", "重启服务"):
        await _reboot(event, reply)
    elif name == "pc":
        await _pc(event, reply, args, bot_id)
    else:
        await reply.passive(f"没有 /{name} 这个指令 发 /help 看看")


def _admin_openids() -> set[str]:
    config = get_plugin_config(AiChatConfig)
    return {x.strip() for x in config.admin_openids.split(",") if x.strip()}


async def _reset(event: Any, reply: QQReply, repo: Any, args: str = "") -> None:
    mode = args.strip().lower()
    if mode in _RETIRED_GROUP_RESET_MODES:
        await reply.passive(
            "/reset group 已下线，不再支持单独清理群摘要。"
            "个人记忆请直接发 /reset（不带参数）。"
        )
        return

    if repo is None:
        await reply.passive("记忆库暂时不可用 稍后再试")
        return
    incoming = qq_from_event(event, reply=reply)
    uid = incoming.user_key
    gid = incoming.group_key

    if mode in ("all", "全部"):
        if gid is None:
            await reply.passive("这个操作只能在群聊里用")
            return
        if uid not in _admin_openids():
            await reply.passive("你没有权限执行此操作")
            return
        deleted_summary = await repo.clear_group_summaries(gid)
        threads, messages = await repo.clear_group_threads(gid)
        memories = await repo.clear_group_memories(gid)
        text = (
            f"已清空本群摘要（{deleted_summary} 条）"
            f"和所有成员的对话记忆（{threads} 个线程 / {messages} 条消息）"
        )
        if memories:
            text += f"，群公共记忆 {memories} 条"
        await reply.passive(text)
        return

    thread_id = await repo.ensure_thread(
        "group_member" if gid is not None else "private", gid, uid
    )
    deleted = await repo.clear_thread(thread_id)
    await reply.passive(f"已清除你的对话记忆（{deleted} 条） 其他人不受影响")


async def _pc(event: Any, reply: QQReply, args: str, bot_id: str) -> None:
    """电脑操作指令；逻辑在 ``qq_bot.pc.service``。"""
    # /pc 的回复不进 @ 回放样本
    with skip_sampling():
        await _pc_reply(event, reply, args, bot_id)


async def _pc_reply(event: Any, reply: QQReply, args: str, bot_id: str) -> None:
    incoming = qq_from_event(event, reply=cast("ReplyTarget", reply))
    result = await pc_runtime.handle(
        PcRequest(
            identity=Identity(bot_id, incoming.group_key or "", incoming.user_key),
            message_id=incoming.message_id,
            args=args,
        )
    )
    if result.image is not None:
        await _send_screenshot(reply, result)
        return
    if not result.text:
        return
    try:
        await reply.passive(result.full_text)
    except ActionFailed as error:
        if not result.earlier:
            raise
        # 带出的旧结果可能让整条被拒（如内容违规）：丢掉它，保住本次回复。
        # 超时和网络错误不走这里，旧结果留到下次
        logger.warning("带未送达结果的回复被拒 code=%s，只发正文", error.code)
        await reply.passive(result.text)
    await pc_runtime.confirm(result)


async def _send_screenshot(reply: QQReply, result: PcReply) -> None:
    """发截图。违规时 ``image()`` 自己提示过了；其他失败告诉用户一句。"""
    if result.image is None:
        return
    try:
        # 被动回复触发它的那条消息；发不出去也不改走主动
        await reply.image(result.image, "screenshot.jpg", passive=True)
    except AuditException:
        return  # 进审核了，算发出
    except asyncio.TimeoutError:
        # 超时不等于没发出：图可能已经送达，只能告诉用户
        logger.warning("截图发送超时")
        await reply.passive("发送超时 可能已发出")
    except Exception as error:  # noqa: BLE001
        # 只记类型：异常文字可能带请求内容
        logger.warning("截图发送失败: %s", type(error).__name__)
        await reply.passive("截图发送失败 稍后再试")


async def _balance(reply: QQReply) -> None:
    """查询 DeepSeek 官方余额（群聊/私聊所有人可用，不依赖记忆库）。"""
    body = await fetch_deepseek_balance()
    await reply.passive(body)


async def fetch_deepseek_balance() -> str:
    """调用官方余额接口并格式化为中文文本；失败时返回安全提示，不泄露密钥或原始响应。"""
    api_key = (os.getenv("DEEPSEEK_API_KEY") or "").strip()
    if not api_key:
        return "未配置 DEEPSEEK_API_KEY，暂时无法查询余额"
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Accept": "application/json",
    }
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(BALANCE_TIMEOUT)) as client:
            response = await client.get(DEEPSEEK_BALANCE_URL, headers=headers)
    except httpx.TimeoutException:
        logger.warning("DeepSeek 余额查询超时")
        return "查询 DeepSeek 余额超时，请稍后再试"
    except httpx.HTTPError as exc:
        logger.warning("DeepSeek 余额查询网络错误 error=%s", type(exc).__name__)
        return "查询 DeepSeek 余额失败（网络异常），请稍后再试"

    return _render_balance_response(response)


def _render_balance_response(response: httpx.Response) -> str:
    if response.status_code != httpx.codes.OK:
        logger.warning("DeepSeek 余额查询 HTTP %s", response.status_code)
        return f"查询 DeepSeek 余额失败（HTTP {response.status_code}），请稍后再试"
    try:
        data = response.json()
    except ValueError:
        logger.warning("DeepSeek 余额接口返回非 JSON")
        return "查询 DeepSeek 余额失败（返回格式异常），请稍后再试"
    lines = format_balance(data)
    if lines is None:
        logger.warning("DeepSeek 余额接口返回内容不符合预期")
        return "查询 DeepSeek 余额失败（返回格式异常），请稍后再试"
    return "\n".join(lines)


def format_balance(data: Any) -> list[str] | None:
    """把官方 /user/balance 响应格式化成中文行；结构不合法或为空时返回 None。"""
    if not isinstance(data, dict):
        return None
    is_available = data.get("is_available")
    if not isinstance(is_available, bool):
        return None
    infos = data.get("balance_infos")
    if not isinstance(infos, list) or not infos:
        return None

    header = [
        "DeepSeek 账户余额",
        "当前状态：" + ("可用" if is_available else "不可用"),
    ]
    infos_lines: list[str] = []
    for info in infos:
        if not isinstance(info, dict):
            logger.warning("DeepSeek 余额条目不是对象，已跳过")
            continue
        currency = info.get("currency")
        total = _plain_balance(info.get("total_balance"))
        granted = _plain_balance(info.get("granted_balance"))
        topped_up = _plain_balance(info.get("topped_up_balance"))
        if (
            not isinstance(currency, str)
            or not currency.strip()
            or total is None
            or granted is None
            or topped_up is None
        ):
            logger.warning("DeepSeek 余额条目字段不完整，已跳过")
            continue
        code = currency.strip()
        infos_lines.extend(
            [
                f"{code} 余额",
                f"  总额：{total}",
                f"  赠送余额：{granted}",
                f"  充值余额：{topped_up}",
            ]
        )
    if not infos_lines:
        return None
    return header + infos_lines


def _plain_balance(value: Any) -> str | None:
    """只接受非空字符串，原样保留小数位（官方字段为 decimal string）。"""
    if not isinstance(value, str):
        return None
    text = value.strip()
    return text or None


async def _usage(reply: QQReply, repo: Any) -> None:
    if repo is None:
        await reply.passive("记忆库暂时不可用 稍后再试")
        return
    today = datetime.now(ZoneInfo("Asia/Shanghai")).strftime("%Y-%m-%d")
    summary = await repo.usage_summary(today)
    lines = format_usage(summary, today, today)
    memory_line = await memory_stats_line(repo)
    if memory_line:
        lines.extend(["", memory_line])
    await reply.passive("\n".join(lines))


async def _model(event: Any, reply: QQReply, arg: str) -> None:
    incoming = qq_from_event(event, reply=reply)
    uid = incoming.user_key
    gid = incoming.group_key
    session_id = f"group_{gid}" if gid is not None else f"user_{uid}"
    names = get_registry().names()
    arg = arg.strip()

    if arg in ("", "list"):
        current = get_session_model(session_id, default_model_name())
        lines = ["可用模型："]
        lines.extend(f"  {name}{' ←当前' if name == current else ''}" for name in names)
        lines.append("输入 /model <模型名> 切换")
        await reply.passive("\n".join(lines))
        return

    if arg not in names:
        await reply.passive(f"没有这个模型。可选：{', '.join(names)}")
        return

    registry = get_registry()
    spec = registry.get(arg)
    if spec is not None and not registry.is_configured(arg):
        await reply.passive(f"{arg} 的密钥 {spec.api_key_env} 没配置，先用别的模型")
        return

    set_session_model(session_id, arg)
    await reply.passive(f"已切换到 {arg}")


async def _reboot(event: Any, reply: QQReply) -> None:
    incoming = qq_from_event(event, reply=reply)
    admins = _admin_openids()
    if not admins:
        await reply.passive("未配置 ADMIN_OPENIDS，无法执行重启")
        return
    if incoming.user_key not in admins:
        await reply.passive("你没有权限执行此操作")
        return
    await reply.passive("正在重启...")
    await asyncio.sleep(0.5)
    os._exit(0)


async def _whoami(event: Any, reply: QQReply, repo: Any) -> None:
    """展示机器人当前掌握的本人信息（openid 只显示尾号）。"""
    if repo is None:
        await reply.passive("记忆库暂时不可用 稍后再试")
        return
    incoming = qq_from_event(event, reply=reply)
    uid = incoming.user_key
    gid = incoming.group_key
    preferred = await repo.preferred_name(uid)
    names = await repo.list_names(gid)
    mine = [n["name"] for n in names if n["user_id"] == uid]
    lines = [
        f"openid 尾号: {incoming.user_key[-8:]}",
        f"内部 id: {uid}",
        f"显示名: {incoming.display_name or '未知'}",
        f"期望称呼: {preferred or '未设置'}",
        f"已知别名: {', '.join(mine) or '无'}",
    ]
    await reply.passive("\n".join(lines))
