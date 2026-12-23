"""知识底座核心：词汇/语法档案 + 家长审核 + 知识边界检查。

定位：第一步（知识底座）的可运行原型。只用 Python 标准库，不调用任何 API。

边界检查是启发式扫描器（词形还原 + 规则探测），不是完整语法分析器：
- 词汇：对复数、三单 -s、-ing、-ed、比较级 -er/-est、缩写做还原后比对已确认词表；
- 语法：按固定规则探测过去时、完成时、将来时、被动、比较级、额外情态动词等超出范围的结构；
- 新词：允许传入“已解释的新词”短语（如 Liu Bei），会被单独列为“本次引入的新词”。
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import seed_data

VOWELS = set("aeiou")

BE_FORMS = {"am", "is", "are", "was", "were", "be", "been", "being"}
HAVE_FORMS = {"have", "has", "had"}
EXTRA_MODALS = {"must", "should", "may", "might", "would", "could", "ought"}
COMPARATIVE_WORDS = {"better", "worse", "best", "worst", "more", "most"}
WH_WORDS = {"what", "where", "who", "when", "why", "how", "which"}

# 不规则过去式：只收常见基础动词，命中即视为“一般过去时”。
IRREGULAR_PAST = {
    "was": "be", "were": "be", "went": "go", "came": "come", "saw": "see",
    "had": "have", "did": "do", "made": "make", "took": "take", "gave": "give",
    "said": "say", "told": "tell", "got": "get", "ran": "run", "ate": "eat",
    "drank": "drink", "thought": "think", "brought": "bring", "fought": "fight",
    "knew": "know", "became": "become", "began": "begin", "won": "win",
    "lost": "lose", "met": "meet", "sat": "sit", "stood": "stand", "held": "hold",
    "flew": "fly", "rode": "ride", "swam": "swim", "sang": "sing",
    "wrote": "write", "drew": "draw", "felt": "feel", "found": "find",
    "bought": "buy", "spoke": "speak", "heard": "hear", "taught": "teach",
    "slept": "sleep",
}

# 不规则过去分词：用于完成时/被动探测。
IRREGULAR_PARTICIPLE = {
    "been": "be", "gone": "go", "done": "do", "eaten": "eat", "seen": "see",
    "made": "make", "taken": "take", "given": "give", "said": "say",
    "told": "tell", "gotten": "get", "got": "get", "run": "run", "come": "come",
    "become": "become", "begun": "begin", "known": "know", "won": "win",
    "lost": "lose", "met": "meet", "sat": "sit", "stood": "stand", "held": "hold",
    "brought": "bring", "bought": "buy", "thought": "think", "fought": "fight",
    "taught": "teach", "caught": "catch", "found": "find", "felt": "feel",
    "kept": "keep", "left": "leave", "slept": "sleep", "spoken": "speak",
    "written": "write", "drawn": "draw", "flown": "fly", "ridden": "ride",
    "swum": "swim", "sung": "sing", "worn": "wear", "woken": "wake",
    "grown": "grow", "thrown": "throw", "broken": "break", "chosen": "choose",
}

# 常见缩写展开（只影响边界判断，不改写原文）。
CONTRACTIONS = {
    "don't": ["do", "not"], "doesn't": ["does", "not"],
    "isn't": ["is", "not"], "aren't": ["are", "not"], "wasn't": ["was", "not"],
    "weren't": ["were", "not"], "can't": ["can", "not"], "cannot": ["can", "not"],
    "couldn't": ["could", "not"], "won't": ["will", "not"],
    "i'm": ["i", "am"], "you're": ["you", "are"], "we're": ["we", "are"],
    "they're": ["they", "are"], "he's": ["he", "is"], "she's": ["she", "is"],
    "it's": ["it", "is"], "that's": ["that", "is"], "there's": ["there", "is"],
    "what's": ["what", "is"], "where's": ["where", "is"], "who's": ["who", "is"],
    "let's": ["let", "us"], "i've": ["i", "have"], "we've": ["we", "have"],
    "they've": ["they", "have"], "you've": ["you", "have"],
    "i'll": ["i", "will"], "you'll": ["you", "will"], "he'll": ["he", "will"],
    "she'll": ["she", "will"], "it'll": ["it", "will"], "we'll": ["we", "will"],
    "they'll": ["they", "will"],
}

# 超出基础语法范围时，报告里使用的中文名。
FEATURE_LABELS = {
    "past_simple": "一般过去时",
    "perfect_tense": "完成时（have/has/had + 过去分词）",
    "future": "一般将来时（will / be going to）",
    "passive": "被动语态（be + 过去分词）",
    "comparative": "比较级/最高级",
    "extra_modal": "额外情态动词（must/should/may/could 等）",
    "present_continuous": "现在进行时",
    "there_be": "There be 句型",
    "be_verb": "be 动词",
    "conjunctions_basic": "简单连词 and/but/or",
}

ALIAS_SPLIT_RE = re.compile(r"[,，、;；\n]+")
TOKEN_RE = re.compile(r"[A-Za-z]+(?:'[A-Za-z]+)?")


def normalize_text(text: str) -> str:
    """统一各种撇号，避免中文输入法打的弯撇号漏检。"""
    return text.replace("\u2019", "'").replace("\u2018", "'")


def _strip_suffix_candidates(word: str) -> set[str]:
    """给一个词形生成可能的原形候选（用于词形还原）。"""
    c = {word}
    if word.endswith("'s"):
        c.add(word[:-2])
    if word.endswith("s") and not word.endswith("ss"):
        c.add(word[:-1])
        if word.endswith("es"):
            c.add(word[:-2])
        if word.endswith("ies"):
            c.add(word[:-3] + "y")
        if word.endswith("ves"):
            c.add(word[:-3] + "f")
            c.add(word[:-3] + "fe")
    if word.endswith("ied"):
        c.add(word[:-3] + "y")
    if word.endswith("ed"):
        stem = word[:-2]
        c.add(stem)
        c.add(word[:-1])
        if len(stem) > 1 and stem[-1] == stem[-2]:
            c.add(stem[:-1])
    if word.endswith("ing"):
        stem = word[:-3]
        c.add(stem)
        c.add(stem + "e")
        if len(stem) > 1 and stem[-1] == stem[-2]:
            c.add(stem[:-1])
        if word.endswith("ying"):
            c.add(word[:-4] + "ie")
    if word.endswith("ier"):
        c.add(word[:-3] + "y")
        c.add(word[:-1])
    if word.endswith("iest"):
        c.add(word[:-4] + "y")
        c.add(word[:-2])
    if word.endswith("er"):
        stem = word[:-2]
        c.add(stem)
        c.add(word[:-1])
        if len(stem) > 1 and stem[-1] == stem[-2]:
            c.add(stem[:-1])
    if word.endswith("est"):
        stem = word[:-3]
        c.add(stem)
        c.add(word[:-2])
        if len(stem) > 1 and stem[-1] == stem[-2]:
            c.add(stem[:-1])
    return c


def _base_forms(word: str) -> set[str]:
    """所有可接受的“已学词”匹配（原形、复数、进行、过去、比较级等）。"""
    cands = _strip_suffix_candidates(word)
    extra = set()
    for c in cands:
        extra |= _strip_suffix_candidates(c)
    return cands | extra


class KnowledgeBase:
    def __init__(self):
        # vocab: word -> {"meaning": str, "pos": str, "status": "confirmed"|"pending", "source": str}
        self.vocab: dict[str, dict] = {}
        # grammar: id -> {"name": str, "status": "confirmed"|"pending", "source": str}
        self.grammar: dict[str, dict] = {}

    # ---------- 初始化 ----------

    @classmethod
    def from_seed(cls) -> "KnowledgeBase":
        kb = cls()
        for pos, words in seed_data.WORDS_BY_POS.items():
            for w in words:
                kb.vocab[w] = {"meaning": "", "pos": pos, "status": "confirmed", "source": "seed"}
        for g in seed_data.GRAMMAR_POINTS:
            kb.grammar[g["id"]] = {"name": g["name"], "status": "confirmed", "source": "seed"}
        return kb

    # ---------- 词汇录入与审核 ----------

    def add_words(self, items, source: str = "manual") -> dict:
        """录入单词；一律进待审核（pending），家长确认后才参与边界判断。

        这里故意不提供 status 参数：审核闸门由系统保证，调用方无法直接写入 confirmed。
        """
        if isinstance(items, str):
            items = [items]
        added, updated, skipped = [], [], []
        seen = set()
        for item in items:
            if isinstance(item, str):
                word, meaning, pos = item, "", ""
            elif isinstance(item, dict):
                word = item.get("word", "")
                meaning = item.get("meaning", "")
                pos = item.get("pos", "")
            else:
                skipped.append({"word": str(item), "reason": "invalid_item"})
                continue
            raw = str(word).strip()
            w = raw.lower()
            if not re.fullmatch(r"[a-z]+", w):
                skipped.append({"word": raw, "reason": "invalid_word"})
                continue
            if w in seen:
                skipped.append({"word": w, "reason": "duplicate_in_batch"})
                continue
            seen.add(w)
            existing = self.vocab.get(w)
            if existing:
                if existing["status"] == "pending":
                    changed = False
                    if meaning and existing.get("meaning", "") != meaning:
                        existing["meaning"] = meaning
                        changed = True
                    if pos and existing.get("pos", "") != pos:
                        existing["pos"] = pos
                        changed = True
                    if changed:
                        updated.append(w)
                    else:
                        skipped.append({"word": w, "reason": "already_pending"})
                else:
                    skipped.append({"word": w, "reason": "already_confirmed"})
                continue
            self.vocab[w] = {"meaning": meaning, "pos": pos, "status": "pending", "source": source}
            added.append(w)
        return {"added": added, "updated": updated, "skipped": skipped}

    def confirm_words(self, words) -> dict:
        if isinstance(words, str):
            words = [words]
        confirmed, missing = [], []
        for w in words:
            key = str(w).strip().lower()
            item = self.vocab.get(key)
            if not item:
                missing.append(key)
                continue
            item["status"] = "confirmed"
            confirmed.append(key)
        return {"confirmed": confirmed, "missing": missing}

    def reject_words(self, words) -> dict:
        if isinstance(words, str):
            words = [words]
        rejected, skipped = [], []
        for w in words:
            key = str(w).strip().lower()
            item = self.vocab.get(key)
            if item and item["status"] == "pending":
                del self.vocab[key]
                rejected.append(key)
            else:
                skipped.append(key)
        return {"rejected": rejected, "skipped": skipped}

    def pending_words(self) -> list[str]:
        return sorted(w for w, it in self.vocab.items() if it["status"] == "pending")

    # ---------- 语法口述导入与审核 ----------

    @staticmethod
    def _alias_in(note: str, alias: str) -> bool:
        a = alias.lower()
        if re.fullmatch(r"[a-z0-9 ]+", a):
            return re.search(r"(?<![a-z])" + re.escape(a) + r"(?![a-z])", note) is not None
        return a in note

    def add_grammar_note(self, note: str, source: str = "parent_note") -> dict:
        """把家长的一句自然语言（如“学过一般现在时、现在进行时”）解析成语法点，进待审核。"""
        if not isinstance(note, str) or not note.strip():
            raise ValueError("语法描述为空")
        text = note.lower()
        # 长别名优先，避免“一般现在”抢在“一般现在时”前面。
        pairs = []
        for g in seed_data.GRAMMAR_POINTS:
            for alias in [g["id"], g["name"], *g["aliases"]]:
                pairs.append((alias.lower(), g["id"]))
        pairs.sort(key=lambda p: len(p[0]), reverse=True)

        matched_ids: list[str] = []
        for alias, gid in pairs:
            if gid in matched_ids:
                continue
            if self._alias_in(text, alias):
                matched_ids.append(gid)

        result = []
        for gid in matched_ids:
            name = next(g["name"] for g in seed_data.GRAMMAR_POINTS if g["id"] == gid)
            cur = self.grammar.get(gid)
            if cur is None:
                self.grammar[gid] = {"name": name, "status": "pending", "source": source}
                status = "added_pending"
            else:
                status = cur["status"]
            result.append({"id": gid, "name": name, "status": status})
        if not matched_ids:
            raise ValueError(f"未识别到任何已定义的语法点：{note!r}")
        return {"matched": result, "note": note}

    def confirm_grammar(self, ids) -> dict:
        if isinstance(ids, str):
            ids = [ids]
        confirmed, missing = [], []
        for gid in ids:
            item = self.grammar.get(gid)
            if not item:
                missing.append(gid)
                continue
            item["status"] = "confirmed"
            confirmed.append(gid)
        return {"confirmed": confirmed, "missing": missing}

    def reject_grammar(self, ids) -> dict:
        if isinstance(ids, str):
            ids = [ids]
        rejected, skipped = [], []
        for gid in ids:
            item = self.grammar.get(gid)
            if item and item["status"] == "pending":
                del self.grammar[gid]
                rejected.append(gid)
            else:
                skipped.append(gid)
        return {"rejected": rejected, "skipped": skipped}

    def pending_grammar(self) -> list[str]:
        return sorted(g for g, it in self.grammar.items() if it["status"] == "pending")

    # ---------- 查询 ----------

    def allowed_words(self) -> set[str]:
        return {w for w, it in self.vocab.items() if it["status"] == "confirmed"}

    def allowed_grammar(self) -> set[str]:
        return {g for g, it in self.grammar.items() if it["status"] == "confirmed"}

    # ---------- 边界检查 ----------

    def check_text(self, text: str, new_words: dict | None = None) -> dict:
        """检查一段英文是否在知识边界内。

        new_words: {短语: 中文释义}，表示“允许作为新知识引入并已解释”的词（如刘备人名）。
        """
        if not isinstance(text, str):
            raise TypeError("text 必须是字符串")
        text = normalize_text(text).strip()
        if not text:
            raise ValueError("text 为空")
        new_words = {str(k).strip(): str(v) for k, v in (new_words or {}).items()}

        work = text
        new_used = []
        for phrase in sorted(new_words, key=lambda p: (-len(p.split()), -len(p))):
            pat = re.compile(r"(?<![A-Za-z])" + re.escape(phrase) + r"(?![A-Za-z])", re.IGNORECASE)
            found = pat.findall(work)
            if found:
                new_used.append({"word": phrase, "meaning": new_words[phrase], "count": len(found)})
                work = pat.sub(" ", work)

        words = []
        for m in TOKEN_RE.finditer(work):
            surface = m.group(0)
            lower = surface.lower()
            expanded = CONTRACTIONS.get(lower, [lower])
            for part in expanded:
                words.append({"t": part, "s": surface})

        vocab = self.allowed_words()
        unknown: dict[str, dict] = {}
        for w in words:
            t = w["t"]
            root = IRREGULAR_PAST.get(t) or IRREGULAR_PARTICIPLE.get(t) or t
            if root in vocab or (_base_forms(root) & vocab) or (_base_forms(t) & vocab):
                continue
            entry = unknown.setdefault(t, {"word": t, "count": 0, "proper_noun": False})
            entry["count"] += 1
            if w["s"][:1].isupper() and w["s"] != "I":
                entry["proper_noun"] = True

        flags = self._detect_grammar([w["t"] for w in words])

        return {
            "ok": not unknown and not flags,
            "word_count": len(words),
            "distinct_words": len({w["t"] for w in words}),
            "unknown_words": sorted(unknown.values(), key=lambda x: (-x["count"], x["word"])),
            "grammar_flags": flags,
            "new_words_used": new_used,
        }

    def _detect_grammar(self, toks: list[str]) -> list[dict]:
        # 已确认的动词/形容词优先；导入时未标词性的词也允许参与词形还原。
        verbs = {w for w, it in self.vocab.items()
                 if it.get("pos") in ("verb", "") and it["status"] == "confirmed"}
        adjs = {w for w, it in self.vocab.items()
                if it.get("pos") in ("adjective", "") and it["status"] == "confirmed"}
        allowed = self.allowed_grammar()

        def regular_past_stem(w: str) -> str | None:
            # w[:-1] 对应 like→liked、dance→danced 这类去 e 加 d 的规则动词；
            # 双写辅音只在长度 >= 5 且最后两个字母是同一辅音时才回退（stop→stopped）。
            if not w.endswith("ed"):
                return None
            cands = [w[:-2], w[:-1]]
            if w.endswith("ied"):
                cands.append(w[:-3] + "y")
            if len(w) >= 5 and w[-3] == w[-4] and w[-3] not in VOWELS:
                # stop→stopped / plan→planned：去掉 ed 且并回一个重复辅音
                cands.append(w[:-3])
            for c in cands:
                if c in verbs:
                    return c
            return None

        def is_past(w: str) -> bool:
            return w in IRREGULAR_PAST or regular_past_stem(w) is not None

        def is_participle(w: str) -> bool:
            return w in IRREGULAR_PARTICIPLE or regular_past_stem(w) is not None

        def is_ing_verb(w: str) -> bool:
            if not w.endswith("ing"):
                return False
            stem = w[:-3]
            cands = {stem, stem + "e"}
            if len(stem) > 1 and stem[-1] == stem[-2]:
                cands.add(stem[:-1])
            return bool(cands & verbs)

        def adj_comparative(w: str) -> bool:
            if w in COMPARATIVE_WORDS:
                return True
            for suffix in ("er", "est"):
                if w.endswith(suffix):
                    stem = w[: -len(suffix)]
                    cands = {stem, stem + "e"}
                    if len(stem) > 1 and stem[-1] == stem[-2]:
                        cands.add(stem[:-1])
                    if w.endswith("ier"):
                        cands.add(w[:-3] + "y")
                    if w.endswith("iest"):
                        cands.add(w[:-4] + "y")
                    if cands & adjs:
                        return True
            return False

        evidence: dict[str, list[str]] = {}

        def add(feature: str, ev: str) -> None:
            if feature in allowed:
                return
            bucket = evidence.setdefault(feature, [])
            if ev not in bucket and len(bucket) < 8:
                bucket.append(ev)

        for i, w in enumerate(toks):
            prev = toks[i - 1] if i > 0 else ""
            nxt = toks[i + 1] if i + 1 < len(toks) else ""

            # 完成时：have/has/had + 过去分词
            if w in HAVE_FORMS and nxt and is_participle(nxt) and not is_ing_verb(nxt):
                add("perfect_tense", f"{w} {nxt}")
                continue

            # 被动：be + 过去分词（排除进行时 be + ing）
            if w in BE_FORMS and nxt and is_participle(nxt) and not is_ing_verb(nxt):
                add("passive", f"{w} {nxt}")

            # 现在进行时：be + doing
            if w in BE_FORMS and nxt and is_ing_verb(nxt):
                add("present_continuous", f"{w} {nxt}")

            # There be
            if w == "there" and nxt in BE_FORMS:
                add("there_be", f"there {nxt}")

            # 将来时
            if w in {"will", "shall"}:
                add("future", (w + (" " + nxt if nxt else "")).strip())
            if w == "going" and nxt == "to":
                add("future", "going to")

            # 过去时（完成时/被动里的分词已在上面处理；助动词 was/had 等照常标）
            if is_past(w) and not (prev in HAVE_FORMS or prev in BE_FORMS) and not (w in HAVE_FORMS and nxt and is_participle(nxt)):
                add("past_simple", w)

            # 比较级/最高级
            if adj_comparative(w):
                add("comparative", w)

            # 超出范围的情态动词
            if w in EXTRA_MODALS:
                add("extra_modal", w)

            # 基础语法未确认时的兜底探测
            if w in BE_FORMS:
                add("be_verb", w)
            if w in {"and", "but", "or"}:
                add("conjunctions_basic", w)

        # 过滤：如果该 feature 对应的语法点本身就是“允许的”（already handled by allowed），
        # 但 past_simple 等不在 GRAMMAR_POINTS 里，所以 allowed 不会包含它。
        flags = []
        for feature, label in FEATURE_LABELS.items():
            ev = evidence.get(feature)
            if not ev:
                continue
            flags.append({"feature": feature, "label": label, "evidence": ev, "count": len(ev)})
        return flags

    # ---------- 持久化 ----------

    def to_dict(self) -> dict:
        return {"vocab": self.vocab, "grammar": self.grammar}

    def save(self, path) -> None:
        Path(path).write_text(json.dumps(self.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")

    @classmethod
    def load(cls, path) -> "KnowledgeBase":
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        kb = cls()
        kb.vocab = data.get("vocab", {})
        kb.grammar = data.get("grammar", {})
        return kb