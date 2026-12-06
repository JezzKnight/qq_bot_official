"""入库参数：jsonb 列必须交给连接池 codec，不能自己 json.dumps。"""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import Any

from huijiwiki.db import _character_row, save_boss, save_job


class _Conn:
    def __init__(self) -> None:
        self.boss_params: tuple[Any, ...] | None = None
        self.job_params: tuple[Any, ...] | None = None

    async def execute(self, _sql: str, *args: Any) -> None:
        if "INSERT INTO gbf_boss" in _sql:
            self.boss_params = args
        elif "INSERT INTO gbf_job" in _sql:
            self.job_params = args

    async def executemany(
        self, _sql: str, _rows: list[tuple[Any, ...]]
    ) -> None:
        return None

    @asynccontextmanager
    async def transaction(self):
        yield


class _Pool:
    def __init__(self, conn: _Conn) -> None:
        self.conn = conn

    @asynccontextmanager
    async def acquire(self):
        yield self.conn


def test_character_row_keeps_tag_counts_as_dict() -> None:
    row = _character_row({"id": 1, "tag_counts": {"回复": 2}})
    assert row[-1] == {"回复": 2}


async def test_save_boss_passes_json_objects_to_codec() -> None:
    conn = _Conn()
    await save_boss(
        _Pool(conn),
        "Boss/x",
        "x",
        {"weak_resist": ["重力", "魅惑"], "info": {"门票": "x"}, "actions": []},
    )
    assert conn.boss_params is not None
    assert conn.boss_params[7] == ["重力", "魅惑"]
    assert conn.boss_params[14] == {"门票": "x"}


async def test_save_job_passes_info_object_to_codec() -> None:
    conn = _Conn()
    await save_job(_Pool(conn), "剑圣", {"info": {"说明": "x"}, "skills": []})
    assert conn.job_params is not None
    assert conn.job_params[10] == {"说明": "x"}
