from __future__ import annotations

import base64
import io
import json
import math
import re
import time
import unicodedata
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextlib import ExitStack
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw

from backend.answer_regions.answer_region_geometry import scaled_region_bbox
from backend.media.image_preprocessor import open_grading_page
from backend.scan_grading.scoring_prompt_rules import (
    objective_response_format,
    CHOICE_GRADING_RULES, FILL_GRADING_RULES, FILL_UNDERLINE_READING_RULES, OBJECTIVE_GRADING_RULES,
)
from backend.scan_grading.answer_key_utils import answer_forms_map, rubric_for_prompt
from backend.scan_grading.equivalence_engine import filter_fixed_answer_steps
from backend.scan_grading.solution_answer_guard import answer_location_metadata, evidence_box_on_page, grading_request_failure
from backend.scan_grading.answer_normalizer import (
    SCORE_BAIT_REVIEW_REASON,
    grading_item_bait_status,
    normalize_answer_text,
)
from backend.domain_models import ExamPaperGroup, QuestionGradingDetail
from backend.grading_workflow import OBJECTIVE_GRADING_TYPES, grading_region_question_id
from backend.llm import LLMProtocolAdapter, LLMRequestKind
from backend.llm.errors import LLMRequestDeferred
from backend.llm.request_pacer import RequestPacer
from backend.llm.usage import usage_fields

OBJECTIVE_BATCH_TYPES = OBJECTIVE_GRADING_TYPES
OBJECTIVE_AUTO_SCORE_MIN_CONFIDENCE = 0.7
_CHOICE_LABELS = frozenset("ABCDEF")
_CHOICE_NON_SELECTIONS = {"", "BLANK", "MULTIPLE", "UNCLEAR"}
_PRINTED_OPTION_MARKER = re.compile(
    r"(?:^|[\s,;，；:。！？]|(?<=[\u3400-\u9fff]))"
    r"(?:([A-F])\s*[.、:)]|\(([A-F])\)(?!\s*[/=]))(?=\s*\S)"
)
OBJECTIVE_REVIEW_RISK_PATTERNS = (
    "smudge",
    "smudged",
    "crossed",
    "crossed-out",
    "deleted",
    "deletion",
    "discard",
    "discarded",
    "multiple",
    "unclear",
    "illegible",
    "edge",
    "clipping",
    "clipped",
    "blackened",
    "blacked out",
    "涂抹",
    "作废",
    "划掉",
    "删除",
    "多答案",
    "多选",
    "不清晰",
    "看不清",
    "裁切",
)
OBJECTIVE_CLEAR_REPLACEMENT_PATTERNS = (
    "clear final",
    "clear replacement",
    "final answer",
    "new answer",
    "written beside",
    "written outside",
    "outside the bracket",
    "replacement answer",
    "清晰",
    "新答案",
    "最终答案",
    "旁边",
    "写在外面",
)
OBJECTIVE_UNCERTAIN_RISK_PATTERNS = (
    "unclear",
    "illegible",
    "multiple",
    "competing",
    "ambiguous",
    "edge",
    "clipping",
    "cannot",
    "unrecognizable",
    "不清晰",
    "看不清",
    "多答案",
    "多选",
    "裁切",
    "无法",
    "疑似",
)


def build_focus_image(
    image: Image.Image, boxes: Sequence[Mapping[str, Any]],
) -> tuple[bytes, dict[str, int]] | None:
    """Add one detail view while keeping the continuous image as context."""
    if not boxes:
        return None
    padding = max(12, int(min(image.size) * 0.025))
    left = max(0, min(int(box["x"]) for box in boxes) - padding)
    top = max(0, min(int(box["y"]) for box in boxes) - padding)
    right = min(image.width, max(int(box["x"]) + int(box["w"]) for box in boxes) + padding)
    bottom = min(image.height, max(int(box["y"]) + int(box["h"]) for box in boxes) + padding)
    if right <= left or bottom <= top or (left, top, right, bottom) == (0, 0, *image.size):
        return None
    with image.crop((left, top, right, bottom)) as crop:
        scale = min(2.0, 1800 / crop.width)
        with crop.resize((int(crop.width * scale), max(1, int(crop.height * scale))), Image.Resampling.LANCZOS) as zoom:
            buffer = io.BytesIO()
            zoom.save(buffer, format="JPEG", quality=90)
            return buffer.getvalue(), {"x": left, "y": top, "w": right - left, "h": bottom - top}


@dataclass(frozen=True)
class ObjectivePaperEntry:
    paper_key: str
    student_id: int | None
    student_name: str
    group: ExamPaperGroup


@dataclass(frozen=True)
class ObjectiveQuestionSpec:
    question_id: str
    question_type: str
    standard_answer: Any
    max_score: float
    rubric: dict[str, Any]


@dataclass(frozen=True)
class ObjectiveBatchRunResult:
    paper_entries: list[ObjectivePaperEntry]
    details_by_paper_key: dict[str, list[QuestionGradingDetail]]
    review_items: list[dict[str, Any]]
    usage_records: list[dict[str, Any]]
    metadata_by_paper_key: dict[str, list[dict[str, Any]]]
    deferred_questions: dict[str, list[str]]


def run_until_paused(tasks, execute, worker_count: int, should_pause: Callable[[], bool] | None = None):
    """Collect returned results and the work stopped before sending."""
    pending = iter(tasks)
    results = []
    deferred = []

    def collect(task, result):
        try:
            results.append(result())
        except LLMRequestDeferred:
            deferred.append(task)

    if worker_count == 1:
        for task in pending:
            if should_pause is not None and should_pause():
                deferred.extend((task, *pending))
                break
            collect(task, lambda: execute(task))
        return results, deferred
    with ThreadPoolExecutor(max_workers=worker_count) as executor:
        inflight = {}
        for task in pending:
            if should_pause is not None and should_pause():
                deferred.extend((task, *pending))
                break
            inflight[executor.submit(execute, task)] = task
            if len(inflight) == worker_count:
                done, _ = wait(inflight, return_when=FIRST_COMPLETED)
                for future in done:
                    collect(inflight.pop(future), future.result)
        for future, task in inflight.items():
            collect(task, future.result)
    return results, deferred


def wait_to_send_grading_request(rate_limiter, should_pause: Callable[[], bool] | None) -> None:
    if isinstance(rate_limiter, RequestPacer):
        rate_limiter.acquire(should_stop=should_pause)
    elif rate_limiter is not None:
        rate_limiter.acquire()
    if should_pause is not None and should_pause():
        raise LLMRequestDeferred()


