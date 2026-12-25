# 第二阶段 E：诊断与补弱 设计稿 v1

- 状态：待 GPT 复审授权（v1，豆包起草；本文件只是设计稿，未实现任何代码）
- 上游：GPT 裁定总路线「B1 → G → F → A → D → C 听力训练 → **E 诊断与补弱** → H 微信小程序」
- 上游冻结：C 冻结于固定 SHA `f9f438a8eef271c1c322ac3f930e9c9d05a952f7`；D1 冻结于 `82b56a1ace9e857ac6e8a1b123d3ed76a36c7eb1`
- E 的冻结基线：C 冻结清单 49 项（44 不变＋3 修改＋2 新增，来源 `docs/phase2-c/frozen_hashes.json`）

## 1. 定位与目标

- GPT 早前裁定「A+D 合并、E+F 合并」：F 学习报告做**阅读侧**只读派生（已冻结），E 补齐**单词训练侧**的诊断与补弱，两者互补、互不重复。
- 目标：让家长和孩子看得见「哪些词弱、哪种题型弱」，并把弱项变成可以直接做的重练题。
- 明确不做（沿用家长已拒绝项与既有纪律）：
  - 不做口语、发音纠正、ASR；不做句子级/段落级诊断。
  - 不做新算法，不改第一阶段代码，不调任何模型（零 LLM、零外部资源）。
  - 不做阅读侧诊断（已在 F 报告里），不把训练数据塞进 F。

## 2. 现状盘点（源码事实）

第一阶段 `training.py`（冻结，不得修改）已有的**公开只读**能力：

- `trainable_words()`：当前可训练词。
- `get_word_state(word_id)`：单词状态，字段见 `_new_state()`：`status`(new/learning/review/mastered)、`consecutive_correct`、`interval_level`、`review_interval_days`、`due_date`、`wrong_count`、`last_wrong_at`、`last_wrong_date`、`last_answered_at`、`last_advance_date`、`needs_redo`、`total_attempts`、`correct_attempts`。
- `wrong_book()`：`wrong_count > 0` 的词，按 wrong_count 降序；每项含 word_id 与完整状态。
- `daily_summary(date_str)`：某日 `{attempts, correct, new_words, review_words, redo_words}`；无记录时返回 `{attempts: 0, correct: 0}`。
- `load_progress(force=True)`：整份训练进度 `children.<child_id>.{words, daily, attempts, sessions, questions}`；C 已用它在锁内读服务端快照。
- `practice_log.jsonl`（`trainer.log_path`）：每次作答追加一行，字段含 `attempt_id/qid/session_id/child_id/word_id/question_type/mode/phase/question/options/correct_option_id/user_answer/is_correct/score/answered_at/training_date/review_interval_before/after/due_date_before/after/streak_after/wrong_count_after/duplicate/logged`。

`training_config.json`：`question_types = [en_to_zh, zh_to_en, audio_choice, cloze]`、`max_redo_per_day = 20`、`daily_new_word_target = 5`、`intervals_days = [1,3,7,14]`、`timezone = Asia/Shanghai`。

第一阶段已有的**写**能力（E 若做补弱将直接复用，不复制逻辑）：

- `build_question(word_id, question_type, mode="regular"|"redo")`：`mode="redo"` 生成 phase="redo" 的单题 adhoc 会话并写 progress（写操作，所以取题只能 POST）。
- `answer(question, user_answer, attempt_id)`：`mode == "redo"` 分支只把 `needs_redo` 置 False 或 `wrong_count + 1`，**不推进间隔等级**；同 attempt_id 幂等返回原记录并标 `duplicate`；同一 qid 只能成功作答一次。
- 补弱词必须可训练（`is_trainable`），否则抛 `TrainingError`。

阅读侧（E 不重复）：`reading_report.build_report()` 已提供 `overview / daily / stories / wrong_questions / explain / profile`，全部派生自 `reading_records`。

补充事实：C 听力作答写入同一份训练 progress，因此 `audio_choice` 会出现在 attempts 与日志里，E 的题型统计天然包含听力题，这是预期行为。

## 3. 诊断设计（只读派生，不写任何文件）

建议一个 GET 只读诊断接口，参数走 query：`child_id`、`days`（窗口口径与 F 一致）。

返回内容（全部为派生统计，不含题目正文）：

- 概览：窗口内作答数、正确数、正确率、练习天数、当前错词数、待复习数（`due_date <= 今天`）。
- 题型维度：四种题型各自的作答数/正确数/正确率。
- 单词维度：错题本列表（来自 `wrong_book()`），每项含 word_id、wrong_count、needs_redo、status、due_date、last_wrong_date。
- 每日趋势：窗口内每日 `{attempts, correct}`。
- 弱项判定规则（默认值待 GPT 裁定）：
  - 弱词：`wrong_count >= 1` 且（`needs_redo` 为真 或 最近一次作答错误 或 该词正确率 < 0.6）。
  - 弱题型：窗口内该题型作答数 >= 5 且正确率 < 0.6；样本不足时只给样本数、不给结论。
  - 无样本一律返回 `null`/不判定，绝不编造数字。
- 响应走白名单：不回 `expected_answers`、不回题目正文、不回任何文件路径或堆栈。

## 4. 补弱设计（复用第一阶段 redo，不新建算法）

