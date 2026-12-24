"""第二阶段 B1 验收：阅读查词与句子讲解（13 项）。

设计稿：PHASE2_B1_DESIGN.md（v3，GPT 终裁授权）。

边界与约定：
- 本脚本只跑 fake / 受控 provider，**不联网**；真实 DeepSeek 记录由单独的 live 脚本产出，
  两类结果分开报告，绝不混在一起。
- 只新增 reading_explain.py / reading_explain_cache.json / acceptance_d2_6_b1.py；
  只改 reading_server.py / frontend/app.js / frontend/styles.css；
  其余冻结文件哈希必须与 docs/d2-5-4/frozen_hashes.json 完全一致。
- 不改任何测试文件；本脚本自身即 B1 的验收测试。
"""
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
from unittest import mock

import kb
import reading
import reading_explain as rx
import reading_llm
import reading_server as rs

HERE = Path(__file__).resolve().parent
FIXTURE = HERE / "reading_fake_fixture.json"
BASELINE = HERE / "docs" / "d2-5-4" / "frozen_hashes.json"
PHASE2_HASHES = HERE / "docs" / "phase2-b1" / "frozen_hashes.json"

MODIFIED_FILES = ["reading_server.py", "frontend/app.js", "frontend/styles.css"]
NEW_FILES = ["reading_explain.py", "reading_explain_cache.json", "acceptance_d2_6_b1.py"]

STORY_TEXT = "Liu Bei has a friend. The friend can help. Zhang Fei sees a dragon."
STORY_TEXT_V2 = "Liu Bei has a friend. The friend can help. Zhang Fei sees a dragon again."
PARITY_TEXT = "Liu Bei has a friend.\nThe friend\u2019s dog can run! Is it here? Yes"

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


def make_story(story_id: str = "story_b1", version: int = 1, text: str = STORY_TEXT,
               scene_id: str = "taoyuan_oath") -> dict:
    return {
        "story_id": story_id,
        "version": version,
        "scene_id": scene_id,
        "title": "B1 验收故事",
        "text": text,
        "word_count": len(rx.tokenize(text)),
        "new_words": [],
        "questions": [
            {"question_id": "q1", "question": "Who has a friend?", "options": ["Liu Bei", "Zhang Fei", "Guan Yu"],
             "correct_option": "Liu Bei", "evidence": "Liu Bei has a friend."},
            {"question_id": "q2", "question": "Who can help?", "options": ["The friend", "A dragon", "Nobody"],
             "correct_option": "The friend", "evidence": "The friend can help."},
            {"question_id": "q3", "question": "What does Zhang Fei see?", "options": ["A dragon", "A horse", "A bird"],
             "correct_option": "A dragon", "evidence": "Zhang Fei sees a dragon."},
        ],
        "check_report": {"ok": True},
        "attempt_count": 0,
        "status": "published",
        "created_at": "2026-12-24T10:00:00+08:00",
    }


class CountingProvider:
    """受控 provider：记录调用次数与 prompt；可注入异常或固定返回。"""

    def __init__(self, responses=None, error=None):
        self.calls = 0
        self.prompts: list[str] = []
        self._responses = list(responses or [])
        self._error = error

    def generate(self, prompt: str, attempt: int = 0) -> str:
        self.calls += 1
        self.prompts.append(prompt)
        if self._error is not None:
            raise self._error
        if self._responses:
            return self._responses.pop(0)
        if "TASK: SENTENCE" in prompt:
            return json.dumps({"explanation_zh": "这句话在讲刘备和他的朋友。",
                               "translation_zh": "刘备有一个朋友。"}, ensure_ascii=False)
        return json.dumps({"lemma": "dragon", "pos": "noun", "meaning_zh": "龙",
                           "context_meaning_zh": "这里指一条龙。"}, ensure_ascii=False)


def word_payload(meaning: str = "龙", context: str = "这里指一条龙。", **extra) -> str:
    data = {"lemma": "dragon", "pos": "noun", "meaning_zh": meaning, "context_meaning_zh": context}
    data.update(extra)
    return json.dumps(data, ensure_ascii=False)


def make_explainer(tmp: Path, provider, kb_obj=None) -> rx.ReadingExplainer:
    return rx.ReadingExplainer(
        cache_path=tmp / "reading_explain_cache.json",
        kb_obj=kb_obj if kb_obj is not None else kb.KnowledgeBase.from_seed(),
        glossary=reading.load_scene_glossary(),
        provider=provider,
    )


def cache_entries(data_dir: Path) -> dict:
    path = data_dir / "reading_explain_cache.json"
    if not path.exists():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))["entries"]


def expect_explain_error(fn, *args, **kwargs) -> rx.ExplainError:
    try:
        fn(*args, **kwargs)
    except rx.ExplainError as err:
        return err
    raise AssertionError("expected ExplainError")


def _pick_indices(story: dict) -> tuple[int, int | None]:
    """挑一个种子词 token（本地可命中）与一个本地未命中 token（若无则 None）。"""
    allowed = kb.KnowledgeBase.from_seed().allowed_words()
    try:
        names = reading.allowed_names(reading.load_scene_glossary(), story["scene_id"])
        name_words = {w.lower() for meta in names.values() for w in meta["surface"].split()}
    except Exception:
        name_words = set()
    tokens = rx.tokenize(story["text"])
    seed_idx = None
    unknown_idx = None
    for token in tokens:
        low = token["surface"].casefold()
        if low in name_words:
            continue
        if low in allowed and seed_idx is None:
            seed_idx = token["index"]
        elif low not in allowed and unknown_idx is None:
            unknown_idx = token["index"]
    assert seed_idx is not None, "验收故事里应至少有一个本地可命中的种子词"
    return seed_idx, unknown_idx


