"""D2-5-2 专项验收：阅读最小前端本地服务 + 静态页面 + FakeLLM 全链路 + 安全边界（不联网）。"""
from __future__ import annotations

import hashlib
import http.client
import json
import socket
import subprocess
import tempfile
import threading
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import kb
import reading
import reading_engine as eng
import reading_server as rs
from acceptance_d2_2 import GOOD_STORY

HERE = Path(__file__).resolve().parent
FIXTURE = HERE / "reading_fake_fixture.json"
FROZEN_FILES = [
    "reading.py", "reading_engine.py", "reading_llm.py", "reading_pending.py",
    "kb.py", "training.py", "training_config.json", "training_meanings.json",
    "reading_config.json", "scene_glossary.json", "reading_stories.json",
    "reading_progress.json", "reading_pending_words.json",
    "samples_step2/progress.json", "samples_step2/practice_log.jsonl",
    "samples_step2/training_config.json",
    "acceptance_d2_1.py", "acceptance_d2_2.py", "acceptance_d2_3.py",
    "acceptance_d2_4_s1.py", "acceptance_d2_4_s2.py", "acceptance_d2_4_s3.py",
    "acceptance_d2_4.py", "acceptance_step2_phase1.py", "acceptance_step1.py", "test_kb.py",
]

results = []


def check(name, fn):
    fn()
    results.append(name)
    print("PASS " + name)


