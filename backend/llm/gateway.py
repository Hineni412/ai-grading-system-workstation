from __future__ import annotations

import logging
import math
import time
import uuid
from collections.abc import Callable, Mapping

from .diagnostics import JsonlDiagnosticJournal, response_text
from .errors import LLMErrorCategory, LLMRequestDeferred, classify_llm_error
from .execution import (
    execution_scope_key,
    execution_snapshot_from_profile,
    get_default_execution_governors,
)
from .external_assistant import AssistantTasks, assistant_task_root, is_assistant_url
from .structured_output import LLMResponseFormatError, parse_strict_json, response_contract_error, response_validator
from .pacing import LLMPacerRegistry
from .provider_catalog import profile_protocol, profile_provider
from .provider_wire import prepare_request, send_request
from .policy import (
    DEFAULT_MAX_OUTPUT_TOKENS,
    EXECUTION_SCOPE_PROFILE_FIELD,
    REQUEST_TIMEOUT_MAX,
    LLMPolicyError,
    LLMProtocol,
    LLMRequestKind,
    apply_reasoning_parameters,
    policy_from_profile,
)
from .trace import (
    LLMCallTraceEvent,
    NullCallTraceSink,
    actual_model_label,
    error_diagnostics,
    provider_request_id,
    request_diagnostics,
    safe_endpoint_host,
    safe_host_label,
    safe_trace_label,
    utc_timestamp,
)
from .usage import (
    LLMUsageEvent,
    NullUsageSink,
    response_content_bytes,
    response_diagnostics,
    usage_fields,
)

logger = logging.getLogger(__name__)
_DEFAULT_PACERS = LLMPacerRegistry()
_COMPATIBILITY_FALLBACKS = frozenset(
    {"max_completion_tokens", "response_format"}
)


def _warn_safely(message: str) -> None:
    try:
        logger.warning(message)
    except Exception:
        return


def _resolved_timeout_seconds(
    policy_timeout_seconds: float,
    timeout_override_seconds: float | None,
) -> float:
    if timeout_override_seconds is None:
        return float(policy_timeout_seconds)
    if isinstance(timeout_override_seconds, bool) or not isinstance(
        timeout_override_seconds,
        (int, float),
    ):
        raise LLMPolicyError(
            "timeout_override_seconds must be a finite number"
        )
    parsed = float(timeout_override_seconds)
    if not math.isfinite(parsed) or not 1.0 <= parsed <= REQUEST_TIMEOUT_MAX:
        raise LLMPolicyError(
            "timeout_override_seconds must be between "
            f"1.0 and {REQUEST_TIMEOUT_MAX}"
        )
    return parsed


