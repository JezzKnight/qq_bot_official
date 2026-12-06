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
ENV_AGENT_ENABLED = "GBF_AGENT_ENABLED"
ENV_AGENT_MODEL = "GBF_AGENT_MODEL"
ENV_AGENT_MAX_ROUNDS = "GBF_AGENT_MAX_ROUNDS"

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
    #: 更新记录（新闻）轮询：开关、间隔（分钟）、每次看最近几天
    news_enabled: bool = True
    news_interval_minutes: float = 10.0
    news_lookback: int = 2
    news_card: bool = True
    #: GBF 子代理：开关、模型覆盖（留空=默认模型）、最大工具轮数
    agent_enabled: bool = True
    agent_model: str = ""
    agent_max_rounds: int = 4
    #: 图片资产放哪：local=只在本地 thumbs/，s3=同时传到对象存储
    storage_backend: str = "local"
    s3_endpoint: str = ""
    s3_bucket: str = ""
    s3_region: str = ""
    s3_prefix: str = ""

    @property
    def storage_enabled(self) -> bool:
        """是否启用对象存储。"""
        return self.storage_backend == "s3"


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

    storage = _parse_storage(data)
    news = _parse_news(data)
    agent = _parse_agent(data)
    return GbfConfig(
        enabled=enabled,
        interval_hours=interval,
        data_dir=data_dir,
        news_enabled=news.enabled,
        news_interval_minutes=news.interval_minutes,
        news_lookback=news.lookback,
        news_card=news.card,
        agent_enabled=agent.enabled,
        agent_model=agent.model,
        agent_max_rounds=agent.max_rounds,
        storage_backend=storage.backend,
        s3_endpoint=storage.endpoint,
        s3_bucket=storage.bucket,
        s3_region=storage.region,
        s3_prefix=storage.prefix,
    )


@dataclass(frozen=True, slots=True)
class _News:
    enabled: bool = True
    interval_minutes: float = 10.0
    lookback: int = 2
    card: bool = True


def _parse_news(data: dict[str, Any]) -> _News:
    """解析 news 段。

    环境变量 ``GBF_NEWS_ENABLED`` / ``GBF_NEWS_INTERVAL_MINUTES`` 可覆盖这里。
    """
    default = _News()
    section = data.get("news") or {}
    if not isinstance(section, dict):
        msg = "config/gbf.yaml 的 news 必须是映射（mapping）"
        raise GbfConfigError(msg)
    enabled = _as_bool(section.get("enabled"), "news.enabled", default=default.enabled)
    raw_env = os.getenv("GBF_NEWS_ENABLED", "").strip().lower()
    if raw_env in {"1", "true", "yes", "on"}:
        enabled = True
    elif raw_env in {"0", "false", "no", "off"}:
        enabled = False
    raw_interval = section.get("interval_minutes", default.interval_minutes)
    try:
        interval = float(raw_interval)
    except (TypeError, ValueError) as exc:
        msg = f"config/gbf.yaml 的 news.interval_minutes 必须是数字: {raw_interval!r}"
        raise GbfConfigError(msg) from exc
    if interval <= 0:
        msg = f"config/gbf.yaml 的 news.interval_minutes 必须大于 0: {raw_interval!r}"
        raise GbfConfigError(msg)
    env_interval = os.getenv("GBF_NEWS_INTERVAL_MINUTES", "").strip()
    if env_interval:
        try:
            interval = float(env_interval)
        except ValueError as exc:
            msg = f"GBF_NEWS_INTERVAL_MINUTES 必须是数字: {env_interval!r}"
            raise GbfConfigError(msg) from exc
    lookback = section.get("lookback", default.lookback)
    try:
        lookback = int(lookback)
    except (TypeError, ValueError) as exc:
        msg = f"config/gbf.yaml 的 news.lookback 必须是整数: {lookback!r}"
        raise GbfConfigError(msg) from exc
    card = _parse_news_card(section, default)
    return _News(
        enabled=enabled,
        interval_minutes=interval,
        lookback=lookback,
        card=card,
    )


