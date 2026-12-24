"""第二阶段 A1：家长资料导入（文本类）——解析、草稿存储、审核状态机与候选导出。

边界（v4 授权基线，固定 SHA 39c5837648424e93d1f8bf5da2e690a72cd165d5）：
- 零侵入：不 import kb / reading / reading_pending / reading_engine / reading_records，
  不写 KB、pending、stories、progress、profile 与讲解缓存；不调用任何模型；
- 家长原文全文不落盘：只保存 content_sha256 与每条 provenance（filename + line_no + 最多 200 字符原文片段）；
- 导入内容只当纯文本处理：不 eval、不当路径、不写入任何可执行位置；
- 原子写：同目录临时文件 + os.replace + 写后 fsync；模块级 RLock 串行化同一进程的读写；
- 损坏即报错（import_corrupt），不覆盖、不清空、不静默重建。
"""
from __future__ import annotations

import copy
import csv
import hashlib
import io
import json
import os
import re
import tempfile
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

SCHEMA_VERSION = 1
DEFAULT_CHILD_ID = "default"
CHILD_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
IMPORT_ID_RE = re.compile(r"^imp_[0-9a-f]{16}$")
ITEM_ID_RE = re.compile(r"^imp_[0-9a-f]{16}:[0-9]{4}$")
WORD_RE = re.compile(r"^[a-z]+$")

MAX_CONTENT_CHARS = 32000
MAX_LINES = 2000
MAX_LINE_CHARS = 500
MAX_ITEMS = 2000
MAX_FILENAME_LEN = 120
RAW_LINE_MAX = 200

FORMATS = ("text", "csv")
KINDS = ("word", "needs_review", "sentence", "skipped")
STATUSES = ("pending", "approved", "rejected")
DECISIONS = ("approved", "rejected")
REASONS = ("suspected_split_word", "page_number", "header", "invalid_word", "too_long")

CSV_HEADER_COL1 = {"word", "vocabulary", "单词", "词汇"}
CSV_HEADER_COL2 = {"meaning", "definition", "释义", "中文"}

ERROR_STATUS = {
    "invalid_request": 400,
    "unsupported_format": 400,
    "import_not_found": 404,
    "item_not_found": 404,
    "import_state_conflict": 409,
    "import_too_large": 413,
    "import_corrupt": 500,
    "import_write_failed": 500,
}

TZ_CN = timezone(timedelta(hours=8))
_LOCK = threading.RLock()

_FULLWIDTH = {
    "\uff0c": ",",
    "\uff1b": ";",
    "\uff1a": ":",
    "\uff08": "(",
    "\uff09": ")",
}
_UNIT_PREFIX_RE = re.compile(r"(?i)^[A-Za-z]+\s*\d+\s*[:：]\s*")
_PAREN_WORD_RE = re.compile(
    r"([\u4e00-\u9fff][\u4e00-\u9fff\s]*?)\s*[（(]\s*([A-Za-z][A-Za-z'\- ]*?)\s*[)）]"
)
_PAGE_RE = re.compile(r"\d+")
_UNIT_HEADER_RE = re.compile(r"(?i)unit\s*\d+")
_SPLIT_WORD_RE = re.compile(r"[A-Za-z]\s+[A-Za-z]")
_WORD_MEANING_2SP_RE = re.compile(r"^([A-Za-z][A-Za-z' \-]*?)\s{2,}(\S.*)$")
_WORD_CN_RE = re.compile(r"^([A-Za-z][A-Za-z'\-]*)\s+([\u4e00-\u9fff].*)$")
_CN_RE = re.compile(r"[\u4e00-\u9fff]")
_CN_ONLY_RE = re.compile(r"[\u4e00-\u9fff（）()]+")


class ReadingImportError(Exception):
    """导入模块错误；code 供服务层映射为安全 HTTP 错误。"""

    def __init__(self, code: str, message: str = ""):
        super().__init__(code)
        self.code = code
        self.message = message
        self.status = ERROR_STATUS.get(code, 400)


def _now_iso(now: datetime | None = None) -> str:
    dt = now if isinstance(now, datetime) else datetime.now(TZ_CN)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=TZ_CN)
    return dt.astimezone(TZ_CN).isoformat(timespec="seconds")


