"""按客户端上报的声明匹配程序和动作、解析并校验参数。纯函数。

服务端没有任何程序名单：能用什么全部来自电脑上报。这里的校验只为给用户
即时、清楚的提示，安全边界在客户端的二次校验。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol, TypeVar

from qq_bot.pc.protocol import CLOSE_ACTION, PARAM_TYPES, ActionParams, ParamValue

if TYPE_CHECKING:
    from collections.abc import Sequence

    from qq_bot.pc.protocol import ActionInfo, ParamSpec, ProgramInfo

# 位数上限：避免把超长数字串转成大整数
_INTEGER = re.compile(r"[+-]?[0-9]{1,18}")
_FULLWIDTH_EQUALS = "\uff1d"
_BOOLS = {
    "是": True,
    "否": False,
    "开": True,
    "关": False,
    "true": True,
    "false": False,
}


@dataclass(frozen=True)
class ResolvedAction:
    program: ProgramInfo
    action: ActionInfo
    params: ActionParams


@dataclass(frozen=True)
class ActionError:
    """``message`` 直接给用户看。"""

    message: str


class _Named(Protocol):
    @property
    def name(self) -> str: ...
    @property
    def title(self) -> str: ...


_NamedT = TypeVar("_NamedT", bound=_Named)


def _find(items: Sequence[_NamedT], word: str) -> _NamedT | None:
    """先按名字匹配，再按标题；不区分大小写。"""
    key = word.casefold()
    for item in items:
        if item.name.casefold() == key:
            return item
    for item in items:
        if item.title.casefold() == key:
            return item
    return None


def find_program(programs: Sequence[ProgramInfo], word: str) -> ProgramInfo | None:
    return _find(programs, word)


def needs_update(action: ActionInfo) -> bool:
    """带有本版本不认识的参数类型。"""
    return any(spec.type not in PARAM_TYPES for spec in action.params)


def _default_action(program: ProgramInfo) -> ActionInfo | ActionError:
    for action in program.actions:
        if action.default:
            return action
    if len(program.actions) == 1:
        return program.actions[0]
    if not program.actions:
        return ActionError(f"{program.name} 没有开启任何动作 先在电脑上开启")
    names = " ".join(action.name for action in program.actions)
    return ActionError(f"{program.name} 要写动作 可选 {names}")


def _use_ai(program: ProgramInfo, action: ActionInfo) -> ActionError:
    return ActionError(
        f"{program.name} 的 {action.title} 只接受整句话 用 /pc ai <一句话>"
    )


def _int_hint(spec: ParamSpec) -> str:
    if spec.min is not None and spec.max is not None:
        return f"{spec.min} 到 {spec.max} 的整数"
    if spec.min is not None:
        return f"不小于 {spec.min} 的整数"
    if spec.max is not None:
        return f"不大于 {spec.max} 的整数"
    return "整数"


def value_hint(spec: ParamSpec) -> str:
    """给 ``/pc help`` 和错误提示用的取值说明。"""
    if spec.type == "int":
        return _int_hint(spec)
    if spec.type == "bool":
        return "是 否"
    return " ".join(choice.title for choice in spec.choices)


def _convert(spec: ParamSpec, raw: str) -> ParamValue | ActionError:  # noqa: PLR0911
    if spec.type == "int":
        if _INTEGER.fullmatch(raw):
            number = int(raw)
            if (spec.min is None or number >= spec.min) and (
                spec.max is None or number <= spec.max
            ):
                return number
        return ActionError(f"{spec.title} 要填 {value_hint(spec)}")
    if spec.type == "bool":
        flag = _BOOLS.get(raw.casefold())
        if flag is None:
            return ActionError(f"{spec.title} 只能填 {value_hint(spec)}")
        return flag
    key = raw.casefold()
    for choice in spec.choices:
        if choice.value.casefold() == key:
            return choice.value
    for choice in spec.choices:
        if choice.title.casefold() == key:
            return choice.value
    return ActionError(f"{spec.title} 只能选 {value_hint(spec)}")


def _params(
    program: ProgramInfo, action: ActionInfo, words: list[str]
) -> ActionParams | ActionError:
    params: ActionParams = {}
    for word in words:
        key, separator, raw = word.replace(_FULLWIDTH_EQUALS, "=").partition("=")
        if not separator:
            return ActionError(f"看不懂 {word} 参数要写成 名字=值")
        spec = _find(action.params, key)
        if spec is None:
            return ActionError(
                f"{program.name} 没有 {key} 这个参数 发 /pc help {program.name} 看用法"
            )
        if spec.name in params:
            return ActionError(f"{spec.title} 写了两遍")
        value = _convert(spec, raw)
        if isinstance(value, ActionError):
            return value
        params[spec.name] = value
    for spec in action.params:
        if spec.required and spec.name not in params:
            return ActionError(f"缺少 {spec.title} 发 /pc help {program.name} 看用法")
    return params


def resolve(  # noqa: C901, PLR0911
    programs: tuple[ProgramInfo, ...], words: list[str]
) -> ResolvedAction | ActionError:
    """``words`` 是 ``<程序> [动作] [参数=值 ...]``，不含 ``@电脑``。"""
    if not words:
        return ActionError("要写程序名 /pc run <程序>")
    program = find_program(programs, words[0])
    if program is None:
        return ActionError(f"没有 {words[0]} 这个程序")
    rest = words[1:]
    if rest and "=" not in rest[0] and _FULLWIDTH_EQUALS not in rest[0]:
        action = _find(program.actions, rest[0])
        if action is None:
            if program.actions and all(item.prompt for item in program.actions):
                return _use_ai(program, program.actions[0])
            names = " ".join(item.name for item in program.actions) or "无"
            return ActionError(f"{program.name} 没有 {rest[0]} 这个动作 可选 {names}")
        rest = rest[1:]
    else:
        chosen = _default_action(program)
        if isinstance(chosen, ActionError):
            return chosen
        # 关闭只能显式点名或走 /pc stop，不能因为“没写动作”被默认选中
        if chosen.instant and chosen.name == CLOSE_ACTION:
            return ActionError(f"{program.name} 要关掉它请发 /pc stop {program.name}")
        action = chosen
    if action.prompt:
        return _use_ai(program, action)
    if needs_update(action):
        return ActionError(f"{program.name} 的 {action.title} 需要更新机器人才能用")
    params = _params(program, action, rest)
    if isinstance(params, ActionError):
        return params
    return ResolvedAction(program, action, params)
