from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend.api.app import create_app
from backend.repositories.students import StudentRecord
from question_bank.database.schema import initialize_database
from tests.api_e2e.harness import (
    ApiE2EHarness,
    E2EControls,
    SyntheticOCR,
    build_job_manager,
    build_paths,
    install_dependency_overrides,
)
from backend.repositories.grading_database import open_grading_repositories


@pytest.fixture
def api_e2e(tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch):
    import path_manager
    # Keep tmp_path's connection teardown; PDF page paths need a short root on Windows.
    test_root = tmp_path_factory.mktemp("api")
    paths = build_paths(test_root)
    monkeypatch.setattr(path_manager.get_path_manager(), "_project_root", test_root)
    monkeypatch.setattr(path_manager.get_path_manager(), "_data_root", paths.data_root)
    db = open_grading_repositories(paths.db_path)
    db.initialize()
    initialize_database(paths.qb_db_path)
    db.students.upsert_students(
        [
            StudentRecord("SYN-001", "Synthetic Student A", "Synthetic Class"),
            StudentRecord("SYN-002", "Synthetic Student B", "Synthetic Class"),
        ]
    )
    controls = E2EControls()
    monkeypatch.setattr("backend.document_parsing.local_ocr.get_local_ocr", SyntheticOCR)
    manager = build_job_manager(paths, controls=controls)
    try:
        app = create_app(path_manager=paths)
        install_dependency_overrides(app, db=db, manager=manager, paths=paths)
        with TestClient(app) as client:
            yield ApiE2EHarness(client, db, manager, paths, controls)
    finally:
        manager.shutdown()


@pytest.fixture
def prepared_session_id(api_e2e: ApiE2EHarness) -> int:
    return api_e2e.create_configured_session()


@pytest.fixture
def scanned_session_id(
    api_e2e: ApiE2EHarness,
    prepared_session_id: int,
) -> int:
    submitted = api_e2e.client.post(
        f"/api/sessions/{prepared_session_id}/scan/analyze",
        json={"enhance_images": False},
    )
    assert submitted.status_code == 202
    job = api_e2e.poll_job(submitted.json()["id"], "succeeded")
    assert job["result"]["summary"] == {
        "auto_matched": 2,
        "issues": 0,
        "absent_candidates": 0,
        "total_pages": 4,
    }
    return prepared_session_id