def _truncate_raw(line: str) -> str:
    if len(line) <= RAW_LINE_MAX:
        return line
    return line[:RAW_LINE_MAX] + "…"


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _corrupt(detail: str = "") -> ReadingImportError:
    return ReadingImportError("import_corrupt", detail)


# ---------------------------------------------------------------------------
# 输入校验
# ---------------------------------------------------------------------------

def validate_child_id(child_id: object) -> str:
    if not isinstance(child_id, str) or not CHILD_ID_RE.fullmatch(child_id):
        raise ReadingImportError("invalid_request", "child_id")
    return child_id


def validate_filename(filename: object) -> str:
    if not isinstance(filename, str) or not filename.strip():
        raise ReadingImportError("invalid_request", "filename")
    if len(filename) > MAX_FILENAME_LEN:
        raise ReadingImportError("invalid_request", "filename too long")
    if "/" in filename or "\\" in filename or ".." in filename:
        raise ReadingImportError("invalid_request", "filename must not contain a path")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in filename):
        raise ReadingImportError("invalid_request", "filename must not contain control characters")
    return filename


def validate_content(content: object) -> str:
    if not isinstance(content, str) or not content:
        raise ReadingImportError("invalid_request", "content")
    if len(content) > MAX_CONTENT_CHARS:
        raise ReadingImportError("import_too_large", "content chars")
    return content


def resolve_format(filename: str, raw_format: object) -> str:
    """format 缺省按扩展名推断（.csv → csv，其余 → text）；显式值必须是 text/csv。"""
    if raw_format is None:
        ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
        return "csv" if ext == "csv" else "text"
    if not isinstance(raw_format, str) or raw_format not in FORMATS:
        raise ReadingImportError("unsupported_format", "format")
    return raw_format


def compute_import_id(child_id: str, filename: str, fmt: str, content: str) -> str:
    payload = f"{child_id}\n{filename}\n{fmt}\n{content}".encode("utf-8")
    return "imp_" + hashlib.sha256(payload).hexdigest()[:16]


def compute_content_sha256(content: str) -> str:
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------------------
# 解析（判定顺序逐条对齐阶段1 kb.import_word_text，差异仅见设计稿 §5）
# ---------------------------------------------------------------------------

def _split_segments(norm_line: str) -> list[str]:
    if norm_line.count(",") + norm_line.count(";") >= 2:
        if ";" in norm_line:
            return [p.strip() for p in norm_line.split(";") if p.strip()]
        chunks = [p.strip() for p in norm_line.split(",") if p.strip()]
        if len(chunks) % 2 == 0 and all(
            _CN_ONLY_RE.fullmatch(chunks[i]) for i in range(1, len(chunks), 2)
        ):
            return [f"{chunks[i]}, {chunks[i + 1]}" for i in range(0, len(chunks), 2)]
        return chunks
    return [norm_line]


def _classify_segment(segment: str, whole_line: str) -> dict | None:
    line = _UNIT_PREFIX_RE.sub("", segment, count=1).strip()
    if not line:
        return None
    m = _PAREN_WORD_RE.fullmatch(line)
    if m:
        # 与阶段1一致：括号内英文直接交给合法词校验（不做「疑似拆词」判断）
        word_part = m.group(2).strip()
        meaning_part = m.group(1).strip()
        norm = word_part.lower()
        if not WORD_RE.fullmatch(norm):
            return {"kind": "skipped", "reason": "invalid_word", "word_raw": word_part,
                    "meaning": meaning_part}
        return {"kind": "word", "word": norm, "meaning": meaning_part}
    if _PAGE_RE.fullmatch(line):
        return {"kind": "skipped", "reason": "page_number", "word_raw": line, "meaning": ""}
    if _UNIT_HEADER_RE.fullmatch(line):
        return {"kind": "skipped", "reason": "header", "word_raw": line, "meaning": ""}
    if not _CN_RE.search(line) and " " in line and len(line.split()) >= 3:
        # A1：整句保留为 sentence 草稿（与阶段1 的 sentence_like skipped 不同，见设计稿 §10③）
        return {"kind": "sentence", "text": whole_line}
    if "," in line:
        word_part, _, meaning_part = line.partition(",")
    elif "\t" in line:
        word_part, _, meaning_part = line.partition("\t")
    else:
        m2 = _WORD_MEANING_2SP_RE.match(line)
        if m2:
            word_part, meaning_part = m2.group(1), m2.group(2)
        else:
            m3 = _WORD_CN_RE.match(line)
            if m3:
                word_part, meaning_part = m3.group(1), m3.group(2)
            else:
                word_part, meaning_part = line, ""
    word_part = word_part.strip()
    meaning_part = meaning_part.strip()
    if _SPLIT_WORD_RE.search(word_part):
        return {
            "kind": "needs_review",
            "reason": "suspected_split_word",
            "word_raw": word_part,
            "meaning": meaning_part,
        }
    norm = word_part.lower()
    if not WORD_RE.fullmatch(norm):
        return {
            "kind": "skipped",
            "reason": "invalid_word",
            "word_raw": word_part,
            "meaning": meaning_part,
        }
    return {"kind": "word", "word": norm, "meaning": meaning_part}


