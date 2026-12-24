# D2-4 LIVE 真实模型抽样与缺陷修复报告

阶段：D2-4 LIVE（真实模型 gated 抽样）+ GPT 授权的 D2-4 LIVE 缺陷修复
日期：2026-12-24

## 一、GPT 裁定与修复范围

真实 DeepSeek LIVE 首轮抽样暴露了两个工程缺陷，不是密钥问题。GPT 于本轮批准解冻并只允许修复以下两个文件：

- `reading_engine.py`（A：提示词注入完整知识边界）
- `reading.py`（B：白名单专名遮蔽后空文本的边界处理）

允许的附带工作：必要的回归测试、重跑验收、更新冻结哈希清单。未修改 D2-4 状态机/重写次数/失败发布保护/pending 机制，未修改 D2-5 前端、服务端、历史记录与持久化，未修改阶段 1 词库数据。

## 二、修复内容

### A. `reading_engine.py`

- 新增 `_allowed_boundary_lines()`，从当前 `KnowledgeBase` 动态读取：
  - `allowed_words()` 完整 304 词（不压缩、不硬编码副本，按字典序输出）；
  - `allowed_grammar()` 完整 15 项语法及中文名称；
  - 当前 `scene_glossary` 场景允许的专名。
- `build_initial_prompt()` 与 `build_rewrite_prompt()` 均注入同一份完整边界；新增“情节需要超纲词时，必须用白名单内词简化或改写情节”和“输出前逐词自检正文/题干/选项”的约束。
- 仍保留原有禁止 `new_words/approved_words/whitelist/known_words` 自报字段和原有 Schema 限制。
- 新 SHA256：`a964edadd69e140b5affb67dbd6d1baa0b47bd1c65ec6790c89bb7740e95daa9`

### B. `reading.py`

- `check_with_whitelist()` 先遮蔽白名单专名；若遮蔽后文本不含任何有效词汇 token（如 `"Zhuge Liang."`、`"Zhuge Liang's."`），返回空词汇合法报告：`ok=True`、`unknown_words=[]`、`grammar_flags=[]`、`content_word_count=0`，`word_count` 仍按遮蔽前原文统计，`new_words_used` 正常保留。
- 遮蔽后仍含普通词 token 的文本继续走原来的 `kb.check_text()` 严格校验；未修改 `kb.check_text()` 的全局空文本规则。
- 新 SHA256：`7b0805584bcb677b35bab244c10acba1129ab181952c6fe12ea2413af41cdd34`

### 冻结基线更新

- `docs/d2-5-4/frozen_hashes.json` 中仅更新上述两个文件哈希；其余 33 个基线/阶段 1 文件不变。
- `D2-5-4_ACCEPTANCE_REPORT.md` 追加说明本次 D2-4 LIVE 缺陷修复后的新基线，不改变原验收结论。

## 三、真实模型与非敏感配置摘要

- Provider：`openai_compatible`（未新增 Provider）
- 请求模型名：`deepseek-chat`
- API 实际返回模型名：`deepseek-flash`
- 模式：非思考模式（`completion_tokens_details.reasoning_tokens=0`；探针见 `docs/d2-4-live/model_probe.json`）
- API URL：`https://api.deepseek.com/chat/completions`
- 非敏感参数：`max_output_tokens=4000`、`temperature=0.0`、`timeout_seconds=120`、`total_timeout_seconds=300`、`max_transport_retries=1`
- 密钥：仅保存在本机用户环境变量 `READING_LLM_API_KEY`；未写入配置、代码、报告、日志或 Git。
- 说明：DeepSeek 官方当前模型名为 `deepseek-flash`，但该名称默认开启思考模式，重写轮曾出现空 content；`deepseek-chat` 是 DeepSeek 当前 API 接受的非思考别名（返回 `deepseek-flash`、无 reasoning tokens）。若未来该别名下线，需要在 Provider 层支持显式关闭思考参数，另立任务处理。

