"""``Data:xxx.tabx`` 解析：把灰机的表格 JSON 变成行记录。

灰机导出的 .tabx 有两种行形态：字典行（早期表）与数组行（列名在
``schema.fields``）；首行偶尔是「类型行」（单元格是「数值/字符串」占位），
按 id 是否为整数剔除。
"""

from __future__ import annotations

import json
import re
from typing import Any

_DATE_PREFIX = re.compile(r"^##")
_WIKILINK = re.compile(r"\[\[(?:[^|\]]*\|)?([^\]]+)\]\]")


class TableError(ValueError):
    """表格内容不是预期的 .tabx JSON。"""


def parse_tabx(payload: bytes, *, numeric_id: bool = True) -> list[dict[str, str]]:
    """解析 ``Data:xxx.tabx`` 的 raw JSON，返回已清洗的行记录。

    ``numeric_id=False`` 用于 id 不是纯数字的表（如职业表的 ``100001_sw``）。
    """
    try:
        doc = json.loads(payload)
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        msg = f".tabx 不是合法 JSON：{exc}"
        raise TableError(msg) from exc
    rows = doc.get("data")
    if not isinstance(rows, list) or not rows:
        msg = ".tabx 缺少 data 数组"
        raise TableError(msg)
    fields = [
        str(field.get("name", ""))
        for field in (doc.get("schema") or {}).get("fields", [])
        if isinstance(field, dict)
    ]
    parsed: list[dict[str, str]] = []
    for row in rows:
        mapped = _row_to_dict(row, fields)
        if mapped is None:
            continue
        if numeric_id and not clean_cell(mapped.get("id", "")).isdigit():
            continue
        parsed.append({key: clean_cell(value) for key, value in mapped.items()})
    return parsed


def _row_to_dict(row: object, fields: list[str]) -> dict[str, object] | None:
    if isinstance(row, dict):
        return row
    if isinstance(row, list) and fields:
        return dict(zip(fields, row, strict=False))
    return None


def clean_cell(value: Any) -> str:
    """去掉单元格里的日期前缀与 wikitext 链接，保留纯文本。"""
    if value is None:
        return ""
    text = str(value).strip()
    return _DATE_PREFIX.sub("", _WIKILINK.sub(r"\1", text)).strip()
