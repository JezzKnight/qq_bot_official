"""更新速报图的渲染测试（没有中文字体时整体跳过）。"""

from __future__ import annotations

import io

import pytest
from PIL import Image

from qq_bot.gbf.news_card import font_file, render_news_card

pytestmark = pytest.mark.skipif(font_file() is None, reason="没有中文字体")


def _jpg(width: int = 280, height: int = 160) -> bytes:
    image = Image.new("RGB", (width, height), (200, 120, 60))
    buffer = io.BytesIO()
    image.save(buffer, format="JPEG")
    return buffer.getvalue()


def _day(items: list[dict[str, object]]) -> dict[str, object]:
    return {
        "date": "2026-11-30",
        "sections": [
            {"title": "新角色", "items": items},
        ],
    }


def test_renders_png_with_thumbnail() -> None:
    items = [
        {
            "kind": "character",
            "id": 3040687000,
            "count": 1,
            "label": "",
            "resolved": True,
            "name": "拉",
            "element": "风",
            "rarity": "SSR",
            "title": "聖夜の光陽",
        }
    ]
    png = render_news_card(_day(items), {("character", 3040687000): _jpg()})
    assert png.startswith(b"\x89PNG")
    image = Image.open(io.BytesIO(png))
    assert image.width == 900
    assert image.height > 500


def test_unresolved_item_uses_placeholder() -> None:
    items = [
        {
            "kind": "weapon",
            "id": 1040622800,
            "count": 1,
            "label": "1040622800",
            "resolved": False,
            "category": "圣诞节",
        }
    ]
    png = render_news_card(_day(items))
    assert png.startswith(b"\x89PNG")


def test_empty_day_renders_placeholder_size() -> None:
    png = render_news_card({"date": "2026-11-30", "sections": []})
    image = Image.open(io.BytesIO(png))
    assert image.height >= 520
