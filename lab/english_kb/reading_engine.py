"""阶段2·阶段2 D2-2：FakeLLM 与完整校验状态机（不接真实 LLM）。

流程（每次生成最多 3 轮：初稿 attempt=0 + 最多两次重写 attempt=1/2）：
1. 向 LLM 取响应；
2. 严格校验 JSON Schema（只允许 draft_text / questions，额外字段如 new_words 直接拒绝）；
3. 校验故事长度、三道题结构；
4. 正文过冻结版 kb.check_text（经 reading.check_with_whitelist 程序白名单遮蔽）；
5. 三道题的题干和每个选项全部过边界检查；
6. 校验正确选项与 evidence 是故事原文连续子串；
7. 汇总所有失败证据；失败则构造带原句证据的重写 prompt，整篇重新检查；
8. 全部通过才写入 reading_stories.json；三轮仍失败只追加 failed_attempts.jsonl，不发布故事。

本模块不修改冻结版 kb.py / training.py，也不写阶段1任何数据文件。
"""

from __future__ import annotations

import json
import os
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path

import reading
import reading_llm
import reading_pending

LLM_OUTPUT_KEYS = {"draft_text", "questions"}
LLM_QUESTION_KEYS = {"question", "options", "correct_option", "evidence"}
POISON_KEYS = {
    "new_words", "approved_words", "whitelist", "known_words", "vocabulary_exceptions",
    "word_meanings", "glossary",
}
SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+")


def _now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def find_sentence(text: str, needle: str) -> str:
    """返回包含 needle 的原句（找不到则返回 needle 所在片段/needle 本身）。"""
    if not text:
        return ""
    sentences = [s.strip() for s in SENTENCE_SPLIT_RE.split(text) if s.strip()]
    n = str(needle)
    for s in sentences:
        if n and n.lower() in s.lower():
            return s
    if n:
        idx = text.lower().find(n.lower())
        if idx >= 0:
            start = max(text.rfind(".", 0, idx), text.rfind("!", 0, idx), text.rfind("?", 0, idx)) + 1
            ends = [p for p in (text.find(".", idx), text.find("!", idx), text.find("?", idx)) if p >= 0]
            end = min(ends) + 1 if ends else len(text)
            return text[start:end].strip()
    return ""


def _unknown_evidence(text: str, unknown_words: list[dict]) -> list[dict]:
    out = []
    for item in unknown_words:
        w = item.get("word", "")
        out.append({
            "word": w,
            "count": item.get("count", 0),
            "proper_noun": bool(item.get("proper_noun", False)),
            "sentence": find_sentence(text, w),
        })
    return out


def _grammar_evidence(text: str, grammar_flags: list[dict]) -> list[dict]:
    out = []
    for flag in grammar_flags:
        evs = flag.get("evidence", [])
        first = evs[0] if evs else ""
        out.append({
            "feature": flag.get("feature", ""),
            "label": flag.get("label", ""),
            "evidence": evs,
            "sentence": find_sentence(text, first) if first else "",
        })
    return out


# ---------------------------------------------------------------------------
# FakeLLM
# ---------------------------------------------------------------------------

class FakeLLM:
    """按测试用例返回预设响应；记录收到的每个 prompt，绝不联网。"""

    def __init__(self, responses):
        if not isinstance(responses, list) or not responses:
            raise ValueError("FakeLLM 需要非空响应列表")
        self.responses = responses
        self.prompts: list[str] = []
        self.calls: list[dict] = []

    def generate(self, prompt: str, attempt: int):
        if attempt >= len(self.responses):
            raise IndexError(f"FakeLLM 没有为 attempt={attempt} 准备响应")
        self.prompts.append(prompt)
        self.calls.append({"attempt": attempt, "prompt": prompt})
        resp = self.responses[attempt]
        if isinstance(resp, (dict, list)):
            return json.dumps(resp, ensure_ascii=False)
        return resp


# ---------------------------------------------------------------------------
# 响应解析与严格 Schema
# ---------------------------------------------------------------------------

