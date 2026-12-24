# D2-4 设计稿：真实 LLM 接入与儿童词汇边界防护

- 状态：设计稿（只设计，不写实现代码）
- 冻结基线：D2-3 已冻结 `29457705722734afff6ccc22e694eb6b675dd8bf`
- 本阶段目标：把 FakeLLM 替换为可配置的真实 LLM 服务，同时保留 D2-1/D2-2/D2-3 已冻结的知识边界校验、重写状态机、发布条件和失败保护。
- 本阶段不做：前端（D2-5）、阅读记录/作答历史（D2-6）、家长管理界面（D2-7）、听力（D2-8）、口语/发音纠正/ASR 评分、真实 LLM 工具调用或本地文件写入。

## 1. 关键原则与安全边界

1. **LLM 只负责生成内容，程序才是知识边界的裁判**：
   - 真实 LLM 的输出只允许作为 `draft_text` 与 `questions` 候选文本进入既有 `parse_and_validate_schema`；
   - `new_words`、`approved_words`、`whitelist`、`known_words` 等模型自报字段由 D2-2 严格 Schema 直接拒绝，不因接入真实模型而放宽；
   - 故事正文与三道题的题干、全部选项必须经过 `reading.check_with_whitelist` + `kb.check_text` 的完整程序校验；
   - `evidence` 必须是故事原文连续子串，正确选项必须在选项列表内；全部通过才可发布。
2. **失败不发布**：网络异常、超时、限流、服务端错误、无效 JSON、Schema 不合法、三轮内容校验仍失败，均不得写入 `reading_stories.json`；只能按既有 `failed_attempts.jsonl` 规则记录失败诊断。
3. **pending 隔离**：真实 LLM 超纲词只通过 D2-3 既有 `PendingWordStore.collect_from_failed_record()` 收集；不新增旁路，不改 `reading_pending_words.json` 结构。
4. **不修改阶段1及 D2-1/D2-3 冻结行为**：不改 `kb.py`、`training.py`、阶段1数据；不调用 `kb.add_words()` / `confirm_word()`；不改 D2-1 的白名单/属格处理；不改 D2-3 的 pending 状态机、导出协议与失败日志保护逻辑。
5. **密钥不进代码、不进日志、不进导出**：API 密钥只从环境变量读取，不写入任何仓库文件、异常消息、日志或导出 JSON。

## 2. LLM Provider / Adapter 接口设计

新增 `reading_llm.py`，提供与 `FakeLLM` 相同的调用形态，使 `ReadingEngine` 不需要感知底层是 Fake 还是真实模型。

### 2.1 统一接口

```python
class LLMProvider(Protocol):
    def generate(self, prompt: str, attempt: int) -> str: ...
```

- 返回值必须是模型生成的原始文本字符串（真实适配器返回可读文本内容；FakeLLM 保持现状返回 JSON 字符串或任意测试文本）。
- 不提供工具调用、函数调用、文件访问、Shell 执行能力；真实适配器发送请求时不带 `tools`、`functions`、`tool_choice` 字段。
- `attempt` 只用于测试观察与日志关联，Provider 不得改变重写语义；重写逻辑仍由 `ReadingEngine` 控制。
- `FakeLLM` 保留在 `reading_engine.py` 或迁移包装，接口不变，D2-2 的 `FakeLLM(responses)` 用法与测试全部保持可用。

### 2.2 首个真实适配器

首个实现采用 **OpenAI 兼容 Chat Completions 协议** 的 HTTP 适配器 `OpenAICompatibleProvider`（标准库 `socket`/`ssl`/`selectors` 非阻塞受控 HTTP 实现，不新增第三方依赖；原因见 2.3 节严格墙钟约束）：

- 配置项：`model`、`api_url`（完整 chat/completions 地址或 base_url，最终统一拼接为完整 URL）、`api_key_env`（默认 `READING_LLM_API_KEY`）、`timeout_seconds`、`total_timeout_seconds`、`max_transport_retries`、`temperature`、`max_output_tokens`。
- 读取密钥：优先读取环境变量 `api_key_env`；只保存在实例内存中，不打印、不 `repr`、不落盘。
- 请求头：`Authorization: Bearer <key>` 只存在于请求对象内；任何异常消息只包含 HTTP 状态码/类型/去敏摘要，不包含请求头、密钥、完整 prompt。
- 响应解析：从响应 JSON 中读取 `choices[0].message.content` 字符串；若返回非字符串、空字符串、包含 `tool_calls`、多 choice 异常或缺少字段，抛 `LLMResponseFormatError`，其消息只描述结构错误，不回显整个响应体。
- 仅接受 HTTP 200 响应；非 200 映射为明确异常类型（见第 5 节）；全流程 deadline 与请求预算由 2.3 节执行上下文强制约束。

### 2.3 全流程执行上下文（deadline 与请求预算的生命周期）

为在不破坏冻结 `FakeLLM(responses)` 两参数调用方式的前提下，把 `total_timeout_seconds` 与「一次生成最多 9 次 HTTP」做成可执行闭环，新增**单次生成执行上下文** `GenerationContext`（定义在 `reading_llm.py`）：

```python
@dataclass
class GenerationContext:
    deadline_monotonic: float      # time.monotonic() + total_timeout_seconds
    max_http_requests: int         # 本次生成独立预算，<= 9
    requests_used: int = 0
    started_at_monotonic: float = ...
```

