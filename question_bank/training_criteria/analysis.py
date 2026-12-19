from __future__ import annotations

import base64
import copy
import hashlib
import json
import logging
import math
import re
import sqlite3
import threading
import unicodedata
import xml.etree.ElementTree as ET
from collections import OrderedDict
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
from concurrent.futures import Future, ThreadPoolExecutor, as_completed
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from dataclasses import fields as dataclass_fields
from dataclasses import replace as dataclass_replace
from typing import Any, Literal, Protocol

from backend.llm.errors import LLMRequestDeferred, classify_transport_error
from integration.result_cache import ResultCache
from question_bank.models.tag_schema import (
    MAX_ABILITY_TAGS,
    PART_CONTEXT_KINDS,
    PART_FEATURE_ORDER,
    PART_FEATURE_RANGES,
    PART_FEATURES_MAX_PARTS,
    PREDICTED_PATTERN_MAX,
    PREDICTED_TRIGGER_KINDS,
    TagAnalysis,
    TaggingContext,
    predicted_pattern_categories,
    valid_predicted_pattern_name,
)
from question_bank.parsers.type_detector import (
    ESSAY_SUBTYPES,
    QUESTION_TYPES,
    SourceQuestionTask,
    source_question_tasks,
    stored_essay_subtypes,
    subq_mark_labels,
)
from question_bank.parsers.paper_markup import strip_inline_html
from question_bank.parsers.paper_numbering import MAIN_QUESTION_MARKER
from question_bank.question_types import is_type_key
from question_bank.services.question_progress import BEYOND_VOLUME_FIELD, normalize_beyond_volume, volume_ids
from question_bank.solution_evidence.contracts import QuestionSolutionEvidence
from question_bank.solution_evidence.normalization import SourceTaskContractError, model_question_id
from question_bank.taxonomy.snapshot import QuestionTaxonomySnapshot

AnalysisProjection = Literal["both", "tag", "training_criteria"]
CriterionSchemaVersion = Literal[
    "training-criteria-draft-v1",
    "judgment-points-v1",
]
JUDGMENT_POINTS_SCHEMA: CriterionSchemaVersion = "judgment-points-v1"
LEGACY_CRITERIA_SCHEMA: CriterionSchemaVersion = "training-criteria-draft-v1"
ObjectiveResponseShape = Literal[
    "single_choice",
    "single_blank",
    "multiple_blank",
    "unknown",
]
AnalysisProgressCallback = Callable[[Mapping[str, Any]], None]
ProjectionStatus = Literal[
    "pending",
    "succeeded",
    "failed",
    "cancelled",
    "not_requested",
]
_PROJECTIONS = ("tag", "training_criteria")
_POINT_ID = re.compile(r"^[a-z][a-z0-9_-]{1,63}$")
# 题型封闭枚举到本地题组的映射，与 QuestionAnalysisInput.question_type_group
# 的判词规则保持一致（多选题按单选客观形态处理）。
_QUESTION_TYPE_GROUPS = {
    "选择题": "single_choice",
    "多选题": "single_choice",
    "填空题": "fill_blank",
    "解答题": "calculation",
}
# 解答题子类标签值到本地题组的映射（证明/画图保持单题成批分析）。
_ESSAY_SUBTYPE_GROUPS = {
    "画图": "construction",
    "计算": "calculation",
    "证明": "proof",
}
_BANNED_SCORE_KEYS = frozenset(
    {
        "score",
        "max_score",
        "min_score",
        "step_score",
        "total_score",
        "points_awarded",
        "score_awarded",
        "full_score",
    }
)


def _numbered_part_labels(text: object, *, include_material: bool = True) -> tuple[str, ...]:
    """Keep numeric-only labels stable for supported stored analysis hashes."""
    ordered = subq_mark_labels(text, include_material=include_material)
    if len(ordered) < 2:
        return ()
    expected = tuple(str(index) for index in range(1, len(ordered) + 1))
    return ordered if ordered == expected else ()


class AnalysisConflictError(RuntimeError):
    pass


class AnalysisRecoveryError(RuntimeError):
    def __init__(self, message: str, *, category: str = "outcome_unknown") -> None:
        super().__init__(message)
        self.category = category


class ProjectionValidationError(ValueError):
    response: GatewayBatchResponse | None = None


class _AnalysisFieldsMismatch(ProjectionValidationError):
    def __init__(self, path: str, missing: Sequence[str], extra: Sequence[str]) -> None:
        prefix = f"{path}." if path else ""
        self.missing_paths = tuple(prefix + name for name in missing)
        self.extra_paths = tuple(prefix + name for name in extra)
        details = []
        if self.missing_paths:
            details.append(f"缺少必填字段 {', '.join(self.missing_paths)}")
        if self.extra_paths:
            details.append(f"多出字段 {', '.join(self.extra_paths)}")
        super().__init__("；".join(details))


class _InvalidAnalysisValues(ProjectionValidationError):
    def __init__(self, problems: Mapping[str, str]) -> None:
        self.paths = tuple(path for path in problems if path and path != "question_id")
        super().__init__("；".join(problems.values()))


class GatewayResponseParseError(ValueError):
    """A physical model response arrived but its payload was unusable."""

    def __init__(
        self,
        message: str,
        *,
        raw_text: str = "",
        response: GatewayBatchResponse | None = None,
    ) -> None:
        super().__init__(message)
        # Raw model output kept for repair-feedback retries; the caller must
        # treat it as untrusted model text and never as local instructions.
        self.raw_text = str(raw_text or "")
        self.response = response


class TaxonomyProjectionReviewRequired(ValueError):
    """The scoring payload is usable but its tag projection needs a teacher."""

    pass


@dataclass(frozen=True, slots=True)
class _ProjectionFailure:
    detail: str
    category: str


def _projection_failure(exc: BaseException, validation_category: str) -> _ProjectionFailure:
    if isinstance(exc, SourceTaskContractError):
        category = "source_task_contract"
    elif isinstance(exc, AnalysisRecoveryError):
        category = exc.category
    elif isinstance(exc, (ValueError, TypeError)):
        category = validation_category
    else:
        # Persistence failures cannot be corrected by another model response.
        category = 'local_storage'
    return _ProjectionFailure(_projection_error_detail(exc), category)


@dataclass(frozen=True, slots=True)
class QuestionAnalysisImage:
    role: Literal["question", "answer"]
    mime_type: str
    content: bytes
    sha256: str = field(init=False)

    def __post_init__(self) -> None:
        payload = bytes(self.content)
        mime = str(self.mime_type or "").strip().casefold()
        if self.role not in {"question", "answer"}:
            raise ValueError("image role is invalid")
        if mime not in {
            "image/jpeg",
            "image/png",
            "image/webp",
            "image/gif",
        }:
            raise ValueError("image mime type is unsupported")
        if not payload:
            raise ValueError("image content must not be empty")
        if len(payload) > 20 * 1024 * 1024:
            raise ValueError("image content exceeds the per-image limit")
        object.__setattr__(self, "content", payload)
        object.__setattr__(self, "mime_type", mime)
        object.__setattr__(
            self,
            "sha256",
            hashlib.sha256(payload).hexdigest(),
        )

    def data_url(self) -> str:
        encoded = base64.b64encode(self.content).decode("ascii")
        return f"data:{self.mime_type};base64,{encoded}"


@dataclass(frozen=True, slots=True)
class QuestionAnalysisInput:
    question_id: int
    tagging_context: TaggingContext
    question_type_confirmed: bool = False
    rich_question_blocks: tuple[Mapping[str, Any], ...] = ()
    rich_answer_blocks: tuple[Mapping[str, Any], ...] = ()
    word_question_blocks: tuple[Mapping[str, Any], ...] = ()
    word_answer_blocks: tuple[Mapping[str, Any], ...] = ()
    images: tuple[QuestionAnalysisImage, ...] = ()
    taxonomy_contract: QuestionTaxonomySnapshot | Mapping[str, Any] = field(
        default_factory=dict
    )
    reference_solution: Mapping[str, Any] = field(default_factory=dict)
    repair_context: Mapping[str, Any] = field(default_factory=dict)
    semantic_source: str = "text"
    answer_semantic_source: Literal["text", "images"] = "text"
    # None denotes a bank question. An empty string denotes an exam source without a printed category.
    exam_source_type: str | None = None
    # Local duplicate evidence only. Neither participates in paid input identity or transport.
    original_pdf_answer_crop: str = field(default="", compare=False, repr=False)
    pdf_answer_cell: tuple[float, ...] = field(default=(), compare=False, repr=False)

    def __post_init__(self) -> None:
        if self.semantic_source not in {"text", "images"}:
            raise ValueError("question semantic source is invalid")
        if self.semantic_source == "images" and not any(image.role == "question" for image in self.images):
            raise ValueError("PDF 题目缺少题干裁图，不能用识别文字代替完整题面分析")
        if isinstance(self.question_id, bool) or int(self.question_id) <= 0:
            raise ValueError("question_id must be positive")
        if not str(self.tagging_context.question_text or "").strip():
            raise ValueError("question text must not be empty")
        object.__setattr__(self, "question_id", int(self.question_id))
        object.__setattr__(
            self,
            "question_type_confirmed",
            self.question_type_confirmed is True,
        )
        object.__setattr__(
            self,
            "rich_question_blocks",
            tuple(dict(item) for item in self.rich_question_blocks),
        )
        object.__setattr__(
            self,
            "rich_answer_blocks",
            tuple(dict(item) for item in self.rich_answer_blocks),
        )
        object.__setattr__(
            self,
            "word_question_blocks",
            tuple(dict(item) for item in self.word_question_blocks),
        )
        object.__setattr__(
            self,
            "word_answer_blocks",
            tuple(dict(item) for item in self.word_answer_blocks),
        )
        object.__setattr__(self, "images", tuple(self.images))
        object.__setattr__(
            self,
            "taxonomy_contract",
            QuestionTaxonomySnapshot.capture(
                self.question_id,
                _question_type_candidate_contract(QuestionTaxonomySnapshot.capture(
                    self.question_id, self.taxonomy_contract,
                )),
            ),
        )
        reference_solution = dict(self.reference_solution)
        if reference_solution:
            required = {
                "text", "source_segments", "rich_blocks", "trust_level", "source_kind"
            }
            if set(reference_solution) != required or reference_solution.get(
                "trust_level"
            ) not in {"teacher_confirmed", "source_extracted", "absent"}:
                raise ValueError("reference_solution fields are invalid")
        object.__setattr__(self, "reference_solution", reference_solution)
        repair_context = dict(self.repair_context)
        if repair_context:
            required_fields = {
                "mode",
                "validation_error",
                "previous_result",
            }
            optional_fields = {
                "attempt",
                "failure_signature",
                "validation_issues",
                "immutable_fields",
                "allowed_changes",
                "scopes",
            }
            if not required_fields.issubset(repair_context) or not set(
                repair_context
            ).issubset(required_fields | optional_fields):
                raise ValueError("repair_context fields are invalid")
            if repair_context.get("mode") != "repair_previous_rejected_result":
                raise ValueError("repair_context mode is invalid")
            validation_error = str(
                repair_context.get("validation_error") or ""
            ).strip()
            previous_result = repair_context.get("previous_result")
            if not validation_error or not isinstance(previous_result, Mapping):
                raise ValueError("repair_context is incomplete")
            issues = repair_context.get("validation_issues", [])
            if not isinstance(issues, list) or len(issues) > 20 or any(
                not isinstance(item, Mapping) for item in issues
            ):
                raise ValueError("repair_context validation_issues are invalid")
            if "attempt" in repair_context:
                attempt = repair_context.get("attempt")
                if isinstance(attempt, bool) or not isinstance(attempt, int) or not 1 <= attempt <= 3:
                    raise ValueError("repair_context attempt is invalid")
            if "failure_signature" in repair_context:
                signature = str(repair_context.get("failure_signature") or "")
                if not re.fullmatch(r"[0-9a-f]{64}", signature):
                    raise ValueError("repair_context failure_signature is invalid")
            for field_name in ("immutable_fields", "allowed_changes", "scopes"):
                values = repair_context.get(field_name, [])
                limited = field_name != "allowed_changes" or not repair_context.get("scopes")
                if not isinstance(values, list) or (limited and len(values) > 20) or any(
                    not str(item or "").strip() for item in values
                ):
                    raise ValueError(f"repair_context {field_name} is invalid")
            serialized = json.dumps(
                repair_context,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            )
            # Scoped feedback uses one already received question result. Keep
            # its structured contents intact, including long answers.
            if not repair_context.get("scopes") and len(serialized) > 60_000:
                raise ValueError("repair_context exceeds the size limit")
            repair_context = json.loads(serialized)
        object.__setattr__(self, "repair_context", repair_context)

    @property
    def has_required_images(self) -> bool:
        if not self.tagging_context.has_images:
            return True
        return any(image.role == "question" for image in self.images)

    @property
    def taxonomy_snapshot(self) -> QuestionTaxonomySnapshot:
        snapshot = self.taxonomy_contract
        if not isinstance(snapshot, QuestionTaxonomySnapshot):
            raise RuntimeError("question taxonomy snapshot was not captured")
        return snapshot

    @property
    def source_content_hash(self) -> str:
        return question_content_hash(self)

    @property
    def criterion_source_content_hash(self) -> str:
        return question_content_hash(self)

    @property
    def source_tasks(self) -> tuple[SourceQuestionTask, ...]:
        if self.exam_source_type is not None or self.semantic_source == "images":
            return ()
        return source_question_tasks(self.tagging_context.question_text)

    @property
    def explicit_part_labels(self) -> tuple[str, ...]:
        tasks = self.source_tasks
        if tasks and all(task.label for task in tasks):
            return tuple(task.label for task in tasks)
        return ()

    @property
    def question_type_group(self) -> str:
        subtypes = stored_essay_subtypes(self.tagging_context.existing_tags_by_dimension)
        if subtypes:
            return _ESSAY_SUBTYPE_GROUPS[subtypes[0]]
        source_type = (self.exam_source_type if self.exam_source_type is not None
                       and not self.question_type_confirmed else self.tagging_context.question_type)
        value = str(source_type or "").casefold()
        text = str(self.tagging_context.question_text or "")
        if any(token in value for token in ("证明", "proof")):
            return "proof"
        if any(token in value for token in ("作图", "画图", "construction")):
            return "construction"
        if any(token in value for token in ("选择", "choice")):
            return "single_choice"
        if any(token in value for token in ("填空", "fill")):
            return "fill_blank"
        if any(token in value for token in ("计算", "解答", "calculation")):
            return "calculation"
        if self.exam_source_type is not None:
            return "calculation"
        if "证明" in text:
            return "proof"
        if "作图" in text:
            return "construction"
        return "calculation"

    def with_question_type(self, question_type: str) -> QuestionAnalysisInput:
        return dataclass_replace(self, tagging_context=dataclass_replace(
            self.tagging_context, question_type=question_type,
        ))

    @property
    def objective_response_shape(self) -> ObjectiveResponseShape:
        """Return only objective response facts that are safe to enforce locally."""

        return self.objective_response_shape_for(self.question_type_group)

    def objective_response_shape_for(
        self,
        question_type_group: str,
    ) -> ObjectiveResponseShape:
        """按给定题组推导客观作答形态（题型建议被采纳时使用真实题组）。"""

        if self.exam_source_type is not None or self.explicit_part_labels:
            return "unknown"
        if not str(self.tagging_context.answer_text or "").strip():
            return "unknown"
        if question_type_group == "single_choice":
            return "single_choice"
        if question_type_group != "fill_blank":
            return "unknown"
        text = str(self.tagging_context.question_text or "")
        named = re.findall(r"第[一二三四五六七八九十\d]+空", text)
        underscores = re.findall(r"_{2,}|＿{2,}|　{2,}", text)
        empty_brackets = re.findall(r"[（(]\s*[）)]", text)
        blank_count = max(len(named), len(underscores) + len(empty_brackets), 1)
        return "single_blank" if blank_count == 1 else "multiple_blank"

    def exam_reference_answer(self) -> str:
        if self.answer_semantic_source != "text" or any(i.role == "answer" for i in self.images):
            return ""
        segments = self.reference_solution.get("source_segments") or ()
        answers = [str(segment.get("text") or "") for segment in segments if segment.get("kind") == "answer"]
        if len(answers) != 1:
            return ""
        answer = strip_inline_html(answers[0]).strip()
        numbered = MAIN_QUESTION_MARKER.match(answer)
        if numbered and (numbered.group("number").lstrip("0")
                         == self.tagging_context.question_number.lstrip("Qq0")):
            answer = answer[numbered.end():].lstrip()
        answer = re.sub(r"^(?:【答案】|答案\s*[:：])\s*", "", answer)
        answer = re.split(r"【(?:解析|分析|解答|详解|点评|点睛)】", answer, maxsplit=1)[0]
        return answer.strip().rstrip("。．").strip()

    def clear_exam_result(self) -> str:
        """Read one explicit answer for an exam question with a known response shape."""
        repair = self.repair_context
        previous = repair.get("previous_result") or {}
        repairing_result = repair.get("allowed_changes") and "solution_evidence" not in previous
        if self.exam_source_type is None or (repair and not repairing_result) or self.semantic_source != "text":
            return ""
        stem = strip_inline_html(self.tagging_context.question_text)
        if subq_mark_labels(stem) or re.search(r"证明|说明理由|写出.{0,8}过程|尺规作图", stem):
            return ""
        answer = self.exam_reference_answer()
        if self.question_type_group == "single_choice":
            if re.search(r"多项选择|不定项|multiple|多选", self.tagging_context.question_type + stem):
                return ""
            option = unicodedata.normalize("NFKC", answer).upper()
            return option if re.fullmatch(r"[A-D]", option) else ""
        if self.question_type_group != "fill_blank":
            return ""
        if len(re.findall(r"_{2,}|＿{2,}|　{2,}|[（(]\s*[）)]", stem)) != 1:
            return ""
        if (len(answer) <= 100 and re.fullmatch(r"[\w\s$\\{}().+\-−×÷/^=√π<>≤≥|]+", answer)
                and re.search(r"\d|[a-zA-Zπ]", answer) and not re.search(r"[\u3400-\u9fff\n]", answer)):
            return answer
        return ""


@dataclass(frozen=True, slots=True)
class QuestionTypeSuggestion:
    """联合分析返回的题型建议；只是候选，教师确认题型始终优先。

    essay_subtype 是独立保存的解答题子类建议（画图、计算、证明）。
    """

    question_type: str
    reason: str = ""
    essay_subtype: str | None = None

    @classmethod
    def from_dict(cls, payload: object) -> QuestionTypeSuggestion:
        if not isinstance(payload, Mapping):
            raise ProjectionValidationError("question type suggestion is invalid")
        value = str(payload.get("question_type") or "").strip()
        if value not in QUESTION_TYPES:
            raise ProjectionValidationError(
                "question type suggestion is not a supported type"
            )
        subtype = str(payload.get("essay_subtype") or "").strip() or None
        if subtype is not None and (
            subtype not in ESSAY_SUBTYPES or value != "解答题"
        ):
            raise ProjectionValidationError(
                "essay subtype suggestion is not a supported subtype"
            )
        return cls(
            question_type=value,
            reason=str(payload.get("reason") or "").strip(),
            essay_subtype=subtype,
        )

    @property
    def question_type_group(self) -> str:
        group = _QUESTION_TYPE_GROUPS[self.question_type]
        if self.essay_subtype is not None:
            return _ESSAY_SUBTYPE_GROUPS[self.essay_subtype]
        return group

    def to_dict(self) -> dict[str, Any]:
        return {
            "question_type": self.question_type,
            "reason": self.reason,
            "essay_subtype": self.essay_subtype,
        }


@dataclass(frozen=True, slots=True)
class QuestionAnalysisWorkItem:
    """One question and the projections still required by its caller.

    Callers describe the missing outcomes; the analysis module owns grouping,
    operation identities, progress aggregation, persistence, and audit merging.
    """

    question: QuestionAnalysisInput
    analyze_tag: bool = True
    analyze_solution_evidence: bool = True
    publish_saved_criterion: bool = False
    tag_persistence: Literal["full", "question_types"] = "full"

    def __post_init__(self) -> None:
        if self.tag_persistence not in {"full", "question_types"}:
            raise ValueError("unknown tag persistence mode")
        if self.tag_persistence == "question_types" and (
            not self.analyze_tag or self.analyze_solution_evidence or self.publish_saved_criterion
        ):
            raise ValueError("question type repair must request only the tag projection")
        if not isinstance(self.question, QuestionAnalysisInput):
            raise TypeError("question must be a QuestionAnalysisInput")
        if not (
            self.analyze_tag
            or self.analyze_solution_evidence
            or self.publish_saved_criterion
        ):
            raise ValueError("analysis work item must request at least one outcome")

    @property
    def projection(self) -> AnalysisProjection | None:
        if self.analyze_tag and self.analyze_solution_evidence:
            return "both"
        if self.analyze_tag:
            return "tag"
        if self.analyze_solution_evidence:
            return "training_criteria"
        return None


@dataclass(frozen=True, slots=True)
class TrainingCriterionPoint:
    point_id: str
    target: str
    observable_evidence: str
    equivalent_rules: tuple[str, ...] = ()
    counterexamples: tuple[str, ...] = ()
    depends_on: tuple[str, ...] = ()
    answer_kind: Literal["fixed", "conditions"] = "fixed"

    @classmethod
    def from_dict(cls, payload: Mapping[str, Any]) -> TrainingCriterionPoint:
        _reject_score_fields(payload)
        point_id = str(payload.get("point_id") or "").strip().casefold()
        target = str(payload.get("target") or "").strip()
        evidence = str(payload.get("observable_evidence") or "").strip()
        if not _POINT_ID.fullmatch(point_id):
            raise ProjectionValidationError("point_id is invalid")
        if not target or not evidence:
            raise ProjectionValidationError(
                "criterion target and observable evidence are required"
            )
        answer_kind = payload.get("answer_kind", "fixed")
        if answer_kind not in {"fixed", "conditions"}:
            raise ProjectionValidationError("answer_kind is invalid")
        raw_depends = payload.get("depends_on")
        if raw_depends is None:
            depends_on: tuple[str, ...] = ()
        elif not isinstance(raw_depends, list) or not all(
            isinstance(item, str) for item in raw_depends
        ):
            raise ProjectionValidationError("depends_on must be an array of identifiers")
        else:
            depends_on = _text_tuple(
                [str(item).strip().casefold() for item in raw_depends]
            )
        if any(not _POINT_ID.fullmatch(item) for item in depends_on):
            raise ProjectionValidationError("depends_on contains an invalid point_id")
        if len(depends_on) != len(set(depends_on)):
            raise ProjectionValidationError("depends_on contains a duplicated point_id")
        return cls(
            point_id=point_id,
            target=target,
            observable_evidence=evidence,
            equivalent_rules=_text_tuple(payload.get("equivalent_rules")),
            counterexamples=_text_tuple(payload.get("counterexamples")),
            depends_on=depends_on,
            answer_kind=answer_kind,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            **({"answer_kind": "conditions"} if self.answer_kind == "conditions" else {}),
            "point_id": self.point_id,
            "target": self.target,
            "observable_evidence": self.observable_evidence,
            "equivalent_rules": list(self.equivalent_rules),
            "counterexamples": list(self.counterexamples),
            "depends_on": list(self.depends_on),
        }


