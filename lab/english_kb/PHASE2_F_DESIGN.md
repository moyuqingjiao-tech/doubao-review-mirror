# 第二阶段 F：学习报告（家长可读的学习小结）设计稿 v1

提出：豆包。日期：2026-12-24。
上游：第二阶段总路线由 GPT 裁定为 B 阅读增强 → G 个性化基础 → **F 学习报告** → A 家长资料导入 → D 家长工作台 → C 听力 → E 诊断补弱 → H 小程序。B1 冻结于 `36e2e89490b29626348a11e9b0b938812028f1f9`；G 冻结于 `ac07b7e4c7cc60cf8302bb4dc56c71485e2c4eb7`。

## 1. 目标与边界

**目标**：家长打开一个页面就能看清孩子这段时间读了什么、读得怎么样、卡在哪——全部由本机已有数据**确定性派生**，零模型调用、零外部资源、零新增写入。

**明确不做**（避免 scope 膨胀）：
- 任何模型调用；任何生成式评语、个性化建议、鼓励话术（生成式建议属 E 阶段）
- 诊断归因与补弱推荐（E）；家长资料导入（A）；家长工作台的多页/权限/多孩子管理（D）
- 导出 PDF / Excel / 分享链接 / 邮件或消息推送
- **阅读时长统计**：现有 attempt 没有 duration 字段；不新增提交字段、不改 D2-5-2 已冻结的提交契约（列为已知缺口）
- 跨孩子对比、排名、目标设定
- **任何写操作**：报告是纯读派生，`GET` 绝不落盘

**依赖与不动项**：只读复用 `reading_records.ReadingRecordStore.list_attempts`、`reading_profile` 的星星与 profile 视图、`reading_stories.json` 故事元信息、`reading_explain_cache.json` 讲解缓存（只读解析，**不调用 explainer、不触发任何模型**）。不改 `kb.py`、`reading.py`、`reading_engine.py`、`reading_llm.py`、`reading_records.py`、`reading_explain.py`、`reading_profile.py`、`reading_pending.py`。

## 2. 文件边界

| 类型 | 文件 | 说明 |
| --- | --- | --- |
| 新增 | `reading_report.py` | 报告派生：数据读取与严格校验、窗口过滤、聚合、错题与查词统计、错误码 |
| 新增 | `acceptance_d2_6_f.py` | F 的验收脚本 |
| 修改 | `reading_server.py` | 新增 `GET /api/reading/report` 一个路由 + 错误码 + 辅助方法 |
| 修改 | `frontend/app.js` | 首页「家长报告」入口 + 报告视图（概览 / 趋势 / 故事明细 / 错题 / 查词） |
| 修改 | `frontend/styles.css` | **只追加**规则（报告视图 + `@media print`） |

**基线**：以 G 冻结状态为基线，共 **41 项**受控文件 = 原 35 项不变 + G 修改 3 项（取 G 新哈希）+ G 新增 3 项。F 只允许改上表 3 项、新增 2 项，**其余 38 项哈希不得变**；G 的冻结记录 `docs/phase2-g/frozen_hashes.json` 保持原样不覆盖，F 另存 `docs/phase2-f/frozen_hashes.json`。

## 3. 数据来源与派生口径（全部只读）

| 来源 | 用途 | 读取方式 |
| --- | --- | --- |
| `reading_progress.json` | 阅读次数、得分、错题、时间 | `ReadingRecordStore.list_attempts(child_id)`（已按 `submitted_at` 倒序） |
| `reading_stories.json` | 故事标题、场景、词数、题干 | 现有 `_read_stories`；只按 `record.story_key` 取对应版本 |
| `reading_profile` | 星星、头像 / 主题 / 伙伴 | `build_view()`，与首页**同源** |
| `reading_explain_cache.json` | 查词数、句子讲解数、常查词 | 只读解析 `entries` 键：`w:<child_id>:<story_id>:<version>:<idx>:<word>`、`s:<child_id>:<story_id>:<version>:<idx>`；**只统计属于请求 `child_id` 的键** |

