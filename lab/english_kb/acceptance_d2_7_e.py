#!/usr/bin/env python3
"""第二阶段 E 诊断与补弱验收（E01–E19 + 前端附加验证 FE1–FE4）。

范围：单词训练诊断（严格只读 GET）、补弱重练（复用第一阶段 redo 的两个 POST）与前端界面层。
设计基线：PHASE2_E_DESIGN.md v3（镜像固定 SHA eaf99f4f4a9b8a7a221315674c59fe1eb35291e7，GPT 已授权实现）。

用法：
    python acceptance_d2_7_e.py                 # 全量（E01–E19 + FE1–FE4，含冻结哈希与回归）
    python acceptance_d2_7_e.py --frontend-only  # 只跑静态与前端项（E11 + FE1–FE4）
    python acceptance_d2_7_e.py --backend-only   # 只跑服务端契约项（E01–E10、E13–E19）
"""
from __future__ import annotations

import hashlib
import json
import os
import random
import re
import subprocess
import sys
import tempfile
import threading
import urllib.error
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import kb as kb_mod  # noqa: E402
import reading_diagnosis  # noqa: E402
import reading_listening  # noqa: E402
import reading_server  # noqa: E402
import training  # noqa: E402

B1_HASHES = HERE / "docs" / "phase2-b1" / "frozen_hashes.json"
G_HASHES = HERE / "docs" / "phase2-g" / "frozen_hashes.json"
F_HASHES = HERE / "docs" / "phase2-f" / "frozen_hashes.json"
A_HASHES = HERE / "docs" / "phase2-a" / "frozen_hashes.json"
D_HASHES = HERE / "docs" / "phase2-d" / "frozen_hashes.json"
C_HASHES = HERE / "docs" / "phase2-c" / "frozen_hashes.json"
E_HASHES = HERE / "docs" / "phase2-e" / "frozen_hashes.json"

MODIFIED_FILES = ["frontend/app.js", "frontend/styles.css", "reading_server.py"]
NEW_FILES = ["reading_diagnosis.py", "acceptance_d2_7_e.py", "docs/phase2-e/frozen_hashes.json"]
# C 听力训练正式冻结版本（E 的唯一基线来源）的镜像固定 SHA
C_FROZEN_SHA = "f9f438a8eef271c1c322ac3f930e9c9d05a952f7"
D1_FROZEN_SHA = "82b56a1ace9e857ac6e8a1b123d3ed76a36c7eb1"

WORDS = [("apple", "苹果", "n"), ("banana", "香蕉", "n"), ("castle", "城堡", "n"),
         ("harbor", "港口", "n"), ("river", "河流", "n")]
TZ = training.load_timezone("Asia/Shanghai")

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


def _code_only(src: str) -> str:
    """去掉注释与文档字符串，只留代码（用于静态断言）。"""
    out = []
    for line in src.splitlines():
        if line.strip().startswith("#"):
            continue
        out.append(line)
    return re.sub(r'"""[\s\S]*?"""', "", "\n".join(out))


def _run_suite(cmd: list[str], markers: list[str], label: str) -> None:
    proc = subprocess.run(cmd, cwd=str(HERE), capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=3600)
    out = (proc.stdout or "") + "\n" + (proc.stderr or "")
    assert proc.returncode == 0, f"{label} exit={proc.returncode}\n{out[-2500:]}"
    for marker in markers:
        assert marker in out, f"{label} missing marker {marker!r}\n{out[-2000:]}"


def _run_suite_protected(cmd: list[str], markers: list[str], label: str, snaps: list) -> None:
    """每个回归套件跑完立即把各阶段冻结记录逐字节恢复。"""
    try:
        _run_suite(cmd, markers, label)
    finally:
        for path, blob in snaps:
            if not path.exists() or path.read_bytes() != blob:
                path.write_bytes(blob)


# ---------------------------------------------------------------------------
# 夹具（真实 HTTP，临时训练数据目录）
# ---------------------------------------------------------------------------

def _make_kb(words):
    k = kb_mod.KnowledgeBase()
    k.add_words([{"word": w, "meaning": m, "pos": p} for w, m, p in words], source="test")
    k.confirm_words([w for w, _, _ in words])
    return k


def _today():
    return datetime.now(TZ).date()


def _rec(aid, qid, word, qtype, correct, day, *, mode="regular", child="default", logged=True):
    return {
        "attempt_id": aid, "qid": qid, "session_id": "s-" + aid, "child_id": child,
        "word_id": word, "question_type": qtype, "mode": mode,
        "phase": "redo" if mode == "redo" else "new",
        "question": "q", "options": None, "correct_option_id": None, "expected_answer": ["x"],
        "user_answer": "x", "is_correct": bool(correct), "score": 1.0 if correct else 0.0,
        "answered_at": f"{day}T10:00:00+08:00", "training_date": day,
        "review_interval_before": 0, "review_interval_after": 0,
        "due_date_before": None, "due_date_after": None, "streak_after": 0,
        "wrong_count_after": 0, "duplicate": False, "logged": bool(logged),
    }


def _word_state(**kw):
    base = {"status": "learning", "consecutive_correct": 0, "interval_level": -1,
            "review_interval_days": 0, "due_date": None, "wrong_count": 0,
            "last_wrong_at": None, "last_wrong_date": None, "last_answered_at": None,
            "last_advance_date": None, "needs_redo": False,
            "total_attempts": 0, "correct_attempts": 0}
    base.update(kw)
    return base