def _parse_news_card(section: dict[str, Any], default: _News) -> bool:
    """news.card：默认开，``GBF_NEWS_CARD`` 可覆盖。"""
    card = _as_bool(section.get("card"), "news.card", default=default.card)
    raw_card = os.getenv("GBF_NEWS_CARD", "").strip().lower()
    if raw_card in {"1", "true", "yes", "on"}:
        return True
    if raw_card in {"0", "false", "no", "off"}:
        return False
    return card


@dataclass(frozen=True, slots=True)
class _Agent:
    enabled: bool = True
    model: str = ""
    max_rounds: int = 4


def _parse_agent(data: dict[str, Any]) -> _Agent:
    """解析 agent 段；环境变量 ``GBF_AGENT_*`` 可覆盖。"""
    default = _Agent()
    section = data.get("agent") or {}
    if not isinstance(section, dict):
        msg = "config/gbf.yaml 的 agent 必须是映射（mapping）"
        raise GbfConfigError(msg)

    enabled = _as_bool(section.get("enabled"), "agent.enabled", default=default.enabled)
    raw_enabled = os.getenv(ENV_AGENT_ENABLED, "").strip().lower()
    if raw_enabled in _TRUE:
        enabled = True
    elif raw_enabled in _FALSE:
        enabled = False

    model = str(section.get("model") or "").strip()
    env_model = os.getenv(ENV_AGENT_MODEL, "").strip()
    if env_model:
        model = env_model

    raw_rounds = section.get("max_rounds", default.max_rounds)
    try:
        max_rounds = int(raw_rounds)
    except (TypeError, ValueError) as exc:
        msg = f"config/gbf.yaml 的 agent.max_rounds 必须是整数: {raw_rounds!r}"
        raise GbfConfigError(msg) from exc
    env_rounds = os.getenv(ENV_AGENT_MAX_ROUNDS, "").strip()
    if env_rounds:
        try:
            max_rounds = int(env_rounds)
        except ValueError as exc:
            msg = f"{ENV_AGENT_MAX_ROUNDS} 必须是整数: {env_rounds!r}"
            raise GbfConfigError(msg) from exc
    if max_rounds <= 0:
        msg = f"config/gbf.yaml 的 agent.max_rounds 必须大于 0: {max_rounds}"
        raise GbfConfigError(msg)

    return _Agent(enabled=enabled, model=model, max_rounds=max_rounds)


@dataclass(frozen=True, slots=True)
class _Storage:
    backend: str = "local"
    endpoint: str = ""
    bucket: str = ""
    region: str = ""
    prefix: str = ""


def _parse_storage(data: dict[str, Any]) -> _Storage:
    """解析 storage 段；环境变量 S3_ENDPOINT/S3_BUCKET/S3_REGION/S3_PREFIX 可覆盖。"""
    section = data.get("storage") or {}
    if not isinstance(section, dict):
        msg = "config/gbf.yaml 的 storage 必须是映射（mapping）"
        raise GbfConfigError(msg)
    s3 = section.get("s3") or {}
    if not isinstance(s3, dict):
        msg = "config/gbf.yaml 的 storage.s3 必须是映射（mapping）"
        raise GbfConfigError(msg)
    backend = str(section.get("backend", "local")).strip().lower() or "local"
    if backend not in {"local", "s3"}:
        msg = f"config/gbf.yaml 的 storage.backend 只能是 local 或 s3: {backend!r}"
        raise GbfConfigError(msg)
    return _Storage(
        backend=backend,
        endpoint=str(os.getenv("S3_ENDPOINT", "") or s3.get("endpoint", "")).strip(),
        bucket=str(os.getenv("S3_BUCKET", "") or s3.get("bucket", "")).strip(),
        region=str(os.getenv("S3_REGION", "") or s3.get("region", "")).strip(),
        prefix=str(os.getenv("S3_PREFIX", "") or s3.get("prefix", "")).strip(),
    )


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
