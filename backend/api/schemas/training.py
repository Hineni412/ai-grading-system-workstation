from __future__ import annotations

import re
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, PositiveInt, field_validator, model_validator


class _TrainingModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class TrainingPaperCounts(_TrainingModel):
    printed: int = 0
    returned: int = 0
    missing: int = 0
    scan_issue_pages: int = 0
    to_judge: int = 0
    to_review: int = 0
    review_points: int = 0
    to_publish: int = 0
    published: int = 0
    failed_print: int = 0


class TrainingPaperSummary(_TrainingModel):
    draft_id: str
    kind: Literal["training", "handout"]
    title: str
    class_label: str = ""
    student_count: int = 0
    question_count: int | None = None
    paper_mode: str | None = None
    created_at: str
    printed_at: str | None = None
    last_activity_at: str
    stage: Literal["draft", "to_print", "print_failed", "scan_issue", "waiting",
                   "to_judge", "to_review", "to_publish", "done", "to_export", "exported"]
    group: Literal["needs_you", "waiting", "done", "older"]
    counts: TrainingPaperCounts
    missing_student_names: list[str] = Field(default_factory=list)


class TrainingPaperListResponse(_TrainingModel):
    items: list[TrainingPaperSummary]
    older_total: int = 0
    older_offset: int = 0


class TrainingPaperStudentRow(_TrainingModel):
    student_id: str
    student_name: str
    class_label: str = ""
    item_count: int = 0
    estimated_minutes: int | None = Field(default=None, ge=0)
    paper_instance_id: str | None = None
    submission_id: str | None = None
    print: Literal["printed", "failed", "not_printed"] | None = None
    returned: Literal["returned", "missing_pages", "not_returned"] | None = None
    judged: Literal["to_judge", "to_review", "judged", "failed"] | None = None
    met_count: int | None = None
    total_count: int | None = None
    review_points: int | None = None
    mastery: Literal["published", "to_publish"] | None = None


class TrainingPaperHandoutInfo(_TrainingModel):
    exported_at: str
    format: str = ""


class TrainingPaperDetailResponse(_TrainingModel):
    summary: TrainingPaperSummary
    students: list[TrainingPaperStudentRow]
    handout: TrainingPaperHandoutInfo | None = None


class TrainingScopeRequest(_TrainingModel):
    mode: Literal["all", "student", "selected", "class"] = "all"
    student_ids: list[str] = Field(default_factory=list, max_length=500)
    class_id: str | None = Field(default=None, max_length=100)
    class_ids: list[str] = Field(default_factory=list, max_length=100)
    score_rate_min: float | None = Field(default=None, ge=0.0, le=1.0)
    score_rate_max: float | None = Field(default=None, ge=0.0, le=1.0)
    include_student_ids: list[str] = Field(default_factory=list, max_length=500)
    exclude_student_ids: list[str] = Field(default_factory=list, max_length=500)
    use_historical_fallback: bool = True

    @field_validator("student_ids", "include_student_ids", "exclude_student_ids", "class_ids")
    @classmethod
    def normalize_student_ids(cls, values: list[str]) -> list[str]:
        result: list[str] = []
        seen: set[str] = set()
        for value in values:
            student_id = str(value).strip()
            if not student_id:
                raise ValueError("student IDs must not be blank")
            if student_id not in seen:
                seen.add(student_id)
                result.append(student_id)
        return result

    @field_validator("class_id")
    @classmethod
    def normalize_class_id(cls, value: str | None) -> str | None:
        text = str(value or "").strip()
        return text or None

    @model_validator(mode="after")
    def validate_scope(self) -> TrainingScopeRequest:
        if self.score_rate_min is not None and self.score_rate_max is not None:
            if self.score_rate_min > self.score_rate_max:
                raise ValueError("score rate range is invalid")
        if self.mode in {"student", "selected"} and not self.student_ids:
            raise ValueError("selected scope requires student IDs")
        if self.mode == "class" and not (self.class_ids or self.class_id):
            raise ValueError("class scope requires at least one class")
        return self


class TrainingExamScopeRequest(_TrainingModel):
    mode: Literal["current", "manual", "cross_exam", "semester"]
    session_ids: list[int] = Field(default_factory=list, max_length=100)
    curriculum_volume_id: str | None = Field(default=None, max_length=100)

    @field_validator("session_ids")
    @classmethod
    def normalize_session_ids(cls, values: list[int]) -> list[int]:
        result: list[int] = []
        seen: set[int] = set()
        for raw_value in values:
            value = int(raw_value)
            if value <= 0:
                raise ValueError("session IDs must be positive")
            if value not in seen:
                seen.add(value)
                result.append(value)
        return result


