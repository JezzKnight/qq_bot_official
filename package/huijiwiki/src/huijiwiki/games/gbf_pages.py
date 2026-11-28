"""GBF 角色页解析：奥义 / 技能 / 被动。

``action=parse`` 返回的是服务端渲染好的 HTML，中文名、中文描述、使用间隔、
技能图标、22px 状态图标都已在里面，不需要复刻模板或 Lua 模块。

这里刻意保留三份描述数据：

- ``desc``：纯文本，给人看、给检索用；
- ``segments``：保序片段（正文 / 换行 / 内联状态图标），渲染成图时按原顺序
  把图标插回文字中间，纯文本做不到；
- ``statuses``：状态名 + 图标清单，便于「哪些技能带驱散」这类查询。
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from typing import Any

import lxml.html

#: 页面里三个能力表的标题 → 存储用的 kind
SECTION_KINDS = {"奥义": "ougi", "技能": "skill", "被动": "passive"}

_TOOLTIP_JP = (
    ".//div[contains(@class,'name')]//div[contains(@class,'tooltips-content')]"
)
_THUMB = re.compile(
    r"https://huiji-thumb\.huijistatic\.com/gbf/uploads/thumb/(.+?)/\d+px-[^/]+$"
)


@dataclass(frozen=True, slots=True)
class Ability:
    """一条能力（奥义 / 技能 / 被动）。"""

    kind: str
    sort: int
    variant: str = ""
    name_chs: str = ""
    name_jp: str = ""
    icon_file: str = ""
    icon_url: str = ""
    cooldown: str = ""
    cooldown_levels: list[dict[str, str]] = field(default_factory=list)
    desc: str = ""
    segments: list[dict[str, str]] = field(default_factory=list)
    statuses: list[dict[str, str]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _norm(text: str) -> str:
    lines = [" ".join(line.split()) for line in text.split("\n")]
    return "\n".join(line for line in lines if line)


def _first(node: lxml.html.HtmlElement, xpath: str) -> lxml.html.HtmlElement | None:
    found = node.xpath(xpath)
    return found[0] if found else None


def _icon(node: lxml.html.HtmlElement) -> tuple[str, str]:
    img = _first(node, ".//div[contains(@class,'icon')]//img")
    if img is None:
        return "", ""
    url = img.get("src") or ""
    return url.rsplit("/", 1)[-1], url


def _names(row: lxml.html.HtmlElement) -> tuple[str, str]:
    """中文名 + 日文名；奥义 / 被动往往只有日文名。"""
    # name_chs 里嵌着一个 tooltips-content 装日文名，取 span 自身的 text 才不混
    chs_node = _first(row, ".//span[contains(@class,'name_chs')]")
    name_chs = _norm(chs_node.text or "") if chs_node is not None else ""
    jp_node = _first(row, ".//span[contains(@class,'name_jp')]")
    if jp_node is None:
        jp_node = _first(row, _TOOLTIP_JP)
    name_jp = _norm(jp_node.text_content()) if jp_node is not None else ""
    return name_chs, name_jp or name_chs


def _following_text(span: lxml.html.HtmlElement) -> str:
    """标签后的数值：可能在自己的 tail，也可能在外层 inline-block 包裹的 tail 上。"""
    node: lxml.html.HtmlElement | None = span
    while node is not None:
        tail = _norm(node.tail or "")
        if tail:
            return tail.split("\n")[0]
        parent = node.getparent()
        if parent is None or "inline-block" not in (parent.get("style") or ""):
            break
        node = parent
    return ""


def _cooldown(row: lxml.html.HtmlElement) -> tuple[str, list[dict[str, str]]]:
    """使用间隔：``初期 7回合 / 55级 6回合``，同时给出结构化标签。"""
    node = _first(row, ".//div[contains(@class,'ability-cd')]//div[@class='content']")
    if node is None:
        return "", []
    entries = [
        {"label": _norm(span.text_content()), "value": _following_text(span)}
        for span in node.xpath(".//span[contains(@class,'label-item')]")
    ]
    if not entries:
        entries = [{"label": "", "value": _norm(node.text_content())}]
    return _norm(node.text_content()), entries


def _status_icon(url: str) -> tuple[str, str]:
    """22px 缩略图 → 文件名 + 原图地址。"""
    match = _THUMB.match(url)
    if not match:
        return url.rsplit("/", 1)[-1], url
    path = match.group(1)
    name = url.rsplit("/", 1)[-1].split("px-", 1)[-1]
    if not path.endswith(f"/{name}") and not path.endswith(name):
        path = f"{path}/{name}"
    return name, f"https://huiji-public.huijistatic.com/gbf/uploads/{path}"


def _status_entry(link: lxml.html.HtmlElement) -> dict[str, str]:
    name_node = _first(link, ".//span[contains(@class,'status-name')]")
    name = (
        _norm(name_node.text_content())
        if name_node is not None
        else _norm(link.text_content())
    )
    img = _first(link, ".//span[contains(@class,'status-icon')]//img")
    file, url = _status_icon(img.get("src") or "") if img is not None else ("", "")
    return {"name": name, "tag": link.get("data-tag") or "", "file": file, "url": url}


def _collect_pieces(node: lxml.html.HtmlElement) -> list[dict[str, str]]:
    """按文档顺序收集文本 / 换行 / 内联状态片段。"""
    pieces: list[dict[str, str]] = []

    def walk(element: lxml.html.HtmlElement) -> None:
        if "status-link" in (element.get("class") or ""):
            status = _status_entry(element)
            pieces.append(
                {
                    "t": "status",
                    "name": status["name"],
                    "file": status["file"],
                    "url": status["url"],
                }
            )
            return
        if element.text:
            pieces.append({"t": "text", "text": element.text})
        for child in element:
            if child.tag in {"br", "p", "li"}:
                pieces.append({"t": "br"})
                if child.tag != "br":
                    walk(child)
                    pieces.append({"t": "br"})
            else:
                walk(child)
            if child.tail:
                pieces.append({"t": "text", "text": child.tail})

    walk(node)
    return pieces


def _merge_pieces(pieces: list[dict[str, str]]) -> list[dict[str, str]]:
    """合并相邻文本、折叠连续换行、去掉首尾换行。"""
    merged: list[dict[str, str]] = []
    for piece in pieces:
        if piece["t"] == "text":
            text = " ".join(piece["text"].split())
            if not text:
                continue
            if merged and merged[-1]["t"] == "text":
                merged[-1] = {
                    "t": "text",
                    "text": f"{merged[-1]['text']} {text}".strip(),
                }
            else:
                merged.append({"t": "text", "text": text})
            continue
        if not merged or merged[-1]["t"] != "br":
            merged.append(piece)
    while merged and merged[-1]["t"] == "br":
        merged.pop()
    return merged


def _description(
    row: lxml.html.HtmlElement,
) -> tuple[str, list[dict[str, str]], list[dict[str, str]]]:
    """中文效果文本 + 文本里内联的状态 + 保序片段。"""
    node = _first(row, ".//div[contains(@class,'ability-desc')]//div[@class='content']")
    if node is None:
        return "", [], []
    segments = _merge_pieces(_collect_pieces(node))
    statuses = [
        {key: value for key, value in piece.items() if key != "t"}
        for piece in segments
        if piece["t"] == "status"
    ]
    parts: list[str] = []
    for piece in segments:
        if piece["t"] == "text":
            parts.append(piece["text"])
        elif piece["t"] == "br":
            parts.append("\n")
        else:
            parts.append(piece["name"])
    desc = "\n".join(
        line.strip() for line in "".join(parts).split("\n") if line.strip()
    )
    return desc, statuses, segments


def _row_ability(row: lxml.html.HtmlElement, kind: str, sort: int) -> Ability:
    name_chs, name_jp = _names(row)
    desc, statuses, segments = _description(row)
    cooldown, levels = _cooldown(row)
    icon_file, icon_url = _icon(row)
    return Ability(
        kind=kind,
        sort=sort,
        variant=row.get("id") or "",
        name_chs=name_chs,
        name_jp=name_jp,
        icon_file=icon_file,
        icon_url=icon_url,
        cooldown=cooldown,
        cooldown_levels=levels,
        desc=desc,
        segments=segments,
        statuses=statuses,
    )


def _ability_table(heading: lxml.html.HtmlElement) -> Any:
    """标题节点之后、遇到下一个 h2/h3 之前的 ``div.ability-table``。"""
    node = heading.getnext()
    while node is not None:
        classes = node.get("class") or ""
        if node.tag == "div" and "ability-table" in classes:
            return node
        if node.tag in {"h2", "h3"}:
            return None
        node = node.getnext()
    return None


def parse_abilities(html: str) -> dict[str, list[Ability]]:
    """解析角色页，返回 ``{ougi: [...], skill: [...], passive: [...]}``。"""
    doc = lxml.html.fromstring(html)
    result: dict[str, list[Ability]] = {kind: [] for kind in SECTION_KINDS.values()}
    for span in doc.xpath("//span[contains(@class,'mw-headline')]"):
        # 直接读 span/@id 会拿到 lxml 转义过的 '.E5.A5...'，用标题文本更稳
        title = _norm(span.text_content())
        kind = SECTION_KINDS.get(title)
        if kind is None:
            continue
        heading = span.getparent()
        if heading is None:
            continue
        table = _ability_table(heading)
        if table is None:
            continue
        rows = [
            row
            for row in table.xpath("./div[contains(@class,'ability-table-row')]")
            if "table-header" not in (row.get("class") or "")
        ]
        result[kind] = [
            _row_ability(row, kind, index) for index, row in enumerate(rows, start=1)
        ]
    return result


def abilities_to_json(
    payload: dict[str, list[Ability]],
) -> dict[str, list[dict[str, Any]]]:
    """转成可 JSON 化的结构（写进 ``records.json`` 后再入数据库）。"""
    return {
        kind: [ability.to_dict() for ability in items]
        for kind, items in payload.items()
    }
