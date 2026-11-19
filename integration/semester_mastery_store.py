"""Published semester results; source evidence and the fitting formula stay elsewhere."""
from __future__ import annotations

import json
import pickle
import sqlite3
from contextlib import ExitStack, closing, contextmanager
from dataclasses import dataclass
from hashlib import blake2b
from itertools import chain
from pathlib import Path

from integration.data_generation import source_file_write_state
from question_bank.mastery.current import CURRENT_MASTERY_PARAMETERS, CurrentMastery
from question_bank.mastery.model import week_of
from question_bank.stored_json import encode_stored_blob, stored_blob


_VALUE_PREFIX = b"SMV1\0"
_KEY_STEP_EVIDENCE = "key-step-evidence-v3:"
# Bump when the published projections change. Fitting uses the model's formula version.
_PUBLICATION_VERSION = "semester-mastery-v6"
_PAGE_PREFIX = b"SMP1\0"
_SCOPE_FIELD = b'"scope_revision":'


def _value_contexts(blob):
    return pickle.loads(stored_blob(blob)) if blob is not None else ()


def _read_value(blob, contexts):
    if not blob.startswith(_VALUE_PREFIX):
        return pickle.loads(blob)
    index, body = pickle.loads(blob[len(_VALUE_PREFIX):])
    key, name, version = contexts[index]
    return CurrentMastery(key, name, *body[:4], version, *body[4:])


def _student_blob(student):
    """Keep unused prior-only points packed until a full diagnosis needs them."""
    observed, unobserved = [], []
    for index, point in enumerate(student["weak_points"]):
        if point.get("source_question_refs") or (point.get("evidence_count") or 0) > 0:
            observed.append(point)
        else:
            unobserved.append((index, point))
    payload = student
    if unobserved:
        payload = {**student, "weak_points": observed,
                   "_unobserved_weak_points": encode_stored_blob(
                       pickle.dumps(unobserved, pickle.HIGHEST_PROTOCOL))}
    return encode_stored_blob(pickle.dumps(payload, pickle.HIGHEST_PROTOCOL))


def page_with_shared_scope(content: bytes) -> bytes:
    """Store the position of the empty scope revision for these prepared pages."""
    offset = content.index(_SCOPE_FIELD + b'""') + len(_SCOPE_FIELD)
    return _PAGE_PREFIX + offset.to_bytes(4, "big") + content


def _response_body(blob, scope_revision):
    content = stored_blob(blob)
    if not content.startswith(_PAGE_PREFIX):
        return content
    start = len(_PAGE_PREFIX)
    offset = int.from_bytes(content[start:start + 4], "big") + start + 4
    return b"".join((content[start + 4:offset], json.dumps(scope_revision).encode(), content[offset + 2:]))


def _student_profile(blob, *, include_unobserved):
    student = pickle.loads(stored_blob(blob))
    packed = student.pop("_unobserved_weak_points", None)
    if packed is not None:
        if include_unobserved:
            for index, point in pickle.loads(stored_blob(packed)):
                student["weak_points"].insert(index, point)
    elif not include_unobserved:
        # Compatibility input: old publications stored every point together.
        student["weak_points"] = [point for point in student["weak_points"]
            if point.get("source_question_refs") or (point.get("evidence_count") or 0) > 0]
    return student


def _profile_header(result):
    header = {key: value for key, value in result.items() if key != "students"}
    header["_student_index"] = [{"id": student["student_id"], "student_code": student["student_code"],
        "name": student["student_name"], "class_name": student["class_id"]} for student in result["students"]]
    return header


def _key_step_responses(profile, key_step_data, *, header_only=False):
    if key_step_data is None:
        return
    fields = ("student_id", "student_name", "student_code", "class_id")
    header = {"sessions": key_step_data["sessions"],
              "steps": key_step_data.get("steps") or {},
              "stuck_counts": key_step_data.get("stuck_counts") or {},
              "students": [{field: student[field] for field in fields}
                           for student in key_step_data["students"]],
              "score_profiles": profile["scope"].get("student_score_profiles") or {}}
    rows = () if header_only else key_step_data["rows"].items()
    for student, value in chain((("", header),), rows):
        yield (_KEY_STEP_EVIDENCE + str(student), "key-step-evidence",
               pickle.dumps(value, pickle.HIGHEST_PROTOCOL))


