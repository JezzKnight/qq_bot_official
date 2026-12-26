# `/pc ai`：用 dsh headless 操作桌面

- 日期：2026-12-26。状态：待确认。先做第 12 节的实测，再实施。
- 基线：服务端 `ac03dcc`（`feat/pc-remote`），客户端 `f5f0de4`。总体设计见 `2026-12-24-pc-remote-design.md`（下称“总设计”），其第 18 节的归属隔离是硬要求，本文不放宽。
- 实测依据：用户在 Windows + dsh 0.3.0-rc.5 上跑通（客户端仓库 `docs/dsh/`）。
- 源码依据：dsh 浅克隆 `e018ed8b`，版本是 **0.4.0-alpha.1，比 rc.5 新**。只读未运行。标 〔源〕 的结论来自这份源码，rc.5 是否一致都要实测。

## 1. 目标与非目标

**目标**

1. `/pc ai <整句话>` 把整句原样交给电脑上的 dsh，由它操作桌面，结束后把结论发回原会话。
2. 能操作哪些应用由用户在客户端预先勾选。清单内自动放行；清单外到 QQ 问一次；终端类和 pc_agent 自身一律拒绝。
3. 默认关闭，只能在电脑上开启。
4. dsh 以普通权限运行。模型不能替用户回答授权。

**非目标**：续接上一次对话；同时跑多个任务；回传截图或过程文字；远程改清单；在客户端或服务器配置模型和密钥；把任务交给机器人自己的聊天模型；兼容旧客户端（总设计 18.1 第 7 条）。

## 2. 架构与权限边界

```
QQ ─/pc ai─> 机器人 ── run(prompt) ──> pc_agent 后台（管理员）
QQ <─询问──  机器人 <─ approval_request ─┤  清单判断、超时、停止
QQ ─/pc allow─> 机器人 ─ approval_result ─>│
                                          │ 降权启动，stdin / stdout 匿名管道，Job
                                          ▼
                         node dsh headless（普通权限，中完整性）
                           ├─ approver.mjs：收授权请求，写 stdout，从 stdin 读回答
                           ├─ 模型的命令和 cua_run_code（沙箱，低完整性）
                           └─ CUA helper（普通权限）→ 桌面应用
```

| 主体 | 权限 | 信任 |
|---|---|---|
| pc_agent | 管理员 | 唯一决定放行与否的一方 |
| dsh 主进程、approver.mjs、helper | 登录用户，中完整性 | 执行者。只转述请求和回答 |
| 模型产生的命令、程序 | dsh 沙箱，低完整性〔源〕 | 不可信 |
| 机器人服务器 | — | 只转发询问；清单、终端黑名单、总开关不受它控制 |

密钥只由 dsh 从自己的凭据存储读取。协议、客户端配置、日志里都没有密钥字段，pc_agent 不打开凭据文件。

## 3. 指令

| 指令 | 作用 |
|---|---|
| `/pc ai <整句话>` | 整句不按空格拆，保留换行、`@`、`=` |
| `/pc ai @电脑 <整句话>` | 仅当 `ai` 后**第一个词**以 `@` 开头时当作电脑名，其余 `@` 都是正文 |
| `/pc allow <码>`、`/pc deny <码>` | 回答询问 |
| `/pc stop`、`/pc` | 沿用。等待回答时，发起人的 `/pc` 会显示待确认的应用和码 |

- `ai` 必须在现有 `_split` 之前分流，否则正文里的 `@` 会被当成电脑。
- 长度 1–2000 字，超出拒绝，不截断。含 NUL、或整句只有 `-`（dsh 会改为等 stdin）时拒绝。
- 正文不写数据库（`params` 存 `{}`）、不写本项目日志。NoneBot 的事件日志本来就有消息原文，不改。
- `/pc run <程序>` 遇到只接受整句话的动作，提示改用 `/pc ai`。

回复样例：

```
台式机 开始 AI 操作 完事叫你

台式机 的 AI 想使用「画图」
允许本次 /pc allow K7M4
拒绝 /pc deny K7M4
3 分钟内有效
```

| 情况 | 回复 |
|---|---|
| 没开启或没配置 | `台式机 没有开启 AI 操作 要在电脑客户端里打开` |
| 回答有效 | `已允许 画图 只限这次任务` / `已拒绝 画图` |
| 码错误、过期、已回答、不是发起人 | `没有等你确认的请求`，四种情况逐字相同 |

