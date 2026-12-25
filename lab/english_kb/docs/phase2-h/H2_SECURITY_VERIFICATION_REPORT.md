# H2 虚拟数据环境安全验证报告

- 日期：2026-12-25
- 依据设计：H 设计基线 v2（镜像 `947e7dc3fa774f4376748660d8de20204d08b738`）、H2-1 设计 v3（镜像 `f2f17ee91d05f314ec3cbdf0e306c38a2eccc174`）
- 授权范围：GPT 对 H2-1 v2 的裁定「主体设计通过，授权开展 H2 虚拟数据环境安全验证」；仅限独立网关、OpenID 认证模块（Mock 微信接口）、配对码生成与核销、短期会话令牌与撤销、虚拟数据安全测试脚本。
- 禁止项遵守情况：未修改任何冻结文件；未导入真实儿童数据；未连接真实微信接口、未使用真实 AppSecret；未做正式公网部署；未开始 H3 小程序实现。

## 1. 环境与执行方式

| 项 | 实际值 |
| --- | --- |
| 机器 | DESKTOP-DN41MIJ（Windows，本机），PowerShell 7.6.4 |
| Python | 3.13.16 |
| 网关监听 | 127.0.0.1 + 临时端口（测试内自动分配） |
| 上游 | 测试用例 S01–S20 使用记录型 Mock 上游；附加 X01 使用**未改动的冻结 `reading_server.py`**（虚拟数据目录） |
| 数据 | 全部为临时虚拟目录（含 `H_VIRTUAL_DATA_DIR` 标记），测试结束即删除 |
| 微信身份 | 进程内 `MockWeChat`（code 一次性消费），无任何真实网络调用 |

实际执行命令（工作目录 `D:\豆包协作\仓库\doubao-team-hub\lab\english_kb`）：

```powershell
python h_security_acceptance.py
python tools/h_pairing.py issue  --auth-dir <虚拟环境 auth 目录>
python tools/h_pairing.py status --auth-dir <虚拟环境 auth 目录>
python tools/h_pairing.py revoke --auth-dir <虚拟环境 auth 目录> --openid <openid>
```

## 2. 结果总表

`python h_security_acceptance.py` 输出：`H2-SEC RESULT: 23/23 PASSED`（退出码 0）。逐项如下，PASS/FAIL/未执行严格区分：

| 用例 | 断言 | 结果 |
| --- | --- | --- |
| S01 | 22 个业务路由未认证一律 401，且不转发 | PASS |
| S02 | 未绑定登录 403 `auth_not_bound`，响应不含任何孩子数据 | PASS |
| S03-A | 客户端 `child_id` 与会话不一致 → 403 `auth_child_id_forbidden` 且不转发 | PASS |
| S03-B | 未传或一致 → 剥离客户端值、按会话注入 `child_id=default` 后转发（GET query 与 POST body 均验证） | PASS |
| S04 | 配对码错误/过期/已用一律 403，错误码统一 `auth_pairing_failed` | PASS |
| S05 | 连续 5 次失败后第 6 次 429 `auth_rate_limited` | PASS |
| S06 | 令牌过期 → 401 `auth_token_expired`；吊销 → 401 `auth_token_revoked` | PASS |
| S07 | 被排除端点、未鉴权备用入口、静态与路径穿越全部拒绝且不转发 | PASS |
| S08 | 数据文件直连（progress/reading_progress/auth 状态等）全部 404，网关无静态服务 | PASS |
| S09 | 同一配对码并发重放：恰好一个 200、一个 403，绑定与会话各 1 | PASS |
| S10 | 家庭已有绑定时新 OpenID 不得静默顶替 → 403 `auth_family_already_bound` | PASS |
| S11 | 撤销后旧令牌 401，必须重新配对才可获得新令牌 | PASS |
| S12 | 一键清空：令牌作废、配对码清空、虚拟数据文件删除、绑定不自动恢复 | PASS |
| S13 | 虚拟/真实数据目录硬隔离：无标记或含真实训练数据文件一律拒绝启动 | PASS |
| S14 | 默认拒绝＋白名单四类断言（无令牌 401／白名单转发并注入／非白名单 403-404 不转发／静态与未登记路径拒绝） | PASS |
| S15 | 日志与状态文件不含配对码、令牌、code、OpenID 明文 | PASS |
| S16 | 允许同一 OpenID 多个活跃会话；撤销后全部 401 | PASS |
| S17 | 撤销后重登录回到未绑定 403，不自动恢复 | PASS |
| S18 | 同一 OpenID 换设备不声称设备级识别能力；撤销后旧会话失效 | PASS |
| S19 | 已消费 code 不得用于配对，配对必须使用新 code | PASS |
| S20 | 虚拟微信身份交换隔离：认证模块无任何网络客户端依赖（AST 校验导入）、仅使用 Mock | PASS |
| X01（附加） | 与冻结原服务（虚拟数据目录）端到端连通：白名单 200 且 `ok=true`；被排除端点 403 | PASS |
| X02（附加） | 冻结保护：`git status` 中无任何冻结文件改动 | PASS |

