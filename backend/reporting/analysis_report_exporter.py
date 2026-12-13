"""个人报告生成与只读导出，班级分析页面装配。

每生每场保存一份成功正文。导出读取已保存内容，不初始化模型配置。
"""

from __future__ import annotations

import logging

import base64
import io
import json
import math
import re
import statistics
import zipfile
from collections.abc import Callable
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from typing import Any

from PIL import Image

from backend.reporting.analysis_report_prompts import (
    PERSONAL_RESPONSE_FORMAT,
    PERSONAL_STUDENT_ALIAS,
    PERSONAL_SYSTEM_PROMPT,
    personal_output_token_limit,
)
from backend.answer_regions.answer_region_geometry import (
    answer_regions_with_template_source_sizes,
    scaled_region_bbox,
)
from backend.error_causes import display_error_category
from backend.files.storage_ledger import track_storage_paths
from backend.model_profiles.content_generation import (
    content_generation_public_info,
    resolve_content_generation_settings,
)
from backend.repositories.access import (
    GradingRepositoryAccess,
    as_grading_repositories,
)
from backend.repositories.grading_database import open_grading_repositories
from backend.review.service import REVIEW_CONFIRMED_REASON
from backend.session_analysis import (
    QuestionInfo,
    SessionAnalysisData,
    StudentQuestionRecord,
    StudentReportData,
    assemble_session_analysis,
    enrich_personal_knowledge,
    enrich_personal_questions,
    esc,
    fmt_num,
    has_cjk,
    infer_data_root,
    parent_question_id,
    question_bank_db_path,
    report_math_span,
    split_session_analysis_by_class,
    student_cell_status as _personal_cell_status,
)
from backend.reporting.export_names import safe_filename_fragment, session_export_path_name
from path_manager import resolve_stored_file_path
from backend.question_id_contract import (
    question_id_coordinates,
    resolve_known_question_id,
)

PERSONAL_ANALYSIS_REPORT_TYPE = "personal_analysis_html"
ANALYSIS_REPORT_TYPES = (PERSONAL_ANALYSIS_REPORT_TYPE,)

# 方案 §7/§8 的固定标注文案。
AI_DISCLAIMER = "AI 分析 · 仅供参考"
AI_FAILED_NOTE = "AI 分析生成失败，可重新生成"

# 题目截图同时用于图文分析与报告展示，保留手写公式的清晰度。
_SHOT_PADDING = 12
_SHOT_MAX_WIDTH = 1600
_SHOT_JPEG_QUALITY = 85
_SHOT_BUDGET_BYTES = 12 * 1024 * 1024

_QUESTION_TYPE_LABELS = {
    "choice": "选择",
    "single_choice": "选择",
    "multiple_choice": "选择",
    "fill_blank": "填空",
    "fill_in_blank": "填空",
    "calculation": "计算",
    "proof": "证明",
    "answer": "解答",
    "subjective": "解答",
    "comprehensive": "解答",
    "constructed_response": "解答",
    "judgement": "判断",
    "true_false": "判断",
    "direct_answer": "作答",
}


def estimate_prompt_tokens(text: str) -> int:
    """token 粗估：中文场景约 1.5 字符/token，仅用于生成前的量级提示。"""
    return math.ceil(len(text) / 1.5)


def _question_type_label(question_type: str) -> str:
    text = str(question_type or "").strip()
    if not text:
        return ""
    label = _QUESTION_TYPE_LABELS.get(text)
    if label is not None:
        return label
    # 未收录的英文类型码不原样渲染给家长；已是中文的兼容输入照常显示。
    return text if has_cjk(text) else ""


def _question_display_label(question_id: str) -> str:
    """Q9 → 第9题；Q10(P1) → 第10(1)题。"""
    coordinates = question_id_coordinates(question_id)
    if coordinates is None:
        return str(question_id or "")
    parent, part = coordinates
    if part is None:
        return f"第{parent}题"
    return f"第{parent}({part})题"


# ---------------------------------------------------------------------------
# 模型 payload（方案 §6.2 / §6.4；学生一律用代号，不含姓名与磁盘路径）
# ---------------------------------------------------------------------------


def _personal_work_status(record: StudentQuestionRecord) -> str:
    """只用明确的作答记录分组；零分以及“空白或无有效过程”均可能有笔迹。"""
    blank_values = {"blank", "empty", "unanswered", "空白", "未作答", "未答", "本题未作答", "本小问未作答"}
    unreadable = {"unclear", "uncertain", "unknown", "无法辨认", "无法识别", "不清楚", "无法判断", "无有效作答"}
    observations = [s.strip(" 。.").lower() for s in re.split("[；;]", record.student_answer) if s.strip(" 。.")]
    explicit_blank = bool(observations) and all(s in blank_values for s in observations)
    if record.score == 0 and _real_teacher_comment(record).strip(" 。.").lower() in blank_values:
        return "blank"
    if record.answer_state in {"uncertain", "discarded_only"}:
        return "unknown"
    if record.answer_state == "blank":
        return "blank" if record.score == 0 and (not observations or explicit_blank) else "unknown"
    if explicit_blank:
        return "blank" if record.score == 0 and record.answer_state != "clear" else "unknown"
    if record.answer_state == "blank_or_no_valid_work" or any(s in unreadable for s in observations):
        return "unknown"
    if observations:
        return "attempted"
    if record.score == 0 and record.error_summary.strip().lower() in blank_values and record.answer_state != "clear":
        return "blank"
    if any(step.get("achievement") in {"full", "equivalent", "partial"} for step in record.scoring_steps):
        return "attempted"
    return "unknown"


def _personal_class_comparison(data: SessionAnalysisData) -> dict[str, Any]:
    # 班级人数用可对账的完整成绩数，出勤表还可能包含无可用成绩的学生。
    expected = {q.question_id: q.max_score for q in data.questions if q.max_score > 0}
    if not data.class_name or not expected or not math.isclose(sum(expected.values()), data.full_score):
        return {}
    scores = [
        s.student_score for s in data.students if s.class_name == data.class_name
        and {r.question_id: r.max_score for r in s.records if r.max_score > 0} == expected
        and math.isclose(sum(r.score for r in s.records if r.max_score > 0), s.student_score, abs_tol=1e-6)
    ]
    return {"n": len(scores), "avg": round(statistics.mean(scores), 2),
            "median": statistics.median(scores)} if scores else {}


def _personal_step_evidence(record: StudentQuestionRecord) -> list[dict[str, Any]]:
    result = []
    for step in record.scoring_steps:
        row = {k: step[k] for k in ("step_id", "part_id", "achievement", "score_awarded",
                                    "core_goal", "max_score", "carried_error_from", "learning_impact")
               if step.get(k) is not None}
        if step.get("deduction_source") == "teacher":
            if step.get("teacher_note"):
                row["teacher_note"] = step["teacher_note"]
        elif step.get("deduction_source") != "none":
            row.update({k: step[k] for k in ("reason", "student_evidence", "missing_or_error")
                        if step.get(k)})
        result.append(row)
    return result


def build_personal_payload(
    data: SessionAnalysisData,
    student: StudentReportData,
    *,
    class_comparison: dict[str, Any] | None = None,
    error_map: dict[str, list[dict[str, Any]]] | None = None,
) -> dict[str, Any]:
    info_by_qid = {info.question_id: info for info in data.questions}
    questions: list[dict[str, Any]] = []
    total: dict[str, Any] = {}
    by_type: dict[str, dict] = {}
    by_rate: dict[str, dict] = {}
    lost_by_status: dict[str, dict] = {}
    tagged_losses: dict[str, float] = {}
    for record in student.records:
        if record.max_score <= 0:
            continue
        qid = record.question_id
        info = info_by_qid.get(qid)
        kind = record_type_label(record, info) or "unknown"
        rate = info.class_rate if info and data.class_name == student.class_name else None
        band = "无数据"
        if rate is not None:
            band = "低于50%" if rate < 0.5 else "至少50%"
        groups = [total, by_type.setdefault(kind, {}), by_rate.setdefault(band, {})]
        if record.lost:
            state = _personal_work_status(record)
            groups.append(lost_by_status.setdefault(state, {}))
        for group in groups:
            group["count"] = group.get("count", 0) + 1
            group["score"] = group.get("score", 0) + record.score
            group["full_score"] = group.get("full_score", 0) + record.max_score
            group["lost_points"] = group.get("lost_points", 0) + record.lost_points

        focus = []
        seen_tags = set()
        for tag in data.knowledge_backfill.get(qid, []):
            label = str(tag.get("label") or tag.get("path") or "").replace("|", "｜").split("｜")[-1].strip()
            if not label or not has_cjk(label):
                continue
            if label not in focus:
                focus.append(label)
            path = tag.get("path") or label
            if record.lost and path not in seen_tags:
                tagged_losses[path] = tagged_losses.get(path, 0) + record.lost_points
                seen_tags.add(path)
        item = {"question_id": qid, "display_label": _question_display_label(qid), "type": kind,
                "score": record.score, "max_score": record.max_score, "lost": record.lost}
        if focus:
            item["knowledge_focus"] = focus
        if record.lost:
            item["work_status"] = state
            known_errors = list(dict.fromkeys(
                p for row in (error_map or {}).get(qid, ())
                if row.get("kind") != "response_state" and (p := _wrong_way_text(row))
            ))
            if known_errors:
                item["known_error_patterns"] = known_errors
            if rate is not None:
                item["class_rate"] = round(rate, 4)
                item["class_attempts"] = info.attempts
            if info:
                item["stem"] = info.question_text or info.stem_summary
                if info.canonical_answer and len(info.canonical_answer) <= 160:
                    item["canonical_answer"] = info.canonical_answer
            assessment = data.question_assessments.get(qid) or {}
            if assessment.get("part_difficulty") is not None and assessment.get("difficulty_source") not in (None, "", "unknown"):
                item["difficulty"] = {k: assessment[k] for k in ("part_difficulty", "difficulty_source")}
            if record.student_answer.strip(" ；;"):
                item["student_answer"] = record.student_answer
            if comment := _real_teacher_comment(record):
                item["teacher_comment"] = comment
            if steps := _personal_step_evidence(record):
                item["step_source"] = "教师逐步确认" if record.teacher_confirmed else "批改记录"
                item["scoring_steps"] = steps
            elif not record.teacher_confirmed:
                item["grading_record"] = {k: value for k, value in (
                    ("deduction_reason", record.deduction_reason), ("error_summary", record.error_summary),
                    ("evidence_steps", record.evidence_steps), ("missing_steps", record.missing_steps),
                ) if value}
        questions.append(item)
    reconciled = math.isclose(total.get("score", 0), student.student_score, abs_tol=1e-6) and math.isclose(
        total.get("full_score", 0), data.full_score, abs_tol=1e-6)
    profile = {"record_totals": total, "matches_official_total": reconciled, "by_type": by_type,
               "by_class_rate": by_rate, "lost_by_work_status": lost_by_status,
               "overlapping_tag_losses": tagged_losses}
    if reconciled and data.class_name and data.class_name == student.class_name:
        comparison = _personal_class_comparison(data) if class_comparison is None else class_comparison
        if comparison and {r.question_id: r.max_score for r in student.records if r.max_score > 0} == {
            q.question_id: q.max_score for q in data.questions if q.max_score > 0
        }:
            profile["class_comparison"] = {
                **comparison,
                "difference_from_avg": round(student.student_score - comparison["avg"], 2),
                "difference_from_median": round(student.student_score - comparison["median"], 2),
            }
    return {
        "exam": {"title": data.session_name, "subject": data.subject, "full_score": data.full_score},
        "student": {"alias": PERSONAL_STUDENT_ALIAS, "total_score": student.student_score},
        "score_profile": profile,
        "questions": questions,
    }


def _validate_personal_question_ids(narrative: dict[str, Any], lost_ids: set[str]) -> None:
    analyses = narrative.get("question_analyses")
    if not isinstance(analyses, list):
        raise ValueError("个人报告缺少逐题分析清单")
    seen = set()
    for item in analyses:
        qid = item.get("question_id") if isinstance(item, dict) else None
        if not isinstance(qid, str) or qid not in lost_ids:
            raise ValueError("逐题分析引用了本次失分记录以外的题号")
        if qid in seen:
            raise ValueError(f"逐题分析重复返回题号 {qid}")
        seen.add(qid)
    if missing := lost_ids - seen:
        raise ValueError("逐题分析缺少失分题号 " + "、".join(sorted(missing)))
    problems = narrative.get("problems")
    for problem in problems if isinstance(problems, list) else ():
        if isinstance(problem, dict) and "question_ids" in problem:
            refs = problem["question_ids"]
            if not isinstance(refs, list) or any(not isinstance(qid, str) or qid not in lost_ids for qid in refs):
                raise ValueError("总体问题引用了无效的失分题号")


def record_type_label(
    record: StudentQuestionRecord,
    info: QuestionInfo | None,
) -> str:
    return str(info.question_type if info is not None else "") or ""


# ---------------------------------------------------------------------------
# 班级分析内嵌页面的出参装配（教师本人页面，学生用真实姓名，不脱敏）
# ---------------------------------------------------------------------------


def build_class_page_data(data: SessionAnalysisData, *, compact: bool = False,
                          include_records: bool = True, include_causes: bool = True) -> dict[str, Any]:
    """把班级版装配数据序列化为页面 JSON。

    出参形状与前端解码器 frontend/src/api/class-analysis.ts 冻结对齐：
    - present / roster_absent（姓名数组）在 data 顶层；
    - score_distribution.bands 为 {分数段: 人数} 字典；
    - students[].lost[] 为 {question_id, lost_points, record}；
    - questions[].class_rate 恒为数字（无作答记录时 0）。
    - compact 模式省略逐人清单；include_records=False 另省略逐题失分名单。
    - 错因摘要与正文范围由原读取入口分别装配。
    """
    bands = {
        str(band["label"]): int(band["count"]) for band in data.stats["bands"]
    }
    absent_names = [
        name
        for item in data.skipped
        if str(item.get("reason") or "") in {"缺考", "扫描异常"}
        and (name := str(item.get("student_name") or "").strip())
    ]
    records_by_question: dict[str, list[tuple[StudentReportData, StudentQuestionRecord]]] = {}
    if include_records or include_causes:
        for student in data.students:
            for record in student.records:
                if record.lost:
                    records_by_question.setdefault(record.question_id, []).append((student, record))
    questions: list[dict[str, Any]] = []
    for info in data.questions:
        records: list[dict[str, Any]] = []
        causes: dict[str, dict[str, Any]] = {}
        for student, record in records_by_question.get(info.question_id, []):
            if compact:
                if include_records:
                    records.append({
                        "student_id": student.student_id,
                        "student_code": student.student_code,
                        "student_name": student.student_name,
                        "class_name": student.class_name,
                        "score": record.score,
                    })
                # 导入的成绩没有学生作答内容，不按扣分理由归并错因；
                # 选择题的结构化错因由 apply_cause_results 另行写入。
                if not include_causes or getattr(data, "session_kind", "") == "zhixue_import":
                    continue
                reason = record.error_summary or record.deduction_reason or display_error_category(record.error_category) or "未记录具体错因"
                # 仅归并已有记录中的相同错因，不把不同表述推断为同一知识错误。
                seen = set()
                for text in re.split(r"[；;\n]+", reason):
                    text = text.strip().rstrip("。.")
                    if not text:
                        continue
                    key = re.sub(r"\s+", "", text).replace("，", ",").replace("：", ":")
                    if key in seen:
                        continue
                    seen.add(key)
                    bucket = causes.setdefault(key, {"reason": text, "count": 0})
                    bucket["count"] += 1
                if not seen:
                    bucket = causes.setdefault("未记录具体错因", {"reason": "未记录具体错因", "count": 0})
                    bucket["count"] += 1
            else:
                records.append({
                    "student_id": student.student_id,
                    "student_code": student.student_code,
                    "student_name": student.student_name,
                    "score": record.score,
                    "max_score": record.max_score,
                    "lost_points": round(record.lost_points, 2),
                    "deduction_reason": record.deduction_reason or None,
                    "error_category": display_error_category(record.error_category) or None,
                    "error_summary": record.error_summary or None,
                })
        questions.append(
            {
                "question_id": info.question_id,
                "question_type": info.question_type,
                "max_score": info.max_score,
                "class_rate": (
                    round(info.class_rate, 4) if info.class_rate is not None else 0
                ),
                "class_avg": (
                    round(info.class_avg, 2) if info.class_avg is not None else None
                ),
                "stem_summary": info.stem_summary,
                "canonical_answer": info.canonical_answer,
                "records": records,
                **({"causes": sorted(causes.values(), key=lambda item: -item["count"])} if compact else {}),
            }
        )
    students: list[dict[str, Any]] = []
    for student in ([] if compact else data.students):
        lost_items: list[dict[str, Any]] = []
        for record in student.records:
            if not record.lost:
                continue
            record_payload = {
                "deduction_reason": record.deduction_reason or None,
                "error_category": display_error_category(record.error_category) or None,
                "error_summary": record.error_summary or None,
            }
            if not any(record_payload.values()):
                record_payload = None
            lost_items.append(
                {
                    "question_id": record.question_id,
                    "lost_points": round(record.lost_points, 2),
                    "record": record_payload,
                }
            )
        students.append(
            {
                "student_id": student.student_id,
                "student_code": student.student_code,
                "student_name": student.student_name,
                "class_name": student.class_name,
                "total_score": student.student_score,
                "rank": student.rank,
                "needs_review": student.needs_review,
                "lost_points_total": round(student.lost_points_total, 2),
                "lost": lost_items,
            }
        )
    stats = data.stats
    return {
        "exam": {
            "session_id": data.session_id,
            "title": data.session_name,
            "subject": data.subject,
            "full_score": data.full_score,
            "graded_at": data.graded_at,
        },
        "present": data.present,
        "roster_absent": absent_names,
        "score_distribution": {
            "avg": stats["avg"],
            "median": stats["median"],
            "max": stats["max"],
            "min": stats["min"],
            "pass_rate": stats["pass_rate"],
            "bands": bands,
        },
        "questions": questions,
        "students": students,
        "skipped": data.skipped,
    }


def build_report_prompt(
    system_prompt: str,
    payload: dict[str, Any],
) -> str:
    return (
        system_prompt
        + "\n\n输入 JSON：\n"
        + json.dumps(payload, ensure_ascii=False)
    )


# ---------------------------------------------------------------------------
# 错题截图（方案 §4）
# ---------------------------------------------------------------------------


def _find_question_regions(
    regions: list[dict[str, Any]],
    parent: str,
) -> list[dict[str, Any]]:
    """保留父题的全部作答区域；未标整题区域时使用其全部小问区域。"""
    parent_regions: list[dict[str, Any]] = []
    child_regions: list[dict[str, Any]] = []
    for region in regions:
        region_id = str(region.get("mapped_question_id") or region.get("detected_question_id") or "").strip()
        if parent_question_id(region_id) != parent:
            continue
        coordinates = question_id_coordinates(region_id)
        if coordinates is None or coordinates[1] is None:
            parent_regions.append(region)
        else:
            child_regions.append(region)
    return parent_regions or child_regions


def _region_page(region: dict[str, Any]) -> str:
    return (
        "back"
        if str(region.get("page") or "front").strip().lower() == "back"
        else "front"
    )


def _resolve_page_image(raw_path: str, data_root: Path | None) -> Path:
    """Stored page path resolved through the archive alias before legacy fallback."""
    if data_root is not None:
        from backend.files.page_archive import archived_page_path
        archived = archived_page_path(Path(data_root), raw_path)
        if archived is not None:
            return archived
    return resolve_stored_file_path(raw_path, data_root=data_root)


def _resolved_page_pixel_size(image_path: Path) -> tuple[int, int] | None:
    """Header-only size of the exact file that will be cropped."""
    try:
        with Image.open(image_path) as image:
            return int(image.width), int(image.height)
    except Exception:
        return None


def _encode_shot_jpeg(cropped: Image.Image, *, max_width: int = _SHOT_MAX_WIDTH) -> bytes:
    if cropped.width > max_width:
        ratio = max_width / cropped.width
        cropped = cropped.resize(
            (max_width, max(1, round(cropped.height * ratio))),
            Image.Resampling.LANCZOS,
        )
    buffer = io.BytesIO()
    cropped.convert("RGB").save(
        buffer,
        format="JPEG",
        quality=_SHOT_JPEG_QUALITY,
    )
    return buffer.getvalue()


def _crop_region_jpeg(
    image_path: Path,
    region: dict[str, Any] | None,
    *,
    max_width: int = _SHOT_MAX_WIDTH,
    decoded_image=None,
) -> bytes | None:
    try:
        from contextlib import nullcontext
        with Image.open(image_path) if decoded_image is None else nullcontext(decoded_image) as image:
            image.load()
            bbox = (
                scaled_region_bbox(region, image.width, image.height, padding=_SHOT_PADDING)
                if region is not None else (0, 0, image.width, image.height)
            )
            return _encode_shot_jpeg(image.crop(bbox), max_width=max_width)
    except Exception as exc:
        logging.getLogger(__name__).warning(
            "optional operation unavailable: _crop_region_jpeg (%s)", type(exc).__name__,
        )
        return None


def _crop_region_data_uri(
    image_path: Path,
    region: dict[str, Any] | None,
    *,
    max_width: int = _SHOT_MAX_WIDTH,
    decoded_image=None,
) -> str | None:
    payload = _crop_region_jpeg(
        image_path, region, max_width=max_width, decoded_image=decoded_image,
    )
    if payload is None:
        return None
    encoded = base64.b64encode(payload).decode("ascii")
    return f"data:image/jpeg;base64,{encoded}"


def _student_paper_context(
    repositories: GradingRepositoryAccess,
    data: SessionAnalysisData,
    student: StudentReportData,
) -> dict[str, Any] | None:
    if student.result_id > 0:
        context = repositories.results.get_result_context(student.result_id)
        if (
            isinstance(context, dict)
            and int(context.get("session_id") or 0) == data.session_id
            and int(context.get("student_id") or 0) == student.student_id
        ):
            return context
        return None
    # Manual scores have no session_results row.  The current exam-paper
    # assignment is authoritative; do not guess among duplicate assignments.
    candidates = [
        row for row in repositories.papers.get_session_paper_identities(data.session_id)
        if int(row.get("student_id") or 0) == student.student_id
        and str(row.get("match_status") or "") == "matched"
    ]
    return candidates[0] if len(candidates) == 1 else None


def lost_question_shot_specs(
    repositories: GradingRepositoryAccess,
    data: SessionAnalysisData,
    student: StudentReportData,
    *,
    regions: list[dict[str, Any]] | None,
    data_root: Path | None,
    paper_context: dict[str, Any] | None = None,
    include_full: bool = False,
    only_parent: str | None = None,
) -> list[dict[str, Any]]:
    """默认取失分题截图；报告阅读可取满分题，不扩大模型用图范围。"""
    if not regions:
        return []
    lost_records = [record for record in student.records if record.lost or include_full]
    if not lost_records:
        return []

    if paper_context is None:
        paper_context = _student_paper_context(repositories, data, student)

    # 区域粒度是整道大题：同一大题多小问丢分只嵌一次，按丢分从大到小排序。
    lost_by_parent: dict[str, float] = {}
    for record in lost_records:
        parent = parent_question_id(record.question_id)
        lost_by_parent[parent] = lost_by_parent.get(parent, 0.0) + record.lost_points
    ordered_parents = sorted(
        lost_by_parent,
        key=lambda parent: (-lost_by_parent[parent], parent),
    )
    if only_parent is not None:
        ordered_parents = [parent for parent in ordered_parents if parent == only_parent]

    # 每个逻辑页（正/反面）每场只解析一次落盘文件；像素尺寸同样按文件缓存，
    # 供 crop_box 与实际裁切共用同一坐标基准。
    page_paths: dict[str, Path | None] = {}
    page_sizes: dict[Path, tuple[int, int] | None] = {}

    def _page_image(page: str) -> Path | None:
        if page not in page_paths:
            raw_path = str((paper_context or {}).get(f"{page}_image") or "")
            resolved: Path | None = None
            if raw_path:
                try:
                    candidate = _resolve_page_image(raw_path, data_root)
                    if data_root is not None:
                        candidate.resolve().relative_to(Path(data_root).resolve())
                        resolved = candidate
                except (ValueError, OSError):
                    resolved = None
            page_paths[page] = resolved
        return page_paths[page]

    def _pixel_size(image_path: Path) -> tuple[int, int] | None:
        if image_path not in page_sizes:
            page_sizes[image_path] = _resolved_page_pixel_size(image_path)
        return page_sizes[image_path]

    shots: list[dict[str, Any]] = []
    for parent in ordered_parents:
        matching = _find_question_regions(regions, parent)
        for index, region in enumerate(matching):
            page = _region_page(region)
            image_path = _page_image(page)
            if image_path is None:
                continue
            size = _pixel_size(image_path)
            crop_box = None
            if size is not None:
                width, height = size
                left, top, right, bottom = scaled_region_bbox(
                    region, width, height, padding=_SHOT_PADDING)
                crop_box = {
                    "x": left / width, "y": top / height,
                    "w": (right - left) / width, "h": (bottom - top) / height,
                }
            region_id = str(region.get("mapped_question_id") or region.get("detected_question_id") or parent)
            shots.append({
                "key": parent if index == 0 else f"{parent}:{index}",
                "image_path": image_path, "region": region, "page": page,
                "crop_box": crop_box,
                "parent_question_id": parent,
                "region_question_id": region_id,
                "caption": f"{_question_display_label(region_id)}作答区截图（原卷截图）",
            })
    return shots



