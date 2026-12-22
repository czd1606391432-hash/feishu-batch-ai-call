"""测试辅助。测试号码全部是 1380000xxxx 形式的明显假号，只在测试里用代码拼出来。"""

import datetime as dt
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from batchcall.job import normalize_job  # noqa: E402
from batchcall.roster import build_people  # noqa: E402
from batchcall.state import Batch, Store  # noqa: E402


def fake_phone(i: int) -> str:
    return "1380000" + "%04d" % i


def rows(n: int, start: int = 1):
    return [{"姓名": "测试%d" % i, "手机号": fake_phone(i)} for i in range(start, start + n)]


def job(**kw):
    raw = {"variables": {"Company": "示例公司", "Job": "测试工程师", "Base": "测试城市"},
           "tick_sec": 1, "retry_wait_sec": 1, "summary_wait_sec": 5, "result_wait_sec": 60}
    raw.update(kw)
    return normalize_job(raw)


def ts(y, mo, d, h, mi=0, s=0, tz="Asia/Shanghai"):
    from zoneinfo import ZoneInfo
    return dt.datetime(y, mo, d, h, mi, s, tzinfo=ZoneInfo(tz)).timestamp()


class FakeClock:
    def __init__(self, t: float):
        self.t = t
        self.slept = 0.0

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.t += s
        self.slept += s


def new_store():
    d = tempfile.mkdtemp(prefix="batchcall-test-")
    return Store(d)


def new_batch(n=3, adapter="mock", **jobkw):
    j = job(**jobkw)
    return Batch.new(j, build_people(rows(n), int(j["max_people"])), adapter=adapter)
