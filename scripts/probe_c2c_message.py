"""一次性实测：QQ 单聊主动消息（不带 msg_id）能否送达。

用法（服务器上，在仓库目录里；脚本经标准输入传进容器，不用重建镜像）：

    docker compose exec -T qqbot python - <openid> < scripts/probe_c2c_message.py

openid 怎么拿：先私聊机器人发一句话，在机器人日志里找这条 C2C 消息带的 openid。
机器人凭证从环境变量 QQ_BOTS 读取，脚本不打印任何凭证。
建议在超过 60 分钟没和机器人说话之后再跑，结果最有说服力。
"""

# ruff: noqa: T201 —— 命令行脚本，结果就是打印出来给人看
from __future__ import annotations

import json
import os
import sys
from datetime import datetime
from pathlib import Path

import httpx

API = "https://api.bot.qq.com"
SANDBOX_API = "https://sandbox.api.bot.qq.com"
ARG_COUNT = 2


def main() -> int:
    if len(sys.argv) != ARG_COUNT:
        print("用法: probe_c2c_message.py <openid>")
        return 2
    openid = sys.argv[1]

    if not os.getenv("QQ_BOTS") and Path(".env").is_file():
        from dotenv import load_dotenv

        load_dotenv(".env")
    bot = json.loads(os.environ["QQ_BOTS"])[0]
    sandbox = os.getenv("QQ_IS_SANDBOX", "false").strip().lower() == "true"
    base = SANDBOX_API if sandbox else API

    with httpx.Client(timeout=20, trust_env=False) as client:
        token_response = client.post(
            f"{API}/app/getAppAccessToken",
            json={"appId": str(bot["id"]), "clientSecret": bot["secret"]},
        )
        token = token_response.json().get("access_token")
        if not token:
            # 失败响应里只有错误码与说明，不含凭证
            print(f"取访问令牌失败: HTTP {token_response.status_code}")
            print(token_response.text)
            return 1

        now = datetime.now().astimezone().strftime("%H:%M:%S")
        response = client.post(
            f"{base}/v2/users/{openid}/messages",
            headers={"Authorization": f"QQBot {token}"},
            json={"msg_type": 0, "content": f"主动消息测试 {now}"},
        )

    print(f"机器人 AppID: {bot['id']}  环境: {'沙盒' if sandbox else '正式'}")
    print(f"HTTP {response.status_code}")
    print(response.text)
    print("接口返回成功后，再看手机 QQ 是否真的收到了这条消息。")
    return 0 if response.is_success else 1


if __name__ == "__main__":
    sys.exit(main())
