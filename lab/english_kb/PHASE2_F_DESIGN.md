# 第二阶段 F：学习报告（家长可读的学习小结）设计稿 v6

提出：豆包。日期：2026-12-24。v6 已按 GPT 对 v5（固定 SHA `d117687c843da88e61ae480944726010d275313e`）的裁定处方修订，见 §10。
上游：第二阶段总路线由 GPT 裁定为 B 阅读增强 → G 个性化基础 → **F 学习报告** → A 家长资料导入 → D 家长工作台 → C 听力 → E 诊断补弱 → H 小程序。B1 冻结于 `36e2e89490b29626348a11e9b0b938812028f1f9`；G 冻结于 `ac07b7e4c7cc60cf8302bb4dc56c71485e2c4eb7`。

## 1. 目标与边界

**目标**：家长打开一个页面就能看清孩子这段时间读了什么、读得怎么样、卡在哪——全部由本机已有数据**确定性派生**，零模型调用、零外部资源、零新增写入。

**明确不做**（避免 scope 膨胀）：
- 任何模型调用；任何生成式评语、个性化建议、鼓励话术
- **任何规则标签**（GPT 裁定：不做「正确率低于 60%」之类标签，避免报告提前变成诊断系统）
- 诊断归因与补弱推荐（E）；家长资料导入（A）；家长工作台的多页 / 权限 / 多孩子管理（D）
- 导出 PDF / Excel / 分享链接 / 邮件或消息推送；不引入任何打印库（打印仅 `@media print`）
- **阅读时长统计**：现有 attempt 没有 duration 字段；不新增提交字段、不改 D2-5-2 已冻结的提交契约（已知缺口）
- 跨孩子对比、排名、目标设定
- **任何写操作**：报告是纯读派生，`GET` 绝不落盘

**依赖与不动项**：只读复用 `reading_records.ReadingRecordStore.list_attempts`、`reading_profile` 的星星与 profile 视图、`reading_stories.json` 故事元信息、`reading_explain_cache.json` 讲解缓存（**自行只读解析，不调用 explainer、不触发任何模型、不修改 `reading_explain.py` 与缓存文件**）。不改 `kb.py`、`reading.py`、`reading_engine.py`、`reading_llm.py`、`reading_records.py`、`reading_explain.py`、`reading_profile.py`、`reading_pending.py`。

## 2. 文件边界

| 类型 | 文件 | 说明 |
| --- | --- | --- |
| 新增 | `reading_report.py` | 报告派生：数据读取与严格校验、窗口过滤、聚合、错题与查词统计、错误码 |
| 新增 | `acceptance_d2_6_f.py` | F 的 19 项验收 |
| 修改 | `reading_server.py` | 新增 `GET /api/reading/report` 一个路由 + 错误码 + 辅助方法 |
| 修改 | `frontend/app.js` | 首页「家长报告」入口 + 报告视图（概览 / 趋势 / 故事明细 / 错题 / 查词） |
| 修改 | `frontend/styles.css` | **只追加**规则（报告视图 + `@media print`） |

**基线**：以 G 冻结状态为基线，共 **41 项**受控文件 = 原 35 项不变 + G 修改 3 项（取 G 新哈希）+ G 新增 3 项。F 只允许改上表 3 项、新增 2 项，**其余 38 项哈希不得变**；G 的冻结记录 `docs/phase2-g/frozen_hashes.json` 保持原样不覆盖，F 另存 `docs/phase2-f/frozen_hashes.json`。

## 3. 数据来源、字段映射与派生口径（全部只读）

### 3.1 字段映射（不重新判分、不重新生成结果）

`reading_records.list_attempts()` 返回的是**持久化记录**；服务层 `attempt_view()` 才是「记录 + 故事版本」组合成结果视图的既有适配逻辑。**F 不复用、不修改 `attempt_view()`，也不重新判分、不重新生成任何结果**，只直接读取下列**持久化字段**：

