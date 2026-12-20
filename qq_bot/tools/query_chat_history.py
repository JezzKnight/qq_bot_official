"""按日期查询对话历史的 AI 工具

供定时任务 Agent 和正常对话使用：
  - "帮我回顾一下昨天群里聊了什么"
  - "总结上周三的讨论内容"
  - 定时任务：每天 8 点自动总结前一天的群聊
"""
from datetime import datetime, timedelta

from ..services.memory_writing import get_memory
from .context import current_scope
from .registry import register_tool


def _resolve_date(date_input: str) -> str | None:
    """将 AI 传入的日期字符串解析为标准 ISO 日期 "2026-07-03"

    支持的格式：
      - "2026-07-03"        → 直接返回
      - "today" / "今天"     → 今天
      - "yesterday" / "昨天" → 昨天
      - "3 days ago"         → 3 天前
    """
    date_input = date_input.strip()

    # 已经是 ISO 格式
    try:
        datetime.strptime(date_input, "%Y-%m-%d")
        return date_input
    except ValueError:
        pass

    now = datetime.now()
    mapping = {
        "today": now,
        "今天": now,
        "yesterday": now - timedelta(days=1),
        "昨天": now - timedelta(days=1),
    }
    if date_input in mapping:
        return mapping[date_input].strftime("%Y-%m-%d")

    # 尝试 "N days ago"
    for prefix in ("days ago", "天前"):
        if prefix in date_input:
            try:
                n = int(date_input.replace(prefix, "").strip())
                return (now - timedelta(days=n)).strftime("%Y-%m-%d")
            except ValueError:
                pass

    return None


def _bounded(text: object, limit: int) -> str:
    value = str(text or "").strip()
    if len(value) > limit:
        return value[:limit] + "…"
    return value


def _format_media_notes(notes: list[dict]) -> str:
    """把附件视觉说明压缩成简短文本；未完成/失败状态明确标注。"""
    parts: list[str] = []
    for note in notes:
        status = note.get("analysis_status")
        if status == "completed":
            pieces: list[str] = []
            visual = _bounded(note.get("visual_summary"), 120)
            if visual:
                pieces.append(visual)
            uses = [
                _bounded(use, 30)
                for use in note.get("possible_uses") or []
                if str(use).strip()
            ][:3]
            if uses:
                pieces.append("可能用途：" + "、".join(uses))
            ocr = _bounded(note.get("ocr"), 80)
            if ocr:
                pieces.append("图中文字：" + ocr)
            parts.append("；".join(pieces) if pieces else "已完成识别")
        elif status == "failed":
            parts.append("识别失败")
        else:
            parts.append("识别中")
    return " ".join(parts)


def _format_messages(rows: list[dict], date_str: str) -> str:
    """将数据库行格式化为 AI 易读的文本"""
    if not rows:
        return f"📭 {date_str} 没有对话记录。"

    lines = [f"📅 {date_str} 对话记录（共 {len(rows)} 条）：\n"]
    for r in rows:
        time_part = r.get("created_at", "")[-8:]  # 截取 HH:MM:SS
        # 只保留前 5 位 HH:MM
        time_part = time_part[:5] if len(time_part) >= 5 else time_part
        name = r.get("sender_name", "")
        role = r["role"]
        content = r.get("content") or ""

        # 截断过长内容，避免上下文爆炸
        if len(content) > 500:
            content = content[:500] + "..."

        media = _format_media_notes(r.get("media_notes") or [])
        tail = f" [图片: {media}]" if media else ""

        if role == "user":
            label = name or "用户"
            lines.append(f"[{time_part}] {label}: {content}{tail}")
        elif role == "assistant":
            lines.append(f"[{time_part}] assistant: {content}{tail}")
        elif role == "tool":
            lines.append(f"[{time_part}] [工具返回]: {content}{tail}")
        elif role == "system":
            continue  # system prompt 不展示

    return "\n".join(lines)


@register_tool(
    name="query_chat_history",
    description=(
        "查询指定日期的群聊或私聊对话记录。\n\n"
        "使用场景：\n"
        "- 用户要求回顾某天的聊天内容（'昨天大家聊了什么'）\n"
        "- 需要总结过去某天的讨论话题\n"
        "- 当前上下文缺失，需要查历史补全\n\n"
        "只用于历史记录；当前消息、实时信息不要查这个工具。\n\n"
        "date 支持：'2026-07-03'、'today'、'yesterday'、'昨天'、'3 days ago'"
    ),
    parameters={
        "type": "object",
        "properties": {
            "date": {
                "type": "string",
                "description": (
                    "查询日期。支持格式：\n"
                    "- 绝对日期: '2026-07-03'\n"
                    "- 相对日期: 'today', 'yesterday', '昨天', '3 days ago'\n"
                    "参考当前时间: " + datetime.now().strftime("%Y-%m-%d %H:%M")
                ),
            },
            "limit": {
                "type": "integer",
                "description": "最多返回多少条消息，默认 200。群聊活跃时适当增大。",
            },
        },
        "required": ["date"],
    },
)
async def query_chat_history(date: str, limit: int = 200) -> str:
    """按日期查询当前会话的对话记录"""
    # 1. 解析日期
    date_str = _resolve_date(date)
    if date_str is None:
        return f"❌ 无法解析日期: '{date}'。请使用 ISO 格式如 '2026-07-03'。"

    # 2. 从上下文获取当前会话 ID
    scope = current_scope.get()
    if scope is None:
        return "❌ 无法确定当前会话上下文。"

    parts = scope.split("/")

    # 3. 查询 PG（群聊按群维度、私聊按线程维度）
    try:
        memory = await get_memory()
        if memory is None:
            return "❌ 记忆库暂时不可用"
        if parts[0] == "groups":
            rows = await memory.messages_by_date(
                group_id=parts[1], date_str=date_str, limit=limit
            )
        else:
            thread_id = await memory.ensure_thread("private", None, parts[1])
            rows = await memory.messages_by_date(
                thread_id=thread_id, date_str=date_str, limit=limit
            )
    except Exception as e:
        return f"❌ 查询失败: {e}"

    # 4. 格式化返回
    return _format_messages(rows, date_str)