def _publish_student_views(connection, volume_id, kind, students, changes):
    if changes is None:
        connection.execute(
            "DELETE FROM semester_mastery_students WHERE volume_id=? AND view_kind=? "
            "AND student_id NOT IN (SELECT value FROM json_each(?))",
            (volume_id, kind, json.dumps([str(student["student_id"]) for student in students])))
        selected = students
    else:
        ids = changes.overview_ids if kind == "overview" else changes.student_ids
        selected = (student for student in students if str(student["student_id"]) in ids)
    connection.executemany(
        "INSERT INTO semester_mastery_students (volume_id,view_kind,student_id,result_blob) VALUES(?,?,?,?) "
        "ON CONFLICT(volume_id,view_kind,student_id) DO UPDATE SET result_blob=excluded.result_blob "
        "WHERE result_blob IS NOT excluded.result_blob",
        ((volume_id, kind, student["student_id"], _student_blob(student)) for student in selected))


def _publish_responses(connection, volume_id, rows, *, replace_prefixes=None, obsolete=()):
    written = []
    for request_key, validity, content in rows:
        written.append(str(request_key))
        connection.execute(
            "INSERT INTO semester_mastery_responses (volume_id,request_key,validity,content) VALUES(?,?,?,?) "
            "ON CONFLICT(volume_id,request_key) DO UPDATE SET content=excluded.content,validity=excluded.validity "
            "WHERE content IS NOT excluded.content OR validity IS NOT excluded.validity",
            (volume_id, str(request_key), validity, encode_stored_blob(content)))
    for prefix in ("",) if replace_prefixes is None else replace_prefixes:
        connection.execute(
            "DELETE FROM semester_mastery_responses WHERE volume_id=? AND request_key GLOB ? "
            "AND request_key NOT IN (SELECT value FROM json_each(?))",
            (volume_id, prefix + "*", json.dumps([key for key in written if key.startswith(prefix)])))
    connection.executemany(
        "DELETE FROM semester_mastery_responses WHERE volume_id=? AND request_key=?",
        ((volume_id, key) for key in obsolete))


@dataclass(frozen=True)
class PublicationChanges:
    student_ids: set[str]
    overview_ids: set[str]
    score_ids: set[str]
    removed: set[str]
    classes: set[str]
    removed_classes: set[str]
    keep_step_rows: bool
    keep_portraits: bool
    keep_causes: bool
    shared_score_profiles_changed: bool


def _student_changes(grading, revision, old_revision, basis, old_basis, exam_positions):
    # Compare the same source revision used to request publication. Only roster
    # and individually tracked assessment writes can use the narrow path.
    old, current = json.loads(old_revision), json.loads(revision)
    if (old[:2] != current[:2] or old[2][:2] != current[2][:2]
            or old[4:] != current[4:] or old_basis[0] != basis[0]):
        return None
    current_sessions, old_sessions = dict(current[3]), dict(old[3])
    if current_sessions.keys() != old_sessions.keys():
        return None
    score_ids, changed_sessions = set(), set()
    for sid, current_version in current_sessions.items():
        coarse = current_version - old_sessions[sid]
        if coarse == 0:
            continue
        before, after = old_basis[1][str(sid)], basis[1][str(sid)]
        if coarse <= 0 or coarse != after - before:
            return None
        changed_sessions.add(sid)
        score_ids.update(str(row[0]) for row in grading.execute(
            "SELECT student_id FROM semester_student_revisions WHERE session_id=? AND revision>?",
            (sid, before)))

    roster, old_roster = basis[2], old_basis[2]
    removed = old_roster.keys() - roster.keys()
    roster_edits = {sid for sid in roster if roster[sid] != old_roster.get(sid)}
    identities = {sid for sid in roster if (sid not in old_roster
                                           or roster[sid][0] != old_roster[sid][0])}
    student_ids = score_ids | roster_edits
    # One result can change the ranks/denominator of everyone who sat that exam.
    overview_ids = student_ids | {sid for sid, rows in exam_positions.items()
        if any(row["session_id"] in changed_sessions and row["status"] == "taken" for row in rows)}
    touched = overview_ids | removed
    roster_shape_changed = bool(removed or identities)
    return PublicationChanges(
        student_ids, overview_ids, score_ids | identities, removed,
        {entry[2] for index in (old_roster, roster) for sid in touched if (entry := index.get(sid))},
        {entry[2] for entry in old_roster.values()} - {entry[2] for entry in roster.values()},
        not (changed_sessions or roster_shape_changed),
        not roster_shape_changed,
        not (changed_sessions or roster_shape_changed),
        bool(changed_sessions or roster_shape_changed),
    )


