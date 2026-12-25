# PHASE2_H3：微信小程序实施设计（v1.1｜设计主体通过，H3-1 已授权）

状态：**设计稿 v1.1**。GPT 裁定 `H3-DESIGN-V1-9a6378a`（2026-12-25）：**H3 设计主体通过，正式授权 H3-1**；**H3-2、H3-3 仍未授权**。本稿本身不写小程序代码，不修改任何冻结文件。
日期：2026-12-25
作者：豆包（主控/执行）；审查：GPT（决策主导）、Gemini（二审）
上游基线：
- H 设计基线 v2：镜像 `947e7dc3fa774f4376748660d8de20204d08b738`（GPT 复审通过并固定）
- H2-1 设计 v4：镜像 `8aba643514199ed8b86af6c14376a44b98737558`（S12 拆 S12-A/S12-B）
- **H2 冻结**：镜像 `7237c0757182de80af0e40f042e1bcb40e731fc7`（GPT 裁定 `H2-VERIFY-V3-7237c07`：H2 虚拟数据环境安全验证正式通过并冻结；冻结后除发现真实缺陷并获单独授权外，不得修改 H2 及既有冻结文件）
- E 冻结：`ccbe15ecdb4a180ce3b841390c395fd0ec19dcd2`（未改动）

授权边界（GPT `H3-DESIGN-V1-9a6378a` 裁定，2026-12-25）：**H3-1 已授权**，范围＝仅新增 `lab/english_kb/miniprogram/**`（四页面静态 UI、认证前置态静态页面、虚拟 JSON 数据、页面导航、加载/空态/错误态、`utils/tokenize.js` 与 `utils/attempt.js` 纯函数及单元测试、README、HUI 验收）。H3-1 **禁止**：`wx.request` 访问 H 网关、真实 `wx.login`、Mock 登录/配对/令牌流程实际运行、创建或保存真实令牌、`wx.setStorage`/`wx.setStorageSync`、修改 H2 及其他冻结文件、使用真实儿童数据、公网部署与真机公网联调。**H3-2、H3-3、真实微信接口、真实 AppSecret、正式公网部署、真实儿童数据迁移、备份系统正式实现仍全部未授权。**家长尚未回答「是否同意孩子数据上公网」，视为**未授权**。本裁定不改变 H2 冻结状态。

## 0. 本稿定位

- 本稿回答 GPT 指定的七个问题：页面范围、认证流程、接口映射、数据边界、文件边界、测试方案、环境边界。
- 本稿只描述「小程序端怎么接已冻结的 H 网关」，不改变 H2 的任何安全设计（默认拒绝＋白名单、先鉴权后白名单、`child_id` 由服务端会话注入、网关只转发 127.0.0.1、网关无静态服务）。
- 若实施中发现必须新增服务端端点或改动 H2 文件，**立即停止**，先提交独立变更设计等待单独授权。

## 1. 范围

**首版做（全部落在 H 网关首版白名单内）**

- 首页：故事列表 + 历史记录
- 阅读页：故事阅读、答题、即时结果、历史结果重开、查词、句子讲解
- 报告页：只读学习报告
- 我的页：家长最小只读信息（不提供任何写入口）

**首版不做（网关侧 403 拒绝，小程序不得调用）**

- 故事生成（`POST /api/reading/generate`）——故事仍由 Web 端生成与发布
- 家长资料导入（`/api/reading/imports*`）——A1 保持 Web 冻结
- 听力训练（`/api/reading/listening/*`）与诊断补弱（`/api/reading/remedy/*`、`/api/reading/diagnosis`）——C、E 保持 Web 冻结；首版无 TTS、无音频
- 资料导出（`/api/reading/imports/<id>/export`）
- 档案写入（`POST /api/reading/profile`）——我的页只读
- 场景列表（`GET /api/reading/scenes`）——首页不需要

## 2. 页面与导航（四页面）

| 页面 | 内容 | 数据来源 |
| --- | --- | --- |
| 首页 | 故事列表（标题、词数、创建时间）、历史记录（标题、得分、提交时间、查看结果） | `GET /api/reading/stories`、`GET /api/reading/history` |
| 阅读页 | 故事正文与生词表、题目作答、提交锁定与错误恢复、即时结果、查词气泡、句子讲解、历史结果重开 | `GET /api/reading/stories/<story_id>[?version=]`、`POST /api/reading/answers`、`GET /api/reading/attempts/<attempt_id>`、`POST /api/reading/explain/word`、`POST /api/reading/explain/sentence` |
| 报告页 | 只读报告：概览、每日、故事明细、错题、讲解统计、档案摘要 | `GET /api/reading/report[?days=N]` |
| 我的页 | 家长最小只读：孩子标识、头像/主题/伙伴（只读）、星星与规则 | `GET /api/reading/profile` |

