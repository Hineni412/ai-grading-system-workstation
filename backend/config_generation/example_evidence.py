"""Narrow output contract for the optional exam example pass."""
from __future__ import annotations

import re
from copy import deepcopy
from dataclasses import replace

from backend.llm.structured_output import INTEGER, STRING, STRINGS, array_of, object_schema, strict_format
from question_bank.solution_evidence.contracts import QuestionSolutionEvidence
from question_bank.training_criteria.combined_analysis import (
    UnmappedFineTermResolver, compose_generated_config_from_skeletons,
)

from .normalization import normalize_new_generated_config_payload
from .quality import blocking_quality_question_ids


def review_format():
    point = object_schema(
        target=STRING, observable_evidence=STRING, justification=STRING, answer_anchor=STRING,
        depends_on=array_of(INTEGER), equivalent_rules=STRINGS, counterexamples=STRINGS,
    )
    return strict_format("exam_example_review", changes=array_of(object_schema(
        question_id=STRING, part_id=STRING, full_answer=STRING, points=array_of(point),
    )))


def _clean(text):
    return re.sub(r"[\s$]", "", text)


def _keeps_result(part, new_solution):
    answer = _clean(part["canonical_answer"])
    original = _clean(part["full_answer"])
    if answer and answer in original and answer not in new_solution:
        return False
    # A system's answers may be listed together in the key but derived on
    # separate lines. Check whole assignments, so x=1 does not match x=11.
    assignments = re.compile(r"(?<![a-zA-Z0-9])([a-zA-Z]=[+-]?\d+(?:\.\d+)?)(?![\d./])")
    required = set(assignments.findall(answer)) & set(assignments.findall(original))
    return required.issubset(assignments.findall(new_solution))


def can_revise(part):
    # Replacing steps cannot silently discard distinct existing links or
    # change a rubric based on open conditions into a fixed answer.
    if part["response_mode"] not in {"process_required", "visual_construction"}:
        return False
    before = part["evidence_points"]
    if not before:
        return False
    links = before[0]["fine_term_links"]
    return len(links) <= 1 and all(
        p["fine_term_links"] == links and p.get("answer_kind", "fixed") == "fixed" for p in before
    )


def _revise_part(part, change):
    """Part identity, canonical results, presentation and teacher rules stay fixed."""
    steps = change["points"]
    floor = 2 if part["response_mode"] == "process_required" else 1
    solution = _clean(change["full_answer"])
    if (not floor <= len(steps) <= 18 or len({_clean(s["target"]) for s in steps}) != len(steps)
            or not solution):
        raise ValueError("无效的步骤拆分")
    links = part["evidence_points"][0]["fine_term_links"]
    if not _keeps_result(part, solution):
        raise ValueError("调整后的解答缺少原结论")
    points = []
    for i, step in enumerate(steps, 1):
        if any(type(d) is not int or d < 1 or d >= i for d in step["depends_on"]):
            raise ValueError("依赖步骤越界")
        anchor = _clean(step["answer_anchor"])
        if not anchor or anchor not in solution:
            raise ValueError("步骤依据未出现在新解答中")
        points.append({
            **step, "evidence_point_id": f'{part["part_id"]}-step-{i}', "step_index": i,
            "depends_on": [points[d - 1]["evidence_point_id"] for d in step["depends_on"]],
            "fine_term_links": deepcopy(links), "answer_kind": "fixed",
        })
    part.update(full_answer=change["full_answer"], evidence_points=points)


def revised_item(item, changes, eligible_parts):
    """Rebuild from a private copy. Never apply a partially validated question."""
    payload = deepcopy(item.solution_evidence_payload)
    parts = {p["part_id"]: p for p in payload["parts"]}
    replaced = set()
    remap = {}
    for change in changes:
        pid = change["part_id"]
        if (change["question_id"] != item.source_question_ref or pid in replaced
                or pid not in eligible_parts or pid not in parts):
            raise ValueError("范例调整的题号或小问不符")
        part = parts[pid]
        before = part["evidence_points"]
        _revise_part(part, change)
        for point in before:
            matches = [s["evidence_point_id"] for s in part["evidence_points"]
                       if s["target"] == point["target"] or s["answer_anchor"] == point["answer_anchor"]]
            remap[point["evidence_point_id"]] = matches[0] if len(matches) == 1 else None
        replaced.add(pid)
    # A step number can now mean a different mathematical achievement.
    tags = deepcopy(item.tag_analysis)
    for pattern in tags.get("predicted_error_patterns") or ():
        trigger = pattern.get("trigger_value")
        if pattern.get("trigger_kind") == "step" and trigger in remap:
            if remap[trigger]:
                pattern["trigger_value"] = remap[trigger]
            else:
                pattern.update(trigger_kind="observation", trigger_value=pattern["pattern"])
    evidence = QuestionSolutionEvidence.from_model_dict(
        payload, question_id=item.analysis_question_id, source_content_hash=item.source_content_hash,
        resolver=UnmappedFineTermResolver(),
    )
    revised = replace(item, tag_analysis=tags, parsed_evidence=evidence,
                      solution_evidence_payload=payload, _checkpoint_resolver=None)
    structure = compose_generated_config_from_skeletons((revised.grading_config_skeleton(),), exam_title="本场考试")
    normalize_new_generated_config_payload(structure)
    if blocking_quality_question_ids(structure):
        raise ValueError("调整后的评分点不能用于本场评分")
    return revised
