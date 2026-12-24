"""D2-3 S2 实跑验收：来源收集、去重与四态审核状态机。"""

from __future__ import annotations

import tempfile
from pathlib import Path

import reading
import reading_pending as rp

TS = "2026-12-24T08:00:00+08:00"
TS2 = "2026-12-24T09:00:00+08:00"


def fresh_store():
    d = tempfile.TemporaryDirectory()
    p = Path(d.name) / "reading_pending_words.json"
    return d, p, rp.PendingWordStore(path=p)


def s2_01_first_collect_creates_full_record():
    d, p, st = fresh_store()
    try:
        ids = st.collect_from_validation(
            "taoyuan_oath", "story_a", 1, "story",
            "The emperor met his brother. They were happy.",
            [{"word": "Emperor", "count": 1}], now=TS,
        )
        assert ids == ["taoyuan_oath:emperor"]
        rec = st.load()["words"]["taoyuan_oath:emperor"]
        assert rec["pending_id"] == "taoyuan_oath:emperor"
        assert rec["word"] == "emperor" and rec["scene_id"] == "taoyuan_oath"
        assert rec["status"] == "pending" and rec["review_note"] == ""
        assert rec["first_seen_at"] == rec["updated_at"] == TS
        assert rec["story_id"] == "story_a" and rec["story_version"] == 1
        assert rec["source_type"] == "story"
        assert rec["source_sentence"] == "The emperor met his brother."
        assert len(rec["sources"]) == 1 and rec["sources"][0]["seen_at"] == TS
    finally:
        d.cleanup()
    return "T01 首次收集：word 规范化、pending_id/字段完整、status=pending、原句由 text 定位"


def s2_02_same_source_idempotent_new_source_appended():
    d, p, st = fresh_store()
    try:
        args = ("taoyuan_oath", "story_a", 1, "story", "The emperor met his brother.", [{"word": "emperor"}])
        st.collect_from_validation(*args, now=TS)
        before = p.read_bytes()
        st.collect_from_validation(*args, now=TS2)
        assert p.read_bytes() == before, "同来源幂等写入不应改写文件/updated_at"
        # 新来源（不同原句）追加
        st.collect_from_validation(
            "taoyuan_oath", "story_a", 1, "story", "The emperor was kind.", [{"word": "emperor"}], now=TS2
        )
        rec = st.load()["words"]["taoyuan_oath:emperor"]
        assert len(rec["sources"]) == 2
        assert rec["updated_at"] == TS2
        assert rec["first_seen_at"] == TS
        assert rec["source_sentence"] == "The emperor met his brother."
    finally:
        d.cleanup()
    return "T02 同词同 scene：四元组同来源完全幂等；新来源追加到 sources 并更新 updated_at，保留首次字段"


def s2_03_different_versions_preserved():
    d, p, st = fresh_store()
    try:
        text = "The emperor met his brother."
        st.collect_from_validation("taoyuan_oath", "story_a", 1, "story", text, [{"word": "emperor"}], now=TS)
        st.collect_from_validation("taoyuan_oath", "story_a", 2, "story", text, [{"word": "emperor"}], now=TS2)
        rec = st.load()["words"]["taoyuan_oath:emperor"]
        assert [s["story_version"] for s in rec["sources"]] == [1, 2]
        # 不同 source_type 也保留
        st.collect_from_validation("taoyuan_oath", "story_a", 1, "question", text, [{"word": "emperor"}], now=TS2)
        rec = st.load()["words"]["taoyuan_oath:emperor"]
        assert len(rec["sources"]) == 3
    finally:
        d.cleanup()
    return "T03 同词不同故事版本/不同 source_type 来源全部保留"


def s2_04_different_scene_not_merged():
    d, p, st = fresh_store()
    try:
        st.collect_from_validation("taoyuan_oath", "s1", 1, "story", "The emperor smiled.", [{"word": "emperor"}], now=TS)
        st.collect_from_validation("chibi_battle", "s2", 1, "story", "The emperor worried.", [{"word": "emperor"}], now=TS2)
        words = st.load()["words"]
        assert set(words) == {"taoyuan_oath:emperor", "chibi_battle:emperor"}
        assert words["taoyuan_oath:emperor"]["sources"][0]["story_id"] == "s1"
        assert words["chibi_battle:emperor"]["sources"][0]["story_id"] == "s2"
    finally:
        d.cleanup()
    return "T04 不同 scene 同词分为两条 pending，不合并语境"