- **创建顺序与时机**：`generate_story()` 开始时**先读取并通过 `_effective_max_attempts()` 校验本次实际 `max_attempts`（1–3，排除 bool）**，**再创建且仅创建一个 `GenerationContext`**（此时才计算 `max_http_requests = max_attempts * (1 + max_transport_retries)`，硬上限 9），随后才允许发生任何模型请求；初稿、重写、传输重试共用同一个上下文。`generate_story()` 结束（无论成功/异常）在 `finally` 中销毁，不跨调用复用。
- **传递方式**：使用标准库 `contextvars.ContextVar`（或在 `reading_engine.py` 最小接线中显式传入）；`OpenAICompatibleProvider` 在每次请求时读取当前上下文，不自己创建/重置上下文。`FakeLLM(responses)` 签名和行为完全不变，不读取该上下文，D2-2 测试无需修改。若 Provider 在 `generate_story()` 之外被直接调用（仅单元测试），Provider 使用显式可选参数 `context=None` 接收上下文，或在该调用内用局部 `with generation_context(...)` 作用域创建一次性上下文（预算 `1 + max_transport_retries`）；不得裸改/覆盖全局或默认上下文，不污染、不共享其他任务。
- **ContextVar Token 与预算原子性**：进入作用域时显式保存 `token = ctx_var.set(ctx)`，仅在持有该 token 的 `finally` 中调用 `ctx_var.reset(token)`，避免跨帧/嵌套误复位（使用标准库上下文管理器封装）；`check_and_consume_budget()` 在**同一把 `threading.Lock`** 内完成「检查 remaining > 0、检查 requests_used < max_http_requests、requests_used += 1」三步，防止并发/重入竞态超发请求。
- **贯穿范围**：同一上下文贯穿初稿、全部内容重写、每轮传输重试、退避等待和响应体读取全过程；内容重写不会重置 deadline，也不会重新获得 9 次预算。
- **每次 HTTP 请求前检查**：在锁内调用 `check_and_consume_budget()`：`remaining = deadline_monotonic - time.monotonic()`；若 `remaining <= 0` 立即抛 `LLMTransportError`（结构化 `error_code=deadline_exceeded`）；若 `requests_used >= max_http_requests` 立即抛 `LLMTransportError`（`error_code=request_budget_exhausted`）；两项都通过后才 `requests_used += 1`。预算在请求发出前扣减，失败重试同样消耗预算。
- **超时取值**：单次 socket 超时取 `min(timeout_seconds, remaining)`；每次重试/读取前重新计算 `remaining`，不得使用超过剩余 deadline 的超时值。
- **响应体读取阶段严格墙钟约束（不可被慢速 trickle 重置）**：普通 socket timeout 只限制单次阻塞读的无数据等待时间，服务器每次在超时前发来一小块数据即可反复重置它；每块读取前检查一次 `time.monotonic()` 也不够，因为阻塞的 `recv()` 可能超过 deadline 才返回。因此**不把 socket timeout 当作严格墙钟护栏**，也不依赖 `urllib`/`http.client` 的阻塞读取来实现总 deadline。实现采用**标准库非阻塞读取 + 绝对 deadline 轮询**（不引入第三方依赖）：
  1. 使用标准库 `socket` / `ssl` / `selectors`（或 `select.select`）实现受控 HTTP/HTTPS 读取：连接、TLS 握手、发送请求、读取状态行/响应头/响应体全部设为非阻塞，每轮 `select` 超时取 `min(remaining, 0.05s)` 这类小切片，**每轮循环开始都重新计算 `remaining = deadline_monotonic - time.monotonic()`**；`remaining <= 0` 立即关闭 socket/响应并抛 `LLMTransportError(error_code=deadline_exceeded)`。
  2. 非阻塞 `recv()` 只取当前已到达的字节后立即返回，不等待凑满 64KB 或 Content-Length；因此即使服务器持续每 0.1s 发一小块、每块间隔都远小于 socket timeout，循环也能在 deadline 到达时精确中断。
  3. 最小 HTTP/1.1 响应解析支持 HTTP(S)、状态行、响应头、Content-Length 和 chunked transfer encoding（按到达增量解码）；响应体按已读取字节累计，超过 1MB（含 chunked 解码后）立即关闭连接并抛 `LLMResponseFormatError(error_code=response_too_large)`；此分类优先于 deadline（若超限时 deadline 仍充足，不得标成 deadline_exceeded）。
  4. **DNS 解析不阻塞主流程 deadline**：不在主线程直接调用可能长时间挂起的 `socket.getaddrinfo`；在独立 daemon 线程中执行解析，主线程 `join(timeout=max(0.0, remaining))`（绝不等待超过真实 remaining，remaining<0.01s 时也不人为延长到 10ms）；`join` 返回后立即重新检查 deadline；若解析线程未完成或 `remaining <= 0`，立即放弃该结果、不建连，抛 `LLMTransportError(error_code=deadline_exceeded)`；已过期的 DNS 结果一律丢弃，不得建连；被放弃的 daemon DNS 线程即使稍后返回结果也不得再被使用（不阻塞进程退出）。解析成功后立即重新计算 remaining，已过期则不再 socket 连接。
  5. **TLS 非阻塞握手/重协商**：使用 `SSLContext.wrap_socket(..., do_handshake_on_connect=False)`；在非阻塞循环中调用 `do_handshake()`，捕获 `SSLWantReadError` 注册 `EVENT_READ`、捕获 `SSLWantWriteError` 注册 `EVENT_WRITE` 到 selector；`recv`/`send` 期间若 TLS 触发 `SSLWantReadError`/`SSLWantWriteError`（含重协商），同样按异常方向切换 selector 事件并继续循环；严禁无 remaining 校验地自旋或方向错配导致死等。每轮循环都重新检查 remaining，`remaining <= 0` 立即关闭 socket/selector 并抛 deadline_exceeded。所有路径（deadline、1MB、TLS 错误、解析错误、正常结束）在 `finally` 中关闭 socket/SSL/response/selector；不依赖 `settimeout` 动态修改（若实现中仍调用 `settimeout`，其失败按无法保证 deadline 处理，立即关闭并抛 deadline_exceeded，不得静默继续）。
  6. **无进展超时与总墙钟解耦**：单独维护 `last_progress_monotonic`，仅在连接完成、字节成功发出或有效字节读入时刷新；任何连续 `timeout_seconds` 毫秒级等待无进展按传输超时处理（`LLMTransportError`），但总耗时无论如何不得超过 `total_timeout_seconds` deadline；二者分别判定，不能用进展刷新总 deadline。
  7. **chunked 增量解码与 1MB 累计时机**：分别维护 `raw_bytes_read` 与 `decoded_bytes_read`；每解码出一个 chunk 的字节就立即累计 `decoded_bytes_read` 并检查是否 >1MB，**不等整块/整包拼完再判**；同时校验 chunk-size 行长度上限（如 64 字节）、十六进制 size 合法性、严格 CRLF 帧边界、chunk 终止 `0\r\n\r\n`；畸形 chunk（非法 size、超长 size 行、缺 CRLF、提前 EOF）立即关闭连接并抛 `LLMResponseFormatError`；`decoded_bytes_read > 1MB` 时优先抛 `LLMResponseFormatError(error_code=response_too_large)` 并关闭连接，不得被随后的 deadline 检查覆盖为 `deadline_exceeded`；1MB 分类优先于 deadline（若超限时 deadline 仍充足）。
  8. 最小 HTTP/1.1 响应解析支持 HTTP(S)、状态行、响应头、Content-Length 和 chunked transfer encoding（按到达增量解码）；不使用流式 LLM 输出，只读取完整 JSON 响应体（仍受上述硬上限约束）。
