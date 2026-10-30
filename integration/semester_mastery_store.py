"""Published semester results; source evidence and the fitting formula stay elsewhere."""
from __future__ import annotations

import functools
import json
import pickle
import sqlite3
from contextlib import ExitStack, closing
from hashlib import blake2b
from pathlib import Path

from question_bank.mastery.current import CURRENT_MASTERY_PARAMETERS, CurrentMastery
from question_bank.mastery.model import week_of
from question_bank.stored_json import encode_stored_blob, stored_blob


_VALUE_PREFIX = b"SMV1\0"


def _value_contexts(blob):
    return pickle.loads(stored_blob(blob)) if blob is not None else ()


def _read_value(blob, contexts):
    if not blob.startswith(_VALUE_PREFIX):
        return pickle.loads(blob)
    index, body = pickle.loads(blob[len(_VALUE_PREFIX):])
    key, name, version = contexts[index]
    return CurrentMastery(key, name, *body[:4], version, *body[4:])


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


def source_revision(service, volume_id=None, *, live=False) -> str:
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
    observed = json.dumps(("semester-mastery-v1", identity, files, causes,
                           _code_identity()), separators=(",", ":"))
    if volume_id is None:
        return observed
    # Reads only consult the classified target. A new global write remains
    # visibly refreshing until tick classifies it, even when no fit is needed.
    with closing(SemesterMasteryStore(service.question_bank_db_path)._connect()) as connection:
        row = connection.execute(
            "SELECT source_revision,observed_revision FROM semester_mastery_updates WHERE volume_id=?",
            (str(volume_id),)).fetchone()
    if row is not None and row[1] == observed:
        return str(row[0])
    return json.dumps(("unclassified", observed), separators=(",", ":"))


