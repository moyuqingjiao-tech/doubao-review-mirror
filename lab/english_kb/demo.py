"""第一步（知识底座）演示脚本。

运行：python demo.py
依次展示：种子档案 → 家长口述语法 → 照片文字导入单词 → 家长审核 → 生成三国短文 → 超纲检查。
结果写到 out/ 目录，方便给 GPT / Gemini 审查时对照。
"""

from __future__ import annotations

import json
from pathlib import Path

from generate import (
    OUT_OF_BOUND_SAMPLE,
    TAOYUAN_NEW_WORDS,
    generate_scene,
)
from kb import KnowledgeBase

OUT = Path(__file__).resolve().parent / "out"


def dump(name: str, data) -> None:
    (OUT / name).write_text(
        data if isinstance(data, str) else json.dumps(data, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def main() -> None:
    OUT.mkdir(exist_ok=True)

    print("=" * 62)
    print("第一步：知识底座演示（离线，不调用任何 API）")
    print("=" * 62)

    # 1) 种子档案
    kb = KnowledgeBase.from_seed()
    print(f"\n[1] 种子知识档案：{len(kb.vocab)} 个已确认单词，{len(kb.grammar)} 项已确认语法")

    # 2) 家长口述语法（用空档案演示 pending → confirmed）
    print("\n[2] 家长口述语法导入（新建空白档案演示审核流）")
    blank = KnowledgeBase()
    note = "孩子已经学了一般现在时、现在进行时，还有 be 动词和 there be 句型"
    res = blank.add_grammar_note(note)
    for m in res["matched"]:
        print(f"    识别到：{m['name']}（{m['id']}），状态={m['status']}")
    print(f"    待审核：{blank.pending_grammar()}")
    blank.confirm_grammar([m["id"] for m in res["matched"]])
    print(f"    家长确认后：{sorted(blank.allowed_grammar())}")

    # 3) 家长上传照片/PDF 识别出的文字（含重复、无效项）
    print("\n[3] 照片/PDF 识别文字导入单词")
    photo_text = "castle 城堡\npeach 桃子\nCastle 城堡\n123 数字"
    items = []
    for line in photo_text.splitlines():
        parts = line.split(maxsplit=1)
        if parts:
            items.append({"word": parts[0], "meaning": parts[1] if len(parts) > 1 else ""})
    imp = kb.add_words(items, source="photo:unit3")
    print(f"    新增待审核：{imp['added']}")
    print(f"    跳过：{imp['skipped']}")
    print(f"    当前待审核：{kb.pending_words()}")

    # 4) 审核前后对比
    print("\n[4] 家长审核前 vs 审核后")
    before = kb.check_text("The castle is big.")
    print(f"    审核前检查 'The castle is big.' → ok={before['ok']}，超纲词={[u['word'] for u in before['unknown_words']]}")
    kb.confirm_words(["castle"])
    after = kb.check_text("The castle is big.")
    print(f"    审核后检查 'The castle is big.' → ok={after['ok']}")

    # 5) 生成《三国演义》桃园结义短文
    print("\n[5] 生成《三国演义》英语短文（桃园结义）")
    story = generate_scene(kb, "taoyuan")
    print(f"    标题：{story['title']}")
    print(f"    正文（{story['check']['word_count']} 词）：\n")
    print("    " + story["text"])
    print(f"\n    边界检查：ok={story['check']['ok']}，超纲词={story['check']['unknown_words']}，"
          f"超纲语法={story['check']['grammar_flags']}")
    print("    本次引入并已解释的新词：")
    for n in story["check"]["new_words_used"]:
        print(f"      - {n['word']} = {n['meaning']}")

    # 6) 反例：一段超纲文本应被拦下
    print("\n[6] 反例：一段超纲候选文本的检查结果")
    bad = kb.check_text(OUT_OF_BOUND_SAMPLE, new_words=TAOYUAN_NEW_WORDS)
    print(f"    ok={bad['ok']}")
    print(f"    超纲词：{[(u['word'], u['count']) for u in bad['unknown_words']]}")
    for f in bad["grammar_flags"]:
        print(f"    超纲语法：{f['label']} ← {f['evidence']}")

    # 7) 落盘
    kb.save(OUT / "child_kb.json")
    dump("story_taoyuan.txt", story["text"])
    dump("check_story.json", story["check"])
    dump("check_bad_sample.json", bad)
    print(f"\n结果已写入：{OUT}")
    print("\n第一步验收点：300+ 词 / 15 项语法档案、口述与照片导入、家长审核闸门、"
          "桃园结义短文不超纲、超纲反例被拦下。")


if __name__ == "__main__":
    main()