| 持久化字段（记录内） | 用途 | 校验 |
| --- | --- | --- |
| `child_id` | **F 不使用记录内部的 `child_id` 字段** | 归属**以 `list_attempts(child_id)` 所读取的存储桶为唯一依据**；不校验记录内部 `child_id` 与存储桶是否一致，也不参与任何统计或过滤 |
| `story_key` | 故事版本定位 | **缺失或空字符串** → 按 `f"{story_id}#v{story_version}"` 回退；**非空字符串必须恰好等于** `f"{story_id}#v{story_version}"`，不一致或类型非法 → 500 `records_corrupt`（`record_fingerprint()` 并不保护该字段，正常提交时服务端生成的就是这个规范键） |
| `story_id` | 故事身份、回退定位 | `list_attempts` 只保证它是字符串（不保证非空、不保证格式）；**F 自行校验非空且符合 `STORY_ID_RE`**，否则 500 `records_corrupt` |
| `story_version` | 版本区分、回退定位 | `list_attempts` 只保证是整数且排除 `bool`（不保证为正）；**F 自行校验正整数（`>= 1`）且排除 `bool`**，否则 500 `records_corrupt` |
| `story_title` / `scene_id` | 展示（记录自带快照） | 缺失时用故事元信息补；仍缺失则 `null` |
| `score` / `total` | 得分与题数 | **必须非负整数且排除 `bool`**；缺失或非法 → 500 `records_corrupt`（与 G 一致，不静默） |
| `results[]` | 错题统计 | 必须是 list；每项 `question_id` 为字符串、`is_correct` 为 `bool`；非法 → 500 `records_corrupt` |
| `answers[]` | **F 不使用** | 结构合法性由 `list_attempts` 的幂等指纹校验保证（必须是 list、每项含字符串 `question_id` 与 `selected_option`）；缺失或结构非法 → 500 `records_corrupt` |
| `submitted_at` | 窗口与趋势 | 见 §3.2；无效不报错，单列计数 |
| `source` / `attempt_id` | **F 不使用**（不做任何统计，也不自行校验） | — |

**正则来源**：`reading_report.py` **不 import `reading_server`**（避免循环依赖），模块内自带 `STORY_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")`，并由验收断言它与 `reading_server.STORY_ID_RE` 完全一致（见 §7 第 16 项）。

**故事版本定位**：读 `reading_stories.json`（既有 `_read_stories`），以 `stories[story_key]` 取对应版本；只读 `title` / `scene_id` / `word_count` / `questions[].question`（题干）。**同 `story_id` 不同 `story_version` 是不同 `story_key`，必须分开统计**；故事版本不存在（已被替换 / 删除）→ 该记录仍计入次数、得分与错题，但词数与题干降级为 `null` 并置 `partial: true`。

### 3.2 时间与窗口（口径闭合）

- `submitted_at` 由既有 `_now_iso()` 产出，固定 `+08:00` 偏移、秒级精度。
- **有效时间** = 可被 `datetime.fromisoformat` 解析 **且** 带时区偏移（`tzinfo` 非空）。
- **时区归一（必须）**：有效时间解析后**统一转换为 `+08:00` 时区**（`astimezone`），再取日期部分聚合 `daily`；窗口比较**一律使用带时区的 `datetime` 对象比较**，**不得直接比较不同偏移的日期字符串**。这样跨时区时间戳不会被归入错误的日期。
- **无效时间**（无法解析 / 无时区偏移 / 非字符串）：**不进入任何日期窗口统计**——不计入 `overview.attempts`、得分、故事明细、错题、每日趋势；只计入 `overview.undated_attempts`，且该计数统计**该 child 的全部无效时间记录，不受 `days` 窗口影响**。报告与前端必须明确说明这一点，**绝不猜测记录日期**。
- 窗口：基准 `now`（`+08:00` 带时区 `datetime`）。`days` 缺省 → 不设下界（`window.days: null`、`since: null`）；否则 `since = now - days 天`，记录计入窗口当且仅当有效时间且 `submitted_at >= since`（带时区 `datetime` 比较）。
- `until = now` 仅作回显；有效时间但**晚于 `until`** 的记录（时钟异常）**仍计入**窗口统计与趋势，并单列 `overview.future_attempts` 暴露，不静默丢弃。

### 3.3 聚合口径

