# QQ 机器人操作用户自己的电脑：设计与实施方案

- 日期：2026-12-24。状态：待用户确认。第 2 版：改为先做通用的插件框架，AALC 是第一个挂上去的插件。
- 服务端基线：`origin/feat/conversation-state`（af8124c），从它开新分支 `feat/pc-remote`。
- 客户端：新项目 `/home/administrator/Project/personal/pc_agent`，独立 git 仓库。
- AALC 依据：浅克隆 586aee8（2026-12-23）。只读了源码，没有运行；标“待实测”的结论要在真机验证。

---

## 1. 目标与非目标

**目标（第一版）**

1. 用户私聊现有机器人发 `/pc` 指令，机器人只操作这个用户自己绑定的电脑。
2. 服务端同时连接多个客户端；一个用户可以绑多台电脑，每台有名字。
3. 客户端提供统一的插件管理：插件声明自己的配置项和动作，用户在设置窗口里添加、编辑、删除、启停任意程序。
4. 内置两个插件：**通用程序**（启动任意 exe）和 **AALC**（拉起、看进度、停止、结束后回报）。
5. 加一个新插件只加插件文件：框架、设置窗口、协议、服务端都不改。

**非目标**：用户自己放入的外挂插件（见 7.5）；聊天模型操作电脑（不改 `turn.py`、`tools/`）；群聊里使用；自动或定时截图（手动截图见第 17 节）、文件传输、任意命令；离线排队；远程改 AALC 的任务配置；机器人侧定时（AALC 自带每日定时）；改用 SQLAlchemy（已评估不改，新表沿用 asyncpg + SQL 迁移，是全局约定的项目例外）。

---

## 2. 架构与数据流

```
手机 QQ ──私聊 /pc──> QQ 开放平台 ──> 机器人进程（服务器，有公网 IP）
                                      ├─ commands.py → pc/service.py（指令）
                                      ├─ pc/store.py（PostgreSQL：设备、任务）
                                      ├─ pc/notify.py（结果回报）
                                      └─ pc/link.py（TLS WebSocket，端口 8765）
                                              ▲ 电脑主动连出，长连接
                                              │
                        pc_agent（Windows，管理员权限，登录后自启）
                          ├─ 连接 / 重连 / 补报
                          ├─ 插件框架：发现、配置、任务调度、超时、恢复、脱敏
                          └─ 插件：通用程序、AALC、以后的其他插件
```

四个概念：

| 概念 | 含义 | 例子 |
|---|---|---|
| 插件 | 一类能力的代码，随客户端发布 | 通用程序、AALC |
| 程序 | 用户用某个插件添加的一项，有名字和自己的配置。同一插件可以添加多项 | `aalc`、`steam` |
| 动作 | 插件声明的可执行操作，可带参数。用户逐个开启 | 开始 |
| 任务 | 一次动作的执行，有状态、进度和结果 | |

一次任务（以 AALC 为例，其他插件走同一条路）：

1. 用户发 `/pc run aalc`。服务端按 `(bot_id, user_openid)` 找到他的电脑，在该电脑上报的声明里找到程序和动作，校验参数，写入任务，发 `run`。
2. 客户端框架重新核对“程序已启用、动作已开启、参数合法”，写本地记录，再交给插件启动，回 `run_result`。机器人立刻回复，指令处理结束。
3. 框架每 2 秒向插件要一次进度；有变化时发 `job_update`（最快 5 秒一次）。
4. 任务结束，客户端发终态 `job_update`；服务端落库、回 `job_ack`，再向用户发送结果。
5. `/pc` 随时读取服务端保存的最近状态，不需要等电脑应答。

**职责边界**：任务状态以客户端为准，接收人以服务端为准。客户端上报里没有任何“发给谁”的字段。服务端代码里不出现任何具体程序的名字或规则，只显示和转发客户端的声明。

---

## 3. 服务端

### 3.1 模块

| 文件 | 职责 |
|---|---|
| `qq_bot/pc/protocol.py` | 协议消息（Pydantic）。只依赖标准库和 pydantic，是两端的唯一来源，客户端原样复制 |
| `qq_bot/pc/config.py` | `PcConfig`，从环境变量读取 |
| `qq_bot/pc/cert.py` | 首次启动生成自签证书，计算指纹 |
| `qq_bot/pc/binding.py` | 绑定码的签发与消费（内存）、绑定串编码 |
| `qq_bot/pc/store.py` | 设备、任务的读写 |
| `qq_bot/pc/link.py` | WebSocket 服务、鉴权、在线会话、下发与接收 |
| `qq_bot/pc/actions.py` | 按客户端的声明匹配程序和动作、解析并校验参数。纯函数 |
| `qq_bot/pc/service.py` | `/pc` 指令与回复文案 |
| `qq_bot/pc/notify.py` | 结果投递与补报 |
| `qq_bot/pc/runtime.py` | 组装以上部件，启动与关闭 |

现有文件改动：

- `plugins/qqbot_official/commands.py`：增加 `/pc` 分支与帮助一行。
- `plugins/qqbot_official/__init__.py`：在 startup / shutdown / bot_connect 钩子里调用 `runtime`；`handle_cmd` 把 `bot.self_id` 传给 `/pc` 分支。
- `pyproject.toml`、`uv.lock`：`websockets`、`cryptography` 已在锁文件里，改为直接声明。两者当前是间接依赖，不能靠别人带进来。
- `tests/conftest.py`（两处 TRUNCATE）、`tests/test_migrate.py`（表清单、版本 14 → 15）。
- `.env.example`、`docker-compose.example.yaml`、`README.md`。

### 3.2 配置

| 环境变量 | 默认 | 说明 |
|---|---|---|
| `PC_ENABLED` | `false` | 总开关。关闭时不监听端口，`/pc` 回复“没有开启” |
| `PC_PUBLIC_ADDRESS` | 空 | 写进绑定串的地址，如 `203.0.113.5:8765`。开启但为空、或不是“主机:端口”（IPv6 带方括号）时记错误日志并视为关闭 |
| `PC_LISTEN_HOST` / `PC_LISTEN_PORT` | `0.0.0.0` / `8765` | 监听地址，与 NoneBot 的 `HOST` / `PORT` 无关 |
| `PC_DATA_DIR` | `data/pc` | 证书和私钥。compose 已挂载 `./data` |

端口被占、证书不可写等启动失败只记日志，机器人其他功能照常，`/pc` 回复“电脑连接服务没有启动”。配置已开启但服务没起来时（如数据库还没就绪），私聊 `/pc` 指令和机器人连接时会重试启动。

### 3.3 接口

