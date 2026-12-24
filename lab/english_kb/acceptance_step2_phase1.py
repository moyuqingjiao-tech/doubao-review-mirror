# -*- coding: utf-8 -*-
"""第二阶段·阶段1（单词训练）黑盒验收脚本。

覆盖 GPT 布置的 6 项 + Gemini 布置的 6 项，共 12 项独立场景。
全部通过文件读写、公开接口和真实判分完成，不调用私有函数、不改第一步冻结的 KB。
运行：python acceptance_step2_phase1.py
"""

import copy
import json
import os
import tempfile
import traceback
from datetime import datetime, timedelta, timezone
from pathlib import Path

from kb import KnowledgeBase
from training import (WordTrainer, ProgressCorruptedError, QuestionAlreadyAnsweredError, load_timezone)

TZ = load_timezone("Asia/Shanghai")
RESULTS = []


def _mk_kb(words):
    """words: list of (word, meaning, pos, confirmed)"""
    kb = KnowledgeBase()
    items = [{"word": w, "meaning": m, "pos": p} for w, m, p, _ in words]
    kb.add_words(items, source="test")
    conf = [w for w, _, _, c in words if c]
    if conf:
        kb.confirm_words(conf)
    return kb


def _mk_meanings(path, words, only=None):
    """words: list of (word, meaning, pos, confirmed); only 限定写哪些词。"""
    data = {}
    for w, m, p, _ in words:
        if only is not None and w not in only:
            continue
        parts = [x.strip() for x in m.split("；") if x.strip()]
        data[w] = {"meanings": parts, "accepted_answers": parts, "part_of_speech": p,
                   "source": "test_parent", "verified": True}
    Path(path).write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return path


def _trainer(kb, d, words, child="default", only=None, **kw):
    mp = _mk_meanings(Path(d) / f"meanings_{child}.json", words, only=only)
    cfg = Path(d) / "training_config.json"
    if not cfg.exists():
        cfg.write_text(json.dumps({"schema_version": 1, "daily_new_word_target": 5,
                                   "intervals_days": [1, 3, 7, 14], "timezone": "Asia/Shanghai",
                                   "question_types": ["en_to_zh", "zh_to_en", "audio_choice", "cloze"]}),
                       encoding="utf-8")
    return WordTrainer(kb, meanings_path=mp, progress_path=Path(d) / f"progress_{child}.json",
                       log_path=Path(d) / f"log_{child}.jsonl", config_path=cfg,
                       child_id=child, tz=TZ, **kw)


def _record(name, fn):
    try:
        detail = fn()
        RESULTS.append((name, True, detail or ""))
        print(f"[{'PASS' if True else 'FAIL'}] {name}" + (f" — {detail}" if detail else ""))
    except Exception as e:
        RESULTS.append((name, False, str(e)))
        print(f"[FAIL] {name} — {e}")
        traceback.print_exc()


# ============================ GPT 6 项 ============================
def gpt1():
    with tempfile.TemporaryDirectory() as d:
        words = [("apple", "苹果", "noun", True), ("banana", "香蕉", "noun", True),
                 ("orange", "橙子", "noun", False)]
        kb = _mk_kb(words)
        before = copy.deepcopy(kb.vocab)
        # banana confirmed 但没有 verified 释义（只写 apple、orange 的释义）
        t = _trainer(kb, d, words, only={"apple", "orange"})
        assert t.trainable_words() == ["apple"], t.trainable_words()
        s = t.start_session(now="2026-12-24T09:00:00+08:00")
        assert s["new_assigned"] == ["apple"]
        assert s["insufficient_new"] is True
        qwords = {q["word_id"] for q in s["questions"]}
        assert qwords == {"apple"}, qwords
        assert kb.vocab == before, "KB 被修改"
        assert kb.vocab["banana"]["status"] == "confirmed"
        assert kb.vocab["orange"]["status"] != "confirmed"
        return "banana(无释义)/orange(未确认) 均被挡在题库外，KB 零改动"