- `overview.attempts` = 窗口内**有效时间**记录条数；`correct = Σscore`；`total = Σtotal`；`accuracy = correct / total`，`total = 0` 时为 `null`（不写 0%，不猜）。
- `stories_read` = 窗口内去重 `story_key` 数（每条记录都有 `story_key`，见 §3.1）。
- `words_read` = 窗口内**去重 `story_key`** 的故事 `word_count` 之和（**同一 `story_key` 重读只计一次**；同 `story_id` 不同版本分别计）；任一故事版本缺失或 `word_count` 缺失 / 非法 → `words_read: null` 且 `partial: true`。
- `last_submitted_at` = 窗口内有效时间最大值；无则 `null`。
- **故事明细**（按 `story_key` 分组，窗口内有效时间记录）：
  - `attempts` = 该键记录数
  - `best_score` = `max(score)`
  - `last_score` = **最新一条**（`submitted_at` 升序最后一条）的 `score`
  - `total` = 最新一条的 `total`
  - `first_submitted_at` / `last_submitted_at` = 最早 / 最晚有效时间
  - `story_title` / `scene_id`：记录快照优先，缺失时使用对应故事版本元信息补齐，仍缺失为 `null`
  - `word_count`：**只从对应故事版本元信息读取，不从 attempt 记录读取**（现有服务端保存 attempt 时只含 `story_title` 与 `scene_id`，不含 `word_count`）；必须是非负整数且排除 `bool`；缺失或非法时 `words_read` 置 `null`、`partial` 置 `true`
  - 排序：按 `last_submitted_at` 倒序
- **错题清单**（只做事实展示，不推断薄弱点、不推荐训练、不生成建议）：窗口内有效时间记录中 `results[].is_correct = false` 的条目，按 `(story_key, question_id)` 聚合（`story_key` 恒有值，见 §3.1）：
  - `wrong_count` = 该键下 `is_correct = false` 条数
  - `answered_count` = 该键下该 `question_id` 的全部作答条数（含答对）
  - `question_text` = 对应故事版本的题干；缺失为 `null`
  - `last_selected_option` / `correct_option` = 最新一条的选项（来自记录 `results`）
  - 排序：`wrong_count` 倒序，其次 `answered_count` 倒序
- **每日趋势** `daily[]`：按**归一到 `+08:00` 之后**的日期部分聚合 `{date, attempts, correct, total}`，按 `date` 升序。

### 3.4 查词与句子讲解（讲解缓存派生）

- 只读解析 `reading_explain_cache.json`，在 `reading_report.py` 内实现**与 B1 缓存外层结构一致的严格校验**：`schema_version` 必须等于 B1 的 `CACHE_SCHEMA_VERSION`（且排除 `bool`）、`entries` 必须是 dict、每个键必须是 str、每个值必须是 dict。任一不符 → 视为**缓存损坏**。
- **缓存损坏 → 只降级 `explain` 段**：`{"available": false, "reason": "explain_cache_corrupt", "word_lookups": null, "sentence_explains": null, "top_words": null, "ignored_keys": null}`，其余报告段正常返回；**必须暴露损坏状态，不得把损坏伪装成零查词**；**原缓存文件字节不变**；不改变 B1 自身「损坏即拒绝读写、不覆盖」的行为。
- **缓存文件不存在**是正常态：`available: true`，各计数为 0。
- 键约定（与 B1 写入一致）：`w:<child_id>:<story_id>:<version>:<idx>:<word>`、`s:<child_id>:<story_id>:<version>:<idx>`。解析方式：先按**精确前缀** `w:{child_id}:` / `s:{child_id}:` 过滤（**只统计请求 `child_id`，绝不泄漏其他 child 的条目**），再从右侧切分（`rsplit(":", 3)`），因此 `story_id` 内含冒号也不误判。
- `word_lookups` = 该 child 的 `w:` 条目数（**按缓存键计，同一词在不同故事 / 不同位置分别计**）；`sentence_explains` = `s:` 条目数。
- `top_words` = 按**标准化 word**（键末段，去首尾空白后 `casefold()`，与 B1 写入时的 `surface.casefold()` 口径一致）聚合的词频 Top N，默认 5、上限 20；`count` 为该词出现的缓存键条目数；按 `count` 倒序、词升序。
- 前缀属于该 child 但**格式不符约定**的键：不计入统计，单列 `ignored_keys` 暴露（不静默丢弃）。
- **缓存无时间戳 → 只能给累计值，不受 `days` 窗口影响、不进趋势**；响应 `note` 与前端都必须如实标注。

### 3.5 星星与 profile

