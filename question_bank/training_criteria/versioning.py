from __future__ import annotations

import hashlib
import json
from question_bank.stored_json import encode_stored_json, load_stored_json
import re
import sqlite3
from collections.abc import Iterable, Mapping, Sequence
from contextlib import nullcontext
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from question_bank.canonical_hash import (
    canonical_hash as _hash_payload,
    canonical_json as _canonical_json,
)
from question_bank.database.schema import connect
from question_bank.training_criteria.analysis import (
    QuestionAnalysisInput,
    TrainingCriteriaDraft,
    compatible_source_content_hashes,
    source_content_hash_matches,
)

CriterionVersionStatus = Literal[
    "proposed",
    "approved",
    "rejected",
    "superseded",
    "stale",
]
CriterionSourceKind = Literal[
    "combined_model",
    "confirmed_rubric_adapter",
    "teacher_manual",
    "backfill",
]
CriterionReviewAction = Literal["approve", "reject"]
_TOKEN = re.compile(r"^[0-9a-f]{32}$")
ADVISORY_QUALITY_CODES = frozenset({"missing_actual_image", "duplicate_obligation"})
class CriterionVersionNotFound(LookupError):
    pass


class CriterionRevisionConflict(RuntimeError):
    def __init__(self, current_revision: int) -> None:
        super().__init__("criterion head changed")
        self.current_revision = int(current_revision)


class CriterionRequestConflict(RuntimeError):
    pass


class CriterionTransitionError(RuntimeError):
    pass


class CriterionQualityError(ValueError):
    def __init__(self, quality_codes: Sequence[str]) -> None:
        super().__init__("criterion quality gate did not pass")
        self.quality_codes = tuple(quality_codes)


class ApprovedCriterionMissing(LookupError):
    def __init__(self, question_ids: Sequence[int]) -> None:
        super().__init__("approved criterion version is missing")
        self.question_ids = tuple(int(value) for value in question_ids)


@dataclass(frozen=True, slots=True)
class QualityGateResult:
    passed: bool
    codes: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class CriterionReviewCommand:
    question_id: int
    version_id: str
    expected_revision: int
    action: CriterionReviewAction
    actor_ref: str
    reason: str

    def __post_init__(self) -> None:
        if isinstance(self.question_id, bool) or int(self.question_id) <= 0:
            raise ValueError("question_id must be positive")
        version_id = str(self.version_id or "").strip().casefold()
        if len(version_id) != 64:
            raise ValueError("version_id is invalid")
        if isinstance(self.expected_revision, bool) or int(
            self.expected_revision
        ) < 0:
            raise ValueError("expected_revision must be nonnegative")
        action = str(self.action or "").strip().casefold()
        if action not in {"approve", "reject"}:
            raise ValueError("criterion review action is invalid")
        actor = _required_text(self.actor_ref, "actor_ref")
        reason = _required_text(self.reason, "reason")
        object.__setattr__(self, "question_id", int(self.question_id))
        object.__setattr__(self, "version_id", version_id)
        object.__setattr__(self, "expected_revision", int(self.expected_revision))
        object.__setattr__(self, "action", action)
        object.__setattr__(self, "actor_ref", actor)
        object.__setattr__(self, "reason", reason)


def blocking_quality_codes(codes: Sequence[str]) -> tuple[str, ...]:
    return tuple(
        code
        for code in dict.fromkeys(codes)
        if code not in ADVISORY_QUALITY_CODES
    )


def evaluate_criterion_quality(
    question: QuestionAnalysisInput,
    draft: TrainingCriteriaDraft,
    *, verify_source: bool = True,
) -> QualityGateResult:
    codes: list[str] = []
    if draft.question_id != question.question_id:
        codes.append("question_mismatch")
    if verify_source and draft.source_content_hash != question.criterion_source_content_hash:
        codes.append("source_stale")
    if not draft.points:
        codes.append("no_points")
    point_ids = [point.point_id for point in draft.points]
    if len(point_ids) != len(set(point_ids)):
        codes.append("duplicate_point_id")
    signatures = [
        _compact(f"{point.target}|{point.observable_evidence}")
        for point in draft.points
    ]
    if len(signatures) != len(set(signatures)):
        codes.append("duplicate_obligation")
    if any(
        not point.target.strip() or not point.observable_evidence.strip()
        for point in draft.points
    ):
        codes.append("unobservable_point")
    known_ids = {point.point_id for point in draft.points}
    if any(
        item not in known_ids
        for point in draft.points
        for item in point.depends_on
    ):
        codes.append("unknown_dependency")
    if question.tagging_context.has_images and not question.has_required_images:
        codes.append("missing_actual_image")

    group = question.question_type_group
    response_shape = question.objective_response_shape
    if group in {"single_choice", "fill_blank"} and not str(
        question.tagging_context.answer_text or ""
    ).strip():
        # The current judgment points own the analyzed answer. The imported
        # paper's legacy answer_text may be empty even after successful analysis.
        embedded = json.loads(draft.embedded_evidence_json) if draft.embedded_evidence_json else {}
        parts = embedded.get("parts") or []
        if not parts or not all(
            str(part.get("canonical_answer") or part.get("full_answer") or "").strip()
            for part in parts
        ):
            codes.append("objective_answer_missing")
    if response_shape in {"single_choice", "single_blank"} and len(
        draft.points
    ) != 1:
        codes.append("objective_point_count")
    if response_shape == "multiple_blank":
        blank_count = _blank_count(question.tagging_context.question_text)
        if blank_count > 1 and len(draft.points) < blank_count:
            codes.append("multiple_blanks_collapsed")
    unique_codes = tuple(dict.fromkeys(codes))
    return QualityGateResult(
        passed=not blocking_quality_codes(unique_codes),
        codes=unique_codes,
    )


def usable_training_criterion(
    workspace: Mapping[str, Any], *, verify_source: bool = True,
) -> dict[str, Any] | None:
    """Select an eligible criterion using the saved or freshly verified source.

    A still-matching approved version stays authoritative. If none exists, a
    quality-passed current draft is admitted without a separate teacher click.
    """

    if workspace.get("read_failure"):
        return None
    source_hash = str(workspace.get("current_source_hash") or "")
    accepted = {source_hash, *workspace.get("compatible_source_hashes", ())}
    if not verify_source:
        accepted.update(workspace.get("saved_source_hashes", ()))

    def _matches(version: object) -> Mapping[str, Any] | None:
        if not isinstance(version, Mapping):
            return None
        if str(version.get("source_content_hash") or "") not in accepted:
            return None
        return version

    approved = _matches(workspace.get("approved_version"))
    if approved is not None and str(approved.get("status") or "") == "approved":
        return dict(approved)
    current = _matches(workspace.get("current_version"))
    if workspace.get("part_evidence_changed"):
        return None
    if (
        current is not None
        and str(current.get("status") or "") in {"proposed", "approved"}
        and str(current.get("quality_status") or "") == "passed"
    ):
        return dict(current)
    return None


def criterion_for_paper(workspace, expected_version, source_hash):
    """Resolve the version a recommended question will actually adopt."""
    compatible = {str(source_hash or ""), *map(str, workspace.get("compatible_source_hashes", ()))}
    recorded = next((v for v in workspace.get("versions", ()) if isinstance(v, dict)
                     and str(v.get("version_id")) == str(expected_version)
                     and v.get("status") in {"approved", "proposed"} and v.get("quality_status") == "passed"
                     and str(v.get("source_content_hash") or "") in compatible), None)
    version = recorded or usable_training_criterion(workspace)
    return version if version and str(version["source_content_hash"]) in compatible else None