- **退避等待约束**：等待前检查剩余时间，实际等待 `min(backoff, remaining)`；若 `remaining <= 0` 或退避后已无剩余时间，立即终止，不发下一次请求、不进下一内容轮。
- **终止语义**：到达总 deadline 或请求预算耗尽即 `LLMTransportError`（结构化 `error_code`：`deadline_exceeded` / `request_budget_exhausted`），按第 5/8 节写带 `failure_id` 的失败日志（若可），不进入下一内容轮重写、不发布故事；若前面轮次已有有效超纲词证据，只收集这些既有证据。
- **任务隔离**：`ContextVar` 的值按线程/异步任务隔离且每次 `generate_story` 重新 `set(token)` + `finally reset(token)`，不同 `generate_story` 调用（即使同一进程顺序或并发执行）不共享 deadline、不共享计数器。

## 3. 模型配置与密钥管理

新增非敏感配置模板 `reading_llm_config.example.json`（仓库中可存在，无密钥）与本地运行时配置 `reading_llm_config.json`（加入 `.gitignore` 或不提交）：

```json
{
  "schema_version": 1,
  "enabled": false,
  "provider": "openai_compatible",
  "model": "replace-with-model-name",
  "api_url": "https://example.invalid/v1/chat/completions",
  "api_key_env": "READING_LLM_API_KEY",
  "timeout_seconds": 30,
  "total_timeout_seconds": 120,
  "max_transport_retries": 1,
  "temperature": 0.4,
  "max_output_tokens": 800
}
```

配置校验（加载时集中执行，非法配置在发起网络请求前抛 `LLMConfigError` / `ReadingDataError`）：

- `schema_version == 1` 且排除 `bool`；
- `provider` 仅允许 `openai_compatible`（第一版只接一个真实适配器，接口保持可替换）；
- `model` 非空字符串；
- `api_url` 为 `https://` URL；仅允许 `http://127.0.0.1` / `http://localhost` 作为本机 mock 测试例外，其他非 HTTPS 远端地址一律拒收；
- `api_key_env` 为非空字符串，且值本身不得看起来像密钥（不强制格式，只约定它存的是环境变量名，不是密钥本体）；
- `timeout_seconds` 为 1–120 的整数/数字（排除 `bool`）；
- `total_timeout_seconds` 为 10–300 且不小于 `timeout_seconds` 的整数/数字（排除 `bool`），作为单次生成全流程墙钟护栏；
- `max_transport_retries` 为 0–2 的整数（排除 `bool`）；
- `temperature` 为 0–2 的数字（排除 `bool`）；
- `max_output_tokens` 为 64–4000 的整数（排除 `bool`）；
- 必需环境变量缺失时，在 `generate()` 前抛 `LLMConfigError`，不尝试匿名请求；日志与界面只提示变量名，不提示任何密钥片段；
- 禁止把密钥写进 `reading_llm_config.json`、Git、测试代码、环境变量转储或任何导出文件；验收脚本用假环境变量名与本地 mock server 测试。

## 4. 真实 LLM 输出格式与严格解析

真实模型输出与 FakeLLM 共用 D2-2 冻结的严格解析器：

1. `OpenAICompatibleProvider.generate()` 只负责取回 `content` 字符串；
2. `ReadingEngine.generate_story()` 将该字符串交给既有 `parse_and_validate_schema(raw)`；
3. 仅允许顶层键 `draft_text`、`questions`；每题仅允许 `question`、`options`、`correct_option`、`evidence`；出现 `new_words` 等任何额外键直接判 Schema 失败；
4. JSON 解析采用严格 `json.loads`（不剥离 Markdown 代码围栏、不做猜测式提取、不自动修复），代码围栏/前后解释文字均按非法 JSON 记录并进入重写；
5. 后续 D2-2 校验不变：故事 50–100 词、恰 3 题、每题恰 3 个互异非空选项、正确选项在选项内、evidence 原文连续子串、白名单专名遮蔽与超纲词/语法边界检查。

