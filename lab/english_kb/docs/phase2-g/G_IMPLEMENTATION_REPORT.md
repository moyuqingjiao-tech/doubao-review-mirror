# 第二阶段 G：个性化基础实现交付说明

- 设计稿：`PHASE2_G_DESIGN.md`（v2，GPT 授权，固定 SHA `f099cb79d769475d5bcfd7c052ba75bdd0524763`）
- 实现：豆包（本地电脑实跑）
- 日期：2026-12-24
- 状态：**15 项验收 15/15 通过；全部既有回归与 B1 13 项重新通过；GPT 第一轮复审已接受 15 项结果与 7/8 条增量决策，第 7 条已按处方修复并重跑 15/15；待 GPT 最终冻结裁定**

## 1. 交付范围

| 类型 | 文件 | 说明 |
| --- | --- | --- |
| 新增 | `reading_profile.py` | profile 读写、白名单校验、原子写、模块级 RLock、损坏拒收、星星只读派生 |
| 新增 | `reading_profile.json` | 仓库内空骨架（运行时会被真实 profile 覆盖） |
| 新增 | `acceptance_d2_6_g.py` | G 的 15 项验收（本脚本自身即验收测试） |
| 修改 | `reading_server.py` | 新增 `GET/POST /api/reading/profile` 两个路由分支 + 2 条错误码 + 2 个辅助方法 + `profile_store` |
| 修改 | `frontend/app.js` | 首页「我的小天地」卡片、设置面板、主题切换、伙伴鼓励语、累计星数 |
| 修改 | `frontend/styles.css` | 只在文件末尾追加：三套主题变量 + night 专用覆盖 + profile 样式 |

其余 **35 项受控文件哈希未变**；`docs/phase2-b1/frozen_hashes.json` 保持原样未覆盖（见 §5 第 7 条）。

## 2. 15 项验收逐项结果（`python acceptance_d2_6_g.py` → `D2-6-G RESULT: 15/15 PASSED`）

| # | 验收项 | 结果 | 关键证据 |
| --- | --- | --- | --- |
| 01 | 首次启动默认 profile | 通过 | GET 200、默认 scholar_1/paper/owl、stars=0、options 6/3/3 且每项只有 id+label_zh；骨架可解析；**未落盘** |
| 02 | options + stars 派生、双 child 不串号 | 通过 | kid_a=5（3+2）、kid_b=1、default=0 |
| 03 | 单字段更新只改该字段 | 通过 | 依次改 avatar → theme → avatar+companion，未提交字段保持原值 |
| 04 | 非法请求 400 且不写文件 | 通过 | 10 个非法 POST + 1 个非法 child_id 的 GET 全部 400 `invalid_request`，profile 文件未创建 |
| 05 | 未知合法 child：默认配置 + 星星只属该 child | 通过 | `kid_z` 返回默认配置、`updated_at=null`、`stars=0`（default 有 3 分也不回退）、未建文件；首次 POST 基于默认补齐并只建 `kid_z` |
| 06 | profile 损坏明确拒收 | 通过 | 9 种损坏（非法 JSON / 根非对象 / schema 错 / children 非对象 / 记录非对象 / 非法枚举 / 缺 updated_at / 多余字段 / 非法 child_id）GET 与 POST 均 500 `profile_corrupt`，**原文件字节不变** |
| 07 | 原子写结构 | 通过 | 写入后键集合恰为 3 个白名单 + `updated_at`（`+08:00` ISO）、无 `.tmp` 残留 |
| 08 | 冻结哈希 | 通过 | 38 项基线：35 项不变、3 项记新哈希、3 项新增，落盘 `docs/phase2-g/frozen_hashes.json` |
| 09 | 回归 | 通过 | 见 §3 |
| 10 | 前端三主题实际生效 + 面板成功/失败路径 + 无新增 radio | 通过 | 见 §4 |
| 11 | 星星只读幂等 | 通过 | 重复 GET 均为 2 且不建文件；新增一条 3 分记录后变 5 |
| 12 | 隐私 | 通过 | 响应键集合固定 10 个；响应与文件均不含姓名/照片/路径/密钥字样；文件值全在白名单内 |
| 13 | 并发 POST 不互相覆盖 | 通过 | 20 轮双线程（Barrier 同步）分别改 avatar 与 theme，最终两字段都保留 |
| 14 | 非法 score → 500 `records_corrupt` | 通过 | 缺失 / `true` / `-1` / `"3"` / `3.0` 五种：GET 与 POST 均 500，且**不写入 profile** |
| 15 | 写边界 | 通过 | GET 不创建不修改（字节比对）；POST 只创建目标 child，其他 child 记录逐字节不变，`default` 未被创建 |