class RecommendationRulesRequest(_TrainingModel):
    purpose: Literal["training", "handout"] = "training"
    question_count: int = Field(default=10, ge=1)
    max_questions_per_skill: int = Field(default=1, ge=1)
    max_written_questions: int = Field(default=2, ge=0)
    recent_activity_count: int = Field(default=3, ge=0)
    difficulty_max: int = Field(default=8, ge=1, le=10)

    @model_validator(mode="after")
    def validate_rules(self):
        if self.purpose == "training" and not 4 <= self.question_count <= 12:
            raise ValueError("training question_count must be between 4 and 12")
        if self.max_questions_per_skill > self.question_count or self.max_written_questions > self.question_count:
            raise ValueError("paper quotas cannot exceed question_count")
        return self


class PersonalizedRecommendationRulesRequest(RecommendationRulesRequest):
    recent_handout_days: int = Field(default=30, ge=0, strict=True)
    source_years: list[str] = Field(default_factory=list)
    source_exam_types: list[str] = Field(default_factory=list)
    source_paper_ids: list[PositiveInt] = Field(default_factory=list)


class TrainingGroupingRequest(PersonalizedRecommendationRulesRequest):
    scope_keys: list[str] = Field(min_length=1, max_length=50)
    member_ids: list[str] = Field(default_factory=list, max_length=500)
    target_keys: list[str] = Field(default_factory=list, max_length=50)
    expected_minutes: int = 40  # 兼容输入，不参与推荐
    difficulty_min: int = Field(default=2, ge=1, le=10)
    exclude_current_exam_originals: bool = True
    curriculum_volume_id: str = ""
    training_intent: Literal["remediation", "challenge"] = "remediation"
    teaching_progress_chapter_id: str = Field(default="", max_length=100)


class TrainingDiagnosisRequest(_TrainingModel):
    scope: TrainingScopeRequest
    exam_scope: TrainingExamScopeRequest
    grouping: TrainingGroupingRequest | None = None
    include_student_detail: bool = True
    response_mode: Literal["full", "display", "display_shared", "paper"] = "full"


class TrainingOverviewRequest(_TrainingModel):
    scope: TrainingScopeRequest
    exam_scope: TrainingExamScopeRequest
    include_student_detail: bool = True


class PersonalizedRecommendationCreateRequest(TrainingDiagnosisRequest, PersonalizedRecommendationRulesRequest):
    remediation_only: bool = True
    loss_step_matching: Literal["required", "preferred"] = "preferred"
    max_unmeasured_questions: int = Field(default=0, ge=0)
    max_consolidation_questions: int = Field(default=0, ge=0)
    expected_minutes: int = 45  # 兼容输入，不参与推荐
    difficulty_min: int = Field(default=1, ge=1, le=10)
    paper_mode: Literal["individual", "shared"] = "individual"
    target_keys: list[str] = Field(default_factory=list, max_length=50)
    scope_keys: list[str] = Field(default_factory=list, max_length=50)
    target_names: list[str] = Field(default_factory=list, max_length=50)
    exclude_current_exam_originals: bool = True
    curriculum_volume_id: str | None = None
    group_scope_keys: list[str] = Field(default_factory=list, max_length=50)
    group_source_version: str = ""
    training_intent: Literal["remediation", "challenge"] = "remediation"
    teaching_progress_chapter_id: str = Field(default="", max_length=100)

    @field_validator("curriculum_volume_id")
    @classmethod
    def normalize_curriculum_volume_id(cls, value: str | None) -> str | None:
        if value is None:
            return None
        clean = str(value).strip()
        return clean or None

    @field_validator("target_keys", "scope_keys")
    @classmethod
    def normalize_identity_keys(cls, values: list[str]) -> list[str]:
        result: list[str] = []
        for raw_value in values:
            value = str(raw_value or "").strip().casefold()
            if not value.startswith(("kp_", "ki_", "sk_")):
                raise ValueError(
                    "keys must use governed stable identities"
                )
            if value not in result:
                result.append(value)
        return result

    @field_validator("target_names")
    @classmethod
    def normalize_target_names(cls, values: list[str]) -> list[str]:
        result: list[str] = []
        for raw_value in values:
            value = str(raw_value or "").strip()
            if not value:
                raise ValueError("target_names must not contain blanks")
            if value not in result:
                result.append(value)
        return result

    @model_validator(mode="after")
    def difficulty_range_is_ordered(
        self,
    ) -> PersonalizedRecommendationCreateRequest:
        if self.target_keys and self.target_names:
            raise ValueError(
                "target_keys and target_names cannot both be provided"
            )
        if self.paper_mode == "shared" and not (
            self.target_keys or self.target_names or self.scope_keys
        ):
            raise ValueError(
                "shared paper mode requires teacher-selected targets"
            )
        return self


class PersonalizedHandoutExportRequest(_TrainingModel):
    expected_revision: int = Field(ge=1)
    format: Literal["docx", "pdf"] = "docx"


class PersonalizedRecommendationEditRequest(_TrainingModel):
    expected_revision: int = Field(ge=1)
    action: Literal["lock", "unlock", "exclude", "replace"]
    student_id: str = Field(min_length=1, max_length=100)
    item_id: str = Field(min_length=1, max_length=100)
    reason: str = Field(min_length=1, max_length=500)
    replacement_question_id: int | None = Field(default=None, ge=1)