def parse_and_validate_schema(raw) -> tuple[dict | None, list[str]]:
    errors: list[str] = []
    if isinstance(raw, (dict, list)):
        obj = raw
    else:
        if not isinstance(raw, str) or not raw.strip():
            return None, ["LLM 响应为空或不是字符串"]
        try:
            obj = json.loads(raw)
        except json.JSONDecodeError as exc:
            return None, [f"LLM 响应不是合法 JSON：{exc}"]

    if not isinstance(obj, dict):
        return None, ["LLM 响应顶层必须是 JSON 对象"]

    keys = set(obj.keys())
    extra = sorted(keys - LLM_OUTPUT_KEYS)
    missing = sorted(LLM_OUTPUT_KEYS - keys)
    for k in extra:
        if k in POISON_KEYS:
            errors.append(f"禁止字段 {k}：不允许 LLM 自行申报新词/白名单")
        else:
            errors.append(f"不允许的额外字段：{k}")
    for k in missing:
        errors.append(f"缺少字段：{k}")

    draft_text = obj.get("draft_text")
    if not isinstance(draft_text, str) or not draft_text.strip():
        errors.append("draft_text 必须是非空字符串")
    questions = obj.get("questions")
    if not isinstance(questions, list):
        errors.append("questions 必须是列表")
    else:
        if len(questions) != reading.READING_CONFIG_DEFAULTS["questions_per_story"]:
            errors.append("questions 必须恰好 3 道")
        for i, q in enumerate(questions):
            if not isinstance(q, dict):
                errors.append(f"questions[{i}] 必须是对象")
                continue
            qkeys = set(q.keys())
            qextra = sorted(qkeys - LLM_QUESTION_KEYS)
            qmissing = sorted(LLM_QUESTION_KEYS - qkeys)
            for k in qextra:
                errors.append(f"questions[{i}] 不允许的额外字段：{k}")
            for k in qmissing:
                errors.append(f"questions[{i}] 缺少字段：{k}")
            if "question" in q and (not isinstance(q["question"], str) or not q["question"].strip()):
                errors.append(f"questions[{i}].question 必须是非空字符串")
            if "evidence" in q and (not isinstance(q["evidence"], str) or not q["evidence"].strip()):
                errors.append(f"questions[{i}].evidence 必须是非空字符串")
            if "options" in q:
                opts = q["options"]
                if not isinstance(opts, list) or len(opts) != reading.READING_CONFIG_DEFAULTS["options_per_question"]:
                    errors.append(f"questions[{i}].options 必须恰好 3 个字符串")
                else:
                    if any(not isinstance(o, str) or not o.strip() for o in opts):
                        errors.append(f"questions[{i}].options 每项必须是非空字符串")
                    elif len({o.strip() for o in opts}) != len(opts):
                        errors.append(f"questions[{i}].options 必须互不相同")
            if "correct_option" in q and (not isinstance(q["correct_option"], str) or not q["correct_option"].strip()):
                errors.append(f"questions[{i}].correct_option 必须是非空字符串")

    if errors:
        return None, errors
    # 只保留协议允许的字段
    clean_qs = []
    for q in questions:
        clean_qs.append({
            "question": q["question"],
            "options": list(q["options"]),
            "correct_option": q["correct_option"],
            "evidence": q["evidence"],
        })
    return {"draft_text": draft_text, "questions": clean_qs}, []


# ---------------------------------------------------------------------------
# 内容校验（结构 + 边界 + evidence）
# ---------------------------------------------------------------------------

