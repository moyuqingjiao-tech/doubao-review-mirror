# 第二阶段 B1 设计稿：阅读查词与句子讲解（本地优先 + LLM 兜底）

日期：2026-12-24
阶段：第二阶段 · 第 1 步（B1）
状态：**设计稿 v3（已按 GPT 第二轮裁定补齐：句子讲解 `degraded` 契约与失败行为、第 13 项拆成两个场景），待 GPT 最后一次针对性核对；未获授权前不写代码、不创建实现文件**
上游冻结基线：D2-4 最终冻结 / D2-5 新基线，镜像 SHA `8d096e1a32645c50329fa604d9267b28dd21210e`

## 0. 授权来源

- 家长拍板：第二阶段除口语、发音纠正、ASR 外全部要做，按难度从易到难。
- GPT 裁定（总路线）：B 阅读增强 → G 个性化基础 → F 学习报告 → A 家长资料导入 → D 家长工作台 → C 听力 → E 诊断补弱 → H 小程序；A+D 合并、E+F 合并；第一阶段只授权 **B1 设计**。
- Gemini 二审（有条件通过）必须修改项：
  1. 查词链路「本地优先、LLM 兜底」，绑定 `story_id + story_version + token_idx`；
  2. E+F 合并后先聚合证据再归因（属后续阶段，本稿只在接口上预留）。
- Gemini 设计二审（有条件通过）必须修改项：
  1. 统一「本地命中」判定与降级出口（见 §3.3）；
  2. 缓存键加 `child_id`，索引越界与文本篡改直接 400/422 且失败不写缓存（见 §3.1、§5、§8）。
  另裁定：维持 B1「词 + 句解」范围，不必砍句解；翻译作为**折叠、按需**字段，不常驻占屏；三级本地顺序合理。
- GPT 设计裁定（2026-12-24）：第一轮**暂不授权开工**，要求补齐降级语义、child_id 隔离、三项 Gemini 黑盒测试、折叠翻译、文件与哈希变更清单；第二轮确认主体通过，仅剩两处契约修正（句子讲解 `degraded` 契约、第 13 项验收场景拆分），已在 v3 修正。

## 1. 范围

### 做

1. 点击单词：返回释义、词性、当前语境含义（中文）。
2. 点击句子：返回中文解释；翻译**折叠、按需展开**，不默认占屏。
3. 结果与故事版本、child_id 绑定，可缓存，失败可重试。

### 明确不做

TTS/朗读、听力、口语、ASR、家长后台、学习报告、诊断、整句翻译常驻展示、复杂缓存层、云同步、账户体系。

## 2. 文件与冻结边界

### 新增文件（3 个）

| 文件 | 说明 |
| --- | --- |
| `reading_explain.py` | 查词/句解逻辑、缓存读写、提示词与严格解析 |
| `reading_explain_cache.json` | 派生缓存，可随时删除重建；原子写、损坏不覆盖 |
| `acceptance_d2_6_b1.py` | B1 黑盒验收 |

### 修改已有文件（3 个，最小增量）

| 文件 | 允许的改动范围 |
| --- | --- |
| `reading_server.py` | **只新增 2 个 POST 路由分支**，不改既有路由与语义 |
| `frontend/app.js` | **只新增** token/句子点击与讲解面板，不改既有渲染、提交锁、历史记录 |
| `frontend/styles.css` | **只新增** 讲解面板与折叠样式 |

### 冻结不动（32 项）

`kb.py`、`training.py`、`training_config.json`、`training_meanings.json`、`reading.py`、`reading_engine.py`、`reading_records.py`、`reading_llm.py`、`reading_pending.py`、`reading_config.json`、`reading_stories.json`、`reading_progress.json`、`reading_pending_words.json`、`scene_glossary.json`、`seed_data.py`、`meanings.py`、`generate.py`、`demo.py`、`demo_step2_phase1.py`、`test_kb.py`、`frontend/index.html`、`frontend_submit_lock_test.mjs`、以及全部 `acceptance_*.py` 与 `samples_step2/*` 等原有基线文件：**哈希必须保持不变**。

### 基线记录方式

- 原 35 项冻结清单中：`reading_server.py`、`frontend/app.js`、`frontend/styles.css` 三项更新为新哈希，**其余 32 项必须与原值完全一致**。
- 3 个新增文件单独列出，**不混入旧 35 项的哈希比较**。
- 变更前后各算一次哈希，落盘到 `docs/phase2-b1/frozen_hashes.json`（新增目录，不覆盖 `docs/d2-5-4/frozen_hashes.json`）。

