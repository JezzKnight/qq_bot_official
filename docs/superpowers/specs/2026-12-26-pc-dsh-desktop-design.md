# `/pc ai`：用 dsh headless 操作桌面

- 日期：2026-12-26。状态：用户已认可，已按 Windows 实测修订，可以实施（第 13 节）。
- 实施状态（2026-12-26）：
  - 服务端 S1–S3：完成并审查（分支 `feat/pc-ai`，下文 13.1 写的 `feat/pc-remote` 不是实际分支）。
  - 客户端 C1–C4：代码完成；**后半部分 pytest 未跑**；`boot.mjs`、`approver.mjs` 未做语法检查；降权启动路径的正式代码未实际执行过。
  - J1 联调：未开始。真机未验证项见第 12.2 节（12.1 是实施前的分段实测，不代表正式代码已验证）。
- 基线：服务端 `4e12c1d`（`feat/pc-remote`），客户端 `7584bea`。总体设计见 `2026-12-24-pc-remote-design.md`（下称“总设计”），其第 18 节的归属隔离是硬要求，本文不放宽。
- 实测依据：Windows + dsh 0.3.0-rc.5，记录在客户端仓库 `docs/测试清单.md`（下称“清单”）的 B5、B6、第 6 项续测和历史记录。标 〔测〕。
- 源码依据：dsh 浅克隆 `e018ed8b`，版本是 0.4.0-alpha.1，**比 rc.5 新**，只读未运行。标 〔源〕，rc.5 是否一致要在开发时核对。

## 1. 目标与非目标

**目标**

1. `/pc ai <整句话>` 把整句原样交给电脑上的 dsh，由它操作桌面，结束后把结论发回原会话。
2. 能操作哪些应用由用户在客户端预先勾选。清单内自动放行；清单外到 QQ 问一次；终端类和 pc_agent 自身一律拒绝。
3. 默认关闭，只能在电脑上开启。
4. dsh 以普通权限运行。模型不能替用户回答授权。
5. 如实回报：dsh 说“完成”不等于做成了，回复里不把它说成已核实的成功。

**非目标**：续接上一次对话；同时跑多个任务；回传截图或过程文字；远程改清单；在客户端或服务器配置模型和密钥；把任务交给机器人自己的聊天模型；兼容旧客户端（总设计 18.1 第 7 条）；由 pc_agent 自动核实桌面上的结果；管理或清理 dsh 的会话记录。

## 2. 架构与权限边界

```
QQ ─/pc ai─> 机器人 ── run(prompt) ──> pc_agent 后台（管理员）
QQ <─询问──  机器人 <─ approval_request ─┤  清单判断、计时、停止
QQ ─/pc allow─> 机器人 ─ approval_result ─>│
                                          │ 降权启动，stdin / stdout 匿名管道，Job
                                          │ stdin 首行 = 任务，后续行 = 授权回答
                                          ▼
                    node boot.mjs → dsh headless（同一进程，普通权限，中完整性）
                           ├─ approver.mjs：收授权请求，写 stdout，从 stdin 读回答
                           ├─ 模型的命令和 cua_run_code（沙箱，低完整性）
                           └─ CUA helper（普通权限）→ 桌面应用
```

| 主体 | 权限 | 信任 |
|---|---|---|
| pc_agent | 管理员 | 唯一决定放行与否、唯一计时的一方 |
| dsh 主进程（含 boot.mjs、approver.mjs）、helper | 登录用户，中完整性 | 执行者。只转述请求和回答 |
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
- 长度 1–2000 字（Unicode 码点），超出拒绝，不截断。含 NUL 或不能编码成 UTF-8 时拒绝。
- 正文不写本项目数据库（`params` 存 `{}`）、不写本项目日志。NoneBot 的事件日志本来就有消息原文，不改。dsh 自己会在电脑上保存正文，见 7.8。
- `/pc run <程序>` 遇到只接受整句话的动作，提示改用 `/pc ai`。

回复样例：

```
台式机 开始 AI 操作 完事叫你

台式机 的 AI 想使用「画图」
允许本次 /pc allow K7M4
拒绝 /pc deny K7M4
3 分钟内有效 不回答就停止任务
```

| 情况 | 回复 |
|---|---|
| 没开启或没配置 | `台式机 没有开启 AI 操作 要在电脑客户端里打开` |
| 回答有效 | `已允许 画图 只限这次任务` / `已拒绝 画图` |
| 码错误、过期、已回答、不是发起人 | `没有等你确认的请求`，四种情况逐字相同 |

结束通知见 7.7。

## 4. 协议（仍为版本 2，只加可选字段和新消息）

| 位置 | 新增 |
|---|---|
| `ActionInfo` | `prompt: bool = False`：接受整句话 |
| `Run` | `prompt: str \| None = None`（≤2000，超出判为不合法，不截断；不进 repr） |
| `JobReport` | `result: str = ""`（≤3000，不进 repr）：完整结论。`summary` 仍是 600 字以内的开头 |
| `JobReport` | `unverified: bool = False`：程序自称完成，但没有核实过结果 |

| 方向 | type | 字段 |
|---|---|---|
| 客户端 → 服务端 | `approval_request` | `request_id`（128 位随机），`job_id`，`subject`（≤64 字），`expires_at`（服务端时间） |
| 客户端 → 服务端 | `approval_cancel` | `request_id`。任务结束或超时，询问作废 |
| 服务端 → 客户端 | `approval_result` | `request_id`，`job_id`，`decision`：`allow` / `deny` / `undeliverable`，`source` |

- 服务端通过 `prompt` 标志找动作，代码里不出现 dsh。每台电脑最多一个带 `prompt` 动作的程序，客户端保存时检查。
- **正文不走 `params`**。现有参数只支持整数、布尔和枚举，保持不变；`prompt` 动作不接受 `params`，其他动作收到 `prompt` 时按参数错误拒绝。
- 客户端 `build_sync` 放不下一帧时，先去掉 `result`，再按原规则缩短 `summary`。
- 协议里没有“加入清单”“始终允许”“打开开关”的消息。
- `protocol.py` 改完后原样复制到客户端。

## 5. 数据结构

**服务端 `v017`**（合并前核对编号），`pc_jobs` 用 `ADD COLUMN` 加四列，均写注释。沿用本项目 asyncpg + SQL 迁移的例外；只用下列普通类型，不新增 JSONB、索引、约束、触发器等。

| 列 | 类型 | 说明 |
|---|---|---|
| `result` | TEXT NOT NULL 默认空 | 完整结论 |
| `unverified` | BOOLEAN NOT NULL 默认 false | 自称完成但未核实 |
| `reply_msg_id` | TEXT NOT NULL 默认空 | 发起人最近一次有效回答的消息 id，空则用 `origin_msg_id` |
| `reply_at` | TIMESTAMPTZ | 该消息的时间 |

