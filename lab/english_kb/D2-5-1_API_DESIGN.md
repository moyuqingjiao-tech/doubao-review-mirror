# D2-5-1 阅读最小前端接口设计稿

- 项目：儿童 AI 英语伴学系统
- 阶段：D2-5-1（只做数据接口设计，不写前端代码、不改任何现有代码）
- 设计依据：D2-4 已冻结的 `ReadingEngine` / `reading_llm` / 阅读数据结构；阶段1与 D2-1/D2-2/D2-3/D2-4 均为冻结基线
- 当前基线固定 SHA（公开镜像 `moyuqingjiao-tech/doubao-review-mirror`）：
  - D2-4-S1：`dc6175c0b84ed5ddb78486eba425eeb0a7b23a6f`
  - D2-4-S2：`6dde8a612e1ea5540f51c7da3de85e0f5c4e72b9`
  - D2-4-S3：`7c804b72a316000356e4bb87fabc6cb9d43734dd`
  - D2-4-S4 离线验收脚本：`671990fbbaea8b5704bd9adbd2800c064d022079`
- 说明：D2-4 真实模型 gated 抽样仍待用户本地配置密钥后执行；D2-5 不依赖真实密钥即可用 FakeLLM 开发和验收。
- 本阶段不做口语、发音纠正、ASR；不做家长后台、账号体系、多用户、云同步、新 LLM Provider。

---

## 1. 现有源码与数据能力盘点（字段依据）

所有路径相对 `lab/english_kb/`；以下内容均来自当前固定源码，不臆造字段。

### 1.1 阅读引擎入口与返回

源码：`reading_engine.py`

- 构造入口：
  ```python
  ReadingEngine(kb, glossary, base_dir, llm, config=None)
  ```
  - `kb`：`kb.KnowledgeBase.from_seed()`（只读使用，前端不接触 KB 文件）
  - `glossary`：`reading.load_scene_glossary()` 的返回对象
  - `base_dir`：阅读数据目录；引擎固定读写 `base_dir/reading_stories.json` 与 `base_dir/failed_attempts.jsonl`
  - `llm`：`FakeLLM(...)` 或 `reading_llm.OpenAICompatibleProvider(config)`
  - `config`：可选；默认读取 `base_dir/reading_config.json`
- 唯一生成入口：
  ```python
  engine.generate_story(scene_id, story_id=None, pending_store=None) -> dict
  ```
  - `scene_id` 必须是 `scene_glossary.json` 中的场景；否则抛 `SceneGlossaryError` / 数据校验异常。
  - `story_id` 省略时使用 `f"story_{scene_id}"`；同一 `story_id` 再次成功生成会由 `_next_version()` 自动递增版本号（如 `story_taoyuan_oath#v2`），不覆盖旧版本。
  - `pending_store` 可选；失败时引擎先写 `failed_attempts.jsonl`，再在传入 `PendingWordStore` 时收集 pending；不传则不收集。
- 成功返回（现有结构）：
  ```json
  {
    "ok": true,
    "published": true,
    "story": { "...完整 story 对象..." },
    "attempts": 2,
    "attempt_records": [],
    "story_key": "story_taoyuan_oath#v1"
  }
  ```
- 失败返回（现有结构）：
  ```json
  {
    "ok": false,
    "published": false,
    "attempts": 3,
    "attempt_records": [],
    "failure_record": {
      "type": "failed_generation",
      "failure_id": "...",
      "scene_id": "...",
      "story_id": "...",
      "attempt_count": 3,
      "failure_reasons": [],
      "attempts": [],
      "created_at": "..."
    }
  }
  ```
- 引擎保证：
  - 只有通过 Schema、知识边界和题目校验的内容才写 `reading_stories.json`；失败/超纲绝不发布。
  - 最多 3 个内容轮次（`max_attempts` 配置 1–3），重写由引擎内部完成。
  - 成功/失败都不会修改阶段1数据；失败日志和 pending 与正式 KB 隔离。
  - `attempt_records` 含内部诊断证据，前端不得直接展示或当作故事内容。

### 1.2 场景数据

