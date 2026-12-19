"""错因整理与个人报告的统一整理流程。

默认补缺失。手动整理可重试失败项；明确勾选更新才重新生成已有内容。
查看与更新提醒不触发模型。成功替换一份主结果，失败保留已有内容。
"""

from __future__ import annotations

import logging
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

from backend.class_analysis import (
    ClassAnalysisStateStore,
    _now_iso,
    run_cause_analysis,
    submit_class_analysis_generate,
)
from backend.jobs.manager import JobContext, JobManager
from backend.jobs.store import JobRecord
from backend.repositories.access import as_grading_repositories
from backend.repositories.grading_database import open_grading_repositories
from integration.data_generation import (
    file_state,
    grading_read_token,
    question_bank_read_token,
)
from integration.result_cache import ResultCache, get_or_compute_versioned
from path_manager import resolve_stored_file_path

LOGGER = logging.getLogger(__name__)

PIPELINE_KIND = "pipeline"
PERSONAL_ANALYSIS_REPORT_TYPE = "personal_analysis_html"
_PERSONAL_RESULT_COUNTS = ("generated", "failed", "skipped", "render_failed")


def run_report_pipeline(
    context: JobContext,
    *,
    db_path: Path,
    reports_dir: Path,
    data_root: Path | None,
    llm_client_factory: Callable[[], Any] | None,
    exporter_factory: Callable[..., Any] | None = None,
) -> dict[str, object]:
    """先生成个人报告，再生成单题讲评；每步只补缺失内容。"""

    session_id = int(context.payload["session_id"])
    mode = "auto" if str(context.payload.get("mode") or "") == "auto" else "manual"
    regenerate_existing = context.payload.get("regenerate_existing") is True and mode == "manual"
    store = ClassAnalysisStateStore(Path(reports_dir))
    if (state := store.load(session_id)) and state.get("read_error"):
        raise ValueError(state["read_error"])
    # 成绩导入考试只走选择题选项映射（题库错法已有时零调用），且不生成个人报告。
    from backend.score_import.context import is_import_session_data_root
    from backend.session_analysis import infer_data_root

    data_root = data_root or infer_data_root(Path(db_path))
    import_option_only = is_import_session_data_root(data_root, session_id)

    client = llm_client_factory() if llm_client_factory is not None else None
    if client is None and not import_option_only:
        # 未配置内容生成模型：不静默换模型，记 not_configured 供页面降级显示；
        # 只写状态字段，已有内容原样保留。
        store.save(
            session_id,
            status="not_configured",
            generated_at=_now_iso(),
        )
        return {
            "session_id": session_id,
            "kind": PIPELINE_KIND,
            "mode": mode,
            "status": "not_configured",
        }

    db = open_grading_repositories(Path(db_path))
    try:
        context.raise_if_cancelled()
        personal_summary = dict.fromkeys(_PERSONAL_RESULT_COUNTS, 0)
        if not import_option_only:
            context.report(0.02, "report_pipeline", "正在整理跨场卡点和个人报告")
            personal_summary = generate_pending_personal_reports(
                context,
                db=db,
                session_id=session_id,
                reports_dir=Path(reports_dir),
                data_root=data_root,
                client=client,
                exporter_factory=exporter_factory,
                regenerate_existing=regenerate_existing,
                progress_band=(0.02, 0.74),
                progress_stage="report_pipeline",
            )
        context.report(0.75, "report_pipeline", "正在生成单题讲评")
        try:
            causes = run_cause_analysis(
                context,
                db=db,
                data_root=data_root,
                store=store,
                llm_client_factory=lambda: client,
                retry_failed=(mode == "manual"),
                regenerate_existing=regenerate_existing,
                progress_band=(0.75, 0.98),
                progress_stage="report_pipeline",
            )
        except Exception:
            context.raise_if_cancelled()
            LOGGER.warning("report pipeline causes stage failed", exc_info=True)
            causes = {"kind": "causes", "status": "error"}

    finally:
        db.close()

    ready = (
        causes.get("status") == "ready"
        and not any(personal_summary[key] for key in ("failed", "render_failed"))
    )
    context.report(0.99, "report_pipeline", "ready" if ready else "partial")
    return {
        "session_id": session_id,
        "kind": PIPELINE_KIND,
        "mode": mode,
        "causes": causes,
        "personal_reports": personal_summary,
        "status": "ready" if ready else "partial",
    }


