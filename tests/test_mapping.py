import unittest

from helpers import fake_phone, new_batch

from batchcall import mapping
from batchcall.roster import Person

V = {"Job": "测试工程师", "Base": "测试城市"}


class MappingTest(unittest.TestCase):
    def test_result_labels(self):
        p = Person(i=1, name="A", phone=fake_phone(1))
        self.assertEqual(mapping.result_label(p), "待外呼")
        p.st = "calling"
        self.assertEqual(mapping.result_label(p), "通话中")
        p.st, p.result = "done", "已接通"
        self.assertEqual(mapping.result_label(p), "已接通")
        p.st = "skip"
        self.assertEqual(mapping.result_label(p), "不外呼")
        for opt in ("待外呼", "通话中", "已接通", "未接通", "未拨出", "未查到结果", "不外呼"):
            self.assertIn(opt, mapping.RESULT_OPTIONS)

    def test_fields(self):
        p = Person(i=7, name="A", phone=fake_phone(1), note="n", st="done", result="已接通", call_id="c1",
                   t_dial=1766000000.5, duration="1分02秒", hangup="用户挂断", summary="s", attempts=1,
                   tags={"求职意向": "考虑", "备注": "标签里的备注", "空": ""})
        f = mapping.person_fields(p, V)
        self.assertEqual(f["序号"], 7)
        self.assertEqual(f["手机号"], fake_phone(1))
        self.assertEqual(f["外呼时间"], 1766000000 * 1000 + 500)   # 毫秒
        self.assertEqual(f["岗位"], "测试工程师")
        self.assertEqual(f["求职意向"], "考虑")
        self.assertEqual(f["备注"], "n")
        self.assertEqual(f["备注（标签）"], "标签里的备注")    # 与固定列重名加后缀
        self.assertNotIn("空", f)
        self.assertEqual(mapping.person_fields(p, V, mask_phone=True)["手机号"], "138****0001")

    def test_no_time_before_dial_and_schema_consistent(self):
        p = Person(i=1, name="A", phone=fake_phone(1))
        self.assertNotIn("外呼时间", mapping.person_fields(p, V))
        names = [f["field_name"] for f in mapping.FIELD_SCHEMA]
        self.assertEqual(names, mapping.BASE_COLUMNS)

    def test_sig_changes_with_content(self):
        p = Person(i=1, name="A", phone=fake_phone(1))
        s1 = mapping.fields_sig(mapping.person_fields(p, V))
        p.summary = "新摘要"
        self.assertNotEqual(s1, mapping.fields_sig(mapping.person_fields(p, V)))

    def test_table_name(self):
        b = new_batch(1)
        n = mapping.table_name({"Job": "后端 / 开发"}, 1766282400, "Asia/Shanghai")
        self.assertTrue(n.startswith("批量外呼_后端开发_"))
        self.assertTrue(b.id.startswith("b"))


if __name__ == "__main__":
    unittest.main()
