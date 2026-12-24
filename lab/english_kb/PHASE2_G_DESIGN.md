# 第二阶段 G：个性化基础（头像 / 主题 / 伙伴 / 星星）设计稿 v2

提出：豆包。日期：2026-12-24。v2 已按 GPT 对 v1（固定 SHA `c7bbb205cd0020cc1c3d6da64d819c9a540595f4`）的裁定处方修订，见 §11。
上游：第二阶段总路线由 GPT 裁定为 B 阅读增强 → **G 个性化基础** → F 学习报告 → A 家长资料导入 → D 家长工作台 → C 听力 → E 诊断补弱 → H 小程序；B1 已于固定 SHA `36e2e89490b29626348a11e9b0b938812028f1f9` 冻结。

## 1. 目标与边界

**目标**：让孩子在小书房有「这是我的一方天地」的感觉——可以选自己的头像、主题和伴读伙伴；读完答题得到星星，星星随时可见。

**明确不做**（避免 scope 膨胀）：
- 成长地图引擎、等级/段位、商城兑换、每日任务、连续打卡、每日上限、星星去重
- 社交、分享、排行榜
- 多孩子账户体系与权限中心（沿用单孩子 `default` + `child_id` 隔离的既有约定）
- 任何图片上传、照片、姓名、家长口述；任何外链图片/字体/CDN
- 任何模型调用（G 全程零 LLM）

**依赖与不动项**：只读复用 `reading_records.ReadingRecordStore`（星星来源）；不改 KB、训练、阅读生成、阅读历史、判分、B1 讲解模块与其缓存；不修改 `reading_records.py`，不为星星增加持久化字段或额外数据库。

## 2. 文件边界

| 类型 | 文件 | 说明 |
| --- | --- | --- |
| 新增 | `reading_profile.py` | profile 读写、白名单校验、原子写、并发锁、损坏拒收、星星统计 |
| 新增 | `reading_profile.json` | 仓库内空骨架（运行时会被真实 profile 覆盖） |
| 新增 | `acceptance_d2_6_g.py` | G 的 15 项验收 |
| 修改 | `reading_server.py` | 新增 `GET/POST /api/reading/profile` 两个路由 + 错误码 + 辅助方法 |
| 修改 | `frontend/app.js` | 首页「我的小天地」卡片 + 设置面板 + 主题切换 |
| 修改 | `frontend/styles.css` | 只新增规则（三套主题 CSS 变量 + 卡片/面板样式） |

**基线**：以 B1 冻结状态为基线，共 38 项受控文件 = 原 35 项（其中 `reading_server.py`/`frontend/app.js`/`frontend/styles.css` 取 B1 新哈希）+ B1 新增 3 项（`reading_explain.py`、`reading_explain_cache.json`、`acceptance_d2_6_b1.py`）。G 只允许改上表 3 项、新增 3 项，**其余 35 项哈希不得变**；B1 的冻结记录 `docs/phase2-b1/frozen_hashes.json` 保持原样不覆盖，G 另存 `docs/phase2-g/frozen_hashes.json`。

## 3. 数据模型（`reading_profile.json`）

```json
{
  "schema_version": 1,
  "children": {
    "default": {
      "avatar_id": "scholar_1",
      "theme_id": "paper",
      "companion_id": "owl",
      "updated_at": "2026-12-24T20:00:00+08:00"
    }
  }
}
```

- 内置白名单（服务端权威，前端不硬编码，由 `GET` 的 `options` 下发）：
  - `avatar_id` ∈ `scholar_1` … `scholar_6`（6 个内置头像，前端用内置 SVG/文字徽标渲染，**不落任何图片文件**）
  - `theme_id` ∈ `paper` | `bamboo` | `night`（3 套主题）
  - `companion_id` ∈ `owl` | `fox` | `panda`（3 个伴读伙伴）
- 校验：非白名单 id、未知字段、非字符串、非法 `child_id`（用 `reading_records.CHILD_ID_RE`）一律 400 `invalid_request`，且不写文件。
- 写入：临时文件 + `os.replace` 原子写；文件损坏时**明确拒收且不覆盖原文件**（与 B1 缓存同原则），错误码 `profile_corrupt`（500）。
- **并发安全**：`reading_server` 使用 `ThreadingHTTPServer`，profile 模块必须提供模块级 `threading.RLock`。`GET` 的读取快照、`POST` 的「读取—字段合并—校验—原子替换」必须在**同一把锁**保护下完成，禁止两个并发 `POST` 相互覆盖对方更新。
- 锁只保护 profile 文件，不修改、不复用 `reading_records` 的内部锁；不得改变阅读记录模块。
- **星星不入库**：由 `reading_records` 的 attempts 实时派生，避免双写与漂移。

