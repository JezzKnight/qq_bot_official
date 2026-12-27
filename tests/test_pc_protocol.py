"""电脑连接协议：往返一致与向前兼容。"""

from __future__ import annotations

import json

import pytest

from qq_bot.pc import protocol as p

PARAM = p.ParamSpec(
    name="keep",
    title="保留",
    type="int",
    required=False,
    default=3,
    min=1,
    max=10,
)
PROGRAM = p.ProgramInfo(
    name="备份",
    title="备份工具",
    ready=True,
    note="空闲",
    actions=[
        p.ActionInfo(
            name="start",
            title="开始",
            description="跑一遍",
            default=True,
            params=[
                PARAM,
                p.ParamSpec(
                    name="mode",
                    title="模式",
                    type="choice",
                    required=True,
                    choices=[p.Choice(value="full", title="完整")],
                ),
            ],
        )
    ],
)
REPORT = p.JobReport(
    job_id="j1",
    program="备份",
    action="start",
    state=p.JobState.SUCCEEDED,
    summary="好了",
    seq=2,
    started_at=1000.0,
    finished_at=1001.5,
)

SOURCE = p.Source(kind=p.BindingKind.GROUP, tail="a1b2c3")
BINDING = p.BindingInfo(
    binding_id=3,
    kind=p.BindingKind.GROUP,
    tail="a1b2c3",
    group_tail="d4e5f6",
    bound_at=1000.0,
)

CLIENT_MESSAGES = [
    p.Register(protocol=2, name="台式机", client_version="0.2"),
    p.Auth(protocol=2, device_id=7, token="t", client_version="0.2"),
    p.PairRequest(),
    p.BindConfirm(request_id="r", accept=True),
    p.Unbind(binding_id=3),
    p.Sync(programs=[PROGRAM], jobs=[REPORT]),
    p.Programs(programs=[PROGRAM], screenshot=True),
    p.ShotData(request_id="r", index=0, total=1, data="eA=="),
    p.ShotError(request_id="r", message="电脑锁屏了"),
    p.ApprovalRequest(request_id="r", job_id="j1", subject="画图", expires_at=1.0),
    p.ApprovalCancel(request_id="r"),
    p.RunResult(job_id="j1", accepted=False, code=p.BUSY_CODE, message="忙"),
    p.JobUpdate(job=REPORT),
    p.Event(event_id="e1", program="备份", title="备份工具", text="x", at=1.0),
]
SERVER_MESSAGES = [
    p.Registered(device_id=7, token="t", name="台式机"),
    p.Ready(server_time=1000.0, name="台式机"),
    p.PairCode(code="K7M4QX2P", expires_at=1300.0),
    p.PairRefused(message="太频繁", retry_after=60),
    p.BindPending(
        request_id="r",
        kind=p.BindingKind.PRIVATE,
        tail="a1b2c3",
        expires_at=1120.0,
    ),
    p.BindResult(request_id="r", ok=False, message="超时"),
    p.Bindings(bindings=[BINDING]),
    p.Run(
        job_id="j1",
        program="备份",
        action="start",
        params={"keep": 1, "flag": True, "mode": "full"},
        expires_at=1030.0,
        source=SOURCE,
        binding_id=3,
    ),
    p.Stop(job_id="j1", source=SOURCE),
    p.ApprovalResult(
        request_id="r",
        job_id="j1",
        decision=p.ApprovalDecision.UNDELIVERABLE,
        source=SOURCE,
    ),
    p.Shot(request_id="r", expires_at=1030.0, source=SOURCE),
    p.JobAck(job_id="j1", seq=2),
    p.ErrorMessage(code=p.REGISTER_LIMITED, message="不行"),
]


@pytest.mark.parametrize("message", CLIENT_MESSAGES, ids=lambda m: m.type)
def test_client_message_roundtrip(message) -> None:
    assert p.parse_client_message(message.model_dump_json()) == message


@pytest.mark.parametrize("message", SERVER_MESSAGES, ids=lambda m: m.type)
def test_server_message_roundtrip(message) -> None:
    parsed = p.parse_server_message(message.model_dump_json())
    assert parsed == message
    assert parsed.model_dump_json() == message.model_dump_json()


def test_extra_fields_are_ignored() -> None:
    data = json.loads(p.JobUpdate(job=REPORT).model_dump_json())
    data["future"] = 1
    data["job"]["future"] = {"a": 1}
    assert p.parse_client_message(json.dumps(data)) == p.JobUpdate(job=REPORT)


def test_version_two_is_the_only_supported_protocol() -> None:
    assert p.PROTOCOL_VERSION == 2
    assert p.SUPPORTED_PROTOCOLS == {2}


@pytest.mark.parametrize("kind", ["bind", "bound", "unbound"])
def test_removed_messages_are_unknown(kind) -> None:
    frame = json.dumps({"type": kind})
    assert p.parse_client_message(frame) == p.UnknownMessage(type=kind)
    assert p.parse_server_message(frame) == p.UnknownMessage(type=kind)


