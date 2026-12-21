"""分组感知配置：从 config/perception.yaml 读取，开关可用环境变量覆盖。"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

_REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CONFIG_FILE = Path("config") / "perception.yaml"
ENV_ENABLED = "GROUP_PERCEPTION_ENABLED"
ENV_MODEL = "GROUP_PERCEPTION_MODEL"
ENV_TIMEOUT = "GROUP_PERCEPTION_TIMEOUT_SEC"
ENV_SEARCH_TIMEOUT = "GROUP_PERCEPTION_SEARCH_TIMEOUT_SEC"
DEFAULT_MODEL = "oc-deepseek-v41-flash"
DEFAULT_TIMEOUT_SEC = 15.0
DEFAULT_SEARCH_TIMEOUT_SEC = 10.0


@dataclass(frozen=True)
class PerceptionConfig:
    enabled: bool = False
    model: str = DEFAULT_MODEL
    timeout_sec: float = DEFAULT_TIMEOUT_SEC
    search_timeout_sec: float = DEFAULT_SEARCH_TIMEOUT_SEC


def _true(raw: object) -> bool:
    if isinstance(raw, bool):
        return raw
    return str(raw or "").strip().lower() in {"1", "true", "yes", "on"}


def _positive(value: object, fallback: float) -> float:
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return fallback
    return parsed if parsed > 0 else fallback


def _load_file() -> dict[str, Any]:
    path = _REPO_ROOT / DEFAULT_CONFIG_FILE
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return {}
    return data if isinstance(data, dict) else {}


def get_perception_config() -> PerceptionConfig:
    data = _load_file()
    enabled = os.getenv(ENV_ENABLED)
    model = (os.getenv(ENV_MODEL) or "").strip()
    return PerceptionConfig(
        enabled=_true(data.get("enabled", False) if enabled is None else enabled),
        model=model or str(data.get("model") or DEFAULT_MODEL).strip(),
        timeout_sec=_positive(
            os.getenv(ENV_TIMEOUT) or data.get("timeout_sec"),
            DEFAULT_TIMEOUT_SEC,
        ),
        search_timeout_sec=_positive(
            os.getenv(ENV_SEARCH_TIMEOUT) or data.get("search_timeout_sec"),
            DEFAULT_SEARCH_TIMEOUT_SEC,
        ),
    )
