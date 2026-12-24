"""第二阶段 F：学习报告 19 项验收。

设计稿：PHASE2_F_DESIGN.md（v6，GPT 正式授权实现，授权基线固定 SHA
6edbc116d935af2e5ca0e10146c6c6c4336b952f）。

用法：
    python acceptance_d2_6_f.py                # 全量 19 项（含前端、冻结哈希与全部回归）
    python acceptance_d2_6_f.py --backend-only # 后端 17 项（01–12、15–19）

边界：
- 只新增本脚本；不修改任何冻结模块；
- 跑 B1 / G 验收会重写它们的冻结记录，本脚本用 try/finally 逐字节恢复；
- 真实模型调用为零：全部使用 fake 模式与本地构造数据。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

import reading_explain
import reading_profile
import reading_records
import reading_report as rr
import reading_server as rs

HERE = Path(__file__).resolve().parent
FIXTURE = HERE / "reading_fake_fixture.json"
B1_HASHES = HERE / "docs" / "phase2-b1" / "frozen_hashes.json"
G_HASHES = HERE / "docs" / "phase2-g" / "frozen_hashes.json"
F_HASHES = HERE / "docs" / "phase2-f" / "frozen_hashes.json"

MODIFIED_FILES = ["reading_server.py", "frontend/app.js", "frontend/styles.css"]
NEW_FILES = ["reading_report.py", "acceptance_d2_6_f.py"]

PROGRESS_PATH = "reading_progress.json"
STORIES_PATH = "reading_stories.json"
CACHE_PATH = "reading_explain_cache.json"
PROFILE_PATH = "reading_profile.json"

TZ = timezone(timedelta(hours=8))

results: list[str] = []


def check(name, fn):
    fn()
    results.append(name)
    print("PASS " + name)


# ---------------------------------------------------------------------------
# 基础工具
# ---------------------------------------------------------------------------

def _hash_file(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def _write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _read_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def _iso(dt: datetime) -> str:
    return dt.astimezone(TZ).isoformat(timespec="seconds")


class Client:
    def __init__(self, port: int):
        self.base = f"http://127.0.0.1:{port}"

    def call(self, method: str, path: str, payload=None):
        data = None if payload is None else json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(self.base + path, data=data, method=method,
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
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

    def report(self, query: str = ""):
        return self.call("GET", "/api/reading/report" + (("?" + query) if query else ""))


def _start(data_dir: Path):
    srv = rs.create_server(data_dir, mode="fake", fixture_path=FIXTURE)
    thread = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
    thread.start()
    return srv, Client(srv.server_address[1])


def _stop(srv):
    srv.shutdown()
    srv.server_close()


def _run_suite(cmd: list[str], markers: list[str], label: str) -> None:
    proc = subprocess.run(cmd, cwd=str(HERE), capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=1800)
    out = (proc.stdout or "") + "\n" + (proc.stderr or "")
    assert proc.returncode == 0, f"{label} exit={proc.returncode}\n{out[-2500:]}"
    for marker in markers:
        assert marker in out, f"{label} missing marker {marker!r}\n{out[-2000:]}"


def make_record(attempt_id: str, child_id: str = "default", story_id: str = "story_f",
                story_version: int = 1, score: int = 3, total: int = 3,
                submitted_at: str = "2026-12-24T10:00:00+08:00", wrong: tuple = (),
                story_key: str | None = "AUTO", title: str | None = "F 验收故事",
                scene: str | None = "taoyuan_oath") -> dict:
    answers = []
    results_list = []
    for i in range(total):
        ok = i not in wrong
        qid = f"q{i + 1}"
        selected = "A" if ok else "B"
        answers.append({"question_id": qid, "selected_option": selected})
        results_list.append({
            "question_id": qid, "selected_option": selected, "correct_option": "A",
            "is_correct": ok, "evidence": "A.",
        })
    record = {
        "attempt_id": attempt_id,
        "child_id": child_id,
        "story_id": story_id,
        "story_version": story_version,
        "scene_id": scene,
        "story_title": title,
        "answers": answers,
        "results": results_list,
        "score": score,
        "total": total,
        "submitted_at": submitted_at,
        "source": "acceptance_d2_6_f",
    }
    if story_key != "AUTO":
        record["story_key"] = story_key
    return record


def _write_raw_progress(data_dir: Path, per_child: dict) -> None:
    children = {}
    for child_id, records in per_child.items():
        children[child_id] = {"attempts": {r["attempt_id"]: r for r in records}}
    data = {"schema_version": reading_records.PROGRESS_SCHEMA_VERSION, "children": children}
    (data_dir / PROGRESS_PATH).write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def story_meta(story_id: str, version: int, word_count=100, title: str | None = None,
               scene: str | None = "taoyuan_oath", questions: list | None = None) -> dict:
    return {
        "story_id": story_id,
        "version": version,
        "title": title if title is not None else f"{story_id} v{version}",
        "scene_id": scene,
        "word_count": word_count,
        "questions": questions if questions is not None else [
            {"question_id": f"q{i + 1}", "question": f"{story_id} v{version} 第 {i + 1} 题"} for i in range(3)
        ],
    }


def _write_stories(data_dir: Path, stories: dict) -> None:
    _write_json(data_dir / STORIES_PATH, {"schema_version": 1, "stories": stories})


def _write_cache(data_dir: Path, entries: dict, schema_version=1) -> None:
    _write_json(data_dir / CACHE_PATH, {"schema_version": schema_version, "entries": entries})


def _snapshot(data_dir: Path) -> dict:
    return {p.name: p.read_bytes() for p in sorted(data_dir.iterdir()) if p.is_file()}


def _assert_error(status, body, want_status: int, want_code: str, label: str) -> None:
    assert status == want_status, f"{label}: status={status} body={body}"
    if isinstance(body, dict):
        assert body.get("error", {}).get("code") == want_code or body.get("code") == want_code, \
            f"{label}: body={body}"


def _new_dir() -> Path:
    return Path(tempfile.mkdtemp(prefix="f_accept_"))


# ---------------------------------------------------------------------------
# 01 空数据
# ---------------------------------------------------------------------------

def t01_empty_data():
    d = _new_dir()
    srv, c = _start(d)
    try:
        status, body = c.report()
        assert status == 200, body
        ov = body["overview"]
        assert ov["attempts"] == 0 and ov["correct"] == 0 and ov["total"] == 0
        assert ov["accuracy"] is None and ov["stories_read"] == 0
        assert ov["words_read"] == 0 and ov["partial"] is False
        assert ov["last_submitted_at"] is None
        assert ov["undated_attempts"] == 0 and ov["future_attempts"] == 0
        assert body["daily"] == [] and body["stories"] == [] and body["wrong_questions"] == []
        assert body["explain"]["available"] is True
        assert body["child_id"] == "default"
        assert body["window"]["days"] is None and body["window"]["since"] is None
        assert sorted(p.name for p in d.iterdir()) == [], sorted(p.name for p in d.iterdir())
    finally:
        _stop(srv)


# ---------------------------------------------------------------------------
# 02 聚合口径
# ---------------------------------------------------------------------------

def t02_aggregation():
    d = _new_dir()
    _write_raw_progress(d, {"default": [
        make_record("a1", story_id="s1", story_version=1, score=3, submitted_at="2026-12-24T10:00:00+08:00"),
        make_record("a2", story_id="s1", story_version=1, score=2, submitted_at="2026-12-23T10:00:00+08:00",
                    wrong=(1,)),
        make_record("a3", story_id="s1", story_version=2, score=1, submitted_at="2026-12-22T10:00:00+08:00",
                    wrong=(0, 1)),
        make_record("a4", story_id="s2", story_version=1, score=0, submitted_at="2026-12-21T10:00:00+08:00",
                    wrong=(0, 1, 2)),
    ]})
    _write_stories(d, {
        "s1#v1": story_meta("s1", 1, word_count=100),
        "s1#v2": story_meta("s1", 2, word_count=50),
        "s2#v1": story_meta("s2", 1, word_count=70),
    })
    srv, c = _start(d)
    try:
        status, body = c.report()
        assert status == 200, body
        ov = body["overview"]
        assert ov["attempts"] == 4, ov
        assert ov["correct"] == 6 and ov["total"] == 12, ov
        assert ov["accuracy"] == 0.5, ov
        assert ov["stories_read"] == 3, ov
        # 去重词数：s1#v1 重读只计一次
        assert ov["words_read"] == 220 and ov["partial"] is False, ov
        assert ov["last_submitted_at"] == "2026-12-24T10:00:00+08:00"
        assert ov["undated_attempts"] == 0 and ov["future_attempts"] == 0

        by_key = {s["story_key"]: s for s in body["stories"]}
        assert set(by_key) == {"s1#v1", "s1#v2", "s2#v1"}
        assert by_key["s1#v1"]["attempts"] == 2
        assert by_key["s1#v1"]["best_score"] == 3
        assert by_key["s1#v1"]["last_score"] == 3 and by_key["s1#v1"]["total"] == 3
        assert by_key["s1#v1"]["first_submitted_at"] == "2026-12-23T10:00:00+08:00"
        assert by_key["s1#v1"]["last_submitted_at"] == "2026-12-24T10:00:00+08:00"
        assert by_key["s1#v1"]["word_count"] == 100
        assert by_key["s1#v2"]["best_score"] == 1 and by_key["s1#v2"]["word_count"] == 50
        # 排序：按 last_submitted_at 倒序
        assert [s["story_key"] for s in body["stories"]] == ["s1#v1", "s1#v2", "s2#v1"]

        wrong = {(w["story_key"], w["question_id"]): w for w in body["wrong_questions"]}
        assert wrong[("s1#v1", "q2")]["wrong_count"] == 1
        assert wrong[("s1#v1", "q2")]["answered_count"] == 2
        assert wrong[("s1#v1", "q2")]["question_text"] == "s1 v1 第 2 题"
        assert wrong[("s2#v1", "q1")]["wrong_count"] == 1
        assert wrong[("s1#v2", "q1")]["wrong_count"] == 1
        assert len(wrong) == 6, wrong  # s1#v1 q2 + s1#v2 q1,q2 + s2#v1 q1,q2,q3
    finally:
        _stop(srv)


# ---------------------------------------------------------------------------
# 03 窗口过滤（含恰好等于 since 的边界，用注入 now 的模块级调用验证）
# ---------------------------------------------------------------------------

def t03_window_filter():
    now = datetime.now(TZ)
    d = _new_dir()
    _write_raw_progress(d, {"default": [
        make_record("w1", submitted_at=_iso(now - timedelta(hours=2))),
        make_record("w2", submitted_at=_iso(now - timedelta(days=3))),
        make_record("w3", submitted_at=_iso(now - timedelta(days=10))),
    ]})
    _write_stories(d, {"story_f#v1": story_meta("story_f", 1, word_count=100)})
    srv, c = _start(d)
    try:
        status, body = c.report("days=7")
        assert status == 200, body
        assert body["overview"]["attempts"] == 2, body["overview"]
        assert body["window"]["days"] == 7 and body["window"]["since"] is not None
        status, body_all = c.report()
        assert body_all["overview"]["attempts"] == 3
        assert body_all["window"]["days"] is None and body_all["window"]["since"] is None
    finally:
        _stop(srv)

    # 边界：恰好等于 since 计入；早 1 秒不计入
    fixed_now = datetime(2026, 12, 24, 20, 0, 0, tzinfo=TZ)
    since = fixed_now - timedelta(days=7)
    d2 = _new_dir()
    _write_raw_progress(d2, {"default": [
        make_record("b1", submitted_at=_iso(since)),
        make_record("b2", submitted_at=_iso(since - timedelta(seconds=1))),
    ]})
    _write_stories(d2, {"story_f#v1": story_meta("story_f", 1, word_count=100)})
    rep = rr.build_report(
        record_store=reading_records.ReadingRecordStore(d2 / PROGRESS_PATH),
        profile_store=reading_profile.ProfileStore(d2 / PROFILE_PATH),
        stories_path=d2 / STORIES_PATH,
        explain_cache_path=d2 / CACHE_PATH,
        child_id="default", days=7, now=fixed_now,
    )
    assert rep["overview"]["attempts"] == 1, rep["overview"]
    assert rep["window"]["since"] == _iso(since)


# ---------------------------------------------------------------------------
# 04 非法 days
# ---------------------------------------------------------------------------

def t04_illegal_days():
    d = _new_dir()
    _write_raw_progress(d, {"default": [make_record("d1")]})
    _write_stories(d, {"story_f#v1": story_meta("story_f", 1)})
    srv, c = _start(d)
    try:
        before = _snapshot(d)
        for q in ("days=0", "days=-1", "days=abc", "days=1.5", "days=true", "days=366",
                  "days=7&days=7", "days=", "days=7.0", "days=+7"):
            status, body = c.report(q)
            assert status == 400, f"{q}: {status} {body}"
            assert isinstance(body, dict) and body.get("error", {}).get("code") == "invalid_request", (q, body)
        assert _snapshot(d) == before, "非法 days 请求不得写文件"
        status, body = c.report("days=365")
        assert status == 200, body
    finally:
        _stop(srv)


# ---------------------------------------------------------------------------
# 05 双 child 隔离
# ---------------------------------------------------------------------------

def t05_two_children_isolated():
    d = _new_dir()
    _write_raw_progress(d, {
        "kidA": [make_record("ka1", child_id="kidA", story_id="sa", score=3),
                 make_record("ka2", child_id="kidA", story_id="sa", score=2, wrong=(0,))],
        "kidB": [make_record("kb1", child_id="kidB", story_id="sb", score=0, wrong=(0, 1, 2))],
    })
    _write_stories(d, {"sa#v1": story_meta("sa", 1, word_count=100),
                       "sb#v1": story_meta("sb", 1, word_count=200)})
    _write_cache(d, {
        "w:kidA:sa:1:0:orchard": {"source": "local"},
        "w:kidB:sb:1:0:harbor": {"source": "local"},
        "s:kidB:sb:1:1": {"source": "local"},
    })
    srv, c = _start(d)
    try:
        status, a = c.report("child_id=kidA")
        assert status == 200, a
        assert a["child_id"] == "kidA"
        assert a["overview"]["attempts"] == 2 and a["overview"]["correct"] == 5
        assert a["overview"]["words_read"] == 100
        assert {s["story_key"] for s in a["stories"]} == {"sa#v1"}
        assert all(w["story_key"] == "sa#v1" for w in a["wrong_questions"])
        assert a["explain"]["word_lookups"] == 1 and a["explain"]["sentence_explains"] == 0
        assert [t["word"] for t in a["explain"]["top_words"]] == ["orchard"]
        assert a["profile"]["stars"] == 5

        status, b = c.report("child_id=kidB")
        assert status == 200, b
        assert b["overview"]["attempts"] == 1 and b["overview"]["correct"] == 0
        assert b["overview"]["words_read"] == 200
        assert b["explain"]["word_lookups"] == 1 and b["explain"]["sentence_explains"] == 1
        assert [t["word"] for t in b["explain"]["top_words"]] == ["harbor"]
        assert b["profile"]["stars"] == 0
        assert "orchard" not in json.dumps(b, ensure_ascii=False)
    finally:
        _stop(srv)


# ---------------------------------------------------------------------------
# 06 未知 child
# ---------------------------------------------------------------------------

def t06_unknown_child():
    d = _new_dir()
    _write_raw_progress(d, {"default": [make_record("u1", score=3)]})
    _write_stories(d, {"story_f#v1": story_meta("story_f", 1, word_count=100)})
    srv, c = _start(d)
    try:
        before = _snapshot(d)
        status, body = c.report("child_id=nobody_here")
        assert status == 200, body
        assert body["child_id"] == "nobody_here"
        ov = body["overview"]
        assert ov["attempts"] == 0 and ov["correct"] == 0 and ov["total"] == 0
        assert ov["accuracy"] is None and ov["words_read"] == 0 and ov["stories_read"] == 0
        assert body["stories"] == [] and body["wrong_questions"] == [] and body["daily"] == []
        assert body["profile"]["stars"] == 0
        assert _snapshot(d) == before, "未知 child 不得创建或修改文件"
    finally:
        _stop(srv)


# ---------------------------------------------------------------------------
# 07 记录损坏 / 字段非法 → 500 records_corrupt
# ---------------------------------------------------------------------------

def _corrupt_cases():
    cases = []

    def base(**kw):
        return make_record("c1", **kw)

    for label, patch in [
        ("score_missing", lambda r: r.pop("score")),
        ("score_bool", lambda r: r.update(score=True)),
        ("score_negative", lambda r: r.update(score=-1)),
        ("score_str", lambda r: r.update(score="3")),
        ("score_float", lambda r: r.update(score=3.0)),
        ("total_missing", lambda r: r.pop("total")),
        ("total_bool", lambda r: r.update(total=True)),
        ("total_negative", lambda r: r.update(total=-3)),
        ("total_str", lambda r: r.update(total="3")),
        ("total_float", lambda r: r.update(total=3.0)),
        ("results_missing", lambda r: r.pop("results")),
        ("results_not_list", lambda r: r.update(results={"q1": 1})),
        ("results_item_not_dict", lambda r: r.update(results=["x"])),
        ("results_qid_not_str", lambda r: r.update(results=[{"question_id": 1, "is_correct": True}])),
        ("results_is_correct_not_bool", lambda r: r.update(results=[{"question_id": "q1", "is_correct": "yes"}])),
        ("story_id_missing", lambda r: r.pop("story_id")),
        ("story_id_not_str", lambda r: r.update(story_id=123)),
        ("story_id_empty", lambda r: r.update(story_id="")),
        ("story_id_bad_format", lambda r: r.update(story_id="bad id!")),
        ("story_version_missing", lambda r: r.pop("story_version")),
        ("story_version_bool", lambda r: r.update(story_version=True)),
        ("story_version_zero", lambda r: r.update(story_version=0)),
        ("story_version_negative", lambda r: r.update(story_version=-1)),
        ("story_version_str", lambda r: r.update(story_version="1")),
        ("story_version_float", lambda r: r.update(story_version=1.0)),
        ("answers_missing", lambda r: r.pop("answers")),
        ("answers_not_list", lambda r: r.update(answers={"q1": "A"})),
        ("answers_item_bad", lambda r: r.update(answers=[{"question_id": 1, "selected_option": "A"}])),
        ("story_key_not_str", lambda r: r.update(story_key=123)),
        ("story_key_mismatch", lambda r: r.update(story_key="other#v9")),
    ]:
        record = base()
        patch(record)
        cases.append((label, record))
    return cases


def t07_records_corrupt():
    for label, record in _corrupt_cases():
        d = _new_dir()
        _write_raw_progress(d, {"default": [record]})
        _write_stories(d, {"story_f#v1": story_meta("story_f", 1)})
        srv, c = _start(d)
        try:
            status, body = c.report()
            assert status == 500, f"{label}: status={status} body={body}"
            assert isinstance(body, dict) and body.get("error", {}).get("code") == "records_corrupt", (label, body)
        finally:
            _stop(srv)


# ---------------------------------------------------------------------------
# 08 讲解缓存损坏 → 只降级 explain 段
# ---------------------------------------------------------------------------

def t08_explain_cache_corrupt_degrades():
    d = _new_dir()
    _write_raw_progress(d, {"default": [make_record("e1", score=2, wrong=(2,))]})
    _write_stories(d, {"story_f#v1": story_meta("story_f", 1, word_count=100)})
    (d / CACHE_PATH).write_text("{ not json", encoding="utf-8")
    before = (d / CACHE_PATH).read_bytes()
    srv, c = _start(d)
    try:
        status, body = c.report()
        assert status == 200, body
        ex = body["explain"]
        assert ex["available"] is False and ex["reason"] == "explain_cache_corrupt", ex
        assert ex["word_lookups"] is None and ex["sentence_explains"] is None
        assert ex["top_words"] is None and ex["ignored_keys"] is None
        # 其余段正常
        assert body["overview"]["attempts"] == 1 and body["overview"]["correct"] == 2
        assert body["overview"]["words_read"] == 100
        assert len(body["wrong_questions"]) == 1
        assert (d / CACHE_PATH).read_bytes() == before, "缓存文件字节不得变化"
    finally:
        _stop(srv)


# ---------------------------------------------------------------------------
# 09 故事版本缺失 / word_count 非法
# ---------------------------------------------------------------------------

def t09_story_meta_missing_or_illegal():
    # 故事版本缺失
    d = _new_dir()
    _write_raw_progress(d, {"default": [make_record("m1", story_id="ghost", score=1, wrong=(0, 1))]})
    _write_stories(d, {"story_f#v1": story_meta("story_f", 1, word_count=100)})
    srv, c = _start(d)
    try:
        status, body = c.report()
        assert status == 200, body
        assert body["overview"]["words_read"] is None and body["overview"]["partial"] is True
        assert body["stories"][0]["word_count"] is None
        assert body["wrong_questions"][0]["question_text"] is None
        assert body["overview"]["attempts"] == 1
    finally:
        _stop(srv)

    # word_count 非法类型
    for bad in (None, True, -1, "100", 100.0):
        d = _new_dir()
        _write_raw_progress(d, {"default": [
            make_record("n1", story_id="s1", score=3),
            make_record("n2", story_id="s1", score=3, submitted_at="2026-12-23T10:00:00+08:00"),
        ]})
        meta = story_meta("s1", 1, word_count=100)
        if bad is None:
            meta.pop("word_count")
        else:
            meta["word_count"] = bad
        _write_stories(d, {"s1#v1": meta})
        srv, c = _start(d)
        try:
            status, body = c.report()
            assert status == 200, (bad, body)
            assert body["overview"]["words_read"] is None and body["overview"]["partial"] is True, (bad, body["overview"])
            assert body["stories"][0]["word_count"] is None, (bad, body["stories"])
        finally:
            _stop(srv)

    # 合法非负整数正常计入，重读只计一次
    d = _new_dir()
    _write_raw_progress(d, {"default": [
        make_record("p1", story_id="s1", score=3),
        make_record("p2", story_id="s1", score=3, submitted_at="2026-12-23T10:00:00+08:00"),
    ]})
    _write_stories(d, {"s1#v1": story_meta("s1", 1, word_count=0)})
    srv, c = _start(d)
    try:
        status, body = c.report()
        assert status == 200, body
        assert body["overview"]["words_read"] == 0 and body["overview"]["partial"] is False
        assert body["stories"][0]["attempts"] == 2 and body["stories"][0]["word_count"] == 0
    finally:
        _stop(srv)


# ---------------------------------------------------------------------------
# 10 无效时间不进趋势
# ---------------------------------------------------------------------------

def t10_undated_not_in_daily():
    d = _new_dir()
    _write_raw_progress(d, {"default": [
        make_record("t1", submitted_at="2026-12-24T10:00:00+08:00"),
        make_record("t2", submitted_at="not-a-date"),
        make_record("t3", submitted_at="2026-12-23T10:00:00"),  # 无时区偏移
        make_record("t4", submitted_at=20261224),
    ]})
    _write_stories(d, {"story_f#v1": story_meta("story_f", 1)})
    srv, c = _start(d)
    try:
        status, body = c.report()
        assert status == 200, body
        assert body["overview"]["undated_attempts"] == 3, body["overview"]
        assert body["overview"]["attempts"] == 1
        assert [x["date"] for x in body["daily"]] == ["2026-12-24"], body["daily"]
    finally:
        _stop(srv)


# ---------------------------------------------------------------------------
# 11 写边界
# ---------------------------------------------------------------------------

def t11_no_writes():
    d = _new_dir()
    _write_raw_progress(d, {"default": [make_record("r1", score=2, wrong=(0,))]})
    _write_stories(d, {"story_f#v1": story_meta("story_f", 1, word_count=100)})
    _write_cache(d, {"w:default:story_f:1:0:orchard": {"source": "local"}})
    srv, c = _start(d)
    try:
        before = _snapshot(d)
        for q in ("", "days=7", "days=30", "child_id=default"):
            status, body = c.report(q)
            assert status == 200, body
        assert _snapshot(d) == before, "GET 报告不得创建或修改任何文件"
    finally:
        _stop(srv)


# ---------------------------------------------------------------------------
# 12 星星与 profile 同源
# ---------------------------------------------------------------------------

def t12_stars_match_profile():
    d = _new_dir()
    _write_raw_progress(d, {"default": [make_record("s1", score=3), make_record("s2", score=1, wrong=(0, 1))]})
    _write_stories(d, {"story_f#v1": story_meta("story_f", 1)})
    srv, c = _start(d)
    try:
        status, prof = c.call("GET", "/api/reading/profile?child_id=default")
        assert status == 200, prof
        for q in ("", "days=7", "days=30"):
            status, body = c.report(q)
            assert status == 200, body
            assert body["profile"]["stars"] == prof["stars"] == 4, (q, body["profile"], prof)
            assert body["profile"]["star_rule"] == prof["star_rule"]
            assert body["profile"]["avatar_id"] == prof["avatar_id"]
            assert body["notes"]["stars"]
    finally:
        _stop(srv)


# ---------------------------------------------------------------------------
# 15 无效时间戳的窗口口径 + 跨时区归一
# ---------------------------------------------------------------------------

def t15_undated_window_and_timezone():
    now = datetime.now(TZ)
    d = _new_dir()
    _write_raw_progress(d, {"default": [
        make_record("x1", submitted_at=_iso(now - timedelta(days=1))),
        make_record("x2", submitted_at=_iso(now - timedelta(days=20))),
        make_record("x3", submitted_at="bad-time"),
        make_record("x4", submitted_at="2026-12-01T10:00:00"),  # 无偏移
    ]})
    _write_stories(d, {"story_f#v1": story_meta("story_f", 1, word_count=100)})
    srv, c = _start(d)
    try:
        status, b7 = c.report("days=7")
        status_all, ball = c.report()
        assert status == 200 and status_all == 200
        # 无效时间不进任何窗口统计
        assert b7["overview"]["attempts"] == 1 and ball["overview"]["attempts"] == 2
        assert b7["overview"]["undated_attempts"] == 2
        assert ball["overview"]["undated_attempts"] == 2, "undated 不受 days 影响"
        assert len(b7["stories"]) == 1 and len(ball["stories"]) == 1
        assert len(b7["wrong_questions"]) == 0
        assert all(x["date"] != "bad-time" for x in ball["daily"])
    finally:
        _stop(srv)

    # 同一时刻不同时区偏移 → 同一个北京时间日期
    d2 = _new_dir()
    _write_raw_progress(d2, {"default": [
        make_record("z1", submitted_at="2026-12-20T23:30:00+08:00"),
        make_record("z2", submitted_at="2026-12-20T15:30:00+00:00"),   # = 23:30 +08:00
        make_record("z3", submitted_at="2026-12-20T10:30:00-05:00"),   # = 23:30 +08:00
    ]})
    _write_stories(d2, {"story_f#v1": story_meta("story_f", 1, word_count=100)})
    srv, c = _start(d2)
    try:
        status, body = c.report()
        assert status == 200, body
        assert body["overview"]["attempts"] == 3
        assert [x["date"] for x in body["daily"]] == ["2026-12-20"], body["daily"]
        assert body["daily"][0]["attempts"] == 3
    finally:
        _stop(srv)


# ---------------------------------------------------------------------------
# 16 故事聚合边界 + 身份/规范键校验
# ---------------------------------------------------------------------------

def t16_story_boundaries_and_identity():
    assert rr.STORY_ID_RE.pattern == rs.STORY_ID_RE.pattern, "STORY_ID_RE 必须与 reading_server 一致"

    d = _new_dir()
    _write_raw_progress(d, {"default": [
        make_record("k1", story_id="s1", story_version=1, score=1, wrong=(0, 1),
                    submitted_at="2026-12-20T10:00:00+08:00"),
        make_record("k2", story_id="s1", story_version=1, score=3,
                    submitted_at="2026-12-24T10:00:00+08:00", story_key=None),      # 缺失 → 回退
        make_record("k3", story_id="s1", story_version=1, score=2, wrong=(2,),
                    submitted_at="2026-12-22T10:00:00+08:00", story_key=""),        # 空串 → 回退
        make_record("k4", story_id="s1", story_version=2, score=3,
                    submitted_at="2026-12-21T10:00:00+08:00"),                      # 不同版本
    ]})
    _write_stories(d, {"s1#v1": story_meta("s1", 1, word_count=100),
                       "s1#v2": story_meta("s1", 2, word_count=50)})
    srv, c = _start(d)
    try:
        status, body = c.report()
        assert status == 200, body
        by_key = {s["story_key"]: s for s in body["stories"]}
        assert set(by_key) == {"s1#v1", "s1#v2"}, by_key
        v1 = by_key["s1#v1"]
        assert v1["attempts"] == 3
        assert v1["best_score"] == 3
        assert v1["last_score"] == 3 and v1["total"] == 3
        assert v1["first_submitted_at"] == "2026-12-20T10:00:00+08:00"
        assert v1["last_submitted_at"] == "2026-12-24T10:00:00+08:00"
        assert v1["word_count"] == 100
        assert by_key["s1#v2"]["attempts"] == 1 and by_key["s1#v2"]["word_count"] == 50
        # 重读只计一次词数；不同版本分别计
        assert body["overview"]["words_read"] == 150 and body["overview"]["partial"] is False
        assert body["overview"]["stories_read"] == 2
    finally:
        _stop(srv)

    # 身份 / 规范键非法 → 500 records_corrupt（t07 已覆盖大部分，此处再验 story_key 类型与不一致）
    for label, patch in [
        ("story_key_int", lambda r: r.update(story_key=123)),
        ("story_key_list", lambda r: r.update(story_key=["s1#v1"])),
        ("story_key_mismatch", lambda r: r.update(story_key="s1#v2")),
        ("story_id_empty", lambda r: r.update(story_id="")),
        ("story_version_zero", lambda r: r.update(story_version=0)),
        ("story_version_negative", lambda r: r.update(story_version=-2)),
    ]:
        record = make_record("q1", story_id="s1", story_version=1)
        patch(record)
        d2 = _new_dir()
        _write_raw_progress(d2, {"default": [record]})
        _write_stories(d2, {"s1#v1": story_meta("s1", 1)})
        srv, c = _start(d2)
        try:
            status, body = c.report()
            assert status == 500, f"{label}: {status} {body}"
            assert body.get("error", {}).get("code") == "records_corrupt", (label, body)
        finally:
            _stop(srv)


# ---------------------------------------------------------------------------
# 17 讲解缓存专项
# ---------------------------------------------------------------------------

def t17_explain_cache_matrix():
    assert rr.CACHE_SCHEMA_VERSION == reading_explain.CACHE_SCHEMA_VERSION, "缓存 schema 版本必须与 B1 一致"

    def seed(d: Path) -> None:
        _write_raw_progress(d, {"default": [make_record("y1", score=3)]})
        _write_stories(d, {"story_f#v1": story_meta("story_f", 1, word_count=100)})

    # 正常
    d = _new_dir()
    seed(d)
    _write_cache(d, {
        "w:default:story_f:1:0:orchard": {"source": "local"},
        "w:default:story_f:1:5:Orchard": {"source": "local"},
        "s:default:story_f:1:2": {"source": "local"},
    })
    srv, c = _start(d)
    try:
        status, body = c.report()
        assert status == 200, body
        ex = body["explain"]
        assert ex["available"] is True and ex["reason"] == ""
        assert ex["word_lookups"] == 2 and ex["sentence_explains"] == 1
        assert ex["ignored_keys"] == 0
    finally:
        _stop(srv)

    # 文件不存在
    d = _new_dir()
    seed(d)
    srv, c = _start(d)
    try:
        status, body = c.report()
        assert status == 200, body
        ex = body["explain"]
        assert ex["available"] is True and ex["word_lookups"] == 0
        assert ex["sentence_explains"] == 0 and ex["top_words"] == [] and ex["ignored_keys"] == 0
        assert not (d / CACHE_PATH).exists(), "不得创建缓存文件"
    finally:
        _stop(srv)

    # 损坏矩阵：JSON 损坏 / schema_version 错误 / entries 类型错误 / 值类型错误
    for label, writer in [
        ("json_corrupt", lambda p: p.write_text("{oops", encoding="utf-8")),
        ("schema_wrong", lambda p: _write_json(p, {"schema_version": 99, "entries": {}})),
        ("schema_bool", lambda p: _write_json(p, {"schema_version": True, "entries": {}})),
        ("entries_not_dict", lambda p: _write_json(p, {"schema_version": 1, "entries": []})),
        ("value_not_dict", lambda p: _write_json(p, {"schema_version": 1, "entries": {"w:default:a:1:0:x": "s"}})),
        ("root_not_dict", lambda p: _write_json(p, [1, 2, 3])),
    ]:
        d = _new_dir()
        seed(d)
        writer(d / CACHE_PATH)
        before = (d / CACHE_PATH).read_bytes()
        srv, c = _start(d)
        try:
            status, body = c.report()
            assert status == 200, (label, body)
            ex = body["explain"]
            assert ex["available"] is False and ex["reason"] == "explain_cache_corrupt", (label, ex)
            assert ex["word_lookups"] is None and ex["top_words"] is None, (label, ex)
            assert body["overview"]["attempts"] == 1, (label, body["overview"])
            assert (d / CACHE_PATH).read_bytes() == before, f"{label}: 缓存文件字节被改动"
        finally:
            _stop(srv)

    # 其他孩子缓存键混入：不泄漏、不计入 ignored_keys
    d = _new_dir()
    seed(d)
    _write_cache(d, {
        "w:default:story_f:1:0:orchard": {"source": "local"},
        "w:kidB:story_f:1:0:harbor": {"source": "local"},
        "w:kidB:story_f:1:1:harbor": {"source": "local"},
        "s:kidB:story_f:1:0": {"source": "local"},
        "w:default:bad": {"source": "local"},
    })
    srv, c = _start(d)
    try:
        status, body = c.report()
        assert status == 200, body
        ex = body["explain"]
        assert ex["word_lookups"] == 1 and ex["sentence_explains"] == 0
        assert ex["ignored_keys"] == 1
        assert [t["word"] for t in ex["top_words"]] == ["orchard"]
        assert "harbor" not in json.dumps(body, ensure_ascii=False)
    finally:
        _stop(srv)


# ---------------------------------------------------------------------------
# 18 查词统计口径
# ---------------------------------------------------------------------------

def t18_lookup_counting():
    d = _new_dir()
    _write_raw_progress(d, {"default": [make_record("l1", score=3)]})
    _write_stories(d, {"story_f#v1": story_meta("story_f", 1, word_count=100)})
    _write_cache(d, {
        "w:default:s1:1:0:Orchard": {"source": "local"},
        "w:default:s1:1:7:orchard": {"source": "local"},
        "w:default:s2:1:0:ORCHARD": {"source": "local"},
        "w:default:s1:1:3:harbor": {"source": "local"},
        "w:default:s1:1:4:harbor": {"source": "local"},
        "w:default:s1:1:5:harbor": {"source": "local"},
        "w:default:s1:1:6:meadow": {"source": "local"},
        "w:default:s1:1:8:  Orchard  ": {"source": "local"},
        "w:default:s1:1:9:": {"source": "local"},       # 词为空 → ignored
        "w:default:s1:x:0:bad": {"source": "local"},    # version 非数字 → ignored
        "w:default:bad": {"source": "local"},           # 段数不足 → ignored
        "w:kidB:s1:1:0:orchard": {"source": "local"},
        "s:default:s1:1:0": {"source": "local"},
        "s:default:s1:1:1": {"source": "local"},
    })
    srv, c = _start(d)
    try:
        status, body = c.report()
        assert status == 200, body
        ex = body["explain"]
        # 同一词在不同故事 / 不同位置按缓存键分别计条目数
        assert ex["word_lookups"] == 8, ex
        assert ex["sentence_explains"] == 2, ex
        assert ex["ignored_keys"] == 3, ex
        # top_words 按标准化 word 聚合
        assert ex["top_words"][0] == {"word": "orchard", "count": 4}, ex["top_words"]
        assert ex["top_words"][1] == {"word": "harbor", "count": 3}, ex["top_words"]
        assert ex["top_words"][2] == {"word": "meadow", "count": 1}, ex["top_words"]
        assert len(ex["top_words"]) == 3
        assert "kidB" not in json.dumps(body, ensure_ascii=False)
    finally:
        _stop(srv)


# ---------------------------------------------------------------------------
# 19 规模测试（1000 条）
# ---------------------------------------------------------------------------

def t19_scale_1000():
    d = _new_dir()
    base = datetime.now(TZ) - timedelta(hours=1000)
    records = []
    expected_correct = 0
    expected_total = 0
    for i in range(1000):
        story_id = f"s{i % 20}"
        score = i % 4
        wrong = tuple(j for j in range(3) if j >= score)
        records.append(make_record(f"big{i:04d}", story_id=story_id, story_version=1, score=score,
                                   wrong=wrong,
                                   submitted_at=_iso(base + timedelta(hours=i))))
        expected_correct += score
        expected_total += 3
    _write_raw_progress(d, {"default": records})
    _write_stories(d, {f"s{k}#v1": story_meta(f"s{k}", 1, word_count=100 + k) for k in range(20)})
    srv, c = _start(d)
    try:
        t0 = time.perf_counter()
        status, body = c.report()
        elapsed = time.perf_counter() - t0
        assert status == 200, body
        ov = body["overview"]
        assert ov["attempts"] == 1000, ov
        assert ov["correct"] == expected_correct and ov["total"] == expected_total
        assert ov["accuracy"] == round(expected_correct / expected_total, 4)
        assert ov["stories_read"] == 20
        assert ov["words_read"] == sum(100 + k for k in range(20))
        assert ov["partial"] is False
        assert len(body["stories"]) == 20
        assert len(body["daily"]) >= 1
        print(f"    [19] 1000 条报告耗时 {elapsed:.3f}s（仅记录，不设门槛）")
    finally:
        _stop(srv)


# ---------------------------------------------------------------------------
# 13 前端：报告视图渲染 + 三档窗口 + 错误路径 + 缓存损坏提示 + 打印规则
# ---------------------------------------------------------------------------

FRONTEND_REPORT_SCRIPT = r"""
import assert from "node:assert/strict";
import fs from "node:fs";
import vm from "node:vm";

