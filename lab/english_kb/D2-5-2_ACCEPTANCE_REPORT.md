# D2-5-2 验收报告：本地阅读服务 + FakeLLM 前端全链路

日期：2026-12-24
阶段：D2-5-2（首页 → 选三国情节 → 生成故事 → 阅读正文 → 答 3 道理解题 → 查看即时结果）
模式：FakeLLM 确定性 fixture；live 仅验证配置缺失时 503，不冒充实模型生成
范围说明：本阶段不持久化答题历史、不写 `reading_progress.json`、不生成训练日志；D2-5-3 尚未启动。

## 新增文件

- `reading_server.py`：标准库 `ThreadingHTTPServer` 薄服务，仅绑定 `127.0.0.1`；7 个 `/api/reading/*` 路由 + 3 个静态页面；`--port`、`--data-dir`、`--mode fake|live`、`--fixture`、`--config` 参数。
- `reading_fake_fixture.json`：独立、确定性、可重复的 FakeLLM 样例，三场景 `taoyuan_oath` / `three_visits` / `red_cliffs` 均通过现有引擎校验。
- `frontend/index.html`、`frontend/styles.css`、`frontend/app.js`：原生 SPA“三国小书房”，含模式徽章、情节卡片、已有故事列表、阅读页、3 题答题区和即时结果页。
- `acceptance_d2_5_2.py`：18 项专项验收脚本。
- `frontend_submit_lock_test.mjs`：提交期间前端状态锁定的 Node 行为测试（3 项）。
- `docs/d2-5-2/01_home_with_story.png`、`02_reading_page.png`、`03_result_page.png`：浏览器实际运行截图。
- `docs/d2-5-2/04_submit_locked.png`：提交请求挂起时选项/返回按钮禁用、按钮显示“正在提交…”的实际截图。
- `docs/d2-5-2/05_submit_error_recovered.png`：提交失败后错误提示、答案保留且控件恢复可用的实际截图。
- `docs/d2-5-2/06_retry_result.png`：服务恢复后重试提交成功的即时结果截图。
- `docs/d2-5-2/acceptance_d2_5_2.log`、`acceptance_d2_4_offline.log`、`frontend_submit_lock_test.log`：本机完整输出日志（本地留存）。

## 实现要点与 GPT R1–R6 对应

- R1：`HOST = "127.0.0.1"`；验收 01 检查绑定地址并验证静态路径穿越（`../`、`%2e%2e`、`..%2f`、反斜杠）全部 404。
- R2：`attempt_id` 校验 `^[A-Za-z0-9_-]{8,64}$`；进程内缓存实现相同 ID + 相同内容返回原结果、不同内容返回 409 `attempt_conflict`；验收 09 覆盖。
- R3：`reading_fake_fixture.json` 为独立生产 fixture，不导入验收脚本；`ReadingEngine.generate_story()` 与现有边界逻辑未改写。
- R4：live 服务启动不加载配置；缺配置/缺密钥启动正常，`GET /api/reading/scenes` 200，但 `POST /api/reading/generate` 返回 503 `llm_not_configured`，不回退 Fake、不写故事文件；验收 13 覆盖。
- R5：故事列表和 `version=latest` 按数值 version 选最大（验收 10 用 v1/v2/v10 验证，不依赖 `created_at`）。
- R6：公开故事视图递归隐藏 `correct_option`、`evidence`、`check_report`、`attempt_count`、`attempt_records`（验收 04）；损坏 `reading_stories.json` 时 GET/POST 均返回 500 `internal_error` 且原文件字节不变（验收 16）；请求体上限 64KB、非法 JSON/多余字段拒绝（验收 06、08）；服务不写 `reading_progress.json`（验收 09、12）。

## API 与安全

- `GET /api/reading/scenes`：返回模式与三场景公开信息。
- `GET /api/reading/stories`：每 `story_id` 仅展示数值最大版本，按 `created_at` 倒序。
- `GET /api/reading/stories/{story_id}?version=latest|N`：公开故事视图。
- `POST /api/reading/generate`：Fake 使用独立 fixture；live 每次请求加载配置并解析密钥；全局 `generate_lock` 串行生成；服务端捕获引擎异常后只返回稳定错误码（400/422/502/503），不泄露堆栈、密钥、原始模型响应。
- `POST /api/reading/answers`：只信任题号与选项；服务端用存储故事 `correct_option` 判分；返回逐题对错、用户选择、正确答案、原文依据；不写进度文件。
- 失败分类：缺配置/密钥 503 `llm_not_configured`；`llm_transport` / `llm_request` 502 `generation_unavailable`；内容/校验失败 422 `generation_rejected`。验收 15 验证映射；验收 14 用坏 fixture 实际走 422 且不产生半成品故事。

## 本机实跑结果

### GPT 复审修复（同一轮内）

GPT 对固定提交 `7f19eaf95fc5659f862d6ad07900a8eedb901c11` 的复审裁定“暂不通过”，唯一阻断项：提交期间前端未锁定答题状态，选项仍可修改并重置 `attemptId`，且提交中可离开页面。

修复（仅 `frontend/app.js`）：
- 提交期间所有 radio 增加 `disabled`；
- `onAnswerSelected()` 开头增加 `if (state.submitting || !state.story) return;`；
- 提交期间“← 返回小书房”按钮禁用，页面点击分发与品牌首页入口均在 `state.submitting` 时直接返回。