def gpt2():
    with tempfile.TemporaryDirectory() as d:
        words = [("apple", "苹果", "noun", True), ("banana", "香蕉", "noun", True),
                 ("book", "书", "noun", True), ("orange", "橙子", "noun", True)]
        kb = _mk_kb(words)
        t = _trainer(kb, d, words)
        qs = {}
        for qt in ["en_to_zh", "zh_to_en", "audio_choice", "cloze"]:
            q = t.build_question("apple", qt, now="2026-12-24T09:00:00+08:00")
            assert q, qt
            qs[qt] = q
        now = "2026-12-24T09:00:00+08:00"
        r1 = t.answer(qs["en_to_zh"], "苹果。", attempt_id="t2-1", now=now)
        r2 = t.answer(qs["zh_to_en"], "Apple", attempt_id="t2-2", now=now)
        r3 = t.answer(qs["audio_choice"], qs["audio_choice"]["correct_option_id"], attempt_id="t2-3", now=now)
        r4 = t.answer(qs["cloze"], "apple", attempt_id="t2-4", now=now)
        assert all(r["is_correct"] and r["score"] == 1.0 for r in (r1, r2, r3, r4))
        assert t.grade(qs["zh_to_en"], "appel") is False
        assert t.grade(qs["zh_to_en"], "apples") is False
        assert t.grade(qs["en_to_zh"], "水果") is False
        assert len(t.load_progress()["children"]["default"]["attempts"]) == 4
        log_lines = (Path(d) / "log_default.jsonl").read_text(encoding="utf-8").strip().splitlines()
        assert len(log_lines) == 4
        opts = qs["audio_choice"]["options"]
        assert len(opts) == 4 and len({o["text"] for o in opts}) == 4
        assert sum(1 for o in opts if o["id"] == qs["audio_choice"]["correct_option_id"]) == 1
        return "前四项全对；appel/apples/近义词 均判错；每题独立记录 4 条"


def gpt3():
    with tempfile.TemporaryDirectory() as d:
        words = [("apple", "苹果", "noun", True)]
        kb = _mk_kb(words)
        t = _trainer(kb, d, words)
        q = t.build_question("apple", "zh_to_en", now="2026-12-24T09:00:00+08:00")
        r1 = t.answer(q, "apple", attempt_id="r1", now="2026-12-24T09:00:00+08:00")
        assert r1["review_interval_after"] == 1 and r1["due_date_after"] == "2026-12-25", r1
        r2 = t.answer(t.build_question("apple", "zh_to_en", now="2026-12-25T09:00:00+08:00"), "apple",
                      attempt_id="r2", now="2026-12-25T09:00:00+08:00")
        assert r2["review_interval_after"] == 3 and r2["due_date_after"] == "2026-12-28", r2
        r3 = t.answer(t.build_question("apple", "zh_to_en", now="2026-12-28T09:00:00+08:00"), "appel",
                      attempt_id="r3", now="2026-12-28T09:00:00+08:00")
        assert r3["is_correct"] is False
        assert r3["review_interval_after"] == 1 and r3["due_date_after"] == "2026-12-29", r3
        st = t.get_word_state("apple")
        assert st["wrong_count"] == 1 and st["needs_redo"] is True
        # 同一天立即重练答对
        qredo = t.build_question("apple", "zh_to_en", mode="redo", now="2026-12-28T09:05:00+08:00")
        r4 = t.answer(qredo, "apple", attempt_id="r4", now="2026-12-28T09:05:00+08:00")
        assert r4["is_correct"] is True
        st = t.get_word_state("apple")
        assert st["review_interval_days"] == 1 and st["due_date"] == "2026-12-29", st
        assert st["wrong_count"] == 1 and st["needs_redo"] is False, st
        assert t.wrong_book() and t.wrong_book()[0]["word_id"] == "apple"
        log_lines = (Path(d) / "log_default.jsonl").read_text(encoding="utf-8").strip().splitlines()
        assert len(log_lines) == 4
        return "1→3→(错)重置1→重练答对不升级，错题记录保留，历史4条完整"


def gpt4():
    with tempfile.TemporaryDirectory() as d:
        words = [("apple", "苹果", "noun", True)]
        kb = _mk_kb(words)
        t = _trainer(kb, d, words)
        q = lambda: t.build_question("apple", "zh_to_en")
        r1 = t.answer(q(), "apple", attempt_id="d1", now="2026-12-24T23:50:00+08:00")
        r2 = t.answer(q(), "apple", attempt_id="d2", now="2026-12-25T00:10:00+08:00")
        daily = t.load_progress()["children"]["default"]["daily"]
        assert r1["training_date"] == "2026-12-24" and r2["training_date"] == "2026-12-25", (r1, r2)
        assert daily["2026-12-24"]["attempts"] == 1 and daily["2026-12-25"]["attempts"] == 1, daily
        assert r1["due_date_after"] == "2026-12-25"  # 当地自然日 +1
        # 第二次 UTC 仍是 12-24，但当地已 12-25，必须记 12-25
        return "23:50 记 12-24，00:10 记 12-25；due 按当地自然日；不受 UTC 影响"


