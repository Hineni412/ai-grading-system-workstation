from __future__ import annotations

import json
from question_bank.stored_json import encode_stored_json, load_stored_json
import threading
from collections.abc import Mapping, Sequence
from contextlib import nullcontext
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from question_bank.canonical_hash import (
    canonical_hash as _hash_payload,
    canonical_json as _canonical_json,
)
from question_bank.database.schema import connect
from question_bank.knowledge_graph_release.contracts import stable_record_hash
from question_bank.knowledge_graph_release.repository import active_release_id
from question_bank.solution_evidence.contracts import (
    CoreResolution,
    FineTermResolver,
    QuestionSolutionEvidence,
    validate_evidence_fine_terms,
)
from question_bank.solution_evidence.convergence import converge_evidence_terms
from question_bank.solution_evidence.link_storage import delete_own_links
from question_bank.solution_evidence.normalization import (
    normalize_model_solution_evidence,
)

if TYPE_CHECKING:
    from question_bank.training_criteria.analysis import QuestionAnalysisInput


MappingSourceKind = Literal["builtin", "synthetic", "model", "teacher", "import"]
MappingActorKind = Literal["system", "teacher", "import"]


class FineTermCoreMappingRepository:
    """Govern fine-term mappings; model proposals are never active by default."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)

    def resolve(self, fine_term_id: str) -> CoreResolution:
        term_id = _required_text(fine_term_id, "fine_term_id")
        with connect(self.db_path) as connection:
            confirmed = connection.execute(
                """
                SELECT mapping.stable_key
                FROM fine_term_core_mappings mapping
                JOIN knowledge_tag_identities identity
                  ON identity.stable_key = mapping.stable_key
                WHERE mapping.fine_term_id = ?
                  AND mapping.status = 'confirmed'
                  AND identity.status = 'active'
                ORDER BY mapping.stable_key
                """,
                (term_id,),
            ).fetchall()
            if confirmed:
                return CoreResolution(
                    status="resolved",
                    stable_keys=tuple(str(row["stable_key"]) for row in confirmed),
                    reason="governed_confirmed_mapping",
                )
            candidates = connection.execute(
                """
                SELECT mapping.stable_key
                FROM fine_term_core_mappings mapping
                JOIN knowledge_tag_identities identity
                  ON identity.stable_key = mapping.stable_key
                WHERE mapping.fine_term_id = ?
                  AND mapping.status = 'suggested'
                  AND identity.status = 'active'
                ORDER BY mapping.stable_key
                """,
                (term_id,),
            ).fetchall()
        if candidates:
            return CoreResolution(
                status="ambiguous",
                stable_keys=tuple(str(row["stable_key"]) for row in candidates),
                reason="unconfirmed_mapping_candidates",
            )
        return CoreResolution(status="unmapped", reason="no_governed_mapping")

    def propose(
        self,
        *,
        fine_term_id: str,
        stable_key: str,
        source_kind: MappingSourceKind,
        source_reference: str,
        rationale: str,
        model_name: str = "",
        model_version: str = "",
    ) -> dict[str, Any]:
        term_id = _required_text(fine_term_id, "fine_term_id")
        key = _stable_key(stable_key)
        source = _source_kind(source_kind)
        reference = _required_text(source_reference, "source_reference")
        reason = _required_text(rationale, "rationale")
        clean_model_name = str(model_name or "").strip()
        clean_model_version = str(model_version or "").strip()
        if source == "model" and (not clean_model_name or not clean_model_version):
            raise ValueError("model mapping proposals require model identity")
        mapping_id = _hash_payload({"fine_term_id": term_id, "stable_key": key})
        with connect(self.db_path) as connection:
            connection.execute("BEGIN IMMEDIATE")
            _require_active_identity(connection, key)
            existing = connection.execute(
                "SELECT * FROM fine_term_core_mappings WHERE mapping_id = ?",
                (mapping_id,),
            ).fetchone()
            if existing is not None:
                if (
                    str(existing["fine_term_id"]) != term_id
                    or str(existing["stable_key"]) != key
                ):
                    raise RuntimeError("mapping identifier collision")
                return _mapping_row(existing)
            connection.execute(
                """
                INSERT INTO fine_term_core_mappings (
                    mapping_id, fine_term_id, stable_key, status,
                    source_kind, source_reference, rationale,
                    model_name, model_version
                ) VALUES (?, ?, ?, 'suggested', ?, ?, ?, ?, ?)
                """,
                (
                    mapping_id,
                    term_id,
                    key,
                    source,
                    reference,
                    reason,
                    clean_model_name or None,
                    clean_model_version or None,
                ),
            )
            _mapping_event(
                connection,
                mapping_id=mapping_id,
                event_type="suggested",
                from_status=None,
                to_status="suggested",
                actor_kind=("system" if source in {"builtin", "synthetic"} else source),
                actor_ref=reference,
                reason=reason,
                expected_revision=0,
                resulting_revision=1,
            )
            row = connection.execute(
                "SELECT * FROM fine_term_core_mappings WHERE mapping_id = ?",
                (mapping_id,),
            ).fetchone()
        assert row is not None
        return _mapping_row(row)

    def confirm(
        self,
        mapping_id: str,
        *,
        expected_revision: int,
        actor_kind: MappingActorKind,
        actor_ref: str,
        reason: str,
    ) -> dict[str, Any]:
        clean_id = _hash_text(mapping_id, "mapping_id")
        actor = str(actor_kind or "").strip().casefold()
        if actor not in {"system", "teacher", "import"}:
            raise ValueError("only governed actors can confirm a mapping")
        actor_reference = _required_text(actor_ref, "actor_ref")
        decision_reason = _required_text(reason, "reason")
        revision = int(expected_revision)
        if revision < 1:
            raise ValueError("expected_revision must be positive")
        with connect(self.db_path) as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT * FROM fine_term_core_mappings WHERE mapping_id = ?",
                (clean_id,),
            ).fetchone()
            if row is None:
                raise KeyError(clean_id)
            current_revision = int(row["revision"])
            if current_revision != revision:
                raise RuntimeError("fine-term mapping revision changed")
            current_status = str(row["status"])
            if current_status == "confirmed":
                return _mapping_row(row)
            if current_status != "suggested":
                raise RuntimeError("only suggested mappings can be confirmed")
            next_revision = current_revision + 1
            connection.execute(
                """
                UPDATE fine_term_core_mappings
                SET status = 'confirmed', decision_by = ?, decision_note = ?,
                    decided_at = datetime('now','localtime'), revision = ?,
                    updated_at = datetime('now','localtime')
                WHERE mapping_id = ? AND revision = ? AND status = 'suggested'
                """,
                (
                    actor_reference,
                    decision_reason,
                    next_revision,
                    clean_id,
                    current_revision,
                ),
            )
            _mapping_event(
                connection,
                mapping_id=clean_id,
                event_type="confirmed",
                from_status="suggested",
                to_status="confirmed",
                actor_kind=actor,
                actor_ref=actor_reference,
                reason=decision_reason,
                expected_revision=current_revision,
                resulting_revision=next_revision,
            )
            updated = connection.execute(
                "SELECT * FROM fine_term_core_mappings WHERE mapping_id = ?",
                (clean_id,),
            ).fetchone()
        assert updated is not None
        return _mapping_row(updated)

    def install_synthetic_mappings(
        self,
        mappings: Mapping[str, Sequence[str]],
        *,
        source_reference: str,
        actor_ref: str,
    ) -> int:
        """Install reviewed deterministic mappings; never upgrades model rows."""

        reference = _required_text(source_reference, "source_reference")
        actor = _required_text(actor_ref, "actor_ref")
        normalized = [
            (_required_text(term_id, "fine_term_id"), _stable_key(stable_key))
            for term_id, stable_keys in mappings.items()
            for stable_key in stable_keys
        ]
        with connect(self.db_path) as connection:
            connection.execute("BEGIN IMMEDIATE")
            active_release = connection.execute(
                """
                SELECT 1
                FROM knowledge_graph_releases
                WHERE status = 'active'
                LIMIT 1
                """
            ).fetchone()
            if active_release is not None:
                return 0
            installed = 0
            for term_id, key in normalized:
                _require_active_identity(connection, key)
                mapping_id = _hash_payload(
                    {"fine_term_id": term_id, "stable_key": key}
                )
                existing = connection.execute(
                    """
                    SELECT mapping_id, source_kind, status, revision
                    FROM fine_term_core_mappings
                    WHERE fine_term_id = ? AND stable_key = ?
                    """,
                    (term_id, key),
                ).fetchone()
                if existing is not None:
                    mapping_id = str(existing["mapping_id"])
                    if str(existing["status"]) == "confirmed":
                        continue
                    if str(existing["source_kind"]) not in {"builtin", "synthetic"}:
                        continue
                    if str(existing["status"]) != "suggested":
                        continue
                    current_revision = int(existing["revision"])
                    connection.execute(
                        """
                        UPDATE fine_term_core_mappings
                        SET status = 'confirmed', decision_by = ?,
                            decision_note = 'reviewed synthetic mapping',
                            decided_at = datetime('now','localtime'),
                            revision = revision + 1,
                            updated_at = datetime('now','localtime')
                        WHERE mapping_id = ? AND status = 'suggested'
                          AND revision = ?
                        """,
                        (actor, mapping_id, current_revision),
                    )
                    _mapping_event(
                        connection,
                        mapping_id=mapping_id,
                        event_type="confirmed",
                        from_status="suggested",
                        to_status="confirmed",
                        actor_kind="system",
                        actor_ref=actor,
                        reason="reviewed synthetic mapping",
                        expected_revision=current_revision,
                        resulting_revision=current_revision + 1,
                    )
                    installed += 1
                    continue
                connection.execute(
                    """
                    INSERT INTO fine_term_core_mappings (
                        mapping_id, fine_term_id, stable_key, status,
                        source_kind, source_reference, rationale,
                        decision_by, decision_note, decided_at
                    ) VALUES (?, ?, ?, 'confirmed', 'synthetic', ?, ?, ?, ?,
                              datetime('now','localtime'))
                    """,
                    (
                        mapping_id,
                        term_id,
                        key,
                        reference,
                        "reviewed deterministic fine-term mapping",
                        actor,
                        "reviewed synthetic mapping",
                    ),
                )
                _mapping_event(
                    connection,
                    mapping_id=mapping_id,
                    event_type="confirmed",
                    from_status=None,
                    to_status="confirmed",
                    actor_kind="system",
                    actor_ref=actor,
                    reason="reviewed synthetic mapping",
                    expected_revision=0,
                    resulting_revision=1,
                )
                installed += 1
        return installed


def _evidence_has_history_reference(connection, row, data_root: Path, replacing_criterion_id: str | None) -> bool:
    from question_bank.training_criteria.versioning import _criterion_has_history_reference
    from question_bank.solution_evidence.evidence_snapshot import has_saved_exam_reference
    from question_bank.solution_evidence.point_continuity import has_point_decision
    identifier = str(row["evidence_version_id"])
    payload = load_stored_json(row["evidence_json"])
    identifiers = tuple(dict.fromkeys((identifier, str(payload.get("version_id") or identifier))))
    reference = str(row["source_reference"])
    if reference.startswith("deferred-linked:") or has_point_decision(connection, row["question_id"], identifier):
        return True
    if reference.startswith("analysis:"):
        operation_id = reference[len("analysis:"):].rsplit(":", 1)[0]
        if connection.execute("SELECT 1 FROM question_analysis_operations WHERE operation_id=?", (operation_id,)).fetchone():
            return True
    if any(_criterion_has_history_reference(connection, value, data_root) for value in identifiers):
        return True
    if has_saved_exam_reference(Path(data_root) / "config" / "uploaded", identifiers):
        return True
    placeholders = ",".join("?" for _ in identifiers)
    criteria = connection.execute(
        f"SELECT * FROM training_criterion_versions WHERE criteria_evidence_version_id IN ({placeholders})",
        identifiers,
    ).fetchall()
    for criterion in criteria:
        if (str(criterion["version_id"]) != replacing_criterion_id or criterion["status"] not in {"proposed", "stale"}
                or criterion["decision_by"] or _criterion_has_history_reference(connection, criterion["version_id"], data_root)):
            return True
    for table in connection.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall():
        name = str(table[0])
        if name in {"evidence_point_knowledge_links", "evidence_link_groups", "evidence_link_release_sources", "question_part_assessment_profiles"}:
            continue
        quoted = '"' + name.replace('"', '""') + '"'
        for reference in connection.execute(f"PRAGMA foreign_key_list({quoted})").fetchall():
            if reference[2] != "question_solution_evidence_versions":
                continue
            column = '"' + str(reference[3]).replace('"', '""') + '"'
            if connection.execute(f"SELECT 1 FROM {quoted} WHERE {column}=? LIMIT 1", (identifier,)).fetchone():
                return True
    if connection.execute("SELECT 1 FROM sqlite_master WHERE type='view' AND name='own_evidence_point_knowledge_links'").fetchone():
        if connection.execute("SELECT 1 FROM own_evidence_point_knowledge_links WHERE evidence_version_id=? AND source_kind='teacher' LIMIT 1", (identifier,)).fetchone():
            return True
    return False


def current_evidence_rows(connection, question_ids: Sequence[int], *, all_versions: bool = False):
    """Read eligible evidence in priority order for the requested questions."""
    if not question_ids:
        return []
    marks = ",".join("?" for _ in question_ids)
    rank_filter = "" if all_versions else "WHERE preferred.position = 1"
    approval_order = "preferred.matches_approved_head DESC," if all_versions else ""
    return connection.execute(
        f"""
        WITH candidates AS (
            SELECT v.rowid AS evidence_rowid, v.question_id, v.created_at,
                   CASE WHEN v.status = 'proposed' AND c.status IN ('approved', 'rejected', 'superseded')
                        THEN c.status ELSE v.status END AS evidence_status,
                   COALESCE(h.approved_version_id = v.evidence_version_id, 0) AS matches_approved_head
            FROM question_solution_evidence_versions v
            JOIN questions q ON q.id = v.question_id AND q.is_deleted = 0
            LEFT JOIN training_criterion_versions c ON c.version_id = v.evidence_version_id
            LEFT JOIN training_criterion_heads h ON h.question_id = v.question_id
            WHERE v.question_id IN ({marks}) AND v.status IN ('proposed', 'approved')
        ), preferred AS (
            SELECT *, ROW_NUMBER() OVER (PARTITION BY question_id ORDER BY
                evidence_status = 'approved' DESC, matches_approved_head DESC,
                created_at DESC, evidence_rowid DESC) AS position
            FROM candidates WHERE evidence_status IN ('proposed', 'approved')
        )
        SELECT v.*, preferred.evidence_status, preferred.evidence_rowid
        FROM preferred JOIN question_solution_evidence_versions v ON v.rowid = preferred.evidence_rowid
        {rank_filter}
        ORDER BY preferred.evidence_status = 'approved' DESC, {approval_order}
                 v.created_at DESC, preferred.evidence_rowid DESC
        """,
        tuple(question_ids),
    ).fetchall()


class SolutionEvidenceRepository:
    """Store one current model result while preserving adopted evidence."""

    def __init__(self, db_path: Path, *, data_root: Path | None = None) -> None:
        self.db_path = Path(db_path)
        self.data_root = Path(data_root) if data_root is not None else (self.db_path.parent.parent if self.db_path.parent.name == "databases" else self.db_path.parent)

    def save(
        self,
        evidence: QuestionSolutionEvidence,
        *,
        source_kind: Literal["combined_model", "teacher_manual", "import", "backfill"],
        source_reference: str,
        created_by: str,
        graph_release_id: str | None = None,
        connection=None,
        replacing_criterion_id: str | None = None,
    ) -> str:
        source = str(source_kind or "").strip().casefold()
        if source not in {"combined_model", "teacher_manual", "import", "backfill"}:
            raise ValueError("solution evidence source_kind is invalid")
        reference = _required_text(source_reference, "source_reference")
        actor = _required_text(created_by, "created_by")
        graph_id = str(graph_release_id or "").strip() or None
        storage_version_id = (
            stable_record_hash(
                "solution-evidence-graph-version",
                evidence.version_id,
                graph_id,
            )
            if graph_id is not None
            else evidence.version_id
        )
        stored_payload = evidence.to_dict()
        # Whole-question classification is a read-only projection, never a
        # separately editable source of truth.
        stored_payload.pop("whole_question_classification", None)
        payload_json = _canonical_json(stored_payload)
        owns_connection = connection is None
        with (connect(self.db_path, data_root=self.data_root) if owns_connection else nullcontext(connection)) as connection:
            if owns_connection:
                connection.execute("BEGIN IMMEDIATE")
            existing_reference = connection.execute(
                """
                SELECT evidence_version_id, content_hash, source_content_hash,
                       graph_release_id, status
                FROM question_solution_evidence_versions
                WHERE question_id = ? AND source_kind = ? AND source_reference = ?
                """,
                (evidence.question_id, source, reference),
            ).fetchone()
            if existing_reference is not None:
                if (
                    str(existing_reference["content_hash"]) != evidence.content_hash
                    or str(existing_reference["source_content_hash"])
                    != evidence.source_content_hash
                    or str(existing_reference["graph_release_id"] or "")
                    != str(graph_id or "")
                ):
                    raise RuntimeError("solution evidence source reference was reused")
                if existing_reference["status"] == "stale":
                    self._restore_matching_evidence(connection, evidence, str(existing_reference["evidence_version_id"]))
                return str(existing_reference["evidence_version_id"])
            existing_version = connection.execute(
                """
                SELECT content_hash, status FROM question_solution_evidence_versions
                WHERE evidence_version_id = ?
                """,
                (storage_version_id,),
            ).fetchone()
            if existing_version is not None:
                if str(existing_version["content_hash"]) != evidence.content_hash:
                    raise RuntimeError("solution evidence version collision")
                if existing_version["status"] == "stale":
                    self._restore_matching_evidence(connection, evidence, storage_version_id)
                return storage_version_id
            replacement = None
            if source in {"combined_model", "backfill"}:
                candidate = connection.execute(
                    """SELECT * FROM question_solution_evidence_versions WHERE question_id=?
                       AND status='proposed' AND source_kind IN ('combined_model','backfill')
                       AND decision_by IS NULL ORDER BY created_at DESC,rowid DESC LIMIT 1""",
                    (evidence.question_id,),
                ).fetchone()
                if candidate is not None and not _evidence_has_history_reference(
                        connection, candidate, self.data_root, replacing_criterion_id):
                    replacement = str(candidate["evidence_version_id"])
            connection.execute(
                """
                INSERT INTO question_solution_evidence_versions (
                    evidence_version_id, question_id, source_content_hash,
                    schema_version, content_hash, evidence_json, status,
                    source_kind, source_reference, created_by,
                    graph_release_id, evidence_semantic_version_id
                ) VALUES (?, ?, ?, ?, ?, ?, 'proposed', ?, ?, ?, ?, ?)
                """,
                (
                    storage_version_id,
                    evidence.question_id,
                    evidence.source_content_hash,
                    evidence.schema_version,
                    evidence.content_hash,
                    encode_stored_json(payload_json),
                    source,
                    reference,
                    actor,
                    graph_id,
                    json.loads(payload_json).get("version_id"),
                ),
            )
            if replacement is not None:
                for table in ("evidence_link_release_sources", "question_part_assessment_profiles"):
                    if connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone():
                        connection.execute(f'DELETE FROM "{table}" WHERE evidence_version_id=?', (replacement,))
                delete_own_links(connection, replacement)
                connection.execute("DELETE FROM question_solution_evidence_versions WHERE evidence_version_id=?", (replacement,))
            from question_bank.solution_evidence.knowledge_links import (
                project_embedded_links,
                refresh_question_scope_summary,
            )
            project_embedded_links(
                connection,
                evidence_version_id=storage_version_id,
                question_id=evidence.question_id,
                evidence_payload=stored_payload,
                default_release_id=graph_id,
            )
            refresh_question_scope_summary(connection, evidence.question_id)
        return storage_version_id

    def _restore_matching_evidence(self, connection, evidence: QuestionSolutionEvidence, version_id: str) -> None:
        from question_bank.solution_evidence.knowledge_links import refresh_question_scope_summary
        from question_bank.solution_evidence.part_assessments import current_inputs, source_alias

        question = current_inputs(self.db_path, [evidence.question_id], connection, data_root=self.data_root,
                                  load_failures={}).get(evidence.question_id)
        if question is None or source_alias(question, evidence.source_content_hash) is None:
            return
        changed = connection.execute(
            """
            UPDATE question_solution_evidence_versions
            SET status=CASE WHEN decision_by IS NULL THEN 'proposed' ELSE 'approved' END
            WHERE evidence_version_id=? AND status='stale'
              AND NOT EXISTS (SELECT 1 FROM training_criterion_versions c
                              WHERE c.version_id=? AND c.status IN ('rejected','superseded'))
            """,
            (version_id, version_id),
        ).rowcount
        if changed:
            refresh_question_scope_summary(connection, evidence.question_id, db_path=self.db_path, data_root=self.data_root)

    def adopt_editor_revision(
        self, evidence: QuestionSolutionEvidence, *, source_reference: str,
        graph_release_id: str | None, connection: Any,
    ) -> str:
        """Adopt teacher-confirmed detailed evidence and its score-free projection."""
        version = self.save(
            evidence, source_kind="teacher_manual", source_reference=source_reference,
            created_by="teacher", graph_release_id=graph_release_id, connection=connection,
        )
        head = connection.execute(
            "SELECT current_version_id,approved_version_id,revision FROM training_criterion_heads WHERE question_id=?",
            (evidence.question_id,),
        ).fetchone()
        if head and str(head["current_version_id"]) == version and str(head["approved_version_id"]) == version:
            return version
        from question_bank.solution_evidence.part_assessments import current_inputs
        from question_bank.training_criteria.versioning import (
            _event, _store_projection_for_decision, _version_from_profile,
        )
        question = current_inputs(
            self.db_path, [evidence.question_id], connection, data_root=self.data_root,
        ).get(evidence.question_id)
        if question is None:
            raise ValueError("题库原题无法读取，不能保存判定资料。")
        projection = _version_from_profile(question, {
            "evidence_version_id": version, "evidence": evidence.to_dict(),
            "evidence_source_hash": evidence.source_content_hash, "evidence_status": "approved",
            "source_kind": "teacher_manual", "source_reference": source_reference, "created_by": "teacher",
        }, verify_source=False)
        if projection["quality_status"] != "passed":
            raise ValueError("训练判定资料无效：" + "、".join(projection["quality_codes"]))
        self.record_review(connection, question_id=evidence.question_id, version_id=version,
                           status="approved", actor="teacher", reason="考试评分步骤中人工确认",
                           refresh_scope=False)
        _store_projection_for_decision(connection, projection)
        connection.execute(
            "UPDATE training_criterion_versions SET status='approved',decision_by='teacher',"
            "decision_note='考试评分步骤中人工确认',decided_at=datetime('now','localtime'),"
            "updated_at=datetime('now','localtime') WHERE version_id=?", (version,),
        )
        revision = int(head["revision"]) + 1 if head else 1
        connection.execute(
            "INSERT INTO training_criterion_heads "
            "(question_id,current_version_id,approved_version_id,current_source_hash,revision) VALUES (?,?,?,?,?) "
            "ON CONFLICT(question_id) DO UPDATE SET current_version_id=excluded.current_version_id,"
            "approved_version_id=excluded.approved_version_id,current_source_hash=excluded.current_source_hash,"
            "revision=excluded.revision,updated_at=datetime('now','localtime')",
            (evidence.question_id, version, version, evidence.source_content_hash, revision),
        )
        _event(connection, question_id=evidence.question_id, version_id=version,
               event_type="approved", actor_ref="teacher", reason="考试评分步骤中人工确认",
               from_status="proposed", to_status="approved", revision=revision)
        return version

    def record_review(
        self, connection, *, question_id: int, version_id: str, status: str,
        actor: str, reason: str, refresh_scope: bool = True,
    ) -> None:
        changed = connection.execute(
            """
            UPDATE question_solution_evidence_versions
            SET status=?, decision_by=?, decision_note=?, decided_at=datetime('now','localtime'),
                updated_at=datetime('now','localtime')
            WHERE question_id=? AND evidence_version_id=? AND status='proposed'
            """,
            (status, actor, reason, question_id, version_id),
        ).rowcount
        if changed and status == "approved":
            connection.execute(
                "UPDATE question_solution_evidence_versions SET status='superseded' "
                "WHERE question_id=? AND status='approved' AND evidence_version_id<>?",
                (question_id, version_id),
            )
        if changed and refresh_scope:
            from question_bank.solution_evidence.knowledge_links import refresh_question_scope_summary

            refresh_question_scope_summary(connection, question_id, db_path=self.db_path, data_root=self.data_root)

    def has_current(self, question_id: int, source_content_hash: str) -> bool:
        with connect(self.db_path) as connection:
            row = connection.execute(
                """
                SELECT 1 FROM question_solution_evidence_versions
                WHERE question_id = ? AND source_content_hash = ?
                  AND status IN ('proposed', 'approved')
                LIMIT 1
                """,
                (int(question_id), str(source_content_hash or "").strip().casefold()),
            ).fetchone()
        return row is not None

    def invalidate_source(
        self, question_id: int, *, compatible_hashes: Sequence[str], connection,
    ) -> bool:
        marks = ",".join("?" for _ in compatible_hashes)
        cursor = connection.execute(
            "UPDATE question_solution_evidence_versions SET status='stale' "
            "WHERE question_id=? AND status IN ('proposed','approved') "
            f"AND source_content_hash NOT IN ({marks})",
            (question_id, *compatible_hashes),
        )
        return cursor.rowcount > 0

    def latest(
        self,
        question_id: int,
        *,
        current_source_content_hash: str | None = None,
        compatible_source_hashes: Sequence[str] = (),
    ) -> dict[str, Any] | None:
        from question_bank.solution_evidence.part_assessments import reading
        with reading(self.db_path) as connection:
            row = connection.execute(
                """
                SELECT v.* FROM question_solution_evidence_versions v
                WHERE v.question_id = ?
                ORDER BY v.status='approved' DESC,v.created_at DESC,v.rowid DESC
                LIMIT 1
                """,
                (int(question_id),),
            ).fetchone()
        if row is None:
            return None
        evidence_payload = load_stored_json(row["evidence_json"])
        evidence_payload["whole_question_classification"] = (
            _classification_from_evidence_payload(evidence_payload)
        )
        return {
            "evidence_version_id": str(row["evidence_version_id"]),
            "question_id": int(row["question_id"]),
            "source_content_hash": str(row["source_content_hash"]),
            "content_hash": str(row["content_hash"]),
            "status": str(row["status"]),
            "needs_update": str(row["status"]) == "stale",
            "graph_release_id": str(row["graph_release_id"] or ""),
            "evidence": evidence_payload,
        }

    def historical_status(self, question_id: int) -> tuple[str, str] | None:
        from question_bank.solution_evidence.part_assessments import reading

        with reading(self.db_path) as connection:
            row = connection.execute(
                """
                SELECT v.evidence_version_id, CASE WHEN v.status = 'proposed' THEN c.status ELSE v.status END
                FROM question_solution_evidence_versions v
                LEFT JOIN training_criterion_versions c ON c.version_id = v.evidence_version_id
                WHERE v.question_id = ? AND (v.status IN ('stale', 'rejected', 'superseded')
                    OR (v.status = 'proposed' AND c.status IN ('rejected', 'superseded')))
                ORDER BY v.created_at DESC, v.rowid DESC LIMIT 1
                """,
                (question_id,),
            ).fetchone()
        return (str(row[0]), str(row[1])) if row else None

    def load_current(
        self,
        question_id: int,
        *,
        source_content_hash: str,
        resolver: FineTermResolver,
    ) -> QuestionSolutionEvidence | None:
        """Decode the current saved evidence for a projection-only retry.

        A tag or training-point retry must be able to reuse an already saved
        model result.  The database payload contains a read-only
        ``core_resolution`` decoration on links; remove that decoration before
        passing the payload back through the strict model contract.
        """

        from question_bank.solution_evidence.part_assessments import current_inputs, reading, source_alias

        with reading(self.db_path) as connection:
            inputs = current_inputs(self.db_path, [int(question_id)], connection, load_failures={})
            current = inputs.get(int(question_id))
            if current is not None and current.criterion_source_content_hash != source_content_hash:
                current = None
            row = next((item for item in current_evidence_rows(connection, [int(question_id)], all_versions=True)
                        if item["source_content_hash"] == source_content_hash
                        or (current is not None and source_alias(current, item["source_content_hash"]) is not None)), None)
        if row is None:
            return None
        payload = load_stored_json(row["evidence_json"])
        if not isinstance(payload, dict):
            return None
        clean_payload = _model_evidence_payload(payload)
        from question_bank.solution_evidence.contracts import (
            QuestionSolutionEvidence,
        )

        return QuestionSolutionEvidence.from_model_dict(
            clean_payload,
            question_id=int(question_id),
            source_content_hash=str(source_content_hash),
            resolver=resolver,
        )



class SolutionEvidenceProjectionWriter:
    """Resolve governed cores and persist one combined-model evidence draft."""

    def __init__(
        self,
        *,
        mapping_repository: FineTermResolver,
        evidence_repository: SolutionEvidenceRepository,
        taxonomy_governance: Any | None = None,
    ) -> None:
        self.mapping_repository = mapping_repository
        self.evidence_repository = evidence_repository
        self.taxonomy_governance = taxonomy_governance
        self._audit_lock = threading.Lock()
        self._audits: dict[tuple[str, int], dict[str, Any]] = {}

    def load_current(
        self,
        question: QuestionAnalysisInput,
    ) -> QuestionSolutionEvidence | None:
        """Load the evidence matching this exact analysis input."""

        from question_bank.training_criteria.analysis import (
            solution_evidence_source_content_hash,
        )

        return self.evidence_repository.load_current(
            question.question_id,
            source_content_hash=solution_evidence_source_content_hash(question),
            resolver=self.mapping_repository,
        )

    def prepare(
        self,
        question: QuestionAnalysisInput,
        payload: Mapping[str, Any],
        *,
        model_name: str,
        operation_id: str,
        objective_response_shape: str | None = None,
    ) -> QuestionSolutionEvidence:
        from question_bank.training_criteria.analysis import (
            solution_evidence_source_content_hash,
        )

        # 题型建议被采纳时由调用方传入真实作答形态，解除本地误判的客观约束。
        response_shape = str(
            objective_response_shape or question.objective_response_shape
        )
        normalization = normalize_model_solution_evidence(
            payload,
            question_id=question.question_id,
            question_type=question.question_type_group,
            taxonomy_contract=question.taxonomy_snapshot,
            question_type_confirmed=question.question_type_confirmed,
            expected_part_count=(
                len(question.explicit_part_labels)
                if question.explicit_part_labels
                else None
            ),
            objective_response_shape=response_shape,
            expected_answer=question.tagging_context.answer_text,
            expected_tasks=question.source_tasks,
        )
        normalized_payload: Mapping[str, Any] = normalization.payload
        additional_allowed: Sequence[str] = ()
        audit_key = (str(operation_id), question.question_id)
        with self._audit_lock:
            self._audits[audit_key] = {
                "normalization_notes": list(normalization.notes),
                "criteria_review_required": normalization.requires_review,
            }
        if self.taxonomy_governance is not None:
            convergence = converge_evidence_terms(
                normalized_payload,
                taxonomy_contract=question.taxonomy_snapshot,
                governance=self.taxonomy_governance,
                question_ref=str(question.question_id),
                model_name=model_name,
                operation_id=operation_id,
                persist_proposals=False,
            )
            normalized_payload = convergence.payload
            additional_allowed = convergence.canonical_term_ids
            with self._audit_lock:
                audit = dict(self._audits.get(audit_key) or {})
                audit.update(convergence.audit_dict())
                self._audits[audit_key] = audit
        evidence = QuestionSolutionEvidence.from_model_dict(
            normalized_payload,
            question_id=question.question_id,
            source_content_hash=solution_evidence_source_content_hash(question),
            resolver=self.mapping_repository,
        )
        validate_evidence_fine_terms(
            evidence,
            question.taxonomy_snapshot,
            additional_allowed_term_ids=additional_allowed,
        )
        return evidence

    def save_prepared(
        self, question: QuestionAnalysisInput, evidence: QuestionSolutionEvidence, *,
        model_name: str, operation_id: str,
    ) -> None:
        requested_graph_release_id = (
            question.taxonomy_snapshot.knowledge_graph_release_id
        )
        active_graph_release_id = ""
        if requested_graph_release_id:
            db_path = getattr(self.evidence_repository, "db_path", None)
            if db_path is not None:
                active_graph_release_id = active_release_id(Path(db_path)) or ""
        self.evidence_repository.save(
            evidence,
            source_kind="combined_model",
            source_reference=f"analysis:{operation_id}:{question.question_id}",
            created_by=f"model:{str(model_name or 'unknown').strip()}",
            graph_release_id=(
                requested_graph_release_id
                if requested_graph_release_id == active_graph_release_id
                else None
            ),
        )

    def write(
        self, question: QuestionAnalysisInput, payload: Mapping[str, Any], *,
        model_name: str, operation_id: str, objective_response_shape: str | None = None,
    ) -> QuestionSolutionEvidence:
        evidence = self.prepare(question, payload, model_name=model_name, operation_id=operation_id,
                                objective_response_shape=objective_response_shape)
        self.save_prepared(question, evidence, model_name=model_name, operation_id=operation_id)
        return evidence

    def criterion_review_required(
        self,
        operation_id: str,
        question_id: int,
    ) -> bool:
        with self._audit_lock:
            audit = self._audits.get((str(operation_id), int(question_id))) or {}
            return audit.get("criteria_review_required") is True

    def audit_summary(
        self,
        operation_id: str,
        question_ids: Sequence[int],
    ) -> dict[str, Any]:
        retrieval_misses: list[dict[str, Any]] = []
        proposals: list[dict[str, Any]] = []
        secondary_matches: list[dict[str, Any]] = []
        unresolved_links: list[dict[str, Any]] = []
        missing_link_points: list[dict[str, Any]] = []
        retrieval_question_ids: list[int] = []
        proposal_question_ids: list[int] = []
        with self._audit_lock:
            rows = [
                (
                    int(question_id),
                    self._audits.get((str(operation_id), int(question_id))),
                )
                for question_id in question_ids
            ]
        for question_id, audit in rows:
            if not isinstance(audit, Mapping):
                continue
            misses = [
                dict(item)
                for item in audit.get("retrieval_misses", [])
                if isinstance(item, Mapping)
            ]
            observed = [
                dict(item)
                for item in audit.get("proposals", [])
                if isinstance(item, Mapping)
            ]
            retrieval_misses.extend(misses)
            proposals.extend(observed)
            secondary_matches.extend(
                dict(item)
                for item in audit.get("secondary_matches", [])
                if isinstance(item, Mapping)
            )
            unresolved_links.extend(
                dict(item)
                for item in audit.get("unresolved_links", [])
                if isinstance(item, Mapping)
            )
            missing_link_points.extend(
                dict(item)
                for item in audit.get("missing_link_points", [])
                if isinstance(item, Mapping)
            )
            if misses:
                retrieval_question_ids.append(question_id)
            if observed:
                proposal_question_ids.append(question_id)
        return {
            "retrieval_misses": retrieval_misses,
            "proposals": proposals,
            "secondary_matches": secondary_matches,
            "unresolved_links": unresolved_links,
            "missing_link_points": missing_link_points,
            "retrieval_miss_question_ids": retrieval_question_ids,
            "proposal_question_ids": proposal_question_ids,
        }


def load_evidence_parts_for_tagging(
    db_path: Path,
    question_ids: Sequence[int],
    *,
    connection: Any = None,
) -> dict[int, list[dict[str, Any]]]:
    """Use the same saved evidence version as the question card."""

    ids = sorted({int(question_id) for question_id in question_ids if question_id})
    result: dict[int, list[dict[str, Any]]] = {qid: [] for qid in ids}
    if not ids:
        return result
    from question_bank.solution_evidence.part_assessments import reading

    with reading(Path(db_path), connection) as conn:
        rows = current_evidence_rows(conn, ids)
    for row in rows:
        try:
            payload = load_stored_json(row["evidence_json"] or "{}")
        except (TypeError, json.JSONDecodeError):
            continue
        if not isinstance(payload, Mapping):
            continue
        parts: list[dict[str, Any]] = []
        for part in payload.get("parts", []) or []:
            if not isinstance(part, Mapping):
                continue
            part_id = str(part.get("part_id") or "").strip()
            if not part_id:
                continue
            parts.append(
                {
                    "part_id": part_id,
                    "part_label": str(part.get("label") or "").strip(),
                    "evidence_point_ids": [
                        str(point.get("evidence_point_id") or "").strip()
                        for point in part.get("evidence_points", []) or []
                        if isinstance(point, Mapping)
                        and str(point.get("evidence_point_id") or "").strip()
                    ],
                }
            )
        result[int(row["question_id"])] = parts
    return result


def _source_kind(value: object) -> str:
    source = str(value or "").strip().casefold()
    if source not in {"builtin", "synthetic", "model", "teacher", "import"}:
        raise ValueError("mapping source_kind is invalid")
    return source


def _stable_key(value: object) -> str:
    key = _required_text(value, "stable_key").casefold()
    if not key.startswith(("kp_", "ki_", "sk_")):
        raise ValueError("stable_key is invalid")
    return key


def _hash_text(value: object, field_name: str) -> str:
    text = _required_text(value, field_name).casefold()
    if len(text) != 64 or any(ch not in "0123456789abcdef" for ch in text):
        raise ValueError(f"{field_name} is invalid")
    return text


def _required_text(value: object, field_name: str) -> str:
    text = str(value or "").strip()
    if not text:
        raise ValueError(f"{field_name} must not be empty")
    return text


def _require_active_identity(connection: Any, stable_key: str) -> None:
    row = connection.execute(
        "SELECT status FROM knowledge_tag_identities WHERE stable_key = ?",
        (stable_key,),
    ).fetchone()
    if row is None or str(row["status"]) != "active":
        raise ValueError("stable_key is not an active governed identity")


def _mapping_row(row: Any) -> dict[str, Any]:
    return {
        "mapping_id": str(row["mapping_id"]),
        "fine_term_id": str(row["fine_term_id"]),
        "stable_key": str(row["stable_key"]),
        "status": str(row["status"]),
        "source_kind": str(row["source_kind"]),
        "source_reference": str(row["source_reference"]),
        "revision": int(row["revision"]),
    }


def _mapping_event(
    connection: Any,
    *,
    mapping_id: str,
    event_type: str,
    from_status: str | None,
    to_status: str,
    actor_kind: str,
    actor_ref: str,
    reason: str,
    expected_revision: int,
    resulting_revision: int,
) -> None:
    connection.execute(
        """
        INSERT INTO fine_term_core_mapping_events (
            mapping_id, event_type, from_status, to_status,
            actor_kind, actor_ref, reason, expected_revision,
            resulting_revision
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            mapping_id,
            event_type,
            from_status,
            to_status,
            actor_kind,
            actor_ref,
            reason,
            int(expected_revision),
            int(resulting_revision),
        ),
    )




