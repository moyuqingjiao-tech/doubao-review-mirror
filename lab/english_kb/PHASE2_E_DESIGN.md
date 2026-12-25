# 第二阶段 E：诊断与补弱 设计稿 v2

- 状态：待 GPT 复审授权（v3；实现授权为零，本文件不含任何实现代码）
- 上游：GPT 裁定总路线「B1 → G → F → A → D → C 听力训练 → **E 诊断与补弱** → H 微信小程序」
- 上游冻结：C 冻结于固定 SHA `f9f438a8eef271c1c322ac3f930e9c9d05a952f7`；D1 冻结于 `82b56a1ace9e857ac6e8a1b123d3ed76a36c7eb1`
- E 的冻结基线：C 正式冻结清单 49 项（44 不变＋3 修改＋2 新增，来源 `docs/phase2-c/frozen_hashes.json`），必须读取该清单原始哈希，不得从工作区重新生成

## 0. 修订记录

- v1（镜像 `e687f3ed929926740c68af69e7dd82b425f100e8`）：GPT 审查结论为「方向正确，但关键决策未落定，不批准实现」，并对 8 项开放问题作出正式裁定。
- v2（镜像 `890984b3496b1078540f5f100f27b091f2d8416c`）：逐条落实裁定，主要变化：
  1. 诊断数据源改为**只读 progress.json**，不创建 `WordTrainer`、不读 `practice_log.jsonl`；
  2. 弱词/弱题型规则重写（即时补弱词与统计弱词分离，样本门槛 5、阈值严格 `< 0.6`）；
  3. 补弱出题改为「用户选词 + 每次一道 + 弱题型优先 + 固定回退顺序」；
  4. 每日 20 次额度由 E 自己落实（取题与作答双重检查、幂等优先、训练时区计数）；
  5. 锁明确共用 C 的 `listening_lock` 对象，不新建、不改名；
  6. 验收扩到 E01–E18。
- v3（本稿）：按 GPT 对 v2 的复审只改两处（其余已通过项不重复修改）：
  1. 幂等键 `attempt_id` 必须与本次请求的 `qid` 绑定，新增冲突错误码 `remedy_attempt_conflict`(409) 与验收 E19；
  2. 补弱题型排序统一使用诊断 `days` 窗口：`remedy/next` 增加可选 `days`（1–365，默认 30），该词在该题型的窗口内样本数 `>= 5` 才参与排序；响应中明确标注单词统计为累计口径、题型统计为窗口口径。

## 1. 定位与范围（GPT 裁定）

- E = **单词训练诊断 + 单词补弱重练**；F 继续只负责阅读侧报告。
- 不做：口语、发音纠正、ASR；句子级/段落级诊断；新算法；改第一阶段代码；任何模型调用；阅读侧诊断（已在 F）。
- 不把训练数据塞进 F，不修改 `reading_report.py`。

## 2. 数据源与只读纪律（GPT 裁定，最关键的一条）

- 诊断统计的**唯一作答来源**：`progress.json` 中 `children.<child_id>.attempts`（dict，key 为 `attempt_id`，value 为作答记录）。
- 错词与待复习来源：`progress.json` 中 `children.<child_id>.words`（字段见第一阶段 `_new_state()`）。
- **不读取** `practice_log.jsonl` 做统计或交叉校验（它是 progress 的追加镜像，存在合法落后状态；不得因日志缺行而诊断失败）。
- **不创建 `WordTrainer`**：`WordTrainer.__init__()` 会调用 `_recover_pending_log()`，可能补写日志并改写 progress；诊断 GET 必须真正只读，不能只是「不主动调用 save_progress」。
- 诊断实现方式：E 自己用 `json.loads` 读 progress 与 `training_config.json`，做最小结构校验；只允许读，不允许写任何文件。
- 作答记录字段（第一阶段 `answer()` 写入，E 只读）：`attempt_id / qid / session_id / child_id / word_id / question_type / mode / phase / question / options / correct_option_id / expected_answer / user_answer / is_correct / score / answered_at / training_date / review_interval_before / review_interval_after / due_date_before / due_date_after / streak_after / wrong_count_after / duplicate / logged`。
- 幂等事实：第一阶段 `answer()` 遇到已存在的 `attempt_id` 时直接返回原记录并置 `duplicate=true`，**不新增 attempts 条目**；因此按 attempts 计数天然不会重复计。
- 诊断 GET 在**同一把 `listening_lock` 内**读取 progress（避免读到其他请求正在写入的中间状态），但不得触发任何恢复或写盘。