class LLMGateway:
    def __init__(
        self,
        *,
        profile: Mapping[str, object] | None = None,
        config_key: str = "default",
        pacers: object | None = None,
        governors: object | None = None,
        usage_sink: object | None = None,
        trace_sink: object | None = None,
        diagnostic_sink: object | None = None,
        endpoint_host: str = "",
        reasoning_effort: str | None = None,
        clock: Callable[[], float] = time.monotonic,
        sleeper: Callable[[float], None] = time.sleep,
    ) -> None:
        self.profile = dict(profile or {})
        self.config_key = str(config_key)
        self.pacers = pacers if pacers is not None else _DEFAULT_PACERS
        self.governors = (
            governors
            if governors is not None
            else get_default_execution_governors()
        )
        self.execution_snapshot = execution_snapshot_from_profile(self.profile)
        explicit_scope = self.profile.get(EXECUTION_SCOPE_PROFILE_FIELD)
        self.governor_scope = str(
            explicit_scope
            or execution_scope_key(self.profile, fallback=self.config_key)
        )
        self.pacing_scope = str(explicit_scope or self.config_key)
        configure_governor = getattr(self.governors, "configure", None)
        if callable(configure_governor):
            configure_governor(
                self.governor_scope,
                self.execution_snapshot,
            )
        configure_pacer = getattr(self.pacers, "configure", None)
        if callable(configure_pacer):
            configured_rpm = min(
                policy_from_profile(kind, self.profile).requests_per_minute
                for kind in LLMRequestKind
            )
            configure_pacer(self.pacing_scope, configured_rpm)
        self.usage_sink = usage_sink if usage_sink is not None else NullUsageSink()
        self.trace_sink = (
            trace_sink if trace_sink is not None else NullCallTraceSink()
        )
        self.diagnostic_sink = (
            diagnostic_sink
            if diagnostic_sink is not None
            else JsonlDiagnosticJournal()
        )
        self.endpoint_host = safe_host_label(endpoint_host)
        self.reasoning_effort = reasoning_effort
        self.clock = clock
        self.sleeper = sleeper

    def responses(
        self,
        *,
        request_kind: LLMRequestKind,
        client: object,
        model: str,
        kwargs: Mapping[str, object],
        request_id: object | None = None,
        operation_id: object | None = None,
        allow_retry: bool = True,
        retry_timeouts_twice: bool = False,
        retry_server_errors: bool = False,
        receive_raw: bool = False,
        compatibility_fallback: str = "",
        timeout_override_seconds: float | None = None,
        _record_attempt: Callable[[int], Callable[[], None] | None] | None = None,
        should_stop: Callable[[], bool] | None = None,
    ) -> object:
        base_url = getattr(client, "base_url", "")
        external_assistant = is_assistant_url(base_url)
        host = safe_endpoint_host(base_url) or self.endpoint_host
        provider = profile_provider(self.profile, host)
        protocol = profile_protocol(self.profile, provider)
        if external_assistant:
            provider = "custom"
            protocol = LLMProtocol.CHAT if protocol == LLMProtocol.CHAT else LLMProtocol.RESPONSES
        kind = LLMRequestKind(request_kind)
        logical_request_id = str(
            uuid.uuid4() if request_id is None else request_id
        )
        logical_operation_id = str(
            logical_request_id if operation_id is None else operation_id
        )
        policy = policy_from_profile(kind, self.profile)
        retry_limit = 2 if retry_timeouts_twice else policy.max_retries if allow_retry else 0
        if external_assistant:
            retry_limit = 0
        fallback_candidate = str(compatibility_fallback or "")
        fallback = (
            fallback_candidate
            if fallback_candidate in _COMPATIBILITY_FALLBACKS
            else ""
        )
        initial_timeout_seconds = _resolved_timeout_seconds(
            policy.timeout_seconds,
            timeout_override_seconds,
        )
        prepared_kwargs = dict(kwargs)
        validate_output = response_validator(prepared_kwargs)
        prepared_kwargs["max_output_tokens"] = DEFAULT_MAX_OUTPUT_TOKENS
        apply_reasoning_parameters(
            prepared_kwargs, model=model, effort=self.reasoning_effort,
            host=host, provider_id=self.profile.get("provider_id"),
        )
        try:
            request_shape = request_diagnostics(prepared_kwargs)
        except Exception:
            _warn_safely("Failed to normalize LLM request trace metadata")
            request_shape = {
                "request_bytes_estimate": 0,
                "text_chars": 0,
                "image_count": 0,
                "image_bytes_estimate": 0,
            }

        path, payload = prepare_request(provider, protocol, model, prepared_kwargs)
        if external_assistant:
            payload.pop("extra_headers", None)
            payload.pop("extra_query", None)
            payload.update(payload.pop("extra_body", None) or {})
        # Durable transports yield before acquiring an execution permit. Only an
        # actual receipt goes through response validation and usage accounting.
        receipt = None
        if external_assistant and (exchange := getattr(client, "exchange", None)) is not None:
            if should_stop is not None and should_stop():
                raise LLMRequestDeferred("请求在交付前已停止")
            receipt = exchange("chat" if protocol == LLMProtocol.CHAT else "responses", payload)
            logical_request_id = receipt.id
        stop_options = {"should_stop": should_stop} if should_stop is not None else {}
        for retry_index in range(retry_limit + 1):
            request_timeout_seconds = (min(2 * initial_timeout_seconds, REQUEST_TIMEOUT_MAX)
                                       if retry_timeouts_twice and retry_index else initial_timeout_seconds)
            pacing_started = self.clock()
            self.pacers.acquire(
                self.pacing_scope,
                kind,
                policy.requests_per_minute,
                **stop_options,
            )
            execution_permit = self.governors.acquire(
                self.governor_scope,
                self.execution_snapshot,
                **stop_options,
            )
            attempt = retry_index + 1
            try:
                pacer_wait_ms = self._latency_ms(pacing_started)
                self._record_trace_started(
                    request_id=logical_request_id,
                    attempt=attempt,
                    request_kind=kind,
                    protocol=protocol,
                    model=model,
                    timeout_seconds=request_timeout_seconds,
                    retry_limit=retry_limit,
                    retry_index=retry_index,
                    pacer_wait_ms=pacer_wait_ms,
                    request_shape=request_shape,
                )
                self._record_diagnostic_request(
                    operation_id=logical_operation_id,
                    request_id=logical_request_id,
                    attempt=attempt,
                    request_kind=kind,
                    protocol=protocol,
                    model=model,
                    payload=payload,
                    retry_limit=retry_limit,
                    retry_index=retry_index,
                    timeout_seconds=request_timeout_seconds,
                )
                if should_stop is not None and should_stop():
                    raise LLMRequestDeferred("请求在发送前已停止")
                restore_attempt = _record_attempt(attempt) if _record_attempt is not None else None
                try:
                    started = self.clock()
                    if should_stop is not None and should_stop():
                        raise LLMRequestDeferred("请求在发送前已停止")
                except BaseException:
                    if restore_attempt is not None:
                        restore_attempt()
                    raise
            except BaseException as exc:
                execution_permit.complete()
                self._record_diagnostic_failure(
                    operation_id=logical_operation_id, request_id=logical_request_id,
                    attempt=attempt, request_kind=kind, protocol=protocol, model=model,
                    latency_ms=0, error=exc, category=LLMErrorCategory.NOT_SENT,
                    will_retry=False, retry_delay=0,
                )
                raise
            try:
                execution_permit.mark_sent()
                if receipt is not None:
                    response = receipt
                elif external_assistant:
                    tasks = AssistantTasks(assistant_task_root(), wait_seconds=request_timeout_seconds)
                    task_id = tasks.prepare("chat" if protocol == LLMProtocol.CHAT else "responses", payload, logical_request_id)
                    response = tasks.wait(task_id, should_stop=should_stop)
                else:
                    response = send_request(client, protocol, path, payload, request_timeout_seconds)
            except Exception as exc:
                try:
                    category = classify_llm_error(exc, include_http_520=retry_server_errors)
                except Exception:
                    category = LLMErrorCategory.UNKNOWN
                provider_delay = self._provider_retry_after_seconds(exc)
                execution_permit.complete(
                    error_category=category,
                    retry_after_seconds=provider_delay,
                )
                latency_ms = self._latency_ms(started)
                retryable = category.retryable
                if retry_timeouts_twice:
                    retryable = category == LLMErrorCategory.TIMEOUT or (
                        retry_server_errors and category == LLMErrorCategory.SERVER_TRANSIENT)
                should_retry = retry_index < retry_limit and retryable
                delays = (0.5, 1.5) if retry_timeouts_twice else policy.retry_delays
                retry_delay = (
                    max(provider_delay, delays[retry_index])
                    if should_retry
                    else 0.0
                )
                self._record_failure(
                    request_id=logical_request_id,
                    attempt=attempt,
                    request_kind=kind,
                    protocol=protocol,
                    model=model,
                    latency_ms=latency_ms,
                    category=category,
                    compatibility_fallback=fallback,
                )
                self._record_trace_failure(
                    request_id=logical_request_id,
                    attempt=attempt,
                    request_kind=kind,
                    protocol=protocol,
                    model=model,
                    timeout_seconds=request_timeout_seconds,
                    retry_limit=retry_limit,
                    retry_index=retry_index,
                    pacer_wait_ms=pacer_wait_ms,
                    request_shape=request_shape,
                    latency_ms=latency_ms,
                    error=exc,
                    category=category,
                    will_retry=should_retry,
                    retry_delay=retry_delay,
                )
                self._record_diagnostic_failure(
                    operation_id=logical_operation_id,
                    request_id=logical_request_id,
                    attempt=attempt,
                    request_kind=kind,
                    protocol=protocol,
                    model=model,
                    latency_ms=latency_ms,
                    error=exc,
                    category=category,
                    will_retry=should_retry,
                    retry_delay=retry_delay,
                )
                if not should_retry:
                    raise
                self.sleeper(retry_delay)
                continue
            except BaseException:
                execution_permit.complete(error_category=LLMErrorCategory.UNKNOWN)
                raise

            execution_permit.complete()
            latency_ms = self._latency_ms(started)
            self._record_success(
                request_id=logical_request_id,
                attempt=attempt,
                request_kind=kind,
                protocol=protocol,
                model=model,
                latency_ms=latency_ms,
                response=response,
                compatibility_fallback=fallback,
            )
            self._record_trace_success(
                request_id=logical_request_id,
                attempt=attempt,
                request_kind=kind,
                protocol=protocol,
                model=model,
                timeout_seconds=request_timeout_seconds,
                retry_limit=retry_limit,
                retry_index=retry_index,
                pacer_wait_ms=pacer_wait_ms,
                request_shape=request_shape,
                latency_ms=latency_ms,
                response=response,
            )
            # Keep the physical response and usage available to receipt writers even on rejection.
            try:
                parse_strict_json(response_text(response), validate_output)
                status = response.get("status") if isinstance(response, Mapping) else getattr(response, "status", None)
                finish = response_diagnostics(response)["finish_reason"]
                if status not in (None, "", "completed") or finish not in ("", "stop", "completed"):
                    raise LLMResponseFormatError("模型返回未完成。")
            except LLMResponseFormatError as exc:
                if isinstance(response, dict):
                    response["_strict_output_error"] = str(exc)
                else:
                    object.__setattr__(response, "_strict_output_error", str(exc))
            self._record_diagnostic_response(
                operation_id=logical_operation_id,
                request_id=logical_request_id,
                attempt=attempt,
                request_kind=kind,
                protocol=protocol,
                model=model,
                latency_ms=latency_ms,
                response=response,
            )
            if not receive_raw and (error := response_contract_error(response)):
                raise LLMResponseFormatError(error)
            return response

        raise RuntimeError("unreachable LLM gateway execution state")

    def _latency_ms(self, started: float) -> int:
        elapsed = max(0.0, self.clock() - started)
        return int(round(elapsed * 1000.0))

    @staticmethod
    def _provider_retry_after_seconds(error: BaseException) -> float:
        response = getattr(error, "response", None)
        headers = getattr(response, "headers", None)
        raw_value = None
        if headers is not None:
            try:
                raw_value = headers.get("retry-after")
            except (AttributeError, TypeError):
                raw_value = None
            if raw_value is None:
                try:
                    raw_value = next(
                        value
                        for key, value in headers.items()
                        if str(key).lower() == "retry-after"
                    )
                except (AttributeError, StopIteration, TypeError):
                    raw_value = None
        try:
            parsed = float(raw_value)
        except (TypeError, ValueError):
            return 0.0
        if not math.isfinite(parsed) or parsed < 0:
            return 0.0
        return parsed

    def _record_failure(
        self,
        *,
        request_id: str,
        attempt: int,
        request_kind: LLMRequestKind,
        protocol: LLMProtocol,
        model: str,
        latency_ms: int,
        category: LLMErrorCategory,
        compatibility_fallback: str,
    ) -> None:
        self._safe_write(
            LLMUsageEvent(
                request_id=request_id,
                attempt=attempt,
                request_kind=request_kind.value,
                protocol=protocol.value,
                model=str(model),
                latency_ms=latency_ms,
                success=False,
                error_category=category.value,
                compatibility_fallback=compatibility_fallback,
            )
        )

    def _record_success(
        self,
        *,
        request_id: str,
        attempt: int,
        request_kind: LLMRequestKind,
        protocol: LLMProtocol,
        model: str,
        latency_ms: int,
        response: object,
        compatibility_fallback: str,
    ) -> None:
        try:
            normalized_usage = usage_fields(response)
            diagnostics = response_diagnostics(response)
            usage = response.get("usage") if isinstance(response, Mapping) else getattr(response, "usage", None)
            event = LLMUsageEvent(
                request_id=request_id,
                attempt=attempt,
                request_kind=request_kind.value,
                protocol=protocol.value,
                model=str(model),
                actual_model_used=actual_model_label(response, model),
                usage_reported=usage is not None,
                latency_ms=latency_ms,
                success=True,
                compatibility_fallback=compatibility_fallback,
                **normalized_usage,
                **diagnostics,
            )
        except Exception:
            _warn_safely("Failed to normalize LLM usage metadata")
            event = LLMUsageEvent(
                request_id=request_id,
                attempt=attempt,
                request_kind=request_kind.value,
                protocol=protocol.value,
                model=str(model),
                latency_ms=latency_ms,
                success=True,
                compatibility_fallback=compatibility_fallback,
            )
        self._safe_write(event)

    def _safe_write(self, event: LLMUsageEvent) -> None:
        try:
            self.usage_sink.write(event)
        except Exception:
            _warn_safely("Failed to record LLM usage metadata")

    def _record_diagnostic_request(
        self,
        *,
        operation_id: str,
        request_id: str,
        attempt: int,
        request_kind: LLMRequestKind,
        protocol: LLMProtocol,
        model: str,
        payload: Mapping[str, object],
        retry_limit: int,
        retry_index: int,
        timeout_seconds: float,
    ) -> None:
        try:
            self.diagnostic_sink.record_request(
                operation_id=operation_id,
                request_id=request_id,
                attempt=attempt,
                request_kind=request_kind.value,
                protocol=protocol.value,
                model=str(model),
                endpoint_host=self.endpoint_host,
                kwargs=payload,
                retry_limit=retry_limit,
                retry_index=retry_index,
                timeout_seconds=timeout_seconds,
            )
        except Exception:
            _warn_safely("Failed to record LLM diagnostic request")

    def _record_diagnostic_response(
        self,
        *,
        operation_id: str,
        request_id: str,
        attempt: int,
        request_kind: LLMRequestKind,
        protocol: LLMProtocol,
        model: str,
        latency_ms: int,
        response: object,
    ) -> None:
        try:
            self.diagnostic_sink.record_response(
                operation_id=operation_id,
                request_id=request_id,
                attempt=attempt,
                request_kind=request_kind.value,
                protocol=protocol.value,
                model=str(model),
                endpoint_host=self.endpoint_host,
                response=response,
                elapsed_ms=latency_ms,
            )
        except Exception:
            _warn_safely("Failed to record LLM diagnostic response")

    def _record_diagnostic_failure(
        self,
        *,
        operation_id: str,
        request_id: str,
        attempt: int,
        request_kind: LLMRequestKind,
        protocol: LLMProtocol,
        model: str,
        latency_ms: int,
        error: BaseException,
        category: LLMErrorCategory,
        will_retry: bool,
        retry_delay: float,
    ) -> None:
        try:
            diagnostics = error_diagnostics(error)
        except Exception:
            diagnostics = {
                "http_status_code": 0,
                "exception_type": "other",
            }
        try:
            self.diagnostic_sink.record_failure(
                operation_id=operation_id,
                request_id=request_id,
                attempt=attempt,
                request_kind=request_kind.value,
                protocol=protocol.value,
                model=str(model),
                endpoint_host=self.endpoint_host,
                elapsed_ms=latency_ms,
                error_category=category.value,
                exception_type=diagnostics.get("exception_type", "other"),
                http_status_code=diagnostics.get("http_status_code", 0),
                error_message=str(error),
                will_retry=will_retry,
                retry_delay_ms=int(
                    round(max(0.0, retry_delay) * 1000.0)
                ),
            )
        except Exception:
            _warn_safely("Failed to record LLM diagnostic failure")

    def _record_trace_started(
        self,
        *,
        request_id: str,
        attempt: int,
        request_kind: LLMRequestKind,
        protocol: LLMProtocol,
        model: str,
        timeout_seconds: float,
        retry_limit: int,
        retry_index: int,
        pacer_wait_ms: int,
        request_shape: Mapping[str, int],
    ) -> None:
        try:
            event = LLMCallTraceEvent(
                event_type="request_started",
                timestamp_utc=utc_timestamp(),
                request_id=safe_trace_label(request_id),
                attempt=attempt,
                request_kind=request_kind.value,
                protocol=protocol.value,
                model=safe_trace_label(model),
                endpoint_host=self.endpoint_host,
                timeout_seconds=timeout_seconds,
                retry_limit=retry_limit,
                retry_index=retry_index,
                pacer_wait_ms=pacer_wait_ms,
                **request_shape,
            )
        except Exception:
            _warn_safely("Failed to normalize LLM call trace metadata")
            return
        self._safe_trace(event)

    def _record_trace_success(
        self,
        *,
        request_id: str,
        attempt: int,
        request_kind: LLMRequestKind,
        protocol: LLMProtocol,
        model: str,
        timeout_seconds: float,
        retry_limit: int,
        retry_index: int,
        pacer_wait_ms: int,
        request_shape: Mapping[str, int],
        latency_ms: int,
        response: object,
    ) -> None:
        try:
            normalized_usage = usage_fields(response)
            diagnostics = response_diagnostics(response)
            actual_model = actual_model_label(response, model)
            event = LLMCallTraceEvent(
                event_type="request_succeeded",
                timestamp_utc=utc_timestamp(),
                request_id=safe_trace_label(request_id),
                attempt=attempt,
                request_kind=request_kind.value,
                protocol=protocol.value,
                model=safe_trace_label(model),
                endpoint_host=self.endpoint_host,
                timeout_seconds=timeout_seconds,
                retry_limit=retry_limit,
                retry_index=retry_index,
                pacer_wait_ms=pacer_wait_ms,
                elapsed_ms=latency_ms,
                outcome="success",
                response_bytes_estimate=response_content_bytes(response),
                actual_model=actual_model,
                provider_request_id=provider_request_id(response),
                **request_shape,
                **normalized_usage,
                **diagnostics,
            )
        except Exception:
            _warn_safely("Failed to normalize LLM call trace metadata")
            try:
                event = LLMCallTraceEvent(
                    event_type="request_succeeded",
                    timestamp_utc=utc_timestamp(),
                    request_id=safe_trace_label(request_id),
                    attempt=attempt,
                    request_kind=request_kind.value,
                    protocol=protocol.value,
                    model=safe_trace_label(model),
                    endpoint_host=self.endpoint_host,
                    timeout_seconds=timeout_seconds,
                    retry_limit=retry_limit,
                    retry_index=retry_index,
                    pacer_wait_ms=pacer_wait_ms,
                    elapsed_ms=latency_ms,
                    outcome="success",
                    **request_shape,
                )
            except Exception:
                _warn_safely("Failed to normalize LLM call trace metadata")
                return
        self._safe_trace(event)

    def _record_trace_failure(
        self,
        *,
        request_id: str,
        attempt: int,
        request_kind: LLMRequestKind,
        protocol: LLMProtocol,
        model: str,
        timeout_seconds: float,
        retry_limit: int,
        retry_index: int,
        pacer_wait_ms: int,
        request_shape: Mapping[str, int],
        latency_ms: int,
        error: BaseException,
        category: LLMErrorCategory,
        will_retry: bool,
        retry_delay: float,
    ) -> None:
        try:
            diagnostics = error_diagnostics(error)
        except Exception:
            _warn_safely("Failed to normalize LLM call trace metadata")
            diagnostics = {
                "http_status_code": 0,
                "exception_type": "other",
                "network_phase": "unknown",
                "provider_request_id": "",
            }
        try:
            event = LLMCallTraceEvent(
                event_type="request_failed",
                timestamp_utc=utc_timestamp(),
                request_id=safe_trace_label(request_id),
                attempt=attempt,
                request_kind=request_kind.value,
                protocol=protocol.value,
                model=safe_trace_label(model),
                endpoint_host=self.endpoint_host,
                timeout_seconds=timeout_seconds,
                retry_limit=retry_limit,
                retry_index=retry_index,
                pacer_wait_ms=pacer_wait_ms,
                elapsed_ms=latency_ms,
                outcome="failure",
                error_category=category.value,
                will_retry=will_retry,
                retry_delay_ms=int(round(max(0.0, retry_delay) * 1000.0)),
                **request_shape,
                **diagnostics,
            )
        except Exception:
            _warn_safely("Failed to normalize LLM call trace metadata")
            return
        self._safe_trace(event)

    def _safe_trace(self, event: LLMCallTraceEvent) -> None:
        try:
            self.trace_sink.write(event)
        except Exception:
            _warn_safely("Failed to record LLM call trace metadata")
