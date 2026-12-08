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
    {{更新标题|新皮肤}}
    {{列表
    |{{Item|3710162000|m}}
    }}
    {{更新标题|新副本}}
    {{列表
    |{{raid|305331|m2}}
    }}
    {{更新标题|新职业}}
    {{列表
    |[[file:s_280301.jpg|link=假面舞者]]
    }}
    {{更新标题|整体}}
    *商店库存{{Item|黑钢}}增加1个
    <noinclude>{{更新记录|结束}}</noinclude>

不同分节的数据形态不一样：角色/武器/召唤石/皮肤/立绘/形态/上限解放都是
``{{Item|id}}``，副本是 ``{{raid|id}}``，职业是文件链接或 ``{{Jobm}}``，
支线任务是 ``{{Quest|名字}}``，``整体``/``游戏系统`` 一类是自由文本。
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING

from huijiwiki.client import HTTP_OK

if TYPE_CHECKING:
    from huijiwiki.client import WikiClient

logger = logging.getLogger(__name__)

#: 新闻页标题前缀
PAGE_PREFIX = "News/"
#: 首页「最新内容」用的 SMW 查询：按日期序号倒序取最近几条更新记录
LATEST_QUERY = "[[分类:更新记录]]|sort=日期序号|order=desc|limit={limit}"

#: 条目 id 首位 → 类型（未命中分节类型时的兜底）
_KIND_BY_PREFIX = {"1": "weapon", "2": "summon", "3": "character"}

#: 分节标题关键词 → 条目类型（按顺序匹配，先具体后笼统）
_SECTION_KINDS: tuple[tuple[str, str], ...] = (
    ("立绘", "portrait"),
    ("皮肤", "skin"),
    ("形态", "form"),
    ("上限解放", "uncap"),
    ("平衡性调整", "balance"),
    ("性能调整", "balance"),
    ("职业平衡", "balance"),
    ("武器修改", "weapon"),
    ("新职业", "job"),
    ("副本", "raid"),
    ("支线任务", "quest"),
    ("新召唤", "summon"),
    ("新角色", "character"),
    ("新武器", "weapon"),
    ("摹写", "misc"),
    ("羁绊", "misc"),
)

_HEADING_RE = re.compile(r"\{\{\s*更新标题\s*\|\s*([^}|]+?)\s*(?:\|[^{}]*)?\}\}")
_ITEM_RE = re.compile(r"\{\{\s*item\s*\|\s*([^|}]+)", re.IGNORECASE)
_RAID_RE = re.compile(r"\{\{\s*raid\s*\|\s*(\d+)", re.IGNORECASE)
_JOB_RE = re.compile(r"\{\{\s*jobm\s*\|\s*([^|}]+)", re.IGNORECASE)
_QUEST_RE = re.compile(r"\{\{\s*quest\s*\|\s*([^|}]+)", re.IGNORECASE)
_CB_RE = re.compile(r"\{\{\s*cb\s*\|([^{}]*)\}\}")
_LINK_RE = re.compile(r"\[\[(?:[^\]|]*\|)?([^\]]+)\]\]")
_FILE_RE = re.compile(r"\[\[\s*file\s*:", re.IGNORECASE)
_LINK_TARGET_RE = re.compile(r"link=([^|\]]+)", re.IGNORECASE)
_SUFFIX_RE = re.compile(r"^(\d+)(?:_(st\d+|un))?$")
_TITLE_DATE_RE = re.compile(r"(\d{4})/(\d{2})(\d{2})\s*$")
_DATE_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})$")


@dataclass(frozen=True, slots=True)
class NewsItem:
    """更新记录里的一条。

    ``kind`` 取值：character / weapon / summon / skin / portrait / form /
    uncap / balance / job / raid / quest / text / misc。
    """

    kind: str
    item_id: int | None
    count: int = 1
    label: str = ""
    name_hint: str = ""
    variant: str = ""


@dataclass(frozen=True, slots=True)
class NewsSection:
    """一个分节（新角色 / 新副本 / 整体 / …）。"""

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


def section_kind(title: str) -> str:
    """分节标题 → 条目类型。"""
    for keyword, kind in _SECTION_KINDS:
        if keyword in title:
            return kind
    return "text"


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