## 3. 诊断接口契约（GET，只读）

- 路径：`GET /api/reading/diagnosis`
- 参数（全部走 query）：
  - `child_id`：必填，由现有 `_parse_child_id(query)` 解析并校验（`CHILD_ID_RE = ^[A-Za-z0-9_-]{1,64}$`）。
  - `days`：可选整数，1–365，默认 30；非整数/越界 → 400 `diagnosis_invalid_request`。
- 日期窗口：以训练时区（`training_config.json.timezone`，默认 `Asia/Shanghai`）的「今天」为终点，含今天，共 `days` 天；不得使用服务器操作系统本地日期。
- 响应（白名单，不含题目正文、`expected_answers`、任何路径或堆栈）：

```
{
  "child_id": "default",
  "window": {"days": 30, "since": "2026-11-26", "until": "2026-12-25", "timezone": "Asia/Shanghai"},
  "notes": {"word_accuracy_scope": "cumulative", "type_accuracy_scope": "window"},
  "overview": {
    "attempts": 42, "correct": 30, "accuracy": 0.7143,
    "practice_days": 7,
    "wrong_word_count": 5,
    "weak_word_count": 3,
    "due_review_count": 4,
    "remedy_used_today": 6, "remedy_limit": 20, "remedy_remaining": 14
  },
  "question_types": [
    {"question_type": "en_to_zh", "attempts": 20, "correct": 15, "accuracy": 0.75,
     "sample_sufficient": true, "weak": false, "accuracy_scope": "window"}
  ],
  "weak_words": [
    {"word_id": "apple", "reason": "needs_redo", "trainable": true, "accuracy_scope": "cumulative",
     "wrong_count": 2, "needs_redo": true, "status": "learning",
     "total_attempts": 7, "correct_attempts": 3, "accuracy": 0.4286,
     "last_wrong_date": "2026-12-20", "due_date": "2026-12-24"}
  ],
  "wrong_book": [
    {"word_id": "apple", "wrong_count": 2, "needs_redo": true, "status": "learning",
     "total_attempts": 7, "correct_attempts": 3, "last_wrong_date": "2026-12-20",
     "due_date": "2026-12-24", "trainable": true}
  ],
  "daily": [{"date": "2026-12-25", "attempts": 6, "correct": 4}]
}
```

- `question_types` 固定按 `training_config.json.question_types` 顺序输出四项（`en_to_zh / zh_to_en / audio_choice / cloze`）。
- `daily` 只输出窗口内有记录的日期，按日期升序。
- 统计口径：
  - 概览与题型统计：窗口内 `attempts` 记录（按 `training_date` 落在窗口内），`is_correct` 为真计正确。
  - `practice_days`：窗口内有作答记录的日期数。
  - `wrong_word_count`：`words` 中 `wrong_count > 0` 的词数（错题本口径）。
  - `due_review_count`：`due_date` 非空且 `<= 今天` 且当前可训练的词数。
  - `accuracy`：分母为 0 时给 `null`，绝不写 0。
  - 口径标注：单词正确率用 `words` 的**累计** `total_attempts / correct_attempts`（`accuracy_scope = "cumulative"`），题型正确率用**窗口内** attempts（`accuracy_scope = "window"`）；顶层 `notes` 同时给出两种口径，避免家长把两种正确率当成同一时间范围。

## 4. 弱项判定规则（GPT 裁定）

- **弱词**（两类，分开标识）：
  - 即时补弱词：`needs_redo == true`，`reason = "needs_redo"`，**不受样本门槛限制**。
  - 统计弱词：`needs_redo` 不为真，且 `total_attempts >= 5` 且 `correct_attempts / total_attempts < 0.6`，`reason = "low_accuracy"`。
  - 其余情况不判为弱词；样本不足（`total_attempts < 5` 且非 `needs_redo`）时只返回样本数，**不给弱项结论**。
  - 单词正确率用 `words` 状态里的 `total_attempts / correct_attempts`，不重算 attempts。
  - 弱词列表排序（确定性）：即时补弱词优先 → `accuracy` 升序（`null` 排最后）→ `wrong_count` 降序 → `word_id` 升序。