const code = fs.readFileSync(process.env.APP_JS, "utf8");

function makeElement() {
  return {
    innerHTML: "",
    textContent: "",
    classList: { remove() {}, add() {} },
    listeners: {},
    addEventListener(type, fn) { this.listeners[type] = fn; },
  };
}
const app = makeElement();
const modeBadge = makeElement();
const brandHome = makeElement();
const root = {
  attrs: {},
  dataset: {},
  setAttribute(name, value) { this.attrs[name] = String(value); },
  getAttribute(name) { return this.attrs[name]; },
};
const ctx = vm.createContext({
  document: {
    documentElement: root,
    getElementById(id) {
      if (id === "app") return app;
      if (id === "modeBadge") return modeBadge;
      if (id === "brandHome") return brandHome;
      throw new Error("unexpected id " + id);
    },
  },
  window: { crypto: { randomUUID: () => "att-fixed-uuid-12345678" }, addEventListener() {} },
  AbortSignal: { timeout: () => ({}) },
  fetch: () => Promise.reject(new Error("fetch not expected at load")),
  console, setTimeout, clearTimeout,
});
vm.runInContext(code, ctx);

const payload = {
  ok: true,
  child_id: "default",
  window: { days: 7, since: "2026-12-17T20:00:00+08:00", until: "2026-12-24T20:00:00+08:00" },
  notes: {
    undated: "时间无效的记录不计入任何窗口统计，单列在 undated_attempts，且不受 days 影响",
    explain: "查词与讲解为累计值，缓存无时间信息，不受 days 影响",
    stars: "星星为累计值，不受 days 影响",
  },
  profile: { avatar_id: "scholar_1", theme_id: "paper", companion_id: "owl", stars: 12, star_rule: "每答对 1 题得 1 颗星" },
  overview: {
    attempts: 9, correct: 21, total: 27, accuracy: 0.7778, stories_read: 4, words_read: 512,
    partial: false, last_submitted_at: "2026-12-24T18:40:00+08:00",
    undated_attempts: 1, future_attempts: 0,
  },
  daily: [
    { date: "2026-12-23", attempts: 3, correct: 8, total: 9 },
    { date: "2026-12-24", attempts: 2, correct: 5, total: 6 },
  ],
  stories: [
    { story_key: "s1#v1", story_title: "桃园初遇", scene_id: "taoyuan", attempts: 3, best_score: 3,
      last_score: 2, total: 3, first_submitted_at: "2026-12-20T10:00:00+08:00",
      last_submitted_at: "2026-12-24T18:40:00+08:00", word_count: 128 },
  ],
  wrong_questions: [
    { story_key: "s1#v1", question_id: "q2", question_text: "刘备最先遇到谁？", wrong_count: 2,
      answered_count: 3, last_selected_option: "B", correct_option: "A" },
  ],
  explain: {
    available: true, reason: "", note: "累计值，缓存无时间信息",
    word_lookups: 14, sentence_explains: 5,
    top_words: [{ word: "orchard", count: 3 }], ignored_keys: 0,
  },
};

