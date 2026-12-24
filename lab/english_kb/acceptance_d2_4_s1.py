"""D2-4-S1 单元测试：接口、配置校验、执行上下文与脱敏工具（不联网）。"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import FrozenInstanceError
from pathlib import Path
import subprocess
import tempfile
import threading
import time

import reading_llm
from reading_llm import (
    GenerationContext,
    LLMConfig,
    LLMConfigError,
    LLMProvider,
    LLMRequestError,
    LLMResponseFormatError,
    LLMTransportError,
    create_generation_context,
    create_generation_context_for_config,
    generation_context,
    get_generation_context,
    load_llm_config,
    redact_preview,
    redact_text,
    resolve_api_key,
    sanitize_error_message,
    validate_llm_config,
)
from reading_engine import FakeLLM

BASE = Path(__file__).resolve().parent
TEMPLATE = BASE / "reading_llm_config.example.json"


def base_config(**overrides):
    data = {
        "schema_version": 1,
        "enabled": False,
        "provider": "openai_compatible",
        "model": "test-model",
        "api_url": "https://example.invalid/v1/chat/completions",
        "api_key_env": "READING_LLM_API_KEY",
        "timeout_seconds": 30,
        "total_timeout_seconds": 120,
        "max_transport_retries": 1,
        "temperature": 0.4,
        "max_output_tokens": 800,
    }
    data.update(overrides)
    return data


def expect_config_error(data, keyword=None):
    try:
        validate_llm_config(data)
    except LLMConfigError as exc:
        assert exc.error_code in {"invalid_config", "config_parse_error", "config_read_error", "missing_api_key"}
        if keyword:
            assert keyword in str(exc), f"期望错误含 {keyword!r}，实际: {exc}"
        return exc
    raise AssertionError(f"配置应被拒绝：{data!r}")


def test_01_template_valid_and_no_secret():
    cfg = load_llm_config(TEMPLATE)
    assert isinstance(cfg, LLMConfig)
    assert cfg.provider == "openai_compatible"
    assert cfg.enabled is False
    rep = repr(cfg)
    assert "api_key" not in rep.lower() or "api_key_env" in rep
    assert "sk-" not in rep
    text = TEMPLATE.read_text(encoding="utf-8")
    assert "api_key\"" not in text and "secret" not in text.lower()
    assert cfg.to_safe_dict()["api_url"].startswith("https://")


def test_02_bad_required_fields():
    expect_config_error(base_config(schema_version=True), "schema_version")
    expect_config_error(base_config(schema_version=2), "schema_version")
    expect_config_error(base_config(enabled="yes"), "enabled")
    expect_config_error(base_config(provider="other"), "provider")
    expect_config_error(base_config(model="   "), "model")
    expect_config_error(base_config(api_key_env="sk-123456"), "api_key_env")
    expect_config_error(base_config(api_key_env="BAD-NAME"), "api_key_env")
    data = base_config()
    data["unexpected"] = 1
    expect_config_error(data, "unexpected")
    missing = base_config()
    missing.pop("model")
    expect_config_error(missing, "model")


def test_03_api_url_rules():
    assert validate_llm_config(base_config()).api_url.startswith("https://")
    assert validate_llm_config(base_config(api_url="http://127.0.0.1:8080/v1/chat/completions")).provider == "openai_compatible"
    assert validate_llm_config(base_config(api_url="http://localhost:8080/v1")).provider == "openai_compatible"
    expect_config_error(base_config(api_url="http://example.com/v1"), "https")
    expect_config_error(base_config(api_url="https://user:pass@example.com/v1"), "用户名或密码")
    expect_config_error(base_config(api_url="ftp://example.com/v1"), "https")
    expect_config_error(base_config(api_url="https://example.com/a b"), "空白")
    expect_config_error(base_config(api_url=""), "api_url")
    expect_config_error(base_config(api_url="https://example.com:99999/v1"), "端口")
    expect_config_error(base_config(api_url="https://example.com:abc/v1"), "端口")
    expect_config_error(base_config(api_url="https://example.com:0/v1"), "端口")
    assert validate_llm_config(base_config(api_url="https://example.com:8443/v1")).api_url == "https://example.com:8443/v1"


def test_04_ranges_and_bool_exclusion():
    expect_config_error(base_config(timeout_seconds=True), "timeout_seconds")
    expect_config_error(base_config(timeout_seconds=0), "timeout_seconds")
    expect_config_error(base_config(timeout_seconds=121), "timeout_seconds")
    expect_config_error(base_config(timeout_seconds=1.5), "timeout_seconds")
    expect_config_error(base_config(total_timeout_seconds=True), "total_timeout_seconds")
    expect_config_error(base_config(total_timeout_seconds=9), "total_timeout_seconds")
    expect_config_error(base_config(total_timeout_seconds=301), "total_timeout_seconds")
    expect_config_error(base_config(timeout_seconds=100, total_timeout_seconds=60), "不得小于")
    expect_config_error(base_config(max_transport_retries=True), "max_transport_retries")
    expect_config_error(base_config(max_transport_retries=-1), "max_transport_retries")
    expect_config_error(base_config(max_transport_retries=3), "max_transport_retries")
    expect_config_error(base_config(temperature=True), "temperature")
    expect_config_error(base_config(temperature=-0.1), "temperature")
    expect_config_error(base_config(temperature=2.1), "temperature")
    expect_config_error(base_config(temperature=float("nan")), "temperature")
    expect_config_error(base_config(temperature=10 ** 400), "temperature")
    expect_config_error(base_config(total_timeout_seconds=10 ** 400), "total_timeout_seconds")
    expect_config_error(base_config(max_output_tokens=True), "max_output_tokens")
    expect_config_error(base_config(max_output_tokens=63), "max_output_tokens")
    expect_config_error(base_config(max_output_tokens=4001), "max_output_tokens")
    assert validate_llm_config(base_config(timeout_seconds=1, total_timeout_seconds=10, max_transport_retries=0, temperature=0, max_output_tokens=64)).temperature == 0.0


def test_05_load_config_file_errors():
    try:
        load_llm_config(BASE / "definitely_missing_config.json")
    except LLMConfigError as exc:
        assert exc.error_code == "config_read_error"
    else:
        raise AssertionError("缺失文件应报错")

    with tempfile.TemporaryDirectory() as tmp:
        bad = Path(tmp) / "bad.json"
        bad.write_text("{bad json", encoding="utf-8")
        try:
            load_llm_config(bad)
        except LLMConfigError as exc:
            assert exc.error_code == "config_parse_error"
        else:
            raise AssertionError("非法 JSON 应报错")

        good = Path(tmp) / "good.json"
        good.write_text(TEMPLATE.read_text(encoding="utf-8"), encoding="utf-8")
        cfg = load_llm_config(good)
        assert cfg.model == "replace-with-model-name"


def test_06_api_key_env_resolution_no_leak():
    cfg = validate_llm_config(base_config())
    try:
        resolve_api_key(cfg, environ={})
    except LLMConfigError as exc:
        assert exc.error_code == "missing_api_key"
        assert "READING_LLM_API_KEY" in str(exc)
    else:
        raise AssertionError("缺环境变量应报错")

    secret = "sk-very-secret-value-123456"
    assert resolve_api_key(cfg, environ={"READING_LLM_API_KEY": secret}) == secret
    assert secret not in repr(cfg)
    assert "api_key" not in cfg.to_safe_dict()
    try:
        cfg.model = "changed"
    except FrozenInstanceError:
        pass
    else:
        raise AssertionError("LLMConfig 应为不可变")


def test_07_redaction_patterns():
    secret = "my-literal-secret-xyz"
    raw = (
        "Authorization: Bearer abcDEF123.456 "
        "sk-test-secret-9876 "
        "api_key=plainvalue token: tok123 key=mykey "
        f"literal {secret} control\x00\x01\x7f"
    )
    out = redact_text(raw, secret=secret)
    for leaked in ("abcDEF123", "sk-test-secret", "plainvalue", "tok123", "mykey", secret, "\x00", "\x01", "\x7f"):
        assert leaked not in out, f"泄露了 {leaked!r}: {out!r}"
    assert "[REDACTED]" in out
    assert "Bearer [REDACTED]" in out


def test_08_redact_before_truncate():
    long_text = "sk-supersecret-abcdef " + ("A" * 1500) + " tail sk-other-secret"
    out = redact_preview(long_text)
    assert len(out) == 1000
    assert "sk-supersecret" not in out
    assert "sk-other-secret" not in out
    assert out.startswith("[REDACTED]")

    raw2 = "X" * 1005 + " sk-at-end-secret"
    out2 = redact_preview(raw2)
    assert len(out2) == 1000 and "sk-at-end" not in out2

    literal = "abc-secret-literal"
    out3 = redact_preview("start " + literal + " " + "Z" * 2000, secret=literal)
    assert literal not in out3 and len(out3) == 1000


def test_09_exception_error_codes_and_sanitize():
    exc = LLMTransportError("Bearer abc123 sk-secret-zzz", error_code="deadline_exceeded", status_code=503)
    assert exc.error_code == "deadline_exceeded"
    assert exc.status_code == 503
    assert "abc123" not in str(exc) and "sk-secret" not in str(exc)
    assert isinstance(exc, reading_llm.LLMProviderError)
    exc2 = LLMRequestError("api_key=rawsecret", status_code=401, secret="rawsecret")
    assert "rawsecret" not in str(exc2) and exc2.status_code == 401
    assert "sk-xyz" not in sanitize_error_message("oops sk-xyz-123", secret=None)
    assert isinstance(LLMResponseFormatError("bad json"), reading_llm.LLMError)


def test_10_provider_protocol_and_fakellm_compat():
    fake = FakeLLM(["hello"])
    assert isinstance(fake, LLMProvider)
    assert fake.generate("prompt", 0) == "hello"
    assert fake.calls == [{"attempt": 0, "prompt": "prompt"}]

    class P:
        def generate(self, prompt: str, attempt: int) -> str:
            return f"{attempt}:{prompt}"

    assert isinstance(P(), LLMProvider)
    assert not isinstance(object(), LLMProvider)


def test_11_budget_exact_and_exhausted():
    ctx = create_generation_context(30, 2, 1, now=100.0)
    assert ctx.max_http_requests == 4
    for _ in range(4):
        rem = ctx.check_and_consume_budget(now=101.0)
        assert rem == 29.0
    assert ctx.requests_used == 4
    try:
        ctx.check_and_consume_budget(now=101.0)
    except LLMTransportError as exc:
        assert exc.error_code == "request_budget_exhausted"
    else:
        raise AssertionError("预算耗尽应报错")
    assert ctx.requests_used == 4


def test_12_deadline_priority_and_remaining():
    ctx = create_generation_context(10, 1, 0, now=100.0)
    assert ctx.deadline_monotonic == 110.0
    assert ctx.remaining(now=101.0) == 9.0
    assert ctx.check_and_consume_budget(now=109.999) > 0
    try:
        ctx.check_and_consume_budget(now=110.0)
    except LLMTransportError as exc:
        assert exc.error_code == "deadline_exceeded"
    else:
        raise AssertionError("到期应报错")
    assert ctx.requests_used == 1

    ctx2 = create_generation_context(10, 1, 0, now=100.0)
    try:
        ctx2.check_and_consume_budget(now=120.0)
    except LLMTransportError as exc:
        assert exc.error_code == "deadline_exceeded"
    else:
        raise AssertionError("过期应报错")
    assert ctx2.requests_used == 0


def test_13_create_context_validation_and_cap():
    expect_ctx_error = lambda *a, **k: _expect_ctx_error(*a, **k)
    expect_ctx_error(10, True, 0)
    expect_ctx_error(10, 0, 0)
    expect_ctx_error(10, 4, 0)
    expect_ctx_error(10, 1, True)
    expect_ctx_error(10, 1, -1)
    expect_ctx_error(10, 1, 3)
    expect_ctx_error(True, 1, 0)
    expect_ctx_error(9, 1, 0)
    expect_ctx_error(301, 1, 0)
    expect_ctx_error(10 ** 400, 1, 0)
    ctx = create_generation_context(10, 3, 2, now=0.0)
    assert ctx.max_http_requests == 9
    assert create_generation_context(10, 1, 0, now=0.0).max_http_requests == 1
    cfg = validate_llm_config(base_config())
    c2 = create_generation_context_for_config(cfg, 3)
    assert c2.max_http_requests == 3 * (1 + cfg.max_transport_retries)


def _expect_ctx_error(total, attempts, retries):
    try:
        create_generation_context(total, attempts, retries)
    except LLMConfigError:
        return
    raise AssertionError(f"应拒绝 create_generation_context({total!r},{attempts!r},{retries!r})")


def test_14_concurrent_budget_atomic():
    ctx = GenerationContext(deadline_monotonic=time.monotonic() + 60, max_http_requests=7)
    barrier = threading.Barrier(30)
    results = []
    lock = threading.Lock()

    def worker():
        barrier.wait()
        try:
            ctx.check_and_consume_budget()
            val = "ok"
        except LLMTransportError as exc:
            val = exc.error_code
        with lock:
            results.append(val)

    threads = [threading.Thread(target=worker) for _ in range(30)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert results.count("ok") == 7, results
    assert results.count("request_budget_exhausted") == 23, results
    assert ctx.requests_used == 7


def test_15_contextvar_nested_reset_and_exception():
    assert get_generation_context() is None
    c1 = create_generation_context(30, 1, 0)
    c2 = create_generation_context(30, 2, 0)
    with generation_context(c1):
        assert get_generation_context() is c1
        with generation_context(c2):
            assert get_generation_context() is c2
        assert get_generation_context() is c1
    assert get_generation_context() is None
    try:
        with generation_context(c1):
            raise RuntimeError("boom")
    except RuntimeError:
        pass
    assert get_generation_context() is None

    # 不同线程隔离
    def check(ctx):
        assert get_generation_context() is None
        with generation_context(ctx):
            time.sleep(0.01)
            return get_generation_context() is ctx

    with ThreadPoolExecutor(max_workers=4) as ex:
        outs = list(ex.map(check, [c1, c2, c1, c2]))
    assert all(outs)


def test_16_generation_context_finally_restores_outer():
    outer = create_generation_context(30, 1, 0)
    inner = create_generation_context(30, 1, 0)
    with generation_context(outer):
        try:
            with generation_context(inner):
                raise ValueError("inner")
        except ValueError:
            pass
        assert get_generation_context() is outer
    assert get_generation_context() is None


def test_17_gitignore_and_template_no_local_config():
    gi = (BASE / ".gitignore").read_text(encoding="utf-8")
    assert "reading_llm_config.json" in gi.splitlines()
    assert TEMPLATE.exists()
    proc = subprocess.run(
        ["git", "check-ignore", "-q", "reading_llm_config.json"],
        cwd=BASE,
        capture_output=True,
    )
    assert proc.returncode == 0, "reading_llm_config.json 应被 git 忽略"


def test_18_safe_dict_and_no_network_code():
    cfg = validate_llm_config(base_config())
    safe = cfg.to_safe_dict()
    assert set(safe) == {
        "schema_version", "enabled", "provider", "model", "api_url", "api_key_env",
        "timeout_seconds", "total_timeout_seconds", "max_transport_retries",
        "temperature", "max_output_tokens",
    }
    src = (BASE / "reading_llm.py").read_text(encoding="utf-8")
    for banned in ("urllib.request", "http.client", "socket.create_connection", "urlopen("):
        assert banned not in src, f"S1 不应包含网络访问代码：{banned}"


def test_19_exception_object_never_stores_raw_secret():
    secret = "raw-secret-123-SUPER-UNIQUE"
    exc = LLMRequestError(f"request failed: {secret}", secret=secret)
    assert secret not in str(exc)
    assert secret not in repr(exc)
    assert secret not in getattr(exc, "raw_message", "")
    assert secret not in exc.message
    assert secret not in repr(exc.args)
    for key, value in exc.__dict__.items():
        assert secret not in str(value), f"异常属性 {key} 泄露了明文密钥"
    # 再检查各类异常与不同构造方式
    for cls in (LLMConfigError, LLMTransportError, LLMResponseFormatError, LLMRequestError):
        e = cls("Bearer " + secret, secret=secret)
        assert secret not in str(e)
        assert secret not in repr(e)
        for value in e.__dict__.values():
            assert secret not in str(value)


def main():
    tests = [(name, fn) for name, fn in sorted(globals().items()) if name.startswith("test_") and callable(fn)]
    passed = 0
    for name, fn in tests:
        try:
            fn()
        except Exception as exc:  # noqa: BLE001
            print(f"[FAIL] {name}: {type(exc).__name__}: {exc}")
            raise
        passed += 1
        print(f"[PASS] {name}")
    print(f"ALL {passed}/{len(tests)} PASSED")


if __name__ == "__main__":
    main()