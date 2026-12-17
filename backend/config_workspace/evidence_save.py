from __future__ import annotations

import copy
import json
import sqlite3
import uuid
from collections.abc import Mapping
from contextlib import nullcontext
from dataclasses import asdict
from pathlib import Path
from typing import Any

from backend.file_access import ControlledFileForbidden, resolve_controlled_path
from backend.config_workspace.atomic import evidence_database_transaction, remove_exact_files
from backend.config_workspace.editor import (
    ReplaceQuestionStructureCommand, apply_config_editor_changes, editor_part_ids, validate_config_editor_candidate,
)
from backend.config_workspace.evidence_edits import (
    decode_evidence, invalid_evidence, prepare_evidence_edit,
)
from backend.config_workspace.secure_fs import SecureRootFilesystem
from backend.jobs.store import JobStore
from question_bank.atomic_files import write_json_atomic
from question_bank.database.schema import connect
from question_bank.solution_evidence.evidence_snapshot import (
    annotate_rubric_payload, load_snapshot, snapshot_path, stage_snapshot_publication,
    validate_rubric_evidence_coverage,
)
from question_bank.solution_evidence.knowledge_links import replace_point_links, refresh_question_scope_summary
from question_bank.solution_evidence.link_storage import delete_own_links
from question_bank.solution_evidence.part_assessments import reading
from question_bank.solution_evidence.repository import SolutionEvidenceRepository


def sync_commands(commands: tuple[Any, ...]) -> tuple[ReplaceQuestionStructureCommand, ...]:
    return tuple(command for command in commands
                 if isinstance(command, ReplaceQuestionStructureCommand) and command.sync_evidence is not None)


def _assert_ungraded(db: Any, session_id: int, question_ids: set[str]) -> None:
    from backend.question_id_contract import canonical_parent_id
    if any(canonical_parent_id(lock["question_id"]) in question_ids
           for lock in db.reviews.list_teacher_score_locks(session_id)):
        raise invalid_evidence("本题已有教师最终分，不能再改写题库判定点；原成绩和教师最终分保持不变。")
    for result in db.results.get_session_results(session_id, include_raw_json=False):
        for detail in db.results.get_result_details(int(result["result_id"])):
            if canonical_parent_id(detail["question_id"]) in question_ids:
                raise invalid_evidence("本题已经有批改结果，不能再改写题库判定点；原成绩和教师最终分保持不变。")


def _save_bank_plans(
    bank_db_path: Path, plans: list[dict[str, Any]], *, connection: sqlite3.Connection | None = None,
) -> None:
    from backend.config_workspace.publish import ConfigRevisionConflict
    from question_bank.services.question_write_service import refresh_derived_ownership_tags

    repository = SolutionEvidenceRepository(bank_db_path)
    with (connect(bank_db_path, projection_write_kind="materials") if connection is None else nullcontext(connection)) as conn:
        if connection is None:
            conn.execute("BEGIN IMMEDIATE")
        for plan in plans:
            if plan["version_id"] != plan["expected_version"] and _bank_plan_committed(conn, plan):
                continue
            latest = conn.execute(
                "SELECT evidence_version_id FROM question_solution_evidence_versions WHERE question_id=? "
                "AND status IN ('approved','proposed') ORDER BY status='approved' DESC,created_at DESC,rowid DESC LIMIT 1",
                (plan["question_id"],),
            ).fetchone()
            if latest is None or str(latest[0]) not in {plan["expected_version"], plan["version_id"]}:
                raise ConfigRevisionConflict("题库判定版本已变化，请重新打开评分步骤。")
            existing = conn.execute(
                "SELECT evidence_version_id FROM question_solution_evidence_versions "
                "WHERE question_id=? AND source_kind='teacher_manual' AND source_reference=?",
                (plan["question_id"], plan["source_reference"]),
            ).fetchone()
            if existing is not None and str(existing[0]) != plan["version_id"]:
                raise invalid_evidence("这次保存编号已经用于其他内容，请重新打开步骤编辑器。")
            if plan["version_id"] == plan["expected_version"]:
                continue
            evidence = decode_evidence(plan["evidence"])
            version = repository.adopt_editor_revision(
                evidence, source_reference=plan["source_reference"],
                graph_release_id=plan["graph_release_id"] or None, connection=conn,
            )
            if version != plan["version_id"]:
                raise RuntimeError("teacher evidence storage version differs")
            if plan["graph_release_id"]:
                parts = {point["evidence_point_id"]: part["part_id"]
                         for part in plan["evidence"]["parts"] for point in part["evidence_points"]}
                delete_own_links(conn, version, source_kind="migrated_from_embedded")
                replace_point_links(
                    conn, evidence_version_id=version, question_id=plan["question_id"],
                    graph_release_id=plan["graph_release_id"], source_kind="teacher",
                    source_reference=plan["source_reference"], refresh_projections=False,
                    points=[{"part_id": parts[pid], "evidence_point_id": pid, "links": links}
                            for pid, links in plan["links"].items()],
                )
            refresh_question_scope_summary(conn, plan["question_id"])
            refresh_derived_ownership_tags(conn, plan["question_id"])


