"""D2-4-S1：真实 LLM 接入的 Provider 接口、配置校验、执行上下文与脱敏工具。

本阶段只提供纯本地基础设施，不发起任何真实网络请求，不修改 reading_engine.py。
HTTP/HTTPS Provider 与非阻塞读取实现属于 D2-4-S2。
"""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
import errno
import json
import math
import os
from pathlib import Path
import re
import selectors
import socket
import ssl
import threading
import time
from typing import Any, Mapping, Protocol, runtime_checkable
from urllib.parse import urlsplit


# ---------------------------------------------------------------------------
# 错误类型（消息统一经过脱敏，禁止拼接密钥/请求头/完整响应）
# ---------------------------------------------------------------------------

class LLMError(Exception):
    """所有 LLM 相关异常的基类，支持结构化 error_code。"""

    default_error_code = "llm_error"

    def __init__(
        self,
        message: str = "",
        *,
        error_code: str | None = None,
        status_code: int | None = None,
        secret: str | None = None,
    ) -> None:
        self.error_code = error_code or self.default_error_code
        self.status_code = status_code
        clean = redact_text(str(message), secret=secret)
        # 安全约束：异常对象不得保存未经脱敏的原始消息；只保留脱敏后的文本。
        self.message = clean
        self.raw_message = clean
        super().__init__(clean)


class LLMConfigError(LLMError):
    default_error_code = "invalid_config"


class LLMProviderError(LLMError):
    default_error_code = "provider_error"


class LLMTransportError(LLMProviderError):
    default_error_code = "transport_error"


class LLMResponseFormatError(LLMProviderError):
    default_error_code = "response_format_error"


class LLMRequestError(LLMProviderError):
    default_error_code = "request_error"


# ---------------------------------------------------------------------------
# 脱敏工具：先脱敏，再按需截断
# ---------------------------------------------------------------------------

_BEARER_RE = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=\-]+")
_SK_RE = re.compile(r"\bsk-[A-Za-z0-9_\-]{4,}\b")
_KEY_VALUE_RE = re.compile(
    r"(?i)\b(api[_-]?key|access[_-]?token|authorization|token|key)\b"
    r"\s*[:=]\s*['\"]?(?!Bearer\b)[^\s'\"&,;]+"
)
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
REDACTED = "[REDACTED]"


def redact_text(text: Any, *, secret: str | None = None, max_length: int | None = None) -> str:
    """对日志/异常摘要做脱敏；如需截断，必须在脱敏之后执行。"""
    value = "" if text is None else str(text)

    if secret:
        value = value.replace(str(secret), REDACTED)

    value = _BEARER_RE.sub(f"Bearer {REDACTED}", value)
    value = _SK_RE.sub(REDACTED, value)
    value = _KEY_VALUE_RE.sub(lambda m: f"{m.group(1)}={REDACTED}", value)
    value = _CONTROL_RE.sub("", value)

    if max_length is not None:
        if not isinstance(max_length, int) or isinstance(max_length, bool) or max_length < 0:
            raise ValueError("max_length 必须是非负整数")
        value = value[:max_length]
    return value


def redact_preview(text: Any, *, secret: str | None = None, max_length: int = 1000) -> str:
    """失败日志 raw_response_preview 专用：先脱敏，再截断（默认 1000 字符）。"""
    return redact_text(text, secret=secret, max_length=max_length)


def sanitize_error_message(text: Any, *, secret: str | None = None) -> str:
    """异常消息脱敏（不截断，但不得包含密钥/Authorization）。"""
    return redact_text(text, secret=secret)


# ---------------------------------------------------------------------------
# LLM Provider 协议（S1 只定义接口；S2 才实现真实网络适配器）
# ---------------------------------------------------------------------------

@runtime_checkable
class LLMProvider(Protocol):
    def generate(self, prompt: str, attempt: int) -> str:
        """返回模型原始文本；真实 HTTP 适配器在 S2 实现。"""
        ...


# ---------------------------------------------------------------------------
# 配置模型与严格校验
# ---------------------------------------------------------------------------

CONFIG_REQUIRED_FIELDS = {
    "schema_version",
    "provider",
    "model",
    "api_url",
    "api_key_env",
    "timeout_seconds",
    "total_timeout_seconds",
    "max_transport_retries",
    "temperature",
    "max_output_tokens",
}
CONFIG_OPTIONAL_FIELDS = {"enabled"}
CONFIG_ALL_FIELDS = CONFIG_REQUIRED_FIELDS | CONFIG_OPTIONAL_FIELDS
ALLOWED_PROVIDERS = {"openai_compatible"}
_ENV_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_number(value: Any) -> bool:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return False
    try:
        return math.isfinite(float(value))
    except (OverflowError, ValueError):
        return False


def _validate_api_url(value: Any) -> list[str]:
    if not isinstance(value, str) or not value.strip():
        return ["api_url 必须是非空字符串"]
    value = value.strip()
    if any(ch.isspace() for ch in value):
        return ["api_url 不允许包含空白字符"]
    try:
        parts = urlsplit(value)
    except ValueError:
        return ["api_url 不是合法 URL"]
    if parts.username is not None or parts.password is not None:
        return ["api_url 不允许包含用户名或密码等敏感信息"]
    try:
        port = parts.port
    except ValueError:
        return ["api_url 端口不合法（必须是 1–65535 的数字）"]
    if port is not None and not (1 <= port <= 65535):
        return ["api_url 端口不合法（必须是 1–65535 的数字）"]
    host = (parts.hostname or "").lower()
    if not host:
        return ["api_url 缺少主机名"]
    if parts.scheme.lower() == "https":
        return []
    if parts.scheme.lower() == "http" and host in {"127.0.0.1", "localhost"}:
        return []
    return ["api_url 必须使用 https；仅 127.0.0.1/localhost 本机 mock 允许 http"]