模型配置复用现有 `reading_llm_config.json`（同一 DeepSeek provider 与密钥环境变量），不新增 provider；B1 的超时、输出上限等参数以常量写在 `reading_explain.py`，不新增配置文件。

## 3. 查词链路（本地优先 + LLM 兜底）

### 3.1 输入与校验

输入：`{child_id?, story_id, story_version, token_idx, word}`；`child_id` 缺省为 `default`。

1. **服务端重算校验**：用 `reading.TOKEN_RE` 对已发布故事正文重新切词，取第 `token_idx` 个 token，与 `word` 归一化后逐字比对。
2. 越界、负数、文本不匹配、故事或版本不存在 → **400 / 404，且零 LLM 调用、零缓存写入**。
3. **不信前端传的任何文本**；请求体只接受白名单字段。

### 3.2 本地三级来源（顺序固定）

1. `scene_glossary` 场景专名 → 中文名，`source=glossary`；
2. KB `confirmed` 词条（按 `kb.normalize_text` + `kb._base_forms` 词形候选，**只读调用**）→ 词性，`source=kb`；
3. `training_meanings.json` 中 `verified=true` 的释义 → `source=local_dict`。

词形→原形映射必须复用 kb 的归一化与候选逻辑，避免与知识边界检查口径不一致。

### 3.3 命中判定与降级语义（必须实现）

| 情形 | 行为 |
| --- | --- |
| 本地三级命中**完整**（有词性 + 有已确认释义）且**不需要**语境含义 | **零 LLM 返回**，`degraded=false` |
| 本地命中但**词性或释义缺失** | 允许调 LLM 补全缺失字段；补全成功则正常返回 |
| **需要**语境含义（`context_meaning_zh`） | 调 LLM；成功则正常返回 |
| 需要语境含义或补全，但 **LLM 失败**（422/503/超时/非法 JSON） | **返回已有本地确认释义**，并明确标注降级：`degraded=true`、`degraded_reason`，不阻断阅读 |
| 本地**没有任何**可用确认释义，且 LLM 失败 | 返回失败状态（422 `explain_failed` / 503 `explain_unavailable`），不写缓存 |

### 3.4 LLM 严格解析

只允许字段 `{lemma, pos, meaning_zh, context_meaning_zh}`；多余字段、非法 JSON、代码围栏 → 判失败，**不写缓存**。

### 3.5 缓存

键：`w:{child_id}:{story_id}:{story_version}:{token_idx}:{word_norm}`；命中直接返回，不重复计费。原子写（临时文件 + `os.replace`），损坏文件**明确拒绝读取或写入、不覆盖原文件**。

## 4. 句子讲解链路

输入：`{child_id?, story_id, story_version, sent_idx, sentence}`；`child_id` 缺省 `default`。

1. 服务端用确定性切句规则重算句子列表，校验 `sent_idx` 在范围内且与 `sentence` 归一化后逐字相等；越界或不匹配 → **400/422，零 LLM、零缓存写入**。
2. 调用 provider，严格 JSON，只允许 `{explanation_zh, translation_zh}`；多余字段或非法 JSON → 判失败，不写缓存。
3. 缓存键 `s:{child_id}:{story_id}:{story_version}:{sent_idx}`。
4. **降级约定：句子讲解不设降级返回。** 成功响应固定带 `degraded=false`；只要 LLM 失败（超时、非法 JSON、多余字段、422/503），一律返回错误响应 `422 explain_failed` / `503 explain_unavailable`，**不返回任何半成品或拼接内容、不写缓存**，前端显示「讲解暂时失败，可以再试一次」。
   理由：句解没有可信的本地确认译文来源（词库只覆盖单词释义），任何本地兜底都会变成机器拼凑或旧版本内容，可能误导孩子；宁可不显示，也不给错内容。
5. 失败可重试；失败不影响阅读、答题、提交、历史记录。
6. `translation_zh` 在前端**默认折叠**，由孩子点击「看翻译」按需展开。

## 5. API（新增，不改既有路由）

| 方法 | 路径 | 成功返回 |
| --- | --- | --- |
| POST | `/api/reading/explain/word` | `{source, lemma, pos, meaning_zh, context_meaning_zh, degraded, degraded_reason, cached}` |
| POST | `/api/reading/explain/sentence` | `{explanation_zh, translation_zh, degraded: false, cached}`（**不设降级**：成功恒为 `degraded=false`；失败一律走错误响应，见 §4 第 4 条） |

错误码：`400 invalid_request`（越界/篡改/字段非法）、`404 story_not_found`、`422 explain_failed`、`503 explain_unavailable`。
错误响应与日志只含 `child_id/story_id/version/token_idx/sent_idx`、来源、耗时、错误码；**不含密钥、Authorization、原始模型响应**。