def _blank_item() -> dict:
    return {
        "kind": "skipped",
        "word": None,
        "word_raw": None,
        "meaning": "",
        "alt_meanings": [],
        "conflict": False,
        "text": None,
        "reason": "",
        "sources": [],
        "status": "pending",
        "reviewed_at": None,
        "review_note": "",
    }


def _item_from_class(cls: dict, line_no: int, raw_line: str) -> dict:
    item = _blank_item()
    item["kind"] = cls["kind"]
    item["sources"] = [{"line_no": line_no, "raw_line": _truncate_raw(raw_line)}]
    if cls["kind"] == "word":
        item["word"] = cls["word"]
        item["meaning"] = cls.get("meaning", "")
    elif cls["kind"] == "sentence":
        item["text"] = cls["text"]
    else:
        item["reason"] = cls.get("reason", "")
        item["word_raw"] = cls.get("word_raw")
        item["meaning"] = cls.get("meaning", "")
    return item


def _too_long_item(line_no: int, raw_line: str) -> dict:
    item = _blank_item()
    item["kind"] = "skipped"
    item["reason"] = "too_long"
    item["word_raw"] = _truncate_raw(raw_line.strip())
    item["sources"] = [{"line_no": line_no, "raw_line": _truncate_raw(raw_line)}]
    return item


def _parse_text(content: str, lines: list[str]) -> list[dict]:
    items: list[dict] = []
    for line_no, raw in enumerate(lines, start=1):
        if len(raw) > MAX_LINE_CHARS:
            items.append(_too_long_item(line_no, raw))
            continue
        stripped = raw.replace("\u3000", " ").strip()
        if not stripped:
            continue
        norm = stripped
        for src, dst in _FULLWIDTH.items():
            norm = norm.replace(src, dst)
        norm = norm.strip()
        for segment in _split_segments(norm):
            cls = _classify_segment(segment, norm)
            if cls is None:
                continue
            items.append(_item_from_class(cls, line_no, raw))
    return items