def validate_draft(kb, glossary: dict, scene_id: str, draft: dict, config: dict) -> dict:
    errors: list[dict] = []
    text = draft["draft_text"]
    questions = draft["questions"]

    # 用 D2-1 冻结的 validate_story_structure 做题目结构一致性校验
    candidate = {
        "story_id": "candidate", "version": 1, "scene_id": scene_id,
        "title": "candidate", "text": text, "word_count": 0,
        "questions": [
            {"question_id": f"q{i + 1}", **q} for i, q in enumerate(questions)
        ],
        "new_words": [], "check_report": {}, "attempt_count": 1,
        "status": "draft", "created_at": _now_iso(),
    }
    try:
        reading.validate_story_structure(candidate)
    except reading.ReadingDataError as exc:
        errors.append({"kind": "structure", "location": "story", "message": str(exc)})

    story_report = reading.check_with_whitelist(kb, text, glossary, scene_id)
    wc = story_report["word_count"]
    min_w = config.get("story_min_words", 50)
    max_w = config.get("story_max_words", 100)
    if wc < min_w or wc > max_w:
        errors.append({
            "kind": "word_count", "location": "story",
            "message": f"故事词数 {wc} 不在 {min_w}-{max_w} 范围内",
        })
    if not story_report["ok"]:
        if story_report["unknown_words"]:
            errors.append({
                "kind": "unknown_words", "location": "story", "text": text,
                "unknown_words": _unknown_evidence(text, story_report["unknown_words"]),
            })
        if story_report["grammar_flags"]:
            errors.append({
                "kind": "grammar_flags", "location": "story", "text": text,
                "grammar_flags": _grammar_evidence(text, story_report["grammar_flags"]),
            })

    question_reports = []
    for i, q in enumerate(questions):
        for field in ("question", "correct_option"):
            t = q[field]
            rep = reading.check_with_whitelist(kb, t, glossary, scene_id)
            question_reports.append({"question_index": i, "field": field, "text": t, "report": rep})
            if not rep["ok"]:
                if rep["unknown_words"]:
                    errors.append({
                        "kind": "question_boundary" if field == "question" else "answer_option_boundary",
                        "location": f"question_{i + 1}_{field}", "text": t,
                        "unknown_words": _unknown_evidence(t, rep["unknown_words"]),
                    })
                if rep["grammar_flags"]:
                    errors.append({
                        "kind": "question_boundary" if field == "question" else "answer_option_boundary",
                        "location": f"question_{i + 1}_{field}", "text": t,
                        "grammar_flags": _grammar_evidence(t, rep["grammar_flags"]),
                    })
        for oi, opt in enumerate(q["options"]):
            rep = reading.check_with_whitelist(kb, opt, glossary, scene_id)
            question_reports.append({"question_index": i, "field": f"option_{oi}", "text": opt, "report": rep})
            if not rep["ok"]:
                if rep["unknown_words"]:
                    errors.append({
                        "kind": "option_boundary",
                        "location": f"question_{i + 1}_option_{oi + 1}", "text": opt,
                        "unknown_words": _unknown_evidence(opt, rep["unknown_words"]),
                    })
                if rep["grammar_flags"]:
                    errors.append({
                        "kind": "option_boundary",
                        "location": f"question_{i + 1}_option_{oi + 1}", "text": opt,
                        "grammar_flags": _grammar_evidence(opt, rep["grammar_flags"]),
                    })
        ev = q["evidence"].strip()
        if ev not in text:
            errors.append({
                "kind": "evidence_not_in_story", "location": f"question_{i + 1}_evidence",
                "evidence": q["evidence"], "text": q["evidence"],
                "message": "evidence 不是故事原文的连续子串",
            })

    return {
        "ok": not errors,
        "errors": errors,
        "story_report": story_report,
        "question_reports": question_reports,
    }


# ---------------------------------------------------------------------------
# Prompt 构造
# ---------------------------------------------------------------------------

def _allowed_boundary_lines(glossary: dict, scene_id: str, kb_obj) -> list[str]:
    """把程序托管的完整词汇/语法/场景专名边界注入提示词（只读 KB，不硬编码词表）。"""
    if kb_obj is None:
        return []
    words = sorted(kb_obj.allowed_words())
    grammar_items = []
    grammar_map = getattr(kb_obj, "grammar", {}) or {}
    for gid in sorted(kb_obj.allowed_grammar()):
        item = grammar_map.get(gid)
        label = item.get("name") if isinstance(item, dict) else None
        grammar_items.append(f"{label}（{gid}）" if label and label != gid else gid)
    scene = reading.get_scene(glossary, scene_id)
    names = []
    for bucket in ("characters", "places"):
        for entry in scene.get(bucket, []):
            if isinstance(entry, dict) and isinstance(entry.get("canonical"), str):
                names.append(entry["canonical"])
    names = sorted(set(names))
    return [
        f"孩子已确认的可使用词汇（完整清单，共 {len(words)} 词；故事正文、题干和所有选项都必须只使用这里的词以及下方允许的专名）：",
        ", ".join(words),
        "允许的语法范围（完整清单）：" + ("；".join(grammar_items) if grammar_items else "无"),
        "本场景允许使用的专名（只能原样使用以下名称，其他专名禁止）：" + (", ".join(names) if names else "无"),
        "强制约束：不在上述词汇表中的普通词，即使很简单、很常见，也不得擅自使用；不得自行扩充白名单，不得通过 new_words/approved_words/whitelist/known_words 等字段宣告任何词合法。",
        "如果情节需要表达的概念对应的英文词不在上述清单中，必须换用清单内的词简化表达或改写情节，绝不能不换词硬写；输出前逐词自检 draft_text、question、options、correct_option 中的每个词（含专名）是否都在允许范围内。",
    ]


