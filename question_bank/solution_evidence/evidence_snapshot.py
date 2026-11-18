"""Frozen per-session evidence snapshots (design E §7.2).

Once exam questions are linked to bank questions, the session freezes each
question's current usable evidence version, its knowledge links under that
version's graph release, and the part assessments into
``user_data/config/uploaded/evidence_snapshot-<session>.json``.  Later bank
version changes never touch the snapshot; projection and mastery read only
this file plus the rubric's ``evidence_point_ids``.
"""
from __future__ import annotations

import json
import os
import sqlite3
from collections.abc import Mapping
from datetime import datetime
from pathlib import Path
from typing import Any

from question_bank.atomic_files import write_json_atomic
from question_bank.solution_evidence.knowledge_links import load_point_links
from question_bank.solution_evidence.part_assessments import (
    load_profiles,
    reading,
)
from question_bank.stored_json import load_stored_json

SNAPSHOT_SCHEMA_VERSION = "evidence-snapshot-v1"


def snapshot_file_name(grading_session_id: str | int) -> str:
    return f"evidence_snapshot-{grading_session_id}.json"


def snapshot_path(
    upload_config_dir: Path,
    grading_session_id: str | int,
) -> Path:
    return Path(upload_config_dir) / snapshot_file_name(grading_session_id)


def load_snapshot(
    upload_config_dir: Path,
    grading_session_id: str | int,
) -> dict[str, Any] | None:
    path = snapshot_path(upload_config_dir, grading_session_id)
    if not path.is_file():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(payload, dict):
        return None
    if str(payload.get("schema_version")) != SNAPSHOT_SCHEMA_VERSION:
        return None
    if not isinstance(payload.get("questions"), dict):
        return None
    return _selected_editor_snapshot(payload, grading_session_id, path.parent)


def _selected_editor_snapshot(payload: dict[str, Any], session_id: str | int, directory: Path) -> dict[str, Any] | None:
    publications = payload.get("editor_publications")
    if not publications:
        return payload
    from path_manager import resolve_stored_file_path
    from contextlib import closing

    db_path = Path(payload["editor_grading_db_path"])
    if not db_path.is_absolute():
        db_path = (directory / db_path).resolve()
    elif directory.match("config/uploaded") and db_path.parent.name == "databases":
        # Legacy snapshots stored the previous installation's database path.
        db_path = (directory.parent.parent / "databases" / db_path.name).resolve()
    with closing(sqlite3.connect(db_path.as_uri() + "?mode=ro", uri=True)) as conn:
        row = conn.execute("SELECT rubric_path FROM grading_sessions WHERE id=?", (int(session_id),)).fetchone()
    if row is not None and row[0]:
        data_root = db_path.parent.parent if db_path.parent.name == "databases" else None
        rubric_path = resolve_stored_file_path(row[0], data_root=data_root)
        rubric = json.loads(rubric_path.read_text(encoding="utf-8"))
        versions = {str(q.get("question_id")): q.get("source_evidence_version_id")
                    for q in rubric.get("questions", [])}
        operations = {str(q.get("question_id")): q.get("evidence_edit_operation_id")
                      for q in rubric.get("questions", [])}
        # Config binding is the commit point. Staging both snapshots before
        # binding keeps the old exam readable even after an interrupted save.
        for publication in reversed(publications):
            if (all(versions.get(qid) == version for qid, version in publication["versions"].items())
                    and all(operations.get(qid) == operation
                            for qid, operation in publication.get("operations", {}).items())):
                return publication["snapshot"]
    if payload.get("editor_base_absent"):
        return None
    return {key: value for key, value in payload.items()
            if key not in {"editor_publications", "editor_grading_db_path"}}


def has_saved_exam_reference(upload_config_dir: Path, record_ids: tuple[str, ...]) -> bool:
    identifiers = tuple(value.encode("utf-8") for value in record_ids if value)
    if not identifiers:
        return False
    paths = list(Path(upload_config_dir).glob("evidence_snapshot-*.json"))
    paths.extend(Path(upload_config_dir).glob("deferred_question_analysis_*.json"))
    for path in paths:
        try:
            content = path.read_bytes()
        except OSError:
            return True
        if any(identifier in content for identifier in identifiers):
            return True
    return False


