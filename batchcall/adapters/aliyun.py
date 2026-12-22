"""阿里云 AI 外呼适配器（RPC 风格 OpenAPI，签名方式 HMAC-SHA1 v1，纯标准库实现）。

⚠️ 本适配器未在本仓库中与真实平台联调。接入前请对照阿里云官方 API 文档核对：
  - 服务接入点（endpoint）和 API 版本号 —— 通过环境变量配置，代码里不写死；
  - 发起单个外呼的 API 名称与参数 —— 通过 ALIYUN_AICALL_DIAL_ACTION 等变量配置；
  - 查询任务通话列表使用 ReadOutboundTaskCallList，返回的 Records 中读取
    CallId / CallEndTime / DisplayStatus / DurationText / HangupDirection / CallSummary / StructuredLabelTags。

所有账号、任务、工作空间标识都只从环境变量读取，见 .env.example。
"""

from __future__ import annotations

import base64
import datetime
import hashlib
import hmac
import json
import os
import urllib.error
import urllib.parse
import urllib.request
import uuid
from typing import Callable, Dict, Iterable, Optional

from .base import CallAdapter, CallRecord, DialResult, tag_text

# 平台错误信息里出现这些关键词时的处理方式（按需在环境变量里追加，逗号分隔）
SYSTEMIC_WORDS = ["额度", "余额", "外显号码", "主叫号码", "时段", "Forbidden", "QuotaExceeded"]
BUSY_WORDS = ["并发", "Concurrency", "Throttling", "线路忙"]
RETRY_WORDS = ["timeout", "超时", "ServiceUnavailable", "InternalError"]


def percent_encode(s: str) -> str:
    return urllib.parse.quote(str(s), safe="-_.~")


def sign_rpc(params: Dict[str, str], secret: str, method: str = "POST") -> str:
    """阿里云 RPC 签名 v1：对排序后的参数做规范化编码，再 HMAC-SHA1。"""
    canon = "&".join(percent_encode(k) + "=" + percent_encode(params[k]) for k in sorted(params))
    to_sign = method + "&" + percent_encode("/") + "&" + percent_encode(canon)
    digest = hmac.new((secret + "&").encode(), to_sign.encode(), hashlib.sha1).digest()
    return base64.b64encode(digest).decode()


