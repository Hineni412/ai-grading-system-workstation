from __future__ import annotations

import hashlib
import os
from collections.abc import Callable, Mapping
from urllib.parse import urlparse

import backend.llm.usage_logger as usage_logger
from backend.local_http import LOOPBACK_HOSTS, is_loopback_url

from .diagnostics import JsonlDiagnosticJournal
from .external_assistant import ASSISTANT_BASE_URL, AssistantEndpoint, is_assistant_url
from .gateway import LLMGateway
from .policy import LLMRequestKind
from .trace import (
    JsonlCallTraceSink,
    safe_endpoint_host,
    trace_log_path,
)
from .usage import JsonlUsageSink

_GATEWAY_CONFIG_SALT = "ai-grading-llm-gateway-config-v1"


def normalize_openai_base_url(base_url: str, profile: Mapping | None = None) -> str:
    value = str(base_url or "").strip().rstrip("/")
    if is_assistant_url(value):
        return ASSISTANT_BASE_URL
    if not value or (profile or {}).get("provider_id"):
        return value
    parsed = urlparse(value)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return value
    if parsed.path.strip("/"):
        return value
    return f"{value}/v1"


def gateway_config_key(api_key: str, base_url: str) -> str:
    material = "\0".join(
        (
            _GATEWAY_CONFIG_SALT,
            str(api_key or "").strip(),
            normalize_openai_base_url(base_url),
        )
    )
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


def create_openai_client(
    api_key: str,
    base_url: str,
    *,
    client_factory=None,
    profile: Mapping | None = None,
) -> object:
    normalized_base_url = normalize_openai_base_url(base_url, profile)
    effective_base_url = normalized_base_url or os.environ.get("OPENAI_BASE_URL", "")
    if is_assistant_url(effective_base_url):
        return AssistantEndpoint()
    if client_factory is None:
        from openai import OpenAI

        client_factory = OpenAI
    kwargs: dict[str, object] = {
        "api_key": str(api_key or "").strip(),
        "timeout": 120.0,
        "max_retries": 0,
    }
    if normalized_base_url:
        kwargs["base_url"] = normalized_base_url
    if is_loopback_url(effective_base_url):
        from openai import DefaultHttpxClient

        # Loopback goes directly to the service. Other hosts keep the client's proxy configuration.
        hosts = (f"[{host}]" if ":" in host else host for host in LOOPBACK_HOSTS)
        kwargs["http_client"] = DefaultHttpxClient(mounts={f"all://{host}": None for host in hosts})
    return client_factory(**kwargs)


def _default_usage_sink() -> JsonlUsageSink:
    return JsonlUsageSink(usage_logger.usage_log_path())


def _default_trace_sink() -> JsonlCallTraceSink:
    return JsonlCallTraceSink(trace_log_path())


def _default_diagnostic_sink() -> JsonlDiagnosticJournal:
    return JsonlDiagnosticJournal()


class LLMProtocolAdapter:
    def __init__(
        self,
        api_key: str,
        base_url: str,
        policy_profile: Mapping[str, object] | None = None,
        client: object | None = None,
        gateway_factory=LLMGateway,
        usage_sink_factory=_default_usage_sink,
        trace_sink_factory=_default_trace_sink,
        diagnostic_sink_factory=_default_diagnostic_sink,
        *,
        reasoning_effort: str | None = None,
    ) -> None:
        self.client = (
            client
            if client is not None
            else create_openai_client(api_key, base_url, profile=policy_profile)
        )
        self.gateway = gateway_factory(
            profile=dict(policy_profile or {}),
            config_key=gateway_config_key(api_key, base_url),
            usage_sink=usage_sink_factory(),
            trace_sink=trace_sink_factory(),
            diagnostic_sink=diagnostic_sink_factory(),
            endpoint_host=safe_endpoint_host(base_url),
            reasoning_effort=reasoning_effort,
        )

    def responses(
        self,
        *,
        request_kind: LLMRequestKind,
        model: str,
        kwargs: Mapping[str, object],
        request_id: object | None = None,
        operation_id: object | None = None,
        allow_retry: bool = True,
        retry_timeouts_twice: bool = False,
        retry_server_errors: bool = False,
        receive_raw: bool = False,
        timeout_override_seconds: float | None = None,
        _record_attempt: Callable[[int], Callable[[], None] | None] | None = None,
        should_stop: Callable[[], bool] | None = None,
    ) -> object:
        return self.gateway.responses(
            request_kind=request_kind,
            client=self.client,
            model=model,
            kwargs=dict(kwargs),
            request_id=request_id,
            operation_id=operation_id,
            allow_retry=allow_retry,
            **({"retry_timeouts_twice": True} if retry_timeouts_twice else {}),
            **({"retry_server_errors": True} if retry_server_errors else {}),
            receive_raw=receive_raw,
            timeout_override_seconds=timeout_override_seconds,
            **({"_record_attempt": _record_attempt} if _record_attempt is not None else {}),
            **({"should_stop": should_stop} if should_stop is not None else {}),
        )
