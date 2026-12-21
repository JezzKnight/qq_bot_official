"""显式 @ 群聊前置感知、单批搜索、去重与有界压缩。

纯数据规范化与异步编排；不持久化状态，不调用回答模型。
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from qq_bot.ai.model_registry import get_registry
from qq_bot.ai.types import ChatMessage
from qq_bot.search.deepseek import DeepSeekSearchProvider
from qq_bot.search.rerank import clean_snippet
from qq_bot.services.client_factory import api_model_name, get_client_for_model

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Sequence

    from qq_bot.search.types import SearchItem

MAX_QUERIES = 2
SEARCH_COUNT = 3
MAX_SOURCE_CHARS = 800
MAX_SOURCES = 6
MAX_SOURCE_SENTENCES = 2
MAX_RESULTS_CHARS = 4800
MAX_TEXT_CHARS = 800
MAX_QUERY_CHARS = 500
SAMPLE_BODY_CHARS = 12000
MIN_SHINGLE_COUNT = 40
NEAR_DUP_JACCARD = 0.78
NEAR_DUP_CONTAINMENT = 0.90
_MISSING_SEARCH_KEY = "DEEPSEEK_API_KEY 未配置"
_TRACKING = {
    "utm_source",
    "utm_medium",
    "utm_campaign",
    "utm_term",
    "utm_content",
    "fbclid",
    "gclid",
    "mc_cid",
    "mc_eid",
    "spm",
}
_WORD = re.compile(r"[a-z0-9]+|[\u3400-\u9fff]", re.UNICODE)
_SENTENCE_END = re.compile(r"(?<=[。！？!?；;])|(?<=[.!?])\s+|(?:\n+)")


@dataclass(frozen=True)
class QueryPlan:
    query: str
    purpose: str
    content_mode: str = "summary"

    def as_dict(self) -> dict[str, str]:
        return {
            "query": self.query,
            "purpose": self.purpose,
            "content_mode": self.content_mode,
        }


@dataclass
class SearchRoute:
    index: int
    plan: QueryPlan
    status: str = "pending"
    elapsed_ms: int = 0
    error: str = ""
    candidates: list[dict[str, Any]] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "index": self.index,
            "query": self.plan.query,
            "purpose": self.plan.purpose,
            "content_mode": self.plan.content_mode,
            "requested_count": SEARCH_COUNT,
            "status": self.status,
            "elapsed_ms": self.elapsed_ms,
            "error": self.error,
            "returned_count": len(self.candidates),
            "candidates": self.candidates,
        }


@dataclass
class PerceptionOutcome:
    status: str = "not_requested"
    enabled: bool = True
    model: str = ""
    error: str = ""
    error_kind: str = ""
    input_payload: dict[str, Any] | None = None
    raw_content: str = ""
    parsed: dict[str, Any] | None = None
    routes: list[SearchRoute] = field(default_factory=list)
    candidates: list[dict[str, Any]] = field(default_factory=list)
    dedupe_mapping: list[dict[str, Any]] = field(default_factory=list)
    sources: list[dict[str, Any]] = field(default_factory=list)
    search_status: str = "not_requested"
    search_error: str = ""
    perception_ms: int = 0
    search_ms: int = 0
    reply_ms: int = 0
    usage: dict[str, Any] = field(default_factory=dict)
    actual_model_payload: dict[str, Any] | None = None
    actual_reply: str = ""

    def _build_search_results(self) -> dict[str, Any]:
        return {
            "status": self.search_status,
            "queries": [route.plan.as_dict() for route in self.routes],
            "sources": self.sources,
            "error": self.search_error or None,
        }

    def compact_for_model(self) -> dict[str, Any]:
        return {
            "status": self.search_status,
            "queries": [route.plan.as_dict() for route in self.routes],
            "sources": [
                {
                    key: source.get(key)
                    for key in (
                        "source_id",
                        "title",
                        "url",
                        "published_date",
                        "content_kind",
                        "text",
                        "truncated",
                        "query_ids",
                    )
                }
                for source in self.sources
            ],
            "error": self.search_error or None,
        }

    def record_model_payload(self, group_payload: dict[str, Any]) -> None:
        """Keep the exact packed fields that the reply model received."""
        self.actual_model_payload = {
            "perception": group_payload.get("perception"),
            "search_results": group_payload.get("search_results"),
        }

    def perception_for_model(self) -> dict[str, Any]:
        if self.parsed is not None:
            return {"status": self.status, **self.parsed}
        return {
            "status": self.status,
            "intent": "",
            "need_search": False,
            "reason": self.error or "",
            "queries": [],
        }

    def as_sample(self) -> dict[str, Any]:
        raw_output = self.raw_content[:SAMPLE_BODY_CHARS]
        actual_reply = self.actual_reply[:SAMPLE_BODY_CHARS]
        return {
            "enabled": self.enabled,
            "model": self.model,
            "status": self.status,
            "input": self.input_payload,
            "output": self.parsed,
            "raw_output": raw_output,
            "raw_output_truncated": len(self.raw_content) > SAMPLE_BODY_CHARS,
            "error": self.error,
            "error_kind": self.error_kind,
            "queries": [route.plan.as_dict() for route in self.routes],
            "routes": [
                {
                    **route.as_dict(),
                    "candidates": [
                        self._clip_candidate(candidate)
                        for candidate in route.candidates
                    ],
                }
                for route in self.routes
            ],
            "raw_candidates": [self._clip_candidate(c) for c in self.candidates],
            "dedupe_mapping": self.dedupe_mapping,
            "search_status": self.search_status,
            "search_error": self.search_error,
            "search_results": self._build_search_results(),
            "results_sent_to_model": self.actual_model_payload
            or {
                "perception": self.perception_for_model(),
                "search_results": self.compact_for_model(),
            },
            "perception_ms": self.perception_ms,
            "search_ms": self.search_ms,
            "reply_ms": self.reply_ms,
            "usage": dict(self.usage),
            "actual_reply": actual_reply,
            "actual_reply_truncated": len(self.actual_reply) > SAMPLE_BODY_CHARS,
        }

    @staticmethod
    def _clip_candidate(candidate: dict[str, Any]) -> dict[str, Any]:
        item = dict(candidate)
        body = str(item.get("text") or "")
        if len(body) > SAMPLE_BODY_CHARS:
            item["text"] = body[:SAMPLE_BODY_CHARS]
            item["raw_truncated"] = True
        return item

    def add_usage(
        self,
        *,
        stage: str,
        prompt_tokens: int = 0,
        cached_tokens: int = 0,
        completion_tokens: int = 0,
    ) -> None:
        current = self.usage.setdefault(
            stage, {"prompt_tokens": 0, "cached_tokens": 0, "completion_tokens": 0}
        )
        current["prompt_tokens"] += int(prompt_tokens or 0)
        current["cached_tokens"] += int(cached_tokens or 0)
        current["completion_tokens"] += int(completion_tokens or 0)


class GroupPerceptionRunner:
    """一次感知 + 至多两条独立路线的单批并行搜索。"""

    def __init__(
        self,
        client_factory: Callable[[str], Awaitable[Any]] = get_client_for_model,
        provider_factory: Callable[[Any], DeepSeekSearchProvider | None] | None = None,
    ) -> None:
        self._client_factory = client_factory
        self._provider_factory = provider_factory or self._default_provider

    @staticmethod
    def _fail(
        outcome: PerceptionOutcome, error_kind: str, error: str
    ) -> PerceptionOutcome:
        outcome.status = "unavailable"
        outcome.error_kind = error_kind
        outcome.error = error
        outcome.search_status = "unavailable"
        outcome.search_error = error
        return outcome

    async def run(  # noqa: PLR0911 - 失败分支共享同一 outcome 降级
        self, payload: dict[str, Any], *, trigger_text: str, config: Any
    ) -> PerceptionOutcome:
        outcome = PerceptionOutcome(model=config.model)
        outcome.input_payload = self._perception_input(payload)
        started = time.perf_counter()
        try:
            client = await self._client_factory(config.model)
            response = await asyncio.wait_for(
                client.chat(
                    messages=await self._messages(outcome.input_payload),
                    model=api_model_name(config.model),
                    session_id="group_perception",
                    temperature=0.2,
                    max_tokens=512,
                    reasoning_effort="none",
                    max_retries=1,
                ),
                timeout=config.timeout_sec,
            )
        except asyncio.TimeoutError:
            outcome.perception_ms = int((time.perf_counter() - started) * 1000)
            return self._fail(
                outcome, "timeout", f"perception 超时 ({config.timeout_sec:g}s)"
            )
        except Exception as exc:  # noqa: BLE001 - perception must degrade
            outcome.perception_ms = int((time.perf_counter() - started) * 1000)
            return self._fail(outcome, "exception", f"{type(exc).__name__}: {exc}")
        outcome.perception_ms = int((time.perf_counter() - started) * 1000)
        outcome.add_usage(
            stage="perception",
            prompt_tokens=getattr(response, "prompt_tokens", 0),
            cached_tokens=getattr(response, "cached_tokens", 0),
            completion_tokens=getattr(response, "completion_tokens", 0),
        )
        if getattr(response, "error", None):
            return self._fail(outcome, "model_error", str(response.error))
        raw = getattr(response, "content", "") or ""
        outcome.raw_content = raw
        parsed = parse_perception_output(raw)
        if parsed is None:
            return self._fail(
                outcome, "invalid_output", "perception 输出不是合法 JSON/schema"
            )
        outcome.parsed = parsed
        outcome.status = "ok"
        plans = plans_from_perception(parsed)
        outcome.routes = [SearchRoute(index=i, plan=p) for i, p in enumerate(plans)]
        if not parsed["need_search"]:
            return outcome
        if not plans:
            return self._fail(
                outcome, "empty_plan", "need_search=true 但没有有效 query"
            )
        await self._run_search(outcome, trigger_text, plans, config)
        return outcome

    @staticmethod
    async def _messages(input_payload: dict[str, Any]) -> list[ChatMessage]:
        from prompts.service import prompt_service

        perception = prompt_service.get_perception_prompt()
        user = json.dumps(input_payload, ensure_ascii=False, separators=(",", ":"))
        return [
            ChatMessage(role="system", content=perception),
            ChatMessage(role="user", content=user),
        ]

    @staticmethod
    def _perception_input(payload: dict[str, Any]) -> dict[str, Any]:
        history = [
            {
                "id": row.get("id"),
                "sender_id": row.get("sender_id"),
                "time": row.get("time"),
                "text": row.get("text"),
                "mentions": row.get("mentions") or [],
                "reply_to": row.get("reply_to"),
                "media": row.get("media") or [],
                "media_notes": row.get("media_notes") or [],
            }
            for row in payload.get("recent_messages") or []
            if isinstance(row, dict)
        ]
        return {
            "session": payload.get("session") or {},
            "participants": payload.get("participants") or {},
            "user_profiles": payload.get("user_profiles") or {},
            "group_knowledge": payload.get("group_knowledge") or {},
            "references": payload.get("references") or {},
            "historical_summary": payload.get("historical_summary"),
            "recent_messages": history,
            "trigger": dict(payload.get("trigger") or {}),
        }

    @staticmethod
    def _default_provider(config: Any) -> DeepSeekSearchProvider | None:
        key = os.getenv("DEEPSEEK_API_KEY", "").strip()
        if not key:
            try:
                spec = get_registry().resolve(config.model)
                if "deepseek" in spec.base_url:
                    key = spec.api_key
            except Exception:  # noqa: BLE001 - missing registry degrades cleanly
                key = ""
        return DeepSeekSearchProvider(key) if key else None

    async def _run_search(
        self,
        outcome: PerceptionOutcome,
        trigger_text: str,
        plans: Sequence[QueryPlan],
        config: Any,
    ) -> None:
        started = time.perf_counter()
        provider = self._provider_factory(config)

        async def one(route: SearchRoute) -> None:
            route_started = time.perf_counter()
            if provider is None:
                route.status = "error"
                route.error = _MISSING_SEARCH_KEY
                return
            try:
                raw_items = await asyncio.wait_for(
                    provider.search(
                        route.plan.query,
                        count=SEARCH_COUNT,
                        need_content=route.plan.content_mode == "body",
                        ori_question="",
                    ),
                    timeout=config.search_timeout_sec,
                )
                items = list(raw_items or [])[:SEARCH_COUNT]
                route.status = "ok"
                route.candidates = [
                    self._candidate(index, item, route)
                    for index, item in enumerate(items)
                ]
            except asyncio.TimeoutError:
                route.status = "timeout"
                route.error = f"搜索超时 ({config.search_timeout_sec:g}s)"
            except Exception as exc:  # noqa: BLE001 - branches are independent
                route.status = "error"
                route.error = f"{type(exc).__name__}: {exc}"
            finally:
                route.elapsed_ms = int((time.perf_counter() - route_started) * 1000)

        await asyncio.gather(*(one(route) for route in outcome.routes))
        outcome.search_ms = int((time.perf_counter() - started) * 1000)
        outcome.candidates = [c for route in outcome.routes for c in route.candidates]
        ok_routes = [route for route in outcome.routes if route.status == "ok"]
        failed_routes = [route for route in outcome.routes if route.status != "ok"]
        if failed_routes:
            outcome.search_error = "; ".join(
                f"{route.plan.query}: {route.error}" for route in failed_routes
            )
        if not ok_routes:
            outcome.search_status = "empty" if not failed_routes else "unavailable"
            if not failed_routes:
                outcome.error_kind = "empty"
                outcome.search_error = "搜索没有有效结果"
            return
        mapping = build_clusters(outcome.candidates)
        outcome.dedupe_mapping = mapping
        selected = choose_cluster_representatives(outcome.candidates, mapping)
        keywords = " ".join([trigger_text, *(f"{p.query} {p.purpose}" for p in plans)])
        outcome.sources = [
            compress_candidate(c, c.get("query_ids") or [], keywords) for c in selected
        ]
        outcome.sources = enforce_total_budget(outcome.sources, MAX_RESULTS_CHARS)
        outcome.sources = outcome.sources[:MAX_SOURCES]
        if failed_routes:
            outcome.search_status = "partial"
        elif not outcome.sources:
            outcome.search_status = "empty"
            outcome.error_kind = "empty"
            outcome.search_error = "搜索没有有效结果"
        else:
            outcome.search_status = "retrieved"

    @staticmethod
    def _candidate(index: int, item: SearchItem, route: SearchRoute) -> dict[str, Any]:
        return {
            "candidate_id": f"R{route.index + 1}-{index + 1}",
            "route_index": route.index,
            "route_rank": index + 1,
            "title": item.title,
            "url": item.url,
            "text": item.content,
            "content_kind": getattr(item, "content_kind", "summary") or "summary",
            "published_date": item.published_date,
            "source": item.source,
            "score": item.score,
            "query_ids": [f"q{route.index + 1}"],
        }


async def run_perception(
    payload: dict[str, Any],
    *,
    trigger_text: str,
    config: Any,
    runner: GroupPerceptionRunner | None = None,
) -> PerceptionOutcome:
    return await (runner or GroupPerceptionRunner()).run(
        payload, trigger_text=trigger_text, config=config
    )


def parse_perception_output(raw: str) -> dict[str, Any] | None:  # noqa: C901, PLR0911, PLR0912
    """严格校验感知 JSON；错误输出保持 unavailable，不编造 query。"""
    if not raw.strip():
        return None
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    intent, need = data.get("intent"), data.get("need_search")
    reason, queries = data.get("reason"), data.get("queries")
    if (
        not isinstance(intent, str)
        or not intent.strip()
        or len(intent) > MAX_TEXT_CHARS
    ):
        return None
    if type(need) is not bool:
        return None
    if (
        not isinstance(reason, str)
        or not reason.strip()
        or len(reason) > MAX_TEXT_CHARS
    ):
        return None
    if not isinstance(queries, list):
        return None
    normalized: list[dict[str, str]] = []
    for item in queries:
        if not isinstance(item, dict):
            return None
        q, purpose = item.get("query"), item.get("purpose")
        mode = item.get("content_mode", "summary")
        if not isinstance(q, str) or not q.strip() or len(q) > MAX_QUERY_CHARS:
            return None
        if (
            not isinstance(purpose, str)
            or not purpose.strip()
            or len(purpose) > MAX_QUERY_CHARS
        ):
            return None
        if mode not in {"summary", "body"}:
            return None
        query = q.strip()
        if any(row["query"] == query for row in normalized):
            continue
        normalized.append(
            {"query": query, "purpose": purpose.strip(), "content_mode": mode}
        )
        if len(normalized) == MAX_QUERIES:
            break
    return {
        "intent": intent.strip(),
        "need_search": need,
        "reason": reason.strip(),
        "queries": normalized,
    }


def plans_from_perception(parsed: dict[str, Any]) -> list[QueryPlan]:
    if not parsed.get("need_search"):
        return []
    plans: list[QueryPlan] = []
    seen: set[str] = set()
    for row in parsed.get("queries") or []:
        query = str(row.get("query") or "").strip()
        if not query or query in seen:
            continue
        mode = row.get("content_mode", "summary")
        if mode not in {"summary", "body"}:
            mode = "summary"
        seen.add(query)
        plans.append(QueryPlan(query, str(row.get("purpose") or "").strip(), mode))
        if len(plans) >= MAX_QUERIES:
            break
    return plans


def _query_tokens(text: str) -> set[str]:
    out: set[str] = set(_WORD.findall((text or "").casefold()))
    cjk = "".join(c for c in (text or "").casefold() if "\u3400" <= c <= "\u9fff")
    out.update(cjk[i : i + 2] for i in range(max(0, len(cjk) - 1)))
    return out


def _sentences(text: str) -> list[str]:
    cleaned = clean_snippet(text)
    if not cleaned:
        return []
    return [
        part.strip() for part in _SENTENCE_END.split(cleaned) if part and part.strip()
    ]


def compress_candidate(
    candidate: dict[str, Any],
    query_ids: Sequence[str],
    trigger_text: str,
    *,
    max_chars: int = MAX_SOURCE_CHARS,
    max_sentences: int = MAX_SOURCE_SENTENCES,
) -> dict[str, Any]:
    """最多选取两个原文句子，不拼接成虚构引文。"""
    raw = str(candidate.get("text") or "")
    cleaned = clean_snippet(raw)
    sentences = _sentences(raw)
    terms = _query_tokens(trigger_text)
    if len(sentences) <= max_sentences and len(cleaned) <= max_chars:
        segments = [cleaned] if cleaned else []
        truncated = False
    else:
        ranked = sorted(
            ((-len(terms & _query_tokens(s)), i, s) for i, s in enumerate(sentences))
        )
        chosen_indices = sorted(i for _, i, _ in ranked[:max_sentences])
        chosen = [sentences[i] for i in chosen_indices]
        truncated = len(chosen) < len(sentences) or any(
            len(s) > max_chars for s in chosen
        )
        segments = []
        remaining = max_chars
        for sentence in chosen:
            prefix = " […] " if segments else ""
            available = remaining - len(prefix)
            if available <= 0:
                truncated = True
                break
            piece = sentence.strip()
            if len(piece) > available:
                piece = piece[:available].rstrip()
                truncated = True
            if piece:
                segments.append(piece)
                remaining -= len(prefix) + len(piece)
    ids = list(query_ids or candidate.get("query_ids") or [])
    return {
        "source_id": str(candidate.get("candidate_id") or "S1"),
        "origin_ids": list(
            candidate.get("origin_ids") or [candidate.get("candidate_id")]
        ),
        "title": str(candidate.get("title") or candidate.get("url") or ""),
        "url": str(candidate.get("url") or ""),
        "published_date": candidate.get("published_date") or None,
        "content_kind": candidate.get("content_kind") or "summary",
        "text": " […] ".join(segments),
        "truncated": truncated,
        "query_ids": ids,
    }


def _normal_url(url: str) -> tuple[str, str, str, tuple[tuple[str, str], ...], str]:
    parsed = urlparse((url or "").strip())
    host = parsed.hostname.lower() if parsed.hostname else ""
    if parsed.port:
        host = f"{host}:{parsed.port}"
    path = re.sub(r"/+", "/", parsed.path or "/")
    if len(path) > 1:
        path = path.rstrip("/")
    pairs: list[tuple[str, str]] = []
    for key, value in parse_qsl(parsed.query, keep_blank_values=True):
        lower = key.casefold()
        if lower in _TRACKING or lower.startswith("utm_"):
            continue
        if lower == "rand" and (host == "nga.cn" or host.endswith(".nga.cn")):
            continue
        pairs.append((lower, value))
    pairs.sort()
    fragment = (parsed.fragment or "").casefold()
    return parsed.scheme.lower() or "https", host, path, tuple(pairs), fragment


def normalize_url(url: str) -> str:
    """只规范化 host 与跟踪参数；保留路径、查询标识与 fragment。"""
    scheme, host, path, pairs, fragment = _normal_url(url)
    return urlunparse((scheme, host, path, "", urlencode(pairs), fragment))


def _shingles(text: str) -> set[str]:
    chars = _WORD.findall((text or "").casefold())
    return {"".join(chars[i : i + 5]) for i in range(max(0, len(chars) - 4))}


def near_duplicate(a: dict[str, Any], b: dict[str, Any]) -> bool:
    url_a, url_b = _normal_url(a.get("url", "")), _normal_url(b.get("url", ""))
    if url_a == url_b:
        return True
    if url_a[1] == url_b[1]:
        # 同站不同路径/查询/分页/文章 ID 是不同资源，不按正文相似度合并。
        return False
    ta, tb = str(a.get("text") or ""), str(b.get("text") or "")
    if not ta.strip() or not tb.strip():
        return False
    sa, sb = _shingles(ta), _shingles(tb)
    if not sa or not sb:
        return False
    small, large = (sa, sb) if len(sa) <= len(sb) else (sb, sa)
    shared = len(small & large)
    jaccard = shared / len(small | large)
    containment = shared / len(small)
    return (
        len(small) >= MIN_SHINGLE_COUNT
        and len(large) >= MIN_SHINGLE_COUNT
        and (jaccard >= NEAR_DUP_JACCARD or containment >= NEAR_DUP_CONTAINMENT)
    )


def build_clusters(candidates: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """跨站转载仅在高相似时合并；保留全部原始候选和查询归属。"""
    parent = list(range(len(candidates)))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for i, first in enumerate(candidates):
        for j in range(i + 1, len(candidates)):
            if near_duplicate(first, candidates[j]):
                left, right = find(i), find(j)
                if left != right:
                    parent[right] = left
    groups: dict[int, list[int]] = {}
    for index in range(len(candidates)):
        groups.setdefault(find(index), []).append(index)
    mapping: list[dict[str, Any]] = []
    for number, members in enumerate(groups.values(), start=1):
        mapping.append(
            {
                "cluster_id": f"C{number}",
                "candidate_ids": [
                    str(candidates[i].get("candidate_id")) for i in members
                ],
                "query_ids": sorted(
                    {
                        str(q)
                        for i in members
                        for q in candidates[i].get("query_ids") or []
                    }
                ),
            }
        )
    return mapping


def _quality(candidate: dict[str, Any]) -> tuple[int, int, int]:
    body_rank = 1 if candidate.get("content_kind") == "body" else 0
    return (
        body_rank,
        len(str(candidate.get("text") or "")),
        len(_query_tokens(str(candidate.get("text") or ""))),
    )


def choose_cluster_representatives(
    candidates: list[dict[str, Any]], mapping: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    by_id = {str(c.get("candidate_id")): c for c in candidates}
    selected: list[dict[str, Any]] = []
    for cluster in mapping:
        members = [
            by_id[str(cid)]
            for cid in cluster.get("candidate_ids", [])
            if str(cid) in by_id
        ]
        if not members:
            continue
        representative = max(members, key=_quality)
        item = dict(representative)
        item["origin_ids"] = [str(c.get("candidate_id")) for c in members]
        item["query_ids"] = sorted(
            {str(q) for c in members for q in c.get("query_ids") or []}
        )
        selected.append(item)
    selected.sort(
        key=lambda c: (int(c.get("route_index", 0)), int(c.get("route_rank", 0)))
    )
    return selected


def enforce_total_budget(
    sources: list[dict[str, Any]], budget: int = MAX_RESULTS_CHARS
) -> list[dict[str, Any]]:
    remaining = budget
    output: list[dict[str, Any]] = []
    for source in sources:
        if remaining <= 0:
            break
        item = dict(source)
        text = str(item.get("text") or "")
        if len(text) > remaining:
            item["text"] = text[:remaining].rstrip()
            item["truncated"] = True
        remaining -= len(str(item.get("text") or ""))
        output.append(item)
    return output
