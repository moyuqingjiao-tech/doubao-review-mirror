"""阶段2·阶段2 D2-2 实跑验收：FakeLLM + 完整校验状态机（不接真实 LLM）。"""

from __future__ import annotations

import copy
import hashlib
import json
import tempfile
from pathlib import Path

import kb
import reading
import reading_engine as eng

HERE = Path(__file__).resolve().parent
SCENE = "taoyuan_oath"

GOOD_STORY = (
    "Liu Bei, Guan Yu, and Zhang Fei are brothers. They are in a small garden in Zhuo County. "
    "The garden is good. There are many trees and flowers in the garden. The three men are good friends. "
    "They talk and laugh under a big tree. They say, \"We are brothers now. We can help our friends. Our home is here.\" "
    "Liu Bei is happy. Guan Yu is happy. Zhang Fei is happy. They like the garden and they like their new brothers. "
    "It is a good day for the three men."
)

GOOD_Q = [
    {
        "question": "Where are Liu Bei, Guan Yu, and Zhang Fei?",
        "options": ["In a garden", "In a school", "At a river"],
        "correct_option": "In a garden",
        "evidence": "They are in a small garden in Zhuo County.",
    },
    {
        "question": "What do the three men say?",
        "options": ["We are brothers now.", "We are teachers now.", "We are at home now."],
        "correct_option": "We are brothers now.",
        "evidence": "We are brothers now.",
    },
    {
        "question": "Are the three men happy?",
        "options": ["Yes, they are.", "No, they are not.", "Yes, they can."],
        "correct_option": "Yes, they are.",
        "evidence": "Liu Bei is happy.",
    },
]

GOOD = {"draft_text": GOOD_STORY, "questions": GOOD_Q}


def _fresh_kb():
    return kb.KnowledgeBase.from_seed()


def _glossary():
    return reading.load_scene_glossary()


def _bad_story(old: str, new: str) -> str:
    assert old in GOOD_STORY
    return GOOD_STORY.replace(old, new)


BAD_EMPEROR_STORY = _bad_story(
    "The three men are good friends.",
    "The emperor is a good friend of the three men.",
)
BAD_DRAGON_STORY = _bad_story(
    "The three men are good friends.",
    "The dragon is a good friend of the three men.",
)


def _with_story(story: str) -> dict:
    return {"draft_text": story, "questions": copy.deepcopy(GOOD_Q)}


def _run(responses, tmp: str | Path, story_id: str = "story_test"):
    llm = eng.FakeLLM(responses)
    engine = eng.ReadingEngine(_fresh_kb(), _glossary(), tmp, llm)
    result = engine.generate_story(SCENE, story_id=story_id)
    return result, llm


def _read_stories(tmp: str | Path) -> dict:
    p = Path(tmp) / "reading_stories.json"
    if not p.exists():
        return {"stories": {}}
    return json.loads(p.read_text(encoding="utf-8"))


def _failed_lines(tmp: str | Path) -> list[dict]:
    p = Path(tmp) / "failed_attempts.jsonl"
    if not p.exists():
        return []
    return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines() if x.strip()]


def t01_initial_pass_published():
    with tempfile.TemporaryDirectory() as d:
        res, llm = _run([GOOD], d)
        assert res["ok"] and res["published"] and res["attempts"] == 1
        st = res["story"]
        assert st["version"] == 1 and st["status"] == "published"
        assert st["attempt_count"] == 1 and st["word_count"] == 91
        assert st["check_report"]["ok"] is True
        assert len(st["questions"]) == 3
        assert all(q["question_id"] == f"q{i + 1}" for i, q in enumerate(st["questions"]))
        saved = _read_stories(d)["stories"]
        assert list(saved) == ["story_test#v1"]
        assert saved["story_test#v1"]["text"] == GOOD_STORY
        assert len(llm.prompts) == 1 and "new_words" in llm.prompts[0]
        assert _failed_lines(d) == []
    return "初稿直接通过：发布 story#v1，记录 check_report/attempt_count=1"


def t02_first_rewrite_passes():
    with tempfile.TemporaryDirectory() as d:
        res, llm = _run([_with_story(BAD_EMPEROR_STORY), GOOD], d)
        assert res["ok"] and res["attempts"] == 2
        recs = res["attempt_records"]
        assert recs[0]["ok"] is False and any(e["kind"] == "unknown_words" for e in recs[0]["errors"])
        assert recs[1]["ok"] is True
        # 重写 prompt 必须带未知词和原句证据，并明确禁止自报新词
        p1 = llm.prompts[1]
        assert "emperor" in p1 and "The emperor is a good friend of the three men." in p1
        assert "new_words" in p1
        assert res["story"]["attempt_count"] == 2
    return "初稿失败→第一次重写通过：attempt=2 发布；重写 prompt 带未知词 emperor 及原句证据"


