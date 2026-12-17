from __future__ import annotations

import json
import logging
import os
import queue
import re
import time
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from typing import Any

from backend.scan_grading.ai_batch_grading_service import run_ai_batch_grading
from backend.scan_grading.ai_grader import AIGrader
from backend.domain_models import (
    ExamPaperGroup,
    GradingResult,
    QuestionGradingDetail,
    SecondaryError,
    detail_ai_score,
)
from backend.files.page_archive import resolve_original_page_path
from backend.grading_workflow import (
    preflight_match_status, resolve_legacy_scan_matches, rubric_scoring_item_scores, teacher_lock_scale_changed,
)
from backend.llm.execution import execution_snapshot_from_profile
from backend.question_id_contract import QuestionIdCatalog
from backend.repositories.access import GradingRepositoryAccess, as_grading_repositories
from backend.scan_grading.grading_completeness import (
    audit_grading_details,
    details_require_review,
    is_objective_detail,
    major_question_id,
    major_question_ids_for_issues,
    merge_detail_metadata,
    review_confidence_threshold,
)
from backend.scan_grading.grading_limits import (
    FULL_PAPER_WORKERS_MAX,
    FULL_PAPER_WORKERS_MIN,
    GRADING_RPM_MAX,
    GRADING_RPM_MIN,
    HYBRID_INFLIGHT_WORKERS_MAX,
    HYBRID_INFLIGHT_WORKERS_MIN,
    OBJECTIVE_BATCH_SIZE_MAX,
    OBJECTIVE_BATCH_SIZE_MIN,
    bounded_int,
)
from backend.scan_grading.grading_run_store import (
    GradingRun,
    GradingRunConflictError,
    GradingRunResumeMismatchError,
    GradingRunStore,
    RunEnd,
)
from backend.media.image_preprocessor import enhance_image_file
from integration.question_tag_projection_service import QuestionTagProjectionService
from backend.llm.llm_client import LLMClient
from path_manager import get_path_manager
from backend.llm.request_pacer import RequestPacer
from backend.scan_grading.scanner import (
    STUDENT_NAME_REGION_ALIASES,
    ScanAnalysis,
    ScanIssue,
    Scanner,
    student_name_region_from_regions,
)

logger = logging.getLogger(__name__)
ASSIGNMENT_CHANGED = "paper assignment changed while grading was running"


def _detail_from_row(row: dict[str, Any]) -> QuestionGradingDetail:
    knowledge_ids = row.get("knowledge_ids")
    if isinstance(knowledge_ids, str):
        try:
            knowledge_ids = json.loads(knowledge_ids)
        except (TypeError, ValueError, json.JSONDecodeError):
            knowledge_ids = []
    if not isinstance(knowledge_ids, list):
        knowledge_ids = []
    if not knowledge_ids and row.get("knowledge_id"):
        knowledge_ids = [row["knowledge_id"]]
    raw_secondary_errors = row.get("secondary_errors")
    if not isinstance(raw_secondary_errors, list):
        raw_secondary_errors = []
        raw_json = row.get("secondary_errors_json")
        if isinstance(raw_json, str):
            try:
                parsed = json.loads(raw_json)
            except (TypeError, ValueError, json.JSONDecodeError):
                parsed = []
            if isinstance(parsed, list):
                raw_secondary_errors = parsed
    secondary_errors = [
        SecondaryError(
            category=str(item.get("category") or "").strip(),
            summary=str(item.get("summary") or "").strip(),
            evidence=str(item.get("evidence") or "").strip(),
        )
        for item in raw_secondary_errors[:2]
        if isinstance(item, dict)
        and str(item.get("category") or "").strip()
        and str(item.get("summary") or "").strip()
    ]
    return QuestionGradingDetail(
        question_id=row["question_id"],
        score_awarded=row["score_awarded"],
        deduction_reason=row.get("deduction_reason"),
        knowledge_id=knowledge_ids[0] if knowledge_ids else "",
        error_category=row.get("error_category"),
        error_summary=row.get("error_summary"),
        confidence_score=row.get("confidence_score"),
        knowledge_ids=knowledge_ids,
        secondary_errors=secondary_errors,
        ai_score_awarded=row.get("ai_score_awarded"),
    )


def _failed_retry_attempt(exc: Exception, affected_major_ids: set[str]) -> dict[str, Any]:
    return {
        "status": "failed",
        "error": str(exc),
        "affected_major_question_ids": sorted(affected_major_ids),
        "attempted_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
    }


def _fallback_was_replaced(item: dict, returned_ids: set[str], catalog: QuestionIdCatalog) -> bool:
    targets = set(item.get("target_detail_question_ids") or ())
    if targets:
        return all((catalog.resolve_detail(target) or target) in returned_ids for target in targets)
    question_id = str(item.get("question_id") or "")
    expected = catalog.expand(question_id)
    return bool(expected) and set(expected) <= returned_ids


def _rubric_major_question_ids(rubric: dict) -> set[str]:
    questions = rubric.get("questions", []) if isinstance(rubric, dict) else []
    if not isinstance(questions, list):
        return set()
    return {
        question_id
        for question in questions
        if isinstance(question, dict)
        and (question_id := str(question.get("question_id") or "").strip())
    }