@dataclass(frozen=True, slots=True)
class TrainingCriteriaDraft:
    schema_version: CriterionSchemaVersion
    question_id: int
    source_content_hash: str
    question_type: str
    points: tuple[TrainingCriterionPoint, ...]
    auxiliary_rules: tuple[str, ...]
    rationale: str
    confidence: float
    source_kind: Literal["combined_model", "confirmed_rubric_adapter"]
    embedded_evidence_json: str = ""

    @classmethod
    def from_model_dict(
        cls,
        payload: Mapping[str, Any],
        *,
        question: QuestionAnalysisInput,
    ) -> TrainingCriteriaDraft:
        _reject_score_fields(payload)
        schema = str(payload.get("schema_version") or "")
        if schema not in {LEGACY_CRITERIA_SCHEMA, JUDGMENT_POINTS_SCHEMA}:
            raise ProjectionValidationError(
                "training criteria schema version is invalid"
            )
        raw_points = payload.get("points")
        if not isinstance(raw_points, list) or not raw_points:
            raise ProjectionValidationError(
                "training criteria must contain at least one point"
            )
        points = tuple(
            TrainingCriterionPoint.from_dict(item)
            for item in raw_points
            if isinstance(item, Mapping)
        )
        if len(points) != len(raw_points):
            raise ProjectionValidationError("criterion point is invalid")
        if len({point.point_id for point in points}) != len(points):
            raise ProjectionValidationError("criterion point_id is duplicated")
        known_ids = {point.point_id for point in points}
        for point in points:
            if any(item not in known_ids for item in point.depends_on):
                raise ProjectionValidationError(
                    "depends_on references an unknown point_id"
                )
        raw_question_id = payload.get("question_id", question.question_id)
        if int(raw_question_id) != question.question_id:
            raise ProjectionValidationError(
                "training criteria question_id does not match"
            )
        confidence = float(payload.get("confidence", 0.0))
        if not math.isfinite(confidence) or not 0.0 <= confidence <= 1.0:
            raise ProjectionValidationError(
                "training criteria confidence is invalid"
            )
        embedded = payload.get("solution_evidence")
        embedded_json = ""
        if schema == JUDGMENT_POINTS_SCHEMA and isinstance(embedded, Mapping):
            _reject_score_fields(embedded)
            embedded_json = json.dumps(
                dict(embedded),
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            )
        return cls(
            schema_version=schema,  # type: ignore[arg-type]
            question_id=question.question_id,
            source_content_hash=question.criterion_source_content_hash,
            question_type=question.question_type_group,
            points=points,
            auxiliary_rules=_text_tuple(payload.get("auxiliary_rules")),
            rationale=str(payload.get("rationale") or "").strip(),
            confidence=confidence,
            source_kind="combined_model",
            embedded_evidence_json=embedded_json,
        )

    def to_dict(self) -> dict[str, Any]:
        payload = {
            "schema_version": self.schema_version,
            "question_id": self.question_id,
            "source_content_hash": self.source_content_hash,
            "question_type": self.question_type,
            "points": [point.to_dict() for point in self.points],
            "auxiliary_rules": list(self.auxiliary_rules),
            "rationale": self.rationale,
            "confidence": self.confidence,
            "source_kind": self.source_kind,
        }
        if self.schema_version == JUDGMENT_POINTS_SCHEMA and self.embedded_evidence_json:
            payload["solution_evidence"] = json.loads(self.embedded_evidence_json)
        return payload


@dataclass(frozen=True, slots=True)
class GatewayUsage:
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0

    def __post_init__(self) -> None:
        for field_name in (
            "prompt_tokens",
            "completion_tokens",
            "total_tokens",
        ):
            value = int(getattr(self, field_name))
            if value < 0:
                raise ValueError("usage values must be nonnegative")
            object.__setattr__(self, field_name, value)


@dataclass(frozen=True, slots=True)
class GatewayBatchResponse:
    payload: Mapping[str, Any]
    model_name: str
    usage: GatewayUsage = GatewayUsage()
    latency_ms: int = 0
    output_schema: Mapping[str, Any] | None = None


@dataclass(frozen=True, slots=True)
class PlannedAnalysisBatch:
    questions: tuple[QuestionAnalysisInput, ...]
    estimated_input_tokens: int
    estimated_output_tokens: int

    @property
    def question_ids(self) -> tuple[int, ...]:
        return tuple(item.question_id for item in self.questions)

    @property
    def batch_hash(self) -> str:
        return _hash_payload(
            {
                "question_ids": self.question_ids,
                "source_hashes": [
                    item.source_content_hash for item in self.questions
                ],
                "repair_context_hashes": [
                    _hash_payload(item.repair_context)
                    if item.repair_context
                    else ""
                    for item in self.questions
                ],
                "input": self.estimated_input_tokens,
                "output": self.estimated_output_tokens,
            }
        )


class QuestionAnalysisGateway(Protocol):
    @property
    def max_parallel_requests(self) -> int:
        ...

    def analyze(
        self,
        batch: PlannedAnalysisBatch,
        *,
        projection: AnalysisProjection,
        operation_id: str,
        request_id: str,
    ) -> GatewayBatchResponse:
        ...


class TagProjectionWriter(Protocol):
    def write(
        self,
        question: QuestionAnalysisInput,
        payload: Mapping[str, Any],
        *,
        model_name: str,
        operation_id: str,
        classification_pending_fields: Sequence[str] = (),
        beyond_volume_solution: Mapping[str, Any] | None = None,
    ) -> Mapping[str, Any]:
        ...


class SolutionEvidenceWriter(Protocol):
    def prepare(
        self,
        question: QuestionAnalysisInput,
        payload: Mapping[str, Any],
        *,
        model_name: str,
        operation_id: str,
        objective_response_shape: str | None = None,
    ) -> QuestionSolutionEvidence:
        ...

    def save_prepared(
        self, question: QuestionAnalysisInput, evidence: QuestionSolutionEvidence, *,
        model_name: str, operation_id: str,
    ) -> None:
        ...

    def load_current(
        self,
        question: QuestionAnalysisInput,
    ) -> QuestionSolutionEvidence | None:
        ...


class QuestionTypeSuggestionWriter(Protocol):
    """把题型建议落到题库写边界；教师确认的题型只登记冲突不改数据。"""

    def apply(
        self,
        question: QuestionAnalysisInput,
        suggestion: QuestionTypeSuggestion,
        *,
        model_name: str,
        operation_id: str,
    ) -> Mapping[str, Any]:
        ...


class AnalysisProjectionRepository(Protocol):
    def release_saved_batches(self, archive: Any, operation_id: str, *,
                              committed_ids: set[int] | None = None) -> None: ...

    def begin_operation(
        self,
        *,
        operation_id: str,
        fingerprint: str,
        questions: Sequence[QuestionAnalysisInput],
        requested_projection: AnalysisProjection,
    ) -> bool:
        ...

    def projection_status(
        self,
        operation_id: str,
        question_id: int,
        projection: str,
    ) -> ProjectionStatus:
        ...

    def record_request_started(
        self,
        *,
        operation_id: str,
        request_id: str,
        projection: AnalysisProjection,
        batch: PlannedAnalysisBatch,
    ) -> None:
        ...

    def record_request_finished(
        self,
        *,
        request_id: str,
        status: Literal["succeeded", "failed"],
        response: GatewayBatchResponse | None = None,
        error_category: str = "",
    ) -> None:
        ...

    def save_projection(
        self,
        *,
        operation_id: str,
        question_id: int,
        projection: Literal["tag", "training_criteria"],
        status: Literal["succeeded", "failed", "cancelled"],
        payload: Mapping[str, Any] | None = None,
        error_category: str = "",
    ) -> None:
        ...

    def recover_interrupted(self, operation_id: str) -> None:
        ...

    def operation_summary(self, operation_id: str) -> Mapping[str, Any]:
        ...


