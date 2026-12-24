"""D2-4-S2 验收：OpenAICompatibleProvider（本地 mock server，不访问外网）。"""
from __future__ import annotations

import json
import socketserver
import threading
import time

import reading_llm
from reading_llm import (
    GenerationContext,
    LLMConfig,
    LLMConfigError,
    LLMRequestError,
    LLMResponseFormatError,
    LLMTransportError,
    OpenAICompatibleProvider,
    generation_context,
)


class _MockServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, responder):
        super().__init__(("127.0.0.1", 0), _MockHandler)
        self.responder = responder
        self.records = []
        self.records_lock = threading.Lock()
        self.port = self.server_address[1]
        self._thread = threading.Thread(target=self.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        self._thread.start()

    def stop(self):
        try:
            self.shutdown()
        finally:
            self.server_close()


class _MockHandler(socketserver.BaseRequestHandler):
    def handle(self):
        try:
            self.request.settimeout(5.0)
            data = bytearray()
            while b"\r\n\r\n" not in data:
                chunk = self.request.recv(65536)
                if not chunk:
                    return
                data.extend(chunk)
                if len(data) > 256 * 1024:
                    return
            head, rest = bytes(data).split(b"\r\n\r\n", 1)
            lines = head.decode("iso-8859-1").split("\r\n")
            method, path, _version = lines[0].split(" ", 2)
            headers = {}
            for line in lines[1:]:
                if ":" not in line:
                    continue
                k, v = line.split(":", 1)
                headers[k.strip().lower()] = v.strip()
            clen = int(headers.get("content-length", "0") or "0")
            body = bytearray(rest)
            while len(body) < clen:
                chunk = self.request.recv(65536)
                if not chunk:
                    break
                body.extend(chunk)
            record = {
                "method": method,
                "path": path,
                "headers": headers,
                "body": bytes(body[:clen]),
            }
            with self.server.records_lock:
                self.server.records.append(record)
            try:
                self.server.responder(self.request, record, self.server)
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass
        except Exception:
            return


def _json_body(content=None, *, message_extra=None, choices_override=None):
    message = {"role": "assistant", "content": content}
    if message_extra:
        message.update(message_extra)
    choices = [{"message": message}] if choices_override is None else choices_override
    return json.dumps({"choices": choices}, ensure_ascii=False).encode("utf-8")


def _send_response(conn, body: bytes, *, status="200 OK", headers=None, content_length=None):
    hs = {
        "Content-Type": "application/json",
        "Content-Length": str(len(body) if content_length is None else content_length),
        "Connection": "close",
    }
    if headers:
        hs.update(headers)
    head = f"HTTP/1.1 {status}\r\n" + "".join(f"{k}: {v}\r\n" for k, v in hs.items()) + "\r\n"
    conn.sendall(head.encode("ascii") + body)


def _send_json(conn, content):
    _send_response(conn, _json_body(content))


def _responder(conn, record, server):
    path = record["path"]
    if path == "/ok":
        _send_json(conn, '{"draft_text":"Tom is happy.","questions":[]}')
    elif path == "/500":
        _send_response(conn, b'{"error":"boom"}', status="500 Internal Server Error")
    elif path == "/429":
        _send_response(conn, b'{"error":"rate"}', status="429 Too Many Requests")
    elif path == "/401":
        _send_response(conn, b'{"error":"bad key sk-test-secret-123"}', status="401 Unauthorized")
    elif path == "/badjson":
        _send_response(conn, b"not json")
    elif path == "/toolcalls":
        _send_json(conn, '{"draft_text":"x"}')
        # 重新构造带 tool_calls 的响应（上面的已经发送，改用专用分支）
    elif path == "/toolcalls2":
        _send_response(conn, _json_body(None, message_extra={"tool_calls": [{"id": "t1"}]}))
    elif path == "/multi":
        _send_response(conn, _json_body(None, choices_override=[
            {"message": {"role": "assistant", "content": "a"}},
            {"message": {"role": "assistant", "content": "b"}},
        ]))
    elif path == "/empty":
        _send_json(conn, "   ")
    elif path == "/nonstring":
        _send_response(conn, _json_body(123))
    elif path == "/chunked":
        body = _json_body("chunked ok")
        parts = []
        for i in range(0, len(body), 7):
            chunk = body[i:i + 7]
            parts.append(f"{len(chunk):X}\r\n".encode("ascii") + chunk + b"\r\n")
        parts.append(b"0\r\nX-Trailer: yes\r\n\r\n")
        head = (
            "HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
            "Transfer-Encoding: chunked\r\nConnection: close\r\n\r\n"
        ).encode("ascii")
        conn.sendall(head + b"".join(parts))
    elif path == "/chunkedbad":
        head = (
            "HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
            "Transfer-Encoding: chunked\r\nConnection: close\r\n\r\n"
        ).encode("ascii")
        conn.sendall(head + b"ZZZ\r\nabc\r\n")
    elif path == "/chunkedlarge":
        head = (
            "HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
            "Transfer-Encoding: chunked\r\nConnection: close\r\n\r\n"
        ).encode("ascii")
        conn.sendall(head)
        try:
            for _ in range(18):
                chunk = b"a" * 65536
                conn.sendall(f"{len(chunk):X}\r\n".encode("ascii") + chunk + b"\r\n")
            conn.sendall(b"0\r\n\r\n")
        except OSError:
            pass
    elif path == "/large":
        head = (
            "HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
            "Content-Length: 1100000\r\nConnection: close\r\n\r\n"
        ).encode("ascii")
        conn.sendall(head)
        # 故意不发 body：客户端若不在头部阶段拒绝会等到 timeout/deadline
    elif path == "/slow":
        body = _json_body("slow")
        head = (
            f"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
            f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n"
        ).encode("ascii")
        conn.sendall(head)
        try:
            for i in range(0, len(body)):
                conn.sendall(body[i:i + 1])
                time.sleep(0.05)
        except OSError:
            pass
    elif path == "/slowchunked":
        body = _json_body("slow chunked")
        chunks = b"".join(
            f"{len(body[i:i + 1]):X}\r\n".encode("ascii") + body[i:i + 1] + b"\r\n"
            for i in range(len(body))
        ) + b"0\r\n\r\n"
        head = (
            "HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
            "Transfer-Encoding: chunked\r\nConnection: close\r\n\r\n"
        ).encode("ascii")
        conn.sendall(head)
        try:
            for i in range(0, len(chunks)):
                conn.sendall(chunks[i:i + 1])
                time.sleep(0.03)
        except OSError:
            pass
    elif path == "/slowheaders":
        try:
            time.sleep(1.5)
        except Exception:
            pass
        _send_json(conn, "late")
    else:
        _send_response(conn, b"unknown", status="404 Not Found")


def _make_config(port, path="/ok", **overrides):
    cfg = {
        "schema_version": 1,
        "enabled": True,
        "provider": "openai_compatible",
        "model": "test-model",
        "api_url": f"http://127.0.0.1:{port}{path}",
        "api_key_env": "READING_LLM_TEST_KEY",
        "timeout_seconds": 1,
        "total_timeout_seconds": 10,
        "max_transport_retries": 0,
        "temperature": 0.4,
        "max_output_tokens": 800,
    }
    cfg.update(overrides)
    return LLMConfig(**cfg)


def _provider(port, path="/ok", *, env=None, sleeps=None, **overrides):
    cfg = _make_config(port, path, **overrides)
    environ = {"READING_LLM_TEST_KEY": "sk-test-secret-123"} if env is None else env
    sleep_fn = (lambda s: sleeps.append(s)) if sleeps is not None else (lambda s: None)
    return OpenAICompatibleProvider(cfg, environ=environ, sleep_fn=sleep_fn)


def _assert_secret_absent(obj, secret="sk-test-secret-123"):
    assert secret not in str(obj)
    assert secret not in repr(obj)


def run():
    results = []

    def check(name, fn):
        fn()
        results.append(name)
        print(f"PASS {name}")

    server = _MockServer(_responder)
    port = server.port
    try:
        def test_01_request_and_extract():
            p = _provider(port)
            out = p.generate("请生成故事", 0)
            assert out == '{"draft_text":"Tom is happy.","questions":[]}'
            assert len(server.records) == 1
            rec = server.records[0]
            assert rec["method"] == "POST" and rec["path"] == "/ok"
            assert rec["headers"]["authorization"] == "Bearer sk-test-secret-123"
            assert rec["headers"]["content-type"].startswith("application/json")
            payload = json.loads(rec["body"].decode("utf-8"))
            assert payload["model"] == "test-model"
            assert payload["messages"] == [{"role": "user", "content": "请生成故事"}]
            assert payload["temperature"] == 0.4
            assert payload["max_tokens"] == 800
            assert payload["stream"] is False
            for forbidden in ("tools", "functions", "tool_choice"):
                assert forbidden not in payload
            _assert_secret_absent(repr(p))
            _assert_secret_absent(p.config)
        check("01_request_and_extract", test_01_request_and_extract)

        def test_02_disabled():
            before = len(server.records)
            p = _provider(port, enabled=False)
            try:
                p.generate("hi", 0)
            except LLMConfigError as exc:
                assert exc.error_code == "llm_disabled"
            else:
                raise AssertionError("expected LLMConfigError")
            assert len(server.records) == before
        check("02_disabled_no_request", test_02_disabled)

        def test_03_missing_key():
            before = len(server.records)
            p = _provider(port, env={})
            try:
                p.generate("hi", 0)
            except LLMConfigError as exc:
                assert exc.error_code == "missing_api_key"
                _assert_secret_absent(exc)
            else:
                raise AssertionError("expected LLMConfigError")
            assert len(server.records) == before
        check("03_missing_key_no_request", test_03_missing_key)

        def test_04_bad_key_control():
            before = len(server.records)
            p = _provider(port, env={"READING_LLM_TEST_KEY": "sk-bad\r\nX-Injected: 1"})
            try:
                p.generate("hi", 0)
            except LLMConfigError as exc:
                assert exc.error_code == "invalid_api_key"
                assert "sk-bad" not in str(exc)
            else:
                raise AssertionError("expected LLMConfigError")
            assert len(server.records) == before
        check("04_bad_key_control", test_04_bad_key_control)

        def test_05_retry_500_exhausted():
            before = len(server.records)
            sleeps = []
            p = _provider(port, "/500", sleeps=sleeps, max_transport_retries=2)
            try:
                p.generate("hi", 0)
            except LLMTransportError as exc:
                assert exc.error_code == "server_error" and exc.status_code == 500
                _assert_secret_absent(exc)
            else:
                raise AssertionError("expected LLMTransportError")
            assert len(server.records) - before == 3
            assert sleeps == [0.5, 1.0]
        check("05_retry_500_exhausted", test_05_retry_500_exhausted)

        def test_06_retry_429_then_ok():
            state = {"n": 0}

            def responder(conn, record, srv):
                state["n"] += 1
                if state["n"] <= 2:
                    _send_response(conn, b'{"error":"rate"}', status="429 Too Many Requests")
                else:
                    _send_json(conn, "recovered")

            srv = _MockServer(responder)
            try:
                sleeps = []
                p = _provider(srv.port, "/429", sleeps=sleeps, max_transport_retries=2)
                out = p.generate("hi", 0)
                assert out == "recovered"
                assert state["n"] == 3
                assert sleeps == [0.5, 1.0]
            finally:
                srv.stop()
        check("06_retry_429_then_ok", test_06_retry_429_then_ok)

        def test_07_4xx_no_retry():
            before = len(server.records)
            p = _provider(port, "/401", max_transport_retries=2)
            try:
                p.generate("hi", 0)
            except LLMRequestError as exc:
                assert exc.error_code == "request_status" and exc.status_code == 401
                _assert_secret_absent(exc)
            else:
                raise AssertionError("expected LLMRequestError")
            assert len(server.records) - before == 1
        check("07_4xx_no_retry", test_07_4xx_no_retry)

        def test_08_budget_exhausted_across_retries():
            before = len(server.records)
            cfg = _make_config(port, "/500", max_transport_retries=2)
            p = OpenAICompatibleProvider(cfg, environ={"READING_LLM_TEST_KEY": "sk-test-secret-123"}, sleep_fn=lambda s: None)
            ctx = GenerationContext(deadline_monotonic=time.monotonic() + 10, max_http_requests=2)
            try:
                with generation_context(ctx):
                    p.generate("hi", 0)
            except LLMTransportError as exc:
                assert exc.error_code == "request_budget_exhausted"
            else:
                raise AssertionError("expected request_budget_exhausted")
            assert len(server.records) - before == 2
            assert ctx.requests_used == 2
        check("08_budget_exhausted_across_retries", test_08_budget_exhausted_across_retries)

        def test_09_deadline_slow_content():
            before = len(server.records)
            cfg = _make_config(port, "/slow", timeout_seconds=1)
            p = OpenAICompatibleProvider(cfg, environ={"READING_LLM_TEST_KEY": "sk-test-secret-123"})
            ctx = GenerationContext(deadline_monotonic=time.monotonic() + 0.35, max_http_requests=2)
            start = time.monotonic()
            try:
                with generation_context(ctx):
                    p.generate("hi", 0)
            except LLMTransportError as exc:
                elapsed = time.monotonic() - start
                assert exc.error_code == "deadline_exceeded", exc.error_code
                assert elapsed < 1.2, elapsed
            else:
                raise AssertionError("expected deadline_exceeded")
            assert len(server.records) - before == 1
        check("09_deadline_slow_content", test_09_deadline_slow_content)

        def test_10_chunked_valid():
            p = _provider(port, "/chunked")
            assert p.generate("hi", 0) == "chunked ok"
        check("10_chunked_valid", test_10_chunked_valid)

        def test_11_chunked_malformed():
            before = len(server.records)
            p = _provider(port, "/chunkedbad", max_transport_retries=2)
            try:
                p.generate("hi", 0)
            except LLMResponseFormatError as exc:
                assert exc.error_code == "invalid_chunked_response"
            else:
                raise AssertionError("expected invalid_chunked_response")
            assert len(server.records) - before == 1
        check("11_chunked_malformed", test_11_chunked_malformed)

        def test_12_chunked_too_large():
            before = len(server.records)
            p = _provider(port, "/chunkedlarge")
            try:
                p.generate("hi", 0)
            except LLMResponseFormatError as exc:
                assert exc.error_code == "response_too_large"
            else:
                raise AssertionError("expected response_too_large")
            assert len(server.records) - before == 1
        check("12_chunked_too_large", test_12_chunked_too_large)

        def test_13_content_length_too_large_fast():
            p = _provider(port, "/large")
            cfg = p.config
            start = time.monotonic()
            try:
                p.generate("hi", 0)
            except LLMResponseFormatError as exc:
                assert exc.error_code == "response_too_large"
                assert time.monotonic() - start < 0.8
            else:
                raise AssertionError("expected response_too_large")
        check("13_content_length_too_large_fast", test_13_content_length_too_large_fast)

        def test_14_bad_response_shapes():
            cases = [
                ("/badjson", "invalid_response_json"),
                ("/toolcalls2", "tool_calls_forbidden"),
                ("/multi", "invalid_response_schema"),
                ("/empty", "invalid_response_schema"),
                ("/nonstring", "invalid_response_schema"),
            ]
            for path, code in cases:
                p = _provider(port, path, max_transport_retries=2)
                try:
                    p.generate("hi", 0)
                except LLMResponseFormatError as exc:
                    assert exc.error_code == code, (path, exc.error_code)
                else:
                    raise AssertionError(f"expected error for {path}")
        check("14_bad_response_shapes", test_14_bad_response_shapes)

        def test_15_direct_call_fresh_context_each_time():
            before = len(server.records)
            p = _provider(port, "/500", max_transport_retries=1)
            for _ in range(2):
                try:
                    p.generate("hi", 0)
                except LLMTransportError:
                    pass
                else:
                    raise AssertionError("expected server_error")
            assert len(server.records) - before == 4
        check("15_direct_call_fresh_context_each_time", test_15_direct_call_fresh_context_each_time)

        def test_16_https_handshake_failure_is_tls_error():
            import socket
            lsock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            lsock.bind(("127.0.0.1", 0))
            lsock.listen(1)
            tls_port = lsock.getsockname()[1]

            def plain_reply():
                try:
                    conn, _ = lsock.accept()
                    conn.sendall(b"HTTP/1.1 400 Bad Request\r\nContent-Length: 0\r\n\r\n")
                    conn.close()
                except OSError:
                    pass
                finally:
                    try:
                        lsock.close()
                    except OSError:
                        pass

            thread = threading.Thread(target=plain_reply, daemon=True)
            thread.start()
            cfg = _make_config(port, "/ok", max_transport_retries=0)
            cfg = LLMConfig(**{**cfg.__dict__, "api_url": f"https://127.0.0.1:{tls_port}/ok"})
            p = OpenAICompatibleProvider(cfg, environ={"READING_LLM_TEST_KEY": "sk-test-secret-123"})
            try:
                p.generate("hi", 0)
            except LLMTransportError as exc:
                assert exc.error_code == "tls_error", exc.error_code
                _assert_secret_absent(exc)
            else:
                raise AssertionError("expected LLMTransportError")
            finally:
                thread.join(timeout=1.0)
        check("16_https_handshake_failure_is_tls_error", test_16_https_handshake_failure_is_tls_error)

        def test_17_deadline_slow_chunked():
            before = len(server.records)
            cfg = _make_config(port, "/slowchunked", timeout_seconds=1)
            p = OpenAICompatibleProvider(cfg, environ={"READING_LLM_TEST_KEY": "sk-test-secret-123"})
            ctx = GenerationContext(deadline_monotonic=time.monotonic() + 0.35, max_http_requests=2)
            start = time.monotonic()
            try:
                with generation_context(ctx):
                    p.generate("hi", 0)
            except LLMTransportError as exc:
                elapsed = time.monotonic() - start
                assert exc.error_code == "deadline_exceeded", exc.error_code
                assert elapsed < 1.2, elapsed
            else:
                raise AssertionError("expected deadline_exceeded")
            assert len(server.records) - before == 1
        check("17_deadline_slow_chunked", test_17_deadline_slow_chunked)

        def test_18_no_progress_timeout_retryable():
            before = len(server.records)
            p = _provider(port, "/slowheaders", timeout_seconds=1, max_transport_retries=0)
            start = time.monotonic()
            try:
                p.generate("hi", 0)
            except LLMTransportError as exc:
                elapsed = time.monotonic() - start
                assert exc.error_code == "request_timeout", exc.error_code
                assert 0.8 <= elapsed < 1.3, elapsed
            else:
                raise AssertionError("expected request_timeout")
            assert len(server.records) - before == 1
        check("18_no_progress_timeout_retryable", test_18_no_progress_timeout_retryable)
    finally:
        server.stop()

    print(f"\nD2-4-S2 RESULT: {len(results)}/18 PASSED")


if __name__ == "__main__":
    run()