"""新闻（更新记录）页面的抓取与解析。

页面结构（``News/YYYY/MMDD``，2019 年至今共 614 页，实测格式统一）::

    <noinclude>{{更新记录}}</noinclude>
    ===2026年11月30日===
    {{更新标题|新角色}}
    {{列表
    |{{Item|3040687000|m}}
    |{{Item|3040688000|m}}
    }}
    {{更新标题|新武器}}
    {{列表
    |{{Item|1040622800|m}}
    }}
    {{更新标题|新摹写技能}}
    {{列表
    |[[file:Learning_ability_201.png|link=摹写技能#摹写技能列表]]
    }}
    <noinclude>{{更新记录|结束}}</noinclude>

条目只有 id，没有名字。角色 id 以 3 开头、武器 1、召唤石 2，按首位即可分类；
名字由查询方按 id 反查目录表。「摹写技能」这类没有 id 的条目只记数量。
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from huijiwiki.client import WikiClient

from huijiwiki.client import HTTP_OK

logger = logging.getLogger(__name__)

#: 新闻页标题前缀
PAGE_PREFIX = "News/"
#: 首页「最新内容」用的 SMW 查询：按日期序号倒序取最近几条更新记录
LATEST_QUERY = "[[分类:更新记录]]|sort=日期序号|order=desc|limit={limit}"
#: 条目 id 首位 → 类型
_KIND_BY_PREFIX = {"1": "weapon", "2": "summon", "3": "character"}

_HEADING_RE = re.compile(r"\{\{\s*更新标题\s*\|\s*([^}|]+?)\s*(?:\|[^{}]*)?\}\}")
_ITEM_RE = re.compile(r"\{\{\s*Item\s*\|\s*(\d+)")
_FILE_RE = re.compile(r"\[\[\s*file\s*:", re.IGNORECASE)
_TITLE_DATE_RE = re.compile(r"(\d{4})/(\d{2})(\d{2})\s*$")
_DATE_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})$")


@dataclass(frozen=True, slots=True)
class NewsItem:
    """更新记录里的一条。"""

    kind: str
    item_id: int | None
    count: int = 1
    label: str = ""


@dataclass(frozen=True, slots=True)
class NewsSection:
    """一个分节（新角色 / 新武器 / …）。"""

    title: str
    items: tuple[NewsItem, ...]


@dataclass(frozen=True, slots=True)
class NewsDay:
    """某一天的更新记录。"""

    date: str
    sections: tuple[NewsSection, ...]


def page_of(date: str) -> str:
    """``2026-11-30`` → ``News/2026/1130``。"""
    match = _DATE_RE.match(date)
    if match is None:
        msg = f"日期格式应为 YYYY-MM-DD：{date}"
        raise ValueError(msg)
    return f"{PAGE_PREFIX}{match.group(1)}/{match.group(2)}{match.group(3)}"


def parse_news_page(text: str, *, date: str) -> NewsDay:
    """把 ``action=raw`` 拿到的新闻页 wikitext 解析成 ``NewsDay``。"""
    chunks = _HEADING_RE.split(text)
    sections: list[NewsSection] = []
    # split 结果形如 [前导, 标题1, 正文1, 标题2, 正文2, …]
    for index in range(1, len(chunks), 2):
        title = chunks[index].strip()
        body = chunks[index + 1] if index + 1 < len(chunks) else ""
        items = _parse_section(title, body)
        if items:
            sections.append(NewsSection(title=title, items=items))
    if not sections:
        msg = f"{date} 的新闻页里没有可识别的更新分节"
        raise ValueError(msg)
    return NewsDay(date=date, sections=tuple(sections))


def _parse_section(title: str, body: str) -> tuple[NewsItem, ...]:
    """解析一个分节：优先取 ``{{Item|id}}``，没有 id 时按文件数记数量。"""
    items: list[NewsItem] = []
    seen: set[int] = set()
    for match in _ITEM_RE.finditer(body):
        raw = match.group(1)
        kind = _KIND_BY_PREFIX.get(raw[0], "misc")
        if kind == "misc":
            continue
        item_id = int(raw)
        if item_id in seen:
            continue
        seen.add(item_id)
        items.append(NewsItem(kind=kind, item_id=item_id))
    if items:
        return tuple(items)

    files = len(_FILE_RE.findall(body))
    if files:
        # 摹写技能、皮肤这类没有 id 的条目：只记数量，名字就是分节标题
        return (NewsItem(kind="misc", item_id=None, count=files, label=title),)
    return ()


async def latest_news_dates(client: WikiClient, *, limit: int = 3) -> list[str]:
    """问 SMW 最近几条更新记录，返回 ``YYYY-MM-DD`` 列表（最新在前）。"""
    document = await client.get_json(
        {
            "action": "ask",
            "query": LATEST_QUERY.format(limit=limit),
            "format": "json",
            "formatversion": "2",
        }
    )
    results = document.get("query", {}).get("results", {})
    titles: list[str] = []
    if isinstance(results, dict):
        titles = [
            entry.get("fulltext") or entry.get("title") or key
            for key, entry in results.items()
        ]
    else:
        titles = [entry.get("title", "") for entry in results]
    dates: list[str] = []
    for title in titles:
        match = _TITLE_DATE_RE.search(title or "")
        if match is None:
            continue
        date = f"{match.group(1)}-{match.group(2)}-{match.group(3)}"
        if date not in dates:
            dates.append(date)
    return dates


async def fetch_news_day(client: WikiClient, date: str) -> tuple[NewsDay, str]:
    """抓某一天的新闻页并解析；返回（记录，页面名）。"""
    page = page_of(date)
    raw = await client.get_raw(page)
    if raw.status != HTTP_OK or raw.body is None:
        msg = f"{page} 没抓到内容（HTTP {raw.status}）"
        raise ValueError(msg)
    return parse_news_page(raw.body.decode("utf-8"), date=date), page
