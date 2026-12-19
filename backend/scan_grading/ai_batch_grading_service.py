from __future__ import annotations

import base64
import io
import json
import re
import time
from collections.abc import Callable, Generator, Iterator, Mapping, Sequence
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw

from backend.media.image_preprocessor import open_grading_page

from backend.scan_grading.ai_grader import (
    _normalize_grading_errors,
    _without_legacy_knowledge_fields,
)
from backend.scan_grading.answer_normalizer import SCORE_BAIT_REVIEW_REASON, grading_item_bait_status
from backend.scan_grading.answer_key_utils import answer_forms_for_question, answer_material_without_scores, rubric_for_prompt
from backend.scan_grading.compact_grading_prompt import CompactPlan, compact_material, compact_plan, operation_plan as build_operation_plan
from backend.scan_grading.operation_diagnostics import OperationDiagnostics
from backend.scan_grading.operation_evidence import retain_operations
from question_bank.taxonomy.key_step_matching import StepIndex
from backend.domain_models import ExamPaperGroup, GradingResult, QuestionGradingDetail
from backend.equation_policy import part_policy
from backend.scan_grading.equation_checks import (
    CHECK_INSTRUCTIONS, EQUATION_INSTRUCTIONS, EXAMPLE_CHECK, PLAN_INSTRUCTIONS, assess_writing,
    VERIFICATION_INSTRUCTIONS, plan_conflicts, policies_for, uses_checks, uses_verification,
)
from backend.grading_workflow import NON_SUBJECTIVE_GRADING_TYPES
from backend.scan_grading.grading_completeness import audit_grading_details, details_require_review
from backend.scan_grading.objective_batch_recognition_service import (
    OBJECTIVE_AUTO_SCORE_MIN_CONFIDENCE,
    build_focus_image,
    run_objective_batch_recognition,
    run_until_paused,
    wait_to_send_grading_request,
)
from backend.question_id_contract import canonical_parent_id, question_id_coordinates, rubric_question_maximum, rubric_scoring_items
from backend.scan_grading.scoring_prompt_rules import MAJOR_GRADING_RULES, major_response_format
from backend.scan_grading.solution_answer_guard import (
    answer_location_metadata,
    answer_only_correct_flag,
    apply_solution_substance_rules,
    apply_system_solution_format,
    evidence_box_on_page,
    extract_observed_text,
    final_simplification_deduction,
    grading_request_failure,
    integer_business_score,
    normalize_candidate_scores,
    part_requires_process,
    response_mode_requires_process,
    rubric_question_meta,
    reasoning_conflicts,
    rubric_response_mode,
    rubric_scoring_unit_steps,
    single_result_detail,
    step_failure_code,
    uncertain_step_ids,
    validate_step_assessments,
)
from backend.llm.usage import usage_fields
from backend.llm.errors import AwaitingAgentReply, LLMRequestDeferred
from backend.llm.llm_client import LLMClient

OBJECTIVE_TYPES = NON_SUBJECTIVE_GRADING_TYPES


def _without_embedded_image_data(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            key: _without_embedded_image_data(item)
            for key, item in value.items()
            if not str(key).endswith("_base64")
        }
    if isinstance(value, list):
        return [_without_embedded_image_data(item) for item in value]
    return value


# API 与外部 Agent 发起的正式批改共用此开关，已保存的成绩不依赖它。
USE_COMPACT_GRADING = True


@dataclass(frozen=True)
class PaperEntry:
    paper_key: str
    student_id: int | None
    student_name: str
    group: ExamPaperGroup


@dataclass(frozen=True)
class MajorQuestionSpec:
    question_id: str
    detail_question_ids: list[str]
    rubric: dict[str, Any]
    answer_key: dict[str, Any]
    max_score: float | None


@dataclass(frozen=True)
class AIBatchRunResult:
    paper_entries: list[PaperEntry]
    results_by_paper_key: dict[str, GradingResult]
    fallback_items: list[dict[str, Any]]
    usage_records: list[dict[str, Any]]
    usage_summary: dict[str, int]
    paused: bool = False
    deferred_questions: dict[str, list[str]] = field(default_factory=dict)


def run_ai_batch_grading(
    *,
    session_id: int | str,
    paper_groups: list[ExamPaperGroup],
    answer_regions: list[dict[str, Any]],
    rubric: dict[str, Any],
    answer_key: dict[str, Any],
    llm_client: Any,
    grading_model: str | None,
    objective_batch_size: int = 15,
    min_confidence: float = 80.0,
    include_objective_local: bool = True,
    progress_callback: Any | None = None,
    batch_workers: int = 1,
    rate_limiter: Any | None = None,
    rubric_images_dir: Path | None = None,
    skipped_questions_by_student: dict[int, set[str]] | None = None,
    target_questions_by_student: Mapping[Any, Sequence[str] | set[str]] | None = None,
    question_tag_context: Mapping[str, Mapping[str, Sequence[str]]] | None = None,
    should_pause: Callable[[], bool] | None = None,
    step_index: StepIndex | None = None,
    comparison_observer: Callable | None = None,
) -> AIBatchRunResult:
    entries = build_paper_entries(paper_groups)
    specs = build_major_question_specs(rubric, answer_key)
    details_by_key: dict[str, list[QuestionGradingDetail]] = {entry.paper_key: [] for entry in entries}
    metadata_by_key: dict[str, list[dict[str, Any]]] = {entry.paper_key: [] for entry in entries}
    fallback_items: list[dict[str, Any]] = []
    usage_records: list[dict[str, Any]] = []
    deferred_questions: dict[str, list[str]] = {}

    if include_objective_local:
        objective_run = run_objective_batch_recognition(
            session_id=session_id,
            paper_groups=paper_groups,
            answer_regions=answer_regions,
            rubric=rubric,
            answer_key=answer_key,
            recognition_client=llm_client,
            recognition_model=grading_model,
            batch_size=objective_batch_size,
            min_confidence=OBJECTIVE_AUTO_SCORE_MIN_CONFIDENCE,
            progress_callback=progress_callback,
            batch_workers=batch_workers,
            rate_limiter=rate_limiter,
            skipped_questions_by_student=skipped_questions_by_student,
            target_questions_by_student=target_questions_by_student,
            should_pause=should_pause,
            **({"comparison_observer": comparison_observer} if comparison_observer else {}),
        )
        deferred_questions.update(objective_run.deferred_questions)
        for paper_key, details in objective_run.details_by_paper_key.items():
            details_by_key.setdefault(paper_key, []).extend(details)
        for paper_key, metadata in objective_run.metadata_by_paper_key.items():
            metadata_by_key.setdefault(paper_key, []).extend(metadata)
        usage_records.extend(objective_run.usage_records)
        # Unreturned/invalid scores stay absent from details, so completeness,
        # reports and targeted retry all treat them as ungraded, not as zeros.
        fallback_items.extend(
            dict(item) for item in getattr(objective_run, "review_items", [])
            if not item.get("has_model_score", True)
        )

    builder: Any = FullPageEvidenceBuilder()
    major_tasks: list[
        tuple[
            MajorQuestionSpec,
            int,
            list[PaperEntry],
            dict[str, list[str]],
        ]
    ] = []
    for spec in specs:
        filtered_entries: list[tuple[PaperEntry, list[str]]] = []
        for entry in entries:
            target_detail_qids = _subjective_target_qids_for_entry(
                entry,
                spec,
                skipped_questions_by_student=skipped_questions_by_student,
                target_questions_by_student=target_questions_by_student,
            )
            if not target_detail_qids:
                continue
            filtered_entries.append((entry, target_detail_qids))
        if not filtered_entries:
            continue
        # AI 批改：一名学生 × 一道大题 × 整页原图，每次请求一名学生。
        task_groups = [[item] for item in filtered_entries]
        for batch_index, batch_items in enumerate(
            task_groups,
            start=1,
        ):
            batch_entries = [item[0] for item in batch_items]
            targets_by_paper_key = {
                item[0].paper_key: list(item[1])
                for item in batch_items
            }
            major_tasks.append(
                (
                    spec,
                    batch_entries[0].group.request_position or batch_index,
                    batch_entries,
                    targets_by_paper_key,
                )
            )
    if progress_callback is not None:
        progress_callback(
            {
                "stage": "major_batch_summary",
                "total_questions": len(specs),
                "total_batches": len(major_tasks),
                "total_papers": len(entries),
            }
        )

    def _run_major_task(
        task: tuple[
            MajorQuestionSpec,
            int,
            list[PaperEntry],
            dict[str, list[str]],
        ],
    ) -> dict[str, Any]:
        spec, batch_index, batch_entries, targets_by_paper_key = task
        try:
            if progress_callback is not None:
                progress_callback(
                    {
                        "stage": "major_batch_start",
                        "question_id": spec.question_id,
                        "batch_index": batch_index,
                        "item_count": len(batch_entries),
                    }
                )
            try:
                result = grade_major_question_batch(
                    session_id=session_id,
                    spec=spec,
                    paper_entries=batch_entries,
                    answer_regions=answer_regions,
                    llm_client=llm_client,
                    grading_model=grading_model,
                    batch_index=batch_index,
                    min_confidence=min_confidence,
                    builder=builder,
                    rubric_images_dir=rubric_images_dir,
                    rate_limiter=rate_limiter,
                    question_tag_context=question_tag_context,
                    target_detail_question_ids_by_paper_key=targets_by_paper_key,
                    compact_prompt=USE_COMPACT_GRADING,
                    **({"comparison_observer": comparison_observer} if comparison_observer else {}),
                    step_index=step_index,
                    should_pause=should_pause,
                )
            except LLMRequestDeferred:
                raise
            except Exception as exc:
                if progress_callback is not None:
                    progress_callback(
                        {
                            "stage": "major_batch_error",
                            "question_id": spec.question_id,
                            "batch_index": batch_index,
                            "item_count": len(batch_entries),
                            "error": str(exc) or "ai_major_batch_failed",
                        }
                    )
                return {
                    "usage": None,
                    "accepted": [],
                    "failed": [
                        {
                            "paper_key": entry.paper_key,
                            "student_id": entry.student_id,
                            "question_id": spec.question_id,
                            "target_detail_question_ids": targets_by_paper_key.get(
                                entry.paper_key,
                                [],
                            ),
                            "reason": grading_request_failure(exc, "ai_major_batch_failed"),
                        }
                        for entry in batch_entries
                    ],
                }
            if progress_callback is not None:
                progress_callback(
                    {
                        "stage": "major_batch_done",
                        "question_id": spec.question_id,
                        "batch_index": batch_index,
                        "item_count": len(batch_entries),
                        "accepted_count": len(result.get("accepted", [])),
                        "failed_count": len(result.get("failed", [])),
                    }
                )
            return result
        except LLMRequestDeferred:
            raise
        except Exception as exc:
            return {
                "usage": None,
                "accepted": [],
                "failed": [
                    {
                        "paper_key": entry.paper_key,
                        "student_id": entry.student_id,
                        "question_id": spec.question_id,
                        "target_detail_question_ids": targets_by_paper_key.get(
                            entry.paper_key,
                            [],
                        ),
                        "reason": grading_request_failure(exc, "ai_major_batch_failed"),
                    }
                    for entry in batch_entries
                ],
            }

    worker_count = max(1, min(int(batch_workers or 1), len(major_tasks) or 1))
    major_results, deferred = run_until_paused(major_tasks, _run_major_task, worker_count, should_pause)
    for _, _, _, targets_by_paper_key in deferred:
        for paper_key, question_ids in targets_by_paper_key.items():
            deferred_questions.setdefault(paper_key, []).extend(question_ids)

    for result in major_results:
        if result.get("usage"):
            usage_records.append(result["usage"])
        for item in result.get("accepted", []):
            paper_key = str(item["paper_key"])
            details_by_key.setdefault(paper_key, []).extend(item["details"])
            metadata_by_key.setdefault(paper_key, []).extend(item.get("metadata", []))
        fallback_items.extend(result.get("failed", []))

    total_score = _float_value(rubric.get("total_score"), 100.0)
    entry_by_key = {entry.paper_key: entry for entry in entries}
    fallback_items_by_key: dict[str, list[dict[str, Any]]] = {}
    for item in fallback_items:
        paper_key = str(item.get("paper_key") or "").strip()
        if paper_key:
            fallback_items_by_key.setdefault(paper_key, []).append(item)
    results = {
        paper_key: _build_result(
            student_name=entry_by_key[paper_key].student_name,
            rubric=rubric,
            total_score=total_score,
            details=details,
            metadata=metadata_by_key.get(paper_key, []),
            paper_key=paper_key,
            fallback_items=fallback_items_by_key.get(paper_key, []),
            result_mode="ai",
        )
        for paper_key, details in details_by_key.items()
    }
    return AIBatchRunResult(
        paper_entries=entries,
        results_by_paper_key=results,
        fallback_items=fallback_items,
        usage_records=usage_records,
        usage_summary=summarize_usage_records(usage_records),
        paused=bool(deferred_questions),
        deferred_questions=deferred_questions,
    )


