# 第二阶段 C：听力训练（听音选词）设计稿 v1

- 提出：豆包。日期：2026-12-25。
- 状态：v1，待 GPT 裁定（设计稿，不写实现代码）。
- 上游：D1 家长工作台已由 GPT 正式冻结，固定镜像 SHA `82b56a1ace9e857ac6e8a1b123d3ed76a36c7eb1`；私仓提交 `5527623`。
- 本阶段定位：GPT 裁定总路线「B1 阅读增强 → G 个性化基础 → F 学习报告 → A 家长资料导入 → D 家长工作台 → **C 听力训练** → E 诊断与补弱 → H 微信小程序」中的 C。家长已明确：口语、发音纠正、ASR 不做。

## 1. 目标与边界

### 目标

- 孩子能在本地做「听发音，选出听到的单词」的听力练习。
- 题目生成与判分**全部复用第一阶段已冻结的 `WordTrainer`**（`qtype="audio_choice"`），不新写题库逻辑、不调模型。
- 界面层提供播放、选项、提交与结果；服务端只做薄封装。

### 明确不做

- 口语、发音纠正、ASR、跟读、录音上传（家长已排除）。
- 音频文件生成与存储、音频下载。
- 句子级听力（见 §7 开放问题 3，本稿默认不做）。
- 修改第一阶段代码与数据（`training.py`、`kb.py`、`training_config.json` 及其数据文件）。
- 修改 F 学习报告、reading_records、阅读故事与阅读进度、家长资料导入与家长工作台逻辑。
- 真实模型调用。

## 2. 现状盘点（设计必须对齐的真实契约）

### 2.1 第一阶段已具备的听力题型（关键发现）

`training.py` 的 `WordTrainer._make_question()` 已支持 `qtype="audio_choice"`：

- `prompt` = 「听发音，选出听到的单词」；`audio_text` = 该词本身（朗读文本）。
- `options` = 4 个选项 `[{id:"A".."D", text: 单词}]`，正确项记在 `correct_option_id`；`expected_answers` = `[correct_option_id]`。
- 干扰项从 `trainable_words()`（KB confirmed 且有已验证释义）中随机抽 3 个；**可训词不足 3 个时返回 `None`（不出题）**。
- `training_config.json` 的 `question_types` 已包含 `audio_choice`。
- `grade()` 对 `audio_choice` 按选项 id（大写、去空白）比较。
- `build_question(word_id, qtype, mode="regular")` 会把题目快照写入训练 progress，并挂在一个单题 ad-hoc 会话下。
- `answer(question, user_answer, attempt_id)`：只信任服务端快照（调用方传入的 `correct_option_id` 一律忽略）、`attempt_id` 幂等、同一 `qid` 只能成功作答一次、题目必须属于当前 child 且有有效会话。

### 2.2 第二阶段现状

- `reading_server.py` 只监听 `127.0.0.1`，现有路由：GET `/scenes` `/stories` `/history` `/profile` `/report` `/imports` `/imports/{id}` `/attempts/{...}` `/stories/{...}`；POST `/generate` `/answers` `/explain/word` `/explain/sentence` `/profile` `/imports` `/imports/{...}`。**没有任何训练或听力端点，也没有任何音频能力。**
- 阅读作答走 POST `/api/reading/answers`，写入 `reading_records`（记录字段：`attempt_id`/`child_id`/`story_key`/`story_id`/`story_version`/`answers`/`results`/`score`/`total`/`submitted_at`/`source`）。F 报告会自行严格校验这些身份字段，非法即 `records_corrupt`。
- 前端：`app.js` 整块 `innerHTML` 重绘、click 委托 `data-action`、`apiFetch` 非 2xx 抛错、服务端文本一律 `escapeHtml`；D1 已加入家长工作台与 `.parent-*` 样式块。

### 2.3 必须裁定的结构性风险

`WordTrainer.answer()` 提交后会**推进该词的复习间隔、写入训练日志、影响每日目标与错题本**。第一阶段代码冻结不可修改，因此：

- 若听力题直接走 `answer()`，听力作答会改变第一阶段训练节奏（等于把听力并入单词训练）；
- 若要「只判分、不计入训练进度」，就必须改 `training.py`，而这是冻结文件。

这两条路必须由 GPT 裁定（§7 开放问题 2）。

## 3. 音频来源（三选一，请裁定）

- **方案 A（推荐）：浏览器 Web Speech API（`speechSynthesis`）**，前端朗读 `audio_text`。
  - 优点：零后端、零新依赖、零费用、离线可用、不产生音频文件。
  - 风险：系统可能没有英文语音（需检测并明确提示、禁用本题）；不同机器音色与语速不同；服务端无法校验「实际播了什么」。