- **错题本**：仍保持第一阶段 `wrong_count > 0` 口径，**不与弱词列表混成一个概念**；错题本里既非即时补弱也非统计弱词的词，界面上标注「暂不需要重练」，不提供补弱入口。
- **弱题型**：窗口内该题型样本数 `>= 5` 且正确率**严格小于** 0.6 才标记 `weak = true`；样本不足只给样本数、`weak = false`；正确率恰好 0.6 **不算**弱项。
- 三态必须可区分：无样本（`attempts = 0`，`accuracy = null`）、样本不足（`sample_sufficient = false`）、真实零正确率（`attempts > 0` 且 `correct = 0`，`accuracy = 0.0`）。

## 5. 补弱接口契约（POST，写操作）

取题与作答都是写操作（`build_question` 会写 progress），因此只能 POST。

### 5.1 取题 `POST /api/reading/remedy/next`

- query：`child_id`（必填，`_parse_child_id`）；`days`（可选整数 1–365，默认 30，非法 → 400 `remedy_invalid_request`），用于题型排序的统计窗口，前端从诊断页进入补弱时传递当前 `days`，避免诊断与出题口径不同。
- body：`{"word_id": "<字符串>"}`；`word_id` 必须是非空字符串、长度 ≤ 64。
- 校验顺序（全部在同一把锁内）：
  1. `word_id` 形态合法，否则 400 `remedy_invalid_request`；
  2. 每日额度检查（见 §6），已满 → 429 `remedy_limit_reached`；
  3. 该词必须是当前弱词（§4），否则 400 `remedy_not_weak_word`；
  4. 该词必须当前可训练（第一阶段 `is_trainable`），否则 400 `remedy_word_not_trainable`。
- 题型选择（弱题型优先 + 固定回退）：
  1. 候选弱题型＝诊断判定为 `weak` 的题型；
  2. 多个弱题型时，按**该词在这些题型上的正确率从低到高**排序；该正确率从**本次 `days` 窗口内、该词、该题型**的 attempts 计算，且该词在该题型的窗口内样本数必须 `>= 5` 才参与排序；无记录或样本不足时**不凭空推断**，跳过该题型；
  3. 依次尝试 `build_question(word_id, qtype, mode="redo")`；第一阶段抛 `TrainingError`（例如 `audio_choice` 可训词不足）视为「该题型无法生成」，继续下一个；
  4. 弱题型全部无法生成时，按固定顺序回退：`zh_to_en → en_to_zh → audio_choice → cloze`，跳过无法生成的题型；
  5. 仍无法生成 → 404 `remedy_question_unavailable`。
- 每次请求只生成**一道**题，不生成多题会话，不改第一阶段题型算法。
- 响应白名单：`{"qid", "word_id", "question_type", "prompt", "options": [{"id", "text"}], "audio_text", "window_days", "remedy": {"used_today", "limit", "remaining"}}`；`audio_text` 仅 `audio_choice` 给值，其余为 `null`；`window_days` 回显本次排序所用窗口；**绝不回** `correct_option_id` 与 `expected_answers`。

### 5.2 作答 `POST /api/reading/remedy/answer`

