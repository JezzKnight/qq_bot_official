"""``/pc ai`` 等待用户回答的授权询问，只放内存。

机器人重启时连接会断，电脑上按没有得到回答处理，所以不落库。
所有方法都是同步的：在同一个事件循环里，取走与作废不会交错。
"""

from __future__ import annotations

import secrets
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING

from qq_bot.pc.binding import normalize_pair_code
from qq_bot.pc.protocol import PAIR_CODE_ALPHABET

if TYPE_CHECKING:
    from collections.abc import Callable

    from qq_bot.pc.binding import Identity
    from qq_bot.pc.protocol import ApprovalRequest
    from qq_bot.pc.store import Binding, Job

# 一次询问最长有效期，秒
MAX_TTL = 180.0
# 码只为防止迟到的回答落到下一个询问上，不是秘密
CODE_LENGTH = 4


@dataclass(frozen=True)
class PendingApproval:
    code: str
    request_id: str
    job_id: str
    device_id: int
    binding: Binding
    subject: str
    expires_at: float
    # 这个任务的第几次询问（从 0 起），用来区分被动回复的序号
    sequence: int


class ApprovalBook:
    """每台电脑最多一个待回答的询问。"""

    def __init__(self, clock: Callable[[], float] = time.time) -> None:
        self._clock = clock
        self._pending: dict[int, PendingApproval] = {}  # 设备号 → 询问
        self._asked: dict[str, int] = {}  # 任务号 → 已经问过几次

    def open(
        self, job: Job, binding: Binding, request: ApprovalRequest
    ) -> PendingApproval | None:
        """记下一个询问；设备已有待回答的或请求已过期时返回 None。"""
        now = self._clock()
        expires_at = min(request.expires_at, now + MAX_TTL)
        if expires_at <= now or self.device_pending(binding.device.id) is not None:
            return None
        sequence = self._asked.get(job.id, 0)
        self._asked[job.id] = sequence + 1
        pending = PendingApproval(
            code=self._new_code(),
            request_id=request.request_id,
            job_id=job.id,
            device_id=binding.device.id,
            binding=binding,
            subject=request.subject,
            expires_at=expires_at,
            sequence=sequence,
        )
        self._pending[pending.device_id] = pending
        return pending

    def take(self, identity: Identity, code: str) -> PendingApproval | None:
        """取走并作废。身份三字段全等、码匹配、未过期才算数。"""
        wanted = normalize_pair_code(code)
        for pending in list(self._pending.values()):
            if pending.code == wanted and pending.binding.identity == identity:
                if self.device_pending(pending.device_id) is None:
                    return None
                del self._pending[pending.device_id]
                return pending
        return None

    def device_pending(self, device_id: int) -> PendingApproval | None:
        """过期的顺手清掉。"""
        pending = self._pending.get(device_id)
        if pending is not None and self._clock() >= pending.expires_at:
            del self._pending[device_id]
            return None
        return pending

    def pending(self, binding_id: int) -> PendingApproval | None:
        for pending in list(self._pending.values()):
            if pending.binding.id == binding_id:
                return self.device_pending(pending.device_id)
        return None

    def cancel(self, device_id: int, request_id: str) -> bool:
        """只能作废本设备的询问；False 表示没有这一个。"""
        pending = self._pending.get(device_id)
        if pending is None or pending.request_id != request_id:
            return False
        del self._pending[device_id]
        return True

    def void_job(self, job_id: str) -> None:
        """任务被要求停止：作废询问。停止可能失败，询问次数要留着。"""
        self._drop(lambda pending: pending.job_id == job_id)

    def drop_job(self, job_id: str) -> None:
        """任务结束。"""
        self._asked.pop(job_id, None)
        self.void_job(job_id)

    def drop_device(self, device_id: int) -> None:
        self._pending.pop(device_id, None)

    def drop_binding(self, binding_id: int) -> None:
        self._drop(lambda pending: pending.binding.id == binding_id)

    def _drop(self, match: Callable[[PendingApproval], bool]) -> None:
        for device_id, pending in list(self._pending.items()):
            if match(pending):
                del self._pending[device_id]

    def _new_code(self) -> str:
        used = {pending.code for pending in self._pending.values()}
        while True:
            code = "".join(
                secrets.choice(PAIR_CODE_ALPHABET) for _ in range(CODE_LENGTH)
            )
            if code not in used:
                return code
