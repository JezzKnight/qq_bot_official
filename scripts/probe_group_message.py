"""一次性实测：QQ 群的主动消息、被动回复有效期和提及写法。

它会真的在群里发消息，由人手动执行，不进自动测试。

用法（服务器上，在仓库目录里；脚本经标准输入传进容器，不用重建镜像）：

    docker compose exec -T qqbot python - <group_openid> \
        [--msg-id ID] [--member MEMBER_OPENID] [--bot APPID] \
        < scripts/probe_group_message.py

- 只给群号：发一条主动文本，3 秒后发一条主动 Markdown。
- 给 --msg-id：改为用 msg_seq=100 回复那条消息，再用同一序号重发一次，
  预期第二次返回 40054005（不再发主动消息）。
- 给 --member：另外发带提及的主动消息，看是否真的 @ 到人。

group_openid 和 msg_id 怎么拿：在群里 @ 机器人发一句话，找机器人日志里这条
群消息事件那一行：``Message <msg_id> from <member_openid>@[Group:<group_openid>]``。
同一行里的 member_openid 就是 --member 要的值。

建议的时间点：发指令后 1 分钟、10 分钟、58 分钟带 --msg-id 各跑一次，判断
被动回复的有效期；65 分钟时不带 --msg-id 跑一次，判断主动消息。

机器人凭证从环境变量 QQ_BOTS 读取；配置了多个时用 --bot 指定 AppID，
不指定用第一个。脚本不打印密钥和访问令牌。
"""

# ruff: noqa: T201 —— 命令行脚本，结果就是打印出来给人看
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime

import httpx

API = "https://api.bot.qq.com"
SANDBOX_API = "https://sandbox.api.bot.qq.com"
INTERVAL_SECONDS = 3
PASSIVE_MSG_SEQ = 100
DUPLICATE_CODE = 40054005

Body = dict[str, str | int | dict[str, str]]


def _arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="probe_group_message.py")
    parser.add_argument("group_openid")
    parser.add_argument("--msg-id", help="要被动回复的群消息 id")
    parser.add_argument("--member", help="要提及的 member_openid")
    parser.add_argument("--bot", help="机器人 AppID，默认用 QQ_BOTS 里的第一个")
    return parser.parse_args()


def _credentials(app_id: str | None) -> tuple[str, str] | None:
    for bot in json.loads(os.environ.get("QQ_BOTS") or "[]"):
        if app_id is None or str(bot["id"]) == app_id:
            return str(bot["id"]), str(bot["secret"])
    return None


def _code(response: httpx.Response) -> set[int]:
    try:
        body = response.json()
    except ValueError:
        return set()
    if not isinstance(body, dict):
        return set()
    return {v for k in ("code", "err_code") if isinstance(v := body.get(k), int)}


def _post(  # noqa: PLR0913
    client: httpx.Client,
    url: str,
    token: str,
    title: str,
    body: Body,
    *,
    expect: int | None = None,
) -> bool:
    """发一步并打印原文；``expect`` 给了就要求返回这个错误码。"""
    print(f"\n== {title}")
    try:
        response = client.post(
            url, headers={"Authorization": f"QQBot {token}"}, json=body
        )
    except httpx.HTTPError as error:
        print(f"请求失败: {type(error).__name__}")
        return False
    print(f"HTTP {response.status_code}")
    print(response.text)
    if expect is None:
        return response.is_success
    matched = expect in _code(response)
    print(f"预期错误码 {expect}: {'符合' if matched else '不符合'}")
    return matched


def main() -> int:
    args = _arguments()
    credentials = _credentials(args.bot)
    if credentials is None:
        print("QQ_BOTS 里没有可用的机器人")
        return 2
    app_id, secret = credentials
    sandbox = os.getenv("QQ_IS_SANDBOX", "false").strip().lower() == "true"
    base = SANDBOX_API if sandbox else API
    url = f"{base}/v2/groups/{args.group_openid}/messages"
    print(f"机器人 AppID: {app_id}  环境: {'沙盒' if sandbox else '正式'}")

    with httpx.Client(timeout=20, trust_env=False) as client:
        try:
            token_response = client.post(
                f"{API}/app/getAppAccessToken",
                json={"appId": app_id, "clientSecret": secret},
            )
            token = token_response.json().get("access_token")
        except (httpx.HTTPError, ValueError) as error:
            print(f"取访问令牌失败: {type(error).__name__}")
            return 1
        if not token:
            # 失败响应里只有错误码与说明，不含凭证
            print(f"取访问令牌失败: HTTP {token_response.status_code}")
            print(token_response.text)
            return 1

        now = datetime.now().astimezone().strftime("%H:%M:%S")
        results: list[bool] = []
        if args.msg_id:
            passive: Body = {
                "msg_type": 0,
                "content": f"被动回复测试 {now} 序号 {PASSIVE_MSG_SEQ}",
                "msg_id": args.msg_id,
                "msg_seq": PASSIVE_MSG_SEQ,
            }
            results.append(_post(client, url, token, "被动文本", passive))
            time.sleep(INTERVAL_SECONDS)
            results.append(
                _post(
                    client,
                    url,
                    token,
                    "同一序号重发",
                    passive,
                    expect=DUPLICATE_CODE,
                )
            )
        else:
            text: Body = {"msg_type": 0, "content": f"主动文本测试 {now} 第 1 条"}
            results.append(_post(client, url, token, "主动文本", text))
            time.sleep(INTERVAL_SECONDS)
            markdown: Body = {
                "msg_type": 2,
                "markdown": {"content": f"**主动 Markdown 测试 {now}**\n\n- 第 2 条"},
            }
            results.append(_post(client, url, token, "主动 Markdown", markdown))
        if args.member:
            # 提及写法没有实测过，两种都发，看哪条真的 @ 到了人
            for index, mention in enumerate(
                (f'<qqbot-at-user id="{args.member}" />', f"<@{args.member}>"), 1
            ):
                time.sleep(INTERVAL_SECONDS)
                body: Body = {
                    "msg_type": 0,
                    "content": f"{mention} 提及测试 {now} 写法 {index}",
                }
                results.append(
                    _post(client, url, token, f"带提及 写法 {index}", body)
                )

    print("\n接口返回成功后，再看群里是否真的收到了这些消息。")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