def capture_lost_question_shots(repositories, data, student, *, regions, data_root, paper_context=None, include_full=False, page_assets=None):
    from backend.files.session_originals import originals_state
    if data_root is not None and originals_state(data_root, data.session_id) in {"clearing", "cleared"}:
        return {}
    shots = {}
    used_bytes = 0
    for spec in lost_question_shot_specs(repositories, data, student, regions=regions,
                                       data_root=data_root, paper_context=paper_context, include_full=include_full):
        if page_assets is not None:
            # Offline display: embed each physical page once; shots only keep
            # the region window into that shared page.
            from backend.file_access import MEDIA_TYPES
            page_path = _resolve_page_image(spec["image_path"], data_root)
            page_key = page_path.resolve().relative_to(
                Path(data_root).resolve()).as_posix()
            asset = page_assets.get(page_key)
            if asset is None:
                try:
                    page_bytes = page_path.read_bytes()
                except OSError:
                    continue
                if used_bytes + len(page_bytes) > _SHOT_BUDGET_BYTES:
                    continue
                with Image.open(io.BytesIO(page_bytes)) as opened:
                    width, height = opened.size
                asset = {"id": f"ap-{len(page_assets)}", "page_key": page_key,
                         "mime": MEDIA_TYPES.get(page_path.suffix.lower(), "image/jpeg"),
                         "data": base64.b64encode(page_bytes).decode("ascii"),
                         "width": width, "height": height}
                page_assets[page_key] = asset
                used_bytes += len(page_bytes)
            if spec["region"] is not None:
                try:
                    left, top, right, bottom = scaled_region_bbox(
                        spec["region"], asset["width"], asset["height"], padding=_SHOT_PADDING)
                except Exception:
                    continue
            else:
                left, top, right, bottom = 0, 0, asset["width"], asset["height"]
            crop_w, crop_h = right - left, bottom - top
            display_w = min(crop_w, _SHOT_MAX_WIDTH)
            display_h = max(1, round(crop_h * display_w / crop_w))
            shots[spec["key"]] = {
                k: spec[k] for k in ("parent_question_id", "region_question_id", "caption", "page", "region", "crop_box")
            }
            shots[spec["key"]].update({
                "page_asset_id": asset["id"],
                "view_box": [left, top, crop_w, crop_h],
                "display_width": display_w, "display_height": display_h,
            })
            continue
        data_uri = _crop_region_data_uri(spec["image_path"], spec["region"])
        if data_uri is None:
            continue
        encoded_size = len(data_uri) * 3 // 4
        if used_bytes + encoded_size > _SHOT_BUDGET_BYTES:
            continue
        used_bytes += encoded_size
        shots[spec["key"]] = {
            k: spec[k] for k in ("parent_question_id", "region_question_id", "caption", "page", "region", "crop_box")
        }
        shots[spec["key"]]["data_uri"] = data_uri
    return shots


def _personal_image_inputs(
    data: SessionAnalysisData,
    student: StudentReportData,
    shots: dict[str, dict[str, str]],
    paper_context: dict[str, Any] | None,
    data_root: Path | None,
) -> tuple[list[bytes], list[dict[str, Any]]]:
    """有序组织原卷、题图和作答概览；序号与同一次图文请求严格对应。"""
    if data_root is not None:
        from backend.files.page_archive import page_archive_status
        if page_archive_status(data_root, data.session_id)["state"] in {
                "applying", "archived", "restoring"}:
            raise ValueError("答卷页面已压缩归档，请先恢复原图再生成 AI 报告。")
    images: list[bytes] = []
    image_map: list[dict[str, Any]] = []
    total_bytes = 0
    student.material_notes = []

    def append(blob: bytes, *, kind: str, label: str, question_ids: list[str]) -> None:
        nonlocal total_bytes
        for index, existing in enumerate(images):
            if blob == existing and image_map[index]["kind"] == kind:
                image_map[index]["question_ids"] = list(dict.fromkeys(
                    [*image_map[index]["question_ids"], *question_ids]
                ))
                return
        if len(images) >= 48 or total_bytes + len(blob) > _SHOT_BUDGET_BYTES:
            student.material_notes.append(f"{label}未纳入图片分析，不能推断图中细节。")
            return
        images.append(blob)
        total_bytes += len(blob)
        image_map.append({
            "image_number": len(images), "kind": kind,
            "label": label, "question_ids": question_ids,
        })

    lost = [record for record in student.records if record.lost]
    # 两面概览先占位，较大的独立作答图按失分优先顺序保留。
    for page, label in (("front", "正面"), ("back", "反面")):
        raw_path = (paper_context or {}).get(f"{page}_image")
        blob = _crop_region_jpeg(_resolve_page_image(raw_path, data_root), None, max_width=1200) if raw_path else None
        if blob:
            append(blob, kind="student_overview", label=f"学生答卷{label}概览",
                   question_ids=[r.question_id for r in student.records])
        else:
            student.material_notes.append(f"缺少答卷{label}概览。")

    for key, shot in shots.items():
        parent = shot.get("parent_question_id") or key
        region_id = shot.get("region_question_id") or parent
        region_coordinates = question_id_coordinates(region_id)
        question_ids = [
            record.question_id for record in student.records
            if record.question_id == region_id or (
                region_coordinates is not None and (
                    question_id_coordinates(record.question_id) == region_coordinates
                    or (region_coordinates[1] is None and parent_question_id(record.question_id) == parent)
                )
            )
        ]
        append(
            base64.b64decode(shot["data_uri"].split(",", 1)[1]),
            kind="student_work", label=f"{_question_display_label(region_id)}学生作答原图",
            question_ids=question_ids,
        )
    photographed = {qid for entry in image_map if entry["kind"] == "student_work" for qid in entry["question_ids"]}
    missing = [record.question_id for record in lost if record.question_id not in photographed]
    if missing:
        student.material_notes.append("缺少可定位到题位的作答详图：" + "、".join(missing))
    info_by_qid = {info.question_id: info for info in data.questions}
    for record in lost:
        info = info_by_qid.get(record.question_id)
        if info is None:
            continue
        stem = info.question_text.strip()
        needs_figure = not stem or re.search(
            r"\[图(?:片)?\]|如图|下[列面]?图|图[中示象像形]|图\s*[①②③1-9]|所示|见图", stem)
        if not needs_figure:
            continue
        figures = [blob for role, blob in info.reference_images if role == "question"]
        for blob in figures:
            append(blob, kind="reference_question",
                   label=f"{_question_display_label(record.question_id)}题图",
                   question_ids=[record.question_id])
        if not figures:
            student.material_notes.append(f"{record.question_id}缺少题图或完整文字，只依据已有作答反馈。")
    return images, image_map


def load_session_regions(
    repositories: GradingRepositoryAccess,
    session_id: int,
    *,
    data_root: Path | None,
) -> list[dict[str, Any]]:
    try:
        return answer_regions_with_template_source_sizes(
            repositories,
            int(session_id),
            data_root=data_root,
        )
    except Exception as exc:
        logging.getLogger(__name__).warning(
            "optional operation unavailable: load_session_regions (%s)", type(exc).__name__,
        )
        return []


# ---------------------------------------------------------------------------
# HTML 渲染（版面结构与视觉按已确认原型，自包含、截图 base64 内嵌）
# ---------------------------------------------------------------------------

# 学生与家长个人报告：第1屏成绩与班内位置 → 第2屏本次错题快览 →
# 第3屏本学期长期薄弱点 → 第4屏重点题型共性卡点 → 打印专用失分题详解。
_PERSONAL_CSS = """
:root{--ink:#1f2d3d;--muted:#64748b;--line:#e2e8f0;--bg:#f4f6f9;--card:#fff;
--good:#2f855a;--good-soft:#eaf6ef;--warn:#b7791f;--warn-soft:#fdf4e3;
--bad:#c0392b;--bad-soft:#fbeceb;--gray:#8a97a8;--gray-soft:#eef2f6;--accent:#2b6cb0;--accent-soft:#edf4fc}
*{box-sizing:border-box;margin:0;padding:0}
body{font-family:"PingFang SC","Microsoft YaHei UI","Microsoft YaHei",sans-serif;
color:var(--ink);background:var(--bg);line-height:1.65;font-size:15px;
font-variant-numeric:tabular-nums}
.page{max-width:560px;margin:0 auto;padding:12px 10px 36px}
@media(min-width:700px){.page{max-width:680px;padding:18px 14px 40px}}
.card{background:var(--card);border:1px solid #e9eef5;border-radius:12px;
box-shadow:0 1px 2px rgba(31,45,61,.04);padding:16px 15px;margin-bottom:12px}
.v2-card-head{display:flex;align-items:baseline;justify-content:space-between;gap:8px;margin-bottom:10px;flex-wrap:wrap}
h2{font-size:16px;font-weight:700;margin-bottom:10px}
.v2-card-head h2{margin-bottom:0}
.v2-sub{font-size:12px;color:var(--muted)}
.v2-tag-ai{font-size:11px;font-weight:500;color:var(--warn);background:var(--warn-soft);
border:1px solid #ecd9b0;border-radius:999px;padding:1px 8px;white-space:nowrap}
.note{font-size:12px;color:var(--muted)}
.meta{font-size:12px;color:var(--muted)}
.review-banner{background:var(--warn-soft);color:var(--warn);border-radius:8px;
padding:8px 12px;font-size:13px;margin-bottom:10px}
.v2-top-row{display:flex;align-items:center;justify-content:space-between;gap:10px;margin:4px 0 10px}
.name{font-size:21px;font-weight:800;line-height:1.2;min-width:0}
.v2-score-wrap{display:flex;align-items:baseline;gap:3px;flex:none}
.v2-score-big{font-size:38px;font-weight:800;line-height:1;color:var(--ink)}
.v2-score-of{font-size:14px;color:var(--muted)}
.v2-pos-pill{display:inline-flex;align-items:center;gap:6px;font-size:12.5px;font-weight:600;
color:var(--accent);background:var(--accent-soft);border-radius:8px;padding:5px 10px;margin-bottom:10px}
.stat3{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:8px;margin-bottom:10px}
.stat3 .cell{display:flex;flex-direction:column;justify-content:center;min-height:62px;
border:1px solid var(--line);border-radius:10px;padding:7px 6px;text-align:center;min-width:0;background:#fbfcfe}
.stat3 .l{font-size:11.5px;color:var(--muted);white-space:nowrap}
.stat3 .v{font-size:18px;font-weight:800;white-space:nowrap;line-height:1.3;margin-top:2px}
.stat3 .v.up{color:var(--good)} .stat3 .v.down{color:var(--bad)}
.stat3 .v.muted{font-size:14px;font-weight:600;color:var(--gray)}
.stat3 .sub{font-size:11px;color:var(--muted);margin-top:2px;line-height:1.3}
/* 独占整行的10等分班内分布条 */
.pheat{width:100%;margin-top:4px;padding-top:10px;border-top:1px dashed var(--line)}
.pheat-strip{position:relative;display:flex;gap:2px;height:28px;margin:18px 0 18px}
.pheat-cell{position:relative;flex:1;border-radius:4px;display:flex;align-items:center;
justify-content:center;font-size:11px;background:var(--gray-soft);color:var(--gray)}
.pheat-cell.me{outline:2px solid var(--accent);outline-offset:-1px}
.pheat-me{position:absolute;bottom:calc(100% + 4px);left:50%;transform:translateX(-50%);
font-style:normal;font-size:11px;font-weight:700;color:var(--accent);white-space:nowrap}
.pheat-me::after{content:'';position:absolute;top:100%;left:50%;transform:translateX(-50%);
border:3px solid transparent;border-top-color:var(--accent)}
.pheat-mark{position:absolute;top:-4px;bottom:-4px;width:0;z-index:1}
.pheat-mark i{position:absolute;left:-1px;top:0;bottom:0;width:2px;background:var(--gray)}
.pheat-mark.med i{background:var(--warn)}
.pheat-marklb{position:absolute;top:calc(100% + 2px);transform:translateX(-50%);
font-style:normal;font-size:10px;color:var(--muted);white-space:nowrap}
.pheat-ends{display:flex;justify-content:space-between;font-size:10.5px;color:var(--gray)}
.pheat-cap{font-size:11.5px;color:var(--muted);margin-top:2px}
/* 第2屏：本次错题快览 */
.qgrid{display:grid;grid-template-columns:repeat(6,minmax(0,1fr));gap:6px}
@media(min-width:700px){.qgrid{grid-template-columns:repeat(8,minmax(0,1fr))}}
.qcell{border:1px solid var(--line);border-radius:8px;background:#fff;padding:6px 2px 4px;min-height:48px;
text-align:center;cursor:pointer;position:relative;font-family:inherit}
.qcell .qn{display:block;font-size:13px;font-weight:700;line-height:1.25}
.qcell .qs{display:block;font-size:10.5px;color:var(--muted);margin-top:1px}
.teacher-score-change{font-size:11px;font-weight:600;color:var(--accent)}
.qcell .teacher-score-change{display:block;font-size:10px}
.qcell .sym{position:absolute;left:4px;top:3px;font-size:10px;line-height:1}
.qcell .hard{position:absolute;right:3px;top:2px;font-size:9px;color:var(--warn);line-height:1}
.qcell.full{border-color:#bfe3d2;background:var(--good-soft)} .qcell.full .sym{color:var(--good)}
.qcell.part{border-color:#f0d9ab;background:var(--warn-soft)} .qcell.part .sym{color:var(--warn)}
.qcell.zero{border-color:#eec6c0;background:var(--bad-soft)} .qcell.zero .sym{color:var(--bad)}
.qcell.blank{border-style:dashed;background:var(--gray-soft)} .qcell.blank .sym{color:var(--gray)}
.qcell[aria-expanded="true"]{outline:2px solid var(--accent);outline-offset:1px}
.plegend{display:flex;flex-wrap:wrap;gap:6px 10px;margin-top:8px;font-size:11.5px;color:var(--muted)}
.psw{display:inline-flex;align-items:center;gap:4px;color:var(--ink)}
.psw i{width:10px;height:10px;border-radius:3px;flex:none}
.psw.g i{background:var(--good)} .psw.a i{background:var(--warn)}
.psw.r i{background:var(--bad)} .psw.gr i{background:var(--gray-soft);border:1px dashed #aeb8c4}
.pstrength{display:flex;align-items:baseline;gap:7px;margin-top:10px;padding:8px 10px;
background:var(--good-soft);border-radius:8px;font-size:13px;line-height:1.55}
.pstrength-tag{flex:none;font-size:11px;font-weight:700;color:var(--good);background:#fff;
border:1px solid #b7d9c7;border-radius:4px;padding:0 5px}
.v2-list{display:flex;flex-direction:column;gap:10px;margin-top:12px}
.v2-mcard{border:1px solid var(--line);border-radius:10px;padding:11px 12px;background:#fcfdfe}
.v2-mhead{display:flex;align-items:center;gap:6px;flex-wrap:wrap;margin-bottom:6px}
.v2-mtitle{font-size:14px;font-weight:700;color:var(--ink);flex:1 1 auto;min-width:140px}
.v2-peer{font-size:11px;color:var(--muted);background:var(--gray-soft);border-radius:999px;padding:1px 7px;white-space:nowrap}
.v2-mfact{font-size:13.5px;color:var(--ink);line-height:1.55;margin-bottom:6px}
.v2-mact{display:flex;align-items:flex-start;gap:6px;background:var(--accent-soft);border-radius:8px;
padding:7px 9px;font-size:13px;line-height:1.5;color:#1e3a5f}
.v2-msq{flex:none;width:12px;height:12px;border:1.5px solid var(--accent);border-radius:3px;margin-top:4px}
.v2-mhelp{font-size:12.5px;color:var(--muted);margin-top:5px}
.v2-qpills{display:flex;flex-wrap:wrap;gap:6px;margin-top:7px}
.v2-qpill{font:inherit;font-size:12px;min-height:32px;border-radius:999px;padding:3px 10px;
border:1px solid #cbd5e1;background:#fff;color:var(--ink);cursor:pointer;display:inline-flex;align-items:center;gap:4px}
.v2-qpill.part{border-color:#e6c486;background:var(--warn-soft);color:#8a5a14}
.v2-qpill.zero{border-color:#e5b2ab;background:var(--bad-soft);color:var(--bad)}
.v2-qpill.blank{border-style:dashed;background:var(--gray-soft);color:var(--muted)}
.v2-fold{margin-top:10px;border-top:1px solid var(--line);padding-top:8px}
.v2-fold>summary{cursor:pointer;font-size:13px;color:var(--accent);font-weight:500;min-height:36px;
display:flex;align-items:center;list-style:none}
.v2-fold>summary::before{content:'▸';margin-right:6px;font-size:12px}
.v2-fold[open]>summary::before{content:'▾'}
.v2-fold-body{padding:6px 0 2px;display:flex;flex-direction:column;gap:8px}
.v2-mini-row{display:flex;align-items:center;justify-content:space-between;gap:8px;font-size:13px;
padding:6px 8px;border:1px solid var(--line);border-radius:8px;background:#fff}
.v2-mini-note{font-size:12px;color:var(--muted);background:#f8fafc;border-radius:8px;padding:7px 10px;line-height:1.5}
.pmissed{display:inline-block;font-size:11px;color:var(--bad);font-weight:500;
border:1px solid #e5b2ab;background:var(--bad-soft);border-radius:999px;padding:0 7px;white-space:nowrap}
.dgreen{background:var(--good-soft);border:1px solid #bfe3d2;border-radius:10px;
padding:12px 14px;color:var(--good);font-size:14px;margin-top:10px}
/* 共享题目详情抽屉：手机底部弹出，桌面右侧滑出 */
html.psheet-lock,html.psheet-lock body{overflow:hidden}
.psheet-backdrop{position:fixed;inset:0;background:rgba(20,28,36,.45);z-index:900}
.psheet{position:fixed;z-index:901;background:#fff;display:flex;flex-direction:column}
.psheet[hidden],.psheet-backdrop[hidden]{display:none!important}
@media screen and (max-width:560px){
.psheet{left:0;right:0;bottom:0;height:88vh;border-radius:14px 14px 0 0;
box-shadow:0 -6px 28px rgba(0,0,0,.28)}
.psheet-head{border-radius:14px 14px 0 0}}
@media screen and (min-width:561px){
.psheet{top:0;right:0;bottom:0;width:500px;box-shadow:-6px 0 28px rgba(0,0,0,.2)}}
.psheet-head{display:flex;align-items:center;flex-wrap:wrap;gap:6px;flex:none;
padding:10px 12px;border-bottom:1px solid var(--line);background:#fff}
.psheet-title{flex:1 1 auto;font-size:15px;font-weight:700;min-width:0}
.psheet-pos{font-size:13px;color:var(--muted);white-space:nowrap}
.psheet-nav,.psheet-close{font:inherit;font-size:13px;min-height:40px;padding:4px 10px;
border:1px solid var(--line);border-radius:8px;background:#fff;color:var(--ink);cursor:pointer}
.psheet-nav[disabled]{opacity:.35;cursor:default}
.psheet-close{color:var(--accent)}
.psheet-body{flex:1 1 auto;overflow-x:hidden;overflow-y:auto;padding:14px;min-height:0;
-webkit-overflow-scrolling:touch}
.psheet .qdetail-box{border:0;background:transparent;padding:0}
.psheet .qmore-btn{display:none}
.qdetail-box{border:1px solid var(--line);border-radius:10px;padding:14px 16px;background:#fcfdfe}
.qdetail-box .qd-head{font-size:14px;font-weight:700}
.qdetail-box .pt-tag{display:inline-block;background:var(--gray-soft);border-radius:6px;
padding:0 7px;margin:2px 4px 2px 0;font-size:12px;color:var(--ink)}
.qd-fb{font-size:13.5px;margin-top:8px;background:var(--accent-soft);padding:8px 10px;border-radius:8px}
.errline{font-size:12.5px;color:var(--warn);margin-top:5px}
.qmore-btn{margin-top:10px;border:1px solid var(--accent);color:var(--accent);background:#fff;
border-radius:8px;padding:5px 14px;min-height:44px;font-size:14px;cursor:pointer;font-family:inherit}
.qmore{margin-top:10px;border-top:1px dashed var(--line);padding-top:10px}
/* 共用题干/截图/错误定位框/参考解法 */
.stem{white-space:normal;overflow-wrap:anywhere;font-size:13.5px;color:var(--ink)}
.stem table{border-collapse:collapse;width:100%;margin:8px 0}
.stem td,.stem th{border:1px solid #cbd5e1;padding:4px 7px;text-align:center}
.reference-figures{display:flex;flex-wrap:wrap;gap:12px;margin:8px 0}
.reference-figures img{max-width:100%;max-height:170px;object-fit:contain}
.shot{border:1px solid var(--line);border-radius:8px;padding:7px;margin:8px 0 2px;background:#fcfcfd}
.shot img,.shot svg{max-width:100%;display:block;margin:0 auto;border-radius:4px}
.shot svg{height:auto}
.shot .cap{font-size:11.5px;color:var(--muted);margin-top:5px;text-align:center}
.shot-frame{position:relative;display:inline-block;max-width:100%;line-height:0}
.step-box{position:absolute;border:2px solid;border-radius:4px;pointer-events:none}
.step-box b{position:absolute;left:-2px;top:-1.55em;max-width:170px;overflow:hidden;
text-overflow:ellipsis;white-space:nowrap;font-size:10.5px;font-weight:700;line-height:1.4;
padding:0 5px;border-radius:4px 4px 4px 0;color:#fff;box-shadow:0 1px 2px rgba(0,0,0,.15)}
.step-box.pos-below b{top:calc(100% + 2px);border-radius:0 4px 4px 4px}
.step-box.pos-right b{left:auto;right:-2px;border-radius:4px 4px 0 4px}
.step-box.pos-below.pos-right b{border-radius:4px 0 4px 4px}
.step-box.tone-red{border-color:#dc2626;background:rgba(220,38,38,.06)} .step-box.tone-red b{background:#dc2626}
.step-box.tone-orange{border-color:var(--warn);border-style:dashed;background:rgba(183,121,31,.05)} .step-box.tone-orange b{background:var(--warn)}
.steplist{display:flex;flex-direction:column;gap:3px;font-size:12.5px;margin-top:2px}
.steplist .stp{line-height:1.6}
.steplist .stp .mark{font-weight:700}
.steplist .stp.met .mark{color:var(--good)}
.steplist .stp:not(.met) .mark{color:var(--bad)}
.steplist .stp .score{color:var(--muted);white-space:nowrap}
.steplist .stp .note{display:block;color:var(--muted);font-size:12px;padding-left:1.5em}
.question-stem>summary{cursor:pointer;font-size:13px;color:var(--accent)}
.shot-reference{font-size:12.5px;margin-top:8px}
.shot-reference a,.review-link{color:var(--accent)}
.review-link{display:inline-block;font-size:13px;margin-top:4px}
.shot-reference button{border:0;padding:0;background:none;color:var(--accent);font:inherit;cursor:pointer;text-decoration:underline}
.shot-preview{margin-top:8px}
.shot-preview-title{font-size:12px;color:var(--muted);margin-bottom:4px}
.shot-enlarge{display:block;max-width:100%;margin:auto;border:0;padding:0;background:none;cursor:zoom-in}
.shot-enlarge:focus-visible{outline:2px solid var(--accent);outline-offset:4px}
.report-print-only{display:none}
.shot-viewer{max-width:96vw;max-height:96vh;padding:10px;border:1px solid var(--line);border-radius:8px}
.shot-viewer::backdrop{background:rgba(0,0,0,.65)}
.shot-viewer-head{display:flex;justify-content:space-between;align-items:center;gap:10px;margin-bottom:8px;font-size:13px}
.shot-viewer-head button{font:inherit;padding:6px 12px;min-height:40px;border:1px solid var(--line);border-radius:6px;background:#fff;cursor:pointer}
.shot-viewer-scroll{max-width:calc(96vw - 24px);max-height:calc(96vh - 66px);overflow:auto}
.shot-viewer-scroll img{display:block;max-width:none;width:auto;height:auto}
.objective-answers{margin:8px 0}
.question-stem{margin-top:8px}
.question-stem .stem{margin-top:6px}
.kv{display:grid;grid-template-columns:72px minmax(0,1fr);gap:4px 8px;font-size:13px;margin:8px 0}
.kv dt{color:var(--muted)} .kv dd{min-width:0;white-space:pre-wrap;overflow-wrap:anywhere}
.kv dd b.ans{color:var(--good)}
.compact-analysis{font-size:13.5px;line-height:1.7}
.compact-analysis p{margin:3px 0}
.compact-analysis b{color:#334155}
.feedback,.solution,.revision{margin:8px 0}
.solution{border-left:3px solid #b8cde9;padding:2px 10px;font-size:13px}
.solution ol{margin:4px 0;padding-left:20px}
.compact-analysis details{margin:6px 0;color:#475569}
.compact-analysis summary{cursor:pointer;color:var(--accent)}
.aidraft{margin-top:8px;background:var(--warn-soft);border:1px dashed #f5d08c;border-radius:8px;
padding:9px 12px;font-size:13px}
.aidraft .cap{font-size:11.5px;color:var(--warn);font-weight:700;margin-bottom:4px}
.aidraft p+p{margin-top:6px}
.qm{display:inline-block;max-width:100%;vertical-align:baseline;padding:2px 1px}
.qm-display{display:block;text-align:center;margin:8px 0}
.qm-error{color:#9a3412}
.katex{font-size:1.03em}
.stem,.kv dd,.compact-analysis p{overflow-x:auto;overflow-y:hidden;overflow-wrap:anywhere}
details.appendix summary{cursor:pointer;font-size:13px;color:var(--accent)}
@media screen and (prefers-reduced-motion:no-preference){
 :where(button,summary,a[href]){transition:background-color 100ms ease-out,color 100ms ease-out,box-shadow 100ms ease-out}
 @supports (transition-behavior:allow-discrete){
  .psheet,.psheet-backdrop{--report-disclosure-duration:160ms;
  transition:display var(--report-disclosure-duration) allow-discrete,
  opacity var(--report-disclosure-duration) ease-out,translate var(--report-disclosure-duration) cubic-bezier(.2,.8,.2,1)}
  .psheet{--report-disclosure-duration:220ms;--report-sheet-offset:100% 0;translate:0 0}
  .psheet[hidden],.psheet-backdrop[hidden]{--report-disclosure-duration:100ms;interactivity:inert}
  .psheet-backdrop[hidden]{opacity:0}
  .psheet[hidden]{translate:var(--report-sheet-offset)}
  @starting-style{
   .psheet-backdrop:not([hidden]){opacity:0}
   .psheet:not([hidden]){translate:var(--report-sheet-offset)}
  }
  @media (max-width:560px){.psheet{--report-sheet-offset:0 100%}}
 }
}
.qcard{border:1px solid var(--line);border-left:4px solid var(--bad);border-radius:10px;
padding:14px 16px;margin:12px 0}
.qcard .head{display:flex;justify-content:space-between;align-items:baseline;flex-wrap:wrap;
gap:6px;margin-bottom:8px}
.qcard .head b{font-size:14.5px}
.qcard .score{font-size:13px;color:var(--bad);font-weight:700}
.qpart+.qpart{border-top:1px solid var(--line);margin-top:14px;padding-top:14px}
.qpart h3{display:flex;justify-content:space-between;gap:12px;font-size:13px;margin-bottom:8px}
.qpart h3 span{color:var(--muted);font-weight:400}
footer{font-size:11.5px;color:var(--muted);padding:6px 4px;line-height:1.7;text-align:center}
@media screen and (max-width:360px){.qgrid{grid-template-columns:repeat(5,minmax(0,1fr))}}
@page{size:A4;margin:13mm 14mm}
@media print{
 body{background:#fff}
 .page{max-width:none;padding:0}
 .card{box-shadow:none;border:1px solid var(--line);border-radius:0;padding:16px 18px;margin-bottom:12px}
 details:not([open])>*:not(summary){display:block}
 #qpanel,.psheet,.psheet-backdrop,.shot-viewer{display:none!important}
 .report-print-only{display:block}
 .qcell{outline:none!important}
 .shot img,.shot svg{max-height:95mm;width:auto;object-fit:contain}
 .shot-reference{display:none}
 .qcard.objective{padding:8px 12px;margin:8px 0}
 .qcard.objective .head{margin-bottom:4px}
 .qcard.objective .qpart+.qpart{margin-top:8px;padding-top:8px}
 .qcard.objective .shot{padding:5px;margin-top:6px}
 .question-stem>summary{display:none}
 .pheat,.pheat-cell,.pheat-mark i,.psw i{-webkit-print-color-adjust:exact;print-color-adjust:exact}
 .qpart,.shot,.v2-mcard,.v2-wcard,.v2-ccard,.qgrid,footer{break-inside:avoid}
 .card h2,.qcard .head,.qpart h3{break-after:avoid}
 p,dd,li{orphans:3;widows:3}
}
"""

