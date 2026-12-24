# D2-5-4 集成验收报告：阅读 MVP 整体验收与冻结候选

日期：2026-12-24
阶段：D2-5-4（阅读前端集成验收与冻结；不增加新功能）
模式：FakeLLM 确定性 fixture；D2-4 LIVE 真实模型抽样仍待用户本地配置密钥
前置冻结基线：D2-5-2 + 修复 `eba83a0aa20a69da00303cc6d93c6c65e05d9820`；D2-5-3 `b630a3e30df649e9a658c155d4727f972513eb3e`

## 新增文件（仅验收与证据，不修改冻结源码/前端/阶段 1）

- `acceptance_d2_5_4.py`：D2-5-4 集成验收脚本，8 项。
- `D2-5-4_ACCEPTANCE_REPORT.md`：本报告。
- `docs/d2-5-4/01_home_multi_history.png`：连续生成两篇故事、同一故事两个版本后的首页与 3 条历史。
- `docs/d2-5-4/02_reopened_v1_result.png`：服务重启后点击历史恢复桃园结义第 1 版原始结果。
- `docs/d2-5-4/03_home_after_reread.png`：从历史结果点击“重新阅读”并再次提交后，首页历史变为 4 条。
- `docs/d2-5-4/04_progress_corrupt_error.png`：progress 文件损坏时页面明确显示“学习记录暂时无法读取，请联系家长。”。
- `docs/d2-5-4/acceptance_d2_5_4.log`、`acceptance_d2_5_2.log`、`acceptance_d2_5_3.log`、`frontend_submit_lock_test.log`、`acceptance_d2_4_offline.log`：完整测试输出日志（本地留存）。
- `docs/d2-5-4/frozen_hashes.json`：35 个冻结基线/阶段 1 文件 SHA256 清单。
- 未修改 `reading_server.py`、`reading_records.py`、`frontend/*`、D2-4 脚本、D2-5-2/3 脚本与阶段 1 数据。

## 必须运行的现有套件（全部实跑）

| 命令 | 结果 | 退出码 |
| --- | --- | --- |
| `python acceptance_d2_5_2.py` | `D2-5-2 RESULT: 18/18 PASSED` | 0 |
| `node frontend_submit_lock_test.mjs` | `FRONTEND SUBMIT LOCK: 3/3 PASSED` | 0 |
| `python acceptance_d2_5_3.py` | `D2-5-3 RESULT: 15/15 PASSED` | 0 |
| `python acceptance_d2_4.py` | `OFFLINE_STATIC: PASS` / `OFFLINE_REGRESSION: PASS` / `OFFLINE: PASS` / `LIVE: SKIPPED` / `D2-4-S4: OFFLINE PASS / LIVE PENDING` | 0 |
| `python acceptance_d2_5_4.py` | `D2-5-4 RESULT: 8/8 PASSED` | 0 |

说明：D2-4 离线回归包含 S1 19/19、S2 25/25、S3 16/16、D2-3 17/17、D2-2 14/14、D2-1 17/17、phase1 19/19、step1、test_kb 全部通过；`LIVE: SKIPPED` 表示未开启真实模型抽样，不是失败或通过。

## D2-5-4 集成验收 8 项

| # | 用例 | 结果 |
| --- | --- | --- |
| 01 | 依次运行 D2-5-2（18/18）、D2-5-3（15/15）、前端提交锁（3/3）、D2-4 离线验收 | PASS |
| 02 | FakeLLM 连续生成桃园结义/三顾茅庐/赤壁之战并各自答题；3 条历史与故事版本一一对应，历史/重开/磁盘记录一致 | PASS |
| 03 | 再次生成桃园结义新版本；v2 分别答 2/3 与 3/3，再模拟重新阅读答一次生成第 6 条记录；旧 v1 记录仍重开 v1 原结果，v2 重开 v2 结果，旧记录不被覆盖 | PASS |
| 04 | 真正启动 `python reading_server.py` 子进程 → 生成/答题 → 关闭进程 → 同数据目录重启 → 历史/原结果/同 ID 幂等与冲突仍生效；无临时文件残留 | PASS |
| 05 | 坏 fixture 生成失败 422 不产生成功故事/历史；缺题非法答案 400、故事不存在 404 均不写入 progress，不伪造成功记录 | PASS |
| 06 | progress 损坏：history/attempt/answers 均 500 `records_corrupt` 且原文件字节不变、故事文件完好；故事版本被删后重开 404 `story_not_found`，历史仍保留，不伪造结果 | PASS |
| 07 | history/attempt/story 响应与 progress 磁盘文件不含 API Key、Authorization、Bearer、原始模型响应、内部失败记录；历史摘要不含答案/正确选项/依据；公开故事隐藏答案与依据 | PASS |
| 08 | 35 个冻结基线文件与阶段 1 数据 SHA256 前后一致；仓库 `reading_progress.json` 仍为空骨架 | PASS |

## 真实浏览器端到端操作记录（FakeLLM，CLI 启动本地服务）

启动命令：`python reading_server.py --port 8123 --data-dir <临时目录> --mode fake`
服务与数据均在临时目录，实测结束后停止服务；未污染仓库运行数据。

实际操作顺序与观察：

