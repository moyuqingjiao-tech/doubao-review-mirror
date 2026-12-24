"""阶段2·阶段2（三国演义英语阅读）D2-1：白名单、属格处理与数据骨架。

本文件只负责 D2-1 已冻结的范围：
- scene_glossary.json 的加载与结构校验；
- 按 scene_id 生成程序托管的专有名词白名单（含 's / ' 属格变体）；
- 文本中的白名单专名遮蔽（mask）与边界检查调用；
- 阅读模块独立数据文件的结构定义与安全初始化。

重要约束：
- 不修改阶段1（知识底座/单词训练）的任何代码与数据文件；
- 不接受外部（尤其 LLM）传入 new_words；白名单只由程序从 scene_glossary.json 注入；
- 仅为纯文本阅读，不处理 TTS/口语。
"""

from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path

READING_SCHEMA_VERSION = 1
DEFAULT_GLOSSARY_PATH = Path(__file__).with_name("scene_glossary.json")
DEFAULT_CONFIG_PATH = Path(__file__).with_name("reading_config.json")
DEFAULT_STORIES_PATH = Path(__file__).with_name("reading_stories.json")
DEFAULT_PROGRESS_PATH = Path(__file__).with_name("reading_progress.json")
DEFAULT_PENDING_PATH = Path(__file__).with_name("reading_pending_words.json")

TOKEN_RE = re.compile(r"[A-Za-z]+(?:'[A-Za-z]+)?")
WORD_BOUNDARY_LEFT = r"(?<![A-Za-z])"
WORD_BOUNDARY_RIGHT = r"(?![A-Za-z])"


class SceneGlossaryError(ValueError):
    """场景白名单数据不合法。"""


def _normalize_apostrophes(text: str) -> str:
    return text.replace("\u2019", "'").replace("\u2018", "'")


# ---------------------------------------------------------------------------
# scene_glossary.json
# ---------------------------------------------------------------------------

def load_scene_glossary(path: str | Path = DEFAULT_GLOSSARY_PATH) -> dict:
    p = Path(path)
    if not p.exists():
        raise SceneGlossaryError(f"缺少场景白名单文件：{p}")
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise SceneGlossaryError(f"场景白名单不是合法 JSON：{exc}") from exc
    validate_scene_glossary(data)
    return data


def validate_scene_glossary(data: dict) -> None:
    if not isinstance(data, dict):
        raise SceneGlossaryError("场景白名单顶层必须是对象")
    if data.get("schema_version") != READING_SCHEMA_VERSION:
        raise SceneGlossaryError("场景白名单 schema_version 必须为 1")
    scenes = data.get("scenes")
    if not isinstance(scenes, dict) or not scenes:
        raise SceneGlossaryError("scenes 必须是非空对象")

    for scene_id, scene in scenes.items():
        if not isinstance(scene_id, str) or not re.fullmatch(r"[a-z][a-z0-9_]*", scene_id):
            raise SceneGlossaryError(f"非法 scene_id：{scene_id!r}")
        if not isinstance(scene, dict) or not scene.get("title_zh"):
            raise SceneGlossaryError(f"{scene_id} 缺少 title_zh")

        seen_surfaces: dict[str, str] = {}
        for bucket in ("characters", "places"):
            entries = scene.get(bucket)
            if not isinstance(entries, list):
                raise SceneGlossaryError(f"{scene_id}.{bucket} 必须是列表")
            for entry in entries:
                if not isinstance(entry, dict):
                    raise SceneGlossaryError(f"{scene_id}.{bucket} 条目必须是对象")
                canonical = entry.get("canonical")
                meaning = entry.get("zh")
                aliases = entry.get("aliases", [])
                if not isinstance(canonical, str) or not canonical.strip():
                    raise SceneGlossaryError(f"{scene_id}.{bucket} 缺少 canonical")
                if not isinstance(meaning, str) or not meaning.strip():
                    raise SceneGlossaryError(f"{scene_id}.{bucket}.{canonical} 缺少中文释义 zh")
                if not isinstance(aliases, list) or any(
                    not isinstance(a, str) or not a.strip() for a in aliases
                ):
                    raise SceneGlossaryError(f"{scene_id}.{bucket}.{canonical} 的 aliases 必须是字符串列表")
                # 同一场景内，一个写法只能对应一个实体，避免歧义。
                for surface in [canonical, *aliases]:
                    key = surface.strip().casefold()
                    if key in seen_surfaces and seen_surfaces[key] != canonical:
                        raise SceneGlossaryError(
                            f"{scene_id} 中写法 {surface!r} 同时属于 {seen_surfaces[key]} 和 {canonical}"
                        )
                    seen_surfaces[key] = canonical