class Env:
    def __init__(self, words=WORDS, *, progress=None, unverified=(), max_redo=20):
        self.words = list(words)
        self.dir = Path(tempfile.mkdtemp(prefix="e_accept_"))
        meanings = {}
        for w, m, p in words:
            meanings[w] = {"meanings": [m], "accepted_answers": [m], "part_of_speech": p,
                           "source": "test_parent", "verified": w not in unverified}
        (self.dir / "training_meanings.json").write_text(
            json.dumps(meanings, ensure_ascii=False), encoding="utf-8")
        (self.dir / "training_config.json").write_text(json.dumps({
            "schema_version": 1, "daily_new_word_target": 5, "intervals_days": [1, 3, 7, 14],
            "timezone": "Asia/Shanghai", "max_redo_per_day": max_redo,
            "question_types": ["en_to_zh", "zh_to_en", "audio_choice", "cloze"],
        }, ensure_ascii=False), encoding="utf-8")
        (self.dir / "reading_stories.json").write_text(
            json.dumps({"schema_version": 1, "stories": {}}, ensure_ascii=False), encoding="utf-8")
        (self.dir / "practice_log.jsonl").write_text("", encoding="utf-8")
        if progress is not None:
            (self.dir / "progress.json").write_text(
                json.dumps(progress, ensure_ascii=False), encoding="utf-8")
        self.server = reading_server.create_server(self.dir, mode="fake", port=0)
        kb_factory = lambda: _make_kb(self.words)  # noqa: E731
        self.server.diagnosis_service = reading_diagnosis.DiagnosisService(
            kb_factory=kb_factory,
            meanings_path=self.dir / "training_meanings.json",
            progress_path=self.dir / "progress.json",
            log_path=self.dir / "practice_log.jsonl",
            config_path=self.dir / "training_config.json",
            lock=self.server.listening_lock,
        )
        self.server.listening_service = reading_listening.ListeningService(
            kb_factory=kb_factory,
            meanings_path=self.dir / "training_meanings.json",
            progress_path=self.dir / "progress.json",
            log_path=self.dir / "practice_log.jsonl",
            config_path=self.dir / "training_config.json",
            lock=self.server.listening_lock,
            rng=random.Random(20261225),
        )
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"

    # -- HTTP --
    def _call(self, method: str, path: str, payload=None):
        data = None if payload is None else json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(self.base + path, data=data, method=method,
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            raw = e.read().decode("utf-8")
            try:
                return e.code, json.loads(raw)
            except json.JSONDecodeError:
                return e.code, {"raw": raw}

    def diag(self, child="default", days=30):
        return self._call("GET", f"/api/reading/diagnosis?child_id={child}&days={days}")

    def remedy_next(self, word, child="default", days=30):
        return self._call("POST", f"/api/reading/remedy/next?child_id={child}&days={days}",
                          {"word_id": word})

    def remedy_answer(self, body, child="default"):
        return self._call("POST", f"/api/reading/remedy/answer?child_id={child}", body)

    def listening_next(self, child="default"):
        return self._call("POST", f"/api/reading/listening/next?child_id={child}")

    def listening_answer(self, body, child="default"):
        return self._call("POST", f"/api/reading/listening/answer?child_id={child}", body)

    # -- 落盘观察（黑盒） --
    def progress(self) -> dict:
        p = self.dir / "progress.json"
        if not p.exists():
            return {"children": {}}
        return json.loads(p.read_text(encoding="utf-8"))

    def ns(self, child="default") -> dict:
        return self.progress().get("children", {}).get(child, {})

    def log_lines(self) -> int:
        p = self.dir / "practice_log.jsonl"
        if not p.exists():
            return 0
        return len([ln for ln in p.read_text(encoding="utf-8").splitlines() if ln.strip()])

    def reading_records_bytes(self) -> bytes:
        p = self.dir / "reading_progress.json"
        return p.read_bytes() if p.exists() else b""

    def close(self):
        try:
            self.server.shutdown()
            self.server.server_close()
        except Exception:
            pass


def _progress(children: dict) -> dict:
    out = {}
    for child, data in children.items():
        out[child] = {
            "words": data.get("words", {}),
            "daily": data.get("daily", {}),
            "attempts": data.get("attempts", {}),
            "sessions": data.get("sessions", {}),
            "questions": data.get("questions", {}),
        }
    return {"schema_version": 1, "children": out}


def _seed_redo(attempts: dict, count: int, day: str, *, child="default", prefix="seed"):
    for i in range(count):
        aid = f"att-{prefix}-{i:04d}"
        attempts[aid] = _rec(aid, f"qid-{prefix}-{i:04d}", "apple", "en_to_zh", True, day,
                             mode="redo", child=child)


def _error_code(body) -> str:
    return (body.get("error") or {}).get("code") or ""


# ---------------------------------------------------------------------------
# E01 / E13 / E14：诊断严格只读
# ---------------------------------------------------------------------------

def _readonly_env():
    today = _today().isoformat()
    attempts = {
        "a1": _rec("a1", "q1", "castle", "en_to_zh", False, today),
        "a2": _rec("a2", "q2", "castle", "en_to_zh", True, today),
        # logged=False 且日志缺行：诊断必须照常统计，且不得补写日志
        "a3": _rec("a3", "q3", "harbor", "zh_to_en", False, today, logged=False),
    }
    words = {"castle": _word_state(total_attempts=5, correct_attempts=1, wrong_count=4)}
    return Env(progress=_progress({"default": {"words": words, "attempts": attempts}})), attempts


def t01_diagnosis_strictly_readonly():
    env, _ = _readonly_env()
    try:
        before = {p.name: p.read_bytes() for p in (env.dir / "progress.json", env.dir / "practice_log.jsonl")}
        status, body = env.diag()
        assert status == 200 and body.get("ok") is True, body
        after = {p.name: p.read_bytes() for p in (env.dir / "progress.json", env.dir / "practice_log.jsonl")}
        assert before == after, "诊断 GET 不得改动 progress 与 practice_log"
        assert body["overview"]["attempts"] == 3, body["overview"]
    finally:
        env.close()


def t13_diagnosis_never_builds_trainer():
    env, _ = _readonly_env()
    original = training.WordTrainer.__init__

    def _forbidden(self, *args, **kwargs):  # noqa: ANN001
        raise AssertionError("诊断 GET 不得创建 WordTrainer")

    try:
        before = {p.name: p.read_bytes() for p in (env.dir / "progress.json", env.dir / "practice_log.jsonl")}
        training.WordTrainer.__init__ = _forbidden
        status, body = env.diag()
        assert status == 200 and body.get("ok") is True, body
        after = {p.name: p.read_bytes() for p in (env.dir / "progress.json", env.dir / "practice_log.jsonl")}
        assert before == after, "诊断不得触发 _recover_pending_log 写盘"
        assert env.log_lines() == 0, "logged=False 的记录不得被诊断补写进日志"
    finally:
        training.WordTrainer.__init__ = original
        env.close()


def t14_stats_from_progress_even_if_log_missing():
    env, attempts = _readonly_env()
    try:
        status, body = env.diag()
        assert status == 200, body
        assert body["overview"]["attempts"] == len(attempts), body["overview"]
        zh = [t for t in body["question_types"] if t["question_type"] == "zh_to_en"][0]
        assert zh["attempts"] == 1, zh  # 该记录只在 progress 里，日志缺行
        assert env.log_lines() == 0
    finally:
        env.close()


# ---------------------------------------------------------------------------
# E02 / E05：弱项阈值与三态
# ---------------------------------------------------------------------------

def _boundary_env():
    today = _today().isoformat()
    attempts = {}
    # en_to_zh：5 次 3 对 → 恰好 0.6 → 不算弱
    for i, ok in enumerate([True, True, True, False, False]):
        aid = f"e{i}"
        attempts[aid] = _rec(aid, f"qe{i}", "apple", "en_to_zh", ok, today)
    # zh_to_en：5 次 2 对 → 0.4 → 弱题型
    for i, ok in enumerate([True, True, False, False, False]):
        aid = f"z{i}"
        attempts[aid] = _rec(aid, f"qz{i}", "banana", "zh_to_en", ok, today)
    # audio_choice：4 次 0 对 → 样本不足，不判弱
    for i in range(4):
        aid = f"a{i}"
        attempts[aid] = _rec(aid, f"qa{i}", "castle", "audio_choice", False, today)
    words = {
        "apple": _word_state(total_attempts=5, correct_attempts=3),      # 恰好 0.6 → 不弱
        "banana": _word_state(total_attempts=5, correct_attempts=2),    # 0.4 → 统计弱词
        "castle": _word_state(total_attempts=4, correct_attempts=0),    # 样本不足 → 不弱
        "harbor": _word_state(total_attempts=5, correct_attempts=0),    # 0.0 → 统计弱词
        "river": _word_state(needs_redo=True),                          # 即时补弱词（无样本）
    }
    return Env(progress=_progress({"default": {"words": words, "attempts": attempts}}))


def t02_weak_rules_and_boundaries():
    env = _boundary_env()
    try:
        status, body = env.diag()
        assert status == 200, body
        weak = {w["word_id"]: w for w in body["weak_words"]}
        assert set(weak) == {"banana", "harbor", "river"}, sorted(weak)
        assert weak["river"]["reason"] == "needs_redo"
        assert weak["banana"]["reason"] == "low_accuracy"
        assert weak["harbor"]["reason"] == "low_accuracy"
        assert "apple" not in weak and "castle" not in weak
        types = {t["question_type"]: t for t in body["question_types"]}
        assert types["en_to_zh"]["sample_sufficient"] is True
        assert types["en_to_zh"]["accuracy"] == 0.6
        assert types["en_to_zh"]["weak"] is False, "恰好 0.6 不算弱项"
        assert types["zh_to_en"]["weak"] is True
        assert types["audio_choice"]["sample_sufficient"] is False
        assert types["audio_choice"]["weak"] is False, "样本不足不判弱"
    finally:
        env.close()


def t05_three_states_distinguishable():
    env = _boundary_env()
    try:
        status, body = env.diag()
        assert status == 200, body
        types = {t["question_type"]: t for t in body["question_types"]}
        assert types["cloze"]["attempts"] == 0
        assert types["cloze"]["accuracy"] is None, "无样本必须是 null"
        assert types["audio_choice"]["accuracy"] == 0.0
        assert types["audio_choice"]["sample_sufficient"] is False, "样本不足"
        assert types["zh_to_en"]["accuracy"] == 0.4
        assert types["zh_to_en"]["weak"] is True
    finally:
        env.close()


# ---------------------------------------------------------------------------
# E03 / E04：统计口径
# ---------------------------------------------------------------------------

def t03_type_stats_match_attempts():
    env = _boundary_env()
    try:
        status, body = env.diag(days=30)
        assert status == 200, body
        records = [r for r in env.ns()["attempts"].values()]
        total = len(records)
        correct = sum(1 for r in records if r["is_correct"])
        assert body["overview"]["attempts"] == total, body["overview"]
        assert body["overview"]["correct"] == correct
        for t in body["question_types"]:
            mine = [r for r in records if r["question_type"] == t["question_type"]]
            assert t["attempts"] == len(mine), t
            assert t["correct"] == sum(1 for r in mine if r["is_correct"]), t
            assert t["accuracy_scope"] == "window"
        assert body["notes"]["word_accuracy_scope"] == "cumulative"
        assert body["notes"]["type_accuracy_scope"] == "window"
        assert body["daily"] and body["daily"][0]["attempts"] == total
    finally:
        env.close()


def t04_wrong_book_and_weak_are_separate():
    today = _today().isoformat()
    words = {
        "apple": _word_state(wrong_count=2, total_attempts=5, correct_attempts=3),  # 错题本但不弱
        "castle": _word_state(wrong_count=0, total_attempts=6, correct_attempts=6),  # 不在错题本
        "harbor": _word_state(wrong_count=1, needs_redo=True),
    }
    attempts = {"a1": _rec("a1", "q1", "apple", "en_to_zh", True, today)}
    env = Env(progress=_progress({"default": {"words": words, "attempts": attempts}}))
    try:
        status, body = env.diag()
        assert status == 200, body
        wrong = [w["word_id"] for w in body["wrong_book"]]
        weak = [w["word_id"] for w in body["weak_words"]]
        assert wrong == ["apple", "harbor"], wrong  # 按 wrong_count 降序、word_id 升序
        assert weak == ["harbor"], weak
        assert "apple" not in weak, "错题本与弱词不得混同"
        assert "castle" not in wrong
        assert all(w["accuracy_scope"] == "cumulative" for w in body["wrong_book"])
        assert body["overview"]["wrong_word_count"] == 2
        assert body["overview"]["weak_word_count"] == 1
    finally:
        env.close()


# ---------------------------------------------------------------------------
# E06 / E07 / E08 / E19：补弱契约
# ---------------------------------------------------------------------------

def _remedy_env(*, unverified=(), extra_attempts=None, words=None):
    today = _today().isoformat()
    attempts = dict(extra_attempts or {})
    default_words = words or {
        "castle": _word_state(wrong_count=3, total_attempts=6, correct_attempts=2),
        "apple": _word_state(total_attempts=6, correct_attempts=6),
        "harbor": _word_state(needs_redo=True, wrong_count=1),
    }
    return Env(progress=_progress({"default": {"words": default_words, "attempts": attempts}}),
               unverified=unverified)


def t06_remedy_next_only_weak_and_trainable():
    env = _remedy_env(unverified=("harbor",))
    try:
        status, body = env.remedy_next("castle")
        assert status == 200 and body.get("ok") is True, body
        q = body["question"]
        assert "correct_option_id" not in q and "expected_answers" not in q, q
        assert set(q) == {"qid", "word_id", "question_type", "prompt", "options",
                          "audio_text", "window_days", "remedy"}, sorted(q)
        assert q["word_id"] == "castle"
        assert q["window_days"] == 30
        assert q["remedy"]["limit"] == 20
        status, body = env.remedy_next("apple")
        assert status == 400 and _error_code(body) == "remedy_not_weak_word", body
        status, body = env.remedy_next("harbor")
        assert status == 400 and _error_code(body) == "remedy_word_not_trainable", body
        status, body = env.remedy_next("castle", days=0)
        assert status == 400 and _error_code(body) == "remedy_invalid_request", body
    finally:
        env.close()


def t06b_weak_type_priority_and_window():
    today = _today().isoformat()
    attempts = {}
    # en_to_zh 弱题型（6 次 1 对）；castle 在 en_to_zh 上 5 次 1 对 → 参与排序
    for i, ok in enumerate([True, False, False, False, False, False]):
        aid = f"e{i}"
        attempts[aid] = _rec(aid, f"qe{i}", "apple" if i == 5 else "castle", "en_to_zh", ok, today)
    # zh_to_en 弱题型（5 次 0 对）；castle 在 zh_to_en 上只有 3 次 → 样本不足必须跳过
    for i in range(5):
        aid = f"z{i}"
        attempts[aid] = _rec(aid, f"qz{i}", "banana", "zh_to_en", False, today)
    for i in range(3):
        aid = f"c{i}"
        attempts[aid] = _rec(aid, f"qc{i}", "castle", "zh_to_en", False, today)
    words = {"castle": _word_state(wrong_count=4, total_attempts=8, correct_attempts=1)}
    env = Env(progress=_progress({"default": {"words": words, "attempts": attempts}}))
    try:
        status, body = env.diag()
        types = {t["question_type"]: t for t in body["question_types"]}
        assert types["en_to_zh"]["weak"] is True and types["zh_to_en"]["weak"] is True, types
        status, body = env.remedy_next("castle")
        assert status == 200, body
        assert body["question"]["question_type"] == "en_to_zh", body["question"]
        assert body["question"]["window_days"] == 30
    finally:
        env.close()

    # 窗口收窄到 1 天后，弱题型集合可能变化；出题必须使用同一个 days 窗口
    env2 = Env(progress=_progress({"default": {"words": words, "attempts": attempts}}))
    try:
        status, body = env2.remedy_next("castle", days=1)
        assert status == 200, body
        assert body["question"]["window_days"] == 1
    finally:
        env2.close()


def t07_answer_reuses_trainer_and_redo_semantics():
    env = _remedy_env()
    try:
        before_words = json.loads(json.dumps(env.ns()["words"]))
        before_records = env.reading_records_bytes()
        status, body = env.remedy_next("castle")
        assert status == 200, body
        q = body["question"]
        qid = q["qid"]
        qtype = q["question_type"]
        # 文本题型给出确定正确的答案；选项题没有 correct_option_id，只验证 redo 语义
        expected_correct = None
        if qtype == "zh_to_en":
            answer, expected_correct = "castle", True
        elif qtype == "en_to_zh":
            answer, expected_correct = "城堡", True
        elif qtype == "cloze":
            answer = "castle"
        else:
            answer = "A"
        status, body = env.remedy_answer({"qid": qid, "user_answer": answer, "attempt_id": "att-e07-0001"})
        assert status == 200, body
        res = body["result"]
        assert res["duplicate"] is False
        if expected_correct is not None:
            assert res["is_correct"] is expected_correct, res
        after_words = env.ns()["words"]["castle"]
        assert after_words["interval_level"] == before_words["castle"]["interval_level"], "redo 不得推进间隔等级"
        assert after_words["review_interval_days"] == before_words["castle"]["review_interval_days"]
        assert after_words["due_date"] == before_words["castle"]["due_date"]
        assert after_words["total_attempts"] == before_words["castle"]["total_attempts"] + 1
        if res["is_correct"]:
            assert after_words["needs_redo"] is False
            assert after_words["wrong_count"] == before_words["castle"]["wrong_count"]
        else:
            assert after_words["needs_redo"] is True
            assert after_words["wrong_count"] == before_words["castle"]["wrong_count"] + 1
        assert env.log_lines() == 1, "作答必须写入训练日志"
        assert env.reading_records_bytes() == before_records, "E 不得写阅读记录"
        assert res["word_state"]["total_attempts"] == after_words["total_attempts"]
    finally:
        env.close()


def t08_idempotent_and_single_answer():
    env = _remedy_env()
    try:
        status, body = env.remedy_next("castle")
        qid = body["question"]["qid"]
        status, body = env.remedy_answer({"qid": qid, "user_answer": "城堡", "attempt_id": "att-e08-0001"})
        assert status == 200 and body["result"]["duplicate"] is False, body
        attempts_after_first = len(env.ns()["attempts"])
        status, body = env.remedy_answer({"qid": qid, "user_answer": "城堡", "attempt_id": "att-e08-0001"})
        assert status == 200 and body["result"]["duplicate"] is True, body
        assert len(env.ns()["attempts"]) == attempts_after_first, "幂等重试不得新增记录"
        status, body = env.remedy_answer({"qid": qid, "user_answer": "城堡", "attempt_id": "att-e08-0002"})
        assert status == 409 and _error_code(body) == "remedy_already_answered", body
        status, body = env.remedy_answer({"qid": qid, "user_answer": "城堡", "attempt_id": "bad"})
        assert status == 400 and _error_code(body) == "invalid_attempt_id", body
    finally:
        env.close()


def t19_attempt_id_bound_to_qid():
    env = _remedy_env()
    try:
        status, body = env.remedy_next("castle")
        qid1 = body["question"]["qid"]
        status, body = env.remedy_answer({"qid": qid1, "user_answer": "城堡", "attempt_id": "att-e19-0001"})
        assert status == 200, body
        status, body = env.remedy_next("castle")
        qid2 = body["question"]["qid"]
        assert qid2 != qid1
        before = (env.dir / "progress.json").read_bytes()
        logs_before = env.log_lines()
        status, body = env.remedy_answer({"qid": qid2, "user_answer": "城堡", "attempt_id": "att-e19-0001"})
        assert status == 409 and _error_code(body) == "remedy_attempt_conflict", body
        assert (env.dir / "progress.json").read_bytes() == before, "冲突不得写盘"
        assert env.log_lines() == logs_before
    finally:
        env.close()


# ---------------------------------------------------------------------------
# E09 / E16 / E17：每日额度
# ---------------------------------------------------------------------------

def _quota_env(used: int, *, limit: int = 20):
    today = _today().isoformat()
    attempts: dict = {}
    _seed_redo(attempts, used, today)
    words = {"castle": _word_state(wrong_count=3, total_attempts=6, correct_attempts=2)}
    return Env(progress=_progress({"default": {"words": words, "attempts": attempts}}), max_redo=limit)


def t09_daily_quota_enforced():
    env = _quota_env(20)
    try:
        status, body = env.diag()
        assert body["overview"]["remedy_used_today"] == 20, body["overview"]
        assert body["overview"]["remedy_remaining"] == 0
        status, body = env.remedy_next("castle")
        assert status == 429 and _error_code(body) == "remedy_limit_reached", body
    finally:
        env.close()


def t16_shared_quota_boundaries():
    env = _quota_env(19)
    try:
        status, body = env.diag()
        assert body["overview"]["remedy_used_today"] == 19, body["overview"]
        assert body["overview"]["remedy_remaining"] == 1
        status, b1 = env.remedy_next("castle")
        assert status == 200, b1
        status, b2 = env.remedy_next("castle")
        assert status == 200, b2
        qid1 = b1["question"]["qid"]
        qid2 = b2["question"]["qid"]
        assert qid1 != qid2
        status, body = env.remedy_answer({"qid": qid1, "user_answer": "城堡", "attempt_id": "att-e16-0001"})
        assert status == 200, body
        status, body = env.diag()
        assert body["overview"]["remedy_used_today"] == 20, "第一阶段重练与 E 补弱共用同一额度"
        assert body["overview"]["remedy_remaining"] == 0
        status, body = env.remedy_next("castle")
        assert status == 429 and _error_code(body) == "remedy_limit_reached", body
        status, body = env.remedy_answer({"qid": qid2, "user_answer": "城堡", "attempt_id": "att-e16-0002"})
        assert status == 429 and _error_code(body) == "remedy_limit_reached", body  # 第 21 次必须被拒
        status, body = env.diag()
        assert body["overview"]["remedy_used_today"] == 20, "被拒请求不得计入额度"
    finally:
        env.close()


def t17_limit_does_not_break_idempotent_retry():
    env = _quota_env(20)
    try:
        status, body = env.remedy_next("castle")
        assert status == 429 and _error_code(body) == "remedy_limit_reached", body
        # 达上限时，同 attempt_id + 同 qid 的幂等重试必须仍返回原结果（不得误返 429）
        status, body = env.remedy_answer({"qid": "qid-seed-0000", "user_answer": "苹果",
                                          "attempt_id": "att-seed-0000"})
        assert status == 200 and body["result"]["duplicate"] is True, body
        assert body["result"]["remedy"]["used_today"] == 20
        assert body["result"]["remedy"]["remaining"] == 0
        # 同一 attempt_id 换 qid：仍然冲突，且不得写盘
        before = (env.dir / "progress.json").read_bytes()
        status, body = env.remedy_answer({"qid": "qid-seed-0001", "user_answer": "苹果",
                                          "attempt_id": "att-seed-0000"})
        assert status == 409 and _error_code(body) == "remedy_attempt_conflict", body
        assert (env.dir / "progress.json").read_bytes() == before
        # 新 attempt 在上限状态下同样不得成功（该 qid 无未作答快照，且额度已满）
        status, body = env.remedy_answer({"qid": "qid-seed-0000", "user_answer": "苹果",
                                          "attempt_id": "att-e17-0001"})
        assert status in (404, 409, 429), body
        assert status != 200, "达上限时新 attempt 不得成功"
    finally:
        env.close()


# ---------------------------------------------------------------------------
# E10 / E18：并发
# ---------------------------------------------------------------------------

def t10_concurrent_remedy_keeps_progress_intact():
    env = _remedy_env()
    outcomes = []
    lock = threading.Lock()

    def worker(idx: int):
        status, body = env.remedy_next("castle")
        if status != 200:
            with lock:
                outcomes.append(("next", status, body))
            return
        qid = body["question"]["qid"]
        st, bd = env.remedy_answer({"qid": qid, "user_answer": "城堡",
                                    "attempt_id": f"att-e10-{idx:04d}"})
        with lock:
            outcomes.append(("answer", st, bd))

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=180)

    try:
        ok_answers = [o for o in outcomes if o[0] == "answer" and o[1] == 200]
        assert len(ok_answers) == 8, outcomes
        data = env.progress()  # 必须能正常解析
        attempts = data["children"]["default"]["attempts"]
        for _, _, bd in ok_answers:
            aid = bd["result"]["attempt_id"]
            assert aid in attempts, f"丢失更新：{aid}"
        assert len(attempts) == len(ok_answers), f"作答记录数不符：{len(attempts)}"
        assert env.log_lines() >= len(ok_answers)
    finally:
        env.close()