## 4. 协议（仍为版本 2，只加可选字段和新消息）

| 位置 | 新增 |
|---|---|
| `ActionInfo` | `prompt: bool = False`：接受整句话 |
| `Run` | `prompt: str \| None = None`（≤2000，不进 repr） |
| `JobReport` | `result: str = ""`（≤3000，不进 repr）：完整结论。`summary` 仍是 600 字以内的开头 |

| 方向 | type | 字段 |
|---|---|---|
| 客户端 → 服务端 | `approval_request` | `request_id`（128 位随机），`job_id`，`subject`（≤64 字），`expires_at`（服务端时间） |
| 客户端 → 服务端 | `approval_cancel` | `request_id`。任务结束或超时，询问作废 |
| 服务端 → 客户端 | `approval_result` | `request_id`，`job_id`，`decision`：`allow` / `deny` / `undeliverable`，`source` |

- 服务端通过 `prompt` 标志找动作，代码里不出现 dsh。每台电脑最多一个带 `prompt` 动作的程序，客户端保存时检查。
- 客户端 `build_sync` 放不下一帧时，先去掉 `result`，再按原规则缩短 `summary`。
- 协议里没有“加入清单”“始终允许”“打开开关”的消息。
- `protocol.py` 改完后原样复制到客户端。

## 5. 数据结构

**服务端 `v017`**（合并前核对编号），`pc_jobs` 加三列，均写注释：

| 列 | 类型 | 说明 |
|---|---|---|
| `result` | TEXT NOT NULL 默认空 | 完整结论 |
| `reply_msg_id` | TEXT NOT NULL 默认空 | 发起人最近一次有效回答的消息 id，空则用 `origin_msg_id` |
| `reply_at` | TIMESTAMPTZ | 该消息的时间 |

待回答的询问只放内存。机器人重启时连接会断，客户端按拒绝处理。

**客户端 `config.json`**

```json
{
  "allow_ai": false,
  "programs": [{
    "name": "ai", "title": "AI 操作", "plugin": "dsh", "enabled": true, "actions": ["ask"],
    "settings": {
      "apps": [{"title": "记事本", "names": ["记事本", "Notepad"],
                "source": "Microsoft.WindowsNotepad_8wekyb3d8bbwe!App"}],
      "timeout_minutes": 15, "node_path": "", "dsh_dir": ""
    }
  }]
}
```

- `names` 用于匹配；`source` 是 AUMID 或 exe 路径，**只用于显示和去重**，因为 dsh 的请求里没有它。
- `allow_ai` 与 `allow_screenshot` 同样处理：只有 `true` 算开启，读不懂按关闭。
- `node_path`、`dsh_dir` 为空时自动查找。
- `data\app_requests.json`：最近 20 条未放行的应用，字段为 `name`、`at`、`reason`（`denied` / `expired` / `undeliverable` / `blocked`）。

## 6. 接口

**客户端框架**（通用能力，不含 dsh 字样）

```python
# plugin/base.py
class AppEntry(BaseModel): title: str; names: list[str]; source: str
# 配置项类型 list[AppEntry] → 表单里的应用选择器
@dataclass(frozen=True)
class Ask: id: str; subject: str; expires_at: float      # 需要用户在 QQ 上回答；本机时间
class PromptParams(BaseModel): text: str                  # @action(..., prompt=True) 的参数
# Progress 增加 ask: Ask | None = None、result: str = ""
class Plugin:
    def answer(self, handle: H, ask_id: str, allowed: bool) -> None: ...   # 默认什么都不做

# jobs.py
class JobManager:
    async def answer(self, request_id: str, job_id: str, allowed: bool) -> None: ...

# toolkit/user_process.py
@dataclass(frozen=True)
class UserCommand: executable: Path; args: tuple[str, ...]; cwd: Path
class DemotionError(OSError): ...
class UserProcess:
    def lines(self) -> Iterator[bytes]: ...
    def write_line(self, line: bytes) -> None: ...
    def exit_code(self) -> int | None: ...
    def release(self) -> None: ...                        # 正常结束：不动仍在运行的应用
    def kill_tree(self, grace: float) -> None: ...        # 没结束干净时抛异常
def start_as_user(command: UserCommand) -> UserProcess: ...

# toolkit/apps.py
@dataclass(frozen=True)
class InstalledApp: title: str; app_id: str; target: str
def list_apps() -> list[InstalledApp]: ...                # shell:AppsFolder
def describe_exe(path: Path) -> AppEntry: ...
def normalize_name(name: str) -> str: ...
def blocked_names() -> frozenset[str]: ...
def is_blocked(entry: AppEntry) -> bool: ...
```

