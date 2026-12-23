# 第一步：知识底座（English KB MVP）

目标：验证“把孩子现有知识边界录进来 + 用它卡住一篇《三国演义》英语短文”这条最核心的链路。
全程离线、只用 Python 标准库，不调用任何 API。

## 目录

| 文件 | 作用 |
|---|---|
| `seed_data.py` | 种子档案：304 个单词（按词性分组）+ 15 项基础语法（含家长口述同义说法） |
| `kb.py` | 核心：词汇/语法档案、导入与审核闸门、词形还原、语法边界探测、JSON 持久化 |
| `generate.py` | 桃园结义英语短文（确定性模板版）+ 反例文本 |
| `demo.py` | 端到端演示，输出写到 `out/` |
| `test_kb.py` | 29 项自动化测试（含脏输入） |

## 运行

```powershell
cd D:\豆包协作\仓库\doubao-team-hub\lab\english_kb
python test_kb.py
python demo.py
```

`out/` 里会生成 `child_kb.json`、`story_taoyuan.txt`、`check_story.json`、`check_bad_sample.json`。

## 已实现

1. **知识档案**：304 词 + 15 语法，每项带状态（`pending` / `confirmed`）和来源。
2. **两种录入**：
   - 家长口述语法：`add_grammar_note("孩子学过一般现在时、现在进行时，还有 be 动词")`，识别到的语法点进待审核；
   - 照片/PDF 识别文字导入单词：`add_words([{"word": "castle", "meaning": "城堡"}])`，自动去重、拦截多词/非字母等脏输入。
3. **家长审核闸门**：未确认的词和语法不参与出题/检查；`confirm_*` / `reject_*` 可控。
4. **知识边界检查** `kb.check_text(text, new_words=...)`：
   - 词汇：词形还原（复数、三单、-ing、-ed、比较级、缩写、弯撇号）后比对已确认词表；不认识的词列出次数和是否专有名词；
   - 语法：探测过去时、完成时、将来时、被动、比较级/最高级、额外情态动词、进行时、there be、连词等，超出已确认范围就报出证据；
   - 新词：允许传 `{"Liu Bei": "刘备"}` 这类“已解释的新词”，会单独列出，不混进超纲词。
5. **生成 + 验收**：模板句库按已确认语法拼出桃园结义短文，生成后必须通过边界检查，否则报错。

## 演示结果（当前）

- 桃园结义短文 77 词，边界检查 `ok=True`，超纲词 0、超纲语法 0，引入 4 个已解释新词（刘备/关羽/张飞/桃园）。
- 反例文本被拦下：超纲词 `emperor / than / will`，超纲语法 `一般过去时 / 完成时 / 将来时 / 被动 / 比较级`，均带原文证据。

## 已知边界（下一步再补）

- 边界检查是**启发式扫描器**，不是完整语法分析器：不识别从句、倒装、虚拟语气等复杂结构；过去式/比较级依赖词表词性，导入新词时建议带 `pos`。
- 自然语言只识别 15 项已定义语法的别名；提到“一般过去时”等未定义项会被忽略（不报错），后续需要扩展语法清单。
- 短文目前是模板拼句，不是大模型生成；第二步接入 LLM 后，本检查器就是发布前的闸门。
- 还没有前端界面，全部通过 Python 函数 / 命令行演示。

---

# 第二步 · 阶段1：单词训练模块

在第一步冻结的知识底座（KB）之上做单词训练；**不修改 KB**，训练进度独立落盘。
设计基线：GPT 冻结方案；12 项黑盒验收 = GPT 6 项 + Gemini 6 项。

## 新增文件

| 文件 | 作用 |
|---|---|
| `training.py` | 核心：题库取词、四题型生成、确定性判分、间隔复习、幂等作答、原子写 |
| `training_config.json` | 实际配置：每日 5 新词、间隔 `[1,3,7,14]` 天、时区 `Asia/Shanghai`、四题型 |
| `training_meanings.json` | 独立补充释义（304 词，`verified: true`），只读加载；**不改 KB 状态** |
| `meanings.py` | 上面 JSON 的源数据（中文释义表） |
| `demo_step2_phase1.py` | 端到端演示，输出真实样例到 `samples_step2/` |
| `acceptance_step2_phase1.py` | 18 项黑盒验收脚本（12 项基线 + GPT 复审追加 R-T1~R-T6） |
| `samples_step2/` | 真实运行样例：`progress.json`、`practice_log.jsonl`、`training_config.json`、`session_preview.json` |

