# -*- coding: utf-8 -*-
"""第二阶段 C：听力训练（听音选词）服务端薄封装。

设计基线：PHASE2_C_DESIGN.md v3（镜像固定 SHA 2f73a89a3ee01114c45240aafd1ada3432bd8520）。

边界（GPT 裁定）：
- 题目生成与判分全部复用第一阶段已冻结的 WordTrainer（qtype="audio_choice"），
  不复制判分/复习算法、不改 training.py、不调模型、不写 reading_records；
- 取题是写操作（build_question 会写 progress），因此只能走 POST；
- 出题门槛：总可训词至少 4 个（目标词 1 + 干扰项 3）；
- 并发：所有会读改写共享 progress 文件的操作（创建 WordTrainer 含初始化恢复、build_question、
  answer）必须在同一把锁内完成；锁由调用方（reading_server.ReadingHTTPServer.listening_lock）
  提供，不按 child_id 分锁；
- 响应一律白名单：作答前不回传 correct_option_id / expected_answers，作答后也不原样回传
  answer() 的完整记录。
"""
from __future__ import annotations

import random
import re
import threading
from pathlib import Path

import kb
import training

BASE_DIR = Path(__file__).resolve().parent

# 与 reading_server.ATTEMPT_ID_RE 同规则（此处独立一份，避免与 reading_server 循环导入）
ATTEMPT_ID_RE = re.compile(r"^[A-Za-z0-9_-]{8,64}$")
# 目标词 1 + 干扰项 3
MIN_TRAINABLE_WORDS = 4
QUESTION_TYPE = "audio_choice"


class ListeningError(Exception):
    """稳定错误码：不向外泄漏堆栈。"""

    def __init__(self, status: int, code: str):
        super().__init__(code)
        self.status = int(status)
        self.code = code


def public_question(question: dict) -> dict:
    """取题响应白名单：只给题面、朗读文本与四个选项，不含任何判分字段。"""
    options = []
    for opt in question.get("options") or []:
        if isinstance(opt, dict) and isinstance(opt.get("id"), str) and isinstance(opt.get("text"), str):
            options.append({"id": opt["id"], "text": opt["text"]})
    return {
        "qid": question.get("qid"),
        "word_id": question.get("word_id"),
        "prompt": question.get("prompt"),
        "audio_text": question.get("audio_text"),
        "options": options,
    }


def public_result(record: dict) -> dict:
    """作答响应白名单：只给对错、正确选项与幂等标记，不含复习间隔、日志状态等内部字段。"""
    return {
        "attempt_id": record.get("attempt_id"),
        "qid": record.get("qid"),
        "word_id": record.get("word_id"),
        "selected_option_id": record.get("user_answer"),
        "is_correct": bool(record.get("is_correct")),
        "correct_option_id": record.get("correct_option_id"),
        "duplicate": bool(record.get("duplicate", False)),
    }


