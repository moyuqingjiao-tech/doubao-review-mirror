# 第二阶段 B1 实现交付说明（豆包，2026-12-24）

对应设计稿：`PHASE2_B1_DESIGN.md` v3（镜像固定 SHA `7f347c63fc6bc19d9d4e9fcc2c93f8e0e1000a89`，GPT 终裁授权）。
本文件只陈述**本机实跑结果**；未通过、异常、未执行项在第 7 节如实列出。
**版本说明**：本版为 GPT 第一轮复审（针对固定 SHA `1322c25afb644fcd6b8726c4ad5cfbfd86af4fc6`）后的修复版，修复内容见第 9 节；第一轮提交已被本版取代。

## 1. 授权范围与实际改动

- 新增 3 个文件（与授权一致）：`reading_explain.py`、`reading_explain_cache.json`、`acceptance_d2_6_b1.py`
- 改 3 个已有文件：`reading_server.py`、`frontend/app.js`、`frontend/styles.css`
- 授权外新增（仅证据目录，不参与运行）：`docs/phase2-b1/frozen_hashes.json`、`docs/phase2-b1/live_b1_run.log`、本文件
- 其余 32 项冻结文件逐一比对**未变**（明细见 `docs/phase2-b1/frozen_hashes.json`）
- 未触碰：KB / 训练 / 阅读生成 / 阅读历史 / 判分等冻结模块；未提前加入 TTS、听力、口语、ASR、家长后台

## 2. 变更前后哈希（sha256）

| 文件 | 变更前 | 变更后 |
| --- | --- | --- |
| `reading_server.py` | `40fc3f339b2653c6c61010fd42e5ac640afe7611bef6c1890994a98c8fff4f84` | `0c584380615c181d35fe4e395f536360f0286e4d4ec9690908320873c403a06d` |
| `frontend/app.js` | `575b9c3847e4932b0bb02b7b20961a3c5d7d65c7bd27c861898a0d3e2b5bc375` | `0a309eb88d0c0033c11819ad570b793eac6f2889efa63913e709b393b7b48de7` |
| `frontend/styles.css` | `051da630b3588f62ddea5b9c4e6e4ff96f17bdd7788624ab4bdafa2c86ae955d` | `e36d02d14bfb322b9f4d4d5e57863148b92ace3b301e27dc6f9afa75397b618e` |
| `reading_explain.py` | —（新增） | `adffdbc17417dd9aa85a2de44700ee27d5a6eef4a91c9ae8eff2746d9b1643f9` |
| `reading_explain_cache.json` | —（新增，空骨架） | `e23a624efd0818c24205d3ec5d3ba2f0ec92eae1a7350f652ab71490a9509079` |
| `acceptance_d2_6_b1.py` | —（新增） | `36dd34c68b1d7255fb692da932c28450276b28b186caae1acc2099130460ba35` |

## 3. 13 项验收（`python acceptance_d2_6_b1.py` → `D2-6-B1 RESULT: 13/13 PASSED`）

