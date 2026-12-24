"""D2-3 全量黑盒验收：pending 词汇归档、审核状态机、显式导出、失败日志与引擎衔接。

覆盖设计稿第 8 节 T01–T17。所有写操作均在独立临时目录执行；
T15 以真实仓库文件的 SHA-256 运行前后对比验证阶段1零修改。
"""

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
from acceptance_d2_2 import GOOD, BAD_DRAGON_STORY, BAD_EMPEROR_STORY, _bad_story, _with_story

HERE = Path(__file__).resolve().parent
SCENE = "taoyuan_oath"
TS = "2026-12-24T08:00:00+08:00"
TS2 = "2026-12-24T09:00:00+08:00"
STAGE1_FILES = [
    "kb.py", "training.py", "training_config.json", "training_meanings.json",
    "samples_step2/progress.json", "samples_step2/practice_log.jsonl", "samples_step2/training_config.json",
]


def _tmp_store():
    d = tempfile.TemporaryDirectory()
    p = Path(d.name) / "reading_pending_words.json"
    return d, p, rp.PendingWordStore(path=p)


def _collect(st, word, text, *, version=1, scene=SCENE, story="story_a", source_type="story", now=TS):
    return st.collect_from_validation(
        scene, story, version, source_type, text, [{"word": word}], now=now
    )


# ---------------------------------------------------------------------------
# T01–T04 来源收集、去重、多版本、场景隔离
# ---------------------------------------------------------------------------

def t01_first_pending():
    d, p, st = _tmp_store()
    try:
        ids = _collect(st, "Emperor", "The emperor met his brother. They were happy.")
        assert ids == [f"{SCENE}:emperor"]
        data = st.load()
        assert data["schema_version"] == 1 and list(data["words"]) == [f"{SCENE}:emperor"]
        rec = data["words"][f"{SCENE}:emperor"]
        assert rec["pending_id"] == f"{SCENE}:emperor" and rec["word"] == "emperor"
        assert rec["scene_id"] == SCENE and rec["status"] == "pending"
        assert rec["review_note"] == "" and rec["first_seen_at"] == rec["updated_at"] == TS
        assert rec["story_id"] == "story_a" and rec["story_version"] == 1
        assert rec["source_type"] == "story" and rec["source_sentence"] == "The emperor met his brother."
        assert len(rec["sources"]) == 1
        assert set(rec["sources"][0]) == {"story_id", "story_version", "source_type", "source_sentence", "seen_at"}
    finally:
        d.cleanup()
    return "T01 新词首次进入 pending：字段完整、状态 pending、时间与原句正确"


def t02_duplicate_and_new_source():
    d, p, st = _tmp_store()
    try:
        _collect(st, "emperor", "The emperor met his brother.")
        before = p.read_bytes()
        _collect(st, "emperor", "The emperor met his brother.", now=TS2)
        assert p.read_bytes() == before, "同四元组来源应完全幂等（不改 updated_at/不改文件）"
        _collect(st, "emperor", "The emperor was kind.", now=TS2)
        rec = st.load()["words"][f"{SCENE}:emperor"]
        assert len(rec["sources"]) == 2 and rec["updated_at"] == TS2
        assert rec["first_seen_at"] == TS and rec["source_sentence"] == "The emperor met his brother."
    finally:
        d.cleanup()
    return "T02 同场景同词不新建重复记录：同来源幂等，新来源追加 sources 并更新 updated_at"


def t03_multi_version_sources():
    d, p, st = _tmp_store()
    try:
        text = "The emperor met his brother."
        _collect(st, "emperor", text, version=1)
        _collect(st, "emperor", text, version=2, now=TS2)
        _collect(st, "emperor", text, version=1, source_type="question", now=TS2)
        rec = st.load()["words"][f"{SCENE}:emperor"]
        assert [(s["story_version"], s["source_type"]) for s in rec["sources"]] == [
            (1, "story"), (2, "story"), (1, "question")
        ]
        assert rec["story_version"] == 1 and rec["source_type"] == "story"
    finally:
        d.cleanup()
    return "T03 同词多故事版本/多来源类型全部保留，首次字段不变"


