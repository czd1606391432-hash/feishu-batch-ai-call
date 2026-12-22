"""飞书开放平台：多维表格读写 + 私信通知。只用公开接口，纯标准库。

用到的接口（均为飞书开放平台公开文档中的接口）：
  POST  /auth/v3/tenant_access_token/internal                 获取 tenant_access_token
  POST  /bitable/v1/apps                                       新建多维表格
  POST  /bitable/v1/apps/{app_token}/tables                    新建数据表（带字段）
  DELETE /bitable/v1/apps/{app_token}/tables/{table_id}        删掉新建时自带的空表
  POST  /bitable/v1/apps/{app_token}/tables/{table_id}/fields  新增字段（结构化标签列）
  POST  .../records/batch_create  /  .../records/batch_update  批量写入 / 更新记录
  POST  /drive/v1/permissions/{token}/members?type=bitable     给发起人加协作者权限
  PATCH /drive/v1/permissions/{token}/public?type=bitable      设置链接分享范围
  POST  /im/v1/messages?receive_id_type=...                    结束后私信发起人

凭据只从环境变量读取：FEISHU_APP_ID / FEISHU_APP_SECRET，见 .env.example。
"""

from __future__ import annotations

import csv
import json
import os
import time
import urllib.error
import urllib.request
from typing import Callable, Dict, List, Optional, Tuple

from . import mapping

Transport = Callable[[str, str, Dict[str, str], Optional[bytes]], Tuple[int, dict]]


class FeishuError(RuntimeError):
    def __init__(self, code, msg, path=""):
        super().__init__(f"飞书接口出错 code={code} msg={msg} path={path}")
        self.code = code


def _urllib_transport(method: str, url: str, headers: Dict[str, str], body: Optional[bytes]) -> Tuple[int, dict]:
    req = urllib.request.Request(url, data=body, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status, json.loads(r.read().decode("utf-8") or "{}")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read().decode("utf-8") or "{}")
        except ValueError:
            return e.code, {"code": e.code, "msg": str(e)}


class FeishuClient:
    def __init__(self, app_id: str, app_secret: str, base_url: str = "https://open.feishu.cn/open-apis",
                 transport: Optional[Transport] = None, clock: Callable[[], float] = time.time):
        self.app_id, self.app_secret = app_id, app_secret
        self.base = base_url.rstrip("/")
        self.transport = transport or _urllib_transport
        self.clock = clock
        self._tok, self._exp = "", 0.0

    @classmethod
    def from_env(cls) -> "FeishuClient":
        aid, sec = os.getenv("FEISHU_APP_ID"), os.getenv("FEISHU_APP_SECRET")
        if not aid or not sec:
            raise RuntimeError("缺少环境变量 FEISHU_APP_ID / FEISHU_APP_SECRET（见 .env.example）")
        return cls(aid, sec, os.getenv("FEISHU_BASE_URL", "https://open.feishu.cn/open-apis"))

    def token(self) -> str:
        if self._tok and self.clock() < self._exp - 60:
            return self._tok
        st, r = self.transport("POST", self.base + "/auth/v3/tenant_access_token/internal",
                               {"Content-Type": "application/json; charset=utf-8"},
                               json.dumps({"app_id": self.app_id, "app_secret": self.app_secret}).encode())
        if r.get("code") != 0:
            raise FeishuError(r.get("code"), r.get("msg"), "tenant_access_token")
        self._tok, self._exp = r["tenant_access_token"], self.clock() + float(r.get("expire") or 7200)
        return self._tok

    def call(self, method: str, path: str, body: Optional[dict] = None, retries: int = 2) -> dict:
        last: Optional[Exception] = None
        for attempt in range(retries + 1):
            headers = {"Authorization": "Bearer " + self.token(), "Content-Type": "application/json; charset=utf-8"}
            data = json.dumps(body, ensure_ascii=False).encode() if body is not None else None
            st, r = self.transport(method, self.base + path, headers, data)
            code = r.get("code")
            if code == 0:
                return r.get("data") or {}
            if code in (99991663, 99991661, 99991668):     # token 失效：清掉重取
                self._tok = ""
            last = FeishuError(code, r.get("msg"), path)
            if st == 429 or (isinstance(code, int) and code in (1254607, 1254290, 99991400)) or code in (99991663, 99991661, 99991668):
                time.sleep(min(2 ** attempt, 5) if self.transport is _urllib_transport else 0)
                continue
            break
        raise last  # type: ignore[misc]

    def send_text(self, receive_id: str, text: str, id_type: str = "open_id") -> None:
        self.call("POST", "/im/v1/messages?receive_id_type=" + id_type,
                  {"receive_id": receive_id, "msg_type": "text", "content": json.dumps({"text": text}, ensure_ascii=False)})


