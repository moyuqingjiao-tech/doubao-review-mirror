"""D2-5-4 阅读前端集成验收与冻结：串联全链路、多故事/多版本、多次答题、刷新/重启、异常路径与冻结哈希。"""
from __future__ import annotations

import hashlib
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import reading_server as rs
from acceptance_d2_2 import BAD_EMPEROR_STORY, GOOD_Q

HERE = Path(__file__).resolve().parent
FIXTURE = HERE / "reading_fake_fixture.json"
FROZEN_FILES = [
    "reading.py", "reading_engine.py", "reading_llm.py", "reading_pending.py",
    "reading_server.py", "reading_records.py",
    "frontend/index.html", "frontend/app.js", "frontend/styles.css",
    "frontend_submit_lock_test.mjs", "reading_fake_fixture.json",
    "kb.py", "training.py", "training_config.json", "training_meanings.json",
    "reading_config.json", "scene_glossary.json", "reading_stories.json",
    "reading_progress.json", "reading_pending_words.json",
    "samples_step2/progress.json", "samples_step2/practice_log.jsonl",
    "samples_step2/training_config.json",
    "acceptance_d2_1.py", "acceptance_d2_2.py", "acceptance_d2_3.py",
    "acceptance_d2_4_s1.py", "acceptance_d2_4_s2.py", "acceptance_d2_4_s3.py",
    "acceptance_d2_4.py", "acceptance_d2_5_2.py", "acceptance_d2_5_3.py",
    "acceptance_step2_phase1.py", "acceptance_step1.py", "test_kb.py",
]
results = []


def check(name, fn):
    fn()
    results.append(name)
    print("PASS " + name)


def _hash_file(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def _keys(obj) -> set[str]:
    out = set()
    if isinstance(obj, dict):
        for k, v in obj.items():
            out.add(str(k))
            out |= _keys(v)
    elif isinstance(obj, list):
        for v in obj:
            out |= _keys(v)
    return out


class Client:
    def __init__(self, port):
        self.base = f"http://127.0.0.1:{port}"

    def call(self, method, path, payload=None):
        data = None if payload is None else json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(self.base + path, data=data, method=method,
                                     headers={"Content-Type": "application/json"})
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


def _start(data_dir: Path, **kwargs):
    srv = rs.create_server(data_dir, **kwargs)
    thread = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
    thread.start()
    return srv, Client(srv.server_address[1])


def _stop(srv):
    srv.shutdown()
    srv.server_close()


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def _start_cli(data_dir: Path) -> tuple[subprocess.Popen, Client]:
    port = _free_port()
    proc = subprocess.Popen(
        [sys.executable, "reading_server.py", "--port", str(port),
         "--data-dir", str(data_dir), "--mode", "fake", "--fixture", str(FIXTURE)],
        cwd=str(HERE),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        env={**os.environ, "PYTHONUNBUFFERED": "1"},
    )
    client = Client(port)
    deadline = time.time() + 12
    last_err = None
    while time.time() < deadline:
        if proc.poll() is not None:
            raise AssertionError(f"CLI server exited early: {proc.returncode}")
        try:
            st, body = client.call("GET", "/api/reading/scenes")
            if st == 200 and body.get("ok") is True:
                return proc, client
        except Exception as exc:  # 等待端口就绪
            last_err = exc
            time.sleep(0.15)
    proc.terminate()
    raise AssertionError(f"CLI server did not become ready: {last_err}")


def _stop_cli(proc: subprocess.Popen):
    proc.terminate()
    try:
        proc.wait(timeout=6)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=3)


def _stored_questions(data_dir: Path, story_key: str):
    data = json.loads((data_dir / "reading_stories.json").read_text(encoding="utf-8"))
    return data["stories"][story_key]["questions"]


def _correct_answers(data_dir: Path, story_key: str):
    return [{"question_id": q["question_id"], "selected_option": q["correct_option"]}
            for q in _stored_questions(data_dir, story_key)]


def _mixed_answers(data_dir: Path, story_key: str):
    out = []
    for idx, q in enumerate(_stored_questions(data_dir, story_key)):
        if idx == 1:
            opt = next(o for o in q["options"] if o != q["correct_option"])
        else:
            opt = q["correct_option"]
        out.append({"question_id": q["question_id"], "selected_option": opt})
    return out


