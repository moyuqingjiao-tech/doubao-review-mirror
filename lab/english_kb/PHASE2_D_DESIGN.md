# 第二阶段 D 设计稿（v2）：家长工作台 —— 资料导入、逐条审核与候选导出界面

- 状态：**v2，已按 GPT 对 v1 的裁定落实两项必改**（审核二次确认、导出范围表述），待 GPT 复审授权（尚未授权实现）
- 日期：2026-12-24
- 前置：A1 家长资料导入已由 GPT 正式冻结，固定镜像 SHA `d2c5d7c7312bffd7a81832aa2a04697549a75ef5`
- 本阶段定位：GPT 裁定总路线「B1 阅读增强 → G 个性化基础 → F 学习报告 → A 家长资料导入 → **D 家长工作台** → C 听力训练 → E 诊断与补弱 → H 微信小程序」中的 D；A 负责数据层与 API（已冻结），**D 只做界面层，零后端改动**

---

## 1. 现状盘点（设计必须对齐的真实契约）

### 1.1 A1 已冻结的 API（D 只能调用，不得修改）

| 方法 | 路径 | 请求 | 成功响应 |
|---|---|---|---|
| POST | `/api/reading/imports` | `{child_id?, filename, content, format?}` | 201 `{ok, mode, child_id, import_id, created, stats, item_count}`；幂等命中已有 → 200 且 `created:false` |
| GET | `/api/reading/imports` | `?child_id=` | 200 `{ok, mode, child_id, imports:[{import_id, filename, format, created_at, stats, item_count}]}`（按 `created_at` 倒序） |
| GET | `/api/reading/imports/{import_id}` | `?child_id=` | 200 `{ok, mode, child_id, import:{…items…}}`；未知 → 404 `import_not_found` |
| POST | `/api/reading/imports/{import_id}/items/{item_id}/review` | `{decision:"approved"\|"rejected", note?}` | 200 `{ok, mode, child_id, import_id, item_id, status, reviewed_at}` |
| POST | `/api/reading/imports/{import_id}/export` | `{}` | 200 `{ok, mode, child_id, import_id, export_path, entry_count, export_hash}` |

- `child_id` 缺省为 `default`；review 与 export 的 `child_id` 走 `?child_id=` 查询参数（body 传不同值 → 400）。
- item 字段：`item_id`、`kind`（`word`/`needs_review`/`sentence`/`skipped`）、`word`（仅 `kind=word` 非 null，正则 `^[a-z]+$`）、`word_raw`、`meaning`、`alt_meanings`、`conflict`、`text`、`reason`（`suspected_split_word`/`page_number`/`header`/`invalid_word`/`too_long`）、`sources:[{line_no, raw_line≤200字符}]`、`status`（`pending`/`approved`/`rejected`）、`reviewed_at`、`review_note`。
- 错误码：`import_not_found`(404)、`item_not_found`(404)、`import_corrupt`(500)、`import_write_failed`(500)、`import_too_large`(413)、`unsupported_format`(400)、`import_state_conflict`(409)；沿用 `invalid_request`(400)、`invalid_json`(400)、`payload_too_large`(413)、`not_found`(404)、`internal_error`(500)。错误体统一 `{"ok":false,"error":{"code","message_zh"}}`。
- 上限：内容字符数 32,000（413 `import_too_large`）、行数 2,000、item 数 2,000、单行 500（仅该行 `skipped/too_long`）、`filename` ≤120；**HTTP 请求体字节数 64KB（既有，413 `payload_too_large`）与字符数上限是两个不同口径**，中文约 3 字节/字符，实际请求可能在达到 32,000 字符前就被 64KB 拒绝。
- 审核终态不可撤销；重复导入命中原 `import_id` 且不重置审核状态；导出只产生候选文件，**不写 KB、不写 pending**。

### 1.2 前端现状（`frontend/app.js` / `frontend/styles.css` / `frontend/index.html`）