# 题号方格 / 问题卡题号 / 肖像题号 → 共享题目详情抽屉；作答截图大图盖在抽屉上。
_PERSONAL_GRID_JS = """
(function(){
  function renderMath(root){
    root.querySelectorAll('.qm[data-latex]').forEach(function(el){
      try{ katex.render(el.dataset.latex, el, {throwOnError:true, output:'htmlAndMathml', displayMode:el.dataset.display === 'true'}); }
      catch(e){ el.classList.add('qm-error'); el.title='公式格式需核对，已保留原文'; }
    });
  }
  function hydrateShots(root){
    if(!root) return;
    root.querySelectorAll('[data-shot-group]').forEach(function(slot){
      if(slot.dataset.loaded) return;
      var source = document.getElementById(slot.dataset.shotGroup);
      if(!source) return;
      Array.from(source.childNodes).forEach(function(node){slot.appendChild(node.cloneNode(true));});
      slot.querySelectorAll('img[data-src]').forEach(function(img){
        img.src = img.dataset.src;
        img.removeAttribute('data-src');
      });
      slot.dataset.loaded = 'true';
    });
  }
  var viewer = document.getElementById('report-shot-viewer');
  document.addEventListener('click', function(e){
    var shot = e.target.closest('.shot-enlarge');
    if(shot && viewer){
      var frame = shot.querySelector('.shot-frame');
      var target = frame || shot.querySelector('img,svg');
      var enlarged = target.cloneNode(true);
      viewer.querySelector('.shot-viewer-scroll').replaceChildren(enlarged);
      viewer.showModal();
    }
    if(e.target.closest('[data-close-shot]') && viewer) viewer.close();
  });
  if(viewer) viewer.addEventListener('click',function(e){if(e.target===viewer) viewer.close();});
  var panel = document.getElementById('qpanel');
  if (!panel) return;
  var $ = function(s, r){ return (r || document).querySelector(s); };
  var $$ = function(s, r){ return Array.prototype.slice.call((r || document).querySelectorAll(s)); };
  function el(tag, cls, text){
    var n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text != null) n.textContent = text;
    return n;
  }
  var backdrop = el('div', 'psheet-backdrop'); backdrop.hidden = true;
  var sheet = el('div', 'psheet'); sheet.hidden = true;
  sheet.setAttribute('role', 'dialog');
  sheet.setAttribute('aria-modal', 'true');
  var head = el('div', 'psheet-head');
  var title = el('div', 'psheet-title');
  title.id = 'psheet-title';
  sheet.setAttribute('aria-labelledby', title.id);
  var pos = el('div', 'psheet-pos');
  var prev = el('button', 'psheet-nav', '‹ 上一题'); prev.type = 'button';
  var next = el('button', 'psheet-nav', '下一题 ›'); next.type = 'button';
  var close = el('button', 'psheet-close', '关闭'); close.type = 'button';
  head.append(title, pos, prev, next, close);
  var body = el('div', 'psheet-body');
  body.appendChild(panel);
  sheet.append(head, body);
  document.body.append(backdrop, sheet);
  var ctx = [], idx = 0, open = false, savedY = 0, opener = null;
  var cells = function(){ return $$('.qcell'); };
  function cellFor(q){
    return cells().filter(function(x){ return x.dataset.q === q; })[0]
      || cells().filter(function(x){ return q && x.dataset.q.indexOf(q + '(') === 0; })[0];
  }
  function renderCur(){
    var q = ctx[idx];
    var btn = cellFor(q);
    var qid = btn ? btn.dataset.q : q;
    var tpl = $$('template[data-q]').filter(function(t){ return t.dataset.q === qid; })[0]
      || $$('template[data-q]').filter(function(t){ return t.dataset.q === q; })[0];
    panel.innerHTML = '';
    if (tpl) panel.appendChild(tpl.content.cloneNode(true));
    panel.hidden = false;
    var more = panel.querySelector('.qmore');
    if (more) {
      more.hidden = false;
      more.querySelectorAll('details').forEach(function(d){ d.open = true; });
    }
    renderMath(panel);
    hydrateShots(panel);
    cells().forEach(function(b){
      b.setAttribute('aria-expanded', b === btn ? 'true' : 'false');
    });
    var qn = btn && btn.querySelector('.qn') ? btn.querySelector('.qn').textContent.trim() : q;
    var qs = btn && btn.querySelector('.qs') ? btn.querySelector('.qs').textContent.trim() : '';
    title.textContent = '第' + qn + '题' + (qs ? ' · ' + qs : '');
    pos.textContent = (idx + 1) + ' / ' + ctx.length;
    prev.disabled = idx <= 0;
    next.disabled = idx >= ctx.length - 1;
    body.scrollTop = 0;
  }
  function openSheet(q, ids, trigger){
    ctx = ids && ids.length ? ids.slice() : [q];
    var i = ctx.indexOf(q);
    idx = i < 0 ? 0 : i;
    if (!open) {
      open = true;
      opener = trigger;
      savedY = window.scrollY;
      backdrop.hidden = false;
      sheet.hidden = false;
      document.documentElement.classList.add('psheet-lock');
      close.focus({preventScroll:true});
    }
    renderCur();
  }
  function closeSheet(){
    if (!open) return;
    open = false;
    backdrop.hidden = true;
    sheet.hidden = true;
    document.documentElement.classList.remove('psheet-lock');
    cells().forEach(function(b){ b.setAttribute('aria-expanded', 'false'); });
    window.scrollTo(0, savedY);
    if (opener && opener.isConnected) opener.focus({preventScroll:true});
    opener = null;
  }
  document.addEventListener('click', function(e){
    if (e.target.closest && e.target.closest('#report-shot-viewer')) return;
    var cell = e.target.closest && e.target.closest('.qcell');
    var openQ = e.target.closest && e.target.closest('[data-open-q]');
    if (!cell && !openQ) return;
    e.preventDefault();
    e.stopPropagation();
    if (cell) {
      openSheet(cell.dataset.q, cells().map(function(b){ return b.dataset.q; }), cell);
    } else {
      var q = openQ.dataset.openQ;
      var ids = openQ.dataset.openCtx
        ? openQ.dataset.openCtx.split(',').filter(Boolean) : null;
      if (!ids || !ids.length) {
        var wrap = openQ.parentElement;
        ids = wrap ? $$('[data-open-q]', wrap).map(function(b){ return b.dataset.openQ; }) : [];
      }
      if (!ids.length || ids.indexOf(q) < 0) ids = [q];
      openSheet(q, ids, openQ);
    }
  }, true);
  prev.addEventListener('click', function(){ if (idx > 0) { idx--; renderCur(); } });
  next.addEventListener('click', function(){ if (idx < ctx.length - 1) { idx++; renderCur(); } });
  close.addEventListener('click', closeSheet);
  backdrop.addEventListener('click', closeSheet);
  document.addEventListener('keydown', function(e){
    if (!open) return;
    if (document.querySelector('#report-shot-viewer[open]')) return;
    if (e.key === 'Tab') {
      var controls = $$('button:not(:disabled),a[href],summary,[tabindex="0"]', sheet)
        .filter(function(control){ return control.getClientRects().length; });
      var first = controls[0], last = controls[controls.length - 1];
      if (first && e.shiftKey && (document.activeElement === first || !sheet.contains(document.activeElement))) { last.focus(); e.preventDefault(); }
      else if (last && !e.shiftKey && (document.activeElement === last || !sheet.contains(document.activeElement))) { first.focus(); e.preventDefault(); }
    }
    if (e.key === 'Escape') { closeSheet(); e.preventDefault(); return; }
    if (e.key === 'ArrowLeft' && idx > 0) { idx--; renderCur(); e.preventDefault(); }
    if (e.key === 'ArrowRight' && idx < ctx.length - 1) { idx++; renderCur(); e.preventDefault(); }
  });
})();
"""

_PERSONAL_PRINT_JS = """
(function(){
  var states = null;
  function expand(){
    if(states !== null) return;
    states = Array.from(document.querySelectorAll('details')).map(function(el){
      var state = [el, el.open]; el.open = true; return state;
    });
  }
  function restore(){
    if(states === null) return;
    states.forEach(function(state){state[0].open = state[1];});
    states = null;
  }
  window.addEventListener('beforeprint', expand);
  window.addEventListener('afterprint', restore);
  window.matchMedia('print').addEventListener('change', function(e){e.matches ? expand() : restore();});
})();
"""

_PERSONAL_KATEX_JS = """
document.querySelectorAll('.qm[data-latex]').forEach(el => {
  try { katex.render(el.dataset.latex, el, {throwOnError:true, output:'htmlAndMathml', displayMode:el.dataset.display === 'true'}); }
  catch (_) { el.classList.add('qm-error'); el.title = '公式格式需核对，已保留原文'; }
});
// 收起的附录不会触发浏览器加载所需字体；打印展开时再加载会丢失变量字母。
if(document.fonts){
  document.fonts.forEach(function(font){
    if(font.family.indexOf('KaTeX_') === 0) font.load().catch(function(){});
  });
}
"""


def _narrative_items(narrative: dict[str, Any] | None, key: str) -> list[Any]:
    if not isinstance(narrative, dict):
        return []
    value = narrative.get(key)
    return value if isinstance(value, list) else []


def _narrative_text(value: object) -> str:
    return str(value or "").strip()


_REPORT_SCORE_DISPUTE = re.compile(
    r"(?:请[与和]?|待|需(?:要)?|须|建议|交由|由|找|联系)\s*(?:任课)?(?:教师|老师)"
    r"\s*(?:先|进一步|重新|再(?:次)?|人工)?\s*(?:核对|复核|核查|核实|确认)"
    r"|(?:教师|老师)\s*(?:仍|还)?需(?:要)?\s*(?:进一步|重新|再)?(?:核对|复核|核查|核实|确认)"
    r"|(?:AI|模型|系统|阅卷)\s*(?:有|可能|疑似)?\s*(?:误判|错判|误扣)"
    r"|(?:教师|老师)(?:已|经)?复核(?:改分|调整分数)"
    r"|(?:评分|判分|批改|扣分|给分)(?:理由|依据|记录|结果)?(?:存疑|有误|有疑点|有争议)"
    r"|(?:评分|判分|批改|扣分|给分)(?:理由|依据|记录|结果)?(?:与|和)(?:原卷|卷面|实际作答)"
    r".{0,8}(?:冲突|矛盾|不符|不一致)",
    re.IGNORECASE,
)
_REPORT_PENDING_CHECK = re.compile(
    r"(?:待|有待)(?:进一步|人工)?(?:核对|复核|核查|核实|确认)"
    r"|(?:请|仍?需(?:要)?|须|建议)(?:先|再|进一步)?(?:口述|当面|结合原卷)(?:核对|核实|确认)"
    r"|(?:请|仍?需(?:要)?|须|建议)(?:先|再|进一步)?(?:核对|复核|核实)(?:原卷|得分|扣分|成绩|未作答原因)"
    r"|(?:原因|情况|依据)(?:尚|还|仍)?(?:不明|不详|无法确认|需确认)"
)
_REPORT_BLANK_REASON = re.compile(
    r"(未作答|未完成|空白|漏答)(?:的)?原因(?:还|仍)?"
    r"(?:待(?:进一步|人工)?(?:核对|核查|核实|确认)|不明|不详|无法确认)"
)


def _personal_report_text(text: str) -> str:
    """兼容旧 AI 文案，保留可读的作答事实，略去待办和评分争议。"""
    if not (_REPORT_SCORE_DISPUTE.search(text) or _REPORT_PENDING_CHECK.search(text)):
        return text
    parts = re.split(r"([。！？；\n])", text)
    kept = []
    for index in range(0, len(parts), 2):
        sentence = parts[index]
        if _REPORT_SCORE_DISPUTE.search(sentence):
            continue
        sentence = _REPORT_BLANK_REASON.sub(r"\1", sentence)
        sentence = "，".join(
            clause for clause in sentence.split("，") if not _REPORT_PENDING_CHECK.search(clause)
        ).strip(" ，：:、")
        if sentence:
            punctuation = parts[index + 1] if index + 1 < len(parts) else ""
            kept.append(sentence + punctuation)
    return "".join(kept)


def personal_report_narrative(narrative: dict[str, Any]) -> dict[str, Any]:
    """返回学生报告使用的内容，不改写已保存的旧报告。"""
    def clean(value: Any) -> Any:
        if isinstance(value, dict):
            return {key: clean(item) for key, item in value.items() if key != "review_note"}
        if isinstance(value, list):
            return [clean(item) for item in value]
        if isinstance(value, str):
            return _personal_report_text(value)
        return value

    return clean(narrative)


def _knowledge_rows(
    backfill: dict[str, list[dict[str, str]]],
    records: list[StudentQuestionRecord],
) -> list[dict[str, Any]]:
    """按题库知识点标签聚合得分率；无标签数据时返回空，渲染层省略该板块。"""
    buckets: dict[str, dict[str, Any]] = {}
    for record in records:
        if record.max_score <= 0:
            continue
        entries = backfill.get(record.question_id)
        if entries is None:
            entries = backfill.get(parent_question_id(record.question_id))
        for entry in entries or []:
            path = str(entry.get("path") or "").strip()
            if not path:
                continue
            bucket = buckets.setdefault(
                path,
                {
                    "label": str(entry.get("label") or "").strip() or "未命名知识点",
                    "score": 0.0,
                    "full": 0.0,
                },
            )
            bucket["score"] += min(record.score, record.max_score)
            bucket["full"] += record.max_score
    rows = []
    for bucket in buckets.values():
        full = float(bucket["full"])
        rows.append(
            {
                "label": bucket["label"],
                "rate": (float(bucket["score"]) / full) if full > 0 else None,
            }
        )
    rows.sort(key=lambda row: (row["rate"] is None, row["rate"] or 0))
    return rows


def _personal_knowledge_view(data: SessionAnalysisData, student: StudentReportData) -> dict[str, Any]:
    from question_bank.question_types import is_type_key

    snapshot = data.knowledge_structure
    target_kind = snapshot.get('target_kind') or 'skill'
    type_mode = target_kind == 'type'
    catalog = {str(item['knowledge_key']): item for item in snapshot.get('catalog', [])}
    nodes: dict[str, dict[str, Any]] = {}
    for record in student.records:
        entries = data.knowledge_backfill.get(record.question_id)
        if entries is None:
            entries = data.knowledge_backfill.get(parent_question_id(record.question_id), [])
        for entry in entries:
            key = str(entry.get('stable_key') or entry.get('path') or '')
            if not key or record.max_score <= 0:
                continue
            item = catalog.get(key, {})
            path = str(item.get('knowledge_point') or entry.get('path') or entry.get('label') or '')
            segments = [part.strip() for part in re.split('[|｜]', path) if part.strip()]
            label = str(entry.get('label') or (segments[-1] if segments else key))
            entry_target_kind = str(entry.get('target_kind') or item.get('target_kind') or target_kind)
            kind = item.get('node_kind') or (
                'type' if is_type_key(key)
                else 'skill' if key.startswith('sk_') or label.startswith('技能') else 'topic')
            if kind not in {'topic', 'skill', 'type'}:
                kind = 'topic'
            if entry_target_kind == 'type' and kind != 'type':
                continue
            if entry_target_kind == 'knowledge' and kind != 'topic':
                continue
            chapter, section, cursor, seen = '', '', item, set()
            parent_references = []
            while cursor and str(cursor.get('knowledge_key')) not in seen:
                seen.add(str(cursor.get('knowledge_key')))
                parent_key = str(cursor.get('knowledge_key'))
                parent_mastery = student.knowledge_mastery.get(parent_key, {})
                if parent_key != key and parent_mastery.get('mastery') is not None:
                    parent_references.append({'label': str(cursor.get('knowledge_point') or parent_key).split('｜')[-1].split('|')[-1],
                                              **{field: parent_mastery.get(field) for field in ('mastery', 'tier', 'interval_low', 'interval_high')}})
                if cursor.get('node_kind') == 'chapter':
                    chapter = str(cursor['knowledge_point']).split('｜')[-1].split('|')[-1]
                elif cursor.get('node_kind') == 'section':
                    section = str(cursor['knowledge_point']).split('｜')[-1].split('|')[-1]
                cursor = catalog.get(str(cursor.get('parent_knowledge_key') or ''), {})
            chapter = chapter or ('｜'.join(segments[:-2]) if len(segments) >= 3 else '本卷题型' if type_mode else '本卷知识与技能')
            section = section or (segments[-2] if len(segments) >= 3 else '')
            mastery = student.knowledge_mastery.get(key, {})
            value = mastery.get('mastery')
            if value is not None and (not isinstance(value, (float, int)) or not math.isfinite(value)):
                value = None
            node = nodes.setdefault(key, {
                'key': key, 'label': re.sub(r'^(?:技能|题型)[·・：:]\s*', '', label), 'kind': kind,
                'chapter': chapter, 'section': section, 'mastery': value,
                'target_kind': entry_target_kind,
                **{field: mastery.get(field) for field in (
                    'interval_low', 'interval_high', 'observation_count', 'full_correct_count', 'recent_trend',
                    'parameter_version', 'reference_difficulty', 'focus_priority', 'reason',
                )},
                'tier': mastery.get('tier') or 'insufficient',
                'parent_references': parent_references,
                'evidence_count': int(mastery.get('evidence_count') or 0),
                'questions': [], 'score': 0.0, 'full': 0.0,
                'step_questions': sorted({str(ref.get('question_id')) for ref in mastery.get('source_question_refs', [])
                                          if int(ref.get('session_id') or 0) == data.session_id
                                          and (ref.get('assessment') or {}).get('granularity') == 'step'}),
            })
            if record.question_id not in {question['id'] for question in node['questions']}:
                node['score'] += min(record.score, record.max_score)
                node['full'] += record.max_score
                node['questions'].append({'id': record.question_id, 'label': _question_display_label(record.question_id),
                                          'score': record.score, 'full': record.max_score, 'lost': record.lost})
    edges = [dict(edge) for edge in snapshot.get('associations', [])
             if edge.get('topic_key') in nodes and edge.get('skill_key') in nodes]
    return {'nodes': list(nodes.values()), 'edges': edges, 'as_of': snapshot.get('as_of') or datetime.now().strftime('%Y-%m-%d %H:%M'),
            'target_kind': target_kind,
            'note': snapshot.get('note') or '当前掌握度暂不可用；以下保留本卷考查范围与得分，不以得分率代替掌握度。'}