def t18_concurrent_c_and_e_share_lock():
    today = _today().isoformat()
    attempts: dict = {}
    _seed_redo(attempts, 18, today)
    words = {"castle": _word_state(wrong_count=3, total_attempts=6, correct_attempts=2)}
    env = Env(progress=_progress({"default": {"words": words, "attempts": attempts}}))
    outcomes = []
    lock = threading.Lock()

    def e_worker(idx: int):
        status, body = env.remedy_next("castle")
        if status != 200:
            with lock:
                outcomes.append(("e-next", status, body))
            return
        qid = body["question"]["qid"]
        st, bd = env.remedy_answer({"qid": qid, "user_answer": "城堡",
                                    "attempt_id": f"att-e18e-{idx:04d}"})
        with lock:
            outcomes.append(("e-answer", st, bd))

    def c_worker(idx: int):
        status, body = env.listening_next()
        if status != 200 or not body.get("question"):
            with lock:
                outcomes.append(("c-next", status, body))
            return
        q = body["question"]
        st, bd = env.listening_answer({"qid": q["qid"], "selected_option_id": q["options"][0]["id"],
                                       "attempt_id": f"att-e18c-{idx:04d}"})
        with lock:
            outcomes.append(("c-answer", st, bd))

    threads = [threading.Thread(target=e_worker, args=(i,)) for i in range(5)]
    threads += [threading.Thread(target=c_worker, args=(i,)) for i in range(3)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=240)

    try:
        data = env.progress()
        ns = data["children"]["default"]
        redo_today = [r for r in ns["attempts"].values()
                      if r.get("mode") == "redo" and r.get("training_date") == today]
        assert len(redo_today) <= 20, f"并发不得突破每日额度：{len(redo_today)}"
        ok_e = [o for o in outcomes if o[0] == "e-answer" and o[1] == 200]
        assert len(ok_e) == 2, f"18+2=20，应恰好成功 2 次：{outcomes}"
        for _, _, bd in ok_e:
            assert bd["result"]["attempt_id"] in ns["attempts"], "E 作答丢失更新"
        ok_c = [o for o in outcomes if o[0] == "c-answer" and o[1] == 200]
        for _, _, bd in ok_c:
            assert bd["result"]["attempt_id"] in ns["attempts"], "C 作答丢失更新"
        assert len(ns["attempts"]) == 18 + len(ok_e) + len(ok_c), "progress 出现丢失更新"
    finally:
        env.close()


