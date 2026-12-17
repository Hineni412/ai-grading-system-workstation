"""Published semester results; source evidence and the fitting formula stay elsewhere."""
from __future__ import annotations

import json
import pickle
import sqlite3
from collections import defaultdict
from contextlib import ExitStack, closing, contextmanager
from dataclasses import asdict, dataclass
from hashlib import blake2b
from itertools import chain
from pathlib import Path

from integration.data_generation import read_live_row, read_live_rows, source_file_write_state
from question_bank.mastery.current import (
    CURRENT_MASTERY_PARAMETERS, CurrentMastery, CurrentMasteryCalculator, mastery_fit_basis, training_scope,
)
from question_bank.mastery.model import week_of
from question_bank.stored_json import encode_stored_blob, stored_blob


_VALUE_PREFIX = b"SMV1\0"
_KEY_STEP_EVIDENCE = "key-step-evidence-v5:"
# Bump when the published projections change. Fitting uses the model's formula version.
_PUBLICATION_VERSION = "semester-mastery-v14"
_PAGE_PREFIX = b"SMP1\0"
_SCOPE_FIELD = b'"scope_revision":'


def _value_contexts(blob):
    return pickle.loads(stored_blob(blob)) if blob is not None else ()


def _read_value(blob, contexts):
    if not blob.startswith(_VALUE_PREFIX):
        return pickle.loads(blob)
    index, body = pickle.loads(blob[len(_VALUE_PREFIX):])
    key, name, version = contexts[index]
    # New optional fields are appended so older packed bodies still construct.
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
    traces = key_step_data.get("traces") or {}
    mastery = key_step_data.get("step_mastery") or {}
    rows = () if header_only else (
        (sid, (key_step_data["rows"].get(sid, []), traces.get(sid, []), mastery.get(sid, [])))
        for sid in key_step_data["rows"].keys() | traces.keys() | mastery.keys())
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


def _publish_responses(connection, volume_id, rows, *, replace_prefixes=None, obsolete=(), retained=()):
    written = list(retained)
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
    cause_sessions: set[int]
    shared_score_profiles_changed: bool


def _student_changes(revision, old_revision, roster, old_roster, exam_positions):
    old, current = json.loads(old_revision), json.loads(revision)
    if (old[:2] != current[:2] or old[2][:2] != current[2][:2]
            or old[4] != current[4]):
        return None
    current_sessions, old_sessions = dict(current[3]), dict(old[3])
    if current_sessions.keys() != old_sessions.keys():
        return None
    score_ids, rank_sessions, cause_sessions, cause_students = set(), set(), set(), set()
    exam_labels_changed = False
    for sid, exam in current_sessions.items():
        before = old_sessions[sid]
        people, old_people = exam[4], before[4]
        students = people.keys() | old_people.keys()
        if exam[:4] != before[:4]:
            score_ids.update(students)
            exam_labels_changed |= exam[:2] != before[:2]
        else:
            score_ids.update(student for student in students if people.get(student) != old_people.get(student))
        if any(people.get(student, [None])[0] != old_people.get(student, [None])[0] for student in students):
            rank_sessions.add(sid)
        if exam[5:] != before[5:]:
            cause_sessions.add(sid)
            cause_students.update(student for student in exam[5].keys() | before[5].keys()
                                  if exam[5].get(student) != before[5].get(student))
    removed = old_roster.keys() - roster.keys()
    roster_edits = {sid for sid in roster if roster[sid] != old_roster.get(sid)}
    identities = {sid for sid in roster if (sid not in old_roster
                                           or roster[sid][0] != old_roster[sid][0])}
    student_ids = score_ids | cause_students | roster_edits
    # One result can change the ranks/denominator of everyone who sat that exam.
    overview_ids = student_ids | {sid for sid, rows in exam_positions.items()
        if any(row["session_id"] in rank_sessions and row["status"] == "taken" for row in rows)}
    touched = overview_ids | removed
    roster_shape_changed = bool(removed or identities)
    return PublicationChanges(
        student_ids, overview_ids, score_ids | cause_students | identities, removed,
        {entry[2] for index in (old_roster, roster) for sid in touched if (entry := index.get(sid))},
        {entry[2] for entry in old_roster.values()} - {entry[2] for entry in roster.values()},
        not (score_ids or roster_shape_changed),
        cause_sessions,
        bool(rank_sessions or exam_labels_changed or roster_shape_changed),
    )


