"""第一步验收测验：逐条执行 GPT 与 Gemini 布置的 12 项黑盒任务并打印实际结果。

运行：python acceptance_step1.py
只调用公开接口，不改数据文件；每项独立新建 KnowledgeBase，互不影响。
"""

from __future__ import annotations

import json
import tempfile
from pathlib import Path

from generate import TAOYUAN_NEW_WORDS
from kb import KnowledgeBase

RESULTS = []


def record(task_id: str, title: str, passed: bool, detail: dict) -> None:
    RESULTS.append({"id": task_id, "title": title, "passed": passed, "detail": detail})
    print(f"\n[{task_id}] {'PASS' if passed else 'FAIL'} — {title}")
    print(json.dumps(detail, ensure_ascii=False, indent=2))


# ---------------- GPT 六项 ----------------

def gpt1():
    text = "Apple , 苹果\napple,苹果（水果）\nBOOK，书\nbook , 一本书\ndon't, 不\ndon't , 不要"
    kb = KnowledgeBase.from_seed()
    res = kb.import_word_text(text)
    reasons = [s["reason"] for s in res["skipped"]]
    ok = (
        res["added"] == []
        and len(kb.vocab) == 304
        and "don" not in kb.vocab and "t" not in kb.vocab
        and kb.vocab["book"]["meaning"] == ""
        and reasons.count("already_confirmed") == 4
        and reasons.count("invalid_word") == 2
    )
    record("GPT-1", "混乱词汇表导入", ok, {"result": res, "book_meaning": kb.vocab["book"]["meaning"],
                                          "vocab_size": len(kb.vocab)})


def gpt2():
    text = "Unit 3\n12\nappl e    苹果\nbanana   香蕉\nTom is a boy.\n13"
    kb = KnowledgeBase.from_seed()
    size_before = len(kb.vocab)
    res = kb.import_word_text(text)
    reasons = [s["reason"] for s in res["skipped"]]
    bad_new = [w for w in ("unit", "appl", "tom", "boy") if w in kb.vocab and w not in ("boy",)]
    ok = (
        res["added"] == []
        and len(kb.vocab) == size_before
        and "appl" not in kb.vocab
        and bad_new == []
        and any(n["word_part"] == "appl e" for n in res["needs_review"])
        and reasons.count("page_number") == 2
        and "header" in reasons and "sentence_like" in reasons
        and "already_confirmed" in reasons
    )
    record("GPT-2", "照片文字识别后的脏数据", ok, {"result": res, "new_bad_words": bad_new})


def gpt3():
    note = ("一般过去时：规则动词通常加 ed。\n"
            "过去式：like 变 liked，study 变 studied，stop 变 stopped。\n"
            "一般过去时：规则动词加 ed。")
    kb = KnowledgeBase()
    r1 = kb.add_grammar_note(note)
    r2 = kb.add_grammar_note(note)
    g = kb.grammar.get("past_simple", {})
    ok = (
        [m["id"] for m in r1["matched"]] == ["past_simple"]
        and set(g.get("examples", [])) == {"like→liked", "study→studied", "stop→stopped"}
        and len(kb.grammar) == 1
        and [m["id"] for m in r2["matched"]] == ["past_simple"]
        and len(g.get("examples", [])) == 3
    )
    record("GPT-3", "家长口述语法知识导入（含例句、别名、重复）", ok,
           {"r1": r1, "r2_examples_len": len(g.get("examples", [])), "grammar_keys": list(kb.grammar)})


def gpt4():
    kb = KnowledgeBase()
    res = kb.add_words([
        {"word": "book", "meaning": "书", "pos": "noun"},
        {"word": "book", "meaning": "预订", "pos": "verb"},
        {"word": "light", "meaning": "光", "pos": "noun"},
        {"word": "light", "meaning": "轻的", "pos": "adjective"},
    ])
    book, light = kb.vocab["book"], kb.vocab["light"]
    ok = (
        book["meaning"] == "书" and book["pos"] == "noun"
        and {"meaning": "预订", "pos": "verb"} in book.get("senses", [])
        and light["meaning"] == "光" and light["pos"] == "noun"
        and {"meaning": "轻的", "pos": "adjective"} in light.get("senses", [])
        and len(res["conflicts"]) == 2
    )
    record("GPT-4", "一词多义与词性冲突", ok,
           {"result": res, "book": book, "light": light})


