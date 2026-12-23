# -*- coding: utf-8 -*-
"""第二阶段·阶段1：单词训练模块（数据层 + 判分层 + 复习算法）。

设计基线来自 GPT 冻结方案（固定提交 d0ba507 第一步之上）：
- 三个运行文件：progress.json（进度/复习计划，可改）、practice_log.jsonl（只追加）、
  training_config.json（配置）；另有独立只读补充释义 training_meanings.json。
- 绝不修改知识底座 KB 的 confirmed 状态；题库 = KB confirmed 且释义 verified 且非空。
- 间隔 1→3→7→14 天（14 封顶）；正常复习答错重置为 1 天且进入当日错题重练队列；
  当日立即重练答对不升级间隔；attempt_id 幂等；写入原子化。
"""

from __future__ import annotations

import json
import os
import random
import re
import tempfile
import uuid
from datetime import date, datetime, timedelta, timezone, tzinfo
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent

DEFAULT_CONFIG = {
    "schema_version": 1,
    "daily_new_word_target": 5,
    "intervals_days": [1, 3, 7, 14],
    "timezone": "Asia/Shanghai",
    "question_types": ["en_to_zh", "zh_to_en", "audio_choice", "cloze"],
    "max_review_per_day": 50,
    "max_redo_per_day": 20,
}

# 兜底：本机 Python 若没有 tzdata，至少 Asia/Shanghai（中国无夏令时）可用固定 +08:00。
_FIXED_OFFSETS = {"Asia/Shanghai": 8, "Asia/Hong_Kong": 8, "Asia/Taipei": 8, "Asia/Tokyo": 9,
                  "Asia/Seoul": 9, "Asia/Singapore": 8, "UTC": 0, "Etc/UTC": 0}


class TrainingError(Exception):
    pass


class TrainingDataError(TrainingError):
    pass


class ProgressCorruptedError(TrainingDataError):
    pass


def load_timezone(name: str) -> tzinfo:
    """按 IANA 名加载时区；缺 tzdata 时对无夏令时的常见时区用固定偏移兜底。"""
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo(name)
    except Exception:
        if name in _FIXED_OFFSETS:
            return timezone(timedelta(hours=_FIXED_OFFSETS[name]), name)
        raise TrainingDataError(
            f"无法加载时区 {name!r}：系统缺少 IANA 时区数据（tzdata），请安装 tzdata 或改用可兜底的时区")
    return timezone.utc


# ---------------------------------------------------------------------------
# 填空题句库：只收录用法确定、语法正确的句子；没有合适句子的词不出填空题。
# ---------------------------------------------------------------------------
CURATED_CLOZE = {
    "apple": "I eat an ______ every day.",
    "banana": "The monkey eats a ______.",
    "book": "I read a ______ in the library.",
    "orange": "I eat an ______ after lunch.",
    "cat": "The ______ is sleeping on the chair.",
    "dog": "The ______ runs after the cat.",
    "teacher": "My ______ is very kind.",
    "student": "I am a good ______.",
    "school": "We go to ______ every day.",
    "friend": "He is my best ______.",
    "water": "I drink ______ every morning.",
    "milk": "I drink a glass of ______ every day.",
    "rice": "I eat ______ for lunch.",
    "bread": "I eat ______ for breakfast.",
    "egg": "I eat an ______ for breakfast.",
    "run": "I can ______ very fast.",
    "jump": "The rabbit can ______ high.",
    "swim": "I can ______ in the river.",
    "sing": "She can ______ very well.",
    "dance": "They can ______ together.",
    "read": "I like to ______ books.",
    "write": "I can ______ my name.",
    "draw": "I can ______ a horse.",
    "play": "We can ______ football after school.",
    "eat": "I want to ______ an apple.",
    "drink": "I want to ______ some water.",
    "sleep": "The baby can ______ at night.",
    "happy": "The boy is very ______ today.",
    "tall": "My father is very ______.",
    "big": "The elephant is very ______.",
    "small": "The bird is very ______.",
    "red": "The apple is ______.",
    "blue": "The sky is ______.",
    "green": "The grass is ______.",
    "yellow": "The banana is ______.",
    "white": "The snow is ______.",
    "black": "The dog is ______.",
    "king": "The ______ lives in a big house.",
    "peach": "The monkey eats a ______.",
    "horse": "The ______ can run fast.",
}

