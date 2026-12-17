from __future__ import annotations

import copy
import json
import sqlite3
import uuid
from contextlib import closing
from dataclasses import asdict
from pathlib import Path
from typing import Any

from backend.config_workspace.editor import (
    ConfigEditorEdit, ConfigEditorValidationError, ManualPartAnswerInput, ReplaceQuestionStructureCommand, _row_id,
)
from backend.scan_grading.equivalence_engine import (
    accepted_equivalent_forms, equivalent_form_key, read_system_solution,
)
from question_bank.knowledge_graph_release.contracts import stable_record_hash
from question_bank.solution_evidence.contracts import CoreResolution, QuestionSolutionEvidence
from question_bank.solution_evidence.evidence_snapshot import (
    annotate_rubric_payload, load_snapshot, resolve_evidence_part_id,
)


def invalid_evidence(message: str, field: str = "evidence") -> ConfigEditorValidationError:
    return ConfigEditorValidationError(({
        "code": "invalid_evidence_edit", "severity": "error", "row_id": None,
        "field": field, "message": message,
    },))


def _link_names(questions: dict[str, Any], bank_db_path: Path | None) -> dict[str, dict[str, str]]:
    names_by_question = {
        qid: {str(link["stable_key"]): str(link.get("name") or link["stable_key"])
              for links in question.get("links", {}).values() for link in links
              if link.get("stable_key")}
        for qid, question in questions.items()
    }
    keys_by_release: dict[str, set[str]] = {}
    for qid, names in names_by_question.items():
        if names:
            release_id = questions[qid].get("graph_release_id") or ""
            keys_by_release.setdefault(release_id, set()).update(names)
    if not keys_by_release or bank_db_path is None or not bank_db_path.is_file():
        return names_by_question

    with closing(sqlite3.connect(bank_db_path.as_uri() + "?mode=ro", uri=True)) as conn:
        published = {
            release_id: dict(conn.execute(
                "SELECT stable_key,display_name FROM knowledge_graph_node_profiles WHERE release_id=? "
                "AND stable_key IN (SELECT value FROM json_each(?))",
                (release_id, json.dumps(list(keys))),
            ))
            for release_id, keys in keys_by_release.items()
        }
    for qid, names in names_by_question.items():
        published_names = published.get(questions[qid].get("graph_release_id") or "", {})
        for key in names.keys() & published_names.keys():
            names[key] = str(published_names[key])
    return names_by_question


def attach_editor_evidence(rows: list[dict[str, Any]], payload: dict[str, Any],
                           upload_config_dir: Path, session_id: int, bank_db_path: Path | None) -> None:
    snapshot = load_snapshot(upload_config_dir, session_id)
    if snapshot is None:
        return
    annotated = copy.deepcopy(payload)
    annotate_rubric_payload(annotated["rubric"], snapshot, session_id,
                           answer_key=annotated.get("answer_key"))
    by_question = {str(q["question_id"]): q for q in annotated["rubric"]["questions"]}
    frozen_questions = {qid: question for qid, question in snapshot["questions"].items()
                        if qid in by_question and question and question.get("usable")}
    link_names = _link_names(frozen_questions, bank_db_path)
    rows_by_key: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
    for row in rows:
        key = row["question_id"], row["part_id"], row["step_id"]
        rows_by_key.setdefault(key, []).append(row)
    for qid, frozen in frozen_questions.items():
        question = by_question[qid]
        names = link_names[qid]
        parts = {str(p["part_id"]): p for p in frozen["evidence"]["parts"]}
        for part in question.get("parts", []):
            evidence_pid = resolve_evidence_part_id(part, frozen, qid)
            evidence_part = parts.get(evidence_pid)
            if evidence_part is None:
                continue
            points = {p["evidence_point_id"]: p for p in evidence_part["evidence_points"]}
            for step in part.get("steps", []):
                refs = step.get("evidence_point_ids") or []
                if not refs or any(pid not in points for pid in refs):
                    continue
                projected = []
                for pid in refs:
                    point = points[pid]
                    projected.append({
                        "point_id": pid, "target": point["target"],
                        "justification": point.get("justification") or point["observable_evidence"],
                        "answer_anchor": point.get("answer_anchor") or point["observable_evidence"],
                        "observable_evidence": point["observable_evidence"],
                        "depends_on": point.get("depends_on", []),
                        "equivalent_rules": point.get("equivalent_rules", []),
                        "counterexamples": point.get("counterexamples", []),
                        "answer_kind": point.get("answer_kind", "fixed"),
                        "links": [{"stable_key": link["stable_key"],
                                   "name": names.get(link["stable_key"], link["stable_key"]),
                                   "role": link["role"], "weight": link["weight"]}
                                  for link in frozen.get("links", {}).get(pid, [])
                                  if link.get("stable_key") and link.get("resolution_status", "resolved") == "resolved"],
                    })
                key = qid, str(part["part_id"]), str(step["step_id"])
                for row in rows_by_key.get(key, ()):
                    row["evidence"] = {"version_id": frozen["source_evidence_version_id"],
                                       "part_id": evidence_pid, "points": projected,
                                       "operation_id": frozen.get("editor_operation_id")}


