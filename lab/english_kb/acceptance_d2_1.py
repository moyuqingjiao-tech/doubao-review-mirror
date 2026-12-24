"""阶段2·阶段2 D2-1 实跑验收：白名单、属格处理、数据骨架与阶段1隔离。"""

from __future__ import annotations

import copy
import hashlib
import json
import tempfile
from pathlib import Path

import kb
import reading

HERE = Path(__file__).resolve().parent


def _fresh_kb():
    return kb.KnowledgeBase.from_seed()


def _mini_glossary(scene_id: str, characters: list[dict], places: list[dict] | None = None) -> dict:
    return {
        "schema_version": 1,
        "scenes": {
            scene_id: {
                "title_zh": "测试场景",
                "characters": characters,
                "places": places or [],
            }
        },
    }


def t1_glossary_structure():
    g = reading.load_scene_glossary()
    assert set(g["scenes"]) >= {"taoyuan_oath", "three_visits", "red_cliffs"}
    assert reading.get_scene(g, "taoyuan_oath")["title_zh"] == "桃园结义"
    # 非法数据必须被拒绝
    bad = copy.deepcopy(g)
    bad["schema_version"] = 2
    try:
        reading.validate_scene_glossary(bad)
        raise AssertionError("schema_version=2 未被拒绝")
    except reading.SceneGlossaryError:
        pass
    dup = _mini_glossary("x", [
        {"canonical": "Liu Bei", "zh": "刘备", "aliases": []},
        {"canonical": "Guan Yu", "zh": "关羽", "aliases": ["liu bei"]},
    ])
    try:
        reading.validate_scene_glossary(dup)
        raise AssertionError("同场景重复写法未被拒绝")
    except reading.SceneGlossaryError:
        pass
    return "白名单结构合法；schema 错误与同场景写法冲突被拒绝"


def t2_whitelist_and_possessive_generation():
    g = reading.load_scene_glossary()
    names = reading.allowed_names(g, "taoyuan_oath")
    assert "liu bei" in names and "liu bei's" in names
    assert names["liu bei's"]["canonical"] == "Liu Bei" and names["liu bei's"]["possessive"] is True
    assert "guan yu's" in names and "zhang fei's" in names
    assert "zhuo county's" in names
    # 别名及其属格
    g3 = reading.allowed_names(g, "three_visits")
    assert "kongming" in g3 and "kongming's" in g3
    # 不在本场景的曹操不能出现在桃园结义白名单
    assert "cao cao" not in names
    return "桃园结义白名单含 Liu Bei/Guan Yu/Zhang Fei/Zhuo County 及 's 属格；曹操不在该场景白名单"


def t3_possessive_and_curly_apostrophe_masked():
    g = reading.load_scene_glossary()
    for text in [
        "Liu Bei's brother is Guan Yu.",
        "Liu Bei\u2019s brother is Guan Yu.",  # 中文输入法弯撇号
    ]:
        m = reading.mask_whitelisted_names(text, g, "taoyuan_oath")
        assert "Liu Bei" not in m["masked_text"]
        assert "Guan Yu" not in m["masked_text"]
        assert "'s" not in m["masked_text"]
        liu = next(x for x in m["used_names"] if x["canonical"] == "Liu Bei")
        assert liu["count"] == 1 and liu["possessive_count"] == 1
    return "Liu Bei's 与 Liu Bei’s（弯撇号）均整段遮蔽；属格不会被拆出未知词 s"


def t4_check_with_whitelist_passes_and_reports_used_names():
    k = _fresh_kb()
    g = reading.load_scene_glossary()
    r = reading.check_with_whitelist(k, "Liu Bei and Guan Yu are brothers.", g, "taoyuan_oath")
    assert r["ok"] is True, r
    used = {x["word"]: x["meaning"] for x in r["new_words_used"]}
    assert used == {"Liu Bei": "刘备", "Guan Yu": "关羽"}
    assert r["unknown_words"] == [] and r["unmatched_proper_nouns"] == []
    assert r["word_count"] == 7 and r["content_word_count"] == 3
    return "白名单内专名+属格：边界检查通过、new_words_used 正确、原文词数含专名"


