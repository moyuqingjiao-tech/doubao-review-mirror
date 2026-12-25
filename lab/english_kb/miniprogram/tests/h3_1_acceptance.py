# -*- coding: utf-8 -*-
"""H3-1 自动验收（GPT 裁定 H3-DESIGN-V1-9a6378a 的 HUI-01 ~ HUI-14）。

自动部分（auto）：
  - 重新用冻结实现生成黄金期望，并运行 Node 纯函数单测（HUI-09 / HUI-10）
  - 静态边界扫描：无网络调用、无持久化、无真实登录、无 child_id、无密钥、无外链（HUI-11 / HUI-12）
  - 冻结保护核对：与 H2 冻结提交逐文件比对 + 冻结文件逐字节核对（HUI-13）
  - 结构前置检查：页面齐全、导航目标存在、状态分支齐全、README 存在（为人工项提供前置证据）

人工部分（manual_devtools）：需要微信开发者工具打开页面并截图，本脚本一律标记「未执行」，
绝不因为自动前置检查通过就宣称人工项通过。

用法：
    python lab/english_kb/miniprogram/tests/h3_1_acceptance.py
报告：
    lab/english_kb/miniprogram/tests/H3_1_ACCEPTANCE_REPORT.md
"""
import hashlib
import json
import pathlib
import re
import subprocess
import sys

HERE = pathlib.Path(__file__).resolve().parent
MP = HERE.parent                      # lab/english_kb/miniprogram
ROOT = MP.parent                      # lab/english_kb
REPO = ROOT.parents[1]                # doubao-team-hub

H2_FREEZE_COMMIT = "4c6dbed8612fae266b2043bf8ae1863a1b20d4ba"
DESIGN_DOC = "lab/english_kb/PHASE2_H3_DESIGN.md"
MP_PREFIX = "lab/english_kb/miniprogram/"

FROZEN_FILES = [
    "lab/english_kb/h_auth.py",
    "lab/english_kb/h_gateway.py",
    "lab/english_kb/h_security_acceptance.py",
    "lab/english_kb/tools/h_pairing.py",
    "lab/english_kb/PHASE2_H2_1_DESIGN.md",
    "lab/english_kb/PHASE2_H_DESIGN.md",
    "lab/english_kb/docs/phase2-h/H2_SECURITY_VERIFICATION_REPORT.md",
    "lab/english_kb/reading_server.py",
    "lab/english_kb/reading_report.py",
    "lab/english_kb/reading_profile.py",
    "lab/english_kb/reading_explain.py",
    "lab/english_kb/reading_diagnosis.py",
    "lab/english_kb/frontend/app.js",
    "lab/english_kb/acceptance_d2_7_e.py",
]

PAGES = ["home", "reading", "report", "me", "auth"]
CODE_EXT = {".js", ".wxml", ".wxss", ".json", ".mjs"}
STRICT_CODE_EXT = {".js", ".wxml", ".mjs"}  # child_id 只在代码文件里禁止（数据文件的 _note 说明不算）

ALLOWED_WX_CALLS = {
    "navigateTo",
    "redirectTo",
    "switchTab",
    "navigateBack",
    "showToast",
    "showModal",
    "showLoading",
    "hideLoading",
    "stopPullDownRefresh",
}

WX_CALL_RE = re.compile(r"wx\.([A-Za-z]+)\s*\(")
URL_RE = re.compile(r"https?://", re.IGNORECASE)
SECRET_RE = re.compile(r"app_?secret", re.IGNORECASE)

checks = []       # (id, name, status, evidence)
not_executed = []  # (id, name, reason)


def add(cid, name, ok, evidence):
    checks.append((cid, name, "PASS" if ok else "FAIL", evidence))


def run(cmd, cwd=None):
    proc = subprocess.run(cmd, cwd=str(cwd) if cwd else None, capture_output=True, text=True)
    # 注意：不能用 strip()，否则 git status --porcelain 首行的前导空格会被吃掉
    return proc.returncode, proc.stdout.rstrip("\r\n"), proc.stderr.strip()


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# --------------------------------------------------------------------------- 1. 黄金 + 单测
rc, out, err = run([sys.executable, str(HERE / "gen_golden.py")], cwd=ROOT)
add("A01", "黄金期望由冻结实现重新生成", rc == 0, (out or err)[:200])

rc, out, err = run(["node", str(HERE / "run_tests.mjs")], cwd=ROOT)
unit_line = ""
for line in out.splitlines():
    if line.startswith("H3-1 UNIT RESULT"):
        unit_line = line
add("A02", "纯函数单测（HUI-09 切分 / HUI-10 attempt_id）", rc == 0 and "PASSED" in unit_line,
    unit_line or (out + err)[:200])