# ---------------------------------------------------------------------------
# E15：跨孩子隔离
# ---------------------------------------------------------------------------

def t15_child_isolation():
    today = _today().isoformat()
    attempts_default = {"a1": _rec("a1", "q1", "castle", "en_to_zh", False, today)}
    attempts_kid = {"b1": _rec("b1", "q2", "river", "zh_to_en", True, today, child="kid2")}
    progress = _progress({
        "default": {"words": {"castle": _word_state(wrong_count=3, total_attempts=6, correct_attempts=2)},
                    "attempts": attempts_default},
        "kid2": {"words": {"river": _word_state(total_attempts=6, correct_attempts=6)},
                 "attempts": attempts_kid},
    })
    env = Env(progress=progress)
    try:
        st1, b1 = env.diag("default")
        st2, b2 = env.diag("kid2")
        assert st1 == 200 and st2 == 200
        assert b1["overview"]["attempts"] == 1 and b2["overview"]["attempts"] == 1
        assert [w["word_id"] for w in b1["weak_words"]] == ["castle"]
        assert b2["weak_words"] == []
        assert b2["wrong_book"] == []
        status, body = env.remedy_next("castle", child="kid2")
        assert status == 400 and _error_code(body) == "remedy_not_weak_word", body
        status, body = env.remedy_next("castle", child="default")
        assert status == 200, body
        qid = body["question"]["qid"]
        status, body = env.remedy_answer({"qid": qid, "user_answer": "城堡",
                                          "attempt_id": "att-e15-0001"}, child="kid2")
        assert status == 404 and _error_code(body) == "remedy_question_not_found", body
    finally:
        env.close()


