from pydantic import BaseModel


class AiChatConfig(BaseModel):
    # 继承 pydantic BaseModel：自动类型校验 + 从环境变量读取配置
    # 模型端点与参数统一由 model.yaml 提供（qq_bot/ai/model_registry.py）；
    # 本类只保留与模型无关的运行时配置，密钥经 .env 注入环境变量。

    # ── 记忆设置（窗口/压缩参数见 memory.yaml）──
    max_context_tokens: int = 16384  # 上下文总 token 上限

    # ── 视频处理 ──
    # 默认后台：先 ack，视频分析和回答在 asyncio.Task 里完成，不阻塞主对话。
    video_background_enabled: bool = True

    # ── 动态记忆注入 ──
    memory_injection_enabled: bool = True  # 群聊动态注入总开关
    glossary_enabled: bool = True  # 术语库注入开关

    # ── 管理员（/reboot）──
    # 保持 str：NoneBot/pydantic-settings 会把 list[str] 当 JSON 解析，
    # 逗号分隔的 openid 会在 validator 之前就报 SettingsError。
    admin_openids: str = ""

    # ── 频率控制 ──
    cooldown_seconds: int = 5  # 单用户冷却秒数

    # ── 回复节奏（活人感：像 QQ 连发，而不是一次吐一屏）──
    reply_typing_delay: bool = True  # 分条之间按字数模拟打字停顿
    query_markdown_enabled: bool = True  # 查询/攻略类回答用 Markdown 消息，失败回退文本
    quote_reply_enabled: bool = True  # 允许用 <quote> 标签引用别人的历史消息

    # ── 群聊存在感 / 对话拉起机制 ──
    # 参数已迁到 config/conversation.yaml，总开关在 .env 的
    # AUTO_CONVERSATION_ENABLED；由 qq_bot/chat/conversation_config.py 加载。