def semester_source_revisions(service, volumes):
    """Classify source metadata once in the background, never in page reads."""
    from question_bank.mastery.current import training_scope
    from integration.diagnosis_profile_service import _session_error_file_state

    with ExitStack() as stack:
        grading = stack.enter_context(closing(service.db._connect()))
        bank = service.question_bank_connection
        if bank is None:
            bank = stack.enter_context(closing(sqlite3.connect(
                service.question_bank_db_path.resolve().as_uri() + "?mode=ro", uri=True)))
        grading_versions = dict(grading.execute("SELECT domain,version FROM data_versions"))
        bank_versions = dict(bank.execute("SELECT domain,version FROM data_versions"))
        sessions = {str(volume): [] for volume in volumes}
        for sid, volume in grading.execute(
                "SELECT id,curriculum_volume_id FROM grading_sessions WHERE is_deleted=0 ORDER BY id"):
            if volume in sessions:
                sessions[volume].append(int(sid))
        linked = {str(volume): [] for volume in volumes}
        owners = {str(sid): volume for volume, ids in sessions.items() for sid in ids}
        rows = bank.execute(
            "SELECT l.grading_session_id,l.source_question_id,l.bank_question_id,l.status,COALESCE(v.version,0) "
            "FROM grading_question_links l LEFT JOIN question_versions v ON v.question_id=l.bank_question_id "
            "WHERE l.grading_session_id IN (SELECT value FROM json_each(?)) "
            "ORDER BY l.grading_session_id,l.source_question_id,l.bank_question_id",
            (json.dumps(list(owners)),))
        for row in rows:
            linked[owners[str(row[0])]].append(tuple(row))
        training = {str(volume): [] for volume in volumes}
        frozen = {}
        for evidence, revision, payload, draft in bank.execute(
                "SELECT evidence_id,source_review_revision,payload_hash,json_extract(source_json,'$.draft_id') "
                "FROM training_evidence_records WHERE status='active' ORDER BY evidence_id"):
            if draft not in frozen:
                frozen[draft] = training_scope(bank, str(draft or ""))
            volume, old_sessions = frozen[draft]
            for current, ids in sessions.items():
                if volume == current or (not volume and old_sessions.intersection(ids)):
                    training[current].append((evidence, int(revision), payload))
        identity = [(str(path.resolve()), path.stat().st_dev, path.stat().st_ino)
                    for path in (service.grading_db_path, service.question_bank_db_path)]
        shared = (identity, _code_identity(), bank_versions.get("materials_global", 0),
                  grading_versions.get("mastery-global", 0))
        if grading_versions.get("mastery-tracking") != 1:
            raise RuntimeError("按学期更新需要先完成考试数据库升级。")
        directory = service.data_root / "reports" / ".class_analysis"
        return {volume: json.dumps(("semester-mastery-v2", volume, shared,
                    [(sid, grading_versions.get(f"mastery-session:{sid}", 0)) for sid in ids],
                    linked[volume], training[volume],
                    [_session_error_file_state(directory / f"{sid}.json") for sid in ids]),
                    separators=(",", ":")) for volume, ids in sessions.items()}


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
             include_unobserved=True, target_keys=()):
        """None means not published. An empty dict is a published empty semester.

        A stale publication still answers: the caller flags the response for
        background refresh instead of waiting for the publish job.
        """
        with closing(self._connect()) as connection:
            connection.execute("BEGIN")
            publication = connection.execute(
                "SELECT source_revision,natural_week,parameter_version,value_contexts_blob "
                "FROM semester_mastery_publications WHERE volume_id=?", (volume_id,),
            ).fetchone()
            if publication is None:
                return None
            stale = publication[:3] != (revision, week_of(as_of), parameters.version)
            contexts = _value_contexts(publication[3])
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
            if target_keys:
                where += " AND stable_key IN (SELECT value FROM json_each(?))"
                args.append(json.dumps(sorted(set(target_keys))))
            return {(str(student), str(key)): _read_value(blob, contexts) for student, key, blob in
                    connection.execute("SELECT student_id,stable_key,result_blob "
                                       f"FROM semester_mastery_values WHERE {where} "
                                       "ORDER BY student_id,stable_key", args)}, stale

    def read_model_observations(self, volume_id, revision):
        """Reuse already published fitting inputs; never substitute a stale population."""
        with closing(self._connect()) as connection:
            row = connection.execute(
                "SELECT fit_inputs_blob FROM semester_mastery_publications "
                "WHERE volume_id=? AND source_revision=? AND parameter_version=?",
                (volume_id, revision, CURRENT_MASTERY_PARAMETERS.version)).fetchone()
        if row is None or row[0] is None:
            return None
        inputs = pickle.loads(stored_blob(row[0]))
        return inputs[4] if inputs is not None else None

    def request(self, volumes, revision, as_of, *, observed_revision=None):
        """Return whether a semester target changed, excluding observation-only writes."""
        rows = []
        for volume in sorted(set(volumes)):
            source = revision[volume] if isinstance(revision, dict) else revision
            rows.append((volume, source, week_of(as_of), CURRENT_MASTERY_PARAMETERS.version,
                         observed_revision if observed_revision is not None else source))
        with closing(self._connect(writable=True)) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            previous = {row[0]: tuple(row[1:]) for row in connection.execute(
                "SELECT volume_id,source_revision,natural_week,parameter_version "
                "FROM semester_mastery_updates")}
            changed = any(previous.get(row[0]) != row[1:4] for row in rows)
            connection.executemany(
                "INSERT INTO semester_mastery_updates "
                "(volume_id,source_revision,natural_week,parameter_version,observed_revision) VALUES(?,?,?,?,?) "
                "ON CONFLICT(volume_id) DO UPDATE SET "
                "source_revision=excluded.source_revision,natural_week=excluded.natural_week,"
                "parameter_version=excluded.parameter_version,observed_revision=excluded.observed_revision,"
                "requested_at=CASE WHEN source_revision<>excluded.source_revision "
                "OR natural_week<>excluded.natural_week OR parameter_version<>excluded.parameter_version "
                "THEN datetime('now') ELSE requested_at END "
                "WHERE source_revision<>excluded.source_revision OR observed_revision<>excluded.observed_revision "
                "OR natural_week<>excluded.natural_week OR parameter_version<>excluded.parameter_version",
                rows,
            )
        return changed

    def reusable_fit(self, volume_id, inputs):
        """Exact input comparison during publication work; no hashing or page-time scan."""
        with closing(self._connect()) as connection:
            connection.execute("BEGIN")
            row = connection.execute(
                "SELECT fit_inputs_blob,source_revision,natural_week,parameter_version,published_at,value_contexts_blob "
                "FROM semester_mastery_publications WHERE volume_id=?", (volume_id,)).fetchone()
            if row is None or row[0] is None or pickle.loads(stored_blob(row[0])) != inputs:
                return None
            contexts = _value_contexts(row[5])
            values = {(str(student), str(key)): _read_value(blob, contexts) for student, key, blob in connection.execute(
                "SELECT student_id,stable_key,result_blob FROM semester_mastery_values "
                "WHERE volume_id=? ORDER BY student_id,stable_key", (volume_id,))}
            return values, tuple(row[1:5])

    def read_profile(self, volume_id, revision, as_of, select_students, *, view_kind):
        """Read selected students and their mastery from one published transaction."""
        column = "profile_blob" if view_kind == "diagnosis" else "overview_blob"
        with closing(self._connect()) as connection:
            connection.execute("BEGIN")
            row = connection.execute(
                f"SELECT {column},source_revision,natural_week,parameter_version,value_contexts_blob FROM semester_mastery_publications "
                "WHERE volume_id=?",
                (volume_id,),
            ).fetchone()
            if row is None or row[0] is None:
                return None
            stale = tuple(row[1:4]) != (revision, week_of(as_of), CURRENT_MASTERY_PARAMETERS.version)
            contexts = _value_contexts(row[4])
            metadata = pickle.loads(stored_blob(row[0]))
            selected = select_students(metadata)
            ids = json.dumps(selected)
            students = {str(student): pickle.loads(stored_blob(blob)) for student, blob in connection.execute(
                "SELECT student_id,result_blob FROM semester_mastery_students "
                "WHERE volume_id=? AND view_kind=? AND student_id IN (SELECT value FROM json_each(?))",
                (volume_id, view_kind, ids))}
            mastery = {(str(student), str(key)): _read_value(blob, contexts) for student, key, blob in connection.execute(
                "SELECT student_id,stable_key,result_blob FROM semester_mastery_values "
                "WHERE volume_id=? AND observation_count>0 "
                "AND student_id IN (SELECT value FROM json_each(?)) "
                "ORDER BY student_id,stable_key", (volume_id, ids))}
            # Student blobs already contain every target, including priors.
            # Only observed values participate in aggregate_current_mastery.
            metadata["students"] = [students[student] for student in selected]
            return (metadata, mastery), stale

    def read_assembly(self, volume_id, revision, as_of, *, session_ids, student_ids):
        """Read the published cause projection for the requested exam/student scope."""
        with closing(self._connect()) as connection:
            connection.execute("BEGIN")
            row = connection.execute(
                "SELECT source_revision,natural_week,parameter_version,assembly_ready "
                "FROM semester_mastery_publications WHERE volume_id=?", (volume_id,),
            ).fetchone()
            if row is None or not row[3]:
                return None
            stale = tuple(row[:3]) != (
                revision, week_of(as_of), CURRENT_MASTERY_PARAMETERS.version)
            sessions = json.dumps(sorted({int(value) for value in session_ids}))
            students = json.dumps(sorted({str(value) for value in student_ids}))
            availability = {
                (int(sid), str(qid)): {"status": status, "reasons_by_student": {}}
                for sid, qid, status in connection.execute(
                    "SELECT session_id,question_id,status FROM semester_assembly_cause_questions "
                    "WHERE volume_id=? AND session_id IN (SELECT value FROM json_each(?)) "
                    "ORDER BY session_id,question_id", (volume_id, sessions))}
            for sid, qid, student, reason in connection.execute(
                    "SELECT session_id,question_id,student_id,reason FROM semester_assembly_cause_students "
                    "WHERE volume_id=? AND session_id IN (SELECT value FROM json_each(?)) "
                    "AND student_id IN (SELECT value FROM json_each(?)) "
                    "ORDER BY session_id,question_id,student_id", (volume_id, sessions, students)):
                availability[(int(sid), str(qid))]["reasons_by_student"][int(student)] = reason
            errors = {}
            for sid, student, qid, kind, category, pattern, status, step, steps in connection.execute(
                    "SELECT session_id,student_id,question_id,kind,category,pattern,pattern_status,step_id,step_ids_json "
                    "FROM semester_assembly_error_records "
                    "WHERE volume_id=? AND session_id IN (SELECT value FROM json_each(?)) "
                    "AND student_id IN (SELECT value FROM json_each(?)) "
                    "ORDER BY session_id,student_id,question_id,record_order",
                    (volume_id, sessions, students)):
                errors.setdefault((int(sid), int(student), str(qid)), []).append({
                    "kind": kind, "category": category, "pattern": pattern,
                    "pattern_status": status, "step_id": step, "step_ids": json.loads(steps),
                })
            return (availability, errors), stale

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

    def save_responses(self, volume_id, revision, as_of, rows):
        """Save only for the still-current publication and classified semester target."""
        with closing(self._connect(writable=True)) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            expected = (revision, week_of(as_of), CURRENT_MASTERY_PARAMETERS.version)
            row = connection.execute(
                "SELECT p.source_revision,p.natural_week,p.parameter_version,"
                "u.source_revision,u.natural_week,u.parameter_version "
                "FROM semester_mastery_publications p "
                "JOIN semester_mastery_updates u USING(volume_id) "
                "WHERE p.volume_id=?", (volume_id,)).fetchone()
            if row is None or tuple(row[:3]) != expected or tuple(row[3:]) != expected:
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
                "OR p.assembly_ready=0 OR p.value_contexts_blob IS NULL "
                "OR NOT EXISTS (SELECT 1 FROM semester_mastery_responses r WHERE r.volume_id=u.volume_id) "
                "ORDER BY u.volume_id")]

    def volumes(self):
        with closing(self._connect()) as connection:
            return [str(row[0]) for row in connection.execute(
                "SELECT volume_id FROM semester_mastery_updates ORDER BY volume_id")]

    def publish(self, volume_id, revision, as_of, values, *, profile, overview, assembly_data,
                mastery_inputs=None, reused_from=None):
        # Retain reused values only while their publication is still current.
        # Values, student views and publication identity stay in one transaction.
        with closing(self._connect(writable=True)) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            expected = (revision, week_of(as_of), CURRENT_MASTERY_PARAMETERS.version)
            target = connection.execute(
                "SELECT u.source_revision,u.natural_week,u.parameter_version,"
                "p.source_revision,p.natural_week,p.parameter_version,p.published_at,p.value_contexts_blob "
                "FROM semester_mastery_updates u LEFT JOIN semester_mastery_publications p USING(volume_id) "
                "WHERE u.volume_id=?", (volume_id,),
            ).fetchone()
            if target is None or tuple(target[:3]) != expected:
                return False
            keep_values = (
                reused_from is not None and tuple(target[3:7]) == reused_from
                and target[7] is not None)
            contexts, context_index = [], {}
            if keep_values:
                contexts_blob = target[7]
            else:
                for value in values.values():
                    context = (value.stable_key, value.display_name, value.parameter_version)
                    if context not in context_index:
                        context_index[context] = len(contexts)
                        contexts.append(context)
                contexts_blob = encode_stored_blob(
                    pickle.dumps(tuple(contexts), pickle.HIGHEST_PROTOCOL))
            if not keep_values:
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
                "(volume_id,source_revision,natural_week,parameter_version,profile_blob,overview_blob,fit_inputs_blob,"
                "value_contexts_blob,assembly_ready) VALUES(?,?,?,?,?,?,?,?,1) "
                "ON CONFLICT(volume_id) DO UPDATE SET source_revision=excluded.source_revision,"
                "natural_week=excluded.natural_week,parameter_version=excluded.parameter_version,"
                "profile_blob=excluded.profile_blob,overview_blob=excluded.overview_blob,fit_inputs_blob=excluded.fit_inputs_blob,"
                "value_contexts_blob=excluded.value_contexts_blob,assembly_ready=1,"
                "published_at=datetime('now')", (volume_id, *expected, *metadata,
                    encode_stored_blob(pickle.dumps(mastery_inputs, pickle.HIGHEST_PROTOCOL)), contexts_blob),
            )
            for kind, result in (("diagnosis", profile), ("overview", overview)):
                connection.executemany(
                    "INSERT INTO semester_mastery_students (volume_id,view_kind,student_id,result_blob) VALUES(?,?,?,?)",
                    ((volume_id, kind, student["student_id"], encode_stored_blob(pickle.dumps(student, pickle.HIGHEST_PROTOCOL)))
                     for student in result["students"]),
                )
            if not keep_values:
                def value_rows():
                    for (student, key), value in values.items():
                        fields = value.__reduce__()[1]
                        index = context_index[(fields[0], fields[1], fields[6])]
                        body = fields[2:6] + fields[7:]
                        blob = _VALUE_PREFIX + pickle.dumps((index, body), pickle.HIGHEST_PROTOCOL)
                        yield volume_id, student, key, value.observation_count, blob
                connection.executemany(
                    "INSERT INTO semester_mastery_values "
                    "(volume_id,student_id,stable_key,observation_count,result_blob) VALUES(?,?,?,?,?)",
                    value_rows(),
                )
            availability, errors = assembly_data
            connection.execute(
                "DELETE FROM semester_assembly_cause_questions WHERE volume_id=?", (volume_id,))
            connection.execute(
                "DELETE FROM semester_assembly_error_records WHERE volume_id=?", (volume_id,))
            connection.executemany(
                "INSERT INTO semester_assembly_cause_questions "
                "(volume_id,session_id,question_id,status) VALUES(?,?,?,?)",
                ((volume_id, sid, qid, item["status"])
                 for (sid, qid), item in availability.items()))
            connection.executemany(
                "INSERT INTO semester_assembly_cause_students "
                "(volume_id,session_id,question_id,student_id,reason) VALUES(?,?,?,?,?)",
                ((volume_id, sid, qid, str(student), reason)
                 for (sid, qid), item in availability.items()
                 for student, reason in item["reasons_by_student"].items()))
            connection.executemany(
                "INSERT INTO semester_assembly_error_records "
                "(volume_id,session_id,student_id,question_id,record_order,kind,category,pattern,"
                "pattern_status,step_id,step_ids_json) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                ((volume_id, sid, str(student), qid, order,
                  item.get("kind"), item.get("category"), item.get("pattern"),
                  item.get("pattern_status"), item.get("step_id"),
                  json.dumps(item.get("step_ids") or [], ensure_ascii=False))
                 for (sid, student, qid), items in errors.items()
                 for order, item in enumerate(items)))
        return True
