# 第二阶段 C：听力训练（听音选词）设计稿 v3

- 提出：豆包。日期：2026-12-25。
- 状态：v3，已按 GPT 对 v2（固定镜像 SHA `e8dd3a3b19f39310787c734e816d6cafcf594edc`）的复审补齐最后两处契约：两个 POST 接口的 `child_id` 一律走 query 并由 `_parse_child_id(query)` 解析校验；Web Speech 的「播放成功」以所选英文 voice 的 `onend` 事件为准（`onerror` 视为未播放成功并禁止提交，切题/切页时停止上一题未结束的朗读）。其余已裁定内容、C01–C12、文件范围与冻结边界保持不变。**待 GPT 复审授权**（设计稿，不写实现代码）。
- 上游：D1 家长工作台已正式冻结，固定镜像 SHA `82b56a1ace9e857ac6e8a1b123d3ed76a36c7eb1`；私仓提交 `5527623`。
- 本阶段定位：GPT 裁定总路线「B1 → G → F → A → D → **C 听力训练** → E 诊断与补弱 → H 微信小程序」中的 C。家长已明确：口语、发音纠正、ASR 不做。

## 1. 目标与边界

### 目标

- 孩子能在本地做「听发音，选出听到的单词」的听力练习（词级四选一）。
- 题目生成与判分**全部复用第一阶段已冻结的 `WordTrainer`**（`qtype="audio_choice"`），不新写题库逻辑、不复制判分或复习算法、不调模型。
- 服务端只做薄封装；界面层提供语音播放、选项、提交与结果。

### 明确不做

- 口语、发音纠正、ASR、跟读、录音上传（家长已排除）。
- 句子级听力（GPT 裁定本阶段只做词级）。
- 音频文件生成与存储、TTS 服务接入、音频下载。
- 修改第一阶段代码与数据（`training.py`、`kb.py`、`training_config.json` 及其数据文件）；不复制其判分/复习算法做「只判分不计入进度」的旁路。
- 修改 F 学习报告、`reading_records`、阅读故事与阅读进度、profile、讲解缓存、家长资料导入与家长工作台。
- 真实模型调用。

### 必须在界面上讲清的代价（GPT 裁定）

听力题走 `WordTrainer.answer()`，**会计入第一阶段单词训练进度**：正确作答可能推进该词复习间隔，错误作答会影响错题状态与重练队列，并更新每日作答次数/正确数、写入 `practice_log.jsonl`、影响该词后续在每日训练中的安排。因此听力不是与单词训练隔离的独立统计模块，而是单词训练的一种题型；界面不得把它展示成「完全独立、不影响单词训练」的活动。

## 2. 现状盘点（已按 GPT 复审校正）

### 2.1 第一阶段 `WordTrainer` 的 `audio_choice`

- `_make_question()` 支持 `qtype="audio_choice"`：`prompt`=「听发音，选出听到的单词」、`audio_text`=目标词、`options`=4 个 `[{id:"A".."D", text: 单词}]`、`correct_option_id`、`expected_answers=[correct_option_id]`。
- 干扰项从**目标词之外**的可训词中随机抽 3 个，因此**需要至少 4 个可训词（目标词 1 + 干扰项 3）**；不足时 `_make_question()` 返回 `None`（v1 写成「不足 3 个」不准确，已更正）。
- `training_config.json` 的 `question_types` 已含 `audio_choice`，无需改配置。
- `build_question(word_id, "audio_choice")` **要求调用方先给出 `word_id`，它不会自己挑词**；它会创建单题 ad-hoc 会话并把题目快照写入训练 progress（**是写操作**）。
- `grade()` 对 `audio_choice` 按 `strip().upper()` 后的选项 id 比较。
- `answer(question, user_answer, attempt_id)`：只信任服务端快照、`attempt_id` 幂等、同一 `qid` 只能成功作答一次；**它会推进单词状态、写每日统计与训练日志，不是单纯判分函数**。

### 2.2 第二阶段现状

- `reading_server.py` 只监听 `127.0.0.1`，现有 GET/POST 路由见 v1 清单；**没有任何训练或听力端点，也没有任何音频能力**；服务端是 `ThreadingHTTPServer`，请求可能并发。
- 现有 `_parse_child_id()` 与 `CHILD_ID_RE` 可复用；阅读作答走 `POST /api/reading/answers` 写 `reading_records`，F 报告严格校验其身份字段。
- 前端：`app.js` 整块 `innerHTML` 重绘、click 委托 `data-action`、`apiFetch` 非 2xx 抛错、服务端文本一律 `escapeHtml`；D1 已加入家长工作台与 `.parent-*` 样式块。