def run_objective_batch_recognition(
    *,
    session_id: int | str,
    paper_groups: list[ExamPaperGroup],
    answer_regions: list[dict[str, Any]],
    rubric: dict[str, Any],
    answer_key: dict[str, Any],
    recognition_client: Any | None = None,
    recognition_model: str | None = None,
    fallback_recognition_client: Any | None = None,
    fallback_model: str | None = None,
    batch_size: int = 15,
    min_confidence: float = OBJECTIVE_AUTO_SCORE_MIN_CONFIDENCE,
    progress_callback: Any | None = None,
    batch_workers: int = 1,
    rate_limiter: Any | None = None,
    skipped_questions_by_student: dict[int, set[str]] | None = None,
    target_questions_by_student: Mapping[Any, Sequence[str] | set[str]] | None = None,
    should_pause: Callable[[], bool] | None = None,
    comparison_observer: Callable | None = None,
) -> ObjectiveBatchRunResult:
    entries = build_objective_paper_entries(paper_groups)
    specs = build_objective_question_specs(str(session_id), rubric, answer_key)
    spec_by_qid = {spec.question_id: spec for spec in specs}
    details_by_key: dict[str, list[QuestionGradingDetail]] = {entry.paper_key: [] for entry in entries}
    metadata_by_key: dict[str, list[dict[str, Any]]] = {entry.paper_key: [] for entry in entries}
    review_items: list[dict[str, Any]] = []
    usage_records: list[dict[str, Any]] = []
    client = recognition_client or ObjectiveBatchRecognitionClient()
    builder = ObjectivePaperAtlasBuilder()

    # Compatibility-only arguments.  Objective recognition is now one logical
    # request per paper; automatic fallback/retry batching is intentionally
    # disabled so a failed request is sent to teacher review instead.
    _ = (fallback_recognition_client, fallback_model, batch_size)

    paper_tasks: list[tuple[int, ObjectivePaperEntry, list[ObjectiveQuestionSpec]]] = []
    for request_index, entry in enumerate(entries, start=1):
        target_specs = _objective_target_specs_for_entry(
            entry,
            specs,
            skipped_questions_by_student=skipped_questions_by_student,
            target_questions_by_student=target_questions_by_student,
        )
        if target_specs:
            paper_tasks.append((entry.group.request_position or request_index, entry, target_specs))

    if progress_callback is not None:
        progress_callback({"stage": "objective_paper_summary", "total_papers": len(paper_tasks)})

    def _run_paper(
        task: tuple[int, ObjectivePaperEntry, list[ObjectiveQuestionSpec]],
    ) -> dict[str, Any]:
        request_index, entry, target_specs = task
        target_qids = [spec.question_id for spec in target_specs]
        try:
            atlas = builder.build(
                session_id=session_id,
                entry=entry,
                specs=specs,
                answer_regions=answer_regions,
                target_question_ids=target_qids,
                request_index=request_index,
            )
        except Exception as exc:
            reason = str(exc) or "objective_paper_region_failed"
            return {
                "usage": None,
                "accepted": [],
                "review": [_review_item(entry, spec, reason, 0.0) for spec in target_specs],
            }

        available_target_qids = {
            str(qid)
            for qid in atlas["manifest"].get("target_question_ids", [])
            if str(qid)
        }
        request_specs = [
            spec
            for spec in target_specs
            if spec.question_id in available_target_qids
        ]
        missing_specs = [
            spec
            for spec in target_specs
            if spec.question_id not in available_target_qids
        ]
        pending_review = [
            _review_item(entry, spec, "objective_region_not_found", 0.0)
            for spec in missing_specs
        ]
        if not request_specs:
            return {
                "usage": None,
                "accepted": [],
                "review": pending_review,
            }

        prompt = build_objective_paper_prompt(request_specs, atlas["manifest"])
        usage: dict[str, Any] = {}
        def _usage_callback(completion: Any, kwargs: dict[str, Any] | None = None) -> None:
            usage.update(usage_fields(completion))
            usage["model"] = (kwargs or {}).get("model")
            usage["image_count"] = 1 + len(atlas.get("focus_images", []))
            usage["paper_key"] = entry.paper_key
            usage["student_id"] = entry.student_id
            usage["question_ids"] = [spec.question_id for spec in request_specs]
            usage["request_index"] = request_index
            usage["chain_type"] = "objective_paper_recognition"
            usage["effective_uncached_tokens"] = (usage.get("total_tokens") or 0) - (usage.get("cached_tokens") or 0)

            if comparison_observer:
                comparison_observer(completion, kwargs, started, usage["question_ids"], images, "objective")

        image_bytes = atlas["atlas_bytes"]
        images = [*atlas.get("focus_images", []), image_bytes]
        try:
            wait_to_send_grading_request(rate_limiter, should_pause)
            started = time.monotonic()
            response = _json_from_images_once(
                client,
                prompt,
                images,
                response_format=objective_response_format({spec.question_type for spec in request_specs}),
                model=recognition_model,
                usage_callback=_usage_callback,
                should_stop=should_pause,
            )
        except LLMRequestDeferred:
            raise
        except Exception as exc:
            reason = grading_request_failure(exc, "objective_paper_model_failed")
            return {
                "usage": None,
                "accepted": [],
                "review": pending_review
                + [_review_item(entry, spec, reason, 0.0) for spec in request_specs],
            }

        accepted, model_review = validate_objective_paper_response(
            response=response,
            manifest=atlas["manifest"],
            specs=request_specs,
            min_confidence=min_confidence,
        )
        return {
            "usage": usage,
            "accepted": accepted,
            "review": pending_review + model_review,
        }

    def _run_paper_with_progress(
        task: tuple[int, ObjectivePaperEntry, list[ObjectiveQuestionSpec]],
    ) -> dict[str, Any]:
        result = _run_paper(task)
        if progress_callback is not None:
            progress_callback({"stage": "objective_paper_processed"})
        return result

    worker_count = max(1, min(int(batch_workers or 1), len(paper_tasks) or 1))
    paper_results, deferred = run_until_paused(
        paper_tasks, _run_paper_with_progress, worker_count, should_pause,
    )

    for paper_result in paper_results:
        usage = paper_result.get("usage")
        if usage:
            usage_records.append(usage)
        for item in paper_result.get("accepted", []):
            paper_key = str(item["paper_key"])
            details_by_key[paper_key].append(item["detail"])
            metadata_by_key[paper_key].append(item["metadata"])
            if item["metadata"].get("need_review"):
                review_items.append({
                    "paper_key": paper_key,
                    "question_id": item["detail"].question_id,
                    "reason": item["metadata"].get("review_reason") or "needs_review",
                    "has_model_score": True,
                })
        for raw_item in paper_result.get("review", []):
            item = dict(raw_item)
            spec = spec_by_qid.get(str(item.get("question_id") or ""))
            if spec is None:
                continue
            paper_key = str(item.get("paper_key") or "")
            if paper_key not in details_by_key:
                continue
            item["has_model_score"] = False
            review_items.append(item)
            _, metadata = _review_detail(
                spec,
                str(item.get("reason") or "objective_needs_review"),
                _confidence_0_to_100(item.get("confidence", 0)),
                recognized_answer=item.get("recognized_answer"),
                normalized_answer=item.get("normalized_answer"),
                source="objective_paper_recognition",
            )
            # A missing/invalid model result is ungraded, never an invented zero.
            metadata.update({"score_source": "ai", "score_status": "ungraded"})
            metadata_by_key[paper_key].append(metadata)

    return ObjectiveBatchRunResult(
        paper_entries=entries,
        details_by_paper_key=details_by_key,
        review_items=review_items,
        usage_records=usage_records,
        metadata_by_paper_key=metadata_by_key,
        deferred_questions={
            entry.paper_key: [spec.question_id for spec in target_specs]
            for _, entry, target_specs in deferred
        },
    )


def _objective_target_specs_for_entry(
    entry: ObjectivePaperEntry,
    specs: list[ObjectiveQuestionSpec],
    *,
    skipped_questions_by_student: Mapping[Any, Sequence[str] | set[str]] | None,
    target_questions_by_student: Mapping[Any, Sequence[str] | set[str]] | None,
) -> list[ObjectiveQuestionSpec]:
    target_found, explicit_targets = _question_selection_for_entry(
        target_questions_by_student,
        entry.paper_key,
        entry.student_id,
    )
    _, skipped = _question_selection_for_entry(
        skipped_questions_by_student,
        entry.paper_key,
        entry.student_id,
    )
    return [
        spec
        for spec in specs
        if (not target_found or spec.question_id in explicit_targets)
        and spec.question_id not in skipped
    ]


def _question_selection_for_entry(
    mapping: Mapping[Any, Sequence[str] | set[str]] | None,
    paper_key: str,
    student_id: int | None,
) -> tuple[bool, set[str]]:
    if mapping is None:
        return False, set()
    candidate_keys: list[Any] = [paper_key]
    if student_id is not None:
        candidate_keys.extend([student_id, str(student_id)])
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


