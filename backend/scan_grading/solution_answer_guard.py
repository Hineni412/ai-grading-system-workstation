from __future__ import annotations

import math
import re
from typing import Any

from backend.scan_grading.answer_normalizer import normalize_answer_text
from backend.question_id_contract import rubric_question_maximum, rubric_scoring_items
from backend.scan_grading.equivalence_engine import read_system_solution

SOLUTION_TYPES = {"proof", "calculation", "comprehensive"}
NON_PROCESS_RESPONSE_MODES = {"exact_objective", "short_answer_points", "visual_construction"}

_STEM_ECHO_PATTERNS = (
    r"是不是定值",
    r"是否为定值",
    r"是否定值",
    r"是不是常量",
    r"是否为常量",
    r"^求证",
    r"^试证明",
    r"^证明.+成立",
    r"^说明.+理由",
    r"^判断.+是否",
)

_ACK_ONLY_RE = re.compile(r"^[是对勾√✓✔]+$")

_PROCESS_EVIDENCE_PATTERNS = (
    r"∵|∴|因为|所以|推出|证得|则得|可得|故有|则有|假设|设",
    r"∠|△|⊥|∥|≌|∽|°|sin|cos|tan",
    r"证明|全等|相似|平行|垂直|辅助线",
    r"[=<>≤≥].*\d|\d.*[=<>≤≥+-]",
    r"\d+\s*[°度]",
)


def extract_observed_text(detail: dict[str, Any]) -> str:
    parts: list[str] = []
    for key in ("observed_answer", "student_answer", "answer_observed"):
        value = detail.get(key)
        if value:
            parts.append(str(value))
    evidence_steps = detail.get("evidence_steps")
    if isinstance(evidence_steps, list):
        parts.extend(str(step) for step in evidence_steps if step)
    assessments = detail.get("step_assessments")
    if isinstance(assessments, list):
        parts.extend(str(step.get("student_evidence") or "") for step in assessments
                     if isinstance(step, dict))
    summary = detail.get("alternative_solution_summary")
    if summary:
        parts.append(str(summary))
    return " ".join(parts).strip()


def _strip_answer_artifacts(text: str) -> str:
    normalized = normalize_answer_text(text)
    if not isinstance(normalized, str):
        return ""
    cleaned = re.sub(r"[√✓✔vV勾]", "", normalized)
    cleaned = re.sub(r"^[（(]?\d+[）)]", "", cleaned)
    cleaned = re.sub(r"^第?\d+问", "", cleaned)
    cleaned = re.sub(r"^[（(]?[一二三123][）)]?", "", cleaned)
    return cleaned.strip(".,，;；:：、。 ")


def classify_non_substantive_solution_answer(answer: str | None) -> str | None:
    text = str(answer or "").strip()
    if not text:
        return "未见有效作答"

    cleaned = _strip_answer_artifacts(text)
    if not cleaned:
        return "仅勾选或涂改痕迹，无有效作答"

    for pattern in _STEM_ECHO_PATTERNS:
        if re.search(pattern, cleaned, flags=re.IGNORECASE):
            remainder = re.sub(pattern, "", cleaned, flags=re.IGNORECASE).strip(".,，;；:：、。 ")
            if not remainder or len(cleaned) <= 30:
                return "仅复述题干，无有效作答"

    if len(cleaned) <= 12 and re.fullmatch(r"(是不是|是否为|是否).+", cleaned):
        return "仅复述题干，无有效作答"

    if len(cleaned) <= 2 and _ACK_ONLY_RE.fullmatch(cleaned):
        return "仅表态或勾选，无证明过程"

    return None


def has_solution_process_evidence(answer: str | None) -> bool:
    text = str(answer or "").strip()
    if len(text) < 3:
        return False
    normalized = normalize_answer_text(text)
    if not isinstance(normalized, str) or not normalized:
        return False
    if any(re.search(pattern, normalized, flags=re.IGNORECASE) for pattern in _PROCESS_EVIDENCE_PATTERNS):
        return True
    if len(normalized) >= 20 and re.search(r"\d", normalized) and re.search(r"[=+\-×÷*/]", normalized):
        return True
    return False


def _rubric_questions(rubric: dict[str, Any]) -> list[Any]:
    """Accept either a whole-paper rubric or a single question node.

    混合批改入口按大题传单个 question 节点；整卷入口传整份 rubric。
    两种形态都应得到同一套评分单元语义。
    """
    if not isinstance(rubric, dict):
        return []
    questions = rubric.get("questions")
    if isinstance(questions, list):
        return questions
    if "question_id" in rubric or isinstance(rubric.get("parts"), list):
        return [rubric]
    return []