# ---------------------------------------------------------------------------
# E11：静态项（零模型调用、无外部资源与音频文件）
# ---------------------------------------------------------------------------

def t11_zero_model_calls_and_no_external_resources():
    src = _code_only((HERE / "reading_diagnosis.py").read_text(encoding="utf-8"))
    lowered = src.lower()
    # 用词边界匹配，避免 fullmatch 这类正常标识符被误判为模型调用
    for bad in (r"\bllm\b", r"\bopenai\b", r"\banthropic\b", r"\brequests\b", r"\bsocket\b",
                r"urllib\.request", r"http://", r"https://", r"reading_llm"):
        assert not re.search(bad, lowered), f"reading_diagnosis.py 不得出现 {bad}"
    assert "import reading_llm" not in src
    assert "import reading_server" not in src, "避免与 reading_server 循环导入"

    server_src = (HERE / "reading_server.py").read_text(encoding="utf-8")
    start = server_src.index("# -- 第二阶段 E：诊断与补弱")
    end = server_src.index("# -- static", start)
    e_server = _code_only(server_src[start:end]).lower()
    assert not re.search(r"\bllm\b", e_server), "E 段服务端不得出现模型调用"
    assert not re.search(r"\bopenai\b|\brequests\b|urllib\.request", e_server)

    app_src = (HERE / "frontend" / "app.js").read_text(encoding="utf-8")
    a_start = app_src.index("// --- 第二阶段 E：诊断与补弱")
    a_end = app_src.index('app.addEventListener("click"', a_start)
    e_app = app_src[a_start:a_end]
    for bad in ("http://", "https://", "<audio", ".mp3", ".wav", ".ogg"):
        assert bad not in e_app, f"E 段前端不得出现 {bad}"

    css = (HERE / "frontend" / "styles.css").read_text(encoding="utf-8")
    c_start = css.index("/* --- 第二阶段 E：诊断与补弱")
    c_end = css.index("/* --- 第二阶段 D：家长工作台", c_start)
    assert "url(" not in css[c_start:c_end], "E 段样式不得引用外部资源"
    assert c_start < c_end, "E 段样式必须在 D 段之前"


# ---------------------------------------------------------------------------
# 前端附加验证（FE1–FE4，Node vm）
# ---------------------------------------------------------------------------