- `profile` 段直接取 `reading_profile.build_view()`（与首页**同源**）：`avatar_id` / `theme_id` / `companion_id` / `stars` / `star_rule`。
- `stars` 是**累计值，不受窗口影响**；profile 文件损坏 → 500 `profile_corrupt`（沿用 G 行为，不静默）。

## 4. API 契约

`GET /api/reading/report?child_id=default&days=30`

- `days` 可选：整数 **1..365**（排除 `bool`、拒绝字符串 / 浮点 / 0 / 负数 / 超范围 / 重复参数）；缺省 = 全部。非法 → 400 `invalid_request`。
- 未知但合法的 `child_id` → 返回**空报告**（各项 0 / `null`），不 404、**不创建任何文件**；响应 `child_id` 保持请求值。
- `GET` 只读：不创建、不修改 `reading_progress.json` / `reading_profile.json` / `reading_explain_cache.json` / `reading_stories.json` 任何字节。
- 错误：400 `invalid_request`；500 `records_corrupt`；500 `profile_corrupt`；500 `internal_error`（故事文件损坏）。**讲解缓存损坏不产生 500**（见 §3.4）。
- 响应结构（示意）：

```json
{
  "ok": true,
  "child_id": "default",
  "window": {"days": 30, "since": "2026-11-24T19:00:00+08:00", "until": "2026-12-24T19:00:00+08:00"},
  "notes": {
    "undated": "时间无效的记录不计入任何窗口统计，单列在 undated_attempts，且不受 days 影响",
    "explain": "查词与讲解为累计值，缓存无时间信息，不受 days 影响",
    "stars": "星星为累计值，不受 days 影响"
  },
  "profile": {"avatar_id": "scholar_1", "theme_id": "paper", "companion_id": "owl", "stars": 12, "star_rule": "每答对 1 题得 1 颗星"},
  "overview": {
    "attempts": 9, "correct": 21, "total": 27, "accuracy": 0.7778,
    "stories_read": 4, "words_read": 512, "partial": false,
    "last_submitted_at": "2026-12-24T18:40:00+08:00",
    "undated_attempts": 1, "future_attempts": 0
  },
  "daily": [{"date": "2026-12-24", "attempts": 2, "correct": 5, "total": 6}],
  "stories": [{"story_key": "s1#v1", "story_title": "…", "scene_id": "…", "attempts": 3, "best_score": 3, "last_score": 2, "total": 3, "first_submitted_at": "…", "last_submitted_at": "…", "word_count": 128}],
  "wrong_questions": [{"story_key": "s1#v1", "question_id": "q2", "question_text": "…", "wrong_count": 2, "answered_count": 3, "last_selected_option": "B", "correct_option": "A"}],
  "explain": {"available": true, "reason": "", "note": "累计值，缓存无时间信息", "word_lookups": 14, "sentence_explains": 5, "top_words": [{"word": "orchard", "count": 3}], "ignored_keys": 0}
}
```

- 隐私：响应只含 `child_id`、内置枚举 id、计数、时间戳、本地已有的故事标题与题干；**不含文件路径、密钥、姓名**；不送模型。

## 5. 前端

- 首页新增「家长报告」入口按钮，打开报告视图（同一 SPA，**不新增页面文件、不新增外部资源**）。
- 报告视图：概览卡（阅读次数 / 正确率 / 故事数 / 词数 / ⭐ 星星 / 最近阅读）+ 每日趋势（**纯 CSS 柱状，零图表库**）+ 故事明细表 + 错题清单 + 查词与讲解统计。
- 窗口切换：**只有「全部 / 近 7 天 / 近 30 天」三个按钮**（API 保留 1..365 灵活性，前端不开放任意天数；**不得新增 `<input type="radio">`**）。
- 口径说明区：如实显示「时间无效的记录不计入窗口，单列计数」「查词为累计值、无时间信息」「星星为累计值」。
- 讲解缓存损坏时：`explain` 区域显示「讲解缓存已损坏，查词统计暂不可用」提示，**不显示 0**。
- **打印（纳入 F）**：只追加 `@media print` 规则——隐藏入口与操作按钮、白底黑字、表格不跨页断裂；**不做 PDF 导出、不引入打印库**。
- 失败显示错误并可重试；报告加载**不阻塞**首页、阅读、答题与提交锁。
- 硬约束（沿用 B1/G 经验）：加载期不得访问 `app`/`modeBadge`/`brandHome` 之外的 DOM id；`frontend_submit_lock_test.mjs` 必须仍 3/3；不新增任何外部资源请求。