源码：`scene_glossary.json`，加载入口 `reading.load_scene_glossary()`。

现有 3 个场景：
- `taoyuan_oath`：桃园结义；人物 Liu Bei/Guan Yu/Zhang Fei，地点 Zhuo County
- `three_visits`：三顾茅庐；人物含 Zhuge Liang（别名 Kongming），地点 Longzhong
- `red_cliffs`：赤壁之战；人物含 Cao Cao/Zhou Yu/Huang Gai 等，地点 Red Cliffs

每个场景字段：`title_zh`、`characters[]`、`places[]`；角色/地点条目含 `canonical`、`zh`、`aliases[]`。前端只读展示，不参与白名单计算。

### 1.3 故事与题目真实结构

源码：`reading.py` 中 `STORY_FIELDS`、`QUESTION_FIELDS`、`validate_story_structure()`；由 `reading_engine._build_story()` 组装。

已发布故事存于 `reading_stories.json`：
```json
{
  "schema_version": 1,
  "stories": {
    "story_taoyuan_oath#v1": {
      "story_id": "story_taoyuan_oath",
      "version": 1,
      "scene_id": "taoyuan_oath",
      "title": "桃园结义",
      "text": "英文故事正文...",
      "word_count": 91,
      "questions": [
        {
          "question_id": "q1",
          "question": "Where are Liu Bei, Guan Yu, and Zhang Fei?",
          "options": ["In a garden", "In a school", "At a river"],
          "correct_option": "In a garden",
          "evidence": "They are in a small garden in Zhuo County."
        }
      ],
      "new_words": [
        {"word": "Liu Bei", "meaning": "刘备", "count": 1}
      ],
      "check_report": { "...内部检查报告..." },
      "attempt_count": 1,
      "status": "published",
      "created_at": "2026-12-24T05:00:00+08:00"
    }
  }
}
```

约束：
- `questions` 恰好 3 道；每道恰好 3 个互异选项；`correct_option` 必须属于 `options`；`question_id` 为 `q1/q2/q3`。
- `new_words[]` 来自程序场景白名单，含 `word`、`meaning`、`count`，可用于阅读页中文辅助信息。
- `check_report`、`attempt_count` 属于内部诊断/元数据，不返回给前端。
- `correct_option` 与 `evidence` 在答题提交前不下发给前端，避免孩子直接看到答案；提交后由结果接口返回。

### 1.4 存储与答题记录现状

- 故事存储：`reading_stories.json`，唯一合法写入方是 `ReadingEngine`（`_atomic_write_json`），前端/薄服务端不得绕过引擎直接写入或修改。
- 失败日志：`failed_attempts.jsonl`，由引擎/`reading_pending.py` 管理；前端不展示，不修改。
- Pending：`reading_pending_words.json`，由 `reading_pending.PendingWordStore` 管理；D2-5 只允许服务端在生成失败时按 D2-4 既有方式传入 `pending_store`，不新增前端口。
- `reading_progress.json`：当前仅有 D2-1 初始化骨架：
  ```json
  {"schema_version": 1, "children": {}}
  ```
  目前**没有**阅读答题记录 API、判分函数或写入实现；阶段1的 `samples_step2/progress.json` / `practice_log.jsonl` 属于冻结单词训练数据，阅读模块禁止读写。
- 结论：D2-5-3 需要新增阅读专用记录模块（例如 `reading_records.py`）读写 `reading_progress.json`；不得修改 `reading.py` 冻结结构，也不得修改/复用阶段1的 progress 与 practice_log。

### 1.5 无现有前端

当前仓库只有 Python CLI/验收脚本，无网页框架依赖。代码全部使用 Python 标准库。

---

## 2. 最小技术栈与总体架构

建议采用“本地 Python 薄 HTTP 服务 + 原生静态页面”，复用现有技术栈：

