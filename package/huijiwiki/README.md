# huijiwiki

灰机（huijiwiki）平台的数据客户端：同一套平台逻辑服务多个游戏 wiki，把「数据表 +
缩略图」增量同步到本地，供 bot 按名字查询后直接使用。

目前内置游戏适配器：`gbf`（碧蓝幻想，<https://gbf.huijiwiki.com>）。新增游戏只需
写一个 `GameSpec`，平台层（限速/重试/指纹/条件请求/版本化产物）完全复用。

## 为什么按「平台 + 适配器」设计

灰机的每个游戏是一个独立子域（`gbf.huijiwiki.com`、`x.huijiwiki.com`…），但底下
都是同一个 MediaWiki 1.38 平台：`Data:` 命名空间存 `.tabx` 全量表、`action=raw`
取原文、`recentchanges` 探测改动、`allimages` 枚举图片。差异只在游戏页名和表格
字段，所以平台层参数化 `host`，游戏层只声明 `pages` 与解析函数。

## 安装

```bash
# 在仓库内（uv workspace 成员）
uv sync

# 或独立使用
pip install "package/huijiwiki"

# 需要写入 PostgreSQL 时（可选依赖）
pip install "package/huijiwiki[db]"
```

## 命令行

```bash
huijiwiki --game gbf --data-dir data/gbf check    # 探测 Data 页有没有改动（1 个请求）
huijiwiki --game gbf --data-dir data/gbf pull     # 抓表 + 补缩略图，产出新版本
huijiwiki --game gbf --data-dir data/gbf status   # 看游标与最新版本
huijiwiki --game gbf --data-dir data/gbf verify   # 校验产物完整性
huijiwiki --game gbf --data-dir data/gbf promote 20260101T000000Z   # 手动回退/切换
huijiwiki --game gbf --data-dir data/gbf load --ensure-schema        # 灌进 PostgreSQL
```

`load` 把 `current` 指向的版本整表替换进数据库（`gbf_character` / `gbf_ability` /
`gbf_dataset`），建表是幂等的；连接串取 `--database-url` 或 `DATABASE_URL`。

首次全量建议分块跑，避免一次打太多请求：

```bash
huijiwiki --game gbf pull --image-limit 200    # 重复执行即可续跑
```

## Python 用法

```python
from pathlib import Path

from huijiwiki import BuildLayout, WikiClient, get_game, pull

spec = get_game("gbf")  # 换成别的游戏适配器即可复用同一套代码
layout = BuildLayout(root=Path("data") / spec.key, spec=spec)

async with WikiClient(spec) as client:
    result = await pull(client, layout, spec)
    print(result.describe())
```

读取产物：

```python
import json

records = json.loads((layout.current_link / spec.record_file).read_text("utf-8"))
```

## 更新策略

- 探测：`recentchanges` 按命名空间过滤，一次请求；游标存在 `state.json`。
- 抓取：对变动的数据页发 `If-Modified-Since`，没变返回 304（0 字节）。
- 图片：`allimages&aiprefix=` 按文件名枚举，只下本地没有的，游标可中断续跑；
  每张图按目录（characters / weapons / summons）落到 `thumbs/<目录>/`，配了对象存储就
  「抓到一张传一张」，失败只告警、由 `huijiwiki sync` 补传。
- 产物：每个版本一个目录 + `manifest.json`，`current` 软链接原子切换，保留最近 4 版。
- 定时：`start_refresh_task` 每 6 小时探测一次（±10% 抖动），无变化只花 1 个请求。

## 迁移

表结构由包自己管：`src/huijiwiki/schema/*.sql` 按文件名顺序执行，已应用版本记在
`huijiwiki_schema_version`（与主库 `qq_bot` 的 `schema_version` 互不影响）。

- `huijiwiki --game gbf load --ensure-schema` 会先做迁移再灌数据
- 命令行会自己向上查找 `.env`（`DATABASE_URL` / `S3_*` 不必先 `source`）
- 已有旧表、没有版本表的库会自动把 `001_init` 标记为已应用（不会重复执行）
- 加列/改列：新增 `00X_xxx.sql`，不要改历史脚本

## 对象存储

```bash
export S3_ACCESS_KEY=... S3_SECRET_KEY=...
huijiwiki --game gbf pull --storage s3 \
  --s3-endpoint http://127.0.0.1:9000 --s3-bucket game --s3-prefix gbf
huijiwiki --game gbf sync --storage s3 ...   # 把本地已有的图补齐到远端
```

对象键按分类分目录：`gbf/characters/M_<id>_<nn>.jpg`、`gbf/weapons/M_<id>.jpg`、
`gbf/summons/M_<id>.jpg`。S3 后端需要 `huijiwiki[s3]`（boto3）；单机只想落盘就用默认的 local。

## 新增游戏

1. 在 `src/huijiwiki/games/` 下写模块，构造 `GameSpec`（一个游戏可以有多张表 / 多个目录）：

```python
MY = GameSpec(
    key="mygame",
    host="https://mygame.huijiwiki.com",
    catalogs={
        "characters": CatalogSpec(
            key="characters",
            table_page="Data:角色列表.tabx",
            record_file="characters.json",
            image_rule=ImageRule(
                prefix="M_", pattern=..., id_from_match=..., name_from_match=...
            ),
            image_prefix="M_",
        ),
    },
    parse_page=lambda key, payload: [...],  # 返回 list[dict]
)
```

2. 在 `games/__init__.py` 的 `GAMES` 里登记。

## 许可与礼仪

灰机的内容默认 CC BY-SA，图片版权归各游戏发行方。人机协议要求自动化获取前取得
书面授权（<https://www.huijiwiki.com/p/237>）；本包默认 1.5s 间隔、封面图用 280×160
缩略图，请勿调成高频批量抓取。