def get_scene(glossary: dict, scene_id: str) -> dict:
    scenes = glossary.get("scenes", {})
    if scene_id not in scenes:
        raise SceneGlossaryError(f"未知 scene_id：{scene_id}")
    return scenes[scene_id]


# ---------------------------------------------------------------------------
# 白名单与属格
# ---------------------------------------------------------------------------

def _possessive_variants(base: str) -> list[str]:
    """程序生成属格变体：Liu Bei -> Liu Bei's；以 s 结尾同时允许 s'。"""
    variants = [f"{base}'s"]
    if base[-1:].lower() == "s":
        variants.append(f"{base}'")
    return variants


def allowed_names(glossary: dict, scene_id: str) -> dict[str, dict]:
    """返回该场景允许的专名写法 -> 元信息（含程序生成的属格变体）。"""
    scene = get_scene(glossary, scene_id)
    result: dict[str, dict] = {}
    for bucket, kind in (("characters", "character"), ("places", "place")):
        for entry in scene.get(bucket, []):
            canonical = entry["canonical"].strip()
            zh = entry["zh"].strip()
            surfaces = [canonical, *[a.strip() for a in entry.get("aliases", [])]]
            for base in surfaces:
                variants = [(base, False), *[(p, True) for p in _possessive_variants(base)]]
                for surface, possessive in variants:
                    key = surface.casefold()
                    if key not in result:
                        result[key] = {
                            "surface": surface,
                            "canonical": canonical,
                            "zh": zh,
                            "kind": kind,
                            "possessive": possessive,
                        }
    return result


def whitelist_new_words(glossary: dict, scene_id: str) -> dict[str, str]:
    """给 kb.check_text 用的 new_words 映射（仅程序内部组装，绝不由 LLM 提供）。"""
    return {meta["surface"]: meta["zh"] for meta in allowed_names(glossary, scene_id).values()}


def mask_whitelisted_names(text: str, glossary: dict, scene_id: str) -> dict:
    """把白名单专名（含属格）从文本中遮蔽，并返回命中记录。"""
    if not isinstance(text, str):
        raise TypeError("text 必须是字符串")
    work = _normalize_apostrophes(text)
    variants = allowed_names(glossary, scene_id)
    ordered = sorted(variants.values(), key=lambda m: (-len(m["surface"].split()), -len(m["surface"])))

    used: dict[str, dict] = {}
    for meta in ordered:
        surface = meta["surface"]
        pat = re.compile(WORD_BOUNDARY_LEFT + re.escape(surface) + WORD_BOUNDARY_RIGHT, re.IGNORECASE)
        count = len(pat.findall(work))
        if count:
            key = meta["canonical"].casefold()
            rec = used.setdefault(key, {
                "canonical": meta["canonical"],
                "zh": meta["zh"],
                "kind": meta["kind"],
                "count": 0,
                "possessive_count": 0,
                "surfaces": [],
            })
            rec["count"] += count
            if meta["possessive"]:
                rec["possessive_count"] += count
            if surface not in rec["surfaces"]:
                rec["surfaces"].append(surface)
            work = pat.sub(" ", work)

    return {
        "masked_text": work,
        "used_names": sorted(used.values(), key=lambda x: x["canonical"]),
    }


