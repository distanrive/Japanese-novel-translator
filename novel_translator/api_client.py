"""Multi-provider translation API client.

Uses direct HTTP via ``httpx`` so the same bounded retry, ``Retry-After``
parsing, cancellation, redaction and error-classification logic applies to all
wire protocols we support: OpenAI Chat Completions, OpenAI Responses,
Anthropic Messages and Google Gemini.
"""

from __future__ import annotations

import contextlib
import random
import re
import threading
import time
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any, Callable, Protocol
from urllib.parse import quote

from .api_providers import (
    DEFAULT_BASE_URL,
    PROTOCOL_ANTHROPIC_MESSAGES,
    PROTOCOL_GOOGLE_GEMINI,
    PROTOCOL_OPENAI_CHAT,
    PROTOCOL_OPENAI_RESPONSES,
    get_provider,
    normalize_protocol,
    normalize_provider,
    provider_requires_api_key,
)
from .config import (
    DEFAULT_MAX_OUTPUT_TOKENS,
    MAX_CONCURRENCY,
    AppConfig,
    resolve_api_key,
)
from .concurrency import ConcurrencyLimitError, make_request_limiter
from .errors import ApiError, PipelineCancelled, ResponseTruncated
from .reasoning import (
    DEFAULT_REASONING_MODE,
    ReasoningConfigError,
    build_reasoning_decision,
    normalize_reasoning_budget_tokens,
    normalize_reasoning_mode,
)

ANTHROPIC_VERSION = "2023-06-01"
DEFAULT_PROBE_TIMEOUT_SECONDS = 20
PROBE_MAX_TOKENS = 32
LogCallback = Callable[[str], None]

_SECRET_PATTERNS = (
    re.compile(r"\bsk-[A-Za-z0-9._\-]{6,}"),
    re.compile(r"\bAIza[0-9A-Za-z_\-]{12,}"),
)


class CompletionClient(Protocol):
    def complete(
        self,
        system_prompt: str,
        user_prompt: str,
        history: list[dict[str, str]] | None = None,
    ) -> str: ...


class _EmptyResponse(Exception):
    pass


class _BadResponse(Exception):
    pass


# ---------------------------------------------------------------- retry helpers


def _header_value(headers: Any, name: str) -> Any:
    if not headers:
        return None
    try:
        value = headers.get(name)
        if value is None:
            value = headers.get(name.lower())
        return value
    except Exception:  # noqa: BLE001 - arbitrary test/SDK header objects
        return None


def parse_retry_after(value: Any) -> float | None:
    """Parse a Retry-After value (seconds or HTTP-date) into seconds.

    Returns ``None`` for missing/invalid values and never returns a negative
    number.  The caller is responsible for capping the returned delay.
    """

    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        seconds = float(value)
        if seconds != seconds or seconds in (float("inf"), float("-inf")):
            return None
        return max(0.0, seconds)
    text = str(value).strip()
    if not text:
        return None
    try:
        seconds = float(text)
    except ValueError:
        pass
    else:
        if seconds != seconds or seconds in (float("inf"), float("-inf")):
            return None
        return max(0.0, seconds)
    try:
        parsed = parsedate_to_datetime(text)
    except (TypeError, ValueError, IndexError, OverflowError):
        return None
    if parsed is None:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return max(0.0, (parsed - datetime.now(timezone.utc)).total_seconds())


def retry_delay_seconds(
    exc: BaseException,
    attempt: int,
    *,
    max_wait_seconds: float = 60.0,
) -> float:
    """Bounded retry delay with additive jitter.

    ``exc`` may be an :class:`ApiError` or any exception exposing ``headers``
    (Retry-After) and/or ``status_code`` (existing tests/old SDK exceptions).
    """

    limit = max(0.0, float(max_wait_seconds))
    status = _status_of(exc)
    headers = getattr(exc, "headers", None) or {}
    retry_after = parse_retry_after(_header_value(headers, "Retry-After"))
    if retry_after is None:
        base = (10.0 if status == 429 else 5.0) * (2 ** max(0, int(attempt)))
    else:
        base = retry_after
    base = min(max(0.0, base), limit)
    jitter_ceiling = min(1.0, base * 0.1)
    if jitter_ceiling > 0:
        delay = base + random.uniform(0.0, jitter_ceiling)
    else:
        delay = base
    return min(limit, max(0.0, delay))


def _status_of(exc: BaseException) -> int:
    for attribute in ("status_code", "status"):
        value = getattr(exc, attribute, None)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return int(value)
    return 0


# ---------------------------------------------------------------- URL helpers


def _join_url(base: str, suffix: str) -> str:
    return base.rstrip("/") + "/" + suffix.lstrip("/")


def _openai_chat_url(base: str) -> str:
    root = base.rstrip("/")
    if root.endswith("/chat/completions"):
        return root
    return _join_url(root, "chat/completions")


def _openai_responses_url(base: str) -> str:
    root = base.rstrip("/")
    if root.endswith("/responses"):
        return root
    return _join_url(root, "responses")


def _openai_models_url(base: str) -> str:
    root = base.rstrip("/")
    for suffix in ("/chat/completions", "/responses"):
        if root.endswith(suffix):
            root = root[: -len(suffix)]
            break
    if root.endswith("/models"):
        return root
    return _join_url(root, "models")


def _tools_url(base: str, tool: str) -> str:
    """DeepSeek standalone Search/Fetch endpoint (official docs 2026-12-23)."""

    root = base.rstrip("/")
    for suffix in ("/chat/completions", "/responses", "/messages"):
        if root.endswith(suffix):
            root = root[: -len(suffix)]
            break
    if root.endswith("/anthropic"):
        root = root[: -len("/anthropic")]
    if root.endswith("/v1"):
        return root + f"/tools/{tool}"
    return root + f"/v1/tools/{tool}"


def _anthropic_messages_url(base: str) -> str:
    root = base.rstrip("/")
    if root.endswith("/messages"):
        return root
    if root.endswith("/v1"):
        return root + "/messages"
    return root + "/v1/messages"


def _anthropic_models_url(base: str) -> str:
    root = base.rstrip("/")
    for suffix in ("/v1/messages", "/messages"):
        if root.endswith(suffix):
            root = root[: -len(suffix)]
            break
    if root.endswith("/models"):
        return root
    if root.endswith("/v1"):
        return root + "/models"
    return root + "/v1/models"


def _gemini_models_url(base: str) -> str:
    root = base.rstrip("/")
    if root.endswith("/models"):
        return root
    return root + "/models"


def _gemini_generate_url(base: str, model: str) -> str:
    root = base.rstrip("/")
    name = str(model or "").strip()
    if name.startswith("models/"):
        name = name[len("models/") :]
    quoted = quote(name, safe=":._-")
    if root.endswith("/models"):
        return f"{root}/{quoted}:generateContent"
    return f"{root}/models/{quoted}:generateContent"