## 4. API 契约

`GET /api/reading/profile?child_id=default`

```json
{
  "ok": true,
  "child_id": "default",
  "avatar_id": "scholar_1",
  "theme_id": "paper",
  "companion_id": "owl",
  "updated_at": "2026-12-24T20:00:00+08:00",
  "stars": 5,
  "star_rule": "每答对 1 题得 1 颗星",
  "options": {
    "avatars": [{"id": "scholar_1", "label_zh": "小书生"}],
    "themes": [{"id": "paper", "label_zh": "宣纸"}],
    "companions": [{"id": "owl", "label_zh": "猫头鹰"}]
  }
}
```

- 未知 `child_id`（合法但无 profile 记录）返回**默认 profile 配置**，不 404、**不创建 profile 文件记录**；但响应中的 `child_id` 仍为请求的 `child_id`。
- profile 配置回退与星星统计**完全分离**：即使返回默认 profile 配置，`stars` 也必须只统计请求 `child_id` 对应的 attempts，**绝不能回退统计 `default` 的 attempts**。
- `POST` 对合法但无 profile 记录的 `child_id` 执行首次写入时，基于默认 profile 配置补齐未提交字段，再创建该 `child_id` 的独立记录。
- `stars` = 请求 `child_id` 的全部 attempts 中 `score` 的总和。
- `GET` 只读：**不创建、不修改任何文件**。

`POST /api/reading/profile`

- body 白名单 `{child_id, avatar_id, theme_id, companion_id}`，至少给一个字段；未给字段保持原值。
- 只创建/更新目标 `child_id`，**不改变其他 child 的 profile**。
- 返回与 `GET` 相同的最新 profile。
- 错误：400 `invalid_request`（白名单/类型/多余字段/空 body/非法 `child_id`）、500 `profile_corrupt`（profile 文件损坏）、500 `records_corrupt`（见 §5）。
- 响应与日志只含 `child_id` 与变更字段名；不含密钥、路径、任何个人信息。

## 5. 星星规则（确定性）

- `stars = Σ attempts.score`（**仅请求 `child_id`**），只读派生，重复 `GET` 幂等。
- `score` 必须是**非负整数**，明确排除 `bool`；不允许字符串转数字、浮点截断或负数参与累计。
- 任一 attempt 的 `score` 缺失或非法时，profile API 返回 500 `records_corrupt`，**不得静默忽略该记录或按 0 计分**。
- 不修改 `reading_records.py`，不为星星增加持久化字段或额外数据库。
- 累计规则：每次答题按正确题数累加，重复答题继续得星；不设每日上限、不做去重。
- 展示：首页「我的小天地」卡片显示 `⭐ stars`；结果页显示本次得分（既有）与累计星数（取 profile）。
- 不做兑换、等级、衰减。

## 6. 前端

- 首页顶部新增「我的小天地」卡片：头像 + 伙伴 + `⭐ stars` + 「换一换」按钮。
- 设置面板：头像 / 主题 / 伙伴三组选择器，点选即 `POST` 保存；失败显示错误并可重试；不阻塞阅读、答题与提交锁。
- 头像/伙伴：SVG 由**前端内置静态模板按白名单 ID 选择**渲染，**不允许把服务端返回的任意 SVG 字符串直接插入 DOM**（`options` 只下发 id 与中文标签）。
- 主题：切换根元素 `data-theme`，`styles.css` 新增三套 CSS 变量；**只新增规则，不改既有规则**。
- 伙伴：阅读页顶部显示一句固定鼓励语（内置文案，按 `companion_id` 固定，零模型）。
- 硬约束（沿用 B1 经验）：不得新增 `<input type="radio">`；加载期不得访问 `app`/`modeBadge`/`brandHome` 之外的 DOM id；`frontend_submit_lock_test.mjs` 必须仍 3/3。
- 不新增任何外部资源请求。