def build_session_snapshot(
    db_path: Path,
    *,
    source_to_bank: Mapping[str, int],
    source_versions: Mapping[str, str] | None = None,
    connection: sqlite3.Connection | None = None,
    data_root: Path | None = None,
) -> dict[str, Any]:
    """Freeze every confirmed-linked question's usable evidence + links.

    ``source_to_bank`` maps rubric ``question_id`` refs to bank question ids.
    Questions without a usable evidence version are recorded with
    ``usable: false`` so the rubric annotation and the projection can tell
    "no snapshot" apart from "snapshot frozen but unusable".
    """
    bank_ids = sorted({int(bid) for bid in source_to_bank.values()})
    requested = [
        [ref, int(bank_id), (source_versions or {}).get(ref) or None]
        for ref, bank_id in source_to_bank.items()
    ]
    with reading(Path(db_path), connection) as conn:
        version_rows = (
            conn.execute(
                """
                WITH requested AS (
                    SELECT json_extract(value, '$[0]') AS source_ref,
                           json_extract(value, '$[1]') AS question_id,
                           json_extract(value, '$[2]') AS version_id
                    FROM json_each(?)
                ), preferred AS (
                    SELECT r.source_ref, v.rowid AS chosen_rowid,
                           ROW_NUMBER() OVER (PARTITION BY r.source_ref ORDER BY
                               v.status='approved' DESC,v.created_at DESC,v.rowid DESC) AS position
                    FROM requested r JOIN question_solution_evidence_versions v
                      ON v.question_id = r.question_id
                    WHERE v.status IN ('proposed','approved')
                      AND (r.version_id IS NULL OR v.evidence_version_id = r.version_id)
                )
                SELECT p.source_ref, v.evidence_version_id, v.evidence_json,
                       v.graph_release_id
                FROM preferred p JOIN question_solution_evidence_versions v ON v.rowid=p.chosen_rowid
                WHERE p.position=1
                """,
                (json.dumps(requested),),
            ).fetchall()
            if bank_ids
            else []
        )
    versions = {
        str(row["source_ref"]): row for row in version_rows
    }
    grouped_links = load_point_links(
        Path(db_path),
        [str(row["evidence_version_id"]) for row in version_rows],
        None,
        connection=connection,
    )
    with reading(Path(db_path), connection) as conn:
        link_release_rows = (
            conn.execute(
                f"""
                SELECT evidence_version_id, graph_release_id,
                       MAX(created_at) AS latest
                FROM effective_evidence_point_knowledge_links
                WHERE evidence_version_id IN (
                    SELECT value FROM json_each(?))
                GROUP BY evidence_version_id, graph_release_id
                """,
                (json.dumps([str(row["evidence_version_id"]) for row in version_rows]),),
            ).fetchall()
            if version_rows
            else []
        )
        active_release_row = conn.execute(
            """
            SELECT release_id FROM knowledge_graph_releases
            WHERE status = 'active'
            ORDER BY activated_at DESC, created_at DESC
            LIMIT 1
            """
        ).fetchone()
    link_release: dict[str, tuple[str, str]] = {}
    for row in link_release_rows:
        key = str(row["evidence_version_id"])
        candidate = (str(row["latest"]), str(row["graph_release_id"]))
        if key not in link_release or candidate > link_release[key]:
            link_release[key] = candidate
    active_release_id = (
        str(active_release_row["release_id"])
        if active_release_row is not None
        else ""
    )
    profiles = load_profiles(
        Path(db_path),
        bank_ids,
        connection=connection,
        verify_source=False,
        data_root=data_root,
    )
    release_id = ""
    questions: dict[str, Any] = {}
    for source_ref, bank_id in sorted(
        source_to_bank.items(), key=lambda item: int(item[1])
    ):
        version = versions.get(str(source_ref))
        if version is None:
            questions[str(source_ref)] = {
                "bank_question_id": int(bank_id),
                "usable": False,
            }
            continue
        version_id = str(version["evidence_version_id"])
        # Record the release actually selected by the shared link reader.
        entry_release = (
            next((link.graph_release_id for point_links in grouped_links.get(version_id, {}).values()
                  for link in point_links), "")
            or link_release.get(version_id, ("", ""))[1]
            or active_release_id
        )
        if entry_release:
            release_id = release_id or entry_release
        links: dict[str, list[dict[str, Any]]] = {}
        for point_id, point_links in grouped_links.get(
            version_id, {}
        ).items():
            links[point_id] = [
                {
                    "role": link.role,
                    "term_id": link.term_id,
                    "stable_key": link.stable_key,
                    "resolution_status": link.resolution_status,
                    "weight": link.weight,
                    "source_kind": link.source_kind,
                }
                for link in point_links
            ]
        profile = profiles.get(int(bank_id))
        profile_parts = (
            profile.get("parts")
            if profile is not None
            and str(profile.get("evidence_version_id") or "") == version_id
            else []
        )
        questions[str(source_ref)] = {
            "bank_question_id": int(bank_id),
            "usable": True,
            "source_evidence_version_id": version_id,
            "graph_release_id": entry_release,
            "evidence": load_stored_json(version["evidence_json"]),
            "links": links,
            "parts": [
                {
                    key: part.get(key)
                    for key in (
                        "part_id",
                        "difficulty",
                        "source",
                        "rationale",
                    )
                }
                for part in profile_parts or []
                if isinstance(part, Mapping)
            ],
        }
    return {
        "schema_version": SNAPSHOT_SCHEMA_VERSION,
        "created_at": datetime.now().isoformat(timespec="seconds"),
        "graph_release_id": release_id,
        "questions": questions,
    }