golden = json.loads((HERE / "golden_expected.json").read_text(encoding="utf-8"))
add("A03", "黄金用例覆盖 GPT 指定场景", golden.get("case_count", 0) >= 19,
    "cases=%d" % golden.get("case_count", 0))

# --------------------------------------------------------------------------- 2. 静态边界扫描
files = [p for p in MP.rglob("*") if p.is_file() and p.suffix.lower() in CODE_EXT]
bad_wx = []
bad_url = []
bad_secret = []
bad_child = []
wx_used = set()
for p in files:
    rel = p.relative_to(MP).as_posix()
    text = p.read_text(encoding="utf-8", errors="replace")
    for name in WX_CALL_RE.findall(text):
        wx_used.add(name)
        if name not in ALLOWED_WX_CALLS:
            bad_wx.append("%s: wx.%s(" % (rel, name))
    if URL_RE.search(text):
        bad_url.append(rel)
    if SECRET_RE.search(text):
        bad_secret.append(rel)
    if p.suffix.lower() in STRICT_CODE_EXT and "child_id" in text:
        bad_child.append(rel)

add("A04", "无网络调用（wx.request 等）", not bad_wx, "wx 调用仅限白名单：%s；越界：%s" % (sorted(wx_used), bad_wx or "无"))
add("A05", "无外链 URL", not bad_url, "命中：%s" % (bad_url or "无"))
add("A06", "无 AppSecret 等密钥字样", not bad_secret, "命中：%s" % (bad_secret or "无"))
add("A07", "代码中不出现 child_id", not bad_child, "命中：%s" % (bad_child or "无"))
add("A08", "无本地持久化（setStorage/getStorage 系列）", not any(n.startswith(("setStorage", "getStorage", "removeStorage")) for n in wx_used),
    "wx 调用集合：%s" % sorted(wx_used))
add("A09", "无真实登录（wx.login / getUserInfo / getUserProfile）", not ({"login", "getUserInfo", "getUserProfile"} & wx_used),
    "wx 调用集合：%s" % sorted(wx_used))

# --------------------------------------------------------------------------- 3. 结构前置检查
app_json = json.loads((MP / "app.json").read_text(encoding="utf-8"))
declared = app_json.get("pages", [])
missing_pages = []
for rel in declared:
    base = MP / rel
    if not (base.with_suffix(".js").exists() and base.with_suffix(".wxml").exists()):
        missing_pages.append(rel)
add("A10", "app.json 声明的页面文件齐全（5 个页面）", len(declared) == 5 and not missing_pages,
    "declared=%s missing=%s" % (declared, missing_pages or "无"))

nav_missing = []
for p in files:
    if p.suffix.lower() != ".js":
        continue
    text = p.read_text(encoding="utf-8", errors="replace")
    for m in re.finditer(r"url:\s*'(/pages/([a-z]+)/index)", text):
        target = MP / "pages" / m.group(2) / "index.js"
        if not target.exists():
            nav_missing.append(m.group(1))
add("A11", "导航目标均存在（无死链前置检查）", not nav_missing, "缺失：%s" % (nav_missing or "无"))

state_missing = []
for page in ["home", "reading", "report", "me"]:  # 四个数据页面；auth 为静态演示页，无异步数据
    wxml = (MP / "pages" / page / "index.wxml").read_text(encoding="utf-8")
    for state in ("loading", "empty", "error"):
        if ("view==='%s'" % state) not in wxml:
            state_missing.append("%s/%s" % (page, state))
add("A12", "四个数据页面均含加载/空态/错误态分支（auth 为静态演示页，不适用）", not state_missing,
    "缺失：%s" % (state_missing or "无"))

demo_missing = []
for page in PAGES:
    wxml = (MP / "pages" / page / "index.wxml").read_text(encoding="utf-8")
    if "开发演示" not in wxml:
        demo_missing.append(page)
add("A13", "五个页面均带「开发演示」标记", not demo_missing, "缺失：%s" % (demo_missing or "无"))

me_wxml = (MP / "pages" / "me" / "index.wxml").read_text(encoding="utf-8")
form_controls = [t for t in ("<input", "<textarea", "<picker", "<switch", "<slider", "<checkbox", "<radio") if t in me_wxml]
add("A14", "我的页无表单控件（只读前置检查）", not form_controls, "命中：%s" % (form_controls or "无"))

report_keys = sorted(json.loads((MP / "data" / "mock_report.json").read_text(encoding="utf-8")).keys())
report_keys = [k for k in report_keys if not k.startswith("_")]
add("A15", "报告虚拟数据含 7/30/全部三档", report_keys == ["30", "7", "all"], "keys=%s" % report_keys)

readme = MP / "README.md"
add("A16", "README 运行说明存在", readme.exists() and readme.stat().st_size > 500,
    "bytes=%d" % (readme.stat().st_size if readme.exists() else 0))