- 后端：Python 标准库 `http.server.ThreadingHTTPServer`，新增 `reading_server.py`（D2-5-2 实现），只做 HTTP/JSON 适配和静态文件服务；所有生成/校验/发布调用现有 `ReadingEngine`，不复制/改写其规则。
- 前端：原生 HTML + CSS + JavaScript，无构建工具、无 React/Vue 依赖；文件放在 `lab/english_kb/frontend/`（D2-5-2 实现）。
- 数据目录：默认 `lab/english_kb/`（与现有 `reading_stories.json` / `reading_progress.json` 同目录）；测试通过参数/临时目录隔离。
- 并发：单个本地服务内用一把进程级锁串行化“生成故事”和“写入答题记录”，避免同时写 JSON 的竞态；MVP 不支持多进程/多用户并发。
- 安全边界：
  - 浏览器只访问同源 API，不直接读磁盘 JSON 文件；
  - 后端不向前端返回 API Key、请求头、原始模型响应、异常堆栈、内部 `attempt_records`；
  - 后端不得提供任意文件读写或任意 prompt 接口；生成接口只接受 `scene_id` 与可选 `story_id`，由服务端构造引擎调用。

---

## 3. 最小 API 契约

统一前缀：`/api/reading`。请求/响应均为 `application/json; charset=utf-8`。

统一错误响应（HTTP 状态码非 2xx 或 `ok:false`）：
```json
{
  "ok": false,
  "error": {
    "code": "invalid_scene",
    "message_zh": "没有这个故事情节，请换一个情节。"
  }
}
```
成功响应统一 `{"ok": true, ...}`。`message_zh` 是给孩子/家长看的安全文案；服务端可记录脱敏后的内部日志，但不得返回密钥、堆栈或内部证据。

### 3.1 `GET /api/reading/scenes`

作用：首页加载可选情节与当前运行模式。

响应：
```json
{
  "ok": true,
  "mode": "fake",
  "scenes": [
    {
      "scene_id": "taoyuan_oath",
      "title_zh": "桃园结义",
      "characters": [{"canonical": "Liu Bei", "zh": "刘备"}],
      "places": [{"canonical": "Zhuo County", "zh": "涿郡"}]
    }
  ]
}
```
- `mode` 取值 `"fake"` 或 `"live"`；`fake` 时前端显示“演示模式”提示。
- 只返回展示所需字段；不返回属格变体、白名单内部表、LLM 配置。

### 3.2 `GET /api/reading/stories`

作用：首页显示已有故事列表；默认每个 `story_id` 只返回最新版本，按 `created_at` 倒序。

响应：
```json
{
  "ok": true,
  "stories": [
    {
      "story_id": "story_taoyuan_oath",
      "version": 1,
      "story_key": "story_taoyuan_oath#v1",
      "scene_id": "taoyuan_oath",
      "title": "桃园结义",
      "word_count": 91,
      "created_at": "2026-12-24T05:00:00+08:00"
    }
  ]
}
```
- 数据来源：服务端只读读取 `reading_stories.json`；空文件/不存在时返回空数组。
- 不返回 `text`、题目、`check_report`。

### 3.3 `GET /api/reading/stories/{story_id}?version=latest`

作用：打开一篇已发布故事用于阅读/答题。

- `version` 缺省或 `latest`：取该 `story_id` 的最大版本；也可传正整数版本。
- 响应（公开视图）：
```json
{
  "ok": true,
  "story": {
    "story_id": "story_taoyuan_oath",
    "version": 1,
    "story_key": "story_taoyuan_oath#v1",
    "scene_id": "taoyuan_oath",
    "title": "桃园结义",
    "text": "英文故事正文...",
    "word_count": 91,
    "new_words": [{"word": "Liu Bei", "meaning": "刘备", "count": 1}],
    "questions": [
      {
        "question_id": "q1",
        "question": "Where are Liu Bei, Guan Yu, and Zhang Fei?",
        "options": ["In a garden", "In a school", "At a river"]
      }
    ]
  }
}
```
- 不返回 `correct_option`、`evidence`、`check_report`、`attempt_count`。
- 找不到：HTTP 404，`code="story_not_found"`。

### 3.4 `POST /api/reading/generate`

作用：选择一个情节，调用 `ReadingEngine.generate_story()` 生成并发布故事。