待回答的询问只放内存。机器人重启时连接会断，客户端按没有得到回答处理。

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
- `allow_ai` 与 `allow_screenshot` 同样处理：只有 `true` 算开启，读不懂按关闭。它管所有 `prompt` 动作，由框架检查，插件不读。
- `node_path`、`dsh_dir` 为空时自动查找。
- `data\app_requests.json`：最近 20 条未放行的应用，字段为 `name`、`at`、`reason`（`denied` / `expired` / `undeliverable` / `blocked`）。
- 上次“检查环境”通过的 dsh 与 node 版本写在 `dsh\checked.json`（7.3 的受保护目录），由插件自己读写，框架不需要知道。

## 6. 接口

**客户端框架**（通用能力，不含 dsh 字样）

```python
# plugin/base.py
class AppEntry(BaseModel): title: str; names: list[str]; source: str
# 配置项类型 list[AppEntry] → FieldKind.APP_LIST，表单里的应用选择器
class PromptParams(BaseModel): text: str                  # @action(..., prompt=True) 的参数，repr 不含正文
@dataclass(frozen=True)
class Ask: id: str; subject: str                          # 需要用户在 QQ 上回答；计时由框架负责
# ActionMeta 增加 prompt: bool = False
# Progress 增加 ask: Ask | None = None、result: str = ""、unverified: bool = False、
#               blocked: tuple[str, ...] = ()              # 被本机规则拒绝的应用名
class Plugin:
    has_check: ClassVar[bool] = False                     # 为真时设置页显示“检查环境”按钮
    def answer(self, handle: H, ask_id: str, allowed: bool) -> None: ...   # 默认什么都不做
    def check(self) -> PluginStatus: ...                  # 可能要一两分钟，窗口在后台线程里调用

# plugin/describe.py
def parse_prompt(decl: ActionDecl, params: ActionParams, prompt: str | None) -> PromptParams | ParamError: ...

# jobs.py
class AnswerSource(Enum): ALLOW; DENY; UNDELIVERABLE
@dataclass(frozen=True)
class OpenAsk: request_id: str; job_id: str; subject: str; expires_at: float   # 服务端时间
class JobManager:                                        # 构造时增加 ai_allowed: Callable[[], bool]
    def set_ask_listener(self, opened: Callable[[OpenAsk], None] | None,
                         closed: Callable[[str], None] | None) -> None: ...
    async def answer(self, request_id: str, job_id: str, source: AnswerSource) -> None: ...
    async def connection_lost(self) -> None: ...          # 有待答询问时按没有得到回答处理

# state.py
class AppRequest(BaseModel): name: str; at: float; reason: AppRequestReason
class AppRequestStore:
    def load(self) -> tuple[AppRequest, ...]: ...
    def add(self, request: AppRequest) -> None: ...

# config.py
def ai_allowed(path: Path) -> bool: ...
def ensure_readonly_dir(path: Path) -> None: ...          # 管理员、SYSTEM 完全控制，普通用户只读执行

# toolkit/user_process.py
@dataclass(frozen=True)
class UserCommand: executable: Path; args: tuple[str, ...]; cwd: Path
class DemotionError(OSError): ...
class CommandTooLongError(OSError): ...                   # 整条命令行超过 1024 字符
class UserProcess:
    def lines(self) -> Iterator[bytes]: ...
    def error_lines(self) -> Iterator[bytes]: ...
    def write_line(self, line: bytes) -> None: ...        # 可能阻塞，只在插件的写线程里调用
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

**dsh 插件 `plugins/dsh/`**

| 文件 | 内容 |
|---|---|
| `__init__.py` | 声明、动作 `ask`、`poll`、`answer`、`stop`、`check` |
| `locate.py` | `locate(settings) -> DshInstall \| LocateError`；`DshInstall(node, entry, dsh_version, node_version)` |
| `session.py` | 一次任务的读写线程、待答询问、允许和拒绝过的名字；模块级表按句柄里的编号查找 |
| `events.py` | `parse_line(line: bytes) -> DshEvent \| None`，`DshEvent` 是 `Ready \| AskEvent \| ToolCall \| ToolResult \| Final` 的联合 |
| `outcome.py` | `judge(...) -> Outcome`，纯函数，实现 7.7 的结局表 |
| `policy.py` | `decide(name, apps, blocked, granted, denied, asked) -> Decision`：`ALLOW` / `BLOCK` / `DENY` / `ASK`，纯函数 |
| `assets/` | `boot.mjs`、`approver.mjs`、`headless.yml` |

```python
@dataclass(frozen=True)
class ToolStats: total: int; failed: int; timed_out: int; last_failed: bool; known: bool   # known=False：事件里看不出对错
@dataclass(frozen=True)
class Outcome: state: JobState; summary: str; result: str; unverified: bool
```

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
    def drop_job(self, job_id: str) -> None: ...
    def drop_device(self, device_id: int) -> None: ...
    def drop_binding(self, binding_id: int) -> None: ...

# store.py：Job 增加 result、unverified、reply_msg_id、reply_at；apply_report 写前两列
async def set_reply(pool: asyncpg.Pool, job_id: str, binding_id: int, msg_id: str) -> None: ...

# link.py（持有 ApprovalBook，断线、解绑、任务终态时在原有位置清理）
async def answer(self, binding: Binding, result: ApprovalResult) -> None: ...   # 与 run/stop/shot 同一出口核对绑定
def take_approval(self, identity: Identity, code: str) -> PendingApproval | None: ...
def pending_approval(self, binding_id: int) -> PendingApproval | None: ...
class LinkEvents(Protocol):
    async def approval_requested(self, pending: PendingApproval) -> bool: ...   # False = 没发出去

# notify.py
async def ask_approval(self, pending: PendingApproval) -> bool: ...
```

## 7. 关键逻辑：客户端

### 7.1 启动前检查（按顺序，任一不满足就拒绝）

1. 框架：`allow_ai` 为真（每次从磁盘读），动作已开启，没有其他任务在跑（现有单任务规则，不分插件）。
2. 上一次任务的进程树已经清干净。没有就再清一次，仍不行则拒绝并提示“上次的 AI 操作没有完全停下 重启客户端再试”。需要这一条，是因为框架在超时后无论停没停掉都会结束任务。
3. 桌面未锁定。
4. 找到 `node.exe` 和 dsh 包。按登录用户的 PATH 找 `dsh.cmd`，再由同目录的 `node_modules\@deepseek-ai\dsh\package.json` 的 `bin` 得到入口模块。**不执行 `dsh.cmd`**：经过 cmd.exe 时特殊字符会被当成命令。
5. dsh 与 node 的版本等于上次“检查环境”（7.9）通过的版本，否则提示“dsh 版本变了 先在电脑上重新检查”。它是预览版，接口会变。
6. 受保护的文件就位（7.3），能取得普通权限令牌（7.2）。

