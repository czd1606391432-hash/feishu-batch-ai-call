import json
import unittest

from helpers import new_batch

from batchcall.feishu import BitableSink, FeishuClient, FeishuError


class FakeFeishu:
    """模拟飞书开放平台的 HTTP 层：记录请求，按路径返回假数据。"""

    def __init__(self):
        self.calls = []
        self.token_calls = 0
        self.fail_path = None
        self.rec_seq = 0

    def __call__(self, method, url, headers, body):
        path = url.split("/open-apis", 1)[1]
        data = json.loads(body.decode()) if body else None
        self.calls.append((method, path, data, headers.get("Authorization")))
        if path == "/auth/v3/tenant_access_token/internal":
            self.token_calls += 1
            return 200, {"code": 0, "tenant_access_token": "t-%d" % self.token_calls, "expire": 7200}
        if self.fail_path and self.fail_path in path:
            return 400, {"code": 1254000, "msg": "bad"}
        if method == "POST" and path == "/bitable/v1/apps":
            return 200, {"code": 0, "data": {"app": {"app_token": "APP", "default_table_id": "DEF", "url": "https://example.invalid/base/APP"}}}
        if method == "POST" and path == "/bitable/v1/apps/APP/tables":
            return 200, {"code": 0, "data": {"table_id": "TBL"}}
        if path.endswith("/records/batch_create"):
            recs = []
            for _ in data["records"]:
                self.rec_seq += 1
                recs.append({"record_id": "rec%d" % self.rec_seq})
            return 200, {"code": 0, "data": {"records": recs}}
        return 200, {"code": 0, "data": {}}

    def paths(self, method=None):
        return [p for m, p, _, _ in self.calls if method is None or m == method]

    def bodies(self, suffix):
        return [d for _, p, d, _ in self.calls if p.endswith(suffix)]


def client(fake, clock=None):
    return FeishuClient("app-id-placeholder", "app-secret-placeholder", transport=fake,
                        **({"clock": clock} if clock else {}))


class FeishuTest(unittest.TestCase):
    def test_token_cached_and_refreshed(self):
        fake = FakeFeishu()
        now = [1000.0]
        c = client(fake, clock=lambda: now[0])
        c.call("GET", "/x")
        c.call("GET", "/y")
        self.assertEqual(fake.token_calls, 1)
        self.assertEqual(fake.calls[-1][3], "Bearer t-1")
        now[0] += 7200
        c.call("GET", "/z")
        self.assertEqual(fake.token_calls, 2)

    def test_error_raises(self):
        fake = FakeFeishu()
        fake.fail_path = "/boom"
        with self.assertRaises(FeishuError):
            client(fake).call("POST", "/boom", {})

    def test_ensure_creates_table_permissions_and_rows(self):
        fake = FakeFeishu()
        sink = BitableSink(client(fake), owner_id="owner-placeholder")
        b = new_batch(3)
        sink.ensure(b)
        posts = fake.paths("POST")
        self.assertIn("/bitable/v1/apps", posts)
        self.assertIn("/bitable/v1/apps/APP/tables", posts)
        self.assertIn("DELETE", [m for m, *_ in fake.calls])
        member = fake.bodies("/members?type=bitable&need_notification=false")[0]
        self.assertEqual(member, {"member_type": "openid", "member_id": "owner-placeholder", "perm": "full_access"})
        pub = fake.bodies("/public?type=bitable")[0]
        self.assertEqual(pub["link_share_entity"], "closed")
        self.assertFalse(pub["external_access"])
        created = fake.bodies("/records/batch_create")[0]["records"]
        self.assertEqual(len(created), 3)
        self.assertEqual(created[0]["fields"]["外呼结果"], "待外呼")
        self.assertEqual([p.rid for p in b.people], ["rec1", "rec2", "rec3"])
        self.assertEqual(b.sink["table_id"], "TBL")
        tbl = fake.bodies("/bitable/v1/apps/APP/tables")[0]["table"]
        self.assertEqual(tbl["fields"][0]["field_name"], "姓名")

    def test_no_owner_falls_back_to_configured_share(self):
        fake = FakeFeishu()
        BitableSink(client(fake), fallback_share="tenant_readable").ensure(new_batch(1))
        self.assertEqual(fake.bodies("/public?type=bitable")[0]["link_share_entity"], "tenant_readable")
        self.assertEqual(fake.bodies("/members?type=bitable&need_notification=false"), [])

    def test_existing_app_token(self):
        fake = FakeFeishu()
        BitableSink(client(fake), app_token="APP").ensure(new_batch(1))
        self.assertNotIn("/bitable/v1/apps", fake.paths("POST"))
        self.assertEqual(fake.bodies("/public?type=bitable"), [])

    def test_sync_only_changed_rows_and_adds_tag_columns(self):
        fake = FakeFeishu()
        sink = BitableSink(client(fake))
        b = new_batch(3)
        sink.ensure(b)
        self.assertEqual(sink.sync(b), 0)
        p = b.people[1]
        p.st, p.result, p.call_id, p.summary, p.tags = "done", "已接通", "c-1", "摘要", {"求职意向": "考虑"}
        self.assertEqual(sink.sync(b), 1)
        self.assertEqual(fake.bodies("/fields")[0], {"field_name": "求职意向", "type": 1})
        upd = fake.bodies("/records/batch_update")[0]["records"]
        self.assertEqual(upd[0]["record_id"], "rec2")
        self.assertEqual(upd[0]["fields"]["外呼结果"], "已接通")
        self.assertEqual(sink.sync(b), 0)                  # 没变化不再写
        p.tags["意向等级"] = "A"
        sink.sync(b)
        self.assertEqual(len(fake.bodies("/fields")), 2)   # 只为新标签加列

    def test_notify(self):
        fake = FakeFeishu()
        BitableSink(client(fake), owner_id="someone@example.com", owner_id_type="email").notify(new_batch(1), "完成")
        m, path, body, _ = fake.calls[-1]
        self.assertEqual(path, "/im/v1/messages?receive_id_type=email")
        self.assertEqual(json.loads(body["content"]), {"text": "完成"})


if __name__ == "__main__":
    unittest.main()