**dsh 插件 `plugins/dsh/`**：`__init__.py`（声明、动作、`poll`）、`locate.py`（找 node 和 dsh）、`events.py`（解析 stdout）、`policy.py`（名称判断，纯函数）、`assets/headless.yml`、`assets/approver.mjs`。

`policy.decide(name, apps, blocked, granted, denied) -> Decision`，取值为 `ALLOW` / `BLOCK` / `DENY` / `ASK`。

**服务端**

```python
# pc/approval.py（内存）
@dataclass(frozen=True)
class PendingApproval:
    code: str; request_id: str; job_id: str; device_id: int
    binding: Binding; subject: str; expires_at: float
class ApprovalBook:
    def open(self, job: Job, binding: Binding, request: ApprovalRequest) -> PendingApproval | None: ...
    def take(self, identity: Identity, code: str) -> PendingApproval | None: ...   # 用一次即失效
    def pending(self, binding_id: int) -> PendingApproval | None: ...
    def cancel(self, device_id: int, request_id: str) -> None: ...
    def drop_device(self, device_id: int) -> None: ...
    def drop_binding(self, binding_id: int) -> None: ...

# link.py
async def answer(self, binding: Binding, result: ApprovalResult) -> None: ...   # 与 run/stop/shot 同一出口核对绑定
class LinkEvents(Protocol):
    async def approval_requested(self, pending: PendingApproval) -> bool: ...   # False = 没发出去
```

## 7. 关键逻辑：客户端

### 7.1 启动前检查（按顺序，任一不满足就拒绝）

1. `allow_ai` 为真（每次从磁盘读），动作已开启，没有其他任务在跑（现有单任务规则，不分插件）。
2. 桌面未锁定。
3. 找到 `node.exe` 和 dsh 包。按登录用户的 PATH 找 `dsh.cmd`，再由同目录的 `node_modules\@deepseek-ai\dsh\package.json` 的 `bin` 得到入口。**不执行 `dsh.cmd`**：经过 cmd.exe 时，QQ 文字里的 `&`、`|`、`%` 会被当成命令。
4. dsh 版本等于上次“检查环境”（7.8）通过的版本，否则提示“dsh 版本变了 先在电脑上重新检查”。它是预览版，接口会变。
5. 受保护的文件就位（7.3），能取得普通权限令牌（7.2）。

### 7.2 降权启动

1. 取桌面 Shell（explorer）进程的令牌并复制。核对：用户 SID、会话与本进程相同，未提升，中完整性。不符合就拒绝，**没有“以管理员运行”的退路**。关闭 UAC 或用内置 Administrator 登录时会走到这里。
2. 环境变量用该令牌生成，不继承 pc_agent 的；去掉 `NODE_OPTIONS`、`NODE_PATH`、`DSH_PERMISSION_MODE`、`DSH_SNAPSHOT`、`ELECTRON_RUN_AS_NODE`，保留 `DSH_HOME`、代理和用户自己设置的模型变量。
3. `CreateProcessWithTokenW`，挂起、无窗口。参数按数组转义，不经过 shell。
4. 放进新建的 Job，再次核对子进程令牌，然后恢复运行。任何一步失败就结束该进程并报“无法用普通权限启动”。

命令行：

```
node <dsh入口> headless --patch <headless.yml> --json --permission-mode read-only --approval-policy never -- <整句话>
```

任务放参数而不放 stdin，因为 stdin 留给授权回答；有位置参数时 dsh 不读 stdin〔源〕。

### 7.3 受保护的文件与工作目录

