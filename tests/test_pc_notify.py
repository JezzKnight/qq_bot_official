"""结果投递：真实 PostgreSQL + 假机器人、假时钟。"""

# ruff: noqa: RUF001 —— 断言里要写出替换后的全角字符

from __future__ import annotations

import asyncio
import time
from dataclasses import replace
from datetime import timedelta

import pytest
from nonebot.adapters.qq.exception import (
    ActionFailed,
    AuditException,
    NetworkError,
    RateLimitException,
)
from nonebot.drivers import Response

from qq_bot.pc import store
from qq_bot.pc.approval import PendingApproval
from qq_bot.pc.binding import Identity, PairTicket, hash_secret
from qq_bot.pc.link import BindOutcome
from qq_bot.pc.notify import (
    Notifier,
    result_markdown,
    result_text,
    split_result,
    utc_now,
)
from qq_bot.pc.protocol import JobReport, JobState

ALICE = Identity("bot1", "", "alice-openid")
GROUP = Identity("bot1", "group-openid", "member-abc123")


def _refused(code: int, status: int = 400) -> ActionFailed:
    kind = RateLimitException if status == 429 else ActionFailed
    return kind(Response(status, content=f'{{"code": {code}}}'.encode()))


class _Bot:
    def __init__(self, *failures: Exception | None) -> None:
        # 依次消费；用完之后全部成功
        self.failures = list(failures)
        self.types: list[str] = []
        self.sent: list[tuple[str, str, str | None, int | None]] = []
        self.apis: list[str] = []

    async def send_to_c2c(self, openid, message, msg_id=None, msg_seq=None):
        await self._record("c2c", openid, message, msg_id, msg_seq)

    async def send_to_group(self, group_openid, message, msg_id=None, msg_seq=None):
        await self._record("group", group_openid, message, msg_id, msg_seq)

    async def _record(self, api, target, message, msg_id, msg_seq):
        self.apis.append(api)
        self.types.append(message.type)
        text = (
            message.data["markdown"].content
            if message.type == "markdown"
            else message.data["text"]
        )
        self.sent.append((target, text, msg_id, msg_seq))
        await asyncio.sleep(0)
        failure = self.failures.pop(0) if self.failures else None
        if failure is not None:
            raise failure


class _World:
    def __init__(self, pool, bot: _Bot | None) -> None:
        self.bot = bot
        self.offset = timedelta()
        self.sleeps: list[float] = []
        self.notifier = Notifier(
            pool,
            lambda _bot_id: self.bot,
            clock=lambda: utc_now() + self.offset,
            sleep=self._sleep,
        )

    @property
    def sent(self) -> list[tuple[str, str, str | None, int | None]]:
        assert self.bot is not None
        return self.bot.sent

    @property
    def types(self) -> list[str]:
        assert self.bot is not None
        return self.bot.types

    async def _sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        assert len(self.sleeps) < 20


async def _bound(pool, who: Identity) -> store.Binding:
    device = await store.register_device(pool, "台式机", hash_secret("t"))
    assert device is not None
    binding = await store.add_binding(pool, device.id, who)
    assert isinstance(binding, store.Binding)
    return binding


async def _finished(pool, job_id: str = "j1", who: Identity = ALICE) -> store.Job:
    binding = await _bound(pool, who)
    device = binding.device
    created = await store.create_job(
        pool,
        store.NewJob(
            job_id,
            device.id,
            binding.id,
            "demo",
            "示例任务",
            "start",
            {},
            "origin",
        ),
    )
    assert created is store.JobCreation.CREATED
    report = JobReport(
        job_id=job_id,
        program="demo",
        action="start",
        state=JobState.SUCCEEDED,
        summary="做了三件事",
        seq=1,
        started_at=0.0,
    )
    job = await store.apply_report(pool, device.id, report)
    assert job is not None
    return job


async def _state(pool, job_id: str = "j1") -> store.NotifyState:
    job = await store.get_job(pool, job_id)
    assert job is not None
    return job.notify_state


