"""Coalesce source revisions into the existing durable Job execution path."""
from __future__ import annotations

import json
import logging
import os
import pickle
import sqlite3
import sys
import threading
import time
from contextlib import ExitStack, closing
from datetime import UTC, datetime
from types import SimpleNamespace

from integration.data_generation import (
    acknowledge_source_file_write,
    listen_for_source_writes,
    source_file_write_state,
)
from integration.semester_mastery_store import SemesterMasteryStore, semester_source_revisions, source_revision
from question_bank.mastery.current import CURRENT_MASTERY_PARAMETERS
from question_bank.mastery.model import week_of

_LOG = logging.getLogger(__name__)
JOB_TYPE = "semester_mastery_update"
_COALESCE_DELAY = 5.0
_RETRY_DELAY = 30.0


class SemesterMasteryUpdates:
    def __init__(self, paths, manager):
        self.paths = paths
        self.manager = manager
        self.store = SemesterMasteryStore(paths.qb_db_path)
        self._source = SimpleNamespace(grading_db_path=paths.db_path,
                                       question_bank_db_path=paths.qb_db_path,
                                       data_root=paths.qb_db_path.parent.parent,
                                       cache_identity=None)
        self._cause_directory = self._source.data_root / "reports" / ".class_analysis"
        self._stop = threading.Event()
        self._condition = threading.Condition()
        self._wake_at: float | None = 0.0  # Check durable targets once on startup.
        self._source_generation = self._attempt_generation = 0
        self._job_done = threading.Event()
        self._subscriptions = ExitStack()
        self._observed = None
        self._source_lock = threading.RLock()
        # Zero permits one retry. None means wait for a new committed source.
        self._retry_after: float | None = 0.0
        self._job_id = None
        self._job_generation = None
        self._thread = None
        manager.register(JOB_TYPE, self.run)

    def start(self):
        databases = (self.paths.db_path, self.paths.qb_db_path)
        with ExitStack() as subscriptions:
            subscriptions.enter_context(listen_for_source_writes(
                databases, self._cause_directory, self._source_written))
            self._thread = threading.Thread(target=self._loop, name="semester-mastery", daemon=True)
            self._thread.start()
            self._subscriptions = subscriptions.pop_all()
        self.paths.materialized_mastery = True

    def stop(self):
        self.paths.materialized_mastery = False
        self._stop.set()
        self._subscriptions.close()
        with self._condition:
            self._condition.notify()
        if self._thread is not None:
            self._thread.join(timeout=10)

    def _wake_after(self, delay, *, source_written=False):
        with self._condition:
            if source_written:
                self._source_generation += 1
            deadline = time.monotonic() + delay
            if self._wake_at is None or deadline < self._wake_at:
                self._wake_at = deadline
                self._condition.notify()

    def _source_written(self):
        self._wake_after(_COALESCE_DELAY, source_written=True)

    def _job_completed(self):
        self._job_done.set()
        self._wake_after(0)

    def _retry(self):
        if self._retry_after != 0:
            self._retry_after = None
            return
        self._retry_after = time.monotonic() + _RETRY_DELAY
        self._wake_after(_RETRY_DELAY)

    def _loop(self):
        while True:
            with self._condition:
                if self._stop.is_set():
                    return
                if self._wake_at is None:
                    self._condition.wait()
                    continue
                delay = self._wake_at - time.monotonic()
                if delay > 0:
                    self._condition.wait(delay)
                    continue
                # Consume the wakeup before reading. A commit during a check
                # can schedule the next check independently of this one.
                self._wake_at = None
            try:
                self.tick()
            except Exception:
                _LOG.exception("semester mastery update scheduling failed")
                self._retry()

    def _refresh_targets(self, now):
        """Classify a fresh source snapshot; serialize scheduler and publisher writes."""
        from backend.api.read_connections import request_read_context
        from question_bank.taxonomy.curriculum_catalog import load_curriculum_catalog

        with self._source_lock:
            _, file_write = source_file_write_state(self._cause_directory)
            observed = source_revision(self._source), CURRENT_MASTERY_PARAMETERS.version
            if observed == self._observed and file_write is None:
                return
            # Include empty, training-only and previously known semesters. Read
            # session ownership in the same snapshot as dependency revisions.
            with request_read_context(self.paths, materialized_mastery=False) as read:
                service = read.diagnosis_service
                volumes = {str(v["id"]) for v in load_curriculum_catalog()["volumes"]}
                volumes.update(self.store.volumes())
                volumes.update(str(s["curriculum_volume_id"]) for s in read.grading_db.sessions.list_grading_sessions()
                               if s.get("curriculum_volume_id"))
                revision = source_revision(service)
                revisions = semester_source_revisions(service, volumes)
                current = self.store.request(volumes, revisions, now, observed_revision=revision)
            # Consume only the snapshot actually classified, never a later live token.
            self._observed = revision, CURRENT_MASTERY_PARAMETERS.version
            acknowledge_source_file_write(self._cause_directory, file_write)
            # Readers can be waiting for classification even when their own
            # semester's publication is still current.
            for volume in current:
                self.manager.store.updates.publish(("semester-mastery", volume))

    def tick(self):
        if self._stop.is_set() or self.manager.is_shutdown:
            return
        with self._condition:
            generation = self._source_generation
        if generation != self._attempt_generation:
            self._attempt_generation = generation
            self._retry_after = 0.0
        if self._retry_after is None:
            return
        retry_in = self._retry_after - time.monotonic()
        if retry_in > 0:
            self._wake_after(retry_in)
            return
        self._refresh_targets(datetime.now(UTC))
        if self._job_id is not None:
            if not self._job_done.is_set():
                return
            job = self.manager.get(self._job_id)
            self._job_done.clear()
            self._job_id = None
            if self._job_generation == generation and (job is None or job.status == "failed"):
                self._retry()
                return
        if self._stop.is_set() or not self.store.pending():
            return
        # At most one Job is active. Revisions arriving while it runs only
        # replace the durable targets; they do not queue more fits.
        job = self.manager.submit(JOB_TYPE, {}, on_complete=self._job_completed)
        self._job_id = job.id
        self._job_generation = generation

    def run(self, context):
        from backend.api.read_connections import request_read_context
        from integration.evidence_scope import EvidenceScopeResolver
        from integration.mastery_overview import _semester_overview_population
        from question_bank.current_knowledge import CurrentKnowledgeResolver
        from question_bank.mastery.model import build_exam_observations

        completed = 0
        reused = 0
        self._refresh_targets(datetime.now(UTC))
        volumes = self.store.pending()
        for index, volume in enumerate(volumes):
            context.raise_if_cancelled()
            if self._stop.is_set():
                return {"published_semesters": completed, "interrupted": True}
            context.report(index / max(len(volumes), 1), "calculating", "正在更新学期掌握度")
            now = datetime.now(UTC)
            self._refresh_targets(now)
            with request_read_context(self.paths, materialized_mastery=False) as read:
                service = read.diagnosis_service
                revision = source_revision(service, volume)
                if json.loads(revision)[0] == "unclassified":
                    return {"published_semesters": completed, "superseded": True}
                exam_scope = {"mode": "semester", "curriculum_volume_id": volume}
                scope = {"mode": "all", "use_historical_fallback": False}
                resolved = EvidenceScopeResolver(service.db).resolve(scope=scope, exam_scope=exam_scope)
                session_ids = [int(session["id"]) for session in resolved.sessions]
                student_ids = [str(student["id"]) for student in resolved.students]
                projections = service._tag_projections(session_ids)
                resolver = CurrentKnowledgeResolver.from_connection(read.question_bank_connection)
                # Keep the existing lightweight and detailed evidence contracts.
                # Each is read once; the fit, overview and step statistics share it.
                overview_rows = service._projected_tag_evidence(
                    student_ids=student_ids, session_ids=session_ids,
                    projection_by_session=projections, include_diagnostics=False)
                exam_observations = build_exam_observations(
                    overview_rows, resolver, service.mastery_session_times(exam_scope=exam_scope))
                calculator, fit_profile = service._semester_mastery_calculation(
                    {"exam_scope": exam_scope, "_mastery_population": True,
                     "_mastery_observations": exam_observations}, now, CURRENT_MASTERY_PARAMETERS)
                observations = calculator.model_observations(fit_profile)
                from question_bank.recommendation.target_matching import target_index
                inputs = (CURRENT_MASTERY_PARAMETERS.prediction_week(now), CURRENT_MASTERY_PARAMETERS,
                          CURRENT_MASTERY_PARAMETERS.formula_version,
                          volume, observations,
                          [(node.stable_key, node.display_name) for node in calculator.resolver.nodes],
                          [(r.source_key, r.target_key, r.relation_type) for r in calculator.resolver.relations],
                          target_index(calculator.resolver))
                reusable = self.store.reusable_fit(volume, inputs)
                reused_from = None
                if reusable is None:
                    values = calculator.calculate(fit_profile, prepared_observations=observations)
                else:
                    values, reused_from = reusable
                    reused += 1
                with closing(service.db._connect()) as grading:
                    student_source, changes = self.store.student_changes(
                        volume, revision, grading, resolved, reused_from)
                assessment_rows = service.db.results.get_active_assessment_evidence(
                    student_ids=student_ids, session_ids=session_ids) if session_ids else []
                cause_index = service._error_cause_index(session_ids)
                prepared = {"resolved": resolved, "projections": projections,
                    "overview_rows": overview_rows, "mastery": values, "causes": cause_index,
                    "diagnosis_rows": service._projected_tag_evidence(
                        student_ids=student_ids, session_ids=session_ids,
                        projection_by_session=projections, assessment_rows=assessment_rows)}
                profile, _ = service._compute_tag_profiles(
                    scope=scope, exam_scope=exam_scope, prepared=prepared)
                resolver = calculator.resolver
                overview = _semester_overview_population(service, exam_scope, resolver, prepared=prepared)
                assembly_data = (
                    service._compute_assembly_cause_availability_index(session_ids),
                    cause_index,
                )
                from backend.api.routers.training import _key_step_type_evidence
                key_step_data = _key_step_type_evidence(
                    service, profile, assessment_rows=assessment_rows, volume_id=volume)
                # Format pages from this same prepared publication, before any
                # compression or write. No fresh profile reads or second publish.
                from backend.api.routers.assembly import semester_assembly_responses
                from backend.api.routers.training import obsolete_semester_page_keys, semester_page_responses
                from backend.students.exam_evidence import student_key_step_pages
                rows = list(semester_assembly_responses(
                    service, volume, profile=profile, mastery=values,
                    projections=projections, causes=assembly_data, publication_week=week_of(now)))
                detail_students, detail_rows = resolved.students, assessment_rows
                if changes is not None:
                    detail_students = [student for student in detail_students
                                       if str(student["id"]) in changes.student_ids]
                    detail_rows = [row for row in assessment_rows
                                   if str(row["student_id"]) in changes.student_ids]
                for sid, detail in student_key_step_pages(
                        service, volume, detail_students, detail_rows, projections=projections):
                    context.raise_if_cancelled()
                    if self._stop.is_set():
                        return {"published_semesters": completed, "interrupted": True}
                    rows.append((f"student-key-steps:{sid}", "", pickle.dumps(detail, pickle.HIGHEST_PROTOCOL)))
                page_inputs = {"diagnosis": profile, "overview": overview, "mastery": values,
                               "resolver": resolver, "key_steps": key_step_data}
                del prepared, assessment_rows, overview_rows, exam_observations
                for row in semester_page_responses(service, volume, prepared=page_inputs, changes=changes):
                    context.raise_if_cancelled()
                    if self._stop.is_set():
                        return {"published_semesters": completed, "interrupted": True}
                    rows.append(row)
                # 学情肖像按各场考试时间预计算，随发布一起存储；报告渲染直接读取。
                from backend.session_analysis import personal_portrait_items
                from question_bank.current_knowledge import CurrentKnowledgeUnavailable
                from question_bank.mastery.current import _parse_datetime
                if changes is None or not changes.keep_portraits:
                    covered = []
                    try:
                        session_times = service.mastery_session_times(exam_scope=exam_scope)
                        for item in resolved.sessions:
                            context.raise_if_cancelled()
                            if self._stop.is_set():
                                return {"published_semesters": completed, "interrupted": True}
                            sid = int(item["id"])
                            cutoff = _parse_datetime(session_times.get(str(sid)))
                            if cutoff is None:
                                continue
                            try:
                                mastery = service.semester_mastery(
                                    profile, as_of=cutoff, evidence_until=cutoff)
                            except (CurrentKnowledgeUnavailable, OSError, sqlite3.Error,
                                    ValueError, TypeError):
                                continue  # 肖像缺失不阻断发布；该场报告留空。
                            portrait = {}
                            for student in resolved.students:
                                items = personal_portrait_items(mastery, student["id"], resolver)
                                if items:
                                    portrait[str(student["id"])] = items
                            rows.append((f"personal-portrait:{sid}", "personal-portrait",
                                         pickle.dumps(portrait, pickle.HIGHEST_PROTOCOL)))
                            covered.append(sid)
                    except (CurrentKnowledgeUnavailable, OSError, sqlite3.Error,
                            ValueError, TypeError):
                        pass
                    rows.append(("personal-portrait:index", "personal-portrait",
                                 pickle.dumps(sorted(covered), pickle.HIGHEST_PROTOCOL)))
                context.raise_if_cancelled()
                if self._stop.is_set():
                    return {"published_semesters": completed, "interrupted": True}
                # A global write only asks for classification. Reject this fit
                # only when its semester target (or week/parameters) changed.
                with self._source_lock:
                    self._refresh_targets(datetime.now(UTC))
                    published = self.store.publish(
                        volume, revision, now, values, profile=profile, overview=overview,
                        assembly_data=assembly_data, mastery_inputs=inputs, reused_from=reused_from,
                        key_step_data=key_step_data, page_responses=rows,
                        student_source=student_source, changes=changes,
                        obsolete_pages=obsolete_semester_page_keys(volume, changes.removed_classes)
                        if changes is not None else ())
                if not published:
                    return {"published_semesters": completed, "superseded": True}
                self.manager.store.updates.publish(("semester-mastery", volume))
                completed += 1
        return {"published_semesters": completed, "reused_fits": reused}


def start_semester_mastery_updates(paths, manager):
    # Like the existing background services, synthetic tests opt in explicitly.
    enabled = os.environ.get("AI_GRADING_MASTERY_UPDATES", "").strip().lower()
    if enabled in {"0", "false", "off", "no"} or (not enabled and "pytest" in sys.modules):
        return None
    worker = SemesterMasteryUpdates(paths, manager)
    worker.start()
    return worker