## 6. 隐私

- 报告不新增任何持久化数据；不写日志文件；响应与日志脱敏，不含路径与密钥。

## 7. 验收（19 项）

| # | 验收项 |
| --- | --- |
| 01 | 空数据：全新 data_dir → 200，各项 0 / `null`，`undated_attempts` 为 0，且不创建任何文件 |
| 02 | 聚合口径：构造固定 attempts（含同一故事重读）→ 次数 / 正确率 / 故事数 / **去重词数** 与手算一致 |
| 03 | 窗口过滤：`days=7` 只含近 7 天、缺省全含、恰好等于 `since` 的记录计入 |
| 04 | 非法 `days`（0 / 负 / 非整数 / 超范围 / 布尔 / 字符串 / 重复参数）→ 400，且不写文件 |
| 05 | 双 child 隔离：A 的报告不含 B 的任何记录、错题、查词、星星 |
| 06 | 未知但合法 `child_id` → 空报告，不 404、不建文件，响应 `child_id` 为请求值 |
| 07 | 记录损坏 / 字段非法 → 500 `records_corrupt`，不静默计分：覆盖 `score`·`total` 非法（缺失、布尔、负数、字符串、浮点）、`results` 结构非法、**`story_id` 缺失或类型非法**、**`story_version` 缺失 / `bool` / 非整数**、**`answers` 缺失或结构非法**（后三类由 `list_attempts` 的指纹校验抛出，F 必须按 `records_corrupt` 处理、不得降级） |
| 08 | 讲解缓存损坏 → `explain.available=false` 且 `reason="explain_cache_corrupt"`、计数为 `null`（不是 0），其余段正常，**原缓存文件字节不变** |
| 09 | 故事版本缺失（`story_key` 不在 stories）→ 仍 200，词数 / 题干降级为 `null` 且 `partial: true`，不崩；**`word_count` 缺失、`bool`、负数、字符串、浮点数时，故事明细 `word_count` 为 `null`、总 `words_read` 为 `null`、`partial` 为 `true`**；合法的非负整数正常计入，且同一 `story_key` 重读只计一次 |
| 10 | `submitted_at` 无法解析或无时区 → 不进每日趋势 |
| 11 | 写边界：调用前后 data_dir 内全部文件字节不变 |
| 12 | 星星与 `GET /api/reading/profile` 的 `stars` 完全一致（同源、跨窗口不变） |
| 13 | 前端：报告视图渲染（Node vm 脚本断言关键结构与文本）+ 三档窗口切换 + 错误路径 + 缓存损坏提示；无 radio；提交锁仍 3/3；无外部请求；`@media print` 规则存在 |
| 14 | 冻结哈希 + 回归：38 项不变、3 项记新哈希、2 项新增（落盘 `docs/phase2-f/frozen_hashes.json`）；回归 D2-5-2、D2-5-3、提交锁、D2-5-4、D2-4 离线、**B1 13 项**、**G 15 项** |
| 15 | **无效时间戳的窗口口径**：无效时间记录不进入任何日期窗口统计（次数 / 得分 / 故事 / 错题 / 趋势均不含），`undated_attempts` 统计该 child **全部**无效时间记录且**不受 `days` 影响**（`days=7` 与缺省下该值相同）；**同一时刻分别用 `+08:00` 与其他时区偏移（如 `+00:00`、`-05:00`）表示时，必须归入同一个北京时间日期** |
| 16 | **故事聚合边界**：同 `story_id` 不同 `story_version` 按不同 `story_key` 分开统计；同一 `story_key` 重读词数只计一次；`best_score` / `last_score` / `total` 规则用多次作答数据验证；**`story_key` 缺失或为空字符串时按 `f"{story_id}#v{story_version}"` 正确回退定位**；**`story_id` 为空字符串或不符合 `STORY_ID_RE`、`story_version` 为 0 或负数、非空 `story_key` 与身份字段拼出的规范键不一致、`story_key` 为非字符串类型，均返回 500 `records_corrupt`**；并断言 `reading_report.STORY_ID_RE` 与 `reading_server.STORY_ID_RE` 完全一致 |
| 17 | **讲解缓存专项**：分别验证缓存正常、文件不存在、JSON 损坏、`schema_version` 错误、`entries` 类型错误、**其他孩子缓存键混入**；损坏只降级 `explain` 段且原文件字节不变 |
| 18 | **查词统计口径**：同一词在不同故事 / 不同位置按缓存键分别计条目数；`top_words` 按标准化 word 聚合；**不泄漏其他 `child_id` 的条目** |
| 19 | **规模测试**：构造 1000 条 attempts，聚合结果与手算一致、接口正常返回；**记录实际耗时即可，不设固定耗时门槛** |

