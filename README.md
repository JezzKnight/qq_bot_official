# qq_bot_official

QQ 开放平台（官方 API）专用的 AI 群聊/私聊机器人。基于 NoneBot2 + `nonebot-adapter-qq`，
通过 WebSocket 接收事件，复用一套平台无关的对话核心（记忆、提示词、工具、模型网关）。

## 能力

- 群聊 @ 机器人 / 私聊对话，支持多段回复（仅首条被动回复带引用）
- 长期记忆（PostgreSQL）：个人线程、群摘要、语义记忆、术语库、称呼
- 工具：联网搜索（fast/standard/deep；证据不足时自动换 query 补查一次）、表情包、记忆读写、历史查询
- 视频理解：用户发送视频/转发视频链接，yt-dlp 获取、ffmpeg scdet 抽关键帧、B 站 CC 字幕辅助，视觉模型总结；默认后台处理，先回“稍等”，不阻塞当前对话；分析成功的笔记写入 PostgreSQL `video_notes`，同一视频下次直接复用
- 指令：`/help`、`/reset`、`/reset group`（管理员）、`/reset all`（管理员）、`/usage`、`/model`、`/whoami`、`/reboot`（管理员）
- 群主开启"接收全量消息"后，可记录普通群消息用于群上下文

## 快速开始

```bash
sudo apt install -y ffmpeg   # 视频抽帧依赖
uv sync
cp .env.example .env     # 填 AppID/AppSecret、DATABASE_URL、各 API Key
./run_bot.sh
```

启动成功的日志：

```
Loaded adapters: QQ
QQ | Bot <AppID> connected
```

## 配置（.env 关键项）

| 键 | 说明 |
|---|---|
| `QQ_BOTS` | 机器人 AppID/AppSecret/intent（JSON；按钮面板需要 `interaction:true`）|
| `QQ_IS_SANDBOX` | 是否沙盒 |
| `QQ_GROUP_FULL_MESSAGES` | 群主开启全量消息后设 true |
| `DATABASE_URL` | PostgreSQL 一行连接串（`postgresql://user:password@host:5432/db`，特殊字符需 URL 编码）|
| `STICKERS_DIR` | 表情包目录 |
| `DEEPSEEK_API_KEY` / `GLM_API_KEY` | 模型与搜索密钥 |
| `BILIBILI_COOKIE` | B 站登录 Cookie（AI 字幕需要；至少 `SESSDATA=...`）|
| `VIDEO_UNDERSTANDING_ENABLED` | 视频理解总开关：`true` 解析视频（工具 + 后台任务）；其余参数见 `config/video.yaml` |
| `AUTO_CONVERSATION_ENABLED` | 对话拉起总开关：`true` 自动接话；`false` 只响应 @bot/私聊 |

## 结构

```
config/conversation.yaml  # 对话机制参数（概率/窗口/关键词/judge/会话图）
config/video.yaml         # 视频上限/抽帧/超时/模型（Cookie 仍在 .env）
config/model.yaml         # 模型端点、展示名、采样参数
config/memory.yaml        # 记忆窗口、压缩、保留策略
config/stickers.yaml      # 表情包清单与使用时机
config/gbf.yaml           # GBF 数据自动刷新（开关/间隔/数据目录）
qq_bot/
├── platform/           # 端口（Incoming/ReplyTarget）与 QQ 适配器
├── chat/               # 一轮对话核心、提示词、落库、用量
├── services/           # 模型工厂、记忆、表情同步、会话模型
├── tools/              # 工具注册与实现
├── search/             # 搜索管线（fast/规划/重排/reader/缓存）
├── video/              # 视频来源识别、下载、B 站 CC 字幕、scdet 抽帧、视觉分析
├── memory/             # PostgreSQL 仓储、摘要、称呼、术语
├── ai/                 # 模型网关
└── plugins/qqbot_official/  # 事件接线与指令
prompts/chat/           # chain.yaml + 各模块
```

## 平台限制

- 成员接口只返回 openid，无昵称；成员清单可能不完整
- 发送端不支持真正的 @ 某人
- 被动回复每条消息有次数上限（当前按 4 段控制）
- 定时提醒/主动消息未实现（相关工具与调度代码已移除）
- 视频工具：单次最多 30 分钟 / 512MB、默认 12 帧；无 ASR，B 站 AI 字幕需要 Cookie；抖音未重点验证

## 部署到服务器（固定 IP + Docker PostgreSQL + systemd）

只需要 `git`、`uv`，视频功能额外要 `ffmpeg`：

```bash
sudo apt install -y git ffmpeg
curl -LsSf https://astral.sh/uv/install.sh | sh

git clone <仓库地址> /opt/qq_bot_official && cd /opt/qq_bot_official
# 国内机器建议加镜像并放宽超时，避免拉 dev 依赖时超时
export UV_DEFAULT_INDEX=https://pypi.tuna.tsinghua.edu.cn/simple
export UV_HTTP_TIMEOUT=300
uv sync --frozen --no-dev          # 只装运行时依赖，不装 pytest/ruff

cp .env.example .env && chmod 600 .env
# 必改：QQ_BOTS、QQ_IS_SANDBOX=false、HOST=127.0.0.1（不要 0.0.0.0）、
#      DATABASE_URL（指向 Docker 发布的 127.0.0.1:5432）、各 API Key、ADMIN_OPENIDS

.venv/bin/python scripts/init_db.py    # 建库（账号沿用 DATABASE_URL；--create-user 可代建）
./run_bot.sh                           # 首次启动时自动建表，无需手动执行 SQL
```

- 表结构由 `qq_bot/memory/migrate.py` 在首次连库时按 `schema/v*.sql` 增量创建，重复启动幂等。
- `deploy/qqbot.service` 是 systemd 模板：复制到 `/etc/systemd/system/` 后 `enable --now`。
- QQ 开放平台 → 开发设置 → IP 白名单 填服务器固定公网 IP；群主需开启「接收全量消息」。
- 日常升级：`git pull && uv sync --frozen && sudo systemctl restart qqbot`。

## 用 Docker 部署（替代 systemd）

仓库自带 `Dockerfile` 和 `docker-compose.yml`，镜像里已经装好 `ffmpeg` 与 `fonts-noto-cjk`（视频抽帧、速报图都依赖它们），不用在宿主机再装 Python/uv。

```bash
git clone <仓库地址> /opt/qq_bot_official && cd /opt/qq_bot_official
cp .env.example .env && chmod 600 .env   # 按注释填 QQ/DATABASE_URL/API Key
docker compose build
docker compose up -d
docker compose logs -f --tail=100
```

- `docker-compose.yml` 默认 **host 网络**：容器直接用宿主机网卡，`.env` 里 `DATABASE_URL=postgresql://...@127.0.0.1:5432/...` 和对象存储地址都原样可用。
- 如果 PostgreSQL 也跑在 docker 网络里（比如 1Panel 的 `1panel-network`）：把注释里的 `network_mode`/`networks` 打开，改成 `bridge`，并把 `DATABASE_URL` 的主机名换成 PG 容器名。
- `data/`、`logs/` 通过 volume 挂进容器；升级就是 `git pull && docker compose build && docker compose up -d`。
- 容器只跑 `python bot.py`（不再用 `run_bot.sh` 的死循环，重启交给 `restart: unless-stopped`）；群里的 `/reboot` 会让容器退出，Docker 会自动拉起。
- 排错：`docker compose ps`（健康检查看进程在不在）、`docker compose exec qqbot python -m qq_bot.gbf find 莉莉`。