- 单页整块重绘：`app.innerHTML = …`；`state.view` ∈ {`home`,`read`,`result`,`report`}。
- 点击委托：`app.addEventListener("click", …)` + `data-action`；`change` 事件单独委托（现仅用于答题）。
- 统一请求封装 `apiFetch(path, options)`：非 2xx 或 `ok===false` 时抛 `Error`，带 `code` / `status` / `message_zh`；网络异常统一文案。
- 所有服务端文本一律经 `escapeHtml`；不插入服务端返回的任意 HTML/SVG（G 的头像/伙伴用前端内置白名单模板）。
- 入口：首页 `renderHome()` 内 `.report-entry` 放「家长报告」按钮（`data-action="open-report"`）。
- **前端目前没有 child 概念**：所有 API 调用都不带 `child_id`（服务端默认 `default`）。
- 无外部资源（无 CDN/字体/图标库）；样式按阶段加前缀（F 用 `.report-*`，G 用 `.profile-*`）。
- 验收范式：F 的 `FRONTEND_REPORT_SCRIPT` 在 Node `vm` 里 stub `document.getElementById` / `fetch` / `window.crypto` / `AbortSignal`，`vm.runInContext(code)` 后直接调用 `openReport()` 等函数，断言 `app.innerHTML` 与 `lastRequest`；内置浏览器冒烟可用，但新标签页 viewport 可能为 0（元素点击报 `actor_kElementOffscreen`、截图 `snapshot_failed`），需改用页面内 `click()` + DOM 读回取证。

---

## 2. 本轮范围（D1）

D1 = 家长工作台界面：**导入资料 → 导入列表 → 逐条审核 → 候选导出**，并在工作台内提供「家长报告」入口。

## 3. 边界（不得做）

- 不改任何后端文件：`reading_server.py`、`reading_import.py`、`reading_imports.json`、`acceptance_d2_6_a.py`、`docs/phase2-a/*` 全部不动；
- 不改 `kb.py`、`training.py`、`reading*.py`、`frontend/index.html`；
- 不写 KB / pending / stories / progress / profile / 讲解缓存；不调用任何模型；
- 不做 multipart 上传、不解析 xlsx/docx/PDF、不做 OCR（A2–A5 未授权）；
- 不做删除导入、不做批量审核、不做 child 切换、不做家长门禁/密码、不做打印；
- 不引入外部资源；不使用 radio（沿用 F 的「页面 0 个 radio」断言，改用 button / select）；
- 不擅自新增后端接口或字段；如需新能力必须回到设计稿重新裁定。

---

## 4. 视图与交互

### 4.1 入口

首页新增 `.parent-entry` 按钮「家长工作台」（`data-action="open-parent"`），与「家长报告」并列；`openParent()` 置 `state.view = "parent"` 并加载导入列表。`brandHome` 与「返回小书房」照旧复位到 `home`。

### 4.2 工作台视图（`renderParent()`，根节点带 `data-parent-view`）

顶部：标题「家长工作台」+「家长报告」按钮 +「返回小书房」按钮。
三个区块用 button 切换（`data-action="parent-tab"`，不用 radio）：`导入资料` / `我的导入` / `审核`。

### 4.3 导入资料

- 字段：资料名 `filename`（默认 `notes.txt`，`maxlength=120`）、格式 `format`（`select`：自动 / 文本 / CSV）、内容 `content`（`textarea`）。
- 实时计数：字符数、行数（按 `\n` 切分的近似口径，注明以服务端为准）；超过 32,000 字符或 2,000 行时前端先提示并禁用提交（服务端仍是最终裁判）。
- 「从文件读取」（可选）：`<input type="file" accept=".txt,.csv">` + `FileReader` 只读文本填入 textarea，文件名填入 `filename`；**不上传文件**；非 UTF-8 或读取失败时提示「请另存为 UTF-8 后再导入」。
- 提交：`POST /imports`，body `{filename, content, format?}`（不传 `child_id`，走服务端默认 `default`）。
- 成功：`created:true` → 「已导入 N 条草稿」+ 统计（词 / 待确认 / 句子 / 跳过）；`created:false` → 「这份资料已经导入过，没有重复创建」。
- 失败：显示 `message_zh`，**不清空已输入内容**，可重试；413 区分提示——`import_too_large` → 「内容太大，请分批导入」；`payload_too_large` → 「请求体超过 64KB（中文约 3 字节/字符），请减少内容或分批导入」。

