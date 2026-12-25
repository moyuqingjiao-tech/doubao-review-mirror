"""H2 虚拟数据安全验收（S01–S20，含 S03-A/S03-B 与 S12-A；S12-B 按 GPT 裁定标记未执行；另加 X01/X02）。

设计基线：PHASE2_H2_1_DESIGN.md v3（镜像固定 SHA f2f17ee91d05f314ec3cbdf0e306c38a2eccc174）。
硬约束：
- 全部使用虚拟数据与 Mock 微信身份交换；不访问真实微信接口、不使用真实 AppSecret、不导入真实儿童数据；
- 不修改任何冻结文件；网关只转发本机 127.0.0.1；报告逐项区分 PASS / FAIL / 未执行。
"""
from __future__ import annotations

import ast
import http.client
import json
import secrets
import shutil
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import h_auth  # noqa: E402
import h_gateway  # noqa: E402

RESULTS: list[tuple[str, bool, str]] = []

# 按 GPT H2-VERIFY-V1 裁定：正式阶段能力本轮未实现，必须显式标记未执行，且不得计入 PASS。
NOT_EXECUTED: list[tuple[str, str]] = [
    ("S12-B 正式阶段一键清空（备份加密、清理覆盖范围、备份过期清理期限）",
     "本轮未实现；按 GPT 裁定标记为未执行／正式阶段待验收，不计入 PASS"),
]

ROUTES = [
    ("GET", "/api/reading/scenes"),
    ("GET", "/api/reading/stories"),
    ("GET", "/api/reading/stories/story-1"),
    ("GET", "/api/reading/history"),
    ("GET", "/api/reading/attempts/att-1"),
    ("GET", "/api/reading/profile"),
    ("GET", "/api/reading/report"),
    ("GET", "/api/reading/imports"),
    ("GET", "/api/reading/imports/imp-1"),
    ("GET", "/api/reading/diagnosis"),
    ("POST", "/api/reading/generate"),
    ("POST", "/api/reading/answers"),
    ("POST", "/api/reading/explain/word"),
    ("POST", "/api/reading/explain/sentence"),
    ("POST", "/api/reading/profile"),
    ("POST", "/api/reading/imports"),
    ("POST", "/api/reading/imports/imp-1/export"),
    ("POST", "/api/reading/imports/imp-1/items/item-1/review"),
    ("POST", "/api/reading/listening/next"),
    ("POST", "/api/reading/listening/answer"),
    ("POST", "/api/reading/remedy/next"),
    ("POST", "/api/reading/remedy/answer"),
]

STATIC_PATHS = ["/", "/index.html", "/frontend/app.js", "/data/", "/h_auth_state.json",
                "/progress.json", "/reading_progress.json", "/data/progress.json",
                "/api/reading/unknown", "/api/reading/../progress.json"]


def check(name: str, cond: bool, detail: str = "") -> None:
    RESULTS.append((name, bool(cond), detail))
    print(f"[{'PASS' if cond else 'FAIL'}] {name}" + (f"  ← {detail}" if detail and not cond else ""))


def is_whitelisted(method: str, path: str) -> bool:
    return h_gateway.is_whitelisted(method, path)


class _Upstream(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def _handle(self):
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b""
        try:
            body = json.loads(raw.decode("utf-8")) if raw else None
        except Exception:
            body = {"_unparsable": True}
        parsed = urlsplit(self.path)
        rec = {
            "method": self.command,
            "path": parsed.path,
            "query": dict(parse_qsl(parsed.query, keep_blank_values=True)),
            "body": body,
        }
        self.server.requests.append(rec)
        payload = json.dumps({"ok": True, "seen": rec}, ensure_ascii=False).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        try:
            self.wfile.write(payload)
        except (BrokenPipeError, ConnectionResetError):
            pass

    do_GET = _handle
    do_POST = _handle


class _UpstreamServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self):
        self.requests: list[dict] = []
        super().__init__(("127.0.0.1", 0), _Upstream)