# ---------------- 结果写入目标（sink） ----------------
class Sink:
    def ensure(self, batch) -> None: ...
    def sync(self, batch) -> int: return 0
    def notify(self, batch, text: str) -> None: ...
    def link(self, batch) -> str: return ""


class BitableSink(Sink):
    """每个批次新建一张多维表格（或在 FEISHU_BITABLE_APP_TOKEN 指定的多维表格里新建一张数据表）。"""

    def __init__(self, client: FeishuClient, owner_id: str = "", owner_id_type: str = "open_id",
                 app_token: str = "", folder_token: str = "", fallback_share: str = "closed"):
        self.c = client
        self.owner_id, self.owner_id_type = owner_id, owner_id_type
        self.app_token, self.folder_token = app_token, folder_token
        self.fallback_share = fallback_share if fallback_share in ("tenant_readable", "closed") else "closed"

    @classmethod
    def from_env(cls, owner_id: str = "", owner_id_type: str = "") -> "BitableSink":
        return cls(FeishuClient.from_env(),
                   owner_id or os.getenv("FEISHU_OWNER_ID", ""),
                   owner_id_type or os.getenv("FEISHU_OWNER_ID_TYPE", "open_id"),
                   os.getenv("FEISHU_BITABLE_APP_TOKEN", ""), os.getenv("FEISHU_FOLDER_TOKEN", ""),
                   os.getenv("FEISHU_FALLBACK_SHARE", "closed"))

    def ensure(self, batch) -> None:
        if batch.sink.get("table_id"):
            return
        v = batch.job["variables"]
        name = mapping.table_name(v, batch.created, batch.job.get("timezone", "Asia/Shanghai"))
        own_app = not self.app_token
        if own_app:
            body = {"name": name}
            if self.folder_token:
                body["folder_token"] = self.folder_token
            app = self.c.call("POST", "/bitable/v1/apps", body)["app"]
            tok, url, default_tid = app["app_token"], app.get("url", ""), app.get("default_table_id")
        else:
            tok, url, default_tid = self.app_token, "", None
        tid = self.c.call("POST", f"/bitable/v1/apps/{tok}/tables",
                          {"table": {"name": name if not own_app else "外呼明细", "default_view_name": "全部",
                                     "fields": mapping.FIELD_SCHEMA}})["table_id"]
        if default_tid:
            try:
                self.c.call("DELETE", f"/bitable/v1/apps/{tok}/tables/{default_tid}")
            except FeishuError:
                pass
        share = ""
        if own_app:
            shared = False
            if self.owner_id:
                try:
                    self.c.call("POST", f"/drive/v1/permissions/{tok}/members?type=bitable&need_notification=false",
                                {"member_type": "openid" if self.owner_id_type == "open_id" else self.owner_id_type,
                                 "member_id": self.owner_id, "perm": "full_access"})
                    shared = True
                except FeishuError:
                    pass
            share = "closed" if shared else self.fallback_share
            try:
                self.c.call("PATCH", f"/drive/v1/permissions/{tok}/public?type=bitable",
                            {"external_access": False, "link_share_entity": share, "invite_external": False})
            except FeishuError:
                share = "unknown"
        batch.sink.update({"kind": "bitable", "app_token": tok, "table_id": tid, "url": url, "name": name,
                           "fields": list(mapping.BASE_COLUMNS), "share": share})
        rows = [mapping.person_fields(p, v) for p in batch.people]
        for i in range(0, len(rows), 200):
            chunk_p, chunk_r = batch.people[i:i + 200], rows[i:i + 200]
            recs = self.c.call("POST", f"/bitable/v1/apps/{tok}/tables/{tid}/records/batch_create",
                               {"records": [{"fields": r} for r in chunk_r]}).get("records") or []
            if len(recs) != len(chunk_p):
                raise RuntimeError("写入名单的行数不对")
            for p, rec, r in zip(chunk_p, recs, chunk_r):
                p.rid, p.sig = rec["record_id"], mapping.fields_sig(r)

    def sync(self, batch) -> int:
        bt = batch.sink
        if not bt.get("table_id"):
            return 0
        v = batch.job["variables"]
        ups = []
        for p in batch.people:
            f = mapping.person_fields(p, v)
            sig = mapping.fields_sig(f)
            if p.rid and p.sig != sig:
                ups.append((p, f, sig))
        if not ups:
            return 0
        base = f"/bitable/v1/apps/{bt['app_token']}/tables/{bt['table_id']}"
        for k in dict.fromkeys(k for _, f, _ in ups for k in f if k not in bt["fields"]):
            self.c.call("POST", base + "/fields", {"field_name": k, "type": 1})
            bt["fields"].append(k)
        for i in range(0, len(ups), 200):
            chunk = ups[i:i + 200]
            self.c.call("POST", base + "/records/batch_update",
                        {"records": [{"record_id": p.rid, "fields": f} for p, f, _ in chunk]})
            for p, _, sig in chunk:
                p.sig = sig
        return len(ups)

    def notify(self, batch, text: str) -> None:
        if self.owner_id:
            self.c.send_text(self.owner_id, text, self.owner_id_type)

    def link(self, batch) -> str:
        return batch.sink.get("url") or ""


