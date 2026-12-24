"""第二阶段 B1：阅读查词与句子讲解（本地优先 + LLM 兜底）。

设计稿：PHASE2_B1_DESIGN.md（v3，GPT 终裁授权）。

边界：
- 只新增本模块与 reading_explain_cache.json；不改 kb.py、reading.py、reading_engine.py、
  reading_records.py、reading_llm.py 等冻结模块，只读调用它们；
- 讲解内容由模型生成，不参与知识边界判定，不影响孩子的词汇档案与阅读判分；
- 送模型的内容只有「单词 + 该句英文」，不含孩子姓名、照片、家长口述等任何个人信息；
- 失败不写缓存；降级返回也不写缓存（保证下次重试仍能真正调用模型）；
- 缓存损坏时明确拒绝读写，绝不覆盖原文件。
"""
from __future__ import annotations

import json
import os
import re
import tempfile
import threading
from pathlib import Path
from typing import Any

import kb as kb_module
import reading
import reading_llm

CACHE_SCHEMA_VERSION = 1
DEFAULT_CHILD_ID = "default"
CHILD_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
DEFAULT_MEANINGS_PATH = Path(__file__).with_name("training_meanings.json")

SENTENCE_END_CHARS = ".!?"
SENTENCE_WS_CHARS = " \t\r\n"

MAX_WORD_LEN = 64
MAX_SENTENCE_LEN = 600
MAX_FIELD_LEN = 400

ALLOWED_WORD_FIELDS = {"lemma", "pos", "meaning_zh", "context_meaning_zh"}
ALLOWED_SENTENCE_FIELDS = {"explanation_zh", "translation_zh"}

SOURCE_GLOSSARY = "glossary"
SOURCE_LOCAL = "local"
SOURCE_LLM = "llm"
SOURCE_LOCAL_LLM = "local+llm"

ERROR_MESSAGES = {
    "invalid_request": "这次讲解请求有误，请重新点一次。",
    "story_not_found": "没有找到这篇故事，请回到首页重新选择。",
    "explain_failed": "讲解暂时失败，可以再试一次。",
    "explain_unavailable": "讲解服务暂时不可用，可以稍后再试。",
    "explain_cache_corrupt": "讲解缓存文件已损坏，请联系家长处理。",
}

_LOCK = threading.RLock()


class ExplainError(Exception):
    """讲解错误；status/code 供服务层直接映射为安全 HTTP 错误。"""

    def __init__(self, status: int, code: str, message_zh: str | None = None):
        super().__init__(code)
        self.status = int(status)
        self.code = code
        self.message_zh = message_zh or ERROR_MESSAGES.get(code, "讲解暂时失败，可以再试一次。")


# ---------------------------------------------------------------------------
# 文本切分（服务端权威；前端必须用同一规则计算 token_idx / sent_idx）
# ---------------------------------------------------------------------------

def normalize_apostrophes(text: str) -> str:
    return kb_module.normalize_text(text)


def tokenize(text: str) -> list[dict]:
    """与 reading.TOKEN_RE 同口径切词，返回带 index/span 的 token 列表。"""
    norm = normalize_apostrophes(text)
    out: list[dict] = []
    for i, m in enumerate(reading.TOKEN_RE.finditer(norm)):
        out.append({"index": i, "surface": m.group(0), "start": m.start(), "end": m.end()})
    return out


def split_sentences(text: str) -> list[str]:
    """确定性切句：句末标点后紧跟空白或文本结尾即断句。"""
    norm = normalize_apostrophes(text)
    out: list[str] = []
    buf: list[str] = []
    for i, ch in enumerate(norm):
        buf.append(ch)
        if ch in SENTENCE_END_CHARS:
            nxt = norm[i + 1] if i + 1 < len(norm) else ""
            if nxt == "" or nxt in SENTENCE_WS_CHARS:
                sentence = "".join(buf).strip()
                if sentence:
                    out.append(sentence)
                buf = []
    tail = "".join(buf).strip()
    if tail:
        out.append(tail)
    return out


def _norm_ws(value: str) -> str:
    return " ".join(str(value).split())


# ---------------------------------------------------------------------------
# 缓存：原子写 + 损坏拒收（不覆盖原文件）
# ---------------------------------------------------------------------------

def _default_cache() -> dict:
    return {"schema_version": CACHE_SCHEMA_VERSION, "entries": {}}


