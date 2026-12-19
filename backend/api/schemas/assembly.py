from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator, field_validator
from question_bank.exporters.print_settings import PaperPrintLayout, QuestionPrintSettings
from backend.api.schemas.training import RecommendationRulesRequest

from backend.api.schemas.question_bank import (
    QuestionRichContentMetadata,
    QuestionTagResponse,
)


class _AssemblyModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class AssemblySectionResponse(_AssemblyModel):
    id: str = Field(min_length=1, max_length=64)
    title: str = Field(min_length=1, max_length=80)
    question_ids: list[int] = Field(max_length=500)


class AssemblyDraftPayload(_AssemblyModel):
    print_layout: PaperPrintLayout | None = Field(None, exclude_if=lambda value: value is None)
    practice_rules: RecommendationRulesRequest | None = None
    assembly_context: dict | None = None

    @field_validator("practice_rules", mode="before")
    @classmethod
    def legacy_rules(cls, value):
        if value is True:
            return {"purpose": "handout"}
        return None if value is False else value
    basket_ids: list[int] = Field(default_factory=list, max_length=500)
    order_ids: list[int] = Field(default_factory=list, max_length=500)
    sections: list[AssemblySectionResponse] = Field(default_factory=list, max_length=100)
    title: str = Field(default="", max_length=120)
    header_text: str = Field(default="", max_length=200)
    include_answer: bool = True
    layout_mode: Literal["sequential", "grouped_by_type", "sections"] = "sequential"
    preview_mode: Literal["student", "teacher"] = "teacher"


class AssemblyDraftResponse(AssemblyDraftPayload):
    revision: str = Field(min_length=1, max_length=256)
    rule_violations: list[dict] = Field(default_factory=list)


class AssemblyDraftWriteRequest(_AssemblyModel):
    expected_revision: str = Field(min_length=1, max_length=256)
    draft: AssemblyDraftPayload
    # This belongs to the current operation, never to the shared basket.
    check_class_rules: bool = False


class AssemblyExportSubmitRequest(_AssemblyModel):
    draft_revision: str = Field(min_length=1, max_length=256)
    format: Literal["docx", "pdf"] = "docx"
    source: Literal["ai"] | None = None


class AssemblyRecordRestoreRequest(_AssemblyModel):
    expected_revision: str = Field(min_length=1, max_length=256)


class AssemblyQuestionItem(_AssemblyModel):
    id: int
    exam_reference: dict[str, Any] | None = None
    skill_keys: list[str] = Field(default_factory=list)
    revision: str
    question_number: str
    question_type: str | None = None
    question_text: str
    answer_text: str | None = None
    difficulty: str | None = None
    paper_title: str | None = None
    tags: list[QuestionTagResponse]
    asset_urls: list[str]
    rich_content: QuestionRichContentMetadata
    score_value: float | None = Field(default=None, ge=0, le=100, multiple_of=0.1)


class AssemblyQuestionListResponse(_AssemblyModel):
    items: list[AssemblyQuestionItem]
    missing_question_ids: list[int]


class AssemblyRecordResponse(_AssemblyModel):
    id: str
    title: str
    question_ids: list[int]
    order_ids: list[int]
    sections: list[AssemblySectionResponse]
    export_format: Literal["docx", "markdown", "pdf"]
    filename: str
    include_answer: bool
    created_at: str
    question_count: int
    question_type_summary: dict[str, int]
    source: Literal["ai"] | None = None
    download_url: str


class AssemblyRecordListResponse(_AssemblyModel):
    items: list[AssemblyRecordResponse]
    total: int


class AssemblyRecordDeleteResponse(_AssemblyModel):
    record_id: str
    deleted: bool


class AssemblyExamItemRef(_AssemblyModel):
    session_id: int = Field(gt=0)
    question_id: str = Field(min_length=1, max_length=100)


