"""电脑连接服务的配置，全部来自环境变量。"""

from __future__ import annotations

import logging
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Mapping

_REPO_ROOT = Path(__file__).resolve().parents[2]
_TRUE = frozenset({"1", "true", "yes", "on"})

DEFAULT_LISTEN_HOST = "0.0.0.0"
DEFAULT_LISTEN_PORT = 8765
DEFAULT_DATA_DIR = "data/pc"
_MAX_PORT = 65535
# 主机:端口；IPv6 主机要带方括号。客户端直接拼成 wss://<地址>/pc/link
_ADDRESS = re.compile(r"(?:\[[0-9A-Fa-f:.]+\]|[^\s:/\\?#@\[\]]+):([0-9]{1,5})")

logger = logging.getLogger(__name__)


def _valid_address(address: str) -> bool:
    match = _ADDRESS.fullmatch(address)
    return match is not None and 0 < int(match[1]) <= _MAX_PORT


@dataclass(frozen=True)
class PcConfig:
    enabled: bool
    public_address: str
    listen_host: str
    listen_port: int
    data_dir: Path


def load_pc_config(env: Mapping[str, str] | None = None) -> PcConfig:
    """读取 ``PC_*``。配置不可用时记错误日志并视为关闭，不抛异常。"""
    source = os.environ if env is None else env

    def read(name: str, default: str = "") -> str:
        return source.get(name, "").strip() or default

    enabled = read("PC_ENABLED").lower() in _TRUE
    address = read("PC_PUBLIC_ADDRESS")
    raw_port = read("PC_LISTEN_PORT", str(DEFAULT_LISTEN_PORT))
    try:
        port = int(raw_port)
    except ValueError:
        port = -1
    if not 0 < port <= _MAX_PORT:
        if enabled:
            logger.error("PC_LISTEN_PORT 不是有效端口，电脑连接功能按关闭处理")
        enabled, port = False, DEFAULT_LISTEN_PORT
    if enabled and not address:
        logger.error("PC_ENABLED 已开启但 PC_PUBLIC_ADDRESS 为空，按关闭处理")
        enabled = False
    elif enabled and not _valid_address(address):
        logger.error("PC_PUBLIC_ADDRESS 应为 主机:端口，电脑连接功能按关闭处理")
        enabled = False
    data_dir = Path(read("PC_DATA_DIR", DEFAULT_DATA_DIR))
    return PcConfig(
        enabled=enabled,
        public_address=address,
        listen_host=read("PC_LISTEN_HOST", DEFAULT_LISTEN_HOST),
        listen_port=port,
        data_dir=data_dir if data_dir.is_absolute() else _REPO_ROOT / data_dir,
    )