def generate_pending_personal_reports(
    context: JobContext,
    *,
    db: Any,
    session_id: int,
    reports_dir: Path,
    data_root: Path | None,
    client: Any,
    exporter_factory: Callable[..., Any] | None,
    regenerate_existing: bool = False,
    progress_band: tuple[float, float] = (0.0, 1.0),
    progress_stage: str = "report_pipeline",
) -> dict[str, int]:
    """默认补缺失，明确选择更新时生成新正文，失败保持上次成功结果。"""
    from backend.personal_reports import pending_personal_report_ids, personal_report_states

    states = personal_report_states(db, int(session_id), Path(reports_dir), include_generation_scope=True)
    targets = pending_personal_report_ids(
        states["students"], regenerate_existing=regenerate_existing,
    )
    # 已有正文的学生只补缺失或证据变化的跨场结论，不重写教师已保存的正文。
    saved = {row["student_id"] for row in states["students"]
             if row["can_generate"] and not row["read_error"]} - targets
    if saved:
        from backend.reporting.analysis_report_exporter import pending_report_reviews
        from backend.session_analysis import assemble_session_analysis

        try:
            source = assemble_session_analysis(db, session_id, data_root=data_root, page_only=True,
                                               include_answer_evidence=True)
            targets.update(pending_report_reviews(db, source, reports_dir, saved))
        except Exception as exc:
            context.raise_if_cancelled()
            LOGGER.warning("saved report cross-exam check unavailable (%s)", type(exc).__name__)
    if not targets:
        return dict.fromkeys(_PERSONAL_RESULT_COUNTS, 0)
    if exporter_factory is None:
        from backend.reporting.analysis_report_exporter import AnalysisReportGenerator

        exporter_factory = AnalysisReportGenerator
    lo, hi = progress_band
    total = len(targets)
    from backend.files.storage_ledger import track_storage_paths
    staging_dir = tempfile.TemporaryDirectory(
        dir=Path(reports_dir), prefix=f".pipeline-{context.job_id}-"
    )
    with track_storage_paths(data_root or Path(reports_dir).parent, Path(staging_dir.name)), staging_dir as staging:
        exporter = exporter_factory(
            db,
            Path(staging),
            llm_client_factory=lambda: client,
            data_root=data_root,
            reports_dir=Path(reports_dir),
        )
        # 叙述与索引写入受控缓存目录供在线读取；临时 HTML 出参随目录清理。
        try:
            exporter.export_session(
                int(session_id),
                PERSONAL_ANALYSIS_REPORT_TYPE,
                student_ids=targets,
                regenerate_existing=regenerate_existing,
                html_only=True,
                progress_callback=lambda done: context.report(
                    lo + (hi - lo) * min(total, int(done)) / total,
                    progress_stage,
                    f"正在整理跨场卡点和个人报告 {min(total, int(done))}/{total}",
                ),
                cancel_check=context.raise_if_cancelled,
            )
        finally:
            # 只补跨场结论时，个人报告正文目录的修改时间不变。
            _PIPELINE_STATUS_CACHE.clear()
    return {
        key: int(exporter.last_personal_summary.get(key, 0))
        for key in _PERSONAL_RESULT_COUNTS
    }


def pending_review_count(
    db: Any,
    session_id: int,
    session: dict[str, Any],
    workspace: Any,
    *,
    review_service: Any | None = None,
) -> int:
    """待复核条目数：未评分 + 待复核 + 处理失败，与复核页 teacher_pending 同源。"""
    from backend.review.manual_context import current_manual_context
    from backend.review.service import ReviewApplicationService

    service = (
        review_service if review_service is not None
        else ReviewApplicationService(as_grading_repositories(db))
    )
    manual_context = current_manual_context(
        int(session_id), workspace, read_only=True
    )
    questions = service.list_questions(
        int(session_id), session,
        scope="teacher_pending", manual_context=manual_context,
    )
    return sum(question.total_count for question in questions)


_PIPELINE_STATUS_CACHE = ResultCache(16, max_bytes=8 * 1024 * 1024)


def build_report_pipeline_status(
    *,
    db: Any,
    session_id: int,
    reports_dir: Path,
    review_pending: int,
    active_job_id: int | None,
    retry_failed: bool = True,
    regenerate_existing: bool = False,
) -> dict[str, Any]:
    """「AI 整理」状态：配置、复核待办与两阶段待补数量（默认按手动口径）。

    默认待补缺失正文。已有正文由教师明确选择更新。
    """
    repositories = as_grading_repositories(db)
    planned = get_or_compute_versioned(
        _PIPELINE_STATUS_CACHE,
        (
            "report-pipeline-status",
            str(Path(repositories.db_path).resolve(strict=False)),
            int(session_id),
            str(Path(reports_dir).resolve(strict=False)),
            bool(retry_failed),
            bool(regenerate_existing),
        ),
        lambda: _report_pipeline_token(
            repositories, int(session_id), Path(reports_dir)
        ),
        lambda: _report_pipeline_plan(
            repositories,
            int(session_id),
            Path(reports_dir),
            retry_failed=retry_failed,
            regenerate_existing=regenerate_existing,
        ),
    )
    return {
        "auto_generate": planned["auto_generate"],
        "configured": planned["configured"],
        "service_name": planned["service_name"],
        "model_name": planned["model_name"],
        "active_job_id": active_job_id,
        "review_pending": int(review_pending),
        "causes": planned["causes"],
        "personal_reports": planned["personal_reports"],
        "themes": planned["themes"],
        "complete": planned["complete"],
    }


