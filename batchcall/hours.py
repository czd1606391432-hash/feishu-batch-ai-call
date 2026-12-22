"""允许拨打时段。每一通拨打前都要检查，不只是批次开始时。

窗口为左闭右开：9:00–20:00 表示 9:00:00 可以拨，20:00:00 起不可以。
支持跨午夜的窗口（如 22:00–06:00），但招聘场景一般不该这么配。
时区按 job.json 的 timezone（IANA 名称，默认 Asia/Shanghai）计算，与服务器本地时区无关。
"""

from __future__ import annotations

import datetime as _dt
from dataclasses import dataclass

try:
    from zoneinfo import ZoneInfo
except ImportError:  # pragma: no cover - Python < 3.9
    ZoneInfo = None  # type: ignore


def _parse_hm(s) -> _dt.time:
    if isinstance(s, int):
        return _dt.time(s % 24, 0)
    s = str(s).strip()
    if ":" in s:
        h, m = s.split(":", 1)
        return _dt.time(int(h) % 24, int(m))
    return _dt.time(int(s) % 24, 0)


@dataclass
class CallWindow:
    start: _dt.time
    end: _dt.time
    tz: str = "Asia/Shanghai"
    weekdays: tuple = (0, 1, 2, 3, 4, 5, 6)   # 0=周一；默认每天

    @classmethod
    def from_config(cls, cfg: dict) -> "CallWindow":
        hours = cfg.get("call_hours") or {}
        return cls(start=_parse_hm(hours.get("start", "09:00")),
                   end=_parse_hm(hours.get("end", "20:00")),
                   tz=cfg.get("timezone") or "Asia/Shanghai",
                   weekdays=tuple(hours.get("weekdays") or (0, 1, 2, 3, 4, 5, 6)))

    def zone(self):
        if ZoneInfo is None:
            raise RuntimeError("需要 Python 3.9+ 的 zoneinfo")
        return ZoneInfo(self.tz)

    def local(self, now: _dt.datetime) -> _dt.datetime:
        if now.tzinfo is None:
            raise ValueError("now 必须带时区（aware datetime）")
        return now.astimezone(self.zone())

    def allows(self, now: _dt.datetime) -> bool:
        t = self.local(now)
        cur = t.time().replace(tzinfo=None)
        if self.start == self.end:
            return False
        if self.start < self.end:
            ok = self.start <= cur < self.end
            day = t.weekday()
        else:   # 跨午夜：凌晨那一段算前一天的窗口
            ok = cur >= self.start or cur < self.end
            day = t.weekday() if cur >= self.start else (t.weekday() - 1) % 7
        return ok and day in self.weekdays

    def label(self) -> str:
        return f"{self.start.strftime('%H:%M')}–{self.end.strftime('%H:%M')}（{self.tz}）"