class TrainingFromAssemblyRequest(_TrainingModel):
    class_ids: list[str] = Field(min_length=1, max_length=100)
    draft_revision: str = Field(min_length=1, max_length=256)
    rules: RecommendationRulesRequest


class PersonalizedRecommendationDraftResponse(_TrainingModel):
    draft_id: str = Field(pattern=r"^[0-9a-f]{64}$")
    status: Literal["draft", "reviewed"]
    revision: int = Field(ge=1)
    result_version: str | None = Field(default=None, exclude=True)
    engine_version: str | None = Field(default=None, exclude=True)
    source_version: str | None = Field(default=None, exclude=True)
    generated_at: str | None = None
    needs_update: bool = False
    config: dict[str, Any]
    group_basis: dict[str, Any] | None = None
    students: list[dict[str, Any]]
    warnings: list[str]
    history: list[dict[str, Any]]


class PersonalizedPaperCreateRequest(_TrainingModel):
    expected_draft_revision: int = Field(ge=1)
    student_id: str = Field(min_length=1, max_length=100)
    context_window_tokens: Literal[32768, 65536, 128000] = 32768
    direct_freeze: bool = False


class PersonalizedPaperBatchCreateRequest(_TrainingModel):
    expected_draft_revision: int = Field(ge=1)
    student_ids: list[str] = Field(default_factory=list, max_length=500)
    context_window_tokens: Literal[32768, 65536, 128000] = 32768
    direct_freeze: bool = False

    @field_validator("student_ids")
    @classmethod
    def normalize_students(cls, values: list[str]) -> list[str]:
        return TrainingScopeRequest.normalize_student_ids(values)


class PersonalizedPaperBatchRetryRequest(_TrainingModel):
    student_ids: list[str] = Field(default_factory=list, max_length=500)
    continue_batch: bool = False

    @field_validator("student_ids")
    @classmethod
    def normalize_students(cls, values: list[str]) -> list[str]:
        return TrainingScopeRequest.normalize_student_ids(values)


class PersonalizedPaperInstanceResponse(_TrainingModel):
    paper_instance_id: str = Field(pattern=r"^[0-9a-f]{64}$")
    paper_batch_id: str = Field(pattern=r"^[0-9a-f]{64}$")
    draft_id: str = Field(pattern=r"^[0-9a-f]{64}$")
    draft_revision: int = Field(ge=1)
    student_id: str
    student_code: str | None = None
    student_name: str | None = None
    class_id: str | None = None
    series_version: int = Field(ge=1)
    status: Literal["creating", "review_pending", "frozen", "failed"]
    revision: int = Field(ge=1)
    layout_version: str
    budget: dict[str, Any]
    question_count: int = Field(ge=0)
    criterion_point_count: int = Field(ge=0)
    items: list[dict[str, Any]]
    pages: list[dict[str, Any]]
    review_docx_sha256: str | None = None
    reviewed_docx_sha256: str | None = None
    frozen_pdf_sha256: str | None = None
    formula_fallbacks: list[dict[str, Any]] = Field(default_factory=list)
    downloads: dict[str, str | None]
    error_code: str | None = None
    created_at: str
    frozen_at: str | None = None


class PersonalizedPaperInstanceListResponse(_TrainingModel):
    items: list[PersonalizedPaperInstanceResponse]


class PersonalizedPaperBatchResponse(_TrainingModel):
    batch_run_id: str = Field(pattern=r"^[0-9a-f]{64}$")
    paper_batch_id: str = Field(pattern=r"^[0-9a-f]{64}$")
    status: Literal["creating", "complete", "partial", "failed", "cancelled"]
    requested_count: int = Field(ge=0)
    succeeded_count: int = Field(ge=0)
    failed_count: int = Field(ge=0)
    items: list[PersonalizedPaperInstanceResponse]
    failures: list[dict[str, str]]
    downloads: dict[str, str | None]


class PersonalizedPaperBatchListResponse(_TrainingModel):
    items: list[PersonalizedPaperBatchResponse]


class TrainingScanBatchCreateRequest(_TrainingModel):
    paper_instance_ids: list[str] = Field(min_length=1, max_length=200)

    @field_validator("paper_instance_ids")
    @classmethod
    def validate_paper_instance_ids(cls, value: list[str]) -> list[str]:
        if any(not re.fullmatch(r"[0-9a-fA-F]{64}", item) for item in value):
            raise ValueError("paper instance id is invalid")
        if len(set(item.casefold() for item in value)) != len(value):
            raise ValueError("paper instance ids must be unique")
        return value


class TrainingScanBatchSummary(_TrainingModel):
    batch_id: str = Field(pattern=r"^[0-9a-f]{64}$")
    paper_batch_id: str = Field(pattern=r"^[0-9a-f]{64}$")
    status: Literal["manual_review", "ready", "cancelled"]
    submission_count: int = Field(ge=0)
    created_at: str
    updated_at: str