导航：底部四页签（首页／阅读／报告／我的）；阅读页由首页故事卡片或历史「查看结果」进入；未登录或未绑定时统一进入登录/配对页（不属四页面之一，属认证前置态）。

## 3. 认证与会话流程

1. **取 code**：虚拟阶段使用本地 Mock 生成虚拟 `wx.login` code（不连接真实微信接口、不使用真实 AppSecret）；真实 `wx.login` 属未授权项。
2. **登录**：`POST /h/auth/login {"code": "<code>"}`
   - 200 → `{ok, token, expires_at, child_id}`，令牌**只存内存**
   - 403 `auth_not_bound` → 进入配对页
3. **首次配对**：家长在本机用 `tools/h_pairing.py issue --auth-dir <虚拟环境 auth 目录>` 生成一次性配对码（明文只显示一次），家长输入到小程序：
   `POST /h/auth/pair {"code": "<新获取、未消费的 code>", "pair_code": "<配对码>"}`
   - 必须使用**新的、未消费**的 code（H2 已裁定：不得重用登录已消费的 code）
   - 200 → 令牌；403 `auth_pairing_failed`（码错误/过期/已用，响应不区分细节）；403 `auth_family_already_bound`（家庭已绑定，须家长先 `revoke`）；429 `auth_rate_limited`
4. **业务调用**：所有 `/api/reading/*` 请求带 `Authorization: Bearer <token>`；**小程序不传 `child_id`**（网关按会话注入；显式传不一致值会 403 `auth_child_id_forbidden`，视为小程序缺陷）。
5. **过期**：令牌 TTL 固定 2 小时；401 `auth_token_expired` → 清空内存令牌 → 重新走第 1–2 步（**不静默续期**）。
6. **撤销**：家长 `tools/h_pairing.py revoke --openid <openid>` → 该 OpenID 全部会话立即失效；小程序收到 401 `auth_token_revoked` → 清空内存令牌 → 回到未绑定/配对页（**不得自动恢复绑定**，须重新配对）。
7. **未认证**：401 `auth_required` / `auth_invalid_token` → 回登录页。
8. **健康检查**：`GET /h/health` 仅用于连通性自检，不属业务白名单。

## 4. 接口映射

### 4.1 网关端点清单（H2 冻结，小程序只调用这些）

| 方法 | 路径 | 用途 | 是否需令牌 |
| --- | --- | --- | --- |
| POST | `/h/auth/login` | 登录换令牌 | 否 |
| POST | `/h/auth/pair` | 首次配对 | 否 |
| GET | `/h/health` | 连通性自检 | 否 |
| GET | `/api/reading/stories` | 故事列表 | 是 |
| GET | `/api/reading/stories/<story_id>[?version=]` | 故事详情 | 是 |
| GET | `/api/reading/history` | 历史记录 | 是 |
| GET | `/api/reading/attempts/<attempt_id>` | 结果重开 | 是 |
| GET | `/api/reading/profile` | 档案只读 | 是 |
| GET | `/api/reading/report[?days=N]` | 学习报告 | 是 |
| POST | `/api/reading/answers` | 提交答案 | 是 |
| POST | `/api/reading/explain/word` | 查词 | 是 |
| POST | `/api/reading/explain/sentence` | 句子讲解 | 是 |

### 4.2 页面级映射