def _cause_revision(directory: Path) -> str:
    from integration.diagnosis_profile_service import _session_error_file_state

    # Include each file's metadata: replacing an older file may leave the
    # directory's newest timestamp unchanged.
    states = [_session_error_file_state(path) for path in sorted(directory.glob("*.json"))]
    return blake2b(json.dumps(states).encode(), digest_size=16).hexdigest()


def _database_revision(grading_path, bank_path, *, snapshot=None):
    from integration.diagnosis_profile_service import _QB_VERSION_DOMAINS

    # 发布时从已固定的事务读取。浏览名单只需在已有只读连接上核对相同的持久版本。
    query = "SELECT domain,version FROM data_versions WHERE domain IN (SELECT value FROM json_each(?))"
    identity = []
    files = []
    with ExitStack() as stack:
        for path, domains, connection in (
            (grading_path, ("results",), snapshot.db._connect() if hasattr(snapshot, "db") else None),
            (bank_path, _QB_VERSION_DOMAINS, getattr(snapshot, "question_bank_connection", None)),
        ):
            params = (json.dumps(domains),)
            if snapshot is None:
                versions = dict(read_live_rows(path, query, params))
            else:
                if connection is None:
                    connection = stack.enter_context(closing(sqlite3.connect(
                        path.resolve().as_uri() + "?mode=ro", uri=True)))
                elif path == grading_path:
                    connection = stack.enter_context(closing(connection))
                versions = dict(connection.execute(query, params))
            identity.append((str(path.resolve()),
                             [(domain, int(versions.get(domain, 0))) for domain in domains]))
            stat = path.stat()
            files.append((stat.st_dev, stat.st_ino))
    return json.dumps((_PUBLICATION_VERSION, identity, files), separators=(",", ":"))


def _observation_matches(raw, database_revision, directory, *, verify_files=False):
    from integration.diagnosis_profile_service import _session_error_file_state

    try:
        observed = json.loads(raw)
    except (TypeError, ValueError):
        return False
    if not isinstance(observed, list) or len(observed) != 3 or observed[0] != database_revision:
        return False
    if not isinstance(observed[2], dict) or "cause_files" not in observed[2]:
        return False
    files = observed[2]["cause_files"]
    if verify_files:
        if "portrait_files" not in observed[2]:
            return False
        files = chain(files, observed[2]["portrait_files"])
    else:
        watched, file_write = source_file_write_state(directory)
        if watched or file_write is not None:
            return file_write is None
    return all(
        _session_error_file_state(Path(state[0])) == tuple(state)
        for state in files
    )


def source_revision(service, volume_id=None, *, for_display=False) -> str:
    directory = service.data_root / "reports" / ".class_analysis"
    database_revision = _database_revision(service.grading_db_path, service.question_bank_db_path, snapshot=service)
    if volume_id is None:
        return json.dumps((database_revision, _cause_revision(directory)), separators=(",", ":"))
    # Display follows the last classified target. Exact historical reads also
    # verify that it describes the same source snapshot as the request.
    store = SemesterMasteryStore(service.question_bank_db_path,
                                 read_connection=getattr(service, "question_bank_connection", None))
    with store._read_transaction() as connection:
        row = connection.execute(
            "SELECT source_revision,observed_revision FROM semester_mastery_updates WHERE volume_id=?",
            (str(volume_id),)).fetchone()
    if row is not None and (for_display or _observation_matches(row[1], database_revision, directory)):
        return str(row[0])
    return json.dumps(("unclassified", database_revision), separators=(",", ":"))


def _digest(value):
    data = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)
    return blake2b(data.encode("utf-8"), digest_size=16).hexdigest()


