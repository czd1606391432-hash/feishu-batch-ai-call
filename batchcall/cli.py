"""命令行入口：python -m batchcall <命令> ...

  preview  名单.csv --job job.json            只看预览，不拨打
  run      名单.csv --job job.json [--yes]    预览 → 确认 → 逐个拨打
  resume   <批次号> [--yes]                   从断点继续
  status   <批次号>                           查看进度
  pause    <批次号>                           请求暂停正在跑的批次（当前通话结束后停下）
  list                                        列出本地批次
  serve    [--host 127.0.0.1 --port 8787]     启动可选的 HTTP 接口
"""

from __future__ import annotations

import argparse
import os
import re
import sys
import time

from . import __version__
from .adapters import get_adapter
from .feishu import BitableSink, DryRunSink, Sink
from .job import JobError, load_job
from .roster import RosterError, build_people, read_csv
from .runner import Runner, preview_text, progress_text
from .state import Batch, Store

CONFIRM_WORDS = {"确认", "确认外呼", "yes", "y", "YES", "Y"}


def load_env_file(path: str) -> None:
    """极简 .env 读取：KEY=VALUE，# 开头为注释；已存在的环境变量不覆盖。"""
    if not path or not os.path.exists(path):
        return
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            v = v.strip()
            if v[:1] in ("'", '"') and v[-1:] == v[:1]:
                v = v[1:-1]
            else:
                v = re.split(r"\s+#", v, maxsplit=1)[0].strip()      # 去掉行尾注释
            os.environ.setdefault(k.strip(), v)


def make_sink(kind: str, store: Store, owner: str = "", owner_type: str = "") -> Sink:
    if kind in ("feishu", "bitable"):
        return BitableSink.from_env(owner, owner_type)
    return DryRunSink(store.root)


def _confirm(prompt: str, assume_yes: bool) -> bool:
    if assume_yes:
        return True
    if not sys.stdin.isatty():
        print("没有交互终端，无法确认。确认无误后请加 --yes 重新执行。")
        return False
    ans = input(prompt).strip()
    return ans in CONFIRM_WORDS


def _runner(args, store: Store, adapter, sink: Sink) -> Runner:
    sleep = time.sleep
    if adapter.simulated and not args.real_time:
        sleep = lambda s: time.sleep(min(s, 0.02))   # noqa: E731 模拟模式不必真等
    enforce = True if args.enforce_hours else None
    return Runner(store, adapter, sink, sleep=sleep, log=print, enforce_hours=enforce)


def _prepare(args, store: Store) -> Batch:
    job = load_job(args.job)
    if args.max_people:
        job["max_people"] = min(int(args.max_people), int(job["max_people"]))
    with open(args.roster, encoding="utf-8-sig") as f:
        rows = read_csv(f.read())
    now = time.time()
    dedup_sec = float(job.get("dedup_hours") or 0) * 3600
    people = build_people(rows, int(job["max_people"]), job.get("phone_regex"),
                          recently_called=lambda ph: store.last_dial(ph, dedup_sec, now) is not None)
    return Batch.new(job, people, operator=args.operator or "", adapter=args.adapter)


def cmd_preview(args, store: Store) -> int:
    b = _prepare(args, store)
    adapter = get_adapter(args.adapter, seed=args.seed) if args.adapter == "mock" else None
    enforce = args.enforce_hours or not (adapter and adapter.simulated)
    print(preview_text(b, enforce_hours=enforce))
    return 0


def cmd_run(args, store: Store) -> int:
    b = _prepare(args, store)
    adapter = get_adapter(args.adapter, seed=args.seed)
    runner = _runner(args, store, adapter, make_sink(args.sink, store, args.owner, args.owner_type))
    print(preview_text(b, enforce_hours=runner.enforce_hours))
    if not adapter.simulated:
        print("⚠️ 这将真实拨打以上号码。请确认已取得被叫同意，且符合当地法规。")
    if not _confirm("回复「确认」开始拨打，其他任意输入取消：", args.yes):
        print("已取消，没有拨打任何电话。")
        return 1
    store.save(b)
    b.sink["requested"] = args.sink
    b = runner.run(b)
    print()
    print(progress_text(b, runner.sink.link(b)))
    return 0 if b.state == "done" else 2