## 5. D2-2 状态机接入方式

- `ReadingEngine.__init__(..., llm)` 保持不变：传入实现 `.generate(prompt, attempt)` 的对象即可；FakeLLM 与真实 Provider 可互换。
- `generate_story(scene_id, story_id=None, pending_store=None)` 保持 D2-2/D2-3 流程：
  1. 先读取 `max_attempts` 并经 `_effective_max_attempts()` 强制为 1–3（排除 bool，D2-2 冻结）；
2. 再创建本次唯一 `GenerationContext`（deadline + 请求预算计数器，按已校验的 `max_attempts` 计算 `max_http_requests`，见 2.3 节），确保在任何模型请求发生前完成上下文创建；贯穿后续全部轮次；
3. 最多 3 轮内容生成（初稿 + 最多 2 次重写）；每轮调用 `llm.generate(prompt, attempt)`，不每轮新建上下文、不重置 deadline/预算；
4. 解析 Schema + 完整校验；全部通过才按 `story_id#v{n}` 不可覆盖发布；
5. 校验失败时用 `build_rewrite_prompt` 带超纲词/语法/超纲题证据构造重写 prompt，整篇重新检查；
6. 3 轮仍失败：写 `failed_attempts.jsonl`（带 `failure_id`，经 `reading_pending.append_failed_attempt`）；若传入 `pending_store`，通过 `collect_from_failed_record()` 收集程序发现的超纲词；不写故事库；
7. 成功路径不写 pending、不写失败日志；`generate_story()` 结束无论成功/异常在 `finally` 销毁本次上下文。
- **Provider 异常接入**：`LLMProviderError` 分两类：
  - `LLMTransportError`（超时、网络失败、限流/5xx 在 transport 重试耗尽后）：不伪造模型输出，不进入内容重写；立即终止本次生成，记录可读失败日志（`type=failed_generation`，`failure_id`，`attempts` 含已发生的轮次及一条 `llm_transport` 错误摘要），不发布故事；若传了 `pending_store`，只收集前面轮次程序已产生的有效超纲词证据，不凭空造词；
  - 无效 JSON / Schema 错误 / 内容超纲属于内容错误，继续按 D2-2 最多 3 轮内容重写处理，不因真实模型输出格式差而放宽。
- 兼容性：D2-2 的 FakeLLM 14 项测试、D2-3 的 17 项测试与阶段回归必须全部保持通过。

## 6. 超纲词校验与重写机制

- 继续使用 `reading.check_with_whitelist(kb, text, glossary, scene_id)` 作为唯一边界校验入口：
  - 专名只允许由 `scene_glossary.json` 注入的 `allowed_names`（含 `'s` / `s'` 属格）；LLM 不得自报白名单；
  - 正文、题干、每个选项全部单独检查；
  - `unknown_words`、`grammar_flags` 按 D2-2 既有结构记录；
- 重写 prompt 继续由 `build_rewrite_prompt` 生成，必须包含超纲词、原句证据、超纲语法与题目超纲证据；
- 最多两次重写由 `_effective_max_attempts()` 和循环上限控制，不因 Provider 内部重试而增加内容轮次；真实模型两轮重写仍失败即写入失败日志，不发布。
- 失败草稿收集严格沿用 D2-3：只收集 `unknown_words`/`question_boundary`/`option_boundary`/`answer_option_boundary` 中带有效 `word` 与 `sentence` 且原句在原始 `text` 中的证据；`grammar_flags`/schema/word_count/structure 不收集；`story_version=null`；完整单词边界匹配。

## 7. 超时、限流、重试与错误处理

### 7.1 错误分类

| 类型 | 触发 | 处理 |
|---|---|---|
| `LLMConfigError` | 配置非法、环境变量缺失 | 生成前报错，不发请求、不写故事库；调用方可直接修正配置 |
| `LLMTransportError` | 连接失败、DNS、超时、429、5xx | 在 `max_transport_retries` 内按小退避重试；耗尽后终止生成、写失败日志、不发布 |
| `LLMResponseFormatError` | HTTP 200 但响应结构不合法、`content` 非字符串/空、存在 `tool_calls` | 视为一次内容失败（不给模型猜测式修补），由内容状态机决定是否重写，最多 3 轮 |
| `LLMRequestError`（4xx 除 429） | 鉴权失败、参数错误、模型名不存在 | 不重试，立即终止，不写故事库；错误消息不含密钥和完整请求体 |

### 7.2 有界重试（防无限循环）

- 内容轮次硬上限：`max_attempts` 最多 3（D2-2 冻结）；
- 传输重试硬上限：`max_transport_retries` 最多 2（每次内容轮最多 1+2=3 次 HTTP 请求）；
- **预算生命周期**：每次 `generate_story()` 创建一个独立 `GenerationContext`（2.3 节），预算 `max_attempts × (1 + max_transport_retries)`（最多 9 次 HTTP），在初稿/重写/传输重试间持续累计；一次生成最多 9 次，调用结束销毁，任务间隔离，不重置、不共享；
- **全流程 deadline**：同一 `GenerationContext.deadline_monotonic = time.monotonic() + total_timeout_seconds`，每次发请求、退避等待、响应体循环读取前都检查；socket timeout 取 `min(timeout_seconds, remaining)`，响应读取阶段仍受总 deadline 约束；到达 deadline 立即终止；
- 请求预算耗尽或到达 deadline 立即终止：不进入下一内容轮、不发布故事，按失败日志规则处理（若前面轮次已有有效超纲词证据，只收集既有证据）；
- 仅在当前内容轮内对超时/连接重置/429/5xx 做有限退避（0.5s、1s 上限且不超过剩余 deadline；测试可注入零等待）；4xx 鉴权/参数错误不重试；
- **传输重试与内容重写不耦合**：非法 JSON/超纲等内容错误计入当前内容轮（0/1/2）；某轮传输重试耗尽、deadline 到期或预算耗尽则直接终止，不进入下一内容轮重写；一次 429/5xx 耗尽后不得触发新一轮内容生成；
- 每次重试与失败只记录去敏错误类别/状态码/耗时（可选），不记录密钥、Authorization header、完整 prompt 或完整模型响应。