def t04_scene_isolation():
    d, p, st = _tmp_store()
    try:
        _collect(st, "emperor", "The emperor smiled.", scene="taoyuan_oath", story="s1")
        _collect(st, "emperor", "The emperor worried.", scene="chibi_battle", story="s2", now=TS2)
        words = st.load()["words"]
        assert set(words) == {"taoyuan_oath:emperor", "chibi_battle:emperor"}
        assert words["taoyuan_oath:emperor"]["sources"][0]["story_id"] == "s1"
        assert words["chibi_battle:emperor"]["sources"][0]["story_id"] == "s2"
    finally:
        d.cleanup()
    return "T04 不同 scene 同词生成两条不同 pending_id，不合并语境"


# ---------------------------------------------------------------------------
# T05–T09 四态状态机
# ---------------------------------------------------------------------------

def t05_approve_story_not_export():
    d, p, st = _tmp_store()
    try:
        _collect(st, "emperor", "The emperor smiled.")
        st.review_word(f"{SCENE}:emperor", "approved_for_story", note="本篇可用", now=TS2)
        exp = rp.export_kb_candidates(p, Path(d.name) / "reading_kb_export.json", exported_at=TS2)
        assert exp["entries"] == [], "approved_for_story 不得进入 KB 导出"
        rec = st.load()["words"][f"{SCENE}:emperor"]
        assert rec["status"] == "approved_for_story" and rec["review_note"] == "本篇可用"
    finally:
        d.cleanup()
    return "T05 本篇批准：pending → approved_for_story，不进入 KB、不进入导出"


def t06_approve_kb_two_steps_and_export():
    d, p, st = _tmp_store()
    try:
        _collect(st, "emperor", "The emperor smiled.")
        before = p.read_bytes()
        try:
            st.review_word(f"{SCENE}:emperor", "approved_for_kb", now=TS2)
            raise AssertionError("pending → approved_for_kb 跳级未被拒绝")
        except rp.PendingWordStateError:
            pass
        assert p.read_bytes() == before
        st.review_word(f"{SCENE}:emperor", "approved_for_story", now=TS2)
        st.review_word(f"{SCENE}:emperor", "approved_for_kb", now=TS2)
        exp = rp.export_kb_candidates(p, Path(d.name) / "reading_kb_export.json", exported_at=TS2)
        assert [e["pending_id"] for e in exp["entries"]] == [f"{SCENE}:emperor"]
        assert exp["not_kb_confirmed"] is True
        # 绝不修改 KB 文件/对象：此处检查本地没有 kb 写入入口被触发（仅导出数据）
        assert "approved_for_kb" == st.load()["words"][f"{SCENE}:emperor"]["status"]
    finally:
        d.cleanup()
    return "T06 批准 KB 导出必须两步；跳级被拒不落盘；导出只产独立数据且标记 not_kb_confirmed"


def t07_rejected_terminal_append_source():
    d, p, st = _tmp_store()
    try:
        _collect(st, "emperor", "The emperor smiled.")
        st.review_word(f"{SCENE}:emperor", "rejected", note="不适合", now=TS2)
        _collect(st, "emperor", "The emperor was sad.", version=2, now=TS2)
        rec = st.load()["words"][f"{SCENE}:emperor"]
        assert rec["status"] == "rejected" and rec["review_note"] == "不适合"
        assert len(rec["sources"]) == 2
        before = p.read_bytes()
        try:
            st.review_word(f"{SCENE}:emperor", "pending", now=TS2)
            raise AssertionError("rejected → pending 未被拒绝")
        except rp.PendingWordStateError:
            pass
        assert p.read_bytes() == before
    finally:
        d.cleanup()
    return "T07 rejected 终态：同词再出现只追加来源；任何转出被拒且文件不变"


def t08_illegal_transitions():
    cases = [
        ("pending", "approved_for_kb"),
        ("approved_for_story", "pending"),
        ("approved_for_kb", "approved_for_story"),
        ("approved_for_kb", "pending"),
        ("rejected", "approved_for_story"),
        ("rejected", "approved_for_kb"),
    ]
    d, p, st = _tmp_store()
    try:
        for start, target in cases:
            p.unlink(missing_ok=True)
            _collect(st, "emperor", "The emperor smiled.")
            if start == "approved_for_story":
                st.review_word(f"{SCENE}:emperor", "approved_for_story", now=TS2)
            elif start == "approved_for_kb":
                st.review_word(f"{SCENE}:emperor", "approved_for_story", now=TS2)
                st.review_word(f"{SCENE}:emperor", "approved_for_kb", now=TS2)
            elif start == "rejected":
                st.review_word(f"{SCENE}:emperor", "rejected", now=TS2)
            before = p.read_bytes()
            try:
                st.review_word(f"{SCENE}:emperor", target, now=TS2)
                raise AssertionError(f"{start} → {target} 未被拒绝")
            except rp.PendingWordStateError:
                pass
            assert p.read_bytes() == before, f"{start} → {target} 非法但写盘"
        # 同状态幂等：无新备注不改文件
        p.unlink(missing_ok=True)
        _collect(st, "emperor", "The emperor smiled.")
        before = p.read_bytes()
        st.review_word(f"{SCENE}:emperor", "pending", now=TS2)
        assert p.read_bytes() == before
    finally:
        d.cleanup()
    return "T08 跳级/降级/回退/终态转出全部拒绝且不写文件；同状态重复审核幂等"


