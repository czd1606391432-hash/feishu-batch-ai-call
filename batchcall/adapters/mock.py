"""mock 适配器：不打电话，按号码生成可复现的模拟结果，用于无账号试跑和测试。

结果由「号码 + seed」决定：同一份名单每次跑结果一样。
也可以传 script={phone: [outcome, ...]} 精确控制每次拨打的结果（测试用），
outcome 取值：connected / no_answer / fail / retry / busy / systemic / silent(拨出后一直查不到结果)。
"""

from __future__ import annotations

import hashlib
import itertools
from typing import Dict, Iterable, List, Optional

from .base import CallAdapter, CallRecord, DialResult

_INTENTS = [("考虑", "A", ""), ("未明确", "B", "现在不方便"), ("不考虑", "C", "已找到工作")]


class MockAdapter(CallAdapter):
    name = "mock"
    simulated = True

    def __init__(self, seed: str = "demo", script: Optional[Dict[str, List[str]]] = None,
                 polls_until_end: int = 0):
        self.seed = seed
        self.script = {k: list(v) for k, v in (script or {}).items()}
        self.polls_until_end = polls_until_end
        self.calls: Dict[str, dict] = {}
        self.dial_log: List[str] = []          # 被拨过的号码（按顺序），测试用来断言没有重拨
        self._ids = itertools.count(1)

    def _outcome(self, phone: str) -> str:
        if phone in self.script and self.script[phone]:
            return self.script[phone].pop(0)
        h = int(hashlib.sha256((self.seed + phone).encode()).hexdigest(), 16) % 100
        return "connected" if h < 60 else ("no_answer" if h < 90 else "fail")

    def dial(self, name: str, phone: str, variables: Dict[str, str]) -> DialResult:
        o = self._outcome(phone)
        self.dial_log.append(phone)
        if o == "busy":
            return DialResult(error="线路忙（并发已满）", busy=True)
        if o == "systemic":
            return DialResult(error="外呼额度不足", systemic=True)
        if o == "retry":
            return DialResult(error="网络超时", retryable=True)
        if o == "fail":
            return DialResult(error="号码无法接通（模拟）")
        cid = "mock-%04d" % next(self._ids)
        self.calls[cid] = {"phone": phone, "name": name, "o": o, "polls": 0, "vars": dict(variables)}
        return DialResult(call_id=cid)

    def fetch(self, call_ids: Iterable[str]) -> Dict[str, CallRecord]:
        out = {}
        for cid in call_ids:
            c = self.calls.get(cid)
            if not c or c["o"] == "silent":
                continue
            c["polls"] += 1
            if c["polls"] <= self.polls_until_end:
                out[cid] = CallRecord(call_id=cid)          # 还在通话中
                continue
            if c["o"] == "no_answer":
                out[cid] = CallRecord(call_id=cid, ended=True, connected=False)
                continue
            h = int(hashlib.sha256((self.seed + c["phone"]).encode()).hexdigest(), 16)
            intent, level, why = _INTENTS[h % 3]
            job = c["vars"].get("Job", "")
            out[cid] = CallRecord(
                call_id=cid, ended=True, connected=True,
                duration="%d分%02d秒" % (1 + h % 4, h % 60), hangup="用户挂断",
                summary=f"（模拟）候选人对{job}岗位表示{intent}。",
                tags={"求职意向": intent, "意向等级": level, "未成功原因": why,
                      "最快到岗": ["随时", "30天", "未明确"][h % 3]})
        return out
