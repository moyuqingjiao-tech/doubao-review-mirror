"""第一步（知识底座）的自动化测试。

运行：python test_kb.py
覆盖：种子数据、家长导入与审核、词形还原、缩写、脏输入、语法边界探测、生成器、持久化。
"""

import json
import tempfile
import unittest
from pathlib import Path

import seed_data
from generate import (
    OUT_OF_BOUND_SAMPLE,
    TAOYUAN_NEW_WORDS,
    GenerationError,
    generate_scene,
)
from kb import KnowledgeBase


class TestSeed(unittest.TestCase):
    def test_seed_counts(self):
        kb = KnowledgeBase.from_seed()
        self.assertGreaterEqual(len(kb.vocab), 300, "种子词应不少于 300")
        self.assertLessEqual(len(kb.vocab), 320, "种子词应控制在 320 以内")
        self.assertEqual(len(kb.grammar), 15)
        self.assertTrue(all(v["status"] == "confirmed" for v in kb.vocab.values()))
        self.assertTrue(all(g["status"] == "confirmed" for g in kb.grammar.values()))

    def test_seed_no_duplicates(self):
        all_words = [w for ws in seed_data.WORDS_BY_POS.values() for w in ws]
        self.assertEqual(len(all_words), len(set(all_words)))
        ids = [g["id"] for g in seed_data.GRAMMAR_POINTS]
        self.assertEqual(len(ids), len(set(ids)))


class TestBoundaryCheck(unittest.TestCase):
    def setUp(self):
        self.kb = KnowledgeBase.from_seed()

    def test_generated_story_passes(self):
        result = generate_scene(self.kb, "taoyuan")
        self.assertTrue(result["check"]["ok"])
        self.assertEqual(result["check"]["unknown_words"], [])
        self.assertEqual(result["check"]["grammar_flags"], [])
        self.assertGreater(result["check"]["word_count"], 60)
        self.assertEqual({n["word"] for n in result["check"]["new_words_used"]},
                         set(TAOYUAN_NEW_WORDS))

    def test_out_of_bound_sample_is_flagged(self):
        rep = self.kb.check_text(OUT_OF_BOUND_SAMPLE, new_words=TAOYUAN_NEW_WORDS)
        self.assertFalse(rep["ok"])
        unknown = {u["word"] for u in rep["unknown_words"]}
        # will 既是超纲词（词表里没有），也会触发 future 语法标记
        self.assertEqual(unknown, {"emperor", "than", "will"})
        features = {f["feature"] for f in rep["grammar_flags"]}
        self.assertEqual(
            features,
            {"past_simple", "perfect_tense", "future", "passive", "comparative"},
        )
        flat_evidence = {e for f in rep["grammar_flags"] for e in f["evidence"]}
        self.assertIn("went", flat_evidence)
        self.assertIn("has made", flat_evidence)
        self.assertIn("will fight", flat_evidence)
        self.assertIn("was cleaned", flat_evidence)
        self.assertIn("stronger", flat_evidence)

    def test_new_word_needs_explanation(self):
        without = self.kb.check_text("Liu Bei is a kind man.")
        self.assertFalse(without["ok"])
        self.assertTrue(all(u["proper_noun"] for u in without["unknown_words"]))
        with_ok = self.kb.check_text("Liu Bei is a kind man.", new_words=TAOYUAN_NEW_WORDS)
        self.assertTrue(with_ok["ok"])
        self.assertEqual(with_ok["new_words_used"][0]["meaning"], "刘备")

    def test_new_word_partial_explanation(self):
        rep = self.kb.check_text("Guan Yu and Zhang Fei are brave.",
                                 new_words={"Guan Yu": "关羽"})
        self.assertEqual({u["word"] for u in rep["unknown_words"]}, {"zhang", "fei"})

    def test_new_word_longest_phrase_wins(self):
        rep = self.kb.check_text("Liu Bei is here.", new_words={"Liu": "刘", "Liu Bei": "刘备"})
        self.assertEqual(rep["unknown_words"], [])
        self.assertEqual([n["word"] for n in rep["new_words_used"]], ["Liu Bei"])

    def test_inflections_are_recognized(self):
        text = "apples peaches studies running making played watches goes children"
        rep = self.kb.check_text(text)
        self.assertEqual(rep["unknown_words"], [])

    def test_contractions_and_punctuation(self):
        text = "Don't go. I'm happy, and she isn't tired! Can you see the apples?"
        rep = self.kb.check_text(text)
        self.assertEqual(rep["unknown_words"], [])
        self.assertTrue(rep["ok"], rep["grammar_flags"])

    def test_curly_apostrophe(self):
        rep = self.kb.check_text("I\u2019m happy.")
        self.assertEqual(rep["unknown_words"], [])

    def test_dirty_numbers_and_hyphens(self):
        rep = self.kb.check_text("It is a 3-day story. 2026 is a year.")
        self.assertTrue(rep["ok"], rep)

    def test_empty_and_invalid_input(self):
        with self.assertRaises(ValueError):
            self.kb.check_text("   ")
        with self.assertRaises(ValueError):
            self.kb.check_text("")
        with self.assertRaises(TypeError):
            self.kb.check_text(None)

    def test_unknown_counts_aggregate(self):
        rep = self.kb.check_text("dragon dragon castle")
        counts = {u["word"]: u["count"] for u in rep["unknown_words"]}
        self.assertEqual(counts, {"dragon": 2, "castle": 1})

    def test_present_continuous_gate(self):
        kb = KnowledgeBase.from_seed()
        kb.grammar["present_continuous"]["status"] = "pending"
        rep = kb.check_text("They are talking.")
        feats = [f["feature"] for f in rep["grammar_flags"]]
        self.assertEqual(feats, ["present_continuous"])
        kb.confirm_grammar(["present_continuous"])
        self.assertTrue(kb.check_text("They are talking.")["ok"])

    def test_past_of_imported_verb(self):
        kb = KnowledgeBase.from_seed()
        kb.add_words([{"word": "plant", "pos": "verb"}])
        kb.confirm_words(["plant"])
        rep = kb.check_text("They planted trees.")
        feats = [f["feature"] for f in rep["grammar_flags"]]
        self.assertEqual(feats, ["past_simple"])

    def test_regular_past_stem_variants(self):
        kb = KnowledgeBase.from_seed()
        for word in ("liked", "danced", "studied"):
            rep = kb.check_text(f"She {word} it.")
            feats = [f["feature"] for f in rep["grammar_flags"]]
            self.assertEqual(feats, ["past_simple"], word)

    def test_double_consonant_past(self):
        kb = KnowledgeBase.from_seed()
        kb.add_words([{"word": "stop", "pos": "verb"}, {"word": "plan", "pos": "verb"}])
        kb.confirm_words(["stop", "plan"])
        for word in ("stopped", "planned"):
            rep = kb.check_text(f"They {word} it.")
            feats = [f["feature"] for f in rep["grammar_flags"]]
            self.assertEqual(feats, ["past_simple"], word)