## 3. 回归（09 项内实跑）

- `acceptance_d2_6_b1.py` → `D2-6-B1 RESULT: 13/13 PASSED`
- `acceptance_d2_5_2.py` → `D2-5-2 RESULT: 18/18 PASSED`
- `acceptance_d2_5_3.py` → `D2-5-3 RESULT: 15/15 PASSED`
- `node frontend_submit_lock_test.mjs` → `FRONTEND SUBMIT LOCK: 3/3 PASSED`
- `acceptance_d2_4.py` → `OFFLINE_STATIC: PASS` / `OFFLINE_REGRESSION: PASS` / `OFFLINE: PASS` / `LIVE: SKIPPED` / `D2-4-S4: OFFLINE PASS / LIVE PENDING`
- `acceptance_d2_5_4.py` → `D2-5-4 RESULT: 8/8 PASSED`

## 4. 前端证据（10 项）

**脚本层（`FRONTEND PROFILE: 5/5 PASSED`，Node vm 载入真实 `frontend/app.js`）**
1. `applyTheme` 对 paper/bamboo/night 分别把根元素 `data-theme`（attribute 与 dataset）设为对应值；非法值回落 `paper`。
2. 保存成功：请求打到 `/api/reading/profile`、body 为所选字段；状态、主题、根元素同步更新；面板渲染、零 radio。
3. 保存失败：fetch 抛错后 `saving=false`、错误可见（`profile-error`）、不抛异常。
4. 服务端返回的任意 SVG/HTML 字符串不会被插入 DOM（`<svg onload=…>` 被转义为 `&lt;svg onload`）。
5. 未知头像 ID 走内置兜底模板。

**静态 CSS 层**：三套 `:root[data-theme="…"]` 变量块齐备；paper 与原 `:root` 调色板一致（默认观感不变）；三套主题的 `--cream`/`--card`/`--ink` 确实互不相同；既有规则确实消费 `var(--cream)`/`var(--card)`/`var(--ink)`/`var(--line)`/`var(--teal)`（否则主题变量不会真正生效）。

**真实浏览器层（内置浏览器，本地 fake 服务，临时 data_dir）**

| 主题 | 根元素 data-theme | `body` 计算色 | `.profile-card` 背景 | 卡片边框色 |
| --- | --- | --- | --- | --- |
| 宣纸 paper | `paper` | `rgb(31, 42, 68)` | `rgb(255, 255, 255)` | `rgb(231, 221, 200)` |
| 竹青 bamboo | `bamboo` | `rgb(29, 43, 34)` | `rgb(251, 254, 249)` | `rgb(207, 226, 207)` |
| 夜读 night | `night` | `rgb(232, 236, 242)` | `rgb(31, 37, 48)` | `rgb(51, 60, 75)` |

- 面板展开后共 12 个选择按钮（6 头像 + 3 主题 + 3 伙伴），**`input[type=radio]` 数量为 0**。
- 依次点选 夜读 / 小画师 / 熊猫 后，`.profile-choice.selected` 为 `scholar_4 / night / panda`。
- 刷新页面后根元素仍为 `night`，服务端 `GET /api/reading/profile` 返回 `scholar_4 / night / panda`（持久化成立）。
- 冒烟标签页与服务进程均已关闭；未改动仓库内任何数据文件。

## 5. 增量决策（需 GPT 裁定）

