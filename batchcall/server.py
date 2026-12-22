"""可选的小型 HTTP 接口（标准库 http.server），方便接到机器人 / 工作流里。

所有请求都要带 Authorization: Bearer <BATCHCALL_API_TOKEN>；没设置这个环境变量时拒绝启动。
默认只监听 127.0.0.1。同一时间只跑一个批次。

  POST /api/batches/preview        {"job": {...}, "people": [{"name","phone","note"}]}
                                   → {"batch_id", "confirm_token", "preview"}   （不拨打）
  POST /api/batches/<id>/confirm   {"confirm_token": "..."}  → 开始拨打（token 一次性，30 分钟有效）
  GET  /api/batches/<id>           → 进度
  POST /api/batches/<id>/pause     → 当前通话结束后暂停
  POST /api/batches/<id>/resume    {"confirm": true} → 从断点继续
"""

from __future__ import annotations

import hmac
import json
import os
import re
import secrets
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .adapters import get_adapter
from .job import JobError, normalize_job
from .roster import RosterError, build_people
from .runner import Runner, preview_text, progress_text
from .state import Batch, Store

TOKEN_TTL = 1800


class App:
    def __init__(self, store: Store, adapter_name: str, sink_factory, api_token: str, seed: str = "demo",
                 runner_kw=None):
        self.store, self.adapter_name, self.sink_factory = store, adapter_name, sink_factory
        self.api_token, self.seed, self.runner_kw = api_token, seed, runner_kw or {}
        self.pending = {}            # confirm_token -> (batch_id, t)
        self.live = {}               # batch_id -> (thread, batch)
        self.run_lock = threading.Lock()
        self.lock = threading.Lock()

    def _runner(self) -> Runner:
        return Runner(self.store, get_adapter(self.adapter_name, seed=self.seed), self.sink_factory(), **self.runner_kw)

    def busy(self) -> bool:
        return any(t.is_alive() for t, _ in self.live.values())

    def _start(self, b: Batch) -> None:
        runner = self._runner()

        def work():
            with self.run_lock:
                runner.run(b)
        t = threading.Thread(target=work, daemon=True)
        self.live[b.id] = (t, b)
        t.start()

    # ---- 接口逻辑（与 HTTP 解耦，方便测试） ----
    def preview(self, body: dict):
        job = normalize_job(body.get("job") or {})
        raw = body.get("people")
        if not isinstance(raw, list):
            return 400, {"error": "people 必须是数组"}
        now = time.time()
        dedup = float(job.get("dedup_hours") or 0) * 3600
        people = build_people([x if isinstance(x, dict) else {} for x in raw], int(job["max_people"]),
                              job.get("phone_regex"),
                              recently_called=lambda ph: self.store.last_dial(ph, dedup, now) is not None)
        b = Batch.new(job, people, operator=str(body.get("operator") or "")[:20], adapter=self.adapter_name)
        self.store.save(b)
        tok = secrets.token_urlsafe(16)
        with self.lock:
            self.pending = {k: v for k, v in self.pending.items() if now - v[1] < TOKEN_TTL}
            self.pending[tok] = (b.id, now)
        enforce = self.runner_kw.get("enforce_hours")
        if enforce is None:
            enforce = not get_adapter(self.adapter_name, seed=self.seed).simulated
        return 200, {"batch_id": b.id, "confirm_token": tok, "preview": preview_text(b, enforce_hours=enforce)}

    def confirm(self, bid: str, body: dict):
        tok = str(body.get("confirm_token") or "")
        with self.lock:
            hit = self.pending.get(tok)
            if not hit or hit[0] != bid or time.time() - hit[1] > TOKEN_TTL:
                return 400, {"error": "确认码无效或已过期，请重新生成预览"}
            if self.busy():
                return 409, {"error": "已有批次在拨打，请等它结束后再确认"}
            self.pending.pop(tok, None)
        b = self.store.load(bid)
        self._start(b)
        return 200, {"batch_id": bid, "state": "running"}

    def status(self, bid: str):
        live = self.live.get(bid)
        b = live[1] if live else self.store.load(bid)
        return 200, {"batch_id": bid, "state": b.state, "reason": b.reason, "stats": b.stats(),
                     "text": progress_text(b, b.sink.get("url", "") if b.sink.get("kind") == "bitable" else "")}

    def pause(self, bid: str):
        self.store.load(bid)
        self.store.request_stop(bid)
        live = self.live.get(bid)
        if live:
            live[1].stop = True
        return 200, {"batch_id": bid, "pause_requested": True}

    def resume(self, bid: str, body: dict):
        if body.get("confirm") is not True:
            return 400, {"error": "续打需要显式确认：{\"confirm\": true}"}
        if self.busy():
            return 409, {"error": "已有批次在拨打"}
        b = self.store.load(bid)
        if b.state in ("pending", "done"):
            return 400, {"error": "这个批次不能续打（%s）" % b.state}
        self._start(b)
        return 200, {"batch_id": bid, "state": "running"}

    def route(self, method: str, path: str, auth: str, body: dict):
        if not self.api_token or not hmac.compare_digest(auth or "", "Bearer " + self.api_token):
            return 401, {"error": "未授权"}
        try:
            if method == "POST" and path == "/api/batches/preview":
                return self.preview(body)
            m = re.fullmatch(r"/api/batches/(b[0-9a-f]{8})(?:/(confirm|pause|resume))?", path)
            if not m:
                return 404, {"error": "没有这个接口"}
            bid, act = m.group(1), m.group(2)
            if method == "GET" and not act:
                return self.status(bid)
            if method == "POST" and act == "confirm":
                return self.confirm(bid, body)
            if method == "POST" and act == "pause":
                return self.pause(bid)
            if method == "POST" and act == "resume":
                return self.resume(bid, body)
            return 405, {"error": "方法不支持"}
        except (RosterError, JobError) as e:
            return 400, {"error": str(e)}
        except FileNotFoundError:
            return 404, {"error": "没有这个批次"}


