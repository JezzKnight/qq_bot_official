"""取表兜底：``action=raw`` 返回空 body 时回落到 api.php。"""

from __future__ import annotations

import json

import pytest

from huijiwiki.adapter import CatalogSpec, GameSpec, ImageRule
from huijiwiki.build import _fetch_page
from huijiwiki.client import RawPage, WikiError
from huijiwiki.config import BuildLayout


class _StubClient:
    def __init__(self, raw: bytes, content: str | None = None) -> None:
        self._raw = raw
        self._content = content
        self.fallback_calls = 0

    async def get_raw(
        self,
        _page: str,
        *,
        last_modified: str | None = None,  # noqa: ARG002 - 只验证调用参数
    ) -> RawPage:
        return RawPage(
            status=200,
            body=self._raw,
            last_modified="Mon, 01 Dec 2025 00:00:00 GMT",
            etag=None,
        )

    async def get_page_content(self, _page: str) -> str:
        self.fallback_calls += 1
        if self._content is None:
            msg = "拿不到"
            raise WikiError(msg)
        return self._content


def _spec() -> GameSpec:
    return GameSpec(
        key="t",
        host="https://example.invalid",
        title="测试",
        catalogs={
            "c": CatalogSpec(
                key="c", table_page="Data:测试.tabx", record_file="c.json"
            )
        },
        parse_page=lambda _key, _payload: {"ok": True},
        record_id_field="id",
        image_rule=ImageRule(prefix="M_", pattern=r"^M_(\d+)\.jpg$", id_from_match=1),
    )


@pytest.mark.asyncio
async def test_empty_raw_body_falls_back_to_api(tmp_path) -> None:
    layout = BuildLayout(root=tmp_path)
    layout.ensure_dirs()
    client = _StubClient(
        b"", json.dumps({"license": "CC0", "data": []})
    )
    payload, _page = await _fetch_page(
        client, layout, "c", "Data:测试.tabx", None, force=False
    )
    assert client.fallback_calls == 1
    assert json.loads(payload)["license"] == "CC0"


@pytest.mark.asyncio
async def test_fallback_failure_reuses_cache(tmp_path) -> None:
    layout = BuildLayout(root=tmp_path)
    layout.ensure_dirs()
    (layout.raw_dir / "c.tabx").write_bytes(b'{"license": "cached"}')
    client = _StubClient(b"<html>challenge</html>", None)
    payload, _page = await _fetch_page(
        client, layout, "c", "Data:测试.tabx", None, force=False
    )
    assert json.loads(payload)["license"] == "cached"