1. 打开 `http://127.0.0.1:8123/`：`演示模式 · FakeLLM`、3 个情节、0 篇故事、0 条阅读记录。
2. 点击“桃园结义 · 选这个情节 · 生成故事”：阅读页显示“桃园结义 / 第 1 版 / 91 词 / 3 道理解题”；选 3 个正确答案提交 → 结果页 `3 / 3`，提交于 `2026-12-24 13:46`。
3. 返回首页，点击“三顾茅庐 · 生成故事”：阅读页“三顾茅庐 / 第 1 版 / 97 词”；选 3 个正确答案提交 → `3 / 3`，提交于 `2026-12-24 13:47`。
4. 返回首页，再次点击“桃园结义 · 生成故事”：阅读页“桃园结义 / 第 2 版 / 91 词”；第 2 题故意选错，提交 → `2 / 3`，提交于 `2026-12-24 13:47`。
5. 返回首页：已生成故事 2 篇（桃园结义第 2 版、三顾茅庐第 1 版），我的阅读记录 3 条：桃园结义第 2 版 2/3、三顾茅庐第 1 版 3/3、桃园结义第 1 版 3/3。截图 `01_home_multi_history.png`。
6. 刷新页面（重新导航 `http://127.0.0.1:8123/`）：3 条阅读记录仍在。
7. 停止本地服务进程（PID 20716，确认端口不可访问），用同一数据目录重启服务（PID 5380）；再次打开首页：3 条记录仍在。
8. 点击历史第 3 条“桃园结义 · 第 1 版 · 3 / 3”的“查看结果”：结果页恢复 3/3、提交于 `2026-12-24 13:46`、逐题我的选择/正确答案/原文依据；按钮为“返回小书房”“重新阅读”。截图 `02_reopened_v1_result.png`。
9. 点击“重新阅读”：阅读页显示“桃园结义 / 第 1 版 / 91 词 / 3 道理解题”；选 3 个正确答案提交 → 再次 3/3；返回首页：我的阅读记录变为 4 条，新记录在最上方（`2026-12-24 13:48 · 得分 3 / 3`），旧的 3 条记录均保留。截图 `03_home_after_reread.png`。
10. 异常路径：先备份 `reading_progress.json`，写入非法 JSON 后刷新页面：页面明确显示“学习记录暂时无法读取，请联系家长。”，不显示伪造历史或错误成功结果。截图 `04_progress_corrupt_error.png`；随后恢复备份文件。
11. 生成/答题失败与恢复路径的浏览器证据沿用 D2-5-2：`docs/d2-5-2/05_submit_error_recovered.png`（断服务提交失败提示并恢复控件）、`06_retry_result.png`（服务恢复后重试成功）；自动化 D2-5-4 第 05/06 项覆盖坏 fixture 生成失败、非法答案、progress 损坏与故事缺失。

浏览器操作与自动化验收一致：多故事连续生成、多版本历史关联、重复答题追加、刷新恢复、服务重启恢复、重开旧版本结果、重新阅读生成新记录、progress 损坏明确报错均正常。

## 冻结哈希对比

- `acceptance_d2_5_4.py` 测试 08 在运行前后对 35 个冻结基线/阶段 1 文件计算 SHA256 并断言完全一致。
- 清单落盘于 `docs/d2-5-4/frozen_hashes.json`。
- 仓库 `reading_progress.json`、`reading_stories.json`、`samples_step2/*`、D2-4 S1–S4、D2-5-2/3 验收脚本、前端文件均未改动。
- 关键基线哈希（与清单一致）：
  - `reading.py` `44bf9574b6e9fb1d4248b59cf790a6d605a8889722b3ad71ee4d975c5d3cc21b`
  - `reading_engine.py` `34493ab2414ddbb1137c39ef99f6db8f1ac61f3ec2e6d94839ae89b77a4e85f0`
  - `reading_server.py` `40fc3f339b2653c6c61010fd42e5ac640afe7611bef6c1890994a98c8fff4f84`
  - `reading_records.py` `246e0e72f16cbc48c074aeabcca75f3d4eaa76a85c06f246347fafc013035543`
  - `frontend/app.js` `575b9c3847e4932b0bb02b7b20961a3c5d7d65c7bd27c861898a0d3e2b5bc375`
  - `frontend/styles.css` `051da630b3588f62ddea5b9c4e6e4ff96f17bdd7788624ab4bdafa2c86ae955d`

## 边界与遗留

- 不增加新功能：未改冻结源码、D2-4 S1–S4、阶段 1 单词系统，未增加复习算法、家长后台、ASR、账号体系或云同步。
- D2-4 真实模型 gated 抽样仍待用户本地配置 `reading_llm_config.json` 与环境变量密钥；仍为 `LIVE PENDING`，未用 Fake/mock 冒充真实模型。
- D2-5-4 验收通过后，可按 GPT 裁定冻结 D2-5 阅读 MVP。
## 附：D2-4 LIVE 缺陷修复后的冻结基线更新（2026-12-24）

真实 DeepSeek LIVE 暴露两个工程缺陷，经 GPT 批准仅解冻并修复 `reading_engine.py`（提示词注入完整词汇/语法/场景专名边界）与 `reading.py`（白名单专名遮蔽后空文本边界处理）。修复后 D2-5-2 18/18、D2-5-3 15/15、前端提交锁 3/3、D2-5-4 8/8、D2-4 离线回归与真实 LIVE 全部通过；详见 `D2-4_LIVE_FIX_REPORT.md`。

- `reading.py` 新 SHA256：`7b0805584bcb677b35bab244c10acba1129ab181952c6fe12ea2413af41cdd34`
- `reading_engine.py` 新 SHA256：`a964edadd69e140b5affb67dbd6d1baa0b47bd1c65ec6790c89bb7740e95daa9`
- 其余 33 个冻结基线/阶段 1 文件哈希不变；`docs/d2-5-4/frozen_hashes.json` 已同步。
