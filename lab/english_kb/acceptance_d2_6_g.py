"""第二阶段 G 验收：个性化基础（头像 / 主题 / 伙伴 / 星星，15 项）。

设计稿：PHASE2_G_DESIGN.md（v2，GPT 授权，固定 SHA f099cb79d769475d5bcfd7c052ba75bdd0524763）。

边界与约定：
- 只跑 fake 模式，不联网；G 全程零 LLM、零外部资源；
- 只新增 reading_profile.py / reading_profile.json / acceptance_d2_6_g.py；
  只改 reading_server.py / frontend/app.js / frontend/styles.css；
- 基线 = B1 冻结状态（docs/d2-5-4/frozen_hashes.json + docs/phase2-b1/frozen_hashes.json 合成，共 38 项），
  其余 35 项哈希必须不变；B1 冻结记录不得被覆盖；
- 不改任何测试文件；本脚本自身即 G 的验收测试。
"""
from __future__ import annotations

import hashlib
import json
import re
import subprocess
import sys
import tempfile
import threading
import urllib.error
import urllib.request
from pathlib import Path

import reading_profile as rp
import reading_records
import reading_server as rs

HERE = Path(__file__).resolve().parent
FIXTURE = HERE / "reading_fake_fixture.json"
D54_HASHES = HERE / "docs" / "d2-5-4" / "frozen_hashes.json"
B1_HASHES = HERE / "docs" / "phase2-b1" / "frozen_hashes.json"
G_HASHES = HERE / "docs" / "phase2-g" / "frozen_hashes.json"

MODIFIED_FILES = ["reading_server.py", "frontend/app.js", "frontend/styles.css"]
NEW_FILES = ["reading_profile.py", "reading_profile.json", "acceptance_d2_6_g.py"]

PROFILE_PATH = "reading_profile.json"
PROGRESS_PATH = "reading_progress.json"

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


