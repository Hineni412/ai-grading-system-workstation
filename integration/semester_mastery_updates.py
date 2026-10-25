"""Coalesce source revisions into the existing durable Job execution path."""
from __future__ import annotations

import json
import logging
import os
import sys
import threading
import time
from datetime import UTC, datetime
from types import SimpleNamespace

from integration.semester_mastery_store import (SemesterMasteryStore, source_revision,
                                               semester_source_revisions, _code_identity)
from question_bank.mastery.current import CURRENT_MASTERY_PARAMETERS
from question_bank.mastery.model import week_of

_LOG = logging.getLogger(__name__)
JOB_TYPE = "semester_mastery_update"


class SemesterMasteryUpdates:
    def __init__(self, paths, manager):
        self.paths = paths
        self.manager = manager
        self.store = SemesterMasteryStore(paths.qb_db_path)
        self._source = SimpleNamespace(grading_db_path=paths.db_path,
                                       question_bank_db_path=paths.qb_db_path,
                                       data_root=paths.qb_db_path.parent.parent,
                                       cache_identity=None)
        self._stop = threading.Event()
        self._observed = None
        self._changed_at = 0.
        self._retry_after = 0.
        self._job_id = None
        self._thread = None
        manager.register(JOB_TYPE, self.run)

    def start(self):
        self.paths.materialized_mastery = True
        self._thread = threading.Thread(target=self._loop, name="semester-mastery", daemon=True)
        self._thread.start()

    def stop(self):
        self.paths.materialized_mastery = False
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=10)

    def _loop(self):
        while not self._stop.is_set():
            try:
                self.tick()
            except Exception:
                _LOG.exception("semester mastery update scheduling failed")
            self._stop.wait(5)

    def tick(self):
        """Only revisions are polled. Page requests never enqueue or prepare results."""
        if self.manager.is_shutdown:
            return
        now = datetime.now(UTC)
        revision = source_revision(self._source)
        observed = revision, week_of(now), CURRENT_MASTERY_PARAMETERS.version
        if observed != self._observed:
            from question_bank.taxonomy.curriculum_catalog import load_curriculum_catalog
            from backend.repositories.grading_database import open_grading_repositories

            # The finite catalogue includes empty semesters and training-only
            # semesters. Never prepare combinations of student/page filters.
            volumes = {str(v["id"]) for v in load_curriculum_catalog()["volumes"]}
            volumes.update(self.store.volumes())
            db = open_grading_repositories(self.paths.db_path)
            volumes.update(str(s["curriculum_volume_id"]) for s in db.sessions.list_grading_sessions()
                           if s.get("curriculum_volume_id"))
            from backend.api.read_connections import request_read_context
            with request_read_context(self.paths, materialized_mastery=False) as read:
                revision = source_revision(read.diagnosis_service)
                revisions = semester_source_revisions(read.diagnosis_service, volumes)
                self.store.request(volumes, revisions, now, observed_revision=revision)
            observed = revision, week_of(now), CURRENT_MASTERY_PARAMETERS.version
            self._observed = observed
            self._changed_at = time.monotonic()
        if self._job_id is not None:
            job = self.manager.get(self._job_id)
            if job is not None and job.status in {"queued", "running"}:
                return
            if job is not None and job.status == "failed":
                self._retry_after = time.monotonic() + 30
            self._job_id = None
        if time.monotonic() < max(self._changed_at + 5, self._retry_after):
            return
        if not self.store.pending():
            return
        # At most one Job is active. Revisions arriving while it runs only
        # replace the durable targets; they do not queue more fits.
        job = self.manager.submit(JOB_TYPE, {})
        self._job_id = job.id

    def run(self, context):
        from backend.api.read_connections import request_read_context
        from integration.mastery_overview import _semester_overview_population

        completed = 0
        reused = 0
        volumes = self.store.pending()
        for index, volume in enumerate(volumes):
            context.raise_if_cancelled()
            if self._stop.is_set():
                return {"published_semesters": completed, "interrupted": True}
            context.report(index / max(len(volumes), 1), "calculating", "正在更新学期掌握度")
            now = datetime.now(UTC)
            with request_read_context(self.paths, materialized_mastery=False) as read:
                service = read.diagnosis_service
                observed = source_revision(service)
                revision = source_revision(service, volume)
                if json.loads(revision)[0] == "unclassified":
                    return {"published_semesters": completed, "superseded": True}
                exam_scope = {"mode": "semester", "curriculum_volume_id": volume}
                calculator, fit_profile = service._semester_mastery_calculation(
                    {"exam_scope": exam_scope}, now, CURRENT_MASTERY_PARAMETERS)
                observations = calculator.model_observations(fit_profile)
                from question_bank.recommendation.target_matching import target_index
                inputs = (week_of(now), CURRENT_MASTERY_PARAMETERS, _code_identity(), volume, observations,
                          [(node.stable_key, node.display_name) for node in calculator.resolver.nodes],
                          [(r.source_key, r.target_key, r.relation_type) for r in calculator.resolver.relations],
                          target_index(calculator.resolver))
                values = self.store.reusable_fit(volume, inputs)
                if values is None:
                    values = calculator.calculate(fit_profile, prepared_observations=observations)
                else:
                    reused += 1
                # Both existing assemblers consume the identical fitted population.
                # Reuse this result inside the Job without a second fit or cache.
                def prepared_mastery(_profile, *, allowed_student_ids=None, include_unobserved=True, **_):
                    return {key: value for key, value in values.items()
                            if (allowed_student_ids is None or key[0] in allowed_student_ids)
                            and (include_unobserved or value.observation_count > 0)}
                service.semester_mastery = prepared_mastery
                profile, _ = service._compute_tag_profiles(
                    scope={"mode": "all", "use_historical_fallback": False}, exam_scope=exam_scope)
                resolver = calculator.resolver
                overview = _semester_overview_population(service, exam_scope, resolver)
                context.raise_if_cancelled()
                if self._stop.is_set():
                    return {"published_semesters": completed, "interrupted": True}
                # A changed source keeps the old complete publication and the
                # latest pending target. The next Job computes that target.
                if source_revision(service, live=True) != observed:
                    return {"published_semesters": completed, "superseded": True}
                if self.store.publish(volume, revision, now, values, profile=profile, overview=overview, mastery_inputs=inputs):
                    completed += 1
                    from backend.api.routers.training import semester_page_responses
                    rows = []
                    with request_read_context(self.paths) as page_read:
                        page_service = page_read.diagnosis_service
                        for row in semester_page_responses(page_service, volume):
                            context.raise_if_cancelled()
                            if (self._stop.is_set()
                                    or page_service.stale_semester_publication
                                    or source_revision(page_service, live=True) != observed):
                                break
                            rows.append(row)
                        else:
                            self.store.save_responses(volume, revision, rows)
        return {"published_semesters": completed, "reused_fits": reused}


def start_semester_mastery_updates(paths, manager):
    # Like the existing background services, synthetic tests opt in explicitly.
    enabled = os.environ.get("AI_GRADING_MASTERY_UPDATES", "").strip().lower()
    if enabled in {"0", "false", "off", "no"} or (not enabled and "pytest" in sys.modules):
        return None
    worker = SemesterMasteryUpdates(paths, manager)
    worker.start()
    return worker