def s2_05_review_pending_to_story():
    d, p, st = fresh_store()
    try:
        st.collect_from_validation("taoyuan_oath", "s1", 1, "story", "The emperor smiled.", [{"word": "emperor"}], now=TS)
        rec = st.review_word("taoyuan_oath:emperor", "approved_for_story", note="本篇可用", now=TS2)
        assert rec["status"] == "approved_for_story" and rec["review_note"] == "本篇可用"
        assert rec["updated_at"] == TS2
        assert st.load()["words"]["taoyuan_oath:emperor"]["status"] == "approved_for_story"
    finally:
        d.cleanup()
    return "T05 pending → approved_for_story 本篇批准，备注与 updated_at 更新"


def s2_06_two_step_to_kb_and_no_jump():
    d, p, st = fresh_store()
    try:
        st.collect_from_validation("taoyuan_oath", "s1", 1, "story", "The emperor smiled.", [{"word": "emperor"}], now=TS)
        before = p.read_bytes()
        try:
            st.review_word("taoyuan_oath:emperor", "approved_for_kb", now=TS2)
            raise AssertionError("pending → approved_for_kb 跳级未被拒绝")
        except rp.PendingWordStateError:
            pass
        assert p.read_bytes() == before
        st.review_word("taoyuan_oath:emperor", "approved_for_story", now=TS2)
        rec = st.review_word("taoyuan_oath:emperor", "approved_for_kb", now=TS2)
        assert rec["status"] == "approved_for_kb"
    finally:
        d.cleanup()
    return "T06 禁止 pending → approved_for_kb 跳级且不落盘；两步升级成功"


def s2_07_rejected_terminal_keeps_status_but_appends_source():
    d, p, st = fresh_store()
    try:
        st.collect_from_validation("taoyuan_oath", "s1", 1, "story", "The emperor smiled.", [{"word": "emperor"}], now=TS)
        st.review_word("taoyuan_oath:emperor", "rejected", note="不适合", now=TS2)
        st.collect_from_validation("taoyuan_oath", "s1", 2, "story", "The emperor was sad.", [{"word": "emperor"}], now=TS2)
        rec = st.load()["words"]["taoyuan_oath:emperor"]
        assert rec["status"] == "rejected" and rec["review_note"] == "不适合"
        assert len(rec["sources"]) == 2
        before = p.read_bytes()
        try:
            st.review_word("taoyuan_oath:emperor", "pending", now=TS2)
            raise AssertionError("rejected → pending 未被拒绝")
        except rp.PendingWordStateError:
            pass
        assert p.read_bytes() == before
    finally:
        d.cleanup()
    return "T07 rejected 为终态：再次出现只追加来源状态不变；任何转出被拒且文件不变"


def s2_08_all_illegal_transitions_no_write():
    cases = [
        ("pending", "approved_for_kb"),
        ("approved_for_story", "pending"),
        ("approved_for_kb", "approved_for_story"),
        ("approved_for_kb", "pending"),
        ("rejected", "approved_for_story"),
        ("rejected", "approved_for_kb"),
    ]
    d, p, st = fresh_store()
    try:
        for start, target in cases:
            p.unlink(missing_ok=True)
            st.collect_from_validation("taoyuan_oath", "s1", 1, "story", "The emperor smiled.", [{"word": "emperor"}], now=TS)
            if start == "approved_for_story":
                st.review_word("taoyuan_oath:emperor", "approved_for_story", now=TS)
            elif start == "approved_for_kb":
                st.review_word("taoyuan_oath:emperor", "approved_for_story", now=TS)
                st.review_word("taoyuan_oath:emperor", "approved_for_kb", now=TS)
            elif start == "rejected":
                st.review_word("taoyuan_oath:emperor", "rejected", now=TS)
            before = p.read_bytes()
            try:
                st.review_word("taoyuan_oath:emperor", target, now=TS2)
                raise AssertionError(f"{start} → {target} 未被拒绝")
            except rp.PendingWordStateError:
                pass
            assert p.read_bytes() == before, f"{start} → {target} 非法但改写了文件"
        # 同状态幂等：无新备注时字节完全不变
        p.unlink(missing_ok=True)
        st.collect_from_validation("taoyuan_oath", "s1", 1, "story", "The emperor smiled.", [{"word": "emperor"}], now=TS)
        before = p.read_bytes()
        st.review_word("taoyuan_oath:emperor", "pending", now=TS2)
        assert p.read_bytes() == before
    finally:
        d.cleanup()
    return "T08 全部非法转换（跳级/降级/回退/终态转出）拒绝且原文件字节不变；同状态幂等不改文件"