```python
# binding.py
@dataclass(frozen=True)
class Owner:            # openid 按 AppID 隔离，QQ_BOTS 又允许多个机器人，所以必须带 bot_id
    bot_id: str
    user_openid: str

@dataclass(frozen=True)
class BindTicket:
    owner: Owner
    origin_msg_id: str
    expires_at: datetime

class BindingCodes:
    def issue(self, owner: Owner, origin_msg_id: str) -> str: ...      # 返回一次性码
    def consume(self, code: str) -> BindTicket | None: ...            # 取出即失效
def encode_bind_string(address: str, fingerprint: str, code: str) -> str: ...

# cert.py
@dataclass(frozen=True)
class ServerIdentity:
    cert_path: Path
    key_path: Path
    fingerprint: str                                                  # 证书 DER 的 sha256
def ensure_identity(data_dir: Path) -> ServerIdentity: ...

# store.py：函数接收 asyncpg.Pool，写法同 profile_repository.py，返回 dataclass
@dataclass(frozen=True)
class Device: id: int; owner: Owner; name: str; last_seen_at: datetime | None
@dataclass(frozen=True)
class Job:
    id: str; device_id: int; device_name: str; owner: Owner
    program: str; title: str; action: str; params: ActionParams
    state: JobState; detail: str; summary: str
    origin_msg_id: str; created_at: datetime; updated_at: datetime
    finished_at: datetime | None; notify_state: NotifyState

async def bind_device(pool, owner: Owner, name: str, token_hash: str) -> Device: ...
async def authenticate(pool, device_id: int, token_hash: str) -> Device | None: ...
async def list_devices(pool, owner: Owner) -> list[Device]: ...
async def delete_device(pool, owner: Owner, name: str) -> Device | None: ...
async def create_job(pool, job: NewJob) -> bool: ...                   # False = 同一消息重复到达
async def apply_report(pool, device_id: int, report: JobReport) -> Job | None: ...
async def close_missing_jobs(pool, device_id: int, known: set[str]) -> list[Job]: ...
async def latest_jobs(pool, owner: Owner) -> list[Job]: ...            # 每台电脑最近一条
async def undelivered(pool, bot_id: str) -> list[Job]: ...
async def set_notify_state(pool, job_id: str, state: NotifyState) -> None: ...

# link.py
class PcLink:
    async def start(self) -> None: ...
    async def close(self) -> None: ...
    def session(self, device_id: int) -> SessionView | None: ...       # None = 离线
    async def run(self, device_id: int, message: Run) -> RunResult: ... # 抛 DeviceOffline / DeviceTimeout
    async def stop(self, device_id: int, job_id: str) -> None: ...
    async def drop(self, device_id: int, *, unbound: bool) -> None: ...

# actions.py
ParamValue = bool | int | str
ActionParams = dict[str, ParamValue]
@dataclass(frozen=True)
class ResolvedAction: program: ProgramInfo; action: ActionInfo; params: ActionParams
@dataclass(frozen=True)
class ActionError: message: str                                       # 直接给用户看的说明
def resolve(programs: tuple[ProgramInfo, ...], words: list[str]) -> ResolvedAction | ActionError: ...

# service.py
async def handle_pc(request: PcRequest) -> str: ...
@dataclass(frozen=True)
class PcRequest: owner: Owner; is_group: bool; message_id: str; args: str

# notify.py
class Notifier:
    async def deliver(self, job: Job) -> NotifyState: ...
    async def flush(self, bot_id: str) -> None: ...                    # 启动或 bot 重连后补投
```

`SessionView` 含设备上报的 `programs: tuple[ProgramInfo, ...]` 和连接时间。

### 3.4 表结构：`qq_bot/memory/schema/v015_pc_devices.sql`

两张表的每个表和列都要写 `COMMENT`（`test_migrate.py` 有检查）。

**pc_devices**

| 列 | 类型 | 说明 |
|---|---|---|
| `id` | BIGSERIAL PK | |
| `bot_id` / `user_openid` | TEXT NOT NULL | 主人 |
| `name` | TEXT NOT NULL | 电脑名 |
| `token_hash` | TEXT NOT NULL | 令牌的 sha256，不存明文 |
| `created_at` / `last_seen_at` | TIMESTAMPTZ | |

唯一索引 `(bot_id, user_openid, lower(name))`。解绑即删除行。

**pc_jobs**

| 列 | 类型 | 说明 |
|---|---|---|
| `id` | TEXT PK | `sha256(bot_id + ":" + QQ 消息 id)` 前 16 位，用来挡住同一条消息重复到达 |
| `device_id` | BIGINT，引用 pc_devices，级联删除 | |
| `program` / `title` | TEXT | 程序名和当时的显示名。存显示名是为了离线时也能展示 |
| `action` | TEXT | 动作名 |
| `params` | JSONB 默认 `{}` | 校验后的参数 |
| `state` | TEXT | 见第 6 节 |
| `detail` / `summary` | TEXT 默认空 | 当前进度 / 结束说明 |
| `seq` | INT 默认 0 | 客户端上报序号，只接受更大的 |
| `origin_msg_id` | TEXT | 被动回复用 |
| `created_at` / `updated_at` / `finished_at` | TIMESTAMPTZ | |
| `notify_state` | TEXT 默认 `none` | `none` / `pending` / `sent` / `failed` |

索引 `(device_id, created_at DESC)`。绑定码不建表：10 分钟有效，机器人重启后重新获取即可。

合并提示：`main` 当前迁移只到 v012，v015 不冲突；合并前再核对一次编号。

---

## 4. 绑定与鉴权

### 4.1 绑定流程

1. 用户私聊 `/pc bind`，机器人回一段绑定串，10 分钟内有效、只能用一次。再次获取会让旧的失效。
2. 用户在电脑上打开客户端设置窗口，粘贴绑定串，填电脑名（默认取主机名）。
3. 客户端解出地址、指纹、绑定码；连接后**先比对证书指纹，再发送绑定码**。
4. 服务端核对绑定码，生成 32 字节随机令牌，只存哈希，回 `bound`。
5. 客户端保存 `device_id` 和令牌，窗口显示主人标识（openid 后 6 位）；机器人私聊“台式机 绑定好了”，也带这个标识，供用户核对。

绑定串格式：`QQPC1-` + base64url(JSON `{"a": 地址, "f": 指纹, "c": 绑定码}`)。整体编码是为了不出现明文 IP 和端口，减少被平台当成网址拦截的可能（待实测）。

规则：

- 同一用户用相同名字再次绑定，视为重装：换新令牌，旧连接断开。
- 每个用户最多 5 台。
- 电脑名 1–16 个字符，不含空白和控制字符。

### 4.2 日常连接

1. TLS 1.3 握手；客户端用 `CERT_NONE` 连接，随后取对端 DER 证书算 sha256 比对。握手本身仍会验证对方持有该证书的私钥，所以指纹比对足以确认服务器身份。
2. 比对通过后，首条消息发 `auth`。**凭证不放 URL 或请求头**，因为 HTTP 升级发生在比对之前。
3. 服务端回 `ready`，客户端发 `sync`。**服务端收到 `sync` 后才把设备标为在线**，避免下发与补报交叉。

指纹不符时客户端停止连接，状态显示“服务器身份变了 需要重新绑定”，不提供忽略选项。

---

## 5. 协议（版本 1）

地址 `wss://<ip>:8765/pc/link`，JSON 文本帧，`type` 区分类型，单帧上限 64 KiB，关闭压缩。

### 5.1 客户端 → 服务端

| type | 字段 |
|---|---|
| `bind` | `protocol: int`，`code: str`，`name: str`，`client_version: str` |
| `auth` | `protocol: int`，`device_id: int`，`token: str`，`client_version: str` |
| `sync` | `programs: list[ProgramInfo]`，`jobs: list[JobReport]`（运行中和未被确认的全部任务） |
| `programs` | `programs: list[ProgramInfo]`，内容变化时重发 |
| `run_result` | `job_id: str`，`accepted: bool`，`code: str \| null`，`message: str` |
| `job_update` | `job: JobReport` |
| `event` | `event_id: str`，`program: str`，`title: str`，`text: str`，`at: float`。**第一版只留定义**，见 5.4 |

### 5.2 服务端 → 客户端

| type | 字段 |
|---|---|
| `bound` | `device_id: int`，`token: str`，`name: str`，`owner_hint: str` |
| `ready` | `server_time: float`（Unix 秒），`name: str` |
| `run` | `job_id: str`，`program: str`，`action: str`，`params: dict[str, bool \| int \| str]`，`expires_at: float` |
| `stop` | `job_id: str` |
| `job_ack` | `job_id: str`，`seq: int`，只对终态发送，表示已落库 |
| `unbound` | 无。客户端删除凭证并停止重连 |
| `error` | `code: str`，`message: str`，随后关闭连接 |

### 5.3 公共结构

| 结构 | 字段 |
|---|---|
| `ProgramInfo` | `name: str`，`title: str`，`ready: bool`，`note: str`（空闲、未找到程序、已手动运行等），`actions: list[ActionInfo]`（只含用户开启的） |
| `ActionInfo` | `name: str`，`title: str`，`description: str`，`default: bool`，`params: list[ParamSpec]` |
| `ParamSpec` | `name: str`，`title: str`，`type: str`（`int` / `bool` / `choice`），`required: bool`，`default: bool \| int \| str \| null`，`min: int \| null`，`max: int \| null`，`choices: list[Choice]` |
| `Choice` | `value: str`，`title: str` |
| `JobReport` | `job_id: str`，`program: str`，`action: str`，`state: JobState`，`detail: str`，`summary: str`，`seq: int`，`started_at: float`，`finished_at: float \| null`，`attachments: list[Attachment]`（第一版恒为空） |
| `Attachment` | `id: str`，`name: str`，`mime: str`，`size: int`，`sha256: str` |