class ListeningService:
    """听力训练薄封装：只调用 WordTrainer，不复制其任何算法。"""

    def __init__(self, *, kb_factory=None, meanings_path=None, progress_path=None,
                 log_path=None, config_path=None, lock=None, rng=None):
        self._kb_factory = kb_factory or kb.KnowledgeBase.from_seed
        self.meanings_path = Path(meanings_path) if meanings_path else BASE_DIR / "training_meanings.json"
        self.progress_path = Path(progress_path) if progress_path else BASE_DIR / "progress.json"
        self.log_path = Path(log_path) if log_path else BASE_DIR / "practice_log.jsonl"
        self.config_path = Path(config_path) if config_path else BASE_DIR / "training_config.json"
        # 锁必须覆盖共享 progress 文件的完整读改写过程，由调用方提供（服务端专用 RLock）
        self._lock = lock if lock is not None else threading.RLock()
        self._rng = rng if rng is not None else random.Random()
        self._kb = None

    # ---------------- 内部 ----------------
    def _kb_obj(self):
        if self._kb is None:
            self._kb = self._kb_factory()
        return self._kb

    def _trainer(self, child_id: str) -> training.WordTrainer:
        # WordTrainer.__init__ 会做一次跨文件恢复（可能写 progress 与日志），必须在锁内创建
        return training.WordTrainer(
            self._kb_obj(),
            meanings_path=self.meanings_path,
            progress_path=self.progress_path,
            log_path=self.log_path,
            config_path=self.config_path,
            child_id=child_id,
        )

    def _snapshot(self, trainer: training.WordTrainer, qid: str) -> dict:
        ns = trainer.load_progress(force=True)["children"][trainer.child_id]
        snapshot = (ns.get("questions") or {}).get(qid)
        if not isinstance(snapshot, dict):
            raise ListeningError(404, "listening_question_not_found")
        return snapshot

    # ---------------- 取题 ----------------
    def next_question(self, child_id: str) -> dict:
        """随机选一个可训词并生成单题 ad-hoc 听力题（写 progress，故只能 POST）。"""
        with self._lock:
            try:
                trainer = self._trainer(child_id)
                words = trainer.trainable_words()
                if len(words) < MIN_TRAINABLE_WORDS:
                    return {"question": None, "reason": "no_trainable_word"}
                word_id = self._rng.choice(words)
                question = trainer.build_question(word_id, QUESTION_TYPE)
            except (training.ProgressCorruptedError, training.TrainingDataError):
                raise ListeningError(500, "listening_data_corrupt") from None
            except training.TrainingError:
                raise ListeningError(500, "listening_unavailable") from None
            except (OSError, UnicodeDecodeError):
                raise ListeningError(500, "listening_write_failed") from None
            if question is None:
                return {"question": None, "reason": "no_trainable_word"}
            return {"question": public_question(question)}

    # ---------------- 作答 ----------------
    def answer(self, child_id: str, *, qid: str, selected_option_id: str, attempt_id: str) -> dict:
        """提交作答：判分与训练进度推进全部交给 WordTrainer.answer()。"""
        if not isinstance(qid, str) or not qid:
            raise ListeningError(400, "listening_invalid_request")
        if not isinstance(selected_option_id, str) or not selected_option_id:
            raise ListeningError(400, "listening_invalid_request")
        if not isinstance(attempt_id, str) or not ATTEMPT_ID_RE.fullmatch(attempt_id):
            raise ListeningError(400, "invalid_attempt_id")
        with self._lock:
            try:
                trainer = self._trainer(child_id)
                snapshot = self._snapshot(trainer, qid)
                # 先校验服务端快照的选项结构必须完整（ID 集合必须是 A/B/C/D），
                # 结构不完整说明训练数据损坏：拒绝作答，绝不把答案写进训练进度
                options = snapshot.get("options")
                option_ids = set()
                if isinstance(options, list):
                    for o in options:
                        if isinstance(o, dict) and isinstance(o.get("id"), str):
                            option_ids.add(str(o["id"]).strip().upper())
                if option_ids != {"A", "B", "C", "D"}:
                    raise ListeningError(500, "listening_data_corrupt")
                # 再校验用户提交的选项必须属于该集合（必须在 trainer.answer() 之前）
                if str(selected_option_id).strip().upper() not in option_ids:
                    raise ListeningError(400, "listening_invalid_request")
                record = trainer.answer({"qid": qid}, selected_option_id, attempt_id=attempt_id)
            except ListeningError:
                raise
            except training.QuestionAlreadyAnsweredError:
                raise ListeningError(409, "listening_already_answered") from None
            except (training.ProgressCorruptedError, training.TrainingDataError):
                raise ListeningError(500, "listening_data_corrupt") from None
            except training.TrainingError:
                # 未知 qid / 不属于当前孩子 / 缺少有效会话 / 词不可训练 / 未知题型
                raise ListeningError(404, "listening_question_not_found") from None
            except (OSError, UnicodeDecodeError):
                raise ListeningError(500, "listening_write_failed") from None
            return public_result(record)