def _exam_source(service, sid, name, occurred_at):
    """Capture the assessment and display fields consumed by the publication."""
    from backend.class_analysis import ClassAnalysisStateStore

    scores = {str(row["student_id"]): [row["student_score"], row["total_score"]]
              for row in service.db.results.get_session_results(sid, include_raw_json=False)}
    attendance = {str(row["student_id"]): row["attendance_status"]
                  for row in service.db.sessions.get_session_attendance(sid)
                  if row["attendance_status"] == "absent"}
    assessments = defaultdict(list)
    for row in service.db.results.get_active_assessment_evidence(session_ids=(sid,), usable_imports_only=True):
        record = {key: value for key, value in row.items() if key not in {
            "exam_created_at", "session_name", "student_name", "class_name", "student_code", "graded_at",
            "student_score", "total_score", "front_image", "back_image",
            "teacher_final_revision", "teacher_final_scan_batch_id",
        }}
        record["teacher_final"] = row.get("teacher_final_revision") is not None
        assessments[str(row["student_id"])].append(record)
    projection = service._tag_projections([sid], include_learning_features=True)[sid] if scores else None
    students = scores.keys() | attendance.keys() | assessments.keys()
    people = {student: [_digest([scores.get(student), attendance.get(student)]), _digest(assessments.get(student))]
              for student in sorted(students)}
    causes = defaultdict(list)
    history = None
    if scores:
        history = (ClassAnalysisStateStore(service.data_root / "reports").load(sid) or {}).get("mechanism_history")
        for (_sid, student, qid), records in sorted(service._error_cause_index([sid]).items()):
            causes[str(student)].append([qid, records])
    availability = sorted(service._compute_assembly_cause_availability_index([sid]).items()) if scores else []
    return [name, occurred_at, bool(scores), _digest(asdict(projection)) if projection else None,
            people, {student: _digest(rows) for student, rows in causes.items()}, _digest([availability, history])]