- `JobState` 是字符串枚举，取值见第 6 节。`detail` 上限 200 字，`summary` 上限 600 字，服务端再截断一次。
- 程序名 1–16 个字符，可用中文，不含空白、`@`、`=`，同一台电脑内不区分大小写唯一。动作名和参数名为 `[a-z0-9_]{1,32}`。
- 每台电脑最多 50 个程序，每个程序最多 20 个动作，每个动作最多 10 个参数。
- 配置项的内容（路径等）不上报，服务端只看得到名字、标题、说明和动作声明。
- 参数类型写成 `str` 而不是枚举：遇到不认识的类型，服务端只把该动作标为“需要更新机器人”，不影响其他程序。

### 5.4 三项扩展：第一版做到哪里

| 项 | 第一版实现 | 只留定义 / 以后再做 |
|---|---|---|
| 动作参数 | **完整实现** `int`（带上下限）、`bool`、`choice`：插件声明 → 上报 → 服务端解析并校验 → 客户端再校验。两个内置插件暂无带参动作，由测试里的示例插件验证 | 不支持自由文本。文本可能被插件拼进命令，等有具体插件需要时再定长度和字符限制 |
| 结果附件 | 只有 `attachments` 字段。客户端恒发空列表；服务端收到非空时记日志并忽略 | 上传通道、大小限制、存储与清理、经 QQ 发送。单帧上限 64 KiB，以后需要分块消息。截图类插件依赖它 |
| 主动上报事件 | 只有 `event` 消息定义。服务端收到后记类型并丢弃；客户端框架不提供发送接口 | 去重、按程序开关、频率上限、投递。下载完成、直播开播提醒一类插件依赖它 |

后两项不建表、不加列，也不写半成品代码。参数的两次校验各有用途：服务端校验是为了给用户即时、清楚的提示；**客户端校验才是安全边界**，不信任服务端传来的值。

### 5.5 关闭码

| 码 | 含义 | 客户端行为 |
|---|---|---|
| 4400 | 消息不合法 | 退避重连 |
| 4401 | 绑定码或令牌无效 | 停止重连，提示重新绑定 |
| 4406 | 协议版本不支持 | 停止重连，提示升级客户端 |
| 4409 | 同一设备有新连接 | 5 分钟后再连 |
| 4429 | 连接或消息过多 | 退避重连 |
| 1013 | 服务端暂不可用（如数据库故障） | 退避重连。**不能误报成 4401**，否则客户端会放弃 |

### 5.6 版本兼容

- 双方忽略不认识的字段和 `type`，只记日志。加可选字段不升版本。
- 改含义或删字段才升 `protocol`。服务端维护支持的版本集合。
- `run_result.code` 只用于统计；给用户看的是 `message`。拒绝原因和接受时的提醒都由插件写在里面，服务端原样显示。

---

## 6. 任务状态机与异常处理

```
pending ──接受──> running ──┬─> succeeded    正常完成
   │                        ├─> failed       程序报错或没跑起来
   ├──拒绝──> rejected      ├─> timed_out    超过时限
   └──对账时无记录──> lost   ├─> stopped      /pc stop 或在电脑上手动停止
                            └─> interrupted  电脑或程序中途退出
```

`pending`、`rejected`、`lost` 由服务端写，其余由客户端上报。终态不再变化。每台电脑同时只跑一个任务。

| 情况 | 处理 |
|---|---|
| 电脑离线时下指令 | 直接回复离线，不写任务、不排队 |
| 发了 `run`，10 秒没有回应 | 回复“电脑没有回应 稍后发 /pc 看结果”，任务留在 `pending` |
| 电脑从睡眠恢复，读到旧的 `run` | `expires_at` 为下发后 30 秒。客户端用 `ready.server_time` 校正时钟，过期就拒绝 |
| 同一条 QQ 消息重复到达 | 任务号相同，插入不成功，不再下发，也不再回复 |
| 同一个 `run` 重复到达客户端 | 本地已有该任务号，返回现有结果，不再启动 |
| 执行中断线 | 任务继续。重连间隔 1 秒起翻倍，最长 60 秒，带随机抖动；连上后由 `sync` 补报 |
| 连接假死 | 双方每 20 秒 ping，20 秒无响应断开 |
| 机器人重启 | 任务在电脑上继续；重连后 `sync` 对账；启动时补投 `pending` 的通知 |
| 对账 | 该设备在库里未结束、`sync` 里没有、且创建超过 30 秒的任务，标为 `lost` |
| 客户端重启 | 框架把保存的句柄交回插件继续查询，由插件判断是仍在运行、已完成还是中途退出（AALC 的规则见第 8 节） |
| 任务进行中改配置 | 窗口先提示。保存后按新配置继续；程序被删除或换了插件时，任务记为 `interrupted`，程序本身不停 |
| 插件抛异常或 10 秒没有返回 | 连续 5 次后停止任务，记为 `failed`；其他程序和连接不受影响 |
| 电脑重启 | 同上，**绝不自动重跑** |
| 终态上报丢失 | 未收到 `job_ack` 前每次重连都补报；服务端按 `seq` 去重 |
| 解绑时有任务 | 发 `unbound` 并断开；程序继续跑，之后不再回报。指令回复里说明 |

客户端先写 `jobs.json`（写临时文件再替换）再启动程序。这样崩溃时最坏结果是“记了没启动”，不会变成“启动两次”。

---

## 7. 客户端 `pc_agent`

### 7.1 结构

```
pc_agent/
  pyproject.toml            # Python 3.12；websockets、pydantic、psutil；开发依赖 pytest、ruff、pyinstaller
  README.md                 # 含“怎么写一个插件”
  pc_agent/
    protocol.py             # 从服务端原样复制
    client.py               # 连接、指纹比对、绑定、鉴权、重连、收发
    config.py               # config.json：电脑名、程序列表
    state.py                # credentials.json、jobs.json、status.json
    jobs.py                 # 任务调度：单任务、去重、超时、停止、恢复
    redact.py               # 上报文字统一脱敏
    plugin/
      base.py               # Plugin、PluginSettings、@action、结果类型
      registry.py           # 发现插件、检查声明
      describe.py           # 声明 → 表单字段；声明 → ProgramInfo
    toolkit/                # 给插件用的公共工具，不含任何具体程序的规则
      process.py            # 启动、查找、结束进程
      session.py            # 锁屏检测、运行期间防睡眠
      logtail.py            # 跟读日志，处理轮转和半行
    plugins/
      process.py            # 通用程序
      aalc/                 # AALC：__init__.py（声明与动作）、log.py（日志规则）
    ui/
      window.py             # 主窗口：绑定、程序列表、自启、状态
      form.py               # 按声明生成表单
    autostart.py            # 任务计划程序
    __main__.py             # 无参数 = 设置窗口；run = 后台运行；selfcheck = 打包自检
  scripts/build.ps1
  tests/
```

`plugins/` 之外的代码不出现任何具体程序的名字。

### 7.2 插件声明

```python
class Plugin(ABC, Generic[S, H]):
    kind: ClassVar[str]                          # 类型标识，写进配置，发布后不改
    title: ClassVar[str]
    description: ClassVar[str]
    Settings: ClassVar[type[PluginSettings]]     # 配置项声明（Pydantic 模型）
    Handle: ClassVar[type[BaseModel]]            # 运行句柄，框架存进 jobs.json，重启后交回

    def __init__(self, settings: S) -> None: ...
    def status(self) -> PluginStatus: ...        # ready、note
    def poll(self, handle: H) -> Progress[H]: ... # state、detail、summary、更新后的句柄
    async def stop(self, handle: H) -> None: ...

# 动作 = 带 @action 的方法。参数模型的字段就是参数声明
@action(title="开始", description="…", default=True, enabled_by_default=True)
async def start(self, params: NoParams) -> Started[H] | Refused: ...

# Started：handle、timeout: timedelta | None、notice: str（随开始回复显示的提醒）
# Refused：message: str
```

**配置项**由 `Settings` 的字段推导，不另写一份表单描述：