def _with_availability(workspace: dict[str, Any], usable: Mapping[str, Any] | None) -> dict[str, Any]:
    current = workspace.get("current_version")
    state = "missing"
    if usable is not None:
        state = "available"
    elif isinstance(current, Mapping):
        state = str(current["status"])
        accepted = {workspace["current_source_hash"], *workspace.get("compatible_source_hashes", ())}
        if state in {"proposed", "approved"} and current["source_content_hash"] not in accepted:
            state = "stale"
    return dict(workspace, available=usable is not None, state=state)


def _criterion_has_history_reference(connection, identifier: str, data_root: Path) -> bool:
    tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    for table in ("personalized_paper_items", "training_question_results",
                  "training_point_results", "training_evidence_records", "training_task_items"):
        if table not in tables:
            continue
        columns = {row[1] for row in connection.execute(f'PRAGMA table_info("{table}")')}
        if "criterion_version_id" in columns and connection.execute(
                f'SELECT 1 FROM "{table}" WHERE criterion_version_id=? LIMIT 1', (identifier,),
        ).fetchone() is not None:
            return True
    if "training_criterion_backfill_items" in tables and connection.execute(
            "SELECT 1 FROM training_criterion_backfill_items WHERE version_id=? LIMIT 1", (identifier,),
    ).fetchone() is not None:
        return True
    if "training_evidence_outbox" in tables and connection.execute(
            "SELECT 1 FROM training_evidence_outbox WHERE json_extract(payload_json,'$.criterion_version_id')=? LIMIT 1",
            (identifier,),
    ).fetchone() is not None:
        return True
    if connection.execute("SELECT 1 FROM training_criterion_versions WHERE parent_version_id=? LIMIT 1",
                          (identifier,)).fetchone() is not None:
        return True
    metadata_tables = {"training_criterion_heads", "training_criterion_events", "training_criterion_backfill_items"}
    for table in tables - metadata_tables:
        quoted = '"' + str(table).replace('"', '""') + '"'
        for reference in connection.execute(f"PRAGMA foreign_key_list({quoted})").fetchall():
            if reference[2] != "training_criterion_versions":
                continue
            column = '"' + str(reference[3]).replace('"', '""') + '"'
            if connection.execute(f"SELECT 1 FROM {quoted} WHERE {column}=? LIMIT 1", (identifier,)).fetchone():
                return True
    from question_bank.solution_evidence.evidence_snapshot import has_saved_exam_reference
    return has_saved_exam_reference(Path(data_root) / "config" / "uploaded", (identifier,))


def _criterion_covered_by_current_evidence(
    criterion: Mapping[str, Any] | None,
    profile: Mapping[str, Any] | None,
) -> bool:
    """A stale criterion whose embedded evidence is the saved current evidence.

    Such a row is a leftover parallel projection: the current solution
    evidence already derives the same criteria, so no new model call is
    needed to repair the stale mark.
    """
    if (not isinstance(criterion, Mapping) or criterion.get("status") not in {"proposed", "approved", "stale"}
            or not profile or not profile.get("available")):
        return False
    embedded = criterion.get("criteria", {}).get("solution_evidence", {})
    embedded_id = str(embedded.get("version_id") or "") if isinstance(embedded, Mapping) else ""
    current_id = str((profile.get("evidence") or {}).get("version_id") or "")
    return bool(embedded_id) and embedded_id == current_id


def saved_criteria_states(
    connection: sqlite3.Connection,
    question_ids: Iterable[int],
    profiles: Mapping[int, Mapping[str, Any]],
    *, include_history: bool = True,
) -> dict[int, dict[str, Any]]:
    """Classify criterion readiness from saved rows only.

    Ordinary reads never reload or re-hash question content: a saved usable
    criterion stays ready until a write boundary marks it stale, and a
    question whose evidence profile can derive criteria counts as ready when
    it has no saved criterion rows at all.
    """
    ids = list(dict.fromkeys(int(value) for value in question_ids))
    result: dict[int, dict[str, Any]] = {}
    for start in range(0, len(ids), 200):
        batch = ids[start:start + 200]
        if not batch:
            continue
        placeholders = ", ".join("?" for _ in batch)
        heads = {
            int(row["question_id"]): row
            for row in connection.execute(
                f"SELECT * FROM training_criterion_heads WHERE question_id IN ({placeholders})",
                batch,
            ).fetchall()
        }
        versions: dict[int, list[Any]] = {}
        # Readiness depends on the current/approved heads, not old bodies.
        # Keep existence separately: orphan history must not look like a new
        # question with no saved criteria at all.
        saved_ids = set()
        version_filter = ""
        if not include_history:
            saved_ids = {int(row[0]) for row in connection.execute(
                f"SELECT DISTINCT question_id FROM training_criterion_versions "
                f"WHERE question_id IN ({placeholders})", batch)}
            version_filter = f""" AND version_id IN (
                SELECT current_version_id FROM training_criterion_heads WHERE question_id IN ({placeholders})
                UNION SELECT approved_version_id FROM training_criterion_heads WHERE question_id IN ({placeholders}))"""
        for row in connection.execute(
            f"""
            SELECT * FROM training_criterion_versions
            WHERE question_id IN ({placeholders}) {version_filter}
            ORDER BY question_id, version_number DESC
            """,
            batch if include_history else [*batch, *batch, *batch],
        ).fetchall():
            versions.setdefault(int(row["question_id"]), []).append(row)
        for question_id in batch:
            head = heads.get(question_id)
            rows = versions.get(question_id, [])
            workspace = TrainingCriterionModule._workspace_view(question_id, head, rows)
            usable = usable_training_criterion(workspace, verify_source=False)
            profile = profiles.get(question_id)
            criteria_ready = usable is not None or _criterion_covered_by_current_evidence(
                workspace.get("current_version"), profile,
            ) or (
                head is None and not rows and question_id not in saved_ids
                and bool(profile and profile.get("available")))
            result[question_id] = {
                "criteria_ready": criteria_ready,
                "criteria_needs_review": not criteria_ready and bool(
                    profile
                    or workspace.get("current_version")
                    or workspace.get("approved_version")
                    or workspace.get("read_failure")
                ),
                "workspace": workspace,
            }
    return result


def saved_analysis_states(
    connection: sqlite3.Connection,
    question_ids: Iterable[int],
    profiles: Mapping[int, Mapping[str, Any]],
    *, include_history: bool = True,
) -> dict[int, dict[str, Any]]:
    """Saved evidence + criterion readiness shared by previews and repair jobs."""
    states = saved_criteria_states(connection, question_ids, profiles,
                                  include_history=include_history)
    return {
        question_id: {
            "evidence_ready": bool(
                (profile := profiles.get(question_id)) and profile.get("available")
            ),
            "criteria_ready": state["criteria_ready"],
            "criteria_needs_review": state["criteria_needs_review"],
            "workspace": state["workspace"],
        }
        for question_id, state in states.items()
    }


