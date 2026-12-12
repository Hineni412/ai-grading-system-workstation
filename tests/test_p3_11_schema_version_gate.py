from __future__ import annotations
import gzip
import json
import os
import sqlite3
import zipfile
from types import SimpleNamespace
from pathlib import Path
import pytest
from update_tools import migrate_db
from update_tools.migrate_db import run_migrations
import shutil


from backend.schema_migrations import SchemaVersionError, ensure_application_schema, ensure_schema_current


def migration_tooling__write_migration(migrations_dir: Path, name: str, sql: str) -> None:
    migrations_dir.mkdir(parents=True, exist_ok=True)
    (migrations_dir / name).write_text(sql, encoding="utf-8")


def test_first_backup_failure_leaves_untracked_legacy_database_unchanged(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db_path = tmp_path / "legacy.db"
    migrations_dir = tmp_path / "migs"
    migration_tooling__write_migration(
        migrations_dir,
        "001_create_table.sql",
        "CREATE TABLE should_not_exist (id INTEGER PRIMARY KEY);",
    )
    with sqlite3.connect(db_path) as connection:
        connection.execute("CREATE TABLE legacy_data (id INTEGER PRIMARY KEY)")

    monkeypatch.setattr(
        migrate_db,
        "_backup_database",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            OSError(str(tmp_path / "private-backup"))
        ),
    )

    report = run_migrations(
        "grading",
        db_path=db_path,
        migrations_dir=migrations_dir,
    )

    assert report.error == "migration backup failed; database unchanged"
    assert str(tmp_path) not in report.error
    with sqlite3.connect(db_path) as connection:
        tables = {
            str(row[0])
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
    assert tables == {"legacy_data"}


def migration_tooling__synthetic_update_paths(tmp_path: Path) -> SimpleNamespace:
    from backend.schema_migrations import ensure_schema_current

    project = tmp_path / "TEST-update-project"
    data_root = project / "user_data"
    paths = SimpleNamespace(
        project_root=project,
        data_root=data_root,
        databases_dir=data_root / "databases",
        db_path=data_root / "databases" / "grading_system.db",
        qb_db_path=data_root / "databases" / "question_bank.db",
        backups_dir=data_root / "backups",
        ops_state_dir=tmp_path / "TEST-ops-state",
        logs_dir=project / "logs",
    )
    for target, database, tables in (
        ("grading", paths.db_path, ("students", "grading_sessions", "exam_papers")),
        ("question_bank", paths.qb_db_path, ("papers", "questions", "question_tags")),
    ):
        root = project / "migrations" / target
        migration_tooling__write_migration(
            root,
            "000_synthetic.sql",
            "CREATE TABLE preserved (value TEXT);\n"
            + "\n".join(f"CREATE TABLE {table} (id INTEGER PRIMARY KEY);" for table in tables),
        )
        ensure_schema_current(target, database, migrations_dir=root)
        with sqlite3.connect(database) as connection:
            connection.execute("INSERT INTO preserved VALUES (?)", (target,))
        migration_tooling__write_migration(root, "001_synthetic.sql", "CREATE TABLE added (value TEXT);")
    return paths


@pytest.mark.parametrize("fail_second", [False, True])
def test_confirmed_update_reuses_protected_migration_and_rolls_back_both_databases(
    tmp_path_factory: pytest.TempPathFactory,
    monkeypatch: pytest.MonkeyPatch,
    fail_second: bool,
) -> None:
    from backend.ops import offline
    from backend.ops.journal import OpsOperationJournal

    paths = migration_tooling__synthetic_update_paths(tmp_path_factory.mktemp("TEST-up"))
    original = offline.run_migrations

    def apply_or_fail(target: str, **kwargs):
        if fail_second and target == "question_bank":
            raise RuntimeError("synthetic second database failure")
        return original(target, **kwargs)

    monkeypatch.setattr(offline, "run_migrations", apply_or_fail)
    result = offline.apply_confirmed_migrations(paths=paths)
    assert result["status"] == ("rolled_back" if fail_second else "applied")
    assert result["migrations_applied"] == (0 if fail_second else 2)
    backup_path = Path(str(result["backup_path"]))
    assert backup_path.is_file()
    # 应用阶段数据未变化：before_apply 复用 before_update，不新增 zip，
    # 迁移也不在暂存目录写原始 .db 副本。
    assert "_before_update" in backup_path.name
    assert [
        path.name for path in paths.backups_dir.glob("backup_*.zip")
    ] == [backup_path.name]
    staging = (
        paths.ops_state_dir / "operations" / str(result["operation_id"]) / "staging"
    )
    assert not (staging / "migration-backups").exists()
    journal = OpsOperationJournal(paths.ops_state_dir)
    assert journal.load_public(str(result["operation_id"]))["status"] == result["status"]
    assert not journal.pending_exists()
    for target, database in (("grading", paths.db_path), ("question_bank", paths.qb_db_path)):
        with sqlite3.connect(database) as connection:
            assert connection.execute("SELECT value FROM preserved").fetchone() == (target,)
            assert bool(connection.execute(
                "SELECT 1 FROM sqlite_master WHERE name='added'"
            ).fetchone()) is not fail_second
            assert connection.execute("SELECT COUNT(*) FROM schema_migrations").fetchone() == (
                1 if fail_second else 2,
            )
    if not fail_second:
        before = {path: path.read_bytes() for path in (paths.db_path, paths.qb_db_path)}
        assert offline.apply_confirmed_migrations(paths=paths) == {
            "status": "current", "migrations_applied": 0,
        }
        assert {path: path.read_bytes() for path in before} == before


def test_update_reports_database_rollback_and_preserves_matching_code_rollback(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from update_tools import apply_update
    import socket
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        test_port = probe.getsockname()[1]
    monkeypatch.setenv("API_PORT", str(test_port))

    update = tmp_path / "TEST-update-package"
    target = tmp_path / "TEST-deployment"
    (update / "app").mkdir(parents=True)
    target.mkdir()
    (update / "update_manifest.json").write_text('{"app_version":"TEST-new"}', encoding="utf-8")
    (update / "app" / "probe.py").write_text("new code", encoding="utf-8")
    (target / "probe.py").write_text("old code", encoding="utf-8")
    (target / "VERSION").write_text("TEST-old", encoding="utf-8")
    (target / "user_data").mkdir()
    preserved_data = target / "user_data" / "TEST-old-and-new.txt"
    preserved_data.write_text("original + created on deployment", encoding="utf-8")
    (target / "runtime" / "python").mkdir(parents=True)
    (target / "runtime" / "python" / "old-only.py").write_text("old dependency", encoding="utf-8")
    (update / "app" / "runtime" / "python").mkdir(parents=True)
    (update / "app" / "runtime" / "python" / "python.exe").write_bytes(b"TEST-runtime")
    (update / "app" / "runtime" / "python" / "new-only.py").write_text("new dependency", encoding="utf-8")
    (target / "config").mkdir()
    (target / "config" / "app_config.yaml").write_text("DATA_DIR: user_data\nLOGS_DIR: my-logs\n", encoding="utf-8")
    (update / "app" / "config").mkdir()
    (update / "app" / "config" / "app_config.yaml").write_text("DATA_DIR: user_data\n", encoding="utf-8")
    migration_tooling__write_migration(target / "migrations" / "grading", "000_old.sql", "old migration")
    migration_tooling__write_migration(update / "migrations" / "grading", "000_new.sql", "new migration")
    (target / "update_tools").mkdir()
    (target / "update_tools" / "probe.py").write_text("old updater", encoding="utf-8")
    (update / "update_tools").mkdir()
    (update / "update_tools" / "probe.py").write_text("new updater", encoding="utf-8")
    monkeypatch.setattr(apply_update, "_run_protected_migrations", lambda _target: {
        "status": "rolled_back", "migrations_applied": 0,
        "backup_path": str(tmp_path / "TEST-controlled-backup.zip"),
    })
    with monkeypatch.context() as patch:
        patch.setattr(apply_update.sys, "argv", ["apply_update.py", str(update), str(target)])
        assert apply_update.main() == 1
    installed = capsys.readouterr().out
    assert "程序复制完成" in installed
    assert "数据库升级失败，已回退到升级前的状态" in installed
    assert "回退.bat" in installed
    assert (target / "probe.py").read_text(encoding="utf-8") == "new code"
    assert not (target / "runtime" / "python" / "old-only.py").exists()
    assert (target / "runtime" / "python" / "new-only.py").is_file()
    assert preserved_data.read_text(encoding="utf-8") == "original + created on deployment"
    assert "my-logs" in (target / "config" / "app_config.yaml").read_text(encoding="utf-8")
    (backup,) = target.glob("app_backup_*")
    assert backup.name in installed
    receipt_path = backup / "update_receipt.json"
    assert json.loads(receipt_path.read_text(encoding="utf-8"))["migration_status"] == "rolled_back"
    assert (backup / "migrations" / "grading" / "000_old.sql").is_file()
    assert (backup / "update_tools" / "probe.py").read_text(encoding="utf-8") == "old updater"
    with monkeypatch.context() as patch:
        patch.setattr(apply_update.sys, "executable", str(target / "runtime/python/python.exe"))
        assert apply_update.rollback(target, backup.name)["success"] is False
    assert (target / "runtime/python/new-only.py").is_file()
    with monkeypatch.context() as patch:
        patch.setattr(apply_update.sys, "argv", ["apply_update.py", "--rollback", "--target-dir", str(target)])
        assert apply_update.main() == 0
    assert "已保留当前业务数据" in capsys.readouterr().out
    assert (target / "probe.py").read_text(encoding="utf-8") == "old code"
    assert (target / "migrations" / "grading" / "000_old.sql").is_file()
    assert not (target / "migrations" / "grading" / "000_new.sql").exists()
    assert (target / "update_tools" / "probe.py").read_text(encoding="utf-8") == "old updater"
    assert (target / "runtime" / "python" / "old-only.py").is_file()
    assert not (target / "runtime" / "python" / "new-only.py").exists()
    assert preserved_data.read_text(encoding="utf-8") == "original + created on deployment"
    copy_file = apply_update.shutil.copy2
    def interrupted_copy(source, destination, *args, **kwargs):
        if Path(source) == update / "app" / "probe.py":
            raise OSError("TEST interrupted code copy")
        return copy_file(source, destination, *args, **kwargs)
    with monkeypatch.context() as patch:
        patch.setattr(apply_update.shutil, "copy2", interrupted_copy)
        interrupted = apply_update.apply_update(update, target)
    assert interrupted["success"] is False
    assert "已恢复原程序" in interrupted["error"]
    assert (target / "probe.py").read_text(encoding="utf-8") == "old code"
    assert (target / "runtime" / "python" / "old-only.py").is_file()
    assert preserved_data.read_text(encoding="utf-8") == "original + created on deployment"
    (update / "app" / "user_data").mkdir()
    (update / "app" / "user_data" / "TEST-old-and-new.txt").write_text("wrong data", encoding="utf-8")
    rejected = apply_update.apply_update(update, target)
    assert rejected["success"] is False
    with monkeypatch.context() as patch:
        patch.setattr(apply_update.sys, "argv", ["apply_update.py", str(update), str(target)])
        assert apply_update.main() == 1
    assert "回退.bat" not in capsys.readouterr().out
    with monkeypatch.context() as patch:
        patch.setattr(apply_update.sys, "argv", ["apply_update.py", "--rollback", "--target-dir", str(target), "--backup-name", backup.name])
        assert apply_update.main() == 0
    assert preserved_data.read_text(encoding="utf-8") == "original + created on deployment"
    receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    receipt["migration_status"] = "applied"
    receipt_path.write_text(json.dumps(receipt), encoding="utf-8")
    capsys.readouterr()
    with monkeypatch.context() as patch:
        patch.setattr(apply_update.sys, "argv", ["apply_update.py", "--rollback", "--target-dir", str(target), "--backup-name", backup.name])
        assert apply_update.main() == 1
    assert "数据库已升级" in capsys.readouterr().out
    assert preserved_data.read_text(encoding="utf-8") == "original + created on deployment"

    (update / "app" / "user_data" / preserved_data.name).unlink()
    monkeypatch.setattr(apply_update, "_run_protected_migrations", lambda _target: {
        "status": "applied", "migrations_applied": 2, "operation_id": "TEST-confirmed-upgrade",
        "backup_path": str(tmp_path / "TEST-controlled-backup.zip"),
    })
    write_record = apply_update._write_update_record

    def reject_final_receipt(path, content):
        if path.name == "update_receipt.json" and content["migration_status"] == "applied":
            raise PermissionError("TEST: final update receipt write denied")
        return write_record(path, content)

    previous_backups = set(target.glob("app_backup_*"))
    with monkeypatch.context() as patch:
        patch.setattr(apply_update, "_write_update_record", reject_final_receipt)
        patch.setattr(apply_update.sys, "argv", ["apply_update.py", str(update), str(target)])
        assert apply_update.main() == 1
    installed = capsys.readouterr().out
    assert "数据库已升级" in installed
    assert "共应用 2 项数据库迁移" in installed
    assert "TEST-confirmed-upgrade" in installed
    assert "保存更新回执失败" in installed
    assert "回退.bat" not in installed
    (current_backup,) = set(target.glob("app_backup_*")) - previous_backups
    current_receipt = json.loads((current_backup / "update_receipt.json").read_text(encoding="utf-8"))
    assert current_receipt["migration_status"] == "unknown"
    with monkeypatch.context() as patch:
        patch.setattr(apply_update.sys, "argv", [
            "apply_update.py", "--rollback", "--target-dir", str(target), "--backup-name", current_backup.name,
        ])
        assert apply_update.main() == 1
    assert "数据库状态待核对" in capsys.readouterr().out
    assert (target / "probe.py").read_text(encoding="utf-8") == "new code"
    assert preserved_data.read_text(encoding="utf-8") == "original + created on deployment"

    migration_tooling__assert_paired_update(tmp_path, monkeypatch)


def migration_tooling__assert_paired_update(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from backend.api import launcher
    from update_tools import apply_update
    from update_tools.application_build import BUILD_MANIFEST, FRONTEND_BUILD_ID, PENDING_UPDATE, write_build_manifest

    update = tmp_path / "TEST-paired-package"
    target, payload = tmp_path / "TEST-paired-installation", update / "app"
    for root, version, label in ((target, "2.0.0", "old"), (payload, "2.0.1", "new")):
        dist = root / "frontend" / "dist"
        (dist / "assets").mkdir(parents=True)
        (dist / "assets" / f"{label}.js").write_text(f"// {label} frontend", encoding="utf-8")
        (dist / "index.html").write_text(f'<script src="/assets/{label}.js"></script>', encoding="utf-8")
        (root / "backend").mkdir()
        (root / "backend" / "probe.py").write_text(f"# {label} backend", encoding="utf-8")
        for name in ("backend/api/launcher.py", "tools/run_project_module.py", "path_manager.py"):
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(f"# {label} entrypoint", encoding="utf-8")
        (root / "VERSION").write_text(version, encoding="utf-8")
        shutil.copy2(PROJECT_ROOT / "运行.bat", root / "运行.bat")
        (root / "migrations").mkdir()
        (root / "update_tools").mkdir()
    old_build = write_build_manifest(target, target / "frontend/dist", target / BUILD_MANIFEST)
    new_dist = payload / "frontend/dist"
    foreign = write_build_manifest(payload, new_dist, payload / BUILD_MANIFEST)
    build = write_build_manifest(payload, new_dist, payload / BUILD_MANIFEST)
    for name in ("migrations", "update_tools"):
        shutil.copytree(payload / name, update / name)
    (update / "update_manifest.json").write_text(json.dumps({
        "format_version": 3, "app_version": "2.0.1", "build_id": build["build_id"],
    }), encoding="utf-8")

    data = target / "user_data" / "databases"
    data.mkdir(parents=True)
    databases = [data / name for name in ("grading.db", "question_bank.db")]
    for database in databases:
        with sqlite3.connect(database) as connection:
            connection.execute("CREATE TABLE preserved (value TEXT)")
            connection.execute("INSERT INTO preserved VALUES ('synthetic grade')")
    before = [database.read_bytes() for database in databases]
    reached_migration = []

    def migration(_target):
        reached_migration.append(_target)
        return {"status": "current", "migrations_applied": 0}

    monkeypatch.setattr(apply_update, "_run_protected_migrations", migration)
    monkeypatch.setattr(launcher, "PROJECT_ROOT", target)

    # Two builds of the same version cannot be substituted for each other.
    frontend_id = new_dist / FRONTEND_BUILD_ID
    frontend_id.write_text(foreign["build_id"], encoding="ascii")
    rejected = apply_update.apply_update(update, target)
    assert not rejected["success"] and "不同的构建" in rejected["error"]
    assert not list(target.glob("app_backup_*"))
    assert not reached_migration
    frontend_id.write_text(build["build_id"], encoding="ascii")

    copy_file = shutil.copy2

    def stop_during_copy(source, destination, *args, **kwargs):
        if Path(source) == new_dist / "index.html":
            raise KeyboardInterrupt("TEST hard interruption during frontend copy")
        return copy_file(source, destination, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(shutil, "copy2", stop_during_copy)
        with pytest.raises(KeyboardInterrupt, match="hard interruption"):
            apply_update.apply_update(update, target)
    assert (target / "backend/probe.py").read_text(encoding="utf-8") == "# new backend"
    (backup,) = target.glob("app_backup_*")
    (target / "app_backup_not_this_update").mkdir()
    assert (target / PENDING_UPDATE).is_file()
    assert launcher.main(["--startup-checks", "--no-browser"]) == launcher.EXIT_UPDATE_PENDING
    assert not reached_migration
    assert [database.read_bytes() for database in databases] == before

    restored = apply_update.rollback(target)
    assert restored["success"] and Path(restored["restored_from"]) == backup
    assert not (target / PENDING_UPDATE).exists()
    assert (target / "frontend/dist" / FRONTEND_BUILD_ID).read_text(encoding="ascii") == old_build["build_id"]
    assert launcher.main(["--check-frontend"]) == 0

    unlink = Path.unlink

    def interrupt_activation(path, *args, **kwargs):
        if path == target / PENDING_UPDATE:
            raise PermissionError("TEST interrupted final activation")
        return unlink(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "unlink", interrupt_activation)
        assert not apply_update.apply_update(update, target)["success"]
    assert launcher.main(["--check-frontend"]) == launcher.EXIT_UPDATE_PENDING
    retried = apply_update.apply_update(update, target)
    assert retried["success"] and retried["program_status"] == "verified"
    assert reached_migration == [target]
    assert launcher.main(["--check-frontend"]) == 0
    dist = target / "frontend/dist"
    assert not (dist / "assets/old.js").exists()
    (dist / "assets/new.js").write_text("// broken asset", encoding="utf-8")
    assert launcher.main(["--check-frontend"]) == launcher.EXIT_FRONTEND_DIST
    assert apply_update.rollback(target)["success"]
    assert launcher.main(["--check-frontend"]) == 0
    assert [database.read_bytes() for database in databases] == before


PROJECT_ROOT = Path(__file__).resolve().parents[1]


def test_schema_gate_rejects_unknown_future_migration(tmp_path: Path) -> None:
    database = tmp_path / "grading.db"
    migrations = PROJECT_ROOT / "migrations" / "grading"
    ensure_schema_current("grading", database, migrations_dir=migrations)
    with sqlite3.connect(database) as connection:
        connection.execute(
            """
            INSERT INTO schema_migrations
                (migration_name, checksum, success)
            VALUES ('999_future_schema', 'future', 1)
            """
        )

    with pytest.raises(SchemaVersionError, match="newer than this application"):
        ensure_schema_current("grading", database, migrations_dir=migrations)


@pytest.mark.parametrize("target", ["grading"])
def test_current_schema_contract_preserves_legacy_report_and_validates_migrations(
    tmp_path: Path,
    target: str,
) -> None:
    database = tmp_path / f"{target}.db"
    ensure_schema_current(target, database)
    with sqlite3.connect(database) as connection:
        connection.execute("""
            CREATE TABLE exam_score_reports (
                id INTEGER PRIMARY KEY,
                session_id INTEGER NOT NULL REFERENCES grading_sessions(id) ON DELETE CASCADE,
                title TEXT NOT NULL CHECK(length(trim(title)) > 0),
                author_model TEXT NOT NULL CHECK(length(trim(author_model)) > 0),
                source_fingerprint TEXT NOT NULL CHECK(length(source_fingerprint) = 64),
                body_markdown TEXT NOT NULL CHECK(length(trim(body_markdown)) > 0),
                metrics_json TEXT NOT NULL CHECK(json_valid(metrics_json) AND json_type(metrics_json) = 'object'),
                content_sha256 TEXT NOT NULL UNIQUE CHECK(length(content_sha256) = 64),
                created_at TEXT NOT NULL
            )
        """)
        connection.execute(
            "INSERT INTO grading_sessions (id, session_name, rubric_path, answer_key_path) "
            "VALUES (1, 'Synthetic exam', 'fixture', 'fixture')"
        )
        connection.execute(
            "INSERT INTO exam_score_reports VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (1, 1, "Synthetic report", "stub", "a" * 64, "Saved report", "{}", "b" * 64, "fixture"),
        )

    assert not ensure_schema_current(target, database).pending
    with sqlite3.connect(database) as connection:
        assert connection.execute("SELECT body_markdown FROM exam_score_reports").fetchall() == [("Saved report",)]
        connection.execute("CREATE TABLE unexpected_report (id INTEGER PRIMARY KEY)")
    with pytest.raises(SchemaVersionError, match="differs from the current schema contract"):
        ensure_schema_current(target, database)

    with sqlite3.connect(database) as connection:
        connection.execute("DROP TABLE unexpected_report")
        connection.execute("ALTER TABLE exam_score_reports ADD COLUMN unexpected TEXT")
    with pytest.raises(SchemaVersionError, match="differs from the current schema contract"):
        ensure_schema_current(target, database)

    with sqlite3.connect(database) as connection:
        connection.execute("ALTER TABLE exam_score_reports DROP COLUMN unexpected")
        connection.execute(
            "UPDATE schema_migrations SET checksum = 'changed' WHERE id = "
            "(SELECT MIN(id) FROM schema_migrations)"
        )
    with pytest.raises(SchemaVersionError, match="checksum does not match"):
        ensure_schema_current(target, database)


def test_failed_migration_rolls_back_its_partial_schema(tmp_path: Path) -> None:
    from dataclasses import replace

    sources = migrate_db.MigrationFile.from_path(
        PROJECT_ROOT / "migrations" / "question_bank" / "065_paper_review_sources.sql"
    )
    assert not migrate_db._check_destructive(sources)
    assert migrate_db._check_destructive(
        replace(sources, sql=sources.sql + "\nDELETE FROM training_evidence_records;"))
    assert migrate_db._check_destructive(
        replace(sources, sql=sources.sql.replace("scope=NEW.scope AND ", "")))

    database = tmp_path / "grading.db"
    migrations = tmp_path / "migrations"
    migrations.mkdir()
    (migrations / "000_fails.sql").write_text(
        """
        CREATE TABLE partial_table (id INTEGER PRIMARY KEY);
        THIS IS NOT VALID SQL;
        """,
        encoding="utf-8",
    )

    report = run_migrations(
        "grading",
        db_path=database,
        migrations_dir=migrations,
    )

    assert report.error is not None
    with sqlite3.connect(database) as connection:
        assert (
            connection.execute(
                """
            SELECT 1
            FROM sqlite_master
            WHERE type = 'table' AND name = 'partial_table'
            """
            ).fetchone()
            is None
        )


def test_migration_backup_includes_committed_wal_content(tmp_path: Path) -> None:
    database = tmp_path / "grading.db"
    migrations = tmp_path / "migrations"
    migrations.mkdir()
    (migrations / "000_probe.sql").write_text(
        "CREATE TABLE migration_probe (id INTEGER PRIMARY KEY);",
        encoding="utf-8",
    )
    (migrations / "001_probe.sql").write_text(
        "ALTER TABLE migration_probe ADD COLUMN note TEXT;",
        encoding="utf-8",
    )

    backup_dir = tmp_path / "backups"
    backup_dir.mkdir()
    legacy_raw = backup_dir / "grading_before_legacy.db"
    legacy_raw.write_bytes(b"legacy-raw-snapshot")
    older_zips: list[Path] = []
    for index in range(3):
        name = f"grading_before_older_2000010{index + 1}_000000"
        older = backup_dir / f"{name}.zip"
        with zipfile.ZipFile(older, "w") as archive:
            archive.writestr(f"{name}.db", b"older")
        past = 1_600_000_000 + index
        os.utime(older, (past, past))
        older_zips.append(older)

    source = sqlite3.connect(database)
    try:
        source.execute("PRAGMA journal_mode = WAL")
        source.execute("PRAGMA wal_autocheckpoint = 0")
        source.execute("CREATE TABLE preserved (value TEXT NOT NULL)")
        source.execute("INSERT INTO preserved VALUES ('committed-in-wal')")
        source.commit()

        report = run_migrations(
            "grading",
            db_path=database,
            migrations_dir=migrations,
            backup_dir_override=backup_dir,
        )
        assert report.error is None, report.error
        assert len(report.results) == 2
        backup_paths = {result.backup_path for result in report.results}
        assert len(backup_paths) == 1
        backup = Path(backup_paths.pop() or "")
        assert backup.suffix == ".zip"
        assert backup.is_file()
        assert list(backup_dir.glob("grading_before_migration_*.db")) == []
        remaining = sorted(path.name for path in backup_dir.glob("grading_before_*.zip"))
        assert remaining == [backup.name]
        assert not any(path.exists() for path in older_zips)
        assert legacy_raw.read_bytes() == b"legacy-raw-snapshot"
        extracted = tmp_path / "extracted"
        extracted.mkdir()
        with zipfile.ZipFile(backup) as archive:
            assert archive.namelist() == [backup.stem + ".db"]
            member = extracted / archive.namelist()[0]
            member.write_bytes(archive.read(archive.namelist()[0]))
        with sqlite3.connect(member) as copied:
            assert copied.execute("SELECT value FROM preserved").fetchone() == (
                "committed-in-wal",
            )
    finally:
        source.close()


def test_application_startup_reports_pending_existing_database_without_applying_it(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from backend.api import launcher

    legacy_root = tmp_path / "legacy-project"
    grading_migrations = legacy_root / "migrations" / "grading"
    grading_migrations.mkdir(parents=True)
    current_grading = PROJECT_ROOT / "migrations" / "grading"
    current_migrations = sorted(current_grading.glob("*.sql"))
    # The legacy project has everything except the newest migration, so
    # startup must report exactly that one as pending.
    for migration in current_migrations[:-1]:
        shutil.copy2(migration, grading_migrations / migration.name)
    data_root = tmp_path / "data"
    grading_db = data_root / "databases" / "grading.db"
    question_bank_db = data_root / "databases" / "question_bank.db"
    ensure_schema_current(
        "grading",
        grading_db,
        migrations_dir=grading_migrations,
    )
    ensure_schema_current(
        "question_bank",
        question_bank_db,
        migrations_dir=PROJECT_ROOT / "migrations" / "question_bank",
    )
    shutil.rmtree(data_root / "backups")
    before = grading_db.read_bytes()
    paths = SimpleNamespace(
        project_root=PROJECT_ROOT,
        migration_project_root=PROJECT_ROOT,
        db_path=grading_db,
        qb_db_path=question_bank_db,
        backups_dir=data_root / "backups",
    )

    with pytest.raises(
        SchemaVersionError,
        match="pending.*protected maintenance",
    ):
        ensure_application_schema(paths)

    assert grading_db.read_bytes() == before
    assert not paths.backups_dir.exists()

    dist = legacy_root / "frontend" / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text('<script src="/assets/test.js"></script>', encoding="utf-8")
    (dist / "assets" / "test.js").write_text("// unpaired frontend", encoding="utf-8")
    monkeypatch.setattr(launcher, "PROJECT_ROOT", legacy_root)
    monkeypatch.setattr(launcher, "get_path_manager", lambda: pytest.fail("startup opened the data paths"))
    assert launcher.main(["--startup-checks", "--no-browser"]) == launcher.EXIT_FRONTEND_DIST
    assert grading_db.read_bytes() == before


@pytest.mark.parametrize("target", ["grading", "question_bank"])
def test_historical_database_requires_conversion_manifest_and_keeps_its_records(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    target: str,
) -> None:
    from backend import schema_migrations

    source = sorted((PROJECT_ROOT / "migrations" / target).glob("*.sql"))
    legacy = tmp_path / "TEST-legacy-sql"
    legacy.mkdir()
    # This fixture contains pre-normalisation draft_json, even when later
    # unrelated migrations (such as reference stars) have been appended.
    legacy_source = [f for f in source if f.stem < "049_deduplicate_recommendation_drafts"] if target == "question_bank" else source[:-1]
    for file in legacy_source:
        shutil.copy2(file, legacy / file.name)
    database = tmp_path / "TEST-legacy.db"
    ensure_schema_current(target, database, migrations_dir=legacy)
    if target == "question_bank":
        draft_id = "d" * 64
        original = {"draft_id": draft_id, "revision": 1, "students": [], "locked": False}
        edited = {**original, "revision": 2, "locked": True}
        first_json, second_json = json.dumps(original), json.dumps(edited)
        assembly = json.dumps({"source": "TEST-assembly", "revision": "s" * 64})
        legacy_request = json.dumps(
            {"assembly_snapshot": {"revision": "rev-legacy", "class_ids": ["c9"]}}
        )
        with sqlite3.connect(database) as connection:
            connection.execute("""INSERT INTO personalized_recommendation_drafts
                (draft_id, request_token, input_fingerprint, result_version, engine_version,
                 source_version, request_json, draft_json, revision, created_by)
                VALUES (?, ?, ?, ?, '', ?, ?, ?, 2, 'TEST')""",
                (draft_id, "a" * 32, "b" * 64, "c" * 64, "d" * 64, legacy_request, second_json))
            connection.executemany("""INSERT INTO personalized_recommendation_events
                (draft_id, request_token, command_hash, action, actor_ref, reason,
                 expected_revision, resulting_revision, before_json, after_json, resulting_draft_json)
                VALUES (?, ?, ?, ?, 'TEST', 'TEST', ?, ?, ?, ?, ?)""", [
                (draft_id, "a" * 32, "e" * 64, "created", 0, 1, "{}", first_json, first_json),
                (draft_id, "b" * 32, "f" * 64, "locked", 1, 2, '{"locked":false}', '{"locked":true}', second_json),
                (draft_id, "c" * 32, "0" * 64, "created", 0, 2, "{}", assembly, second_json),
            ])
            connection.execute("""INSERT INTO personalized_paper_instances
                (paper_instance_id, operation_token, operation_fingerprint, draft_id,
                 draft_revision, draft_result_version, paper_batch_id, series_version, student_id,
                 status, layout_version, budget_version, budget_json, snapshot_json, signing_secret,
                 reviewed_docx_path, reviewed_docx_sha256, frozen_pdf_path, frozen_pdf_sha256,
                 page_count, created_by)
                VALUES (?, ?, ?, ?, 2, ?, ?, 1, 'TEST-student', 'frozen', 'TEST', 'TEST',
                        '{}', ?, ?, 'TEST.docx', ?, 'TEST.pdf', ?, 1, 'TEST')""",
                ("p" * 64, "p" * 32, "q" * 64, draft_id, "r" * 64, "s" * 64,
                 second_json, "t" * 64, "u" * 64, "v" * 64))
            connection.execute("""INSERT INTO personalized_paper_batches
                (batch_run_id, operation_token, operation_fingerprint, request_json,
                 draft_id, draft_revision, paper_batch_id, created_by)
                VALUES (?, ?, ?, '{}', ?, 2, ?, 'TEST')""",
                ("w" * 64, "w" * 32, "x" * 64, draft_id, "s" * 64))
            connection.commit()
            conflict_database = tmp_path / "TEST-conflicting-revisions.db"
            with sqlite3.connect(conflict_database) as conflict:
                connection.backup(conflict)
                conflict.execute("UPDATE personalized_recommendation_events SET resulting_draft_json='{}' WHERE request_token=?", ("c" * 32,))
    before = database.read_bytes()
    manifest_root = tmp_path / "TEST-current-sql"
    shutil.copytree(PROJECT_ROOT / "migrations" / target, manifest_root / target)
    monkeypatch.setattr(schema_migrations, "_DEFAULT_MIGRATIONS_ROOT", manifest_root)
    removed = tmp_path / "TEST-sql-removed"
    shutil.move(str(manifest_root), str(removed))
    with pytest.raises(SchemaVersionError, match="migration manifest is empty"):
        ensure_schema_current(target, database, allow_existing_migrations=False)
    assert database.read_bytes() == before
    shutil.move(str(removed), str(manifest_root))
    with pytest.raises(schema_migrations.SchemaMigrationRequired) as required:
        ensure_schema_current(target, database, allow_existing_migrations=False)
    assert required.value.pending == tuple(f.stem for f in source if f not in legacy_source)
    assert database.read_bytes() == before
    report = run_migrations(target, db_path=database, migrations_dir=manifest_root / target,
                            backup_dir_override=tmp_path / "TEST-backups")
    assert report.error is None
    if target == "question_bank":
        with sqlite3.connect(database) as connection:
            assert connection.execute("PRAGMA foreign_key_check").fetchall() == []
            from question_bank.stored_json import stored_json_text
            assert [stored_json_text(row[0]) for row in connection.execute(
                "SELECT draft_json FROM personalized_recommendation_revisions ORDER BY revision"
            )] == [first_json, second_json]
            assert connection.execute("SELECT action,before_json,after_json FROM personalized_recommendation_events ORDER BY event_id").fetchall() == [
                ("created", "{}", "{}"), ("locked", '{"locked":false}', '{"locked":true}'),
                ("created", "{}", assembly),
            ]
            assert stored_json_text(connection.execute("""SELECT r.draft_json FROM personalized_recommendation_drafts d
                JOIN personalized_recommendation_revisions r USING (draft_id,revision)""").fetchone()[0]) == second_json
            instance = connection.execute("SELECT status,snapshot_json,frozen_pdf_path FROM personalized_paper_instances").fetchone()
            assert (instance[0], stored_json_text(instance[1]), instance[2]) == ("frozen", second_json, "TEST.pdf")
            assert connection.execute("SELECT draft_id,draft_revision FROM personalized_paper_batches").fetchone() == (draft_id, 2)
            with pytest.raises(sqlite3.IntegrityError, match="immutable"):
                connection.execute("UPDATE personalized_recommendation_revisions SET draft_json='{}'")
            # Current conversions compress the bodies without changing their
            # decoded contents or the assembly lookup columns.
            assert connection.execute(
                """SELECT typeof(d.request_json), typeof(r.draft_json),
                          typeof(i.snapshot_json),
                          d.assembly_revision, d.assembly_class_ids
                   FROM personalized_recommendation_drafts d
                   JOIN personalized_recommendation_revisions r USING (draft_id, revision)
                   JOIN personalized_paper_instances i ON i.draft_id = d.draft_id"""
            ).fetchall() == [("blob", "blob", "blob", "rev-legacy", '["c9"]')]
            connection.execute(
                "INSERT INTO personalized_recommendation_revisions (draft_id, revision, draft_json) VALUES (?, 3, ?)",
                (draft_id, gzip.compress(b'{"n":1}', compresslevel=6, mtime=0)),
            )
            assert connection.execute(
                "SELECT typeof(draft_json) FROM personalized_recommendation_revisions WHERE revision=3"
            ).fetchone() == ("blob",)
            with pytest.raises(sqlite3.IntegrityError):
                connection.execute(
                    "INSERT INTO personalized_recommendation_revisions (draft_id, revision, draft_json) VALUES (?, 4, ?)",
                    (draft_id, b"not-a-gzip-body"),
                )
        conflict_report = run_migrations(target, db_path=conflict_database,
            migrations_dir=manifest_root / target, backup_dir_override=tmp_path / "TEST-conflict-backups")
        assert conflict_report.error is not None
        assert "conflicting recommendation revision bodies" in conflict_report.results[-1].message
        with sqlite3.connect(conflict_database) as connection:
            assert connection.execute("SELECT draft_json FROM personalized_recommendation_drafts").fetchone() == (second_json,)
            assert connection.execute("SELECT COUNT(*) FROM personalized_recommendation_events").fetchone() == (3,)
            assert connection.execute("SELECT resulting_draft_json FROM personalized_recommendation_events WHERE request_token=?", ("c" * 32,)).fetchone() == ("{}",)
            assert connection.execute("SELECT name FROM sqlite_master WHERE name='personalized_recommendation_revisions'").fetchone() is None
        with sqlite3.connect(database) as connection:
            assert connection.execute(
                "SELECT name FROM sqlite_master WHERE name IN "
                "('knowledge_map_batches','knowledge_map_links','knowledge_map_link_sources')"
            ).fetchall() == []
        with sqlite3.connect(database) as connection:
            assert stored_json_text(connection.execute("""SELECT r.draft_json
                FROM personalized_recommendation_drafts d
                JOIN personalized_recommendation_revisions r USING(draft_id,revision)""").fetchone()[0]) == second_json