class TrainingScanBatchListResponse(_TrainingModel):
    items: list[TrainingScanBatchSummary]


class TrainingScanPageResolveRequest(_TrainingModel):
    expected_revision: int = Field(ge=1)
    action: Literal["match", "replace", "dismiss"]
    paper_instance_id: str | None = Field(
        default=None,
        pattern=r"^[0-9a-fA-F]{64}$",
    )
    page_number: int | None = Field(default=None, ge=1)

    @model_validator(mode="after")
    def validate_target(self) -> TrainingScanPageResolveRequest:
        if self.action in {"match", "replace"} and (
            self.paper_instance_id is None or self.page_number is None
        ):
            raise ValueError("matching requires a paper and page number")
        return self


class TrainingSubmissionCancelRequest(_TrainingModel):
    expected_revision: int = Field(ge=1)
    reason: str = Field(min_length=1, max_length=500)


class TrainingScanBatchResponse(_TrainingModel):
    batch_id: str = Field(pattern=r"^[0-9a-f]{64}$")
    paper_batch_id: str = Field(pattern=r"^[0-9a-f]{64}$")
    status: Literal["manual_review", "ready", "cancelled"]
    revision: int = Field(ge=1)
    duplicate_upload: bool
    submissions: list[dict[str, Any]]
    pages: list[dict[str, Any]]
    candidates: list[dict[str, Any]]
    history: list[dict[str, Any]]
    created_at: str
    updated_at: str


class TrainingAssessmentStartRequest(_TrainingModel):
    expected_revision: int = Field(ge=1)


class TrainingAssessmentReviewRequest(_TrainingModel):
    submission_revision: int = Field(ge=1)
    expected_review_revision: int = Field(ge=1)
    task_item_code: str = Field(min_length=1, max_length=100)
    point_id: str = Field(min_length=1, max_length=100)
    final_state: Literal["met", "not_met", "uncertain", "unreadable"]
    teacher_evidence: str = Field(min_length=1, max_length=500)
    teacher_reason: str = Field(min_length=1, max_length=500)
    learning_impact: Literal["local", "method", "unknown"] | None = None


class TrainingAssessmentActionRequest(_TrainingModel):
    operation_token: str | None = Field(default=None, pattern=r"^[0-9a-fA-F]{32}$")
    submission_revision: int = Field(ge=1)
    expected_review_revision: int = Field(ge=1)
    action: Literal["pause", "resume", "cancel", "recover", "retry"]
    reason: str = Field(min_length=1, max_length=500)

    @model_validator(mode="after")
    def require_retry_token(self):
        if self.action == "retry" and self.operation_token is None:
            raise ValueError("重试判定需要原确认的操作标识")
        return self


class TrainingEvidenceSyncRequest(_TrainingModel):
    operation_token: str = Field(pattern=r"^[0-9a-fA-F]{32}$")
    submission_revision: int = Field(ge=1)
    expected_review_revision: int = Field(ge=1)
    action: Literal["publish", "withdraw"]
    reason: str = Field(min_length=1, max_length=500)


class TrainingEvidenceReplayRequest(_TrainingModel):
    max_items: int | None = Field(default=None, ge=1, le=500)


class TrainingAssessmentOutcomeResponse(_TrainingModel):
    run_id: str = Field(pattern=r"^[0-9a-f]{64}$")
    submission_id: str = Field(pattern=r"^[0-9a-f]{64}$")
    submission_revision: int = Field(ge=1)
    status: str
    request_count: int = Field(ge=0)
    expected_question_count: int = Field(ge=0)
    expected_point_count: int = Field(ge=0)
    model_name: str | None = None
    usage: dict[str, Any]
    latency_ms: int = Field(ge=0)
    issue_codes: list[str]
    error_code: str | None = None
    questions: list[dict[str, Any]]
    review_revision: int = Field(ge=1)
    control_state: str
    workflow_status: str
    action_message: str
    attempts: list[dict[str, Any]]


class TrainingFeedbackResponse(_TrainingModel):
    schema_version: str | None = Field(default=None, exclude=True)
    feedback_id: str = Field(pattern=r"^[0-9a-f]{64}$")
    submission_id: str = Field(pattern=r"^[0-9a-f]{64}$")
    submission_revision: int = Field(ge=1)
    source_review_revision: int = Field(ge=1)
    status: Literal[
        "publication_pending",
        "partial",
        "complete",
        "withdrawn",
    ]
    student: dict[str, Any]
    summary: dict[str, Any]
    questions: list[dict[str, Any]]
    mastery_changes: list[dict[str, Any]]
    next_round: dict[str, Any]
    timeline: list[dict[str, Any]]
    safety: dict[str, bool]
    evidence_version: str = Field(pattern=r"^[0-9a-f]{64}$")