def rubric_question_meta(rubric: dict[str, Any], question_id: str) -> tuple[str, float, int]:
    for question in _rubric_questions(rubric):
        if not isinstance(question, dict):
            continue
        qtype = str(question.get("question_type") or "")
        qid = str(question.get("question_id") or "")
        if qid == question_id:
            maximum = rubric_question_maximum(question) or 0.0
            return qtype, maximum, _answer_only_max_from_node(question, maximum)
        parts = question.get("parts")
        if not isinstance(parts, list):
            continue
        for part in parts:
            if not isinstance(part, dict):
                continue
            if str(part.get("part_id") or "") == question_id:
                part_score = dict(rubric_scoring_items(question)).get(question_id) or 0.0
                if "answer_only_max_score" in part:
                    answer_only = _answer_only_max_from_node(part, part_score)
                else:
                    answer_only = _answer_only_max_from_node(question, part_score)
                return qtype, part_score, answer_only
    return "", 0.0, 1


def rubric_response_mode(rubric: dict[str, Any], question_id: str) -> str:
    for question in _rubric_questions(rubric):
        if not isinstance(question, dict):
            continue
        qid = str(question.get("question_id") or "")
        parts = question.get("parts")
        if isinstance(parts, list):
            for part in parts:
                if isinstance(part, dict) and str(part.get("part_id") or "") == question_id:
                    return str(part.get("response_mode") or "").strip().lower()
        if qid == question_id:
            explicit = str(question.get("response_mode") or "").strip().lower()
            if explicit:
                return explicit
            part_modes = {
                str(part.get("response_mode") or "").strip().lower()
                for part in parts
                if isinstance(part, dict) and str(part.get("response_mode") or "").strip()
            } if isinstance(parts, list) else set()
            if part_modes and part_modes <= NON_PROCESS_RESPONSE_MODES:
                return "short_answer_points"
            return "process_required"
    return ""


def response_mode_requires_process(response_mode: str | None) -> bool:
    return str(response_mode or "").strip().lower() not in NON_PROCESS_RESPONSE_MODES


_OBJECTIVE_TYPES = {"choice", "fill_blank", "judgement", "true_false", "direct_answer"}


def part_requires_process(rubric: dict[str, Any], part_id: str) -> bool:
    qtype = rubric_question_meta(rubric, part_id)[0].strip().lower()
    return qtype not in _OBJECTIVE_TYPES and response_mode_requires_process(
        rubric_response_mode(rubric, part_id)
    )


def _answer_only_max_from_node(question: dict[str, Any], max_score: float) -> int:
    default_answer_only = 1
    raw = question.get("answer_only_max_score")
    try:
        answer_only = int(round(float(raw)))
    except (TypeError, ValueError):
        answer_only = default_answer_only
    if max_score > 0:
        return max(0, min(answer_only, int(round(max_score))))
    return max(0, answer_only)


def rubric_scoring_unit_steps(
    rubric: dict[str, Any],
    question_id: str,
) -> list[dict[str, Any]]:
    """Return the rubric steps of the scoring unit addressed by ``question_id``.

    question_id 可以是整题 ID（单元含该题全部步骤），也可以是 part_id
    （单元只含该小问的步骤）。找不到对应评分单元时返回空列表。
    """
    target = str(question_id or "").strip()
    if not target:
        return []
    for question in _rubric_questions(rubric):
        if not isinstance(question, dict):
            continue
        parts = question.get("parts")
        if isinstance(parts, list):
            for part in parts:
                if not isinstance(part, dict):
                    continue
                if str(part.get("part_id") or "").strip() == target:
                    return [
                        {**step, "part_id": str(part.get("part_id") or "")}
                        for step in part.get("steps") or []
                        if isinstance(step, dict)
                    ]
        if str(question.get("question_id") or "").strip() == target:
            steps: list[dict[str, Any]] = []
            if isinstance(parts, list):
                for part in parts:
                    if isinstance(part, dict):
                        steps.extend(
                            {**step, "part_id": str(part.get("part_id") or "")}
                            for step in part.get("steps") or []
                            if isinstance(step, dict)
                        )
            return steps
    return []


_STEP_ACHIEVEMENTS = {"full", "equivalent", "none", "uncertain"}


