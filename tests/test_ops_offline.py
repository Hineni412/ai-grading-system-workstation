from __future__ import annotations
from pathlib import Path
from backend.files.data_transfer_service import build_export_manifest, default_export_sources
import sqlite3
import zipfile

from types import SimpleNamespace
import pytest
from backend.ops.jobs import create_safety_backup
from backend.ops.journal import OpsOperationJournal, OpsOperationManifest
from backend.ops.offline import apply_pending_operation
from backend.schema_migrations import ensure_schema_current


def data_transfer_service__write(path: Path, content: str = "x") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


def data_transfer_service__arc_names(paths) -> set[str]:
    return {entry.arc_name for entry in paths}


def test_lean_export_skips_regenerable_and_historical_heavy_data(
    tmp_path: Path,
    monkeypatch,
) -> None:
    project_root = tmp_path / "project"
    data_root = project_root / "user_data"

    data_transfer_service__write(project_root / "config" / "app.json")
    data_transfer_service__write(data_root / "databases" / "grading_system.db")
    data_transfer_service__write(data_root / "config" / "api_profiles.json")
    data_transfer_service__write(data_root / "templates" / "session_1" / "front_template.png")
    data_transfer_service__write(data_root / "templates" / "session_1" / "template_source_full_class.pdf")
    data_transfer_service__write(data_root / "question_bank" / "raw_papers" / "paper.docx")
    data_transfer_service__write(data_root / "question_bank" / "rich_content" / "question.json")
    data_transfer_service__write(data_root / "question_bank" / "extracted_images" / "page.png")
    data_transfer_service__write(data_root / "annotated" / "session_1" / "marked.jpg")
    data_transfer_service__write(data_root / "reports" / "report.pdf")
    data_transfer_service__write(data_root / "backups" / "backup.zip")
    data_transfer_service__write(data_root / "outputs" / "comparison" / "image.jpg")

    entries = build_export_manifest(
        default_export_sources(project_root, data_root), scope="lean"
    )
    arc_names = data_transfer_service__arc_names(entries)

    assert "config/app.json" in arc_names
    assert "user_data/databases/grading_system.db" in arc_names
    assert "user_data/config/api_profiles.json" not in arc_names
    assert "user_data/templates/session_1/front_template.png" in arc_names
    assert "user_data/question_bank/raw_papers/paper.docx" in arc_names
    assert "user_data/question_bank/rich_content/question.json" in arc_names
    assert (
        "user_data/templates/session_1/template_source_full_class.pdf" not in arc_names
    )
    assert "user_data/question_bank/extracted_images/page.png" not in arc_names
    assert "user_data/annotated/session_1/marked.jpg" not in arc_names
    assert "user_data/reports/report.pdf" not in arc_names
    assert "user_data/backups/backup.zip" not in arc_names
    assert "user_data/outputs/comparison/image.jpg" not in arc_names
    import json
    from backend.ops.incremental import prepare_page_archive_entries
    data_transfer_service__write(data_root / "exams/session_1/page.jpg")
    data_transfer_service__write(data_root / "exams/session_1/_pdf_pages/source/page_001.jpg")
    data_transfer_service__write(data_root / "exams/session_2/_pdf_pages/source/page_001.jpg")
    data_transfer_service__write(data_root / "exams/session_1/page_archive_receipt.json", json.dumps({
        "version": 1, "state": "archived", "files": [
            {"path": "exams/session_1/page.jpg"}, {"path": "exams/session_1/_pdf_pages/source/page_001.jpg"}]}))
    data_transfer_service__write(data_root / "exams/session_2/page_archive_receipt.json", json.dumps({
        "version": 1, "state": "archived", "files": [{"path": "exams/session_2/_pdf_pages/source/page_001.jpg"}]}))
    entries = prepare_page_archive_entries(build_export_manifest(default_export_sources(project_root, data_root), scope="lean"), tmp_path / "staging")
    by_name = {entry.arc_name: entry for entry in entries}
    kept = by_name["user_data/exams/session_1/page_archive_receipt.json"]
    assert json.loads(kept.source_path.read_text(encoding="utf-8"))["files"] == [{"path": "exams/session_1/page.jpg"}]
    assert "user_data/exams/session_2/page_archive_receipt.json" not in by_name

    # V2 receipts are selected by the physical archive member, not the
    # logical PNG that no longer exists in the business directory.
    data_transfer_service__write(data_root / "exams/session_3/card.archive.jpg")
    data_transfer_service__write(data_root / "exams/session_3/page_archive_receipt.json", json.dumps({
        "version": 2, "state": "archived", "files": [
            {"path": "exams/session_3/card.png", "archive_path": "exams/session_3/card.archive.jpg"}]}))
    entries = prepare_page_archive_entries(build_export_manifest(default_export_sources(project_root, data_root), scope="lean"), tmp_path / "staging")
    by_name = {entry.arc_name: entry for entry in entries}
    kept3 = by_name["user_data/exams/session_3/page_archive_receipt.json"]
    assert json.loads(kept3.source_path.read_text(encoding="utf-8"))["files"] == [
        {"path": "exams/session_3/card.png", "archive_path": "exams/session_3/card.archive.jpg"}]

    # Private portable snapshots require an explicit credentials choice. A
    # custom source filename must still land at the portable configuration path.
    from tools.package_release import copy_private_data
    profile = data_transfer_service__write(tmp_path / "TEST-config" / "custom.json", "TEST-private-config")
    taxonomy = data_transfer_service__write(tmp_path / "TEST-config" / "taxonomy_state_v2.json", "TEST-taxonomy")
    monkeypatch.setenv("AI_GRADING_API_PROFILES_PATH", str(profile))
    monkeypatch.setenv("AI_GRADING_TAXONOMY_STATE_PATH", str(taxonomy))
    without_key, private = tmp_path / "TEST-no-key", tmp_path / "TEST-private"
    without_key.mkdir()
    private.mkdir()
    copy_private_data(project_root, without_key, include_api=False, data_dir=data_root)
    copy_private_data(project_root, private, include_api=True, data_dir=data_root)
    assert not (without_key / "user_data/config/api_profiles.json").exists()
    assert (private / "user_data/config/api_profiles.json").read_text(encoding="utf-8") == "TEST-private-config"
    assert (private / "user_data/config/taxonomy_state_v2.json").read_text(encoding="utf-8") == "TEST-taxonomy"
    assert (private / "user_data/databases/grading_system.db").read_text(encoding="utf-8") == "x"
    assert profile.read_text(encoding="utf-8") == "TEST-private-config"
    from path_manager import resolve_stored_file_path
    from question_bank.services.asset_path_service import resolve_question_bank_asset_path
    old_paper = data_root / "question_bank/raw_papers/paper.docx"
    relocated = resolve_stored_file_path(
        old_paper,
        data_root=private / "user_data", project_root=private)
    assert relocated == private / "user_data/question_bank/raw_papers/paper.docx"
    assert resolve_question_bank_asset_path(old_paper, data_root=private / "user_data") == relocated


    # The storage panel cleans whole categories through the real API.
    # Core data, paid report text and protected files survive; a busy job refuses.
    from fastapi.testclient import TestClient
    from backend.api.app import create_app
    from backend.api.dependencies import (
        get_data_root, get_grading_db, get_job_manager, get_ops_self_check_service,
        get_ops_write_service, get_review_application_service, get_scan_grading_workspace,
    )
    cleanup_root = tmp_path / "TEST-storage-cleanup" / "user_data"
    cleanup_paths = SimpleNamespace(data_root=cleanup_root, ops_state_dir=cleanup_root / "runtime_state/ops",
                                    backups_dir=cleanup_root / "backups")
    core = data_transfer_service__write(cleanup_root / "databases/grading_system.db", "TEST-score-locks")
    paid = data_transfer_service__write(cleanup_root / "reports/.personal_reports/TEST.json", "TEST-paid-report")
    cached = data_transfer_service__write(cleanup_root / "cache/TEST-cache.entry", "TEST-cache")
    second = data_transfer_service__write(cleanup_root / "cache/TEST-second.entry", "TEST-more")
    retry = data_transfer_service__write(cleanup_root / "temp/TEST-retry.json", "TEST-retry")
    running_lock = data_transfer_service__write(cleanup_root / "cache/TEST-running.lock", "TEST-lock")
    exported = data_transfer_service__write(cleanup_root / "reports/TEST-export.pdf", "TEST-export")
    raw_paper = data_transfer_service__write(cleanup_root / "question_bank/raw_papers/TEST.docx", "TEST-source")
    active = {"count": 0}
    app = create_app()
    app.dependency_overrides[get_ops_write_service] = lambda: SimpleNamespace(paths=cleanup_paths)
    app.dependency_overrides[get_ops_self_check_service] = lambda: SimpleNamespace(paths=cleanup_paths)
    app.dependency_overrides[get_job_manager] = lambda: SimpleNamespace(list=lambda **_kwargs: ([], active["count"]))
    app.dependency_overrides[get_data_root] = lambda: cleanup_root
    app.dependency_overrides[get_grading_db] = lambda: SimpleNamespace(
        sessions=SimpleNamespace(list_grading_sessions=lambda **_kwargs: []))
    app.dependency_overrides[get_scan_grading_workspace] = lambda: SimpleNamespace()
    app.dependency_overrides[get_review_application_service] = lambda: SimpleNamespace()
    client = TestClient(app)
    summary = client.get("/api/ops/storage/cache/cleanup").json()
    assert (summary["deletable_count"], summary["deletable_bytes"]) == (2, len("TEST-cache") + len("TEST-more"))
    kept = {item["reason"]: item for item in summary["kept"]}
    assert kept["处理中间文件可能用于重试，保留。"]["count"] == 1
    assert kept["用于协调读写的运行文件，保留。"]["count"] == 1
    active["count"] = 1
    assert client.post("/api/ops/storage/cache/cleanup").status_code == 409
    assert cached.is_file() and second.is_file()
    active["count"] = 0
    result = client.post("/api/ops/storage/cache/cleanup").json()
    assert (result["deleted_files"], result["freed_bytes"]) == (2, len("TEST-cache") + len("TEST-more"))
    assert not cached.exists() and not second.exists()
    assert core.read_text() == "TEST-score-locks"
    assert paid.read_text() == "TEST-paid-report"
    assert retry.read_text() == "TEST-retry"
    assert running_lock.read_text() == "TEST-lock"
    result = client.post("/api/ops/storage/reports/cleanup").json()
    assert result["deleted_files"] == 1
    assert not exported.exists() and paid.is_file()
    old_backup = _write_zip(cleanup_root / "backups/backup_20260101_000001_manual.zip", {"TEST.txt": b"old"})
    newest_backup = _write_zip(cleanup_root / "backups/backup_20260101_000002_manual.zip", {"TEST.txt": b"new"})
    assert client.delete(f"/api/ops/backups/{old_backup.name}").status_code == 200
    assert not old_backup.exists() and newest_backup.is_file()
    snapshot = data_transfer_service__write(cleanup_root / "backups/question_bank_before_TEST_1.db", "TEST-old-snapshot")
    pending_wal = data_transfer_service__write(snapshot.with_name(snapshot.name + "-wal"), "TEST-unmerged")
    assert client.delete(f"/api/ops/backups/{snapshot.name}").status_code == 409
    assert snapshot.is_file() and pending_wal.is_file()
    pending_wal.write_bytes(b"")
    assert client.delete(f"/api/ops/backups/{snapshot.name}").status_code == 200
    assert not snapshot.exists() and not pending_wal.exists()
    from dataclasses import replace
    import os
    journal = OpsOperationJournal(cleanup_paths.ops_state_dir)
    old_id = "11111111-1111-4111-8111-111111111111"
    recent_id = "22222222-2222-4222-8222-222222222222"
    failed_id = "33333333-3333-4333-8333-333333333333"
    manifest = OpsOperationManifest(operation_id=old_id, operation="restore", parameters={},
        resource_fingerprint="0" * 64, staging_root=str(journal.operations_root / old_id / "staging"),
        preparation_backup=str(newest_backup), created_at="2026-01-01T00:00:00+08:00")
    journal.prepare(manifest); journal.mark_applied(old_id)
    old_copy = data_transfer_service__write(Path(manifest.staging_root) / "TEST-old.db", "TEST-old")
    os.utime(journal.operations_root / old_id / "status.json", (1, 1))
    recent = replace(manifest, operation_id=recent_id, staging_root=str(journal.operations_root / recent_id / "staging"))
    journal.prepare(recent); journal.mark_applied(recent_id)
    recent_copy = data_transfer_service__write(Path(recent.staging_root) / "TEST-recent.db", "TEST-recent")
    failed = replace(manifest, operation_id=failed_id, staging_root=str(journal.operations_root / failed_id / "staging"))
    journal.prepare(failed); journal.mark_failed(failed_id, result_code="TEST-failed")
    failed_copy = data_transfer_service__write(Path(failed.staging_root) / "TEST-recovery.db", "TEST-recovery")
    summary = client.get("/api/ops/storage/update_copies/cleanup").json()
    assert summary["deletable_count"] == 1
    assert {item["reason"] for item in summary["kept"]} == {
        "最近一次已结束操作的副本，默认保留。", "操作未结束、失败或状态不明，保留恢复资料。"}
    result = client.post("/api/ops/storage/update_copies/cleanup").json()
    assert result["deleted_files"] == 1
    assert not old_copy.exists() and recent_copy.is_file() and failed_copy.is_file()
    assert (journal.operations_root / old_id / "status.json").is_file()
    from backend.files.storage_ledger import initialize_storage_ledger
    initialize_storage_ledger(cleanup_root, app.dependency_overrides[get_grading_db]())
    categories = {item["key"]: item for item in client.get("/api/ops/storage").json()["categories"]}
    assert categories["grading_database"]["bytes"] == core.stat().st_size
    assert "bank_database" in categories
    bank_part = next(part for part in categories["question_bank"]["parts"] if part["key"] == "raw_papers")
    assert bank_part["bytes"] == raw_paper.stat().st_size
    assert client.post("/api/ops/storage/bank_database/cleanup").status_code == 400
    assert core.read_text() == "TEST-score-locks"

    from contextlib import closing
    from backend.files.session_cleanup import preview_session_permanent_deletion
    from backend.files.session_originals import measure_session_originals
    from backend.files.storage_ledger import ledger_path, refresh_storage_session_references, track_storage_paths
    from backend.repositories.grading_database import open_grading_repositories

    ledger_root = tmp_path / "TEST-exam-ledger" / "user_data"
    database = ledger_root / "databases" / "grading_system.db"
    database.parent.mkdir(parents=True)
    ensure_schema_current("grading", database)
    shared = data_transfer_service__write(ledger_root / "exams/session_1/shared.jpg", "TEST-shared")
    exclusive = data_transfer_service__write(ledger_root / "exams/session_1/own.jpg", "TEST-owned")
    with closing(sqlite3.connect(database)) as connection, connection:
        connection.executemany(
            "INSERT INTO grading_sessions(id,session_name,rubric_path,answer_key_path) VALUES (?,?,?,?)",
            [(1, "TEST A", "rubric.json", "answer.json"), (2, "TEST B", "rubric.json", "answer.json")],
        )
        connection.execute(
            "INSERT INTO jobs(job_type,status,payload_json,result_json) VALUES (?,?,?,?)",
            ("report_export", "succeeded", '{"session_id":"2"}',
             json.dumps({"file_path": shared.relative_to(ledger_root).as_posix()})),
        )
    grading_db = open_grading_repositories(database)
    initialize_storage_ledger(ledger_root, grading_db)

    def exam_page_bytes():
        with closing(sqlite3.connect(ledger_path(ledger_root))) as connection:
            return connection.execute("SELECT page_bytes FROM storage_sessions WHERE session_id=1").fetchone()[0]

    assert exam_page_bytes() == exclusive.stat().st_size
    assert measure_session_originals(grading_db, ledger_root, 1)["page_bytes"] == exam_page_bytes()
    assert preview_session_permanent_deletion(grading_db, 1, data_root=ledger_root)["protected_shared_paths"] == 1
    with track_storage_paths(ledger_root, exclusive):
        exclusive.write_bytes(b"TEST-replaced-original")
    assert exam_page_bytes() == exclusive.stat().st_size
    with closing(sqlite3.connect(database)) as connection, connection:
        connection.execute("DELETE FROM jobs WHERE job_type='report_export'")
    refresh_storage_session_references(ledger_root)
    assert exam_page_bytes() == shared.stat().st_size + exclusive.stat().st_size
    assert measure_session_originals(grading_db, ledger_root, 1)["page_bytes"] == exam_page_bytes()
    assert preview_session_permanent_deletion(grading_db, 1, data_root=ledger_root)["protected_shared_paths"] == 0
    grading_db.close()