def _clean_text(raw: str) -> str:
    """把 wikitext 行压成给人看的一句话。"""
    text = _CB_RE.sub("", raw)
    text = _LINK_RE.sub(r"\1", text)
    text = re.sub(
        r"\{\{\s*item\s*\|\s*([^|}]+)[^{}]*\}\}", r"\1", text, flags=re.IGNORECASE
    )
    text = re.sub(r"\{\{\s*Quest\s*\|\s*([^|}]+)[^{}]*\}\}", r"「\1」", text)
    text = re.sub(r"\{\{[^{}]*\}\}", "", text)
    text = re.sub(r"'''?", "", text)
    return re.sub(r"\s+", " ", text).strip(" 　*|")


def _item_params(body: str, start: int) -> dict[str, str]:
    """从 ``{{Item|…}}`` 的参数区取 ``n=`` / ``pos=``。"""
    tail = body[start : start + 200]
    closing = tail.find("}}")
    segment = tail[: closing if closing >= 0 else len(tail)]
    params: dict[str, str] = {}
    for part in segment.split("|"):
        if "=" in part:
            key, _, value = part.partition("=")
            params[key.strip().lower()] = value.strip()
    return params


def _parse_section(title: str, body: str) -> tuple[NewsItem, ...]:
    """解析一个分节：模板优先，其次文件数，最后自由文本。"""
    items = _parse_templates(title, body)
    if items:
        return items
    names = [
        t.strip().split("#")[0] for t in _LINK_TARGET_RE.findall(body) if t.strip()
    ]
    if section_kind(title) == "job" and names:
        return tuple(NewsItem(kind="job", item_id=None, label=name) for name in names)
    files = len(_FILE_RE.findall(body))
    if files:
        label = "、".join(dict.fromkeys(names)) if names else title
        return (NewsItem(kind="misc", item_id=None, count=files, label=label),)
    return _parse_bullets(body)


@dataclass
class _Collector:
    """解析过程中的去重与类型判定。"""

    title: str
    kind_hint: str
    items: list[NewsItem]
    seen: set[tuple[str, int | None]]

    def push(self, item: NewsItem) -> None:
        key = (item.kind, item.item_id)
        if item.item_id is not None and key in self.seen:
            return
        self.seen.add(key)
        self.items.append(item)


def _parse_templates(title: str, body: str) -> tuple[NewsItem, ...]:
    """解析 ``{{Item}}`` / ``{{raid}}`` / ``{{Jobm}}`` / ``{{Quest}}``。"""
    acc = _Collector(title, section_kind(title), [], set())
    for match in _ITEM_RE.finditer(body):
        _push_item(acc, body, match)
    for match in _RAID_RE.finditer(body):
        acc.push(NewsItem(kind="raid", item_id=int(match.group(1)), label=title))
    for match in _JOB_RE.finditer(body):
        acc.push(NewsItem(kind="job", item_id=None, label=match.group(1).strip()))
    for match in _QUEST_RE.finditer(body):
        acc.push(NewsItem(kind="quest", item_id=None, label=match.group(1).strip()))
    return tuple(acc.items)


def _push_item(acc: _Collector, body: str, match: re.Match[str]) -> None:
    """处理一条 ``{{Item|…}}``。"""
    raw = match.group(1).strip()
    params = _item_params(body, match.end())
    suffix = _SUFFIX_RE.match(raw)
    if suffix is None:
        # ``{{Item|黑钢}}`` 这类按名字给出的条目交给正文解析，避免把整句吃掉
        return
    item_id = int(suffix.group(1))
    kind = acc.kind_hint
    if kind in {"text", "misc"}:
        prefix = str(item_id)
        kind = (
            "skin"
            if prefix.startswith("37")
            else _KIND_BY_PREFIX.get(prefix[0], "misc")
        )
    acc.push(
        NewsItem(
            kind=kind,
            item_id=item_id,
            label=acc.title,
            name_hint=params.get("n", ""),
            variant=suffix.group(2) or params.get("pos", ""),
        )
    )


def _parse_bullets(body: str) -> tuple[NewsItem, ...]:
    """把 ``*`` 开头的自由文本转成 text 条目。"""
    bullets: list[NewsItem] = []
    for line in body.splitlines():
        stripped = line.strip()
        if not stripped.startswith("*") or stripped.startswith("**"):
            continue
        text = _clean_text(stripped.lstrip("*"))
        if not text:
            continue
        bullets.append(NewsItem(kind="text", item_id=None, label=text))
        if len(bullets) >= 8:  # noqa: PLR2004 - 一天的分节里再多也读不完
            break
    return tuple(bullets)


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
