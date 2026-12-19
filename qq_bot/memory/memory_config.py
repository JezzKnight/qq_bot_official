"""记忆子系统配置：读 ``config/memory.yaml``（与 config/model.yaml 同款模式）。

数据库连接来自环境变量 ``DATABASE_URL``（一行连接串，见 .env）；
user/password/host/port/db 由 ``qq_bot/memory/dsn.py`` 自动解析。
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from qq_bot.memory.dsn import database_url

_REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CONFIG_FILE = Path("config") / "memory.yaml"
ENV_CONFIG_PATH = "MEMORY_CONFIG"

_BACKENDS = frozenset({"postgres", "sqlite"})


class MemoryConfigError(Exception):
    """memory.yaml 缺失或格式非法。"""


@dataclass(frozen=True)
class ShortTermConfig:
    conversation_window: int = 30  # 群聊：跨线程的最近 N 条
    thread_window: int = 12  # 私聊：个人线程最近 N 条


@dataclass(frozen=True)
class CompressionConfig:
    trigger_turns: int = 30
    model: str = "deepseek-v41-flash"
    full_rebuild_every: int = 10


@dataclass(frozen=True)
class RetentionConfig:
    raw_days: int = 30
    summary_days: int = 365
    memory_stale_days: int = 180


@dataclass(frozen=True)
class ProfileConfig:
    observation_min_messages: int = 3
    observation_min_batches: int = 2
    observation_min_days: int = 2
    observed_deprioritize_days: int = 90
    observed_stale_days: int = 180
    injection_max_tokens: int = 1000
    current_communication_limit: int = 6
    current_topic_limit: int = 4
    mentioned_limit: int = 3
    summary_profile_limit: int = 14


@dataclass(frozen=True)
class MemoryConfig:
    backend: str = "postgres"
    short_term: ShortTermConfig = field(default_factory=ShortTermConfig)
    compression: CompressionConfig = field(default_factory=CompressionConfig)
    retention: RetentionConfig = field(default_factory=RetentionConfig)
    profiles: ProfileConfig = field(default_factory=ProfileConfig)

    def connection_dsn(self) -> str:
        """返回 asyncpg 可用的 DSN（直接读 ``DATABASE_URL``）。"""
        return database_url()


def _as_int(raw: dict[str, Any], key: str, default: int) -> int:
    value = raw.get(key, default)
    try:
        return int(value)
    except (TypeError, ValueError) as exc:
        msg = f"memory.yaml 的 {key} 必须是整数: {value!r}"
        raise MemoryConfigError(msg) from exc


def _resolve_path(path: str | Path | None) -> Path:
    raw = str(path or os.getenv(ENV_CONFIG_PATH, DEFAULT_CONFIG_FILE)).strip()
    candidate = Path(raw).expanduser()
    return candidate if candidate.is_absolute() else _REPO_ROOT / candidate


def load_memory_config(path: str | Path | None = None) -> MemoryConfig:
    """读取 memory.yaml；文件缺失时返回默认值（backend=postgres）。"""
    cfg_path = _resolve_path(path)
    if not cfg_path.is_file():
        return MemoryConfig()
    try:
        data = yaml.safe_load(cfg_path.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as exc:
        msg = f"memory.yaml 解析失败: {exc}"
        raise MemoryConfigError(msg) from exc
    if not isinstance(data, dict):
        msg = "memory.yaml 顶层必须是映射（mapping）"
        raise MemoryConfigError(msg)

    backend = str(data.get("backend") or "postgres").strip()
    if backend not in _BACKENDS:
        msg = f"memory.yaml 的 backend 只能是 {sorted(_BACKENDS)}: {backend!r}"
        raise MemoryConfigError(msg)

    short = data.get("short_term") or {}
    comp = data.get("compression") or {}
    retention = data.get("retention") or {}
    profiles = data.get("profiles") or {}
    base = ShortTermConfig()
    comp_base = CompressionConfig()
    ret_base = RetentionConfig()
    prof_base = ProfileConfig()
    if not isinstance(profiles, dict):
        msg = "memory.yaml 的 profiles 必须为映射"
        raise MemoryConfigError(msg)
    profile_values = {
        key: _as_int(profiles, key, value) for key, value in vars(prof_base).items()
    }
    if any(value < 1 for value in profile_values.values()):
        msg = "memory.yaml 的 profiles 配置值必须为正整数"
        raise MemoryConfigError(msg)
    if (
        profile_values["observed_stale_days"]
        < profile_values["observed_deprioritize_days"]
    ):
        msg = "画像停用天数不能小于降权天数"
        raise MemoryConfigError(msg)

    return MemoryConfig(
        backend=backend,
        short_term=ShortTermConfig(
            conversation_window=_as_int(
                short, "conversation_window", base.conversation_window
            ),
            thread_window=_as_int(short, "thread_window", base.thread_window),
        ),
        compression=CompressionConfig(
            trigger_turns=_as_int(comp, "trigger_turns", comp_base.trigger_turns),
            model=str(comp.get("model") or comp_base.model),
            full_rebuild_every=_as_int(
                comp, "full_rebuild_every", comp_base.full_rebuild_every
            ),
        ),
        retention=RetentionConfig(
            raw_days=_as_int(retention, "raw_days", ret_base.raw_days),
            summary_days=_as_int(retention, "summary_days", ret_base.summary_days),
            memory_stale_days=_as_int(
                retention, "memory_stale_days", ret_base.memory_stale_days
            ),
        ),
        profiles=ProfileConfig(**profile_values),
    )


class _State:
    config: MemoryConfig | None = None


_state = _State()


def get_memory_config() -> MemoryConfig:
    if _state.config is None:
        _state.config = load_memory_config()
    return _state.config


def reload_memory_config(path: str | Path | None = None) -> MemoryConfig:
    _state.config = load_memory_config(path)
    return _state.config
