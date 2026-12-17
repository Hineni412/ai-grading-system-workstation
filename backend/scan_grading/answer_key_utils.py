from __future__ import annotations

from typing import Any

from backend.scan_grading.equivalence_engine import filter_safe_equivalent_forms
from question_bank.solution_evidence.result_rules import repeats_choice, repeats_numeric_equivalence

_LEGACY_FALLBACK_KEYS = ("standard_answer", "correct_answer", "answer", "answers", "reference_answer")
_ANSWER_SCORE_FIELDS = {
    "score", "total_score", "max_score", "part_score", "step_score",
    "score_awarded", "answer_only_max_score", "partial_credit",
}


def answer_material_without_scores(value: Any) -> Any:
    """Copy answer material for grading; this exam's rubric alone owns scores."""
    if isinstance(value, dict):
        return {
            key: answer_material_without_scores(item)
            for key, item in value.items()
            if key not in _ANSWER_SCORE_FIELDS
        }
    if isinstance(value, list):
        return [answer_material_without_scores(item) for item in value]
    return value


def rubric_for_prompt(rubric: dict, *, question_type: str = "", standard_answer: Any = None) -> dict:
    """按实际发送的答案去重。原评分依据仍用于教师编辑、校验和复核。"""
    parts = rubric.get("parts")
    if not isinstance(parts, list):
        return rubric
    forms = standard_answer if isinstance(standard_answer, list) else [standard_answer]
    single = len(parts) == 1 and len(forms) == 1 and isinstance(forms[0], str)
    answer = forms[0].strip() if single else ""
    result = []
    for part in parts:
        if not isinstance(part, dict) or not isinstance(part.get("steps"), list):
            result.append(part)
            continue
        steps = part["steps"]
        simple = len(steps) == 1 and part.get("response_mode", "exact_objective") == "exact_objective"
        result.append({**part, "steps": [
            _prompt_step(step, question_type, answer if simple else "") if isinstance(step, dict) else step
            for step in steps
        ]})
    return {**rubric, "parts": result}


def _prompt_step(source: dict, question_type: str, answer: str) -> dict:
    step = source.copy()
    if step.get("answer_kind", "fixed") == "fixed":
        goal = step.get("core_goal")
        if goal and step.get("required_elements") == [goal]:
            del step["required_elements"]
        if answer and question_type in {"choice", "fill_blank"}:
            def redundant(text, field):
                if not isinstance(text, str):
                    return False
                excluded = field in {"counterexamples", "deduction_rules"}
                if question_type == "choice":
                    return repeats_choice(text, answer, excluded=excluded)
                return not excluded and (text in (answer, f"作答为{answer}")
                                         or (field == "equivalent_rules" and repeats_numeric_equivalence(text, answer)))

            if redundant(goal, "core_goal"):
                del step["core_goal"]
            for key in ("required_elements", "equivalent_rules", "counterexamples", "deduction_rules"):
                if isinstance(step.get(key), list):
                    step[key] = [text for text in step[key] if not redundant(text, key)]
    # 同一反例会同时投影到两个字段。教师另改过扣分规则时保留两份不同的内容。
    if isinstance(step.get("counterexamples"), list) and step["counterexamples"] == step.get("deduction_rules"):
        del step["counterexamples"]
    for key in ("required_elements", "equivalent_rules", "counterexamples", "deduction_rules"):
        if step.get(key) == []:
            del step[key]
    return step


def answer_forms_for_question(answer_key: dict, question_id: str) -> list[str]:
    if not isinstance(answer_key, dict):
        return []
    target = str(question_id or "").strip()
    if not target:
        return []
    for question in answer_key.get("questions", []):
        if not isinstance(question, dict):
            continue
        question_node = _find_matching_node(question, target)
        if question_node is None:
            continue
        return _forms_from_node(question_node) or _forms_from_node(question)
    return []


def answer_forms_map(answer_key: dict) -> dict[str, list[str]]:
    result: dict[str, list[str]] = {}
    if not isinstance(answer_key, dict):
        return result
    for question in answer_key.get("questions", []):
        if not isinstance(question, dict):
            continue
        question_id = _node_id(question)
        if question_id:
            forms = _forms_from_node(question)
            if forms:
                result[question_id] = forms
        for part in _parts(question):
            part_id = _node_id(part)
            if not part_id:
                continue
            forms = _forms_from_node(part) or _forms_from_node(question)
            if forms:
                result[part_id] = forms
    return result


def _find_matching_node(question: dict[str, Any], question_id: str) -> dict[str, Any] | None:
    if _node_id(question) == question_id:
        return question
    for part in _parts(question):
        if _node_id(part) == question_id:
            return part
    return None


def _node_id(node: dict[str, Any]) -> str:
    return str(node.get("part_id") or node.get("question_id") or "").strip()


def _parts(question: dict[str, Any]) -> list[dict[str, Any]]:
    parts = question.get("parts")
    if not isinstance(parts, list):
        return []
    return [part for part in parts if isinstance(part, dict)]


def _forms_from_node(node: dict[str, Any]) -> list[str]:
    primary_values: list[Any] = []
    accepted = node.get("accepted_forms")
    if isinstance(accepted, list):
        primary_values.extend(accepted)
    elif accepted is not None:
        primary_values.append(accepted)
    canonical = node.get("canonical_answer")
    if canonical is not None:
        primary_values.append(canonical)
    primary_forms = _stable_unique_non_empty(primary_values)
    if primary_forms:
        if canonical and not node.get("_manual_accepted_forms"):
            return filter_safe_equivalent_forms(canonical, primary_forms, max_forms=len(primary_forms))
        return primary_forms

    for key in _LEGACY_FALLBACK_KEYS:
        value = node.get(key)
        values = value if isinstance(value, list) else [value]
        forms = _stable_unique_non_empty(values)
        if forms:
            return forms
    return []


def _stable_unique_non_empty(values: list[Any]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for value in values:
        text = str(value or "").strip()
        if not text or text in seen:
            continue
        seen.add(text)
        result.append(text)
    return result
