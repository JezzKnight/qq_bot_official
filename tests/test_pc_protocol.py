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

CLIENT_MESSAGES = [
    p.Bind(protocol=1, code="c", name="台式机", client_version="0.1"),
    p.Auth(protocol=1, device_id=7, token="t", client_version="0.1"),
    p.Sync(programs=[PROGRAM], jobs=[REPORT]),
    p.Programs(programs=[PROGRAM], screenshot=True),
    p.ShotData(request_id="r", index=0, total=1, data="eA=="),
    p.ShotError(request_id="r", message="电脑锁屏了"),
    p.RunResult(job_id="j1", accepted=False, code="busy", message="忙"),
    p.JobUpdate(job=REPORT),
    p.Event(event_id="e1", program="备份", title="备份工具", text="x", at=1.0),
]
SERVER_MESSAGES = [
    p.Bound(device_id=7, token="t", name="台式机", owner_hint="a1b2c3"),
    p.Ready(server_time=1000.0, name="台式机"),
    p.Run(
        job_id="j1",
        program="备份",
        action="start",
        params={"keep": 1, "flag": True, "mode": "full"},
        expires_at=1030.0,
    ),
    p.Stop(job_id="j1"),
    p.Shot(request_id="r", expires_at=1030.0),
    p.JobAck(job_id="j1", seq=2),
    p.Unbound(),
    p.ErrorMessage(code="bad", message="不行"),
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
        '{"type": "bind", "protocol": 1, "code": "c", "name": "a b",'
        ' "client_version": "1"}',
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
