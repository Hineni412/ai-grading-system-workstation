from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from backend.llm.policy import REQUEST_TIMEOUT_MAX, REQUEST_TIMEOUT_MIN, ReasoningEffort


class _ModelProfileModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ModelProfileUpdateRequest(_ModelProfileModel):
    create_only: bool = False
    provider_id: str | None = Field(default=None, max_length=32)
    api_protocol: str | None = Field(default=None, max_length=32)
    base_url: str | None = Field(default=None, max_length=2048)
    api_key: str | None = Field(default=None, max_length=8192)
    ocr_model: str | None = Field(default=None, max_length=200)
    grading_model: str | None = Field(default=None, max_length=200)
    config_base_url: str | None = Field(default=None, max_length=2048)
    config_api_key: str | None = Field(default=None, max_length=8192)
    config_model: str | None = Field(default=None, max_length=200)
    class_teacher_model: str | None = Field(default=None, max_length=200)
    request_speed_mode: Literal[
        "automatic",
        "conservative",
        "custom",
    ] | None = None
    max_concurrent_requests: int | None = Field(default=None, ge=1, le=100)
    requests_per_minute: int | None = Field(default=None, ge=1, le=10_000)
    max_auto_retries: int | None = Field(default=None, ge=0, le=5)
    request_timeout_seconds: int | None = Field(
        default=None,
        ge=int(REQUEST_TIMEOUT_MIN),
        le=int(REQUEST_TIMEOUT_MAX),
    )


class ModelProfileResponse(_ModelProfileModel):
    name: str
    provider_id: str
    api_protocol: str
    base_url: str
    has_api_key: bool
    ocr_model: str
    grading_model: str
    config_base_url: str
    has_config_api_key: bool
    config_model: str
    class_teacher_model: str
    request_speed_mode: Literal["automatic", "conservative", "custom"]
    max_concurrent_requests: int
    requests_per_minute: int
    max_auto_retries: int | None = None
    request_timeout_seconds: int | None = Field(
        default=None,
        ge=int(REQUEST_TIMEOUT_MIN),
        le=int(REQUEST_TIMEOUT_MAX),
    )


class ModelTaskBinding(_ModelProfileModel):
    profile_name: str | None = Field(default=None, max_length=80)
    model: str = Field(default="", max_length=200)
    reasoning_effort: str | None = Field(default=None, max_length=40)


class ModelTaskBindingsUpdateRequest(_ModelProfileModel):
    general: ModelTaskBinding
    question_generation: ModelTaskBinding


class ModelProviderPreset(_ModelProfileModel):
    name: str
    base_url: str
    protocol: str
    models: dict[str, list[ReasoningEffort]]
    text_only_models: list[str] = Field(default_factory=list)
    schema_text_only: bool = False
    schema_in_prompt: bool = False


class ModelProfileStateResponse(_ModelProfileModel):
    profiles: list[ModelProfileResponse]
    active_profile_name: str | None = None
    active_profile: ModelProfileResponse | None = None
    math_generation_enabled: bool
    task_bindings: dict[
        Literal[
            "general",
            "question_generation",
        ],
        ModelTaskBinding,
    ]
    openai_reasoning_efforts: dict[str, list[ReasoningEffort]]
    provider_presets: dict[str, ModelProviderPreset]


class ModelExecutionStatusResponse(_ModelProfileModel):
    mode: Literal["automatic", "conservative", "custom"]
    configured_max_in_flight: int = Field(ge=1, le=100)
    effective_max_in_flight: int = Field(ge=1, le=100)
    requests_per_minute: int = Field(ge=1, le=10_000)
    active: int = Field(ge=0)
    queued: int = Field(ge=0)
    peak_active: int = Field(ge=0)
    physical_request_count: int = Field(ge=0)
    limiting_reason: Literal["configured", "provider_overload", "recovering"]
