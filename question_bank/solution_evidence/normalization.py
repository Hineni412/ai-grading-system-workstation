from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from question_bank.parsers.type_detector import SourceQuestionTask

from question_bank.solution_evidence.contracts import _reject_score_fields
from question_bank.solution_evidence.result_rules import repeats_choice, repeats_numeric_equivalence

_ROOT_FIELDS = {
    "schema_version",
    "question_id",
    "parts",
    "auxiliary_rules",
    "rationale",
    "confidence",
}
_PART_FIELDS = {
    "part_id",
    "label",
    "response_mode",
    "canonical_answer",
    "accepted_forms",
    "full_answer",
    "proof_obligations",
    "visual_requirements",
    "deduction_policy",
    "allow_alternative_methods",
    "evidence_points",
}
_POINT_FIELDS = {
    "evidence_point_id",
    "step_index",
    "target",
    "justification",
    "answer_anchor",
    "observable_evidence",
    "depends_on",
    "fine_term_links",
    "equivalent_rules",
    "counterexamples",
    "answer_kind",
}
_LINK_FIELDS = {"fine_term_id", "fine_term_name", "role"}

_ROOT_ALIASES = {
    "questionparts": "parts",
    "solutionparts": "parts",
    "rules": "auxiliary_rules",
    "reason": "rationale",
    "confidencescore": "confidence",
}
_PART_ALIASES = {
    "answer": "canonical_answer",
    "standardanswer": "canonical_answer",
    "completeanswer": "full_answer",
    "solution": "full_answer",
    "solutiontext": "full_answer",
    "answermode": "response_mode",
    "steps": "evidence_points",
    "scoringpoints": "evidence_points",
    "alternativemethods": "allow_alternative_methods",
}
_POINT_ALIASES = {
    "stepid": "evidence_point_id",
    "pointid": "evidence_point_id",
    "goal": "target",
    "reason": "justification",
    "evidence": "observable_evidence",
    "knowledge": "fine_term_links",
}
_LINK_ALIASES = {
    "id": "fine_term_id",
    "termid": "fine_term_id",
    "name": "fine_term_name",
    "termname": "fine_term_name",
    "linkrole": "role",
}

_MODE_ALIASES = {
    "exact_objective": "exact_objective",
    "objective": "exact_objective",
    "exact": "exact_objective",
    "choice": "exact_objective",
    "single_choice": "exact_objective",
    "short_answer_points": "short_answer_points",
    "short_answer": "short_answer_points",
    "short": "short_answer_points",
    "fill_blank": "short_answer_points",
    "direct_answer": "short_answer_points",
    "process_required": "process_required",
    "process": "process_required",
    "proof": "process_required",
    "calculation": "process_required",
    "solution": "process_required",
    "visual_construction": "visual_construction",
    "construction": "visual_construction",
    "visual": "visual_construction",
    "drawing": "visual_construction",
}

_ROLE_ALIASES = {
    "direct": "direct",
    "primary": "direct",
    "main": "direct",
    "supporting_prerequisite": "supporting_prerequisite",
    "supporting": "supporting_prerequisite",
    "prerequisite": "supporting_prerequisite",
    "secondary": "supporting_prerequisite",
}

_AUXILIARY_PART_TOKENS = {
    "auxiliaryrule",
    "auxiliaryrules",
    "supportingrule",
    "supportingrules",
}


class SourceTaskContractError(ValueError):
    """模型判定内容与原题作答任务冲突。"""


@dataclass(frozen=True, slots=True)
class ModelEvidenceNormalization:
    payload: dict[str, Any]
    notes: tuple[str, ...]
    requires_review: bool = False


