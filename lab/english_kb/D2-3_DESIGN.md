# D2-3 设计冻结稿：阅读生成后的数据归档与待审核词汇隔离层

- 状态：待审阅（设计稿，不写实现代码）
- 冻结基线：D2-1 已冻结（固定提交 `5044cf88`）；D2-2 已冻结（固定提交 `461ae98b23cd4f528044ae8be3bae28ac5627609`）
- 私有主仓基线：`353516c`
- 本阶段边界：只做 pending 词汇数据管理、家长审核状态、显式 KB 导出数据、失败生成记录持久化检查与补强。

## 1. 当前 D2-1、D2-2 数据结构盘点

### 1.1 已有

| 文件/模块 | 已实现 | 说明 |
|---|---|---|
| `reading.py` | `READING_FILE_SKELETONS`、`validate_story_structure`、`validate_pending_word_record`、白名单与属格处理 | pending 目前只有字段：`word`、`scene_id`、`source_sentence`、`status`、`first_seen_at`；状态为 `pending/approved_for_story/approved_for_kb/rejected` |
| `reading_stories.json` | D2-2 发布成功故事 | 结构 `{schema_version:1, stories:{}}`，键为 `story_id#v{version}`；版本递增，不原地覆盖 |
| `reading_pending_words.json` | D2-1 仅建空骨架 | 结构 `{schema_version:1, words:{}}`；尚无正式读写逻辑 |
| `failed_attempts.jsonl` | D2-2 三轮失败后直接追加 JSON 行 | 含 `type=failed_generation`、`scene_id`、`story_id`、`attempt_count`、`failure_reasons`、`attempts`、`created_at` |
| `reading_engine.py` | FakeLLM + Schema/边界/evidence 校验；成功发布，失败写诊断 | 已冻结；D2-3 不重写 D2-2 状态机，只做必要衔接 |

### 1.2 缺失（D2-3 要补）

1. pending 正式读写、来源追踪、去重规则；
2. 四种审核状态的受控转换与非法转换拒绝；
3. `approved_for_kb` 的显式导出协议（导出不等于 KB confirmed）；
4. `failed_attempts.jsonl` 的原子追加、异常处理与损坏处理；
5. pending 与 D2-2 失败诊断/成功故事的衔接入口；
6. 对应的至少 16 项黑盒验收测试。

## 2. pending 词汇的来源、去重、来源追踪与生命周期

### 2.1 记录字段（建议冻结）

`reading_pending_words.json` 顶层维持 `{"schema_version": 1, "words": {pending_id: record}}`。

| 字段 | 类型 | 说明 |
|---|---|---|
| `pending_id` | string | 稳定唯一 ID，格式 `{scene_id}:{word_norm}`；因此同一词在不同 scene 分开，不合并语境 |
| `word` | string | 规范化原形：`strip().lower()`，必须匹配 `[a-z]+(?:'[a-z]+)?`；不得为空 |
| `scene_id` | string | 发现该词的故事场景 |
| `sources` | list | 来源记录列表，至少 1 条；每条含 `story_id`、`story_version`（未发布草稿为 `null`）、`source_type`、`source_sentence`、`seen_at` |
| `story_id` | string/null | 首次来源的故事 ID（便于读取） |
| `story_version` | int/null | 首次来源的故事版本（便于读取；未发布为 null） |
| `source_sentence` | string | 首次来源的原句（必须非空） |
| `source_type` | string | 允许：`story`、`question`、`option`、`failed_draft_story`、`failed_draft_question`、`failed_draft_option`、`parent_manual`；不允许 `llm_new_words` 之类的模型自报值 |
| `status` | string | `pending` / `approved_for_story` / `approved_for_kb` / `rejected` |
| `first_seen_at` | string | ISO8601 首次发现时间 |
| `updated_at` | string | ISO8601 最近写入/状态变更时间 |
| `review_note` | string | 家长审核备注，默认空字符串 |

顶层兼容读取：若旧记录缺少 `sources`、`pending_id`、`updated_at`、`review_note`，读到即报 `ReadingDataError`（当前仓库 pending 为空骨架，不需要迁移；不静默篡改旧数据）。

### 2.2 来源规则（数据来源可信性）