class CombinedQuestionAnalysisModule:
    """Deep module for one request: tags plus one detailed unscored 判定点."""

    def __init__(
        self,
        *,
        repository: AnalysisProjectionRepository,
        gateway: QuestionAnalysisGateway | None,
        tag_writer: TagProjectionWriter,
        evidence_writer: SolutionEvidenceWriter | None = None,
        criterion_module: Any | None = None,
        question_type_writer: QuestionTypeSuggestionWriter | None = None,
        repair_missing_only: bool = False,
    ) -> None:
        self.repository = repository
        self.gateway = gateway
        self.tag_writer = tag_writer
        self.evidence_writer = evidence_writer
        self.criterion_module = criterion_module
        self.question_type_writer = question_type_writer
        self.repair_missing_only = repair_missing_only
        self._criterion_audits: dict[tuple[str, int], dict[str, Any]] = {}
        self._criterion_audit_lock = threading.Lock()
        self._projection_notes: dict[tuple[str, int], dict[str, str]] = {}
        self._projection_notes_lock = threading.Lock()
        self._type_only_items: set[tuple[str, int]] = set()

    def recover_saved_results(
        self, *, operation_id: str, questions: Sequence[QuestionAnalysisInput],
        response_archive: Any, needed: Mapping[int, Collection[str]] | None = None,
        type_only_question_ids: Collection[int] = (),
        replan_taxonomy: Callable[[QuestionAnalysisInput], QuestionTaxonomySnapshot] | None = None,
    ) -> Mapping[str, Any]:
        """Re-accept returned content only; this path never accesses the gateway."""
        summary = self.repository.operation_summary(operation_id)
        original = {int(row["question_id"]): row for row in summary["items"]}
        inputs = {q.question_id: q for q in questions if q.question_id in original}
        remaining: dict[int, str] = {}
        recovered: set[int] = set()
        selected: dict[int, set[str]] = {}
        for qid, question in inputs.items():
            row = original[qid]
            saved_gaps = {
                name for name, column in (("tag", "tag_status"), ("training_criteria", "criteria_status"))
                if row[column] not in {"succeeded", "not_requested"}}
            selected[qid] = saved_gaps if needed is None else saved_gaps.intersection(needed.get(qid, ()))
            if not selected[qid]:
                continue
            if row["source_content_hash"] not in compatible_source_content_hashes(question, kind="tag"):
                remaining[qid] = "题目内容已变化，不能采用原分析返回。"
                selected[qid].clear()
        records = response_archive.records(operation_id, question_ids={qid for qid in selected if selected[qid]})
        attempted: dict[int, set[str]] = {}
        unsent = {qid for qid in selected if "first_batch_rejected" in (
            original[qid]["tag_error_category"], original[qid]["criteria_error_category"],
        )}
        for record in reversed(records):
            if record.get("state") == "applied":
                continue
            sources = record.get("question_sources", {})
            members = {int(qid) for qid in sources}
            requested_parts = _saved_request_projections(record)
            scopes = {qid: (selected[qid] & requested_parts.get(str(qid), frozenset())) - attempted.get(qid, set())
                      for qid in sorted(members & inputs.keys())}
            scopes = {qid: parts for qid, parts in scopes.items() if parts}
            if not scopes:
                continue
            state = response_archive.state(record)
            if state == "not_sent":
                unsent.update(scopes)
                continue
            for qid, parts in scopes.items():
                attempted.setdefault(qid, set()).update(parts)
            if state != "received":
                for qid in scopes:
                    remaining.setdefault(qid, "原请求已发送，结果待核对；本地恢复不会重发。")
                continue
            if response_archive.incomplete(record):
                for qid in scopes:
                    remaining.setdefault(qid, "供应商标记原返回不完整，不能采用。")
                continue
            try:
                items, errors, _ = receive_archived_analysis(record, tuple(scopes), tuple(inputs[qid] for qid in scopes))
            except (ValueError, TypeError) as exc:
                category = "result_validation" if isinstance(exc, ProjectionValidationError) else "parse"
                self.repository.reconcile_request_return(record, error_category=category)
                for qid in scopes:
                    remaining.setdefault(qid, f"原返回仍不能接收：{_projection_error_detail(exc)}")
                continue
            # Only the whole batch can establish that no question was usable.
            if items or members == set(scopes):
                self.repository.reconcile_request_return(record, error_category=_reception_error_category(items, errors))
            for qid, parts in scopes.items():
                question = inputs[qid]
                if qid not in items:
                    remaining.setdefault(qid, errors[qid].detail)
                    continue
                request_question = _saved_request_question(
                    question, sources[str(qid)], items[qid], original[qid].get("training_criteria"),
                )
                if request_question is None:
                    remaining.setdefault(qid, "原返回的题目内容已变化，不能采用。")
                    continue
                snapshot = record.get("taxonomy_contracts", {}).get(str(qid))
                if snapshot != question.taxonomy_snapshot.to_dict():
                    if (request_question is question or replan_taxonomy is None
                            or snapshot != replan_taxonomy(request_question).to_dict()):
                        remaining.setdefault(qid, "原候选快照与当前候选不同，请核对后再采用；本次不请求模型。")
                        continue
                    question = dataclass_replace(question, taxonomy_contract=snapshot)
                if qid in type_only_question_ids or qid in record.get('type_only_question_ids', ()):
                    self._type_only_items.add((operation_id, qid))
                details = []
                failures = self._save_result_projections(
                    operation_id, question, items[qid], str(record.get("model_name") or "unknown"), parts,
                )
                for part in sorted(parts):
                    detail = failures.get(part)
                    if detail:
                        details.append(detail.detail)
                    else:
                        recovered.add(qid)
                        selected[qid].discard(part)
                if details:
                    remaining[qid] = "；".join(details)
        for qid in inputs:
            if not selected[qid]:
                # Keep the reason for an input mismatch, otherwise a recovered
                # question has no remaining projection to report.
                if qid in recovered:
                    remaining.pop(qid, None)
                continue
            if qid not in remaining:
                remaining[qid] = (
                    "原请求尚未发送；本地恢复没有调用模型。" if qid in unsent
                    else "未找到持久保存的原始返回；本次未请求模型。"
                )
        if not operation_id.startswith("criterion-backfill:"):
            self.repository.release_saved_batches(response_archive, operation_id)
        return {**self._summary_with_annotations(operation_id), "model_calls": 0,
                "recovered_question_ids": sorted(recovered),
                "remaining": [{"question_id": qid, "reason": reason} for qid, reason in sorted(remaining.items())]}

    def analyze_work_items(
        self,
        *,
        operation_id: str,
        work_items: Sequence[QuestionAnalysisWorkItem],
        progress_callback: AnalysisProgressCallback | None = None,
        first_batch_retry_ids: Collection[int] = (),
        saved_returns: Mapping[int, tuple[Mapping[str, Any], str]] | None = None,
    ) -> Mapping[str, Any]:
        """Run mixed missing projections behind one stable module boundary.

        The persistence repository still stores one projection shape per
        operation.  This method deliberately hides those internal child
        operations and returns one question-oriented outcome to the caller.
        """

        clean_operation = _required_text(operation_id, "operation_id")
        normalized = tuple(work_items)
        if not normalized:
            return {
                "operation_id": clean_operation,
                "items": [],
                "projection_audit": _merge_projection_audits(),
                "question_projection_audits": {},
                "criterion_audit": self.criterion_audit_summary(
                    clean_operation,
                    (),
                ),
                "operation_ids": {},
            }
        question_ids = [item.question.question_id for item in normalized]
        if len(question_ids) != len(set(question_ids)):
            raise ValueError("analysis work items must have unique question ids")

        groups: dict[AnalysisProjection, list[QuestionAnalysisInput]] = {
            "both": [],
            "tag": [],
            "training_criteria": [],
        }
        for item in normalized:
            if item.publish_saved_criterion:
                audit = self._publish_saved_criterion(item.question)
                with self._criterion_audit_lock:
                    self._criterion_audits[
                        (clean_operation, item.question.question_id)
                    ] = audit
            projection = item.projection
            if projection is not None:
                groups[projection].append(item.question)

        operation_ids: dict[str, str] = {}
        summaries: list[Mapping[str, Any]] = []
        projection_audits: list[Mapping[str, Any]] = []
        question_projection_audits: dict[int, list[Mapping[str, Any]]] = {
            question_id: [] for question_id in question_ids
        }
        total_questions = sum(len(group) for group in groups.values())
        completed_questions = 0
        channel_state: dict[str, Any] = {"saved_returns": saved_returns or {}}

        prior_gate = AnalysisBatchDispatch(blocked_ids=set(first_batch_retry_ids), first_received=True)
        # A previous gate can have blockers in more than one projection or batch.
        waves = (True, False) if first_batch_retry_ids else (False,)
        grouped = (
            (repair, projection, tuple(q for q in group if (q.question_id in first_batch_retry_ids) == repair))
            for repair in waves for projection, group in groups.items()
        )
        for repairing_first, projection, questions in grouped:
            if not questions:
                continue
            if first_batch_retry_ids:
                channel_state["first_received"] = True
                if not repairing_first:
                    prior_gate.finish()
                    if prior_gate.stop_category:
                        channel_state["stop_category"] = channel_state.get("stop_category") or prior_gate.stop_category
            root = clean_operation + ":first_batch" if repairing_first else clean_operation
            child_operation = _child_operation_id(root, projection)
            operation_ids[projection] = child_operation
            self._type_only_items.update(
                (child_operation, item.question.question_id) for item in normalized
                if item.tag_persistence == "question_types" and item.projection == projection
            )
            group_start = completed_questions

            def report(
                update: Mapping[str, Any],
                *,
                start: int = group_start,
                size: int = len(questions),
            ) -> None:
                if progress_callback is None:
                    return
                processed = min(
                    size,
                    max(0, int(update.get("processed_questions") or 0)),
                )
                progress_callback(
                    {
                        **dict(update),
                        "operation_id": clean_operation,
                        "processed_questions": start + processed,
                        "total_questions": total_questions,
                    }
                )

            summary = self.analyze(
                operation_id=child_operation,
                questions=questions,
                projection=projection,
                progress_callback=report,
                _channel_state=channel_state,
            )
            if repairing_first:
                prior_gate.saved(int(row["question_id"]) for row in summary.get("items", ())
                                 if all(row.get(key) in {"succeeded", "not_requested"}
                                        for key in ("tag_status", "criteria_status")))
            summaries.append(summary)
            ids = [question.question_id for question in questions]
            if projection in {"both", "tag"}:
                projection_audits.append(
                    _writer_audit_summary(self.tag_writer, child_operation, ids)
                )
                for question_id in ids:
                    question_projection_audits[question_id].append(
                        _writer_audit_summary(
                            self.tag_writer,
                            child_operation,
                            [question_id],
                        )
                    )
            if projection in {"both", "training_criteria"}:
                projection_audits.append(
                    _writer_audit_summary(
                        self.evidence_writer,
                        child_operation,
                        ids,
                    )
                )
                for question_id in ids:
                    question_projection_audits[question_id].append(
                        _writer_audit_summary(
                            self.evidence_writer,
                            child_operation,
                            [question_id],
                        )
                    )
                child_criteria = self.criterion_audit_summary(
                    child_operation,
                    ids,
                )
                with self._criterion_audit_lock:
                    for row in child_criteria.get("items", []):
                        if not isinstance(row, Mapping):
                            continue
                        question_id = int(row.get("question_id") or 0)
                        audit = {
                            key: value
                            for key, value in row.items()
                            if key != "question_id"
                        }
                        self._criterion_audits[(clean_operation, question_id)] = audit
            completed_questions += len(questions)

        items_by_id: dict[int, dict[str, Any]] = {}
        for summary in summaries:
            for row in summary.get("items", []):
                if isinstance(row, Mapping):
                    items_by_id[int(row["question_id"])] = dict(row)
        for item in normalized:
            question_id = item.question.question_id
            row = items_by_id.setdefault(
                question_id,
                {
                    "question_id": question_id,
                    "tag_status": "not_requested",
                    "tag_error_category": "",
                    "criteria_status": "not_requested",
                    "criteria_error_category": "",
                },
            )
            if item.publish_saved_criterion and not item.analyze_solution_evidence:
                # Stored evidence remains a successful evidence projection even
                # when publishing its independent criterion version fails.
                row["criteria_status"] = "succeeded"
                row["criteria_error_category"] = ""

        return {
            "operation_id": clean_operation,
            "items": [
                items_by_id[question_id]
                for question_id in question_ids
            ],
            "projection_audit": _merge_projection_audits(*projection_audits),
            "question_projection_audits": {
                question_id: _merge_projection_audits(*audits)
                for question_id, audits in question_projection_audits.items()
            },
            "criterion_audit": self.criterion_audit_summary(
                clean_operation,
                question_ids,
            ),
            "operation_ids": operation_ids,
            "stop_category": channel_state.get("stop_category", ""),
            "first_batch_pending_ids": sorted(prior_gate.blocked_ids or channel_state.get("first_batch_pending_ids", ())),
            "not_sent_question_ids": sorted(channel_state.get("not_sent_question_ids", ())),
        }

    def criterion_audit_summary(
        self,
        operation_id: str,
        question_ids: Sequence[int],
    ) -> dict[str, Any]:
        """Return the independent training-version save result.

        The combined analysis projection is intentionally allowed to remain
        successful when evidence was saved but publishing its training-point
        version failed.  Jobs use this small audit seam to retry only the
        missing training projection on a later run.
        """

        rows: list[dict[str, Any]] = []
        succeeded: list[int] = []
        failed: list[int] = []
        needs_review: list[int] = []
        for question_id in question_ids:
            with self._criterion_audit_lock:
                audit = dict(
                    self._criterion_audits.get(
                        (str(operation_id), int(question_id)),
                    )
                    or {"status": "not_requested"},
                )
            row = {"question_id": int(question_id), **audit}
            rows.append(row)
            if audit.get("status") == "succeeded":
                succeeded.append(int(question_id))
            elif audit.get("status") == "failed":
                failed.append(int(question_id))
            elif audit.get("status") == "needs_review":
                needs_review.append(int(question_id))
        return {
            "items": rows,
            "succeeded_question_ids": succeeded,
            "failed_question_ids": failed,
            "needs_review_question_ids": needs_review,
        }

    def analyze(
        self,
        *,
        operation_id: str,
        questions: Sequence[QuestionAnalysisInput],
        projection: AnalysisProjection = "both",
        progress_callback: AnalysisProgressCallback | None = None,
        _channel_state: dict[str, Any] | None = None,
    ) -> Mapping[str, Any]:
        clean_operation = _required_text(operation_id, "operation_id")
        normalized = _normalize_questions(questions)
        normalized_projection = _projection(projection)
        fingerprint = _operation_fingerprint(
            normalized,
            normalized_projection,
        )
        created = self.repository.begin_operation(
            operation_id=clean_operation,
            fingerprint=fingerprint,
            questions=normalized,
            requested_projection=normalized_projection,
        )
        if not created:
            return self._summary_with_annotations(clean_operation)
        self._execute(
            operation_id=clean_operation,
            questions=normalized,
            projection=normalized_projection,
            retry=False,
            progress_callback=progress_callback,
            channel_state=_channel_state,
        )
        return self._summary_with_annotations(clean_operation)

    def retry_failed_projection(
        self,
        *,
        operation_id: str,
        questions: Sequence[QuestionAnalysisInput],
        projection: Literal["tag", "training_criteria"],
        progress_callback: AnalysisProgressCallback | None = None,
    ) -> Mapping[str, Any]:
        clean_operation = _required_text(operation_id, "operation_id")
        normalized = _normalize_questions(questions)
        selected = _projection(projection)
        summary = self.repository.operation_summary(clean_operation)
        expected = str(summary.get("input_fingerprint") or "")
        actual = _operation_fingerprint(
            normalized,
            str(summary.get("requested_projection") or "both"),
        )
        if expected != actual:
            raise AnalysisConflictError(
                "retry input does not match the original operation"
            )
        self._execute(
            operation_id=clean_operation,
            questions=normalized,
            projection=selected,
            retry=True,
            progress_callback=progress_callback,
        )
        return self._summary_with_annotations(clean_operation)

    def resume_interrupted(
        self,
        *,
        operation_id: str,
        questions: Sequence[QuestionAnalysisInput],
    ) -> Mapping[str, Any]:
        clean_operation = _required_text(operation_id, "operation_id")
        normalized = _normalize_questions(questions)
        summary = self.repository.operation_summary(clean_operation)
        requested = _projection(
            str(summary.get("requested_projection") or "both")
        )
        expected = str(summary.get("input_fingerprint") or "")
        actual = _operation_fingerprint(normalized, requested)
        if expected != actual:
            raise AnalysisConflictError(
                "resume input does not match the original operation"
            )
        self.repository.recover_interrupted(clean_operation)
        for projection in _selected_projections(requested):
            self._execute(
                operation_id=clean_operation,
                questions=normalized,
                projection=projection,
                retry=True,
            )
        return self._summary_with_annotations(clean_operation)

    def _execute(
        self,
        *,
        operation_id: str,
        questions: tuple[QuestionAnalysisInput, ...],
        projection: AnalysisProjection,
        retry: bool,
        progress_callback: AnalysisProgressCallback | None = None,
        channel_state: dict[str, Any] | None = None,
    ) -> None:
        if self.gateway is None:
            raise AnalysisRecoveryError("本地恢复不允许发送模型请求。")
        selected = _selected_projections(projection)
        ready: list[QuestionAnalysisInput] = []
        for question in questions:
            statuses = {
                item: self.repository.projection_status(
                    operation_id,
                    question.question_id,
                    item,
                )
                for item in selected
            }
            eligible_statuses = {"failed", "cancelled"} if retry else {"pending"}
            if not any(status in eligible_statuses for status in statuses.values()):
                continue
            saved = (channel_state or {}).get("saved_returns", {}).get(question.question_id)
            if saved:
                raw, model = saved
                pending = {part for part, status in statuses.items() if status in eligible_statuses}
                failures = self._save_result_projections(operation_id, question, raw, model, pending)
                scopes = _model_repairable_projections(failures)
                if not scopes:
                    continue
                question = question_with_repair_context(question, validation_error=failures[scopes[0]].detail,
                    previous_result=raw, scopes=scopes)
            ready.append(question)

        batches = plan_analysis_batches(
            tuple(ready),
            projection=projection,
        )
        total_questions = sum(len(batch.questions) for batch in batches)
        if not batches:
            self._report_progress(
                progress_callback,
                operation_id=operation_id,
                projection=projection,
                processed_batches=0,
                total_batches=0,
                processed_questions=0,
                total_questions=0,
            )
            return

        worker_count = min(
            len(batches),
            gateway_parallel_limit(self.gateway),
        )
        base_request_count = int(
            self.repository.operation_summary(operation_id).get(
                "request_count",
                0,
            )
        )
        future_map: dict[Future[GatewayBatchResponse], _BatchAttempt] = {}
        repair_request_count = 0
        processed_batches = 0
        processed_questions = 0
        channel_state = channel_state if channel_state is not None else {}
        dispatch = AnalysisBatchDispatch(
            should_stop=getattr(self.gateway, "should_stop", None),
            stop_category=str(channel_state.get("stop_category") or ""),
            channel_failures=int(channel_state.get("failures", 0)),
            first_received=bool(channel_state.get("first_received")),
        )
        feedback_budget = _gateway_feedback_limit(self.gateway)

        def issue_request(
            executor: ThreadPoolExecutor,
            *,
            request_batch: PlannedAnalysisBatch,
            feedback_left: int,
            question_count: int,
            request_number: int,
            repair_scopes: Mapping[int, frozenset[str]] | None = None,
        ) -> None:
            request_id = _hash_payload(
                {
                    "operation_id": operation_id,
                    "projection": projection,
                    "batch_hash": request_batch.batch_hash,
                    "request_number": request_number,
                }
            )
            self.repository.record_request_started(
                operation_id=operation_id,
                request_id=request_id,
                projection=projection,
                batch=request_batch,
            )
            future = executor.submit(
                self.gateway.analyze,
                request_batch,
                projection=projection,
                operation_id=operation_id,
                request_id=request_id,
                **({"should_stop": lambda: not dispatch.may_send()} if dispatch.should_stop else {}),
            )
            future_map[future] = _BatchAttempt(
                batch=request_batch,
                request_id=request_id,
                feedback_left=feedback_left,
                question_count=question_count,
                repair_scopes=repair_scopes,
            )

        def submit_next(
            executor: ThreadPoolExecutor, batch_index: int,
        ) -> None:
            batch = batches[batch_index]
            repairing = any(q.repair_context for q in batch.questions)
            issue_request(
                executor,
                request_batch=batch,
                feedback_left=0 if repairing else feedback_budget,
                question_count=len(batch.questions),
                repair_scopes={q.question_id: frozenset(q.repair_context.get("scopes") or selected)
                               for q in batch.questions} if repairing else None,
                request_number=base_request_count + batch_index + 1,
            )

        def submit_repair(
            executor: ThreadPoolExecutor,
            *,
            questions: tuple[QuestionAnalysisInput, ...],
            source_attempt: _BatchAttempt,
            repair_scopes: Mapping[int, frozenset[str]] | None = None,
        ) -> None:
            nonlocal repair_request_count
            repair_request_count += 1
            issue_request(
                executor,
                request_batch=PlannedAnalysisBatch(
                    questions=questions,
                    estimated_input_tokens=(
                        source_attempt.batch.estimated_input_tokens
                    ),
                    estimated_output_tokens=(
                        source_attempt.batch.estimated_output_tokens
                    ),
                ),
                feedback_left=0 if dispatch.blocked_ids else source_attempt.feedback_left - 1,
                # Repair attempts carry the original chain's question count so
                # the progress totals stay stable across retries.
                question_count=source_attempt.question_count,
                repair_scopes=repair_scopes,
                request_number=(
                    base_request_count + len(batches) + repair_request_count
                ),
            )

        def fill_available_slots(
            executor: ThreadPoolExecutor,
        ) -> None:
            dispatch.fill(len(batches), len(future_map), worker_count, lambda index: submit_next(executor, index))

        def finalize(question_count: int) -> None:
            nonlocal processed_batches, processed_questions
            dispatch.finish()
            processed_batches += 1
            processed_questions += question_count
            self._report_progress(
                progress_callback,
                operation_id=operation_id,
                projection=projection,
                processed_batches=processed_batches,
                total_batches=len(batches),
                processed_questions=processed_questions,
                total_questions=total_questions,
            )

        with ThreadPoolExecutor(
            max_workers=worker_count,
            thread_name_prefix="question-analysis",
        ) as executor:
            fill_available_slots(executor)
            while future_map:
                future = next(as_completed(tuple(future_map)))
                attempt = future_map.pop(future)
                batch = attempt.batch

                response: GatewayBatchResponse | None = None
                try:
                    response = future.result()
                except GatewayResponseParseError as exc:
                    dispatch.failure("parse", received=True)
                    # Unreadable batch text cannot be attributed per question.
                    # A single-question request can still use its original excerpt.
                    category = _error_category(exc)
                    self.repository.record_request_finished(
                        request_id=attempt.request_id,
                        status="failed",
                        error_category=category,
                        response=exc.response,
                    )
                    if len(batch.questions) == 1 and attempt.feedback_left > 0 and dispatch.may_send():
                        question = batch.questions[0]
                        previous = _unparsed_question_feedback(exc.raw_text, question.question_id)
                        if previous:
                            submit_repair(executor, questions=(question_with_repair_context(
                                question, validation_error=_projection_error_detail(exc),
                                previous_result=previous, scopes=selected),), source_attempt=attempt)
                            continue
                    self._fail_batch(
                        operation_id=operation_id,
                        batch=batch,
                        projection=projection,
                        category=category,
                        detail=_projection_error_detail(exc),
                        repair_scopes=attempt.repair_scopes,
                    )
                    dispatch.failure(category)
                    finalize(attempt.question_count)
                    fill_available_slots(executor)
                    continue
                except Exception as exc:
                    deferred = isinstance(exc, LLMRequestDeferred)
                    category = (dispatch.stop_category or "cancelled") if deferred else _error_category(exc)
                    self.repository.record_request_finished(
                        request_id=attempt.request_id,
                        status="failed",
                        error_category="not_sent" if deferred else category,
                        response=exc.response if isinstance(exc, ProjectionValidationError) else None,
                    )
                    self._fail_batch(
                        operation_id=operation_id,
                        batch=batch,
                        projection=projection,
                        category=category,
                        detail=_projection_error_detail(exc),
                        repair_scopes=attempt.repair_scopes,
                    )
                    dispatch.failure(category)
                    finalize(attempt.question_count)
                    fill_available_slots(executor)
                    continue

                dispatch.channel_failures = 0
                try:
                    items, item_errors, merge_notes = receive_analysis_results(
                        response.payload,
                        batch.question_ids,
                        output_schema=response.output_schema,
                        questions=batch.questions,
                    )
                except ProjectionValidationError as exc:
                    category = "result_validation"
                    self.repository.record_request_finished(
                        request_id=attempt.request_id,
                        status="failed",
                        error_category=category,
                        response=response,
                    )
                    self._fail_batch(
                        operation_id=operation_id,
                        batch=batch,
                        projection=projection,
                        category=category,
                        detail=_projection_error_detail(exc),
                        repair_scopes=attempt.repair_scopes,
                    )
                    dispatch.failure(category, received=True)
                    if attempt.feedback_left > 0 and dispatch.may_send():
                        raw = response.payload.get("results")
                        grouped, _ = _group_analysis_results(
                            raw if isinstance(raw, list) else [response.payload], set(batch.question_ids))
                        repairs = tuple(question_with_repair_context(
                            q, validation_error=_projection_error_detail(exc), previous_result=previous, scopes=selected)
                            for q in batch.questions
                            if (previous := _unique_original_result(grouped.get(q.question_id, ()), q.question_id)))
                        if repairs:
                            submit_repair(executor, questions=repairs, source_attempt=attempt)
                            continue
                    finalize(attempt.question_count)
                    fill_available_slots(executor)
                    continue
                except Exception as exc:
                    category = _error_category(exc)
                    self.repository.record_request_finished(
                        request_id=attempt.request_id,
                        status="failed",
                        error_category=category,
                        response=response,
                    )
                    self._fail_batch(
                        operation_id=operation_id,
                        batch=batch,
                        projection=projection,
                        category=category,
                        detail=_projection_error_detail(exc),
                        repair_scopes=attempt.repair_scopes,
                    )
                    dispatch.failure(category)
                    finalize(attempt.question_count)
                    fill_available_slots(executor)
                    continue

                dispatch.receive(batch.question_ids, items, item_errors)
                reception_error = _reception_error_category(items, item_errors)
                self.repository.record_request_finished(
                    request_id=attempt.request_id,
                    status="failed" if reception_error else "succeeded",
                    error_category=reception_error,
                    response=response,
                )
                for merged_question_id, merge_note in merge_notes.items():
                    self._record_projection_note(
                        operation_id,
                        merged_question_id,
                        "merge_note",
                        merge_note,
                    )
                failed_feedback: dict[
                    int,
                    tuple[str, Mapping[str, Any], frozenset[str], tuple[str, ...]],
                ] = {}
                repair_scopes = attempt.repair_scopes
                for question in batch.questions:
                    scopes = repair_scopes[question.question_id] if repair_scopes is not None else selected
                    raw = items.get(question.question_id)
                    if raw is None:
                        error = item_errors[question.question_id]
                        for selected_projection in scopes:
                            note = "tag_error_detail" if selected_projection == "tag" else "criteria_error_detail"
                            self._record_projection_note(operation_id, question.question_id, note, error.detail)
                        self._fail_question(
                            operation_id=operation_id,
                            question=question,
                            scopes=scopes,
                            category=error.category,
                        )
                        if error.previous_result:
                            failed_feedback[question.question_id] = (
                                error.detail, error.previous_result, frozenset(scopes), error.allowed_changes,
                            )
                        continue
                    pending = {part for part in scopes if self.repository.projection_status(
                        operation_id, question.question_id, part,
                    ) not in {"succeeded", "not_requested"}}
                    failures = self._save_result_projections(operation_id, question, raw, response.model_name, pending)
                    if not failures:
                        dispatch.saved((question.question_id,))
                    failed_here = _model_repairable_projections(failures)
                    for failure in failures.values():
                        dispatch.failure(failure.category)
                    if failed_here:
                        failed_feedback[question.question_id] = (
                            next(failure.detail for part, failure in failures.items() if part in failed_here),
                            raw,
                            frozenset(failed_here),
                            (),
                        )
                archive = getattr(self.gateway, "response_archive", None)
                if archive is not None and not operation_id.startswith("criterion-backfill:"):
                    self.repository.release_saved_batches(archive, operation_id, committed_ids=set(batch.question_ids))
                if (
                    failed_feedback
                    and attempt.feedback_left > 0
                    and dispatch.may_send()
                ):
                    repair_questions = []
                    failed_scopes = {}
                    for question in batch.questions:
                        feedback = failed_feedback.get(question.question_id)
                        if feedback is None:
                            continue
                        detail, previous_result, scopes, allowed_changes = feedback
                        repair_questions.append(question_with_repair_context(
                            question, validation_error=detail, previous_result=previous_result,
                            scopes=scopes, allowed_changes=allowed_changes,
                        ))
                        failed_scopes[question.question_id] = scopes
                    submit_repair(executor, questions=tuple(repair_questions),
                                  source_attempt=attempt, repair_scopes=failed_scopes)
                    continue
                finalize(attempt.question_count)
                fill_available_slots(executor)

        dispatch.may_send()
        channel_state.update(failures=dispatch.channel_failures, stop_category=dispatch.stop_category,
                             first_received=dispatch.first_received)
        if dispatch.blocked_ids:
            channel_state["first_batch_pending_ids"] = set(dispatch.blocked_ids)
        if dispatch.stop_category and dispatch.next_index < len(batches):
            not_sent = channel_state.setdefault("not_sent_question_ids", set())
            for remaining in batches[dispatch.next_index:]:
                not_sent.update(remaining.question_ids)
                self._fail_batch(
                    operation_id=operation_id,
                    batch=remaining,
                    projection=projection,
                    category=dispatch.stop_category,
                )
                processed_batches += 1
                processed_questions += len(remaining.questions)
            self._report_progress(
                progress_callback,
                operation_id=operation_id,
                projection=projection,
                processed_batches=processed_batches,
                total_batches=len(batches),
                processed_questions=processed_questions,
                total_questions=total_questions,
            )

    def _report_progress(
        self,
        callback: AnalysisProgressCallback | None,
        *,
        operation_id: str,
        projection: AnalysisProjection,
        processed_batches: int,
        total_batches: int,
        processed_questions: int,
        total_questions: int,
    ) -> None:
        if callback is None:
            return
        try:
            callback(
                {
                    "operation_id": operation_id,
                    "projection": projection,
                    "processed_batches": int(processed_batches),
                    "total_batches": int(total_batches),
                    "processed_questions": int(processed_questions),
                    "total_questions": int(total_questions),
                    "summary": dict(
                        self.repository.operation_summary(operation_id)
                    ),
                }
            )
        except Exception as exc:
            # Progress reporting is observational. A UI/store failure must not
            # turn a saved model result into a failed analysis request.
            logging.getLogger(__name__).warning(
                "analysis progress callback failed (%s)", type(exc).__name__,
            )
            return

    def _record_projection_note(
        self,
        operation_id: str,
        question_id: int,
        key: str,
        value: str,
    ) -> None:
        text = str(value or "").strip()
        if not text:
            return
        with self._projection_notes_lock:
            notes = self._projection_notes.setdefault(
                (str(operation_id), int(question_id)),
                {},
            )
            notes[key] = text

    def _record_dropped_type_note(
        self,
        operation_id: str,
        question: QuestionAnalysisInput,
        dropped: tuple[str, ...],
    ) -> None:
        if not dropped:
            return
        names = {
            str(item.get("id") or ""): str(item.get("name") or "")
            for item in question.taxonomy_contract.get("candidates", {}).get("knowledge", [])
            if isinstance(item, Mapping)
        }
        self._record_projection_note(
            operation_id,
            question.question_id,
            "type_note",
            "已舍弃跨章次题型：" + "、".join(names.get(key) or key for key in dropped),
        )

    def _summary_with_annotations(
        self,
        operation_id: str,
    ) -> Mapping[str, Any]:
        """Attach in-flight notes (merge audit, sanitized failure detail).

        台账本身保持原有列不变；这些说明只叠加在返回给调用方的任务结果上。
        criteria 投影失败时写入 criteria_payload_json 的 validation_error
        也会在进程重启后继续随摘要带出。
        """

        summary = self.repository.operation_summary(operation_id)
        with self._projection_notes_lock:
            notes_by_question = {
                question_id: dict(notes)
                for (note_operation, question_id), notes in
                self._projection_notes.items()
                if note_operation == str(operation_id)
            }
        items: list[dict[str, Any]] = []
        for row in summary.get("items", []):
            if not isinstance(row, Mapping):
                items.append(row)
                continue
            item = dict(row)
            notes = notes_by_question.get(int(item.get("question_id") or 0))
            if notes:
                item.update(notes)
            if "criteria_error_detail" not in item and str(
                item.get("criteria_status") or ""
            ) == "failed":
                persisted = item.get("training_criteria")
                if isinstance(persisted, Mapping):
                    detail = str(
                        persisted.get("validation_error") or ""
                    ).strip()
                    if detail:
                        item["criteria_error_detail"] = detail
            items.append(item)
        return {**dict(summary), "items": items}

    def _save_result_projections(
        self, operation_id: str, question: QuestionAnalysisInput, raw: Mapping[str, Any],
        model_name: str, pending: Collection[str],
    ) -> dict[str, _ProjectionFailure]:
        failures: dict[str, _ProjectionFailure] = {}

        def save_tags(current: QuestionAnalysisInput) -> None:
            failure = self._save_tag(operation_id, current, raw, model_name)
            if failure:
                failures["tag"] = failure

        if "training_criteria" in pending:
            failure = self._save_criteria(operation_id, question, raw, model_name,
                                          save_tags=save_tags if "tag" in pending else None)
            if failure:
                failures["training_criteria"] = failure
        elif "tag" in pending:
            save_tags(question)
        return failures

    def _save_tag(
        self,
        operation_id: str,
        question: QuestionAnalysisInput,
        raw: Mapping[str, Any],
        model_name: str,
    ) -> _ProjectionFailure | None:
        """Persist tags and retain whether the failure is model-repairable."""
        if (str(operation_id), question.question_id) in self._type_only_items:
            try:
                if question.taxonomy_contract.get("question_type_mode") is not True:
                    raise AnalysisRecoveryError("question type catalog is unavailable", category='local_storage')
                labels = validate_question_type_labels(raw.get("question_type_labels"), question.taxonomy_contract)
                self._record_dropped_type_note(
                    operation_id, question,
                    self.tag_writer.write_question_type_labels(
                        question, labels, model_name=model_name, operation_id=operation_id,
                    ),
                )
            except Exception as exc:
                failure = _projection_failure(exc, 'tag_validation')
                self._record_projection_note(operation_id, question.question_id, "tag_error_detail", failure.detail)
                self.repository.save_projection(
                    operation_id=operation_id, question_id=question.question_id,
                    projection="tag", status="failed", error_category=failure.category,
                )
                return failure
            self.repository.save_projection(
                operation_id=operation_id, question_id=question.question_id,
                projection="tag", status="succeeded", payload={"question_type_labels": labels},
            )
            return None
        payload = raw.get("tag_analysis")
        if not isinstance(payload, Mapping):
            self.repository.save_projection(
                operation_id=operation_id,
                question_id=question.question_id,
                projection="tag",
                status="failed",
                error_category="tag_validation",
            )
            return _ProjectionFailure("响应缺少 tag_analysis 对象。", 'tag_validation')
        try:
            if question.taxonomy_contract.get("question_type_mode") is True or isinstance(raw.get("solution_evidence"), Mapping):
                raw = normalize_question_type_result(question, raw)
                payload = raw["tag_analysis"]
            evidence_payload = raw.get("solution_evidence")
            progress_report = (normalize_beyond_volume(
                raw[BEYOND_VOLUME_FIELD], source_volume_id=question.tagging_context.curriculum_volume_id or "",
            ) if BEYOND_VOLUME_FIELD in raw else None)
            pending_fields = raw.get("classification_pending_fields") or ()
            normalized = self.tag_writer.write(
                _with_evidence_part_references(question, raw),
                payload,
                model_name=model_name,
                operation_id=operation_id,
                **({"classification_pending_fields": pending_fields} if pending_fields else {}),
                **({BEYOND_VOLUME_FIELD: progress_report} if progress_report is not None else {}),
            )
            if question.taxonomy_contract.get("question_type_mode") is True and not isinstance(evidence_payload, Mapping):
                self._record_dropped_type_note(
                    operation_id, question,
                    self.tag_writer.write_question_type_labels(
                        question, raw["question_type_labels"], model_name=model_name, operation_id=operation_id,
                    ),
                )
        except Exception as exc:
            failure = _projection_failure(exc, 'quality' if isinstance(
                exc, TaxonomyProjectionReviewRequired) and raw.get("classification_pending_fields") else 'tag_validation')
            self._record_projection_note(
                operation_id,
                question.question_id,
                "tag_error_detail",
                failure.detail,
            )
            self.repository.save_projection(
                operation_id=operation_id,
                question_id=question.question_id,
                projection="tag",
                status="failed",
                error_category=failure.category,
            )
            return failure
        # 仅打标签流程：题型建议只有在建议题型与本地题型一致时才落库
        # （此时只会写 special_type 子类标签，不会改 question_type，
        # 因为判定点未重新生成）；题型不一致只登记说明。
        suggestion = self._question_type_suggestion(
            operation_id,
            question,
            raw,
        )
        type_audit: dict[str, Any] | None = None
        if suggestion is not None:
            local_type = str(
                question.tagging_context.question_type or ""
            ).strip()
            if suggestion.question_type == local_type:
                type_audit = self._apply_question_type_suggestion(
                    operation_id,
                    question,
                    suggestion,
                    model_name=model_name,
                )
            else:
                self._record_projection_note(
                    operation_id,
                    question.question_id,
                    "question_type_suggestion_note",
                    f"模型建议题型“{suggestion.question_type}”与本地题型"
                    f"“{local_type}”不一致；仅打标签流程不改动题型。",
                )
        tag_payload: Any = (
            {**dict(normalized)} if isinstance(normalized, Mapping)
            else normalized
        )
        if pending_fields and isinstance(tag_payload, dict):
            tag_payload["classification_pending_fields"] = list(pending_fields)
        if type_audit is not None and isinstance(tag_payload, dict):
            tag_payload = {
                **tag_payload,
                "question_type_suggestion": type_audit,
            }
        self.repository.save_projection(
            operation_id=operation_id,
            question_id=question.question_id,
            projection="tag",
            status="succeeded",
            payload=tag_payload,
        )
        return None

    def _save_criteria(
        self,
        operation_id: str,
        question: QuestionAnalysisInput,
        raw: Mapping[str, Any],
        model_name: str,
        *,
        save_tags: Callable[[QuestionAnalysisInput], None] | None = None,
    ) -> _ProjectionFailure | None:
        """Persist criteria and retain whether a paid content repair can help."""
        evidence_payload = raw.get("solution_evidence")
        legacy_payload = raw.get("training_criteria")
        if not isinstance(evidence_payload, Mapping) and not isinstance(
            legacy_payload,
            Mapping,
        ):
            if save_tags is not None:
                save_tags(question)
            self.repository.save_projection(
                operation_id=operation_id,
                question_id=question.question_id,
                projection="training_criteria",
                status="failed",
                error_category="criteria_validation",
            )
            return _ProjectionFailure("响应缺少 solution_evidence 对象。", 'criteria_validation')
        suggestion = self._question_type_suggestion(
            operation_id,
            question,
            raw,
        )
        effective_group = question.question_type_group
        effective_shape = question.objective_response_shape
        type_audit = None
        change_type = (suggestion is not None and not question.question_type_confirmed
                       and suggestion.question_type != question.tagging_context.question_type
                       and self.question_type_writer is not None)
        proposed_question = question.with_question_type(suggestion.question_type) if change_type and suggestion else question
        if (
            suggestion is not None
            and not question.question_type_confirmed
            and suggestion.question_type_group != effective_group
        ):
            # 教师未确认题型时采纳模型的真实题型，解除本地误判造成的
            # 客观形态硬约束，让解题证据与判定点按过程题生成。
            effective_group = suggestion.question_type_group
            effective_shape = question.objective_response_shape_for(
                effective_group
            )
        failure_category = 'evidence_validation' if isinstance(evidence_payload, Mapping) else 'criteria_validation'
        failure = None
        try:
            if isinstance(evidence_payload, Mapping):
                raw = normalize_question_type_result(question, raw)
                evidence_payload = raw["solution_evidence"]
                if self.evidence_writer is None:
                    raise AnalysisRecoveryError(
                        "solution evidence writer is unavailable", category='local_storage'
                    )
            prepared = None
            if isinstance(evidence_payload, Mapping):
                assert self.evidence_writer is not None
                existing = (self.evidence_writer.load_current(proposed_question)
                            if self.repair_missing_only else None)
                prepared = None if existing else self.evidence_writer.prepare(
                    proposed_question,
                    evidence_payload,
                    model_name=model_name,
                    operation_id=operation_id,
                    objective_response_shape=effective_shape,
                )
                draft = training_criteria_from_solution_evidence(
                    existing or prepared,
                    question=proposed_question,
                    objective_response_shape=effective_shape,
                    question_type_group=effective_group,
                )
            else:
                assert isinstance(legacy_payload, Mapping)
                draft = TrainingCriteriaDraft.from_model_dict(
                    legacy_payload,
                    question=proposed_question,
                )
            if change_type:
                assert suggestion is not None
                type_audit = self._apply_question_type_suggestion(operation_id, question, suggestion, model_name=model_name)
                if not type_audit or type_audit.get("action") not in {"applied", "unchanged"}:
                    raise AnalysisRecoveryError("作答形式未能保存，请重试本地接收。", category="local_storage")
                question = proposed_question
        except Exception as exc:
            failure = _projection_failure(exc, failure_category)
        # Difficulty uses the validated type. Whole-question tags are saved
        # before the evidence writer publishes its point-level classification.
        if save_tags is not None:
            save_tags(question)
        if failure is None:
            try:
                if prepared is not None:
                    assert self.evidence_writer is not None
                    self.evidence_writer.save_prepared(question, prepared, model_name=model_name, operation_id=operation_id)
                if (isinstance(evidence_payload, Mapping) and question.taxonomy_contract.get("question_type_mode") is True
                        and raw.get("question_type_labels") is not None):
                    self._record_dropped_type_note(operation_id, question, self.tag_writer.write_question_type_labels(
                        question, raw["question_type_labels"], model_name=model_name, operation_id=operation_id,
                    ))
            except Exception as exc:
                failure = _projection_failure(exc, failure_category)
        if failure is not None:
            self._record_projection_note(
                operation_id,
                question.question_id,
                "criteria_error_detail",
                failure.detail,
            )
            self.repository.save_projection(
                operation_id=operation_id,
                question_id=question.question_id,
                projection="training_criteria",
                status="failed",
                payload={"validation_error": failure.detail},
                error_category=failure.category,
            )
            return failure
        criterion_audit = self._publish_criterion_draft(
            question=question,
            draft=draft,
            actor_ref=f"model:{str(model_name or 'combined-analysis')}",
            reason="联合题目解析自动发布训练判定点",
            evidence_review_required=bool(
                self.evidence_writer is not None
                and getattr(
                    self.evidence_writer,
                    "criterion_review_required",
                    lambda *_args: False,
                )(operation_id, question.question_id)
            ),
            reference_conflict=(
                str(raw.get("reference_assessment") or "").strip().casefold()
                == "conflict"
            ),
        )
        with self._criterion_audit_lock:
            self._criterion_audits[(str(operation_id), question.question_id)] = (
                criterion_audit
            )
        if criterion_audit["status"] == "failed":
            category = str(criterion_audit.get("category") or "training_criteria")
            detail = f"训练判定资料未能保存（{criterion_audit.get('error_category') or category}）"
            self.repository.save_projection(
                operation_id=operation_id, question_id=question.question_id,
                projection="training_criteria", status="failed",
                payload={"validation_error": detail}, error_category=category,
            )
            return _ProjectionFailure(detail, category)
        payload = draft.to_dict()
        if question.taxonomy_contract.get("question_type_mode") is True and raw.get("question_type_labels") is not None:
            payload["question_type_labels"] = raw["question_type_labels"]
        if type_audit is None:
            type_audit = self._apply_question_type_suggestion(
                operation_id, question, suggestion, model_name=model_name,
            )
        if type_audit is not None:
            payload["question_type_suggestion"] = type_audit
        if raw.get("essay_tasks") and hasattr(self.tag_writer, "write_essay_tasks"):
            accepted_hash = ((prepared or existing).source_content_hash if isinstance(evidence_payload, Mapping)
                             else solution_evidence_source_content_hash(question))
            note = self.tag_writer.write_essay_tasks(question, raw["essay_tasks"], accepted_hash)
            if note:
                self._record_projection_note(operation_id, question.question_id, "essay_tasks_note", note)
        self.repository.save_projection(
            operation_id=operation_id,
            question_id=question.question_id,
            projection="training_criteria",
            status="succeeded",
            payload=payload,
        )
        return None

    def _question_type_suggestion(
        self,
        operation_id: str,
        question: QuestionAnalysisInput,
        raw: Mapping[str, Any],
    ) -> QuestionTypeSuggestion | None:
        """解析模型的题型建议；非法枚举只登记说明，不让可用分析失败。"""

        if "question_type_suggestion" not in raw:
            return None
        try:
            return QuestionTypeSuggestion.from_dict(
                raw.get("question_type_suggestion")
            )
        except ProjectionValidationError:
            self._record_projection_note(
                operation_id,
                question.question_id,
                "question_type_suggestion_note",
                "模型题型建议不是受支持的题型枚举，已按本地题型继续。",
            )
            return None

    def _apply_question_type_suggestion(
        self,
        operation_id: str,
        question: QuestionAnalysisInput,
        suggestion: QuestionTypeSuggestion | None,
        *,
        model_name: str,
    ) -> dict[str, Any] | None:
        """落库题型建议：未确认自动订正，已确认只登记冲突建议。"""

        if suggestion is None:
            return None
        local_type = str(question.tagging_context.question_type or "").strip()
        # 注意：save_tag_analysis 已先清掉非手工的 special_type 行。若模型给出
        # 与旧值相同的子类，这里不能按旧快照提前返回——否则刚被清掉的子类
        # 不会重新写入。子类已确定时一律交给写服务幂等落库（手工子类在写服务
        # 内按 existing_kept 保留）。
        if (
            suggestion.question_type == local_type
            and suggestion.essay_subtype is None
        ):
            return None
        audit: dict[str, Any] = {
            "local_type": local_type,
            "suggested_type": suggestion.question_type,
            "suggested_subtype": suggestion.essay_subtype,
            "reason": suggestion.reason,
            "model_name": str(model_name or ""),
            "action": "not_applied",
        }
        if question.question_type_confirmed:
            # AI 输出只是候选：教师已确认的题型绝不自动改，只登记冲突。
            audit["action"] = "conflict_only"
            return audit
        if self.question_type_writer is None:
            return audit
        try:
            applied = self.question_type_writer.apply(
                question,
                suggestion,
                model_name=model_name,
                operation_id=operation_id,
            )
        except Exception as exc:
            detail = _projection_error_detail(exc)
            self._record_projection_note(
                operation_id,
                question.question_id,
                "question_type_suggestion_note",
                f"题型建议订正写入失败：{detail}",
            )
            audit["action"] = "write_failed"
            return audit
        if isinstance(applied, Mapping):
            audit.update(dict(applied))
        return audit

    def _publish_saved_criterion(
        self,
        question: QuestionAnalysisInput,
    ) -> dict[str, Any]:
        """Publish from the current evidence version without another model call."""

        if self.criterion_module is None or self.evidence_writer is None:
            return {"status": "not_available"}
        load_current = getattr(self.evidence_writer, "load_current", None)
        if not callable(load_current):
            return {"status": "not_available"}
        try:
            evidence = load_current(question)
            if evidence is None:
                return {"status": "not_available"}
            draft = training_criteria_from_solution_evidence(
                evidence,
                question=question,
            )
            return self._publish_criterion_draft(
                question=question,
                draft=draft,
                actor_ref="model:stored-analysis",
                reason="从已保存解题证据发布训练判定点",
            )
        except Exception as exc:
            return {
                "status": "failed",
                "error_category": type(exc).__name__,
            }

    def _publish_criterion_draft(
        self,
        *,
        question: QuestionAnalysisInput,
        draft: TrainingCriteriaDraft,
        actor_ref: str,
        reason: str,
        evidence_review_required: bool = False,
        reference_conflict: bool = False,
    ) -> dict[str, Any]:
        if self.criterion_module is None:
            return {"status": "not_requested"}
        try:
            if self.repair_missing_only:
                existing_workspace = self.criterion_module.read(question)
                current = existing_workspace.get('current_version')
                if existing_workspace.get('state') == 'rejected' or (
                        isinstance(current, Mapping) and current.get('status') == 'rejected'):
                    return {'status': 'needs_review', 'quality_codes': ['teacher_rejected']}
                if (isinstance(current, Mapping) and current.get('status') in {'proposed', 'approved'}
                    and current.get('source_content_hash') == question.criterion_source_content_hash):
                    return {'status': 'needs_review' if current.get('quality_status') != 'passed' else 'succeeded',
                            'version_id': str(current.get('version_id') or ''),
                            'quality_codes': list(current.get('quality_codes') or [])}
            workspace = self.criterion_module.propose(
                question=question,
                draft=draft,
                source_kind="combined_model",
                source_reference=training_criterion_source_reference(
                    question.question_id,
                    draft,
                ),
                actor_ref=actor_ref,
                reason=reason,
            )
            current = (
                workspace.get("current_version")
                if isinstance(workspace, Mapping)
                else None
            )
            quality_status = (
                str(current.get("quality_status") or "")
                if isinstance(current, Mapping)
                else ""
            )
            quality_codes = (
                list(current.get("quality_codes") or [])
                if isinstance(current, Mapping)
                else []
            )
            needs_review = (
                quality_status != "passed"
                or evidence_review_required
                or reference_conflict
            )
            return {
                "status": "needs_review" if needs_review else "succeeded",
                "version_id": (
                    str(current.get("version_id") or "")
                    if isinstance(current, Mapping)
                    else ""
                ),
                "quality_codes": quality_codes,
                "review_reasons": [
                    review_reason
                    for review_reason, active in (
                        ("quality_gate", quality_status != "passed"),
                        ("objective_answer_conflict", evidence_review_required),
                        ("reference_conflict", reference_conflict),
                    )
                    if active
                ],
            }
        except Exception as exc:
            return {
                "status": "failed",
                "error_category": type(exc).__name__,
                "category": "local_storage" if _error_category(exc) == "local_storage" else "training_criteria",
            }

    def _fail_batch(
        self,
        *,
        operation_id: str,
        batch: PlannedAnalysisBatch,
        projection: AnalysisProjection,
        category: str,
        detail: str = "",
        repair_scopes: Mapping[int, frozenset[str]] | None = None,
    ) -> None:
        for question in batch.questions:
            scopes = repair_scopes[question.question_id] if repair_scopes is not None else _selected_projections(projection)
            if detail:
                for selected in scopes:
                    note = "tag_error_detail" if selected == "tag" else "criteria_error_detail"
                    self._record_projection_note(operation_id, question.question_id, note, detail)
            self._fail_question(
                operation_id=operation_id,
                question=question,
                scopes=scopes,
                category=category,
            )

    def _fail_question(
        self,
        *,
        operation_id: str,
        question: QuestionAnalysisInput,
        scopes: Collection[str],
        category: str,
    ) -> None:
        for item in scopes:
            status = self.repository.projection_status(
                operation_id,
                question.question_id,
                item,
            )
            if status in {"succeeded", "not_requested"}:
                continue
            self.repository.save_projection(
                operation_id=operation_id,
                question_id=question.question_id,
                projection=item,
                status=(
                    "cancelled"
                    if category == "cancelled"
                    else "failed"
                ),
                error_category=category,
            )


