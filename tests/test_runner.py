import unittest

from helpers import FakeClock, fake_phone, new_batch, new_store, ts

from batchcall.adapters.base import CallAdapter
from batchcall.adapters.mock import MockAdapter
from batchcall.feishu import Sink
from batchcall.runner import Runner, preview_text, progress_text


class MemSink(Sink):
    def __init__(self, fail=False):
        self.fail, self.syncs, self.notes = fail, 0, []

    def ensure(self, b):
        if self.fail:
            raise RuntimeError("飞书挂了")
        b.sink["kind"] = "mem"

    def sync(self, b):
        if self.fail:
            raise RuntimeError("飞书挂了")
        self.syncs += 1
        return 0

    def notify(self, b, text):
        self.notes.append(text)


IN_HOURS = ts(2026, 12, 21, 10)       # 周一 10:00（上海）
AFTER_HOURS = ts(2026, 12, 21, 21)


def make(adapter=None, clock_t=IN_HOURS, enforce=True, sink=None, store=None):
    clock = FakeClock(clock_t)
    store = store or new_store()
    adapter = adapter or MockAdapter(script={})
    r = Runner(store, adapter, sink or MemSink(), clock=clock, sleep=clock.sleep, enforce_hours=enforce)
    return r, clock, store, adapter


def connected_script(n, start=1):
    return {fake_phone(i): ["connected"] for i in range(start, start + n)}