1. **只接受程序校验结果或明确家长操作**：
   - 程序校验结果入口 `collect_from_validation(scene_id, story_id, story_version, source_type, text, unknown_words)`：`unknown_words` 必须来自 `reading.check_with_whitelist()` 的 `unknown_words` 列表；程序用 `find_sentence(text, word)` 生成 `source_sentence`，并要求该句非空、包含该词（大小写不敏感），否则拒绝写入。
   - 失败草稿入口 `collect_from_failed_record(failure_record)`：**遍历 `failure_record["attempts"][*]["errors"][*]`（`errors` 位于每轮 `attempts[]` 内，不是失败记录顶层字段）**，接受以下程序产生的未知词错误类型：
     - `unknown_words` → 来源类型 `failed_draft_story`
     - `question_boundary` → 来源类型 `failed_draft_question`
     - `option_boundary` → 来源类型 `failed_draft_option`
     - `answer_option_boundary` → 来源类型 `failed_draft_option`（D2-2 对正确答案选项的未知词单独使用此 kind，必须覆盖）
     - 只收集 `unknown_words[]` 中同时具备有效 `word` 与 `sentence` 证据的记录；**纯语法错误（`grammar_flags`）、结构错误（`structure`）、词数错误（`word_count`）、Schema 错误（`schema`）不得当作新词收集**。
     - `source_sentence` 必须能在对应错误记录的原始 `text` 字段中找到，并且包含该 `word`（大小写不敏感）；若任一项不满足，拒绝收集并抛 `ReadingDataError`，**不得猜测原句、不得只凭单词拼造句子**。
     - 同一词在多轮重写中出现时，按既定来源去重规则保留不同来源证据（`story_id`、`story_version`、`source_type`、`source_sentence` 四元组不同则保留）。
     - 未发布故事 `story_version=null`。
   - 家长显式操作入口 `add_parent_word(...)`：必须显式给出 `scene_id`、`word`、`source_sentence`，`source_type="parent_manual"`；不接受来自 LLM 的 `new_words` 字段。
2. **拒绝模型自报**：D2-2 的严格 Schema 不放宽；D2-3 不把 LLM 返回的 `new_words`、`approved_words`、`whitelist` 等字段写入 pending。`new_words` 只能由程序白名单生成，不能作为 pending 来源。
3. **成功故事与 pending 的关系**：成功发布的故事已全部通过边界检查，不含超纲词，所以成功发布本身不自动新增 pending；D2-3 在 `ReadingEngine.generate_story()` 增加**可选** `pending_store` 参数：三轮失败并写完失败日志后，若传入 `pending_store`，由它从失败诊断中收集程序发现的超纲词；默认 `None` 保持 D2-2 原行为（D2-2 回归不变）。

### 2.3 去重与来源追踪规则

- **去重键**：`pending_id = f"{scene_id}:{word_norm}"`。同一 scene 同一词只保留一条 pending 记录，不同 scene 即使同词也是两条记录（不错误合并不同语境，满足 T04）。
- **同词同 scene 再次出现**：不新建记录；把新来源追加到 `sources`，不改变原 `status`（尤其 `rejected` 不因再次出现而自动变回 `pending`）。
- **来源去重键**：`(story_id, story_version, source_type, source_sentence)`；四元组相同则幂等不重复追加；不同 story_id 或不同 story_version 或不同原句都保留为独立来源（满足 T02/T03，不丢来源）。
- **首次字段**：`first_seen_at`、`story_id`、`story_version`、`source_sentence`、`source_type` 保持首次值；`updated_at` 在新增来源或状态/备注变更时更新；完全重复的幂等写入不改变 `updated_at`。
- **单词规范化**：先校验 `word` 类型为字符串并 `strip().lower()`，按正则 `[a-z]+(?:'[a-z]+)?` 校验通过后才允许生成 `pending_id`（不能先拼 ID 再校验）；拒绝空串、数字、中文、含空格短语，避免把整句误当词条。

### 2.4 生命周期

`未记录 → pending（首次发现）→ approved_for_story（本篇批准）→ approved_for_kb（导出批准）→ rejected（拒绝或撤销导出许可）`。

- 禁止 `pending → approved_for_kb` 跳级直通：必须先经 `approved_for_story` 故事级确认，再升级到 `approved_for_kb`。
- `approved_for_kb` 撤销时转入 `rejected`（沿用 D2-1 冻结的四状态，不新增 `revoked` 状态），之后再次导出将其从当前导出快照剔除。
- `rejected` 为终态（同 scene 再出现只追加来源，状态不变）。

## 3. 四种审核状态合法转换表与异常处理

