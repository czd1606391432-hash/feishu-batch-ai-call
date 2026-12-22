import contextlib
import io
import os
import tempfile
import unittest

from helpers import fake_phone, new_store

from batchcall.cli import main
from batchcall.server import App
from batchcall.state import Store

JOB = '{"variables": {"Job": "测试工程师", "Base": "测试城市", "Company": "示例公司"}}'


def files(n=3):
    d = tempfile.mkdtemp(prefix="batchcall-cli-")
    roster = os.path.join(d, "names.csv")
    with open(roster, "w", encoding="utf-8") as f:
        f.write("姓名,手机号\n" + "".join("测试%d,%s\n" % (i, fake_phone(i)) for i in range(1, n + 1)))
    job = os.path.join(d, "job.json")
    with open(job, "w", encoding="utf-8") as f:
        f.write(JOB)
    return d, roster, job


def run_cli(*argv):
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
        code = main(list(argv))
    return code, out.getvalue()


class CliTest(unittest.TestCase):
    def test_mock_run_end_to_end(self):
        d, roster, job = files(3)
        state = os.path.join(d, "state")
        code, out = run_cli("--state-dir", state, "--env-file", "", "run", roster, "--job", job, "--yes")
        self.assertEqual(code, 0, out)
        self.assertIn("批量外呼预览", out)
        self.assertIn("已完成", out)
        self.assertNotIn(fake_phone(1), out)          # 输出里只出现打码号码
        bid = Store(state).list_ids()[0]
        self.assertTrue(os.path.exists(os.path.join(state, bid + ".rows.csv")))
        code, out = run_cli("--state-dir", state, "status", bid)
        self.assertIn("已完成", out)
        code, out = run_cli("--state-dir", state, "list")
        self.assertIn(bid, out)

    def test_run_without_confirmation_dials_nothing(self):
        d, roster, job = files(2)
        state = os.path.join(d, "state")
        from unittest import mock
        with mock.patch("sys.stdin", io.StringIO("")):           # 非交互终端：拒绝执行
            code, out = run_cli("--state-dir", state, "--env-file", "", "run", roster, "--job", job)
        self.assertEqual(code, 1)
        self.assertIn("没有拨打任何电话", out)
        tty = io.StringIO("")
        tty.isatty = lambda: True
        with mock.patch("sys.stdin", tty), mock.patch("builtins.input", return_value="好的"):
            code, out = run_cli("--state-dir", state, "--env-file", "", "run", roster, "--job", job)
        self.assertEqual(code, 1)                                 # 只有「确认」才算
        self.assertEqual(Store(state).list_ids(), [])
        with mock.patch("sys.stdin", tty), mock.patch("builtins.input", return_value="确认"):
            code, out = run_cli("--state-dir", state, "--env-file", "", "run", roster, "--job", job)
        self.assertEqual(code, 0, out)

    def test_preview_and_limit(self):
        d, roster, job = files(5)
        code, out = run_cli("--state-dir", os.path.join(d, "s"), "preview", roster, "--job", job)
        self.assertEqual(code, 0)
        self.assertIn("将外呼 5 人", out)
        code, out = run_cli("--state-dir", os.path.join(d, "s"), "run", roster, "--job", job, "--max-people", "4", "--yes")
        self.assertEqual(code, 1)
        self.assertIn("一批最多 4 人", out)


class ServerTest(unittest.TestCase):
    def setUp(self):
        from batchcall.feishu import DryRunSink
        self.store = new_store()
        self.app = App(self.store, "mock", lambda: DryRunSink(self.store.root, echo=lambda s: None), "x" * 20,
                       runner_kw={"sleep": lambda s: None})
        self.auth = "Bearer " + "x" * 20
        self.body = {"job": {"variables": {"Job": "测试工程师", "Base": "测试城市"}},
                     "people": [{"name": "测试%d" % i, "phone": fake_phone(i)} for i in range(1, 4)]}

    def test_auth_required(self):
        st, _ = self.app.route("POST", "/api/batches/preview", "", self.body)
        self.assertEqual(st, 401)
        st, _ = self.app.route("POST", "/api/batches/preview", "Bearer wrong", self.body)
        self.assertEqual(st, 401)

    def test_preview_confirm_status(self):
        st, out = self.app.route("POST", "/api/batches/preview", self.auth, self.body)
        self.assertEqual(st, 200)
        bid, tok = out["batch_id"], out["confirm_token"]
        self.assertEqual(self.store.load(bid).state, "pending")
        st, _ = self.app.route("POST", f"/api/batches/{bid}/confirm", self.auth, {"confirm_token": "bad"})
        self.assertEqual(st, 400)
        st, _ = self.app.route("POST", f"/api/batches/{bid}/confirm", self.auth, {"confirm_token": tok})
        self.assertEqual(st, 200)
        self.app.live[bid][0].join(5)
        st, out = self.app.route("GET", f"/api/batches/{bid}", self.auth, {})
        self.assertEqual(out["state"], "done")
        st, _ = self.app.route("POST", f"/api/batches/{bid}/confirm", self.auth, {"confirm_token": tok})
        self.assertEqual(st, 400)                    # token 一次性

    def test_resume_needs_explicit_confirm_and_limit(self):
        st, out = self.app.route("POST", "/api/batches/preview", self.auth, self.body)
        st, _ = self.app.route("POST", f"/api/batches/{out['batch_id']}/resume", self.auth, {})
        self.assertEqual(st, 400)
        big = dict(self.body, people=[{"name": "a", "phone": fake_phone(i)} for i in range(201)])
        st, out = self.app.route("POST", "/api/batches/preview", self.auth, big)
        self.assertEqual(st, 400)
        self.assertIn("200", out["error"])
        st, _ = self.app.route("GET", "/api/batches/b00000000", self.auth, {})
        self.assertEqual(st, 404)


if __name__ == "__main__":
    unittest.main()


class EnvFileTest(unittest.TestCase):
    def test_inline_comments_and_quotes(self):
        from unittest import mock
        from batchcall.cli import load_env_file
        d = tempfile.mkdtemp()
        p = os.path.join(d, ".env")
        with open(p, "w") as f:
            f.write("# c\nBC_T1=mock   # 注释\nBC_T2=\"a #b\"\nBC_T3=\n")
        with mock.patch.dict(os.environ, {}, clear=False):
            load_env_file(p)
            self.assertEqual(os.environ["BC_T1"], "mock")
            self.assertEqual(os.environ["BC_T2"], "a #b")
            self.assertEqual(os.environ["BC_T3"], "")