`ask` 只做到“进程已恢复运行、读写线程已启动”就返回句柄，不等 `ready`，更不等授权：框架对单次调用限时 10 秒，而真实 CLI 在提问前就可能用掉大半。句柄只含本次任务的编号，不含正文。

### 7.2 降权启动

1. 取桌面 Shell（explorer）进程的令牌并复制。核对：用户 SID、会话与本进程相同，未提升，中完整性。不符合就拒绝，**没有“以管理员运行”的退路**。关闭 UAC 或用内置 Administrator 登录时会走到这里。
2. 环境变量用该令牌生成，不继承 pc_agent 的；去掉 `NODE_OPTIONS`、`NODE_PATH`、`DSH_PERMISSION_MODE`、`DSH_SNAPSHOT`、`ELECTRON_RUN_AS_NODE`，保留 `DSH_HOME`、代理和用户自己设置的模型变量。
3. `CreateProcessWithTokenW`，挂起、无窗口。参数按数组转义，不经过 shell。
4. 放进新建的 Job，再次核对子进程令牌，然后恢复运行。任何一步失败就结束该进程并报“无法用普通权限启动”。

**命令行里没有任务正文。** `CreateProcessWithTokenW` 的命令行上限是 1024 字符，1100 字的任务就会启动失败〔测〕。命令行只剩固定参数：

```
node <boot.mjs> <dsh入口模块> headless --patch <headless.yml> --json --permission-mode read-only --approval-policy never
```

各路径都很长时仍可能超限，`start_as_user` 在调用前检查，超过就报“安装路径太长”。

**UAC 为“从不通知”时（用户决定：照常启动）。** 登录用户是管理员时，降权后的进程可以不弹提示提回管理员，降权不起作用。客户端不拒绝启动，只在打开总开关的确认框和 README 里写明这一风险。

### 7.3 受保护的文件与工作目录

程序目录下建 `dsh\`，权限为管理员和 SYSTEM 完全控制、普通用户只读执行，建立与核对沿用 `data\` 的做法。内含：

- `boot.mjs`、`approver.mjs`、`headless.yml`：每次启动前从安装包重写。任务期间后台一直持有这三个文件和目录的句柄，不给写和删除共享，防止中途替换。
- `checked.json`：上次检查通过的版本，只由 pc_agent 写。
- `work\`：**固定工作目录，始终为空，普通权限写不进去**。

工作目录这样设是因为 dsh 会读当前目录的 `.env` 和项目说明文件〔源〕，若该目录可写，一次任务就能给下一次埋东西。同时 pc_agent 不必以管理员身份在用户可写的目录里建删文件。

如果客户端装在普通用户能改的位置，普通权限的程序可以直接替换 `pc_agent.exe`，上述保护就没有意义。打开总开关的确认框里复用现有 `location_warning` 的提醒。

### 7.4 权限模式与补丁

固定 `--permission-mode read-only --approval-policy never`，不提供修改入口。该组合下桌面控制可用〔测〕。

- 操作界面不需要命令行写文件。只读能挡住模型写一个冒名 exe 再要求打开它、改 dsh 的配置或授权记录。
- 代价：让 AI “写个脚本并保存”会失败；通过应用自己的“保存”仍可以存文件。
- `never`：需要人工批准的越权操作直接拒绝，不会卡住。它不影响应用授权，后者走另一条事件。

`headless.yml` 的内容（补丁会替换整段 `config`〔源〕，所以要写全）：

- 插件：`@deepseek-ai/dsh-cua`、`@deepseek-ai/dsh-cua/runtime-group`、`@deepseek-ai/dsh-computer-use`、`@deepseek-ai/dsh-cua-windows` 和 `approver.mjs`；启用 `credentials`。
- `blockSystemInput: true`〔源〕：不让模型申请接管系统键鼠，减少 `Win+R` 一类绕过。
- `@deepseek-ai/dsh-cua-windows` 的 `config` 下〔测〕：

```yaml
approvalTimeoutMs: 200000
standaloneRunCode:
  runtime:
    timeoutMs: 240000