| 页面/动作 | 端点 | 请求要点 | 响应要点 |
| --- | --- | --- | --- |
| 首页·故事列表 | `GET /api/reading/stories` | 无参数 | `stories[]`：`story_id, version, story_key, scene_id, title, word_count, created_at`（同 `story_id` 只返回最大 `version`，按 `created_at` 倒序） |
| 首页·历史 | `GET /api/reading/history` | 不传 `child_id` | `attempts[]`：`attempt_id, story_id, story_version, story_key, scene_id, story_title, score, total, submitted_at`（按 `submitted_at` 倒序） |
| 阅读页·载入 | `GET /api/reading/stories/<story_id>[?version=<v>]` | `story_id` 需匹配 `^[A-Za-z0-9_-]{1,64}$` | `story`：`story_id, version, story_key, scene_id, title, text, word_count, new_words[{word, meaning, count}], questions[{question_id, question, options[]}]`（**不含** `correct_option`/`evidence`） |
| 阅读页·提交 | `POST /api/reading/answers` | 见 4.3 | `attempt`：见 4.4；重复提交同 `attempt_id`＋同答案返回同一 attempt（幂等） |
| 阅读页·结果重开 | `GET /api/reading/attempts/<attempt_id>` | `attempt_id` 需匹配 `^[A-Za-z0-9_-]{8,64}$` | `attempt` + `story`（与提交响应同构） |
| 阅读页·查词 | `POST /api/reading/explain/word` | 见 4.3 | `source, lemma, pos, meaning_zh, context_meaning_zh, degraded, degraded_reason, cached` |
| 阅读页·句解 | `POST /api/reading/explain/sentence` | 见 4.3 | `explanation_zh, translation_zh, degraded, cached` |
| 报告页 | `GET /api/reading/report[?days=N]` | `days` 为纯数字且在服务端允许范围内；不传＝全部；重复或非法一律 400 | `child_id, window{days,since,until}, notes{undated,explain,stars}, profile{avatar_id,theme_id,companion_id,stars,star_rule}, overview{attempts,correct,total,accuracy,stories_read,words_read,partial,last_submitted_at,undated_attempts,future_attempts}, daily[{date,attempts,correct,total}], stories[{story_key,story_title,scene_id,attempts,best_score,last_score,total,first_submitted_at,last_submitted_at,word_count}], wrong_questions[{story_key,question_id,question_text,wrong_count,answered_count,last_selected_option,correct_option}], explain` |
| 我的页 | `GET /api/reading/profile` | 不传 `child_id` | `child_id, avatar_id, theme_id, companion_id, updated_at, stars, star_rule, options` |

### 4.3 请求字段与校验要求（服务端严格校验，客户端必须先自检）

**字段分两层，不得混用（v1.1 按 GPT 裁定修订）：**
- **客户端请求字段**＝小程序 → H 网关：只允许下表「客户端请求字段」列，**一律不含 `child_id`**；小程序代码中不得出现手工设置 `child_id` 的业务请求逻辑。
- **网关转发字段**＝H 网关 → 冻结业务服务：网关剥离客户端任何 `child_id` 后，按会话注入 `child_id`（`default`），下表「网关转发字段」列仅说明服务端实际收到的字段集合。

| 端点 | 客户端请求字段（小程序→网关） | 网关转发字段（网关→冻结业务服务） | 校验要点 |
| `POST /api/reading/answers` | `attempt_id, story_id, story_version, answers` | `attempt_id, story_id, story_version, answers, child_id`（`child_id` 由网关注入） | `attempt_id` 匹配 `^[A-Za-z0-9_-]{8,64}$`；`story_version` 为 ≥1 的整数（布尔值拒绝）；`answers` 必须是数组且**长度等于题目数**；每项**只能**含 `question_id` 与 `selected_option`；`question_id` 必须存在且不重复；`selected_option` 必须是该题 `options` 之一；故事必须为已发布版本 |
| `POST /api/reading/explain/word` | `story_id, story_version, token_idx, word, need_context` | `child_id, story_id, story_version, token_idx, word, need_context`（`child_id` 由网关注入） | `token_idx` 必须落在服务端 token 序列内；`word` 归一化（撇号统一＋大小写不敏感）后必须等于该 token 的 surface；`need_context` 必须是布尔 |
| `POST /api/reading/explain/sentence` | `story_id, story_version, sent_idx, sentence` | `child_id, story_id, story_version, sent_idx, sentence`（`child_id` 由网关注入） | `sent_idx` 必须落在服务端句子序列内；`sentence` 归一化空白后必须与该句一致 |
| `GET /api/reading/report` | `days`（query） | 无（query 原样透传，`child_id` 由网关注入） | 纯数字、范围内、**只能出现一次** |
| 其余 GET | 无业务参数 | 无（`child_id` 由网关注入） | 不传 `child_id`（网关注入） |

> 说明（v1.1）：网关会**剥离**客户端 `child_id` 并按会话注入 `default`；**小程序端一律不传该字段**，显式传不一致值会 403 `auth_child_id_forbidden`，视为小程序缺陷。上表「网关转发字段」仅供理解服务端契约，不是小程序可以发送的字段。

### 4.4 响应字段（提交与结果）

`attempt`（提交响应与 `attempts/<id>` 一致）：`attempt_id, child_id, story_key, story_id, story_version, scene_id, story_title, submitted_at, score, total, answers[{question_id, selected_option}], results[{question_id, question, selected_option, correct_option, is_correct, evidence}]`。