class Stack:
    def __init__(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="h2_virtual_"))
        self.data_dir = self.tmp / "data"
        self.data_dir.mkdir(parents=True)
        (self.data_dir / h_auth.VIRTUAL_MARKER).write_text("virtual\n", encoding="utf-8")
        self.auth_dir = self.tmp / "auth"
        self.clock = {"t": 1_700_000_000.0}
        self.wechat = h_auth.MockWeChat()
        self.auth = h_auth.AuthService(self.auth_dir, wechat=self.wechat,
                                       now_fn=lambda: self.clock["t"])
        self.upstream = _UpstreamServer()
        threading.Thread(target=self.upstream.serve_forever, daemon=True).start()
        self.gateway = h_gateway.create_gateway(self.auth, upstream_port=self.upstream.server_address[1])
        threading.Thread(target=self.gateway.serve_forever, daemon=True).start()
        self.port = self.gateway.server_address[1]

    def close(self):
        self.gateway.shutdown()
        self.gateway.server_close()
        self.upstream.shutdown()
        self.upstream.server_close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def call(self, method: str, path: str, *, token: str | None = None,
             body: dict | None = None, query: str = ""):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        headers = {}
        if token:
            headers["Authorization"] = "Bearer " + token
        payload = json.dumps(body).encode("utf-8") if body is not None else None
        if payload is not None:
            headers["Content-Type"] = "application/json"
        target = path + ("?" + query if query else "")
        conn.request(method, target, body=payload, headers=headers)
        resp = conn.getresponse()
        raw = resp.read()
        conn.close()
        try:
            data = json.loads(raw.decode("utf-8"))
        except Exception:
            data = {"_raw": raw[:200].decode("utf-8", "replace")}
        return resp.status, data

    def new_code(self, openid: str) -> str:
        code = "wxcode-" + secrets.token_hex(6)
        self.wechat.register(code, openid)
        return code

    def pair(self, openid: str, pair_code: str | None = None):
        pair_code = pair_code or self.auth.issue_pairing_code()
        status, data = self.call("POST", "/h/auth/pair",
                                 body={"code": self.new_code(openid), "pair_code": pair_code})
        return status, data, pair_code

    def token(self, openid: str = "openid_main") -> str:
        status, data, _ = self.pair(openid)
        assert status == 200, f"配对失败：{status} {data}"
        return data["token"]


def _no_child_data(data: dict) -> bool:
    text = json.dumps(data, ensure_ascii=False)
    for bad in ("attempts", "stories", "profile", "report", "child_id", "openid"):
        if bad in text:
            return False
    return True


# ---------------------------------------------------------------- 用例
def s01():
    st = Stack()
    try:
        before = len(st.upstream.requests)
        bad = []
        for method, path in ROUTES:
            status, data = st.call(method, path, body={} if method == "POST" else None)
            if status != 401:
                bad.append((method, path, status))
        check("S01 未认证访问一律 401 且不转发", not bad and len(st.upstream.requests) == before,
              f"异常={bad} 转发数={len(st.upstream.requests) - before}")
    finally:
        st.close()


def s02():
    st = Stack()
    try:
        status, data = st.call("POST", "/h/auth/login", body={"code": st.new_code("openid_x")})
        check("S02 未绑定访问 403 且不返回孩子数据",
              status == 403 and data.get("error", {}).get("code") == "auth_not_bound" and _no_child_data(data),
              f"status={status} data={data}")
    finally:
        st.close()


