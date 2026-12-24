# 第二阶段 A 设计稿（v4）：家长资料导入 —— 文本类资料导入与审核数据层

- 状态：v4 已按 GPT 对 v3 的裁定修订（唯一剩余阻断项：请求体字节上限与内容字符数上限的口径区分），待 GPT 复审授权（设计稿，不写实现代码）
- 冻结基线：F 已正式冻结，固定镜像 SHA `552c8187c122e49c0fedd8ceedec16fc5106b814`；私仓提交 `f20127f`
- A 基线 = F 冻结清单 43 项（38 不变 + 3 修改 + 2 新增，见 `docs/phase2-f/frozen_hashes.json`）
- 本阶段定位：GPT 裁定总路线中「F 学习报告 → **A 家长资料导入** → D 家长工作台 → C 听力 → E 诊断补弱 → H 小程序」的一环；A 与 D 合并为家长工作台，A 负责数据层与 API，D 负责界面
- 本轮范围：只做 **A1（文本类资料导入 + 审核 + 导出候选）**，不做文件上传（multipart）、不做 Excel/Word/PDF、不做 LLM 抽取、不做 OCR

## 1. 现状盘点（设计必须对齐的真实契约）

| 事实 | 出处 | 对 A 的含义 |
|---|---|---|
| 阶段1 已有家长文本词汇解析 `kb.import_word_text(text, source)`：页码/标题/整句/疑似拆词分别进 `skipped`/`needs_review`，其余走 `add_words`（强制 pending，不提供 status 参数） | `kb.py` L285–L366 | A 的解析判定必须**逐条对齐**这套规则，避免同一份资料两处判定不一致；但 A 不调用 kb（见 §9） |
| 阶段1 合法词规则是 `kb.add_words()` 内的 `re.fullmatch(r"[a-z]+", w)`：**不接受撇号词（`don't`、`teacher's`）与连字符词** | `kb.py` L227 | A 的词条正则必须是 `^[a-z]+$`（v1 误写为允许撇号，v2 已改） |
| 阶段1 `kb.import_word_text()` **没有**「通用表头识别」规则（只有 `unit\s*\d+` 与纯数字判定） | `kb.py` L330–L335 | 普通文本不得新增阶段1没有的表头识别（v2 已改）；CSV 是 A1 新增格式，可单独识别首条表头记录 |
| 阶段1 KB 状态只来自 `kb.KnowledgeBase.from_seed()`，仓库内**没有** KB 持久化数据文件；`kb.save(path)`/`kb.load(path)` 只在验收里对临时路径使用 | `kb.py` L700–L706、`acceptance_step1.py` | 「家长确认后进正式档案」目前**没有可写的持久化落点**；A1 只能产出候选导出文件，入库需另行授权（§10 问题①） |
| D2-3 pending 隔离层已冻结：`pending_id = f"{scene_id}:{word_norm}"`，`source_type` 白名单为 `story / question / option / failed_draft_story / failed_draft_question / failed_draft_option / parent_manual`，**不含** `parent_import` | `D2-3_DESIGN.md` §2.1–§2.2、`reading.py`、`reading_pending.py` | A1 不得改 `reading.py` / `reading_pending.py`，因此**不写 pending**（§10 问题②） |
| 服务端全局请求体上限 `MAX_BODY_BYTES = 64 * 1024`（**字节**，含 JSON 结构与编码/转义开销），超限返回 413 `payload_too_large` | `reading_server.py` L39、L402–L423 | A1 另有**内容字符数**上限 32,000（§6）；两者是不同口径：中文 UTF-8 约 3 字节/字符，32,000 字符可能超过 64KB，因此实际请求**可能在达到 32,000 字符前就被既有 64KB 请求体限制拒绝**。错误码区分：超 A1 字符数上限 → 413 `import_too_large`；超既有请求体字节上限 → 413 `payload_too_large` |
| child_id 解析统一走 `_parse_child_id`（`CHILD_ID_RE = ^[A-Za-z0-9_-]{1,64}$`，默认 `default`）；单孩子不做账户体系 | `reading_server.py` L268–L278、GPT 裁定 | 导入记录按 child_id 分桶，沿用同一校验 |
| F/G/B1 三份冻结记录必须保持原样，任何回归都要 try/finally 逐字节恢复；且 B1 验收会重写自己的冻结记录、G 的基线读它，回归顺序必须先 G 后 B1 | F 冻结裁定、`acceptance_d2_6_f.py` t14 | A 的回归沿用同一顺序与恢复逻辑（§12） |

