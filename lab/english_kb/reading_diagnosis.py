# -*- coding: utf-8 -*-
"""第二阶段 E：诊断与补弱 服务端薄封装。

设计基线：PHASE2_E_DESIGN.md v3（镜像固定 SHA eaf99f4f4a9b8a7a221315674c59fe1eb35291e7，GPT 已授权实现）。

边界（GPT 裁定）：
- 诊断严格只读：只读 progress.json 与 training_config.json，不创建 WordTrainer
  （WordTrainer.__init__ 会触发 _recover_pending_log 写盘）、不读 practice_log.jsonl、不写任何文件；
- 诊断与补弱的完整读改写都在调用方提供的同一把锁内完成（服务端复用 C 的 listening_lock，不新建、不改名）；
- 补弱出题与作答全部复用第一阶段 WordTrainer（mode="redo"），不复制判分与状态推进逻辑；
- 每日补弱额度由 E 自己落实（第一阶段 build_question/answer 的 redo 分支没有次数检查）；
- 幂等键 attempt_id 必须绑定 qid：同 attempt_id 不同 qid 一律 409 remedy_attempt_conflict 且不写盘；
- 响应一律白名单：不回 expected_answers、不回题目快照原文、不回路径或堆栈。
"""
from __future__ import annotations

import json
import re
import threading
from datetime import date, datetime, timedelta
from pathlib import Path
from urllib.parse import unquote

import kb
import training

BASE_DIR = Path(__file__).resolve().parent

ATTEMPT_ID_RE = re.compile(r"^[A-Za-z0-9_-]{8,64}$")
_DAYS_RE = re.compile(r"^\d{1,4}$")
WORD_ID_MAX_LEN = 64
MAX_ANSWER_LEN = 200
WEAK_ACCURACY = 0.6
MIN_SAMPLES = 5
DEFAULT_DAYS = 30
MIN_DAYS = 1
MAX_DAYS = 365
OPTION_IDS = {"A", "B", "C", "D"}
OPTION_QUESTION_TYPE = "audio_choice"
FALLBACK_ORDER = ("zh_to_en", "en_to_zh", "audio_choice", "cloze")


class DiagnosisError(Exception):
    """稳定错误码：不向外泄漏堆栈。"""

    def __init__(self, status: int, code: str):
        super().__init__(code)
        self.status = int(status)
        self.code = code


def parse_days(query: str, *, code: str = "diagnosis_invalid_request") -> int:
    """从 URL query 解析 days（1–365，默认 30）；非法一律 400。"""
    raw = None
    for part in (query or "").split("&"):
        if part.startswith("days="):
            raw = unquote(part[len("days="):])
            break
    if raw is None or raw == "":
        return DEFAULT_DAYS
    if not _DAYS_RE.fullmatch(raw):
        raise DiagnosisError(400, code)
    days = int(raw)
    if days < MIN_DAYS or days > MAX_DAYS:
        raise DiagnosisError(400, code)
    return days


