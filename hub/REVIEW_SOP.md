# 审查闭环 SOP（网页版 AI 审代码）

目标：本地写/改代码 → 让网页版审查方读到**原装文件** → 拿到行号级意见 → 落地 → 自证 → 推送。

## 一、四环与责任

| 环节 | 谁做 | 具体动作 |
|---|---|---|
| ① 落盘 | 执行端（豆包） | 写文件到 `demo/`，`git commit`，留痕可回溯 |
| ② 过桥 | 执行端 | **把文件当附件上传**给审查方，不粘贴、不给链接 |
| ③ 审查 | 网页版 AI | 按固定格式给意见：行号 / 问题 / 改法 / 理由 |
| ④ 执行 | 执行端 | 读回复 → 改文件 → `python test_top_words.py` → 推送 |

## 二、通道选择（唯一硬规则）

优先级：**附件上传 > 链接 >> 粘贴正文（禁用）**

### 两条通道的实测差异（按需选）

| | 附件上传 | 链接（secret gist） |
|---|---|---|
| 谁可用 | GPT ✅、Gemini ✅ | GPT ✅、Gemini ❌（回"打不开"） |
| 额度 | 有每日限额（GPT 免费版会耗尽） | 不占额度 |
| 行号准确性 | ✅ 准（与磁盘一致） | ❌ 会偏移（实测 gist HTML 页 +2 行） |
| 代码暴露 | 无 | 公网可读（知道链接即可看），审完必须删 |

- **链接只认 `gist.github.com/用户/ID` 这种 HTML 页**；`gist.githubusercontent.com` 的 raw 纯文本链接 GPT 也"打不开"。raw 准、HTML 页会偏行号，但能用的只有 HTML 页。
- 用链接通道时，必须要求它**在改法里引用被改的那行原文**，我按原文片段定位，不能只信它给的行号。
- secret gist 用完立即 `DELETE /gists/{id}`，并复查 API 与网页都 404。

### 公开镜像仓库（推荐给 GPT，支持整个项目结构）

比 gist 更好的一档：把要审的代码提交到公开仓库 `moyuqingjiao-tech/doubao-review-mirror`，把 `blob/main/...` 链接发给 GPT。

- 优点：不占附件额度；能放多文件、目录、README，GPT 能看到项目结构；每个文件单独出链接。
- 前提：仓库必须**公开**，私有库 GPT 拿不到（需登录）。审完的敏感代码要清掉。
- 发布用 `python tools/publish_mirror.py <目录> --target <仓库内路径>`：复制 → 提交 → 推送 → 直接打印每个文件的 blob 链接。推送失败会自动回滚本地提交，不会留下"本地有、远端没有"的脏状态（已用 pre-push 钩子注入失败验证：本地 HEAD 未变、工作区干净、远端未动）。
- **目录页（tree URL）AI 打不开**，只回"打不开"；只能给单个文件的 blob 链接，一次可以给多个，它会逐个读。
- **致命坑：行号不可信。** GPT 读 GitHub 页面与读 gist 页面都会给出错误行号，且偏移量不固定（实测同一文件里 +2 与 +1 并存）。它报的"第 14 行"实际是第 12 行，"第 40 行"实际是第 39 行。

因此链接通道的落地规则：

1. 指令里要求它**引用被改那一行的原文**，而不是只给行号；
2. 拿到原文后用 `python tools/find_line.py "<原文片段>" demo/top_words.py` 反查真实行号；
3. 按反查结果改，绝不按它报的行号改。

- **附件上传（默认）**：文件字节直达模型上下文，零转写。
- **链接**：仅当审查方确认能打开时使用。免费版 Gemini 对 secret gist（匿名可读 HTTP 200）仍回"打不开"，链接通道对它不可用。
- **粘贴正文：禁止**。富文本编辑器会压平换行、断开单词，导致假语法错误（`import reimport sys`、`counts.get(wo rd, 0)`），白耗审查轮次。

## 三、浏览器操作参数（实测有效，换会话可直接照抄）

1. 文件入口：`input[type="file"]` 的 **index 0**（`accept` 空、`multiple: true`，可一次传多个文件）。
   - index 1 是 `image/*` 图片专用，index 2 是单文件，都不要用来传代码。
2. 上传后可读输入框区域文本确认，应出现 `top_words.py`、`test_top_words.py` 两个附件名。
3. 发送指令：系统剪贴板与 `typeText` 在该页无效。有效路径：
   `document.execCommand('insertText', false, 指令)` → `pressKey('Space')` → `pressKey('Enter')`。
4. 读取回复：`message-content` / `.model-response-text` 选择器返回空，改用 `document.body.innerText` 取尾部。
5. 验证"读到的是原件"：看它报出的**行号与内容能否对上磁盘真实文件**。行号吻合即通道可信；若报出不存在的语法错误，立即判定为传输失真。

### ChatGPT 网页版（免费版可用，实测通过）

- 附件入口：`input[type="file"]` 共 4 个，代码文件用 **index 3**（`accept` 空、`multiple: true`）；index 0/1/2 都是图片/视频专用。需先点加号按钮（`button[aria-label="添加文件等内容"]`）把菜单撑开，input 才会出现在 DOM 里。
- 输入框是 **ProseMirror 的 contenteditable**，没有 `<textarea>`。填字用 `document.execCommand('insertText', false, 文本)`，然后 `pressKey('Enter')` 发送。
- 读回复：`article`、`[data-message-author-role]`、`.markdown` 全部取不到，改用 `document.body.innerText` 定位关键词截取。
- 页面偶尔报"正在加载个人资料"，但账号仍可用；**真正判断可用性的方法是**在页面里 `fetch('/backend-api/me')`，返回 200 才算通，超时即不可用（界面可能由缓存撑起来，看着像正常）。
- **免费版有每日附件额度**，用完会提示"今天的文件附件额度已用完"，当天不能再传文件；与会员、API 无关，次日重置。

## 四、投喂指令模板

```
附件是磁盘上的两个原始文件：<文件名>，未经任何转写。请审它们：
1) 上轮提出的 N 条是否已解决；
2) 还能不能找出会出错的问题，最多 2 条。
格式：行号 / 问题 / 改法 / 理由，简短，不要复述代码。
```

## 五、每轮自证（推之前必须全绿）

```powershell
cd D:\豆包协作\仓库\doubao-team-hub\demo
python -c "import py_compile; py_compile.compile('top_words.py', doraise=True); py_compile.compile('test_top_words.py', doraise=True); print('OK')"
python test_top_words.py
'apple banana apple cherry apple banana date' | python top_words.py -n 2
```

或直接跑：`pwsh -NoProfile -File tools\verify.ps1`（退出码 0 才允许推送）

> 脚本必须保持**纯 ASCII**：Windows PowerShell 5.1 会把无 BOM 的 UTF-8 当 ANSI 读，中文会变乱码并让退出码失真。
> 已实测：pwsh 7 与 PowerShell 5.1 均返回 0；故意塞入语法错误时返回 1，能拦住坏代码。

## 六、提交规范

- 提交信息写清"按哪一条意见改的"，例如 `fix: 分词排除下划线、保留词内撇号；CLI 改为逐行流式统计`
- 推送后核对 `git rev-parse HEAD` 与 `git ls-remote` 一致，才算闭环完成
- 提醒：`git` 不读 Windows 系统代理，需 `git config --global http.proxy http://127.0.0.1:6740`（代理关闭时清掉）