FRONTEND_E_SCRIPT = r"""
import assert from "node:assert/strict";
import fs from "node:fs";
import vm from "node:vm";

const code = fs.readFileSync(process.env.APP_JS, "utf8");

let htmlValue = "";
const stubs = {};
function makeApp() {
  const listeners = {};
  const el = {
    textContent: "",
    classList: { remove() {}, add() {} },
    listeners,
    stubs,
    addEventListener(type, fn) { (listeners[type] = listeners[type] || []).push(fn); },
    querySelector(sel) { return Object.prototype.hasOwnProperty.call(stubs, sel) ? stubs[sel] : null; },
  };
  Object.defineProperty(el, "innerHTML", {
    get() { return htmlValue; },
    set(v) { htmlValue = String(v); },
  });
  return el;
}
function makePlain() {
  return {
    innerHTML: "", textContent: "",
    classList: { remove() {}, add() {} },
    listeners: {},
    addEventListener(type, fn) { (this.listeners[type] = this.listeners[type] || []).push(fn); },
  };
}

const app = makeApp();
const modeBadge = makePlain();
const brandHome = makePlain();

let voices = [{ name: "English (US)", lang: "en-US" }];
const spoken = [];
let cancelCount = 0;
let voiceListeners = [];
const synth = {
  getVoices: () => voices,
  addEventListener(type, fn) { if (type === "voiceschanged") voiceListeners.push(fn); },
  removeEventListener(type, fn) {
    if (type === "voiceschanged") voiceListeners = voiceListeners.filter((f) => f !== fn);
  },
  speak(u) { spoken.push(u); },
  cancel() { cancelCount += 1; },
};
function Utterance(text) {
  this.text = text;
  this.voice = null;
  this.lang = "";
  this.rate = 1;
  this.onend = null;
  this.onerror = null;
}

const ctx = vm.createContext({
  document: {
    documentElement: { attrs: {}, dataset: {}, setAttribute() {}, getAttribute() {} },
    getElementById(id) {
      if (id === "app") return app;
      if (id === "modeBadge") return modeBadge;
      if (id === "brandHome") return brandHome;
      throw new Error("unexpected id " + id);
    },
  },
  window: {
    crypto: { randomUUID: () => "att-fixed-uuid-12345678" },
    addEventListener() {},
    speechSynthesis: synth,
    SpeechSynthesisUtterance: Utterance,
  },
  AbortSignal: { timeout: () => ({}) },
  fetch: () => Promise.reject(new Error("fetch not expected at load")),
  console, setTimeout, clearTimeout,
});
vm.runInContext(code, ctx);
const ev = (src) => vm.runInContext(src, ctx);

const calls = [];
let diagPayload = null;
let nextPayload = null;
let answerPayload = null;
let answerErr = null;

function ok(payload, status = 200) {
  const body = JSON.parse(JSON.stringify(payload));
  return Promise.resolve({ ok: status >= 200 && status < 300, status, json: async () => body });
}
function errResp(code, status, message) {
  return Promise.resolve({ ok: false, status, json: async () => ({ ok: false, error: { code, message_zh: message } }) });
}

ctx.fetch = (url, options) => {
  const method = (options && options.method) || "GET";
  const path = String(url);
  calls.push({ url: path, method, body: options && options.body ? String(options.body) : null });
  if (method === "GET" && path.startsWith("/api/reading/diagnosis")) return ok(diagPayload);
  if (method === "POST" && path.startsWith("/api/reading/remedy/next")) return ok(nextPayload);
  if (method === "POST" && path.startsWith("/api/reading/remedy/answer")) {
    if (answerErr) return answerErr();
    return ok(answerPayload);
  }
  return Promise.reject(new Error("unexpected request " + method + " " + path));
};

function fakeTarget(dataset, selectors, extra) {
  const t = Object.assign({
    dataset, value: "", files: null,
    closest(sel) { return selectors.includes(sel) ? t : null; },
  }, extra || {});
  return t;
}
async function flush() {
  for (let i = 0; i < 12; i += 1) await new Promise((r) => setTimeout(r, 0));
}
async function click(dataset) {
  const target = fakeTarget(Object.assign({ action: "" }, dataset), ["[data-action]"]);
  app.listeners.click.forEach((fn) => fn({ target }));
  await flush();
}
async function input(value) {
  const target = fakeTarget({}, ["[data-remedy-input]"], { value });
  app.listeners.input.forEach((fn) => fn({ target }));
  await flush();
}
const answerCalls = () => calls.filter((c) => c.url.includes("/remedy/answer"));
const nextCalls = () => calls.filter((c) => c.url.includes("/remedy/next"));
const diagCalls = () => calls.filter((c) => c.url.includes("/diagnosis"));

function baseDiag() {
  return {
    ok: true, mode: "fake", child_id: "default",
    window: { days: 30, since: "2026-11-26", until: "2026-12-25", timezone: "Asia/Shanghai" },
    notes: { word_accuracy_scope: "cumulative", type_accuracy_scope: "window" },
    overview: { attempts: 8, correct: 5, accuracy: 0.625, practice_days: 2, wrong_word_count: 2,
                weak_word_count: 1, due_review_count: 1, remedy_used_today: 1, remedy_limit: 20,
                remedy_remaining: 19 },
    question_types: [
      { question_type: "en_to_zh", attempts: 5, correct: 3, accuracy: 0.6, sample_sufficient: true, weak: false, accuracy_scope: "window" },
      { question_type: "zh_to_en", attempts: 3, correct: 0, accuracy: 0.0, sample_sufficient: false, weak: false, accuracy_scope: "window" },
      { question_type: "audio_choice", attempts: 0, correct: 0, accuracy: null, sample_sufficient: false, weak: false, accuracy_scope: "window" },
      { question_type: "cloze", attempts: 0, correct: 0, accuracy: null, sample_sufficient: false, weak: false, accuracy_scope: "window" },
    ],
    weak_words: [
      { word_id: "castle", reason: "low_accuracy", trainable: true, wrong_count: 3, needs_redo: false,
        status: "learning", total_attempts: 6, correct_attempts: 2, accuracy: 0.3333,
        last_wrong_date: "2026-12-24", due_date: null, accuracy_scope: "cumulative" },
    ],
    wrong_book: [
      { word_id: "castle", wrong_count: 3, needs_redo: false, status: "learning", total_attempts: 6,
        correct_attempts: 2, last_wrong_date: "2026-12-24", due_date: null, trainable: true,
        accuracy_scope: "cumulative" },
      { word_id: '<img src=x onerror="alert(1)">', wrong_count: 1, needs_redo: false, status: "learning",
        total_attempts: 2, correct_attempts: 1, last_wrong_date: null, due_date: null, trainable: false,
        accuracy_scope: "cumulative" },
    ],
    daily: [{ date: "2026-12-25", attempts: 8, correct: 5 }],
  };
}

const sectionResults = [];
async function section(name, fn) {
  try {
    await fn();
    sectionResults.push([name, true, ""]);
    console.log(`SECTION ${name}: PASS`);
  } catch (err) {
    sectionResults.push([name, false, String(err && err.message ? err.message : err)]);
    console.log(`SECTION ${name}: FAIL: ${String(err && err.message ? err.message : err)}`);
  }
}

await section("FE1", async () => {
  diagPayload = baseDiag();
  nextPayload = { ok: true, mode: "fake", child_id: "default", question: null };
  answerPayload = { ok: true, mode: "fake", child_id: "default", result: null };
  await click({ action: "open-diagnosis" });
  assert.equal(ev("state.view"), "diagnosis");
  assert.equal(diagCalls().length, 1);
  assert.ok(diagCalls()[0].url.includes("days=30"), diagCalls()[0].url);
  const html = htmlValue;
  assert.ok(html.includes("诊断与补弱"));
  assert.ok(html.includes('data-action="remedy-start"'));
  assert.ok(html.includes('data-weak-word="castle"'));
  assert.equal(html.includes("<img"), false, "错题本里的危险文本必须转义");
  assert.match(html, /&lt;img/);
  assert.ok(html.includes("样本不足"), "样本不足必须与真实正确率区分");
  assert.ok(html.includes("暂无记录"), "无样本必须单独显示");
});

await section("FE2", async () => {
  calls.length = 0;
  diagPayload = baseDiag();
  nextPayload = {
    ok: true, mode: "fake", child_id: "default",
    question: { qid: "qid-fe2", word_id: "castle", question_type: "en_to_zh", prompt: "castle",
                options: [], audio_text: null, window_days: 30,
                remedy: { used_today: 1, limit: 20, remaining: 19 } },
  };
  answerPayload = {
    ok: true, mode: "fake", child_id: "default",
    result: { attempt_id: "att-fixed-uuid-12345678", qid: "qid-fe2", word_id: "castle",
              question_type: "en_to_zh", user_answer: "城堡", is_correct: true,
              correct_option_id: null, duplicate: false,
              word_state: { wrong_count: 3, needs_redo: false, status: "learning",
                            total_attempts: 7, correct_attempts: 3 },
              remedy: { used_today: 2, limit: 20, remaining: 18 } },
  };
  answerErr = null;
  await click({ action: "open-diagnosis" });
  await click({ action: "diagnosis-window", days: "7" });
  assert.ok(diagCalls().some((c) => c.url.includes("days=7")), "切换窗口必须重新拉诊断");
  await click({ action: "remedy-start", wordId: "castle" });
  assert.equal(nextCalls().length, 1);
  assert.ok(nextCalls()[0].url.includes("days=7"), nextCalls()[0].url);
  assert.ok(JSON.parse(nextCalls()[0].body).word_id === "castle");
  assert.ok(htmlValue.includes('data-remedy-input'), "文本题必须给输入框");
  await input("城堡");
  await click({ action: "remedy-submit" });
  assert.equal(answerCalls().length, 1);
  const body = JSON.parse(answerCalls()[0].body);
  assert.equal(body.qid, "qid-fe2");
  assert.equal(body.user_answer, "城堡");
  assert.equal(body.attempt_id, "att-fixed-uuid-12345678");
  assert.ok(htmlValue.includes('data-remedy-result="correct"'));
});

await section("FE3", async () => {
  calls.length = 0;
  diagPayload = baseDiag();
  nextPayload = {
    ok: true, mode: "fake", child_id: "default",
    question: { qid: "qid-fe3", word_id: "castle", question_type: "audio_choice",
                prompt: "听发音，选出听到的单词", audio_text: "castle",
                options: [{ id: "A", text: "apple" }, { id: "B", text: "banana" },
                          { id: "C", text: "castle" }, { id: "D", text: "harbor" }],
                window_days: 30, remedy: { used_today: 1, limit: 20, remaining: 19 } },
  };
  answerPayload = {
    ok: true, mode: "fake", child_id: "default",
    result: { attempt_id: "att-fixed-uuid-12345678", qid: "qid-fe3", word_id: "castle",
              question_type: "audio_choice", user_answer: "C", is_correct: true,
              correct_option_id: "C", duplicate: false,
              word_state: { wrong_count: 3, needs_redo: false, status: "learning",
                            total_attempts: 7, correct_attempts: 3 },
              remedy: { used_today: 2, limit: 20, remaining: 18 } },
  };
  answerErr = null;
  await click({ action: "open-diagnosis" });
  await click({ action: "remedy-start", wordId: "castle" });
  assert.equal(ev("state.diagnosis.remedy.played"), false);
  await click({ action: "remedy-submit" });
  assert.equal(answerCalls().length, 0, "未播放成功不得提交");
  await click({ action: "remedy-play" });
  const utterance = spoken[spoken.length - 1];
  assert.equal(utterance.text, "castle");
  assert.ok(utterance.voice && utterance.voice.lang === "en-US", "必须显式指定英文语音");
  assert.equal(utterance.lang, "en-US");
  utterance.onerror();
  await flush();
  assert.equal(ev("state.diagnosis.remedy.played"), false, "onerror 必须保持未成功");
  await click({ action: "remedy-submit" });
  assert.equal(answerCalls().length, 0, "播放失败禁止提交");
  await click({ action: "remedy-play" });
  spoken[spoken.length - 1].onend();
  await flush();
  assert.equal(ev("state.diagnosis.remedy.played"), true);
  await click({ action: "remedy-select", optionId: "C" });
  await click({ action: "remedy-submit" });
  assert.equal(answerCalls().length, 1);
  assert.equal(JSON.parse(answerCalls()[0].body).user_answer, "C");
});

await section("FE4", async () => {
  calls.length = 0;
  diagPayload = baseDiag();
  nextPayload = {
    ok: true, mode: "fake", child_id: "default",
    question: { qid: "qid-fe4", word_id: "castle", question_type: "audio_choice",
                prompt: "听发音，选出听到的单词", audio_text: "castle",
                options: [{ id: "A", text: "apple" }, { id: "B", text: "banana" },
                          { id: "C", text: "castle" }, { id: "D", text: "harbor" }],
                window_days: 30, remedy: { used_today: 1, limit: 20, remaining: 19 } },
  };
  answerPayload = {
    ok: true, mode: "fake", child_id: "default",
    result: { attempt_id: "att-fixed-uuid-12345678", qid: "qid-fe4", word_id: "castle",
              question_type: "audio_choice", user_answer: "C", is_correct: true,
              correct_option_id: "C", duplicate: false,
              word_state: { wrong_count: 3, needs_redo: false, status: "learning",
                            total_attempts: 7, correct_attempts: 3 },
              remedy: { used_today: 2, limit: 20, remaining: 18 } },
  };
  answerErr = () => errResp("remedy_write_failed", 500, "训练记录暂时无法保存，请稍后再试。");
  await click({ action: "open-diagnosis" });
  await click({ action: "remedy-start", wordId: "castle" });
  await click({ action: "remedy-play" });
  spoken[spoken.length - 1].onend();
  await flush();
  await click({ action: "remedy-select", optionId: "C" });
  await click({ action: "remedy-submit" });
  assert.equal(answerCalls().length, 1);
  const firstAttempt = JSON.parse(answerCalls()[0].body).attempt_id;
  assert.ok(htmlValue.includes("训练记录暂时无法保存"));
  answerErr = null;
  await click({ action: "remedy-submit" });
  assert.equal(answerCalls().length, 2, "失败后必须可以重试");
  assert.equal(JSON.parse(answerCalls()[1].body).attempt_id, firstAttempt, "重试必须复用同一个 attempt_id");
  const before = cancelCount;
  await click({ action: "leaving-diagnosis-page" }); // 非 E 动作：离开诊断页
  assert.ok(cancelCount > before, "离开诊断页必须停止未结束的朗读");
  const before2 = cancelCount;
  await click({ action: "remedy-back" });
  assert.ok(cancelCount > before2, "返回诊断也必须停止未结束的朗读");
  assert.equal(ev("state.diagnosis.remedy.question"), null);
});

const failed = sectionResults.filter(([, okFlag]) => !okFlag);
console.log(`FRONTEND DIAGNOSIS: ${sectionResults.length - failed.length}/${sectionResults.length} PASSED`);
"""