### 4.4 我的导入（列表）

- `GET /imports` → 每行：资料名、格式、导入时间（到分钟）、统计（词 / 待确认 / 句子 / 跳过）、条数、「去审核」按钮（`data-action="parent-open-import"` + `data-import-id`）。
- 空态文案；读取失败显示错误与「重新读取」按钮。

### 4.5 审核

- `GET /imports/{import_id}` → 顶部摘要（资料名 / 格式 / 导入时间 / 统计）。
- 筛选按钮组（button + active 态）：全部 / 待审核 / 已通过 / 已拒绝，以及按类型：词 / 待确认 / 句子 / 跳过。
- 每条 item 卡片：`kind` 标签；`word` 或 `word_raw`；`meaning`；`alt_meanings` 逐条列出；`conflict` 标记「释义不一致」；`text`（句子原文）；`reason` 中文说明（疑似被拆开的词 / 页码 / 标题 / 非法词 / 单行超长）；`sources`（第 N 行 + 原文片段，全部 `escapeHtml`）。
- 操作：`pending` 显示「通过」「拒绝」两个 button 与可选备注输入框（`review_note`，默认空）。点击「通过」或「拒绝」后，必须先显示二次确认（明确显示将执行的决定，并说明审核终态不可撤销）；家长确认后才调用 review API，取消则不发请求。终态显示状态徽标 + `reviewed_at`，按钮禁用，不提供撤销。
- 提交：仅在二次确认通过后才发 `POST /imports/{import_id}/items/{item_id}/review`，body `{decision, note?}`；成功后就地更新该条状态与 `reviewed_at` 并重绘；409 → 提示「这条已经审核过，不能再改判」并重新拉取详情；404 → 提示并回到列表。
- 固定说明文案：审核终态不可撤销；如需重新审核，请用不同资料名或不同内容重新导入。

### 4.6 导出候选

- 「导出候选」按钮：调用当前 import 对应的 `POST /imports/{import_id}/export`，body `{}`。注意：该 API 的实际导出范围是当前 `child_id` 下**全部 import** 中已审核通过的 word 条目，**不是仅导出当前 import**。界面按钮与说明必须明确标注「导出该孩子全部已通过词条」。响应显示 `entry_count`、`export_hash`（完整值，可复制）、`export_path`（完整路径，纯文本可复制，不伪装成浏览器下载链接）。导出路径按 A1 既定规则按 child 隔离。
- 固定提示：「只生成候选文件，没有写入词库，也没有进入待审核队列」。
- `entry_count` 为 0 时提示「还没有通过审核的词条」。

### 4.7 错误与空态

- 统一使用 `apiFetch` 抛出的 `message_zh`；网络异常沿用现有文案；每个区块提供「重新读取」。
- 详情 404 / 500 `import_corrupt` → 明确提示并可返回列表。

---

## 5. 状态与数据流

- 新增 `state.parent = { tab, imports, listLoading, listError, importId, detail, detailLoading, detailError, filter, submittingItemId, exportResult, form:{filename, format, content, error, submitting} }`。
- 进入工作台与切换 tab 只发 GET（读路径零副作用）；只有导入 / 审核 / 导出才 POST。
- 所有服务端文本一律 `escapeHtml`；不把服务端返回的 HTML/SVG 插入 DOM；不使用 `innerHTML` 拼接未转义内容。
- 审核/导出进行中禁用对应按钮，避免重复提交（服务端本身幂等，前端仍做防抖）。

---

## 6. 文件范围