### 4.5 错误码与小程序端处理

| 状态/错误码 | 含义 | 小程序端处理 |
| --- | --- | --- |
| 400 `invalid_request` / `invalid_answers` / `invalid_attempt_id` | 参数不合法 | 提示「提交内容有误，请重试」；若是 `attempt_id` 非法则重新生成 |
| 401 `auth_required` / `auth_invalid_token` | 未登录或令牌无效 | 清空内存令牌 → 登录页 |
| 401 `auth_token_expired` | 令牌过期（2 小时） | 清空内存令牌 → 重新 `wx.login`（不静默续期） |
| 401 `auth_token_revoked` | 家长已撤销 | 清空内存令牌 → 未绑定/配对页 |
| 403 `auth_not_bound` | 尚未配对 | 配对页 |
| 403 `auth_pairing_failed` | 配对码错误/过期/已用（不区分） | 提示重新获取配对码 |
| 403 `auth_family_already_bound` | 家庭已绑定其他 OpenID | 提示家长先在 CLI 解除绑定 |
| 403 `auth_child_id_forbidden` | 客户端传了不一致的 `child_id` | 视为小程序缺陷：不传该字段，理论上不应出现 |
| 403 `forbidden` | 调用了未开放端点 | 视为小程序缺陷：首版不得调用 |
| 404 `story_not_found` / `attempt_not_found` / `not_found` | 内容不存在 | 提示「内容不存在或已下架」，回首页 |
| 409 `attempt_conflict` | 同一 `attempt_id` 提交了不同答案 | 换新 `attempt_id` 重新提交 |
| 429 `auth_rate_limited` | 限速 | 提示「操作过于频繁，请稍后再试」 |
| 500 `internal_error` / `records_corrupt` / `records_write_failed` | 服务端错误 | 提示稍后再试，不展示任何内部细节 |
| 503 `explain_unavailable` / `llm_not_configured` | 讲解不可用 | 查词/句解提示「讲解暂不可用」；查词可能返回 200 且 `degraded=true`（本地释义降级），需如实展示「本地释义」而非 AI 讲解 |

### 4.6 客户端必须复刻的两套算法与 attempt_id 规则（**关键风险点**）

服务端校验 `token_idx`/`word`/`sent_idx`/`sentence` 是否与自己的切分一致，因此小程序端必须与服务端**同口径**复刻（与冻结前端 `frontend/app.js` 的实现一致）：

1. **撇号归一化**：`\u2019`→`'`，`\u2018`→`'`。
2. **token 切分**：正则 `/[A-Za-z]+(?:'[A-Za-z]+)?/g`，按出现顺序编号 `index`（即 `token_idx`），`surface` 为匹配原文。
3. **句子切分**：在归一化文本上扫描 `.`/`!`/`?`；仅当其后为空白或文本结尾时断句；每段去除首尾空白后编号 `index`（即 `sent_idx`）；`sentence` 提交前把换行替换为空格（服务端按空白归一比较）。
4. **attempt_id**：长度 8–64、字符集 `[A-Za-z0-9_-]`；优先 UUID v4，无 `crypto.randomUUID` 时用 `att_<时间戳>_<随机串>`。**幂等规则**：提交失败重试**复用同一** `attempt_id`；用户修改答案后**必须换新** `attempt_id`（否则 409）。

> 风险：切分算法在两端漂移会导致 400（`invalid_request`）。缓解：H3-1 必须带「同口径一致性」用例（对若干虚拟故事，客户端算出的 token/sentence 序列与提交结果逐一校验，不得出现 400）。若审查认为不应在客户端复刻，唯一替代方案是新增只读派生端点下发索引——那需要改动已冻结的 H2 网关，属**独立变更设计**，本稿不预设。

## 5. 数据安全边界

- **禁止 `wx.setStorage` / `wx.setStorageSync` / 任何本地持久化**：令牌、配对码、`wx.login` code、故事全文、题目、训练记录、报告数据、诊断数据、查词/句解结果一律不落盘。
- 令牌与 code **只存内存**（页面栈/全局状态），冷启动或页面刷新后必须重新登录。
- 不在 `console`、埋点、错误弹窗、分享文案中输出 token、code、配对码、OpenID、故事全文或任何孩子数据。
- 首版不提供导出、分享、截图引导等数据外流入口。
- 不请求与学习无关的权限（定位、通讯录、相机、麦克风等一律不申请；首版无语音功能）。
- 界面文案不得展示内部错误码原文以外的服务端细节。

