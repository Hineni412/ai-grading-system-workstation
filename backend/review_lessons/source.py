"""Build a saved, scoped lesson source deck and fingerprint its inputs."""
from __future__ import annotations

import json
from pathlib import Path

from backend.class_analysis import ClassAnalysisStateStore
from integration.data_generation import data_versions, file_state, grading_read_token, question_bank_read_token


def source_version(db, reports_dir, data_root, bank_path, session_id):
    session = db.sessions.get_grading_session(session_id) or {}
    state = ClassAnalysisStateStore(reports_dir)
    from path_manager import resolve_stored_file_path
    from question_bank.solution_evidence.evidence_snapshot import snapshot_path
    paths = [state._path(session_id), Path(data_root) / "config/uploaded/config_sources" / f"session-{session_id}" / "active.json",
             snapshot_path(Path(data_root) / "config/uploaded", session_id)]
    for key in ("rubric_path", "answer_key_path"):
        if session.get(key):
            paths.append(resolve_stored_file_path(session[key], data_root=Path(data_root)))
    versions = data_versions(db.db_path)
    external = getattr(getattr(db, "_database", db), "_external_connection", None)
    if versions and versions.get("mastery-tracking") == 1 and external is None:
        # Reuse the existing session counters, including score locks, result
        # details and answer regions. Roster/settings changes remain global.
        grading_version = (str(Path(db.db_path).resolve()),
            f"mastery-session:{session_id}:{versions.get(f'mastery-session:{session_id}', 0)}",
            f"mastery-global:{versions.get('mastery-global', 0)}")
    else:
        grading_version = grading_read_token(db)
    return json.loads(json.dumps([grading_version, question_bank_read_token(bank_path, "materials"),
                                 [file_state(path) for path in paths]], default=str))


def build(db, *, session_id, class_name, reports_dir, data_root, bank_path):
    """Returns (meta, deck, contents) for LessonStore.create/propose_refresh."""
    from .deck import build_source_deck
    return build_source_deck(db, session_id=session_id, class_name=class_name,
                           reports_dir=reports_dir, data_root=data_root, bank_path=bank_path)
