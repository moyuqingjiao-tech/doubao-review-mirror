"""《三国演义》英语短文生成（第一步测试用的确定性模板版）。

真实产品里这一步会由大模型生成，再由 kb.check_text 做边界闸门；
这里先用模板句库保证完全离线、可重复测试，把“生成 + 边界校验”的链路跑通。
"""

from __future__ import annotations

from kb import KnowledgeBase

# 桃园结义故事里需要家长同意引入的人名/地名（作为“已解释的新词”）。
TAOYUAN_NEW_WORDS = {
    "Liu Bei": "刘备",
    "Guan Yu": "关羽",
    "Zhang Fei": "张飞",
    "Taoyuan": "桃园",
}

# 场景句库：needs 表示这句话依赖的语法点；缺哪个就不选哪句。
SCENES = {
    "taoyuan": {
        "title": "Taoyuan: Three Friends",
        "required_grammar": {"present_simple", "be_verb", "articles"},
        "min_lines": 10,
        "lines": [
            {"text": "Today is a fine day.", "needs": ["present_simple", "be_verb", "articles"], "required": True},
            {"text": "Liu Bei, Guan Yu and Zhang Fei are in Taoyuan.", "needs": ["be_verb", "conjunctions_basic"], "required": True},
            {"text": "Taoyuan is a big garden.", "needs": ["present_simple", "be_verb", "articles"]},
            {"text": "There are many peach trees and red flowers here.", "needs": ["there_be", "conjunctions_basic"]},
            {"text": "The three men are standing under an old tree.", "needs": ["present_continuous", "articles"]},
            {"text": "They are talking and smiling.", "needs": ["present_continuous", "personal_pronouns"]},
            {"text": "Liu Bei is a kind man.", "needs": ["be_verb", "articles"]},
            {"text": "Guan Yu and Zhang Fei are brave.", "needs": ["be_verb"]},
            {"text": "They love their country and their people.", "needs": ["present_simple", "personal_pronouns"]},
            {"text": "Now they are making a promise.", "needs": ["present_continuous"]},
            {"text": "They are good friends.", "needs": ["be_verb"]},
            {"text": "They are not tired.", "needs": ["be_verb", "negation"]},
            {"text": "They are happy.", "needs": ["be_verb"]},
            {"text": "They want to help their people.", "needs": ["present_simple", "personal_pronouns"]},
            {"text": "A new story begins here.", "needs": ["present_simple", "articles"], "required": True},
        ],
    }
}


class GenerationError(RuntimeError):
    pass


def generate_scene(kb: KnowledgeBase, scene: str = "taoyuan") -> dict:
    """按当前已确认的语法/词汇拼接短文，并用边界检查器验收。"""
    if scene not in SCENES:
        raise GenerationError(f"未知场景：{scene}")
    cfg = SCENES[scene]
    allowed = kb.allowed_grammar()
    missing_required = cfg["required_grammar"] - allowed
    if missing_required:
        raise GenerationError(f"场景 {scene} 需要语法 {sorted(missing_required)}，但尚未确认")

    new_words = TAOYUAN_NEW_WORDS if scene == "taoyuan" else {}
    lines = []
    for ln in cfg["lines"]:
        if set(ln["needs"]) <= allowed:
            lines.append(ln["text"])
        elif ln.get("required"):
            raise GenerationError(
                f"场景 {scene} 的核心句缺失（需要语法 {sorted(set(ln['needs']) - allowed)}）：{ln['text']}"
            )
    if len(lines) < cfg.get("min_lines", 6):
        raise GenerationError(f"场景 {scene} 可用句只有 {len(lines)} 句，少于下限 {cfg.get('min_lines', 6)}，疑似断章")
    text = " ".join(lines)
    report = kb.check_text(text, new_words=new_words)
    if not report["ok"]:
        raise GenerationError(f"生成结果未通过边界检查：{report}")
    return {
        "scene": scene,
        "title": cfg["title"],
        "text": text,
        "new_words": new_words,
        "check": report,
    }


# 反例：用于测试/演示“超纲会被拦下来”。
OUT_OF_BOUND_SAMPLE = (
    "Yesterday, Liu Bei went to the garden. He was very happy. "
    "He has made a new friend. They will fight for their country. "
    "The emperor is watching them. Liu Bei is stronger than Guan Yu. "
    "The garden was cleaned by Zhang Fei."
)