def plan_analysis_batches(
    questions: Sequence[QuestionAnalysisInput],
    *,
    projection: AnalysisProjection = "both",
    max_input_tokens: int = 12_000,
    max_output_tokens: int = 5_000,
) -> tuple[PlannedAnalysisBatch, ...]:
    selected = _projection(projection)
    batches: list[PlannedAnalysisBatch] = []
    current: list[QuestionAnalysisInput] = []
    current_input = 0
    current_output = 0

    def flush() -> None:
        nonlocal current, current_input, current_output
        if current:
            batches.append(
                PlannedAnalysisBatch(
                    questions=tuple(current),
                    estimated_input_tokens=current_input,
                    estimated_output_tokens=current_output,
                )
            )
        current = []
        current_input = 0
        current_output = 0

    formats: dict[str, list[QuestionAnalysisInput]] = {}
    for question in questions:
        result_format = question.question_type_group if selected == "both" and question.clear_exam_result() else ""
        formats.setdefault(result_format, []).append(question)
    for group in formats.values():
        for question in group:
            estimate_in, estimate_out = _token_estimate(question, selected)
            group_limit = _question_batch_limit(question)
            if current and (
                len(current) >= group_limit
                or current_input + estimate_in > max_input_tokens
                or current_output + estimate_out > max_output_tokens
                or _question_batch_limit(current[0]) != group_limit
            ):
                flush()
            current.append(question)
            current_input += estimate_in
            current_output += estimate_out
            if len(current) >= group_limit:
                flush()
        flush()
    return tuple(batches)


def _append_answer_unit(
    units: list[tuple[str, tuple[str, ...]]],
    canonical: object,
    equivalents: object,
) -> None:
    value = str(canonical or "").strip()
    if not value:
        return
    accepted = tuple(
        item for item in _text_tuple(equivalents) if item != value
    )
    units.append((value, accepted))


def _objective_answer_units_from_mapping(
    answer: Mapping[str, Any],
    *,
    fallback: str,
) -> tuple[tuple[str, tuple[str, ...]], ...]:
    units: list[tuple[str, tuple[str, ...]]] = []
    raw_parts = answer.get("parts")
    if isinstance(raw_parts, list):
        for raw_part in raw_parts:
            if not isinstance(raw_part, Mapping):
                continue
            values = _text_tuple(raw_part.get("answer_values"))
            if values:
                for value in values:
                    _append_answer_unit(units, value, ())
                continue
            _append_answer_unit(
                units,
                _first_text(
                    raw_part,
                    "canonical_answer",
                    "answer",
                    "correct_answer",
                ),
                raw_part.get("accepted_forms")
                or raw_part.get("equivalent_answers"),
            )
    if not units:
        values = _text_tuple(answer.get("answer_values"))
        if values:
            for value in values:
                _append_answer_unit(units, value, ())
    if not units:
        _append_answer_unit(
            units,
            _first_text(
                answer,
                "canonical_answer",
                "answer",
                "correct_answer",
            ),
            answer.get("accepted_forms")
            or answer.get("equivalent_answers"),
        )
    if not units:
        _append_answer_unit(units, fallback, ())
    return tuple(units)


def _answer_only_training_draft(
    *,
    question: QuestionAnalysisInput,
    answer_units: Sequence[tuple[str, tuple[str, ...]]],
    rationale: str,
    confidence: float,
    source_kind: Literal["combined_model", "confirmed_rubric_adapter"],
    question_type_group: str | None = None,
    source_content_hash: str | None = None,
) -> TrainingCriteriaDraft:
    multiple = len(answer_units) > 1
    points = tuple(
        TrainingCriterionPoint(
            point_id=(
                f"answer-unit-{index}"
                if multiple
                else "objective-answer"
            ),
            target=(
                f"给出第 {index} 个正确或等价答案"
                if multiple
                else "给出正确或等价答案"
            ),
            observable_evidence=canonical,
            equivalent_rules=equivalents,
            counterexamples=(),
        )
        for index, (canonical, equivalents) in enumerate(
            answer_units,
            start=1,
        )
    )
    return TrainingCriteriaDraft(
        schema_version="training-criteria-draft-v1",
        question_id=question.question_id,
        source_content_hash=(question.criterion_source_content_hash
                             if source_content_hash is None else source_content_hash),
        question_type=question_type_group or question.question_type_group,
        points=points,
        auxiliary_rules=(),
        rationale=rationale,
        confidence=confidence,
        source_kind=source_kind,
    )


def _judgment_points_draft(
    *,
    training_criteria: TrainingCriteriaDraft,
    evidence: QuestionSolutionEvidence,
) -> TrainingCriteriaDraft:
    _reject_score_fields(evidence.to_dict())
    points = training_criteria.points
    if any(point.answer_kind == "conditions" for part in evidence.parts for point in part.evidence_points):
        points = tuple(
            TrainingCriterionPoint(
                point_id=point.evidence_point_id,
                target=point.target,
                observable_evidence=point.observable_evidence,
                equivalent_rules=point.equivalent_rules,
                counterexamples=point.counterexamples,
                depends_on=point.depends_on,
                answer_kind=point.answer_kind,
            )
            for part in evidence.parts for point in part.evidence_points
        )
    return TrainingCriteriaDraft(
        schema_version=JUDGMENT_POINTS_SCHEMA,
        question_id=training_criteria.question_id,
        source_content_hash=training_criteria.source_content_hash,
        question_type=training_criteria.question_type,
        points=points,
        auxiliary_rules=training_criteria.auxiliary_rules,
        rationale=training_criteria.rationale,
        confidence=training_criteria.confidence,
        source_kind=training_criteria.source_kind,
        embedded_evidence_json=json.dumps(
            evidence.to_dict(),
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ),
    )


def criteria_from_confirmed_rubric(
    *,
    question: QuestionAnalysisInput,
    rubric_question: Mapping[str, Any],
    answer_key: Mapping[str, Any] | None = None,
) -> TrainingCriteriaDraft:
    answer = dict(answer_key or {})
    has_conditions = any(
        step.get("answer_kind") == "conditions"
        for part in rubric_question.get("parts", []) if isinstance(part, Mapping)
        for step in part.get("steps", []) if isinstance(step, Mapping)
    )
    if not has_conditions and not rubric_question.get("source_evidence_version_id") and question.objective_response_shape in {
        "single_choice",
        "single_blank",
        "multiple_blank",
    }:
        answer_units = _objective_answer_units_from_mapping(
            answer,
            fallback=str(question.tagging_context.answer_text or "").strip(),
        )
        if question.objective_response_shape == "single_choice":
            answer_units = answer_units[:1]
        if not answer_units:
            raise ProjectionValidationError(
                "confirmed rubric cannot be converted without an answer"
            )
        return _answer_only_training_draft(
            question=question,
            answer_units=answer_units,
            rationale="由教师已确认的正式评分依据本地去分值转换。",
            confidence=1.0,
            source_kind="confirmed_rubric_adapter",
        )
    candidates: list[tuple[int | None, Mapping[str, Any]]] = []
    parts = rubric_question.get("parts")
    multi_part = isinstance(parts, list) and len(parts) > 1
    if isinstance(parts, list):
        for part_index, part in enumerate(parts, start=1):
            if not isinstance(part, Mapping):
                continue
            steps = part.get("steps")
            if isinstance(steps, list):
                candidates.extend(
                    (part_index, item)
                    for item in steps
                    if isinstance(item, Mapping)
                )
    if not candidates:
        steps = rubric_question.get("steps")
        if isinstance(steps, list):
            candidates.extend(
                (None, item) for item in steps if isinstance(item, Mapping)
            )
    points: list[TrainingCriterionPoint] = []
    for index, (part_index, step) in enumerate(candidates, start=1):
        target = _first_text(
            step,
            "core_goal",
            "goal",
            "criterion",
            "description",
            "title",
        )
        required = _text_tuple(step.get("required_elements"))
        if not target and required:
            target = required[0]
        if not target:
            continue
        step_id = str(step.get("step_id") or f"step-{index}")
        if multi_part and part_index is not None:
            # 多小问的 rubric 每个小问内 step_id 从 S1 重新编号，平铺后会撞号；
            # 带上小问序号使判定点编号与评分标准的小问结构一一对应且天然唯一。
            point_id = _safe_point_id(f"p{part_index}-{step_id}")
        else:
            point_id = _safe_point_id(step_id)
        points.append(
            TrainingCriterionPoint(
                point_id=point_id,
                target=target,
                observable_evidence=(
                    "；".join(required) if required else target
                ),
                equivalent_rules=_text_tuple(
                    (step.get("equivalent_rules") if has_conditions else None)
                    or step.get("alternative_methods")
                    or step.get("equivalent_answers")
                ),
                counterexamples=_text_tuple(step.get("counterexamples")) if has_conditions else (),
                answer_kind=step.get("answer_kind", "fixed"),
            )
        )
    if not points:
        canonical = _first_text(
            answer,
            "canonical_answer",
            "answer",
            "correct_answer",
        ) or str(question.tagging_context.answer_text or "").strip()
        if not canonical:
            raise ProjectionValidationError(
                "confirmed rubric cannot be converted without an answer"
            )
        points.append(
            TrainingCriterionPoint(
                point_id="p-answer",
                target="给出正确或等价答案",
                observable_evidence=canonical,
                equivalent_rules=_text_tuple(
                    answer.get("accepted_forms")
                    or answer.get("equivalent_answers")
                ),
                counterexamples=(),
            )
        )
    if len({point.point_id for point in points}) != len(points):
        points = [
            TrainingCriterionPoint(
                point_id=f"{point.point_id}-{index}",
                target=point.target,
                observable_evidence=point.observable_evidence,
                equivalent_rules=point.equivalent_rules,
                counterexamples=point.counterexamples,
                answer_kind=point.answer_kind,
            )
            for index, point in enumerate(points, start=1)
        ]
    return TrainingCriteriaDraft(
        schema_version="training-criteria-draft-v1",
        question_id=question.question_id,
        source_content_hash=question.criterion_source_content_hash,
        question_type=question.question_type_group,
        points=tuple(points),
        auxiliary_rules=(),
        rationale="由教师已确认的正式评分依据本地去分值转换。",
        confidence=1.0,
        source_kind="confirmed_rubric_adapter",
    )


def training_criteria_from_solution_evidence(
    evidence: QuestionSolutionEvidence,
    *,
    question: QuestionAnalysisInput,
    objective_response_shape: ObjectiveResponseShape | None = None,
    question_type_group: str | None = None,
) -> TrainingCriteriaDraft:
    """Project rich evidence to the existing score-free criterion contract."""

    if evidence.question_id != question.question_id:
        raise ProjectionValidationError(
            "solution evidence belongs to another question"
        )
    # This is a projection of saved evidence. Its source identity is copied;
    # publishers check the current question once at their write boundary.
    # 题型建议被采纳时用真实题组与作答形态投影，否则保持本地推导结果。
    response_shape = objective_response_shape or question.objective_response_shape
    type_group = question_type_group or question.question_type_group
    if response_shape in {"single_choice", "single_blank"}:
        canonical = next(
            (
                part.canonical_answer
                for part in evidence.parts
                if str(part.canonical_answer or "").strip()
            ),
            str(question.tagging_context.answer_text or "").strip(),
        )
        if not canonical:
            raise ProjectionValidationError(
                "objective evidence cannot be converted without an answer"
            )
        accepted_forms = tuple(
            dict.fromkeys(
                form
                for part in evidence.parts
                for form in part.accepted_forms
                if form != canonical
            )
        )
        return _judgment_points_draft(
            training_criteria=_answer_only_training_draft(
                question=question,
                answer_units=((canonical, accepted_forms),),
                rationale="客观题仅依据答案生成训练判定点。",
                confidence=evidence.confidence,
                source_kind="combined_model",
                question_type_group=type_group,
                source_content_hash=evidence.source_content_hash,
            ),
            evidence=evidence,
        )
    if response_shape == "multiple_blank":
        answer_units: list[tuple[str, tuple[str, ...]]] = []
        for part in evidence.parts:
            if part.response_mode == "exact_objective":
                _append_answer_unit(
                    answer_units,
                    part.canonical_answer,
                    part.accepted_forms,
                )
                continue
            anchors = [
                point.answer_anchor
                for point in part.evidence_points
                if str(point.answer_anchor or "").strip()
            ]
            if anchors:
                for anchor in anchors:
                    _append_answer_unit(answer_units, anchor, ())
            else:
                _append_answer_unit(answer_units, part.full_answer, ())
        if not answer_units:
            raise ProjectionValidationError(
                "fill-blank evidence cannot be converted without answers"
            )
        return _judgment_points_draft(
            training_criteria=_answer_only_training_draft(
                question=question,
                answer_units=tuple(answer_units),
                rationale="填空题仅依据各独立答案生成训练判定点。",
                confidence=evidence.confidence,
                source_kind="combined_model",
                question_type_group=type_group,
                source_content_hash=evidence.source_content_hash,
            ),
            evidence=evidence,
        )
    points = tuple(
        TrainingCriterionPoint(
            point_id=point.evidence_point_id,
            target=point.target,
            observable_evidence=point.observable_evidence,
            equivalent_rules=point.equivalent_rules,
            counterexamples=point.counterexamples,
            depends_on=point.depends_on,
            answer_kind=point.answer_kind,
        )
        for part in evidence.parts
        for point in part.evidence_points
    )
    return _judgment_points_draft(
        training_criteria=TrainingCriteriaDraft(
            schema_version=LEGACY_CRITERIA_SCHEMA,
            question_id=question.question_id,
            source_content_hash=evidence.source_content_hash,
            question_type=type_group,
            points=points,
            auxiliary_rules=evidence.auxiliary_rules,
            rationale=evidence.rationale,
            confidence=evidence.confidence,
            source_kind="combined_model",
        ),
        evidence=evidence,
    )


def training_criterion_source_reference(
    question_id: int,
    draft: TrainingCriteriaDraft,
) -> str:
    """Build the idempotency key shared by every criterion publisher."""

    return (
        "combined-analysis:"
        f"{int(question_id)}:{draft.source_content_hash}:"
        f"{_hash_payload(draft.to_dict())}"
    )


