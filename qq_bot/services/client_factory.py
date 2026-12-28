"""客户端工厂 → 模型网关的薄适配器。

主对话模型端点与参数来自 ``model.yaml``（见 qq_bot/ai/model_registry.py），
群聊感知和视觉理解分别使用 PERCEPTION_*、VISION_* / STICKER_VISION_*，均从环境变量读取。
调用方拿到的仍是带 ``.chat()`` 的 OpenAI 兼容客户端，签名与旧版一致。
"""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

from qq_bot.ai.model_gateway import ModelGateway
from qq_bot.ai.model_registry import ModelParams, get_registry

if TYPE_CHECKING:
    from qq_bot.ai.openai_client import OpenaiCompatClient

# 全局网关：按端点、密钥、超时及协议能力维护连接池
_EMPTY_REGISTRY_MSG = "model.yaml 未配置任何可用模型"
_gateway = ModelGateway()

# 视觉理解独立配置（不读取 model.yaml）。VISION_* 用于回复时识图与视频；
# STICKER_VISION_* 只用于后台群图片采集，三项全空时沿用 VISION_*
_VISION_PREFIX = "VISION"
_STICKER_VISION_PREFIX = "STICKER_VISION"
_VISION_KEYS = ("BASE_URL", "API_KEY", "MODEL")
_VISION_TIMEOUT = 180.0
_VISION_CONNECT_TIMEOUT = 10.0


# ── 配置读取（统一走 model.yaml）────────────────────────────────


def default_model_name() -> str:
    """默认对话模型名（model.yaml 的 default_model）。"""
    return get_registry().default_model_name


def get_model_params(model: str) -> ModelParams:
    """取该模型的有效参数（已合并 defaults）。"""
    return get_registry().params_for(model)


def api_model_name(model: str) -> str:
    """展示名 → 真正发给平台 API 的 model 字段（model.yaml 的 api_model）。"""
    return get_registry().api_name(model)


# ── 客户端获取 ───────────────────────────────────────────────


def _env_values(prefix: str) -> dict[str, str]:
    return {
        name: (os.getenv(name, "") or "").strip()
        for name in (f"{prefix}_{key}" for key in _VISION_KEYS)
    }


def _sticker_vision_prefix() -> str:
    """STICKER_VISION_* 填了任意一项就只用它，不与 VISION_* 混用。"""
    own = any(_env_values(_STICKER_VISION_PREFIX).values())
    return _STICKER_VISION_PREFIX if own else _VISION_PREFIX


def vision_configured() -> bool:
    """视觉模型三个环境变量是否都已填写（独立于主对话模型）。"""
    return all(_env_values(_VISION_PREFIX).values())


def sticker_vision_configured() -> bool:
    """后台图片采集实际使用的那套视觉配置是否已填全。"""
    return all(_env_values(_sticker_vision_prefix()).values())


def sticker_vision_config_error() -> str | None:
    """后台图片采集视觉配置的问题说明（不含密钥）；可用时返回 None。"""
    try:
        _vision_env(_sticker_vision_prefix())
    except RuntimeError as exc:
        return str(exc)
    return None


def _vision_env(prefix: str) -> tuple[str, str, str]:
    """读取并校验一套视觉模型配置；缺失时抛清晰错误，不回退默认模型。"""
    values = _env_values(prefix)
    base_url_env, api_key_env, model_env = values
    missing = [name for name, value in values.items() if not value]
    if missing:
        msg = (
            "视觉模型未配置，缺少环境变量: "
            + ", ".join(missing)
            + f"（需同时配置 {' / '.join(values)}，不会回退主对话模型）"
        )
        raise RuntimeError(msg)
    base_url = values[base_url_env].rstrip("/")
    if base_url.endswith("/chat/completions"):
        msg = (
            f"{base_url_env} 不要包含 /chat/completions，"
            "只填到 OpenAI 兼容根路径（如 https://opencode.ai/inference/go/openai/v1）"
        )
        raise RuntimeError(msg)
    if not base_url.startswith(("http://", "https://")):
        msg = f"{base_url_env} 必须是 http(s) 地址: {base_url!r}"
        raise RuntimeError(msg)
    return base_url, values[api_key_env], values[model_env]


async def get_perception_client() -> tuple[OpenaiCompatClient, str] | None:
    """群聊感知使用独立端点和 API 模型 ID；缺任一项时仅走规则与兜底。"""
    base_url = os.getenv("PERCEPTION_BASE_URL", "").strip().rstrip("/")
    api_key = os.getenv("PERCEPTION_API_KEY", "").strip()
    model = os.getenv("PERCEPTION_MODEL", "").strip()
    if not (base_url and api_key and model):
        return None
    if not base_url.startswith(("http://", "https://")) or base_url.endswith(
        "/chat/completions"
    ):
        msg = "PERCEPTION_BASE_URL 应填 http(s) 根路径，去掉 /chat/completions"
        raise RuntimeError(msg)
    client = _gateway.get_client(base_url, api_key, default_model=model)
    return client, model


def _vision_client(prefix: str) -> tuple[OpenaiCompatClient, str]:
    base_url, api_key, model = _vision_env(prefix)
    client = _gateway.get_client(
        base_url,
        api_key,
        default_model=model,
        timeout=_VISION_TIMEOUT,
        connect_timeout=_VISION_CONNECT_TIMEOUT,
    )
    return client, model


async def get_vision_client() -> tuple[OpenaiCompatClient, str]:
    """取回复时识图和视频理解用的客户端与实际 API model ID。

    与主对话模型完全独立：三个环境变量缺一即报错，不回退默认模型。
    OpenCode Go 端点会自动带上既有的 x-opencode-session 会话头。
    """
    return _vision_client(_VISION_PREFIX)


async def get_sticker_vision_client() -> tuple[OpenaiCompatClient, str]:
    """取后台群图片采集用的客户端；STICKER_VISION_* 全空时沿用 VISION_*。"""
    return _vision_client(_sticker_vision_prefix())


async def get_client_for_model(model: str) -> OpenaiCompatClient:
    """按模型名取（复用）OpenAI 兼容客户端；未命中回退默认模型。

    不同模型可能指向不同端点/密钥/超时，因此必须按组合取对应客户端，
    不能用单一全局单例。
    """
    spec = get_registry().resolve(model)
    if spec is None:
        raise RuntimeError(_EMPTY_REGISTRY_MSG)
    params = spec.params
    return _gateway.get_client(
        spec.base_url,
        spec.api_key,
        default_model=spec.provider_model,
        timeout=params.timeout,
        connect_timeout=params.connect_timeout,
        supports_message_name=spec.supports_message_name,
    )


async def close_all() -> None:
    """关闭全部模型连接池（生命周期 shutdown 调用，幂等）。"""
    await _gateway.close_all()