def _as_int(value, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _parse_date(value):
    if not isinstance(value, str) or not value:
        return None
    try:
        return date.fromisoformat(value[:10])
    except ValueError:
        return None


def _read_json(path: Path, code: str):
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except (OSError, UnicodeDecodeError):
        raise DiagnosisError(500, code) from None
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        raise DiagnosisError(500, code) from None


def _empty_ns() -> dict:
    return {"words": {}, "daily": {}, "attempts": {}, "sessions": {}, "questions": {}}


class _ReadOnlyTrainability:
    """只读可训练性判定：直接复用第一阶段 WordTrainer 的纯判定方法。

    不构造 WordTrainer（其 __init__ 会做跨文件恢复并可能写盘），只提供只读宿主对象，
    因此既不复制判定逻辑，也不产生任何写副作用。
    """

    is_confirmed = training.WordTrainer.is_confirmed
    has_verified_meaning = training.WordTrainer.has_verified_meaning
    is_trainable = training.WordTrainer.is_trainable

    def __init__(self, kb_obj, meanings):
        self.kb = kb_obj
        self.meanings = meanings


def public_word_state(state: dict) -> dict:
    state = state if isinstance(state, dict) else {}
    return {
        "wrong_count": _as_int(state.get("wrong_count")),
        "needs_redo": bool(state.get("needs_redo")),
        "status": state.get("status"),
        "total_attempts": _as_int(state.get("total_attempts")),
        "correct_attempts": _as_int(state.get("correct_attempts")),
    }


def public_question(question: dict, *, window_days: int, remedy: dict) -> dict:
    """取题响应白名单：题面、选项、朗读文本与额度；绝不回 correct_option_id / expected_answers。"""
    options = []
    for opt in question.get("options") or []:
        if isinstance(opt, dict) and isinstance(opt.get("id"), str) and isinstance(opt.get("text"), str):
            options.append({"id": opt["id"], "text": opt["text"]})
    qtype = question.get("question_type")
    return {
        "qid": question.get("qid"),
        "word_id": question.get("word_id"),
        "question_type": qtype,
        "prompt": question.get("prompt"),
        "options": options,
        "audio_text": question.get("audio_text") if qtype == OPTION_QUESTION_TYPE else None,
        "window_days": int(window_days),
        "remedy": dict(remedy),
    }


def public_result(record: dict, *, duplicate: bool, word_state: dict, remedy: dict) -> dict:
    """作答响应白名单：对错、正确选项、幂等标记、更新后的单词弱项状态与额度。"""
    return {
        "attempt_id": record.get("attempt_id"),
        "qid": record.get("qid"),
        "word_id": record.get("word_id"),
        "question_type": record.get("question_type"),
        "user_answer": record.get("user_answer"),
        "is_correct": bool(record.get("is_correct")),
        "correct_option_id": record.get("correct_option_id"),
        "duplicate": bool(duplicate),
        "word_state": dict(word_state),
        "remedy": dict(remedy),
    }


class DiagnosisService:
    """诊断（严格只读）与补弱（复用第一阶段 redo）薄封装。"""

    def __init__(self, *, kb_factory=None, meanings_path=None, progress_path=None,
                 log_path=None, config_path=None, lock=None, now_fn=None):
        self._kb_factory = kb_factory or kb.KnowledgeBase.from_seed
        self.meanings_path = Path(meanings_path) if meanings_path else BASE_DIR / "training_meanings.json"
        self.progress_path = Path(progress_path) if progress_path else BASE_DIR / "progress.json"
        self.log_path = Path(log_path) if log_path else BASE_DIR / "practice_log.jsonl"
        self.config_path = Path(config_path) if config_path else BASE_DIR / "training_config.json"
        # 锁必须覆盖共享 progress 的完整读改写，由调用方提供（服务端复用 C 的 listening_lock）
        self._lock = lock if lock is not None else threading.RLock()
        self._now_fn = now_fn
        self._kb = None

    # ---------------- 只读读取 ----------------
    def _kb_obj(self):
        if self._kb is None:
            self._kb = self._kb_factory()
        return self._kb

    def _config(self, code: str) -> dict:
        config = dict(training.DEFAULT_CONFIG)
        loaded = _read_json(self.config_path, code)
        if isinstance(loaded, dict):
            config.update(loaded)
        qtypes = config.get("question_types")
        if not isinstance(qtypes, list) or not qtypes or not all(isinstance(t, str) for t in qtypes):
            raise DiagnosisError(500, code)
        limit = _as_int(config.get("max_redo_per_day"), -1)
        if limit < 0:
            raise DiagnosisError(500, code)
        config["max_redo_per_day"] = limit
        return config

    def _progress(self, code: str) -> dict:
        data = _read_json(self.progress_path, code)
        if data is None:
            return {"children": {}}
        if not isinstance(data, dict) or not isinstance(data.get("children"), dict):
            raise DiagnosisError(500, code)
        return data

    def _ns(self, progress: dict, child_id: str, code: str) -> dict:
        ns = progress["children"].get(child_id)
        if ns is None:
            return _empty_ns()
        if not isinstance(ns, dict):
            raise DiagnosisError(500, code)
        out = _empty_ns()
        for key in ("words", "daily", "attempts", "sessions", "questions"):
            value = ns.get(key)
            if isinstance(value, dict):
                out[key] = value
            elif value is not None:
                raise DiagnosisError(500, code)
        return out

    def _meanings(self, code: str) -> dict:
        data = _read_json(self.meanings_path, code)
        if data is None:
            return {}
        if not isinstance(data, dict):
            raise DiagnosisError(500, code)
        return data

    def _probe(self, code: str) -> _ReadOnlyTrainability:
        return _ReadOnlyTrainability(self._kb_obj(), self._meanings(code))

    @staticmethod
    def _tz(config: dict, code: str):
        try:
            return training.load_timezone(str(config.get("timezone") or "Asia/Shanghai"))
        except Exception:
            raise DiagnosisError(500, code) from None

    def _today(self, config: dict, code: str):
        tz = self._tz(config, code)
        now = self._now_fn(tz) if self._now_fn is not None else datetime.now(tz)
        return training._today_of(now, tz), tz

    def _trainer(self, child_id: str) -> training.WordTrainer:
        # WordTrainer.__init__ 会做一次跨文件恢复（可能写 progress 与日志），只能在写路径且必须在锁内创建
        return training.WordTrainer(
            self._kb_obj(),
            meanings_path=self.meanings_path,
            progress_path=self.progress_path,
            log_path=self.log_path,
            config_path=self.config_path,
            child_id=child_id,
        )

    # ---------------- 派生统计 ----------------
    @staticmethod
    def _records(ns: dict) -> list:
        attempts = ns.get("attempts") or {}
        return [r for r in attempts.values() if isinstance(r, dict)]

    @staticmethod
    def _window_records(records: list, since, until) -> list:
        out = []
        for rec in records:
            day = _parse_date(rec.get("training_date"))
            if day is None or day < since or day > until:
                continue
            out.append(rec)
        return out

    @staticmethod
    def _quota_used(records: list, today) -> int:
        """当日已成功作答的 redo 次数（含第一阶段原有重练与 E 补弱）。

        attempts 是以 attempt_id 为键的 dict，每条记录只计一次；幂等重试不新增记录。
        """
        count = 0
        for rec in records:
            if rec.get("mode") != "redo":
                continue
            if _parse_date(rec.get("training_date")) == today:
                count += 1
        return count

    @staticmethod
    def _type_stats(window_records: list, qtypes: list) -> list:
        out = []
        for qt in qtypes:
            recs = [r for r in window_records if r.get("question_type") == qt]
            attempts = len(recs)
            correct = sum(1 for r in recs if bool(r.get("is_correct")))
            accuracy = round(correct / attempts, 4) if attempts else None
            sufficient = attempts >= MIN_SAMPLES
            weak = bool(sufficient and (correct / attempts) < WEAK_ACCURACY)
            out.append({
                "question_type": qt,
                "attempts": attempts,
                "correct": correct,
                "accuracy": accuracy,
                "sample_sufficient": sufficient,
                "weak": weak,
                "accuracy_scope": "window",
            })
        return out

    @staticmethod
    def _word_type_stats(window_records: list, word_id: str) -> dict:
        stats: dict = {}
        for rec in window_records:
            if str(rec.get("word_id") or "").lower() != word_id:
                continue
            qt = rec.get("question_type")
            if not isinstance(qt, str):
                continue
            bucket = stats.setdefault(qt, {"attempts": 0, "correct": 0})
            bucket["attempts"] += 1
            if bool(rec.get("is_correct")):
                bucket["correct"] += 1
        return stats

    @staticmethod
    def _word_item(word_id: str, st: dict, probe, *, reason: str | None = None) -> dict:
        total = _as_int(st.get("total_attempts"))
        correct = _as_int(st.get("correct_attempts"))
        item = {
            "word_id": str(word_id).lower(),
            "wrong_count": _as_int(st.get("wrong_count")),
            "needs_redo": bool(st.get("needs_redo")),
            "status": st.get("status"),
            "total_attempts": total,
            "correct_attempts": correct,
            "accuracy": round(correct / total, 4) if total > 0 else None,
            "last_wrong_date": st.get("last_wrong_date"),
            "due_date": st.get("due_date"),
            "trainable": bool(probe.is_trainable(str(word_id).lower())),
            "accuracy_scope": "cumulative",
        }
        if reason is not None:
            item["reason"] = reason
        return item

    def _weak_map(self, ns: dict, probe) -> dict:
        """弱词：needs_redo（即时，不受样本门槛限制）或 累计样本>=5 且正确率<0.6（统计）。"""
        out: dict = {}
        for word_id, st in (ns.get("words") or {}).items():
            if not isinstance(st, dict):
                continue
            needs_redo = bool(st.get("needs_redo"))
            total = _as_int(st.get("total_attempts"))
            correct = _as_int(st.get("correct_attempts"))
            reason = None
            if needs_redo:
                reason = "needs_redo"
            elif total >= MIN_SAMPLES and (correct / total) < WEAK_ACCURACY:
                reason = "low_accuracy"
            if reason is None:
                continue
            out[str(word_id).lower()] = self._word_item(word_id, st, probe, reason=reason)
        return out

    @staticmethod
    def _weak_sort_key(item: dict):
        return (
            0 if item.get("reason") == "needs_redo" else 1,
            item["accuracy"] if item["accuracy"] is not None else 2.0,
            -item["wrong_count"],
            item["word_id"],
        )

    def _wrong_book(self, ns: dict, probe) -> list:
        """错题本：保持第一阶段 wrong_count > 0 口径，与弱词列表不混同。"""
        items = []
        for word_id, st in (ns.get("words") or {}).items():
            if not isinstance(st, dict):
                continue
            if _as_int(st.get("wrong_count")) <= 0:
                continue
            items.append(self._word_item(word_id, st, probe))
        items.sort(key=lambda x: (-x["wrong_count"], x["word_id"]))
        return items

    # ---------------- 诊断（GET，严格只读） ----------------
    def diagnosis(self, child_id: str, *, days: int = DEFAULT_DAYS) -> dict:
        if not isinstance(days, int) or isinstance(days, bool) or days < MIN_DAYS or days > MAX_DAYS:
            raise DiagnosisError(400, "diagnosis_invalid_request")
        code = "diagnosis_data_corrupt"
        with self._lock:
            config = self._config(code)
            progress = self._progress(code)
            ns = self._ns(progress, child_id, code)
            today, _tz = self._today(config, code)
            since = today - timedelta(days=days - 1)
            probe = self._probe(code)
            records = self._records(ns)
            window = self._window_records(records, since, today)
            attempts = len(window)
            correct = sum(1 for r in window if bool(r.get("is_correct")))
            qtypes = list(config["question_types"])
            type_stats = self._type_stats(window, qtypes)
            weak_list = sorted(self._weak_map(ns, probe).values(), key=self._weak_sort_key)
            wrong_book = self._wrong_book(ns, probe)
            due_count = 0
            for word_id, st in (ns.get("words") or {}).items():
                if not isinstance(st, dict):
                    continue
                due = _parse_date(st.get("due_date"))
                if due is not None and due <= today and probe.is_trainable(str(word_id).lower()):
                    due_count += 1
            used = self._quota_used(records, today)
            limit = int(config["max_redo_per_day"])
            daily: dict = {}
            for rec in window:
                day = str(rec.get("training_date"))[:10]
                bucket = daily.setdefault(day, {"date": day, "attempts": 0, "correct": 0})
                bucket["attempts"] += 1
                if bool(rec.get("is_correct")):
                    bucket["correct"] += 1
            return {
                "child_id": child_id,
                "window": {
                    "days": days,
                    "since": since.isoformat(),
                    "until": today.isoformat(),
                    "timezone": str(config.get("timezone") or "Asia/Shanghai"),
                },
                "notes": {"word_accuracy_scope": "cumulative", "type_accuracy_scope": "window"},
                "overview": {
                    "attempts": attempts,
                    "correct": correct,
                    "accuracy": round(correct / attempts, 4) if attempts else None,
                    "practice_days": len({str(r.get("training_date"))[:10] for r in window}),
                    "wrong_word_count": len(wrong_book),
                    "weak_word_count": len(weak_list),
                    "due_review_count": due_count,
                    "remedy_used_today": used,
                    "remedy_limit": limit,
                    "remedy_remaining": max(0, limit - used),
                },
                "question_types": type_stats,
                "weak_words": weak_list,
                "wrong_book": wrong_book,
                "daily": [daily[k] for k in sorted(daily)],
            }

    # ---------------- 补弱取题（POST，写操作） ----------------
    def next_question(self, child_id: str, word_id, *, days: int = DEFAULT_DAYS) -> dict:
        if not isinstance(word_id, str) or not word_id.strip() or len(word_id) > WORD_ID_MAX_LEN:
            raise DiagnosisError(400, "remedy_invalid_request")
        if not isinstance(days, int) or isinstance(days, bool) or days < MIN_DAYS or days > MAX_DAYS:
            raise DiagnosisError(400, "remedy_invalid_request")
        word = word_id.strip().lower()
        code = "remedy_data_corrupt"
        with self._lock:
            config = self._config(code)
            progress = self._progress(code)
            ns = self._ns(progress, child_id, code)
            today, _tz = self._today(config, code)
            since = today - timedelta(days=days - 1)
            records = self._records(ns)
            used = self._quota_used(records, today)
            limit = int(config["max_redo_per_day"])
            if used >= limit:
                raise DiagnosisError(429, "remedy_limit_reached")
            probe = self._probe(code)
            if word not in self._weak_map(ns, probe):
                raise DiagnosisError(400, "remedy_not_weak_word")
            if not probe.is_trainable(word):
                raise DiagnosisError(400, "remedy_word_not_trainable")
            window = self._window_records(records, since, today)
            qtypes = list(config["question_types"])
            weak_types = [t["question_type"] for t in self._type_stats(window, qtypes) if t["weak"]]
            word_stats = self._word_type_stats(window, word)
            ranked = []
            for idx, qt in enumerate(weak_types):
                bucket = word_stats.get(qt)
                if not bucket or bucket["attempts"] < MIN_SAMPLES:
                    continue  # 无记录或样本不足：不凭空推断，跳过该题型
                ranked.append((bucket["correct"] / bucket["attempts"], idx, qt))
            ranked.sort()
            candidates = [qt for _, _, qt in ranked]
            for qt in FALLBACK_ORDER:
                if qt not in candidates:
                    candidates.append(qt)
            trainer = None
            for qt in candidates:
                if qt not in qtypes:
                    continue
                try:
                    if trainer is None:
                        trainer = self._trainer(child_id)
                    question = trainer.build_question(word, qt, mode="redo")
                except (training.ProgressCorruptedError, training.TrainingDataError):
                    raise DiagnosisError(500, "remedy_data_corrupt") from None
                except training.TrainingError:
                    continue  # 该题型无法为这个词生成题目：继续回退
                except (OSError, UnicodeDecodeError):
                    raise DiagnosisError(500, "remedy_write_failed") from None
                if not isinstance(question, dict):
                    continue
                remedy = {"used_today": used, "limit": limit, "remaining": max(0, limit - used)}
                return public_question(question, window_days=days, remedy=remedy)
            raise DiagnosisError(404, "remedy_question_unavailable")

    # ---------------- 补弱作答（POST，写操作） ----------------
    def answer(self, child_id: str, *, qid, user_answer, attempt_id) -> dict:
        if not isinstance(qid, str) or not qid:
            raise DiagnosisError(400, "remedy_invalid_request")
        if not isinstance(user_answer, str) or not user_answer.strip():
            raise DiagnosisError(400, "remedy_invalid_request")
        if len(user_answer) > MAX_ANSWER_LEN:
            raise DiagnosisError(400, "remedy_invalid_request")
        if not isinstance(attempt_id, str) or not ATTEMPT_ID_RE.fullmatch(attempt_id):
            raise DiagnosisError(400, "invalid_attempt_id")
        code = "remedy_data_corrupt"
        with self._lock:
            config = self._config(code)
            progress = self._progress(code)
            ns = self._ns(progress, child_id, code)
            today, _tz = self._today(config, code)
            records = self._records(ns)
            limit = int(config["max_redo_per_day"])

            # 幂等优先且必须绑定 qid：同 attempt_id 不同 qid 一律冲突，绝不写盘
            existing = (ns.get("attempts") or {}).get(attempt_id)
            if isinstance(existing, dict):
                if str(existing.get("qid") or "") != qid:
                    raise DiagnosisError(409, "remedy_attempt_conflict")
                used = self._quota_used(records, today)
                word_state = public_word_state(
                    (ns.get("words") or {}).get(str(existing.get("word_id") or "").lower(), {}))
                remedy = {"used_today": used, "limit": limit, "remaining": max(0, limit - used)}
                return public_result(existing, duplicate=True, word_state=word_state, remedy=remedy)

            snapshot = (ns.get("questions") or {}).get(qid)
            if not isinstance(snapshot, dict):
                raise DiagnosisError(404, "remedy_question_not_found")
            if str(snapshot.get("child_id") or "") != child_id:
                raise DiagnosisError(404, "remedy_question_not_found")
            if str(snapshot.get("session_id") or "") not in (ns.get("sessions") or {}):
                raise DiagnosisError(404, "remedy_question_not_found")
            if snapshot.get("answered"):
                raise DiagnosisError(409, "remedy_already_answered")

            used = self._quota_used(records, today)
            if used >= limit:
                raise DiagnosisError(429, "remedy_limit_reached")

            is_option = snapshot.get("question_type") == OPTION_QUESTION_TYPE or isinstance(snapshot.get("options"), list)
            if is_option:
                options = snapshot.get("options")
                option_ids = set()
                if isinstance(options, list):
                    for opt in options:
                        if isinstance(opt, dict) and isinstance(opt.get("id"), str):
                            option_ids.add(opt["id"].strip().upper())
                if option_ids != OPTION_IDS:
                    raise DiagnosisError(500, "remedy_data_corrupt")
                if user_answer.strip().upper() not in option_ids:
                    raise DiagnosisError(400, "remedy_invalid_request")

            try:
                trainer = self._trainer(child_id)
                record = trainer.answer({"qid": qid}, user_answer, attempt_id=attempt_id)
            except training.QuestionAlreadyAnsweredError:
                raise DiagnosisError(409, "remedy_already_answered") from None
            except (training.ProgressCorruptedError, training.TrainingDataError):
                raise DiagnosisError(500, "remedy_data_corrupt") from None
            except training.TrainingError:
                raise DiagnosisError(404, "remedy_question_not_found") from None
            except (OSError, UnicodeDecodeError):
                raise DiagnosisError(500, "remedy_write_failed") from None

            after = self._ns(self._progress(code), child_id, code)
            used_after = self._quota_used(self._records(after), today)
            word_state = public_word_state(
                (after.get("words") or {}).get(str(record.get("word_id") or "").lower(), {}))
            remedy = {"used_today": used_after, "limit": limit, "remaining": max(0, limit - used_after)}
            return public_result(record, duplicate=bool(record.get("duplicate")),
                                 word_state=word_state, remedy=remedy)
