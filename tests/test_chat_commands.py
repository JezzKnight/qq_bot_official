"""指令解析：/name args。"""

from __future__ import annotations

from types import SimpleNamespace
from typing import ClassVar
from unittest.mock import AsyncMock

import pytest

from qq_bot.chat.commands import parse_command


def test_parse_with_args() -> None:
    assert parse_command("/usage 2026-10-18") == ("usage", "2026-10-18")


def test_parse_without_args() -> None:
    assert parse_command("/reset") == ("reset", "")


def test_parse_chinese_alias() -> None:
    assert parse_command("/用量") == ("用量", "")


def test_non_command_returns_empty() -> None:
    assert parse_command("你好") == ("", "")
    assert parse_command("/") == ("", "")


def test_model_keyboard_buttons() -> None:
    from qq_bot.platform.qqbot.model_panel import build_model_keyboard

    keyboard = build_model_keyboard(["deepseek-v4-flash", "glm-5.3"], "glm-5.3")
    rows = keyboard.content.rows
    assert rows is not None
    assert len(rows) == 2
    labels = [row.buttons[0].render_data.label for row in rows if row.buttons]
    assert labels == ["deepseek-v4-flash", "glm-5.3 ✓"]
    actions = [row.buttons[0].action for row in rows if row.buttons]
    assert [a.data for a in actions] == ["model:deepseek-v4-flash", "model:glm-5.3"]
    assert all(a.type == 1 for a in actions)
    assert all(a.permission.type == 2 for a in actions)


@pytest.mark.parametrize("previous_model", ["oc-glm-5.3-flash", "glm-5.4"])
async def test_model_command_sends_text_and_switches_model(
    monkeypatch, tmp_path, previous_model
) -> None:
    import nonebot

    from qq_bot.ai.model_registry import load_registry
    from qq_bot.services import session_store

    nonebot.init(_env_file=None)
    from qq_bot.plugins.qqbot_official import commands

    registry = load_registry()
    monkeypatch.setattr(commands, "get_registry", lambda: registry)
    monkeypatch.setattr(
        commands, "default_model_name", lambda: registry.default_model_name
    )
    monkeypatch.setattr(
        commands, "qq_from_event", lambda *_args, **_kwargs: SimpleNamespace(
            user_key="user", group_key="group"
        ),
    )
    saved = tmp_path / "session_models.json"
    saved.write_text(f'{{"group_group": "{previous_model}"}}', encoding="utf-8")
    monkeypatch.setenv("SESSION_MODELS_FILE", str(saved))
    monkeypatch.setenv("OPENCODE_API_KEY", "test-key")
    monkeypatch.setattr(session_store, "_models_file", None)
    monkeypatch.setattr(session_store, "_session_models", {})

    reply = SimpleNamespace(passive=AsyncMock())
    await commands._model(None, reply, "")
    reply.passive.assert_awaited_once()
    message = reply.passive.await_args.args[0]
    assert "oc-glm-5.4 ←当前" in message
    assert "\n  glm-5.4" not in message
    assert "oc-glm-5.3-flash" not in message
    assert all(name in message for name in registry.names())

    await commands._model(None, reply, "oc-qwen4-max")
    reply.passive.assert_awaited_with("已切换到 oc-qwen4-max")
    assert session_store.get_session_model("group_group", "default") == "oc-qwen4-max"
    assert "oc-qwen4-max" in saved.read_text(encoding="utf-8")


# ── /reset 群参数下线 + /balance（全部离线：假 repo、假 HTTP）──


def _init_commands():
    """初始化 NoneBot 并导入 commands 模块（不加载 .env，不连接任何外部服务）。"""
    import nonebot

    if not getattr(nonebot, "_commands_test_inited", False):
        try:
            nonebot.get_driver()
        except ValueError:
            nonebot.init(_env_file=None)
        nonebot._commands_test_inited = True
    from qq_bot.plugins.qqbot_official import commands

    return commands


def _event(text: str, *, group: bool = True):
    message = SimpleNamespace(extract_plain_text=lambda: text)
    return SimpleNamespace(get_message=lambda: message, _group=group)


def _incoming(*, user_key: str = "u1", group_key: str | None = "g1"):
    return SimpleNamespace(user_key=user_key, group_key=group_key)