def _parse_csv(content: str, lines: list[str]) -> list[dict]:
    items: list[dict] = []
    header_checked = False
    try:
        reader = csv.reader(io.StringIO(content, newline=""))
        prev = 0
        for row in reader:
            start_line = prev + 1
            prev = reader.line_num
            if not row or all(not cell.strip() for cell in row):
                continue
            cells = [cell.strip() for cell in row]
            raw_first = lines[start_line - 1]
            # 表头识别必须先于「超长跳过」：第一条非空记录即使超长也消耗掉唯一一次表头识别机会，
            # 否则后续记录会被误判为表头（v4 §5.6；GPT 复审阻断项）。
            if not header_checked:
                header_checked = True
                col1 = cells[0].lower() if len(cells) > 0 else ""
                col2 = cells[1].lower() if len(cells) > 1 else ""
                if col1 in CSV_HEADER_COL1 and col2 in CSV_HEADER_COL2:
                    item = _blank_item()
                    item["kind"] = "skipped"
                    item["reason"] = "header"
                    item["word_raw"] = cells[0]
                    item["sources"] = [{"line_no": start_line, "raw_line": _truncate_raw(raw_first)}]
                    items.append(item)
                    continue
            if any(len(line) > MAX_LINE_CHARS for line in lines[start_line - 1:prev]):
                items.append(_too_long_item(start_line, raw_first))
                continue
            word_cell = cells[0] if cells else ""
            meaning = cells[1] if len(cells) > 1 else ""
            extra = cells[2] if len(cells) > 2 else ""
            if _SPLIT_WORD_RE.search(word_cell):
                cls = {
                    "kind": "needs_review",
                    "reason": "suspected_split_word",
                    "word_raw": word_cell,
                    "meaning": meaning,
                }
            elif not WORD_RE.fullmatch(word_cell.lower()):
                cls = {
                    "kind": "skipped",
                    "reason": "invalid_word",
                    "word_raw": word_cell,
                    "meaning": meaning,
                }
            else:
                cls = {"kind": "word", "word": word_cell.lower(), "meaning": meaning}
            item = _item_from_class(cls, start_line, raw_first)
            if item["kind"] == "word" and extra:
                # 设计稿 §5.7：第 3 列只表示另一种释义，追加 alt_meanings 并置 conflict=true
                if extra != item["meaning"] and extra not in item["alt_meanings"]:
                    item["alt_meanings"].append(extra)
                item["conflict"] = True
            items.append(item)
    except csv.Error as exc:
        raise ReadingImportError("invalid_request", f"csv parse error: {exc}") from exc
    return items


def _merge_duplicates(items: list[dict]) -> list[dict]:
    """仅合并 kind=word；保留首次 item，来源按 line_no 升序去重，释义不同进 alt_meanings。"""
    merged: dict[str, dict] = {}
    out: list[dict] = []
    for item in items:
        if item["kind"] != "word":
            out.append(item)
            continue
        key = item["word"]
        first = merged.get(key)
        if first is None:
            merged[key] = item
            out.append(item)
            continue
        for src in item["sources"]:
            if src not in first["sources"]:
                first["sources"].append(src)
        first["sources"].sort(key=lambda s: s["line_no"])
        meaning = item.get("meaning", "")
        if meaning and meaning != first["meaning"] and meaning not in first["alt_meanings"]:
            first["alt_meanings"].append(meaning)
        for alt in item.get("alt_meanings", []):
            if alt and alt != first["meaning"] and alt not in first["alt_meanings"]:
                first["alt_meanings"].append(alt)
        if first["alt_meanings"]:
            first["conflict"] = True
    return out


def parse_content(content: str, fmt: str) -> tuple[list[dict], dict]:
    lines = content.splitlines()
    if len(lines) > MAX_LINES:
        raise ReadingImportError("import_too_large", "lines")
    if fmt == "csv":
        items = _parse_csv(content, lines)
    else:
        items = _parse_text(content, lines)
    items = _merge_duplicates(items)
    if len(items) > MAX_ITEMS:
        raise ReadingImportError("import_too_large", "items")
    stats = {
        "lines": len(lines),
        "word_items": sum(1 for i in items if i["kind"] == "word"),
        "needs_review_items": sum(1 for i in items if i["kind"] == "needs_review"),
        "sentence_items": sum(1 for i in items if i["kind"] == "sentence"),
        "skipped_items": sum(1 for i in items if i["kind"] == "skipped"),
    }
    return items, stats


# ---------------------------------------------------------------------------
# 存储校验与原子写
# ---------------------------------------------------------------------------

def _default_root() -> dict:
    return {"schema_version": SCHEMA_VERSION, "children": {}}


