"""OpenAI-compatible JSON client with bounded repair and no external dependency."""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Mapping, Optional, Type

from .schemas import LLMGenerationResult


Transport = Callable[[str, Dict[str, Any], Dict[str, str], float], Dict[str, Any]]


@dataclass
class RequestBudget:
    limit: int = 7
    used: int = 0
    parent: Optional["RequestBudget"] = None

    def __post_init__(self):
        if type(self.limit) is not int or self.limit < 0 or not 0 <= self.used <= self.limit:
            raise ValueError("Invalid request budget")

    def take(self) -> bool:
        if self.used >= self.limit:
            return False
        if self.parent is not None and not self.parent.take():
            return False
        self.used += 1
        return True


@dataclass(frozen=True)
class LLMConfig:
    base_url: str
    api_key: str = field(repr=False)
    model: str
    temperature: float = 0.0
    max_tokens: int = 2048
    timeout_seconds: float = 60.0
    allow_json_repair: bool = True
    thinking: Optional[str] = None
    network_retries: int = 0
    retry_backoff_seconds: float = 0.5
    pricing_per_1m_prompt: Optional[float] = None
    pricing_per_1m_completion: Optional[float] = None

    def __post_init__(self) -> None:
        parsed = urllib.parse.urlsplit(self.base_url)
        if parsed.scheme not in {"https", "http"} or not parsed.hostname:
            raise ValueError("LLM_BASE_URL must be an HTTP(S) API URL")
        if parsed.username or parsed.password or parsed.query or parsed.fragment:
            raise ValueError("LLM_BASE_URL must not contain credentials, query parameters, or fragments")
        if parsed.scheme != "https" and parsed.hostname not in {"localhost", "127.0.0.1", "::1"}:
            raise ValueError("Remote API endpoints require HTTPS")
        if self.thinking not in {None, "enabled", "disabled"}:
            raise ValueError("LLM_THINKING must be enabled or disabled")
        if self.network_retries < 0:
            raise ValueError("network_retries must be >= 0")
        if self.retry_backoff_seconds < 0:
            raise ValueError("retry_backoff_seconds must be >= 0")

    def estimate_cost_usd(self, prompt_tokens: int, completion_tokens: int) -> Optional[float]:
        if self.pricing_per_1m_prompt is None and self.pricing_per_1m_completion is None:
            return None
        p_rate = self.pricing_per_1m_prompt or 0.0
        c_rate = self.pricing_per_1m_completion or 0.0
        return round((prompt_tokens * p_rate + completion_tokens * c_rate) / 1_000_000.0, 6)

    @classmethod
    def from_env(
        cls,
        environ: Optional[Mapping[str, str]] = None,
        **overrides: Any,
    ) -> "LLMConfig":
        if environ is None:
            from .environment import read_environment

            values = read_environment()
        else:
            values = environ
        model = values.get("LLM_MODEL", "").strip()
        if not model:
            raise ValueError("LLM_MODEL is required")
        options = {
            "base_url": values.get("LLM_BASE_URL", "http://127.0.0.1:8000/v1").strip().rstrip("/"),
            "api_key": values.get("LLM_API_KEY", "EMPTY").strip(),
            "model": model,
            "thinking": values.get("LLM_THINKING", "").strip() or None,
        }
        options.update(overrides)
        return cls(**options)


def _http_transport(
    url: str,
    payload: dict[str, Any],
    headers: dict[str, str],
    timeout_seconds: float,
) -> dict[str, Any]:
    request = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    hostname = urllib.parse.urlsplit(url).hostname
    try:
        if hostname in {"127.0.0.1", "localhost", "::1"}:
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            response_context = opener.open(request, timeout=timeout_seconds)
        else:
            response_context = urllib.request.urlopen(request, timeout=timeout_seconds)
    except urllib.error.HTTPError as error:
        # Keep structured provider diagnostics, never arbitrary HTML or headers.
        detail = ""
        try:
            body = json.loads(error.read(8192))
            api_error = body.get("error", {}) if isinstance(body, dict) else {}
            if isinstance(api_error, dict) and isinstance(api_error.get("message"), str):
                detail = ": " + api_error["message"][:500]
        except (ValueError, OSError):
            pass
        finally:
            error.close()
        raise urllib.error.URLError(f"API HTTP {error.code}{detail}") from None
    with response_context as response:
        decoded = json.loads(response.read().decode("utf-8"))
    if not isinstance(decoded, dict):
        raise ValueError("LLM API response must be an object")
    return decoded


def _strip_json_fence(content: str) -> str:
    stripped = content.strip()
    if stripped.startswith("```") and stripped.endswith("```"):
        lines = stripped.splitlines()
        if len(lines) >= 3:
            return "\n".join(lines[1:-1]).strip()
    return stripped