| 文件 | 动作 |
|---|---|
| `frontend/app.js` | 修改（新增 `state.parent`、`openParent` / `renderParent` 等函数与事件分支） |
| `frontend/styles.css` | 修改（仅在末尾追加 `.parent-*` 样式） |
| `acceptance_d2_6_d.py` | 新增 |
| 其余全部文件 | **不动**（含 `reading_server.py`、`reading_import.py`、`reading_imports.json`、`frontend/index.html`、`docs/phase2-a/*`） |

---

## 7. 验收清单（D01–D16，黑盒 + Node vm）

| 编号 | 验收点 |
|---|---|
| D01 | 首页出现「家长工作台」入口；点击进入 `data-parent-view`；「返回小书房」与 `brandHome` 复位到首页 |
| D02 | 导入表单：字符数/行数实时计数；超 32,000 字符或 2,000 行时提示并禁用提交；提交体为 `{filename, content, format?}` 且**不带** `child_id` |
| D03 | 导入成功区分 `created:true` 与 `created:false` 两种文案，并展示统计与条数 |
| D04 | 导入失败：`import_too_large` 与 `payload_too_large` 文案区分；错误可见、可重试、**不清空已输入内容** |
| D05 | 列表渲染（`GET /imports`）：字段齐全、空态、读取失败可重试；进入列表只发 GET |
| D06 | 审核视图渲染（`GET /imports/{id}`）：四类 `kind`、`word`/`word_raw`、`meaning`、`alt_meanings`、`conflict`、`text`、`reason`、`sources`（行号+片段）全部展示 |
| D07 | 审核按钮：`pending` 显示「通过」「拒绝」；点击后先出现二次确认，**取消不发请求**，确认后才调用 review，且 body 为 `{decision, note?}`；`approved`/`rejected` 终态禁用并显示状态与 `reviewed_at` |
| D08 | 审核冲突 409 → 提示「已审核过，不能再改判」并重新拉取详情；404 → 提示并回到列表 |
| D09 | 筛选按钮（全部/待审核/已通过/已拒绝 + 四类 kind）切换后列表内容正确；页面 **0 个 radio** |
| D10 | 导出：调用 export（body `{}`），明确提示导出范围为**当前 child 的全部 import** 中已通过审核的 word 条目；展示 `entry_count`、`export_hash`、可复制的 `export_path` 与「未写入词库/待审核队列」提示；0 条时提示无通过词条；`export_path` 以纯文本展示，不渲染为链接或下载/打开按钮（对应 §4.6） |
| D11 | XSS：服务端返回的 `filename`/`word`/`word_raw`/`meaning`/`alt_meanings`/`text`/`raw_line` 含 `<img onerror>`、`<script>` 时不作为标签插入（转义可见） |
| D12 | 读路径零副作用：进入工作台、切换 tab、筛选、打开详情均不发 POST |
| D13 | 无外部资源（app.js / styles.css 不含 cdn/unpkg/jsdelivr/googleapis）；新增样式仅 `.parent-*` 前缀 |
| D14 | 错误文案不泄露原文全文：失败响应只显示 `message_zh`，不回显 `content` |
| D15 | 前端不出现任何写库措辞：不出现「已加入词库」「已进入待审核」等与 A1 冻结边界冲突的文案（只允许「候选文件」「未写入词库」） |
| D16 | 冻结哈希 + 全回归（见 §8） |

## 8. 冻结哈希、回归与送审