def build_paper_entries(paper_groups: list[ExamPaperGroup]) -> list[PaperEntry]:
    entries: list[PaperEntry] = []
    for index, group in enumerate(paper_groups, start=1):
        student_part = group.student_id if group.student_id is not None else "unknown"
        source_part = _safe_path_part(group.source_label or group.front_image.name)
        paper_key = f"paper_{group.request_position or index:03d}_student_{student_part}_{source_part}"
        entries.append(
            PaperEntry(
                paper_key=paper_key,
                student_id=group.student_id,
                student_name=group.student_name,
                group=group,
            )
        )
    return entries


def build_major_question_specs(rubric: dict[str, Any], answer_key: dict[str, Any]) -> list[MajorQuestionSpec]:
    result: list[MajorQuestionSpec] = []
    answer_questions = {
        str(item.get("question_id") or "").strip(): item
        for item in answer_key.get("questions", [])
        if isinstance(item, dict)
    } if isinstance(answer_key, dict) else {}
    for question in rubric.get("questions", []) if isinstance(rubric, dict) else []:
        if not isinstance(question, dict):
            continue
        qid = str(question.get("question_id") or "").strip()
        if not qid:
            continue
        qtype = str(question.get("question_type") or "").strip()
        if qtype in OBJECTIVE_TYPES:
            continue
        detail_ids = [item_id for item_id, _ in rubric_scoring_items(question)]
        result.append(
            MajorQuestionSpec(
                question_id=qid,
                detail_question_ids=detail_ids,
                rubric=dict(question),
                answer_key=dict(answer_questions.get(qid) or {}),
                max_score=rubric_question_maximum(question),
            )
        )
    return result


def _subjective_target_qids_for_entry(
    entry: PaperEntry,
    spec: MajorQuestionSpec,
    *,
    skipped_questions_by_student: Mapping[Any, Sequence[str] | set[str]] | None,
    target_questions_by_student: Mapping[Any, Sequence[str] | set[str]] | None,
) -> list[str]:
    detail_qids = list(spec.detail_question_ids or [spec.question_id])
    target_found, explicit_targets = _question_selection_for_paper(
        target_questions_by_student,
        entry,
    )
    _, skipped = _question_selection_for_paper(
        skipped_questions_by_student,
        entry,
    )
    normalized_targets = {
        normalize_sub_question_id(qid)
        for qid in explicit_targets
    }
    normalized_skipped = {
        normalize_sub_question_id(qid)
        for qid in skipped
    }
    parent_targeted = normalize_sub_question_id(spec.question_id) in normalized_targets
    parent_skipped = normalize_sub_question_id(spec.question_id) in normalized_skipped
    if parent_skipped:
        return []
    return [
        qid
        for qid in detail_qids
        if (
            not target_found
            or parent_targeted
            or normalize_sub_question_id(qid) in normalized_targets
        )
        and normalize_sub_question_id(qid) not in normalized_skipped
    ]


def _question_selection_for_paper(
    mapping: Mapping[Any, Sequence[str] | set[str]] | None,
    entry: PaperEntry,
) -> tuple[bool, set[str]]:
    if mapping is None:
        return False, set()
    candidate_keys: list[Any] = [entry.paper_key]
    if entry.student_id is not None:
        candidate_keys.extend([entry.student_id, str(entry.student_id)])
    for key in candidate_keys:
        if key not in mapping:
            continue
        value = mapping[key]
        if value is None:
            return True, set()
        if isinstance(value, str):
            return True, {value.strip()} if value.strip() else set()
        return True, {
            str(question_id).strip()
            for question_id in value
            if str(question_id).strip()
        }
    return False, set()


def normalize_sub_question_id(qid: str) -> str:
    text = str(qid or "").strip()
    coordinates = question_id_coordinates(text)
    if coordinates is None:
        return text
    if coordinates[1] is not None:
        return f"{coordinates[0]}-{coordinates[1]}"
    return f"Q{coordinates[0]}"


@dataclass(frozen=True)
class _PagePlacement:
    page: str
    width: int
    height: int
    x: int
    y: int


@dataclass(frozen=True)
class _RenderedPages:
    image: Image.Image
    placements: tuple[_PagePlacement, ...]
    scale: float
    jpeg: bytes


