"""副本口语名 → wiki 页面标题。

只做实体消歧，不存任何打法或配队结论；wiki 页面路径统一是 ``Boss/<标题>``。
"""

from __future__ import annotations

#: 键统一小写，值是中文 wiki 的 Boss 页标题（不含 ``Boss/`` 前缀）。
RAID_TITLES: dict[str, str] = {
    "老七": "希耶提HL",
    "老7": "希耶提HL",
    "希耶提": "希耶提HL",
    "希耶提hl": "希耶提HL",
    "七天": "希耶提HL",
    "风七": "希耶提HL",
    "siete": "希耶提HL",
    "水3.0": "利维坦·沧溟玛格纳HL",
    "水三零": "利维坦·沧溟玛格纳HL",
    "沧溟": "利维坦·沧溟玛格纳HL",
    "利维坦沧溟": "利维坦·沧溟玛格纳HL",
    "利维坦·沧溟玛格纳hl": "利维坦·沧溟玛格纳HL",
    "泥鳅3.0": "利维坦·沧溟玛格纳HL",
    "极巴": "究极巴哈姆特HL",
    "究极巴": "究极巴哈姆特HL",
    "究极巴哈": "究极巴哈姆特HL",
    "究极巴哈姆特": "究极巴哈姆特HL",
    "究极巴哈姆特hl": "究极巴哈姆特HL",
    "ubaha": "究极巴哈姆特HL",
    "无限": "无限HL",
    "无限hl": "无限HL",
    "ムゲン": "无限HL",
    "mugen": "无限HL",
    "无限龙": "无限HL",
    "齐格飞": "齐格飞HL",
    "齐格飞hl": "齐格飞HL",
    "齐格弗里德": "齐格飞HL",
    "ジークフリート": "齐格飞HL",
    "siegfried": "齐格飞HL",
    "科斯莫拉": "科斯莫斯HL",
    "科斯莫斯": "科斯莫斯HL",
    "科斯莫斯hl": "科斯莫斯HL",
    "コスモス": "科斯莫斯HL",
    "cosmos": "科斯莫斯HL",
    "柯姐": "科斯莫斯HL",
    "柯洁": "科斯莫斯HL",
    "阿加斯提亚": "阿加斯提亚HL",
    "阿加斯提亚hl": "阿加斯提亚HL",
    "アガスティア": "阿加斯提亚HL",
    "agastia": "阿加斯提亚HL",
    "坏兽": "阿加斯提亚HL",
    "迪亚斯珀拉": "迪亚斯珀拉HL",
    "迪亚斯珀拉hl": "迪亚斯珀拉HL",
    "ディアスポラ": "迪亚斯珀拉HL",
    "diaspora": "迪亚斯珀拉HL",
    "水机神": "迪亚斯珀拉HL",
}


def resolve_raid_title(text: str) -> str | None:
    """把口语名/标题归一成 wiki 标题；认不出返回 ``None``。"""
    value = (text or "").strip()
    if not value:
        return None
    direct = RAID_TITLES.get(value.lower())
    if direct:
        return direct
    for alias, title in RAID_TITLES.items():
        if alias in value.lower():
            return title
    return value