class DryRunSink(Sink):
    """不连飞书：把「本该写进表格的行」写到本地 CSV（<state_dir>/<批次号>.rows.csv），用于试跑。"""

    def __init__(self, out_dir: str, echo: Callable[[str], None] = print, mask: bool = True):
        self.out_dir, self.echo, self.mask = out_dir, echo, mask
        self.updates = 0

    def path(self, batch) -> str:
        return os.path.join(self.out_dir, batch.id + ".rows.csv")

    def ensure(self, batch) -> None:
        if batch.sink.get("kind") == "dry-run":
            return
        for p in batch.people:
            p.rid = "local-%d" % p.i
        batch.sink.update({"kind": "dry-run", "name": mapping.table_name(batch.job["variables"], batch.created,
                                                                         batch.job.get("timezone", "Asia/Shanghai")),
                           "url": self.path(batch)})
        self._write(batch)

    def sync(self, batch) -> int:
        v = batch.job["variables"]
        n = 0
        for p in batch.people:
            sig = mapping.fields_sig(mapping.person_fields(p, v))
            if p.sig != sig:
                p.sig = sig
                n += 1
        if n:
            self.updates += n
            self._write(batch)
        return n

    def _write(self, batch) -> None:
        os.makedirs(self.out_dir, mode=0o700, exist_ok=True)
        v = batch.job["variables"]
        rows: List[dict] = [mapping.person_fields(p, v, mask_phone=self.mask) for p in batch.people]
        cols = list(mapping.BASE_COLUMNS) + [k for r in rows for k in r if k not in mapping.BASE_COLUMNS]
        cols = list(dict.fromkeys(cols))
        fd = os.open(self.path(batch), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8-sig", newline="") as f:
            w = csv.DictWriter(f, fieldnames=cols)
            w.writeheader()
            for r in rows:
                if "外呼时间" in r:
                    r["外呼时间"] = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(r["外呼时间"] / 1000))
                w.writerow(r)

    def notify(self, batch, text: str) -> None:
        self.echo("[dry-run 私信] " + text.replace("\n", "\n    "))

    def link(self, batch) -> str:
        return self.path(batch)
