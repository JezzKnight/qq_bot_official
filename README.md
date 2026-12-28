# qq_bot_official

QQ 开放平台（官方 API）专用的 AI 群聊/私聊机器人。基于 NoneBot2 + `nonebot-adapter-qq`，
通过 WebSocket 接收事件，复用一套平台无关的对话核心（记忆、提示词、工具、模型网关）。

## 能力

- 群聊 @ 机器人 / 私聊对话，支持多段回复（仅首条被动回复带引用）
- 长期记忆（PostgreSQL）：个人线程、群摘要、语义记忆、术语库、称呼
- 工具：联网搜索（fast/standard/deep；证据不足时自动换 query 补查一次）、表情包、记忆读写、历史查询
- 视频理解：用户发送视频/转发视频链接，yt-dlp 获取、ffmpeg scdet 抽关键帧、B 站 CC 字幕辅助，视觉模型总结；默认后台处理，先回“稍等”，不阻塞当前对话；分析成功的笔记写入 PostgreSQL `video_notes`，同一视频下次直接复用
- 指令：`/help`、`/reset`、`/reset all`（管理员）、`/usage`、`/balance`、`/model`、`/whoami`、`/reboot`（管理员）；`/reset group` 已下线，不再支持单独清理群摘要
- 群主开启"接收全量消息"后，可记录普通群消息用于群上下文
- `/pc`（群聊和私聊，默认关闭，**尚未在真实环境验证**）：让自己绑定的 Windows 电脑运行登记过的程序，见下面“远程操作电脑”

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
| `QQ_AT_SAMPLING_ENABLED` | 设 true 后保存明确 @ bot 的回放样本，默认 false |
| `DATABASE_URL` | PostgreSQL 一行连接串（`postgresql://user:password@host:5432/db`，特殊字符需 URL 编码）|
| `STICKERS_DIR` | 表情包目录 |
| `DEEPSEEK_API_KEY` / `GLM_API_KEY` | 模型与搜索密钥 |
| `PERCEPTION_BASE_URL` / `PERCEPTION_API_KEY` / `PERCEPTION_MODEL` | 群聊接话判断、关键词分类和过渡句。三项缺一时保留规则判断，模糊情况跳过，过渡句使用兜底文本 |
| `VISION_BASE_URL` / `VISION_API_KEY` / `VISION_MODEL` | 视频、回复时看引用图和私聊图用的视觉模型 |
| `STICKER_VISION_BASE_URL` / `STICKER_VISION_API_KEY` / `STICKER_VISION_MODEL` | 后台群图片采集（表情包识图）用的视觉模型；三项全空时沿用 `VISION_*`，只填一部分时采集不启动 |
| `STICKER_COLLECTION_ENABLED` | 表情包收集开关，默认 `true`；`false` 时不下载、不分析、不新增表情包，群图片在需要回复时当场识图，已收集的仍可发送 |
| `BILIBILI_COOKIE` | B 站登录 Cookie（AI 字幕需要；至少 `SESSDATA=...`）|
| `VIDEO_UNDERSTANDING_ENABLED` | 视频理解总开关：`true` 解析视频（工具 + 后台任务）；其余参数见 `config/video.yaml` |
| `AUTO_CONVERSATION_ENABLED` | 对话拉起总开关：`true` 自动接话；`false` 只响应 @bot/私聊 |

`/model` 只切换当前会话的对话模型。感知和视觉各自填写 OpenAI 兼容根地址、密钥及平台实际模型 ID，示例见 `.env.example`。修改后重启进程，Docker 部署需重建容器以加载新环境变量。

## 结构