### 7.3 超时与资源保护

- 每次 HTTP 请求在连接/发送/读响应各阶段都以非阻塞轮询 + `min(remaining, 小切片)` 实现绝对 deadline 中断，见 2.3 节；普通 socket timeout 不能单独保证总墙钟上限，不采用阻塞 `urlopen` 读取响应体；
- 响应体 1 MB 上限在**非阻塞增量读取阶段按字节硬截断**（逐块取已到达字节、每轮检查剩余 deadline；chunked 按解码后字节立即累计并检查上限；读满 1MB 仍有后续即中止并抛 `LLMResponseFormatError(error_code=response_too_large)`，不把整包先读进内存；deadline 到达抛 `LLMTransportError(deadline_exceeded)`）；DNS 在 daemon 线程中按 remaining join，TLS 握手/重协商按 SSLWantRead/Write 切换 selector 事件，详见 2.3 节；所有异常路径在 `finally` 关闭 socket/response/selector；
- 不使用流式输出（第一版简化实现，降低部分输出与失败恢复复杂度）。

## 8. 成本控制与请求日志

- 通过 `max_output_tokens`、`timeout_seconds`、`total_timeout_seconds`、`max_transport_retries`、`max_attempts ≤ 3` 做硬上限控制；默认 `max_output_tokens=800`、`temperature=0.4`；
- 记录最小化运行日志（可选）：时间、provider、model、attempt、HTTP 状态、耗时、是否成功；**不记录** API 密钥、Authorization 头、完整 prompt、完整模型原始响应；
- 失败日志沿用 D2-2/D2-3 的 `raw_response_preview` 截断策略，但必须**先脱敏、再截断到 1000 字符**：
  - 先对文本执行正则脱敏：移除/替换 `Bearer <...>`、`sk-...`、`api_key=...`、`key=...`、`token=...` 等疑似密钥串，并去除控制字符；
  - 若配置的密钥字符串出现在文本中，一律替换为 `[REDACTED]`；
  - 异常消息禁止直接拼接 config 字典、请求头、响应头或完整响应体；仅保留错误类别、HTTP 状态码和脱敏摘要；
  - 该脱敏规则同时适用于异常消息、失败日志 `raw_response_preview` 与任何运行日志；
- **pending 收集顺序与幂等**：`ReadingEngine` 失败路径必须先生成带唯一 `failure_id` 的完整记录并通过 `append_failed_attempt` 成功落盘，之后才可调用 D2-3 `pending_store.collect_from_failed_record(record)`；同一 `failure_id` 的失败记录重放时，由 D2-3 既有来源四元组 `(story_id, story_version, source_type, source_sentence)` 去重保证幂等（不新增来源、不改 `updated_at`、不膨胀 pending）；D2-4 不修改冻结的 `reading_pending.py`；
- 真实模型 gated 抽样报告固定记录：`model`、`prompt_version`、`attempts_used`、`fail_reason`（脱敏），便于跨模型比较超纲率与稳定性；
- 不把 token 用量写入阶段1数据或导出文件；若 Provider 返回 usage，仅可作为调试指标保留在内存/可选脱敏日志，不进 `reading_stories.json` / `reading_pending_words.json` / `reading_kb_export.json`。

## 9. 测试方案与验收标准

### 9.1 单元/模拟测试（默认不联网、不需要真实密钥）