def s2_09_legacy_status_rejected():
    d, p, st = fresh_store()
    try:
        st.collect_from_validation("taoyuan_oath", "s1", 1, "story", "The emperor smiled.", [{"word": "emperor"}], now=TS)
        before = p.read_bytes()
        for bad in ("approved", "confirmed", "", None, "unknown"):
            try:
                st.review_word("taoyuan_oath:emperor", bad, now=TS2)
                raise AssertionError(f"非法目标状态 {bad!r} 未被拒绝")
            except rp.PendingWordStateError:
                pass
        assert p.read_bytes() == before
        # 文件里旧状态记录加载即拒绝
        data = st.load(); data["words"]["taoyuan_oath:emperor"]["status"] = "approved"
        p.write_text(__import__("json").dumps(data, ensure_ascii=False), encoding="utf-8")
        try:
            st.load()
            raise AssertionError("旧状态 approved 记录未被拒绝")
        except reading.ReadingDataError:
            pass
    finally:
        d.cleanup()
    return "T09 旧状态 approved/confirmed 等作为目标或文件记录均被拒绝，不写文件"


def s2_10_validation_rejects_bad_evidence_without_write():
    d, p, st = fresh_store()
    try:
        st.collect_from_validation("taoyuan_oath", "s1", 1, "story", "The emperor smiled.", [{"word": "emperor"}], now=TS)
        before = p.read_bytes()
        bad_calls = [
            # 原句找不到词
            lambda: st.collect_from_validation("taoyuan_oath", "s1", 1, "story", "The emperor smiled.", [{"word": "dragon"}], now=TS2),
            # 非法来源类型（模型自报 new_words 风格 / failed_draft 不走此入口）
            lambda: st.collect_from_validation("taoyuan_oath", "s1", 1, "llm_new_words", "The emperor smiled.", [{"word": "emperor"}], now=TS2),
            lambda: st.collect_from_validation("taoyuan_oath", "s1", 1, "failed_draft_story", "The emperor smiled.", [{"word": "emperor"}], now=TS2),
            # 非法单词：短语/数字/中文/空
            lambda: st.collect_from_validation("taoyuan_oath", "s1", 1, "story", "The emperor smiled.", [{"word": "two words"}], now=TS2),
            lambda: st.collect_from_validation("taoyuan_oath", "s1", 1, "story", "The emperor smiled.", [{"word": "123"}], now=TS2),
            lambda: st.collect_from_validation("taoyuan_oath", "s1", 1, "story", "The emperor smiled.", [{"word": "皇帝"}], now=TS2),
            lambda: st.collect_from_validation("taoyuan_oath", "s1", 1, "story", "The emperor smiled.", [{"word": ""}], now=TS2),
            # 整批原子：第一个合法第二个非法 -> 都不写
            lambda: st.collect_from_validation(
                "taoyuan_oath", "s1", 1, "story", "The dragon met the emperor.", [{"word": "dragon"}, {"word": "missing"}], now=TS2
            ),
        ]
        for i, fn in enumerate(bad_calls):
            try:
                fn()
                raise AssertionError(f"非法校验调用 #{i} 未被拒绝")
            except reading.ReadingDataError:
                pass
            assert p.read_bytes() == before, f"非法调用 #{i} 改写了文件"
        # 家长手工入口：必须给原句且包含该词；只接受 parent_manual
        st.add_parent_word("taoyuan_oath", "Loyalty", "His loyalty was famous.", now=TS2)
        rec = st.load()["words"]["taoyuan_oath:loyalty"]
        assert rec["source_type"] == "parent_manual" and rec["word"] == "loyalty"
        try:
            st.add_parent_word("taoyuan_oath", "honor", "He was brave.")
            raise AssertionError("家长原句不含词未被拒绝")
        except reading.ReadingDataError:
            pass
    finally:
        d.cleanup()
    return "非法 evidence/source_type/word 整批拒绝且不写文件；家长手工来源校验 sentence 必须含词"