async def test_passive_within_window(db) -> None:
    job = await _finished(db)
    world = _World(db, _Bot())
    assert await world.notifier.deliver(job) is store.NotifyState.SENT
    ((openid, text, msg_id, seq),) = world.sent
    assert (openid, msg_id, seq) == (ALICE.openid, "origin", 100)
    assert world.bot is not None
    assert world.bot.apis == ["c2c"]
    assert text == "**台式机 示例任务 跑完了 用时 不到 1 分钟**\n\n- 做了三件事"
    assert world.types == ["markdown"]
    # 已发过的不再发
    await world.notifier.deliver(job)
    assert len(world.sent) == 1


async def test_active_after_window(db) -> None:
    job = await _finished(db)
    world = _World(db, _Bot())
    world.offset = timedelta(minutes=56)
    assert await world.notifier.deliver(job) is store.NotifyState.SENT
    ((_, _, msg_id, seq),) = world.sent
    assert (msg_id, seq) == (None, None)


@pytest.mark.parametrize("code", [40034128, 40034005, 304103, 40034024])
async def test_unusable_passive_falls_back_to_active(db, code) -> None:
    job = await _finished(db)
    world = _World(db, _Bot(_refused(code)))
    assert await world.notifier.deliver(job) is store.NotifyState.SENT
    assert [item[2] for item in world.sent] == ["origin", None]
    assert world.types == ["markdown", "markdown"]


@pytest.mark.parametrize(
    "failure", [_refused(40054005), _refused(304023, 202), AuditException("a")]
)
async def test_duplicate_and_auditing_count_as_sent(db, failure) -> None:
    job = await _finished(db)
    world = _World(db, _Bot(failure))
    assert await world.notifier.deliver(job) is store.NotifyState.SENT
    assert len(world.sent) == 1


@pytest.mark.parametrize("code", [40054013, 40034105, 1])
async def test_refusal_is_failed(db, code) -> None:
    job = await _finished(db)
    world = _World(db, _Bot(_refused(code), _refused(code)))
    assert await world.notifier.deliver(job) is store.NotifyState.FAILED
    assert world.types == ["markdown", "text"]
    assert await _state(db) is store.NotifyState.FAILED


@pytest.mark.parametrize(
    "failure",
    [NetworkError("x"), _refused(40034100), _refused(50055002), _refused(0, 429)],
)
async def test_passive_retries(db, failure) -> None:
    job = await _finished(db)
    world = _World(db, _Bot(failure, failure))
    assert await world.notifier.deliver(job) is store.NotifyState.SENT
    assert world.sleeps == [5, 30]
    assert [item[2] for item in world.sent] == ["origin"] * 3


async def test_retries_are_bounded(db) -> None:
    job = await _finished(db)
    world = _World(db, _Bot(*[NetworkError("x")] * 10))
    assert await world.notifier.deliver(job) is store.NotifyState.FAILED
    assert world.sleeps == [5, 30, 120]
    assert len(world.sent) == 4


async def test_active_network_error_is_not_resent(db) -> None:
    job = await _finished(db)
    world = _World(db, _Bot(NetworkError("timeout")))
    world.offset = timedelta(hours=2)
    assert await world.notifier.deliver(job) is store.NotifyState.FAILED
    assert len(world.sent) == 1
    assert world.sleeps == []


@pytest.mark.parametrize(("hours", "target"), [(0, ("origin", 100)), (2, (None, None))])
async def test_refused_markdown_falls_back_to_text(db, hours, target) -> None:
    job = await _finished(db)
    world = _World(db, _Bot(_refused(1)))
    world.offset = timedelta(hours=hours)
    assert await world.notifier.deliver(job) is store.NotifyState.SENT
    assert world.types == ["markdown", "text"]
    assert [item[2:] for item in world.sent] == [target] * 2
    assert world.sent[1][1].endswith("不到 1 分钟\n做了三件事")


async def test_refused_markdown_stays_text_when_going_active(db) -> None:
    job = await _finished(db)
    world = _World(db, _Bot(_refused(1), _refused(40034128)))
    assert await world.notifier.deliver(job) is store.NotifyState.SENT
    assert world.types == ["markdown", "text", "text"]
    assert [item[2] for item in world.sent] == ["origin", "origin", None]