def _validate_item(item: object) -> None:
    if not isinstance(item, dict):
        raise _corrupt("item is not an object")
    if not isinstance(item.get("item_id"), str) or not ITEM_ID_RE.fullmatch(item["item_id"]):
        raise _corrupt("item_id invalid")
    if item.get("kind") not in KINDS:
        raise _corrupt("kind invalid")
    if item.get("status") not in STATUSES:
        raise _corrupt("status invalid")
    word = item.get("word")
    if item["kind"] == "word":
        if not isinstance(word, str) or not WORD_RE.fullmatch(word):
            raise _corrupt("word invalid")
    elif word is not None:
        raise _corrupt("word must be null for non-word items")
    word_raw = item.get("word_raw")
    if word_raw is not None and not isinstance(word_raw, str):
        raise _corrupt("word_raw invalid")
    if item["kind"] == "word" and word_raw is not None:
        raise _corrupt("word_raw must be null for word items")
    if not isinstance(item.get("meaning"), str):
        raise _corrupt("meaning invalid")
    alt = item.get("alt_meanings")
    if not isinstance(alt, list) or any(not isinstance(x, str) for x in alt):
        raise _corrupt("alt_meanings invalid")
    if not isinstance(item.get("conflict"), bool):
        raise _corrupt("conflict invalid")
    text = item.get("text")
    if text is not None and not isinstance(text, str):
        raise _corrupt("text invalid")
    if item["kind"] == "sentence" and not isinstance(text, str):
        raise _corrupt("sentence item requires text")
    if not isinstance(item.get("reason"), str):
        raise _corrupt("reason invalid")
    if item["reason"] and item["reason"] not in REASONS:
        raise _corrupt("reason unknown")
    sources = item.get("sources")
    if not isinstance(sources, list) or not sources:
        raise _corrupt("sources invalid")
    for src in sources:
        if not isinstance(src, dict):
            raise _corrupt("source is not an object")
        if not _is_int(src.get("line_no")) or src["line_no"] < 1:
            raise _corrupt("source line_no invalid")
        if not isinstance(src.get("raw_line"), str):
            raise _corrupt("source raw_line invalid")
        if len(src["raw_line"]) > RAW_LINE_MAX + 1:
            raise _corrupt("source raw_line too long")
    reviewed_at = item.get("reviewed_at")
    if reviewed_at is not None and not isinstance(reviewed_at, str):
        raise _corrupt("reviewed_at invalid")
    if not isinstance(item.get("review_note"), str):
        raise _corrupt("review_note invalid")


def _validate_import(record: object, key: str) -> None:
    if not isinstance(record, dict):
        raise _corrupt("import is not an object")
    if record.get("import_id") != key:
        raise _corrupt("import_id does not match its key")
    if not isinstance(record.get("import_id"), str) or not IMPORT_ID_RE.fullmatch(record["import_id"]):
        raise _corrupt("import_id invalid")
    if not isinstance(record.get("child_id"), str) or not CHILD_ID_RE.fullmatch(record["child_id"]):
        raise _corrupt("child_id invalid")
    if not isinstance(record.get("filename"), str) or not record["filename"]:
        raise _corrupt("filename invalid")
    if record.get("format") not in FORMATS:
        raise _corrupt("format invalid")
    if not isinstance(record.get("content_sha256"), str) or len(record["content_sha256"]) != 64:
        raise _corrupt("content_sha256 invalid")
    if not _is_int(record.get("content_chars")) or record["content_chars"] < 0:
        raise _corrupt("content_chars invalid")
    if not _is_int(record.get("line_count")) or record["line_count"] < 0:
        raise _corrupt("line_count invalid")
    if not isinstance(record.get("created_at"), str) or not record["created_at"]:
        raise _corrupt("created_at invalid")
    stats = record.get("stats")
    if not isinstance(stats, dict):
        raise _corrupt("stats invalid")
    for name in ("lines", "word_items", "needs_review_items", "sentence_items", "skipped_items"):
        if not _is_int(stats.get(name)) or stats[name] < 0:
            raise _corrupt(f"stats.{name} invalid")
    items = record.get("items")
    if not isinstance(items, list):
        raise _corrupt("items invalid")
    seen_ids: set[str] = set()
    for item in items:
        _validate_item(item)
        if item["item_id"] in seen_ids:
            raise _corrupt("duplicate item_id")
        seen_ids.add(item["item_id"])