def _bank_plan_committed(conn: sqlite3.Connection, plan: Mapping[str, Any]) -> bool:
    if plan["version_id"] == plan["expected_version"]:
        return True
    return conn.execute(
        """
        SELECT 1 FROM question_solution_evidence_versions
        WHERE question_id=? AND evidence_version_id=? AND source_kind='teacher_manual'
          AND source_reference=? AND decision_by='teacher'
        """,
        (plan["question_id"], plan["version_id"], plan["source_reference"]),
    ).fetchone() is not None


def _receipt_bound(
    session: Mapping[str, Any], receipt: Mapping[str, Any], upload_config_dir: Path,
) -> bool:
    publication = receipt.get("publication")
    if not publication:
        return False
    root = upload_config_dir.parent.parent
    try:
        return all(
            session.get(key) and resolve_controlled_path(
                session[key], root=upload_config_dir, data_root=root,
            ) == resolve_controlled_path(publication[key], root=upload_config_dir, data_root=root)
            for key in ("rubric_path", "answer_key_path")
        )
    except (ControlledFileForbidden, KeyError, TypeError):
        return False


def _receipt_bank_matches(receipt: Mapping[str, Any], bank_db_path: Path, upload_config_dir: Path) -> bool:
    saved_path = receipt.get("bank_db_path")
    current = bank_db_path.resolve()
    if saved_path == str(current):
        return True
    root = upload_config_dir.parent.parent
    try:
        return bool(saved_path) and resolve_controlled_path(saved_path, root=root, data_root=root) == current
    except ControlledFileForbidden:
        return False


def _read_receipt(path: Path) -> dict[str, Any] | None:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None


def _bank_saved(bank_db_path: Path, receipt: Mapping[str, Any]) -> bool:
    if receipt.get("bank_saved"):
        return True
    if not bank_db_path.is_file():
        return False
    with reading(bank_db_path) as conn:
        return all(_bank_plan_committed(conn, plan) for plan in receipt["plans"])


def evidence_editor_save_status(
    upload_config_dir: Path, session: Mapping[str, Any], operation_id: str, bank_db_path: Path,
) -> dict[str, Any]:
    receipt = _read_receipt(upload_config_dir / f"evidence-edit-{session['id']}-{operation_id}.json")
    if receipt is None or not _receipt_bank_matches(receipt, bank_db_path, upload_config_dir):
        return {"bank_saved": False, "config_saved": False}
    bound = bool(receipt.get("completed")) or _receipt_bound(session, receipt, upload_config_dir)
    original = receipt["request"]
    edits = []
    for stored_edit in original["edits"]:
        edit = {key: value for key, value in stored_edit.items() if value is not None}
        if edit.pop("answer_only_max_score_provided", False):
            edit["answer_only_max_score"] = stored_edit["answer_only_max_score"]
        edits.append(edit)
    return {
        "bank_saved": bound or _bank_saved(bank_db_path, receipt),
        "config_saved": bound,
        "request": {**original, "edits": edits},
    }