def find_unmatched_proper_nouns(text: str, glossary: dict, scene_id: str) -> list[dict]:
    """遮蔽白名单专名后，列出剩余首字母大写的 token（交由边界检查判定）。"""
    masked = mask_whitelisted_names(text, glossary, scene_id)["masked_text"]
    found: dict[str, dict] = {}
    for m in TOKEN_RE.finditer(masked):
        surface = m.group(0)
        if surface == "I" or not surface[:1].isupper():
            continue
        key = surface.casefold()
        rec = found.setdefault(key, {"word": surface, "count": 0})
        rec["count"] += 1
    return sorted(found.values(), key=lambda x: (-x["count"], x["word"]))


def check_with_whitelist(kb, text: str, glossary: dict, scene_id: str) -> dict:
    """阅读模块唯一的边界检查入口。

    - 不暴露 new_words 参数，LLM 无法注入自报新词；
    - 程序先用 scene_glossary 遮蔽白名单专名（含属格），再把剩余文本交给
      kb.check_text(masked_text)，因此未在白名单中的大写专名会作为 unknown_word 报出；
    - 返回结构在 kb.check_text 结果上增加 new_words_used（来自程序白名单命中）。
    """
    if not isinstance(text, str):
        raise TypeError("text 必须是字符串")
    masked = mask_whitelisted_names(text, glossary, scene_id)
    # 专名全部遮蔽后可能只剩标点/空白（例如选项 "Zhuge Liang."）。
    # 这种文本没有可交给 kb.check_text 的有效词汇 token，按空词汇边界合法处理；
    # 只要还存在普通词 token，就继续走原来的 kb.check_text 严格校验。
    if TOKEN_RE.search(masked["masked_text"]):
        report = kb.check_text(masked["masked_text"])
    else:
        report = {
            "ok": True,
            "word_count": 0,
            "distinct_words": 0,
            "unknown_words": [],
            "grammar_flags": [],
            "new_words_used": [],
        }
    # 保持与 kb.check_text 一致的基本字段，并把被遮蔽的专名按“新词使用”报告。
    report = dict(report)
    # kb.check_text 的 word_count 只统计被遮蔽后的内容词；阅读的 50–100 词应按原文计。
    original_tokens = TOKEN_RE.findall(_normalize_apostrophes(text))
    report["content_word_count"] = report["word_count"]
    report["word_count"] = len(original_tokens)
    report["distinct_words"] = len({t.casefold() for t in original_tokens})
    report["new_words_used"] = [
        {"word": u["canonical"], "meaning": u["zh"], "count": u["count"]}
        for u in masked["used_names"]
    ]
    report["name_matches"] = masked["used_names"]
    report["unmatched_proper_nouns"] = find_unmatched_proper_nouns(text, glossary, scene_id)
    return report


# ---------------------------------------------------------------------------
# 阅读模块数据结构（独立于阶段1）
# ---------------------------------------------------------------------------

READING_CONFIG_DEFAULTS = {
    "schema_version": READING_SCHEMA_VERSION,
    "story_min_words": 50,
    "story_max_words": 100,
    "questions_per_story": 3,
    "options_per_question": 3,
    "max_rewrites": 2,
    "max_attempts": 3,
    "timezone": "Asia/Shanghai",
}

# 数据文件骨架：缺省即用这些结构初始化；不得写阶段1的 progress/practice_log/training_config。
READING_FILE_SKELETONS = {
    "config": READING_CONFIG_DEFAULTS,
    "stories": {"schema_version": READING_SCHEMA_VERSION, "stories": {}},
    "progress": {"schema_version": READING_SCHEMA_VERSION, "children": {}},
    "pending_words": {"schema_version": READING_SCHEMA_VERSION, "words": {}},
}