class GradingService:
    def __init__(
        self,
        db_manager: GradingRepositoryAccess,
        llm_client: LLMClient,
        question_bank_db_path: Path | None = None,
    ) -> None:
        self.db = as_grading_repositories(db_manager)
        self.papers = self.db.papers
        self.results = self.db.results
        self.attendance = self.db.sessions
        self.llm_client = llm_client
        self.question_bank_db_path = Path(question_bank_db_path) if question_bank_db_path else None

    def _question_tag_context(
        self,
        session_id: int,
        rubric: dict[str, Any],
    ) -> dict[str, dict[str, list[str]]]:
        if self.question_bank_db_path is None:
            return {}
        return QuestionTagProjectionService(self.question_bank_db_path).project_session(
            grading_session_id=session_id,
            rubric=rubric,
        ).context_by_item()

    def _operation_index(self):
        if self.question_bank_db_path is None:
            return None
        import sqlite3
        from question_bank.taxonomy.step_observation import release_step_index
        from question_bank.current_knowledge import CurrentKnowledgeResolver, CurrentKnowledgeUnavailable
        try:
            return release_step_index(CurrentKnowledgeResolver.from_active_database(self.question_bank_db_path))
        except (CurrentKnowledgeUnavailable, sqlite3.Error, OSError, ValueError, TypeError, KeyError):
            return None

    def run_session_grading(
        self,
        session_id: int,
        exams_dir: Path,
        rubric_path: Path,
        answer_key_path: Path,
        ocr_model: str | None = None,
        grading_model: str | None = None,
        scan_analysis: ScanAnalysis | dict | None = None,
        manual_decisions: list[dict] | None = None,
        enhance_images: bool = False,
        max_workers: int | None = None,
        requests_per_minute: int | None = None,
        grading_mode: str = "ai",
        scan_batch_id: str | None = None,
        objective_escalation_question_ids: Iterable[str] | None = None,
        failed_only: bool = False,
        resume_run_id: int | None = None,
        supplement_only: bool = False,
        supplement_run_id: int | None = None,
        should_cancel: Any | None = None,
        data_root: Path | None = None,
    ) -> Iterable[dict]:
        if resume_run_id is not None and (supplement_run_id is not None or failed_only):
            raise ValueError("resume and supplement cannot target the same job")
        if bool(supplement_only) != (supplement_run_id is not None):
            raise ValueError("supplement run identity is incomplete")
        if not self.db.templates.is_template_ready(session_id):
            raise ValueError("当前会话尚未完成模板题框映射确认，请先在“评分依据与会话”页完成模板配置")
        session = self.db.sessions.get_grading_session(session_id)
        rubric = _load_rubric_for_preflight(rubric_path)
        _validate_session_exam_identity(session, rubric)
        from backend.answer_regions.answer_region_geometry import answer_regions_with_template_source_sizes
        data_root = self.db.db_path.parent.parent if self.db.db_path.parent.name == "databases" else None
        answer_regions = answer_regions_with_template_source_sizes(
            self.db, session_id, data_root=data_root, include_blank_template=True,
        )
        if str(grading_mode or "").strip() in {"full_paper", "hybrid_batch"}:
            raise ValueError(
                "旧批改方式已停用，请用 AI 批改重新开始未完成的部分"
            )
        resolved_grading_mode = "ai"
        from backend.scan_grading.paper_assignment import graded_paper_assignments, corrected_scan_decisions
        saved_assignments = graded_paper_assignments(self.db, session_id)
        from backend.scan_grading.agent_exchange import AgentGradingClient

        external_agent = isinstance(self.llm_client, AgentGradingClient)
        starts_fresh = not failed_only and not supplement_only and resume_run_id is None
        if starts_fresh and any(row["student_id"] is None for row in saved_assignments):
            raise ValueError("本场有待认领或已弃用答卷，原批改资料需保留。可补批其他答卷。")
        # Older assistant submissions may already have published a subset before the
        # first formal run. Preserve their result IDs, teacher edits and annotations.
        retained_students = set()
        if starts_fresh and (external_agent or saved_assignments):
            existing = self.results.get_session_results(session_id, include_raw_json=not external_agent)
            if external_agent or any((row["raw_json"] or {}).get("assistant_task_id") for row in existing):
                retained_students = {int(row["student_id"]) for row in existing}
        teacher_locks = (
            self.db.reviews.list_teacher_score_locks(
                session_id,
                str(scan_batch_id),
            )
            if scan_batch_id
            else []
        )
        teacher_score_locks_by_student: dict[
            int,
            dict[str, dict[str, Any]],
        ] = {}
        current_max_scores = rubric_scoring_item_scores(rubric)
        for lock in teacher_locks:
            locked_question_id = str(lock["question_id"])
            if teacher_lock_scale_changed(lock, current_max_scores):
                raise ValueError(
                    "教师最终分所用满分与当前评分依据不一致，"
                    "请先在人工批改中重新确认后再启动 AI 批改"
                )
            teacher_score_locks_by_student.setdefault(
                int(lock["student_id"]),
                {},
            )[locked_question_id] = dict(lock)

        scanner = Scanner(
            exams_dir=exams_dir,
            llm_client=self.llm_client,
            ocr_model=ocr_model,
            enhance_images=enhance_images,
            name_region=student_name_region_from_regions(answer_regions),
            front_page_parity=_session_front_page_parity(
                session_id,
                scan_analysis=scan_analysis,
            ),
        )
        students = self.db.students.list_students()
        target_question_ids = _target_question_ids_from_regions(answer_regions, rubric=rubric)
        grader = AIGrader(
            rubric_path=rubric_path,
            answer_key_path=answer_key_path,
            llm_client=self.llm_client,
            grading_model=grading_model,
            target_question_ids=target_question_ids,
            answer_regions=answer_regions,
            question_tag_context=self._question_tag_context(session_id, rubric),
        )

        # 批改运行账本保存本次队列和安全暂停的续批范围。
        # 账本写入失败不丢弃成绩、不影响批改主流程，但会在日志留痕并在
        # 任务结果中给出 run_record_write_failed 警告。
        run_store: GradingRunStore | None = None
        run: GradingRun | None = None
        config_fingerprint = ""
        run_record_write_failed = False
        strict_existing_run = external_agent or resume_run_id is not None or supplement_run_id is not None

        def _record_run_write_failure(action: str, exc: BaseException) -> None:
            nonlocal run_record_write_failed
            run_record_write_failed = True
            logger.warning(
                "批改运行记录写入失败（%s, session=%s）：%s",
                action,
                session_id,
                exc,
            )

        def _try_run_record_write(action: str, write: Callable[[], Any]) -> None:
            try:
                write()
            except Exception as exc:
                _record_run_write_failure(action, exc)

        try:
            from backend.scan_grading.grading_run_identity import grading_config_fingerprint

            config_fingerprint = grading_config_fingerprint(
                rubric=grader.rubric,
                answer_key=grader.answer_key,
                answer_regions=answer_regions,
                grading_mode=resolved_grading_mode,
                grading_model=grading_model or "",
                external_agent=external_agent,
                reasoning_effort=getattr(getattr(self.llm_client, "settings", None), "grading_reasoning_effort", None),
            )
            run_store = GradingRunStore(self.db.db_path)
            target_run_id = (
                resume_run_id
                if resume_run_id is not None
                else supplement_run_id
            )
            if target_run_id is not None:
                stored_run = run_store.get_run(int(target_run_id))
                if (
                    stored_run is not None
                    and str(stored_run.grading_mode) != "ai"
                ):
                    raise GradingRunResumeMismatchError(
                        "旧批改方式已停用，请用 AI 批改重新开始未完成的部分"
                    )
            if resume_run_id is not None:
                run = run_store.resume_exact(
                    resume_run_id,
                    session_id,
                    config_fingerprint,
                    resolved_grading_mode,
                )
            elif supplement_run_id is not None:
                run = run_store.reopen_for_supplement(
                    supplement_run_id,
                    session_id,
                    config_fingerprint,
                    resolved_grading_mode,
                )
            else:
                run = run_store.begin(session_id, config_fingerprint, resolved_grading_mode)
        except (GradingRunResumeMismatchError, GradingRunConflictError):
            raise
        except Exception as exc:
            if strict_existing_run:
                raise GradingRunResumeMismatchError(
                    "grading run configuration could not be verified"
                ) from exc
            _record_run_write_failure("run_begin", exc)
            run_store = None
            run = None

        def _pause_requested() -> bool:
            if run_store is None or run is None:
                return False
            try:
                return run_store.control_state(run.run_token) == "pause_requested"
            except Exception:
                return False

        def _cancel_requested() -> bool:
            if should_cancel is None:
                return False
            try:
                return bool(should_cancel())
            except Exception:
                return False

        def _finish_run(outcome: RunEnd, *, release_session: bool = True) -> dict[str, Any]:
            counts = None
            if run_store is not None and run is not None:
                _try_run_record_write(
                    f"run_finish_{outcome}",
                    lambda: run_store.finish(run.run_token, outcome),
                )
                try:
                    counts = run_store.counts(run.id)
                except Exception as exc:
                    _record_run_write_failure("run_finish_counts", exc)
            if release_session:
                self.db.sessions.finish_session_run(
                    session_id, "failed" if outcome == "failed" else "completed",
                )
            progress = self.db.papers.get_session_progress(session_id)
            return {
                "event": f"session_{outcome}",
                "run_id": run.id if run is not None else None,
                "progress": progress,
                "run_counts": counts,
                "incomplete_result_count": len(self.db.results.list_incomplete_results(session_id, rubric=grader.rubric))
                if outcome == "completed" else 0,
                "run_record_write_failed": run_record_write_failed,
            }

        paper_cancel_restore_state: dict[int, tuple[str, str | None]] = {}

        def _record_item(paper_id: int, status: str, *, result_id=None, reason=None) -> None:
            run_item_id = batch_run_item_by_paper.get(paper_id)
            if run_store is not None and run_item_id is not None:
                _try_run_record_write(
                    f"run_item_{status}",
                    lambda: run_store.set_item_status(
                        run_item_id, status, result_id=result_id, disposition_reason=reason,
                    ),
                )

        def _restore_paper(paper_id: int, student_id: int) -> None:
            restore_status, restore_error = paper_cancel_restore_state.get(
                paper_id,
                ("pending", None),
            )
            assignment_is_current = self.papers.update_exam_paper_status_if_current_assignment(
                paper_id, student_id, restore_status, restore_error,
            )
            if assignment_is_current:
                _record_item(paper_id, "pending")
            else:
                _record_item(paper_id, "conflict", reason=ASSIGNMENT_CHANGED)

        if _cancel_requested():
            yield _finish_run("cancelled", release_session=False)
            return

        if not self.db.sessions.try_start_session_run(session_id):
            raise RuntimeError("当前考试批改已有运行中的批改任务，请等待完成后再启动")
        if _cancel_requested():
            yield _finish_run("cancelled")
            return
        if starts_fresh and not retained_students and not external_agent:
            self.db.sessions.clear_session_run_data(session_id)
        if _cancel_requested():
            yield _finish_run("cancelled")
            return

        page_data_root = data_root if data_root is not None else self.db.db_path.parent.parent
        matched_records: list[tuple[int, ExamPaperGroup, int]] = []
        supplement_fingerprints: set[str] = set()
        supplement_student_ids: set[int] = set()
        if supplement_only:
            supplement_fingerprints, supplement_student_ids = (
                self._existing_supplement_identities(session_id, page_data_root)
            )

        resumed_items = run_store.pending_items(run.id) if resume_run_id is not None and run_store and run else []
        batch_run_item_by_paper: dict[int, int] = {}
        pause_checkpoints: dict[int, dict[str, Any]] = {}
        targets_by_student: dict[int, set[str]] = {}
        if resume_run_id is not None:
            for item in resumed_items:
                if item["paper_id"] is None:
                    continue
                paper_id, student_id = int(item["paper_id"]), int(item["student_id"])
                group = ExamPaperGroup(
                    front_image=resolve_original_page_path(page_data_root, item["front_image"]),
                    back_image=(resolve_original_page_path(page_data_root, item["back_image"])
                                if item["back_image"] else None),
                    student_name=item["student_name"],
                    student_id=student_id,
                    detected_name=item["ocr_name"],
                    source_label=item["source_label"],
                )
                matched_records.append((paper_id, group, student_id))
                batch_run_item_by_paper[paper_id] = int(item["id"])
                paper_cancel_restore_state[paper_id] = (item["processing_status"], item["error_message"])
        elif failed_only:
            failed_detailed = self.db.papers.list_failed_papers_detailed(session_id)
            failed_paper_ids = [
                int(item["paper_id"])
                for item in failed_detailed
                if item.get("paper_id") is not None
            ]
            if failed_paper_ids:
                original_rows = self.papers.get_paper_statuses(
                    failed_paper_ids
                )
                paper_cancel_restore_state.update(
                    {
                        int(row["id"]): (
                            str(row["processing_status"]),
                            row["error_message"],
                        )
                        for row in original_rows
                    }
                )
            for item in failed_detailed:
                group = ExamPaperGroup(
                    front_image=resolve_original_page_path(page_data_root, item["front_image"]),
                    back_image=(resolve_original_page_path(page_data_root, item["back_image"])
                                if item["back_image"] else None),
                    student_name=item["ocr_name"],
                    student_id=item["student_id"],
                    detected_name=item["ocr_name"],
                    source_label=f"Retry {item['ocr_name']}",
                )
                matched_records.append((item["paper_id"], group, item["student_id"]))
        else:
            if isinstance(scan_analysis, dict):
                analysis = ScanAnalysis.from_dict(scan_analysis)
            elif isinstance(scan_analysis, ScanAnalysis):
                analysis = scan_analysis
            else:
                analysis = scanner.analyze(students)
            current_decisions = corrected_scan_decisions(
                analysis.to_dict(), manual_decisions or [], saved_assignments, data_root=page_data_root,
            )
            scanned_groups = _apply_manual_decisions(analysis, current_decisions, students)
            self._record_attendance(session_id, students, scanned_groups, analysis.issues)

            for issue in analysis.issues:
                yield {
                    "event": "scan_issue",
                    "issue_id": issue.issue_id,
                    "issue_type": issue.issue_type,
                    "message": issue.message,
                    "source_label": issue.source_label,
                    "detected_name": issue.detected_name,
                }

            from backend.files.storage_ledger import track_storage_paths
            with track_storage_paths(self.db.db_path.parent.parent, self.db.db_path.parent.parent / "exams" / f"session_{session_id}"):
                for group in scanned_groups:
                    if _cancel_requested():
                        yield _finish_run("cancelled")
                        return
                    # Keep the snapshot's paths as the paper's saved identity.
                    front, back = group.front_image, group.back_image
                    group.front_image = resolve_original_page_path(page_data_root, front)
                    if back is not None:
                        group.back_image = resolve_original_page_path(page_data_root, back)
                    source_fingerprint = ""
                    if supplement_only:
                        from backend.scan_grading.grading_run_identity import paper_fingerprint

                        source_fingerprint = paper_fingerprint(
                            group.front_image,
                            group.back_image,
                        )
                        if source_fingerprint in supplement_fingerprints:
                            yield {
                                "event": "paper_skipped",
                                "student_name": group.student_name,
                                "reason": "scan source was already handled by an earlier run",
                                "kind": "existing",
                            }
                            continue
                    student = {"id": group.student_id, "name": group.student_name} if group.student_id else self.db.students.find_student_by_name(group.student_name)
                    if student is None:
                        paper_id = self.papers.create_exam_paper(
                            session_id=session_id,
                            front_image=str(front),
                            back_image=str(back),
                            ocr_name=group.student_name,
                            student_id=None,
                            match_status="unmatched",
                            processing_status="skipped",
                            error_message="名单未匹配到该姓名",
                        )
                        yield {
                            "event": "paper_unmatched",
                            "paper_id": paper_id,
                            "ocr_name": group.student_name,
                            "front_image": group.front_image.name,
                            "back_image": group.back_image.name,
                            "message": "OCR 姓名未匹配到学生名单，已跳过",
                        }
                        if _cancel_requested():
                            yield _finish_run("cancelled")
                            return
                        continue

                    if int(student["id"]) in retained_students:
                        yield {"event": "paper_skipped", "kind": "existing",
                               "student_name": group.student_name, "reason": "已有成绩，保留原记录"}
                        continue

                    if supplement_only and int(student["id"]) in supplement_student_ids:
                        yield {
                            "event": "paper_conflict",
                            "student_name": group.student_name,
                            "reason": "student already has another handled scan source",
                            "fingerprint": source_fingerprint[:8],
                        }
                        continue

                    paper_id = self.papers.create_exam_paper(
                        session_id=session_id,
                        front_image=str(front),
                        back_image=str(back),
                        ocr_name=group.student_name,
                        student_id=int(student["id"]),
                        match_status="matched",
                        processing_status="pending",
                    )
                    paper_cancel_restore_state[paper_id] = ("pending", None)
                    matched_records.append((paper_id, group, int(student["id"])))
                    if supplement_only:
                        supplement_fingerprints.add(source_fingerprint)
                        supplement_student_ids.add(int(student["id"]))

                    if _cancel_requested():
                        yield _finish_run("cancelled")
                        return

        if _cancel_requested():
            yield _finish_run("cancelled")
            return

        if enhance_images:
            _attach_enhanced_paths(
                (group for _paper_id, group, _student_id in matched_records),
                exams_dir / "_enhanced",
                page_data_root,
            )
        else:
            for _paper_id, group, _student_id in matched_records:
                group.enhanced_front_image = None
                group.enhanced_back_image = None

        total = len(matched_records)
        execution_profile = getattr(
            getattr(self.llm_client, "settings", None),
            "policy_profile",
            None,
        )
        execution_snapshot = execution_snapshot_from_profile(execution_profile)
        worker_count = bounded_int(
            max_workers,
            execution_snapshot.max_in_flight,
            FULL_PAPER_WORKERS_MIN,
            min(
                FULL_PAPER_WORKERS_MAX,
                execution_snapshot.max_in_flight,
            ),
        )
        large_request_workers = worker_count
        rpm_limit = bounded_int(
            requests_per_minute,
            execution_snapshot.requests_per_minute,
            GRADING_RPM_MIN,
            GRADING_RPM_MAX,
        )
        batch_worker_count = bounded_int(
            max_workers,
            execution_snapshot.max_in_flight,
            HYBRID_INFLIGHT_WORKERS_MIN,
            min(
                HYBRID_INFLIGHT_WORKERS_MAX,
                execution_snapshot.max_in_flight,
            ),
        )
        rate_limiter = RequestPacer(rpm_limit)
        event_queue = queue.Queue()

        if total:
            yield {
                "event": "batch_grading_config",
                "total": total,
                "max_workers": worker_count,
                "large_request_workers": large_request_workers,
                "hybrid_inflight_workers": batch_worker_count,
                "requests_per_minute": rpm_limit,
                "grading_mode": resolved_grading_mode,
            }

        if resume_run_id is None:
            matched_records, batch_run_item_by_paper = yield from self._classify_grading_candidates(
                matched_records,
                run_store=run_store,
                run=run,
                config_fingerprint=config_fingerprint,
                on_write_failure=_record_run_write_failure,
            )
        total = len(matched_records)
        existing_results_by_student = {}
        completed_on_resume: set[int] = set()
        # Teacher-locked questions are graded by the AI like everything
        # else; locks only win when results are merged and persisted.
        # This map is reserved for the failed_only retry path below.
        skipped_questions_by_student: dict[int, set[str]] = {}
        if failed_only or resume_run_id is not None:
            for paper_id, group, student_id in matched_records:
                stored_result = self.results.get_student_result_for_retry(
                    session_id,
                    student_id,
                )
                if stored_result and stored_result["paper_id"] == paper_id:
                    if resume_run_id is not None and (deferred := stored_result["raw_json"].get("deferred_question_ids")):
                        pause_checkpoints[paper_id] = stored_result
                        targets_by_student[student_id] = set(deferred)
                        continue
                    stored_audit = stored_result["raw_json"].get("grading_completeness")
                    if (
                        resume_run_id is not None and isinstance(stored_audit, dict)
                        and stored_audit.get("status") == "complete"
                        and not stored_result["raw_json"].get("hybrid_batch_fallback")
                    ):
                        completed_on_resume.add(paper_id)
                        _record_item(paper_id, "graded", result_id=stored_result["result_id"])
                        yield {
                            "event": "paper_skipped",
                            "paper_id": paper_id,
                            "student_name": group.student_name,
                            "reason": "已保存完整成绩",
                            "kind": "existing",
                        }
                        continue
                    existing_results_by_student[student_id] = stored_result
                    details_rows = stored_result["details"]
                    completeness = audit_grading_details(
                        grader.rubric,
                        details_rows,
                    )
                    affected_major_ids = set(
                        major_question_ids_for_issues(completeness)
                    )
                    has_structured_audit = isinstance(
                        stored_audit,
                        dict,
                    )
                    has_unmapped_unexpected = (
                        has_structured_audit
                        and any(
                            major_question_id(
                                grader.rubric,
                                question_id,
                            )
                            is None
                            for question_id in completeness[
                                "unexpected_question_ids"
                            ]
                        )
                    )
                    replace_all_details = has_unmapped_unexpected or (
                        has_structured_audit and not affected_major_ids
                    )
                    if replace_all_details:
                        affected_major_ids = (
                            _rubric_major_question_ids(grader.rubric)
                        )
                    stored_result["affected_major_ids"] = (
                        affected_major_ids
                    )
                    stored_result["atomic_retry"] = bool(
                        affected_major_ids or has_structured_audit
                    )
                    stored_result["replace_all_details"] = (
                        replace_all_details
                    )
                    if replace_all_details:
                        skipped_questions_by_student.setdefault(
                            student_id,
                            set(),
                        )
                    else:
                        skipped_questions_by_student.setdefault(
                            student_id,
                            set(),
                        ).update({
                            detail["question_id"]
                            for detail in details_rows
                            if major_question_id(
                                grader.rubric,
                                detail["question_id"],
                            )
                            not in affected_major_ids
                        })

        def _cancel_batch(records: list[tuple[int, ExamPaperGroup, int]]) -> dict[str, Any]:
            for paper_id, _, student_id in records:
                _restore_paper(paper_id, student_id)
            return _finish_run("cancelled")

        def _assignment_conflict(paper_id: int, group: ExamPaperGroup) -> dict:
            _record_item(paper_id, "conflict", reason=ASSIGNMENT_CHANGED)
            return {"event": "paper_conflict", "paper_id": paper_id,
                    "student_name": group.student_name, "reason": ASSIGNMENT_CHANGED}

        current_records = []
        for idx, (paper_id, group, student_id) in enumerate(matched_records, start=1):
            if paper_id in completed_on_resume:
                continue
            if _cancel_requested():
                yield _cancel_batch(current_records)
                return
            if paper_id in batch_run_item_by_paper:
                _try_run_record_write(
                    "run_item_mark_grading",
                    lambda: run_store.mark_grading(batch_run_item_by_paper[paper_id]),
                )
            if not self.papers.update_exam_paper_status_if_current_assignment(paper_id, student_id, "grading"):
                yield _assignment_conflict(paper_id, group)
                continue
            current_records.append((paper_id, group, student_id))
            yield {
                "event": "grading_started",
                "paper_id": paper_id,
                "student_name": group.student_name,
                "current": idx,
                "total": total,
            }

        def _fail_paper(paper_id: int, group: ExamPaperGroup, student_id: int, exc: Exception) -> dict:
            reason = str(exc)
            if not self.papers.update_exam_paper_status_if_current_assignment(
                paper_id, student_id, "failed", reason,
            ):
                return _assignment_conflict(paper_id, group)
            retry_existing = existing_results_by_student.get(student_id)
            if retry_existing and retry_existing.get("atomic_retry"):
                self.results.record_result_retry_failure(
                    retry_existing["result_id"],
                    _failed_retry_attempt(exc, retry_existing["affected_major_ids"]),
                )
            _record_item(paper_id, "failed", reason=reason)
            return {"event": "grading_failed", "paper_id": paper_id,
                    "student_name": group.student_name, "error": reason,
                    "current": completed, "total": total}

        matched_records = current_records
        total = len(matched_records)
        if _cancel_requested():
            yield _cancel_batch(matched_records)
            return

        if not matched_records:
            yield _finish_run("completed")
            return

        if external_agent:
            if run is None or any(pid not in batch_run_item_by_paper for pid, _, _ in matched_records):
                yield _finish_run("failed")
                raise RuntimeError("批改队列未完整登记，未交付外部 Agent。")
            try:
                self.llm_client.bind_run(page_data_root, run, matched_records)
            except (OSError, ValueError):
                for pid, _, student_id in matched_records:
                    _restore_paper(pid, student_id)
                yield _finish_run("paused")
                raise

        completed = 0
        try:
            objective_completed = 0
            objective_total = 0
            subjective_completed = 0
            subjective_total = 0

            with ThreadPoolExecutor(max_workers=1) as executor:
                future = executor.submit(
                    run_ai_batch_grading,
                    session_id=session_id,
                    paper_groups=[group for _, group, _ in matched_records],
                    answer_regions=answer_regions,
                    rubric=grader.rubric,
                    answer_key=grader.answer_key,
                    llm_client=self.llm_client,
                    grading_model=grading_model,
                    objective_batch_size=bounded_int(
                        os.getenv("LLM_OBJECTIVE_BATCH_SIZE"),
                        OBJECTIVE_BATCH_SIZE_MAX,
                        OBJECTIVE_BATCH_SIZE_MIN,
                        OBJECTIVE_BATCH_SIZE_MAX,
                    ),
                    batch_workers=batch_worker_count,
                    rate_limiter=rate_limiter,
                    progress_callback=event_queue.put,
                    rubric_images_dir=get_path_manager().templates_dir / f"session_{session_id}" / "rubric_images",
                    skipped_questions_by_student=skipped_questions_by_student,
                    target_questions_by_student=targets_by_student,
                    question_tag_context=grader.question_tag_context,
                    step_index=self._operation_index(),
                    should_pause=lambda: _pause_requested() or _cancel_requested(),
                )
                # The batch joins its workers before returning. Queue a final
                # marker after their progress, including on failure, so a quiet
                # batch wakes the consumer as soon as the result is available.
                progress_done = object()
                future.add_done_callback(lambda _: event_queue.put(progress_done))
                while True:
                    event = event_queue.get()
                    if event is progress_done:
                        break
                    # Worker callbacks enqueue events. Count them here in one thread.
                    stage = event["stage"]
                    if stage == "objective_paper_summary":
                        objective_total = event["total_papers"]
                    elif stage == "objective_paper_processed":
                        objective_completed += 1
                    elif stage == "major_batch_summary":
                        subjective_total = event["total_batches"]
                    elif stage in {"major_batch_done", "major_batch_error"}:
                        subjective_completed += 1
                    else:
                        continue
                    if stage.startswith("objective_"):
                        phase, processed, target = "objective", objective_completed, objective_total
                        base, label, unit = 0.08, "客观题识别", "份答卷"
                    else:
                        phase, processed, target = "subjective", subjective_completed, subjective_total
                        base, label, unit = 0.48, "解答题批改", "批"
                    yield {
                        "event": "grading_progress",
                        "run_id": run.id if run is not None else None,
                        "stage": f"grading_{phase}",
                        "phase": phase,
                        "processed": processed,
                        "total": target,
                        "progress": base + 0.40 * processed / max(1, target),
                        "message": f"{label}已处理 {processed}/{target} {unit}" if target else f"本次无需{label}",
                    }
                batch_run = future.result()
            if external_agent:
                self.llm_client.finish_round()
            if _cancel_requested():
                yield _cancel_batch(matched_records)
                return
            fallback_items_by_key = _fallback_items_by_paper_key(batch_run.fallback_items)
            paper_key_by_paper_id = {
                paper_id: entry.paper_key
                for entry, (paper_id, _, _) in zip(batch_run.paper_entries, matched_records)
            }
        except Exception as exc:
            if _cancel_requested():
                yield _cancel_batch(matched_records)
                return
            for paper_id, group, student_id in matched_records:
                completed += 1
                yield _fail_paper(paper_id, group, student_id, exc)
            yield _finish_run("completed")
            return

        has_pending_work = False
        for result_index, (paper_id, group, student_id) in enumerate(matched_records):
            if _cancel_requested():
                yield _cancel_batch(matched_records[result_index:])
                return
            completed += 1
            retry_existing = existing_results_by_student.get(student_id)
            try:
                paper_key = paper_key_by_paper_id.get(paper_id, "")
                fallback_items = fallback_items_by_key.get(paper_key, [])
                if batch_run.paused and paper_key not in batch_run.results_by_paper_key:
                    _restore_paper(paper_id, student_id)
                    has_pending_work = True
                    continue
                result = batch_run.results_by_paper_key[paper_key]
                checkpoint = pause_checkpoints.get(paper_id)
                deferred = batch_run.deferred_questions.get(paper_key)
                if deferred and not result.grading_details and not fallback_items:
                    _restore_paper(paper_id, student_id)
                    has_pending_work = True
                    continue
                returned_ids = {detail.question_id for detail in result.grading_details}
                _merge_teacher_score_locks_into_result(
                    result,
                    teacher_score_locks_by_student.get(student_id, {}),
                    grader.rubric,
                    scan_batch_id=scan_batch_id,
                )

                atomic_major_retry = bool(retry_existing and retry_existing["atomic_retry"])
                partial_update = bool(checkpoint or (deferred and retry_existing))
                if partial_update:
                    existing = checkpoint or retry_existing
                    old_raw = existing["raw_json"]
                    catalog = QuestionIdCatalog.from_document(grader.rubric)
                    returned_identities = {catalog.resolve_detail(qid) or qid for qid in returned_ids}
                    old_fallback = (old_raw.get("hybrid_batch_fallback") or {}).get("items", [])
                    fallback_items = [
                        *[item for item in old_fallback if not _fallback_was_replaced(item, returned_identities, catalog)],
                        *fallback_items,
                    ]
                    incoming = dict(result.raw_json or {})
                    incoming["detail_metadata"] = {
                        key: value for key, value in (incoming.get("detail_metadata") or {}).items()
                        if (catalog.resolve_detail(key) or key) in returned_identities
                    }
                    result.raw_json = {**old_raw, **incoming}
                    result.raw_json.pop("deferred_question_ids", None)
                    result.raw_json.pop("hybrid_batch_fallback", None)
                    replacement_details = [detail for detail in result.grading_details if detail.question_id in returned_ids]
                    remove_question_ids = [
                        detail["question_id"] for detail in existing["details"]
                        if (catalog.resolve_detail(detail["question_id"]) or detail["question_id"]) in returned_identities
                    ]
                    replaced = set(remove_question_ids)
                    preserved = [
                        _detail_from_row(detail) for detail in existing["details"]
                        if detail["question_id"] not in replaced
                    ]
                    result.grading_details = [*preserved, *replacement_details]
                    result.total_score = existing["total_score"]
                    result.student_score = sum(detail.score_awarded for detail in result.grading_details)
                    result.raw_json["grading_completeness"] = audit_grading_details(grader.rubric, result.grading_details)
                    result.needs_human_review = details_require_review(result.grading_details, result.raw_json)
                elif atomic_major_retry:
                    existing = retry_existing
                    affected_major_ids = existing["affected_major_ids"]
                    if existing["replace_all_details"] and not affected_major_ids:
                        raise ValueError("Structured incomplete result has no rubric major questions to retry safely")
                    merged_raw_json = dict(existing["raw_json"])
                    merged_raw_json.pop("hybrid_batch_fallback", None)
                    merged_raw_json.pop("detail_metadata", None)
                    if result.raw_json:
                        merged_raw_json.update(result.raw_json)
                    merged_raw_json = merge_detail_metadata(existing["raw_json"], merged_raw_json,
                        [d["question_id"] for d in existing["details"] if existing["replace_all_details"]
                         or major_question_id(grader.rubric, d["question_id"]) in affected_major_ids]
                        + [d.question_id for d in result.grading_details])
                    preserved_details = [
                        _detail_from_row(detail)
                        for detail in existing["details"]
                        if not existing["replace_all_details"]
                        and major_question_id(grader.rubric, detail["question_id"]) not in affected_major_ids
                    ]
                    replacement_details = [
                        detail
                        for detail in result.grading_details
                        if major_question_id(grader.rubric, detail.question_id) in affected_major_ids
                    ]
                    merged_details = [*preserved_details, *replacement_details]
                    if fallback_items:
                        raise ValueError("Retry did not return every affected major-question part exactly once and in range")
                    result.total_score = existing["total_score"]
                    result.student_score = sum(detail.score_awarded for detail in merged_details)
                    merged_raw_json["grading_completeness"] = audit_grading_details(grader.rubric, merged_details)
                    result.needs_human_review = details_require_review(merged_details, merged_raw_json)
                    result.grading_details = merged_details
                    result.raw_json = merged_raw_json

                elif retry_existing:
                    existing = retry_existing
                    merged_raw_json = dict(existing["raw_json"])
                    merged_raw_json.pop("hybrid_batch_fallback", None)
                    merged_raw_json.pop("detail_metadata", None)
                    if result.raw_json:
                        merged_raw_json.update(result.raw_json)
                    merged_raw_json = merge_detail_metadata(existing["raw_json"], merged_raw_json,
                        [d.question_id for d in result.grading_details])

                    new_details_map = {d.question_id: d for d in result.grading_details}
                    merged_details = []
                    for old_detail in existing["details"]:
                        merged_details.append(new_details_map.pop(old_detail["question_id"], _detail_from_row(old_detail)))
                    merged_details.extend(new_details_map.values())
                    result.total_score = existing["total_score"]
                    result.student_score = sum(detail.score_awarded for detail in merged_details)
                    merged_raw_json["grading_completeness"] = audit_grading_details(grader.rubric, merged_details)
                    result.needs_human_review = details_require_review(merged_details, merged_raw_json)
                    result.grading_details = merged_details
                    result.raw_json = merged_raw_json

                if fallback_items:
                    result.needs_human_review = True
                    result.raw_json = dict(result.raw_json or {})
                    result.raw_json["hybrid_batch_fallback"] = {
                        "mode": "partial_failure",
                        "items": fallback_items,
                    }
                if deferred:
                    result.raw_json = dict(result.raw_json or {}, deferred_question_ids=deferred)
                    result.needs_human_review = True

                if _cancel_requested():
                    yield _cancel_batch(matched_records[result_index:])
                    return

                if atomic_major_retry or partial_update:
                    existing = checkpoint or retry_existing
                    if not partial_update:
                        affected = retry_existing["affected_major_ids"]
                        remove_question_ids = [
                            detail["question_id"] for detail in existing["details"]
                            if retry_existing["replace_all_details"]
                            or major_question_id(grader.rubric, detail["question_id"]) in affected
                        ]
                        replacement_details = [
                            detail for detail in result.grading_details
                            if major_question_id(grader.rubric, detail.question_id) in affected
                        ]
                    result_id = existing["result_id"]
                    assignment_is_current = self.results.replace_result_details_atomic(
                        result_id,
                        remove_question_ids,
                        replacement_details,
                        rubric=grader.rubric,
                        student_score=result.student_score,
                        needs_human_review=result.needs_human_review,
                        raw_json=result.raw_json,
                        scan_batch_id=scan_batch_id,
                        expected_assignment=(session_id, student_id, paper_id),
                        require_complete=not partial_update,
                    )
                else:
                    result_id = (
                        self.results.publish_session_result_if_current_assignment(
                            session_id,
                            student_id,
                            paper_id,
                            result,
                            scan_batch_id=scan_batch_id,
                        )
                    )
                    assignment_is_current = result_id is not None
                if not assignment_is_current:
                    yield _assignment_conflict(paper_id, group)
                    continue
                if deferred:
                    _record_item(paper_id, "pending", result_id=result_id)
                    has_pending_work = True
                    continue
                _record_item(paper_id, "graded", result_id=result_id)
                yield {
                    "event": "graded",
                    "paper_id": paper_id,
                    "result_id": result_id,
                    "student_name": result.student_name,
                    "score": result.student_score,
                    "total_score": result.total_score,
                    "needs_human_review": result.needs_human_review,
                    "current": completed,
                    "total": total,
                }
            except Exception as exc:
                yield _fail_paper(paper_id, group, student_id, exc)

        if _cancel_requested():
            yield _finish_run("cancelled")
        else:
            yield _finish_run("paused" if has_pending_work else "completed")

    def _existing_supplement_identities(
        self,
        session_id: int,
        data_root: Path,
    ) -> tuple[set[str], set[int]]:
        from backend.scan_grading.grading_run_identity import paper_fingerprint

        rows = self.papers.get_session_paper_identities(session_id)
        fingerprints = {
            paper_fingerprint(
                resolve_original_page_path(data_root, row["front_image"]),
                resolve_original_page_path(data_root, row["back_image"]) if row["back_image"] else None,
            )
            for row in rows
        }
        student_ids = {
            int(row["student_id"])
            for row in rows
            if row["student_id"] is not None
        }
        return fingerprints, student_ids

    def _classify_grading_candidates(
        self,
        matched_records: list[tuple[int, ExamPaperGroup, int]],
        *,
        run_store: GradingRunStore | None,
        run: GradingRun | None,
        config_fingerprint: str,
        on_write_failure: Callable[[str, BaseException], None] | None = None,
    ) -> Any:
        """判定候选答卷（去重/冲突/跳过已批），发出对应事件，返回待批改集合与账本项映射。

        恢复直接使用原运行项；这里登记新收到的候选答卷。
        """
        run_item_by_paper: dict[int, int] = {}
        if run_store is None or run is None or not matched_records:
            return list(matched_records), run_item_by_paper

        from backend.scan_grading.grading_run_identity import (
            CandidatePaper,
            classify_student_candidates,
            paper_fingerprint,
        )

        fingerprint_by_paper: dict[int, str] = {}
        candidates: list[CandidatePaper] = []
        for paper_id, group, student_id in matched_records:
            fp = paper_fingerprint(group.front_image, group.back_image)
            fingerprint_by_paper[paper_id] = fp
            candidates.append(
                CandidatePaper(
                    source_label=str(paper_id),
                    student_id=int(student_id),
                    paper_fingerprint=fp,
                    paper_id=paper_id,
                )
            )

        decisions = classify_student_candidates(candidates)
        decision_by_paper = {
            int(item.paper_id): item for item in decisions if item.paper_id is not None
        }

        grade_records: list[tuple[int, ExamPaperGroup, int]] = []
        for paper_id, group, student_id in matched_records:
            decision = decision_by_paper.get(paper_id)
            action = decision.action if decision is not None else "grade"
            reason = decision.reason if decision is not None else ""
            fp = fingerprint_by_paper.get(paper_id, "")
            if action == "grade":
                grade_records.append((paper_id, group, student_id))
                try:
                    run_item_by_paper[paper_id] = run_store.add_item(
                        run.id,
                        source_label=str(paper_id),
                        student_id=int(student_id),
                        paper_fingerprint=fp,
                        config_fingerprint=config_fingerprint,
                        status="pending",
                        paper_id=paper_id,
                    )
                except Exception as exc:
                    if on_write_failure is not None:
                        on_write_failure("run_item_add", exc)
                continue

            try:
                run_store.add_item(
                    run.id,
                    source_label=str(paper_id),
                    student_id=int(student_id),
                    paper_fingerprint=fp,
                    config_fingerprint=config_fingerprint,
                    status=action,
                    paper_id=paper_id,
                    disposition_reason=reason,
                )
            except Exception as exc:
                if on_write_failure is not None:
                    on_write_failure("run_item_add", exc)

            if action == "conflict":
                self.papers.update_exam_paper_status(paper_id, "skipped", reason or "同学生多份不同答卷冲突")
                yield {
                    "event": "paper_conflict",
                    "paper_id": paper_id,
                    "student_name": group.student_name,
                    "reason": reason,
                    "fingerprint": fp[:8],
                }
            elif action == "skipped_duplicate":
                self.papers.update_exam_paper_status(paper_id, "skipped", "本批次重复答卷")
                yield {
                    "event": "paper_skipped",
                    "paper_id": paper_id,
                    "student_name": group.student_name,
                    "reason": reason,
                    "kind": "duplicate",
                }
        return grade_records, run_item_by_paper

    def _record_attendance(
        self,
        session_id: int,
        students: list[dict],
        scanned_groups: list[ExamPaperGroup],
        issues: list,
    ) -> None:
        matched_ids = {int(group.student_id) for group in scanned_groups if group.student_id is not None}
        has_scan_issues = bool(issues)
        released = {int(row["student_id"]) for row in self.db.sessions.get_session_attendance(session_id)
                    if row.get("source_reason") == "教师解除错误答卷关联" and row["attendance_status"] == "absent"}
        rows: list[dict] = []
        for student in students:
            student_id = int(student["id"])
            if student_id in matched_ids:
                rows.append(
                    {
                        "student_id": student_id,
                        "attendance_status": "present",
                        "source_reason": "已成功匹配答卷",
                    }
                )
            else:
                rows.append(
                    {
                        "student_id": student_id,
                        "attendance_status": "absent",
                        "source_reason": ("教师解除错误答卷关联" if student_id in released else
                                          "未检测到有效答卷；请结合扫描异常确认" if has_scan_issues else "未检测到有效答卷"),
                    }
                )
        self.db.sessions.replace_session_attendance(session_id, rows)