# --------------------------------------------------------------------------- 4. 冻结保护
rc, out, err = run(["git", "diff", "--name-status", H2_FREEZE_COMMIT, "--", "lab/english_kb"], cwd=REPO)
diff_violations = []
diff_lines = [l for l in out.splitlines() if l.strip()]
for line in diff_lines:
    parts = line.split("\t")
    status, path = parts[0], parts[-1]
    if status in ("A", "M") and path == DESIGN_DOC:
        continue
    if status == "A" and path.startswith(MP_PREFIX):
        continue
    diff_violations.append(line)
add("A17", "相对 H2 冻结提交只允许新增 miniprogram/** 与修订 H3 设计稿",
    rc == 0 and not diff_violations, "违规：%s；全部变更 %d 行" % (diff_violations or "无", len(diff_lines)))

rc, out, err = run(["git", "status", "--porcelain", "--", "lab/english_kb"], cwd=REPO)
status_violations = []
for line in out.splitlines():
    if not line.strip():
        continue
    path = line[3:].strip().strip('"')
    if path.startswith(MP_PREFIX) or path == DESIGN_DOC:
        continue
    status_violations.append(line)
add("A18", "工作区无授权范围外的改动", rc == 0 and not status_violations,
    "违规：%s" % (status_violations or "无"))

frozen_rows = []
frozen_bad = []
for rel in FROZEN_FILES:
    local = REPO / rel
    if not local.exists():
        frozen_bad.append(rel + " (missing)")
        continue
    local_bytes = local.read_bytes()
    proc = subprocess.run(["git", "show", "%s:%s" % (H2_FREEZE_COMMIT, rel)], cwd=str(REPO), capture_output=True)
    if proc.returncode != 0:
        frozen_bad.append(rel + " (git show failed)")
        continue
    same = local_bytes == proc.stdout
    frozen_rows.append((rel, sha256_bytes(local_bytes), "一致" if same else "不一致"))
    if not same:
        frozen_bad.append(rel)
add("A19", "冻结文件与 H2 冻结提交逐字节一致", not frozen_bad, "不一致：%s" % (frozen_bad or "无"))

# --------------------------------------------------------------------------- 5. 人工项（未执行）
MANUAL = [
    ("HUI-01", "页面结构：四个页面及认证前置态均可打开", "需微信开发者工具"),
    ("HUI-02", "导航：四页面之间导航正确，无死链", "需微信开发者工具"),
    ("HUI-03", "首页：故事列表、历史记录、空状态正确", "需微信开发者工具"),
    ("HUI-04", "阅读页：故事、题目、选项和模拟结果完整", "需微信开发者工具"),
    ("HUI-05", "查词与句解：虚拟结果能正确展示", "需微信开发者工具"),
    ("HUI-06", "报告页：7 天、30 天、全部三种虚拟展示正确", "需微信开发者工具"),
    ("HUI-07", "我的页：只读，无保存、修改入口", "需微信开发者工具"),
    ("HUI-08", "异常状态：加载、空数据、错误提示布局正确", "需微信开发者工具"),
    ("HUI-14", "运行说明：新环境可按 README 启动开发者工具预览", "需微信开发者工具"),
]
for cid, name, reason in MANUAL:
    not_executed.append((cid, name, reason + "（本机未安装微信开发者工具，未做人工冒烟与截图）"))

AUTO_HUI = [
    ("HUI-09", "切分算法：T07 黄金测试样例逐项一致", ["A01", "A02", "A03"]),
    ("HUI-10", "attempt_id：格式、生成、重试复用和换答案换 ID 单测通过", ["A02"]),
    ("HUI-11", "数据安全：无本地持久化，无敏感信息输出", ["A06", "A07", "A08"]),
    ("HUI-12", "接口隔离：全部页面不访问网关，不调用真实登录", ["A04", "A05", "A09"]),
    ("HUI-13", "冻结保护：H2 及所有既有冻结文件无改动", ["A17", "A18", "A19"]),
]

# --------------------------------------------------------------------------- 6. 报告
passed = sum(1 for c in checks if c[2] == "PASS")
total = len(checks)
failed = [c for c in checks if c[2] == "FAIL"]

new_files = []
for p in sorted(MP.rglob("*")):
    if p.is_file():
        new_files.append((p.relative_to(MP).as_posix(), p.stat().st_size))