def _model_evidence_payload(payload: Mapping[str, Any]) -> dict[str, Any]:
    """Strip repository-only link resolution fields from a stored payload."""

    clean = json.loads(json.dumps(dict(payload), ensure_ascii=False))
    for key in ('whole_question_classification', 'source_content_hash', 'content_hash', 'version_id'):
        clean.pop(key, None)
    parts = clean.get("parts")
    if not isinstance(parts, list):
        return clean
    for part in parts:
        if not isinstance(part, dict):
            continue
        points = part.get("evidence_points")
        if not isinstance(points, list):
            continue
        for point in points:
            if not isinstance(point, dict):
                continue
            links = point.get("fine_term_links")
            if not isinstance(links, list):
                continue
            point["fine_term_links"] = [
                {
                    key: link.get(key)
                    for key in ("fine_term_id", "fine_term_name", "role")
                }
                for link in links
                if isinstance(link, Mapping)
            ]
    return clean


def _classification_from_evidence_payload(
    payload: Mapping[str, Any],
) -> dict[str, Any]:
    direct_terms: list[dict[str, str]] = []
    supporting_terms: list[dict[str, str]] = []
    role_resolved = {"direct": [], "supporting_prerequisite": []}
    role_ambiguous = {"direct": [], "supporting_prerequisite": []}
    role_unmapped = {"direct": [], "supporting_prerequisite": []}
    seen_terms = {"direct": set(), "supporting_prerequisite": set()}
    parts = payload.get("parts")
    if isinstance(parts, list):
        for part in parts:
            points = part.get("evidence_points") if isinstance(part, Mapping) else None
            if not isinstance(points, list):
                continue
            for point in points:
                links = point.get("fine_term_links") if isinstance(point, Mapping) else None
                if not isinstance(links, list):
                    continue
                for link in links:
                    if not isinstance(link, Mapping):
                        continue
                    role = str(link.get("role") or "")
                    if role not in seen_terms:
                        continue
                    term_id = str(link.get("fine_term_id") or "")
                    term_name = str(link.get("fine_term_name") or "")
                    signature = (term_id, term_name)
                    if signature not in seen_terms[role]:
                        seen_terms[role].add(signature)
                        (direct_terms if role == "direct" else supporting_terms).append(
                            {"fine_term_id": term_id, "fine_term_name": term_name}
                        )
                    resolution = link.get("core_resolution")
                    if not isinstance(resolution, Mapping):
                        continue
                    status = str(resolution.get("status") or "")
                    stable_keys = resolution.get("stable_keys")
                    keys = [str(item) for item in stable_keys] if isinstance(stable_keys, list) else []
                    if status == "resolved":
                        _append_unique(role_resolved[role], keys)
                    elif status == "ambiguous":
                        _append_unique(role_ambiguous[role], keys)
                    elif status == "unmapped":
                        _append_unique(role_unmapped[role], [term_id])
    resolved = list(role_resolved["direct"])
    _append_unique(resolved, role_resolved["supporting_prerequisite"])
    ambiguous = list(role_ambiguous["direct"])
    _append_unique(ambiguous, role_ambiguous["supporting_prerequisite"])
    unmapped = list(role_unmapped["direct"])
    _append_unique(unmapped, role_unmapped["supporting_prerequisite"])
    return {
        "direct_fine_terms": direct_terms,
        "supporting_prerequisite_fine_terms": supporting_terms,
        "direct_resolved_core_node_ids": role_resolved["direct"],
        "supporting_resolved_core_node_ids": role_resolved["supporting_prerequisite"],
        "direct_ambiguous_core_node_ids": role_ambiguous["direct"],
        "supporting_ambiguous_core_node_ids": role_ambiguous["supporting_prerequisite"],
        "direct_unmapped_fine_term_ids": role_unmapped["direct"],
        "supporting_unmapped_fine_term_ids": role_unmapped["supporting_prerequisite"],
        "resolved_core_node_ids": resolved,
        "ambiguous_core_node_ids": ambiguous,
        "unmapped_fine_term_ids": unmapped,
    }


def _append_unique(target: list[str], values: Sequence[str]) -> None:
    seen = set(target)
    for value in values:
        if value and value not in seen:
            seen.add(value)
            target.append(value)


__all__ = [
    "FineTermCoreMappingRepository",
    "SolutionEvidenceProjectionWriter",
    "SolutionEvidenceRepository",
]