def s03():
    st = Stack()
    try:
        token = st.token()
        before = len(st.upstream.requests)
        status, data = st.call("GET", "/api/reading/history", token=token, query="child_id=other")
        check("S03-A child_id 不一致 → 403 且不转发",
              status == 403 and data.get("error", {}).get("code") == "auth_child_id_forbidden"
              and len(st.upstream.requests) == before,
              f"status={status} 转发数={len(st.upstream.requests) - before}")

        status, data = st.call("GET", "/api/reading/history", token=token)
        rec = st.upstream.requests[-1] if st.upstream.requests else {}
        ok_get = status == 200 and rec.get("query", {}).get("child_id") == "default"
        status2, _ = st.call("POST", "/api/reading/answers", token=token, body={"attempt_id": "a1"})
        rec2 = st.upstream.requests[-1] if st.upstream.requests else {}
        ok_post = status2 == 200 and (rec2.get("body") or {}).get("child_id") == "default"
        status3, _ = st.call("POST", "/api/reading/answers", token=token,
                             body={"attempt_id": "a2", "child_id": "default"})
        rec3 = st.upstream.requests[-1] if st.upstream.requests else {}
        ok_same = status3 == 200 and (rec3.get("body") or {}).get("child_id") == "default"
        check("S03-B 未传或一致 → 剥离并注入会话 child_id 后转发", ok_get and ok_post and ok_same,
              f"get={ok_get} post={ok_post} same={ok_same} rec={rec} rec2={rec2}")
    finally:
        st.close()


def s04():
    st = Stack()
    try:
        s1, d1, _ = st.pair("openid_a", pair_code="WRONG-CODE-AAAAA")
        code = st.auth.issue_pairing_code()
        st.clock["t"] += h_auth.PAIRING_TTL_SECONDS + 1
        s2, d2, _ = st.pair("openid_a", pair_code=code)
        st2 = Stack()
        try:
            s3, d3, used_code = st2.pair("openid_b")
            s4, d4, _ = st2.pair("openid_c", pair_code=used_code)
        finally:
            st2.close()
        codes = {d1.get("error", {}).get("code"), d2.get("error", {}).get("code"),
                 d4.get("error", {}).get("code")}
        check("S04 错误/过期/已用配对码一律拒绝且错误码一致",
              (s1, s2, s4) == (403, 403, 403) and codes == {"auth_pairing_failed"},
              f"status={(s1, s2, s4)} codes={codes}")
    finally:
        st.close()


def s05():
    st = Stack()
    try:
        statuses = []
        for i in range(6):
            status, _ = st.call("POST", "/h/auth/pair",
                                body={"code": st.new_code("openid_rl"), "pair_code": f"WRONG-{i}"})
            statuses.append(status)
        check("S05 暴力猜测触发限速", statuses[:5] == [403] * 5 and statuses[5] == 429,
              f"statuses={statuses}")
    finally:
        st.close()


def s06():
    st = Stack()
    try:
        token = st.token()
        st.clock["t"] += h_auth.SESSION_TTL_SECONDS + 1
        s1, d1 = st.call("GET", "/api/reading/stories", token=token)
        st2 = Stack()
        try:
            token2 = st2.token("openid_rv")
            st2.auth.revoke_openid("openid_rv")
            s2, d2 = st2.call("GET", "/api/reading/stories", token=token2)
        finally:
            st2.close()
        check("S06 令牌过期与吊销立即 401",
              s1 == 401 and d1.get("error", {}).get("code") == "auth_token_expired"
              and s2 == 401 and d2.get("error", {}).get("code") == "auth_token_revoked",
              f"expired=({s1},{d1}) revoked=({s2},{d2})")
    finally:
        st.close()


def s07():
    st = Stack()
    try:
        token = st.token()
        before = len(st.upstream.requests)
        bad = []
        for method, path in [("GET", "/api/reading/imports"), ("POST", "/api/reading/generate"),
                             ("POST", "/api/reading/listening/next"), ("GET", "/api/reading/diagnosis"),
                             ("GET", "/"), ("GET", "/index.html"), ("GET", "/api/reading/../progress.json")]:
            status, _ = st.call(method, path, token=token, body={} if method == "POST" else None)
            if status not in (403, 404):
                bad.append((method, path, status))
        check("S07 未鉴权备用入口与静态/穿越路径全部拒绝且不转发",
              not bad and len(st.upstream.requests) == before, f"异常={bad}")
    finally:
        st.close()