def build_initial_prompt(glossary: dict, scene_id: str, config: dict, kb_obj=None) -> str:
    scene = reading.get_scene(glossary, scene_id)
    min_w = config.get("story_min_words", 50)
    max_w = config.get("story_max_words", 100)
    n_q = config.get("questions_per_story", 3)
    n_opt = config.get("options_per_question", 3)
    lines = [
        f"请用英语写一篇 {min_w}-{max_w} 词的《三国演义》改编故事，场景：{scene.get('title_zh', scene_id)}（scene_id={scene_id}）。",
        f"要求：只使用孩子已确认的词汇和基础语法；每篇 {n_q} 道三选一理解题，每题 {n_opt} 个不同选项，"
        "correct_option 必须在选项中，evidence 必须逐字摘自故事原文的连续片段。",
        *_allowed_boundary_lines(glossary, scene_id, kb_obj),
        "只允许返回严格 JSON 对象，且只能包含 draft_text 和 questions 两个字段；"
        "题目字段只允许 question、options、correct_option、evidence。",
        "禁止返回 new_words、approved_words、whitelist、known_words 等任何自报新词字段。",
    ]
    return "\n".join(lines) + "\n"


def build_rewrite_prompt(glossary: dict, scene_id: str, config: dict, attempt: int,
                         previous_draft: dict | None, previous_errors: list[dict],
                         raw_response=None, kb_obj=None) -> str:
    """重写 prompt 必须带完整边界、上一轮未知词/语法/题目证据和修复要求。"""
    scene = reading.get_scene(glossary, scene_id)
    min_w = config.get("story_min_words", 50)
    max_w = config.get("story_max_words", 100)
    lines = [
        f"这是重写尝试 attempt={attempt}（第 {attempt} 次重写，共最多 2 次重写）。",
        f"场景：{scene.get('title_zh', scene_id)}（scene_id={scene_id}）。",
        f"请重写整篇故事，词数仍为 {min_w}-{max_w} 词，并确保正文和 3 道题（题干+全部选项）全部通过知识边界检查。",
        *_allowed_boundary_lines(glossary, scene_id, kb_obj),
        "上一轮失败证据如下（必须逐项修复；不得新增 any 自报新词字段）：",
    ]
    if previous_draft:
        lines.append("上一轮故事正文：")
        lines.append(previous_draft.get("draft_text", ""))
        lines.append("上一轮题目：" + json.dumps(previous_draft.get("questions", []), ensure_ascii=False))
    elif raw_response is not None:
        lines.append("上一轮响应无法通过 JSON Schema 校验，原始片段：" + str(raw_response)[:500])

    any_evidence = False
    for err in previous_errors:
        kind = err.get("kind")
        if kind == "unknown_words":
            any_evidence = True
            lines.append(f"[{err.get('location', 'story')}] 超纲未知词及原句证据：")
            for u in err.get("unknown_words", []):
                lines.append(f"- 未知词 {u['word']}：原句 \"{u.get('sentence', '')}\"")
        elif kind == "grammar_flags":
            any_evidence = True
            lines.append(f"[{err.get('location', 'story')}] 超纲语法及原句证据：")
            for g in err.get("grammar_flags", []):
                lines.append(
                    f"- 语法 {g.get('feature', '')}（{g.get('label', '')}），证据 {g.get('evidence', [])}："
                    f"原句 \"{g.get('sentence', '')}\""
                )
        elif kind in {"question_boundary", "option_boundary", "answer_option_boundary"}:
            any_evidence = True
            lines.append(f"[{err.get('location')}] 题目/选项超纲，文本：\"{err.get('text', '')}\"")
            for u in err.get("unknown_words", []):
                lines.append(f"  - 未知词 {u['word']}：原句 \"{u.get('sentence', '')}\"")
            for g in err.get("grammar_flags", []):
                lines.append(f"  - 超纲语法 {g.get('feature', '')}（{g.get('label', '')}），证据 {g.get('evidence', [])}")
        elif kind == "evidence_not_in_story":
            any_evidence = True
            lines.append(
                f"[{err.get('location')}] evidence 不是故事原文连续子串：\"{err.get('evidence', '')}\"；"
                "必须改成故事正文中逐字存在的句子。"
            )
        elif kind in {"schema", "structure", "word_count"}:
            lines.append(f"[{err.get('location', 'story')}] {err.get('message', '')}")
        else:
            lines.append(str(err))
    if not any_evidence:
        lines.append("上一轮响应未通过 Schema/结构校验，请严格返回合法 JSON（只含 draft_text 与 questions）。")

    lines += [
        "修复要求：逐词替换所有超纲词、改写所有超纲语法；只使用已确认词汇和基础语法。",
        "不得通过任何方式自行申报新词；new_words/approved_words/whitelist 等字段会被严格 Schema 直接拒绝。",
        "整篇正文与三道题全部重新检查，不能只改局部。",
        "只返回严格 JSON 对象：{\"draft_text\": \"...\", \"questions\": [{\"question\": \"...\", \"options\": [\"...\",\"...\",\"...\"], \"correct_option\": \"...\", \"evidence\": \"...\"}]}。",
    ]
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# 存储辅助
# ---------------------------------------------------------------------------