@pytest.mark.parametrize(
    ("failure", "hours"),
    [(NetworkError("x"), 2), (TimeoutError(), 2), (_refused(1, 500), 0)],
)
async def test_possibly_sent_markdown_is_not_resent_as_text(db, failure, hours) -> None:
    job = await _finished(db)
    world = _World(db, _Bot(failure))
    world.offset = timedelta(hours=hours)
    assert await world.notifier.deliver(job) is store.NotifyState.FAILED
    assert world.types == ["markdown"]


async def test_markdown_keeps_lines_and_neutralizes_syntax(db) -> None:
    job = replace(
        await _finished(db),
        device_name="my_pc<@1>",
        summary=(
            "完成 经验本×1 纽本×3\r\n镜牢 1/1 用时 44 分\n\n"
            "    # [点我](https://a.cn) **x** <@everyone> `c`\n"
            "- a\n1. b\n---\n进度 1.5 倍。"
        ),
    )
    assert result_markdown(job).split("\n") == [
        "**my＿pc＜＠1＞ 示例任务 跑完了 用时 不到 1 分钟**",
        "",
        "- 完成 经验本×1 纽本×3",
        "- 镜牢 1/1 用时 44 分",
        "- ＃ ［点我］(https：//a.cn) ＊＊x＊＊ ＜＠everyone＞ ｀c｀",
        "- － a",
        "- 1． b",
        "- －--",
        "- 进度 1.5 倍",
    ]
    assert result_markdown(replace(job, summary="")) == (
        "**my＿pc＜＠1＞ 示例任务 跑完了 用时 不到 1 分钟**"
    )


async def test_stale_result_is_not_pushed(db) -> None:
    job = await _finished(db)
    world = _World(db, _Bot())
    world.offset = timedelta(hours=25)
    assert await world.notifier.deliver(job) is store.NotifyState.FAILED
    assert world.sent == []


async def test_waits_for_bot_then_flushes(db) -> None:
    job = await _finished(db)
    world = _World(db, None)
    assert await world.notifier.deliver(job) is store.NotifyState.PENDING
    assert await _state(db) is store.NotifyState.PENDING
    world.bot = _Bot()
    await world.notifier.flush("other-bot")
    assert world.sent == []
    await world.notifier.flush(ALICE.bot_id)
    assert len(world.sent) == 1
    assert await _state(db) is store.NotifyState.SENT


async def test_concurrent_delivery_sends_once(db) -> None:
    job = await _finished(db)
    world = _World(db, _Bot())
    await asyncio.gather(
        world.notifier.deliver(job), world.notifier.flush(ALICE.bot_id)
    )
    assert len(world.sent) == 1


async def test_unbound_binding_is_not_notified(db) -> None:
    job = await _finished(db)
    assert await store.delete_binding(db, job.binding_id, ALICE)
    world = _World(db, _Bot())
    assert await world.notifier.deliver(job) is store.NotifyState.NONE
    assert world.sent == []


@pytest.mark.parametrize(
    ("failure", "hours"),
    [
        (NetworkError("x"), 0),  # 两次重试之间
        (_refused(1), 0),  # Markdown 改纯文本之前
        (_refused(40034128), 0),  # 被动改主动之前
    ],
)
async def test_g7_binding_is_rechecked_before_every_send(db, failure, hours) -> None:
    job = await _finished(db, who=GROUP)

    class _Unbinding(_Bot):
        async def _record(self, api, target, message, msg_id, msg_seq):
            assert await store.delete_binding(db, job.binding_id, GROUP)
            await super()._record(api, target, message, msg_id, msg_seq)

    world = _World(db, _Unbinding(failure))
    world.offset = timedelta(hours=hours)
    assert await world.notifier.deliver(job) is store.NotifyState.NONE
    assert len(world.sent) == 1


async def test_group_result_goes_to_the_group(db) -> None:
    job = await _finished(db, who=GROUP)
    world = _World(db, _Bot())
    assert await world.notifier.deliver(job) is store.NotifyState.SENT
    ((target, text, msg_id, seq),) = world.sent
    assert (target, msg_id, seq) == (GROUP.group_openid, "origin", 100)
    assert world.bot is not None
    assert world.bot.apis == ["group"]
    # 被动回复显示在回复谁，不用加标识
    assert "标识" not in text