def t03_second_rewrite_passes_full_recheck():
    with tempfile.TemporaryDirectory() as d:
        # attempt0 emperor；attempt1 改成 dragon（旧词修掉但引入新超纲词）；attempt2 通过
        res, llm = _run([_with_story(BAD_EMPEROR_STORY), _with_story(BAD_DRAGON_STORY), GOOD], d)
        assert res["ok"] and res["attempts"] == 3
        r0, r1, r2 = res["attempt_records"]
        assert not r0["ok"] and not r1["ok"] and r2["ok"]
        assert any(u["word"] == "emperor" for e in r0["errors"] if e["kind"] == "unknown_words" for u in e["unknown_words"])
        assert any(u["word"] == "dragon" for e in r1["errors"] if e["kind"] == "unknown_words" for u in e["unknown_words"])
        assert "dragon" in llm.prompts[2] and "The dragon is a good friend of the three men." in llm.prompts[2]
        assert res["story"]["attempt_count"] == 3
        assert len(llm.prompts) == 3
    return "初稿+第一次均失败→第二次重写通过：每次整篇重检，修旧词后引入的 dragon 被再次拦住"


def t04_three_failures_no_publish():
    with tempfile.TemporaryDirectory() as d:
        bad1 = _with_story(BAD_EMPEROR_STORY)
        bad2 = _with_story(BAD_DRAGON_STORY)
        bad3 = _with_story(_bad_story("The three men are good friends.", "The monster is a good friend of the three men."))
        res, llm = _run([bad1, bad2, bad3], d)
        assert res["ok"] is False and res["published"] is False and res["attempts"] == 3
        assert _read_stories(d)["stories"] == {}
        logs = _failed_lines(d)
        assert len(logs) == 1 and logs[0]["attempt_count"] == 3
        assert logs[0]["scene_id"] == SCENE
        assert len(logs[0]["attempts"]) == 3
        assert all(not a["ok"] for a in logs[0]["attempts"])
        assert res["failure_record"]["failure_reasons"]
    return "三次均失败：不写 reading_stories（空），failed_attempts.jsonl 追加1条 attempt_count=3 诊断"


def t05_question_out_of_bound():
    with tempfile.TemporaryDirectory() as d:
        qbad = copy.deepcopy(GOOD)
        qbad["questions"][0]["question"] = "Where is the emperor?"
        res, llm = _run([qbad, GOOD], d)
        assert res["ok"] and res["attempts"] == 2
        errs = res["attempt_records"][0]["errors"]
        assert any(e["kind"] == "question_boundary" and "question_1_question" == e["location"] for e in errs), errs
        assert any(u["word"] == "emperor" for e in errs if e["kind"] == "question_boundary" for u in e["unknown_words"])
        assert "Where is the emperor?" in llm.prompts[1]
    return "正文通过但题干超纲：第0轮被 question_boundary 拒；重写 prompt 带题干超纲证据"


def t06_option_out_of_bound():
    with tempfile.TemporaryDirectory() as d:
        obad = copy.deepcopy(GOOD)
        obad["questions"][0]["options"][1] = "In a dragon cave."
        res, llm = _run([obad, GOOD], d)
        assert res["ok"] and res["attempts"] == 2
        errs = res["attempt_records"][0]["errors"]
        assert any(e["kind"] == "option_boundary" and e["location"] == "question_1_option_2" for e in errs), errs
        assert "In a dragon cave." in llm.prompts[1]
    return "正文通过但选项超纲：第0轮被 option_boundary 拒；重写 prompt 带选项超纲文本"


def t07_new_words_poison_rejected():
    with tempfile.TemporaryDirectory() as d:
        poisoned = copy.deepcopy(GOOD); poisoned["new_words"] = {"emperor": "皇帝"}
        res, llm = _run([poisoned, GOOD], d)
        assert res["ok"] and res["attempts"] == 2
        errs0 = res["attempt_records"][0]["errors"]
        assert any("禁止字段 new_words" in e["message"] for e in errs0), errs0
        assert "禁止字段 new_words" in llm.prompts[1]
        # 三轮都投毒时也绝不能发布
        with tempfile.TemporaryDirectory() as d2:
            res2, _ = _run([poisoned, poisoned, poisoned], d2)
            assert not res2["published"] and _read_stories(d2)["stories"] == {}
            assert len(_failed_lines(d2)) == 1
    return "模型返回 new_words 投毒字段：严格 Schema 拒绝并记入重写证据；三轮都投毒也不发布"