- D 基线 = A 冻结记录 `docs/phase2-a/frozen_hashes.json`（46 项 = 42 不变 + 1 修改 + 3 新增）。
- D 允许修改：`frontend/app.js`、`frontend/styles.css`（2 项）；新增：`acceptance_d2_6_d.py`（1 项）；**其余 44 项必须与 A 记录完全一致**。
- 新记录写入 `docs/phase2-d/frozen_hashes.json`。
- 回归（必须全绿）：A 20/20、B1 13/13、G 15/15、F 19/19、D2-5-2 18/18、D2-5-3 15/15、提交锁 3/3、D2-4 离线 PASS / LIVE SKIPPED、D2-5-4 8/8；**顺序先 G 后 B1**；A / F / G / B1 四份冻结记录用 try/finally 逐字节恢复并在结束时断言字节一致（每个套件跑完立即恢复，避免后跑套件读到被改写的基线）。
- 送审材料：40 位固定 SHA、D01–D16 逐项验收报告、全部回归报告、`docs/phase2-d/frozen_hashes.json`、实际变更文件列表、冻结记录恢复核对结果、真实浏览器冒烟证据（若做）。
- 真实模型调用为零；模拟/桩测试只能证明模拟路径通过，不得描述为真实模型测试。

---

## 9. 开放问题与 GPT 裁定结果（v2 已按裁定落定）

| 编号 | 问题 | 豆包建议 | GPT 裁定（v1 审查） |
|---|---|---|---|
| ① | 是否需要家长门禁（防孩子误入审核界面）？ | 本轮**不做**门禁，首页直接入口；门禁留后续阶段 | **同意不做**（本轮不引入账户/密码/权限）；但审核不可逆，必须增加操作确认，首页入口不得当作安全边界（已落 §4.5 / D07） |
| ② | 前端是否需要 child 切换？ | 本轮**固定 default**（不传 `child_id`）；多 child 界面留后续（会牵动 generate/answers/profile/report 全部调用） | **同意不做** |
| ③ | 是否做批量审核（全选通过/拒绝）？ | 本轮**只做逐条 + 筛选**；A1 无批量接口，批量会引出并发与部分失败语义 | **同意不做** |
| ④ | 是否允许「从 .txt/.csv 文件读取文本」（FileReader 只读，不上传）？ | 建议**允许**（纯前端读取，仍走 JSON body，不违反 A1 边界） | **同意** |
| ⑤ | 是否在 UI 暴露 `review_note` 备注输入？ | 建议**暴露**（单条可选，默认空） | **同意** |
| ⑥ | 导出结果是否显示 `export_path`（本地绝对路径）？ | 建议**显示**（本地工具，且便于家长找到候选文件） | **有条件同意**：显示完整路径，但只提供可复制的纯文本路径，不做虚假的下载或打开按钮（已落 §4.6 / D10） |
| ⑦ | D01–D16 共 16 项是否够？是否把真实浏览器冒烟列为必需项？ | 16 项建议保留；浏览器冒烟建议**尽力而为**，不作为冻结阻断项 | **同意保留 16 项编号**，补充两项覆盖：不可逆审核确认（D07）与导出范围（D10）必须进入验收；浏览器冒烟尽力而为，不作为冻结阻断项 |
| ⑧ | 「家长报告」入口是否也放进工作台？ | 建议**放进工作台**（复用 `openReport`），首页入口保留 | **同意**（不重复开发报告功能） |

---

## 10. 风险与回滚

- 改动集中在新增 `state.parent` 与新视图分支；若回归失败，回滚 = 还原 `frontend/app.js` 与 `frontend/styles.css` 两个文件，后端与 A1 数据完全不受影响。
- 零后端改动意味着零数据风险；导入 / 审核 / 导出的正确性由已冻结的 A1 验收保证，D 只负责呈现与调用。

## 11. 修订记录

- v1（2026-12-24）：初稿，送 GPT 裁定。GPT 裁定「方向通过、暂不授权实现」，两项必改：①审核终态不可逆，必须加二次确认（取消不发请求）；②导出实际按 child 汇总全部 import，界面表述不得让人误以为只导出当前 import。
- v2（2026-12-24）：按 v1 裁定落实两项必改——§4.5 与 D07 加入审核二次确认（取消不发请求），§4.6 与 D10 明确「导出该孩子全部已通过词条」并要求 `export_path` 为纯文本可复制（不伪装下载链接）；§9 记录八项裁定结果。未扩大文件范围、未改后端、未新增验收编号（仍 D01–D16）、未写任何实现代码。
