from __future__ import annotations

from typing import Annotated, Literal
from pydantic import BaseModel, ConfigDict, Field


class LessonModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


_ID = Annotated[str, Field(min_length=1, max_length=200)]
_HTML = Annotated[str, Field(max_length=24000)]
_DETAIL = Annotated[str, Field(max_length=4000)]
_FOCUS = Annotated[list[Annotated[float, Field(ge=0, le=1)]], Field(min_length=4, max_length=4)]


class LessonStepPlan(LessonModel):
    prompt_html: _HTML = ""
    hint_html: _HTML = ""
    task_html: _HTML = ""
    results_html: list[_HTML] = Field(default_factory=list, max_length=50)


class LessonErrorPlan(LessonModel):
    included: bool = True
    sample: str | None = Field(default=None, max_length=200)
    focus: _FOCUS | None = None
    title: str = Field(default="", max_length=4000)
    transcript_html: _HTML = ""
    details: list[_DETAIL] = Field(default_factory=list, max_length=20)
    fix_html: _HTML = ""


class LessonAddedPlan(LessonModel):
    id: _ID
    step: _ID
    key: _ID
    included: bool = True
    focus: _FOCUS | None = None
    title: str = Field(default="", max_length=4000)


class LessonItemPlan(LessonModel):
    parts: dict[Annotated[str, Field(max_length=200)], bool]
    steps: dict[Annotated[str, Field(max_length=200)], LessonStepPlan]
    errors: dict[Annotated[str, Field(max_length=200)], LessonErrorPlan]
    added: list[LessonAddedPlan] = Field(default_factory=list, max_length=50)


class LessonCardPlan(LessonModel):
    tier: Literal["精讲", "略讲", "不讲"]
    arranged: bool
    items: dict[Annotated[str, Field(max_length=200)], LessonItemPlan]


class LessonPlan(LessonModel):
    view: Literal["chapter", "paper"]
    orders: dict[Literal["chapter", "paper"], dict[Annotated[str, Field(max_length=200)], list[Annotated[str, Field(max_length=200)]]]]
    cards: dict[Annotated[str, Field(max_length=200)], LessonCardPlan]


class LessonRevision(LessonModel):
    revision: int = Field(ge=1)


class LessonSave(LessonRevision):
    plan: LessonPlan


class LessonRefresh(LessonRevision):
    source_id: str | None = None
    sync_scores: bool = False