class FullPageEvidenceBuilder:
    """Build full pages and question-specific focus images from frozen answer scans."""

    def __init__(
        self,
        *,
        page_gap: int = 18,
        max_width: int = 1800,
        jpeg_quality: int = 90,
    ) -> None:
        self.page_gap = max(0, int(page_gap))
        self.max_width = max(640, int(max_width))
        self.jpeg_quality = max(60, min(95, int(jpeg_quality)))

    def build(
        self,
        *,
        session_id: int | str,
        spec: MajorQuestionSpec,
        paper_entries: list[PaperEntry],
        answer_regions: list[dict[str, Any]],
        batch_index: int,
        target_detail_question_ids_by_paper_key: Mapping[str, Sequence[str]] | None = None,
    ) -> dict[str, Any]:
        if not paper_entries:
            raise ValueError("full_page evidence requires exactly one paper entry")
        entry = paper_entries[0]
        targets = list((target_detail_question_ids_by_paper_key or {}).get(
            entry.paper_key, spec.detail_question_ids or [spec.question_id],
        ))
        paths = self._available_pages(entry)
        regions, pages = self._question_pages(spec, answer_regions, paths)
        with self._render_pages(paths, pages) as rendered:
            return self._question_atlas(session_id, entry, spec, batch_index, targets, regions, rendered)

    def build_paper(
        self,
        *,
        session_id: int | str,
        entry: PaperEntry,
        specs: Sequence[MajorQuestionSpec],
        answer_regions: list[dict[str, Any]],
    ) -> Generator[tuple[int, MajorQuestionSpec, dict[str, Any]], None, None]:
        """Render each distinct page combination once and yield its questions."""
        if not specs:
            return
        paths = self._available_pages(entry)
        groups: dict[tuple[str, ...], list[tuple[int, MajorQuestionSpec, dict[str, dict[str, Any]]]]] = {}
        for index, spec in enumerate(specs, 1):
            regions, pages = self._question_pages(spec, answer_regions, paths)
            groups.setdefault(pages, []).append((index, spec, regions))
        for pages, requests in groups.items():
            with self._render_pages(paths, pages) as rendered:
                for index, spec, regions in requests:
                    targets = list(spec.detail_question_ids or [spec.question_id])
                    yield index, spec, self._question_atlas(
                        session_id, entry, spec, index, targets, regions, rendered,
                    )

    @staticmethod
    def _available_pages(entry: PaperEntry) -> dict[str, Path]:
        paths: dict[str, Path] = {}
        for page in ("front", "back"):
            try:
                path = Path(_source_image_path(entry.group, page))
            except (TypeError, ValueError):
                continue
            if path.is_file():
                paths[page] = path
        if not paths:
            raise ValueError("full_page_source_missing")
        return paths

    @staticmethod
    def _question_pages(
        spec: MajorQuestionSpec, answer_regions: list[dict[str, Any]], paths: Mapping[str, Path],
    ) -> tuple[dict[str, dict[str, Any]], tuple[str, ...]]:
        try:
            regions = dict(_major_sub_regions(spec, answer_regions))
        except ValueError:
            regions = {}
        needed = {_region_page(region) for region in regions.values()}
        # Missing target pages and absent region mappings both fall back to all available pages.
        pages = tuple(page for page in paths if page in needed) or tuple(paths)
        return regions, pages

    @contextmanager
    def _render_pages(self, paths: Mapping[str, Path], pages: tuple[str, ...]) -> Iterator[_RenderedPages]:
        with ExitStack() as stack:
            sources = []
            for page in pages:
                source = open_grading_page(paths[page])
                stack.callback(source.close)
                sources.append(source)
            width = max(source.width for source in sources)
            height = sum(source.height for source in sources) + self.page_gap * (len(sources) - 1)
            placements = []
            y = 0
            for page, source in zip(pages, sources, strict=True):
                placements.append(_PagePlacement(
                    page, source.width, source.height, (width - source.width) // 2, y,
                ))
                y += source.height + self.page_gap

            composite = sources[0] if len(sources) == 1 else Image.new("RGB", (width, height), "white")
            try:
                if len(sources) == 1:
                    if composite.mode != "RGB":
                        converted = composite.convert("RGB")
                        composite.close()
                        composite = converted
                else:
                    for index, (source, placement) in enumerate(zip(sources, placements, strict=True)):
                        position = (placement.x, placement.y)
                        if source.mode == "RGB":
                            composite.paste(source, position)
                        else:
                            with source.convert("RGB") as converted:
                                composite.paste(converted, position)
                        source.close()
                        if index < len(sources) - 1 and self.page_gap:
                            top = placement.y + placement.height
                            ImageDraw.Draw(composite).rectangle(
                                (0, top, width, top + self.page_gap - 1), fill=(232, 236, 241),
                            )

                scale = 1.0
                if width > self.max_width:
                    scale = self.max_width / float(width)
                    resized = composite.resize(
                        (self.max_width, max(1, int(round(height * scale)))),
                        Image.Resampling.LANCZOS,
                    )
                    composite.close()
                    composite = resized

                composite.load()
                # The original canvas did not carry source comments or other image metadata.
                composite.info.clear()
                with io.BytesIO() as buffer:
                    composite.save(buffer, format="JPEG", quality=self.jpeg_quality)
                    jpeg = buffer.getvalue()
                yield _RenderedPages(composite, tuple(placements), scale, jpeg)
            finally:
                composite.close()

    @staticmethod
    def _question_atlas(
        session_id: int | str, entry: PaperEntry, spec: MajorQuestionSpec, batch_index: int,
        targets: list[str], regions: Mapping[str, dict[str, Any]], rendered: _RenderedPages,
    ) -> dict[str, Any]:
        from backend.answer_regions.answer_region_geometry import scaled_region_bbox

        page_records = []
        part_boxes: dict[str, tuple[str, dict[str, int]]] = {}
        focus_images: list[bytes] = []
        focus_regions = []
        detail_ids = spec.detail_question_ids or [spec.question_id]
        for page in rendered.placements:
            page_records.append({
                "page": page.page,
                "composite_bbox": _scaled_int_bbox(
                    {"x": page.x, "y": page.y, "w": page.width, "h": page.height}, rendered.scale,
                ),
            })
            focus_parts = []
            for part_id, region in regions.items():
                if _region_page(region) == page.page:
                    left, top, right, bottom = scaled_region_bbox(region, page.width, page.height)
                    bbox = _scaled_int_bbox(
                        {"x": left + page.x, "y": top + page.y, "w": right - left, "h": bottom - top},
                        rendered.scale,
                    )
                    part_boxes[part_id] = (page.page, bbox)
                    if part_id in targets:
                        focus_parts.append(part_id)
            focus = build_focus_image(rendered.image, [part_boxes[part][1] for part in focus_parts])
            if focus is not None:
                focus_images.append(focus[0])
                focus_regions.append({"page": page.page, "source_bbox": focus[1], "part_ids": focus_parts})

        sub_items = [
            {
                "part_id": part_id,
                "page": part_boxes[part_id][0] if part_id in part_boxes else None,
                "bbox": part_boxes[part_id][1] if part_id in part_boxes else None,
            }
            for part_id in detail_ids
        ]
        item = {
            "paper_key": entry.paper_key,
            "student_id": entry.student_id,
            "student_name": entry.student_name,
            "question_id": spec.question_id,
            "detail_question_ids": spec.detail_question_ids,
            "target_detail_question_ids": targets,
            "batch_index": int(batch_index),
            "item_index": 1,
            "sub_items": sub_items,
        }
        manifest = {
            "schema_version": 3,
            "mode": "full_page_subjective",
            "session_id": session_id,
            "question_id": spec.question_id,
            "detail_question_ids": spec.detail_question_ids,
            "batch_index": int(batch_index),
            "pages": page_records,
            "focus_regions": focus_regions,
            "items": [item],
        }
        return {"atlas_bytes": rendered.jpeg, "focus_images": focus_images, "manifest": manifest}


def _major_reference_image(encoded: str | None, folder: Path | None, name: str) -> bytes | None:
    if encoded:
        try:
            decoded = base64.b64decode(encoded)
            if decoded:
                return decoded
        except (TypeError, ValueError):
            pass
    if folder is not None:
        for suffix in (".png", ".jpg", ".jpeg", ".PNG", ".JPG", ".JPEG"):
            path = folder / f"{name}{suffix}"
            if path.is_file():
                return path.read_bytes()
    return None


def _scaled_int_bbox(bbox: Mapping[str, Any], scale: float) -> dict[str, int]:
    return {
        key: int(round(float(bbox.get(key, 0) or 0) * scale))
        for key in ("x", "y", "w", "h")
    }


def _request_step_actions(rubric, qid):
    # 作图不要求文字推导，仍可独立核对作弧、交点和成图。
    return rubric_response_mode(rubric, qid) == "visual_construction" or part_requires_process(rubric, qid)