def _target_question_ids_from_regions(regions: list[dict], rubric: dict | None = None) -> list[str]:
    raw_ids: list[str] = []
    seen: set[str] = set()
    for region in regions:
        qid = str(region.get("mapped_question_id") or region.get("detected_question_id") or "").strip()
        if qid in STUDENT_NAME_REGION_ALIASES:
            continue
        if not qid or qid in seen:
            continue
        seen.add(qid)
        raw_ids.append(qid)

    catalog = None
    if isinstance(rubric, dict) and rubric.get("questions"):
        from backend.question_id_contract import QuestionIdCatalog

        try:
            catalog = QuestionIdCatalog.from_document(rubric)
        except Exception:
            catalog = None

    result: list[str] = []
    out_seen: set[str] = set()
    for qid in raw_ids:
        # 父题展开为规范小问；小问/未知项解析为规范号或原样保留。
        expanded: tuple[str, ...] = ()
        if catalog is not None:
            expanded = catalog.expand(qid)
            if not expanded:
                resolved = catalog.resolve(qid)
                expanded = (resolved,) if resolved else (qid,)
        else:
            expanded = (qid,)
        for item in expanded:
            if item and item not in out_seen:
                out_seen.add(item)
                result.append(item)
    return result


def _question_sort_key(value: str) -> list[tuple[int, Any]]:
    return [
        (0, int(part)) if part.isdigit() else (1, part.lower())
        for part in re.split(r"(\d+)", str(value or ""))
    ]