def build_objective_paper_entries(paper_groups: list[ExamPaperGroup]) -> list[ObjectivePaperEntry]:
    entries: list[ObjectivePaperEntry] = []
    for index, group in enumerate(paper_groups, start=1):
        student_part = group.student_id if group.student_id is not None else "unknown"
        source_part = _safe_path_part(group.source_label or group.front_image.name)
        entries.append(
            ObjectivePaperEntry(
                paper_key=f"paper_{group.request_position or index:03d}_student_{student_part}_{source_part}",
                student_id=group.student_id,
                student_name=group.student_name,
                group=group,
            )
        )
    return entries


def build_objective_question_specs(
    session_id: int | str, rubric: dict[str, Any], answer_key: dict[str, Any], *, allow_legacy_sources: bool = True,
) -> list[ObjectiveQuestionSpec]:
    answer_map = answer_forms_map(answer_key)
    answer_nodes = {
        str(node.get("question_id") or "").strip(): node
        for node in (answer_key.get("questions", []) if isinstance(answer_key, dict) else [])
        if isinstance(node, dict)
    }
    # 标准答案来源读取失败必须终止识别：按空答案继续会把客观题判成缺答。
    from backend.scan_grading.objective_answer_loader import (
        get_standard_answer_for_question,
        load_objective_answer_sources,
    )

    answer_sources = load_objective_answer_sources(session_id) if allow_legacy_sources else None

    specs: list[ObjectiveQuestionSpec] = []
    for question in rubric.get("questions", []) if isinstance(rubric, dict) else []:
        if not isinstance(question, dict):
            continue
        qtype = str(question.get("question_type") or "").strip()
        qid = str(question.get("question_id") or "").strip()
        if not qid or qtype not in OBJECTIVE_BATCH_TYPES:
            continue
        resolved_forms = answer_map.get(qid) or []
        if resolved_forms:
            standard_answer: Any = resolved_forms
        else:
            standard_answer = (
                question.get("standard_answer")
                or question.get("correct_answer")
                or question.get("answer")
                or question.get("answers")
                or question.get("reference_answer")
            )
        if not standard_answer and answer_sources is not None:
            standard_answer = get_standard_answer_for_question(answer_sources, qid)[0]
        grading_rubric = dict(question)
        parts = question.get("parts")
        if qtype == "fill_blank" and isinstance(parts, list):
            answer_node = answer_nodes.get(qid, {})
            manual = answer_node.get("_manual_accepted_forms") or any(
                isinstance(answer_part, dict) and answer_part.get("_manual_accepted_forms")
                for answer_part in answer_node.get("parts") or []
            )
            if not manual:
                reference = str(answer_node.get("canonical_answer") or "") if len(parts) == 1 else ""
                grading_rubric["parts"] = [
                    {**part, "steps": filter_fixed_answer_steps(part["steps"], reference)}
                    if (isinstance(part, dict)
                        and part.get("response_mode") in {"exact_objective", "short_answer_points"}
                        and isinstance(part.get("steps"), list))
                    else part
                    for part in parts
                ]
        specs.append(
            ObjectiveQuestionSpec(
                question_id=qid,
                question_type=qtype,
                standard_answer=standard_answer,
                max_score=_float_value(question.get("max_score") or question.get("score"), 0.0) or 0.0,
                rubric=grading_rubric,
            )
        )
    return specs


def _is_range_fill_blank(spec: ObjectiveQuestionSpec) -> bool:
    if spec.question_type != "fill_blank":
        return False
    stem = "\n".join(str(spec.rubric.get(key) or "") for key in ("question_text", "stem", "stem_summary"))
    if re.search(r"取值范围|取值区间|定义域|值域|解集", stem):
        return True
    answers = spec.standard_answer if isinstance(spec.standard_answer, list) else [spec.standard_answer]
    for answer in answers:
        text = (normalize_answer_text(str(answer or "")) or "").strip("$")
        text = text.replace(r"\left", "").replace(r"\right", "")
        if re.search(r".+(?:[<>≤≥≠⩽⩾]|\\(?:[gl]e(?:q(?:slant)?)?|[gl]t|neq?)).+|(?:∈|\\in)[\[(]", text):
            return True
        if re.fullmatch(r"[\[(][^,]+,[^,]+[)\]]", text) and (
            text.startswith("[") or text.endswith("]") or "∞" in text or r"\infty" in text
        ):
            return True
    return False


def _read_focus_page(path: Path | None, stack: ExitStack) -> Image.Image | None:
    if path is None:
        return None
    try:
        with Image.open(path) as page:
            return stack.enter_context(page.convert("RGB"))
    except (OSError, ValueError, Image.DecompressionBombError):
        return None


def _range_fill_image(
    page: Image.Image, template: Image.Image | None, regions: Sequence[dict[str, Any]], max_edge: int,
) -> tuple[bytes, dict[str, int]]:
    boxes = [scaled_region_bbox(region, *page.size) for region in regions]
    left = min(box[0] for box in boxes)
    top = min(box[1] for box in boxes)
    right = max(box[2] for box in boxes)
    bottom = max(box[3] for box in boxes)
    pad = max(18, round(min(page.size) * 0.04))
    horizontal_pad = max(pad, min(right - left, 2 * pad))
    bounds = (max(0, left - horizontal_pad), max(0, top - pad),
              min(page.width, right + horizontal_pad), min(page.height, bottom + pad))
    with ExitStack() as stack:
        student = stack.enter_context(page.crop(bounds))
        detail = student
        if template is not None:
            x1, y1, x2, y2 = bounds
            template_bounds = (round(x1 * template.width / page.width), round(y1 * template.height / page.height),
                               round(x2 * template.width / page.width), round(y2 * template.height / page.height))
            blank = stack.enter_context(template.crop(template_bounds))
            blank = stack.enter_context(blank.resize(student.size, Image.Resampling.LANCZOS))
            gap = 12
            detail = stack.enter_context(Image.new("RGB", (student.width, 2 * student.height + gap), (232, 236, 241)))
            detail.paste(student, (0, 0))
            detail.paste(blank, (0, student.height + gap))
        scale = min(3.0, max_edge / max(detail.size))
        zoom = stack.enter_context(detail.resize((max(1, round(detail.width * scale)),
                                                  max(1, round(detail.height * scale))), Image.Resampling.LANCZOS))
        buffer = io.BytesIO()
        zoom.save(buffer, format="PNG")
    return buffer.getvalue(), {"x": bounds[0], "y": bounds[1], "w": bounds[2] - bounds[0], "h": bounds[3] - bounds[1]}


