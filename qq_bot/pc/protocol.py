"""电脑连接协议（版本 2）。

服务端与客户端 ``pc_agent`` 的唯一来源，客户端原样复制本文件，
因此这里只能依赖标准库和 pydantic。

约定：忽略不认识的字段和 ``type``；加可选字段不升版本。
"""

from __future__ import annotations

import base64
import binascii
import json
import re
from datetime import date
from enum import Enum, IntEnum
from typing import Annotated, Literal

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictInt,
    StrictStr,
    ValidationError,
    ValidatorFunctionWrapHandler,
    WrapValidator,
    model_validator,
)

PROTOCOL_VERSION = 2
SUPPORTED_PROTOCOLS = frozenset({PROTOCOL_VERSION})
LINK_PATH = "/pc/link"
MAX_FRAME_BYTES = 64 * 1024
SERVER_PREFIX = "QQPCS-"

# 配对码：去掉容易混淆的 0 O 1 I L；客户端按四位一组加 - 显示
PAIR_CODE_ALPHABET = "23456789ABCDEFGHJKMNPQRSTUVWXYZ"
PAIR_CODE_LENGTH = 8
# 尾号是 openid 的后几位，只用于显示和核对
TAIL_LENGTH = 6
# 一台电脑的绑定上限
MAX_BINDINGS = 20

# error.code：登记太频繁或未绑定的电脑太多，随后以 4429 关闭
REGISTER_LIMITED = "register_limited"
# run_result.code：电脑上已有任务在跑
BUSY_CODE = "busy"
# 约定的动作名：/pc stop <程序> 调用它
CLOSE_ACTION = "close"

MAX_NAME_LENGTH = 16
MAX_PROGRAMS = 50
MAX_ACTIONS = 20
MAX_PARAMS = 10
DETAIL_LIMIT = 200
SUMMARY_LIMIT = 600
TITLE_LIMIT = 64
NOTE_LIMIT = 200
CHOICE_VALUE_LIMIT = 64
# 整句任务的上限（码点数）；超出判为不合法，不截断
PROMPT_LIMIT = 2000
RESULT_LIMIT = 3000
MAX_REQUEST_ID_LENGTH = 64
MAX_JOB_ID_LENGTH = 64
# 截图整图是 JPEG，分块传
MAX_SHOT_BYTES = 1024 * 1024
MAX_SHOT_CHUNKS = 32
MAX_SHOT_CHUNK_BYTES = 32 * 1024
MAX_JOB_DURATION_MS = 86_400_000
MAX_USAGE_BUCKETS = 8
MAX_USAGE_LABEL_LENGTH = 64
PARAM_TYPES = ("int", "bool", "choice")

_MAX_ID = 2**63 - 1
_MAX_SEQ = 2**31 - 1
_MAX_TIMESTAMP = 1e11
_MAX_USAGE_COUNT = _MAX_SEQ

ParamValue = StrictBool | StrictInt | StrictStr
ActionParams = dict[str, ParamValue]


class JobState(str, Enum):
    """任务状态。``pending``、``rejected``、``lost`` 只由服务端写。"""

    PENDING = "pending"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    TIMED_OUT = "timed_out"
    STOPPED = "stopped"
    INTERRUPTED = "interrupted"
    REJECTED = "rejected"
    LOST = "lost"

    @property
    def is_terminal(self) -> bool:
        return self not in (JobState.PENDING, JobState.RUNNING)


class BindingKind(str, Enum):
    """绑定身份所在的会话类型。"""

    PRIVATE = "private"
    GROUP = "group"


class ApprovalDecision(str, Enum):
    """对一次询问的回答；``undeliverable`` 表示没能问到用户。"""

    ALLOW = "allow"
    DENY = "deny"
    UNDELIVERABLE = "undeliverable"


class CloseCode(IntEnum):
    BAD_MESSAGE = 4400
    UNAUTHORIZED = 4401
    UNSUPPORTED_PROTOCOL = 4406
    REPLACED = 4409
    TOO_MANY = 4429
    UNAVAILABLE = 1013


