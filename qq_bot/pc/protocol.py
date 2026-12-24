"""电脑连接协议（版本 1）。

服务端与客户端 ``pc_agent`` 的唯一来源，客户端原样复制本文件，
因此这里只能依赖标准库和 pydantic。

约定：忽略不认识的字段和 ``type``；加可选字段不升版本。
"""

from __future__ import annotations

import base64
import binascii
import json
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
    model_validator,
)

PROTOCOL_VERSION = 1
SUPPORTED_PROTOCOLS = frozenset({PROTOCOL_VERSION})
LINK_PATH = "/pc/link"
MAX_FRAME_BYTES = 64 * 1024
BIND_PREFIX = "QQPC1-"

MAX_NAME_LENGTH = 16
MAX_PROGRAMS = 50
MAX_ACTIONS = 20
MAX_PARAMS = 10
DETAIL_LIMIT = 200
SUMMARY_LIMIT = 600
TITLE_LIMIT = 64
NOTE_LIMIT = 200
CHOICE_VALUE_LIMIT = 64
MAX_JOB_ID_LENGTH = 64
# 截图整图是 JPEG，分块传
MAX_SHOT_BYTES = 1024 * 1024
MAX_SHOT_CHUNKS = 32
MAX_SHOT_CHUNK_BYTES = 32 * 1024
PARAM_TYPES = ("int", "bool", "choice")

_MAX_DEVICE_ID = 2**63 - 1
_MAX_SEQ = 2**31 - 1
_MAX_TIMESTAMP = 1e11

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


class CloseCode(IntEnum):
    BAD_MESSAGE = 4400
    UNAUTHORIZED = 4401
    UNSUPPORTED_PROTOCOL = 4406
    REPLACED = 4409
    TOO_MANY = 4429
    UNAVAILABLE = 1013


class ProtocolError(ValueError):
    """消息或绑定串不合法。异常文字不含原文，可以写日志。"""


def _check_display_name(value: str) -> str:
    if not 1 <= len(value) <= MAX_NAME_LENGTH or any(
        ch.isspace() or not ch.isprintable() for ch in value
    ):
        msg = "名字要 1 到 16 个字符且不含空白和控制字符"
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


def _clip_title(value: str) -> str:
    return _clip(value, TITLE_LIMIT)


def _clip_note(value: str) -> str:
    return _clip(value, NOTE_LIMIT)


def _clip_choice_value(value: str) -> str:
    return _clip(value, CHOICE_VALUE_LIMIT)


Title = Annotated[str, AfterValidator(_clip_title)]
DeviceName = Annotated[str, AfterValidator(_check_display_name)]
ProgramName = Annotated[str, AfterValidator(_check_program_name)]
Identifier = Annotated[str, Field(pattern=r"^[a-z0-9_]{1,32}$")]
DeviceId = Annotated[int, Field(ge=1, le=_MAX_DEVICE_ID)]
Timestamp = Annotated[float, Field(ge=0, le=_MAX_TIMESTAMP, allow_inf_nan=False)]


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
    params: list[ParamSpec] = Field(default_factory=list, max_length=MAX_PARAMS)


class ProgramInfo(_Model):
    name: ProgramName
    title: Title
    ready: bool
    note: Annotated[str, AfterValidator(_clip_note)]
    actions: list[ActionInfo] = Field(default_factory=list, max_length=MAX_ACTIONS)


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


class JobReport(_Model):
    job_id: Annotated[str, Field(max_length=MAX_JOB_ID_LENGTH)]
    program: str
    action: str
    state: JobState
    detail: Annotated[str, AfterValidator(_clip_detail)] = ""
    summary: Annotated[str, AfterValidator(_clip_summary)] = ""
    # 从 1 开始递增；服务端只接受比已保存值大的序号
    seq: int = Field(ge=1, le=_MAX_SEQ)
    started_at: Timestamp
    finished_at: Timestamp | None = None
    attachments: list[Attachment] = Field(default_factory=list)


# ── 客户端 → 服务端 ────────────────────────────────────────


class Bind(_Model):
    type: Literal["bind"] = "bind"
    protocol: int
    code: str
    name: DeviceName
    client_version: str


class Auth(_Model):
    type: Literal["auth"] = "auth"
    protocol: int
    device_id: DeviceId
    token: str
    client_version: str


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


ClientMessage = (
    Bind | Auth | Sync | Programs | RunResult | JobUpdate | Event | ShotData | ShotError
)


# ── 服务端 → 客户端 ────────────────────────────────────────


class Bound(_Model):
    type: Literal["bound"] = "bound"
    device_id: DeviceId
    token: str
    name: str
    owner_hint: str


class Ready(_Model):
    type: Literal["ready"] = "ready"
    server_time: Timestamp
    name: str


class Run(_Model):
    type: Literal["run"] = "run"
    job_id: str
    program: str
    action: str
    params: ActionParams
    expires_at: Timestamp


class Stop(_Model):
    type: Literal["stop"] = "stop"
    job_id: str


class Shot(_Model):
    type: Literal["shot"] = "shot"
    request_id: str
    expires_at: Timestamp


class JobAck(_Model):
    type: Literal["job_ack"] = "job_ack"
    job_id: str
    seq: int


class Unbound(_Model):
    type: Literal["unbound"] = "unbound"


class ErrorMessage(_Model):
    type: Literal["error"] = "error"
    code: str
    message: str


ServerMessage = Bound | Ready | Run | Stop | Shot | JobAck | Unbound | ErrorMessage


class UnknownMessage(_Model):
    """不认识的 ``type``：调用方记日志后丢弃。"""

    type: str


_CLIENT_TYPES: dict[str, type[ClientMessage]] = {
    "bind": Bind,
    "auth": Auth,
    "sync": Sync,
    "programs": Programs,
    "run_result": RunResult,
    "job_update": JobUpdate,
    "event": Event,
    "shot_data": ShotData,
    "shot_error": ShotError,
}
_SERVER_TYPES: dict[str, type[ServerMessage]] = {
    "bound": Bound,
    "ready": Ready,
    "run": Run,
    "stop": Stop,
    "shot": Shot,
    "job_ack": JobAck,
    "unbound": Unbound,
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
    # 只带出错位置，不带输入值：消息里可能有令牌或绑定码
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


# ── 绑定串 ────────────────────────────────────────────────


class BindPayload(_Model):
    """绑定串内容：地址、证书指纹、绑定码。"""

    a: str = Field(min_length=1)
    f: str = Field(min_length=1)
    c: str = Field(min_length=1)


def decode_bind_string(text: str) -> BindPayload:
    """还原绑定串；格式不对时抛 ``ProtocolError``。"""
    value = text.strip()
    if not value.startswith(BIND_PREFIX):
        msg = "不是绑定串"
        raise ProtocolError(msg)
    body = value[len(BIND_PREFIX) :]
    try:
        raw = base64.b64decode(
            body + "=" * (-len(body) % 4), altchars=b"-_", validate=True
        )
        return BindPayload.model_validate_json(raw)
    except (binascii.Error, ValueError):
        msg = "绑定串不完整或已损坏"
        raise ProtocolError(msg) from None