def make_handler(app: App):
    class H(BaseHTTPRequestHandler):
        def _go(self, method):
            n = int(self.headers.get("Content-Length") or 0)
            if n > 2_000_000:
                return self._send(413, {"error": "请求太大"})
            try:
                body = json.loads(self.rfile.read(n).decode("utf-8") or "{}") if n else {}
            except ValueError:
                return self._send(400, {"error": "不是合法 JSON"})
            st, out = app.route(method, self.path.split("?", 1)[0], self.headers.get("Authorization", ""),
                                body if isinstance(body, dict) else {})
            self._send(st, out)

        def _send(self, st, out):
            data = json.dumps(out, ensure_ascii=False).encode()
            self.send_response(st)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            self._go("GET")

        def do_POST(self):
            self._go("POST")

        def log_message(self, fmt, *a):   # 不在日志里打印请求体/号码
            pass
    return H


def serve(host: str, port: int, store: Store, args) -> None:
    token = os.getenv("BATCHCALL_API_TOKEN", "")
    if len(token) < 16:
        raise RuntimeError("请先设置至少 16 位的环境变量 BATCHCALL_API_TOKEN")
    from .cli import make_sink
    adapter = os.getenv("BATCHCALL_ADAPTER", "mock")
    sink_kind = os.getenv("BATCHCALL_SINK", "dry-run")
    app = App(store, adapter, lambda: make_sink(sink_kind, store, args.owner, args.owner_type), token, args.seed,
              {"log": print, "enforce_hours": True if args.enforce_hours else None})
    print(f"批量外呼 HTTP 接口：http://{host}:{port}（适配器 {adapter}，结果写入 {sink_kind}）")
    ThreadingHTTPServer((host, port), make_handler(app)).serve_forever()