let lastRequest = null;
ctx.fetch = (url, options) => {
  lastRequest = { url: String(url), options };
  return Promise.resolve({ ok: true, status: 200, json: async () => payload });
};

// 1) 打开报告视图：概览 / 趋势 / 故事 / 错题 / 查词 全部渲染
vm.runInContext(`state.view = "report"; state.report = { loaded: false, days: null, data: null, error: "" };`, ctx);
await vm.runInContext(`openReport(null)`, ctx);
assert.match(lastRequest.url, /\/api\/reading\/report/);
assert.equal(vm.runInContext("state.report.loaded", ctx), true);
assert.match(app.innerHTML, /data-report-view/);
assert.match(app.innerHTML, /家长报告/);
assert.match(app.innerHTML, /阅读次数/);
assert.match(app.innerHTML, /9/);
assert.match(app.innerHTML, /桃园初遇/);
assert.match(app.innerHTML, /刘备最先遇到谁？/);
assert.match(app.innerHTML, /orchard/);
assert.match(app.innerHTML, /时间无效的记录不计入任何窗口统计/);
assert.match(app.innerHTML, /累计值/);
assert.match(app.innerHTML, /report-bar/);
assert.doesNotMatch(app.innerHTML, /<input type="radio"/);

// 2) 三档窗口切换：全部 / 7 天 / 30 天
for (const days of [null, 7, 30]) {
  await vm.runInContext(`openReport(${days === null ? "null" : days})`, ctx);
  if (days === null) {
    assert.doesNotMatch(lastRequest.url, /days=/);
  } else {
    assert.match(lastRequest.url, new RegExp("days=" + days));
  }
}