| 当前状态 \ 目标状态 | `pending` | `approved_for_story` | `approved_for_kb` | `rejected` |
|---|---:|---:|---:|---:|
| `pending` | 幂等（不改） | ✅ 本篇批准 | ❌ 禁止跳级 | ✅ 拒绝 |
| `approved_for_story` | ❌ 非法 | 幂等（不改） | ✅ 升级导出批准 | ✅ 撤销/拒绝 |
| `approved_for_kb` | ❌ 非法 | ❌ 非法（不允许降级） | 幂等（不改） | ✅ 撤销导出许可 |
| `rejected` | ❌ 非法（终态） | ❌ 非法 | ❌ 非法 | 幂等（不改） |

规则：
1. 只提供受控 API：`review_word(pending_id, target_status, note=None, now=None)`；不接受任意 `status` 直接赋值。
2. 非法转换（含旧状态 `approved`、`confirmed`、空值、未知状态，以及 `pending → approved_for_kb` 跳级、`approved_for_kb → approved_for_story` 降级、`rejected` 转出）抛 `PendingWordStateError` / `ReadingDataError`，**不写文件、不改状态**。
3. 同状态重复审核为幂等成功：状态、`updated_at` 均不变；可选 `note` 仅在非空且与当前不同的时候更新。
4. `approved_for_kb` 的撤销只能转 `rejected`（沿用 D2-1 四状态，不新增 `revoked`）；撤销后未来导出不再包含该条，再次调用导出会重写当前导出快照并剔除该条。**已经生成的历史导出文件不会自动删除**，需由家长再次导出或手动处理。
5. `approved_for_story` **不进入导出**；`approved_for_kb` 也不等于 KB `confirmed`，只是导出许可。
6. “本篇使用许可”与“KB 导出许可”由两个独立状态值表达，必须先 `approved_for_story` 才能升级 `approved_for_kb`；不得新增 `confirmed` 等绕过状态。

## 4. `approved_for_kb` 显式导出协议（不直接修改 KB）

- 入口：`export_kb_candidates(pending_path, export_path=reading_kb_export.json)`；只读 `reading_pending_words.json`，筛选 `status == "approved_for_kb"`。
- 输出文件 `reading_kb_export.json`（独立导出文件，不放入 KB）结构：
```json
{
  "schema_version": 1,
  "export_kind": "pending_kb_review",
  "not_kb_confirmed": true,
  "exported_at": "2026-12-24T12:00:00+08:00",
  "export_hash": "sha256(canonical(entries))",
  "entries": [
    {
      "pending_id": "taoyuan_oath:emperor",
      "word": "emperor",
      "scene_id": "taoyuan_oath",
      "source_sentence": "...",
      "source_pending_status": "approved_for_kb",
      "sources": []
    }
  ]
}
```
- 每条导出条目标注 `source_pending_status: "approved_for_kb"`，且导出时再次校验该条当前确为 `approved_for_kb`；若期间被撤销/改为其他状态则剔除。
- `export_hash` 为 `entries` 规范化 JSON（按 `pending_id` 升序、`ensure_ascii=False`、`sort_keys=True`）的 SHA-256，用于校对导出内容的一致性与防篡改，不包含 `exported_at`。
- 可选非阻断字段 `kb_fingerprint`：调用方传入只读 KB 指纹时写入导出文件便于人工核对；本阶段不强制实现。
- 条目按 `pending_id` 升序排列；只包含批准 KB 导出的词，不包含 `pending/approved_for_story/rejected`。
- **只产数据**：导出函数绝不调用 `kb.add_words()`、`kb.confirm_word()` 等 KB 修改接口，绝不改 `reading_pending_words.json` 的状态，也不写阶段1任何文件。导出文件明确标记 `not_kb_confirmed: true`，下一步必须由家长在原有 KB 审核入口逐条确认。
- **重复执行导出幂等**：重复导出不新增重复词条、不改变任何 pending 状态；`entries` 集合与每条内容保持确定性；除 `exported_at` 外内容相同。导出文件自身采用原子写，写失败不留半文件。

## 5. `failed_attempts.jsonl` 数据结构、追加、异常恢复与损坏处理

### 5.1 记录结构

保留 D2-2 现有字段，D2-3 补充或规范：
- `type`: `"failed_generation"`
- `failure_id`: 唯一字符串（如 `f"{story_id}:{scene_id}:{created_at}:{uuid4().hex[:8]}"`），用于重复执行/恢复识别
- `scene_id`, `story_id`, `attempt_count`, `failure_reasons`, `attempts`（每轮 `attempt`、`ok`、`errors`、`story_check`、`question_checks`、`raw_response_preview`）
- `created_at`

D2-3 的读取器兼容 D2-2 旧行（无 `failure_id` 也可读取）；新写入行必须带 `failure_id`。

### 5.2 写入与异常恢复