@dataclass(frozen=True)
class LLMConfig:
    provider: str
    model: str
    api_url: str
    api_key_env: str
    timeout_seconds: float
    total_timeout_seconds: float
    max_transport_retries: int
    temperature: float
    max_output_tokens: int
    schema_version: int = 1
    enabled: bool = True

    def to_safe_dict(self) -> dict[str, Any]:
        """只返回非敏感配置（密钥从不属于 LLMConfig）。"""
        return {
            "schema_version": self.schema_version,
            "enabled": self.enabled,
            "provider": self.provider,
            "model": self.model,
            "api_url": self.api_url,
            "api_key_env": self.api_key_env,
            "timeout_seconds": self.timeout_seconds,
            "total_timeout_seconds": self.total_timeout_seconds,
            "max_transport_retries": self.max_transport_retries,
            "temperature": self.temperature,
            "max_output_tokens": self.max_output_tokens,
        }

    def __repr__(self) -> str:  # 不暴露任何环境变量值
        d = self.to_safe_dict()
        fields = ", ".join(f"{k}={d[k]!r}" for k in (
            "provider", "model", "api_url", "api_key_env",
            "timeout_seconds", "total_timeout_seconds",
            "max_transport_retries", "temperature", "max_output_tokens",
            "enabled",
        ))
        return f"LLMConfig({fields})"


def validate_llm_config(data: Mapping[str, Any]) -> LLMConfig:
    """严格校验配置字典；任何非法配置在发起请求前抛 LLMConfigError。"""
    if not isinstance(data, Mapping):
        raise LLMConfigError("配置必须是 JSON 对象", error_code="invalid_config")

    errors: list[str] = []
    keys = set(data.keys())
    extra = sorted(keys - CONFIG_ALL_FIELDS)
    missing = sorted(CONFIG_REQUIRED_FIELDS - keys)
    if extra:
        errors.append(f"不允许的配置字段：{', '.join(extra)}")
    if missing:
        errors.append(f"缺少配置字段：{', '.join(missing)}")

    schema_version = data.get("schema_version")
    if not _is_int(schema_version) or schema_version != 1:
        errors.append("schema_version 必须是整数 1（不接受 bool 或其它值）")

    enabled = data.get("enabled", True)
    if not isinstance(enabled, bool):
        errors.append("enabled 必须是 bool")

    provider = data.get("provider")
    if not isinstance(provider, str) or provider not in ALLOWED_PROVIDERS:
        errors.append("provider 仅允许 openai_compatible")

    model = data.get("model")
    if not isinstance(model, str) or not model.strip():
        errors.append("model 必须是非空字符串")

    errors.extend(_validate_api_url(data.get("api_url")))

    api_key_env = data.get("api_key_env")
    if not isinstance(api_key_env, str) or not _ENV_NAME_RE.match(api_key_env):
        errors.append("api_key_env 必须是合法环境变量名（只存变量名，不存密钥本体）")

    timeout_seconds = data.get("timeout_seconds")
    if not _is_int(timeout_seconds) or not (1 <= timeout_seconds <= 120):
        errors.append("timeout_seconds 必须是 1–120 的整数（排除 bool）")

    total_timeout_seconds = data.get("total_timeout_seconds")
    if not _is_int(total_timeout_seconds) or not (10 <= total_timeout_seconds <= 300):
        errors.append("total_timeout_seconds 必须是 10–300 的整数（排除 bool）")

    if _is_int(timeout_seconds) and _is_int(total_timeout_seconds):
        if total_timeout_seconds < timeout_seconds:
            errors.append("total_timeout_seconds 不得小于 timeout_seconds")

    max_transport_retries = data.get("max_transport_retries")
    if not _is_int(max_transport_retries) or not (0 <= max_transport_retries <= 2):
        errors.append("max_transport_retries 必须是 0–2 的整数（排除 bool）")

    temperature = data.get("temperature")
    if not _is_number(temperature) or not (0 <= float(temperature) <= 2):
        errors.append("temperature 必须是 0–2 的数字（排除 bool）")

    max_output_tokens = data.get("max_output_tokens")
    if not _is_int(max_output_tokens) or not (64 <= max_output_tokens <= 4000):
        errors.append("max_output_tokens 必须是 64–4000 的整数（排除 bool）")

    if errors:
        raise LLMConfigError("配置校验失败：" + "；".join(errors), error_code="invalid_config")

    return LLMConfig(
        schema_version=int(schema_version),
        enabled=bool(enabled),
        provider=str(provider),
        model=model.strip(),
        api_url=data["api_url"].strip(),
        api_key_env=api_key_env,
        timeout_seconds=float(timeout_seconds),
        total_timeout_seconds=float(total_timeout_seconds),
        max_transport_retries=int(max_transport_retries),
        temperature=float(temperature),
        max_output_tokens=int(max_output_tokens),
    )


def load_llm_config(path: str | os.PathLike[str]) -> LLMConfig:
    """从本地 JSON 读取并校验配置；错误消息不回显文件原文。"""
    try:
        text = Path(path).read_text(encoding="utf-8")
    except OSError as exc:
        raise LLMConfigError(f"无法读取配置文件：{type(exc).__name__}", error_code="config_read_error") from None
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        raise LLMConfigError("配置文件不是合法 JSON", error_code="config_parse_error") from None
    return validate_llm_config(data)


