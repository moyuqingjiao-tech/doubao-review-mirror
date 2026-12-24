# 第二阶段 B1 设计稿：阅读查词与句子讲解（本地优先 + LLM 兜底）

日期：2026-12-24
阶段：第二阶段 · 第 1 步（B1）
状态：**设计稿，待 Gemini 二审与 GPT 裁定；未获授权前不写代码**
上游冻结基线：D2-4 最终冻结 / D2-5 新基线，镜像 SHA `8d096e1a32645c50329fa604d9267b28dd21210e`

## 0. 授权来源

- 家长拍板：第二阶段除口语、发音纠正、ASR 外全部要做，按难度从易到难。
- GPT 裁定（总路线）：顺序为 B 阅读增强 → G 个性化基础 → F 学习报告 → A 家长资料导入 → D 家长工作台 → C 听力 → E 诊断补弱 → H 小程序；A+D 合并、E+F 合并；第一阶段只授权 **B1 设计**，不授权直接写代码。
- Gemini 二审（有条件通过）必须修改项：
  1. 查词链路改「本地优先、LLM 兜底」，并绑定 `story_id + story_version + token_idx`；
  2. E+F 合并后先聚合证据再归因（属后续阶段，本稿只在接口上预留）。
  Gemini 另建议：第一阶段宜更小，先做点击查词与最小句解，暂缓整句翻译常驻展示。

## 1. 范围

### 做

1. 点击单词：返回释义、词性、当前语境含义（中文）。
2. 点击句子：返回中文解释与翻译。
3. 结果与故事版本绑定、可缓存、失败可重试。

### 明确不做

TTS/朗读、听力、口语、ASR、家长后台、学习报告、诊断、整句翻译常驻展示、复杂缓存层、云同步、账户体系。

## 2. 文件与冻结边界

| 文件 | 动作 | 说明 |
| --- | --- | --- |
| `reading_explain.py` | **新增** | 查词/句解逻辑、缓存读写、提示词与严格解析 |
| `reading_explain_cache.json` | **新增** | 派生缓存，可随时删除重建；原子写、损坏不覆盖 |
| `acceptance_d2_6_b1.py` | **新增** | B1 黑盒验收 |
| `reading_server.py` | **最小增量（需批准）** | 只新增 2 个 POST 路由分支，不改既有分支与语义 |
| `frontend/app.js`、`frontend/styles.css` | **最小增量（需批准）** | 只新增 token/句子点击与讲解面板，不改既有渲染、提交锁、历史记录 |
| `kb.py`、`training.py`、`training_meanings.json`、`reading.py`、`reading_engine.py`、`reading_records.py`、`reading_llm.py`、`reading_stories.json`、`reading_progress.json` | **不动** | 冻结基线 |

模型配置复用现有 `reading_llm_config.json`（同一个 DeepSeek provider 与密钥环境变量），不新增 provider；超时、输出上限等 B1 参数以常量写在 `reading_explain.py`，不新增配置文件。

## 3. 查词链路（本地优先 + LLM 兜底）

输入：`{story_id, story_version, token_idx, word}`

1. **服务端重算校验**：用 `reading.TOKEN_RE` 对已发布故事正文重新切词，取第 `token_idx` 个 token，与 `word` 归一化后比对；不一致、越界、故事/版本不存在 → 400/404。**不信前端传的任何文本**。
2. **本地命中（零 LLM 请求）**：
   - 场景专名：`scene_glossary` 命中 → 返回中文名，`source=glossary`；
   - 词库：按 `kb.normalize_text` + `kb._base_forms` 的词形候选（**只读调用**，不改 kb）命中 `confirmed` 词条 → 返回词性，`source=kb`；
   - 释义：`training_meanings.json` 中 `verified=true` 的释义 → `source=local_dict`。
   - 命中即返回，`llm_calls=0`。
3. **LLM 兜底**：本地未命中，或需要「当前语境含义」时，调用现有 provider。严格 JSON，仅允许字段
   `{lemma, pos, meaning_zh, context_meaning_zh}`；多余字段、非法 JSON、代码围栏 → 判失败，不写缓存。