## 6. 文件边界

**允许新增（建议布局，H3-1 起逐级授权后创建）**

```
lab/english_kb/miniprogram/
  app.json / app.js / app.wxss
  pages/index/      首页（故事列表 + 历史）
  pages/reading/    阅读页（阅读/答题/结果/查词/句解）
  pages/report/     报告页（只读）
  pages/me/         我的页（家长最小只读）
  pages/auth/       登录与配对页（认证前置态）
  utils/api.js      网关调用封装（统一带 Bearer、统一错误映射）
  utils/auth.js     登录/配对/令牌内存管理
  utils/tokenize.js 与服务端同口径的 token/sentence 切分
  utils/attempt.js  attempt_id 生成与幂等规则
  README.md         虚拟环境运行说明
```

**禁止修改（冻结）**

`reading_server.py`、`training.py`、`kb.py`、`reading*.py`（含 `reading_diagnosis.py`、`reading_listening.py`、`reading_report.py`、`reading_explain.py`、`reading_import.py`、`reading_profile.py`、`reading_records.py`、`reading_pending.py`、`reading_llm.py`、`reading_engine.py`）、`frontend/*`、既有 `acceptance_*.py`、`docs/phase2-*/frozen_hashes.json`、**H2 冻结文件**（`h_auth.py`、`h_gateway.py`、`h_security_acceptance.py`、`tools/h_pairing.py`）、既有 `PHASE2_*_DESIGN.md`（本稿为新增，不改旧稿）。

## 7. 测试方案（虚拟数据，微信开发者工具）

报告必须逐项区分 **PASS / FAIL / 未执行**，并区分 `auto`（可脚本化单测）与 `manual_devtools`（开发者工具人工），不得把人工点击写成自动化通过。

| 编号 | 标签 | 场景 | 预期 |
| --- | --- | --- | --- |
| T01 | `manual_devtools` | Mock 登录成功 | 进入首页；令牌只在内存 |
| T02 | `manual_devtools` | 未绑定登录 | 403 `auth_not_bound` → 配对页，无任何孩子数据 |
| T03 | `manual_devtools` | 配对：成功／错误码／过期码／已用码 | 成功进首页；失败统一 `auth_pairing_failed`；不区分细节 |
| T04 | `manual_devtools` | 连续错误配对码 | 429 `auth_rate_limited` |
| T05 | `manual_devtools` | 令牌过期（可用测试时钟或等待） | 401 → 重新登录，不静默续期 |
| T06 | `manual_devtools` | 家长 CLI 撤销后请求 | 401 `auth_token_revoked` → 回配对页，不自动恢复 |
| T07 | `auto` | token/sentence 切分同口径一致性 | 对虚拟故事集，客户端索引与服务端一致；查词/句解请求不得出现 400 |
| T08 | `manual_devtools` | 首页故事列表与历史渲染 | 与接口返回一致；历史按时间倒序 |
| T09 | `manual_devtools` | 阅读页渲染与答题提交 | 全部题目作答后提交成功；提交中界面锁定；失败可重试 |
| T10 | `manual_devtools` | 幂等与冲突 | 同 `attempt_id`＋同答案重试返回同一 attempt；改答案换新 ID；旧 ID 改答案 → 409 |
| T11 | `manual_devtools` | 结果页与历史重开 | 与 `attempts/<id>` 一致；不重新判分、不重新生成 |
| T12 | `manual_devtools` | 查词/句解：成功、降级、失败 | 成功展示；`degraded=true` 标注「本地释义」；`explain_unavailable` 友好提示 |
| T13 | `manual_devtools` | 报告页只读（含 `days` 合法/非法） | 正常渲染；非法 `days` → 400 提示 |
| T14 | `manual_devtools` | 我的页只读 | 无任何写入口；不出现保存按钮 |
| T15 | `manual_devtools` | 网络中断/超时 | 提交失败提示并可重试；不产生重复 attempt |
| T16 | `manual_devtools` | 页面刷新/冷启动 | 令牌不持久化 → 回登录页；无本地残留数据 |
| T17 | `auto` | 日志与界面脱敏 | 不出现 token、code、配对码、OpenID、故事全文 |
| T18 | `manual_devtools` | 误调未开放端点（故意构造） | 403 `forbidden`，且首版代码中不存在该调用 |

## 8. 环境边界

