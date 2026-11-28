# gbf-client

灰机 GBF wiki（<https://gbf.huijiwiki.com>）的数据客户端：把「角色总表 + 280×160
缩略图」增量同步到本地，供 bot 按名字查询后直接发图。

独立包，不依赖 `qq_bot`；任何 Python ≥3.10 的项目都能用。

## 安装

```bash
# 在仓库内（uv workspace 成员）
uv sync

# 或独立使用
pip install "package/gbf-client"
```

## 命令行

```bash
gbf-client --data-dir data/gbf check    # 探测 Data 页有没有改动（1 个请求）
gbf-client --data-dir data/gbf pull     # 抓表 + 补缩略图，产出新版本
gbf-client --data-dir data/gbf status   # 看游标与最新版本
gbf-client --data-dir data/gbf verify   # 校验产物完整性
gbf-client --data-dir data/gbf promote 20260101T000000Z   # 手动回退/切换
```

首次全量建议分块跑，避免一次打太多请求：

```bash
gbf-client pull --image-limit 200    # 重复执行即可续跑
```

## Python 用法

```python
from gbf_client import BuildLayout, GbfClient, pull

layout = BuildLayout(root="data/gbf")
async with GbfClient() as client:  # 自带限速/重试/指纹
    result = await pull(client, layout, image_limit=200)
    print(result.describe())
```

机器人进程内轮询：

```python
from gbf_client import start_refresh_task

task = start_refresh_task(interval_seconds=6 * 3600)
```

## 站点约束

- 站点前有 Cloudflare：普通 httpx/curl 会拿到 403 挑战页，本包用 `curl_cffi` 的
  Chrome 指纹（实测 200）。Requests 之间的默认间隔 1.5s。
- 灰机人机协议要求批量/自动获取前取得书面授权；本包只做**按需的最小集合**
  （角色表 + 缩略图），不抓全身立绘、不抓正文。
- 图片走 `huiji-public.huijistatic.com`，不经过 wiki API。

## 更新策略

| 层级 | 机制 | 成本 |
|---|---|---|
| 探测 | `recentchanges`（ns=3500） | 1 请求 / 次 |
| 数据表 | `action=raw` + `If-Modified-Since` | 变了才传正文，没变 304 |
| 图片 | `allimages&aiprefix=M_&aifrom=M_3` | 只补本地没有的，游标可续跑 |

产物目录：

```
<data-dir>/
├── raw/characters.tabx        # 最近一次抓到的原文
├── build/<版本>/characters.json + manifest.json
├── thumbs/<charId>_<nn>.jpg   # 280×160 缩略图（跨版本共享）
├── current -> build/<版本>    # 原子切换
└── state.json                 # recentchanges 游标 / Last-Modified / 图片进度
```

只保留最近 4 个版本，`current` 用软链接瞬时切换，回退只需改链接。