# ---------------------------------------------------------------- payload helpers


def _to_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return int(value)
    if isinstance(value, str):
        try:
            return int(float(value.strip()))
        except ValueError:
            return None
    return None


def _flatten_content(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for part in content:
            if isinstance(part, str):
                parts.append(part)
            elif isinstance(part, dict):
                if part.get("type") in (None, "text", "output_text", "input_text"):
                    text = part.get("text")
                    if isinstance(text, str):
                        parts.append(text)
        return "".join(parts)
    return ""


def _extract_error_fields(payload: Any, fallback: str = "") -> tuple[str, str, str]:
    code = error_type = message = ""
    if isinstance(payload, dict):
        error = payload.get("error")
        if isinstance(error, dict):
            code = str(error.get("code") or "")
            error_type = str(error.get("type") or error.get("status") or "")
            message = str(error.get("message") or error.get("detail") or "")
            if not code:
                code = str(error.get("status") or "")
        elif isinstance(error, str):
            message = error
        if not message:
            message = str(
                payload.get("message") or payload.get("detail") or payload.get("msg") or ""
            )
        if not code:
            code = str(payload.get("code") or payload.get("error_code") or "")
        if not error_type:
            error_type = str(payload.get("type") or "")
    if not message:
        message = str(fallback or "").strip()
    return code.strip(), error_type.strip(), message.strip()


def _looks_like_model_error(haystack: str) -> bool:
    if "model" not in haystack and "模型" not in haystack:
        return False
    return any(
        token in haystack
        for token in (
            "not found",
            "not exist",
            "does not exist",
            "invalid",
            "unknown",
            "not support",
            "unsupported",
            "not available",
            "no such",
            "不存在",
            "不支持",
            "不可用",
            "无权限",
        )
    )


def _usage_openai_chat(payload: dict[str, Any]) -> dict[str, int]:
    result: dict[str, int] = {}
    usage = payload.get("usage")
    if not isinstance(usage, dict):
        return result
    for source, target in (
        ("prompt_tokens", "prompt_tokens"),
        ("completion_tokens", "completion_tokens"),
        ("total_tokens", "total_tokens"),
        ("prompt_cache_hit_tokens", "prompt_cache_hit_tokens"),
        ("prompt_cache_miss_tokens", "prompt_cache_miss_tokens"),
    ):
        value = _to_int(usage.get(source))
        if value is not None:
            result[target] = value
    details = usage.get("prompt_tokens_details")
    if isinstance(details, dict):
        cached = _to_int(details.get("cached_tokens"))
        if cached is not None and "prompt_cache_hit_tokens" not in result:
            result["prompt_cache_hit_tokens"] = cached
    return result


def _usage_responses(payload: dict[str, Any]) -> dict[str, int]:
    result: dict[str, int] = {}
    usage = payload.get("usage")
    if not isinstance(usage, dict):
        return result
    for source, target in (
        ("input_tokens", "prompt_tokens"),
        ("output_tokens", "completion_tokens"),
        ("total_tokens", "total_tokens"),
    ):
        value = _to_int(usage.get(source))
        if value is not None:
            result[target] = value
    input_details = usage.get("input_tokens_details")
    if isinstance(input_details, dict):
        cached = _to_int(input_details.get("cached_tokens"))
        if cached is not None:
            result["prompt_cache_hit_tokens"] = cached
    output_details = usage.get("output_tokens_details")
    if isinstance(output_details, dict):
        reasoning = _to_int(output_details.get("reasoning_tokens"))
        if reasoning is not None:
            result["reasoning_tokens"] = reasoning
    if "total_tokens" not in result and "prompt_tokens" in result and "completion_tokens" in result:
        result["total_tokens"] = result["prompt_tokens"] + result["completion_tokens"]
    return result


def _usage_anthropic(payload: dict[str, Any]) -> dict[str, int]:
    result: dict[str, int] = {}
    usage = payload.get("usage")
    if not isinstance(usage, dict):
        return result
    input_tokens = _to_int(usage.get("input_tokens"))
    output_tokens = _to_int(usage.get("output_tokens"))
    cached = _to_int(usage.get("cache_read_input_tokens"))
    if cached is not None:
        result["prompt_cache_hit_tokens"] = cached
    created = _to_int(usage.get("cache_creation_input_tokens"))
    if created is not None:
        result["prompt_cache_miss_tokens"] = created
    # Anthropic's input_tokens excludes cache reads/writes; normalise to the
    # full prompt token count used by the other protocols.
    if input_tokens is not None or cached is not None or created is not None:
        prompt_tokens = (input_tokens or 0) + (cached or 0) + (created or 0)
        result["prompt_tokens"] = prompt_tokens
    if output_tokens is not None:
        result["completion_tokens"] = output_tokens
    if "prompt_tokens" in result or "completion_tokens" in result:
        result["total_tokens"] = (result.get("prompt_tokens") or 0) + (
            result.get("completion_tokens") or 0
        )
    return result


def _usage_gemini(payload: dict[str, Any]) -> dict[str, int]:
    result: dict[str, int] = {}
    usage = payload.get("usageMetadata")
    if not isinstance(usage, dict):
        return result
    for source, target in (
        ("promptTokenCount", "prompt_tokens"),
        ("candidatesTokenCount", "completion_tokens"),
        ("totalTokenCount", "total_tokens"),
        ("cachedContentTokenCount", "prompt_cache_hit_tokens"),
        ("thoughtsTokenCount", "reasoning_tokens"),
    ):
        value = _to_int(usage.get(source))
        if value is not None:
            result[target] = value
    if "total_tokens" not in result and "prompt_tokens" in result and "completion_tokens" in result:
        result["total_tokens"] = result["prompt_tokens"] + result["completion_tokens"]
    return result


# ---------------------------------------------------------------- client


class ApiClient:
    """OpenAI/Anthropic/Gemini-compatible translation API client."""

    def __init__(
        self,
        api_key: str,
        *,
        base_url: str,
        model: str,
        temperature: float = 0.35,
        max_output_tokens: int = DEFAULT_MAX_OUTPUT_TOKENS,
        timeout_seconds: int = 180,
        retries: int = 3,
        protocol: str = PROTOCOL_OPENAI_CHAT,
        provider: str = "deepseek",
        reasoning_mode: str = DEFAULT_REASONING_MODE,
        reasoning_budget_tokens: int = 0,
        max_retry_wait_seconds: int | float = 60,
        stop_event: threading.Event | None = None,
        on_log: LogCallback | None = None,
        limiter: Any | None = None,
    ) -> None:
        import httpx

        self._httpx = httpx
        self.api_key = str(api_key or "").strip()
        self.provider = normalize_provider(provider or "deepseek")
        self.protocol = normalize_protocol(protocol, self.provider)
        spec = get_provider(self.provider)
        self.label = "自定义 API" if self.provider == "custom" else spec.label
        self.base_url = (
            str(base_url or "").strip().rstrip("/") or spec.base_url or DEFAULT_BASE_URL
        )
        self.model_name = str(model or "").strip()
        self.temperature = float(temperature)
        self.max_output_tokens = int(max_output_tokens)
        self.timeout_seconds = max(1, int(timeout_seconds))
        self.retries = max(0, int(retries))
        self.max_retry_wait_seconds = max(0.0, min(3600.0, float(max_retry_wait_seconds)))
        self.reasoning_mode = normalize_reasoning_mode(reasoning_mode)
        self.reasoning_budget_tokens = normalize_reasoning_budget_tokens(
            reasoning_budget_tokens
        )
        self.stop_event = stop_event
        self.on_log = on_log
        self._limiter = limiter
        # A single client is shared by concurrent translation chunks.  httpx's
        # Client is safe to use from multiple threads; keep the mutable
        # counters and callback delivery serialized as well.
        self._state_lock = threading.Lock()
        self._log_lock = threading.RLock()
        self.calls = 0
        self.search_calls = 0
        self.fetch_calls = 0
        self.usage: dict[str, int] = {
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "total_tokens": 0,
        }
        self.retry_delays: list[float] = []
        self._client = httpx.Client(
            timeout=httpx.Timeout(self.timeout_seconds),
            follow_redirects=True,
            headers={"User-Agent": "Japanese-novel-translator/1.0"},
            # httpx defaults to 100 connections, which would silently queue
            # workers when the configured translation/merge concurrency is
            # higher.  Keep the pool at least as wide as the configurable cap.
            limits=httpx.Limits(
                max_connections=MAX_CONCURRENCY,
                max_keepalive_connections=min(64, MAX_CONCURRENCY),
            ),
        )

    @classmethod
    def from_config(
        cls,
        config: AppConfig,
        api_key: str,
        *,
        stop_event: threading.Event | None = None,
        on_log: LogCallback | None = None,
    ) -> "ApiClient":
        api = config.api
        return cls(
            api_key,
            base_url=api.base_url,
            model=api.model,
            temperature=api.temperature,
            max_output_tokens=api.max_output_tokens,
            timeout_seconds=api.timeout_seconds,
            retries=api.retries,
            protocol=api.protocol,
            provider=api.provider,
            reasoning_mode=api.reasoning_mode,
            reasoning_budget_tokens=api.reasoning_budget_tokens,
            max_retry_wait_seconds=api.max_retry_wait_seconds,
            stop_event=stop_event,
            on_log=on_log,
            limiter=make_request_limiter(int(api.max_concurrency)),
        )

    # ------------------------------------------------------------ logging/redaction

    def _log(self, message: str) -> None:
        if self.on_log is None:
            return
        try:
            with self._log_lock:
                self.on_log(message)
        except Exception:  # noqa: BLE001 - logging must never break translation
            pass

    def _redact(self, text: Any) -> str:
        value = str(text or "")
        if self.api_key and len(self.api_key) >= 4:
            value = value.replace(self.api_key, "[REDACTED]")
        for pattern in _SECRET_PATTERNS:
            value = pattern.sub("[REDACTED]", value)
        value = value.strip()
        if len(value) > 500:
            value = value[:497] + "..."
        return value

    def _safe_url(self, url: str) -> str:
        value = str(url or "").split("?", 1)[0].split("#", 1)[0]
        return self._redact(value)

    def _raise_if_cancelled(self) -> None:
        if self.stop_event is not None and self.stop_event.is_set():
            raise PipelineCancelled("任务已停止")

    def _wait(self, delay: float) -> None:
        if delay <= 0:
            return
        self._raise_if_cancelled()
        if self.stop_event is not None:
            interrupted = self.stop_event.wait(delay)
            if interrupted:
                raise PipelineCancelled("任务已停止")
        else:
            time.sleep(delay)
        self._raise_if_cancelled()

    # ------------------------------------------------------------ headers

    def _headers(self) -> dict[str, str]:
        headers: dict[str, str] = {"Accept": "application/json"}
        if self.protocol in (PROTOCOL_OPENAI_CHAT, PROTOCOL_OPENAI_RESPONSES):
            if self.api_key:
                headers["Authorization"] = f"Bearer {self.api_key}"
        elif self.protocol == PROTOCOL_ANTHROPIC_MESSAGES:
            if self.api_key:
                headers["x-api-key"] = self.api_key
            headers["anthropic-version"] = ANTHROPIC_VERSION
        elif self.protocol == PROTOCOL_GOOGLE_GEMINI:
            if self.api_key:
                headers["x-goog-api-key"] = self.api_key
        return headers

    # ------------------------------------------------------------ errors

    def _make_error(
        self,
        status: int,
        payload: Any,
        fallback_text: str = "",
        *,
        operation: str = "chat",
        headers: Any = None,
    ) -> ApiError:
        code, error_type, detail = _extract_error_fields(payload, fallback_text)
        detail = self._redact(detail)
        haystack = f"{code} {error_type} {detail}".lower()
        effective_status = status
        if effective_status < 400 and isinstance(payload, dict):
            error = payload.get("error")
            candidate = error.get("code") if isinstance(error, dict) else None
            if isinstance(candidate, int) and candidate >= 400:
                effective_status = candidate
        if effective_status < 400:
            effective_status = 500

        quota_tokens = (
            "insufficient_quota",
            "quota",
            "billing",
            "balance",
            "credit",
            "余额",
            "配额",
            "欠费",
        )
        auth_tokens = (
            "invalid_api_key",
            "authentication",
            "unauthorized",
            "invalid api key",
            "api key not valid",
            "incorrect api key",
            "invalid x-api-key",
            "permission_error",
            "permission denied",
            "insufficient permissions",
            "invalid key",
            "认证失败",
            "api key is invalid",
            "invalid_authentication",
        )
        has_quota = any(token in haystack for token in quota_tokens)
        has_auth = any(token in haystack for token in auth_tokens)

        retryable = False
        if effective_status == 402 or (
            has_quota and effective_status in (400, 403, 429)
        ):
            kind = "quota"
            message = (
                f"{self.label} API 余额或配额不足（HTTP {effective_status}）："
                "请检查服务商账户余额、套餐配额或计费状态。"
            )
        elif operation in {"search", "fetch"} and effective_status in (
            400,
            403,
            404,
            413,
            422,
        ):
            kind = "web_tool"
            tool_name = "搜索" if operation == "search" else "网页抓取"
            message = (
                f"{self.label} 的网页{tool_name}请求失败（HTTP {effective_status}）："
                "请检查查询/URL 是否有效，或稍后重试。"
            )
        elif effective_status in (401, 403) or (
            effective_status in (400, 422) and has_auth
        ):
            kind = "auth"
            message = (
                f"{self.label} API 认证失败（HTTP {effective_status}）："
                f"API Key 无效、已过期或没有权限。请到「配置」页检查 {get_provider(self.provider).label} "
                "的 API Key 与账号权限。"
            )
        elif effective_status == 429:
            kind = "rate_limit"
            retryable = True
            message = (
                f"{self.label} API 请求被限流（HTTP 429）："
                "请求过于频繁或并发达到上限，请稍后重试。"
            )
        elif operation == "models" and effective_status in (404, 405):
            kind = "models_unavailable"
            message = (
                f"{self.label} 未提供可用的模型列表接口（HTTP {effective_status}）："
                "可以手动填写模型名，或检查 API 地址与协议。"
            )
        elif effective_status == 404 or (
            effective_status in (400, 422) and _looks_like_model_error(haystack)
        ):
            kind = "model_not_found"
            message = (
                f"{self.label} 模型不存在或不可用（HTTP {effective_status}）："
                f"请核对模型名（当前：{self.model_name or '未填写'}），并用「获取模型」查看可用模型；"
                "也可能是 API 地址或协议不匹配。"
            )
        elif effective_status == 413:
            kind = "request_too_large"
            message = (
                f"{self.label} 请求过大（HTTP {effective_status}）："
                "请减小单块最大字符数/最大段落数，或降低最大输出 tokens。"
            )
        elif effective_status == 408:
            kind = "timeout"
            retryable = True
            message = (
                f"{self.label} API 请求超时（HTTP 408）：请稍后重试，或增大超时时间。"
            )
        elif effective_status in (400, 422):
            kind = "bad_request"
            message = (
                f"{self.label} API 请求参数无效（HTTP {effective_status}）："
                "请检查模型名、API 协议、最大输出等设置。"
            )
            if any(token in haystack for token in ("reasoning", "thinking", "effort", "思考")):
                message += (
                    " 若刚更改了思考模式，请确认当前 DeepSeek 模型支持该档位"
                    "（可改选 off 或其他受支持档位；详见 README）。"
                )
        elif effective_status in (409, 425):
            kind = "server"
            retryable = True
            message = (
                f"{self.label} 服务端暂时冲突（HTTP {effective_status}）：请稍后重试。"
            )
        elif 500 <= effective_status <= 599:
            kind = "server"
            retryable = True
            message = (
                f"{self.label} 服务端暂时不可用（HTTP {effective_status}）：请稍后重试。"
            )
        else:
            kind = "api"
            message = f"{self.label} API 请求失败（HTTP {effective_status}）。"

        if detail:
            message = message + f" 服务端信息：{detail}"
        retry_header = _header_value(headers, "Retry-After") if headers is not None else None
        extra_headers = (
            {"Retry-After": str(retry_header)} if retry_header is not None else {}
        )
        return ApiError(
            message,
            kind=kind,
            status=effective_status,
            retryable=retryable,
            provider=self.provider,
            protocol=self.protocol,
            headers=extra_headers,
        )

    def _error_from_response(self, response: Any, *, operation: str) -> ApiError:
        try:
            payload = response.json()
        except Exception:  # noqa: BLE001 - non-JSON gateway response
            payload = None
        return self._make_error(
            int(response.status_code),
            payload,
            getattr(response, "text", "") or "",
            operation=operation,
            headers=getattr(response, "headers", None),
        )

    def _decode_json(self, response: Any, *, operation: str) -> Any:
        try:
            payload = response.json()
        except Exception as exc:  # noqa: BLE001 - HTML error page / truncated body
            snippet = self._redact(getattr(response, "text", "") or "")[:300]
            hint = "服务端返回的不是 JSON（可能是网关或代理错误页）"
            raise ApiError(
                f"{self.label} API 响应格式异常（HTTP {response.status_code}）：{hint}。{snippet}",
                kind="bad_response",
                status=int(response.status_code),
                retryable=True,
                provider=self.provider,
                protocol=self.protocol,
            ) from exc
        if isinstance(payload, dict) and payload.get("error") is not None:
            raise self._make_error(
                int(response.status_code),
                payload,
                "",
                operation=operation,
                headers=getattr(response, "headers", None),
            )
        return payload

    def _request(
        self,
        method: str,
        url: str,
        body: dict[str, Any] | None = None,
        *,
        operation: str = "chat",
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> Any:
        httpx = self._httpx
        try:
            limiter_slot = (
                self._limiter.acquire(self.stop_event)
                if self._limiter is not None
                else contextlib.nullcontext()
            )
            with limiter_slot:
                response = self._client.request(
                    method,
                    url,
                    json=body,
                    params=params,
                    headers=self._headers() if headers is None else headers,
                )
        except PipelineCancelled:
            raise
        except ConcurrencyLimitError as exc:
            raise ApiError(
                f"总并发协调器不可用：{self._redact(exc)}",
                kind="concurrency",
                retryable=True,
                provider=self.provider,
                protocol=self.protocol,
            ) from exc
        except httpx.TimeoutException as exc:
            raise ApiError(
                f"{self.label} API 请求超时（{self.timeout_seconds} 秒）："
                f"{self._redact(exc)}。请检查网络/代理，或增大超时时间。",
                kind="timeout",
                retryable=True,
                provider=self.provider,
                protocol=self.protocol,
            ) from exc
        except httpx.HTTPError as exc:
            raise ApiError(
                f"{self.label} API 网络请求失败：无法连接 {self._safe_url(url)}。"
                f"请检查 API 地址、网络或代理设置（详情：{self._redact(exc)}）。",
                kind="network",
                retryable=True,
                provider=self.provider,
                protocol=self.protocol,
            ) from exc
        if response.status_code >= 400:
            raise self._error_from_response(response, operation=operation)
        return response

    # ------------------------------------------------------------ request bodies

    def _request_spec(
        self,
        system_prompt: str,
        user_prompt: str,
        *,
        max_output_tokens: int | None = None,
        history: list[dict[str, str]] | None = None,
        reasoning_mode: str | None = None,
        reasoning_budget_tokens: int | None = None,
    ) -> tuple[str, dict[str, Any]]:
        max_tokens = (
            self.max_output_tokens if max_output_tokens is None else int(max_output_tokens)
        )
        selected_reasoning = (
            self.reasoning_mode
            if reasoning_mode is None
            else normalize_reasoning_mode(reasoning_mode)
        )
        selected_budget = (
            self.reasoning_budget_tokens
            if reasoning_budget_tokens is None
            else normalize_reasoning_budget_tokens(reasoning_budget_tokens)
        )
        try:
            reasoning = build_reasoning_decision(
                provider=self.provider,
                protocol=self.protocol,
                model=self.model_name,
                mode=selected_reasoning,
                budget_tokens=selected_budget,
                max_output_tokens=max_tokens,
            )
        except ReasoningConfigError as exc:
            raise ApiError(
                f"{self.label} 的思考模式设置不可用：{exc}",
                kind="bad_request",
                provider=self.provider,
                protocol=self.protocol,
            ) from exc
        turns: list[dict[str, str]] = []
        for turn in history or []:
            role = turn.get("role")
            content = turn.get("content")
            if role in {"user", "assistant"} and isinstance(content, str) and content:
                turns.append({"role": role, "content": content})
        if self.protocol == PROTOCOL_OPENAI_CHAT:
            body: dict[str, Any] = {
                "model": self.model_name,
                "messages": [
                    {"role": "system", "content": system_prompt},
                    *turns,
                    {"role": "user", "content": user_prompt},
                ],
                "temperature": self.temperature,
                "max_tokens": max_tokens,
                "stream": False,
            }
            if reasoning.omit_temperature:
                body.pop("temperature", None)
            body.update(reasoning.fields)
            return (
                _openai_chat_url(self.base_url),
                body,
            )
        if self.protocol == PROTOCOL_OPENAI_RESPONSES:
            response_input: list[dict[str, Any]] = []
            for turn in turns:
                part_type = "output_text" if turn["role"] == "assistant" else "input_text"
                response_input.append(
                    {
                        "role": turn["role"],
                        "content": [{"type": part_type, "text": turn["content"]}],
                    }
                )
            response_input.append(
                {
                    "role": "user",
                    "content": [{"type": "input_text", "text": user_prompt}],
                }
            )
            body = {
                "model": self.model_name,
                "instructions": system_prompt,
                "input": response_input,
                "temperature": self.temperature,
                "max_output_tokens": max_tokens,
                "stream": False,
            }
            if reasoning.omit_temperature:
                body.pop("temperature", None)
            body.update(reasoning.fields)
            return _openai_responses_url(self.base_url), body
        if self.protocol == PROTOCOL_ANTHROPIC_MESSAGES:
            temperature = self.temperature
            if self.provider == "anthropic":
                # The official Anthropic API caps temperature at 1.0; DeepSeek's
                # Anthropic-compatible endpoint accepts 0..2 like its other APIs.
                temperature = min(1.0, max(0.0, temperature))
            body = {
                "model": self.model_name,
                "system": system_prompt,
                "messages": [
                    *turns,
                    {"role": "user", "content": user_prompt},
                ],
                "temperature": temperature,
                "max_tokens": max_tokens,
                "stream": False,
            }
            if reasoning.omit_temperature:
                body.pop("temperature", None)
            body.update(reasoning.fields)
            return _anthropic_messages_url(self.base_url), body
        if self.protocol == PROTOCOL_GOOGLE_GEMINI:
            generation_config: dict[str, Any] = {
                "temperature": self.temperature,
                "maxOutputTokens": max_tokens,
                "candidateCount": 1,
            }
            generation_config.update(reasoning.generation_config)
            if reasoning.omit_temperature:
                generation_config.pop("temperature", None)
            return (
                _gemini_generate_url(self.base_url, self.model_name),
                {
                    "systemInstruction": {"parts": [{"text": system_prompt}]},
                    "contents": [
                        *[
                            {
                                "role": "model" if turn["role"] == "assistant" else "user",
                                "parts": [{"text": turn["content"]}],
                            }
                            for turn in turns
                        ],
                        {"role": "user", "parts": [{"text": user_prompt}]}
                    ],
                    "generationConfig": generation_config,
                },
            )
        raise ApiError(
            f"不支持的 API 协议：{self.protocol}",
            kind="bad_request",
            provider=self.provider,
            protocol=self.protocol,
        )

    # ------------------------------------------------------------ response parsing

    def _extract_text_and_meta(self, payload: Any) -> tuple[str, str | None, dict[str, int]]:
        if not isinstance(payload, dict):
            raise _BadResponse("响应不是 JSON 对象")
        if self.protocol == PROTOCOL_OPENAI_CHAT:
            choices = payload.get("choices")
            if not isinstance(choices, list):
                raise _BadResponse("响应缺少 choices")
            if not choices:
                return "", None, _usage_openai_chat(payload)
            choice = choices[0]
            if not isinstance(choice, dict):
                raise _BadResponse("choices[0] 不是对象")
            message = choice.get("message")
            content = message.get("content") if isinstance(message, dict) else None
            text = _flatten_content(content)
            usage = _usage_openai_chat(payload)
            return text, choice.get("finish_reason"), usage
        if self.protocol == PROTOCOL_OPENAI_RESPONSES:
            output = payload.get("output")
            if not isinstance(output, list):
                raise _BadResponse("响应缺少 output")
            texts: list[str] = []
            for item in output:
                if not isinstance(item, dict):
                    continue
                if item.get("type") not in (None, "message"):
                    continue
                content = item.get("content")
                if isinstance(content, list):
                    for part in content:
                        if (
                            isinstance(part, dict)
                            and part.get("type") in (None, "output_text", "text")
                            and isinstance(part.get("text"), str)
                        ):
                            texts.append(part["text"])
                elif isinstance(content, str):
                    texts.append(content)
            status = payload.get("status")
            details = payload.get("incomplete_details")
            finish: str | None = status if isinstance(status, str) else None
            if (
                status == "incomplete"
                and isinstance(details, dict)
                and details.get("reason") == "max_output_tokens"
            ):
                finish = "length"
            return "".join(texts), finish, _usage_responses(payload)
        if self.protocol == PROTOCOL_ANTHROPIC_MESSAGES:
            content = payload.get("content")
            if not isinstance(content, list):
                raise _BadResponse("响应缺少 content")
            texts = []
            for block in content:
                if (
                    isinstance(block, dict)
                    and block.get("type") in (None, "text")
                    and isinstance(block.get("text"), str)
                ):
                    texts.append(block["text"])
            stop_reason = payload.get("stop_reason")
            finish = "length" if stop_reason == "max_tokens" else stop_reason
            return "".join(texts), finish, _usage_anthropic(payload)
        if self.protocol == PROTOCOL_GOOGLE_GEMINI:
            candidates = payload.get("candidates")
            if not isinstance(candidates, list):
                feedback = payload.get("promptFeedback")
                if isinstance(feedback, dict) and feedback.get("blockReason"):
                    raise _BadResponse(
                        f"Gemini 因安全策略未返回候选结果：{feedback.get('blockReason')}"
                    )
                raise _BadResponse("响应缺少 candidates")
            if not candidates:
                raise _BadResponse("Gemini 返回了空的 candidates")
            candidate = candidates[0]
            if not isinstance(candidate, dict):
                raise _BadResponse("candidates[0] 不是对象")
            content = candidate.get("content")
            parts = content.get("parts") if isinstance(content, dict) else None
            texts = []
            if isinstance(parts, list):
                for part in parts:
                    if (
                        isinstance(part, dict)
                        and not part.get("thought")
                        and isinstance(part.get("text"), str)
                    ):
                        texts.append(part["text"])
            reason = candidate.get("finishReason")
            finish = "length" if reason == "MAX_TOKENS" else reason
            return "".join(texts), finish, _usage_gemini(payload)
        raise ApiError(
            f"不支持的 API 协议：{self.protocol}",
            kind="bad_request",
            provider=self.provider,
            protocol=self.protocol,
        )

    def _validate_probe_payload(self, payload: Any) -> None:
        if not isinstance(payload, dict):
            raise _BadResponse("响应不是 JSON 对象")
        if self.protocol == PROTOCOL_OPENAI_CHAT:
            if not isinstance(payload.get("choices"), list):
                raise _BadResponse("响应缺少 choices")
        elif self.protocol == PROTOCOL_OPENAI_RESPONSES:
            if not isinstance(payload.get("output"), list):
                raise _BadResponse("响应缺少 output")
        elif self.protocol == PROTOCOL_ANTHROPIC_MESSAGES:
            if not isinstance(payload.get("content"), list):
                raise _BadResponse("响应缺少 content")
        elif self.protocol == PROTOCOL_GOOGLE_GEMINI:
            feedback = payload.get("promptFeedback")
            if not isinstance(payload.get("candidates"), list) and not (
                isinstance(feedback, dict) and feedback.get("blockReason")
            ):
                raise _BadResponse("响应缺少 candidates")

    def _record_usage(self, updates: dict[str, int]) -> None:
        with self._state_lock:
            for key, value in updates.items():
                if isinstance(value, int):
                    self.usage[key] = int(self.usage.get(key, 0)) + value

    # ------------------------------------------------------------ public: complete

    def complete(
        self,
        system_prompt: str,
        user_prompt: str,
        history: list[dict[str, str]] | None = None,
    ) -> str:
        if not self.model_name:
            raise ApiError(
                f"{self.label} 未配置模型名，请在「配置」页填写模型。",
                kind="bad_request",
                provider=self.provider,
                protocol=self.protocol,
            )
        last_error: ApiError | None = None
        for attempt in range(self.retries + 1):
            self._raise_if_cancelled()
            try:
                url, body = self._request_spec(
                    system_prompt, user_prompt, history=history
                )
                response = self._request("POST", url, body, operation="chat")
                payload = self._decode_json(response, operation="chat")
                text, finish_reason, usage = self._extract_text_and_meta(payload)
                # Output-limit truncation and empty replies were still billed:
                # record their usage before raising/retrying.
                self._record_usage(usage)
                if finish_reason == "length":
                    raise ResponseTruncated(
                        f"{self.label} 输出被 max_tokens / 最大输出限制截断"
                    )
                if not text.strip():
                    raise _EmptyResponse("API 返回了空译文")
                with self._state_lock:
                    self.calls += 1
                return text
            except ResponseTruncated:
                raise
            except _EmptyResponse as exc:
                last_error = ApiError(
                    f"{self.label} API 返回了空响应或空译文：{self._redact(exc)}",
                    kind="empty_response",
                    retryable=True,
                    provider=self.provider,
                    protocol=self.protocol,
                )
            except _BadResponse as exc:
                last_error = ApiError(
                    f"{self.label} API 响应格式异常：{self._redact(exc)}",
                    kind="bad_response",
                    retryable=True,
                    provider=self.provider,
                    protocol=self.protocol,
                )
            except ApiError as exc:
                if not exc.retryable:
                    raise
                last_error = exc
            assert last_error is not None
            if attempt < self.retries:
                delay = retry_delay_seconds(
                    last_error,
                    attempt,
                    max_wait_seconds=self.max_retry_wait_seconds,
                )
                with self._state_lock:
                    self.retry_delays.append(delay)
                self._log(
                    f"{self.label} API 请求失败（第 {attempt + 1}/{self.retries + 1} 次，"
                    f"{last_error.kind}）；{delay:.2f} 秒后重试。详情：{last_error}"
                )
                self._wait(delay)
        assert last_error is not None
        raise ApiError(
            f"{last_error}（已重试 {self.retries} 次）",
            kind=last_error.kind,
            status=last_error.status,
            retryable=last_error.retryable,
            provider=self.provider,
            protocol=self.protocol,
            headers=last_error.headers,
        ) from last_error

    # ------------------------------------------------------- public: web tools

    def _post_tool_json(
        self, url: str, body: dict[str, Any], *, operation: str
    ) -> dict[str, Any]:
        """POST a DeepSeek Search/Fetch request with the bounded retry policy."""

        last_error: ApiError | None = None
        for attempt in range(self.retries + 1):
            self._raise_if_cancelled()
            try:
                response = self._request("POST", url, body, operation=operation)
                payload = self._decode_json(response, operation=operation)
                if not isinstance(payload, dict):
                    raise _BadResponse("响应不是 JSON 对象")
                return payload
            except _BadResponse as exc:
                last_error = ApiError(
                    f"{self.label} API 响应格式异常：{self._redact(exc)}",
                    kind="bad_response",
                    retryable=True,
                    provider=self.provider,
                    protocol=self.protocol,
                )
            except ApiError as exc:
                if not exc.retryable:
                    raise
                last_error = exc
            assert last_error is not None
            if attempt < self.retries:
                delay = retry_delay_seconds(
                    last_error,
                    attempt,
                    max_wait_seconds=self.max_retry_wait_seconds,
                )
                with self._state_lock:
                    self.retry_delays.append(delay)
                self._log(
                    f"{self.label} API 请求失败（第 {attempt + 1}/{self.retries + 1} 次，"
                    f"{last_error.kind}）；{delay:.2f} 秒后重试。详情：{last_error}"
                )
                self._wait(delay)
        assert last_error is not None
        raise ApiError(
            f"{last_error}（已重试 {self.retries} 次）",
            kind=last_error.kind,
            status=last_error.status,
            retryable=last_error.retryable,
            provider=self.provider,
            protocol=self.protocol,
            headers=last_error.headers,
        ) from last_error

    def search_web(
        self,
        query: str,
        *,
        count: int = 5,
        need_content: bool = False,
    ) -> list[dict[str, Any]]:
        """Call ``POST /v1/tools/search`` (DeepSeek standalone Search API)."""

        text = str(query or "").strip()
        if not text or len(text) > 10000:
            raise ApiError(
                "DeepSeek 搜索词必须是 1–10000 个字符的非空文本。",
                kind="bad_request",
                provider=self.provider,
                protocol=self.protocol,
            )
        if isinstance(count, bool) or not isinstance(count, int) or not 1 <= count <= 50:
            raise ApiError(
                "DeepSeek 搜索条数 count 必须是 1–50 的整数。",
                kind="bad_request",
                provider=self.provider,
                protocol=self.protocol,
            )
        payload = self._post_tool_json(
            _tools_url(self.base_url, "search"),
            {"query": text, "count": count, "need_content": bool(need_content)},
            operation="search",
        )
        results = payload.get("results")
        if not isinstance(results, list):
            raise ApiError(
                f"{self.label} 搜索响应缺少 results 数组。",
                kind="bad_response",
                provider=self.provider,
                protocol=self.protocol,
            )
        with self._state_lock:
            self.search_calls += 1
            self.calls += 1
        return [item for item in results if isinstance(item, dict)]

    def fetch_url(self, url: str) -> dict[str, str]:
        """Call ``POST /v1/tools/fetch`` and return ``{title, content}``."""

        text = str(url or "").strip()
        if not text or len(text) > 8192:
            raise ApiError(
                "DeepSeek 网页抓取的 URL 必须非空且不超过 8192 个字符。",
                kind="bad_request",
                provider=self.provider,
                protocol=self.protocol,
            )
        payload = self._post_tool_json(
            _tools_url(self.base_url, "fetch"),
            {"url": text},
            operation="fetch",
        )
        content = payload.get("content")
        title = payload.get("title", "")
        if not isinstance(content, str) or not isinstance(title, str):
            raise ApiError(
                f"{self.label} 网页抓取响应缺少 title/content 字符串。",
                kind="bad_response",
                provider=self.provider,
                protocol=self.protocol,
            )
        with self._state_lock:
            self.fetch_calls += 1
            self.calls += 1
        return {"title": title, "content": content}

    # ------------------------------------------------------------ public: probe

    def probe(self) -> dict[str, Any]:
        """Send a tiny real generation request to validate URL/key/model."""

        if not self.model_name:
            raise ApiError(
                f"{self.label} 未配置模型名，请在「配置」页填写模型。",
                kind="bad_request",
                provider=self.provider,
                protocol=self.protocol,
            )
        self._raise_if_cancelled()
        started = time.perf_counter()
        url, body = self._request_spec(
            "You are a connectivity probe. Reply with OK.",
            "Connectivity check. Reply with OK.",
            max_output_tokens=min(PROBE_MAX_TOKENS, max(1, self.max_output_tokens)),
            # A connectivity probe must stay tiny and must not inherit a large
            # reasoning budget; it checks URL/key/protocol/model only.
            reasoning_mode="auto",
            reasoning_budget_tokens=0,
        )
        response = self._request("POST", url, body, operation="probe")
        payload = self._decode_json(response, operation="probe")
        try:
            self._validate_probe_payload(payload)
        except _BadResponse as exc:
            raise ApiError(
                f"{self.label} API 响应格式异常：{self._redact(exc)}",
                kind="bad_response",
                status=int(response.status_code),
                retryable=False,
                provider=self.provider,
                protocol=self.protocol,
            ) from exc
        latency_ms = max(0, int(round((time.perf_counter() - started) * 1000)))
        return {
            "connected": True,
            "provider": self.provider,
            "protocol": self.protocol,
            "model": self.model_name,
            "base_url": self.base_url,
            "latency_ms": latency_ms,
        }

    # ------------------------------------------------------------ public: models

    @staticmethod
    def _model_entry(
        model_id: object,
        *,
        name: object = "",
        owned_by: object = "",
        context_window: object = None,
        max_output_tokens: object = None,
        reasoning_levels: object = None,
        default_reasoning_level: object = None,
    ) -> dict[str, Any] | None:
        clean_id = str(model_id or "").strip()
        if not clean_id:
            return None
        return {
            "id": clean_id,
            "name": str(name or clean_id),
            "owned_by": str(owned_by or ""),
            "context_window": _to_int(context_window),
            "max_output_tokens": _to_int(max_output_tokens),
            "reasoning_levels": [
                str(level).strip()
                for level in (reasoning_levels or [])
                if str(level).strip()
            ]
            if isinstance(reasoning_levels, list)
            else [],
            "default_reasoning_level": str(default_reasoning_level or ""),
        }

    def _extract_models(self, payload: Any) -> list[dict[str, Any]]:
        entries: list[dict[str, Any] | None] = []
        if self.protocol in (PROTOCOL_OPENAI_CHAT, PROTOCOL_OPENAI_RESPONSES):
            raw = payload.get("data") if isinstance(payload, dict) else payload
            if not isinstance(raw, list):
                raise _BadResponse("模型列表缺少 data 数组")
            for item in raw:
                if isinstance(item, str):
                    entries.append(self._model_entry(item))
                elif isinstance(item, dict):
                    effort = item.get("effort")
                    effort_info = effort if isinstance(effort, dict) else {}
                    entries.append(
                        self._model_entry(
                            item.get("id") or item.get("name"),
                            name=item.get("display_name") or item.get("name") or item.get("id"),
                            owned_by=item.get("owned_by") or item.get("owned_by_name"),
                            context_window=item.get("context_window")
                            or item.get("context_length")
                            or item.get("max_context_length"),
                            max_output_tokens=item.get("max_output_tokens")
                            or item.get("max_completion_tokens"),
                            reasoning_levels=effort_info.get("supported_levels")
                            or item.get("reasoning_levels"),
                            default_reasoning_level=effort_info.get("default_level")
                            or item.get("default_reasoning_level"),
                        )
                    )
        elif self.protocol == PROTOCOL_ANTHROPIC_MESSAGES:
            raw = payload.get("data") if isinstance(payload, dict) else None
            if not isinstance(raw, list):
                raise _BadResponse("模型列表缺少 data 数组")
            for item in raw:
                if not isinstance(item, dict):
                    continue
                effort = item.get("effort")
                effort_info = effort if isinstance(effort, dict) else {}
                entries.append(
                    self._model_entry(
                        item.get("id"),
                        name=item.get("display_name") or item.get("name") or item.get("id"),
                        owned_by=item.get("owned_by") or "anthropic",
                        context_window=item.get("context_window") or item.get("context_length"),
                        max_output_tokens=item.get("max_output_tokens"),
                        reasoning_levels=effort_info.get("supported_levels"),
                        default_reasoning_level=effort_info.get("default_level"),
                    )
                )
        elif self.protocol == PROTOCOL_GOOGLE_GEMINI:
            raw = payload.get("models") if isinstance(payload, dict) else None
            if not isinstance(raw, list):
                raise _BadResponse("模型列表缺少 models 数组")
            for item in raw:
                if not isinstance(item, dict):
                    continue
                methods = item.get("supportedGenerationMethods")
                if isinstance(methods, list) and methods and "generateContent" not in methods:
                    continue
                name = str(item.get("name") or "")
                if name.startswith("models/"):
                    name = name[len("models/") :]
                effort = item.get("effort")
                effort_info = effort if isinstance(effort, dict) else {}
                entries.append(
                    self._model_entry(
                        name,
                        name=item.get("displayName") or name,
                        owned_by="google",
                        context_window=item.get("inputTokenLimit"),
                        max_output_tokens=item.get("outputTokenLimit"),
                        reasoning_levels=effort_info.get("supported_levels"),
                        default_reasoning_level=effort_info.get("default_level"),
                    )
                )
        else:
            raise _BadResponse(f"不支持的 API 协议：{self.protocol}")
        unique: dict[str, dict[str, Any]] = {}
        for entry in entries:
            if entry and entry["id"] not in unique:
                unique[entry["id"]] = entry
        return sorted(unique.values(), key=lambda entry: entry["id"].casefold())

    def list_models(self) -> list[dict[str, Any]]:
        if self.protocol in (PROTOCOL_OPENAI_CHAT, PROTOCOL_OPENAI_RESPONSES):
            url = _openai_models_url(self.base_url)
            params = None
        elif self.protocol == PROTOCOL_ANTHROPIC_MESSAGES:
            url = _anthropic_models_url(self.base_url)
            params = {"limit": 1000}
        elif self.protocol == PROTOCOL_GOOGLE_GEMINI:
            url = _gemini_models_url(self.base_url)
            params = {"pageSize": 1000}
        else:
            raise ApiError(
                f"不支持的 API 协议：{self.protocol}",
                kind="bad_request",
                provider=self.provider,
                protocol=self.protocol,
            )
        headers: dict[str, str] | None = None
        if self.provider == "deepseek":
            # DeepSeek documents only the root GET /models endpoint (Bearer),
            # including when generation uses its Anthropic-compatible path.
            root = self.base_url.rstrip("/")
            if root.endswith("/anthropic"):
                root = root[: -len("/anthropic")]
            url = _openai_models_url(root)
            params = None
            headers = self._headers().copy()
            headers.pop("x-api-key", None)
            headers.pop("x-goog-api-key", None)
            if self.api_key:
                headers["Authorization"] = f"Bearer {self.api_key}"
        self._raise_if_cancelled()
        collected: dict[str, dict[str, Any]] = {}
        for _page in range(10):
            response = self._request(
                "GET",
                url,
                None,
                operation="models",
                params=params,
                headers=headers,
            )
            payload = self._decode_json(response, operation="models")
            try:
                page_items = self._extract_models(payload)
            except _BadResponse as exc:
                raise ApiError(
                    f"{self.label} API 模型列表响应格式异常：{self._redact(exc)}",
                    kind="bad_response",
                    status=int(response.status_code),
                    retryable=False,
                    provider=self.provider,
                    protocol=self.protocol,
                ) from exc
            for item in page_items:
                collected.setdefault(item["id"], item)
            next_params: dict[str, Any] | None = None
            if (
                self.protocol == PROTOCOL_ANTHROPIC_MESSAGES
                and isinstance(payload, dict)
                and payload.get("has_more")
                and payload.get("last_id")
            ):
                next_params = dict(params or {})
                next_params["after_id"] = str(payload["last_id"])
            elif (
                self.protocol == PROTOCOL_GOOGLE_GEMINI
                and isinstance(payload, dict)
                and payload.get("nextPageToken")
            ):
                next_params = dict(params or {})
                next_params["pageToken"] = str(payload["nextPageToken"])
            if not next_params or next_params == params:
                break
            params = next_params
        return sorted(collected.values(), key=lambda item: item["id"].casefold())

    def close(self) -> None:
        try:
            self._client.close()
        except Exception:  # noqa: BLE001 - best-effort cleanup
            pass

    def __enter__(self) -> "ApiClient":
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()


# ---------------------------------------------------------------- convenience


def _probe_timeout(config: AppConfig, timeout_seconds: int | float | None) -> int:
    if timeout_seconds is not None:
        return max(1, int(timeout_seconds))
    return max(
        1,
        min(int(config.api.timeout_seconds or DEFAULT_PROBE_TIMEOUT_SECONDS), DEFAULT_PROBE_TIMEOUT_SECONDS),
    )


def _missing_key_error(config: AppConfig) -> ApiError:
    spec = get_provider(config.api.provider)
    env_hint = (
        "或设置环境变量 " + " / ".join(spec.env_vars) if spec.env_vars else ""
    )
    return ApiError(
        f"未配置 {spec.label} API Key：请在「配置」页填写并保存，{env_hint}。",
        kind="auth",
        provider=config.api.provider,
        protocol=config.api.protocol,
    )


def _make_probe_client(
    config: AppConfig,
    api_key: str,
    *,
    timeout_seconds: int | float | None,
) -> ApiClient:
    api = config.api
    return ApiClient(
        api_key,
        base_url=api.base_url,
        model=api.model,
        temperature=api.temperature,
        max_output_tokens=api.max_output_tokens,
        timeout_seconds=_probe_timeout(config, timeout_seconds),
        retries=0,
        protocol=api.protocol,
        provider=api.provider,
        max_retry_wait_seconds=0,
    )


def _key_for_probe(config: AppConfig, api_key: str | None) -> str:
    key = resolve_api_key(config) if api_key is None else str(api_key).strip()
    if not key and provider_requires_api_key(config.api.provider):
        raise _missing_key_error(config)
    return key


def test_api_connection(
    config: AppConfig,
    api_key: str | None = None,
    *,
    timeout_seconds: int | float | None = None,
) -> dict[str, Any]:
    """Validate API URL/protocol/key/model without touching config or caches."""

    key = _key_for_probe(config, api_key)
    client = _make_probe_client(config, key, timeout_seconds=timeout_seconds)
    try:
        return client.probe()
    finally:
        client.close()


def list_api_models(
    config: AppConfig,
    api_key: str | None = None,
    *,
    timeout_seconds: int | float | None = None,
) -> dict[str, Any]:
    """Fetch the provider's model list without touching config or caches."""

    key = _key_for_probe(config, api_key)
    client = _make_probe_client(config, key, timeout_seconds=timeout_seconds)
    try:
        models = client.list_models()
    finally:
        client.close()
    return {
        "provider": config.api.provider,
        "protocol": config.api.protocol,
        "base_url": config.api.base_url,
        "models": models,
    }
