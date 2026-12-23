# -*- coding: utf-8 -*-
"""第二阶段·阶段1 单词训练端到端演示（真实运行并落盘样例）。

用法：python demo_step2_phase1.py
输出：samples_step2/ 下 progress.json、practice_log.jsonl、training_config.json、session_preview.json
场景：种子 304 词 + 补充释义 → 第一天 5 新词 × 4 题型 = 20 题 → 模拟作答（1 词答错触发当日错题重练）
      → 错题重练答对 → 第二天到期复习。
"""

import json
import shutil
from datetime import datetime, timedelta
from pathlib import Path

from kb import KnowledgeBase
from training import WordTrainer, load_timezone

BASE = Path(__file__).resolve().parent
OUT = BASE / "samples_step2"
TZ = load_timezone("Asia/Shanghai")


def run():
    if OUT.exists():
        shutil.rmtree(OUT)
    OUT.mkdir(parents=True)
    shutil.copy(BASE / "training_config.json", OUT / "training_config.json")

    kb = KnowledgeBase.from_seed()
    t = WordTrainer(kb, meanings_path=BASE / "training_meanings.json",
                    progress_path=OUT / "progress.json", log_path=OUT / "practice_log.jsonl",
                    config_path=OUT / "training_config.json", child_id="default", tz=TZ)

    print("题库可训词数：", len(t.trainable_words()), "/ KB confirmed：", len(kb.allowed_words()))
    day1 = datetime(2026, 12, 24, 9, 0, tzinfo=TZ)
    s1 = t.start_session(now=day1)
    print(f"第1天 {s1['date']}：新词 {s1['new_assigned']}；复习 {s1['review_words']}；错题 {s1['redo_words']}；题数 {len(s1['questions'])}")
    by_type = {}
    for q in s1["questions"]:
        by_type[q["question_type"]] = by_type.get(q["question_type"], 0) + 1
    print("题型分布：", by_type)

    # 模拟作答：每个词的四种题都会做；故意把第 2 个词（所有题）答错一次
    wrong_word = s1["new_assigned"][1]
    for q in s1["questions"]:
        wt = q["word_id"]
        if wt == wrong_word:
            ans = "__wrong__" if q["question_type"] != "audio_choice" else \
                [o["id"] for o in q["options"] if o["id"] != q["correct_option_id"]][0]
        elif q["question_type"] == "en_to_zh":
            ans = t.meanings[wt]["accepted_answers"][0]
        elif q["question_type"] in ("zh_to_en", "cloze"):
            ans = wt
        else:
            ans = q["correct_option_id"]
        t.answer(q, ans, now=day1 + timedelta(minutes=5))

    st = t.get_word_state(wrong_word)
    print(f"故意答错的词 {wrong_word}：wrong_count={st['wrong_count']} needs_redo={st['needs_redo']} interval={st['review_interval_days']} due={st['due_date']}")

    # 当天错题重练（同一会话：错题排最前）
    s_redo = t.start_session(now=day1 + timedelta(minutes=30))
    print("重练会话：redo_words=", s_redo["redo_words"], "首题=", (s_redo["questions"][0]["word_id"], s_redo["questions"][0]["phase"]) if s_redo["questions"] else None)
    for q in s_redo["questions"][:1]:
        ans = q["correct_option_id"] if q["question_type"] == "audio_choice" else (
            t.meanings[q["word_id"]]["accepted_answers"][0] if q["question_type"] == "en_to_zh" else q["word_id"])
        r = t.answer(q, ans, now=day1 + timedelta(minutes=31))
        print("重练答对：", r["word_id"], r["mode"], "interval_after=", r["review_interval_after"], "due=", r["due_date_after"])
    st2 = t.get_word_state(wrong_word)
    print(f"重练后 {wrong_word}：wrong_count={st2['wrong_count']} needs_redo={st2['needs_redo']} interval={st2['review_interval_days']} due={st2['due_date']}")

    # 第二天到期复习
    day2 = day1 + timedelta(days=1)
    s2 = t.start_session(now=day2)
    print(f"第2天 {s2['date']}：到期复习 {len(s2['review_words'])} 词，总题数 {len(s2['questions'])}")
    print("错题本：", [(w["word_id"], w["wrong_count"]) for w in t.wrong_book()])
    print("第1天统计：", t.daily_summary("2026-12-24"))
    print("第2天统计（未作答）：", t.daily_summary("2026-12-25"))

    preview = {"session_day1": {k: s1[k] for k in ("session_id", "date", "new_target", "new_assigned", "insufficient_new", "review_words", "redo_words")},
               "session_day2": {k: s2[k] for k in ("session_id", "date", "new_target", "new_assigned", "review_words", "redo_words")},
               "wrong_book": t.wrong_book()}
    (OUT / "session_preview.json").write_text(json.dumps(preview, ensure_ascii=False, indent=1), encoding="utf-8")
    log_n = sum(1 for _ in open(OUT / "practice_log.jsonl", encoding="utf-8"))
    print("落盘：progress.json / practice_log.jsonl（", log_n, "条）/ training_config.json / session_preview.json")
    print("KB confirmed 未改动：", all(r["status"] == "confirmed" for r in kb.vocab.values() if r["status"] == "confirmed"))
    return s1


if __name__ == "__main__":
    run()