## 数据模型（progress.json）

```
{
  "schema_version": 1,
  "children": {
    "<child_id>": {
      "words": { "<word_id>": { status, consecutive_correct, interval_level,
                                review_interval_days, due_date, wrong_count,
                                last_wrong_at, last_wrong_date, last_answered_at,
                                last_advance_date, needs_redo,
                                total_attempts, correct_attempts } },
      "daily": { "YYYY-MM-DD": { new_words, review_words, redo_words, attempts, correct } },
      "attempts": { "<attempt_id>": { ...完整答题快照... , logged } },
      "sessions": { "<session_id>": { date, kind, new_assigned, review_words, redo_words,
                                      question_count, question_ids } },
      "questions": { "<qid>": { ...服务端题目快照（含标准答案/正确选项/所属会话/是否已答）... } }
    }
  }
}
```

- `practice_log.jsonl`：只追加，每行一条答题记录（含 session_id、题目快照、用户答案、判分、前后间隔与到期日）。
- **可信判分**：`answer()` 只按 `progress.questions` 里服务端保存的题目快照判分，调用方传入的
  `expected_answers` / `correct_option_id` 被忽略；同一 `qid` 只能作答一次（同 `attempt_id` 重放返回旧记录）。
- **同日只推进一次**：同一词同一天答对多题（四种题型）只推进一次间隔、连续答对只 +1；
  同日先答错、后续题答对属于当日巩固，不升级间隔并清掉 `needs_redo`。
- **双文件崩溃恢复**：progress 原子写入时答题记录标 `logged=False` → 追加日志 → 置 `logged=True`；
  若日志追加失败，重启（新建 Trainer）时 `_recover_pending_log()` 按 `attempt_id` 补写缺失日志并去重。
- **听音选词干扰项**：只从合格训练词库（confirmed 且有已验证释义）抽取，且与正确答案不同、四选项唯一；不足 3 个干扰项时不出该题。
- 题库条件：`KB confirmed` **且** `training_meanings.json 中 verified=true 且 meanings 非空`。
- 状态机：`new → learning/review → mastered`（连续答对 4 次、到达 14 天间隔记为 mastered，仍需复习）。
- 间隔：新词首次答对 1 天 → 3 → 7 → 14（封顶保持）；正常复习答错重置为 1 天并进入当日错题重练队列
  （会话最前）；**当天重练答对不升级间隔**，`wrong_count` 保留。
- 判分：1.0/0.0，确定性；英译中按已确认中文释义白名单（忽略外围标点），中译英/填空严格拼写（大小写、首尾空格不敏感；appel / apples 都判错）；听音选词按选项 ID。
- 幂等：同一 `attempt_id` 重复提交不重复计分、不推进间隔。
- 时区：优先 `zoneinfo`；本机缺 `tzdata` 时 `Asia/Shanghai` 用固定 UTC+8 兜底（中国无夏令时），可按配置更换。
- 写入：同目录临时文件 + `os.replace` 原子替换；失败保留原进度、不留临时文件；损坏 JSON 拒载不覆盖。

## 运行

```powershell
cd D:\豆包协作\仓库\doubao-team-hub\lab\english_kb
python demo_step2_phase1.py
python acceptance_step2_phase1.py   # 18/18（12 基线 + 6 复审回归）
python acceptance_step1.py          # 回归 12/12
python test_kb.py                   # 回归 30 项
```

## 已知边界

- 句子填空只对用法确定/可模板化的词出题（其余词跳过填空，不硬造病句）；五种题型按会话尽量覆盖四类。
- 还没有前端界面和真实浏览器 TTS：听音选词题提供 `audio_text` 与 4 个选项，前端接入 `speechSynthesis` 即可。
- 判分不做拼写容错、不做 LLM 判分（按 GPT 基线冻结）。