"""D2-3 S1 实跑验收：pending 基础加载、完整记录校验与原子保存。"""

from __future__ import annotations

import copy
import json
import tempfile
from pathlib import Path

import reading
import reading_pending as rp

TS = "2026-12-24T08:00:00+08:00"


def full_record(word="emperor", scene_id="taoyuan_oath", status="pending"):
    src = {
        "story_id": "story_test",
        "story_version": 1,
        "source_type": "failed_draft_story",
        "source_sentence": "The emperor is here.",
        "seen_at": TS,
    }
    return {
        "pending_id": f"{scene_id}:{word}",
        "word": word,
        "scene_id": scene_id,
        "sources": [src],
        "story_id": src["story_id"],
        "story_version": src["story_version"],
        "source_sentence": src["source_sentence"],
        "source_type": src["source_type"],
        "status": status,
        "first_seen_at": TS,
        "updated_at": TS,
        "review_note": "",
    }


def data_with(*records: dict) -> dict:
    return {"schema_version": 1, "words": {r["pending_id"]: r for r in records}}


def s1_1_missing_file_returns_skeleton_without_creating():
    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / "reading_pending_words.json"
        st = rp.PendingWordStore(path=p)
        assert st.load() == {"schema_version": 1, "words": {}}
        assert not p.exists()
    return "文件不存在时 load 返回空骨架，不创建/不覆盖文件"


def s1_2_save_and_reload_roundtrip():
    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / "reading_pending_words.json"
        st = rp.PendingWordStore(path=p)
        data = data_with(full_record())
        st.save(data)
        assert p.exists()
        raw = json.loads(p.read_text(encoding="utf-8"))
        assert raw == data
        st2 = rp.PendingWordStore(path=p)
        assert st2.load() == data
        # 返回的是副本，改动不污染磁盘
        loaded = st2.load(); loaded["words"].clear()
        assert st2.load() == data
    return "完整记录 save→文件 JSON→新实例 load 完全一致；load 返回副本"


def s1_3_strict_vs_legacy_validator():
    old_minimal = {
        "word": "emperor", "scene_id": "taoyuan_oath",
        "source_sentence": "The emperor is here.", "status": "pending",
        "first_seen_at": TS,
    }
    # D2-1 既有校验保持兼容（不破坏冻结测试）
    reading.validate_pending_word_record(old_minimal)
    # D2-3 store 严格校验拒绝缺少新字段的旧最小记录
    try:
        reading.validate_pending_record(old_minimal)
        raise AssertionError("严格校验未拒绝旧最小记录")
    except reading.ReadingDataError:
        pass
    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / "reading_pending_words.json"
        p.write_text(json.dumps({"schema_version": 1, "words": {"taoyuan_oath:emperor": old_minimal}}), encoding="utf-8")
        st = rp.PendingWordStore(path=p)
        try:
            st.load()
            raise AssertionError("store.load 未拒绝旧最小记录")
        except reading.ReadingDataError:
            pass
    return "D2-1 validate_pending_word_record 仍兼容；D2-3 store 严格校验拒绝缺 sources 等新字段的旧记录"


def s1_4_corrupted_json_rejected_and_unchanged():
    cases = {
        "invalid_json": '{"schema_version": 1, "words": {',
        "not_object": '[]',
        "bad_schema": '{"schema_version": 2, "words": {}}',
        "schema_true": '{"schema_version": true, "words": {}}',
        "schema_false": '{"schema_version": false, "words": {}}',
        "words_not_dict": '{"schema_version": 1, "words": []}',
        "truncated": '{"schema_version": 1, "words": {"a:b": {}}}',
    }
    with tempfile.TemporaryDirectory() as d:
        for name, content in cases.items():
            p = Path(d) / f"{name}.json"
            p.write_text(content, encoding="utf-8")
            before = p.read_bytes()
            st = rp.PendingWordStore(path=p)
            try:
                st.load()
                raise AssertionError(f"{name} 未被拒绝")
            except reading.ReadingDataError:
                pass
            assert p.read_bytes() == before, f"{name} 损坏文件被改写"
    return "非法 JSON/截断/顶层非对象/schema 错误/words 非对象：全部抛 ReadingDataError 且原文件字节不变"


def s1_5_atomic_replace_failure_keeps_original_and_no_tmp_left():
    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / "reading_pending_words.json"
        st = rp.PendingWordStore(path=p)
        st.save(data_with(full_record()))
        original_bytes = p.read_bytes()
        new_data = data_with(full_record(word="dragon"))
        orig_replace = rp.os.replace

        def boom(src, dst):
            raise OSError("模拟替换失败")

        rp.os.replace = boom
        try:
            try:
                st.save(new_data)
                raise AssertionError("替换失败未抛出")
            except OSError:
                pass
        finally:
            rp.os.replace = orig_replace
        assert p.read_bytes() == original_bytes, "失败后原文件被修改"
        leftovers = list(Path(d).glob("*.tmp"))
        assert leftovers == [], f"失败后残留临时文件：{leftovers}"
        assert st.load()["words"].keys() == {"taoyuan_oath:emperor"}
    return "os.replace 失败：原 pending 文件字节不变、无 .tmp 残留、加载仍为旧数据"