- query：`child_id`（必填，`_parse_child_id`）。
- body：`{"qid", "user_answer", "attempt_id"}`。
- 校验顺序（全部在同一把锁内）：
  1. `attempt_id` 必须匹配 `ATTEMPT_ID_RE = ^[A-Za-z0-9_-]{8,64}$`，否则 400 `invalid_attempt_id`；
  2. **幂等优先且必须绑定 qid**：在当前 child 的 attempts 中查找该 `attempt_id`——
     - 已存在且原记录 `qid` 与本次请求 `qid` 一致：返回原记录并标 `duplicate = true`，**不受额度限制**（不得因已达 20 次而误返 429）；
     - 已存在但原记录 `qid` 与本次请求 `qid` 不一致：返回 409 `remedy_attempt_conflict`，**不写盘**（幂等键必须绑定请求对象，不能把第一道题的结果当成第二道题的结果）；
     - 不存在：继续下面的 qid、额度、快照与答案校验；
     该检查在 E 服务层完成，不需要修改第一阶段 `training.py`。
  3. `qid` 必须存在且属于该 child 的未作答题，否则 404 `remedy_question_not_found`；已被其他 attempt 作答 → 409 `remedy_already_answered`；
  4. 每日额度再次检查（防止多个已取出的题并发突破上限），已满 → 429 `remedy_limit_reached`；
  5. 快照结构校验：选项题快照的 `options` 必须是列表且选项 ID 集合必须恰为 `{A,B,C,D}`，否则 500 `remedy_data_corrupt`；
  6. 提交答案合法性：选项题 `user_answer` 必须属于上述集合，否则 400 `remedy_invalid_request`；填空题（`cloze`）`user_answer` 必须是长度 ≤ 200 的字符串；
  7. 以上全部通过后才调用第一阶段 `trainer.answer()`；判分与状态推进完全交给第一阶段，E 不复制任何判分逻辑。
- 响应白名单：`{"attempt_id", "qid", "word_id", "question_type", "user_answer", "is_correct", "correct_option_id", "duplicate", "word_state": {"wrong_count", "needs_redo", "status", "total_attempts", "correct_attempts"}, "remedy": {"used_today", "limit", "remaining"}}`；不回复习间隔、日志状态、路径或堆栈。

### 5.3 错误码（均不返回堆栈）

`diagnosis_invalid_request`(400)、`diagnosis_data_corrupt`(500)、`diagnosis_unavailable`(500)、`remedy_invalid_request`(400)、`invalid_attempt_id`(400)、`remedy_not_weak_word`(400)、`remedy_word_not_trainable`(400)、`remedy_question_not_found`(404)、`remedy_question_unavailable`(404)、`remedy_already_answered`(409)、`remedy_attempt_conflict`(409)、`remedy_limit_reached`(429)、`remedy_data_corrupt`(500)、`remedy_write_failed`(500)。

## 6. 每日补弱额度（GPT 裁定，E 自己落实）

- 上限来源：`training_config.json.max_redo_per_day`（当前 20）。
- 统计字段：progress `children.<child_id>.attempts` 中满足 `mode == "redo"` 且 `training_date == 今天` 的记录条数；attempts 是 dict（key 为 `attempt_id`），每条只计一次；幂等重试不新增条目。
- 统计范围：**包含第一阶段原有重练与 E 补弱**，不得给 E 单独开 20 次额度。
- 统计时区：按 `training_config.json.timezone` 计算「今天」，不用服务器操作系统本地日期。
- 检查位置：取题（§5.1 第 2 步）与作答（§5.2 第 4 步）**都**要检查，且都在同一把锁内完成「读 progress → 判额度 → 出题/作答 → 写盘」全过程。
- 超限：返回 429 `remedy_limit_reached`。
- 事实依据：第一阶段 `start_session()` 会把当日 `redo_words` 截断到上限，但 `build_question(..., mode="redo")` 与 `answer()` 的 redo 分支**都没有**每日次数检查，因此不能声称「调用第一阶段即已遵守上限」。

## 7. 并发与锁（GPT 裁定）

- E 与 C 写的是同一份 progress 与 practice_log，因此**共用同一个 `reading_server.listening_lock` 对象**：不新建锁、不改名（改名会扩大 C 的变更范围，而 C 已冻结）；E 使用这把锁**不算修改 C**。
- 诊断 GET 也在同一把锁内读 progress；补弱取题与作答的完整读改写必须在锁内。
- 不按 child_id 分锁。
- E 的补弱服务与 C 的听力服务一样惰性创建，且创建（含 `WordTrainer` 初始化恢复）与后续读写都在同一把锁内。

## 8. 前端设计（待授权）