def t08_missing_extra_bad_json_rejected():
    with tempfile.TemporaryDirectory() as d:
        missing = copy.deepcopy(GOOD); missing.pop("draft_text")
        extra = copy.deepcopy(GOOD); extra["extra_note"] = "hi"
        bad_json = "{not valid json"
        res, llm = _run([missing, extra, bad_json], d)
        assert not res["published"] and res["attempts"] == 3
        msgs = [[e["message"] for e in r["errors"]] for r in res["attempt_records"]]
        assert any("缺少字段：draft_text" in m for m in msgs[0])
        assert any("不允许的额外字段：extra_note" in m for m in msgs[1])
        assert any("不是合法 JSON" in m for m in msgs[2])
        assert _read_stories(d)["stories"] == {}
        assert len(_failed_lines(d)) == 1
    return "缺字段/额外字段/非法 JSON：全部被 Schema 拒绝；三轮失败不发布只写诊断"


def t09_evidence_not_in_story():
    with tempfile.TemporaryDirectory() as d:
        ebad = copy.deepcopy(GOOD)
        ebad["questions"][0]["evidence"] = "They are in a big palace."
        res, llm = _run([ebad, GOOD], d)
        assert res["ok"] and res["attempts"] == 2
        errs = res["attempt_records"][0]["errors"]
        assert any(e["kind"] == "evidence_not_in_story" for e in errs), errs
        assert "They are in a big palace." in llm.prompts[1]
        assert "不是故事原文连续子串" in llm.prompts[1]
    return "evidence 不在故事中：被 evidence_not_in_story 拒绝；重写 prompt 要求改为原文逐字句子"


def t10_word_count_out_of_range():
    with tempfile.TemporaryDirectory() as d:
        short = "Liu Bei and Guan Yu are brothers."
        sbad = {"draft_text": short, "questions": copy.deepcopy(GOOD_Q)}
        res, llm = _run([sbad, GOOD], d)
        assert res["ok"] and res["attempts"] == 2
        errs = res["attempt_records"][0]["errors"]
        assert any(e["kind"] == "word_count" for e in errs), errs
        assert "不在 50-100" in llm.prompts[1]
    return "故事少于50词：word_count 校验拒绝；重写 prompt 明确词数要求"


def t11_story_version_immutable():
    with tempfile.TemporaryDirectory() as d:
        res1, _ = _run([GOOD], d)
        res2, _ = _run([GOOD], d)
        assert res1["story"]["version"] == 1 and res2["story"]["version"] == 2
        saved = _read_stories(d)["stories"]
        assert set(saved) == {"story_test#v1", "story_test#v2"}
        assert saved["story_test#v1"]["text"] == saved["story_test#v2"]["text"] == GOOD_STORY
    return "同一 story_id 再次发布自动生成 v2，v1 原样保留，不原地覆盖"


def t12_stage1_isolation_hashes():
    watched = [
        HERE / "kb.py", HERE / "training.py",
        HERE / "progress.json", HERE / "practice_log.jsonl", HERE / "training_config.json",
    ]
    # 阶段1数据文件可能不存在（仓库里通常在 samples/ 下），存在才比较
    before = {str(p): hashlib.sha256(p.read_bytes()).hexdigest() for p in watched if p.exists()}
    with tempfile.TemporaryDirectory() as d:
        res, _ = _run([GOOD], d)
        assert res["published"]
        files = {p.name for p in Path(d).iterdir()}
        assert files <= {"reading_stories.json", "reading_config.json"} or files == {"reading_stories.json"}
        assert "progress.json" not in files and "practice_log.jsonl" not in files
        assert "training_config.json" not in files and "training_progress.json" not in files
    after = {str(p): hashlib.sha256(p.read_bytes()).hexdigest() for p in watched if p.exists()}
    assert before == after
    return "运行成功流程后：阶段1文件哈希零变化，临时目录未生成阶段1任何数据文件"