def _report_pipeline_token(
    repositories: Any, session_id: int, reports_dir: Path
) -> tuple | None:
    """All inputs the planning read touches; None disables the cache."""
    from backend.session_analysis import infer_data_root, question_bank_db_path

    grading = grading_read_token(repositories)
    if grading is None:
        return None
    # Saves atomically replace per-session files; legacy indices are immutable
    # except when their own file changes. Unrelated report directories are not inputs.
    parts: list[Any] = [
        grading,
        file_state(reports_dir / ".class_analysis" / f"{session_id}.json"),
        file_state(
            reports_dir / ".personal_reports" / f"session_{session_id}"
        ),
        file_state(reports_dir / ".analysis_narrative_cache" / "personal_index" / f"session_{session_id}.json"),
        _content_generation_file_states(),
    ]
    root = infer_data_root(repositories.db_path)
    if root is not None:
        session_row = (
            repositories.sessions.get_grading_session(int(session_id)) or {}
        )
        rubric_value = session_row.get("rubric_path")
        answer_key_value = session_row.get("answer_key_path")
        parts.extend(
            (
                file_state(
                    resolve_stored_file_path(rubric_value, data_root=root)
                )
                if str(rubric_value or "").strip()
                else ("rubric", "unset"),
                file_state(
                    resolve_stored_file_path(answer_key_value, data_root=root)
                )
                if str(answer_key_value or "").strip()
                else ("answer_key", "unset"),
                file_state(
                    root
                    / "templates"
                    / f"session_{session_id}"
                    / "import_context.json"
                ),
                file_state(
                    root
                    / "config"
                    / "uploaded"
                    / f"evidence_snapshot-{session_id}.json"
                ),
                file_state(
                    root
                    / "config"
                    / "uploaded"
                    / "config_sources"
                    / f"session-{session_id}"
                    / "active.json"
                ),
            )
        )
    qb_path = question_bank_db_path(repositories.db_path)
    if qb_path is not None:
        qb = question_bank_read_token(qb_path, "materials", "training_records")
        if qb is None:
            return None
        parts.append(qb)
    return tuple(parts)


def _content_generation_file_states() -> tuple:
    """File inputs behind resolve_content_generation_settings/public_info."""
    from backend.llm.api_profiles import (
        _backup_path,
        _migration_marker_path,
        get_api_profile_store,
    )

    store = get_api_profile_store()
    return tuple(
        file_state(path)
        for path in (
            store.path,
            _backup_path(store.path),
            store.task_bindings_path,
            _migration_marker_path(store.path),
            *store.legacy_paths,
        )
    )


def _report_pipeline_plan(
    repositories: Any,
    session_id: int,
    reports_dir: Path,
    *,
    retry_failed: bool,
    regenerate_existing: bool,
) -> dict[str, Any]:
    from backend.model_profiles.content_generation import (
        content_generation_public_info,
        resolve_content_generation_settings,
    )
    from backend.personal_reports import pending_personal_report_ids, personal_report_states
    from backend.reporting.analysis_report_exporter import (
        build_analysis_preflight,
        plan_cause_calls,
    )

    store = ClassAnalysisStateStore(Path(reports_dir))
    state = store.load(int(session_id)) or {}
    configured = resolve_content_generation_settings() is not None
    service_name, model_name = content_generation_public_info()

    from backend.session_analysis import assemble_session_analysis, enrich_personal_questions

    cause_data = assemble_session_analysis(repositories, int(session_id), page_only=True, include_answer_evidence=True)
    personal_states = personal_report_states(
        repositories, int(session_id), Path(reports_dir), data=cause_data, include_generation_scope=True,
    )["students"]
    personal_pending_ids = pending_personal_report_ids(
        personal_states, regenerate_existing=regenerate_existing,
    )
    eligible = {entry["student_id"] for entry in personal_states if entry["can_generate"]}
    personal_total = len(eligible)
    report_data = None
    if personal_pending_ids:
        # 个人报告需要作答、题面和题库依据。错因预估可共用这份文字数据。
        report_data = assemble_session_analysis(repositories, int(session_id))
        enrich_personal_questions(repositories, report_data, None,
                                  include_images=False, include_markup=False)
    cause_plan = plan_cause_calls(
        repositories,
        int(session_id),
        reports_dir=Path(reports_dir),
        retry_failed=retry_failed,
        regenerate_existing=regenerate_existing,
        cause_data=cause_data,
        prepared_data=report_data,
    )
    personal_plan = build_analysis_preflight(
        repositories,
        int(session_id),
        PERSONAL_ANALYSIS_REPORT_TYPE,
        reports_dir=Path(reports_dir),
        student_ids=eligible,
        # 错因预估已在上面按手动口径算过，这里不重复计算。
        include_causes=False,
        regenerate_existing=regenerate_existing,
        prepared_data=report_data or cause_data,
    ) if eligible else {
        "call_count": 0,
        "cache_hits": 0,
        "estimated_total_tokens": 0,
    }
    complete = not cause_plan["pending_questions"] and not personal_plan["call_count"]
    return {
        "auto_generate": bool(state.get("auto_generate", True)),
        "configured": configured,
        "service_name": service_name if configured else None,
        "model_name": model_name if configured else None,
        "causes": {
            "pending_questions": int(cause_plan["pending_questions"]),
            "pending_question_ids": cause_plan["pending_question_ids"],
            "total_questions": int(cause_plan["total_questions"]),
            "call_count": int(cause_plan["call_count"]),
            "estimated_tokens": int(cause_plan["estimated_tokens"]),
        },
        "themes": {"pending_patterns": 0, "call_count": 0, "estimated_tokens": 0},
        "personal_reports": {
            "pending": int(personal_plan["call_count"]),
            "total": personal_total,
            "call_count": int(personal_plan["call_count"]),
            "cache_hits": int(personal_plan["cache_hits"]),
            "estimated_tokens": int(personal_plan["estimated_total_tokens"]),
        },
        "complete": complete,
    }