class ObjectivePaperAtlasBuilder:
    """Build one continuous objective-answer image for one student's paper."""

    def __init__(
        self,
        *,
        padding_ratio: float = 0.025,
        minimum_padding: int = 24,
        page_gap: int = 18,
        max_width: int = 1800,
        jpeg_quality: int = 90,
    ) -> None:
        self.padding_ratio = max(0.0, float(padding_ratio))
        self.minimum_padding = max(0, int(minimum_padding))
        self.page_gap = max(0, int(page_gap))
        self.max_width = max(640, int(max_width))
        self.jpeg_quality = max(60, min(95, int(jpeg_quality)))

    def build(
        self,
        *,
        session_id: int | str,
        entry: ObjectivePaperEntry,
        specs: list[ObjectiveQuestionSpec],
        answer_regions: list[dict[str, Any]],
        target_question_ids: Sequence[str],
        request_index: int,
    ) -> dict[str, Any]:
        spec_by_qid = {spec.question_id: spec for spec in specs}
        range_targets = {qid for qid in target_question_ids if qid in spec_by_qid and _is_range_fill_blank(spec_by_qid[qid])}
        regions_by_page: dict[str, list[dict[str, Any]]] = {"front": [], "back": []}
        for region in answer_regions:
            qid = grading_region_question_id(region)
            if qid not in spec_by_qid:
                continue
            page = "back" if str(region.get("page") or "front").strip().lower() == "back" else "front"
            regions_by_page[page].append(region)

        page_crops: list[Image.Image] = []
        page_records: list[dict[str, Any]] = []
        focus_images: list[bytes] = []
        focus_regions: list[dict[str, Any]] = []
        try:
            for page in ("front", "back"):
                page_regions = regions_by_page[page]
                if not page_regions:
                    continue
                original_value = entry.group.back_image if page == "back" else entry.group.front_image
                enhanced_value = entry.group.enhanced_back_image if page == "back" else entry.group.enhanced_front_image
                source_value = enhanced_value or original_value
                if not source_value:
                    continue
                source_path = Path(source_value)
                if not source_path.exists():
                    continue
                with open_grading_page(source_path) as source_image:
                    rgb = source_image.convert("RGB")
                    try:
                        width, height = rgb.size
                        scaled_regions: list[tuple[str, tuple[int, int, int, int]]] = []
                        for region in page_regions:
                            qid = grading_region_question_id(region)
                            left, top, right, bottom = scaled_region_bbox(region, width, height)
                            if right <= left or bottom <= top:
                                continue
                            scaled_regions.append((qid, (left, top, right, bottom)))
                        if not scaled_regions:
                            continue

                        range_regions: dict[str, list[dict[str, Any]]] = {}
                        for region in page_regions:
                            qid = grading_region_question_id(region)
                            if qid in range_targets:
                                range_regions.setdefault(qid, []).append(region)
                        if range_regions:
                            original_path = Path(original_value) if original_value else source_path
                            template_path = next((Path(region["blank_template_path"]) for region in page_regions
                                                  if region.get("blank_template_path")), None)
                            with ExitStack() as stack:
                                original = _read_focus_page(original_path, stack) if original_path != source_path else rgb
                                original = original or rgb
                                template = (_read_focus_page(template_path, stack)
                                            if template_path and template_path.resolve() != original_path.resolve() else None)
                                if template is not None and abs(template.width * original.height /
                                                                (template.height * original.width) - 1) > 0.02:
                                    template = None
                                for qid, regions in range_regions.items():
                                    detail, bounds = _range_fill_image(original, template, regions, self.max_width)
                                    focus_images.append(detail)
                                    focus_regions.append({"page": page, "source_bbox": bounds, "question_ids": [qid],
                                                          "kind": "range_fill_blank", "blank_template": template is not None})

                        padding_y = max(self.minimum_padding, int(round(height * self.padding_ratio)))
                        # The objective evidence is one continuous strip of the
                        # original paper, not a tight union of answer boxes.
                        # Preserve the full page width so printing drift and
                        # surrounding question context remain visible.
                        crop_left = 0
                        crop_top = max(0, min(bbox[1] for _, bbox in scaled_regions) - padding_y)
                        crop_right = width
                        crop_bottom = min(height, max(bbox[3] for _, bbox in scaled_regions) + padding_y)
                        if crop_right <= crop_left or crop_bottom <= crop_top:
                            continue

                        crop = rgb.crop((crop_left, crop_top, crop_right, crop_bottom))
                        question_regions = [
                            {
                                "question_id": qid,
                                "question_type": spec_by_qid[qid].question_type,
                                "bbox": {
                                    "x": left - crop_left,
                                    "y": top - crop_top,
                                    "w": right - left,
                                    "h": bottom - top,
                                },
                            }
                            for qid, (left, top, right, bottom) in scaled_regions
                        ]
                        page_crops.append(crop)
                        page_records.append(
                            {
                                "page": page,
                                "source_size": {"w": rgb.width, "h": rgb.height},
                                "source_bbox": {
                                    "x": crop_left,
                                    "y": crop_top,
                                    "w": crop_right - crop_left,
                                    "h": crop_bottom - crop_top,
                                },
                                "question_regions": question_regions,
                            }
                        )
                    finally:
                        rgb.close()

            if not page_crops:
                raise ValueError("objective_region_not_found")

            composite_width = max(image.width for image in page_crops)
            composite_height = sum(image.height for image in page_crops)
            composite_height += self.page_gap * max(0, len(page_crops) - 1)
            composite = Image.new("RGB", (composite_width, composite_height), "white")
            try:
                y_offset = 0
                for page_index, (image, record) in enumerate(zip(page_crops, page_records)):
                    x_offset = (composite_width - image.width) // 2
                    composite.paste(image, (x_offset, y_offset))
                    record["composite_bbox"] = {
                        "x": x_offset,
                        "y": y_offset,
                        "w": image.width,
                        "h": image.height,
                    }
                    for question_region in record["question_regions"]:
                        bbox = question_region["bbox"]
                        question_region["bbox"] = {
                            "x": int(bbox["x"]) + x_offset,
                            "y": int(bbox["y"]) + y_offset,
                            "w": int(bbox["w"]),
                            "h": int(bbox["h"]),
                        }
                    y_offset += image.height
                    if (
                        page_index < len(page_crops) - 1
                        and self.page_gap > 0
                    ):
                        separator_top = y_offset
                        ImageDraw.Draw(composite).rectangle(
                            (0, separator_top, composite_width, separator_top + self.page_gap - 1),
                            fill=(232, 236, 241),
                        )
                        y_offset += self.page_gap

                if composite.width > self.max_width:
                    scale = self.max_width / float(composite.width)
                    resized = composite.resize(
                        (
                            self.max_width,
                            max(1, int(round(composite.height * scale))),
                        ),
                        Image.Resampling.LANCZOS,
                    )
                    composite.close()
                    composite = resized
                    _scale_objective_page_records(page_records, scale)

                buffer = io.BytesIO()
                composite.save(buffer, format="JPEG", quality=self.jpeg_quality)
                atlas_bytes = buffer.getvalue()
                for record in page_records:
                    for question_type in ("choice", "fill_blank"):
                        regions = [region for region in record["question_regions"]
                                   if region["question_type"] == question_type
                                   and region["question_id"] in target_question_ids
                                   and region["question_id"] not in range_targets]
                        focus = build_focus_image(composite, [region["bbox"] for region in regions])
                        if focus is not None:
                            focus_images.append(focus[0])
                            focus_regions.append({"page": record["page"], "source_bbox": focus[1],
                                                  "question_ids": [region["question_id"] for region in regions]})
            finally:
                composite.close()
        finally:
            for image in page_crops:
                image.close()

        visible_question_ids = [
            spec.question_id
            for spec in specs
            if any(
                region.get("question_id") == spec.question_id
                for page_record in page_records
                for region in page_record.get("question_regions", [])
            )
        ]
        requested = {str(qid) for qid in target_question_ids}
        available_target_question_ids = [
            qid for qid in visible_question_ids if qid in requested
        ]
        manifest = {
            "schema_version": 2,
            "mode": "objective_paper_recognition",
            "session_id": session_id,
            "paper_key": entry.paper_key,
            "student_id": entry.student_id,
            "student_name": entry.student_name,
            "request_index": int(request_index),
            "target_question_ids": available_target_question_ids,
            "visible_question_ids": visible_question_ids,
            "missing_target_question_ids": [
                str(qid)
                for qid in target_question_ids
                if str(qid) not in available_target_question_ids
            ],
            "question_types": {
                spec.question_id: spec.question_type
                for spec in specs
                if spec.question_id in visible_question_ids
            },
            "pages": page_records,
            "focus_regions": focus_regions,
        }
        return {
            "atlas_bytes": atlas_bytes,
            "focus_images": focus_images,
            "manifest": manifest,
        }