class _FakeRepo:
    """只记录调用、不做任何持久化的假记忆库。"""

    def __init__(self) -> None:
        self.calls: list[str] = []

    async def ensure_thread(self, kind: str, gid, uid) -> int:
        self.calls.append(f"ensure_thread:{kind}:{gid}:{uid}")
        return 7

    async def clear_thread(self, thread_id: int) -> int:
        self.calls.append(f"clear_thread:{thread_id}")
        return 2

    async def clear_group_summaries(self, gid: str) -> int:
        self.calls.append(f"clear_group_summaries:{gid}")
        return 1

    async def clear_group_threads(self, gid: str) -> tuple[int, int]:
        self.calls.append(f"clear_group_threads:{gid}")
        return (2, 5)

    async def clear_group_memories(self, gid: str) -> int:
        self.calls.append(f"clear_group_memories:{gid}")
        return 3


def _assert_no_repo_calls(repo: _FakeRepo) -> None:
    assert repo.calls == []


class _FakeReply:
    def __init__(self) -> None:
        self.messages: list[str] = []

    async def passive(self, text: str) -> None:
        self.messages.append(text)


async def test_help_lists_balance_and_removes_reset_group() -> None:
    commands = _init_commands()
    reply = _FakeReply()
    await commands.handle_command(_event("/help"), reply, _FakeRepo())
    assert len(reply.messages) == 1
    help_text = reply.messages[0]
    assert "/reset 清除你自己的对话记忆" in help_text
    assert "/reset all" in help_text
    assert "/reset group" not in help_text
    assert "/balance" in help_text
    # 空文本同样返回帮助
    reply2 = _FakeReply()
    await commands.handle_command(_event(""), reply2, _FakeRepo())
    assert reply2.messages == [help_text]


@pytest.mark.parametrize("arg", ["group", "GROUP", "  Group  ", "群", "群摘要"])
async def test_retired_reset_group_args_rejected_without_repo_writes(arg) -> None:
    commands = _init_commands()
    reply = _FakeReply()
    repo = _FakeRepo()
    await commands.handle_command(_event(f"/reset {arg}"), reply, repo)
    assert len(reply.messages) == 1
    assert "已下线" in reply.messages[0]
    assert "个人记忆请直接发 /reset" in reply.messages[0]
    _assert_no_repo_calls(repo)


async def test_retired_reset_group_rejected_before_incoming_lookup(
    monkeypatch,
) -> None:
    """下线参数在读取事件/记忆库之前就被拒绝，绝不会落到个人 clear_thread。"""
    commands = _init_commands()

    def _fail_incoming(*_a, **_k):
        raise AssertionError

    monkeypatch.setattr(commands, "qq_from_event", _fail_incoming)
    reply = _FakeReply()
    repo = _FakeRepo()
    await commands.handle_command(_event("/reset 群摘要"), reply, repo)
    assert "已下线" in reply.messages[0]
    _assert_no_repo_calls(repo)


async def test_retired_reset_missing_repo_still_rejects() -> None:
    commands = _init_commands()
    reply = _FakeReply()
    await commands.handle_command(_event("/reset group"), reply, None)
    assert "已下线" in reply.messages[0]


async def test_personal_reset_still_clears_only_own_thread(monkeypatch) -> None:
    commands = _init_commands()
    monkeypatch.setattr(
        commands, "qq_from_event", lambda *_a, **_k: _incoming(group_key="g1")
    )
    reply = _FakeReply()
    repo = _FakeRepo()
    await commands.handle_command(_event("/reset"), reply, repo)
    assert repo.calls == ["ensure_thread:group_member:g1:u1", "clear_thread:7"]
    assert "已清除你的对话记忆（2 条）" in reply.messages[0]


async def test_reset_all_still_supported_for_admin(monkeypatch) -> None:
    commands = _init_commands()
    monkeypatch.setattr(
        commands, "qq_from_event", lambda *_a, **_k: _incoming(group_key="g1")
    )
    monkeypatch.setattr(commands, "_admin_openids", lambda: {"u1"})
    reply = _FakeReply()
    repo = _FakeRepo()
    await commands.handle_command(_event("/reset all"), reply, repo)
    assert repo.calls == [
        "clear_group_summaries:g1",
        "clear_group_threads:g1",
        "clear_group_memories:g1",
    ]
    assert "已清空本群摘要（1 条）" in reply.messages[0]
    assert "所有成员的对话记忆（2 个线程 / 5 条消息）" in reply.messages[0]
    assert "群公共记忆 3 条" in reply.messages[0]