class ProtocolError(ValueError):
    """消息或服务器串不合法。异常文字不含原文，可以写日志。"""


def _check_display_name(value: str) -> str:
    if not 1 <= len(value) <= MAX_NAME_LENGTH or any(
        ch.isspace() or not ch.isprintable() for ch in value
    ):
        msg = "名字要 1 到 16 个字符且不含空白和控制字符"
        raise ValueError(msg)
    return value


def _check_device_name(value: str) -> str:
    _check_display_name(value)
    # 指令里用 @电脑名 指定电脑，名字里带 @ 会认错
    if "@" in value or "\uff20" in value:
        msg = "电脑名不能含 @（半角和全角都不行）"
        raise ValueError(msg)
    return value


def _check_program_name(value: str) -> str:
    _check_display_name(value)
    if "@" in value or "=" in value:
        msg = "程序名不能含 @ 或 ="
        raise ValueError(msg)
    return value


def _clip(value: str, limit: int) -> str:
    # NUL 和孤立代理项无法写入数据库
    text = value.replace("\x00", "").encode("utf-8", "replace").decode("utf-8")
    return text[:limit]


def _clip_detail(value: str) -> str:
    return _clip(value, DETAIL_LIMIT)


def _clip_summary(value: str) -> str:
    return _clip(value, SUMMARY_LIMIT)


def _clip_result(value: str) -> str:
    return _clip(value, RESULT_LIMIT)


def _clip_title(value: str) -> str:
    return _clip(value, TITLE_LIMIT)


def _clip_note(value: str) -> str:
    return _clip(value, NOTE_LIMIT)


def _clip_choice_value(value: str) -> str:
    return _clip(value, CHOICE_VALUE_LIMIT)


Title = Annotated[str, AfterValidator(_clip_title)]
DeviceName = Annotated[str, AfterValidator(_check_device_name)]
ProgramName = Annotated[str, AfterValidator(_check_program_name)]
Identifier = Annotated[str, Field(pattern=r"^[a-z0-9_]{1,32}$")]
DeviceId = Annotated[int, Field(ge=1, le=_MAX_ID)]
BindingId = Annotated[int, Field(ge=1, le=_MAX_ID)]
Timestamp = Annotated[float, Field(ge=0, le=_MAX_TIMESTAMP, allow_inf_nan=False)]
JobId = Annotated[str, Field(max_length=MAX_JOB_ID_LENGTH)]
RequestId = Annotated[str, Field(min_length=1, max_length=MAX_REQUEST_ID_LENGTH)]


class _Model(BaseModel):
    model_config = ConfigDict(extra="ignore")


# ── 公共结构 ──────────────────────────────────────────────


class Choice(_Model):
    value: Annotated[str, AfterValidator(_clip_choice_value)]
    title: Title


class ParamSpec(_Model):
    name: Identifier
    title: Title
    type: str
    required: bool
    default: ParamValue | None = None
    min: StrictInt | None = None
    max: StrictInt | None = None
    choices: list[Choice] = Field(default_factory=list)

    @model_validator(mode="before")
    @classmethod
    def _strip_unknown_type(cls, data: object) -> object:
        # 新版本的参数类型可能带别的取值形状，丢掉它们，不让整条消息失败
        if isinstance(data, dict) and data.get("type") not in PARAM_TYPES:
            dropped = ("default", "min", "max", "choices")
            return {k: v for k, v in data.items() if k not in dropped}
        return data


class ActionInfo(_Model):
    name: Identifier
    title: Title
    description: str
    default: bool
    # 做完即返回：不占任务位置，服务端不写任务记录
    instant: bool = False
    params: list[ParamSpec] = Field(default_factory=list, max_length=MAX_PARAMS)
    # 接受整句话（走 Run.prompt），这类动作不接受 params
    prompt: bool = False


class ProgramInfo(_Model):
    name: ProgramName
    title: Title
    ready: bool
    note: Annotated[str, AfterValidator(_clip_note)]
    actions: list[ActionInfo] = Field(default_factory=list, max_length=MAX_ACTIONS)
    # None：不支持识别，或这次没查出来
    running: bool | None = None
    # 由哪些绑定启动；空表示手动打开。不设上限：校验失败会断开连接
    opened_by: list[BindingId] = Field(default_factory=list)