请求：
```json
{"scene_id": "taoyuan_oath"}
```
可选 `"story_id"` 仅用于测试/指定已有故事组；普通前端不传，由引擎使用默认 `story_<scene_id>`。不接受 prompt、model、api_key、new_words 等字段；出现未允许字段返回 `400 invalid_request`。

成功响应（HTTP 200）：
```json
{
  "ok": true,
  "mode": "fake",
  "story_key": "story_taoyuan_oath#v1",
  "attempts": 1,
  "story": { "...同 3.3 公开视图..." }
}
```
失败响应（不发布故事、不返回 `story`）：
- 场景不存在：HTTP 400，`code="invalid_scene"`，`message_zh="没有这个故事情节，请换一个情节。"`
- LLM 配置缺失/禁用/配置非法：HTTP 503，`code="llm_not_configured"`，`message_zh="AI 生成功能还没有配置好，请联系家长。"`
- 传输失败/超时/429/5xx 重试耗尽/4xx 请求错误：HTTP 502，`code="generation_unavailable"`，`message_zh="生成服务暂时不可用，本次没有生成故事，请稍后再试。"`
- 三轮内容/格式/知识边界校验仍失败：HTTP 422，`code="generation_rejected"`，`message_zh="这次生成没有通过知识边界检查，没有发布故事，请重试或换一个情节。"`
- 其他内部异常：HTTP 500，`code="internal_error"`，`message_zh="服务暂时出错，本次没有生成故事。"`
- 失败时服务端仍按 D2-4 既有机制写 `failed_attempts.jsonl`（以及传入 `PendingWordStore` 时的 pending），但响应不返回 `failure_record`、错误证据、密钥或原始响应。
- 失败后前端停留在选择页，显示错误提示，不进入阅读页、不加入故事列表。

### 3.5 `POST /api/reading/answers`

作用：提交一次 3 题作答，服务端按已发布故事判分并持久化。

请求：
```json
{
  "child_id": "default",
  "attempt_id": "可选；客户端不传时服务端生成",
  "story_id": "story_taoyuan_oath",
  "story_version": 1,
  "answers": [
    {"question_id": "q1", "selected_option": "In a garden"},
    {"question_id": "q2", "selected_option": "We are brothers now."},
    {"question_id": "q3", "selected_option": "Yes, they are."}
  ]
}
```
校验与判分：
- `child_id` 省略默认 `"default"`；MVP 只做单孩子，不做账号。
- 服务端按 `story_id`+`story_version` 读取 `reading_stories.json` 中的已发布故事；故事不存在/未发布返回 404 `story_not_found`。
- `answers` 必须恰好覆盖该故事 3 个 `question_id`，每个 `selected_option` 必须属于该题 `options`；否则 400 `invalid_answers`。
- 判分完全在服务端对照存储故事中的 `correct_option` 完成，不接收客户端传入的正确答案/分数。
- `attempt_id` 若已存在于 `reading_progress.json`，返回已保存的同一条记录（幂等，不重复计数）；不存在则生成唯一 id 并原子写入。

成功响应（HTTP 200）：
```json
{
  "ok": true,
  "attempt": {
    "attempt_id": "att_20261224_...",
    "story_key": "story_taoyuan_oath#v1",
    "story_id": "story_taoyuan_oath",
    "story_version": 1,
    "scene_id": "taoyuan_oath",
    "story_title": "桃园结义",
    "submitted_at": "2026-12-24T05:10:00+08:00",
    "score": 2,
    "total": 3,
    "results": [
      {
        "question_id": "q1",
        "question": "Where are Liu Bei, Guan Yu, and Zhang Fei?",
        "selected_option": "In a garden",
        "correct_option": "In a garden",
        "is_correct": true,
        "evidence": "They are in a small garden in Zhuo County."
      }
    ]
  }
}
```
- 结果页展示：得分、每道题“我的选择/正确答案/对错/原文依据”。`evidence` 只在结果响应出现。

### 3.6 `GET /api/reading/history?child_id=default`

作用：学习记录列表，按 `submitted_at` 倒序。

