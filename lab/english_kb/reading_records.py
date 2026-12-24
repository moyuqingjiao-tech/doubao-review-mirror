"""D2-5-3：阅读答题记录持久化（reading_progress.json 的 children.<child_id>.attempts）。

- 只负责阅读记录的数据结构、读取、原子写入与 attempt_id 幂等；不改冻结的 reading.py；
- 不复制故事正文/题目/选项到进度文件，故事版本唯一来源仍是 reading_stories.json；
- 原子写入使用同目录临时文件 + os.replace，保留已有 children 与其他字段；
- 已存在但损坏或不符 schema 的 reading_progress.json 拒绝读写且不覆盖原文件。
"""
from __future__ import annotations

import copy
import json
import os
import re
import tempfile
import threading
from pathlib import Path

DEFAULT_CHILD_ID = "default"
CHILD_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
PROGRESS_SCHEMA_VERSION = 1
_LOCK = threading.RLock()


class ReadingRecordsError(Exception):
    """阅读记录读写错误；code 供服务层映射为安全 HTTP 错误。"""

    def __init__(self, code: str, message: str = ""):
        super().__init__(code)
        self.code = code
        self.message = message


def _corrupt(detail: str = "") -> ReadingRecordsError:
    return ReadingRecordsError("records_corrupt", detail)


def _default_progress() -> dict:
    return {"schema_version": PROGRESS_SCHEMA_VERSION, "children": {}}


def _validate_envelope(data: object) -> dict:
    if not isinstance(data, dict):
        raise _corrupt("progress root is not an object")
    if isinstance(data.get("schema_version"), bool) or data.get("schema_version") != PROGRESS_SCHEMA_VERSION:
        raise _corrupt("unsupported or missing schema_version")
    if not isinstance(data.get("children"), dict):
        raise _corrupt("children is not an object")
    return data


def load_progress(path: str | Path) -> dict:
    """读取 progress；文件不存在返回空骨架（不落盘）；存在但损坏则抛错且不改文件。"""
    path = Path(path)
    if not path.exists():
        return _default_progress()
    try:
        raw = path.read_text(encoding="utf-8")
        data = json.loads(raw)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise _corrupt(str(exc)) from exc
    return _validate_envelope(data)


def _attempts_map(data: dict, child_id: str, *, create: bool) -> dict | None:
    if not isinstance(child_id, str) or not CHILD_ID_RE.fullmatch(child_id):
        raise ReadingRecordsError("invalid_child_id", child_id)
    children = data.get("children")
    if not isinstance(children, dict):
        raise _corrupt("children is not an object")
    child = children.get(child_id)
    if child is None:
        if not create:
            return None
        child = {"attempts": {}}
        children[child_id] = child
    if not isinstance(child, dict):
        raise _corrupt("child entry is not an object")
    attempts = child.get("attempts")
    if attempts is None:
        if not create:
            return {}
        attempts = {}
        child["attempts"] = attempts
    if not isinstance(attempts, dict):
        raise _corrupt("attempts is not an object")
    return attempts


def _canonical_answers(answers: object) -> list[dict]:
    if not isinstance(answers, list):
        raise _corrupt("answers is not a list")
    normalized = []
    for item in answers:
        if not isinstance(item, dict):
            raise _corrupt("answer item is not an object")
        qid = item.get("question_id")
        opt = item.get("selected_option")
        if not isinstance(qid, str) or not isinstance(opt, str):
            raise _corrupt("answer item fields invalid")
        normalized.append({"question_id": qid, "selected_option": opt})
    normalized.sort(key=lambda x: x["question_id"])
    return normalized


