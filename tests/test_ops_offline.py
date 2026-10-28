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
    relocated = resolve_stored_file_path(
        data_root / "question_bank/raw_papers/paper.docx",
        data_root=private / "user_data", project_root=private)
    assert relocated == private / "user_data/question_bank/raw_papers/paper.docx"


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
    assert (backups / "backup_20200103_000000_before_import.zip").exists()
    assert (backups / "backup_20200101_000000_manual.zip").exists()
    assert (backups / "backup_source_manual.zip").exists()
    from backend.ops.jobs import _AUTOMATIC_BACKUP_REASONS, _BACKUP_NAME
    automatic = [
        path
        for path in backups.glob("backup_*.zip")
        if (match := _BACKUP_NAME.fullmatch(path.name))
        and match.group(2) in _AUTOMATIC_BACKUP_REASONS
    ]
    assert len(automatic) == 3
    assert not older_staging.exists()
    assert (older_root / "status.json").is_file()
    assert (paths.ops_state_dir / "operations" / OPERATION_ID / "status.json").is_file()

    assert (paths.config_dir / "keep.txt").read_text(encoding="utf-8") == "restored"
    assert (paths.config_dir / "new.txt").read_text(encoding="utf-8") == "new"
    assert paths.taxonomy_state_path.read_text(encoding="utf-8") == '{"decision":"restored"}'
    assert (paths.taxonomy_state_path.parent / "api_profiles.json").read_text() == "secret"
    assert (paths.config_dir / "unlisted.txt").read_text(
        encoding="utf-8"
    ) == "preserved"
    public = journal.load_public(OPERATION_ID)
    assert public["status"] == "applied"
    assert str(public["recovery"]["backup_filename"]).endswith(".zip")
    assert "apply" in str(public["recovery"]["backup_filename"])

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
    delete_backup(paths, legacy.name)
    delete_backup(paths, base.name)
    fresh = tmp_path / "TEST-safety-restored"
    extract_validated_zip(safety, fresh, policy=OpsArchivePolicy(), allowed_roots={"user_data", "config", "logs"})
    assert restore_archived_pages(fresh / "user_data", 2) == 1
    assert (fresh / member).read_bytes() == original_bytes


def test_restore_rejects_corrupt_database_before_replacing_target(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    paths = _paths(tmp_path)
    before = paths.db_path.read_bytes()
    from backend.files.data_transfer_service import ExportEntry
    from backend.ops.incremental import BackupDependencyError, write_incremental_backup
    from backend.ops.jobs import delete_backup
    from backend.ops.plan_store import OpsPlanStore
    from backend.ops.write_service import OpsWriteService
    source = data_transfer_service__write(paths.config_dir / "TEST-incremental.txt", "saved")
    entries = [ExportEntry(source, "user_data/config/TEST-incremental.txt", source.stat().st_size, paths.data_root)]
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

    assert apply_pending_operation(paths=paths) == 0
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
