"""批次执行：预览 → 确认 → 逐个拨打 → 写表格 → 结束私信。

安全设计（都在这里实现，CLI 和 HTTP 接口共用）：
  1. 拨打前必须先生成预览，并显式确认（CLI 交互输入「确认」或 --yes；HTTP 用一次性 token）；
  2. 每一通拨打前都检查允许时段，不在时段内就中断，之后可续打；
  3. 单批上限（默认 200 人），超过直接拒绝，不截断；
  4. 去重：同批同号只拨一次；可选跨批次去重（dedup_hours 内拨过的不拨）；
  5. 断点续打：每一步落盘，「已拨出」的人不会被重拨；拨号请求发出后进程崩溃的人标记为待人工核对，不自动重拨；
  6. 失败重试有上限（max_retries），连续失败 fail_streak 人或平台返回系统性错误时整批中断。
"""

from __future__ import annotations

import datetime as _dt
import time
from typing import Callable, Optional

from .adapters.base import CallAdapter, CallRecord
from .feishu import Sink
from .hours import CallWindow
from .roster import mask_phone
from .state import STATE_CN, Batch, Store


class Runner:
    def __init__(self, store: Store, adapter: CallAdapter, sink: Sink,
                 clock: Callable[[], float] = time.time,
                 sleep: Callable[[float], None] = time.sleep,
                 log: Callable[[str], None] = lambda s: None,
                 enforce_hours: Optional[bool] = None):
        self.store, self.adapter, self.sink = store, adapter, sink
        self.clock, self.sleep, self.log = clock, sleep, log
        # 真实适配器一律检查时段；mock 默认不检查（方便随时试跑），可显式打开
        self.enforce_hours = (not adapter.simulated) if enforce_hours is None else enforce_hours

    # ---------- 工具 ----------
    def now_dt(self) -> _dt.datetime:
        return _dt.datetime.fromtimestamp(self.clock(), _dt.timezone.utc)

    def _save(self, b: Batch) -> None:
        self.store.save(b)

    def _sync(self, b: Batch) -> None:
        """写表格出错不影响拨打；下一轮再试。"""
        try:
            if not b.sink.get("kind") and b.sink.get("ensure_fail", 0) < 3:
                self.sink.ensure(b)
            self.sink.sync(b)
        except Exception as e:  # noqa: BLE001
            b.sink["ensure_fail"] = b.sink.get("ensure_fail", 0) + (0 if b.sink.get("kind") else 1)
            b.sink["last_error"] = type(e).__name__ + ": " + str(e)[:200]
            self.log("写表格失败（稍后重试）：" + b.sink["last_error"])
        self._save(b)

    # ---------- 状态推进 ----------
    def _finish(self, b: Batch, p, rec: Optional[CallRecord], err: str = "") -> None:
        p.st = "done"
        if not p.call_id:
            p.result, p.err = "未拨出", err or p.err or "未知错误"
        elif not rec or not rec.ended:
            p.result, p.err = "未查到结果", err or "拨出后没有查到通话结果"
        else:
            p.result = "已接通" if rec.connected else "未接通"
            p.duration, p.hangup, p.summary, p.tags = rec.duration, rec.hangup, rec.summary, dict(rec.tags)
            p.err = ""
        self.log(f"  #{p.i} {p.name} → {p.result}" + (f"（{p.err}）" if p.err and p.result != "已接通" else ""))

    def _refresh(self, b: Batch) -> None:
        cfg = b.job
        pend = [p for p in b.people if p.st == "calling"]
        if not pend:
            return
        recs = self.adapter.fetch([p.call_id for p in pend])
        now = self.clock()
        for p in pend:
            rec = recs.get(p.call_id)
            if rec and rec.ended:
                if not p.t_end:
                    p.t_end = now
                waiting_summary = rec.connected and not rec.summary and now - p.t_end < float(cfg["summary_wait_sec"])
                if not waiting_summary:
                    self._finish(b, p, rec)
            elif now - float(p.t_dial or now) > float(cfg["result_wait_sec"]):
                self._finish(b, p, rec)
        self._save(b)

    def _halt_reason(self, b: Batch, window: CallWindow) -> str:
        if b.stop or self.store.stop_requested(b.id):
            b.stop = True
            return "按用户要求暂停"
        if self.enforce_hours and not window.allows(self.now_dt()):
            return f"不在允许拨打时段 {window.label()}"
        return ""

    def _recover(self, b: Batch) -> None:
        """续打前的善后：上次崩在「拨号请求已发出、还没拿到通话编号」的人不自动重拨。"""
        for p in b.people:
            if p.st == "dialing":
                p.st, p.result = "done", "未查到结果"
                p.err = "上次中断时正在拨号，为避免重复拨打不再自动重拨，请人工核对"

    # ---------- 主循环 ----------
    def run(self, b: Batch) -> Batch:
        if b.state == "done":
            return b
        cfg = b.job
        window = CallWindow.from_config(cfg)
        dedup_sec = float(cfg.get("dedup_hours") or 0) * 3600
        self._recover(b)
        self.store.clear_stop(b.id)
        b.state, b.reason, b.stop = "running", "", False
        self._save(b)
        self._sync(b)
        streak = busy = api_err = 0
        try:
            while True:
                if any(p.st == "calling" for p in b.people):
                    try:
                        self._refresh(b)
                        api_err = 0
                    except Exception as e:  # noqa: BLE001
                        api_err += 1
                        self.log("查询通话结果失败：%s" % type(e).__name__)
                        if api_err > 20:
                            raise
                    self._sync(b)
                    if any(p.st == "calling" for p in b.people):   # 暂停也要等进行中的通话结束
                        self.sleep(float(cfg["tick_sec"]))
                        continue
                nxt = next((p for p in b.people if p.st == "todo"), None)
                if nxt is None:
                    b.state, b.reason = "done", ""
                    return b
                halt = self._halt_reason(b, window)
                if halt:
                    b.state, b.reason = ("paused" if b.stop else "interrupted"), halt
                    return b
                # 去重（双保险：名单阶段已去重，这里防止续打/改过状态文件后重复）
                dup = next((q for q in b.people if q is not nxt and q.phone == nxt.phone and q.call_id), None)
                if dup:
                    nxt.st, nxt.result, nxt.err = "skip", "不外呼", f"与第 {dup.i} 位号码重复"
                    self._save(b)
                    continue
                prev = self.store.last_dial(nxt.phone, dedup_sec, self.clock(), exclude_batch=b.id)
                if prev:
                    nxt.st, nxt.result, nxt.err = "skip", "不外呼", "近期已经拨打过"
                    self._save(b)
                    continue

                nxt.st = "dialing"
                nxt.attempts += 1
                self._save(b)
                ts = self.clock()
                r = self.adapter.dial(nxt.name, nxt.phone, dict(cfg["variables"], Name=nxt.name))
                nxt.st = "todo"
                if r.call_id:
                    nxt.st, nxt.call_id, nxt.t_dial, nxt.err = "calling", r.call_id, ts, ""
                    self.store.log_dial(nxt.phone, b.id, r.call_id, ts)
                    self.log(f"  #{nxt.i} {nxt.name}（{mask_phone(nxt.phone)}）已拨出")
                    streak = busy = 0
                    self._sync(b)
                    self.sleep(float(cfg["tick_sec"]))
                    continue
                if r.busy:
                    nxt.attempts -= 1               # 线路忙不算这个人的失败
                    busy += 1
                    self._save(b)
                    if busy >= int(cfg["busy_limit"]):
                        b.state, b.reason = "interrupted", "线路一直占线"
                        return b
                    self.sleep(float(cfg["retry_wait_sec"]))
                    continue
                if r.systemic:
                    nxt.attempts -= 1
                    self._save(b)
                    b.state, b.reason = "interrupted", f"外呼平台返回「{r.error}」"
                    return b
                nxt.err = r.error
                if r.retryable and nxt.attempts <= int(cfg["max_retries"]):
                    self.log(f"  #{nxt.i} 拨号失败（{r.error}），稍后重试 {nxt.attempts}/{cfg['max_retries']}")
                    self._save(b)
                    self.sleep(float(cfg["retry_wait_sec"]))
                    continue
                nxt.t_dial = ts
                self._finish(b, nxt, None, err=r.error or "未知错误")
                streak += 1
                self._sync(b)
                if streak >= int(cfg["fail_streak"]):
                    b.state, b.reason = "interrupted", f"连续 {streak} 人未能拨出（最近一次：{r.error}）"
                    return b
        except Exception as e:  # noqa: BLE001
            b.state, b.reason = "interrupted", "程序出错（%s: %s）" % (type(e).__name__, str(e)[:100])
            return b
        finally:
            if b.state == "running":
                b.state, b.reason = "interrupted", "程序退出"
            self._sync(b)
            self._save(b)
            try:
                self.sink.notify(b, progress_text(b, self.sink.link(b)))
            except Exception as e:  # noqa: BLE001
                self.log("私信发起人失败：%s" % type(e).__name__)