程序目录下建 `dsh\`，权限为管理员和 SYSTEM 完全控制、普通用户只读执行，建立与核对沿用 `data\` 的做法。内含：

- `headless.yml`、`approver.mjs`：每次启动前从安装包重写。任务期间后台一直持有这两个文件和目录的句柄，不给写和删除共享，防止中途替换。
- `work\`：**固定工作目录，始终为空，普通权限写不进去**。

工作目录这样设是因为 dsh 会读当前目录的 `.env` 和项目说明文件〔源〕，若该目录可写，一次任务就能给下一次埋东西。同时 pc_agent 不必以管理员身份在用户可写的目录里建删文件。

### 7.4 权限模式

默认 `--permission-mode read-only --approval-policy never`，不提供修改入口。

- 操作界面不需要命令行写文件。只读能挡住模型写一个冒名 exe 再要求打开它、改 dsh 的配置或授权记录。
- 代价：让 AI “写个脚本并保存”会失败；通过应用自己的“保存”仍可以存文件。
- `never`：需要人工批准的越权操作直接拒绝，不会卡住。它不影响应用授权，后者走另一条事件〔源〕。
- 用户实测用的是默认的 `workspace-write`，只读模式下桌面控制能否工作是实测项 2。**不通过时**改为 `workspace-write`，工作目录改到 `%LOCALAPPDATA%\pc_agent\dsh\<任务号>`，由降权后的进程创建和删除，每次全新。绝不使用 `danger-full-access`。

补丁在样例基础上改动：`credentials` 启用；`approvalTimeoutMs: 200000`；`standaloneRunCode.runtime.timeoutMs: 420000`；`blockSystemInput: true`（不让模型申请接管系统键鼠，减少 `Win+R` 一类绕过）。补丁会替换整段 `config`〔源〕，所以要写全。

三层时限必须满足：QQ 回答 180 秒 < dsh 授权 200 秒 < 单段程序 420 秒。默认的单段程序时限是 120 秒且包含等待授权的时间〔源〕，不改就会在等人时超时。

### 7.5 授权通道

- **问**：`approver.mjs` 往 stdout 写一行 `{"type":"pc_agent.ask","id":…,"name":…}`。dsh 自己的事件都是 JSON 编码，模型的文字变不成独立的一行。
- **答**：pc_agent 往 stdin 写一行 `{"id":…,"allow":true|false}`。

stdin 是匿名管道，没有名字，**写端只在 pc_agent（管理员进程）手里**。沙箱里的低完整性进程、普通权限进程都无法从 pc_agent 取走写端。即使 dsh 的子进程意外继承了句柄，拿到的也只是 stdin 的读端和 stdout 的写端：最多让回答丢失（按拒绝处理）或伪造一个**问题**，不能伪造回答。样例的 `%TEMP%` 文件方式不再使用。

`approver.mjs` 的规则：

1. 启动后先写 `{"type":"pc_agent.ready"}`。60 秒内没等到，任务失败并结束进程树。
2. 只接受单个问题、`id` 为 `cua-app-access`、`intent.kind` 为 `approval`、存在 `Allow for this session` 选项的请求。名称取 `intent.subject.name`，缺失就拒绝。
3. 只会回答 `Allow for this session` 或 `Deny`，代码里没有 `Always allow`。
4. `cua-first-use` 直接确认，说明文字已在打开总开关时给用户看过。其他问题一律拒绝。
5. stdin 关闭、回答格式错误、`id` 不符：拒绝。stdin 要 `unref`，不能阻止 dsh 退出。
6. 启动时检查本 profile 已保存的“始终允许”。存在时这些应用不会再触发询问〔源〕，等于绕过清单，所以先逐项撤销（`cuaAccess.applications` / `revoke`），撤销不了就不写 `ready`。

### 7.6 清单判断

名称先做 NFKC、去首尾空白、忽略大小写，然后**全等**比较，不做包含匹配。按顺序：

1. 总开关已关，或桌面锁定：拒绝。
2. 命中 `blocked_names()`：拒绝，不问 QQ，记为 `blocked`。
3. 命中清单，或本次任务已在 QQ 允许：放行。
4. 本次任务已拒绝过同名应用，或已问过 3 次，或已连续 2 次没人回答：拒绝，不再问。
5. 其余：发 `approval_request` 并等待。拒绝、过期、发不出、断线都算拒绝。

**终端类与自身**：不写死一份中英文名单，任务开始时现算：已知终端程序名（`cmd`、`powershell`、`powershell_ise`、`pwsh`、`wt`、`WindowsTerminal`、`OpenConsole`、`conhost`、`wsl`、`bash`、`mintty`）在本机的文件说明，加上 AppsFolder 中指向它们的条目名，再加 pc_agent 自身的名字；另附少量固定名称兜底。添加清单时除名称外还检查 `source` 指向的 exe。

**选择应用**

- 搜索 `shell:AppsFolder` 并勾选，或浏览 exe。`names` 自动填入显示名、exe 的文件说明和文件名，因为 dsh 对运行中和未运行的应用可能给出不同名称。
- 文件资源管理器、浏览器、编辑器等能间接运行程序的应用可以加入，界面写明风险。
- 有同名应用时提示“名称相同的都会放行”。
- “最近被拒”列表旁有“加入清单”，用于名称对不上的情况；`blocked` 的没有这个按钮。
- 新增条目、打开总开关、从最近被拒加入，都由管理员进程弹原生确认框，列出全部新增名称；放不下就拒绝保存。减少条目不用确认。

### 7.7 进度、结束与停止

| stdout 事件 | 处理 |
|---|---|
| `pc_agent.ready` / `pc_agent.ask` | 见 7.5 |
| `tool_call` | 进度写“第 N 步”，有已放行应用时加名称。不带参数内容 |
| `thinking`、`text`、`tool_result` | 立即丢弃，不保存、不记日志、不上传 |
| `final` | 取 `reason.kind` 和 `text` |
| 其他、无法解析、单行超过 1 MiB | 忽略并计数 |

stderr 可能含推理内容：持续读走并丢弃，只把 `dsh:` 开头的行脱敏后写本机日志（每次最多 20 行），**不上传**。给用户的失败说明用固定文字。

| 条件 | 结局 |
|---|---|
| 退出码 0 且 `final.reason.kind` 为 `completed` | `succeeded`，结论为 `final.text` |
| 有 `final` 但不满足上一行 | `failed`，“AI 没做完”，附 `final.text` |
| 没有 `final` 就退出 | `failed`，“dsh 中途退出 看电脑上的日志” |
| 到总时限（默认 15 分钟，1–60 可设，含等人的时间） | `timed_out` |
| 锁屏持续 60 秒 | `failed`，“电脑锁屏了 已停止”。60 秒是为了不把短暂的 UAC 界面当成锁屏 |
| 总开关被关掉 | 停止，`stopped` |
| 客户端重启 | `interrupted`。管道已断，不恢复 |

- `succeeded` 只表示 AI 说自己做完了。有应用被拒时，结论后附“没有允许使用：画图”。
- 结论经现有脱敏和截断后再上报，所以路径和网址会显示成 `<路径>`、`<网址>`。

**停止、超时**：先结束 dsh 主进程，给 helper 1 秒松开按住的键鼠，再结束整个 Job，并确认 Job 内进程数归零；5 秒内没归零就报停止失败，保留任务可再停一次。Job 设为关闭即结束，且不允许脱离：客户端崩溃时 dsh 也随之结束。

**正常结束**：先取消 Job 的“关闭即结束”，再关句柄，否则用户让 AI 打开的应用会被一起关掉。

- 由 dsh 直接启动的应用可能在 Job 里，**停止或超时时会被一起关掉，未保存的内容会丢**。程度见实测项 5。
- 共享 helper 若由本次任务启动、又正被 DSH 桌面版使用，停止时会影响桌面版。

运行中的进程对象放模块级表，用任务号查找：配置变化时框架会重建插件实例，不能丢掉进程。

### 7.8 检查环境

设置页按钮。以普通权限依次检查：令牌、node 与 dsh 版本、`--dump-config` 能加载补丁且包含所需条目、用一句固定任务跑通并收到 `ready`（会消耗少量模型额度，点之前说明）。通过后记下版本号。

## 8. 关键逻辑：服务端

**下发**：`/pc ai` 走现有 `_run` 的流程（选电脑、离线、忙碌、去重），只是动作按 `prompt` 标志选取，并带上 `prompt`。

**收到 `approval_request`**

1. 任务必须属于**本连接的设备**、处于 `running`、绑定仍有效；该设备没有其他待回答的询问。不满足回 `undeliverable`。
2. 有效期取客户端给的和 180 秒中较短的。生成 4 位码（配对码字符集）。码的作用是防止迟到的“允许”落到下一个询问上，不是秘密。
3. 在后台任务里发到任务所属身份的会话，不能占用连接的消息处理时限。

**回答**：`take` 要求 `(bot_id, group_openid, openid)` 与任务绑定**三字段全等**、码匹配、未过期、未使用。群里其他人、同一个人在别的群或私聊、同一台电脑的其他绑定都无效，且不消耗询问。通过后经 `link.answer` 下发，发送前再核对绑定。同一条 QQ 消息重复到达只处理一次。

**作废**：`approval_cancel`、任务结束、`/pc stop`、解绑、断线都会作废，之后回答得到“没有等你确认的请求”。解绑后任务照总设计 18.9 继续跑，但清单外的应用不再放行。

**能不能发出去**

- 先用被动回复。原消息用 `reply_msg_id`，没有则用 `origin_msg_id`，序号 110 起。
- 每条消息的被动回复有次数限制（资料称 5 次），有效期资料不一（5 分钟或 60 分钟，总设计 18.10）。发起人每次有效回答后，把 `reply_msg_id` 换成他刚发的那条，窗口和次数随之重置。
- 被动不可用时改主动消息；群里加“标识 a1b2c3”。网络错误只在 5 秒后重试一次，仅限被动。
- 都失败：立刻回 `undeliverable`，客户端按拒绝处理，结论里写“想用 画图 但没能问到你 可以先在电脑上加进清单”。**不会因为问不到而放行**，也不改发到别的会话。
- 群主动消息尚未实测，所以“任务开始很久后才出现的询问”可能发不出去，预先设好清单是主要路径。

**结论分段**：`result` 按段落切成每段 ≤1000 字、最多 3 段，标 `1/3`，序号 100–102。第一段含标题，沿用现有投递、重试和 `failed` 带出逻辑，并决定 `notify_state`。后续段在第一段成功后依次发送，失败只记日志。超过 3000 字时末尾写“后面还有 没有发完”。下次带出时只带 `summary`。每段发送前核对绑定，文字照现有规则去除 Markdown 和提及语法。

## 9. 威胁与对策

| 威胁 | 对策 | 残余风险 |
|---|---|---|
| 模型以管理员权限执行 | 降权启动并两次核对，没有退路 | — |
| 模型伪造授权回答 | 写端只在管理员进程；沙箱进程为低完整性 | **能在普通权限下运行代码的程序**可以注入 dsh 进程或改 dsh 安装文件。获准的应用若能运行程序，就可能走到这一步 |
| 篡改插件和补丁 | 受保护目录、每次重写、运行中占住句柄 | 用户自己的 dsh profile 补丁和安装目录仍可被同一用户的程序改，后果限于普通权限 |
| 同名冒充：任意 exe 可自称“记事本” | 只读模式不让模型写文件；全等匹配；请求里没有路径，只能按名称 | 磁盘上已有的、或经浏览器下载的同名程序会被放行 |
| 经获准应用绕过（资源管理器地址栏、编辑器内置终端） | 终端类禁止、系统键鼠禁用、添加时提示 | 不能根除。清单应尽量短 |
| 屏幕或网页内容诱导模型 | 清单、询问、时限 | 在已放行的应用里仍可能误操作，如发消息、删内容 |
| 模型读文件和密钥 | 只读模式只限制写 | **dsh 在 Windows 上不限制读取，也不限制联网**〔源〕，模型理论上能读到 dsh 的凭据文件并外传。建议使用有额度上限的密钥 |
| 服务器被攻破或 QQ 被盗 | 总开关、清单、终端禁止都在本机 | 攻击者能下任务，也能自己“允许”非终端类应用。打开总开关的确认框要写明 |
| 群成员抢答 | 三字段身份 + 码 | — |
| 结论泄露 | 推理、过程文字不上传；失败说明用固定文字 | 群里发起的，结论全群可见；`result` 存在服务器数据库 |
| 屏幕内容外传 | 确认框写明 | 截图和界面文字会发给用户在 dsh 里选的模型服务商，dsh 也会在本机保存会话 |

## 10. 测试用例

**协议与存储**：1) 新字段、新消息往返一致，旧消息仍能解析，`prompt`、`result` 不进 repr。2) `v017` 从空库和从有数据的 `v016` 升级都正确，新列有注释。3) `sync` 超帧时先去 `result`。

**指令**：4) 正文含空格、换行、`@`、`=`、引号、`& | %` 时逐字节一致。5) 首词 `@电脑` 才选电脑。6) 空、超长、只有 `-` 时拒绝。7) 正文不进数据库和日志。

**询问（真实 PostgreSQL 与 TLS）**

8. 发起人允许、拒绝各一次，客户端收到对应结果。
9. 群里其他人、同一人在另一个群或私聊、另一个 `bot_id`、同一电脑的另一绑定回答：无效，回复与码不存在时相同，发起人随后仍能回答。
10. 过期、重复回答、任务已结束、已停止、已解绑、断线后回答：都不下发。
11. 设备 B 用 A 的 `job_id`、`request_id` 发请求或取消：无效。
12. 迟到的“允许”不会作用于下一个询问。
13. 被动失败改主动；全部失败回 `undeliverable`；绝不出现放行。
14. 有效回答后 `reply_msg_id` 更新；无效回答不更新。
15. 分段边界、最多 3 段、第二段失败不重发第一段、解绑后停止发送。

**客户端判断**：16) 名称规范化与全等：全角、大小写、首尾空白、包含关系。17) 7.6 每一条的先后次序。18) 终端类在添加时和询问时都被拒，改名的 exe 按目标路径识别。19) 同名二次询问、超过 3 次、连续 2 次无人回答。20) 新增清单未经原生确认不落盘；任务中关总开关会停止。

**dsh 插件（用假 dsh 脚本）**：21) 7.7 两张表逐行。22) 推理、过程文字、stderr 不出现在上报和日志里。23) 模型文字里含 `pc_agent.ask` 样式的内容不会被识别成询问。24) 没有 `ready` 时失败。25) `approver.mjs`：未知问题、错误 `id`、stdin 关闭都拒绝，从不返回 `Always allow`。26) 已有“始终允许”时先撤销，撤销失败则不就绪。

**Windows 专项**：27) 子进程未提升、中完整性；取不到合适令牌时拒绝启动。28) 停止和超时后 Job 内进程为 0，含孙进程和 helper。29) 正常结束后应用仍在。30) 普通用户改不了 `dsh\` 下的文件，也写不进 `work\`。31) 杀掉客户端后 dsh 随之结束。32) 忙碌时拒绝第二个任务。

## 11. 验收标准

- 第 10 节全部通过；总设计 18.7 的隔离测试不回退。
- 真机：清单内的记事本全程不询问并完成；清单外的画图在 QQ 询问，允许后继续、拒绝后不再打开；任务要求打开终端时直接拒绝；群里他人回答无效；`/pc stop` 后没有残留进程。
- 新装客户端默认关闭，关闭时收到 `run` 也拒绝。
- 服务端和客户端 `plugins/dsh/` 以外的代码没有 dsh 字样（测试、文档除外）；两边 `protocol.py` 逐字节一致。
- 改动的文件通过 ruff 和 pyright，函数返回类型明确。

## 12. 须先在 Windows 实测的假设

第 1–5 项决定方案是否成立，**实施前完成**。可先手动运行，第 1 项需要一个一次性小脚本。

| # | 假设 | 怎么验证 | 不成立时 |
|---|---|---|---|
| 1 | 管理员进程能用 explorer 的令牌启动 node，三个标准流可重定向，且能先放进 Job 再运行 | 脚本从管理员终端启动 `node -e` 读一行 stdin 并回显，用 `whoami /groups` 看完整性级别 | 改用受限令牌加 `CreateProcessAsUserW`；仍不行则停下重新设计 |
| 2 | `read-only` + `never` 下桌面控制可用，工作目录只读也能启动 | 普通终端进入一个自己没有写权限的空目录，用样例补丁加这两个参数，让它在记事本输入文字 | 改用 7.4 的后备方案 |
| 3 | rc.5 中任务走参数时 stdin 空闲，插件能边运行边从 stdin 读回答，且不影响退出；stdout 每行完整 | 把样例插件的文件读写换成 stdin / stdout，手动输入回答；看任务结束后进程能否退出 | 改用只授权给本用户、核对对端进程号的命名管道，残余风险更高，须重新评估 |
| 4 | 不允许脱离的 Job 里 CUA helper 能正常启动。helper 会要求脱离上级 Job〔源〕，预期只脱离到我们这一层 | 在第 1 项的 Job 里跑记事本任务，查看 `dsh-cua-windows` 是否启动、是否在 Job 内 | 允许脱离，停止时另按 helper 的进程号和创建时间结束 |
| 5 | 正常结束后，AI 打开的应用仍在；停止时哪些会被关 | 用记事本、画图、一个普通 exe 各试一次正常结束和中途停止 | 正常结束也被关：查明是哪一层 Job 所致，写进已知限制 |
| 6 | rc.5 认识 `--json`、`--permission-mode`、`--approval-policy`，`--` 之后以 `-` 开头的文字当作任务 | `dsh headless --help`；用 `-- --help 是什么意思` 作任务 | 缺哪个用补丁里的对应配置；`--` 无效时在文字前加一个换行 |
| 7 | rc.5 认识补丁中的 `blockSystemInput`、`standaloneRunCode`、`approvalTimeoutMs` | 加上后运行 `--dump-config` 并跑一次任务 | 去掉不认识的项；没有程序时限可调时，把 QQ 回答时限降到 90 秒 |
| 8 | 请求中的应用名与 AppsFolder 显示名一致 | 记事本、画图、Chrome、一个绿色版 exe，在已运行和未运行时各记录 `intent.subject.name` | 靠 `names` 多个别名和“最近被拒”补 |
| 9 | rc.5 有 `cuaAccess.applications` / `revoke`，且在任务开始前可用 | 在插件里打印已保存的授权 | 找不到则启动前检查授权存储，非空就拒绝运行 |
| 10 | 等待 170 秒后再允许，任务能继续 | 手动延迟回答 | 按实际上限缩短 |
| 11 | 锁屏、息屏、远程桌面断开时的表现 | 运行中各试一次 | 调整 7.7 的检测 |
| 12 | 群里能及时发出询问 | 运行总设计 18.10 的 `probe_group_message.py`；再在任务开始 1、10 分钟时各触发一次询问 | 按第 8 节处理为拒绝，README 写明 |
| 13 | 所选模型支持看图。不支持时 dsh 拒绝截图〔源〕 | 让它描述画图窗口的内容 | 提示用户在 dsh 里换模型 |

## 13. 实施阶段

`P0 → S1 → S2`；`S1 → C1 → C3 → C4`；`P0 → C2 → C3`；`J1` 依赖 S2、C4。服务端与客户端可并行，C1 与 C2 可并行。

| 阶段 | 内容 | 主要文件 | 用例 | 执行与审查 |
|---|---|---|---|---|
| P0 | 实测 1–5，按结果改本文 | 一次性脚本，不入库 | — | 用户执行，Sonnet 写脚本 |
| S1 | 协议与存储 | `pc/{protocol,store}.py`、`schema/v017_*.sql` | 1、2 | Sonnet；Sonnet 审查 |
| S2 | 指令、询问、分段投递 | `pc/{approval,link,service,notify,actions}.py` | 4–15 | Sonnet；**Opus 审查（归属、并发）** |
| C1 | 框架：整句动作、`ask` / `answer`、`result` | `protocol.py`、`plugin/*`、`jobs.py`、`client.py`、`state.py` | 3、20 | Sonnet；Sonnet 审查 |
| C2 | 降权进程、Job、应用枚举 | `toolkit/{user_process,apps}.py`、`config.py` | 18、27–31 | Sonnet；**Opus 审查（权限边界）** |
| C3 | dsh 插件 | `plugins/dsh/*`、`scripts/build.ps1`（打包 assets） | 16–19、21–26、32 | Sonnet；**Opus 审查（授权通道）** |
| C4 | 总开关、应用选择器、最近被拒、检查环境 | `ui/*` | 20 | Sonnet；Sonnet 审查 |
| J1 | 联调、README、实测 6–13 | `tests/test_e2e.py`、两边 README | 第 11 节 | Sonnet；**Opus 全量审查** |

测试按全局约定加内存上限和 `timeout 600`，只跑改动模块对应的测试文件。

## 14. 需要用户拍板的问题

没有。以下是已自行决定、可推翻的默认值：

- 命令行只读，不能靠脚本写文件（7.4）。
- 询问 3 分钟有效；每次任务最多问 3 次；总时限 15 分钟。
- 用 `/pc allow <码>`、`/pc deny <码>` 回答，不识别“好的”“允许”一类自然语言。
- 结论最多 3000 字、3 段；路径和网址照旧脱敏。
- 断线时待回答的询问直接按拒绝处理，不等重连。
- dsh 升级后要在电脑上重新检查一次才能用。
- 停止时，AI 打开的应用可能一起关闭。
