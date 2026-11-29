"""GBF 数据刷新配置：读 ``config/gbf.yaml``，环境变量可覆盖。

优先级：环境变量 > config/gbf.yaml > 内置默认值。
改 yaml 后进程里每轮刷新都会重新读取；改环境变量需重启进程。
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

_REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CONFIG_FILE = Path("config") / "gbf.yaml"
ENV_CONFIG_PATH = "GBF_CONFIG"
ENV_ENABLED = "GBF_REFRESH_ENABLED"
ENV_INTERVAL_HOURS = "GBF_REFRESH_INTERVAL_HOURS"
ENV_DATA_DIR = "GBF_DATA_DIR"

_DEFAULT_INTERVAL_HOURS = 6.0
_DEFAULT_DATA_DIR = "data/gbf"
_TRUE = frozenset({"1", "true", "yes", "on"})
_FALSE = frozenset({"0", "false", "no", "off"})

logger = logging.getLogger(__name__)


class GbfConfigError(Exception):
    """gbf.yaml 格式非法。"""


@dataclass(frozen=True)
class GbfConfig:
    """GBF 数据刷新配置。"""

    enabled: bool = True
    interval_hours: float = _DEFAULT_INTERVAL_HOURS
    data_dir: Path = Path(_DEFAULT_DATA_DIR)


def _resolve_path(path: str | Path | None) -> Path:
    raw = str(path or os.getenv(ENV_CONFIG_PATH, DEFAULT_CONFIG_FILE)).strip()
    candidate = Path(raw).expanduser()
    return candidate if candidate.is_absolute() else _REPO_ROOT / candidate


def _resolve_dir(raw: str | Path) -> Path:
    candidate = Path(raw).expanduser()
    return candidate if candidate.is_absolute() else _REPO_ROOT / candidate


def _env_enabled() -> bool | None:
    raw = os.getenv(ENV_ENABLED, "").strip().lower()
    if not raw:
        return None
    if raw in _TRUE:
        return True
    if raw in _FALSE:
        return False
    logger.warning("%s 不是布尔值（%r），忽略", ENV_ENABLED, raw)
    return None


def _env_interval() -> float | None:
    raw = os.getenv(ENV_INTERVAL_HOURS, "").strip()
    if not raw:
        return None
    try:
        hours = float(raw)
    except ValueError:
        logger.warning("%s 不是数字（%r），忽略", ENV_INTERVAL_HOURS, raw)
        return None
    if hours <= 0:
        logger.warning("%s 必须大于 0（%r），忽略", ENV_INTERVAL_HOURS, raw)
        return None
    return hours


def _as_bool(value: Any, key: str, *, default: bool) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    raw = str(value).strip().lower()
    if raw in _TRUE:
        return True
    if raw in _FALSE:
        return False
    msg = f"config/gbf.yaml 的 {key} 必须是布尔值: {value!r}"
    raise GbfConfigError(msg)


def load_gbf_config(path: str | Path | None = None) -> GbfConfig:
    """读配置；文件不存在时用默认值，环境变量最后覆盖。"""
    config_path = _resolve_path(path)
    data: dict[str, Any] = {}
    if config_path.is_file():
        loaded = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
        if not isinstance(loaded, dict):
            msg = "config/gbf.yaml 顶层必须是映射（mapping）"
            raise GbfConfigError(msg)
        data = loaded

    section = data.get("refresh") or {}
    if not isinstance(section, dict):
        msg = "config/gbf.yaml 的 refresh 必须是映射（mapping）"
        raise GbfConfigError(msg)

    default = GbfConfig()
    interval_raw = section.get("interval_hours", default.interval_hours)
    try:
        interval = float(interval_raw)
    except (TypeError, ValueError) as exc:
        msg = f"config/gbf.yaml 的 refresh.interval_hours 必须是数字: {interval_raw!r}"
        raise GbfConfigError(msg) from exc
    if interval <= 0:
        msg = f"config/gbf.yaml 的 refresh.interval_hours 必须大于 0: {interval_raw!r}"
        raise GbfConfigError(msg)

    data_dir_raw = section.get("data_dir", str(default.data_dir))
    if not isinstance(data_dir_raw, str):
        msg = f"config/gbf.yaml 的 refresh.data_dir 必须是字符串: {data_dir_raw!r}"
        raise GbfConfigError(msg)

    enabled = _as_bool(
        section.get("enabled"), "refresh.enabled", default=default.enabled
    )
    env_enabled = _env_enabled()
    if env_enabled is not None:
        enabled = env_enabled
    env_interval = _env_interval()
    if env_interval is not None:
        interval = env_interval
    env_dir = os.getenv(ENV_DATA_DIR, "").strip()
    data_dir = _resolve_dir(env_dir or data_dir_raw)

    return GbfConfig(enabled=enabled, interval_hours=interval, data_dir=data_dir)


class _State:
    config: GbfConfig | None = None


_state = _State()


def get_gbf_config() -> GbfConfig:
    """取配置（进程内缓存；加载失败退回默认值，不阻断 bot）。"""
    if _state.config is None:
        try:
            _state.config = load_gbf_config()
        except GbfConfigError:
            logger.exception("config/gbf.yaml 加载失败，使用默认参数")
            _state.config = GbfConfig()
    return _state.config


def reload_gbf_config(path: str | Path | None = None) -> GbfConfig:
    """重新读配置（每轮刷新前调用，yaml 改动无需重启）。"""
    try:
        _state.config = load_gbf_config(path)
    except GbfConfigError:
        logger.exception("config/gbf.yaml 加载失败，沿用上一次配置")
        _state.config = _state.config or GbfConfig()
    return _state.config