def _content_text(value: object) -> str:
    # Asset bodies are hashed separately. Removing this controlled path token
    # must not change mathematical text or whitespace inside a formula.
    text = str(value or "").replace("\r\n", "\n").replace("\r", "\n")
    return re.sub(r"\[\[IMAGE:[^\]]+\]\]", "", text, flags=re.I).strip()


_WORD_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_MATH_NS = "http://schemas.openxmlformats.org/officeDocument/2006/math"
_WORD_CONTENT_CACHE = ResultCache(limit=128, max_bytes=8 * 1024 * 1024)
_WORD_CONTENT_CACHE_INPUT_LIMIT = 64 * 1024


def _math_content(node: ET.Element) -> Any:
    if not node.tag.startswith(f"{{{_MATH_NS}}}"):
        return None
    if node.tag == f"{{{_MATH_NS}}}ctrlPr":
        return None
    return {
        "type": node.tag.rsplit("}", 1)[-1],
        "attributes": {
            key.rsplit("}", 1)[-1]: value
            for key, value in sorted(node.attrib.items())
            if key.startswith(f"{{{_MATH_NS}}}")
        },
        "text": (node.text or "") if node.tag == f"{{{_MATH_NS}}}t" else "",
        "children": [
            content for child in node
            if (content := _math_content(child)) is not None
        ],
    }


def _word_content(xml: str, plain_text: str) -> list[Any]:
    if len(xml) + len(plain_text) > _WORD_CONTENT_CACHE_INPUT_LIMIT:
        return _parse_word_content(xml, plain_text)
    return _WORD_CONTENT_CACHE.get_or_compute(
        (xml, plain_text), lambda: _parse_word_content(xml, plain_text),
    )


def _parse_word_content(xml: str, plain_text: str) -> list[Any]:
    try:
        root = ET.fromstring(xml)
    except ET.ParseError as exc:
        raise ValueError("题目 Word 内容损坏，不能核对公式内容") from exc
    result: list[Any] = []
    word_text: list[str] = []
    for node in root.iter():
        if node.tag == f"{{{_WORD_NS}}}t":
            word_text.append(node.text or "")
        elif node.tag == f"{{{_WORD_NS}}}tab":
            word_text.append("\t")
        elif node.tag == f"{{{_WORD_NS}}}br":
            word_text.append("\n")
        elif node.tag == f"{{{_MATH_NS}}}oMath":
            result.append({"math": _math_content(node)})
        elif node.tag == f"{{{_WORD_NS}}}tbl":
            result.append({"table": [
                [
                    _content_text("".join(
                        item.text or "" for item in cell.iter()
                        if item.tag in {f"{{{_WORD_NS}}}t", f"{{{_MATH_NS}}}t"}
                    ))
                    for cell in row.findall(f"{{{_WORD_NS}}}tc")
                ]
                for row in node.findall(f"{{{_WORD_NS}}}tr")
            ]})
        elif node.tag == f"{{{_WORD_NS}}}r":
            position = node.find(f"{{{_WORD_NS}}}rPr/{{{_WORD_NS}}}vertAlign")
            if position is not None:
                value = position.get(f"{{{_WORD_NS}}}val")
                if value in {"subscript", "superscript"}:
                    result.append({"position": value, "text": "".join(
                        item.text or "" for item in node.iter(f"{{{_WORD_NS}}}t")
                    )})
    native_text = _content_text("".join(word_text))
    if native_text and native_text != plain_text:
        result.append({"word_text": native_text})
    return result


def _block_content(
    blocks: Sequence[Mapping[str, Any]], plain_text: str,
) -> dict[str, Any]:
    texts: list[str] = []
    structures: list[Any] = []
    for block in blocks:
        text = _content_text(block.get("text"))
        if text:
            texts.append(text)
        xml = str(block.get("xml") or "").strip()
        if xml:
            structures.extend(_word_content(xml, text))
    content: dict[str, Any] = {}
    block_text = "\n".join(texts)
    if block_text and block_text != plain_text:
        content["text"] = block_text
    if structures:
        content["structures"] = structures
    return content


_SOURCE_CONTENT_REUSE_LIMIT = 1024


class _SourceContentHashReuse(threading.local):
    def __init__(self) -> None:
        self.values: OrderedDict[bytes, Any] = OrderedDict()

    def merge_worker_values(self, workers: Iterable[Mapping[bytes, Any]]) -> None:
        """Accept completed worker tables after their executor has stopped."""
        values = self.values
        seen: set[int] = set()
        for worker in workers:
            if worker is values or id(worker) in seen:
                continue
            seen.add(id(worker))
            for key, result in worker.items():
                values[key] = result
                values.move_to_end(key)
                while len(values) > _SOURCE_CONTENT_REUSE_LIMIT:
                    values.popitem(last=False)


_SOURCE_CONTENT_REUSE: ContextVar[_SourceContentHashReuse | None] = ContextVar(
    "source_content_hash_reuse", default=None,
)


@contextmanager
def source_content_hash_reuse() -> Iterator[_SourceContentHashReuse]:
    """Reuse immutable source checks only within this read batch.

    A copied context gives each asset-loading thread its own bounded table.
    Loaders can transfer completed worker values before the batch ends.
    """
    existing = _SOURCE_CONTENT_REUSE.get()
    if existing is not None:
        yield existing
        return
    reuse = _SourceContentHashReuse()
    token = _SOURCE_CONTENT_REUSE.set(reuse)
    try:
        yield reuse
    finally:
        reuse.values.clear()
        _SOURCE_CONTENT_REUSE.reset(token)


def _source_content_reuse_key(
    question: QuestionAnalysisInput, *, current_only: bool,
) -> bytes:
    context = question.tagging_context
    image_hashes = tuple(
        (image.role, image.mime_type, image.sha256) for image in question.images
    )
    if current_only:
        value = (
            context.question_text, context.answer_text, context.question_type,
            context.has_images, question.semantic_source,
            question.word_question_blocks or question.rich_question_blocks,
            question.word_answer_blocks or question.rich_answer_blocks,
            image_hashes, question.reference_solution,
        )
    else:
        value = (
            question.question_id, context, question.question_type_confirmed,
            question.semantic_source, question.rich_question_blocks,
            question.rich_answer_blocks, question.word_question_blocks,
            question.word_answer_blocks, image_hashes, question.reference_solution,
            question.repair_context,
            (question.taxonomy_snapshot.question_id,
             question.taxonomy_snapshot.content_hash),
        )
    def encode_context(item: object):
        if type(item) is TaggingContext:
            return {member.name: getattr(item, member.name) for member in dataclass_fields(item)}
        raise TypeError("unsupported source content reuse key")

    # Use the JSON encoder's native traversal instead of a Python call and
    # several digest updates for every scalar. This is only a reuse key;
    # the actual paid-input/content hash and all its validation stay unchanged.
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True,
                         separators=(",", ":"), default=encode_context).encode("utf-8")
    return hashlib.sha256(encoded).digest()


def _reuse_source_content(
    question: QuestionAnalysisInput | Mapping[str, Any], namespace: str,
    compute: Callable[[], Any], *, current_only: bool = False,
) -> Any:
    reuse = _SOURCE_CONTENT_REUSE.get()
    if reuse is None or not isinstance(question, QuestionAnalysisInput):
        return compute()
    try:
        content_key = _source_content_reuse_key(question, current_only=current_only)
        key = hashlib.sha256(namespace.encode("utf-8") + b"\0" + content_key).digest()
    except (TypeError, ValueError, RecursionError, AttributeError, RuntimeError):
        return compute()
    values = reuse.values
    if key in values:
        values.move_to_end(key)
        return values[key]
    # Failed computations never enter the table. Preserve every source error.
    result = compute()
    values[key] = result
    values.move_to_end(key)
    while len(values) > _SOURCE_CONTENT_REUSE_LIMIT:
        values.popitem(last=False)
    return result


def question_content_hash(
    question: QuestionAnalysisInput | Mapping[str, Any],
) -> str:
    """Hash question meaning, excluding storage, taxonomy and layout state.

    A row mapping can describe text-only content. For image or Word content,
    callers must supply loaded images and blocks to check the complete body.
    """
    return _reuse_source_content(
        question, "current", lambda: _compute_question_content_hash(question),
        current_only=True,
    )


def _compute_question_content_hash(
    question: QuestionAnalysisInput | Mapping[str, Any],
) -> str:
    if isinstance(question, QuestionAnalysisInput):
        source: Mapping[str, Any] = {
            "question_text": question.tagging_context.question_text,
            "answer_text": question.tagging_context.answer_text,
            "question_type": question.tagging_context.question_type,
            "has_images": question.tagging_context.has_images,
            "semantic_source": question.semantic_source,
            "question_blocks": question.word_question_blocks or question.rich_question_blocks,
            "answer_blocks": question.word_answer_blocks or question.rich_answer_blocks,
            "images": question.images,
            "reference_solution": question.reference_solution,
        }
    else:
        source = question
    question_text = _content_text(source.get("question_text"))
    answer_text = _content_text(source.get("answer_text"))
    images = []
    for image in source.get("images") or source.get("image_hashes") or ():
        if isinstance(image, QuestionAnalysisImage):
            images.append({"role": image.role, "sha256": image.sha256})
        else:
            images.append({"role": image["role"], "sha256": image["sha256"]})
    reference = source.get("reference_solution") or {}
    reference_text = _content_text(reference.get("text"))
    reference_blocks = _block_content(reference.get("rich_blocks") or (), reference_text)
    payload: dict[str, Any] = {
        "question_text": question_text,
        "answer_text": answer_text,
        "question_type": _content_text(source.get("question_type")),
        "question_content": _block_content(
            source.get("word_question_blocks") or source.get("rich_question_blocks")
            or source.get("question_blocks") or (), question_text,
        ),
        "answer_content": _block_content(
            source.get("word_answer_blocks") or source.get("rich_answer_blocks")
            or source.get("answer_blocks") or (), answer_text,
        ),
        "images": images,
    }
    if source.get("has_images") and not images:
        payload["unresolved_images"] = True
    if source.get("semantic_source") == "images":
        payload["semantic_source"] = "images"
    if reference_text or reference_blocks:
        payload["reference_solution"] = {"text": reference_text, **reference_blocks}
    return _hash_payload(payload)


def legacy_tag_source_content_hash(question: QuestionAnalysisInput) -> str:
    """Reproduce the stored tag hash that included model-written tags."""
    return _legacy_tag_source_content_hash(question, include_tags=True)


def _legacy_tag_source_content_hash(
    question: QuestionAnalysisInput, *, include_tags: bool,
) -> str:
    # Keep the historical field set fixed when current model inputs gain metadata.
    serialized_context = question.tagging_context.to_dict()
    context = {
        key: serialized_context[key]
        for key in (
            "question_text", "answer_text", "question_number", "question_type",
            "grade", "semester", "textbook_version", "curriculum_volume_id",
            "exam_type", "district", "has_images", "corpus_stats",
        )
    }
    if include_tags:
        context["existing_tags"] = serialized_context["existing_tags"]
        context["existing_tags_by_dimension"] = serialized_context["existing_tags_by_dimension"]
    return _hash_payload(
        {
            "question_id": question.question_id,
            "tagging_context": context,
            "question_type_confirmed": question.question_type_confirmed,
            **(
                {"semantic_source": "images"}
                if question.semantic_source == "images"
                else {}
            ),
            "explicit_part_labels": list(_numbered_part_labels(question.tagging_context.question_text)),
            "rich_question_blocks": question.rich_question_blocks,
            "rich_answer_blocks": question.rich_answer_blocks,
            "image_hashes": [
                {
                    "role": image.role,
                    "mime_type": image.mime_type,
                    "sha256": image.sha256,
                }
                for image in question.images
            ],
            "reference_solution": question.reference_solution,
        }
    )


def _legacy_solution_evidence_source_content_hash(
    question: QuestionAnalysisInput,
) -> str:
    context = question.tagging_context
    return _hash_payload(
        {
            "question_text": context.question_text,
            "answer_text": context.answer_text,
            "question_type": context.question_type,
            "has_images": context.has_images,
            "rich_question_blocks": question.rich_question_blocks,
            "rich_answer_blocks": question.rich_answer_blocks,
            "image_hashes": [
                {
                    "role": image.role,
                    "mime_type": image.mime_type,
                    "sha256": image.sha256,
                }
                for image in question.images
            ],
        }
    )


def _legacy_criterion_source_content_hash(question: QuestionAnalysisInput) -> str:
    context = question.tagging_context
    return _hash_payload({
        "question_id": question.question_id,
        "question_text": context.question_text,
        "answer_text": context.answer_text,
        "question_type": context.question_type,
        "question_type_confirmed": question.question_type_confirmed,
        **({"semantic_source": "images"} if question.semantic_source == "images" else {}),
        "explicit_part_labels": list(_numbered_part_labels(context.question_text)),
        "has_images": context.has_images,
        "rich_question_blocks": question.rich_question_blocks,
        "rich_answer_blocks": question.rich_answer_blocks,
        "reference_solution": question.reference_solution,
        "image_hashes": [{"role": image.role, "mime_type": image.mime_type,
                          "sha256": image.sha256} for image in question.images],
    })


def compatible_source_content_hashes(
    question: QuestionAnalysisInput,
    *,
    kind: Literal["tag", "training_criteria", "solution_evidence"],
) -> frozenset[str]:
    """Recognise supported stored source hashes at the read boundary only."""
    return _reuse_source_content(
        question, f"compatible:{kind}",
        lambda: _compute_compatible_source_content_hashes(question, kind=kind),
    )


def _compute_compatible_source_content_hashes(
    question: QuestionAnalysisInput,
    *,
    kind: Literal["tag", "training_criteria", "solution_evidence"],
) -> frozenset[str]:
    current = question_content_hash(question)
    if kind in {"tag", "training_criteria"}:
        hashes = {current}
        for confirmed in (False, True):
            source = dataclass_replace(question, question_type_confirmed=confirmed)
            if kind == "tag":
                hashes.update((_legacy_tag_source_content_hash(source, include_tags=False),
                               legacy_tag_source_content_hash(source)))
            else:
                hashes.add(_legacy_criterion_source_content_hash(source))
        return frozenset(hashes)
    if kind == "solution_evidence":
        return frozenset((current, _legacy_solution_evidence_source_content_hash(question)))
    raise ValueError("source content hash kind is invalid")


def source_content_hash_matches(
    question: QuestionAnalysisInput, stored_hash: str, *,
    kind: Literal["tag", "training_criteria", "solution_evidence"],
) -> bool:
    return stored_hash in compatible_source_content_hashes(question, kind=kind)


def _saved_request_question(
    question: QuestionAnalysisInput, stored_hash: str, result: Mapping[str, Any], persisted: object,
) -> QuestionAnalysisInput | None:
    if source_content_hash_matches(question, stored_hash, kind="tag"):
        return question
    suggestion = result.get("question_type_suggestion")
    audit = persisted.get("question_type_suggestion") if isinstance(persisted, Mapping) else None
    if (not isinstance(suggestion, Mapping) or not isinstance(audit, Mapping)
            or audit.get("action") != "applied" or question.question_type_confirmed
            or audit.get("suggested_type") != suggestion.get("question_type")
            or suggestion.get("question_type") != question.tagging_context.question_type):
        return None
    # The caller already verified the operation's saved current source. Only
    # a type change explained by this response may differ from the request.
    original = question.with_question_type(str(audit.get("local_type") or ""))
    return original if source_content_hash_matches(original, stored_hash, kind="tag") else None


def solution_evidence_source_content_hash(question: QuestionAnalysisInput) -> str:
    return question_content_hash(question)


def rubric_skeleton_from_solution_evidence(
    evidence: QuestionSolutionEvidence,
    *,
    question_ref: str | None = None,
) -> dict[str, Any]:
    """Build a rubric-shaped, deliberately unallocated scoring skeleton."""

    return {
        "schema_version": "solution-evidence-rubric-skeleton-v1",
        "question_id": str(question_ref or evidence.question_id),
        "source_evidence_version_id": evidence.version_id,
        "source_content_hash": evidence.source_content_hash,
        "parts": [
            {
                "part_id": part.part_id,
                "part_label": part.label,
                "response_mode": part.response_mode,
                "require_final_answer": bool(
                    part.canonical_answer or part.full_answer
                ),
                "allow_alternative_methods": part.allow_alternative_methods,
                "deduction_policy": list(part.deduction_policy),
                "proof_obligations": list(part.proof_obligations),
                "visual_requirements": list(part.visual_requirements),
                "steps": [
                    {
                        "step_id": point.evidence_point_id,
                        # evidence_point_ids 是该步覆盖的题库证据点；赋分合并步骤时
                        # 合并 id 列表，不得删除（§7.1 引用而非重写）。
                        "evidence_point_ids": [point.evidence_point_id],
                        # core_goal 是学生必须达成的数学目标；
                        # required_elements 只收可核验的作答成果，
                        # 参考解法说明与定位锚点留在答案侧 step_milestones，
                        # 不作为学生必写清单。
                        **({"answer_kind": "conditions"} if point.answer_kind == "conditions" else {}),
                        "core_goal": point.target,
                        "required_elements": list(
                            _text_tuple((point.observable_evidence,))
                        ),
                        "depends_on": list(point.depends_on),
                        "equivalent_rules": list(point.equivalent_rules),
                        "counterexamples": list(point.counterexamples),
                        # 步骤扣分规则只含该步反例；小问级通用扣分政策
                        # 保留在 part.deduction_policy，不复制到每一步。
                        "deduction_rules": list(point.counterexamples),
                    }
                    for point in part.evidence_points
                ],
            }
            for part in evidence.parts
        ],
        "allocation_status": "unassigned",
    }


def answer_key_skeleton_from_solution_evidence(
    evidence: QuestionSolutionEvidence,
    *,
    question_ref: str | None = None,
) -> dict[str, Any]:
    """Project the same evidence into a complete, score-free answer key."""

    return {
        "schema_version": "solution-evidence-answer-key-v1",
        "question_id": str(question_ref or evidence.question_id),
        "source_evidence_version_id": evidence.version_id,
        "source_content_hash": evidence.source_content_hash,
        "parts": [
            {
                "part_id": part.part_id,
                **({"answer_kind": "conditions"} if len(part.evidence_points) == 1
                    and part.evidence_points[0].answer_kind == "conditions" else {}),
                "answer": part.full_answer or part.canonical_answer,
                "canonical_answer": part.canonical_answer,
                "accepted_forms": list(part.accepted_forms),
                "analysis": part.full_answer,
                "step_milestones": [
                    {
                        "step_id": point.evidence_point_id,
                        "step_index": point.step_index,
                        **({"answer_kind": "conditions"} if point.answer_kind == "conditions" else {}),
                        "target": point.target,
                        "justification": point.justification,
                        "answer_anchor": point.answer_anchor,
                        "observable_evidence": point.observable_evidence,
                        "depends_on": list(point.depends_on),
                        "equivalent_rules": list(point.equivalent_rules),
                    }
                    for point in part.evidence_points
                ],
                "proof_obligations": list(part.proof_obligations),
                "visual_requirements": list(part.visual_requirements),
            }
            for part in evidence.parts
        ],
    }


def grading_config_skeleton_from_solution_evidence(
    evidence: QuestionSolutionEvidence,
    *,
    question_ref: str | None = None,
) -> dict[str, Any]:
    """Return the paired rubric/answer-key source for later whole-paper allocation."""

    return {
        "rubric_question": rubric_skeleton_from_solution_evidence(
            evidence,
            question_ref=question_ref,
        ),
        "answer_key_question": answer_key_skeleton_from_solution_evidence(
            evidence,
            question_ref=question_ref,
        ),
    }


class TagOnlyV1ResultAdapter:
    """Compatibility Adapter that exposes an old tag result at the new seam."""

    @staticmethod
    def adapt(
        question_id: int,
        result: object,
    ) -> Mapping[str, Any]:
        analysis = getattr(result, "analysis", None)
        if not bool(getattr(result, "ok", False)) or not isinstance(
            analysis,
            TagAnalysis,
        ):
            raise ProjectionValidationError("tag-only-v1 result is invalid")
        return {
            "question_id": int(question_id),
            "tag_analysis": analysis.to_dict(),
        }


# Leave room for the fixed enums in the same Structured Outputs schema.
_MAX_COMBINED_ENUM_IDS = 950
_COMBINED_OUTPUT_VERSION = "v6"
_CONTROLLED_DIMENSIONS = (
    "knowledge",
    "method",
    "thought",
    "ability",
    "model",
    "special_type",
    "curriculum",
)


def _ordered_unique_strings(values: Iterable[object]) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    for value in values:
        text = str(value or "").strip()
        if not text or text in seen:
            continue
        seen.add(text)
        result.append(text)
    return result


def _question_type_candidate_contract(
    contract: QuestionTaxonomySnapshot | Mapping[str, Any],
) -> QuestionTaxonomySnapshot | Mapping[str, Any]:
    """Extend the captured import vocabulary using its pinned release only."""
    if contract.get("question_type_mode") is True:
        return contract
    release_id = str(contract.get("knowledge_graph_release_id") or "")
    if not release_id:
        return contract
    from question_bank.knowledge_graph_release.loader import (
        load_release_for_taxonomy_revision,
    )

    try:
        release = load_release_for_taxonomy_revision(int(
            contract.get("knowledge_catalog_revision")
            or contract.get("taxonomy_revision") or 0
        ))
    except ValueError:
        return contract
    if release.release_id != release_id:
        return contract
    type_nodes = [
        node for node in release.payload.get("core_nodes", [])
        if is_type_key(node.get("stable_key")) and node.get("status") == "active"
    ]
    if not type_nodes:
        return contract
    volume = contract.get("curriculum_volume") or {}
    section_ids = {
        str(section.get("knowledge_id") or section.get("id") or "")
        for section in volume.get("sections", [])
    }
    candidates = dict(contract.get("candidates") or {})
    knowledge = [dict(item) for item in candidates.get("knowledge", [])]
    if not section_ids:
        section_ids = {str(item.get("parent_id") or "") for item in knowledge}
        section_ids.update(
            str(item.get("id") or "") for item in knowledge if item.get("level") == 2
        )
    parent_of = {
        str(edge.get("source_key")): str(edge.get("target_key"))
        for edge in release.payload.get("relations", [])
        if edge.get("relation_type") == "parent"
    }
    selected = [
        node for node in type_nodes if parent_of.get(node["stable_key"]) in section_ids
    ]
    if not selected:
        return contract
    # Old leaves remain retrieval hints; skills and prerequisite sections keep
    # their established evidence semantics.
    knowledge = [item for item in knowledge if not is_type_key(item.get("id"))]
    for node in selected:
        knowledge.append({
            "id": node["stable_key"],
            "name": node["display_name"],
            "usage": "mapped",
            "parent_id": parent_of[node["stable_key"]],
            **{key: str(node.get(key) or "") for key in (
                "definition", "include_scope", "exclude_scope", "observable_evidence",
            )},
        })
    candidates["knowledge"] = knowledge
    result = dict(contract)
    result.update(question_type_mode=True, candidates=candidates)
    allowed = dict(result.get("allowed_term_ids") or {})
    allowed["knowledge"] = [item["id"] for item in knowledge]
    result["allowed_term_ids"] = allowed
    result["candidate_fingerprint"] = _hash_payload({
        "release_id": release_id, "allowed_term_ids": allowed,
    })
    return result


def validate_question_type_labels(
    labels: object,
    contract: Mapping[str, Any],
) -> dict[str, Any]:
    """Check labels against the same question-bound vocabulary as evidence."""
    fields = (
        "primary_type_id", "secondary_type_ids", "proposed_type_name", "reason",
    )
    if not isinstance(labels, Mapping) or not all(key in labels for key in fields):
        raise ProjectionValidationError("question_type_labels fields are invalid")
    # Preserve the required business fields; extra provider metadata is not a
    # reason to discard paid analysis or reject an otherwise valid no-match.
    labels = {key: labels[key] for key in fields}
    primary = labels["primary_type_id"]
    secondary = labels["secondary_type_ids"]
    proposed = labels["proposed_type_name"]
    reason = labels["reason"]
    if not all(isinstance(value, str) for value in (primary, proposed, reason)):
        raise ProjectionValidationError("question type label text is invalid")
    candidate_items = (contract.candidate_items("knowledge")
                       if isinstance(contract, QuestionTaxonomySnapshot)
                       else contract.get("candidates", {}).get("knowledge", []))
    candidates = {
        item["id"]: item
        for item in candidate_items
        if is_type_key(item.get("id"))
        and item.get("usage") not in {"retrieval_only", "do_not_use_as_knowledge"}
    }
    if not isinstance(secondary, list) or len(secondary) > 2 or any(
        not isinstance(value, str) or value not in candidates for value in secondary
    ) or len(set(secondary)) != len(secondary) or primary in secondary:
        raise ProjectionValidationError(
            "secondary question types are invalid or outside candidate vocabulary"
        )
    if primary:
        if primary not in candidates or proposed.strip():
            raise ProjectionValidationError("primary question type is outside candidate vocabulary")
    elif not reason.strip() or secondary:
        raise ProjectionValidationError(
            "unmatched question type requires an unclassified reason"
        )
    return dict(labels)