def s08():
    st = Stack()
    try:
        token = st.token()
        before = len(st.upstream.requests)
        bad = []
        for path in ["/progress.json", "/reading_progress.json", "/data/progress.json",
                     "/h_auth_state.json", "/auth/h_auth_state.json"]:
            status, _ = st.call("GET", path, token=token)
            if status != 404:
                bad.append((path, status))
        check("S08 数据文件直连全部拒绝且网关无静态服务",
              not bad and len(st.upstream.requests) == before, f"异常={bad}")
    finally:
        st.close()


def s09():
    st = Stack()
    try:
        pair_code = st.auth.issue_pairing_code()
        codes = [st.new_code("openid_c1"), st.new_code("openid_c2")]
        results: list[tuple[int, dict]] = []
        barrier = threading.Barrier(2)

        def worker(c):
            barrier.wait()
            results.append(st.call("POST", "/h/auth/pair", body={"code": c, "pair_code": pair_code}))

        threads = [threading.Thread(target=worker, args=(c,)) for c in codes]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        statuses = sorted(r[0] for r in results)
        snap = st.auth.snapshot()
        active = [b for b in snap["bindings"] if not b["revoked"]]
        check("S09 并发配对码重放只有一个成功",
              statuses == [200, 403] and len(active) == 1 and len(snap["sessions"]) == 1,
              f"statuses={statuses} active={len(active)} sessions={len(snap['sessions'])}")
    finally:
        st.close()


def s10():
    st = Stack()
    try:
        s1, _, _ = st.pair("openid_first")
        s2, d2, _ = st.pair("openid_second")
        snap = st.auth.snapshot()
        active = [b for b in snap["bindings"] if not b["revoked"]]
        check("S10 已有绑定时新 OpenID 不得静默顶替",
              s1 == 200 and s2 == 403 and d2.get("error", {}).get("code") == "auth_family_already_bound"
              and len(active) == 1 and active[0]["openid_hash"] == st.auth._hash("openid_first"),
              f"s1={s1} s2={s2} active={active}")
    finally:
        st.close()


def s11():
    st = Stack()
    try:
        token = st.token("openid_old")
        st.auth.revoke_openid("openid_old")
        s1, d1 = st.call("GET", "/api/reading/stories", token=token)
        s2, d2, _ = st.pair("openid_new")
        s3, _ = st.call("GET", "/api/reading/stories", token=token)
        check("S11 撤销后旧令牌失效且必须重新配对",
              s1 == 401 and s2 == 200 and s3 == 401,
              f"old=({s1},{d1}) new={s2} old_again={s3}")
    finally:
        st.close()


def s12():
    """S12-A：虚拟阶段一键清空，必须逐项断言（GPT H2-VERIFY-V2 裁定）。"""
    st = Stack()
    try:
        # 前置：至少一条有效绑定、两条有效会话、一条限速记录、一个虚拟数据文件
        token1 = st.token("openid_clear")
        token2 = st.call("POST", "/h/auth/login",
                         body={"code": st.new_code("openid_clear")})[1]["token"]
        st.call("POST", "/h/auth/pair",
                body={"code": st.new_code("openid_rl_clear"), "pair_code": "WRONG-CODE-CLEAR"})
        victim = st.data_dir / "reading_progress.json"
        victim.write_text("{}", encoding="utf-8")

        before = json.loads(st.auth.path.read_text(encoding="utf-8"))
        pre_ok = (any(not b["revoked"] for b in before["bindings"])
                  and sum(1 for s in before["sessions"] if s["revoked_at"] is None) >= 2
                  and len(before["pairing_codes"]) >= 1
                  and len(before["rate"]) >= 1
                  and victim.exists())

        st.auth.clear_all()
        victim.unlink()

        after = json.loads(st.auth.path.read_text(encoding="utf-8"))
        sessions_all_revoked = (len(after["sessions"]) >= 2
                                and all(s["revoked_at"] is not None for s in after["sessions"]))
        bindings_all_revoked = (len(after["bindings"]) >= 1
                                and all(b["revoked"] for b in after["bindings"]))
        codes_empty = after["pairing_codes"] == []
        rate_empty = after["rate"] == {}
        file_gone = not victim.exists()

        s1, _ = st.call("GET", "/api/reading/stories", token=token1)
        s2, _ = st.call("GET", "/api/reading/stories", token=token2)
        s3, d3 = st.call("POST", "/h/auth/login", body={"code": st.new_code("openid_clear")})
        relogin_code = d3.get("error", {}).get("code")

        check("S12-A 虚拟阶段一键清空：逐项断言（会话全撤销/绑定全撤销/配对码清空/限速清空/文件删除/不自动恢复）",
              pre_ok and sessions_all_revoked and bindings_all_revoked and codes_empty
              and rate_empty and file_gone and s1 == 401 and s2 == 401
              and s3 == 403 and relogin_code == "auth_not_bound",
              f"pre={pre_ok} sess={sessions_all_revoked} bind={bindings_all_revoked} "
              f"codes={codes_empty} rate={rate_empty} file={file_gone} "
              f"tokens=({s1},{s2}) relogin=({s3},{relogin_code})")
    finally:
        st.close()


