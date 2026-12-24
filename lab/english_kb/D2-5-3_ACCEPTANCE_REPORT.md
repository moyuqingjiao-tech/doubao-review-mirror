# D2-5-3 验收报告：答题记录持久化、历史列表与结果重开

日期：2026-12-24
阶段：D2-5-3（在 D2-5-2 前端全链路上增加答题记录持久化、历史记录列表、刷新恢复与结果重开）
模式：FakeLLM 确定性 fixture；live 未配置密钥，未执行真实模型抽样
范围：本阶段仍不做真实模型 gated 抽样、不做家长端、不做口语/发音/ASR。

## 新增与修改文件

- 新增 `reading_records.py`：阅读记录数据层。管理 `reading_progress.json` 的 `children.<child_id>.attempts`，保留已有 children/其他字段；同目录临时文件 + `os.replace` 原子写入；损坏/错误 schema 拒绝读写且不覆盖。
- 修改 `reading_server.py`：接入 `reading_records.ReadingRecordStore`；`POST /api/reading/answers` 成功后持久化；新增 `GET /api/reading/history` 与 `GET /api/reading/attempts/{attempt_id}`；新增错误码映射；移除仅内存 `answer_cache`。
- 修改 `frontend/app.js`：首页新增“我的阅读记录”区块；初始化并行加载 `/scenes`、`/stories`、`/history`；结果页“重新阅读”与“返回小书房”；点击历史“查看结果”调用 `/attempts/{id}` 恢复原始结果。
- 新增 `acceptance_d2_5_3.py`：15 项专项验收。
- 修改 `acceptance_d2_5_2.py`：仅调整与 D2-5-3 持久化直接冲突的两项阶段边界断言（详见下方“兼容性说明”）。
- 新增 `docs/d2-5-3/01_home_history.png`、`02_reopened_result.png`：浏览器实际运行截图。
- `docs/d2-5-3/*.log`：本机完整验收/回归输出日志（本地留存）。

## 数据模型（只追加阅读记录，不改冻结 reading.py）

`reading_progress.json` 保持 schema：

```json
{
  "schema_version": 1,
  "children": {
    "default": {
      "attempts": {
        "<attempt_id>": {
          "attempt_id": "...",
          "child_id": "default",
          "story_key": "story_taoyuan_oath#v1",
          "story_id": "story_taoyuan_oath",
          "story_version": 1,
          "scene_id": "taoyuan_oath",
          "story_title": "桃园结义",
          "answers": [{"question_id": "q1", "selected_option": "..."}],
          "results": [{"question_id": "q1", "selected_option": "...", "correct_option": "...", "is_correct": true, "evidence": "..."}],
          "score": 3,
          "total": 3,
          "submitted_at": "2026-12-24T13:41:23+08:00",
          "source": "reading_front"
        }
      }
    }
  }
}
```

- 不把故事正文、题目、选项集合复制进进度文件；故事的标题与公开正文仍以 `reading_stories.json` 中对应 `story_key` 的不可变版本为唯一来源。
- `attempt_id` 幂等判定使用 `story_id + story_version + 规范化 answers` 的指纹（answers 按 `question_id` 排序），不依赖提交时间；相同 ID 相同内容返回原记录且不重写文件；相同 ID 不同内容返回 409 `attempt_conflict` 且不覆盖原记录。
- 服务重启后从磁盘读取记录继续判定幂等，内存中不再保存唯一副本。
- 读接口不会创建 `reading_progress.json`；仅成功保存答题记录时原子写入。

## API

- `GET /api/reading/history[?child_id=default]`
  - 返回 `{ok, mode, child_id, attempts:[...]}`；按 `submitted_at` 倒序（同时间按 attempt_id 倒序）。
  - 每条仅返回摘要：`attempt_id, story_id, story_version, story_key, scene_id, story_title, score, total, submitted_at`；不返回答案/正确选项/原文依据/密钥。
- `GET /api/reading/attempts/{attempt_id}[?child_id=default]`
  - 返回 `{ok, mode, child_id, attempt, story}`。
  - `attempt` 为持久化结果视图（含题目文本、我的选择、正确答案、对错、原文依据、原始 `submitted_at`），不重新判分、不重新生成故事。
  - `story` 使用公开视图（隐藏 `correct_option`、`evidence`、`check_report`、`attempt_count`、`attempt_records`）。
  - 记录不存在：404 `attempt_not_found`；记录存在但对应故事版本不存在：404 `story_not_found`；记录文件损坏：500 `records_corrupt`。
- `POST /api/reading/answers`：保留原请求/响应形状，成功后写 `reading_progress.json`；可选 `child_id`（1–64 位 `[A-Za-z0-9_-]`，默认 `default`）。

## 错误与安全边界

- `records_corrupt`：损坏 JSON 或错误 schema 时，GET history、GET attempt、POST answers 均返回 500 `records_corrupt`，原文件字节保持不变，不生成覆盖文件。
- `records_write_failed`：写入失败返回 500 安全错误，不返回异常堆栈/路径。
- 历史与结果响应不包含 `api_key`、`Authorization`、Bearer、`raw_response`、`failure_record`、`llm_config`、`check_report`、`attempt_records`。
- 保留原请求体大小上限、JSON/字段校验、静态路径穿越拦截、仅监听 `127.0.0.1`。

## 本机实跑结果

### D2-5-3 专项验收

命令：`python acceptance_d2_5_3.py`
结果：`D2-5-3 RESULT: 15/15 PASSED`（退出码 0）

