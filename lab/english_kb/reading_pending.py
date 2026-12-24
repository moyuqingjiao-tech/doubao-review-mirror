"""阶段2·阶段2 D2-3 S1：pending 词汇基础加载与原子保存。

S1 范围（按冻结设计 4b56fbc）：
- PendingWordStore.load(): 文件不存在返回空骨架；文件损坏/结构不合法明确抛 ReadingDataError；
- PendingWordStore.save(): 先完整校验再写同目录临时文件 + flush/fsync + os.replace；失败清理临时文件且原文件不变；
- 不同步实现来源收集、状态机、导出、failed_attempts 追加（留给 S2/S3）。

不修改 kb.py / training.py / 阶段1数据。
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import tempfile
import threading
from datetime import datetime, timezone
from pathlib import Path

import reading

SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+")
FAILED_ERROR_KIND_TO_SOURCE = {
    "unknown_words": "failed_draft_story",
    "question_boundary": "failed_draft_question",
    "option_boundary": "failed_draft_option",
    "answer_option_boundary": "failed_draft_option",
}
VALIDATION_SOURCE_TYPES = {"story", "question", "option"}
TRANSITIONS = {
    "pending": {"approved_for_story", "rejected"},
    "approved_for_story": {"approved_for_kb", "rejected"},
    "approved_for_kb": {"rejected"},
    "rejected": set(),
}


class PendingWordStateError(reading.ReadingDataError):
    """pending 词汇状态转换非法。"""

DEFAULT_PENDING_PATH = Path(__file__).with_name("reading_pending_words.json")


class PendingStoreError(reading.ReadingDataError):
    """pending 词汇存储错误。"""


def empty_pending_data() -> dict:
    return {"schema_version": reading.READING_SCHEMA_VERSION, "words": {}}


def validate_pending_data(data: dict) -> None:
    """校验 reading_pending_words.json 顶层结构与每条完整记录。"""
    if not isinstance(data, dict):
        raise PendingStoreError("reading_pending_words.json 顶层必须是对象")
    version = data.get("schema_version")
    if isinstance(version, bool) or not isinstance(version, int) or version != reading.READING_SCHEMA_VERSION:
        raise PendingStoreError("reading_pending_words.json schema_version 必须是整数 1（排除 bool）")
    words = data.get("words")
    if not isinstance(words, dict):
        raise PendingStoreError("reading_pending_words.json.words 必须是对象")
    for key, rec in words.items():
        if not isinstance(key, str) or not key:
            raise PendingStoreError("pending 记录的键必须是非空字符串")
        if not isinstance(rec, dict):
            raise PendingStoreError(f"pending 记录 {key!r} 必须是对象")
        reading.validate_pending_record(rec)
        if key != rec.get("pending_id"):
            raise PendingStoreError(f"pending 记录键 {key!r} 与 pending_id {rec.get('pending_id')!r} 不一致")


class PendingWordStore:
    """pending 词汇文件的单写入者存储（进程内 RLock；跨进程按设计为单写入者约定）。"""

    def __init__(self, base_dir: str | Path | None = None, path: str | Path | None = None):
        if path is not None:
            self.path = Path(path)
        else:
            base = Path(base_dir) if base_dir is not None else Path(__file__).resolve().parent
            self.path = base / "reading_pending_words.json"
        self._lock = threading.RLock()

    def load(self) -> dict:
        with self._lock:
            if not self.path.exists():
                return empty_pending_data()
            try:
                raw = self.path.read_text(encoding="utf-8")
            except OSError as exc:
                raise PendingStoreError(f"无法读取 pending 文件：{exc}") from exc
            try:
                data = json.loads(raw)
            except json.JSONDecodeError as exc:
                raise PendingStoreError(f"pending 文件损坏（非法 JSON）：{exc}") from exc
            validate_pending_data(data)
            return copy.deepcopy(data)

    def save(self, data: dict) -> None:
        with self._lock:
            validate_pending_data(data)
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp_path = None
            try:
                fd, tmp_name = tempfile.mkstemp(
                    dir=str(self.path.parent), prefix=self.path.name + ".", suffix=".tmp"
                )
                tmp_path = Path(tmp_name)
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    f.write(json.dumps(data, ensure_ascii=False, indent=2) + "\n")
                    f.flush()
                    os.fsync(f.fileno())
                os.replace(tmp_path, self.path)
                tmp_path = None
                # 目录 fsync（POSIX 可用；Windows 下 O_DIRECTORY 不存在，尽量安全地忽略）
                try:
                    dir_fd = os.open(str(self.path.parent), os.O_RDONLY)
                    try:
                        os.fsync(dir_fd)
                    finally:
                        os.close(dir_fd)
                except OSError:
                    pass
            finally:
                if tmp_path is not None and tmp_path.exists():
                    try:
                        tmp_path.unlink()
                    except OSError:
                        pass

    def save_records(self, words: dict) -> None:
        self.save({"schema_version": reading.READING_SCHEMA_VERSION, "words": words})

    # ------------------------------------------------------------------
    # D2-3 S2：来源收集、去重与四态状态机
    # ------------------------------------------------------------------

    def _update(self, mutate):
        """串行执行 load→mutate→save；mutate 抛错则不写文件。"""
        with self._lock:
            data = self.load()
            before = copy.deepcopy(data)
            result = mutate(data)
            if data != before:
                self.save(data)
            return result

    def collect_from_validation(
        self, scene_id, story_id, story_version, source_type, text, unknown_words, *, now=None
    ):
        """从 reading.check_with_whitelist 的 unknown_words 收集来源。

        只接受程序白名单校验出的词；原句由程序 find_sentence 在 text 中定位，
        找不到/不包含该词即抛 ReadingDataError，不猜测原句。
        """
        scene_id = _validate_scene_id(scene_id)
        if not isinstance(story_id, str) or not story_id.strip():
            raise PendingStoreError("story_id 必须是非空字符串")
        if story_version is not None and (
            isinstance(story_version, bool) or not isinstance(story_version, int) or story_version < 1
        ):
            raise PendingStoreError("story_version 必须是正整数或 null")
        if not isinstance(source_type, str) or source_type not in VALIDATION_SOURCE_TYPES:
            raise PendingStoreError(f"collect_from_validation 不接受 source_type：{source_type!r}")
        if not isinstance(text, str) or not text.strip():
            raise PendingStoreError("text 必须是非空字符串")
        if not isinstance(unknown_words, list):
            raise PendingStoreError("unknown_words 必须是列表")
        ts = _coerce_now(now)
        sources = []
        for item in unknown_words:
            if not isinstance(item, dict) or "word" not in item:
                raise PendingStoreError(f"unknown_words 条目必须含 word：{item!r}")
            word = _normalize_word(item["word"])
            sentence = _find_sentence(text, word)
            if not sentence or not _contains_word(sentence, word):
                raise PendingStoreError(f"无法在 text 中为词 {word!r} 找到包含完整该词的原句")
            sources.append((word, {
                "story_id": story_id.strip(),
                "story_version": story_version,
                "source_type": source_type,
                "source_sentence": sentence,
                "seen_at": ts,
            }))
        if not sources:
            return []
        return self._update(lambda data: _merge_sources(data, scene_id, sources, ts))

    def add_parent_word(self, scene_id, word, source_sentence, *, story_id=None, story_version=None, now=None):
        """家长显式添加；只允许 parent_manual 来源。"""
        scene_id = _validate_scene_id(scene_id)
        word = _normalize_word(word)
        if not isinstance(source_sentence, str) or not source_sentence.strip():
            raise PendingStoreError("source_sentence 必须是非空字符串")
        sentence = source_sentence.strip()
        if not _contains_word(sentence, word):
            raise PendingStoreError(f"source_sentence 必须包含完整词 {word!r}")
        if story_id is not None and (not isinstance(story_id, str) or not story_id.strip()):
            raise PendingStoreError("story_id 必须是非空字符串或 null")
        if story_version is not None and (
            isinstance(story_version, bool) or not isinstance(story_version, int) or story_version < 1
        ):
            raise PendingStoreError("story_version 必须是正整数或 null")
        ts = _coerce_now(now)
        src = {
            "story_id": story_id,
            "story_version": story_version,
            "source_type": "parent_manual",
            "source_sentence": sentence,
            "seen_at": ts,
        }
        return self._update(lambda data: _merge_sources(data, scene_id, [(word, src)], ts))

    def collect_from_failed_record(self, failure_record, *, now=None):
        """从 D2-2 失败诊断 attempts[].errors[] 收集程序发现的超纲词。"""
        ts = _coerce_now(now)
        scene_id = _validate_scene_id(failure_record.get("scene_id") if isinstance(failure_record, dict) else None)
        story_id = failure_record.get("story_id") if isinstance(failure_record, dict) else None
        if not isinstance(story_id, str) or not story_id.strip():
            raise PendingStoreError("failure_record.story_id 必须是非空字符串")
        attempts = failure_record.get("attempts")
        if not isinstance(attempts, list):
            raise PendingStoreError("failure_record.attempts 必须是列表")
        sources = []
        for attempt in attempts:
            if not isinstance(attempt, dict):
                raise PendingStoreError("failure_record.attempts 条目必须是对象")
            errors = attempt.get("errors")
            if not isinstance(errors, list):
                raise PendingStoreError("attempt.errors 必须是列表")
            for err in errors:
                if not isinstance(err, dict):
                    raise PendingStoreError("attempt.errors 条目必须是对象")
                kind = err.get("kind")
                src_type = FAILED_ERROR_KIND_TO_SOURCE.get(kind) if isinstance(kind, str) else None
                if src_type is None:
                    continue  # 纯语法/结构/词数/schema 等错误不得当作新词
                unknown = err.get("unknown_words")
                if unknown is None:
                    continue  # 仅有 grammar_flags 等、无 unknown_words：忽略，不报错
                if not isinstance(unknown, list):
                    raise PendingStoreError(f"错误 {kind!r} 的 unknown_words 必须是列表")
                if not unknown:
                    continue
                raw_text = err.get("text")
                if not isinstance(raw_text, str) or not raw_text.strip():
                    raise PendingStoreError(f"错误 {kind!r} 缺少有效原始 text，拒绝收集")
                for item in unknown:
                    if not isinstance(item, dict):
                        raise PendingStoreError(f"错误 {kind!r} 的 unknown_words 条目必须是对象")
                    word = _normalize_word(item.get("word"))
                    sentence = item.get("sentence")
                    if not isinstance(sentence, str) or not sentence.strip():
                        raise PendingStoreError(f"词 {word!r} 缺少有效 sentence 证据，拒绝收集")
                    sentence = sentence.strip()
                    if not _contains_word(sentence, word):
                        raise PendingStoreError(f"词 {word!r} 不在 sentence 证据中（需完整单词匹配），拒绝收集")
                    if not _contains_sentence(raw_text, sentence):
                        raise PendingStoreError(f"原句不在错误记录的原始 text 中，拒绝收集：{word!r}")
                    sources.append((word, {
                        "story_id": story_id.strip(),
                        "story_version": None,
                        "source_type": src_type,
                        "source_sentence": sentence,
                        "seen_at": ts,
                    }))
        if not sources:
            return []
        return self._update(lambda data: _merge_sources(data, scene_id, sources, ts))

    def review_word(self, pending_id, target_status, note=None, now=None):
        """受控四态状态机；非法转换抛 PendingWordStateError 且不写文件。"""
        if not isinstance(pending_id, str) or not pending_id.strip():
            raise PendingWordStateError("pending_id 必须是非空字符串")
        if not isinstance(target_status, str) or target_status not in reading.PENDING_WORD_STATUSES:
            raise PendingWordStateError(f"非法目标状态：{target_status!r}")
        if note is not None and not isinstance(note, str):
            raise PendingStoreError("review_note 必须是字符串或 None")
        ts = _coerce_now(now)

        def mutate(data):
            words = data["words"]
            if pending_id not in words:
                raise PendingWordStateError(f"pending 记录不存在：{pending_id}")
            rec = words[pending_id]
            current = rec["status"]
            if current not in reading.PENDING_WORD_STATUSES:
                raise PendingWordStateError(f"非法当前状态：{current!r}")
            old_note = rec.get("review_note", "")
            new_note = note if (note is not None and note != "" and note != old_note) else old_note
            if target_status == current:
                if new_note == old_note:
                    return copy.deepcopy(rec)
                rec["review_note"] = new_note
                rec["updated_at"] = ts
                return copy.deepcopy(rec)
            if target_status not in TRANSITIONS[current]:
                raise PendingWordStateError(f"非法状态转换：{current} → {target_status}")
            rec["status"] = target_status
            rec["updated_at"] = ts
            rec["review_note"] = new_note
            return copy.deepcopy(rec)

        return self._update(mutate)

    # ------------------------------------------------------------------
    # D2-3 S3：KB 显式导出（只产数据，不触碰 KB / pending 状态）
    # ------------------------------------------------------------------

    def export_kb_candidates(self, export_path=None, *, exported_at=None, kb_fingerprint=None):
        if kb_fingerprint is not None and not isinstance(kb_fingerprint, str):
            raise PendingStoreError("kb_fingerprint 必须是字符串或 None")
        ts = _coerce_now(exported_at)
        with self._lock:
            data = self.load()
            entries = []
            for pending_id in sorted(data["words"]):
                rec = data["words"][pending_id]
                if rec.get("status") != "approved_for_kb":
                    continue
                reading.validate_pending_record(rec)  # 导出前再次严格校验当前记录
                if rec["status"] != "approved_for_kb":
                    continue  # 再次确认当前确为 approved_for_kb，否则剔除
                entries.append({
                    "pending_id": rec["pending_id"],
                    "word": rec["word"],
                    "scene_id": rec["scene_id"],
                    "source_sentence": rec["source_sentence"],
                    "source_pending_status": "approved_for_kb",
                    "sources": copy.deepcopy(rec["sources"]),
                })
            export_hash = _entries_hash(entries)
            export = {
                "schema_version": reading.READING_SCHEMA_VERSION,
                "export_kind": "pending_kb_review",
                "not_kb_confirmed": True,
                "exported_at": ts,
                "export_hash": export_hash,
                "entries": entries,
            }
            if kb_fingerprint is not None:
                export["kb_fingerprint"] = kb_fingerprint
            target = Path(export_path) if export_path is not None else self.path.with_name("reading_kb_export.json")
            _atomic_write_json(target, export)
            return copy.deepcopy(export)


def _entries_hash(entries: list[dict]) -> str:
    canonical = json.dumps(entries, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _atomic_write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = None
    try:
        fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=path.name + ".", suffix=".tmp")
        tmp_path = Path(tmp_name)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(json.dumps(data, ensure_ascii=False, indent=2) + "\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, path)
        tmp_path = None
    finally:
        if tmp_path is not None and tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


def export_kb_candidates(pending_path, export_path=None, *, exported_at=None, kb_fingerprint=None):
    """模块级入口：只读 pending 文件，输出独立导出 JSON；绝不修改 pending/KB。"""
    store = PendingWordStore(path=pending_path)
    return store.export_kb_candidates(export_path=export_path, exported_at=exported_at, kb_fingerprint=kb_fingerprint)


# ------------------------------------------------------------------
# D2-3 S3：failed_attempts.jsonl 只追加、读取校验、损坏保护
# ------------------------------------------------------------------

_FAILED_LOCK = threading.RLock()


def _validate_failed_record_shape(record, *, require_failure_id: bool) -> None:
    if not isinstance(record, dict):
        raise PendingStoreError("failed_attempts 记录必须是对象")
    if not isinstance(record.get("type"), str) or not record["type"].strip():
        raise PendingStoreError("failed_attempts 记录缺少非空字符串 type")
    if not isinstance(record.get("attempts"), list):
        raise PendingStoreError("failed_attempts 记录缺少列表 attempts")
    if require_failure_id:
        if not isinstance(record.get("failure_id"), str) or not record["failure_id"].strip():
            raise PendingStoreError("新写入的 failed_attempts 记录必须带非空字符串 failure_id")
    elif "failure_id" in record:
        if not isinstance(record["failure_id"], str) or not record["failure_id"].strip():
            raise PendingStoreError("failed_attempts.failure_id 必须是非空字符串")


def read_failed_attempts(path) -> list[dict]:
    """逐行校验并读取 failed_attempts.jsonl；损坏行带行号抛 ReadingDataError。"""
    p = Path(path)
    with _FAILED_LOCK:
        if not p.exists():
            return []
        try:
            raw = p.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            raise PendingStoreError(f"无法读取 failed_attempts 文件：{exc}") from exc
        records = []
        for lineno, line in enumerate(raw.splitlines(), start=1):
            if not line.strip():
                raise PendingStoreError(f"failed_attempts.jsonl 第{lineno}行损坏：空行不是合法 JSON 记录")
            try:
                rec = json.loads(line)
            except json.JSONDecodeError as exc:
                raise PendingStoreError(f"failed_attempts.jsonl 第{lineno}行损坏：非法 JSON（{exc.msg}）") from exc
            try:
                _validate_failed_record_shape(rec, require_failure_id=False)
            except PendingStoreError as exc:
                raise PendingStoreError(f"failed_attempts.jsonl 第{lineno}行损坏：{exc}") from exc
            records.append(rec)
        return records


def append_failed_attempt(path, record: dict) -> None:
    """只追加单条 JSON+换行并 flush/fsync；追加前逐行校验已有文件，损坏则原样报错。"""
    p = Path(path)
    with _FAILED_LOCK:
        _validate_failed_record_shape(record, require_failure_id=True)
        if p.exists():
            read_failed_attempts(p)  # 损坏行直接抛错，不改原文件
        line = json.dumps(record, ensure_ascii=False) + "\n"
        p.parent.mkdir(parents=True, exist_ok=True)
        need_separator = False
        if p.exists() and p.stat().st_size > 0:
            with p.open("rb") as rf:
                rf.seek(-1, 2)
                need_separator = rf.read(1) != b"\n"
        with p.open("a", encoding="utf-8", newline="\n") as f:
            if need_separator:
                f.write("\n")
            f.write(line)
            f.flush()
            os.fsync(f.fileno())


def copy_corrupt_failed_attempts(src_path, dest_path=None) -> Path:
    """显式只读隔离/复制原日志到 failed_attempts.corrupt.jsonl；绝不改写或删除原文件。"""
    src = Path(src_path)
    with _FAILED_LOCK:
        if not src.exists():
            raise PendingStoreError(f"failed_attempts 文件不存在：{src}")
        dest = Path(dest_path) if dest_path is not None else src.with_name("failed_attempts.corrupt.jsonl")
        dest.parent.mkdir(parents=True, exist_ok=True)
        with src.open("rb") as rf:
            data = rf.read()
        tmp_path = None
        try:
            fd, tmp_name = tempfile.mkstemp(dir=str(dest.parent), prefix=dest.name + ".", suffix=".tmp")
            tmp_path = Path(tmp_name)
            with os.fdopen(fd, "wb") as wf:
                wf.write(data)
                wf.flush()
                os.fsync(wf.fileno())
            os.replace(tmp_path, dest)
            tmp_path = None
        finally:
            if tmp_path is not None and tmp_path.exists():
                try:
                    tmp_path.unlink()
                except OSError:
                    pass
        return dest


def _normalize_word(raw) -> str:
    if not isinstance(raw, str):
        raise PendingStoreError("word 必须是字符串")
    word = raw.strip().lower()
    if not reading.PENDING_WORD_RE.fullmatch(word):
        raise PendingStoreError(f"非法 word：{raw!r}")
    return word


def _validate_scene_id(scene_id) -> str:
    if not isinstance(scene_id, str) or not re.fullmatch(r"[a-z][a-z0-9_]*", scene_id):
        raise PendingStoreError(f"非法 scene_id：{scene_id!r}")
    return scene_id


def _coerce_now(now) -> str:
    if now is None:
        return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")
    if not reading._is_iso_text(now):
        raise PendingStoreError("now 必须是带时区的 ISO8601 字符串")
    return now


def _normalize_apostrophes(text: str) -> str:
    return text.replace("\u2019", "'").replace("\u2018", "'")


def _contains_word(text: str, word: str) -> bool:
    """完整英文单词匹配（忽略大小写，支持撇号形式），不做普通子串包含。"""
    if not isinstance(text, str) or not isinstance(word, str) or not word:
        return False
    norm_text = _normalize_apostrophes(text)
    norm_word = _normalize_apostrophes(word)
    pat = re.compile(
        r"(?<![A-Za-z])" + re.escape(norm_word) + r"(?![A-Za-z])",
        re.IGNORECASE,
    )
    return bool(pat.search(norm_text))


def _contains_sentence(raw_text: str, sentence: str) -> bool:
    return _normalize_apostrophes(sentence).lower() in _normalize_apostrophes(raw_text).lower()


def _find_sentence(text: str, needle: str) -> str:
    sentences = [s.strip() for s in SENTENCE_SPLIT_RE.split(text) if s.strip()]
    for s in sentences:
        if _contains_word(s, needle):
            return s
    return ""


def _merge_sources(data: dict, scene_id: str, items: list[tuple[str, dict]], ts: str) -> list[str]:
    """同 scene 同词合并；四元组去重；保持首次字段和状态；返回涉及的 pending_id。"""
    words = data["words"]
    touched = []
    for word, src in items:
        pending_id = f"{scene_id}:{word}"
        rec = words.get(pending_id)
        if rec is None:
            words[pending_id] = {
                "pending_id": pending_id,
                "word": word,
                "scene_id": scene_id,
                "sources": [dict(src)],
                "story_id": src["story_id"],
                "story_version": src["story_version"],
                "source_sentence": src["source_sentence"],
                "source_type": src["source_type"],
                "status": "pending",
                "first_seen_at": ts,
                "updated_at": ts,
                "review_note": "",
            }
            if pending_id not in touched:
                touched.append(pending_id)
            continue
        key = (src["story_id"], src["story_version"], src["source_type"], src["source_sentence"])
        existing = {
            (s["story_id"], s["story_version"], s["source_type"], s["source_sentence"])
            for s in rec["sources"]
        }
        if key not in existing:
            rec["sources"].append(dict(src))
            rec["updated_at"] = ts
        if pending_id not in touched:
            touched.append(pending_id)
    return touched