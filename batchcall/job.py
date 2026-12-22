"""岗位与批次配置（job.json）。

示例见 examples/job.example.json。variables 会原样传给外呼平台作为话术变量，
名称与 templates/recruit_followup.md 中的占位符一一对应。
"""

from __future__ import annotations

import json

REQUIRED_VARS = ("Job", "Base")
DEFAULT_VARS = {
    "Company": "",          # 公司名（话术里自报家门用）
    "Job": "",              # 岗位名称
    "Base": "",             # 工作地点
    "JobDescription": "",   # 一两句岗位介绍
    "Salary": "面谈",        # 薪资播报口径
    "FeedbackTime": "3 个工作日",
    "Channel": "",          # 官方招聘渠道
}
DEFAULTS = {
    "max_people": 200,       # 单批上限
    "max_retries": 2,        # 可重试错误（如网络抖动）每人最多再试几次
    "fail_streak": 5,        # 连续多少人拨不出去就停下（多半是线路/账号问题）
    "busy_limit": 3,         # 线路忙连续几次后中断
    "dedup_hours": 24,       # 跨批次去重：多少小时内拨过的号码不再拨；0 表示不检查
    "result_wait_sec": 900,  # 拨出后最多等多久拿结果
    "summary_wait_sec": 120, # 挂断后等通话摘要最多多久
    "tick_sec": 15,          # 轮询间隔
    "retry_wait_sec": 30,
    "timezone": "Asia/Shanghai",
    "call_hours": {"start": "09:00", "end": "20:00"},
    "phone_regex": None,
}


class JobError(ValueError):
    pass


def load_job(path: str) -> dict:
    with open(path, encoding="utf-8") as f:
        raw = json.load(f)
    return normalize_job(raw)


def normalize_job(raw: dict) -> dict:
    if not isinstance(raw, dict):
        raise JobError("job.json 顶层必须是对象")
    cfg = dict(DEFAULTS)
    cfg.update({k: v for k, v in raw.items() if k != "variables"})
    v = dict(DEFAULT_VARS)
    v.update({k: str(x) for k, x in (raw.get("variables") or {}).items() if x is not None})
    missing = [k for k in REQUIRED_VARS if not v.get(k, "").strip()]
    if missing:
        raise JobError("job.json 缺少岗位变量：" + "、".join(missing) + "（请照实填写，不要编）")
    cfg["variables"] = v
    if int(cfg["max_people"]) < 1:
        raise JobError("max_people 必须 ≥ 1")
    return cfg
