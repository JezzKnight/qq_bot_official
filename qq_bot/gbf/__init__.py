"""GBF（碧蓝幻想）角色数据流水线。

只做「按需发缩略图」需要的部分：角色总表 + 280x160 缩略图；不含武器、技能正文。
"""

from qq_bot.gbf.config import BuildLayout

__all__ = ["BuildLayout"]