- **方案 B：TTS 服务**。需要 API Key、费用、网络与新增依赖；本项目现有 `reading_llm_config.json`（DeepSeek）不含 TTS 能力。
- **方案 C：预生成音频文件**。需要构建期 TTS 流水线与存储；词库变化时需重新生成。

建议采用方案 A，并在界面上明确说明「朗读由本机浏览器提供」。

## 4. 接口设计（待授权）

- `GET /api/reading/listening/next?child_id=`：调用 `WordTrainer.build_question(word_id, "audio_choice")` 取一题，返回 `{ok, mode, child_id, question:{qid, word_id, prompt, audio_text, options}}`；**不回传 `correct_option_id`**（由服务端快照持有）。无可训词时返回 `{ok:true, question:null, reason:"no_trainable_word"}`。
- `POST /api/reading/listening/answer`：body `{attempt_id, qid, selected_option_id, child_id?}`，调用 `WordTrainer.answer()`，返回 `{ok, attempt:{...}}`（是否回传正确答案见 §7 开放问题 6）。
- 不新增字段到 `reading_records`；不写阅读故事、阅读进度、profile、讲解缓存；不调模型。

## 5. 前端设计

- 首页新增「听力训练」入口（与「家长报告」「家长工作台」并列）。
- 新增 `state.listening` 与 `renderListening`：题面提示、四个选项按钮、「再听一遍」按钮、提交锁定（沿用 D2-5-2 的提交挂起锁定语义）、结果与「下一题」。
- 音频：`speechSynthesis.speak(new SpeechSynthesisUtterance(audio_text))`，`lang="en-US"`；检测不到 `window.speechSynthesis` 或英文语音时显示明确提示并禁用本题，不静默失败。
- 服务端文本一律 `escapeHtml`；不引入任何外部资源。

## 6. 文件范围与冻结边界（待授权）

- 允许修改：`frontend/app.js`、`frontend/styles.css`、`reading_server.py`（仅新增听力路由与必要错误码，不改既有路由行为）。
- 允许新增：`reading_listening.py`（薄封装，只调用 `WordTrainer`，不复制其题目与判分逻辑）、`acceptance_d2_6_c.py`、`docs/phase2-c/frozen_hashes.json`（验收产出）。
- 禁止修改：`training.py`、`kb.py`、`training_config.json`、`reading_records.py`、`reading_report.py`、`reading_import.py`、`reading_profile.py`、`frontend/index.html`，以及除听力自身产生的训练 progress/log 之外的数据文件。
- C 基线 = D 冻结清单 `docs/phase2-d/frozen_hashes.json`（47 项 = 44 未变 + 2 修改 + 1 新增）；C 只允许在授权范围内变更，其余逐项哈希必须一致；D1 已冻结，不得借 C 改动 D1 功能。

## 7. 开放问题（请逐条裁定）

1. 音频来源选 A / B / C？
2. 听力作答是否计入第一阶段训练进度（`answer()` 会推进间隔、写日志、影响每日目标与错题本）？若不计入，是否授权改 `training.py`？
3. 本阶段范围：只做词级四选一（复用 `audio_choice`），还是同时做句子级听力（需新题型与新逻辑）？
4. 听力结果是否纳入 F 学习报告（需授权改 F）？本稿建议本阶段不进报告。
5. 交互形态：单题 ad-hoc（`build_question` 已是单题 ad-hoc 会话），还是需要「连续 N 题」的听力会话？
6. 作答后是否回传正确答案与提示，还是只显示对错？
7. 听力 API 是否放在 `reading_server.py`（需授权修改该文件），还是另起独立服务？
8. 验收编号与冻结门槛（建议 C01–C12；浏览器冒烟按 D1 口径属尽力而为、非阻断项）。

## 8. 验收草案（待裁定）

- C01 入口与空态渲染。
- C02 出题契约：返回 `audio_text`/`options`/`prompt`，**不含** `correct_option_id`。
- C03 无可训词（或可训词不足 3 个）时的空态与 `reason`。
- C04 提交体字段与 `attempt_id` 幂等。
- C05 判分：正确选项判对、错误选项判错。
- C06 同一 `qid` 重复提交被拒（不重复计分）。
- C07 未知 `qid` / 题目不属于当前 child 被拒。
- C08 不写 `reading_records`、不改动 F 报告输入（回归佐证）。
- C09 真实模型调用为零（计数器）。
- C10 服务端文本转义（选项与提示）。
- C11 不引入外部资源。
- C12 冻结哈希与全回归（沿用 D16 口径：A 只跑 `--backend-only`）。

## 9. 裁定结果（待 GPT 填写）
