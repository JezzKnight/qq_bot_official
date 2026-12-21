"""Offline regressions for explicit-@ group perception/search (no DB/network)."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock

from nonebot.adapters.qq import (
    GroupAtMessageCreateEvent,
    GroupMessageCreateEvent,
)
from nonebot.adapters.qq.models.qq import (
    GroupMemberAuthor,
    PostGroupMessagesReturn,
)

from qq_bot.ai.model_registry import get_registry
from qq_bot.ai.openai_client import OpenaiCompatClient
from qq_bot.ai.types import ChatMessage, ChatResponse
from qq_bot.chat import turn as turn_mod
from qq_bot.chat.group_context import pack_group_payload
from qq_bot.chat.perception import (
    GroupPerceptionRunner,
    PerceptionOutcome,
    QueryPlan,
    build_clusters,
    choose_cluster_representatives,
    compress_candidate,
    enforce_total_budget,
    near_duplicate,
    normalize_url,
    parse_perception_output,
)
from qq_bot.chat.perception_config import get_perception_config
from qq_bot.memory.assembler import ContextParts
from qq_bot.memory.token_est import estimate_tokens
from qq_bot.platform.ports import Incoming, PlatformCaps
from qq_bot.platform.qqbot.sampling import (
    AtReplaySampler,
    AtSample,
    add_turn_perception,
    recording_replies,
)
from qq_bot.search.deepseek import DeepSeekSearchProvider
from qq_bot.search.types import SearchItem

if TYPE_CHECKING:
    import pytest


def _config(**overrides: Any) -> SimpleNamespace:
    values = {
        "model": "oc-deepseek-v41-flash",
        "timeout_sec": 0.2,
        "search_timeout_sec": 0.2,
        "memory_injection_enabled": False,
        "glossary_enabled": False,
        "max_context_tokens": 16384,
        "reply_typing_delay": False,
        "quote_reply_enabled": False,
        "quote_race_enabled": False,
        "name_rewrite_enabled": False,
        "query_markdown_enabled": False,
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def _plan(
    *queries: tuple[str, str, str],
) -> str:
    return json.dumps(
        {
            "intent": "查明用户询问的公开信息",
            "need_search": True,
            "reason": "需要外部事实",
            "queries": [
                {"query": q, "purpose": p, "content_mode": mode}
                for q, p, mode in queries
            ],
        },
        ensure_ascii=False,
    )


class FakePerceptionClient:
    def __init__(
        self, content: str = "", *, error: str | None = None, delay: float = 0
    ) -> None:
        self.content = content
        self.error = error
        self.delay = delay
        self.calls: list[dict[str, Any]] = []

    async def chat(self, **kwargs: Any) -> ChatResponse:
        self.calls.append(kwargs)
        if self.delay:
            await asyncio.sleep(self.delay)
        return ChatResponse(
            content=self.content,
            error=self.error,
            prompt_tokens=11,
            cached_tokens=3,
            completion_tokens=7,
        )


class FakeProvider:
    def __init__(self, handler: Any) -> None:
        self.handler = handler
        self.calls: list[dict[str, Any]] = []

    async def search(
        self,
        query: str,
        *,
        count: int = 5,
        need_content: bool = False,
        ori_question: str = "",
        time_range: str | None = None,
    ) -> list[SearchItem]:
        self.calls.append(
            {
                "query": query,
                "count": count,
                "need_content": need_content,
                "ori_question": ori_question,
                "time_range": time_range,
            }
        )
        result = self.handler(query, need_content)
        if asyncio.iscoroutine(result):
            result = await result
        return result


def _item(
    index: int,
    *,
    host: str = "example.com",
    kind: str = "summary",
    title: str = "",
) -> SearchItem:
    return SearchItem(
        title=title or f"来源 {index}",
        url=f"https://{host}/article/{index}",
        content=f"第{index}条来源的摘要内容，包含公开资料与日期。",
        published_date="2026-12-19",
        source="fake",
        content_kind=kind,
    )


async def _run(
    outcome_content: str,
    provider: FakeProvider | None,
    *,
    trigger_text: str = "当前问题",
    config: SimpleNamespace | None = None,
    client: FakePerceptionClient | None = None,
) -> tuple[PerceptionOutcome, FakePerceptionClient, FakeProvider | None]:
    fake_client = client or FakePerceptionClient(outcome_content)
    runner = GroupPerceptionRunner(
        client_factory=AsyncMock(return_value=fake_client),
        provider_factory=lambda _config: provider,
    )
    payload = {
        "session": {"group_id": "g", "time": "2026-12-20T00:00:00+00:00"},
        "participants": {"u1": {"name": "甲", "kind": "human"}},
        "recent_messages": [
            {
                "id": "m1",
                "sender_id": "u1",
                "time": "2026-12-20T00:00:00+00:00",
                "text": "历史消息",
                "mentions": [],
                "reply_to": None,
                "media": [],
                "media_notes": [],
            }
        ],
        "trigger": {"id": "current", "sender_id": "u1", "text": trigger_text},
    }
    outcome = await runner.run(
        payload, trigger_text=trigger_text, config=config or _config()
    )
    return outcome, fake_client, provider


def test_perception_config_defaults_and_registry() -> None:
    assert "oc-deepseek-v41-flash" in get_registry().names()
    cfg = get_perception_config()
    assert cfg.enabled is False
    assert cfg.model == "oc-deepseek-v41-flash"
    assert cfg.timeout_sec == 15.0
    assert cfg.search_timeout_sec == 10.0


def test_perception_config_yaml_values_are_used(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    import qq_bot.chat.perception_config as config_mod

    custom = tmp_path / "perception.yaml"
    custom.write_text(
        "enabled: true\nmodel: custom-model\ntimeout_sec: 7\nsearch_timeout_sec: 4\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(config_mod, "DEFAULT_CONFIG_FILE", custom)
    monkeypatch.delenv("GROUP_PERCEPTION_ENABLED", raising=False)
    monkeypatch.delenv("GROUP_PERCEPTION_MODEL", raising=False)
    monkeypatch.delenv("GROUP_PERCEPTION_TIMEOUT_SEC", raising=False)
    monkeypatch.delenv("GROUP_PERCEPTION_SEARCH_TIMEOUT_SEC", raising=False)
    cfg = get_perception_config()
    assert cfg.enabled is True
    assert cfg.model == "custom-model"
    assert cfg.timeout_sec == 7.0
    assert cfg.search_timeout_sec == 4.0


def test_perception_config_env_override(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GROUP_PERCEPTION_ENABLED", "true")
    monkeypatch.setenv("GROUP_PERCEPTION_MODEL", "oc-deepseek-v41-flash")
    monkeypatch.setenv("GROUP_PERCEPTION_TIMEOUT_SEC", "4")
    monkeypatch.setenv("GROUP_PERCEPTION_SEARCH_TIMEOUT_SEC", "3")
    cfg = get_perception_config()
    assert cfg.enabled is True
    assert cfg.model == "oc-deepseek-v41-flash"
    assert cfg.timeout_sec == 4.0
    assert cfg.search_timeout_sec == 3.0


def test_parse_perception_output_validates_schema_and_caps_queries() -> None:
    raw = _plan(
        ("公开查询一", "方向一", "summary"),
        ("公开查询一", "重复", "body"),
        ("公开查询二", "方向二", "body"),
        ("公开查询三", "超出上限", "summary"),
    )
    parsed = parse_perception_output(raw)
    assert parsed is not None
    assert parsed["need_search"] is True
    assert [q["query"] for q in parsed["queries"]] == ["公开查询一", "公开查询二"]
    assert parsed["queries"][1]["content_mode"] == "body"

    assert parse_perception_output("不是 JSON") is None
    assert (
        parse_perception_output(
            json.dumps(
                {
                    "intent": "x",
                    "need_search": "true",
                    "reason": "y",
                    "queries": [],
                }
            )
        )
        is None
    )
    assert (
        parse_perception_output(
            json.dumps(
                {
                    "intent": "x",
                    "need_search": True,
                    "reason": "y",
                    "queries": [{"query": "q", "purpose": "p", "content_mode": "full"}],
                }
            )
        )
        is None
    )
    assert (
        parse_perception_output(
            json.dumps(
                {"intent": "", "need_search": False, "reason": "y", "queries": []}
            )
        )
        is None
    )


async def test_perception_request_is_compact_low_temp_and_single_attempt() -> None:
    provider = FakeProvider(lambda _q, _need: [])
    outcome, client, _ = await _run(
        json.dumps(
            {
                "intent": "只是聊天",
                "need_search": False,
                "reason": "上下文已足够",
                "queries": [],
            },
            ensure_ascii=False,
        ),
        provider,
    )
    assert outcome.status == "ok"
    assert outcome.search_status == "not_requested"
    assert provider is not None and provider.calls == []
    assert len(client.calls) == 1
    kwargs = client.calls[0]
    assert kwargs["session_id"] == "group_perception"
    assert kwargs["temperature"] == 0.2
    assert kwargs["reasoning_effort"] == "none"
    assert kwargs["max_retries"] == 1
    assert kwargs["model"] == "deepseek-v4.1-flash"
    assert kwargs["messages"][0].content.startswith("# 群聊前置感知")


async def test_perception_bad_json_error_and_empty_plan_are_unavailable() -> None:
    provider = FakeProvider(lambda _q, _need: [])
    bad, _, _ = await _run("not json", provider)
    assert bad.status == "unavailable"
    assert bad.error_kind == "invalid_output"
    assert bad.search_status == "unavailable"
    assert provider is not None and provider.calls == []

    error_client = FakePerceptionClient(error="provider down")
    error, _, _ = await _run("", provider, client=error_client)
    assert error.status == "unavailable"
    assert error.error_kind == "model_error"
    assert error.search_status == "unavailable"
    assert provider.calls == []

    empty_plan, _, _ = await _run(
        json.dumps(
            {
                "intent": "需要查",
                "need_search": True,
                "reason": "要查",
                "queries": [],
            }
        ),
        provider,
    )
    assert empty_plan.status == "unavailable"
    assert empty_plan.error_kind == "empty_plan"
    assert empty_plan.search_status == "unavailable"
    assert provider.calls == []


async def test_perception_timeout_does_not_search() -> None:
    provider = FakeProvider(lambda _q, _need: [])
    client = FakePerceptionClient("{}", delay=0.2)
    outcome, _, _ = await _run(
        "", provider, config=_config(timeout_sec=0.02), client=client
    )
    assert outcome.status == "unavailable"
    assert outcome.error_kind == "timeout"
    assert outcome.search_status == "unavailable"
    assert provider is not None and provider.calls == []


async def test_two_routes_search_concurrently_once_count_three_and_truncate() -> None:
    started: list[str] = []
    gate = asyncio.Event()

    async def handler(query: str, need_content) -> list[SearchItem]:
        started.append(query)
        if len(started) == 2:
            gate.set()
        await asyncio.wait_for(gate.wait(), 1.0)
        return [
            _item(
                f"{query}-{i}",
                host=f"example{i}.com",
                kind="body" if need_content else "summary",
            )
            for i in range(5)
        ]

    provider = FakeProvider(handler)
    content = _plan(
        ("公开查询一", "方向一", "summary"),
        ("公开查询二", "方向二", "body"),
    )
    outcome, _, _ = await _run(content, provider, trigger_text="私有昵称 uid-秘密")
    assert outcome.status == "ok"
    assert outcome.search_status == "retrieved"
    assert provider is not None
    assert len(provider.calls) == 2
    assert len(started) == 2
    assert all(call["count"] == 3 for call in provider.calls)
    assert all(call["ori_question"] == "" for call in provider.calls)
    assert "uid-秘密" not in json.dumps(provider.calls, ensure_ascii=False)
    assert [call["need_content"] for call in provider.calls] == [False, True]
    assert len(outcome.routes) == 2
    assert [len(route.candidates) for route in outcome.routes] == [3, 3]
    assert len(outcome.candidates) == 6
    assert outcome.search_ms >= 0
    assert {source["query_ids"][0] for source in outcome.sources} == {"q1", "q2"}
    assert {source["content_kind"] for source in outcome.sources} == {
        "summary",
        "body",
    }
    assert len(outcome.sources) == 6


async def test_one_route_failure_or_timeout_is_partial_and_keeps_success() -> None:
    def handler(query: str, _need_content) -> list[SearchItem]:
        if query == "失败路线":
            raise RuntimeError("boom")
        return [_item(1), _item(2)]

    provider = FakeProvider(handler)
    content = _plan(
        ("失败路线", "方向一", "summary"), ("成功路线", "方向二", "summary")
    )
    outcome, _, _ = await _run(content, provider)
    assert outcome.status == "ok"
    assert outcome.search_status == "partial"
    assert [route.status for route in outcome.routes] == ["error", "ok"]
    assert len(outcome.sources) == 2
    assert "失败路线" in outcome.search_error

    async def slow_or_ok(query: str, _need) -> list[SearchItem]:
        if query == "超时路线":
            await asyncio.sleep(0.2)
        return [_item(1)]

    slow_provider = FakeProvider(slow_or_ok)
    timeout_content = _plan(
        ("超时路线", "方向一", "summary"), ("成功路线", "方向二", "summary")
    )
    timed, _, _ = await _run(
        timeout_content,
        slow_provider,
        config=_config(search_timeout_sec=0.02),
    )
    assert timed.search_status == "partial"
    assert timed.routes[0].status == "timeout"
    assert timed.routes[1].status == "ok"
    assert slow_provider.calls and len(slow_provider.calls) == 2
    assert len(timed.sources) == 1


async def test_all_routes_fail_or_empty_without_extra_search() -> None:
    def fail(_query: str, _need) -> list[SearchItem]:
        raise RuntimeError("down")

    failing = FakeProvider(fail)
    content = _plan(("路线一", "方向一", "summary"), ("路线二", "方向二", "body"))
    outcome, _, _ = await _run(content, failing)
    assert outcome.search_status == "unavailable"
    assert outcome.sources == []
    assert failing.calls and len(failing.calls) == 2
    assert all(route.status == "error" for route in outcome.routes)

    empty_provider = FakeProvider(lambda _q, _need: [])
    empty, _, _ = await _run(content, empty_provider)
    assert empty.search_status == "empty"
    assert empty.error_kind == "empty"
    assert empty_provider.calls and len(empty_provider.calls) == 2

    missing, _, _ = await _run(content, None)
    assert missing.search_status == "unavailable"
    assert missing.routes[0].status == "error"
    assert "DEEPSEEK_API_KEY" in missing.search_error


def test_normalize_url_keeps_identity_and_drops_only_tracking() -> None:
    normalized = normalize_url(
        "HTTPS://Example.COM:443/a//b/?utm_source=x&b=2&id=7&a=1#Frag"
    )
    assert normalized == "https://example.com:443/a/b?a=1&b=2&id=7#frag"
    assert normalize_url("https://a.com/p?fbclid=1&gclid=2&q=3") == (
        "https://a.com/p?q=3"
    )


def test_normalize_url_preserves_semantic_selectors_and_host_scoped_rand() -> None:
    semantic = (
        "https://forum.example/view?from=hot&ref=42&referrer=sidebar"
        "&rand=9&id=7&page=2#reply-3"
    )
    assert normalize_url(semantic) == (
        "https://forum.example/view?from=hot&id=7&page=2&rand=9&ref=42"
        "&referrer=sidebar#reply-3"
    )
    assert normalize_url(
        "https://forum.example/view?from=hot&ref=42&referrer=sidebar"
        "&rand=9&id=7&page=2&utm_source=x#reply-3"
    ) == (
        "https://forum.example/view?from=hot&id=7&page=2&rand=9&ref=42"
        "&referrer=sidebar#reply-3"
    )
    assert not near_duplicate(
        {"url": semantic, "text": "甲" * 120},
        {
            "url": semantic.replace("from=hot", "from=new"),
            "text": "甲" * 120,
        },
    )
    assert normalize_url("https://bbs.nga.cn/read.php?tid=1&rand=123&page=2") == (
        "https://bbs.nga.cn/read.php?page=2&tid=1"
    )
    assert normalize_url("https://nga.cn/read.php?tid=1&rand=abc") == (
        "https://nga.cn/read.php?tid=1"
    )
    assert normalize_url("https://example.com/a?rand=keep") == (
        "https://example.com/a?rand=keep"
    )
    assert normalize_url("https://notnga.cn/a?rand=keep") == (
        "https://notnga.cn/a?rand=keep"
    )


def test_near_duplicate_is_conservative_for_ids_pages_and_titles() -> None:
    long_a = "".join(chr(0x4E00 + i) for i in range(120))
    long_b = long_a + "补充尾部"
    c1 = {"url": "https://news.example/a?id=1", "title": "同题", "text": long_a}
    c2 = {"url": "https://news.example/a?id=2", "title": "同题", "text": long_a}
    page1 = {"url": "https://forum.example/t?tid=1&page=1", "text": long_a}
    page2 = {"url": "https://forum.example/t?tid=1&page=2", "text": long_a}
    diff_frag = {"url": "https://news.example/a?id=1#sec2", "text": long_a}
    assert not near_duplicate(c1, c2)
    assert not near_duplicate(page1, page2)
    assert not near_duplicate(c1, diff_frag)
    assert near_duplicate(c1, {**c1, "url": "https://NEWS.example/a?utm_source=z&id=1"})
    assert near_duplicate(c1, {"url": "https://other.example/reprint", "text": long_b})
    assert not near_duplicate(
        {"url": "https://a.example/1", "title": "同题", "text": "短文本"},
        {"url": "https://b.example/2", "title": "同题", "text": "短文本"},
    )
    assert not near_duplicate(
        c1,
        {
            "url": "https://other.example/different",
            "text": "".join(chr(0x6000 + i) for i in range(120)),
        },
    )


def _candidate(  # noqa: PLR0913
    cid: str,
    url: str,
    text: str,
    *,
    kind: str = "summary",
    route_index: int = 0,
    rank: int = 1,
    query_ids: list[str] | None = None,
    title: str = "标题",
) -> dict[str, Any]:
    return {
        "candidate_id": cid,
        "route_index": route_index,
        "route_rank": rank,
        "title": title,
        "url": url,
        "text": text,
        "content_kind": kind,
        "published_date": "2026-12-19",
        "source": "fake",
        "score": 0.0,
        "query_ids": query_ids or ["q1"],
    }


def test_dedupe_clusters_keep_all_origins_and_queries_and_prefer_body() -> None:
    long_text = "".join(chr(0x4E00 + i) for i in range(120))
    candidates = [
        _candidate(
            "R1-1", "https://a.com/x?id=1&utm_source=1", "短摘要", query_ids=["q1"]
        ),
        _candidate(
            "R2-1",
            "https://a.com/x?id=1",
            long_text,
            kind="body",
            route_index=1,
            query_ids=["q2"],
        ),
        _candidate(
            "R2-2",
            "https://a.com/x?id=2",
            long_text,
            route_index=1,
            rank=2,
            query_ids=["q2"],
        ),
        _candidate(
            "R2-3",
            "https://a.com/x?id=1&page=2",
            long_text,
            route_index=1,
            rank=3,
            query_ids=["q2"],
        ),
    ]
    mapping = build_clusters(candidates)
    assert [cluster["candidate_ids"] for cluster in mapping] == [
        ["R1-1", "R2-1"],
        ["R2-2"],
        ["R2-3"],
    ]
    assert mapping[0]["query_ids"] == ["q1", "q2"]
    reps = choose_cluster_representatives(candidates, mapping)
    first = reps[0]
    assert first["candidate_id"] == "R2-1"
    assert first["content_kind"] == "body"
    assert first["origin_ids"] == ["R1-1", "R2-1"]
    assert first["query_ids"] == ["q1", "q2"]

    repost_a = _candidate(
        "R1-1",
        "https://a.example/x",
        long_text,
        route_index=0,
        query_ids=["q1"],
    )
    repost_b = _candidate(
        "R2-1",
        "https://b.example/y",
        long_text + "补充尾部",
        kind="body",
        route_index=1,
        query_ids=["q2"],
    )
    repost_map = build_clusters([repost_a, repost_b])
    assert len(repost_map) == 1
    assert repost_map[0]["candidate_ids"] == ["R1-1", "R2-1"]
    assert repost_map[0]["query_ids"] == ["q1", "q2"]


def test_compression_uses_original_sentences_caps_and_marks_truncation() -> None:
    raw = (
        "无关内容甲。无关内容乙。目标关键词出现这里。另一句包含目标关键词。还有第五句。"
    )
    result = compress_candidate(
        _candidate("R1-1", "https://a.com/1", raw),
        ["q1"],
        "目标关键词 当前问题",
    )
    assert result["truncated"] is True
    assert len(result["text"].split(" […] ")) <= 2
    assert "目标关键词出现这里" in result["text"]
    assert "另一句包含目标关键词" in result["text"]
    assert "无关内容甲" not in result["text"]

    long_text = "长" * 1000
    long_result = compress_candidate(
        _candidate("R1-1", "https://a.com/1", long_text),
        ["q1"],
        "问题",
        max_chars=800,
    )
    assert len(long_result["text"]) == 800
    assert long_result["truncated"] is True

    short = compress_candidate(
        _candidate("R1-1", "https://a.com/1", "第一句。第二句。"),
        ["q1"],
        "问题",
    )
    assert short["text"] == "第一句。第二句。"
    assert short["truncated"] is False

    sources = [
        {"source_id": f"S{i}", "text": "甲" * 1000, "truncated": False}
        for i in range(7)
    ]
    budgeted = enforce_total_budget(sources, 4800)
    assert len(budgeted) == 5
    assert sum(len(s["text"]) for s in budgeted) <= 4800
    assert budgeted[-1]["truncated"] is True


def test_sample_truncates_oversized_raw_candidates_at_12000() -> None:
    outcome = PerceptionOutcome(model="m", status="ok")
    outcome.raw_content = "x" * 13000
    outcome.actual_reply = "y" * 13000
    candidate = _candidate("R1-1", "https://a.com/1", "z" * 13000)
    outcome.candidates = [candidate]
    outcome.routes = [
        SimpleNamespace(
            plan=QueryPlan("q", "p", "summary"),
            status="ok",
            elapsed_ms=5,
            error="",
            candidates=[candidate],
            as_dict=lambda: {
                "index": 0,
                "query": "q",
                "purpose": "p",
                "content_mode": "summary",
                "requested_count": 3,
                "status": "ok",
                "elapsed_ms": 5,
                "error": "",
                "returned_count": 1,
                "candidates": [candidate],
            },
        )
    ]
    sample = outcome.as_sample()
    assert sample["raw_output_truncated"] is True
    assert len(sample["raw_output"]) == 12000
    assert sample["actual_reply_truncated"] is True
    assert len(sample["raw_candidates"][0]["text"]) == 12000
    assert sample["raw_candidates"][0]["raw_truncated"] is True
    assert len(sample["routes"][0]["candidates"][0]["text"]) == 12000
    assert sample["results_sent_to_model"]["perception"]["status"] == "ok"


def test_sampling_attaches_per_turn_data_without_changing_v1(tmp_path: Any) -> None:
    sample = AtSample(
        path=tmp_path / "sample.json",
        group_key=("bot", "g"),
        payload={
            "version": 1,
            "trigger": {"message_id": "t"},
            "history": [],
            "replies": [],
        },
    )
    assert sample.create()
    add_turn_perception({"model": "ignored"})
    first = json.loads(sample.path.read_text(encoding="utf-8"))
    assert "perception" not in first
    with recording_replies(sample):
        add_turn_perception({"model": "m", "perception_ms": 1})
        add_turn_perception({"model": "m", "perception_ms": 2})
    stored = json.loads(sample.path.read_text(encoding="utf-8"))
    assert stored["version"] == 1
    assert stored["trigger"] == {"message_id": "t"}
    assert [row["perception_ms"] for row in stored["perception"]] == [1, 2]


def test_deepseek_provider_records_content_kind_compatibly() -> None:
    data = {
        "results": [
            {
                "title": "标题",
                "url": "https://example.com/a",
                "summary": "摘要",
                "content": "正文",
                "date": "2026-12-19",
            }
        ]
    }
    summary = DeepSeekSearchProvider._parse_results(data, need_content=False)[0]
    body = DeepSeekSearchProvider._parse_results(data, need_content=True)[0]
    assert summary.content == "摘要" and summary.content_kind == "summary"
    assert body.content == "正文" and body.content_kind == "body"
    assert summary.to_dict()["content_kind"] == "summary"
    missing = DeepSeekSearchProvider._parse_results(
        {
            "results": [
                {
                    "title": "t",
                    "url": "https://example.com/a",
                    "summary": "摘要",
                }
            ]
        },
        need_content=True,
    )[0]
    assert missing.content == "摘要" and missing.content_kind == "summary"
    fallback = DeepSeekSearchProvider._parse_results(
        {
            "results": [
                {
                    "title": "t",
                    "url": "https://example.com/a",
                    "content": "正文",
                }
            ]
        },
        need_content=False,
    )[0]
    assert fallback.content == "正文" and fallback.content_kind == "body"


async def test_openai_client_supports_single_attempt_without_changing_default() -> None:
    class FakeNetworkError(RuntimeError):
        pass

    class FailingHTTP:
        def __init__(self) -> None:
            self.calls = 0

        async def post(self, **_kwargs: Any) -> Any:
            self.calls += 1
            raise FakeNetworkError

        async def aclose(self) -> None:
            return None

    client = OpenaiCompatClient("https://api.deepseek.com", "test-key")
    original = client._client
    fake = FailingHTTP()
    client._client = fake
    try:
        response = await client.chat(
            [ChatMessage(role="user", content="hi")],
            model="deepseek-chat",
            max_retries=1,
        )
    finally:
        await fake.aclose()
        await original.aclose()
    assert fake.calls == 1
    assert response.error and "FakeNetworkError" in response.error


async def test_openai_client_default_retry_count_remains_three(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from qq_bot.ai import openai_client as openai_mod

    class FakeNetworkError(RuntimeError):
        pass

    class FailingHTTP:
        def __init__(self) -> None:
            self.calls = 0

        async def post(self, **_kwargs: Any) -> Any:
            self.calls += 1
            raise FakeNetworkError

        async def aclose(self) -> None:
            return None

    monkeypatch.setattr(openai_mod.asyncio, "sleep", AsyncMock(return_value=None))
    client = OpenaiCompatClient("https://api.deepseek.com", "test-key")
    original = client._client
    fake = FailingHTTP()
    client._client = fake
    try:
        response = await client.chat(
            [ChatMessage(role="user", content="hi")], model="deepseek-chat"
        )
    finally:
        await fake.aclose()
        await original.aclose()
    assert fake.calls == 3
    assert response.error


def test_pack_group_payload_trims_search_sources_to_budget() -> None:
    payload = {
        "session": {"group_id": "g"},
        "participants": {"u": {"name": "甲", "kind": "human"}},
        "user_profiles": {},
        "group_knowledge": {},
        "references": {"resolved": [], "ambiguous": []},
        "historical_summary": None,
        "tool_records": [],
        "recent_messages": [],
        "trigger": {
            "id": "current",
            "sender_id": "u",
            "text": "问题",
            "reply_to": None,
        },
        "search_results": {
            "status": "retrieved",
            "queries": [{"query": "q", "purpose": "p", "content_mode": "summary"}],
            "sources": [
                {
                    "source_id": f"S{i}",
                    "title": "标题",
                    "url": f"https://a.com/{i}",
                    "text": "甲" * 400,
                    "published_date": None,
                    "content_kind": "summary",
                    "truncated": False,
                    "query_ids": ["q1"],
                }
                for i in range(5)
            ],
            "error": None,
        },
    }
    packed_text = pack_group_payload(payload, "系统提示", 700)
    packed = json.loads(packed_text)
    assert packed["search_results"]["status"] == "retrieved"
    assert packed["search_results"]["queries"] == payload["search_results"]["queries"]
    assert packed["search_results"]["budget_trimmed"] is True
    assert len(packed["search_results"]["sources"]) < 5
    assert (
        estimate_tokens("系统提示")
        + estimate_tokens(json.dumps(packed, ensure_ascii=False, separators=(",", ":")))
        <= 700
    )


# ── run_turn integration with fake transports/repository (no DB) ──────────────


class FakeReply:
    max_parts = 1000

    def __init__(self) -> None:
        self.sent: list[tuple[str, str]] = []
        self.finished = False

    async def text(self, content: str) -> None:
        self.sent.append(("text", content))

    async def passive(self, content: str) -> None:
        self.sent.append(("passive", content))

    async def mention(self, user_key: str, content: str) -> None:
        self.sent.append(("mention", f"{user_key}|{content}"))

    async def image(self, _data: bytes, name: str = "") -> None:
        self.sent.append(("image", name))

    async def finish(self) -> None:
        self.finished = True


class FakeReplyClient:
    def __init__(self, responses: list[ChatResponse]) -> None:
        self.responses = list(responses)
        self.calls: list[dict[str, Any]] = []

    async def chat(self, **kwargs: Any) -> ChatResponse:
        self.calls.append(kwargs)
        if len(self.responses) > 1:
            return self.responses.pop(0)
        return self.responses[0]


def _fake_repo() -> SimpleNamespace:
    return SimpleNamespace(
        ensure_thread=AsyncMock(return_value=1),
        preferred_name=AsyncMock(return_value=None),
        refresh_member_name=AsyncMock(),
        append=AsyncMock(return_value=42),
        message_id_for_external=AsyncMock(return_value=42),
        list_profile_attributes=AsyncMock(return_value=[]),
        list_memories=AsyncMock(return_value=[]),
        list_glossary=AsyncMock(return_value=[]),
        list_members=AsyncMock(return_value=[]),
        list_names=AsyncMock(return_value=[]),
        list_stickers=AsyncMock(return_value=[]),
    )


def _incoming(  # noqa: PLR0913
    reply: FakeReply,
    *,
    group: str | None = "g-perception",
    mentions: tuple[str, ...] | None = ("self",),
    auto_reply: bool = False,
    text: str = "uid-秘密 请查今天的最新版本",
    message_id: str = "m-trigger",
) -> Incoming:
    return Incoming(
        user_key="u1",
        group_key=group,
        display_name="甲",
        text=text,
        images=[],
        message_id=message_id,
        reply=reply,
        caps=PlatformCaps(
            can_see_all_group_messages=True,
            can_send_image=False,
            max_reply_parts=4,
        ),
        speaker_kind="human",
        mentions=mentions,
        auto_reply=auto_reply,
        observed_at=datetime(2026, 12, 20, 1, 0, tzinfo=UTC),
    )


def _patch_turn(
    monkeypatch: pytest.MonkeyPatch,
    *,
    reply_responses: list[ChatResponse] | None = None,
    parts: ContextParts | None = None,
    perception_runner: GroupPerceptionRunner | None = None,
    capture_perception: list[tuple[dict[str, Any], str, Any]] | None = None,
) -> tuple[SimpleNamespace, FakeReplyClient]:
    repo = _fake_repo()
    reply_client = FakeReplyClient(
        reply_responses or [ChatResponse(content="已根据现有资料回复")]
    )
    monkeypatch.setattr(turn_mod, "get_memory", AsyncMock(return_value=repo))
    monkeypatch.setattr(
        turn_mod, "get_client_for_model", AsyncMock(return_value=reply_client)
    )
    monkeypatch.setattr(turn_mod, "get_session_model", lambda *_a: "test-model")
    monkeypatch.setattr(turn_mod, "default_model_name", lambda: "test-model")
    monkeypatch.setattr(turn_mod, "api_model_name", lambda _m: "reply-model")
    monkeypatch.setattr(
        turn_mod,
        "get_model_params",
        lambda _m: SimpleNamespace(temperature=0.7, max_tokens=100),
    )
    monkeypatch.setattr(
        turn_mod,
        "build_context",
        AsyncMock(return_value=parts if parts is not None else ContextParts()),
    )
    monkeypatch.setattr(turn_mod, "catalog_for_context", AsyncMock(return_value=""))
    monkeypatch.setattr(turn_mod, "catalog_text", lambda: "")
    monkeypatch.setattr(turn_mod, "schedule_compress", lambda _g: None)
    monkeypatch.setattr(turn_mod, "build_private_injection", AsyncMock(return_value=""))

    async def _rewrite(_memory: Any, *, group_id: str, text: str) -> tuple[str, dict]:
        del _memory, group_id
        return text, {}

    monkeypatch.setattr(turn_mod, "rewrite_names", _rewrite)
    monkeypatch.setattr(
        turn_mod,
        "get_video_config",
        lambda: SimpleNamespace(enabled=False, background_enabled=False),
    )
    monkeypatch.setattr(turn_mod, "media_for_reply", AsyncMock(return_value=[]))

    if perception_runner is None:

        async def _forbidden(*_args: Any, **_kwargs: Any) -> Any:
            raise AssertionError

        monkeypatch.setattr(turn_mod, "run_perception", _forbidden)
    else:

        async def _run_fake(
            payload: dict[str, Any], *, trigger_text: str, config: Any
        ) -> PerceptionOutcome:
            if capture_perception is not None:
                capture_perception.append((payload, trigger_text, config))
            return await perception_runner.run(
                payload, trigger_text=trigger_text, config=config
            )

        monkeypatch.setattr(turn_mod, "run_perception", _run_fake)
    return repo, reply_client


async def test_turn_explicit_at_runs_one_perception_batch_and_hides_search(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GROUP_PERCEPTION_ENABLED", "true")
    long_text = "".join(chr(0x4E00 + i) for i in range(120))
    body_text = "".join(chr(0x6000 + i) for i in range(120))

    def handler(_query: str, need_content) -> list[SearchItem]:
        return [
            SearchItem(
                title="公开来源",
                url=f"https://source{int(need_content)}.example/a",
                content=body_text if need_content else long_text,
                published_date="2026-12-19",
                source="fake",
                content_kind="body" if need_content else "summary",
            )
        ]

    provider = FakeProvider(handler)
    perception_client = FakePerceptionClient(
        _plan(("公开查询一", "方向一", "summary"), ("公开查询二", "方向二", "body"))
    )
    runner = GroupPerceptionRunner(
        client_factory=AsyncMock(return_value=perception_client),
        provider_factory=lambda _config: provider,
    )
    parts = ContextParts(
        conversation=[
            ChatMessage(
                role="user",
                sender_id=f"u{i}",
                sender_name=f"成员{i}",
                speaker_kind="human",
                content=f"历史消息{i}",
                external_id=f"h{i}",
            )
            for i in range(30)
        ]
    )
    captured: list[tuple[dict[str, Any], str, Any]] = []
    _, reply_client = _patch_turn(
        monkeypatch,
        parts=parts,
        perception_runner=runner,
        capture_perception=captured,
    )
    reply = FakeReply()
    result = await turn_mod.run_turn(_incoming(reply), config=_config())
    assert result == "已根据现有资料回复"
    assert reply.finished
    assert len(captured) == 1
    assert len(perception_client.calls) == 1
    assert provider.calls and len(provider.calls) == 2
    assert all(call["count"] == 3 for call in provider.calls)
    assert all(call["ori_question"] == "" for call in provider.calls)
    assert "uid-秘密" not in json.dumps(provider.calls, ensure_ascii=False)

    assert len(reply_client.calls) == 1
    reply_call = reply_client.calls[0]
    tool_names = [tool["function"]["name"] for tool in reply_call["tools"]]
    assert "search" not in tool_names
    assert "save_memory" in tool_names
    assert "search_stickers" not in tool_names
    user_text = reply_call["messages"][1].content
    payload = json.loads(user_text)
    assert len(payload["recent_messages"]) == 30
    assert all(
        row["text"] != "uid-秘密 请查今天的最新版本"
        for row in payload["recent_messages"]
    )
    assert payload["trigger"]["text"] == "uid-秘密 请查今天的最新版本"
    assert payload["perception"]["status"] == "ok"
    assert payload["perception"]["need_search"] is True
    assert [row["query"] for row in payload["perception"]["queries"]] == [
        "公开查询一",
        "公开查询二",
    ]
    assert payload["search_results"]["status"] == "retrieved"
    assert len(payload["search_results"]["sources"]) == 2
    assert {row["content_kind"] for row in payload["search_results"]["sources"]} == {
        "summary",
        "body",
    }
    assert all(len(row["text"]) <= 800 for row in payload["search_results"]["sources"])


async def test_turn_disabled_private_and_auto_reply_keep_existing_search_tool(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GROUP_PERCEPTION_ENABLED", "false")
    _, reply_client = _patch_turn(monkeypatch)
    await turn_mod.run_turn(_incoming(FakeReply()), config=_config())
    tools = [tool["function"]["name"] for tool in reply_client.calls[0]["tools"]]
    assert "search" in tools
    payload = json.loads(reply_client.calls[0]["messages"][1].content)
    assert "perception" not in payload and "search_results" not in payload

    monkeypatch.setenv("GROUP_PERCEPTION_ENABLED", "true")
    _, private_client = _patch_turn(monkeypatch)
    await turn_mod.run_turn(
        _incoming(FakeReply(), group=None, mentions=None), config=_config()
    )
    private_tools = [
        tool["function"]["name"] for tool in private_client.calls[0]["tools"]
    ]
    assert "search" in private_tools

    _, auto_client = _patch_turn(monkeypatch)
    await turn_mod.run_turn(_incoming(FakeReply(), auto_reply=True), config=_config())
    auto_tools = [tool["function"]["name"] for tool in auto_client.calls[0]["tools"]]
    assert "search" in auto_tools
    auto_payload = json.loads(auto_client.calls[0]["messages"][1].content)
    assert "perception" not in auto_payload
    assert auto_payload["trigger"]["kind"] == "automatic"


def test_perception_active_only_for_enabled_explicit_at_group_replies(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GROUP_PERCEPTION_ENABLED", "true")
    assert turn_mod._perception_active(_incoming(FakeReply())) is True
    assert turn_mod._perception_active(_incoming(FakeReply(), auto_reply=True)) is False
    assert (
        turn_mod._perception_active(_incoming(FakeReply(), group=None, mentions=None))
        is False
    )
    assert turn_mod._perception_active(_incoming(FakeReply(), mentions=())) is False
    monkeypatch.setenv("GROUP_PERCEPTION_ENABLED", "false")
    assert turn_mod._perception_active(_incoming(FakeReply())) is False


async def test_turn_perception_failure_still_hides_search_tool(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GROUP_PERCEPTION_ENABLED", "true")
    provider = FakeProvider(lambda _q, _need: [_item(1)])
    runner = GroupPerceptionRunner(
        client_factory=AsyncMock(return_value=FakePerceptionClient("这不是合法 JSON")),
        provider_factory=lambda _config: provider,
    )
    _, reply_client = _patch_turn(monkeypatch, perception_runner=runner)
    reply = FakeReply()
    assert await turn_mod.run_turn(_incoming(reply), config=_config()) == (
        "已根据现有资料回复"
    )
    assert provider.calls == []
    tools = [tool["function"]["name"] for tool in reply_client.calls[0]["tools"]]
    assert "search" not in tools
    payload = json.loads(reply_client.calls[0]["messages"][1].content)
    assert payload["perception"]["status"] == "unavailable"
    assert payload["perception"]["queries"] == []
    assert payload["search_results"]["status"] == "unavailable"


async def test_turn_rejects_model_search_call_when_perception_was_used(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GROUP_PERCEPTION_ENABLED", "true")
    provider = FakeProvider(lambda _q, _need: [_item(1)])
    runner = GroupPerceptionRunner(
        client_factory=AsyncMock(
            return_value=FakePerceptionClient(
                _plan(
                    ("公开查询一", "方向一", "summary"),
                    ("公开查询二", "方向二", "summary"),
                )
            )
        ),
        provider_factory=lambda _config: provider,
    )
    tool_call = {
        "id": "call-1",
        "type": "function",
        "function": {"name": "search", "arguments": '{"query": "偷偷再搜"}'},
    }
    responses = [
        ChatResponse(content=None, tool_calls=[tool_call]),
        ChatResponse(content="只基于现有资料回答"),
    ]
    original = turn_mod.TOOLS.get("search")
    assert original is not None
    forbidden_search = AsyncMock(return_value="不应调用")
    turn_mod.TOOLS["search"] = {**original, "func": forbidden_search}
    try:
        _, reply_client = _patch_turn(
            monkeypatch,
            reply_responses=responses,
            perception_runner=runner,
        )
        result = await turn_mod.run_turn(_incoming(FakeReply()), config=_config())
    finally:
        turn_mod.TOOLS["search"] = original
    assert result == "只基于现有资料回答"
    forbidden_search.assert_not_awaited()
    assert len(provider.calls) == 2
    assert len(reply_client.calls) == 2
    tool_messages = [
        message
        for message in reply_client.calls[1]["messages"]
        if message.role == "tool"
    ]
    assert tool_messages and "不能" in tool_messages[-1].content


def _event_message(index: str) -> GroupMessageCreateEvent:
    return GroupMessageCreateEvent(
        id=index,
        content=f"历史 {index}",
        timestamp="2026-12-20T01:00:00+00:00",
        group_id="g-sample",
        group_openid="g-sample",
        author=GroupMemberAuthor(
            id="u1",
            member_openid="u1",
            member_role="member",
            bot=False,
        ),
    )


def _event_trigger() -> GroupAtMessageCreateEvent:
    return GroupAtMessageCreateEvent(
        id="m-trigger",
        content="请查最新版本",
        timestamp="2026-12-20T01:00:00+00:00",
        group_id="g-sample",
        group_openid="g-sample",
        author=GroupMemberAuthor(
            id="u1",
            member_openid="u1",
            member_role="member",
            bot=False,
        ),
    )


async def test_turn_perception_sample_matches_model_payload_and_sent_reply(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    monkeypatch.setenv("GROUP_PERCEPTION_ENABLED", "true")
    sampler = AtReplaySampler(tmp_path, full_group_messages=True)
    for i in range(3):
        assert sampler.receive("bot", _event_message(f"h{i}")) is None
    sample = sampler.receive("bot", _event_trigger())
    assert sample is not None

    provider = FakeProvider(
        lambda _q, _need: [
            SearchItem(
                title="来源标题",
                url="https://source.example/a",
                content="第一句真实内容。第二句真实内容。",
                published_date="2026-12-19",
                source="fake",
                content_kind="summary",
            )
        ]
    )
    runner = GroupPerceptionRunner(
        client_factory=AsyncMock(
            return_value=FakePerceptionClient(
                _plan(
                    ("公开查询一", "方向一", "summary"),
                    ("公开查询二", "方向二", "summary"),
                )
            )
        ),
        provider_factory=lambda _config: provider,
    )
    _, reply_client = _patch_turn(monkeypatch, perception_runner=runner)
    with recording_replies(sample):
        result = await turn_mod.run_turn(
            _incoming(
                FakeReply(),
                group="g-sample",
                text="请查最新版本",
                message_id="m-trigger",
            ),
            config=_config(),
        )
        sampler.sent(
            "bot",
            {"group_openid": "g-sample", "content": result},
            PostGroupMessagesReturn(id="reply-1"),
        )
    stored = json.loads(sample.path.read_text(encoding="utf-8"))
    assert stored["version"] == 1
    assert len(stored["perception"]) == 1
    entry = stored["perception"][0]
    assert entry["model"] == "oc-deepseek-v41-flash"
    assert entry["actual_reply"] == result == stored["replies"][0]["text"]
    assert entry["status"] == "ok"
    assert [r["requested_count"] for r in entry["routes"]] == [3, 3]
    assert [r["status"] for r in entry["routes"]] == ["ok", "ok"]
    assert entry["dedupe_mapping"]
    assert entry["search_results"]["status"] == "retrieved"
    assert entry["results_sent_to_model"]["search_results"]["status"] == "retrieved"
    sent_payload = json.loads(reply_client.calls[0]["messages"][1].content)
    sent_sources = sent_payload["search_results"]["sources"]
    assert [(row["url"], row["text"]) for row in sent_sources] == [
        (row["url"], row["text"])
        for row in entry["results_sent_to_model"]["search_results"]["sources"]
    ]
    assert (
        entry["results_sent_to_model"]["search_results"]
        == sent_payload["search_results"]
    )
    assert entry["results_sent_to_model"]["perception"] == sent_payload["perception"]
    assert entry["perception_ms"] >= 0
    assert entry["search_ms"] >= 0
    assert entry["reply_ms"] >= 0
    assert "perception" in entry["usage"] and "reply" in entry["usage"]
    serialized = json.dumps(entry, ensure_ascii=False)
    assert "Authorization" not in serialized
    assert "OPENCODE_API_KEY" not in serialized