def _knowledge_view_html(view: dict[str, Any]) -> str:
    if not view['nodes']:
        return ''
    chapters: dict[str, list[dict[str, Any]]] = {}
    for node in view['nodes']:
        chapters.setdefault(node['chapter'], []).append(node)
    boards = []
    counts = {'good': 0, 'mid': 0, 'low': 0, 'missing': 0}
    bands = {'weak': 'low', 'unsteady': 'mid', 'stable': 'good', 'insufficient': 'missing'}

    def node_html(node):
        value = node['mastery']
        band = bands.get(node.get('tier'), 'missing')
        counts[band] += 1
        percent = '证据不足' if value is None else f'{fmt_num(math.floor(value * 1000) / 10)}%'
        status = {'missing': '证据不足', 'low': '明显薄弱', 'mid': '还不稳', 'good': '较稳定'}[band]
        detail = f'本卷 {fmt_num(node["score"])} / {fmt_num(node["full"])} 分'
        value_label = f'当前掌握度：{status}'
        return (f'<button type="button" class="kn-node kn-{band}" data-key="{esc(node["key"])}" aria-pressed="false">'
                f'<span class="kn-node-top"><span class="kn-name">{esc(node["label"])}</span>'
                f'<strong class="kn-value" title="{value_label}">{percent}</strong></span>'
                f'<span class="kn-node-meta">{esc(node["section"])}<span>{detail}</span></span>'
                f'</button>')

    type_mode = view.get('target_kind') == 'type'
    for chapter, nodes in chapters.items():
        columns = []
        chapter_kinds = {node.get('target_kind') or view.get('target_kind') or 'skill' for node in nodes}
        chapter_type_mode = chapter_kinds == {'type'} or all(node['kind'] == 'type' for node in nodes)
        chapter_knowledge_mode = chapter_kinds == {'knowledge'}
        if chapter_type_mode:
            groups = [('题型 · 考什么', nodes, 'types')]
        elif chapter_knowledge_mode:
            groups = [('知识点 · 学什么', nodes, 'topics')]
        else:
            topics, skills = [n for n in nodes if n['kind'] == 'topic'], [n for n in nodes if n['kind'] == 'skill']
            groups = [('知识点', topics, 'topics'), ('技能点', skills, 'skills')]
            types = [n for n in nodes if n['kind'] == 'type']
            if types:
                groups.append(('题型 · 考什么', types, 'types'))
        for title, group, kind in groups:
            columns.append(f'<div class="kn-column kn-{kind}"><h4>{title}<span>{len(group)} 项</span></h4>'
                           + (''.join(node_html(node) for node in group) or '<p class="kn-empty">本卷暂无直接考查记录</p>') + '</div>')
        boards.append(f'<div class="kn-chapter"><h3>{esc(chapter)}</h3>'
                      f'<div class="kn-board{" is-types" if chapter_type_mode or chapter_knowledge_mode else ""}">'
                      '<svg class="kn-lines" aria-hidden="true"></svg>' + ''.join(columns) + '</div></div>')
    data_json = json.dumps(view, ensure_ascii=False, separators=(',', ':')).replace('<', r'\u003c').replace('>', r'\u003e').replace('&', r'\u0026')
    item_label = {'type': '题型', 'knowledge': '知识点', 'mixed': '训练目标'}.get(view.get('target_kind'), '知识与技能')
    title = f'{item_label}掌握图'
    difficulty_label = '常考难度' if any(node.get('reference_difficulty') is not None for node in view['nodes']) else '参考难度'
    footnote = (f'节点百分比是该目标{difficulty_label}下预计做对的可能性，详情附 80% 把握区间。'
                '“本卷”分数为相关小问的整体得分。')
    help_text = ('点选训练目标，查看本卷表现。' if view.get('target_kind') in {'type', 'knowledge', 'mixed'} else
                 '点选知识点或技能点，查看关联与本卷表现。实线：有同小问依据；虚线：仅同题出现。关联不表示掌握度相同。')
    return (f'<section class="knowledge-map" id="knowledge-map"><div class="kn-heading"><h2>{title}</h2>'
            f'<span class="kn-date">截至 {esc(view["as_of"])}</span></div>'
            f'<p class="kn-intro">{esc(view["note"])}</p>'
            + '<p class="kn-thresholds">档位结合有效失分、最近全对活动和常考难度下的估计。</p>'
            + '<div class="kn-legend">'
            + ''.join(f'<span><i class="kn-dot kn-{band}"></i>{label} <b>{counts[band]} 项</b></span>'
                      for band, label in [('low', '明显薄弱'), ('mid', '还不稳'), ('good', '较稳定'), ('missing', '证据不足')])
            + f'</div><p class="kn-help">{help_text}</p>'
            + ''.join(boards)
            + '<div class="kn-inspector" aria-live="polite"><p>点选上方节点，查看相关题目与证据。</p></div>'
            f'<p class="kn-footnote">{footnote}未达满分的教师复核步骤按未达成计入证据。</p>'
            f'<script type="application/json" class="kn-data">{data_json}</script></section>')


def _ai_block(text: str, *, failed: bool) -> str:
    note = AI_FAILED_NOTE if failed else text
    return (
        '<div class="aidraft">'
        f'<div class="cap">{esc(AI_DISCLAIMER)}</div>{_report_paragraphs(note)}</div>'
    )


def _report_paragraphs(value: object) -> str:
    text = _report_display_text(value)
    # Split prose after recognizing TeX so multiline display math stays whole.
    return ''.join(f'<p>{line}</p>' for line in _report_inline_math(text.strip()).split('<br>') if line.strip())


def _report_inline_math(text: str) -> str:
    """Keep authored TeX intact; convert only explicit linear math notation."""
    explicit = re.compile(r'(?<!\\)(\$\$[\s\S]+?\$\$|\\\[[\s\S]+?\\\]|\\\([\s\S]+?\\\)|\$(?:\\.|[^$])+?\$)')
    math_chars = r'A-Za-z0-9∠△°√∛±²³=＝＋+−－÷×·*/:：.()（）^_≤≥≠⊥∥?\-'
    tokens = re.compile(r'[A-Za-z0-9∠△°√∛±(（][' + math_chars + r']*(?:[ \t]+[' + math_chars + r']+)*')

    def plain(value):
        return esc(value).replace('\n', '<br>')

    def linear(match):
        value = match.group(0)
        # A Chinese explanatory parenthesis immediately after an expression
        # belongs to the prose (e.g. √18（字迹模糊）), not its radicand.
        suffix = '（' if value.endswith('（') else ''
        if suffix:
            value = value[:-1]
        if not re.search(r'[√∛∠△°=＝÷×⊥∥²³≤≥≠±]', value):
            return plain(value + suffix)
        tex = _report_linear_tex(value)
        return (report_math_span(tex, value) if tex else plain(value)) + plain(suffix)

    result, end = [], 0
    for match in explicit.finditer(text):
        # Escape prose before substituting formulas, never regex over HTML.
        preceding, cursor = text[end:match.start()], 0
        for token in tokens.finditer(preceding):
            result.extend((plain(preceding[cursor:token.start()]), linear(token)))
            cursor = token.end()
        result.append(plain(preceding[cursor:]))
        authored = match.group(0)
        width = 1 if authored.startswith('$') and not authored.startswith('$$') else 2
        result.append(report_math_span(authored[width:-width], authored,
                                       display=authored.startswith(('$$', r'\['))))
        end = match.end()
    remaining, cursor = text[end:], 0
    for token in tokens.finditer(remaining):
        result.extend((plain(remaining[cursor:token.start()]), linear(token)))
        cursor = token.end()
    result.append(plain(remaining[cursor:]))
    return ''.join(result)


def _report_linear_tex(value: str) -> str | None:
    """Parse grouping/root boundaries without calculating or simplifying answers.

    Parenthesized denominators are explicit; ambiguous a/bc remains a/bc.
    A bare digit before √ is a coefficient. Root indices come from native
    Word math, authored TeX, or the unambiguous ∛ character.
    """
    source = value.translate(str.maketrans({'＝':'=', '＋':'+', '－':'-', '−':'-', '（':'(', '）':')', '：':':'}))
    symbols = {'∠':r'\angle ', '△':r'\triangle ', '°':r'^{\circ}',
               '÷':r'\div ', '×':r'\times ', '·':r'\cdot ', '⊥':r'\perp ', '∥':r'\parallel ',
               '²':'^{2}', '³':'^{3}', '±':r'\pm ', '≤':r'\leq ', '≥':r'\geq ', '≠':r'\neq '}

    def atom(pos, depth):
        if depth > 24 or pos >= len(source):
            raise ValueError('incomplete formula')
        start, char = pos, source[pos]
        if char == '(':
            inner, pos = expression(pos + 1, depth + 1, True)
            if pos >= len(source) or source[pos] != ')':
                raise ValueError('unbalanced formula')
            return '(' + inner + ')', inner, pos + 1
        if char in '√∛':
            wrapped, bare, pos = atom(pos + 1, depth + 1)
            tex = (r'\sqrt[3]{' if char == '∛' else r'\sqrt{') + bare + '}'
            return tex, tex, pos
        if char.isdigit():
            match = re.match(r'\d+(?:\.\d+)?', source[pos:])
            pos += len(match.group(0))
        elif char.isalpha():
            match = re.match(r'[A-Za-z]+', source[pos:])
            if not match:
                raise ValueError('unknown atom')
            pos += len(match.group(0))
        else:
            raise ValueError('unknown atom')
        text = source[start:pos]
        if pos < len(source) and source[pos] == '°':
            text += symbols['°']
            pos += 1
        return text, text, pos

    def expression(pos, depth, nested=False):
        parts = []
        while pos < len(source):
            char = source[pos]
            if char == ')':
                if nested:
                    break
                raise ValueError('unbalanced formula')
            # ``str.isalnum()`` also matches superscript characters such as
            # ²/³, but those are operators handled by ``symbols`` below and
            # cannot be consumed by the ASCII digit/letter regexes in atom().
            if ('0' <= char <= '9' or 'A' <= char <= 'Z' or
                    'a' <= char <= 'z' or char in '(√∛'):
                wrapped, bare, pos = atom(pos, depth)
                if pos < len(source) and source[pos] == '/':
                    denominator_start = pos + 1
                    try:
                        dw, db, after = atom(denominator_start, depth)
                    except ValueError:
                        parts.append(wrapped)
                        continue
                    explicit_denominator = source[denominator_start] == '(' or source[denominator_start] in '√∛'
                    simple_denominator = len(db) == 1 or db.replace('.', '').isdigit()
                    adjacent = after < len(source) and (source[after].isalnum() or source[after] in '(√∛')
                    if explicit_denominator or (simple_denominator and not adjacent):
                        wrapped = r'\frac{' + bare + '}{' + db + '}'
                        pos = after
                parts.append(wrapped)
            else:
                parts.append(symbols.get(char, char))
                pos += 1
        return ''.join(parts), pos
    try:
        return expression(0, 0)[0]
    except (ValueError, RecursionError):
        return None


def _report_display_text(value: object) -> str:
    return re.sub(
        r"\bQ\d+(?:\s*\(P?\d+\))?",
        lambda match: _question_display_label(match.group(0)),
        str(value or ""), flags=re.IGNORECASE,
    )


def _question_analysis_html(item: dict[str, Any] | None, *, include_feedback: bool = True) -> str:
    if not item:
        return _ai_block("", failed=True)
    feedback = (_narrative_text(item.get("feedback")) or "\n".join(dict.fromkeys(
        text for key in ("observation", "possible_cause", "analysis")
        if (text := _narrative_text(item.get(key)))
    ))) if include_feedback else ""
    body = f'<div class="feedback"><b>本题反馈</b>{_report_paragraphs(feedback)}</div>' if feedback else ""
    steps = _narrative_items(item, "solution_steps")
    if steps:
        label = "参考解法" if item.get("solution_source") == "reference" else "AI 参考解法"
        body += f'<div class="solution"><b>{label}</b><ol>' + "".join(
            f'<li>{_report_paragraphs(step)}</li>' for step in steps if isinstance(step, str) and step.strip()
        ) + '</ol></div>'
        detail = _narrative_text(item.get("full_solution"))
        if detail:
            body += '<details class="solution-detail"><summary>查看完整解法</summary>' + _report_paragraphs(detail) + '</details>'
    # Compatibility for previously generated narratives; keep supporting evidence
    # available without restoring five repetitive rows to the main report.
    if "feedback" not in item:
        details = "\n".join(_narrative_text(item.get(key)) for key in ("evidence", "verification"))
        if details.strip():
            body += '<details><summary>查看分析依据</summary>' + _report_paragraphs(details) + '</details>'
    if not body:
        return _ai_block("", failed=True)
    return (
        '<div class="compact-analysis">' + body + '</div>'
    )


def _report_stem_html(info: QuestionInfo | None, fallback: str) -> str:
    """Render source table cells as cells, instead of model-input pipe text."""
    from question_bank.services.calculation_layout import calculation_html, reflow_calculation_markup

    if info is None or not info.question_markup:
        text = fallback.replace("[图片]", "")
        return calculation_html(({"text": text},), render_text=_report_inline_math) or _report_paragraphs(text)
    from html.parser import HTMLParser

    from question_bank.parsers.paper_markup import INLINE_IMAGE_MARKER

    class StemMarkup(HTMLParser):
        tags = {"p", "div", "br", "table", "thead", "tbody", "tr", "td", "th", "sup", "sub", "b", "strong", "em", "span"}

        def __init__(self):
            super().__init__(convert_charrefs=True)
            self.parts = []
            self.math_stack = []

        def handle_starttag(self, tag, attrs):
            if tag in self.tags:
                spans = "".join(f' {key}="{value}"' for key, value in attrs
                                if tag in {"td", "th"} and key in {"colspan", "rowspan"}
                                and value and value.isdigit())
                latex = dict(attrs).get("data-latex")
                if tag == "span" and latex:
                    spans += f' class="qm" data-latex="{esc(latex)}"'
                if tag != 'br':
                    self.math_stack.append(bool(latex))
                self.parts.append(f"<{tag}{spans}>")

        def handle_endtag(self, tag):
            if tag in self.tags and tag != "br":
                if self.math_stack:
                    self.math_stack.pop()
                self.parts.append(f"</{tag}>")

        def handle_data(self, value):
            if value.strip():
                value = value.replace("[图片]", "")
                self.parts.append(esc(value) if any(self.math_stack) else _report_inline_math(value))

    parser = StemMarkup()
    parser.feed(INLINE_IMAGE_MARKER.sub("", info.question_markup))
    rendered = "".join(parser.parts)
    arranged = reflow_calculation_markup(rendered)
    if arranged == rendered and "<table" not in rendered and "data-latex" not in info.question_markup:
        return calculation_html(({"text": fallback},), render_text=_report_inline_math) or rendered
    return arranged


@lru_cache(maxsize=1)
def _report_knowledge_assets() -> tuple[str, str]:
    root = Path(__file__).resolve().parents[1] / 'report_assets'
    return ((root / 'personal_knowledge.css').read_text(encoding='utf-8'),
            (root / 'personal_knowledge.js').read_text(encoding='utf-8'))


@lru_cache(maxsize=1)
def _report_math_assets() -> str:
    """Embed the same KaTeX engine as the question bank, including offline fonts."""
    from question_bank.services.calculation_layout import CALCULATION_CSS

    root = Path(__file__).resolve().parents[1] / "report_assets" / "katex"
    css = (root / "katex.min.css").read_text(encoding="utf-8")
    def font_source(match):
        font = root / match.group(1)
        return 'src:url(data:font/woff2;base64,' + base64.b64encode(font.read_bytes()).decode() + ') format("woff2")'
    css = re.sub(r'src:url\((fonts/[^)]+\.woff2)\)[^;}]*(?=[;}])', font_source, css)
    js = (root / "katex.min.js").read_text(encoding="utf-8")
    return '<style>' + css + CALCULATION_CSS + '</style><script>' + js.replace('</script', '<\\/script') + '</script>'


def _question_cell_label(question_id: str) -> str:
    """Q14(P8) → 14(8)；Q7 → 7。"""
    coordinates = question_id_coordinates(question_id)
    if coordinates is None:
        return str(question_id)
    parent, part = coordinates
    return f"{parent}({part})" if part is not None else str(parent)


def _report_class_label(class_name: str) -> str:
    name = str(class_name or "").strip() or "未分班"
    return name if "班" in name else f"{name}班"


def _narrative_analysis_index(
    narrative: dict[str, Any] | None,
    info_by_qid: dict[str, QuestionInfo],
) -> dict[str, dict[str, Any]]:
    result: dict[str, dict[str, Any]] = {}
    for item in _narrative_items(narrative, "question_analyses"):
        if not isinstance(item, dict):
            continue
        raw = str(item.get("question_id") or "").strip()
        result[resolve_known_question_id(raw, info_by_qid) or raw] = item
    return result


def _point_question_result(
    student: StudentReportData,
    key: str,
    question: dict[str, Any],
    info_by_qid: dict[str, QuestionInfo],
    session_id: int,
) -> str:
    """步骤观测决定考查点结果；整题失分不推断为每个关联点都未做到。"""
    mastery = student.knowledge_mastery.get(key) or {}
    for ref in mastery.get("source_question_refs") or []:
        if int(ref.get("session_id") or 0) != session_id:
            continue
        raw = str(ref.get("question_id") or "")
        if (resolve_known_question_id(raw, info_by_qid) or raw) != question["id"]:
            continue
        values = _point_observation_values(ref, key)
        if values:
            mean = sum(values) / len(values)
            return "full" if mean == 1 else "zero" if mean == 0 else "part"
    if question["full"] > 0 and question["score"] >= question["full"]:
        return "full"
    return "unknown"


def _point_observation_values(ref: dict[str, Any], key: str) -> list[float]:
    values = []
    for observation in ((ref.get("assessment") or {}).get("point_observations") or []):
        if not isinstance(observation, dict) or observation.get("stable_key") != key:
            continue
        value = observation.get("achieved")
        if isinstance(value, (int, float)) and math.isfinite(value) and 0 <= value <= 1:
            values.append(float(value))
    return values


def _point_recurrence_sessions(
    student: StudentReportData, key: str, session_id: int,
    historical_session_ids: set[int] | None = None,
) -> list[dict[str, str]]:
    """仅明确的历史步骤失分支持考查点复发，并保留考试和题号。"""
    rows: list[dict[str, str]] = []
    mastery = student.knowledge_mastery.get(key) or {}
    for ref in mastery.get("source_question_refs") or []:
        sid = int(ref.get("session_id") or 0)
        if sid == session_id or (historical_session_ids is not None and sid not in historical_session_ids):
            continue
        if any(value < 1 for value in _point_observation_values(ref, key)):
            name = str(ref.get("session_name") or "").strip()
            row = {"session_name": name, "question_id": str(ref.get("question_id") or ""), "pattern": "该考查点有步骤失分证据"}
            if name and row not in rows:
                rows.append(row)
    return rows


def _personal_exam_points(
    view: dict[str, Any],
    student: StudentReportData,
    info_by_qid: dict[str, QuestionInfo],
    session_id: int,
    historical_session_ids: set[int] | None = None,
) -> list[dict[str, Any]]:
    """本次考查点集合：全部 skill/type 节点 + 有未覆盖小题的 topic 节点。"""
    nodes = view.get("nodes") or []
    skill_covered = {
        q["id"] for n in nodes if n.get("kind") in ("skill", "type") for q in n.get("questions") or []
    }
    points = []
    for node in nodes:
        kind = node.get("kind")
        if kind in ("skill", "type"):
            questions = list(node.get("questions") or [])
        elif kind == "topic":
            questions = [
                q for q in node.get("questions") or [] if q["id"] not in skill_covered
            ]
            if not questions:
                continue
        else:
            continue
        results = [
            (q, _point_question_result(student, node["key"], q, info_by_qid, session_id))
            for q in questions
        ]
        syms = [r for _q, r in results]
        if all(s == "full" for s in syms):
            status = "good"
        elif "unknown" in syms:
            status = "unknown"
        elif all(s == "zero" for s in syms):
            status = "bad"
        else:
            status = "mid"
        points.append(
            {
                "key": node["key"],
                "label": node["label"],
                "section": node.get("section") or "",
                "questions": questions,
                "results": results,
                "status": status,
                "recur": _point_recurrence_sessions(student, node["key"], session_id, historical_session_ids),
            }
        )
    # 只关联一个考查点的小问没有步骤观测时，直接按整题得分判定；
    # 关联多个点的题仍保持 unknown，不把整题失分套到每个点。
    targets_by_qid: dict[str, int] = {}
    for p in points:
        for q in p["questions"]:
            targets_by_qid[q["id"]] = targets_by_qid.get(q["id"], 0) + 1
    for p in points:
        results = []
        resolved = False
        for q, r in p["results"]:
            if r == "unknown" and targets_by_qid.get(q["id"]) == 1:
                r = ("full" if q["full"] > 0 and q["score"] >= q["full"]
                     else "zero" if q["score"] == 0 else "part")
                resolved = True
            results.append((q, r))
        if resolved:
            p["results"] = results
            syms = [r for _q, r in results]
            if all(s == "full" for s in syms):
                p["status"] = "good"
            elif "unknown" in syms:
                p["status"] = "unknown"
            elif all(s == "zero" for s in syms):
                p["status"] = "bad"
            else:
                p["status"] = "mid"
    return points


def _points_for_question(points: list[dict[str, Any]], qid: str) -> list[str]:
    labels: list[str] = []
    for p in points:
        if any(q["id"] == qid for q in p["questions"]) and p["label"] not in labels:
            labels.append(p["label"])
    return labels


_CARD_QSEG_RE = re.compile(r"第([0-9０-９、，,和及与\s()（）\-—~～至]+?)题")
_CARD_QGROUP_RE = re.compile(
    r"(\d+)((?:\s*[（(]\s*\d+\s*[）)](?:\s*[-—~～至]\s*[（(]?\s*\d*\s*[）)]?)?)*)"
)
_FULLWIDTH_DIGITS = str.maketrans("０１２３４５６７８９", "0123456789")
_CARD_TYPE_WORDS = {
    "选择题": {"choice", "single_choice", "multiple_choice"},
    "填空题": {"fill_blank", "fill_in_blank"},
}


def _part_numbers(group_text: str) -> list[int]:
    """(2)(6)(7)(8) → [2,6,7,8]；(1)-(4)/(1)至(4) → [1,2,3,4]。"""
    nums: list[int] = []
    prev = None
    pos = 0
    for match in re.finditer(r"\d+", group_text):
        sep = group_text[pos : match.start()]
        num = int(match.group(0))
        if prev is not None and re.search(r"[-—~～至]", sep):
            nums.extend(range(prev + 1, num + 1))
        else:
            nums.append(num)
        prev = num
        pos = match.end()
    return nums