def _update_linked_part_answer(
    source_part: dict[str, Any], answer_part: dict[str, Any], rubric_part: dict[str, Any],
    update: ManualPartAnswerInput,
) -> None:
    canonical = update.canonical_answer.strip()
    system = read_system_solution(canonical)
    if system is not None:
        canonical = system.as_latex()
    reference_keys = {
        equivalent_form_key(text)
        for text in (source_part.get("full_answer"), answer_part.get("answer"), update.full_answer)
    }
    forms = accepted_equivalent_forms(
        canonical,
        [form for form in update.accepted_forms if equivalent_form_key(form) not in reference_keys],
        expand=False,
    )
    source_part.update(canonical_answer=canonical, accepted_forms=forms)
    answer_part.update(canonical_answer=canonical, accepted_forms=forms, _manual_accepted_forms=True)
    if update.full_answer is not None:
        full_answer = update.full_answer.strip()
        source_part["full_answer"] = full_answer
        if answer_part.get("analysis") == answer_part.get("answer"):
            answer_part["analysis"] = full_answer
        answer_part["answer"] = full_answer or canonical
        if "standard_answer" in answer_part:
            answer_part["standard_answer"] = answer_part["answer"]
    if update.deduction_policy is not None:
        policy = list(dict.fromkeys(rule.strip() for rule in update.deduction_policy if rule.strip()))
        source_part["deduction_policy"] = policy
        rubric_part["deduction_policy"] = policy