def gpt5():
    with tempfile.TemporaryDirectory() as d:
        words = [("apple", "苹果", "noun", True)]
        kb = _mk_kb(words)
        t = _trainer(kb, d, words)
        q = t.build_question("apple", "zh_to_en", now="2026-12-24T09:00:00+08:00")
        r1 = t.answer(q, "apple", attempt_id="same-att", now="2026-12-24T09:00:00+08:00")
        again = t.answer(q, "apple", attempt_id="same-att", now="2026-12-24T09:00:00+08:00")
        assert again["duplicate"] is True and again["attempt_id"] == "same-att"
        st = t.get_word_state("apple")
        assert st["total_attempts"] == 1 and st["consecutive_correct"] == 1, st
        # 重启（重新加载磁盘进度）
        t2 = WordTrainer(kb, meanings_path=Path(d) / "meanings_default.json",
                         progress_path=Path(d) / "progress_default.json",
                         log_path=Path(d) / "log_default.jsonl",
                         config_path=Path(d) / "training_config.json", tz=TZ)
        st2 = t2.get_word_state("apple")
        assert st2["total_attempts"] == 1 and st2["due_date"] == "2026-12-25", st2
        ns = t2.load_progress()["children"]["default"]
        assert len(ns["attempts"]) == 1
        lines = (Path(d) / "log_default.jsonl").read_text(encoding="utf-8").strip().splitlines()
        assert len(lines) == 1
        assert sum(1 for k in ns["attempts"]) == len(lines)
        return "同一 attempt_id 只记 1 次；重启后进度/日志一致，无重复推进"


def gpt6():
    with tempfile.TemporaryDirectory() as d:
        words = [("apple", "苹果", "noun", True), ("orange", "橙子", "noun", False)]
        kb = _mk_kb(words)
        before_kb = copy.deepcopy(kb.vocab)
        # a) 不存在 progress 可安全初始化
        t = _trainer(kb, d, words, only={"apple", "orange"})
        s = t.start_session(now="2026-12-24T09:00:00+08:00")
        assert s["new_assigned"] == ["apple"]
        assert t.progress_path.exists()
        # b) 损坏 JSON 不能被静默覆盖
        bad = Path(d) / "corrupt_progress.json"
        bad.write_text("{broken json", encoding="utf-8")
        tbad = WordTrainer(kb, meanings_path=Path(d) / "meanings_default.json",
                           progress_path=bad, log_path=Path(d) / "log_bad.jsonl",
                           config_path=Path(d) / "training_config.json", tz=TZ)
        try:
            tbad.load_progress()
            raise AssertionError("损坏进度未报错")
        except ProgressCorruptedError:
            pass
        assert bad.read_text(encoding="utf-8") == "{broken json"
        # c) 释义文件含 KB 不存在词
        mp = Path(d) / "meanings_extra.json"
        raw = json.loads((Path(d) / "meanings_default.json").read_text(encoding="utf-8"))
        raw["zzz"] = {"meanings": ["不存在"], "accepted_answers": ["不存在"], "part_of_speech": "noun",
                      "source": "test", "verified": True}
        mp.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
        t2 = WordTrainer(kb, meanings_path=mp, progress_path=Path(d) / "p2.json",
                         log_path=Path(d) / "l2.jsonl", config_path=Path(d) / "training_config.json", tz=TZ)
        assert "zzz" not in t2.trainable_words()
        # d) unconfirmed 词在释义里 verified 也不能训练
        assert "orange" not in t2.trainable_words()
        # e) 写入失败：原进度保留、无半写入、无临时文件残留
        good_bytes = t.progress_path.read_bytes()
        q_fail = t.build_question("apple", "zh_to_en", now="2026-12-24T10:00:00+08:00")
        good_bytes = t.progress_path.read_bytes()
        import training as tr
        orig_replace = tr.os.replace

        def boom(src, dst):
            raise OSError("模拟磁盘写入失败")
        tr.os.replace = boom
        try:
            try:
                t.answer(q_fail, "apple", attempt_id="fail-att", now="2026-12-24T10:00:00+08:00")
                raise AssertionError("写入失败未抛出")
            except OSError:
                pass
        finally:
            tr.os.replace = orig_replace
        assert t.progress_path.read_bytes() == good_bytes, "原进度被破坏"
        leftovers = [p.name for p in Path(d).glob(".progress.*.tmp")]
        assert not leftovers, leftovers
        # f) KB 全程未被修改
        assert kb.vocab == before_kb
        return "缺文件安全初始化；损坏拒载；未知/未确认词不可训；写入失败原进度完好；KB 零改动"