def s2_11_failed_record_mapping_and_evidence_rules():
    failure = {
        "type": "failed_generation", "scene_id": "taoyuan_oath", "story_id": "story_fail",
        "attempt_count": 1, "attempts": [{"attempt": 1, "ok": False, "errors": [
            {"kind": "unknown_words", "text": "The emperor was brave.", "unknown_words": [
                {"word": "emperor", "sentence": "The emperor was brave."}]},
            {"kind": "question_boundary", "text": "Who is the dragon?", "unknown_words": [
                {"word": "dragon", "sentence": "Who is the dragon?"}]},
            {"kind": "option_boundary", "text": "The castle is big.", "unknown_words": [
                {"word": "castle", "sentence": "The castle is big."}]},
            {"kind": "answer_option_boundary", "text": "He is a general.", "unknown_words": [
                {"word": "general", "sentence": "He is a general."}]},
            {"kind": "grammar_flags", "text": "He go home.", "grammar_flags": [{"feature": "tense"}],
             "unknown_words": [{"word": "homes", "sentence": "He go home."}]},
            {"kind": "word_count", "text": "Too short.", "unknown_words": [{"word": "short", "sentence": "Too short."}]},
            {"kind": "structure", "text": "x", "unknown_words": [{"word": "x", "sentence": "x"}]},
            {"kind": "schema", "text": "y", "unknown_words": [{"word": "y", "sentence": "y"}]},
        ]}],
    }
    d, p, st = fresh_store()
    try:
        ids = st.collect_from_failed_record(failure, now=TS)
        words = st.load()["words"]
        assert set(words) == {
            "taoyuan_oath:emperor", "taoyuan_oath:dragon", "taoyuan_oath:castle", "taoyuan_oath:general"
        }
        assert words["taoyuan_oath:emperor"]["source_type"] == "failed_draft_story"
        assert words["taoyuan_oath:dragon"]["source_type"] == "failed_draft_question"
        assert words["taoyuan_oath:castle"]["source_type"] == "failed_draft_option"
        assert words["taoyuan_oath:general"]["source_type"] == "failed_draft_option"
        assert all(rec["story_version"] is None for rec in words.values())
        assert all(rec["story_id"] == "story_fail" for rec in words.values())
        before = p.read_bytes()
        # 缺少 sentence / sentence 不在原文 / sentence 不含 word：拒绝且不写文件
        bad_evidences = [
            [{"word": "emperor"}],
            [{"word": "emperor", "sentence": "A sentence not in text."}],
            [{"word": "emperor", "sentence": "The brother was brave."}],
        ]
        for ev in bad_evidences:
            bad = {"scene_id": "taoyuan_oath", "story_id": "story_bad",
                   "attempts": [{"errors": [{"kind": "unknown_words", "text": "The emperor was brave.", "unknown_words": ev}]}]}
            try:
                st.collect_from_failed_record(bad, now=TS2)
                raise AssertionError(f"非法失败诊断证据未被拒绝：{ev!r}")
            except reading.ReadingDataError:
                pass
            assert p.read_bytes() == before
    finally:
        d.cleanup()
    return "T13 失败诊断四类 kind 正确映射（answer_option→failed_draft_option），排除纯语法/词数/结构/Schema；证据不合法整批拒绝不写文件"


def s2_12_atomic_failure_keeps_file_on_collect_and_review():
    d, p, st = fresh_store()
    try:
        st.collect_from_validation("taoyuan_oath", "s1", 1, "story", "The emperor smiled.", [{"word": "emperor"}], now=TS)
        before = p.read_bytes()
        orig = rp.os.replace

        def boom(a, b):
            raise OSError("模拟替换失败")

        rp.os.replace = boom
        try:
            for fn in (
                lambda: st.collect_from_validation("taoyuan_oath", "s1", 2, "story", "The dragon flew.", [{"word": "dragon"}], now=TS2),
                lambda: st.review_word("taoyuan_oath:emperor", "approved_for_story", now=TS2),
            ):
                try:
                    fn()
                    raise AssertionError("替换失败未抛出")
                except OSError:
                    pass
                assert p.read_bytes() == before
                assert list(Path(d.name).glob("*.tmp")) == []
        finally:
            rp.os.replace = orig
    finally:
        d.cleanup()
    return "T11 收集/审核写盘失败：原文件字节不变、无 .tmp 残留"


def s2_13_reload_new_instance_consistent():
    d, p, st = fresh_store()
    try:
        st.collect_from_validation("taoyuan_oath", "s1", 1, "story", "The emperor smiled.", [{"word": "emperor"}], now=TS)
        st.collect_from_validation("taoyuan_oath", "s1", 2, "story", "The dragon flew.", [{"word": "dragon"}], now=TS)
        st.review_word("taoyuan_oath:emperor", "approved_for_story", now=TS2)
        st2 = rp.PendingWordStore(path=p)
        data = st2.load()
        assert data == st.load()
        assert data["words"]["taoyuan_oath:emperor"]["status"] == "approved_for_story"
        st2.review_word("taoyuan_oath:emperor", "approved_for_kb", now=TS2)
        assert st.load()["words"]["taoyuan_oath:emperor"]["status"] == "approved_for_kb"
    finally:
        d.cleanup()
    return "T16 新实例重启读取状态一致，后续审核可继续"