def resolve_api_key(config: LLMConfig, environ: Mapping[str, str] | None = None) -> str:
    """按 api_key_env 读取密钥；错误消息只含变量名，不含任何密钥内容。"""
    if not isinstance(config, LLMConfig):
        raise LLMConfigError("resolve_api_key 需要 LLMConfig", error_code="invalid_config")
    env = os.environ if environ is None else environ
    value = env.get(config.api_key_env)
    if not isinstance(value, str) or not value.strip():
        raise LLMConfigError(
            f"缺少或为空的 API 密钥环境变量：{config.api_key_env}",
            error_code="missing_api_key",
        )
    return value.strip()


# ---------------------------------------------------------------------------
# 单次生成执行上下文：绝对 deadline + 原子请求预算计数器
# ---------------------------------------------------------------------------

@dataclass
class GenerationContext:
    deadline_monotonic: float
    max_http_requests: int
    requests_used: int = 0
    started_at_monotonic: float = field(default_factory=time.monotonic)
    _lock: threading.Lock = field(default_factory=threading.Lock, init=False, repr=False, compare=False)

    def remaining(self, now: float | None = None) -> float:
        current = time.monotonic() if now is None else float(now)
        return self.deadline_monotonic - current

    def check_and_consume_budget(self, now: float | None = None) -> float:
        """同一把锁内完成 deadline 检查、预算检查和 requests_used += 1。"""
        with self._lock:
            current = time.monotonic() if now is None else float(now)
            if current >= self.deadline_monotonic:
                raise LLMTransportError(
                    "本次生成的墙钟截止时间已到",
                    error_code="deadline_exceeded",
                )
            if self.requests_used >= self.max_http_requests:
                raise LLMTransportError(
                    "本次生成的 HTTP 请求预算已耗尽",
                    error_code="request_budget_exhausted",
                )
            self.requests_used += 1
            return self.deadline_monotonic - current


def create_generation_context(
    total_timeout_seconds: float,
    max_attempts: int,
    max_transport_retries: int,
    *,
    now: float | None = None,
) -> GenerationContext:
    """为一次 generate_story() 创建独立上下文；校验失败在发任何请求前报错。"""
    if not _is_int(max_attempts) or not (1 <= max_attempts <= 3):
        raise LLMConfigError("max_attempts 必须是 1–3 的整数（排除 bool）", error_code="invalid_config")
    if not _is_int(max_transport_retries) or not (0 <= max_transport_retries <= 2):
        raise LLMConfigError("max_transport_retries 必须是 0–2 的整数（排除 bool）", error_code="invalid_config")
    if not _is_number(total_timeout_seconds) or not (10 <= float(total_timeout_seconds) <= 300):
        raise LLMConfigError("total_timeout_seconds 必须是 10–300 的数字（排除 bool）", error_code="invalid_config")

    max_http_requests = max_attempts * (1 + max_transport_retries)
    if max_http_requests > 9:
        raise LLMConfigError("HTTP 总请求预算不得超过 9", error_code="invalid_config")
    start = time.monotonic() if now is None else float(now)
    return GenerationContext(
        deadline_monotonic=start + float(total_timeout_seconds),
        max_http_requests=max_http_requests,
        started_at_monotonic=start,
    )


def create_generation_context_for_config(
    config: LLMConfig,
    max_attempts: int,
    *,
    now: float | None = None,
) -> GenerationContext:
    if not isinstance(config, LLMConfig):
        raise LLMConfigError("需要 LLMConfig", error_code="invalid_config")
    return create_generation_context(
        config.total_timeout_seconds,
        max_attempts,
        config.max_transport_retries,
        now=now,
    )


_CURRENT_GENERATION_CONTEXT: ContextVar[GenerationContext | None] = ContextVar(
    "reading_llm_generation_context", default=None
)


def get_generation_context() -> GenerationContext | None:
    return _CURRENT_GENERATION_CONTEXT.get()


@contextmanager
def generation_context(ctx: GenerationContext):
    """绑定单次生成上下文；显式 token 仅在持有者的 finally 中 reset。"""
    if not isinstance(ctx, GenerationContext):
        raise TypeError("generation_context 需要 GenerationContext")
    token = _CURRENT_GENERATION_CONTEXT.set(ctx)
    try:
        yield ctx
    finally:
        _CURRENT_GENERATION_CONTEXT.reset(token)


# ---------------------------------------------------------------------------
# D2-4-S2：OpenAI 兼容非阻塞 HTTP/HTTPS Provider
# ---------------------------------------------------------------------------

MAX_RESPONSE_BYTES = 1024 * 1024
MAX_HEADER_BYTES = 64 * 1024
MAX_CHUNK_LINE_BYTES = 64
_READ_CHUNK = 64 * 1024


def _redact_error_text(text: Any, secret: str | None = None) -> str:
    return redact_text(text, secret=secret)


def _check_control_free_secret(secret: str) -> None:
    if not isinstance(secret, str) or not secret:
        raise LLMConfigError("API 密钥为空", error_code="invalid_api_key")
    if any(ord(ch) < 33 or ord(ch) > 126 for ch in secret):
        raise LLMConfigError("API 密钥包含非法空白/控制或非 ASCII 字符", error_code="invalid_api_key")


