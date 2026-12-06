"""把一天的更新记录画成一张速报图。

一问一答的「今天更新了什么」用文字 + 几张缩略图有点散，画成一张 900 宽的竖版
速报更直观：日期、分类、每个条目的缩略图与属性都排在同一张图里。

字体用系统里能找到的中文字体（Windows 的 Noto Sans SC 变量字体、微软雅黑、
黑体）；服务器上没有中文字体时由调用方退回「文字 + 缩略图」的老路径。
"""

from __future__ import annotations

import io
import os
from datetime import date as _date
from functools import lru_cache
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFilter, ImageFont

#: 画布宽度与边距
WIDTH = 900
PAD = 56

#: 深色底与文字色
BG = (12, 15, 21)
TEXT = (240, 243, 248)
MUTED = (150, 158, 172)
FAINT = (96, 104, 118)
LINE = (44, 50, 62)
CHIP_BG = (30, 35, 45)

#: 属性色（与卡片、状态图标保持同一套）
ELEMENT_COLORS = {
    "火": (255, 107, 74),
    "水": (76, 154, 255),
    "土": (201, 154, 91),
    "风": (63, 191, 143),
    "光": (242, 201, 76),
    "暗": (155, 123, 255),
}
DEFAULT_COLOR = (120, 132, 150)

#: 分类标题的补全（wiki 上的分类名不统一）
SECTION_TITLES = {
    "新角色": "新角色",
    "新武器": "新武器",
    "新召唤石": "新召唤石",
    "新摹写技能": "新摹写技能",
    "平衡性调整": "平衡性调整",
    "新活动": "新活动",
}

#: 条目标签里值得单独标出的武器系列
TAGS = ("活动", "圣诞节", "泳装浴衣", "万圣节", "讨灭", "高难度")

#: 版面参数
HEADER_H = 248
SECTION_GAP = 24
TITLE_H = 56
ITEM_H = 102
TEXT_H = 62
MAX_ROWS_PER_SECTION = 10
FOOTER_H = 86
THUMB_SIZE = (168, 94)

FONT_CANDIDATES = (
    "/mnt/c/Windows/Fonts/NotoSansSC-VF.ttf",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
    "/mnt/c/Windows/Fonts/msyhbd.ttc",
    "/mnt/c/Windows/Fonts/msyh.ttc",
    "/mnt/c/Windows/Fonts/simhei.ttf",
)


def font_file() -> Path | None:
    """找一份支持中文的字体文件；环境变量 ``GBF_NEWS_FONT`` 优先。"""
    candidates = []
    custom = os.environ.get("GBF_NEWS_FONT")
    if custom:
        candidates.append(custom)
    candidates.extend(FONT_CANDIDATES)
    for candidate in candidates:
        path = Path(candidate)
        if path.is_file():
            return path
    return None


@lru_cache(maxsize=32)
def _font(
    size: int, *, bold: bool = False
) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    path = font_file()
    if path is None:
        return ImageFont.load_default()
    font = ImageFont.truetype(str(path), size)
    if bold and hasattr(font, "set_variation_by_name"):
        for name in ("Bold", "Black", "SemiBold"):
            try:
                font.set_variation_by_name(name)
            except (OSError, ValueError):
                continue
            return font
    return font


def _text_width(draw: ImageDraw.ImageDraw, text: str, font: Any) -> int:
    return int(draw.textlength(text, font=font))


def _cover(image: Image.Image, size: tuple[int, int], radius: int) -> Image.Image:
    """按 cover 方式裁图并压成圆角。"""
    width, height = size
    scale = max(width / image.width, height / image.height)
    resized = image.resize(
        (max(1, round(image.width * scale)), max(1, round(image.height * scale))),
        Image.Resampling.LANCZOS,
    )
    left = (resized.width - width) // 2
    top = (resized.height - height) // 2
    cropped = resized.crop((left, top, left + width, top + height)).convert("RGB")
    mask = Image.new("L", (width, height), 0)
    ImageDraw.Draw(mask).rounded_rectangle(
        (0, 0, width - 1, height - 1), radius, fill=255
    )
    output = Image.new("RGBA", (width, height))
    output.paste(cropped, (0, 0), mask)
    return output