def t5_non_whitelisted_cao_cao_blocked():
    k = _fresh_kb()
    g = reading.load_scene_glossary()
    r = reading.check_with_whitelist(k, "Cao Cao and Liu Bei are friends.", g, "taoyuan_oath")
    assert r["ok"] is False
    assert any(u["word"] == "cao" and u["proper_noun"] for u in r["unknown_words"])
    assert [u["word"] for u in r["unmatched_proper_nouns"]] == ["Cao"]
    return "桃园结义场景出现未白名单 Cao Cao：被报 unknown_word 且标记 proper_noun"


def t6_scene_isolation():
    k = _fresh_kb()
    g = reading.load_scene_glossary()
    r1 = reading.check_with_whitelist(k, "Cao Cao is at Red Cliffs.", g, "red_cliffs")
    assert r1["ok"] is True, r1
    r2 = reading.check_with_whitelist(k, "Cao Cao is here.", g, "taoyuan_oath")
    assert r2["ok"] is False and r2["unknown_words"]
    return "场景隔离：Cao Cao/Red Cliffs 只在其所属场景放行，桃园结义场景拦截"


def t7_split_name_not_whitelisted():
    k = _fresh_kb()
    g = reading.load_scene_glossary()
    r = reading.check_with_whitelist(k, "Guan and Yu are brothers.", g, "taoyuan_oath")
    assert r["ok"] is False
    words = {u["word"] for u in r["unknown_words"]}
    assert {"guan", "yu"} <= words
    assert all(u["proper_noun"] for u in r["unknown_words"] if u["word"] in {"guan", "yu"})
    return "专名拆分防绕过：Guan / Yu 单独出现不能借用 Guan Yu 白名单，被报未知大写词"


def t8_no_external_new_words_parameter():
    k = _fresh_kb()
    g = reading.load_scene_glossary()
    try:
        reading.check_with_whitelist(
            k, "Emperor is here.", g, "taoyuan_oath", {"Emperor": "皇帝"}
        )
        raise AssertionError("check_with_whitelist 不应接受外部 new_words")
    except TypeError:
        pass
    # 若无白名单，emperor 确实是超纲词（证明上面的拦截不是空跑）
    r = reading.check_with_whitelist(k, "Emperor is here.", g, "taoyuan_oath")
    assert r["ok"] is False and any(u["word"] == "emperor" for u in r["unknown_words"])
    return "入口不暴露 new_words 参数（LLM 无法自报新词）；Emperor 未白名单时确被判超纲"


def t9_name_ending_in_s_possessive_variants():
    g = _mini_glossary("test_s", [{"canonical": "James", "zh": "詹姆斯", "aliases": []}])
    reading.validate_scene_glossary(g)
    names = reading.allowed_names(g, "test_s")
    assert "james's" in names and "james'" in names
    m = reading.mask_whitelisted_names("James' book and James's pen.", g, "test_s")
    rec = next(x for x in m["used_names"] if x["canonical"] == "James")
    assert rec["count"] == 2 and rec["possessive_count"] == 2
    assert "James" not in m["masked_text"]
    return "以 s 结尾名字：James's 与 James' 两种属格都被程序识别并遮蔽"


