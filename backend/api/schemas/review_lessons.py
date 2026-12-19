from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, PositiveInt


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


class LessonSamplePlan(LessonModel):
    wrong: list[_ID] = Field(max_length=3)
    comparison: _ID | None = None


class LessonPlugins(LessonModel):
    chart: bool = True
    diagnosis: bool = True
    paper: bool = True
    steps: bool = True
    clue: bool = True
    reference: bool = True
    variants: bool = True


class LessonTeaching(LessonModel):
    included: bool = True
    plugins: LessonPlugins = Field(default_factory=LessonPlugins)
    sampleIds: list[_ID] = Field(default_factory=list, max_length=2)
    variantIds: list[PositiveInt] = Field(default_factory=list, max_length=10)
    displayMode: Literal["single", "compare"] = "single"
    countdown: int = Field(default=60, ge=1, le=3600, strict=True)


class LessonItemPlan(LessonModel):
    teaching: LessonTeaching | None = None
    parts: dict[Annotated[str, Field(max_length=200)], bool]
    steps: dict[Annotated[str, Field(max_length=200)], LessonStepPlan]
    errors: dict[Annotated[str, Field(max_length=200)], LessonErrorPlan]
    added: list[LessonAddedPlan] = Field(default_factory=list, max_length=50)
    samples: LessonSamplePlan | None = None


class LessonCardPlan(LessonModel):
    tier: Literal["精讲", "略讲", "不讲"]
    arranged: bool
    items: dict[Annotated[str, Field(max_length=200)], LessonItemPlan]
    variants: list[PositiveInt] | None = Field(default=None, max_length=2)


class LessonSettings(LessonModel):
    opening: bool = True
    theme_names: bool = True
    recap: bool = False
    praise_names: bool = False


class LessonPlan(LessonModel):
    view: Literal["chapter", "paper", "themes"]
    orders: dict[Literal["chapter", "paper", "themes"], dict[_ID, list[_ID]]]
    cards: dict[Annotated[str, Field(max_length=200)], LessonCardPlan]
    settings: LessonSettings = Field(default_factory=LessonSettings)


class LessonRevision(LessonModel):
    revision: int = Field(ge=1)


class LessonSave(LessonRevision):
    plan: LessonPlan


class LessonExport(LessonRevision):
    exportMode: Literal["classroom", "share"] | None = None


class LessonPreview(LessonSave):
    question: _ID | None = None
    page: Literal["diagnosis", "chart", "paper", "steps"] = "diagnosis"


class LessonRefresh(LessonRevision):
    source_id: str | None = None
    sync_scores: bool = False