1. Provider 接口隔离：FakeLLM 与 `OpenAICompatibleProvider` 均可注入 `ReadingEngine`；用相同响应序列得到一致结果；
2. 配置校验：缺环境变量、非法 URL、`bool` 冒充 int、超范围 timeout/retries/tokens 等全部在发请求前报错；
3. 密钥安全：不出现于异常消息、日志、配置模板、导出文件；异常响应体脱敏；请求头不落盘；
4. 网络异常：mock server/传输层覆盖超时、429、500、连接失败；重试次数有上限且不无限循环；耗尽后不发布、失败日志可读；
5. 4xx 鉴权/参数错误不重试、立即终止、不发布；
6. 响应解析：合法 JSON 成功发布；非法 JSON、Markdown 围栏、缺字段、额外字段（`new_words` 等）、`tool_calls` 均被拒绝并按内容失败处理；
7. 边界与重写：mock 真实模型响应依次含超纲词/语法/题目超纲，验证最多 2 次重写、整篇重检、三轮失败只写日志并可选收集 pending、不发布；
8. 密钥与错误体脱敏：mock 401/500 响应体回显 `sk-test-secret`、`Bearer xxx`、`key=...` 等，断言异常消息、日志、`raw_response_preview` 与导出均无明文；
9. 超限响应硬截断：mock 超大 JSON 响应（>1MB），断言读取阶段即中止、不发布故事；
10. 重试预算与 429 终止：mock 429 重试耗尽后直接终止、总请求数不超过预算、不进入下一轮重写、写带 `failure_id` 日志、KB/阶段1零改动；
11. 失败记录重放幂等：同一 `failure_id`/同一失败记录调用两次 `collect_from_failed_record`，pending 条目与 sources 不重复膨胀、`updated_at` 不变；
12. 协议校验：非 localhost 的 `http://` 远端 api_url 在配置/调用前拒绝；
13. **全流程 deadline**：mock 每次响应/读取故意拖延，验证 `generate_story()` 总耗时受 `total_timeout_seconds` 约束（含响应体分段读取阶段），到期即终止、不进下一轮重写、不发布、写失败日志；
14. **请求预算生命周期与任务隔离**：验证一次 `generate_story()` 跨初稿+重写+429/5xx 重试累计请求数不超过 9；预算耗尽不再发请求、不进下一内容轮；连续两次调用各自获得独立预算、互不串用，`ContextVar` 在 `finally` 复位；直接调用 Provider 不污染引擎上下文；
15. **FakeLLM 兼容**：`FakeLLM(responses)` 两参数调用方式与 D2-2 全部 14 项测试保持不变，D2-4 不要求 FakeLLM 读取 deadline/上下文；
15a. **并发/重入与失败兜底**：多线程并发调用验证 `check_and_consume_budget` 不超发、每任务独立预算；嵌套 `generation_context` 使用独立 token 互不误复位；mock 极端不支持非阻塞读取/模拟 `settimeout` 失败时立即关闭连接抛 `deadline_exceeded` 而不是继续挂起；读流中途触发 1MB 且 remaining 充足时断言 `response_too_large` 而非 `deadline_exceeded`；
15b. **慢速持续发送严格墙钟测试**：mock 服务器每隔远小于 `timeout_seconds` 的间隔发送一小块响应数据（例如每 0.1s 发 10 字节），持续总时长远超 `total_timeout_seconds`；断言客户端在总 deadline 到达后立即中止（实际结束时间 <= total_timeout_seconds + 0.5s 调度容差）、关闭连接、不等待完整响应、不发布故事、不进入下一内容轮，`failure_id` 写入失败日志且错误分类为 `deadline_exceeded`；同时验证 deadline 到达前已收到部分数据但未集齐 1MB 的慢速流不会被误判 `response_too_large`；
15c. **DNS/TLS/chunked 边界**：mock 挂起 DNS 时验证按 remaining 放弃并抛 deadline_exceeded；mock TLS 握手阶段分别触发 SSLWantRead/SSLWantWrite 验证 selector 方向切换且不死等；mock chunked 畸形流（非法大小、超长 size 行、缺 CRLF、提前 EOF）验证 `LLMResponseFormatError`；mock 慢速 chunked 增量解码超过 1MB 时立即抛 `response_too_large` 且不被 deadline 覆盖；
16. 完整回归：D2-1 17/17、D2-2 14/14、D2-3 17/17、S1–S3、阶段2阶段1 19/19、阶段1 12/12、test_kb 30 OK。

### 9.2 真实模型人工抽样验收（由用户在本地提供密钥后执行）

由环境变量 `READING_LLM_LIVE_TEST=1` + `READING_LLM_API_KEY` 显式开启，输出只写独立临时目录/验收报告，不进仓库密钥、不污染正式数据；至少覆盖：

- 正常故事：一次生成合格并发布 `story#v1`；
- 专名：正确使用场景白名单专名（含属格）通过；非白名单大写专名被拒并进入重写/失败记录；
- 超纲词：出现超纲词时被程序检测、带证据重写；两轮重写仍失败不发布，失败日志与 pending 收集符合 D2-3；
- 题目质量：题干/选项/正确答案/evidence 全部过边界与原文子串校验；
- 连续重写失败：三次均不合格或传输失败时，故事库不新增、失败日志带 `failure_id`，无半成品。

验收项对应 GPT 表格：接口隔离、输出格式、知识边界、自动重写、失败保护、pending 隔离、异常处理、安全性、回归、真实模型抽样，全部满足才可冻结 D2-4。

## 10. 文件变更清单与明确禁止修改范围

| 文件 | 类型 | 职责 |
|---|---|---|
| `reading_llm.py` | 新增 | `LLMProvider` 接口、配置校验、`GenerationContext`/ContextVar 执行上下文、`LLMConfigError`/`LLMTransportError`/`LLMResponseFormatError`、`OpenAICompatibleProvider`、密钥/日志脱敏工具 |
| `reading_llm_config.example.json` | 新增 | 非敏感配置模板（不含密钥；`enabled=false`） |
| `reading_engine.py` | 最小修改 | 在 `generate_story()` 首尾创建/清理单次 `GenerationContext` 并接入 Provider 异常处理与脱敏预览；保持 D2-2/D2-3 状态机与校验规则不变；FakeLLM 兼容 |
| `acceptance_d2_4.py` | 新增 | D2-4 模拟/单元验收（默认不联网）；含真实模型 gated 抽样入口说明 |
| `D2-4_DESIGN.md` | 新增（本文件） | 设计稿 |
| `reading_llm_config.json`（可选本地配置） | 不提交 | 本地运行时非敏感配置；`.gitignore` 排除或仅本地存在 |

**不修改**：`kb.py`、`training.py`、阶段1数据文件（`training_config.json`、`training_meanings.json`、`samples_step2/progress.json`、`samples_step2/practice_log.jsonl` 等）、`reading.py` 白名单与属格逻辑、D2-1/D2-2/D2-3 已冻结测试与数据格式；不新增真实 LLM 工具调用；不写前端。

## 11. 分步实施计划（每步独立固定 SHA，GPT 审查后进入下一步）