class _ChunkedDecoder:
    """HTTP/1.1 chunked 增量解码器：严格帧边界 + 解码后 1MB 立即上限。"""

    def __init__(self, max_bytes: int = MAX_RESPONSE_BYTES) -> None:
        self.max_bytes = max_bytes
        self.buf = bytearray()
        self.state = "size"
        self.chunk_remaining = 0
        self.decoded_total = 0
        self.done = False

    def _format_error(self, message: str = "chunked 响应格式非法") -> LLMResponseFormatError:
        return LLMResponseFormatError(message, error_code="invalid_chunked_response")

    def feed(self, data: bytes) -> bytes:
        if data:
            self.buf.extend(data)
        out = bytearray()
        while True:
            if self.state == "done":
                break
            if self.state == "size":
                pos = self.buf.find(b"\r\n")
                if pos < 0:
                    if len(self.buf) > MAX_CHUNK_LINE_BYTES:
                        raise self._format_error("chunk size 行过长")
                    break
                if pos > MAX_CHUNK_LINE_BYTES or pos == 0:
                    raise self._format_error("chunk size 行为空或过长")
                line = bytes(self.buf[:pos])
                del self.buf[:pos + 2]
                token = line.split(b";", 1)[0].strip()
                if not token or any(c not in b"0123456789abcdefABCDEF" for c in token):
                    raise self._format_error("chunk size 不是合法十六进制")
                try:
                    size = int(token, 16)
                except ValueError:
                    raise self._format_error("chunk size 无法解析") from None
                if size < 0:
                    raise self._format_error("chunk size 为负")
                if size == 0:
                    self.state = "trailers"
                else:
                    if self.decoded_total + size > self.max_bytes:
                        raise LLMResponseFormatError(
                            "LLM 响应解码后超过 1MB 上限",
                            error_code="response_too_large",
                        )
                    self.chunk_remaining = size
                    self.state = "data"
            elif self.state == "data":
                take = min(self.chunk_remaining, len(self.buf))
                if take == 0:
                    break
                chunk = bytes(self.buf[:take])
                del self.buf[:take]
                self.decoded_total += take
                if self.decoded_total > self.max_bytes:
                    raise LLMResponseFormatError(
                        "LLM 响应解码后超过 1MB 上限",
                        error_code="response_too_large",
                    )
                out.extend(chunk)
                self.chunk_remaining -= take
                if self.chunk_remaining == 0:
                    self.state = "data_crlf"
            elif self.state == "data_crlf":
                if len(self.buf) < 2:
                    break
                if bytes(self.buf[:2]) != b"\r\n":
                    raise self._format_error("chunk 数据后缺少 CRLF")
                del self.buf[:2]
                self.state = "size"
            elif self.state == "trailers":
                pos = self.buf.find(b"\r\n")
                if pos < 0:
                    if len(self.buf) > 128:
                        raise self._format_error("chunked trailer 行过长")
                    break
                line = bytes(self.buf[:pos])
                del self.buf[:pos + 2]
                if len(line) > 128:
                    raise self._format_error("chunked trailer 行过长")
                if line == b"":
                    self.state = "done"
                    self.done = True
                    break
                # 简化：只校验 trailer 是可见 ASCII 且含冒号形态，不读取其语义
                try:
                    text = line.decode("ascii")
                except UnicodeDecodeError:
                    raise self._format_error("chunked trailer 非 ASCII") from None
                if ":" not in text or any(ord(c) < 32 and c != "\t" for c in text):
                    raise self._format_error("chunked trailer 格式非法")
            else:
                raise self._format_error()
        return bytes(out)