def normalize_model_solution_evidence(
    payload: Mapping[str, Any],
    *,
    question_id: int,
    question_type: str,
    taxonomy_contract: Mapping[str, Any],
    question_type_confirmed: bool = True,
    expected_part_count: int | None = None,
    expected_tasks: Sequence[SourceQuestionTask] = (),
    objective_response_shape: str = "unknown",
    expected_answer: str = "",
) -> ModelEvidenceNormalization:
    """Converge model-shaped evidence into the strict internal contract.

    This seam repairs mechanical representation only. It never rewrites a
    submitted mathematical answer, formula, number, sign, or question identity.
    """

    _reject_score_fields(payload)
    notes: list[str] = []
    requires_review = False
    confirmed_type = (
        str(question_type or "").strip().casefold()
        if question_type_confirmed
        else ""
    )
    response_shape = str(objective_response_shape or "unknown").strip().casefold()
    if response_shape not in {
        "single_choice",
        "single_blank",
        "multiple_blank",
        "unknown",
    }:
        response_shape = "unknown"
    root = _canonicalize_keys(
        payload,
        fields=_ROOT_FIELDS,
        aliases=_ROOT_ALIASES,
        context="解题证据",
        notes=notes,
    )
    schema_version = _schema_version(root.get("schema_version"), notes=notes)

    # The caller has already identified this result. Identity belongs to the
    # application; old model responses may repeat it, but cannot change it.
    submitted_question_id = root.get("question_id")
    if submitted_question_id not in (None, ""):
        if model_question_id(submitted_question_id) != question_id:
            raise ValueError(f"题目 {question_id} 的判定依据带有另一题的编号，不能入库")
    normalized_question_id = question_id

    raw_parts = _mapping_list(root.get("parts"))
    if not raw_parts:
        raise ValueError(f"题目 {question_id} 没有返回可读取的小问和判定依据")
    candidate_names = _knowledge_candidate_names(taxonomy_contract)
    parts: list[dict[str, Any]] = []
    auxiliary_rules = _text_list(root.get("auxiliary_rules"))
    for part_index, raw_part in enumerate(raw_parts, start=1):
        if not isinstance(raw_part, Mapping):
            raise ValueError(f"第 {part_index} 个小问的内容无法读取，不能丢弃后入库")
        part, part_review = _normalize_part_shape(
            raw_part,
            part_index=part_index,
            question_type=confirmed_type,
            candidate_names=candidate_names,
            notes=notes,
        )
        requires_review = requires_review or part_review
        if _is_auxiliary_part(part):
            auxiliary_rules.extend(_auxiliary_text(part))
            notes.append("已把误放在小问列表中的辅助规则移回辅助说明")
            continue
        parts.append(part)

    if not parts and raw_parts:
        # Do not make a genuinely missing answer disappear behind normalization.
        parts = [
            _normalize_part_shape(
                raw_part,
                part_index=index,
                question_type=confirmed_type,
                candidate_names=candidate_names,
                notes=notes,
            )[0]
            for index, raw_part in enumerate(raw_parts, start=1)
            if isinstance(raw_part, Mapping)
        ]

    single_source_answer = (
        len(expected_tasks) == 1 and not expected_tasks[0].label
        and expected_tasks[0].response_mode in {"exact_objective", "short_answer_points"}
        and expected_tasks[0].answer_count == 1
    )
    if single_source_answer and response_shape == "unknown":
        if confirmed_type == "single_choice":
            response_shape = "single_choice"
        elif confirmed_type == "fill_blank":
            response_shape = "single_blank"
    merge_extra_parts = (single_source_answer and len(parts) > 1
                         and response_shape in {"single_choice", "single_blank"})
    if expected_tasks and not merge_extra_parts:
        _validate_source_tasks(parts, expected_tasks, question_type=question_type)

    if response_shape == "single_choice" or (
        response_shape == "unknown" and confirmed_type == "single_choice" and len(expected_tasks) <= 1
    ):
        if any(
            point.get("answer_kind", "fixed") == "conditions"
            for part in parts for point in part.get("evidence_points", [])
        ):
            raise ValueError("choice answers must use fixed answer_kind")
        submitted_choices = {
            choice
            for part in parts
            if (choice := _choice_letter(part.get("canonical_answer")))
        }
        expected_choice = _choice_letter(expected_answer)
        if len(submitted_choices) > 1 and expected_choice:
            parts = [
                {**part, "canonical_answer": expected_choice}
                for part in parts
            ]
            requires_review = True
            notes.append("模型返回多个互相冲突的选择答案，已保留本地标准答案并转待审核")
        parts, collapsed_rules = _collapse_single_choice(parts, notes=notes)
        auxiliary_rules.extend(collapsed_rules)
    elif response_shape == "single_blank" or (
        response_shape == "unknown" and confirmed_type == "fill_blank" and len(expected_tasks) <= 1
    ):
        if merge_extra_parts and sum(bool(part["canonical_answer"] or part["accepted_forms"]) for part in parts) != 1:
            raise SourceTaskContractError("原题只有一个填空位置，模型的多个小问无法确定唯一答案。")
        parts, collapsed_rules = _collapse_fill_blank(parts, notes=notes)
        auxiliary_rules.extend(collapsed_rules)

    if merge_extra_parts:
        parts[0]["label"] = "本题"
        _validate_source_tasks(parts, expected_tasks, question_type=question_type)

    if response_shape == "single_choice" and _choice_answer_conflicts(
        parts,
        expected_answer,
    ):
        requires_review = True
        notes.append("模型选择答案与本地标准答案冲突，需教师审核")

    if expected_part_count is not None and len(parts) != int(expected_part_count):
        raise ValueError(
            "显式小问结构不完整："
            f"题干包含 {int(expected_part_count)} 个小问，模型返回 {len(parts)} 个。"
        )

    for part_index, part in enumerate(parts, start=1):
        mode = part["response_mode"]
        canonical_answer = part["canonical_answer"]
        full_answer = part["full_answer"]
        points = part["evidence_points"]
        if mode not in set(_MODE_ALIASES.values()):
            raise ValueError(f"第 {part_index} 个小问的作答形式无法识别：{mode}")
        if mode == "exact_objective" and not canonical_answer:
            raise ValueError(f"第 {part_index} 个小问缺少最终答案，不能自动补造")
        if mode != "exact_objective" and not full_answer:
            raise ValueError(f"第 {part_index} 个小问缺少可核对的解答或作图要求")
        if mode not in {"exact_objective", "short_answer_points"} and not points:
            raise ValueError(f"第 {part_index} 个小问没有返回判定点，不能根据答案自动编造步骤")

    if len(parts) == 1 and not requires_review:
        _omit_redundant_result_rules(parts[0], response_shape if response_shape != "unknown" else question_type)
    _regenerate_identities_and_dependencies(parts, notes=notes)
    if schema_version == "question-solution-evidence-v1":
        _preserve_v1_point_shape(parts)

    normalized = {
        "schema_version": schema_version,
        "question_id": normalized_question_id,
        "parts": parts,
        "auxiliary_rules": _unique_text(auxiliary_rules),
        "rationale": _text(root.get("rationale")),
        "confidence": _confidence(root.get("confidence")),
    }
    return ModelEvidenceNormalization(
        payload=normalized,
        notes=tuple(dict.fromkeys(notes)),
        requires_review=requires_review,
    )