1. **只追加，不整文件重写**：在进程内锁保护下，追加前先逐行校验现有日志（合法 JSON、顶层对象、含 `type/attempts`）；校验通过后用 `open("a", encoding="utf-8")` 写入**单条记录 + 换行**并 flush/fsync，不重写历史内容，避免日志变大后放大崩溃窗口或改坏历史记录。
2. **损坏行处理**：若现有文件存在损坏行（非 JSON、顶层非对象、缺少 `type/attempts`），读取或追加前抛 `ReadingDataError`（带行号），**不静默丢弃、不覆盖清空、不整文件重写**；原文件保持原样。可提供显式只读隔离/复制工具将原文件复制到 `failed_attempts.corrupt.jsonl` 供排查，但绝不自动覆盖或擦除原文件。
3. **追加异常**：若写入或 fsync 失败，可能留下尾部半行；必须向上抛出错误，不谎报成功；下一次读取/追加检测到损坏行时明确报错，由家长/开发者处理，不静默修复或截断。
4. 重复执行同一失败生成：每次新失败事件生成新 `failure_id` 并追加；读取端可按 `failure_id` 去重展示，不把旧日志误当新失败重复处理。

### 5.3 与故事发布的关系

- 三轮失败：只写 `failed_attempts.jsonl`，绝不写 `reading_stories.json`。
- 成功发布：写版本键 `story_id#v{n}`；后续 pending 操作不得修改 `reading_stories.json`，也不得覆盖已发布版本。

## 6. 文件原子性、幂等性与并发边界

1. **原子写**：`reading_pending_words.json`、`reading_kb_export.json` 统一采用同目录临时文件 + `os.replace` + 写后 fsync；失败清理临时文件、目标原样保留。`failed_attempts.jsonl` 按第 5 节采用**只追加单行**，不做整文件重写。
2. **加载校验**：任何写操作前先完整解析并校验 schema；文件不存在按空骨架初始化；文件损坏一律抛 `ReadingDataError`，不静默重建/清空（T10）。
3. **进程内互斥**：`PendingWordStore` 内部使用 `threading.RLock` 串行化同一实例的读写/审核/导出；防止同进程多线程交错造成丢更新。
4. **跨进程边界**：D2-3 采用单写入者约定（与 D2-2 单进程状态机一致）；不宣称已验证多进程并发安全。后续如需多进程，应引入文件锁并另行验收；文件级原子替换至少保证不会读到半写入 JSON。
5. **幂等**：同来源收集重复执行、同状态重复审核、重复调用导出均不产生重复数据或意外状态变化。

## 7. 需要新增或修改的文件清单与职责

| 文件 | 类型 | 职责 |
|---|---|---|
| `reading.py` | 修改（仅 pending 相关） | 扩展 pending 记录字段定义（`sources`、`pending_id`、`updated_at`、`review_note` 等）；保持 story 结构校验和白名单不变 |
| `reading_pending.py` | 新增 | `PendingWordStore`：加载/校验/原子保存、来源收集与去重、`review_word` 状态机、`export_kb_candidates`、`failed_attempts.jsonl` 原子追加/读取与损坏检测 |
| `reading_engine.py` | 修改（最小） | 保留 D2-2 校验状态机不变；失败日志改为经 `reading_pending` 原子追加（兼容原记录）；`generate_story(..., pending_store=None)` 可选在三轮失败后调用程序诊断收集 pending，成功发布路径不写 pending |
| `reading_pending_words.json` | 使用现有骨架 | 正式 pending 数据；不覆盖已有内容 |
| `reading_kb_export.json` | 新增导出文件 | 家长显式导出的待审核 KB 数据，标记 `not_kb_confirmed` |
| `failed_attempts.jsonl` | 现有诊断文件 | 原子追加、带 `failure_id`，损坏明确报错 |
| `acceptance_d2_3.py` | 新增验收脚本 | 至少 16 项黑盒验收测试，独立临时目录实跑 |

**不修改**：`kb.py`、`training.py`、阶段1的 `progress.json`、`practice_log.jsonl`、`training_config.json`、`training_meanings.json`；不接真实 LLM、不做阅读记录/作答/查词/句解释/TTS/前端。

## 8. 至少 16 项黑盒验收测试