def gpt5():
    kb = KnowledgeBase.from_seed()
    kb.add_words([{"word": "stop", "pos": "verb"}, {"word": "plan", "pos": "verb"}])
    kb.confirm_words(["stop", "plan"])
    out = {}
    for w in ("stopped", "planned", "liked", "studied", "stopping", "stoppedly"):
        rep = kb.check_text(f"They {w} here.")
        out[w] = {
            "unknown": [u["word"] for u in rep["unknown_words"]],
            "flags": [f["feature"] for f in rep["grammar_flags"]],
        }
    ok = (
        all(out[w]["unknown"] == [] and out[w]["flags"] == ["past_simple"]
            for w in ("stopped", "planned", "liked", "studied"))
        and out["stopping"]["unknown"] == [] and out["stopping"]["flags"] == []
        and out["stoppedly"]["unknown"] == ["stoppedly"]
    )
    record("GPT-5", "词形变化与超纲边界", ok, out)


def gpt6():
    kb = KnowledgeBase.from_seed()
    r1 = kb.add_words([
        {"word": "castle", "meaning": "城堡"},
        {"word": "battle", "meaning": "战斗"},
        {"word": "brave", "meaning": "勇敢的"},
    ])
    kb.confirm_words(["castle", "brave"])
    r2 = kb.add_words([
        {"word": "castle", "meaning": "城堡建筑"},
        {"word": "battle", "meaning": "战役"},
    ])
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "kb.json"
        kb.save(p)
        loaded = KnowledgeBase.load(p)
    ok = (
        loaded.vocab["battle"]["status"] == "pending"
        and loaded.vocab["castle"]["status"] == "confirmed"
        and loaded.vocab["castle"]["meaning"] == "城堡"
        and loaded.vocab["brave"]["status"] == "confirmed"
        and loaded.vocab["battle"]["meaning"] == "战役"
        and len(loaded.vocab) == len(kb.vocab)
        and any(s["reason"] == "conflict_confirmed" for s in r2["skipped"])
    )
    record("GPT-6", "审核状态与重启后的数据完整性", ok, {
        "r1": r1, "r2": r2,
        "after_reload": {w: loaded.vocab[w] for w in ("castle", "battle", "brave")},
        "vocab_size": len(loaded.vocab),
    })


# ---------------- Gemini 六项 ----------------

def gem1():
    text = "Unit3: apple, 城堡 (castle), Liu-Bei, 123abc, don't, 桃园结义"
    kb = KnowledgeBase.from_seed()
    res = kb.import_word_text(text)
    reasons = {(s.get("line") or s.get("word")): s["reason"] for s in res["skipped"]}
    ok = (
        res["added"] == ["castle"]
        and kb.vocab["castle"]["status"] == "pending"
        and kb.vocab["castle"]["meaning"] == "城堡"
        and all(reasons.get(x) == "invalid_word" for x in ("Liu-Bei", "123abc", "don't", "桃园结义"))
        and kb.vocab["apple"]["status"] == "confirmed"
    )
    record("GEM-1", "混杂 OCR 噪点/中文/多词短语的批量导入隔离", ok, {"result": res})


def gem2():
    kb = KnowledgeBase.from_seed()
    r1 = kb.add_words([{"word": "dragon"}], source="note")
    r2 = kb.add_words([{"word": "dragon", "meaning": "龙", "pos": "noun"}], source="photo")
    kb.confirm_words(["dragon"])
    r3 = kb.add_words([{"word": "dragon", "meaning": "恶龙", "pos": "verb"}], source="other")
    d = kb.vocab["dragon"]
    ok = (
        r1["added"] == ["dragon"] and r2["updated"] == ["dragon"]
        and d["status"] == "confirmed" and d["meaning"] == "龙" and d["pos"] == "noun"
        and d["source"] == "photo"
        and any(s["reason"] == "conflict_confirmed" for s in r3["skipped"])
    )
    record("GEM-2", "同词多轮补录的状态与元数据防回退", ok,
           {"r1": r1, "r2": r2, "r3": r3, "dragon": d})