class TrainingEvidenceReplayResponse(_TrainingModel):
    examined_count: int = Field(ge=0)
    delivered_count: int = Field(ge=0)
    failed_count: int = Field(ge=0)
    feedbacks: list[dict[str, Any]]


class TrainingEvidenceReference(_TrainingModel):
    session_id: int
    session_name: str
    occurred_at: str | None = None
    question_id: str
    bank_question_id: int
    score_awarded: float
    full_score: float
    question_score_awarded: float | None = None
    question_full_score: float | None = None
    combined_group_id: str | None = None
    score_rate: float | None = None
    source_kind: Literal["current_exam", "historical_exam"] = "current_exam"
    assessment: dict[str, Any] = Field(default_factory=dict)
    deduction_reason: str = ""
    error_summary: str = ""
    secondary_errors: list[dict[str, Any]] = Field(default_factory=list)
    causes: list[dict[str, Any]] = Field(default_factory=list)


class MasteryResponseCounts(_TrainingModel):
    parts: int
    lost_parts: int
    exams: int
    failed_exams: int
    trainings: int
    failed_trainings: int


class TrainingWeakPoint(_TrainingModel):
    response_counts: MasteryResponseCounts | None = None
    target_kind: Literal["skill", "type", "knowledge", "mixed"] = "skill"
    interval_low: float | None = None
    interval_high: float | None = None
    tier: Literal["stable", "unsteady", "weak", "insufficient"] = "insufficient"
    observation_count: int = Field(default=0, ge=0)
    full_correct_count: int = Field(default=0, ge=0)
    recent_trend: str | None = None
    parameter_version: str | None = None
    tier_counts: dict[str, int] = Field(default_factory=dict)
    knowledge_key: str
    knowledge_point: str
    mastery: float | None
    score_sum: float
    full_score_sum: float
    deduction_count: int
    evidence_count: int
    effective_weight: float = Field(default=0.0, ge=0.0)
    exam_count: int
    source_question_refs: list[TrainingEvidenceReference]
    actionable_reasons: list[str]
    tag_context: dict[str, list[str]]
    error_counts: dict[str, dict[str, int]]
    hierarchy_kind: Literal["root", "child", "parent_summary"] = "root"
    parent_knowledge_key: str | None = None
    parent_knowledge_point: str | None = None
    child_knowledge_keys: list[str] = Field(default_factory=list)
    direct_evidence_count: int = Field(default=0, ge=0)
    child_evidence_count: int = Field(default=0, ge=0)
    precise_training_evidence_count: int = Field(default=0, ge=0)
    error_categories: list[str] = Field(default_factory=list)
    error_patterns: list[str] = Field(default_factory=list)
    logit_mean: float | None = None
    logit_sd: float | None = None
    difficulty_slope: float | None = None
    reference_difficulty: float | None = None
    focus_priority: Literal["priority", "stretch"] | None = None
    reason: str | None = None


class TrainingStudentProfile(_TrainingModel):
    student_id: str
    student_code: str
    student_name: str
    class_id: str
    score_rate: float | None = None
    score_rate_source: Literal["current_exam", "historical_fallback", "none"] = "none"
    historical_exam_count: int = Field(default=0, ge=0)
    historical_latest_exam_at: str | None = None
    weak_points: list[TrainingWeakPoint]


class TrainingNormalizedScope(_TrainingModel):
    mode: Literal["all", "student", "selected", "class"]
    student_ids: list[str]
    class_id: str | None = None
    class_ids: list[str] = Field(default_factory=list)
    score_rate_min: float | None = Field(default=None, ge=0.0, le=1.0)
    score_rate_max: float | None = Field(default=None, ge=0.0, le=1.0)
    include_student_ids: list[str] = Field(default_factory=list)
    exclude_student_ids: list[str] = Field(default_factory=list)
    use_historical_fallback: bool = True
    matched_student_count: int = Field(default=0, ge=0)
    scope_revision: str = Field(default="", max_length=256)
    student_score_profiles: dict[str, dict[str, Any]] = Field(default_factory=dict)


class TrainingExamSession(_TrainingModel):
    session_id: int
    session_name: str


class TrainingNormalizedExamScope(_TrainingModel):
    mode: Literal["current", "manual", "cross_exam", "semester"]
    session_ids: list[int]
    sessions: list[TrainingExamSession]
    curriculum_volume_id: str | None = None


class TrainingCoverage(_TrainingModel):
    covered_items: int
    total_items: int
    missing_items: dict[str, str]


class TrainingDiagnosisResponse(_TrainingModel):
    chapter_target_kinds: dict[str, str] = Field(default_factory=dict)
    scope: TrainingNormalizedScope
    exam_scope: TrainingNormalizedExamScope
    students: list[TrainingStudentProfile]
    group_weak_points: list[TrainingWeakPoint] = Field(default_factory=list)
    knowledge_catalog: list[dict[str, Any]] = Field(default_factory=list)
    knowledge_associations: list[dict[str, Any]] = Field(default_factory=list)
    coverage: TrainingCoverage
    confirmed_concept_ids: list[int]
    suggested_terms: list[str]
    unmapped_terms: list[str]
    warnings: list[str]
    diagnosis_identity: Literal["question_tag"]
    target_kind: Literal["skill", "type", "knowledge", "mixed"] = "skill"
    grouping: dict[str, Any] | None = None