STORY_FIELDS = (
    "story_id", "version", "scene_id", "title", "text", "word_count", "questions",
    "new_words", "check_report", "attempt_count", "status", "created_at",
)
QUESTION_FIELDS = ("question_id", "question", "options", "correct_option", "evidence")
PENDING_WORD_FIELDS = ("word", "scene_id", "source_sentence", "status", "first_seen_at")


class ReadingDataError(ValueError):
    """阅读模块数据结构不合法。"""


def validate_story_structure(story: dict) -> None:
    """D2-1 仅校验数据结构形状；完整语义校验留给 D2/D3。"""
    if not isinstance(story, dict):
        raise ReadingDataError("story 必须是对象")
    missing = [f for f in STORY_FIELDS if f not in story]
    if missing:
        raise ReadingDataError(f"story 缺少字段：{missing}")
    version = story.get("version")
    if isinstance(version, bool) or not isinstance(version, int) or version < 1:
        raise ReadingDataError("story.version 必须是正整数")
    qs = story.get("questions")
    if not isinstance(qs, list) or len(qs) != READING_CONFIG_DEFAULTS["questions_per_story"]:
        raise ReadingDataError("story.questions 必须恰好 3 道")
    seen_qids: set[str] = set()
    for q in qs:
        if not isinstance(q, dict):
            raise ReadingDataError("question 必须是对象")
        miss = [f for f in QUESTION_FIELDS if f not in q]
        if miss:
            raise ReadingDataError(f"question 缺少字段：{miss}")
        qid = q["question_id"]
        if not isinstance(qid, str) or not qid.strip():
            raise ReadingDataError("question_id 必须是非空字符串")
        if qid in seen_qids:
            raise ReadingDataError(f"question_id 重复：{qid}")
        seen_qids.add(qid)
        for field in ("question", "evidence"):
            if not isinstance(q[field], str) or not q[field].strip():
                raise ReadingDataError(f"{field} 必须是非空字符串")
        opts = q["options"]
        if not isinstance(opts, list) or len(opts) != READING_CONFIG_DEFAULTS["options_per_question"]:
            raise ReadingDataError("question.options 必须恰好是 3 个选项")
        if any(not isinstance(o, str) or not o.strip() for o in opts):
            raise ReadingDataError("question.options 的每个选项都必须是非空字符串")
        if len({o.strip() for o in opts}) != len(opts):
            raise ReadingDataError("question.options 必须互不相同")
        if q["correct_option"] not in opts:
            raise ReadingDataError("correct_option 必须存在于 options 中")


PENDING_WORD_STATUSES = {"pending", "approved_for_story", "approved_for_kb", "rejected"}
PENDING_SOURCE_TYPES = {
    "story", "question", "option",
    "failed_draft_story", "failed_draft_question", "failed_draft_option",
    "parent_manual",
}
PENDING_SOURCE_FIELDS = ("story_id", "story_version", "source_type", "source_sentence", "seen_at")
PENDING_RECORD_FIELDS = (
    "pending_id", "word", "scene_id", "sources", "story_id", "story_version",
    "source_sentence", "source_type", "status", "first_seen_at", "updated_at", "review_note",
)
PENDING_WORD_RE = re.compile(r"[a-z]+(?:'[a-z]+)?")


def _is_iso_text(value) -> bool:
    """真正解析 ISO8601，并要求带时区偏移（冻结设计 2.1）。"""
    if not isinstance(value, str) or not value.strip():
        return False
    try:
        dt = datetime.fromisoformat(value.strip())
    except ValueError:
        return False
    return dt.tzinfo is not None and dt.utcoffset() is not None


