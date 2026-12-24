"""第二阶段 F：学习报告（家长可读的学习小结）。

设计稿：PHASE2_F_DESIGN.md（v6，GPT 正式授权实现，授权基线固定 SHA
6edbc116d935af2e5ca0e10146c6c6c4336b952f）。

边界：
- 纯读派生：只读 reading_progress.json（经 reading_records）、reading_stories.json、
  reading_profile.json（经 reading_profile）、reading_explain_cache.json；
  绝不创建、修改任何文件；零 LLM、零外部资源；
- 不重新判分、不重新生成结果：只读持久化字段，不复用/不修改 attempt_view()；
- 不 import reading_server（避免循环依赖），STORY_ID_RE 与 CACHE_SCHEMA_VERSION 在本模块内定义，
  由验收断言与 reading_server.STORY_ID_RE / reading_explain.CACHE_SCHEMA_VERSION 完全一致；
- 不修改 reading_records.py / reading_explain.py / reading_profile.py 等冻结模块。
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import unquote

import reading_records
import reading_profile

REPORT_TZ = timezone(timedelta(hours=8))

# 与 reading_server.STORY_ID_RE 保持一致（验收断言）
STORY_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
CHILD_ID_RE = reading_records.CHILD_ID_RE
# 与 reading_explain.CACHE_SCHEMA_VERSION 保持一致（验收断言）
CACHE_SCHEMA_VERSION = 1

DAYS_MIN = 1
DAYS_MAX = 365
TOP_WORDS_LIMIT = 5

NOTE_UNDATED = "时间无效的记录不计入任何窗口统计，单列在 undated_attempts，且不受 days 影响"
NOTE_EXPLAIN = "查词与讲解为累计值，缓存无时间信息，不受 days 影响"
NOTE_STARS = "星星为累计值，不受 days 影响"

ERROR_MESSAGES = {
    "invalid_request": "这次请求有误，请重新选择时间范围。",
    "records_corrupt": "学习记录暂时无法读取，请联系家长。",
    "internal_error": "故事数据暂时无法读取，请联系家长。",
}


class ReportError(Exception):
    """报告错误；status/code 供服务层直接映射为安全 HTTP 错误。"""

    def __init__(self, status: int, code: str, message_zh: str | None = None):
        super().__init__(code)
        self.status = int(status)
        self.code = code
        self.message_zh = message_zh or ERROR_MESSAGES.get(code, "这次请求有误，请重新选择时间范围。")


# ---------------------------------------------------------------------------
# 入参校验
# ---------------------------------------------------------------------------

def validate_child_id(child_id: Any) -> str:
    if not isinstance(child_id, str) or not CHILD_ID_RE.fullmatch(child_id):
        raise ReportError(400, "invalid_request")
    return child_id


def parse_days(query: str) -> int | None:
    """从 query string 解析 days；缺省返回 None（全部）；非法一律 400。"""
    values: list[str] = []
    for part in (query or "").split("&"):
        if not part:
            continue
        key, _, value = part.partition("=")
        if key == "days":
            values.append(unquote(value))
    if not values:
        return None
    if len(values) > 1:
        raise ReportError(400, "invalid_request")
    raw = values[0]
    if not re.fullmatch(r"[0-9]+", raw):
        raise ReportError(400, "invalid_request")
    days = int(raw)
    if not (DAYS_MIN <= days <= DAYS_MAX):
        raise ReportError(400, "invalid_request")
    return days


# ---------------------------------------------------------------------------
# 记录与故事读取（严格校验，损坏即报错，不静默）
# ---------------------------------------------------------------------------

def _corrupt() -> ReportError:
    return ReportError(500, "records_corrupt")


def _non_negative_int(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return value


def _valid_story_key(record: dict) -> str:
    """故事身份与规范键校验；非法一律 records_corrupt，不降级。"""
    story_id = record.get("story_id")
    if not isinstance(story_id, str) or not STORY_ID_RE.fullmatch(story_id):
        raise _corrupt()
    version = record.get("story_version")
    if isinstance(version, bool) or not isinstance(version, int) or version < 1:
        raise _corrupt()
    canonical = f"{story_id}#v{version}"
    raw = record.get("story_key")
    if raw is None or raw == "":
        return canonical
    if not isinstance(raw, str):
        raise _corrupt()
    if raw != canonical:
        raise _corrupt()
    return canonical


def _validate_results(record: dict) -> list[dict]:
    results = record.get("results")
    if not isinstance(results, list):
        raise _corrupt()
    for item in results:
        if not isinstance(item, dict):
            raise _corrupt()
        if not isinstance(item.get("question_id"), str):
            raise _corrupt()
        if not isinstance(item.get("is_correct"), bool):
            raise _corrupt()
    return results


def _parse_time(value: Any) -> datetime | None:
    """有效时间 = 可解析且带时区偏移；解析后统一归一到 +08:00。"""
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(REPORT_TZ)


def _iso(value: datetime) -> str:
    return value.astimezone(REPORT_TZ).isoformat(timespec="seconds")


def _read_stories(path: str | Path) -> dict:
    """读故事元信息；文件不存在返回空；损坏或结构非法 → 500 internal_error。"""
    path = Path(path)
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        raise ReportError(500, "internal_error") from None
    if not isinstance(data, dict) or not isinstance(data.get("stories"), dict):
        raise ReportError(500, "internal_error")
    return data["stories"]


def _story_meta(stories: dict, story_key: str) -> dict | None:
    story = stories.get(story_key)
    return story if isinstance(story, dict) else None


def _question_text(story: dict | None, question_id: str) -> str | None:
    if not isinstance(story, dict):
        return None
    questions = story.get("questions")
    if not isinstance(questions, list):
        return None
    for q in questions:
        if isinstance(q, dict) and q.get("question_id") == question_id:
            text = q.get("question")
            return text if isinstance(text, str) else None
    return None


def _text_or_none(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


# ---------------------------------------------------------------------------
# 讲解缓存（只读解析；损坏只降级 explain 段，不改文件）
# ---------------------------------------------------------------------------

def _explain_unavailable() -> dict:
    return {
        "available": False,
        "reason": "explain_cache_corrupt",
        "note": NOTE_EXPLAIN,
        "word_lookups": None,
        "sentence_explains": None,
        "top_words": None,
        "ignored_keys": None,
    }


def _read_explain_entries(path: str | Path) -> dict | None:
    """返回 entries；文件不存在返回 {}；损坏返回 None。"""
    path = Path(path)
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict):
        return None
    version = data.get("schema_version")
    if isinstance(version, bool) or version != CACHE_SCHEMA_VERSION:
        return None
    entries = data.get("entries")
    if not isinstance(entries, dict):
        return None
    for key, value in entries.items():
        if not isinstance(key, str) or not isinstance(value, dict):
            return None
    return entries


def _positive_digit(value: str) -> bool:
    return value.isdigit() and int(value) >= 1


def _explain_stats(entries: dict, child_id: str) -> dict:
    w_prefix = f"w:{child_id}:"
    s_prefix = f"s:{child_id}:"
    word_lookups = 0
    sentence_explains = 0
    ignored = 0
    words: dict[str, int] = {}
    for key in entries:
        if key.startswith(w_prefix):
            parts = key[len(w_prefix):].rsplit(":", 3)
            if len(parts) != 4:
                ignored += 1
                continue
            story_id, version, idx, word = parts
            if not story_id or not _positive_digit(version) or not idx.isdigit() or not word.strip():
                ignored += 1
                continue
            word_lookups += 1
            norm = word.strip().casefold()
            words[norm] = words.get(norm, 0) + 1
        elif key.startswith(s_prefix):
            parts = key[len(s_prefix):].rsplit(":", 2)
            if len(parts) != 3:
                ignored += 1
                continue
            story_id, version, idx = parts
            if not story_id or not _positive_digit(version) or not idx.isdigit():
                ignored += 1
                continue
            sentence_explains += 1
        # 其他 child 的键：完全忽略（不计入任何统计，也不计入 ignored_keys）
    top = sorted(words.items(), key=lambda kv: (-kv[1], kv[0]))[:TOP_WORDS_LIMIT]
    return {
        "available": True,
        "reason": "",
        "note": NOTE_EXPLAIN,
        "word_lookups": word_lookups,
        "sentence_explains": sentence_explains,
        "top_words": [{"word": w, "count": c} for w, c in top],
        "ignored_keys": ignored,
    }


# ---------------------------------------------------------------------------
# 报告主体
# ---------------------------------------------------------------------------

def build_report(*, record_store: reading_records.ReadingRecordStore,
                 profile_store: reading_profile.ProfileStore,
                 stories_path: str | Path,
                 explain_cache_path: str | Path,
                 child_id: str,
                 days: int | None = None,
                 now: datetime | None = None) -> dict:
    child_id = validate_child_id(child_id)
    if days is not None:
        if isinstance(days, bool) or not isinstance(days, int) or not (DAYS_MIN <= days <= DAYS_MAX):
            raise ReportError(400, "invalid_request")
    if now is None:
        now = datetime.now(REPORT_TZ)
    elif isinstance(now, datetime):
        now = now.replace(tzinfo=REPORT_TZ) if now.tzinfo is None else now.astimezone(REPORT_TZ)
    else:
        raise ReportError(400, "invalid_request")
    since = now - timedelta(days=days) if days is not None else None

    try:
        records = record_store.list_attempts(child_id=child_id)
    except reading_records.ReadingRecordsError:
        raise _corrupt() from None

    stories = _read_stories(stories_path)

    undated_attempts = 0
    future_attempts = 0
    attempts = 0
    correct = 0
    total = 0
    last_dt: datetime | None = None
    daily: dict[str, dict[str, int]] = {}
    per_story: dict[str, dict] = {}
    wrong: dict[tuple[str, str], dict] = {}

    for record in records:
        if not isinstance(record, dict):
            raise _corrupt()
        score = _non_negative_int(record.get("score"))
        q_total = _non_negative_int(record.get("total"))
        if score is None or q_total is None:
            raise _corrupt()
        results = _validate_results(record)
        story_key = _valid_story_key(record)

        dt = _parse_time(record.get("submitted_at"))
        if dt is None:
            undated_attempts += 1
            continue
        if since is not None and dt < since:
            continue
        if dt > now:
            future_attempts += 1

        attempts += 1
        correct += score
        total += q_total
        if last_dt is None or dt > last_dt:
            last_dt = dt

        date_key = dt.date().isoformat()
        bucket = daily.setdefault(date_key, {"attempts": 0, "correct": 0, "total": 0})
        bucket["attempts"] += 1
        bucket["correct"] += score
        bucket["total"] += q_total

        story = _story_meta(stories, story_key)
        entry = per_story.get(story_key)
        if entry is None:
            entry = {
                "story_key": story_key,
                "attempts": 0,
                "best_score": score,
                "last_score": score,
                "total": q_total,
                "first_dt": dt,
                "last_dt": dt,
                "story_title": _text_or_none(record.get("story_title")),
                "scene_id": _text_or_none(record.get("scene_id")),
                "story": story,
            }
            per_story[story_key] = entry
        entry["attempts"] += 1
        entry["best_score"] = max(entry["best_score"], score)
        if dt >= entry["last_dt"]:
            entry["last_dt"] = dt
            entry["last_score"] = score
            entry["total"] = q_total
        if dt < entry["first_dt"]:
            entry["first_dt"] = dt
        if entry["story_title"] is None and isinstance(story, dict):
            entry["story_title"] = _text_or_none(story.get("title"))
        if entry["scene_id"] is None and isinstance(story, dict):
            entry["scene_id"] = _text_or_none(story.get("scene_id"))
        if entry["story"] is None:
            entry["story"] = story

        for item in results:
            qid = item["question_id"]
            key = (story_key, qid)
            w = wrong.get(key)
            if w is None:
                w = {
                    "story_key": story_key,
                    "question_id": qid,
                    "wrong_count": 0,
                    "answered_count": 0,
                    "last_dt": dt,
                    "last_selected_option": None,
                    "correct_option": None,
                    "question_text": _question_text(story, qid),
                }
                wrong[key] = w
            w["answered_count"] += 1
            if item["is_correct"] is False:
                w["wrong_count"] += 1
            if dt >= w["last_dt"]:
                w["last_dt"] = dt
                sel = item.get("selected_option")
                cor = item.get("correct_option")
                w["last_selected_option"] = sel if isinstance(sel, str) else None
                w["correct_option"] = cor if isinstance(cor, str) else None
            if w["question_text"] is None:
                w["question_text"] = _question_text(story, qid)

    # 故事明细与词数（word_count 只来自故事版本元信息）
    partial = False
    words_read = 0
    stories_out: list[dict] = []
    for entry in per_story.values():
        story = entry["story"]
        word_count = _non_negative_int(story.get("word_count")) if isinstance(story, dict) else None
        if word_count is None:
            partial = True
        else:
            words_read += word_count
        stories_out.append({
            "story_key": entry["story_key"],
            "story_title": entry["story_title"],
            "scene_id": entry["scene_id"],
            "attempts": entry["attempts"],
            "best_score": entry["best_score"],
            "last_score": entry["last_score"],
            "total": entry["total"],
            "first_submitted_at": _iso(entry["first_dt"]),
            "last_submitted_at": _iso(entry["last_dt"]),
            "word_count": word_count,
        })
    stories_out.sort(key=lambda s: (s["last_submitted_at"], s["story_key"]), reverse=True)

    wrong_out = [
        {
            "story_key": w["story_key"],
            "question_id": w["question_id"],
            "question_text": w["question_text"],
            "wrong_count": w["wrong_count"],
            "answered_count": w["answered_count"],
            "last_selected_option": w["last_selected_option"],
            "correct_option": w["correct_option"],
        }
        for w in wrong.values()
        if w["wrong_count"] > 0
    ]
    wrong_out.sort(key=lambda w: (-w["wrong_count"], -w["answered_count"], w["story_key"], w["question_id"]))

    daily_out = [
        {"date": date, "attempts": v["attempts"], "correct": v["correct"], "total": v["total"]}
        for date, v in sorted(daily.items())
    ]

    entries = _read_explain_entries(explain_cache_path)
    explain = _explain_unavailable() if entries is None else _explain_stats(entries, child_id)

    try:
        profile = reading_profile.build_view(profile_store, record_store, child_id)
    except reading_profile.ProfileError:
        raise
    profile_out = {
        "avatar_id": profile.get("avatar_id"),
        "theme_id": profile.get("theme_id"),
        "companion_id": profile.get("companion_id"),
        "stars": profile.get("stars"),
        "star_rule": profile.get("star_rule"),
    }

    return {
        "child_id": child_id,
        "window": {
            "days": days,
            "since": _iso(since) if since is not None else None,
            "until": _iso(now),
        },
        "notes": {
            "undated": NOTE_UNDATED,
            "explain": NOTE_EXPLAIN,
            "stars": NOTE_STARS,
        },
        "profile": profile_out,
        "overview": {
            "attempts": attempts,
            "correct": correct,
            "total": total,
            "accuracy": round(correct / total, 4) if total else None,
            "stories_read": len(per_story),
            "words_read": None if partial else words_read,
            "partial": partial,
            "last_submitted_at": _iso(last_dt) if last_dt is not None else None,
            "undated_attempts": undated_attempts,
            "future_attempts": future_attempts,
        },
        "daily": daily_out,
        "stories": stories_out,
        "wrong_questions": wrong_out,
        "explain": explain,
    }