- **D2-4-S1（Provider 接口与配置）**：新增 `reading_llm.py` 接口、配置加载与校验、配置模板、错误类型与脱敏工具；不改网络请求；附配置/接口单测。
- **D2-4-S2（真实 LLM 适配器与输出解析）**：实现 `OpenAICompatibleProvider`（HTTP/响应提取/超时/有限重试/错误映射/响应大小限制），严格输出解析沿用 D2-2；用本地 mock server 测试，不需要真实密钥。
- **D2-4-S3（状态机衔接、异常处理与知识边界防护）**：`ReadingEngine` 接入 Provider 异常与脱敏预览；保持三轮内容重写、成功发布、失败日志、pending 收集；补模拟端到端测试与全量回归。
- **D2-4-S4（完整验收与真实模型抽样）**：`acceptance_d2_4.py` 全量模拟验收 + 在用户本地密钥下执行真实模型人工抽样，提交报告与固定 SHA，GPT 最终审核冻结。

## 12. 待 Gemini 二审重点

1. LLM 是否可能绕过知识边界校验（含 Schema 投毒、白名单自报、题干/选项遗漏、evidence 伪造）；
2. 模型输出是否可能污染 KB 或 pending（含失败日志/预览/导出）；
3. 重试是否可能无限循环或成本失控（内容轮次与传输重试边界）；
4. 网络异常/格式异常是否可能发布不完整故事；
5. 密钥是否可能泄露；
6. 是否存在不必要的复杂化。

## 13. Gemini 二审意见落实（2026-12-24）

Gemini 二审裁定：有条件通过，提出 2 项必须修改项，均已落入本稿：

1. **锁死传输重试与内容重写耦合边界 + 成本护栏**：
   - 全流程总请求预算硬上限 = 9 次 HTTP（独立预算计数器）；
   - 新增 `total_timeout_seconds`（10–300 且 ≥ 单次 timeout）作为单次生成墙钟护栏；
   - 429/5xx 退避有上限；某轮传输重试耗尽直接终止，不进入下一内容轮；非法 JSON/超纲计入内容轮；
   - `api_url` 强制 `https://`，仅 `127.0.0.1`/`localhost` 本机 mock 例外（已写入第 3、7 节）。
2. **补齐日志脱敏与 pending 重放幂等**：
   - `raw_response_preview` 与异常消息先正则脱敏（Bearer/sk-/key=/token= 及控制字符）再截断 1000 字；异常不拼 config/请求头；
   - 失败路径先落盘带 `failure_id` 的完整日志，再经 D2-3 既有 `collect_from_failed_record` 收集；同一 `failure_id`/失败记录重放由既有来源四元组去重保证幂等，不改冻结 `reading_pending.py`（已写入第 8 节）。

非阻断建议也已纳入：响应体 1MB 在流读取阶段按字节硬截断；真实模型 gated 抽样记录 `model`、`prompt_version`、`attempts_used`、`fail_reason`；新增 5 项对应黑盒测试（第 9.1 节第 8–12 项）。

## 14. GPT 终审补充修订（2026-12-24）

GPT 对固定 SHA `6673e76a8b1e350586df893c6ce696eafc9cb0d6` 的审查结论：整体设计方向和 Gemini 两项修订通过，但正式冻结前有 1 项阻断缺口——**全流程超时护栏与 9 次请求预算缺少可执行的生命周期/传递机制**。已按以下要求补入第 2.3、5、7.2、7.3、9.1 节：

1. 每次 `generate_story()` 开始时建立唯一的 `GenerationContext`（`time.monotonic()` 截止时间 `deadline` + 独立 HTTP 请求预算计数器 `requests_used/max_http_requests`），结束在 `finally` 销毁；
2. deadline 和预算通过 `contextvars.ContextVar` 贯穿初稿、内容重写、传输重试、退避等待及响应体读取全过程；任务间隔离，不重置、不共享；
3. 每次请求前检查 `remaining > 0` 且预算未耗尽，socket 超时取 `min(timeout_seconds, remaining)`；响应体逐块读取前检查 deadline 并关闭连接，不能仅依赖单次 `urlopen` timeout；
4. 退避等待不超过剩余 deadline；总 deadline 到期或预算耗尽立即终止，不进入下一内容轮、不发布故事，按失败日志规则处理（仅可收集此前已有有效超纲词证据）；
5. 保持 `FakeLLM(responses)` 原有两参数调用方式与 D2-2 测试兼容：FakeLLM 不读取上下文，`ReadingEngine.generate_story()` 签名不变，仅在 `reading_engine.py` 最小接线；
6. 第 9.1 节新增 deadline、预算生命周期/任务隔离、FakeLLM 兼容共 3 项测试（第 13–15 项）。

本补充仅修改设计稿；提交新固定 SHA 后交 Gemini 仅做此项专项复核，再交 GPT 确认正式冻结，随后按 S1→S2→S3→S4 连续推进。

## 15. Gemini 专项复核与落实（2026-12-24）

Gemini 对补充稿（SHA `0859b7e0b17136a646f104d3dea4ffe7d49a0d86`）专项复核：有条件通过，认为 deadline/预算/分段读流/退避/finally 复位已形成闭环，补 2 项工程细节后可通过：

1. **ContextVar token 与计数原子性**：显式保存 `token = ctx_var.set(ctx)`，在 `finally` 中只 reset 自己持有的 token；`check_and_consume_budget()` 在同一把 `threading.Lock` 内原子完成检查 `remaining > 0`、检查 `requests_used < max_http_requests`、`requests_used += 1`；Provider 直接调用用显式可选 `context=None` 或局部 `with` 作用域，不裸改全局上下文。已写入 2.3 节。
2. **`sock.settimeout` 失败降级与流关闭兜底**：底层 socket 不支持动态改超时或 `settimeout` 抛 `OSError`/`ValueError` 时不得静默继续，立即关闭响应/连接并抛 `LLMTransportError(deadline_exceeded)`；任何 deadline_exceeded、1MB 截断、解析异常都在 `finally`/上下文管理器关闭 response 与连接。已写入 2.3、7.3 节。