def t13_grammar_flags_and_sentence_evidence_in_prompt():
    with tempfile.TemporaryDirectory() as d:
        grammar_bad = _with_story(_bad_story(
            "They talk and laugh under a big tree.",
            "They went under a big tree.",
        ))
        res, llm = _run([grammar_bad, GOOD], d)
        assert res["ok"] and res["attempts"] == 2
        errs = res["attempt_records"][0]["errors"]
        assert any(e["kind"] == "grammar_flags" for e in errs), errs
        p1 = llm.prompts[1]
        assert "past_simple" in p1 and "went" in p1
        assert "They went under a big tree." in p1
    return "正文语法超纲（went/general past）：被 grammar_flags 拒；重写 prompt 带 past_simple + went + 原句"


def t14_max_attempts_config_capped():
    # 0 / 负数 / >3 / 非整数：明确拒绝，不能执行也不能突破 3 轮
    for bad in (0, -1, -5, 4, 5, "3", True, None):
        with tempfile.TemporaryDirectory() as d:
            llm = eng.FakeLLM([GOOD, GOOD, GOOD, GOOD, GOOD])
            engine = eng.ReadingEngine(_fresh_kb(), _glossary(), d, llm, config={"max_attempts": bad})
            try:
                engine.generate_story(SCENE, story_id="story_test")
                raise AssertionError(f"max_attempts={bad!r} 未被拒绝")
            except reading.ReadingDataError:
                pass
            assert llm.calls == [], f"非法配置 {bad!r} 仍调用了 LLM"
            assert _read_stories(d)["stories"] == {}
            assert _failed_lines(d) == []
    # 3：允许完整三轮（三次全失败也只调 3 次 LLM）
    with tempfile.TemporaryDirectory() as d:
        bad_resp = _with_story(BAD_EMPEROR_STORY)
        llm = eng.FakeLLM([bad_resp, bad_resp, bad_resp, bad_resp])
        engine = eng.ReadingEngine(_fresh_kb(), _glossary(), d, llm, config={"max_attempts": 3})
        res = engine.generate_story(SCENE, story_id="story_test")
        assert res["attempts"] == 3 and len(llm.calls) == 3 and not res["published"]
    # 减少重试次数是允许的：配置 1 / 2 仍有效
    with tempfile.TemporaryDirectory() as d:
        bad_resp = _with_story(BAD_EMPEROR_STORY)
        llm = eng.FakeLLM([bad_resp, GOOD, GOOD])
        engine = eng.ReadingEngine(_fresh_kb(), _glossary(), d, llm, config={"max_attempts": 2})
        res = engine.generate_story(SCENE, story_id="story_test")
        assert res["attempts"] == 2 and len(llm.calls) == 2 and res["published"]
    return "max_attempts=0/负数/4/5/非整数被明确拒绝且不调 LLM；3 最多三轮；1/2 可减少重试"


TESTS = [
    ("D2-2-01 初稿直接通过发布", t01_initial_pass_published),
    ("D2-2-02 初稿失败第一次重写通过", t02_first_rewrite_passes),
    ("D2-2-03 第二次重写通过且整篇重检", t03_second_rewrite_passes_full_recheck),
    ("D2-2-04 三次均失败不发布只写诊断", t04_three_failures_no_publish),
    ("D2-2-05 题干超纲拒绝", t05_question_out_of_bound),
    ("D2-2-06 选项超纲拒绝", t06_option_out_of_bound),
    ("D2-2-07 new_words投毒字段拒绝", t07_new_words_poison_rejected),
    ("D2-2-08 缺字段/额外字段/非法JSON拒绝", t08_missing_extra_bad_json_rejected),
    ("D2-2-09 evidence不在原文拒绝", t09_evidence_not_in_story),
    ("D2-2-10 词数超范围拒绝", t10_word_count_out_of_range),
    ("D2-2-11 已发布版本不原地覆盖", t11_story_version_immutable),
    ("D2-2-12 阶段1文件隔离哈希零变化", t12_stage1_isolation_hashes),
    ("D2-2-13 语法超纲与重写原句证据", t13_grammar_flags_and_sentence_evidence_in_prompt),
    ("D2-2-14 max_attempts代码级上限1~3", t14_max_attempts_config_capped),
]


def main():
    passed = 0
    for name, fn in TESTS:
        try:
            msg = fn()
            print(f"[PASS] {name} — {msg}")
            passed += 1
        except Exception as exc:  # noqa: BLE001
            import traceback
            print(f"[FAIL] {name} — {type(exc).__name__}: {exc}")
            traceback.print_exc()
    print(f"\n合计：{passed}/{len(TESTS)} 通过")
    if passed != len(TESTS):
        raise SystemExit(1)


if __name__ == "__main__":
    main()