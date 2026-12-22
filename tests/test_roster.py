import unittest

from helpers import fake_phone, rows

from batchcall.roster import RosterError, build_people, mask_phone, normalize_phone, read_csv


class RosterTest(unittest.TestCase):
    def test_read_csv_chinese_and_english_headers_with_bom(self):
        text = "\ufeff姓名,手机号,备注\n测试1,%s,内推\n" % fake_phone(1)
        r = read_csv(text)
        self.assertEqual(r[0]["姓名"], "测试1")
        r2 = read_csv("name,phone\nA,%s\n" % fake_phone(2))
        self.assertEqual(build_people(r2)[0].phone, fake_phone(2))

    def test_missing_columns(self):
        with self.assertRaises(RosterError):
            read_csv("姓名,邮箱\nA,x\n")
        with self.assertRaises(RosterError):
            read_csv("")

    def test_normalize(self):
        self.assertEqual(normalize_phone("+86 138 0000 0007"), fake_phone(7))
        self.assertEqual(normalize_phone("138-0000-0008"), fake_phone(8))
        self.assertEqual(mask_phone(fake_phone(9)), "138****0009")

    def test_invalid_rows_are_skipped_with_reason(self):
        rs = rows(2) + [{"姓名": "坏号", "手机号": "12345"}, {"姓名": "", "手机号": fake_phone(50)},
                        {"姓名": "重复", "手机号": fake_phone(1)}]
        ps = build_people(rs)
        self.assertEqual([p.st for p in ps], ["todo", "todo", "skip", "skip", "skip"])
        self.assertEqual([p.err for p in ps[2:]], ["手机号格式不对", "没有姓名", "名单里重复"])
        self.assertEqual([p.i for p in ps], [1, 2, 3, 4, 5])

    def test_batch_limit(self):
        self.assertEqual(len(build_people(rows(200), max_people=200)), 200)
        with self.assertRaises(RosterError) as cm:
            build_people(rows(201), max_people=200)
        self.assertIn("201", str(cm.exception))
        with self.assertRaises(RosterError):
            build_people(rows(4), max_people=3)

    def test_recently_called_and_all_invalid(self):
        ps = build_people(rows(3), recently_called=lambda ph: ph == fake_phone(2))
        self.assertEqual(ps[1].err, "近期已经拨打过")
        with self.assertRaises(RosterError):
            build_people([{"姓名": "a", "手机号": "1"}])
        with self.assertRaises(RosterError):
            build_people([])

    def test_custom_phone_regex(self):
        ps = build_people([{"name": "A", "phone": "5551234"}, {"name": "B", "phone": fake_phone(1)}],
                          phone_regex=r"\d{7}")
        self.assertEqual([p.st for p in ps], ["todo", "skip"])


if __name__ == "__main__":
    unittest.main()
