"""Published semester results; source evidence and the fitting formula stay elsewhere."""
from __future__ import annotations

import functools
import json
import pickle
import sqlite3
from contextlib import closing
from hashlib import blake2b
from pathlib import Path

from question_bank.mastery.current import CURRENT_MASTERY_PARAMETERS
from question_bank.mastery.model import week_of
from question_bank.stored_json import encode_stored_blob, stored_blob


@functools.cache
def _code_identity() -> str:
    root = Path(__file__).resolve().parents[1]
    items = []
    for name in ("backend", "integration", "question_bank"):
        for path in sorted((root / name).rglob("*")):
            if not path.is_file() or "__pycache__" in path.parts:
                continue
            if path.suffix not in {".py", ".json"}:
                continue
            stat = path.stat()
            items.append((path.relative_to(root).as_posix(), stat.st_size,
                          stat.st_mtime_ns))
    digest = blake2b(digest_size=16)
    for item in sorted(items):
        digest.update(json.dumps(item).encode())
    return digest.hexdigest()


def source_revision(service, *, live=False) -> str:
    from integration.diagnosis_profile_service import _dir_generation, _path_generation, _QB_VERSION_DOMAINS

    identity = (None if live else service.cache_identity) or (
        *_path_generation(service.grading_db_path),
        *_path_generation(service.question_bank_db_path, _QB_VERSION_DOMAINS),
    )
    files = []
    for path in (service.grading_db_path, service.question_bank_db_path):
        stat = path.stat()
        files.append((stat.st_dev, stat.st_ino))
    causes = _dir_generation(service.data_root / "reports" / ".class_analysis")
    return json.dumps(("semester-mastery-v1", identity, files, causes,
                       _code_identity()), separators=(",", ":"))


def publication_identity(db_path, volume_id):
    """Cheap read of the volume's publication row; None when absent."""
    if not volume_id:
        return None
    return SemesterMasteryStore(db_path).publication_identity(str(volume_id))