- 诊断页：概览卡片（作答数/正确率/练习天数/错词数/弱词数/待复习数/今日补弱额度）＋题型正确率列表（三态文案：暂无记录 / 样本不足（n=3）/ 实际正确率）＋弱词列表（每项「练这个词」；`trainable=false` 的项置灰并说明原因）＋错题本折叠区（非弱词项标注「暂不需要重练」）＋每日趋势。
- 补弱页：取题 → 作答 → 结果三段；从诊断页进入时把当前 `days` 传给 `remedy/next`，保证诊断与出题同一统计口径；`audio_choice` 题型**复用 C 已冻结的前端语音函数**（显式 `voice`/`lang`、只有当前题 `onend` 才允许提交、`onerror` 禁止提交、切题或离开页面停止朗读），不修改 C 的实现。
- 入口：首页新增「诊断与补弱」，与 C 的「听力训练」并列。
- 不改动 D1 家长工作台与 F 报告页的既有结构与语义。

## 9. 文件范围（GPT 裁定）

- 新增：`reading_diagnosis.py`、`acceptance_d2_7_e.py`、`docs/phase2-e/frozen_hashes.json`。
- 修改：`reading_server.py`（新增路由与处理器，**不动 C 段**）、`frontend/app.js`、`frontend/styles.css`。
- 禁止修改：`training.py`、`training_config.json`、`reading_listening.py`、`acceptance_d2_6_c.py`、`reading_report.py`，以及第一阶段与 B1/G/F/A/D 的全部冻结文件。
- E 冻结清单记录基线来源与基线哈希，自身不记自身哈希（避免自指）。

## 10. 验收（E01–E19，待授权后实现）

基础 12 项：

- E01 诊断严格只读（progress 与 practice_log 逐字节不变）
- E02 弱项判定规则（含 **0.6 阈值与 5 次样本数的精确边界**：恰好 0.6 不算弱、4 次样本不算弱、5 次且 <0.6 算弱）
- E03 题型统计与 attempts 逐条一致
- E04 错题本与 `wrong_count > 0` 口径一致，且与弱词列表不混同
- E05 三态区分：无样本（`accuracy=null`）、样本不足、真实零正确率
- E06 补弱取题只出「弱词 ∧ 当前可训练」的词；题型排序按 `days` 窗口，该词该题型窗口内样本 `< 5` 时跳过该题型
- E07 补弱作答复用 `trainer.answer()` 且 redo 分支不推进间隔等级
- E08 attempt_id 幂等（**幂等键必须绑定 qid**）、同 qid 只能成功一次
- E09 每日额度生效
- E10 并发下 progress 不损坏
- E11 零模型调用、无外部资源与音频文件
- E12 冻结基线与回归（基线＝C 49 项）

GPT 新增 6 项：

- E13 诊断 GET 不创建 `WordTrainer`、不触发 `_recover_pending_log()`：构造 `logged=false` 且日志缺行的数据，GET 前后 progress 与 practice_log 逐字节不变
- E14 统计以 progress attempts 为准：某条记录尚未写入 practice_log 时，诊断仍能正确统计
- E15 不同 `child_id` 的统计、错词与补弱题完全隔离
- E16 第一阶段重练与 E 补弱共用每日 20 次额度，验证 19 / 20 / 21 次边界
- E17 达到上限时，同 `attempt_id` 的幂等重试仍返回原结果；新 attempt 被拒绝
- E18 并发下同时发生 C 听力作答与 E 补弱作答，验证共用锁后 progress 无丢失更新；并发争抢最后一次额度时不能超过 20 次
- E19 幂等键冲突：同一 `attempt_id` 对不同 `qid` 提交，必须返回 409 `remedy_attempt_conflict` 且不写盘，**不得**返回第一道题的作答结果

回归口径（沿用既定范围）：C 全量、D `--frontend-only`、G、B1、F、A `--backend-only`、D2-5-2、D2-5-3、D2-5-4、前端提交锁、D2-4 离线；B1/G/F/A/D 五份冻结记录逐字节恢复并断言。

## 11. 我预判会被驳回的点（自检）

- 诊断偷偷写盘 → 不创建 `WordTrainer`、不读日志、验收 E13/E14 兜底。
- 弱词与错题本混同 → 两者分列、规则与排序各自写明。
- 只靠第一阶段限制额度 → 取题与作答双重检查、幂等优先、E16/E17/E18 兜底。
- 新建或改名锁 → 明确共用 `listening_lock` 原对象。
- 复制第一阶段判分/复习算法 → 只做派生统计与转发。

---

状态：v3 待 GPT 复审授权；本阶段尚未改动任何代码。