def _check_unique_programs(programs: list[ProgramInfo]) -> list[ProgramInfo]:
    if len({p.name.casefold() for p in programs}) != len(programs):
        msg = "程序名重复"
        raise ValueError(msg)
    return programs


ProgramList = Annotated[
    list[ProgramInfo],
    Field(max_length=MAX_PROGRAMS),
    AfterValidator(_check_unique_programs),
]


class Attachment(_Model):
    id: str
    name: str
    mime: str
    size: int
    sha256: str


_HOUR_UTC_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2}T(?:[01]\d|2[0-3]):00:00Z$",
    re.ASCII,
)
_DurationMs = Annotated[StrictInt, Field(ge=0, le=MAX_JOB_DURATION_MS)]
_UsageCount = Annotated[StrictInt, Field(ge=0, le=_MAX_ID)]
_UsageSteps = Annotated[StrictInt, Field(ge=0, le=_MAX_USAGE_COUNT)]


def _check_hour_utc(value: str | None) -> str | None:
    if value is None:
        return None
    if not _HOUR_UTC_RE.fullmatch(value):
        msg = "hour_utc 必须是 YYYY-MM-DDTHH:00:00Z"
        raise ValueError(msg)
    try:
        date.fromisoformat(value[:10])
    except ValueError:
        msg = "hour_utc 日期不合法"
        raise ValueError(msg) from None
    return value


def _ignore_invalid_extension(
    value: object, handler: ValidatorFunctionWrapHandler
) -> object:
    # 扩展字段损坏时只丢弃该字段，保留任务状态和结果
    try:
        return handler(value)
    except ValidationError:
        return None


class UsageBucket(BaseModel):
    """按提供方、模型和 UTC 整点分组的用量桶。"""

    model_config = ConfigDict(extra="forbid", strict=True)

    provider: Annotated[
        StrictStr,
        Field(max_length=MAX_USAGE_LABEL_LENGTH, pattern=r"^[A-Za-z0-9._:/-]*$"),
    ]
    model: Annotated[
        StrictStr,
        Field(max_length=MAX_USAGE_LABEL_LENGTH, pattern=r"^[A-Za-z0-9._:/-]*$"),
    ]
    hour_utc: Annotated[str | None, AfterValidator(_check_hour_utc)]
    input_uncached: _UsageCount | None = None
    input_cached: _UsageCount | None = None
    cache_write: _UsageCount | None = None
    output: _UsageCount | None = None
    total: _UsageCount

    @model_validator(mode="after")
    def _check_splits(self) -> UsageBucket:
        parts = (
            self.input_uncached,
            self.input_cached,
            self.cache_write,
            self.output,
        )
        known = [value for value in parts if value is not None]
        known_sum = sum(known)
        if known_sum > self.total:
            msg = "已知拆分之和不能大于总量"
            raise ValueError(msg)
        if all(value is not None for value in parts) and known_sum != self.total:
            msg = "拆分齐全时之和必须等于总量"
            raise ValueError(msg)
        return self


class JobUsage(BaseModel):
    """任务用量汇总；拒绝未知字段，避免客户端报价混入。"""

    model_config = ConfigDict(extra="forbid", strict=True)

    version: Annotated[StrictInt, Field(ge=1, le=1)]
    coverage: Literal["complete", "partial", "unknown"]
    steps_seen: _UsageSteps
    steps_counted: _UsageSteps
    buckets: list[UsageBucket] = Field(max_length=MAX_USAGE_BUCKETS)

    @model_validator(mode="after")
    def _check_usage(self) -> JobUsage:
        if self.steps_counted > self.steps_seen:
            msg = "steps_counted 不能大于 steps_seen"
            raise ValueError(msg)
        if self.coverage == "complete" and self.steps_counted != self.steps_seen:
            msg = "complete 时 steps_counted 必须等于 steps_seen"
            raise ValueError(msg)
        if self.coverage == "unknown" and self.steps_counted != 0:
            msg = "unknown 时 steps_counted 必须为零"
            raise ValueError(msg)
        if self.steps_counted == 0:
            if self.buckets:
                msg = "steps_counted 为零时桶必须为空"
                raise ValueError(msg)
        elif not self.buckets or len(self.buckets) > self.steps_counted:
            msg = "桶数必须在 1 到 steps_counted 之间"
            raise ValueError(msg)
        if sum(bucket.total for bucket in self.buckets) > _MAX_ID:
            msg = "所有桶总量合计超出上限"
            raise ValueError(msg)
        keys = [
            (bucket.provider, bucket.model, bucket.hour_utc) for bucket in self.buckets
        ]
        if len(set(keys)) != len(keys):
            msg = "用量桶重复"
            raise ValueError(msg)
        return self


