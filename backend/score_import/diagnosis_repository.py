"""Imported answer evidence, deliberately independent of formal score writes."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from backend.repositories.base import SQLiteConnectionFactory
from backend.score_import.context import _atomic_write_json, score_import_dir


def dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def diagnosis_request_id(session_id, student_id, question_id, source_revision, job_id):
    identity = [session_id, student_id, question_id, source_revision, job_id]
    return 'import-diagnosis:' + hashlib.sha256(dumps(identity).encode()).hexdigest()


def diagnosis_response_path(data_root, session_id, request_id):
    return score_import_dir(data_root, session_id) / 'diagnosis_responses' / f'{request_id.removeprefix("import-diagnosis:")}.json'


def save_diagnosis_response(path, request_id, text, finish_reason, check_maximum, response_status=None, *, strict_output_error=''):
    _atomic_write_json(path, {'request_id': request_id, 'text': text,
                             'finish_reason': finish_reason, 'check_maximum': check_maximum,
                             'response_status': response_status, 'strict_output_error': strict_output_error})


def settle_interrupted_diagnoses(connection, db_path):
    data_root = db_path.parent
    if data_root.name == 'databases':
        data_root = data_root.parent
    rows = connection.execute(
        "SELECT session_id,student_id,question_id,source_revision,job_id FROM import_answer_diagnostics "
        "WHERE state='running' AND job_id IN (SELECT id FROM jobs WHERE job_type='import_diagnosis' AND status='failed')"
    ).fetchall()
    for row in rows:
        session_id, student_id, question_id, source_revision, job_id = row
        request_id = diagnosis_request_id(session_id, student_id, question_id, source_revision, job_id)
        if diagnosis_response_path(data_root, session_id, request_id).is_file():
            state, reason = 'response_saved', '程序中断，原返回已保存。可在本机接收。'
        else:
            state, reason = 'unknown_result', '程序中断，请核对请求结果。重新发送需要单独确认。'
        connection.execute(
            "UPDATE import_answer_diagnostics SET state=?,usable=0,review_reason=?,revision=revision+1,"
            "updated_at=datetime('now','localtime') WHERE session_id=? AND student_id=? AND question_id=?",
            (state, reason, session_id, student_id, question_id),
        )
        _invalidate_checks(connection, session_id, student_id, question_id)


def _invalidate_checks(connection, session_id, student_id, question_id):
    invalidated = connection.execute(
        "UPDATE import_fill_checks SET state='review',check_score=NULL,difference=NULL,"
        "confirmed_revision=NULL,source_revision='',revision=revision+1 WHERE session_id=? AND student_id=? "
        "AND ? IN (SELECT value FROM json_each(question_ids_json)) RETURNING question_ids_json",
        (session_id, student_id, question_id),
    ).fetchall()
    for (question_ids_json,) in invalidated:
        connection.execute(
            "UPDATE import_answer_diagnostics SET usable=0 WHERE session_id=? AND student_id=? AND usable=1 "
            "AND question_id IN (SELECT value FROM json_each(?))",
            (session_id, student_id, question_ids_json),
        )


class DiagnosisConflict(ValueError):
    pass


class ImportDiagnosisRepository:
    def __init__(self, db_path: Path):
        self.factory = SQLiteConnectionFactory(Path(db_path))

    def pages(self, session_id: int, student_id: int | None = None, *,
              upload_id: str | None = None) -> list[dict]:
        conditions = ["p.session_id=?"]
        parameters: list[int | str] = [session_id]
        if student_id is not None:
            conditions.append("p.student_id=?")
            parameters.append(student_id)
        if upload_id is not None:
            conditions.append("p.upload_id=?")
            parameters.append(upload_id)
        with self.factory.session(read_only=True) as session:
            rows = session.connection.execute(
                "SELECT p.*, s.name AS student_name, s.class_name FROM import_answer_pages p "
                "LEFT JOIN students s ON s.id=p.student_id WHERE "
                + " AND ".join(conditions) + " ORDER BY p.id",
                parameters).fetchall()
            return [self._decode(row) for row in rows]

    def diagnosis(self, session_id, student_id, question_id):
        with self.factory.session(read_only=True) as session:
            row = session.connection.execute(
                "SELECT * FROM import_answer_diagnostics WHERE session_id=? AND student_id=? AND question_id=?",
                (session_id, student_id, question_id)).fetchone()
            return self._decode(row) if row else None

    def page(self, session_id, page_id):
        with self.factory.session(read_only=True) as session:
            row = session.connection.execute('SELECT * FROM import_answer_pages WHERE session_id=? AND id=?',
                                             (session_id, page_id)).fetchone()
            return self._decode(row) if row else None

    def versions(self, session_id):
        with self.factory.session(read_only=True) as session:
            return {(r['student_id'], r['question_id']): dict(r) for r in session.connection.execute(
                'SELECT student_id,question_id,source_revision,state,revision FROM import_answer_diagnostics WHERE session_id=?',
                (session_id,))}

    def add_pages(self, rows):
        with self.factory.session() as session, session.transaction(immediate=True):
            session.connection.executemany('INSERT OR IGNORE INTO import_answer_pages '
                '(session_id,upload_id,filename,page_number,image_path,width,height) VALUES (?,?,?,?,?,?,?)', rows)

    @staticmethod
    def _decode(row) -> dict:
        value = dict(row)
        for key in tuple(value):
            if key.endswith("_json"):
                raw = value.pop(key)
                value[key[:-5]] = json.loads(raw) if raw else None
        return value

    def add_page(self, session_id, upload_id, filename, page_number, image_path, width, height):
        with self.factory.session() as session, session.transaction(immediate=True):
            session.connection.execute(
                "INSERT OR IGNORE INTO import_answer_pages "
                "(session_id,upload_id,filename,page_number,image_path,width,height) VALUES (?,?,?,?,?,?,?)",
                (session_id, upload_id, filename, page_number, image_path, width, height))

    def update_page(self, session_id, page_id, revision, student_id, regions):
        self.update_pages(session_id, [dict(page_id=page_id, revision=revision,
                                           student_id=student_id, regions=regions)])

    def update_pages(self, session_id, mappings):
        with self.factory.session() as session, session.transaction(immediate=True):
            conn = session.connection
            active = conn.execute("SELECT 1 FROM jobs WHERE job_type='import_diagnosis' AND status IN ('queued','running') "
                "AND json_extract(payload_json,'$.session_id')=? LIMIT 1", (session_id,)).fetchone()
            if active:
                raise DiagnosisConflict('本场正在诊断，请等待任务结束后再修改学生或题区')
            for mapping in mappings:
                self._update_page(conn, session_id, **mapping)

    @staticmethod
    def _update_page(conn, session_id, page_id, revision, student_id, regions):
        old = conn.execute("SELECT * FROM import_answer_pages WHERE session_id=? AND id=?", (session_id, page_id)).fetchone()
        if old is None or old["revision"] != revision:
            raise DiagnosisConflict("页面对应已变化，请刷新后保存")
        if old["student_id"] == student_id and old["regions_json"] == dumps(regions):
            return
        conn.execute("UPDATE import_answer_pages SET student_id=?,regions_json=?,revision=revision+1 WHERE id=?",
                     (student_id, dumps(regions), page_id))
        # Invalidate only observations using this page, including previous ownership.
        previous = json.loads(old['regions_json'])
        changed_qids = {r['question_id'] for r in [*previous, *regions] if old['student_id'] != student_id
            or [v for v in previous if v['question_id'] == r['question_id']] != [v for v in regions if v['question_id'] == r['question_id']]}
        conn.execute("UPDATE import_answer_diagnostics SET state='stale',usable=0,revision=revision+1 "
                     "WHERE session_id=? AND question_id IN (SELECT value FROM json_each(?)) "
                     "AND (student_id=? OR EXISTS (SELECT 1 FROM json_each(source_json) WHERE json_extract(value,'$.id')=?))",
                     (session_id, dumps(sorted(changed_qids)), student_id, page_id))

    def list(self, session_id, *, student_id=None, pending_only=False, limit=50, offset=0):
        clauses, args = ["d.session_id=?"], [session_id]
        if student_id is not None:
            clauses.append("d.student_id=?")
            args.append(student_id)
        if pending_only:
            clauses.append("d.state IN ('review','failed','response_saved','unknown_result','stale')")
        where = " AND ".join(clauses)
        with self.factory.session(read_only=True) as session:
            count = session.connection.execute("SELECT COUNT(*) FROM import_answer_diagnostics d WHERE " + where, args).fetchone()[0]
            rows = session.connection.execute(
                "SELECT d.*,s.name AS student_name,s.class_name FROM import_answer_diagnostics d "
                "JOIN students s ON s.id=d.student_id WHERE " + where + " ORDER BY d.student_id,d.question_id LIMIT ? OFFSET ?",
                (*args, limit, offset)).fetchall()
            checks = session.connection.execute("SELECT * FROM import_fill_checks WHERE session_id=? "
                "AND student_id IN (SELECT value FROM json_each(?))",
                (session_id, dumps(list({r['student_id'] for r in rows})))).fetchall()
        return {"items": [self._decode(row) for row in rows], "total": count,
                "checks": [self._decode(row) for row in checks]}

    def claim(self, task, job_id):
        """Register a send and return its rollback for the final pre-send check."""
        with self.factory.session() as session, session.transaction(immediate=True):
            prior, revision = self._write_request(session.connection, task, job_id, state='running', reason='')
        return revision, lambda: self._withdraw_claim(task, revision, job_id, prior)

    def fail_before_send(self, task, reason):
        with self.factory.session() as session, session.transaction(immediate=True):
            self._write_request(session.connection, task, None, state='failed', reason=reason)
            _invalidate_checks(session.connection, task['session_id'], task['student_id'], task['question_id'])

    @staticmethod
    def _write_request(connection, task, job_id, *, state, reason):
        key = (task['session_id'], task['student_id'], task['question_id'])
        prior = connection.execute(
            "SELECT * FROM import_answer_diagnostics WHERE session_id=? AND student_id=? AND question_id=?", key
        ).fetchone()
        if (prior['revision'] if prior else None) != task['expected_revision'] or (prior and prior['state'] == 'running'):
            raise DiagnosisConflict('诊断记录已变化，请重新确认请求范围')
        revision = prior['revision'] + 1 if prior else 1
        connection.execute(
            "INSERT INTO import_answer_diagnostics "
            "(session_id,student_id,question_id,question_type,source_revision,source_json,criteria_json,"
            "state,usable,revision,review_reason,job_id) VALUES (?,?,?,?,?,?,?,?,0,?,?,?) "
            "ON CONFLICT(session_id,student_id,question_id) DO UPDATE SET "
            "question_type=excluded.question_type,source_revision=excluded.source_revision,source_json=excluded.source_json,"
            "criteria_json=excluded.criteria_json,state=excluded.state,usable=0,revision=excluded.revision,"
            "review_reason=excluded.review_reason,job_id=excluded.job_id,updated_at=excluded.updated_at",
            (*key, task['question_type'], task['source_revision'], dumps(task['sources']), dumps(task['criteria']),
             state, revision, reason, job_id),
        )
        return prior, revision

    def _withdraw_claim(self, task, revision, job_id, prior):
        current = (" WHERE session_id=? AND student_id=? AND question_id=? AND source_revision=? "
                   "AND revision=? AND job_id=? AND state='running'")
        key = (task['session_id'], task['student_id'], task['question_id'], task['source_revision'], revision, job_id)
        with self.factory.session() as session, session.transaction(immediate=True):
            if prior is None:
                session.connection.execute("DELETE FROM import_answer_diagnostics" + current, key)
            else:
                session.connection.execute(
                    "UPDATE import_answer_diagnostics SET question_type=?,source_revision=?,source_json=?,criteria_json=?,"
                    "state=?,usable=?,revision=?,review_reason=?,job_id=?,updated_at=?" + current,
                    (prior['question_type'], prior['source_revision'], prior['source_json'], prior['criteria_json'],
                     prior['state'], prior['usable'], prior['revision'], prior['review_reason'], prior['job_id'],
                     prior['updated_at'], *key),
                )

    def finish_request(self, session_id, student_id, question_id, source_revision, revision, job_id, *, state, reason):
        with self.factory.session() as session, session.transaction(immediate=True):
            cursor = session.connection.execute(
                "UPDATE import_answer_diagnostics SET state=?,usable=0,review_reason=?,"
                "revision=revision+1,updated_at=datetime('now','localtime') "
                "WHERE session_id=? AND student_id=? AND question_id=? AND source_revision=? "
                "AND revision=? AND job_id=? AND state='running'",
                (state, reason, session_id, student_id, question_id, source_revision, revision, job_id),
            )
            if cursor.rowcount == 1:
                _invalidate_checks(session.connection, session_id, student_id, question_id)

    def save_candidate(self, session_id, student_id, question_id, source_revision, revision, job_id, candidate, rubric):
        state = 'review' if candidate.get('needs_review') else 'usable'
        with self.factory.session() as session, session.transaction(immediate=True):
            cursor = session.connection.execute("UPDATE import_answer_diagnostics SET candidate_json=?,state=?,"
                "usable=CASE WHEN question_type IN ('choice','single_choice','multi_choice','multiple_choice','fill_blank','direct_answer','judgement','true_false') THEN 0 ELSE ? END,"
                "is_wrong=?,review_reason=?,revision=revision+1,updated_at=datetime('now','localtime') "
                "WHERE session_id=? AND student_id=? AND question_id=? AND source_revision=? AND revision=? AND job_id=? "
                "AND state IN ('running','unknown_result','response_saved','failed')",
                (dumps(candidate), state, int(state == 'usable'), int(candidate.get('is_wrong', False)),
                 candidate.get('review_reason', ''), session_id, student_id, question_id, source_revision, revision, job_id))
            if cursor.rowcount != 1:
                raise DiagnosisConflict('原诊断任务已变化，请刷新后核对当前结果')
            self._recheck(session.connection, session_id, rubric, [student_id], [question_id])

    def confirm(self, session_id, items):
        with self.factory.session() as session, session.transaction(immediate=True):
            for item in items:
                value = item['diagnosis']
                result = session.connection.execute("UPDATE import_answer_diagnostics SET teacher_json=?,state='confirmed',"
                    "usable=CASE WHEN question_type IN ('choice','single_choice','multi_choice','multiple_choice','fill_blank','direct_answer','judgement','true_false') THEN 0 ELSE 1 END,"
                    "is_wrong=?,review_reason='',revision=revision+1,updated_at=datetime('now','localtime') "
                    "WHERE session_id=? AND student_id=? AND question_id=? AND revision=? "
                    "AND state NOT IN ('running','pending','stale')",
                    (dumps(value), int(value.get('is_wrong', False)), session_id, item['student_id'], item['question_id'], item['revision']))
                if result.rowcount != 1:
                    raise DiagnosisConflict("诊断或原卷已变化，请刷新后重新确认")

    def recheck(self, session_id, rubric, *, student_ids=None, question_ids=None):
        with self.factory.session() as session, session.transaction(immediate=True):
            self._recheck(session.connection, session_id, rubric, student_ids, question_ids)

    def _recheck(self, conn, session_id, rubric, student_ids, question_ids):
        from backend.scan_grading.grading_completeness import combined_scoring_groups
        from backend.score_import.diagnosis import CHOICE_TYPES, FILL_TYPES
        questions = {q['question_id']: q for q in rubric.get('questions', [])}
        groups = combined_scoring_groups(rubric)
        grouped = {q for group in groups for q in group['question_ids']}
        scopes = [(g['group_id'], g['question_ids']) for g in groups
                  if all(questions.get(q, {}).get('question_type') in FILL_TYPES | CHOICE_TYPES for q in g['question_ids'])]
        scopes.extend((qid, [qid]) for qid, q in questions.items()
                      if qid not in grouped and q.get('question_type') in FILL_TYPES | CHOICE_TYPES)
        if question_ids is not None:
            scopes = [(scope, qids) for scope, qids in scopes if set(qids).intersection(question_ids)]
        if not scopes:
            return
        results = conn.execute("SELECT id,student_id,raw_json FROM session_results WHERE session_id=?" +
            (" AND student_id IN (SELECT value FROM json_each(?))" if student_ids is not None else ''),
            (session_id, dumps(student_ids)) if student_ids is not None else (session_id,)).fetchall()
        for result in results:
            sid = result['student_id']
            diagnoses = {r['question_id']: self._decode(r) for r in conn.execute(
                "SELECT * FROM import_answer_diagnostics WHERE session_id=? AND student_id=?", (session_id, sid)).fetchall()}
            scores = {r['question_id']: r['score_awarded'] for r in conn.execute(
                "SELECT question_id,score_awarded FROM session_details WHERE result_id=?", (result['id'],)).fetchall()}
            raw = json.loads(result['raw_json'] or '{}')
            combined = raw.get('combined_scores') or {}
            for scope, qids in scopes:
                if not any(q in diagnoses for q in qids):
                    continue
                official = (combined.get(scope) or {}).get('score')
                if official is None and all(q in scores for q in qids):
                    official = sum(scores[q] for q in qids)
                values, revisions = [], []
                for qid in qids:
                    row = diagnoses.get(qid) or {}
                    value = (row.get('teacher') if row.get('state') == 'confirmed' else row.get('candidate')) or {}
                    revisions.append([qid, row.get('revision'), row.get('source_revision')])
                    if row.get('state') not in {'usable', 'confirmed'} or not value or (value.get('needs_review') and row['state'] != 'confirmed'):
                        values.append(None)
                    else:
                        correct = value.get('is_correct')
                        values.append(None if correct is None else float(questions[qid]['max_score']) if correct else 0.0)
                check = sum(values) if all(v is not None for v in values) else None
                delta = round(check - official, 6) if check is not None and official is not None else None
                state = 'review' if check is None or delta not in (None, 0) else 'matched'
                signature = dumps([official, revisions])
                old = conn.execute("SELECT * FROM import_fill_checks WHERE session_id=? AND student_id=? AND scope_id=?", (session_id, sid, scope)).fetchone()
                if old and old['source_revision'] == signature:
                    continue
                conn.execute("INSERT INTO import_fill_checks "
                    "(session_id,student_id,scope_id,question_ids_json,official_score,check_score,difference,state,source_revision) VALUES (?,?,?,?,?,?,?,?,?) "
                    "ON CONFLICT(session_id,student_id,scope_id) DO UPDATE SET question_ids_json=excluded.question_ids_json,"
                    "official_score=excluded.official_score,check_score=excluded.check_score,difference=excluded.difference,"
                    "state=excluded.state,source_revision=excluded.source_revision,confirmed_revision=NULL,revision=revision+1",
                    (session_id, sid, scope, dumps(qids), official, check, delta, state, signature))
                if state == 'review':
                    conn.execute("UPDATE import_answer_diagnostics SET usable=0 WHERE session_id=? AND student_id=? "
                        "AND question_id IN (SELECT value FROM json_each(?))", (session_id, sid, dumps(qids)))
                else:
                    conn.execute("UPDATE import_answer_diagnostics SET usable=1 WHERE session_id=? AND student_id=? "
                        "AND state IN ('usable','confirmed') AND question_id IN (SELECT value FROM json_each(?))",
                        (session_id, sid, dumps(qids)))

    def acknowledge_checks(self, session_id, checks):
        with self.factory.session() as session, session.transaction(immediate=True):
            for item in checks:
                row = session.connection.execute("SELECT * FROM import_fill_checks WHERE session_id=? AND student_id=? AND scope_id=?",
                    (session_id, item['student_id'], item['scope_id'])).fetchone()
                if row is None or row['revision'] != item['revision']:
                    raise DiagnosisConflict('题组核对已变化，请刷新后确认差异')
                session.connection.execute("UPDATE import_fill_checks SET state='acknowledged',confirmed_revision=revision "
                    "WHERE session_id=? AND student_id=? AND scope_id=?", (session_id, item['student_id'], item['scope_id']))
                session.connection.execute("UPDATE import_answer_diagnostics SET usable=1 WHERE session_id=? AND student_id=? "
                    "AND state IN ('usable','confirmed') AND question_id IN (SELECT value FROM json_each(?))",
                    (session_id, item['student_id'], row['question_ids_json']))