def prepare_evidence_edit(base: dict[str, Any], candidate: dict[str, Any],
                          snapshot: dict[str, Any], command: ReplaceQuestionStructureCommand,
                          session_id: int, bank_db_path: Path,
                          row_edits: dict[str, ConfigEditorEdit]) -> dict[str, Any]:
    qid = command.question_id
    frozen = snapshot["questions"].get(qid)
    if not frozen or not frozen.get("usable"):
        raise invalid_evidence("本题没有可编辑的考试判定快照。请先完成题库关联。")
    sync = command.sync_evidence
    assert sync is not None
    if sync.evidence_version_id != frozen.get("source_evidence_version_id"):
        raise invalid_evidence("考试判定版本已变化，请重新打开评分步骤。")
    old_question = next(q for q in base["rubric"]["questions"] if q["question_id"] == qid)
    new_question = next(q for q in candidate["rubric"]["questions"] if q["question_id"] == qid)
    old_parts = {str(p["part_id"]): p for p in old_question.get("parts", [])}
    if [p.part_id for p in command.parts] != list(old_parts):
        raise invalid_evidence("同步题库时只能调整现有小问内的步骤，不能新增、删除或移动小问。")
    new_parts = {str(p["part_id"]): p for p in new_question["parts"]}
    answer_item = next(q for q in candidate["answer_key"]["questions"] if q["question_id"] == qid)
    answer_parts = {str(p["part_id"]): p for p in answer_item["parts"]}
    names = _link_names({qid: frozen}, bank_db_path)[qid]
    evidence = copy.deepcopy(frozen["evidence"])
    evidence_parts = {p["part_id"]: p for p in evidence["parts"]}
    next_links: dict[str, list[dict[str, Any]]] = {}
    for part_input in command.parts:
        old_part = old_parts[part_input.part_id]
        part_key = resolve_evidence_part_id(old_part, frozen, qid)
        source_part = evidence_parts.get(part_key)
        if source_part is None:
            raise invalid_evidence("小问没有明确的题库判定关联，不能同步。")
        if part_input.answer_update is not None:
            _update_linked_part_answer(
                source_part, answer_parts[part_input.part_id], new_parts[part_input.part_id],
                part_input.answer_update,
            )
        old_steps = {str(s["step_id"]): s for s in old_part.get("steps", [])}
        source_ids = [sid for step in part_input.steps for sid in (step.source_step_ids or ())]
        if source_ids != list(old_steps):
            raise invalid_evidence("只能合并同一小问内的相邻步骤，原步骤不能重复、遗漏或改变顺序。")
        old_points = {p["evidence_point_id"]: p for p in source_part["evidence_points"]}
        mapped_points: dict[str, str] = {}
        local_ids: dict[str, str] = {}
        prepared: list[tuple[Any, dict[str, Any], list[str]]] = []
        for step in part_input.steps:
            if step.evidence is None or step.source_step_ids is None:
                raise invalid_evidence("每个步骤都需要明确确认判定资料。")
            source_points = [pid for sid in step.source_step_ids
                             for pid in old_steps[sid].get("evidence_point_ids", [])]
            if step.source_step_ids and (not source_points or any(pid not in old_points for pid in source_points)):
                raise invalid_evidence("原步骤的判定点关联不完整，不能同步。")
            allowed = {link["stable_key"] for pid in source_points
                       for link in frozen.get("links", {}).get(pid, []) if link.get("stable_key")
                       and link.get("resolution_status", "resolved") == "resolved"}
            links = [asdict(link) for link in step.evidence.links]
            keys = [link["stable_key"] for link in links]
            if len(keys) != len(set(keys)) or not set(keys).issubset(allowed):
                raise invalid_evidence("知识关联必须来自所选原步骤，同一标签只能保留一个角色和权重。")
            if sum(key.startswith("sk_") and link["role"] == "direct"
                   for key, link in zip(keys, links)) > 1:
                raise invalid_evidence("一个判定点最多保留一个直接关键步骤，请选择或暂不关联。")
            point = {"target": step.core_goal.strip(), **asdict(step.evidence)}
            point.pop("links")
            point["depends_on"] = list(point["depends_on"])
            point["equivalent_rules"] = list(point["equivalent_rules"])
            point["counterexamples"] = list(point["counterexamples"])
            prior = old_points.get(source_points[0]) if len(source_points) == 1 else None
            old_links = [{key: link[key] for key in ("stable_key", "role", "weight")}
                         for link in frozen.get("links", {}).get(source_points[0], [])
                         if link.get("stable_key") and link.get("resolution_status", "resolved") == "resolved"] if prior else []
            same = prior is not None and all(
                point[key] == prior.get(key, "fixed" if key == "answer_kind" else [])
                for key in point
            ) and sorted(links, key=lambda link: link["stable_key"]) == sorted(old_links, key=lambda link: link["stable_key"])
            pid = source_points[0] if same else "teacher-" + uuid.uuid5(
                uuid.NAMESPACE_URL, f"exam-evidence:{session_id}:{sync.operation_id}:{part_key}:{step.step_id}").hex
            point.update(evidence_point_id=pid, step_index=len(prepared) + 1,
                         fine_term_links=[{
                             "fine_term_id": link["stable_key"],
                             "fine_term_name": names.get(link["stable_key"], link["stable_key"]),
                             "role": link["role"],
                             "core_resolution": {"status": "resolved", "stable_keys": [link["stable_key"]], "reason": ""},
                         } for link in links])
            local_ids[step.step_id] = pid
            for source_id in source_points:
                if source_id in mapped_points:
                    raise invalid_evidence("同一题库判定点不能归入多个新步骤。")
                mapped_points[source_id] = pid
            next_links[pid] = [{**link, "term_id": link["stable_key"], "resolution_status": "resolved",
                                "source_kind": "teacher", "name": names.get(link["stable_key"], link["stable_key"])}
                               for link in links]
            prepared.append((step, point, source_points))
        if set(mapped_points) != set(old_points):
            raise invalid_evidence("本题仍有未归入评分步骤的原判定点，请先补全关联。")
        prior_ids: set[str] = set()
        rubric_part = new_parts[part_input.part_id]
        rubric_part["evidence_part_id"] = part_key
        rubric_part.pop("uncovered_evidence_point_ids", None)
        for (step, point, source_points), rubric_step in zip(prepared, rubric_part["steps"]):
            dependencies: list[str] = []
            for ref in point["depends_on"]:
                resolved = mapped_points.get(ref) or local_ids.get(ref)
                if resolved == point["evidence_point_id"] and ref in source_points:
                    continue
                if resolved not in prior_ids:
                    raise invalid_evidence("步骤只能依赖同一小问内更早的步骤，不能依赖自身、后续步骤或其他小问。")
                if resolved not in dependencies:
                    dependencies.append(resolved)
            point["depends_on"] = dependencies
            prior_ids.add(point["evidence_point_id"])
            for key in ("goal", "criterion", "description", "alternative_methods", "equivalent_answers", "rubrics"):
                rubric_step.pop(key, None)
            # The bank stores a single evidence description. Preserve explicit exam rules
            # already validated by apply_config_editor_changes in the same structure save.
            edit = row_edits.get(_row_id(qid, part_input.part_id, step.step_id))
            local_rules = {
                key: rubric_step[key] for key in ("required_elements", "deduction_rules", "equivalent_rules")
                if part_input.answer_update is None and edit is not None and getattr(edit, key) is not None
            }
            rubric_step.update(
                core_goal=point["target"], required_elements=[point["observable_evidence"]],
                deduction_rules=point["counterexamples"] if part_input.answer_update is not None else [],
                justification=point["justification"], answer_anchor=point["answer_anchor"],
                observable_evidence=point["observable_evidence"], depends_on=dependencies,
                equivalent_rules=point["equivalent_rules"], counterexamples=point["counterexamples"],
                answer_kind=point["answer_kind"], evidence_point_ids=[point["evidence_point_id"]],
            )
            rubric_step.update(local_rules)
        source_part["evidence_points"] = [point for _, point, _ in prepared]
    if any(part.answer_update is not None for part in command.parts):
        if len(answer_parts) == 1:
            answer_part = next(iter(answer_parts.values()))
            answer_item.update(
                canonical_answer=answer_part["canonical_answer"],
                accepted_forms=answer_part["accepted_forms"],
            )
        else:
            answer_item["canonical_answer"] = "；".join(
                f"（{index}）{part['canonical_answer']}"
                for index, part in enumerate(answer_parts.values(), 1) if part.get("canonical_answer")
            )
            answer_item["accepted_forms"] = []
    model = {key: evidence[key] for key in ("question_id", "parts", "auxiliary_rules", "rationale", "confidence")}
    model["schema_version"] = "question-solution-evidence-v2"
    try:
        normalized = decode_evidence(model, str(evidence["source_content_hash"]))
    except ValueError as exc:
        raise invalid_evidence(str(exc)) from exc
    graph = str(frozen.get("graph_release_id") or "")
    version = stable_record_hash("solution-evidence-graph-version", normalized.version_id, graph) if graph else normalized.version_id
    next_frozen = {**copy.deepcopy(frozen), "evidence": normalized.to_dict(),
                   "source_evidence_version_id": version, "links": next_links,
                   "editor_operation_id": sync.operation_id}
    snapshot["questions"][qid] = next_frozen
    new_question["source_evidence_version_id"] = version
    new_question["evidence_edit_operation_id"] = sync.operation_id
    return {"question_id": normalized.question_id, "question_ref": qid,
            "expected_version": sync.evidence_version_id, "version_id": version,
            "operation_id": sync.operation_id,
            "graph_release_id": graph, "source_reference": f"exam-editor:{session_id}:{sync.operation_id}",
            "evidence": normalized.to_dict(), "links": next_links}


def decode_evidence(payload: dict[str, Any], source_hash: str | None = None) -> QuestionSolutionEvidence:
    class ResolvedKeys:
        def resolve(self, key: str) -> CoreResolution:
            return CoreResolution("resolved", (key,))

    model = {key: payload[key] for key in ("schema_version", "question_id", "parts", "auxiliary_rules", "rationale", "confidence")}
    model = copy.deepcopy(model)
    for part in model["parts"]:
        for point in part["evidence_points"]:
            for link in point["fine_term_links"]:
                link.pop("core_resolution", None)
    return QuestionSolutionEvidence.from_model_dict(
        model, question_id=int(payload["question_id"]),
        source_content_hash=source_hash or payload["source_content_hash"], resolver=ResolvedKeys())