| # | 用例 | 结果 |
| --- | --- | --- |
| 01 | 历史为空、读接口不创建进度文件、非法 child_id/attempt_id、未知记录 404 | PASS |
| 02 | 提交成功写入 progress；记录字段完整、无故事正文/密钥/原始响应；不写阶段 1 文件；无临时文件残留 | PASS |
| 03 | 同 attempt_id 同内容返回原结果、不重复记录、文件字节不变 | PASS |
| 04 | 同 attempt_id 不同内容 409，原记录与文件不变 | PASS |
| 05 | 服务停止重启后历史仍在、原结果可重开、同 ID 幂等与冲突仍生效 | PASS |
| 06 | 生成同故事新版本后，旧历史记录仍绑定原 story_version 与原结果 | PASS |
| 07 | 保留已有 other_child/profile/default 其他字段及 parent_settings；child_id 隔离；非法 child_id 拒绝 | PASS |
| 08 | progress 损坏/错误 schema：读写全部拒绝且原文件不被覆盖；无临时文件残留 | PASS |
| 09 | 故事版本被删除后重开明确返回 404 `story_not_found`，不伪造结果；未知记录 404 | PASS |
| 10 | 历史按 submitted_at 倒序；摘要字段精确，不含答案/依据/正确选项 | PASS |
| 11 | 并发生成相同 attempt_id 与不同 attempt_id 提交：无丢失、无重复、JSON 合法 | PASS |
| 12 | history/attempt/story 响应不含密钥、内部错误、原始模型响应；公开故事仍隐藏答案 | PASS |
| 13 | frontend 含 `/history`、`/attempts/`、`openAttempt`、历史列表、“查看结果”、“重新阅读”等钩子 | PASS |
| 14 | `reading_records.py` 直接契约：缺失文件不落盘、指纹顺序无关、幂等、冲突、损坏拒绝、原子写入 | PASS |
| 15 | 冻结文件与仓库 `reading_progress.json` 前后 SHA256 不变 | PASS |

### 其他回归

- `python acceptance_d2_5_2.py`：18/18 PASSED（退出码 0）
- `node frontend_submit_lock_test.mjs`：`FRONTEND SUBMIT LOCK: 3/3 PASSED`
- `python acceptance_d2_4.py`：`OFFLINE_STATIC PASS / OFFLINE_REGRESSION PASS / OFFLINE PASS / LIVE SKIPPED / D2-4-S4: OFFLINE PASS / LIVE PENDING`（退出码 0）
- 冻结文件与阶段 1 文件 SHA256 前后一致；仓库中的 `reading_progress.json` 仍为初始空骨架，未被本阶段实跑污染。

### 兼容性说明（D2-5-2 脚本两项阶段断言）

D2-5-2 原验收脚本第 09/12 项分别断言“提交后不创建 `reading_progress.json`”。D2-5-3 任务明确要求“提交成功后必须持久化”，两者直接冲突。因此仅把这两项断言更新为 D2-5-3 的新边界：

- 09：同 ID 同内容返回原结果且只保留 1 条记录；同 ID 不同内容 409 不覆盖；
- 12：`reading_progress.json` 存在且结构合法，仍不产生 `progress.json` / `practice_log.jsonl`。

其余 16 项未改动；D2-5-2 仍 18/18 通过。若要求旧断言原样保留，需要另行裁定（会与 D2-5-3 持久化要求互斥）。

## 浏览器实际运行证据（FakeLLM，临时数据目录）

启动命令：

```powershell
python reading_server.py --port 8123 --data-dir <临时目录> --mode fake
```

实际操作链路：

1. 打开 `http://127.0.0.1:8123/`：首页显示 `演示模式 · FakeLLM`、3 个情节、空故事列表、0 条阅读记录。
2. 生成“桃园结义” v1（91 词），选择 3 个正确答案并提交：结果页 3/3，提交时间 2026-12-24 13:41。
3. 点击“返回小书房”：首页“我的阅读记录”显示 1 条“桃园结义 · 第 1 版 / 2026-12-24 13:41 / 得分 3 / 3”，按钮“查看结果”。
4. 刷新页面（重新打开 `http://127.0.0.1:8123/`）：记录仍显示 1 条，证明来自磁盘而非内存。
5. 点击“查看结果”：恢复结果页，显示原始 3/3、三题我的选择/正确答案/原文依据、原提交时间；按钮“重新阅读”“返回小书房”。

实际临时目录中的 `reading_progress.json` 记录（`attempt_id` 为本次浏览器生成的 UUID，示例）：

```json
{
  "attempt_id": "a7e772f2-bdac-4902-8e99-ec3ae8ddeb53",
  "child_id": "default",
  "story_key": "story_taoyuan_oath#v1",
  "story_id": "story_taoyuan_oath",
  "story_version": 1,
  "score": 3,
  "total": 3,
  "submitted_at": "2026-12-24T13:41:23+08:00",
  "source": "reading_front"
}
```

截图：

- `docs/d2-5-3/01_home_history.png`：首页已生成故事与“我的阅读记录 1 条 / 查看结果”。
- `docs/d2-5-3/02_reopened_result.png`：点击历史“查看结果”后恢复的原始结果页（3/3、提交时间、逐题依据、“重新阅读”）。

## 待办与边界

- D2-4 真实模型 gated 抽样仍待用户本地配置密钥后执行；未把 Fake/模拟结果写成真实模型结果。
- 当前前端只操作默认孩子 `default`；`child_id` 隔离已在服务端与验收脚本中支持，家长端/多孩子切换留待后续。
- D2-5-3 是否通过待 GPT 审查；通过前不继续扩大功能。