响应：
```json
{
  "ok": true,
  "attempts": [
    {
      "attempt_id": "att_20261224_...",
      "story_key": "story_taoyuan_oath#v1",
      "story_id": "story_taoyuan_oath",
      "story_version": 1,
      "story_title": "桃园结义",
      "score": 2,
      "total": 3,
      "submitted_at": "2026-12-24T05:10:00+08:00"
    }
  ]
}
```
- `child_id` 不存在时返回空数组；不自动创建/改写其他孩子数据。

### 3.7 `GET /api/reading/attempts/{attempt_id}?child_id=default`

作用：从学习记录重新打开某次结果页（刷新后仍可查看）。

响应：`{"ok": true, "attempt": { ...同 3.5 完整 attempt 结构... }}`；找不到返回 404 `attempt_not_found`。

---

## 4. 持久化设计（D2-5-3 落地）

不新增顶层数据文件，复用现有 `reading_progress.json` 骨架的 `children` 容器；不修改 `reading.py` 冻结结构，由新模块 `reading_records.py`（D2-5-3 新增）负责校验、判分辅助、原子写。

建议结构：
```json
{
  "schema_version": 1,
  "children": {
    "default": {
      "attempts": {
        "att_20261224_ab12cd": {
          "attempt_id": "att_20261224_ab12cd",
          "child_id": "default",
          "story_id": "story_taoyuan_oath",
          "story_version": 1,
          "story_key": "story_taoyuan_oath#v1",
          "scene_id": "taoyuan_oath",
          "story_title": "桃园结义",
          "answers": [
            {"question_id": "q1", "selected_option": "In a garden"}
          ],
          "results": [
            {
              "question_id": "q1",
              "selected_option": "In a garden",
              "correct_option": "In a garden",
              "is_correct": true,
              "evidence": "They are in a small garden in Zhuo County."
            }
          ],
          "score": 2,
          "total": 3,
          "submitted_at": "2026-12-24T05:10:00+08:00",
          "source": "reading_front"
        }
      }
    }
  }
}
```
- 写入使用同目录临时文件 + `os.replace` 原子替换；损坏 JSON 拒载并返回安全错误，不覆盖原文件。
- 与正式 KB 隔离：不修改 `reading_kb_export.json`、`child_kb.json` 或阶段1 progress/practice_log；不做间隔复习、不加词入库。
- 故事版本不可覆盖：答题记录绑定 `story_id + story_version`，重开旧版本按保存的故事版本判分；故事正文/题目来自 `reading_stories.json`，不复制到 progress 作为第二真相。

---

## 5. FakeLLM 与真实 Provider 切换

服务端环境变量显式控制，不在前端暴露密钥：

| 模式 | 触发方式 | 行为 |
|---|---|---|
| `fake` | `READING_LLM_MODE=fake` 或未设置（本地默认） | 用 `FakeLLM` + 内置确定性合格样本响应（D2-5-2 新增非生产 fixture；不联网、不需要密钥）；响应 `mode="fake"`，前端显示“演示模式” |
| `live` | `READING_LLM_MODE=live` | 从 `READING_LLM_CONFIG`（默认 `lab/english_kb/reading_llm_config.json`）加载 `reading_llm.load_llm_config()`；构造 `OpenAICompatibleProvider(cfg)`，密钥只从 `cfg.api_key_env` 对应环境变量读取；不向前端返回配置/密钥 |

关键规则：
- 绝不因为 `live` 缺配置/密钥而静默回退到 `fake` 并假装生成成功；必须返回 `503 llm_not_configured`。
- `READING_LLM_CONFIG` 文件被 `.gitignore` 排除；示例模板 `reading_llm_config.example.json` 仅作参考且 `enabled=false`。
- 真实 Provider 仍完全复用 D2-4 冻结的 `OpenAICompatibleProvider`（TLS、超时、预算、重试、脱敏），不在 D2-5 另写 LLM 客户端。
- 生成时服务端可选创建 `PendingWordStore(base_dir=base_dir)` 传给 `generate_story`，保持 D2-3/D2-4 失败收集与幂等规则不变；不把 pending 内容展示给孩子。

---

## 6. 前端页面与失败展示（D2-5-2/D2-5-3）

### 6.1 页面清单（最小）

