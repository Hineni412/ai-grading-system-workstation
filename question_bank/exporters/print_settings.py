"""Validated, shared defaults for every printable paper."""
from __future__ import annotations

import threading
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

# Invalidate reusable handout jobs whenever printed content or layout changes.
PRINT_LAYOUT_VERSION = 6
PDF_LOCK = threading.RLock()


class _PrintModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class QuestionPrintSettings(_PrintModel):
    score: float | None = Field(None, ge=0, le=100, multiple_of=0.1)
    lines: Literal[0, 2, 4, 6, 8, 12, 16, 24] | None = None
    position: Literal["auto", "beside", "left", "center", "right"] = "auto"
    scale: int = Field(100, ge=40, le=160)
    option_columns: Literal[0, 1, 2, 4] = 0
    option_scale: int = Field(100, ge=40, le=160)
    checked_revision: str = Field("", max_length=256)


class PaperPrintLayout(_PrintModel):
    answer_sheet: bool = False
    paper: Literal["A4", "A4x2", "A3", "B4", "B4x2", "8K", "16K", "B5"] = "A4"
    seal: bool = False
    duration: int | None = Field(None, ge=1, le=600)
    fields: str = Field("班级  姓名  考号", max_length=80)
    notes: str = Field("", max_length=400)
    knowledge: bool = False
    base: float = Field(15, ge=11, le=24, multiple_of=0.5)
    fonts: list[Annotated[float, Field(ge=9, le=40, multiple_of=0.5)]] = Field(
        default_factory=lambda: [22, 15, 16, 15, 15, 14], min_length=6, max_length=6
    )
    items: dict[Annotated[str, Field(pattern=r"^[1-9]\d{0,18}$")], QuestionPrintSettings] = Field(
        default_factory=dict, max_length=500
    )