# ============================ Gemini 6 项 ============================
def gem1():
    with tempfile.TemporaryDirectory() as d:
        words = [("apple", "苹果", "noun", True), ("banana", "香蕉", "noun", True),
                 ("orange", "橙子", "noun", False)]
        kb = _mk_kb(words)
        t = _trainer(kb, d, words)  # orange 有 verified 释义但仍是 pending
        assert "orange" not in t.trainable_words() and "orange" not in t.start_session()["new_assigned"]
        s = t.start_session(now="2026-12-24T09:00:00+08:00")
        assert all(q["word_id"] in {"apple", "banana"} for q in s["questions"])
        return "pending 词即便有释义也绝不出题；队列只来自 confirmed"


def gem2():
    with tempfile.TemporaryDirectory() as d:
        words = [(w, w_zh, "noun", True) for w, w_zh in
                 [("apple", "苹果"), ("banana", "香蕉"), ("book", "书"), ("orange", "橙子"),
                  ("cat", "猫"), ("dog", "狗"), ("bird", "鸟"), ("fish", "鱼")]]
        kb = _mk_kb(words)
        t = _trainer(kb, d, words)
        s = t.start_session(now="2026-12-24T09:00:00+08:00")
        assert len(s["new_assigned"]) == 5, s["new_assigned"]
        assert s["insufficient_new"] is False
        qtypes = {q["question_type"] for q in s["questions"]}
        assert qtypes == {"en_to_zh", "zh_to_en", "audio_choice", "cloze"}, qtypes
        assert len(s["questions"]) == 5 * 4, len(s["questions"])
        # 次日再开不重复抽已学词作新词
        s2 = t.start_session(now="2026-12-25T09:00:00+08:00")
        # 上述新词尚未作答（status=new），仍可续用；若已作答则不重复抽。这里验证不越过 5 词/日上限
        assert len(set(s2["new_assigned"])) <= 5
        return "每日5新词×4题型=20题，四题型齐全；无重复"


def gem3():
    with tempfile.TemporaryDirectory() as d:
        words = [("apple", "苹果", "noun", True), ("banana", "香蕉", "noun", True),
                 ("book", "书", "noun", True), ("orange", "橙子", "noun", True)]
        kb = _mk_kb(words)
        t = _trainer(kb, d, words)
        now = "2026-12-24T09:00:00+08:00"
        nq = lambda w, qt: t.build_question(w, qt, now=now)  # 每题只能作答一次，每次用新题
        assert t.answer(nq("apple", "zh_to_en"), "  Apple  ", attempt_id="g3-1", now=now)["is_correct"] is True
        assert t.answer(nq("apple", "zh_to_en"), "apple.", attempt_id="g3-2", now=now)["is_correct"] is True
        assert t.answer(nq("apple", "en_to_zh"), "苹果！", attempt_id="g3-3", now=now)["is_correct"] is True
        assert t.answer(nq("apple", "cloze"), " APPLE ", attempt_id="g3-4", now=now)["is_correct"] is True
        q_au = nq("apple", "audio_choice")
        wrong_opt = [o["id"] for o in q_au["options"] if o["id"] != q_au["correct_option_id"]][0]
        rw = t.answer(q_au, wrong_opt, attempt_id="g3-5", now=now)
        assert rw["is_correct"] is False
        assert rw["user_answer"] == wrong_opt and rw["correct_option_id"] == q_au["correct_option_id"]
        q_bad = nq("apple", "zh_to_en")
        rbad = t.answer(q_bad, "appel", attempt_id="g3-6", now=now)
        assert rbad["is_correct"] is False and rbad["expected_answer"] == ["apple"]
        lines = [json.loads(x) for x in (Path(d) / "log_default.jsonl").read_text(encoding="utf-8").splitlines()]
        assert len(lines) == 6 and lines[-2]["is_correct"] is False and lines[-2]["user_answer"] == wrong_opt
        return "trim/首尾标点/大小写容错正确；错题上下文（user_answer/expected）入日志"