## 8. 开工顺序（后端先行）

1. `reading_report.py` + 单元级自测（口径与边界）
2. `reading_server.py` 一个 GET 路由
3. 后端黑盒验收（01–12、15–19）
4. 前端（入口 / 报告视图 / 口径说明 / 打印样式）
5. 19 项验收 + 全部回归 → 提交新固定 SHA 送审

## 9. GPT 裁定结果

### 9.1 对 v1 的裁定（v2 已逐条落实）

1. 讲解缓存损坏 → **降级，不让整份报告 500**：`explain.available=false`、`reason="explain_cache_corrupt"`，其余段正常；必须暴露损坏状态，不得伪装成零查词；F 的降级只适用于报告读取，不改变 B1 行为。→ 已写入 §3.4、§4、§7（08、17）。
2. 缓存读取方式 → **自行只读解析，不改 B1 文件**：在 `reading_report.py` 内实现与 B1 外层结构一致的严格校验；不得修改 `reading_explain.py` 或缓存文件。→ §1、§3.4。
3. 窗口参数 → **保留 `days` 整数 1..365、缺省全部**；前端只提供全部 / 7 天 / 30 天三个入口。→ §4、§5。
4. 错题清单 → **只做事实展示，归因留给 E**：不推断薄弱点、不推荐训练、不生成建议。→ §3.3。
5. 规则标签 → **F 阶段不做**。→ §1。
6. 验收项数 → 14 项基本够，**必须补 5 项**（现共 19 项）。→ §7（15–19）。
7. 打印样式 → **纳入 F**，只做 `@media print`，不做 PDF 导出、不引入打印库。→ §5、§7（13）。
8. 设计文字修正 → 明确 `list_attempts()` 返回持久化记录、`attempt_view()` 才是记录 + 故事版本的组合视图；F 必须写清直接读取哪些持久化字段、如何定位故事版本，**不得重新判分或重新生成结果**。→ §3.1。
9. 授权状态 → **v1 暂不授权实现**；v2 复审通过后即可开工。

### 9.2 对 v2 的终审裁定（v3 已逐条落实）

1. **必改 1（故事身份字段约束）**：现有 `list_attempts()` 对每条记录调用 `record_fingerprint()`，要求 `story_id` 是字符串、`story_version` 是整数（排除 `bool`）、`answers` 是合法列表；缺失时会在 F 的聚合逻辑运行前就抛 `records_corrupt`。因此 v2 中「`story_key` 缺失时回退、两者都不可用 → 记为无故事键」的写法不符合现有代码。→ v3 §3.1 已改为：`story_key` 非空字符串直接使用、缺失或空字符串用身份字段回退；`story_id` / `story_version` 的有效性由 `list_attempts` 保证，缺失或非法按 500 `records_corrupt` 处理，**不得降级为无故事键记录**。
2. **必改 2（删除不可达的 `unkeyed_attempts` 设计）**：→ v3 已删除 §3.3 的 `overview.unkeyed_attempts`、错题按 `(null, question_id)` 聚合的分支、`words_read` 的「存在无故事键记录」条件，删除 §4 响应示例中的 `unkeyed_attempts`，并把 §7 第 16 项改为验证「`story_key` 缺失时按故事身份回退定位」。
3. **必改 3（`attempt_id` 校验描述）**：`list_attempts()` 只检查 `attempt_id` 是否为字符串，不保证非空。→ v3 采用建议的第一种：**F 不使用 `attempt_id` 做统计，也不自行校验**，该映射项已从 §3.1 删除（`source` / `attempt_id` 一行标注「不使用」）。
4. **验收补充**：§7 第 07 项已扩展覆盖 `story_id` 缺失或类型非法、`story_version` 缺失 / `bool` / 非整数、`answers` 缺失或结构非法，以及 `story_key` 缺失但身份字段有效时正确回退定位。
5. 其余（时间口径、缓存降级、查词统计、错题事实展示、窗口参数、打印边界、文件冻结方案）**均可接受**；B1 缓存键结构支持精确 child 前缀过滤与右侧切分。
6. 授权状态 → **v2 暂不授权开工**；v3 终审通过后即可授权实现。