_FRONTEND_CACHE: dict | None = None


def _frontend_results() -> dict:
    global _FRONTEND_CACHE
    if _FRONTEND_CACHE is not None:
        return _FRONTEND_CACHE
    with tempfile.TemporaryDirectory() as tmp:
        script = Path(tmp) / "frontend_diagnosis_test.mjs"
        script.write_text(FRONTEND_E_SCRIPT, encoding="utf-8")
        proc = subprocess.run(["node", str(script)], cwd=str(HERE), capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=600,
                              env={**os.environ, "APP_JS": str(HERE / "frontend" / "app.js")})
    out = (proc.stdout or "") + "\n" + (proc.stderr or "")
    assert proc.returncode == 0, f"frontend diagnosis test exit={proc.returncode}\n{out[-3000:]}"
    parsed: dict = {}
    for line in out.splitlines():
        m = re.match(r"^SECTION (FE\d): (PASS|FAIL)(?:: (.*))?$", line.strip())
        if m:
            parsed[m.group(1)] = (m.group(2) == "PASS", m.group(3) or "")
    assert parsed, f"未解析到任何 SECTION 结果\n{out[-2000:]}"
    _FRONTEND_CACHE = parsed
    return parsed


def t_fe_frontend_extra():
    res = _frontend_results()
    for name in ("FE1", "FE2", "FE3", "FE4"):
        assert name in res, f"{name} 未执行"
        ok_flag, msg = res[name]
        assert ok_flag, f"{name} 失败：{msg}"


# ---------------------------------------------------------------------------
# E12：冻结哈希 + 全部回归
# ---------------------------------------------------------------------------

def _build_baseline() -> dict:
    """基线必须来自 C 正式冻结清单（49 项），不得从当前工作区重新生成。"""
    d = _read_json(C_HASHES)
    assert d.get("baseline_sha") == D1_FROZEN_SHA, "C 冻结清单的基线必须仍是 D1 正式冻结版本"
    base = {}
    for section_name in ("unchanged_files", "modified_files", "new_files"):
        for rel, info in d.get(section_name, {}).items():
            base[rel] = info["current"]
    return base


