"""Build a lesson source and track its exam results."""
from __future__ import annotations

import json
from pathlib import Path

from backend.class_analysis import ClassAnalysisStateStore
from integration.data_generation import (
    data_versions,
    file_state,
    grading_read_token,
    question_bank_read_token,
)

from .classroom_results import prior_exam


def source_version(db, session_id, reports_dir, bank_path=None):
    versions = data_versions(db.db_path)
    external = getattr(getattr(db, "_database", db), "_external_connection", None)
    if versions and versions.get("mastery-tracking") == 1 and external is None:
        previous = prior_exam(db, session_id) or {}
        prior_id = previous.get("id")
        grading = ["exam-results", str(Path(db.db_path).resolve()), session_id,
                   versions.get(f"mastery-session:{session_id}", 0),
                   prior_id, versions.get(f"mastery-session:{prior_id}", 0),
                   versions.get("mastery-global", 0)]  # Current class membership comes from the roster.
    else:
        grading = grading_read_token(db)
    analysis_path = ClassAnalysisStateStore(reports_dir)._path(session_id)
    # Saved lesson revisions use logical versions, independent of the local file ID.
    bank = question_bank_read_token(bank_path, include_file_identity=False)
    return json.loads(json.dumps([grading, file_state(analysis_path), bank, "classroom-v8"], default=str))


def build(db, *, session_id, class_name, reports_dir, data_root, bank_path,
          saved_deck=None, saved_plan=None, version=None):
    """Returns (meta, deck, contents). A score sync reuses the saved materials."""
    from .deck import build_source_deck
    return build_source_deck(db, session_id=session_id, class_name=class_name,
                           reports_dir=reports_dir, data_root=data_root, bank_path=bank_path,
                           saved_deck=saved_deck, saved_plan=saved_plan, version=version)