class TrainingWeakPointSummary(_TrainingModel):
    response_counts: MasteryResponseCounts | None = None
    recent_trend: str | None = None
    target_kind: Literal["skill", "type", "knowledge", "mixed"] = "skill"
    knowledge_key: str
    knowledge_point: str
    mastery: float | None
    tier: Literal["stable", "unsteady", "weak", "insufficient"] = "insufficient"
    observation_count: int = Field(default=0, ge=0)
    full_correct_count: int = Field(default=0, ge=0)
    reference_difficulty: float | None = None
    focus_priority: Literal["priority", "stretch"] | None = None
    reason: str | None = None
    score_sum: float
    full_score_sum: float
    deduction_count: int
    evidence_count: int
    effective_weight: float = Field(default=0.0, ge=0.0)
    exam_count: int
    source_question_refs: list[TrainingEvidenceReference]
    parent_knowledge_key: str | None = None
    direct_evidence_count: int = Field(default=0, ge=0)
    child_evidence_count: int = Field(default=0, ge=0)
    precise_training_evidence_count: int = Field(default=0, ge=0)


class TrainingStudentSummary(TrainingStudentProfile):
    weak_points: list[TrainingWeakPointSummary]


class TrainingDiagnosisSummaryResponse(TrainingDiagnosisResponse):
    include_student_detail: Literal[False] = False
    students: list[TrainingStudentSummary]
    group_weak_points: list[TrainingWeakPointSummary] = Field(default_factory=list)


class TrainingDisplayWeakPoint(_TrainingModel):
    knowledge_key: str
    knowledge_point: str
    mastery: float | None
    tier: Literal["stable", "unsteady", "weak", "insufficient"] = "insufficient"
    observation_count: int = Field(default=0, ge=0)
    evidence_count: int = Field(ge=0)
    parent_knowledge_key: str | None = None
    source_reference_count: int = Field(ge=0)


class TrainingDisplayCatalogNode(_TrainingModel):
    knowledge_key: str
    knowledge_point: str
    parent_knowledge_key: str | None = None
    node_kind: Literal["chapter", "section", "topic", "skill", "type"] | None = None


class TrainingDisplayStudent(TrainingStudentProfile):
    weak_points: list[TrainingDisplayWeakPoint]


class TrainingDisplayDiagnosisResponse(TrainingDiagnosisResponse):
    response_mode: Literal["display"] = "display"
    students: list[TrainingDisplayStudent]
    group_weak_points: list[TrainingDisplayWeakPoint] = Field(default_factory=list)
    knowledge_catalog: list[TrainingDisplayCatalogNode] = Field(default_factory=list)


class TrainingPaperEvidenceReference(_TrainingModel):
    session_id: int
    session_name: str
    question_id: str
    bank_question_id: int
    score_awarded: float
    full_score: float
    source_kind: Literal["current_exam", "historical_exam"] = "current_exam"


class TrainingPaperWeakPoint(_TrainingModel):
    knowledge_key: str
    knowledge_point: str
    source_question_refs: list[TrainingPaperEvidenceReference]


class TrainingPaperStudent(_TrainingModel):
    student_id: str
    weak_points: list[TrainingPaperWeakPoint]


class TrainingPaperCatalogNode(_TrainingModel):
    knowledge_key: str
    knowledge_point: str
    node_kind: Literal["chapter", "section", "topic", "skill", "type"] | None = None


class TrainingPaperDiagnosisResponse(TrainingDiagnosisResponse):
    """出卷页只读字段：训练目标标签、学生弱项键名与原题失分引用。"""
    response_mode: Literal["paper"] = "paper"
    students: list[TrainingPaperStudent]
    group_weak_points: list[TrainingPaperWeakPoint] = Field(default_factory=list)
    knowledge_catalog: list[TrainingPaperCatalogNode] = Field(default_factory=list)


class TrainingDisplayPointMetadata(_TrainingModel):
    knowledge_key: str
    knowledge_point: str
    parent_knowledge_key: str | None = None


TrainingDisplayPointIndex = Annotated[int, Field(strict=True, ge=0)]
TrainingDisplayCount = Annotated[int, Field(strict=True, ge=0)]
TrainingDisplayMastery = Annotated[float, Field(strict=True, ge=0.0, le=1.0, allow_inf_nan=False)]
TrainingDisplayPointValues = tuple[
    TrainingDisplayPointIndex,
    TrainingDisplayMastery | None,
    Literal["stable", "unsteady", "weak", "insufficient"],
    TrainingDisplayCount,
    TrainingDisplayCount,
    TrainingDisplayCount,
]