class _AssemblyCandidateScope(_AssemblyModel):
    class_id: str = Field(default="", max_length=100)
    class_ids: list[str] = Field(default_factory=list, max_length=100)
    session_ids: list[int] = Field(default_factory=list, max_length=100)
    curriculum_volume_id: str = Field(min_length=1, max_length=100)
    publication: str | None = Field(default=None, max_length=100)
    chapter_id: str = Field(default="", max_length=100)
    teaching_progress_chapter_id: str = Field(default="", max_length=100)
    relative_difficulty: Literal["", "easier", "similar", "harder"] = ""
    single_only: bool = False
    shenzhen_only: bool = False
    entrance_only: bool = False
    question_type: Literal["", "选择题", "多选题", "填空题", "解答题"] = ""
    difficulty_min: float = Field(default=1, ge=1, le=10)
    difficulty_max: float = Field(default=8, ge=1, le=10)
    recent_activity_count: int = Field(default=3, ge=0)
    purpose: Literal["training", "handout"] = "training"
    exclude_exam_originals: bool = True
    exclude_recent: bool = True

    @model_validator(mode="after")
    def normalize_scope(self):
        self.class_ids = sorted(set(self.class_ids or ([self.class_id] if self.class_id else [])))
        self.session_ids = sorted(set(self.session_ids))
        if not self.class_ids or any(not value.strip() or len(value) > 100 for value in self.class_ids):
            raise ValueError("请选择至少一个班级")
        if any(value <= 0 for value in self.session_ids):
            raise ValueError("考试编号无效")
        return self


class AssemblyCandidateSelection(_AssemblyModel):
    target_keys: list[str] | None = Field(default=None, max_length=100)
    source_exam_item: AssemblyExamItemRef | None = None


class AssemblyAssistantRequest(_AssemblyCandidateScope, AssemblyCandidateSelection):
    pass


class AssemblyCandidatePagesRequest(_AssemblyCandidateScope):
    selections: list[AssemblyCandidateSelection] = Field(min_length=1, max_length=3)
    preview_count: int = Field(ge=1, le=4)


class AssemblyExamQuestionsRequest(_AssemblyModel):
    class_ids: list[str] = Field(min_length=1, max_length=100)
    curriculum_volume_id: str = Field(min_length=1, max_length=100)
    roster_class_ids: list[str] = Field(default_factory=list, max_length=100)
    publication: str | None = Field(default=None, max_length=100)


AssemblyScorePercent = Annotated[int, Field(ge=0, le=100)]


class AssemblyQuickDraftRequest(AssemblyAssistantRequest):
    mode: Literal["consolidate", "reduce_loss", "stretch"] = "consolidate"
    use_global_limit: bool = False
    coverage_only: bool = False
    # Candidate id -> basket id removed on replacement, or null for an addition.
    preview_changes: dict[int, int | None] | None = Field(default=None, max_length=500)
    roster_class_ids: list[str] = Field(default_factory=list, max_length=100)

    question_ids: list[int] = Field(default_factory=list, max_length=500)
    rules: RecommendationRulesRequest
    threshold: Literal[60, 70, 80, 100] = 70
    score_rate_range: tuple[AssemblyScorePercent, AssemblyScorePercent] | None = None
    sort: Literal["loss", "exam", "chapter", "attempted_loss", "weak", "rate", "priority"] = "loss"
    ordered_target_keys: list[str] | None = Field(default=None, max_length=2000)

    @property
    def draft_limit(self) -> int:
        limit = self.rules.difficulty_max
        return limit if self.use_global_limit or self.mode == "stretch" else min(5, limit)

    @model_validator(mode="after")
    def validate_score_rate_range(self):
        if self.score_rate_range is not None and self.score_rate_range[0] > self.score_rate_range[1]:
            raise ValueError("原题得分率下限不能高于上限")
        return self


class AssemblyAddabilityRequest(_AssemblyModel):
    order_ids: list[int] = Field(default_factory=list, max_length=500)
    candidate_ids: list[int] = Field(default_factory=list, max_length=200)
    rules: RecommendationRulesRequest
    class_ids: list[str] = Field(default_factory=list, max_length=100)
    session_ids: list[int] = Field(default_factory=list, max_length=100)
    curriculum_volume_id: str = Field(default="", max_length=100)


