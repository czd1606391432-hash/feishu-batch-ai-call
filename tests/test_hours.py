import datetime as dt
import unittest

from batchcall.hours import CallWindow

UTC = dt.timezone.utc


def u(h, mi=0, s=0, day=21):   # 2026-12-21 是周一
    return dt.datetime(2026, 12, day, h, mi, s, tzinfo=UTC)


class HoursTest(unittest.TestCase):
    def setUp(self):
        self.w = CallWindow.from_config({"timezone": "Asia/Shanghai", "call_hours": {"start": "09:00", "end": "20:00"}})

    def test_boundaries_in_shanghai(self):
        # 上海 = UTC+8
        self.assertFalse(self.w.allows(u(0, 59, 59)))   # 08:59:59
        self.assertTrue(self.w.allows(u(1, 0, 0)))      # 09:00:00 起可拨（左闭）
        self.assertTrue(self.w.allows(u(11, 59, 59)))   # 19:59:59
        self.assertFalse(self.w.allows(u(12, 0, 0)))    # 20:00:00 不可拨（右开）

    def test_independent_of_input_timezone(self):
        from zoneinfo import ZoneInfo
        same_instant = u(1, 30).astimezone(ZoneInfo("America/New_York"))
        self.assertTrue(self.w.allows(same_instant))
        ny = CallWindow.from_config({"timezone": "America/New_York", "call_hours": {"start": 9, "end": 17}})
        self.assertFalse(ny.allows(u(1, 30)))            # 纽约前一天 20:30
        self.assertTrue(ny.allows(u(15, 0)))             # 纽约 10:00

    def test_naive_datetime_rejected(self):
        with self.assertRaises(ValueError):
            self.w.allows(dt.datetime(2026, 12, 21, 10, 0))

    def test_cross_midnight_window(self):
        w = CallWindow.from_config({"timezone": "UTC", "call_hours": {"start": "22:00", "end": "06:00"}})
        self.assertTrue(w.allows(u(23)))
        self.assertTrue(w.allows(u(5, 59)))
        self.assertFalse(w.allows(u(6)))
        self.assertFalse(w.allows(u(12)))

    def test_weekdays(self):
        w = CallWindow.from_config({"timezone": "Asia/Shanghai",
                                    "call_hours": {"start": "09:00", "end": "20:00", "weekdays": [0, 1, 2, 3, 4]}})
        self.assertTrue(w.allows(u(2, day=25)))    # 周五 10:00
        self.assertFalse(w.allows(u(2, day=26)))   # 周六 10:00

    def test_empty_window(self):
        w = CallWindow.from_config({"call_hours": {"start": "09:00", "end": "09:00"}})
        self.assertFalse(w.allows(u(1, 30)))


if __name__ == "__main__":
    unittest.main()