class JobReport(_Model):
    job_id: JobId
    program: str
    action: str
    state: JobState
    detail: Annotated[str, AfterValidator(_clip_detail)] = ""
    summary: Annotated[str, AfterValidator(_clip_summary)] = ""
    # 从 1 开始递增；服务端只接受比已保存值大的序号
    seq: int = Field(ge=1, le=_MAX_SEQ)
    started_at: Timestamp
    finished_at: Timestamp | None = None
    # 完整结论，summary 只是开头；可能引用屏幕内容，不进 repr
    result: Annotated[str, AfterValidator(_clip_result)] = Field(default="", repr=False)
    # 程序自称完成，但没有核实过结果
    unverified: bool = False
    attachments: list[Attachment] = Field(default_factory=list)
    # 扩展字段无效时各自降级为 None，保留任务终态与结果
    duration_ms: Annotated[
        _DurationMs | None,
        WrapValidator(_ignore_invalid_extension),
    ] = None
    usage: Annotated[
        JobUsage | None,
        WrapValidator(_ignore_invalid_extension),
    ] = None


class BindingInfo(_Model):
    """电脑上的一条绑定。完整 openid 不下发，只有尾号。"""

    binding_id: BindingId
    kind: BindingKind
    tail: str
    group_tail: str | None = None
    bound_at: Timestamp


class Source(_Model):
    """指令来自哪个身份；客户端只用来显示和记日志，不作为放行依据。"""

    kind: BindingKind
    tail: str


# ── 客户端 → 服务端 ────────────────────────────────────────


class Register(_Model):
    """首条消息（与 ``auth`` 二选一）：登记一台还没有凭证的电脑。"""

    type: Literal["register"] = "register"
    protocol: int
    name: DeviceName
    client_version: str


class Auth(_Model):
    type: Literal["auth"] = "auth"
    protocol: int
    device_id: DeviceId
    token: str = Field(repr=False)
    client_version: str


class PairRequest(_Model):
    """要一个新的配对码；旧码和待确认的请求随之作废。``sync`` 之后可发。"""

    type: Literal["pair_request"] = "pair_request"


class BindConfirm(_Model):
    """电脑前的人对 ``bind_pending`` 的回答。"""

    type: Literal["bind_confirm"] = "bind_confirm"
    request_id: str
    accept: StrictBool


class Unbind(_Model):
    """在电脑上移除一条绑定。``sync`` 之后可发；结果看下一条 ``bindings``。"""

    type: Literal["unbind"] = "unbind"
    binding_id: BindingId


class Sync(_Model):
    type: Literal["sync"] = "sync"
    programs: ProgramList
    jobs: list[JobReport]
    # 本机是否开启了截屏；旧客户端没有这个字段即不支持
    screenshot: bool = False


class Programs(_Model):
    type: Literal["programs"] = "programs"
    programs: ProgramList
    screenshot: bool = False


class RunResult(_Model):
    type: Literal["run_result"] = "run_result"
    job_id: str
    accepted: bool
    code: str | None = None
    message: Annotated[str, AfterValidator(_clip_summary)]


class JobUpdate(_Model):
    type: Literal["job_update"] = "job_update"
    job: JobReport


class Event(_Model):
    type: Literal["event"] = "event"
    event_id: str
    program: str
    title: str
    text: str
    at: Timestamp


