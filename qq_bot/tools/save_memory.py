# ruff: noqa: E501   # 工具描述含大量中文示例，行宽超过 88 属有意为之
"""长期记忆保存工具：AI 将当前用户/群的稳定信息写入 memories 表（L3）。"""

from qq_bot.memory.naming import normalize
from qq_bot.memory.profiles import memory_category
from qq_bot.services.memory_writing import get_memory

from .context import current_scope, current_source_message_id
from .registry import register_tool


@register_tool(
    name="save_memory",
    description=(
        "将值得长期保留的信息保存为长期记忆（个人记忆或群公共记忆）。\n\n"
        "## 何时调用\n"
        "1. 当前发言人明确告知了新的长期个人事实或偏好（观察得到的交流习惯由群摘要更新画像）\n"
        "2. 用户的偏好发生了变化，需要更新已有记忆\n"
        "3. 对话中出现了值得跨会话保留的稳定信息（人物长期特征、群内梗文化、群约定等）\n\n"
        "## scope 选择（群聊时必判，先定范围再保存）\n"
        "- 影响 bot 在群内对所有成员的行为/回复风格（如回复格式约定、群规、群内通用梗文化）→ scope='group'\n"
        "- 只关于当前发言者本人的身份/喜好/特征 → scope='personal'（默认）\n"
        "- 判断测试：这条信息成立后，bot 是否应对群里其他成员也照样执行？应该→group；仅对该成员本人→personal\n\n"
        "## 内容写作硬性要求（最重要）\n"
        "只保存【稳定、长期不变】的底层信息：\n"
        "- 禁止保存易变信息：QQ号/用户ID、机器人的名字、用户的群名片昵称、当前日期时间、临时状态、一次性事件\n"
        "- 用第三人称客观陈述，脱离本段对话上下文也能独立读懂\n"
        "- 禁止使用『他/她』等无明确指代的代词，禁止『用户说…』『之前…被推翻』这类对话过程描述\n"
        "- 称呼设置不要用本工具，调用 set_my_name；本工具只保存其他长期信息\n\n"
        "## 更新与删除\n"
        "同一事实只用一个 key：修正/补充已有记忆时传相同 key 覆盖；"
        "用户明确表示某条记忆不再适用时，key 传原 key、content 填空字符串删除。\n\n"
        "## 示例\n"
        "✗ 用户ID 12345678   ✗ 群名片叫『问问AI本人』   ✗ 刚才他说了句好可爱\n"
        "✓ 喜欢假小子（长期偏好）   ✓ 有巨物恐惧症（稳定事实）   ✓ 固定每周三打羽毛球（稳定习惯）"
    ),
    parameters={
        "type": "object",
        "properties": {
            "key": {
                "type": "string",
                "description": "唯一标识（短横线连接）。更新已有记忆时使用相同 key，新建时创建新 key。如 'prefers-short-reply'",
            },
            "mem_type": {
                "type": "string",
                "enum": ["fact", "preference", "knowledge", "note"],
                "description": "记忆类型",
            },
            "content": {
                "type": "string",
                "description": "记忆正文（第三人称、稳定客观）。如要删除此记忆，填空字符串。",
            },
            "scope": {
                "type": "string",
                "enum": ["personal", "group"],
                "description": "记忆归属（默认 personal）。"
                "personal=只关于当前发言者本人的事实/偏好，绑定该成员；"
                "group=影响 bot 在群内对所有成员行为的约定（回复格式、群规、群通用梗），绑定整个群。"
                "测试：该信息成立后 bot 是否应对群里其他成员也照样执行？是→group；仅对该成员→personal。",
            },
        },
        "required": ["key", "mem_type", "content"],
    },
)
async def save_memory(
    key: str, mem_type: str, content: str, scope: str = "personal"
) -> str:
    """储存长期记忆（scope 字符串 → (user, uid) / (group, gid) 的映射集中在这里）"""
    raw = current_scope.get() or ""
    parts = raw.split("/")
    if raw.startswith("groups/") and scope == "group":
        scope_kind, scope_id = "group", parts[1]
    elif raw.startswith("groups/"):
        scope_kind, scope_id = "user", parts[2]
    elif raw.startswith("private/"):
        scope_kind, scope_id = "user", parts[1]
    else:
        return "无法确定当前会话，未保存"

    repo = await get_memory()
    if repo is None:
        return "记忆库暂时不可用，未保存"

    clean_key = normalize(key).replace(" ", "-") or "未命名"
    source_id = current_source_message_id.get()
    action = "missing_source"
    if scope_kind == "user" and source_id is not None:
        action = await repo.save_explicit_profile(
            user_id=scope_id,
            group_id=parts[1] if raw.startswith("groups/") else None,
            key=clean_key,
            category=memory_category(clean_key, content, mem_type),
            value=content,
            source_message_id=source_id,
        )
    # 兼容旧记忆及无法关联原始消息的调用者，撤回时同步删除同键旧记忆。
    if action in {"missing_source", "missing", "deleted"}:
        legacy_action = await repo.upsert_memory(
            scope_kind=scope_kind,
            scope_id=scope_id,
            key=clean_key,
            content=content,
            mem_type=mem_type,
            source_message_id=source_id,
        )
        if action != "deleted":
            action = legacy_action
    labels = {
        "created": "已新增记忆",
        "updated": "已更新记忆",
        "deleted": "已删除记忆",
        "missing": "记忆不存在",
        "unchanged": "画像未重复登记",
    }
    return f"{labels[action]}：{clean_key}"
