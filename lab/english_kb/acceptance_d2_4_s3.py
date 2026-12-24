"""D2-4-S3 验收：ReadingEngine 接入真实 Provider、失败日志、pending 与发布保护（本地 mock server）。"""
from __future__ import annotations

import hashlib
import json
import os
import socketserver
import tempfile
import threading
import time
from pathlib import Path

import kb
import reading
import reading_engine as eng
import reading_llm
import reading_pending
from acceptance_d2_2 import GOOD, BAD_EMPEROR_STORY, _with_story

HERE = Path(__file__).resolve().parent
SCENE = "taoyuan_oath"
ENV_KEY = "READING_LLM_S3_TEST_KEY"
SECRET = "sk-test-secret-123"
GOOD_CONTENT = json.dumps(GOOD, ensure_ascii=False)
BAD_CONTENT = json.dumps(_with_story(BAD_EMPEROR_STORY), ensure_ascii=False)
STAGE1_FILES = [
    "kb.py", "training.py", "training_config.json", "training_meanings.json",
    "samples_step2/progress.json", "samples_step2/practice_log.jsonl", "samples_step2/training_config.json",
]


class _MockServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, responder):
        super().__init__(("127.0.0.1", 0), _MockHandler)
        self.responder = responder
        self.records = []
        self.lock = threading.Lock()
        self.port = self.server_address[1]
        self.thread = threading.Thread(target=self.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        self.thread.start()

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
                if len(data) > 512 * 1024:
                    return
            head, rest = bytes(data).split(b"\r\n\r\n", 1)
            lines = head.decode("iso-8859-1").split("\r\n")
            method, path, _ = lines[0].split(" ", 2)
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
            record = {"method": method, "path": path, "headers": headers, "body": bytes(body[:clen])}
            with self.server.lock:
                self.server.records.append(record)
            try:
                self.server.responder(self.request, record, self.server)
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass
        except Exception:
            return


def _envelope_bytes(content, *, tool_calls=False, status="200 OK", content_length=None):
    if tool_calls:
        message = {"role": "assistant", "content": None, "tool_calls": [{"id": "t1", "type": "function"}]}
    else:
        message = {"role": "assistant", "content": content}
    body = json.dumps({"choices": [{"message": message}]}, ensure_ascii=False).encode("utf-8")
    length = len(body) if content_length is None else content_length
    head = (
        f"HTTP/1.1 {status}\r\nContent-Type: application/json\r\n"
        f"Content-Length: {length}\r\nConnection: close\r\n\r\n"
    ).encode("ascii")
    return head + body


def _send_content(conn, content):
    conn.sendall(_envelope_bytes(content))


def _send_status(conn, status, body=b'{"error":"err"}'):
    head = (
        f"HTTP/1.1 {status}\r\nContent-Type: application/json\r\n"
        f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n"
    ).encode("ascii")
    conn.sendall(head + body)


def _send_raw_envelope(conn, raw_body: bytes, status="200 OK"):
    head = (
        f"HTTP/1.1 {status}\r\nContent-Type: application/json\r\n"
        f"Content-Length: {len(raw_body)}\r\nConnection: close\r\n\r\n"
    ).encode("ascii")
    conn.sendall(head + raw_body)


def _make_provider(server, *, retries=0, timeout_seconds=1, total_timeout_seconds=10, environ=None):
    cfg = reading_llm.LLMConfig(
        provider="openai_compatible",
        model="s3-model",
        api_url=f"http://127.0.0.1:{server.port}/v1/chat/completions",
        api_key_env=ENV_KEY,
        timeout_seconds=timeout_seconds,
        total_timeout_seconds=total_timeout_seconds,
        max_transport_retries=retries,
        temperature=0.4,
        max_output_tokens=800,
        schema_version=1,
        enabled=True,
    )
    return reading_llm.OpenAICompatibleProvider(cfg, environ=environ, sleep_fn=lambda s: None)


def _make_engine(tmp, provider, *, max_attempts=3):
    return eng.ReadingEngine(
        kb.KnowledgeBase.from_seed(), reading.load_scene_glossary(), tmp, provider,
        config={"max_attempts": max_attempts},
    )


def _stories(tmp):
    p = Path(tmp) / "reading_stories.json"
    if not p.exists():
        return {}
    return json.loads(p.read_text(encoding="utf-8"))["stories"]


def _failed(tmp):
    p = Path(tmp) / "failed_attempts.jsonl"
    if not p.exists():
        return []
    return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines() if x.strip()]