@pytest.mark.parametrize(
    "frame",
    [
        '{"type": "run", "job_id": "j", "program": "x", "action": "a",'
        ' "params": {}, "expires_at": 1}',
        '{"type": "stop", "job_id": "j"}',
        '{"type": "shot", "request_id": "r", "expires_at": 1}',
    ],
)
def test_commands_require_a_source(frame) -> None:
    with pytest.raises(p.ProtocolError, match="source"):
        p.parse_server_message(frame)


@pytest.mark.parametrize(
    "message",
    [
        p.Auth(protocol=2, device_id=1, token="SECRET", client_version="1"),
        p.Registered(device_id=1, token="SECRET", name="x"),
        p.PairCode(code="SECRET", expires_at=1.0),
    ],
    ids=lambda m: m.type,
)
def test_tokens_and_pair_codes_are_not_in_repr(message) -> None:
    assert "SECRET" not in repr(message)


def test_binding_list_is_bounded() -> None:
    with pytest.raises(ValueError, match="bindings"):
        p.Bindings(bindings=[BINDING] * (p.MAX_BINDINGS + 1))


def test_server_string_roundtrip() -> None:
    text = p.encode_server_string("203.0.113.5:8765", "ab" * 32)

    assert text.startswith("QQPCS-")
    assert "203.0.113.5" not in text
    server = p.decode_server_string(f"  {text}\n")
    assert (server.a, server.f) == ("203.0.113.5:8765", "ab" * 32)


@pytest.mark.parametrize(
    "text", ["", "QQPC1-abc", "QQPCS-!!!", "QQPCS-e30", "QQPCS-eyJhIjoiIn0"]
)
def test_broken_server_string_is_rejected(text) -> None:
    with pytest.raises(p.ProtocolError):
        p.decode_server_string(text)


def test_screenshot_defaults_to_unsupported() -> None:
    message = p.parse_client_message('{"type": "programs", "programs": []}')
    assert message == p.Programs(programs=[], screenshot=False)


def test_shot_data_is_not_in_repr() -> None:
    chunk = p.ShotData(request_id="r", index=0, total=1, data="c2NyZWVu")
    assert "c2NyZWVu" not in repr(chunk)


def test_unknown_type_is_returned_not_raised() -> None:
    frame = '{"type": "screenshot", "data": "x"}'
    assert p.parse_client_message(frame) == p.UnknownMessage(type="screenshot")
    assert p.parse_server_message(frame) == p.UnknownMessage(type="screenshot")


def test_unknown_param_type_does_not_affect_other_programs() -> None:
    other = PROGRAM.model_dump()
    other["name"] = "新程序"
    other["actions"][0]["params"] = [
        {
            "name": "ratio",
            "title": "比例",
            "type": "float",
            "required": False,
            "default": 0.5,
            "min": 0.1,
            "choices": ["a"],
        }
    ]
    frame = json.dumps({"type": "programs", "programs": [PROGRAM.model_dump(), other]})

    parsed = p.parse_client_message(frame)

    assert isinstance(parsed, p.Programs)
    assert parsed.programs[0] == PROGRAM
    assert parsed.programs[1].actions[0].params[0].type == "float"


@pytest.mark.parametrize(
    "frame",
    [
        "not json",
        "[]",
        '{"no": "type"}',
        '{"type": "auth", "protocol": 1}',
        '{"type": "register", "protocol": 2, "name": "a b", "client_version": "1"}',
        '{"type": "bind_confirm", "request_id": "r", "accept": "yes"}',
        '{"type": "bind_confirm", "request_id": "r"}',
        '{"type": "unbind", "binding_id": 0}',
    ],
)
def test_invalid_frame_raises_protocol_error(frame) -> None:
    with pytest.raises(p.ProtocolError):
        p.parse_client_message(frame)


def test_protocol_error_does_not_echo_secrets() -> None:
    frame = json.dumps(
        {"type": "auth", "protocol": 1, "device_id": "x", "token": "SECRET"}
    )
    with pytest.raises(p.ProtocolError) as caught:
        p.parse_client_message(frame)
    assert "SECRET" not in str(caught.value)


def test_long_texts_are_truncated() -> None:
    data = REPORT.model_dump()
    data.update(detail="d" * 500, summary="s" * 900)
    report = p.JobReport.model_validate(data)
    assert (len(report.detail), len(report.summary)) == (200, 600)


def test_free_text_fields_are_bounded() -> None:
    dirty = "a\x00\ud800" + "b" * 300
    program = p.ProgramInfo(name="x", title=dirty, ready=True, note=dirty)
    choice = p.Choice(value=dirty, title=dirty)
    assert (len(program.title), len(program.note)) == (64, 200)
    assert (len(choice.value), len(choice.title)) == (64, 64)
    assert "\x00" not in program.title
    program.title.encode("utf-8")
    with pytest.raises(ValueError, match="job_id"):
        p.JobReport(
            job_id="j" * 65,
            program="x",
            action="start",
            state=p.JobState.RUNNING,
            seq=1,
            started_at=0.0,
        )