1. **新增错误码 `profile_write_failed`**：设计稿 §4 只列了 `invalid_request` / `profile_corrupt` / `records_corrupt`；profile 写入失败（磁盘/权限）需要一个明确且不误导的码，故新增 500 `profile_write_failed`，不静默复用 `records_write_failed`。
2. **POST 的 `child_id` 缺省为 `default`**：设计未明说；与其他路由（`_parse_child_id`、`_handle_answers`）保持一致。
3. **`update_view` 先算星星再写入**：记录损坏时先失败，不产生任何写入副作用（14 项已验证 profile 文件未被创建）。
4. **前端星星本地按 `attempt_id` 去重累加**：不在 `submitAnswers` 里发额外请求（会破坏既有提交锁测试的 fetch 桩），改为成功后本地按 `attempt_id` 去重加一次；打开面板时以服务端 `GET` 为准重算，纠正任何漂移。
5. **主题实现方式**：覆盖既有 `:root` 调色板变量（paper 与原值完全一致，默认观感不变），并追加少量 `:root[data-theme="night"] …` 规则修正硬编码浅色；**只追加，未改任何既有规则**。
6. **头像/伙伴用内置静态 SVG 汉字徽标**（按白名单 ID 查表，未知 ID 走内置兜底），零图片文件、零外部资源；服务端 `options` 只下发 `id` + `label_zh`。
7. **B1 冻结记录保护**：`acceptance_d2_6_b1.py` 会重写自己的哈希记录；G 的 09 项在跑完 B1 验收后把 `docs/phase2-b1/frozen_hashes.json` 原样恢复并断言字节一致，确保 B1 冻结记录不被覆盖。
8. **无 profile 记录时 `updated_at` 为 `null`**（而非伪造时间戳）。

## 6. 未执行项与已知限制（如实，不宣称已验证）

- 未做 UI 截图归档：前端证据是脚本断言 + 真实浏览器 computed style 读数，未留图片。
- 只在内置浏览器（Chromium）验证；未在 Safari / Firefox / 移动端验证；未做无障碍（读屏）验证。
- 并发只做了 20 轮双线程，未做更高并发或长时压测。
- 未在真实多孩子数据上验证（验收用构造记录）。
- 星星累计不设上限、不去重（按 GPT 裁定），重复答题会持续累加。

## 7. 哈希（sha256）

| 文件 | 基线（B1 冻结） | 当前 |
| --- | --- | --- |
| `reading_server.py` | `0c584380615c181d35fe4e395f536360f0286e4d4ec9690908320873c403a06d` | `e5ef0f16492d102fb7fb0f13cf0ed10fb59587f3f2661b7b10c202ec260a41a8` |
| `frontend/app.js` | `0a309eb88d0c0033c11819ad570b793eac6f2889efa63913e709b393b7b48de7` | `18363851b80f21b6a53697b3eae093ea4c8befb2f8e5992185a2756dd8c0736a` |
| `frontend/styles.css` | `e36d02d14bfb322b9f4d4d5e57863148b92ace3b301e27dc6f9afa75397b618e` | `e7072a5f272e8f136378bd9e4e68e9782522de816844356bfe12c26090d46551` |

新增：`reading_profile.py` `c87e2e04146a08b3f773599c8501546f3ef8157331d6c53133dce62536524797`；`reading_profile.json` `e1757348532675ea41cf40a476d6ad853244d874f76565d8f27c926a20f7d304`；`acceptance_d2_6_g.py` `8756aa6fb8b0ff84dac0243e2bc81ea83740824a3391d782ecf462bc3faceb41`。其余 35 项不变，完整清单见 `docs/phase2-g/frozen_hashes.json`。

## 8. GPT 第一轮复审与本轮修复

**GPT 裁定（针对固定 SHA `08a5795df98405b8e483d01364a9570386b6fe4c`）**
- 15 项验收结果**全部接受**；业务源码（`reading_profile.py` / `reading_server.py` / 前端）**没有发现需要修改的地方**。
- 8 条增量决策：第 1–6、8 条**接受**；第 7 条（B1 冻结记录保护）**有条件接受**——保护目的正确，但 `_run_suite()` 抛异常时恢复代码不会执行，B1 验收失败反而可能留下被改写的冻结记录。
- 唯一阻断项：验收脚本异常退出时的冻结记录恢复保护。

**按处方修复（只改 `acceptance_d2_6_g.py` 的 `t09_regression_suites()` 一个函数）**
- 把 B1 验收调用包进 `try`，恢复逻辑放进 `finally`：无论 B1 验收成功、失败还是超时，都把 `docs/phase2-b1/frozen_hashes.json` 恢复为运行前字节（文件缺失同样恢复），随后仍保留原有的一致性断言。

**修复后的验证**
- 专项验证（临时脚本，不入仓）：伪造 B1 验收「先重写冻结记录、随后抛异常退出」，确认异常抛出后 B1 冻结文件**逐字节恢复**（`restored: True` / `T09 FINALLY GUARD: PASS`），且 `git status` 显示该文件未被改动。
- 全量重跑：`D2-6-G RESULT: 15/15 PASSED`；35 项旧基线哈希不变；`docs/phase2-g/frozen_hashes.json` 已更新为修复后的哈希（`acceptance_d2_6_g.py` 现为 `8756aa6f…`）。