class TrainingDisplaySharedStudent(TrainingStudentProfile):
    weak_points: list[TrainingDisplayPointValues]


class TrainingDisplaySharedDiagnosisResponse(TrainingDisplayDiagnosisResponse):
    response_mode: Literal["display_shared"] = "display_shared"
    students: list[TrainingDisplaySharedStudent]
    group_weak_points: list[TrainingDisplayPointValues] = Field(default_factory=list)
    weak_point_catalog: list[TrainingDisplayPointMetadata] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_point_indices(self):
        size = len(self.weak_point_catalog)
        point_lists = [self.group_weak_points, *(student.weak_points for student in self.students)]
        if any(point[0] >= size for points in point_lists for point in points):
            raise ValueError("display point index is outside the shared catalog")
        return self


class TrainingOverviewDistribution(_TrainingModel):
    weak: int = Field(ge=0)
    unsteady: int = Field(ge=0)
    stable: int = Field(ge=0)
    insufficient: int = Field(ge=0)


class TrainingOverviewNodeStudent(_TrainingModel):
    response_counts: MasteryResponseCounts | None = None
    interval_low: float | None = None
    interval_high: float | None = None
    tier: Literal["stable", "unsteady", "weak", "insufficient"] = "insufficient"
    observation_count: int = Field(default=0, ge=0)
    full_correct_count: int = Field(default=0, ge=0)
    recent_trend: str | None = None
    parameter_version: str | None = None
    tier_counts: dict[str, int] = Field(default_factory=dict)
    reference_difficulty: float | None = None
    focus_priority: Literal["priority", "stretch"] | None = None
    reason: str | None = None
    student_id: str
    mastery: float


class TrainingOverviewExamQuestion(_TrainingModel):
    session_id: int = Field(ge=1)
    session_name: str = ""
    question_label: str = ""
    class_rate: float | None = None
    bank_question_id: int = Field(default=0, ge=0)


class TrainingOverviewTypicalQuestion(TrainingOverviewExamQuestion):
    bank_question_id: int = Field(ge=0)


class TrainingOverviewNode(_TrainingModel):
    target_kind: Literal["skill", "type", "knowledge", "mixed"] = "skill"
    definition: str = ""
    in_volume: bool = True
    group_interval_low: float | None = None
    group_interval_high: float | None = None
    knowledge_key: str
    display_name: str
    kind: Literal["chapter", "section", "topic", "skill", "type"]
    chapter_key: str
    section_key: str
    group_mastery: float | None = None
    reference_difficulty: float | None = Field(default=None, ge=3.0, le=6.0)
    exam_session_count: int | None = Field(default=None, ge=0)
    tier: str = "insufficient"
    evidence_student_count: int = Field(ge=0)
    distribution: TrainingOverviewDistribution
    students: list[TrainingOverviewNodeStudent]
    typical_question: TrainingOverviewTypicalQuestion | None = None
    other_questions: list[TrainingOverviewExamQuestion] = Field(default_factory=list)


class TrainingOverviewTierCounts(_TrainingModel):
    weak: int = Field(ge=0)
    unsteady: int = Field(ge=0)
    stable: int = Field(ge=0)
    insufficient: int = Field(ge=0)
    evidence: int = Field(ge=0)


class TrainingOverviewExamPosition(_TrainingModel):
    session_id: int = Field(ge=1)
    status: Literal["taken", "absent", "missing"]
    score: float | None = None
    full_score: float | None = None
    percentile: float | None = Field(default=None, ge=0.0, le=1.0)
    rank: int | None = Field(default=None, ge=1)
    participant_count: int | None = Field(default=None, ge=0)


class TrainingOverviewStanding(_TrainingModel):
    exam_count: int = Field(default=0, ge=0)
    percentile: float | None = Field(default=None, ge=0.0, le=1.0)
    tier: Literal["top", "upper", "lower", "support"] | None = None
    rank: int | None = Field(default=None, ge=1)
    ranked_count: int = Field(default=0, ge=0)
    swing: float | None = Field(default=None, ge=0.0, le=1.0)
    trend: float | None = Field(default=None, ge=-1.0, le=1.0)


class TrainingOverviewStandings(_TrainingModel):
    semester: TrainingOverviewStanding | None = None
    recent: TrainingOverviewStanding | None = None


class TrainingOverviewStudent(_TrainingModel):
    student_id: str
    student_code: str
    student_name: str
    class_id: str
    score_rate: float | None = None
    score_rate_source: Literal["current_exam", "historical_fallback", "none"] = "none"
    topics: TrainingOverviewTierCounts
    skills: TrainingOverviewTierCounts
    types: TrainingOverviewTierCounts | None = None
    exam_positions: list[TrainingOverviewExamPosition] = Field(default_factory=list)
    standing: TrainingOverviewStandings = Field(
        default_factory=TrainingOverviewStandings
    )