| # | 验收项 | 结果 | 关键证据 |
| --- | --- | --- | --- |
| 01 | 种子词零 LLM | PASS | `friend` 命中本地，`provider.calls==0`，同键二次 `cached=true` |
| 02 | 专名走 glossary 零 LLM | PASS | Liu/Bei/Zhang/Fei 均 `source=glossary`、零调用；`need_context=true` 时才调模型 |
| 03 | 未命中词走 LLM 后写缓存、同键幂等 | PASS | `dragon` → `source=llm`；句子讲解成功；二次均 `cached=true` 且不再调模型；缓存恰 2 条 |
| 04 | 故事升版新旧不串用、旧版仍可读 | PASS | v1/v2 同 idx 同词各自独立键与释义，旧版复读仍为 v1 内容 |
| 05 | LLM 超时/报错/非法 JSON/多余字段 | PASS | 4 类异常 + 8 类非法返回全部按契约失败或降级；零缓存写入；正文未改；换正常 provider 可重试成功 |
| 06 | 索引/文本不匹配、越界、故事不存在 | PASS | 9 类词请求 + 5 类句请求全 400；`story={}` → 404；零模型调用、零缓存；前端 token/句子切分与 Python 逐字一致（Node 实跑比对） |
| 07 | 中文或符号噪点不进请求体 | PASS | prompt 只含 `WORD:` + `SENTENCE:`；不含 child_id；`朋友`/`dragon!`/`dragon。` 均 400 |
| 08 | 冻结哈希一致 | PASS | 32 项不变；3 改文件记新哈希；3 新增文件记哈希（落盘 `docs/phase2-b1/frozen_hashes.json`） |
| 09 | 回归全绿 | PASS | 见第 4 节 |
| 10 | HTTP 越界/篡改 → 400/404、零 LLM、零缓存 | PASS | 12 个非法请求（越界、篡改、多余字段、非 bool、非法 child_id、故事/版本不存在）全按契约；随后合法请求 200 且二次命中缓存。**加强断言（GPT 第一轮复审要求）**：非法请求、本地命中、缓存命中后均断言 `provider_builds == []`（未初始化 LLM Provider），`need_context=true` 成功后才断言已初始化。**新增 LIVE 无密钥验证**：`mode=live` 且移除 `READING_LLM_API_KEY` 时，本地完整命中 200、缓存命中 200、句子讲解 503 `explain_unavailable`、需语境但有本地释义 → 200 `degraded=true`、本地无可用释义 → 503，缓存只写入本地命中那一条 |
| 11 | child_id 缓存严格隔离 | PASS | 模块层 3 个 child_id 各自独立键与释义；HTTP 层 `default` 与 `kid_b` 各写一条、互不命中 |
| 12 | 缓存 JSON 损坏明确拒收且不覆盖 | PASS | 4 种损坏内容（坏 JSON、数组、schema 版本不符、entries 非对象）均 500 `explain_cache_corrupt`，原文件字节不变，零模型调用；HTTP 层同样 500 |
| 13 | 降级两场景 + 句子恒 `degraded=false` | PASS | 13-1 缺词性有本地释义 + 模型失败 → 返回本地释义且 `degraded=true`、不写缓存；13-2 无本地释义 + 模型失败 → 422/503、不写缓存、无半成品；句子成功响应恒 `degraded=false` |

## 4. 回归（由第 09 项实跑）

- `acceptance_d2_5_2.py` → `D2-5-2 RESULT: 18/18 PASSED`
- `acceptance_d2_5_3.py` → `D2-5-3 RESULT: 15/15 PASSED`
- `node frontend_submit_lock_test.mjs` → `FRONTEND SUBMIT LOCK: 3/3 PASSED`
- `acceptance_d2_4.py` → `OFFLINE_STATIC: PASS`、`OFFLINE_REGRESSION: PASS`、`OFFLINE: PASS`、`LIVE: SKIPPED`、`D2-4-S4: OFFLINE PASS / LIVE PENDING`
- `acceptance_d2_5_4.py` → `D2-5-4 RESULT: 8/8 PASSED`

## 5. 真实模型记录（与 fake 严格分开；原文见 `docs/phase2-b1/live_b1_run.log`）

- 配置：`provider=openai_compatible`、`model=deepseek-chat`、`api_url=https://api.deepseek.com/chat/completions`、`api_key_env=READING_LLM_API_KEY`（密钥只从本机用户环境变量读取，未进日志/响应/仓库）
- API 实际返回模型名：`deepseek-flash`（`reasoning_tokens=0`）
- 真实调用 3 次，模型原始返回（严格 JSON，全部一次解析通过；以下为修复后重跑记录）：
  1. `{"lemma":"and","pos":"连词","meaning_zh":"和；并且","context_meaning_zh":"和"}`
  2. `{"explanation_zh":"这句话在说刘备、关羽和张飞三个人是兄弟。","translation_zh":"刘备、关羽和张飞是兄弟。"}`
  3. `{"lemma":"dragon","pos":"名词","meaning_zh":"龙","context_meaning_zh":"龙"}`
- 耗时：单词 0.57–0.80s、句子 0.42s；同键二次请求 0.01–0.03s 且 `cached=true`、未再调模型
- 记录方式说明（如实）：该 live 记录在 `mode=fake` 的服务上**只把讲解 provider 换成真实 DeepSeek**得到，故事正文来自 fake fixture；纯 LLM 查词路径通过向临时 data_dir 注入一篇 v2 故事（正文追加 `A dragon comes to the garden.`）验证。**未跑**「真实故事生成 + 真实讲解」的整链 live。

## 6. 需要 GPT 裁定的实现决策（v3 未明示批准，属增量）