# ---------- 文案 ----------
def preview_text(b: Batch, enforce_hours: bool = True) -> str:
    v, s = b.job["variables"], b.stats()
    w = CallWindow.from_config(b.job)
    todo = [p for p in b.people if p.st == "todo"]
    why = {}
    for p in b.people:
        if p.st == "skip":
            why[p.err] = why.get(p.err, 0) + 1
    lo, hi = max(1, round(len(todo) * 1.5)), max(2, round(len(todo) * 3.5))
    est = f"{lo}–{hi} 分钟" if hi < 90 else f"{lo / 60:.1f}–{hi / 60:.1f} 小时"
    lines = [f"📞 批量外呼预览（批次 {b.id}，还没有开始拨打）",
             f"- 岗位：{v.get('Job')}（{v.get('Base')}）" + (f"｜公司：{v['Company']}" if v.get("Company") else ""),
             f"- 岗位介绍：{v.get('JobDescription') or '—'}",
             f"- 薪资口径：{v.get('Salary') or '—'}；反馈时限：{v.get('FeedbackTime') or '—'}",
             f"- 名单：共 {s['total']} 人，将外呼 {len(todo)} 人"
             + ("；不外呼 %d 人（%s）" % (s["skip"], "、".join(f"{k} {n} 人" for k, n in why.items())) if why else ""),
             "- 前几位：" + "、".join(f"{p.name}（{mask_phone(p.phone)}）" for p in todo[:5]) + ("…" if len(todo) > 5 else ""),
             f"- 外呼平台：{b.adapter or '—'}；按名单顺序逐个拨打，预计 {est}",
             (f"- 只在 {w.label()} 拨打，到点没打完会中断，之后可从断点继续" if enforce_hours
              else "- 模拟模式：不检查拨打时段（真实适配器一律检查）"),
             f"- 失败重试：每人最多重试 {b.job['max_retries']} 次；连续 {b.job['fail_streak']} 人拨不出去自动停止"]
    return "\n".join(lines)


def progress_text(b: Batch, link: str = "") -> str:
    s, v = b.stats(), b.job["variables"]
    lines = [f"📞 批量外呼 {b.id}｜{v.get('Job')}（{v.get('Base')}）｜{STATE_CN.get(b.state, b.state)}",
             f"进度：已完成 {s['finished']} / {s['plan']} 人" + (f"，还有 {s['todo']} 人没打" if s["todo"] else ""),
             f"结果：已接通 {s['已接通']}，未接通 {s['未接通']}，未拨出 {s['未拨出']}"
             + (f"，未查到结果 {s['未查到结果']}" if s["未查到结果"] else "")
             + (f"；名单里另有 {s['skip']} 人不外呼" if s["skip"] else "")]
    if b.state in ("interrupted", "paused"):
        lines.append(f"{'暂停' if b.state == 'paused' else '中断'}原因：{b.reason or '—'}")
        nxt = next((p for p in b.people if p.st == "todo"), None)
        if nxt:
            lines.append(f"续打：python -m batchcall resume {b.id}（从第 {nxt.i} 位继续，已拨过的人不会重拨）")
    if link:
        lines.append("明细：" + link + "（含手机号，请勿转给无关的人）")
    return "\n".join(lines)