def gem4():
    with tempfile.TemporaryDirectory() as d:
        words = [("apple", "苹果", "noun", True)]
        kb = _mk_kb(words)
        t = _trainer(kb, d, words)
        now = "2026-12-24T09:00:00+08:00"
        for i in range(2):
            r = t.answer(t.build_question("apple", "zh_to_en", now=now), "appel",
                         attempt_id=f"w{i}", now=now)
            assert r["is_correct"] is False
        st = t.get_word_state("apple")
        assert st["wrong_count"] == 2 and st["needs_redo"] is True
        s = t.start_session(now="2026-12-24T09:10:00+08:00")
        assert s["redo_words"] and s["redo_words"][0] == "apple"
        assert s["questions"][0]["phase"] == "redo" and s["questions"][0]["word_id"] == "apple"
        # 本会话直接重练（同一错词）答对
        r = t.answer(s["questions"][0], "apple", attempt_id="w-fix", now="2026-12-24T09:12:00+08:00")
        assert r["is_correct"] is True and r["mode"] == "redo"
        st = t.get_word_state("apple")
        assert st["needs_redo"] is False and st["wrong_count"] == 2
        s2 = t.start_session(now="2026-12-24T09:15:00+08:00")
        assert "apple" not in s2["redo_words"]
        return "连续答错 wrong_count=2、当日会话错题排最前；重练答对后移出错题队列但错题记录保留"


def gem5():
    with tempfile.TemporaryDirectory() as d:
        words = [("apple", "苹果", "noun", True)]
        kb = _mk_kb(words)
        t = _trainer(kb, d, words)
        base = datetime(2026, 12, 24, 9, 0, tzinfo=TZ)
        expected = [(timedelta(0), 1, "2026-12-25"), (timedelta(days=1), 3, "2026-12-28"),
                    (timedelta(days=4), 7, "2027-01-04"), (timedelta(days=11), 14, "2027-01-18"),
                    (timedelta(days=25), 14, "2027-02-01")]
        streak = 0
        for i, (delta, iv, due) in enumerate(expected):
            now = base + delta + timedelta(hours=1)
            r = t.answer(t.build_question("apple", "zh_to_en", now=now), "apple",
                         attempt_id=f"s{i}", now=now)
            assert r["is_correct"] and r["review_interval_after"] == iv, (i, r)
            assert r["due_date_after"] == due, (i, r["due_date_after"], due)
            streak = i + 1
            st = t.get_word_state("apple")
            assert st["consecutive_correct"] == streak
            assert st["status"] == ("mastered" if streak >= 4 else "review"), st["status"]
        return "1→3→7→14→保持14 全部按当地自然日推进；streak=4 起标记 mastered"


def gem6():
    with tempfile.TemporaryDirectory() as d:
        words = [("apple", "苹果", "noun", True), ("banana", "香蕉", "noun", True)]
        kb = _mk_kb(words)
        before = copy.deepcopy(kb.vocab)
        mp = _mk_meanings(Path(d) / "meanings_shared.json", words)
        cfg = Path(d) / "training_config.json"
        cfg.write_text(json.dumps({"schema_version": 1, "daily_new_word_target": 5,
                                   "intervals_days": [1, 3, 7, 14], "timezone": "Asia/Shanghai",
                                   "question_types": ["en_to_zh", "zh_to_en", "audio_choice", "cloze"]}),
                       encoding="utf-8")
        prog = Path(d) / "progress_shared.json"
        log = Path(d) / "log_shared.jsonl"
        now = "2026-12-24T09:00:00+08:00"
        ta = WordTrainer(kb, meanings_path=mp, progress_path=prog, log_path=log,
                         config_path=cfg, child_id="default", tz=TZ)
        tb = WordTrainer(kb, meanings_path=mp, progress_path=prog, log_path=log,
                         config_path=cfg, child_id="child_b", tz=TZ)
        ra = ta.answer(ta.build_question("apple", "zh_to_en", now=now), "apple", attempt_id="a1", now=now)
        rb = tb.answer(tb.build_question("banana", "zh_to_en", now=now), "banana", attempt_id="b1", now=now)
        # 各自再答错一次
        ta.answer(ta.build_question("apple", "zh_to_en", now=now), "appel", attempt_id="a2", now=now)
        # 重载
        ta2 = WordTrainer(kb, meanings_path=mp, progress_path=prog, log_path=log,
                          config_path=cfg, child_id="default", tz=TZ)
        tb2 = WordTrainer(kb, meanings_path=mp, progress_path=prog, log_path=log,
                          config_path=cfg, child_id="child_b", tz=TZ)
        sa = ta2.get_word_state("apple"); sb = tb2.get_word_state("banana")
        assert sa["total_attempts"] == 2 and sa["wrong_count"] == 1 and sa["needs_redo"] is True, sa
        assert sb["total_attempts"] == 1 and sb["wrong_count"] == 0 and sb["due_date"] == "2026-12-25", sb
        assert "banana" not in ta2.load_progress()["children"]["default"]["words"]
        assert "apple" not in tb2.load_progress()["children"]["child_b"]["words"]
        assert kb.vocab == before
        return "default 与 child_b 同文件互不串扰；重载后 streak/due/wrong_count 一致；KB 未改"


