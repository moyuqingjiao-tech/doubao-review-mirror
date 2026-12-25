"""H2 独立网关（虚拟数据验证阶段实现）。

设计基线：PHASE2_H2_1_DESIGN.md v3（镜像固定 SHA f2f17ee91d05f314ec3cbdf0e306c38a2eccc174）。
职责：默认拒绝＋白名单、会话令牌校验、child_id 由服务端会话注入、只转发到本机原服务。
硬约束：
- 不修改任何冻结文件；不提供静态文件服务；不转发到任意用户指定地址（只允许 127.0.0.1）；
- 被排除端点即使令牌有效也不转发；401/403 响应体固定为脱敏错误码，不泄露 child_id 存在性或绑定细节；
- 不记录令牌、配对码、code、OpenID 等敏感值。
"""
from __future__ import annotations

import http.client
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qsl, urlencode, urlsplit

import h_auth

HEALTH_PATH = "/h/health"
AUTH_PATHS = {"/h/auth/login", "/h/auth/pair"}

WHITELIST_GET_EXACT = {
    "/api/reading/stories",
    "/api/reading/history",
    "/api/reading/profile",
    "/api/reading/report",
}
WHITELIST_GET_PREFIX = ("/api/reading/stories/", "/api/reading/attempts/")
WHITELIST_POST_EXACT = {
    "/api/reading/answers",
    "/api/reading/explain/word",
    "/api/reading/explain/sentence",
}

MAX_BODY_BYTES = 1_000_000


class GatewayError(Exception):
    def __init__(self, status: int, code: str, message_zh: str):
        super().__init__(code)
        self.status = status
        self.code = code
        self.message_zh = message_zh


def _bad_path(path: str) -> bool:
    if "\\" in path or "\x00" in path:
        return True
    parts = path.split("/")
    return any(part in ("", ".", "..") for part in parts[1:])


def is_whitelisted(method: str, path: str) -> bool:
    if _bad_path(path):
        return False
    if method == "GET":
        return path in WHITELIST_GET_EXACT or path.startswith(WHITELIST_GET_PREFIX)
    if method == "POST":
        return path in WHITELIST_POST_EXACT
    return False


class GatewayServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, address, auth: h_auth.AuthService, *, upstream_host: str,
                 upstream_port: int):
        if upstream_host != "127.0.0.1":
            raise ValueError("网关只能转发到本机 127.0.0.1，不允许任意地址")
        self.auth = auth
        self.upstream_host = upstream_host
        self.upstream_port = int(upstream_port)
        self.gateway_log: list[str] = []
        super().__init__(address, GatewayHandler)


