# gamekee

GameKee（<https://www.gamekee.com>）平台的数据客户端：同一套 API 服务多个游戏 wiki，
把「角色总表」增量同步到本地，供 bot 按名字查询。

目前内置游戏适配器：`bd2`（棕色尘埃2）。新增游戏只需写一个 `GamekeeSpec`。

## 平台要点（都踩过）

- 游戏靠请求头 `game-alias` 区分（BD2 是 `zsca2`），总表地址由
  `/v1/bdRoster/query-role-list-json` 返回。
- `api-cdn` 必须带**根路径** Referer（`https://www.gamekee.com/`）与 Origin，
  否则返回 HTTP 567 拦截页；`data.json` 支持 ETag，没变时 304。
- 图片在 `cdnimg-v2`，同样要 Referer；追加 `?x-oss-process=image/format,webp`
  可把 PNG 压到约 1/9。
- 角色面板（HP/ATK 等）不在总表里：`/v1/content/detail/{content_id}` →
  `content_cdn` → 再取一次，才拿到约 139KB 的表格 JSON。

## 安装

```bash
# 在仓库内（uv workspace 成员）
uv sync

# 或独立使用
pip install "package/gamekee"
```

## 命令行

```bash
gamekee --game bd2 --data-dir data/bd2 pull     # 条件请求总表，有变则产出新版本
gamekee --game bd2 --data-dir data/bd2 check    # 只看总表有没有变（1 个请求）
gamekee --game bd2 --data-dir data/bd2 status   # 看本地版本与记录数
```

## Python 用法

```python
from pathlib import Path

from gamekee import GamekeeClient, get_game
from gamekee.build import pull

spec = get_game("bd2")
async with GamekeeClient(spec.alias) as client:
    result = await pull(client, spec, Path("data/bd2"))
    print(result.describe())
```

读面板：

```python
async with GamekeeClient(spec.alias) as client:
    panel = await client.fetch_panel(content_id=678097)
    print(panel["stats"])
```

## 产物布局

```
data/bd2/
  raw/dataset.json        # 原始总表（2MB 左右）
  build/<版本>/records.json
  state.json              # ETag、版本列表、记录数
  current -> build/<版本>  # 原子切换，保留最近 4 版
```

## 新增游戏

1. 在 `src/gamekee/games/` 下写模块，构造 `GamekeeSpec`（`key`/`alias`/`title`/
   `dataset_url`/`parse_page`）。
2. 在 `games/__init__.py` 的 `GAMES` 里登记。

## 许可与礼仪

数据与图片版权归各游戏发行方。默认 1s 间隔、条件请求（304 不重复下载），
请勿调成高频批量抓取。
