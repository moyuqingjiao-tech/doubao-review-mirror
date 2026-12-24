"""D2-3 S3 实跑验收：KB 显式导出、failed_attempts 只追加/损坏保护、ReadingEngine 衔接。"""

from __future__ import annotations

import copy
import hashlib
import json
import tempfile
from pathlib import Path

import kb
import reading
import reading_engine as eng
import reading_pending as rp
from acceptance_d2_2 import GOOD, GOOD_Q, BAD_DRAGON_STORY, BAD_EMPEROR_STORY, _bad_story, _with_story

TS = "2026-12-24T08:00:00+08:00"
TS2 = "2026-12-24T09:00:00+08:00"
SCENE = "taoyuan_oath"


def _prep_approved(store, export_ready=True):
    store.collect_from_validation(SCENE, "s1", 1, "story", "The emperor smiled.", [{"word": "emperor"}], now=TS)
    store.collect_from_validation(SCENE, "s1", 1, "story", "The dragon flew.", [{"word": "dragon"}], now=TS)
    store.collect_from_validation(SCENE, "s1", 1, "story", "The teacher spoke.", [{"word": "teacher"}], now=TS)
    store.review_word(f"{SCENE}:emperor", "approved_for_story", now=TS)
    if export_ready:
        store.review_word(f"{SCENE}:emperor", "approved_for_kb", now=TS2)
    store.review_word(f"{SCENE}:dragon", "approved_for_story", now=TS)