非阻断建议已吸收：`GenerationContext`/异常带结构化 `error_code`（`deadline_exceeded`、`request_budget_exhausted`、`response_too_large`）；新增并发/重入、`settimeout` 失败、1MB 截断不误标 deadline 的测试（第 9.1 节第 15a 项）。本稿提交新固定 SHA 后交 GPT 确认正式冻结设计。

## 16. GPT 第二轮复审与慢速流严格墙钟修订（2026-12-24）

GPT 对 SHA `70c7b185315ed160cd0390b98e17fff2347cc164` 复审：主体通过，仅剩一个阻断项——**持续慢速 trickle 场景下普通 socket timeout 会被反复重置，不能证明严格墙钟 deadline**；分块前检查也不够，因为阻塞 `recv()` 可能晚于 deadline 才返回。已修订：

1. 明确普通 socket timeout 只限制单次阻塞读的无数据等待时间，可能被持续缓慢到达的数据反复重置，不再把它当严格墙钟护栏；
2. 第 2.3/7.3 节改为标准库非阻塞 `socket`/`ssl`/`selectors` 轮询 + 绝对 deadline：连接、TLS 握手、发送、读状态行/响应头/响应体全程非阻塞，每轮 `select` 超时取 `min(remaining, 小切片)` 并重算 `monotonic`，`remaining<=0` 立即关闭 socket/响应并抛 `LLMTransportError(deadline_exceeded)`；非阻塞 `recv()` 只取当前到达字节立即返回，不等待凑满 64KB/Content-Length；最小 HTTP/1.1 响应解析支持 Content-Length 与 chunked；1MB 硬截断/`response_too_large` 分类优先于 deadline；DNS 解析前后检查 deadline；所有路径 `finally` 关闭 socket/response/selector；连接或读取连续 `timeout_seconds` 无进展按传输超时处理，但总耗时始终不超过 deadline；
3. 第 9.1 节新增 15b：mock 服务器每 0.1s 发 10 字节、间隔远小于 `timeout_seconds`、总时长超过 `total_timeout_seconds`，断言总 deadline 到达即中止、关闭连接、不发布、不进下一内容轮、失败日志带 `failure_id` 且错误分类 `deadline_exceeded`；部分数据未满 1MB 不误判 `response_too_large`；
4. 保留：1MB 截断分类、FakeLLM 兼容、GenerationContext、9 次预算、ContextVar token、锁内原子扣减及其余设计不变。

## 17. Gemini 慢速流专项复核与落实（2026-12-24）

Gemini 对 SHA `1c05390534273bb2c9a10af95fbd48aaa02dd89d` 的专项复核：有条件通过，认为非阻塞 socket/ssl/selectors + min(remaining, 0.05s) 轮询明显优于普通 socket timeout，但需补 2 项阻断细节，已全部写入 2.3、7.3、9.1：

1. **封堵 DNS 与 SSL 握手/重协商盲区**：DNS 改为独立 daemon 线程执行 + 主线程按 remaining `join`，超时/过期立即放弃（不建连、抛 deadline_exceeded），返回结果作废；TLS 用 `do_handshake_on_connect=False` 非阻塞握手，`SSLWantReadError`/`SSLWantWriteError` 分别注册 `EVENT_READ`/`EVENT_WRITE`，recv/send 期间重协商同样按异常方向切换 selector，每轮检查 remaining，禁止无校验自旋或方向错配。（注：Gemini 建议文字里的 `do_handshake_through_buf=False` 并非 Python 标准参数名，实现按标准库 `do_handshake_on_connect=False` + 显式 `do_handshake()` 执行。）
2. **chunked 增量边界与 1MB 累计时机**：独立 `raw_bytes_read`/`decoded_bytes_read`，每解码出 chunk 字节立即累计并检查 >1MB，不等整包拼完；校验 chunk-size 行长度上限、十六进制合法性、CRLF 帧边界、终止块、提前 EOF；畸形流抛 `LLMResponseFormatError`；超 1MB 优先抛 `response_too_large` 并关闭连接，不被随后 deadline 覆盖。

非阻断建议也纳入：`last_progress_monotonic` 与 `deadline_monotonic` 双线判定（无进展 `timeout_seconds` 与总 deadline 解耦）；15b 断言实际耗时 <= total_timeout_seconds + 0.5s 调度容差；新增 15c 覆盖 DNS 挂起、TLS 握手 WantRead/WantWrite、畸形 chunked、慢速 chunked 超 1MB。提交新固定 SHA 后交 GPT 确认 D2-4 设计正式冻结。

## 18. GPT 第三轮复审的两处一致性修正（2026-12-24）

GPT 对 SHA `610a69536b4cd54d79247c3ba0c7e281847c77a6` 复审：慢速流严格墙钟方案通过，仅剩两处执行顺序/时间一致性修正，已改：

1. **GenerationContext 创建顺序**：第 5 节已改为第 1 步先读取并通过 `_effective_max_attempts()` 校验 `max_attempts`；第 2 步再创建本次唯一 `GenerationContext` 并按实际 `max_attempts` 计算 `max_http_requests`；第 3 步才进入初稿生成；上下文贯穿全部内容轮次与传输重试，结束 `finally` 销毁，且保证在任何模型请求前创建。第 2.3 节同步写明该创建顺序。
2. **DNS join 不延长 deadline**：第 2.3 节 `join(timeout=max(0.01, remaining))` 已改为 `join(timeout=max(0.0, remaining))`（不等待超过真实 remaining，剩余不足 10ms 也不人为延长），join 返回后立即重查 deadline；未完成或已过期一律丢弃结果、不建连并抛 `deadline_exceeded`。

范围：仅修改 `D2-4_DESIGN.md`，未写实现代码，其他设计不变。