class ShotData(_Model):
    """截图的一块：按 ``index`` 从 0 依次发，``data`` 是 base64。"""

    type: Literal["shot_data"] = "shot_data"
    request_id: str
    index: int
    total: int
    # 不进 repr：屏幕内容不能出现在日志里
    data: str = Field(repr=False)


class ShotError(_Model):
    """没有截到图；``message`` 给用户看。"""

    type: Literal["shot_error"] = "shot_error"
    request_id: str
    message: Annotated[str, AfterValidator(_clip_note)]


class ApprovalRequest(_Model):
    """任务要用清单外的应用，请用户在 QQ 上回答。"""

    type: Literal["approval_request"] = "approval_request"
    request_id: RequestId
    job_id: JobId
    subject: Title
    # 服务端时间
    expires_at: Timestamp


class ApprovalCancel(_Model):
    """任务结束或超时，询问作废。"""

    type: Literal["approval_cancel"] = "approval_cancel"
    request_id: RequestId


ClientMessage = (
    Register
    | Auth
    | PairRequest
    | BindConfirm
    | Unbind
    | Sync
    | Programs
    | RunResult
    | JobUpdate
    | Event
    | ShotData
    | ShotError
    | ApprovalRequest
    | ApprovalCancel
)


# ── 服务端 → 客户端 ────────────────────────────────────────


class Registered(_Model):
    """登记成功；服务端随后以 1000 关闭，客户端改用 ``auth`` 连接。"""

    type: Literal["registered"] = "registered"
    device_id: DeviceId
    token: str = Field(repr=False)
    name: str


class PairCode(_Model):
    type: Literal["pair_code"] = "pair_code"
    code: str = Field(repr=False)
    expires_at: Timestamp


class PairRefused(_Model):
    """这次不给配对码；连接不断。"""

    type: Literal["pair_refused"] = "pair_refused"
    message: str
    retry_after: Annotated[int, Field(ge=0)]


class BindPending(_Model):
    """有人用了配对码，等本机确认。"""

    type: Literal["bind_pending"] = "bind_pending"
    request_id: str
    kind: BindingKind
    tail: str
    group_tail: str | None = None
    expires_at: Timestamp


class BindResult(_Model):
    """一次确认的最终结果，含超时和作废。"""

    type: Literal["bind_result"] = "bind_result"
    request_id: str
    ok: bool
    message: str


class Bindings(_Model):
    """本机全部绑定：鉴权后发一次，每次变化再发全量。"""

    type: Literal["bindings"] = "bindings"
    bindings: list[BindingInfo] = Field(max_length=MAX_BINDINGS)


class Ready(_Model):
    type: Literal["ready"] = "ready"
    server_time: Timestamp
    name: str


class Run(_Model):
    # 服务端构造时超长会抛错，异常文字里不能带出正文
    model_config = ConfigDict(extra="ignore", hide_input_in_errors=True)

    type: Literal["run"] = "run"
    job_id: str
    program: str
    action: str
    params: ActionParams
    # 整句任务原文，不进 repr
    prompt: str | None = Field(default=None, max_length=PROMPT_LIMIT, repr=False)
    expires_at: Timestamp
    source: Source
    # 下发指令的绑定；客户端关闭程序前核对
    binding_id: BindingId


class Stop(_Model):
    type: Literal["stop"] = "stop"
    job_id: str
    source: Source


class Shot(_Model):
    type: Literal["shot"] = "shot"
    request_id: str
    expires_at: Timestamp
    source: Source


class ApprovalResult(_Model):
    type: Literal["approval_result"] = "approval_result"
    request_id: RequestId
    job_id: JobId
    decision: ApprovalDecision
    source: Source


class JobAck(_Model):
    type: Literal["job_ack"] = "job_ack"
    job_id: str
    seq: int


class ErrorMessage(_Model):
    type: Literal["error"] = "error"
    code: str
    message: str


ServerMessage = (
    Registered
    | Ready
    | PairCode
    | PairRefused
    | BindPending
    | BindResult
    | Bindings
    | Run
    | Stop
    | Shot
    | ApprovalResult
    | JobAck
    | ErrorMessage
)