def _omit_redundant_result_rules(part: dict[str, Any], shape: str) -> None:
    points = part["evidence_points"]
    answer = part["canonical_answer"]
    if (part["response_mode"] != "exact_objective" or not answer or len(points) != 1
            or points[0].get("answer_kind") == "conditions"):
        return
    point = points[0]
    if shape == "single_choice" and not set(part["accepted_forms"]).difference({answer}):
        point["equivalent_rules"] = [rule for rule in point["equivalent_rules"] if not repeats_choice(rule, answer)]
        point["counterexamples"] = [
            rule for rule in point["counterexamples"] if not repeats_choice(rule, answer, excluded=True)
        ]
    elif shape in {"single_blank", "fill_blank"}:
        point["equivalent_rules"] = [
            rule for rule in point["equivalent_rules"] if rule != answer and not repeats_numeric_equivalence(rule, answer)
        ]


def _source_task_label(value: object) -> str:
    label = re.sub(r"\s+", "", str(value or ""))
    label = label.translate(str.maketrans("（）０１２３４５６７８９", "()0123456789"))
    label = re.sub(r"第(\d+)(?:小)?问", r"\1", label)
    return re.sub(r"\((\d+)\)", r"\1", label)


def _validate_source_tasks(
    parts: Sequence[Mapping[str, Any]],
    tasks: Sequence[SourceQuestionTask],
    *,
    question_type: str,
) -> None:
    if len(parts) != len(tasks):
        raise SourceTaskContractError(
            "显式小问结构不完整："
            f"题干包含 {len(tasks)} 个作答任务，模型返回 {len(parts)} 个。"
        )
    result_modes = {"exact_objective", "short_answer_points"}
    for index, (part, task) in enumerate(zip(parts, tasks), start=1):
        if task.label and _source_task_label(part["label"]) != _source_task_label(task.label):
            raise SourceTaskContractError(f"第 {index} 个判定单元未对应原题作答位置 {task.label}。")
        mode = part["response_mode"]
        expected_modes = result_modes if task.response_mode in result_modes else {task.response_mode}
        if task.response_mode and mode not in expected_modes:
            raise SourceTaskContractError(f"原题 {task.label} 的作答要求与模型评分方式不一致。")
        if mode not in result_modes:
            continue
        if part["proof_obligations"] or part["visual_requirements"]:
            raise SourceTaskContractError(f"原题 {task.label} 只判答案，不能要求证明或辅助作图。")
        points = part["evidence_points"]
        if any(point["depends_on"] for point in points):
            raise SourceTaskContractError(f"原题 {task.label} 的答案项必须独立判定，不能依赖过程点。")
        if task.response_mode in result_modes and task.answer_count is not None and len(points) > task.answer_count:
            if question_type in {"calculation", "proof", "construction"} and mode == "short_answer_points":
                # Physical blanks can contain several independent final answers.
                # Each additional point must be traceable to its own answer,
                # never to a line of the reference derivation.
                answer = "".join(part["canonical_answer"].split()).replace("$", "").removesuffix("。")
                anchors = ["".join(point["answer_anchor"].split()).replace("$", "") for point in points]
                if task.answer_count == 1 and len(set(anchors)) != len(anchors):
                    raise SourceTaskContractError(f"原题 {task.label} 的独立答案项重复。")
                separator = r"(?:或|以及|和|[、,，;；∪]|\\cup)"
                pattern = separator.join(re.escape(anchor) for anchor in anchors)
                if not all(anchors) or not re.fullmatch(pattern, answer):
                    raise SourceTaskContractError(f"原题 {task.label} 的各答案项须完整对应最终答案，请用分号逐项列出。")
                continue
            raise SourceTaskContractError(
                f"原题 {task.label} 只有 {task.answer_count} 个答案位置，"
                f"模型返回了 {len(points)} 个判定点，不能把参考过程计分。"
            )