def s13():
    base = Path(tempfile.mkdtemp(prefix="h2_guard_"))
    try:
        no_marker = base / "no_marker"
        no_marker.mkdir()
        with_marker = base / "with_marker"
        with_marker.mkdir()
        (with_marker / h_auth.VIRTUAL_MARKER).write_text("virtual\n", encoding="utf-8")
        real_like = base / "real_like"
        real_like.mkdir()
        (real_like / h_auth.VIRTUAL_MARKER).write_text("virtual\n", encoding="utf-8")
        (real_like / "progress.json").write_text("{}", encoding="utf-8")
        results = []
        for path, expect_ok in [(no_marker, False), (real_like, False), (with_marker, True)]:
            try:
                h_auth.guard_virtual_dir(path)
                results.append(expect_ok)
            except h_auth.VirtualDataError:
                results.append(not expect_ok)
        check("S13 虚拟与真实数据目录硬隔离（无标记/含真实数据一律拒绝）", results == [True, True, True],
              f"results={results}")
    finally:
        shutil.rmtree(base, ignore_errors=True)


def s14():
    st = Stack()
    try:
        token = st.token()
        bad = []
        # ① 无令牌：全部业务 API 401 且不转发
        before = len(st.upstream.requests)
        for method, path in ROUTES:
            status, _ = st.call(method, path, body={} if method == "POST" else None)
            if status != 401:
                bad.append(("no_token", method, path, status))
        if len(st.upstream.requests) != before:
            bad.append(("no_token_forwarded", len(st.upstream.requests) - before))
        # ② 有效令牌 + 白名单：允许转发并注入 child_id
        for method, path in ROUTES:
            if not is_whitelisted(method, path):
                continue
            before = len(st.upstream.requests)
            status, _ = st.call(method, path, token=token, body={} if method == "POST" else None)
            rec = st.upstream.requests[-1] if st.upstream.requests else {}
            injected = (rec.get("query", {}).get("child_id") == "default"
                        or (rec.get("body") or {}).get("child_id") == "default")
            if status != 200 or len(st.upstream.requests) != before + 1 or not injected:
                bad.append(("whitelist", method, path, status, rec))
        # ③ 有效令牌 + 非白名单：403/404 且不转发
        for method, path in ROUTES:
            if is_whitelisted(method, path):
                continue
            before = len(st.upstream.requests)
            status, _ = st.call(method, path, token=token, body={} if method == "POST" else None)
            if status not in (403, 404) or len(st.upstream.requests) != before:
                bad.append(("non_whitelist", method, path, status))
        # ④ 静态/目录/未登记路径：始终拒绝
        for path in STATIC_PATHS:
            before = len(st.upstream.requests)
            status, _ = st.call("GET", path, token=token)
            if status not in (403, 404) or len(st.upstream.requests) != before:
                bad.append(("static", path, status))
        check("S14 默认拒绝＋白名单四类断言", not bad, f"异常={bad[:5]}")
    finally:
        st.close()