def _pick_pure_unknown(story: dict, tmp: Path) -> dict | None:
    """挑一个本地三级来源都命不中的 token（走纯 LLM 路径）。"""
    probe = rx.ReadingExplainer(
        cache_path=tmp / "probe-never-written.json",
        kb_obj=kb.KnowledgeBase.from_seed(),
        glossary=reading.load_scene_glossary(),
        provider=None,
    )
    try:
        names = reading.allowed_names(reading.load_scene_glossary(), story["scene_id"])
        name_words = {w.casefold() for meta in names.values() for w in meta["surface"].split()}
    except Exception:
        name_words = set()
    for token in rx.tokenize(story["text"]):
        low = token["surface"].casefold()
        if low in name_words:
            continue
        if probe._kb_hit(low) is None:
            return token
    return None


class Client:
    def __init__(self, port: int):
        self.base = f"http://127.0.0.1:{port}"

    def call(self, method: str, path: str, payload=None):
        data = None if payload is None else json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(self.base + path, data=data, method=method,
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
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


def _run_suite(cmd: list[str], markers: list[str], label: str) -> None:
    proc = subprocess.run(cmd, cwd=str(HERE), capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=600)
    out = (proc.stdout or "") + "\n" + (proc.stderr or "")
    assert proc.returncode == 0, f"{label} exit={proc.returncode}\n{out[-2500:]}"
    for marker in markers:
        assert marker in out, f"{label} missing marker {marker!r}\n{out[-2000:]}"


PARITY_SCRIPT = """
import fs from "node:fs";
import vm from "node:vm";

const code = fs.readFileSync(process.argv[2], "utf8");
const text = process.env.EXPLAIN_TEXT;
function makeElement() {
  return {
    innerHTML: "", textContent: "",
    classList: { remove() {}, add() {} },
    listeners: {},
    addEventListener(type, fn) { this.listeners[type] = fn; },
  };
}
const ctx = vm.createContext({
  document: { getElementById() { return makeElement(); } },
  window: { crypto: { randomUUID: () => "x" }, addEventListener() {} },
  AbortSignal: { timeout: () => ({}) },
  fetch: () => Promise.reject(new Error("fetch not expected")),
  console, setTimeout, clearTimeout,
});
vm.runInContext(code, ctx);
const out = vm.runInContext(
  `(() => { const t = tokenizeForExplain(${JSON.stringify(text)});
     return JSON.stringify({ tokens: t.tokens.map((x) => x.surface),
                             sentences: sentenceSpansForExplain(t.norm).map((s) => s.text) }); })()`,
  ctx
);
process.stdout.write(out);
"""


# ---------------------------------------------------------------------------
# 01 种子词零 LLM
# ---------------------------------------------------------------------------

def t01_seed_word_zero_llm():
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        prov = CountingProvider()
        ex = make_explainer(tmp, prov)
        story = make_story()
        res = ex.explain_word(child_id="default", story=story, token_idx=4, word="friend")
        assert prov.calls == 0, f"种子词不应调用模型，实际 {prov.calls} 次"
        assert res["source"] == rx.SOURCE_LOCAL
        assert res["degraded"] is False and res["degraded_reason"] == ""
        assert res["pos"] and res["meaning_zh"]
        assert res["context_meaning_zh"] == ""
        assert res["cached"] is False
        again = ex.explain_word(child_id="default", story=story, token_idx=4, word="friend")
        assert prov.calls == 0 and again["cached"] is True
        assert again["meaning_zh"] == res["meaning_zh"] and again["pos"] == res["pos"]
        keys = list(cache_entries(tmp))
        assert keys == ["w:default:story_b1:1:4:friend"], keys


# ---------------------------------------------------------------------------
# 02 专名走 glossary 零 LLM
# ---------------------------------------------------------------------------

def t02_glossary_name_zero_llm():
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        prov = CountingProvider()
        ex = make_explainer(tmp, prov)
        story = make_story()
        names = reading.allowed_names(reading.load_scene_glossary(), "taoyuan_oath")
        by_canonical = {meta["canonical"]: meta for meta in names.values()}
        for idx, surface in ((0, "Liu"), (1, "Bei"), (9, "Zhang"), (10, "Fei")):
            res = ex.explain_word(child_id="default", story=story, token_idx=idx, word=surface)
            assert prov.calls == 0, f"专名 {surface} 不应调用模型"
            assert res["source"] == rx.SOURCE_GLOSSARY
            assert res["degraded"] is False and res["pos"] == ""
            assert res["lemma"] in by_canonical, res["lemma"]
            assert res["meaning_zh"] == by_canonical[res["lemma"]]["zh"]
        # 专名命中视为完整命中；但明确要「这句话里的意思」时才调模型补语境
        ctx = ex.explain_word(child_id="default", story=story, token_idx=0, word="Liu", need_context=True)
        assert prov.calls == 1
        assert ctx["context_meaning_zh"] and ctx["degraded"] is False


# ---------------------------------------------------------------------------
# 03 未命中词走 LLM 后写缓存，同键幂等
# ---------------------------------------------------------------------------

def t03_unknown_word_llm_then_cache_idempotent():
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        prov = CountingProvider()
        ex = make_explainer(tmp, prov)
        story = make_story()
        res = ex.explain_word(child_id="default", story=story, token_idx=13, word="dragon")
        assert prov.calls == 1
        assert res["source"] == rx.SOURCE_LLM and res["degraded"] is False and res["cached"] is False
        assert res["meaning_zh"] == "龙"
        again = ex.explain_word(child_id="default", story=story, token_idx=13, word="dragon")
        assert prov.calls == 1 and again["cached"] is True and again["meaning_zh"] == "龙"

        sres = ex.explain_sentence(child_id="default", story=story, sent_idx=0,
                                   sentence="Liu Bei has a friend.")
        assert prov.calls == 2
        assert sres["degraded"] is False and sres["cached"] is False
        assert sres["explanation_zh"] and sres["translation_zh"]
        sagain = ex.explain_sentence(child_id="default", story=story, sent_idx=0,
                                     sentence="Liu Bei has a friend.")
        assert prov.calls == 2 and sagain["cached"] is True

        entries = cache_entries(tmp)
        assert len(entries) == 2, entries
        assert "w:default:story_b1:1:13:dragon" in entries
        assert "s:default:story_b1:1:0" in entries
        assert "cached" not in entries["w:default:story_b1:1:13:dragon"]


# ---------------------------------------------------------------------------
# 04 故事升版：新旧不串用，旧版仍可读
# ---------------------------------------------------------------------------

def t04_story_version_isolation():
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        prov = CountingProvider(responses=[word_payload("v1释义", ""), word_payload("v2释义", "")])
        ex = make_explainer(tmp, prov)
        v1 = make_story(version=1, text=STORY_TEXT)
        v2 = make_story(version=2, text=STORY_TEXT_V2)
        r1 = ex.explain_word(child_id="default", story=v1, token_idx=13, word="dragon")
        r2 = ex.explain_word(child_id="default", story=v2, token_idx=13, word="dragon")
        assert prov.calls == 2
        assert r1["meaning_zh"] == "v1释义" and r2["meaning_zh"] == "v2释义"
        r1b = ex.explain_word(child_id="default", story=v1, token_idx=13, word="dragon")
        assert r1b["cached"] is True and r1b["meaning_zh"] == "v1释义" and prov.calls == 2
        keys = set(cache_entries(tmp))
        assert "w:default:story_b1:1:13:dragon" in keys
        assert "w:default:story_b1:2:13:dragon" in keys
        # 旧版仍可读：新版缓存不会覆盖旧版
        assert cache_entries(tmp)["w:default:story_b1:1:13:dragon"]["meaning_zh"] == "v1释义"


# ---------------------------------------------------------------------------
# 05 LLM 失败：不改原文、不写缓存、可重试
# ---------------------------------------------------------------------------

def t05_llm_failure_modes():
    error_cases = [
        ("transport", reading_llm.LLMTransportError("simulated timeout")),
        ("request", reading_llm.LLMRequestError("simulated 500")),
        ("config", reading_llm.LLMConfigError("simulated config")),
        ("format", reading_llm.LLMResponseFormatError("simulated format")),
    ]
    payload_cases = [
        ("code_fence", "```json\n" + word_payload() + "\n```"),
        ("extra_field", word_payload(extra="x")),
        ("invalid_json", "这不是 JSON"),
        ("not_object", "[1, 2, 3]"),
        ("missing_field", json.dumps({"lemma": "dragon", "pos": "noun", "meaning_zh": "龙"},
                                     ensure_ascii=False)),
        ("field_not_string", json.dumps({"lemma": "dragon", "pos": "noun", "meaning_zh": 123,
                                         "context_meaning_zh": "x"}, ensure_ascii=False)),
        ("empty_meaning", word_payload("   ", "x")),
        ("too_long", word_payload("龙" * 500, "x")),
    ]
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        story = make_story()
        original_text = story["text"]

        def assert_no_cache(label: str):
            assert cache_entries(tmp) == {}, f"{label} 不应写缓存：{cache_entries(tmp)}"
            assert story["text"] == original_text, f"{label} 不应改动故事正文"

        for label, err in error_cases:
            prov = CountingProvider(error=err)
            ex = make_explainer(tmp, prov)
            e = expect_explain_error(ex.explain_word, child_id="default", story=story,
                                     token_idx=13, word="dragon")
            assert e.status in (422, 503) and e.code in ("explain_failed", "explain_unavailable"), (label, e.status)
            assert prov.calls == 1
            assert_no_cache(label)
            degraded = ex.explain_word(child_id="default", story=story, token_idx=4, word="friend",
                                       need_context=True)
            assert degraded["degraded"] is True and degraded["meaning_zh"]
            assert degraded["context_meaning_zh"] == "" and degraded["cached"] is False
            assert degraded["source"] == rx.SOURCE_LOCAL
            assert prov.calls == 2
            assert_no_cache(label + "/degrade")

        for label, payload in payload_cases:
            prov = CountingProvider(responses=[payload])
            ex = make_explainer(tmp, prov)
            e = expect_explain_error(ex.explain_word, child_id="default", story=story,
                                     token_idx=13, word="dragon")
            assert e.status == 422 and e.code == "explain_failed", (label, e.status, e.code)
            assert prov.calls == 1
            assert_no_cache(label)
            prov_s = CountingProvider(responses=[payload])
            ex_s = make_explainer(tmp, prov_s)
            es = expect_explain_error(ex_s.explain_sentence, child_id="default", story=story,
                                      sent_idx=0, sentence="Liu Bei has a friend.")
            assert es.status == 422 and es.code == "explain_failed", (label, es.status)
            assert prov_s.calls == 1
            assert_no_cache(label + "/sentence")

        # 失败后可重试：换成正常 provider 即成功，且仍不产生脏缓存
        good = CountingProvider()
        ex = make_explainer(tmp, good)
        ok = ex.explain_word(child_id="default", story=story, token_idx=13, word="dragon")
        assert ok["degraded"] is False and ok["meaning_zh"] == "龙" and good.calls == 1
        assert len(cache_entries(tmp)) == 1


# ---------------------------------------------------------------------------
# 06 索引/文本不匹配 + 前端同口径
# ---------------------------------------------------------------------------

def t06_index_text_mismatch_and_frontend_parity():
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        prov = CountingProvider()
        ex = make_explainer(tmp, prov)
        story = make_story()
        word_cases = [
            {"token_idx": -1, "word": "friend"},
            {"token_idx": 999, "word": "friend"},
            {"token_idx": True, "word": "friend"},
            {"token_idx": 1.5, "word": "friend"},
            {"token_idx": "4", "word": "friend"},
            {"token_idx": 4, "word": "dragon"},
            {"token_idx": 4, "word": ""},
            {"token_idx": 4, "word": "朋友"},
            {"token_idx": 4, "word": "friend "},
        ]
        for kw in word_cases:
            e = expect_explain_error(ex.explain_word, child_id="default", story=story, **kw)
            assert e.status == 400 and e.code == "invalid_request", (kw, e.status, e.code)
        sentence_cases = [
            {"sent_idx": -1, "sentence": "Liu Bei has a friend."},
            {"sent_idx": 99, "sentence": "Liu Bei has a friend."},
            {"sent_idx": 0, "sentence": "Liu Bei has a friend!"},
            {"sent_idx": 0, "sentence": ""},
            {"sent_idx": 0, "sentence": "朋友"},
        ]
        for kw in sentence_cases:
            e = expect_explain_error(ex.explain_sentence, child_id="default", story=story, **kw)
            assert e.status == 400 and e.code == "invalid_request", (kw, e.status, e.code)
        e = expect_explain_error(ex.explain_word, child_id="bad id!", story=story,
                                 token_idx=4, word="friend")
        assert e.status == 400
        e = expect_explain_error(ex.explain_word, child_id="default", story={},
                                 token_idx=0, word="a")
        assert e.status == 404 and e.code == "story_not_found"
        assert prov.calls == 0, "非法请求不应调用模型"
        assert cache_entries(tmp) == {}, "非法请求不应写缓存"

        # 前端 token / 句子切分必须与服务端同口径
        script = tmp / "parity.mjs"
        script.write_text(PARITY_SCRIPT, encoding="utf-8")
        proc = subprocess.run(["node", str(script), str(HERE / "frontend" / "app.js")],
                              capture_output=True, text=True, encoding="utf-8",
                              env={**os.environ, "EXPLAIN_TEXT": PARITY_TEXT}, timeout=120)
        assert proc.returncode == 0, proc.stderr[-1500:]
        js = json.loads(proc.stdout)
        py_tokens = [t["surface"] for t in rx.tokenize(PARITY_TEXT)]
        py_sentences = rx.split_sentences(PARITY_TEXT)
        assert js["tokens"] == py_tokens, (js["tokens"], py_tokens)
        assert js["sentences"] == py_sentences, (js["sentences"], py_sentences)


# ---------------------------------------------------------------------------
# 07 隐私与噪点：送模型只有「单词 + 该句英文」
# ---------------------------------------------------------------------------

def t07_privacy_and_noise():
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        prov = CountingProvider()
        ex = make_explainer(tmp, prov)
        story = make_story()
        ex.explain_word(child_id="kid_secret", story=story, token_idx=13, word="dragon")
        prompt = prov.prompts[-1]
        assert "WORD: dragon" in prompt
        assert "SENTENCE: Zhang Fei sees a dragon." in prompt
        assert "kid_secret" not in prompt and "child_id" not in prompt
        ex.explain_sentence(child_id="kid_secret", story=story, sent_idx=2,
                            sentence="Zhang Fei sees a dragon.")
        sprompt = prov.prompts[-1]
        assert "SENTENCE: Zhang Fei sees a dragon." in sprompt
        assert "kid_secret" not in sprompt
        for key in cache_entries(tmp):
            assert key.startswith(("w:kid_secret:", "s:kid_secret:")), key
            assert "Liu Bei" not in key and "dragon." not in key
        # 中文/符号噪点不会进入请求体：服务端只接受与正文逐字一致的 token / 句子
        for bad in ("朋友", "dragon!", "dragon。"):
            e = expect_explain_error(ex.explain_word, child_id="kid_secret", story=story,
                                     token_idx=13, word=bad)
            assert e.status == 400


# ---------------------------------------------------------------------------
# 09 回归：既有冻结套件全绿
# ---------------------------------------------------------------------------

def t09_regression_suites():
    _run_suite([sys.executable, "acceptance_d2_5_2.py"], ["D2-5-2 RESULT: 18/18 PASSED"], "D2-5-2")
    _run_suite([sys.executable, "acceptance_d2_5_3.py"], ["D2-5-3 RESULT: 15/15 PASSED"], "D2-5-3")
    _run_suite(["node", "frontend_submit_lock_test.mjs"],
               ["FRONTEND SUBMIT LOCK: 3/3 PASSED"], "frontend submit lock")
    _run_suite([sys.executable, "acceptance_d2_4.py"],
               ["OFFLINE_STATIC: PASS", "OFFLINE_REGRESSION: PASS", "OFFLINE: PASS",
                "LIVE: SKIPPED", "D2-4-S4: OFFLINE PASS / LIVE PENDING"], "D2-4 offline")
    _run_suite([sys.executable, "acceptance_d2_5_4.py"], ["D2-5-4 RESULT: 8/8 PASSED"], "D2-5-4")


# ---------------------------------------------------------------------------
# 10 HTTP 层：越界 / 篡改 / 不存在 → 400/404，零 LLM、零缓存
# ---------------------------------------------------------------------------

def t10_http_tamper_and_out_of_range():
    with tempfile.TemporaryDirectory() as d:
        data_dir = Path(d)
        prov = CountingProvider()
        provider_builds: list[bool] = []

        def build_provider(self):
            provider_builds.append(True)
            return prov

        with mock.patch.object(rs.ReadingHandler, "_build_explain_provider", build_provider):
            srv, cli = _start(data_dir, mode="fake", fixture_path=FIXTURE)
            try:
                st, gen = cli.call("POST", "/api/reading/generate", {"scene_id": "taoyuan_oath"})
                assert st == 200 and gen["ok"] is True, gen
                story = gen["story"]
                tokens = rx.tokenize(story["text"])
                sentences = rx.split_sentences(story["text"])
                seed_idx, _ = _pick_indices(story)
                pure_unknown = _pick_pure_unknown(story, data_dir)
                base = {"story_id": story["story_id"], "story_version": story["version"]}
                other_surface = tokens[(seed_idx + 1) % len(tokens)]["surface"]

                bad_requests = [
                    ("/api/reading/explain/word", {**base, "token_idx": -1,
                                                   "word": tokens[seed_idx]["surface"]}, 400),
                    ("/api/reading/explain/word", {**base, "token_idx": len(tokens) + 100,
                                                   "word": tokens[seed_idx]["surface"]}, 400),
                    ("/api/reading/explain/word", {**base, "token_idx": seed_idx,
                                                   "word": other_surface}, 400),
                    ("/api/reading/explain/word", {**base, "token_idx": seed_idx,
                                                   "word": tokens[seed_idx]["surface"],
                                                   "need_context": "yes"}, 400),
                    ("/api/reading/explain/word", {**base, "token_idx": seed_idx,
                                                   "word": tokens[seed_idx]["surface"],
                                                   "extra": "x"}, 400),
                    ("/api/reading/explain/word", {**base, "token_idx": seed_idx,
                                                   "word": tokens[seed_idx]["surface"],
                                                   "child_id": "bad id!"}, 400),
                    ("/api/reading/explain/word", {**base, "story_id": "story_not_exist",
                                                   "token_idx": seed_idx,
                                                   "word": tokens[seed_idx]["surface"]}, 404),
                    ("/api/reading/explain/word", {**base, "story_version": story["version"] + 50,
                                                   "token_idx": seed_idx,
                                                   "word": tokens[seed_idx]["surface"]}, 404),
                    ("/api/reading/explain/sentence", {**base, "sent_idx": -1,
                                                       "sentence": sentences[0]}, 400),
                    ("/api/reading/explain/sentence", {**base, "sent_idx": len(sentences) + 100,
                                                       "sentence": sentences[0]}, 400),
                    ("/api/reading/explain/sentence", {**base, "sent_idx": 0,
                                                       "sentence": sentences[0] + " hacked"}, 400),
                    ("/api/reading/explain/sentence", {**base, "sent_idx": 0,
                                                       "sentence": sentences[0], "extra": "x"}, 400),
                ]
                for path, payload, expect in bad_requests:
                    st, body = cli.call("POST", path, payload)
                    assert st == expect, (path, payload, st, body)
                    assert body.get("ok") is False and body["error"]["code"] in (
                        "invalid_request", "story_not_found"), body
                assert prov.calls == 0, f"非法请求不应调用模型，实际 {prov.calls}"
                assert provider_builds == [], "非法请求不应初始化 LLM Provider"
                assert cache_entries(data_dir) == {}, "非法请求不应写缓存"

                # 合法请求：正常返回
                st, body = cli.call("POST", "/api/reading/explain/word",
                                    {**base, "token_idx": seed_idx, "word": tokens[seed_idx]["surface"]})
                assert st == 200 and body["ok"] is True, body
                assert body["source"] == "local" and body["degraded"] is False and body["cached"] is False
                st, body2 = cli.call("POST", "/api/reading/explain/word",
                                     {**base, "token_idx": seed_idx, "word": tokens[seed_idx]["surface"]})
                assert st == 200 and body2["cached"] is True
                assert provider_builds == [], "本地命中和缓存命中不应初始化 LLM Provider"

                if pure_unknown is not None:
                    st, body3 = cli.call("POST", "/api/reading/explain/word",
                                         {**base, "token_idx": pure_unknown["index"],
                                          "word": pure_unknown["surface"]})
                    assert st == 200 and body3["source"] == "llm" and body3["degraded"] is False, body3
                else:
                    body3 = {}
                st, body4 = cli.call("POST", "/api/reading/explain/word",
                                     {**base, "token_idx": seed_idx,
                                      "word": tokens[seed_idx]["surface"], "need_context": True})
                assert st == 200 and body4["context_meaning_zh"] and body4["degraded"] is False, body4
                assert prov.calls >= 1, "需要语境含义时必须真正调用模型"
                assert provider_builds, "真正需要语境讲解时才初始化 LLM Provider"

                st, sbody = cli.call("POST", "/api/reading/explain/sentence",
                                     {**base, "sent_idx": 0, "sentence": sentences[0]})
                assert st == 200 and sbody["degraded"] is False
                assert sbody["explanation_zh"] and sbody["translation_zh"]

                dumped = json.dumps([body, body2, body3, body4, sbody], ensure_ascii=False)
                for secret in ("Authorization", "api_key", "READING_LLM_API_KEY", "Bearer"):
                    assert secret not in dumped
            finally:
                _stop(srv)

    # LIVE 模式且未配置 API Key：本地完整命中与缓存命中仍成功；真正需要 LLM 才返回服务不可用
    with tempfile.TemporaryDirectory() as d2:
        data_dir2 = Path(d2)
        srv_f, cli_f = _start(data_dir2, mode="fake", fixture_path=FIXTURE)
        try:
            st, gen = cli_f.call("POST", "/api/reading/generate", {"scene_id": "taoyuan_oath"})
            assert st == 200 and gen["ok"] is True, gen
        finally:
            _stop(srv_f)
        story = gen["story"]
        tokens = rx.tokenize(story["text"])
        sentences = rx.split_sentences(story["text"])
        seed_idx, _ = _pick_indices(story)
        pure_unknown = _pick_pure_unknown(story, data_dir2)
        base = {"story_id": story["story_id"], "story_version": story["version"]}
        builds: list[bool] = []
        orig_build = rs.ReadingHandler._build_explain_provider

        def counting_build(self):
            builds.append(True)
            return orig_build(self)

        key_env = "READING_LLM_API_KEY"
        saved_key = os.environ.pop(key_env, None)
        try:
            with mock.patch.object(rs.ReadingHandler, "_build_explain_provider", counting_build):
                srv_l, cli_l = _start(data_dir2, mode="live",
                                      llm_config_path=HERE / "reading_llm_config.json")
                try:
                    st, b1 = cli_l.call("POST", "/api/reading/explain/word",
                                        {**base, "token_idx": seed_idx,
                                         "word": tokens[seed_idx]["surface"]})
                    assert st == 200 and b1["source"] == "local" and b1["degraded"] is False, b1
                    st, b2 = cli_l.call("POST", "/api/reading/explain/word",
                                        {**base, "token_idx": seed_idx,
                                         "word": tokens[seed_idx]["surface"]})
                    assert st == 200 and b2["cached"] is True, b2
                    assert builds == [], "无密钥时本地命中与缓存命中不应初始化 LLM Provider"

                    # 句子讲解不设降级：必须明确失败
                    st, s1 = cli_l.call("POST", "/api/reading/explain/sentence",
                                        {**base, "sent_idx": 0, "sentence": sentences[0]})
                    assert st == 503 and s1["error"]["code"] == "explain_unavailable", (st, s1)

                    # 需要语境但本地有确认释义：按契约降级返回，不阻断阅读
                    st, b3 = cli_l.call("POST", "/api/reading/explain/word",
                                        {**base, "token_idx": seed_idx,
                                         "word": tokens[seed_idx]["surface"], "need_context": True})
                    assert st == 200 and b3["degraded"] is True and b3["degraded_reason"], b3
                    assert b3["meaning_zh"] and b3["context_meaning_zh"] == ""

                    # 本地完全没有可用释义：必须明确失败，不返回半成品
                    if pure_unknown is not None:
                        st, b4 = cli_l.call("POST", "/api/reading/explain/word",
                                            {**base, "token_idx": pure_unknown["index"],
                                             "word": pure_unknown["surface"]})
                        assert st == 503 and b4["error"]["code"] == "explain_unavailable", (st, b4)
                    assert builds, "真正需要 LLM 时才初始化 Provider"
                    entries = cache_entries(data_dir2)
                    assert len(entries) == 1, entries
                    assert list(entries)[0].endswith(tokens[seed_idx]["surface"].casefold()), entries
                finally:
                    _stop(srv_l)
        finally:
            if saved_key is not None:
                os.environ[key_env] = saved_key


# ---------------------------------------------------------------------------
# 11 child_id 缓存严格隔离
# ---------------------------------------------------------------------------

def t11_child_id_cache_isolation():
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        prov = CountingProvider(responses=[word_payload("A释义", ""), word_payload("B释义", ""),
                                           word_payload("C释义", "")])
        ex = make_explainer(tmp, prov)
        story = make_story()
        ra = ex.explain_word(child_id="kid_a", story=story, token_idx=13, word="dragon")
        rb = ex.explain_word(child_id="kid_b", story=story, token_idx=13, word="dragon")
        assert prov.calls == 2
        assert ra["meaning_zh"] == "A释义" and rb["meaning_zh"] == "B释义"
        ra2 = ex.explain_word(child_id="kid_a", story=story, token_idx=13, word="dragon")
        assert ra2["cached"] is True and ra2["meaning_zh"] == "A释义" and prov.calls == 2
        rc = ex.explain_word(child_id="kid_c", story=story, token_idx=13, word="dragon")
        assert rc["cached"] is False and rc["meaning_zh"] == "C释义" and prov.calls == 3
        keys = set(cache_entries(tmp))
        assert len(keys) == 3
        assert {k.split(":")[1] for k in keys} == {"kid_a", "kid_b", "kid_c"}

    with tempfile.TemporaryDirectory() as d:
        data_dir = Path(d)
        prov = CountingProvider(responses=[
            json.dumps({"explanation_zh": "默认孩子的讲解", "translation_zh": "默认孩子的翻译"},
                       ensure_ascii=False),
            json.dumps({"explanation_zh": "另一个孩子的讲解", "translation_zh": "另一个孩子的翻译"},
                       ensure_ascii=False),
        ])
        with mock.patch.object(rs.ReadingHandler, "_build_explain_provider", lambda self: prov):
            srv, cli = _start(data_dir, mode="fake", fixture_path=FIXTURE)
            try:
                st, gen = cli.call("POST", "/api/reading/generate", {"scene_id": "taoyuan_oath"})
                story = gen["story"]
                tokens = rx.tokenize(story["text"])
                sentences = rx.split_sentences(story["text"])
                base = {"story_id": story["story_id"], "story_version": story["version"]}
                st, first = cli.call("POST", "/api/reading/explain/sentence",
                                     {**base, "sent_idx": 0, "sentence": sentences[0]})
                assert st == 200 and first["cached"] is False
                st, second = cli.call("POST", "/api/reading/explain/sentence",
                                      {**base, "sent_idx": 0, "sentence": sentences[0],
                                       "child_id": "kid_b"})
                assert st == 200 and second["cached"] is False
                assert second["translation_zh"] != first["translation_zh"]
                assert prov.calls == 2
                keys = set(cache_entries(data_dir))
                assert len(keys) == 2
                assert {k.split(":")[1] for k in keys} == {"default", "kid_b"}
                assert len(tokens) > 0
            finally:
                _stop(srv)


# ---------------------------------------------------------------------------
# 12 缓存损坏：明确拒收且不覆盖原文件
# ---------------------------------------------------------------------------

def t12_corrupt_cache_rejected():
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        path = tmp / "reading_explain_cache.json"
        story = make_story()
        for raw in (b"{ not json", b"[]", json.dumps({"schema_version": 2, "entries": {}}).encode(),
                    json.dumps({"schema_version": 1, "entries": []}).encode()):
            path.write_bytes(raw)
            prov = CountingProvider()
            ex = make_explainer(tmp, prov)
            e = expect_explain_error(ex.explain_word, child_id="default", story=story,
                                     token_idx=13, word="dragon")
            assert e.status == 500 and e.code == "explain_cache_corrupt", (raw, e.status, e.code)
            es = expect_explain_error(ex.explain_sentence, child_id="default", story=story,
                                      sent_idx=0, sentence="Liu Bei has a friend.")
            assert es.status == 500 and es.code == "explain_cache_corrupt"
            e2 = expect_explain_error(ex.cache.set, "w:x", {"a": 1})
            assert e2.status == 500 and e2.code == "explain_cache_corrupt"
            assert path.read_bytes() == raw, "缓存损坏时绝不能覆盖原文件"
            assert prov.calls == 0

    with tempfile.TemporaryDirectory() as d:
        data_dir = Path(d)
        path = data_dir / "reading_explain_cache.json"
        path.write_bytes(b"{ broken")
        prov = CountingProvider()
        with mock.patch.object(rs.ReadingHandler, "_build_explain_provider", lambda self: prov):
            srv, cli = _start(data_dir, mode="fake", fixture_path=FIXTURE)
            try:
                st, gen = cli.call("POST", "/api/reading/generate", {"scene_id": "taoyuan_oath"})
                story = gen["story"]
                tokens = rx.tokenize(story["text"])
                seed_idx, _ = _pick_indices(story)
                st, body = cli.call("POST", "/api/reading/explain/word",
                                    {"story_id": story["story_id"], "story_version": story["version"],
                                     "token_idx": seed_idx, "word": tokens[seed_idx]["surface"]})
                assert st == 500 and body["error"]["code"] == "explain_cache_corrupt", (st, body)
                assert path.read_bytes() == b"{ broken"
                assert prov.calls == 0
            finally:
                _stop(srv)


# ---------------------------------------------------------------------------
# 13 降级两场景 + 句子成功响应恒 degraded=false
# ---------------------------------------------------------------------------

def t13_degrade_two_scenarios():
    with tempfile.TemporaryDirectory() as d:
        tmp = Path(d)
        story = make_story()

        # 13-1：缺词性但有本地确认释义 + LLM 失败 → 返回已有释义且 degraded=true
        kb_obj = kb.KnowledgeBase()
        kb_obj.vocab["friend"] = {"meaning": "", "pos": "", "status": "confirmed", "source": "test"}
        prov = CountingProvider(error=reading_llm.LLMTransportError("simulated timeout"))
        ex = make_explainer(tmp, prov, kb_obj=kb_obj)
        res = ex.explain_word(child_id="default", story=story, token_idx=4, word="friend")
        assert prov.calls == 1, "缺词性必须先尝试模型补全"
        assert res["degraded"] is True and res["degraded_reason"]
        assert res["meaning_zh"] == "朋友" and res["pos"] == ""
        assert res["source"] == rx.SOURCE_LOCAL and res["cached"] is False
        assert cache_entries(tmp) == {}, "降级返回不写缓存"

        # 13-2：缺释义且无其他可用本地确认释义 + LLM 失败 → 规定失败状态，不写缓存、不返回半成品
        kb_empty = kb.KnowledgeBase()
        prov2 = CountingProvider(error=reading_llm.LLMTransportError("simulated timeout"))
        ex2 = make_explainer(tmp, prov2, kb_obj=kb_empty)
        e = expect_explain_error(ex2.explain_word, child_id="default", story=story,
                                 token_idx=4, word="friend")
        assert e.status in (422, 503) and e.code in ("explain_failed", "explain_unavailable")
        assert prov2.calls == 1
        assert cache_entries(tmp) == {}

        # 句子讲解不设降级：成功响应恒 degraded=false
        prov3 = CountingProvider()
        ex3 = make_explainer(tmp, prov3)
        sres = ex3.explain_sentence(child_id="default", story=story, sent_idx=0,
                                    sentence="Liu Bei has a friend.")
        assert sres["degraded"] is False
        assert "degraded_reason" not in sres
        # 句子 LLM 失败一律失败，不返回半成品
        prov4 = CountingProvider(error=reading_llm.LLMTransportError("simulated timeout"))
        ex4 = make_explainer(tmp, prov4)
        es = expect_explain_error(ex4.explain_sentence, child_id="default", story=story,
                                  sent_idx=1, sentence="The friend can help.")
        assert es.status in (422, 503)


# ---------------------------------------------------------------------------
# 08 冻结哈希：32 项不变 + 3 项记录新哈希 + 3 项新增文件
# ---------------------------------------------------------------------------

def t08_frozen_hashes():
    baseline = json.loads(BASELINE.read_text(encoding="utf-8"))
    assert isinstance(baseline, dict) and baseline, "基线哈希文件异常"
    unchanged = {}
    modified = {}
    for rel, old in baseline.items():
        path = HERE / rel
        assert path.exists(), f"基线文件缺失：{rel}"
        cur = _hash_file(path)
        if rel in MODIFIED_FILES:
            assert cur != old, f"{rel} 应已按 B1 授权变更"
            modified[rel] = {"baseline": old, "current": cur}
        else:
            assert cur == old, f"冻结文件被改动：{rel}\n基线 {old}\n当前 {cur}"
            unchanged[rel] = {"baseline": old, "current": cur}
    assert set(modified) == set(MODIFIED_FILES), modified
    assert len(unchanged) == len(baseline) - len(MODIFIED_FILES)

    new_files = {}
    for rel in NEW_FILES:
        path = HERE / rel
        assert path.exists(), f"新增文件缺失：{rel}"
        new_files[rel] = {"current": _hash_file(path)}

    payload = {
        "baseline_source": "docs/d2-5-4/frozen_hashes.json",
        "unchanged_count": len(unchanged),
        "modified_files": modified,
        "new_files": new_files,
        "unchanged_files": unchanged,
        "notes": ("reading_explain_cache.json 是派生缓存：此处记录的是仓库内空骨架哈希，"
                  "运行时会写入真实缓存内容，属预期变化，不参与冻结比对。"),
    }
    _write_json(PHASE2_HASHES, payload)


def main():
    check("01_seed_word_zero_llm", t01_seed_word_zero_llm)
    check("02_glossary_name_zero_llm", t02_glossary_name_zero_llm)
    check("03_unknown_word_llm_then_cache_idempotent", t03_unknown_word_llm_then_cache_idempotent)
    check("04_story_version_isolation", t04_story_version_isolation)
    check("05_llm_failure_modes", t05_llm_failure_modes)
    check("06_index_text_mismatch_and_frontend_parity", t06_index_text_mismatch_and_frontend_parity)
    check("07_privacy_and_noise", t07_privacy_and_noise)
    check("09_regression_suites", t09_regression_suites)
    check("10_http_tamper_and_out_of_range", t10_http_tamper_and_out_of_range)
    check("11_child_id_cache_isolation", t11_child_id_cache_isolation)
    check("12_corrupt_cache_rejected", t12_corrupt_cache_rejected)
    check("13_degrade_two_scenarios", t13_degrade_two_scenarios)
    check("08_frozen_hashes", t08_frozen_hashes)
    print(f"D2-6-B1 RESULT: {len(results)}/13 PASSED")


if __name__ == "__main__":
    main()