def _hash_file(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def _story_has_hidden_keys(payload) -> bool:
    text = json.dumps(payload, ensure_ascii=False)
    return any(k in text for k in ("correct_option", "evidence", "check_report", "attempt_records", "api_key", "Authorization", "Bearer"))


def _recursive_keys(obj) -> set[str]:
    keys = set()
    if isinstance(obj, dict):
        for k, v in obj.items():
            keys.add(str(k))
            keys |= _recursive_keys(v)
    elif isinstance(obj, list):
        for v in obj:
            keys |= _recursive_keys(v)
    return keys


class Client:
    def __init__(self, port):
        self.base = f"http://127.0.0.1:{port}"

    def call(self, method, path, payload=None, raw_body=None, headers=None):
        if raw_body is not None:
            data = raw_body
        elif payload is not None:
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        else:
            data = None
        req = urllib.request.Request(self.base + path, data=data, method=method, headers={"Content-Type": "application/json", **(headers or {})})
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                raw = resp.read().decode("utf-8")
                try:
                    body = json.loads(raw)
                except json.JSONDecodeError:
                    body = raw
                return resp.status, body
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8")
            try:
                body = json.loads(raw)
            except json.JSONDecodeError:
                body = raw
            return exc.code, body

    def get_text(self, path):
        req = urllib.request.Request(self.base + path, method="GET")
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                return resp.status, resp.read().decode("utf-8")
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read().decode("utf-8", errors="replace")


def _start(data_dir, **kwargs):
    srv = rs.create_server(data_dir, **kwargs)
    thread = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
    thread.start()
    return srv, Client(srv.server_address[1])


def _stop(srv):
    srv.shutdown()
    srv.server_close()


def _write_stories(data_dir: Path, data: dict):
    (data_dir / "reading_stories.json").write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def main():
    before = {rel: _hash_file(HERE / rel) for rel in FROZEN_FILES if (HERE / rel).exists()}

    with tempfile.TemporaryDirectory() as d:
        data_dir = Path(d)
        srv, cli = _start(data_dir, mode="fake", fixture_path=FIXTURE)
        try:
            def t01_bind_and_static():
                assert srv.server_address[0] == "127.0.0.1"
                assert rs.HOST == "127.0.0.1"
                st, html = cli.get_text("/")
                assert st == 200 and "三国小书房" in html and "/app.js" in html
                st, css = cli.get_text("/styles.css")
                assert st == 200 and ".scene-grid" in css
                st, js = cli.get_text("/app.js")
                assert st == 200 and "/api/reading" in js
                assert "escapeHtml" in js and "if (state.loading) return;" in js
                # 路径穿越与直接访问数据文件必须失败
                for bad in ("/../reading_stories.json", "/%2e%2e/reading_stories.json",
                            "/..%2freading_stories.json", "/reading_stories.json", "/..%5creading_stories.json"):
                    st, body = cli.get_text(bad)
                    assert st in (400, 404), (bad, st)
                    assert "story_id" not in body and "stories" not in body
            check("01_bind_localhost_static_and_traversal_blocked", t01_bind_and_static)

            def t02_scenes():
                st, body = cli.call("GET", "/api/reading/scenes")
                assert st == 200 and body["ok"] is True and body["mode"] == "fake"
                assert [s["scene_id"] for s in body["scenes"]] == ["taoyuan_oath", "three_visits", "red_cliffs"]
                assert body["scenes"][0]["title_zh"] == "桃园结义"
                assert body["scenes"][0]["characters"][0]["zh"] == "刘备"
                assert not _story_has_hidden_keys(body)
            check("02_scenes_and_mode", t02_scenes)

            def t03_empty_stories():
                st, body = cli.call("GET", "/api/reading/stories")
                assert st == 200 and body["ok"] is True and body["stories"] == []
            check("03_empty_story_list", t03_empty_stories)

            def t04_generate_taoyuan_and_public_view():
                st, body = cli.call("POST", "/api/reading/generate", {"scene_id": "taoyuan_oath"})
                assert st == 200 and body["ok"] is True and body["mode"] == "fake"
                assert body["story_key"] == "story_taoyuan_oath#v1" and body["attempts"] == 1
                story = body["story"]
                assert story["story_id"] == "story_taoyuan_oath" and story["version"] == 1
                assert story["text"] == GOOD_STORY and 50 <= story["word_count"] <= 100
                assert len(story["questions"]) == 3
                assert all(len(q["options"]) == 3 for q in story["questions"])
                assert all(set(q.keys()) == {"question_id", "question", "options"} for q in story["questions"])
                assert all(set(w.keys()) == {"word", "meaning", "count"} for w in story["new_words"])
                assert not _story_has_hidden_keys(body)
                keys = _recursive_keys(body)
                assert "correct_option" not in keys and "evidence" not in keys and "check_report" not in keys
                st2, listing = cli.call("GET", "/api/reading/stories")
                assert st2 == 200 and len(listing["stories"]) == 1
                assert listing["stories"][0]["story_key"] == "story_taoyuan_oath#v1"
                st3, got = cli.call("GET", "/api/reading/stories/story_taoyuan_oath")
                assert st3 == 200 and got["story"]["version"] == 1
                assert "correct_option" not in _recursive_keys(got) and "evidence" not in _recursive_keys(got)
                on_disk = json.loads((data_dir / "reading_stories.json").read_text(encoding="utf-8"))
                assert "story_taoyuan_oath#v1" in on_disk["stories"]
            check("04_generate_taoyuan_public_view_hides_answers", t04_generate_taoyuan_and_public_view)

            def t05_generate_all_three_scenes():
                for scene in ("three_visits", "red_cliffs"):
                    st, body = cli.call("POST", "/api/reading/generate", {"scene_id": scene})
                    assert st == 200 and body["ok"] is True, body
                    assert body["story"]["scene_id"] == scene
                    assert len(body["story"]["questions"]) == 3
                st, listing = cli.call("GET", "/api/reading/stories")
                assert st == 200 and {s["scene_id"] for s in listing["stories"]} == {"taoyuan_oath", "three_visits", "red_cliffs"}
            check("05_generate_all_three_scenes", t05_generate_all_three_scenes)

            def t06_invalid_requests_and_body_limit():
                st, body = cli.call("POST", "/api/reading/generate", {"scene_id": "not_a_scene"})
                assert st == 400 and body["error"]["code"] == "invalid_scene"
                st, body = cli.call("POST", "/api/reading/generate", {"scene_id": "taoyuan_oath", "extra": 1})
                assert st == 400 and body["error"]["code"] == "invalid_request"
                st, body = cli.call("POST", "/api/reading/generate", raw_body=b"{bad json")
                assert st == 400 and body["error"]["code"] == "invalid_json"
                st, body = cli.call("GET", "/api/reading/unknown")
                assert st == 404 and body["error"]["code"] == "not_found"
                # 超大请求体：只发头部即应返回 413（服务端在读取正文前拒绝）
                s = socket.create_connection(("127.0.0.1", srv.server_address[1]), timeout=5)
                try:
                    s.sendall(b"POST /api/reading/generate HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Type: application/json\r\nContent-Length: 999999\r\nConnection: close\r\n\r\n")
                    resp = s.recv(4096).decode("utf-8", errors="replace")
                finally:
                    s.close()
                assert "413" in resp.splitlines()[0]
            check("06_invalid_scene_extra_json_and_body_limit", t06_invalid_requests_and_body_limit)

            # 读取已发布真实答案供测试构造请求
            stored = json.loads((data_dir / "reading_stories.json").read_text(encoding="utf-8"))["stories"]
            taoyuan = stored["story_taoyuan_oath#v1"]
            correct_answers = [{"question_id": q["question_id"], "selected_option": q["correct_option"]} for q in taoyuan["questions"]]
            wrong_answers = []
            for q in taoyuan["questions"]:
                wrong_opt = next(o for o in q["options"] if o != q["correct_option"])
                wrong_answers.append({"question_id": q["question_id"], "selected_option": wrong_opt})
            mixed_answers = [correct_answers[0], wrong_answers[1], correct_answers[2]]

            def t07_submit_answers_server_grading():
                st, body = cli.call("POST", "/api/reading/answers", {
                    "attempt_id": "11111111-1111-4111-8111-111111111111",
                    "story_id": "story_taoyuan_oath", "story_version": 1, "answers": correct_answers,
                })
                assert st == 200 and body["ok"] is True
                att = body["attempt"]
                assert att["score"] == 3 and att["total"] == 3
                assert att["attempt_id"] == "11111111-1111-4111-8111-111111111111"
                assert len(att["results"]) == 3
                assert all(r["is_correct"] is True and r["correct_option"] and r["evidence"] for r in att["results"])
                st2, body2 = cli.call("POST", "/api/reading/answers", {
                    "attempt_id": "22222222-2222-4222-8222-222222222222",
                    "story_id": "story_taoyuan_oath", "story_version": 1, "answers": mixed_answers,
                })
                assert st2 == 200 and body2["attempt"]["score"] == 2
                assert [r["is_correct"] for r in body2["attempt"]["results"]] == [True, False, True]
                # 不信任客户端传入分数/正确答案：多余字段直接拒绝
                st3, body3 = cli.call("POST", "/api/reading/answers", {
                    "attempt_id": "33333333-3333-4333-8333-333333333333",
                    "story_id": "story_taoyuan_oath", "story_version": 1, "answers": correct_answers, "score": 0,
                })
                assert st3 == 400 and body3["error"]["code"] == "invalid_request"
                bad_item = [dict(x) for x in correct_answers]
                bad_item[0]["correct_option"] = "In a garden"
                st4, body4 = cli.call("POST", "/api/reading/answers", {
                    "attempt_id": "44444444-4444-4444-8444-444444444444",
                    "story_id": "story_taoyuan_oath", "story_version": 1, "answers": bad_item,
                })
                assert st4 == 400 and body4["error"]["code"] == "invalid_answers"
            check("07_answers_server_side_grading_and_no_client_trust", t07_submit_answers_server_grading)

            def t08_invalid_answers():
                base_req = {"attempt_id": "55555555-5555-4555-8555-555555555555",
                            "story_id": "story_taoyuan_oath", "story_version": 1}
                cases = [
                    [correct_answers[0], correct_answers[1]],  # 缺题
                    [correct_answers[0], correct_answers[0], correct_answers[2]],  # 重复题
                    [{"question_id": "q1", "selected_option": "Not an option"}, correct_answers[1], correct_answers[2]],
                    [{"question_id": "q9", "selected_option": "In a garden"}, correct_answers[1], correct_answers[2]],
                    "not-a-list",
                ]
                for idx, ans in enumerate(cases):
                    st, body = cli.call("POST", "/api/reading/answers", {**base_req, "attempt_id": f"6666666{idx}-6666-4666-8666-666666666666", "answers": ans})
                    assert st == 400 and body["error"]["code"] == "invalid_answers", (idx, st, body)
                st, body = cli.call("POST", "/api/reading/answers", {**base_req, "attempt_id": "77777777-7777-4777-8777-777777777777", "story_id": "story_missing", "answers": correct_answers})
                assert st == 404 and body["error"]["code"] == "story_not_found"
                st, body = cli.call("POST", "/api/reading/answers", {**base_req, "attempt_id": "88888888-8888-4888-8888-888888888888", "story_version": 99, "answers": correct_answers})
                assert st == 404 and body["error"]["code"] == "story_not_found"
                st, body = cli.call("POST", "/api/reading/answers", {"story_id": "story_taoyuan_oath", "story_version": 1, "answers": correct_answers})
                assert st == 400 and body["error"]["code"] == "invalid_attempt_id"
                st, body = cli.call("POST", "/api/reading/answers", {**base_req, "attempt_id": "short", "answers": correct_answers})
                assert st == 400 and body["error"]["code"] == "invalid_attempt_id"
            check("08_invalid_answers_rejected", t08_invalid_answers)

            def t09_idempotency_and_conflict():
                req = {
                    "attempt_id": "99999999-9999-4999-8999-999999999999",
                    "story_id": "story_taoyuan_oath", "story_version": 1, "answers": mixed_answers,
                }
                st1, body1 = cli.call("POST", "/api/reading/answers", req)
                st2, body2 = cli.call("POST", "/api/reading/answers", req)
                assert st1 == 200 and st2 == 200 and body1["attempt"] == body2["attempt"]
                # 相同 attempt_id 不同内容必须拒绝，不能覆盖旧记录
                st3, body3 = cli.call("POST", "/api/reading/answers", {**req, "answers": correct_answers})
                assert st3 == 409 and body3["error"]["code"] == "attempt_conflict"
                st4, body4 = cli.call("POST", "/api/reading/answers", req)
                assert st4 == 200 and body4["attempt"] == body1["attempt"]
                # D2-5-3 起提交成功即持久化；同一 attempt_id 只保留一条记录，冲突不覆盖
                progress = json.loads((data_dir / "reading_progress.json").read_text(encoding="utf-8"))
                attempts = progress["children"]["default"]["attempts"]
                assert len([k for k in attempts if k == "99999999-9999-4999-8999-999999999999"]) == 1
                assert attempts["99999999-9999-4999-8999-999999999999"]["score"] == 2
            check("09_attempt_id_idempotency_conflict_and_persistence", t09_idempotency_and_conflict)

            def t10_numeric_latest_version():
                data = json.loads((data_dir / "reading_stories.json").read_text(encoding="utf-8"))
                base_story = data["stories"]["story_taoyuan_oath#v1"]
                for ver in (2, 10):
                    s = json.loads(json.dumps(base_story, ensure_ascii=False))
                    s["version"] = ver
                    data["stories"][f"story_taoyuan_oath#v{ver}"] = s
                _write_stories(data_dir, data)
                st, listing = cli.call("GET", "/api/reading/stories")
                assert st == 200
                row = next(x for x in listing["stories"] if x["story_id"] == "story_taoyuan_oath")
                assert row["version"] == 10 and row["story_key"] == "story_taoyuan_oath#v10"
                st, latest = cli.call("GET", "/api/reading/stories/story_taoyuan_oath")
                assert st == 200 and latest["story"]["version"] == 10
                st, v2 = cli.call("GET", "/api/reading/stories/story_taoyuan_oath?version=2")
                assert st == 200 and v2["story"]["version"] == 2
                st, bad = cli.call("GET", "/api/reading/stories/story_taoyuan_oath?version=abc")
                assert st == 400 and bad["error"]["code"] == "invalid_request"
            check("10_numeric_latest_version_selection", t10_numeric_latest_version)

            def t11_concurrent_generate_no_corruption():
                before_count = len(json.loads((data_dir / "reading_stories.json").read_text(encoding="utf-8"))["stories"])
                def call_gen(_):
                    return cli.call("POST", "/api/reading/generate", {"scene_id": "three_visits"})
                with ThreadPoolExecutor(max_workers=2) as pool:
                    outs = list(pool.map(call_gen, range(2)))
                assert all(st == 200 and body["ok"] is True for st, body in outs), outs
                saved = json.loads((data_dir / "reading_stories.json").read_text(encoding="utf-8"))
                assert len(saved["stories"]) == before_count + 2
                keys = [k for k in saved["stories"] if k.startswith("story_three_visits#v")]
                assert len(keys) == len(set(keys)) >= 3
                for k in keys:
                    s = saved["stories"][k]
                    reading.validate_story_structure(s)
                    assert k == f"story_three_visits#v{s['version']}"
                # 前端有 loading 防重入与按钮禁用逻辑
                js = (HERE / "frontend" / "app.js").read_text(encoding="utf-8")
                assert "if (state.loading) return;" in js and '${state.loading ? "disabled" : ""}' in js
            check("11_concurrent_generate_safe_and_frontend_guard", t11_concurrent_generate_no_corruption)

            def t12_progress_persisted_but_no_stage1_writes():
                names = {p.name for p in data_dir.iterdir()}
                assert "reading_progress.json" in names
                progress = json.loads((data_dir / "reading_progress.json").read_text(encoding="utf-8"))
                assert progress["schema_version"] == 1 and isinstance(progress["children"]["default"]["attempts"], dict)
                assert "progress.json" not in names and "practice_log.jsonl" not in names
            check("12_progress_persisted_but_no_stage1_writes", t12_progress_persisted_but_no_stage1_writes)
        finally:
            _stop(srv)

    # live 模式：服务正常启动展示页面，但生成请求缺配置/密钥返回 503，绝不回退 fake
    with tempfile.TemporaryDirectory() as d:
        live_dir = Path(d)
        srv, cli = _start(
            live_dir, mode="live", llm_config_path=live_dir / "missing_config.json"
        )
        try:
            def t13_live_missing_config_no_fallback():
                assert srv.mode == "live"
                st, scenes = cli.call("GET", "/api/reading/scenes")
                assert st == 200 and scenes["mode"] == "live" and len(scenes["scenes"]) == 3
                st, html = cli.get_text("/")
                assert st == 200 and "三国小书房" in html  # 页面正常可打开
                st, body = cli.call("POST", "/api/reading/generate", {"scene_id": "taoyuan_oath"})
                assert st == 503 and body["ok"] is False and body["error"]["code"] == "llm_not_configured"
                assert not (live_dir / "reading_stories.json").exists()
                st, listing = cli.call("GET", "/api/reading/stories")
                assert st == 200 and listing["stories"] == []
                # 写入启用配置但环境变量无密钥：仍返回 503
                cfg = {
                    "schema_version": 1, "enabled": True, "provider": "openai_compatible",
                    "model": "mock", "api_url": "https://example.invalid/v1/chat/completions",
                    "api_key_env": "READING_LLM_ACCEPTANCE_5_2_NO_SUCH_KEY",
                    "timeout_seconds": 5, "total_timeout_seconds": 10, "max_transport_retries": 0,
                    "temperature": 0.2, "max_output_tokens": 500,
                }
                (live_dir / "reading_config.json").write_text(json.dumps({"schema_version": 1, "story_min_words": 50, "story_max_words": 100, "questions_per_story": 3, "options_per_question": 3, "max_rewrites": 2, "max_attempts": 3, "timezone": "Asia/Shanghai"}), encoding="utf-8")
                cfg_path = live_dir / "test_live_config.json"
                cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
                # 重启一个指向该配置的 live server（模拟用户配置好文件但没设密钥）
                srv2, cli2 = _start(live_dir, mode="live", llm_config_path=cfg_path)
                try:
                    st, body = cli2.call("POST", "/api/reading/generate", {"scene_id": "taoyuan_oath"})
                    assert st == 503 and body["error"]["code"] == "llm_not_configured"
                    assert not (live_dir / "reading_stories.json").exists()
                finally:
                    _stop(srv2)
            check("13_live_missing_config_or_key_503_no_fake_fallback", t13_live_missing_config_no_fallback)
        finally:
            _stop(srv)

    def t14_fake_bad_fixture_generation_rejected():
        from acceptance_d2_2 import BAD_EMPEROR_STORY, GOOD_Q
        with tempfile.TemporaryDirectory() as d:
            tmp = Path(d)
            fixture = tmp / "bad_fixture.json"
            fixture.write_text(json.dumps({
                "schema_version": 1,
                "scenes": {"taoyuan_oath": {"draft_text": BAD_EMPEROR_STORY, "questions": GOOD_Q}},
            }, ensure_ascii=False), encoding="utf-8")
            data_dir = tmp / "data"
            data_dir.mkdir()
            srv, cli = _start(data_dir, mode="fake", fixture_path=fixture)
            try:
                st, body = cli.call("POST", "/api/reading/generate", {"scene_id": "taoyuan_oath"})
                assert st == 422 and body["ok"] is False and body["error"]["code"] == "generation_rejected"
                assert "story" not in body and "attempt_records" not in body and "failure_record" not in body
                assert "correct_option" not in _recursive_keys(body) and "evidence" not in _recursive_keys(body)
                stories_path = data_dir / "reading_stories.json"
                if stories_path.exists():
                    assert json.loads(stories_path.read_text(encoding="utf-8")).get("stories") == {}
                failed = data_dir / "failed_attempts.jsonl"
                assert failed.exists() and failed.read_text(encoding="utf-8").strip()
                st2, listing = cli.call("GET", "/api/reading/stories")
                assert st2 == 200 and listing["stories"] == []
                assert not (data_dir / "reading_progress.json").exists()
            finally:
                _stop(srv)
    check("14_fake_generation_failure_422_no_partial_story", t14_fake_bad_fixture_generation_rejected)

    def t15_failure_classification():
        assert rs._classify_failure([{"errors": [{"kind": "llm_transport", "error_code": "deadline_exceeded"}]}]).status == 502
        assert rs._classify_failure([{"errors": [{"kind": "llm_request", "status_code": 401}]}]).status == 502
        assert rs._classify_failure([{"errors": [{"kind": "unknown_words"}]}]).status == 422
        assert rs._classify_failure([{"errors": [{"error_code": "missing_api_key"}]}]).status == 503
    check("15_failure_classification_status_mapping", t15_failure_classification)

    def t16_corrupt_story_file_refused_without_overwrite():
        with tempfile.TemporaryDirectory() as d:
            data_dir = Path(d)
            story_path = data_dir / "reading_stories.json"
            corrupt = b"{not valid json"
            story_path.write_bytes(corrupt)
            srv, cli = _start(data_dir, mode="fake", fixture_path=FIXTURE)
            try:
                st, body = cli.call("GET", "/api/reading/stories")
                assert st == 500 and body["error"]["code"] == "internal_error"
                st2, body2 = cli.call("POST", "/api/reading/generate", {"scene_id": "taoyuan_oath"})
                assert st2 == 500 and body2["error"]["code"] == "internal_error"
                assert story_path.read_bytes() == corrupt
                assert not (data_dir / "reading_progress.json").exists()
            finally:
                _stop(srv)
    check("16_corrupt_story_json_rejected_without_overwrite", t16_corrupt_story_file_refused_without_overwrite)

    def t17_frontend_submit_lock_behavior():
        js_text = (HERE / "frontend" / "app.js").read_text(encoding="utf-8")
        assert 'if (state.submitting || !state.story) return;' in js_text
        assert '${state.submitting ? "disabled" : ""}' in js_text
        assert 'if (state.submitting) return;' in js_text
        p = subprocess.run(
            ["node", "frontend_submit_lock_test.mjs"],
            cwd=str(HERE),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=60,
        )
        assert p.returncode == 0, (p.stdout or "") + "\n" + (p.stderr or "")
        assert "FRONTEND SUBMIT LOCK: 3/3 PASSED" in (p.stdout or "")
    check("17_frontend_submit_lock_disabled_and_guard", t17_frontend_submit_lock_behavior)

    def t18_frozen_and_stage1_unchanged():
        after = {rel: _hash_file(HERE / rel) for rel in FROZEN_FILES if (HERE / rel).exists()}
        assert before == after
    check("18_frozen_files_and_stage1_hashes_unchanged", t18_frozen_and_stage1_unchanged)

    print(f"\nD2-5-2 RESULT: {len(results)}/18 PASSED")


if __name__ == "__main__":
    main()