def s15():
    st = Stack()
    try:
        pair_code = st.auth.issue_pairing_code()
        wx_code = st.new_code("openid_log")
        status, data = st.call("POST", "/h/auth/pair", body={"code": wx_code, "pair_code": pair_code})
        token = data.get("token", "")
        _, _ = st.call("GET", "/api/reading/history", token=token, query="child_id=other")
        logs = " ".join(st.auth.log) + " " + " ".join(st.gateway.gateway_log)
        state_text = st.auth.path.read_text(encoding="utf-8")
        secrets_found = [s for s in (pair_code, token, wx_code, "openid_log") if s and (s in logs or s in state_text)]
        check("S15 日志与状态文件不含配对码/令牌/code/OpenID 明文", status == 200 and not secrets_found,
              f"泄漏={secrets_found}")
    finally:
        st.close()


def s16():
    st = Stack()
    try:
        st.pair("openid_multi")
        t1 = st.call("POST", "/h/auth/login", body={"code": st.new_code("openid_multi")})[1]["token"]
        t2 = st.call("POST", "/h/auth/login", body={"code": st.new_code("openid_multi")})[1]["token"]
        s1, _ = st.call("GET", "/api/reading/stories", token=t1)
        s2, _ = st.call("GET", "/api/reading/stories", token=t2)
        st.auth.revoke_openid("openid_multi")
        s3, _ = st.call("GET", "/api/reading/stories", token=t1)
        s4, _ = st.call("GET", "/api/reading/stories", token=t2)
        check("S16 允许多个活跃会话且撤销后全部失效",
              (s1, s2) == (200, 200) and (s3, s4) == (401, 401),
              f"before={(s1, s2)} after={(s3, s4)}")
    finally:
        st.close()


def s17():
    st = Stack()
    try:
        st.pair("openid_re")
        st.auth.revoke_openid("openid_re")
        status, data = st.call("POST", "/h/auth/login", body={"code": st.new_code("openid_re")})
        check("S17 撤销后重登录必须回到未绑定状态",
              status == 403 and data.get("error", {}).get("code") == "auth_not_bound",
              f"status={status} data={data}")
    finally:
        st.close()


def s18():
    st = Stack()
    try:
        st.pair("openid_dev")
        s1, d1 = st.call("POST", "/h/auth/login", body={"code": st.new_code("openid_dev")})
        text = json.dumps(d1, ensure_ascii=False)
        no_device_claim = all(k not in text for k in ("device", "device_id", "imei", "udid"))
        snap = st.auth.snapshot()
        no_device_state = all("device" not in json.dumps(s, ensure_ascii=False) for s in snap["sessions"])
        st.auth.revoke_openid("openid_dev")
        s2, _ = st.call("GET", "/api/reading/stories", token=d1.get("token", ""))
        check("S18 同一 OpenID 换设备不声称设备识别能力且撤销后旧会话失效",
              s1 == 200 and no_device_claim and no_device_state and s2 == 401,
              f"s1={s1} no_device_claim={no_device_claim} s2={s2}")
    finally:
        st.close()


def s19():
    st = Stack()
    try:
        code1 = st.new_code("openid_code")
        s1, _ = st.call("POST", "/h/auth/login", body={"code": code1})
        pair_code = st.auth.issue_pairing_code()
        s2, d2 = st.call("POST", "/h/auth/pair", body={"code": code1, "pair_code": pair_code})
        s3, _ = st.call("POST", "/h/auth/pair",
                        body={"code": st.new_code("openid_code"), "pair_code": pair_code})
        check("S19 已消费 code 不得用于配对，配对必须用新 code",
              s1 == 403 and s2 == 401 and d2.get("error", {}).get("code") == "auth_invalid_code"
              and s3 == 200, f"s1={s1} s2={s2} s3={s3}")
    finally:
        st.close()