def _cause_revision(directory: Path) -> str:
    from integration.diagnosis_profile_service import _session_error_file_state

    # Include each file's metadata: replacing an older file may leave the
    # directory's newest timestamp unchanged.
    states = [_session_error_file_state(path) for path in sorted(directory.glob("*.json"))]
    return blake2b(json.dumps(states).encode(), digest_size=16).hexdigest()


def source_revision(service, volume_id=None) -> str:
    from integration.diagnosis_profile_service import _QB_VERSION_DOMAINS, _session_error_file_state

    # Publications survive processes. Read durable domain revisions from the
    # same pinned connections as the evidence, never a monitor's local commits.
    identity = []
    with ExitStack() as stack:
        for path, domains, connection in (
            (service.grading_db_path, ("results",),
             service.db._connect() if hasattr(service, "db") else None),
            (service.question_bank_db_path, _QB_VERSION_DOMAINS,
             getattr(service, "question_bank_connection", None)),
        ):
            if connection is None:
                connection = stack.enter_context(closing(sqlite3.connect(
                    path.resolve().as_uri() + "?mode=ro", uri=True)))
            elif path == service.grading_db_path:
                connection = stack.enter_context(closing(connection))
            versions = dict(connection.execute(
                "SELECT domain,version FROM data_versions WHERE domain IN "
                "(SELECT value FROM json_each(?))", (json.dumps(domains),)))
            identity.append((str(path.resolve()),
                             [(domain, int(versions.get(domain, 0))) for domain in domains]))
    files = []
    for path in (service.grading_db_path, service.question_bank_db_path):
        stat = path.stat()
        files.append((stat.st_dev, stat.st_ino))
    directory = service.data_root / "reports" / ".class_analysis"
    database_revision = json.dumps((_PUBLICATION_VERSION, identity, files), separators=(",", ":"))
    if volume_id is None:
        return json.dumps((database_revision, _cause_revision(directory)), separators=(",", ":"))
    # Reads only consult the classified target. A new global write remains
    # visibly refreshing until the worker classifies it, even when no fit is needed.
    store = SemesterMasteryStore(service.question_bank_db_path,
                                 read_connection=getattr(service, "question_bank_connection", None))
    with store._read_transaction() as connection:
        row = connection.execute(
            "SELECT source_revision,observed_revision FROM semester_mastery_updates WHERE volume_id=?",
            (str(volume_id),)).fetchone()
    if row is not None:
        try:
            observed = json.loads(row[1])
        except (TypeError, ValueError):
            observed = None
        if isinstance(observed, list) and observed and observed[0] == database_revision:
            watched, file_write = source_file_write_state(directory)
            # Offline readers have no in-process signal. Check only files in
            # this saved semester target, with no directory enumeration.
            if file_write is None and (watched or all(
                _session_error_file_state(Path(state[0])) == tuple(state)
                for state in json.loads(row[0])[-1]
            )):
                return str(row[0])
    return json.dumps(("unclassified", database_revision), separators=(",", ":"))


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
        shared = (identity, bank_versions.get("materials_global", 0),
                  grading_versions.get("mastery-global", 0))
        if grading_versions.get("mastery-tracking") != 1:
            raise RuntimeError("按学期更新需要先完成考试数据库升级。")
        directory = service.data_root / "reports" / ".class_analysis"
        return {volume: json.dumps((_PUBLICATION_VERSION, volume, shared,
                    [(sid, grading_versions.get(f"mastery-session:{sid}", 0)) for sid in ids],
                    linked[volume], training[volume],
                    [_session_error_file_state(directory / f"{sid}.json") for sid in ids]),
                    separators=(",", ":")) for volume, ids in sessions.items()}


def publication_identity(db_path, volume_id, *, read_connection=None):
    """Cheap read of the volume's publication row; None when absent."""
    if not volume_id:
        return None
    return SemesterMasteryStore(db_path, read_connection=read_connection).publication_identity(str(volume_id))