4. **缓存**：键 `w:{story_id}:{story_version}:{token_idx}:{word_norm}`；命中缓存直接返回，不重复计费。
5. 词形→原形映射必须复用 kb 的归一化与候选逻辑，避免与知识边界检查口径不一致。

## 4. 句子讲解链路

输入：`{story_id, story_version, sent_idx, sentence}`

1. 服务端用确定性切句规则重算句子列表，校验 `sent_idx` 范围内且与 `sentence` 归一化后逐字相等；不一致 → 400。
2. 调用 provider，严格 JSON，仅允许 `{explanation_zh, translation_zh}`。
3. 缓存键 `s:{story_id}:{story_version}:{sent_idx}`。
4. 失败可重试；失败不影响阅读、答题、提交、历史记录。

## 5. API（新增，不改既有路由）

| 方法 | 路径 | 成功返回 |
| --- | --- | --- |
| POST | `/api/reading/explain/word` | `{source, lemma, pos, meaning_zh, context_meaning_zh, cached}` |
| POST | `/api/reading/explain/sentence` | `{explanation_zh, translation_zh, cached}` |

错误码：`400 invalid_request`、`404 story_not_found`、`422 explain_failed`、`503 explain_unavailable`。
错误响应与日志只含 `story_id/version/token_idx/sent_idx`、来源、耗时、错误码；**不含密钥、Authorization、原始模型响应**。

## 6. 前端（最小增量）

- 阅读页正文按 `reading.TOKEN_RE` 同口径拆成可点击 span（文本内容不变，仅包一层 span），句子同样包一层。
- 点击单词 → 讲解卡：词性、释义、语境含义、来源标注（「本地词库」/「AI 讲解」）。
- 点击句子 → 讲解卡：中文解释、翻译。
- 请求中显示「正在讲解…」，失败显示「讲解暂时失败，可以再试一次」并提供重试；**不阻塞答题与提交锁**。

## 7. 隐私与儿童数据边界

- 送模型的内容只有：单词 + 该句英文（均来自已发布故事正文）。**孩子姓名、照片、家长口述、PDF 原文、任何个人信息都不进 prompt**。
- 缓存键与日志脱敏，不存儿童真实姓名或设备号；沿用现有本地 `child_id` 命名空间。
- 提供一键清空派生缓存（脚本或接口），缓存损坏时明确报错、不静默重建覆盖。

## 8. 验收（可自动化）

1. 种子词查词 **零 LLM 请求**（用计数 provider 断言 0 次）。
2. 场景专名查词走 glossary，零 LLM。
3. 未命中词走 LLM：成功后写缓存；同键重复请求不再调 LLM（幂等）。
4. 故事升版后新旧版本的查词/句解互不串用；旧版本仍可读。
5. LLM 超时/报错/非法 JSON/多余字段：不改故事原文、不改冻结基线哈希、不写坏缓存、前端可重试。
6. token_idx / sent_idx 与文本不匹配、越界、故事不存在 → 400/404，且不产生缓存与日志泄漏。
7. 含中文或符号噪点的输入不会进入请求体（请求体只含白名单字段）。
8. 冻结文件哈希前后一致（`reading_server.py`、`frontend/*` 的最小增量单独记录为新基线）。
9. 回归：D2-5-2、D2-5-3、前端提交锁、D2-5-4、D2-4 离线全绿。

## 9. 需要 GPT 批准的事项

1. 允许 `reading_server.py` 新增 2 个 POST 路由分支（不改既有分支）。
2. 允许 `frontend/app.js`、`frontend/styles.css` 新增点击讲解交互（不改既有渲染、提交锁、历史记录）。
3. 冻结基线更新方式：新增 3 个文件 + 上述 2 处最小增量，其余 35 项哈希不变。
4. 是否接受 Gemini「第一阶段更小」的建议：首版只做点击查词 + 最小句解，翻译不常驻展示。

## 10. 已知边界

- 本地释义覆盖依赖 `training_meanings.json`（304 词 verified）；未覆盖词会走 LLM，属预期。
- 讲解内容由模型生成，**不参与知识边界判定**，不影响孩子的词汇档案与阅读判分。
- 不做多用户与云同步；缓存为本地派生数据。