**口径定义（逐条写死，避免歧义）**：
- 阅读次数 = 窗口内 attempts 条数。
- 答对 / 总题数 = `Σscore` / `Σtotal`；`total` 缺失或非法（与 G 一致：必须非负整数、排除 `bool`）→ 500 `records_corrupt`，不静默。
- 正确率 = `Σscore / Σtotal`；`Σtotal = 0` 时为 `null`（不写 0%，不猜）。
- 读过的故事数 = 窗口内**去重 `story_key`** 数。
- 累计阅读词数 = 窗口内**去重 `story_key`** 的 `word_count` 之和（同一故事重读不重复累加）；任一故事元信息缺失 → 该项为 `null` 且响应标记 `partial: true`。
- 星星 = 累计值，**不受窗口影响**（与首页口径一致），响应中明确标注。
- 最近一次阅读 = 窗口内 `submitted_at` 最大值；无记录为 `null`。
- 错题 = 窗口内 `results` 中 `is_correct = false` 的条目，按 `(story_key, question_id)` 聚合：错了几次、该题共答了几次、题干文本（来自故事元信息；缺失则 `question_text: null`）。
- 查词 = 该 child 的 `w:` 缓存条目数（键本身去重）与按 `word` 聚合的常查词 Top N（默认 5，上限 20）；句子讲解 = `s:` 条目数。**缓存无时间戳 → 只能给累计值，不进窗口、不进趋势**，响应与前端都要如实标注。
- 每日趋势 = 按 `submitted_at` 的日期部分聚合 `{date, attempts, correct, total}`；`submitted_at` 由 `_now_iso()` 产出、固定 `+08:00` 偏移。**无法解析或无时区偏移的记录不进趋势**，计入 `undated_attempts`，绝不猜日期。

## 4. API 契约

`GET /api/reading/report?child_id=default&days=30`

- `days` 可选：整数 1..365；缺省 = 全部（`window.days: null`）。非法（0、负数、非整数、超范围、布尔、字符串、重复参数）→ 400 `invalid_request`。
- 窗口：以服务器当前时间（`+08:00`）为基准，`submitted_at >= now - days 天`；缺省不设下界。响应回显 `window: {days, since, until}`，`since` 为 `null` 表示全部。
- 未知但合法的 `child_id` → 返回**空报告**（各项 0 / `null`），不 404、**不创建任何文件**；响应 `child_id` 保持请求值。
- `GET` 只读：不创建、不修改 `reading_progress.json` / `reading_profile.json` / `reading_explain_cache.json` / `reading_stories.json` 任何字节。
- 错误：400 `invalid_request`；500 `records_corrupt`；500 `explain_cache_corrupt`（或按 §9 裁定降级）；500 `internal_error`（故事文件损坏）。
- 响应示例（结构示意）：

```json
{
  "ok": true,
  "child_id": "default",
  "window": {"days": 30, "since": "2026-11-24T19:00:00+08:00", "until": "2026-12-24T19:00:00+08:00"},
  "profile": {"avatar_id": "scholar_1", "theme_id": "paper", "companion_id": "owl", "stars": 12, "star_rule": "每答对 1 题得 1 颗星"},
  "overview": {
    "attempts": 9, "correct": 21, "total": 27, "accuracy": 0.7778,
    "stories_read": 4, "words_read": 512, "partial": false,
    "last_submitted_at": "2026-12-24T18:40:00+08:00",
    "undated_attempts": 0
  },
  "daily": [{"date": "2026-12-24", "attempts": 2, "correct": 5, "total": 6}],
  "stories": [{"story_key": "s1#v1", "story_title": "…", "scene_id": "…", "attempts": 3, "best_score": 3, "total": 3, "last_score": 2, "first_submitted_at": "…", "last_submitted_at": "…", "word_count": 128}],
  "wrong_questions": [{"story_key": "s1#v1", "question_id": "q2", "question_text": "…", "wrong_count": 2, "answered_count": 3}],
  "explain": {"available": true, "note": "累计值，缓存无时间信息", "word_lookups": 14, "sentence_explains": 5, "top_words": [{"word": "orchard", "count": 3}]}
}
```

- 隐私：响应只含 `child_id`、内置枚举 id、计数、时间戳、本地已有的故事标题与题干；**不含文件路径、密钥、姓名**；不送模型。

## 5. 前端

- 首页新增「家长报告」入口按钮，打开报告视图（同一 SPA，**不新增页面文件、不新增外部资源**）。
- 报告视图：概览卡（阅读次数 / 正确率 / 故事数 / 词数 / ⭐ 星星 / 最近阅读）+ 每日趋势（**纯 CSS 柱状，零图表库**）+ 故事明细表 + 错题清单 + 查词与讲解统计（明确标注「累计，无时间信息」）。
- 窗口切换：全部 / 近 7 天 / 近 30 天 三个按钮（**不得新增 `<input type="radio">`**）。
- 打印：追加 `@media print` 规则（隐藏入口与按钮、白底黑字），家长可直接打印当前报告；不做导出文件。
- 失败显示错误并可重试；报告加载**不阻塞**首页、阅读、答题与提交锁。
- 硬约束（沿用 B1/G 经验）：加载期不得访问 `app`/`modeBadge`/`brandHome` 之外的 DOM id；`frontend_submit_lock_test.mjs` 必须仍 3/3；不新增任何外部资源请求。