def _expected_hash(entries):
    return hashlib.sha256(
        json.dumps(entries, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def s3_01_export_only_approved_for_kb():
    with tempfile.TemporaryDirectory() as d:
        pending = Path(d) / "reading_pending_words.json"
        export_path = Path(d) / "reading_kb_export.json"
        st = rp.PendingWordStore(path=pending)
        _prep_approved(st)
        before_pending = pending.read_bytes()
        exp = rp.export_kb_candidates(pending, export_path, exported_at=TS2)
        data = json.loads(export_path.read_text(encoding="utf-8"))
        assert data == exp
        assert data["schema_version"] == 1
        assert data["export_kind"] == "pending_kb_review" and data["not_kb_confirmed"] is True
        assert data["exported_at"] == TS2
        assert [e["pending_id"] for e in data["entries"]] == [f"{SCENE}:emperor"]
        entry = data["entries"][0]
        assert entry["word"] == "emperor" and entry["scene_id"] == SCENE
        assert entry["source_pending_status"] == "approved_for_kb"
        assert entry["source_sentence"] == "The emperor smiled."
        assert len(entry["sources"]) == 1
        assert data["export_hash"] == _expected_hash(data["entries"])
        assert pending.read_bytes() == before_pending, "导出不得改写 pending 文件/状态"
    return "T05/T06/T17 仅 approved_for_kb 进导出；pending/approved_for_story 不进；not_kb_confirmed=true、source_pending_status、export_hash 正确；pending 文件不变"


def s3_02_repeat_export_idempotent_and_sorting():
    with tempfile.TemporaryDirectory() as d:
        pending = Path(d) / "pending.json"
        st = rp.PendingWordStore(path=pending)
        st.collect_from_validation(SCENE, "s1", 1, "story", "The castle is big.", [{"word": "castle"}], now=TS)
        st.collect_from_validation(SCENE, "s1", 1, "story", "The emperor smiled.", [{"word": "emperor"}], now=TS)
        for w in ("castle", "emperor"):
            st.review_word(f"{SCENE}:{w}", "approved_for_story", now=TS)
            st.review_word(f"{SCENE}:{w}", "approved_for_kb", now=TS)
        before_pending = pending.read_bytes()
        e1 = rp.export_kb_candidates(pending, exported_at=TS)
        e2 = rp.export_kb_candidates(pending, exported_at=TS2)
        assert [e["pending_id"] for e in e1["entries"]] == sorted(e["pending_id"] for e in e1["entries"])
        assert [e["word"] for e in e1["entries"]] == ["castle", "emperor"]
        assert e1["entries"] == e2["entries"]
        assert e1["export_hash"] == e2["export_hash"]
        assert pending.read_bytes() == before_pending
        # 可选 kb_fingerprint 写入但不影响 hash
        e3 = rp.export_kb_candidates(pending, exported_at=TS2, kb_fingerprint="sha256:abc")
        assert e3["kb_fingerprint"] == "sha256:abc" and e3["export_hash"] == e1["export_hash"]
    return "T12 重复导出 entries/hash 确定且不重复；按 pending_id 升序；不改 pending；kb_fingerprint 非阻断且不影响 hash"


def s3_03_revoke_and_reexport_updates_hash():
    with tempfile.TemporaryDirectory() as d:
        pending = Path(d) / "pending.json"
        export_path = Path(d) / "reading_kb_export.json"
        st = rp.PendingWordStore(path=pending)
        _prep_approved(st)
        e1 = rp.export_kb_candidates(pending, export_path, exported_at=TS2)
        assert len(e1["entries"]) == 1
        st.review_word(f"{SCENE}:emperor", "rejected", note="撤销导出", now=TS2)
        e2 = rp.export_kb_candidates(pending, export_path, exported_at=TS2)
        assert e2["entries"] == []
        assert e2["export_hash"] != e1["export_hash"]
        assert e2["export_hash"] == _expected_hash([])
        # approved_for_kb 撤销只能转 rejected、不能降级到 approved_for_story
        assert st.load()["words"][f"{SCENE}:emperor"]["status"] == "rejected"
    return "T12 approved_for_kb → rejected 撤销后再次导出剔除该条并更新 export_hash"


def s3_04_export_atomic_failure_keeps_old_file():
    with tempfile.TemporaryDirectory() as d:
        pending = Path(d) / "pending.json"
        export_path = Path(d) / "reading_kb_export.json"
        st = rp.PendingWordStore(path=pending)
        _prep_approved(st)
        rp.export_kb_candidates(pending, export_path, exported_at=TS2)
        old_bytes = export_path.read_bytes()
        st.review_word(f"{SCENE}:emperor", "rejected", now=TS2)
        orig = rp.os.replace

        def boom(a, b):
            raise OSError("模拟导出替换失败")

        rp.os.replace = boom
        try:
            try:
                rp.export_kb_candidates(pending, export_path, exported_at=TS2)
                raise AssertionError("导出替换失败未抛出")
            except OSError:
                pass
        finally:
            rp.os.replace = orig
        assert export_path.read_bytes() == old_bytes
        assert list(Path(d).glob("*.tmp")) == []
    return "T11 导出写失败：旧导出文件字节不变、无 .tmp 残留"


def s3_05_failed_read_legacy_and_append():
    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / "failed_attempts.jsonl"
        assert rp.read_failed_attempts(p) == []
        legacy = {"type": "failed_generation", "scene_id": SCENE, "story_id": "old",
                  "attempt_count": 1, "failure_reasons": ["x"], "attempts": [{"attempt": 0, "ok": False, "errors": []}],
                  "created_at": TS}
        p.write_text(json.dumps(legacy, ensure_ascii=False) + "\n", encoding="utf-8")
        recs = rp.read_failed_attempts(p)
        assert recs == [legacy]
        old_bytes = p.read_bytes()
        new_rec = {"type": "failed_generation", "failure_id": "fid-1", "scene_id": SCENE, "story_id": "new",
                   "attempt_count": 1, "failure_reasons": ["y"], "attempts": [{"attempt": 0, "ok": False, "errors": []}],
                   "created_at": TS2}
        rp.append_failed_attempt(p, new_rec)
        after = p.read_bytes()
        assert after.startswith(old_bytes), "追加不得改写历史字节"
        assert after[len(old_bytes):] == (json.dumps(new_rec, ensure_ascii=False) + "\n").encode("utf-8")
        recs2 = rp.read_failed_attempts(p)
        assert len(recs2) == 2 and recs2[1]["failure_id"] == "fid-1"
        # 新写入缺 failure_id 拒绝且不改文件
        before = p.read_bytes()
        try:
            rp.append_failed_attempt(p, legacy)
            raise AssertionError("缺 failure_id 的新记录未被拒绝")
        except reading.ReadingDataError:
            pass
        assert p.read_bytes() == before
    return "兼容读取 D2-2 旧行（无 failure_id）；新追加单条带 failure_id、保留旧字节前缀；缺 failure_id 拒绝不改文件"


def s3_06_corrupt_log_rejected_and_copy_tool():
    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / "failed_attempts.jsonl"
        p.write_text('{"type":"failed_generation","attempts":[]}\n{broken line\n', encoding="utf-8")
        corrupt_bytes = p.read_bytes()
        try:
            rp.read_failed_attempts(p)
            raise AssertionError("损坏日志未被拒绝")
        except reading.ReadingDataError as exc:
            assert "第2行" in str(exc)
        # 追加同样拒绝且不改原文件
        rec = {"type": "failed_generation", "failure_id": "fid-2", "attempts": []}
        try:
            rp.append_failed_attempt(p, rec)
            raise AssertionError("损坏日志上的追加未被拒绝")
        except reading.ReadingDataError as exc:
            assert "第2行" in str(exc)
        assert p.read_bytes() == corrupt_bytes
        # 显式复制隔离：复制字节一致、原文件不动
        dest = rp.copy_corrupt_failed_attempts(p)
        assert dest.name == "failed_attempts.corrupt.jsonl"
        assert dest.read_bytes() == corrupt_bytes
        assert p.read_bytes() == corrupt_bytes
        # 各类损坏：空行、顶层非对象、缺 type/attempts
        for bad_line in ("\n", "[]\n", '{"type":"x"}\n', '{"attempts":[]}\n'):
            q = Path(d) / "bad.jsonl"
            q.write_text(bad_line, encoding="utf-8")
            try:
                rp.read_failed_attempts(q)
                raise AssertionError(f"损坏行未被拒绝：{bad_line!r}")
            except reading.ReadingDataError as exc:
                assert "第1行" in str(exc)
    return "T10/T17 损坏行带行号报错，读取/追加/复制均不改写原文件；显式复制到 failed_attempts.corrupt.jsonl 字节一致"


def s3_07_engine_three_failures_with_pending_store():
    with tempfile.TemporaryDirectory() as d:
        bad_monster = _with_story(_bad_story("The three men are good friends.", "The monster is a good friend of the three men."))
        llm = eng.FakeLLM([_with_story(BAD_EMPEROR_STORY), _with_story(BAD_DRAGON_STORY), bad_monster])
        engine = eng.ReadingEngine(kb.KnowledgeBase.from_seed(), reading.load_scene_glossary(), d, llm)
        store = rp.PendingWordStore(path=Path(d) / "reading_pending_words.json")
        res = engine.generate_story(SCENE, story_id="story_fail", pending_store=store)
        assert res["ok"] is False and res["published"] is False and res["attempts"] == 3
        assert not (Path(d) / "reading_stories.json").exists() or json.loads(
            (Path(d) / "reading_stories.json").read_text(encoding="utf-8")
        )["stories"] == {}
        logs = rp.read_failed_attempts(Path(d) / "failed_attempts.jsonl")
        assert len(logs) == 1
        rec = logs[0]
        assert rec["type"] == "failed_generation" and rec.get("failure_id")
        assert rec["attempt_count"] == 3 and rec["story_id"] == "story_fail"
        assert len(rec["attempts"]) == 3
        words = store.load()["words"]
        assert set(words) == {f"{SCENE}:emperor", f"{SCENE}:dragon", f"{SCENE}:monster"}
        for w in words.values():
            assert w["status"] == "pending" and w["source_type"] == "failed_draft_story"
            assert w["story_version"] is None and w["story_id"] == "story_fail"
            assert len(w["sources"]) == 1
    return "T13 三轮失败：故事库空、失败日志 1 条带 failure_id；传入 pending_store 只收程序发现的超纲词且 story_version=null"


def s3_08_engine_success_does_not_write_pending():
    with tempfile.TemporaryDirectory() as d:
        llm = eng.FakeLLM([GOOD])
        engine = eng.ReadingEngine(kb.KnowledgeBase.from_seed(), reading.load_scene_glossary(), d, llm)
        pending_path = Path(d) / "reading_pending_words.json"
        store = rp.PendingWordStore(path=pending_path)
        res = engine.generate_story(SCENE, story_id="story_ok", pending_store=store)
        assert res["ok"] and res["published"]
        assert not pending_path.exists(), "成功发布路径不应创建/写入 pending 文件"
        assert not (Path(d) / "failed_attempts.jsonl").exists()
        assert list(json.loads((Path(d) / "reading_stories.json").read_text(encoding="utf-8"))["stories"]) == ["story_ok#v1"]
    return "T14 成功发布：不写 pending、不写失败日志；reading_stories.json 正常发布 story_ok#v1"


def s3_09_engine_corrupt_log_blocks_failure_append():
    with tempfile.TemporaryDirectory() as d:
        bad_log = Path(d) / "failed_attempts.jsonl"
        bad_log.write_text("{corrupt\n", encoding="utf-8")
        before = bad_log.read_bytes()
        llm = eng.FakeLLM([_with_story(BAD_EMPEROR_STORY)] * 3)
        engine = eng.ReadingEngine(kb.KnowledgeBase.from_seed(), reading.load_scene_glossary(), d, llm)
        try:
            engine.generate_story(SCENE, story_id="story_fail")
            raise AssertionError("损坏失败日志未被拒绝")
        except reading.ReadingDataError as exc:
            assert "第1行" in str(exc)
        assert bad_log.read_bytes() == before, "损坏日志被改写"
        assert not (Path(d) / "reading_stories.json").exists()
    return "T10/T17 失败日志损坏时引擎失败路径拒绝追加，原损坏文件字节不变，故事库不产生"


def s3_10_append_handles_missing_trailing_newline():
    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / "failed_attempts.jsonl"
        old = {"type": "failed_generation", "failure_id": "old-1", "attempts": [], "created_at": TS}
        old_text = json.dumps(old, ensure_ascii=False)  # 故意不带末尾换行
        p.write_text(old_text, encoding="utf-8")
        old_bytes = p.read_bytes()
        assert not old_bytes.endswith(b"\n")
        new = {"type": "failed_generation", "failure_id": "new-1", "attempts": [], "created_at": TS2}
        rp.append_failed_attempt(p, new)
        after = p.read_bytes()
        expected_suffix = ("\n" + json.dumps(new, ensure_ascii=False) + "\n").encode("utf-8")
        assert after == old_bytes + expected_suffix, "旧字节前缀必须完整保留且只补一个换行分隔符"
        recs = rp.read_failed_attempts(p)
        assert [r["failure_id"] for r in recs] == ["old-1", "new-1"]
        # 空文件：直接写单条，不额外加空行
        q = Path(d) / "empty.jsonl"
        q.write_bytes(b"")
        rp.append_failed_attempt(q, new)
        assert q.read_bytes() == (json.dumps(new, ensure_ascii=False) + "\n").encode("utf-8")
        assert len(rp.read_failed_attempts(q)) == 1
        # 已有末尾换行：不额外加空行
        before = q.read_bytes()
        third = {"type": "failed_generation", "failure_id": "third", "attempts": []}
        rp.append_failed_attempt(q, third)
        assert q.read_bytes() == before + (json.dumps(third, ensure_ascii=False) + "\n").encode("utf-8")
        assert [r["failure_id"] for r in rp.read_failed_attempts(q)] == ["new-1", "third"]
    return "S3-R1 旧日志末尾无换行时先补一个分隔符再追加，旧字节前缀完整保留；空文件/已有换行不多加空行；追加后可正常读取"


def s3_11_pure_grammar_errors_ignored_and_mixed_collected():
    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / "reading_pending_words.json"
        st = rp.PendingWordStore(path=p)
        # 先放一条已有记录用于验证纯语法错误完全不写文件
        st.collect_from_validation(SCENE, "s1", 1, "story", "The emperor smiled.", [{"word": "emperor"}], now=TS)
        before = p.read_bytes()
        pure_grammar = {
            "scene_id": SCENE, "story_id": "sf", "attempts": [{"attempt": 0, "ok": False, "errors": [
                {"kind": "question_boundary", "location": "question_1_question", "text": "Where is he?",
                 "grammar_flags": [{"feature": "tense", "label": "时态", "evidence": ["Where is he?"]}]},
                {"kind": "option_boundary", "location": "question_1_option_1", "text": "He go home.",
                 "grammar_flags": [{"feature": "tense", "label": "时态", "evidence": ["He go home."]}]},
                {"kind": "answer_option_boundary", "location": "question_1_correct_option", "text": "She go home.",
                 "grammar_flags": [{"feature": "tense", "label": "时态", "evidence": ["She go home."]}]},
                {"kind": "grammar_flags", "location": "story", "text": "He go home.",
                 "grammar_flags": [{"feature": "tense", "label": "时态", "evidence": ["He go home."]}]},
            ]}],
        }
        assert st.collect_from_failed_record(pure_grammar, now=TS2) == []
        assert p.read_bytes() == before, "纯语法错误不应报错也不应改写 pending 文件"
        # 混合：同一错误既有 grammar_flags 又有合法 unknown_words -> 只收未知词，不收语法标记
        mixed = {
            "scene_id": SCENE, "story_id": "sf", "attempts": [{"attempt": 0, "ok": False, "errors": [
                {"kind": "question_boundary", "text": "Where is the dragon?", "grammar_flags": [{"feature": "tense"}],
                 "unknown_words": [{"word": "dragon", "sentence": "Where is the dragon?"}]},
                {"kind": "option_boundary", "text": "The castle is big.", "grammar_flags": [{"feature": "tense"}],
                 "unknown_words": [{"word": "castle", "sentence": "The castle is big."}]},
                {"kind": "answer_option_boundary", "text": "He is a general.", "grammar_flags": [{"feature": "tense"}],
                 "unknown_words": [{"word": "general", "sentence": "He is a general."}]},
            ]}],
        }
        st.collect_from_failed_record(mixed, now=TS2)
        words = st.load()["words"]
        assert set(words) == {f"{SCENE}:emperor", f"{SCENE}:dragon", f"{SCENE}:castle", f"{SCENE}:general"}
        assert words[f"{SCENE}:dragon"]["source_type"] == "failed_draft_question"
        assert words[f"{SCENE}:castle"]["source_type"] == "failed_draft_option"
        assert words[f"{SCENE}:general"]["source_type"] == "failed_draft_option"
        # 格式错误的 unknown_words 条目仍抛错且文件字节不变
        before2 = p.read_bytes()
        malformed = {"scene_id": SCENE, "story_id": "sf", "attempts": [{"errors": [
            {"kind": "option_boundary", "text": "The castle is big.", "unknown_words": [{"word": "castle"}]}
        ]}]}
        try:
            st.collect_from_failed_record(malformed, now=TS2)
            raise AssertionError("格式错误的 unknown_words 条目未被拒绝")
        except reading.ReadingDataError:
            pass
        assert p.read_bytes() == before2
    return "S3-R2 题干/普通选项/正确答案选项纯 grammar_flags 错误忽略不报错不改文件；混合错误只收有效 unknown_words；坏条目仍整批拒绝不落盘"


TESTS = [
    ("D2-3-S3-01 导出筛选/字段/hash", s3_01_export_only_approved_for_kb),
    ("D2-3-S3-02 重复导出幂等与排序", s3_02_repeat_export_idempotent_and_sorting),
    ("D2-3-S3-03 撤销后重导更新hash", s3_03_revoke_and_reexport_updates_hash),
    ("D2-3-S3-04 导出失败原文件不变", s3_04_export_atomic_failure_keeps_old_file),
    ("D2-3-S3-05 失败日志旧行兼容与只追加", s3_05_failed_read_legacy_and_append),
    ("D2-3-S3-06 损坏日志拒绝与显式复制", s3_06_corrupt_log_rejected_and_copy_tool),
    ("D2-3-S3-07 引擎三轮失败与pending收集", s3_07_engine_three_failures_with_pending_store),
    ("D2-3-S3-08 成功发布不写pending", s3_08_engine_success_does_not_write_pending),
    ("D2-3-S3-09 损坏日志阻断引擎失败追加", s3_09_engine_corrupt_log_blocks_failure_append),
    ("D2-3-S3-10 JSONL追加补齐分隔符（S3-R1）", s3_10_append_handles_missing_trailing_newline),
    ("D2-3-S3-11 纯语法错误忽略与混合错误（S3-R2）", s3_11_pure_grammar_errors_ignored_and_mixed_collected),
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