class ExplainCache:
    def __init__(self, path: str | os.PathLike[str]):
        self.path = Path(path)

    def _read(self) -> dict:
        if not self.path.exists():
            return _default_cache()
        try:
            raw = self.path.read_text(encoding="utf-8")
            data = json.loads(raw)
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            raise ExplainError(500, "explain_cache_corrupt") from None
        if not isinstance(data, dict):
            raise ExplainError(500, "explain_cache_corrupt")
        if isinstance(data.get("schema_version"), bool) or data.get("schema_version") != CACHE_SCHEMA_VERSION:
            raise ExplainError(500, "explain_cache_corrupt")
        entries = data.get("entries")
        if not isinstance(entries, dict):
            raise ExplainError(500, "explain_cache_corrupt")
        for key, value in entries.items():
            if not isinstance(key, str) or not isinstance(value, dict):
                raise ExplainError(500, "explain_cache_corrupt")
        return data

    def get(self, key: str) -> dict | None:
        with _LOCK:
            data = self._read()
            value = data["entries"].get(key)
            return dict(value) if isinstance(value, dict) else None

    def set(self, key: str, value: dict) -> None:
        """写入前必须先成功读取；缓存损坏时拒绝写入，不覆盖原文件。"""
        with _LOCK:
            data = self._read()
            data["entries"][key] = dict(value)
            self._atomic_write(data)

    def _atomic_write(self, data: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd = None
        tmp_name = None
        try:
            fd, tmp_name = tempfile.mkstemp(prefix=f".{self.path.name}.", suffix=".tmp",
                                            dir=str(self.path.parent))
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fp:
                fd = None
                json.dump(data, fp, ensure_ascii=False, indent=2)
                fp.write("\n")
                fp.flush()
                os.fsync(fp.fileno())
            os.replace(tmp_name, self.path)
            tmp_name = None
        except ExplainError:
            raise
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
            raise ExplainError(503, "explain_unavailable") from exc


# ---------------------------------------------------------------------------
# 严格解析（多余字段 / 非法 JSON / 代码围栏 一律判失败）
# ---------------------------------------------------------------------------

def _parse_strict_object(raw: Any, allowed: set[str]) -> dict:
    if not isinstance(raw, str) or not raw.strip():
        raise _ParseFailure("empty_response")
    text = raw.strip()
    if "```" in text:
        raise _ParseFailure("code_fence")
    try:
        obj = json.loads(text)
    except json.JSONDecodeError:
        raise _ParseFailure("invalid_json") from None
    if not isinstance(obj, dict):
        raise _ParseFailure("not_object")
    if set(obj.keys()) - allowed:
        raise _ParseFailure("extra_fields")
    for key in allowed:
        if key not in obj:
            raise _ParseFailure("missing_field")
        value = obj[key]
        if not isinstance(value, str):
            raise _ParseFailure("field_not_string")
        if len(value) > MAX_FIELD_LEN:
            raise _ParseFailure("field_too_long")
    return obj


class _ParseFailure(Exception):
    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


# ---------------------------------------------------------------------------
# 提示词（只含单词与该句英文）
# ---------------------------------------------------------------------------

def build_word_prompt(word: str, sentence: str) -> str:
    return (
        "TASK: WORD\n"
        "你是一位给小学生讲解英语单词的小老师。\n"
        "请只根据下面的单词和句子，输出一个 JSON 对象；不要输出任何其他文字，不要使用代码块。\n"
        "只允许出现这四个字段：lemma（单词原形）、pos（词性）、meaning_zh（中文释义）、"
        "context_meaning_zh（这个单词在这句话里的中文意思）。\n"
        "四个字段都必须是字符串；释义要简短、适合小学生。\n"
        f"WORD: {word}\n"
        f"SENTENCE: {sentence}\n"
    )


def build_sentence_prompt(sentence: str) -> str:
    return (
        "TASK: SENTENCE\n"
        "你是一位给小学生讲解英语句子的小老师。\n"
        "请只根据下面这句英文，输出一个 JSON 对象；不要输出任何其他文字，不要使用代码块。\n"
        "只允许出现这两个字段：explanation_zh（用简单中文解释这句话在说什么）、"
        "translation_zh（这句话的中文翻译）。\n"
        "两个字段都必须是字符串；解释要简短、适合小学生。\n"
        f"SENTENCE: {sentence}\n"
    )


# ---------------------------------------------------------------------------
# 演示用 Fake Provider（仅 fake 模式使用；不联网）
# ---------------------------------------------------------------------------

class FakeExplainProvider:
    """确定性演示讲解；只在 fake 模式使用，真实模式绝不启用。"""

    def __init__(self) -> None:
        self.calls = 0

    def generate(self, prompt: str, attempt: int = 0) -> str:
        self.calls += 1
        if "TASK: SENTENCE" in prompt:
            sentence = ""
            for line in prompt.splitlines():
                if line.startswith("SENTENCE: "):
                    sentence = line[len("SENTENCE: "):]
            return json.dumps({
                "explanation_zh": f"（演示讲解）这句话在讲：{sentence}",
                "translation_zh": f"（演示翻译）{sentence}",
            }, ensure_ascii=False)
        word = ""
        sentence = ""
        for line in prompt.splitlines():
            if line.startswith("WORD: "):
                word = line[len("WORD: "):]
            elif line.startswith("SENTENCE: "):
                sentence = line[len("SENTENCE: "):]
        return json.dumps({
            "lemma": word.lower(),
            "pos": "noun",
            "meaning_zh": f"（演示讲解）{word} 的意思",
            "context_meaning_zh": f"（演示讲解）在这句话里：{sentence}",
        }, ensure_ascii=False)


# ---------------------------------------------------------------------------
# 讲解器
# ---------------------------------------------------------------------------

class ReadingExplainer:
    def __init__(
        self,
        *,
        cache_path: str | os.PathLike[str],
        kb_obj: Any,
        glossary: dict,
        provider: Any = None,
        meanings_path: str | os.PathLike[str] | None = None,
    ) -> None:
        self.cache = ExplainCache(cache_path)
        self.kb = kb_obj
        self.glossary = glossary
        self.provider = provider
        self.meanings = self._load_verified_meanings(meanings_path or DEFAULT_MEANINGS_PATH)

    # -- 本地数据 ---------------------------------------------------------

    @staticmethod
    def _load_verified_meanings(path: str | os.PathLike[str]) -> dict[str, dict]:
        try:
            data = json.loads(Path(path).read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            raise ExplainError(503, "explain_unavailable") from None
        if not isinstance(data, dict):
            raise ExplainError(503, "explain_unavailable")
        out: dict[str, dict] = {}
        for word, entry in data.items():
            if not isinstance(entry, dict) or entry.get("verified") is not True:
                continue
            meanings = entry.get("meanings")
            if not isinstance(meanings, list) or not meanings:
                continue
            texts = [str(m).strip() for m in meanings if isinstance(m, str) and str(m).strip()]
            if not texts:
                continue
            pos = entry.get("part_of_speech")
            out[str(word).strip().lower()] = {
                "meaning": "；".join(texts),
                "pos": str(pos).strip() if isinstance(pos, str) else "",
            }
        return out

    def _glossary_hit(self, story: dict, token: dict) -> dict | None:
        scene_id = story.get("scene_id")
        if not isinstance(scene_id, str):
            return None
        try:
            names = reading.allowed_names(self.glossary, scene_id)
        except reading.SceneGlossaryError:
            return None
        norm_text = normalize_apostrophes(story.get("text") or "")
        ordered = sorted(names.values(), key=lambda m: (-len(m["surface"].split()), -len(m["surface"])))
        for meta in ordered:
            surface = meta["surface"]
            pat = re.compile(reading.WORD_BOUNDARY_LEFT + re.escape(surface) + reading.WORD_BOUNDARY_RIGHT,
                             re.IGNORECASE)
            for m in pat.finditer(norm_text):
                if m.start() <= token["start"] and token["end"] <= m.end():
                    return {
                        "canonical": meta["canonical"],
                        "zh": meta["zh"],
                        "kind": meta["kind"],
                    }
        return None

    def _kb_hit(self, word_lower: str) -> dict | None:
        """本地词库命中：词性只来自 KB 已确认词条；释义优先 KB，其次已核验释义表。"""
        allowed = self.kb.allowed_words()
        root = (kb_module.IRREGULAR_PAST.get(word_lower)
                or kb_module.IRREGULAR_PARTICIPLE.get(word_lower)
                or word_lower)
        lemma = None
        if root in allowed:
            lemma = root
        else:
            cands = kb_module._base_forms(word_lower) | kb_module._base_forms(root)
            hits = sorted(cands & allowed)
            if hits:
                lemma = hits[0]
        if lemma is None:
            return None
        item = self.kb.vocab.get(lemma) or {}
        pos = str(item.get("pos") or "").strip()
        meaning = str(item.get("meaning") or "").strip()
        if not meaning:
            local = self.meanings.get(lemma)
            if local:
                meaning = local["meaning"]
        return {"lemma": lemma, "pos": pos, "meaning": meaning}

    # -- LLM 调用 ---------------------------------------------------------

    def _call_llm(self, prompt: str) -> tuple[str | None, str | None]:
        """返回 (raw, failure_code)；成功时 failure_code 为 None。"""
        provider = self.provider
        if provider is None:
            return None, "explain_unavailable"
        try:
            raw = provider.generate(prompt, 0)
        except reading_llm.LLMConfigError:
            return None, "explain_unavailable"
        except reading_llm.LLMTransportError:
            return None, "explain_unavailable"
        except reading_llm.LLMRequestError:
            return None, "explain_unavailable"
        except reading_llm.LLMResponseFormatError:
            return None, "explain_failed"
        except reading_llm.LLMError:
            return None, "explain_failed"
        except Exception:
            return None, "explain_unavailable"
        return raw, None

    @staticmethod
    def _status_for(failure_code: str) -> int:
        return 422 if failure_code == "explain_failed" else 503

    # -- 校验辅助 ---------------------------------------------------------

    @staticmethod
    def _validate_common(child_id: Any, story: Any) -> str:
        if not isinstance(child_id, str) or not CHILD_ID_RE.fullmatch(child_id):
            raise ExplainError(400, "invalid_request")
        if not isinstance(story, dict):
            raise ExplainError(404, "story_not_found")
        if not isinstance(story.get("story_id"), str) or not story["story_id"]:
            raise ExplainError(404, "story_not_found")
        version = story.get("version")
        if isinstance(version, bool) or not isinstance(version, int) or version < 1:
            raise ExplainError(404, "story_not_found")
        if not isinstance(story.get("text"), str) or not story["text"].strip():
            raise ExplainError(404, "story_not_found")
        return child_id

    @staticmethod
    def _check_index(value: Any) -> int:
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ExplainError(400, "invalid_request")
        return value

    # -- 对外接口 ---------------------------------------------------------

    def explain_word(self, *, child_id: str, story: dict, token_idx: Any, word: Any,
                     need_context: bool = False) -> dict:
        child_id = self._validate_common(child_id, story)
        idx = self._check_index(token_idx)
        if not isinstance(word, str) or not word.strip() or len(word) > MAX_WORD_LEN:
            raise ExplainError(400, "invalid_request")

        tokens = tokenize(story["text"])
        if idx >= len(tokens):
            raise ExplainError(400, "invalid_request")
        token = tokens[idx]
        surface = token["surface"]
        if normalize_apostrophes(word).casefold() != surface.casefold():
            raise ExplainError(400, "invalid_request")

        word_lower = surface.casefold()
        key = f"w:{child_id}:{story['story_id']}:{story['version']}:{idx}:{word_lower}"
        cached = self.cache.get(key)
        if cached is not None:
            if not need_context or str(cached.get("context_meaning_zh") or "").strip():
                out = dict(cached)
                out["cached"] = True
                return out
            # 需要语境含义但缓存里没有：当作未命中，重新调用模型补全后覆盖同键。

        sentence = self._sentence_for_token(story, token)

        glossary_hit = self._glossary_hit(story, token)
        if glossary_hit is not None:
            source = SOURCE_GLOSSARY
            lemma = glossary_hit["canonical"]
            pos = ""
            meaning = glossary_hit["zh"]
            complete = True
        else:
            kb_hit = self._kb_hit(word_lower)
            if kb_hit is None:
                source = None
                lemma = word_lower
                pos = ""
                meaning = ""
                complete = False
            else:
                source = SOURCE_LOCAL
                lemma = kb_hit["lemma"]
                pos = kb_hit["pos"]
                meaning = kb_hit["meaning"]
                complete = bool(pos) and bool(meaning)

        if complete and not need_context:
            payload = {
                "source": source,
                "lemma": lemma,
                "pos": pos,
                "meaning_zh": meaning,
                "context_meaning_zh": "",
                "degraded": False,
                "degraded_reason": "",
            }
            self.cache.set(key, dict(payload))
            payload["cached"] = False
            return payload

        raw, failure = self._call_llm(build_word_prompt(surface, sentence))
        obj: dict | None = None
        parse_reason = ""
        if failure is None:
            try:
                obj = _parse_strict_object(raw, ALLOWED_WORD_FIELDS)
            except _ParseFailure as exc:
                failure = "explain_failed"
                parse_reason = exc.reason
                obj = None
            else:
                if not obj["meaning_zh"].strip():
                    failure = "explain_failed"
                    parse_reason = "empty_meaning"
                    obj = None
                elif need_context and not obj["context_meaning_zh"].strip():
                    failure = "explain_failed"
                    parse_reason = "empty_context"
                    obj = None

        if failure is not None or obj is None:
            if meaning:
                # 降级：返回已有本地确认释义，不写缓存，下次重试仍会真正调用模型。
                return {
                    "source": source or SOURCE_LOCAL,
                    "lemma": lemma,
                    "pos": pos,
                    "meaning_zh": meaning,
                    "context_meaning_zh": "",
                    "degraded": True,
                    "degraded_reason": failure if not parse_reason else f"{failure}:{parse_reason}",
                    "cached": False,
                }
            raise ExplainError(self._status_for(failure), failure)

        llm_lemma = obj["lemma"].strip() or lemma
        llm_pos = obj["pos"].strip()
        llm_meaning = obj["meaning_zh"].strip()
        llm_context = obj["context_meaning_zh"].strip()

        final_source = SOURCE_LLM if source is None else SOURCE_LOCAL_LLM
        payload = {
            "source": final_source,
            "lemma": llm_lemma if source is None else (lemma or llm_lemma),
            "pos": pos or llm_pos,
            "meaning_zh": meaning or llm_meaning,
            "context_meaning_zh": llm_context if need_context else "",
            "degraded": False,
            "degraded_reason": "",
        }
        self.cache.set(key, dict(payload))
        payload["cached"] = False
        return payload

    def explain_sentence(self, *, child_id: str, story: dict, sent_idx: Any, sentence: Any) -> dict:
        child_id = self._validate_common(child_id, story)
        idx = self._check_index(sent_idx)
        if not isinstance(sentence, str) or not sentence.strip() or len(sentence) > MAX_SENTENCE_LEN:
            raise ExplainError(400, "invalid_request")

        sentences = split_sentences(story["text"])
        if idx >= len(sentences):
            raise ExplainError(400, "invalid_request")
        if _norm_ws(sentence) != _norm_ws(sentences[idx]):
            raise ExplainError(400, "invalid_request")

        key = f"s:{child_id}:{story['story_id']}:{story['version']}:{idx}"
        cached = self.cache.get(key)
        if cached is not None:
            out = dict(cached)
            out["cached"] = True
            return out

        raw, failure = self._call_llm(build_sentence_prompt(sentences[idx]))
        if failure is not None:
            raise ExplainError(self._status_for(failure), failure)
        try:
            obj = _parse_strict_object(raw, ALLOWED_SENTENCE_FIELDS)
        except _ParseFailure:
            raise ExplainError(422, "explain_failed") from None
        explanation = obj["explanation_zh"].strip()
        translation = obj["translation_zh"].strip()
        if not explanation or not translation:
            raise ExplainError(422, "explain_failed")

        payload = {
            "explanation_zh": explanation,
            "translation_zh": translation,
            "degraded": False,
        }
        self.cache.set(key, dict(payload))
        payload["cached"] = False
        return payload

    # -- 内部 -------------------------------------------------------------

    @staticmethod
    def _sentence_for_token(story: dict, token: dict) -> str:
        text = normalize_apostrophes(story.get("text") or "")
        start = 0
        for i, ch in enumerate(text):
            if ch in SENTENCE_END_CHARS:
                nxt = text[i + 1] if i + 1 < len(text) else ""
                if nxt == "" or nxt in SENTENCE_WS_CHARS:
                    if start <= token["start"] and token["end"] <= i + 1:
                        return text[start:i + 1].strip()
                    start = i + 1
        return text[start:].strip()