## 3. 音频方案（GPT 裁定：方案 A，浏览器 Web Speech API）

- 采用 `speechSynthesis` 朗读 `audio_text`，`lang="en-US"`。零后端、零新依赖、零费用。
- **不承诺「离线可用」**：浏览器与操作系统提供的语音可能依赖本机配置或网络服务。
- 语音能力检测（必须在创建服务端题目**之前**完成）：
  - `speechSynthesis.getVoices()` 在页面刚加载时可能返回空列表，必须处理异步加载与 `voiceschanged` 事件；
  - 不能只检测 `window.speechSynthesis` 是否存在，还要检测**是否存在可用英文语音**；
  - 无英文语音时提示家长检查本机语音设置，并**阻止该题进入作答**（避免生成无法使用的遗留题目快照）。
- 语音选择：从 `getVoices()` 中选出可用英文语音，并**显式赋给 `SpeechSynthesisUtterance.voice`**；`utterance.lang` 设为与所选语音匹配的英文语言。
- 播放流程：**首次播放必须由用户点击触发**（按钮文案「播放单词」），不得假设取题完成后自动朗读一定成功。
- **播放成功的判定**：只有收到该次 utterance 的 `onend` 事件，才标记首次播放成功并允许提交；收到 `onerror` 时保持「未播放成功」状态并**禁止提交**；**不能仅凭调用了 `speechSynthesis.speak()` 就认为孩子已经听过题目**。
- 播放成功后才显示或启用「再听一遍」；播放失败时提供「重新播放」与「检查本机语音设置」提示。
- 用户切换页面或题目时，必须**停止上一题尚未结束的朗读**，避免旧题语音继续播放。

## 4. 接口设计（待授权；取题改为 POST）

### 4.1 取题：`POST /api/reading/listening/next`

- 请求形式：`POST /api/reading/listening/next?child_id=...`；`child_id` 由现有 `_parse_child_id(query)` 从 **URL 查询参数**解析并校验（与现有服务端契约一致），**不得只校验 body 而忽略 query**。
- **必须是 POST**：`build_question()` 会写入 `progress.json`（题目快照 + 单题 ad-hoc 会话），不是只读操作；不得为了保留 GET 形式而绕开或隐藏该写入。
- 目标词选择策略（v2 明确）：
  1. 调用 `trainable_words()` 取可训词；
  2. **可训词总数少于 4 个** → 返回 `{ok:true, question:null, reason:"no_trainable_word"}`；
  3. 否则从可训词中**随机选一个**目标词，传入 `build_question(word_id, "audio_choice")`；
  4. 若 `build_question()` 返回 `None`，同样按无题可出处理。
  - 不另建词库、不复制干扰项生成逻辑、不自行生成选项；本版本**不承诺**间隔复习优先级或词汇均衡分配（以后需要再另行设计）。
- 响应只返回公开字段：`{ok, mode, child_id, question:{qid, word_id, prompt, audio_text, options}}`；**不返回** `correct_option_id`、`expected_answers` 及任何内部判分字段。
- 无题可出的口径是「总可训词不足 4 个」，不是「少于 3 个」。

### 4.2 作答：`POST /api/reading/listening/answer`

- 请求形式：`POST /api/reading/listening/answer?child_id=...`；`child_id` 同样由 `_parse_child_id(query)` 从 URL 查询参数解析并校验。body 中的 `child_id` **可以省略**；如果提供，必须与 query 解析出的值一致，不一致即拒绝。
- body：`{attempt_id, qid, selected_option_id, child_id?}`。
- `attempt_id` 由前端为一次提交生成**稳定唯一 ID**，网络重试必须复用同一个 ID；`answer()` 对已存在的 `attempt_id` 会**直接返回原记录**（不重复计分、不重复写日志），因此不把它描述成「内容不同即冲突」。
- **格式约束**：前端生成的 ID 必须符合服务端实际校验规则，建议直接复用现有 `ATTEMPT_ID_RE = ^[A-Za-z0-9_-]{8,64}$` 并由服务端校验，不合法即返回 400（稳定错误码）；不能只保证「唯一」而不保证格式合法。
- 同一 `qid` **换 `attempt_id` 再次提交 → 拒绝**；同一 `attempt_id` 重试 → 返回原记录。
- 成功后允许返回：`is_correct`、`correct_option_id`、必要的简短反馈；前端据此显示正确单词。
- **禁止**把 `WordTrainer.answer()` 的完整返回记录原样回传前端（含 `expected_answer`、复习间隔变化、日志状态等内部字段）；服务端必须构造**白名单响应**。
- `child_id` 必须服务端校验：复用现有 `_parse_child_id()` 与 `CHILD_ID_RE`；POST body 若含 `child_id`，必须与请求上下文一致。