def s1_6_invalid_save_does_not_touch_existing_file():
    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / "reading_pending_words.json"
        st = rp.PendingWordStore(path=p)
        st.save(data_with(full_record()))
        before = p.read_bytes()
        bad = data_with(full_record())
        bad["words"]["taoyuan_oath:emperor"]["status"] = "approved"  # 旧非法状态
        try:
            st.save(bad)
            raise AssertionError("非法状态未被保存前校验拒绝")
        except reading.ReadingDataError:
            pass
        assert p.read_bytes() == before
    return "非法数据在写入前被拒绝，既有文件字节不变"


def s1_7_field_invariants():
    base = full_record()
    bads = []
    b = copy.deepcopy(base); b["word"] = "Emperor"; bads.append(b)  # 未规范化
    b = copy.deepcopy(base); b["word"] = "emperor fish"; bads.append(b)
    b = copy.deepcopy(base); b["pending_id"] = "taoyuan_oath:dragon"; bads.append(b)
    b = copy.deepcopy(base); b["sources"] = []; bads.append(b)
    b = copy.deepcopy(base); b["sources"][0]["source_type"] = "llm_new_words"; bads.append(b)
    b = copy.deepcopy(base); b["sources"][0]["source_sentence"] = "   "; bads.append(b)
    b = copy.deepcopy(base); b["story_version"] = None; bads.append(b)  # 与 sources[0] 不一致
    b = copy.deepcopy(base); b["updated_at"] = ""; bads.append(b)
    b = copy.deepcopy(base); b["review_note"] = 123; bads.append(b)
    for i, b in enumerate(bads):
        try:
            reading.validate_pending_record(b)
            raise AssertionError(f"bad record #{i} 未被拒绝")
        except reading.ReadingDataError:
            pass
    # 正确记录/多来源记录通过
    ok = full_record()
    src2 = {
        "story_id": "story_test",
        "story_version": 2,
        "source_type": "story",
        "source_sentence": "The emperor is a good friend.",
        "seen_at": "2026-12-25T08:00:00+08:00",
    }
    ok["sources"].append(src2)
    reading.validate_pending_record(ok)
    return "word 规范化/pending_id 匹配/sources 非空/source_type/时间/备注等不变量生效"


def s1_8_store_key_must_match_pending_id():
    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / "reading_pending_words.json"
        rec = full_record()
        p.write_text(json.dumps({"schema_version": 1, "words": {"wrong_key": rec}}), encoding="utf-8")
        try:
            rp.PendingWordStore(path=p).load()
            raise AssertionError("key 与 pending_id 不一致未被拒绝")
        except reading.ReadingDataError:
            pass
    return "words 字典键与记录 pending_id 不一致时明确拒绝"


def s1_9_iso_time_and_source_type_types():
    # 合法带时区 ISO8601
    for ts in ("2026-12-24T08:00:00+08:00", "2026-12-24T00:00:00Z", "2026-12-24T08:00:00.123456+08:00"):
        ok = full_record(); ok["first_seen_at"] = ts; ok["updated_at"] = ts; ok["sources"][0]["seen_at"] = ts
        reading.validate_pending_record(ok)
    # 非法时间：普通字符串、无效日期、无效时间、无时区
    for field, bad_value in (
        ("seen_at", "tomorrow"),
        ("seen_at", "2026-99-99"),
        ("seen_at", "not-a-date"),
        ("seen_at", "2026-12-24T08:00:00"),  # 无时区
        ("first_seen_at", "2026-02-30T10:00:00+08:00"),
        ("updated_at", "2026-12-24T25:00:00+08:00"),
    ):
        rec = full_record()
        if field == "seen_at":
            rec["sources"][0]["seen_at"] = bad_value
        else:
            rec[field] = bad_value
        try:
            reading.validate_pending_record(rec)
            raise AssertionError(f"非法时间 {field}={bad_value!r} 未被拒绝")
        except reading.ReadingDataError:
            pass
    # source_type 非字符串类型统一抛 ReadingDataError（不是 TypeError）
    for bad_type in ([], {}, 123, True, None):
        rec = full_record()
        rec["sources"][0]["source_type"] = bad_type
        try:
            reading.validate_pending_record(rec)
            raise AssertionError(f"非法 source_type {bad_type!r} 未被拒绝")
        except reading.ReadingDataError:
            pass
    return "ISO8601 真解析且要求时区；source_type 为 list/dict/int/bool/None 均抛 ReadingDataError"


TESTS = [
    ("D2-3-S1-1 缺失文件返回空骨架不建文件", s1_1_missing_file_returns_skeleton_without_creating),
    ("D2-3-S1-2 保存与重载往返一致", s1_2_save_and_reload_roundtrip),
    ("D2-3-S1-3 严格校验兼容旧校验器", s1_3_strict_vs_legacy_validator),
    ("D2-3-S1-4 损坏文件拒绝且原样保留", s1_4_corrupted_json_rejected_and_unchanged),
    ("D2-3-S1-5 替换失败原文件不变无临时残留", s1_5_atomic_replace_failure_keeps_original_and_no_tmp_left),
    ("D2-3-S1-6 非法保存不触碰既有文件", s1_6_invalid_save_does_not_touch_existing_file),
    ("D2-3-S1-7 完整记录字段不变量", s1_7_field_invariants),
    ("D2-3-S1-8 字典键必须等于pending_id", s1_8_store_key_must_match_pending_id),
    ("D2-3-S1-9 ISO时间与source_type类型校验", s1_9_iso_time_and_source_type_types),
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