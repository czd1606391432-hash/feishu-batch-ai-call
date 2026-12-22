"""批次状态持久化：每一步都落盘，进程被杀 / 过了时段 / 手动暂停后都能从断点继续。

状态文件含手机号，权限 600，默认放在 ./.batchcall/（已在 .gitignore 中排除）。
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
import uuid
from typing import List, Optional

from .roster import Person

STATE_CN = {"pending": "待确认", "running": "进行中", "done": "已完成",
            "interrupted": "已中断", "paused": "已暂停"}
ID_RE = re.compile(r"b[0-9a-f]{8}")


class Batch:
    def __init__(self, bid: str, job: dict, people: List[Person], created: float,
                 state: str = "pending", reason: str = "", sink: Optional[dict] = None,
                 operator: str = "", stop: bool = False, adapter: str = ""):
        self.id, self.job, self.people, self.created = bid, job, people, created
        self.state, self.reason, self.sink, self.operator = state, reason, sink or {}, operator
        self.stop, self.adapter = stop, adapter

    @classmethod
    def new(cls, job: dict, people: List[Person], operator: str = "", adapter: str = "") -> "Batch":
        return cls("b" + uuid.uuid4().hex[:8], job, people, time.time(), operator=operator, adapter=adapter)

    def to_dict(self) -> dict:
        return {"id": self.id, "job": self.job, "people": [p.to_dict() for p in self.people],
                "created": self.created, "state": self.state, "reason": self.reason,
                "sink": self.sink, "operator": self.operator, "stop": self.stop, "adapter": self.adapter}

    @classmethod
    def from_dict(cls, d: dict) -> "Batch":
        return cls(d["id"], d["job"], [Person.from_dict(x) for x in d["people"]], d["created"],
                   d.get("state", "pending"), d.get("reason", ""), d.get("sink"), d.get("operator", ""),
                   d.get("stop", False), d.get("adapter", ""))

    def stats(self) -> dict:
        s = {"total": len(self.people), "skip": 0, "todo": 0, "calling": 0,
             "已接通": 0, "未接通": 0, "未拨出": 0, "未查到结果": 0}
        for p in self.people:
            if p.st in ("skip", "todo", "calling"):
                s[p.st] += 1
            else:
                s[p.result or "未查到结果"] = s.get(p.result or "未查到结果", 0) + 1
        s["plan"] = s["total"] - s["skip"]
        s["finished"] = s["已接通"] + s["未接通"] + s["未拨出"] + s["未查到结果"]
        return s


class Store:
    """批次文件 + 拨号日志（跨批次去重用）。"""

    def __init__(self, root: str):
        self.root = root
        self.lock = threading.RLock()

    def _path(self, bid: str) -> str:
        if not ID_RE.fullmatch(bid or ""):
            raise ValueError("批次号格式不对")
        return os.path.join(self.root, bid + ".json")

    def save(self, b: Batch) -> None:
        with self.lock:
            os.makedirs(self.root, mode=0o700, exist_ok=True)
            path = self._path(b.id)
            tmp = path + ".tmp"
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(b.to_dict(), f, ensure_ascii=False, indent=1)
            os.replace(tmp, path)

    def load(self, bid: str) -> Batch:
        with open(self._path(bid), encoding="utf-8") as f:
            return Batch.from_dict(json.load(f))

    def list_ids(self) -> List[str]:
        if not os.path.isdir(self.root):
            return []
        return sorted(f[:-5] for f in os.listdir(self.root) if ID_RE.fullmatch(f[:-5]) and f.endswith(".json"))

    # ---- 暂停标记（另一个进程 / HTTP 接口可以请求暂停正在跑的批次） ----
    def request_stop(self, bid: str) -> None:
        os.makedirs(self.root, mode=0o700, exist_ok=True)
        open(self._path(bid)[:-5] + ".stop", "w").close()

    def stop_requested(self, bid: str) -> bool:
        return os.path.exists(self._path(bid)[:-5] + ".stop")

    def clear_stop(self, bid: str) -> None:
        try:
            os.remove(self._path(bid)[:-5] + ".stop")
        except FileNotFoundError:
            pass

    # ---- 拨号日志 ----
    def _log_path(self) -> str:
        return os.path.join(self.root, "dial_log.jsonl")

    def log_dial(self, phone: str, bid: str, call_id: str, ts: float) -> None:
        with self.lock:
            os.makedirs(self.root, mode=0o700, exist_ok=True)
            fd = os.open(self._log_path(), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            with os.fdopen(fd, "a", encoding="utf-8") as f:
                f.write(json.dumps({"phone": phone, "batch": bid, "call_id": call_id, "ts": ts}) + "\n")

    def last_dial(self, phone: str, within_sec: float, now: float, exclude_batch: str = "") -> Optional[dict]:
        if within_sec <= 0 or not os.path.exists(self._log_path()):
            return None
        hit = None
        with open(self._log_path(), encoding="utf-8") as f:
            for line in f:
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                if r.get("phone") == phone and r.get("batch") != exclude_batch and now - float(r.get("ts") or 0) < within_sec:
                    hit = r
        return hit
