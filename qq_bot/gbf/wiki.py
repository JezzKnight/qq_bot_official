"""按需读取中文 wiki 的 Boss 页面正文（机制 / 攻略 / 配队段落）。

只负责「取原文」，不存结论。页面正文可能更新，因此带 1 小时进程内缓存。
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass

import lxml.html
from huijiwiki.client import WikiClient
from huijiwiki.games import get_game

_CACHE_TTL = 3600.0
_HEADINGS = ("h2", "h3", "h4")
_EDIT_SUFFIX = re.compile(r"\[编辑\]\s*$")
_TAG = re.compile(r"<[^>]+>")


@dataclass(frozen=True, slots=True)
class WikiSection:
    level: int
    title: str
    text: str


_cache: dict[str, tuple[float, tuple[WikiSection, ...]]] = {}


def page_url(title: str) -> str:
    return f"https://gbf.huijiwiki.com/wiki/Boss/{title}"


def clean_text(value: str) -> str:
    """去掉渲染后的 HTML 标签与占位符，再压缩空白。"""
    value = _TAG.sub("", value)
    value = value.replace("190px|link=", "").replace("6205773", "BOSS")
    lines = [" ".join(line.split()) for line in value.splitlines()]
    return "\n".join(line for line in lines if line)


def extract_sections(html: str) -> tuple[WikiSection, ...]:
    """把渲染后的 HTML 按 h2/h3/h4 切成段落，避免父容器重复取到子段落。"""
    root = lxml.html.fromstring(html)
    for bad in root.xpath("//style|//script|//noscript"):
        bad.drop_tree()
    sections: list[WikiSection] = []
    for heading in root.xpath("//h2|//h3|//h4"):
        title = _EDIT_SUFFIX.sub("", clean_text(heading.text_content())).strip()
        parts: list[str] = []
        for sibling in heading.itersiblings():
            if sibling.tag in _HEADINGS:
                break
            # 有些页面把 h3 包在 h2 的兄弟容器里；继续展开会把子段落重复算两遍。
            if sibling.xpath(".//h2|.//h3|.//h4"):
                break
            text = clean_text(sibling.text_content())
            if text:
                parts.append(text)
        sections.append(
            WikiSection(
                level=int(heading.tag[1]),
                title=title,
                text="\n".join(parts),
            )
        )
    return tuple(section for section in sections if section.title or section.text)


async def fetch_sections(title: str) -> tuple[WikiSection, ...]:
    """读取 ``Boss/<title>`` 的正文段落；失败时由调用方决定是否降级。"""
    cached = _cache.get(title)
    now = time.monotonic()
    if cached is not None and now - cached[0] < _CACHE_TTL:
        return cached[1]
    async with WikiClient(get_game("gbf")) as client:
        page = await client.parse_page(f"Boss/{title}")
    sections = extract_sections(page.html)
    _cache[title] = (now, sections)
    return sections


def clear_cache() -> None:
    """测试用：清空页面缓存。"""
    _cache.clear()