OPERATION_ID = "11111111-1111-4111-8111-111111111111"


def _create_database(
    path: Path,
    value: str,
    *,
    target: str,
    migrations_dir: Path,
) -> None:
    ensure_schema_current(target, path, migrations_dir=migrations_dir)
    with sqlite3.connect(path) as connection:
        connection.execute("INSERT INTO sample(value) VALUES (?)", (value,))


def _paths(tmp_path: Path) -> SimpleNamespace:
    project_root = tmp_path / "project"
    data_root = project_root / "user_data"
    paths = SimpleNamespace(
        project_root=project_root,
        data_root=data_root,
        databases_dir=data_root / "databases",
        db_path=data_root / "databases" / "grading_system.db",
        qb_db_path=data_root / "databases" / "question_bank.db",
        exams_dir=data_root / "exams",
        config_dir=data_root / "config",
        templates_dir=data_root / "templates",
        annotated_dir=data_root / "annotated",
        reports_dir=data_root / "reports",
        qb_data_dir=data_root / "question_bank",
        outputs_dir=data_root / "outputs",
        snapshots_dir=data_root / "snapshots",
        backups_dir=data_root / "backups",
        logs_dir=project_root / "logs",
        ops_state_dir=tmp_path / "local" / "ops",
        migration_project_root=project_root,
    )
    baseline_sql = {
        "grading": (
            "CREATE TABLE sample (value TEXT);\n"
            "CREATE TABLE students (id INTEGER PRIMARY KEY);\n"
            "CREATE TABLE grading_sessions (id INTEGER PRIMARY KEY);\n"
            "CREATE TABLE exam_papers (id INTEGER PRIMARY KEY);\n"
        ),
        "question_bank": (
            "CREATE TABLE sample (value TEXT);\n"
            "CREATE TABLE papers (id INTEGER PRIMARY KEY);\n"
            "CREATE TABLE questions (id INTEGER PRIMARY KEY);\n"
            "CREATE TABLE question_tags (id INTEGER PRIMARY KEY);\n"
        ),
        "student_affairs": (
            "CREATE TABLE sample (value TEXT);\n"
            "CREATE TABLE vault_metadata (id INTEGER PRIMARY KEY);\n"
            "CREATE TABLE encrypted_objects (id INTEGER PRIMARY KEY);\n"
            "CREATE TABLE access_audit (id INTEGER PRIMARY KEY);\n"
        ),
        "class_teacher_work": (
            "CREATE TABLE sample (value TEXT);\n"
            "CREATE TABLE work_nodes (id INTEGER PRIMARY KEY);\n"
            "CREATE TABLE work_edges (id INTEGER PRIMARY KEY);\n"
            "CREATE TABLE work_operations (id INTEGER PRIMARY KEY);\n"
        ),
    }
    for target, sql in baseline_sql.items():
        directory = project_root / "migrations" / target
        directory.mkdir(parents=True)
        (directory / "000_baseline.sql").write_text(sql, encoding="utf-8")
    _create_database(
        paths.db_path,
        "grading",
        target="grading",
        migrations_dir=project_root / "migrations" / "grading",
    )
    _create_database(
        paths.qb_db_path,
        "question-bank",
        target="question_bank",
        migrations_dir=project_root / "migrations" / "question_bank",
    )
    paths.config_dir.mkdir(parents=True)
    paths.logs_dir.mkdir(parents=True)
    (paths.config_dir / "keep.txt").write_text("keep", encoding="utf-8")
    for target in ("grading", "question_bank"):
        directory = project_root / "migrations" / target
        (directory / "001_add_table.sql").write_text(
            f"CREATE TABLE {target}_added (id INTEGER PRIMARY KEY);",
            encoding="utf-8",
        )
    return paths