class AssemblyAddabilityItem(_AssemblyModel):
    question_id: int
    code: str | None = None
    message: str | None = None
    replace_question_id: int | None = None


class AssemblyAddabilityResponse(_AssemblyModel):
    items: list[AssemblyAddabilityItem]


class AssemblyWeakness(_AssemblyModel):
    priority_weak: int | None = None
    priority_unsteady: int | None = None
    reference_difficulty: float | None = None
    exam_session_count: int | None = None
    mean_mastery: float | None = None
    target_kind: Literal["skill", "type", "knowledge", "mixed"] = "skill"
    knowledge_key: str
    knowledge_point: str
    mastery: float | None = Field(ge=0, le=1)
    weak_student_count: int = Field(ge=0)
    weak_tier_student_count: int = Field(default=0, ge=0)
    tier: Literal["stable", "unsteady", "weak", "insufficient"] = "insufficient"
    evidence_student_count: int = Field(ge=0)
    exam_score_rate: float | None = Field(ge=0, le=1)
    evidence_count: int = Field(ge=0)
    candidate_count: int | None = Field(ge=0)
    target_difficulty: float | None = Field(default=None, ge=1, le=10)


class AssemblyAssistantCandidate(_AssemblyModel):
    question_id: int = Field(gt=0)
    target_keys: list[str]
    practice_kind: Literal["focus", "foundation"] = "focus"
    match_level: int | None = Field(default=None, ge=1, le=4)
    match_label: str = "按已选目标关联"
    selection_kind: Literal["direct", "task_matched", "supplement"] | None = None
    difficulty: float | None = Field(default=None, ge=1, le=10)
    difficulty_band: Literal["suitable", "lower", "higher", "unknown"] = "unknown"
    suitable_student_count: int = 0
    core_count: int = 0
    buffer_count: int = 0
    extended_count: int = 0
    remediation_student_count: int = 0
    consolidation_student_count: int = 0
    new_practice_student_count: int = 0
    uncertain_student_count: int = 0
    difficulty_basis: str = ""
    similar_question_ids: list[int] = Field(default_factory=list)
    direct_target_keys: list[str] = Field(default_factory=list)
    task_labels: list[str] = Field(default_factory=list)
    match_tier: Literal[1, 2, 3] | None = None
    match_reason: str = ""
    recent_student_count: int = 0
    coverage_by_tier: dict[str, int] = Field(default_factory=dict)
    differentiated: bool = False
    shenzhen: bool = False
    entrance: bool = False
    teacher_checked: bool = False
    exam_frequency: float | None = None


class AssemblySelectionSummary(_AssemblyModel):
    scope_candidate_count: int = Field(ge=0)
    reference_reserved_count: int = Field(ge=0)
    student_fit_count: int = Field(ge=0)
    form_and_level_count: int = Field(ge=0)
    similar_folded_count: int = Field(ge=0)
    preferred_count: int = Field(ge=0)
    gap_breakdown: dict[str, int] = Field(default_factory=dict)


class AssemblySourceMatch(AssemblyExamItemRef):
    kind: Literal["question", "target_reference"]
    difficulty: float | None = Field(default=None, ge=1, le=10)
    fallback_reason: Literal["no_matching_candidate"] | None = None


class AssemblyAssistantResponse(_AssemblyModel):
    student_count: int
    evidence_student_count: int
    exam_student_count: int
    exam_score_rate: float | None
    exam_count: int
    weaknesses: list[AssemblyWeakness]
    selected_target_keys: list[str]
    candidate_total: int
    candidates: list[AssemblyAssistantCandidate]
    variants: list[AssemblyAssistantCandidate] = Field(default_factory=list)
    target_kind: Literal["skill", "type", "knowledge", "mixed"] = "skill"
    selection_summary: AssemblySelectionSummary
    source_match: AssemblySourceMatch | None = None


class AssemblyCandidatePagesResponse(_AssemblyModel):
    pages: list[AssemblyAssistantResponse]
    previews: AssemblyQuestionListResponse