- 只使用**虚拟数据**（Mock 上游或本地虚拟网关＋带 `H_VIRTUAL_DATA_DIR` 标记的虚拟数据目录）；不连接真实微信身份接口、不使用真实 AppSecret、不使用真实登录凭证。
- 网关仍只监听 `127.0.0.1`，只在微信开发者工具（模拟器）内联调；**真机预览需要公网域名与 HTTPS，属未授权项**。
- 开发者工具本地调试可勾选「不校验合法域名」；正式域名与备案不在本阶段。
- 家长真实数据上公网需**家长单独明确同意**（目前未回答，视为未授权）；H3 开发授权不能替代家长的数据部署授权。

## 9. 授权阶梯（GPT `H2-VERIFY-V3` 划定）

| 阶段 | 内容 | 当前状态 |
| --- | --- | --- |
| H3-设计 | 本独立设计稿、接口映射、验收标准 | **允许（本稿）** |
| H3-1 | 四页面静态 UI + 虚拟数据（不接网关） | 待设计审查 |
| H3-2 | Mock 登录、配对与会话流程 | 待单独授权 |
| H3-3 | 虚拟网关联调（白名单端点全链路） | 待单独授权 |
| 正式公网 | HTTPS、备案、生产部署 | **未授权** |
| 真实数据 | 儿童真实学习数据迁移 | **未授权** |

## 10. 待 GPT 裁定问题

| 编号 | 问题 | 豆包建议 |
| --- | --- | --- |
| Q-H3-A | 是否接受「小程序端复刻 token/sentence 切分算法＋同口径一致性用例」？ | 建议接受；若不接受，则需新增只读派生端点，属改动 H2 冻结网关的独立变更设计 |
| Q-H3-B | `attempt_id` 生成与幂等规则（UUID 优先、失败重试复用、改答案换新）是否认可？ | 建议认可 |
| Q-H3-C | H3-1 是否允许「纯 Mock 数据渲染四页面、不接网关」作为首轮验收？ | 建议允许，便于把 UI 与接口解耦验收 |
| Q-H3-D | 报告页 `days` 首版是否固定（如 7／30／全部）还是暴露选择器？ | 建议固定三档，避免非法值与 UI 复杂度 |
| Q-H3-E | 我的页是否展示 `options` 与 `star_rule`（只读）？ | 建议展示只读，隐藏任何写入口 |
| Q-H3-F | 是否允许内存缓存查词/句解结果（不落盘）？ | 建议允许内存缓存、禁止落盘 |
| Q-H3-G | H3 验收报告是否沿用 H2 口径（逐项 PASS/FAIL/未执行＋auto/manual_devtools 分开）？ | 建议沿用 |

## 11. 风险与已知限制

1. **切分同口径风险**：客户端与服务端切分不一致会导致查词/句解 400；必须以 T07 用例锁定。
2. **无生成能力**：小程序首版不能生成故事，依赖 Web 端已发布故事；若故事库为空，首页需有空态提示。
3. **无听力/听音题**：首版仅文本题型（H 设计已裁定），家长需知情。
4. **令牌 2 小时过期**：长时间学习需重新登录，属已裁定的安全取舍。
5. **真机不可用**：本阶段只能在开发者工具模拟器内验收。
6. **网关限速为全局来源键**：虚拟阶段可接受；公网前必须完成可信来源限速设计（H2 已列为正式部署阻断项）。
7. **哈希密钥同文件**：H2 已列为正式阶段阻断项（需移出状态文件并改用 HMAC），本阶段不涉及。

## 11. 修订记录

- **v1.1（2026-12-25）**：按 GPT `H3-DESIGN-V1-9a6378a` 裁定修订。①标题与状态更新为「设计主体通过、H3-1 已授权、H3-2/H3-3 未授权」，并写入 H3-1 授权范围与禁止项；②**修正 §4.3 字段表的口径冲突**：原表把 `child_id` 列在「允许字段」中，与 §3/§4.1「小程序一律不传 `child_id`」矛盾；现拆为「客户端请求字段（小程序→网关，不含 `child_id`）」与「网关转发字段（网关→冻结业务服务，`child_id` 由网关注入）」两列，并明确小程序代码不得出现手工设置 `child_id` 的业务请求逻辑。该项为 GPT 指定「必须在 H3-2 开始前修正」，现已提前完成，不构成 H3-1 阻断项。
- **v1（2026-12-25）**：首版设计稿，镜像 `9a6378a6ad744ff70dfde09916c64fbb35edc820`（GPT 审查基线）。