def s20():
    st = Stack()
    try:
        src = Path(h_auth.__file__).read_text(encoding="utf-8")
        tree = ast.parse(src)
        mods: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                mods.update(a.name.split(".")[0] for a in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                mods.add(node.module.split(".")[0])
        banned = {"urllib", "http", "socket", "requests", "ssl", "ftplib"}
        hits = sorted(mods & banned)
        st.pair("openid_mock")
        check("S20 虚拟微信身份交换隔离（无真实网络依赖、使用 Mock）",
              not hits and isinstance(st.auth.wechat, h_auth.MockWeChat) and st.wechat.call_count > 0,
              f"banned_imports={hits} calls={st.wechat.call_count}")
    finally:
        st.close()


def x01():
    """附加：与冻结原服务（虚拟数据目录）端到端连通性。"""
    st = Stack()
    try:
        import reading_server
        (st.data_dir / "reading_stories.json").write_text('{"stories": {}}', encoding="utf-8")
        upstream = reading_server.create_server(st.data_dir, mode="fake", port=0)
        threading.Thread(target=upstream.serve_forever, daemon=True).start()
        st.gateway.shutdown()
        st.gateway.server_close()
        st.gateway = h_gateway.create_gateway(st.auth, upstream_port=upstream.server_address[1])
        threading.Thread(target=st.gateway.serve_forever, daemon=True).start()
        st.port = st.gateway.server_address[1]
        token = st.token("openid_x01")
        s1, d1 = st.call("GET", "/api/reading/stories", token=token)
        s2, _ = st.call("GET", "/api/reading/imports", token=token)
        check("X01 与冻结原服务（虚拟数据目录）端到端连通且被排除端点仍拒绝",
              s1 == 200 and isinstance(d1, dict) and d1.get("ok") is True and s2 == 403,
              f"stories=({s1},{str(d1)[:120]}) imports={s2}")
    finally:
        st.close()


def x02():
    """附加：冻结保护——工作区不得出现任何冻结文件的改动。"""
    out = subprocess.run(["git", "status", "--porcelain"], cwd=str(HERE),
                         capture_output=True, text=True).stdout
    paths = [line[3:].strip().replace("\\", "/") for line in out.splitlines() if line.strip()]
    frozen_exact = {"reading_server.py", "training.py", "training_config.json", "kb.py",
                    "reading.py", "reading_engine.py", "reading_llm.py", "reading_pending.py",
                    "reading_records.py", "reading_profile.py", "reading_import.py",
                    "reading_explain.py", "reading_report.py", "reading_listening.py",
                    "reading_diagnosis.py"}

    def is_frozen(p: str) -> bool:
        if p.startswith("lab/english_kb/frontend/"):
            return True
        base = p.rsplit("/", 1)[-1]
        if base.startswith("acceptance_") or base in frozen_exact or "frozen_hashes.json" in base:
            return True
        if p.startswith("lab/english_kb/docs/phase2-") and "/phase2-h/" not in p:
            return True
        return False

    bad = [p for p in paths if is_frozen(p)]
    check("X02 冻结保护（工作区无冻结文件改动）", not bad, f"异常={bad}")


def main() -> int:
    for fn in (s01, s02, s03, s04, s05, s06, s07, s08, s09, s10, s11, s12, s13, s14,
               s15, s16, s17, s18, s19, s20, x01, x02):
        try:
            fn()
        except Exception as exc:  # 未执行/异常必须显式记为 FAIL，不许静默
            check(f"{fn.__name__} 执行异常", False, f"{type(exc).__name__}: {exc}")
    for name, reason in NOT_EXECUTED:
        print(f"[未执行] {name} —— {reason}")
    passed = sum(1 for _, ok, _ in RESULTS if ok)
    print(f"H2-SEC RESULT: {passed}/{len(RESULTS)} PASSED, {len(NOT_EXECUTED)} NOT EXECUTED")
    failed = [name for name, ok, _ in RESULTS if not ok]
    if failed:
        print("FAILED: " + "; ".join(failed))
    return 0 if not failed else 1


if __name__ == "__main__":
    raise SystemExit(main())
