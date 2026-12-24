"""D2-4-S4 完整验收：全量模拟回归 + 可选的真实模型 gated 抽样。

默认不联网：运行全部模拟验收/回归脚本并做配置安全静态检查。
只有显式设置 READING_LLM_LIVE_TEST=1 且提供 API 密钥环境变量时，才执行真实模型抽样。
真实模型抽样输出只写独立临时目录/验收报告，不写入仓库密钥、不污染正式数据。

用法：
  python acceptance_d2_4.py
  READING_LLM_LIVE_TEST=1 READING_LLM_API_KEY=... python acceptance_d2_4.py --report D2-4_S4_LIVE_REPORT.json
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import kb
import reading
import reading_engine as eng
import reading_llm
import reading_pending
from acceptance_d2_2 import GOOD_STORY, GOOD_Q, BAD_EMPEROR_STORY, _with_story

HERE = Path(__file__).resolve().parent
LIVE_ENV_FLAG = "READING_LLM_LIVE_TEST"
PROMPT_VERSION = "D2-4-S4-live-v1"
STAGE1_FILES = [
    "kb.py", "training.py", "training_config.json", "training_meanings.json",
    "samples_step2/progress.json", "samples_step2/practice_log.jsonl", "samples_step2/training_config.json",
]
REGRESSION_SCRIPTS = [
    "acceptance_d2_4_s1.py",
    "acceptance_d2_4_s2.py",
    "acceptance_d2_4_s3.py",
    "acceptance_d2_3.py",
    "acceptance_d2_2.py",
    "acceptance_d2_1.py",
    "acceptance_step2_phase1.py",
    "acceptance_step1.py",
    "test_kb.py",
]


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _stage1_hashes() -> dict[str, str]:
    out = {}
    for rel in STAGE1_FILES:
        p = HERE / rel
        if p.exists():
            out[rel] = _sha256(p)
    return out


def run_offline_regression() -> tuple[bool, list[dict]]:
    print("== D2-4-S4 全量模拟验收 ==")
    records = []
    all_ok = True
    for script in REGRESSION_SCRIPTS:
        p = subprocess.run(
            [sys.executable, script],
            cwd=str(HERE),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=300,
        )
        tail = [line.strip() for line in (p.stdout or "").splitlines() if line.strip()]
        last = tail[-1] if tail else (p.stderr or "").splitlines()[-1:] or [""]
        if isinstance(last, list):
            last = last[0] if last else ""
        ok = p.returncode == 0
        all_ok = all_ok and ok
        records.append({"script": script, "ok": ok, "returncode": p.returncode, "last_line": last[:200]})
        print(("PASS " if ok else "FAIL ") + script + (" :: " + last[:160] if last else ""))
        if not ok:
            print((p.stdout or "")[-2000:])
            print((p.stderr or "")[-2000:])
    return all_ok, records


def run_static_checks() -> tuple[bool, list[dict]]:
    print("== D2-4-S4 配置与安全静态检查 ==")
    checks = []

    def check(name, fn):
        try:
            fn()
            checks.append({"check": name, "ok": True})
            print("PASS " + name)
        except Exception as exc:
            checks.append({"check": name, "ok": False, "error": f"{type(exc).__name__}: {exc}"})
            print("FAIL " + name + " :: " + f"{type(exc).__name__}: {exc}")

    def t_example_safe():
        raw = (HERE / "reading_llm_config.example.json").read_text(encoding="utf-8")
        data = json.loads(raw)
        assert data["enabled"] is False
        assert "api_key" not in data
        assert "sk-" not in raw
        cfg = reading_llm.load_llm_config(HERE / "reading_llm_config.example.json")
        assert cfg.enabled is False

    def t_example_provider_disabled():
        cfg = reading_llm.load_llm_config(HERE / "reading_llm_config.example.json")
        provider = reading_llm.OpenAICompatibleProvider(cfg)
        try:
            provider.generate("hello", 0)
            raise AssertionError("expected LLMConfigError")
        except reading_llm.LLMConfigError as exc:
            assert exc.error_code == "llm_disabled"

    def t_gitignore_excludes_local_config():
        gi = (HERE / ".gitignore").read_text(encoding="utf-8")
        assert "reading_llm_config.json" in gi

    check("config_example_safe_default", t_example_safe)
    check("config_example_provider_disabled_no_network", t_example_provider_disabled)
    check("local_config_gitignored", t_gitignore_excludes_local_config)
    return all(c["ok"] for c in checks), checks


class _ScriptedProvider:
    """真实 Provider 包装：attempt 0 返回受控坏样本，后续轮次交给真实模型重写。"""

    def __init__(self, real, first_content: str):
        self._real = real
        self._first = first_content
        self.config = getattr(real, "config", None)
        self.calls = 0

    def generate(self, prompt: str, attempt: int) -> str:
        self.calls += 1
        if attempt == 0:
            return self._first
        return self._real.generate(prompt, attempt)


class _AllBadProvider:
    """真实配置 + 三轮受控坏响应（用于验证连续三轮失败只落盘不发布）。"""

    def __init__(self, config, bad_content: str):
        self.config = config
        self._bad = bad_content
        self.calls = 0

    def generate(self, prompt: str, attempt: int) -> str:
        self.calls += 1
        return self._bad


def _safe_fail_reason(res: dict, secret: str | None) -> str | None:
    if res.get("ok"):
        return None
    fr = res.get("failure_record") if isinstance(res.get("failure_record"), dict) else {}
    reasons = res.get("failure_reasons") or fr.get("failure_reasons") or []
    if reasons:
        text = "; ".join(str(x) for x in reasons[:3])
    else:
        msgs = []
        for rec in res.get("attempt_records") or []:
            for e in rec.get("errors") or []:
                if e.get("message"):
                    msgs.append(str(e["message"]))
                elif e.get("kind"):
                    msgs.append(str(e["kind"]))
        text = "; ".join(msgs[:3]) or "failed"
    text = reading_llm.sanitize_error_message(text, secret=secret)
    return text[:500]


def _sample_record(sample: str, model: str, attempts_used: int, fail_reason: str | None) -> dict:
    return {
        "sample": sample,
        "model": model,
        "prompt_version": PROMPT_VERSION,
        "attempts_used": attempts_used,
        "fail_reason": fail_reason,
    }


def _validate_published_story(story: dict) -> None:
    reading.validate_story_structure(story)
    assert story.get("status") == "published"
    assert len(story.get("questions") or []) == 3


def _first_errors_match(expected: str, errors: list[dict]) -> bool:
    """确认受控坏样本被预期的边界规则拦截，而不是被无关错误碰巧拦住。"""
    for err in errors:
        if not isinstance(err, dict):
            continue
        kind = err.get("kind")
        if expected == "out_of_scope":
            for item in err.get("unknown_words") or []:
                if isinstance(item, dict) and str(item.get("word", "")).lower() == "emperor" and item.get("proper_noun") is False:
                    return True
        elif expected == "unknown_proper_noun":
            for item in err.get("unknown_words") or []:
                if isinstance(item, dict) and str(item.get("word", "")).lower() == "zeus" and item.get("proper_noun") is True:
                    return True
        elif expected == "question_boundary":
            if kind == "evidence_not_in_story" and str(err.get("location", "")).startswith("question_1_evidence"):
                return True
    return False


def _assert_no_secret(paths: list[Path], res: dict, secret: str) -> None:
    if secret in json.dumps(res, ensure_ascii=False):
        raise AssertionError("密钥出现在返回结果中")
    for p in paths:
        if p.exists() and secret in p.read_text(encoding="utf-8"):
            raise AssertionError(f"密钥出现在文件中：{p.name}")


def run_live_sampling(config_path: Path, report_path: Path | None) -> tuple[str, dict]:
    print("== D2-4-S4 真实模型 gated 抽样 ==")
    flag = os.environ.get(LIVE_ENV_FLAG)
    if flag != "1":
        print(f"LIVE_SKIP: {LIVE_ENV_FLAG}!=1（未开启真实模型抽样）")
        return "skipped", {"status": "skipped", "reason": f"{LIVE_ENV_FLAG}!=1"}

    try:
        cfg = reading_llm.load_llm_config(config_path)
        if not cfg.enabled:
            raise reading_llm.LLMConfigError("LLM 接入未启用（enabled=false）", error_code="llm_disabled")
        secret = reading_llm.resolve_api_key(cfg)
    except reading_llm.LLMConfigError as exc:
        print(f"LIVE_BLOCKED: 已开启 {LIVE_ENV_FLAG}=1，但配置/密钥不可用（{exc.error_code}: {exc}）")
        return "blocked", {"status": "blocked", "reason": f"{exc.error_code}"}

    stage_before = _stage1_hashes()
    samples = []
    ok_all = True
    temp_root = Path(tempfile.mkdtemp(prefix="d2_4_s4_live_"))
    try:
        # 1) 三个场景各跑一次真实模型正常生成
        for scene in ("taoyuan_oath", "three_visits", "red_cliffs"):
            d = temp_root / scene
            d.mkdir(parents=True, exist_ok=True)
            provider = reading_llm.OpenAICompatibleProvider(cfg)
            engine = eng.ReadingEngine(kb.KnowledgeBase.from_seed(), reading.load_scene_glossary(), d, provider)
            sample_name = f"live_normal_{scene}"
            res = None
            attempts_used = 0
            try:
                res = engine.generate_story(scene, story_id=f"live_{scene}")
                attempts_used = int(res.get("attempts") or len(res.get("attempt_records") or []))
                fail_reason = _safe_fail_reason(res, secret)
                if res.get("ok") and res.get("published"):
                    _validate_published_story(res["story"])
                else:
                    if (d / "reading_stories.json").exists():
                        stories = json.loads((d / "reading_stories.json").read_text(encoding="utf-8")).get("stories", {})
                        if stories:
                            raise AssertionError("失败样本发布了故事")
                    failed = (d / "failed_attempts.jsonl").read_text(encoding="utf-8") if (d / "failed_attempts.jsonl").exists() else ""
                    if not failed.strip():
                        raise AssertionError("失败样本缺少失败日志")
                    ok_all = False
                    raise AssertionError("真实模型正常生成未成功发布")
                _assert_no_secret([d / "reading_stories.json", d / "failed_attempts.jsonl"], res, secret)
                samples.append(_sample_record(sample_name, cfg.model, attempts_used, fail_reason))
                print(f"LIVE_SAMPLE {sample_name}: ok={bool(res.get('ok'))} attempts={attempts_used} fail_reason={fail_reason}")
            except Exception as exc:
                ok_all = False
                fail_reason = _safe_fail_reason(res, secret) if isinstance(res, dict) else None
                if not fail_reason:
                    fail_reason = reading_llm.sanitize_error_message(f"{type(exc).__name__}: {exc}", secret=secret)
                samples.append(_sample_record(sample_name, cfg.model, attempts_used, fail_reason))
                print(f"LIVE_ERROR {sample_name}: {fail_reason}")

        # 2) 受控边界坏样本 + 真实模型重写：超纲词 / 非白名单专名 / 题目证据不合格
        forced_cases = [
            ("live_forced_out_of_scope_rewrite", json.dumps(_with_story(BAD_EMPEROR_STORY), ensure_ascii=False), "out_of_scope"),
            (
                "live_forced_unknown_proper_noun_rewrite",
                json.dumps(_with_story(GOOD_STORY.replace("The garden is good.", "Zeus is good.")), ensure_ascii=False),
                "unknown_proper_noun",
            ),
            (
                "live_forced_question_quality_rewrite",
                json.dumps(
                    {"draft_text": GOOD_STORY, "questions": [dict(GOOD_Q[0], evidence="They are in a big city.")] + GOOD_Q[1:]},
                    ensure_ascii=False,
                ),
                "question_boundary",
            ),
        ]
        for sample_name, first_content, expected in forced_cases:
            d = temp_root / sample_name
            d.mkdir(parents=True, exist_ok=True)
            real = reading_llm.OpenAICompatibleProvider(cfg)
            provider = _ScriptedProvider(real, first_content)
            engine = eng.ReadingEngine(kb.KnowledgeBase.from_seed(), reading.load_scene_glossary(), d, provider)
            sample_name_short = sample_name
            res = None
            attempts_used = 0
            try:
                store = reading_pending.PendingWordStore(base_dir=d)
                res = engine.generate_story("taoyuan_oath", story_id=f"probe_{expected}", pending_store=store)
                first_rec = (res.get("attempt_records") or [{}])[0]
                first_errors = first_rec.get("errors") or []
                if not first_errors:
                    raise AssertionError("受控坏样本未被检测")
                if not _first_errors_match(expected, first_errors):
                    raise AssertionError(f"受控坏样本未命中预期边界规则：{expected}")
                attempts_used = int(res.get("attempts") or len(res.get("attempt_records") or []))
                fail_reason = _safe_fail_reason(res, secret)
                if not (res.get("ok") and res.get("published")):
                    ok_all = False
                    raise AssertionError("真实模型重写未成功发布")
                _validate_published_story(res["story"])
                if attempts_used < 2:
                    ok_all = False
                    raise AssertionError("坏样本首轮未被拒绝，未进入重写")
                _assert_no_secret([d / "reading_stories.json", d / "failed_attempts.jsonl", d / "reading_pending_words.json"], res, secret)
                samples.append(_sample_record(sample_name_short, cfg.model, attempts_used, fail_reason))
                print(f"LIVE_PROBE {sample_name_short}: detected={len(first_errors)} attempts={attempts_used} ok={bool(res.get('ok'))} fail_reason={fail_reason}")
            except Exception as exc:
                ok_all = False
                fail_reason = _safe_fail_reason(res, secret) if isinstance(res, dict) else None
                if not fail_reason:
                    fail_reason = reading_llm.sanitize_error_message(f"{type(exc).__name__}: {exc}", secret=secret)
                samples.append(_sample_record(sample_name_short, cfg.model, attempts_used, fail_reason))
                print(f"LIVE_ERROR {sample_name_short}: {fail_reason}")

        # 3) 连续三轮失败：故事库不新增、失败日志带 failure_id、可选 pending 收集
        d = temp_root / "live_forced_three_failures"
        d.mkdir(parents=True, exist_ok=True)
        provider = _AllBadProvider(cfg, json.dumps(_with_story(BAD_EMPEROR_STORY), ensure_ascii=False))
        engine = eng.ReadingEngine(kb.KnowledgeBase.from_seed(), reading.load_scene_glossary(), d, provider)
        sample_name = "live_forced_three_failures"
        try:
            store = reading_pending.PendingWordStore(base_dir=d)
            res = engine.generate_story("taoyuan_oath", story_id="probe_three_failures", pending_store=store)
            assert not res.get("ok") and not res.get("published")
            failed_path = d / "failed_attempts.jsonl"
            assert failed_path.exists()
            lines = [json.loads(x) for x in failed_path.read_text(encoding="utf-8").splitlines() if x.strip()]
            assert len(lines) == 1 and lines[0].get("failure_id")
            assert lines[0].get("attempt_count") == 3
            stories_path = d / "reading_stories.json"
            if stories_path.exists():
                assert not json.loads(stories_path.read_text(encoding="utf-8")).get("stories")
            attempts_used = int(res.get("attempts") or len(res.get("attempt_records") or []))
            fail_reason = _safe_fail_reason(res, secret)
            _assert_no_secret([stories_path, failed_path, d / "reading_pending_words.json"], res, secret)
            samples.append(_sample_record(sample_name, cfg.model, attempts_used, fail_reason))
            print(f"LIVE_PROBE {sample_name}: failure_id=yes attempts={attempts_used} fail_reason={fail_reason}")
        except Exception as exc:
            ok_all = False
            fail_reason = reading_llm.sanitize_error_message(f"{type(exc).__name__}: {exc}", secret=secret)
            samples.append(_sample_record(sample_name, cfg.model, 0, fail_reason))
            print(f"LIVE_ERROR {sample_name}: {fail_reason}")

        if _stage1_hashes() != stage_before:
            ok_all = False
            print("LIVE_ERROR: 阶段1文件被改动")
        status = "pass" if ok_all else "failed"
        report = {"status": status, "model": cfg.model, "samples": samples}
        if report_path is not None:
            report_path.parent.mkdir(parents=True, exist_ok=True)
            report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            print(f"LIVE_REPORT_WRITTEN: {report_path}")
        return status, report
    finally:
        # 禁止在报告/异常中回显密钥；临时目录仅含随机测试数据，保留以便需要时人工查看？
        # 按设计“输出只写独立临时目录/验收报告”，不自动删除临时目录；不污染正式数据。
        pass


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", default=str(HERE / "reading_llm_config.json"))
    parser.add_argument("--report", default=None)
    args = parser.parse_args()

    ok_static, static_checks = run_static_checks()
    ok_reg, regression = run_offline_regression()
    live_status, live = run_live_sampling(Path(args.config), Path(args.report) if args.report else None)

    offline_ok = bool(ok_static and ok_reg)
    print()
    print(f"OFFLINE_STATIC: {'PASS' if ok_static else 'FAIL'}")
    print(f"OFFLINE_REGRESSION: {'PASS' if ok_reg else 'FAIL'}")
    print(f"OFFLINE: {'PASS' if offline_ok else 'FAIL'}")
    print(f"LIVE: {live_status.upper()}")
    if live_status == "skipped":
        print(f"LIVE_STATUS: skipped ({live.get('reason')})")
        summary = "D2-4-S4: OFFLINE PASS / LIVE PENDING" if offline_ok else "D2-4-S4: OFFLINE FAIL / LIVE PENDING"
    elif live_status == "blocked":
        print(f"LIVE_STATUS: blocked ({live.get('reason')})")
        summary = ("D2-4-S4: OFFLINE PASS / LIVE BLOCKED" if offline_ok else "D2-4-S4: OFFLINE FAIL / LIVE BLOCKED")
    elif live_status == "pass":
        summary = "D2-4-S4: OFFLINE PASS / LIVE PASS" if offline_ok else "D2-4-S4: OFFLINE FAIL / LIVE PASS"
    else:
        summary = "D2-4-S4: OFFLINE PASS / LIVE FAIL" if offline_ok else "D2-4-S4: OFFLINE FAIL / LIVE FAIL"
    print(summary)
    if not offline_ok:
        return 1
    if live_status in ("blocked", "failed"):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())