lines = []
lines.append("# H3-1 验收报告（自动部分）")
lines.append("")
lines.append("- 生成时间：2026-12-25（由 `miniprogram/tests/h3_1_acceptance.py` 生成）")
lines.append("- 依据：GPT 裁定 `H3-DESIGN-V1-9a6378a`（H3 设计主体通过，授权 H3-1；H3-2、H3-3 未授权）")
lines.append("- 基线：H2 冻结提交 `%s`" % H2_FREEZE_COMMIT)
lines.append("")
lines.append("## 结论")
lines.append("")
lines.append("```")
lines.append("H3-1 AUTO RESULT: %d/%d PASSED, %d NOT_EXECUTED" % (passed, total, len(not_executed)))
lines.append("```")
lines.append("")
lines.append("- 自动检查：%d 项，PASS %d，FAIL %d" % (total, passed, len(failed)))
lines.append("- 人工（manual_devtools）未执行：%d 项，**均需微信开发者工具**，本机未安装，未做人工冒烟与截图" % len(not_executed))
lines.append("- 本报告**不宣称**任何人工项通过；未执行项必须补做后才能视为完成 H3-1。")
lines.append("")
lines.append("## 一、自动检查明细")
lines.append("")
lines.append("| 编号 | 检查项 | 结果 | 证据 |")
lines.append("| --- | --- | --- | --- |")
for cid, name, status, evidence in checks:
    lines.append("| %s | %s | %s | %s |" % (cid, name, status, str(evidence).replace("|", "\\|")))
lines.append("")
lines.append("## 二、HUI 验收对照")
lines.append("")
lines.append("| HUI | 验收项 | 类型 | 状态 | 依据 |")
lines.append("| --- | --- | --- | --- | --- |")
auto_map = {cid: (name, ids) for cid, name, ids in AUTO_HUI}
for cid, name, ids in AUTO_HUI:
    st = "PASS" if all(any(c[0] == i and c[2] == "PASS" for c in checks) for i in ids) else "FAIL"
    lines.append("| %s | %s | auto | %s | %s |" % (cid, name, st, "、".join(ids)))
for cid, name, reason in not_executed:
    lines.append("| %s | %s | manual_devtools | 未执行 | %s |" % (cid, name, reason))
lines.append("")
lines.append("## 三、自动化测试命令及结果")
lines.append("")
lines.append("```powershell")
lines.append("python lab/english_kb/miniprogram/tests/gen_golden.py")
lines.append("node lab/english_kb/miniprogram/tests/run_tests.mjs")
lines.append("python lab/english_kb/miniprogram/tests/h3_1_acceptance.py")
lines.append("```")
lines.append("")
lines.append("- 单测结果：`%s`" % (unit_line or "未取得"))
lines.append("- 黄金用例：%d 条，期望值由冻结实现 `reading_explain.tokenize` / `split_sentences` 生成" % golden.get("case_count", 0))
lines.append("")
lines.append("## 四、新增文件清单（均在授权目录 `lab/english_kb/miniprogram/**` 内）")
lines.append("")
lines.append("| 文件 | 字节 |")
lines.append("| --- | --- |")
for rel, size in new_files:
    lines.append("| `miniprogram/%s` | %d |" % (rel, size))
lines.append("")
lines.append("## 五、冻结保护核对")
lines.append("")
lines.append("- `git diff --name-status %s -- lab/english_kb`：仅允许 `A lab/english_kb/miniprogram/**`，以及 H3 设计稿 `%s` 的新增/修订（GPT 指定修订项）" % (H2_FREEZE_COMMIT, DESIGN_DOC))
lines.append("- 冻结文件逐字节核对（与 H2 冻结提交比对）：")
lines.append("")
lines.append("| 文件 | sha256 | 结果 |")
lines.append("| --- | --- | --- |")
for rel, digest, res in frozen_rows:
    lines.append("| `%s` | `%s` | %s |" % (rel, digest, res))
lines.append("")
lines.append("## 六、未执行项及原因")
lines.append("")
for cid, name, reason in not_executed:
    lines.append("- %s %s：%s" % (cid, name, reason))
lines.append("- 微信开发者工具页面截图：未执行（同上原因）。")
lines.append("")
lines.append("## 七、边界声明")
lines.append("")
lines.append("- H3-1 未调用 `wx.request`、未接 H 网关、未执行登录/配对/令牌流程、未持久化任何数据、未使用真实儿童数据、未部署公网。")
lines.append("- H3-2、H3-3、真实微信接口、真实 AppSecret、公网部署与真实儿童数据迁移**仍未授权**。")
lines.append("- 家长尚未回答「是否同意孩子数据上公网」，视为未授权。")

report = "\n".join(lines) + "\n"
(HERE / "H3_1_ACCEPTANCE_REPORT.md").write_bytes(report.replace("\r\n", "\n").encode("utf-8"))

print("H3-1 AUTO RESULT: %d/%d PASSED, %d NOT_EXECUTED" % (passed, total, len(not_executed)))
if failed:
    print("FAILED:")
    for cid, name, status, evidence in failed:
        print(" - %s %s :: %s" % (cid, name, evidence))
raise SystemExit(1 if failed else 0)