def t12_frozen_hashes_and_regression():
    c_record_before = C_HASHES.read_bytes()
    baseline = _build_baseline()
    assert len(baseline) == 49, f"C 冻结清单应为 49 项，实际 {len(baseline)}"
    unchanged: dict = {}
    modified: dict = {}
    for rel, old in baseline.items():
        path = HERE / rel
        assert path.exists(), f"基线文件缺失：{rel}"
        cur = _hash_file(path)
        if rel in MODIFIED_FILES:
            assert cur != old, f"{rel} 应已按 E 授权变更"
            modified[rel] = {"baseline": old, "current": cur}
        else:
            assert cur == old, f"冻结文件被改动：{rel}\n基线 {old}\n当前 {cur}"
            unchanged[rel] = {"baseline": old, "current": cur}
    assert set(modified) == set(MODIFIED_FILES), modified
    assert len(unchanged) == 46, len(unchanged)
    for rel in ("training.py", "training_config.json", "reading_listening.py",
                "acceptance_d2_6_c.py", "reading_report.py"):
        assert _hash_file(HERE / rel) == baseline[rel], f"禁止修改的冻结文件被改动：{rel}"

    new_files = {}
    for rel in NEW_FILES:
        if rel == "docs/phase2-e/frozen_hashes.json":
            continue  # 本文件自身即冻结记录，不自记哈希（避免自指）
        path = HERE / rel
        assert path.exists(), f"新增文件缺失：{rel}"
        new_files[rel] = {"current": _hash_file(path)}

    payload = {
        "baseline_source": ["docs/phase2-c/frozen_hashes.json"],
        "baseline_sha": C_FROZEN_SHA,
        "unchanged_count": len(unchanged),
        "modified_files": modified,
        "new_files": new_files,
        "unchanged_files": unchanged,
        "notes": ("E 基线 = C 听力训练正式冻结版本（49 项，来自 docs/phase2-c/frozen_hashes.json，"
                  "不得从当前工作区重新生成）；E 只允许修改 frontend/app.js、frontend/styles.css、"
                  "reading_server.py，并新增 reading_diagnosis.py、acceptance_d2_7_e.py 与本文件"
                  "（本文件自身不记录哈希）；其余 46 项必须与 C 记录一致。回归按既定口径执行"
                  "（C 全量；D 只跑 --frontend-only；A 只跑 --backend-only），各阶段冻结记录逐字节恢复并断言。"),
    }
    _write_json(E_HASHES, payload)

    snaps = [(p, p.read_bytes()) for p in (B1_HASHES, G_HASHES, F_HASHES, A_HASHES, D_HASHES, C_HASHES)]
    try:
        # C 全量回归：C 的 C12 会重写自己的冻结记录，跑完必须立即恢复（E 的基线正是该文件）
        _run_suite_protected([sys.executable, "acceptance_d2_6_c.py"],
                             ["D2-6-C RESULT: 12/12 PASSED"], "C full", snaps)
        _run_suite_protected([sys.executable, "acceptance_d2_6_d.py", "--frontend-only"],
                             ["D2-6-D FRONTEND: 15/15 PASSED"], "D frontend-only", snaps)
        _run_suite_protected([sys.executable, "acceptance_d2_6_g.py"],
                             ["D2-6-G RESULT: 15/15 PASSED"], "G", snaps)
        _run_suite_protected([sys.executable, "acceptance_d2_6_b1.py"],
                             ["D2-6-B1 RESULT: 13/13 PASSED"], "B1", snaps)
        _run_suite_protected([sys.executable, "acceptance_d2_6_f.py"],
                             ["D2-6-F RESULT: 19/19 PASSED"], "F", snaps)
        _run_suite_protected([sys.executable, "acceptance_d2_6_a.py", "--backend-only"],
                             ["D2-6-A BACKEND: 19/19 PASSED"], "A backend-only", snaps)
        _run_suite_protected([sys.executable, "acceptance_d2_5_2.py"],
                             ["D2-5-2 RESULT: 18/18 PASSED"], "D2-5-2", snaps)
        _run_suite_protected([sys.executable, "acceptance_d2_5_3.py"],
                             ["D2-5-3 RESULT: 15/15 PASSED"], "D2-5-3", snaps)
        _run_suite_protected(["node", "frontend_submit_lock_test.mjs"],
                             ["FRONTEND SUBMIT LOCK: 3/3 PASSED"], "frontend submit lock", snaps)
        _run_suite_protected([sys.executable, "acceptance_d2_4.py"],
                             ["OFFLINE_STATIC: PASS", "OFFLINE_REGRESSION: PASS", "OFFLINE: PASS",
                              "LIVE: SKIPPED", "D2-4-S4: OFFLINE PASS / LIVE PENDING"], "D2-4 offline", snaps)
        _run_suite_protected([sys.executable, "acceptance_d2_5_4.py"],
                             ["D2-5-4 RESULT: 8/8 PASSED"], "D2-5-4", snaps)
    finally:
        for path, blob in snaps:
            if not path.exists() or path.read_bytes() != blob:
                path.write_bytes(blob)
    assert B1_HASHES.read_bytes() == snaps[0][1], "B1 冻结记录被改动"
    assert G_HASHES.read_bytes() == snaps[1][1], "G 冻结记录被改动"
    assert F_HASHES.read_bytes() == snaps[2][1], "F 冻结记录被改动"
    assert A_HASHES.read_bytes() == snaps[3][1], "A 冻结记录被改动"
    assert D_HASHES.read_bytes() == snaps[4][1], "D1 冻结记录被改动"
    assert C_HASHES.read_bytes() == c_record_before, "C 冻结记录被改动"

    for rel in MODIFIED_FILES:
        assert _hash_file(HERE / rel) == payload["modified_files"][rel]["current"], f"{rel} 在回归中被改动"
    for rel, info in payload["new_files"].items():
        assert _hash_file(HERE / rel) == info["current"], f"{rel} 在回归中被改动"


# ---------------------------------------------------------------------------
# 入口
# ---------------------------------------------------------------------------

BACKEND_CHECKS = [
    ("E01_diagnosis_strictly_readonly", t01_diagnosis_strictly_readonly),
    ("E02_weak_rules_and_boundaries", t02_weak_rules_and_boundaries),
    ("E03_type_stats_match_attempts", t03_type_stats_match_attempts),
    ("E04_wrong_book_and_weak_are_separate", t04_wrong_book_and_weak_are_separate),
    ("E05_three_states_distinguishable", t05_three_states_distinguishable),
    ("E06_remedy_next_only_weak_and_trainable", t06_remedy_next_only_weak_and_trainable),
    ("E06b_weak_type_priority_and_window", t06b_weak_type_priority_and_window),
    ("E07_answer_reuses_trainer_and_redo_semantics", t07_answer_reuses_trainer_and_redo_semantics),
    ("E08_idempotent_and_single_answer", t08_idempotent_and_single_answer),
    ("E09_daily_quota_enforced", t09_daily_quota_enforced),
    ("E10_concurrent_remedy_keeps_progress_intact", t10_concurrent_remedy_keeps_progress_intact),
    ("E13_diagnosis_never_builds_trainer", t13_diagnosis_never_builds_trainer),
    ("E14_stats_from_progress_even_if_log_missing", t14_stats_from_progress_even_if_log_missing),
    ("E15_child_isolation", t15_child_isolation),
    ("E16_shared_quota_boundaries", t16_shared_quota_boundaries),
    ("E17_limit_does_not_break_idempotent_retry", t17_limit_does_not_break_idempotent_retry),
    ("E18_concurrent_c_and_e_share_lock", t18_concurrent_c_and_e_share_lock),
    ("E19_attempt_id_bound_to_qid", t19_attempt_id_bound_to_qid),
]


def main():
    frontend_only = "--frontend-only" in sys.argv
    backend_only = "--backend-only" in sys.argv
    if frontend_only:
        check("E11_zero_model_calls_and_no_external_resources", t11_zero_model_calls_and_no_external_resources)
        check("FE_frontend_extra", t_fe_frontend_extra)
        print(f"D2-7-E FRONTEND: {len(results)}/2 PASSED")
        return
    if backend_only:
        for name, fn in BACKEND_CHECKS:
            check(name, fn)
        print(f"D2-7-E BACKEND: {len(results)}/{len(BACKEND_CHECKS)} PASSED")
        return
    for name, fn in BACKEND_CHECKS:
        check(name, fn)
    check("E11_zero_model_calls_and_no_external_resources", t11_zero_model_calls_and_no_external_resources)
    check("FE_frontend_extra", t_fe_frontend_extra)
    check("E12_frozen_hashes_and_regression", t12_frozen_hashes_and_regression)
    print(f"D2-7-E RESULT: {len(results)}/{len(BACKEND_CHECKS) + 3} PASSED")


if __name__ == "__main__":
    main()