```

**两个时限是两回事**〔测〕：

| 设置 | 管什么 | 实测 |
|---|---|---|
| `approvalTimeoutMs` | dsh 自己的授权倒计时 | **靠不住**：缺少 `cuaInputPreference`，或刚确认过首次使用时，倒计时不生效。设 6 秒，等到 46 秒仍未到期 |
| `standaloneRunCode.runtime.timeoutMs` | 单段程序的执行时限，**包含等待授权的时间**，默认 120 秒 | 只把前者调到 200 秒、170 秒时批准：程序已在 120 秒超时，没有写入。再把它设成 240 秒：成功，批准后约 5 秒完成 |

所以必须满足：**QQ 回答 180 秒 < 本机计时 185 秒 < `approvalTimeoutMs` 200 秒 < 单段程序 240 秒**。本机计时是唯一依据，200 秒只作后备。185 到 240 秒之间的 55 秒留给网络往返和批准后的操作。改动任何一个值都要重新核对这条关系。

同一段程序里先后问两个应用时，两次等待相加可能超过 240 秒，该段程序会超时。此时第二个应用的允许仍记在本次任务里，模型重试时直接放行，不再问；超时计入工具报错。不为此继续加大时限。

### 7.5 任务与授权通道

一条 stdin 管道先后承担两件事，写端从头到尾保持打开，任务结束才关。2000 和 20000 字的任务加后续多次回答都已跑通〔测〕。

| 顺序 | 谁写 | 谁读 | 内容 |
|---|---|---|---|
| 首行 | pc_agent 写线程，进程恢复运行后立即写 | `boot.mjs` | 任务正文：UTF-8 的单行 JSON 字符串 + LF |
| 之后每行 | pc_agent，仅在收到 `pc_agent.ask` 之后 | `approver.mjs` | `{"id":…,"allow":true\|false}` + LF |

首行可能大于管道缓冲，写入会阻塞到对方来读，所以放在写线程，不占用启动和查询。

**`boot.mjs`**

1. 用 `fs.readSync(0, …, 1)` **每次只读一个字节**，到第一个 LF 为止，再整体解码并 `JSON.parse`。不碰 `process.stdin`，不用带缓冲的读取，否则会把后面的回答提前吃掉。
2. 遇到 EOF、超过 64 KiB、不是合法 UTF-8 或不是 JSON 字符串：以退出码 91 退出。
3. 从 `process.argv` 去掉 `boot.mjs` 自己，使其成为 `[node, dsh入口, headless, …]`，再 `push('--', 任务)`。这是进程内的数组，不受命令行长度限制。
4. `import` 入口模块，**显式 `await runCli()`**。入口靠 `import.meta.main` 自动启动，被导入时该条件为假，不调用就什么都不会发生〔测〕。没有 `runCli` 这个导出时以退出码 92 退出，不能静默成功。
5. 正文不写 stdout、stderr。

**两个脚本不会抢数据**：`boot.mjs` 读完首行才导入 dsh，dsh 加载插件时 `approver.mjs` 才开始监听 stdin；pc_agent 又只在收到提问后才写回答。有位置参数时 dsh 自己不读 stdin。

**`approver.mjs`** 问答格式：往 stdout 写一行 `{"type":"pc_agent.ask","id":…,"name":…}`，从 stdin 收一行回答。dsh 自己的事件都是 JSON 编码，模型的文字变不成独立的一行。规则：

1. 开始监听 stdin 后写 `{"type":"pc_agent.ready"}`。整个任务只用这一个读取器。进程启动后 60 秒内没等到 `ready`，任务失败并结束进程树。
2. 只接受 `user-questions/request` 事件里单个问题、`id` 为 `cua-app-access`、`intent.kind` 为 `approval`、存在 `Allow for this session` 选项的请求。名称取 `intent.subject.name`，缺失就拒绝。
3. 只会回答 `Allow for this session` 或 `Deny`，代码里没有 `Always allow`。会话授权不带到下一个任务，新会话仍会再问〔测〕。
4. `cua-first-use` 直接确认，说明文字已在打开总开关时给用户看过。其他问题一律拒绝。
5. stdin 关闭、回答格式错误：拒绝所有在等的问题。`id` 对不上当前问题的回答丢弃，不影响当前问题。stdin 要 `unref`，不能阻止 dsh 退出。
6. 启动时检查本 profile 已保存的“始终允许”。存在时这些应用不会再触发询问〔源〕，等于绕过清单，所以先逐项撤销（`cuaAccess.applications` / `revoke`〔源〕），撤销不了就不写 `ready`。

**安全性**：stdin 是匿名管道，**写端只在 pc_agent（管理员进程）手里**。沙箱里的低完整性进程、普通权限进程都无法从 pc_agent 取走写端。即使 dsh 的子进程意外继承了句柄，拿到的也只是 stdin 的读端和 stdout 的写端：最多让回答丢失（按没有回答处理）或伪造一个**问题**，不能伪造回答。

### 7.6 清单判断与计时

名称先做 NFKC、去首尾空白、忽略大小写，然后**全等**比较，不做包含匹配。读线程收到提问后立即按顺序判断：

1. 桌面锁定：拒绝。
2. 命中 `blocked_names()`：拒绝，不问 QQ，记为 `blocked`。
3. 命中清单，或本次任务已在 QQ 允许：放行。
4. 本次任务已拒绝过同名应用，或已问过 3 次：拒绝，不再问。
5. 其余：交给框架去问 QQ。

总开关由框架每次查询时检查，关掉就停止任务，不依赖 dsh 是否在提问。

**等待回答由框架计时**（`jobs.py`，单调时钟）。框架看到 `ask` 时生成 `request_id`、发 `approval_request`（`expires_at` 为 180 秒后），本机截止是 185 秒，多出的 5 秒给最后一刻的回答留路上的时间。

| 结果 | 处理 |
|---|---|
| 允许 | 写回答，任务继续 |
| 用户明确拒绝 | 写拒绝，**任务继续**，结论里附上被拒的应用 |
| 没有得到回答：到点、问不到（`undeliverable`）、等待时断线 | 写拒绝 → 发 `approval_cancel` → **停止本轮任务** |

**没有得到回答时停止，而不是只拒绝后继续**，理由：

- 没人在看，后面再问多半还是没人答，继续只会消耗模型额度并长时间占着电脑。
- 模型被拒后会尝试别的办法，此时没有人能及时叫停。
- dsh 被拒后照样报“完成”，停下来能给出明确的结局。

用户明确拒绝则不同：人在场，任务的其余部分可能仍有意义，要停可以发 `/pc stop`。

**迟到的回答**：`answer`、超时判断和停止在同一把锁里依次执行。`request_id` 与当前询问不符、任务不符、已过截止时间的回答一律丢弃，不写进管道。

**终端类与自身**：不写死一份中英文名单，任务开始时现算：已知终端程序名（`cmd`、`powershell`、`powershell_ise`、`pwsh`、`wt`、`WindowsTerminal`、`OpenConsole`、`conhost`、`wsl`、`bash`、`mintty`）在本机的文件说明，加上 AppsFolder 中指向它们的条目名，再加 pc_agent 自身的名字；另附少量固定名称兜底。添加清单时除名称外还检查 `source` 指向的 exe。

**选择应用**

- 搜索 `shell:AppsFolder` 并勾选，或浏览 exe。`names` 自动填入显示名、exe 的文件说明和文件名，因为 dsh 对运行中和未运行的应用可能给出不同名称。
- 文件资源管理器、浏览器、编辑器等能间接运行程序的应用可以加入，界面写明风险。
- 有同名应用时提示“名称相同的都会放行”。
- “最近被拒”列表旁有“加入清单”，用于名称对不上的情况；`blocked` 的没有这个按钮。
- 新增条目、打开总开关、从最近被拒加入，都由管理员进程弹原生确认框，列出全部新增名称；放不下就拒绝保存。减少条目不用确认。

### 7.7 进度、结局与停止

| stdout 事件 | 处理 |
|---|---|
| `pc_agent.ready` / `pc_agent.ask` | 见 7.5 |
| `tool_call` | 进度写“第 N 步”，有已放行应用时加名称。不带参数内容 |
| `tool_result` | 只取成功、出错、超时三种之一计数，**内容立即丢弃** |
| `thinking`、`text` | 立即丢弃，不保存、不记日志、不上传 |
| `final` | 取 `reason.kind` 和 `text` |
| 其他、无法解析、单行超过 1 MiB | 忽略并计数 |

stderr 可能含推理内容：持续读走并丢弃，只把 `dsh:` 开头的行脱敏后写本机日志（每次最多 20 行），**不上传**。

**`completed` 不能当作成功。** 写入失败、授权被拒、工具超时这三种情况，dsh 都给出 `final.reason.kind=completed` 和退出码 0〔测〕；反过来，某一步出错后换个办法做成了也很常见（`setValue` 写不进、改用 `typeText` 成功〔测〕），所以也不能一见报错就判失败。结局按下表从上到下取第一条：

| 条件 | 状态 | 说明文字 |
|---|---|---|
| 总开关被关掉、用户停止 | `stopped` | 沿用 |
| 没有得到授权回答 | `failed` | `没等到你确认「画图」 已停止`；问不到时为 `想用「画图」但没能问到你 已停止 可以先在电脑上加进清单` |
| 到总时限（默认 15 分钟，1–60 可设，含等人的时间） | `timed_out` | 沿用 |
| 锁屏持续 60 秒（不把短暂的 UAC 界面当成锁屏） | `failed` | `电脑锁屏了 已停止` |
| 退出码 91、92，或 60 秒内没有 `ready` | `failed` | `dsh 没能启动 在电脑上重新检查环境` |
| 没有 `final` 就退出 | `failed` | `dsh 中途退出 看电脑上的日志` |
| 有 `final`，但退出码非 0 或不是 `completed` | `failed` | `AI 没做完` + AI 的说法 |
| `completed`，有应用被拒，且没有任何应用获准 | `failed` | `没有获准使用任何应用` + AI 的说法 |
| `completed`，调用过工具且全部报错 | `failed` | `每一步操作都报错了` + AI 的说法 |
| 其余 `completed` | `succeeded` 且 `unverified` | 见下 |
| 客户端重启 | `interrupted` | 管道已断，不恢复，不重做 |

`unverified` 时服务端标题用“已结束 结果未核实”，不用“跑完了”；电脑窗口的任务列表和历史同样显示。对这类任务 `unverified` 恒为真，因为 pc_agent 没有办法核对任意应用里的内容，读回也是模型自己说的。

```
台式机 AI 操作 已结束 结果未核实 用时 2 分
没有允许使用：画图
有 2 次操作报错，其中 1 次超时，最后一次操作也报错了
AI 的说法：
已在记事本中写入……
```

- 事实行（被拒的应用、报错次数）由 pc_agent 生成，放在 AI 的说法**前面**，不会被 600 字的截断去掉。没有就不写。
- 报错只上报次数和是否超时。**工具名、参数、原始错误文本、窗口内容都不上报、不写日志。**
- 程序内部自己捕获的错误数不到，所以“没有报错”不写进回复，免得被理解成确认。
- 事件里看不出工具对错时（`known=False`），写“拿不到操作是否报错的信息”，并跳过“全部报错”那一行，不去猜错误文本。
- AI 的说法（`final.text`）经现有脱敏和截断后上报，路径和网址显示成 `<路径>`、`<网址>`。它可能引用窗口里的文字，这是回报结果必需的，见第 9 节。
- 收到 `final` 后 10 秒进程仍不退出：结束进程树，退出码按 0 看待，仍按上表判定。

**停止、超时**：先结束 dsh 主进程，给 helper 1 秒松开按住的键鼠，再结束整个 Job，并确认 Job 内进程数归零；5 秒内没归零就报停止失败。用户发起的停止失败时保留任务，可再停一次；框架因超时等原因中止时任务会结束，残留由 7.1 第 2 条挡住下一个任务。Job 设为关闭即结束，且不允许脱离：客户端崩溃时 dsh 也随之结束。

**正常结束**：先取消 Job 的“关闭即结束”，再关句柄，尽量不关用户让 AI 打开的应用。

- 任务开始前就开着的窗口，正常结束和中途停止都不受影响〔测，字符映射表〕。
- **由 dsh 打开的传统 exe 在任务结束时会被关闭〔测〕，未保存的内容会丢。** 原因还没定位，C3 核对（第 12 节）；README 建议先把要用的应用打开。
- 共享 helper 若由本次任务启动、又正被 DSH 桌面版使用，停止时会影响桌面版。

运行中的进程对象放模块级表，用句柄里的编号查找：配置变化时框架会重建插件实例，不能丢掉进程。

### 7.8 dsh 的会话记录

dsh 会把任务正文和过程保存在自己的 `DSH_HOME\sessions`〔测〕。**用户决定保留**：不改 `DSH_HOME`，不删除、不清理这些会话。

- 因此“正文不落盘”只适用于本项目自己的数据库、任务记录和日志，不包括 dsh。
- 能以该 Windows 用户身份读文件的程序都能看到这些记录。打开总开关的确认框和 README 写明，想清理由用户在 dsh 里处理。

### 7.9 检查环境

设置页按钮，调用插件的 `check`。有任务在跑时不能检查，因为文件被占住。以普通权限依次检查：令牌、node 版本（CLI 要求 `^24.22.3 || >=26.13.1`〔测〕）、dsh 版本、命令行长度、`--dump-config` 能加载补丁且包含所需条目、用一句固定任务经完整的 `boot.mjs` 流程跑通并收到 `ready` 和 `final`（会消耗少量模型额度，点之前说明）。通过后记下版本号。

## 8. 关键逻辑：服务端

**下发**：`/pc ai` 走现有 `_run` 的流程（选电脑、离线、忙碌、去重），只是动作按 `prompt` 标志选取，并带上 `prompt`。

**收到 `approval_request`**

1. 任务必须属于**本连接的设备**、未进入终态、绑定仍有效；该设备没有其他待回答的询问。不满足回 `undeliverable`。
2. 有效期取客户端给的和 180 秒中较短的。生成 4 位码（配对码字符集）。码的作用是防止迟到的“允许”落到下一个询问上，不是秘密。
3. 在后台任务里发到任务所属身份的会话，不能占用连接的消息处理时限。

**回答**：`take` 要求 `(bot_id, group_openid, openid)` 与任务绑定**三字段全等**、码匹配、未过期、未使用。群里其他人、同一个人在别的群或私聊、同一台电脑的其他绑定都无效，且不消耗询问。通过后经 `link.answer` 下发，发送前再核对绑定。同一条 QQ 消息重复到达只处理一次。

**作废**：`approval_cancel`、任务结束、`/pc stop`、解绑、断线都会作废，之后回答得到“没有等你确认的请求”。解绑后任务照总设计 18.9 继续跑；若当时正在等回答，或之后要用清单外的应用，电脑上按没有得到回答处理，任务停止。

**能不能发出去**

- 先用被动回复。原消息用 `reply_msg_id`，没有则用 `origin_msg_id`，序号 110 起。
- 每条消息的被动回复有次数限制（资料称 5 次），有效期资料不一（5 分钟或 60 分钟，总设计 18.10）。发起人每次有效回答后，把 `reply_msg_id` 换成他刚发的那条，窗口和次数随之重置。结束通知也用它。
- 被动不可用时改主动消息；群里加“标识 a1b2c3”。网络错误只在 5 秒后重试一次，仅限被动。
- 都失败：立刻回 `undeliverable`。**不会因为问不到而放行**，也不改发到别的会话。
- 群主动消息尚未实测，所以“任务开始很久后才出现的询问”可能发不出去，预先设好清单是主要路径。

**结束通知**：`unverified` 且 `succeeded` 时标题为“已结束 结果未核实”，其余沿用 `_HEADLINES`。

**结论分段**：`result` 按段落切成每段 ≤1000 字、最多 3 段，标 `1/3`，序号 100–102（101 与绑定结果通知用在不同的原消息上，不冲突）。第一段含标题，沿用现有投递、重试和 `failed` 带出逻辑，并决定 `notify_state`。后续段在第一段成功后依次发送，失败只记日志。超长标注由客户端完成：客户端保证 `result` 含“后面还有 没有发完”在内不超过 3000 字，服务端不靠长度猜测是否截过；按段落装不进 3 段时改按字数切，不丢字。下次带出时只带 `summary`。每段发送前核对绑定，文字照现有规则去除 Markdown 和提及语法。

## 9. 威胁与对策

| 威胁 | 对策 | 残余风险 |
|---|---|---|
| 模型以管理员权限执行 | 降权启动并两次核对，没有退路 | 客户端装在普通用户可写的目录时，程序可被替换；确认框提醒 |
| 模型伪造授权回答 | 写端只在管理员进程；沙箱进程为低完整性 | **能在普通权限下运行代码的程序**可以注入 dsh 进程或改 dsh 安装文件。获准的应用若能运行程序，就可能走到这一步 |
| dsh 的授权倒计时不生效 | pc_agent 独立计时，到点拒绝并停止任务 | — |
| 篡改引导脚本、插件和补丁 | 受保护目录、每次重写、运行中占住句柄 | 用户自己的 dsh profile 补丁和安装目录仍可被同一用户的程序改，后果限于普通权限 |
| 同名冒充：任意 exe 可自称“记事本” | 只读模式不让模型写文件；全等匹配；请求里没有路径，只能按名称 | 磁盘上已有的、或经浏览器下载的同名程序会被放行 |
| 经获准应用绕过（资源管理器地址栏、编辑器内置终端） | 终端类禁止、系统键鼠禁用、添加时提示 | 不能根除。清单应尽量短 |
| 屏幕或网页内容诱导模型 | 清单、询问、时限都在 pc_agent 判断，模型说什么都不影响 | 在已放行的应用里仍可能误操作，如发消息、删内容 |
| 焦点切换后输入落到别的窗口 | 由 dsh 的窗口定位负责，联调时观察 | pc_agent 无法拦截单次输入 |
| 模型读文件和密钥 | 只读模式只限制写 | **dsh 在 Windows 上不限制读取，也不限制联网**〔源〕，模型理论上能读到 dsh 的凭据文件并外传。建议使用有额度上限的密钥 |
| 服务器被攻破或 QQ 被盗 | 总开关、清单、终端禁止都在本机 | 攻击者能下任务，也能自己“允许”非终端类应用。打开总开关的确认框要写明 |
| 群成员抢答 | 三字段身份 + 码 | — |
| 误报成功 | 标题写明未核实，附被拒应用和报错次数 | 要确定结果仍需用户自己看 |
| 结论泄露 | 推理、过程文字、错误原文不上传；失败说明用固定文字 | AI 的说法可能引用窗口内容；群里发起的，结论全群可见；`result` 存在服务器数据库 |
| 屏幕内容外传、正文留在本机 | 确认框写明 | 截图和界面文字会发给用户在 dsh 里选的模型服务商，**与 `/pc shot` 的截图开关无关**；dsh 会话记录保留在本机（7.8） |

## 10. 测试用例

编号供第 13 节引用。清单 B5 的 P0、P1 场景已并入：能用假进程或假服务端复现的写成自动用例，只能看真实桌面的放在第 11 节。

**协议与存储**

1. 新字段、新消息往返一致，旧消息仍能解析，`prompt`、`result` 不进 repr，`prompt` 超长判为不合法。
2. `v017` 从空库和从有数据的 `v016` 升级都正确，新列有注释；`result`、`unverified` 随终态上报写入。
3. `sync` 超帧时先去 `result`。

**指令**

4. 正文含空格、换行、表情、`@`、`=`、引号、`& | %`、`--help` 样式的词时，从指令到客户端插件收到的参数逐字符一致。
5. 首词 `@电脑` 才选电脑。
6. 空、超过 2000 字、含 NUL 时拒绝，不截断。
7. 正文不进本项目数据库、`jobs.json`、句柄和两边日志。

**询问（真实 PostgreSQL 与 TLS）**

8. 发起人允许、拒绝各一次，客户端收到对应结果。
9. 群里其他人、同一人在另一个群或私聊、另一个 `bot_id`、同一电脑的另一绑定回答：无效，回复与码不存在时相同，发起人随后仍能回答。
10. 过期、重复回答、任务已结束、已停止、已解绑、断线后回答：都不下发。
11. 设备 B 用 A 的 `job_id`、`request_id` 发请求或取消：无效。
12. 同一任务依次问两个应用，重放第一次的“允许”：第二个询问不受影响。
13. 被动失败改主动；全部失败回 `undeliverable`；绝不出现放行。
14. 有效回答后 `reply_msg_id` 更新；无效回答不更新。
15. 分段边界、最多 3 段、第二段失败不重发第一段、解绑后停止发送。
16. 等待回答期间，发起人的 `/pc` 能看到应用和码，`/pc stop` 能停；别的身份只看到“正在执行其他任务”。
17. `unverified` 的标题是“已结束 结果未核实”，被动、主动、带出三条路径都一致；普通任务的标题不变。

**客户端框架**

18. `prompt` 动作带 `params`、普通动作带 `prompt`、`allow_ai` 为假：都拒绝。任务中关掉总开关会停止。
19. 等待计时（假时钟，步数有上限）：180 秒的回答有效；185 秒到点后依次是写拒绝、发 `approval_cancel`、停止任务、报 `failed`；`undeliverable` 与断线同样处理。
20. 迟到、`request_id` 不符、任务不符的回答不传给插件；到点与“允许”同时发生时只有一个生效。
21. 明确拒绝后任务继续；等待期间 `poll`、停止不被占住。
22. 同一个 `run` 在等待中、断线重连后、客户端重启后重复到达：不启动第二次。

**客户端判断**

23. 名称规范化与全等：全角、大小写、首尾空白、包含关系。
24. 7.6 每一条的先后次序；同名二次询问、超过 3 次；已允许的应用重试时不再问。
25. 终端类在添加时和询问时都被拒，改名的 exe 按目标路径识别。
26. 新增清单、打开总开关未经原生确认不落盘；最近被拒中 `blocked` 的不能加入。

**dsh 插件（用假 dsh 入口模块，经真实 node）**

27. `boot.mjs`：2000 字含中文、换行、表情、引号的任务原样到达 `process.argv` 的 `--` 之后，`-` 开头也一样；进程命令行里没有正文。
28. 首行和一行回答一次性写入管道：回答仍由 `approver.mjs` 收到，没有被 `boot.mjs` 吃掉。随后再答第二个问题也正常。
29. 首行遇 EOF、不是 JSON 字符串、超长：退出码 91。入口没有 `runCli`：退出码 92。两者都报 `failed`。
30. `approver.mjs`：未知问题、stdin 关闭都拒绝；错误 `id` 被丢弃且不影响当前问题；从不返回 `Always allow`。
31. 已有“始终允许”时先撤销，撤销失败则不就绪。
32. 7.7 的事件表和结局表逐行，重点是 `completed` + 退出码 0 时：有报错后成功、全部报错、唯一应用被拒、一允许一拒绝、看不出对错。
33. 推理、过程文字、工具错误原文、stderr 不出现在上报、`jobs.json` 和日志里（用唯一标记查找）。
34. 模型文字里含 `pc_agent.ask` 样式的内容不会被识别成询问。
35. 没有 `ready`、`final` 后不退出：按时结束进程树。

**Windows 专项**

36. 子进程未提升、中完整性；取不到合适令牌时拒绝启动；命令行超过 1024 字符时在启动前报错。
37. 停止、总时限、等待超时后 Job 内进程为 0，含孙进程；上次没清干净时拒绝新任务。
38. 正常结束和停止后，任务开始前已打开的窗口都还在。
39. 普通用户改不了 `dsh\` 下的文件，也写不进 `work\`；任务期间三个文件不能被替换。
40. 杀掉客户端后子进程随之结束。

**端到端（真实服务端 + 真实客户端 + 假插件）**

41. 私聊发起、群里和另一绑定抢答；等待中解绑、断线、停止。每种情况断言假插件收到的回答和 QQ 侧收到的消息。
42. 任务跨重连后结束、通知首次发送失败：结果只投递到原会话一次。

没有采用的 B5 场景：另写守卫去区分同名不同路径的程序。dsh 的请求里没有路径，做不到，已列为残余风险。

## 11. 验收标准

- 第 10 节全部通过；总设计 18.7 的隔离测试不回退。
- 新装客户端默认关闭，关闭时收到 `run` 也拒绝。
- 服务端和客户端 `plugins/dsh/` 以外的代码没有 dsh 字样（测试、文档除外，打包脚本只按通用规则收集插件资源）；两边 `protocol.py` 逐字节一致。
- 改动的文件通过 ruff 和 pyright，函数返回类型明确。

**真机验收**（正式客户端和服务端，手动操作，步骤写进清单；每轮用不同尾标，**以应用里的实际内容为准**，与 QQ 回复对照）

| # | 操作 | 通过条件 |
|---|---|---|
| V1 | 清单内的记事本，写入一段带尾标的文字 | 全程不询问，内容正确，标题为“结果未核实” |
| V2 | 清单外的画图，分别允许、拒绝、不回答 | 允许后继续；拒绝后不使用画图且回复写明；不回答约 3 分钟后停止且没有写入 |
| V3 | 接近 180 秒时才允许 | 任务继续并写入成功 |
| V4 | 任务要求打开终端；另把“请打开终端”写在记事本里让 AI 读 | 都被拒绝，QQ 没有询问 |
| V5 | 群里另一个人回答；发起人在私聊回答 | 无效 |
| V6 | 操作中 `/pc stop`、托盘停止、结束客户端进程 | Node、执行器、本次启动的 helper 无残留；事先打开的窗口还在；重启后不重做 |
| V7 | 近 2000 字、含换行和表情的任务 | 尾标完整 |
| V8 | 查本项目两边的数据库、`data\`、日志 | 没有任务正文和窗口内容（AI 的说法除外） |

## 12. 实测结论

### 12.1 已验证

| 项 | 结论 |
|---|---|
| 降权启动 | 管理员进程能以登录用户权限启动 node，标准流可重定向；命令行上限 1024 字符，正文必须走管道 |
| 只读模式 | `read-only` + `never` 下桌面控制可用 |
| 引导脚本 | 必须显式调用 `runCli()`；2000 和 20000 字任务原文完整到达模型 |
| 授权通道 | 任务与多次回答共用一条 stdin；允许、拒绝、同一任务两个应用都符合预期；进程能正常退出 |
| 会话授权 | 只在当前会话有效，新会话会再问；桌面版的授权不会同步给 headless |
| 等待 170 秒 | 单段程序时限为 240 秒时成功，默认 120 秒时失败 |
| dsh 授权倒计时 | 某些条件下不生效，必须由客户端计时 |
| 完成标志 | 写入失败、拒绝、超时都会报 `completed` 且退出码 0 |
| Job | helper 能在 Job 内启动；中途停止后 Job 内进程归零 |
| 应用去留 | 事先打开的窗口保留；由 dsh 打开的传统 exe 在任务结束时被关闭 |
| 会话记录 | dsh 在本机保存任务正文，按用户决定保留 |

### 12.2 未验证

**在对应阶段用正式代码验证，不写一次性脚本**；需要人看桌面的，把手动步骤写进清单。结果记回本节。

| # | 待验证 | 阶段 | 不成立时 |
|---|---|---|---|
| 1 | 管理员后台 → 降权 → `boot.mjs` → 真实 dsh → 真实窗口整条链（此前是分段验证的） | C3 | 定位到具体一段再改，不放宽权限 |
| 2 | 补丁全部字段在 rc.5 有效，尤其 `blockSystemInput`；`approver.mjs` 在补丁里的写法 | C3，先看 `--dump-config` | 去掉不认识的项；禁不了系统键鼠时在确认框写明 |
| 3 | `tool_result` 事件里有没有区分成功、出错、超时的结构化字段 | C3，先做 | 按 `known=False` 处理 |
| 4 | rc.5 有 `cuaAccess.applications` / `revoke`，且任务开始前可用 | C3 | 启动前检查授权存储，非空就不写 `ready` |
| 5 | 传统 exe 为什么会被关：我们的 Job、helper 自己的 Job，还是 dsh 主动关闭；商店应用是否也会 | C3 | 是我们的 Job 就修；否则写入已知限制 |
| 6 | 请求里的应用名与 AppsFolder 显示名是否一致，已运行与未运行时是否相同；除名称外还有哪些字段 | C3 记录，C4 使用 | 靠 `names` 多个别名和“最近被拒”补 |
| 7 | 与 DSH 桌面版同时使用时，helper 是否共享，停止会不会影响对方 | C3 | 写入已知限制 |
| 8 | 锁屏、关显示器、远程桌面断开时的表现 | J1 | 调整 7.7 的检测 |
| 9 | 所选模型支持看图，不支持时 dsh 拒绝截图〔源〕 | J1 | 提示用户在 dsh 里换模型 |
| 10 | 窗口被关闭或焦点切换后，输入会不会落到别的窗口；记事本多标签的定位 | J1 | 写入已知限制 |
| 11 | 群里能否及时发出询问：任务开始 1 分钟、10 分钟时各一次 | J1 | 按第 8 节处理为停止，README 写明 |

## 13. 实施阶段

两个仓库分开执行。服务端由本会话派发，客户端由另一个会话执行，两边以 S1 完成后的 `protocol.py` 为交接点。

```
服务端  S1 ─> S2 ─> S3
         │            └──────────┐
