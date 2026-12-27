"""声明匹配与参数校验：全部由一份虚构的程序声明驱动。"""

from __future__ import annotations

import pytest

from qq_bot.pc.actions import ActionError, ResolvedAction, resolve
from qq_bot.pc.protocol import ActionInfo, Choice, ParamSpec, ProgramInfo

MODE = ParamSpec(
    name="mode",
    title="模式",
    type="choice",
    required=True,
    choices=[Choice(value="full", title="完整"), Choice(value="inc", title="增量")],
)
KEEP = ParamSpec(name="keep", title="保留", type="int", required=False, min=1, max=10)
ZIP = ParamSpec(name="zip", title="压缩", type="bool", required=False)
RUN = ActionInfo(
    name="start",
    title="开始",
    description="备份一遍",
    default=True,
    params=[MODE, KEEP, ZIP],
)
CHECK = ActionInfo(name="check", title="校验", description="校验备份", default=False)
BACKUP = ProgramInfo(
    name="backup", title="备份", ready=True, note="", actions=[RUN, CHECK]
)
PROGRAMS = (BACKUP,)


def _ok(words: str) -> ResolvedAction:
    result = resolve(PROGRAMS, words.split())
    assert isinstance(result, ResolvedAction), result
    return result


def _error(words: str, programs: tuple[ProgramInfo, ...] = PROGRAMS) -> str:
    result = resolve(programs, words.split())
    assert isinstance(result, ActionError), result
    return result.message


def test_default_action_and_param_types() -> None:
    result = _ok("backup mode=full keep=3 zip=是")
    assert result.action.name == "start"
    assert result.params == {"mode": "full", "keep": 3, "zip": True}


def test_match_by_title() -> None:
    result = _ok("备份 开始 模式=增量 压缩=关 保留=10")
    assert result.program.name == "backup"
    assert result.params == {"mode": "inc", "zip": False, "keep": 10}


def test_name_wins_over_title() -> None:
    other = ProgramInfo(
        name="other", title="backup", ready=True, note="", actions=[CHECK]
    )
    result = resolve((other, BACKUP), ["backup", "check"])
    assert isinstance(result, ResolvedAction)
    assert result.program.name == "backup"


def test_non_default_action() -> None:
    assert _ok("backup 校验").action.name == "check"


@pytest.mark.parametrize(
    ("words", "expected"),
    [
        ("backup", "缺少 模式 发 /pc help backup 看用法"),
        ("backup mode=full keep=11", "保留 要填 1 到 10 的整数"),
        ("backup mode=full keep=0", "保留 要填 1 到 10 的整数"),
        ("backup mode=full keep=三", "保留 要填 1 到 10 的整数"),
        ("backup mode=half", "模式 只能选 完整 增量"),
        ("backup mode=full zip=好", "压缩 只能填 是 否"),
        ("backup mode=full xx=1", "backup 没有 xx 这个参数 发 /pc help backup 看用法"),
        ("backup mode=full 模式=增量", "模式 写了两遍"),
        ("backup 删除", "backup 没有 删除 这个动作 可选 start check"),
        ("backup start full", "看不懂 full 参数要写成 名字=值"),
        ("nothing", "没有 nothing 这个程序"),
    ],
)
def test_errors(words: str, expected: str) -> None:
    assert _error(words) == expected


def test_single_non_default_action_is_used() -> None:
    program = ProgramInfo(
        name="one", title="一个", ready=True, note="", actions=[CHECK]
    )
    result = resolve((program,), ["one"])
    assert isinstance(result, ResolvedAction)
    assert result.action.name == "check"


def test_no_default_lists_actions() -> None:
    second = ActionInfo(name="clean", title="清理", description="", default=False)
    program = ProgramInfo(
        name="two", title="两个", ready=True, note="", actions=[CHECK, second]
    )
    assert _error("two", (program,)) == "two 要写动作 可选 check clean"


def test_bare_program_never_picks_instant_close() -> None:
    close = ActionInfo(
        name="close", title="关闭", description="关掉它", default=False, instant=True
    )
    program = ProgramInfo(
        name="app", title="应用", ready=True, note="", actions=[close]
    )
    assert _error("app", (program,)) == "app 要关掉它请发 /pc stop app"
    assert _error("app mode=full", (program,)) == "app 要关掉它请发 /pc stop app"
    result = resolve((program,), ["app", "close"])
    assert isinstance(result, ResolvedAction)
    assert result.action.name == "close"


def test_unreported_action_cannot_be_used() -> None:
    program = ProgramInfo(name="none", title="无", ready=True, note="", actions=[])
    assert _error("none", (program,)) == "none 没有开启任何动作 先在电脑上开启"
    assert "没有 start 这个动作" in _error("none start", (program,))


def test_unknown_param_type_only_blocks_that_action() -> None:
    text = ParamSpec(name="path", title="路径", type="text", required=False)
    newer = ActionInfo(
        name="new", title="新动作", description="", default=False, params=[text]
    )
    program = ProgramInfo(
        name="p", title="程序", ready=True, note="", actions=[CHECK, newer]
    )
    assert _error("p new", (program,)) == "p 的 新动作 需要更新机器人才能用"
    assert isinstance(resolve((program,), ["p", "check"]), ResolvedAction)


def test_prompt_action_is_not_run_with_words() -> None:
    ask = ActionInfo(
        name="ask", title="提问", description="", default=True, prompt=True
    )
    ai = ProgramInfo(name="ai", title="AI 操作", ready=True, note="", actions=[ask])
    for words in ("ai", "ai ask", "ai 打开记事本", "ai x=1"):
        assert "/pc ai" in _error(words, (ai,))