def t10_data_files_and_stage1_isolation():
    with tempfile.TemporaryDirectory() as d:
        paths = reading.init_reading_files(d)
        assert {p.name for p in paths.values()} == {
            "reading_config.json", "reading_stories.json",
            "reading_progress.json", "reading_pending_words.json",
        }
        cfg = json.loads((Path(d) / "reading_config.json").read_text(encoding="utf-8"))
        assert cfg["story_min_words"] == 50 and cfg["story_max_words"] == 100
        assert cfg["questions_per_story"] == 3 and cfg["max_rewrites"] == 2 and cfg["max_attempts"] == 3
        stories = json.loads((Path(d) / "reading_stories.json").read_text(encoding="utf-8"))
        assert stories == {"schema_version": 1, "stories": {}}
        # 不创建阶段1的任何文件
        assert not (Path(d) / "progress.json").exists()
        assert not (Path(d) / "practice_log.jsonl").exists()
        assert not (Path(d) / "training_config.json").exists()
        # 已有文件不覆盖
        (Path(d) / "reading_progress.json").write_text('{"keep":true}', encoding="utf-8")
        reading.init_reading_files(d)
        assert json.loads((Path(d) / "reading_progress.json").read_text(encoding="utf-8")) == {"keep": True}
    # 结构校验：合法故事通过，缺字段/重复选项/correct_option 不存在被拒
    good = {
        "story_id": "s1", "version": 1, "scene_id": "taoyuan_oath", "title": "Test", "text": "x",
        "word_count": 60, "new_words": [], "check_report": {}, "attempt_count": 1,
        "status": "published", "created_at": "2026-12-24T08:00:00+08:00",
        "questions": [
            {"question_id": f"q{i}", "question": "Q?", "options": ["A", "B", "C"],
             "correct_option": "A", "evidence": "x"} for i in range(3)
        ],
    }
    reading.validate_story_structure(good)
    bad = copy.deepcopy(good); bad["questions"][0]["options"] = ["A", "A", "B"]
    try:
        reading.validate_story_structure(bad)
        raise AssertionError("重复选项未被拒绝")
    except reading.ReadingDataError:
        pass
    bad = copy.deepcopy(good); bad["questions"][0]["correct_option"] = "Z"
    try:
        reading.validate_story_structure(bad)
        raise AssertionError("不存在的 correct_option 未被拒绝")
    except reading.ReadingDataError:
        pass
    return "四个阅读数据文件独立初始化、不覆盖已有文件、不碰阶段1文件；故事结构校验生效"


def _story_with(n_questions: int = 3) -> dict:
    return {
        "story_id": "s1", "version": 1, "scene_id": "taoyuan_oath", "title": "Test", "text": "x",
        "word_count": 60, "new_words": [], "check_report": {}, "attempt_count": 1,
        "status": "published", "created_at": "2026-12-24T08:00:00+08:00",
        "questions": [
            {"question_id": f"q{i}", "question": "Q?", "options": ["A", "B", "C"],
             "correct_option": "A", "evidence": "x"} for i in range(n_questions)
        ],
    }


def _expect_story_rejected(story: dict, label: str):
    try:
        reading.validate_story_structure(story)
        raise AssertionError(f"{label} 未被拒绝")
    except reading.ReadingDataError:
        pass


def t11_r1_t1_zero_questions():
    _expect_story_rejected(_story_with(0), "0 道题")
    return "D2-1-R1-T1：0 道题的故事被拒绝"


def t12_r1_t2_two_questions():
    _expect_story_rejected(_story_with(2), "2 道题")
    return "D2-1-R1-T2：2 道题的故事被拒绝"


def t13_r1_t3_four_questions():
    _expect_story_rejected(_story_with(4), "4 道题")
    return "D2-1-R1-T3：4 道题的故事被拒绝"


def t14_r1_t4_question_fields_and_options():
    base = _story_with(3)
    bad = copy.deepcopy(base); bad["questions"][0]["options"] = ["A", "B", "C", "D"]
    _expect_story_rejected(bad, "4 个选项")
    bad = copy.deepcopy(base); bad["questions"][0]["options"] = ["A", "B", 3]
    _expect_story_rejected(bad, "非字符串选项")
    bad = copy.deepcopy(base); bad["questions"][0]["options"] = ["A", "", "C"]
    _expect_story_rejected(bad, "空选项")
    bad = copy.deepcopy(base); bad["questions"][0]["options"] = ["A", "A", "C"]
    _expect_story_rejected(bad, "重复选项")
    for field in ("question", "evidence"):
        bad = copy.deepcopy(base); bad["questions"][0][field] = "   "
        _expect_story_rejected(bad, f"{field} 为空")
        bad = copy.deepcopy(base); bad["questions"][0][field] = 123
        _expect_story_rejected(bad, f"{field} 非字符串")
    bad = copy.deepcopy(base); bad["questions"][0]["question_id"] = ""
    _expect_story_rejected(bad, "空 question_id")
    bad = copy.deepcopy(base); bad["questions"][1]["question_id"] = "q0"
    _expect_story_rejected(bad, "重复 question_id")
    bad = copy.deepcopy(base); bad["questions"][0]["correct_option"] = "Z"
    _expect_story_rejected(bad, "correct_option 不存在")
    reading.validate_story_structure(_story_with(3))  # 合法对照
    return "D2-1-R1-T4：选项数量/类型/唯一性、question/evidence 非空、question_id、correct_option 均强制校验"


