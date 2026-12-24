"""D2-4-S1：真实 LLM 接入的 Provider 接口、配置校验、执行上下文与脱敏工具。

本阶段只提供纯本地基础设施，不发起任何真实网络请求，不修改 reading_engine.py。
HTTP/HTTPS Provider 与非阻塞读取实现属于 D2-4-S2。
"""

from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
import json
import math
import os
from pathlib import Path
import re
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