def _validate_root(data: object) -> dict:
    if not isinstance(data, dict):
        raise _corrupt("root is not an object")
    if isinstance(data.get("schema_version"), bool) or data.get("schema_version") != SCHEMA_VERSION:
        raise _corrupt("unsupported or missing schema_version")
    children = data.get("children")
    if not isinstance(children, dict):
        raise _corrupt("children is not an object")
    for child_id, bucket in children.items():
        if not isinstance(child_id, str) or not CHILD_ID_RE.fullmatch(child_id):
            raise _corrupt("child bucket key invalid")
        if not isinstance(bucket, dict):
            raise _corrupt("child bucket is not an object")
        imports = bucket.get("imports")
        if not isinstance(imports, dict):
            raise _corrupt("imports is not an object")
        for key, record in imports.items():
            if not isinstance(key, str):
                raise _corrupt("import key invalid")
            _validate_import(record, key)
            if record["child_id"] != child_id:
                raise _corrupt("import child_id does not match its bucket")
    return data


def load_imports(path: str | Path) -> dict:
    """文件不存在返回空骨架（不落盘）；存在但损坏抛 import_corrupt 且不改文件。"""
    path = Path(path)
    if not path.exists():
        return _default_root()
    try:
        raw = path.read_text(encoding="utf-8")
        data = json.loads(raw)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise _corrupt(str(exc)) from exc
    return _validate_root(data)