def _normalize_part_shape(
    raw_part: Mapping[str, Any],
    *,
    part_index: int,
    question_type: str,
    candidate_names: Mapping[str, str],
    notes: list[str],
) -> tuple[dict[str, Any], bool]:
    part = _canonicalize_keys(
        raw_part,
        fields=_PART_FIELDS,
        aliases=_PART_ALIASES,
        context=f"第 {part_index} 个小问",
        notes=notes,
    )
    mode = _response_mode(part.get("response_mode"), question_type=question_type)
    canonical_answer = _text(part.get("canonical_answer"))
    accepted_forms = _text_list(part.get("accepted_forms"))
    if not canonical_answer and mode == "exact_objective" and accepted_forms:
        canonical_answer = accepted_forms[0]
        notes.append(f"第 {part_index} 个客观小问已从可接受答案补齐标准答案")
    if canonical_answer and canonical_answer not in accepted_forms:
        accepted_forms.insert(0, canonical_answer)

    points: list[dict[str, Any]] = []
    requires_review = False
    for point_index, raw_point in enumerate(
        _mapping_list(part.get("evidence_points")),
        start=1,
    ):
        if not isinstance(raw_point, Mapping):
            raise ValueError(f"第 {part_index} 个小问第 {point_index} 个判定点的内容无法读取")
        point, point_review = _normalize_point_shape(
            raw_point,
            part_index=part_index,
            point_index=point_index,
            fallback_answer=canonical_answer,
            candidate_names=candidate_names,
            notes=notes,
        )
        if point.get("answer_kind") == "conditions" and mode not in {"exact_objective", "short_answer_points"}:
            raise ValueError("conditions answers require a result-only response mode")
        points.append(point)
        requires_review = requires_review or point_review

    full_answer = _text(part.get("full_answer"))
    if mode != "exact_objective" and not full_answer:
        answer_fragments = [
            canonical_answer,
            *[
                _text(point.get("answer_anchor"))
                or _text(point.get("observable_evidence"))
                for point in points
            ],
        ]
        full_answer = "；".join(_unique_text(answer_fragments))
        if full_answer:
            notes.append(
                f"第 {part_index} 个小问缺少完整解答，已从现有判分证据补齐并标记待检查"
            )
            requires_review = True

    visual_requirements = _text_list(part.get("visual_requirements"))
    if mode == "visual_construction" and not full_answer and visual_requirements:
        full_answer = "；".join(visual_requirements)
        notes.append(f"第 {part_index} 个作图小问已用作图要求补齐答案说明")
        requires_review = True

    deduction_policy = _text_list(part.get("deduction_policy"))
    if not deduction_policy:
        deduction_policy = ["按各评分点是否达到进行判断"]
        notes.append(f"第 {part_index} 个小问已补齐默认判分说明")

    return (
        {
            "part_id": _text(part.get("part_id")),
            "label": _text(part.get("label")),
            "response_mode": mode,
            "canonical_answer": canonical_answer,
            "accepted_forms": _unique_text(accepted_forms),
            "full_answer": full_answer,
            "proof_obligations": _unique_text(
                _text_list(part.get("proof_obligations"))
            ),
            "visual_requirements": _unique_text(visual_requirements),
            "deduction_policy": _unique_text(deduction_policy),
            "allow_alternative_methods": _boolean(
                part.get("allow_alternative_methods"),
                default=mode != "exact_objective",
            ),
            "evidence_points": points,
        },
        requires_review,
    )


