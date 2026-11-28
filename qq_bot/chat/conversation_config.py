"""对话拉起机制配置：读 ``config/conversation.yaml``。

总开关放在 ``.env`` 的 ``AUTO_CONVERSATION_ENABLED``：

- ``true``：抽奖接话、关键词、复读机、回钩等自动接话机制全部生效；
- ``false``：只保留 @bot（及私聊）触发对话，自动接话全部关闭。

其余参数（概率、窗口、冷却、静默词、复读、关键词、参与策略、judge、
会话图）都在 yaml 里，改完重启进程生效。
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from qq_bot.chat.presence import PresenceConfig

_REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CONFIG_FILE = Path("config") / "conversation.yaml"
ENV_CONFIG_PATH = "CONVERSATION_CONFIG"
ENV_ENABLED = "AUTO_CONVERSATION_ENABLED"

_TRUE = frozenset({"1", "true", "yes", "on"})
_FALSE = frozenset({"0", "false", "no", "off"})

logger = logging.getLogger(__name__)


class ConversationConfigError(Exception):
    """conversation.yaml 缺失或格式非法。"""


@dataclass(frozen=True)
class ConversationConfig:
    """对话机制配置；``presence.enabled`` 就是 ``AUTO_CONVERSATION_ENABLED``。"""

    presence: PresenceConfig = field(default_factory=PresenceConfig)
    graph_enabled: bool = True

    @property
    def enabled(self) -> bool:
        return self.presence.enabled


def _env_enabled() -> bool:
    raw = os.getenv(ENV_ENABLED, "").strip().lower()
    if not raw:
        return True
    if raw in _TRUE:
        return True
    if raw in _FALSE:
        return False
    msg = f"{ENV_ENABLED} 必须是布尔值（true/false）: {raw!r}"
    raise ConversationConfigError(msg)


def _resolve_path(path: str | Path | None) -> Path:
    raw = str(path or os.getenv(ENV_CONFIG_PATH, DEFAULT_CONFIG_FILE)).strip()
    candidate = Path(raw).expanduser()
    return candidate if candidate.is_absolute() else _REPO_ROOT / candidate


def _section(data: dict[str, Any], key: str) -> dict[str, Any]:
    value = data.get(key) or {}
    if not isinstance(value, dict):
        msg = f"config/conversation.yaml 的 {key} 必须是映射（mapping）"
        raise ConversationConfigError(msg)
    return value


def _as_int(section: dict[str, Any], key: str, default: int) -> int:
    value = section.get(key, default)
    try:
        return int(value)
    except (TypeError, ValueError) as exc:
        msg = f"config/conversation.yaml 的 {key} 必须是整数: {value!r}"
        raise ConversationConfigError(msg) from exc


def _as_float(section: dict[str, Any], key: str, default: float) -> float:
    value = section.get(key, default)
    try:
        return float(value)
    except (TypeError, ValueError) as exc:
        msg = f"config/conversation.yaml 的 {key} 必须是数字: {value!r}"
        raise ConversationConfigError(msg) from exc


def _as_bool(section: dict[str, Any], key: str, *, default: bool) -> bool:
    value = section.get(key, default)
    if isinstance(value, bool):
        return value
    raw = str(value).strip().lower()
    if raw in _TRUE:
        return True
    if raw in _FALSE:
        return False
    msg = f"config/conversation.yaml 的 {key} 必须是布尔值: {value!r}"
    raise ConversationConfigError(msg)


def _as_str(section: dict[str, Any], key: str, default: str) -> str:
    value = section.get(key, default)
    if not isinstance(value, str):
        msg = f"config/conversation.yaml 的 {key} 必须是字符串: {value!r}"
        raise ConversationConfigError(msg)
    return value.strip() or default


def _as_words(
    section: dict[str, Any], key: str, default: tuple[str, ...]
) -> tuple[str, ...]:
    value = section.get(key, list(default))
    if isinstance(value, str):
        items: list[Any] = value.split(",")
    elif isinstance(value, list | tuple):
        items = list(value)
    else:
        msg = f"config/conversation.yaml 的 {key} 必须是列表或逗号分隔的字符串"
        raise ConversationConfigError(msg)
    return tuple(str(item).strip() for item in items if str(item).strip())


def _build_presence(data: dict[str, Any], *, enabled: bool) -> PresenceConfig:
    base = PresenceConfig()
    presence = _section(data, "presence")
    repeat = _section(data, "repeat")
    keyword = _section(data, "keyword")
    policy = _section(data, "policy")
    judge = _section(data, "judge")
    return PresenceConfig(
        enabled=enabled,
        rate=_as_float(presence, "rate", base.rate),
        window_sec=_as_float(presence, "window_sec", base.window_sec),
        rate_in_window=_as_float(presence, "rate_in_window", base.rate_in_window),
        active_grace_sec=_as_float(presence, "active_grace_sec", base.active_grace_sec),
        debounce_sec=_as_float(presence, "debounce_sec", base.debounce_sec),
        reply_cooldown_sec=_as_float(
            presence, "reply_cooldown_sec", base.reply_cooldown_sec
        ),
        wake_cooldown_sec=_as_float(
            presence, "wake_cooldown_sec", base.wake_cooldown_sec
        ),
        daily_active=_as_int(presence, "daily_active", base.daily_active),
        mute_sec=_as_float(presence, "mute_sec", base.mute_sec),
        mute_words=_as_words(presence, "mute_words", base.mute_words),
        mute_ack=_as_str(presence, "mute_ack", base.mute_ack),
        ignore_openids=frozenset(
            _as_words(presence, "ignore_openids", tuple(base.ignore_openids))
        ),
        image_rate_mult=_as_float(presence, "image_rate_mult", base.image_rate_mult),
        repeat_enabled=_as_bool(repeat, "enabled", default=base.repeat_enabled),
        repeat_min_users=_as_int(repeat, "min_users", base.repeat_min_users),
        repeat_window_sec=_as_float(repeat, "window_sec", base.repeat_window_sec),
        repeat_max_chars=_as_int(repeat, "max_chars", base.repeat_max_chars),
        keywords=_as_words(keyword, "words", base.keywords),
        keyword_cooldown_sec=_as_float(
            keyword, "cooldown_sec", base.keyword_cooldown_sec
        ),
        keyword_user_cooldown_sec=_as_float(
            keyword, "user_cooldown_sec", base.keyword_user_cooldown_sec
        ),
        keyword_window_sec=_as_float(keyword, "window_sec", base.keyword_window_sec),
        hook_sec=_as_float(keyword, "hook_sec", base.hook_sec),
        hook_rate=_as_float(keyword, "hook_rate", base.hook_rate),
        keyword_homonym_mode=_as_str(
            keyword, "homonym_mode", base.keyword_homonym_mode
        ),
        keyword_context_messages=_as_int(
            keyword, "context_messages", base.keyword_context_messages
        ),
        keyword_fallback=_as_str(keyword, "fallback", base.keyword_fallback),
        policy_enabled=_as_bool(policy, "enabled", default=base.policy_enabled),
        policy_force_score=_as_float(policy, "force_score", base.policy_force_score),
        judge_enabled=_as_bool(judge, "enabled", default=base.judge_enabled),
        judge_timeout_sec=_as_float(judge, "timeout_sec", base.judge_timeout_sec),
        judge_context_messages=_as_int(
            judge, "context_messages", base.judge_context_messages
        ),
        pass_limit=_as_int(judge, "pass_limit", base.pass_limit),
    )


def load_conversation_config(path: str | Path | None = None) -> ConversationConfig:
    """读取 conversation.yaml；文件缺失时返回默认参数（开关仍读环境变量）。"""
    cfg_path = _resolve_path(path)
    enabled = _env_enabled()
    if not cfg_path.is_file():
        return ConversationConfig(presence=PresenceConfig(enabled=enabled))
    try:
        data = yaml.safe_load(cfg_path.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as exc:
        msg = f"config/conversation.yaml 解析失败: {exc}"
        raise ConversationConfigError(msg) from exc
    if not isinstance(data, dict):
        msg = "config/conversation.yaml 顶层必须是映射（mapping）"
        raise ConversationConfigError(msg)
    graph = _section(data, "graph")
    return ConversationConfig(
        presence=_build_presence(data, enabled=enabled),
        graph_enabled=_as_bool(graph, "enabled", default=True),
    )


class _State:
    config: ConversationConfig | None = None


_state = _State()


def get_conversation_config() -> ConversationConfig:
    if _state.config is None:
        try:
            _state.config = load_conversation_config()
        except ConversationConfigError:
            logger.exception("config/conversation.yaml 加载失败，退回默认参数")
            _state.config = ConversationConfig(
                presence=PresenceConfig(enabled=_env_enabled())
            )
    return _state.config


def reload_conversation_config(
    path: str | Path | None = None,
) -> ConversationConfig:
    _state.config = load_conversation_config(path)
    return _state.config