def _follow_up_question_ids(
    problem: dict[str, Any],
    suggestion: dict[str, Any] | None,
    student: StudentReportData,
    info_by_qid: dict[str, QuestionInfo],
) -> list[str]:
    """重点跟进卡片的关联题号：优先叙述里的 question_ids，否则按正文文字解析。

    两种来源都只保留该生有失分记录的题号；全部为空时调用方隐藏元信息行。
    """
    lost_ids = {r.question_id for r in student.records if r.lost}
    out: list[str] = []

    def add(qid: str) -> None:
        if qid in lost_ids and qid not in out:
            out.append(qid)

    raw_ids = problem.get("question_ids")
    if isinstance(raw_ids, (list, tuple)):
        for raw in raw_ids:
            text = str(raw).strip()
            if not text:
                continue
            add(resolve_known_question_id(text, info_by_qid) or text)
    if out:
        return out

    # 兼容旧版叙述：正文里的「第…题」片段 + 「选择题/填空题」类别。
    text = (
        str(problem.get("title") or "")
        + str(problem.get("detail") or "")
        + str((suggestion or {}).get("detail") or "")
    ).translate(_FULLWIDTH_DIGITS)

    def add_parent(num: str) -> None:
        parent = resolve_known_question_id(f"Q{num}", info_by_qid) or f"Q{num}"
        for r in student.records:
            if parent_question_id(r.question_id) == parent:
                add(r.question_id)

    for seg in _CARD_QSEG_RE.finditer(text):
        for grp in _CARD_QGROUP_RE.finditer(seg.group(1)):
            parent_num, part_group = grp.group(1), grp.group(2)
            parts = _part_numbers(part_group) if part_group.strip() else []
            if parts:
                for p in parts:
                    raw = f"Q{parent_num}(P{p})"
                    add(resolve_known_question_id(raw, info_by_qid) or raw)
            else:
                add_parent(parent_num)
    remainder = _CARD_QSEG_RE.sub(" ", text)
    for word, types in _CARD_TYPE_WORDS.items():
        if word in remainder:
            for r in student.records:
                if not r.lost:
                    continue
                info = info_by_qid.get(r.question_id)
                if info is not None and info.question_type in types:
                    add(r.question_id)
    return out


def _personal_review_link(question_id: str) -> str:
    return f'<a href="#" class="review-link" data-question-id="{esc(question_id)}">去复核这题 ›</a>'


_PERSONAL_KEYBOARD_JS = """
document.addEventListener('keydown', function(event) {
  if (event.defaultPrevented) return;
  if (!['Escape', 'ArrowLeft', 'ArrowRight'].includes(event.key)) return;
  if (document.querySelector('#report-shot-viewer[open], .psheet:not([hidden])')) return;
  if (event.key !== 'Escape' && event.target.closest('input, textarea, select, [contenteditable="true"]')) return;
  event.preventDefault();
  window.parent.postMessage({type: 'personal-report:key', key: event.key}, location.origin);
});
"""


_PERSONAL_REVIEW_JS = """
document.addEventListener('click', function(event) {
  var link = event.target.closest('.review-link');
  if (!link) return;
  event.preventDefault();
  window.parent.postMessage({type: 'personal-report:open-review', questionId: link.dataset.questionId}, location.origin);
});
"""


def _objective_question(info: QuestionInfo | None) -> bool:
    return _question_type_label(info.question_type if info is not None else "") in {"选择", "填空"}


def _shot_region_bounds(shot: dict[str, Any]) -> tuple[Any, ...] | None:
    region = shot.get("region") or {}
    try:
        x, y, w, h = (float(region[name]) for name in ("x", "y", "w", "h"))
    except (KeyError, TypeError, ValueError):
        return None
    if not all(math.isfinite(value) for value in (x, y, w, h)) or w <= 0 or h <= 0:
        return None
    width = next((region.get(key) for key in ("source_image_width", "template_image_width", "image_width")
                  if region.get(key)), None)
    height = next((region.get(key) for key in ("source_image_height", "template_image_height", "image_height")
                   if region.get(key)), None)
    if width and height:
        x, w = x / float(width), w / float(width)
        y, h = y / float(height), h / float(height)
    frame = (shot.get("page") or _region_page(region), bool(width and height))
    return frame, x, y, x + w, y + h


def _same_evidence_row(left: dict[str, Any], right: dict[str, Any]) -> bool:
    a, b = _shot_region_bounds(left), _shot_region_bounds(right)
    if a is None or b is None or a[0] != b[0]:
        return False
    overlap_x = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    overlap_y = max(0.0, min(a[4], b[4]) - max(a[2], b[2]))
    return (
        overlap_x >= .9 * max(a[3] - a[1], b[3] - b[1])
        and overlap_y >= .9 * max(a[4] - a[2], b[4] - b[2])
    )


def _display_shot_groups(
    shots: dict[str, dict[str, Any]], info_by_qid: dict[str, QuestionInfo],
) -> dict[str, dict[str, Any]]:
    """只组织报告显示；模型仍使用原始截图与题号。"""
    groups: list[dict[str, Any]] = []
    for key, shot in shots.items():
        parent = shot.get("parent_question_id") or key
        region_id = shot.get("region_question_id") or parent
        info = info_by_qid.get(region_id) or info_by_qid.get(parent)
        objective = _objective_question(info)
        group = next((item for item in groups
                      if item["objective"] == objective and (
                          all(_same_evidence_row(shot, existing) for existing in item["items"])
                          if objective else item["parents"] == [parent]
                      )), None)
        if group is None:
            group = {"parents": [], "region_ids": [], "items": [], "objective": objective}
            groups.append(group)
        if parent not in group["parents"]:
            group["parents"].append(parent)
        if region_id not in group["region_ids"]:
            group["region_ids"].append(region_id)
        group["items"].append(shot)
    result = {}
    for index, group in enumerate(groups):
        kept = []
        for shot in group["items"]:
            bounds = _shot_region_bounds(shot)
            contained = False
            if group["objective"] and bounds is not None:
                for other in group["items"]:
                    if other is shot:
                        continue
                    outer = _shot_region_bounds(other)
                    if outer is None or outer[0] != bounds[0]:
                        continue
                    contains = outer[1] <= bounds[1] and outer[2] <= bounds[2] and outer[3] >= bounds[3] and outer[4] >= bounds[4]
                    if contains and (outer != bounds or any(other is previous for previous in kept)):
                        contained = True
                        break
            if not contained:
                kept.append(shot)
        group["items"] = kept
        group["region_ids"].sort(key=lambda q: question_id_coordinates(q) or (10**9, 0))
        group["label"] = "、".join(_question_display_label(q) for q in group["region_ids"])
        result[f"answer-evidence-{index + 1}"] = group
    return result


def _shots_for_parent(shots: dict[str, dict[str, Any]], parent: str) -> list[tuple[str, dict[str, Any]]]:
    return [
        (key, shot)
        for key, shot in shots.items()
        if parent in shot["parents"]
    ]


def _shots_html(
    shots: dict[str, dict[str, Any]], parent: str, title: str, *,
    inline: bool = False, shown_groups: set[str] | None = None,
) -> str:
    parts = []
    for key, group in _shots_for_parent(shots, parent):
        label = group["label"] or title
        if not inline:
            parts.append(f'<div class="shot-reference"><button type="button" data-open-q="{esc(parent)}" data-open-more>'
                         f'查看作答与解法 · {esc(label)}</button></div>')
            continue
        if shown_groups is not None and key in shown_groups:
            continue
        if shown_groups is not None:
            shown_groups.add(key)
            evidence = _shot_sources_html({key: group}, hidden=False)
        else:
            evidence = f'<div data-shot-group="{esc(key)}"></div>'
        parts.append(f'<div class="shot-preview"><div class="shot-preview-title">作答截图 · {esc(label)} · 点击放大</div>'
                     f'{evidence}</div>')
    return "".join(parts)


_PAGE_ASSET_HREF = re.compile(
    r'<image([^>]*)data-answer-page-key="([^"]+)"([^>]*)'
    r'href="data:([^;]+);base64,([A-Za-z0-9+/=]+)"([^>]*)/>')

_MIME_EXT = {"image/jpeg": ".jpg", "image/png": ".png",
             "image/gif": ".gif", "image/webp": ".webp", "image/bmp": ".bmp"}


def _write_personal_zip(archive: zipfile.ZipFile, paths: list[Path]) -> None:
    """Write HTML members plus one shared resource per embedded answer page."""
    page_names: dict[str, str] = {}

    def _replace(match: re.Match) -> str:
        page_key = match.group(2)
        name = page_names.get(page_key)
        if name is None:
            ext = _MIME_EXT.get(match.group(4), ".jpg")
            name = f"answer_pages/page_{len(page_names)}{ext}"
            archive.writestr(name, base64.b64decode(match.group(5)))
            page_names[page_key] = name
        return (f'<image{match.group(1)}data-answer-page-key="{page_key}"'
                f'{match.group(3)}href="{name}"{match.group(6)}/>')

    for path in paths:
        if path.suffix.lower() != ".html":
            archive.write(path, arcname=path.name)
            continue
        text = _PAGE_ASSET_HREF.sub(_replace, path.read_text(encoding="utf-8"))
        archive.writestr(path.name, text)


def _page_asset_defs(page_assets: dict[str, dict[str, Any]] | None) -> str:
    """Hidden defs: each offline-embedded answer page exactly once."""
    if not page_assets:
        return ""
    images = "".join(
        f'<image id="{esc(asset["id"])}" data-answer-page-key="{esc(asset["page_key"])}" '
        f'width="{asset["width"]}" height="{asset["height"]}" '
        f'href="data:{asset["mime"]};base64,{asset["data"]}"/>'
        for asset in page_assets.values()
    )
    return (f'<svg hidden width="0" height="0" style="display:none" aria-hidden="true">'
            f'<defs>{images}</defs></svg>')


def _rect_iou(
    a: tuple[float, float, float, float],
    b: tuple[float, float, float, float],
) -> float:
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    ix = max(0.0, min(ax + aw, bx + bw) - max(ax, bx))
    iy = max(0.0, min(ay + ah, by + bh) - max(ay, by))
    intersection = ix * iy
    if intersection <= 0:
        return 0.0
    union = aw * ah + bw * bh - intersection
    return intersection / union if union > 0 else 0.0


def _merge_step_rects(
    candidates: list[tuple[str, str, tuple[float, float, float, float]]],
) -> list[tuple[list[str], list[str], tuple[float, float, float, float]]]:
    """IoU>0.8 的失分笔迹框合并为一个覆盖矩形；返回 (states, briefs, union_rect)。"""
    clusters: list[dict[str, Any]] = []
    for state, brief, (x, y, w, h) in candidates:
        target = None
        for cluster in clusters:
            if _rect_iou((x, y, w, h), cluster["rect"]) > 0.8:
                target = cluster
                break
        if target is None:
            clusters.append({"states": [state], "briefs": [brief] if brief else [], "rect": (x, y, w, h)})
        else:
            target["states"].append(state)
            if brief and brief not in target["briefs"]:
                target["briefs"].append(brief)
            ox, oy, ow, oh = target["rect"]
            left, top = min(ox, x), min(oy, y)
            target["rect"] = (
                left, top,
                max(ox + ow, x + w) - left,
                max(oy + oh, y + h) - top,
            )
    return [(c["states"], c["briefs"], c["rect"]) for c in clusters]


def _step_overlay_brief(step: dict[str, Any], state: str) -> str:
    brief = _personal_report_text(str(step.get("brief") or "")).strip()
    if not brief:
        reason = _personal_report_text(str(step.get("reason") or "")).strip()
        if reason and not _STEP_REASON_BOILERPLATE_RE.match(reason):
            brief = re.sub(r"^卷面依据未达到本步要求[：:]\s*", "", reason).strip()
    if not brief:
        brief = "待核对" if state == "uncertain" else "此步失分"
    return (brief[:15] + "…") if len(brief) > 16 else brief


def _step_overlay_rects(
    shot: dict[str, Any],
    parents: list[str],
    student: StudentReportData,
    step_diagnoses: dict[str, dict[str, Any]] | None,
) -> list[dict[str, Any]]:
    """只为做错/受前错影响/存疑的笔迹生成定位框与错因角标；正确步骤与无框步骤不绘制。"""
    crop = shot.get("crop_box")
    if not isinstance(crop, dict):
        return []
    try:
        cx, cy, cw, ch = (float(crop[key]) for key in ("x", "y", "w", "h"))
    except (KeyError, TypeError, ValueError):
        return []
    if cw <= 0 or ch <= 0:
        return []
    page = str(shot.get("page") or "front")
    records_by_parent: dict[str, list[StudentQuestionRecord]] = {}
    for record in student.records:
        records_by_parent.setdefault(parent_question_id(record.question_id), []).append(record)
    overlays: list[dict[str, Any]] = []
    for parent in parents or []:
        for record in records_by_parent.get(parent, []):
            diagnosis = (step_diagnoses or {}).get(record.question_id)
            if not isinstance(diagnosis, dict) or diagnosis.get("availability") != "available":
                continue
            candidates = []
            for step in diagnosis.get("steps") or []:
                state = str(step.get("state") or "")
                if state not in {"independent", "carried", "uncertain"}:
                    continue
                box = step.get("box")
                if not isinstance(box, dict) or str(box.get("page") or "") != page:
                    continue
                try:
                    rect = tuple(float(box[key]) for key in ("x", "y", "w", "h"))
                except (KeyError, TypeError, ValueError):
                    continue
                x, y, w, h = rect
                if w <= 0 or h <= 0:
                    continue
                if not (cx <= x + w / 2 <= cx + cw and cy <= y + h / 2 <= cy + ch):
                    continue
                candidates.append((state, _step_overlay_brief(step, state), rect))
            for states, briefs, rect in _merge_step_rects(candidates):
                has_err = any(s in {"independent", "carried"} for s in states)
                tone = "red" if has_err else "orange"
                mark = "✗ " if has_err else "? "
                text = briefs[0] if briefs else ("此步失分" if has_err else "待核对")
                overlays.append({"rect": rect, "tone": tone, "label": mark + text})
    return overlays


def _step_overlay_style(
    rect: tuple[float, float, float, float],
    crop: dict[str, Any],
) -> tuple[str, float, float]:
    """页内比例矩形 → 截图窗口内的百分比定位（钳制在 0–100）。"""
    cx, cy, cw, ch = (float(crop[key]) for key in ("x", "y", "w", "h"))
    x, y, w, h = rect
    left = min(98.0, max(0.0, (x - cx) / cw * 100))
    top = min(98.0, max(0.0, (y - cy) / ch * 100))
    width = min(100.0 - left, max(1.0, w / cw * 100))
    height = min(100.0 - top, max(1.0, h / ch * 100))
    return (f"left:{left:.2f}%;top:{top:.2f}%;"
            f"width:{width:.2f}%;height:{height:.2f}%;"), left, top


def _shot_overlay_marks(shot: dict[str, Any]) -> str:
    overlays = shot.get("step_overlays") or []
    crop = shot.get("crop_box")
    if not overlays or not isinstance(crop, dict):
        return ""
    marks = []
    for overlay in overlays:
        style, left, top = _step_overlay_style(overlay["rect"], crop)
        pos_cls = (" pos-below" if top < 20.0 else "") + (" pos-right" if left > 52.0 else "")
        marks.append(
            f'<span class="step-box tone-{overlay["tone"]}{pos_cls}" style="{style}">'
            f'<b>{esc(overlay["label"])}</b></span>'
        )
    return "".join(marks)


def _shot_sources_html(shots: dict[str, dict[str, Any]], *, hidden: bool = True) -> str:
    sources = []
    for key, group in shots.items():
        label = group["label"]
        def _shot_visual(shot: dict[str, Any]) -> str:
            if shot.get("page_asset_id"):
                left, top, width, height = shot["view_box"]
                visual = (f'<svg viewBox="{left} {top} {width} {height}" '
                        f'width="{shot["display_width"]}" height="{shot["display_height"]}" '
                        f'role="img" aria-label="{esc(label)}作答截图">'
                        f'<use href="#{esc(shot["page_asset_id"])}"/></svg>')
            else:
                source = shot.get("src") or shot.get("data_uri")
                if hidden and shot.get("src"):
                    # 隐藏源不写 src：打开题目面板时由脚本补上，避免首屏全量请求。
                    visual = f'<img data-src="{esc(source)}" alt="{esc(label)}作答截图">'
                else:
                    lazy = ' loading="lazy"' if not hidden and shot.get("src") else ""
                    visual = f'<img src="{esc(source)}"{lazy} alt="{esc(label)}作答截图">'
            return f'<div class="shot-frame">{visual}{_shot_overlay_marks(shot)}</div>'
        images = "".join(
            f'<div class="shot"><button type="button" class="shot-enlarge" aria-label="放大{esc(label)}作答截图">'
            f'{_shot_visual(shot)}</button>'
            f'<div class="cap">{esc("红框标出失分步骤位置 · 点击截图可放大" if shot.get("step_overlays") else (shot.get("caption") or "学生作答（原卷截图）"))}</div></div>'
            for shot in group["items"]
        )
        note = '<div class="note">区域只部分重叠，保留各张截图，避免遗漏边缘作答。</div>' if group["objective"] and len(group["items"]) > 1 else ""
        sources.append(f'<div{" hidden" if hidden else ""} id="{esc(key)}" data-shot-source>{note}{images}</div>')
    return "".join(sources)


def _objective_answers_html(record: StudentQuestionRecord, info: QuestionInfo | None) -> str:
    student_answer = record.student_answer or ("未作答" if _personal_cell_status(record) == "blank" else "未记录")
    answer = info.canonical_answer if info is not None else ""
    return (f'<dl class="kv objective-answers"><dt>学生作答</dt><dd>{_report_inline_math(student_answer)}</dd>'
            f'<dt>标准答案</dt><dd><b class="ans">{_report_inline_math(answer or "未记录")}</b></dd></dl>')


# 教师确认流程写入 teacher_comment 的占位文案：不算真实批语，不向家长展示。
_TEACHER_COMMENT_PLACEHOLDERS = frozenset(
    {REVIEW_CONFIRMED_REASON, "教师已确认", "教师已确认最终分", "已复核"}
)
_TEACHER_SCORE_CHANGE = '<span class="teacher-score-change">教师复核改分</span>'


def _real_teacher_comment(record: StudentQuestionRecord) -> str:
    """真实老师批语；占位确认文案视为无批语。"""
    comment = (record.teacher_comment or "").strip()
    return "" if comment in _TEACHER_COMMENT_PLACEHOLDERS else comment


def _grading_fallback_html(
    record: StudentQuestionRecord,
    info: QuestionInfo | None,
    heading: str = "",
    show_answer: bool = True,
    show_comment: bool = True,
) -> str:
    """无 AI 叙述项时的降级块：真实老师批语 + 参考答案。

    不展示 deduction_reason/error_summary 等原始批改记录与确认占位文案；
    两者都没有时不输出块。
    """
    comment = _real_teacher_comment(record) if show_comment else ""
    answer = (info.canonical_answer if info is not None else "") or ""
    if not comment and not (show_answer and answer):
        return ""
    head = f"<b>{esc(heading)}</b>" if heading else ""
    body = ""
    if comment:
        body += f"<div>老师批语：{_report_inline_math(comment)}</div>"
    if show_answer and answer:
        body += f'<div>参考答案：<b class="ans">{_report_inline_math(answer)}</b></div>'
    return f'<div class="qd-fb">{head}{body}</div>'


def _clean_reference_solution(reference_analysis: str, stem: str) -> str:
    """去掉题库解析开头的重复题干、选项行与冗余标签，只留直白解题步骤。"""
    text = _strip_repeated_stem(reference_analysis, stem)
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    cleaned = []
    skipping_prefix = True
    for ln in lines:
        if skipping_prefix:
            if ln == "[图片]" or re.match(r"^[A-D][．.、]", ln):
                continue
            if re.match(r"^(?:【(?:分析|解析|详解|解答|答案)】\s*)+", ln):
                ln = re.sub(r"^(?:【(?:分析|解析|详解|解答|答案)】\s*)+", "", ln).strip()
                if not ln:
                    continue
            skipping_prefix = False
        ln = re.sub(r"^(?:【(?:解答|详解|答案)】\s*)+", "", ln).strip()
        if ln and ln != "[图片]":
            cleaned.append(ln)
    return "\n".join(cleaned).strip()


def _analysis_or_fallback_html(
    record: StudentQuestionRecord,
    info: QuestionInfo | None,
    analysis: dict[str, Any] | None,
    *,
    show_answer: bool = True,
    show_comment: bool = True,
    include_feedback: bool = True,
) -> str:
    """AI 叙述项为空时退化为老师批语/参考答案；已有参考解法时不再重复展示参考答案。"""
    reference = ""
    if info is not None and info.reference_analysis and not _narrative_items(analysis, "solution_steps"):
        reference = _clean_reference_solution(
            info.reference_analysis,
            (info.question_text or info.stem_summary) or "",
        )
    has_solution = bool(reference or _narrative_items(analysis, "solution_steps"))
    rendered = ""
    if analysis:
        rendered = _question_analysis_html(analysis, include_feedback=include_feedback)
        if AI_FAILED_NOTE in rendered:
            rendered = ""
    if not rendered:
        rendered = _grading_fallback_html(
            record, info, show_answer=(show_answer and not has_solution), show_comment=show_comment
        )
    if reference:
        rendered += f'<div class="solution"><b>参考解法</b>{_report_paragraphs(reference)}</div>'
    return rendered


def _stem_block_html(info: QuestionInfo | None, fallback: str, title: str) -> str:
    html_text = f'<div class="stem">{_report_stem_html(info, fallback)}</div>'
    if info is not None:
        figures = "".join(
            f'<img src="data:image/png;base64,{base64.b64encode(blob).decode()}" alt="{esc(title)}题图">'
            for role, blob in info.reference_images
            if role == "question"
        )
        if figures:
            html_text += f'<div class="reference-figures">{figures}</div>'
    return html_text


def _wrong_way_text(row: dict[str, Any]) -> str:
    """单行错因的报告用词：错法名，无错法名时用错误大类。"""
    return _personal_report_text(str(row.get("pattern") or row.get("category") or "")).strip()


_STEP_REASON_BOILERPLATE_RE = re.compile(r"^按.{0,8}(?:有效)?步骤给分[。.]?$")
_STEM_STRIP_RE = re.compile(r"[\s\^_(){}\（\）．.,、，:：；;　\$\\]")


def _normalized_stem_text(text: object) -> str:
    line = re.sub(r"^\s*\d+\s*[．.、]\s*", "", str(text or ""))
    return _STEM_STRIP_RE.sub("", line)


def _strip_repeated_stem(reference_analysis: str, stem: str) -> str:
    """题库参考解法开头照抄题面（含题号、选项与[图片]行）的部分不再重复显示。"""
    norm_stem = _normalized_stem_text(stem)
    lines = str(reference_analysis or "").splitlines()
    while lines:
        first = lines[0].strip()
        normalized = _normalized_stem_text(first)
        if first == "[图片]" or (normalized and normalized in norm_stem):
            lines.pop(0)
            continue
        break
    return "\n".join(lines).strip()