## 2. 分档路线（本轮只做 A1）

| 档 | 内容 | 难度 | 本轮 |
|---|---|---|---|
| A1 | 文本类资料（粘贴文本 / `.txt` / `.csv` 内容）导入 → 草稿 → 家长逐条审核 → 导出候选 | 易 | ✅ 本轮 |
| A2 | `.xlsx` / `.docx`（stdlib `zipfile` + XML 解析，provenance 到单元格/段落） | 中 | ❌ 后续 |
| A3 | 文本 PDF（需第三方库，本机依赖情况未确认） | 中 | ❌ 后续 |
| A4 | LLM 辅助抽取词汇/语法/句型（结果一律进草稿区，禁止模型自报直接入库） | 中 | ❌ 后续 |
| A5 | 图片 / 扫描件 OCR | 高 | ❌ 后续 |

## 3. 本阶段边界

**做**：
1. 新增 `reading_import.py`：导入解析、草稿存储、审核状态机、候选导出；
2. 新增数据文件 `reading_imports.json`（空骨架入库，与既有数据骨架一致）；
3. `reading_server.py` 新增导入相关路由（唯一被修改的既有文件）；
4. 新增 `acceptance_d2_6_a.py` 验收脚本。

**不做**（越界即视为违反授权边界）：
- 不改 `kb.py`、`training.py`、`reading.py`、`reading_pending.py`、`reading_engine.py`、`reading_records.py`、`reading_profile.py`、`reading_report.py`、`reading_explain.py`、`reading_llm.py`；
- 不改前端（`frontend/app.js`、`frontend/styles.css`、`frontend/index.html`）——界面留给 D 家长工作台（§10 问题⑤）；
- 不写 KB、不写 pending、不写 `reading_stories.json` / `reading_progress.json` / `reading_profile.json` / 讲解缓存；
- 不做文件上传（multipart/form-data）、不落盘家长原文全文、不执行资料里的任何内容；
- 不调用任何模型（真实模型调用为零，模拟测试不得描述为真实模型测试）。

## 4. 数据结构（`reading_imports.json`）

顶层：`{"schema_version": 1, "children": {"<child_id>": {"imports": {"<import_id>": <import 记录>}}}}`

### 4.1 import 记录