def _write_json(path: Path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _run_required_suite(cmd: list[str], markers: list[str], label: str):
    proc = subprocess.run(cmd, cwd=str(HERE), capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=240)
    out = (proc.stdout or "") + "\n" + (proc.stderr or "")
    assert proc.returncode == 0, f"{label} exit={proc.returncode}\n{out[-2500:]}"
    for marker in markers:
        assert marker in out, f"{label} missing marker {marker!r}\n{out[-2000:]}"
    return proc.returncode, out


def main():
    before = {rel: _hash_file(HERE / rel) for rel in FROZEN_FILES if (HERE / rel).exists()}

    def t01_required_suites():
        code, out = _run_required_suite(
            [sys.executable, "acceptance_d2_5_2.py"],
            ["D2-5-2 RESULT: 18/18 PASSED"], "D2-5-2")
        assert code == 0
        code, out = _run_required_suite(
            [sys.executable, "acceptance_d2_5_3.py"],
            ["D2-5-3 RESULT: 15/15 PASSED"], "D2-5-3")
        assert code == 0
        code, out = _run_required_suite(
            ["node", "frontend_submit_lock_test.mjs"],
            ["FRONTEND SUBMIT LOCK: 3/3 PASSED"], "frontend submit lock")
        assert code == 0
        code, out = _run_required_suite(
            [sys.executable, "acceptance_d2_4.py"],
            ["OFFLINE_STATIC: PASS", "OFFLINE_REGRESSION: PASS", "OFFLINE: PASS",
             "LIVE: SKIPPED", "D2-4-S4: OFFLINE PASS / LIVE PENDING"], "D2-4 offline")
        assert code == 0
    check("01_required_existing_suites_pass", t01_required_suites)

    with tempfile.TemporaryDirectory() as d:
        data_dir = Path(d)
        srv, cli = _start(data_dir, mode="fake", fixture_path=FIXTURE)
        ctx = {}
        try:
            def t02_multi_story_continuous_flow():
                stories = {}
                for scene in ("taoyuan_oath", "three_visits", "red_cliffs"):
                    st, gen = cli.call("POST", "/api/reading/generate", {"scene_id": scene})
                    assert st == 200 and gen["ok"] is True, gen
                    story = gen["story"]
                    key = gen["story_key"]
                    stories[scene] = (story, key)
                    aid = f"e2e-{scene}-v1"
                    st, sub = cli.call("POST", "/api/reading/answers", {
                        "attempt_id": aid, "story_id": story["story_id"],
                        "story_version": story["version"],
                        "answers": _correct_answers(data_dir, key),
                    })
                    assert st == 200 and sub["attempt"]["score"] == 3, sub
                    ctx[f"attempt:{scene}:v1"] = sub["attempt"]
                    ctx[f"aid:{scene}:v1"] = aid
                ctx["stories"] = stories
                st, hist = cli.call("GET", "/api/reading/history")
                assert st == 200 and len(hist["attempts"]) == 3
                attempts_on_disk = json.loads((data_dir / "reading_progress.json").read_text(encoding="utf-8"))["children"]["default"]["attempts"]
                assert len(attempts_on_disk) == 3
                stories_on_disk = json.loads((data_dir / "reading_stories.json").read_text(encoding="utf-8"))["stories"]
                for row in hist["attempts"]:
                    assert row["story_key"] in stories_on_disk
                    rec = attempts_on_disk[row["attempt_id"]]
                    assert rec["story_key"] == row["story_key"] and rec["score"] == 3
                    st, got = cli.call("GET", f"/api/reading/attempts/{row['attempt_id']}")
                    assert st == 200 and got["attempt"]["story_key"] == row["story_key"]
                    assert got["story"]["story_key"] == row["story_key"]
                    assert got["attempt"]["score"] == 3 and got["attempt"]["total"] == 3
                assert {r["scene_id"] for r in hist["attempts"]} == {"taoyuan_oath", "three_visits", "red_cliffs"}
            check("02_multi_story_continuous_generate_answer_history_consistency", t02_multi_story_continuous_flow)

            def t03_multi_version_and_reread_new_attempts():
                st, gen2 = cli.call("POST", "/api/reading/generate", {"scene_id": "taoyuan_oath"})
                assert st == 200 and gen2["story"]["version"] >= 2, gen2
                v2 = gen2["story"]
                key2 = gen2["story_key"]
                assert key2 == f"{v2['story_id']}#v{v2['version']}" and key2 != ctx["stories"]["taoyuan_oath"][1]
                aid_mixed = "e2e-taoyuan-v2-mixed"
                aid_full = "e2e-taoyuan-v2-full"
                st, sub_mixed = cli.call("POST", "/api/reading/answers", {
                    "attempt_id": aid_mixed, "story_id": v2["story_id"], "story_version": v2["version"],
                    "answers": _mixed_answers(data_dir, key2),
                })
                assert st == 200 and sub_mixed["attempt"]["score"] == 2 and sub_mixed["attempt"]["story_version"] == v2["version"]
                st, sub_full = cli.call("POST", "/api/reading/answers", {
                    "attempt_id": aid_full, "story_id": v2["story_id"], "story_version": v2["version"],
                    "answers": _correct_answers(data_dir, key2),
                })
                assert st == 200 and sub_full["attempt"]["score"] == 3 and sub_full["attempt"]["story_version"] == v2["version"]
                ctx["v2_story"] = v2
                ctx["v2_mixed_aid"] = aid_mixed
                ctx["v2_full_aid"] = aid_full
                # 旧 v1 记录不能被新版本覆盖或改绑
                st, old = cli.call("GET", f"/api/reading/attempts/{ctx['aid:taoyuan_oath:v1']}")
                assert st == 200 and old["attempt"] == ctx["attempt:taoyuan_oath:v1"]
                assert old["story"]["version"] == 1 and old["story"]["story_key"] == "story_taoyuan_oath#v1"
                st, new = cli.call("GET", f"/api/reading/attempts/{aid_full}")
                assert st == 200 and new["story"]["version"] == v2["version"]
                st, hist = cli.call("GET", "/api/reading/history")
                assert st == 200 and len(hist["attempts"]) == 5
                records = json.loads((data_dir / "reading_progress.json").read_text(encoding="utf-8"))["children"]["default"]["attempts"]
                assert set(records.keys()) == {
                    ctx["aid:taoyuan_oath:v1"], ctx["aid:three_visits:v1"], ctx["aid:red_cliffs:v1"],
                    aid_mixed, aid_full,
                }
                # 同一故事版本再答一次（模拟重新阅读）生成新记录，不覆盖旧记录
                aid_again = "e2e-taoyuan-v2-again"
                st, sub_again = cli.call("POST", "/api/reading/answers", {
                    "attempt_id": aid_again, "story_id": v2["story_id"], "story_version": v2["version"],
                    "answers": _correct_answers(data_dir, key2),
                })
                assert st == 200 and sub_again["attempt"]["attempt_id"] == aid_again
                st, hist2 = cli.call("GET", "/api/reading/history")
                assert st == 200 and len(hist2["attempts"]) == 6
                st, reread = cli.call("GET", f"/api/reading/attempts/{aid_again}")
                assert st == 200 and reread["story"]["version"] == v2["version"]
                st, old2 = cli.call("GET", f"/api/reading/attempts/{aid_mixed}")
                assert st == 200 and old2["attempt"]["score"] == 2
            check("03_multi_version_association_multiple_answers_reread_new_records", t03_multi_version_and_reread_new_attempts)

            def t07_secret_and_boundary_scan():
                st, hist = cli.call("GET", "/api/reading/history")
                assert st == 200
                target_aid = ctx["aid:taoyuan_oath:v1"]
                st, got = cli.call("GET", f"/api/reading/attempts/{target_aid}")
                assert st == 200
                for payload in (hist, got["attempt"], got["story"]):
                    keys = _keys(payload)
                    for forbidden in ("api_key", "Authorization", "raw_response", "failure_record",
                                      "llm_response", "llm_config", "check_report", "attempt_records"):
                        assert forbidden not in keys
                    text = json.dumps(payload, ensure_ascii=False)
                    assert "Bearer " not in text and "sk-" not in text
                assert "correct_option" not in _keys(got["story"]) and "evidence" not in _keys(got["story"])
                assert "correct_option" in _keys(got["attempt"]["results"])
                raw_progress = (data_dir / "reading_progress.json").read_text(encoding="utf-8")
                for forbidden in ("api_key", "Authorization", "Bearer", "raw_response", "failure_record", "llm_response"):
                    assert forbidden not in raw_progress
                # 历史列表仍不含答案/依据
                text_hist = json.dumps(hist, ensure_ascii=False)
                assert "correct_option" not in text_hist and "evidence" not in text_hist
            check("07_secrets_public_view_and_history_summary_boundaries", t07_secret_and_boundary_scan)
        finally:
            _stop(srv)

    def t04_cli_start_stop_restart_persistence():
        with tempfile.TemporaryDirectory() as d:
            dd = Path(d)
            proc, c = _start_cli(dd)
            try:
                st, gen = c.call("POST", "/api/reading/generate", {"scene_id": "taoyuan_oath"})
                assert st == 200
                story = gen["story"]
                key = gen["story_key"]
                answers = _correct_answers(dd, key)
                req = {"attempt_id": "cli-attempt-0001", "story_id": story["story_id"],
                       "story_version": story["version"], "answers": answers}
                st, sub = c.call("POST", "/api/reading/answers", req)
                assert st == 200 and sub["attempt"]["score"] == 3
                original = sub["attempt"]
            finally:
                _stop_cli(proc)
            # 真正的本地服务进程关闭后重新启动，检查磁盘历史、结果重开与幂等
            proc2, c2 = _start_cli(dd)
            try:
                st, hist = c2.call("GET", "/api/reading/history")
                assert st == 200 and len(hist["attempts"]) == 1 and hist["attempts"][0]["attempt_id"] == "cli-attempt-0001"
                st, got = c2.call("GET", "/api/reading/attempts/cli-attempt-0001")
                assert st == 200 and got["attempt"] == original and got["story"]["version"] == story["version"]
                st, replay = c2.call("POST", "/api/reading/answers", req)
                assert st == 200 and replay["attempt"] == original
                bad_req = dict(req, answers=_mixed_answers(dd, key))
                st, conflict = c2.call("POST", "/api/reading/answers", bad_req)
                assert st == 409 and conflict["error"]["code"] == "attempt_conflict"
                prog = json.loads((dd / "reading_progress.json").read_text(encoding="utf-8"))
                assert len(prog["children"]["default"]["attempts"]) == 1
            finally:
                _stop_cli(proc2)
            assert not [p.name for p in dd.iterdir() if ".tmp" in p.name]
    check("04_cli_process_start_stop_restart_history_and_idempotency", t04_cli_start_stop_restart_persistence)

    def t05_failures_do_not_create_bogus_success_records():
        with tempfile.TemporaryDirectory() as d:
            dd = Path(d)
            bad_fixture = dd / "bad_fixture.json"
            _write_json(bad_fixture, {
                "schema_version": 1,
                "scenes": {"taoyuan_oath": {"draft_text": BAD_EMPEROR_STORY, "questions": GOOD_Q}},
            })
            dd_bad = dd / "bad_data"
            dd_bad.mkdir()
            s_bad, c_bad = _start(dd_bad, mode="fake", fixture_path=bad_fixture)
            try:
                st, gen = c_bad.call("POST", "/api/reading/generate", {"scene_id": "taoyuan_oath"})
                assert st == 422 and gen["error"]["code"] == "generation_rejected"
                st, hist = c_bad.call("GET", "/api/reading/history")
                assert st == 200 and hist["attempts"] == []
                st, stories = c_bad.call("GET", "/api/reading/stories")
                assert st == 200 and stories["stories"] == []
                assert not (dd_bad / "reading_progress.json").exists()
                if (dd_bad / "reading_stories.json").exists():
                    assert json.loads((dd_bad / "reading_stories.json").read_text(encoding="utf-8")).get("stories", {}) == {}
            finally:
                _stop(s_bad)

            dd_ok = dd / "ok_data"
            dd_ok.mkdir()
            s_ok, c_ok = _start(dd_ok, mode="fake", fixture_path=FIXTURE)
            try:
                st, gen = c_ok.call("POST", "/api/reading/generate", {"scene_id": "taoyuan_oath"})
                assert st == 200
                story = gen["story"]
                answers = _correct_answers(dd_ok, gen["story_key"])
                # 非法答案（缺题）不得生成成功记录
                st, bad = c_ok.call("POST", "/api/reading/answers", {
                    "attempt_id": "fail-answer-0001", "story_id": story["story_id"],
                    "story_version": story["version"], "answers": answers[:2],
                })
                assert st == 400 and bad["error"]["code"] == "invalid_answers"
                # 故事不存在不得生成成功记录
                st, bad2 = c_ok.call("POST", "/api/reading/answers", {
                    "attempt_id": "fail-answer-0002", "story_id": "story_missing",
                    "story_version": 1, "answers": answers,
                })
                assert st == 404 and bad2["error"]["code"] == "story_not_found"
                st, hist = c_ok.call("GET", "/api/reading/history")
                assert st == 200 and hist["attempts"] == []
                assert not (dd_ok / "reading_progress.json").exists()
                st, stories = c_ok.call("GET", "/api/reading/stories")
                assert st == 200 and len(stories["stories"]) == 1
            finally:
                _stop(s_ok)
    check("05_generation_and_answer_failures_do_not_create_success_records", t05_failures_do_not_create_bogus_success_records)

    def t06_progress_corruption_and_missing_story_consistency():
        with tempfile.TemporaryDirectory() as d:
            dd = Path(d)
            s, c = _start(dd, mode="fake", fixture_path=FIXTURE)
            try:
                st, gen = c.call("POST", "/api/reading/generate", {"scene_id": "red_cliffs"})
                assert st == 200
                story = gen["story"]
                st, sub = c.call("POST", "/api/reading/answers", {
                    "attempt_id": "corrupt-e2e-0001", "story_id": story["story_id"],
                    "story_version": story["version"], "answers": _correct_answers(dd, gen["story_key"]),
                })
                assert st == 200
                original = sub["attempt"]
                # 1) progress 损坏：读写拒绝且不覆盖，故事文件仍完好
                pp = dd / "reading_progress.json"
                corrupt = b"{broken progress json"
                pp.write_bytes(corrupt)
                for method, path, payload in (
                    ("GET", "/api/reading/history", None),
                    ("GET", "/api/reading/attempts/corrupt-e2e-0001", None),
                    ("POST", "/api/reading/answers", {
                        "attempt_id": "corrupt-e2e-0002", "story_id": story["story_id"],
                        "story_version": story["version"], "answers": _correct_answers(dd, gen["story_key"]),
                    }),
                ):
                    st, body = c.call(method, path, payload)
                    assert st == 500 and body["error"]["code"] == "records_corrupt", (method, path, st, body)
                assert pp.read_bytes() == corrupt
                stories = json.loads((dd / "reading_stories.json").read_text(encoding="utf-8"))
                assert gen["story_key"] in stories["stories"]
                # 2) 恢复合法 progress 后删除故事版本：记录重开明确失败，历史仍保留，不伪造结果
                _write_json(pp, {"schema_version": 1, "children": {"default": {"attempts": {
                    "corrupt-e2e-0001": {
                        "attempt_id": "corrupt-e2e-0001", "child_id": "default",
                        "story_key": gen["story_key"], "story_id": story["story_id"],
                        "story_version": story["version"], "scene_id": story["scene_id"],
                        "story_title": story["story_title"] if "story_title" in story else story["title"],
                        "answers": original["answers"],
                        "results": [{k: r[k] for k in ("question_id", "selected_option", "correct_option", "is_correct", "evidence")}
                                    for r in original["results"]],
                        "score": 3, "total": 3,
                        "submitted_at": original["submitted_at"], "source": "reading_front",
                    }
                }}}})
                stories["stories"].pop(gen["story_key"], None)
                _write_json(dd / "reading_stories.json", stories)
                st, missing = c.call("GET", "/api/reading/attempts/corrupt-e2e-0001")
                assert st == 404 and missing["error"]["code"] == "story_not_found" and "attempt" not in missing
                st, hist = c.call("GET", "/api/reading/history")
                assert st == 200 and len(hist["attempts"]) == 1
                assert not [p.name for p in dd.iterdir() if ".tmp" in p.name]
            finally:
                _stop(s)
    check("06_progress_corruption_and_missing_story_no_fabricated_result", t06_progress_corruption_and_missing_story_consistency)

    def t08_frozen_hashes_unchanged():
        after = {rel: _hash_file(HERE / rel) for rel in FROZEN_FILES if (HERE / rel).exists()}
        assert before == after
    check("08_frozen_baseline_and_stage1_hashes_unchanged", t08_frozen_hashes_unchanged)

    print(f"\nD2-5-4 RESULT: {len(results)}/8 PASSED")


if __name__ == "__main__":
    main()