class RunnerTest(unittest.TestCase):
    def test_happy_path(self):
        r, clock, store, ad = make(MockAdapter(script=connected_script(3)))
        b = r.run(new_batch(3))
        self.assertEqual(b.state, "done")
        self.assertEqual(b.stats()["已接通"], 3)
        self.assertEqual(ad.dial_log, [fake_phone(1), fake_phone(2), fake_phone(3)])
        self.assertTrue(all(p.tags.get("求职意向") for p in b.people))
        self.assertEqual(len(r.sink.notes), 1)
        self.assertEqual(store.load(b.id).state, "done")

    def test_outside_hours_no_dial_then_resume(self):
        store = new_store()
        r, clock, _, ad = make(MockAdapter(script=connected_script(2)), clock_t=AFTER_HOURS, store=store)
        b = r.run(new_batch(2))
        self.assertEqual(b.state, "interrupted")
        self.assertIn("不在允许拨打时段", b.reason)
        self.assertEqual(ad.dial_log, [])
        r2, _, _, ad2 = make(MockAdapter(script=connected_script(2)), clock_t=ts(2026, 12, 22, 9), store=store)
        b2 = r2.run(store.load(b.id))
        self.assertEqual(b2.state, "done")
        self.assertEqual(len(ad2.dial_log), 2)

    def test_hours_checked_before_every_call(self):
        # 19:59:50 开始，tick=1s/结果立即返回，每人约 2 秒；20:00 之后不再拨下一位
        store = new_store()
        r, clock, _, ad = make(MockAdapter(script=connected_script(20)), clock_t=ts(2026, 12, 21, 19, 59, 50), store=store)
        b = r.run(new_batch(20))
        self.assertEqual(b.state, "interrupted")
        dialed = len(ad.dial_log)
        self.assertTrue(0 < dialed < 20)
        self.assertTrue(all(p.st == "todo" for p in b.people[dialed:]))
        # 次日续打：从断点继续，已拨过的人不重拨
        r2, _, _, ad2 = make(MockAdapter(script=connected_script(20)), clock_t=ts(2026, 12, 22, 9), store=store)
        b2 = r2.run(store.load(b.id))
        self.assertEqual(b2.state, "done")
        self.assertEqual(ad2.dial_log, [fake_phone(i) for i in range(dialed + 1, 21)])
        self.assertEqual(b2.stats()["已接通"], 20)

    def test_mock_ignores_hours_by_default_but_real_adapter_enforces(self):
        clock = FakeClock(AFTER_HOURS)
        r = Runner(new_store(), MockAdapter(script=connected_script(1)), MemSink(), clock=clock, sleep=clock.sleep)
        self.assertFalse(r.enforce_hours)
        self.assertEqual(r.run(new_batch(1)).state, "done")

        class Real(CallAdapter):
            pass
        self.assertTrue(Runner(new_store(), Real(), MemSink()).enforce_hours)

    def test_dedup_within_batch_double_check(self):
        r, clock, store, ad = make(MockAdapter(script=connected_script(3)))
        b = new_batch(3)
        b.people[2].phone = b.people[0].phone      # 模拟状态文件被改出重复号码
        b = r.run(b)
        self.assertEqual(ad.dial_log.count(fake_phone(1)), 1)
        self.assertEqual(b.people[2].st, "skip")
        self.assertIn("重复", b.people[2].err)

    def test_dedup_across_batches(self):
        store = new_store()
        r, *_ = make(MockAdapter(script=connected_script(2)), store=store)
        r.run(new_batch(2))
        r2, _, _, ad2 = make(MockAdapter(script=connected_script(3)), store=store)
        b2 = r2.run(new_batch(3))
        self.assertEqual(ad2.dial_log, [fake_phone(3)])
        self.assertEqual([p.err for p in b2.people[:2]], ["近期已经拨打过"] * 2)
        r3, _, _, ad3 = make(MockAdapter(script=connected_script(2)), store=store)
        r3.run(new_batch(2, dedup_hours=0))       # 关闭跨批次去重
        self.assertEqual(len(ad3.dial_log), 2)

    def test_resume_after_crash_does_not_redial(self):
        store = new_store()
        ad = MockAdapter(script=connected_script(3))
        b = new_batch(3)
        # 第 1 位：已拨出、结果未取回；第 2 位：拨号请求发出后崩溃；第 3 位：没打
        res = ad.dial("测试1", fake_phone(1), {})
        b.people[0].st, b.people[0].call_id, b.people[0].t_dial = "calling", res.call_id, IN_HOURS
        b.people[1].st = "dialing"
        b.state = "running"
        store.save(b)
        ad.dial_log.clear()
        r, *_ = make(ad, store=store)
        b2 = r.run(store.load(b.id))
        self.assertEqual(b2.state, "done")
        self.assertEqual(ad.dial_log, [fake_phone(3)])
        self.assertEqual(b2.people[0].result, "已接通")
        self.assertEqual(b2.people[1].result, "未查到结果")
        self.assertIn("人工核对", b2.people[1].err)

    def test_retry_has_upper_bound(self):
        r, clock, store, ad = make(MockAdapter(script={fake_phone(1): ["retry"] * 10, **connected_script(1, 2)}))
        b = r.run(new_batch(2, max_retries=2))
        self.assertEqual(b.people[0].attempts, 3)
        self.assertEqual(b.people[0].result, "未拨出")
        self.assertEqual(ad.dial_log.count(fake_phone(1)), 3)
        self.assertEqual(b.people[1].result, "已接通")

    def test_retry_then_success(self):
        r, *_ = make(MockAdapter(script={fake_phone(1): ["retry", "connected"]}))
        b = r.run(new_batch(1))
        self.assertEqual((b.people[0].attempts, b.people[0].result), (2, "已接通"))

    def test_busy_limit_interrupts_without_consuming_attempts(self):
        r, *_ = make(MockAdapter(script={fake_phone(1): ["busy"] * 5}))
        b = r.run(new_batch(1, busy_limit=3))
        self.assertEqual(b.state, "interrupted")
        self.assertIn("占线", b.reason)
        self.assertEqual((b.people[0].st, b.people[0].attempts), ("todo", 0))

    def test_systemic_error_stops_batch(self):
        r, _, _, ad = make(MockAdapter(script={fake_phone(1): ["systemic"]}))
        b = r.run(new_batch(3))
        self.assertEqual(b.state, "interrupted")
        self.assertIn("额度", b.reason)
        self.assertEqual(len(ad.dial_log), 1)
        self.assertEqual(b.people[0].st, "todo")

    def test_fail_streak(self):
        r, _, _, ad = make(MockAdapter(script={fake_phone(i): ["fail"] for i in range(1, 6)}))
        b = r.run(new_batch(5, fail_streak=3))
        self.assertEqual(b.state, "interrupted")
        self.assertEqual(len(ad.dial_log), 3)
        self.assertIn("连续 3 人", b.reason)

    def test_pause_request(self):
        store = new_store()
        b = new_batch(3)
        store.save(b)
        store.request_stop(b.id)
        r, _, _, ad = make(MockAdapter(script=connected_script(3)), store=store)
        # run() 开始时清掉旧的暂停标记；这里在第一通之后再请求暂停
        orig = ad.dial

        def dial_then_pause(*a):
            res = orig(*a)
            store.request_stop(b.id)
            return res
        ad.dial = dial_then_pause
        b = r.run(b)
        self.assertEqual(b.state, "paused")
        self.assertEqual(len(ad.dial_log), 1)
        self.assertEqual(b.people[0].result, "已接通")     # 进行中的通话会等它结束

    def test_wait_for_summary_then_timeout(self):
        class NoSummary(MockAdapter):
            def fetch(self, ids):
                out = super().fetch(ids)
                for rec in out.values():
                    rec.summary = ""
                return out
        r, clock, *_ = make(NoSummary(script=connected_script(1)))
        b = r.run(new_batch(1, summary_wait_sec=5))
        self.assertEqual(b.people[0].result, "已接通")
        self.assertGreaterEqual(clock.slept, 5)

    def test_result_wait_timeout(self):
        r, clock, *_ = make(MockAdapter(script={fake_phone(1): ["silent"]}))
        b = r.run(new_batch(1, result_wait_sec=30))
        self.assertEqual(b.people[0].result, "未查到结果")
        self.assertGreater(clock.slept, 30)

    def test_sink_failure_does_not_block_dialing(self):
        r, *_ = make(MockAdapter(script=connected_script(2)), sink=MemSink(fail=True))
        b = r.run(new_batch(2))
        self.assertEqual(b.state, "done")
        self.assertIn("飞书挂了", b.sink.get("last_error", ""))

    def test_texts(self):
        b = new_batch(3)
        t = preview_text(b)
        self.assertIn("还没有开始拨打", t)
        self.assertIn("138****0001", t)
        self.assertNotIn(fake_phone(1), t)
        b.state, b.reason = "interrupted", "x"
        self.assertIn("resume " + b.id, progress_text(b))


if __name__ == "__main__":
    unittest.main()