### 4.3 异常映射（稳定错误码，不返回 Python 堆栈）

`TrainingError`、`QuestionAlreadyAnsweredError`、训练数据损坏、文件写入失败都必须映射到明确的 HTTP 状态码与稳定错误码；不得全部落成模糊的 `internal_error`，也不得把异常堆栈返回前端。

### 4.4 并发写保护（阻断项）

服务端是 `ThreadingHTTPServer`，而 `build_question()` 与 `answer()` 都会读写同一个 `progress.json`，`answer()` 还会追加训练日志。处方：

- 在 `ReadingHTTPServer` 中为听力训练增加一个专用 `threading.RLock`；
- 统一加锁的操作至少包括：创建 `WordTrainer` 并执行必要的初始化恢复、`build_question()`、`answer()`、以及其他会读改写同一训练进度文件的听力操作；
- **锁必须覆盖共享的 progress 文件**，不得只按 `child_id` 分锁（多孩子并发保存仍可能互相覆盖）。

### 4.5 数据边界

允许产生：训练 `progress.json` 与 `practice_log.jsonl`（第一阶段听力题的自然写入）。
禁止改变：`reading_records`、故事、阅读进度、profile、讲解缓存。

## 5. 前端设计

- 首页新增「听力训练」入口（与「家长报告」「家长工作台」并列）。
- 新增 `state.listening` 与 `renderListening`：语音能力检测状态、题面提示、四个选项按钮、「播放单词」→「再听一遍」、提交锁定（沿用 D2-5-2 提交挂起锁定语义）、结果（对错 + 正确单词）与「下一题」。
- 语音检测未通过时不取题，显示提示并禁用作答；**未收到该次朗读的 `onend` 之前不允许提交**；播放失败（`onerror`）时禁止提交并给出重播/检查语音设置提示；切换题目或离开页面时停止上一题未结束的朗读。
- 界面必须明确说明「做听力题会影响单词复习状态」。
- 单题 ad-hoc：每题由 `build_question()` 创建单题会话，做完点「下一题」再取一题；**不做连续 N 题会话、批次管理或连续题数计数**。
- 服务端文本一律 `escapeHtml`；不引入外部资源、新依赖、TTS 服务或音频文件。

## 6. 文件范围与冻结边界（范围不变）

- 允许修改：`frontend/app.js`、`frontend/styles.css`、`reading_server.py`（仅新增听力 API、错误映射与必要的锁，不改已有路由行为）。
- 允许新增：`reading_listening.py`（薄封装，只调用 `WordTrainer`）、`acceptance_d2_6_c.py`、`docs/phase2-c/frozen_hashes.json`（验收产出）。
- 禁止修改：`training.py`、`kb.py`、`training_config.json`、`reading_records.py`、`reading_report.py`、`reading_import.py`、`reading_profile.py`、`frontend/index.html`，以及 D1 与其他已冻结阶段文件。
- C 冻结基线**沿用 D1 冻结清单的 47 项**（`docs/phase2-d/frozen_hashes.json`），不得重新定义基线来掩盖已有文件变化；C12 必须核对 `training.py`、`training_config.json` 等第一阶段冻结文件哈希不变。
- 不另起独立服务、不加端口、不加启动流程。

## 7. 八项开放问题的裁定结果（已落定）