async def test_reset_all_rejects_non_admin(monkeypatch) -> None:
    commands = _init_commands()
    monkeypatch.setattr(
        commands, "qq_from_event", lambda *_a, **_k: _incoming(group_key="g1")
    )
    monkeypatch.setattr(commands, "_admin_openids", lambda: {"someone-else"})
    reply = _FakeReply()
    repo = _FakeRepo()
    await commands.handle_command(_event("/reset all"), reply, repo)
    _assert_no_repo_calls(repo)
    assert "没有权限" in reply.messages[0]


# ── /balance：假 httpx，绝不发真实网络请求 ──


class _FakeResponse:
    def __init__(
        self, *, status_code: int = 200, json_data=None, json_error: bool = False
    ) -> None:
        self.status_code = status_code
        self._json_data = json_data
        self._json_error = json_error

    def json(self):
        if self._json_error:
            raise ValueError
        return self._json_data


class _FakeAsyncClient:
    """替换 commands.httpx.AsyncClient，记录请求并在进程内返回固定响应。"""

    last_requests: ClassVar[list[dict]] = []
    response: ClassVar[_FakeResponse | None] = None
    raise_exc: ClassVar[Exception | None] = None

    def __init__(self, *_args, **kwargs) -> None:
        self.init_kwargs = kwargs

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_exc):
        return False

    async def get(self, url: str, headers=None):
        type(self).last_requests.append(
            {"url": url, "headers": headers or {}, "init_kwargs": self.init_kwargs}
        )
        if type(self).raise_exc is not None:
            raise type(self).raise_exc
        return type(self).response


@pytest.fixture
def fake_http(monkeypatch):
    commands = _init_commands()
    _FakeAsyncClient.last_requests = []
    _FakeAsyncClient.response = None
    _FakeAsyncClient.raise_exc = None
    monkeypatch.setattr(commands.httpx, "AsyncClient", _FakeAsyncClient)
    return commands, _FakeAsyncClient


async def test_balance_success_multi_currency_available(monkeypatch, fake_http) -> None:
    import httpx

    commands, client = fake_http
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-test-secret")
    client.response = _FakeResponse(
        status_code=200,
        json_data={
            "is_available": True,
            "balance_infos": [
                {
                    "currency": "CNY",
                    "total_balance": "110.1234",
                    "granted_balance": "10.00",
                    "topped_up_balance": "100.1234",
                },
                {
                    "currency": "USD",
                    "total_balance": "5.5",
                    "granted_balance": "0.0",
                    "topped_up_balance": "5.5",
                },
            ],
        },
    )
    reply = _FakeReply()
    # /balance 群聊普通用户可用：repo=None + 无管理员配置也不应报错
    await commands.handle_command(_event("/balance"), reply, None)
    assert len(reply.messages) == 1
    out = reply.messages[0]
    assert "可用" in out and "不可用" not in out
    assert "CNY" in out
    assert "总额：110.1234" in out
    assert "赠送余额：10.00" in out
    assert "充值余额：100.1234" in out
    assert "USD" in out
    assert "总额：5.5" in out
    assert "赠送余额：0.0" in out
    assert "充值余额：5.5" in out
    assert "sk-test-secret" not in out
    # 请求校验：URL、Bearer、超时，且仅一次请求（无重试）
    assert len(client.last_requests) == 1
    req = client.last_requests[0]
    assert req["url"] == "https://api.deepseek.com/user/balance"
    assert req["headers"]["Authorization"] == "Bearer sk-test-secret"
    timeout = req["init_kwargs"]["timeout"]
    assert isinstance(timeout, httpx.Timeout)
    assert timeout.read == commands.BALANCE_TIMEOUT


async def test_balance_alias_and_unavailable(monkeypatch, fake_http) -> None:
    commands, client = fake_http
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-test-secret")
    client.response = _FakeResponse(
        status_code=200,
        json_data={
            "is_available": False,
            "balance_infos": [
                {
                    "currency": "CNY",
                    "total_balance": "0.00",
                    "granted_balance": "0.00",
                    "topped_up_balance": "0.00",
                }
            ],
        },
    )
    reply = _FakeReply()
    # 私聊同样可用（不依赖群聊/管理员/记忆库）
    await commands.handle_command(_event("/余额", group=False), reply, None)
    out = reply.messages[0]
    assert "当前状态：不可用" in out
    assert "总额：0.00" in out
    assert "赠送余额：0.00" in out
    assert "充值余额：0.00" in out