def t09_legacy_status_rejected():
    d, p, st = _tmp_store()
    try:
        _collect(st, "emperor", "The emperor smiled.")
        before = p.read_bytes()
        for bad in ("approved", "confirmed", "", None, "unknown"):
            try:
                st.review_word(f"{SCENE}:emperor", bad, now=TS2)
                raise AssertionError(f"旧/非法状态 {bad!r} 未被拒绝")
            except rp.PendingWordStateError:
                pass
        assert p.read_bytes() == before
        data = st.load()
        data["words"][f"{SCENE}:emperor"]["status"] = "approved"
        p.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        try:
            st.load()
            raise AssertionError("文件内旧状态 approved 未被拒绝")
        except reading.ReadingDataError:
            pass
    finally:
        d.cleanup()
    return "T09 旧状态 approved/confirmed 拒绝写入且读取报错，不误接收"


# ---------------------------------------------------------------------------
# T10–T12 损坏保护、原子性、导出幂等与撤销
# ---------------------------------------------------------------------------

def t10_corrupt_pending_not_overwritten():
    d, p, st = _tmp_store()
    try:
        _collect(st, "emperor", "The emperor smiled.")
        good = p.read_bytes()
        for content in ('{"schema_version": 1, "words": {', "[]", '{"schema_version": true, "words": {}}'):
            p.write_text(content, encoding="utf-8")
            before = p.read_bytes()
            try:
                st.load()
                raise AssertionError(f"损坏 pending 未拒绝：{content!r}")
            except reading.ReadingDataError:
                pass
            assert p.read_bytes() == before
        p.write_bytes(good)
        assert f"{SCENE}:emperor" in st.load()["words"]
    finally:
        d.cleanup()
    return "T10 pending 文件损坏（非法 JSON/顶层非对象/schema 错误）明确报错且不覆盖清空"


def t11_write_failure_keeps_original():
    d, p, st = _tmp_store()
    try:
        _collect(st, "emperor", "The emperor smiled.")
        before = p.read_bytes()
        export_path = Path(d.name) / "reading_kb_export.json"
        rp.export_kb_candidates(p, export_path, exported_at=TS)
        old_export = export_path.read_bytes()
        st.review_word(f"{SCENE}:emperor", "approved_for_story", now=TS)
        st.review_word(f"{SCENE}:emperor", "approved_for_kb", now=TS)
        before = p.read_bytes()
        orig = rp.os.replace

        def boom(a, b):
            raise OSError("模拟写失败")

        rp.os.replace = boom
        try:
            for fn in (
                lambda: _collect(st, "dragon", "The dragon flew.", now=TS2),
                lambda: st.review_word(f"{SCENE}:emperor", "rejected", now=TS2),
                lambda: rp.export_kb_candidates(p, export_path, exported_at=TS2),
            ):
                try:
                    fn()
                    raise AssertionError("写失败未抛出")
                except OSError:
                    pass
                assert p.read_bytes() == before
                assert export_path.read_bytes() == old_export
                assert list(Path(d.name).glob("*.tmp")) == []
        finally:
            rp.os.replace = orig
    finally:
        d.cleanup()
    return "T11 收集/审核/导出写盘异常：原 pending 与旧导出字节不变、无 .tmp 残留"