def normalize_question_type_result(
    question: QuestionAnalysisInput,
    raw: Mapping[str, Any],
) -> dict[str, Any]:
    """Validate whole-question labels before writing either projection."""
    result = copy.deepcopy(dict(raw))
    if (question.taxonomy_contract.get("question_type_mode") is not True or
            "question_type_labels" in (raw.get("classification_pending_fields") or ())):
        return result
    labels = validate_question_type_labels(
        result.get("question_type_labels"), question.taxonomy_contract,
    )
    result["question_type_labels"] = labels
    primary = labels["primary_type_id"]
    proposed = labels["proposed_type_name"]
    reason = labels["reason"]
    candidates = {
        item["id"]: item
        for item in question.taxonomy_contract.get("candidates", {}).get("knowledge", [])
    }
    evidence = result.get("solution_evidence")
    if isinstance(evidence, dict):
        parts = evidence.get("parts")
        if not isinstance(parts, list):
            raise ProjectionValidationError("solution evidence parts must be an array")
        for part in parts:
            if not isinstance(part, dict) or not isinstance(part.get("evidence_points"), list):
                raise ProjectionValidationError("solution evidence part is invalid")
            for point in part["evidence_points"]:
                if not isinstance(point, dict):
                    raise ProjectionValidationError("solution evidence point is invalid")
                links = point.get("fine_term_links", [])
                if not isinstance(links, list):
                    raise ProjectionValidationError("fine_term_links must be an array")
                if not all(isinstance(link, Mapping) for link in links):
                    raise ProjectionValidationError("fine term link must be an object")
                point["fine_term_links"] = [
                    link for link in links if not is_type_key(link.get("fine_term_id"))
                ]
                if primary:
                    point["fine_term_links"].append({
                        "fine_term_id": primary,
                        "fine_term_name": candidates[primary]["name"],
                        "role": "direct",
                    })
    return result


def _candidate_ids_from_contract(
    contract: Mapping[str, Any],
    dimension: str,
) -> list[str]:
    candidates = contract.get("candidates")
    if not isinstance(candidates, Mapping):
        return []
    raw_items = candidates.get(dimension)
    if not isinstance(raw_items, Sequence) or isinstance(
        raw_items, (str, bytes, bytearray)
    ):
        return []
    ids: list[str] = []
    for raw in raw_items:
        if not isinstance(raw, Mapping):
            continue
        usage = str(raw.get("usage") or "").strip()
        if usage == "do_not_use_as_knowledge":
            continue
        item_id = str(raw.get("id") or "").strip()
        if item_id:
            ids.append(item_id)
    return ids


def _section_ids_from_contract(contract: Mapping[str, Any]) -> list[str]:
    volume = contract.get("curriculum_volume")
    if not isinstance(volume, Mapping):
        return []
    sections = volume.get("sections")
    if not isinstance(sections, Sequence) or isinstance(
        sections, (str, bytes, bytearray)
    ):
        return []
    return _ordered_unique_strings(
        item.get("id")
        for item in sections
        if isinstance(item, Mapping)
    )


def controlled_term_ids_from_questions(
    questions: Sequence[QuestionAnalysisInput],
) -> dict[str, tuple[str, ...]]:
    buckets: dict[str, list[str]] = {
        dimension: [] for dimension in _CONTROLLED_DIMENSIONS
    }
    buckets["curriculum_sections"] = []
    buckets["question_types"] = []
    seen = {key: set() for key in buckets}
    for question in questions:
        contract = question.taxonomy_contract
        if not isinstance(contract, Mapping):
            continue
        for dimension in _CONTROLLED_DIMENSIONS:
            for item_id in _candidate_ids_from_contract(contract, dimension):
                if item_id in seen[dimension]:
                    continue
                seen[dimension].add(item_id)
                buckets[dimension].append(item_id)
        for item_id in _section_ids_from_contract(contract):
            if item_id in seen["curriculum_sections"]:
                continue
            seen["curriculum_sections"].add(item_id)
            buckets["curriculum_sections"].append(item_id)
        if contract.get("question_type_mode") is True:
            for item_id in _candidate_ids_from_contract(contract, "knowledge"):
                if is_type_key(item_id) and item_id not in seen["question_types"]:
                    seen["question_types"].add(item_id)
                    buckets["question_types"].append(item_id)
    return {key: tuple(values) for key, values in buckets.items()}


def _enum_ref(
    defs: dict[str, Any],
    name: str,
    ids: Sequence[str],
    *,
    include_empty: bool = False,
    fallback: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if name not in defs:
        values = _ordered_unique_strings(ids)
        if include_empty:
            values.insert(0, "")
        used = sum(len(definition["enum"]) for definition in defs.values())
        if (not values or used + len(values) > _MAX_COMBINED_ENUM_IDS
                or (len(values) > 250 and sum(map(len, values)) > 15_000)):
            # Large catalogs are still checked against each question's candidates on receipt.
            return dict(fallback or {"type": "string"})
        defs[name] = {"type": "string", "enum": values}
    return {"$ref": f"#/$defs/{name}"}


def _enum_array_schema(
    ids: Sequence[str],
    *,
    defs: dict[str, Any],
    ref_name: str,
) -> dict[str, Any]:
    return {"type": "array", "items": _enum_ref(defs, ref_name, ids)}


def _output_object(properties: dict[str, Any]) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": properties,
        "required": list(properties),
        "additionalProperties": False,
    }


def combined_response_format(
    projection: AnalysisProjection = "both",
    *,
    allowed_term_ids: Mapping[str, Sequence[str]] | None = None,
    deferred_links: bool = False,
    include_type_labels: bool = False,
    type_only: bool = False,
    questions: Sequence[QuestionAnalysisInput] = (),
    include_beyond_volume: bool = True,
) -> dict[str, Any]:
    selected = _selected_projections(_projection(projection))
    ids = {
        str(key): tuple(str(item or "").strip() for item in values if str(item or "").strip())
        for key, values in dict(allowed_term_ids or {}).items()
    }
    defs: dict[str, Any] = {}
    item_properties: dict[str, Any] = {"question_id": {"type": "integer"}}
    if not type_only:
        item_properties["question_type_suggestion"] = _output_object({
            "question_type": {"type": "string", "enum": list(QUESTION_TYPES)},
            "reason": {"type": "string"},
            "essay_subtype": {
                "type": ["string", "null"],
                "enum": [*ESSAY_SUBTYPES, None],
            },
        })
    joined = deferred_links and projection == "both" and not type_only
    if "tag" in selected and not type_only:
        item_properties["tag_analysis"] = _tag_schema(
            ids, defs=defs, intake=deferred_links, require_pattern_name=joined,
        )
    if deferred_links and projection == "both" and not type_only and include_beyond_volume:
        item_properties[BEYOND_VOLUME_FIELD] = {
            **_output_object({
                "required_min_volume_id": {"type": "string", "enum": list(volume_ids())},
                "concepts": {"type": "array", "items": {"type": "string"}, "maxItems": 4},
                "reason": {"type": "string"},
            }),
            "type": ["object", "null"],
        }
    if "training_criteria" in selected:
        from question_bank.essay_tasks import output_schema
        if not type_only and not joined:
            item_properties["essay_tasks"] = output_schema()
        item_properties["reference_assessment"] = {
            "type": "string",
            "enum": ["consistent", "conflict", "insufficient"],
        }
        item_properties["reference_assessment_reason"] = {"type": "string"}
        item_properties["solution_evidence"] = _solution_evidence_schema(
            knowledge_ids=tuple(
                term for term in ids.get("knowledge", ()) if not is_type_key(term)
            ),
            defs=defs,
            include_links=not deferred_links,
            joined=joined,
        )
    type_ids = ids.get("question_types", ())
    if type_ids or include_type_labels or type_only:
        item_properties["question_type_labels"] = _output_object({
            "primary_type_id": _enum_ref(defs, "primary_type_id", type_ids, include_empty=True),
            "secondary_type_ids": {
                **_enum_array_schema(type_ids, defs=defs, ref_name="secondary_type_id"),
                "maxItems": 2 if type_ids else 0,
            },
            "reason": {"type": "string"},
        })
    item_schema = _output_object(item_properties)
    compact = {}
    if deferred_links and projection == "both" and not type_only:
        for question in questions:
            if question.clear_exam_result():
                compact.setdefault(question.question_type_group, []).append(question.question_id)
    compact_ids = {qid for group in compact.values() for qid in group}
    repairs = []
    regular_ids = []
    for question in questions:
        if question.question_id in compact_ids:
            continue
        choices = _dependency_repair_choices(question.repair_context)
        if not choices:
            regular_ids.append(question.question_id)
            continue
        repairs.append(_output_object({
            "question_id": {"type": "integer", "enum": [question.question_id]},
            "dependencies": _output_object({
                step: {"type": "array", "items": {"type": "string", "enum": earlier}, "maxItems": len(earlier)}
                if earlier else {"type": "array", "items": {"type": "string"}, "maxItems": 0}
                for step, earlier in choices.items()
            }),
        }))
    if repairs or compact:
        if regular_ids:
            item_properties["question_id"]["enum"] = regular_ids
            repairs.append(item_schema)
        elif not compact:
            defs.clear()
        for kind, question_ids in compact.items():
            fields = {
                "question_id": {"type": "integer", "enum": question_ids},
                "result_answer": {"type": "string", "pattern": r"\S"},
                "reference_assessment": item_properties["reference_assessment"],
                "reference_assessment_reason": item_properties["reference_assessment_reason"],
                "tag_analysis": _output_object({
                    name: rule for name, rule in item_properties["tag_analysis"]["properties"].items()
                    if name not in {"proposed_tags", "part_features"}
                } | {"part_features": _output_object({
                    name: rule for name, rule in _part_features_schema()["items"]["properties"].items()
                    if name != "part_id"
                })}),
            }
            if kind == "fill_blank":
                fields["accepted_forms"] = {"type": "array", "items": {"type": "string", "pattern": r"\S"}}
                fields["answer_kind"] = {"type": "string", "enum": ["fixed", "conditions"]}
                fields["condition"] = {"type": "string"}
            if BEYOND_VOLUME_FIELD in item_properties:
                fields[BEYOND_VOLUME_FIELD] = item_properties[BEYOND_VOLUME_FIELD]
            if "question_type_labels" in item_properties:
                fields["question_type_labels"] = item_properties["question_type_labels"]
            repairs.append(_output_object(fields))
        item_schema = repairs[0] if len(repairs) == 1 else {"anyOf": repairs}
    if joined and (regular_ids or not questions):
        # Compact results retain their single feature object. Full results
        # bind the judgement, workload and task to one position in parts.
        tags = item_properties["tag_analysis"]
        tags["properties"].pop("part_features")
        tags["required"].remove("part_features")
    schema = _output_object({"results": {"type": "array", "items": item_schema}})
    if defs:
        schema["$defs"] = defs
    name = "combined_analysis" if projection == "both" else f"{projection}_projection"
    if type_only:
        name = "type_labels_projection"
    return {
        "type": "json_schema",
        "name": f"question_bank_{name}_{_COMBINED_OUTPUT_VERSION}",
        "strict": True,
        "schema": schema,
    }


_TAG_FIELD_DIMENSIONS = {
    "method_tags": "method",
    "thought_tags": "thought",
    "ability_tags": "ability",
    "math_model_tags": "model",
    "special_type_tags": "special_type",
}


def _tag_schema(
    ids: Mapping[str, Sequence[str]], *, defs: dict[str, Any], intake: bool, require_pattern_name: bool,
) -> dict[str, Any]:
    fields = {
        key: _enum_array_schema(ids.get(dimension, ()), defs=defs, ref_name=f"{dimension}_id")
        for key, dimension in _TAG_FIELD_DIMENSIONS.items()
    }
    fields["ability_tags"]["maxItems"] = MAX_ABILITY_TAGS
    return _output_object({
        **fields,
        "predicted_error_patterns": _predicted_error_pattern_schema(require_name=require_pattern_name),
        "part_features": _part_features_schema(),
        **({} if intake else {"proposed_tags": _proposal_schema(), "reason": {"type": "string"}}),
        "confidence": {"type": "number", "minimum": 0, "maximum": 1},
    })


def _predicted_error_pattern_schema(*, require_name: bool) -> dict[str, Any]:
    categories = list(predicted_pattern_categories())
    properties = {
        "category": (
            {"type": "string", "enum": categories}
            if categories
            else {"type": "string"}
        ),
        "pattern": {"type": "string", **({"pattern": r"\S"} if require_name else {})},
        "explanation": {"type": "string"},
        "trigger_kind": {
            "type": "string",
            "enum": list(PREDICTED_TRIGGER_KINDS),
        },
        "trigger_value": {"type": "string"},
    }
    return {
        "type": "array",
        "maxItems": PREDICTED_PATTERN_MAX,
        "items": _output_object(properties),
    }


def _part_features_schema() -> dict[str, Any]:
    def ranged(name: str) -> dict[str, Any]:
        minimum, maximum = PART_FEATURE_RANGES[name]
        return {"type": "integer", "minimum": minimum, "maximum": maximum}

    properties: dict[str, Any] = {
        "part_id": {"type": "string"},
        **{name: ranged(name) for name in PART_FEATURE_ORDER},
        "context_kind": {
            "type": "string",
            "enum": list(PART_CONTEXT_KINDS),
        },
        "evidence": {"type": "string"},
    }
    return {
        "type": "array",
        "minItems": 1,
        "maxItems": PART_FEATURES_MAX_PARTS,
        "items": _output_object(properties),
    }


def _proposal_schema() -> dict[str, Any]:
    text = {"type": "string"}
    properties = {
        "dimension": text,
        "name": text,
        "definition": text,
        "reason": text,
        "nearest_id": text,
        "why_not_reuse": text,
    }
    return {
        "type": "array",
        "maxItems": 6,
        "items": _output_object(properties),
    }


def _solution_evidence_schema(
    *,
    knowledge_ids: Sequence[str],
    defs: dict[str, Any],
    include_links: bool,
    joined: bool = False,
) -> dict[str, Any]:
    text_array = {"type": "array", "items": {"type": "string"}}
    non_empty_text = {"type": "string", "pattern": r"\S"}
    evidence_point_properties = {
        "target": non_empty_text,
        "answer_kind": {"type": "string", "enum": ["fixed", "conditions"]},
        "justification": non_empty_text,
        "answer_anchor": non_empty_text,
        "observable_evidence": non_empty_text,
        "depends_on": {
            "type": "array",
            "items": {"type": "string", "pattern": "^part-[1-9][0-9]*-step-[1-9][0-9]*$"},
        },
        "equivalent_rules": text_array,
        "counterexamples": text_array,
    }
    if include_links:
        evidence_point_properties["fine_term_links"] = {
            "type": "array",
            "items": _output_object({
                "fine_term_id": _enum_ref(defs, "knowledge_id", knowledge_ids, fallback=non_empty_text),
                "role": {"type": "string", "enum": ["direct", "supporting_prerequisite"]},
            }),
        }
    part = _output_object({
        "label": {"type": "string"},
        "response_mode": {
            "type": "string",
            "enum": [
                "exact_objective",
                "short_answer_points",
                "process_required",
                "visual_construction",
            ],
        },
        "canonical_answer": {"type": "string"},
        "accepted_forms": text_array,
        "full_answer": {"type": "string"},
        "proof_obligations": text_array,
        "visual_requirements": text_array,
        "deduction_policy": {
            "type": "array",
            "minItems": 1,
            "items": non_empty_text,
        },
        "allow_alternative_methods": {"type": "boolean"},
        "evidence_points": {
            "type": "array",
            "minItems": 1,
            "items": _output_object(evidence_point_properties),
        },
    })
    if joined:
        from question_bank.essay_tasks import output_schema
        task = output_schema()["items"]["properties"]["tasks"]["items"]["properties"]
        construction = _output_object({key: task.pop(key) for key in ("tool", "grid")})
        task.pop("application")
        task["purpose"] = {"type": ["string", "null"]}
        task["construction"] = {**construction, "type": ["object", "null"]}
        features = _part_features_schema()["items"]["properties"]
        features.pop("part_id")
        part = _output_object({
            **part["properties"],
            "features": _output_object(features),
            "tasks": {"type": "array", "items": _output_object(task)},
            "pending_reason": {"type": "string"},
        })
    return _output_object({
        "parts": {"type": "array", "minItems": 1, "items": part},
        "auxiliary_rules": text_array,
        **({} if joined else {"rationale": {"type": "string"}}),
        "confidence": {"type": "number", "minimum": 0, "maximum": 1},
    })


def _result_schema_for(schema: Mapping[str, Any], question_id: object) -> Mapping[str, Any]:
    if "anyOf" not in schema:
        return schema
    for option in schema["anyOf"]:
        if question_id in option["properties"]["question_id"]["enum"]:
            return option
    raise ProjectionValidationError("本次请求没有该题的返回格式")


def validate_combined_output(
    value: object, schema: Mapping[str, Any], *,
    definitions: Mapping[str, Any] | None = None, path: str = "返回",
) -> None:
    """Check the subset of Structured Outputs used by the combined analysis."""
    if definitions is None:
        definitions = schema.get("$defs", {})
    if "$ref" in schema:
        schema = definitions[schema["$ref"].removeprefix("#/$defs/")]
    if "anyOf" in schema:
        schema = _result_schema_for(schema, value.get("question_id") if isinstance(value, Mapping) else None)
    kind = schema["type"]
    location = path or "返回"
    valid = {
        "object": isinstance(value, Mapping),
        "array": isinstance(value, list),
        "string": isinstance(value, str),
        "integer": type(value) is int,
        "number": type(value) is int or (type(value) is float and math.isfinite(value)),
        "boolean": type(value) is bool,
        "null": value is None,
    }
    if not any(valid[key] for key in (kind if isinstance(kind, list) else [kind])):
        raise _InvalidAnalysisValues({path: f"{location} 的字段类型不符"})
    if "enum" in schema and value not in schema["enum"]:
        raise _InvalidAnalysisValues({path: f"{location} 超出允许的值"})
    if kind == "object":
        properties = schema["properties"]
        supplements = {"essay_tasks", BEYOND_VOLUME_FIELD}
        missing = [key for key in schema["required"] if key not in value and key not in supplements]
        extra = [key for key in value if key not in properties]
        if missing or extra:
            raise _AnalysisFieldsMismatch(path, missing, extra)
        for key, content in value.items():
            # Supplements are checked separately so they cannot trigger a paid retry.
            if key in supplements:
                continue
            validate_combined_output(content, properties[key], definitions=definitions, path=f"{path}.{key}" if path else key)
    elif kind == "array":
        if not schema.get("minItems", 0) <= len(value) <= schema.get("maxItems", math.inf):
            raise _InvalidAnalysisValues({path: f"{location} 的条目数超出允许范围"})
        child = schema["items"]
        if "$ref" in child:
            child = definitions[child["$ref"].removeprefix("#/$defs/")]
        for index, content in enumerate(value):
            try:
                validate_combined_output(content, child, definitions=definitions, path=f"{path}[{index}]")
            except _InvalidAnalysisValues as exc:
                # A correction can remove a bad value from a list of labels or references.
                if child.get("type") in ("string", "number", "integer", "boolean"):
                    raise _InvalidAnalysisValues({path: str(exc)}) from exc
                raise
    elif kind in ("integer", "number"):
        if not schema.get("minimum", -math.inf) <= value <= schema.get("maximum", math.inf):
            raise _InvalidAnalysisValues({path: f"{location} 的数值超出允许范围"})
    elif "pattern" in schema and not re.search(schema["pattern"], value):
        raise _InvalidAnalysisValues({path: f"{location} 缺少内容或格式不符"})


def saved_analysis_output_schema(record: Mapping[str, Any]) -> Mapping[str, Any] | None:
    """Use the sent schema for current paid returns. Old receipts lack this contract."""
    output_format = record.get("request", {}).get("text", {}).get("format", {})
    name = str(output_format.get("name") or "")
    if name.startswith("question_bank_") and name.endswith(("_v5", f"_{_COMBINED_OUTPUT_VERSION}")):
        return output_format["schema"]
    return None


def _materialize_combined_result(
    raw: Mapping[str, Any], question: QuestionAnalysisInput | None,
    *, classification_pending: set[str] | None = None,
) -> dict[str, Any]:
    """Bind validated model references to the same IDs used by local writers."""
    item = copy.deepcopy(dict(raw))
    item.pop("reference_process_notes", None)
    effective_group = question.question_type_group if question is not None else None
    if "question_type_suggestion" in item:
        suggestion = QuestionTypeSuggestion.from_dict(item["question_type_suggestion"])
        if question is None or not question.question_type_confirmed:
            effective_group = suggestion.question_type_group
    if "question_type_labels" in item:
        item["question_type_labels"]["proposed_type_name"] = ""

    labels: dict[str, str] = {}
    point_ids: set[str] = set()
    if "solution_evidence" in item:
        invalid_dependencies: dict[str, str] = {}
        for part_index, part in enumerate(item["solution_evidence"]["parts"], start=1):
            part_id = f"part-{part_index}"
            part["part_id"] = part_id
            labels[part_id] = part["label"]
            mode = part["response_mode"]
            result_only = mode in {"exact_objective", "short_answer_points"}
            answer_field = "canonical_answer" if mode == "exact_objective" else "full_answer"
            if not part[answer_field].strip():
                raise _InvalidAnalysisValues({f"solution_evidence.parts[{part_index - 1}].{answer_field}":
                    f"{part_id} 缺少 {answer_field}，不能用其他字段补写"})
            if result_only and (part["proof_obligations"] or part["visual_requirements"]):
                raise ProjectionValidationError(f"{part_id} 只判结果，不能要求证明或作图")
            points = part["evidence_points"]
            prior: set[str] = set()
            for step_index, point in enumerate(points, start=1):
                point_id = f"{part_id}-step-{step_index}"
                point["evidence_point_id"] = point_id
                dependencies = point["depends_on"]
                if ((result_only and dependencies) or not prior.issuperset(dependencies)
                        or len(dependencies) != len(set(dependencies))):
                    path = f"solution_evidence.parts[{part_index - 1}].evidence_points[{step_index - 1}].depends_on"
                    expected = "只判断答案，应留空" if result_only else "只能引用本小问中更早的步骤，每步最多一次"
                    invalid_dependencies[path] = f"第 {part_index} 小问第 {step_index} 步引用了 {', '.join(dependencies)}，{expected}"
                if point["answer_kind"] == "conditions" and (
                    not result_only or effective_group == "single_choice"
                ):
                    raise ProjectionValidationError(f"{point_id} 的作答形式不能使用 conditions")
                prior.add(point_id)
            point_ids.update(prior)
        if invalid_dependencies:
            raise _InvalidAnalysisValues(invalid_dependencies)
    elif question is not None:
        for part in question.tagging_context.evidence_parts:
            labels[part["part_id"]] = part.get("part_label") or ""
            point_ids.update(part.get("evidence_point_ids") or ())

    if "tag_analysis" in item:
        tags = item["tag_analysis"]
        part_ids = [part["part_id"] for part in tags["part_features"]]
        if len(part_ids) != len(set(part_ids)) or (labels and set(part_ids) != labels.keys()):
            if classification_pending is None:
                raise ProjectionValidationError("逐小问难度必须与实际小问一一对应")
            if "tag_analysis" not in classification_pending:
                classification_pending.add("part_features")
            tags["part_features"] = [
                part for part in tags["part_features"]
                if part["part_id"] in labels and part_ids.count(part["part_id"]) == 1
            ]
        if question is not None or "solution_evidence" in item:
            patterns = tags["predicted_error_patterns"]
            valid_patterns = [
                pattern for pattern in patterns
                if pattern["trigger_kind"] != "step" or pattern["trigger_value"] in point_ids
            ]
            if len(valid_patterns) != len(patterns):
                if classification_pending is None:
                    raise ProjectionValidationError("典型错法的 step 触发必须引用本题的判定点")
                classification_pending.add("predicted_error_patterns")
                tags["predicted_error_patterns"] = valid_patterns
        for part in tags["part_features"]:
            part["part_label"] = labels.get(part["part_id"], "")
        if question is not None:
            tags["taxonomy_revision"] = question.taxonomy_snapshot.taxonomy_revision
    if classification_pending:
        item["classification_pending_fields"] = sorted(classification_pending)
    return item