def _normalize_point_shape(
    raw_point: Mapping[str, Any],
    *,
    part_index: int,
    point_index: int,
    fallback_answer: str,
    candidate_names: Mapping[str, str],
    notes: list[str],
) -> tuple[dict[str, Any], bool]:
    point = _canonicalize_keys(
        raw_point,
        fields=_POINT_FIELDS,
        aliases=_POINT_ALIASES,
        context=f"第 {part_index} 个小问第 {point_index} 个评分点",
        notes=notes,
    )
    answer_kind = point.get("answer_kind", "fixed")
    if answer_kind not in {"fixed", "conditions"}:
        raise ValueError("answer_kind is invalid")
    if answer_kind == "conditions" and (
        not _text(point.get("target")) or not _text(point.get("observable_evidence"))
    ):
        raise ValueError("conditions answers require explicit mathematical conditions")
    target = _text(point.get("target"))
    observable = _text(point.get("observable_evidence"))
    anchor = _text(point.get("answer_anchor"))
    if not target:
        target = observable or anchor or fallback_answer
    if not observable:
        observable = target
    if not anchor:
        anchor = fallback_answer or target or observable
    justification = _text(point.get("justification"))
    if not justification and (target or observable or anchor):
        justification = "依据题目条件和该步骤所述数学关系"

    links: list[dict[str, str]] = []
    seen_links: set[tuple[str, str]] = set()
    requires_review = False
    for raw_link in _mapping_list(point.get("fine_term_links")):
        if not isinstance(raw_link, Mapping):
            notes.append(
                f"第 {part_index} 个小问第 {point_index} 个评分点的无效知识词链接已忽略"
            )
            requires_review = True
            continue
        link = _canonicalize_keys(
            raw_link,
            fields=_LINK_FIELDS,
            aliases=_LINK_ALIASES,
            context="知识词链接",
            notes=notes,
        )
        term_id = _text(link.get("fine_term_id"))
        term_name = _text(link.get("fine_term_name"))
        role = _ROLE_ALIASES.get(
            _text(link.get("role")).strip().casefold(),
            _text(link.get("role")).strip().casefold(),
        )
        if term_id in candidate_names:
            term_name = candidate_names[term_id]
        if not term_id or not term_name or role not in {
            "direct",
            "supporting_prerequisite",
        }:
            notes.append(
                f"第 {part_index} 个小问第 {point_index} 个评分点的不完整知识词链接已转待处理"
            )
            requires_review = True
            continue
        signature = (term_id, role)
        if signature in seen_links:
            continue
        seen_links.add(signature)
        links.append(
            {
                "fine_term_id": term_id,
                "fine_term_name": term_name,
                "role": role,
            }
        )

    return (
        {
            **({"answer_kind": "conditions"} if answer_kind == "conditions" else {}),
            "evidence_point_id": _text(point.get("evidence_point_id")),
            "step_index": _integer_or_original(point.get("step_index")),
            "target": target,
            "justification": justification,
            "answer_anchor": anchor,
            "observable_evidence": observable,
            "depends_on": _text_list(point.get("depends_on")),
            "fine_term_links": links,
            "equivalent_rules": _unique_text(
                _text_list(point.get("equivalent_rules"))
            ),
            "counterexamples": _unique_text(
                _text_list(point.get("counterexamples"))
            ),
        },
        requires_review,
    )


def _choice_answer_conflicts(
    parts: Sequence[Mapping[str, Any]],
    expected_answer: object,
) -> bool:
    expected = _choice_letter(expected_answer)
    if not expected:
        return False
    submitted = {
        value
        for part in parts
        if (value := _choice_letter(part.get("canonical_answer")))
    }
    return bool(submitted and submitted != {expected})


def _choice_letter(value: object) -> str:
    text = str(value or "").upper()
    matches = re.findall(r"(?<![A-Z])([A-D])(?![A-Z])", text)
    return matches[0] if len(set(matches)) == 1 else ""


def _collapse_single_choice(
    parts: Sequence[dict[str, Any]],
    *,
    notes: list[str],
) -> tuple[list[dict[str, Any]], list[str]]:
    if not parts:
        return [], []
    submitted_choices = {
        choice
        for part in parts
        if (choice := _choice_letter(part.get("canonical_answer")))
    }
    if len(submitted_choices) > 1:
        raise ValueError("single-choice parts contain conflicting canonical answers")
    primary_source = next(
        (
            part
            for part in parts
            if _choice_letter(part.get("canonical_answer"))
        ),
        next(
            (
                part for part in parts
                if _text(part.get("response_mode")) == "exact_objective"
            ),
            parts[0],
        ),
    )
    explanations = _unique_text(
        [
            _text(part.get("full_answer"))
            for part in parts
            if _text(part.get("full_answer"))
        ]
    )
    primary = dict(primary_source)
    if submitted_choices:
        primary["canonical_answer"] = next(iter(submitted_choices))
    primary["full_answer"] = "；".join(explanations)
    collapsed = _collapse_objective_part(primary, notes=notes)
    auxiliary = [
        value
        for part in parts
        if part is not primary_source
        for value in _text_list(part.get("deduction_policy"))
    ]
    if len(parts) > 1:
        notes.append("已按本地客观题身份合并模型额外生成的非计分小问")
    return [collapsed], auxiliary


