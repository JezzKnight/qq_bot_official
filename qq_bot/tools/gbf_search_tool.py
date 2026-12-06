"""`gbf_search`：按副本 + 打法做多路社区检索，返回合并后的证据上下文。

不依赖模型自己拼 query：固定并行跑「阵容 / 到线 / 作业 / NGA / 2T / 3T」
等宽查询，避免一上来就把没听过的队伍名筛掉。
"""

from __future__ import annotations

from typing import Any

from qq_bot.gbf.names import resolve_raid_title
from qq_bot.search.rerank import build_context, normalize_url

from .registry import register_tool
from .search_tool import _get_pipeline

_LIMIT = 12
_PER_QUERY = 5
_SPEED_KEYS = ("速刷", "周回", "蓝箱", "到线", "1t", "3t", "1T", "3T")


def build_queries(boss: str, playstyle: str = "") -> list[str]:
    """宽查询优先；速刷/蓝箱类先补 2T、3T，避免被单一队伍名带偏。"""
    boss = boss.strip()
    playstyle = playstyle.strip()
    if not boss:
        return []
    base = " ".join(part for part in ("碧蓝幻想", boss, playstyle) if part)
    queries: list[str] = []
    if any(key in playstyle for key in _SPEED_KEYS):
        queries.extend(
            [
                f"碧蓝幻想 {boss} 2T 到线 阵容",
                f"碧蓝幻想 {boss} 3T 到线 阵容",
            ]
        )
    queries.extend(
        [
            f"{base} 阵容",
            f"{base} 到线",
            f"{base} 作业",
            f"site:bbs.nga.cn {base}",
        ]
    )
    return list(dict.fromkeys(query.strip() for query in queries if query.strip()))


def _keep(item: Any, boss: str, canonical: str) -> bool:
    """同一副本的不同叫法都算命中；明显跑题的“box 咨询”类结果直接丢掉。"""
    title = str(item.title or "")
    text = f"{title} {item.content or ''}"
    names = {boss, canonical, canonical.replace("HL", "")}
    if any(name and name in title for name in names):
        return True
    if "gbf.huijiwiki.com" in item.url:
        return True
    if any(key in title for key in ("攻略心得", "攻略", "资料整理")):
        return any(name and name in text for name in names)
    return False


def round_robin(batches: list[list[Any]], *, limit: int = _LIMIT) -> list[Any]:
    """每个 query 轮流取前几条，保证不同检索路线都有人进上下文。"""
    selected: list[Any] = []
    seen: set[str] = set()
    for rank in range(_PER_QUERY):
        for batch in batches:
            if rank >= len(batch):
                continue
            item = batch[rank]
            key = normalize_url(item.url)
            if not key or key in seen:
                continue
            seen.add(key)
            selected.append(item)
            if len(selected) >= limit:
                return selected
    return selected


async def search_many(boss: str, playstyle: str = "") -> tuple[list[str], list[Any]]:
    """并行跑多组 query，返回 (queries, 按 query 轮转合并后的条目)。"""
    queries = build_queries(boss, playstyle)
    if not queries:
        return [], []
    canonical = resolve_raid_title(boss) or boss
    pipeline = await _get_pipeline()
    batches = await pipeline.run_raw(queries, mode="fast")
    filtered = [
        [item for item in batch if _keep(item, boss, canonical)] or batch
        for batch in batches
    ]
    return queries, round_robin(filtered)


@register_tool(
    name="gbf_search",
    description=(
        "检索《碧蓝幻想》(GBF) 某个副本的社区作业（NGA / B站 / wiki 转载）。\n\n"
        "## 何时调用\n"
        "用户问副本配队、速刷/蓝箱/1T/3T/残业/FA/手操打法时，先调 `gbf_boss` 读机制，"
        "再调这个工具拿社区作业；不要自己拼 `search` 的 query 去猜队伍名。\n\n"
        "## 规则\n"
        "- 输入副本名和打法即可，例如 boss=老七、playstyle=速刷蓝箱线。\n"
        "- 工具会并行搜「阵容 / 到线 / 作业 / NGA / 2T / 3T」等多组宽查询，"
        "再合并去重；结果里的队伍名、武器名、角色黑话都可以作为下一轮核对的线索。\n"
        "- 返回的是证据摘要，不是结论；要自己判断哪套适合用户，并附来源。\n"
        "- 结果不足时再用 `search` 针对具体队伍名/武器名补查。\n"
    ),
    parameters={
        "type": "object",
        "properties": {
            "boss": {
                "type": "string",
                "description": "副本名或黑话，例如「老七」「水3.0」「极巴」「无限」。",
            },
            "playstyle": {
                "type": "string",
                "description": (
                    "打法，例如「速刷蓝箱线」「1T」「3T」「FA」「残业」「手操」。"
                    "留空表示只按副本搜。"
                ),
            },
        },
        "required": ["boss"],
    },
)
async def gbf_search(boss: str, playstyle: str = "") -> str:
    """按副本 + 打法并行检索社区作业"""
    name = (boss or "").strip()
    if not name:
        return "请提供副本名，例如「老七」「水3.0」「极巴」。"
    try:
        queries, items = await search_many(name, playstyle)
    except Exception as exc:  # noqa: BLE001 —— 检索失败要转成工具可读错误
        return f"[搜索失败] {exc}"
    if not items:
        return f"没有搜到「{name} {playstyle}」的有效结果。"
    head = "检索词：" + " / ".join(queries)
    return head + "\n\n" + build_context(items)