def _matches_target(publication, revision, parameter_version):
    # natural_week records when these values were calculated. Only a new
    # source or parameter version settles whether a publication is current.
    return (publication is not None and publication[0] == revision
            and publication[2] == parameter_version)


class SemesterMasteryStore:
    def __init__(self, db_path: Path, *, read_connection: sqlite3.Connection | None = None):
        self.db_path = Path(db_path)
        self._read_connection = read_connection

    def _connect(self, *, writable=False):
        uri = self.db_path.resolve().as_uri() + ("?mode=rw" if writable else "?mode=ro")
        connection = sqlite3.connect(uri, uri=True, timeout=5)
        connection.execute("PRAGMA foreign_keys=ON")
        return connection

    @contextmanager
    def _read_transaction(self):
        if self._read_connection is not None:
            yield self._read_connection
        else:
            with closing(self._connect()) as connection:
                connection.execute("BEGIN")
                yield connection

    def read(self, volume_id, revision, parameters, *, prediction_week=None,
             student_ids=None, include_unobserved=True, target_keys=(), allow_stale=True):
        """None means not published. An empty dict is a published empty semester.

        A stale publication still answers: the caller flags the response for
        background refresh instead of waiting for the publish job.
        """
        with self._read_transaction() as connection:
            publication = connection.execute(
                "SELECT source_revision,natural_week,parameter_version,value_contexts_blob "
                "FROM semester_mastery_publications WHERE volume_id=?", (volume_id,),
            ).fetchone()
            if publication is None or (prediction_week is not None and publication[1] != prediction_week):
                return None
            stale = not _matches_target(publication, revision, parameters.version)
            if stale and not allow_stale:
                return None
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
        """Classify the sources and return semesters whose publication is already current."""
        rows = []
        for volume in sorted(set(volumes)):
            source = revision[volume] if isinstance(revision, dict) else revision
            rows.append((volume, source, week_of(as_of), CURRENT_MASTERY_PARAMETERS.version,
                         observed_revision if observed_revision is not None else source))
        with closing(self._connect(writable=True)) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            publications = {row[0]: tuple(row[1:]) for row in connection.execute(
                "SELECT volume_id,source_revision,natural_week,parameter_version "
                "FROM semester_mastery_publications")}
            connection.executemany(
                "INSERT INTO semester_mastery_updates "
                "(volume_id,source_revision,natural_week,parameter_version,observed_revision) VALUES(?,?,?,?,?) "
                "ON CONFLICT(volume_id) DO UPDATE SET "
                "natural_week=CASE WHEN source_revision<>excluded.source_revision "
                "OR parameter_version<>excluded.parameter_version THEN excluded.natural_week ELSE natural_week END,"
                "source_revision=excluded.source_revision,"
                "parameter_version=excluded.parameter_version,observed_revision=excluded.observed_revision,"
                "requested_at=CASE WHEN source_revision<>excluded.source_revision "
                "OR parameter_version<>excluded.parameter_version "
                "THEN datetime('now') ELSE requested_at END "
                "WHERE source_revision<>excluded.source_revision OR observed_revision<>excluded.observed_revision "
                "OR parameter_version<>excluded.parameter_version",
                rows,
            )
        return [volume for volume, source, _, parameters, _ in rows
                if _matches_target(publications.get(volume), source, parameters)]

    def reusable_fit(self, volume_id, inputs):
        """Exact input comparison during publication work; no hashing or page-time scan."""
        with closing(self._connect()) as connection:
            connection.execute("BEGIN")
            row = connection.execute(
                "SELECT fit_inputs_blob,source_revision,natural_week,parameter_version,published_at,value_contexts_blob "
                "FROM semester_mastery_publications WHERE volume_id=?", (volume_id,)).fetchone()
            if row is None or row[0] is None:
                return None
            saved = pickle.loads(stored_blob(row[0]))
            # Older static fits stored the calendar week in the first slot.
            start = 0 if inputs[1].varies_by_week else 1
            if saved is None or saved[start:] != inputs[start:]:
                return None
            contexts = _value_contexts(row[5])
            values = {(str(student), str(key)): _read_value(blob, contexts) for student, key, blob in connection.execute(
                "SELECT student_id,stable_key,result_blob FROM semester_mastery_values "
                "WHERE volume_id=? ORDER BY student_id,stable_key", (volume_id,))}
            return values, tuple(row[1:5])

    def student_changes(self, volume_id, revision, grading, resolved, reused_from):
        """Use durable source counters and the already resolved roster."""
        current = json.loads(revision)
        sessions = [sid for sid, _version in current[3]]
        domains = {f"mastery-students:{sid}": str(sid) for sid in (0, *sessions)}
        versions = dict(grading.execute(
            "SELECT domain,version FROM data_versions WHERE domain IN (SELECT value FROM json_each(?))",
            (json.dumps(list(domains)),)))
        revisions = {sid: versions.get(domain, 0) for domain, sid in domains.items()}
        basis = (current[2][2] - revisions.pop("0"), revisions,
                 {str(s["id"]): [s["student_code"], s["name"], s["class_name"], s["created_at"]]
                  for s in resolved.students})
        source = json.dumps(basis, ensure_ascii=False, separators=(",", ":"))
        if reused_from is None:
            return source, None
        with self._read_transaction() as connection:
            row = connection.execute(
                "SELECT source_revision,natural_week,parameter_version,published_at,student_source,scope_revision "
                "FROM semester_mastery_publications WHERE volume_id=?", (volume_id,)).fetchone()
        if row is None or tuple(row[:4]) != reused_from or row[4] is None or row[5] is None:
            return source, None
        try:
            changes = _student_changes(grading, revision, row[0], basis, json.loads(row[4]),
                                       resolved.exam_positions)
        except (IndexError, KeyError, TypeError, ValueError):
            changes = None  # An older or incomplete basis requires a full publication.
        return source, changes

    def read_profile(self, volume_id, revision, select_students, *, view_kind,
                     include_unobserved=True, include_mastery=True, allow_stale=True):
        """Read selected students and their mastery from one published transaction."""
        column = "profile_blob" if view_kind == "diagnosis" else "overview_blob"
        with self._read_transaction() as connection:
            row = connection.execute(
                f"SELECT {column},source_revision,natural_week,parameter_version,value_contexts_blob FROM semester_mastery_publications "
                "WHERE volume_id=?",
                (volume_id,),
            ).fetchone()
            if row is None or row[0] is None:
                return None
            stale = not _matches_target(row[1:4], revision, CURRENT_MASTERY_PARAMETERS.version)
            if stale and not allow_stale:
                return None
            contexts = _value_contexts(row[4]) if include_mastery else ()
            metadata = pickle.loads(stored_blob(row[0]))
            selected = select_students(metadata)
            ids = json.dumps(selected)
            students = {}
            for student, blob in connection.execute(
                "SELECT student_id,result_blob FROM semester_mastery_students "
                "WHERE volume_id=? AND view_kind=? AND student_id IN (SELECT value FROM json_each(?))",
                (volume_id, view_kind, ids)):
                students[str(student)] = _student_profile(
                    blob, include_unobserved=include_unobserved)
            mastery = {(str(student), str(key)): _read_value(blob, contexts) for student, key, blob in connection.execute(
                "SELECT student_id,stable_key,result_blob FROM semester_mastery_values "
                "WHERE volume_id=? AND observation_count>0 "
                "AND student_id IN (SELECT value FROM json_each(?)) "
                "ORDER BY student_id,stable_key", (volume_id, ids))} if include_mastery else None
            # Student blobs already contain every target, including priors.
            # Only observed values participate in aggregate_current_mastery.
            metadata["students"] = [students[student] for student in selected]
            return (metadata, mastery), stale

    def read_assembly(self, volume_id, revision, *, session_ids, student_ids,
                      include_sources=False, include_error_details=True):
        """Read the published cause projection for the requested exam/student scope."""
        with self._read_transaction() as connection:
            source_column = ",profile_blob" if include_sources else ""
            row = connection.execute(
                "SELECT source_revision,natural_week,parameter_version,assembly_ready " + source_column + " "
                "FROM semester_mastery_publications WHERE volume_id=?", (volume_id,),
            ).fetchone()
            if row is None or not row[3]:
                return None
            stale = not _matches_target(row, revision, CURRENT_MASTERY_PARAMETERS.version)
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
            columns = ("kind,category,pattern,pattern_status,step_id,step_ids_json"
                       if include_error_details else "category")
            distinct = "" if include_error_details else "DISTINCT "
            order = "record_order" if include_error_details else "category"
            for error_row in connection.execute(
                    f"SELECT {distinct}session_id,student_id,question_id,{columns} "
                    "FROM semester_assembly_error_records "
                    "WHERE volume_id=? AND session_id IN (SELECT value FROM json_each(?)) "
                    "AND student_id IN (SELECT value FROM json_each(?)) "
                    f"ORDER BY session_id,student_id,question_id,{order}",
                    (volume_id, sessions, students)):
                sid, student, qid = error_row[:3]
                if include_error_details:
                    kind, category, pattern, status, step, steps = error_row[3:]
                    record = {"kind": kind, "category": category, "pattern": pattern,
                              "pattern_status": status, "step_id": step, "step_ids": json.loads(steps)}
                else:
                    record = {"category": error_row[3]}
                errors.setdefault((int(sid), int(student), str(qid)), []).append(record)
            result = (availability, errors)
            if include_sources:
                profile = pickle.loads(stored_blob(row[4])) if row[4] is not None else {}
                result = (*result, profile.get("_exam_source_metadata") or {})
            return result, stale

    def read_key_step_evidence(self, volume_id, revision, select_students):
        """Read the small scope index and only selected students' point records."""
        with closing(self._connect()) as connection:
            connection.execute("BEGIN")
            row = connection.execute(
                "SELECT p.source_revision,p.natural_week,p.parameter_version,r.content "
                "FROM semester_mastery_publications p JOIN semester_mastery_responses r USING(volume_id) "
                "WHERE p.volume_id=? AND r.request_key=?",
                (volume_id, _KEY_STEP_EVIDENCE)).fetchone()
            if row is None:
                return None
            stale = not _matches_target(row, revision, CURRENT_MASTERY_PARAMETERS.version)
            metadata = pickle.loads(stored_blob(row[3]))
            selected = set(select_students(metadata))
            metadata["students"] = [student for student in metadata["students"]
                                    if str(student["student_id"]) in selected]
            metadata["rows"] = {
                str(key)[len(_KEY_STEP_EVIDENCE):]: pickle.loads(stored_blob(blob))
                for key, blob in connection.execute(
                    "SELECT request_key,content FROM semester_mastery_responses "
                    "WHERE volume_id=? AND request_key IN (SELECT value FROM json_each(?))",
                    (volume_id, json.dumps([_KEY_STEP_EVIDENCE + student for student in sorted(selected)])))}
            return metadata, stale

    def read_response(self, volume_id, request_key, revision, *, allow_stale=True, validity=None):
        """((content, validity), stale) like read/read_profile, or None."""
        with self._read_transaction() as connection:
            row = connection.execute(
                "SELECT source_revision,natural_week,parameter_version,scope_revision "
                "FROM semester_mastery_publications WHERE volume_id=?", (volume_id,),
            ).fetchone()
            if row is None:
                return None
            stale = not _matches_target(row, revision, CURRENT_MASTERY_PARAMETERS.version)
            if stale and not allow_stale:
                return None
            saved = connection.execute(
                "SELECT content,validity FROM semester_mastery_responses "
                "WHERE volume_id=? AND request_key=? AND (? IS NULL OR validity=?)",
                (volume_id, request_key, validity, validity)).fetchone()
            if saved is None:
                return None
            return (_response_body(saved[0], row[3]), saved[1]), stale

    def read_personal_portrait(self, volume_id, session_id):
        """Published per-exam portrait rows for one session, or None.

        Content is {student_id: {knowledge_key: {tier, observation_count,
        full_correct_count, recent_trend}}} computed at publish time.
        """
        with closing(self._connect()) as connection:
            row = connection.execute(
                "SELECT content FROM semester_mastery_responses "
                "WHERE volume_id=? AND request_key=?",
                (str(volume_id), f"personal-portrait:{int(session_id)}")).fetchone()
        if row is None:
            return None
        return pickle.loads(stored_blob(row[0]))

    def publication_identity(self, volume_id):
        """(source_revision, natural_week, parameter_version, published_at) or None."""
        with self._read_transaction() as connection:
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
                "OR u.parameter_version<>p.parameter_version "
                "OR p.assembly_ready=0 OR p.value_contexts_blob IS NULL "
                "OR NOT EXISTS (SELECT 1 FROM semester_mastery_responses r WHERE r.volume_id=u.volume_id "
                "AND r.validity<>'key-step-evidence') "
                "OR NOT EXISTS (SELECT 1 FROM semester_mastery_responses r WHERE r.volume_id=u.volume_id "
                "AND r.request_key=?) "
                "OR NOT EXISTS (SELECT 1 FROM semester_mastery_responses r WHERE r.volume_id=u.volume_id "
                "AND r.request_key='personal-portrait:index') "
                "ORDER BY u.volume_id", (_KEY_STEP_EVIDENCE,))]

    def volumes(self):
        with closing(self._connect()) as connection:
            return [str(row[0]) for row in connection.execute(
                "SELECT volume_id FROM semester_mastery_updates ORDER BY volume_id")]

    def publish(self, volume_id, revision, as_of, values, *, profile, overview, assembly_data,
                mastery_inputs=None, reused_from=None, key_step_data=None, page_responses=(),
                student_source=None, changes=None, obsolete_pages=()):
        from integration.wrong_question_selection import SUMMARY_PREFIX, prepare_summaries

        wrong_book_rows = ()
        if changes is None or changes.score_ids:
            wrong_book = profile if changes is None else {**profile, "students": [
                student for student in profile["students"] if str(student["student_id"]) in changes.score_ids]}
            with closing(self._connect()) as source:
                wrong_book_rows = prepare_summaries(wrong_book, source, db_path=self.db_path, volume_id=volume_id)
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
            if not _matches_target(target, revision, CURRENT_MASTERY_PARAMETERS.version):
                return False
            keep_values = (
                reused_from is not None and tuple(target[3:7]) == reused_from
                and target[7] is not None)
            if changes is not None and not keep_values:
                return False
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
            metadata = []
            for kind, result in (("diagnosis", profile), ("overview", overview)):
                metadata.append(encode_stored_blob(pickle.dumps(_profile_header(result), pickle.HIGHEST_PROTOCOL)))
            connection.execute(
                "INSERT INTO semester_mastery_publications "
                "(volume_id,source_revision,natural_week,parameter_version,profile_blob,overview_blob,fit_inputs_blob,"
                "value_contexts_blob,assembly_ready,student_source,scope_revision) VALUES(?,?,?,?,?,?,?,?,1,?,?) "
                "ON CONFLICT(volume_id) DO UPDATE SET source_revision=excluded.source_revision,"
                "natural_week=excluded.natural_week,parameter_version=excluded.parameter_version,"
                "profile_blob=excluded.profile_blob,overview_blob=excluded.overview_blob,"
                "fit_inputs_blob=COALESCE(excluded.fit_inputs_blob,semester_mastery_publications.fit_inputs_blob),"
                "value_contexts_blob=excluded.value_contexts_blob,assembly_ready=1,"
                "student_source=excluded.student_source,scope_revision=excluded.scope_revision,"
                "published_at=datetime('now')", (volume_id, *expected, *metadata,
                    None if keep_values else encode_stored_blob(pickle.dumps(mastery_inputs, pickle.HIGHEST_PROTOCOL)),
                    contexts_blob, student_source, profile["scope"]["scope_revision"]),
            )
            prefixes, obsolete = None, ()
            if changes is not None:
                prefixes = ["assembly-"]
                if not changes.keep_step_rows:
                    prefixes.append(_KEY_STEP_EVIDENCE)
                if not changes.keep_portraits:
                    prefixes.append("personal-portrait:")
                obsolete = chain(obsolete_pages, (prefix + sid for sid in changes.removed
                                  for prefix in (SUMMARY_PREFIX, "student-key-steps:")))
                connection.executemany(
                    "DELETE FROM semester_mastery_students WHERE volume_id=? AND view_kind=? AND student_id=?",
                    ((volume_id, kind, sid) for sid in changes.removed for kind in ("diagnosis", "overview")))
            _publish_responses(connection, volume_id, chain(
                _key_step_responses(profile, key_step_data,
                    header_only=changes is not None and changes.keep_step_rows),
                page_responses, wrong_book_rows), replace_prefixes=prefixes, obsolete=obsolete)
            for kind, result in (("diagnosis", profile), ("overview", overview)):
                _publish_student_views(connection, volume_id, kind, result["students"], changes)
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
            if changes is not None and changes.keep_causes:
                return True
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