@pytest.mark.parametrize("name", ["我@家", "我\uff20家"])
def test_device_name_cannot_contain_at(name) -> None:
    with pytest.raises(ValueError, match="电脑名不能含 @"):
        p.Register(protocol=2, name=name, client_version="1")


def _run(**extra: object) -> str:
    data = {
        "type": "run",
        "job_id": "j",
        "program": "ai",
        "action": "ask",
        "params": {},
        "expires_at": 1,
        "source": {"kind": "private", "tail": "a1b2c3"},
        "binding_id": 3,
    }
    return json.dumps(data | extra)


def test_new_fields_default_when_absent() -> None:
    run = p.parse_server_message(_run())
    assert isinstance(run, p.Run)
    assert run.prompt is None
    info = p.ActionInfo(name="start", title="开始", description="", default=True)
    assert info.prompt is False
    old = REPORT.model_dump(exclude={"result", "unverified"})
    report = p.JobReport.model_validate(old)
    assert (report.result, report.unverified) == ("", False)


def test_new_fields_roundtrip() -> None:
    prompt = "  @x a=b\n画一只猫 😀 & | % --help " + "字" * 1900
    run = p.parse_server_message(_run(prompt=prompt))
    assert isinstance(run, p.Run)
    assert run.prompt == prompt
    assert p.parse_server_message(run.model_dump_json()) == run
    report = REPORT.model_copy(update={"result": "结论\n全文", "unverified": True})
    frame = p.JobUpdate(job=report).model_dump_json()
    assert p.parse_client_message(frame) == p.JobUpdate(job=report)
    info = p.ActionInfo(
        name="ask", title="问", description="", default=True, prompt=True
    )
    assert p.ActionInfo.model_validate_json(info.model_dump_json()).prompt is True


def test_prompt_and_result_are_not_in_repr() -> None:
    run = p.parse_server_message(_run(prompt="SECRET"))
    report = REPORT.model_copy(update={"result": "SECRET"})
    assert "SECRET" not in repr(run)
    assert "SECRET" not in repr(p.JobUpdate(job=report))


def test_prompt_limit_counts_code_points_and_does_not_truncate() -> None:
    longest = p.parse_server_message(_run(prompt="😀" * 2000))
    assert isinstance(longest, p.Run)
    assert longest.prompt == "😀" * 2000
    with pytest.raises(p.ProtocolError, match="prompt") as caught:
        p.parse_server_message(_run(prompt="密" * 2001))
    assert "密" not in str(caught.value)


def test_constructing_an_oversized_run_does_not_echo_the_prompt() -> None:
    with pytest.raises(ValueError, match="prompt") as caught:
        p.Run(
            job_id="j",
            program="ai",
            action="ask",
            params={},
            prompt="密" * 2001,
            expires_at=1.0,
            source=SOURCE,
            binding_id=3,
        )
    assert "密" not in str(caught.value)


def test_result_and_subject_are_clipped() -> None:
    data = REPORT.model_dump()
    data["result"] = "a\x00" + "r" * 4000
    result = p.JobReport.model_validate(data).result
    assert len(result) == 3000
    assert "\x00" not in result
    request = p.ApprovalRequest(
        request_id="r", job_id="j", subject="s" * 100, expires_at=1.0
    )
    assert len(request.subject) == 64


@pytest.mark.parametrize(
    "frame",
    [
        '{"type": "approval_request", "request_id": "", "job_id": "j",'
        ' "subject": "x", "expires_at": 1}',
        '{"type": "approval_request", "request_id": "r", "job_id": "j",'
        ' "subject": "x"}',
        '{"type": "approval_cancel"}',
    ],
)
def test_invalid_approval_frame_from_client(frame) -> None:
    with pytest.raises(p.ProtocolError):
        p.parse_client_message(frame)


@pytest.mark.parametrize("decision", ["always", "", None])
def test_only_known_decisions_are_accepted(decision) -> None:
    frame = json.dumps(
        {
            "type": "approval_result",
            "request_id": "r",
            "job_id": "j",
            "decision": decision,
            "source": {"kind": "private", "tail": "a1b2c3"},
        }
    )
    with pytest.raises(p.ProtocolError, match="decision"):
        p.parse_server_message(frame)


def test_program_status_fields_default_and_roundtrip() -> None:
    action = p.ActionInfo(name="start", title="启动", description="", default=True)
    program = p.ProgramInfo(name="x", title="X", ready=True, note="")
    assert (action.instant, program.running, program.opened_by) == (False, None, [])
    full = program.model_copy(
        update={
            "running": True,
            "opened_by": [3, 4],
            "actions": [action.model_copy(update={"instant": True})],
        }
    )
    parsed = p.parse_client_message(p.Programs(programs=[full]).model_dump_json())
    assert parsed == p.Programs(programs=[full])
    assert p.CLOSE_ACTION == "close"


def test_run_requires_binding_id() -> None:
    frame = (
        '{"type": "run", "job_id": "j", "program": "x", "action": "a",'
        ' "params": {}, "expires_at": 1,'
        ' "source": {"kind": "private", "tail": "a"}}'
    )
    with pytest.raises(p.ProtocolError, match="binding_id"):
        p.parse_server_message(frame)