async def test_active_group_message_names_the_requester(db) -> None:
    job = await _finished(db, who=GROUP)
    world = _World(db, _Bot(_refused(40034005), _refused(1)))
    assert await world.notifier.deliver(job) is store.NotifyState.SENT
    assert [item[2] for item in world.sent] == ["origin", None, None]
    assert world.types == ["markdown", "markdown", "text"]
    assert world.sent[1][1].startswith("**标识 abc123 台式机 示例任务 跑完了")
    assert world.sent[2][1].startswith("标识 abc123 台式机 示例任务 跑完了")


@pytest.mark.parametrize("code", [40034105, 40034101, 40054002])
async def test_group_refusal_is_failed(db, code) -> None:
    job = await _finished(db, who=GROUP)
    world = _World(db, _Bot(_refused(code), _refused(code)))
    world.offset = timedelta(hours=2)
    assert await world.notifier.deliver(job) is store.NotifyState.FAILED
    assert world.bot is not None
    assert set(world.bot.apis) == {"group"}


async def test_flush_reaches_the_right_group(db) -> None:
    await _finished(db, who=GROUP)
    world = _World(db, _Bot())
    await world.notifier.flush(GROUP.bot_id)
    assert [item[0] for item in world.sent] == [GROUP.group_openid]


@pytest.mark.parametrize(
    ("who", "api"), [(ALICE, "c2c"), (GROUP, "group")], ids=["private", "group"]
)
@pytest.mark.parametrize(
    ("outcome", "text"),
    [
        (BindOutcome.BOUND, "台式机 绑定好了 标识 {tail} 发 /pc 看看能用什么"),
        (BindOutcome.DECLINED, "电脑上没有同意 这次绑定作废"),
        (BindOutcome.EXPIRED, "没等到确认 这次绑定作废"),
        (BindOutcome.REFUSED, "这次绑定没有成功 在电脑上重新取一个配对码再试"),
    ],
)
async def test_bind_settled_replies_once(db, who, api, outcome, text) -> None:
    world = _World(db, _Bot())
    await world.notifier.bind_settled(PairTicket(who, "bind-msg"), "台式机", outcome)
    ((_, sent, msg_id, seq),) = world.sent
    assert sent == text.format(tail=who.tail)
    assert (msg_id, seq) == ("bind-msg", 101)
    assert world.bot is not None
    assert world.bot.apis == [api]


async def test_bind_notice_never_goes_active(db) -> None:
    world = _World(db, _Bot(_refused(40034128)))
    ticket = PairTicket(GROUP, "bind-msg")
    await world.notifier.bind_settled(ticket, "台式机", BindOutcome.BOUND)
    assert [item[2] for item in world.sent] == ["bind-msg"]


async def test_plain_fallback_has_no_angle_brackets(db) -> None:
    job = await _finished(db, who=GROUP)
    job = replace(job, summary="<@everyone> <qqbot-at-everyone />")
    await db.execute("UPDATE pc_jobs SET summary = $1", job.summary)
    world = _World(db, _Bot(_refused(40000)))
    assert await world.notifier.deliver(job) is store.NotifyState.SENT
    assert world.types == ["markdown", "text"]
    text = world.sent[-1][1]
    assert "<" not in text and ">" not in text
    assert "\uff1c@everyone\uff1e" in text


async def test_bind_notice_has_no_angle_brackets(db) -> None:
    world = _World(db, _Bot())
    ticket = PairTicket(GROUP, "bind-msg")
    await world.notifier.bind_settled(ticket, "<@everyone>", BindOutcome.BOUND)
    assert world.sent[0][1].startswith("\uff1c@everyone\uff1e 绑定好了")


# ── /pc ai 的结论与询问 ────────────────────────────────────