### 9.3 对 v3 的裁定（v4 已逐条落实）

1. **必改 1（§3.1 不应高估 `list_attempts()` 的校验能力）**：`record_fingerprint()` 实际只保证 `story_id` 是字符串（不保证非空或符合 `STORY_ID_RE`）、`story_version` 是整数且排除 `bool`（不保证大于零）、`answers` 满足指纹结构；它**不校验 `story_key` 是否与故事身份一致**，也**不校验记录内部的 `child_id` 是否与所属存储桶一致**。→ v4 §3.1 已改为：`story_id` 由 F 自行校验非空且符合 `STORY_ID_RE`、`story_version` 由 F 自行校验正整数且排除 `bool`、`story_key` 非空时必须等于 `f"{story_id}#v{story_version}"`（不一致或类型非法 → 500 `records_corrupt`）、归属以 `list_attempts(child_id)` 的存储桶为唯一依据且不使用记录内部 `child_id` 参与统计或过滤；并写明 `reading_report.py` 不 import `reading_server`、模块内自带 `STORY_ID_RE` 且由验收断言与 `reading_server.STORY_ID_RE` 一致。
2. **必改 2（§3.2 每日趋势必须明确时区转换）**：有效时间允许任何带时区偏移的 ISO 时间，直接取 `.date()` 不一定是北京时间日期。→ v4 §3.2 已改为：有效时间解析后统一 `astimezone` 到 `+08:00` 再取日期聚合 `daily`；窗口比较一律使用带时区的 `datetime` 对象，不得直接比较不同偏移的日期字符串；§3.3 的 `daily` 口径同步改为「归一后的日期部分」。
3. **验收补充**：§7 第 16 项已增加「`story_id` 为空字符串或不符合 `STORY_ID_RE`、`story_version` 为 0 或负数、非空 `story_key` 与规范键不一致 → 500 `records_corrupt`」及正则一致性断言；第 15 项已增加「同一时刻分别用 `+08:00` 与其他时区偏移表示时必须归入同一个北京时间日期」。
4. 其余 19 项验收与文件边界**保持不变**。
5. 授权状态 → **v3 方向通过，暂不授权实现**；v4 复审通过后即可授权实现。

### 9.4 对 v4 的裁定（v5 已落实）

1. v4 的两项处方落实**通过**：故事身份字段自行校验、规范 `story_key` 一致性校验，以及统一转换到北京时间后聚合每日趋势。
2. **必改（唯一）**：§3.3 原写「`story_title` / `scene_id` / `word_count` = 记录快照优先」与实际持久化结构不符——现有 `reading_server.py` 保存 attempt 时只写入 `story_title` 与 `scene_id`，**不含 `word_count`**。→ v5 §3.3 已改为：`story_title` / `scene_id` 记录快照优先、缺失用故事版本元信息补齐；`word_count` **只从对应故事版本元信息读取，不从 attempt 记录读取**，必须是非负整数且排除 `bool`，缺失或非法时 `words_read` 置 `null`、`partial` 置 `true`。
3. §3.1 字段映射表保持不变（它只列了 `story_title` / `scene_id`，未错误声称记录保存了 `word_count`）。
4. 其余设计内容**通过**，无须增加验收项。
5. 授权状态 → **v4 暂不授权开工**；v5 复审通过后即可授权实现。

### 9.5 对 v5 的裁定（v6 已落实）

1. v5 的唯一必改项**已正确落实**：`word_count` 只从对应故事版本元信息读取，并明确了非负整数、排除 `bool` 的校验规则；实际服务代码中的故事公开结构也确实包含 `word_count`。
2. **需补齐的验收覆盖（不修改业务设计）**：§3.3 已规定 `word_count` 缺失或非法时 `words_read=null`、`partial=true`，但 §7 第 09 项只验证了故事版本缺失。→ v6 第 09 项已增加「`word_count` 缺失、`bool`、负数、字符串、浮点数时，故事明细 `word_count=null`、总 `words_read=null`、`partial=true`；合法的非负整数正常计入，且同一 `story_key` 重读只计一次」。
3. 第 16 项已补「`story_key` 为非字符串类型时返回 500 `records_corrupt`」，与 §3.1 的校验规则保持一致。
4. 其他内容**通过**：不新增文件、不改业务代码、不增加第 20 项，只扩展第 09、16 项。
5. 授权状态 → **v5 暂不正式授权开工**；本 v6 确认后即可做最终授权。

