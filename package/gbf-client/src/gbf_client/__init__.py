"""GBF（碧蓝幻想）角色数据客户端。

只做「按需发缩略图」需要的部分：角色总表 + 280x160 缩略图；不含武器、技能正文。
"""

from gbf_client.build import BuildError, check, latest_version, promote, pull, verify
from gbf_client.client import GbfClient, GbfError, RawPage
from gbf_client.config import PAGES, BuildLayout
from gbf_client.scheduler import refresh_once, start_refresh_task
from gbf_client.state import PageState, State
from gbf_client.tables import Character, TableError, build_characters, parse_tabx

__all__ = [
    "PAGES",
    "BuildError",
    "BuildLayout",
    "Character",
    "GbfClient",
    "GbfError",
    "PageState",
    "RawPage",
    "State",
    "TableError",
    "build_characters",
    "check",
    "latest_version",
    "parse_tabx",
    "promote",
    "pull",
    "refresh_once",
    "start_refresh_task",
    "verify",
]