def _atomic_write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def _load_stories(path: Path) -> dict:
    if not path.exists():
        return {"schema_version": reading.READING_SCHEMA_VERSION, "stories": {}}
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("stories"), dict):
        raise reading.ReadingDataError("reading_stories.json 结构损坏")
    return data


def _next_version(stories: dict, story_id: str) -> int:
    versions = [
        int(s.get("version", 0)) for s in stories.values()
        if isinstance(s, dict) and s.get("story_id") == story_id
    ]
    return max(versions, default=0) + 1


# ---------------------------------------------------------------------------
# 核心状态机
# ---------------------------------------------------------------------------

class ReadingEngine:
    def __init__(self, kb, glossary: dict, base_dir: str | Path, llm, config: dict | None = None):
        self.kb = kb
        self.glossary = glossary
        self.base_dir = Path(base_dir)
        self.llm = llm
        self.config = dict(reading.READING_CONFIG_DEFAULTS)
        cfg_path = self.base_dir / "reading_config.json"
        if config is not None:
            self.config.update(config)
        elif cfg_path.exists():
            self.config.update(json.loads(cfg_path.read_text(encoding="utf-8")))
        self.stories_path = self.base_dir / "reading_stories.json"
        self.failed_path = self.base_dir / "failed_attempts.jsonl"

    def _effective_max_attempts(self) -> int:
        """最大轮次（初稿+最多两次重写）是代码级不变量：只允许配置为 1~3 的整数。"""
        raw = self.config.get("max_attempts", 3)
        if isinstance(raw, bool) or not isinstance(raw, int) or not (1 <= raw <= 3):
            raise reading.ReadingDataError(
                f"reading_config.max_attempts 必须是 1~3 的整数，实际为 {raw!r}"
            )
        return raw

    def _secret_for_redaction(self):
        cfg = getattr(self.llm, "config", None)
        if isinstance(cfg, reading_llm.LLMConfig):
            try:
                return reading_llm.resolve_api_key(cfg)
            except Exception:
                return None
        return None

    def _create_context(self, max_attempts: int) -> reading_llm.GenerationContext:
        cfg = getattr(self.llm, "config", None)
        if isinstance(cfg, reading_llm.LLMConfig):
            return reading_llm.create_generation_context_for_config(cfg, max_attempts)
        # FakeLLM 不读取上下文；仍按设计为每次 generate_story 建独立上下文，默认值与配置模板一致。
        return reading_llm.create_generation_context(120, max_attempts, 2)

    def _safe_preview(self, raw, secret) -> str:
        if isinstance(raw, str):
            text = raw
        else:
            text = json.dumps(raw, ensure_ascii=False)
        return reading_llm.redact_preview(text, secret=secret, max_length=1000)

    def _llm_error_attempt(self, attempt: int, exc: Exception, kind: str, secret) -> dict:
        err = {"kind": kind, "location": "llm"}
        code = getattr(exc, "error_code", None)
        if isinstance(code, str) and code:
            err["error_code"] = code
        status = getattr(exc, "status_code", None)
        if isinstance(status, int) and not isinstance(status, bool):
            err["status_code"] = status
        raw_msg = getattr(exc, "message", None) or str(exc)
        err["message"] = reading_llm.sanitize_error_message(raw_msg, secret=secret)
        return {
            "attempt": attempt,
            "ok": False,
            "errors": [err],
            "story_check": None,
            "question_checks": [],
            "raw_response_preview": "",
        }

    def _sanitize_for_log(self, value, secret):
        """失败日志脱敏：递归处理所有字符串字段（含 errors 证据、story_check/question_checks）。"""
        if isinstance(value, str):
            return reading_llm.redact_text(value, secret=secret)
        if isinstance(value, list):
            return [self._sanitize_for_log(v, secret) for v in value]
        if isinstance(value, dict):
            return {k: self._sanitize_for_log(v, secret) for k, v in value.items()}
        return value

    @staticmethod
    def _word_in_text(word, text) -> bool:
        if not isinstance(word, str) or not word.strip():
            return False
        if not isinstance(text, str) or not text:
            return False
        return re.search(rf"(?<![A-Za-z]){re.escape(word.strip())}(?![A-Za-z])", text, re.IGNORECASE) is not None

    def _prune_uncollectable_evidence(self, attempt_records: list[dict]) -> None:
        """脱敏后若某超纲词已不再出现在证据原句中，剔除该条，避免泄漏或 pending 收集报错。"""
        for rec in attempt_records:
            for err in rec.get("errors", []):
                if not isinstance(err, dict):
                    continue
                unknown = err.get("unknown_words")
                if isinstance(unknown, list):
                    err["unknown_words"] = [
                        item for item in unknown
                        if isinstance(item, dict)
                        and self._word_in_text(item.get("word"), item.get("sentence"))
                    ]

    def _finalize_failure(self, scene_id: str, story_id: str, attempt_records: list[dict],
                          pending_store, secret) -> dict:
        """失败统一出口：先完整落盘带唯一 failure_id 的记录，成功后才收集 pending。"""
        attempt_records = self._sanitize_for_log(attempt_records, secret)
        self._prune_uncollectable_evidence(attempt_records)
        created_at = _now_iso()
        failure_reasons = []
        for r in attempt_records:
            for e in r.get("errors", []):
                msg = e.get("message") or e.get("kind")
                if msg:
                    failure_reasons.append(
                        reading_llm.sanitize_error_message(msg, secret=secret)
                    )
        record = {
            "type": "failed_generation",
            "failure_id": f"{story_id}:{scene_id}:{created_at}:{uuid.uuid4().hex[:8]}",
            "scene_id": scene_id,
            "story_id": story_id,
            "attempt_count": len(attempt_records),
            "failure_reasons": failure_reasons,
            "attempts": attempt_records,
            "created_at": created_at,
        }
        # D2-3：经 reading_pending 只追加单条并逐行校验损坏；失败记录落盘成功后才收集 pending。
        reading_pending.append_failed_attempt(self.failed_path, record)
        if pending_store is not None:
            pending_store.collect_from_failed_record(record)
        return {
            "ok": False, "published": False, "attempts": len(attempt_records),
            "attempt_records": attempt_records, "failure_record": record,
        }

    def generate_story(self, scene_id: str, story_id: str | None = None, pending_store=None) -> dict:
        reading.get_scene(self.glossary, scene_id)  # 校验 scene_id
        max_attempts = self._effective_max_attempts()
        story_id = story_id or f"story_{scene_id}"
        # 先校验 max_attempts，再创建本次唯一 GenerationContext；结束（含异常）由上下文管理器 reset。
        ctx = self._create_context(max_attempts)
        secret = self._secret_for_redaction()
        with reading_llm.generation_context(ctx):
            return self._generate_story_with_context(
                scene_id, story_id, max_attempts, pending_store, secret
            )

    def _generate_story_with_context(self, scene_id: str, story_id: str, max_attempts: int,
                                     pending_store, secret) -> dict:
        attempt_records: list[dict] = []
        previous_errors: list[dict] = []
        previous_draft: dict | None = None
        previous_raw = None

        for attempt in range(max_attempts):
            if attempt == 0:
                prompt = build_initial_prompt(self.glossary, scene_id, self.config, self.kb)
            else:
                prompt = build_rewrite_prompt(
                    self.glossary, scene_id, self.config, attempt,
                    previous_draft, previous_errors, previous_raw, self.kb,
                )
            try:
                raw = self.llm.generate(prompt, attempt)
            except reading_llm.LLMTransportError as exc:
                # 传输类终止：不伪造输出、不进入下一内容轮；保留既有轮次证据后统一写失败日志。
                attempt_records.append(self._llm_error_attempt(attempt, exc, "llm_transport", secret))
                return self._finalize_failure(scene_id, story_id, attempt_records, pending_store, secret)
            except reading_llm.LLMRequestError as exc:
                # 4xx 鉴权/参数错误：不重试、立即终止、不发布。
                attempt_records.append(self._llm_error_attempt(attempt, exc, "llm_request", secret))
                return self._finalize_failure(scene_id, story_id, attempt_records, pending_store, secret)
            except reading_llm.LLMResponseFormatError as exc:
                # HTTP 200 但响应结构非法/超限/禁 tool_calls：按一次内容失败进入重写状态机。
                err_attempt = self._llm_error_attempt(attempt, exc, "llm_response_format", secret)
                attempt_records.append(err_attempt)
                previous_errors = err_attempt["errors"]
                previous_draft = None
                previous_raw = None
                continue

            draft, schema_errors = parse_and_validate_schema(raw)
            if schema_errors:
                errors = [{"kind": "schema", "location": "response", "message": e} for e in schema_errors]
                validation = {
                    "ok": False, "errors": errors,
                    "story_report": None, "question_reports": [],
                }
            else:
                validation = validate_draft(self.kb, self.glossary, scene_id, draft, self.config)

            attempt_records.append({
                "attempt": attempt,
                "ok": validation["ok"],
                "errors": validation["errors"],
                "story_check": validation.get("story_report"),
                "question_checks": validation.get("question_reports", []),
                "raw_response_preview": self._safe_preview(raw, secret),
            })

            if validation["ok"]:
                story = self._build_story(scene_id, story_id, draft, validation, attempt + 1)
                stories_data = _load_stories(self.stories_path)
                key = f"{story['story_id']}#v{story['version']}"
                if key in stories_data["stories"]:
                    raise reading.ReadingDataError(f"已发布版本不可覆盖：{key}")
                stories_data["stories"][key] = story
                _atomic_write_json(self.stories_path, stories_data)
                return {
                    "ok": True, "published": True, "story": story,
                    "attempts": attempt + 1, "attempt_records": attempt_records,
                    "story_key": key,
                }

            previous_errors = validation["errors"]
            previous_draft = draft
            previous_raw = raw

        # 全部内容轮失败：只写诊断日志，绝不写正式故事库
        return self._finalize_failure(scene_id, story_id, attempt_records, pending_store, secret)

    def _build_story(self, scene_id: str, story_id: str, draft: dict, validation: dict, attempts: int) -> dict:
        stories_data = _load_stories(self.stories_path)
        version = _next_version(stories_data["stories"], story_id)
        scene = reading.get_scene(self.glossary, scene_id)
        rep = validation["story_report"]
        questions = []
        for i, q in enumerate(draft["questions"]):
            questions.append({
                "question_id": f"q{i + 1}",
                "question": q["question"],
                "options": list(q["options"]),
                "correct_option": q["correct_option"],
                "evidence": q["evidence"],
            })
        story = {
            "story_id": story_id,
            "version": version,
            "scene_id": scene_id,
            "title": scene.get("title_zh", scene_id),
            "text": draft["draft_text"],
            "word_count": rep["word_count"],
            "questions": questions,
            "new_words": rep.get("new_words_used", []),
            "check_report": rep,
            "attempt_count": attempts,
            "status": "published",
            "created_at": _now_iso(),
        }
        reading.validate_story_structure(story)
        return story