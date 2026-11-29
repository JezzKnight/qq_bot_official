"""读取项目根目录的 ``.env``。

命令行工具由 ``uv run huijiwiki`` 启动时不会自动加载 ``.env``（只有 bot.py 会），
这里做一次轻量加载：从当前目录向上找到第一个 ``.env``，把未设置的键补进环境变量。
不引入 python-dotenv 依赖，解析规则与 docker/dotenv 的常见写法一致。
"""

from __future__ import annotations

import logging
import os
from pathlib import Path

logger = logging.getLogger(__name__)

ENV_FILE = ".env"


def find_env_file(start: Path | None = None) -> Path | None:
    """从 ``start``（默认 cwd）向上找第一个 .env。"""
    current = (start or Path.cwd()).resolve()
    for directory in (current, *current.parents):
        candidate = directory / ENV_FILE
        if candidate.is_file():
            return candidate
    return None


def parse_env(text: str) -> dict[str, str]:
    """解析 .env 文本：忽略注释与空行，去掉成对引号。"""
    values: dict[str, str] = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[len("export ") :].lstrip()
        key, _, value = line.partition("=")
        key = key.strip()
        if not key:
            continue
        value = value.strip()
        if len(value) > 1 and value[0] == value[-1] and value[0] in {'"', "'"}:
            value = value[1:-1]
        values[key] = value
    return values


def load_env_file(path: Path | None = None, *, override: bool = False) -> Path | None:
    """把 .env 里的键补进 ``os.environ``，返回实际使用的文件。"""
    target = path or find_env_file()
    if target is None or not target.is_file():
        logger.debug("没有找到 .env，跳过加载")
        return None
    loaded = 0
    for key, value in parse_env(target.read_text(encoding="utf-8")).items():
        if override or key not in os.environ:
            os.environ[key] = value
            loaded += 1
    logger.debug("从 %s 加载了 %d 个环境变量", target, loaded)
    return target