## 6. 隐私

- 报告不新增任何持久化数据；不写日志文件；响应与日志脱敏，不含路径与密钥。

## 7. 验收（拟定 14 项）

| # | 验收项 |
| --- | --- |
| 01 | 空数据：全新 data_dir → 200，各项 0 / `null`，`undated_attempts` 为 0，且不创建任何文件 |
| 02 | 聚合口径：构造固定 attempts（含同一故事重读）→ 次数 / 正确率 / 故事数 / **去重词数** 与手算一致 |
| 03 | 窗口过滤：`days=7` 只含近 7 天、缺省全含、恰好等于 `since` 的记录计入 |
| 04 | 非法 `days`（0 / 负 / 非整数 / 超范围 / 布尔 / 字符串）→ 400，且不写文件 |
| 05 | 双 child 隔离：A 的报告不含 B 的任何记录、错题、查词、星星 |
| 06 | 未知但合法 `child_id` → 空报告，不 404、不建文件，响应 `child_id` 为请求值 |
| 07 | 记录损坏 / `score`·`total` 非法（缺失、布尔、负数、字符串、浮点）→ 500 `records_corrupt`，不静默计分 |
| 08 | 讲解缓存损坏 → 按 §9 裁定行为（整份 500 或 `explain.available=false` 降级），其余段与所有文件不受影响 |
| 09 | 故事版本缺失（`story_key` 不在 stories）→ 仍 200，词数 / 题干降级为 `null` 且 `partial: true`，不崩 |
| 10 | `submitted_at` 无法解析或无时区 → 不进趋势、计入 `undated_attempts` |
| 11 | 写边界：调用前后 data_dir 内全部文件字节不变 |
| 12 | 星星与 `GET /api/reading/profile` 的 `stars` 完全一致（同源、跨窗口不变） |
| 13 | 前端：报告视图渲染（Node vm 脚本断言关键结构与文本）+ 窗口切换 + 错误路径；无 radio；提交锁仍 3/3；无外部请求 |
| 14 | 冻结哈希 + 回归：38 项不变、3 项记新哈希、2 项新增（落盘 `docs/phase2-f/frozen_hashes.json`）；回归 D2-5-2、D2-5-3、提交锁、D2-5-4、D2-4 离线、**B1 13 项**、**G 15 项** |

## 8. 开工顺序（后端先行）

1. `reading_report.py` + 单元级自测（口径与边界）
2. `reading_server.py` 一个 GET 路由
3. 后端黑盒验收（01–12）
4. 前端（入口 / 报告视图 / 打印样式）
5. 14 项验收 + 全部回归 → 提交新固定 SHA 送审

## 9. 需 GPT 裁定的问题

1. **讲解缓存损坏**：整份报告 500 `explain_cache_corrupt`，还是 `explain` 段降级为 `{"available": false, "reason": "explain_cache_corrupt"}`、其余段正常？我倾向**降级**——报告是家长高频查看页，缓存损坏不应挡住阅读统计；但这与项目「损坏即报错、不静默」的原则有张力，需要你定。
2. **讲解缓存读取方式**：`reading_report.py` 自行只读解析并做同等严格校验（**不改 B1 冻结文件**），还是给 `ExplainCache` 增加只读方法（需改 B1 文件、重新授权）？我倾向前者。
3. **窗口参数**：`days`（1..365，缺省全部）是否合适？是否改为 `7d / 30d / all` 三档枚举，避免任意整数带来的边界负担？
4. **错题清单归属**：F 只做事实展示（错几次 / 共几次 / 题干），不做归因与推荐——是否同意把「归因与补弱」整体留给 E？
5. **规则标签**：是否允许 3 个中性的确定性标签（如「近 7 天未阅读」「正确率低于 60%」「查词集中在 3 个词」）？我倾向只做事实标签、不做评价性措辞；也可以完全不做。
6. **验收项数**：14 项是否够？是否需要补「1000 条 attempts 的性能上限」或「并发 GET 报告」项？
7. **打印样式**：是否纳入 F，还是留到 D 家长工作台？
