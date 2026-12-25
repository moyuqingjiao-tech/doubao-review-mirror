# H3-1 微信小程序（开发演示）

> 阶段：**H3-1**（GPT 裁定 `H3-DESIGN-V1-9a6378a`：H3 设计主体通过，授权 H3-1；H3-2、H3-3 仍未授权）
> 设计稿：`lab/english_kb/PHASE2_H3_DESIGN.md`（v1.1）

## 1. 本阶段做了什么

- 四个页面的静态 UI + 认证前置态静态页面：首页、阅读页、报告页、我的页、登录/配对演示页。
- 页面导航、加载态 / 空态 / 错误态演示（每页顶部「状态演示」开关，仅切换内存态）。
- 全部数据来自本地虚拟 JSON（`data/`），**不发起任何网络请求**。
- 两个纯函数模块及其单元测试：
  - `utils/tokenize.js`：与冻结实现同口径的 token / 句子切分。
  - `utils/attempt.js`：`attempt_id` 生成与幂等规则。

## 2. 本阶段明确不做（越界即违规）

| 禁止项 | 原因 |
| --- | --- |
| `wx.request` 访问 H 网关 | 属于 H3-3 |
| 真实 `wx.login` | 未授权 |
| Mock 登录 / 配对 / 令牌流程实际运行 | 属于 H3-2 |
| 创建或保存真实令牌、配对码 | 超出本阶段 |
| `wx.setStorage` / `wx.setStorageSync` 等任何本地持久化 | 违反数据边界 |
| 修改 H2 及其他冻结文件 | 冻结保护 |
| 使用真实儿童数据 | 未授权 |
| 公网部署、真机公网联调 | 未授权 |

认证页只是**静态视觉稿**，带有明显的「开发演示」标记，按钮只会弹出演示提示，不会执行任何认证动作。

## 3. 目录结构

```
miniprogram/
├─ app.js / app.json / app.wxss     入口与全局样式（无网络、无持久化）
├─ project.config.json              开发者工具工程配置（游客/测试号即可）
├─ sitemap.json
├─ data/                            虚拟数据（不含 child_id、不含真实儿童数据）
│   ├─ mock_home.json               故事列表 + 历史记录
│   ├─ mock_stories.json            故事详情（不含 correct_option / evidence）
│   ├─ mock_attempts.json           模拟提交结果（演示判分用）
│   ├─ mock_profile.json            我的页只读字段
│   ├─ mock_report.json             报告页 7 天 / 30 天 / 全部
│   └─ mock_explain.json            查词 / 句解虚拟结果（含降级样例）
├─ pages/
│   ├─ home/                        首页：故事 + 历史 + 状态演示
│   ├─ reading/                     阅读页：阅读、查词、句解、答题、模拟提交与结果
│   ├─ report/                      报告页：7 天 / 30 天 / 全部
│   ├─ me/                          我的页：只读，不展示 child_id
│   └─ auth/                        登录/配对静态演示页
├─ utils/
│   ├─ tokenize.js                  切分纯函数（服务端口径）
│   └─ attempt.js                   attempt_id 纯函数
└─ tests/
    ├─ golden_cases.json            黄金用例输入
    ├─ gen_golden.py                用冻结实现生成期望值
    ├─ golden_expected.json         期望值（由 gen_golden.py 生成，勿手改）
    ├─ run_tests.mjs                Node 单元测试
    ├─ h3_1_acceptance.py           H3-1 自动验收（含静态边界扫描与冻结保护核对）
    └─ H3_1_ACCEPTANCE_REPORT.md    验收报告（由 h3_1_acceptance.py 生成）
```

## 4. 预览方式（微信开发者工具）

1. 打开微信开发者工具 → 导入项目 → 目录选择本 `miniprogram/`。
2. AppID 选择「测试号」或游客模式（`project.config.json` 中为 `touristappid`）。
3. 编译后即可在模拟器中查看五个页面；页面顶部有「开发演示」横幅与状态演示开关。

> 本阶段**没有**在开发者工具中做过人工冒烟与截图（当前机器未安装微信开发者工具），
> 相关验收项在报告中标为「未执行」，需在有开发者工具的机器上补做。

## 5. 自动化测试

```powershell
# 1) 用冻结实现重新生成黄金期望（禁止手写期望值）
python lab/english_kb/miniprogram/tests/gen_golden.py

# 2) 纯函数单元测试（Node，无第三方依赖）
node lab/english_kb/miniprogram/tests/run_tests.mjs

# 3) H3-1 自动验收（会重跑 1、2，并做边界扫描与冻结保护核对，写出报告）
python lab/english_kb/miniprogram/tests/h3_1_acceptance.py
```

期望输出：

```
H3-1 UNIT RESULT: 103/103 PASSED
H3-1 AUTO RESULT: <n>/<n> PASSED, <m> NOT_EXECUTED
```

## 6. 切分口径说明（重要）

校验方是服务端（`token_idx` / `word` / `sent_idx` / `sentence` 必须与服务端切分一致），
因此 `utils/tokenize.js` 以**冻结服务端实现**为准：

- 撇号归一：`\u2019` / `\u2018` → `'`（同 `kb.normalize_text`）
- token 正则：`[A-Za-z]+(?:'[A-Za-z]+)?`（同 `reading.TOKEN_RE`）
- 断句：句末 `.` `!` `?` 后紧跟 `" \t\r\n"` 或文本结尾（同 `reading_explain.split_sentences`）
- 首尾空白：使用 Python `str.strip()` 口径（含 `\u001c-\u001f`、`\u0085`），
  这是与冻结前端 `/\s/` 唯一的有意差异，已由黄金用例覆盖。

黄金期望由 `gen_golden.py` 调用冻结实现生成，客户端与冻结实现逐项比较，
**不是**客户端与客户端自己的预期互相比较（GPT 裁定要求）。

## 7. 已知限制与后续

- `attempt_id` 只存在于内存（本阶段禁止持久化）。**进程被杀后无法判断上一次提交是否成功**，
  H3-3 设计必须给出处理方案：不得在无法判断时自动生成新 ID 再提交（可能产生重复记录）。
- 报告页「全部」在真实环境对应**不传 `days`**；本阶段用本地键 `all` 表示。
- 真实联调（网关、认证、令牌、限速）属于 H3-2 / H3-3，均未授权。