def _stage1_hashes():
    out = {}
    for rel in STAGE1_FILES:
        fp = HERE / rel
        out[rel] = hashlib.sha256(fp.read_bytes()).hexdigest() if fp.exists() else None
    return out


def _prompts(server):
    return [json.loads(r["body"].decode("utf-8"))["messages"][0]["content"] for r in server.records]


def run():
    old_env = os.environ.get(ENV_KEY)
    os.environ[ENV_KEY] = SECRET
    results = []

    def check(name, fn):
        fn()
        results.append(name)
        print(f"PASS {name}")

    try:
        def t01_fake_compat_and_context_lifecycle():
            seen = []

            class CheckingFake(eng.FakeLLM):
                def generate(self, prompt, attempt):
                    seen.append(reading_llm.get_generation_context())
                    return super().generate(prompt, attempt)

            with tempfile.TemporaryDirectory() as d:
                llm = CheckingFake([GOOD])
                engine = eng.ReadingEngine(kb.KnowledgeBase.from_seed(), reading.load_scene_glossary(), d, llm)
                res = engine.generate_story(SCENE, story_id="story_fake")
                assert res["ok"] and res["published"]
                assert len(seen) == 1 and isinstance(seen[0], reading_llm.GenerationContext)
                assert seen[0].requests_used == 0
                assert reading_llm.get_generation_context() is None
                res2 = engine.generate_story(SCENE, story_id="story_fake")
                assert res2["ok"] and res2["story"]["version"] == 2
                assert seen[1] is not seen[0]
                assert reading_llm.get_generation_context() is None
        check("01_fake_compat_and_context_lifecycle", t01_fake_compat_and_context_lifecycle)

        def t02_provider_success_publish():
            server = _MockServer(lambda conn, rec, srv: _send_content(conn, GOOD_CONTENT))
            try:
                before = _stage1_hashes()
                with tempfile.TemporaryDirectory() as d:
                    provider = _make_provider(server)
                    engine = _make_engine(d, provider)
                    res = engine.generate_story(SCENE, story_id="story_provider")
                    assert res["ok"] and res["published"] and res["attempts"] == 1
                    assert res["story"]["version"] == 1
                    assert len(server.records) == 1
                    assert server.records[0]["headers"]["authorization"] == f"Bearer {SECRET}"
                    payload = json.loads(server.records[0]["body"].decode("utf-8"))
                    assert payload["model"] == "s3-model"
                    for forbidden in ("tools", "functions", "tool_choice"):
                        assert forbidden not in payload
                    assert "new_words" in _prompts(server)[0]
                    assert _failed(d) == []
                    assert not (Path(d) / "reading_pending_words.json").exists()
                    assert not (Path(d) / "progress.json").exists()
                    assert (Path(d) / "reading_stories.json").read_text(encoding="utf-8").find(SECRET) < 0
                    assert reading_llm.get_generation_context() is None
                assert _stage1_hashes() == before
            finally:
                server.stop()
        check("02_provider_success_publish", t02_provider_success_publish)

        def t03_content_fail_then_rewrite_publish():
            state = {"n": 0}

            def responder(conn, rec, srv):
                state["n"] += 1
                _send_content(conn, BAD_CONTENT if state["n"] == 1 else GOOD_CONTENT)

            server = _MockServer(responder)
            try:
                with tempfile.TemporaryDirectory() as d:
                    provider = _make_provider(server)
                    engine = _make_engine(d, provider)
                    store = reading_pending.PendingWordStore(base_dir=d)
                    res = engine.generate_story(SCENE, story_id="story_rewrite", pending_store=store)
                    assert res["ok"] and res["published"] and res["attempts"] == 2
                    assert len(server.records) == 2
                    p2 = _prompts(server)[1]
                    assert "emperor" in p2 and "The emperor is a good friend" in p2
                    assert _failed(d) == []
                    assert not (Path(d) / "reading_pending_words.json").exists() or store.load()["words"] == {}
            finally:
                server.stop()
        check("03_content_fail_then_rewrite_publish", t03_content_fail_then_rewrite_publish)

        def t04_three_content_failures_pending_and_replay():
            server = _MockServer(lambda conn, rec, srv: _send_content(conn, BAD_CONTENT))
            try:
                before_kb = kb.KnowledgeBase.from_seed().vocab
                with tempfile.TemporaryDirectory() as d:
                    provider = _make_provider(server)
                    engine = _make_engine(d, provider)
                    store = reading_pending.PendingWordStore(base_dir=d)
                    res = engine.generate_story(SCENE, story_id="story_fail", pending_store=store)
                    assert not res["ok"] and not res["published"]
                    assert len(server.records) == 3
                    assert _stories(d) == {}
                    lines = _failed(d)
                    assert len(lines) == 1
                    rec = lines[0]
                    assert rec["failure_id"].startswith("story_fail:taoyuan_oath:")
                    assert rec["attempt_count"] == 3
                    assert all(r["ok"] is False for r in rec["attempts"])
                    assert all(any(e.get("kind") == "unknown_words" for e in r["errors"]) for r in rec["attempts"])
                    words = store.load()["words"]
                    assert list(words) == [f"{SCENE}:emperor"]
                    assert len(words[f"{SCENE}:emperor"]["sources"]) == 1
                    before_text = (Path(d) / "reading_pending_words.json").read_text(encoding="utf-8")
                    before_record = json.loads(before_text)
                    store.collect_from_failed_record(rec)
                    store.collect_from_failed_record(rec)
                    after_text = (Path(d) / "reading_pending_words.json").read_text(encoding="utf-8")
                    assert after_text == before_text
                    assert json.loads(after_text) == before_record
                    raw_failed = (Path(d) / "failed_attempts.jsonl").read_text(encoding="utf-8")
                    assert SECRET not in raw_failed
                    assert kb.KnowledgeBase.from_seed().vocab == before_kb
            finally:
                server.stop()
        check("04_three_content_failures_pending_and_replay", t04_three_content_failures_pending_and_replay)

        def t05_transport_exhaust_after_prior_content_failure():
            state = {"n": 0}

            def responder(conn, rec, srv):
                state["n"] += 1
                if state["n"] == 1:
                    _send_content(conn, BAD_CONTENT)
                else:
                    _send_status(conn, "500 Internal Server Error")

            server = _MockServer(responder)
            try:
                with tempfile.TemporaryDirectory() as d:
                    provider = _make_provider(server, retries=1)
                    engine = _make_engine(d, provider)
                    store = reading_pending.PendingWordStore(base_dir=d)
                    res = engine.generate_story(SCENE, story_id="story_transport", pending_store=store)
                    assert not res["ok"] and not res["published"]
                    assert len(server.records) == 3, len(server.records)
                    rec = _failed(d)[0]
                    assert rec["attempt_count"] == 2
                    assert rec["attempts"][0]["errors"][0]["kind"] == "unknown_words"
                    err = rec["attempts"][1]["errors"][0]
                    assert err["kind"] == "llm_transport"
                    assert err["error_code"] == "server_error"
                    assert err["status_code"] == 500
                    assert "HTTP 500" in err["message"]
                    assert list(store.load()["words"]) == [f"{SCENE}:emperor"]
                    assert _stories(d) == {}
            finally:
                server.stop()
        check("05_transport_exhaust_after_prior_content_failure", t05_transport_exhaust_after_prior_content_failure)

        def t06_429_exhaust_no_next_content_round():
            server = _MockServer(lambda conn, rec, srv: _send_status(conn, "429 Too Many Requests", b'{"error":"rate"}'))
            try:
                with tempfile.TemporaryDirectory() as d:
                    provider = _make_provider(server, retries=2)
                    engine = _make_engine(d, provider)
                    res = engine.generate_story(SCENE, story_id="story_429")
                    assert not res["ok"] and not res["published"]
                    assert len(server.records) == 3, len(server.records)
                    rec = _failed(d)[0]
                    assert rec["attempt_count"] == 1
                    err = rec["attempts"][0]["errors"][0]
                    assert err["kind"] == "llm_transport" and err["error_code"] == "rate_limited" and err["status_code"] == 429
                    assert _stories(d) == {}
                    assert not (Path(d) / "reading_pending_words.json").exists()
            finally:
                server.stop()
        check("06_429_exhaust_no_next_content_round", t06_429_exhaust_no_next_content_round)

        def t07_4xx_no_retry_secret_redacted():
            body = f'{{"error":"bad {SECRET} Bearer tok_abc key=mykey"}}'.encode("utf-8")
            server = _MockServer(lambda conn, rec, srv: _send_status(conn, "401 Unauthorized", body))
            try:
                with tempfile.TemporaryDirectory() as d:
                    provider = _make_provider(server, retries=2)
                    engine = _make_engine(d, provider)
                    res = engine.generate_story(SCENE, story_id="story_401")
                    assert not res["ok"] and not res["published"]
                    assert len(server.records) == 1
                    rec = _failed(d)[0]
                    assert rec["attempt_count"] == 1
                    err = rec["attempts"][0]["errors"][0]
                    assert err["kind"] == "llm_request" and err["status_code"] == 401
                    raw = (Path(d) / "failed_attempts.jsonl").read_text(encoding="utf-8")
                    for bad in (SECRET, "Bearer tok_abc", "key=mykey"):
                        assert bad not in raw
                    assert _stories(d) == {}
                    assert reading_llm.get_generation_context() is None
            finally:
                server.stop()
        check("07_4xx_no_retry_secret_redacted", t07_4xx_no_retry_secret_redacted)

        def t08_response_format_error_retried_as_content():
            for mode in ("badjson", "toolcalls"):
                state = {"n": 0}

                def responder(conn, rec, srv):
                    state["n"] += 1
                    if state["n"] == 1:
                        if mode == "badjson":
                            _send_raw_envelope(conn, b"not-json-at-all")
                        else:
                            conn.sendall(_envelope_bytes(None, tool_calls=True))
                    else:
                        _send_content(conn, GOOD_CONTENT)

                server = _MockServer(responder)
                try:
                    with tempfile.TemporaryDirectory() as d:
                        provider = _make_provider(server, retries=2)
                        engine = _make_engine(d, provider)
                        res = engine.generate_story(SCENE, story_id=f"story_fmt_{mode}")
                        assert res["ok"] and res["published"] and res["attempts"] == 2, (mode, res)
                        assert len(server.records) == 2
                        rec0 = res["attempt_records"][0]
                        assert rec0["errors"][0]["kind"] == "llm_response_format"
                        expected_code = "invalid_response_json" if mode == "badjson" else "tool_calls_forbidden"
                        assert rec0["errors"][0]["error_code"] == expected_code
                        assert _failed(d) == []
                finally:
                    server.stop()
        check("08_response_format_error_retried_as_content", t08_response_format_error_retried_as_content)

        def t09_three_response_format_failures_log_only():
            server = _MockServer(lambda conn, rec, srv: _send_raw_envelope(conn, b"still-not-json"))
            try:
                with tempfile.TemporaryDirectory() as d:
                    provider = _make_provider(server, retries=2)
                    engine = _make_engine(d, provider)
                    res = engine.generate_story(SCENE, story_id="story_fmt_allfail")
                    assert not res["ok"] and not res["published"]
                    assert len(server.records) == 3
                    recs = res["failure_record"]["attempts"]
                    assert len(recs) == 3
                    assert all(r["errors"][0]["kind"] == "llm_response_format" for r in recs)
                    assert _stories(d) == {}
                    assert len(_failed(d)) == 1
                    assert not (Path(d) / "reading_pending_words.json").exists()
            finally:
                server.stop()
        check("09_three_response_format_failures_log_only", t09_three_response_format_failures_log_only)

        def t10_budget_exhausted_engine_path():
            server = _MockServer(lambda conn, rec, srv: _send_status(conn, "500 Internal Server Error"))
            try:
                with tempfile.TemporaryDirectory() as d:
                    provider = _make_provider(server, retries=2)
                    engine = _make_engine(d, provider)
                    ctx = reading_llm.GenerationContext(deadline_monotonic=time.monotonic() + 10, max_http_requests=2)
                    engine._create_context = lambda max_attempts: ctx
                    res = engine.generate_story(SCENE, story_id="story_budget")
                    assert not res["ok"] and not res["published"]
                    assert len(server.records) == 2
                    assert ctx.requests_used == 2
                    rec = _failed(d)[0]
                    assert rec["attempt_count"] == 1
                    err = rec["attempts"][0]["errors"][0]
                    assert err["kind"] == "llm_transport" and err["error_code"] == "request_budget_exhausted"
                    assert _stories(d) == {}
            finally:
                server.stop()
        check("10_budget_exhausted_engine_path", t10_budget_exhausted_engine_path)

        def t11_deadline_slow_trickle_engine_path():
            def responder(conn, rec, srv):
                body = _envelope_bytes("slow " * 1000)
                conn.sendall(body[:body.find(b"\r\n\r\n") + 4])
                payload = body[body.find(b"\r\n\r\n") + 4:]
                try:
                    for i in range(len(payload)):
                        conn.sendall(payload[i:i + 1])
                        time.sleep(0.05)
                except OSError:
                    return

            server = _MockServer(responder)
            try:
                with tempfile.TemporaryDirectory() as d:
                    provider = _make_provider(server, retries=2, timeout_seconds=2, total_timeout_seconds=10)
                    engine = _make_engine(d, provider)
                    start = time.monotonic()
                    res = engine.generate_story(SCENE, story_id="story_slow")
                    elapsed = time.monotonic() - start
                    assert not res["ok"] and not res["published"]
                    assert elapsed <= 10.6, elapsed
                    assert elapsed >= 9.5, elapsed
                    assert len(server.records) == 1
                    rec = _failed(d)[0]
                    err = rec["attempts"][0]["errors"][0]
                    assert err["kind"] == "llm_transport" and err["error_code"] == "deadline_exceeded"
                    assert _stories(d) == {}
                    assert not (Path(d) / "reading_pending_words.json").exists()
            finally:
                server.stop()
        check("11_deadline_slow_trickle_engine_path", t11_deadline_slow_trickle_engine_path)

        def t12_secret_redacted_in_raw_preview():
            content = json.dumps({
                "draft_text": f"{SECRET} Bearer tok_abc key=mykey api_key=otherkey",
                "questions": [],
            }, ensure_ascii=False)
            server = _MockServer(lambda conn, rec, srv: _send_content(conn, content))
            try:
                with tempfile.TemporaryDirectory() as d:
                    provider = _make_provider(server)
                    engine = _make_engine(d, provider)
                    res = engine.generate_story(SCENE, story_id="story_secret")
                    assert not res["ok"] and not res["published"]
                    assert len(server.records) == 3
                    for r in res["attempt_records"]:
                        preview = r["raw_response_preview"]
                        assert SECRET not in preview
                        assert "Bearer tok_abc" not in preview
                        assert "key=mykey" not in preview
                        assert "[REDACTED]" in preview
                    raw = (Path(d) / "failed_attempts.jsonl").read_text(encoding="utf-8")
                    for bad in (SECRET, "tok_abc", "mykey", "otherkey"):
                        assert bad not in raw
                    assert _stories(d) == {}
            finally:
                server.stop()
        check("12_secret_redacted_in_raw_preview", t12_secret_redacted_in_raw_preview)

        def t13_kb_and_stage1_isolation_provider():
            before = _stage1_hashes()
            kb_before = kb.KnowledgeBase.from_seed().vocab
            server_ok = _MockServer(lambda conn, rec, srv: _send_content(conn, GOOD_CONTENT))
            server_bad = _MockServer(lambda conn, rec, srv: _send_status(conn, "500 Internal Server Error"))
            try:
                with tempfile.TemporaryDirectory() as d1, tempfile.TemporaryDirectory() as d2:
                    e1 = _make_engine(d1, _make_provider(server_ok))
                    r1 = e1.generate_story(SCENE, story_id="story_iso_ok")
                    e2 = _make_engine(d2, _make_provider(server_bad, retries=0))
                    r2 = e2.generate_story(SCENE, story_id="story_iso_bad")
                    assert r1["ok"] and not r2["ok"]
                    for p in (Path(d1), Path(d2)):
                        for name in ("progress.json", "practice_log.jsonl"):
                            assert not (p / name).exists()
            finally:
                server_ok.stop()
                server_bad.stop()
            assert _stage1_hashes() == before
            assert kb.KnowledgeBase.from_seed().vocab == kb_before
        check("13_kb_and_stage1_isolation_provider", t13_kb_and_stage1_isolation_provider)

        def t14_config_error_before_network_no_failure_log():
            server = _MockServer(lambda conn, rec, srv: _send_content(conn, GOOD_CONTENT))
            try:
                with tempfile.TemporaryDirectory() as d:
                    provider = _make_provider(server, environ={})
                    engine = _make_engine(d, provider)
                    try:
                        engine.generate_story(SCENE, story_id="story_cfg")
                    except reading_llm.LLMConfigError as exc:
                        assert exc.error_code == "missing_api_key"
                    else:
                        raise AssertionError("expected LLMConfigError")
                    assert len(server.records) == 0
                    assert _stories(d) == {}
                    assert _failed(d) == []
                    assert reading_llm.get_generation_context() is None
            finally:
                server.stop()
        check("14_config_error_before_network_no_failure_log", t14_config_error_before_network_no_failure_log)

        def t15_provider_and_fake_same_result():
            server = _MockServer(lambda conn, rec, srv: _send_content(conn, GOOD_CONTENT))
            try:
                with tempfile.TemporaryDirectory() as d1, tempfile.TemporaryDirectory() as d2:
                    r_fake = eng.ReadingEngine(
                        kb.KnowledgeBase.from_seed(), reading.load_scene_glossary(), d1, eng.FakeLLM([GOOD])
                    ).generate_story(SCENE, story_id="story_cmp")
                    r_provider = _make_engine(d2, _make_provider(server)).generate_story(SCENE, story_id="story_cmp")
                    assert r_fake["ok"] and r_provider["ok"]
                    for field in ("story_id", "version", "scene_id", "title", "text", "word_count", "questions", "new_words"):
                        assert r_fake["story"][field] == r_provider["story"][field], field
                    assert r_fake["attempts"] == r_provider["attempts"] == 1
            finally:
                server.stop()
        check("15_provider_and_fake_same_result", t15_provider_and_fake_same_result)

        def t16_secret_echo_in_story_errors_redacted():
            secret_story = BAD_EMPEROR_STORY.replace(
                "The three men are good friends.",
                f"The {SECRET} is a good friend of the three men.",
            )
            content = json.dumps(_with_story(secret_story), ensure_ascii=False)
            server = _MockServer(lambda conn, rec, srv: _send_content(conn, content))
            try:
                with tempfile.TemporaryDirectory() as d:
                    provider = _make_provider(server)
                    engine = _make_engine(d, provider)
                    store = reading_pending.PendingWordStore(base_dir=d)
                    res = engine.generate_story(SCENE, story_id="story_echo", pending_store=store)
                    assert not res["ok"] and not res["published"]
                    assert len(server.records) == 3
                    raw = (Path(d) / "failed_attempts.jsonl").read_text(encoding="utf-8")
                    assert SECRET not in raw
                    assert SECRET not in json.dumps(res, ensure_ascii=False)
                    assert _stories(d) == {}
            finally:
                server.stop()
        check("16_secret_echo_in_story_errors_redacted", t16_secret_echo_in_story_errors_redacted)
    finally:
        if old_env is None:
            os.environ.pop(ENV_KEY, None)
        else:
            os.environ[ENV_KEY] = old_env

    print(f"\nD2-4-S3 RESULT: {len(results)}/16 PASSED")


if __name__ == "__main__":
    run()