| 编号 | 场景 | 必须满足的结果 |
|---|---|---|
| T01 | 新词首次进入 pending | 创建记录，字段完整（`pending_id`、`word`、`scene_id`、`sources`、`status=pending`、时间等） |
| T02 | 同一词同 scene 重复出现 | 不新建重复 pending；同来源幂等；新来源追加到 `sources` |
| T03 | 同词来自不同故事版本 | 同一记录 `sources` 保留多个版本来源，不丢失 |
| T04 | 不同 scene 出现同一词 | 生成两条不同 `pending_id` 记录，不合并语境 |
| T05 | 批准本篇使用 | `pending → approved_for_story`，不进入 KB、不进入 KB 导出 |
| T06 | 批准 KB 导出 | 必须先 `pending → approved_for_story → approved_for_kb`；直接 `pending → approved_for_kb` 被拒；只生成导出数据，不改 KB |
| T07 | 拒绝词汇 | `pending → rejected`；rejected 终态，同词再次出现仍保持 rejected，只追加来源 |
| T08 | 非法状态转换 | 如 `rejected → approved_for_kb`、`approved_for_kb → approved_for_story`、`approved_for_story → pending`、`pending → approved_for_kb` 跳级全部拒绝且不写文件 |
| T09 | 旧状态 `approved` | 拒绝写入或校验失败，不兼容误接收 |
| T10 | pending 文件损坏 | 明确抛 `ReadingDataError`，不静默覆盖或清空 |
| T11 | 写入过程中异常 | 临时文件/替换失败时原文件字节不变、无半写入文件、无数据丢失 |
| T12 | 重复执行导出/撤销后重导 | 不重复制造词条、不改变 pending 状态、导出条目确定且唯一；`approved_for_kb → rejected` 后再次导出不再含该条并更新 `export_hash` |
| T13 | 三轮生成失败 | 失败日志保留、正式故事库不出现该故事；传入 pending_store 时只记录程序发现的超纲词及来源；覆盖 `attempts[].errors[]` 内 `unknown_words` / `question_boundary` / `option_boundary` / `answer_option_boundary` 四种 kind（正确答案选项映射 `failed_draft_option`），纯语法/结构/词数错误不收集，原句不在原始 text 或缺少 word/sentence 时拒绝收集 |
| T14 | 成功发布故事 | 发布版本与 `reading_stories.json` 不被 pending 操作覆盖/改写 |
| T15 | 阶段1隔离 | `kb.py/training.py` 哈希、阶段1数据文件哈希均不变（或不存在仍不创建） |
| T16 | 重启后读取 | 新实例重新加载后故事、pending、导出与失败日志状态一致 |
| T17 | 导出字段与哈希校验 | 导出条目含 `source_pending_status=approved_for_kb`、`export_hash` 与 entries 一致；非 `approved_for_kb` 词绝不进导出；损坏 `failed_attempts.jsonl` 原文件不被改写且明确报错 |

## 9. 实施步骤、每一步验收条件与回滚边界

| 步骤 | 内容 | 验收条件 | 回滚边界 |
|---|---|---|---|
| S1 | 扩展 `reading.py` pending 字段/校验；新建 `reading_pending.py` 基础加载/原子保存 | 原有 D2-1/D2-2 全绿；pending 读写与损坏拒绝单测通过 | 回退到基线 `353516c`（不迁移/删除任何已有故事或失败日志） |
| S2 | 实现来源收集、去重、状态转换 `review_word` | T01–T09、T11、T14 通过；非法状态不落盘 | 仅回退 D2-3 代码；已写 pending 可保留在独立文件，不触碰阶段1 |
| S3 | 实现 `export_kb_candidates`、`failed_attempts` 只追加/损坏检测、`ReadingEngine` 可选 pending 衔接 | T06、T10、T12、T13、T15、T16、T17 通过；D2-2 原有 14 项全部保持通过 | 回退代码；导出文件为独立文件，可保留作诊断，不影响 KB |
| S4 | 跑全量回归与黑盒验收；发布固定 SHA 送 GPT 复审 | D2-3 ≥16/16；D2-2 14/14、D2-1 17/17、阶段2阶段1 19/19、阶段1 12/12、KB 30 OK | 回退新提交即可；阶段1与已冻结 D2-1/D2-2 代码不受影响 |

## 10. 对冻结版 kb.py、training.py 及阶段1数据的零修改保证

- 本设计所有 pending 状态与导出数据都只写入阅读模块独立文件；不导入/不调用 `kb.add_words`、`kb.confirm_word` 或任何阶段1写接口。
- `reading_engine.py` 的成功发布路径只写 `reading_stories.json`；失败路径只写 `failed_attempts.jsonl`（及可选 `reading_pending_words.json`）；不创建/不修改 `progress.json`、`practice_log.jsonl`、`training_config.json`。
- 验收 T15 用运行前后 SHA-256 对比验证：`kb.py`、`training.py` 及阶段1数据文件零变化。