合计：PASS 23，FAIL 0，未执行 0。

## 3. 新增文件（仅新增，未改动任何冻结文件）

| 文件 | 行数 | 字节 | 作用 |
| --- | --- | --- | --- |
| `lab/english_kb/h_auth.py` | 306 | 12554 | Mock 微信身份交换、一次性配对码、OpenID→家庭绑定、短期会话令牌与撤销、限速、虚拟目录守卫 |
| `lab/english_kb/h_gateway.py` | 242 | 10308 | 独立网关：默认拒绝＋白名单、先鉴权后白名单、`child_id` 服务端注入、只转发 127.0.0.1、无静态服务 |
| `lab/english_kb/h_security_acceptance.py` | 639 | 26370 | S01–S20 + X01/X02 验收脚本（虚拟数据、Mock 上游、逐项 PASS/FAIL） |
| `lab/english_kb/tools/h_pairing.py` | 57 | 1962 | 配对码命令行：issue / revoke / status；仅允许带虚拟标记的环境 |

## 4. 实现中做出的裁定（需 GPT 复核）

1. **鉴权先于白名单**：未认证请求一律 401（含被排除端点），不向未认证调用方透露白名单结构；有效令牌访问被排除端点仍 403 且不转发。此顺序与 S01／S14 ① 的断言一致。
2. **OpenID 落盘只存哈希**：绑定、会话、配对码记录中的 OpenID 一律存 `openid_hash`（服务端 pepper 加盐 SHA-256），令牌与配对码同样只存哈希；查询、撤销、核销全部按哈希进行。代价是无法从状态文件反查明文 OpenID（运维排查需依赖家长侧记录）。
3. **一键清空在本阶段的覆盖范围**：仅覆盖 auth 状态（全部会话作废、绑定作废、配对码与限速清空）＋调用方删除虚拟数据目录文件。**备份加密、备份覆盖范围与过期清理期限尚未实现**，属正式阶段设计，未在本阶段声称通过。
4. **限速按来源键**：网关当前统一使用默认来源键（`anonymous`），未按来源 IP 细分；首版是否需要按 IP 限速待裁定。
5. **网关不提供静态文件服务**：小程序端页面资源不经网关，因此网关不承载任何前端文件分发。
6. **HTTP 连接处理**：网关在响应前先读空请求体，避免未读数据导致连接被系统中止（首轮验收中 S01/S14 曾因此出现 `WinError 10053`，修正后通过）。

## 5. 明确未执行 / 未覆盖（不得视为已验证）

- 未连接真实微信接口、未使用真实 AppSecret、未使用真实登录凭证（按授权禁止）。
- 未做 HTTPS、域名、ICP 备案与公网部署；未做任何公网暴露测试。
- 未迁移、未读取、未写入任何真实儿童数据；真实数据目录被 S13 守卫拒绝。
- 未做小程序开发者工具人工冒烟与关键路径截图（H3 未授权）。
- 未实现备份加密、备份过期清理、家长凭证校验的正式版一键清空。
- 未验证生产日志落盘与轮转的脱敏（仅验证内存日志与状态文件）。
- 未做性能、并发压测与长时间稳定性测试。

## 6. 复现方式

```powershell
Set-Location 'D:\豆包协作\仓库\doubao-team-hub\lab\english_kb'
python h_security_acceptance.py   # 期望：H2-SEC RESULT: 23/23 PASSED，退出码 0
```

脚本自建临时虚拟目录与 Mock 上游，不触碰真实数据目录，结束后自动清理。
