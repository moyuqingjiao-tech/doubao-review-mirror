"""D2-5-3 专项验收：答题记录持久化、历史列表、结果重开、重启幂等、损坏保护、并发安全。"""
from __future__ import annotations

import hashlib
import json
import tempfile
import threading
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import reading_records as rr
import reading_server as rs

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
    "acceptance_d2_4.py", "acceptance_d2_5_2.py", "acceptance_step2_phase1.py",
    "acceptance_step1.py", "test_kb.py",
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


def _write_json(path: Path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _stored_questions(data_dir: Path, story: dict):
    key = story.get("story_key") or f"{story['story_id']}#v{story['version']}"
    data = json.loads((data_dir / "reading_stories.json").read_text(encoding="utf-8"))
    return data["stories"][key]["questions"]


def _correct_answers_for(data_dir: Path, story: dict):
    return [{"question_id": q["question_id"], "selected_option": q["correct_option"]}
            for q in _stored_questions(data_dir, story)]


def _wrong_answers_for(data_dir: Path, story: dict):
    out = []
    for q in _stored_questions(data_dir, story):
        wrong = next(o for o in q["options"] if o != q["correct_option"])
        out.append({"question_id": q["question_id"], "selected_option": wrong})
    return out


def _submitted(attempt: dict) -> dict:
    return {
        "attempt_id": attempt["attempt_id"],
        "child_id": attempt["child_id"],
        "story_key": attempt["story_key"],
        "story_id": attempt["story_id"],
        "story_version": attempt["story_version"],
        "scene_id": attempt["scene_id"],
        "story_title": attempt["story_title"],
        "answers": attempt["answers"],
        "results": [
            {k: r[k] for k in ("question_id", "selected_option", "correct_option", "is_correct", "evidence")}
            for r in attempt["results"]
        ],
        "score": attempt["score"],
        "total": attempt["total"],
        "submitted_at": attempt["submitted_at"],
        "source": "reading_front",
    }


def main():
    before = {rel: _hash_file(HERE / rel) for rel in FROZEN_FILES if (HERE / rel).exists()}

    with tempfile.TemporaryDirectory() as d:
        data_dir = Path(d)
        srv, cli = _start(data_dir, mode="fake", fixture_path=FIXTURE)
        ctx = {}
        try:
            def t01_history_empty_reads_no_file():
                st, body = cli.call("GET", "/api/reading/history")
                assert st == 200 and body["ok"] is True and body["mode"] == "fake"
                assert body["child_id"] == "default" and body["attempts"] == []
                assert not (data_dir / "reading_progress.json").exists()
                st, body = cli.call("GET", "/api/reading/history?child_id=bad!id")
                assert st == 400 and body["error"]["code"] == "invalid_request"
                st, body = cli.call("GET", "/api/reading/attempts/notfound-1234")
                assert st == 404 and body["error"]["code"] == "attempt_not_found"
                st, body = cli.call("GET", "/api/reading/attempts/short")
                assert st == 400 and body["error"]["code"] == "invalid_attempt_id"
                assert not (data_dir / "reading_progress.json").exists()
            check("01_history_empty_validation_no_file_created_on_read", t01_history_empty_reads_no_file)

            def t02_submit_persists_and_no_story_copy():
                st, gen = cli.call("POST", "/api/reading/generate", {"scene_id": "taoyuan_oath"})
                assert st == 200 and gen["story"]["version"] == 1
                story = gen["story"]
                answers = _correct_answers_for(data_dir, story)
                ctx["story_v1"] = story
                ctx["correct_answers"] = answers
                ctx["attempt_id"] = "d253-0001-aaaa-bbbb-ccccdddd"
                st, body = cli.call("POST", "/api/reading/answers", {
                    "attempt_id": ctx["attempt_id"],
                    "story_id": story["story_id"], "story_version": 1, "answers": answers,
                })
                assert st == 200 and body["ok"] is True
                att = body["attempt"]
                ctx["original_attempt"] = att
                assert att["score"] == 3 and att["total"] == 3 and len(att["results"]) == 3
                assert att["child_id"] == "default"
                assert att["story_key"] == "story_taoyuan_oath#v1"
                assert all(r["question"] and r["correct_option"] and r["evidence"] for r in att["results"])
                prog_path = data_dir / "reading_progress.json"
                assert prog_path.exists()
                progress = json.loads(prog_path.read_text(encoding="utf-8"))
                assert progress["schema_version"] == 1
                rec = progress["children"]["default"]["attempts"][ctx["attempt_id"]]
                expected_keys = {
                    "attempt_id", "child_id", "story_key", "story_id", "story_version",
                    "scene_id", "story_title", "answers", "results", "score", "total",
                    "submitted_at", "source",
                }
                assert set(rec.keys()) == expected_keys, set(rec.keys())
                assert rec["answers"] == answers and rec["score"] == 3 and rec["total"] == 3
                assert all(set(r.keys()) == {"question_id", "selected_option", "correct_option", "is_correct", "evidence"} for r in rec["results"])
                raw_progress = prog_path.read_text(encoding="utf-8")
                assert story["text"] not in raw_progress
                for forbidden in ("api_key", "Authorization", "Bearer", "raw_response", "failure_record", "llm_response"):
                    assert forbidden not in raw_progress
                assert not (data_dir / "progress.json").exists()
                assert not (data_dir / "practice_log.jsonl").exists()
                assert not [p.name for p in data_dir.iterdir() if ".tmp" in p.name]
            check("02_submit_persists_progress_without_story_text_secrets", t02_submit_persists_and_no_story_copy)

            def t03_idempotent_same_id_same_content():
                prog_path = data_dir / "reading_progress.json"
                before_bytes = prog_path.read_bytes()
                req = {
                    "attempt_id": ctx["attempt_id"],
                    "story_id": "story_taoyuan_oath", "story_version": 1, "answers": ctx["correct_answers"],
                }
                st, body = cli.call("POST", "/api/reading/answers", req)
                assert st == 200 and body["attempt"] == ctx["original_attempt"]
                assert prog_path.read_bytes() == before_bytes
                progress = json.loads(prog_path.read_text(encoding="utf-8"))
                attempts = progress["children"]["default"]["attempts"]
                assert len([k for k in attempts if k == ctx["attempt_id"]]) == 1
                st2, hist = cli.call("GET", "/api/reading/history")
                assert st2 == 200 and len(hist["attempts"]) == 1
            check("03_idempotent_same_content_returns_original_no_duplicate", t03_idempotent_same_id_same_content)

            def t04_conflict_same_id_different_content():
                prog_path = data_dir / "reading_progress.json"
                before_bytes = prog_path.read_bytes()
                st, body = cli.call("POST", "/api/reading/answers", {
                    "attempt_id": ctx["attempt_id"],
                    "story_id": "story_taoyuan_oath", "story_version": 1,
                    "answers": _wrong_answers_for(data_dir, ctx["story_v1"]),
                })
                assert st == 409 and body["error"]["code"] == "attempt_conflict"
                assert prog_path.read_bytes() == before_bytes
                st2, got = cli.call("GET", f"/api/reading/attempts/{ctx['attempt_id']}")
                assert st2 == 200 and got["attempt"] == ctx["original_attempt"]
            check("04_conflict_same_id_different_content_keeps_original", t04_conflict_same_id_different_content)

            def t05_restart_persists_idempotency_and_reopen():
                nonlocal srv, cli
                _stop(srv)
                srv, cli = _start(data_dir, mode="fake", fixture_path=FIXTURE)
                st, hist = cli.call("GET", "/api/reading/history")
                assert st == 200 and len(hist["attempts"]) == 1
                assert hist["attempts"][0]["attempt_id"] == ctx["attempt_id"]
                st, got = cli.call("GET", f"/api/reading/attempts/{ctx['attempt_id']}")
                assert st == 200 and got["attempt"] == ctx["original_attempt"]
                assert got["story"]["version"] == 1 and got["story"]["story_key"] == "story_taoyuan_oath#v1"
                req = {
                    "attempt_id": ctx["attempt_id"],
                    "story_id": "story_taoyuan_oath", "story_version": 1, "answers": ctx["correct_answers"],
                }
                st, replay = cli.call("POST", "/api/reading/answers", req)
                assert st == 200 and replay["attempt"] == ctx["original_attempt"]
                st, conflict = cli.call("POST", "/api/reading/answers", {
                    **req, "answers": _wrong_answers_for(data_dir, ctx["story_v1"]),
                })
                assert st == 409 and conflict["error"]["code"] == "attempt_conflict"
                progress = json.loads((data_dir / "reading_progress.json").read_text(encoding="utf-8"))
                assert len(progress["children"]["default"]["attempts"]) == 1
            check("05_restart_preserves_history_idempotency_and_original_result", t05_restart_persists_idempotency_and_reopen)

            def t06_old_version_history_uses_original_version():
                st, gen2 = cli.call("POST", "/api/reading/generate", {"scene_id": "taoyuan_oath"})
                assert st == 200 and gen2["story"]["version"] >= 2, gen2
                story2 = gen2["story"]
                ctx["story_v2"] = story2
                st, body = cli.call("POST", "/api/reading/answers", {
                    "attempt_id": "d253-0002-aaaa-bbbb-ccccdddd",
                    "story_id": story2["story_id"], "story_version": story2["version"],
                    "answers": _correct_answers_for(data_dir, story2),
                })
                assert st == 200 and body["attempt"]["story_version"] == story2["version"]
                # 旧记录仍指向旧版本（最新故事已是 v2+）
                st, old = cli.call("GET", f"/api/reading/attempts/{ctx['attempt_id']}")
                assert st == 200 and old["attempt"]["story_version"] == 1
                assert old["story"]["version"] == 1 and old["story"]["story_key"] == "story_taoyuan_oath#v1"
                assert old["attempt"]["results"] == ctx["original_attempt"]["results"]
                st, new = cli.call("GET", "/api/reading/attempts/d253-0002-aaaa-bbbb-ccccdddd")
                assert st == 200 and new["story"]["version"] == story2["version"]
                st, history = cli.call("GET", "/api/reading/history")
                assert st == 200 and {a["attempt_id"] for a in history["attempts"]} >= {ctx["attempt_id"], "d253-0002-aaaa-bbbb-ccccdddd"}
            check("06_history_old_version_stays_on_original_story_version", t06_old_version_history_uses_original_version)

            def t07_preserve_other_children_and_fields():
                with tempfile.TemporaryDirectory() as d2:
                    dd = Path(d2)
                    seed = {
                        "schema_version": 1,
                        "parent_settings": {"weekly_goal": 5, "keep_me": True},
                        "children": {
                            "other_child": {
                                "profile": {"name": "小明"},
                                "attempts": {
                                    "old-attempt-0001": {
                                        "attempt_id": "old-attempt-0001", "child_id": "other_child",
                                        "story_id": "s", "story_version": 1,
                                        "answers": [], "results": [], "score": 0, "total": 0,
                                        "submitted_at": "2026-12-24T09:00:00+08:00",
                                    }
                                },
                            },
                            "default": {"note": "keep_default", "attempts": {}},
                        },
                    }
                    _write_json(dd / "reading_progress.json", seed)
                    s2, c2 = _start(dd, mode="fake", fixture_path=FIXTURE)
                    try:
                        st, gen = c2.call("POST", "/api/reading/generate", {"scene_id": "taoyuan_oath"})
                        assert st == 200
                        story = gen["story"]
                        answers = _correct_answers_for(dd, story)
                        st, b1 = c2.call("POST", "/api/reading/answers", {
                            "attempt_id": "default-attempt-01",
                            "story_id": story["story_id"], "story_version": story["version"], "answers": answers,
                        })
                        assert st == 200 and b1["attempt"]["child_id"] == "default"
                        st, b2 = c2.call("POST", "/api/reading/answers", {
                            "attempt_id": "childb-attempt-01", "child_id": "child_b",
                            "story_id": story["story_id"], "story_version": story["version"], "answers": answers,
                        })
                        assert st == 200 and b2["attempt"]["child_id"] == "child_b"
                        prog = json.loads((dd / "reading_progress.json").read_text(encoding="utf-8"))
                        assert prog["parent_settings"] == seed["parent_settings"]
                        assert prog["children"]["other_child"] == seed["children"]["other_child"]
                        assert prog["children"]["default"]["note"] == "keep_default"
                        assert set(prog["children"]["default"]["attempts"].keys()) == {"default-attempt-01"}
                        assert set(prog["children"]["child_b"]["attempts"].keys()) == {"childb-attempt-01"}
                        st, hd = c2.call("GET", "/api/reading/history")
                        assert st == 200 and [a["attempt_id"] for a in hd["attempts"]] == ["default-attempt-01"]
                        st, hb = c2.call("GET", "/api/reading/history?child_id=child_b")
                        assert st == 200 and [a["attempt_id"] for a in hb["attempts"]] == ["childb-attempt-01"]
                        st, cross = c2.call("GET", "/api/reading/attempts/childb-attempt-01")
                        assert st == 404 and cross["error"]["code"] == "attempt_not_found"
                        st, own = c2.call("GET", "/api/reading/attempts/childb-attempt-01?child_id=child_b")
                        assert st == 200 and own["attempt"]["attempt_id"] == "childb-attempt-01"
                        st, bad = c2.call("POST", "/api/reading/answers", {
                            "attempt_id": "badchild-attempt-1", "child_id": "../evil",
                            "story_id": story["story_id"], "story_version": story["version"], "answers": answers,
                        })
                        assert st == 400 and bad["error"]["code"] == "invalid_request"
                    finally:
                        _stop(s2)
            check("07_preserve_existing_children_fields_and_child_id", t07_preserve_other_children_and_fields)

            def t08_corrupted_progress_refused_not_overwritten():
                with tempfile.TemporaryDirectory() as d3:
                    dd = Path(d3)
                    s3, c3 = _start(dd, mode="fake", fixture_path=FIXTURE)
                    try:
                        st, gen = c3.call("POST", "/api/reading/generate", {"scene_id": "taoyuan_oath"})
                        assert st == 200
                        story = gen["story"]
                        answers = _correct_answers_for(dd, story)
                        pp = dd / "reading_progress.json"
                        corrupt = b"{this is not valid json"
                        pp.write_bytes(corrupt)
                        st, h = c3.call("GET", "/api/reading/history")
                        assert st == 500 and h["error"]["code"] == "records_corrupt"
                        st, a = c3.call("GET", "/api/reading/attempts/some-attempt-001")
                        assert st == 500 and a["error"]["code"] == "records_corrupt"
                        st, p = c3.call("POST", "/api/reading/answers", {
                            "attempt_id": "corrupt-attempt-001",
                            "story_id": story["story_id"], "story_version": story["version"], "answers": answers,
                        })
                        assert st == 500 and p["error"]["code"] == "records_corrupt"
                        assert pp.read_bytes() == corrupt
                        assert not [x.name for x in dd.iterdir() if ".tmp" in x.name]
                        invalid_schema = json.dumps({"schema_version": 99, "children": {}}).encode("utf-8")
                        pp.write_bytes(invalid_schema)
                        st, p2 = c3.call("POST", "/api/reading/answers", {
                            "attempt_id": "corrupt-attempt-002",
                            "story_id": story["story_id"], "story_version": story["version"], "answers": answers,
                        })
                        assert st == 500 and p2["error"]["code"] == "records_corrupt"
                        assert pp.read_bytes() == invalid_schema
                    finally:
                        _stop(s3)
            check("08_corrupted_progress_rejected_without_overwrite", t08_corrupted_progress_refused_not_overwritten)

            def t09_missing_story_or_record_explicit_error():
                with tempfile.TemporaryDirectory() as d4:
                    dd = Path(d4)
                    s4, c4 = _start(dd, mode="fake", fixture_path=FIXTURE)
                    try:
                        st, gen = c4.call("POST", "/api/reading/generate", {"scene_id": "three_visits"})
                        assert st == 200
                        story = gen["story"]
                        st, sub = c4.call("POST", "/api/reading/answers", {
                            "attempt_id": "missing-story-att-01",
                            "story_id": story["story_id"], "story_version": story["version"],
                            "answers": _correct_answers_for(dd, story),
                        })
                        assert st == 200
                        st, h = c4.call("GET", "/api/reading/history")
                        assert st == 200 and len(h["attempts"]) == 1
                        # 删除故事版本，记录仍在：重开必须明确报 story_not_found，不能伪造结果
                        stories_path = dd / "reading_stories.json"
                        sdata = json.loads(stories_path.read_text(encoding="utf-8"))
                        sdata["stories"].pop(story["story_key"], None)
                        _write_json(stories_path, sdata)
                        st, got = c4.call("GET", "/api/reading/attempts/missing-story-att-01")
                        assert st == 404 and got["error"]["code"] == "story_not_found" and "attempt" not in got
                        st, h2 = c4.call("GET", "/api/reading/history")
                        assert st == 200 and len(h2["attempts"]) == 1
                        st, nf = c4.call("GET", "/api/reading/attempts/not-existing-att-09")
                        assert st == 404 and nf["error"]["code"] == "attempt_not_found"
                    finally:
                        _stop(s4)
            check("09_missing_story_or_record_returns_explicit_error", t09_missing_story_or_record_explicit_error)

            def t10_history_sorted_desc_and_safe_summary():
                with tempfile.TemporaryDirectory() as d5:
                    dd = Path(d5)
                    def seed_rec(aid, submitted):
                        return {
                            "attempt_id": aid, "child_id": "default", "story_key": "s#v1",
                            "story_id": "s", "story_version": 1, "scene_id": "taoyuan_oath",
                            "story_title": "标题-" + aid, "answers": [],
                            "results": [{"question_id": "q1", "selected_option": "A",
                                         "correct_option": "A", "is_correct": True, "evidence": "e"}],
                            "score": 1, "total": 1, "submitted_at": submitted,
                        }
                    _write_json(dd / "reading_progress.json", {
                        "schema_version": 1,
                        "children": {"default": {"attempts": {
                            "seed-attempt-old": seed_rec("seed-attempt-old", "2026-12-24T09:00:00+08:00"),
                            "seed-attempt-new": seed_rec("seed-attempt-new", "2026-12-24T12:30:00+08:00"),
                            "seed-attempt-mid": seed_rec("seed-attempt-mid", "2026-12-24T10:15:00+08:00"),
                        }}},
                    })
                    s5, c5 = _start(dd, mode="fake", fixture_path=FIXTURE)
                    try:
                        st, h = c5.call("GET", "/api/reading/history")
                        assert st == 200
                        assert [a["attempt_id"] for a in h["attempts"]] == ["seed-attempt-new", "seed-attempt-mid", "seed-attempt-old"]
                        summary_keys = {
                            "attempt_id", "story_id", "story_version", "story_key", "scene_id",
                            "story_title", "score", "total", "submitted_at",
                        }
                        assert all(set(a.keys()) == summary_keys for a in h["attempts"])
                        text = json.dumps(h, ensure_ascii=False)
                        for forbidden in ("correct_option", "evidence", "results", "answers", "api_key", "Bearer"):
                            assert forbidden not in text
                    finally:
                        _stop(s5)
            check("10_history_sorted_by_submitted_at_and_safe_summary", t10_history_sorted_desc_and_safe_summary)

            def t11_concurrent_answers_idempotent_and_safe():
                st, gen = cli.call("POST", "/api/reading/generate", {"scene_id": "red_cliffs"})
                assert st == 200
                story = gen["story"]
                answers = _correct_answers_for(data_dir, story)
                same_id = "concurrent-same-01"
                def submit_same(_):
                    return cli.call("POST", "/api/reading/answers", {
                        "attempt_id": same_id, "story_id": story["story_id"],
                        "story_version": story["version"], "answers": answers,
                    })
                with ThreadPoolExecutor(max_workers=4) as pool:
                    outs = list(pool.map(submit_same, range(4)))
                assert all(st == 200 for st, _ in outs), outs
                assert all(body["attempt"] == outs[0][1]["attempt"] for _, body in outs)
                def submit_diff(i):
                    return cli.call("POST", "/api/reading/answers", {
                        "attempt_id": f"concurrent-diff-{i:02d}-xxxx",
                        "story_id": story["story_id"], "story_version": story["version"], "answers": answers,
                    })
                with ThreadPoolExecutor(max_workers=4) as pool:
                    outs2 = list(pool.map(submit_diff, range(4)))
                assert all(st == 200 for st, _ in outs2), outs2
                prog = json.loads((data_dir / "reading_progress.json").read_text(encoding="utf-8"))
                attempts = prog["children"]["default"]["attempts"]
                assert attempts[same_id]["score"] == 3
                for i in range(4):
                    assert attempts[f"concurrent-diff-{i:02d}-xxxx"]["score"] == 3
                assert not [p.name for p in data_dir.iterdir() if ".tmp" in p.name]
            check("11_concurrent_answers_valid_no_loss_no_corruption", t11_concurrent_answers_idempotent_and_safe)

            def t12_history_response_no_secret_or_model_leak():
                st, hist = cli.call("GET", "/api/reading/history")
                assert st == 200
                st2, got = cli.call("GET", f"/api/reading/attempts/{ctx['attempt_id']}")
                assert st2 == 200
                for payload in (hist, got["attempt"], got["story"]):
                    keys = _keys(payload)
                    for forbidden in ("api_key", "Authorization", "raw_response", "failure_record",
                                      "llm_response", "llm_config", "check_report", "attempt_records"):
                        assert forbidden not in keys
                    text = json.dumps(payload, ensure_ascii=False)
                    assert "Bearer " not in text and "reading_llm_api_key" not in text
                assert "correct_option" not in _keys(got["story"]) and "evidence" not in _keys(got["story"])
                assert "correct_option" in _keys(got["attempt"]["results"])
            check("12_history_and_attempt_views_do_not_leak_secrets", t12_history_response_no_secret_or_model_leak)

            def t13_frontend_history_hooks_present():
                js = (HERE / "frontend" / "app.js").read_text(encoding="utf-8")
                for token in ("refreshHistory", "/history", "openAttempt", "/attempts/",
                              'data-action="open-attempt"', "data-attempt-id", "我的阅读记录",
                              "查看结果", "重新阅读", "resultStory"):
                    assert token in js, token
                html = (HERE / "frontend" / "index.html").read_text(encoding="utf-8")
                assert "app.js" in html
            check("13_frontend_history_and_reopen_hooks_present", t13_frontend_history_hooks_present)

            def t14_reading_records_module_direct_contract():
                with tempfile.TemporaryDirectory() as d6:
                    path = Path(d6) / "reading_progress.json"
                    store = rr.ReadingRecordStore(path)
                    assert store.list_attempts() == []
                    assert not path.exists()
                    rec = {
                        "attempt_id": "unit-attempt-0001", "child_id": "default",
                        "story_key": "s#v1", "story_id": "s", "story_version": 1,
                        "scene_id": "taoyuan_oath", "story_title": "T",
                        "answers": [{"question_id": "q2", "selected_option": "B"},
                                    {"question_id": "q1", "selected_option": "A"}],
                        "results": [], "score": 0, "total": 2,
                        "submitted_at": "2026-12-24T12:00:00+08:00", "source": "reading_front",
                    }
                    saved, created = store.save_attempt(rec)
                    assert created is True and saved["attempt_id"] == "unit-attempt-0001"
                    rec_reordered = dict(rec, answers=[rec["answers"][1], rec["answers"][0]])
                    saved2, created2 = store.save_attempt(rec_reordered)
                    assert created2 is False and saved2["submitted_at"] == rec["submitted_at"]
                    conflict = dict(rec, story_version=2)
                    try:
                        store.save_attempt(conflict)
                        raise AssertionError("expected attempt_conflict")
                    except rr.ReadingRecordsError as exc:
                        assert exc.code == "attempt_conflict"
                    assert rr.make_fingerprint("s", 1, rec["answers"]) == rr.make_fingerprint("s", 1, list(reversed(rec["answers"])))
                    raw = path.read_bytes()
                    path.write_bytes(b"not json")
                    for fn in (lambda: store.list_attempts(), lambda: store.get_attempt("unit-attempt-0001"),
                               lambda: store.save_attempt(rec)):
                        try:
                            fn()
                            raise AssertionError("expected records_corrupt")
                        except rr.ReadingRecordsError as exc:
                            assert exc.code == "records_corrupt"
                    assert path.read_bytes() == b"not json"
                    assert raw != path.read_bytes()
            check("14_reading_records_module_idempotency_atomic_corrupt_guard", t14_reading_records_module_direct_contract)
        finally:
            _stop(srv)

    def t15_frozen_files_and_progress_unchanged():
        after = {rel: _hash_file(HERE / rel) for rel in FROZEN_FILES if (HERE / rel).exists()}
        assert before == after
    check("15_frozen_files_and_repo_progress_unchanged", t15_frozen_files_and_progress_unchanged)

    print(f"\nD2-5-3 RESULT: {len(results)}/15 PASSED")


if __name__ == "__main__":
    main()