// 3) 错误路径：错误可见、可重试、不抛错
ctx.fetch = () => Promise.reject(new TypeError("simulated network failure"));
await vm.runInContext(`openReport(7)`, ctx);
assert.ok(vm.runInContext("state.report.error", ctx));
assert.match(app.innerHTML, /report-error/);

// 4) 讲解缓存损坏：显示损坏提示，不显示 0
ctx.fetch = (url, options) => {
  lastRequest = { url: String(url), options };
  const bad = JSON.parse(JSON.stringify(payload));
  bad.explain = {
    available: false, reason: "explain_cache_corrupt", note: payload.notes.explain,
    word_lookups: null, sentence_explains: null, top_words: null, ignored_keys: null,
  };
  return Promise.resolve({ ok: true, status: 200, json: async () => bad });
};
await vm.runInContext(`openReport(7)`, ctx);
assert.match(app.innerHTML, /讲解缓存已损坏/);
assert.doesNotMatch(app.innerHTML, /查词 0 次/);

// 5) 服务端返回的任意 HTML 不会作为标签插入
ctx.fetch = (url, options) => {
  const evil = JSON.parse(JSON.stringify(payload));
  evil.stories[0].story_title = "<img src=x onerror=alert(1)>";
  evil.wrong_questions[0].question_text = "<script>alert(1)</script>";
  return Promise.resolve({ ok: true, status: 200, json: async () => evil });
};
await vm.runInContext(`openReport(7)`, ctx);
assert.doesNotMatch(app.innerHTML, /<img src=x/);
assert.doesNotMatch(app.innerHTML, /<script>alert/);
assert.match(app.innerHTML, /&lt;img src=x/);