def write_snapshot(
    upload_config_dir: Path,
    grading_session_id: str | int,
    snapshot: Mapping[str, Any],
) -> Path:
    path = snapshot_path(upload_config_dir, grading_session_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    from backend.files.storage_ledger import track_storage_files
    with track_storage_files(path):
        path.write_text(
            json.dumps(snapshot, ensure_ascii=False, indent=2, allow_nan=False),
            encoding="utf-8",
        )
    return path


def stage_snapshot_publication(
    upload_config_dir: Path,
    session_id: int,
    grading_db_path: Path,
    *,
    previous: Mapping[str, Any] | None,
    candidate: Mapping[str, Any],
    versions: Mapping[str, str],
    operations: Mapping[str, str],
) -> None:
    """Select the new evidence only after its rubric becomes the bound rubric."""
    envelope = dict(previous) if previous is not None else {
        "schema_version": SNAPSHOT_SCHEMA_VERSION, "questions": {}, "editor_base_absent": True,
    }
    envelope["editor_grading_db_path"] = os.path.relpath(
        grading_db_path.resolve(), upload_config_dir.resolve(),
    )
    envelope["editor_publications"] = [{
        "versions": dict(versions), "operations": dict(operations), "snapshot": candidate,
    }]
    write_json_atomic(snapshot_path(upload_config_dir, session_id), envelope)


def freeze_session_evidence_snapshot(
    db_path: Path,
    *,
    grading_session_id: str | int,
    upload_config_dir: Path,
    connection: sqlite3.Connection | None = None,
    data_root: Path | None = None,
    rubric_path: Path | None = None,
    answer_key: Mapping[str, Any] | None = None,
) -> Path | None:
    """Freeze once from confirmed links; preserve an existing session snapshot.

    Call after link confirmation AND after any evidence writes the session
    depends on. A later tag retry never changes an existing snapshot.
    When ``rubric_path`` is given, the published rubric file is
    annotated in place: matched steps gain ``evidence_point_ids`` and each
    linked question records ``evidence_snapshot_ref`` /
    ``source_evidence_version_id`` / ``graph_release_id`` (§7.1/§7.2).

    Returns the written path, or ``None`` when the session has no
    confirmed links.
    """
    existing = load_snapshot(upload_config_dir, grading_session_id)
    if existing is not None:
        if rubric_path is not None:
            annotate_rubric_with_snapshot(
                Path(rubric_path),
                existing,
                grading_session_id,
                answer_key=answer_key,
            )
        return snapshot_path(upload_config_dir, grading_session_id)
    with reading(Path(db_path), connection) as conn:
        rows = conn.execute(
            """
            SELECT source_question_id, bank_question_id
            FROM grading_question_links
            WHERE grading_session_id = ? AND status = 'confirmed'
            """,
            (str(grading_session_id),),
        ).fetchall()
    source_to_bank = {
        str(row["source_question_id"]): int(row["bank_question_id"])
        for row in rows
    }
    if not source_to_bank:
        return None
    snapshot = build_session_snapshot(
        Path(db_path),
        source_to_bank=source_to_bank,
        connection=connection,
        data_root=data_root,
    )
    written = write_snapshot(
        Path(upload_config_dir),
        grading_session_id,
        snapshot,
    )
    if rubric_path is not None:
        annotate_rubric_with_snapshot(
            Path(rubric_path),
            snapshot,
            grading_session_id,
            answer_key=answer_key,
        )
    return written


def annotate_rubric_with_snapshot(
    rubric_path: Path,
    snapshot: Mapping[str, Any],
    grading_session_id: str | int,
    *,
    answer_key: Mapping[str, Any] | None = None,
) -> bool:
    """Stamp ``evidence_point_ids`` and question-level snapshot refs.

    Step-to-point matching reuses ``match_rubric_parts`` (exact obligation
    matching, never count/position). Steps that cannot be matched are left
    untouched so the projection reports them as missing coverage instead of
    guessing by position. Returns whether the file changed.
    """
    try:
        rubric = json.loads(Path(rubric_path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    if not isinstance(rubric, dict):
        return False
    changed = annotate_rubric_payload(
        rubric,
        snapshot,
        grading_session_id,
        answer_key=answer_key,
    )
    if changed:
        from backend.files.storage_ledger import track_storage_files
        target = Path(rubric_path)
        with track_storage_files(target):
            target.write_text(
                json.dumps(rubric, ensure_ascii=False, indent=2, allow_nan=False),
                encoding="utf-8",
            )
    return changed


def annotate_rubric_payload(
    rubric: dict[str, Any],
    snapshot: Mapping[str, Any],
    grading_session_id: str | int,
    *,
    answer_key: Mapping[str, Any] | None = None,
) -> bool:
    """In-memory variant of :func:`annotate_rubric_with_snapshot`."""
    from question_bank.solution_evidence.part_assessments import (
        match_rubric_parts,
    )

    questions_map = snapshot.get("questions")
    if not isinstance(questions_map, Mapping):
        return False
    questions = rubric.get("questions")
    if not isinstance(questions, list):
        return False
    snapshot_ref = snapshot_file_name(grading_session_id)
    answers = {
        str(answer.get("question_id")): answer
        for answer in (answer_key or {}).get("questions", ())
        if isinstance(answer, Mapping)
    }
    changed = False
    for question_index, question in enumerate(questions, start=1):
        if not isinstance(question, dict):
            continue
        source_ref = _rubric_question_ref(question, question_index)
        snap_question = questions_map.get(source_ref)
        if not isinstance(snap_question, Mapping) or not snap_question.get("usable"):
            continue
        evidence = snap_question.get("evidence")
        if isinstance(evidence, Mapping):
            matched = match_rubric_parts(question, evidence)
            rubric_parts = question.get("parts")
            part_list = (
                [part for part in rubric_parts if isinstance(part, dict)]
                if isinstance(rubric_parts, list) and rubric_parts
                else [question]
            )
            # Compatibility for generated objective rubrics whose old composer
            # dropped point ids before replacing the target with a generic goal.
            # Require the frozen version, exact answer and a single whole-question
            # obligation; never infer a multi-part/step mapping by position.
            objective_part = None
            source_parts = evidence.get("parts") or []
            answer = answers.get(source_ref, {})
            if (len(part_list) == len(source_parts) == 1
                    and question.get("source_evidence_version_id") == snap_question.get("source_evidence_version_id")
                    and question.get("question_type") in {"choice", "fill_blank"}):
                source_part = source_parts[0]
                part = part_list[0]
                points = source_part.get("evidence_points") or []
                steps = part.get("steps") or []
                canonical = str(source_part.get("canonical_answer") or "").strip()
                goal = "选择正确的选项" if question.get("question_type") == "choice" else "填写正确或等价的答案"
                if (source_part.get("response_mode") == part.get("response_mode") == "exact_objective"
                        and len(points) == len(steps) == 1 and canonical
                        and str(answer.get("canonical_answer") or "").strip() == canonical
                        and steps[0].get("core_goal") == goal
                        and canonical in (steps[0].get("required_elements") or [])):
                    objective_part = source_part
            for part in part_list:
                part_key = str(part.get("part_id") or source_ref)
                linked_part_id = resolve_evidence_part_id(part, snap_question, source_ref)
                evidence_part = next((p for p in evidence.get("parts", ())
                                      if p.get("part_id") == linked_part_id), None)
                if evidence_part is None:
                    evidence_part = matched.get(part_key) or objective_part
                if not isinstance(evidence_part, Mapping):
                    continue
                evidence_part_id = str(evidence_part.get("part_id") or "")
                if evidence_part_id and part.get("evidence_part_id") != evidence_part_id:
                    part["evidence_part_id"] = evidence_part_id
                    changed = True
                points_by_goal = {
                    str(point.get("target")): point
                    for point in evidence_part.get("evidence_points") or ()
                    if isinstance(point, Mapping)
                }
                for step in part.get("steps") or ():
                    if not isinstance(step, dict):
                        continue
                    if step.get("evidence_point_ids"):
                        continue
                    point = points_by_goal.get(str(step.get("core_goal")))
                    if point is None and evidence_part is objective_part:
                        point = objective_part["evidence_points"][0]
                    if point is None:
                        continue
                    point_id = str(point.get("evidence_point_id") or "")
                    if point_id and step.get("evidence_point_ids") != [point_id]:
                        step["evidence_point_ids"] = [point_id]
                        changed = True
        desired = {
            "evidence_snapshot_ref": snapshot_ref,
            "source_evidence_version_id": snap_question.get(
                "source_evidence_version_id"
            ),
            "graph_release_id": snap_question.get("graph_release_id") or "",
        }
        for key, value in desired.items():
            if question.get(key) != value:
                question[key] = value
                changed = True
    return changed


def resolve_evidence_part_id(part: Mapping[str, Any], snapshot_question: Mapping[str, Any], source_ref: str = "") -> str:
    """Resolve a renamed rubric part by its frozen point ids, never position."""
    parts = (snapshot_question.get("evidence") or {}).get("parts", ())
    explicit = str(part.get("evidence_part_id") or "")
    if explicit:
        return explicit
    ids = {str(pid) for step in part.get("steps", ()) for pid in step.get("evidence_point_ids", ())}
    ids.update(str(pid) for pid in part.get("uncovered_evidence_point_ids", ()))
    matches = [str(p["part_id"]) for p in parts
               if ids and ids.issubset({str(point.get("evidence_point_id")) for point in p.get("evidence_points", ())})]
    return matches[0] if len(matches) == 1 else str(part.get("part_id") or source_ref)


def validate_rubric_evidence_coverage(
    rubric: Mapping[str, Any],
    snapshot: Mapping[str, Any],
) -> list[str]:
    """§7.1 coverage check for snapshot-linked rubric questions.

    Every frozen evidence point must be covered by exactly one step. For
    ``allow_alternative_methods`` parts, uncovered points are allowed only
    when listed in the part-level ``uncovered_evidence_point_ids``.
    Returns a list of human-readable violations (empty when clean).
    """
    questions_map = snapshot.get("questions")
    if not isinstance(questions_map, Mapping):
        return []
    questions = rubric.get("questions")
    if not isinstance(questions, list):
        return []
    violations: list[str] = []
    for question_index, question in enumerate(questions, start=1):
        if not isinstance(question, Mapping):
            continue
        source_ref = _rubric_question_ref(question, question_index)
        snap_question = questions_map.get(source_ref)
        if not isinstance(snap_question, Mapping) or not snap_question.get("usable"):
            continue
        evidence = snap_question.get("evidence")
        if not isinstance(evidence, Mapping):
            continue
        expected_by_part: dict[str, set[str]] = {}
        for evidence_part in evidence.get("parts") or ():
            if not isinstance(evidence_part, Mapping):
                continue
            part_id = str(evidence_part.get("part_id") or source_ref)
            expected_by_part[part_id] = {
                str(point.get("evidence_point_id") or "")
                for point in evidence_part.get("evidence_points") or ()
                if isinstance(point, Mapping)
                and str(point.get("evidence_point_id") or "")
            }
        rubric_parts = question.get("parts")
        part_list = (
            [part for part in rubric_parts if isinstance(part, Mapping)]
            if isinstance(rubric_parts, list) and rubric_parts
            else [question]
        )
        seen_globally: dict[str, str] = {}
        covered_parts: set[str] = set()
        for part in part_list:
            part_id = resolve_evidence_part_id(part, snap_question, source_ref)
            covered_parts.add(part_id)
            uncovered = {
                str(pid)
                for pid in part.get("uncovered_evidence_point_ids") or ()
            }
            seen_in_part: set[str] = set()
            for step in part.get("steps") or ():
                if not isinstance(step, Mapping):
                    continue
                for raw in step.get("evidence_point_ids") or ():
                    point_id = str(raw)
                    if not point_id:
                        continue
                    if point_id in seen_in_part:
                        violations.append(
                            f"{source_ref}/{part_id}: evidence point "
                            f"{point_id} covered by more than one step"
                        )
                    if point_id in uncovered:
                        violations.append(
                            f"{source_ref}/{part_id}: evidence point "
                            f"{point_id} is both covered and uncovered"
                        )
                    owner = seen_globally.setdefault(point_id, part_id)
                    if owner != part_id:
                        violations.append(
                            f"{source_ref}: evidence point {point_id} "
                            f"appears in both {owner} and {part_id}"
                        )
                    seen_in_part.add(point_id)
            expected = expected_by_part.get(part_id)
            if expected is None:
                violations.append(f"{source_ref}/{part_id}: no matching frozen evidence part")
                continue
            unknown = (seen_in_part | uncovered) - expected
            if unknown:
                violations.append(f"{source_ref}/{part_id}: unknown evidence points {sorted(unknown)}")
            if uncovered and not part.get("allow_alternative_methods"):
                violations.append(f"{source_ref}/{part_id}: uncovered points require alternative methods")
            missing = expected - seen_in_part - uncovered
            if not part.get("allow_alternative_methods") and missing:
                violations.append(
                    f"{source_ref}/{part_id}: uncovered evidence points "
                    f"{sorted(missing)}"
                )
            if part.get("allow_alternative_methods") and (
                expected - seen_in_part - uncovered
            ):
                violations.append(
                    f"{source_ref}/{part_id}: alternative-method part must "
                    f"list uncovered points explicitly; missing "
                    f"{sorted(expected - seen_in_part - uncovered)}"
                )
        missing_parts = set(expected_by_part) - covered_parts
        for part_id in sorted(missing_parts):
            if expected_by_part.get(part_id):
                violations.append(
                    f"{source_ref}: evidence part {part_id} has no rubric part"
                )
    return violations


def _rubric_question_ref(
    question: Mapping[str, Any],
    index: int = 0,
) -> str:
    return str(
        question.get("question_id")
        or question.get("id")
        or question.get("number")
        or (f"Q{index}" if index else "")
    ).strip()


def resolved_direct_keys(
    snapshot_question: Mapping[str, Any],
    evidence_point_ids: list[str],
) -> tuple[str, ...]:
    """Direct stable keys for the frozen covered points of one item."""
    links = snapshot_question.get("links")
    if not isinstance(links, Mapping):
        return ()
    result: list[str] = []
    for point_id in evidence_point_ids:
        for link in links.get(str(point_id), ()) or ():
            if not isinstance(link, Mapping):
                continue
            if (
                str(link.get("role")) != "direct"
                or str(link.get("resolution_status")) != "resolved"
            ):
                continue
            key = str(link.get("stable_key") or link.get("term_id") or "")
            if key and key not in result:
                result.append(key)
    return tuple(result)


def question_point_ids(
    snapshot_question: Mapping[str, Any],
) -> tuple[str, ...]:
    """All evidence point ids of the frozen version, in document order."""
    evidence = snapshot_question.get("evidence")
    if not isinstance(evidence, Mapping):
        return ()
    ids: list[str] = []
    for part in evidence.get("parts") or ():
        if not isinstance(part, Mapping):
            continue
        for point in part.get("evidence_points") or ():
            if not isinstance(point, Mapping):
                continue
            point_id = str(point.get("evidence_point_id") or "")
            if point_id:
                ids.append(point_id)
    return tuple(ids)


def part_point_ids(
    snapshot_question: Mapping[str, Any],
    part_id: str,
) -> tuple[str, ...]:
    """Evidence point ids of one frozen part."""
    evidence = snapshot_question.get("evidence")
    if not isinstance(evidence, Mapping):
        return ()
    for part in evidence.get("parts") or ():
        if not isinstance(part, Mapping):
            continue
        if str(part.get("part_id") or "") != str(part_id):
            continue
        return tuple(
            str(point.get("evidence_point_id") or "")
            for point in part.get("evidence_points") or ()
            if isinstance(point, Mapping)
            and str(point.get("evidence_point_id") or "")
        )
    return ()


__all__ = [
    "SNAPSHOT_SCHEMA_VERSION",
    "annotate_rubric_payload",
    "annotate_rubric_with_snapshot",
    "build_session_snapshot",
    "freeze_session_evidence_snapshot",
    "load_snapshot",
    "part_point_ids",
    "question_point_ids",
    "resolved_direct_keys",
    "snapshot_file_name",
    "snapshot_path",
    "validate_rubric_evidence_coverage",
    "write_snapshot",
]
