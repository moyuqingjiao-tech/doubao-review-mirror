"""D2-4 LIVE 缺陷修复回归测试（GPT 授权范围 A、B）。

A. 初稿和重写提示词都注入 KB 完整词汇/语法边界及场景专名。
B. 白名单专名遮蔽后无有效词汇 token 的文本不再导致 ValueError；混合普通词仍走严格校验。
"""
from __future__ import annotations

import json

import kb
import reading
import reading_engine as eng


def _prompt(*args, **kwargs):
    return eng.build_initial_prompt(*args, **kwargs)


def t1_initial_prompt_contains_full_boundary():
    k = kb.KnowledgeBase.from_seed()
    g = reading.load_scene_glossary()
    prompt = _prompt(g, "three_visits", {
        "story_min_words": 50,
        "story_max_words": 100,
        "questions_per_story": 3,
        "options_per_question": 3,
    }, k)
    words = sorted(k.allowed_words())
    assert ", ".join(words) in prompt
    assert f"共 {len(words)} 词" in prompt
    grammar = k.grammar
    for gid in sorted(k.allowed_grammar()):
        name = grammar[gid].get("name", gid)
        assert name in prompt
        assert gid in prompt
    scene = reading.get_scene(g, "three_visits")
    for bucket in ("characters", "places"):
        for entry in scene.get(bucket, []):
            assert entry["canonical"] in prompt
    assert "故事正文、题干和所有选项" in prompt
    assert "即使很简单、很常见" in prompt
    assert "不得自行扩充白名单" in prompt
    return f"初稿 prompt 含完整 {len(words)} 词、{len(k.allowed_grammar())} 项语法和场景专名"


def t2_rewrite_prompt_contains_full_boundary():
    k = kb.KnowledgeBase.from_seed()
    g = reading.load_scene_glossary()
    cfg = {
        "story_min_words": 50,
        "story_max_words": 100,
        "questions_per_story": 3,
        "options_per_question": 3,
    }
    prev = {
        "draft_text": "Liu Bei is a good man.",
        "questions": [{"question": "Who is good?", "options": ["Liu Bei", "A cat", "A dog"],
                       "correct_option": "Liu Bei", "evidence": "Liu Bei is a good man."}],
    }
    errs = [{
        "kind": "unknown_words", "location": "story", "text": "Liu Bei is a good man.",
        "unknown_words": [{"word": "dragon", "sentence": "Liu Bei is a dragon."}],
    }]
    prompt = eng.build_rewrite_prompt(g, "three_visits", cfg, 1, prev, errs, None, k)
    words = sorted(k.allowed_words())
    assert ", ".join(words) in prompt
    assert f"共 {len(words)} 词" in prompt
    for gid in sorted(k.allowed_grammar()):
        assert gid in prompt
    assert "上一轮失败证据如下" in prompt
    assert "new_words/approved_words/whitelist/known_words" in prompt
    assert "证据" in prompt
    return "重写 prompt 含完整词表/语法/场景专名，并保留失败证据与禁止自报新词约束"


def t3_pure_whitelisted_name_does_not_raise():
    k = kb.KnowledgeBase.from_seed()
    g = reading.load_scene_glossary()
    for text in ("Zhuge Liang.", "Zhuge Liang's."):
        r = reading.check_with_whitelist(k, text, g, "three_visits")
        assert r["ok"] is True
        assert r["unknown_words"] == []
        assert r["grammar_flags"] == []
        assert r["word_count"] == 2
        assert r["content_word_count"] == 0
        assert any(n["word"] == "Zhuge Liang" and n["count"] == 1 for n in r["new_words_used"])
    return "纯白名单专名加标点/属格不再抛 ValueError，ok=True 且保留专名使用记录"


def t4_mixed_name_text_still_strict():
    k = kb.KnowledgeBase.from_seed()
    g = reading.load_scene_glossary()
    r = reading.check_with_whitelist(k, "Zhuge Liang eats pizza.", g, "three_visits")
    assert r["ok"] is False
    assert any(u["word"] == "pizza" for u in r["unknown_words"])
    r2 = reading.check_with_whitelist(k, "Liu Bei has a dragon.", g, "taoyuan_oath")
    assert r2["ok"] is False
    assert any(u["word"] == "dragon" for u in r2["unknown_words"])
    return "专名遮蔽后仍有普通词时继续严格拦截超纲词"


def t5_validation_still_rejects_unknown_in_story_question_option():
    k = kb.KnowledgeBase.from_seed()
    g = reading.load_scene_glossary()
    cfg = {
        "story_min_words": 50,
        "story_max_words": 100,
        "questions_per_story": 3,
        "options_per_question": 3,
    }
    good = (
        "Liu Bei, Guan Yu and Zhang Fei meet in a peach garden. "
        "They are good friends. They talk and help each other. "
        "They make a promise under a big tree. They are happy. "
        "They want to help their country and their people. "
        "The three men become brothers. They drink and eat together. "
        "They stay in the garden and talk for a long time. "
        "The three brothers are ready to help the people."
    )
    q = [
        {"question": "Who meets in the garden?", "options": ["Liu Bei", "A dragon", "A cat"],
         "correct_option": "Liu Bei", "evidence": "Liu Bei, Guan Yu and Zhang Fei meet in a peach garden."},
        {"question": "What do they make?", "options": ["A promise", "A cake", "A boat"],
         "correct_option": "A promise", "evidence": "They make a promise under a big tree."},
        {"question": "Where are they?", "options": ["In a garden", "In a shop", "In a car"],
         "correct_option": "In a garden", "evidence": "They stay in the garden and talk for a long time."},
    ]
    draft = {"draft_text": good, "questions": q}
    v = eng.validate_draft(k, g, "taoyuan_oath", draft, cfg)
    assert not v["ok"]
    kinds = {e["kind"] for e in v["errors"]}
    assert "option_boundary" in kinds
    # schema 仍拒绝自报字段
    parsed, errs = eng.parse_and_validate_schema(json.dumps({**draft, "new_words": {"dragon": "龙"}}))
    assert parsed is None and any("new_words" in e for e in errs)
    return "故事/题目/选项超纲词仍被程序拦截，自报 new_words 仍被 Schema 拒绝"


TESTS = [
    ("D2-4-FIX-1 初稿提示词完整边界", t1_initial_prompt_contains_full_boundary),
    ("D2-4-FIX-2 重写提示词完整边界", t2_rewrite_prompt_contains_full_boundary),
    ("D2-4-FIX-3 纯专名文本空遮蔽边界", t3_pure_whitelisted_name_does_not_raise),
    ("D2-4-FIX-4 混合普通词仍严格", t4_mixed_name_text_still_strict),
    ("D2-4-FIX-5 原有校验/自报字段仍拦截", t5_validation_still_rejects_unknown_in_story_question_option),
]


def main() -> int:
    passed = 0
    for name, fn in TESTS:
        try:
            detail = fn()
            print(f"PASS {name}: {detail}")
            passed += 1
        except Exception as exc:
            print(f"FAIL {name}: {type(exc).__name__}: {exc}")
    print(f"D2-4 LIVE FIX RESULT: {passed}/{len(TESTS)} PASSED")
    return 0 if passed == len(TESTS) else 1


if __name__ == "__main__":
    raise SystemExit(main())