class TrainingCriterionModule:
    """Keep a current draft and protected teacher decisions or historical facts."""

    def __init__(self, db_path: Path, *, data_root: Path | None = None) -> None:
        self.db_path = Path(db_path)
        self.data_root = Path(data_root) if data_root is not None else self.db_path.parent.parent

    def read(self, question: QuestionAnalysisInput) -> dict[str, Any]:
        """Read the saved workspace without checking source files."""
        return self.read_many((question,))[question.question_id]

    def read_many(
        self, questions: Sequence[QuestionAnalysisInput],
        *, connection=None, profiles: Mapping[int, Mapping[str, Any]] | None = None,
        verify_source: bool = False,
        include_history: bool = True,
    ) -> dict[int, dict[str, Any]]:
        """Read saved workspaces; current-source checks are explicit for adoption."""
        by_id = {question.question_id: question for question in questions}
        ids = list(by_id)
        result: dict[int, dict[str, Any]] = {}
        from question_bank.solution_evidence.part_assessments import reading
        with reading(self.db_path, connection=connection) as connection:
            from question_bank.solution_evidence.part_assessments import load_profiles
            if profiles is None or verify_source:
                profiles = load_profiles(self.db_path, ids, connection=connection,
                                         data_root=self.data_root, question_inputs=by_id, verify_source=verify_source)
            for start in range(0, len(ids), 200):
                batch = ids[start:start + 200]
                placeholders = ", ".join("?" for _ in batch)
                heads = {
                    int(row["question_id"]): row
                    for row in connection.execute(
                        f"SELECT * FROM training_criterion_heads WHERE question_id IN ({placeholders})",
                        batch,
                    ).fetchall()
                }
                versions: dict[int, list[Any]] = {}
                version_filter = "" if include_history else """ AND version_id IN (
                    SELECT current_version_id FROM training_criterion_heads WHERE question_id IN ({marks})
                    UNION SELECT approved_version_id FROM training_criterion_heads WHERE question_id IN ({marks}))""".format(marks=placeholders)
                for row in connection.execute(
                    f"""
                    SELECT * FROM training_criterion_versions
                    WHERE question_id IN ({placeholders}) {version_filter}
                    ORDER BY question_id, version_number DESC
                    """, batch if include_history else [*batch, *batch, *batch],
                ).fetchall():
                    versions.setdefault(int(row["question_id"]), []).append(row)
                for question_id in batch:
                    workspace = self._workspace_view(
                        question_id, heads.get(question_id), versions.get(question_id, []),
                    )
                    result[question_id] = self._with_current_source(
                        workspace, by_id[question_id], profile=profiles.get(question_id), verify_source=verify_source,
                    )
        return result

    def _with_current_source(
        self, workspace: dict[str, Any], question: QuestionAnalysisInput, *,
        profile: Mapping[str, Any] | None = None,
        verify_source: bool = False,
    ) -> dict[str, Any]:
        adjusted = dict(workspace)
        source_hash = ""
        if verify_source:
            source_hash = str(question.criterion_source_content_hash or "")
            adjusted.update(current_source_hash=source_hash,
                compatible_source_hashes=list(compatible_source_content_hashes(question, kind="training_criteria")))
        if adjusted.get("read_failure"):
            return dict(adjusted, available=False, state="missing")
        alias = str(profile.get("source_type_alias") or "") if profile and profile.get("available") else ""
        if alias and verify_source:
            from dataclasses import replace
            compatible_question = replace(question, tagging_context=replace(question.tagging_context, question_type=alias))
            adjusted["compatible_source_hashes"].extend(compatible_source_content_hashes(
                compatible_question, kind="training_criteria"))
        usable = usable_training_criterion(adjusted, verify_source=verify_source)
        current = adjusted.get("current_version")
        teacher_owned = usable is not None and usable.get("status") == "approved"
        if verify_source and isinstance(current, Mapping) and current.get("source_kind") in {"teacher_manual", "confirmed_rubric_adapter"}:
            teacher_owned = teacher_owned or str(current.get("source_content_hash") or "") in {
                source_hash, *adjusted["compatible_source_hashes"],
            }
        if (profile and profile.get("available") and not teacher_owned
                and (verify_source or usable is None or profile.get("evidence_status") == "approved")):
            rejected = False
            if isinstance(current, Mapping) and current.get("status") == "rejected":
                rejected_evidence = current.get("criteria", {}).get("solution_evidence", {})
                rejected = (current.get("version_id") == profile.get("evidence_version_id")
                    or not rejected_evidence.get("version_id")
                    or rejected_evidence["version_id"] == profile["evidence"].get("version_id"))
            if not rejected:
                try:
                    derived = _version_from_profile(question, profile, verify_source=verify_source)
                except (KeyError, TypeError, ValueError):
                    derived = None
                if derived is not None:
                    adjusted["current_version"] = derived
                    adjusted["versions"] = [derived, *(
                        version for version in adjusted.get("versions", [])
                        if version["version_id"] != derived["version_id"]
                    )]
                    if not verify_source:
                        adjusted["saved_source_hashes"] = [derived["source_content_hash"]]
                    usable = usable_training_criterion(adjusted, verify_source=verify_source)
        return _with_availability(adjusted, usable)

    def propose(
        self,
        *,
        question: QuestionAnalysisInput,
        draft: TrainingCriteriaDraft | Mapping[str, Any],
        source_kind: CriterionSourceKind,
        source_reference: str,
        actor_ref: str,
        reason: str,
        expected_revision: int | None = None,
        parent_version_id: str | None = None,
        external_connection=None,
    ) -> dict[str, Any]:
        normalized = _normalize_draft(question, draft)
        source = _source_kind(source_kind)
        reference = _required_text(
            source_reference,
            "source_reference",
        )
        actor = _required_text(actor_ref, "actor_ref")
        clean_reason = _required_text(reason, "reason")
        quality = evaluate_criterion_quality(question, normalized)
        if source in {"combined_model", "backfill"} and not quality.passed:
            raise CriterionQualityError(quality.codes)
        embedded_evidence = None
        if source in {"combined_model", "backfill"} and normalized.embedded_evidence_json and quality.passed:
            evidence = _evidence_from_payload(question, json.loads(normalized.embedded_evidence_json))
            from question_bank.training_criteria.analysis import training_criteria_from_solution_evidence
            projection = training_criteria_from_solution_evidence(evidence, question=question)
            if normalized.points == projection.points and normalized.auxiliary_rules == projection.auxiliary_rules:
                embedded_evidence = evidence
        criteria_payload = normalized.to_dict()
        criteria_json = _canonical_json(criteria_payload)
        criteria_evidence_version_id = (
            criteria_payload.get("solution_evidence") or {}
        ).get("version_id")
        criteria_hash = _sha256(criteria_json)
        owns_connection = external_connection is None
        with connect(self.db_path, data_root=self.data_root, external_connection=external_connection,
                     projection_write_kind="materials") as connection:
            if owns_connection:
                connection.execute("BEGIN IMMEDIATE")
            head = _head(connection, question.question_id)
            current_revision = int(head["revision"]) if head else 0
            if (
                expected_revision is not None
                and int(expected_revision) != current_revision
            ):
                raise CriterionRevisionConflict(current_revision)
            self.sync_source(question.question_id, question, connection=connection)
            existing = connection.execute(
                """
                SELECT version_id, source_content_hash, criteria_hash
                FROM training_criterion_versions
                WHERE question_id = ?
                  AND source_kind = ?
                  AND source_reference = ?
                """,
                (question.question_id, source, reference),
            ).fetchone()
            if existing is not None:
                if (
                    str(existing["source_content_hash"])
                    != normalized.source_content_hash
                    or str(existing["criteria_hash"]) != criteria_hash
                ):
                    raise CriterionRequestConflict(
                        "criterion source reference was reused"
                    )
                version_id = str(existing["version_id"])
                return self._workspace_after_commit(
                    connection,
                    question.question_id,
                    version_id,
                    commit=owns_connection,
                )

            head = _head(connection, question.question_id)
            current_id = (
                str(head["current_version_id"]) if head is not None else None
            )
            if embedded_evidence is not None:
                from question_bank.solution_evidence.repository import SolutionEvidenceRepository
                replacement_id = None
                if current_id and head["approved_version_id"] != current_id:
                    current = connection.execute("SELECT * FROM training_criterion_versions WHERE version_id=?", (current_id,)).fetchone()
                    if (current is not None and current["status"] == "proposed"
                            and not current["decision_by"]
                            and not _criterion_has_history_reference(connection, current_id, self.data_root)):
                        replacement_id = current_id
                SolutionEvidenceRepository(self.db_path, data_root=self.data_root).save(
                    embedded_evidence, source_kind=source, source_reference=reference,
                    created_by=actor, connection=connection, replacing_criterion_id=replacement_id,
                )
                if head is None:
                    if owns_connection:
                        connection.commit()
                    return self.read_many((question,), connection=connection)[question.question_id]
            parent_id = (
                str(parent_version_id or "").strip().casefold()
                or current_id
            )
            if parent_id is not None:
                parent = connection.execute(
                    """
                    SELECT question_id
                    FROM training_criterion_versions
                    WHERE version_id = ?
                    """,
                    (parent_id,),
                ).fetchone()
                if parent is None:
                    derived = self._current_projection(question, connection=connection)
                    if derived is not None and derived["version_id"] == parent_id:
                        _store_projection_for_decision(connection, derived)
                        parent = {"question_id": question.question_id}
                if (
                    parent is None
                    or int(parent["question_id"]) != question.question_id
                ):
                    raise CriterionVersionNotFound(parent_id)

            current = connection.execute(
                "SELECT * FROM training_criterion_versions WHERE version_id=?", (current_id,),
            ).fetchone() if current_id else None
            if (current is not None and current["status"] == "proposed"
                    and current["source_kind"] in {"combined_model", "backfill", "teacher_manual"}
                    and not current["decision_by"]
                    and (head is None or head["approved_version_id"] != current_id)
                    and not _criterion_has_history_reference(connection, current_id, self.data_root)):
                connection.execute(
                    """UPDATE training_criterion_versions
                       SET source_content_hash=?,schema_version=?,status='proposed',source_kind=?,
                           source_reference=?,criteria_json=?,criteria_hash=?,quality_status=?,
                           quality_codes_json=?,created_by=?,updated_at=datetime('now','localtime'),
                           criteria_evidence_version_id=?
                       WHERE version_id=?""",
                    (normalized.source_content_hash, normalized.schema_version, source, reference,
                     encode_stored_json(criteria_json), criteria_hash, "passed" if quality.passed else "failed",
                     _canonical_json(list(quality.codes)), actor, criteria_evidence_version_id, current_id),
                )
                next_revision = current_revision + 1
                connection.execute(
                    """UPDATE training_criterion_heads SET current_source_hash=?,revision=?,
                           updated_at=datetime('now','localtime') WHERE question_id=?""",
                    (normalized.source_content_hash, next_revision, question.question_id),
                )
                _event(connection, question_id=question.question_id, version_id=current_id,
                       event_type="edited" if source == "teacher_manual" else "proposed",
                       actor_ref=actor, reason=clean_reason, from_status=current["status"],
                       to_status="proposed", revision=next_revision)
                return self._workspace_after_commit(connection, question.question_id, current_id,
                                                     commit=owns_connection)

            version_number = int(
                connection.execute(
                    """
                    SELECT COALESCE(MAX(version_number), 0) + 1
                    FROM training_criterion_versions
                    WHERE question_id = ?
                    """,
                    (question.question_id,),
                ).fetchone()[0]
            )
            version_id = _hash_payload(
                {
                    "question_id": question.question_id,
                    "version_number": version_number,
                    "parent_version_id": parent_id,
                    "source_content_hash": normalized.source_content_hash,
                    "criteria_hash": criteria_hash,
                    "source_kind": source,
                    "source_reference": reference,
                }
            )
            next_revision = current_revision + 1
            if current_id is not None:
                current = connection.execute(
                    """
                    SELECT status
                    FROM training_criterion_versions
                    WHERE version_id = ?
                    """,
                    (current_id,),
                ).fetchone()
                if (current is not None and str(current["status"]) == "proposed"
                        and not _criterion_has_history_reference(connection, current_id, self.data_root)):
                    connection.execute(
                        """
                        UPDATE training_criterion_versions
                        SET status = 'superseded',
                            updated_at = datetime('now','localtime')
                        WHERE version_id = ? AND status = 'proposed'
                        """,
                        (current_id,),
                    )
                    _event(
                        connection,
                        question_id=question.question_id,
                        version_id=current_id,
                        event_type="superseded",
                        actor_ref=actor,
                        reason="replaced by a newer draft",
                        from_status="proposed",
                        to_status="superseded",
                        revision=next_revision,
                    )
            connection.execute(
                """
                INSERT INTO training_criterion_versions (
                    version_id,
                    question_id,
                    version_number,
                    parent_version_id,
                    source_content_hash,
                    schema_version,
                    status,
                    source_kind,
                    source_reference,
                    criteria_json,
                    criteria_hash,
                    quality_status,
                    quality_codes_json,
                    created_by,
                    criteria_evidence_version_id
                ) VALUES (?, ?, ?, ?, ?, ?, 'proposed', ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    version_id,
                    question.question_id,
                    version_number,
                    parent_id,
                    normalized.source_content_hash,
                    normalized.schema_version,
                    source,
                    reference,
                    encode_stored_json(criteria_json),
                    criteria_hash,
                    "passed" if quality.passed else "failed",
                    _canonical_json(list(quality.codes)),
                    actor,
                    criteria_evidence_version_id,
                ),
            )
            if head is None:
                connection.execute(
                    """
                    INSERT INTO training_criterion_heads (
                        question_id,
                        current_version_id,
                        approved_version_id,
                        current_source_hash,
                        revision
                    ) VALUES (?, ?, NULL, ?, 1)
                    """,
                    (
                        question.question_id,
                        version_id,
                        normalized.source_content_hash,
                    ),
                )
            else:
                connection.execute(
                    """
                    UPDATE training_criterion_heads
                    SET current_version_id = ?,
                        current_source_hash = ?,
                        revision = ?,
                        updated_at = datetime('now','localtime')
                    WHERE question_id = ?
                    """,
                    (
                        version_id,
                        normalized.source_content_hash,
                        next_revision,
                        question.question_id,
                    ),
                )
            _event(
                connection,
                question_id=question.question_id,
                version_id=version_id,
                event_type=(
                    "edited" if source == "teacher_manual" else "proposed"
                ),
                actor_ref=actor,
                reason=clean_reason,
                from_status=None,
                to_status="proposed",
                revision=next_revision,
            )
            if not owns_connection:
                return self._workspace_query(connection, question.question_id)
        return self._workspace(question.question_id)

    def edit(
        self,
        *,
        question: QuestionAnalysisInput,
        criteria: Mapping[str, Any],
        expected_revision: int,
        parent_version_id: str | None,
        request_token: str,
        actor_ref: str,
        reason: str,
    ) -> dict[str, Any]:
        token = _request_token(request_token)
        return self.propose(
            question=question,
            draft=criteria,
            source_kind="teacher_manual",
            source_reference=f"manual:{token}",
            actor_ref=actor_ref,
            reason=reason,
            expected_revision=expected_revision,
            parent_version_id=parent_version_id,
        )

    def review(
        self,
        command: CriterionReviewCommand,
        *,
        question: QuestionAnalysisInput,
    ) -> dict[str, Any]:
        if question.question_id != command.question_id:
            raise ValueError("criterion review belongs to another question")
        from question_bank.solution_evidence.repository import SolutionEvidenceRepository

        with connect(self.db_path, data_root=self.data_root, projection_write_kind="materials") as connection:
            connection.execute("BEGIN IMMEDIATE")
            self.sync_source(question.question_id, question, connection=connection)
            head = _head(connection, command.question_id)
            current_revision = int(head["revision"]) if head is not None else 0
            if current_revision != command.expected_revision:
                raise CriterionRevisionConflict(current_revision)
            if head is None or str(head["current_version_id"]) != command.version_id:
                derived = self._current_projection(question, connection=connection)
                if derived is None or derived["version_id"] != command.version_id:
                    raise CriterionVersionNotFound(command.version_id)
                _store_projection_for_decision(connection, derived)
                connection.execute(
                    """INSERT INTO training_criterion_heads
                       (question_id,current_version_id,current_source_hash,revision)
                       VALUES (?,?,?,1)
                       ON CONFLICT(question_id) DO UPDATE SET
                         current_version_id=excluded.current_version_id,
                         current_source_hash=excluded.current_source_hash""",
                    (command.question_id, command.version_id, question.criterion_source_content_hash),
                )
                head = _head(connection, command.question_id)
            if str(head["current_version_id"]) != command.version_id:
                raise CriterionRevisionConflict(current_revision)
            version = connection.execute(
                """
                SELECT *
                FROM training_criterion_versions
                WHERE version_id = ? AND question_id = ?
                """,
                (command.version_id, command.question_id),
            ).fetchone()
            if version is None:
                raise CriterionVersionNotFound(command.version_id)
            if str(version["status"]) != "proposed":
                raise CriterionTransitionError(
                    "only the current proposed version can be reviewed"
                )
            next_revision = current_revision + 1
            if command.action == "approve":
                quality_codes = _json_strings(
                    version["quality_codes_json"]
                )
                blocked = blocking_quality_codes(quality_codes)
                if blocked:
                    raise CriterionQualityError(quality_codes)
                if str(version["source_content_hash"]) != str(
                    head["current_source_hash"]
                ):
                    raise CriterionTransitionError(
                        "stale criterion version cannot be approved"
                    )
                old_approved = head["approved_version_id"]
                if old_approved and str(old_approved) != command.version_id:
                    connection.execute(
                        """
                        UPDATE training_criterion_versions
                        SET status = 'superseded',
                            updated_at = datetime('now','localtime')
                        WHERE version_id = ? AND status = 'approved'
                        """,
                        (str(old_approved),),
                    )
                    _event(
                        connection,
                        question_id=command.question_id,
                        version_id=str(old_approved),
                        event_type="superseded",
                        actor_ref=command.actor_ref,
                        reason="a newer version was approved",
                        from_status="approved",
                        to_status="superseded",
                        revision=next_revision,
                    )
                target_status = "approved"
                connection.execute(
                    """
                    UPDATE training_criterion_heads
                    SET approved_version_id = ?,
                        revision = ?,
                        updated_at = datetime('now','localtime')
                    WHERE question_id = ?
                    """,
                    (
                        command.version_id,
                        next_revision,
                        command.question_id,
                    ),
                )
            else:
                target_status = "rejected"
                connection.execute(
                    """
                    UPDATE training_criterion_heads
                    SET revision = ?,
                        updated_at = datetime('now','localtime')
                    WHERE question_id = ?
                    """,
                    (next_revision, command.question_id),
                )
            connection.execute(
                """
                UPDATE training_criterion_versions
                SET status = ?,
                    decision_by = ?,
                    decision_note = ?,
                    decided_at = datetime('now','localtime'),
                    updated_at = datetime('now','localtime')
                WHERE version_id = ?
                """,
                (
                    target_status,
                    command.actor_ref,
                    command.reason,
                    command.version_id,
                ),
            )
            _event(
                connection,
                question_id=command.question_id,
                version_id=command.version_id,
                event_type=target_status,
                actor_ref=command.actor_ref,
                reason=command.reason,
                from_status="proposed",
                to_status=target_status,
                revision=next_revision,
            )
            SolutionEvidenceRepository(self.db_path, data_root=self.data_root).record_review(
                connection, question_id=command.question_id, version_id=command.version_id,
                status=target_status, actor=command.actor_ref, reason=command.reason,
            )
        return self._workspace(command.question_id)

    def get_version(self, version_id: str) -> dict[str, Any]:
        clean = str(version_id or "").strip().casefold()
        from question_bank.solution_evidence.part_assessments import reading
        with reading(self.db_path) as connection:
            row = connection.execute(
                """
                SELECT *
                FROM training_criterion_versions
                WHERE version_id = ?
                """,
                (clean,),
            ).fetchone()
            if row is not None:
                return _public_version(row)
            evidence = connection.execute(
                "SELECT * FROM question_solution_evidence_versions WHERE evidence_version_id=?", (clean,),
            ).fetchone()
            if evidence is not None:
                from question_bank.solution_evidence.part_assessments import current_inputs
                question = current_inputs(self.db_path, [int(evidence["question_id"])], connection,
                    data_root=self.data_root)[int(evidence["question_id"])]
                if source_content_hash_matches(question, str(evidence["source_content_hash"]), kind="solution_evidence"):
                    profile = {**dict(evidence), "evidence": load_stored_json(evidence["evidence_json"]),
                        "evidence_status": evidence["status"]}
                    return _version_from_profile(question, profile)
        raise CriterionVersionNotFound(clean)

    def _current_projection(self, question: QuestionAnalysisInput, *, connection) -> dict[str, Any] | None:
        from question_bank.solution_evidence.part_assessments import load_profiles
        profile = load_profiles(self.db_path, [question.question_id], connection=connection,
            data_root=self.data_root, question_inputs={question.question_id: question}, verify_source=True).get(question.question_id)
        if profile is None or not profile.get("available"):
            return None
        return _version_from_profile(question, profile)

    def backfill_revision(
        self, question: QuestionAnalysisInput, expected: int | None, *,
        type_correction: object = None, connection: sqlite3.Connection | None = None,
    ) -> int:
        """Check the request's criterion revision, allowing its own source correction."""
        from question_bank.solution_evidence.part_assessments import reading

        with reading(self.db_path, connection=connection) as connection:
            head = _head(connection, question.question_id)
            revision = int(head["revision"]) if head is not None else 0
            if expected is None:
                if head is None and self._current_projection(question, connection=connection) is None:
                    return 0
            elif revision == expected:
                return revision
            elif revision == expected + 1 and isinstance(type_correction, Mapping) and head is not None:
                local_type = str(type_correction.get("local_type") or "")
                old_question = question.with_question_type(local_type)
                old_hashes = compatible_source_content_hashes(old_question, kind="training_criteria")
                if (local_type and type_correction.get("action") == "applied"
                        and type_correction.get("suggested_type") == question.tagging_context.question_type
                        and head["current_source_hash"] == question.criterion_source_content_hash
                        and connection.execute(
                            "SELECT 1 FROM training_criterion_events WHERE question_id=? "
                            "AND resulting_revision=? AND event_type<>'stale' LIMIT 1",
                            (question.question_id, revision),
                        ).fetchone() is None
                        and connection.execute(
                            "SELECT source_content_hash FROM training_criterion_versions WHERE version_id=?",
                            (head["current_version_id"],),
                        ).fetchone()[0] in old_hashes):
                    return revision
        raise CriterionRevisionConflict(revision)

    def freeze(
        self,
        questions: Sequence[QuestionAnalysisInput],
    ) -> tuple[dict[str, Any], ...]:
        versions: list[dict[str, Any]] = []
        missing: list[int] = []
        for question in questions:
            workspace = self.read_many((question,), verify_source=True)[question.question_id]
            usable = usable_training_criterion(workspace)
            if usable is None:
                missing.append(question.question_id)
            else:
                versions.append(usable)
        if missing:
            raise ApprovedCriterionMissing(missing)
        return tuple(versions)

    def create_backfill_run(
        self,
        *,
        question_ids: Sequence[int],
        request_token: str,
        mode: Literal["missing_only", "regenerate"] = "missing_only",
    ) -> tuple[dict[str, Any], bool]:
        ids = _question_ids(question_ids)
        token = _request_token(request_token)
        clean_mode = str(mode or "").strip().casefold()
        if clean_mode not in {"missing_only", "regenerate"}:
            raise ValueError("criterion backfill mode is invalid")
        fingerprint = _hash_payload(
            {"question_ids": ids, "mode": clean_mode}
        )
        run_id = _hash_payload(
            {
                "contract": "criterion-backfill-v1",
                "request_token": token,
                "input_fingerprint": fingerprint,
            }
        )
        with connect(self.db_path, data_root=self.data_root) as connection:
            connection.execute("BEGIN IMMEDIATE")
            existing = connection.execute(
                """
                SELECT run_id, input_fingerprint
                FROM training_criterion_backfill_runs
                WHERE request_token = ?
                """,
                (token,),
            ).fetchone()
            if existing is not None:
                if str(existing["input_fingerprint"]) != fingerprint:
                    raise CriterionRequestConflict(
                        "backfill request token was reused"
                    )
                return self._backfill_after_commit(
                    connection,
                    str(existing["run_id"]),
                ), False
            found = {
                int(row["id"])
                for row in connection.execute(
                    f"""
                    SELECT id
                    FROM questions
                    WHERE id IN ({','.join('?' for _ in ids)})
                      AND is_deleted = 0
                    """,
                    ids,
                ).fetchall()
            }
            if found != set(ids):
                raise CriterionVersionNotFound(
                    str(sorted(set(ids) - found))
                )
            connection.execute(
                """
                INSERT INTO training_criterion_backfill_runs (
                    run_id,
                    request_token,
                    input_fingerprint,
                    mode,
                    question_ids_json
                ) VALUES (?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    token,
                    fingerprint,
                    clean_mode,
                    _canonical_json(ids),
                ),
            )
            connection.executemany(
                """
                INSERT INTO training_criterion_backfill_items (
                    run_id,
                    question_id
                ) VALUES (?, ?)
                """,
                ((run_id, question_id) for question_id in ids),
            )
        return self.get_backfill_run(run_id), True

    def get_backfill_run(self, run_id: str) -> dict[str, Any]:
        with connect(self.db_path, data_root=self.data_root) as connection:
            return self._backfill(connection, run_id)

    def claim_backfill(self, run_id: str) -> tuple[int, ...]:
        with connect(self.db_path, data_root=self.data_root) as connection:
            connection.execute("BEGIN IMMEDIATE")
            run = connection.execute(
                """
                SELECT status
                FROM training_criterion_backfill_runs
                WHERE run_id = ?
                """,
                (run_id,),
            ).fetchone()
            if run is None:
                raise CriterionVersionNotFound(run_id)
            if run["status"] != "pending":
                raise CriterionTransitionError(
                    "backfill run cannot be started"
                )
            rows = connection.execute(
                """
                SELECT question_id
                FROM training_criterion_backfill_items
                WHERE run_id = ?
                  AND status = 'pending'
                ORDER BY question_id
                """,
                (run_id,),
            ).fetchall()
            ids = tuple(int(row["question_id"]) for row in rows)
            connection.execute(
                """
                UPDATE training_criterion_backfill_runs
                SET status = 'running',
                    updated_at = datetime('now','localtime'),
                    finished_at = NULL
                WHERE run_id = ?
                """,
                (run_id,),
            )
            connection.execute(
                """
                UPDATE training_criterion_backfill_items
                SET status = 'running',
                    error_category = '',
                    attempt_count = attempt_count + 1,
                    updated_at = datetime('now','localtime')
                WHERE run_id = ?
                  AND status = 'pending'
                """,
                (run_id,),
            )
        return ids

    def finish_backfill_item(
        self,
        *,
        run_id: str,
        question_id: int,
        status: Literal[
            "succeeded",
            "failed",
            "cancelled",
            "skipped",
        ],
        version_id: str | None = None,
        error_category: str = "",
        connection: sqlite3.Connection | None = None,
        recovering: bool = False,
    ) -> None:
        with connect(self.db_path, data_root=self.data_root, external_connection=connection) as connection:
            cursor = connection.execute(
                """
                UPDATE training_criterion_backfill_items
                SET status = ?,
                    version_id = (SELECT version_id FROM training_criterion_versions
                                  WHERE version_id = ? AND question_id = ?),
                    error_category = ?,
                    updated_at = datetime('now','localtime')
                WHERE run_id = ? AND question_id = ?
                  AND (status = 'running' OR (? AND status = 'failed'))
                """,
                (
                    status,
                    version_id,
                    int(question_id),
                    str(error_category or ""),
                    run_id,
                    int(question_id),
                    recovering,
                ),
            )
            if cursor.rowcount != 1:
                raise CriterionTransitionError(
                    "backfill item is no longer running"
                )

    def complete_backfill(
        self, run_id: str, *, stopped: bool = False, unfinished: Mapping[int, str] | None = None,
    ) -> dict[str, Any]:
        """Close the batch from its durable question results."""
        with connect(self.db_path, data_root=self.data_root) as connection:
            connection.execute("BEGIN IMMEDIATE")
            run = self._backfill(connection, run_id)
            for item in run["items"]:
                if item["status"] not in {"pending", "running"} and not (
                    unfinished is not None and item["status"] == "failed" and item["error_category"] in {
                        "interrupted", "response_saved", "version_save", "local_storage", "outcome_unknown",
                    }
                ):
                    continue
                qid = item["question_id"]
                version = self._saved_backfill_version(connection, run_id, qid) if unfinished is not None else None
                reason = (unfinished or {}).get(qid)
                if version is not None:
                    status, version_id, error = version
                elif item["status"] in {"pending", "running"} or (reason and reason != item["error_category"]):
                    status = "cancelled" if stopped and reason in {None, "not_sent"} else "failed"
                    version_id = None
                    error = reason or ("not_sent" if stopped or item["status"] == "pending" else "interrupted")
                else:
                    continue
                connection.execute(
                    """
                    UPDATE training_criterion_backfill_items
                    SET status=?, version_id=?, error_category=?, updated_at=datetime('now','localtime')
                    WHERE run_id=? AND question_id=?
                    """,
                    (status, version_id, error, run_id, qid),
                )
                item["status"] = status
            status = _aggregate_backfill_status([item["status"] for item in run["items"]])
            if run["status"] != status or run["finished_at"] is None:
                connection.execute(
                    "UPDATE training_criterion_backfill_runs SET status=?, updated_at=datetime('now','localtime'), "
                    "finished_at=COALESCE(finished_at,datetime('now','localtime')) WHERE run_id=?",
                    (status, run_id),
                )
            return self._backfill_after_commit(connection, run_id)

    def cancel_backfill(self, run_id: str) -> dict[str, Any]:
        return self.complete_backfill(run_id, stopped=True)

    def recover_backfill(self, run_id: str, *, stopped: bool = False,
                         unfinished: Mapping[int, str] | None = None) -> dict[str, Any]:
        return self.complete_backfill(run_id, stopped=stopped, unfinished=unfinished or {})

    @staticmethod
    def _saved_backfill_version(
        connection: sqlite3.Connection, run_id: str, question_id: int,
    ) -> tuple[str, str | None, str] | None:
        source_reference = f"analysis:criterion-backfill:{run_id}:{question_id}"
        version = connection.execute(
            "SELECT version_id, quality_status FROM training_criterion_versions "
            "WHERE question_id=? AND source_kind='backfill' AND source_reference=?",
            (question_id, source_reference),
        ).fetchone()
        if version is not None:
            passed = version["quality_status"] == "passed"
            return ("succeeded" if passed else "failed", version["version_id"], "" if passed else "needs_review")
        # With no criterion head, current evidence can supply the criterion.
        # A head needs this run's own proposal, which is checked above.
        saved = connection.execute(
            """
            SELECT 1 FROM question_solution_evidence_versions
            WHERE question_id=? AND source_kind IN ('backfill','combined_model') AND source_reference=?
              AND NOT EXISTS (SELECT 1 FROM training_criterion_heads WHERE question_id=?)
              AND (source_kind='backfill' OR EXISTS (
                  SELECT 1 FROM question_analysis_items
                  WHERE operation_id=? AND question_id=? AND criteria_status='succeeded'))
            """,
            (question_id, source_reference, question_id, f"criterion-backfill:{run_id}", question_id),
        ).fetchone()
        return ("succeeded", None, "") if saved is not None else None

    def sync_source(
        self, question_id: int, question: QuestionAnalysisInput | None, *, connection: sqlite3.Connection,
    ) -> None:
        """Record the source for current use while retaining earlier decisions."""
        head = _head(connection, question_id)
        if head is None:
            return
        # A content edit can be saved while an old asset is unreadable. In
        # that case no saved version can establish a match to the new source.
        source_hash = question.criterion_source_content_hash if question else "0" * 64
        compatible = compatible_source_content_hashes(question, kind="training_criteria") if question else {source_hash}
        if head["current_source_hash"] in compatible:
            return
        revision = int(head["revision"]) + 1
        version_ids = {head["current_version_id"], head["approved_version_id"]} - {None}
        for version_id in sorted(version_ids):
            row = connection.execute(
                "SELECT status, source_content_hash, decision_by FROM training_criterion_versions WHERE version_id=?",
                (version_id,),
            ).fetchone()
            if (row is None or row["source_content_hash"] in compatible
                    or row["status"] not in {"proposed", "approved"} or row["decision_by"]
                    or _criterion_has_history_reference(connection, version_id, self.data_root)):
                continue
            connection.execute(
                "UPDATE training_criterion_versions SET status='stale', updated_at=datetime('now','localtime') WHERE version_id=?",
                (version_id,),
            )
            _event(connection, question_id=question_id, version_id=version_id, event_type="stale",
                   actor_ref="system", reason="question content changed", from_status=row["status"],
                   to_status="stale", revision=revision)
        connection.execute(
            "UPDATE training_criterion_heads SET current_source_hash=?, revision=?, updated_at=datetime('now','localtime') "
            "WHERE question_id=?",
            (source_hash, revision, question_id),
        )

    def _workspace(self, question_id: int) -> dict[str, Any]:
        from question_bank.solution_evidence.part_assessments import reading
        with reading(self.db_path) as connection:
            return self._workspace_query(connection, question_id)

    def _workspace_after_commit(
        self,
        connection,
        question_id: int,
        _version_id: str,
        *, commit: bool = True,
    ) -> dict[str, Any]:
        if commit:
            connection.commit()
        return self._workspace_query(connection, question_id)

    @staticmethod
    def _workspace_query(connection, question_id: int) -> dict[str, Any]:
        head = _head(connection, question_id)
        rows = connection.execute(
            """
            SELECT *
            FROM training_criterion_versions
            WHERE question_id = ?
            ORDER BY version_number DESC
            """,
            (int(question_id),),
        ).fetchall()
        return TrainingCriterionModule._workspace_view(question_id, head, rows)

    @staticmethod
    def _workspace_view(question_id: int, head, rows) -> dict[str, Any]:
        versions = []
        unreadable = set()
        for row in rows:
            try:
                versions.append(_public_version(row))
            except (KeyError, TypeError, ValueError):
                if (head is not None and row["version_id"] == head["approved_version_id"]
                        or row["source_kind"] in {"teacher_manual", "confirmed_rubric_adapter"}
                        and head is not None and row["version_id"] == head["current_version_id"]):
                    unreadable.add(str(row["version_id"]))
        by_id = {item["version_id"]: item for item in versions}
        current = (
            None
            if head is None
            else by_id.get(str(head["current_version_id"]))
        )
        approved = (
            None
            if head is None or head["approved_version_id"] is None
            else by_id.get(str(head["approved_version_id"]))
        )
        workspace = {
            "question_id": int(question_id),
            "revision": int(head["revision"]) if head is not None else 0,
            "current_source_hash": (
                str(head["current_source_hash"])
                if head is not None
                else ""
            ),
            "current_version": current,
            "approved_version": approved,
            "versions": versions,
            **({"read_failure": "criterion_unreadable"} if unreadable else {}),
        }
        return _with_availability(workspace, usable_training_criterion(workspace))

    @staticmethod
    def _backfill(connection, run_id: str) -> dict[str, Any]:
        clean = str(run_id or "").strip().casefold()
        run = connection.execute(
            """
            SELECT *
            FROM training_criterion_backfill_runs
            WHERE run_id = ?
            """,
            (clean,),
        ).fetchone()
        if run is None:
            raise CriterionVersionNotFound(clean)
        items = connection.execute(
            """
            SELECT *
            FROM training_criterion_backfill_items
            WHERE run_id = ?
            ORDER BY question_id
            """,
            (clean,),
        ).fetchall()
        return {
            "run_id": clean,
            "status": str(run["status"]),
            "mode": str(run["mode"]),
            "question_ids": json.loads(str(run["question_ids_json"])),
            "created_at": str(run["created_at"]),
            "updated_at": str(run["updated_at"]),
            "finished_at": run["finished_at"],
            "items": [
                {
                    "question_id": int(row["question_id"]),
                    "status": str(row["status"]),
                    "version_id": row["version_id"],
                    "error_category": str(
                        row["error_category"] or ""
                    ),
                    "attempt_count": int(row["attempt_count"]),
                }
                for row in items
            ],
        }

    def _backfill_after_commit(self, connection, run_id: str) -> dict[str, Any]:
        connection.commit()
        return self._backfill(connection, run_id)


def _evidence_from_payload(question: QuestionAnalysisInput, payload: Mapping[str, Any], *, source_hash: str | None = None):
    from question_bank.solution_evidence.contracts import CoreResolution, QuestionSolutionEvidence
    from question_bank.solution_evidence.repository import _model_evidence_payload
    resolutions = {
        link["fine_term_id"]: CoreResolution(**link["core_resolution"])
        for part in payload["parts"] for point in part["evidence_points"]
        for link in point.get("fine_term_links", [])
    }

    class StoredResolver:
        def resolve(self, key: str) -> CoreResolution:
            return resolutions[key]

    model = _model_evidence_payload(payload)
    return QuestionSolutionEvidence.from_model_dict(
        {key: model[key] for key in ("schema_version", "question_id", "parts", "auxiliary_rules", "rationale", "confidence")},
        question_id=question.question_id, source_content_hash=(
            question.criterion_source_content_hash if source_hash is None else source_hash),
        resolver=StoredResolver(),
    )


def _version_from_profile(question: QuestionAnalysisInput, profile: Mapping[str, Any], *, verify_source: bool = True) -> dict[str, Any]:
    from question_bank.training_criteria.analysis import training_criteria_from_solution_evidence
    source_hash = (question.criterion_source_content_hash if verify_source else
                   str(profile.get("evidence_source_hash") or profile["evidence"]["source_content_hash"]))
    draft = training_criteria_from_solution_evidence(
        _evidence_from_payload(question, profile["evidence"], source_hash=source_hash), question=question,
    )
    quality = evaluate_criterion_quality(question, draft, verify_source=verify_source)
    criteria = draft.to_dict()
    return {
        "version_id": str(profile["evidence_version_id"]), "question_id": question.question_id,
        "version_number": 1, "parent_version_id": None,
        "source_content_hash": source_hash,
        "schema_version": draft.schema_version, "status": str(profile["evidence_status"]),
        "source_kind": (str(profile.get("source_kind"))
            if profile.get("source_kind") in {"combined_model", "teacher_manual", "backfill"} else "backfill"),
        "source_reference": str(profile.get("source_reference") or "current-evidence"),
        "criteria": criteria, "criteria_hash": _hash_payload(criteria),
        "quality_status": "passed" if quality.passed else "failed", "quality_codes": list(quality.codes),
        "created_by": str(profile.get("created_by") or "system"),
        **{key: profile.get(key) for key in ("decision_by", "decision_note", "decided_at")},
        "created_at": str(profile.get("created_at") or ""), "updated_at": str(profile.get("updated_at") or ""),
    }


def _store_projection_for_decision(connection, version: Mapping[str, Any]) -> None:
    if connection.execute("SELECT 1 FROM training_criterion_versions WHERE version_id=?",
            (version["version_id"],)).fetchone() is not None:
        return
    number = connection.execute(
        "SELECT COALESCE(MAX(version_number),0)+1 FROM training_criterion_versions WHERE question_id=?",
        (version["question_id"],),
    ).fetchone()[0]
    connection.execute(
        """INSERT INTO training_criterion_versions
           (version_id,question_id,version_number,source_content_hash,schema_version,status,
            source_kind,source_reference,criteria_json,criteria_hash,quality_status,quality_codes_json,created_by,
            criteria_evidence_version_id)
           VALUES (?,?,?,?,?,'proposed',?,?,?,?,?,?,?,?)""",
        (version["version_id"], version["question_id"], number, version["source_content_hash"],
         version["schema_version"], version["source_kind"], f"evidence:{version['version_id']}",
         encode_stored_json(_canonical_json(version["criteria"])), version["criteria_hash"], version["quality_status"],
         _canonical_json(version["quality_codes"]), version["created_by"],
         (version["criteria"].get("solution_evidence") or {}).get("version_id")),
    )


def _normalize_draft(
    question: QuestionAnalysisInput,
    value: TrainingCriteriaDraft | Mapping[str, Any],
) -> TrainingCriteriaDraft:
    if isinstance(value, TrainingCriteriaDraft):
        draft = value
    else:
        draft = TrainingCriteriaDraft.from_model_dict(
            dict(value),
            question=question,
        )
    if draft.question_id != question.question_id:
        raise ValueError("criterion draft belongs to another question")
    if draft.source_content_hash != question.criterion_source_content_hash:
        if isinstance(value, TrainingCriteriaDraft):
            raise ValueError("criterion draft source is stale")
        draft = TrainingCriteriaDraft.from_model_dict(
            dict(value),
            question=question,
        )
    return draft


def _public_version(row) -> dict[str, Any]:
    criteria = load_stored_json(row["criteria_json"])
    if not isinstance(criteria, dict) or not isinstance(criteria.get("points"), list):
        raise ValueError("criterion structure is unreadable")
    return {
        "version_id": str(row["version_id"]),
        "question_id": int(row["question_id"]),
        "version_number": int(row["version_number"]),
        "parent_version_id": row["parent_version_id"],
        "source_content_hash": str(row["source_content_hash"]),
        "schema_version": str(row["schema_version"]),
        "status": str(row["status"]),
        "source_kind": str(row["source_kind"]),
        "source_reference": str(row["source_reference"]),
        "criteria": criteria,
        "criteria_hash": str(row["criteria_hash"]),
        "quality_status": str(row["quality_status"]),
        "quality_codes": _json_strings(row["quality_codes_json"]),
        "created_by": str(row["created_by"]),
        "decision_by": row["decision_by"],
        "decision_note": row["decision_note"],
        "decided_at": row["decided_at"],
        "created_at": str(row["created_at"]),
        "updated_at": str(row["updated_at"]),
    }


def _head(connection, question_id: int):
    return connection.execute(
        """
        SELECT *
        FROM training_criterion_heads
        WHERE question_id = ?
        """,
        (int(question_id),),
    ).fetchone()


def _event(
    connection,
    *,
    question_id: int,
    version_id: str,
    event_type: str,
    actor_ref: str,
    reason: str,
    from_status: str | None,
    to_status: str,
    revision: int,
) -> None:
    connection.execute(
        """
        INSERT INTO training_criterion_events (
            question_id,
            version_id,
            event_type,
            actor_ref,
            reason,
            from_status,
            to_status,
            resulting_revision
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            int(question_id),
            version_id,
            event_type,
            actor_ref,
            reason,
            from_status,
            to_status,
            int(revision),
        ),
    )


def _aggregate_backfill_status(statuses: Sequence[str]) -> str:
    if statuses and all(value in {"succeeded", "skipped"} for value in statuses):
        return "succeeded"
    if any(value in {"succeeded", "skipped"} for value in statuses):
        return "partial"
    if statuses and all(value == "cancelled" for value in statuses):
        return "cancelled"
    return "failed"


def _source_kind(value: object) -> CriterionSourceKind:
    normalized = str(value or "").strip().casefold()
    if normalized not in {
        "combined_model",
        "confirmed_rubric_adapter",
        "teacher_manual",
        "backfill",
    }:
        raise ValueError("criterion source kind is invalid")
    return normalized  # type: ignore[return-value]


def _request_token(value: object) -> str:
    token = str(value or "").strip().casefold()
    if not _TOKEN.fullmatch(token):
        raise ValueError("request_token is invalid")
    return token


def _question_ids(values: Sequence[int]) -> tuple[int, ...]:
    result = tuple(dict.fromkeys(int(value) for value in values))
    if (
        not result
        or len(result) > 500
        or any(value <= 0 for value in result)
    ):
        raise ValueError(
            "question_ids must contain between 1 and 500 positive IDs"
        )
    return result


def _blank_count(value: object) -> int:
    text = str(value or "")
    named = re.findall(r"第[一二三四五六七八九十\d]+空", text)
    underscores = re.findall(r"_{2,}", text)
    empty_brackets = re.findall(r"[（(]\s*[）)]", text)
    return max(len(named), len(underscores) + len(empty_brackets), 1)


def _compact(value: object) -> str:
    return re.sub(r"\s+", "", str(value or "")).casefold()


def _required_text(value: object, field_name: str) -> str:
    text = str(value or "").strip()
    if not text:
        raise ValueError(f"{field_name} must not be empty")
    return text


def _json_strings(value: object) -> list[str]:
    try:
        loaded = json.loads(str(value or "[]"))
    except (TypeError, ValueError):
        return []
    if not isinstance(loaded, list):
        return []
    return [str(item) for item in loaded if str(item).strip()]


def _sha256(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


__all__ = [
    "ADVISORY_QUALITY_CODES",
    "ApprovedCriterionMissing",
    "CriterionQualityError",
    "CriterionRequestConflict",
    "CriterionReviewCommand",
    "CriterionRevisionConflict",
    "CriterionTransitionError",
    "CriterionVersionNotFound",
    "QualityGateResult",
    "TrainingCriterionModule",
    "blocking_quality_codes",
    "evaluate_criterion_quality",
    "saved_analysis_states",
    "saved_criteria_states",
    "usable_training_criterion",
]