UNCOUNTABLE = {"water", "milk", "juice", "rice", "bread", "meat", "tea", "fruit", "homework",
               "music", "english", "chinese", "snow", "rain", "wind", "grass", "paper", "time"}
UNCURATED_NONCOUNT = {"people", "men", "women", "children", "sheep", "fish", "hair", "home",
                      "class", "english", "chinese", "music", "homework", "spring", "summer",
                      "autumn", "winter", "morning", "afternoon", "evening", "night", "today",
                      "tomorrow", "yesterday", "now", "monday", "friday"}


def _cloze_sentence(word: str, pos: str) -> str | None:
    """Return a sentence with one blank for target word, or None if none is safe."""
    if word in CURATED_CLOZE:
        return CURATED_CLOZE[word]
    if pos == "color" or pos == "adjective":
        return "The cat is very ______." if pos == "adjective" else "The flower is ______."
    if pos == "verb":
        return "I can ______ every day."
    if pos == "noun":
        if word in UNCOUNTABLE:
            return "We have some ______ at home."
        if word in UNCURATED_NONCOUNT:
            return None
        art = "an" if word[:1] in "aeiou" else "a"
        return f"I can see {art} ______ in the picture."
    return None


# ---------------------------------------------------------------------------
# 归一化与判分（确定性，不依赖 LLM）
# ---------------------------------------------------------------------------
_ZH_PUNCT = " \t\r\n。．.，,、；;：:！!？?\"'“”‘’（）()《》【】[]-—"
_EN_PUNCT = " \t\r\n. , ! ? ; : \" ' “ ” ‘ ’ ( ) [ ] - —".replace(" ", "")


def _norm_zh(text: str) -> str:
    s = str(text or "").strip()
    s = re.sub(r"\s+", " ", s)
    return s.strip(_ZH_PUNCT)


def _norm_en(text: str) -> str:
    s = str(text or "").strip()
    s = s.replace("’", "'").replace("‘", "'")
    s = re.sub(r"\s+", " ", s)
    s = s.strip().lower()
    return s.strip(_EN_PUNCT)


def _today_of(now: datetime, tz: tzinfo) -> date:
    if now.tzinfo is None:
        now = now.replace(tzinfo=tz)
    return now.astimezone(tz).date()


def _iso(now: datetime, tz: tzinfo) -> str:
    if now.tzinfo is None:
        now = now.replace(tzinfo=tz)
    return now.astimezone(tz).isoformat(timespec="seconds")