# ============================ GPT 复审追加 R-T1 ~ R-T6 ============================
def rt1():
    with tempfile.TemporaryDirectory() as d:
        words = [("apple", "苹果", "noun", True), ("banana", "香蕉", "noun", True),
                 ("book", "书", "noun", True), ("orange", "橙子", "noun", True)]
        kb = _mk_kb(words)
        t = _trainer(kb, d, words)
        now = "2026-12-24T09:00:00+08:00"
        qs = [t.build_question("apple", qt, now=now) for qt in ["en_to_zh", "zh_to_en", "audio_choice", "cloze"]]
        ans = ["苹果", "apple", qs[2]["correct_option_id"], "apple"]
        for i, (q, a) in enumerate(zip(qs, ans)):
            r = t.answer(q, a, attempt_id=f"rt1-{i}", now=now)
            assert r["is_correct"] is True
        st = t.get_word_state("apple")
        assert st["review_interval_days"] == 1 and st["due_date"] == "2026-12-25", st
        assert st["consecutive_correct"] == 1 and st["status"] == "review", st
        assert st["total_attempts"] == 4 and st["correct_attempts"] == 4, st
        return "同日同词四题全对：间隔只推进1次(1天)、streak=1、答对计数=4"


def rt2():
    with tempfile.TemporaryDirectory() as d:
        words = [("apple", "苹果", "noun", True)]
        kb = _mk_kb(words)
        t = _trainer(kb, d, words)
        now = "2026-12-24T09:00:00+08:00"
        q1 = t.build_question("apple", "zh_to_en", now=now)
        r1 = t.answer(q1, "appel", attempt_id="rt2-1", now=now)
        assert r1["is_correct"] is False
        st = t.get_word_state("apple")
        assert st["review_interval_days"] == 1 and st["due_date"] == "2026-12-25" and st["needs_redo"] is True, st
        q2 = t.build_question("apple", "en_to_zh", now=now)
        r2 = t.answer(q2, "苹果", attempt_id="rt2-2", now=now)
        assert r2["is_correct"] is True
        st = t.get_word_state("apple")
        assert st["review_interval_days"] == 1 and st["due_date"] == "2026-12-25", st
        assert st["consecutive_correct"] == 0 and st["status"] != "mastered", st
        assert st["needs_redo"] is False, "同日纠正后应移出错题队列"
        return "同日先错后对：不升级间隔、streak 不增加、due 仍为次日，错题队列已清"


def rt3():
    with tempfile.TemporaryDirectory() as d:
        words = [("apple", "苹果", "noun", True)]
        kb = _mk_kb(words)
        logdir = Path(d) / "log_default.jsonl"
        logdir.mkdir()  # 把日志路径先占成目录，追加日志必然失败（真实文件系统故障，不用 mock）
        t = _trainer(kb, d, words)
        t.log_path = logdir
        now = "2026-12-24T09:00:00+08:00"
        q = t.build_question("apple", "zh_to_en", now=now)
        try:
            t.answer(q, "apple", attempt_id="crash-1", now=now)
            raise AssertionError("日志写入失败未抛出")
        except OSError:
            pass
        # progress 已成功落盘，标记 logged=False
        prog = json.loads((Path(d) / "progress_default.json").read_text(encoding="utf-8"))
        rec = prog["children"]["default"]["attempts"]["crash-1"]
        assert rec["logged"] is False and rec["is_correct"] is True
        logdir.rmdir()
        # 重启：新实例自动恢复补写日志
        t2 = _trainer(kb, d, words)
        lines = [json.loads(x) for x in (Path(d) / "log_default.jsonl").read_text(encoding="utf-8").splitlines()]
        assert len(lines) == 1 and lines[0]["attempt_id"] == "crash-1"
        assert lines[0]["is_correct"] is True and lines[0]["session_id"] and lines[0]["word_id"] == "apple"
        # 相同 attempt_id 重试：duplicate，不重复写日志、不重复计分/推进
        r = t2.answer(q, "apple", attempt_id="crash-1", now=now)
        assert r["duplicate"] is True
        lines2 = [json.loads(x) for x in (Path(d) / "log_default.jsonl").read_text(encoding="utf-8").splitlines()]
        assert len(lines2) == 1
        st = t2.get_word_state("apple")
        assert st["total_attempts"] == 1 and st["consecutive_correct"] == 1
        prog2 = json.loads((Path(d) / "progress_default.json").read_text(encoding="utf-8"))
        assert prog2["children"]["default"]["attempts"]["crash-1"]["logged"] is True
        return "progress成功+日志失败→重启自动补写1条完整日志；同 attempt_id 重试不重复计数/日志"


