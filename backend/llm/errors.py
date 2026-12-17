from __future__ import annotations

from enum import Enum


class LLMErrorCategory(str, Enum):
    TIMEOUT = "timeout"
    CONNECTION = "connection"
    RATE_LIMIT = "rate_limit"
    SERVER_TRANSIENT = "server_transient"
    PARAMETER_INCOMPATIBLE = "parameter_incompatible"
    AUTHENTICATION = "authentication"
    INVALID_REQUEST = "invalid_request"
    NOT_SENT = "not_sent"
    UNKNOWN = "unknown"

    @property
    def retryable(self) -> bool:
        return self in _RETRYABLE_CATEGORIES


class LLMRequestDeferred(RuntimeError):
    """The caller stopped before the request completed."""


class AwaitingAgentReply(LLMRequestDeferred):
    """A durable model request has been queued for an external executor."""


_PARAMETER_MARKERS = (
    "max_tokens",
    "max_completion_tokens",
    "response_format",
    "json_object",
    "json_schema",
    "max_output_tokens",
    "text.format",
    "unsupported parameter",
    "unknown parameter",
    "unrecognized request argument",
    "extra_forbidden",
)
_RETRYABLE_CATEGORIES = frozenset(
    {
        LLMErrorCategory.TIMEOUT,
        LLMErrorCategory.CONNECTION,
        LLMErrorCategory.RATE_LIMIT,
        LLMErrorCategory.SERVER_TRANSIENT,
    }
)


def _status_code(error: BaseException) -> int | None:
    status_code = getattr(error, "status_code", None)
    if isinstance(status_code, int):
        return status_code
    response = getattr(error, "response", None)
    response_status = getattr(response, "status_code", None)
    return response_status if isinstance(response_status, int) else None


def classify_llm_error(error: BaseException, *, include_http_520: bool = False) -> LLMErrorCategory:
    import openai

    if isinstance(error, (openai.APITimeoutError, TimeoutError)):
        return LLMErrorCategory.TIMEOUT
    if isinstance(error, (openai.APIConnectionError, ConnectionError)):
        return LLMErrorCategory.CONNECTION
    if isinstance(error, openai.RateLimitError):
        return LLMErrorCategory.RATE_LIMIT
    if isinstance(error, openai.AuthenticationError):
        return LLMErrorCategory.AUTHENTICATION

    status_code = _status_code(error)
    if status_code == 429:
        return LLMErrorCategory.RATE_LIMIT
    if status_code in {500, 502, 503, 504, 529} or (status_code == 520 and include_http_520):
        return LLMErrorCategory.SERVER_TRANSIENT
    if status_code in {401, 403}:
        return LLMErrorCategory.AUTHENTICATION

    message = str(error).lower()
    if any(marker in message for marker in _PARAMETER_MARKERS):
        return LLMErrorCategory.PARAMETER_INCOMPATIBLE
    if status_code is not None and 400 <= status_code < 500:
        return LLMErrorCategory.INVALID_REQUEST
    return LLMErrorCategory.UNKNOWN


def is_retryable_error(error: BaseException) -> bool:
    return classify_llm_error(error).retryable


def classify_transport_error(error: BaseException) -> LLMErrorCategory | None:
    """Classify model-transport failures; return ``None`` for local errors."""
    import openai

    if not isinstance(error, (openai.APIError, TimeoutError, ConnectionError)):
        if _status_code(error) is None:
            return None
    category = classify_llm_error(error)
    return None if category is LLMErrorCategory.UNKNOWN else category