def cmd_resume(args, store: Store) -> int:
    b = store.load(args.batch)
    if b.state == "done":
        print(progress_text(b))
        return 0
    adapter = get_adapter(b.adapter or "mock", seed=args.seed)
    kind = b.sink.get("requested") or b.sink.get("kind") or "dry-run"
    runner = _runner(args, store, adapter, make_sink(kind, store, args.owner, args.owner_type))
    print(progress_text(b))
    if not _confirm("回复「确认」从断点继续拨打：", args.yes):
        print("已取消。")
        return 1
    b = runner.run(b)
    print()
    print(progress_text(b, runner.sink.link(b)))
    return 0 if b.state == "done" else 2


def cmd_status(args, store: Store) -> int:
    b = store.load(args.batch)
    print(progress_text(b, b.sink.get("url", "")))
    return 0


def cmd_pause(args, store: Store) -> int:
    store.load(args.batch)
    store.request_stop(args.batch)
    print(f"已请求暂停批次 {args.batch}：当前通话结束后停下，之后可用 resume 继续。")
    return 0


def cmd_list(args, store: Store) -> int:
    for bid in store.list_ids():
        b = store.load(bid)
        s = b.stats()
        print(f"{bid}  {b.state:<11} {b.job['variables'].get('Job')}  {s['finished']}/{s['plan']}")
    return 0


def cmd_serve(args, store: Store) -> int:
    from .server import serve
    serve(args.host, args.port, store, args)
    return 0


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="batchcall", description="批量 AI 外呼 → 飞书多维表格")
    ap.add_argument("--version", action="version", version=__version__)
    ap.add_argument("--state-dir", default=os.getenv("BATCHCALL_STATE_DIR", ".batchcall"),
                    help="批次状态目录（含手机号，默认 ./.batchcall）")
    ap.add_argument("--env-file", default=".env")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def common(p, roster=True):
        if roster:
            p.add_argument("roster", help="名单 CSV（列：姓名,手机号[,备注]）")
            p.add_argument("--job", required=True, help="岗位与批次配置 job.json")
            p.add_argument("--adapter", default=os.getenv("BATCHCALL_ADAPTER", "mock"), help="mock / aliyun")
            p.add_argument("--sink", default=os.getenv("BATCHCALL_SINK", "dry-run"), help="dry-run / feishu")
            p.add_argument("--max-people", type=int, help="进一步收紧单批上限")
            p.add_argument("--operator", help="发起人（只写进批次记录）")
        p.add_argument("--seed", default="demo", help="mock 结果的随机种子")
        p.add_argument("--owner", default="", help="发起人的飞书 open_id 或邮箱：表格授权 + 结束私信")
        p.add_argument("--owner-type", default="", help="open_id / email（默认读 FEISHU_OWNER_ID_TYPE）")
        p.add_argument("--yes", action="store_true", help="跳过交互确认（已经看过预览时用）")
        p.add_argument("--enforce-hours", action="store_true", help="mock 模式也检查拨打时段")
        p.add_argument("--real-time", action="store_true", help="mock 模式也按真实间隔等待")

    common(sub.add_parser("preview", help="只生成预览"))
    common(sub.add_parser("run", help="预览、确认并开始拨打"))
    p = sub.add_parser("resume", help="从断点继续")
    p.add_argument("batch")
    common(p, roster=False)
    for name in ("status", "pause"):
        sub.add_parser(name).add_argument("batch")
    sub.add_parser("list")
    p = sub.add_parser("serve", help="启动 HTTP 接口")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8787)
    common(p, roster=False)
    return ap


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    load_env_file(args.env_file)
    store = Store(args.state_dir)
    fn = {"preview": cmd_preview, "run": cmd_run, "resume": cmd_resume, "status": cmd_status,
          "pause": cmd_pause, "list": cmd_list, "serve": cmd_serve}[args.cmd]
    try:
        return fn(args, store)
    except (RosterError, JobError, FileNotFoundError, ValueError, RuntimeError) as e:
        print("❌ " + str(e), file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\n已中断。可用 resume 从断点继续。", file=sys.stderr)
        return 130