class TestImportAndReview(unittest.TestCase):
    def test_words_pending_then_confirmed(self):
        kb = KnowledgeBase.from_seed()
        res = kb.add_words(["dragon", "castle"], source="photo:unit3")
        self.assertEqual(res["added"], ["dragon", "castle"])
        self.assertFalse(kb.check_text("The dragon is here.")["ok"])
        kb.confirm_words(["dragon"])
        self.assertTrue(kb.check_text("The dragon is here.")["ok"])
        rej = kb.reject_words(["castle"])
        self.assertEqual(rej["rejected"], ["castle"])
        self.assertEqual(kb.pending_words(), [])

    def test_word_import_dirty_inputs(self):
        kb = KnowledgeBase()
        res = kb.add_words([
            "Apple", "apple", "ice cream", "123", "", {"word": "peach", "meaning": "桃子"},
        ])
        self.assertEqual(res["added"], ["apple", "peach"])
        reasons = {s["word"]: s["reason"] for s in res["skipped"]}
        self.assertEqual(reasons["apple"], "duplicate_in_batch")
        self.assertEqual(reasons["ice cream"], "invalid_word")
        self.assertEqual(reasons["123"], "invalid_word")
        self.assertEqual(reasons[""], "invalid_word")
        self.assertEqual(kb.vocab["peach"]["meaning"], "桃子")
        self.assertEqual(kb.vocab["apple"]["status"], "pending")

    def test_add_words_cannot_bypass_review(self):
        kb = KnowledgeBase.from_seed()
        with self.assertRaises(TypeError):
            kb.add_words(["dragon"], status="confirmed")
        kb.add_words(["dragon"])
        self.assertEqual(kb.vocab["dragon"]["status"], "pending")
        self.assertFalse(kb.check_text("The dragon is here.")["ok"])

    def test_import_multi_pairs_text(self):
        kb = KnowledgeBase()
        res = kb.import_word_text("apple, 苹果; banana, 香蕉\nbook, 书; orange, 橙子")
        self.assertEqual(res["added"], ["apple", "banana", "book", "orange"])
        self.assertEqual(kb.vocab["apple"]["meaning"], "苹果")
        self.assertEqual(kb.vocab["banana"]["meaning"], "香蕉")
        self.assertEqual(kb.vocab["book"]["meaning"], "书")
        self.assertEqual(kb.vocab["orange"]["meaning"], "橙子")
        self.assertTrue(all(kb.vocab[w]["status"] == "pending" for w in res["added"]))
        self.assertEqual(res["needs_review"], [])
        # 逗号交错的多组也能两两配对
        kb2 = KnowledgeBase()
        res2 = kb2.import_word_text("apple, 苹果, banana, 香蕉")
        self.assertEqual(res2["added"], ["apple", "banana"])
        self.assertEqual(kb2.vocab["banana"]["meaning"], "香蕉")

    def test_already_existing_word_is_skipped(self):
        kb = KnowledgeBase.from_seed()
        res = kb.add_words(["peach", "dragon"])
        self.assertEqual(res["added"], ["dragon"])
        self.assertEqual(res["skipped"][0]["reason"], "already_confirmed")

    def test_pending_reimport_updates_meaning_and_pos(self):
        kb = KnowledgeBase.from_seed()
        kb.add_words([{"word": "plant", "meaning": "植物"}])
        res = kb.add_words([{"word": "plant", "meaning": "种植", "pos": "verb"}])
        self.assertEqual(res["updated"], ["plant"])
        self.assertEqual(kb.vocab["plant"]["meaning"], "种植")
        self.assertEqual(kb.vocab["plant"]["pos"], "verb")
        again = kb.add_words([{"word": "plant"}])
        self.assertEqual(again["skipped"][0]["reason"], "already_pending")

    def test_grammar_note_parse(self):
        kb = KnowledgeBase()
        res = kb.add_grammar_note("孩子学过一般现在时、现在进行时，还有 be 动词和 there be 句型")
        ids = {m["id"]: m["status"] for m in res["matched"]}
        self.assertEqual(ids, {
            "present_simple": "added_pending",
            "present_continuous": "added_pending",
            "be_verb": "added_pending",
            "there_be": "added_pending",
        })
        kb.confirm_grammar(list(ids))
        self.assertEqual(kb.pending_grammar(), [])
        self.assertIn("there_be", kb.allowed_grammar())

    def test_grammar_note_unknown_raises(self):
        kb = KnowledgeBase.from_seed()
        with self.assertRaises(ValueError):
            kb.add_grammar_note("今天天气不错")
        with self.assertRaises(ValueError):
            kb.add_grammar_note("  ")

    def test_can_alias_not_match_inside_english_word(self):
        kb = KnowledgeBase.from_seed()
        kb.grammar["can_modal"]["status"] = "pending"
        res = kb.add_grammar_note("学过一般现在时，we learned american history")
        self.assertNotIn("can_modal", [m["id"] for m in res["matched"]])
        with self.assertRaises(ValueError):
            kb.add_grammar_note("we learned american history")

    def test_pending_grammar_not_used_in_generation(self):
        kb = KnowledgeBase.from_seed()
        kb.grammar["present_continuous"]["status"] = "pending"
        # 生成器会跳过依赖进行时的句子，剩下的句子依然合规
        out = generate_scene(kb, "taoyuan")
        self.assertNotIn("are standing", out["text"])
        self.assertTrue(out["check"]["ok"])
        # 必需的语法缺失时直接报错
        kb.grammar["present_simple"]["status"] = "pending"
        with self.assertRaises(GenerationError):
            generate_scene(kb, "taoyuan")

    def test_required_story_line_missing_raises(self):
        kb = KnowledgeBase.from_seed()
        kb.grammar["conjunctions_basic"]["status"] = "pending"
        with self.assertRaises(GenerationError):
            generate_scene(kb, "taoyuan")


class TestPersistence(unittest.TestCase):
    def test_roundtrip(self):
        kb = KnowledgeBase.from_seed()
        kb.add_words([{"word": "dragon", "meaning": "龙"}])
        kb.grammar["present_continuous"]["status"] = "pending"
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "child_kb.json"
            kb.save(p)
            data = json.loads(p.read_text(encoding="utf-8"))
            self.assertEqual(data["vocab"]["dragon"]["status"], "pending")
            loaded = KnowledgeBase.load(p)
        self.assertEqual(len(loaded.vocab), len(kb.vocab))
        self.assertEqual(loaded.grammar["present_continuous"]["status"], "pending")
        rep = loaded.check_text("They are talking.")
        self.assertEqual([f["feature"] for f in rep["grammar_flags"]], ["present_continuous"])

    def test_unknown_scene(self):
        kb = KnowledgeBase.from_seed()
        with self.assertRaises(GenerationError):
            generate_scene(kb, "sanguo_unknown")


if __name__ == "__main__":
    unittest.main(verbosity=2)