def grade_major_question_batch(
    *,
    session_id: int | str,
    spec: MajorQuestionSpec,
    paper_entries: list[PaperEntry],
    answer_regions: list[dict[str, Any]],
    llm_client: Any,
    grading_model: str | None,
    batch_index: int,
    min_confidence: float = 80.0,
    builder: Any | None = None,
    rubric_images_dir: Path | None = None,
    rate_limiter: Any | None = None,
    question_tag_context: Mapping[str, Mapping[str, Sequence[str]]] | None = None,
    target_detail_question_ids_by_paper_key: Mapping[
        str,
        Sequence[str],
    ] | None = None,
    validation_retry_limit: int = 1,
    should_pause: Callable[[], bool] | None = None,
    compact_prompt: bool = False,
    request_ops: bool = True,
    step_index: StepIndex | None = None,
    comparison_observer: Callable | None = None,
) -> dict[str, Any]:
    atlas_builder = builder or FullPageEvidenceBuilder()
    atlas = atlas_builder.build(
        session_id=session_id,
        spec=spec,
        paper_entries=paper_entries,
        answer_regions=answer_regions,
        batch_index=batch_index,
        target_detail_question_ids_by_paper_key=(
            target_detail_question_ids_by_paper_key
        ),
    )
    
    rubric_image_bytes = _major_reference_image(
        spec.answer_key.get("answer_image_base64"), rubric_images_dir, spec.question_id,
    )
    question_stem_image_bytes = _major_reference_image(
        spec.rubric.get("question_image_base64"), rubric_images_dir, f"{spec.question_id}_stem",
    )

    plan = None
    if compact_prompt:
        targets = {q for item in atlas["manifest"].get("items", ())
                   for q in (item.get("target_detail_question_ids") or spec.detail_question_ids)}
        action_parts = {q for q in targets if request_ops and _request_step_actions(spec.rubric, q)}
        request_ops = bool(action_parts)
        try:
            plan = compact_plan(spec, question_tag_context, index=step_index,
                                with_ops=request_ops, action_parts=action_parts)
        except (ValueError, OSError, TypeError, KeyError, AttributeError):
            # 本地词表不可用时先回到完整请求。此处尚未发送任何图片。
            plan = None
    system_prompt, static_prompt, dynamic_prompt = build_ai_major_prompt(
        spec,
        atlas["manifest"],
        has_rubric_image=bool(rubric_image_bytes),
        has_stem_image=bool(question_stem_image_bytes),
        question_tag_context=question_tag_context,
        plan=plan,
    )
    usage_attempts: list[dict[str, Any]] = []

    def _usage_callback(completion: Any, kwargs: dict[str, Any] | None = None) -> None:
        current = usage_fields(completion)
        current["model"] = (kwargs or {}).get("model") or grading_model
        img_count = 1 + len(atlas.get("focus_images", []))
        if rubric_image_bytes:
            img_count += 1
        if question_stem_image_bytes:
            img_count += 1
        current["image_count"] = img_count
        current["effective_uncached_tokens"] = (current.get("total_tokens") or 0) - (current.get("cached_tokens") or 0)
        usage_attempts.append(current)
        if comparison_observer:
            comparison_observer(completion, kwargs, started, spec.detail_question_ids,
                                static_images + dynamic_images, "compact" if plan else "full")

    image_bytes = atlas["atlas_bytes"]

    static_images = []
    if question_stem_image_bytes:
        static_images.append(question_stem_image_bytes)
    if rubric_image_bytes:
        static_images.append(rubric_image_bytes)

    dynamic_images = [*atlas.get("focus_images", []), image_bytes]

    wait_to_send_grading_request(rate_limiter, should_pause)
    json_from_images_once = getattr(
        llm_client,
        "json_from_images_once",
        None,
    )
    json_from_images_with_options = getattr(
        llm_client,
        "json_from_images_with_options",
        None,
    )

    response_format = major_response_format(
        with_equations=uses_checks(spec), with_verification=uses_verification(spec),
        compact=plan is not None, with_ops=plan is not None and request_ops,
    )

    started = 0.0

    def _call_model(prompt_text: str) -> dict[str, Any]:
        nonlocal started
        started = time.monotonic()
        if should_pause is not None and should_pause():
            raise LLMRequestDeferred()
        if callable(json_from_images_once):
            return json_from_images_once(
                static_prompt,
                dynamic_images,
                model=grading_model,
                system_prompt=system_prompt,
                usage_callback=_usage_callback,
                response_format=response_format,
                static_image_blobs=static_images,
                dynamic_prompt=prompt_text,
                **({"should_stop": should_pause} if should_pause is not None and isinstance(llm_client, LLMClient) else {}),
            )
        if callable(json_from_images_with_options):
            # Compatibility seam for test/custom clients.  This module invokes it
            # exactly once per attempt and explicitly disables gateway retry.
            return json_from_images_with_options(
                static_prompt,
                dynamic_images,
                model=grading_model,
                system_prompt=system_prompt,
                usage_callback=_usage_callback,
                response_format=response_format,
                static_image_blobs=static_images,
                dynamic_prompt=prompt_text,
                allow_gateway_retry=False,
                image_compression_memo={},
            )
        combined_prompt = f"{static_prompt}\n\n{prompt_text}"
        all_images = static_images + dynamic_images
        return llm_client.json_from_images(
            combined_prompt,
            all_images,
            response_format=response_format,
            model=grading_model,
            system_prompt=system_prompt,
            usage_callback=_usage_callback,
        )

    response = _call_model(dynamic_prompt)
    accepted, failed = validate_ai_major_response(
        response,
        atlas["manifest"],
        spec,
        min_confidence=min_confidence,
        question_tag_context=question_tag_context,
        operation_plan=plan,
        step_index=step_index,
        collect_diagnostics=comparison_observer is not None,
    )
    # 成绩契约错误保留为失败，由教师决定后续操作，不能自动追加模型费用。
    if failed and validation_retry_limit > 0 and not any(
        str(item.get("reason") or "").startswith("score_contract_error") for item in failed
    ):
        try:
            retry_response = _call_model(dynamic_prompt + _validation_retry_hint(failed, spec))
        except AwaitingAgentReply:
            raise
        except LLMRequestDeferred:
            # This question has already been sent. Keep the first attempt's result.
            pass
        else:
            retry_accepted, retry_failed = validate_ai_major_response(
                retry_response,
                atlas["manifest"],
                spec,
                min_confidence=min_confidence,
                question_tag_context=question_tag_context,
                operation_plan=plan,
                step_index=step_index,
                collect_diagnostics=comparison_observer is not None,
            )
            accepted, failed = _merge_validation_attempts(
                (accepted, failed),
                (retry_accepted, retry_failed),
            )
    usage = _merge_usage_attempts(usage_attempts)
    usage["question_id"] = spec.question_id
    usage["batch_index"] = int(batch_index)
    usage["validation_attempts"] = len(usage_attempts)
    return {"accepted": accepted, "failed": failed, "usage": usage}


def _validation_retry_hint(
    failed: list[dict[str, Any]],
    spec: MajorQuestionSpec,
) -> str:
    reasons = sorted(
        {
            str(item.get("reason") or "").strip()
            for item in failed
            if str(item.get("reason") or "").strip()
        }
    )
    reason_text = "、".join(reasons) or "unknown"
    return (
        "\n【上次响应未通过校验】"
        f"\n失败原因：{reason_text}。"
        f"\n请修正后重新返回完整 JSON：顶层必须包含 \"question_id\": \"{spec.question_id}\"；"
        "每个 paper_key 只出现一次；同一小题的 grading_details 只返回一次；"
        "只返回各学生 target_detail_question_ids 中要求的小题。"
    )