class UnknownMessage(_Model):
    """不认识的 ``type``：调用方记日志后丢弃。"""

    type: str


_CLIENT_TYPES: dict[str, type[ClientMessage]] = {
    "register": Register,
    "auth": Auth,
    "pair_request": PairRequest,
    "bind_confirm": BindConfirm,
    "unbind": Unbind,
    "sync": Sync,
    "programs": Programs,
    "run_result": RunResult,
    "job_update": JobUpdate,
    "event": Event,
    "shot_data": ShotData,
    "shot_error": ShotError,
    "approval_request": ApprovalRequest,
    "approval_cancel": ApprovalCancel,
}
_SERVER_TYPES: dict[str, type[ServerMessage]] = {
    "registered": Registered,
    "ready": Ready,
    "pair_code": PairCode,
    "pair_refused": PairRefused,
    "bind_pending": BindPending,
    "bind_result": BindResult,
    "bindings": Bindings,
    "run": Run,
    "stop": Stop,
    "shot": Shot,
    "approval_result": ApprovalResult,
    "job_ack": JobAck,
    "error": ErrorMessage,
}


def _load_object(text: str | bytes) -> tuple[str, dict[str, object]]:
    try:
        data = json.loads(text)
    except (ValueError, RecursionError):
        msg = "不是合法的 JSON"
        raise ProtocolError(msg) from None
    if not isinstance(data, dict) or not isinstance(data.get("type"), str):
        msg = "缺少 type"
        raise ProtocolError(msg)
    return data["type"], data


def _validation_error(kind: str, error: ValidationError) -> ProtocolError:
    # 只带出错位置，不带输入值：消息里可能有令牌或配对码
    places = ", ".join(
        ".".join(str(part) for part in item["loc"]) for item in error.errors()[:3]
    )
    return ProtocolError(f"{kind} 消息不合法: {places}")


def parse_client_message(text: str | bytes) -> ClientMessage | UnknownMessage:
    """解析客户端发来的一帧；不合法时抛 ``ProtocolError``。"""
    kind, data = _load_object(text)
    model = _CLIENT_TYPES.get(kind)
    if model is None:
        return UnknownMessage(type=kind)
    try:
        return model.model_validate(data)
    except ValidationError as error:
        raise _validation_error(kind, error) from None


def parse_server_message(text: str | bytes) -> ServerMessage | UnknownMessage:
    """解析服务端发来的一帧；不合法时抛 ``ProtocolError``。"""
    kind, data = _load_object(text)
    model = _SERVER_TYPES.get(kind)
    if model is None:
        return UnknownMessage(type=kind)
    try:
        return model.model_validate(data)
    except ValidationError as error:
        raise _validation_error(kind, error) from None


# ── 服务器串 ──────────────────────────────────────────────


class ServerAddress(_Model):
    """服务器串内容：地址、证书指纹。对所有人相同，不是秘密。"""

    a: str = Field(min_length=1)
    f: str = Field(min_length=1)


def encode_server_string(address: str, fingerprint: str) -> str:
    """整体编码，避免日志和界面里出现明文 IP 和端口。"""
    payload = ServerAddress(a=address, f=fingerprint).model_dump_json()
    encoded = base64.urlsafe_b64encode(payload.encode("utf-8")).decode("ascii")
    return SERVER_PREFIX + encoded.rstrip("=")


def decode_server_string(text: str) -> ServerAddress:
    """还原服务器串；格式不对时抛 ``ProtocolError``。"""
    value = text.strip()
    if not value.startswith(SERVER_PREFIX):
        msg = "不是服务器串"
        raise ProtocolError(msg)
    body = value[len(SERVER_PREFIX) :]
    try:
        raw = base64.b64decode(
            body + "=" * (-len(body) % 4), altchars=b"-_", validate=True
        )
        return ServerAddress.model_validate_json(raw)
    except (binascii.Error, ValueError):
        msg = "服务器串不完整或已损坏"
        raise ProtocolError(msg) from None