class TrainingOverviewPriorityCounts(_TrainingModel):
    weak: int = Field(ge=0)
    unsteady: int = Field(ge=0)


class TrainingOverviewSummary(_TrainingModel):
    target_count: int = Field(default=0, ge=0)
    student_count: int = Field(ge=0)
    evidence_student_count: int = Field(ge=0)
    exam_student_count: int = Field(ge=0)
    exam_score_rate: float | None = None
    topic_count: int = Field(ge=0)
    skill_count: int = Field(ge=0)
    weak_topic_count: int = Field(ge=0)
    weak_skill_count: int = Field(ge=0)
    type_count: int = Field(default=0, ge=0)
    weak_type_count: int = Field(default=0, ge=0)
    priority_counts_by_target: dict[str, TrainingOverviewPriorityCounts] = Field(default_factory=dict)


class TrainingOverviewAssociation(_TrainingModel):
    topic_key: str
    skill_key: str
    question_count: int = Field(ge=0)
    same_part_question_count: int = Field(ge=0)
    basis: Literal["same_part", "question_cooccurrence"]


class TrainingOverviewResponse(_TrainingModel):
    chapter_target_kinds: dict[str, str] = Field(default_factory=dict)
    associations: list[TrainingOverviewAssociation] = Field(default_factory=list)
    target_kind: Literal["skill", "type", "knowledge", "mixed"] = "skill"
    scope: TrainingNormalizedScope
    exam_scope: TrainingNormalizedExamScope
    warnings: list[str]
    nodes: list[TrainingOverviewNode]
    students: list[TrainingOverviewStudent]
    summary: TrainingOverviewSummary


class KeyStepRepeatedStudent(_TrainingModel):
    student_id: str
    student_name: str
    fails: int = Field(ge=0)


class KeyStepTypeQuestion(_TrainingModel):
    session_id: int = Field(ge=1)
    session_name: str
    parent_label: str
    sub_count: int = Field(ge=1)


class KeyStepTypeStat(_TrainingModel):
    key: str
    name: str
    independent: int = Field(ge=0)
    observed: int = Field(ge=0)
    rate: float = Field(ge=0, le=1)
    common: bool = False
    repeated_students: list[KeyStepRepeatedStudent] = Field(default_factory=list)
    questions: list[KeyStepTypeQuestion] = Field(default_factory=list)


class KeyStepTypeChainNode(_TrainingModel):
    id: int = Field(ge=0)
    key: str
    name: str
    parent: int | None = Field(default=None, ge=0)
    n: int | None = Field(default=None, ge=1)
    col: int = Field(ge=0)
    row: float = Field(ge=0)
    earlier: bool
    failed: int = Field(ge=0)
    observed: int = Field(ge=1)
    students: list[str]


class KeyStepTypeChains(_TrainingModel):
    earlier_cols: int = Field(ge=0)
    cols: int = Field(ge=1)
    rows: float = Field(ge=0)
    observed: int = Field(ge=1)
    nodes: list[KeyStepTypeChainNode]


class StepAttempt(_TrainingModel):
    session_id: int | None
    question_id: str
    occurred_at: str
    lost: bool
    type_keys: list[str]
    pages: list[tuple[str, str]]


class StepMastery(_TrainingModel):
    key: str
    name: str
    volume: int
    chapter: str
    status: Literal["repeated", "multiple", "single", "improved", "consistent", "observed"]
    activities: int
    failed: int
    losses: int
    events: list[StepAttempt]


class TrainingKeyStepTypeStatsResponse(_TrainingModel):
    step_mastery: dict[str, list[StepMastery]] = Field(default_factory=dict)
    trace: dict = Field(default_factory=dict)
    types: dict[str, list[KeyStepTypeStat]] = Field(default_factory=dict)
    chains: dict[str, KeyStepTypeChains] = Field(default_factory=dict)
    student_stuck_counts: dict[str, int] = Field(default_factory=dict)


class TrainingDraftKeyStepMatch(_TrainingModel):
    key: str
    name: str


class TrainingDraftKeyStepMatchesResponse(_TrainingModel):
    students: dict[str, dict[str, list[TrainingDraftKeyStepMatch]]] = Field(default_factory=dict)


__all__ = [
    "PersonalizedPaperBatchCreateRequest",
    "PersonalizedPaperBatchResponse",
    "PersonalizedPaperCreateRequest",
    "PersonalizedPaperInstanceListResponse",
    "PersonalizedPaperInstanceResponse",
    "PersonalizedRecommendationCreateRequest",
    "PersonalizedRecommendationDraftResponse",
    "PersonalizedRecommendationEditRequest",
    "TrainingDiagnosisRequest",
    "TrainingDiagnosisResponse",
    "TrainingDraftKeyStepMatchesResponse",
    "TrainingKeyStepTypeStatsResponse",
    "TrainingExamScopeRequest",
    "TrainingOverviewRequest",
    "TrainingOverviewResponse",
    "TrainingScopeRequest",
]