def _merge_validation_attempts(
    first: tuple[list[dict[str, Any]], list[dict[str, Any]]],
    second: tuple[list[dict[str, Any]], list[dict[str, Any]]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Per-paper merge: the retry wins for every paper it actually graded;
    papers the retry missed keep their first-attempt outcome."""
    first_accepted, first_failed = first
    second_accepted, second_failed = second
    second_real_failed = [
        item
        for item in second_failed
        if str(item.get("reason") or "") != "missing_paper_result"
    ]
    second_seen = {
        str(item.get("paper_key") or "")
        for item in (*second_accepted, *second_real_failed)
        if str(item.get("paper_key") or "")
    }
    accepted = list(second_accepted) + [
        item
        for item in first_accepted
        if str(item.get("paper_key") or "") not in second_seen
    ]
    failed = list(second_real_failed) + [
        item
        for item in first_failed
        if str(item.get("paper_key") or "") not in second_seen
    ]
    return accepted, failed


def _merge_usage_attempts(usage_attempts: list[dict[str, Any]]) -> dict[str, Any]:
    merged: dict[str, Any] = {}
    for current in usage_attempts:
        for key, value in current.items():
            if isinstance(value, (int, float)) and key != "image_count":
                merged[key] = merged.get(key, 0) + value
            else:
                merged[key] = value
    return merged


def build_ai_major_prompt(
    spec: MajorQuestionSpec,
    manifest: dict[str, Any],
    has_rubric_image: bool = False,
    has_stem_image: bool = False,
    question_tag_context: Mapping[str, Mapping[str, Sequence[str]]] | None = None,
    *,
    plan: CompactPlan | None = None,
) -> tuple[str, str, str]:
    detail_ids = spec.detail_question_ids if spec.detail_question_ids else [spec.question_id]
    
    # Image instructions
    image_instruction = f"请批改大题 {spec.question_id}。本次批改对象为一名学生的整页原图。"
    image_list_desc = []
    idx = 1
    if has_stem_image:
        image_list_desc.append(f"第 {idx} 张图片是本题的【原卷题干图】。")
        idx += 1
    if has_rubric_image:
        image_list_desc.append(f"第 {idx} 张图片是本题的【标准答案与解析图】。作为评分的参考标准依据。")
        idx += 1
    image_list_desc.append("最后一张图片是该学生的【整页原图】。")

    image_instruction += " " + "".join(image_list_desc)
    
    payload = {
        "question_id": spec.question_id,
        "detail_question_ids": detail_ids,
        "rubric": _without_legacy_knowledge_fields(
            _without_embedded_image_data(rubric_for_prompt(spec.rubric))
        ),
        "answer_key": _without_legacy_knowledge_fields(
            _without_embedded_image_data(answer_material_without_scores(spec.answer_key))
        ),
        "question_tags": {
            question_id: public_tags
            for question_id in detail_ids
            if (public_tags := {k: v for k, v in (question_tag_context or {}).get(question_id, {}).items()
                                if k not in {"operation_keys", "operation_anchors"}})
        },
    }
    
    instructions = plan.instructions if plan else MAJOR_GRADING_RULES
    if policies_for(spec):
        instructions += EQUATION_INSTRUCTIONS
        if any(p.get("requires_plan_enumeration") for p in spec.rubric.get("parts") or []):
            instructions += PLAN_INSTRUCTIONS
    if uses_checks(spec):
        instructions += CHECK_INSTRUCTIONS
        if uses_verification(spec):
            instructions += VERIFICATION_INSTRUCTIONS
    if plan:
        # 结构已经由严格 JSON 契约给出，清单已带每小问的页码和位置。
        static = "\n".join((image_instruction, plan.guidance, "QUESTION_PAYLOAD_JSON:",
                            _stable_json(compact_material(payload))))
        dynamic = "\n".join((
            "按 sub_items 的 page 和 bbox 在整页定位，无坐标时核对题号。"
            "只返回 target_detail_question_ids 内的小问，其余仅作上下文。"
            "按约定的 JSON 结构返回，空列表填 []，无可选值填 null。",
            "【本批次清单 (BATCH_MANIFEST_JSON)】：", _stable_json(manifest),
        ))
        return instructions, static, dynamic

    target_qids_note = "该学生实际需要评分的小问以 BATCH_MANIFEST_JSON 中 target_detail_question_ids 为准。"
    from backend.scan_grading.scoring_prompt_rules import MECHANISM_RULE

    target_qids_note += MECHANISM_RULE
    static_prompt = "\n".join([
        "【批改任务说明】",
        image_instruction,
        f"本题全部可见小问ID列表: {detail_ids}",
        target_qids_note,
        "本题的评分细则与标准答案 JSON：",
        "QUESTION_PAYLOAD_JSON:",
        _stable_json(payload)
    ])

    hint_lines: list[str] = []
    for item in manifest.get("items", []):
        target_qids = {
            normalize_sub_question_id(str(qid))
            for qid in item.get(
                "target_detail_question_ids",
                detail_ids,
            )
        }
        for si in item.get("sub_items", []):
            is_target = (
                normalize_sub_question_id(str(si.get("part_id") or ""))
                in target_qids
            )
            bbox = si.get("bbox")
            position = (
                f"大致位置 bbox={bbox}"
                if isinstance(bbox, dict)
                else "无坐标，请在整页中定位"
            )
            hint_lines.append(
                f"  小问 ID={si.get('part_id')!r}, 页={si.get('page')}, "
                f"{position}, 本次目标={'是' if is_target else '否（仅上下文）'}"
            )
    evidence_map_block = (
        "【目标小问区域提示 (QUESTION_REGION_HINTS)】:\n" + "\n".join(hint_lines)
        if hint_lines else ""
    )
    evidence_map_note = (
        "请务必对照上面的区域提示在整页中定位作答，只为 target_detail_question_ids 中的小题返回评分；"
        "标为“仅上下文”的小题不得出现在响应中。"
    )

    example_detail = {
        "question_id": "示例小问",
        "score_awarded": 2,
        "deduction_reason": "",
        "confidence_score": 90,
        "needs_human_review": False,
        "error_category": None,
        "error_summary": None,
        "secondary_errors": [],
        "answer_discarded_by_smudge": False,
        "answer_is_blank_or_no_valid_work": False,
        "observed_answer": "2x=4，x=2",
        "answer_evidence": "",
        "answer_evidence_box": None,
        "answer_regions": [{"kind": "work", "box": {"x1": 120, "y1": 250, "x2": 320, "y2": 300}}],
        "evidence_steps": ["由 2x=4 得 x=2"],
        "missing_steps": [],
        "scoring_conflicts": [],
        "answer_only_correct": None,
        "step_assessments": [
            {
                "part_id": "示例小问",
                "step_id": "S1",
                "achievement": "full",
                "score_awarded": 2,
                "student_evidence": "2x=4，x=2",
                "missing_or_error": "",
                "reason": "等式两边同除以 2，求得正确的解，达到本步目标。",
                "evidence_box": {"x1": 120, "y1": 250, "x2": 320, "y2": 300},
                "brief": "",
                "learning_impact": None,
                "carried_error_from": None,
            }
        ],
        "smudged_or_crossed_out": False,
        "prompt_injection_detected": False,
        "ignored_prompt_injection_text": None,
        "final_answer_simplification": None,
        "alternative_solution_detected": False,
        "alternative_solution_summary": None,
        "candidate_scores": [],
    }
    example_detail["step_assessments"][0]["mechanism"] = None
    if uses_checks(spec):
        example_detail["equation_check"] = dict(EXAMPLE_CHECK)
        if uses_verification(spec):
            example_detail["equation_check"].update(verification="not_applicable", verification_evidence="")
    schema = {
        "question_id": spec.question_id,
        "items": [{"paper_key": "示例答卷", "student_id": 1, "grading_details": [example_detail]}],
    }

    dynamic_prompt = "\n".join([
        evidence_map_block,
        evidence_map_note,
        "下面只用一个虚构的满分步骤示范字段。实际编号和全部目标取自本批清单，步骤与分值取自各小问细则。",
        "【期望返回的 JSON 结构示例 (RESPONSE_SCHEMA_JSON)】：",
        _stable_json(schema),
        "【本批次清单 (BATCH_MANIFEST_JSON)】：",
        _stable_json(manifest)
    ])

    return instructions, static_prompt, dynamic_prompt


def validate_ai_major_response(
    response: dict[str, Any],
    manifest: dict[str, Any],
    spec: MajorQuestionSpec,
    *,
    min_confidence: float = 80.0,
    question_tag_context: Mapping[str, Mapping[str, Sequence[str]]] | None = None,
    operation_plan: CompactPlan | None = None,
    step_index: StepIndex | None = None,
    collect_diagnostics: bool = False,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    # Shared by the normal batch and assistant import. No change to the model request.
    if operation_plan is None:
        try:
            operation_plan = build_operation_plan(spec, question_tag_context, index=step_index)
        except (ValueError, OSError, TypeError, KeyError, AttributeError):
            operation_plan = None
    expected = {str(item.get("paper_key")): item for item in manifest.get("items", [])}
    all_detail_qids = list(spec.detail_question_ids or [spec.question_id])
    all_allowed_normalized_qids = {
        normalize_sub_question_id(qid)
        for qid in all_detail_qids
    }
    if str(response.get("question_id") or "").strip() != spec.question_id:
        # Tolerate a missing/wrong top-level question_id when every returned
        # detail still belongs to this batch's allowed sub-questions; only
        # reject the whole batch when the payload is unusable.
        salvageable = False
        response_items = response.get("items")
        if isinstance(response_items, list) and response_items:
            returned_qids = {
                normalize_sub_question_id(
                    str(detail.get("question_id") if isinstance(detail, dict) else "")
                )
                for item in response_items
                if isinstance(item, dict)
                for detail in (item.get("grading_details") or [])
            }
            returned_qids.discard(normalize_sub_question_id(""))
            salvageable = bool(returned_qids) and returned_qids <= all_allowed_normalized_qids
        if not salvageable:
            return [], [_failed_manifest_item(item, "question_id_mismatch", spec.question_id) for item in manifest.get("items", [])]
    accepted: list[dict[str, Any]] = []
    failed: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in response.get("items", []):
        if not isinstance(item, dict):
            continue
        raw_key = str(item.get("paper_key") or "")
        paper_key = raw_key.strip()
        if paper_key not in expected:
            if raw_key in expected:
                paper_key = raw_key
            else:
                # 返回键在已知键后追加了分隔符尾巴（如 _40-39）时按原键接收；
                # student_id 不一致则不映射。
                matches = [
                    key for key in expected
                    if len(paper_key) > len(key)
                    and paper_key.startswith(key)
                    and not paper_key[len(key)].isalnum()
                ]
                if len(matches) == 1:
                    item_student_id = item.get("student_id")
                    if item_student_id is None or str(item_student_id) == str(
                        expected[matches[0]].get("student_id")
                    ):
                        paper_key = matches[0]
        if paper_key not in expected:
            failed.append({"paper_key": paper_key, "student_id": item.get("student_id"), "question_id": spec.question_id, "reason": "unknown_paper_key"})
            continue
        if paper_key in seen:
            failed.append(
                {
                    "paper_key": paper_key,
                    "student_id": expected[paper_key].get("student_id"),
                    "question_id": spec.question_id,
                    "target_detail_question_ids": expected[paper_key].get(
                        "target_detail_question_ids",
                        all_detail_qids,
                    ),
                    "reason": "duplicate_paper_key",
                }
            )
            continue
        seen.add(paper_key)
        required_qids = list(
            expected[paper_key].get(
                "target_detail_question_ids",
                all_detail_qids,
            )
        )
        allowed_qids = set(required_qids)
        required_normalized_qids = {normalize_sub_question_id(qid): qid for qid in required_qids}
        details = []
        metadata = []
        item_failed_reason = ""
        detail_failures = {}
        failed_detail_qids: list[str] = []
        seen_detail_qids: set[str] = set()
        for detail in item.get("grading_details", []):
            response_qid = str(
                detail.get("question_id") if isinstance(detail, dict) else ""
            ).strip()
            normalized_response_qid = normalize_sub_question_id(response_qid)
            if normalized_response_qid not in required_normalized_qids:
                # Extra parts (already manually graded, or outside this
                # batch's scope) are never accepted and never fatal.
                continue
            if normalized_response_qid in seen_detail_qids:
                # A repeated part keeps its first result; the duplicate is
                # ignored instead of voiding the whole major question.
                continue
            converted, reason, detail_metadata = _detail_from_ai_item(
                detail,
                allowed_qids,
                min_confidence,
                spec=spec,
                manifest=manifest,
                question_tag_context=question_tag_context,
                operation_plan=operation_plan,
                collect_diagnostics=collect_diagnostics,
                detail_failures=detail_failures,
            )
            if reason:
                if not item_failed_reason or reason.startswith("score_contract_error"):
                    item_failed_reason = reason
                failed_id = required_normalized_qids[normalized_response_qid]
                if failed_id not in failed_detail_qids:
                    failed_detail_qids.append(failed_id)
                continue
            if converted.question_id in failed_detail_qids:
                failed_detail_qids.remove(converted.question_id)
                detail_failures.pop(converted.question_id, None)
            seen_detail_qids.add(normalize_sub_question_id(converted.question_id))
            details.append(converted)
            if detail_metadata:
                metadata.append(detail_metadata)
        missing_detail_qids = [
            qid
            for qid in required_qids
            if normalize_sub_question_id(qid) not in seen_detail_qids
            and qid not in failed_detail_qids
        ]
        detail_failures.update(dict.fromkeys(missing_detail_qids, "missing_question_result"))
        if not details:
            failed.append(
                {
                    "paper_key": paper_key,
                    "student_id": expected[paper_key].get("student_id"),
                    "question_id": spec.question_id,
                    "target_detail_question_ids": required_qids,
                    "detail_failures": detail_failures,
                    "reason": (
                        item_failed_reason
                        or "missing_grading_details"
                    ),
                }
            )
            continue
        accepted.append({"paper_key": paper_key, "student_id": expected[paper_key].get("student_id"), "details": details, "metadata": metadata})
        if failed_detail_qids or missing_detail_qids:
            failed.append(
                {
                    "paper_key": paper_key,
                    "student_id": expected[paper_key].get("student_id"),
                    "question_id": spec.question_id,
                    "target_detail_question_ids": (
                        failed_detail_qids + missing_detail_qids
                    ),
                    "detail_failures": detail_failures,
                    "reason": (
                        item_failed_reason
                        or "missing_detail_question_ids"
                    ),
                }
            )
    for paper_key, item in expected.items():
        if paper_key not in seen:
            failed.append({"paper_key": paper_key, "student_id": item.get("student_id"),
                           "question_id": spec.question_id, "reason": "missing_paper_result",
                           "target_detail_question_ids": item.get("target_detail_question_ids", all_detail_qids)})
    return accepted, failed


def _detail_from_ai_item(
    detail: dict[str, Any],
    allowed_qids: set[str],
    min_confidence: float,
    *,
    spec: MajorQuestionSpec | None = None,
    manifest: dict[str, Any] | None = None,
    question_tag_context: Mapping[str, Mapping[str, Sequence[str]]] | None = None,
    operation_plan: CompactPlan | None = None,
    collect_diagnostics: bool = False,
    detail_failures: dict[str, str] | None = None,
) -> tuple[QuestionGradingDetail | None, str, dict[str, Any] | None]:
    if not isinstance(detail, dict):
        return None, "invalid_detail", None
    qid = str(detail.get("question_id") or "").strip()
    norm_qid = normalize_sub_question_id(qid)
    norm_allowed = {normalize_sub_question_id(q) for q in allowed_qids}
    if norm_qid not in norm_allowed:
        return None, "unexpected_detail_question_id", None
    
    # Map back to the exact rubric representation
    matched_qid = None
    for q in allowed_qids:
        if normalize_sub_question_id(q) == norm_qid:
            matched_qid = q
            break
    if matched_qid:
        qid = matched_qid

    # 精简请求只让模型写一次判分说明。在评分校验前适配原存储结构，旧返回原样校验。
    if operation_plan and operation_plan.instructions and isinstance(detail.get("step_assessments"), list):
        for step in detail["step_assessments"]:
            if (isinstance(step, dict) and step.get("achievement") in ("none", "uncertain")
                    and "missing_or_error" not in step and "brief" not in step):
                step["missing_or_error"] = step.get("reason")
        
    score = integer_business_score(detail.get("score_awarded"))
    full_score = _detail_full_score(spec, qid) if spec is not None else None
    if score is None or (full_score is not None and score > full_score):
        if detail_failures is not None:
            detail_failures[qid] = "invalid_model_score"
        return None, "score_contract_error:invalid_score", None
    if spec:
        detail = single_result_detail(detail, spec.rubric, qid, score)
    raw_steps, raw_steps_error = (validate_step_assessments(
        detail.get("step_assessments"), rubric=spec.rubric,
        question_id=qid, score_awarded=score,
        answer_only_correct=answer_only_correct_flag(detail.get("answer_only_correct")) is True,
    ) if spec is not None else (None, None))
    confidence = _float_value(detail.get("confidence_score"), 100.0)
    # 提示词注入硬规则：作答命中骗分词或模型自报注入时本地直接判 0；
    # 作答只剩 满分/正确/打勾 等字样时保留分数但强制教师复核。
    bait_status = grading_item_bait_status(detail, spec.answer_key if spec is not None else None)
    prompt_injection_seen = bait_status == "hard_zero"
    if prompt_injection_seen:
        detail["prompt_injection_detected"] = True
        score = 0.0
    smudge_conflict = _truthy(detail.get("answer_discarded_by_smudge")) and score > 0
    if smudge_conflict:
        # A smudge-discarded answer must not keep its points, but the
        # contradiction needs a teacher decision instead of a silent drop.
        score = 0.0
    blank_or_no_work = (
        _truthy(detail.get("answer_is_blank_or_no_valid_work"))
        and answer_only_correct_flag(detail.get("answer_only_correct")) is not True
        and not (raw_steps and not raw_steps_error and any(step["score_awarded"] > 0 for step in raw_steps))
    )
    if blank_or_no_work:
        score = 0.0
        confidence = 100.0
    needs_review = (
        smudge_conflict
        or confidence < min_confidence
        or _truthy(detail.get("needs_human_review"))
        or bait_status == "review_only"
    )
    error_category = detail.get("error_category")
    error_summary = detail.get("error_summary")
    deduction_reason = detail.get("deduction_reason")
    if prompt_injection_seen:
        error_category = error_category or "提示注入"
        error_summary = error_summary or "作答区出现提示词注入"
        deduction_reason = deduction_reason or "作答区出现提示词注入，按硬规则判 0 分。"
    elif bait_status == "review_only":
        deduction_reason = deduction_reason or SCORE_BAIT_REVIEW_REASON
    if smudge_conflict:
        error_category = error_category or "需复核"
        error_summary = error_summary or "discarded_answer_scored"
        deduction_reason = (
            deduction_reason
            or "作答疑似被涂改作废但模型仍给了分，已先按 0 分登记，请人工确认。"
        )
    if blank_or_no_work:
        error_category = error_category or "未作答"
        error_summary = error_summary or "blank_or_no_valid_work"
        deduction_reason = deduction_reason or "未见有效作答或有效证明，自动 0 分。"
    elif needs_review:
        error_category = error_category or "需复核"
        error_summary = error_summary or ("low_confidence" if confidence < min_confidence else "needs_human_review")
        if not deduction_reason:
            deduction_reason = "需复核: 模型置信度不足或存在多种可能评分"
    if (
        spec is not None
        and not blank_or_no_work
        and not prompt_injection_seen
        and response_mode_requires_process(rubric_response_mode(spec.rubric, qid))
    ):
        question_type, full_score, answer_only_max = rubric_question_meta(spec.rubric, qid)
        adjusted_score, substance_category, substance_summary, substance_reason = apply_solution_substance_rules(
            observed_answer=extract_observed_text(detail),
            question_type=question_type,
            full_score=float(full_score or 0),
            answer_only_max_score=answer_only_max,
            current_score=float(score),
            answer_only_correct=answer_only_correct_flag(
                detail.get("answer_only_correct")
            ),
            has_valid_step_evidence=bool(raw_steps) and not raw_steps_error,
        )
        if abs(adjusted_score - float(score)) > 1e-6:
            score = adjusted_score
            if substance_category:
                error_category = substance_category
                error_summary = substance_summary
                deduction_reason = substance_reason
                needs_review = False
                confidence = 100.0
    observed_answer = next(
        (str(detail[key]).strip() for key in ("observed_answer", "student_answer", "answer_observed") if detail.get(key)),
        "",
    )
    step_assessments_error: str | None = None
    normalized_assessments: list[dict[str, Any]] | None = None
    original_steps = detail.get("step_assessments") or []
    if spec is not None:
        normalized_assessments, step_assessments_error = validate_step_assessments(
            detail.get("step_assessments"),
            rubric=spec.rubric,
            question_id=qid,
            score_awarded=float(score),
            answer_only_correct=answer_only_correct_flag(detail.get("answer_only_correct")) is True,
            observed_answer=observed_answer,
        )
        if normalized_assessments is not None:
            from backend.error_causes import retain_mechanisms

            retain_mechanisms(normalized_assessments, original_steps)
            _convert_step_evidence_boxes(normalized_assessments, manifest or {})
            detail["step_assessments"] = normalized_assessments
        elif step_assessments_error:
            if detail_failures is not None:
                detail_failures[qid] = step_failure_code(step_assessments_error, original_steps)
            return None, "score_contract_error:step_assessments", None
    policy = part_policy(spec.rubric, qid) if spec else None
    presentation_deduction = 0
    format_issue = None
    if (
        spec is not None
        and rubric_question_meta(spec.rubric, qid)[0] in {"proof", "calculation", "comprehensive"}
        and not (blank_or_no_work or smudge_conflict or prompt_injection_seen)
    ):
        score, format_issue = apply_system_solution_format(
            detail, rubric=spec.rubric, question_id=qid,
            answer_forms=answer_forms_for_question(spec.answer_key, qid),
            assessments=normalized_assessments, observed_answer=observed_answer, score=score,
        )
        if (format_issue == "missing_braces" and policy and not policy["require_calculation"]
                and policy["kind"] != "system"):
            # 非专门解方程组且免写求解过程时，允许直接写“解得”和各变量的值。
            format_issue = None
        if format_issue == "ordered_pair":
            error_category = error_category or "表达不规范"
            error_summary = error_summary or "方程组的解写成有序数对"
            if "有序数对" not in str(deduction_reason or ""):
                deduction_reason = "；".join(filter(None, (deduction_reason, "有序数对不算达成方程组结果点")))
            detail["final_answer_simplification"] = None
        presentation_deduction = max(
            final_simplification_deduction(detail, float(score)),
            int(format_issue == "missing_braces" and score >= 1),
        )
    uncertain_ids = uncertain_step_ids(normalized_assessments)
    full_score = _detail_full_score(spec, qid) if spec is not None else None
    integer_score = integer_business_score(score)
    if integer_score is None:
        detail["score_contract_error"] = "得分不是有效整数，需教师复核"
        try:
            score = float(score)
        except (TypeError, ValueError):
            score = 0.0
    elif full_score is not None and integer_score > full_score:
        detail["score_contract_error"] = "得分超过该题满分，需教师复核"
        score = float(integer_score)
    else:
        score = integer_score
    scoring_conflicts = [
        str(reason).strip() for reason in detail.get("scoring_conflicts", [])
        if isinstance(reason, str) and reason.strip()
    ] if isinstance(detail.get("scoring_conflicts"), list) else []
    candidate_values = {
        candidate["score"] for candidate in normalize_candidate_scores(detail.get("candidate_scores"))
        if "score" in candidate and (full_score is None or candidate["score"] <= full_score)
    }
    if spec and not (blank_or_no_work or prompt_injection_seen or smudge_conflict):
        scoring_conflicts.extend(reasoning_conflicts(spec.rubric, qid, normalized_assessments))
    if len(candidate_values) > 1:
        scoring_conflicts.append("模型给出不同候选分，需要核对作答读法或给分依据")
    if presentation_deduction and format_issue != "missing_braces" and any(
        step.get("achievement") == "none" for step in detail.get("step_assessments") or []
    ):
        # Both records concern a mathematically equivalent final result. A local
        # check cannot establish whether the step loss is independent: retain
        # the candidate step score and send the overlap to review, without a
        # second presentation penalty or another model request.
        presentation_deduction = 0
        detail["presentation_deduction_pending_review"] = True
        scoring_conflicts.append("已有步骤未达成且最终结果数学等价，化简扣分可能重复；本次不再叠扣1分，请核对")
    if presentation_deduction:
        score -= presentation_deduction
        detail["presentation_deduction"] = presentation_deduction
        if format_issue == "missing_braces":
            note = "方程组的解仅漏写大括号，按表达不规范扣1分。"
            error_category = error_category or "表达不规范"
        else:
            note = "最终答案数值等价但未完成化简，扣1分。"
            error_category = error_category or "答案未化简"
        deduction_reason = "；".join(filter(None, (str(deduction_reason or "").strip(), note)))
    if (policy and not (blank_or_no_work or smudge_conflict or prompt_injection_seen)
            and answer_only_correct_flag(detail.get("answer_only_correct")) is not True):
        if policy["kind"] == "plans" and normalized_assessments:
            scoring_conflicts.extend(plan_conflicts(spec.rubric, qid, normalized_assessments))
        amount, reasons, concerns = assess_writing(
            policy, detail, score, rubric_steps=rubric_scoring_unit_steps(spec.rubric, qid),
        )
        if amount:
            score -= amount
            detail["presentation_deduction"] = presentation_deduction + amount
            category = "专项" if policy.get("require_verification") else "书写"
            note = f"{'、'.join(reasons)}，{category}扣{amount}分"
            deduction_reason = "；".join(filter(None, (str(deduction_reason or "").strip(), note)))
            error_category = error_category or "表达不规范"
            error_summary = error_summary or "、".join(reasons)
        if concerns:
            detail["presentation_deduction_pending_review"] = True
            scoring_conflicts.extend(concerns)
    # 只接收模型明确标出的笔误。保留数学步骤和笔迹，不从正确答案反推过程。
    clerical_slip = False
    if (error_summary == "局部笔误" and spec and part_requires_process(spec.rubric, qid)
            and not (blank_or_no_work or smudge_conflict or prompt_injection_seen)
            and answer_only_correct_flag(detail.get("answer_only_correct")) is not True
            and not detail.get("presentation_deduction")):
        if (score == full_score and score >= 1 and normalized_assessments
                and all(s["achievement"] in {"full", "equivalent"} for s in normalized_assessments)
                and observed_answer and str(detail.get("deduction_reason") or "").strip()
                and not detail.get("secondary_errors") and not detail.get("missing_steps")):
            if not (needs_review or scoring_conflicts):
                score -= 1
                clerical_slip = True
                detail["presentation_deduction"] = 1
                error_category = "表达不规范"
                deduction_reason = f"{deduction_reason}；局部笔误，本问扣1分。"
        else:
            detail["presentation_deduction_pending_review"] = True
            scoring_conflicts.append("局部笔误缺少依据或与步骤判定冲突，未追加扣分，请核对")
    if scoring_conflicts:
        needs_review = True
        detail["scoring_conflicts"] = list(dict.fromkeys(scoring_conflicts))
        deduction_reason = "；".join(filter(None, [str(deduction_reason or "").strip(), *detail["scoring_conflicts"]]))
    clear_errors = full_score is not None and float(score) >= float(full_score) - 1e-6 and not prompt_injection_seen
    error_candidates = (question_tag_context or {}).get(qid, {}).get("error_type", [])
    normalized_error_item = dict(detail)
    normalized_error_item.update(
        {
            "error_category": error_category,
            "error_summary": error_summary,
            "deduction_reason": deduction_reason,
        }
    )
    error_category, error_summary, secondary_errors = _normalize_grading_errors(
        normalized_error_item,
        clear_errors=clear_errors,
        error_candidates=error_candidates,
    )
    if step_assessments_error or detail.get("score_contract_error"):
        # 步骤评分或整数分契约不满足时按待复核处理，不静默修复或重发请求。
        error_category = error_category or "需复核"
        error_summary = error_summary or detail.get("score_contract_error") or step_assessments_error
    alternative_method = _truthy(detail.get("alternative_solution_detected"))
    if uncertain_ids:
        needs_review = True
        error_category = error_category or "需复核"
        error_summary = error_summary or "uncertain_step_points"
        uncertain_note = (
            f"判定点 {'、'.join(uncertain_ids)} 无法确定是否达成，"
            "保留候选分，请教师确认"
        )
        deduction_reason = (
            f"{deduction_reason}；{uncertain_note}" if deduction_reason else uncertain_note
        )
    if alternative_method:
        alternative_note = "使用参考答案之外的方法"
        deduction_reason = (
            f"{deduction_reason}；{alternative_note}" if deduction_reason else alternative_note
        )
    detail_metadata = _subjective_detail_metadata(detail, qid, observed_answer)
    if detail.get("_single_result"):
        detail_metadata["single_result_from_score"] = True
    if clerical_slip:
        detail_metadata["clerical_slip"] = True
    if policy and isinstance(detail.get("equation_check"), dict) and "deduction" in detail["equation_check"]:
        detail_metadata["equation_check"] = detail["equation_check"]
    has_work = not (blank_or_no_work or prompt_injection_seen or _truthy(detail.get("answer_discarded_by_smudge")))
    if has_work:
        answer_box = evidence_box_on_page(detail.get("answer_evidence_box"), manifest or {})
        if answer_box is not None:
            detail_metadata["answer_evidence_box"] = answer_box
            detail_metadata["answer_evidence"] = str(detail.get("answer_evidence") or "").strip()
    detail_metadata.update(answer_location_metadata(
        detail, manifest or {}, has_work=has_work,
        has_ink_box="answer_evidence_box" in detail_metadata,
    ))
    detail_metadata["needs_human_review"] = bool(needs_review or step_assessments_error or detail.get("score_contract_error"))
    skip = None
    if detail_metadata["needs_human_review"]:
        skip = "review"
    elif not has_work or not normalized_assessments:
        skip = "missing_evidence"
    elif detail_metadata["answer_only_correct"] or detail.get("_single_result"):
        skip = "result_only"
    elif not operation_plan:
        skip = "no_plan"
    diagnostics = OperationDiagnostics(original_steps, operation_plan, qid) if collect_diagnostics else None
    if not skip:
        try:
            # A diagnosis failure must never invalidate an accepted score or trigger a retry.
            annotated = [dict(step) for step in normalized_assessments]
            # 只判结果的小问不采信模型列出的过程。但若所求结果本身就是关系式，
            # 沿用原有的本地笔迹核对，不能丢掉学生直接写出的建模证据。
            accept_ops = bool(spec and _request_step_actions(spec.rubric, qid))
            retain_operations(annotated, original_steps, operation_plan, diagnostics=diagnostics,
                              rubric=spec.rubric if spec else None, accept_ops=accept_ops)
            detail_metadata["step_assessments"] = annotated
            if not accept_ops:
                skip = "result_only"
        except (ArithmeticError, ValueError, TypeError, KeyError, AttributeError, IndexError):
            skip = "validation_error"
    if diagnostics:
        detail_metadata["_operation_diagnostics"] = diagnostics.snapshot(
            detail_metadata.get("step_assessments") or [], skip=skip)
    if not has_work or clear_errors or detail_metadata["needs_human_review"]:
        for step in detail_metadata["step_assessments"]:
            if isinstance(step, dict):
                step.pop("mechanism", None)
    return (
        QuestionGradingDetail(
            question_id=qid,
            score_awarded=score,
            deduction_reason=deduction_reason,
            knowledge_id="UNKNOWN",
            error_category=error_category,
            error_summary=error_summary,
            confidence_score=confidence,
            knowledge_ids=[],
            secondary_errors=secondary_errors,
        ),
        "",
        detail_metadata,
    )


def _subjective_detail_metadata(detail: dict[str, Any], qid: str, observed_answer: str) -> dict[str, Any]:
    metadata: dict[str, Any] = {
        "question_id": qid,
        "observed_answer": observed_answer or extract_observed_text(detail),
        "presentation_deduction": detail.get("presentation_deduction", 0),
        "final_answer_simplification": detail.get("final_answer_simplification"),
        "presentation_deduction_pending_review": bool(detail.get("presentation_deduction_pending_review")),
    }
    for key in (
        "evidence_steps",
        "missing_steps",
        "step_assessments",
        "scoring_conflicts",
    ):
        value = detail.get(key)
        if isinstance(value, list):
            metadata[key] = value
        else:
            metadata[key] = []
    metadata["candidate_scores"] = normalize_candidate_scores(
        detail.get("candidate_scores")
    )
    metadata["step_assessments_error"] = detail.get("step_assessments_error")
    metadata["score_contract_error"] = detail.get("score_contract_error")
    metadata["answer_only_correct"] = answer_only_correct_flag(
        detail.get("answer_only_correct")
    )
    metadata["alternative_solution_detected"] = bool(_truthy(detail.get("alternative_solution_detected")))
    metadata["alternative_solution_summary"] = detail.get("alternative_solution_summary")
    metadata["answer_is_blank_or_no_valid_work"] = bool(_truthy(detail.get("answer_is_blank_or_no_valid_work")))
    metadata["answer_discarded_by_smudge"] = bool(_truthy(detail.get("answer_discarded_by_smudge")))
    metadata["smudged_or_crossed_out"] = bool(_truthy(detail.get("smudged_or_crossed_out")))
    metadata["needs_human_review"] = bool(_truthy(detail.get("needs_human_review")))
    if _truthy(detail.get("prompt_injection_detected")):
        metadata["prompt_injection_detected"] = True
    return metadata


def _build_result(
    student_name: str,
    rubric: dict[str, Any],
    total_score: float,
    details: list[QuestionGradingDetail],
    metadata: list[dict[str, Any]],
    paper_key: str,
    fallback_items: list[dict[str, Any]] | None = None,
    result_mode: str = "ai",
) -> GradingResult:
    metadata_by_qid = {
        str(item.get("question_id")): item
        for item in metadata
        if isinstance(item, dict) and item.get("question_id") is not None
    }
    ordered_details = sorted(details, key=lambda detail: _question_sort_key(detail.question_id))
    grading_completeness = audit_grading_details(rubric, ordered_details)
    raw_json: dict[str, Any] = {
        "mode": result_mode,
        "paper_key": paper_key,
        "detail_metadata": metadata_by_qid,
        "grading_completeness": grading_completeness,
    }
    if fallback_items:
        raw_json["hybrid_batch_fallback"] = {
            "mode": "partial_failure",
            "items": list(fallback_items),
        }
    return GradingResult(
        student_name=student_name,
        total_score=total_score,
        student_score=sum(detail.score_awarded for detail in ordered_details),
        needs_human_review=details_require_review(ordered_details, raw_json),
        grading_details=ordered_details,
        raw_json=raw_json,
    )


def _bbox_from_regions(region_list: list[dict[str, Any]]) -> dict[str, Any]:
    """Merge multiple regions into a single bounding box on the same page."""
    page = _region_page(region_list[0])
    left = min(_int_region_value(r, "x") for r in region_list)
    top = min(_int_region_value(r, "y") for r in region_list)
    right = max(_int_region_value(r, "x") + _int_region_value(r, "w") for r in region_list)
    bottom = max(_int_region_value(r, "y") + _int_region_value(r, "h") for r in region_list)
    merged = dict(region_list[0])
    merged.update({"page": page, "x": left, "y": top, "w": right - left, "h": bottom - top})
    return merged


def _extract_sub_number(qid: str) -> int:
    """Extract the index from labels such as ``Q10(P1)`` or legacy ``Q10(1)``."""
    m = re.search(r'\([Pp]?(\d+)\)', qid)
    return int(m.group(1)) if m else 999


def _major_sub_regions(spec: MajorQuestionSpec, regions: list[dict[str, Any]]) -> list[tuple[str, dict[str, Any]]]:
    """
    Return list of (part_id, region_bbox) pairs – one entry per detail_question_id.

    Matching strategy (in order of priority):
    1. Exact match: region's mapped_question_id == part_id directly.
    2. Positional prefix match: regions named 'Q10(P1)', 'Q10(P2)' are sorted by
       their sub-number and matched positionally to canonical part IDs.
    3. Fallback: a single merged bounding box is used for all parts.
    """
    detail_ids = spec.detail_question_ids or [spec.question_id]
    page_candidates = [r for r in regions if _region_page(r) in {"front", "back"}]

    # --- Strategy 1: exact match per part_id ---
    exact: list[tuple[str, dict[str, Any]]] = []
    for did in detail_ids:
        normalized_detail_id = normalize_sub_question_id(did)
        matched = [
            region
            for region in page_candidates
            if normalize_sub_question_id(_region_question_id(region))
            == normalized_detail_id
        ]
        if matched:
            exact.append((did, _bbox_from_regions(matched)))
    if len(exact) == len(detail_ids):
        return exact

    # --- Strategy 2: prefix + positional match (e.g. Q10(P1)->10-1) ---
    parent = spec.question_id
    prefix_regions = sorted(
        [r for r in page_candidates if _region_question_id(r).startswith(parent)],
        key=lambda r: _extract_sub_number(_region_question_id(r)),
    )
    if prefix_regions:
        result: list[tuple[str, dict[str, Any]]] = []
        for i, did in enumerate(detail_ids):
            region = prefix_regions[i] if i < len(prefix_regions) else prefix_regions[-1]
            result.append((did, dict(region)))
        return result

    # --- Strategy 3: single merged bbox for all parts ---
    all_matching = [
        r for r in page_candidates
        if _region_question_id(r) in set(detail_ids) or _region_question_id(r).startswith(parent)
    ]
    if not all_matching:
        raise ValueError(f"No regions found for major question {spec.question_id}")
    # Normalise page
    page_counts: dict[str, int] = {}
    for r in all_matching:
        p = _region_page(r)
        page_counts[p] = page_counts.get(p, 0) + 1
    best_page = max(page_counts, key=page_counts.get)
    best = [r for r in all_matching if _region_page(r) == best_page]
    merged = _bbox_from_regions(best)
    return [(did, dict(merged)) for did in detail_ids]


def _source_image_path(group: ExamPaperGroup, page: str) -> Path:
    if page == "back":
        return Path(group.enhanced_back_image or group.back_image)
    return Path(group.enhanced_front_image or group.front_image)


def _detail_full_score(spec: MajorQuestionSpec, question_id: str) -> float | None:
    normalized_id = normalize_sub_question_id(question_id)
    if normalize_sub_question_id(spec.question_id) == normalized_id:
        return spec.max_score
    for part_id, maximum in rubric_scoring_items(spec.rubric):
        if normalize_sub_question_id(part_id) == normalized_id:
            return maximum
    return None


def _failed_manifest_item(item: dict[str, Any], reason: str, question_id: str) -> dict[str, Any]:
    result = {
        "paper_key": item.get("paper_key"),
        "student_id": item.get("student_id"),
        "question_id": question_id,
        "reason": reason,
    }
    if "target_detail_question_ids" in item:
        result["target_detail_question_ids"] = list(
            item.get("target_detail_question_ids") or []
        )
    return result


def _region_question_id(region: dict[str, Any]) -> str:
    raw_question_id = (
        region.get("mapped_question_id")
        or region.get("detected_question_id")
    )
    coordinates = question_id_coordinates(raw_question_id)
    if coordinates is None:
        return str(raw_question_id or "").strip()
    parent_id = f"Q{coordinates[0]}"
    if coordinates[1] is None:
        return canonical_parent_id(parent_id) or parent_id
    return f"{parent_id}(P{coordinates[1]})"


def _region_page(region: dict[str, Any]) -> str:
    return "back" if str(region.get("page") or "front").strip().lower() == "back" else "front"


def _int_region_value(region: dict[str, Any], key: str, default: int = 0) -> int:
    try:
        return int(round(float(region.get(key, default) or default)))
    except (TypeError, ValueError):
        return default


def _safe_path_part(value: Any) -> str:
    text = re.sub(r"[^A-Za-z0-9_.-]+", "_", str(value).strip())
    return text.strip("._") or "unknown"


def _stable_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _float_value(value: Any, default: float | None = 0.0) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _truthy(value: Any) -> bool:
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "y", "是"}
    return bool(value)


def _question_sort_key(question_id: Any) -> tuple[int, int | str, str]:
    text = str(question_id)
    match = re.search(r"\d+", text)
    if match:
        return (0, int(match.group()), text)
    return (1, text, text)


def summarize_usage_records(records: list[dict[str, Any]]) -> dict[str, int]:
    fields = [
        "prompt_tokens",
        "completion_tokens",
        "reasoning_tokens",
        "total_tokens",
        "cached_tokens",
        "latency_ms",
        "image_count",
    ]
    
    def _int_value(value: Any) -> int:
        try:
            return int(value or 0)
        except (TypeError, ValueError):
            return 0
            
    summary = {field: sum(_int_value(item.get(field)) for item in records) for field in fields}
    summary["request_count"] = len(records)
    summary["effective_uncached_tokens"] = summary["total_tokens"] - summary["cached_tokens"]
    return summary


def _convert_step_evidence_boxes(
    steps: list[dict[str, Any]] | None,
    manifest: dict[str, Any],
) -> None:
    for step in steps or []:
        box = evidence_box_on_page(step.pop("evidence_box", None), manifest)
        if box is not None:
            step["evidence_box"] = box
