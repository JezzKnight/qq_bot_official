from dataclasses import dataclass
from datetime import datetime


class ModelRequestError(RuntimeError):
    """模型调用失败，供需要上层处理的辅助任务使用。"""


@dataclass
class ImageData:
    data: bytes
    mine_type: str


@dataclass
class ChatMessage:
    role: str
    sender_name: str | None = None
    sender_id: str | None = None
    content: str | None = None
    tool_call_id: str | None = None
    tool_calls: list[dict] | None = None
    external_id: str | None = None  # 平台消息 id，仅用于落库去重
    # DeepSeek 思考模式字段：多轮/工具调用时需原样回传给 API，否则被拒绝
    reasoning_content: str | None = None
    # OpenAI 兼容多模态图片字段（base64 内联，OpenaiCompatClient 转成 vision parts）
    images: list[ImageData] | None = None
    # 媒体 URL（视频/图片）：直接透传给 OpenAI 兼容模型的 image_url.url（不下载）
    media_urls: list[str] | None = None
    speaker_kind: str = "unknown"
    mentions: list[str] | None = None
    reply_to: str | None = None
    observed_at: datetime | None = None
    media_types: list[str] | None = None  # 已入库附件的类型，不含文件内容或下载地址
    media_notes: list[dict] | None = None  # 关联的视觉理解结果


@dataclass
class ChatResponse:
    content: str | None = None  # 有工具调用时可能为空
    model: str | None = None
    finish_reason: str | None = None
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cached_tokens: int = 0  # 输入缓存命中 token
    tool_calls: list[dict] | None = None
    reasoning_content: str | None = None  # DeepSeek 思考模式的推理内容
    # 请求失败时只设置 error，避免调用者把故障描述当作模型正文。
    error: str | None = None
