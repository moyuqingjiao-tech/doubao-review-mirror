#!/usr/bin/env python3
"""第二阶段 C 听力训练验收（C01–C12）。

范围：听力训练（听音选词）的服务端薄封装、两个 POST 路由与前端界面层。
设计基线：PHASE2_C_DESIGN.md v3（镜像固定 SHA 2f73a89a3ee01114c45240aafd1ada3432bd8520，GPT 已授权实现）。

用法：
    python acceptance_d2_6_c.py                 # 全量（C01–C12，含冻结哈希与回归）
    python acceptance_d2_6_c.py --frontend-only  # 只跑前端与静态项（C01、C09–C11）
    python acceptance_d2_6_c.py --backend-only   # 只跑服务端契约项（C02–C08）
"""
from __future__ import annotations

import ast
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
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import kb as kb_mod  # noqa: E402
import reading_listening  # noqa: E402
import reading_server  # noqa: E402

B1_HASHES = HERE / "docs" / "phase2-b1" / "frozen_hashes.json"
G_HASHES = HERE / "docs" / "phase2-g" / "frozen_hashes.json"
F_HASHES = HERE / "docs" / "phase2-f" / "frozen_hashes.json"
A_HASHES = HERE / "docs" / "phase2-a" / "frozen_hashes.json"
D_HASHES = HERE / "docs" / "phase2-d" / "frozen_hashes.json"
C_HASHES = HERE / "docs" / "phase2-c" / "frozen_hashes.json"

MODIFIED_FILES = ["frontend/app.js", "frontend/styles.css", "reading_server.py"]
NEW_FILES = ["reading_listening.py", "acceptance_d2_6_c.py", "docs/phase2-c/frozen_hashes.json"]
# D1 家长工作台正式冻结版本（唯一冻结版本）的镜像固定 SHA
D1_FROZEN_SHA = "82b56a1ace9e857ac6e8a1b123d3ed76a36c7eb1"

WORDS5 = [("apple", "苹果", "n"), ("banana", "香蕉", "n"), ("castle", "城堡", "n"),
          ("harbor", "港口", "n"), ("river", "河流", "n")]
WORDS3 = WORDS5[:3]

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
        stripped = line.strip()
        if stripped.startswith("#"):
            continue
        out.append(line)
    text = "\n".join(out)
    return re.sub(r'"""[\s\S]*?"""', "", text)


def _run_suite(cmd: list[str], markers: list[str], label: str) -> None:
    proc = subprocess.run(cmd, cwd=str(HERE), capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=3600)
    out = (proc.stdout or "") + "\n" + (proc.stderr or "")
    assert proc.returncode == 0, f"{label} exit={proc.returncode}\n{out[-2500:]}"
    for marker in markers:
        assert marker in out, f"{label} missing marker {marker!r}\n{out[-2000:]}"


def _run_suite_protected(cmd: list[str], markers: list[str], label: str, snaps: list) -> None:
    """每个回归套件跑完立即把各阶段冻结记录逐字节恢复。

    套件自身会重写自己的冻结记录（B1、G、F 都会），若不逐个恢复，
    后跑的套件会把「含 C 改动的当前哈希」当成自己的基线。
    """
    try:
        _run_suite(cmd, markers, label)
    finally:
        for path, blob in snaps:
            if not path.exists() or path.read_bytes() != blob:
                path.write_bytes(blob)


# ---------------------------------------------------------------------------
# 服务端夹具（真实 HTTP，临时训练数据目录）
# ---------------------------------------------------------------------------

def _make_kb(words):
    k = kb_mod.KnowledgeBase()
    k.add_words([{"word": w, "meaning": m, "pos": p} for w, m, p in words], source="test")
    k.confirm_words([w for w, _, _ in words])
    return k