class GatewayHandler(BaseHTTPRequestHandler):
    server: GatewayServer

    def log_message(self, fmt, *args):  # 只记方法与路径，不记头与请求体
        self.server.gateway_log.append(f"{self.command} {self.path.split('?', 1)[0]}")

    def do_GET(self):
        self._dispatch("GET")

    def do_POST(self):
        self._dispatch("POST")

    # -- 输出 ----------------------------------------------------------
    def _send_json(self, status: int, payload: dict):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _send_raw(self, status: int, content_type: str, payload: bytes):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            self.wfile.write(payload)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _error(self, err: GatewayError):
        self._send_json(err.status, {"ok": False, "error": {"code": err.code, "message_zh": err.message_zh}})

    # -- 输入 ----------------------------------------------------------
    def _read_raw(self) -> bytes:
        """先把请求体读空，避免未读数据导致连接被系统中止。"""
        raw_len = self.headers.get("Content-Length")
        if not raw_len:
            return b""
        try:
            length = int(raw_len)
        except (TypeError, ValueError):
            raise GatewayError(400, "invalid_request", "请求格式不正确。")
        if length < 0:
            raise GatewayError(400, "invalid_request", "请求格式不正确。")
        if length > MAX_BODY_BYTES:
            raise GatewayError(413, "payload_too_large", "请求内容过大。")
        return self.rfile.read(length) if length else b""

    def _read_json(self) -> dict:
        raw = getattr(self, "_raw_body", b"")
        if not raw:
            return {}
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise GatewayError(400, "invalid_json", "请求格式不正确。")
        if not isinstance(data, dict):
            raise GatewayError(400, "invalid_request", "请求格式不正确。")
        return data

    def _require_token(self) -> dict:
        header = self.headers.get("Authorization") or ""
        if not header.startswith("Bearer "):
            raise GatewayError(401, "auth_required", "请先登录。")
        token = header[len("Bearer "):].strip()
        try:
            return self.server.auth.verify(token)
        except h_auth.AuthError as err:
            raise GatewayError(err.status, err.code, err.message_zh) from None

    # -- child_id 注入 -------------------------------------------------
    def _inject_query(self, query: str, session: dict) -> str:
        pairs = parse_qsl(query, keep_blank_values=True)
        for key, value in pairs:
            if key == "child_id" and value != session["child_id"]:
                raise GatewayError(403, "auth_child_id_forbidden", "不允许指定其他孩子的数据。")
        kept = [(k, v) for k, v in pairs if k != "child_id"]
        kept.append(("child_id", session["child_id"]))
        return urlencode(kept)

    def _inject_body(self, body: dict, session: dict) -> bytes:
        if "child_id" in body and body.get("child_id") != session["child_id"]:
            raise GatewayError(403, "auth_child_id_forbidden", "不允许指定其他孩子的数据。")
        body.pop("child_id", None)
        body["child_id"] = session["child_id"]
        return json.dumps(body, ensure_ascii=False).encode("utf-8")

    # -- 转发 ----------------------------------------------------------
    def _forward(self, method: str, path: str, query: str, body: bytes | None):
        target = path + ("?" + query if query else "")
        conn = http.client.HTTPConnection(self.server.upstream_host, self.server.upstream_port, timeout=30)
        try:
            headers = {}
            if body is not None:
                headers["Content-Type"] = "application/json"
                headers["Content-Length"] = str(len(body))
            conn.request(method, target, body=body, headers=headers)
            resp = conn.getresponse()
            payload = resp.read()
            ctype = resp.getheader("Content-Type") or "application/json; charset=utf-8"
            return resp.status, ctype, payload
        finally:
            conn.close()

    # -- 分发 ----------------------------------------------------------
    def _dispatch(self, method: str):
        parsed = urlsplit(self.path)
        path = parsed.path
        try:
            self._raw_body = self._read_raw()
            if path == HEALTH_PATH and method == "GET":
                return self._send_json(200, {"ok": True})
            if path in AUTH_PATHS:
                if method != "POST":
                    raise GatewayError(405, "method_not_allowed", "该接口仅支持 POST。")
                return self._auth(path, self._read_json())
            if not path.startswith("/api/reading"):
                # 网关不提供任何静态文件服务，也不暴露目录
                raise GatewayError(404, "not_found", "未找到该资源。")
            if method not in ("GET", "POST"):
                raise GatewayError(405, "method_not_allowed", "不支持的请求方法。")
            session = self._require_token()  # 先鉴权：未认证一律 401，不透露白名单结构
            if not is_whitelisted(method, path):
                # 被排除端点即使令牌有效也不转发
                raise GatewayError(403, "forbidden", "该接口未开放。")
            query = self._inject_query(parsed.query, session)
            body = None
            if method == "POST":
                body = self._inject_body(self._read_json(), session)
            status, ctype, payload = self._forward(method, path, query, body)
            self._send_raw(status, ctype, payload)
        except GatewayError as err:
            self._error(err)
        except Exception:
            self._error(GatewayError(500, "internal_error", "服务暂时不可用，请稍后再试。"))

    def _auth(self, path: str, body: dict):
        code = body.get("code")
        if not isinstance(code, str) or not code:
            raise GatewayError(400, "auth_invalid_request", "缺少登录凭证。")
        try:
            if path == "/h/auth/login":
                result = self.server.auth.login(code)
            else:
                pair_code = body.get("pair_code")
                if not isinstance(pair_code, str) or not pair_code:
                    raise GatewayError(400, "auth_invalid_request", "缺少配对码。")
                result = self.server.auth.pair(code, pair_code)
        except h_auth.AuthError as err:
            raise GatewayError(err.status, err.code, err.message_zh) from None
        self._send_json(200, {"ok": True, **result})


def create_gateway(auth: h_auth.AuthService, *, upstream_port: int, port: int = 0,
                   upstream_host: str = "127.0.0.1") -> GatewayServer:
    return GatewayServer(("127.0.0.1", port), auth,
                         upstream_host=upstream_host, upstream_port=upstream_port)