def _question_detail_template(
    record: StudentQuestionRecord,
    info: QuestionInfo | None,
    points_labels: list[str],
    analysis: dict[str, Any] | None,
    shots: dict[str, dict[str, Any]],
    errors: list[dict[str, Any]] | None = None,
    review_links: bool = False,
    step_diagnosis: dict[str, Any] | None = None,
    originals_released: bool = False,
) -> str:
    """答题一览方格对应的隐藏详情片段（<template>，点击方格原位展开）。"""
    parent = parent_question_id(record.question_id)
    title = _question_display_label(record.question_id)
    type_label = _question_type_label(info.question_type if info is not None else "")
    avg = info.class_avg if info is not None else None
    head_parts = [title]
    if type_label:
        head_parts.append(type_label)
    head_parts.append(f"得 {fmt_num(record.score)}/{fmt_num(record.max_score)}")
    if avg is not None:
        head_parts.append(f"全班平均 {fmt_num(round(avg, 1))}")
    head = " · ".join(head_parts)
    change = f' · {_TEACHER_SCORE_CHANGE}' if record.teacher_score_changed else ""
    body = [f'<div class="qdetail-box"><div class="qd-head">{esc(head)}{change}</div>']
    if review_links:
        body.append(_personal_review_link(record.question_id))
    errline_parts = []
    if points_labels:
        tags = "、".join(f'<span class="pt-tag">{esc(t)}</span>' for t in points_labels)
        errline_parts.append(f"考点：{tags}")
    if record.lost and errors:
        wrong = "；".join(dict.fromkeys(
            text for row in errors if (text := _wrong_way_text(row))
        ))
        if wrong:
            errline_parts.append(f"错在：{esc(wrong)}（AI 辅助）")
    if errline_parts:
        body.append(f'<div class="errline">{" · ".join(errline_parts)}</div>')
    objective = _objective_question(info)
    if objective:
        body.append(_objective_answers_html(record, info))
    analysis = analysis if record.lost else None
    feedback = _narrative_text((analysis or {}).get("feedback"))
    top_feedback = bool(record.lost and feedback)
    if top_feedback:
        body.append(f'<div class="qd-fb">{_report_paragraphs(feedback)}</div>')
    more = ['<div class="qmore" hidden>']
    fallback = ((info.question_text or info.stem_summary) if info is not None else "") or title
    evidence = _shots_html(shots, parent, title, inline=True)
    if not evidence:
        more.append(_stem_block_html(info, fallback, _question_display_label(parent)))
    more.append(evidence or ('<div class="note">原卷已释放，无法显示作答图；分数与批语不受影响。</div>'
                            if originals_released else '<div class="note">未找到本题作答截图；分数与批语保留。</div>'))
    kv = []
    if not objective and not evidence:
        answer = record.student_answer or ("未作答" if _personal_cell_status(record) == "blank" else "未记录")
        kv.append(f'<dt>学生作答</dt><dd>{_report_inline_math(answer)}</dd>')
    comment = _real_teacher_comment(record)
    if comment:
        kv.append(f'<dt>老师批语</dt><dd>{_report_inline_math(comment)}</dd>')
    step_row = _step_list_html(step_diagnosis, _personal_cell_status(record))
    if step_row:
        kv.append(step_row)
    if kv:
        more.append(f'<dl class="kv">{"".join(kv)}</dl>')
    if analysis and analysis.get("solution_source") == "reference" and not (info and info.reference_analysis):
        analysis = {**analysis, "solution_source": "ai"}
    more.append(_analysis_or_fallback_html(record, info, analysis, show_answer=not objective,
                                           show_comment=False, include_feedback=not top_feedback))
    more.append("</div>")
    body.append('<button type="button" class="qmore-btn">看题目、作答和解法</button>')
    body.append("".join(more))
    body.append("</div>")
    return "".join(body)


_STEP_CIRCLED = "①②③④⑤⑥⑦⑧⑨⑩"


def _step_list_html(
    diagnosis: dict[str, Any] | None,
    record_status: str = "",
) -> str:
    """逐步得分列表：每步一行，含目标、分值、达成标记与失分说明。"""
    if not diagnosis or record_status == "blank":
        return ""
    if diagnosis.get("availability") != "available":
        return ""
    from backend.step_diagnosis import STEP_SOURCE_LABELS
    steps = [step for step in (diagnosis.get("steps") or []) if isinstance(step, dict)]
    if not steps:
        return ""
    source = STEP_SOURCE_LABELS.get(str(diagnosis.get("source") or ""), "")
    title = f"各步得分（{source}）" if source else "各步得分"
    rows = []
    for index, step in enumerate(steps):
        state = str(step.get("state") or "")
        met = state == "met"
        if state == "uncertain":
            continue
        goal = _report_inline_math(str(step.get("goal") or ""))
        max_score = step.get("max_score")
        score_text = f"（{fmt_num(max_score)}分）" if max_score is not None else ""
        note = ""
        if not met:
            parts = []
            brief = _personal_report_text(str(step.get("brief") or "")).strip()
            reason = _personal_report_text(str(step.get("reason") or "")).strip()
            if brief:
                parts.append(brief)
            elif reason and not _STEP_REASON_BOILERPLATE_RE.match(reason):
                parts.append(reason)
            if state == "carried":
                parts.append("受前一步影响")
            if not step.get("box"):
                parts.append("（卷面未找到这一步）")
            note = "；".join(part for part in parts if part)
        number = _STEP_CIRCLED[index] if index < len(_STEP_CIRCLED) else f"({index + 1})"
        note_html = f'<div class="note">{_report_inline_math(note)}</div>' if note else ""
        rows.append(
            f'<div class="stp{" met" if met else ""}"><b class="mark">{"✓" if met else "✗"}</b> '
            f'{number} <span class="goal">{goal}</span> <span class="score">{esc(score_text)}</span>'
            f'{note_html}</div>'
        )
    return f'<dt>{esc(title)}</dt><dd><div class="steplist">{"".join(rows)}</div></dd>' if rows else ""


def _lost_appendix_html(
    student: StudentReportData,
    info_by_qid: dict[str, QuestionInfo],
    analysis_by_qid: dict[str, dict[str, Any]],
    shots: dict[str, dict[str, Any]],
    error_map: dict[str, list[dict[str, Any]]] | None = None,
    review_links: bool = False,
    step_diagnoses: dict[str, dict[str, Any]] | None = None,
) -> str:
    """失分题详解附录：全部失分小问按大题分组，默认收起、打印展开。"""
    lost = [r for r in student.records if r.lost]
    if not lost:
        return ""
    groups: dict[str, list[StudentQuestionRecord]] = {}
    for r in lost:
        groups.setdefault(parent_question_id(r.question_id), []).append(r)
    ordered = sorted(
        groups.items(), key=lambda kv: question_id_coordinates(kv[0]) or (10**9, 0)
    )
    cards = []
    shown_groups: set[str] = set()
    for parent, recs in ordered:
        info = info_by_qid.get(parent) or next(
            (info_by_qid.get(r.question_id) for r in recs), None
        )
        parent_records = [
            r for r in student.records if parent_question_id(r.question_id) == parent
        ]
        gscore = sum(r.score for r in parent_records)
        gmax = sum(r.max_score for r in parent_records)
        title = _question_display_label(parent)
        type_label = _question_type_label(info.question_type if info is not None else "")
        objective = _objective_question(info)
        fallback = ((info.question_text or info.stem_summary) if info is not None else "") or title
        parts = [
            f'<div class="qcard{" objective" if objective else ""}"><div class="head"><b>{esc(title)}'
            f'{(" · " + esc(type_label)) if type_label else ""}</b>'
            f'<span class="score">得 {fmt_num(gscore)} 分 / 满分 {fmt_num(gmax)} 分</span></div>',
            _personal_review_link(parent) if review_links else "",
        ]
        group_has_shots = bool(_shots_for_parent(shots, parent))
        if not objective and not group_has_shots:
            parts.append(_stem_block_html(info, fallback, title))
        for record in sorted(recs, key=lambda r: question_id_coordinates(r.question_id) or (10**9, 0)):
            part_info = info_by_qid.get(record.question_id)
            analysis = analysis_by_qid.get(record.question_id)
            if (
                analysis
                and analysis.get("solution_source") == "reference"
                and not (part_info and part_info.reference_analysis)
            ):
                analysis = {**analysis, "solution_source": "ai"}
            step_row = _step_list_html(
                (step_diagnoses or {}).get(record.question_id),
                _personal_cell_status(record),
            )
            kv = [step_row] if step_row else []
            if objective or not group_has_shots:
                if record.student_answer:
                    kv.append(f"<dt>学生作答</dt><dd>{_report_inline_math(record.student_answer)}</dd>")
                elif _personal_cell_status(record) == "blank":
                    kv.append("<dt>学生作答</dt><dd>未作答</dd>")
                elif objective:
                    kv.append("<dt>学生作答</dt><dd>未记录</dd>")
            answer = part_info.canonical_answer if part_info is not None else ""
            has_ref = bool(
                (analysis and analysis.get("solution_steps"))
                or (part_info and part_info.reference_analysis and _clean_reference_solution(
                    part_info.reference_analysis,
                    (part_info.question_text or part_info.stem_summary) or "",
                ))
            )
            if answer and (objective or not has_ref):
                kv.append(f'<dt>标准答案</dt><dd><b class="ans">{_report_inline_math(answer)}</b></dd>')
            elif objective and not answer:
                kv.append("<dt>标准答案</dt><dd>未记录</dd>")
            teacher_comment = _real_teacher_comment(record)
            if teacher_comment:
                kv.append(f"<dt>老师批语</dt><dd>{_report_inline_math(teacher_comment)}</dd>")
            error_rows = (error_map or {}).get(record.question_id) or []
            error_text = "；".join(dict.fromkeys(
                text for row in error_rows if (text := _wrong_way_text(row))
            ))
            if error_text:
                kv.append(f"<dt>错在</dt><dd>{esc(error_text)}（AI 辅助）</dd>")
            heading = (
                f'<h3>{esc(_question_display_label(record.question_id))}'
                f'<span>得 {fmt_num(record.score)} / {fmt_num(record.max_score)} 分</span></h3>'
                if len(parent_records) > 1
                else ""
            )
            # kv 中已有标准答案与老师批语行，降级块不重复输出
            analysis_html = _analysis_or_fallback_html(
                record, part_info, analysis, show_answer=False, show_comment=False
            )
            parts.append(
                f'<div class="qpart">{heading}'
                + (f'<dl class="kv">{"".join(kv)}</dl>' if kv else "")
                + analysis_html
                + "</div>"
            )
        if objective and not group_has_shots:
            parts.append(f'<details class="question-stem"><summary>查看题面 · {esc(title)}</summary>'
                         f'{_stem_block_html(info, fallback, title)}</details>')
        parts.append(_shots_html(shots, parent, title, inline=True, shown_groups=shown_groups))
        parts.append("</div>")
        cards.append("".join(parts))
    return (
        f'<details class="appendix"><summary>全部失分题详解（{len(lost)} 道小题）</summary>'
        + "".join(cards)
        + "</details>"
    )


def _load_student_histories(
    repositories: GradingRepositoryAccess,
    data: SessionAnalysisData,
    data_root: Path | None,
    *,
    student_ids: set[int] | None = None,
) -> dict[int, list[dict[str, Any]]]:
    """同教学学期内、不晚于本场的历次成绩，每次导出只读取一轮。

    任何历史读取异常都按无历史处理，不阻断报告导出。
    """
    try:
        session_row = (
            repositories.sessions.get_grading_session(data.session_id) or {}
        )
        volume = str(session_row.get("curriculum_volume_id") or "").strip()
        if not volume:
            return {}
        candidate_ids = [
            int(row["id"])
            for row in repositories.sessions.list_grading_sessions()
            if str(row.get("curriculum_volume_id") or "").strip() == volume
        ]
        students = [student for student in data.students if student_ids is None or student.student_id in student_ids]
        assembled: list[tuple[int, SessionAnalysisData, dict[int, tuple]]] = []
        for sid in candidate_ids:
            try:
                session_data = data if sid == data.session_id else assemble_session_analysis(
                    repositories, sid, data_root=data_root, page_only=True,
                    include_question_details=False,
                )
            except Exception as exc:
                logging.getLogger(__name__).warning(
                    "optional operation unavailable: _load_student_histories (%s)", type(exc).__name__,
                )
                continue
            if (
                sid != data.session_id
                and (
                    not session_data.students
                    or session_data.full_score <= 0
                    or (data.graded_at and session_data.graded_at and session_data.graded_at > data.graded_at)
                )
            ):
                continue
            by_student = {
                s.student_id: (group, s)
                for group in split_session_analysis_by_class(session_data).values()
                for s in group.students
            }
            assembled.append((sid, session_data, by_student))
        assembled.sort(key=lambda item: (item[1].graded_at or "\uffff", item[0]))
        histories: dict[int, list[dict[str, Any]]] = {student.student_id: [] for student in students}
        for sid, session_data, by_student in assembled:
            for student in students:
                entry: dict[str, Any] = {
                    "session_id": sid,
                    "name": session_data.session_name,
                    "full": session_data.full_score,
                    "avg": session_data.stats.get("avg"),
                    "score": None,
                    "rank": None,
                    "present": None,
                }
                hit = by_student.get(student.student_id)
                if hit is not None:
                    group, matched = hit
                    entry.update(
                        score=matched.student_score,
                        rank=matched.rank,
                        present=group.present,
                        avg=group.stats.get("avg"),
                    )
                histories[student.student_id].append(entry)
        return histories
    except Exception as exc:
        logging.getLogger(__name__).warning(
            "optional operation unavailable: _load_student_histories (%s)", type(exc).__name__,
        )
        return {}


def _lost_group_label(
    parent: str,
    student: StudentReportData,
    info_by_qid: dict[str, QuestionInfo],
) -> str:
    """「第14题计算」形式：大题显示名 + 题型标签。"""
    info = info_by_qid.get(parent)
    if info is None:
        info = next(
            (
                info_by_qid.get(r.question_id)
                for r in student.records
                if parent_question_id(r.question_id) == parent
            ),
            None,
        )
    type_label = _question_type_label(info.question_type if info is not None else "")
    return _question_display_label(parent) + type_label


def _follow_up_action_html(suggestion: dict[str, Any] | None) -> str:
    """问题卡里的跟进任务框：□ 先做 / ✓ 做到，可选「家长：」一行。"""
    suggestion = suggestion or {}
    action = _narrative_text(suggestion.get("first_action")) or _narrative_text(suggestion.get("detail")) or "先看相关题，弄清错在哪里再订正。"
    check = _narrative_text(suggestion.get("completion_check")) or "不看解析能独立重做。"
    parts = [
        f'<div class="ptask"><div class="ptask-do"><i class="ptask-sq"></i><div>{_report_inline_math(_report_display_text(action))}</div></div>'
        f'<div class="ptask-done"><i class="ptask-ok"></i><div>{_report_inline_math(_report_display_text(check))}</div></div></div>',
    ]
    parent_help = _narrative_text(suggestion.get("parent_help"))
    if parent_help:
        parts.append(f'<div class="pparent"><b>家长：</b>{_report_inline_math(_report_display_text(parent_help))}</div>')
    return "".join(parts)


def _load_personal_error_histories(
    repositories: GradingRepositoryAccess,
    histories: dict[int, list[dict[str, Any]]],
    session_id: int,
    reports_dir: Path,
    data_root: Path | None,
    *,
    student_ids: set[int] | None = None,
    pattern_names: set[str] | None = None,
) -> dict[int, dict[str, dict[str, list[dict[str, str]]]]]:
    """复用有效错因记录，一次读取每场历史，保留报告所需的题号和错法。"""
    if pattern_names is not None and not pattern_names:
        return {}
    from backend.class_analysis import session_error_records

    session_names = {
        int(entry["session_id"]): str(entry.get("name") or "")
        for entries in histories.values() for entry in entries
        if entry.get("session_id") != session_id
    }
    index: dict[int, dict[str, dict[str, list[dict[str, str]]]]] = {}
    for sid, name in sorted(session_names.items()):
        for student_id, questions in session_error_records(
            repositories, sid, reports_dir, data_root=data_root,
            student_ids=student_ids, include_skills=False, pattern_names=pattern_names,
        ).items():
            bucket = index.setdefault(student_id, {"categories": {}, "patterns": {}})
            for qid, records in questions.items():
                for row in records:
                    evidence = {"session_name": name, "question_id": qid,
                                "session_id": sid,
                                "category": str(row.get("category") or ""),
                                "pattern": str(row.get("pattern") or "")}
                    for key, value in (("categories", evidence["category"]), ("patterns", evidence["pattern"])):
                        if value and not (key == "patterns" and value == evidence["category"]):
                            entries = bucket[key].setdefault(value, [])
                            if evidence not in entries:
                                entries.append(evidence)
    return index


def _render_personal_html(
    data: SessionAnalysisData,
    student: StudentReportData,
    narrative: dict[str, Any] | None,
    shots: dict[str, dict[str, Any]],
    history: list[dict[str, Any]] | None = None,
    error_map: dict[str, list[dict[str, Any]]] | None = None,
    error_history: dict[str, dict[str, list[Any]]] | None = None,
    *, online: bool = False, review_links: bool = False, originals_released: bool = False,
    ai_placeholder: bool | None = None,
    narrative_saved_at: str | None = None,
    step_diagnoses: dict[str, dict[str, Any]] | None = None,
    page_assets: dict[str, dict[str, Any]] | None = None,
    class_step_diagnosis: Any = None,
    student_key_steps: dict[str, Any] | None = None,
    error_state: dict[str, Any] | None = None,
) -> str:
    return _personal_report_opening(
        data, student, narrative, history, online=online,
        ai_placeholder=ai_placeholder, page_assets=page_assets,
    ) + _personal_report_details(
        data, student, narrative, shots, history, error_map, error_history,
        online=online, review_links=review_links, originals_released=originals_released,
        ai_placeholder=ai_placeholder, narrative_saved_at=narrative_saved_at,
        step_diagnoses=step_diagnoses,
        class_step_diagnosis=class_step_diagnosis,
        student_key_steps=student_key_steps,
        error_state=error_state,
    )


def _personal_report_opening(
    data: SessionAnalysisData,
    student: StudentReportData,
    narrative: dict[str, Any] | None,
    history: list[dict[str, Any]] | None,
    *,
    online: bool,
    ai_placeholder: bool | None = None,
    page_assets: dict[str, dict[str, Any]] | None = None,
    streaming: bool = False,
) -> str:
    from backend.reporting.personal_portrait import PORTRAIT_CSS, clean_student_history, rank_trend_html

    pending_ai = (online if ai_placeholder is None else ai_placeholder) and narrative is None
    info_by_qid = {info.question_id: info for info in data.questions}
    history = clean_student_history(history)
    meta = (
        f"{esc(data.session_name)} · {esc(data.subject)} · "
        f"{esc(_report_class_label(student.class_name))} · {esc(student.graded_at)}"
    )
    prior = [
        e for e in history
        if e["session_id"] != data.session_id and e.get("score") is not None
    ]
    prev = prior[-1] if prior else None
    rank_sub = f'<div class="sub">{esc(_report_class_label(student.class_name))}实考</div>'
    if prev is not None and prev.get("present") and prev["present"] != data.present:
        rank_sub = f'<div class="sub">参考人数 {fmt_num(prev["present"])}→{data.present}</div>'

    if prev is None:
        change_cell = '<div class="v muted">暂无对比</div>'
    else:
        if prev.get("full") == data.full_score and data.full_score > 0:
            delta = student.student_score - float(prev["score"])
            score_sub = "分数持平" if delta == 0 else f"分数 {'+' if delta > 0 else '−'}{fmt_num(abs(round(delta, 1)))}"
        else:
            score_sub = "满分不同，分数不比"
        if prev.get("rank") and student.rank:
            delta_rank = int(prev["rank"]) - student.rank
            if delta_rank > 0:
                change_v = f'<div class="v up">↑ {delta_rank} 名</div>'
            elif delta_rank < 0:
                change_v = f'<div class="v down">↓ {abs(delta_rank)} 名</div>'
            else:
                change_v = '<div class="v">名次持平</div>'
        else:
            change_v = '<div class="v muted">暂无对比</div>'
        change_cell = f'{change_v}<div class="sub">{esc(score_sub)}</div>'

    avg = data.stats.get("avg")
    avg_text = f"{float(avg):.1f}" if avg is not None else "—"
    class_scores = [float(s.student_score) for s in data.students]
    ref_sub = ""
    if class_scores:
        med = statistics.median(class_scores)
        top_s = max(class_scores)
        ref_sub = f'<div class="sub">中位{fmt_num(med)} · 最高{fmt_num(top_s)}</div>'

    pos_pill = ""
    if data.present >= 2 and not data.small_sample and student.rank:
        pct = max(1, round(student.rank / max(data.present, 1) * 100))
        pos_text = "班内第 1 名" if student.rank == 1 else (
            f"班内前 {pct}%" if pct <= 50 else f"班内第 {student.rank}/{data.present} 名"
        )
        if avg is not None:
            diff_avg = round(float(student.student_score) - float(avg), 1)
            diff_text = (
                f"高于班均 {fmt_num(diff_avg)} 分" if diff_avg > 0
                else f"低于班均 {fmt_num(abs(diff_avg))} 分" if diff_avg < 0
                else "与班均持平"
            )
            pos_pill = f'<div class="v2-pos-pill">{esc(pos_text)} · {esc(diff_text)}</div>'
        else:
            pos_pill = f'<div class="v2-pos-pill">{esc(pos_text)}</div>'

    def _score_bin(score_value: float) -> int:
        return min(9, max(0, int(round(score_value * 10 / data.full_score, 6))))

    heatmap = ""
    if data.full_score > 0 and class_scores:
        bins = [0] * 10
        for score_value in class_scores:
            bins[_score_bin(score_value)] += 1
        max_bin = max(bins) or 1
        my_bin = _score_bin(float(student.student_score or 0))
        heat_cells = []
        for i, count in enumerate(bins):
            style = ""
            if count:
                ratio = count / max_bin
                color = "#fff" if ratio > 0.55 else "#2b3a4e"
                style = (f' style="background:rgba(43,108,176,{0.15 + 0.72 * ratio:.2f});'
                         f'color:{color}"')
            me = " me" if i == my_bin else ""
            marker = (f'<em class="pheat-me">孩子 {fmt_num(student.student_score)}</em>'
                      if i == my_bin else "")
            heat_cells.append(f'<div class="pheat-cell{me}"{style}>{marker}{count if count else ""}</div>')
        marks = []
        avg_pct = None
        if avg is not None:
            avg_pct = max(4.0, min(96.0, float(avg) / data.full_score * 100))
            marks.append(f'<span class="pheat-mark" style="left:{avg_pct:.1f}%"><i></i>'
                         f'<em class="pheat-marklb">班均{float(avg):.0f}</em></span>')
        med_pct = max(4.0, min(96.0, float(statistics.median(class_scores)) / data.full_score * 100))
        if avg_pct is None or abs(med_pct - avg_pct) > 9.0:
            marks.append(f'<span class="pheat-mark med" style="left:{med_pct:.1f}%"><i></i>'
                         f'<em class="pheat-marklb">中位{fmt_num(statistics.median(class_scores))}</em></span>')
        heatmap = (
            '<div class="pheat"><div class="pheat-strip">' + "".join(heat_cells) + "".join(marks) + '</div>'
            f'<div class="pheat-ends"><span>0分</span><span>满分 {fmt_num(data.full_score)}</span></div>'
            '<div class="pheat-cap">全班分数分布（每格数字为该分数段人数）</div></div>'
        )
    trend_html = rank_trend_html(history)
    review = (
        '<div class="review-banner">有题目等待老师复核，分数可能微调</div>'
        if student.needs_review else ""
    )
    strengths = [
        _narrative_text(i) for i in _narrative_items(narrative, "strengths") if _narrative_text(i)
    ]
    small_sample_note = (
        '<div class="note" style="margin-top:6px">本场参考人数较少，班级对比仅供参考。</div>'
        if data.small_sample else ""
    )
    card_a = f"""
<div class="card">
  {review}
  <div class="meta">{meta}</div>
  <div class="v2-top-row">
    <div class="name">{esc(student.student_name)}</div>
    <div class="v2-score-wrap"><span class="v2-score-big">{fmt_num(student.student_score)}</span><span class="v2-score-of">/ {fmt_num(data.full_score)}</span></div>
  </div>
  {pos_pill}
  <div class="stat3">
    <div class="cell"><div class="l">班级名次</div><div class="v">{student.rank}/{data.present}</div>{rank_sub}</div>
    <div class="cell"><div class="l">较上次名次</div>{change_cell}</div>
    <div class="cell"><div class="l">本班参照</div><div class="v">{avg_text}</div>{ref_sub}</div>
  </div>
  {small_sample_note}{heatmap}{trend_html}
</div>"""

    # ---- 第2屏：本次错题快览 ----
    scored_records = [r for r in student.records if r.max_score > 0]
    counts = {"full": 0, "part": 0, "zero": 0, "blank": 0}
    any_hard = False
    cells = []
    for record in scored_records:
        info = info_by_qid.get(record.question_id)
        status = _personal_cell_status(record)
        counts[status] = counts.get(status, 0) + 1
        sym = {"full": "✓", "part": "△", "zero": "✗", "blank": "—"}[status]
        hard = info is not None and info.class_rate is not None and info.class_rate < 0.5
        any_hard = any_hard or hard
        change = (
            '<span class="teacher-score-change" title="教师复核改分">教师改分</span>'
            if record.teacher_score_changed else ""
        )
        cells.append(
            f'<button type="button" class="qcell {status}" data-q="{esc(record.question_id)}" '
            f'aria-expanded="false"><span class="sym">{sym}</span>'
            f'{"<span class=hard>▲</span>" if hard else ""}'
            f'<span class="qn">{esc(_question_cell_label(record.question_id))}</span>'
            f'<span class="qs">{fmt_num(record.score)}/{fmt_num(record.max_score)}</span>'
            f'{change}</button>'
        )
    legend_html = "".join(
        f'<span class="psw {cls}"><i></i>{esc(label)} {counts[key]}</span>'
        for cls, key, label in (
            ("g", "full", "满分"), ("a", "part", "部分得分"),
            ("r", "zero", "零分"), ("gr", "blank", "未作答"),
        ) if counts.get(key, 0) > 0
    )
    if any_hard:
        legend_html += '<span class="v2-sub">▲ 班均&lt;50%</span>'
    strength_line = (
        f'<div class="pstrength"><span class="pstrength-tag">亮点</span><span>{_report_inline_math(strengths[0])}</span></div>'
        if strengths else ""
    )
    card_c = f"""
<div class="card">
  <div class="v2-card-head"><h2>本次错题快览</h2><span class="v2-sub">点题号看原卷与解法</span></div>
  <div class="qgrid"{' inert' if streaming else ''}>{''.join(cells)}</div>
  <div class="plegend">{legend_html}</div>
  {strength_line}
  {''.join(f'<div class="note" style="margin-top:6px">{esc(note)}</div>' for note in student.material_notes)}
  <div id="qpanel" hidden></div>
"""
    pending_ai_note = (
        '<div class="card"><div class="review-banner">AI 分析部分尚未整理，整理后自动显示；'
        '分数、名次与老师批语为当前数据。</div></div>'
        if pending_ai else ""
    )
    pending_details = (
        '<p class="note" id="report-details-loading" role="status">正在读取题目解析和学情…</p>'
        if streaming else ""
    )
    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>{esc(student.student_name)} · 家长报告 · {esc(data.session_name)}</title>