def _atomic_write(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = None
    tmp_name = None
    try:
        fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fp:
            fd = None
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
        if isinstance(exc, ReadingImportError):
            raise
        raise ReadingImportError("import_write_failed", str(exc)) from exc


def _bucket(data: dict, child_id: str, *, create: bool) -> dict | None:
    children = data["children"]
    bucket = children.get(child_id)
    if bucket is None:
        if not create:
            return None
        bucket = {"imports": {}}
        children[child_id] = bucket
    return bucket


# ---------------------------------------------------------------------------
# 存储与业务操作
# ---------------------------------------------------------------------------

class ImportStore:
    """单文件导入草稿存储；所有读写经模块级 RLock，写入为临时文件 + os.replace。"""

    def __init__(self, path: str | Path):
        self.path = Path(path)

    # -- 读 ---------------------------------------------------------------
    def list_imports(self, child_id: str = DEFAULT_CHILD_ID) -> list[dict]:
        validate_child_id(child_id)
        with _LOCK:
            data = load_imports(self.path)
            bucket = _bucket(data, child_id, create=False)
            if not bucket:
                return []
            out = []
            for record in bucket["imports"].values():
                out.append({
                    "import_id": record["import_id"],
                    "filename": record["filename"],
                    "format": record["format"],
                    "created_at": record["created_at"],
                    "stats": copy.deepcopy(record["stats"]),
                    "item_count": len(record["items"]),
                })
            out.sort(key=lambda r: (str(r["created_at"]), str(r["import_id"])), reverse=True)
            return out

    def get_import(self, child_id: str, import_id: str) -> dict | None:
        validate_child_id(child_id)
        if not isinstance(import_id, str) or not IMPORT_ID_RE.fullmatch(import_id):
            raise ReadingImportError("invalid_request", "import_id")
        with _LOCK:
            data = load_imports(self.path)
            bucket = _bucket(data, child_id, create=False)
            if not bucket:
                return None
            record = bucket["imports"].get(import_id)
            if record is None:
                return None
            return copy.deepcopy(record)

    # -- 写 ---------------------------------------------------------------
    def create_import(
        self,
        child_id: str,
        filename: object,
        content: object,
        raw_format: object = None,
        now: datetime | None = None,
    ) -> tuple[dict, bool]:
        validate_child_id(child_id)
        filename = validate_filename(filename)
        content = validate_content(content)
        fmt = resolve_format(filename, raw_format)
        import_id = compute_import_id(child_id, filename, fmt, content)
        with _LOCK:
            data = load_imports(self.path)
            bucket = _bucket(data, child_id, create=False)
            if bucket is not None and import_id in bucket["imports"]:
                # 幂等命中：返回既有 import，不重置任何审核状态
                return copy.deepcopy(bucket["imports"][import_id]), False
            items, stats = parse_content(content, fmt)
            record = {
                "import_id": import_id,
                "child_id": child_id,
                "filename": filename,
                "format": fmt,
                "content_sha256": compute_content_sha256(content),
                "content_chars": len(content),
                "line_count": len(content.splitlines()),
                "created_at": _now_iso(now),
                "stats": stats,
                "items": [],
            }
            for seq, item in enumerate(items, start=1):
                item["item_id"] = f"{import_id}:{seq:04d}"
                record["items"].append(item)
            bucket = _bucket(data, child_id, create=True)
            bucket["imports"][import_id] = record
            _atomic_write(self.path, data)
            return copy.deepcopy(record), True

    def review_item(
        self,
        child_id: str,
        import_id: str,
        item_id: str,
        decision: object,
        note: object = None,
        now: datetime | None = None,
    ) -> dict:
        validate_child_id(child_id)
        if not isinstance(import_id, str) or not IMPORT_ID_RE.fullmatch(import_id):
            raise ReadingImportError("invalid_request", "import_id")
        if not isinstance(item_id, str) or not ITEM_ID_RE.fullmatch(item_id):
            raise ReadingImportError("invalid_request", "item_id")
        if not isinstance(decision, str) or decision not in DECISIONS:
            raise ReadingImportError("invalid_request", "decision")
        if note is not None and not isinstance(note, str):
            raise ReadingImportError("invalid_request", "note")
        with _LOCK:
            data = load_imports(self.path)
            bucket = _bucket(data, child_id, create=False)
            record = bucket["imports"].get(import_id) if bucket else None
            if record is None:
                raise ReadingImportError("import_not_found", import_id)
            target = None
            for item in record["items"]:
                if item["item_id"] == item_id:
                    target = item
                    break
            if target is None:
                raise ReadingImportError("item_not_found", item_id)
            current = target["status"]
            if current == decision:
                # 同状态重复审核完全幂等：不写文件、不改任何字段
                return copy.deepcopy(target)
            if current in ("approved", "rejected"):
                raise ReadingImportError("import_state_conflict", f"{current} -> {decision}")
            target["status"] = decision
            target["reviewed_at"] = _now_iso(now)
            if note:
                target["review_note"] = note
            _atomic_write(self.path, data)
            return copy.deepcopy(target)

    def export_candidates(
        self,
        child_id: str,
        export_path: str | Path | None = None,
        now: datetime | None = None,
    ) -> dict:
        validate_child_id(child_id)
        with _LOCK:
            data = load_imports(self.path)
            bucket = _bucket(data, child_id, create=False)
            entries: list[dict] = []
            if bucket:
                for record in bucket["imports"].values():
                    for item in record["items"]:
                        # 导出时再次校验当前状态；只导出 approved + word
                        if item["status"] != "approved" or item["kind"] != "word":
                            continue
                        entries.append({
                            "item_id": item["item_id"],
                            "import_id": record["import_id"],
                            "filename": record["filename"],
                            "word": item["word"],
                            "meaning": item["meaning"],
                            "alt_meanings": list(item["alt_meanings"]),
                            "conflict": item["conflict"],
                            "sources": copy.deepcopy(item["sources"]),
                            "cross_import_duplicates": False,
                        })
            entries.sort(key=lambda e: e["item_id"])
            word_imports: dict[str, set[str]] = {}
            for entry in entries:
                word_imports.setdefault(entry["word"], set()).add(entry["import_id"])
            for entry in entries:
                if len(word_imports[entry["word"]]) > 1:
                    entry["cross_import_duplicates"] = True
            canonical = json.dumps(entries, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
            export_hash = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
            payload = {
                "schema_version": SCHEMA_VERSION,
                "export_kind": "parent_import_review",
                "not_kb_written": True,
                "not_pending_written": True,
                "child_id": child_id,
                "exported_at": _now_iso(now),
                "export_hash": export_hash,
                "entries": entries,
            }
            path = Path(export_path) if export_path is not None else (
                self.path.parent / f"reading_import_candidates_{child_id}.json"
            )
            _atomic_write(path, payload)
            return {
                "child_id": child_id,
                "export_path": str(path),
                "entry_count": len(entries),
                "export_hash": export_hash,
            }