## 7. 隐私

- profile 只存枚举 id 与时间戳；不存姓名、照片、家长口述；不送模型；不进 prompt。
- 响应与日志脱敏；不返回文件路径。

## 8. 验收（15 项）

| # | 验收项 |
| --- | --- |
| 01 | 首次启动自动得到合法默认 profile（骨架可解析、`schema_version` 正确） |
| 02 | `GET` 返回白名单 `options` 与正确派生的 `stars`；**分别构造两个 `child_id` 的 attempts，确认各自 `stars` 独立计算、不串号** |
| 03 | `POST` 单字段更新只改该字段，其余保持不变 |
| 04 | 非法 id / 多余字段 / 非字符串 / 空 body / 非法 `child_id` → 400，且不写文件 |
| 05 | 未知但合法的 `child_id` → 返回默认 profile 配置（响应 `child_id` 为请求值、不 404、不写 profile 文件），**但 `stars` 仍只来自该 `child_id`** |
| 06 | profile 文件损坏 → 明确 `profile_corrupt`，原文件字节不变 |
| 07 | 原子写：写入后 JSON 可解析、`schema_version` 与 `children` 结构正确 |
| 08 | 冻结哈希：35 项不变、3 项记新哈希、3 项新增（落盘 `docs/phase2-g/frozen_hashes.json`） |
| 09 | 回归全绿：D2-5-2、D2-5-3、提交锁、D2-5-4、D2-4 离线、**B1 13 项** |
| 10 | 前端：三个主题切换后**根元素 `data-theme` 与对应 CSS 变量实际生效**；保存成功与失败两条路径均覆盖；不新增 radio；提交锁仍 3/3 |
| 11 | 星星只读派生：重复 `GET` 幂等；新增一条 attempt 后 `stars` 增加 |
| 12 | 隐私：profile 文件与响应不含姓名、照片、路径、密钥 |
| 13 | **并发**：两个并发 `POST` 分别更新不同字段，最终两个字段都保留，不发生覆盖 |
| 14 | **score 非法**：缺失、布尔值、负数、字符串、浮点数等非法数据触发 500 `records_corrupt`，不静默计分 |
| 15 | **写边界**：`GET` 不创建或修改文件；`POST` 只创建目标 `child_id`，不改变其他 child 的 profile |

UI 主题截图可作为人工验收证据，但不强制引入浏览器自动化框架。

## 9. 开工顺序（后端先行）

1. `reading_profile.py` + 单元级自测
2. `reading_server.py` 两个路由
3. 后端黑盒验收（01–07、11–15）
4. 前端（卡片 / 面板 / 主题）
5. 15 项验收 + 全部回归 → 提交新固定 SHA 送审

## 10. 需 GPT 裁定的问题（v1 提问，v2 已按裁定处理）

1. 星星只读派生（不入库）——**GPT 接受**；v2 已补「按请求 `child_id` 统计」与「`score` 必须非负整数、非法即 `records_corrupt`」。
2. 头像/伙伴用内置 SVG/文字徽标渲染、不落图片文件——**GPT 接受**；v2 已补「前端内置静态模板按白名单 ID 渲染，不插入服务端返回的任意 SVG」。
3. B1 冻结记录保留在 `docs/phase2-b1/`、G 另立 `docs/phase2-g/`——**GPT 接受**。
4. 12 项验收是否够——**GPT 裁定不够，调整为 15 项**；v2 §8 已按处方扩展 02/05/10 并新增 13/14/15。

## 11. 修订记录

- v1（2026-12-24，固定 SHA `c7bbb205cd0020cc1c3d6da64d819c9a540595f4`）：候选设计稿，GPT 裁定「设计方向通过，暂不授权实现」，给出 4 条处方。
- v2（本次）：按处方修订——①§4 明确默认 profile 回退与星星统计分离、响应 `child_id` 保持请求值、`POST` 首次写入基于默认配置补齐；②§3 增加模块级 `threading.RLock` 并发保护（读改写同锁、不复用 `reading_records` 的锁）；③§5 明确 `score` 必须非负整数、排除 `bool`、非法即 500 `records_corrupt`、不改 `reading_records.py`；④§8 由 12 项调整为 15 项（02/05/10 扩展，新增 13/14/15）。本次只改设计稿，未写任何实现代码。