## 10. 修订记录

- v1（2026-12-24，固定 SHA `be2e5f3134acc6840b707f4548f8800e160c9674`）：候选设计稿。GPT 裁定「设计方向通过，v1 暂不授权实现」，指出统计口径尚未闭合（尤其无效时间戳如何参与窗口统计、报告字段如何映射现有 attempt 结构），并给出 8 条裁定 + 5 项必补验收。
- v2（固定 SHA `a890f0940a89955dff92728a3b20775c11121cc7`）：只改设计稿，未写任何实现代码——①§3.1 新增持久化字段映射表与故事版本定位规则，明确不重新判分、不重新生成结果；②§3.2 闭合时间与窗口口径（无效时间不进任何窗口统计、`undated_attempts` 不受 `days` 影响、晚于 `until` 的记录仍计入并单列 `future_attempts`）；③§3.3 补齐故事聚合边界与错题聚合规则；④§3.4 写死讲解缓存的严格校验、降级契约、键解析与 Top N 标准化口径、`ignored_keys` 暴露；⑤§4 响应结构补 `notes` / `future_attempts` / `explain.reason`；⑥§5 前端三档窗口、口径说明、缓存损坏提示、`@media print`；⑦§7 验收由 14 项扩为 19 项。GPT 终审：方向无误，但指出与 `reading_records` 现有数据契约冲突，给出 3 条必改 + 验收补充，暂不授权开工。
- v3（固定 SHA `7836c0c06d0db76c9b5ca63b5c64a2a94adfe5dd`）：只改设计稿——①§3.1 按现有 `record_fingerprint()` 契约改写故事身份字段约束，并删除 `attempt_id` 映射项；②§3.3 删除不可达的 `unkeyed_attempts` 及其相关分支；③§4 响应示例删除 `unkeyed_attempts`；④§7 第 07 项扩展、第 16 项改为验证 `story_key` 缺失时的身份回退；⑤§9 增列对 v2 的终审裁定。GPT 裁定：v3 方向通过、暂不授权实现，指出仍有两处数据契约需修正（高估 `list_attempts()` 校验能力、每日趋势未明确时区转换）。
- v4（固定 SHA `02b4685be5c6fb7ba8f44bb8e45db86dc7453ab1`）：只改设计稿——①§3.1 改为 F 自行校验 `story_id`（非空 + `STORY_ID_RE`）与 `story_version`（正整数、排除 `bool`）、`story_key` 非空时必须等于规范键、归属以存储桶为准且不使用记录内部 `child_id`，并写明不 import `reading_server`、模块内自带 `STORY_ID_RE` 并由验收断言一致性；②§3.2 增加时区归一，§3.3 的 `daily` 口径同步；③§7 第 15、16 项补验收；④§9.3 记录对 v3 的裁定。GPT 裁定：两项处方通过，只剩一处必改（`word_count` 的数据来源描述与持久化结构不符）。
- v5（固定 SHA `d117687c843da88e61ae480944726010d275313e`）：只改设计稿——§3.3 故事明细的 `word_count` 改为只从对应故事版本元信息读取、不从 attempt 记录读取，并写明非负整数且排除 `bool`、缺失或非法时 `words_read` 置 `null` 且 `partial` 置 `true`；§9.4 记录对 v4 的裁定。GPT 裁定：必改项已落实，只需补齐验收覆盖。
- v6（本次）：只改设计稿，未写任何实现代码——§7 第 09 项扩展覆盖 `word_count` 缺失 / `bool` / 负数 / 字符串 / 浮点（故事明细 `word_count=null`、总 `words_read=null`、`partial=true`）与合法非负整数正常计入且重读只计一次；第 16 项补「`story_key` 为非字符串类型 → 500 `records_corrupt`」；§9.5 记录对 v5 的裁定。