| 字段类型 | 表单控件 |
|---|---|
| `str` | 单行输入 |
| `int`（可带上下限） | 数字输入 |
| `bool` | 勾选框 |
| `Literal[...]` | 下拉框 |
| `ExePath` | 路径输入 + 浏览按钮，校验为现存的 `.exe` |
| `list[str]` | 多行输入，每行一个 |

字段的标题、说明、默认值、必填都写在字段声明上。字段间的关系用 Pydantic 校验器表达，错误显示在对应字段旁边。动作参数用同样的写法，但只允许 `int`、`bool`、`Literal`。用了不支持的类型，插件加载时就报错，不等到用户打开窗口。

**框架与插件的分工**

| 框架负责 | 插件负责 |
|---|---|
| 发现、配置读写、表单、启用与动作开关 | 声明配置项和动作 |
| 参数校验、单任务、去重、过期、总时限 | 启动前检查、启动 |
| 定时查询、上报、恢复、异常隔离 | 判断进度和结局 |
| 防睡眠、脱敏、截断 | 停止自己启动的程序 |

所有动作都按任务执行。立即完成的动作，第一次 `poll` 就返回终态，不需要另一套“快捷动作”机制。`poll` 是同步方法，框架放到线程里执行，插件卡住不会影响心跳。

### 7.3 配置与设置窗口