async def _concluded(
    pool,
    *,
    result: str = "",
    unverified: bool = True,
    who: Identity = ALICE,
    state: JobState = JobState.SUCCEEDED,
) -> store.Job:
    binding = await _bound(pool, who)
    await store.create_job(
        pool,
        store.NewJob(
            "j1",
            binding.device.id,
            binding.id,
            "ai",
            "AI 操作",
            "ask",
            {},
            "origin",
        ),
    )
    report = JobReport(
        job_id="j1",
        program="ai",
        action="ask",
        state=state,
        summary=result[:600] or "开头",
        result=result,
        unverified=unverified,
        seq=1,
        started_at=0.0,
    )
    job = await store.apply_report(pool, binding.device.id, report)
    assert job is not None
    return job


@pytest.mark.parametrize(
    ("unverified", "state", "headline"),
    [
        (True, JobState.SUCCEEDED, "已结束 结果未核实 用时"),
        (False, JobState.SUCCEEDED, "跑完了 用时"),
        (True, JobState.FAILED, "没跑完"),
    ],
)
async def test_unverified_headline_on_every_path(
    db, unverified, state, headline
) -> None:
    job = await _concluded(db, unverified=unverified, state=state)
    world = _World(db, _Bot(_refused(40034005), _refused(305000)))
    assert await world.notifier.deliver(job) is store.NotifyState.SENT
    # 被动、主动 Markdown、主动纯文本
    assert [headline in item[1] for item in world.sent] == [True] * len(world.sent)
    assert headline in result_text(job)


@pytest.mark.parametrize(
    ("text", "lengths"),
    [
        ("", []),
        ("a" * 1000, [1000]),
        ("a" * 1001, [1000, 1]),
        ("a" * 600 + "\n" + "b" * 600, [600, 600]),
        ("a" * 3000, [1000, 1000, 1000]),
        # 按段落要四段才装得下：改按字数切，一个字不丢
        ("\n".join(["a" * 700] * 4), [1000, 1000, 803]),
    ],
)
def test_split_result(text, lengths) -> None:
    parts = split_result(text)
    assert [len(part) for part in parts] == lengths
    assert "".join(parts).replace("\n", "") == text.replace("\n", "")


RESULT = "\n".join(["甲" * 900, "乙" * 900, "丙 **粗** <@1>" + "丙" * 800])


async def test_long_result_is_sent_in_three_parts(db) -> None:
    job = await _concluded(db, result=RESULT)
    world = _World(db, _Bot())
    assert await world.notifier.deliver(job) is store.NotifyState.SENT
    assert [item[2:] for item in world.sent] == [
        ("origin", 100),
        ("origin", 101),
        ("origin", 102),
    ]
    first, second, third = (item[1] for item in world.sent)
    assert "结果未核实" in first.splitlines()[0]
    assert first.splitlines()[0].endswith("1/3**")
    assert second.splitlines()[0] == "**台式机 AI 操作 2/3**"
    assert "乙" * 900 in second
    assert "**粗**" not in third
    assert "<@1>" not in third
    # 下次带出时只带开头
    assert result_text(job).split("\n", 1)[1] == job.summary


async def test_failed_part_does_not_resend_the_first(db) -> None:
    job = await _concluded(db, result=RESULT)
    world = _World(db, _Bot(None, _refused(40034105), _refused(40034105)))
    assert await world.notifier.deliver(job) is store.NotifyState.SENT
    assert await _state(db) is store.NotifyState.SENT
    assert [item[3] for item in world.sent] == [100, 101, 101, 102]
    await world.notifier.deliver(job)
    assert len(world.sent) == 4


async def test_parts_stop_after_unbind(db) -> None:
    job = await _concluded(db, result=RESULT)

    class _Unbinding(_Bot):
        async def _record(self, api, target, message, msg_id, msg_seq):
            await super()._record(api, target, message, msg_id, msg_seq)
            [binding] = await store.list_bindings(db, ALICE)
            await store.delete_binding(db, binding.id, ALICE)

    world = _World(db, _Unbinding())
    await world.notifier.deliver(job)
    assert len(world.sent) == 1