## 四、真实 DeepSeek LIVE 结果

固定报告：`D2-4_S4_LIVE_REPORT.json`（副本 `docs/d2-4-live/D2-4_S4_LIVE_REPORT.json`）
运行日志：`D2-4_S4_LIVE_RUN.log`（副本 `docs/d2-4-live/live_run.log`）

| 场景 | 类型 | 请求次数/尝试数 | 结果 | 发布状态 |
|---|---|---|---|---|
| `live_normal_taoyuan_oath` | 真实正常生成 | 2 | PASS | 已发布 |
| `live_normal_three_visits` | 真实正常生成 | 3 | PASS | 已发布 |
| `live_normal_red_cliffs` | 真实正常生成 | 2 | PASS | 已发布 |
| `live_forced_out_of_scope_rewrite` | 受控坏首轮（超纲词）→真实模型重写 | 2 | PASS | 已发布 |
| `live_forced_unknown_proper_noun_rewrite` | 受控坏首轮（非白名单专名）→真实模型重写 | 3 | PASS | 已发布 |
| `live_forced_question_quality_rewrite` | 受控坏首轮（题目证据不合格）→真实模型重写 | 2 | PASS | 已发布 |
| `live_forced_three_failures` | 专门测试路径（非真实模型连续失败） | 3 | PASS | 未发布；有 failure_id；pending 隔离 |

- 报告状态：`status=pass`
- 报告已区分 `requested_model=deepseek-chat` 与 `api_response_model=deepseek-flash`
- 连续三轮失败路径使用本地 `_AllBadProvider`，未冒充真实模型连续失败
- 失败日志脱敏、pending 隔离、正式故事不污染均通过脚本断言；检查过程中未发现密钥回显

## 五、回归与验收结果

| 测试 | 结果 | 日志/证据 |
|---|---|---|
| `acceptance_d2_4_live_fix.py`（本次新增修复回归 5 项） | 5/5 PASSED | `acceptance_d2_4_live_fix.py` |
| `acceptance_d2_5_2.py` | 18/18 PASSED | `docs/d2-5-4/acceptance_d2_5_2.log` |
| `acceptance_d2_5_3.py` | 15/15 PASSED | `docs/d2-5-4/acceptance_d2_5_3.log` |
| `node frontend_submit_lock_test.mjs` | 3/3 PASSED | `docs/d2-5-4/frontend_submit_lock_test.log` |
| `acceptance_d2_5_4.py` | 8/8 PASSED | `docs/d2-5-4/acceptance_d2_5_4.log` |
| `acceptance_d2_4.py` 离线开关默认 | OFFLINE PASS / LIVE SKIPPED | `D2-4_S4_LIVE_RUN.log` 中的离线段 |
| `acceptance_d2_4.py` 真实 LIVE | OFFLINE PASS / LIVE PASS | `D2-4_S4_LIVE_RUN.log`、`D2-4_S4_LIVE_REPORT.json` |

新增回归覆盖：

1. 初稿提示词含完整 304 词、15 项语法和场景专名；
2. 重写提示词同样含完整边界、失败证据和禁止自报新词约束；
3. 纯白名单专名加标点/属格不再抛 `ValueError`，保留专名使用记录；
4. 专名遮蔽后仍有普通词时继续严格拦截超纲词；
5. 故事/题目/选项超纲词仍被程序拦截，自报 `new_words` 仍被 Schema 拒绝。

## 六、结论与待 GPT 复审事项

- D2-4 LIVE 真实 DeepSeek 抽样已全部通过，三个正常场景、三个受控坏首轮重写均成功发布；三轮失败保护路径通过。
- 修复后 D2-5-2/3/4、前端提交锁与 D2-4 全量离线回归全部通过。
- 请 GPT 复审两个文件 diff、本次回归测试与 LIVE 证据；若通过，再更新 D2-5 新冻结基线并最终裁定 D2-4 是否冻结。