async def test_balance_missing_key_no_request(monkeypatch, fake_http) -> None:
    commands, client = fake_http
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    reply = _FakeReply()
    await commands.handle_command(_event("/balance"), reply, None)
    assert "未配置 DEEPSEEK_API_KEY" in reply.messages[0]
    assert client.last_requests == []


async def test_balance_timeout_hides_key(monkeypatch, fake_http) -> None:
    import httpx

    commands, client = fake_http
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-timeout-secret")
    client.raise_exc = httpx.ReadTimeout("timed out")
    reply = _FakeReply()
    await commands.handle_command(_event("/balance"), reply, None)
    out = reply.messages[0]
    assert "超时" in out
    assert "sk-timeout-secret" not in out
    assert len(client.last_requests) == 1


async def test_balance_network_error_hides_detail(monkeypatch, fake_http) -> None:
    import httpx

    commands, client = fake_http
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-net-secret")
    client.raise_exc = httpx.ConnectError("secret-url-detail sk-net-secret")
    reply = _FakeReply()
    await commands.handle_command(_event("/balance"), reply, None)
    out = reply.messages[0]
    assert "网络异常" in out
    assert "sk-net-secret" not in out
    assert "secret-url-detail" not in out


async def test_balance_http_error_hides_raw_body(monkeypatch, fake_http) -> None:
    commands, client = fake_http
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-http-secret")
    client.response = _FakeResponse(
        status_code=401,
        json_data={"error": "invalid key sk-http-secret"},
    )
    reply = _FakeReply()
    await commands.handle_command(_event("/balance"), reply, None)
    out = reply.messages[0]
    assert "HTTP 401" in out
    assert "sk-http-secret" not in out
    assert "invalid key" not in out


@pytest.mark.parametrize(
    "response",
    [
        _FakeResponse(status_code=200, json_error=True),
        _FakeResponse(status_code=200, json_data=["not", "dict"]),
        _FakeResponse(status_code=200, json_data={"is_available": True}),
        _FakeResponse(
            status_code=200, json_data={"is_available": True, "balance_infos": []}
        ),
        _FakeResponse(
            status_code=200,
            json_data={"is_available": "yes", "balance_infos": [{"currency": "CNY"}]},
        ),
        _FakeResponse(
            status_code=200,
            json_data={
                "is_available": True,
                "balance_infos": [
                    {
                        "currency": "CNY",
                        "total_balance": 12.3,
                        "granted_balance": "0.0",
                        "topped_up_balance": "12.3",
                    }
                ],
            },
        ),
        _FakeResponse(
            status_code=200,
            json_data={
                "is_available": True,
                "balance_infos": [
                    {
                        "currency": "CNY",
                        "total_balance": "",
                        "granted_balance": "0.0",
                        "topped_up_balance": "1.0",
                    }
                ],
            },
        ),
        _FakeResponse(
            status_code=200,
            json_data={"is_available": True, "balance_infos": ["garbage"]},
        ),
    ],
)
async def test_balance_bad_json_or_invalid_infos(
    monkeypatch, fake_http, response
) -> None:
    commands, client = fake_http
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-bad-secret")
    client.response = response
    reply = _FakeReply()
    await commands.handle_command(_event("/balance"), reply, None)
    out = reply.messages[0]
    assert "返回格式异常" in out
    assert "sk-bad-secret" not in out


async def test_balance_not_dependent_on_repo_or_admin(monkeypatch, fake_http) -> None:
    commands, client = fake_http
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-free-secret")
    client.response = _FakeResponse(
        status_code=200,
        json_data={
            "is_available": True,
            "balance_infos": [
                {
                    "currency": "CNY",
                    "total_balance": "1.00",
                    "granted_balance": "0.00",
                    "topped_up_balance": "1.00",
                }
            ],
        },
    )

    def _fail_admin():
        raise AssertionError

    monkeypatch.setattr(commands, "_admin_openids", _fail_admin)

    class _ExplodingRepo:
        def __getattr__(self, name):
            raise AssertionError(name)

    reply = _FakeReply()
    await commands.handle_command(_event("/balance"), reply, _ExplodingRepo())
    assert "总额：1.00" in reply.messages[0]