def _http_post(url: str, body: bytes, timeout: float = 20) -> dict:
    req = urllib.request.Request(url, data=body, method="POST",
                                 headers={"Content-Type": "application/x-www-form-urlencoded"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8") or "{}")
    except urllib.error.HTTPError as e:
        try:
            return json.loads(e.read().decode("utf-8") or "{}")
        except ValueError:
            return {"Code": "HTTP%d" % e.code, "Message": str(e)}


class AliyunAICallAdapter(CallAdapter):
    name = "aliyun"

    def __init__(self, access_key_id: str, access_key_secret: str, endpoint: str, version: str,
                 task_id: str, workspace_id: str = "", dial_action: str = "",
                 dial_phone_param: str = "PhoneNumber", dial_vars_param: str = "Variables",
                 transport: Optional[Callable[[str, bytes], dict]] = None, page_size: int = 50,
                 max_pages: int = 6):
        self.ak, self.sk = access_key_id, access_key_secret
        self.endpoint = endpoint.rstrip("/")
        if not self.endpoint.startswith("http"):
            self.endpoint = "https://" + self.endpoint
        self.version, self.task_id, self.workspace_id = version, task_id, workspace_id
        self.dial_action, self.dial_phone_param, self.dial_vars_param = dial_action, dial_phone_param, dial_vars_param
        self.transport = transport or _http_post
        self.page_size, self.max_pages = page_size, max_pages

    @classmethod
    def from_env(cls) -> "AliyunAICallAdapter":
        need = ["ALIYUN_ACCESS_KEY_ID", "ALIYUN_ACCESS_KEY_SECRET", "ALIYUN_AICALL_ENDPOINT",
                "ALIYUN_AICALL_API_VERSION", "ALIYUN_AICALL_TASK_ID", "ALIYUN_AICALL_DIAL_ACTION"]
        miss = [k for k in need if not os.getenv(k)]
        if miss:
            raise RuntimeError("缺少环境变量：" + ", ".join(miss) + "（见 .env.example）")
        return cls(os.environ["ALIYUN_ACCESS_KEY_ID"], os.environ["ALIYUN_ACCESS_KEY_SECRET"],
                   os.environ["ALIYUN_AICALL_ENDPOINT"], os.environ["ALIYUN_AICALL_API_VERSION"],
                   os.environ["ALIYUN_AICALL_TASK_ID"], os.getenv("ALIYUN_AICALL_WORKSPACE_ID", ""),
                   os.environ["ALIYUN_AICALL_DIAL_ACTION"],
                   os.getenv("ALIYUN_AICALL_DIAL_PHONE_PARAM", "PhoneNumber"),
                   os.getenv("ALIYUN_AICALL_DIAL_VARS_PARAM", "Variables"))

    # ---- 底层调用 ----
    def call(self, action: str, params: Dict[str, object]) -> dict:
        p = {"Action": action, "Version": self.version, "Format": "JSON",
             "AccessKeyId": self.ak, "SignatureMethod": "HMAC-SHA1", "SignatureVersion": "1.0",
             "SignatureNonce": uuid.uuid4().hex,
             "Timestamp": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}
        for k, v in params.items():
            if v is None or v == "":
                continue
            p[k] = json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else str(v)
        p["Signature"] = sign_rpc(p, self.sk)
        return self.transport(self.endpoint + "/", urllib.parse.urlencode(p).encode())

    def _base(self) -> Dict[str, object]:
        d: Dict[str, object] = {"TaskId": self.task_id}
        if self.workspace_id:
            d["CurrentWorkspaceId"] = self.workspace_id
        return d

    # ---- 适配器接口 ----
    def dial(self, name: str, phone: str, variables: Dict[str, str]) -> DialResult:
        params = self._base()
        params[self.dial_phone_param] = phone
        params[self.dial_vars_param] = dict(variables, Name=name)
        try:
            r = self.call(self.dial_action, params)
        except Exception as e:   # 网络层错误：可重试
            return DialResult(error="请求失败（%s）" % type(e).__name__, retryable=True)
        data = r.get("Data") if isinstance(r.get("Data"), dict) else {}
        cid = r.get("CallId") or data.get("CallId") or ""
        if cid and str(r.get("Code") or "OK") in ("OK", "200", "Success"):
            return DialResult(call_id=str(cid))
        msg = str(r.get("Message") or r.get("Code") or "未知错误")
        low = msg.lower()
        if any(w.lower() in low for w in BUSY_WORDS):
            return DialResult(error="线路忙（并发已满）", busy=True)
        if any(w.lower() in low for w in SYSTEMIC_WORDS):
            return DialResult(error=msg, systemic=True)
        return DialResult(error=msg, retryable=any(w.lower() in low for w in RETRY_WORDS))

    @staticmethod
    def parse_record(x: dict) -> CallRecord:
        tags = {}
        for t in x.get("StructuredLabelTags") or []:
            k = str(t.get("Key") or "").strip()
            if k:
                tags[k] = tag_text(t.get("Value"))
        return CallRecord(call_id=str(x.get("CallId")), ended=bool(x.get("CallEndTime")),
                          connected=bool(x.get("CallEndTime")) and str(x.get("DisplayStatus")) != "0",
                          duration=str(x.get("DurationText") or ""), hangup=str(x.get("HangupDirection") or ""),
                          summary=str(x.get("CallSummary") or ""), tags=tags)

    def fetch(self, call_ids: Iterable[str]) -> Dict[str, CallRecord]:
        need = {str(c) for c in call_ids}
        found: Dict[str, CallRecord] = {}
        for page in range(1, self.max_pages + 1):
            r = self.call("ReadOutboundTaskCallList", dict(self._base(), Current=page, Size=self.page_size))
            data = r.get("Data") if isinstance(r.get("Data"), dict) else {}
            recs = r.get("Records") or data.get("Records") or []
            for x in recs:
                if str(x.get("CallId")) in need:
                    found[str(x.get("CallId"))] = self.parse_record(x)
            if len(found) == len(need) or len(recs) < self.page_size:
                break
        return found