def _validate_pending_source(src: dict) -> None:
    if not isinstance(src, dict):
        raise ReadingDataError("pending source 必须是对象")
    miss = [f for f in PENDING_SOURCE_FIELDS if f not in src]
    if miss:
        raise ReadingDataError(f"pending source 缺少字段：{miss}")
    if src["story_id"] is not None and (not isinstance(src["story_id"], str) or not src["story_id"].strip()):
        raise ReadingDataError("pending source.story_id 必须是非空字符串或 null")
    ver = src["story_version"]
    if ver is not None and (isinstance(ver, bool) or not isinstance(ver, int) or ver < 1):
        raise ReadingDataError("pending source.story_version 必须是正整数或 null")
    source_type = src["source_type"]
    if not isinstance(source_type, str) or source_type not in PENDING_SOURCE_TYPES:
        raise ReadingDataError(f"非法 pending source_type：{source_type!r}")
    if not isinstance(src["source_sentence"], str) or not src["source_sentence"].strip():
        raise ReadingDataError("pending source.source_sentence 必须是非空字符串")
    if not _is_iso_text(src["seen_at"]):
        raise ReadingDataError("pending source.seen_at 必须是带时区的 ISO8601 时间")


def validate_pending_record(rec: dict) -> None:
    """D2-3 完整 pending 记录严格校验（store 读取/写入使用）。"""
    validate_pending_word_record(rec)
    miss = [f for f in PENDING_RECORD_FIELDS if f not in rec]
    if miss:
        raise ReadingDataError(f"pending 记录缺少字段：{miss}")
    word = rec["word"]
    if not isinstance(word, str) or not PENDING_WORD_RE.fullmatch(word):
        raise ReadingDataError("pending word 必须是规范化小写单词（[a-z]+(?:'[a-z]+)?）")
    scene_id = rec["scene_id"]
    if not isinstance(scene_id, str) or not re.fullmatch(r"[a-z][a-z0-9_]*", scene_id):
        raise ReadingDataError(f"非法 pending scene_id：{scene_id!r}")
    if rec["pending_id"] != f"{scene_id}:{word}":
        raise ReadingDataError("pending_id 必须等于 scene_id:word")
    sources = rec["sources"]
    if not isinstance(sources, list) or not sources:
        raise ReadingDataError("pending sources 必须是非空列表")
    for src in sources:
        _validate_pending_source(src)
    first = sources[0]
    for f in ("story_id", "story_version", "source_sentence", "source_type"):
        if rec[f] != first[f]:
            raise ReadingDataError(f"pending.{f} 必须与 sources[0].{f} 一致")
    for f in ("first_seen_at", "updated_at"):
        if not _is_iso_text(rec[f]):
            raise ReadingDataError(f"pending.{f} 必须是带时区的 ISO8601 时间")
    if not isinstance(rec["review_note"], str):
        raise ReadingDataError("pending.review_note 必须是字符串")


def validate_pending_word_record(rec: dict, *, strict: bool = False) -> None:
    if not isinstance(rec, dict):
        raise ReadingDataError("pending word 记录必须是对象")
    miss = [f for f in PENDING_WORD_FIELDS if f not in rec]
    if miss:
        raise ReadingDataError(f"pending word 缺少字段：{miss}")
    if not isinstance(rec["status"], str) or rec["status"] not in PENDING_WORD_STATUSES:
        raise ReadingDataError(f"非法 pending word 状态：{rec['status']!r}")
    # approved_for_kb 只表示家长批准进入显式导出流程，不等于 KB confirmed；
    # 本模块不得因此直接调用 kb.add_words() 或改写 KB 状态。
    if strict:
        validate_pending_record(rec)


def init_reading_files(directory: str | Path) -> dict[str, Path]:
    """仅在文件不存在时初始化阅读模块独立数据文件；已有文件不覆盖。"""
    d = Path(directory)
    d.mkdir(parents=True, exist_ok=True)
    paths = {
        "config": d / "reading_config.json",
        "stories": d / "reading_stories.json",
        "progress": d / "reading_progress.json",
        "pending_words": d / "reading_pending_words.json",
    }
    for key, path in paths.items():
        if not path.exists():
            path.write_text(
                json.dumps(READING_FILE_SKELETONS[key], ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
    return paths