def _write_zip(path: Path, members: dict[str, bytes]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, content in members.items():
            archive.writestr(name, content)
    return path


def _prepare_restore(
    paths: SimpleNamespace, members: dict[str, bytes]
) -> OpsOperationJournal:
    source = _write_zip(paths.backups_dir / "backup_source_manual.zip", members)
    operation_root = paths.ops_state_dir / "operations" / OPERATION_ID
    staging = operation_root / "staging"
    staging.mkdir(parents=True)
    preparation_backup = create_safety_backup(
        paths=paths,
        reason="before_restore",
        operation_id=OPERATION_ID,
        archive_names=tuple(members),
    )

    manifest = OpsOperationManifest(
        operation_id=OPERATION_ID,
        operation="restore",
        parameters={"backup_filename": source.name},
        resource_fingerprint=f"file:{source.stat().st_mtime_ns}:{source.stat().st_size}",
        staging_root=str(staging),
        preparation_backup=str(preparation_backup),
        created_at="2026-07-12T12:00:00+08:00",
    )
    journal = OpsOperationJournal(paths.ops_state_dir)
    journal.prepare(manifest)
    return journal


def test_restore_rechecks_source_overlays_files_and_backs_up_latest_state(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    paths = _paths(tmp_path)
    from backend.files.session_originals import measure_session_originals
    from backend.repositories.access import GradingRepositoryAccess
    original = data_transfer_service__write(paths.exams_dir / "session_1" / "page.png", "synthetic original")
    repositories = GradingRepositoryAccess.__new__(GradingRepositoryAccess)
    full_backup = create_safety_backup(paths=paths, reason="manual", operation_id=OPERATION_ID,
                                      archive_names=("user_data/exams/session_1/page.png",))
    assert measure_session_originals(repositories, paths.data_root, 1, shared_refs=set(),
                                     backup_path=full_backup)["backup_covers_originals"] is True
    paths.taxonomy_state_path = tmp_path / "account-config" / "taxonomy_state_v2.json"
    paths.taxonomy_state_path.parent.mkdir()
    paths.taxonomy_state_path.write_text('{"decision":"old"}', encoding="utf-8")
    (paths.taxonomy_state_path.parent / "api_profiles.json").write_text('secret', encoding="utf-8")
    from backend.ops.jobs import _backup_entries
    from update_tools.backup_core import preview_backup
    data_transfer_service__write(
        paths.reports_dir / ".training_diagnosis" / "entries" / "synthetic.entry",
        "regenerable diagnosis",
    )
    data_transfer_service__write(
        paths.qb_data_dir / "personalized_papers" / "image_cache" / "synthetic.jpg",
        "regenerable print image",
    )
    data_transfer_service__write(
        paths.reports_dir / ".personal_reports" / "session_1" / "SYN-001.json",
        '{"narrative":"saved paid report"}',
    )
    preview = preview_backup(path_manager=paths)
    assert "config/taxonomy-governance/state.json" in preview["files"]
    assert not any("api_profiles" in name for name in preview["files"])
    assert "user_data/reports/.personal_reports/session_1/SYN-001.json" in preview["files"]
    assert "user_data/reports/.training_diagnosis/entries/synthetic.entry" not in preview["files"]
    assert "user_data/question_bank/personalized_papers/image_cache/synthetic.jpg" not in preview["files"]
    staging = tmp_path / "backup-staging"
    staging.mkdir()
    entries = _backup_entries(paths, staging, scopes=["grading"])
    assert any(entry.arc_name == "config/taxonomy-governance/state.json" for entry in entries)
    archive_members = {entry.arc_name for entry in entries}
    assert "user_data/reports/.personal_reports/session_1/SYN-001.json" in archive_members
    assert "user_data/reports/.training_diagnosis/entries/synthetic.entry" not in archive_members
    assert "user_data/question_bank/personalized_papers/image_cache/synthetic.jpg" not in archive_members
    older_id = "22222222-2222-4222-8222-222222222222"
    older_root = paths.ops_state_dir / "operations" / older_id
    older_staging = older_root / "staging"
    (older_staging / "migration-backups" / "question_bank").mkdir(parents=True)
    (older_staging / "migration-backups" / "question_bank" / "x.db").write_bytes(b"x")
    older_journal = OpsOperationJournal(paths.ops_state_dir)
    older_journal.prepare(
        OpsOperationManifest(
            operation_id=older_id,
            operation="migration",
            parameters={"target": "grading"},
            resource_fingerprint="0" * 64,
            staging_root=str(older_staging),
            preparation_backup=str(
                paths.backups_dir / "backup_20200101_000000_before_update.zip"
            ),
            created_at="2026-01-01T00:00:00+08:00",
        )
    )
    older_journal.mark_applied(older_id)
    for name in (
        "backup_20200101_000000_before_update.zip",
        "backup_20200102_000000_before_apply.zip",
        "backup_20200103_000000_before_import.zip",
        "backup_20200101_000000_manual.zip",
    ):
        _write_zip(paths.backups_dir / name, {"x.txt": b"x"})
    import threading
    from backend.ops.jobs import delete_backup
    from backend.ops.journal import OpsOperationBusy
    from backend.ops.lock import OpsOperationLock
    reached_lock = threading.Event()
    acquire = OpsOperationLock._acquire_process
    deletion = []

    def observe_lock(lock, deadline, cancel_check):
        if threading.current_thread().name == "pending-backup-delete":
            reached_lock.set()
        return acquire(lock, deadline, cancel_check)

    def delete_during_prepare():
        try:
            delete_backup(paths, "backup_20200101_000000_manual.zip")
        except OpsOperationBusy:
            deletion.append("blocked")

    with monkeypatch.context() as patch:
        patch.setattr(OpsOperationLock, "_acquire_process", observe_lock)
        with OpsOperationLock(paths.ops_state_dir).acquire():
            worker = threading.Thread(target=delete_during_prepare, name="pending-backup-delete")
            worker.start()
            assert reached_lock.wait(2)
            journal = _prepare_restore(
                paths,
                {
                    "user_data/config/keep.txt": b"restored",
                    "user_data/config/new.txt": b"new",
                    "config/taxonomy-governance/state.json": b'{"decision":"restored"}',
                    "user_data/runtime_state/storage.sqlite3": b"TEST-old-file-facts",
                    "user_data/runtime_state/storage.sqlite3-journal": b"TEST-old-journal",
                    "user_data/runtime_state/storage.sqlite3-wal": b"TEST-old-wal",
                    "user_data/runtime_state/storage.sqlite3-shm": b"TEST-old-shm",
                    "user_data/runtime_state/storage.incomplete": b"TEST-old-marker",
                    "user_data/runtime_state/storage.sqlite3.notes": b"TEST-keep-unrelated-file",
                },
            )
        worker.join(3)
        assert not worker.is_alive()
    assert deletion == ["blocked"]
    partial_backup = paths.backups_dir / "backup_source_manual.zip"
    assert measure_session_originals(repositories, paths.data_root, 1, shared_refs=set(),
                                     backup_path=partial_backup)["backup_covers_originals"] is False
    original.write_text("changed original content", encoding="utf-8")
    assert measure_session_originals(repositories, paths.data_root, 1, shared_refs=set(),
                                     backup_path=full_backup)["backup_covers_originals"] is False
    (paths.config_dir / "keep.txt").write_text("latest", encoding="utf-8")
    (paths.config_dir / "unlisted.txt").write_text("preserved", encoding="utf-8")

    assert apply_pending_operation(paths=paths) == 0

    backups = paths.backups_dir
    assert not (backups / "backup_20200101_000000_before_update.zip").exists()
    assert not (backups / "backup_20200102_000000_before_apply.zip").exists()
    assert not (backups / "backup_20200103_000000_before_import.zip").exists()
    assert not (backups / "backup_20200101_000000_manual.zip").exists()
    assert (backups / "backup_source_manual.zip").exists()
    from backend.ops.jobs import _BACKUP_REASONS, _BACKUP_NAME
    retained = [
        path
        for path in backups.glob("backup_*.zip")
        if (match := _BACKUP_NAME.fullmatch(path.name))
        and match.group(2) in _BACKUP_REASONS
    ]
    assert len(retained) == 1
    assert not older_staging.exists()
    assert (older_root / "status.json").is_file()
    assert (paths.ops_state_dir / "operations" / OPERATION_ID / "status.json").is_file()

    assert (paths.config_dir / "keep.txt").read_text(encoding="utf-8") == "restored"
    assert (paths.config_dir / "new.txt").read_text(encoding="utf-8") == "new"
    assert {path.name for path in (paths.data_root / "runtime_state").iterdir()} == {"storage.sqlite3.notes"}
    assert (paths.data_root / "runtime_state/storage.sqlite3.notes").read_bytes() == b"TEST-keep-unrelated-file"
    assert paths.taxonomy_state_path.read_text(encoding="utf-8") == '{"decision":"restored"}'
    assert (paths.taxonomy_state_path.parent / "api_profiles.json").read_text() == "secret"
    assert (paths.config_dir / "unlisted.txt").read_text(
        encoding="utf-8"
    ) == "preserved"
    public = journal.load_public(OPERATION_ID)
    assert public["status"] == "applied"
    assert str(public["recovery"]["backup_filename"]).endswith(".zip")
    assert "apply" in str(public["recovery"]["backup_filename"])
    from shutil import copy2
    moved_state = tmp_path / "TEST-moved-ops"
    moved_operation = moved_state / "operations" / OPERATION_ID
    moved_operation.mkdir(parents=True)
    for filename in ("manifest.json", "status.json", "apply.json"):
        copy2(paths.ops_state_dir / "operations" / OPERATION_ID / filename, moved_operation / filename)
    assert OpsOperationJournal(moved_state).load_public(OPERATION_ID) == public

    # A historical safety restore point must retain originals after the live
    # receipt is restored and its former backup is deleted.
    import hashlib
    import json
    from backend.files.page_archive import restore_archived_pages
    from backend.ops.archive import OpsArchivePolicy, extract_validated_zip
    page = data_transfer_service__write(paths.exams_dir / "session_2" / "page.jpg", "TEST exact original")
    member = "user_data/exams/session_2/page.jpg"
    original_bytes = page.read_bytes()
    base = _write_zip(paths.backups_dir / "backup_20261018_000000_manual.zip", {member: original_bytes})
    page.write_bytes(b"TEST compressed")
    receipt = page.parent / "page_archive_receipt.json"
    receipt.write_text(json.dumps({"version": 1, "session_id": 2, "state": "archived", "files": [{
        "path": "exams/session_2/page.jpg", "backup": base.name, "backup_member": member,
        "original_bytes": len(original_bytes), "original_sha256": hashlib.sha256(original_bytes).hexdigest(),
        "archive_sha256": hashlib.sha256(page.read_bytes()).hexdigest(),
    }]}), encoding="utf-8")
    receipt_member = "user_data/exams/session_2/page_archive_receipt.json"
    legacy = _write_zip(paths.backups_dir / "backup_20261018_000001_before_import.zip",
                        {member: page.read_bytes(), receipt_member: receipt.read_bytes()})
    safety = create_safety_backup(paths=paths, reason="before_restore", operation_id=older_id,
                                  archive_names=(member,))
    assert create_safety_backup(paths=paths, reason="before_apply", operation_id=OPERATION_ID,
                                archive_names=(member,)) == safety
    from backend.ops.incremental import BackupDependencyError, backup_dependents, materialized_backup, write_complete_backup
    from backend.ops.jobs import _transfer_export_entries
    export_staging = tmp_path / "TEST-export-staging"
    export_entries = _transfer_export_entries(paths, export_staging, scope="lean")
    exported = write_complete_backup(export_entries, tmp_path / "TEST-export.zip", backups_dir=paths.backups_dir)
    imported = tmp_path / "TEST-export-restored"
    extract_validated_zip(exported, imported, policy=OpsArchivePolicy(), allowed_roots={"user_data", "config"})
    assert restore_archived_pages(imported / "user_data", 2) == 1
    assert (imported / member).read_bytes() == original_bytes
    assert restore_archived_pages(paths.data_root, 2) == 1
    assert legacy.name in backup_dependents(paths.backups_dir, base.name)
    with pytest.raises(BackupDependencyError):
        delete_backup(paths, base.name)
    missing = base.with_suffix(".missing")
    base.rename(missing)
    from backend.ops.write_service import OpsWriteService
    from backend.ops.plan_store import OpsPlanStore
    with pytest.raises(FileNotFoundError):
        OpsWriteService(paths, plan_store=OpsPlanStore()).preflight(
            SimpleNamespace(operation="restore", backup_filename=legacy.name))
    assert page.read_bytes() == original_bytes
    missing.rename(base)
    with materialized_backup(legacy) as complete:
        with zipfile.ZipFile(complete) as saved:
            assert saved.read("user_data/archives/answer_page_originals/exams/session_2/page.jpg") == original_bytes
    from backend.ops import incremental as backup_stream

    original_member = "user_data/archives/answer_page_originals/exams/session_2/page.jpg"
    with zipfile.ZipFile(legacy) as archived:
        archived_page = archived.read(member)
        archived_receipt = archived.read(receipt_member)
    embedded = _write_zip(tmp_path / "TEST-embedded.zip", {
        member: archived_page, receipt_member: archived_receipt,
        "user_data/backups/" + base.name: base.read_bytes(),
    })
    with monkeypatch.context() as direct:
        def require_stream(*_args, **_kwargs):
            pytest.fail("a restore reader must not repack the whole ZIP")

        direct.setattr(backup_stream, "materialized_backup", require_stream)
        for archive_path, owner_directory in ((legacy, paths.backups_dir), (embedded, tmp_path)):
            with backup_stream.open_backup_archive(archive_path, backups_dir=owner_directory) as opened:
                assert opened.testzip() is None
                with opened.open(original_member) as archived:
                    assert archived.read() == original_bytes

        from backend.jobs.manager import JobContext
        from backend.ops.jobs import run_ops_transfer_import_prepare_job

        target = _paths(tmp_path / "ti")
        upload_id = "a" * 32
        upload = target.ops_state_dir / "uploads" / f"{upload_id}.zip"
        upload.parent.mkdir(parents=True)
        upload.write_bytes(embedded.read_bytes())
        transfer = OpsWriteService(target, plan_store=OpsPlanStore())
        preview = transfer.preflight(SimpleNamespace(operation="transfer_import", upload_id=upload_id))
        plan = transfer.consume_plan(preview["confirmation_token"])
        context = JobContext(job_id=38, job_type="ops_transfer_import_prepare", payload=transfer.build_job_payload(plan),
                             store=SimpleNamespace(update_progress=lambda *a, **k: None,
                                                   is_cancel_requested=lambda *a, **k: False))
        result = run_ops_transfer_import_prepare_job(context=context, paths=target)
        assert result["outcome"] == "prepared_restart_required"
        staged = target.ops_state_dir / "operations" / result["operation_id"] / "staging"
        assert (staged / original_member).read_bytes() == original_bytes

    import logging
    from datetime import datetime as cli_clock
    from update_tools import backup_core

    cli_root = tmp_path / "TEST-cli"
    cli_data = cli_root / "user_data"
    cli_backups = cli_data / "backups"
    cli_backups.mkdir(parents=True)
    base_copy = cli_backups / base.name
    base_copy.write_bytes(base.read_bytes())
    cli_page = cli_data / "exams/session_2/page.jpg"
    cli_page.parent.mkdir(parents=True)
    cli_page.write_bytes(archived_page)
    (cli_page.parent / "page_archive_receipt.json").write_bytes(archived_receipt)
    with monkeypatch.context() as cli:
        cli.setattr(backup_core, "_get_pm", lambda: SimpleNamespace(data_root=cli_data, project_root=cli_root))
        cli.setattr(backup_core, "_backup_root", lambda: cli_backups)
        cli.setattr(backup_core, "_get_logger", lambda: logging.getLogger("TEST-backup"))
        cli.setattr(backup_core, "datetime", SimpleNamespace(now=lambda: cli_clock(2026, 10, 20)))
        written = backup_core.create_backup()
        assert written["error"] is None
        published = Path(written["zip_path"])
        first = published.read_bytes()
        with zipfile.ZipFile(published) as archive:
            assert archive.read(original_member) == original_bytes
        _write_zip(base_copy, {member: b"x" * len(original_bytes)})
        rejected = backup_core.create_backup()
        assert rejected["error"] and rejected["zip_path"] is None
        assert published.read_bytes() == first
        assert not list(cli_backups.glob(".ordinary-backup-*"))

    delete_backup(paths, legacy.name)
    delete_backup(paths, base.name)
    fresh = tmp_path / "TEST-safety-restored"
    extract_validated_zip(safety, fresh, policy=OpsArchivePolicy(), allowed_roots={"user_data", "config", "logs"})
    assert restore_archived_pages(fresh / "user_data", 2) == 1
    assert (fresh / member).read_bytes() == original_bytes

    # A V2 archive keeps the compressed JPEG in the business directory; the
    # same dependency expansion still restores the original PNG bytes.
    original_png = b"TEST original png bytes"
    jpg = data_transfer_service__write(paths.exams_dir / "session_3" / "card.archive.jpg", "TEST compressed jpeg")
    member3 = "user_data/exams/session_3/card.png"
    base3 = _write_zip(paths.backups_dir / "backup_20261019_000000_manual.zip", {member3: original_png})
    receipt3 = jpg.parent / "page_archive_receipt.json"
    receipt3.write_text(json.dumps({
        "version": 2, "session_id": 3, "state": "archived", "source_revision": "rev",
        "backup": base3.name, "files": [{
            "path": "exams/session_3/card.png",
            "archive_path": "exams/session_3/card.archive.jpg",
            "backup": base3.name, "backup_member": member3,
            "original_bytes": len(original_png),
            "original_sha256": hashlib.sha256(original_png).hexdigest(),
            "original_mtime_ns": 1111111100,
            "archive_bytes": jpg.stat().st_size,
            "archive_sha256": hashlib.sha256(jpg.read_bytes()).hexdigest(),
            "applied": True, "released": True,
        }]}), encoding="utf-8")
    export_entries3 = _transfer_export_entries(paths, tmp_path / "TEST-export-staging3", scope="lean")
    exported3 = write_complete_backup(export_entries3, tmp_path / "TEST-export3.zip", backups_dir=paths.backups_dir)
    initial_export = exported3.read_bytes()
    _write_zip(base3, {member3: b"X" * len(original_png)})
    with pytest.raises(BackupDependencyError, match="内容不一致"):
        write_complete_backup(export_entries3, exported3, backups_dir=paths.backups_dir)
    assert exported3.read_bytes() == initial_export
    _write_zip(base3, {member3: original_png})
    imported3 = tmp_path / "TEST-export-restored3"
    extract_validated_zip(exported3, imported3, policy=OpsArchivePolicy(), allowed_roots={"user_data", "config"})
    assert (imported3 / "user_data/exams/session_3/card.archive.jpg").is_file()
    assert restore_archived_pages(imported3 / "user_data", 3) == 1
    restored_png = imported3 / "user_data/exams/session_3/card.png"
    assert restored_png.read_bytes() == original_png
    assert restored_png.stat().st_mtime_ns == 1111111100
    assert not (imported3 / "user_data/exams/session_3/card.archive.jpg").exists()
    assert restore_archived_pages(imported3 / "user_data", 3) == 0
    assert restore_archived_pages(paths.data_root, 3) == 1

    # The real data directory exceeds the old 10k member cap; a synthetic
    # 10,050-member archive still passes the same checks on write and restore.
    big_backup = paths.backups_dir / "backup_20260101_000004_manual.zip"
    bulk_names = [f"user_data/question_bank/extracted_images/TEST-bulk/TEST-{index:05d}.png"
                  for index in range(10_050)]
    empty_sha = "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"
    bulk_manifest = {"version": 1, "filename": big_backup.name, "files": {
        name: {"owner": big_backup.name, "size": 0, "sha256": empty_sha} for name in bulk_names}}
    with zipfile.ZipFile(big_backup, "w") as archive:
        for name in bulk_names:
            archive.writestr(name, b"")
        archive.writestr("backup_manifest.json", json.dumps(bulk_manifest))
    from backend.ops.archive import OpsArchivePolicy, inspect_zip
    with materialized_backup(big_backup, backups_dir=paths.backups_dir) as complete:
        inspect_zip(Path(complete), policy=OpsArchivePolicy(),
                    allowed_roots={"user_data", "config", "logs"})

    # A full backup is self-contained and lets retention drop the older base;
    # it goes through the real job entry like the incremental path.
    import os
    from backend.jobs.manager import JobContext
    from backend.ops.incremental import backup_manifest, write_incremental_backup
    from backend.ops.jobs import _backup_entries, run_ops_backup_job
    staging = tmp_path / "TEST-full-staging"
    staging.mkdir()
    # The restored card.png above carries a fixed pre-1980 mtime; ZIP cannot
    # store it, so give it a real timestamp before any backup reads it.
    os.utime(paths.exams_dir / "session_3" / "card.png")
    entries = _backup_entries(paths, staging, scopes=["grading"])
    base_zip = paths.backups_dir / "backup_20260101_000005_manual.zip"
    delta_zip = paths.backups_dir / "backup_20260101_000006_manual.zip"
    write_incremental_backup(entries, base_zip, filename=base_zip.name, backups_dir=paths.backups_dir)
    write_incremental_backup(entries, delta_zip, filename=delta_zip.name, backups_dir=paths.backups_dir)
    assert backup_manifest(delta_zip) is not None
    service = OpsWriteService(paths, plan_store=OpsPlanStore())
    store = SimpleNamespace(update_progress=lambda *a, **k: None,
                            is_cancel_requested=lambda *a, **k: False)

    def run_backup(*, full: bool, job_id: int):
        preflight = service.preflight(SimpleNamespace(
            operation="backup", reason="manual", scopes=["grading"], full=full,
        ))
        plan = service.consume_plan(preflight["confirmation_token"])
        payload = service.build_job_payload(plan)
        assert payload["operation_id"] == preflight["operation_id"]
        context = JobContext(job_id=job_id, job_type="ops_backup", store=store, payload=payload)
        return run_ops_backup_job(context=context, paths=paths)

    from datetime import datetime
    from backend.ops import jobs as backup_jobs

    with monkeypatch.context() as at_same_second:
        at_same_second.setattr(backup_jobs, "datetime", SimpleNamespace(now=lambda: datetime(2026, 7, 1)))
        incremental = run_backup(full=False, job_id=40)
        assert incremental["outcome"] == "published"
        assert incremental["reused_files"] > 0
        incremental_zip = Path(incremental["file_path"])
        assert backup_manifest(incremental_zip)["filename"] == incremental["filename"]
        result = run_backup(full=True, job_id=41)
    assert result["outcome"] == "published"
    assert result["reused_files"] == 0
    assert int(result["stored_files"]) > 0
    full_zip = Path(result["file_path"])
    assert full_zip.name == result["filename"] and full_zip.is_file()
    assert full_zip.name == f"{incremental_zip.stem}_{result['operation_id'][:8]}.zip"
    with zipfile.ZipFile(full_zip) as check:
        names = check.namelist()
    assert "backup_manifest.json" not in names
    assert any(name.startswith("user_data/") for name in names)
    assert backup_manifest(full_zip) is None
    with materialized_backup(full_zip, backups_dir=paths.backups_dir) as complete:
        inspect_zip(Path(complete), policy=OpsArchivePolicy(),
                    allowed_roots={"user_data", "config", "logs"})
    remaining = sorted(path.name for path in paths.backups_dir.glob("backup_*.zip"))
    assert full_zip.name in remaining
    assert delta_zip.name not in remaining
    assert base_zip.name not in remaining

    # The protected migration preview must see data committed only in the WAL;
    # a plain file copy of a live WAL database snapshots a stale main file.
    from update_tools.migrate_db import preview_migrations
    wal_db = tmp_path / "TEST-live" / "grading_system.db"
    wal_db.parent.mkdir()
    writer = sqlite3.connect(wal_db)
    writer.execute("PRAGMA journal_mode=WAL")
    writer.execute("PRAGMA wal_autocheckpoint=0")
    writer.execute("CREATE TABLE TEST_wal_only(id INTEGER)")
    writer.execute("INSERT INTO TEST_wal_only VALUES (1)")
    writer.commit()
    preview_migrations_dir = tmp_path / "TEST-live-migrations"
    preview_migrations_dir.mkdir()
    (preview_migrations_dir / "000_TEST_base.sql").write_text(
        "CREATE TABLE TEST_dummy(id INTEGER);", encoding="utf-8")
    (preview_migrations_dir / "001_TEST_wal.sql").write_text(
        "ALTER TABLE TEST_wal_only ADD COLUMN note TEXT;", encoding="utf-8")
    try:
        preview = preview_migrations(
            "grading", db_path=wal_db, migrations_dir=preview_migrations_dir)
    finally:
        writer.close()
    assert preview["integrity"] == "ok"
    assert "001_TEST_wal" in preview["applied"]


def test_restore_rejects_corrupt_database_before_replacing_target(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from os import utime

    paths = _paths(tmp_path)
    writer = sqlite3.connect(paths.db_path)
    writer.execute("PRAGMA journal_mode=WAL")
    writer.close()
    before = paths.db_path.read_bytes()
    from backend.files.data_transfer_service import ExportEntry
    from backend.ops import database_validation
    from backend.ops.archive import OpsArchiveInvalid
    from backend.ops.incremental import BackupDependencyError, write_complete_backup, write_incremental_backup
    from backend.ops.jobs import delete_backup, prune_backups
    from backend.ops.offline import _revalidate_and_stage
    from backend.ops.plan_store import OpsPlanStore
    from backend.ops.write_service import OpsWriteService, _file_revision
    source = data_transfer_service__write(paths.config_dir / "TEST-incremental.txt", "saved")
    member = "user_data/config/TEST-incremental.txt"
    alias = "user_data/config/TEST-incremental-copy.txt"
    entries = [ExportEntry(source, name, source.stat().st_size, paths.data_root) for name in (member, alias)]
    entries.extend(ExportEntry(path, f"user_data/databases/{path.name}", path.stat().st_size, paths.data_root)
                   for path in (paths.db_path, paths.qb_db_path))
    base = paths.backups_dir / "backup_20261018_120000_manual.zip"
    delta = paths.backups_dir / "backup_20261018_120001_manual.zip"
    write_incremental_backup(entries, base, filename=base.name, backups_dir=paths.backups_dir)
    write_incremental_backup(entries, delta, filename=delta.name, backups_dir=paths.backups_dir)
    from update_tools import backup_core
    monkeypatch.setattr(backup_core, "_get_pm", lambda: paths)
    legacy_preview = backup_core.restore_backup(delta, dry_run=True)
    assert legacy_preview["error"] is None
    assert any("TEST-incremental.txt" in name for name in legacy_preview["restored_files"])
    with pytest.raises(BackupDependencyError):
        delete_backup(paths, base.name)
    hidden = base.with_suffix(".missing")
    base.rename(hidden)
    with pytest.raises((BackupDependencyError, FileNotFoundError)):
        OpsWriteService(paths, plan_store=OpsPlanStore()).preflight(
            SimpleNamespace(operation="restore", backup_filename=delta.name))
    assert paths.db_path.read_bytes() == before
    hidden.rename(base)

    service = OpsWriteService(paths, plan_store=OpsPlanStore())
    preview = service.preflight(SimpleNamespace(operation="restore", backup_filename=delta.name))
    assert preview["summary"]["file_count"] == len(entries)
    staging_paths = SimpleNamespace(**vars(paths))
    staging_paths.ops_state_dir = tmp_path / "verify-stage"
    staging = staging_paths.ops_state_dir / "operations" / preview["operation_id"] / "staging"
    manifest = OpsOperationManifest(
        operation_id=preview["operation_id"], operation="restore", parameters={"backup_filename": delta.name},
        resource_fingerprint=_file_revision(delta), staging_root=str(staging), preparation_backup="",
        created_at="2026-10-18T12:00:00+08:00",
    )
    def reject_staged_copy(*_args, **_kwargs):
        pytest.fail("validated staging should read the extracted snapshot in place")

    with monkeypatch.context() as stage_check:
        stage_check.setattr(
            database_validation, "_validate_standalone_copy", reject_staged_copy
        )
        _revalidate_and_stage(paths=staging_paths, manifest=manifest)
    assert (staging / member).read_bytes() == b"saved"
    assert (staging / alias).read_bytes() == b"saved"
    staged_db = staging / "user_data/databases/grading_system.db"
    assert staged_db.read_bytes() == before
    assert before[18:20] == b"\x02\x02"
    assert {path.name for path in staged_db.parent.iterdir()} == {
        "grading_system.db", "question_bank.db"
    }
    Path(f"{staged_db}-wal").write_bytes(b"unexpected SQLite journal")
    with pytest.raises(OpsArchiveInvalid, match="unexpected_database_candidate"):
        database_validation.validate_staged_databases(
            staging, migration_dirs=database_validation.migration_directories(paths)
        )

    # The dependency is rechecked at offline staging even when the delta is unchanged.
    base_stat = base.stat()
    saved_base = base.read_bytes()
    with zipfile.ZipFile(base) as archive:
        payloads = {name: archive.read(name) for name in archive.namelist()}
    payloads[member] = b"other"
    _write_zip(base, payloads)
    try:
        with pytest.raises(BackupDependencyError, match="内容不一致"):
            _revalidate_and_stage(paths=staging_paths, manifest=manifest)
        assert not staging.exists()
        assert paths.db_path.read_bytes() == before
    finally:
        base.write_bytes(saved_base)
        utime(base, ns=(base_stat.st_atime_ns, base_stat.st_mtime_ns))

    assert prune_backups(paths) == 0
    assert base.is_file() and delta.is_file()
    complete = paths.backups_dir / "backup_20261018_120002_manual.zip"
    write_complete_backup(entries, complete, backups_dir=paths.backups_dir)
    assert prune_backups(paths) > 0
    assert {path.name for path in paths.backups_dir.glob("backup_*.zip")} == {complete.name}
    partial = _write_zip(paths.backups_dir / "backup_20261018_120003_before_update.zip",
                         {"user_data/databases/question_bank.db": paths.qb_db_path.read_bytes()})
    assert prune_backups(paths) == 0
    assert complete.is_file() and partial.is_file()
    newest = paths.backups_dir / "backup_20261018_120004_manual.zip"
    write_complete_backup(entries, newest, backups_dir=paths.backups_dir)
    assert prune_backups(paths) > 0
    assert {path.name for path in paths.backups_dir.glob("backup_*.zip")} == {newest.name}
    journal = _prepare_restore(
        paths,
        {"user_data/databases/grading_system.db": b"not-sqlite"},
    )

    assert apply_pending_operation(paths=paths) == 0
    assert paths.db_path.read_bytes() == before
    assert journal.load_public(OPERATION_ID)["status"] == "rolled_back"


@pytest.mark.parametrize("fail_apply", [False, True])
def test_restore_clears_preexisting_database_companions_and_rolls_back_safely(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    fail_apply: bool,
) -> None:
    paths = _paths(tmp_path)
    # The untouched database may have a WAL header after a clean shutdown.
    # Validation must not create companions there and then reject its own read.
    untouched = sqlite3.connect(paths.qb_db_path)
    untouched.execute("PRAGMA journal_mode=WAL")
    untouched.close()
    selected = sqlite3.connect(paths.db_path)
    selected.execute("PRAGMA journal_mode=WAL")
    selected.close()
    before_value = "grading"
    # cleanup_finished=False 时成功分支不得删除既有恢复点与旧暂存。
    older_id = "33333333-3333-4333-8333-333333333333"
    older_root = paths.ops_state_dir / "operations" / older_id
    older_staging = older_root / "staging"
    (older_staging / "migration-backups" / "question_bank").mkdir(parents=True)
    (older_staging / "migration-backups" / "question_bank" / "TEST-staging.txt").write_text(
        "TEST", encoding="utf-8")
    older_journal = OpsOperationJournal(paths.ops_state_dir)
    older_journal.prepare(
        OpsOperationManifest(
            operation_id=older_id,
            operation="migration",
            parameters={"target": "grading"},
            resource_fingerprint="0" * 64,
            staging_root=str(older_staging),
            preparation_backup=str(
                paths.backups_dir / "backup_20200101_000000_before_update.zip"
            ),
            created_at="2020-01-01T00:00:00+08:00",
        )
    )
    older_journal.mark_applied(older_id)
    old_backup_names = (
        "backup_20200101_000000_before_update.zip",
        "backup_20200102_000000_before_apply.zip",
        "backup_20200103_000000_before_import.zip",
        "backup_20200104_000000_before_update.zip",
    )
    for name in old_backup_names:
        _write_zip(paths.backups_dir / name, {"x.txt": b"x"})
    journal = _prepare_restore(
        paths,
        {"user_data/databases/grading_system.db": paths.db_path.read_bytes()},
    )
    preparation_name = next(
        path.name
        for path in paths.backups_dir.glob("backup_*_before_restore*.zip")
    )
    backups_before = sorted(
        path.name for path in paths.backups_dir.glob("backup_*.zip")
    )
    from backend.ops import offline

    real_backup = offline.create_safety_backup

    def backup_then_add_stale_companions(**kwargs):
        backup = real_backup(**kwargs)
        if kwargs["reason"] == "before_apply":
            Path(f"{paths.db_path}-wal").write_bytes(b"stale-wal")
            Path(f"{paths.db_path}-shm").write_bytes(b"stale-shm")
        return backup

    monkeypatch.setattr(
        offline, "create_safety_backup", backup_then_add_stale_companions
    )
    if fail_apply:
        monkeypatch.setattr(
            offline,
            "_replace_database_file",
            lambda *_args, **_kwargs: (_ for _ in ()).throw(OSError("apply failed")),
        )

    assert apply_pending_operation(paths=paths, cleanup_finished=False) == 0
    assert not Path(f"{paths.db_path}-wal").exists()
    assert not Path(f"{paths.db_path}-shm").exists()
    assert not Path(f"{paths.qb_db_path}-wal").exists()
    assert not Path(f"{paths.qb_db_path}-shm").exists()
    with sqlite3.connect(paths.db_path) as connection:
        assert (
            connection.execute("SELECT value FROM sample").fetchone()[0] == before_value
        )
    # 数据未变化时 before_apply 复用准备阶段的相同备份，不再重复写 zip。
    assert sorted(
        path.name for path in paths.backups_dir.glob("backup_*.zip")
    ) == backups_before
    public = journal.load_public(OPERATION_ID)
    assert public["recovery"]["backup_filename"] == preparation_name
    assert public["status"] == (
        "rolled_back" if fail_apply else "applied"
    )
    if not fail_apply:
        # 关闭收尾清理后，既有恢复点与旧暂存原样保留。
        assert (older_staging / "migration-backups" / "question_bank"
                / "TEST-staging.txt").read_text(encoding="utf-8") == "TEST"
        for name in old_backup_names:
            assert (paths.backups_dir / name).is_file()


def test_rollback_failure_stops_startup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    paths = _paths(tmp_path)
    journal = _prepare_restore(
        paths,
        {"user_data/config/keep.txt": b"changed"},
    )
    monkeypatch.setattr(
        "backend.ops.offline._replace_staged_file",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(OSError("apply failed")),
    )
    monkeypatch.setattr(
        "backend.ops.offline._rollback",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(OSError("rollback failed")),
    )

    assert apply_pending_operation(paths=paths) == 2
    public = journal.load_public(OPERATION_ID)
    assert public["status"] == "failed"
    assert public["result_code"] == "rollback_failed"


def test_crash_recovery_rolls_back_before_attempting_apply(tmp_path: Path) -> None:
    paths = _paths(tmp_path)
    journal = _prepare_restore(paths, {"user_data/config/keep.txt": b"changed"})
    journal.claim_pending()
    backup = create_safety_backup(
        paths=paths,
        reason="before_apply",
        operation_id=OPERATION_ID,
        archive_names=("user_data/config/keep.txt",),
    )
    journal.start_apply(OPERATION_ID, backup)
    journal.record_replacement(
        OPERATION_ID,
        target=paths.config_dir / "keep.txt",
        archive_name="user_data/config/keep.txt",
        existed=True,
    )
    (paths.config_dir / "keep.txt").write_text("partially-applied", encoding="utf-8")

    assert apply_pending_operation(paths=paths) == 0
    assert (paths.config_dir / "keep.txt").read_text(encoding="utf-8") == "keep"
    assert journal.load_public(OPERATION_ID)["status"] == "rolled_back"