def gem3():
    note = "孩子会说 can do、昨天没去学校、现在进行时还没学、there is 听过一点"
    kb = KnowledgeBase.from_seed()
    res = kb.add_grammar_note(note)
    ids = [m["id"] for m in res["matched"]]
    ok = ("present_continuous" not in ids
          and "can_modal" in ids and "there_be" in ids
          and [x["id"] for x in res["negated_skipped"]] == ["present_continuous"])
    record("GEM-3", "家长口述语法的伪命中与模糊表述抗干扰", ok, res)


def gem4():
    text = "Zhuge Liang\u2019s plan isn\u2019t ready\uff1bThey\u2019ve gone\uff0cand he\u2019ll win\uff01"
    kb = KnowledgeBase.from_seed()
    rep = kb.check_text(text, new_words={"Zhuge": "诸葛"})
    feats = [f["feature"] for f in rep["grammar_flags"]]
    unknown = {u["word"] for u in rep["unknown_words"]}
    ok = (
        not rep["ok"]
        and "perfect_tense" in feats and "future" in feats
        and "ready" in unknown
        and any(u["proper_noun"] for u in rep["unknown_words"])
        and {"word": "Zhuge", "meaning": "诸葛", "count": 1} in rep["new_words_used"]
    )
    record("GEM-4", "全角标点/弯撇号/大小写混排下的边界检出", ok, rep)


def gem5():
    kb = KnowledgeBase.from_seed()
    rep1 = kb.check_text("Guan Yu is here.", new_words={"Guan": "关"})
    rep2 = kb.check_text("She stops here.")
    rep3 = kb.check_text("She studied here.")
    ok = (
        not rep1["ok"] and any(u["word"] == "yu" and u["proper_noun"] for u in rep1["unknown_words"])
        and [f["feature"] for f in rep1["grammar_flags"]] == []
        and any(u["word"] == "stops" for u in rep2["unknown_words"])
        and [f["feature"] for f in rep3["grammar_flags"]] == ["past_simple"]
        and [u["word"] for u in rep3["unknown_words"]] == []
    )
    record("GEM-5", "同名短语子串与词缀还原的误放行防线", ok,
           {"guan_yu": rep1, "stops": {"unknown": [u["word"] for u in rep2["unknown_words"]],
                                        "flags": [f["feature"] for f in rep2["grammar_flags"]]},
            "studied": {"unknown": [u["word"] for u in rep3["unknown_words"]],
                        "flags": [f["feature"] for f in rep3["grammar_flags"]]}})


def gem6():
    kb = KnowledgeBase.from_seed()
    kb.add_words([{"word": "dragon", "meaning": "龙"}])
    kb.add_grammar_note("现在进行时还没学、一般过去时")
    before = kb.pending_words(), kb.pending_grammar()
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "kb.json"
        kb.save(p)
        loaded = KnowledgeBase.load(p)
        after = loaded.pending_words(), loaded.pending_grammar()
        rep_before = kb.check_text("The dragon is talking.")
        rep_after = loaded.check_text("The dragon is talking.")
        bad = Path(td) / "broken.json"
        bad.write_text('{"vocab": {"a": ', encoding="utf-8")
        corrupt_raises = False
        try:
            KnowledgeBase.load(bad)
        except Exception as exc:  # noqa: BLE001
            corrupt_raises = type(exc).__name__
    ok = (
        before == after and before[0] == ["dragon"] and before[1] == ["past_simple"]
        and rep_before == rep_after and not rep_after["ok"]
        and bool(corrupt_raises)
    )
    record("GEM-6", "档案落盘、跨目录重载与损坏 JSON 拒收", ok, {
        "pending_before": before, "pending_after": after,
        "check_before_ok": rep_before["ok"], "check_after_ok": rep_after["ok"],
        "corrupt_exception": corrupt_raises,
    })


def main() -> None:
    for fn in (gpt1, gpt2, gpt3, gpt4, gpt5, gpt6, gem1, gem2, gem3, gem4, gem5, gem6):
        fn()
    passed = sum(1 for r in RESULTS if r["passed"])
    print("\n" + "=" * 60)
    print(f"合计：{passed}/{len(RESULTS)} 通过")
    print("=" * 60)
    return 0 if passed == len(RESULTS) else 1


if __name__ == "__main__":
    raise SystemExit(main())