def _scale_objective_page_records(
    page_records: list[dict[str, Any]],
    scale: float,
) -> None:
    for page_record in page_records:
        for key in ("composite_bbox",):
            bbox = page_record.get(key)
            if isinstance(bbox, dict):
                page_record[key] = _scaled_int_bbox(bbox, scale)
        for question_region in page_record.get("question_regions", []):
            bbox = question_region.get("bbox")
            if isinstance(bbox, dict):
                question_region["bbox"] = _scaled_int_bbox(bbox, scale)


def _scaled_int_bbox(bbox: Mapping[str, Any], scale: float) -> dict[str, int]:
    return {
        key: max(0, int(round(_int(bbox.get(key)) * scale)))
        for key in ("x", "y", "w", "h")
    }


class ObjectiveBatchRecognitionClient:
    def json_from_images(
        self,
        prompt: str,
        images: list[bytes],
        model: str | None = None,
        usage_callback: Any = None,
        *,
        response_format: dict,
        request_id: str | None = None,
        _record_attempt: Callable[[int], Callable[[], None] | None] | None = None,
        should_stop: Callable[[], bool] | None = None,
    ) -> dict[str, Any]:
        from backend.llm.api_profiles import get_objective_api_config
        from backend.llm.llm_client import _parse_single_request_json

        config = get_objective_api_config()
        if not config.get("enabled"):
            raise RuntimeError("objective_api_disabled")
        if not config.get("api_key") or not config.get("base_url") or not config.get("model"):
            raise RuntimeError("objective_api_not_configured")
        content: list[dict[str, Any]] = [{"type": "input_text", "text": prompt}]
        for image in images:
            content.append({"type": "input_image", "image_url": _to_data_url(image)})
        adapter = LLMProtocolAdapter(
            api_key=config["api_key"],
            base_url=config["base_url"],
            policy_profile=config.get("policy_profile"),
            reasoning_effort=config.get("reasoning_effort"),
        )
        selected_model = model or config["model"]
        kwargs: dict[str, Any] = {
            "input": [{"role": "user", "content": content}],
            "store": False,
            "temperature": config.get("temperature", 0.0),
            "text": {"format": response_format},
        }
        response = adapter.responses(
            request_kind=LLMRequestKind.RECOGNITION,
            model=selected_model,
            receive_raw=True,
            kwargs=kwargs,
            allow_retry=False,
            should_stop=should_stop,
            **({"request_id": request_id, "_record_attempt": _record_attempt} if request_id is not None else {}),
        )
        if usage_callback is not None:
            usage_callback(response, {"model": selected_model})
        return _parse_single_request_json(response, response_format=response_format)


def _json_from_images_once(
    client: Any,
    prompt: str,
    images: list[bytes],
    *,
    model: str | None,
    usage_callback: Any,
    response_format: dict,
    should_stop: Callable[[], bool] | None = None,
    request_id: str | None = None,
    _record_attempt: Callable[[int], Callable[[], None] | None] | None = None,
) -> dict[str, Any]:
    """Invoke one visual request, preferring the strict no-repair client seam."""

    from backend.llm.llm_client import LLMClient

    stop_options = (
        {"should_stop": should_stop}
        if should_stop is not None and isinstance(client, (LLMClient, ObjectiveBatchRecognitionClient))
        else {}
    )
    request_options = {"response_format": response_format}
    if request_id is not None:
        request_options.update(request_id=request_id, _record_attempt=_record_attempt)
    strict_method = getattr(client, "json_from_images_once", None)
    if callable(strict_method):
        return strict_method(
            prompt,
            images,
            model=model,
            usage_callback=usage_callback,
            **stop_options,
            **request_options,
        )
    return client.json_from_images(
        prompt,
        images,
        model=model,
        usage_callback=usage_callback,
        **stop_options,
        **request_options,
    )


def _normalize_choice_text(value: Any) -> str:
    return unicodedata.normalize("NFKC", str(value or "")).strip().upper()


def _choice_answer_labels(answer: Any) -> set[str]:
    forms = answer if isinstance(answer, list) else [answer]
    return {_normalize_choice_text(form) for form in forms}


def _choice_option_labels(node: Mapping[str, Any], *, allow_text: bool = True) -> list[str]:
    """Read printed option labels, never the reference answer or student work."""
    labels: set[str] = set()
    for key in ("option_labels", "options", "choices"):
        values = node.get(key)
        if isinstance(values, Mapping):
            values = list(values)
        if isinstance(values, list):
            for value in values:
                if isinstance(value, Mapping):
                    value = value.get("label") or value.get("option") or ""
                label = _normalize_choice_text(value).rstrip(".、:)")
                if label in _CHOICE_LABELS:
                    labels.add(label)
    if labels or not allow_text:
        return sorted(labels) if len(labels) >= 2 else []
    for key in ("question_text", "stem", "stem_summary"):
        text = unicodedata.normalize("NFKC", str(node.get(key) or ""))
        labels = {bare or parenthesized for bare, parenthesized in _PRINTED_OPTION_MARKER.findall(text)}
        if len(labels) >= 2:
            return sorted(labels)
    return []


def _objective_scoring_context(spec: ObjectiveQuestionSpec) -> dict[str, Any]:
    context = {
        "question_id": spec.question_id,
        "question_type": spec.question_type,
        "max_score": spec.max_score,
        "standard_answer": spec.standard_answer,
    }
    if spec.question_type == "choice":
        context["option_labels"] = _choice_option_labels(spec.rubric)
    rubric = {
        key: value for key, value in spec.rubric.items()
        if not str(key).endswith("_base64") and not (key in context and context[key] == value)
    }
    context["rubric"] = rubric_for_prompt(
        rubric, question_type=spec.question_type, standard_answer=spec.standard_answer,
    )
    return context


def build_objective_paper_prompt(
    specs: Sequence[ObjectiveQuestionSpec],
    manifest: dict[str, Any],
) -> str:
    question_types = {spec.question_type for spec in specs}
    schema_answers = [
        {
            "question_id": spec.question_id,
            "question_type": spec.question_type,
            "recognized_answer": (
                "A|B|C|D|E|F|blank|multiple|unclear"
                if spec.question_type == "choice"
                else ""
            ),
            "raw_answer": "",
            "normalized_answer": "" if spec.question_type == "fill_blank" else None,
            "confidence": 0.0,
            "need_review": False,
            "review_reason": "",
            "candidate_readings": [],
            **({"option_labels": []} if "choice" in question_types else {}),
            "answer_state": "clear|blank|discarded_only|uncertain",
            "has_discarded_content": False,
            "score_awarded": 0,
            "deduction_reason": "",
            "answer_evidence": "",
            "answer_evidence_box": None,
            "answer_regions": [],
            "error_category": "",
            "error_summary": "",
        }
        for spec in specs
    ]
    return "\n".join(
        [
            OBJECTIVE_GRADING_RULES,
            *([CHOICE_GRADING_RULES] if "choice" in question_types else []),
            *([FILL_GRADING_RULES, FILL_UNDERLINE_READING_RULES] if "fill_blank" in question_types else []),
            "RESPONSE_SCHEMA_JSON:",
            _stable_json(
                {
                    "paper_key": manifest.get("paper_key"),
                    "student_id": manifest.get("student_id"),
                    "answers": schema_answers,
                }
            ),
            "SCORING_CONTEXT_JSON:",
            _stable_json([_objective_scoring_context(spec) for spec in specs]),
            "BATCH_MANIFEST_JSON:",
            _stable_json(manifest),
        ]
    )