| 字段 | 类型 | 说明 |
|---|---|---|
| `import_id` | string | `imp_` + `sha256(f"{child_id}\n{filename}\n{format}\n{content}")[:16]`；`format` 使用最终解析确定的规范值；同 (child_id, filename, format, content) 重复提交幂等 |
| `child_id` | string | 与桶一致；必须匹配 `CHILD_ID_RE` |
| `filename` | string | 展示与溯源用；剥离路径（禁止 `/`、`\`、`..`），长度 ≤ 120，禁止控制字符 |
| `format` | string | `text` / `csv`（由 `format` 参数给出，缺省按扩展名推断，无扩展名按 `text`） |
| `content_sha256` | string | 原文 SHA-256（不存原文全文） |
| `content_chars` | int | 原文字符数 |
| `line_count` | int | 原文行数 |
| `created_at` | string | ISO8601 带时区（`+08:00`） |
| `stats` | object | `{lines, word_items, needs_review_items, sentence_items, skipped_items}` |
| `items` | list | 草稿条目，按解析顺序；上限见 §6.4 |

### 4.2 item 记录

| 字段 | 类型 | 说明 |
|---|---|---|
| `item_id` | string | `f"{import_id}:{seq:04d}"`，`seq` 为解析顺序序号（从 1 起） |
| `kind` | string | `word` / `needs_review` / `sentence` / `skipped` |
| `word` | string/null | 规范化单词：`strip().lower()`，必须匹配 `^[a-z]+$`，与阶段1 `kb.add_words()` 的合法词规则一致；**仅 `kind=word` 时非 null**，其余 kind 一律 null |
| `word_raw` | string/null | 未通过合法性校验的词部分原文（`needs_review` / `skipped/invalid_word` 时保留，供家长判断）；`kind=word` 时为 null |
| `meaning` | string | 家长资料里的释义原文（可为空字符串）；不做清洗、不翻译 |
| `alt_meanings` | list | 同词多行且释义不同时追加（去重、保持出现顺序） |
| `conflict` | bool | `alt_meanings` 非空时为 true |
| `text` | string | `sentence` 草稿的整行文本；其他 kind 为 null |
| `reason` | string | `needs_review` / `skipped` 的原因码（`suspected_split_word` / `page_number` / `header` / `invalid_word` / `too_long`）；`word`/`sentence` 为空串 |
| `sources` | list | 至少 1 条：`{"line_no": int, "raw_line": string}`；`raw_line` 为原文行，**截断到 200 字符**（超出加 `…`） |
| `status` | string | `pending` / `approved` / `rejected` |
| `reviewed_at` | string/null | 审核时间；未审核为 null |
| `review_note` | string | 家长备注，默认空字符串 |

### 4.3 兼容读取

文件不存在按空骨架处理（不落盘）；存在但 `schema_version` 非 1（含 bool）、`children` 非 dict、桶或 import 结构非法、item 字段类型非法 → 抛 `ImportError(code="import_corrupt")`，**不覆盖、不清空、不静默重建**。

## 5. 解析规则（确定性、零模型、逐条对齐 `kb.import_word_text`）

1. 按行处理：`splitlines()`；先 `replace("\u3000", " ")` 再 `strip()`；空行跳过（不产生 item）。
2. 归一：全角 `，；：（）` → `,; :()`（与 kb 一致）；若一行中 `,` 与 `;` 合计 ≥ 2，按 `;` 优先拆成多段，否则按 `,` 拆；交替「英文词, 中文义」结构两两配对（同 kb 逻辑）。**拆分后的每一段都继承同一 `line_no`**，并在 `sources` 里保留整行原文。
3. 去掉 `Unit3:` / `unit 3：` 这类标题前缀（同 kb 正则）。
4. 判定顺序（同 kb）：
   - 中文词 + 括号内英文 `城堡 (castle)` → `word=castle`、`meaning=城堡`；
   - 纯数字 → `skipped` / `page_number`；
   - `unit\s*\d+` → `skipped` / `header`；
   - 无中文且空格分词 ≥ 3 → 整句：A1 判为 `sentence` 草稿（**与 kb 的 `sentence_like` skipped 不同**，见 §10 问题③）；
   - 含 `,` → 以第一个 `,` 切分；含 Tab → 以 Tab 切分；否则「英文词 + ≥2 空格 + 其余」或「英文词 + 空格 + 中文开头」；都不匹配则整行作单词、释义为空；
   - 词部分含「字母 空格 字母」→ `needs_review` / `suspected_split_word`，**不擅自补全**；词部分原文写入 `word_raw`，`word` 保持 null；
   - 词部分规范化后不匹配 `^[a-z]+$` → `skipped` / `invalid_word`；不得接受阶段1 `kb.add_words()` 会拒绝的撇号词或连字符词；词部分原文写入 `word_raw`，`word` 保持 null。
5. 不做词形还原、不做拼写纠错、不猜词性、不翻译、不跨行合并句子。
6. 普通文本不额外识别通用表头，判定保持与阶段1 `kb.import_word_text()` 一致；CSV 模式可单独识别首条表头记录并标记为 `skipped/header`。
   - CSV 表头只检查**第一条非空记录**；只有其前两列（去除首尾空白、忽略大小写）分别属于以下词汇时才认定为表头：第一列 `word` / `vocabulary` / `单词` / `词汇`；第二列 `meaning` / `definition` / `释义` / `中文`。不满足上述条件时，按普通 CSV 数据记录处理，**不猜测表头**。
7. CSV（`format=csv`）：用标准库 `csv` 解析引号与分隔符；第 1 列为词、第 2 列为释义；**第 3 列（若有）仅表示该单词的另一种释义，追加到 `alt_meanings`，并置 `conflict=true`；不接受将备注、例句或其他非释义内容放入该列。A1 暂不支持 CSV 独立备注列。** 每条 item 的 `line_no` 必须是该 CSV 记录在原文中的**起始物理行号**，跨行引号记录按起始行计。解析异常 → 400 `invalid_request`。

### 5.1 同 import 内去重

- 仅对 `kind=word` 合并：同一规范化单词多次出现 → 保留**首次** item，其余行的 `{"line_no","raw_line"}` 追加到首次 item 的 `sources`（按 `line_no` 升序去重）；`meaning` 保持首次值，不同释义追加到 `alt_meanings` 并置 `conflict=true`。
- `needs_review` / `sentence` / `skipped` **不合并**（每行一条，便于家长逐行判断）。
- 跨 import 不合并（不同资料分别审核，导出时由 §7 去重）。

## 6. 限制与拒绝规则

| 项 | 上限 | 超出行为 |
|---|---|---|
| `content` **内容字符数**（A1 自身上限） | 32,000 字符 | 413 `import_too_large` |
| 行数 | 2,000 | 413 `import_too_large` |
| 单行字符数 | 500 | 该行 → `skipped` / `too_long`（不整份拒绝） |
| item 总数 | 2,000 | 413 `import_too_large` |
| `filename` 长度 | 120 | 400 `invalid_request` |
| **HTTP 请求体字节数**（既有全局限制，含 JSON 结构与编码/转义开销） | 64KB | 413 `payload_too_large`（既有行为） |
| 编码 | 请求体为 UTF-8 JSON | 非 UTF-8 → 400 `invalid_json`（既有行为）；GBK 文本请家长转存 UTF-8 后再导入 |
| `format` | `text` / `csv` | 其他值 → 400 `unsupported_format` |
| `content` 为空/非字符串 | — | 400 `invalid_request` |

> 两个上限是**不同口径**，不要互相推导：A1 的 32,000 是**内容字符数**上限；既有 64KB 是**请求体字节数**上限，包含 JSON 结构与 UTF-8 编码/转义开销（中文约 3 字节/字符）。因此实际请求**可能在达到 32,000 字符之前**就被既有 64KB 限制拒绝，此时返回 413 `payload_too_large`；只有通过请求体限制后仍超过 A1 字符数/行数/item 上限时，才返回 413 `import_too_large`。A1 不修改全局请求体限制，也不因字符数上限而放宽它。

## 7. 审核状态机与候选导出

### 7.1 状态机

`pending → approved` ✅；`pending → rejected` ✅；`approved`/`rejected` 为**终态**（重复同状态幂等，状态与 `reviewed_at` 不变；跨终态转换一律 409 `import_state_conflict`，不写文件）。

终态不可撤销。同一 (child_id, filename, format, content) 再次导入仍命中原 import_id，不会重置审核状态。如需重新审核，家长必须以不同 filename 或不同 content 创建新的 import；原 import 的审核记录保留。不得通过重复导入重置终态。

### 7.2 导出候选（不写 KB、不写 pending）

- 入口 `export_candidates(imports_path, child_id, export_path=None)`；默认导出路径按 child_id 隔离，例如 `reading_import_candidates_{child_id}.json`，不得让不同 child 共用同一默认文件；
- 只导出 `status == "approved"` 且 `kind == "word"` 的条目；导出时**再次校验**当前状态，状态不符即剔除；
- 输出结构：
```json
{
  "schema_version": 1,
  "export_kind": "parent_import_review",
  "not_kb_written": true,
  "not_pending_written": true,
  "child_id": "default",
  "exported_at": "2026-12-24T20:00:00+08:00",
  "export_hash": "sha256(canonical(entries))",
  "entries": [
    {
      "item_id": "imp_0123456789abcdef:0001",
      "import_id": "imp_0123456789abcdef",
      "filename": "unit3.txt",
      "word": "castle",
      "meaning": "城堡",
      "alt_meanings": [],
      "conflict": false,
      "sources": [{"line_no": 12, "raw_line": "castle 城堡"}]
    }
  ]
}
```
- `export_hash` = `entries` 规范化 JSON（按 `item_id` 升序、`ensure_ascii=False`、`sort_keys=True`、`separators=(",",":")`）的 SHA-256，不含 `exported_at`；
- 跨 import 同词：**保留多条**（各自带 provenance），并在该词上置 `cross_import_duplicates: true` 便于家长发现重复；不静默合并；
- 导出幂等：重复导出内容确定（除 `exported_at`），不改任何 import 状态；原子写，失败不留半文件；
- 导出**绝不**调用 `kb.add_words` / `kb.confirm_words` / `reading_pending` 任何写接口。

## 8. HTTP API 契约

| 方法 | 路径 | 请求 | 成功响应 |
|---|---|---|---|
| POST | `/api/reading/imports` | `{child_id?, filename, content, format?}` | 201 `{ok, mode, child_id, import_id, created, stats, item_count}`；幂等命中已有 → 200 且 `created:false` |
| GET | `/api/reading/imports` | `?child_id=` | 200 `{ok, mode, child_id, imports:[{import_id, filename, format, created_at, stats, item_count}]}`（按 `created_at` 倒序） |
| GET | `/api/reading/imports/{import_id}` | `?child_id=` | 200 `{ok, mode, child_id, import: {...items...}}`；未知 → 404 `import_not_found` |
| POST | `/api/reading/imports/{import_id}/items/{item_id}/review` | `{decision: "approved"\|"rejected", note?}` | 200 `{ok, child_id, import_id, item_id, status, reviewed_at}` |
| POST | `/api/reading/imports/{import_id}/export` | `{}` | 200 `{ok, child_id, import_id, export_path, entry_count, export_hash}` |

错误码（新增）：`import_not_found`(404)、`item_not_found`(404)、`import_corrupt`(500)、`import_write_failed`(500)、`import_too_large`(413)、`unsupported_format`(400)、`import_state_conflict`(409)；沿用：`invalid_request`(400)、`invalid_json`(400)、`payload_too_large`(413)、`not_found`(404)、`internal_error`(500)。全部错误响应沿用现有 `{"ok":false,"error":{"code","message_zh"}}` 结构，并补 `ERROR_MESSAGES` 中文文案（家长可读，不含堆栈/密钥/原文全文）。

## 9. 存储、原子性、并发、幂等

1. 原子写：同目录临时文件 + `os.replace` + 写后 fsync；失败清理临时文件、目标原样保留。
2. 进程内互斥：模块级 `threading.RLock` 串行化导入/审核/导出；沿用单写入者约定，不宣称多进程并发安全。
3. 幂等：同 (child_id, filename, format, content) 重复导入、同状态重复审核、重复导出均不产生重复数据或意外状态变化。
4. GET 一律不写文件（读路径零副作用）。
5. 家长原文**不落盘**：只保存解析后的 item 与截断到 200 字符的行片段；`content_sha256` 用于幂等与核对。
6. 导入内容只当**纯文本**处理：不 eval、不解析为路径、不写入任何可执行位置。

## 10. 开放问题与 GPT 裁定结果（v2 已按裁定落定）

| # | 问题 | GPT 裁定（v1 复审） | v2 落实 |
|---|---|---|---|
| ① | 「家长确认后进正式档案」的落点 | **只导出候选**：A1 不写 KB、不写 pending；正式入库属独立数据架构决策，不在本轮顺手实现 | §3/§7.2 保持零侵入，导出文件标 `not_kb_written`/`not_pending_written` |
| ② | 是否给 pending 增加 `source_type=parent_import` | **本轮不增加**：不解冻 `reading.py`、`reading_pending.py`，待后续确定候选导入 KB/pending 的映射方式再处理 | §3 保持不改这两个文件 |
| ③ | 整句行是否保留为 `sentence` 草稿 | **保留**，但必须与词条分开：**不得进入本轮词汇候选导出，也不得自动进入阅读素材库** | §5 判为 `sentence`；§7.2 导出只含 `kind=word`；§4.2 增加 `word_raw` 字段承载未通过校验的词部分，`word` 仅 `kind=word` 非 null |
| ④ | 审核终态是否可撤销 | **不可撤销**：`approved`、`rejected` 均为终态，跨终态修改返回 409；如需重新审核，必须创建新的 import；相同 filename、format、content 的重复导入保持幂等，不重置终态 | §7.1 状态机与 A10 验收 |
| ⑤ | A 是否做前端 | **不做**：A 只负责数据层与 API，界面由 D 家长工作台统一实现 | §3 不改前端 |
| ⑥ | A2（xlsx/docx）是否本轮顺带 | **不做**：A1 先独立完成设计→实现→验收→冻结，不扩展解析依赖与文件格式 | §2 分档路线 |
| ⑦ | 两份解析实现是否接受 | **有条件接受**：A 必须保留 provenance 且不得调用 KB 写接口；可独立实现解析，但必须用对照验收防止规则漂移 | §5 判定逐条对齐 + A18 对照验收 |

### 10.1 v1 → v2 的四项必改（GPT 处方，已逐条落实）

| # | 必改 | v2 落实位置 |
|---|---|---|
| 必改一 | 词汇合法性规则与阶段1不一致（v1 允许撇号，阶段1 `kb.add_words()` 只接受 `[a-z]+`）；且 v1 给普通文本新增了阶段1没有的通用表头识别 | §1 新增两行契约事实；§4.2 `word` 正则改 `^[a-z]+$`；§5 第 4 条与第 6 条按处方改写 |
| 必改二 | 幂等 ID 未包含 `format`，同内容先 text 后 csv 会错误命中同一 import | §4.1 `import_id` 哈希纳入 `format`；§9 第 3 条与 A03 同步 |
| 必改三 | 不同孩子的候选导出共用默认路径会互相覆盖 | §7.2 入口改 `export_path=None`，默认路径按 child_id 隔离；A12/A17 增加「两 child 分别导出、文件均存在且互不覆盖」 |
| 必改四 | CSV 跨行记录的 `line_no` 定义不精确 | §5 第 7 条明确为**起始物理行号**；A02 增加跨行记录与后续记录行号断言 |

> 落地方式说明：GPT 提供的 unified diff 使用了不带行号的 `@@` hunk 头，`tools/apply_patch.ps1` 干跑结果为 `error: patch with only garbage at line 4`（EXIT=1，不可 git apply）。按「处方＝文件路径＋被改行原文＋改成什么」的方式，由豆包按其**逐条给定的替换文本**在设计稿中做精确替换，未改变任何语义；差异仅在两处表格行的上下文被 GPT 重排（表格行首 `|` 与列间距），豆包按同一语义映射到本文件实际行。本轮**未**自行扩大或删改任何裁定内容。

## 11. 验收清单（黑盒，≥16 项）

| 编号 | 场景 | 必须满足 |
|---|---|---|
| A01 | 纯文本词表导入 | 201；items 含 word/meaning/sources；`line_no` 与原文一致；`content_sha256` 正确；不写 KB/pending/stories/progress/profile |
| A02 | CSV 导入（含引号与逗号） | 正确切分；`format=csv`；表头行 → `skipped/header`；引号跨物理行的记录及后续记录 `line_no` 均为正确的起始物理行号；**另含一个无表头 CSV 样例，确认第一条真实数据不会被误判为表头** |
| A03 | 同 (child, filename, format, content) 重复导入 | 同 format 幂等：`created:false`、同 `import_id`、items 不翻倍；相同 child/filename/content 但 format 不同时不得错误命中同一 import |
| A04 | 同 import 内同词多行 | 合并为一条；`sources` 多条且按行号升序；释义不同 → `alt_meanings` + `conflict:true` |
| A05 | 疑似拆词 / 页码 / 标题 / 非法词 | 分别落 `needs_review/suspected_split_word`、`skipped/page_number`、`skipped/header`、`skipped/invalid_word`；普通文本分类与阶段1一致；撇号词、连字符词按阶段1规则拒绝；不擅自补全 |
| A06 | 整句行 | `sentence` 草稿，`text` 为整行，`word` 为 null |
| A07 | 超限（字符数 / 行数 / 单行 / item 数） | 413 `import_too_large`（单行超长仅该行 `skipped/too_long`）；不写文件；**另断言请求体超过既有 64KB 字节上限时返回 413 `payload_too_large`（与 `import_too_large` 区分）** |
| A08 | 非法请求（缺字段、类型错、format 未知、filename 含路径或控制字符） | 400；不写文件 |
| A09 | 审核 pending→approved / pending→rejected | 状态与 `reviewed_at` 落盘；重复同状态幂等 |
| A10 | 终态跨状态转换 | 409 `import_state_conflict`；文件字节不变 |
| A11 | 未知 import / item | 404 `import_not_found` / `item_not_found` |
| A12 | 导出候选 | 只含 approved+word；`export_hash` 与 entries 一致；`not_kb_written`/`not_pending_written` 为 true；重复导出内容确定；不同 child 默认导出文件互不覆盖 |
| A13 | 撤销后重导（先 approved 后改判不可 → 用两个 import 覆盖） | 导出不包含未 approved 的条目；跨 import 同词保留两条并标 `cross_import_duplicates` |
| A14 | GET 不写文件 | 导入前后数据文件快照字节一致 |
| A15 | 数据文件损坏 | 500 `import_corrupt`；原文件字节不变；不静默重建 |
| A16 | 写入异常 | 临时文件清理、目标原样、无半写入 |
| A17 | 双 child 隔离 | A 孩子的 import、审核与导出不影响 B；两个 child 分别导出后文件均存在且内容独立；`child_id` 非法 → 400 |
| A18 | 与 kb 判定对照 | 同一输入下 A 的 word/needs_review/skipped 分类与 `kb.import_word_text` 一致（除 §10③ 的 sentence 差异外） |
| A19 | 零模型调用 | 全程无 LLM 调用（fake/live 均不触发 provider） |
| A20 | 冻结哈希与全回归 | A 基线 43 项中 42 项不变、1 项（`reading_server.py`）修改；新增项哈希落盘 `docs/phase2-a/frozen_hashes.json`；F/G/B1 冻结记录逐字节恢复；回归顺序先 G 后 B1 |

## 12. 冻结哈希、回归与送审要求

- A 基线 = F 冻结 43 项；A 修改 `reading_server.py`（唯一），新增 `reading_import.py`、`acceptance_d2_6_a.py`、`reading_imports.json`（骨架）；
- 回归沿用 F 的做法：`try/finally` 逐字节恢复 `docs/phase2-b1/frozen_hashes.json` 与 `docs/phase2-g/frozen_hashes.json`，并断言字节一致；回归顺序**先 G 后 B1**；
- 全量回归：B1 13/13、G 15/15、F 19/19、D2-5-2 18/18、D2-5-3 15/15、提交锁 3/3、D2-4 离线 PASS（LIVE SKIPPED）、D2-5-4 8/8；
- 送审材料：固定 40 位 SHA、验收报告、冻结哈希清单、变更文件列表；未复审通过前不冻结 A。

## 13. 实施步骤与回滚边界

| 步骤 | 内容 | 验收条件 | 回滚边界 |
|---|---|---|---|
| S1 | `reading_import.py` 解析 + 存储 + 原子写；`reading_imports.json` 骨架 | A01–A08、A14–A17 通过；既有回归全绿 | 回退新文件即可，不触碰任何既有数据 |
| S2 | 审核状态机 + 导出候选 | A09–A13 通过 | 回退代码；已写 import 数据可保留作诊断 |
| S3 | `reading_server.py` 路由 + 错误码文案 | 全部 API 契约项通过 | 回退 `reading_server.py` 到 F 冻结哈希 |
| S4 | 全量验收 + 冻结哈希 + 送 GPT 复审 | A01–A20 全绿 + 回归全绿 | 回退新提交；F/G/B1 记录不受影响 |

## 14. 修订记录

- v1（2026-12-24）：首版。范围限定 A1；提出 7 个待裁定问题；明确零侵入（不写 KB、不写 pending、不改前端）。
- v2（2026-12-24）：按 GPT 对 v1 的裁定修订。落实四项必改（词条正则改 `^[a-z]+$` 并去掉普通文本通用表头识别、幂等 ID 纳入 `format`、导出默认路径按 child_id 隔离、CSV `line_no` 明确为起始物理行号）；七项开放问题按裁定落定（①只导出候选 ②不加 `parent_import` ③保留 `sentence` 但不入候选导出 ④终态不可撤销 ⑤不做前端 ⑥不做 A2 ⑦两份解析实现有条件接受＋对照验收）；新增 `word_raw` 字段承载未通过校验的词部分，`word` 仅 `kind=word` 非 null；`reason` 去掉不再使用的 `sentence_like`。GPT 的 unified diff 因 `@@` 无行号无法 `git apply`（干跑 EXIT=1），已按其逐条给定的替换文本精确落地，语义未改（详见 §10.1 说明）。
- v3（2026-12-24）：按 GPT 对 v2 的裁定修订，只改本设计稿，验收仍为 20 项、仅扩展 A02。落实三项必改：①§7.1 与 §10④ 闭合「终态不可撤销 vs 幂等导入」的矛盾——同 (child_id, filename, format, content) 再次导入仍命中原 `import_id` 且**不重置审核状态**，重新审核必须以不同 filename 或不同 content 创建新 import，原 import 审核记录保留；②§5.7 明确 CSV 第 3 列语义——仅表示另一种释义，追加 `alt_meanings` 并置 `conflict=true`，不接受备注/例句等非释义内容，A1 不支持 CSV 独立备注列；③§5.6 补充 CSV 表头识别规则——只检查第一条非空记录，且前两列须分别属于 `word/vocabulary/单词/词汇` 与 `meaning/definition/释义/中文`（去首尾空白、忽略大小写），否则按普通数据记录处理、不猜测表头；A02 增加无表头 CSV 样例断言。GPT 同时确认接受 `word_raw`、删除 `sentence_like`、A18 阶段1对照、20 项验收数量与 43 项基线（42 不变、仅改 `reading_server.py`）。
- v4（2026-12-24）：按 GPT 对 v3 的裁定只修一处（唯一剩余阻断项）——区分两个上限口径：§1 的 `MAX_BODY_BYTES` 行与 §6 限制表均明确「A1 内容字符数上限 32,000」与「既有 HTTP 请求体字节上限 64KB（含 JSON 结构与 UTF-8 编码/转义开销，中文约 3 字节/字符）」是不同口径，实际请求可能在达到 32,000 字符前就被 64KB 拒绝；错误码区分：超 A1 字符数/行数/item 上限 → 413 `import_too_large`，超既有请求体字节上限 → 413 `payload_too_large`；A1 不修改全局请求体限制、也不因字符数上限放宽它；A07 补充 `payload_too_large` 断言（仍为 20 项，不新增编号）。其余授权边界维持 v3 原样。