class Client:
    def __init__(self, port: int):
        self.base = f"http://127.0.0.1:{port}"

    def call(self, method: str, path: str, payload=None):
        data = None if payload is None else json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(self.base + path, data=data, method=method,
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                raw = resp.read().decode("utf-8")
                try:
                    body = json.loads(raw)
                except json.JSONDecodeError:
                    body = raw
                return resp.status, body
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8")
            try:
                body = json.loads(raw)
            except json.JSONDecodeError:
                body = raw
            return exc.code, body


def _start(data_dir: Path, **kwargs):
    srv = rs.create_server(data_dir, **kwargs)
    thread = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
    thread.start()
    return srv, Client(srv.server_address[1])


def _stop(srv):
    srv.shutdown()
    srv.server_close()


def _run_suite(cmd: list[str], markers: list[str], label: str) -> None:
    proc = subprocess.run(cmd, cwd=str(HERE), capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=900)
    out = (proc.stdout or "") + "\n" + (proc.stderr or "")
    assert proc.returncode == 0, f"{label} exit={proc.returncode}\n{out[-2500:]}"
    for marker in markers:
        assert marker in out, f"{label} missing marker {marker!r}\n{out[-2000:]}"


def make_record(attempt_id: str, child_id: str, score, total: int = 3) -> dict:
    answers = [{"question_id": f"q{i + 1}", "selected_option": "A"} for i in range(total)]
    return {
        "attempt_id": attempt_id,
        "child_id": child_id,
        "story_key": "story_g#v1",
        "story_id": "story_g",
        "story_version": 1,
        "scene_id": "taoyuan_oath",
        "story_title": "G 验收故事",
        "answers": answers,
        "results": [{"question_id": a["question_id"], "selected_option": "A", "correct_option": "A",
                     "is_correct": True, "evidence": "A."} for a in answers],
        "score": score,
        "total": total,
        "submitted_at": "2026-12-24T10:00:00+08:00",
        "source": "acceptance_d2_6_g",
    }


def _seed_attempts(data_dir: Path, per_child: dict) -> None:
    """用冻结模块的写入路径造合法记录（score 为非负整数）。"""
    store = reading_records.ReadingRecordStore(data_dir / PROGRESS_PATH)
    n = 0
    for child_id, scores in per_child.items():
        for score in scores:
            n += 1
            store.save_attempt(make_record(f"att_g_{n:04d}", child_id, score))


def _write_raw_progress(data_dir: Path, per_child: dict) -> None:
    """直接落盘 progress，用于构造非法 score（绕过模块自身的记录校验）。"""
    children = {}
    for child_id, records in per_child.items():
        children[child_id] = {"attempts": {r["attempt_id"]: r for r in records}}
    data = {"schema_version": reading_records.PROGRESS_SCHEMA_VERSION, "children": children}
    (data_dir / PROGRESS_PATH).write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _profile_path(data_dir: Path) -> Path:
    return data_dir / PROFILE_PATH


def _start_fake(data_dir: Path):
    return _start(data_dir, mode="fake", fixture_path=FIXTURE)


# ---------------------------------------------------------------------------
# 01 首次启动默认 profile
# ---------------------------------------------------------------------------

def t01_default_profile_on_first_start():
    with tempfile.TemporaryDirectory() as d:
        data_dir = Path(d)
        srv, cli = _start_fake(data_dir)
        try:
            st, body = cli.call("GET", "/api/reading/profile")
            assert st == 200 and body["ok"] is True, body
            assert body["child_id"] == "default"
            assert body["avatar_id"] == rp.DEFAULT_AVATAR_ID
            assert body["theme_id"] == rp.DEFAULT_THEME_ID
            assert body["companion_id"] == rp.DEFAULT_COMPANION_ID
            assert body["stars"] == 0
            assert body["star_rule"] == rp.STAR_RULE
            opts = body["options"]
            assert [a["id"] for a in opts["avatars"]] == list(rp.AVATAR_IDS)
            assert [t["id"] for t in opts["themes"]] == list(rp.THEME_IDS)
            assert [c["id"] for c in opts["companions"]] == list(rp.COMPANION_IDS)
            for group in ("avatars", "themes", "companions"):
                for item in opts[group]:
                    assert set(item.keys()) == {"id", "label_zh"}, item
                    assert isinstance(item["label_zh"], str) and item["label_zh"]
            skeleton = _read_json(HERE / PROFILE_PATH)
            assert skeleton["schema_version"] == rp.PROFILE_SCHEMA_VERSION
            assert isinstance(skeleton["children"], dict)
            assert not _profile_path(data_dir).exists(), "首次启动不得落盘 profile 文件"
        finally:
            _stop(srv)


# ---------------------------------------------------------------------------
# 02 options 与 stars 派生；两个 child 星星不串号
# ---------------------------------------------------------------------------

def t02_stars_per_child_and_options():
    with tempfile.TemporaryDirectory() as d:
        data_dir = Path(d)
        _seed_attempts(data_dir, {"kid_a": [3, 2], "kid_b": [1]})
        srv, cli = _start_fake(data_dir)
        try:
            st, a = cli.call("GET", "/api/reading/profile?child_id=kid_a")
            assert st == 200 and a["stars"] == 5, a
            st, b = cli.call("GET", "/api/reading/profile?child_id=kid_b")
            assert st == 200 and b["stars"] == 1, b
            st, c = cli.call("GET", "/api/reading/profile?child_id=default")
            assert st == 200 and c["stars"] == 0, c
            assert a["child_id"] == "kid_a" and b["child_id"] == "kid_b"
            assert a["options"] == c["options"]
        finally:
            _stop(srv)


# ---------------------------------------------------------------------------
# 03 单字段更新只改该字段
# ---------------------------------------------------------------------------

def t03_single_field_update_keeps_others():
    with tempfile.TemporaryDirectory() as d:
        data_dir = Path(d)
        srv, cli = _start_fake(data_dir)
        try:
            st, body = cli.call("POST", "/api/reading/profile", {"child_id": "default", "avatar_id": "scholar_3"})
            assert st == 200, body
            assert body["avatar_id"] == "scholar_3"
            assert body["theme_id"] == rp.DEFAULT_THEME_ID
            assert body["companion_id"] == rp.DEFAULT_COMPANION_ID
            assert isinstance(body["updated_at"], str) and body["updated_at"]
            st, body2 = cli.call("POST", "/api/reading/profile", {"theme_id": "night"})
            assert st == 200, body2
            assert body2["avatar_id"] == "scholar_3", "未提交字段必须保持原值"
            assert body2["theme_id"] == "night"
            assert body2["companion_id"] == rp.DEFAULT_COMPANION_ID
            st, body3 = cli.call("POST", "/api/reading/profile",
                                 {"companion_id": "fox", "avatar_id": "scholar_6"})
            assert st == 200 and body3["companion_id"] == "fox" and body3["avatar_id"] == "scholar_6"
            assert body3["theme_id"] == "night"
        finally:
            _stop(srv)


# ---------------------------------------------------------------------------
# 04 非法请求 → 400 且不写文件
# ---------------------------------------------------------------------------

def t04_illegal_requests_rejected_without_write():
    with tempfile.TemporaryDirectory() as d:
        data_dir = Path(d)
        srv, cli = _start_fake(data_dir)
        try:
            bad_bodies = [
                {"avatar_id": "scholar_99"},
                {"avatar_id": 1},
                {"avatar_id": None},
                {"avatar_id": "scholar_1", "extra": "x"},
                {},
                {"child_id": "bad id!"},
                {"child_id": 123, "avatar_id": "scholar_1"},
                {"theme_id": "paper", "companion_id": "dragon"},
                {"theme_id": ["paper"]},
                {"avatar_id": "scholar_1", "theme_id": "PAPER"},
            ]
            for payload in bad_bodies:
                st, body = cli.call("POST", "/api/reading/profile", payload)
                assert st == 400, (payload, st, body)
                assert body["error"]["code"] == "invalid_request", (payload, body)
            st, body = cli.call("GET", "/api/reading/profile?child_id=bad%20id")
            assert st == 400 and body["error"]["code"] == "invalid_request", body
            assert not _profile_path(data_dir).exists(), "非法请求不得写文件"
        finally:
            _stop(srv)


# ---------------------------------------------------------------------------
# 05 未知合法 child：默认配置 + 星星只来自该 child
# ---------------------------------------------------------------------------

def t05_unknown_child_defaults_and_star_isolation():
    with tempfile.TemporaryDirectory() as d:
        data_dir = Path(d)
        _seed_attempts(data_dir, {"default": [3]})
        srv, cli = _start_fake(data_dir)
        try:
            st, body = cli.call("GET", "/api/reading/profile?child_id=kid_z")
            assert st == 200, body
            assert body["child_id"] == "kid_z"
            assert body["avatar_id"] == rp.DEFAULT_AVATAR_ID
            assert body["theme_id"] == rp.DEFAULT_THEME_ID
            assert body["companion_id"] == rp.DEFAULT_COMPANION_ID
            assert body["stars"] == 0, "绝不能回退统计 default 的 attempts"
            assert body["updated_at"] is None
            assert not _profile_path(data_dir).exists(), "GET 不得创建 profile 记录"
            # 首次 POST 基于默认配置补齐未提交字段，并创建独立记录
            st, body2 = cli.call("POST", "/api/reading/profile", {"child_id": "kid_z", "theme_id": "bamboo"})
            assert st == 200 and body2["theme_id"] == "bamboo"
            assert body2["avatar_id"] == rp.DEFAULT_AVATAR_ID
            assert body2["companion_id"] == rp.DEFAULT_COMPANION_ID
            assert body2["stars"] == 0
            data = _read_json(_profile_path(data_dir))
            assert set(data["children"].keys()) == {"kid_z"}
        finally:
            _stop(srv)


# ---------------------------------------------------------------------------
# 06 profile 损坏 → 明确错误且不覆盖原文件
# ---------------------------------------------------------------------------

def t06_corrupt_profile_rejected():
    good = {"avatar_id": "scholar_1", "theme_id": "paper", "companion_id": "owl", "updated_at": "x"}
    variants = {
        "not_json": "{not json",
        "root_not_object": json.dumps([1, 2, 3]),
        "wrong_schema": json.dumps({"schema_version": 2, "children": {}}),
        "children_not_object": json.dumps({"schema_version": 1, "children": []}),
        "record_not_object": json.dumps({"schema_version": 1, "children": {"default": "x"}}),
        "illegal_enum": json.dumps({"schema_version": 1, "children": {
            "default": {**good, "avatar_id": "scholar_99"}}}),
        "missing_updated_at": json.dumps({"schema_version": 1, "children": {
            "default": {"avatar_id": "scholar_1", "theme_id": "paper", "companion_id": "owl"}}}),
        "extra_field": json.dumps({"schema_version": 1, "children": {
            "default": {**good, "name": "小明"}}}),
        "bad_child_id": json.dumps({"schema_version": 1, "children": {"bad id": good}}),
    }
    with tempfile.TemporaryDirectory() as d:
        data_dir = Path(d)
        srv, cli = _start_fake(data_dir)
        try:
            path = _profile_path(data_dir)
            for label, text in variants.items():
                path.write_text(text, encoding="utf-8")
                before = path.read_bytes()
                st, body = cli.call("GET", "/api/reading/profile")
                assert st == 500 and body["error"]["code"] == "profile_corrupt", (label, st, body)
                st2, body2 = cli.call("POST", "/api/reading/profile", {"avatar_id": "scholar_2"})
                assert st2 == 500 and body2["error"]["code"] == "profile_corrupt", (label, st2, body2)
                assert path.read_bytes() == before, f"{label}: 损坏文件被覆盖"
        finally:
            _stop(srv)


# ---------------------------------------------------------------------------
# 07 原子写：结构正确、无临时文件残留
# ---------------------------------------------------------------------------

def t07_atomic_write_structure():
    with tempfile.TemporaryDirectory() as d:
        data_dir = Path(d)
        srv, cli = _start_fake(data_dir)
        try:
            st, _ = cli.call("POST", "/api/reading/profile",
                             {"child_id": "kid_a", "avatar_id": "scholar_4", "companion_id": "panda"})
            assert st == 200
            path = _profile_path(data_dir)
            data = _read_json(path)
            assert data["schema_version"] == rp.PROFILE_SCHEMA_VERSION
            record = data["children"]["kid_a"]
            assert set(record.keys()) == {"avatar_id", "theme_id", "companion_id", "updated_at"}
            assert record["avatar_id"] == "scholar_4" and record["companion_id"] == "panda"
            assert record["theme_id"] == rp.DEFAULT_THEME_ID
            assert re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+08:00", record["updated_at"]), record
            leftovers = [p.name for p in data_dir.iterdir() if p.name.endswith(".tmp")]
            assert leftovers == [], leftovers
        finally:
            _stop(srv)


# ---------------------------------------------------------------------------
# 11 星星只读派生：幂等 + 新增记录后增加
# ---------------------------------------------------------------------------

def t11_stars_readonly_and_idempotent():
    with tempfile.TemporaryDirectory() as d:
        data_dir = Path(d)
        _seed_attempts(data_dir, {"default": [2]})
        srv, cli = _start_fake(data_dir)
        try:
            st, first = cli.call("GET", "/api/reading/profile")
            st2, second = cli.call("GET", "/api/reading/profile")
            assert st == 200 and st2 == 200
            assert first["stars"] == 2 and second["stars"] == 2
            assert not _profile_path(data_dir).exists(), "GET 不得创建文件"
            store = reading_records.ReadingRecordStore(data_dir / PROGRESS_PATH)
            store.save_attempt(make_record("att_g_extra", "default", 3))
            st3, third = cli.call("GET", "/api/reading/profile")
            assert st3 == 200 and third["stars"] == 5, third
        finally:
            _stop(srv)


# ---------------------------------------------------------------------------
# 12 隐私：只存枚举 id 与时间戳
# ---------------------------------------------------------------------------

def t12_privacy():
    with tempfile.TemporaryDirectory() as d:
        data_dir = Path(d)
        srv, cli = _start_fake(data_dir)
        try:
            st, body = cli.call("POST", "/api/reading/profile", {"avatar_id": "scholar_5"})
            assert st == 200
            assert set(body.keys()) == {
                "ok", "mode", "child_id", "avatar_id", "theme_id", "companion_id",
                "updated_at", "stars", "star_rule", "options",
            }, set(body.keys())
            text = json.dumps(body, ensure_ascii=False)
            for bad in ("小明", "photo", "api_key", "READING_LLM", "C:\\", "/api/", "name"):
                assert bad not in text, bad
            file_text = _profile_path(data_dir).read_text(encoding="utf-8")
            for bad in ("小明", "photo", "api_key", "READING_LLM", "C:\\", "name"):
                assert bad not in file_text, bad
            data = _read_json(_profile_path(data_dir))
            record = data["children"]["default"]
            assert set(record.keys()) == {"avatar_id", "theme_id", "companion_id", "updated_at"}
            assert record["avatar_id"] in rp.AVATAR_IDS
            assert record["theme_id"] in rp.THEME_IDS
            assert record["companion_id"] in rp.COMPANION_IDS
        finally:
            _stop(srv)


# ---------------------------------------------------------------------------
# 13 并发：两个 POST 更新不同字段都不丢
# ---------------------------------------------------------------------------

def t13_concurrent_posts_no_overwrite():
    with tempfile.TemporaryDirectory() as d:
        data_dir = Path(d)
        srv, cli = _start_fake(data_dir)
        try:
            for round_no in range(20):
                path = _profile_path(data_dir)
                if path.exists():
                    path.unlink()
                barrier = threading.Barrier(2)
                errors: list = []

                def post(field, value):
                    try:
                        barrier.wait(timeout=15)
                        st, body = cli.call("POST", "/api/reading/profile", {field: value})
                        if st != 200:
                            errors.append((field, st, body))
                    except Exception as exc:  # noqa: BLE001
                        errors.append((field, repr(exc)))

                t1 = threading.Thread(target=post, args=("avatar_id", "scholar_3"))
                t2 = threading.Thread(target=post, args=("theme_id", "night"))
                t1.start()
                t2.start()
                t1.join(30)
                t2.join(30)
                assert not errors, (round_no, errors)
                st, body = cli.call("GET", "/api/reading/profile")
                assert st == 200
                assert body["avatar_id"] == "scholar_3", (round_no, body)
                assert body["theme_id"] == "night", (round_no, body)
        finally:
            _stop(srv)


# ---------------------------------------------------------------------------
# 14 非法 score → 500 records_corrupt，不静默计分
# ---------------------------------------------------------------------------

def t14_illegal_score_records_corrupt():
    variants = [
        ("missing", None),
        ("bool_true", True),
        ("negative", -1),
        ("string", "3"),
        ("float", 3.0),
    ]
    for label, score in variants:
        with tempfile.TemporaryDirectory() as d:
            data_dir = Path(d)
            record = make_record("att_g_bad", "default", 1)
            if score is None:
                record.pop("score")
            else:
                record["score"] = score
            _write_raw_progress(data_dir, {"default": [record]})
            srv, cli = _start_fake(data_dir)
            try:
                st, body = cli.call("GET", "/api/reading/profile")
                assert st == 500 and body["error"]["code"] == "records_corrupt", (label, st, body)
                st2, body2 = cli.call("POST", "/api/reading/profile", {"avatar_id": "scholar_2"})
                assert st2 == 500 and body2["error"]["code"] == "records_corrupt", (label, st2, body2)
                assert not _profile_path(data_dir).exists(), f"{label}: 记录损坏时不得写入 profile"
            finally:
                _stop(srv)


# ---------------------------------------------------------------------------
# 15 写边界：GET 不写；POST 只动目标 child
# ---------------------------------------------------------------------------

def t15_write_boundaries():
    with tempfile.TemporaryDirectory() as d:
        data_dir = Path(d)
        srv, cli = _start_fake(data_dir)
        try:
            st, _ = cli.call("GET", "/api/reading/profile")
            assert st == 200 and not _profile_path(data_dir).exists()
            st, _ = cli.call("POST", "/api/reading/profile", {"child_id": "kid_a", "avatar_id": "scholar_2"})
            assert st == 200
            data = _read_json(_profile_path(data_dir))
            assert set(data["children"].keys()) == {"kid_a"}
            kid_a_before = json.dumps(data["children"]["kid_a"], ensure_ascii=False, sort_keys=True)
            before_bytes = _profile_path(data_dir).read_bytes()
            st, _ = cli.call("GET", "/api/reading/profile?child_id=kid_a")
            assert st == 200
            assert _profile_path(data_dir).read_bytes() == before_bytes, "GET 不得修改文件"
            st, _ = cli.call("POST", "/api/reading/profile", {"child_id": "kid_b", "theme_id": "night"})
            assert st == 200
            data2 = _read_json(_profile_path(data_dir))
            assert set(data2["children"].keys()) == {"kid_a", "kid_b"}
            assert json.dumps(data2["children"]["kid_a"], ensure_ascii=False, sort_keys=True) == kid_a_before
            assert "default" not in data2["children"]
        finally:
            _stop(srv)


# ---------------------------------------------------------------------------
# 08 冻结哈希：35 项不变 + 3 项记录新哈希 + 3 项新增
# ---------------------------------------------------------------------------

def _build_baseline() -> dict:
    base = dict(_read_json(D54_HASHES))
    b1 = _read_json(B1_HASHES)
    for rel, info in b1.get("modified_files", {}).items():
        base[rel] = info["current"]
    for rel, info in b1.get("new_files", {}).items():
        base[rel] = info["current"]
    return base


def t08_frozen_hashes():
    baseline = _build_baseline()
    assert len(baseline) == 38, len(baseline)
    unchanged = {}
    modified = {}
    for rel, old in baseline.items():
        path = HERE / rel
        assert path.exists(), f"基线文件缺失：{rel}"
        cur = _hash_file(path)
        if rel in MODIFIED_FILES:
            assert cur != old, f"{rel} 应已按 G 授权变更"
            modified[rel] = {"baseline": old, "current": cur}
        else:
            assert cur == old, f"冻结文件被改动：{rel}\n基线 {old}\n当前 {cur}"
            unchanged[rel] = {"baseline": old, "current": cur}
    assert set(modified) == set(MODIFIED_FILES), modified
    assert len(unchanged) == 35, len(unchanged)

    new_files = {}
    for rel in NEW_FILES:
        path = HERE / rel
        assert path.exists(), f"新增文件缺失：{rel}"
        new_files[rel] = {"current": _hash_file(path)}

    payload = {
        "baseline_source": ["docs/d2-5-4/frozen_hashes.json", "docs/phase2-b1/frozen_hashes.json"],
        "baseline_sha": "36e2e89490b29626348a11e9b0b938812028f1f9",
        "unchanged_count": len(unchanged),
        "modified_files": modified,
        "new_files": new_files,
        "unchanged_files": unchanged,
        "notes": ("G 基线 = B1 冻结状态；docs/phase2-b1/frozen_hashes.json 保持原样不覆盖。"
                  "reading_profile.json 与 reading_explain_cache.json 同为派生文件："
                  "此处记录的是仓库内空骨架哈希，运行时会被真实内容覆盖，属预期变化，不参与冻结比对。"),
    }
    _write_json(G_HASHES, payload)


# ---------------------------------------------------------------------------
# 09 回归：B1 13 项 + 全部既有套件（B1 冻结记录不得被覆盖）
# ---------------------------------------------------------------------------

def t09_regression_suites():
    b1_before = B1_HASHES.read_bytes()
    try:
        _run_suite(
            [sys.executable, "acceptance_d2_6_b1.py"],
            ["D2-6-B1 RESULT: 13/13 PASSED"],
            "B1",
        )
    finally:
        # 无论 B1 验收成功、失败还是超时，都必须恢复冻结记录。
        if not B1_HASHES.exists() or B1_HASHES.read_bytes() != b1_before:
            B1_HASHES.write_bytes(b1_before)
    assert B1_HASHES.read_bytes() == b1_before, "B1 冻结记录被改动"
    _run_suite([sys.executable, "acceptance_d2_5_2.py"], ["D2-5-2 RESULT: 18/18 PASSED"], "D2-5-2")
    _run_suite([sys.executable, "acceptance_d2_5_3.py"], ["D2-5-3 RESULT: 15/15 PASSED"], "D2-5-3")
    _run_suite(["node", "frontend_submit_lock_test.mjs"],
               ["FRONTEND SUBMIT LOCK: 3/3 PASSED"], "frontend submit lock")
    _run_suite([sys.executable, "acceptance_d2_4.py"],
               ["OFFLINE_STATIC: PASS", "OFFLINE_REGRESSION: PASS", "OFFLINE: PASS",
                "LIVE: SKIPPED", "D2-4-S4: OFFLINE PASS / LIVE PENDING"], "D2-4 offline")
    _run_suite([sys.executable, "acceptance_d2_5_4.py"], ["D2-5-4 RESULT: 8/8 PASSED"], "D2-5-4")


# ---------------------------------------------------------------------------
# 10 前端：三套主题实际生效 + 面板成功/失败路径 + 无新增 radio
# ---------------------------------------------------------------------------

FRONTEND_PROFILE_SCRIPT = r"""
import assert from "node:assert/strict";
import fs from "node:fs";
import vm from "node:vm";

const code = fs.readFileSync(process.env.APP_JS, "utf8");

function makeElement() {
  return {
    innerHTML: "",
    textContent: "",
    classList: { remove() {}, add() {} },
    listeners: {},
    addEventListener(type, fn) { this.listeners[type] = fn; },
  };
}
const app = makeElement();
const modeBadge = makeElement();
const brandHome = makeElement();
const root = {
  attrs: {},
  dataset: {},
  setAttribute(name, value) { this.attrs[name] = String(value); },
  getAttribute(name) { return this.attrs[name]; },
};
const ctx = vm.createContext({
  document: {
    documentElement: root,
    getElementById(id) {
      if (id === "app") return app;
      if (id === "modeBadge") return modeBadge;
      if (id === "brandHome") return brandHome;
      throw new Error("unexpected id " + id);
    },
  },
  window: { crypto: { randomUUID: () => "att-fixed-uuid-12345678" }, addEventListener() {} },
  AbortSignal: { timeout: () => ({}) },
  fetch: () => Promise.reject(new Error("fetch not expected at load")),
  console, setTimeout, clearTimeout,
});
vm.runInContext(code, ctx);

// 1) 三个主题：根元素 data-theme 实际变化；非法值回落 paper
for (const id of ["paper", "bamboo", "night"]) {
  vm.runInContext(`applyTheme(${JSON.stringify(id)})`, ctx);
  assert.equal(root.attrs["data-theme"], id);
  assert.equal(root.dataset.theme, id);
}
vm.runInContext(`applyTheme("rainbow")`, ctx);
assert.equal(root.attrs["data-theme"], "paper");

// 2) 保存成功路径
const payload = {
  ok: true, child_id: "default",
  avatar_id: "scholar_3", theme_id: "night", companion_id: "fox",
  updated_at: "2026-12-24T20:00:00+08:00", stars: 5, star_rule: "每答对 1 题得 1 颗星",
  options: {
    avatars: [{ id: "scholar_1", label_zh: "小书生" }, { id: "scholar_3", label_zh: "小谋士" }],
    themes: [{ id: "paper", label_zh: "宣纸" }, { id: "night", label_zh: "夜读" }],
    companions: [{ id: "owl", label_zh: "猫头鹰" }, { id: "fox", label_zh: "小狐狸" }],
  },
};
let lastRequest = null;
ctx.fetch = (url, options) => {
  lastRequest = { url: String(url), options };
  return Promise.resolve({ ok: true, status: 200, json: async () => payload });
};
vm.runInContext("state.profile.panelOpen = true;", ctx);
await vm.runInContext(`saveProfile({ theme_id: "night" })`, ctx);
assert.match(lastRequest.url, /\/api\/reading\/profile$/);
assert.equal(JSON.parse(lastRequest.options.body).theme_id, "night");
assert.equal(vm.runInContext("state.profile.themeId", ctx), "night");
assert.equal(vm.runInContext("state.profile.stars", ctx), 5);
assert.equal(vm.runInContext("state.profile.saving", ctx), false);
assert.equal(root.attrs["data-theme"], "night");
assert.match(app.innerHTML, /data-profile-panel/);
assert.match(app.innerHTML, /profile-badge-svg/);
assert.doesNotMatch(app.innerHTML, /<input type="radio"/);

// 3) 保存失败路径：错误可见、不抛错、saving 复位
ctx.fetch = () => Promise.reject(new TypeError("simulated network failure"));
await vm.runInContext(`saveProfile({ avatar_id: "scholar_2" })`, ctx);
assert.equal(vm.runInContext("state.profile.saving", ctx), false);
assert.ok(vm.runInContext("state.profile.error", ctx));
assert.match(app.innerHTML, /profile-error/);

// 4) 服务端返回的任意 SVG/HTML 字符串不会被插入 DOM（只按白名单 ID 用内置模板）
vm.runInContext(
  `state.profile.error = "";
   state.profile.options = { avatars: [{ id: "scholar_1", label_zh: "<svg onload=alert(1)>" }, { id: "evil_id", label_zh: "x" }], themes: [], companions: [] };
   renderHome();`,
  ctx,
);
assert.doesNotMatch(app.innerHTML, /<svg onload/);
assert.match(app.innerHTML, /&lt;svg onload/);
assert.match(app.innerHTML, /profile-badge-svg/);

// 5) 未知头像 ID 走内置兜底模板
vm.runInContext(`state.profile.avatarId = "evil_id"; renderHome();`, ctx);
assert.match(app.innerHTML, /profile-badge-svg/);

console.log("FRONTEND PROFILE: 5/5 PASSED");
"""


def t10_frontend_theme_and_panel():
    css = (HERE / "frontend" / "styles.css").read_text(encoding="utf-8")
    blocks = {}
    for theme in ("paper", "bamboo", "night"):
        m = re.search(r':root\[data-theme="%s"\]\s*\{(.*?)\}' % theme, css, re.S)
        assert m, f"缺少主题块：{theme}"
        blocks[theme] = dict(re.findall(r"(--[a-z-]+):\s*([^;]+);", m.group(1)))
        assert {"--ink", "--cream", "--card", "--line", "--teal"} <= set(blocks[theme]), theme
    assert blocks["paper"]["--cream"] == "#f6efe1" and blocks["paper"]["--card"] == "#ffffff"
    assert blocks["paper"]["--cream"] != blocks["bamboo"]["--cream"]
    assert blocks["bamboo"]["--cream"] != blocks["night"]["--cream"]
    assert blocks["paper"]["--card"] != blocks["night"]["--card"]
    assert blocks["paper"]["--ink"] != blocks["night"]["--ink"]
    for var in ("var(--cream)", "var(--card)", "var(--ink)", "var(--line)", "var(--teal)"):
        assert var in css, f"既有规则未消费 {var}，主题变量不会真正生效"

    with tempfile.TemporaryDirectory() as d:
        script = Path(d) / "frontend_profile_test.mjs"
        script.write_text(FRONTEND_PROFILE_SCRIPT, encoding="utf-8")
        proc = subprocess.run(["node", str(script)], cwd=str(HERE), capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=300,
                              env={**__import__("os").environ, "APP_JS": str(HERE / "frontend" / "app.js")})
        out = (proc.stdout or "") + "\n" + (proc.stderr or "")
        assert proc.returncode == 0, f"frontend profile test exit={proc.returncode}\n{out[-2500:]}"
        assert "FRONTEND PROFILE: 5/5 PASSED" in out, out[-1500:]

    _run_suite(["node", "frontend_submit_lock_test.mjs"],
               ["FRONTEND SUBMIT LOCK: 3/3 PASSED"], "frontend submit lock")


def main():
    backend_only = "--backend-only" in sys.argv
    check("01_default_profile_on_first_start", t01_default_profile_on_first_start)
    check("02_stars_per_child_and_options", t02_stars_per_child_and_options)
    check("03_single_field_update_keeps_others", t03_single_field_update_keeps_others)
    check("04_illegal_requests_rejected_without_write", t04_illegal_requests_rejected_without_write)
    check("05_unknown_child_defaults_and_star_isolation", t05_unknown_child_defaults_and_star_isolation)
    check("06_corrupt_profile_rejected", t06_corrupt_profile_rejected)
    check("07_atomic_write_structure", t07_atomic_write_structure)
    check("11_stars_readonly_and_idempotent", t11_stars_readonly_and_idempotent)
    check("12_privacy", t12_privacy)
    check("13_concurrent_posts_no_overwrite", t13_concurrent_posts_no_overwrite)
    check("14_illegal_score_records_corrupt", t14_illegal_score_records_corrupt)
    check("15_write_boundaries", t15_write_boundaries)
    if backend_only:
        print(f"D2-6-G BACKEND: {len(results)}/12 PASSED")
        return
    check("08_frozen_hashes", t08_frozen_hashes)
    check("09_regression_suites", t09_regression_suites)
    check("10_frontend_theme_and_panel", t10_frontend_theme_and_panel)
    print(f"D2-6-G RESULT: {len(results)}/15 PASSED")


if __name__ == "__main__":
    main()