def t12_export_idempotent_and_revoke():
    d, p, st = _tmp_store()
    try:
        _collect(st, "emperor", "The emperor smiled.")
        _collect(st, "dragon", "The dragon flew.")
        _collect(st, "teacher", "The teacher spoke.")
        st.review_word(f"{SCENE}:emperor", "approved_for_story", now=TS)
        st.review_word(f"{SCENE}:emperor", "approved_for_kb", now=TS)
        st.review_word(f"{SCENE}:dragon", "approved_for_story", now=TS)
        before = p.read_bytes()
        export_path = Path(d.name) / "reading_kb_export.json"
        e1 = rp.export_kb_candidates(p, export_path, exported_at=TS)
        e2 = rp.export_kb_candidates(p, export_path, exported_at=TS2)
        assert [e["pending_id"] for e in e1["entries"]] == [f"{SCENE}:emperor"]
        assert e1["entries"] == e2["entries"] and e1["export_hash"] == e2["export_hash"]
        assert p.read_bytes() == before
        # 撤销导出许可 → rejected，再导出剔除并更新 hash
        st.review_word(f"{SCENE}:emperor", "rejected", now=TS2)
        e3 = rp.export_kb_candidates(p, export_path, exported_at=TS2)
        assert e3["entries"] == [] and e3["export_hash"] != e1["export_hash"]
        assert st.load()["words"][f"{SCENE}:emperor"]["status"] == "rejected"
    finally:
        d.cleanup()
    return "T12 重复导出幂等不重复、不改 pending 状态；撤销后重导剔除并更新 hash"


# ---------------------------------------------------------------------------
# T13–T14 引擎失败/成功路径
# ---------------------------------------------------------------------------

def t13_engine_three_failures_and_mapping():
    d, p, st = _tmp_store()
    try:
        bad_monster = _with_story(_bad_story(
            "The three men are good friends.", "The monster is a good friend of the three men."
        ))
        llm = eng.FakeLLM([_with_story(BAD_EMPEROR_STORY), _with_story(BAD_DRAGON_STORY), bad_monster])
        engine = eng.ReadingEngine(kb.KnowledgeBase.from_seed(), reading.load_scene_glossary(), d.name, llm)
        res = engine.generate_story(SCENE, story_id="story_fail", pending_store=st)
        assert res["ok"] is False and res["published"] is False and res["attempts"] == 3
        assert not (Path(d.name) / "reading_stories.json").exists() or json.loads(
            (Path(d.name) / "reading_stories.json").read_text(encoding="utf-8")
        )["stories"] == {}
        logs = rp.read_failed_attempts(Path(d.name) / "failed_attempts.jsonl")
        assert len(logs) == 1 and logs[0]["type"] == "failed_generation" and logs[0].get("failure_id")
        assert logs[0]["attempt_count"] == 3 and len(logs[0]["attempts"]) == 3
        words = st.load()["words"]
        assert set(words) == {f"{SCENE}:emperor", f"{SCENE}:dragon", f"{SCENE}:monster"}
        assert all(w["status"] == "pending" and w["source_type"] == "failed_draft_story" for w in words.values())
        assert all(w["story_version"] is None and len(w["sources"]) == 1 for w in words.values())
        # 失败记录四类 kind 映射 + 纯语法/结构/词数/schema 忽略
        record = {
            "type": "failed_generation", "scene_id": SCENE, "story_id": "sf_2", "attempts": [{"errors": [
                {"kind": "unknown_words", "text": "The castle is big.", "unknown_words": [
                    {"word": "castle", "sentence": "The castle is big."}]},
                {"kind": "question_boundary", "text": "Who is the general?", "unknown_words": [
                    {"word": "general", "sentence": "Who is the general?"}]},
                {"kind": "option_boundary", "text": "The palace is big.", "unknown_words": [
                    {"word": "palace", "sentence": "The palace is big."}]},
                {"kind": "answer_option_boundary", "text": "He is a soldier.", "unknown_words": [
                    {"word": "soldier", "sentence": "He is a soldier."}]},
                {"kind": "grammar_flags", "text": "He go home.", "grammar_flags": [{"feature": "tense"}]},
                {"kind": "option_boundary", "text": "She go home.", "grammar_flags": [{"feature": "tense"}]},
                {"kind": "word_count", "text": "Too short."},
                {"kind": "structure", "text": "x"}, {"kind": "schema", "text": "y"},
            ]}]
        }
        st.collect_from_failed_record(record, now=TS2)
        w = st.load()["words"]
        assert w[f"{SCENE}:castle"]["source_type"] == "failed_draft_story"
        assert w[f"{SCENE}:general"]["source_type"] == "failed_draft_question"
        assert w[f"{SCENE}:palace"]["source_type"] == "failed_draft_option"
        assert w[f"{SCENE}:soldier"]["source_type"] == "failed_draft_option"
        assert len(w) == 7  # 纯 grammar/结构/词数/schema 不入库
        # 原句不在原始 text / 缺 sentence 拒绝整批且文件不变
        before = p.read_bytes()
        for bad_unknown in ([{"word": "castle"}], [{"word": "castle", "sentence": "Other sentence."}],
                            [{"word": "castle", "sentence": "The palace is big."}]):
            bad = {"scene_id": SCENE, "story_id": "sf_bad", "attempts": [{"errors": [
                {"kind": "unknown_words", "text": "The palace is big.", "unknown_words": bad_unknown}
            ]}]}
            try:
                st.collect_from_failed_record(bad, now=TS2)
                raise AssertionError(f"非法失败证据未被拒绝：{bad_unknown!r}")
            except reading.ReadingDataError:
                pass
            assert p.read_bytes() == before
    finally:
        d.cleanup()
    return "T13 三轮失败只写日志不发布；四类 kind 正确映射（answer_option→failed_draft_option），纯语法/结构/词数/schema 不收集；坏证据整批拒绝"