def maybe_auto_generate_report_pipeline(
    *,
    manager: JobManager,
    db: Any,
    session_id: int,
    reports_dir: Path,
    workspace: Any,
) -> JobRecord | None:
    """阅卷+复核完成后的自动触发；任何校验失败都不产生模型调用。

    开关关、仍有未批完答卷或待复核条目时不提交；判定待复核来源失败时
    同样不提交（不冒进产生费用）。全部内容已当前、或已有进行中 job 时
    幂等跳过；未配置模型时记 not_configured 状态供页面降级显示。
    """
    # An external grading run does not authorize a separate paid report job,
    # including when a teacher later confirms the last item in review.
    if workspace.upload_batch_exists(int(session_id)):
        run = workspace.get_grading_run(int(session_id))
        if run and run.get("executor") == "external_agent":
            return None
    repositories = as_grading_repositories(db)
    store = ClassAnalysisStateStore(Path(reports_dir))
    existing = store.load(int(session_id))
    if existing is not None and not bool(existing.get("auto_generate", True)):
        return None
    if repositories.results.list_incomplete_results(int(session_id)):
        return None
    session = repositories.sessions.get_grading_session(int(session_id))
    if session is None:
        return None
    try:
        if pending_review_count(
            repositories, int(session_id), session, workspace
        ) > 0:
            return None
    except Exception:
        LOGGER.warning(
            "report pipeline review check failed for session %s",
            session_id,
            exc_info=True,
        )
        return None
    # 自动口径（不重试失败）下无可补内容时不再排队空跑。
    status = build_report_pipeline_status(
        db=repositories,
        session_id=int(session_id),
        reports_dir=Path(reports_dir),
        review_pending=0,
        active_job_id=None,
        retry_failed=False,
    )
    if status["complete"]:
        return None
    if not status["configured"]:
        # 只写状态字段，已有内容原样保留。
        store.save(
            int(session_id),
            status="not_configured",
            generated_at=_now_iso(),
        )
        return None
    return submit_class_analysis_generate(
        manager=manager,
        session_id=int(session_id),
        mode="auto",
    )


def build_report_pipeline_auto_trigger(
    *,
    manager: JobManager,
    db_path: Path,
    reports_dir: Path,
    exams_dir: Path,
    templates_dir: Path,
    data_root: Path | None,
) -> Callable[[int], None]:
    """供 grading_run handler 在批改完成后调用的闭包；任何失败不外抛。

    job 环境没有 API 依赖注入，按只读口径自建最小 workspace 读取复核待办。
    """
    from backend.scan_grading.workspace import ScanGradingWorkspace

    workspace = ScanGradingWorkspace(
        exams_root=Path(exams_dir),
        templates_root=Path(templates_dir),
        grading_db_path=Path(db_path),
        data_root=Path(data_root) if data_root is not None else None,
    )

    def trigger(session_id: int) -> None:
        maybe_auto_generate_report_pipeline(
            manager=manager,
            db=open_grading_repositories(Path(db_path)),
            session_id=int(session_id),
            reports_dir=Path(reports_dir),
            workspace=workspace,
        )

    return trigger