专项验证：
- `frontend_submit_lock_test.mjs` 在 Node vm 中加载真实 `frontend/app.js`，验证 3 组行为：提交中 6 个选项与返回按钮均 disabled、`onAnswerSelected()` 调用不改变答案与 `attemptId`、品牌首页入口不离开阅读页；提交成功后正常显示结果；提交失败后恢复控件并显示错误。
- 浏览器实际验证：提交请求挂起时界面锁定（`04_submit_locked.png`）；断开本地服务后提交显示错误并恢复选项/提交按钮（`05_submit_error_recovered.png`）；重启服务后重试提交成功显示 3/3（`06_retry_result.png`）。

### D2-5-2 专项验收

命令：`python acceptance_d2_5_2.py`
结果：`D2-5-2 RESULT: 18/18 PASSED`（退出码 0）

| # | 用例 | 结果 |
| --- | --- | --- |
| 01 | localhost 绑定、静态页、路径穿越拦截 | PASS |
| 02 | scenes 与 mode | PASS |
| 03 | 空故事列表 | PASS |
| 04 | 桃园结义生成、公开视图隐藏答案、磁盘故事存在 | PASS |
| 05 | 三场景均生成成功 | PASS |
| 06 | 非法场景/多余字段/非法 JSON/未知 API/超大请求体 413 | PASS |
| 07 | 服务端判分 3/3 与混合 2/3，拒绝客户端传分数字段 | PASS |
| 08 | 缺题、重复题、非法选项、未知 qid、故事/版本不存在、非法 attempt_id 均拒绝 | PASS |
| 09 | attempt_id 幂等、不同内容 409、不创建 reading_progress.json | PASS |
| 10 | 数值最大 version（v10）选择、旧版本读取、非法 version 400 | PASS |
| 11 | 并发生成均成功且故事文件完好；前端防重入与按钮 disabled | PASS |
| 12 | 不生成 progress / practice_log | PASS |
| 13 | live 缺配置/缺密钥仍启动，生成 503 llm_not_configured，无回退 | PASS |
| 14 | Fake 坏 fixture 生成失败 422 generation_rejected，无半成品/无答案泄露 | PASS |
| 15 | 失败分类状态映射（502/422/503） | PASS |
| 16 | 损坏 reading_stories.json 拒绝读写且不覆盖原文件 | PASS |
| 17 | 前端提交锁：选项/返回按钮 disabled、答案与 attemptId 不被改动、失败恢复（Node 行为测试） | PASS |
| 18 | 冻结文件与阶段 1 文件 SHA256 前后一致 | PASS |

Node 独立输出：`FRONTEND SUBMIT LOCK: 3/3 PASSED`。

### D2-4 全量离线回归

命令：`python acceptance_d2_4.py`
结果（退出码 0）：

- `OFFLINE_STATIC: PASS`：配置样例安全默认、provider 禁用无网络、本地配置 gitignored
- `OFFLINE_REGRESSION: PASS`：
  - `acceptance_d2_4_s1.py` 19/19 PASSED
  - `acceptance_d2_4_s2.py` 25/25 PASSED
  - `acceptance_d2_4_s3.py` 16/16 PASSED
  - `acceptance_d2_3.py` 17/17 通过
  - `acceptance_d2_2.py` 14/14 通过
  - `acceptance_d2_1.py` 17/17 通过
  - `acceptance_step2_phase1.py` 19/19 通过
  - `acceptance_step1.py` PASS
  - `test_kb.py` OK
- `OFFLINE: PASS`
- `LIVE: SKIPPED`（本机未配置 `READING_LLM_LIVE_TEST=1` 与真实密钥）
- `D2-4-S4: OFFLINE PASS / LIVE PENDING`

## 浏览器实际运行证据（FakeLLM，临时数据目录）

启动命令（临时数据目录，不污染仓库运行数据）：

```powershell
python reading_server.py --port 8123 --data-dir <临时目录> --mode fake
```

实际操作链路：

1. 打开 `http://127.0.0.1:8123/`，首页显示 `演示模式 · FakeLLM`、3 个情节卡、空故事列表。
2. 点击“桃园结义”的“选这个情节 · 生成故事” → 进入阅读页：标题“桃园结义”、第 1 版、91 词、3 道理解题、完整正文、新词卡。
3. 选择 3 个正确选项后提交 → 即时结果页显示 `3 / 3`、全部答对、逐题“我的选择/正确答案/原文依据”。
4. 点击“返回小书房” → 首页显示 `1 篇` 已生成故事“桃园结义 · 第 1 版 / 91 词”，可点击“开始阅读”。

截图：

- `docs/d2-5-2/01_home_with_story.png`
- `docs/d2-5-2/02_reading_page.png`
- `docs/d2-5-2/03_result_page.png`

## 待办与边界

- D2-4 真实模型 gated 抽样仍待用户本地配置 `reading_llm_config.json` + 环境变量密钥；本阶段未执行，不把 Fake/模拟结果写成真实模型结果。
- D2-5-3（答题历史持久化、结果重开、刷新恢复）需等 GPT 审核通过 D2-5-2 后启动。
- 当前 `ReadingHandler.log_message` 仅打印 `method path status`，不含请求体、头或密钥。