def _collapse_fill_blank(
    parts: Sequence[dict[str, Any]],
    *,
    notes: list[str],
) -> tuple[list[dict[str, Any]], list[str]]:
    """Keep a fill-in question as one objective scoring unit.

    Multiple blanks remain represented by one ordered combined answer.  This
    prevents a model explanation or intermediate calculation from becoming a
    separately scored part while retaining every submitted answer fragment.
    """

    if not parts:
        return [], []
    if len(parts) > 1 and any(
        point.get("answer_kind") == "conditions"
        for part in parts for point in part.get("evidence_points", [])
    ):
        raise ValueError("an atomic open answer cannot merge multiple answer conditions")
    canonical_answers = [
        _text(part.get("canonical_answer"))
        or next(iter(_text_list(part.get("accepted_forms"))), "")
        for part in parts
    ]
    canonical_answers = [value for value in canonical_answers if value]
    primary_source = next(
        (
            part
            for part in parts
            if _text(part.get("canonical_answer"))
        ),
        parts[0],
    )
    combined_answer = "；".join(canonical_answers)
    explanations = _unique_text(
        [
            _text(part.get("full_answer"))
            for part in parts
            if _text(part.get("full_answer"))
        ]
    )
    primary = dict(primary_source)
    primary["canonical_answer"] = combined_answer
    primary["accepted_forms"] = (
        _text_list(primary_source.get("accepted_forms"))
        if len(parts) == 1
        else ([combined_answer] if combined_answer else [])
    )
    primary["full_answer"] = "；".join(explanations)
    collapsed = _collapse_objective_part(primary, notes=notes)
    auxiliary = [
        value
        for part in parts
        if part is not primary_source
        for value in _text_list(part.get("deduction_policy"))
    ]
    if len(parts) > 1:
        notes.append("已把填空题的多个模型小问合并为一个最终答案评分单元")
    return [collapsed], auxiliary


def _preserve_v1_point_shape(parts: Sequence[dict[str, Any]]) -> None:
    """Keep readable v1 checkpoints on their original exact-key contract."""

    v1_fields = {
        "evidence_point_id",
        "target",
        "observable_evidence",
        "fine_term_links",
        "equivalent_rules",
        "counterexamples",
        "answer_kind",
    }
    for part in parts:
        points = part.get("evidence_points") or []
        part["evidence_points"] = [
            {key: value for key, value in point.items() if key in v1_fields}
            for point in points
            if isinstance(point, Mapping)
        ]


def _collapse_objective_part(
    part: dict[str, Any],
    *,
    notes: list[str],
) -> dict[str, Any]:
    canonical_answer = _text(part.get("canonical_answer"))
    accepted_forms = _text_list(part.get("accepted_forms"))
    if not canonical_answer and accepted_forms:
        canonical_answer = accepted_forms[0]
    if canonical_answer and canonical_answer not in accepted_forms:
        accepted_forms.insert(0, canonical_answer)

    links: list[dict[str, str]] = []
    seen_links: set[tuple[str, str]] = set()
    equivalent_rules: list[str] = []
    counterexamples: list[str] = []
    raw_points = [
        point
        for point in part.get("evidence_points") or []
        if isinstance(point, Mapping)
    ]
    condition_points = [point for point in raw_points if point.get("answer_kind") == "conditions"]
    if condition_points:
        if len(raw_points) != 1:
            raise ValueError("an atomic open answer must contain exactly one conditions point")
        result = dict(part)
        result["response_mode"] = "exact_objective"
        result["canonical_answer"] = canonical_answer
        result["accepted_forms"] = _unique_text(accepted_forms)
        result["evidence_points"] = [dict(condition_points[0])]
        return result
    for point in raw_points:
        for link in point.get("fine_term_links") or []:
            if not isinstance(link, Mapping):
                continue
            signature = (
                _text(link.get("fine_term_id")),
                _text(link.get("role")),
            )
            if not all(signature) or signature in seen_links:
                continue
            seen_links.add(signature)
            links.append(dict(link))
        equivalent_rules.extend(_text_list(point.get("equivalent_rules")))
        counterexamples.extend(_text_list(point.get("counterexamples")))

    part = dict(part)
    part.update(
        {
            "response_mode": "exact_objective",
            "canonical_answer": canonical_answer,
            "accepted_forms": _unique_text(accepted_forms),
            "allow_alternative_methods": False,
            "evidence_points": [
                {
                    "evidence_point_id": "objective-answer",
                    "step_index": 1,
                    "target": f"作答为{canonical_answer}" if canonical_answer else "",
                    "justification": "与标准答案一致" if canonical_answer else "",
                    "answer_anchor": canonical_answer,
                    "observable_evidence": (
                        f"作答为{canonical_answer}" if canonical_answer else ""
                    ),
                    "depends_on": [],
                    "fine_term_links": links,
                    "equivalent_rules": _unique_text(equivalent_rules),
                    "counterexamples": _unique_text(counterexamples),
                }
            ],
        }
    )
    if len(raw_points) > 1:
        notes.append("已把客观题的过程解析收敛为单个标准答案评分点")
    return part