def _fixed_score_conflict(spec, answer, score):
    """仅检查单一固定选项和明确的无单位定值。保留模型分数和原始读法。"""
    forms = spec.standard_answer
    if isinstance(forms, (list, tuple)) and len(forms) == 1:
        forms = forms[0]
    if not isinstance(forms, str) or not answer:
        return False
    target = forms.strip()
    if spec.question_type == "choice":
        target = _normalize_choice_text(target)
        if not (re.fullmatch("[A-Z]", target) and re.fullmatch("[A-Z]", answer)):
            return False
        equal = answer == target
    else:
        steps = [s for part in spec.rubric.get("parts") or () for s in part.get("steps") or ()]
        if len(steps) != 1 or steps[0].get("answer_kind") != "fixed":
            return False
        target = target.replace("−", "-")
        if not all(re.fullmatch(r"[+-]?\d{1,16}(?:\.\d{1,12})?", v) for v in (answer, target)):
            return False
        equal = Decimal(answer) == Decimal(target)
    return equal != (score == spec.max_score)


def validate_objective_paper_response(
    *,
    response: dict[str, Any],
    manifest: dict[str, Any],
    specs: Sequence[ObjectiveQuestionSpec],
    min_confidence: float,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    paper_key = str(manifest.get("paper_key") or "")
    student_id = manifest.get("student_id")
    spec_by_qid = {spec.question_id: spec for spec in specs}
    target_qids = [
        str(qid)
        for qid in manifest.get("target_question_ids", [])
        if str(qid) in spec_by_qid
    ]
    manifest_item = {
        "paper_key": paper_key,
        "student_id": student_id,
    }
    response_paper_key = str(response.get("paper_key") or "").strip()
    if (response_paper_key and response_paper_key != paper_key) or (
        response.get("student_id") is not None and str(response["student_id"]) != str(student_id)
    ):
        return [], [
            _manifest_review_item(
                manifest_item,
                spec_by_qid[qid],
                "paper_key_mismatch",
                0.0,
            )
            for qid in target_qids
        ]

    answers_by_qid: dict[str, list[dict[str, Any]]] = {}
    raw_answers = response.get("answers", [])
    if isinstance(raw_answers, list):
        for item in raw_answers:
            if not isinstance(item, dict):
                continue
            qid = str(item.get("question_id") or "").strip()
            # Visible-but-manually-confirmed questions and unknown identifiers
            # are deliberately ignored and can never reach the write layer.
            if qid not in spec_by_qid or qid not in target_qids:
                continue
            answers_by_qid.setdefault(qid, []).append(item)

    accepted: list[dict[str, Any]] = []
    review: list[dict[str, Any]] = []
    for qid in target_qids:
        spec = spec_by_qid[qid]
        candidates = answers_by_qid.get(qid, [])
        if not candidates:
            review.append(
                _manifest_review_item(
                    manifest_item,
                    spec,
                    "missing_question_result",
                    0.0,
                )
            )
            continue
        if len(candidates) != 1:
            review.append(
                _manifest_review_item(
                    manifest_item,
                    spec,
                    "duplicate_question_result",
                    0.0,
                )
            )
            continue

        item = candidates[0]
        confidence = _confidence_0_to_1(item.get("confidence", 0))
        score = item.get("score_awarded")
        score_issue = ""
        if score is None:
            score_issue = "missing_model_score"
        elif (isinstance(score, bool) or not isinstance(score, (int, float))
              or not math.isfinite(score) or not float(score).is_integer()
              or score < 0 or score > spec.max_score):
            score_issue = "invalid_model_score"
        elif score not in (0, spec.max_score):
            score_issue = "invalid_objective_score_scale"
        answer_keys = ("recognized_answer",) if spec.question_type == "choice" else ("raw_answer", "recognized_answer")
        if not score_issue and not any(isinstance(item.get(key), str) for key in answer_keys):
            score_issue = "missing_answer_field"
        if item.get("question_type") not in (None, spec.question_type):
            score_issue = "question_type_mismatch"
        if score_issue:
            review.append(_manifest_review_item(manifest_item, spec, score_issue, confidence,
                recognized_answer=(item.get("raw_answer") if spec.question_type == "fill_blank" else None)
                or item.get("recognized_answer")))
            continue

        if spec.question_type == "choice":
            answer = str(item.get("recognized_answer") or "").strip()
            normalized_answer = _normalize_choice_text(answer)
        else:
            answer = item.get("raw_answer")
            if not str(answer or "").strip():
                answer = item.get("recognized_answer") or ""
            answer = str(answer).strip()
            if answer.casefold() in {"blank", "empty", "unanswered", "空白", "未作答"}:
                answer = ""
            normalized_answer = normalize_answer_text(answer)

        reason = str(item.get("review_reason") or "").strip()
        state_issue = _objective_answer_state_issue(item, answer, confidence, min_confidence)
        blocking_issue = state_issue if state_issue in {"invalid_answer_state", "answer_state_conflict"} else ""
        has_work = item.get("answer_state") in {"clear", "uncertain"}
        option_labels: list[str] = []
        if spec.question_type == "choice":
            known_labels = _choice_option_labels(spec.rubric, allow_text=False)
            returned = item.get("option_labels")
            returned_labels = _choice_option_labels({"option_labels": returned})
            option_labels = returned_labels or known_labels or _choice_option_labels(spec.rubric)
            incomplete_labels = isinstance(returned, list) and bool(returned) and len(returned) != len(returned_labels)
            if incomplete_labels or (known_labels and returned_labels and known_labels != returned_labels):
                blocking_issue = blocking_issue or "choice_option_labels_conflict"
            elif not option_labels and (has_work or normalized_answer not in {"", "BLANK"}):
                blocking_issue = blocking_issue or "missing_choice_option_labels"
            if normalized_answer not in option_labels and normalized_answer not in _CHOICE_NON_SELECTIONS:
                if re.fullmatch(r"[A-Z]", normalized_answer):
                    state_issue = state_issue or "choice_outside_option_labels"
                else:
                    blocking_issue = blocking_issue or "invalid_choice_answer"
            if normalized_answer == "UNCLEAR":
                state_issue = state_issue or "uncertain_answer_state"
        readings = item.get("candidate_readings")
        if _candidate_scores_conflict(readings, spec, score, option_labels):
            blocking_issue = blocking_issue or "conflicting_candidate_scores"
        if item.get("answer_state") == "clear" and _fixed_score_conflict(spec, normalized_answer, score):
            blocking_issue = blocking_issue or "fixed_score_conflict"
        if item.get("answer_state") in {"blank", "discarded_only"} and score != 0:
            blocking_issue = blocking_issue or "answer_state_score_conflict"
        deduction_reason = str(item.get("deduction_reason") or "")
        if score < spec.max_score and not deduction_reason.strip():
            blocking_issue = blocking_issue or "missing_deduction_reason"
        # The model owns correctness and score. Local checks only flag ambiguity
        # or inconsistent structure; they must never overwrite a candidate score.
        risk_reason = _objective_review_risk_reason(reason) if item.get("answer_state") is None else ""
        needs_review = bool(blocking_issue or state_issue or risk_reason or _truthy(item.get("need_review"))
                            or confidence < min_confidence)
        final_reason = blocking_issue or state_issue or risk_reason or reason or ("low_confidence" if confidence < min_confidence else "")
        extra_metadata = {"candidate_readings": readings if isinstance(readings, list) else []}
        if has_work:
            answer_box = evidence_box_on_page(item.get("answer_evidence_box"), manifest)
            if answer_box is not None:
                extra_metadata["answer_evidence_box"] = answer_box
        extra_metadata.update(answer_location_metadata(
            item, manifest, has_work=has_work, has_ink_box="answer_evidence_box" in extra_metadata,
        ))
        if spec.question_type == "choice":
            extra_metadata["option_labels"] = option_labels
        if (
            needs_review
            and has_work
            and not blocking_issue
            and not risk_reason
            and not any(
                marker in text
                for marker in ("prompt_injection", "discarded_answer_only")
                for text in (reason, state_issue)
            )
            and (answer or spec.question_type == "choice")
        ):
            candidate_readings = _same_score_readings(item, spec, normalized_answer, score, option_labels)
            if candidate_readings is not None:
                # Every plausible reading earns the same score, so the score is
                # certain even though the exact handwriting reading is not.
                extra_metadata = {
                    **extra_metadata,
                    "review_waiver": "all_readings_same_score",
                    "recognition_confidence": confidence,
                    "candidate_readings": candidate_readings,
                    "waived_review_reason": final_reason,
                }
                needs_review = False
                confidence = 1.0
                final_reason = ""
        # 提示词注入硬规则：作答命中骗分词或模型自报注入时本地直接判 0；
        # 作答只剩 满分/正确/打勾 等字样时保留分数但强制教师复核。
        bait_status = grading_item_bait_status(item, spec.standard_answer)
        if bait_status == "review_only":
            needs_review = True
            final_reason = final_reason or SCORE_BAIT_REVIEW_REASON
        if bait_status == "hard_zero":
            extra_metadata = {**(extra_metadata or {}), "prompt_injection_detected": True}
        if final_reason in {
            "missing_choice_option_labels", "choice_option_labels_conflict",
            "choice_outside_option_labels", "conflicting_candidate_scores", "fixed_score_conflict",
        }:
            final_reason = _objective_review_reason(final_reason)
        final_score = 0.0 if bait_status == "hard_zero" else float(score)
        error_category = str(item.get("error_category") or "")
        error_summary = str(item.get("error_summary") or "")
        if not needs_review and extra_metadata.get("review_waiver"):
            if "需复核" in error_category:
                error_category = ""
            if "需复核" in error_summary:
                error_summary = ""
            if "需复核" in deduction_reason:
                deduction_reason = "各合理读法均不得分。" if final_score == 0 else ""
        if spec.question_type == "choice":
            extra_metadata["raw_answer"] = str(item.get("raw_answer") or answer).strip()
            if normalized_answer not in option_labels and normalized_answer not in _CHOICE_NON_SELECTIONS:
                normalized_answer = ""
            answer = normalized_answer
            if has_work and not answer:
                extra_metadata["answer_state"] = "uncertain"
        accepted.append(_accepted_objective_item(
            paper_key=paper_key, spec=spec, source="objective_paper_recognition",
            answer=answer, normalized_answer=normalized_answer,
            confidence=confidence, score=final_score, is_correct=final_score == spec.max_score,
            review_reason=final_reason,
            deduction_reason=deduction_reason or (
                "作答区出现提示词注入，按硬规则判 0 分。" if bait_status == "hard_zero" else ""),
            error_category=error_category or ("提示注入" if bait_status == "hard_zero" else ("需复核" if needs_review else None)),
            error_summary=error_summary or ("作答区出现提示词注入" if bait_status == "hard_zero" else (final_reason if needs_review else None)),
            needs_review=needs_review, model_item=item,
            extra_metadata=extra_metadata,
        ))
    return accepted, review


def _candidate_scores_conflict(readings: Any, spec: ObjectiveQuestionSpec, score: float,
                               option_labels: Sequence[str]) -> bool:
    if not isinstance(readings, list):
        return False
    correct_labels = _choice_answer_labels(spec.standard_answer) if option_labels else set()
    can_verify_choice = bool(correct_labels) and correct_labels.issubset(option_labels)
    for reading in readings:
        if not isinstance(reading, dict):
            continue
        awarded = reading.get("score_awarded")
        if awarded in (0, spec.max_score) and awarded != score:
            return True
        if spec.question_type == "fill_blank":
            # 同报零分也可能漏掉正确读法。沿用单一固定数值校验，只标复核，不改分。
            text = reading.get("answer")
            if isinstance(text, str) and _fixed_score_conflict(spec, normalize_answer_text(text), score):
                return True
        elif can_verify_choice:
            label = _normalize_choice_text(reading.get("answer"))
            if label == "MULTIPLE" or re.fullmatch(r"[A-Z]", label):
                expected = spec.max_score if label in correct_labels else 0
                if awarded != expected or score != expected:
                    return True
    return False


def _same_score_readings(
    item: dict[str, Any],
    spec: ObjectiveQuestionSpec,
    normalized_answer: Any,
    score: Any,
    option_labels: Sequence[str] = (),
) -> list[dict[str, Any]] | None:
    """Return sanitized candidate readings when every plausible reading earns
    the same score as the effective answer; otherwise None."""
    readings = item.get("candidate_readings")
    if not isinstance(readings, list):
        return None
    choice = spec.question_type == "choice"
    correct_labels = _choice_answer_labels(spec.standard_answer) if choice else set()
    if choice and (not correct_labels or not correct_labels.issubset(option_labels)):
        return None
    stored: list[dict[str, Any]] = []
    distinct: set[Any] = set()
    for reading in readings:
        if not isinstance(reading, dict):
            return None
        text = reading.get("answer")
        if not isinstance(text, str) or not text.strip():
            return None
        awarded = reading.get("score_awarded")
        if (
            isinstance(awarded, bool)
            or not isinstance(awarded, (int, float))
            or not float(awarded).is_integer()
            or awarded not in (0, spec.max_score)
            or awarded != score
        ):
            return None
        text = text.strip()
        if choice:
            normalized = _normalize_choice_text(text)
            if normalized != "MULTIPLE" and not re.fullmatch(r"[A-Z]", normalized):
                return None
            if awarded != (spec.max_score if normalized in correct_labels else 0):
                return None
        else:
            normalized = normalize_answer_text(text)
        distinct.add(normalized)
        stored.append({"answer": text, "score_awarded": awarded})
    no_chosen_option = choice and normalized_answer in {"", "UNCLEAR"}
    if len(distinct) < 2 or (not no_chosen_option and normalized_answer not in distinct):
        return None
    return stored


def _accepted_objective_item(
    *,
    paper_key: str,
    spec: ObjectiveQuestionSpec,
    source: str,
    answer: str,
    normalized_answer: Any,
    confidence: float,
    score: float,
    is_correct: bool,
    review_reason: str = "",
    deduction_reason: str = "",
    error_category: str | None = None,
    error_summary: str | None = None,
    primary_review_reason: Any = None,
    needs_review: bool = False,
    model_item: dict[str, Any] | None = None,
    extra_metadata: dict[str, Any] | None = None,
) -> dict[str, Any]:
    detail = QuestionGradingDetail(
        question_id=spec.question_id,
        score_awarded=float(score or 0),
        deduction_reason=deduction_reason,
        knowledge_id="OBJECTIVE",
        error_category=error_category,
        error_summary=error_summary,
        confidence_score=round(confidence * 100, 2),
        knowledge_ids=["OBJECTIVE"],
    )
    metadata = {
        "question_id": spec.question_id,
        "source": source,
        "recognized_answer": answer,
        "normalized_answer": normalized_answer,
        "confidence": confidence,
        "need_review": needs_review,
        "review_reason": review_reason,
        "standard_answer": spec.standard_answer,
        "auto_scored": not needs_review,
        "is_correct": bool(is_correct),
    }
    if model_item is not None:
        metadata.update({
            "score_source": "ai",
            "score_status": "scored",
            "model_score_awarded": model_item["score_awarded"],
            "answer_state": model_item.get("answer_state"),
            "has_discarded_content": bool(model_item.get("has_discarded_content")),
            "answer_evidence": str(model_item.get("answer_evidence") or ""),
            "deduction_reason": str(model_item.get("deduction_reason") or ""),
        })
    if extra_metadata:
        metadata.update(extra_metadata)
    if source != "objective_batch_recognition" or primary_review_reason:
        metadata["primary_review_reason"] = str(primary_review_reason or "")
    return {"paper_key": paper_key, "detail": detail, "metadata": metadata}


def _review_detail(
    spec: ObjectiveQuestionSpec,
    reason: str,
    confidence_score: float,
    *,
    recognized_answer: Any = None,
    normalized_answer: Any = None,
    source: str = "objective_batch_recognition",
    primary_review_reason: Any = None,
) -> tuple[QuestionGradingDetail, dict[str, Any]]:
    detail = QuestionGradingDetail(
        question_id=spec.question_id,
        score_awarded=0.0,
        deduction_reason=_objective_review_reason(reason),
        knowledge_id="OBJECTIVE",
        error_category="需复核",
        error_summary=reason,
        confidence_score=round(confidence_score, 2),
        knowledge_ids=["OBJECTIVE"],
    )
    confidence = confidence_score / 100 if confidence_score > 1 else confidence_score
    return detail, {
        "question_id": spec.question_id,
        "source": source,
        "recognized_answer": "" if recognized_answer is None else str(recognized_answer),
        "normalized_answer": "" if normalized_answer is None else str(normalized_answer),
        "confidence": confidence,
        "need_review": True,
        "review_reason": reason,
        "standard_answer": spec.standard_answer,
        "auto_scored": False,
        "candidate_scores": [
            {"score": 0.0, "confidence": 0.5, "reason": reason},
            {"score": spec.max_score, "confidence": 0.5, "reason": "若人工确认答案与标准答案一致"},
        ],
        **({"primary_review_reason": str(primary_review_reason)} if primary_review_reason else {}),
    }


def _objective_answer_state_issue(item: dict, answer: str, confidence: float, threshold: float) -> str:
    state = item.get("answer_state")
    if state is None:
        return ""  # Compatibility with previous responses.
    if state not in {"clear", "blank", "discarded_only", "uncertain"}:
        return "invalid_answer_state"
    blank = answer.casefold() in {"", "blank", "empty", "unanswered", "空白", "未作答"}
    if state == "uncertain" or _truthy(item.get("need_review")):
        return str(item.get("review_reason") or "uncertain_answer_state")
    if state == "clear" and any(p.lower() in str(item.get("review_reason") or "").lower()
                                for p in OBJECTIVE_UNCERTAIN_RISK_PATTERNS):
        return "answer_state_conflict"
    if (state in {"blank", "discarded_only"}) != blank:
        return "answer_state_conflict"
    if confidence < threshold:
        return "low_confidence"
    return ""


def _objective_review_reason(reason: str) -> str:
    labels = {
        "no_numeric_value": "未能可靠识别填写的数值，需要教师确认。",
        "low_confidence": "作答辨识度较低，需要教师确认。",
        "missing_question_result": "AI 未返回本题识别结果，需要教师确认。",
        "duplicate_question_result": "AI 返回了重复结果，需要教师确认。",
        "invalid_choice_answer": "选择题混入了额外字符，不能作为单个选项计分，需要重新识别。",
        "answer_state_conflict": "有效答案与空白或作废标记矛盾，需要确认最终笔迹。",
        "uncertain_answer_state": "最终作答仍有歧义，需要教师确认。",
        "paper_key_mismatch": "返回的答卷标识不一致，本份结果未被采纳。",
        "equivalence_uncertain": "暂不能确认该数学表达式是否等价，需要教师确认。",
        "missing_model_score": "AI 未返回可用分数，本题未评分。",
        "fixed_score_conflict": "识读结果与固定答案对应的分数不一致，请核对笔迹和给分。",
        "request_timeout": "批改请求超时，本题未评分。",
        "response_format_error": "批改返回未通过严格结构校验，本题未评分。",
        "invalid_model_score": "AI 返回的分数不是满分范围内的有效整数，本题未评分。",
        "invalid_objective_score_scale": "AI 返回的分数不符合本题全对全错的评分规则，本题未评分。",
        "missing_answer_field": "AI 未返回有效作答内容，本题未评分。",
        "answer_state_score_conflict": "AI 的作答状态与得分矛盾，需要教师确认。",
        "missing_deduction_reason": "AI 给出了扣分但缺少原因，需要教师确认。",
        "missing_choice_option_labels": "未能确定本题实际选项字母，需要教师核对。",
        "choice_option_labels_conflict": "识别出的选项字母集合与题面资料冲突，需要教师核对。",
        "choice_outside_option_labels": "识别结果不在本题选项字母集合内，需要教师核对。",
        "conflicting_candidate_scores": "不同读法得分不同，或候选读法与给分不符，请核对。",
    }
    return labels.get(str(reason or "").strip(), "客观题结果存在不确定性，需要教师确认。")


def _review_item(entry: ObjectivePaperEntry, spec: ObjectiveQuestionSpec, reason: str, confidence: float) -> dict[str, Any]:
    return {
        "paper_key": entry.paper_key,
        "student_id": entry.student_id,
        "question_id": spec.question_id,
        "reason": reason,
        "confidence": confidence,
    }


def _manifest_review_item(
    item: dict[str, Any],
    spec: ObjectiveQuestionSpec,
    reason: str,
    confidence: float,
    *,
    recognized_answer: Any = None,
    normalized_answer: Any = None,
    primary_review_reason: Any = None,
) -> dict[str, Any]:
    result = {
        "paper_key": item.get("paper_key"),
        "student_id": item.get("student_id"),
        "question_id": spec.question_id,
        "reason": reason,
        "confidence": confidence,
        "recognized_answer": "" if recognized_answer is None else str(recognized_answer),
        "normalized_answer": "" if normalized_answer is None else str(normalized_answer),
    }
    if primary_review_reason:
        result["primary_review_reason"] = str(primary_review_reason)
    return result


def _objective_review_risk_reason(reason: str) -> str:
    text = str(reason or "").strip().lower()
    if not text:
        return ""
    if _objective_has_clear_replacement_reason(reason):
        return ""
    for pattern in OBJECTIVE_REVIEW_RISK_PATTERNS:
        if pattern.lower() in text:
            return reason or pattern
    return ""


def _objective_has_clear_replacement_reason(reason: str) -> bool:
    text = str(reason or "").strip().lower()
    if not text:
        return False
    has_replacement = any(pattern.lower() in text for pattern in OBJECTIVE_CLEAR_REPLACEMENT_PATTERNS)
    has_uncertainty = any(pattern.lower() in text for pattern in OBJECTIVE_UNCERTAIN_RISK_PATTERNS)
    return has_replacement and not has_uncertainty


def _answer_map(answer_key: dict[str, Any]) -> dict[str, Any]:
    return answer_forms_map(answer_key)


def _to_data_url(image_bytes: bytes) -> str:
    return "data:image/jpeg;base64," + base64.b64encode(image_bytes).decode("utf-8")


def _parse_json_text(text: str) -> dict[str, Any]:
    content = str(text or "").strip()
    if content.startswith("```json"):
        content = content[7:-3].strip()
    elif content.startswith("```"):
        content = content[3:-3].strip()
    try:
        return json.loads(content)
    except json.JSONDecodeError:
        match = re.search(r"\{.*\}", content, re.DOTALL)
        if not match:
            raise
        return json.loads(match.group(0))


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


def _confidence_0_to_1(value: Any) -> float:
    confidence = _float_value(value, 0.0) or 0.0
    if confidence > 1:
        return confidence / 100
    return confidence


def _confidence_0_to_100(value: Any) -> float:
    confidence = _float_value(value, 0.0) or 0.0
    if confidence <= 1:
        return confidence * 100
    return confidence


def _truthy(value: Any) -> bool:
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "y", "是"}
    return bool(value)


def _int(value: Any) -> int:
    try:
        return int(round(float(value or 0)))
    except (TypeError, ValueError):
        return 0


def _chunk(items: list[Any], size: int) -> list[list[Any]]:
    chunk_size = max(1, int(size or 1))
    return [items[index : index + chunk_size] for index in range(0, len(items), chunk_size)]
