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
from collections import defaultdict
from contextlib import ExitStack
from datetime import UTC, datetime
from types import SimpleNamespace

from integration.data_generation import (
    acknowledge_source_file_write,
    listen_for_source_writes,
    source_file_write_state,
)
from integration.semester_mastery_store import SemesterMasteryStore, semester_source_revisions, source_revision
from question_bank.mastery.current import (
    CURRENT_MASTERY_PARAMETERS,
    _parse_datetime,
    mastery_fit_basis,
    observations_through,
    refresh_mastery_values,
)

_LOG = logging.getLogger(__name__)
JOB_TYPE = "semester_mastery_update"
_COALESCE_DELAY = 5.0
_RETRY_DELAY = 30.0

_PORTRAIT_PREFIX = "personal-portrait:"


def _portrait_scope(inputs, cutoff):
    parents = {target for _source, target, kind in inputs[6] if kind == "parent"}
    keys = {key for row in observations_through(inputs[4], cutoff) for key in row["links"]}
    targets = inputs[7] if len(inputs) > 7 else {}
    return {key: targets.get(key) for key in keys - parents}


def _portrait_updates(context, store, volume, session_times, calculator, profile, inputs, previous, values, *, same_fit):
    from backend.session_analysis import personal_portrait_items

    old_index = store.portrait_index(volume)
    if isinstance(old_index, list):
        old_observations = previous[4] if previous else ()
        old_times = {int(row["session"]): row["occurred_at"] for row in old_observations
                     if row.get("source") == "exam" and row.get("occurred_at") is not None}
        old_index = {str(sid): old_times.get(int(sid)) for sid in old_index}
    old_index = old_index or {}
    active = {str(sid): cutoff for sid, cutoff in session_times.items() if cutoff is not None}
    rows, retained = [], []
    previous_calculation = None
    same_population = (same_fit and len(previous) > 8 and inputs[8] == previous[8]
                       and _portrait_scope(inputs, None) == _portrait_scope(previous, None))
    for sid, cutoff in sorted(active.items(), key=lambda entry: entry[1]):
        context.raise_if_cancelled()
        key = _PORTRAIT_PREFIX + sid
        old_cutoff = _parse_datetime(old_index.get(sid))
        same_cutoff = same_population and cutoff == old_cutoff
        basis = None if same_cutoff else mastery_fit_basis(inputs, cutoff=cutoff, observed_only=True)
        reusable = same_cutoff or (
            previous is not None and old_cutoff is not None
            and basis == mastery_fit_basis(previous, cutoff=old_cutoff, observed_only=True)
            and _portrait_scope(inputs, cutoff) == _portrait_scope(previous, old_cutoff)
        )
        if reusable:
            retained.append(key)
            continue
        if len(observations_through(inputs[4], cutoff)) == len(inputs[4]) and (
                inputs[1].prediction_week(cutoff) == inputs[0]):
            mastery = values
        elif previous_calculation is not None and basis == previous_calculation[0]:
            mastery = previous_calculation[1]
        else:
            mastery = calculator.calculate(profile, as_of=cutoff, evidence_until=cutoff,
                                           include_unobserved=False, prepared_observations=inputs[4],
                                           bank_difficulties=inputs[8])
            previous_calculation = basis, mastery
        students = defaultdict(dict)
        for (student, target), item in mastery.items():
            if item.observation_count:
                students[student][student, target] = item
        portrait = {student: personal_portrait_items(items, student, calculator.resolver)
                    for student, items in students.items()}
        rows.append((key, "", pickle.dumps({sid: items for sid, items in portrait.items() if items},
                                           pickle.HIGHEST_PROTOCOL)))
    index_key = _PORTRAIT_PREFIX + "index"
    if active == old_index and old_index and not rows:
        retained.append(index_key)
    else:
        rows.append((index_key, "", pickle.dumps(active, pickle.HIGHEST_PROTOCOL)))
    return rows, retained, [_PORTRAIT_PREFIX + sid for sid in old_index.keys() - active.keys()]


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
                revisions, observed_sources = semester_source_revisions(
                    service, volumes, self.store.classified_sources(), revision)
                self.store.request(volumes, revisions, now, observed_revision=observed_sources)
            # Consume only the snapshot actually classified, never a later live token.
            self._observed = revision, CURRENT_MASTERY_PARAMETERS.version
            acknowledge_source_file_write(self._cause_directory, file_write)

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
            with ExitStack() as snapshots:
                # A report can finish between classification and the pinned
                # read. Reopen once before fitting instead of queuing another
                # job for the same score. Further writes defer to the scheduler.
                for _attempt in range(2):
                    now = datetime.now(UTC)
                    self._refresh_targets(now)
                    read = snapshots.enter_context(request_read_context(self.paths, materialized_mastery=False))
                    service = read.diagnosis_service
                    revision = source_revision(service, volume)
                    if json.loads(revision)[0] != "unclassified":
                        break
                    snapshots.close()
                    context.raise_if_cancelled()
                    if self._stop.is_set():
                        return {"published_semesters": completed, "interrupted": True}
                else:
                    return {"published_semesters": completed, "superseded": True}
                exam_scope = {"mode": "semester", "curriculum_volume_id": volume}
                scope = {"mode": "all", "use_historical_fallback": False}
                graded = {sid: item[2] for sid, item in json.loads(revision)[3]}
                resolved = EvidenceScopeResolver(service.db).resolve(
                    scope=scope, exam_scope=exam_scope, evidence_sessions=set(graded))
                session_ids = [int(session["id"]) for session in resolved.sessions]
                student_ids = [str(student["id"]) for student in resolved.students]
                projections = service._tag_projections(session_ids)
                resolver = CurrentKnowledgeResolver.from_connection(read.question_bank_connection)
                # Keep the existing lightweight and detailed evidence contracts.
                # Each is read once; the fit, overview and step statistics share it.
                overview_rows = service._projected_tag_evidence(
                    student_ids=student_ids, session_ids=session_ids,
                    projection_by_session=projections, include_diagnostics=False, usable_imports_only=True)
                exam_observations = build_exam_observations(
                    overview_rows, resolver, service.mastery_session_times(exam_scope=exam_scope))
                calculator, fit_profile = service._semester_mastery_calculation(
                    {"exam_scope": exam_scope, "_mastery_population": True,
                     "_mastery_observations": exam_observations}, now, CURRENT_MASTERY_PARAMETERS)
                observations = calculator.model_observations(fit_profile)
                bank_difficulties = calculator.bank_difficulty_medians()
                from question_bank.recommendation.target_matching import target_index
                inputs = (CURRENT_MASTERY_PARAMETERS.prediction_week(now), CURRENT_MASTERY_PARAMETERS,
                          CURRENT_MASTERY_PARAMETERS.formula_version,
                          volume, observations,
                          [(node.stable_key, node.display_name) for node in calculator.resolver.nodes],
                          [(r.source_key, r.target_key, r.relation_type) for r in calculator.resolver.relations],
                          target_index(calculator.resolver), bank_difficulties)
                previous, reusable = self.store.previous_fit(volume, inputs)
                reused_from = None
                values = None
                if reusable is not None:
                    saved_values, saved_from = reusable
                    values = refresh_mastery_values(saved_values, observations, calculator.resolver,
                                                     CURRENT_MASTERY_PARAMETERS)
                    if values is not None:
                        reused += 1
                        if values is saved_values:
                            reused_from = saved_from
                if values is None:
                    values = calculator.calculate(fit_profile, prepared_observations=observations,
                                                  bank_difficulties=bank_difficulties)
                student_source, changes = self.store.student_changes(volume, revision, resolved, reused_from)
                assessment_rows = service.db.results.get_active_assessment_evidence(
                    student_ids=student_ids, session_ids=session_ids, usable_imports_only=True) if session_ids else []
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
                from integration.practice_steps import key_step_type_evidence
                key_step_data = key_step_type_evidence(
                    service, profile, assessment_rows=assessment_rows, volume_id=volume)
                # Format pages from this same prepared publication, before any
                # compression or write. No fresh profile reads or second publish.
                from backend.api.routers.assembly import semester_assembly_responses
                from backend.api.routers.training import obsolete_semester_page_keys, semester_page_responses
                from backend.students.exam_evidence import student_key_step_pages
                from backend.student_insights import inspector_responses
                rows = list(semester_assembly_responses(
                    service, volume, profile=profile, mastery=values,
                    projections=projections, causes=assembly_data, revision=revision))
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
                rows.extend(inspector_responses(service, resolved, context.raise_if_cancelled))
                for row in semester_page_responses(service, volume, prepared=page_inputs, changes=changes):
                    context.raise_if_cancelled()
                    if self._stop.is_set():
                        return {"published_semesters": completed, "interrupted": True}
                    rows.append(row)
                session_times = {str(item["id"]): _parse_datetime(item.get("created_at"))
                                 for item in resolved.sessions if graded[item["id"]]}
                portraits, retained_portraits, obsolete_portraits = _portrait_updates(
                    context, self.store, volume, session_times, calculator, fit_profile, inputs, previous, values,
                    same_fit=reusable is not None)
                rows.extend(portraits)
                context.raise_if_cancelled()
                if self._stop.is_set():
                    return {"published_semesters": completed, "interrupted": True}
                # A global write only asks for classification. Reject this fit
                # only when its semester target (or week/parameters) changed.
                with self._source_lock:
                    self._refresh_targets(datetime.now(UTC))
                    published = self.store.publish(
                        volume, revision, now, values, profile=profile, overview=overview,
                        assembly_data=assembly_data, mastery_inputs=inputs if previous != inputs else None,
                        reused_from=reused_from,
                        key_step_data=key_step_data, page_responses=rows,
                        student_source=student_source, changes=changes,
                        retained_portraits=retained_portraits,
                        obsolete_pages=[*obsolete_portraits, *(obsolete_semester_page_keys(volume, changes.removed_classes)
                                         if changes is not None else ())])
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