def _regenerate_identities_and_dependencies(
    parts: Sequence[dict[str, Any]],
    *,
    notes: list[str],
) -> None:
    old_ids_by_part: list[dict[str, str | None]] = []
    old_id_parts: dict[str, set[int]] = {}
    for part_index, part in enumerate(parts, start=1):
        old_part_id = _text(part.get("part_id"))
        new_part_id = f"part-{part_index}"
        if old_part_id and old_part_id.casefold() != new_part_id:
            notes.append(f"已把小问编号 {old_part_id} 统一为 {new_part_id}")
        part["part_id"] = new_part_id
        points = [
            point
            for point in part.get("evidence_points") or []
            if isinstance(point, dict)
        ]
        part["evidence_points"] = points
        local_old_ids: dict[str, str | None] = {}
        for point_index, point in enumerate(points, start=1):
            old_point_id = _text(point.get("evidence_point_id"))
            new_point_id = f"{new_part_id}-step-{point_index}"
            if old_point_id:
                clean_old_id = old_point_id.casefold()
                if clean_old_id in local_old_ids:
                    local_old_ids[clean_old_id] = None
                else:
                    local_old_ids[clean_old_id] = new_point_id
                old_id_parts.setdefault(clean_old_id, set()).add(part_index)
            if old_point_id and old_point_id.casefold() != new_point_id:
                notes.append(
                    f"已把评分点编号 {old_point_id} 统一为 {new_point_id}"
                )
            point["evidence_point_id"] = new_point_id
            point["step_index"] = point_index
        old_ids_by_part.append(local_old_ids)

    for part_index, part in enumerate(parts, start=1):
        local_old_ids = old_ids_by_part[part_index - 1]
        prior_ids: set[str] = set()
        for point in part.get("evidence_points") or []:
            dependencies: list[str] = []
            for raw_dependency in _text_list(point.get("depends_on")):
                clean = raw_dependency.strip().casefold()
                if clean in local_old_ids:
                    candidate = local_old_ids[clean]
                    if candidate is None:
                        notes.append(
                            f"已忽略指向重复旧编号的歧义依赖 {raw_dependency}"
                        )
                        continue
                elif clean in old_id_parts:
                    notes.append(
                        f"已移除跨小问依赖 {raw_dependency}，数学承接仍保留在判分说明中"
                    )
                    continue
                else:
                    candidate = clean
                if candidate not in prior_ids:
                    notes.append(f"已忽略无法对应到更早评分点的依赖 {raw_dependency}")
                    continue
                if candidate not in dependencies:
                    dependencies.append(candidate)
            point["depends_on"] = dependencies
            prior_ids.add(_text(point.get("evidence_point_id")))


def _canonicalize_keys(
    payload: Mapping[str, Any],
    *,
    fields: set[str],
    aliases: Mapping[str, str],
    context: str,
    notes: list[str],
) -> dict[str, Any]:
    result: dict[str, Any] = {}
    priorities: dict[str, int] = {}
    token_fields = {_key_token(field): field for field in fields}
    alias_fields = {**token_fields, **aliases}
    for raw_key, value in payload.items():
        submitted = str(raw_key)
        token = _key_token(submitted)
        canonical: str | None = None
        priority = 0
        if submitted in fields:
            canonical = submitted
            priority = 3
        elif token in token_fields:
            canonical = token_fields[token]
            priority = 2
        elif token in alias_fields:
            canonical = alias_fields[token]
            priority = 1
        if canonical is None:
            notes.append(f"{context}中的额外字段 {submitted} 已忽略")
            continue
        if canonical in result:
            if result[canonical] != value:
                raise ValueError(
                    f"{context}中的冲突字段不能同时匹配为 {canonical}"
                )
            if priorities.get(canonical, -1) >= priority:
                notes.append(f"{context}中的等值重复字段 {submitted} 已忽略")
                continue
        result[canonical] = value
        priorities[canonical] = priority
        if submitted != canonical:
            notes.append(f"{context}字段 {submitted} 已匹配为 {canonical}")
    return result