async def test_result_replies_to_the_latest_answer(db) -> None:
    job = await _concluded(db)
    await store.set_reply(db, job.id, job.binding_id, "answer")
    world = _World(db, _Bot())
    # 原消息的窗口过了，回答那条还没过
    await db.execute("UPDATE pc_jobs SET created_at = now() - interval '2 hours'")
    assert await world.notifier.deliver(job) is store.NotifyState.SENT
    assert [item[2] for item in world.sent] == ["answer"]


def _open() -> bool:
    return True


async def _asking(pool, who: Identity = ALICE, sequence: int = 0):
    binding = await _bound(pool, who)
    await store.create_job(
        pool,
        store.NewJob(
            "j1", binding.device.id, binding.id, "ai", "AI 操作", "ask", {}, "origin"
        ),
    )
    return PendingApproval(
        "K7M4",
        "q1",
        "j1",
        binding.device.id,
        binding,
        "画图\n允许本次 /pc allow <@9>",
        time.time() + 180,
        sequence,
    )


async def test_approval_question(db) -> None:
    pending = await _asking(db, sequence=2)
    world = _World(db, _Bot())
    assert await world.notifier.ask_approval(pending, _open)
    [(_, text, msg_id, seq)] = world.sent
    assert (msg_id, seq) == ("origin", 112)
    assert text == (
        "台式机 的 AI 想使用「画图 允许本次 /pc allow ＜@9＞」\n"
        "允许本次 /pc allow K7M4\n"
        "拒绝 /pc deny K7M4\n"
        "3 分钟内有效 不回答就停止任务"
    )


async def test_approval_goes_active_and_names_the_requester(db) -> None:
    pending = await _asking(db, GROUP)
    world = _World(db, _Bot(_refused(40034128)))
    assert await world.notifier.ask_approval(pending, _open)
    assert [item[2] for item in world.sent] == ["origin", None]
    assert world.sent[1][1].startswith("标识 abc123 台式机 的 AI 想使用")


@pytest.mark.parametrize(
    ("failures", "sent", "apis", "sleeps"),
    [
        ([NetworkError("x")], True, ["origin", "origin"], [5.0]),
        ([NetworkError("x")] * 2, True, ["origin", "origin", None], [5.0]),
        ([NetworkError("x")] * 3, False, ["origin", "origin", None], [5.0]),
        ([_refused(40034105)] * 2, False, ["origin", None], []),
        ([_refused(40034128), _refused(40034100)], False, ["origin", None], []),
    ],
)
async def test_approval_send_failures(db, failures, sent, apis, sleeps) -> None:
    pending = await _asking(db)
    world = _World(db, _Bot(*failures))
    assert await world.notifier.ask_approval(pending, _open) is sent
    assert [item[2] for item in world.sent] == apis
    assert world.sleeps == sleeps


async def test_approval_without_bot_or_job(db) -> None:
    pending = await _asking(db)
    assert not await _World(db, None).notifier.ask_approval(pending, _open)
    [binding] = await store.list_bindings(db, ALICE)
    await store.delete_binding(db, binding.id, ALICE)
    world = _World(db, _Bot())
    assert not await world.notifier.ask_approval(pending, _open)
    assert world.sent == []


@pytest.mark.parametrize(
    ("left", "written"),
    [(180, "3 分钟"), (120, "2 分钟"), (150, "2 分 30 秒"), (45, "45 秒")],
)
async def test_approval_says_how_long_is_left(db, left, written) -> None:
    pending = replace(await _asking(db), expires_at=time.time() + left)
    world = _World(db, _Bot())
    assert await world.notifier.ask_approval(pending, _open)
    assert world.sent[0][1].splitlines()[-1] == f"{written}内有效 不回答就停止任务"


@pytest.mark.parametrize(
    "failures",
    [[NetworkError("x")], [NetworkError("x"), NetworkError("x")]],
    ids=["before-retry", "before-active"],
)
async def test_answered_question_is_not_sent_again(db, failures) -> None:
    pending = await _asking(db)
    bot = _Bot(*failures)
    world = _World(db, bot)
    # 第 len(failures) 次发送失败之后，询问被回答或任务被停止
    still_open = lambda: len(bot.sent) < len(failures)  # noqa: E731
    assert not await world.notifier.ask_approval(pending, still_open)
    assert len(world.sent) == len(failures)