def _exam_result_text(text: str, *, choice: bool) -> str:
    text = text.strip()
    if choice:
        text = unicodedata.normalize("NFKC", text).upper()
    return text.strip("$").strip()


def _normalize_exam_result_alias(item: Mapping[str, Any], *, choice: bool) -> Mapping[str, Any]:
    if "canonical_answer" not in item:
        return item
    normalized = dict(item)
    alias = normalized.pop("canonical_answer")
    if "result_answer" in normalized:
        answer = normalized["result_answer"]
        if (not isinstance(answer, str) or not isinstance(alias, str)
                or _exam_result_text(answer, choice=choice) != _exam_result_text(alias, choice=choice)):
            raise _InvalidAnalysisValues({"result_answer": "精简答复的 result_answer 与 canonical_answer 冲突。"})
    else:
        normalized["result_answer"] = alias
    return normalized


def _expand_exam_result(item: Mapping[str, Any], question: QuestionAnalysisInput) -> dict[str, Any]:
    answer = question.clear_exam_result()
    choice = question.question_type_group == "single_choice"
    expected = _exam_result_text(answer, choice=choice)
    if (not answer or item["reference_assessment"] != "consistent"
            or _exam_result_text(item["result_answer"], choice=choice) != expected):
        raise _InvalidAnalysisValues({"result_answer": "本卷答案与模型核对结果不一致，请核对参考答案。"})
    equivalents = list(dict.fromkeys(value.strip() for value in item.get("accepted_forms", ())
                                     if _exam_result_text(value, choice=choice) != expected))
    target = "选出正确选项" if choice else "填出正确结果"
    condition = "选项完整且正确" if choice else "结果正确或与标准答案等价"
    answer_kind = item.get("answer_kind", "fixed")
    requirement = str(item.get("condition") or "").strip()
    if answer_kind == "conditions":
        if choice or not requirement or _exam_result_text(requirement, choice=False) == expected:
            raise _InvalidAnalysisValues({"condition": "开放填空须写全判定条件，参考值只作为示例。"})
        target = condition = requirement
        equivalents = []
    elif not choice and "answer_kind" in item and re.search(
        r"答案不唯一|任[写举填]|(?:写出|给出|举出)一个(?:大于|小于)\s*[+−-]?\d+(?:\.\d+)?\s*的(?:整数|有理数|实数|奇数|偶数)",
        strip_inline_html(question.tagging_context.question_text),
    ):
        raise _InvalidAnalysisValues({"answer_kind": "请按开放题核对所有成立条件。", "condition": "参考值只作示例。"})
    elif requirement:
        raise _InvalidAnalysisValues({"condition": "固定答案与开放条件冲突，请核对作答要求。"})
    tags = {**item["tag_analysis"], "proposed_tags": []}
    # Old compact receipts were validated against a schema without this field.
    tags.setdefault("special_type_tags", [])
    features = tags["part_features"]
    tags["part_features"] = [{**features, "part_id": "part-1"}] if features else []
    expanded = {key: value for key, value in item.items()
                if key not in {"result_answer", "accepted_forms", "answer_kind", "condition"}}
    expanded.update(tag_analysis=tags, essay_tasks=[], question_type_suggestion={
        "question_type": "选择题" if choice else "填空题", "reason": "卷面题型与作答位置明确", "essay_subtype": None,
    }, solution_evidence={
        "parts": [{"label": "", "response_mode": "exact_objective", "canonical_answer": answer,
                   "full_answer": f"例如 {answer}，判定条件为{requirement}" if requirement else answer,
                   "accepted_forms": equivalents, "proof_obligations": [],
                   "visual_requirements": [], "deduction_policy": [condition], "allow_alternative_methods": False,
                   "evidence_points": [{"target": target, "answer_kind": answer_kind, "justification": condition,
                                        "answer_anchor": answer, "observable_evidence": requirement or answer, "depends_on": [],
                                        "equivalent_rules": equivalents, "counterexamples": []}]}],
        "auxiliary_rules": [], "rationale": condition, "confidence": tags["confidence"],
    })
    return expanded


@dataclass(frozen=True, slots=True)
class _RejectedAnalysisResult:
    detail: str
    category: Literal["missing_result", "result_validation"]
    previous_result: Mapping[str, Any] = field(default_factory=dict)
    field_mismatch: _AnalysisFieldsMismatch | None = None
    invalid_paths: tuple[str, ...] = ()

    @property
    def allowed_changes(self) -> tuple[str, ...]:
        if self.field_mismatch is None:
            return self.invalid_paths
        return self.field_mismatch.missing_paths + self.field_mismatch.extra_paths


@dataclass
class AnalysisBatchDispatch:
    """Advance original batches only after the first reply and any required repair."""

    should_stop: Callable[[], bool] | None = None
    stop_category: str = ""
    channel_failures: int = 0
    next_index: int = 0
    first_received: bool = False
    blocked_ids: set[int] = field(default_factory=set)

    def may_send(self) -> bool:
        if not self.stop_category and self.should_stop and self.should_stop():
            self.stop_category = "cancelled"
        return not self.stop_category

    def fill(self, total: int, active: int, limit: int, submit: Callable[[int], None]) -> None:
        window = limit if self.first_received else 1
        while not self.blocked_ids and self.next_index < total and active < window and self.may_send():
            index = self.next_index
            self.next_index += 1
            submit(index)
            active += 1

    def receive(self, question_ids: Sequence[int], items: Mapping, errors: Mapping[int, _RejectedAnalysisResult]) -> bool:
        self.channel_failures = 0
        if self.first_received:
            return False
        self.first_received = True
        if len(question_ids) < 2 or items or len(errors) != len(question_ids):
            return False
        shapes = [
            {re.sub(r"\[\d+\]", "[]", path) for path in error.field_mismatch.missing_paths}
            if error.field_mismatch else set()
            for error in errors.values()
        ]
        if set.intersection(*shapes):
            self.blocked_ids.update(question_ids)
        return bool(self.blocked_ids)

    def saved(self, question_ids: Iterable[int]) -> None:
        self.blocked_ids.difference_update(question_ids)

    def finish(self) -> None:
        if self.blocked_ids and not self.stop_category:
            self.stop_category = "first_batch_rejected"

    def failure(self, category: str, *, received: bool = False) -> None:
        if received:
            self.channel_failures = 0
            self.first_received = True
        elif category in {"timeout", "connection", "rate_limit", "server_transient"}:
            self.channel_failures += 1
            if self.channel_failures >= 3 and not self.stop_category:
                self.stop_category = "channel_paused"
        if stops_batch_scheduling(category) and not self.stop_category:
            self.stop_category = category


def _group_analysis_results(
    raw: Sequence[object], expected: set[int],
) -> tuple[dict[int, list[Mapping[str, Any]]], list[str]]:
    grouped: dict[int, list[Mapping[str, Any]]] = {}
    unassigned: list[str] = []
    for item in raw:
        if not isinstance(item, Mapping):
            unassigned.append("存在无法读取的逐题结果")
            continue
        nested = item.get("result")
        identity_source = item if item.get("question_id") is not None else nested
        try:
            question_id = model_question_id(
                identity_source.get("question_id") if isinstance(identity_source, Mapping) else None,
            )
        except ValueError as exc:
            unassigned.append(str(exc))
            continue
        if question_id not in expected:
            unassigned.append(f"返回了本批未请求的题目 {question_id}")
            continue
        grouped.setdefault(question_id, []).append(item)
    return grouped, unassigned


def _unique_original_result(group: Sequence[Mapping[str, Any]], question_id: int) -> Mapping[str, Any]:
    if len(group) != 1:
        return {}
    result = group[0]
    nested = result.get("result")
    if isinstance(nested, Mapping) and nested.get("question_id") is not None:
        try:
            if model_question_id(nested["question_id"]) != question_id:
                return {}
        except ValueError:
            return {}
    return result


def _dependency_repair_choices(repair: Mapping[str, Any]) -> dict[str, list[str]]:
    """Build choices only for existing dependency fields of an attributable rejected result."""
    paths = repair.get("allowed_changes")
    original = repair.get("previous_result")
    if not paths or not repair.get("scopes") or repair.get("validation_issues") or not isinstance(original, Mapping):
        return {}
    evidence = original.get("solution_evidence")
    if not isinstance(evidence, Mapping) or not isinstance(evidence.get("parts"), list):
        return {}
    parts = evidence["parts"]
    choices = {}
    for path in paths:
        match = re.fullmatch(r"solution_evidence\.parts\[(\d+)\]\.evidence_points\[(\d+)\]\.depends_on", path)
        if not match:
            return {}
        part_index, step_index = map(int, match.groups())
        if part_index >= len(parts) or not isinstance(parts[part_index], Mapping):
            return {}
        part = parts[part_index]
        points = part.get("evidence_points")
        if ("response_mode" not in part or not isinstance(points, list)
                or step_index >= len(points) or not isinstance(points[step_index], Mapping)):
            return {}
        dependencies = points[step_index].get("depends_on")
        if not isinstance(dependencies, list) or not all(
                isinstance(ref, str) and re.fullmatch(r"part-[1-9]\d*-step-[1-9]\d*", ref) for ref in dependencies):
            return {}
        prefix = f"part-{part_index + 1}-step-"
        count = 0 if part["response_mode"] in {"exact_objective", "short_answer_points"} else step_index
        choices[prefix + str(step_index + 1)] = [prefix + str(n) for n in range(1, count + 1)]
    return choices


def _apply_field_repair(original: Mapping, reply: Mapping, paths: Collection[str]) -> Mapping:
    """Take only the named additions/removals from this question's repair."""
    missing = object()

    def merge(old, new, path):
        if path in paths:
            return new
        if isinstance(old, dict) and isinstance(new, dict):
            result = {}
            for key in old.keys() | new.keys():
                value = merge(old.get(key, missing), new.get(key, missing), f"{path}.{key}" if path else key)
                if value is not missing:
                    result[key] = value
            return result
        if isinstance(old, list) and isinstance(new, list):
            return [merge(value, new[index], f"{path}[{index}]") if index < len(new) else value
                    for index, value in enumerate(old)]
        return old

    return merge(original, reply, "")


def _unpack_intake_parts(raw: Mapping[str, Any]) -> dict[str, Any]:
    """Expand the ordered wire parts once, without changing the archived reply."""
    item = copy.deepcopy(dict(raw))
    evidence = item.get("solution_evidence")
    if not isinstance(evidence, dict) or not isinstance(evidence.get("parts"), list):
        return item
    evidence.setdefault("rationale", "")
    evidence.setdefault("confidence", 0.0)
    features, tasks = [], []
    for index, part in enumerate(evidence["parts"], 1):
        if not isinstance(part, dict):
            continue
        pid = f"part-{index}"
        feature = part.pop("features", None)
        if isinstance(feature, dict):
            if feature.get("context") == 0:
                feature.setdefault("context_kind", "无情境")
            features.append({**feature, "part_id": pid})
        pending = part.pop("pending_reason", "")
        entries = part.pop("tasks", [])
        if not entries and not pending:
            continue
        rows = []
        if isinstance(entries, list):
            for entry in entries:
                if not isinstance(entry, dict):
                    pending = "作答任务格式待核对"
                    continue
                construction = entry.get("construction")
                if not isinstance(construction, dict):
                    construction = {}
                purpose = entry.get("purpose")
                rows.append({"kind": entry.get("kind"), "object": entry.get("object", ""),
                             "basis": entry.get("basis"), "tool": construction.get("tool", ""),
                             "grid": construction.get("grid", False),
                             "application": bool(purpose), "purpose": purpose or ""})
        tasks.append({"part_id": pid, "label": part.get("label", ""), "tasks": rows,
                      "pending_reason": pending if isinstance(pending, str) else "作答任务待核对"})
    if tasks:
        item["essay_tasks"] = tasks
    # A scoped repair may still contain the previous flat representation.
    tags = item.get("tag_analysis")
    if isinstance(tags, dict):
        if features or "part_features" not in tags:
            tags["part_features"] = features
    elif features:
        item["tag_analysis"] = {"part_features": features}
    return item


def _is_intake_format(properties: Mapping[str, Any]) -> bool:
    if "tag_analysis" not in properties:
        return False
    if "result_answer" in properties:
        return True
    if "solution_evidence" not in properties:
        return False
    part = properties["solution_evidence"]["properties"]["parts"]["items"]["properties"]
    return "fine_term_links" not in part["evidence_points"]["items"]["properties"]


def _receive_scoring_and_classification(
    raw: Mapping[str, Any], schema: Mapping[str, Any], definitions: Mapping[str, Any],
    question: QuestionAnalysisInput,
) -> tuple[dict[str, Any], set[str]]:
    """Validate scoring first and keep only usable first-pass classification fields."""
    classification = {"tag_analysis", "question_type_labels"}
    properties = dict(schema["properties"])
    fields = dict(properties["tag_analysis"]["properties"])
    evidence = properties.get("solution_evidence", {}).get("properties", {})
    part = evidence.get("parts", {}).get("items", {}).get("properties", {})
    if "features" in part:
        raw = _unpack_intake_parts(raw)
        # Validate scoring independently of the per-part supplements. Older
        # receipts already have the expanded shape and use their sent schema.
        properties["solution_evidence"] = _solution_evidence_schema(
            knowledge_ids=(), defs={}, include_links=False)
        properties["essay_tasks"] = {}
        fields["part_features"] = _part_features_schema()
    scoring = {key: value for key, value in raw.items() if key not in classification}
    if scoring.get("reference_assessment") == "consistent":
        scoring.setdefault("reference_assessment_reason", "")
    elif scoring.get("reference_assessment") in ("conflict", "insufficient") and not str(
        scoring.get("reference_assessment_reason") or ""
    ).strip():
        raise _InvalidAnalysisValues({"reference_assessment_reason": "答案冲突或证据不足时须说明原因。"})
    suggestion = scoring.get("question_type_suggestion")
    if isinstance(suggestion, dict) and (question.question_type_confirmed or
            suggestion.get("question_type") == question.tagging_context.question_type):
        scoring["question_type_suggestion"] = {"reason": "", **suggestion}
    scoring_schema = _output_object({key: rule for key, rule in properties.items() if key not in classification})
    validate_combined_output(scoring, scoring_schema, definitions=definitions, path="")

    pending: set[str] = set()
    tags: dict[str, Any] = {"part_features": [], "predicted_error_patterns": [], "confidence": 0.0}
    raw_tags = raw.get("tag_analysis")
    if not isinstance(raw_tags, Mapping):
        pending.add("tag_analysis")
    else:
        if raw_tags.keys() - fields.keys() - {"reason", "proposed_tags"}:
            pending.add("tag_analysis")
        catalog = question.taxonomy_contract.get("candidates")
        for key, rule in fields.items():
            if key == "proposed_tags":
                continue
            if key not in raw_tags:
                pending.add(key)
                continue
            value = raw_tags[key]
            if key == "predicted_error_patterns" and isinstance(value, list):
                # A bad prediction must not lose its siblings or request a scoring repair.
                accepted_patterns = []
                for index, prediction in enumerate(value):
                    try:
                        validate_combined_output(prediction, rule["items"], definitions=definitions,
                                                 path=f"{key}[{index}]")
                    except ProjectionValidationError:
                        continue
                    if valid_predicted_pattern_name(prediction["pattern"]):
                        accepted_patterns.append(prediction)
                tags[key] = accepted_patterns[:rule.get("maxItems", PREDICTED_PATTERN_MAX)]
                if len(tags[key]) != len(value):
                    pending.add(key)
                continue
            if key == "part_features" and isinstance(value, dict) and value.get("context") == 0:
                value = {"context_kind": "无情境", **value}
            dimension = _TAG_FIELD_DIMENSIONS.get(key)
            if isinstance(value, list) and dimension is not None and isinstance(catalog, Mapping) and dimension in catalog:
                allowed = set(_candidate_ids_from_contract(question.taxonomy_contract, dimension))
                accepted = [tag for tag in value if isinstance(tag, str) and tag in allowed]
                if len(accepted) != len(value):
                    pending.add(key)
                value = accepted
            try:
                validate_combined_output(value, rule, definitions=definitions, path=key)
            except ProjectionValidationError:
                pending.add(key)
            else:
                tags[key] = value
    tags["proposed_tags"] = []
    scoring["tag_analysis"] = tags

    if "question_type_labels" in properties:
        labels = raw.get("question_type_labels")
        try:
            if isinstance(labels, dict) and labels.get("primary_type_id"):
                labels = {"reason": "", **labels}
            validate_combined_output(labels, properties["question_type_labels"],
                                     definitions=definitions, path="question_type_labels")
            if question.taxonomy_contract.get("question_type_mode") is True:
                validate_question_type_labels({**labels, "proposed_type_name": ""}, question.taxonomy_contract)
        except ProjectionValidationError:
            pending.add("question_type_labels")
        else:
            scoring["question_type_labels"] = labels
    return scoring, pending


def _classification_note(raw: Mapping[str, Any], pending: Sequence[str]) -> str:
    """Keep omitted fields distinct from rejected values in both intake audits."""
    names = {
        "tag_analysis": "分类", "question_type_labels": "题型", "part_features": "小问难度",
        "method_tags": "方法", "thought_tags": "数学思想", "ability_tags": "能力",
        "math_model_tags": "数学模型", "special_type_tags": "特殊考法",
        "predicted_error_patterns": "预测错法", "confidence": "分类置信度", "reason": "分类说明",
    }
    tags = raw.get("tag_analysis")
    returned = set(tags) if isinstance(tags, Mapping) else set()
    returned.update(raw.keys() & {"tag_analysis", "question_type_labels"})
    evidence = raw.get("solution_evidence")
    if isinstance(evidence, Mapping) and all("features" in part for part in evidence.get("parts", [])):
        returned.add("part_features")
    messages = []
    for present, message in ((False, "未返回"), (True, "部分或全部取值无效")):
        fields = [names.get(key, key) for key in pending if (key in returned) == present]
        if fields:
            messages.append("、".join(fields) + message)
    return "；".join(messages)


def receive_analysis_results(
    payload: Mapping[str, Any],
    question_ids: Sequence[int],
    *,
    output_schema: Mapping[str, Any] | None = None,
    questions: Sequence[QuestionAnalysisInput] = (),
    selected_ids: Collection[int] | None = None,
) -> tuple[dict[int, Mapping[str, Any]], dict[int, _RejectedAnalysisResult], dict[int, str]]:
    """Assign results once, before either import or question-bank persistence.

    Current requests validate with the sent schema after recognizing the
    compact answer's known alias and before assigning local fields.
    An identifiable bad result cannot discard sibling questions.
    """
    raw = payload.get("results")
    if not isinstance(raw, list):
        raise ProjectionValidationError("模型返回缺少题目结果列表，无法读取本批分析")
    item_schema = None
    if output_schema is not None:
        # Check the envelope once, then validate entries independently.
        validate_combined_output({**payload, "results": []}, output_schema)
        item_schema = output_schema["properties"]["results"]["items"]
    inputs = {question.question_id: question for question in questions}
    expected = set(question_ids)
    grouped, unassigned = _group_analysis_results(raw, expected)
    if selected_ids is not None:
        expected.intersection_update(selected_ids)
        grouped = {qid: group for qid, group in grouped.items() if qid in expected}
    errors: dict[int, _RejectedAnalysisResult] = {}
    items: dict[int, Mapping[str, Any]] = {}
    merge_notes: dict[int, str] = {}
    definitions = output_schema.get("$defs", {}) if output_schema is not None else {}
    for question_id, group in grouped.items():
        original_for_retry = {}
        paths_for_retry = ()
        try:
            question = inputs.get(question_id)
            repair = question.repair_context if question else {}
            schema = _result_schema_for(item_schema, question_id) if item_schema else None
            compact = schema is not None and "dependencies" in schema["properties"]
            if compact:
                if len(group) != 1:
                    raise _DuplicateMergeUnsafeError("同一题重复返回了步骤修复")
                original_for_retry = repair.get("previous_result", {})
                paths_for_retry = tuple(repair.get("allowed_changes", ()))
                if not original_for_retry or not paths_for_retry:
                    raise ProjectionValidationError("缺少该题修复前的原回答或字段位置")
                validate_combined_output(group[0], schema, path="")
                original = copy.deepcopy(original_for_retry)
                for step, earlier in group[0]["dependencies"].items():
                    _, part_number, _, step_number = step.split("-")
                    part = original["solution_evidence"]["parts"][int(part_number) - 1]
                    part["evidence_points"][int(step_number) - 1]["depends_on"] = earlier
                group = [original]
                original_for_retry, paths_for_retry = {}, ()
            elif (len(group) == 1 and repair.get("allowed_changes") and repair.get("scopes")
                  and repair.get("previous_result") and not repair.get("validation_issues")):
                previous = repair["previous_result"]
                if schema and "reference_process_notes" not in schema["properties"] and "reference_process_notes" in previous:
                    # The original reply can predate the schema used for this repair.
                    previous = dict(previous)
                    previous.pop("reference_process_notes")
                group = [_apply_field_repair(previous, group[0], repair["allowed_changes"])]
            if item_schema is None:
                normalized = [_normalize_legacy_analysis_result(item, question_id) for item in group]
            else:
                if len(group) > 1:
                    raise _DuplicateMergeUnsafeError("当前格式的每道题必须只返回一次")
                raw_item = group[0]
                classification_pending = None
                if compact and ("tag_analysis" in raw_item or any(
                    "features" in part for part in raw_item["solution_evidence"]["parts"]
                )):
                    # Only dependencies were sent for repair. The rest of the
                    # original wire reply still needs the ordinary validation.
                    original_schema = combined_response_format(
                        "both", deferred_links=True,
                        allowed_term_ids=controlled_term_ids_from_questions((question,)),
                        include_type_labels=question.taxonomy_contract.get("question_type_mode") is True,
                        include_beyond_volume=BEYOND_VOLUME_FIELD in raw_item,
                    )["schema"]
                    schema = original_schema["properties"]["results"]["items"]
                    raw_item, classification_pending = _receive_scoring_and_classification(
                        raw_item, schema, original_schema.get("$defs", {}), question,
                    )
                elif not compact:
                    properties = schema["properties"]
                    previous = repair.get("previous_result") or {}
                    retained_progress = {}
                    if BEYOND_VOLUME_FIELD in previous and BEYOND_VOLUME_FIELD not in properties:
                        # A scoped repair checks the new output contract and
                        # carries forward the report already returned in step A.
                        retained_progress[BEYOND_VOLUME_FIELD] = previous[BEYOND_VOLUME_FIELD]
                        raw_item = {key: value for key, value in raw_item.items() if key != BEYOND_VOLUME_FIELD}
                    if "result_answer" in properties:
                        raw_item = _normalize_exam_result_alias(raw_item, choice="accepted_forms" not in properties)
                    if question is not None and _is_intake_format(properties):
                        raw_item, classification_pending = _receive_scoring_and_classification(
                            raw_item, schema, definitions, question,
                        )
                    else:
                        validate_combined_output(raw_item, schema, definitions=definitions, path="")
                    if question is not None and "result_answer" in properties:
                        raw_item = _expand_exam_result(raw_item, question)
                    if retained_progress:
                        raw_item = {**raw_item, **retained_progress}
                normalized = [_materialize_combined_result(
                    raw_item, question, classification_pending=classification_pending,
                )]
            items[question_id], note = _merge_duplicate_results(normalized)
            pending = items[question_id].get("classification_pending_fields")
            if pending:
                note = "；".join(filter(None, (note, _classification_note(group[0], pending))))
            if note:
                merge_notes[question_id] = note
        except _DuplicateMergeUnsafeError as exc:
            errors[question_id] = _RejectedAnalysisResult(
                f"题目 {question_id} 返回了内容冲突的重复结果：{exc}", "result_validation",
            )
        except ValueError as exc:
            previous_result = original_for_retry or _unique_original_result(group, question_id)
            errors[question_id] = _RejectedAnalysisResult(
                f"题目 {question_id}：{exc}", "result_validation", previous_result,
                exc if previous_result and not paths_for_retry and isinstance(exc, _AnalysisFieldsMismatch) else None,
                paths_for_retry or (exc.paths if isinstance(exc, _InvalidAnalysisValues) else ()),
            )
    for question_id in expected - items.keys() - errors.keys():
        detail = f"本批没有返回题目 {question_id} 的可识别分析结果"
        if unassigned:
            detail += "；" + "；".join(dict.fromkeys(unassigned))
        errors[question_id] = _RejectedAnalysisResult(detail, "missing_result")
    if unassigned:
        for question_id in items:
            merge_notes[question_id] = "；".join(filter(None, (
                merge_notes.get(question_id), "未采用无法关联到本批题目的额外结果",
            )))
    return items, errors, merge_notes