1. 新增可选请求字段 `need_context`（默认 `false`）作为「需要语境含义」的确定性开关；缓存键格式不变，但**需要语境而缓存里没有语境**时视为未命中、重新调模型并覆盖同键。
2. 专名命中视为「完整命中」（无词性也零 LLM），除非 `need_context=true`。
3. 降级返回不写缓存（保证下次重试仍真正调用模型）；本地完整命中与模型成功都会写缓存。
4. 词性**只**取 KB 已确认词条；释义优先 KB、其次 `training_meanings.json` 中 `verified=true` 条目。不再从释义表兜底词性——否则「缺词性」在真实数据下永不出现，13-1 无法成立。
5. 单词文本校验为撇号归一化、大小写不敏感的 token 匹配（不容忍首尾空白）；句子校验容忍空白差异（前端把换行替换成空格后再回传）。
6. `reading_server.py` 除两个路由分支外，另新增 3 条 `ERROR_MESSAGES` 词条与 5 个辅助方法（`_explain_story`/`_build_explain_provider`/`_build_explainer`/`_handle_explain_word`/`_handle_explain_sentence`），未改任何既有分支语义。
7. 前端在单词面板新增「讲这句话」按钮（v3 未要求）：正文几乎全被 token span 覆盖，点句号很难命中；按钮不改变正文文本，不新增 radio，不影响提交锁。
8. `reading_explain_cache.json` 在仓库内落一个空骨架（设计把它列为新增文件）；运行时会被真实缓存覆盖，其哈希只代表骨架。

## 7. 未通过 / 异常 / 未执行项

- 未通过项：**无**（13 项验收 + 5 套回归全绿）。
- 未执行：
  - 「真实故事生成 + 真实讲解」整链 live 未跑（见第 5 节说明）。
  - 未做 UI 截图证据；做的是浏览器实操冒烟：点词出词性/释义/来源标注、「这句话里的意思」触发模型、「讲这句话」出句子讲解、翻译默认折叠且可展开、答题与提交不受影响（9 个 radio 无 disabled）。
- 已补执行（GPT 第一轮复审要求）：LIVE 模式且不配置 API Key 的行为验证，已并入第 10 项（见第 3 节第 10 行与第 9 节）。
- 已知事实：13-1「缺词性」在真实数据下不会自然出现（304 个种子词全部带 `pos`，释义全部 `verified=true`），该场景由受控 `kb_obj` 构造。
- 已知风险（GPT 提醒）：默认 `data_dir` 是项目目录，运行时缓存会写到仓库跟踪的 `reading_explain_cache.json`；正常使用后需检查 `git status`，不要把真实运行缓存当空骨架提交。
- 按授权边界未做：TTS、听力、口语、发音纠正、ASR、家长后台。

## 8. 复现命令

```
python acceptance_d2_6_b1.py
node frontend_submit_lock_test.mjs
```

## 9. GPT 第一轮复审后的修复（本次改动的来源）

GPT 对固定 SHA `1322c25afb644fcd6b8726c4ad5cfbfd86af4fc6` 的裁定：13 项验收通过，但 B1 暂不冻结，原因是静态审查发现一个实际缺陷——**LLM Provider 被过早初始化**，导致 LIVE 模式下即使本地命中或缓存命中也会因缺少 API Key 而返回 503，与「本地优先、LLM 兜底」冲突。已按其处方修复：

1. `reading_server.py` 新增模块级 `_LazyExplainProvider`（线程安全惰性构造），`_build_explainer()` 改为传入该惰性 Provider；只有真正要调模型时才读取配置、解析密钥、构造 Provider。本地完整命中、缓存命中、非法请求校验都不再触碰模型配置。
2. `acceptance_d2_6_b1.py` 第 10 项加强断言：非法请求、本地命中、缓存命中后均断言未初始化 Provider；`need_context=true` 成功后才断言已初始化（不新增第 14 项）。
3. 新增 LIVE 无密钥验证（并入第 10 项）：`mode=live` 且移除 `READING_LLM_API_KEY` 时，本地完整命中 200、缓存命中 200、句子讲解 503 `explain_unavailable`、需语境但有本地释义 → 200 `degraded=true`、本地无可用释义 → 503；缓存只写本地命中一条。
4. 本报告第 6 节第 5、6 条措辞按 GPT 要求修正（单词校验实为撇号归一化 + 大小写不敏感；辅助方法为 5 个）。

修复后重跑：13 项验收 13/13、5 套回归全绿、32 项冻结哈希未变；`reading_server.py` 与 `acceptance_d2_6_b1.py` 哈希已更新（第 2 节）。
