"""Request models for the 智学网 score-import endpoints."""

from __future__ import annotations

from typing import Literal
import math

from pydantic import BaseModel, Field, field_validator


class ScoreSheetMapping(BaseModel):
    header_row: int | None = Field(default=None, ge=1)
    header_rows: int | None = Field(default=None, ge=1, le=4)
    columns: dict[int, str] = Field(default_factory=dict)
    filters: dict[int, str] = Field(default_factory=dict)
    kind: Literal["scores", "options"] | None = None
    ignore: bool = False


class ScoreImportPlanRequest(BaseModel):
    """Shared plan parameters for preview and confirm."""

    upload_ids: list[str] = Field(default_factory=list, max_length=64)
    sheet_classes: dict[str, dict[str, str]] = Field(default_factory=dict)
    part_choices: dict[str, Literal["parts", "whole"]] = Field(default_factory=dict)
    item_max: dict[str, float] = Field(default_factory=dict)
    student_overrides: dict[str, int | None] = Field(default_factory=dict)
    sheet_mappings: dict[str, dict[str, ScoreSheetMapping]] = Field(default_factory=dict)

    @field_validator("upload_ids")
    @classmethod
    def _upload_id_format(cls, value: list[str]) -> list[str]:
        cleaned: list[str] = []
        for item in value:
            token = str(item).strip().lower()
            if len(token) != 64 or any(c not in "0123456789abcdef" for c in token):
                raise ValueError("upload_ids must be sha256 hex digests")
            cleaned.append(token)
        return cleaned

    @field_validator("item_max")
    @classmethod
    def _nonnegative_item_max(cls, value: dict[str, float]) -> dict[str, float]:
        for key, max_score in value.items():
            if not math.isfinite(max_score) or max_score < 0:
                raise ValueError(f"item_max[{key}] must be finite and nonnegative")
        return value


class ScoreImportConfirmRequest(ScoreImportPlanRequest):
    """Confirm adds the preview revision and the replace flag."""

    preview_revision: str = Field(min_length=1)
    replace_existing: bool = False


class ImportCardRegion(BaseModel):
    question_id: str
    x: int = Field(ge=0)
    y: int = Field(ge=0)
    w: int = Field(gt=0)
    h: int = Field(gt=0)


class ImportCardMapping(BaseModel):
    revision: int = Field(ge=1)
    student_id: int | None = Field(default=None, gt=0)
    regions: list[ImportCardRegion] = Field(default_factory=list)


class ImportCardPageMapping(ImportCardMapping):
    page_id: int = Field(gt=0)


class ImportCardMappings(BaseModel):
    items: list[ImportCardPageMapping] = Field(min_length=1)


class ImportDiagnosisStart(BaseModel):
    student_ids: list[int] = Field(default_factory=list)
    retry_items: list[dict] = Field(default_factory=list)
    confirmed: bool = False
    fingerprint: str = ''
    request_limit: int = Field(default=0, ge=0)


class ImportDiagnosisRecovery(BaseModel):
    student_id: int = Field(gt=0)
    question_id: str = Field(min_length=1)
    revision: int = Field(ge=1)


class ImportDiagnosisConfirmation(BaseModel):
    items: list[dict] = Field(default_factory=list)
    checks: list[dict] = Field(default_factory=list)