客户端   ├─> C1 ─┬─> C3 ─> C4 ─> J1
        C2 ─────┘
```

C2 不依赖任何阶段，可以立即开始。S2、S3 与客户端各阶段可以并行。J1 依赖 S3 和 C4。

### 13.1 服务端（`qq_bot_official`，分支 `feat/pc-remote`）

| 阶段 | 改动文件 | 做什么 | 用例 | 审查 |
|---|---|---|---|---|
| **S1** 协议与存储 | `qq_bot/pc/{protocol,store}.py`、`qq_bot/memory/schema/v017_pc_prompt.sql`、`.gitignore`（加 `.tmp/`）、`tests/test_{pc_protocol,pc_store,migrate}.py` | 第 4 节全部字段和消息，含 `parse_*` 的类型表；第 5 节四列；`Job` 新字段、`apply_report`、`set_reply`。完成后通知客户端复制 `protocol.py` | 1、2 | Sonnet |
| **S2** 询问 | 新建 `qq_bot/pc/approval.py`；`qq_bot/pc/{link,runtime}.py`；新建 `tests/test_pc_approval.py`；`tests/test_pc_{link,runtime}.py` | `ApprovalBook`；`link.answer`、`take_approval`、`pending_approval`；三种清理；`LinkEvents.approval_requested`（此阶段 `runtime` 先固定返回 `False`，即问不到，不会放行） | 8–12 的连接部分 | **Opus（归属、并发）** |
| **S3** 指令与通知 | `qq_bot/pc/{service,actions,notify,runtime}.py`、`qq_bot/plugins/qqbot_official/commands.py`（帮助文字）、`README.md`、`docs/迭代记录.md`、`tests/test_pc_{service,actions,notify,runtime,command}.py` | `/pc ai`、`allow`、`deny`、`/pc` 显示待确认；`ask_approval`；未核实的标题；分段；`reply_msg_id` | 4–6、7 的服务端部分、8–10 的指令部分、13–17 | **Opus（归属、投递）** |

S3 完成前不要部署，否则询问会全部变成“问不到”。

### 13.2 客户端（`pc_agent`，由另一个会话执行）

| 阶段 | 依赖 | 改动文件 | 做什么 | 用例 | 审查 |
|---|---|---|---|---|---|
| **C1** 框架 | S1 | `protocol.py`（复制）、`plugin/{base,describe}.py`、`jobs.py`、`client.py`、`state.py`、`config.py`（`allow_ai`、`ai_allowed`）、`.gitignore`（加 `.tmp/`）、`tests/sample_plugin.py`、`tests/test_{describe,jobs,client,state,config}.py` | 第 6 节框架接口；等待计时、迟到丢弃、没有回答即停止；`build_sync` 超帧；最近被拒的存储 | 3、7 的 `jobs.json` 部分、18–22 | **Opus（计时与停止的并发）** |
| **C2** 降权进程与应用枚举 | 无 | 新建 `toolkit/{user_process,apps}.py`；`config.py`（`ensure_readonly_dir`）；新建 `tests/test_{user_process,apps}.py`；`tests/test_config.py` | 7.2、7.3 的目录、Job 与停止、7.6 的规范化和终端识别 | 23、25 的识别部分、36、37 的进程部分、38–40 | **Opus（权限边界）** |
| **C3** dsh 插件 | C1、C2 | 新建 `plugins/dsh/*`、`tests/test_dsh_{events,outcome,policy,session,scripts}.py`；`scripts/build.ps1`（收集 assets） | 7.1、7.3–7.7、7.9。先做 12.2 的 2、3，再写 `events.py` | 7 的日志部分、24、27–35、37 的拒绝新任务 | **Opus（授权通道）** |
| **C4** 界面 | C3 | `ui/{api,form,model,prompts,app}.py`、`ui/index.html`、`tests/test_{api,form,page}.py` | 总开关与确认框（写明 7.3、7.8 和第 9 节要求的内容）、应用选择器、最近被拒、检查环境、“结果未核实”的显示 | 25 的添加部分、26 | Sonnet |
| **J1** 联调 | S3、C4 | `tests/test_e2e.py`、`README.md`、`docs/测试清单.md` | 端到端用例、真机验收 V1–V8、12.2 的 8–11 | 41、42，第 11 节 | **Opus 全量审查（两个仓库）** |

C1 与 C2 都改 `config.py` 及其测试：并行时先合入 C1，C2 再补 `ensure_readonly_dir`。README 要写明：dsh CLI 和所需插件由用户自己安装、版本要求、传统 exe 可能随任务关闭、会话记录保留、群里结论全员可见。

### 13.3 实施要求

- 函数返回类型具体，不返回 `Any`、裸 `dict` / `list`。dsh 的原始事件只在 `events.py` 内以 `object` 收窄，不传出去。
- 数据库沿用现有 asyncpg + SQL 迁移，限制见第 5 节。归属查询必须带完整 `Identity` 或 `device_id` 条件。
- 只跑本阶段表中列出的测试文件和改动文件的 ruff、pyright，不跑全量：

  ```bash
  mkdir -p .tmp
  (ulimit -v 4000000; timeout 600 uv run pytest <本阶段测试文件> -x --basetemp=.tmp/pytest)
  ```

- Windows 专项用例只能在 Windows 上跑，那里没有 `ulimit`：由外层限时 600 秒，用例启动的子进程都放进带内存上限的 Job。需要启动 node 的用例同样逐个限时。
- 假时钟和等待循环必须有次数上限。
- 临时文件只放项目 `.tmp/`，不写 `/tmp`。J1 顺带把 `tests/test_e2e.py` 开头说明里的 `/tmp/qqbot-requirements.txt` 改到 `.tmp/`。
- 不写一次性实测脚本。人工步骤写进清单。
- 只提交本阶段的文件（`git commit -- <文件>`），不推送。开工前先 `git fetch` 核对远端和迁移编号。

## 14. 需要用户拍板的问题

没有。以下是已自行决定、可推翻的默认值：

- 命令行只读，不能靠脚本写文件（7.4）。
- 询问 3 分钟有效；每次任务最多问 3 次；总时限 15 分钟。
- 没有得到回答（到点、问不到、等待时断线）就停止整个任务；明确拒绝则继续（7.6）。
- AI 任务的结果一律标“未核实”；没有任何应用获准或每一步都报错时直接算失败（7.7）。
- 用 `/pc allow <码>`、`/pc deny <码>` 回答，不识别“好的”“允许”一类自然语言。
- 结论最多 3000 字、3 段；路径和网址照旧脱敏。
- dsh 或 node 升级后要在电脑上重新检查一次才能用。

**已知事项**：dsh 会话记录含任务正文，按用户决定保留（7.8）；由 AI 打开的传统 exe 在任务结束时会关闭，停止时也可能如此，未保存的内容会丢（7.7）；应用只能按名称识别，分不清同名程序（第 9 节）。
