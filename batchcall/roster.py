"""名单解析与校验。

输入 CSV（UTF-8，可带 BOM），表头至少包含「姓名/name」和「手机号/phone」，可选「备注/note」。
每行解析成一个 Person；不合格的行不会被丢掉，而是标记为 skip 并写明原因，方便在表格里对账。
"""

from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass, field
from typing import Iterable, List, Optional

DEFAULT_PHONE_REGEX = r"1[3-9]\d{9}"   # 中国大陆手机号；其他地区在 job.json 里用 phone_regex 覆盖

NAME_KEYS = ("姓名", "name", "Name", "名字")
PHONE_KEYS = ("手机号", "phone", "Phone", "手机", "电话", "mobile")
NOTE_KEYS = ("备注", "note", "Note", "remark")


class RosterError(ValueError):
    """名单整体不可用（空、超上限、缺列）。"""


@dataclass
class Person:
    i: int                      # 名单里的序号（从 1 开始）
    name: str
    phone: str
    note: str = ""
    st: str = "todo"            # todo / calling / done / skip
    result: str = ""            # 已接通 / 未接通 / 未拨出 / 未查到结果 / 不外呼
    err: str = ""
    call_id: str = ""
    attempts: int = 0
    t_dial: float = 0.0
    t_end: float = 0.0
    duration: str = ""
    hangup: str = ""
    summary: str = ""
    tags: dict = field(default_factory=dict)
    rid: str = ""               # 飞书多维表格 record_id
    sig: str = ""               # 上次写入表格的内容指纹

    def to_dict(self) -> dict:
        return dict(self.__dict__)

    @classmethod
    def from_dict(cls, d: dict) -> "Person":
        known = {k: v for k, v in d.items() if k in cls.__dataclass_fields__}
        return cls(**known)


def normalize_phone(raw: str) -> str:
    digits = re.sub(r"\D", "", str(raw or ""))
    if digits.startswith("86") and len(digits) == 13:
        digits = digits[2:]
    return digits[:20]


def mask_phone(p: str) -> str:
    return p[:3] + "****" + p[-4:] if len(p) >= 8 else "****"


def _pick(row: dict, keys: Iterable[str]) -> str:
    for k in keys:
        if k in row and row[k] is not None:
            return str(row[k])
    return ""


def read_csv(text: str) -> List[dict]:
    text = text.lstrip("\ufeff")
    reader = csv.DictReader(io.StringIO(text))
    if not reader.fieldnames:
        raise RosterError("名单是空的")
    heads = [h.strip() for h in reader.fieldnames]
    if not any(h in NAME_KEYS for h in heads) or not any(h in PHONE_KEYS for h in heads):
        raise RosterError("名单表头至少要有「姓名」和「手机号」两列（或 name / phone）")
    rows = []
    for r in reader:
        rows.append({(k or "").strip(): v for k, v in r.items()})
    return rows


def build_people(rows: List[dict], max_people: int = 200,
                 phone_regex: Optional[str] = None,
                 recently_called=None) -> List[Person]:
    """校验并去重。

    - 超过 max_people 直接报错（让用户分批），不做截断；
    - 号码格式不对 / 没姓名 / 同批重复 / 近期已拨过的，标记 skip。
    recently_called: 可选回调 phone -> bool，用于跨批次去重。
    """
    if not rows:
        raise RosterError("名单里没有数据行")
    if len(rows) > max_people:
        raise RosterError(f"名单有 {len(rows)} 人，一批最多 {max_people} 人，请分成几批")
    pat = re.compile(phone_regex or DEFAULT_PHONE_REGEX)
    seen = set()
    people: List[Person] = []
    for i, row in enumerate(rows, 1):
        name = re.sub(r"\s+", "", _pick(row, NAME_KEYS))[:20]
        phone = normalize_phone(_pick(row, PHONE_KEYS))
        note = _pick(row, NOTE_KEYS).strip()[:100]
        p = Person(i=i, name=name, phone=phone, note=note)
        reason = ""
        if not pat.fullmatch(phone):
            reason = "手机号格式不对"
        elif not name:
            reason = "没有姓名"
        elif phone in seen:
            reason = "名单里重复"
        elif recently_called is not None and recently_called(phone):
            reason = "近期已经拨打过"
        if reason:
            p.st, p.result, p.err = "skip", "不外呼", reason
        else:
            seen.add(phone)
        people.append(p)
    if not any(p.st == "todo" for p in people):
        raise RosterError("名单里没有可以外呼的人")
    return people
