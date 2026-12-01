from __future__ import annotations

import sqlite3
import logging
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Literal

from backend.performance.metrics import instrument_sqlite_connection
from backend.schema_migrations import ensure_schema_current
from integration.data_generation import connect_source_writer
from question_bank.relations.bootstrap import (
    bootstrap_governed_knowledge_identities,
)


@contextmanager
def connect(
    db_path: Path,
    *,
    external_connection: sqlite3.Connection | None = None,
    data_root: Path | None = None,
    update_read_models: bool = True,
    projection_write_kind: Literal['materials', 'exam_links', 'manual_tags'] | None = None,
    projection_paper_display: Callable[[], tuple[int, str | None] | None] | None = None,
) -> Iterator[sqlite3.Connection]:
    if external_connection is not None:
        yield external_connection
        return
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = instrument_sqlite_connection(connect_source_writer(db_path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 5000")
    conn.execute("PRAGMA journal_mode = WAL")
    root = Path(data_root) if data_root is not None else db_path.parent.parent
    projection = root / 'cache' / 'question_projection.db'
    maintains = update_read_models and (data_root is not None or db_path.parent.name == 'databases')
    try:
        from question_bank.services.question_projection import (
            ProjectionWrite, active_write_batch, maintain_read_models,
        )
        batch = active_write_batch(db_path)
        starting_source = None
        question_ids: set[int] = set()
        generation = None
        capture = batch is not None or (maintains and
                   (projection_write_kind is not None or projection_paper_display is not None))
        has_projection = (maintains or capture) and projection.is_file()
        if capture and has_projection:
            generation = conn.execute('PRAGMA data_version').fetchone()[0]
        if generation is not None or (maintains and not has_projection):
            starting_source = _material_versions(conn)
        if generation is not None and starting_source is not None:
            conn.create_function('record_projection_question', 1, question_ids.add)
            conn.executescript('''
                CREATE TEMP TRIGGER projection_question_insert AFTER INSERT ON main.question_versions
                BEGIN SELECT record_projection_question(NEW.question_id); END;
                CREATE TEMP TRIGGER projection_question_update AFTER UPDATE ON main.question_versions
                BEGIN SELECT record_projection_question(NEW.question_id); END;
            ''')
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        try:
            if conn.total_changes and (maintains or batch is not None):
                current = _material_versions(conn)
                write = None
                if (starting_source and current and current[0] > starting_source[0]
                        and generation is not None
                        and conn.execute('PRAGMA data_version').fetchone()[0] == generation):
                    # The version interval contains only this connection's writes.
                    # Rolled-back question IDs are harmless extra candidates.
                    paper_display = projection_paper_display() if projection_paper_display else None
                    if projection_write_kind is not None or batch is not None or paper_display is not None:
                        write = ProjectionWrite(starting_source[0], current[0], question_ids,
                                                projection_write_kind or 'materials', paper_display)
                if batch is not None:
                    if write is not None:
                        batch.append(write)
                else:
                    previous = starting_source
                    if projection.is_file():
                        with closing(sqlite3.connect(projection)) as store:
                            try:
                                previous = store.execute('SELECT materials,type_global FROM projection_state WHERE id=1').fetchone()
                            except sqlite3.OperationalError:
                                previous = None
                    if current != previous:
                        maintain_read_models(db_path, data_root, writes=[write] if write else None)
        except Exception:
            # Paid receipts and any earlier explicit commits remain successful.
            logging.getLogger(__name__).warning('题库资料已保存；展示资料未发布，请运行题库展示资料维护。')
        finally:
            conn.close()


def _material_versions(conn: sqlite3.Connection) -> tuple[int, int] | None:
    try:
        values = dict(conn.execute("SELECT domain,version FROM data_versions "
                                   "WHERE domain IN ('materials','materials_global')"))
    except sqlite3.OperationalError:
        return None
    return int(values.get('materials', 0)), int(values.get('materials_global', 0))


def initialize_database(
    db_path: Path,
    *,
    preserve_governed_conflicts: bool = False,
    data_root: Path | None = None,
) -> None:
    """Bring the question bank to the current migration version."""
    ensure_schema_current(
        "question_bank",
        db_path,
        allow_existing_migrations=False,
    )
    with connect(db_path, data_root=data_root) as conn:
        from question_bank.mastery.current import backfill_training_scopes
        backfill_training_scopes(conn)
        bootstrap_governed_knowledge_identities(
            conn,
            preserve_conflicts=preserve_governed_conflicts,
        )
        # The backfill UPDATEs below are write statements even when they change
        # nothing, and every write transaction touches the WAL file (which is
        # part of downstream cache fingerprints). Only run them when a row
        # would actually change.
        if conn.execute(
            """
            SELECT 1 FROM papers
            WHERE (title LIKE '%深圳%'
               OR source_file LIKE '%深圳%'
               OR district IN ('深圳市', '福田区', '罗湖区', '南山区', '宝安区', '龙岗区', '龙华区', '盐田区', '坪山区', '光明区', '大鹏新区'))
              AND (COALESCE(NULLIF(province, ''), '广东省') <> '广东省'
               OR COALESCE(NULLIF(city, ''), '深圳市') <> '深圳市')
            LIMIT 1
            """
        ).fetchone() is not None:
            conn.execute(
                """
                UPDATE papers
                SET province = COALESCE(NULLIF(province, ''), '广东省'),
                    city = COALESCE(NULLIF(city, ''), '深圳市')
                WHERE title LIKE '%深圳%'
                   OR source_file LIKE '%深圳%'
                   OR district IN ('深圳市', '福田区', '罗湖区', '南山区', '宝安区', '龙岗区', '龙华区', '盐田区', '坪山区', '光明区', '大鹏新区')
                """
            )
        if conn.execute(
            """
            SELECT 1 FROM papers
            WHERE COALESCE(semester, '') = ''
              AND (title LIKE '%（上）%' OR title LIKE '%(上)%'
                OR title LIKE '%上学期%' OR title LIKE '%上册%'
                OR title LIKE '%（下）%' OR title LIKE '%(下)%'
                OR title LIKE '%下学期%' OR title LIKE '%下册%')
            LIMIT 1
            """
        ).fetchone() is not None:
            conn.execute(
                """
                UPDATE papers
                SET semester = CASE
                    WHEN title LIKE '%（上）%' OR title LIKE '%(上)%'
                      OR title LIKE '%上学期%' OR title LIKE '%上册%' THEN '上学期'
                    WHEN title LIKE '%（下）%' OR title LIKE '%(下)%'
                      OR title LIKE '%下学期%' OR title LIKE '%下册%' THEN '下学期'
                    ELSE semester
                END
                WHERE COALESCE(semester, '') = ''
                """
            )
        conn.commit()
        from question_bank.services.question_projection import backfill_review_sections
        backfill_review_sections(conn, db_path, data_root)