1. **音频来源**：方案 A（浏览器 Web Speech API），补充语音检测、首次点击播放、播放失败处理，不承诺离线可用。
2. **是否计入训练进度**：**接受计入**，不授权改 `training.py`，也不授权复制算法做旁路；界面讲清代价。
3. **范围**：只做词级四选一，不做句子级听力。
4. **是否纳入 F 报告**：**不纳入**，不改 F；听力只写第一阶段 progress/log，不写 `reading_records`。
5. **交互形态**：单题 ad-hoc，不做连续 N 题会话。
6. **是否回传正确答案**：**作答成功后**可回传 `is_correct`、`correct_option_id` 与简短反馈；作答前不得回传；禁止原样回传 `answer()` 完整记录（必须白名单）。
7. **API 位置**：放在 `reading_server.py`，只新增听力路由与必要错误处理/锁。
8. **验收编号**：接受 C01–C12，并按 §8 补充具体检查；浏览器冒烟沿用 D1 口径（尽力而为、非阻断），但服务端契约、前端基本交互、回归与冻结哈希必须通过，不得因冒烟未做而降级其他验收。

## 8. 验收（已按 GPT 表格修订）

- **C01** 听力入口、初始状态、无题空态、语音不可用提示。
- **C02** 创建题目成功；返回 `prompt`、`audio_text`、`options`；不返回正确选项及内部判分字段。
- **C03** 总可训词不足 4 个时不出题；至少 4 个时能正常出题。
- **C04** 提交字段校验（含 `attempt_id` 格式不合法被拒）、`attempt_id` 稳定重试、重复请求不重复计分。
- **C05** 正确选项判对、错误选项判错；正确答案只在提交后返回。
- **C06** 同一 `attempt_id` 重放返回原结果；同一 `qid` 换 `attempt_id` 再次提交被拒绝。
- **C07** 未知 `qid`、其他 child 的 `qid`、无效 `child_id` 均被拒绝。
- **C08** 不写 `reading_records`，不改变 F 报告输入。
- **C09** 真实模型调用为零。
- **C10** 所有服务端文本安全转义，选项与提示不产生 HTML 注入。
- **C11** 不引入外部资源、新依赖、TTS 服务或音频文件。
- **C12** 冻结哈希、第一阶段及 B1/G/F/A/D 回归全部符合既定口径（A 只跑 `--backend-only`）；并核对 `training.py`、`training_config.json` 等第一阶段冻结文件哈希不变。**冻结清单的 47 项必须来自 D1 正式冻结版本（`docs/phase2-d/frozen_hashes.json`），不得从当前工作区重新生成一个基线。**

## 9. 本次交付确认（对应 GPT 要求的六点）

> **v3 追加确认（对应 GPT 对 v2 的两处契约缺口）**
> 1. 两个 POST 接口的 `child_id` 一律走 query，由 `_parse_child_id(query)` 解析并校验：取题 `POST /api/reading/listening/next?child_id=...`、作答 `POST /api/reading/listening/answer?child_id=...`；作答 body 中的 `child_id` 可省略，若提供必须与 query 解析值一致；**不允许只校验 body 而忽略 query**。
> 2. 语音播放成功判定：从 `getVoices()` 选出可用英文语音并显式赋给 `utterance.voice`，`utterance.lang` 与所选语音匹配；**只有收到该次 utterance 的 `onend` 才标记首次播放成功并允许提交**；`onerror` 保持未播放成功并禁止提交；切换页面或题目时停止上一题未结束的朗读；不能仅凭调用 `speak()` 判定孩子已听过题目。
> 3. 按非阻断提醒补入：`attempt_id` 格式约束（复用 `ATTEMPT_ID_RE = ^[A-Za-z0-9_-]{8,64}$`，服务端校验）与 C12 的基线来源要求（47 项必须来自 D1 正式冻结清单，不得从当前工作区重新生成）。
> 4. 其余已裁定内容、C01–C12、文件范围与冻结边界全部保持不变；未写实现代码，未改其他文件。

1. §7 八项裁定已按本次决定落定。
2. 取题接口已改为 POST。
3. 已明确「至少 4 个可训词」的出题门槛与目标词选择策略（随机选一词，不承诺间隔优先级）。
4. 已增加共享 progress 文件的并发写保护（专用 `threading.RLock`，覆盖创建/出题/作答等全部读改写，不按 child 分锁）。
5. 已增加语音检测、首次播放（必须用户点击）与播放失败处理（失败禁止提交）。
6. C01–C12 已按裁定表修订；文件范围与冻结边界没有扩大。

## 10. 裁定结果（待 GPT 复审填写）