位置：客户端程序目录下的 `data\`（WebView2 的用户数据在同级 `webview\`，因为它的浏览器进程以普通权限运行，进不了受保护目录）。`data\` 首次创建时收紧权限，只有管理员和 SYSTEM 可以读写。**不放用户目录**：通用程序插件会按配置以管理员权限启动 exe，配置若能被普通权限的程序改写，就成了提权入口。

```json
{
  "device_name": "台式机",
  "programs": [
    {"name": "aalc", "title": "AALC 日常", "plugin": "aalc", "enabled": true,
     "actions": ["start"],
     "settings": {"path": "D:\\AALC\\AALC.exe", "close_game": false,
                  "start_timeout_minutes": 5, "timeout_minutes": 240}},
    {"name": "steam", "title": "Steam", "plugin": "process", "enabled": true,
     "actions": ["start"],
     "settings": {"path": "C:\\Program Files (x86)\\Steam\\steam.exe",
                  "args": [], "wait": false, "timeout_minutes": 60}}
  ]
}
```

用 JSON 而不是 TOML：配置都由窗口读写，标准库就够，不需要保留注释。

窗口功能：

- **连接**：粘贴绑定串、电脑名、连接状态、启动/停止后台、开机自启。
- **程序列表**：名字、标题、插件、是否启用、当前状态。
- **添加**：从已加载的插件里选一种 → 按声明生成表单 → 填名字和标题 → 勾选要开启的动作 → 保存。
- **编辑、删除、启用/停用**：任务进行中会提示影响。保存后后台重启并重新上报。

规则：

- 停用的程序不上报；没勾选的动作不上报，即使服务端发来也拒绝。
- 某一项配置有误，只影响这一项，原因显示在列表里；填错的内容保留，方便修改。
- 配置里的插件类型不存在（例如换回旧版本）时，该项保留并显示“缺少插件”，不删除。
- 插件升级后新增的配置项取默认值；多余的忽略。

### 7.4 内置插件

| | 通用程序 `process` | AALC `aalc` |
|---|---|---|
| 配置项 | `path` 程序位置（必填）；`args` 启动参数，默认空；`wait` 是否等它结束，默认否；`timeout_minutes` 默认 60，仅等待时有效 | `path` AALC 位置（必填）；`close_game` 跑完关游戏，默认否；`start_timeout_minutes` 默认 5；`timeout_minutes` 默认 240 |
| 动作 | `start` 启动 | `start` 开始 |
| 完成条件 | 不等待：启动成功即完成；等待：退出码 0 为成功 | 见第 8 节 |
| 停止 | 结束它启动的那个进程 | 见 8.4 |

通用程序用参数数组启动，不经过 shell，工作目录为程序所在目录。它启动的程序**同样有管理员权限**，窗口里会写明。参数只能在电脑上填，不能从 QQ 传入。

### 7.5 插件发现与外挂目录

**发现**：`plugins/` 下每个模块或子包是一个插件，用模块级 `PLUGIN` 指向插件类；下划线开头的跳过。框架用 `pkgutil.iter_modules` 遍历并导入，不维护名单。单个插件加载失败只影响它自己。类型标识重复视为加载错误。

**打包后**：动态导入的模块不会被 PyInstaller 的静态分析发现，直接打包会漏掉插件。做法是打包参数固定带 `--collect-submodules pc_agent.plugins`，收集整个子包，新增插件时不用改打包脚本。为防止目录遍历在打包环境里失效而无人察觉，`build.ps1` 打包后运行 `pc_agent.exe selfcheck <输出文件>`，把 exe 里加载到的插件列表与源码环境的列表比对，不一致或有加载错误就判定打包失败。

**不支持用户外挂插件目录。** 理由：

- 插件是任意 Python 代码，客户端又以管理员权限运行，没有沙箱可以限制它。
- 只要目录能被普通权限的程序写入，任何恶意程序放一个文件进去就能提权。
- 打包后的 exe 里没有包管理，外挂插件的第三方依赖无法安装。

替代办法：多数“启动某个程序”的需求用通用程序插件就够；需要新能力时，在仓库里加插件文件并重新打包。以后确有需要再做，前提是目录只有管理员能写、逐个手动启用、记录文件哈希并在变化后重新确认。

### 7.6 运行方式与打包

- **后台进程**：`pc_agent.exe run`，无窗口，用命名互斥量保证只有一个；把连接状态写入 `status.json` 供窗口读取；日志 5 MB × 3。绑定在窗口进程里完成，保存后重启后台。
- **自启**：任务计划程序，“用户登录时”触发、最高权限、交互式登录、不限运行时长、使用电池也运行、优先级 5（默认 7 会让被启动的程序也以低优先级运行）。不能装成 Windows 服务，服务看不到桌面。
- **管理员权限**：要启动的程序可能自己要求管理员（AALC 就是，见其 `main.spec:62`），非管理员启动会弹 UAC，远程无人点击。
- **打包**：`scripts/build.ps1` 在 Windows 上执行：建虚拟环境、跑测试、PyInstaller 目录模式（`--uac-admin --windowed`）、自检、输出 zip。PyInstaller 不能在 Linux 上生成 Windows exe。单文件模式每次要解压到临时目录，启动慢，也更容易被误报，所以用目录模式。exe 未签名，首次运行可能出现 SmartScreen 提示。
- **安装位置**：解压到 `C:\Program Files\pc_agent`，该目录默认只有管理员能改。放在别处时，窗口开启自启前会警告。

## 8. AALC 插件的判定规则

本节内容全部在 `plugins/aalc/` 内，框架和服务端都不知道这些规则。

### 8.1 源码核实结果

| 事实 | 位置 | 影响 |
|---|---|---|
| `start` 后 3 秒开始；`--exit 5` = 完成后退出 AALC，`6` = 同时退出游戏 | `app/my_app.py:379-440`；`module/after_completion_types.py:63-73` | 启动参数固定为 `start --exit 5` 或 `6` |
| `--exit` 是一次性设置，不覆盖用户保存的偏好 | `app/farming_interface.py:325-330` | 不影响用户平时使用 |
| 已有实例时，新进程把参数转给它，自己以 0 退出 | `main.py:88-98, 107-112` | **启动的那个进程退出码为 0，不代表任务完成** |
| 已有任务在跑时，新的 `start` 会排队，并抑制收尾动作 | `app/my_app.py:352-360`；`module/system_actions.py:180-184` | 忙时不能再发 `start` |
| 正常完成写“脚本任务已经完成”，随后写“即将关闭AALC”并退出 | `tasks/base/script_task_scheme.py:402`；`app/farming_interface.py:561-567` | 完成的唯一依据是第一条日志 |
| 已知异常（找不到队伍、无法进入镜牢等）只保存在 `self.exception`，**不写失败日志** | `app/workers/script_task.py:79-92` | 不能靠“失败”字样判断 |
| 未知异常写“脚本线程执行失败”和堆栈 | `app/workers/script_task.py:93-95` | 可识别 |
| 脚本线程结束后写“脚本自然结束…” | `app/farming_interface.py:705-707` | 有它而没有完成标记，就是失败 |
| **失败后 AALC 不退出** | `app/workers/script_task.py:111-113`：只有正常返回 0 才发退出信号 | 只等进程退出会一直等下去 |
| 启动前检查不通过只弹窗，不写日志、不退出 | `app/farming_interface.py:569-640, 652-653` | 靠“迟迟没有开始”判断 |
| **有新版本时的更新弹窗会挡住自动启动** | `app/workers/update.py:153-163`：弹窗关闭后才继续；`check_update` 默认 `True` | 必须让用户关掉“检查更新” |
| HDR 警告弹窗同样会让任务等待确认 | `tasks/base/script_task_scheme.py:186-198`；`experimental_hdr_warning` 默认 `True` | 同上，仅在开了 HDR 时出现 |
| 游戏窗口一直不出现时会无限重试 | `tasks/base/script_task_scheme.py:161-163` | 需要总时限 |
| “无限刷牢”会设成 9999 次 | `tasks/base/script_task_scheme.py:283-284` | 远程使用时要关闭，否则必然超时 |
| 运行中关闭窗口会弹确认框 | `app/my_app.py:511-534` | 不能靠关窗口停止 |
| 停止热键忽略程序注入的按键 | `module/hotkey_listener.py:56-58` | **不能模拟 Ctrl+Q 停止** |
| 日志格式 `[级别] 2026-12-24 08:00:01,123 [AALC] 文件:行: 内容`，本地时间，DEBUG 也写文件 | `module/logger/my_log.py:90-122` | 毫秒前是逗号 |
| 日志 5 MB 轮转，保留 10 份 | `module/logger/my_log.py:108-113` | 要处理轮转 |
| **每个新日志文件开头写入完整配置** | `module/logger/my_log.py:49-67` | 含加密后的 CDK、本机路径，不能原样上传 |
| 日志文字会经过翻译函数，但英文翻译文件里目前没有日志条目 | `app/common/log_dispatcher.py:11-12`；`i18n/myapp_en.ts` | 目前英文界面也是中文日志；以后可能变 |
| `memory_protection` 只在内存占用高时清图片缓存 | `module/automation/automation.py:842-848` | 不影响 `--exit` |

### 8.2 启动前检查（按顺序）

1. `path` 存在，否则拒绝：“没找到 AALC 先在电脑上设置位置”。
2. 桌面未锁定（`OpenInputDesktop` 能打开且名为 `Default`，待实测），否则拒绝：“电脑锁屏了 AALC 没法操作”。
3. AALC `config.yaml` 里 `check_update` 不为 `false` 时**仍然启动**，用 `Started.notice` 在开始回复里附提醒。
4. 按完整路径查找正在运行的 AALC：
   - 没有：正常启动。
   - 有且空闲：同样执行启动命令，由 AALC 转交给已有实例，改为监控那个实例。
   - 有且在跑：拒绝：“AALC 已经在跑 不是我启动的”。判断不出：拒绝：“AALC 开着但看不出是否在跑 先关掉它再发一次”。

空闲判断：在该实例启动之后的日志里，最后出现的标记是结束类（完成、自然结束、终止）即空闲；是“开始进行所有任务”即忙；没有任何标记视为判断不出。

### 8.3 运行中判定

启动前记下日志位置（存在句柄里），只看之后的新内容。客户端重启后用句柄里的 `pid + 进程创建时间` 找回进程，从原位置继续读。每 2 秒检查一次，**先读日志、再看进程**；按顺序匹配：

| # | 条件 | 状态 | 说明文字 |
|---|---|---|---|
| 1 | 出现“脚本任务已经完成” | `succeeded` | 用时、镜牢次数、任务错误条数 |
| 2 | 出现“正在终止脚本线程” | `stopped` | 在电脑上手动停止 |
| 3 | 出现“脚本线程执行失败” | `failed` | 最近一条任务错误 |
| 4 | 出现“脚本自然结束”，之前没有 #1 | `failed` | 同上；没有错误则写“AALC 提前结束 没有说明原因” |
| 5 | 进程已退出，读完剩余日志仍无 #1 | `interrupted` | AALC 中途退出 |
| 6 | 超过 `start_timeout_minutes` 没有“开始进行所有任务” | `failed` | 可能有弹窗挡住，如更新提示或任务没勾选 |
| 7 | 超过 `timeout_minutes`（交给框架的总时限执行） | `timed_out` | 最后的进度 |

- **进度**：最近一条“开始执行 X”（`module/decorator/decorator.py:12`）和“已完成 N 次镜牢”（`script_task_scheme.py:339`）。
- **可能卡住**：10 分钟没有新日志时进度附“10 分钟没有动静”，不自动停止。暂停和周常维护等待（`tasks/base/back_init_menu.py:46-65`）也会这样。
- **错误条数**：只数来源路径含 `tasks\` 的 ERROR。其他模块的 ERROR 有些是正常过程，例如等待游戏窗口。AALC 会跳过失败的子任务继续跑，所以“完成”也可能带错误，回报要写出来。
- **收尾**：判为失败或超时后，插件结束 AALC 进程，否则下次无法启动。判为完成但 60 秒后仍未退出时不处理，可能还有用户自己的排队任务。
- **标记文字**集中放在 `plugins/aalc/log.py` 的一张表里。AALC 改文案时，结果会落到 #5 或 #6，**不会误报成功**。

### 8.4 停止

唯一可靠做法是结束 AALC 进程。**只结束 AALC 自身，不结束子进程树**，因为游戏可能是它的子进程（`module/game_and_screen/game.py:78`）。副作用：游戏留在当前画面，窗口样式可能没恢复。停止后的结果说明里写“游戏还开着”。

### 8.5 读日志

轮转和半行处理由公共工具 `toolkit/logtail.py` 提供，插件只给路径和规则。

- 路径 `<AALC 目录>\logs\debugLog.log`。
- 每次“打开、定位、读取、关闭”，不长期占用文件，否则 Windows 上会妨碍 AALC 轮转。
- 文件变小，或开头 256 字节与记录不同，视为已轮转：先从 `debugLog.log.1` 读完剩余部分，再从新文件开头读。
- 只处理以换行结尾的完整行；不符合格式的行（堆栈、配置转储）直接丢弃。

---

## 9. `/pc` 指令与回复

只在私聊响应。现有发送函数会把中文逗号换成空格、去掉句末句号，文案按此书写。

语法：

```
/pc run <程序> [动作] [参数=值 ...] [@电脑]
/pc stop [@电脑]        /pc unbind <电脑>
/pc    /pc bind    /pc help [程序]
```

- 电脑名用 `@` 标出，避免与动作混淆；`@` 可写在任意位置，全角也认。
- 不写动作时用插件标为默认的动作；默认动作没开启而只开启了一个时，用那一个；否则列出可选动作。
- 程序、动作、参数、选项既能写名字也能写标题（不含空格的）。重名时先匹配名字。
- `bool` 接受 `是/否`、`开/关`、`true/false`。
- 可用的程序、动作、参数全部来自电脑上报，服务端没有名单。

| 指令 | 回复样例 |
|---|---|
| 群里发任意 `/pc` | `电脑操作只能私聊我用` |
| `/pc`，未绑定 | `你还没绑定电脑 发 /pc bind 开始` |
| `/pc` | 见下 |
| `/pc bind` | `在电脑客户端里粘贴下面这串 10 分钟内有效 只能用一次`<br>`别人发给你的绑定串不要用 用了对方就能操作你的电脑`<br>`QQPC1-eyJh…` |
| 绑定成功（主动告知） | `台式机 绑定好了 标识 a1b2c3 发 /pc 看看能用什么` |
| 已满 5 台时 `/pc bind` | 照常给绑定串，串前加 `已绑满 5 台 只能填已有的电脑名重装 新电脑先解绑一台` |
| `/pc run aalc` | `台式机 开始 AALC 日常 完事叫你`，插件有提醒时另起一行显示 |
| `/pc run aalc @笔记本` | 指定电脑 |
| `/pc run 备份 模式=完整 保留=3` | 带参数（假设有这样的插件） |
| 参数不对 | `保留 要填 1 到 10 的整数`，或 `模式 只能选 完整 增量` |
| 参数或动作不存在 | `备份 没有 xx 这个参数 发 /pc help 备份 看用法` |
| `/pc help aalc` | `AALC 日常（台式机）`<br>`开始 按 AALC 里勾选的任务跑一遍`<br>`用法 /pc run aalc` |
| 多台在线没指定 | `你有 2 台电脑在线 台式机 笔记本 在指令后面加 @电脑名` |
| 离线 | `台式机 不在线 最后在线 今天 08:12 开机联网后再发一次` |
| 程序不存在 | `台式机 上没有 xx 可用的有 aalc steam` |
| 正忙 | `台式机 正在跑 AALC 日常 已经 32 分钟 要停就发 /pc stop` |
| 无回应 | `台式机 没有回应 稍后发 /pc 看结果` |
| `/pc stop` | `已让 台式机 停止 AALC 日常`；停止后的说明（如“游戏还开着”）由插件写在结果里 |
| 没有任务 | `现在没有在跑的任务` |
| `/pc unbind <电脑>` | `台式机 已解绑`，有任务时追加 `正在跑的程序不会停 但不会再回报` |
| `/pc help` 或不认识的子指令 | 指令列表 |

`/pc` 状态样例：

```
台式机 在线
  AALC 日常 跑了 1 小时 12 分
  进度 一次战斗 已完成 2 次镜牢
  可用程序 aalc steam