def _integer_score_or_none(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not number.is_integer() or number < 0:
        return None
    return int(number)


def integer_business_score(value: Any) -> int | None:
    """Normalize a business score (question/step/unit score) to an int.

    业务得分契约：整数或数值上为整数的 ``3.0`` 归一为 ``3``；
    布尔、非有限、非整数或负值返回 ``None``，调用方不得静默
    四舍五入后保存为有效成绩。
    """
    return _integer_score_or_none(value)


def final_simplification_deduction(detail: dict[str, Any], score: float) -> int:
    """A separate, capped presentation deduction; never invent step failures."""
    assessment = detail.get("final_answer_simplification")
    if not isinstance(assessment, dict) or score < 1:
        return 0
    if not (assessment.get("required") is True and assessment.get("equivalent") is True
            and assessment.get("simplified") is False):
        return 0
    if not str(assessment.get("student_evidence") or "").strip() or not str(assessment.get("requirement_evidence") or "").strip():
        return 0
    return 1


_ORDERED_PAIR = re.compile(r"(?:\([A-Za-z],[A-Za-z]\)=)?\([^,()=]+,[^,()=]+\)")
_MISSING_BRACE_ONLY = re.compile(
    r"(?:只|仅)?(?:没有|没写|未(?:写出?|使用|用|加上?)|漏(?:写|加)|缺(?:少|失)?)(?:联立)?左?大括号(?:联立)?"
)


def _is_ordered_pair(text: str) -> bool:
    return _ORDERED_PAIR.fullmatch((normalize_answer_text(text) or "").strip("$。")) is not None


def apply_system_solution_format(
    detail: dict[str, Any],
    *,
    rubric: dict[str, Any],
    question_id: str,
    answer_forms: list[str],
    assessments: list[dict[str, Any]] | None,
    observed_answer: str,
    score: float,
) -> tuple[float, str | None]:
    """Apply the system format rule to the credited result while preserving other points."""
    steps = rubric_scoring_unit_steps(rubric, question_id)
    reference = next(
        (system for text in [*answer_forms, *(step.get("answer_anchor") for step in steps)]
         if (system := read_system_solution(text)) is not None),
        None,
    )
    if reference is None:
        return score, None

    result_step = next(
        (
            step for step in reversed(steps)
            if any(
                (system := read_system_solution(text, allow_unbraced=True)) is not None and reference.matches(system)
                for text in [step.get("answer_anchor"), *(step.get("required_elements") or [])]
            )
        ),
        None,
    )
    if result_step is None and steps and re.search(r"方程组|最终(?:结果|答案)", str(steps[-1].get("core_goal") or "")):
        result_step = steps[-1]
    result = next(
        (step for step in assessments or [] if result_step is not None
         and step["step_id"] == result_step["step_id"]
         and step.get("part_id", result_step["part_id"]) == result_step["part_id"]),
        None,
    )
    texts = (observed_answer, str((result or {}).get("student_evidence") or ""))
    for text in texts:
        final_line = re.split(r"\n|[。∴]|(?:所以|因此|故|解得|解为)\s*[:：]?", text.rstrip("。 \r\n"))[-1].strip()
        for written in dict.fromkeys((text, final_line)):
            system = read_system_solution(written, allow_unbraced=True)
            if system is not None:
                if system.braced or not reference.matches(system):
                    return score, None
                if result is not None and result["achievement"] == "none":
                    missing = re.sub(r"\s+", "", result["missing_or_error"]).strip("。")
                    if not _MISSING_BRACE_ONLY.fullmatch(missing):
                        return score, None
                    step_max = integer_business_score(result_step.get("step_score"))
                    if step_max is not None:
                        result.update(achievement="full", score_awarded=step_max, missing_or_error="",
                                      student_evidence=written, reason="各变量及其数值正确，表达扣分另计。")
                        result.pop("brief", None)
                        result.pop("learning_impact", None)
                        score += step_max
                if result is None and any(step["achievement"] == "none" for step in assessments or []):
                    return score, None
                return score, "missing_braces"
            if _is_ordered_pair(written):
                if answer_only_correct_flag(detail.get("answer_only_correct")) is True:
                    detail["answer_only_correct"] = False
                    return 0, "ordered_pair"
                if result is None:
                    result = next(
                        (step for step in reversed(assessments or []) if _is_ordered_pair(step["student_evidence"])),
                        None,
                    )
                if result is not None:
                    score -= result["score_awarded"]
                    result.update(achievement="none", score_awarded=0, student_evidence=written,
                                  missing_or_error="将方程组的解写成有序数对",
                                  reason="有序数对不满足方程组的解的书写要求。", brief="写成有序数对",
                                  learning_impact="local")
                elif not response_mode_requires_process(rubric_response_mode(rubric, question_id)):
                    score = 0
                return score, "ordered_pair"
    return score, None


def normalize_candidate_scores(value: Any) -> list[dict[str, Any]]:
    """Normalize the model's candidate_scores entries.

    候选分同属业务得分：数值上为整数的 ``8.0`` 归一为 ``8``；
    非整数候选分不进入候选列表，但保留理由与置信度条目。
    """
    if not isinstance(value, list):
        return []
    normalized: list[dict[str, Any]] = []
    for item in value:
        if not isinstance(item, dict):
            continue
        entry = {
            key: item[key]
            for key in ("score", "confidence", "reason")
            if key in item
        }
        if "score" in entry:
            integer = _integer_score_or_none(entry["score"])
            if integer is None:
                entry.pop("score", None)
            else:
                entry["score"] = integer
        if entry:
            normalized.append(entry)
    return normalized


def _only_repeats_scoring_requirement(evidence: str, step: dict[str, Any], observed: str) -> bool:
    quote = (normalize_answer_text(evidence) or "").strip('。！“”"')
    quote = re.sub(r"^(?:有效|学生)?作答体现[:：]?", "", quote).strip('“”"')
    if not quote or quote in observed:
        return False
    requirements = [step.get("core_goal")]
    elements = step.get("required_elements")
    if isinstance(elements, list):
        requirements.extend(elements)
    return any(
        quote == (normalize_answer_text(requirement) or "").strip('。！“”"')
        for requirement in requirements if isinstance(requirement, str)
    )


def single_result_detail(detail, rubric, qid, score):
    """单一结果点和整问一一对应时复用模型已给的分数与作答，不推导步骤或改分。"""
    if rubric_response_mode(rubric, qid) != "short_answer_points":
        return detail
    points = rubric_scoring_unit_steps(rubric, qid)
    if len(points) != 1:
        return detail
    point = points[0]
    maximum = rubric_question_meta(rubric, qid)[1]
    if (not maximum or point.get("step_score") != maximum or score not in (0, maximum)
            or rubric_response_mode(rubric, point["part_id"]) != "short_answer_points"):
        return detail
    steps = detail.get("step_assessments")
    if detail.get("answer_only_correct") is True:
        if not score:
            return detail
        # 只判结果时无过程上限。已有步骤仍逐个校验，不能覆盖矛盾判断。
        detail = {**detail, "answer_only_correct": False}
    if steps != [] or detail.get("prompt_injection_detected") or detail.get("scoring_conflicts"):
        return detail
    blank = detail.get("answer_is_blank_or_no_valid_work") or detail.get("answer_discarded_by_smudge")
    ink = str(detail.get("answer_evidence") or detail.get("observed_answer") or "").strip()
    reason = str(detail.get("deduction_reason") or "").strip()
    if (blank and score) or (not blank and not ink) or (not score and not reason and not blank):
        return detail
    step = dict(part_id=point["part_id"], step_id=point["step_id"], score_awarded=score,
                achievement="full" if score else "none", student_evidence="" if blank else ink,
                evidence_box=None if blank else detail.get("answer_evidence_box"),
                reason="单一结果点按已给满分记录" if score else reason or "无有效作答",
                missing_or_error="" if score else reason or "无有效作答")
    return {**detail, "step_assessments": [step], "_single_result": True}


def grading_request_failure(exc, default):
    """区分未按时收到响应、严格结构被拒和已解析的业务校验失败。"""
    from backend.llm.errors import LLMErrorCategory, classify_llm_error
    from backend.llm.structured_output import LLMResponseFormatError

    if isinstance(exc, LLMResponseFormatError):
        return "response_format_error"
    if classify_llm_error(exc) == LLMErrorCategory.TIMEOUT:
        return "request_timeout"
    return str(exc) or default


def step_failure_code(error, steps):
    """比较快照只存有限类别，不保存可能含作答、步骤编号的报错原文。"""
    if not steps:
        return "empty_steps"
    for marker, code in (
        ("未知步骤", "unknown_step"), ("身份不匹配", "wrong_part"), ("重复", "duplicate_step"),
        ("漏评", "missing_step"), ("得分之和", "step_total"), ("answer_only_correct", "answer_only"),
        ("仅答案", "answer_only"), ("依据", "step_evidence"), ("理由", "step_reason"),
        ("缺失或错误", "step_reason"), ("得分", "step_score"), ("满分", "step_score"),
    ):
        if marker in error:
            return code
    return "invalid_step"


def validate_step_assessments(
    value: Any,
    *,
    rubric: dict[str, Any],
    question_id: str,
    score_awarded: float,
    answer_only_correct: bool = False,
    observed_answer: str | None = None,
) -> tuple[list[dict[str, Any]] | None, str | None]:
    """Validate the model's step_assessments against this rubric scoring unit.

    契约：每个有效步骤恰好一项、step_id 来自本单元 rubric、完成状态在
    full/equivalent/none/uncertain，每个步骤是整点有无的判定点、
    各步得分之和等于该单元 score_awarded。
    提供作答摘录时，缺少卷面引用的评分要求复述转为不确定，保留候选分。
    返回 (规范化明细, None)；契约不满足时返回 (None, 原因)。
    """
    steps = rubric_scoring_unit_steps(rubric, question_id)
    if value is None or answer_only_correct:
        mode = rubric_response_mode(rubric, question_id)
        result_modes = {"short_answer_points", "exact_objective"}
        multiple_answer_items = (
            len(steps) > 1 and mode in result_modes
            and rubric_question_meta(rubric, question_id)[0] not in _OBJECTIVE_TYPES
            and any(rubric_response_mode(rubric, pid) in result_modes for pid in {step["part_id"] for step in steps})
        )
        if multiple_answer_items and answer_only_correct:
            return None, "独立答案项按各项得分，不适用仅答案过程分。"
        if multiple_answer_items:
            return None, "多个独立答案项缺少 step_assessments"
        if value is None and steps and response_mode_requires_process(mode):
            return None, "过程评分缺少 step_assessments"
    if value is None:
        return None, None
    if not isinstance(value, list):
        return None, "step_assessments 不是数组"
    if not steps:
        if value:
            return None, "step_assessments 对应的评分单元不存在"
        return None, None
    step_ids = [str(step.get("step_id") or "").strip() for step in steps]
    ambiguous = {step_id for step_id in step_ids if step_ids.count(step_id) > 1}
    step_by_id = {
        (str(step.get("part_id") or "") if step_ids[index] in ambiguous else "", step_ids[index]): step
        for index, step in enumerate(steps)
    }
    seen: set[tuple[str, str]] = set()
    normalized: list[dict[str, Any]] = []
    process_targets: list[str] = []
    steps_to_review: list[dict[str, Any]] = []
    observed = normalize_answer_text(observed_answer)
    total = 0
    for item in value:
        if not isinstance(item, dict):
            return None, "step_assessments 元素不是对象"
        step_id = str(item.get("step_id") or "").strip()
        part_id = str(item.get("part_id") or "").strip()
        identity = (part_id if step_id in ambiguous else "", step_id)
        step = step_by_id.get(identity)
        if step is None:
            return None, f"step_assessments 含未知步骤 {step_id or '<空>'}"
        if part_id and step.get("part_id") and part_id != step["part_id"]:
            return None, f"步骤 {step_id} 的小问身份不匹配"
        if identity in seen:
            return None, f"step_assessments 步骤 {step_id} 重复"
        seen.add(identity)
        achievement = str(item.get("achievement") or "").strip().lower()
        if achievement == "partial":
            return None, f"步骤 {step_id} 使用了已停用的部分分 partial；判定点只能整点有无"
        if achievement not in _STEP_ACHIEVEMENTS:
            return None, f"步骤 {step_id} 完成状态无效"
        awarded = _integer_score_or_none(item.get("score_awarded"))
        if awarded is None:
            return None, f"步骤 {step_id} 得分不是有效整数"
        step_max = _integer_score_or_none(step.get("step_score"))
        if step_max is not None and awarded > step_max:
            return None, f"步骤 {step_id} 得分超过该步满分"
        if answer_only_correct and (achievement != "none" or awarded != 0):
            return None, f"answer_only_correct 与步骤判定矛盾：步骤 {step_id}"
        evidence = str(item.get("student_evidence") or "").strip()
        missing = str(item.get("missing_or_error") or "").strip()
        if achievement == "none" and awarded != 0:
            return None, f"步骤 {step_id} 未完成却有得分"
        if achievement == "none" and not missing:
            return None, f"步骤 {step_id} 未达成须写明缺失或错误内容"
        if achievement in {"full", "equivalent"} and (awarded != step_max or not evidence):
            return None, f"步骤 {step_id} 完成状态、满分与作答依据不一致"
        if achievement == "uncertain" and (
            awarded not in {0, step_max} or (not evidence and not missing)
        ):
            return None, f"步骤 {step_id} 无法确定时须按最优判断给 0 或该步满分，并给出依据或缺漏"
        reason = str(item.get("reason") or "").strip()
        if not reason:
            return None, f"步骤 {step_id} 缺少评分理由"
        brief = str(item.get("brief") or "").strip()[:24]
        raw_box = _sanitize_raw_evidence_box(item.get("evidence_box"))
        process_target = str(step.get("part_id") or part_id or "").strip() or question_id
        record = {
            "step_id": step_id,
            **({"part_id": part_id} if part_id else {}),
            "achievement": achievement,
            "score_awarded": awarded,
            "student_evidence": evidence,
            "missing_or_error": missing,
            "reason": reason,
            **({"brief": brief} if brief else {}),
            **({"evidence_box": raw_box} if raw_box is not None else {}),
        }
        normalized.append(record)
        if (
            achievement in {"full", "equivalent"}
            and observed is not None
            and part_requires_process(rubric, process_target)
            and _only_repeats_scoring_requirement(evidence, step, observed)
        ):
            steps_to_review.append(record)
        process_targets.append(process_target)
        total += awarded
    missing = [identity for identity in step_by_id if identity not in seen]
    if missing:
        return None, f"step_assessments 漏评步骤 {missing}"
    if not answer_only_correct and abs(total - float(score_awarded or 0)) > 1e-6:
        return None, "step_assessments 得分之和不等于该单元得分"
    # 前错只能来自同问更早的已证实错步。按细则顺序核对，避免返回顺序影响结论。
    step_index_by_identity = {
        (str(step.get("part_id") or "") if step_ids[index] in ambiguous else "", step_ids[index]): index
        for index, step in enumerate(steps)
    }
    normalized_by_identity = {
        (
            str(record.get("part_id") or "") if str(record.get("step_id") or "") in ambiguous else "",
            str(record.get("step_id") or ""),
        ): record
        for record in normalized
    }
    def step_order(row):
        sid = row[1]["step_id"]
        return step_index_by_identity[(row[1].get("part_id", "") if sid in ambiguous else "", sid)]

    for item, record, process_target in sorted(zip(value, normalized, process_targets), key=step_order):
        carried = item.get("carried_error_from")
        if not isinstance(carried, str) or not carried.strip():
            continue
        if rubric_response_mode(rubric, process_target) in {"exact_objective", "short_answer_points"}:
            continue
        carried = carried.strip()
        if record.get("achievement") != "none" or record.get("score_awarded") != 0:
            continue
        identity = (
            str(record.get("part_id") or "") if str(record.get("step_id") or "") in ambiguous else "",
            str(record.get("step_id") or ""),
        )
        ref_identity = (
            str(record.get("part_id") or "") if carried in ambiguous else "",
            carried,
        )
        ref_step = step_by_id.get(ref_identity)
        ref_record = normalized_by_identity.get(ref_identity)
        if (
            ref_step is None
            or ref_record is None
            or str(ref_step.get("part_id") or "") != str(step_by_id[identity].get("part_id") or "")
            or step_index_by_identity[ref_identity] >= step_index_by_identity[identity]
            or ref_record.get("achievement") != "none"
            or not ref_record["student_evidence"] or not record["student_evidence"]
            or _MISSING_PREMISE.search(ref_record["reason"] + " " + ref_record["missing_or_error"])
        ):
            record.update(achievement="uncertain", brief="核对是否沿用前错",
                          reason="未核实本步使用了前步的错误结果，请独立核对此步。" + record["reason"])
            continue
        record["carried_error_from"] = carried
    for item, record, process_target in zip(value, normalized, process_targets):
        if record["achievement"] != "none" or record.get("carried_error_from") or item.get("learning_impact") is None:
            continue
        if not part_requires_process(rubric, process_target):
            continue
        impact = item.get("learning_impact")
        if impact not in {"local", "method", "unknown"}:
            impact = "unknown"
        if impact == "local" and (answer_only_correct or not any(
            other.get("student_evidence") for other in normalized
            if other.get("part_id") == record.get("part_id")
        )):
            impact = "unknown"
        record["learning_impact"] = impact
    for record in steps_to_review:
        record.update(
            achievement="uncertain",
            missing_or_error="作答摘录中找不到这段引用",
            reason="引用的文字复述了评分要求，请核对该步实际笔迹。",
            brief="待核对步骤笔迹",
        )
    return normalized, None


def _sanitize_raw_evidence_box(value: Any) -> dict[str, float] | None:
    """清洗 0–1000 的卷面证据框。"""
    if not isinstance(value, dict):
        return None
    coords: list[float] = []
    for key in ("x1", "y1", "x2", "y2"):
        try:
            coord = float(value.get(key))
        except (TypeError, ValueError):
            return None
        if coord != coord or coord in (float("inf"), float("-inf")):
            return None
        coords.append(coord)
    x1, y1, x2, y2 = (min(1000.0, max(0.0, coord)) for coord in coords)
    if x2 <= x1 or y2 <= y1:
        return None
    return {"x1": x1, "y1": y1, "x2": x2, "y2": y2}


def evidence_box_on_page(value: Any, manifest: dict[str, Any]) -> dict[str, Any] | None:
    """将最后一张合成图上的证据框换算成原卷单页比例。"""
    box = _sanitize_raw_evidence_box(value)
    pages = manifest.get("pages")
    if box is None or not isinstance(pages, list) or not pages:
        return None
    bounds: list[tuple[str, float, float, float, float]] = []
    source_windows: dict[str, dict[str, Any]] = {}
    for page in pages:
        if not isinstance(page, dict):
            return None
        name = str(page.get("page") or "").strip().lower()
        if name not in {"front", "back"}:
            return None
        rect = page.get("composite_bbox")
        if not isinstance(rect, dict):
            return None
        try:
            px, py, width, height = (float(rect[key]) for key in ("x", "y", "w", "h"))
        except (KeyError, TypeError, ValueError):
            return None
        if not all(math.isfinite(number) for number in (px, py, width, height)) or width <= 0 or height <= 0:
            return None
        bounds.append((name, px, py, width, height))
        if "source_bbox" in page:
            source_windows[name] = page

    composite_width = max(px + width for _, px, _, width, _ in bounds)
    composite_height = max(py + height for _, _, py, _, height in bounds)
    if composite_width <= 0 or composite_height <= 0:
        return None
    left, right = (box[key] * composite_width / 1000 for key in ("x1", "x2"))
    top, bottom = (box[key] * composite_height / 1000 for key in ("y1", "y2"))
    center_x, center_y = (left + right) / 2, (top + bottom) / 2
    for page, px, py, width, height in bounds:
        if not (px <= center_x <= px + width and py <= center_y <= py + height):
            continue
        x, y = max(left, px), max(top, py)
        clipped_width, clipped_height = min(right, px + width) - x, min(bottom, py + height) - y
        if clipped_width * clipped_height < (right - left) * (bottom - top) / 2:
            return None
        rect_x, rect_y = (x - px) / width, (y - py) / height
        rect_w, rect_h = clipped_width / width, clipped_height / height
        source = source_windows.get(page)
        if source is not None:
            crop, size = source.get("source_bbox"), source.get("source_size")
            if not isinstance(crop, dict) or not isinstance(size, dict):
                return None
            try:
                full_w, full_h = size["w"], size["h"]
                rect_x = (crop["x"] + rect_x * crop["w"]) / full_w
                rect_y = (crop["y"] + rect_y * crop["h"]) / full_h
                rect_w, rect_h = rect_w * crop["w"] / full_w, rect_h * crop["h"] / full_h
            except (KeyError, TypeError, ZeroDivisionError):
                return None
        if not (0 <= rect_x < rect_x + rect_w <= 1.000001 and 0 <= rect_y < rect_y + rect_h <= 1.000001):
            return None
        return {"page": page, "x": round(rect_x, 4), "y": round(rect_y, 4),
                "w": round(rect_w, 4), "h": round(rect_h, 4)}
    return None


def answer_location_metadata(
    answer: dict[str, Any], manifest: dict[str, Any], *, has_work: bool, has_ink_box: bool,
) -> dict[str, Any]:
    regions = answer.get("answer_regions")
    if not isinstance(regions, list):
        return {"answer_regions": [], "answer_location_pending": True}
    locations = []
    for region in regions:
        if not isinstance(region, dict) or region.get("kind") not in ("work", "slot", "question"):
            continue
        if region["kind"] == "work" and not has_work:
            continue
        box = evidence_box_on_page(region.get("box"), manifest)
        if box is not None:
            locations.append({"kind": region["kind"], "box": box})
    located_work = has_ink_box or any(region["kind"] == "work" for region in locations)
    return {
        "answer_regions": locations,
        "answer_location_pending": not locations or len(locations) != len(regions) or (has_work and not located_work),
    }


_REASONING_GOAL = re.compile(r"证明|说明理由|说明原因|论证|推理|推导|推出|判定依据|定理前提|说明.{0,20}依据")
_MISSING_PREMISE = re.compile(
    r"(?:未(?:写|说明|交代|给出|证|标明|体现)|漏(?:写|证|标)|缺少?|省略|没有).{0,12}"
    r"(?:直角|垂直|条件|前提|依据|理由|证明|说明|推理|论证|图记)"
    r"|(?:条件|前提|依据|理由|证明|说明|推理|论证|图记).{0,6}(?:未写|缺失|不足|省略)"
)
_ADMITTED_GAP = re.compile(
    r"(?:省写|略写|省略|未写出?|未说明|未交代|未体现|缺少|跳过)(?:了)?(?:中间的?|关键的?|必要的?)?"
    r"(?:平行|斜率相等|判定条件|定理|前提|分类依据|推理|推导|论证|证明|理由|依据)"
    r"|(?:仅|只)(?:有|写(?:出)?)(?:前提和|条件和|已知和)?结论"
)


def reasoning_conflicts(rubric, qid, assessments):
    """仅拦截明确的证据矛盾，保留候选分，不用关键词补发过程分。"""
    if not assessments or not response_mode_requires_process(rubric_response_mode(rubric, qid)):
        return []
    steps = {(s.get("part_id"), s.get("step_id")): s for s in rubric_scoring_unit_steps(rubric, qid)}
    alternatives = {
        part.get("part_id"): part.get("allow_alternative_methods", question.get("allow_alternative_methods", True))
        for question in _rubric_questions(rubric) if isinstance(question, dict)
        for part in question.get("parts") or () if isinstance(part, dict)
    }
    conflicts = []
    for record in assessments:
        reason = str(record.get("reason") or "")
        part = record.get("part_id") or qid
        step = steps.get((part, record.get("step_id")), {})
        if record["achievement"] == "none" and record.get("student_evidence") and not record.get("carried_error_from"):
            from backend.cause_math import same_root_value

            note = reason + " " + record.get("missing_or_error", "")
            if (step.get("allow_alternative_methods", alternatives.get(part, True))
                    and re.search(r"另解正确|(?:方法|解法|变形|推导|过程)(?:数学上)?等价|与参考(?:解法|答案)?等价"
                                  r"|等价(?:变形|解法)正确|(?:没[有]?|未)(?:按|用|采用)参考(?:方法|解法|路线|步骤)", note)
                    and not re.search(r"不等价|并非|不能|无法|尚未|未证明|仅结果|缺少|不成立|不允许|指定|不正确", note)):
                conflicts.append(f"判定点 {record['step_id']} 允许另解，请核对等价推导是否独立达标")
            elif (re.search(r"错误|算错|不等价|不相等|不成立|系数不对", note)
                  and same_root_value(record["student_evidence"])):
                conflicts.append(f"判定点 {record['step_id']} 笔迹中的根式等式成立，请核对扣分依据")
            continue
        if record.get("achievement") not in {"full", "equivalent"}:
            continue
        goal = f"{step.get('core_goal', '')} {step.get('required_elements', '')}"
        if not _REASONING_GOAL.search(goal):
            continue
        if _ADMITTED_GAP.search(reason) and not re.search(r"并未省|无需|不要求|前文已|图中已|上一步已", reason):
            conflicts.append(f"判定点 {record['step_id']} 已给分，但说明中提到省略推理依据，请核对等价证据")
    return conflicts


def uncertain_step_ids(normalized: list[dict[str, Any]] | None) -> list[str]:
    """返回 achievement 为 uncertain 的 step_id 列表，供调用方决定复核。"""
    return [
        str(step.get("step_id") or "")
        for step in normalized or []
        if isinstance(step, dict)
        and str(step.get("achievement") or "").strip().lower() == "uncertain"
    ]


def answer_only_correct_flag(value: Any) -> bool | None:
    """Normalize the model's ``answer_only_correct`` declaration.

    只有模型明确核对过最终答案正确性才返回布尔值；缺省或不可识别时
    返回 None，本地不凭 ``x=数字`` 之类的表面形式猜测对错。
    """
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in {"true", "1", "yes"}:
            return True
        if lowered in {"false", "0", "no"}:
            return False
    return None


def apply_solution_substance_rules(
    *,
    observed_answer: str | None,
    question_type: str,
    full_score: float,
    answer_only_max_score: int | None,
    current_score: float,
    answer_only_correct: bool | None = None,
    has_valid_step_evidence: bool = False,
) -> tuple[float, str | None, str | None, str | None]:
    if question_type not in SOLUTION_TYPES or full_score <= 0:
        return current_score, None, None, None

    # 明确的无过程正确答案不依赖 x=数值 等表面文字形式。
    if answer_only_correct is True:
        cap = min(float(answer_only_max_score if answer_only_max_score is not None else 1), full_score)
        return cap, "逻辑断裂", "缺少有效过程", f"只有正确最终答案且没有有效过程，本评分单元得 {cap:g} 分。"
    # 已校验的逐块作答证据优先于旧的文字启发式；不以关键词判数学完成度。
    if has_valid_step_evidence:
        return current_score, None, None, None

    zero_reason = classify_non_substantive_solution_answer(observed_answer)
    if zero_reason:
        if current_score > 1e-6:
            return 0.0, "未作答", zero_reason, f"{zero_reason}，按硬规则判 0 分。"
        return current_score, None, None, None

    answer_only = answer_only_max_score
    if answer_only is None:
        # 配分后的过程评分单元恒为 1：正确最终答案且无有效过程得 1 分。
        answer_only = 1
    answer_only = max(0, min(int(answer_only), int(round(full_score))))

    if not has_solution_process_evidence(observed_answer):
        if answer_only_correct is False:
            # 模型明确最终答案错误且无有效过程：不能赠送答案分。
            if current_score > 1e-6:
                return (
                    0.0,
                    "逻辑断裂",
                    "答案错误且无有效过程",
                    "最终答案错误且未见有效过程，按硬规则判 0 分。",
                )
            return current_score, None, None, None
        if current_score > answer_only + 1e-6:
            if current_score >= full_score - 1e-6:
                summary = "缺少有效过程"
                reason = f"未见有效证明或推导过程，最多给 {answer_only} 分。"
            else:
                summary = "缺少有效过程"
                reason = f"仅有结论或无效作答痕迹，最多给 {answer_only} 分。"
            return float(answer_only), "逻辑断裂", summary, reason

    return current_score, None, None, None