class SemesterMasteryStore:
    def __init__(self, db_path: Path):
        self.db_path = Path(db_path)

    def _connect(self, *, writable=False):
        uri = self.db_path.resolve().as_uri() + ("?mode=rw" if writable else "?mode=ro")
        connection = sqlite3.connect(uri, uri=True, timeout=5)
        connection.execute("PRAGMA foreign_keys=ON")
        return connection

    def read(self, volume_id, revision, as_of, parameters, *, student_ids=None,
             include_unobserved=True):
        """None means not published. An empty dict is a published empty semester.

        A stale publication still answers: the caller flags the response for
        background refresh instead of waiting for the publish job.
        """
        with closing(self._connect()) as connection:
            connection.execute("BEGIN")
            publication = connection.execute(
                "SELECT source_revision,natural_week,parameter_version "
                "FROM semester_mastery_publications WHERE volume_id=?", (volume_id,),
            ).fetchone()
            if publication is None:
                return None
            stale = publication != (revision, week_of(as_of), parameters.version)
            where = "volume_id=?"
            args = [volume_id]
            if not include_unobserved:
                where += " AND observation_count>0"
            if student_ids is not None:
                ids = sorted(set(str(value) for value in student_ids))
                if not ids:
                    return {}
                # json_each avoids SQLite's parameter limit for a large selection.
                where += " AND student_id IN (SELECT value FROM json_each(?))"
                args.append(json.dumps(ids))
            return {(str(student), str(key)): pickle.loads(blob) for student, key, blob in
                    connection.execute("SELECT student_id,stable_key,result_blob "
                                       f"FROM semester_mastery_values WHERE {where} "
                                       "ORDER BY student_id,stable_key", args)}, stale

    def request(self, volumes, revision, as_of):
        with closing(self._connect(writable=True)) as connection, connection:
            connection.executemany(
                "INSERT INTO semester_mastery_updates "
                "(volume_id,source_revision,natural_week,parameter_version) VALUES(?,?,?,?) "
                "ON CONFLICT(volume_id) DO UPDATE SET "
                "source_revision=excluded.source_revision,natural_week=excluded.natural_week,"
                "parameter_version=excluded.parameter_version,requested_at=datetime('now') "
                "WHERE source_revision<>excluded.source_revision "
                "OR natural_week<>excluded.natural_week OR parameter_version<>excluded.parameter_version",
                ((volume, revision, week_of(as_of), CURRENT_MASTERY_PARAMETERS.version)
                 for volume in sorted(set(volumes))),
            )

    def read_profile(self, volume_id, revision, as_of, select_students, *, view_kind):
        """Read selected students and their mastery from one published transaction."""
        column = "profile_blob" if view_kind == "diagnosis" else "overview_blob"
        with closing(self._connect()) as connection:
            connection.execute("BEGIN")
            row = connection.execute(
                f"SELECT {column},source_revision,natural_week,parameter_version FROM semester_mastery_publications "
                "WHERE volume_id=?",
                (volume_id,),
            ).fetchone()
            if row is None or row[0] is None:
                return None
            stale = tuple(row[1:]) != (revision, week_of(as_of), CURRENT_MASTERY_PARAMETERS.version)
            metadata = pickle.loads(stored_blob(row[0]))
            selected = select_students(metadata)
            ids = json.dumps(selected)
            students = {str(student): pickle.loads(stored_blob(blob)) for student, blob in connection.execute(
                "SELECT student_id,result_blob FROM semester_mastery_students "
                "WHERE volume_id=? AND view_kind=? AND student_id IN (SELECT value FROM json_each(?))",
                (volume_id, view_kind, ids))}
            mastery = {(str(student), str(key)): pickle.loads(blob) for student, key, blob in connection.execute(
                "SELECT student_id,stable_key,result_blob FROM semester_mastery_values "
                "WHERE volume_id=? AND observation_count>0 "
                "AND student_id IN (SELECT value FROM json_each(?)) "
                "ORDER BY student_id,stable_key", (volume_id, ids))}
            # Student blobs already contain every target, including priors.
            # Only observed values participate in aggregate_current_mastery.
            metadata["students"] = [students[student] for student in selected]
            return (metadata, mastery), stale

    def read_response(self, volume_id, request_key, revision, as_of):
        """((content, validity), stale) like read/read_profile, or None."""
        with closing(self._connect()) as connection:
            connection.execute("BEGIN")
            row = connection.execute(
                "SELECT source_revision,natural_week,parameter_version "
                "FROM semester_mastery_publications WHERE volume_id=?", (volume_id,),
            ).fetchone()
            if row is None:
                return None
            stale = tuple(row) != (revision, week_of(as_of),
                                   CURRENT_MASTERY_PARAMETERS.version)
            saved = connection.execute(
                "SELECT content,validity FROM semester_mastery_responses "
                "WHERE volume_id=? AND request_key=?",
                (volume_id, request_key)).fetchone()
            if saved is None:
                return None
            return (stored_blob(saved[0]), saved[1]), stale

    def save_responses(self, volume_id, revision, rows):
        """Store page responses while the publication still matches revision."""
        with closing(self._connect(writable=True)) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT source_revision FROM semester_mastery_publications "
                "WHERE volume_id=?", (volume_id,)).fetchone()
            if row is None or row[0] != revision:
                return False
            connection.executemany(
                "INSERT OR REPLACE INTO semester_mastery_responses "
                "(volume_id,request_key,validity,content) VALUES(?,?,?,?)",
                ((volume_id, str(key), validity, sqlite3.Binary(encode_stored_blob(content)))
                 for key, validity, content in rows),
            )
        return True

    def publication_identity(self, volume_id):
        """(source_revision, natural_week, parameter_version, published_at) or None."""
        with closing(self._connect()) as connection:
            row = connection.execute(
                "SELECT source_revision,natural_week,parameter_version,published_at "
                "FROM semester_mastery_publications WHERE volume_id=?", (str(volume_id),),
            ).fetchone()
            return tuple(row) if row is not None else None

    def pending(self):
        with closing(self._connect()) as connection:
            return [str(row[0]) for row in connection.execute(
                "SELECT u.volume_id FROM semester_mastery_updates u "
                "LEFT JOIN semester_mastery_publications p USING(volume_id) "
                "WHERE p.volume_id IS NULL OR u.source_revision<>p.source_revision "
                "OR u.natural_week<>p.natural_week OR u.parameter_version<>p.parameter_version "
                "ORDER BY u.volume_id")]

    def volumes(self):
        with closing(self._connect()) as connection:
            return [str(row[0]) for row in connection.execute(
                "SELECT volume_id FROM semester_mastery_updates ORDER BY volume_id")]

    def publish(self, volume_id, revision, as_of, values, *, profile, overview):
        # Deleting old derived rows, inserting the complete result, and changing
        # its publication identity are one transaction. A crash preserves the old set.
        with closing(self._connect(writable=True)) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            expected = (revision, week_of(as_of), CURRENT_MASTERY_PARAMETERS.version)
            target = connection.execute(
                "SELECT source_revision,natural_week,parameter_version "
                "FROM semester_mastery_updates WHERE volume_id=?", (volume_id,),
            ).fetchone()
            if target != expected:
                return False
            connection.execute("DELETE FROM semester_mastery_values WHERE volume_id=?", (volume_id,))
            connection.execute("DELETE FROM semester_mastery_students WHERE volume_id=?", (volume_id,))
            connection.execute("DELETE FROM semester_mastery_responses WHERE volume_id=?", (volume_id,))
            metadata = []
            for kind, result in (("diagnosis", profile), ("overview", overview)):
                students = result["students"]
                header = {key: value for key, value in result.items() if key != "students"}
                header["_student_index"] = [{"id": s["student_id"], "student_code": s["student_code"],
                    "name": s["student_name"], "class_name": s["class_id"]} for s in students]
                metadata.append(encode_stored_blob(pickle.dumps(header, pickle.HIGHEST_PROTOCOL)))
            connection.execute(
                "INSERT INTO semester_mastery_publications "
                "(volume_id,source_revision,natural_week,parameter_version,profile_blob,overview_blob) VALUES(?,?,?,?,?,?) "
                "ON CONFLICT(volume_id) DO UPDATE SET source_revision=excluded.source_revision,"
                "natural_week=excluded.natural_week,parameter_version=excluded.parameter_version,"
                "profile_blob=excluded.profile_blob,overview_blob=excluded.overview_blob,"
                "published_at=datetime('now')", (volume_id, *expected, *metadata),
            )
            for kind, result in (("diagnosis", profile), ("overview", overview)):
                connection.executemany(
                    "INSERT INTO semester_mastery_students (volume_id,view_kind,student_id,result_blob) VALUES(?,?,?,?)",
                    ((volume_id, kind, student["student_id"], encode_stored_blob(pickle.dumps(student, pickle.HIGHEST_PROTOCOL)))
                     for student in result["students"]),
                )
            connection.executemany(
                "INSERT INTO semester_mastery_values "
                "(volume_id,student_id,stable_key,observation_count,result_blob) VALUES(?,?,?,?,?)",
                ((volume_id, student, key, value.observation_count,
                  pickle.dumps(value, pickle.HIGHEST_PROTOCOL))
                 for (student, key), value in values.items()),
            )
        return True
