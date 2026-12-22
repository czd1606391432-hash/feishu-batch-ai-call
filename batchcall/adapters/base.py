"""外呼平台适配器接口。

接入新平台只需实现 dial() 和 fetch() 两个方法，返回下面两个数据类。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, Iterable


@dataclass
class DialResult:
    call_id: str = ""            # 拨出成功时平台返回的通话编号
    error: str = ""              # 没拨出的原因（给人看）
    retryable: bool = False      # 这个人稍后重试可能成功（网络抖动、临时错误）
    busy: bool = False           # 线路并发已满，稍等再拨同一个人
    systemic: bool = False       # 换下一个人也会失败（额度不足、外显号不可用、平台禁止当前时段）→ 整批中断


@dataclass
class CallRecord:
    call_id: str
    ended: bool = False          # 通话已结束（无论是否接通）
    connected: bool = False
    duration: str = ""           # 例如 "1分23秒"
    hangup: str = ""             # 挂断方
    summary: str = ""            # AI 生成的通话摘要
    tags: Dict[str, str] = field(default_factory=dict)   # 结构化标签：标签名 -> 值


class CallAdapter:
    name = "base"
    simulated = False            # True 表示不会真的拨电话（mock）

    def dial(self, name: str, phone: str, variables: Dict[str, str]) -> DialResult:
        raise NotImplementedError

    def fetch(self, call_ids: Iterable[str]) -> Dict[str, CallRecord]:
        """查询一批通话的当前结果；查不到的不放进返回值。"""
        raise NotImplementedError

    def close(self) -> None:
        pass


def tag_text(v) -> str:
    if isinstance(v, (list, tuple)):
        return "、".join(str(x) for x in v if x not in (None, ""))
    return "" if v is None else str(v)


def get_adapter(name: str, **kw) -> CallAdapter:
    name = (name or "mock").lower()
    if name == "mock":
        from .mock import MockAdapter
        return MockAdapter(**kw)
    if name in ("aliyun", "aliyun_aicall"):
        from .aliyun import AliyunAICallAdapter
        return AliyunAICallAdapter.from_env()
    raise ValueError(f"未知的外呼适配器：{name}（可选 mock / aliyun）")