def _reception_error_category(items: Mapping[int, Any], errors: Mapping[int, _RejectedAnalysisResult]) -> str:
    if items:
        return ""
    return "result_validation" if any(error.category == "result_validation" for error in errors.values()) else "missing_result"


def _normalize_legacy_analysis_result(raw: Mapping[str, Any], question_id: int) -> dict[str, Any]:
    item = dict(raw)
    if "result" in item:
        nested = item.pop("result")
        if not isinstance(nested, Mapping):
            raise ValueError("模型返回的 result 内容不是对象")
        for key, value in nested.items():
            if key in item and item[key] != value:
                if key != "question_id" or model_question_id(item[key]) != model_question_id(value):
                    raise ValueError(f"题目 {question_id} 的内外层题号或结果冲突：{key}")
            item[key] = value
    item["question_id"] = question_id
    item.pop("reference_process_notes", None)
    tags = item.get("tag_analysis")
    if isinstance(tags, Mapping) and "question_type_labels" in tags:
        labels = tags["question_type_labels"]
        if "question_type_labels" in item and item["question_type_labels"] != labels:
            raise ValueError("模型返回了两份冲突的题型结果")
        item["question_type_labels"] = labels
        item["tag_analysis"] = {key: value for key, value in tags.items() if key != "question_type_labels"}
    labels = item.get("question_type_labels")
    if isinstance(labels, Mapping):
        item["question_type_labels"] = {
            key: "" if value is None and key in {"primary_type_id", "proposed_type_name"} else value
            for key, value in labels.items()
        }
    evidence = item.get("solution_evidence")
    if isinstance(evidence, Mapping):
        # Some compatible providers place reference assessment inside evidence.
        # Move metadata without changing any answer or mathematical condition.
        evidence = dict(evidence)
        evidence.pop("reference_process_notes", None)
        for field_name in ("reference_assessment", "reference_assessment_reason"):
            if field_name in evidence:
                value = evidence.pop(field_name)
                if field_name in item and item[field_name] != value:
                    raise ValueError(f"题目 {question_id} 的两份 {field_name} 内容冲突")
                item[field_name] = value
        item["solution_evidence"] = evidence
    return item


class _DuplicateMergeUnsafeError(Exception):
    """A duplicate result copy cannot be merged deterministically."""


_TAG_ANALYSIS_LIST_FIELDS = (
    "method_tags",
    "thought_tags",
    "ability_tags",
    "math_model_tags",
    "special_type_tags",
    "predicted_error_patterns",
    "part_features",
    "proposed_tags",
)
_REFERENCE_ASSESSMENT_SEVERITY = {
    "consistent": 0,
    "insufficient": 1,
    "conflict": 2,
}


def _ordered_unique_values(values: Iterable[Any]) -> list[Any]:
    seen: set[str] = set()
    unique: list[Any] = []
    for value in values:
        key = json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)
        if key in seen:
            continue
        seen.add(key)
        unique.append(value)
    return unique


def _merge_duplicate_results(
    group: Sequence[Mapping[str, Any]],
) -> tuple[Mapping[str, Any], str]:
    """Deduplicate identical copies or combine explicitly distinct parts."""
    unique = _ordered_unique_values(group)
    if len(unique) == 1:
        return unique[0], "已去除完全相同的重复结果" if len(group) > 1 else ""
    merged = _try_merge_duplicate_results(unique)
    note = f"模型返回 {len(group)} 份重复结果，已按返回顺序合并为一条。"
    return merged, note


def _try_merge_duplicate_results(
    group: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    merged = dict(group[0])
    for field_name in ("question_type_labels", "question_type_suggestion"):
        values = _ordered_unique_values(item[field_name] for item in group if field_name in item)
        if len(values) > 1:
            raise _DuplicateMergeUnsafeError(f"{field_name} 不一致")
        if values:
            merged[field_name] = values[0]
    if any(not isinstance(item.get("solution_evidence"), Mapping) for item in group):
        raise _DuplicateMergeUnsafeError("无法确认重复结果是否属于不同小问")
    analyses = [
        item["tag_analysis"]
        for item in group
        if isinstance(item.get("tag_analysis"), Mapping)
    ]
    if analyses:
        merged["tag_analysis"] = _merge_tag_analyses(analyses)
    evidence_copies = [
        item["solution_evidence"]
        for item in group
        if isinstance(item.get("solution_evidence"), Mapping)
    ]
    if evidence_copies:
        merged["solution_evidence"] = _merge_solution_evidences(evidence_copies)
    assessments = [
        str(item.get("reference_assessment") or "").strip()
        for item in group
    ]
    if any(assessments):
        merged["reference_assessment"] = max(
            assessments,
            key=lambda value: _REFERENCE_ASSESSMENT_SEVERITY.get(
                value.casefold(),
                len(_REFERENCE_ASSESSMENT_SEVERITY),
            ),
        )
    reasons = _ordered_unique_values(
        [
            str(item.get("reference_assessment_reason") or "").strip()
            for item in group
            if str(item.get("reference_assessment_reason") or "").strip()
        ]
    )
    if reasons:
        merged["reference_assessment_reason"] = "；".join(
            str(reason) for reason in reasons
        )
    return merged


def _merge_tag_analyses(
    analyses: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """列表字段保序去重并集，标量字段以第一份为准。"""

    merged = dict(analyses[0])
    for field_name in _TAG_ANALYSIS_LIST_FIELDS:
        values: list[Any] = []
        present = False
        for analysis in analyses:
            raw_values = analysis.get(field_name)
            if isinstance(raw_values, list):
                present = True
                values.extend(raw_values)
        if present:
            merged[field_name] = _ordered_unique_values(values)
    return merged


def _merge_solution_evidences(
    copies: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """Combine distinct parts; the shared normalizer generates storage identities."""

    merged = dict(copies[0])
    try:
        identities = {model_question_id(copy["question_id"]) for copy in copies
                      if copy.get("question_id") not in (None, "")}
    except ValueError as exc:
        raise _DuplicateMergeUnsafeError(str(exc)) from exc
    if len(identities) > 1:
        raise _DuplicateMergeUnsafeError("各份判定依据的题目编号不一致")
    if identities:
        merged["question_id"] = identities.pop()
    merged_parts: list[dict[str, Any]] = []
    seen_parts: dict[str, Mapping[str, Any]] = {}
    for copy in copies:
        parts = copy.get("parts")
        if not isinstance(parts, list) or not parts:
            raise _DuplicateMergeUnsafeError("solution evidence parts are empty")
        for part in parts:
            if not isinstance(part, Mapping):
                raise _DuplicateMergeUnsafeError("小问内容无法读取")
            identity = str(part.get("label") or part.get("part_id") or "").strip()
            if not identity:
                raise _DuplicateMergeUnsafeError("重复结果中的小问缺少名称和编号")
            if identity in seen_parts:
                if part == seen_parts[identity]:
                    continue
                raise _DuplicateMergeUnsafeError(f"小问 {identity} 有两份不同的判定依据")
            seen_parts[identity] = part
            merged_parts.append(dict(part))
    auxiliary_rules: list[Any] = []
    rules_present = False
    for copy in copies:
        raw_rules = copy.get("auxiliary_rules")
        if isinstance(raw_rules, list):
            rules_present = True
            auxiliary_rules.extend(raw_rules)
    if rules_present:
        merged["auxiliary_rules"] = _ordered_unique_values(auxiliary_rules)
    merged["parts"] = merged_parts
    return merged


def _projection_error_detail(exc: BaseException) -> str:
    """脱敏后的异常类型+短消息，供台账与任务结果展示。"""

    from question_bank.services.ai_tagging_service import (
        sanitize_tagging_error,
    )

    return sanitize_tagging_error(f"{type(exc).__name__}: {exc}", limit=240)


def _normalize_questions(
    questions: Sequence[QuestionAnalysisInput],
) -> tuple[QuestionAnalysisInput, ...]:
    normalized = tuple(questions)
    if not normalized:
        raise ValueError("questions must not be empty")
    ids = [item.question_id for item in normalized]
    if len(set(ids)) != len(ids):
        raise ValueError("question_ids must be unique")
    return tuple(sorted(normalized, key=lambda item: item.question_id))


def _operation_fingerprint(
    questions: Sequence[QuestionAnalysisInput],
    projection: str,
) -> str:
    return _hash_payload(
        {
            "contract": "combined-v3",
            "requested_projection": projection,
            "questions": [
                {
                    "question_id": item.question_id,
                    "source_content_hash": item.source_content_hash,
                }
                for item in questions
            ],
        }
    )


def _selected_projections(
    projection: AnalysisProjection,
) -> tuple[Literal["tag", "training_criteria"], ...]:
    if projection == "both":
        return _PROJECTIONS
    return (projection,)


def _saved_request_projections(record: Mapping[str, Any]) -> dict[str, frozenset[str]]:
    parts = frozenset(_selected_projections(_projection(record.get("projection") or "both")))
    result = {qid: parts for qid in record.get("question_sources", {})}
    # Directional repairs already carry their per-question scope in the
    # archived prompt. Old receipts retain that input in the same format.
    for qid, context in saved_repair_contexts(record).items():
        scopes = context.get("scopes")
        if qid in result and isinstance(scopes, list) and scopes:
            result[qid] = parts.intersection(scopes)
    return result


def saved_repair_contexts(record: Mapping[str, Any]) -> dict[str, Mapping[str, Any]]:
    messages = record.get("request", {}).get("input", [])
    try:
        questions = json.loads(messages[1]["content"][0]["text"])["questions"]
    except (IndexError, KeyError, TypeError, ValueError):
        return {}
    return {str(q["question_id"]): q["repair_context"] for q in questions
            if isinstance(q, Mapping) and "question_id" in q and isinstance(q.get("repair_context"), Mapping)}


def receive_archived_analysis(record: Mapping[str, Any], ids: Sequence[int], questions: Sequence[QuestionAnalysisInput],
                              *, contexts: Mapping[str, Mapping[str, Any]] | None = None):
    from .adapters import parse_combined_response

    schema = saved_analysis_output_schema(record)
    payload = parse_combined_response(str(record.get("raw_response") or ""), compatibility=schema is None)
    if contexts is None:
        contexts = saved_repair_contexts(record)
    requested = tuple(dataclass_replace(q, repair_context=contexts[str(q.question_id)])
                      if str(q.question_id) in contexts else q for q in questions)
    members = tuple(map(int, record.get("question_sources", ()))) or ids
    return receive_analysis_results(payload, members, output_schema=schema, questions=requested, selected_ids=ids)


def prepare_saved_analysis_retry(
    work_items: Sequence[QuestionAnalysisWorkItem], records: Sequence[Mapping[str, Any]],
) -> tuple[list[QuestionAnalysisWorkItem], dict[int, tuple[Mapping[str, Any], str]]]:
    """Bind a manual bank retry to the latest matching physical request for each question."""
    from .repository import AnalysisResponseArchive

    pending = {item.question.question_id: item for item in work_items if item.projection}
    prepared = {}
    saved_returns = {}
    for record in sorted(records, key=lambda row: row.get("created_at_ns", 0), reverse=True):
        if not pending:
            break
        sources = record.get("question_sources", {})
        members = [qid for qid in pending if str(qid) in sources]
        if not members or AnalysisResponseArchive.state(record) == "not_sent":
            continue
        candidates = {qid: pending.pop(qid) for qid in members}
        if AnalysisResponseArchive.state(record) != "received" or AnalysisResponseArchive.incomplete(record):
            continue
        scopes = _saved_request_projections(record)
        matched = {qid: item for qid, item in candidates.items()
                   if sources[str(qid)] == item.question.source_content_hash
                   and record.get("taxonomy_contracts", {}).get(str(qid)) == item.question.taxonomy_snapshot.to_dict()
                   and set(_selected_projections(item.projection)) <= scopes[str(qid)]}
        if not matched:
            continue
        contexts = saved_repair_contexts(record)
        try:
            accepted, errors, _ = receive_archived_analysis(record, tuple(matched),
                tuple(item.question for item in matched.values()), contexts=contexts)
        except (TypeError, ValueError):
            accepted, errors = {}, {}
        for qid, item in matched.items():
            if qid in accepted:
                saved_returns[qid] = accepted[qid], str(record.get("model_name") or "unknown")
                continue
            error = errors.get(qid)
            prior = contexts.get(str(qid), {})
            if error and error.previous_result:
                question = question_with_repair_context(item.question, validation_error=error.detail,
                    previous_result=error.previous_result, scopes=_selected_projections(item.projection),
                    allowed_changes=error.allowed_changes)
            elif prior.get("previous_result"):
                question = dataclass_replace(item.question, repair_context=prior)
            else:
                continue
            prepared[qid] = dataclass_replace(item, question=question)
    return [prepared.get(item.question.question_id, item) for item in work_items], saved_returns


def gateway_parallel_limit(gateway: QuestionAnalysisGateway) -> int:
    """Use the channel parallelism, bounded to 1..100 for every analysis entry."""
    value = getattr(gateway, "max_parallel_requests", 1)
    try:
        return max(1, min(100, int(value)))
    except (TypeError, ValueError, OverflowError):
        return 1


def _projection(value: object) -> AnalysisProjection:
    normalized = str(value or "").strip()
    if normalized not in {"both", "tag", "training_criteria"}:
        raise ValueError("analysis projection is invalid")
    return normalized  # type: ignore[return-value]


def estimated_image_tokens(images: Sequence[QuestionAnalysisImage]) -> int:
    return sum(max(900, math.ceil(len(image.content) / 1024) * 32) for image in images)


def _token_estimate(
    question: QuestionAnalysisInput,
    projection: AnalysisProjection,
) -> tuple[int, int]:
    context = question.tagging_context
    text_chars = len(
        json.dumps(
            {
                "context": context.to_dict(),
                "question_blocks": question.rich_question_blocks,
                "answer_blocks": question.rich_answer_blocks,
                "taxonomy_contract": question.taxonomy_contract,
                "repair_context": question.repair_context,
            },
            ensure_ascii=False,
            default=str,
        )
    )
    image_tokens = estimated_image_tokens(question.images)
    input_tokens = math.ceil(text_chars / 3) + image_tokens + 250
    output_tokens = 0
    if projection in {"both", "tag"}:
        output_tokens += 650
    if projection in {"both", "training_criteria"}:
        output_tokens += (
            500
            if question.question_type_group in {
                "single_choice",
                "fill_blank",
            }
            else 1_250
        )
    return input_tokens, output_tokens


def _question_batch_limit(question: QuestionAnalysisInput) -> int:
    text = str(question.tagging_context.question_text or "")
    if (
        question.images
        or question.question_type_group in {"proof", "construction"}
        or len(text) >= 480
        or any(
            token in text
            for token in ("综合与实践", "【探究】", "【模型", "【定义】")
        )
    ):
        return 1
    if question.question_type_group in {"single_choice", "fill_blank"}:
        return 5
    return 3


def _reject_score_fields(value: object, *, path: str = "root") -> None:
    if isinstance(value, Mapping):
        for raw_key, child in value.items():
            key = str(raw_key).strip().casefold()
            if key in _BANNED_SCORE_KEYS:
                raise ProjectionValidationError(
                    f"score field is forbidden at {path}.{key}"
                )
            _reject_score_fields(child, path=f"{path}.{key}")
    elif isinstance(value, (list, tuple)):
        for index, child in enumerate(value):
            _reject_score_fields(child, path=f"{path}[{index}]")


def _text_tuple(value: object) -> tuple[str, ...]:
    if not isinstance(value, (list, tuple)):
        return ()
    result: list[str] = []
    seen: set[str] = set()
    for item in value:
        text = str(item or "").strip()
        if text and text not in seen:
            seen.add(text)
            result.append(text)
    return tuple(result)


def _first_text(value: Mapping[str, Any], *keys: str) -> str:
    for key in keys:
        text = str(value.get(key) or "").strip()
        if text:
            return text
    return ""


def _safe_point_id(value: str) -> str:
    normalized = re.sub(r"[^a-z0-9_-]+", "-", value.casefold()).strip("-_")
    if not normalized or not normalized[0].isalpha():
        normalized = f"p-{normalized or 'point'}"
    return normalized[:64]


def _required_text(value: object, field_name: str) -> str:
    text = str(value or "").strip()
    if not text:
        raise ValueError(f"{field_name} must not be empty")
    return text


def _error_category(exc: BaseException) -> str:
    if isinstance(exc, LLMRequestDeferred):
        return "cancelled"
    if isinstance(exc, AnalysisRecoveryError):
        return exc.category
    from backend.schema_migrations import SchemaVersionError
    if isinstance(exc, (sqlite3.Error, SchemaVersionError, AnalysisConflictError)):
        return 'local_storage'
    transport = classify_transport_error(exc)
    if transport is not None:
        return transport.value
    if isinstance(exc, OSError):
        return 'local_storage'
    text = f"{type(exc).__name__} {exc}".casefold()
    if "rate limit" in text or "ratelimit" in text or "requestbursttoofast" in text:
        return "rate_limit"
    if "timeout" in text:
        return "timeout"
    if "json" in text or "parse" in text:
        return "parse"
    if "validation" in text or "schema" in text or "result" in text:
        return "validation"
    if "cancel" in text:
        return "cancelled"
    return "model"


def stops_batch_scheduling(category: str) -> bool:
    return category in {
        "response_archive",
        "outcome_unknown",
        "authentication",
        "cancelled",
        "invalid_request",
        "parameter_incompatible",
        "local_storage",
    }


def _gateway_feedback_limit(gateway: object) -> int:
    """Local repair-retry budget carried by the gateway (0 = never re-ask)."""
    values = [getattr(gateway, field, 0) for field in ('repair_budget', 'max_auto_retries')]
    return max(0, min(5, max((value for value in values if type(value) is int), default=0)))


def _unparsed_question_feedback(raw_text: str, question_id: int) -> Mapping[str, Any]:
    text = raw_text.strip()
    decoder = json.JSONDecoder()
    for match in re.finditer(r'(?<!\\)"question_id"\s*:\s*', text):
        try:
            value, _ = decoder.raw_decode(text, match.end())
            if model_question_id(value) != question_id:
                return {}
        except ValueError:
            return {}
    return {"raw_output": text[:8_000]} if text else {}


def _with_evidence_part_references(
    question: QuestionAnalysisInput, raw: Mapping[str, Any],
) -> QuestionAnalysisInput:
    evidence = raw.get("solution_evidence")
    parts = evidence.get("parts") if isinstance(evidence, Mapping) else None
    if not isinstance(parts, list):
        return question
    references = [
        {
            "part_id": str(part.get("part_id") or ""),
            "part_label": str(part.get("label") or ""),
            "evidence_point_ids": [
                str(point.get("evidence_point_id") or "")
                for point in (part.get("evidence_points") or ())
                if isinstance(point, Mapping)
            ],
        }
        for part in parts if isinstance(part, Mapping)
    ]
    return dataclass_replace(
        question, tagging_context=dataclass_replace(question.tagging_context, evidence_parts=tuple(references)),
    )


def _model_repairable_projections(failures: Mapping[str, _ProjectionFailure]) -> tuple[str, ...]:
    if any(failure.category == "source_task_contract" for failure in failures.values()):
        return ()
    return tuple(part for part, failure in failures.items()
                 if failure.category in {"tag_validation", "evidence_validation", "criteria_validation"})


def question_with_repair_context(
    question: QuestionAnalysisInput,
    *,
    validation_error: str,
    previous_result: Mapping[str, Any],
    scopes: Collection[str],
    allowed_changes: Sequence[str] = (),
) -> QuestionAnalysisInput:
    if set(scopes) == {"tag"}:
        question = _with_evidence_part_references(question, previous_result)
    return dataclass_replace(
        question,
        repair_context={
            "mode": "repair_previous_rejected_result",
            "validation_error": validation_error,
            "previous_result": dict(previous_result),
            "scopes": sorted(scopes),
            **({"allowed_changes": list(allowed_changes)} if allowed_changes else {}),
        },
    )


@dataclass(frozen=True, slots=True)
class _BatchAttempt:
    """One in-flight batch plus its remaining local repair budget."""

    batch: PlannedAnalysisBatch
    request_id: str
    feedback_left: int
    question_count: int
    # None = initial/whole-shape attempt (save every selected projection);
    # otherwise only the listed projections are (re)saved per question, so a
    # repair response that omits sibling projections cannot overwrite
    # already-succeeded work.
    repair_scopes: Mapping[int, frozenset[str]] | None = None


def _hash_payload(value: object) -> str:
    payload = json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _child_operation_id(
    operation_id: str,
    projection: AnalysisProjection,
) -> str:
    if projection == "both":
        return operation_id
    if projection == "tag":
        return f"{operation_id}:tag"
    return f"{operation_id}:evidence"


def _writer_audit_summary(
    writer: object,
    operation_id: str,
    question_ids: Sequence[int],
) -> Mapping[str, Any]:
    method = getattr(writer, "audit_summary", None)
    if not callable(method):
        return {}
    result = method(operation_id, question_ids)
    return dict(result) if isinstance(result, Mapping) else {}


def _merge_projection_audits(
    *audits: Mapping[str, Any],
) -> dict[str, Any]:
    list_fields = (
        "retrieval_misses",
        "proposals",
        "secondary_matches",
    )
    merged: dict[str, list[Any]] = {field_name: [] for field_name in list_fields}
    seen: dict[str, set[str]] = {field_name: set() for field_name in list_fields}
    for audit in audits:
        for field_name in list_fields:
            for item in audit.get(field_name, []):
                if not isinstance(item, Mapping):
                    continue
                signature = _hash_payload(dict(item))
                if signature in seen[field_name]:
                    continue
                seen[field_name].add(signature)
                merged[field_name].append(dict(item))
    merged["retrieval_miss_question_ids"] = sorted(
        {
            int(question_id)
            for audit in audits
            for question_id in audit.get("retrieval_miss_question_ids", [])
            if int(question_id) > 0
        }
    )
    merged["proposal_question_ids"] = sorted(
        {
            int(question_id)
            for audit in audits
            for question_id in audit.get("proposal_question_ids", [])
            if int(question_id) > 0
        }
    )
    merged['quality_notes'] = list(dict.fromkeys(str(note) for audit in audits
        for note in audit.get('quality_notes', []) if str(note).strip()))
    return merged


__all__ = [
    "AnalysisConflictError",
    "AnalysisProjection",
    "CombinedQuestionAnalysisModule",
    "GatewayBatchResponse",
    "GatewayUsage",
    "PlannedAnalysisBatch",
    "ProjectionStatus",
    "ProjectionValidationError",
    "QuestionAnalysisGateway",
    "QuestionAnalysisImage",
    "QuestionAnalysisInput",
    "QuestionAnalysisWorkItem",
    "QuestionTypeSuggestion",
    "QuestionTypeSuggestionWriter",
    "TagOnlyV1ResultAdapter",
    "TagProjectionWriter",
    "TrainingCriteriaDraft",
    "TrainingCriterionPoint",
    "combined_response_format",
    "receive_analysis_results",
    "criteria_from_confirmed_rubric",
    "answer_key_skeleton_from_solution_evidence",
    "grading_config_skeleton_from_solution_evidence",
    "rubric_skeleton_from_solution_evidence",
    "question_content_hash",
    "source_content_hash_reuse",
    "compatible_source_content_hashes",
    "source_content_hash_matches",
    "solution_evidence_source_content_hash",
    "training_criteria_from_solution_evidence",
    "training_criterion_source_reference",
    "plan_analysis_batches",
    "gateway_parallel_limit",
]