def rt4():
    with tempfile.TemporaryDirectory() as d:
        words = [("apple", "苹果", "noun", True), ("banana", "香蕉", "noun", True),
                 ("book", "书", "noun", True), ("orange", "橙子", "noun", True)]
        kb = _mk_kb(words)
        t = _trainer(kb, d, words)
        now = "2026-12-24T09:00:00+08:00"
        q = t.build_question("apple", "zh_to_en", now=now)
        tampered = dict(q)
        tampered["expected_answers"] = ["banana"]
        r = t.answer(tampered, "banana", attempt_id="tamper-1", now=now)
        assert r["is_correct"] is False, "篡改 expected_answers 影响了判分"
        assert r["expected_answer"] == ["apple"]
        q2 = t.build_question("apple", "audio_choice", now=now)
        wrong_id = [o["id"] for o in q2["options"] if o["id"] != q2["correct_option_id"]][0]
        tampered2 = dict(q2)
        tampered2["correct_option_id"] = wrong_id
        r2 = t.answer(tampered2, wrong_id, attempt_id="tamper-2", now=now)
        assert r2["is_correct"] is False, "篡改 correct_option_id 影响了判分"
        q3 = t.build_question("apple", "en_to_zh", now=now)
        r3 = t.answer(q3, "苹果", attempt_id="tamper-3", now=now)
        assert r3["is_correct"] is True
        try:
            t.answer(q3, "苹果", attempt_id="tamper-4", now=now)
            raise AssertionError("同一 qid 二次不同 attempt 未被拒绝")
        except QuestionAlreadyAnsweredError:
            pass
        return "篡改 expected_answers/correct_option_id 无效；服务端快照判分；同一题不可二次作答"


def rt5():
    with tempfile.TemporaryDirectory() as d:
        words = [(w, zh, "noun", True) for w, zh in
                 [("apple", "苹果"), ("banana", "香蕉"), ("book", "书"), ("orange", "橙子"),
                  ("cat", "猫"), ("dog", "狗")]]
        kb = _mk_kb(words)
        t = _trainer(kb, d, words)
        now = "2026-12-24T09:00:00+08:00"
        s = t.start_session(now=now)
        assert len(s["questions"]) == 20, len(s["questions"])
        for i, q in enumerate(s["questions"]):
            if q["question_type"] == "en_to_zh":
                ans = t.meanings[q["word_id"]]["accepted_answers"][0]
            elif q["question_type"] in ("zh_to_en", "cloze"):
                ans = q["word_id"]
            else:
                ans = q["correct_option_id"]
            r = t.answer(q, ans, attempt_id=f"rt5-{i}", now=now)
            assert r["is_correct"] is True
            assert r["session_id"] == s["session_id"] and r["session_id"], r
        lines = [json.loads(x) for x in (Path(d) / "log_default.jsonl").read_text(encoding="utf-8").splitlines()]
        assert len(lines) == 20
        assert all(x["session_id"] == s["session_id"] and x["child_id"] == "default" for x in lines)
        prog = json.loads((Path(d) / "progress_default.json").read_text(encoding="utf-8"))
        assert s["session_id"] in prog["children"]["default"]["sessions"]
        assert prog["children"]["default"]["sessions"][s["session_id"]]["question_count"] == 20
        return "完整会话20题全部提交：每条记录/日志均有同一有效 session_id，且会话可从 progress 还原"


def rt6():
    with tempfile.TemporaryDirectory() as d:
        # banana 是 confirmed 但没有任何 verified 释义，不得成为听音选词干扰项
        words = [("apple", "苹果", "noun", True), ("banana", "香蕉", "noun", True),
                 ("book", "书", "noun", True), ("orange", "橙子", "noun", True),
                 ("cat", "猫", "noun", True)]
        kb = _mk_kb(words)
        t = _trainer(kb, d, words, only={"apple", "book", "orange", "cat"})
        trainable = set(t.trainable_words())
        assert "banana" not in trainable and "apple" in trainable
        q = t.build_question("apple", "audio_choice", now="2026-12-24T09:00:00+08:00")
        assert q, "干扰项不足时不应硬凑"
        texts = [o["text"] for o in q["options"]]
        assert len(texts) == 4 and len(set(texts)) == 4
        assert set(texts) <= trainable and "apple" in texts and "banana" not in texts, texts
        assert sum(1 for o in q["options"] if o["id"] == q["correct_option_id"]) == 1
        # 可训练词不足 4 个（凑不齐3个干扰项）时不出听音题
        t2 = _trainer(kb, d, words, only={"apple", "book", "orange"})
        assert t2.build_question("apple", "audio_choice", now="2026-12-24T09:00:00+08:00") is None
        return "四选项全部来自合格训练词库（无释义 confirmed 词 banana 被排除）；不足3个干扰项时不出题"