## 6. 前端（最小增量）

- 阅读页正文按 `reading.TOKEN_RE` 同口径拆成可点击 span（文本内容不变，仅包一层 span），句子同样包一层。
- 点击单词 → 讲解卡：词性、释义、语境含义、来源标注（「本地词库」/「AI 讲解」）；降级时显示「AI 讲解暂时不可用，先给你词库里的解释」。
- 点击句子 → 讲解卡：中文解释常显，**翻译折叠**，点「看翻译」再展开。
- 请求中显示「正在讲解…」，失败显示「讲解暂时失败，可以再试一次」并提供重试；**不阻塞答题与提交锁**。

## 7. 隐私与儿童数据边界

- 送模型的内容只有：单词 + 该句英文（均来自已发布故事正文）。**孩子姓名、照片、家长口述、PDF 原文、任何个人信息都不进 prompt**。
- 缓存键与日志脱敏，不存儿童真实姓名或设备号；`child_id` 沿用现有本地命名空间（默认 `default`）。
- 提供一键清空派生缓存（脚本或接口）；缓存损坏时明确报错、不静默重建覆盖。

## 8. 验收（可自动化，共 13 项）

设计稿原 9 项：

1. 种子词查词 **零 LLM 请求**（计数 provider 断言 0 次）。
2. 场景专名查词走 glossary，零 LLM。
3. 未命中词走 LLM：成功后写缓存；同键重复请求不再调 LLM（幂等）。
4. 故事升版后新旧版本的查词/句解互不串用；旧版本仍可读。
5. LLM 超时/报错/非法 JSON/多余字段：不改故事原文、不改冻结基线哈希、不写坏缓存、前端可重试。
6. token_idx / sent_idx 与文本不匹配、越界、故事不存在 → 400/404，且不产生缓存与日志泄漏。
7. 含中文或符号噪点的输入不会进入请求体（请求体只含白名单字段）。
8. 冻结文件哈希前后一致（3 个修改文件记录新哈希，其余 32 项不变）。
9. 回归：D2-5-2、D2-5-3、前端提交锁、D2-5-4、D2-4 离线全绿。

Gemini 新增 3 项（独立黑盒测试）：

10. **索引越界与文本篡改**：传负 `token_idx`/`sent_idx`、或改写前端词面/句面 → 400/422，**零 LLM 调用、零缓存写入**。
11. **多 child_id 缓存隔离**：同 `story_version` 下不同 `child_id` 的讲解互不串用。
12. **脏 JSON 缓存拒收**：`reading_explain_cache.json` 损坏后请求 → 明确拒绝读取或写入，**不覆盖原文件**，报错可控。

GPT 追加 1 项（含两个明确场景）：

13. **降级行为**（与 §3.3 行为表一致，拆成两个场景分别断言）：
    - **13-1 缺词性但有本地确认释义**：LLM 失败 → 返回已有本地确认释义，`degraded=true` 且带 `degraded_reason`，不写缓存。
    - **13-2 缺释义且没有其他可用的本地确认释义**：LLM 失败 → 返回规定失败状态（`422 explain_failed` / `503 explain_unavailable`），**不写缓存**、不返回半成品内容。

另：句子讲解无降级机制，验收第 5 项已覆盖其失败行为（不改原文、不写坏缓存、前端可重试）；本项额外断言句子成功响应恒带 `degraded=false`。

## 9. 开工顺序（GPT 批准）

1. 本设计稿定稿并提交新固定 SHA（当前步骤）。
2. 后端 `reading_explain.py` 与缓存实现。
3. 后端两个路由分支。
4. 先跑后端黑盒验收与缓存测试。
5. 再接前端点击交互。
6. 最后跑 13 项验收与全部冻结模块回归。

**前端不得先行**，避免后端契约未稳定就返工。

## 10. 需要 GPT 最终裁定的事项

1. 本稿是否已完整补齐：降级语义、child_id 隔离、折叠翻译、13 项验收、文件与哈希变更清单。
2. 确认两处最小增量范围（`reading_server.py` 两个 POST 分支；`frontend/app.js` + `frontend/styles.css` 点击与面板）。
3. 确认基线记录方式：3 个新增文件单列，原 35 项中 3 项更新哈希、其余 32 项不变。
4. 授权开工（GPT 已声明：内容完整即直接授权 B1 开工）。

## 11. 已知边界

- 本地释义覆盖依赖 `training_meanings.json`（304 词 verified）；未覆盖词会走 LLM，属预期。
- 讲解内容由模型生成，**不参与知识边界判定**，不影响孩子的词汇档案与阅读判分。
- 不做多用户与云同步；缓存为本地派生数据，可清空重建。