def _merge_teacher_score_locks_into_result(
    result: GradingResult,
    locks_by_question_id: dict[str, dict[str, Any]],
    rubric: dict[str, Any],
    *,
    scan_batch_id: str | None,
) -> None:
    """Complete an in-memory batch result with pre-existing teacher scores."""

    if not locks_by_question_id:
        return
    details_by_question_id = {
        str(detail.question_id): detail
        for detail in result.grading_details
    }
    locked_question_ids: set[str] = set()
    for question_id, lock in locks_by_question_id.items():
        previous = details_by_question_id.get(question_id)
        details_by_question_id[question_id] = QuestionGradingDetail(
            question_id=question_id,
            score_awarded=float(lock["score_awarded"]),
            deduction_reason=(
                str(lock["deduction_reason"])
                if lock.get("deduction_reason") is not None
                else "教师人工批改已确认"
            ),
            knowledge_id=(
                previous.knowledge_id if previous is not None else "UNKNOWN"
            ),
            error_category="教师已确认",
            error_summary="teacher_score_locked",
            confidence_score=None,
            knowledge_ids=(
                list(previous.knowledge_ids) if previous is not None else []
            ),
            secondary_errors=(
                list(previous.secondary_errors) if previous is not None else []
            ),
            # The AI still graded this question; keep its score beside the
            # teacher final so exports can compare both tracks.
            ai_score_awarded=(
                detail_ai_score(previous) if previous is not None else None
            ),
        )
        locked_question_ids.add(question_id)

    merged_details = sorted(
        details_by_question_id.values(),
        key=lambda detail: _question_sort_key(detail.question_id),
    )
    completeness = audit_grading_details(rubric, merged_details)
    raw_json = dict(result.raw_json or {})
    raw_json["grading_completeness"] = completeness
    raw_json["teacher_score_locks"] = {
        "scan_batch_id": str(scan_batch_id or ""),
        "question_ids": sorted(
            locked_question_ids,
            key=_question_sort_key,
        ),
    }
    fallback = raw_json.get("hybrid_batch_fallback")
    has_fallback = bool(
        isinstance(fallback, dict)
        and isinstance(fallback.get("items"), list)
        and fallback["items"]
    )
    result.grading_details = merged_details
    result.student_score = sum(
        float(detail.score_awarded) for detail in merged_details
    )
    result.needs_human_review = (
        completeness["status"] != "complete"
        or has_fallback
        or any(
            detail.question_id not in locked_question_ids
            and (
                (
                    detail.confidence_score is not None
                    and detail.confidence_score < review_confidence_threshold(is_objective_detail(detail))
                )
                or str(detail.error_category or "") == "需复核"
            )
            for detail in merged_details
        )
    )
    result.raw_json = raw_json