1. **首页 `/`**：场景卡片/按钮（3 个现有场景）、已有故事列表、进入历史记录入口；`mode=fake` 显示“演示模式”。
2. **生成中状态**：点击场景后禁用按钮、显示“正在生成故事…”，防止重复提交。
3. **阅读页 `/read?story_id=...&version=...`**：英文故事正文、词数、已用新词/中文释义（来自 `new_words`）、3 道理解题（仅题干+选项）。
4. **结果页 `/result?attempt_id=...`**：得分、每题“我的选择/正确答案/对错/原文依据”、返回首页/历史。
5. **学习记录页 `/history`**：已保存答题记录列表，点击重新打开结果页；刷新后仍可查看。

### 6.2 失败展示规则

| 场景 | 接口 | 前端表现 |
|---|---|---|
| 生成配置缺失/禁用 | 503 `llm_not_configured` | 选择页顶部红色/橙色提示“AI 生成功能还没有配置好，请联系家长。”；不跳转、不新增故事 |
| 传输/超时/服务不可用 | 502 `generation_unavailable` | 提示“生成服务暂时不可用，本次没有生成故事，请稍后再试。”；保留当前选择页，允许再次点击重试 |
| 三轮内容/超纲/题目不合格 | 422 `generation_rejected` | 提示“这次生成没有通过知识边界检查，没有发布故事，请重试或换一个情节。”；不显示任何半成品故事 |
| 非法场景/参数 | 400 | 提示“请求有误，请重新选择情节。” |
| 答题不完整/非法选项 | 400 `invalid_answers` | 结果页提交失败，保留已选答案并高亮未答题目 |
| 故事/记录不存在 | 404 | 显示“没有找到这篇故事/这条记录”，提供返回首页按钮 |
| 内部异常 | 500 | 显示“服务暂时出错，本次没有生成故事。”；不展示堆栈/原始错误 |

强硬要求：任何 `ok:false` 都不得渲染成故事页或新故事卡片；前端不得假造故事、不得在本地生成替代故事来掩盖失败。

---

## 7. 隔离与验收要点（供 D2-5-2/3/4）

- 不修改：`reading.py`、`reading_engine.py`、`reading_llm.py`、`reading_pending.py`、阶段1文件与 D2-1/D2-2/D2-3/D2-4 冻结测试。
- 新增：`reading_server.py`、`frontend/`、`reading_records.py`（D2-5-2/3 分阶段实施）、D2-5 验收脚本与设计文档。
- 验收至少覆盖：
  1. 首页能列出 3 个场景和已有故事；点击生成后成功发布并进入阅读页；
  2. 阅读页正文完整，3 题选项完整；答题提交后结果页显示对错、正确答案、evidence；
  3. 刷新/重启服务后历史记录与结果仍可查看（`reading_progress.json` 持久化）；
  4. 生成失败（配置缺失/传输/三轮超纲）均不新增故事、不进入阅读页、不返回密钥/内部证据；
  5. 前端无法绕过引擎直接改故事/KB；答题判分只认服务端存储的故事正确答案；
  6. Fake 模式无密钥可完整走通；live 模式缺密钥返回 503，不静默降级；
  7. 阶段1数据哈希不变；S1–S4 离线验收与之前全量回归保持通过。

---

## 8. 待 GPT 确认的问题

1. `reading_progress.json` 的答题记录 schema 是否按第 4 节写入 `children.<child_id>.attempts`？是否允许 D2-5-3 新增 `reading_records.py` 而不修改冻结 `reading.py`？
2. 首页故事列表默认“每个 story_id 只显示最新版本”，是否同意？同场景重复生成版本递增保留，历史记录仍可打开旧版本。
3. FakeLLM 模式的合格样例响应放独立非生产 fixture 文件（如 `reading_fake_fixture.json`），还是允许导入验收脚本常量？建议独立 fixture，避免生产代码依赖测试文件。
4. 答题 `attempt_id` 由服务端生成并支持客户端重放幂等，是否纳入 D2-5-3 第一版？
5. D2-5-2 是否只做首页/生成/阅读/答题提交（Fake 模式完整链路），D2-5-3 再加历史记录与结果重开？