```
config/conversation.yaml  # 对话机制参数（概率/窗口/关键词/judge/会话图）
config/video.yaml         # 视频上限/抽帧/超时/模型（Cookie 仍在 .env）
config/model.yaml         # 模型端点、展示名、采样参数
config/memory.yaml        # 记忆窗口、压缩、保留策略
config/stickers.yaml      # 表情包清单与使用时机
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
- 对话里没有定时提醒和主动消息（相关工具与调度代码已移除）；只有 `/pc` 的结果回报会用主动消息
- 视频工具：单次最多 30 分钟 / 512MB、默认 12 帧；无 ASR，B 站 AI 字幕需要 Cookie；抖音未重点验证

## 远程操作电脑（/pc）

在群里 @ 机器人或私聊发指令，操作**自己绑定**的电脑：启动登记过的程序、看进度、停止、截屏、结束后收到结果。电脑上装客户端 `pc_agent`（独立仓库），由它主动连到服务器，电脑不需要公网地址。设计见 `docs/superpowers/specs/2026-12-24-pc-remote-design.md`（第 18 节）。

> 当前状态：服务端自动化测试已通过（Linux）；客户端的配对界面、服务端部署、群消息与 Windows 真机联调尚未做过，下面的步骤请边做边核对。

```
/pc                                    看电脑和任务状态
/pc bind <配对码>                      绑定电脑（不带码时回复怎么绑）
/pc run <程序> [动作] [参数=值] [@电脑]
/pc ai [@电脑] <一句话>                让电脑上的 AI 操作桌面，要先在客户端里开启
/pc allow <码>、/pc deny <码>          回答 AI 的询问
/pc stop [程序] [@电脑]                停任务，或关掉开着的程序
/pc shot [@电脑]                       看当前屏幕，要先在客户端里开启
/pc unbind <电脑>                      只解除你在当前会话的绑定
/pc help [程序]
```

- **绑定**：客户端取配对码（8 位，5 分钟，用一次作废），在群里或私聊发 `/pc bind <配对码>`，再到电脑上核对标识并点确认。每个群和私聊要各绑一次。
- **归属**：按“机器人 + 群 + 发送人”区分。任何人只能操作、截图自己绑定的电脑；每个身份最多 5 台，每台电脑最多 20 个绑定。同一台电脑的别的身份只看得到“正在执行其他任务”，也停不了。
- **群里全员可见**：回复里的电脑名、程序标题、进度、结果、标识尾号和截图，群里所有人都看得到。截屏前想清楚。
- **解绑**：聊天里 `/pc unbind <电脑>`，或在客户端里移除任意一条。立即生效；正在跑的程序不会停，但不再回报。

### AI 操作（/pc ai）

整句话原样交给电脑上的 dsh 操作桌面，设计见 `docs/superpowers/specs/2026-12-26-pc-dsh-desktop-design.md`。

> 当前状态：服务端自动化测试已通过；客户端代码完成但后半部分 pytest 未跑，联调和真机验证未做。上面客户端一侧的行为以设计为准。

- 默认关闭，只能在电脑上开启。能用哪些应用在客户端里勾选；清单外的应用会在发起任务的会话里问一次，只有发起人能回答，3 分钟不回答就停止任务。
- 结论分段发回，最多 3000 字。标题写“结果未核实”：AI 说做完了不等于做成了，以电脑上的实际内容为准。
- dsh CLI 和所需插件由用户自己安装，版本要在客户端里检查通过。
- 任务正文不进本项目的数据库和日志，但 dsh 会在电脑上保留会话记录；由 AI 打开的传统程序可能随任务结束被关闭，未保存的内容会丢。
- 群里发起的任务，询问和结论全群可见。
- 限制：整句话 1–2000 字；一次只跑一个任务，每次最多问 3 次、总时限 15 分钟；命令行只读；终端类应用和 pc_agent 自身一律拒绝；电脑锁屏会停止任务。
- **UAC 风险**：dsh 以降低后的普通权限运行。但 UAC 设为“从不通知”且登录用户是管理员时，它可以不弹提示提回管理员，降权不起作用；客户端照常启动，只做提示。关闭 UAC 或用内置 Administrator 登录时拒绝启动。
- 屏幕内容和界面文字会发给在 dsh 里选的模型服务商，与 `/pc shot` 的开关无关。
- 服务端要和支持 `/pc ai` 的新客户端一起部署，不兼容旧客户端。
- 任务开始较久之后的询问要靠主动消息，**群主动消息没有实测过**；发不出去时任务会停止，建议先在客户端里设好应用清单。

### 服务端部署（Docker Compose）

1. 在服务器的 `.env` 里加上（全部变量见 `.env.example`）：

   ```
   PC_ENABLED=true
   PC_PUBLIC_ADDRESS=<服务器公网 IP>:8765
   ```

2. 服务器上自己的 `docker-compose.yaml` 不入库，也不会随 `git pull` 更新，要手动给 `qqbot` 服务加端口映射。接入 `1panel-network` 这类桥接网络时必须发布端口（改用 host 网络则不需要）：

   ```yaml
       ports:
         - "8765:8765"
   ```

3. 云厂商安全组和 1Panel 防火墙放行 TCP 8765。Docker 发布的端口通常会绕过 ufw，以安全组为准。
4. 确认 `./data` 挂载到 `/app/data`，且容器用户（`QQBOT_UID` / `QQBOT_GID`）可写，然后重建启动：

   ```bash
   docker compose up -d --build
   docker compose logs qqbot | grep 电脑
   ```

   应看到“电脑连接服务已启动 端口 8765 指纹 …”。启动失败只影响 `/pc`，原因在日志里。数据库表在首次连库时自动建好。
5. 在另一台机器上确认端口和证书（输出去掉冒号、转小写后应等于日志里的指纹）：

   ```bash
   openssl s_client -connect <公网 IP>:8765 -tls1_3 </dev/null 2>/dev/null \
     | openssl x509 -noout -fingerprint -sha256
   ```

6. 备份 `data/pc/`（`cert.pem` 和 `key.pem`，私钥要妥善保管）。客户端只认这张证书的指纹，丢失或更换后所有电脑都要重新绑定。只丢私钥时服务拒绝启动，从备份恢复即可。

不用 Docker（systemd 部署）时只需第 1、3、5、6 步，重启服务生效。

### 确认服务器看到的客户端来源 IP

未完成鉴权的连接按来源 IP 限 5 个（总共 20 个）。如果 Docker 把所有来源都显示成网关地址，这个限制就变成全体共用 5 个。至少连上一台电脑后，在宿主机上看 `Peer Address` 一列：

```bash
sudo nsenter -t "$(docker inspect -f '{{.State.Pid}}' qqbot)" -n ss -tn 'sport = :8765'
```

- 是电脑所在网络的公网 IP：不用处理。
- 是 `172.x` 之类的网关地址：只在很多电脑同时重连时（比如机器人刚重启）有影响，超出的连接被直接断开，客户端退避后重连。电脑多到经常撞上限时，要改 `qq_bot/pc/link.py` 里 `LinkLimits.pending_per_ip` 并重新构建（没有对应的环境变量）。

### 电脑端

1. 在 Windows 上按 `pc_agent` 仓库的 README 运行 `scripts\build.ps1`，解压到 `C:\Program Files\pc_agent`。
2. 从机器人启动日志里复制“服务器串”（`docker compose logs qqbot | grep 服务器串`），在客户端里填一次。改了 `PC_PUBLIC_ADDRESS` 要重新填。
3. 在客户端里取配对码，到群里或私聊发 `/pc bind <配对码>`，回电脑上点确认。
4. 在客户端里添加程序、设置它的位置、勾选允许远程执行的动作。AALC 还要按客户端 README 改它自己的几项设置。
5. 电脑不要自动睡眠、不要自动锁屏。

### 程序的启动、状态与关闭

启动一个程序和程序是否开着是两件事：

- `/pc run <程序>`：启动完就结束，直接回“已启动”，之后没有“跑完了”，也不占任务位置（AALC 在跑时照样能启动别的程序）。“已启动”只表示进程拉起来了，随后闪退不会提醒。
- `/pc`：多一行“开着 <程序>”，列出按 exe 完整路径认出的、还开着的程序（含手动打开的），最多晚 10 秒。
- `/pc stop <程序>`：关掉它。要先在客户端里给这个程序勾选“关闭”（默认不勾选，已有的程序要编辑一次）。会先请求关闭窗口，5 秒后强制结束，手动打开的实例也一起关，没保存的内容可能丢。
- `/pc stop` 不带名字仍只停任务。
- 需要“结束后通知”的程序（备份脚本之类），在客户端里勾选单独的动作“启动并等它结束”，原来的同名配置项已去掉。
- 别的会话（包括同一个人的另一个群或私聊）启动的程序，这里看不到也关不掉；两个会话都启动过的，只能在电脑上关。
- 用启动器打开的程序，在客户端里填“实际运行的程序”，否则认不出开着。不要对 `python.exe`、`cmd.exe` 这类多个程序共用的 exe 开启“关闭”。

> 当前状态：服务端已实现；客户端代码在 `pc_agent` 的 `feat/pc-program-status` 分支，pytest 未跑，联调和真机未做。先更新服务端再更新客户端。设计见 `docs/superpowers/specs/2026-12-26-pc-program-status-design.md`。

### 结果回报与群消息实测

任务结束距发指令不到 55 分钟时回复原消息；超过后只能发主动消息，群里的主动消息会在开头带发起人的标识。QQ 平台是否放行、被动回复实际有效多久**都没有实测过**。送不出去的结果会在同一个人下次在同一会话发 `/pc` 指令时补上。

验证方法：在群里启动一个超过 1 小时的任务，看结束时群里是否收到通知；服务端日志里有发送结果。

### 端到端测试

在 `pc_agent` 仓库的 `tests/test_e2e.py`，用环境变量指向本仓库，运行方法写在文件开头。

## Docker 部署与 @ 回放采样

在有 Docker Compose 的 Linux 服务器上运行。示例把 bot 接入 1Panel 已创建的 `1panel-network`。在 `.env` 中将 `DATABASE_URL` 的主机改为该网络中 PostgreSQL 的容器名或网络别名，端口使用容器内端口（默认 `5432`）。沿用已有的数据库账户和目标数据库，应用首次连接时会运行现有的表结构迁移。

```bash
cp -n .env.example .env
cp -n docker-compose.example.yaml docker-compose.yaml
install -d -m 700 data logs
export QQBOT_UID="$(id -u)" QQBOT_GID="$(id -g)"
```

填写 `.env` 中的 QQ、模型和数据库配置后运行 `docker compose up -d --build`。访问 PyPI 较慢时，可以为构建指定国内镜像。

```bash
docker compose build --build-arg UV_INSTALL_INDEX_URL=https://pypi.tuna.tsinghua.edu.cn/simple && docker compose up -d
```

这条命令使用本机的 `docker-compose.yaml`。`UV_INSTALL_INDEX_URL` 同时用于安装 `uv` 和应用依赖，应用依赖的版本与文件哈希仍由 `uv.lock` 指定。构建器缓存已下载的依赖，供同一构建器的后续构建使用。

需要采样时先在 QQ 群开启全量消息，再在 `.env` 里设置 `QQ_GROUP_FULL_MESSAGES=true` 和 `QQ_AT_SAMPLING_ENABLED=true`，然后重新运行 `up -d`。部署模板是 `docker-compose.example.yaml`。本机覆盖文件 `docker-compose.yaml` 和 `.env` 由 Git 忽略。

样本位于宿主机的 `data/at-samples/`，每个明确 @ 的平台消息对应一个 JSON 文件。`trigger` 是实际 @ 事件，`history` 是处理该事件之前观察到的同群最近 30 条消息，包含先前已经确认发送的 bot 消息。`replies` 按 QQ API 确认的每条回复追加，文本取发送时的内容，图片等媒体只记类型。发送失败的分段没有确认记录，发送成功的其他分段正常保留。

采样器在进程内保存普通群消息的近期窗口，只有明确 @ 时才把该窗口写入样本。刚启动、尚未收到足够消息或平台全量接收未开启时，`history` 可能短于 30 条。回放时可直接读取这些 JSON，按 `trigger` 和 `history` 组装 A/B 的共同输入，用 `replies` 核对线上实际回复。样本含群聊原文，请保存在受控目录。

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