def model_question_id(value: object) -> int:
    """Read an explicit identity, never truncate a number or guess by position."""
    if isinstance(value, int) and not isinstance(value, bool) and value > 0:
        return value
    if isinstance(value, str) and re.fullmatch(r"[0-9]+", value.strip()):
        parsed = int(value.strip())
        if parsed > 0:
            return parsed
    raise ValueError("模型结果缺少可识别的题目编号，不能确定属于哪道题")


def _is_auxiliary_part(part: Mapping[str, Any]) -> bool:
    identifier = _key_token(_text(part.get("part_id")))
    return identifier in _AUXILIARY_PART_TOKENS


def _auxiliary_text(part: Mapping[str, Any]) -> list[str]:
    result = _text_list(part.get("deduction_policy"))
    result.extend(
        _text(value)
        for value in (
            part.get("canonical_answer"),
            part.get("full_answer"),
        )
        if _text(value)
    )
    result.extend(_text_list(part.get("proof_obligations")))
    result.extend(_text_list(part.get("visual_requirements")))
    for point in part.get("evidence_points") or []:
        if not isinstance(point, Mapping):
            continue
        result.extend(
            _text(value)
            for value in (
                point.get("target"),
                point.get("justification"),
                point.get("observable_evidence"),
                point.get("answer_anchor"),
            )
            if _text(value)
        )
    return _unique_text(result)


def _response_mode(value: object, *, question_type: str) -> str:
    clean = _text(value).strip().casefold().replace("-", "_").replace(" ", "_")
    group = str(question_type or "").strip().casefold()
    if group == "single_choice":
        return "exact_objective"
    if group == "fill_blank":
        return "exact_objective"
    if group == "construction":
        return "visual_construction"
    if group in {"calculation", "proof"} and _MODE_ALIASES.get(clean) == (
        "exact_objective"
    ):
        return "process_required"
    if clean in _MODE_ALIASES:
        return _MODE_ALIASES[clean]
    return clean or "process_required"


def _schema_version(value: object, *, notes: list[str]) -> str:
    # Storage versions are application metadata. Only the known legacy shape
    # affects conversion; a model-written version cannot select a new contract.
    clean = _text(value).strip().casefold().replace("_", "-")
    if clean in {"v1", "1", "question-solution-evidence-1", "question-solution-evidence-v1"}:
        return "question-solution-evidence-v1"
    if clean != "question-solution-evidence-v2":
        notes.append("已按当前存储格式设置解题证据版本")
    return "question-solution-evidence-v2"


def _knowledge_candidate_names(contract: Mapping[str, Any]) -> dict[str, str]:
    raw_candidates = contract.get("candidates")
    knowledge = (
        raw_candidates.get("knowledge")
        if isinstance(raw_candidates, Mapping)
        else None
    )
    result: dict[str, str] = {}
    for raw in knowledge if isinstance(knowledge, list) else []:
        if not isinstance(raw, Mapping):
            continue
        term_id = _text(raw.get("id"))
        name = _text(raw.get("name"))
        if term_id and name:
            result[term_id] = name
    return result


def _mapping_list(value: object) -> list[object]:
    if isinstance(value, list):
        return list(value)
    if isinstance(value, tuple):
        return list(value)
    if isinstance(value, Mapping):
        return [value]
    return []


def _text_list(value: object) -> list[str]:
    if isinstance(value, str):
        return [value.strip()] if value.strip() else []
    if not isinstance(value, (list, tuple)):
        return []
    return [text for item in value if (text := _text(item))]


def _unique_text(values: Sequence[object]) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    for value in values:
        text = _text(value)
        if text and text not in seen:
            seen.add(text)
            result.append(text)
    return result


def _text(value: object) -> str:
    return "" if value is None else str(value).strip()


def _boolean(value: object, *, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    clean = _text(value).casefold()
    if clean in {"true", "1", "yes", "是", "允许"}:
        return True
    if clean in {"false", "0", "no", "否", "不允许"}:
        return False
    return default


def _confidence(value: object) -> float:
    try:
        confidence = float(value)
    except (TypeError, ValueError):
        return 0.8
    return round(min(1.0, max(0.0, confidence)), 4)


def _integer_or_original(value: object) -> object:
    if isinstance(value, bool):
        return value
    try:
        return int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return value


def _key_token(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", str(value or "").casefold())


__all__ = [
    "ModelEvidenceNormalization",
    "model_question_id",
    "normalize_model_solution_evidence",
]