def _snapshot_staged(
    upload_config_dir: Path, session_id: int,
    versions: dict[str, str], operations: dict[str, str],
) -> bool:
    try:
        payload = json.loads(snapshot_path(upload_config_dir, session_id).read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return False
    return any(
        item.get("versions") == versions and item.get("operations") == operations
        for item in payload.get("editor_publications", [])
    )


def _prepare_publication(upload_config_dir: Path, receipt: dict[str, Any]) -> dict[str, str]:
    from backend.config_workspace.publish import publish_generated_config
    from backend.question_id_contract import canonicalize_grading_config_payload
    expected = canonicalize_grading_config_payload(receipt["candidate"])
    paths = {key: upload_config_dir / f"{section}_editor-{receipt['token']}.json"
             for key, section in (("rubric_path", "rubric"), ("answer_key_path", "answer_key"))}
    for key, path in paths.items():
        if path.is_file() and json.loads(path.read_text(encoding="utf-8")) != expected[key.removesuffix("_path")]:
            raise invalid_evidence("本次准备的评分依据发生变化，请保留保存编号并重新打开考试。")
    if not all(path.is_file() for path in paths.values()):
        for path in paths.values():
            path.unlink(missing_ok=True)
        publication = publish_generated_config(
            upload_config_dir, receipt["candidate"], token=receipt["token"], preserve_scores=True,
            allow_unknown_scores=receipt["candidate"]["rubric"].get("import_score_version") == 2,
        )
        return {"rubric_path": str(publication.rubric_path), "answer_key_path": str(publication.answer_key_path)}
    return {key: str(path) for key, path in paths.items()}


def _publish_synced_answers(
    db: Any, upload_dir: Path, bank_path: Path, session_id: int, current: Any,
    receipt_path: Path, receipt: dict[str, Any], job_store: JobStore | None,
) -> tuple[Any, bool, bool]:
    from backend.config_workspace.publish import ConfigRevisionConflict, load_editor_config
    from backend.question_id_contract import canonical_parent_id
    from question_bank.services.question_projection import read_model_write_batch

    plans = receipt["plans"]
    question_ids = {plan["question_ref"] for plan in plans}
    store = job_store if job_store is not None else JobStore(db.db_path)
    needs_refresh = editor_part_ids(current.payload) != editor_part_ids(receipt["candidate"])
    publication: dict[str, str] = {}
    staged = False
    committed = False
    path = snapshot_path(upload_dir, session_id)
    previous_bytes = b""
    try:
        publication = _prepare_publication(upload_dir, receipt)
        receipt["publication"] = {key: Path(value).name for key, value in publication.items()}
        write_json_atomic(receipt_path, receipt)
        # The joint transaction bypasses the usual bank writer. Refresh the
        # processing list only after both databases have released their locks.
        with (read_model_write_batch(bank_path, bank_path.parent.parent),
              evidence_database_transaction(bank_path, Path(db.db_path)) as connection):
            locked_ids = connection.execute(
                "SELECT question_id FROM grading.teacher_score_locks WHERE session_id = ?", (session_id,),
            )
            if any(canonical_parent_id(row[0]) in question_ids for row in locked_ids):
                raise invalid_evidence("本题已有教师最终分，不能再同步题库答案。")
            graded_ids = connection.execute(
                "SELECT d.question_id FROM grading.session_details d "
                "JOIN grading.session_results r ON d.result_id = r.id WHERE r.session_id = ?", (session_id,),
            )
            if any(canonical_parent_id(row[0]) in question_ids for row in graded_ids):
                raise invalid_evidence("本题已经有批改结果，不能再同步题库答案。")
            _save_bank_plans(bank_path, plans, connection=connection)
            bound = store.update_session_config_if_idle(
                session_id, **publication,
                expected_rubric_path=str(current.session.get("rubric_path") or ""),
                expected_answer_key_path=str(current.session.get("answer_key_path") or ""),
                preserve_question_bank_sync=True, invalidate_template=needs_refresh, connection=connection,
            )
            if not bound:
                raise ConfigRevisionConflict("config binding changed")
            previous_bytes = path.read_bytes()
            staged = True
            stage_snapshot_publication(
                upload_dir, session_id, Path(db.db_path),
                previous=receipt["old_snapshot"], candidate=receipt["snapshot"],
                versions={plan["question_ref"]: plan["version_id"] for plan in plans},
                operations={plan["question_ref"]: plan["operation_id"] for plan in plans},
            )
            connection.commit()
            committed = True
    except BaseException:
        if not committed:
            if staged and path.read_bytes() != previous_bytes:
                SecureRootFilesystem(upload_dir).atomic_write_bytes(path, previous_bytes)
            remove_exact_files((receipt_path, *(Path(value) for value in publication.values())))
        raise

    receipt["completed"] = True
    try:
        write_json_atomic(receipt_path, receipt)
    except OSError:
        # The committed binding is the recovery record if the response receipt cannot be updated.
        pass
    return load_editor_config(db, session_id), True, needs_refresh


def save_evidence_editor_config(
    db: Any, upload_config_dir: Path, *, session_id: int, expected_revision: str,
    edits: tuple[Any, ...], commands: tuple[Any, ...], job_store: Any, bank_db_path: Path | None,
) -> tuple[Any, bool, bool]:
    from backend.config_workspace.publish import (
        ConfigRevisionConflict, _require_revision, load_editor_config,
    )

    synced = sync_commands(commands)
    operations = [command.sync_evidence.operation_id for command in synced]
    if len(set(operations)) != len(operations) or len({c.question_id for c in commands}) != len(commands):
        raise invalid_evidence("每道题只能提交一次结构修改，每次同步必须使用独立的保存编号。")
    if bank_db_path is None or not Path(bank_db_path).is_file():
        raise invalid_evidence("题库暂不可用，本次没有修改考试评分依据。")
    bank_db_path = Path(bank_db_path).resolve()
    receipt_path = upload_config_dir / f"evidence-edit-{session_id}-{operations[0]}.json"
    command_payload = [asdict(command) for command in commands]
    for command in command_payload:
        for part in command.get("parts", ()):
            if part.get("answer_update") is None:
                part.pop("answer_update", None)
    # Keep existing recovery receipts byte-for-field compatible for ordinary edits.
    edit_payload = [asdict(edit) for edit in edits]
    for entry in edit_payload:
        if not entry.get("suggested_score"):
            entry.pop("suggested_score", None)
    request = json.loads(json.dumps({"revision": expected_revision,
        "edits": edit_payload, "commands": command_payload}))
    current = load_editor_config(db, session_id)
    receipt = _read_receipt(receipt_path)
    if receipt is not None:
        if receipt["request"] != request or not _receipt_bank_matches(receipt, bank_db_path, upload_config_dir):
            raise invalid_evidence("这次保存编号已经用于其他内容，请重新打开步骤编辑器。")
        if receipt.get("completed"):
            return current, True, False
        if _receipt_bound(current.session, receipt, upload_config_dir):
            receipt["completed"] = True
            write_json_atomic(receipt_path, receipt)
            return current, True, False
        _require_revision(expected_revision, current)
    else:
        _require_revision(expected_revision, current)
        if not current.configured:
            raise invalid_evidence("当前考试还没有可编辑的评分依据。")
        snapshot = load_snapshot(upload_config_dir, session_id)
        if snapshot is None:
            raise invalid_evidence("当前考试没有保存题库判定快照。")
        base = copy.deepcopy(current.payload)
        annotate_rubric_payload(base["rubric"], snapshot, session_id, answer_key=base.get("answer_key"))
        candidate = apply_config_editor_changes(base, edits=edits, commands=commands)
        next_snapshot = copy.deepcopy(snapshot)
        row_edits = {edit.row_id: edit for edit in edits}
        plans = [prepare_evidence_edit(base, candidate, next_snapshot, command, session_id, bank_db_path, row_edits)
                 for command in synced]
        if len({plan["question_id"] for plan in plans}) != len(plans):
            raise invalid_evidence("同一次保存不能同时改写同一道题库题的多处考试引用。")
        if validate_rubric_evidence_coverage(candidate["rubric"], next_snapshot):
            raise invalid_evidence("评分步骤与新的题库判定点没有完整对应，本次没有修改考试。")
        allow_unknown = candidate["rubric"].get("import_score_version") == 2
        validate_config_editor_candidate(candidate, allow_unknown_scores=allow_unknown)
        root = upload_config_dir.parent.parent.resolve()
        bank_reference = bank_db_path.relative_to(root).as_posix() if bank_db_path.is_relative_to(root) else str(bank_db_path)
        receipt = {"request": request, "bank_db_path": bank_reference, "token": uuid.uuid4().hex,
                   "plans": plans, "candidate": candidate, "old_snapshot": snapshot,
                   "snapshot": next_snapshot, "completed": False}
        if any(part.answer_update is not None for command in synced for part in command.parts):
            receipt["atomic_answers"] = True
        write_json_atomic(receipt_path, receipt)
    if receipt.get("atomic_answers"):
        return _publish_synced_answers(
            db, upload_config_dir, bank_db_path, session_id, current, receipt_path, receipt, job_store,
        )
    _assert_ungraded(db, session_id, {command.question_id for command in synced})
    if job_store is not None:
        job_store.assert_config_session_idle(session_id)
    publication = _prepare_publication(upload_config_dir, receipt)
    if not receipt.get("publication"):
        receipt["publication"] = {key: Path(path).name for key, path in publication.items()}
        write_json_atomic(receipt_path, receipt)
    if not receipt.get("bank_saved"):
        _save_bank_plans(bank_db_path, receipt["plans"])
        receipt["bank_saved"] = True
        write_json_atomic(receipt_path, receipt)
    versions = {plan["question_ref"]: plan["version_id"] for plan in receipt["plans"]}
    operations = {plan["question_ref"]: plan["operation_id"] for plan in receipt["plans"]}
    if not _snapshot_staged(upload_config_dir, session_id, versions, operations):
        stage_snapshot_publication(
            upload_config_dir, session_id, Path(db.db_path),
            previous=receipt["old_snapshot"], candidate=receipt["snapshot"],
            versions=versions, operations=operations,
        )
    bind = job_store.update_session_config_if_idle if job_store is not None else db.sessions.publish_grading_session_config
    bound = bind(
        session_id, **publication,
        expected_rubric_path=str(current.session.get("rubric_path") or ""),
        expected_answer_key_path=str(current.session.get("answer_key_path") or ""),
        preserve_question_bank_sync=True,
    )
    if not bound:
        raise ConfigRevisionConflict("config binding changed")
    receipt["completed"] = True
    write_json_atomic(receipt_path, receipt)
    return load_editor_config(db, session_id), True, True