def s2_14_full_word_boundary_matching():
    d, p, st = fresh_store()
    try:
        st.collect_from_validation("taoyuan_oath", "s1", 1, "story", "The emperor smiled.", [{"word": "emperor"}], now=TS)
        before = p.read_bytes()
        # validation 路径：he 不得匹配 the；art 不得匹配 party
        for word, text in (("he", "The emperor smiled."), ("art", "The party began.")):
            try:
                st.collect_from_validation("taoyuan_oath", "s2", 1, "story", text, [{"word": word}], now=TS2)
                raise AssertionError(f"validation 子串误匹配未被拒绝：{word!r} in {text!r}")
            except reading.ReadingDataError:
                pass
            assert p.read_bytes() == before
        # parent_manual 路径同样严格
        for word, sentence in (("he", "The emperor smiled."), ("art", "The party began.")):
            try:
                st.add_parent_word("taoyuan_oath", word, sentence, now=TS2)
                raise AssertionError(f"parent_manual 子串误匹配未被拒绝：{word!r}")
            except reading.ReadingDataError:
                pass
            assert p.read_bytes() == before
        # 撇号形式 don't 可匹配 Don't
        st.collect_from_validation(
            "taoyuan_oath", "s2", 1, "story", "Don't worry about the test.", [{"word": "don't"}], now=TS2
        )
        rec = st.load()["words"].get("taoyuan_oath:don't")
        assert rec is not None and rec["source_sentence"] == "Don't worry about the test."
        before = p.read_bytes()
        # failed_record 路径：he 不得匹配 the；art 不得匹配 party
        bad_cases = [
            ("he", "The emperor smiled.", "failed_draft_story", "unknown_words"),
            ("art", "The party began.", "failed_draft_option", "option_boundary"),
        ]
        for word, sentence, stype, kind in bad_cases:
            rec_bad = {"scene_id": "taoyuan_oath", "story_id": "sf", "attempts": [{"errors": [
                {"kind": kind, "text": sentence, "unknown_words": [{"word": word, "sentence": sentence}]}
            ]}]}
            try:
                st.collect_from_failed_record(rec_bad, now=TS2)
                raise AssertionError(f"failed_record 子串误匹配未被拒绝：{word!r}")
            except reading.ReadingDataError:
                pass
            assert p.read_bytes() == before
        # 失败记录撇号形式可收集
        ok_rec = {"scene_id": "taoyuan_oath", "story_id": "sf", "attempts": [{"errors": [
            {"kind": "answer_option_boundary", "text": "Don't be afraid.", "unknown_words": [
                {"word": "don't", "sentence": "Don't be afraid."}]}
        ]}]}
        st.collect_from_failed_record(ok_rec, now=TS2)
        assert len(st.load()["words"]["taoyuan_oath:don't"]["sources"]) == 2
        # 合法完整单词仍正常收集
        st.collect_from_validation("taoyuan_oath", "s3", 1, "story", "A party began at noon.", [{"word": "party"}], now=TS2)
        assert "taoyuan_oath:party" in st.load()["words"]
    finally:
        d.cleanup()
    return "S2-R1 完整单词边界：he 不匹配 the、art 不匹配 party（validation/parent/failed 三路径），don't 匹配 Don't，合法词正常收集且非法整批不改文件"


TESTS = [
    ("D2-3-S2-01 首次收集完整记录", s2_01_first_collect_creates_full_record),
    ("D2-3-S2-02 同来源幂等/新来源追加", s2_02_same_source_idempotent_new_source_appended),
    ("D2-3-S2-03 多版本来源保留", s2_03_different_versions_preserved),
    ("D2-3-S2-04 不同 scene 分开", s2_04_different_scene_not_merged),
    ("D2-3-S2-05 本篇批准", s2_05_review_pending_to_story),
    ("D2-3-S2-06 两步升级且禁跳级", s2_06_two_step_to_kb_and_no_jump),
    ("D2-3-S2-07 rejected 终态", s2_07_rejected_terminal_keeps_status_but_appends_source),
    ("D2-3-S2-08 非法转换不落盘", s2_08_all_illegal_transitions_no_write),
    ("D2-3-S2-09 旧状态拒绝", s2_09_legacy_status_rejected),
    ("D2-3-S2-10 非法 evidence/来源类型整批拒绝", s2_10_validation_rejects_bad_evidence_without_write),
    ("D2-3-S2-11 失败诊断映射与证据规则", s2_11_failed_record_mapping_and_evidence_rules),
    ("D2-3-S2-12 写盘失败原文件不变", s2_12_atomic_failure_keeps_file_on_collect_and_review),
    ("D2-3-S2-13 重启读取一致", s2_13_reload_new_instance_consistent),
    ("D2-3-S2-14 完整单词边界匹配（S2-R1）", s2_14_full_word_boundary_matching),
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