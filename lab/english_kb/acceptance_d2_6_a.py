"""第二阶段 A1：家长资料导入 20 项验收。

设计稿：PHASE2_A_DESIGN.md（v4，GPT 正式授权实现 A1，授权基线固定 SHA
39c5837648424e93d1f8bf5da2e690a72cd165d5）。

用法：
    python acceptance_d2_6_a.py                # 全量 20 项（含冻结哈希与全部回归）
    python acceptance_d2_6_a.py --backend-only # 后端 19 项（A01–A19）

边界：
- 只新增本脚本与 reading_import.py / reading_imports.json，唯一修改的既有文件是 reading_server.py；
- 真实模型调用为零：A19 用计数器证明导入 / 审核 / 导出全程不触碰 reading_llm；
- 跑 B1 / G / F 验收会重写它们的冻结记录，本脚本用 try/finally 逐字节恢复并断言；
- 回归顺序先 G 后 B1（B1 会按当前工作区重写自己的记录，G 的基线正是读它）。
"""
from __future__ import annotations

import hashlib
import http.client
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import reading_import as ri
import reading_llm
import reading_server as rs

HERE = Path(__file__).resolve().parent
FIXTURE = HERE / "reading_fake_fixture.json"
B1_HASHES = HERE / "docs" / "phase2-b1" / "frozen_hashes.json"
G_HASHES = HERE / "docs" / "phase2-g" / "frozen_hashes.json"
F_HASHES = HERE / "docs" / "phase2-f" / "frozen_hashes.json"
A_HASHES = HERE / "docs" / "phase2-a" / "frozen_hashes.json"

IMPORTS_FILE = "reading_imports.json"
MODIFIED_FILES = ["reading_server.py"]
NEW_FILES = ["reading_import.py", "reading_imports.json", "acceptance_d2_6_a.py"]

results: list[str] = []


def check(name, fn):
    fn()
    results.append(name)
    print("PASS " + name)


# ---------------------------------------------------------------------------
# 基础工具
# ---------------------------------------------------------------------------

