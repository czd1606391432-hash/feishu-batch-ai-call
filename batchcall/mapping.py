"""把一个人的外呼状态映射成飞书多维表格的一行。

固定列见 BASE_COLUMNS；外呼平台返回的结构化标签（意向、到岗时间等）按标签名自动加列，
与固定列重名时加后缀「（标签）」。
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import Dict, List

from .roster import Person

RESULT_OPTIONS = ["待外呼", "通话中", "已接通", "未接通", "未拨出", "未查到结果", "不外呼"]
BASE_COLUMNS = ["姓名", "序号", "手机号", "外呼结果", "外呼时间", "通话时长", "挂断方", "通话摘要",
                "未外呼/未拨出原因", "备注", "岗位", "工作地点", "通话编号", "拨打次数"]

# 飞书多维表格字段类型：1 文本，2 数字，3 单选，5 日期
FIELD_SCHEMA: List[dict] = (
    [{"field_name": "姓名", "type": 1},
     {"field_name": "序号", "type": 2, "property": {"formatter": "0"}},
     {"field_name": "手机号", "type": 1},
     {"field_name": "外呼结果", "type": 3,
      "property": {"options": [{"name": n, "color": i} for i, n in enumerate(RESULT_OPTIONS)]}},
     {"field_name": "外呼时间", "type": 5, "property": {"date_formatter": "yyyy-MM-dd HH:mm"}}]
    + [{"field_name": n, "type": 1} for n in BASE_COLUMNS[5:13]]
    + [{"field_name": "拨打次数", "type": 2, "property": {"formatter": "0"}}]
)


def result_label(p: Person) -> str:
    return {"skip": "不外呼", "todo": "待外呼", "calling": "通话中"}.get(p.st) or p.result or "未查到结果"


def tag_column(key: str) -> str:
    key = re.sub(r"\s+", " ", str(key)).strip()[:40]
    return key + "（标签）" if key in BASE_COLUMNS else key


def person_fields(p: Person, variables: Dict[str, str], mask_phone: bool = False) -> dict:
    from .roster import mask_phone as _mask
    f = {"姓名": p.name or "（没有姓名）", "序号": p.i,
         "手机号": _mask(p.phone) if mask_phone else p.phone,
         "外呼结果": result_label(p), "通话时长": p.duration, "挂断方": p.hangup,
         "通话摘要": p.summary, "未外呼/未拨出原因": p.err, "备注": p.note,
         "岗位": variables.get("Job", ""), "工作地点": variables.get("Base", ""),
         "通话编号": p.call_id, "拨打次数": p.attempts}
    if p.t_dial:
        f["外呼时间"] = int(float(p.t_dial) * 1000)     # 飞书日期字段用毫秒时间戳
    for k, v in (p.tags or {}).items():
        if k and v:
            f[tag_column(k)] = str(v)[:500]
    return f


def fields_sig(f: dict) -> str:
    return hashlib.sha256(json.dumps(f, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:16]


def table_name(variables: Dict[str, str], created_ts: float, tz: str = "Asia/Shanghai") -> str:
    import datetime
    try:
        from zoneinfo import ZoneInfo
        t = datetime.datetime.fromtimestamp(created_ts, ZoneInfo(tz))
    except Exception:
        t = datetime.datetime.fromtimestamp(created_ts)
    job = re.sub(r"[\\/:*?\"<>|\s]+", "", variables.get("Job", ""))[:20]
    return "批量外呼_%s_%s" % (job, t.strftime("%Y%m%d-%H%M"))