def make_fingerprint(story_id: str, story_version: int, answers: object) -> str:
    """请求/记录的统一幂等指纹，与提交时间、题目展示文本无关。"""
    if not isinstance(story_id, str) or isinstance(story_version, bool) or not isinstance(story_version, int):
        raise _corrupt("story identity invalid")
    payload = {
        "story_id": story_id,
        "story_version": story_version,
        "answers": _canonical_answers(answers),
    }
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def record_fingerprint(record: dict) -> str:
    if not isinstance(record, dict):
        raise _corrupt("attempt record is not an object")
    return make_fingerprint(record.get("story_id"), record.get("story_version"), record.get("answers"))


def _validate_record(record: object) -> dict:
    if not isinstance(record, dict):
        raise _corrupt("attempt record is not an object")
    if not isinstance(record.get("attempt_id"), str) or not record["attempt_id"]:
        raise _corrupt("attempt_id missing")
    child_id = record.get("child_id", DEFAULT_CHILD_ID)
    if not isinstance(child_id, str) or not CHILD_ID_RE.fullmatch(child_id):
        raise _corrupt("child_id invalid")
    record_fingerprint(record)
    if not isinstance(record.get("submitted_at"), str):
        raise _corrupt("submitted_at missing")
    return record


def _atomic_write(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = None
    tmp_name = None
    try:
        fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fp:
            fd = None  # os.fdopen 接管后由 with 关闭
            json.dump(data, fp, ensure_ascii=False, indent=2)
            fp.write("\n")
            fp.flush()
            os.fsync(fp.fileno())
        os.replace(tmp_name, path)
        tmp_name = None
    except Exception as exc:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
        if tmp_name is not None:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
        if isinstance(exc, ReadingRecordsError):
            raise
        raise ReadingRecordsError("records_write_failed", str(exc)) from exc


class ReadingRecordStore:
    """单文件记录存储；所有读写均经模块级 RLock，写入为临时文件 + os.replace。"""

    def __init__(self, path: str | Path):
        self.path = Path(path)

    def get_attempt(self, attempt_id: str, child_id: str = DEFAULT_CHILD_ID) -> dict | None:
        with _LOCK:
            data = load_progress(self.path)
            attempts = _attempts_map(data, child_id, create=False)
            if not attempts or attempt_id not in attempts:
                return None
            record = attempts.get(attempt_id)
            if not isinstance(record, dict):
                raise _corrupt("attempt record is not an object")
            # 读出的旧记录允许缺少部分展示字段，但必须可计算幂等指纹
            record_fingerprint(record)
            return copy.deepcopy(record)

    def list_attempts(self, child_id: str = DEFAULT_CHILD_ID) -> list[dict]:
        with _LOCK:
            data = load_progress(self.path)
            attempts = _attempts_map(data, child_id, create=False)
            if not attempts:
                return []
            out: list[dict] = []
            for attempt_id, record in attempts.items():
                if not isinstance(record, dict):
                    raise _corrupt("attempt record is not an object")
                if not isinstance(record.get("attempt_id"), str):
                    record = {**record, "attempt_id": attempt_id}
                record_fingerprint(record)
                out.append(copy.deepcopy(record))
            out.sort(
                key=lambda r: (str(r.get("submitted_at") or ""), str(r.get("attempt_id") or "")),
                reverse=True,
            )
            return out

    def save_attempt(self, record: dict) -> tuple[dict, bool]:
        """幂等保存：返回 (记录, 是否新建)。相同 attempt_id 不同内容抛 attempt_conflict。"""
        _validate_record(record)
        attempt_id = record["attempt_id"]
        child_id = record.get("child_id", DEFAULT_CHILD_ID)
        with _LOCK:
            data = load_progress(self.path)
            attempts = _attempts_map(data, child_id, create=True)
            assert attempts is not None
            existing = attempts.get(attempt_id)
            if existing is not None:
                if not isinstance(existing, dict):
                    raise _corrupt("attempt record is not an object")
                if record_fingerprint(existing) != record_fingerprint(record):
                    raise ReadingRecordsError("attempt_conflict")
                return copy.deepcopy(existing), False
            attempts[attempt_id] = copy.deepcopy(record)
            _atomic_write(self.path, data)
            return copy.deepcopy(record), True