def t15_r2_t1_missing_version():
    bad = _story_with(3); bad.pop("version")
    _expect_story_rejected(bad, "缺少 version")
    return "D2-1-R2-T1：缺少 version 被拒绝"


def t16_r2_t2_bad_version():
    base = _story_with(3)
    reading.validate_story_structure(base)
    for bad_version in (0, -1, "1", True, None):
        bad = copy.deepcopy(base); bad["version"] = bad_version
        _expect_story_rejected(bad, f"version={bad_version!r}")
    return "D2-1-R2-T2：version=0/-1/字符串/布尔/None 被拒绝，version=1 通过"


def t17_r2_t3_pending_statuses():
    base = {"word": "emperor", "scene_id": "taoyuan_oath",
            "source_sentence": "The emperor is here.", "status": "pending",
            "first_seen_at": "2026-12-24T08:00:00+08:00"}
    for st in ("pending", "approved_for_story", "approved_for_kb", "rejected"):
        rec = dict(base); rec["status"] = st
        reading.validate_pending_word_record(rec)
    for bad_status in ("approved", "confirmed", "exported_to_kb", "rejected_for_story"):
        rec = dict(base); rec["status"] = bad_status
        try:
            reading.validate_pending_word_record(rec)
            raise AssertionError(f"非法 pending 状态 {bad_status} 未被拒绝")
        except reading.ReadingDataError:
            pass
    assert reading.PENDING_WORD_STATUSES == {
        "pending", "approved_for_story", "approved_for_kb", "rejected"
    }
    return "D2-1-R2-T3：pending 区分本篇批准 approved_for_story 与导出批准 approved_for_kb（不等于 KB confirmed），旧 approved 被拒"


TESTS = [
    ("D2-1-1 白名单文件结构与非法数据拒绝", t1_glossary_structure),
    ("D2-1-2 白名单与 's 属格程序生成", t2_whitelist_and_possessive_generation),
    ("D2-1-3 属格（含弯撇号）整段遮蔽", t3_possessive_and_curly_apostrophe_masked),
    ("D2-1-4 白名单内专名与属格通过边界检查", t4_check_with_whitelist_passes_and_reports_used_names),
    ("D2-1-5 未白名单 Cao Cao 被拦截", t5_non_whitelisted_cao_cao_blocked),
    ("D2-1-6 场景隔离", t6_scene_isolation),
    ("D2-1-7 专名拆分 Guan/Yu 不放行", t7_split_name_not_whitelisted),
    ("D2-1-8 入口不暴露 new_words 防投毒", t8_no_external_new_words_parameter),
    ("D2-1-9 s 结尾名字双属格", t9_name_ending_in_s_possessive_variants),
    ("D2-1-10 阅读数据骨架与阶段1隔离", t10_data_files_and_stage1_isolation),
    ("D2-1-R1-T1 故事0道题拒绝", t11_r1_t1_zero_questions),
    ("D2-1-R1-T2 故事2道题拒绝", t12_r1_t2_two_questions),
    ("D2-1-R1-T3 故事4道题拒绝", t13_r1_t3_four_questions),
    ("D2-1-R1-T4 题目选项不是3个字符串等拒绝", t14_r1_t4_question_fields_and_options),
    ("D2-1-R2-T1 缺少version拒绝", t15_r2_t1_missing_version),
    ("D2-1-R2-T2 version为0或负数拒绝", t16_r2_t2_bad_version),
    ("D2-1-R2-T3 pending四状态区分", t17_r2_t3_pending_statuses),
]


def main():
    passed = 0
    for name, fn in TESTS:
        try:
            msg = fn()
            print(f"[PASS] {name} — {msg}")
            passed += 1
        except Exception as exc:  # noqa: BLE001
            print(f"[FAIL] {name} — {type(exc).__name__}: {exc}")
    print(f"\n合计：{passed}/{len(TESTS)} 通过")
    if passed != len(TESTS):
        raise SystemExit(1)


if __name__ == "__main__":
    main()