class WordTrainer:
    """单词训练：题库取词、四题型生成、判分、间隔复习。"""

    def __init__(self, kb, meanings_path=None, progress_path=None, log_path=None,
                 config_path=None, child_id="default", tz=None):
        self.kb = kb
        self.child_id = child_id or "default"
        self.meanings_path = Path(meanings_path) if meanings_path else BASE_DIR / "training_meanings.json"
        self.progress_path = Path(progress_path) if progress_path else BASE_DIR / "progress.json"
        self.log_path = Path(log_path) if log_path else BASE_DIR / "practice_log.jsonl"
        self.config_path = Path(config_path) if config_path else BASE_DIR / "training_config.json"

        self.config = dict(DEFAULT_CONFIG)
        if self.config_path.exists():
            try:
                loaded = json.loads(self.config_path.read_text(encoding="utf-8"))
            except json.JSONDecodeError as e:
                raise TrainingDataError(f"training_config.json 损坏：{e}") from e
            self.config.update(loaded)
        self.intervals = list(self.config["intervals_days"])
        self.tz = tz if tz is not None else load_timezone(self.config.get("timezone", "Asia/Shanghai"))

        self.meanings = {}
        if self.meanings_path.exists():
            try:
                self.meanings = json.loads(self.meanings_path.read_text(encoding="utf-8"))
            except json.JSONDecodeError as e:
                raise TrainingDataError(f"补充释义文件损坏：{e}") from e
        self._progress_cache = None

    # ---------------- 时间 ----------------
    def resolve_now(self, now=None) -> datetime:
        if now is None:
            return datetime.now(self.tz)
        if isinstance(now, str):
            now = datetime.fromisoformat(now.replace("Z", "+00:00"))
        if now.tzinfo is None:
            now = now.replace(tzinfo=self.tz)
        return now.astimezone(self.tz)

    # ---------------- 持久化 ----------------
    def _empty_progress(self):
        return {"schema_version": 1,
                "children": {self.child_id: {"words": {}, "daily": {}, "attempts": {}, "sessions": {}}}}

    def load_progress(self, force=False):
        if self._progress_cache is not None and not force:
            return self._progress_cache
        if not self.progress_path.exists():
            data = self._empty_progress()
        else:
            raw = self.progress_path.read_text(encoding="utf-8")
            try:
                data = json.loads(raw)
            except json.JSONDecodeError as e:
                raise ProgressCorruptedError(f"progress.json 损坏，拒绝加载也不覆盖原文件：{e}") from e
            if not isinstance(data, dict) or not isinstance(data.get("children"), dict):
                raise ProgressCorruptedError("progress.json 结构非法：缺少 children 对象")
            data.setdefault("schema_version", 1)
            if self.child_id not in data["children"]:
                data["children"][self.child_id] = {"words": {}, "daily": {}, "attempts": {}, "sessions": {}}
        ns = data["children"].setdefault(self.child_id,
                                         {"words": {}, "daily": {}, "attempts": {}, "sessions": {}})
        ns.setdefault("words", {}); ns.setdefault("daily", {})
        ns.setdefault("attempts", {}); ns.setdefault("sessions", {})
        self._progress_cache = data
        return data

    def save_progress(self, data):
        """原子写：同目录临时文件 + os.replace；失败时清理临时文件、原文件保持不动。"""
        self.progress_path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".progress.", suffix=".tmp", dir=str(self.progress_path.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=1)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, self.progress_path)
        except Exception:
            try:
                os.remove(tmp)
            except OSError:
                pass
            self._progress_cache = None
            raise
        self._progress_cache = data

    def _namespace(self):
        return self.load_progress()["children"][self.child_id]

    # ---------------- 题库 ----------------
    def is_confirmed(self, word_id: str) -> bool:
        rec = self.kb.vocab.get(str(word_id).lower())
        return bool(rec) and rec.get("status") == "confirmed"

    def has_verified_meaning(self, word_id: str) -> bool:
        m = self.meanings.get(str(word_id).lower())
        return bool(m) and bool(m.get("verified")) and bool(m.get("meanings"))

    def is_trainable(self, word_id: str) -> bool:
        return self.is_confirmed(word_id) and self.has_verified_meaning(word_id)

    def trainable_words(self):
        """题库 = KB confirmed ∩ 补充释义 verified 且非空。只读 KB，不改状态。"""
        return sorted(w.lower() for w in self.kb.vocab if self.is_trainable(w))

    def _confirmed_words(self):
        return sorted(w.lower() for w, rec in self.kb.vocab.items() if rec.get("status") == "confirmed")

    # ---------------- 出题 ----------------
    def build_question(self, word_id, qtype, mode="regular", now=None):
        word_id = str(word_id).lower()
        if not self.is_trainable(word_id):
            raise TrainingError(f"{word_id} 不可训练（需 KB confirmed 且有已验证释义）")
        if qtype not in self.config["question_types"]:
            raise TrainingError(f"未知题型 {qtype}")
        m = self.meanings[word_id]
        now = self.resolve_now(now)
        q = {"qid": uuid.uuid4().hex, "word_id": word_id, "question_type": qtype,
             "mode": mode, "created_at": _iso(now, self.tz)}
        if qtype == "en_to_zh":
            q["prompt"] = word_id
            q["expected_answers"] = list(m.get("accepted_answers") or m["meanings"])
            q["hint"] = "看英文，写中文意思"
        elif qtype == "zh_to_en":
            q["prompt"] = m["meanings"][0]
            q["expected_answers"] = [word_id]
            q["hint"] = "看中文，写英文单词"
        elif qtype == "cloze":
            sentence = _cloze_sentence(word_id, m.get("part_of_speech", ""))
            if not sentence:
                return None
            q["prompt"] = sentence
            q["sentence"] = sentence
            q["hint"] = f"提示：{m['meanings'][0]}"
            q["expected_answers"] = [word_id]
        elif qtype == "audio_choice":
            pool = [w for w in self._confirmed_words() if w != word_id]
            if len(pool) < 3:
                return None
            rnd = random.Random(q["qid"])
            distractors = rnd.sample(pool, 3)
            texts = [word_id] + distractors
            rnd.shuffle(texts)
            opts = []
            correct_id = None
            for i, t in enumerate(texts):
                oid = "ABCD"[i]
                opts.append({"id": oid, "text": t})
                if t == word_id:
                    correct_id = oid
            q["prompt"] = "听发音，选出听到的单词"
            q["audio_text"] = word_id
            q["options"] = opts
            q["correct_option_id"] = correct_id
            q["expected_answers"] = [correct_id]
        return q

    def grade(self, question, user_answer) -> bool:
        qtype = question["question_type"]
        if qtype == "en_to_zh":
            return _norm_zh(user_answer) in {_norm_zh(a) for a in question["expected_answers"]}
        if qtype in ("zh_to_en", "cloze"):
            return _norm_en(user_answer) in {_norm_en(a) for a in question["expected_answers"]}
        if qtype == "audio_choice":
            return str(user_answer).strip().upper() == str(question["correct_option_id"]).upper()
        raise TrainingError(f"未知题型 {qtype}")

    # ---------------- 训练会话 ----------------
    def start_session(self, now=None, new_target=None):
        now = self.resolve_now(now)
        today = _today_of(now, self.tz).isoformat()
        self.load_progress(force=True)
        ns = self._namespace()
        words_state = ns["words"]
        daily = ns["daily"].setdefault(today, {"new_words": [], "review_words": [], "redo_words": [],
                                               "attempts": 0, "correct": 0})
        trainable = self.trainable_words()
        target = int(new_target if new_target is not None else self.config["daily_new_word_target"])

        # 1) 当日错题重练优先（needs_redo 的词）
        redo_words = sorted(w for w, st in words_state.items() if st.get("needs_redo") and self.is_trainable(w))
        redo_words = redo_words[: int(self.config.get("max_redo_per_day", 20))]

        # 2) 到期复习（learning/review/mastered 且 due_date <= today）
        due = []
        for w, st in words_state.items():
            if not self.is_trainable(w) or st.get("status") == "new" or st.get("needs_redo"):
                continue
            if st.get("due_date") and st["due_date"] <= today:
                overdue = (date.fromisoformat(today) - date.fromisoformat(st["due_date"])).days
                due.append((-overdue, -int(st.get("wrong_count", 0)), w))
        due.sort()
        due_words = [w for _, _, w in due][: int(self.config.get("max_review_per_day", 50))]

        # 3) 新词：未学过（不在 words 中，或 status=new 且尚未作答）且未超出今日目标
        used_new_today = [w for w in daily["new_words"] if words_state.get(w, {}).get("total_attempts", 0) > 0]
        capacity = max(0, target - len(used_new_today))
        fresh = [w for w in trainable if w not in words_state or
                 (words_state[w].get("status") == "new" and words_state[w].get("total_attempts", 0) == 0)]
        pending_today = [w for w in daily["new_words"] if words_state.get(w, {}).get("status") == "new"]
        ordered_fresh = self._order_new_candidates(list(dict.fromkeys(pending_today + fresh)))
        chosen = ordered_fresh[:capacity]
        # 保证当日会话四种题型尽量齐全：若 5 个新词里没有一个能出填空题，换入一个可出填空题的词
        if capacity and chosen and not any(
                _cloze_sentence(w, self.meanings[w].get("part_of_speech", "")) for w in chosen):
            for w in ordered_fresh:
                if w not in chosen and _cloze_sentence(w, self.meanings[w].get("part_of_speech", "")):
                    chosen[-1] = w
                    break
        for w in chosen:
            daily["new_words"] = list(dict.fromkeys(daily["new_words"] + [w]))
            words_state.setdefault(w, self._new_state())
            words_state[w]["status"] = "new"
        insufficient_new = len(chosen) < target
        daily["review_words"] = due_words
        daily["redo_words"] = redo_words

        questions = []
        # 错题重练：每个错词一题，优先中译英（主动回忆），没有则任意可出的题型
        for w in redo_words:
            for qt in ("zh_to_en", "en_to_zh", "audio_choice", "cloze"):
                q = self.build_question(w, qt, mode="redo", now=now)
                if q:
                    q["phase"] = "redo"
                    questions.append(q)
                    break
        for w in due_words:
            for qt in self.config["question_types"]:
                q = self.build_question(w, qt, mode="regular", now=now)
                if q:
                    q["phase"] = "review"
                    questions.append(q)
        for w in chosen:
            for qt in self.config["question_types"]:
                q = self.build_question(w, qt, mode="regular", now=now)
                if q:
                    q["phase"] = "new"
                    questions.append(q)

        session_id = uuid.uuid4().hex
        session = {"session_id": session_id, "child_id": self.child_id, "date": today,
                    "timezone": str(self.config.get("timezone")), "new_target": target,
                    "new_assigned": chosen, "insufficient_new": insufficient_new,
                    "review_words": due_words, "redo_words": redo_words, "questions": questions}
        ns["sessions"][session_id] = {"date": today, "created_at": _iso(now, self.tz),
                                      "new_assigned": chosen, "review_words": due_words,
                                      "redo_words": redo_words, "question_count": len(questions)}
        self.save_progress(self.load_progress())
        return session

    def _order_new_candidates(self, words):
        """按词性轮转排序，避免同一天的新词全是同一类（也不至于全挤在 a/an/am 这类词上）。"""
        buckets = {}
        for w in words:
            pos = self.meanings.get(w, {}).get("part_of_speech", "other")
            buckets.setdefault(pos, []).append(w)
        ordered = []
        while any(buckets.values()):
            for pos in list(buckets.keys()):
                if buckets[pos]:
                    ordered.append(buckets[pos].pop(0))
        return ordered

    @staticmethod
    def _new_state():
        return {"status": "new", "consecutive_correct": 0, "interval_level": -1,
                "review_interval_days": 0, "due_date": None, "wrong_count": 0,
                "last_wrong_at": None, "last_answered_at": None, "needs_redo": False,
                "total_attempts": 0, "correct_attempts": 0}

    # ---------------- 作答 ----------------
    def answer(self, question, user_answer, attempt_id=None, now=None):
        """提交一道题的作答。attempt_id 幂等：重复提交不重复计分、不重复推进间隔。"""
        now = self.resolve_now(now)
        today_d = _today_of(now, self.tz)
        today = today_d.isoformat()
        ts = _iso(now, self.tz)
        data = self.load_progress(force=True)
        ns = data["children"][self.child_id]
        aid = attempt_id or uuid.uuid4().hex
        if aid in ns["attempts"]:
            rec = dict(ns["attempts"][aid])
            rec["duplicate"] = True
            return rec

        word_id = str(question["word_id"]).lower()
        if not self.is_trainable(word_id):
            raise TrainingError(f"{word_id} 不可训练，拒绝计分")
        if question.get("question_type") not in self.config["question_types"]:
            raise TrainingError("未知题型")

        is_correct = self.grade(question, user_answer)
        mode = question.get("mode", "regular")
        st = ns["words"].setdefault(word_id, self._new_state())
        before = {"status": st.get("status"), "streak": st.get("consecutive_correct", 0),
                  "interval_days": st.get("review_interval_days", 0), "due_date": st.get("due_date"),
                  "wrong_count": st.get("wrong_count", 0)}

        if mode == "redo":
            if is_correct:
                st["needs_redo"] = False
            else:
                st["needs_redo"] = True
                st["wrong_count"] = int(st.get("wrong_count", 0)) + 1
                st["last_wrong_at"] = ts
            # 重练不改动 streak/interval_level/间隔/due_date
        else:
            if is_correct:
                lvl = int(st.get("interval_level", -1))
                if lvl < 0:
                    lvl = 0
                else:
                    lvl = min(lvl + 1, len(self.intervals) - 1)
                st["interval_level"] = lvl
                st["review_interval_days"] = self.intervals[lvl]
                st["consecutive_correct"] = int(st.get("consecutive_correct", 0)) + 1
                st["due_date"] = (today_d + timedelta(days=self.intervals[lvl])).isoformat()
                st["status"] = "mastered" if st["consecutive_correct"] >= len(self.intervals) else "review"
            else:
                st["consecutive_correct"] = 0
                st["interval_level"] = 0
                st["review_interval_days"] = self.intervals[0]
                st["due_date"] = (today_d + timedelta(days=self.intervals[0])).isoformat()
                st["wrong_count"] = int(st.get("wrong_count", 0)) + 1
                st["last_wrong_at"] = ts
                st["needs_redo"] = True
                st["status"] = "learning"
        st["total_attempts"] = int(st.get("total_attempts", 0)) + 1
        st["correct_attempts"] = int(st.get("correct_attempts", 0)) + (1 if is_correct else 0)
        st["last_answered_at"] = ts

        daily = ns["daily"].setdefault(today, {"new_words": [], "review_words": [], "redo_words": [],
                                               "attempts": 0, "correct": 0})
        daily.setdefault("new_words", []); daily.setdefault("review_words", []); daily.setdefault("redo_words", [])
        daily["attempts"] = int(daily.get("attempts", 0)) + 1
        daily["correct"] = int(daily.get("correct", 0)) + (1 if is_correct else 0)

        record = {
            "attempt_id": aid, "session_id": question.get("session_id"),
            "child_id": self.child_id, "word_id": word_id,
            "question_type": question["question_type"], "mode": mode,
            "phase": question.get("phase", "new" if mode == "regular" else "redo"),
            "question": question.get("prompt"), "options": question.get("options"),
            "correct_option_id": question.get("correct_option_id"),
            "expected_answer": question.get("expected_answers"),
            "user_answer": user_answer, "is_correct": bool(is_correct),
            "score": 1.0 if is_correct else 0.0, "answered_at": ts, "training_date": today,
            "review_interval_before": before["interval_days"],
            "review_interval_after": st.get("review_interval_days", 0),
            "due_date_before": before["due_date"], "due_date_after": st.get("due_date"),
            "streak_after": st.get("consecutive_correct", 0),
            "wrong_count_after": st.get("wrong_count", 0),
            "duplicate": False,
        }
        ns["attempts"][aid] = record
        # 先原子写进度，成功后再追加日志
        self.save_progress(data)
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.log_path, "a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")
            f.flush()
            os.fsync(f.fileno())
        return record

    # ---------------- 查询 ----------------
    def get_word_state(self, word_id):
        return dict(self.load_progress(force=True)["children"][self.child_id]["words"]
                    .get(str(word_id).lower(), self._new_state()))

    def wrong_book(self):
        """错题本：wrong_count > 0 且曾答错过的词（按 wrong_count 降序）。"""
        ns = self.load_progress(force=True)["children"][self.child_id]
        items = [dict(st, word_id=w) for w, st in ns["words"].items() if int(st.get("wrong_count", 0)) > 0]
        items.sort(key=lambda x: (-int(x.get("wrong_count", 0)), x["word_id"]))
        return items

    def daily_summary(self, date_str=None):
        ns = self.load_progress(force=True)["children"][self.child_id]
        if date_str is None:
            date_str = _today_of(datetime.now(self.tz), self.tz).isoformat()
        return dict(ns["daily"].get(date_str, {"attempts": 0, "correct": 0}))