console.log("FRONTEND REPORT: 5/5 PASSED");
"""


def t13_frontend_report():
    css = (HERE / "frontend" / "styles.css").read_text(encoding="utf-8")
    assert "@media print" in css, "缺少 @media print 规则"
    assert re.search(r"@media print\s*\{", css), "@media print 规则格式异常"
    assert ".report-" in css, "缺少报告视图样式"
    js = (HERE / "frontend" / "app.js").read_text(encoding="utf-8")
    assert "openReport" in js and "data-report-view" in js, "前端缺少报告视图入口"
    for bad in ("https://cdn", "unpkg.com", "jsdelivr", "googleapis"):
        assert bad not in js and bad not in css, f"不得引入外部资源：{bad}"

    with tempfile.TemporaryDirectory() as tmp:
        script = Path(tmp) / "frontend_report_test.mjs"
        script.write_text(FRONTEND_REPORT_SCRIPT, encoding="utf-8")
        proc = subprocess.run(["node", str(script)], cwd=str(HERE), capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=300,
                              env={**os.environ, "APP_JS": str(HERE / "frontend" / "app.js")})
        out = (proc.stdout or "") + "\n" + (proc.stderr or "")
        assert proc.returncode == 0, f"frontend report test exit={proc.returncode}\n{out[-2500:]}"
        assert "FRONTEND REPORT: 5/5 PASSED" in out, out[-1500:]

    _run_suite(["node", "frontend_submit_lock_test.mjs"],
               ["FRONTEND SUBMIT LOCK: 3/3 PASSED"], "frontend submit lock")


# ---------------------------------------------------------------------------
# 14 冻结哈希 + 全部回归（B1 / G 冻结记录必须逐字节恢复）
# ---------------------------------------------------------------------------

def _build_baseline() -> dict:
    g = _read_json(G_HASHES)
    base = {}
    for rel, info in g.get("unchanged_files", {}).items():
        base[rel] = info["current"]
    for rel, info in g.get("modified_files", {}).items():
        base[rel] = info["current"]
    for rel, info in g.get("new_files", {}).items():
        base[rel] = info["current"]
    return base


def t14_frozen_hashes_and_regression():
    baseline = _build_baseline()
    assert len(baseline) == 41, len(baseline)
    unchanged = {}
    modified = {}
    for rel, old in baseline.items():
        path = HERE / rel
        assert path.exists(), f"基线文件缺失：{rel}"
        cur = _hash_file(path)
        if rel in MODIFIED_FILES:
            assert cur != old, f"{rel} 应已按 F 授权变更"
            modified[rel] = {"baseline": old, "current": cur}
        else:
            assert cur == old, f"冻结文件被改动：{rel}\n基线 {old}\n当前 {cur}"
            unchanged[rel] = {"baseline": old, "current": cur}
    assert set(modified) == set(MODIFIED_FILES), modified
    assert len(unchanged) == 38, len(unchanged)

    new_files = {}
    for rel in NEW_FILES:
        path = HERE / rel
        assert path.exists(), f"新增文件缺失：{rel}"
        new_files[rel] = {"current": _hash_file(path)}

    payload = {
        "baseline_source": ["docs/phase2-g/frozen_hashes.json"],
        "baseline_sha": "6edbc116d935af2e5ca0e10146c6c6c4336b952f",
        "unchanged_count": len(unchanged),
        "modified_files": modified,
        "new_files": new_files,
        "unchanged_files": unchanged,
        "notes": ("F 基线 = G 冻结状态（41 项）；docs/phase2-g/frozen_hashes.json 与 "
                  "docs/phase2-b1/frozen_hashes.json 保持原样不覆盖。"
                  "reading_profile.json 与 reading_explain_cache.json 同为派生文件："
                  "此处记录的是仓库内空骨架哈希，运行时会被真实内容覆盖，属预期变化。"),
    }
    _write_json(F_HASHES, payload)

    b1_before = B1_HASHES.read_bytes()
    g_before = G_HASHES.read_bytes()
    try:
        # 顺序必须是先 G 后 B1：B1 验收会按当前工作区重写 docs/phase2-b1/frozen_hashes.json，
        # 而 G 的基线正是从该文件读取「B1 之后」的哈希；若先跑 B1，G 会把含 F 改动的
        # 当前哈希当成 B1 基线，从而误判「应已按 G 授权变更」。G 不写 B1 记录，顺序调换安全。
        _run_suite([sys.executable, "acceptance_d2_6_g.py"], ["D2-6-G RESULT: 15/15 PASSED"], "G")
        _run_suite([sys.executable, "acceptance_d2_6_b1.py"], ["D2-6-B1 RESULT: 13/13 PASSED"], "B1")
    finally:
        if not B1_HASHES.exists() or B1_HASHES.read_bytes() != b1_before:
            B1_HASHES.write_bytes(b1_before)
        if not G_HASHES.exists() or G_HASHES.read_bytes() != g_before:
            G_HASHES.write_bytes(g_before)
    assert B1_HASHES.read_bytes() == b1_before, "B1 冻结记录被改动"
    assert G_HASHES.read_bytes() == g_before, "G 冻结记录被改动"

    _run_suite([sys.executable, "acceptance_d2_5_2.py"], ["D2-5-2 RESULT: 18/18 PASSED"], "D2-5-2")
    _run_suite([sys.executable, "acceptance_d2_5_3.py"], ["D2-5-3 RESULT: 15/15 PASSED"], "D2-5-3")
    _run_suite(["node", "frontend_submit_lock_test.mjs"],
               ["FRONTEND SUBMIT LOCK: 3/3 PASSED"], "frontend submit lock")
    _run_suite([sys.executable, "acceptance_d2_4.py"],
               ["OFFLINE_STATIC: PASS", "OFFLINE_REGRESSION: PASS", "OFFLINE: PASS",
                "LIVE: SKIPPED", "D2-4-S4: OFFLINE PASS / LIVE PENDING"], "D2-4 offline")
    _run_suite([sys.executable, "acceptance_d2_5_4.py"], ["D2-5-4 RESULT: 8/8 PASSED"], "D2-5-4")


# ---------------------------------------------------------------------------

def main():
    backend_only = "--backend-only" in sys.argv
    check("01_empty_data", t01_empty_data)
    check("02_aggregation", t02_aggregation)
    check("03_window_filter", t03_window_filter)
    check("04_illegal_days", t04_illegal_days)
    check("05_two_children_isolated", t05_two_children_isolated)
    check("06_unknown_child", t06_unknown_child)
    check("07_records_corrupt", t07_records_corrupt)
    check("08_explain_cache_corrupt_degrades", t08_explain_cache_corrupt_degrades)
    check("09_story_meta_missing_or_illegal", t09_story_meta_missing_or_illegal)
    check("10_undated_not_in_daily", t10_undated_not_in_daily)
    check("11_no_writes", t11_no_writes)
    check("12_stars_match_profile", t12_stars_match_profile)
    check("15_undated_window_and_timezone", t15_undated_window_and_timezone)
    check("16_story_boundaries_and_identity", t16_story_boundaries_and_identity)
    check("17_explain_cache_matrix", t17_explain_cache_matrix)
    check("18_lookup_counting", t18_lookup_counting)
    check("19_scale_1000", t19_scale_1000)
    if backend_only:
        print(f"D2-6-F BACKEND: {len(results)}/17 PASSED")
        return
    check("13_frontend_report", t13_frontend_report)
    check("14_frozen_hashes_and_regression", t14_frozen_hashes_and_regression)
    print(f"D2-6-F RESULT: {len(results)}/19 PASSED")


if __name__ == "__main__":
    main()