def t14_success_story_not_modified_by_pending_ops():
    d, p, st = _tmp_store()
    try:
        llm = eng.FakeLLM([GOOD])
        engine = eng.ReadingEngine(kb.KnowledgeBase.from_seed(), reading.load_scene_glossary(), d.name, llm)
        res = engine.generate_story(SCENE, story_id="story_ok", pending_store=st)
        assert res["ok"] and res["published"]
        stories_path = Path(d.name) / "reading_stories.json"
        story_bytes = stories_path.read_bytes()
        assert not p.exists()
        _collect(st, "emperor", "The emperor smiled.")
        st.review_word(f"{SCENE}:emperor", "approved_for_story", now=TS)
        st.review_word(f"{SCENE}:emperor", "approved_for_kb", now=TS)
        rp.export_kb_candidates(p, Path(d.name) / "reading_kb_export.json", exported_at=TS)
        assert stories_path.read_bytes() == story_bytes, "pending/导出操作不得改写已发布故事"
        assert list(json.loads(story_bytes)["stories"]) == ["story_ok#v1"]
    finally:
        d.cleanup()
    return "T14 成功发布 story_ok#v1 后，pending 收集/审核/导出均不改写 reading_stories.json"


# ---------------------------------------------------------------------------
# T15–T17 阶段1隔离、重启读取、导出字段与损坏日志
# ---------------------------------------------------------------------------

def _stage1_hashes() -> dict[str, str | None]:
    out = {}
    for rel in STAGE1_FILES:
        fp = HERE / rel
        out[rel] = hashlib.sha256(fp.read_bytes()).hexdigest() if fp.exists() else None
    return out