- 取题：POST，从弱词里挑词 → `build_question(word_id, question_type, mode="redo")`，与 C 相同的薄封装与响应白名单。
- 作答：POST，直接调用 `trainer.answer()`；判分与状态推进完全交给第一阶段，E 不复制任何判分逻辑。
- 题量：遵守第一阶段 `max_redo_per_day = 20`，不得绕过；超限返回明确错误码。
- 题型选择：待 GPT 裁定（固定一种 / 弱题型优先 / 轮转）。
- 响应只回 attempt_id、qid、word_id、question_type、selected、is_correct、correct_option_id、duplicate，以及更新后的单词弱项标记。

## 5. 并发与数据边界（我预判的重点审查项）

- E 的补弱与 C 的听力写的是**同一份** progress 与 practice_log，因此必须**共用同一把训练锁**（现有 `reading_server.listening_lock`，或按 GPT 裁定改名为训练锁），**不得新建第二把锁**；锁必须覆盖完整读改写，不能只在路由入口局部加锁。
- 诊断接口严格只读：只允许 `load_progress` 与读日志，不得调用 `build_question`/`answer` 或任何写盘方法；不得触碰 `reading_records`、KB、家长导入候选与 pending。
- `child_id` 一律走 query 并复用现有 `_parse_child_id(query)`，不新增解析口径。
- 错误码沿用 C 的风格（均不返回堆栈）：`diagnosis_invalid_request`(400)、`diagnosis_data_corrupt`(500)、`diagnosis_unavailable`(500)、`remedy_invalid_request`(400)、`remedy_limit_reached`(429)、`remedy_question_not_found`(404)、`remedy_already_answered`(409)、`remedy_write_failed`(500)。
- 与 F 的边界：不改 `reading_report.py`、不改 F 报告结构与口径。

## 6. 前端设计（待授权）

- 诊断页：概览卡片＋题型正确率＋错题本列表＋每日趋势；无样本时显示「还没有练习记录」，不显示 0。
- 补弱页：与 C 相同的「取题 → 作答 → 结果」三段；错题本每项可直接「练这个词」。补弱不需要语音，不涉及朗读门控。
- 入口：首页新增「诊断与补弱」入口（与 C 的「听力训练」并列）。
- 不得改动 D1 家长工作台与 F 报告页的既有结构与语义。

## 7. 文件范围（待授权）

- 新增：`reading_diagnosis.py`（诊断＋补弱薄封装）、`acceptance_d2_7_e.py`、`docs/phase2-e/frozen_hashes.json`。
- 修改：`reading_server.py`（新增路由与处理器，**不动 C 段**）、`frontend/app.js`、`frontend/styles.css`。
- 不改：`training.py`、`training_config.json`、`kb.py`、`reading_records.py`、`reading_report.py`、`reading_pending.py`、`reading_listening.py`、`acceptance_d2_6_c.py`，以及第一阶段与 B1/G/F/A/D 的全部冻结文件。
- 基线口径：C 冻结清单 49 项；E 清单记录基线来源与基线哈希，自身不记自身哈希（避免自指）。

## 8. 请 GPT 裁定的开放问题（8 项）

1. E 范围：只做只读诊断，还是诊断＋补弱重练？（豆包建议：诊断＋补弱，薄封装复用第一阶段 redo）
2. 诊断数据源：用 progress 的 attempts，还是 practice_log.jsonl，或两者交叉校验？
3. 接口形态：新增独立 GET 诊断接口，还是扩展既有 F 报告？（豆包建议独立接口，不动已冻结的 F）
4. 弱项阈值：正确率 0.6、样本下限 5、是否只看 needs_redo，这套默认值是否采纳？
5. 补弱出题策略：题型固定 / 弱题型优先 / 轮转？每次几题？是否只限 needs_redo 的词？
6. 每日上限：必须遵守 `max_redo_per_day = 20`，超限用 429 还是降级为「今天已练完」？
7. 锁：与 C 共用 `listening_lock` 是否认可？若改名为训练锁，是否算改动 C？
8. 验收：E01–E12 草案是否够用？

## 9. 我预判会被驳回的点（自检）

- 复制第一阶段判分/复习算法 → 已排除：E 只做派生统计与转发。
- 诊断接口意外写盘 → 验收断言「诊断前后 progress 与 practice_log 逐字节不变」。
- 新建第二把锁导致并发覆盖 → 明确共用同一把锁。
- 绕过 `max_redo_per_day` → 明确遵守。
- 把训练数据混进 F → 明确不动 F。

## 10. 验收草案（获授权后才实现）

- E01 诊断严格只读（progress 与 practice_log 逐字节不变）
- E02 弱项判定规则（含边界值）
- E03 题型统计与 attempts 逐条一致
- E04 错题本与 `wrong_book()` 一致
- E05 无样本返回 null、不编造
- E06 补弱取题只出可训练的弱词
- E07 补弱作答复用 `trainer.answer()` 且不推进间隔等级
- E08 attempt_id 幂等、同 qid 只能成功一次
- E09 每日上限生效
- E10 并发下 progress 不损坏
- E11 零模型调用、无外部资源与音频文件
- E12 冻结基线与回归（基线＝C 49 项）

---

状态：v1 待 GPT 复审授权；本阶段尚未改动任何代码。