def semester_source_revisions(service, volumes, previous, observed_revision):
    """Advance a target only for evidence or display inputs that have changed."""
    from integration.diagnosis_profile_service import _session_error_file_state
    from path_manager import resolve_stored_file_path
    from question_bank.current_knowledge import CurrentKnowledgeResolver
    from question_bank.solution_evidence.evidence_snapshot import snapshot_path

    with ExitStack() as stack:
        grading = stack.enter_context(closing(service.db._connect()))
        bank = service.question_bank_connection
        if bank is None:
            bank = stack.enter_context(closing(sqlite3.connect(
                service.question_bank_db_path.resolve().as_uri() + "?mode=ro", uri=True)))
        grading_versions = dict(grading.execute("SELECT domain,version FROM data_versions"))
        if grading_versions.get("mastery-tracking") != 1:
            raise RuntimeError("按学期更新需要先完成考试数据库升级。")
        sessions, graded, linked, training = (defaultdict(list) for _ in range(4))
        for sid, volume, name, date, rubric, has_results, has_absence in grading.execute(
            "SELECT g.id,g.curriculum_volume_id,g.session_name,g.created_at,g.rubric_path,"
            "EXISTS(SELECT 1 FROM session_results r WHERE r.session_id=g.id),"
            "EXISTS(SELECT 1 FROM session_attendance a WHERE a.session_id=g.id AND a.attendance_status='absent') "
            "FROM grading_sessions g WHERE g.is_deleted=0 AND g.curriculum_volume_id IS NOT NULL ORDER BY g.id"
        ):
            sessions[volume].append(sid)
            if has_results or has_absence:
                graded[volume].append((sid, name, date, rubric))
        rows = bank.execute(
            "SELECT l.grading_session_id,l.source_question_id,l.bank_question_id,COALESCE(v.version,0) "
            "FROM grading_question_links l LEFT JOIN question_versions v ON v.question_id=l.bank_question_id "
            "WHERE l.status='confirmed' AND l.grading_session_id IN (SELECT value FROM json_each(?)) "
            "ORDER BY l.grading_session_id,l.source_question_id,l.bank_question_id",
            (json.dumps([str(sid) for exams in graded.values() for sid, *_ in exams]),))
        for row in rows:
            linked[int(row[0])].append(list(row[1:]))
        frozen = {}
        for evidence, revision, payload, draft in bank.execute(
                "SELECT evidence_id,source_review_revision,payload_hash,json_extract(source_json,'$.draft_id') "
                "FROM training_evidence_records WHERE status='active' ORDER BY evidence_id"):
            if draft not in frozen:
                frozen[draft] = training_scope(bank, str(draft or ""))
            volume, old_sessions = frozen[draft]
            for current in volumes:
                ids = sessions[current]
                if volume == current or (not volume and old_sessions.intersection(ids)):
                    training[current].append([evidence, int(revision), payload])
        identity = json.loads(json.loads(observed_revision)[0])[-1]
        active_graph = [list(row) for row in bank.execute(
            "SELECT content_hash,taxonomy_revision FROM knowledge_graph_releases WHERE status='active' ORDER BY release_id"
        )]
        bank_difficulty = None
        if any(graded.values()) or any(training.values()):
            material_version = bank.execute("SELECT version FROM data_versions WHERE domain='materials'").fetchone()
            bank_token = [_PUBLICATION_VERSION, identity[1], active_graph, material_version[0] if material_version else 0]
            for _, saved_hint in previous.values():
                hint = json.loads(saved_hint) if saved_hint else []
                cached = hint[2].get("bank_difficulty") if len(hint) == 3 else None
                if cached and cached[0] == bank_token:
                    bank_difficulty = cached
                    break
            if bank_difficulty is None:
                resolver = CurrentKnowledgeResolver.from_connection(bank)
                calculator = CurrentMasteryCalculator(service.question_bank_db_path, resolver, read_connection=bank)
                bank_difficulty = [bank_token, _digest(calculator.bank_difficulty_medians())]
        roster = _digest([tuple(row) for row in grading.execute(
            "SELECT id,student_code,name,class_name,created_at FROM students ORDER BY id"
        )])
        directory = service.data_root / "reports" / ".class_analysis"
        global_observation = json.loads(observed_revision)
        revisions, classified = {}, {}
        for volume in sorted(volumes):
            old_source, old_hint = previous.get(volume, (None, None))
            old_source = json.loads(old_source) if old_source else []
            prior = json.loads(old_hint) if old_hint else []
            compatible = (old_source and old_source[0] == _PUBLICATION_VERSION and old_source[2][0] == identity
                          and len(prior) == 3)
            previous_hints = prior[2] if compatible else {}
            previous_exams = dict(old_source[3]) if compatible else {}
            exams, hints, cause_files, portrait_files = [], {}, [], []
            for sid, name, date, rubric in graded[volume]:
                cause_file = list(_session_error_file_state(directory / f"{sid}.json"))
                cause_files.append(cause_file)
                snapshot_file = snapshot_path(service.data_root / "config" / "uploaded", sid)
                files = [snapshot_file, service.data_root / "templates" / f"session_{sid}" / "import_context.json"]
                if rubric:
                    files.append(resolve_stored_file_path(rubric, data_root=service.data_root))
                states = [list(_session_error_file_state(path)) for path in files]
                portrait_files.extend(states)
                hint = [active_graph, name, date, rubric, grading_versions.get(f"mastery-students:{sid}", 0),
                        states, linked[sid], cause_file]
                key = str(sid)
                hints[key] = hint
                inputs = (previous_exams[sid] if sid in previous_exams and hint == previous_hints.get("exams", {}).get(key)
                          else _exam_source(service, sid, name, date))
                exams.append([sid, inputs])
            training_hint = [active_graph, training[volume]]
            if training_hint == previous_hints.get("training"):
                training_inputs = old_source[4]
            elif training[volume]:
                resolver = CurrentKnowledgeResolver.from_connection(bank)
                calculator = CurrentMasteryCalculator(service.question_bank_db_path, resolver, read_connection=bank)
                evidence = calculator.training_observations(exclude_evidence_ids=frozenset(), allowed_student_ids=None,
                                                            curriculum_volume_id=volume,
                                                            semester_session_ids=frozenset(sessions[volume]))
                training_inputs = _digest([(key, [asdict(row) for row in records]) for key, records in sorted(evidence.items())])
            else:
                training_inputs = _digest([])
            revisions[volume] = json.dumps(
                [_PUBLICATION_VERSION, volume, [identity, active_graph, roster], exams, training_inputs,
                 bank_difficulty[1] if bank_difficulty and (exams or training[volume]) else None],
                separators=(",", ":"))
            classified[volume] = json.dumps(
                [*global_observation, {"exams": hints, "training": training_hint, "cause_files": cause_files,
                                       "portrait_files": portrait_files, "bank_difficulty": bank_difficulty}],
                separators=(",", ":"))
        return revisions, classified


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

    def classified_sources(self):
        with self._read_transaction() as connection:
            return {row[0]: tuple(row[1:]) for row in connection.execute(
                "SELECT volume_id,source_revision,observed_revision FROM semester_mastery_updates")}

    def request(self, volumes, revision, as_of, *, observed_revision=None):
        """Record the accepted sources for each semester."""
        rows = []
        for volume in sorted(set(volumes)):
            source = revision[volume] if isinstance(revision, dict) else revision
            observed = observed_revision[volume] if isinstance(observed_revision, dict) else observed_revision
            rows.append((volume, source, week_of(as_of), CURRENT_MASTERY_PARAMETERS.version, observed or source))
        with closing(self._connect(writable=True)) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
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

    def previous_fit(self, volume_id, inputs):
        """Read previous observations and reuse estimates with the same numerical basis."""
        with closing(self._connect()) as connection:
            connection.execute("BEGIN")
            row = connection.execute(
                "SELECT fit_inputs_blob,source_revision,natural_week,parameter_version,published_at,value_contexts_blob "
                "FROM semester_mastery_publications WHERE volume_id=?", (volume_id,)).fetchone()
            if row is None or row[0] is None:
                return None, None
            saved = pickle.loads(stored_blob(row[0]))
            if (saved is None or not row[1].startswith('["' + _PUBLICATION_VERSION + '",')
                    or mastery_fit_basis(saved) != mastery_fit_basis(inputs)):
                return saved, None
            contexts = _value_contexts(row[5])
            values = {(str(student), str(key)): _read_value(blob, contexts) for student, key, blob in connection.execute(
                "SELECT student_id,stable_key,result_blob FROM semester_mastery_values "
                "WHERE volume_id=? ORDER BY student_id,stable_key", (volume_id,))}
            return saved, (values, tuple(row[1:5]))

    def student_changes(self, volume_id, revision, resolved, reused_from):
        """Update only student views affected by the new evidence or roster."""
        roster = {str(s["id"]): [s["student_code"], s["name"], s["class_name"], s["created_at"]]
                  for s in resolved.students}
        source = json.dumps(roster, ensure_ascii=False, separators=(",", ":"))
        if reused_from is None:
            return source, None
        with self._read_transaction() as connection:
            if not connection.execute(
                    "SELECT 1 FROM semester_mastery_responses WHERE volume_id=? AND request_key=?",
                    (volume_id, _KEY_STEP_EVIDENCE)).fetchone():
                return source, None
            row = connection.execute(
                "SELECT source_revision,natural_week,parameter_version,published_at,student_source,scope_revision "
                "FROM semester_mastery_publications WHERE volume_id=?", (volume_id,)).fetchone()
        if row is None or tuple(row[:4]) != reused_from or row[4] is None or row[5] is None:
            return source, None
        try:
            changes = _student_changes(revision, row[0], roster, json.loads(row[4]),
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
            columns = ("kind,category,pattern,pattern_status,step_id,step_ids_json,standard_cause_id"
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
                    kind, category, pattern, status, step, steps, standard_id = error_row[3:]
                    record = {"kind": kind, "category": category, "pattern": pattern,
                              "pattern_status": status, "step_id": step, "step_ids": json.loads(steps)}
                    if standard_id:
                        record["standard_cause_id"] = standard_id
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
            packed = {
                str(key)[len(_KEY_STEP_EVIDENCE):]: pickle.loads(stored_blob(blob))
                for key, blob in connection.execute(
                    "SELECT request_key,content FROM semester_mastery_responses "
                    "WHERE volume_id=? AND request_key IN (SELECT value FROM json_each(?))",
                    (volume_id, json.dumps([_KEY_STEP_EVIDENCE + student for student in sorted(selected)])))}
            metadata["rows"] = {key: value[0] for key, value in packed.items()}
            metadata["traces"] = {key: value[1] for key, value in packed.items()}
            metadata["step_mastery"] = {key: value[2] for key, value in packed.items() if len(value) > 2}
            return metadata, stale

    def read_display_response(self, volume_id, request_key):
        """Keep the display body, its input versions and refresh state in one snapshot."""
        row = read_live_row(self.db_path,
            "SELECT p.source_revision,p.natural_week,p.parameter_version,p.published_at,"
            "p.scope_revision,u.source_revision,r.content,r.validity "
            "FROM semester_mastery_publications p JOIN semester_mastery_updates u USING(volume_id) "
            "JOIN semester_mastery_responses r USING(volume_id) "
            "WHERE p.volume_id=? AND r.request_key=?",
            (volume_id, request_key))
        if row is None:
            return None
        stale = not _matches_target(row, row[5], CURRENT_MASTERY_PARAMETERS.version)
        return _response_body(row[6], row[4]), row[3], stale, row[7]

    def read_standing_portrait(self, grading_path, volume_id, student_id, scope):
        """The inspector has no stale indicator of its own. Only serve a fully current row."""
        row = read_live_row(self.db_path,
            "SELECT u.observed_revision,r.content FROM semester_mastery_publications p "
            "JOIN semester_mastery_updates u USING(volume_id) JOIN semester_mastery_responses r USING(volume_id) "
            "WHERE p.volume_id=? AND r.request_key=? AND r.validity=? "
            "AND p.source_revision=u.source_revision AND p.parameter_version=?",
            (volume_id, f"standing-portrait:{student_id}", scope, CURRENT_MASTERY_PARAMETERS.version))
        if row is None:
            return None
        revision = _database_revision(Path(grading_path), self.db_path)
        directory = self.db_path.parent.parent / "reports" / ".class_analysis"
        # 启动时监听器还在核对各册。逐场比对本册错因文件即可确认当前数据。
        if not _observation_matches(row[0], revision, directory, verify_files=True):
            return None
        return stored_blob(row[1])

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

    def portrait_index(self, volume_id):
        with self._read_transaction() as connection:
            row = connection.execute(
                "SELECT content FROM semester_mastery_responses WHERE volume_id=? AND request_key='personal-portrait:index'",
                (str(volume_id),)).fetchone()
        return pickle.loads(stored_blob(row[0])) if row is not None else None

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
                student_source=None, changes=None, obsolete_pages=(), retained_portraits=()):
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
                     encode_stored_blob(pickle.dumps(mastery_inputs, pickle.HIGHEST_PROTOCOL))
                     if mastery_inputs is not None else None,
                    contexts_blob, student_source, profile["scope"]["scope_revision"]),
            )
            prefixes, obsolete = None, obsolete_pages
            if changes is not None:
                prefixes = ["assembly-", "standing-portrait:"]
                if not changes.keep_step_rows:
                    prefixes.append(_KEY_STEP_EVIDENCE)
                obsolete = chain(obsolete_pages, (prefix + sid for sid in changes.removed
                                  for prefix in (SUMMARY_PREFIX, "student-key-steps:")))
                connection.executemany(
                    "DELETE FROM semester_mastery_students WHERE volume_id=? AND view_kind=? AND student_id=?",
                    ((volume_id, kind, sid) for sid in changes.removed for kind in ("diagnosis", "overview")))
            _publish_responses(connection, volume_id, chain(
                _key_step_responses(profile, key_step_data,
                    header_only=changes is not None and changes.keep_step_rows),
                page_responses, wrong_book_rows), replace_prefixes=prefixes, obsolete=obsolete,
                retained=retained_portraits)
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
            if changes is not None and not changes.cause_sessions:
                return True
            availability, errors = assembly_data
            if changes is None:
                connection.execute("DELETE FROM semester_assembly_cause_questions WHERE volume_id=?", (volume_id,))
                connection.execute("DELETE FROM semester_assembly_error_records WHERE volume_id=?", (volume_id,))
            else:
                sessions = changes.cause_sessions
                args = (volume_id, json.dumps(sorted(sessions)))
                for table in ("semester_assembly_cause_questions", "semester_assembly_error_records"):
                    connection.execute(f"DELETE FROM {table} WHERE volume_id=? AND session_id IN "
                                       "(SELECT value FROM json_each(?))", args)
                availability = {key: value for key, value in availability.items() if key[0] in sessions}
                errors = {key: value for key, value in errors.items() if key[0] in sessions}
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
                "pattern_status,step_id,step_ids_json,standard_cause_id) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                ((volume_id, sid, str(student), qid, order,
                  item.get("kind"), item.get("category"), item.get("pattern"),
                  item.get("pattern_status"), item.get("step_id"),
                  json.dumps(item.get("step_ids") or [], ensure_ascii=False), item.get("standard_cause_id"))
                 for (sid, student, qid), items in errors.items()
                 for order, item in enumerate(items)))
        return True
