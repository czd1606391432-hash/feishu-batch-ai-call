import unittest
import urllib.parse

from batchcall.adapters.aliyun import AliyunAICallAdapter, sign_rpc


class Fake:
    def __init__(self, responses):
        self.responses, self.sent = list(responses), []

    def __call__(self, url, body):
        self.sent.append(dict(urllib.parse.parse_qsl(body.decode())))
        return self.responses.pop(0)


def adapter(fake):
    return AliyunAICallAdapter("AK_PLACEHOLDER", "SK_PLACEHOLDER", "aicall.example.invalid", "2000-01-01",
                               "TASK_PLACEHOLDER", "WS_PLACEHOLDER", "DialActionPlaceholder", transport=fake, page_size=2)


class AliyunTest(unittest.TestCase):
    def test_signature_is_verifiable(self):
        fake = Fake([{"CallId": "c1", "Code": "OK"}])
        adapter(fake).dial("A", "phone-placeholder", {"Job": "X"})
        sent = fake.sent[0]
        sig = sent.pop("Signature")
        self.assertEqual(sig, sign_rpc(sent, "SK_PLACEHOLDER"))
        self.assertEqual(sent["Action"], "DialActionPlaceholder")
        self.assertEqual(sent["TaskId"], "TASK_PLACEHOLDER")
        self.assertIn('"Name": "A"', sent["Variables"])

    def test_dial_error_classification(self):
        fake = Fake([{"Code": "Throttling", "Message": "并发已满"}, {"Code": "X", "Message": "外呼额度不足"},
                     {"Code": "X", "Message": "Request timeout"}, {"Code": "X", "Message": "号码无效"}])
        a = adapter(fake)
        self.assertTrue(a.dial("A", "p", {}).busy)
        self.assertTrue(a.dial("A", "p", {}).systemic)
        self.assertTrue(a.dial("A", "p", {}).retryable)
        r = a.dial("A", "p", {})
        self.assertFalse(r.retryable or r.busy or r.systemic)
        self.assertEqual(r.error, "号码无效")

    def test_fetch_paginates_and_parses(self):
        page1 = {"Data": {"Records": [{"CallId": "x"}, {"CallId": "c1", "CallEndTime": "t", "DisplayStatus": "0"}]}}
        page2 = {"Records": [{"CallId": "c2", "CallEndTime": "t", "DisplayStatus": "1", "DurationText": "1分",
                              "CallSummary": "s", "StructuredLabelTags": [{"Key": "求职意向", "Value": ["考虑"]}]}]}
        fake = Fake([page1, page2])
        out = adapter(fake).fetch(["c1", "c2"])
        self.assertFalse(out["c1"].connected)
        self.assertTrue(out["c1"].ended)
        self.assertTrue(out["c2"].connected)
        self.assertEqual(out["c2"].tags, {"求职意向": "考虑"})
        self.assertEqual([s["Current"] for s in fake.sent], ["1", "2"])
        self.assertEqual(fake.sent[0]["Action"], "ReadOutboundTaskCallList")

    def test_from_env_requires_vars(self):
        import os
        from unittest import mock
        with mock.patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(RuntimeError):
                AliyunAICallAdapter.from_env()


if __name__ == "__main__":
    unittest.main()