<style>{_PERSONAL_CSS}{PORTRAIT_CSS}</style>
{'' if streaming else _report_math_assets()}
</head>
<body>
{f'<script>{_PERSONAL_KEYBOARD_JS}</script>' if streaming and online else ''}{_page_asset_defs(page_assets)}
<div class="page">
{pending_ai_note}
{card_a}
{card_c}{pending_details}  """


def _personal_report_details(
    data: SessionAnalysisData,
    student: StudentReportData,
    narrative: dict[str, Any] | None,
    shots: dict[str, dict[str, Any]],
    history: list[dict[str, Any]] | None = None,
    error_map: dict[str, list[dict[str, Any]]] | None = None,
    error_history: dict[str, dict[str, list[Any]]] | None = None,
    *, online: bool = False, review_links: bool = False, originals_released: bool = False,
    ai_placeholder: bool | None = None,
    narrative_saved_at: str | None = None,
    step_diagnoses: dict[str, dict[str, Any]] | None = None,
    streaming: bool = False,
    class_step_diagnosis: Any = None,
    student_key_steps: dict[str, Any] | None = None,
    error_state: dict[str, Any] | None = None,
) -> str:
    from backend.reporting.personal_portrait import (
        PORTRAIT_JS, build_portrait_view, clean_student_history,
        common_bottlenecks_card_html, long_term_weakness_card_html, question_pill_html,
    )

    pending_ai = (online if ai_placeholder is None else ai_placeholder) and narrative is None
    info_by_qid = {info.question_id: info for info in data.questions}
    shots = _display_shot_groups(shots, info_by_qid)
    if step_diagnoses:
        for shot_group in shots.values():
            for shot in shot_group["items"]:
                shot["step_overlays"] = _step_overlay_rects(
                    shot, shot_group["parents"], student, step_diagnoses)
    analysis_by_qid = _narrative_analysis_index(narrative, info_by_qid)
    history = clean_student_history(history)
    error_map = error_map or {}
    error_history = error_history or {}

    def question_errors(question_id: str) -> list[dict[str, Any]]:
        return error_map.get(question_id) or []

    def error_label(question_id: str) -> str:
        """本题错法文案：错法名，无错法名时用大类；多条用「；」连接。"""
        parts = []
        for row in question_errors(question_id):
            text = _wrong_way_text(row)
            if text and text not in parts:
                parts.append(text)
        return "；".join(parts)

    def error_recurrence(question_ids: list[str]) -> tuple[str, list[Any]]:
        """只在错法名一致时提示同一错法再次出现；仅同大类不提示。"""
        matches: list[Any] = []
        for qid in question_ids:
            for row in question_errors(qid):
                pattern = row.get("pattern")
                if not pattern or pattern == row.get("category"):
                    continue
                for evidence in (error_history.get("patterns") or {}).get(str(pattern), []):
                    if evidence and evidence not in matches:
                        matches.append(evidence)
        if matches:
            return "同一错法再次出现", matches
        return "", []

    points = _personal_exam_points(
        _personal_knowledge_view(data, student), student, info_by_qid, data.session_id,
        {int(entry["session_id"]) for entry in history if entry.get("session_id") != data.session_id},
    )
    templates = []
    for record in student.records:
        if record.max_score <= 0:
            continue
        info = info_by_qid.get(record.question_id)
        analysis = analysis_by_qid.get(record.question_id)
        labels = _points_for_question(points, record.question_id)
        templates.append(
            f'<template data-q="{esc(record.question_id)}">'
            + _question_detail_template(
                record, info, labels, analysis, shots, errors=question_errors(record.question_id), review_links=review_links,
                step_diagnosis=(step_diagnoses or {}).get(record.question_id), originals_released=originals_released,
            )
            + "</template>"
        )

    # ---- 第2屏下半部：优先 3 项错题/重点 + 折叠其余失分题 ----
    points_by_qid: dict[str, list[dict[str, Any]]] = {}
    for p in points:
        for q in p["questions"]:
            points_by_qid.setdefault(q["id"], []).append(p)
    scored_records = [r for r in student.records if r.max_score > 0]
    rec_by_qid = {r.question_id: r for r in scored_records}
    class_n = len(data.students)
    peer_lost_by_qid: dict[str, set[int]] = {}
    for s in data.students:
        for r in s.records:
            if r.lost:
                peer_lost_by_qid.setdefault(r.question_id, set()).add(s.student_id)
    error_records = (error_state or {}).get("error_records") or {}

    def peer_badge_for(qids: list[str], lost_sum: float) -> str:
        if class_n >= 3 and len(qids) == 1:
            qid = qids[0]
            peers = peer_lost_by_qid.get(qid, set())
            own_patterns = {
                _wrong_way_text(row) for row in question_errors(qid)
                if row.get("kind") != "response_state" and row.get("pattern")
            }
            if own_patterns:
                same_cnt = len({
                    int(row.get("student_id") or 0)
                    for row in (error_records.get(qid) or {}).get("records") or []
                    if int(row.get("student_id") or 0) in peers
                    and row.get("kind") != "response_state" and row.get("pattern")
                    and _wrong_way_text(row) in own_patterns
                })
                if same_cnt >= 2:
                    return f'<span class="v2-peer">本班 {same_cnt}/{class_n} 人同错</span>'
            if len(peers) >= 2:
                return f'<span class="v2-peer">本班 {len(peers)}/{class_n} 人本题失分</span>'
        if qids and lost_sum > 0:
            return f'<span class="v2-peer">关联题失 {fmt_num(lost_sum)} 分</span>'
        return ""

    def render_mistake_pills(qids: list[str]) -> str:
        ordered = sorted(qids, key=lambda q: question_id_coordinates(q) or (10**9, 0))
        return "".join(question_pill_html(q, rec_by_qid, ordered) for q in ordered)

    suggestions = _narrative_items(narrative, "suggestions")
    problem_pairs = []
    for idx, problem in enumerate(_narrative_items(narrative, "problems")):
        if not isinstance(problem, dict) or not all(
            _narrative_text(problem.get(field)) for field in ("title", "detail")
        ):
            continue
        suggestion = suggestions[idx] if idx < len(suggestions) and isinstance(suggestions[idx], dict) else None
        if qids := _follow_up_question_ids(problem, suggestion, student, info_by_qid):
            problem_pairs.append((problem, suggestion, qids))
        if len(problem_pairs) == 3:
            break
    covered_qids: set[str] = set()
    mcards: list[str] = []
    if problem_pairs:
        for problem, suggestion, qids in problem_pairs:
            covered_qids.update(qids)
            lost_sum = sum(r.lost_points for r in scored_records if r.question_id in qids)
            recurrence_rows: list[Any] = []
            _, error_recur = error_recurrence(qids)
            for q in qids:
                for p in points_by_qid.get(q, []):
                    for row in p["recur"]:
                        if row not in recurrence_rows:
                            recurrence_rows.append(row)
            if error_recur:
                recurrence_rows = error_recur
            badge = '<span class="pmissed">以前也错过</span>' if recurrence_rows else ""
            fact = _narrative_text(problem.get("parent_summary")) or _narrative_text(problem.get("detail"))
            action = (
                _narrative_text((suggestion or {}).get("first_action"))
                or _narrative_text((suggestion or {}).get("detail"))
                or "先重看相关失分题，再对照解法独立订正。"
            )
            parent_help = _narrative_text((suggestion or {}).get("parent_help"))
            help_html = (
                f'<div class="v2-mhelp"><b>家长：</b>{_report_inline_math(_report_display_text(parent_help))}</div>'
                if parent_help else ""
            )
            pills = render_mistake_pills(qids)
            mcards.append(
                f'<div class="v2-mcard">'
                f'<div class="v2-mhead"><span class="v2-mtitle">{esc(_report_display_text(_narrative_text(problem.get("title"))))}</span>'
                f'{badge}{peer_badge_for(qids, lost_sum)}</div>'
                f'<div class="v2-mfact">{_report_inline_math(_report_display_text(fact))}</div>'
                f'<div class="v2-mact"><i class="v2-msq"></i><div><b>先改：</b>{_report_inline_math(_report_display_text(action))}</div></div>'
                f'{help_html}'
                + (f'<div class="v2-qpills">{pills}</div>' if pills else "")
                + '</div>'
            )
    else:
        lost = [r for r in scored_records if r.lost]
        if not lost:
            mcards.append('<div class="dgreen">这次没有失分，保持现在的做题习惯。</div>')
        else:
            by_parent: dict[str, list[StudentQuestionRecord]] = {}
            for r in lost:
                by_parent.setdefault(parent_question_id(r.question_id), []).append(r)
            ordered_groups = sorted(
                by_parent.items(),
                key=lambda kv: (-sum(r.lost_points for r in kv[1]), question_id_coordinates(kv[0]) or (10**9, 0)),
            )
            for parent, recs in ordered_groups[:3]:
                qids = [r.question_id for r in recs]
                covered_qids.update(qids)
                lost_sum = sum(r.lost_points for r in recs)
                _, recurrence_rows = error_recurrence(qids)
                badge = '<span class="pmissed">以前也错过</span>' if recurrence_rows else ""
                errs = list(dict.fromkeys(error_label(r.question_id) for r in recs if error_label(r.question_id)))
                comments = list(dict.fromkeys(c for r in recs if (c := _real_teacher_comment(r))))
                if errs:
                    fact = f"错在：{'；'.join(errs)}（AI 辅助）。"
                elif comments:
                    fact = f"老师批语：{'；'.join(comments[:2])}"
                else:
                    fact = f"{len(recs)}个小问有失分，点题号查看原卷与解析。"
                pills = render_mistake_pills(qids)
                mcards.append(
                    f'<div class="v2-mcard">'
                    f'<div class="v2-mhead"><span class="v2-mtitle">{esc(_lost_group_label(parent, student, info_by_qid))}</span>'
                    f'{badge}{peer_badge_for(qids, lost_sum)}</div>'
                    f'<div class="v2-mfact">{_report_inline_math(fact)}</div>'
                    f'<div class="v2-mact"><i class="v2-msq"></i><div><b>先改：</b>对照原卷和参考解法独立重做失分步骤。</div></div>'
                    f'<div class="v2-qpills">{pills}</div></div>'
                )

    extra_lost = [r for r in scored_records if r.lost and r.question_id not in covered_qids]
    fold_html = ""
    if extra_lost:
        extra_ids = [r.question_id for r in extra_lost]
        mini_rows = []
        for r in extra_lost:
            hint = error_label(r.question_id) or _real_teacher_comment(r) or "点击题号查看原卷与解法"
            mini_rows.append(
                f'<div class="v2-mini-row"><div><b>{esc(_question_display_label(r.question_id))}</b> '
                f'<span class="v2-sub">{_report_inline_math(_personal_report_text(hint))}</span></div>'
                f'{question_pill_html(r.question_id, rec_by_qid, extra_ids)}</div>'
            )
        fold_html = (
            f'<details class="v2-fold"><summary>展开其余 {len(extra_lost)} 道失分题与原卷</summary>'
            f'<div class="v2-fold-body">{"".join(mini_rows)}</div></details>'
        )
    pending_sort_note = (
        '<div class="note" style="margin-top:8px">以下按失分排序；AI 重点建议整理后显示。</div>'
        if pending_ai and not problem_pairs else ""
    )

    # ---- 第3屏：本学期长期薄弱点 ----
    try:
        portrait_view = build_portrait_view(data, student, history)
        card_weakness = long_term_weakness_card_html(
            portrait_view, student_key_steps, history, student=student, current_sid=data.session_id,
        )
    except Exception as exc:
        logging.getLogger(__name__).warning(
            "optional operation unavailable: long_term_weakness (%s)", type(exc).__name__)
        card_weakness = ""

    # ---- 第4屏：重点题型共性卡点 ----
    try:
        card_bottlenecks = common_bottlenecks_card_html(
            data, student, class_step_diagnosis, error_state, error_map,
        )
    except Exception as exc:
        logging.getLogger(__name__).warning(
            "optional operation unavailable: common_bottlenecks (%s)", type(exc).__name__)
        card_bottlenecks = ""

    # ---- 打印专用附录 ----
    appendix = _lost_appendix_html(
        student, info_by_qid, analysis_by_qid, shots, error_map=error_map, review_links=review_links,
        step_diagnoses=step_diagnoses,
    )
    card_f = f'<div class="card report-print-only"><h2>失分题详解</h2>{appendix}</div>' if appendix else ""
    printed_parents = {parent_question_id(record.question_id) for record in student.records if record.lost}
    remaining_sources = {key: group for key, group in shots.items()
                         if not any(parent in printed_parents for parent in group["parents"])}

    released_note = '<div class="card">原卷已释放，无法显示作答图；分数与批语不受影响</div>' if originals_released else ""
    review_script = _PERSONAL_REVIEW_JS if review_links else ""
    keyboard_script = _PERSONAL_KEYBOARD_JS if online and not streaming else ""
    time_label = 'AI 分析保存时间' if narrative is not None else '页面生成时间'
    generated_at = (str(narrative_saved_at or '未记录').replace('T', ' ')[:16]
                    if narrative is not None else datetime.now().strftime('%Y-%m-%d %H:%M'))
    ready_script = (
        'document.getElementById("report-details-loading").remove();document.querySelector(".qgrid").inert=false;'
        if streaming else ""
    )
    return f"""{_report_math_assets() if streaming else ''}{pending_sort_note}<div class="v2-list">{''.join(mcards)}</div>{fold_html}{''.join(templates)}