class Env:
    def __init__(self, words):
        self.words = list(words)
        self.dir = Path(tempfile.mkdtemp(prefix="c_accept_"))
        meanings = {w: {"meanings": [m], "accepted_answers": [m], "part_of_speech": p,
                        "source": "test_parent", "verified": True} for w, m, p in words}
        (self.dir / "training_meanings.json").write_text(
            json.dumps(meanings, ensure_ascii=False), encoding="utf-8")
        (self.dir / "training_config.json").write_text(json.dumps({
            "schema_version": 1, "daily_new_word_target": 5, "intervals_days": [1, 3, 7, 14],
            "timezone": "Asia/Shanghai",
            "question_types": ["en_to_zh", "zh_to_en", "audio_choice", "cloze"],
        }, ensure_ascii=False), encoding="utf-8")
        # 阅读侧数据：只放一个空故事文件，用于验证听力不写 reading_records / 不改 F 输入
        (self.dir / "reading_stories.json").write_text(json.dumps(
            {"schema_version": 1, "stories": {}}, ensure_ascii=False), encoding="utf-8")
        self.server = reading_server.create_server(self.dir, mode="fake", port=0)
        self.server.listening_service = reading_listening.ListeningService(
            kb_factory=lambda: _make_kb(self.words),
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
            with urllib.request.urlopen(req, timeout=30) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            raw = e.read().decode("utf-8")
            try:
                return e.code, json.loads(raw)
            except json.JSONDecodeError:
                return e.code, {"raw": raw}

    def next(self, child_id: str = "default"):
        return self._call("POST", f"/api/reading/listening/next?child_id={child_id}")

    def answer(self, body: dict, child_id: str = "default"):
        return self._call("POST", f"/api/reading/listening/answer?child_id={child_id}", body)

    def get(self, path: str):
        return self._call("GET", path)

    # -- 落盘观察（黑盒：只读文件，不调私有函数） --
    def progress(self) -> dict:
        p = self.dir / "progress.json"
        if not p.exists():
            return {"children": {}}
        return json.loads(p.read_text(encoding="utf-8"))

    def ns(self, child_id: str = "default") -> dict:
        return self.progress().get("children", {}).get(child_id, {})

    def snapshot(self, qid: str, child_id: str = "default") -> dict:
        return self.ns(child_id).get("questions", {}).get(qid, {})

    def log_lines(self) -> int:
        p = self.dir / "practice_log.jsonl"
        if not p.exists():
            return 0
        return len([ln for ln in p.read_text(encoding="utf-8").splitlines() if ln.strip()])

    def close(self):
        try:
            self.server.shutdown()
            self.server.server_close()
        except Exception:
            pass


def _question_of(body: dict) -> dict:
    assert body.get("ok") is True, body
    q = body.get("question")
    assert isinstance(q, dict), body
    return q


def _corrupt_snapshot_options(env: "Env", qid: str, mode: str) -> None:
    """把服务端题目快照的选项改坏（empty=空列表，missing=删掉字段），用于损坏快照用例。"""
    path = env.dir / "progress.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    snapshot = data["children"]["default"]["questions"][qid]
    if mode == "empty":
        snapshot["options"] = []
    else:
        snapshot.pop("options", None)
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


# ---------------------------------------------------------------------------
# C02–C08 服务端契约
# ---------------------------------------------------------------------------

def t02_create_question_public_fields():
    env = Env(WORDS5)
    try:
        status, body = env.next()
        assert status == 200, body
        q = _question_of(body)
        assert body.get("child_id") == "default" and body.get("mode") == "fake", body
        assert q.get("prompt"), q
        assert q.get("audio_text") in {w for w, _, _ in WORDS5}, q
        opts = q.get("options")
        assert isinstance(opts, list) and len(opts) == 4, q
        assert {o.get("id") for o in opts} == {"A", "B", "C", "D"}, opts
        assert all(isinstance(o.get("text"), str) and o["text"] for o in opts), opts
        # 不得泄漏任何判分字段
        raw = json.dumps(body, ensure_ascii=False)
        for bad in ("correct_option_id", "expected_answers", "expected_answer", "answered"):
            assert bad not in raw, f"取题响应泄漏内部字段：{bad}"
        # 服务端确实写了题目快照与单题 ad-hoc 会话（取题是写操作）
        snap = env.snapshot(q["qid"])
        assert snap.get("question_type") == "audio_choice", snap
        assert snap.get("audio_text") == q["audio_text"], snap
        sid = snap.get("session_id")
        assert sid and sid in env.ns().get("sessions", {}), "未创建单题 ad-hoc 会话"
        assert env.ns()["sessions"][sid].get("kind") == "adhoc"
        # 正确答案只在服务端快照里
        assert snap.get("correct_option_id") in {"A", "B", "C", "D"}
    finally:
        env.close()


def t03_trainable_word_threshold():
    env3 = Env(WORDS3)
    try:
        status, body = env3.next()
        assert status == 200, body
        assert body.get("ok") is True and body.get("question") is None, body
        assert body.get("reason") == "no_trainable_word", body
        # 不足 4 个可训词时不得生成任何题目快照
        assert env3.ns().get("questions", {}) == {}, env3.ns().get("questions")
    finally:
        env3.close()
    env5 = Env(WORDS5)
    try:
        status, body = env5.next()
        assert status == 200 and _question_of(body), body
    finally:
        env5.close()


def t04_submit_validation_and_stable_retry():
    env = Env(WORDS5)
    try:
        q = _question_of(env.next()[1])
        qid = q["qid"]
        good = {"attempt_id": "att-c04-000000001", "qid": qid, "selected_option_id": "A"}
        # attempt_id 格式不合法
        status, body = env.answer({"attempt_id": "bad id!", "qid": qid, "selected_option_id": "A"})
        assert status == 400 and body["error"]["code"] == "invalid_attempt_id", (status, body)
        # 缺字段
        status, body = env.answer({"attempt_id": "att-c04-000000001", "selected_option_id": "A"})
        assert status == 400 and body["error"]["code"] == "listening_invalid_request", (status, body)
        status, body = env.answer({"attempt_id": "att-c04-000000001", "qid": qid})
        assert status == 400 and body["error"]["code"] == "listening_invalid_request", (status, body)
        # 非法选项 id（不得把垃圾答案写进训练进度）
        status, body = env.answer({"attempt_id": "att-c04-000000001", "qid": qid, "selected_option_id": "Z"})
        assert status == 400 and body["error"]["code"] == "listening_invalid_request", (status, body)
        assert env.ns().get("attempts", {}) == {}, "被拒请求不得写入训练进度"
        assert env.log_lines() == 0, "被拒请求不得写训练日志"
        # 正常提交 + 同一 attempt_id 稳定重试：不重复计分、不重复写日志
        status, body = env.answer(good)
        assert status == 200 and body["result"]["duplicate"] is False, (status, body)
        attempts_before = len(env.ns()["attempts"])
        log_before = env.log_lines()
        status, body2 = env.answer(good)
        assert status == 200 and body2["result"]["duplicate"] is True, (status, body2)
        assert body2["result"]["is_correct"] == body["result"]["is_correct"]
        assert len(env.ns()["attempts"]) == attempts_before, "重试不得新增作答记录"
        assert env.log_lines() == log_before, "重试不得重复写训练日志"

        # 损坏快照（选项为空 / 缺 options 字段）：必须判为数据损坏并拒绝，
        # 绝不能把不属于任何选项的答案写进训练进度（GPT 首轮复审阻断项）
        for mode, aid in (("empty", "att-c04-000000010"), ("missing", "att-c04-000000011")):
            bad_q = _question_of(env.next()[1])
            _corrupt_snapshot_options(env, bad_q["qid"], mode)
            attempts_now = len(env.ns().get("attempts", {}))
            log_now = env.log_lines()
            status, body = env.answer({"attempt_id": aid, "qid": bad_q["qid"], "selected_option_id": "A"})
            assert status == 500 and body["error"]["code"] == "listening_data_corrupt", (mode, status, body)
            assert len(env.ns().get("attempts", {})) == attempts_now, f"{mode}：损坏快照不得新增作答记录"
            assert env.log_lines() == log_now, f"{mode}：损坏快照不得写训练日志"
    finally:
        env.close()


def t05_correct_and_wrong_judgement():
    env = Env(WORDS5)
    try:
        q1 = _question_of(env.next()[1])
        correct1 = env.snapshot(q1["qid"])["correct_option_id"]
        status, body = env.answer({"attempt_id": "att-c05-000000001", "qid": q1["qid"],
                                   "selected_option_id": correct1})
        assert status == 200, body
        assert body["result"]["is_correct"] is True, body
        assert body["result"]["correct_option_id"] == correct1, body
        # 白名单：不得回传 answer() 的完整记录
        raw = json.dumps(body, ensure_ascii=False)
        for bad in ("expected_answer", "review_interval_before", "review_interval_after",
                    "due_date_before", "streak_after", "logged", "training_date"):
            assert bad not in raw, f"作答响应泄漏内部字段：{bad}"

        q2 = _question_of(env.next()[1])
        correct2 = env.snapshot(q2["qid"])["correct_option_id"]
        wrong2 = next(o["id"] for o in q2["options"] if o["id"] != correct2)
        status, body = env.answer({"attempt_id": "att-c05-000000002", "qid": q2["qid"],
                                   "selected_option_id": wrong2})
        assert status == 200, body
        assert body["result"]["is_correct"] is False, body
        assert body["result"]["correct_option_id"] == correct2, body
        # 正确答案只在提交后出现
        assert "correct_option_id" not in json.dumps(q2, ensure_ascii=False)
    finally:
        env.close()


def t06_replay_and_double_answer():
    env = Env(WORDS5)
    try:
        q = _question_of(env.next()[1])
        correct = env.snapshot(q["qid"])["correct_option_id"]
        first = {"attempt_id": "att-c06-000000001", "qid": q["qid"], "selected_option_id": correct}
        status, body = env.answer(first)
        assert status == 200 and body["result"]["duplicate"] is False, (status, body)
        status, replay = env.answer(first)
        assert status == 200 and replay["result"]["duplicate"] is True, (status, replay)
        assert replay["result"]["is_correct"] == body["result"]["is_correct"]
        assert replay["result"]["correct_option_id"] == body["result"]["correct_option_id"]
        # 同一 qid 换 attempt_id 再次提交 → 拒绝
        status, conflict = env.answer({"attempt_id": "att-c06-000000002", "qid": q["qid"],
                                       "selected_option_id": correct})
        assert status == 409 and conflict["error"]["code"] == "listening_already_answered", (status, conflict)
        assert len(env.ns()["attempts"]) == 1, "被拒提交不得新增作答记录"
    finally:
        env.close()


def t07_reject_unknown_and_foreign():
    env = Env(WORDS5)
    try:
        q = _question_of(env.next()[1])
        qid = q["qid"]
        # 未知 qid
        status, body = env.answer({"attempt_id": "att-c07-000000001", "qid": "no-such-qid",
                                   "selected_option_id": "A"})
        assert status == 404 and body["error"]["code"] == "listening_question_not_found", (status, body)
        # 其他 child 的 qid（query 指定另一个孩子）
        status, body = env.answer({"attempt_id": "att-c07-000000002", "qid": qid,
                                   "selected_option_id": "A"}, child_id="other")
        assert status == 404 and body["error"]["code"] == "listening_question_not_found", (status, body)
        # 无效 child_id（query）
        status, body = env.answer({"attempt_id": "att-c07-000000003", "qid": qid,
                                   "selected_option_id": "A"}, child_id="bad%20id")
        assert status == 400 and body["error"]["code"] == "listening_invalid_request", (status, body)
        status, body = env.next(child_id="bad%20id")
        assert status == 400 and body["error"]["code"] == "listening_invalid_request", (status, body)
        # body 里的 child_id 与 query 不一致 → 拒绝（不允许只校验 body）
        status, body = env.answer({"attempt_id": "att-c07-000000004", "qid": qid,
                                   "selected_option_id": "A", "child_id": "other"})
        assert status == 400 and body["error"]["code"] == "listening_invalid_request", (status, body)
        # body 省略 child_id 是允许的
        status, body = env.answer({"attempt_id": "att-c07-000000005", "qid": qid,
                                   "selected_option_id": "A"})
        assert status == 200, body
    finally:
        env.close()


def t08_no_reading_records_and_f_input_untouched():
    env = Env(WORDS5)
    try:
        stories_before = (env.dir / "reading_stories.json").read_bytes()
        q = _question_of(env.next()[1])
        status, body = env.answer({"attempt_id": "att-c08-000000001", "qid": q["qid"],
                                   "selected_option_id": env.snapshot(q["qid"])["correct_option_id"]})
        assert status == 200, body
        # 听力只写第一阶段训练数据，不写 reading_records
        assert not (env.dir / "reading_progress.json").exists(), "听力不得写 reading_records"
        assert (env.dir / "reading_stories.json").read_bytes() == stories_before
        # 训练侧确实落盘（计入第一阶段训练进度）
        assert len(env.ns()["attempts"]) == 1
        assert env.log_lines() == 1
        # F 报告输入不受影响：报告仍可读且不含听力记录
        status, report = env.get("/api/reading/report?child_id=default")
        assert status == 200, report
        assert report["overview"]["attempts"] == 0, report["overview"]
    finally:
        env.close()


# ---------------------------------------------------------------------------
# C09–C11 静态项
# ---------------------------------------------------------------------------

def t09_zero_model_calls():
    src = (HERE / "reading_listening.py").read_text(encoding="utf-8")
    code = _code_only(src)
    for bad in ("reading_llm", "chat/completions", "api_key", "requests", "urllib",
                "http.client", "openai", "deepseek"):
        assert bad not in code, f"听力模块不得涉及模型调用：{bad}"
    tree = ast.parse(src)
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imported.add(alias.name.split(".")[0])
        elif isinstance(node, ast.ImportFrom):
            if node.module:
                imported.add(node.module.split(".")[0])
    allowed = {"__future__", "random", "re", "threading", "pathlib", "kb", "training"}
    assert imported <= allowed, f"听力模块引入了未授权依赖：{sorted(imported - allowed)}"
    # 判分必须复用 WordTrainer.answer()，不得复制判分逻辑
    assert "trainer.answer(" in code, "必须复用 WordTrainer.answer()"
    assert "def grade" not in code and "correct_option_id\"] ==" not in code, "不得复制判分逻辑"


def t10_frontend_escaping():
    res = _frontend_results()
    assert "C10" in res, "C10 未执行（前端脚本未产出该编号）"
    ok_flag, msg = res["C10"]
    assert ok_flag, f"C10 失败：{msg}"


def t11_no_external_resources_or_audio():
    js = (HERE / "frontend" / "app.js").read_text(encoding="utf-8")
    css = (HERE / "frontend" / "styles.css").read_text(encoding="utf-8")
    for bad in ("https://cdn", "unpkg.com", "jsdelivr", "googleapis"):
        assert bad not in js and bad not in css, f"不得引入外部资源：{bad}"
    for bad in ("new Audio(", "<audio", ".mp3", ".wav", ".ogg", "AudioContext"):
        assert bad not in js, f"不得引入音频文件或音频服务：{bad}"
    server_src = (HERE / "reading_server.py").read_text(encoding="utf-8")
    assert "audio/" not in server_src, "服务端不得新增音频内容类型"
    assert "listening" in server_src.lower()
    # 前端目录不得新增文件
    names = sorted(p.name for p in (HERE / "frontend").iterdir() if p.is_file())
    assert names == ["app.js", "index.html", "styles.css"], names
    for rel in NEW_FILES:
        if rel != "docs/phase2-c/frozen_hashes.json":
            assert (HERE / rel).exists(), f"缺少新增文件：{rel}"


# ---------------------------------------------------------------------------
# C01 / C10 前端 Node vm 验收
# ---------------------------------------------------------------------------

FRONTEND_LISTENING_SCRIPT = r"""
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

// ---- 语音桩 ----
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
const QUESTION = {
  qid: "qid-0001",
  word_id: "castle",
  prompt: "听发音，选出听到的单词",
  audio_text: "castle",
  options: [
    { id: "A", text: "apple" },
    { id: "B", text: "banana" },
    { id: "C", text: "castle" },
    { id: "D", text: "harbor" },
  ],
};
let nextPayload = { ok: true, mode: "fake", child_id: "default", question: QUESTION };
let answerPayload = {
  ok: true, mode: "fake", child_id: "default",
  result: {
    attempt_id: "att-fixed-uuid-12345678", qid: "qid-0001", word_id: "castle",
    selected_option_id: "C", is_correct: true, correct_option_id: "C", duplicate: false,
  },
};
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
  if (method === "POST" && path.startsWith("/api/reading/listening/next")) return ok(nextPayload);
  if (method === "POST" && path.startsWith("/api/reading/listening/answer")) {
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
const answerCalls = () => calls.filter((c) => c.url.includes("/listening/answer"));
const nextCalls = () => calls.filter((c) => c.url.includes("/listening/next"));

const sectionResults = [];
async function section(id, fn) {
  try {
    await fn();
    sectionResults.push([id, true, ""]);
    console.log(`SECTION ${id}: PASS`);
  } catch (err) {
    const msg = String(err && err.message ? err.message : err).replace(/\s+/g, " ").slice(0, 400);
    sectionResults.push([id, false, msg]);
    console.log(`SECTION ${id}: FAIL: ${msg}`);
  }
}

await section("C01", async () => {
  // 入口
  ev(`state.scenes = []; state.stories = []; state.history = []; state.view = "home"; renderHome();`);
  assert.match(htmlValue, /data-action="open-listening"/);
  assert.match(htmlValue, /听力训练/);

  // 语音不可用：不取题 + 提示
  ctx.window.speechSynthesis = null;
  calls.length = 0;
  await click({ action: "open-listening" });
  assert.equal(ev("state.view"), "listening");
  assert.equal(calls.length, 0, "语音检测未通过前不得创建服务端题目");
  assert.match(htmlValue, /不支持语音朗读|没有找到可用的英文语音/);
  assert.match(htmlValue, /data-action="listening-recheck"/);
  // 界面必须讲清代价
  assert.match(htmlValue, /计入单词训练/);

  // 语音可用：检测通过后才取题
  ctx.window.speechSynthesis = synth;
  voices = [{ name: "English (US)", lang: "en-US" }];
  nextPayload = { ok: true, mode: "fake", child_id: "default", question: QUESTION };
  answerPayload = {
    ok: true, mode: "fake", child_id: "default",
    result: {
      attempt_id: "att-fixed-uuid-12345678", qid: "qid-0001", word_id: "castle",
      selected_option_id: "C", is_correct: true, correct_option_id: "C", duplicate: false,
    },
  };
  answerErr = null;
  calls.length = 0;
  spoken.length = 0;
  await click({ action: "open-listening" });
  assert.equal(nextCalls().length, 1, "语音检测通过后应取一题");
  assert.equal(nextCalls()[0].method, "POST");
  assert.match(nextCalls()[0].url, /^\/api\/reading\/listening\/next\?child_id=default$/);
  assert.equal(nextCalls()[0].body, null, "取题不带 body，child_id 只走 query");
  assert.match(htmlValue, /data-listening-view/);
  assert.match(htmlValue, /播放单词/);
  // 未播放成功前：选项与提交都不可用
  assert.match(htmlValue, /data-action="listening-select"[^>]*disabled/);
  assert.match(htmlValue, /data-action="listening-submit"[^>]*disabled/);

  // 播放门控：仅调用 speak() 不算播放成功
  await click({ action: "listening-play" });
  assert.equal(spoken.length, 1);
  const u1 = spoken[0];
  assert.equal(u1.text, "castle");
  assert.equal(u1.voice, voices[0], "必须显式指定英文语音");
  assert.equal(u1.lang, "en-US", "utterance.lang 必须与所选语音匹配");
  assert.equal(ev("state.listening.played"), false, "仅调用 speak() 不得认定播放成功");
  assert.match(htmlValue, /data-action="listening-submit"[^>]*disabled/);

  // onerror：保持未成功并禁止提交
  u1.onerror();
  await flush();
  assert.equal(ev("state.listening.played"), false);
  assert.match(htmlValue, /重新播放/);
  assert.match(htmlValue, /data-action="listening-submit"[^>]*disabled/);

  // 未播放成功时点提交：不发请求
  calls.length = 0;
  await click({ action: "listening-submit" });
  assert.equal(answerCalls().length, 0, "未播放成功不得提交");

  // 重播并收到 onend：才允许提交
  await click({ action: "listening-play" });
  const u2 = spoken[spoken.length - 1];
  u2.onend();
  await flush();
  assert.equal(ev("state.listening.played"), true);
  assert.match(htmlValue, /再听一遍/);
  await click({ action: "listening-select", optionId: "C" });
  assert.match(htmlValue, /data-action="listening-submit"(?![^>]*disabled)/);

  // 提交：body 只含 attempt_id/qid/selected_option_id，child_id 走 query
  calls.length = 0;
  await click({ action: "listening-submit" });
  const post = answerCalls()[0];
  assert.ok(post, "应发出作答请求");
  assert.match(post.url, /^\/api\/reading\/listening\/answer\?child_id=default$/);
  const bodyObj = JSON.parse(post.body);
  assert.deepEqual(Object.keys(bodyObj).sort(), ["attempt_id", "qid", "selected_option_id"]);
  assert.match(bodyObj.attempt_id, /^[A-Za-z0-9_-]{8,64}$/);
  assert.equal(bodyObj.qid, "qid-0001");
  assert.equal(bodyObj.selected_option_id, "C");
  assert.match(htmlValue, /data-listening-result="correct"/);
  assert.match(htmlValue, /正确的单词是/);
  assert.match(htmlValue, /data-action="listening-next"/);

  // 失败重试必须复用同一个 attempt_id
  answerErr = () => errResp("listening_write_failed", 500, "训练记录暂时无法保存，请稍后再试。");
  await click({ action: "listening-next" });
  await click({ action: "listening-play" });
  spoken[spoken.length - 1].onend();
  await flush();
  await click({ action: "listening-select", optionId: "C" });
  calls.length = 0;
  await click({ action: "listening-submit" });
  assert.equal(answerCalls().length, 1);
  assert.match(htmlValue, /训练记录暂时无法保存/);
  await click({ action: "listening-submit" });
  assert.equal(answerCalls().length, 2);
  assert.equal(
    JSON.parse(answerCalls()[1].body).attempt_id,
    JSON.parse(answerCalls()[0].body).attempt_id,
    "重试必须复用同一个 attempt_id",
  );
  answerErr = null;

  // 切题：必须停止旧朗读，且旧回调不得解锁新题
  nextPayload = { ok: true, mode: "fake", child_id: "default", question: Object.assign({}, QUESTION, { qid: "qid-0002" }) };
  await click({ action: "listening-play" });
  const uOld = spoken[spoken.length - 1];
  const cancelBefore = cancelCount;
  await click({ action: "listening-next" });
  assert.ok(cancelCount > cancelBefore, "切题必须停止上一题未结束的朗读");
  assert.equal(ev("state.listening.played"), false);
  uOld.onend();
  await flush();
  assert.equal(ev("state.listening.played"), false, "上一题的播放回调不得解锁新题");

  // 切页：离开听力页必须停止朗读
  const cancelBeforeHome = cancelCount;
  await click({ action: "home" });
  assert.equal(ev("state.view"), "home");
  assert.ok(cancelCount > cancelBeforeHome, "离开听力页必须停止朗读");

  // 无题空态
  nextPayload = { ok: true, mode: "fake", child_id: "default", question: null, reason: "no_trainable_word" };
  await click({ action: "open-listening" });
  assert.match(htmlValue, /至少需要 4 个/);

  // getVoices() 初始为空：必须等 voiceschanged，不得先取题
  voices = [];
  nextPayload = { ok: true, mode: "fake", child_id: "default", question: QUESTION };
  calls.length = 0;
  await click({ action: "open-listening" });
  assert.equal(nextCalls().length, 0, "voices 为空时不得取题");
  voices = [{ name: "English (GB)", lang: "en-GB" }];
  voiceListeners.forEach((fn) => fn());
  await flush();
  assert.equal(nextCalls().length, 1, "voiceschanged 后应取题");
  assert.equal(ev("state.listening.voiceLang"), "en-GB");
});

await section("C10", async () => {
  voices = [{ name: "English (US)", lang: "en-US" }];
  nextPayload = {
    ok: true, mode: "fake", child_id: "default",
    question: {
      qid: "qid-xss",
      word_id: "castle",
      prompt: '<img src=x onerror="alert(1)">',
      audio_text: "castle",
      options: [
        { id: "A", text: "<script>alert(1)</script>" },
        { id: "B", text: "banana" },
        { id: "C", text: "castle" },
        { id: "D", text: "harbor" },
      ],
    },
  };
  answerPayload = {
    ok: true, mode: "fake", child_id: "default",
    result: {
      attempt_id: "att-fixed-uuid-12345678", qid: "qid-xss", word_id: "castle",
      selected_option_id: "A", is_correct: false, correct_option_id: "C", duplicate: false,
    },
  };
  answerErr = null;
  await click({ action: "open-listening" });
  await click({ action: "listening-play" });
  spoken[spoken.length - 1].onend();
  await flush();
  await click({ action: "listening-select", optionId: "A" });
  await click({ action: "listening-submit" });
  const html = htmlValue;
  assert.equal(html.includes("<script"), false, "不得插入原始 script 标签");
  assert.equal(html.includes("<img"), false, "不得插入原始 img 标签");
  assert.match(html, /&lt;script&gt;/);
  assert.match(html, /&lt;img/);
  assert.match(html, /data-listening-result="wrong"/);
});

const failed = sectionResults.filter(([, okFlag]) => !okFlag);
console.log(`FRONTEND LISTENING: ${sectionResults.length - failed.length}/${sectionResults.length} PASSED`);
"""

_FRONTEND_CACHE: dict | None = None


def _frontend_results() -> dict:
    global _FRONTEND_CACHE
    if _FRONTEND_CACHE is not None:
        return _FRONTEND_CACHE
    with tempfile.TemporaryDirectory() as tmp:
        script = Path(tmp) / "frontend_listening_test.mjs"
        script.write_text(FRONTEND_LISTENING_SCRIPT, encoding="utf-8")
        proc = subprocess.run(["node", str(script)], cwd=str(HERE), capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=600,
                              env={**os.environ, "APP_JS": str(HERE / "frontend" / "app.js")})
    out = (proc.stdout or "") + "\n" + (proc.stderr or "")
    assert proc.returncode == 0, f"frontend listening test exit={proc.returncode}\n{out[-3000:]}"
    parsed: dict = {}
    for line in out.splitlines():
        m = re.match(r"^SECTION (C\d\d): (PASS|FAIL)(?:: (.*))?$", line.strip())
        if m:
            parsed[m.group(1)] = (m.group(2) == "PASS", m.group(3) or "")
    assert parsed, f"未解析到任何 SECTION 结果\n{out[-2000:]}"
    _FRONTEND_CACHE = parsed
    return parsed


def t01_entry_voice_gate_and_empty_state():
    res = _frontend_results()
    assert "C01" in res, "C01 未执行（前端脚本未产出该编号）"
    ok_flag, msg = res["C01"]
    assert ok_flag, f"C01 失败：{msg}"


# ---------------------------------------------------------------------------
# C12 冻结哈希 + 全部回归
# ---------------------------------------------------------------------------

def _build_baseline() -> dict:
    """基线必须来自 D1 正式冻结版本（47 项），不得从当前工作区重新生成。"""
    d = _read_json(D_HASHES)
    base = {}
    for section_name in ("unchanged_files", "modified_files", "new_files"):
        for rel, info in d.get(section_name, {}).items():
            base[rel] = info["current"]
    return base


def t12_frozen_hashes_and_regression():
    d_record_before = D_HASHES.read_bytes()
    baseline = _build_baseline()
    assert len(baseline) == 47, f"D1 冻结清单应为 47 项，实际 {len(baseline)}"
    unchanged: dict = {}
    modified: dict = {}
    for rel, old in baseline.items():
        path = HERE / rel
        assert path.exists(), f"基线文件缺失：{rel}"
        cur = _hash_file(path)
        if rel in MODIFIED_FILES:
            assert cur != old, f"{rel} 应已按 C 授权变更"
            modified[rel] = {"baseline": old, "current": cur}
        else:
            assert cur == old, f"冻结文件被改动：{rel}\n基线 {old}\n当前 {cur}"
            unchanged[rel] = {"baseline": old, "current": cur}
    assert set(modified) == set(MODIFIED_FILES), modified
    assert len(unchanged) == 44, len(unchanged)
    # 第一阶段训练文件必须逐字节未变
    for rel in ("training.py", "training_config.json"):
        assert _hash_file(HERE / rel) == baseline[rel], f"第一阶段冻结文件被改动：{rel}"

    new_files = {}
    for rel in NEW_FILES:
        if rel == "docs/phase2-c/frozen_hashes.json":
            continue  # 本文件自身即冻结记录，不自记哈希（避免自指）
        path = HERE / rel
        assert path.exists(), f"新增文件缺失：{rel}"
        new_files[rel] = {"current": _hash_file(path)}

    payload = {
        "baseline_source": ["docs/phase2-d/frozen_hashes.json"],
        "baseline_sha": D1_FROZEN_SHA,
        "unchanged_count": len(unchanged),
        "modified_files": modified,
        "new_files": new_files,
        "unchanged_files": unchanged,
        "notes": ("C 基线 = D1 家长工作台正式冻结版本（47 项，来自 docs/phase2-d/frozen_hashes.json，"
                  "不得从当前工作区重新生成）；C 只允许修改 frontend/app.js、frontend/styles.css、"
                  "reading_server.py，并新增 reading_listening.py、acceptance_d2_6_c.py 与本文件"
                  "（本文件自身不记录哈希）；其余 44 项必须与 D1 记录一致。回归按既定口径执行"
                  "（A 只跑 --backend-only，D 只跑 --frontend-only 以免改写 D1 冻结记录），"
                  "各阶段冻结记录逐字节恢复并断言。"),
    }
    _write_json(C_HASHES, payload)

    snaps = [(p, p.read_bytes()) for p in (B1_HASHES, G_HASHES, F_HASHES, A_HASHES, D_HASHES)]
    try:
        # D 只跑前端与静态项：跑全量会改写 D1 冻结记录（禁止）
        _run_suite_protected([sys.executable, "acceptance_d2_6_d.py", "--frontend-only"],
                             ["D2-6-D FRONTEND: 15/15 PASSED"], "D frontend-only", snaps)
        # 顺序必须是先 G 后 B1（B1 会重写自己的冻结记录，而 G 的基线正是从该文件读取）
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
    assert D_HASHES.read_bytes() == d_record_before, "D1 冻结记录被改动"

    for rel in MODIFIED_FILES:
        assert _hash_file(HERE / rel) == payload["modified_files"][rel]["current"], f"{rel} 在回归中被改动"
    for rel, info in payload["new_files"].items():
        if rel == "docs/phase2-c/frozen_hashes.json":
            continue
        assert _hash_file(HERE / rel) == info["current"], f"{rel} 在回归中被改动"


def main():
    frontend_only = "--frontend-only" in sys.argv
    backend_only = "--backend-only" in sys.argv
    if frontend_only:
        check("C01_entry_voice_gate_and_empty_state", t01_entry_voice_gate_and_empty_state)
        check("C09_zero_model_calls", t09_zero_model_calls)
        check("C10_frontend_escaping", t10_frontend_escaping)
        check("C11_no_external_resources_or_audio", t11_no_external_resources_or_audio)
        print(f"D2-6-C FRONTEND: {len(results)}/4 PASSED")
        return
    if backend_only:
        check("C02_create_question_public_fields", t02_create_question_public_fields)
        check("C03_trainable_word_threshold", t03_trainable_word_threshold)
        check("C04_submit_validation_and_stable_retry", t04_submit_validation_and_stable_retry)
        check("C05_correct_and_wrong_judgement", t05_correct_and_wrong_judgement)
        check("C06_replay_and_double_answer", t06_replay_and_double_answer)
        check("C07_reject_unknown_and_foreign", t07_reject_unknown_and_foreign)
        check("C08_no_reading_records_and_f_input_untouched", t08_no_reading_records_and_f_input_untouched)
        print(f"D2-6-C BACKEND: {len(results)}/7 PASSED")
        return
    check("C01_entry_voice_gate_and_empty_state", t01_entry_voice_gate_and_empty_state)
    check("C02_create_question_public_fields", t02_create_question_public_fields)
    check("C03_trainable_word_threshold", t03_trainable_word_threshold)
    check("C04_submit_validation_and_stable_retry", t04_submit_validation_and_stable_retry)
    check("C05_correct_and_wrong_judgement", t05_correct_and_wrong_judgement)
    check("C06_replay_and_double_answer", t06_replay_and_double_answer)
    check("C07_reject_unknown_and_foreign", t07_reject_unknown_and_foreign)
    check("C08_no_reading_records_and_f_input_untouched", t08_no_reading_records_and_f_input_untouched)
    check("C09_zero_model_calls", t09_zero_model_calls)
    check("C10_frontend_escaping", t10_frontend_escaping)
    check("C11_no_external_resources_or_audio", t11_no_external_resources_or_audio)
    check("C12_frozen_hashes_and_regression", t12_frozen_hashes_and_regression)
    print(f"D2-6-C RESULT: {len(results)}/12 PASSED")


if __name__ == "__main__":
    main()