def _hash_file(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def _write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _read_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def _new_dir() -> Path:
    return Path(tempfile.mkdtemp(prefix="a_accept_"))


def _snapshot(d: Path) -> dict:
    return {p.name: p.read_bytes() for p in sorted(d.iterdir()) if p.is_file()}


class Client:
    def __init__(self, port: int):
        self.base = f"http://127.0.0.1:{port}"

    def call(self, method: str, path: str, payload=None, raw: bytes | None = None, retries: int = 2):
        if raw is not None:
            data = raw
        elif payload is None:
            data = None
        else:
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        last: Exception | None = None
        for attempt in range(retries + 1):
            req = urllib.request.Request(self.base + path, data=data, method=method,
                                         headers={"Content-Type": "application/json"})
            try:
                with urllib.request.urlopen(req, timeout=60) as resp:
                    text = resp.read().decode("utf-8")
                    try:
                        return resp.status, json.loads(text)
                    except json.JSONDecodeError:
                        return resp.status, text
            except urllib.error.HTTPError as exc:
                text = exc.read().decode("utf-8")
                try:
                    return exc.code, json.loads(text)
                except json.JSONDecodeError:
                    return exc.code, text
            except (ConnectionAbortedError, ConnectionResetError, http.client.RemoteDisconnected,
                    http.client.BadStatusLine, OSError) as exc:
                # 服务端在读请求体前就拒绝（413）时可能提前关闭连接；导入/审核/导出均幂等，可安全重试
                last = exc
                time.sleep(0.2)
        raise last


def _start(data_dir: Path):
    srv = rs.create_server(data_dir, mode="fake", fixture_path=FIXTURE)
    thread = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
    thread.start()
    return srv, Client(srv.server_address[1])


def _stop(srv):
    srv.shutdown()
    srv.server_close()


def _assert_error(status, body, want_status: int, want_code: str, label: str) -> None:
    assert status == want_status, f"{label}: status={status} body={body}"
    assert isinstance(body, dict), f"{label}: body={body}"
    assert body.get("error", {}).get("code") == want_code, f"{label}: body={body}"


def _create(c: Client, content, filename="notes.txt", fmt=None, child_id="default", expect=201):
    body = {"child_id": child_id, "filename": filename, "content": content}
    if fmt is not None:
        body["format"] = fmt
    status, resp = c.call("POST", "/api/reading/imports", body)
    assert status == expect, f"create status={status} body={resp}"
    return resp


def _detail(c: Client, import_id: str, child_id: str = "default"):
    return c.call("GET", f"/api/reading/imports/{import_id}?child_id={child_id}")


def _items(c: Client, import_id: str, child_id: str = "default") -> list[dict]:
    status, body = _detail(c, import_id, child_id)
    assert status == 200, body
    return body["import"]["items"]


def _review(c: Client, import_id: str, item_id: str, decision: str,
            child_id: str = "default", note=None):
    body = {"decision": decision}
    if note is not None:
        body["note"] = note
    return c.call("POST",
                  f"/api/reading/imports/{import_id}/items/{item_id}/review?child_id={child_id}",
                  body)


def _export(c: Client, import_id: str, child_id: str = "default"):
    return c.call("POST", f"/api/reading/imports/{import_id}/export?child_id={child_id}", {})


def _first_word_item(items: list[dict], word: str) -> dict:
    for item in items:
        if item["kind"] == "word" and item["word"] == word:
            return item
    raise AssertionError(f"word item not found: {word} in {[i['word'] for i in items]}")


def _alpha_word(n: int) -> str:
    out = []
    for _ in range(4):
        out.append(chr(97 + n % 26))
        n //= 26
    return "".join(reversed(out))


def _code_only(text: str) -> str:
    """去掉文档字符串与行内注释，只留可执行代码，用于「不得出现某符号」的静态断言。"""
    text = re.sub(r'"""[\s\S]*?"""', "", text)
    text = re.sub(r"'''[\s\S]*?'''", "", text)
    return "\n".join(line.split("#", 1)[0] for line in text.splitlines())


def _run_suite(cmd: list[str], markers: list[str], label: str) -> None:
    proc = subprocess.run(cmd, cwd=str(HERE), capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=3600)
    out = (proc.stdout or "") + "\n" + (proc.stderr or "")
    assert proc.returncode == 0, f"{label} exit={proc.returncode}\n{out[-2500:]}"
    for marker in markers:
        assert marker in out, f"{label} missing marker {marker!r}\n{out[-2000:]}"


def _run_suite_protected(cmd: list[str], markers: list[str], label: str) -> None:
    """每个回归套件跑完立即把 B1 / G / F 三份冻结记录逐字节恢复。

    套件自身会重写自己的冻结记录（B1、G、F 都会），若不逐个恢复，
    后跑的套件会把「含 A 改动的当前哈希」当成自己的基线（例如 F 会误判
    reading_server.py 未变更）。
    """
    snaps = [(p, p.read_bytes()) for p in (B1_HASHES, G_HASHES, F_HASHES)]
    try:
        _run_suite(cmd, markers, label)
    finally:
        for path, blob in snaps:
            if not path.exists() or path.read_bytes() != blob:
                path.write_bytes(blob)


# ---------------------------------------------------------------------------
# A01 文本粘贴导入 + 幂等
# ---------------------------------------------------------------------------

TEXT = "castle 城堡\napple, 苹果\n"


def t01_text_import_and_idempotent():
    d = _new_dir()
    srv, c = _start(d)
    try:
        body = _create(c, TEXT, "unit3.txt")
        assert body["created"] is True, body
        iid = body["import_id"]
        assert re.fullmatch(r"imp_[0-9a-f]{16}", iid), iid
        assert iid == ri.compute_import_id("default", "unit3.txt", "text", TEXT), iid
        assert body["stats"]["lines"] == 2 and body["stats"]["word_items"] == 2, body["stats"]
        assert body["item_count"] == 2 and body["child_id"] == "default"

        items = _items(c, iid)
        assert [i["item_id"] for i in items] == [f"{iid}:0001", f"{iid}:0002"], items
        assert all(i["status"] == "pending" and i["reviewed_at"] is None for i in items)
        assert items[0]["word"] == "castle" and items[0]["meaning"] == "城堡"
        assert items[0]["sources"] == [{"line_no": 1, "raw_line": "castle 城堡"}]
        assert items[0]["word_raw"] is None and items[0]["conflict"] is False
        assert items[0]["alt_meanings"] == [] and items[0]["text"] is None

        # 幂等命中：200 + created:false + 同一 import_id
        again = _create(c, TEXT, "unit3.txt", expect=200)
        assert again["created"] is False and again["import_id"] == iid, again

        # 审核后重复导入不得重置审核状态
        status, rev = _review(c, iid, items[0]["item_id"], "approved")
        assert status == 200 and rev["status"] == "approved", rev
        _create(c, TEXT, "unit3.txt", expect=200)
        after = _items(c, iid)
        assert after[0]["status"] == "approved", after[0]
        assert after[0]["reviewed_at"] == rev["reviewed_at"], (after[0], rev)

        # 同一内容换 filename / 换 format → 新 import（format 参与幂等 ID）
        other_name = _create(c, TEXT, "unit3-copy.txt")
        other_fmt = _create(c, TEXT, "unit3.txt", fmt="csv")
        assert other_name["import_id"] != iid and other_fmt["import_id"] != iid
        assert other_fmt["stats"]["lines"] == 2

        status, lst = c.call("GET", "/api/reading/imports")
        assert status == 200 and len(lst["imports"]) == 3, lst
        by_id = {i["import_id"]: i for i in lst["imports"]}
        assert by_id[iid]["item_count"] == 2 and by_id[iid]["filename"] == "unit3.txt"
        assert by_id[iid]["format"] == "text" and by_id[other_fmt["import_id"]]["format"] == "csv"
    finally:
        _stop(srv)


# ---------------------------------------------------------------------------
# A02 CSV：表头识别 / 第 3 列语义 / 起始物理行号
# ---------------------------------------------------------------------------

def t02_csv_rules():
    d = _new_dir()
    srv, c = _start(d)
    try:
        # 带表头 + 第 3 列另一种释义
        body = _create(c, "word,meaning,alt\ncastle,城堡,堡垒\napple,苹果\n", "words.csv")
        iid = body["import_id"]
        assert body["stats"]["lines"] == 3, body["stats"]
        items = _items(c, iid)
        assert items[0]["kind"] == "skipped" and items[0]["reason"] == "header", items[0]
        assert items[0]["sources"][0]["line_no"] == 1
        castle = _first_word_item(items, "castle")
        assert castle["meaning"] == "城堡"
        assert castle["alt_meanings"] == ["堡垒"] and castle["conflict"] is True, castle
        assert castle["sources"][0]["line_no"] == 2
        apple = _first_word_item(items, "apple")
        assert apple["alt_meanings"] == [] and apple["conflict"] is False
        assert apple["sources"][0]["line_no"] == 3

        # 第 3 列不接受备注列语义：一律按另一种释义处理（设计稿 §5.7）
        body = _create(c, "word,meaning\ncastle,城堡,备注：家长补充\n", "note.csv")
        items = _items(c, body["import_id"])
        castle = _first_word_item(items, "castle")
        assert castle["alt_meanings"] == ["备注：家长补充"] and castle["conflict"] is True

        # 无表头：整份按数据处理
        body = _create(c, "castle,城堡\napple,苹果\n", "noheader.csv")
        items = _items(c, body["import_id"])
        assert [i["kind"] for i in items] == ["word", "word"], items
        assert items[0]["sources"][0]["line_no"] == 1

        # 表头只检查第一条非空记录：后面出现表头样式的行按数据处理（word/meaning 本身是合法词条）
        body = _create(c, "castle,城堡\nword,meaning\n", "lateheader.csv")
        items = _items(c, body["import_id"])
        assert [(i["kind"], i["word"], i["meaning"]) for i in items] == [
            ("word", "castle", "城堡"), ("word", "word", "meaning")], items

        # 前两列去空白、忽略大小写后命中词表 → 表头
        body = _create(c, "  WORD , Meaning \ncastle,城堡\n", "spaced.csv")
        items = _items(c, body["import_id"])
        assert items[0]["kind"] == "skipped" and items[0]["reason"] == "header", items[0]

        # 中文表头命中；不命中的表头不猜测、按数据处理
        body = _create(c, "单词,释义\ncastle,城堡\n", "cjk.csv")
        items = _items(c, body["import_id"])
        assert items[0]["kind"] == "skipped" and items[0]["reason"] == "header", items[0]
        body = _create(c, "vocab,note\ncastle,城堡\n", "notheader.csv")
        items = _items(c, body["import_id"])
        assert [(i["kind"], i["word"], i["meaning"]) for i in items] == [
            ("word", "vocab", "note"), ("word", "castle", "城堡")], items

        # 跨物理行的记录：line_no 必须是起始物理行号
        body = _create(c, 'word,meaning\n"harbor\n",港口\n', "multiline.csv")
        items = _items(c, body["import_id"])
        harbor = _first_word_item(items, "harbor")
        assert harbor["sources"][0]["line_no"] == 2, harbor
        assert body["stats"]["lines"] == 3, body["stats"]

        # 单元格内被换行拆开的词不擅自补全 → needs_review
        body = _create(c, 'word,meaning\n"har\nbor",港口\n', "splitcell.csv")
        items = _items(c, body["import_id"])
        assert [i["kind"] for i in items] == ["skipped", "needs_review"], items
        assert items[1]["reason"] == "suspected_split_word" and items[1]["word"] is None
        assert items[1]["sources"][0]["line_no"] == 2

        # 首条非空记录超长：它记为 skipped/too_long，且不得让后续记录再获得表头识别机会
        over = "x" * 600
        body = _create(c, f"{over},释义\nword,meaning\napple,苹果\n", "toolong_first.csv")
        items = _items(c, body["import_id"])
        assert [(i["kind"], i["reason"]) for i in items] == [
            ("skipped", "too_long"), ("word", ""), ("word", "")], items
        assert items[1]["word"] == "word" and items[1]["meaning"] == "meaning", items[1]
        assert items[2]["word"] == "apple" and items[2]["meaning"] == "苹果", items[2]
        assert body["stats"]["lines"] == 3, body["stats"]

        # 同上但第二条是中文表头样式：按普通数据解析为 invalid_word（不得被当作表头）
        body = _create(c, f"{over},释义\n单词,释义\napple,苹果\n", "toolong_first_cjk.csv")
        items = _items(c, body["import_id"])
        assert [(i["kind"], i["reason"]) for i in items] == [
            ("skipped", "too_long"), ("skipped", "invalid_word"), ("word", "")], items
        assert items[1]["word_raw"] == "单词" and items[1]["sources"][0]["line_no"] == 2

        # 扩展名推断 + 显式 format 覆盖
        body = _create(c, "castle,城堡\n", "x.txt", fmt="csv")
        items = _items(c, body["import_id"])
        assert items[0]["kind"] == "word" and items[0]["word"] == "castle"
        body = _create(c, "castle 城堡\n", "x.csv", fmt="text")
        items = _items(c, body["import_id"])
        assert items[0]["kind"] == "word" and items[0]["word"] == "castle"

        # 空行不产生 item
        body = _create(c, "word,meaning\n\ncastle,城堡\n,\n", "blank.csv")
        items = _items(c, body["import_id"])
        assert [i["kind"] for i in items] == ["skipped", "word"], items
        assert body["stats"]["lines"] == 4
    finally:
        _stop(srv)


# ---------------------------------------------------------------------------
# A03 非法输入 → 400，且不写文件
# ---------------------------------------------------------------------------

def t03_invalid_inputs():
    d = _new_dir()
    srv, c = _start(d)
    try:
        before = _snapshot(d)
        cases = [
            ("missing_all", {}, "invalid_request"),
            ("missing_content", {"filename": "a.txt"}, "invalid_request"),
            ("missing_filename", {"content": "x"}, "invalid_request"),
            ("filename_empty", {"filename": "", "content": "x"}, "invalid_request"),
            ("filename_blank", {"filename": "   ", "content": "x"}, "invalid_request"),
            ("filename_int", {"filename": 123, "content": "x"}, "invalid_request"),
            ("filename_slash", {"filename": "a/b.txt", "content": "x"}, "invalid_request"),
            ("filename_backslash", {"filename": "a\\b.txt", "content": "x"}, "invalid_request"),
            ("filename_dotdot", {"filename": "../b.txt", "content": "x"}, "invalid_request"),
            ("filename_control", {"filename": "a\nb.txt", "content": "x"}, "invalid_request"),
            ("filename_too_long", {"filename": "x" * 121, "content": "x"}, "invalid_request"),
            ("content_empty", {"filename": "a.txt", "content": ""}, "invalid_request"),
            ("content_int", {"filename": "a.txt", "content": 123}, "invalid_request"),
            ("content_null", {"filename": "a.txt", "content": None}, "invalid_request"),
            ("format_pdf", {"filename": "a.txt", "content": "x", "format": "pdf"}, "unsupported_format"),
            ("format_xlsx", {"filename": "a.txt", "content": "x", "format": "xlsx"}, "unsupported_format"),
            ("format_int", {"filename": "a.txt", "content": "x", "format": 123}, "unsupported_format"),
            ("child_bad", {"filename": "a.txt", "content": "x", "child_id": "bad id!"}, "invalid_request"),
            ("child_traversal", {"filename": "a.txt", "content": "x", "child_id": "../etc"}, "invalid_request"),
        ]
        for label, body, code in cases:
            status, resp = c.call("POST", "/api/reading/imports", body)
            _assert_error(status, resp, 400, code, label)
        # 非 JSON 请求体
        status, resp = c.call("POST", "/api/reading/imports", raw=b"{not json")
        _assert_error(status, resp, 400, "invalid_json", "invalid_json")
        # JSON 但不是对象
        status, resp = c.call("POST", "/api/reading/imports", raw=b"[1,2,3]")
        _assert_error(status, resp, 400, "invalid_request", "json_not_object")
        assert _snapshot(d) == before, "非法请求不得写任何文件"
        # 合法请求仍可成功（证明上面的拒绝不是一刀切）
        ok = _create(c, "castle 城堡\n", "ok.txt")
        assert ok["created"] is True
    finally:
        _stop(srv)


# ---------------------------------------------------------------------------
# A04 超限：字符 / 行数 / 条数；单行超长只影响该行
# ---------------------------------------------------------------------------

def t04_limits():
    d = _new_dir()
    srv, c = _start(d)
    try:
        # 字符数 32,000 通过；32,001 拒绝
        ok = _create(c, "a" * 32000, "boundary.txt")
        assert ok["created"] is True and ok["stats"]["skipped_items"] == 1, ok
        status, resp = c.call("POST", "/api/reading/imports",
                              {"child_id": "default", "filename": "over.txt", "content": "a" * 32001})
        _assert_error(status, resp, 413, "import_too_large", "chars")

        # 行数 2,000 通过；2,001 拒绝
        ok = _create(c, "\n" * 2000, "lines_ok.txt")
        assert ok["created"] is True and ok["stats"]["lines"] == 2000, ok
        status, resp = c.call("POST", "/api/reading/imports",
                              {"child_id": "default", "filename": "lines_over.txt", "content": "\n" * 2001})
        _assert_error(status, resp, 413, "import_too_large", "lines")

        # 条数 2,000 通过；2,001 拒绝（100 行 × 25 条 = 2,500 条候选）
        def many(count: int) -> str:
            lines = []
            n = 0
            for _ in range(count // 25):
                parts = []
                for _ in range(25):
                    parts.append(f"{_alpha_word(n)}, 释")
                    n += 1
                lines.append("; ".join(parts))
            return "\n".join(lines) + "\n"

        ok = _create(c, many(2000), "items_ok.txt")
        assert ok["item_count"] == 2000 and ok["stats"]["word_items"] == 2000, ok["stats"]
        status, resp = c.call("POST", "/api/reading/imports",
                              {"child_id": "default", "filename": "items_over.txt", "content": many(2500)})
        _assert_error(status, resp, 413, "import_too_large", "items")

        # 单行超长：只该行 skipped/too_long，其余正常
        long_line = "castle " + "城" * 600
        body = _create(c, f"{long_line}\napple, 苹果\n", "longline.txt")
        items = _items(c, body["import_id"])
        assert len(items) == 2, items
        assert items[0]["kind"] == "skipped" and items[0]["reason"] == "too_long", items[0]
        assert items[1]["kind"] == "word" and items[1]["word"] == "apple"
        assert len(items[0]["sources"][0]["raw_line"]) <= 201

        # filename 长度边界 120 通过
        ok = _create(c, "castle 城堡\n", "x" * 120)
        assert ok["created"] is True
    finally:
        _stop(srv)


# ---------------------------------------------------------------------------
# A05 家长原文不落盘
# ---------------------------------------------------------------------------

def t05_original_text_not_persisted():
    d = _new_dir()
    srv, c = _start(d)
    try:
        long_line = "harbor " + "港" * 300
        content = f"castle 城堡\n{long_line}\napple, 苹果\n"
        body = _create(c, content, "unit3.txt")
        iid = body["import_id"]
        raw = (d / IMPORTS_FILE).read_text(encoding="utf-8")
        assert content not in raw, "家长原文全文不得落盘"
        assert long_line not in raw, "超长原文行不得整行落盘"
        data = _read_json(d / IMPORTS_FILE)
        record = data["children"]["default"]["imports"][iid]
        assert record["content_sha256"] == hashlib.sha256(content.encode("utf-8")).hexdigest()
        assert record["content_chars"] == len(content)
        assert "content" not in record and "text_content" not in record
        for item in record["items"]:
            for src in item["sources"]:
                assert len(src["raw_line"]) <= 201, src
                assert set(src) == {"line_no", "raw_line"}, src
        items = _items(c, iid)
        long_item = [i for i in items if i["sources"][0]["line_no"] == 2][0]
        assert long_item["sources"][0]["raw_line"].endswith("…")
        assert len(long_item["sources"][0]["raw_line"]) == 201
        assert long_item["sources"][0]["raw_line"][:200] == long_line[:200]
        # 目录里只有导入草稿文件
        assert sorted(p.name for p in d.iterdir()) == [IMPORTS_FILE], sorted(p.name for p in d.iterdir())
    finally:
        _stop(srv)


# ---------------------------------------------------------------------------
# A06 判定分支全覆盖
# ---------------------------------------------------------------------------

BRANCH_TEXT = "\n".join([
    "Unit3:",                      # 前缀剥离后为空 → 不产生 item
    "城堡 (castle)",                # 中文 + 括号英文
    "葡萄（grape）",                # 全角括号
    "apple，苹果",                  # 全角逗号
    "banana\t香蕉",                 # Tab
    "cherry  樱桃",                 # 双空格
    "date 日期",                    # 单空格 + 中文释义
    "12",                          # 页码
    "Unit 3",                      # 标题
    "Tom is a boy.",               # 整句
    "appl e  苹果",                 # 疑似被拆开的词
    "teacher's 老师的",             # 非法词（撇号）
    "苹果",                         # 纯中文
    "elder, 接骨木; fig, 无花果",     # 一行多条目
    "12 页",                        # 数字 + 中文
])


def t06_classification_branches():
    d = _new_dir()
    srv, c = _start(d)
    try:
        body = _create(c, BRANCH_TEXT, "branches.txt")
        iid = body["import_id"]
        items = _items(c, iid)
        assert [i["item_id"] for i in items] == [f"{iid}:{n:04d}" for n in range(1, len(items) + 1)]

        by_word = {i["word"]: i for i in items if i["kind"] == "word"}
        assert set(by_word) == {"castle", "grape", "apple", "banana", "cherry", "date", "elder", "fig"}, by_word
        assert by_word["castle"]["meaning"] == "城堡"
        assert by_word["grape"]["meaning"] == "葡萄"
        assert by_word["apple"]["meaning"] == "苹果"
        assert by_word["banana"]["meaning"] == "香蕉"
        assert by_word["cherry"]["meaning"] == "樱桃"
        assert by_word["date"]["meaning"] == "日期"
        assert by_word["elder"]["meaning"] == "接骨木"
        assert by_word["fig"]["meaning"] == "无花果"
        assert all(i["word_raw"] is None and i["reason"] == "" for i in by_word.values())
        assert all(i["text"] is None for i in by_word.values())

        needs = [i for i in items if i["kind"] == "needs_review"]
        assert len(needs) == 1 and needs[0]["word_raw"] == "appl e", needs
        assert needs[0]["reason"] == "suspected_split_word" and needs[0]["word"] is None
        assert needs[0]["meaning"] == "苹果"

        sentences = [i for i in items if i["kind"] == "sentence"]
        assert len(sentences) == 1, sentences
        assert sentences[0]["text"] == "Tom is a boy." and sentences[0]["word"] is None
        assert sentences[0]["reason"] == "" and sentences[0]["sources"][0]["line_no"] == 10

        skipped = {(i["reason"], i["word_raw"]) for i in items if i["kind"] == "skipped"}
        assert ("page_number", "12") in skipped, skipped
        assert ("header", "Unit 3") in skipped, skipped
        assert ("invalid_word", "teacher's") in skipped, skipped
        assert ("invalid_word", "苹果") in skipped, skipped
        assert ("invalid_word", "12 页") in skipped, skipped
        assert len(skipped) == 5, skipped

        assert all(i["status"] == "pending" and i["reviewed_at"] is None and i["review_note"] == ""
                   for i in items)
        stats = body["stats"]
        assert stats["lines"] == len(BRANCH_TEXT.splitlines())
        assert stats["word_items"] == 8 and stats["needs_review_items"] == 1
        assert stats["sentence_items"] == 1 and stats["skipped_items"] == 5
        assert stats["word_items"] + stats["needs_review_items"] + stats["sentence_items"] \
            + stats["skipped_items"] == len(items)

        # 同 import 内同词合并：来源追加、释义不同进 alt_meanings 并置 conflict
        merge = _create(c, "castle 城堡\ncastle 堡垒\ncastle 城堡\n", "merge.txt")
        mitems = _items(c, merge["import_id"])
        assert len(mitems) == 1, mitems
        m = mitems[0]
        assert m["word"] == "castle" and m["meaning"] == "城堡"
        assert m["alt_meanings"] == ["堡垒"] and m["conflict"] is True
        assert [s["line_no"] for s in m["sources"]] == [1, 2, 3], m["sources"]
        # 跨 import 不合并
        other = _create(c, "castle 城堡\n", "merge2.txt")
        assert other["import_id"] != merge["import_id"]
        assert len(_items(c, other["import_id"])) == 1
    finally:
        _stop(srv)


# ---------------------------------------------------------------------------
# A07 内容字符数上限 vs HTTP 请求体字节上限
# ---------------------------------------------------------------------------

def t07_size_limits_distinguished():
    d = _new_dir()
    srv, c = _start(d)
    try:
        # 字符数 32,001（ASCII，请求体远小于 64KB）→ A1 自己的 import_too_large
        status, resp = c.call("POST", "/api/reading/imports",
                              {"child_id": "default", "filename": "a.txt", "content": "a" * 32001})
        _assert_error(status, resp, 413, "import_too_large", "chars_over")

        # 字符数 30,000（中文，UTF-8 约 90KB）→ 既有请求体上限 payload_too_large
        status, resp = c.call("POST", "/api/reading/imports",
                              {"child_id": "default", "filename": "b.txt", "content": "城" * 30000})
        _assert_error(status, resp, 413, "payload_too_large", "bytes_over")

        # 字符数 32,000 且请求体 < 64KB → 正常导入
        body = _create(c, "a" * 32000, "c.txt")
        assert body["created"] is True
        # 中文字符数远小于上限且请求体 < 64KB → 正常导入，证明区分的是字节而非字符
        body = _create(c, "城" * 10000, "d.txt")
        assert body["created"] is True and body["stats"]["skipped_items"] == 1
    finally:
        _stop(srv)


# ---------------------------------------------------------------------------
# A08 空骨架不落盘 + 损坏即报错不覆盖
# ---------------------------------------------------------------------------

def t08_skeleton_and_corrupt():
    d = _new_dir()
    srv, c = _start(d)
    try:
        status, body = c.call("GET", "/api/reading/imports")
        assert status == 200 and body["imports"] == [], body
        assert not (d / IMPORTS_FILE).exists(), "空骨架不得落盘"
        status, body = _detail(c, "imp_" + "0" * 16)
        _assert_error(status, body, 404, "import_not_found", "missing_import")
        assert not (d / IMPORTS_FILE).exists(), "读请求不得创建文件"
        # 仓库内骨架可被正常读取
        assert ri.load_imports(HERE / IMPORTS_FILE) == {"schema_version": 1, "children": {}}
    finally:
        _stop(srv)

    # 先造一份合法数据，再逐项破坏
    base_dir = _new_dir()
    store = ri.ImportStore(base_dir / IMPORTS_FILE)
    store.create_import("default", "a.txt", "castle 城堡\napple, 苹果\n")
    base_data = _read_json(base_dir / IMPORTS_FILE)

    def mutate(fn):
        data = json.loads(json.dumps(base_data, ensure_ascii=False))
        fn(data)
        return data

    def rec(data):
        return data["children"]["default"]["imports"][next(iter(data["children"]["default"]["imports"]))]

    cases = [
        ("schema_2", lambda d: d.update(schema_version=2)),
        ("schema_bool", lambda d: d.update(schema_version=True)),
        ("schema_missing", lambda d: d.pop("schema_version")),
        ("children_list", lambda d: d.update(children=[])),
        ("children_missing", lambda d: d.pop("children")),
        ("bucket_list", lambda d: d["children"].update(default=[])),
        ("imports_list", lambda d: d["children"]["default"].update(imports=[])),
        ("import_not_dict", lambda d: d["children"]["default"]["imports"].update(
            {next(iter(d["children"]["default"]["imports"])): []})),
        ("import_id_mismatch", lambda d: d["children"]["default"]["imports"].update(
            {"imp_" + "f" * 16: d["children"]["default"]["imports"].pop(
                next(iter(d["children"]["default"]["imports"])))})),
        ("child_id_mismatch", lambda d: rec(d).update(child_id="other")),
        ("format_bad", lambda d: rec(d).update(format="pdf")),
        ("sha_short", lambda d: rec(d).update(content_sha256="abc")),
        ("chars_str", lambda d: rec(d).update(content_chars="2")),
        ("chars_bool", lambda d: rec(d).update(content_chars=True)),
        ("stats_bad", lambda d: rec(d)["stats"].update(lines="2")),
        ("items_not_list", lambda d: rec(d).update(items={})),
        ("item_id_bad", lambda d: rec(d)["items"][0].update(item_id="nope")),
        ("item_id_dup", lambda d: rec(d)["items"].append(json.loads(
            json.dumps(rec(d)["items"][0], ensure_ascii=False)))),
        ("kind_bad", lambda d: rec(d)["items"][0].update(kind="bogus")),
        ("status_bad", lambda d: rec(d)["items"][0].update(status="done")),
        ("word_bad", lambda d: rec(d)["items"][0].update(word="Castle1")),
        ("word_on_sentence", lambda d: rec(d)["items"][0].update(kind="sentence", text="x")),
        ("word_raw_on_word", lambda d: rec(d)["items"][0].update(word_raw="castle")),
        ("meaning_int", lambda d: rec(d)["items"][0].update(meaning=1)),
        ("alt_not_list", lambda d: rec(d)["items"][0].update(alt_meanings="x")),
        ("conflict_int", lambda d: rec(d)["items"][0].update(conflict=1)),
        ("sources_empty", lambda d: rec(d)["items"][0].update(sources=[])),
        ("source_line_bool", lambda d: rec(d)["items"][0]["sources"][0].update(line_no=True)),
        ("source_line_zero", lambda d: rec(d)["items"][0]["sources"][0].update(line_no=0)),
        ("source_raw_int", lambda d: rec(d)["items"][0]["sources"][0].update(raw_line=1)),
        ("source_raw_too_long", lambda d: rec(d)["items"][0]["sources"][0].update(raw_line="x" * 300)),
        ("reason_unknown", lambda d: rec(d)["items"][0].update(reason="mystery")),
        ("reviewed_at_int", lambda d: rec(d)["items"][0].update(reviewed_at=1)),
        ("note_int", lambda d: rec(d)["items"][0].update(review_note=1)),
    ]

    for label, fn in cases:
        d = _new_dir()
        data = mutate(fn)
        path = d / IMPORTS_FILE
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        before = path.read_bytes()
        srv, c = _start(d)
        try:
            status, body = c.call("GET", "/api/reading/imports")
            _assert_error(status, body, 500, "import_corrupt", f"list:{label}")
            status, body = c.call("POST", "/api/reading/imports",
                                  {"child_id": "default", "filename": "new.txt", "content": "pear 梨\n"})
            _assert_error(status, body, 500, "import_corrupt", f"create:{label}")
            assert path.read_bytes() == before, f"{label}: 损坏文件被覆盖"
        finally:
            _stop(srv)

    # 纯 JSON 损坏
    for label, text in [("json_bad", "{ not json"), ("root_list", "[1,2,3]"), ("empty", "")]:
        d = _new_dir()
        path = d / IMPORTS_FILE
        path.write_text(text, encoding="utf-8")
        before = path.read_bytes()
        srv, c = _start(d)
        try:
            status, body = c.call("GET", "/api/reading/imports")
            _assert_error(status, body, 500, "import_corrupt", label)
            assert path.read_bytes() == before, f"{label}: 损坏文件被改动"
        finally:
            _stop(srv)


# ---------------------------------------------------------------------------
# A09 原子写
# ---------------------------------------------------------------------------

def t09_atomic_write():
    d = _new_dir()
    srv, c = _start(d)
    try:
        body = _create(c, "castle 城堡\napple, 苹果\n", "a.txt")
        iid = body["import_id"]
        items = _items(c, iid)
        status, _ = _review(c, iid, items[0]["item_id"], "approved", note="家长确认")
        assert status == 200
        status, exp = _export(c, iid)
        assert status == 200, exp

        names = sorted(p.name for p in d.iterdir())
        assert names == ["reading_import_candidates_default.json", IMPORTS_FILE], names
        assert not [p for p in d.iterdir() if p.name.endswith(".tmp")], "不得残留临时文件"
        assert not [p for p in d.iterdir() if p.name.startswith(".")], "不得残留隐藏临时文件"

        raw = (d / IMPORTS_FILE).read_text(encoding="utf-8")
        assert raw.endswith("\n")
        data = json.loads(raw)
        assert data["schema_version"] == 1
        record = data["children"]["default"]["imports"][iid]
        assert record["items"][0]["status"] == "approved"
        assert record["items"][0]["review_note"] == "家长确认"
        assert ri.load_imports(d / IMPORTS_FILE) == data
        # 内存与磁盘一致：再读一次接口
        assert _items(c, iid)[0]["review_note"] == "家长确认"
    finally:
        _stop(srv)


# ---------------------------------------------------------------------------
# A10 审核状态机
# ---------------------------------------------------------------------------

def t10_review_state_machine():
    d = _new_dir()
    srv, c = _start(d)
    try:
        body = _create(c, "castle 城堡\napple, 苹果\ncherry 樱桃\n", "a.txt")
        iid = body["import_id"]
        items = _items(c, iid)
        a, b, cc = (i["item_id"] for i in items)

        status, rev = _review(c, iid, a, "approved")
        assert status == 200 and rev["status"] == "approved" and rev["reviewed_at"], rev
        before = (d / IMPORTS_FILE).read_bytes()
        # 同状态重复审核：完全幂等，不写文件、不改 reviewed_at
        status, again = _review(c, iid, a, "approved", note="补充备注")
        assert status == 200 and again["status"] == "approved", again
        assert again["reviewed_at"] == rev["reviewed_at"], (again, rev)
        assert (d / IMPORTS_FILE).read_bytes() == before, "同状态重复审核不得写文件"
        assert _items(c, iid)[0]["review_note"] == ""

        # 跨终态改判 → 409，且不写文件
        status, resp = _review(c, iid, a, "rejected")
        _assert_error(status, resp, 409, "import_state_conflict", "approved_to_rejected")
        assert (d / IMPORTS_FILE).read_bytes() == before, "冲突审核不得写文件"

        status, rev2 = _review(c, iid, b, "rejected", note="拼写不对")
        assert status == 200 and rev2["status"] == "rejected", rev2
        after_reject = (d / IMPORTS_FILE).read_bytes()
        status, resp = _review(c, iid, b, "approved")
        _assert_error(status, resp, 409, "import_state_conflict", "rejected_to_approved")
        assert (d / IMPORTS_FILE).read_bytes() == after_reject

        # pending 仍可审核
        status, rev3 = _review(c, iid, cc, "approved")
        assert status == 200 and rev3["status"] == "approved", rev3

        # 非法 decision / 缺 decision
        for label, payload in [("bad_decision", {"decision": "maybe"}), ("no_decision", {}),
                               ("decision_int", {"decision": 1}), ("note_int", {"decision": "approved", "note": 1})]:
            status, resp = c.call("POST", f"/api/reading/imports/{iid}/items/{cc}/review", payload)
            _assert_error(status, resp, 400, "invalid_request", label)

        # 未知 item / 未知 import
        status, resp = _review(c, iid, f"{iid}:9999", "approved")
        _assert_error(status, resp, 404, "item_not_found", "unknown_item")
        status, resp = _review(c, "imp_" + "0" * 16, a, "approved")
        _assert_error(status, resp, 404, "import_not_found", "unknown_import")
        status, resp = c.call("POST", f"/api/reading/imports/{iid}/items/bad-id/review",
                              {"decision": "approved"})
        _assert_error(status, resp, 400, "invalid_request", "bad_item_id")

        final = {i["item_id"]: i["status"] for i in _items(c, iid)}
        assert final == {a: "approved", b: "rejected", cc: "approved"}, final
        # 终态不可逆：再审一次全部 409
        for item_id, decision in [(a, "rejected"), (b, "approved"), (cc, "rejected")]:
            status, resp = _review(c, iid, item_id, decision)
            _assert_error(status, resp, 409, "import_state_conflict", f"final:{item_id}")
    finally:
        _stop(srv)


# ---------------------------------------------------------------------------
# A11 重复导入不重置审核状态
# ---------------------------------------------------------------------------

def t11_reimport_keeps_review_state():
    d = _new_dir()
    srv, c = _start(d)
    try:
        content = "castle 城堡\napple, 苹果\n"
        body = _create(c, content, "a.txt")
        iid = body["import_id"]
        items = _items(c, iid)
        status, rev = _review(c, iid, items[0]["item_id"], "rejected", note="不需要")
        assert status == 200, rev
        status, rev2 = _review(c, iid, items[1]["item_id"], "approved")
        assert status == 200, rev2
        before = (d / IMPORTS_FILE).read_bytes()

        for _ in range(3):
            again = _create(c, content, "a.txt", expect=200)
            assert again["created"] is False and again["import_id"] == iid, again
        assert (d / IMPORTS_FILE).read_bytes() == before, "幂等命中不得写文件"

        after = _items(c, iid)
        assert after[0]["status"] == "rejected" and after[0]["review_note"] == "不需要"
        assert after[0]["reviewed_at"] == rev["reviewed_at"]
        assert after[1]["status"] == "approved" and after[1]["reviewed_at"] == rev2["reviewed_at"]

        # 换 filename / 换 format / 换 child 都是新 import，状态互不影响
        n2 = _create(c, content, "a2.txt")
        n3 = _create(c, content, "a.txt", fmt="csv")
        n4 = _create(c, content, "a.txt", child_id="kidB")
        assert len({iid, n2["import_id"], n3["import_id"], n4["import_id"]}) == 4
        assert all(i["status"] == "pending" for i in _items(c, n2["import_id"]))
        assert all(i["status"] == "pending" for i in _items(c, n4["import_id"], "kidB"))
        assert _items(c, iid)[0]["status"] == "rejected"
    finally:
        _stop(srv)


# ---------------------------------------------------------------------------
# A12 导出候选
# ---------------------------------------------------------------------------

def t12_export_candidates():
    d = _new_dir()
    srv, c = _start(d)
    try:
        body = _create(c, "castle 城堡\napple, 苹果\nappl e  苹果\nTom is a boy.\n12\n", "a.txt")
        iid = body["import_id"]
        items = _items(c, iid)
        castle_item = _first_word_item(items, "castle")
        apple_item = _first_word_item(items, "apple")
        assert _review(c, iid, castle_item["item_id"], "approved")[0] == 200
        assert _review(c, iid, apple_item["item_id"], "rejected")[0] == 200
        for item in items:
            if item["kind"] in ("needs_review", "sentence", "skipped"):
                assert _review(c, iid, item["item_id"], "approved")[0] == 200

        imports_before = (d / IMPORTS_FILE).read_bytes()
        status, exp = _export(c, iid)
        assert status == 200, exp
        assert exp["child_id"] == "default" and exp["import_id"] == iid
        assert exp["entry_count"] == 1, exp
        assert (d / IMPORTS_FILE).read_bytes() == imports_before, "导出不得改写导入草稿"

        path = Path(exp["export_path"])
        assert path.name == "reading_import_candidates_default.json"
        payload = _read_json(path)
        assert payload["not_kb_written"] is True and payload["not_pending_written"] is True
        assert payload["export_kind"] == "parent_import_review" and payload["schema_version"] == 1
        assert payload["child_id"] == "default"
        entries = payload["entries"]
        assert len(entries) == 1
        entry = entries[0]
        assert entry["word"] == "castle" and entry["meaning"] == "城堡"
        assert entry["import_id"] == iid and entry["filename"] == "a.txt"
        assert entry["sources"] == [{"line_no": 1, "raw_line": "castle 城堡"}]
        assert entry["cross_import_duplicates"] is False
        canonical = json.dumps(entries, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        assert hashlib.sha256(canonical.encode("utf-8")).hexdigest() == payload["export_hash"]
        assert payload["export_hash"] == exp["export_hash"]

        # 重复导出内容确定
        status, exp2 = _export(c, iid)
        assert status == 200 and exp2["export_hash"] == exp["export_hash"]
        payload2 = _read_json(path)
        assert payload2["entries"] == entries and payload2["export_hash"] == payload["export_hash"]

        # 不同 child 默认导出文件互不覆盖
        b_body = _create(c, "pear 梨\n", "b.txt", child_id="kidB")
        b_items = _items(c, b_body["import_id"], "kidB")
        assert _review(c, b_body["import_id"], b_items[0]["item_id"], "approved", child_id="kidB")[0] == 200
        status, exp_b = _export(c, b_body["import_id"], child_id="kidB")
        assert status == 200 and exp_b["entry_count"] == 1, exp_b
        assert Path(exp_b["export_path"]).name == "reading_import_candidates_kidB.json"
        b_payload = _read_json(Path(exp_b["export_path"]))
        assert [e["word"] for e in b_payload["entries"]] == ["pear"]
        assert _read_json(path)["entries"] == entries, "另一 child 的导出不得覆盖本 child 文件"

        # 导出不写 KB / pending / stories / progress / profile / 讲解缓存
        names = sorted(p.name for p in d.iterdir())
        assert names == ["reading_import_candidates_default.json",
                         "reading_import_candidates_kidB.json", IMPORTS_FILE], names

        # 无 approved 条目时导出空文件且哈希稳定（换到没有任何已通过条目的 child）
        empty_body = _create(c, "plum 李子\n", "c.txt", child_id="kidC")
        status, exp_empty = _export(c, empty_body["import_id"], child_id="kidC")
        assert status == 200 and exp_empty["entry_count"] == 0, exp_empty
        assert Path(exp_empty["export_path"]).name == "reading_import_candidates_kidC.json"
        empty_payload = _read_json(Path(exp_empty["export_path"]))
        assert empty_payload["entries"] == []
        assert empty_payload["export_hash"] == hashlib.sha256(b"[]").hexdigest()
    finally:
        _stop(srv)


# ---------------------------------------------------------------------------
# A13 改判不可撤销 + 跨 import 同词
# ---------------------------------------------------------------------------

def t13_rejudge_and_cross_import_duplicates():
    d = _new_dir()
    srv, c = _start(d)
    try:
        first = _create(c, "castle 城堡\n", "v1.txt")
        iid1 = first["import_id"]
        item1 = _items(c, iid1)[0]
        assert _review(c, iid1, item1["item_id"], "approved")[0] == 200
        # 改判被拒
        status, resp = _review(c, iid1, item1["item_id"], "rejected")
        _assert_error(status, resp, 409, "import_state_conflict", "rejudge")

        # 家长改用另一份资料重新表达「不要这个词」
        second = _create(c, "castle 城堡\n", "v2.txt")
        iid2 = second["import_id"]
        item2 = _items(c, iid2)[0]
        assert _review(c, iid2, item2["item_id"], "rejected")[0] == 200
        status, exp = _export(c, iid1)
        assert status == 200 and exp["entry_count"] == 1, exp
        entries = _read_json(Path(exp["export_path"]))["entries"]
        assert [e["import_id"] for e in entries] == [iid1], entries
        assert entries[0]["cross_import_duplicates"] is False

        # 第三个 import 也通过 → 同词两条、各自 provenance、标 cross_import_duplicates
        third = _create(c, "castle 城堡\n", "v3.txt")
        iid3 = third["import_id"]
        item3 = _items(c, iid3)[0]
        assert _review(c, iid3, item3["item_id"], "approved")[0] == 200
        status, exp3 = _export(c, iid3)
        assert status == 200 and exp3["entry_count"] == 2, exp3
        entries = _read_json(Path(exp3["export_path"]))["entries"]
        assert sorted(e["import_id"] for e in entries) == sorted([iid1, iid3])
        assert all(e["word"] == "castle" for e in entries)
        assert all(e["cross_import_duplicates"] is True for e in entries), entries
        assert {e["filename"] for e in entries} == {"v1.txt", "v3.txt"}
        assert [e["item_id"] for e in entries] == sorted(e["item_id"] for e in entries)
        # 被 rejected 的第二个 import 不进导出
        assert iid2 not in json.dumps(entries, ensure_ascii=False)
    finally:
        _stop(srv)


# ---------------------------------------------------------------------------
# A14 零侵入
# ---------------------------------------------------------------------------

def t14_zero_intrusion():
    src = _code_only((HERE / "reading_import.py").read_text(encoding="utf-8"))
    forbidden_imports = re.findall(
        r"^\s*(?:import|from)\s+(kb|reading|reading_pending|reading_engine|reading_records|"
        r"reading_llm|reading_profile|reading_report|reading_explain|training)\b",
        src, flags=re.MULTILINE)
    assert forbidden_imports == [], f"reading_import 不得 import 业务模块：{forbidden_imports}"
    for token in ("add_words", "import_word_text", "confirm_words", "reject_words",
                  "reading_pending_words.json", "reading_stories.json", "reading_progress.json",
                  "reading_profile.json", "reading_explain_cache.json",
                  "urllib", "http.client", "socket", "subprocess", "eval(", "exec(", "openai"):
        assert token not in src, f"reading_import 不得出现 {token}"

    d = _new_dir()
    preset = {
        "reading_progress.json": json.dumps({"schema_version": 1, "children": {}}, ensure_ascii=False) + "\n",
        "reading_stories.json": json.dumps({"schema_version": 1, "stories": {}}, ensure_ascii=False) + "\n",
        "reading_profile.json": json.dumps({"schema_version": 1, "children": {}}, ensure_ascii=False) + "\n",
        "reading_explain_cache.json": json.dumps({"schema_version": 1, "entries": {}}, ensure_ascii=False) + "\n",
        "reading_pending_words.json": json.dumps({"schema_version": 1, "words": []}, ensure_ascii=False) + "\n",
        "scene_glossary.json": json.dumps({"schema_version": 1, "entries": []}, ensure_ascii=False) + "\n",
    }
    for name, text in preset.items():
        (d / name).write_text(text, encoding="utf-8")
    before = _snapshot(d)

    srv, c = _start(d)
    try:
        body = _create(c, "castle 城堡\napple, 苹果\n", "a.txt")
        iid = body["import_id"]
        items = _items(c, iid)
        assert _review(c, iid, items[0]["item_id"], "approved")[0] == 200
        assert _export(c, iid)[0] == 200
        after = _snapshot(d)
        for name, blob in before.items():
            assert after.get(name) == blob, f"{name} 被改动"
        added = sorted(set(after) - set(before))
        assert added == ["reading_import_candidates_default.json", IMPORTS_FILE], added
        # 导出文件明确标注未写入 KB / pending
        payload = _read_json(d / "reading_import_candidates_default.json")
        assert payload["not_kb_written"] is True and payload["not_pending_written"] is True
    finally:
        _stop(srv)


# ---------------------------------------------------------------------------
# A15 API 路由与错误码
# ---------------------------------------------------------------------------

def t15_api_routes_and_error_codes():
    d = _new_dir()
    srv, c = _start(d)
    try:
        before = _snapshot(d)
        status, body = c.call("GET", "/api/reading/imports")
        assert status == 200 and body["ok"] is True and body["child_id"] == "default"
        assert body["mode"] == "fake" and body["imports"] == []
        status, body = c.call("GET", "/api/reading/imports?child_id=kidB")
        assert status == 200 and body["child_id"] == "kidB" and body["imports"] == []
        status, body = c.call("GET", "/api/reading/imports?child_id=bad%20id")
        _assert_error(status, body, 400, "invalid_request", "bad_child_query")
        assert _snapshot(d) == before, "GET 不得写文件"

        created = _create(c, "castle 城堡\n", "a.txt")
        iid = created["import_id"]
        item_id = _items(c, iid)[0]["item_id"]

        status, body = _detail(c, iid)
        assert status == 200 and body["import"]["import_id"] == iid and body["ok"] is True
        status, body = _review(c, iid, item_id, "approved")
        assert status == 200 and body["status"] == "approved" and body["item_id"] == item_id
        status, body = _export(c, iid)
        assert status == 200 and body["entry_count"] == 1 and body["ok"] is True

        # 错误码矩阵
        status, body = _detail(c, "imp_" + "0" * 16)
        _assert_error(status, body, 404, "import_not_found", "detail_404")
        status, body = _detail(c, "not-an-id")
        _assert_error(status, body, 400, "invalid_request", "detail_bad_id")
        status, body = c.call("GET", "/api/reading/imports/..%2f..%2fetc")
        _assert_error(status, body, 400, "invalid_request", "detail_traversal")
        status, body = c.call("GET", "/api/reading/imports/")
        _assert_error(status, body, 400, "invalid_request", "detail_empty")
        status, body = _review(c, iid, f"{iid}:9999", "approved")
        _assert_error(status, body, 404, "item_not_found", "review_404")
        status, body = _review(c, iid, item_id, "rejected")
        _assert_error(status, body, 409, "import_state_conflict", "review_409")
        status, body = c.call("POST", "/api/reading/imports",
                              {"filename": "a.txt", "content": "x", "format": "pdf"})
        _assert_error(status, body, 400, "unsupported_format", "create_400")
        status, body = c.call("POST", "/api/reading/imports",
                              {"filename": "a.txt", "content": "a" * 32001})
        _assert_error(status, body, 413, "import_too_large", "create_413")
        status, body = c.call("POST", f"/api/reading/imports/{iid}/bogus", {})
        _assert_error(status, body, 404, "not_found", "unknown_subroute")
        status, body = c.call("POST", f"/api/reading/imports/{iid}/items/{item_id}/bogus", {})
        _assert_error(status, body, 404, "not_found", "unknown_item_route")
        status, body = c.call("POST", f"/api/reading/imports/{iid}/export?child_id=bad%20id", {})
        _assert_error(status, body, 400, "invalid_request", "export_bad_child")
        status, body = c.call("POST", f"/api/reading/imports/{iid}/export", {"child_id": "kidB"})
        _assert_error(status, body, 400, "invalid_request", "export_child_mismatch")
        status, body = c.call("POST", f"/api/reading/imports/imp_{'0' * 16}/export", {})
        _assert_error(status, body, 404, "import_not_found", "export_404")

        # 错误响应不泄露原文
        assert "castle" not in json.dumps(body, ensure_ascii=False)
        # 新增错误码都有中文文案
        for code in ("import_not_found", "item_not_found", "import_corrupt", "import_write_failed",
                     "import_too_large", "unsupported_format", "import_state_conflict"):
            assert code in rs.ERROR_MESSAGES, code
            assert rs.ERROR_MESSAGES[code].strip(), code
    finally:
        _stop(srv)


# ---------------------------------------------------------------------------
# A16 响应不外泄家长原文
# ---------------------------------------------------------------------------

def t16_responses_do_not_leak_original_text():
    d = _new_dir()
    srv, c = _start(d)
    try:
        long_line = "harbor " + "港" * 300
        content = f"castle 城堡\n{long_line}\napple, 苹果\n"
        created = _create(c, content, "a.txt")
        iid = created["import_id"]
        items = _items(c, iid)
        status, rev = _review(c, iid, items[0]["item_id"], "approved")
        assert status == 200
        status, exp = _export(c, iid)
        assert status == 200

        blobs = [
            json.dumps(created, ensure_ascii=False),
            json.dumps({"detail": _detail(c, iid)[1]}, ensure_ascii=False),
            json.dumps(rev, ensure_ascii=False),
            json.dumps(exp, ensure_ascii=False),
            json.dumps(c.call("GET", "/api/reading/imports")[1], ensure_ascii=False),
            (d / "reading_import_candidates_default.json").read_text(encoding="utf-8"),
        ]
        for blob in blobs:
            assert content not in blob, "响应 / 导出不得包含家长原文全文"
            assert long_line not in blob, "响应 / 导出不得包含超长原文行"

        detail_items = _detail(c, iid)[1]["import"]["items"]
        for item in detail_items:
            for src in item["sources"]:
                assert len(src["raw_line"]) <= 201, src
        long_item = [i for i in detail_items if i["sources"][0]["line_no"] == 2][0]
        assert long_item["sources"][0]["raw_line"].endswith("…")
        # 错误响应同样不回显原文
        status, resp = c.call("POST", "/api/reading/imports",
                              {"filename": "a.txt", "content": content, "format": "pdf"})
        assert status == 400 and content not in json.dumps(resp, ensure_ascii=False)
    finally:
        _stop(srv)


# ---------------------------------------------------------------------------
# A17 双 child 隔离
# ---------------------------------------------------------------------------

def t17_two_children_isolated():
    d = _new_dir()
    srv, c = _start(d)
    try:
        a_body = _create(c, "castle 城堡\napple, 苹果\n", "a.txt", child_id="kidA")
        a_id = a_body["import_id"]
        a_items = _items(c, a_id, "kidA")
        assert _review(c, a_id, a_items[0]["item_id"], "approved", child_id="kidA")[0] == 200

        status, b_list = c.call("GET", "/api/reading/imports?child_id=kidB")
        assert status == 200 and b_list["imports"] == [], b_list
        status, resp = _detail(c, a_id, "kidB")
        _assert_error(status, resp, 404, "import_not_found", "cross_child_detail")
        status, resp = _review(c, a_id, a_items[1]["item_id"], "approved", child_id="kidB")
        _assert_error(status, resp, 404, "import_not_found", "cross_child_review")
        status, resp = _export(c, a_id, "kidB")
        _assert_error(status, resp, 404, "import_not_found", "cross_child_export")

        b_body = _create(c, "pear 梨\n", "b.txt", child_id="kidB")
        b_id = b_body["import_id"]
        assert b_id != a_id
        b_items = _items(c, b_id, "kidB")
        assert _review(c, b_id, b_items[0]["item_id"], "rejected", child_id="kidB")[0] == 200

        # A 的审核不影响 B；B 的审核不影响 A
        assert [i["status"] for i in _items(c, a_id, "kidA")] == ["approved", "pending"]
        assert [i["status"] for i in _items(c, b_id, "kidB")] == ["rejected"]

        status, exp_a = _export(c, a_id, "kidA")
        assert status == 200 and exp_a["entry_count"] == 1, exp_a
        status, exp_b = _export(c, b_id, "kidB")
        assert status == 200 and exp_b["entry_count"] == 0, exp_b
        a_payload = _read_json(Path(exp_a["export_path"]))
        b_payload = _read_json(Path(exp_b["export_path"]))
        assert [e["word"] for e in a_payload["entries"]] == ["castle"]
        assert b_payload["entries"] == []
        assert "kidB" not in json.dumps(a_payload, ensure_ascii=False)
        assert "kidA" not in json.dumps(b_payload, ensure_ascii=False)
        assert a_payload["child_id"] == "kidA" and b_payload["child_id"] == "kidB"

        # 同一份内容在两个 child 下是两个独立 import
        same = _create(c, "castle 城堡\napple, 苹果\n", "a.txt", child_id="kidB")
        assert same["import_id"] != a_id
        assert all(i["status"] == "pending" for i in _items(c, same["import_id"], "kidB"))
    finally:
        _stop(srv)


# ---------------------------------------------------------------------------
# A18 与阶段1 kb 判定对照（kb 仅内存实例，不写任何文件）
# ---------------------------------------------------------------------------

SHARED_TEXT = "\n".join([
    "Unit3:",
    "城堡 (castle)",
    "apple, 苹果",
    "banana\t香蕉",
    "cherry  樱桃",
    "date 日期",
    "12",
    "Unit 3",
    "Tom is a boy.",
    "appl e  苹果",
    "teacher's 老师的",
    "苹果",
    "elder, 接骨木; fig, 无花果",
    "12 页",
])


def t18_matches_stage1_kb():
    import kb  # 仅内存实例：KnowledgeBase() 不读写任何文件

    kb_res = kb.KnowledgeBase().import_word_text(SHARED_TEXT)
    items, stats = ri.parse_content(SHARED_TEXT, "text")

    a_words = {i["word"] for i in items if i["kind"] == "word"}
    assert a_words == set(kb_res["added"]), (a_words, kb_res["added"])

    a_needs = {i["word_raw"] for i in items if i["kind"] == "needs_review"}
    kb_needs = {n["word_part"] for n in kb_res["needs_review"]}
    assert a_needs == kb_needs, (a_needs, kb_needs)

    kb_skipped = kb_res["skipped"]
    for reason, a_reason in (("page_number", "page_number"), ("header", "header")):
        kb_count = sum(1 for s in kb_skipped if s.get("reason") == reason)
        a_count = sum(1 for i in items if i["kind"] == "skipped" and i["reason"] == a_reason)
        assert kb_count == a_count == 1, (reason, kb_count, a_count)

    kb_sentences = [s for s in kb_skipped if s.get("reason") == "sentence_like"]
    a_sentences = [i for i in items if i["kind"] == "sentence"]
    assert len(kb_sentences) == len(a_sentences) == 1
    assert kb_sentences[0]["line"] == a_sentences[0]["text"], (kb_sentences, a_sentences)

    kb_invalid = {s["word"] for s in kb_skipped if s.get("reason") == "invalid_word"}
    a_invalid = {i["word_raw"] for i in items if i["kind"] == "skipped" and i["reason"] == "invalid_word"}
    assert kb_invalid == a_invalid, (kb_invalid, a_invalid)

    assert stats["lines"] == len(SHARED_TEXT.splitlines())
    assert stats["word_items"] == len(a_words)
    # A1 与阶段1 的唯一语义差异：整句从 skipped/sentence_like 变为 sentence 草稿（设计稿 §10③）
    assert all(i["kind"] != "skipped" or i["reason"] != "sentence_like" for i in items)


# ---------------------------------------------------------------------------
# A19 零模型调用
# ---------------------------------------------------------------------------

def t19_zero_model_calls():
    calls: list[str] = []
    originals = {}

    def wrap(name: str):
        target = getattr(reading_llm, name)

        def wrapper(*args, **kwargs):
            calls.append(name)
            return target(*args, **kwargs)

        originals[name] = target
        setattr(reading_llm, name, wrapper)

    d = _new_dir()
    srv, c = _start(d)
    try:
        for name in ("load_llm_config", "create_generation_context_for_config",
                     "resolve_api_key", "validate_llm_config"):
            wrap(name)
        provider = reading_llm.OpenAICompatibleProvider
        originals["generate"] = provider.generate
        originals["_request_once"] = provider._request_once

        def gen(self, prompt, attempt):
            calls.append("OpenAICompatibleProvider.generate")
            raise AssertionError("A1 不得调用模型")

        def req(self, payload, api_key, ctx):
            calls.append("OpenAICompatibleProvider._request_once")
            raise AssertionError("A1 不得发起模型请求")

        provider.generate = gen
        provider._request_once = req
        try:
            body = _create(c, "castle 城堡\napple, 苹果\nappl e  苹果\n", "a.txt")
            iid = body["import_id"]
            items = _items(c, iid)
            assert _review(c, iid, items[0]["item_id"], "approved")[0] == 200
            assert _review(c, iid, items[1]["item_id"], "rejected")[0] == 200
            assert _export(c, iid)[0] == 200
            assert c.call("GET", "/api/reading/imports")[0] == 200
        finally:
            provider.generate = originals["generate"]
            provider._request_once = originals["_request_once"]
            for name, target in originals.items():
                if name not in ("generate", "_request_once"):
                    setattr(reading_llm, name, target)
        assert calls == [], f"A1 期间出现了模型相关调用：{calls}"

        # 静态证据：reading_import 与导入路由不引用模型模块
        src = _code_only((HERE / "reading_import.py").read_text(encoding="utf-8"))
        assert "reading_llm" not in src
        server_src = (HERE / "reading_server.py").read_text(encoding="utf-8")
        handlers = server_src.split("# -- 第二阶段 A1")[1].split("# -- 第二阶段 G")[0]
        assert "reading_llm" not in handlers and "llm" not in handlers.lower()
    finally:
        _stop(srv)


# ---------------------------------------------------------------------------
# A20 冻结哈希 + 全部回归
# ---------------------------------------------------------------------------

def _build_baseline() -> dict:
    f = _read_json(F_HASHES)
    base = {}
    for section in ("unchanged_files", "modified_files", "new_files"):
        for rel, info in f.get(section, {}).items():
            base[rel] = info["current"]
    return base


def t20_frozen_hashes_and_regression():
    baseline = _build_baseline()
    assert len(baseline) == 43, len(baseline)
    unchanged = {}
    modified = {}
    for rel, old in baseline.items():
        path = HERE / rel
        assert path.exists(), f"基线文件缺失：{rel}"
        cur = _hash_file(path)
        if rel in MODIFIED_FILES:
            assert cur != old, f"{rel} 应已按 A1 授权变更"
            modified[rel] = {"baseline": old, "current": cur}
        else:
            assert cur == old, f"冻结文件被改动：{rel}\n基线 {old}\n当前 {cur}"
            unchanged[rel] = {"baseline": old, "current": cur}
    assert set(modified) == set(MODIFIED_FILES), modified
    assert len(unchanged) == 42, len(unchanged)

    new_files = {}
    for rel in NEW_FILES:
        path = HERE / rel
        assert path.exists(), f"新增文件缺失：{rel}"
        new_files[rel] = {"current": _hash_file(path)}

    payload = {
        "baseline_source": ["docs/phase2-f/frozen_hashes.json"],
        "baseline_sha": "552c8187c122e49c0fedd8ceedec16fc5106b814",
        "unchanged_count": len(unchanged),
        "modified_files": modified,
        "new_files": new_files,
        "unchanged_files": unchanged,
        "notes": ("A1 基线 = F 冻结状态（43 项）；docs/phase2-f、phase2-g、phase2-b1 三份冻结记录"
                  "保持原样不覆盖，回归用 try/finally 逐字节恢复并断言。"
                  "reading_imports.json 为仓库内空骨架，运行时会被真实导入内容覆盖，属预期变化。"),
    }
    _write_json(A_HASHES, payload)

    b1_before = B1_HASHES.read_bytes()
    g_before = G_HASHES.read_bytes()
    f_before = F_HASHES.read_bytes()
    try:
        # 顺序必须是先 G 后 B1：B1 验收会按当前工作区重写 docs/phase2-b1/frozen_hashes.json，
        # 而 G 的基线正是从该文件读取；先跑 B1 会让 G 把含 A 改动的哈希当成 B1 基线。
        # 每个套件跑完立即恢复三份冻结记录，避免后跑的套件读到被改写的基线。
        _run_suite_protected([sys.executable, "acceptance_d2_6_g.py"],
                             ["D2-6-G RESULT: 15/15 PASSED"], "G")
        _run_suite_protected([sys.executable, "acceptance_d2_6_b1.py"],
                             ["D2-6-B1 RESULT: 13/13 PASSED"], "B1")
        _run_suite_protected([sys.executable, "acceptance_d2_6_f.py"],
                             ["D2-6-F RESULT: 19/19 PASSED"], "F")
        _run_suite_protected([sys.executable, "acceptance_d2_5_2.py"],
                             ["D2-5-2 RESULT: 18/18 PASSED"], "D2-5-2")
        _run_suite_protected([sys.executable, "acceptance_d2_5_3.py"],
                             ["D2-5-3 RESULT: 15/15 PASSED"], "D2-5-3")
        _run_suite_protected(["node", "frontend_submit_lock_test.mjs"],
                             ["FRONTEND SUBMIT LOCK: 3/3 PASSED"], "frontend submit lock")
        _run_suite_protected([sys.executable, "acceptance_d2_4.py"],
                             ["OFFLINE_STATIC: PASS", "OFFLINE_REGRESSION: PASS", "OFFLINE: PASS",
                              "LIVE: SKIPPED", "D2-4-S4: OFFLINE PASS / LIVE PENDING"], "D2-4 offline")
        _run_suite_protected([sys.executable, "acceptance_d2_5_4.py"],
                             ["D2-5-4 RESULT: 8/8 PASSED"], "D2-5-4")
    finally:
        for path, blob in ((B1_HASHES, b1_before), (G_HASHES, g_before), (F_HASHES, f_before)):
            if not path.exists() or path.read_bytes() != blob:
                path.write_bytes(blob)
    assert B1_HASHES.read_bytes() == b1_before, "B1 冻结记录被改动"
    assert G_HASHES.read_bytes() == g_before, "G 冻结记录被改动"
    assert F_HASHES.read_bytes() == f_before, "F 冻结记录被改动"


# ---------------------------------------------------------------------------

def main():
    backend_only = "--backend-only" in sys.argv
    check("A01_text_import_and_idempotent", t01_text_import_and_idempotent)
    check("A02_csv_rules", t02_csv_rules)
    check("A03_invalid_inputs", t03_invalid_inputs)
    check("A04_limits", t04_limits)
    check("A05_original_text_not_persisted", t05_original_text_not_persisted)
    check("A06_classification_branches", t06_classification_branches)
    check("A07_size_limits_distinguished", t07_size_limits_distinguished)
    check("A08_skeleton_and_corrupt", t08_skeleton_and_corrupt)
    check("A09_atomic_write", t09_atomic_write)
    check("A10_review_state_machine", t10_review_state_machine)
    check("A11_reimport_keeps_review_state", t11_reimport_keeps_review_state)
    check("A12_export_candidates", t12_export_candidates)
    check("A13_rejudge_and_cross_import_duplicates", t13_rejudge_and_cross_import_duplicates)
    check("A14_zero_intrusion", t14_zero_intrusion)
    check("A15_api_routes_and_error_codes", t15_api_routes_and_error_codes)
    check("A16_responses_do_not_leak_original_text", t16_responses_do_not_leak_original_text)
    check("A17_two_children_isolated", t17_two_children_isolated)
    check("A18_matches_stage1_kb", t18_matches_stage1_kb)
    check("A19_zero_model_calls", t19_zero_model_calls)
    if backend_only:
        print(f"D2-6-A BACKEND: {len(results)}/19 PASSED")
        return
    check("A20_frozen_hashes_and_regression", t20_frozen_hashes_and_regression)
    print(f"D2-6-A RESULT: {len(results)}/20 PASSED")


if __name__ == "__main__":
    main()