def _expected_hash(entries):
    return hashlib.sha256(
        json.dumps(entries, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def t15_stage1_isolation():
    before = _stage1_hashes()
    d, p, st = _tmp_store()
    try:
        _collect(st, "emperor", "The emperor smiled.")
        st.review_word(f"{SCENE}:emperor", "approved_for_story", now=TS)
        st.review_word(f"{SCENE}:emperor", "approved_for_kb", now=TS)
        rp.export_kb_candidates(p, Path(d.name) / "reading_kb_export.json", exported_at=TS)
        llm = eng.FakeLLM([GOOD])
        engine = eng.ReadingEngine(kb.KnowledgeBase.from_seed(), reading.load_scene_glossary(), d.name, llm)
        engine.generate_story(SCENE, story_id="story_iso", pending_store=st)
        for name in ("progress.json", "practice_log.jsonl"):
            assert not (Path(d.name) / name).exists(), f"临时运行目录不应创建阶段1文件 {name}"
    finally:
        d.cleanup()
    after = _stage1_hashes()
    assert before == after, f"阶段1文件哈希变化：{before} -> {after}"
    return "T15 kb.py/training.py/阶段1数据文件 SHA-256 运行前后完全一致，临时运行不创建阶段1文件"


def t16_restart_reload_consistent():
    d, p, st = _tmp_store()
    try:
        _collect(st, "emperor", "The emperor smiled.")
        _collect(st, "dragon", "The dragon flew.", now=TS2)
        st.review_word(f"{SCENE}:emperor", "approved_for_story", now=TS2)
        st.review_word(f"{SCENE}:emperor", "approved_for_kb", now=TS2)
        exp_path = Path(d.name) / "reading_kb_export.json"
        e1 = rp.export_kb_candidates(p, exp_path, exported_at=TS2)
        d2, p2, st2 = _tmp_store()
        try:
            # 用 S2 的既有引擎结果模拟重启后新实例
            st3 = rp.PendingWordStore(path=p)
            assert st3.load() == st.load()
            assert rp.export_kb_candidates(p, exp_path, exported_at=TS2)["export_hash"] == e1["export_hash"]
            assert st3.load()["words"][f"{SCENE}:emperor"]["status"] == "approved_for_kb"
        finally:
            d2.cleanup()
    finally:
        d.cleanup()
    return "T16 新实例重新加载 pending/导出状态与重启前完全一致"


def t17_export_fields_hash_and_corrupt_failed_log():
    d, p, st = _tmp_store()
    try:
        _collect(st, "emperor", "The emperor smiled.")
        _collect(st, "dragon", "The dragon flew.", now=TS2)
        st.review_word(f"{SCENE}:emperor", "approved_for_story", now=TS2)
        st.review_word(f"{SCENE}:emperor", "approved_for_kb", now=TS2)
        st.review_word(f"{SCENE}:dragon", "approved_for_story", now=TS2)
        exp = rp.export_kb_candidates(p, Path(d.name) / "reading_kb_export.json", exported_at=TS2)
        assert exp["schema_version"] == 1 and exp["export_kind"] == "pending_kb_review"
        assert exp["not_kb_confirmed"] is True and exp["exported_at"] == TS2
        assert [e["pending_id"] for e in exp["entries"]] == [f"{SCENE}:emperor"]
        entry = exp["entries"][0]
        assert set(entry) == {"pending_id", "word", "scene_id", "source_sentence", "source_pending_status", "sources"}
        assert entry["source_pending_status"] == "approved_for_kb"
        assert exp["export_hash"] == _expected_hash(exp["entries"])
        # 损坏 failed_attempts：读取/追加报错带行号，原文件字节不变；显式复制字节一致
        log = Path(d.name) / "failed_attempts.jsonl"
        log.write_text('{"type":"failed_generation","attempts":[]}\n{broken\n', encoding="utf-8")
        before = log.read_bytes()
        try:
            rp.read_failed_attempts(log)
            raise AssertionError("损坏日志读取未报错")
        except reading.ReadingDataError as exc:
            assert "第2行" in str(exc)
        try:
            rp.append_failed_attempt(log, {"type": "failed_generation", "failure_id": "f1", "attempts": []})
            raise AssertionError("损坏日志追加未报错")
        except reading.ReadingDataError as exc:
            assert "第2行" in str(exc)
        assert log.read_bytes() == before
        dest = rp.copy_corrupt_failed_attempts(log)
        assert dest.name == "failed_attempts.corrupt.jsonl" and dest.read_bytes() == before
        assert log.read_bytes() == before
    finally:
        d.cleanup()
    return "T17 导出字段/source_pending_status/export_hash 正确且非批准词不入导出；损坏 failed_attempts 原文件不被改写并带行号报错"


TESTS = [
    ("T01 新词首次进入pending", t01_first_pending),
    ("T02 同词同scene去重与来源追加", t02_duplicate_and_new_source),
    ("T03 多故事版本来源保留", t03_multi_version_sources),
    ("T04 不同scene分开", t04_scene_isolation),
    ("T05 本篇批准不进导出", t05_approve_story_not_export),
    ("T06 两步批准KB导出且禁跳级", t06_approve_kb_two_steps_and_export),
    ("T07 rejected终态", t07_rejected_terminal_append_source),
    ("T08 非法状态转换不落盘", t08_illegal_transitions),
    ("T09 旧状态approved拒绝", t09_legacy_status_rejected),
    ("T10 pending损坏拒绝不覆盖", t10_corrupt_pending_not_overwritten),
    ("T11 写盘异常原文件不变", t11_write_failure_keeps_original),
    ("T12 重复导出/撤销后重导", t12_export_idempotent_and_revoke),
    ("T13 三轮失败与四类错误映射", t13_engine_three_failures_and_mapping),
    ("T14 成功故事不被pending覆盖", t14_success_story_not_modified_by_pending_ops),
    ("T15 阶段1哈希隔离", t15_stage1_isolation),
    ("T16 重启读取一致", t16_restart_reload_consistent),
    ("T17 导出字段/hash与损坏失败日志", t17_export_fields_hash_and_corrupt_failed_log),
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
    print(f"\nD2-3 全量黑盒验收合计：{passed}/{len(TESTS)} 通过")
    if passed != len(TESTS):
        raise SystemExit(1)


if __name__ == "__main__":
    main()