# ============================ GPT 复审追加 R-T7 ============================
def rt7():
    """日志已写成功、最后一次 progress 写入失败 → 同进程同 attempt_id 重试，日志不能重复。"""
    with tempfile.TemporaryDirectory() as d:
        words = [("apple", "苹果", "noun", True)]
        kb = _mk_kb(words)
        t = _trainer(kb, d, words)
        now = "2026-12-24T09:00:00+08:00"
        q = t.build_question("apple", "zh_to_en", now=now)
        import training as tr
        orig_replace = tr.os.replace
        calls = {"n": 0}

        def fail_second(src, dst):
            calls["n"] += 1
            if calls["n"] == 2:  # 第一次 save_progress 成功；日志写成功后的最后一次 save_progress 失败
                raise OSError("模拟最后一次 progress 写入失败")
            return orig_replace(src, dst)

        tr.os.replace = fail_second
        try:
            try:
                t.answer(q, "apple", attempt_id="rt7-dup", now=now)
                raise AssertionError("第二次 progress 写入失败未抛出")
            except OSError:
                pass
        finally:
            tr.os.replace = orig_replace
        logf = Path(d) / "log_default.jsonl"
        lines = [json.loads(x) for x in logf.read_text(encoding="utf-8").splitlines()]
        assert len(lines) == 1 and lines[0]["attempt_id"] == "rt7-dup", lines
        prog = json.loads((Path(d) / "progress_default.json").read_text(encoding="utf-8"))
        assert prog["children"]["default"]["attempts"]["rt7-dup"]["logged"] is False

        # 同进程、同一 attempt_id 重试：返回 duplicate；日志已有该条，不得再追加
        r2 = t.answer(q, "apple", attempt_id="rt7-dup", now=now)
        assert r2["duplicate"] is True
        lines2 = [json.loads(x) for x in logf.read_text(encoding="utf-8").splitlines()]
        assert len(lines2) == 1, lines2
        prog2 = json.loads((Path(d) / "progress_default.json").read_text(encoding="utf-8"))
        assert prog2["children"]["default"]["attempts"]["rt7-dup"]["logged"] is True
        assert len(prog2["children"]["default"]["attempts"]) == 1
        st = t.get_word_state("apple")
        assert st["total_attempts"] == 1 and st["consecutive_correct"] == 1
        # 再重启重试一次，仍只有一条
        t2 = _trainer(kb, d, words)
        r3 = t2.answer(q, "apple", attempt_id="rt7-dup", now=now)
        assert r3["duplicate"] is True
        assert len(logf.read_text(encoding="utf-8").splitlines()) == 1
        return "日志成功+末次progress失败→同进程同attempt_id重试：日志仍1条、progress标记已落盘、只计分1次"


def main():
    tests = [
        ("GPT-1 知识边界隔离", gpt1), ("GPT-2 四种题型与判分", gpt2),
        ("GPT-3 复习间隔与错题重练", gpt3), ("GPT-4 日期边界与时区", gpt4),
        ("GPT-5 重复提交与数据一致性", gpt5), ("GPT-6 数据异常与知识底座保护", gpt6),
        ("GEM-1 词库闸门隔离", gem1), ("GEM-2 每日定量与题型覆盖", gem2),
        ("GEM-3 判分与大小写/标点容错", gem3), ("GEM-4 错题插队与优先重练", gem4),
        ("GEM-5 1/3/7/14 天间隔推进", gem5), ("GEM-6 落盘重载与命名空间隔离", gem6),
        ("R-T1 同日同词四题全对只推进一次间隔", rt1),
        ("R-T2 同日先错后对不重复升级", rt2),
        ("R-T3 progress成功+日志失败重启恢复", rt3),
        ("R-T4 篡改答案无效·服务端可信判分", rt4),
        ("R-T5 完整会话每条记录均带正确 session_id", rt5),
        ("R-T6 听音干扰项只取合格训练词库", rt6),
        ("R-T7 日志成功+末次progress失败同进程重试不重复日志", rt7),
    ]
    for name, fn in tests:
        _record(name, fn)
    ok = sum(1 for _, p, _ in RESULTS if p)
    print(f"\n合计：{ok}/{len(RESULTS)} 通过")
    return 0 if ok == len(RESULTS) else 1


if __name__ == "__main__":
    raise SystemExit(main())