def _placeholder(
    size: tuple[int, int], color: tuple[int, int, int], initial: str
) -> Image.Image:
    width, height = size
    image = Image.new("RGBA", size)
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle((0, 0, width - 1, height - 1), 12, fill=(*color, 46))
    draw.text(
        (width // 2, height // 2),
        initial,
        font=_font(height // 2, bold=True),
        fill=(*color, 210),
        anchor="mm",
    )
    return image


def _item_color(item: dict[str, Any]) -> tuple[int, int, int]:
    return ELEMENT_COLORS.get(item.get("element") or "", DEFAULT_COLOR)


def _item_name(item: dict[str, Any]) -> str:
    if item["kind"] == "misc":
        count = int(item.get("count") or 1)
        label = str(item.get("label") or "")
        return f"{label}（{count} 张）" if label else f"{count} 张"
    if item.get("resolved") and item.get("name"):
        return str(item["name"])
    hint = item.get("name_hint")
    if hint:
        return str(hint)
    label = item.get("label") or f"{item.get('kind', '')} {item.get('id', '')}"
    return f"待补全（{label}）"


def _item_meta(item: dict[str, Any]) -> str:
    parts = [
        value
        for value in (
            item.get("element") or "",
            item.get("rarity") or "",
            item.get("weapon_kind") or "",
            item.get("tag") or "",
            item.get("character") or "",
        )
        if value
    ]
    return " · ".join(parts)


def _item_tag(item: dict[str, Any]) -> str:
    category = item.get("category") or ""
    if item.get("kind") == "skin":
        return str(category)
    return category if category in TAGS else ""


def _weekday(value: str) -> str:
    names = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")
    try:
        return names[_date.fromisoformat(value).weekday()]
    except ValueError:
        return ""


def _visible_items(
    sections: list[dict[str, Any]],
) -> list[tuple[str, list[dict[str, Any]], int]]:
    blocks: list[tuple[str, list[dict[str, Any]], int]] = []
    for section in sections:
        items = list(section["items"])
        total = len(items)
        if total > MAX_ROWS_PER_SECTION:
            rest = total - MAX_ROWS_PER_SECTION
            items = items[:MAX_ROWS_PER_SECTION]
            items.append(
                {
                    "kind": "text",
                    "id": None,
                    "name": f"其余 {rest} 个未展开",
                    "text": True,
                    "resolved": True,
                    "count": 1,
                }
            )
        if items:
            blocks.append((section["title"], items, total))
    return blocks


_TEXT_KINDS = {"raid", "job", "quest", "text", "misc"}


def _is_text_row(item: dict[str, Any]) -> bool:
    return (
        bool(item.get("text")) or item["kind"] in _TEXT_KINDS or item.get("id") is None
    )


def _row_height(item: dict[str, Any]) -> int:
    return TEXT_H if _is_text_row(item) else ITEM_H


def _fit_name(draw: ImageDraw.ImageDraw, text: str, width: int) -> str:
    font = _font(29, bold=True)
    if _text_width(draw, text, font) <= width:
        return text
    clipped = text
    while clipped and _text_width(draw, clipped + "…", font) > width:
        clipped = clipped[:-1]
    return clipped + "…"


def _draw_header(draw: ImageDraw.ImageDraw, day: dict[str, Any]) -> None:
    draw.text(
        (PAD, 56),
        "B L U E   F A N T A S Y   ·   D A I L Y",
        font=_font(19, bold=True),
        fill=MUTED,
    )
    pretty = day["date"].replace("-", ".")
    date_font = _font(64, bold=True)
    draw.text((PAD - 2, 84), pretty, font=date_font, fill=TEXT)
    draw.text(
        (PAD + _text_width(draw, pretty, date_font) + 18, 118),
        _weekday(day["date"]),
        font=_font(21),
        fill=MUTED,
    )
    draw.text((PAD, 178), "更 新 速 报", font=_font(24, bold=True), fill=MUTED)
    draw.line((PAD, HEADER_H - 8, WIDTH - PAD, HEADER_H - 8), fill=LINE, width=1)


def _draw_item(
    canvas: Image.Image,
    draw: ImageDraw.ImageDraw,
    item: dict[str, Any],
    thumb: bytes | None,
    y: int,
) -> None:
    width, _ = THUMB_SIZE
    if thumb:
        try:
            picture = _cover(Image.open(io.BytesIO(thumb)), THUMB_SIZE, 12)
        except (OSError, ValueError):
            picture = _placeholder(THUMB_SIZE, _item_color(item), _item_name(item)[:1])
    else:
        picture = _placeholder(THUMB_SIZE, _item_color(item), _item_name(item)[:1])
    canvas.paste(picture, (PAD, y), picture)

    text_x = PAD + width + 22
    tag = _item_tag(item)
    tag_font = _font(17, bold=True)
    tag_w = _text_width(draw, tag, tag_font) + 20 if tag else 0
    name_room = WIDTH - PAD - text_x - tag_w - (16 if tag else 0)
    draw.text(
        (text_x, y + 12),
        _fit_name(draw, _item_name(item), name_room),
        font=_font(29, bold=True),
        fill=TEXT,
    )

    meta = _item_meta(item)
    if meta:
        draw.text((text_x, y + 54), meta, font=_font(20), fill=MUTED)

    if tag:
        chip_x = WIDTH - PAD - tag_w
        chip_y = y + 46
        color = _item_color(item)
        draw.rounded_rectangle(
            (chip_x, chip_y, chip_x + tag_w, chip_y + 30),
            radius=15,
            fill=CHIP_BG,
            outline=color,
            width=1,
        )
        draw.text(
            (chip_x + 10, chip_y + 16), tag, font=tag_font, fill=color, anchor="lm"
        )


def _wrap(draw: ImageDraw.ImageDraw, text: str, font: Any, width: int) -> list[str]:
    lines: list[str] = []
    current = ""
    for char in text:
        if _text_width(draw, current + char, font) > width:
            lines.append(current)
            current = char
        else:
            current += char
    if current:
        lines.append(current)
    return lines


def _draw_text_row(draw: ImageDraw.ImageDraw, item: dict[str, Any], y: int) -> None:
    """没有缩略图的条目（皮肤/职业/副本/说明）画成一行带圆点的文字。"""
    color = _item_color(item)
    dot_y = y + 22
    draw.ellipse((PAD + 6, dot_y - 5, PAD + 16, dot_y + 5), fill=color)
    font = _font(24)
    text = _item_name(item)
    tag = _item_tag(item)
    room = WIDTH - PAD * 2 - 40 - (_text_width(draw, tag, _font(18)) + 24 if tag else 0)
    lines = _wrap(draw, text, font, room)[:2]
    for index, line in enumerate(lines):
        draw.text((PAD + 34, y + 12 + index * 30), line, font=font, fill=TEXT)
    if tag:
        tag_font = _font(18, bold=True)
        tag_w = _text_width(draw, tag, tag_font) + 20
        chip_x = WIDTH - PAD - tag_w
        draw.rounded_rectangle(
            (chip_x, y + 20, chip_x + tag_w, y + 48),
            radius=14,
            fill=CHIP_BG,
            outline=color,
            width=1,
        )
        draw.text((chip_x + 10, y + 34), tag, font=tag_font, fill=color, anchor="lm")


def _draw_footer(draw: ImageDraw.ImageDraw, height: int) -> None:
    y = height - FOOTER_H + 30
    draw.line((PAD, y - 18, WIDTH - PAD, y - 18), fill=LINE, width=1)
    draw.text((PAD, y), "数据来源  gbf.huijiwiki.com", font=_font(18), fill=FAINT)
    note = "每日更新记录 · 仅供查询"
    draw.text(
        (WIDTH - PAD - _text_width(draw, note, _font(18)), y),
        note,
        font=_font(18),
        fill=FAINT,
    )


def render_news_card(
    day: dict[str, Any],
    thumbs: dict[tuple[str, int], bytes] | None = None,
) -> bytes:
    """把 ``read_news`` 的结果画成 PNG。"""
    thumbs = thumbs or {}
    blocks = _visible_items(day["sections"])
    height = HEADER_H + sum(
        TITLE_H + sum(_row_height(item) for item in items) + SECTION_GAP
        for _, items, _ in blocks
    )
    height = max(height + FOOTER_H, 520)

    canvas = Image.new("RGB", (WIDTH, height), BG)
    draw = ImageDraw.Draw(canvas)

    accent = _item_color(blocks[0][1][0]) if blocks else DEFAULT_COLOR
    glow = Image.new("L", (WIDTH, height), 0)
    ImageDraw.Draw(glow).ellipse((-260, -300, 760, 500), fill=64)
    canvas.paste(
        Image.new("RGB", (WIDTH, height), accent),
        (0, 0),
        glow.filter(ImageFilter.GaussianBlur(120)),
    )

    _draw_header(draw, day)

    y = HEADER_H
    for title, items, total in blocks:
        display = SECTION_TITLES.get(title, title)
        title_font = _font(30, bold=True)
        draw.text((PAD, y), display, font=title_font, fill=TEXT)
        draw.text(
            (PAD + _text_width(draw, display, title_font) + 12, y + 8),
            f"{total}",
            font=_font(20),
            fill=FAINT,
        )
        draw.line((PAD, y + 46, WIDTH - PAD, y + 46), fill=LINE, width=1)
        y += TITLE_H
        for item in items:
            if _is_text_row(item):
                _draw_text_row(draw, item, y)
            else:
                _draw_item(
                    canvas, draw, item, thumbs.get((item["kind"], int(item["id"]))), y
                )
            y += _row_height(item)
        y += SECTION_GAP

    _draw_footer(draw, height)

    buffer = io.BytesIO()
    canvas.save(buffer, format="PNG", optimize=True)
    return buffer.getvalue()