</div>
{released_note}
{card_weakness}
{card_bottlenecks}
{card_f}
<footer>
<p>标“{esc(AI_DISCLAIMER)}”或“AI 辅助”的内容由 AI 辅助生成，仅供参考。班级对比只用匿名统计。{time_label}：{esc(generated_at)}。</p>
</footer>
</div>
{_shot_sources_html(remaining_sources)}
<dialog class="shot-viewer" id="report-shot-viewer">
<div class="shot-viewer-head"><span>原尺寸作答截图，可滚动查看</span><button type="button" data-close-shot>关闭截图</button></div>
<div class="shot-viewer-scroll"></div>
</dialog>
<script>{ready_script}{_PERSONAL_KATEX_JS}{_PERSONAL_GRID_JS}{PORTRAIT_JS}{_PERSONAL_PRINT_JS}{review_script}{keyboard_script}</script>
</body>
</html>
"""


# ---------------------------------------------------------------------------
# 生成器与 preflight
# ---------------------------------------------------------------------------


def render_saved_narrative(narrative: dict[str, Any], *, title: str, owner: str,
                           session_name: str, generated_at: str | None = None) -> str:
    """没有当前成绩时展示适用于学生的保存正文。"""
    labels = {'strengths': '已掌握的内容', 'problems': '需要关注', 'suggestions': '训练建议',
              'question_analyses': '逐题分析', 'key_findings': '主要发现', 'common_issues': '共性问题',
              'student_notes': '学生情况', 'grouping_advice': '分组建议', 'summary': '分析说明',
              'title': '主题', 'detail': '说明', 'feedback': '作答分析', 'question_id': '题号',
              'parent_summary': '学习情况', 'first_action': '先做什么',
              'completion_check': '完成要求', 'full_solution': '完整解答', 'solution_steps': '解题步骤',
              'parent_help': '家长协助', 'timeframe': '时间安排'}
    def content(value):
        if isinstance(value, dict):
            return ''.join(f'<section><h3>{esc(labels.get(key, key))}</h3>{content(item)}</section>'
                           for key, item in value.items())
        if isinstance(value, list):
            return '<ul>' + ''.join(f'<li>{content(item)}</li>' for item in value) + '</ul>'
        return _report_paragraphs(value)
    heading = f'{owner} · {title}'
    return (f'<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>{esc(heading)}</title>'
            '<meta name="viewport" content="width=device-width,initial-scale=1">'
            '<style>body{font:16px/1.7 system-ui,sans-serif;max-width:900px;margin:32px auto;padding:0 24px;'
            'color:#24323a;overflow-wrap:anywhere}h1{font-size:26px}h3{font-size:17px}section{margin:18px 0}'
            'li{margin:10px 0}.note{color:#61717a;background:#f1f5f6;padding:12px}</style>'
            f'<body><h1>{esc(heading)}</h1><p>{esc(session_name)}</p>'
            f'<p class="note">已保存的正文。当前没有可展示的成绩，仍可查看这份内容。'
            f'生成时间：{esc(str(generated_at or "未记录"))}。</p>{content(narrative)}</body></html>')


class AnalysisReportGenerator:
    """契约与 ReportGenerator 一致：(repositories, output_dir) 构造，导出返回 Path。"""

    def __init__(
        self,
        db: GradingRepositoryAccess | Path,
        output_dir: Path,
        *,
        llm_client_factory: Callable[[], Any] | None = None,
        data_root: Path | None = None,
        reports_dir: Path | None = None,
    ) -> None:
        self.repositories = (
            open_grading_repositories(Path(db))
            if isinstance(db, Path)
            else as_grading_repositories(db)
        )
        self.db_path = self.repositories.db_path
        self.output_dir = Path(output_dir)
        self.llm_client_factory = llm_client_factory
        self.data_root = data_root or infer_data_root(self.db_path)
        # 受控 reports 目录：读取 .class_analysis 里的学生错因记录；缺省时不展示归类。
        self.reports_dir = Path(reports_dir) if reports_dir is not None else None
        self._llm_client: Any = None
        self._llm_client_resolved = False
        # 最近一次个人报告导出写入集中提示清单后的条目总数（无 reports_dir 时为 0）。
        self.last_personal_summary = dict(generated=0, failed=0, skipped=0)
        self.last_personal_files = {}
        self.last_personal_missing = []

    def export_session(
        self,
        session_id: int,
        report_type: str,
        *,
        student_ids: set[int] | None = None,
        html_only: bool = False,
        narrative_mode: str = "generate",
        regenerate_existing: bool = False,
        progress_callback=None,
        cancel_check=None,
    ) -> Path:
        """默认返回下载 ZIP；html_only 返回只含各学生 HTML 的目录。"""
        if report_type not in ANALYSIS_REPORT_TYPES:
            raise ValueError(f"不支持的分析报告类型: {report_type}")
        self.output_dir.mkdir(parents=True, exist_ok=True)
        sampled_at = datetime.now().isoformat(timespec="seconds")
        # Capture the source revision before reading any scores for the prompt.
        score_revisions = (self.repositories.reports.score_revisions(session_id)
                           if self.reports_dir is not None and narrative_mode == "generate" else {})
        data = assemble_session_analysis(
            self.repositories,
            int(session_id),
            data_root=self.data_root,
        )
        return self._export_personal(data, sampled_at=sampled_at, score_revisions=score_revisions,
            student_ids=student_ids, html_only=html_only,
            narrative_mode=narrative_mode, regenerate_existing=regenerate_existing, progress_callback=progress_callback, cancel_check=cancel_check)

    def _client(self) -> Any:
        # 未配置内容生成模型时返回 None，全部报告降级为无 AI 叙述版，
        # 不静默改用阅卷模型（方案 §5）。
        if not self._llm_client_resolved:
            self._llm_client_resolved = True
            self._llm_client = (
                self.llm_client_factory()
                if self.llm_client_factory is not None
                else None
            )
        return self._llm_client

    def _narrative(
        self,
        *,
        prompt: str,
        max_output_tokens: int,
        image_blobs: list[bytes] | None = None,
    ) -> dict[str, Any] | None:
        """恰好调用 1 次模型；写回 PersonalReportStore 由调用方在主线程完成。"""
        client = self._client()
        if client is None:
            return None
        try:
            options = {"max_output_tokens": max_output_tokens}
            if image_blobs:
                narrative = client.json_from_images_once(
                    prompt, image_blobs,
                    use_config_client=True,
                    extra_kwargs=options, response_format=PERSONAL_RESPONSE_FORMAT,
                )
            else:
                narrative = client.json_from_text(prompt, extra_kwargs=options, response_format=PERSONAL_RESPONSE_FORMAT)
        except Exception as exc:
            logging.getLogger(__name__).warning(
                "optional operation unavailable: _narrative (%s)", type(exc).__name__,
            )
            # 超时或返回不符合报告结构时，交给报告流程处理本次失败。
            return None
        return narrative if isinstance(narrative, dict) else None

    def _export_saved_personal(self, data, *, student_ids=None, html_only=False,
                               progress_callback=None, cancel_check=None) -> Path:
        """导出保存正文，不依赖当前成绩完整性，也不解析模型配置。"""
        from backend.personal_reports import render_personal_report
        from backend.report_results import PersonalReportStore

        saved = PersonalReportStore(self.reports_dir).list(data.session_id) if self.reports_dir is not None else {}
        identities = {student.student_id: dict(student_name=student.student_name,
            student_code=student.student_code, class_name=student.class_name) for student in data.students}
        identities.update({int(item['student_id']): dict(item) for item in data.skipped})
        selected_ids = sorted(student_ids if student_ids is not None else set(identities) | set(saved))
        staging = self.output_dir / 'personal_reports'
        staging.mkdir(parents=True, exist_ok=True)
        self.last_personal_files = {}
        self.last_personal_missing = []
        self.last_personal_summary = dict(generated=0, failed=0, skipped=0)
        used_names = set()
        skipped_reasons = {int(item['student_id']): item['reason'] for item in data.skipped}
        for index, student_id in enumerate(selected_ids, 1):
            if cancel_check is not None:
                cancel_check()
            entry = saved.get(student_id) or {}
            identity = dict(entry.get('source') or {})
            identity.update(identities.get(student_id) or {})
            identity = dict(student_name=identity.get('student_name') or f'学生{student_id}',
                            student_code=identity.get('student_code') or str(student_id),
                            class_name=identity.get('class_name') or '未分班')
            if not isinstance(entry.get('narrative'), dict):
                self.last_personal_missing.append(dict(student_id=student_id, **identity, reason=entry.get('read_error') or skipped_reasons.get(student_id) or '未生成'))
                self.last_personal_summary['skipped'] += 1
            else:
                name = (f"{safe_filename_fragment(identity['student_code'], '学号')}_"
                        f"{safe_filename_fragment(identity['student_name'], '姓名')}_个人报告.html")
                if name in used_names:
                    name = name.replace('.html', f'_{student_id}.html')
                used_names.add(name)
                target = staging / name
                try:
                    html_text = render_personal_report(self.repositories, data.session_id, student_id,
                                                        self.reports_dir, online=False)
                    with track_storage_paths(self.data_root or self.output_dir, target):
                        target.write_text(html_text, encoding='utf-8')
                    self.last_personal_files[student_id] = target
                    self.last_personal_summary['generated'] += 1
                except (OSError, ValueError) as error:
                    unavailable = str(error) == "personal_report_unavailable"
                    self.last_personal_missing.append(dict(
                        student_id=student_id, **identity,
                        reason=skipped_reasons.get(student_id, '本场报告不可用') if unavailable else '渲染失败',
                    ))
                    self.last_personal_summary['skipped' if unavailable else 'failed'] += 1
            if progress_callback is not None:
                progress_callback(index)
        if html_only:
            return staging
        checklist = staging / '未生成清单.txt'
        lines = [f"场次：{data.session_name}", '未生成个人报告的学生清单']
        lines.extend(f"{item['class_name']} {item['student_code']} {item['student_name']}：{item['reason']}"
                     for item in self.last_personal_missing)
        if not self.last_personal_missing:
            lines.append('无')
        with track_storage_paths(self.data_root or self.output_dir, checklist):
            checklist.write_text('\n'.join(lines) + '\n', encoding='utf-8')
        target = self.output_dir / session_export_path_name(data.session_name, '个人分析报告', 'zip',
                    datetime.now().strftime('%Y%m%d_%H%M%S'))
        with track_storage_paths(self.data_root or self.output_dir, target), zipfile.ZipFile(target, 'w', zipfile.ZIP_DEFLATED) as archive:
            _write_personal_zip(archive, [*self.last_personal_files.values(), checklist])
        return target

    def _export_personal(
        self,
        data: SessionAnalysisData,
        *,
        sampled_at: str,
        score_revisions: dict[int, int],
        student_ids: set[int] | None = None,
        html_only: bool = False,
        narrative_mode: str = "generate",
        regenerate_existing: bool = False,
        progress_callback=None,
        cancel_check=None,
    ) -> Path:
        if narrative_mode == 'cache_only':
            return self._export_saved_personal(data, student_ids=student_ids, html_only=html_only,
                                              progress_callback=progress_callback, cancel_check=cancel_check)
        if not data.students:
            raise ValueError("该场次没有可生成个人报告的学生。")
        enrich_personal_questions(self.repositories, data, self.data_root)
        enrich_personal_knowledge(self.repositories, data, self.data_root, student_ids=student_ids)
        regions = load_session_regions(
            self.repositories,
            data.session_id,
            data_root=self.data_root,
        )
        staging_subdir = self.output_dir / "personal_reports"
        staging_subdir.mkdir(parents=True, exist_ok=True)
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        used_names: set[str] = set()
        report_files: list[Path] = []
        groups = split_session_analysis_by_class(data)
        class_comparisons = {name: _personal_class_comparison(group) for name, group in groups.items()}
        scoped_students = [
            (group, student)
            for group in groups.values()
            for student in group.students
            if student_ids is None or student.student_id in student_ids
        ]
        if not scoped_students and narrative_mode != "cache_only":
            raise ValueError("所选学生没有可生成个人报告的成绩。")
        session_data = data
        bank_path = question_bank_db_path(Path(self.repositories.db_path))
        class_step_diagnoses: dict[str, Any] = {}
        step_diagnoses: dict[str, Any] = {}
        student_key_steps_by_id: dict[int, dict[str, Any]] = {}
        if bank_path is not None:
            from backend.reporting.personal_portrait import read_student_key_steps
            from backend.step_diagnosis import build_session_step_diagnosis
            class_step_diagnoses = {
                name: build_session_step_diagnosis(
                    self.repositories, data.session_id,
                    student_ids=[s.student_id for s in group.students],
                    question_bank_path=bank_path,
                )
                for name, group in groups.items()
            }
            for diag in class_step_diagnoses.values():
                step_diagnoses.update(diag.students)
            session_row = self.repositories.sessions.get_grading_session(data.session_id) or {}
            volume = str(session_row.get("curriculum_volume_id") or "").strip()
            if volume:
                student_key_steps_by_id = {
                    student.student_id: read_student_key_steps(bank_path, volume, student.student_id)
                    for _group, student in scoped_students
                }
        # Resolve once on the caller thread. Only model work runs in workers;
        # repository access, result-store writes, image preparation and rendering
        # stay on this thread.
        from backend.report_results import PersonalReportStore
        personal_store = PersonalReportStore(self.reports_dir) if self.reports_dir is not None else None
        previous_by_student = dict(personal_store.iter_entries(
            data.session_id, (student.student_id for _group, student in scoped_students),
        )) if personal_store is not None else {}
        blocked_read_errors = {
            student_id: saved['read_error']
            for student_id, saved in previous_by_student.items()
            if not regenerate_existing and saved.get('read_error') and not isinstance(saved.get('narrative'), dict)
        }
        scoped_students = [(group, student) for group, student in scoped_students
                           if student.student_id not in blocked_read_errors]
        self.last_personal_files = {}
        self.last_personal_missing = [dict(item) for item in data.skipped
            if student_ids is None or int(item["student_id"]) in student_ids]
        self.last_personal_missing.extend(dict(student_id=student_id, student_name=f'学生{student_id}',
            student_code=str(student_id), class_name='未分班', reason=read_error)
            for student_id, read_error in blocked_read_errors.items())
        self.last_personal_summary = dict(
            generated=0, failed=0, skipped=len(self.last_personal_missing), render_failed=0,
        )
        all_cached = all(
            not regenerate_existing and isinstance(previous_by_student.get(student.student_id, {}).get("narrative"), dict)
            for _group, student in scoped_students
        )
        client = None if all_cached else self._client()
        # 同教学学期历次成绩每次导出只读取一轮，渲染时按学生取用。
        histories = _load_student_histories(
            self.repositories, session_data, self.data_root
        )
        # 错因整理产物：本场学生×题记录 + 历次同类/同错法场次索引。
        # 未整理的题不返回记录，报告相应位置不显示错误类型。
        error_state: dict[str, Any] = {}
        error_sources: list[dict[str, Any]] = []
        history_error_index: dict[int, Any] = {}
        if self.reports_dir is not None:
            from backend.class_analysis import (
                ClassAnalysisStateStore,
                _index_saved_error_records,
                build_cause_inputs,
                student_error_map,
            )

            store = ClassAnalysisStateStore(self.reports_dir)
            error_state = store.load(data.session_id) or {}
            error_sources = build_cause_inputs(data)
            history_error_index = _load_personal_error_histories(
                self.repositories, histories, data.session_id, self.reports_dir, self.data_root,
            )
            error_index = _index_saved_error_records(error_state, data, error_sources) if scoped_students else {}
            error_maps = {
                student.student_id: student_error_map(error_state, student, error_sources, data, _prepared=error_index)
                for _group, student in scoped_students
            }
        else:
            error_maps = {}
        execution = getattr(getattr(client, "config_gateway", None), "execution_snapshot", None)
        # 并发数跟随 AI 服务设置页的并发配置（自动=20、自定义=N、保守=1）；
        # 网关仍按实际限速节流。
        parallel_limit = max(1, int(getattr(execution, "max_in_flight", 1)))

        def prepare(executor, data, student):
            paper_context = _student_paper_context(self.repositories, data, student)
            shots = capture_lost_question_shots(
                self.repositories, data, student, regions=regions,
                data_root=self.data_root, paper_context=paper_context,
            )
            cached = None if regenerate_existing else previous_by_student.get(student.student_id, {}).get("narrative")
            if cached is None:
                images, image_map = _personal_image_inputs(data, student, shots, paper_context, self.data_root)
                payload = build_personal_payload(
                    data, student,
                    class_comparison=class_comparisons[student.class_name],
                    error_map=error_maps.get(student.student_id),
                )
                payload["image_map"] = image_map
                payload["material_notes"] = student.material_notes
                future = executor.submit(
                    self._narrative,
                    prompt=build_report_prompt(PERSONAL_SYSTEM_PROMPT, payload),
                    max_output_tokens=personal_output_token_limit(),
                    image_blobs=images,
                )
            else:
                future = executor.submit(lambda value=cached: value)
            filename = (
                f"{safe_filename_fragment(student.student_code, '未知学号')}"
                f"_{safe_filename_fragment(student.student_name, '未知姓名')}"
                "_个人报告.html"
            )
            if filename in used_names:
                filename = filename.replace(".html", f"_{student.student_id}.html")
            used_names.add(filename)
            report_path = staging_subdir / filename
            return future, (data, student, shots, report_path, cached is not None)

        students = iter(scoped_students)
        processed = 0
        with ThreadPoolExecutor(
            max_workers=parallel_limit, thread_name_prefix="personal-report"
        ) as executor:
            pending = {}
            while True:
                # Bound prepared images as well as in-flight model requests.
                while len(pending) < parallel_limit:
                    if cancel_check is not None:
                        cancel_check()
                    entry = next(students, None)
                    if entry is None:
                        break
                    future, context = prepare(executor, *entry)
                    pending[future] = context
                if not pending:
                    break
                completed, _ = wait(pending, return_when=FIRST_COMPLETED)
                for future in completed:
                    data, student, shots, report_path, from_store = pending.pop(future)
                    history_index = history_error_index.get(student.student_id)
                    error_history = history_index or None
                    narrative = future.result()
                    if narrative is not None and not from_store:
                        lost_ids = {record.question_id for record in student.records if record.lost}
                        try:
                            _validate_personal_question_ids(narrative, lost_ids)
                            for item in narrative["question_analyses"]:
                                for field in ("solution_steps", "solution_source", "full_solution"):
                                    item.pop(field, None)
                        except ValueError as error:
                            self.last_personal_missing.append(dict(student_id=student.student_id,
                                student_name=student.student_name, student_code=student.student_code,
                                class_name=student.class_name, reason=str(error)))
                            narrative = None
                    attempt_failed = narrative is None and not from_store
                    stored_entry = previous_by_student.get(student.student_id)
                    if cancel_check is not None:
                        cancel_check()
                    if attempt_failed:
                        narrative = (stored_entry or {}).get("narrative")
                    if isinstance(narrative, dict):
                        narrative = personal_report_narrative(narrative)
                    if (
                        personal_store is not None
                        and narrative_mode == "generate"
                        and narrative is not None
                        and not from_store and not attempt_failed
                    ):
                        try:
                            stored_entry = personal_store.save(
                                data.session_id,
                                student.student_id,
                                narrative=narrative,
                                source=dict(session_name=data.session_name, student_name=student.student_name,
                                            student_code=student.student_code, class_name=student.class_name),
                                generated_at=sampled_at,
                                score_revision=score_revisions.get(student.student_id, 0),
                            )
                        except (OSError, ValueError, TypeError):
                            logging.getLogger(__name__).warning(
                                "could not save generated personal report", exc_info=True)
                            attempt_failed = True
                            narrative = (stored_entry or {}).get("narrative")
                            if isinstance(narrative, dict):
                                narrative = personal_report_narrative(narrative)
                    outcome = "failed" if attempt_failed else ("skipped" if from_store else "generated")
                    self.last_personal_summary[outcome] += 1
                    from backend.files.session_originals import originals_state
                    try:
                        display_assets: dict = {}
                        display_shots = capture_lost_question_shots(
                            self.repositories, data, student, regions=regions,
                            data_root=self.data_root, include_full=True,
                            page_assets=display_assets,
                        )
                        html_text = _render_personal_html(
                            data,
                            student,
                            narrative,
                            display_shots,
                            history=histories.get(student.student_id, []),
                            error_map=error_maps.get(student.student_id),
                            error_history=error_history,
                            step_diagnoses=step_diagnoses.get(student.student_id),
                            originals_released=self.data_root is not None and originals_state(self.data_root, data.session_id) in {"clearing", "cleared"},
                            page_assets=display_assets,
                            narrative_saved_at=(stored_entry or {}).get("generated_at"),
                            class_step_diagnosis=class_step_diagnoses.get(data.class_name),
                            student_key_steps=student_key_steps_by_id.get(student.student_id),
                            error_state=error_state,
                        )
                        with track_storage_paths(self.data_root or self.output_dir, report_path):
                            report_path.write_text(html_text, encoding="utf-8")
                        self.last_personal_files[student.student_id] = report_path
                        report_files.append(report_path)
                    except Exception:
                        self.last_personal_summary["render_failed"] += 1
                        self.last_personal_missing.append(dict(student_id=student.student_id, student_name=student.student_name,
                            student_code=student.student_code, class_name=student.class_name, reason="渲染失败"))
                    processed += 1
                    if progress_callback is not None:
                        progress_callback(processed)
                    if cancel_check is not None:
                        cancel_check()

        data = session_data

        if html_only:
            return staging_subdir

        checklist_lines = [
            "未生成个人报告的学生清单",
            f"场次：{data.session_name}",
            "",
        ]
        if self.last_personal_missing:
            checklist_lines.extend(
                f"{item['class_name']} {item['student_code']} {item['student_name']}：{item['reason']}"
                for item in self.last_personal_missing
            )
        else:
            checklist_lines.append("无")
        checklist_path = staging_subdir / "未生成清单.txt"
        with track_storage_paths(self.data_root or self.output_dir, checklist_path):
            checklist_path.write_text("\n".join(checklist_lines) + "\n", encoding="utf-8")

        zip_path = self.output_dir / session_export_path_name(
            data.session_name,
            "个人分析报告",
            "zip",
            timestamp,
        )
        with track_storage_paths(self.data_root or self.output_dir, zip_path), zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as archive:
            _write_personal_zip(archive, [*report_files, checklist_path])
        return zip_path


def plan_cause_calls(
    db: GradingRepositoryAccess | Any,
    session_id: int,
    *,
    reports_dir: Path,
    retry_failed: bool,
    regenerate_existing: bool = False,
    cause_data: SessionAnalysisData | None = None,
    prepared_data: SessionAnalysisData | None = None,
    prepare_data: Callable[[], SessionAnalysisData] | None = None,
) -> dict[str, Any]:
    """错因整理的工作量预估，与 run_cause_analysis 同口径的跳题/重试规则。

    retry_failed=False 对应导出前置阶段与自动管线：失败题不重发；
    已保存的整理结果照常复用，不按输入内容或分析方法变化重做。
    统一错法名的小调用只在存在模型调用时出现（fresh 只来自模型结果）；
    只要有一题需要发模型就按 +1 计入 call_count。
    prepare_data 可延迟补齐模型输入所需的题面与作答，只在有待整理题目时调用。
    """
    from backend.class_analysis import (
        CAUSE_NAME_MERGE_PROMPT,
        ClassAnalysisStateStore,
        assemble_cause_data,
        build_cause_inputs,
        cause_analysis_prompt,
        cause_question_needs_attempt,
        known_cause_patterns,
        plan_cause_question,
    )
    from backend.error_patterns import (
        CHOICE_TYPES,
        OPTION_ANALYSIS_PROMPT,
        bank_confirmed_triggers,
        build_option_analysis_input,
        session_bank_context,
    )

    repositories = as_grading_repositories(db)
    store = ClassAnalysisStateStore(Path(reports_dir))
    state = store.load(int(session_id)) or {}
    stored = (state.get("cause_analysis") or {}).get("questions") or {}
    if cause_data is None:
        cause_data = prepared_data or assemble_session_analysis(repositories, int(session_id), page_only=True)
    from backend.score_import.context import is_import_session_data_root

    data_root = infer_data_root(repositories.db_path)
    option_only = is_import_session_data_root(data_root, session_id)
    qb_path = question_bank_db_path(repositories.db_path)
    bank_context = session_bank_context(qb_path, int(session_id)) if option_only else {}
    qtypes = {info.question_id: str(info.question_type or "") for info in cause_data.questions
              if not option_only or (info.question_type in CHOICE_TYPES
                                     and parent_question_id(info.question_id) in bank_context)}
    eligible = {
        record.question_id for student in cause_data.students for record in student.records
        if record.lost and not (record.teacher_step_reviewed and not record.failed_steps)
    } & qtypes.keys()
    pending = {
        qid for qid in eligible
        if cause_question_needs_attempt(stored.get(qid) or {}, retry_failed=retry_failed,
                                        regenerate_existing=regenerate_existing)
    }
    if not pending:
        return {"total_questions": len(eligible), "pending_questions": 0, "pending_question_ids": [],
                "call_count": 0, "estimated_tokens": 0}
    # 只有可能进入整理的题目才准备题面与模型输入；已存成功结果只读状态。
    if not option_only:
        bank_context = session_bank_context(qb_path, int(session_id))
    if prepared_data is None:
        prepared_data = (
            prepare_data() if prepare_data is not None
            else assemble_cause_data(repositories, int(session_id), include_markup=False)
        )
    confirmed_by_bank = bank_confirmed_triggers(
        qb_path,
        sorted({bid for ctx in bank_context.values() for bid in ctx["bank_ids"]}),
    )
    sources = build_cause_inputs(
        prepared_data,
        question_ids=pending,
        known_patterns=known_cause_patterns(
            store, qb_path, int(session_id), state=state,
            rubric=getattr(prepared_data, "rubric", None),
            bank_context=bank_context, confirmed_by_bank=confirmed_by_bank,
        ),
    )
    pending_question_ids = []
    call_count = 0
    fresh_name_call_possible = False
    merge_terms = {}
    estimated_tokens = 0
    for source in sources:
        plan = plan_cause_question(
            store, int(session_id), source,
            qtype=qtypes.get(source["question_id"], ""),
            ctx=bank_context.get(parent_question_id(source["question_id"])) or {},
            confirmed_by_bank=confirmed_by_bank,
            question_bank_path=qb_path,
            retry_failed=retry_failed,
            regenerate_existing=regenerate_existing,
            option_only=option_only,
        )
        if plan["path"] == "skip":
            continue
        pending_question_ids.append(source["question_id"])
        if not plan["needs_call"]:
            continue
        call_count += 1
        # 名称归并调用只发生在产生新错法名称的 v3/fill_v3 路径之后；
        # 选项路径不产生新名称，不触发归并调用。
        if plan["path"] in {"v3", "fill_v3"}:
            fresh_name_call_possible = True
            for field in ("known_patterns", "standard_causes", "reserve_causes"):
                for term in source.get(field) or []:
                    merge_terms[field, term.get("name") or term.get("reason")] = term
        if plan["path"] == "option":
            option = plan["option"]
            estimated_tokens += (
                estimate_prompt_tokens(
                    OPTION_ANALYSIS_PROMPT + "\n" + json.dumps(
                        build_option_analysis_input(
                            option["text"], option["correct"],
                            str(source.get("reference_analysis") or "")),
                        ensure_ascii=False)
                ) + 8000
            )
        else:
            estimated_tokens += (
                estimate_prompt_tokens(
                    cause_analysis_prompt(plan.get("pending_source", source), qtypes.get(source["question_id"], ""))
                ) + 12000
            )
    if fresh_name_call_possible:
        # 新名称和具体表现要等逐题回执才能确定，先计入已知词条、提示词和回复预留。
        estimated_tokens += estimate_prompt_tokens(
            CAUSE_NAME_MERGE_PROMPT + json.dumps(list(merge_terms.values()), ensure_ascii=False)
        ) + 2000
    return {
        "total_questions": len(eligible),
        "pending_questions": len(pending_question_ids),
        "pending_question_ids": pending_question_ids,
        "call_count": call_count + (1 if fresh_name_call_possible else 0),
        "estimated_tokens": estimated_tokens,
    }


def build_analysis_preflight(
    db: GradingRepositoryAccess | Any,
    session_id: int,
    report_type: str,
    *,
    reports_dir: Path,
    student_ids: set[int] | None = None,
    include_causes: bool = True,
    regenerate_existing: bool = False,
    prepared_data: SessionAnalysisData | None = None,
) -> dict[str, Any]:
    """生成前的费用与调用预估：错因整理与报告叙述分开计数；只给 token 粗估。

    include_causes=False 时跳过错因整理预估（调用方已单独计算），
    cause_* 字段按 0 返回。cache_hits 统计已保存结果；明确选择重新生成时不复用。
    """
    if report_type not in ANALYSIS_REPORT_TYPES:
        raise ValueError(f"不支持的分析报告类型: {report_type}")
    from backend.report_results import PersonalReportStore

    repositories = as_grading_repositories(db)
    data = prepared_data or assemble_session_analysis(repositories, int(session_id))
    questions_enriched = prepared_data is not None

    def report_data_for_prompts() -> SessionAnalysisData:
        nonlocal questions_enriched
        if not questions_enriched:
            enrich_personal_questions(repositories, data, None, include_images=False, include_markup=False)
            questions_enriched = True
        return data

    eligible = [
        student.student_id for student in data.students
        if student_ids is None or student.student_id in student_ids
    ]
    saved_ids = set()
    blocked_ids = set()
    if not regenerate_existing:
        for sid, entry in PersonalReportStore(reports_dir).iter_entries(session_id, dict.fromkeys(eligible)):
            if isinstance(entry.get("narrative"), dict):
                saved_ids.add(sid)
            elif entry.get("read_error"):
                blocked_ids.add(sid)
    cache_hits = sum(sid in saved_ids for sid in eligible)
    pending = [sid for sid in eligible if sid not in saved_ids and sid not in blocked_ids]
    estimated_tokens = 0
    if pending:
        from backend.class_analysis import ClassAnalysisStateStore, _index_saved_error_records, student_error_map

        error_state = ClassAnalysisStateStore(reports_dir).load(int(session_id)) or {}
        pending_ids = set(pending)
        max_tokens = personal_output_token_limit()
        for group in split_session_analysis_by_class(report_data_for_prompts()).values():
            students = [student for student in group.students if student.student_id in pending_ids]
            if not students:
                continue
            comparison = _personal_class_comparison(group)
            error_index = _index_saved_error_records(error_state, group)
            for student in students:
                payload = build_personal_payload(
                    group, student,
                    class_comparison=comparison,
                    error_map=student_error_map(error_state, student, None, group, _prepared=error_index),
                )
                estimated_tokens += estimate_prompt_tokens(build_report_prompt(PERSONAL_SYSTEM_PROMPT, payload)) + max_tokens

    # 错因整理的工作量与实际任务同口径（见 plan_cause_calls）；报告导出自身
    # 不再执行整理，这里只展示手动补齐所需的预估。
    cause_call_count = 0
    cause_total_questions = 0
    cause_estimated_tokens = 0
    if include_causes and report_type == PERSONAL_ANALYSIS_REPORT_TYPE:
        # 调用方提供的数据可能只包含部分学生，错因仍按全场预估。
        cause_plan = plan_cause_calls(
            repositories,
            int(session_id),
            reports_dir=Path(reports_dir),
            retry_failed=False,
            regenerate_existing=regenerate_existing,
            cause_data=data if prepared_data is None else None,
            prepare_data=report_data_for_prompts if prepared_data is None else None,
        )
        cause_call_count = cause_plan["call_count"]
        cause_total_questions = cause_plan["total_questions"]
        cause_estimated_tokens = cause_plan["estimated_tokens"]

    configured = resolve_content_generation_settings() is not None
    service_name, model_name = content_generation_public_info()
    return {
        "report_type": report_type,
        "configured": configured,
        "service_name": service_name if configured else None,
        "model_name": model_name if configured else None,
        "call_count": len(pending),
        "estimated_total_tokens": estimated_tokens,
        "cache_hits": cache_hits,
        "cause_call_count": cause_call_count,
        "cause_total_questions": cause_total_questions,
        "cause_estimated_tokens": cause_estimated_tokens,
    }