笔记本 离线 最后在线 昨天 23:40
  上次 AALC 日常 完成 用时 48 分
```

结果回报样例：

```
台式机 AALC 日常 跑完了 用时 1 小时 48 分
完成 3 次镜牢 有 1 条错误 无法收取邮件奖励：领取超时
```

```
台式机 AALC 日常 没跑完
5 分钟还没开始 可能有弹窗挡住了 看看是不是更新提示或任务没勾选
```

选择电脑：只绑了一台就用它；多台时只有一台在线就用它；否则要求写名字。`/pc stop` 则默认选有任务的那台。

**已知限制**：项目加载了 `single_session`，机器人正在回答用户上一条消息时，新消息会被丢弃，`/pc stop` 也不例外，没有回复就重发。`/pc` 自身最多占用约 10 秒。

---

## 10. 结果投递

| 顺序 | 条件 | 做法 |
|---|---|---|
| 1 | 距原消息不到 55 分钟 | 被动回复：`send_to_c2c(openid, text, msg_id=origin_msg_id, msg_seq=100)`。固定序号使重试不会重复送达 |
| 2 | 超过 55 分钟，或第 1 步返回 40034128（超时或超次数）、40034005 / 304103（消息过期）、40034024（msg_id 无效） | 主动消息：不带 `msg_id` |
| 3 | 主动消息失败 | `notify_state=failed`。用户下次发任何 `/pc` 指令时，在回复开头补上结果，再改为 `sent` |

- 40054005（被去重）视为已送达。40054013（用户拒收）和 40034105（无权限）直接进入第 3 步。
- 网络错误、40034100（频控）、50055002：间隔 5、30、120 秒重试。被动回复可以重试；**主动消息超时不重试**，因为没有去重依据，直接进入第 3 步。
- 平台返回“审核中”视为已发送。
- 主动投递的结果优先发 Markdown（加粗标题行，摘要每行一个列表项，外来文字里的语法字符换成全角）。接口以 4xx 明确拒绝且不属于上述去重、审核、换主动、重试情形时，同一方式改发纯文本；网络错误、超时、5xx 不改发。`/pc` 指令回复带出的旧结果仍是纯文本。
- 发送用任务里的 `bot_id` 取对应机器人；它未连接时保持 `pending`，等 `on_bot_connect` 时补投。
- 结束超过 24 小时仍未投递的，不再主动发，改为 `failed`，等用户下次查询时带出。
- 只有终态会回报，进度靠 `/pc` 查。用户自己 `/pc stop` 的任务也回报一次，确认真的停了。

日常清理经常超过 1 小时，因此主动消息是主要路径，不只是备用，必须先在真实账号上测（第 14 节第 1 项）。

---

## 11. 安全

### 11.1 第一版必须有

| 项 | 做法 |
|---|---|
| 归属 | 所有查询和下发都带 `(bot_id, user_openid)`；设备归属由令牌查出，不信客户端自报 |
| 不经过模型 | 不向 `TOOLS` 登记任何电脑工具；`/` 开头的消息由指令匹配器截住，不进对话，也不落消息表 |
| 只能调用已开启的动作 | 协议没有命令和路径字段。`run` 只带程序名、动作名和受约束的参数值；客户端按本地配置核对“程序已启用、动作已开启、参数在声明范围内”，任何一项不符就拒绝。没有自由文本参数 |
| 配置只能在本机改 | 协议没有新增程序、修改配置、开启动作的消息；配置目录只有管理员可写 |
| 插件来源 | 只加载随 exe 打包的插件，不加载外部代码 |
| 防爆破 | 绑定码 128 位随机、一次性、10 分钟；令牌 256 位；都按哈希比较。随机空间足够大，所以**不做按 IP 封禁**：Docker 可能把来源都显示成网关地址，封禁会误伤所有人 |
| 连接限制 | 未鉴权连接共 20 个、每来源 IP 5 个，10 秒内必须完成鉴权；已鉴权共 200 个；每连接每分钟最多 120 条消息 |
| 入口收窄 | 只接受路径 `/pc/link`；带 `Origin` 头（浏览器）的一律拒绝；端口与 NoneBot 分开，不暴露 `/qq/*` |
| 私钥 | `data/pc/key.pem` 权限 600，不入库、不写日志 |
| 日志 | 两端都不记录绑定码、令牌、绑定串；openid 只记尾号 |
| 回传脱敏 | 插件只返回提取出的进度和说明，不上传原始日志。框架在发送前对**所有插件**的文字统一去掉盘符路径、`\\` 网络路径、用户名、网址，并截断 |
| 异常隔离 | 单个连接的异常不影响机器人；消息处理有超时 |

### 11.2 服务器被攻破时

攻击者**能**：在线电脑上已开启的动作，用允许范围内的参数随意调用，或停止任务；向机器人用户发消息；看到任务记录；伪造绑定成功的提示。

攻击者**不能**通过这套协议：执行任意命令、读写电脑文件、修改客户端配置。电脑上开启了截屏的，攻击者能随时截屏（见第 17 节），关闭时不能。

因此开启一个动作前，要按“服务器被攻破时别人也能触发它”来考虑。会造成破坏的动作，插件应声明为默认不开启。通用程序不要填有破坏性的脚本或参数。客户端代码自身若有漏洞，会以管理员权限被利用，所以消息解析只用固定结构，不做动态分发。

其他边界：

- QQ 账号被盗，等于对方能启动和停止已登记的程序。
- 令牌以明文存在受限的配置目录。它只能用来冒充这台电脑，不能控制电脑，第一版不加密。
- 被启动的程序若放在普通权限可写的目录（AALC 通常如此），本机恶意程序可以替换它来获得管理员权限。AALC 自带的定时任务同样如此，不在防护范围内。

### 11.3 后做

令牌本地加密（DPAPI）；通用程序以普通权限启动；外挂插件目录（前提见 7.5）；exe 签名；证书轮换（现在更换证书后所有电脑要重新绑定）；管理员查看和踢下线；客户端自动更新；附件与事件（见 5.4）；自然语言触发（须先补上工具执行处的权限检查，并加两步确认）。

---

## 12. 部署改动

仓库内：

- `docker-compose.example.yaml` 增加 `ports: ["8765:8765"]`；证书随现有的 `./data` 挂载保存。
- `.env.example` 增加第 3.2 节的变量。

**用户需要手动做：**

1. 在服务器 `.env` 里设 `PC_ENABLED=true`、`PC_PUBLIC_ADDRESS=<公网 IP>:8765`。
2. 把 `ports` 加进服务器自己的 `docker-compose.yaml`（该文件不入库）。如果线上用 host 网络，则不需要这一步。
3. 云厂商安全组和 1Panel 防火墙放行 TCP 8765。Docker 发布的端口通常会绕过 ufw，以安全组为准。
4. 重建并启动容器，日志出现“电脑连接服务已启动 指纹 …”。
5. 备份 `data/pc/`。丢失后所有电脑都要重新绑定。
6. 在 Windows 上运行 `scripts/build.ps1`，把产物解压到 `C:\Program Files\pc_agent`，打开 exe，粘贴绑定串，添加一个 AALC 程序并选择它的位置。
7. 在 AALC 里勾选要做的任务，**关闭“检查更新”和“无限刷牢”**；开了 HDR 的还要关掉 HDR 检测警告。
8. 电脑设为不自动睡眠、不自动锁屏。客户端只在任务运行期间阻止睡眠，不能唤醒已经睡眠的电脑。

---

## 13. 分阶段实施

客户端先做框架和通用程序插件，跑通后再挂 AALC。

依赖：`S1 → S2 → S3`；`S1 → C1`；`C1 → C2、C3、C4`；`J1` 依赖 S3、C2、C3、C4。
**可并行**：S2/S3 与客户端各阶段（不同仓库）；C2、C3 可并行（文件不重叠）；C4 的表单和窗口可与它们并行，绑定页要等 C2。
S1 之后修改协议，必须同步复制到客户端。

### S1 协议、配置、存储（Sonnet）

- 文件：`qq_bot/pc/{__init__,protocol,config,binding,store}.py`、`schema/v015_pc_devices.sql`、`tests/conftest.py`、`tests/test_migrate.py`、`tests/test_pc_protocol.py`、`tests/test_pc_binding.py`、`tests/test_pc_store.py`。
- 测试：
  1. 每种消息往返一致；多余字段被忽略；未知 `type` 和未知参数类型不抛到上层，也不影响同一消息里的其他程序。
  2. 绑定码只能用一次、过期失效、重新签发使旧码失效；绑定串能还原。
  3. 不同用户、不同 `bot_id` 查不到彼此的设备，也不能解绑。
  4. 同名重绑换令牌，旧令牌失效；第 6 台被拒绝。
  5. 重复的消息 id 第二次 `create_job` 返回 False。
  6. 旧 `seq` 不覆盖新状态；终态不再变化；其他设备不能更新本设备的任务。
  7. 对账只关闭超过 30 秒且未上报的任务。
- 验收：迁移可重复执行，表和列都有注释。

### S2 连接服务（Sonnet；**高风险，Opus 审查**）

- 文件：`qq_bot/pc/{cert,link}.py`、`pyproject.toml`、`uv.lock`、`tests/test_pc_link.py`。
- 测试（本机真实 TLS 连接）：
  1. 证书只生成一次，重启后指纹不变，私钥权限为 600。
  2. 绑定、鉴权、`sync` 后才算在线。
  3. 错误令牌得到 4401；数据库故障得到 1013；版本不符得到 4406。
  4. 其他路径、带 `Origin`、超时不鉴权、超过连接上限的连接都被拒绝。
  5. 两个用户的设备同时在线，下发只到目标设备。
  6. 同设备新连接替换旧连接，旧连接的后续消息和断开事件不影响新连接。
  7. `run` 超时、等待中断线都及时返回，不残留等待者。
  8. 单个连接处理异常后，服务继续可用。
  9. 日志不含令牌和绑定码。
- 验收：50 个客户端并发连接正常；`close()` 后没有残留任务和端口。

### S3 指令与回报（Sonnet；**高风险，Opus 审查权限与投递**）

- 文件：`qq_bot/pc/{actions,service,notify,runtime}.py`、`plugins/qqbot_official/{__init__,commands}.py`、`tests/test_pc_actions.py`、`tests/test_pc_service.py`、`tests/test_pc_notify.py`、`tests/test_pc_runtime.py`。
- 测试：
  1. 群里发 `/pc` 不下发，也不透露绑定情况。
  2. 第 9 节每一行对应一个用例，包括多台选择规则。
  3. 用户 A 写用户 B 的电脑名，结果与电脑不存在相同。
  4. 离线时不写任务，电脑上线后不会补执行。
  5. 55 分钟内走被动；超时或返回 40034128 改走主动；拒收记为 `failed`，下次 `/pc` 带出且只带一次。
  6. 40054005 视为已送达；主动消息超时不重发。
  7. 机器人重启后补投；对应 bot 未连接时等待。
  8. `PC_ENABLED=false` 时不监听端口，原有指令测试全部通过。
  9. 用一份虚构的程序声明驱动：默认动作、按标题匹配、三种参数类型、缺必填、越界、未知参数、`@电脑` 在不同位置。
  10. 未上报的动作不能下发；`event` 和非空附件被忽略，不影响任务状态。
- 验收：`/pc run` 在客户端应答后立即结束处理，不等任务完成；`qq_bot/pc/` 里没有任何具体程序的名字。

### C1 插件框架与通用程序（Sonnet；**高风险，Opus 审查插件接口与恢复逻辑**）

- 文件：`pyproject.toml`、`pc_agent/{protocol,config,state,jobs,redact}.py`、`plugin/*`、`toolkit/*`、`plugins/process.py`、对应测试、测试用示例插件 `tests/sample_plugin.py`。
- 测试（除标明外 Linux 可跑）：
  1. 声明推导：每种字段类型得到正确的表单字段；动作和参数得到正确的 `ProgramInfo`；不支持的类型、重复的类型标识在加载时报错，且不影响其他插件。
  2. 停用的程序、未开启的动作不上报，收到也拒绝；参数越界、多余、缺失都拒绝。
  3. 单项配置错误、缺少插件时，其他程序正常，原内容保留。
  4. 重复 `run` 不再启动；过期 `run` 被拒绝，本机时钟偏差不影响判断；忙时拒绝。
  5. 重启后把句柄交回插件继续；启动前后崩溃都不会重复启动；任务中删除程序记为 `interrupted`。
  6. 总时限到点调用停止；插件持续抛异常或卡住时任务失败，框架继续工作。
  7. 任何插件返回的路径、用户名、网址都被脱敏。
  8. `jobs.json` 损坏时备份并继续运行，不丢凭证。
  9. 日志跟读：轮转时不漏读、不重复，半行留到下次。
  10. 通用程序的两种 `wait` 模式；参数含空格和 `& | %` 时原样传递；停止只结束它启动的进程（Windows）。
- 验收：定时类测试用假时钟，并设循环次数上限。示例插件不改框架即可加载、配置、执行。

### C2 连接（Sonnet；Sonnet 审查，指纹与凭证部分由 Opus 在 J1 全量审查时复核）

- 文件：`pc_agent/client.py`、`tests/test_client.py`。
- 测试（用假服务端）：
  1. 指纹不符时不发送任何凭证。
  2. 4401、4406 停止重连；1013 和断网退避重连，间隔有上限。
  3. 断线期间完成的任务，重连后补报，收到确认后不再报。
  4. 配置变化后重新上报程序列表。

### C3 AALC 插件（Sonnet）

- 文件：**只有** `plugins/aalc/*`、`tests/test_aalc.py`、`tests/fixtures/aalc/*.log`。如果发现必须改框架，先停下来说明缺了什么，再决定。
- 测试：
  1. 第 8.3 节每条规则一份日志样本，包括“完成与退出在同一次检查里出现”。
  2. 转交给已有实例时，启动进程以 0 退出不算完成。
  3. 启动前的旧“完成”标记不算数。
  4. 堆栈、配置转储不影响判断，也不出现在上报里。
  5. 只统计 `tasks\` 来源的错误。
  6. 重启后找回进程继续；进程已不在时按剩余日志给出正确终态。
  7. 停止时只结束 AALC，不结束子进程（Windows）；锁屏时拒绝启动（Windows）。
  8. 开着检查更新时，开始回复带提醒。
- 验收：本阶段的提交没有改动插件目录以外的代码（测试除外）。

### C4 设置窗口、自启、打包（Sonnet）

- 文件：`ui/*`、`__main__.py`、`autostart.py`、`scripts/build.ps1`、`README.md`、`tests/test_form.py`、`tests/test_autostart.py`。
- 测试：
  1. 表单取值与声明往返一致；校验错误落在对应字段上；默认值和必填标记正确。
  2. 用示例插件走一遍添加、编辑、停用、删除，配置文件结果正确。
  3. 任务计划 XML 含最高权限、登录触发、不限时长、电池可运行。
  4. 绑定串格式错误时给出明确提示；窗口不显示令牌。
  5. 自检能发现漏打包和加载失败的插件。
- 验收（Windows 真机）：
  - 绑定、添加 AALC、开自启后重启电脑，不出现 UAC 提示即可在线；重复启动只有一个后台进程。
  - 普通权限的程序不能改写配置目录。
  - **插件扩展验收**：把示例插件（一个必填项、一个下拉项、一个带 `int` 和 `choice` 参数的动作）放进 `plugins/` 后重新打包，不改其他任何文件，设置窗口就能添加它并显示正确的表单。验收后移除示例插件。

### J1 联调与文档（Sonnet；完成后 **Opus 全量审查**）

- 文件：客户端 `tests/test_e2e.py`；服务端 `.env.example`、`docker-compose.example.yaml`、`README.md`、`docs/迭代记录.md`。
- 测试（用环境变量 `QQ_BOT_REPO` 指向服务端仓库，未设置则跳过）：
  1. 两边 `protocol.py` 内容完全一致。
  2. 真实服务端与真实客户端：绑定 → 执行 → 进度 → 完成 → 回报。
  3. 执行中重启服务端、执行中重启客户端，都只执行一次、只回报一次。
  4. 两个用户、三台电脑互不影响。
  5. **新增一个示例插件只加插件文件**：两个仓库的其他代码都不改，表单描述自动生成，`/pc help`、带参数的 `/pc run`、进度和回报都可用。
- 验收：第 14 节清单通过；`git grep -i aalc` 在服务端 `qq_bot/` 和客户端 `plugins/aalc/` 以外的代码里没有结果（测试、文档除外）。

所有测试按全局约定加内存上限和 `timeout 600`。服务端存储测试需要可用的 PostgreSQL；夹具会重建 `qq_bot_test` 库。

---

## 14. 需要在真实环境实测

第 1–3 项影响核心体验，**建议 S1 开始前先做**；其余在 C4 之后做。

| # | 验证什么 | 用户怎么做 | 不通过时 |
|---|---|---|---|
| 1 | 私聊主动消息能否送达 | 用一次性脚本对自己的 openid 调 `send_to_c2c`，不带 `msg_id`；再在 QQ 里关闭“允许主动发送”重试一次 | 超过 55 分钟的结果只能在下次发 `/pc` 时看到 |
| 2 | AALC 命令行启动与日志 | 关掉 AALC 的检查更新，管理员终端运行 `AALC.exe start --exit 5`，跑完后把 `logs\debugLog.log` 里从“开始进行所有任务”到“即将关闭AALC”的部分发来，**不要发文件开头的配置** | 按真实日志修正 8.3 的标记和来源路径 |
| 3 | 失败时的表现 | 不勾选任何任务运行一次；跑到一半用 Ctrl+Q 停一次；各发对应日志 | 同上 |
| 4 | 绑定串能否发出和完整复制 | 收到后从电脑 QQ 复制到客户端 | 改用分段或二维码 |
| 5 | 公网能否连通 | 用手机热点下的电脑绑定一次 | 查安全组和端口 |
| 6 | 被动回复 55 分钟内有效 | 跑一个约 50 分钟的任务 | 缩短 55 分钟这个界限 |
| 7 | 锁屏、息屏、远程桌面断开 | 分别在这三种状态下发 `/pc run aalc` | 调整检测方法和提示 |
| 8 | 睡眠恢复 | 睡眠 10 分钟后唤醒，看多久恢复在线，且旧指令没有执行 | 调整重连 |
| 9 | 杀毒软件 | 正常使用一天，看是否被拦截 | 加排除项或签名 |
| 10 | 完整流程 | 手机发 `/pc run aalc`，中途查状态、断网 1 分钟、重启机器人，等回报 | 按现象排查 |

---

## 15. 已自行决定的细节（可推翻）

- 每台电脑同时一个任务，不区分插件；每人最多 5 台。
- AALC 默认总时限 4 小时；失败或超时后结束 AALC，不结束游戏。
- 配置由插件的 Pydantic 模型推导，不另设一套描述格式；配置文件用 JSON。
- 不支持外挂插件目录；动作参数不支持自由文本；附件和事件只留定义。
- 指定电脑统一写 `@电脑名`。
- 绑定码放内存，机器人重启后需重新获取。
- 设置窗口用 tkinter，不做托盘图标。
- `docs/` 在 `.gitignore` 里，本文档提交时需要 `git add -f`。

## 16. 对原有取舍的补充说明

原有取舍基本保留。“只传程序名”扩展为“只传程序名、动作名和受约束的参数值”，仍然不传命令和路径。另有三处需要说清楚：

1. **归属要带机器人编号**：openid 按 AppID 隔离，`QQ_BOTS` 又允许配置多个机器人，只存 openid 会找不到该用哪个机器人回报。
2. **主动消息是主要回报路径**：日常清理常超过被动回复的 60 分钟，而主动消息尚未在真实账号上实测。
3. **“完成后退出”只在正常完成时成立**：AALC 失败后不会退出，更新弹窗还会让它根本不开始，所以客户端必须读日志并设时限，用户也必须关掉 AALC 的检查更新。

## 17. 手动截图（`/pc shot`）

私聊 `/pc shot [@电脑]`，返回用户自己那台电脑的当前屏幕。选电脑的规则与其他指令一致。

### 17.1 协议（版本号不升）

| 方向 | type | 字段 |
|---|---|---|
| 客户端 → 服务端 | `sync`、`programs` | 各加 `screenshot: bool`，缺省 `false`（旧客户端即不支持）。`programs` 每次都要带上当前值 |
| 服务端 → 客户端 | `shot` | `request_id: str`，`expires_at: float`（与 `run` 同样处理，过期不截） |
| 客户端 → 服务端 | `shot_data` | `request_id`，`index: int`（从 0 起），`total: int`（1–32），`data: str`（base64，单块原始字节 ≤ 32 KiB） |
| 客户端 → 服务端 | `shot_error` | `request_id`，`message: str`（≤200 字，给用户看） |

- 整图为 JPEG，≤ 1 MiB。分块必须按 `index` 从 0 依次发送，`total` 全程一致。
- 序号、总数、单块大小、base64 或 JPEG 文件头不对，本次请求失败（连接不断）。
- 正在等待的请求的合规分块不计入每连接每分钟 120 条的限制；其他分块（过期、别的请求号、违规）照常计数后丢弃。
- 每台设备同时只允许一个截图请求，总时限 20 秒。超时、断线、关闭时释放等待者与缓冲。

### 17.2 安全边界

- 默认关闭，只有客户端本机的开关能打开；协议里没有让服务端打开它的消息。服务端的判断只用于给提示，**客户端的开关才是安全边界**：关闭时收到 `shot` 一律回 `shot_error`。
- 只由私聊指令触发；不向聊天模型登记工具。
- 图片只在服务端内存里，不落盘、不入库、不写日志。发送到 QQ 后由 QQ 平台保存，不受本项目控制。
- 开启后，QQ 账号被盗或服务器被攻破，对方能看到屏幕。

### 17.3 客户端需要做的事

1. 加“允许截屏”开关，默认关；在 `sync`、`programs` 里上报 `screenshot`，开关变化时重发 `programs`。
2. 收到 `shot`：开关关闭、已过期、锁屏或截不到时回 `shot_error`，写明原因（如“电脑锁屏了”）。
3. 只截主屏，编码为 JPEG；超过 1 MiB 时降低质量或缩小尺寸直到不超过。
4. 切成每块原始字节 ≤ 32 KiB（最多 32 块），依次发 `shot_data`。
5. 不把截图写到磁盘或日志。
6. 原样复制更新后的 `protocol.py`。