def _fallback_items_by_paper_key(fallback_items: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    result: dict[str, list[dict[str, Any]]] = {}
    for item in fallback_items:
        paper_key = str(item.get("paper_key") or "").strip()
        if not paper_key:
            continue
        result.setdefault(paper_key, []).append(dict(item))
    return result


def _read_pairing_state(path: Path) -> dict[str, Any] | None:
    """Return a recorded pairing-state JSON object; raise when it cannot be read."""
    if not path.exists():
        return None
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise ValueError(
            f"答卷正反面配对状态读取失败：{path.name}（{exc}），"
            "请重新完成扫描预检后再批改"
        ) from exc
    if not isinstance(value, dict):
        raise ValueError(
            f"答卷正反面配对状态读取失败：{path.name} 内容不是 JSON 对象，"
            "请重新完成扫描预检后再批改"
        )
    return value


def _parity_from_pairing_state(payload: dict[str, Any], extra_key: str | None = None) -> str | None:
    source = payload
    if extra_key is not None:
        extra = payload.get(extra_key)
        source = extra if isinstance(extra, dict) else {}
    raw_parity = source.get("front_page_parity")
    if raw_parity is not None:
        parity = str(raw_parity).strip().lower()
        if parity in {"odd", "even"}:
            return parity
        # 已记录但无效：按任意一面继续会把答卷页面配错，必须中止。
        raise ValueError(
            f"答卷正反面配对状态无效：front_page_parity={raw_parity!r}，"
            "请重新完成扫描预检后再批改"
        )
    raw_role = source.get("template_first_page_role")
    if raw_role is not None:
        role = str(raw_role).strip().lower()
        if role == "back":
            return "even"
        if role == "front":
            return "odd"
        raise ValueError(
            f"答卷正反面配对状态无效：template_first_page_role={raw_role!r}，"
            "请重新完成扫描预检后再批改"
        )
    # 预检接口响应的嵌套形态（page_assignment.first_page_role/front_page_parity）。
    assignment = payload.get("page_assignment")
    if isinstance(assignment, dict) and source is payload:
        return _parity_from_pairing_state(
            {
                "front_page_parity": assignment.get("front_page_parity"),
                "template_first_page_role": assignment.get("first_page_role"),
            }
            if ("front_page_parity" in assignment or "first_page_role" in assignment)
            else {}
        )
    return None


def _session_front_page_parity(session_id: int, scan_analysis: Any = None) -> str:
    """Return the front-page parity recorded by the scan preflight.

    配对状态以扫描预检结果（scan_analysis_latest.json）为准；状态文件
    存在但读不出来时必须报错——在正反面位置未知时默认按奇数页配对，
    会把答卷页面静默配错。两者都没有记录时沿用默认 odd。
    """
    session_dir = get_path_manager().templates_dir / f"session_{session_id}"
    payload = scan_analysis if isinstance(scan_analysis, dict) else None
    if payload is None:
        payload = _read_pairing_state(session_dir / "scan_analysis_latest.json")
    if isinstance(payload, dict):
        parity = _parity_from_pairing_state(payload)
        if parity is not None:
            return parity
    # 兼容入口：workflow_state.json 的 extra 曾用于承载配对状态。
    state = _read_pairing_state(session_dir / "workflow_state.json")
    if isinstance(state, dict):
        parity = _parity_from_pairing_state(state, extra_key="extra")
        if parity is not None:
            return parity
    return "odd"


def _load_rubric_for_preflight(rubric_path: Path) -> dict:
    """读取评分依据并返回规范化题号的内存副本；磁盘文件保持不变。"""
    try:
        payload = json.loads(rubric_path.read_text(encoding="utf-8"))
    except Exception as exc:
        # 评分依据读不出来时绝不能按空内容继续：空 rubric 会让
        # 身份校验被跳过、教师最终分校验失真，必须中止并报出文件名。
        raise ValueError(
            f"评分依据文件读取失败：{rubric_path.name}（{exc}），"
            "请修复该文件后重新发起批改"
        ) from exc
    if not isinstance(payload, dict):
        raise ValueError(
            f"评分依据文件内容不是 JSON 对象：{rubric_path.name}，"
            "请修复该文件后重新发起批改"
        )
    from backend.question_id_contract import canonicalize_question_document

    try:
        return canonicalize_question_document(payload)
    except Exception:
        # 题号无法解析时退回原始内存副本，绝不写磁盘，也不阻断批改预检。
        return payload


def _validate_session_exam_identity(session: dict | None, rubric: dict) -> None:
    if not session or not isinstance(rubric, dict):
        return
    session_name = str(session.get("session_name") or "")
    exam_title = str(rubric.get("exam_title") or rubric.get("title") or "")
    session_tokens = _exam_identity_tokens(session_name)
    rubric_tokens = _exam_identity_tokens(exam_title)
    if not session_tokens or not rubric_tokens:
        return
    if session_tokens.isdisjoint(rubric_tokens):
        raise ValueError(
            "当前考试批改与评分标准疑似不匹配："
            f"考试名称为“{session_name}”，评分标准标题为“{exam_title}”。"
            "请先在“评分依据与会话”页重新绑定本场考试对应的评分标准。"
        )


def _exam_identity_tokens(text: str) -> set[str]:
    tokens: set[str] = set()
    for match in re.findall(r"(?<!\d)(\d{4})(?!\d)", str(text or "")):
        tokens.add(match)
    for month, day in re.findall(r"(?<!\d)(\d{1,2})\s*[./月-]\s*(\d{1,2})(?:\s*日)?(?!\d)", str(text or "")):
        tokens.add(f"{int(month):02d}{int(day):02d}")
    return tokens


def apply_scan_manual_decisions(
    analysis: ScanAnalysis,
    manual_decisions: list[dict],
    students: list[dict],
) -> list[ExamPaperGroup]:
    student_by_id = {int(student["id"]): student for student in students}
    issue_by_id = {issue.issue_id: issue for issue in analysis.issues}
    decided_issue_ids: set[str] = set()
    result = [replace(group) for group in analysis.groups]

    for decision in manual_decisions:
        group_source_label = str(decision.get("group_source_label") or "")
        if group_source_label or decision.get("group_front_image"):
            candidates = [g for g in result if g.source_label == group_source_label and (
                not decision.get("group_front_image") or str(g.front_image) == str(decision["group_front_image"])
            )]
            if len(candidates) != 1:
                raise ValueError("答卷匹配目标不唯一或已变化，请重新检查扫描归属。")
            group = candidates[0]
            if decision.get("action") in {"invalid", "pending"}:
                result.remove(group)
                continue
            if str(decision.get("action") or "") != "match":
                continue
            try:
                student_id = int(decision.get("student_id"))
            except (TypeError, ValueError):
                continue
            student = student_by_id.get(student_id)
            if student is None:
                continue
            group.student_id = student_id
            group.student_name = str(student["name"])
            group.match_method = "manual"
            group.match_score = 1.0
            continue

        issue_id = str(decision.get("issue_id") or "")
        action = str(decision.get("action") or "")
        issue = issue_by_id.get(issue_id)
        if not issue:
            continue
        decided_issue_ids.add(issue_id)
        if action == "invalid":
            continue
        if action != "match" or issue.back_image is None:
            continue
        try:
            student_id = int(decision.get("student_id"))
        except (TypeError, ValueError):
            continue
        student = student_by_id.get(student_id)
        if not student:
            continue
        result.append(
            ExamPaperGroup(
                front_image=issue.front_image,
                back_image=issue.back_image,
                student_name=str(student["name"]),
                student_id=student_id,
                detected_name=issue.detected_name,
                source_label=issue.source_label,
                enhanced_front_image=issue.enhanced_front_image,
                enhanced_back_image=issue.enhanced_back_image,
                detected_class_name=issue.detected_class_name,
                match_method="manual",
                match_score=1.0,
            )
        )

    match_snapshot = {"groups": [
        {
            "id": str(index), "student_id": group.student_id,
            "student_name": group.student_name, "detected_name": group.detected_name,
            "detected_class_name": group.detected_class_name, "match_method": group.match_method,
            "match_score": group.match_score,
            "front_media_url": str(group.front_image), "back_media_url": str(group.back_image),
        }
        for index, group in enumerate(result)
    ]}
    resolve_legacy_scan_matches(match_snapshot, students)
    resolved = []
    unresolved: list[ScanIssue] = []
    for group, row in zip(result, match_snapshot["groups"], strict=True):
        if row["student_id"] is None:
            unresolved.append(ScanIssue(
                issue_id=f"legacy_unmatched_{len(unresolved) + 1}", issue_type="needs_confirmation",
                message="请按学号和班级确认学生。", front_image=group.front_image, back_image=group.back_image,
                source_label=group.source_label, detected_name=group.detected_name or group.student_name,
            ))
            continue
        group.student_id = row["student_id"]
        resolved.append(group)
    final = preflight_match_status(match_snapshot, students)
    if final["conflicts"]:
        # Before attendance, paper registration, score writes or model requests.
        raise ValueError("答卷归属存在冲突，请返回扫描预检处理后再批改。")
    analysis.issues = [issue for issue in analysis.issues if issue.issue_id not in decided_issue_ids]
    analysis.issues.extend(unresolved)
    return resolved


def _apply_manual_decisions(
    analysis: ScanAnalysis,
    manual_decisions: list[dict],
    students: list[dict],
) -> list[ExamPaperGroup]:
    return apply_scan_manual_decisions(analysis, manual_decisions, students)


def _attach_enhanced_paths(groups: Iterable[ExamPaperGroup], output_dir: Path, data_root: Path) -> None:
    tasks: list[tuple[ExamPaperGroup, str, Path]] = []
    for group in groups:
        for field, original in (("enhanced_front_image", group.front_image),
                                ("enhanced_back_image", group.back_image)):
            if original is None:
                continue
            stored = getattr(group, field)
            if stored is not None:
                enhanced = resolve_original_page_path(data_root, stored)
                if enhanced.is_file():
                    setattr(group, field, enhanced)
                    continue
            tasks.append((group, field, original))
    if not tasks:
        return

    workers = min(len(tasks), os.cpu_count() or 4)
    with ThreadPoolExecutor(max_workers=workers) as executor:
        futures = [executor.submit(_enhance_or_original, path, output_dir) for _, _, path in tasks]
        for (group, field, _path), future in zip(tasks, futures, strict=True):
            setattr(group, field, future.result())


def _enhance_or_original(path: Path, output_dir: Path) -> Path:
    try:
        return enhance_image_file(path, output_dir)
    except Exception:
        return path


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, str(default)))
    except (TypeError, ValueError):
        return default