class LLMClient:
    def __init__(
        self,
        config: LLMConfig,
        transport: Optional[Transport] = None,
    ) -> None:
        self.config = config
        self.model = config.model
        self._transport = transport or _http_transport

    @classmethod
    def from_env(
        cls,
        *,
        environ: Optional[Mapping[str, str]] = None,
        transport: Optional[Transport] = None,
        **config_overrides: Any,
    ) -> "LLMClient":
        return cls(
            LLMConfig.from_env(environ=environ, **config_overrides),
            transport=transport,
        )

    def _request(self, messages: list[dict[str, str]]) -> dict[str, Any]:
        return self._chat_completion(messages, response_format={"type": "json_object"})

    def request_tools(self, messages: list[dict], tools: list[dict]) -> dict[str, Any]:
        """Request one native function-calling turn, including its tool call IDs."""
        return self._chat_completion(messages, tools=tools, tool_choice="auto")

    def estimate_cost_usd(self, prompt_tokens: int, completion_tokens: int) -> Optional[float]:
        return self.config.estimate_cost_usd(prompt_tokens, completion_tokens)

    @staticmethod
    def _is_transient_error(exc: Exception) -> bool:
        if isinstance(exc, (TimeoutError, ConnectionError)):
            return True
        if isinstance(exc, urllib.error.URLError):
            msg = str(exc)
            # Retry HTTP 429 / 5xx or socket-level URLError, never 400/401/403/404.
            if "API HTTP " in msg:
                return any(code in msg for code in ("HTTP 429", "HTTP 500", "HTTP 502", "HTTP 503", "HTTP 504"))
            return True
        return False

    def _chat_completion(self, messages: list[dict], **options: Any) -> dict[str, Any]:
        payload = {
            "model": self.config.model,
            "messages": messages,
            "temperature": self.config.temperature,
            "max_tokens": self.config.max_tokens,
            **options,
        }
        if self.config.thinking is not None:
            payload["thinking"] = {"type": self.config.thinking}
        headers = {"Content-Type": "application/json"}
        if self.config.api_key:
            headers["Authorization"] = f"Bearer {self.config.api_key}"

        url = self.config.base_url + "/chat/completions"
        retries = self.config.network_retries
        for attempt in range(retries + 1):
            try:
                return self._transport(url, payload, headers, self.config.timeout_seconds)
            except Exception as exc:
                if attempt < retries and self._is_transient_error(exc):
                    delay = self.config.retry_backoff_seconds * (2 ** attempt)
                    if delay > 0:
                        time.sleep(delay)
                    continue
                raise

    def generate_text(
        self,
        messages: list[dict[str, str]],
        *,
        request_budget: Optional[RequestBudget] = None,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
    ) -> LLMGenerationResult:
        """Public plain-text / CoT-first completion (no response_format forced)."""
        started = time.perf_counter()
        if request_budget is not None and not request_budget.take():
            return LLMGenerationResult(
                ok=False,
                error_type="MODEL_REQUEST_BUDGET_EXHAUSTED",
                error="Model request budget exhausted",
                attempts=0,
                latency_ms=(time.perf_counter() - started) * 1000,
            )
        options: dict[str, Any] = {}
        if temperature is not None:
            options["temperature"] = temperature
        if max_tokens is not None:
            options["max_tokens"] = max_tokens
        try:
            response = self._chat_completion(messages, **options)
            usage = response.get("usage") or {}
            pt = int(usage.get("prompt_tokens") or 0) if isinstance(usage, dict) else 0
            ct = int(usage.get("completion_tokens") or 0) if isinstance(usage, dict) else 0
            choices = response.get("choices")
            if not isinstance(choices, list) or not choices:
                raise ValueError("LLM API response has no choices")
            content = choices[0].get("message", {}).get("content")
            if not isinstance(content, str):
                raise ValueError("LLM API response has no text content")
            models = [response["model"]] if isinstance(response.get("model"), str) else []
            return LLMGenerationResult(
                ok=True,
                raw_text=content,
                prompt_tokens=pt,
                completion_tokens=ct,
                latency_ms=(time.perf_counter() - started) * 1000,
                attempts=1,
                response_models=models,
            )
        except (urllib.error.URLError, TimeoutError, OSError, ValueError, KeyError) as error:
            return LLMGenerationResult(
                ok=False,
                error_type="LLM_API_ERROR",
                error=(
                    str(error).replace(self.config.api_key, "[REDACTED]")
                    if self.config.api_key
                    else str(error)
                ),
                retryable=True,
                latency_ms=(time.perf_counter() - started) * 1000,
                attempts=1,
            )

    def generate_json(
        self,
        messages: list[dict[str, str]],
        response_type: Optional[Type[Any]] = None,
        *,
        request_budget: Optional[RequestBudget] = None,
        max_attempts: Optional[int] = None,
    ) -> LLMGenerationResult:
        started = time.perf_counter()
        active_messages = list(messages)
        configured_attempts = 2 if self.config.allow_json_repair else 1
        if max_attempts is not None and (type(max_attempts) is not int or max_attempts < 1):
            raise ValueError("max_attempts must be positive")
        max_attempts = min(configured_attempts, max_attempts or configured_attempts)
        last_content: Optional[str] = None
        prompt_tokens = 0
        completion_tokens = 0
        unreported = 0
        response_models = []
        exchanges = []

        for attempt in range(1, max_attempts + 1):
            if request_budget is not None and not request_budget.take():
                return LLMGenerationResult(
                    ok=False, error_type="MODEL_REQUEST_BUDGET_EXHAUSTED", error="Model request budget exhausted",
                    attempts=attempt - 1, prompt_tokens=prompt_tokens, completion_tokens=completion_tokens,
                    latency_ms=(time.perf_counter() - started) * 1000,
                    unreported_usage_requests=unreported, response_models=response_models, exchanges=exchanges,
                )
            # active_messages is replaced (never mutated) when a JSON repair is sent.
            exchange = {"attempt": attempt, "messages": active_messages, "raw_reply": None, "accepted": False}
            exchanges.append(exchange)
            unreported += 1
            try:
                response = self._request(active_messages)
                if isinstance(response.get("model"), str):
                    response_models.append(response["model"])
                usage = response.get("usage") or {}
                if isinstance(usage, dict) and "prompt_tokens" in usage and "completion_tokens" in usage:
                    prompt_tokens += int(usage["prompt_tokens"] or 0)
                    completion_tokens += int(usage["completion_tokens"] or 0)
                    unreported -= 1
                choices = response.get("choices")
                if not isinstance(choices, list) or not choices:
                    raise ValueError("LLM API response has no choices")
                message = choices[0].get("message", {})
                content = message.get("content")
                if not isinstance(content, str):
                    raise ValueError("LLM API response has no text content")
                last_content = content
                exchange["raw_reply"] = content
            except (urllib.error.URLError, TimeoutError, OSError, ValueError, KeyError) as error:
                return LLMGenerationResult(
                    ok=False,
                    error_type="LLM_API_ERROR",
                    error=(str(error).replace(self.config.api_key, "[REDACTED]")
                           if self.config.api_key else str(error)),
                    retryable=True,
                    prompt_tokens=prompt_tokens,
                    completion_tokens=completion_tokens,
                    latency_ms=(time.perf_counter() - started) * 1000,
                    attempts=attempt,
                    unreported_usage_requests=unreported, response_models=response_models, exchanges=exchanges,
                )

            try:
                parsed = json.loads(_strip_json_fence(last_content))
                if not isinstance(parsed, dict):
                    raise ValueError("model JSON response must be an object")
            except (json.JSONDecodeError, ValueError) as error:
                if attempt < max_attempts:
                    active_messages = active_messages + [
                        {"role": "assistant", "content": last_content},
                        {
                            "role": "user",
                            "content": "Return the same answer as one valid JSON object only.",
                        },
                    ]
                    continue
                return LLMGenerationResult(
                    ok=False,
                    raw_text=last_content,
                    error_type="JSON_PARSE_ERROR",
                    error=str(error),
                    retryable=False,
                    prompt_tokens=prompt_tokens,
                    completion_tokens=completion_tokens,
                    latency_ms=(time.perf_counter() - started) * 1000,
                    attempts=attempt,
                    unreported_usage_requests=unreported, response_models=response_models, exchanges=exchanges,
                )

            if response_type is not None:
                try:
                    parsed = response_type.from_dict(parsed).to_dict()
                except (AttributeError, TypeError, ValueError) as error:
                    return LLMGenerationResult(
                        ok=False,
                        raw_text=last_content,
                        error_type="JSON_SCHEMA_ERROR",
                        error=str(error),
                        retryable=False,
                        prompt_tokens=prompt_tokens,
                        completion_tokens=completion_tokens,
                        latency_ms=(time.perf_counter() - started) * 1000,
                        attempts=attempt,
                        unreported_usage_requests=unreported, response_models=response_models, exchanges=exchanges,
                    )
            exchange["accepted"] = True
            return LLMGenerationResult(
                ok=True,
                data=parsed,
                raw_text=last_content,
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                latency_ms=(time.perf_counter() - started) * 1000,
                attempts=attempt,
                unreported_usage_requests=unreported, response_models=response_models, exchanges=exchanges,
            )

        raise AssertionError("unreachable")
