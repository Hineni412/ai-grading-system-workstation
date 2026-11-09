"""Per-part difficulty reads referencing the existing solution evidence.

Per-part difficulty has one source: the formula score in
``question_part_difficulty_features`` (active rows). This module only reads;
it never stores a second tag truth or changes a frozen marking standard.
"""
from __future__ import annotations

import hashlib
import json
from question_bank.stored_json import load_stored_json
import re
import sqlite3
from collections.abc import Iterator, Mapping, MutableMapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

LEGACY_ESSAY_TYPES = ("解答题（画图）", "解答题（计算）", "解答题（证明）")


@dataclass(frozen=True)
class SourceHash:
    """Per-question content check reusable across snapshot rebuilds."""
    input_key: str                      # source_input_key(question row)
    current: str                        # solution_evidence_source_content_hash(input)
    legacy: tuple[tuple[str, str], ...]  # (legacy essay type, hash); only for 解答题, else ()
    compatible: tuple[str, ...] = ()


def source_input_key(row: Mapping[str, Any]) -> str:
    """Fingerprint the question-row fields that feed the content hash."""
    payload = [
        row.get("question_text"), row.get("answer_text"), row.get("question_type"),
        bool(row.get("has_images")), row.get("image_paths"),
    ]
    return hashlib.sha256(json.dumps(
        payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")).hexdigest()


def _input_source_hashes(question: Any, input_key: str = "") -> SourceHash:
    from question_bank.training_criteria.analysis import _reuse_source_content

    if type(input_key) is not str or len(input_key) > 256:
        return _compute_input_source_hashes(question, input_key)
    return _reuse_source_content(
        question, f"source_bundle:{input_key}",
        lambda: _compute_input_source_hashes(question, input_key),
    )


def _compute_input_source_hashes(question: Any, input_key: str = "") -> SourceHash:
    from question_bank.training_criteria.analysis import (
        compatible_source_content_hashes,
        solution_evidence_source_content_hash,
    )
    context = question.tagging_context
    legacy = ()
    if context.question_type == "解答题":
        legacy = tuple(
            (kind, hashed)
            for kind in LEGACY_ESSAY_TYPES
            for hashed in compatible_source_content_hashes(
                replace(question, tagging_context=replace(context, question_type=kind)),
                kind="solution_evidence",
            )
        )
    return SourceHash(
        input_key=input_key,
        current=solution_evidence_source_content_hash(question),
        legacy=legacy,
        compatible=tuple(compatible_source_content_hashes(question, kind="solution_evidence")),
    )


def alias_from_hashes(entry: SourceHash, expected: str) -> str | None:
    """The ``source_alias`` result computed from a stored ``SourceHash``."""
    if entry.current == expected or expected in entry.compatible:
        return ""
    matches = list(dict.fromkeys(kind for kind, hashed in entry.legacy if hashed == expected))
    return matches[0] if len(matches) == 1 else None


@contextmanager
def reading(db_path: Path, connection: sqlite3.Connection | None = None) -> Iterator[sqlite3.Connection]:
    if connection is None:
        from question_bank.services.question_read_service import _ACTIVE_READ_SCOPE
        scope = _ACTIVE_READ_SCOPE.get()
        if scope is not None and (Path(db_path) == scope.source
                                  or Path(db_path).resolve() == scope.source):
            connection = scope.connection
    if connection is not None:
        original_factory = connection.row_factory
        connection.row_factory = sqlite3.Row
        try:
            yield connection
        finally:
            connection.row_factory = original_factory
        return
    borrowed = sqlite3.connect(Path(db_path).resolve().as_uri() + "?mode=ro", uri=True)
    borrowed.row_factory = sqlite3.Row
    try:
        borrowed.execute("PRAGMA query_only=ON")
        borrowed.execute("BEGIN")
        yield borrowed
    finally:
        borrowed.close()


def source_alias(question: Any, expected: str) -> str | None:
    from question_bank.training_criteria.analysis import solution_evidence_source_content_hash

    if solution_evidence_source_content_hash(question) == expected:
        return ""
    return alias_from_hashes(_input_source_hashes(question), expected)


def current_inputs(db_path: Path, ids: Sequence[int], connection: sqlite3.Connection, *,
                   data_root: Path | None = None,
                   load_failures: MutableMapping[int, str] | None = None) -> dict[int, Any]:
    if not ids:
        return {}
    from question_bank.training_criteria.adapters import QuestionAnalysisInputLoader
    root = Path(data_root) if data_root is not None else Path(db_path).parent.parent
    return {q.question_id: q for q in QuestionAnalysisInputLoader(
        db_path=db_path, data_root=root, external_connection=connection,
    ).load(ids, load_failures=load_failures)}


def load_profiles(db_path: Path, ids: Sequence[int], *, connection: sqlite3.Connection | None = None,
                  verify_source: bool = False, data_root: Path | None = None,
                  question_inputs: Mapping[int, Any] | None = None,
                  source_hashes: MutableMapping[int, SourceHash] | None = None) -> dict[int, dict[str, Any]]:
    """Read saved evidence and difficulty for the selected questions.

    Source comparison is available only to explicit generation/adoption callers.
    Ordinary reads retain the saved evidence after question material changes.
    """
    if not ids:
        return {}
    from question_bank.training_criteria.analysis import solution_evidence_source_content_hash

    with reading(db_path, connection) as conn:
        marks = ",".join("?" for _ in ids)
        current_rows = ""
        selected_rows = ""
        parameters = list(ids)
        if not verify_source:
            # Ordinary reads always choose the newest preferred row. Select
            # its identity before fetching the potentially large JSON body.
            current_rows = f"""WITH preferred AS (
                SELECT rowid AS chosen_rowid,
                       ROW_NUMBER() OVER (PARTITION BY question_id ORDER BY
                           status = 'approved' DESC, created_at DESC, rowid DESC) AS position
                FROM question_solution_evidence_versions
                WHERE status IN ('proposed', 'approved') AND question_id IN ({marks})
            ) """
            selected_rows = "AND v.rowid IN (SELECT chosen_rowid FROM preferred WHERE position=1)"
            parameters = [*ids, *ids]
        # created_at has second precision; when two usable versions tie, the
        # most recently inserted row (max rowid) wins.
        rows = [
            row
            for row in conn.execute(
                current_rows + f"""SELECT v.question_id, v.evidence_version_id, v.evidence_json,
                           v.source_content_hash AS evidence_source_hash,
                           v.status AS evidence_status, v.graph_release_id,
                           v.source_kind, v.source_reference, v.created_by,
                           v.created_at, v.updated_at, v.decision_by,
                           v.decision_note, v.decided_at
                    FROM question_solution_evidence_versions v
                    JOIN questions q ON q.id = v.question_id AND q.is_deleted = 0
                    WHERE v.status IN ('proposed', 'approved')
                      AND v.question_id IN ({marks})
                      {selected_rows}
                    ORDER BY v.status = 'approved', v.created_at, v.rowid""", parameters,
            ).fetchall()
        ]
        seen: set[int] = set()
        candidates: dict[int, list[Any]] = {}
        deduped: list[Any] = []
        for row in reversed(rows):
            question_id = int(row["question_id"])
            candidates.setdefault(question_id, []).append(row)
            if question_id in seen:
                continue
            seen.add(question_id)
            deduped.append(row)
        rows = deduped
        features: dict[int, dict[str, Any]] = {}
        if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='question_part_difficulty_features'").fetchone() is not None:
            for row in conn.execute(
                f"""SELECT question_id, part_id, features_json, formula_difficulty,
                           formula_version, source_content_hash
                    FROM question_part_difficulty_features
                    WHERE is_active = 1 AND question_id IN ({marks})""", list(ids),
            ).fetchall():
                features.setdefault(int(row["question_id"]), {})[str(row["part_id"])] = row
        result = {}
        inputs = {}
        load_failures: dict[int, str] = {}
        question_rows: dict[int, Any] = {}
        if rows and verify_source:
            question_rows = {
                int(row["id"]): dict(row)
                for row in conn.execute(
                    f"SELECT * FROM questions WHERE id IN ({marks}) AND is_deleted = 0", list(ids),
                ).fetchall()
            }
            if question_inputs is not None:
                # A caller that already loaded this batch can reuse its exact
                # question inputs. Source comparison still runs for every profile.
                inputs = question_inputs
            else:
                # The read service supplies these entries only while its asset
                # manifest, file dependencies and calculation version match.
                missing_ids = [int(row["question_id"]) for row in rows
                    if source_hashes is None or (entry := source_hashes.get(int(row["question_id"]))) is None
                    or entry.input_key != source_input_key(question_rows[int(row["question_id"])])]
                inputs = current_inputs(
                    db_path, missing_ids, conn,
                    data_root=data_root, load_failures=load_failures)
            if source_hashes is not None:
                for question_id, question in inputs.items():
                    row = question_rows.get(question_id)
                    source_hashes[question_id] = _input_source_hashes(
                        question, source_input_key(row) if row is not None else "")
            selected = []
            for row in rows:
                question_id = int(row["question_id"])
                question = inputs.get(question_id)
                if (source_hashes is None and question is not None
                        and question_id not in load_failures
                        and str(row["evidence_source_hash"]) == solution_evidence_source_content_hash(question)):
                    selected.append(row)
                    continue
                entry = (source_hashes.get(question_id) if source_hashes is not None
                         else _input_source_hashes(question) if question is not None else None)
                if entry is not None and question_id not in load_failures:
                    row = next((candidate for candidate in candidates[question_id]
                        if alias_from_hashes(entry, str(candidate["evidence_source_hash"])) is not None), row)
                selected.append(row)
            rows = selected
        from question_bank.solution_evidence.repository import (
            _classification_from_evidence_payload,
        )
        for row in rows:
            question_id = int(row["question_id"])
            if (verify_source and question_id not in inputs
                    and (source_hashes is None or question_id not in source_hashes)
                    or question_id in load_failures):
                result[question_id] = {"question_id": question_id,
                    "evidence_version_id": str(row["evidence_version_id"]),
                    "available": False, "reason": load_failures.get(question_id, "question_content_unavailable"),
                    "evidence": {}, "parts": [], "revision": ""}
                continue
            try:
                evidence = load_stored_json(row["evidence_json"])
                if (not isinstance(evidence, dict) or not isinstance(evidence.get("parts"), list)
                        or not evidence["parts"] or any(
                            not isinstance(part, dict)
                            or not isinstance(part.get("evidence_points", []), list)
                            or any(not isinstance(point, dict) for point in part.get("evidence_points", []))
                            for part in evidence["parts"])):
                    raise ValueError("evidence structure is unreadable")
                evidence["whole_question_classification"] = _classification_from_evidence_payload(evidence)
            except (AttributeError, TypeError, ValueError):
                result[question_id] = {"question_id": question_id,
                    "evidence_version_id": str(row["evidence_version_id"]),
                    "available": False, "reason": "evidence_unreadable",
                    "evidence": {}, "parts": [], "revision": ""}
                continue
            evidence_source_hash = str(row["evidence_source_hash"])
            alias = ""
            if verify_source:
                if source_hashes is not None and question_inputs is None:
                    entry = source_hashes[question_id]
                    current_hash = entry.current
                    alias = alias_from_hashes(entry, evidence_source_hash)
                else:
                    question = inputs[question_id]
                    current_hash = solution_evidence_source_content_hash(question)
                    alias = source_alias(question, evidence_source_hash)
            else:
                current_hash = evidence_source_hash
            parts = []
            for part in evidence.get("parts", []):
                feature = features.get(question_id, {}).get(str(part.get("part_id")))
                rationale = ""
                corrections = []
                formula_version = ""
                difficulty = None
                if feature is not None:
                    from question_bank.services.standard_difficulty import (
                        _legacy_question_content_fingerprint, difficulty_source_content_hash_matches,
                    )
                    if verify_source and source_hashes is not None and question_inputs is None:
                        stale = str(feature["source_content_hash"]) not in {
                            current_hash, _legacy_question_content_fingerprint(question_rows[question_id]),
                        }
                    else:
                        stale = verify_source and not difficulty_source_content_hash_matches(
                            question_rows[question_id], str(feature["source_content_hash"]),
                            analysis_input=inputs.get(question_id),
                        )
                    if not stale:
                        difficulty = feature["formula_difficulty"]
                    try:
                        feature_payload = json.loads(str(feature['features_json'] or '{}')) or {}
                        rationale = str(feature_payload.get('evidence') or '')
                        corrections = list(feature_payload.get('corrections') or [])
                    except (TypeError, ValueError):
                        rationale = ""
                    formula_version = str(feature["formula_version"])
                parts.append({"part_id": part.get("part_id"), "difficulty": difficulty,
                              "source": "formula", "rationale": rationale,
                              **({'corrections': corrections} if corrections else {}),
                              "formula_version": formula_version})
            revision = ":".join([
                str(row["evidence_version_id"]), str(row["updated_at"] or ""),
                *(f"{part['part_id']}={part['difficulty']}:{part['formula_version']}" for part in parts),
            ])
            available = alias is not None if verify_source else True
            result[question_id] = {
                "question_id": question_id,
                "evidence_version_id": str(row["evidence_version_id"]),
                "evidence": evidence,
                "evidence_source_hash": evidence_source_hash,
                "evidence_status": str(row["evidence_status"]),
                "graph_release_id": row["graph_release_id"],
                "current_source_content_hash": current_hash,
                "source_type_alias": alias or "",
                "available": available,
                "reason": None if available else "part_assessment_source_changed",
                "revision": revision,
                "parts": parts,
                **{key: row[key] for key in ("source_kind", "source_reference", "created_by",
                    "created_at", "updated_at", "decision_by", "decision_note", "decided_at")},
            }
        return result


def direct_targets(part: Mapping[str, Any], links: Mapping[str, Sequence[Any]]) -> tuple[str, ...]:
    """Stable keys of a part's resolved direct links from the links table."""
    from question_bank.solution_evidence.knowledge_links import direct_targets_for_part
    return direct_targets_for_part(part, links)


def exam_assessment_state(assessment: Mapping[str, Any], metadata: Mapping[str, Any], *, teacher_final: bool,
                          teacher_score: float | None = None) -> dict[str, Any]:
    result = dict(assessment)
    if result.get("granularity") not in {"part", "step"}:
        return result
    if metadata.get("answer_is_blank_or_no_valid_work") is True and not (teacher_final and teacher_score is not None and teacher_score > 0):
        result.update(eligible=False, reason="blank_or_no_valid_work")
    elif not teacher_final and (metadata.get("need_review") is True or metadata.get("answer_discarded_by_smudge") is True):
        result.update(eligible=False, reason="assessment_needs_review")
    else:
        result["eligible"] = True
    return result


def match_rubric_parts(rubric_question: Mapping[str, Any], evidence: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    """Match complete step obligations uniquely, never by count, label or array position."""
    parts = evidence.get("parts", [])
    matched: dict[str, dict[str, Any]] = {}
    used: set[str] = set()
    rubric_parts = rubric_question.get("parts") or [rubric_question]
    if len(rubric_parts) != len(parts):
        return {}
    for rubric_part in rubric_parts:
        steps = rubric_part.get("steps", [])
        candidates = []
        for part in parts:
            if part.get("response_mode") != rubric_part.get("response_mode"):
                continue
            if any(key in rubric_part and rubric_part[key] != part.get(key, [] if key == "proof_obligations" else False)
                   for key in ("proof_obligations", "allow_alternative_methods")):
                continue
            points = part.get("evidence_points", [])
            if not steps or len(steps) != len(points):
                continue
            by_goal = {str(point.get("target")): point for point in points}
            if len(by_goal) != len(points):
                continue
            valid = True
            for step in steps:
                point = by_goal.get(str(step.get("core_goal")))
                if point is None:
                    valid = False
                    break
                required = list(dict.fromkeys(str(point[k]).strip() for k in ("justification", "answer_anchor", "observable_evidence") if str(point.get(k) or "").strip()))
                # Current skeletons keep only observable student work here;
                # older skeletons also included explanation and answer anchors.
                observable = {str(point.get("observable_evidence") or "").strip()} - {""}
                if set(step.get("required_elements") or []) not in (set(required), observable):
                    valid = False
                    break
                if set(step.get("counterexamples") or []) != set(point.get("counterexamples") or []) or set(step.get("equivalent_rules") or []) != set(point.get("equivalent_rules") or []):
                    valid = False
                    break
            if valid:
                candidates.append(part)
        if len(candidates) != 1 or candidates[0]["part_id"] in used:
            return {}
        part = candidates[0]
        used.add(part["part_id"])
        matched[str(rubric_part.get("part_id") or rubric_question.get("question_id"))] = part
    return matched


def historical_source_matches(db_path: Path, profile: Mapping[str, Any], rubric: Mapping[str, Any],
                              connection: sqlite3.Connection | None = None, *, session_id: str | int | None = None,
                              data_root: Path | None = None) -> bool:
    version_id = rubric.get("source_evidence_version_id")
    if not version_id:
        return False
    with reading(db_path, connection) as conn:
        row = conn.execute("SELECT question_id,source_content_hash FROM question_solution_evidence_versions WHERE evidence_version_id=?", (version_id,)).fetchone()
        source_hashes = {profile["current_source_content_hash"], profile["evidence_source_hash"]}
        if row is not None:
            return bool(int(row["question_id"]) == profile["question_id"] and row["source_content_hash"] in source_hashes)
        # Config analysis has a temporary question identity before bank adoption.
        # Follow the existing immutable adoption receipt and original checkpoint;
        # an equal number of parts or a matching stem summary is not sufficient.
        if session_id is None:
            return False
        source_rows = conn.execute("SELECT source_reference,source_content_hash FROM question_solution_evidence_versions WHERE question_id=? AND source_kind='combined_model'", (profile["question_id"],)).fetchall()
        for source_row in source_rows:
            match = re.fullmatch(r"deferred-linked:config:(\d+):([0-9a-f]{32}):([^:]+):[0-9a-f]{64}", str(source_row["source_reference"]))
            if not match or match[1] != str(session_id) or match[3] != rubric.get("question_id") or source_row["source_content_hash"] not in source_hashes:
                continue
            root = Path(data_root) if data_root is not None else Path(db_path).parent.parent
            artifact = root / "config" / "uploaded" / f"deferred_question_analysis_{match[2]}.json"
            try:
                payload = json.loads(artifact.read_text(encoding="utf-8"))
                if str(payload.get("session_id")) != str(session_id):
                    continue
                operation = f"config:{session_id}:{match[2]}"
                if payload.get("bundle", {}).get("operation_id") != operation:
                    continue
                items = [i for i in payload["bundle"]["items"] if i.get("source_question_ref") == match[3]]
                if len(items) != 1:
                    continue
                from question_bank.training_criteria.combined_analysis import (
                    DeferredCombinedAnalysisItem,
                    UnmappedFineTermResolver,
                )
                original = DeferredCombinedAnalysisItem.from_checkpoint_dict(items[0], resolver=UnmappedFineTermResolver())
                if original.operation_id != operation or original.solution_evidence.version_id != version_id:
                    continue
                def obligations(evidence):
                    parts = json.loads(json.dumps(evidence["parts"]))
                    for part in parts:
                        for point in part["evidence_points"]:
                            point.pop("fine_term_links", None)
                    return parts
                if obligations(original.solution_evidence.to_dict()) == obligations(profile["evidence"]):
                    return True
            except (OSError, ValueError, KeyError, TypeError):
                continue
        return False


def training_part_observations(profile: Mapping[str, Any], criteria: Mapping[str, Any],
                               final_points: Sequence[Mapping[str, Any]],
                               links: Mapping[str, Sequence[Any]]) -> list[dict[str, Any]] | None:
    """Read frozen, final step facts without changing the publication or its locks."""
    from question_bank.solution_evidence.knowledge_links import direct_links_for_part
    embedded = criteria.get("solution_evidence") or {}
    if not isinstance(embedded, Mapping):
        return None
    if not embedded.get("parts"):
        # Older saved criteria contain flat points. Use stored part metadata only
        # when it describes those same obligations, without comparing source hashes.
        saved = profile.get("evidence") or {}
        if not isinstance(saved, Mapping) or not saved.get("parts"):
            return None
        flat = {str(p.get("point_id")): p for p in criteria.get("points", [])}
        saved_points = {str(p.get("evidence_point_id")): p for part in saved["parts"]
                        for p in part.get("evidence_points", [])}
        if not flat or set(flat) != set(saved_points):
            return None
        for point_id, point in flat.items():
            if any(point.get(field) != saved_points[point_id].get(field)
                   for field in ("target", "observable_evidence")):
                return None
        embedded = saved
    embedded_points = [
        point
        for part in embedded["parts"]
        for point in part.get("evidence_points", [])
    ]
    point_ids = [str(point.get("evidence_point_id") or "") for point in embedded_points]
    if not all(point_ids):
        # Saved criteria may embed evidence points without stored identity;
        # their points were flattened in this same part order, so pair by
        # position.
        flat_ids = [str(p.get("point_id") or "") for p in criteria.get("points", [])]
        if len(flat_ids) != len(embedded_points):
            return None
        point_ids = flat_ids
    source_points = dict(zip(point_ids, embedded_points))
    if not source_points:
        return None
    states = {str(p.get("point_id")): p.get("state") for p in final_points}
    impacts = {str(p.get("point_id")): p.get("learning_impact") for p in final_points}
    if len(states) != len(final_points) or set(states) != set(source_points) or any(s not in {"met", "not_met"} for s in states.values()):
        return None
    estimates = {p["part_id"]: p for p in profile["parts"]}
    result = []
    position = 0
    for part in embedded["parts"]:
        observed = []
        for point in part["evidence_points"]:
            point_id = point_ids[position]
            position += 1
            # An unobserved dependent failure does not establish another deficit.
            if states[point_id] == "not_met" and any(states.get(dep) != "met" for dep in point.get("depends_on", [])):
                continue
            targets = direct_links_for_part({"evidence_points": [point]}, links)
            if targets:
                observed.append((point, point_id, targets))
        for point, point_id, targets in observed:
            for target in targets:
                name = next((str(raw.get("fine_term_name") or "") for raw in point.get("fine_term_links", [])
                             if target.stable_key in (raw.get("core_resolution") or {}).get("stable_keys", [])), "")
                result.append({"part_id": part["part_id"], "point_id": point_id,
                               "stable_key": target.stable_key, "display_name": name,
                               "achieved": int(states[point_id] == "met"),
                               "weight": target.weight / len(observed),
                               "difficulty": estimates.get(part["part_id"], {}).get("difficulty")})
                if states[point_id] == "not_met" and impacts.get(point_id) in {"local", "method", "unknown"}:
                    result[-1]["learning_impact"] = impacts[point_id]
    return result