class OpenAICompatibleProvider:
    """OpenAI 兼容 Chat Completions Provider（标准库非阻塞 HTTP/HTTPS 实现）。

    - 默认使用严格 TLS 校验；
    - 不提供 tools/functions/tool_choice；
    - 密钥只在 generate() 内从环境变量读取为局部变量，不写入实例/repr/异常/日志；
    - deadline 与请求预算来自当前 GenerationContext；若直接调用则创建一次性局部上下文。
    """

    def __init__(
        self,
        config: LLMConfig,
        *,
        environ: Mapping[str, str] | None = None,
        sleep_fn: Any = None,
    ) -> None:
        if not isinstance(config, LLMConfig):
            raise LLMConfigError("OpenAICompatibleProvider 需要 LLMConfig", error_code="invalid_config")
        self.config = config
        # 测试可注入 environ；只保留本配置所需变量名对应的值，避免把整份环境带进实例。
        self._environ = None if environ is None else {config.api_key_env: environ.get(config.api_key_env)}
        self._sleep_fn = time.sleep if sleep_fn is None else sleep_fn

    def __repr__(self) -> str:
        return f"OpenAICompatibleProvider(config={self.config!r})"

    # -- public API ---------------------------------------------------------

    def generate(self, prompt: str, attempt: int) -> str:
        if not isinstance(prompt, str) or not prompt.strip():
            raise LLMRequestError("prompt 必须是非空字符串", error_code="invalid_prompt")
        if isinstance(attempt, bool) or not isinstance(attempt, int) or attempt < 0:
            raise LLMRequestError("attempt 必须是非负整数", error_code="invalid_attempt")
        if not self.config.enabled:
            raise LLMConfigError("LLM 接入未启用（enabled=false）", error_code="llm_disabled")

        api_key = resolve_api_key(self.config, self._environ)
        _check_control_free_secret(api_key)

        ctx = get_generation_context()
        if ctx is None:
            local = create_generation_context_for_config(self.config, max_attempts=1)
            with generation_context(local):
                ctx = local
                return self._generate_with_retry(prompt, attempt, api_key, ctx)
        return self._generate_with_retry(prompt, attempt, api_key, ctx)

    # -- request orchestration ---------------------------------------------

    def _build_payload(self, prompt: str, attempt: int) -> bytes:
        cfg = self.config
        payload = {
            "model": cfg.model,
            "messages": [{"role": "user", "content": prompt}],
            "temperature": cfg.temperature,
            "max_tokens": cfg.max_output_tokens,
            "stream": False,
        }
        # 明确禁止工具/函数调用字段
        return json.dumps(payload, ensure_ascii=False).encode("utf-8")

    def _generate_with_retry(self, prompt: str, attempt: int, api_key: str, ctx: GenerationContext) -> str:
        payload = self._build_payload(prompt, attempt)
        max_retries = self.config.max_transport_retries
        last_exc: LLMTransportError | None = None

        for transport_try in range(max_retries + 1):
            try:
                raw = self._request_once(payload, api_key, ctx)
                return self._extract_content(raw, api_key)
            except LLMTransportError as exc:
                last_exc = exc
                if exc.error_code in {"deadline_exceeded", "request_budget_exhausted"}:
                    raise
                if transport_try >= max_retries:
                    raise
                remaining = ctx.remaining()
                if remaining <= 0:
                    raise LLMTransportError(
                        "本次生成的墙钟截止时间已到",
                        error_code="deadline_exceeded",
                    ) from None
                backoff = min(0.5 * (2 ** transport_try), remaining)
                if backoff < 0:
                    backoff = 0.0
                if backoff > 0:
                    self._sleep_fn(backoff)
                if ctx.remaining() <= 0:
                    raise LLMTransportError(
                        "本次生成的墙钟截止时间已到",
                        error_code="deadline_exceeded",
                    ) from None
            except LLMRequestError:
                raise
        if last_exc is not None:
            raise last_exc
        raise LLMTransportError("LLM 请求失败", error_code="transport_error")

    # -- single HTTP/HTTPS attempt -----------------------------------------

    def _request_once(self, payload: bytes, api_key: str, ctx: GenerationContext) -> bytes:
        cfg = self.config
        parts = urlsplit(cfg.api_url)
        host = (parts.hostname or "").lower()
        if not host:
            raise LLMConfigError("api_url 缺少主机名", error_code="invalid_config")
        scheme = parts.scheme.lower()
        default_port = 443 if scheme == "https" else 80
        try:
            port = parts.port or default_port
        except ValueError:
            raise LLMConfigError("api_url 端口不合法", error_code="invalid_config") from None

        # 预算与 deadline 在 DNS/建连前检查
        rem = ctx.check_and_consume_budget()
        if rem <= 0:
            raise LLMTransportError("本次生成的墙钟截止时间已到", error_code="deadline_exceeded")

        path = parts.path or "/"
        if parts.query:
            path += "?" + parts.query
        host_header = host if parts.port is None or port == default_port else f"{host}:{port}"
        if ":" in host and not host.startswith("["):
            host_header = f"[{host}]" if parts.port is None or port == default_port else f"[{host}]:{port}"
        request_head = (
            f"POST {path} HTTP/1.1\r\n"
            f"Host: {host_header}\r\n"
            f"Authorization: Bearer {api_key}\r\n"
            f"Content-Type: application/json\r\n"
            f"Accept: application/json\r\n"
            f"Content-Length: {len(payload)}\r\n"
            f"Connection: close\r\n"
            f"\r\n"
        ).encode("ascii")
        request_bytes = request_head + payload

        last_progress = time.monotonic()
        addr, last_progress = self._resolve_host(host, port, ctx, last_progress)
        sock: socket.socket | None = None
        raw_sock: socket.socket | None = None
        try:
            family, socktype, proto, _canon, sockaddr = addr
            raw_sock = socket.socket(family, socktype, proto)
            raw_sock.setblocking(False)
            sock = raw_sock
            last_progress = self._connect_socket(sock, sockaddr, ctx, last_progress)

            if scheme == "https":
                tls_ctx = ssl.create_default_context()
                try:
                    tls_sock = tls_ctx.wrap_socket(
                        raw_sock,
                        server_hostname=host,
                        do_handshake_on_connect=False,
                    )
                except (ssl.SSLError, OSError) as exc:
                    raise LLMTransportError(
                        f"TLS 握手失败：{type(exc).__name__}",
                        error_code="tls_error",
                        secret=api_key,
                    ) from None
                sock = tls_sock
                tls_sock.setblocking(False)
                last_progress = self._tls_handshake(tls_sock, ctx, last_progress, api_key)

            last_progress = self._send_all(sock, request_bytes, ctx, last_progress, api_key)
            raw_body = self._recv_http_response(sock, ctx, last_progress, api_key)
            return raw_body
        except (LLMConfigError, LLMTransportError, LLMRequestError, LLMResponseFormatError):
            raise
        except (socket.timeout, TimeoutError):
            raise LLMTransportError("请求超时", error_code="request_timeout", secret=api_key) from None
        except (ssl.SSLError, OSError) as exc:
            raise LLMTransportError(
                f"网络请求失败：{type(exc).__name__}",
                error_code="network_error",
                secret=api_key,
            ) from None
        finally:
            if sock is not None:
                try:
                    sock.close()
                except Exception:
                    pass
            if raw_sock is not None and raw_sock is not sock:
                try:
                    raw_sock.close()
                except Exception:
                    pass

    # -- DNS / socket / TLS / IO helpers ------------------------------------

    def _resolve_host(self, host: str, port: int, ctx: GenerationContext, last_progress: float):
        box: dict[str, Any] = {}
        done = threading.Event()

        def runner() -> None:
            try:
                box["result"] = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
            except Exception as exc:  # noqa: BLE001
                box["error"] = exc
            finally:
                done.set()

        thread = threading.Thread(target=runner, name="reading-llm-dns", daemon=True)
        timeout_seconds = self.config.timeout_seconds
        remaining = ctx.remaining()
        if remaining <= 0:
            raise LLMTransportError("本次生成的墙钟截止时间已到", error_code="deadline_exceeded")
        thread.start()
        # DNS 等待同时受总 deadline 与单次无进展 timeout 约束；两线每轮重算。
        while True:
            remaining = ctx.remaining()
            if remaining <= 0:
                raise LLMTransportError("本次生成的墙钟截止时间已到", error_code="deadline_exceeded")
            no_progress = time.monotonic() - last_progress
            if no_progress >= timeout_seconds:
                raise LLMTransportError("DNS 解析超时", error_code="request_timeout")
            wait_for = min(remaining, max(0.0, timeout_seconds - no_progress))
            if wait_for <= 0:
                continue
            thread.join(timeout=max(0.0, wait_for))
            if not thread.is_alive():
                break
        if ctx.remaining() <= 0:
            raise LLMTransportError("本次生成的墙钟截止时间已到", error_code="deadline_exceeded")
        if time.monotonic() - last_progress >= timeout_seconds:
            raise LLMTransportError("DNS 解析超时", error_code="request_timeout")
        if "error" in box:
            raise LLMTransportError(
                f"DNS 解析失败：{type(box['error']).__name__}",
                error_code="dns_error",
            )
        result = box.get("result") or []
        if not result:
            raise LLMTransportError("DNS 解析结果为空", error_code="dns_error")
        # DNS 成功完成属于阶段进展：刷新无进展基线，供后续 TCP 建连使用。
        return result[0], time.monotonic()

    def _connect_socket(self, sock: socket.socket, sockaddr: Any, ctx: GenerationContext, last_progress: float) -> float:
        err = sock.connect_ex(sockaddr)
        in_progress = {
            errno.EINPROGRESS,
            errno.EALREADY,
            errno.EWOULDBLOCK,
            getattr(errno, "WSAEWOULDBLOCK", errno.EWOULDBLOCK),
            getattr(errno, "WSAEINPROGRESS", errno.EINPROGRESS),
        }
        if err == 0:
            return time.monotonic()
        if err not in in_progress:
            raise LLMTransportError("建立 TCP 连接失败", error_code="connect_error")
        self._wait_io(sock, selectors.EVENT_WRITE, ctx, last_progress, self.config.timeout_seconds)
        so_err = sock.getsockopt(socket.SOL_SOCKET, socket.SO_ERROR)
        if so_err:
            raise LLMTransportError("建立 TCP 连接失败", error_code="connect_error")
        # 连接完成时刷新无进展基线，供后续 TLS/发送/读取使用。
        return time.monotonic()

    def _tls_handshake(self, sock: ssl.SSLSocket, ctx: GenerationContext, last_progress: float, api_key: str) -> float:
        while True:
            if ctx.remaining() <= 0:
                raise LLMTransportError("本次生成的墙钟截止时间已到", error_code="deadline_exceeded")
            try:
                sock.do_handshake()
                return time.monotonic()
            except ssl.SSLWantReadError:
                last_progress = self._wait_io(sock, selectors.EVENT_READ, ctx, last_progress, self.config.timeout_seconds)
            except ssl.SSLWantWriteError:
                last_progress = self._wait_io(sock, selectors.EVENT_WRITE, ctx, last_progress, self.config.timeout_seconds)
            except (ssl.SSLError, OSError) as exc:
                raise LLMTransportError(
                    f"TLS 握手失败：{type(exc).__name__}",
                    error_code="tls_error",
                    secret=api_key,
                ) from None

    def _wait_io(self, sock: socket.socket, event: int, ctx: GenerationContext, last_progress: float, timeout_seconds: float) -> float:
        """等待 socket 事件；每轮严格重算 remaining，绝不等待超过 deadline。"""
        sel = selectors.DefaultSelector()
        try:
            sel.register(sock, event)
            while True:
                now = time.monotonic()
                remaining = ctx.deadline_monotonic - now
                if remaining <= 0:
                    raise LLMTransportError("本次生成的墙钟截止时间已到", error_code="deadline_exceeded")
                no_progress = now - last_progress
                if no_progress >= timeout_seconds:
                    raise LLMTransportError("请求超时", error_code="request_timeout")
                wait_for = min(remaining, 0.05, max(0.001, timeout_seconds - no_progress))
                events = sel.select(timeout=max(0.0, wait_for))
                if events:
                    return last_progress
                # 无事件：下一轮重算 deadline / 无进展超时
        finally:
            sel.close()

    def _send_all(self, sock: socket.socket, data: bytes, ctx: GenerationContext, last_progress: float, api_key: str) -> float:
        view = memoryview(data)
        sent = 0
        while sent < len(view):
            if ctx.remaining() <= 0:
                raise LLMTransportError("本次生成的墙钟截止时间已到", error_code="deadline_exceeded", secret=api_key)
            try:
                n = sock.send(view[sent:])
            except (BlockingIOError, InterruptedError):
                last_progress = self._wait_io(sock, selectors.EVENT_WRITE, ctx, last_progress, self.config.timeout_seconds)
                continue
            except ssl.SSLWantWriteError:
                last_progress = self._wait_io(sock, selectors.EVENT_WRITE, ctx, last_progress, self.config.timeout_seconds)
                continue
            except ssl.SSLWantReadError:
                last_progress = self._wait_io(sock, selectors.EVENT_READ, ctx, last_progress, self.config.timeout_seconds)
                continue
            except (ssl.SSLError, OSError) as exc:
                raise LLMTransportError(
                    f"发送请求失败：{type(exc).__name__}",
                    error_code="network_error",
                    secret=api_key,
                ) from None
            if n <= 0:
                raise LLMTransportError("发送请求失败：连接已关闭", error_code="network_error", secret=api_key)
            sent += n
            last_progress = time.monotonic()
        return last_progress

    def _recv_once(self, sock: socket.socket, ctx: GenerationContext, last_progress: float, api_key: str) -> bytes:
        while True:
            if ctx.remaining() <= 0:
                raise LLMTransportError("本次生成的墙钟截止时间已到", error_code="deadline_exceeded", secret=api_key)
            try:
                data = sock.recv(_READ_CHUNK)
                return data
            except (BlockingIOError, InterruptedError):
                last_progress = self._wait_io(sock, selectors.EVENT_READ, ctx, last_progress, self.config.timeout_seconds)
                continue
            except ssl.SSLWantReadError:
                last_progress = self._wait_io(sock, selectors.EVENT_READ, ctx, last_progress, self.config.timeout_seconds)
                continue
            except ssl.SSLWantWriteError:
                last_progress = self._wait_io(sock, selectors.EVENT_WRITE, ctx, last_progress, self.config.timeout_seconds)
                continue
            except (ssl.SSLError, OSError) as exc:
                raise LLMTransportError(
                    f"读取响应失败：{type(exc).__name__}",
                    error_code="network_error",
                    secret=api_key,
                ) from None

    def _recv_http_response(self, sock: socket.socket, ctx: GenerationContext, last_progress: float, api_key: str) -> bytes:
        buf = bytearray()
        raw_bytes_read = 0
        while b"\r\n\r\n" not in buf:
            if len(buf) > MAX_HEADER_BYTES:
                raise LLMResponseFormatError("响应头超过 64KB 上限", error_code="invalid_http_response")
            if ctx.remaining() <= 0:
                raise LLMTransportError("本次生成的墙钟截止时间已到", error_code="deadline_exceeded", secret=api_key)
            data = self._recv_once(sock, ctx, last_progress, api_key)
            if data == b"":
                raise LLMTransportError("读取响应失败：连接提前关闭", error_code="network_error", secret=api_key)
            last_progress = time.monotonic()
            raw_bytes_read += len(data)
            buf.extend(data)
            if len(buf) > MAX_HEADER_BYTES and b"\r\n\r\n" not in buf:
                raise LLMResponseFormatError("响应头超过 64KB 上限", error_code="invalid_http_response")
        idx = buf.find(b"\r\n\r\n")
        if idx > MAX_HEADER_BYTES:
            raise LLMResponseFormatError("响应头超过 64KB 上限", error_code="invalid_http_response")
        header_block = bytes(buf[:idx])
        leftover = bytes(buf[idx + 4:])
        status, headers = self._parse_http_headers(header_block)
        if status != 200:
            self._raise_for_status(status, api_key)

        transfer_encoding = headers.get("transfer-encoding", "").lower()
        is_chunked = "chunked" in [part.strip() for part in transfer_encoding.split(",")]
        content_length: int | None = None
        if not is_chunked and "content-length" in headers:
            raw_len = headers["content-length"].strip()
            if not raw_len.isdigit():
                raise LLMResponseFormatError("Content-Length 不是合法整数", error_code="invalid_http_response")
            content_length = int(raw_len)
            if content_length > MAX_RESPONSE_BYTES:
                raise LLMResponseFormatError("LLM 响应超过 1MB 上限", error_code="response_too_large")

        if is_chunked:
            decoder = _ChunkedDecoder(MAX_RESPONSE_BYTES)
            body_parts = [decoder.feed(leftover)] if leftover else []
            while not decoder.done:
                if ctx.remaining() <= 0:
                    raise LLMTransportError("本次生成的墙钟截止时间已到", error_code="deadline_exceeded", secret=api_key)
                data = self._recv_once(sock, ctx, last_progress, api_key)
                if data == b"":
                    raise LLMResponseFormatError("chunked 响应提前 EOF", error_code="invalid_chunked_response")
                last_progress = time.monotonic()
                raw_bytes_read += len(data)
                decoded = decoder.feed(data)
                if decoded:
                    body_parts.append(decoded)
            body = b"".join(body_parts)
        elif content_length is not None:
            body_buf = bytearray(leftover)
            if len(body_buf) > content_length:
                del body_buf[content_length:]
            if len(body_buf) > MAX_RESPONSE_BYTES:
                raise LLMResponseFormatError("LLM 响应超过 1MB 上限", error_code="response_too_large")
            while len(body_buf) < content_length:
                if ctx.remaining() <= 0:
                    raise LLMTransportError("本次生成的墙钟截止时间已到", error_code="deadline_exceeded", secret=api_key)
                data = self._recv_once(sock, ctx, last_progress, api_key)
                if data == b"":
                    raise LLMTransportError("读取响应失败：连接提前关闭", error_code="network_error", secret=api_key)
                last_progress = time.monotonic()
                raw_bytes_read += len(data)
                need = content_length - len(body_buf)
                body_buf.extend(data[:need])
                if len(body_buf) > MAX_RESPONSE_BYTES:
                    raise LLMResponseFormatError("LLM 响应超过 1MB 上限", error_code="response_too_large")
            body = bytes(body_buf)
        else:
            # close-delimited 响应（HTTP/1.1 少见但兼容），同样受 1MB 与 deadline 限制
            body_buf = bytearray(leftover)
            if len(body_buf) > MAX_RESPONSE_BYTES:
                raise LLMResponseFormatError("LLM 响应超过 1MB 上限", error_code="response_too_large")
            while True:
                if ctx.remaining() <= 0:
                    raise LLMTransportError("本次生成的墙钟截止时间已到", error_code="deadline_exceeded", secret=api_key)
                data = self._recv_once(sock, ctx, last_progress, api_key)
                if data == b"":
                    break
                last_progress = time.monotonic()
                raw_bytes_read += len(data)
                body_buf.extend(data)
                if len(body_buf) > MAX_RESPONSE_BYTES:
                    raise LLMResponseFormatError("LLM 响应超过 1MB 上限", error_code="response_too_large")
            body = bytes(body_buf)
        # raw_bytes_read 统计网络原始字节；decoded_bytes_read 为体解码后长度（chunked 由解码器逐 chunk 控制）
        decoded_bytes_read = len(body)
        return body

    def _parse_http_headers(self, block: bytes) -> tuple[int, dict[str, str]]:
        try:
            text = block.decode("iso-8859-1")
        except UnicodeDecodeError:
            raise LLMResponseFormatError("响应头编码非法", error_code="invalid_http_response") from None
        lines = text.split("\r\n")
        if not lines or not lines[0]:
            raise LLMResponseFormatError("缺少 HTTP 状态行", error_code="invalid_http_response")
        status_parts = lines[0].split(" ", 2)
        if len(status_parts) < 2 or not status_parts[0].upper().startswith("HTTP/"):
            raise LLMResponseFormatError("HTTP 状态行格式非法", error_code="invalid_http_response")
        try:
            status = int(status_parts[1])
        except ValueError:
            raise LLMResponseFormatError("HTTP 状态码非法", error_code="invalid_http_response") from None
        if not (100 <= status <= 599):
            raise LLMResponseFormatError("HTTP 状态码超出范围", error_code="invalid_http_response")
        headers: dict[str, str] = {}
        for line in lines[1:]:
            if not line:
                continue
            if line[0] in " \t":
                raise LLMResponseFormatError("不支持折叠的 HTTP 响应头", error_code="invalid_http_response")
            if ":" not in line:
                raise LLMResponseFormatError("HTTP 响应头格式非法", error_code="invalid_http_response")
            name, value = line.split(":", 1)
            name_l = name.strip().lower()
            if not name_l:
                raise LLMResponseFormatError("HTTP 响应头名称为空", error_code="invalid_http_response")
            value_s = value.strip()
            if name_l in headers and name_l in {"content-length", "transfer-encoding"}:
                if headers[name_l].lower() != value_s.lower():
                    raise LLMResponseFormatError("HTTP 响应头重复且冲突", error_code="invalid_http_response")
            headers[name_l] = value_s
        return status, headers

    def _raise_for_status(self, status: int, api_key: str) -> None:
        if status == 429:
            raise LLMTransportError("LLM 服务限流（HTTP 429）", error_code="rate_limited", status_code=429, secret=api_key)
        if 500 <= status <= 599:
            raise LLMTransportError(
                f"LLM 服务端错误（HTTP {status}）",
                error_code="server_error",
                status_code=status,
                secret=api_key,
            )
        if 400 <= status <= 499:
            raise LLMRequestError(
                f"LLM 请求错误（HTTP {status}）",
                error_code="request_status",
                status_code=status,
                secret=api_key,
            )
        raise LLMRequestError(
            f"LLM 返回非 200 状态（HTTP {status}）",
            error_code="unexpected_status",
            status_code=status,
            secret=api_key,
        )

    def _extract_content(self, raw_body: bytes, api_key: str) -> str:
        try:
            text = raw_body.decode("utf-8")
        except UnicodeDecodeError:
            raise LLMResponseFormatError("角色响应体不是合法 UTF-8", error_code="invalid_response_json") from None
        try:
            obj = json.loads(text)
        except json.JSONDecodeError:
            raise LLMResponseFormatError("响应体不是合法 JSON", error_code="invalid_response_json") from None
        if not isinstance(obj, dict):
            raise LLMResponseFormatError("响应 JSON 顶层必须是对象", error_code="invalid_response_json")
        choices = obj.get("choices")
        if not isinstance(choices, list) or len(choices) != 1:
            raise LLMResponseFormatError("响应 choices 必须恰有一个元素", error_code="invalid_response_schema")
        choice = choices[0]
        if not isinstance(choice, dict):
            raise LLMResponseFormatError("响应 choice 必须是对象", error_code="invalid_response_schema")
        message = choice.get("message")
        if not isinstance(message, dict):
            raise LLMResponseFormatError("响应 message 必须是对象", error_code="invalid_response_schema")
        if "tool_calls" in message:
            raise LLMResponseFormatError("模型返回了禁止的 tool_calls", error_code="tool_calls_forbidden")
        content = message.get("content")
        if not isinstance(content, str) or not content.strip():
            raise LLMResponseFormatError("模型 content 必须是非空字符串", error_code="invalid_response_schema")
        return content