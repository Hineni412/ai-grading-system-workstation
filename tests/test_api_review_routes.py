from __future__ import annotations
import json
import sqlite3
from pathlib import Path
import pytest


from fastapi.testclient import TestClient
from backend.repositories.grading_database import open_grading_repositories


from unittest.mock import MagicMock, patch
from backend.domain_models import GradingResult, QuestionGradingDetail
from backend.repositories.db_manager import DBManager


from typing import Any


from dataclasses import dataclass

from PIL import Image


from dataclasses import replace

from backend.review.service import ReviewApplicationService, ReviewConfirmationInput, ReviewRevisionConflictError
from backend.review.manual_review_service import ManualReviewService


analysis_report_COMPLETE_RAW_JSON = json.dumps(
    {"grading_completeness": {"status": "complete"}},
    ensure_ascii=False,
)


analysis_report_PERSONAL_NARRATIVE = {
    "overall_comment": "整体表现稳定，丢分集中在证明题。",
    "question_analyses": [
        {
            "question_id": "Q2",
            "analysis": "证明过程缺关键步骤，建议写出中间结论。",
            "root_cause_type": "method",
        }
    ],
    "strengths": ["选择题全对，基础扎实"],
    "problems": [{"title": "证明书写不完整", "detail": "第 2 题丢了过程分"}],
    "suggestions": [
        {"title": "重做证明题", "timeframe": "本周", "detail": "练 3 道同类题"}
    ],
}


def analysis_report__seed_analysis_session(db, root: Path) -> int:
    """三名学生：张三/李四正常参考，王五缺考。rubric 两题共 100 分。"""
    config_dir = root / "config" / "uploaded"
    config_dir.mkdir(parents=True, exist_ok=True)
    rubric = {
        "exam_title": "单元测试",
        "subject": "数学",
        "total_score": 100,
        "questions": [
            {
                "question_id": "Q1",
                "question_type": "choice",
                "max_score": 60,
                "stem_summary": "识别轴对称图形",
            },
            {
                "question_id": "Q2",
                "question_type": "proof",
                "max_score": 40,
                "stem_summary": "证明线段数量关系",
            },
        ],
    }
    answer_key = {
        "questions": [
            {"question_id": "Q1", "canonical_answer": "B"},
            {"question_id": "Q2", "canonical_answer": "AB=BD+DH"},
        ]
    }
    rubric_path = config_dir / "rubric.json"
    answer_path = config_dir / "answer_key.json"
    rubric_path.write_text(json.dumps(rubric, ensure_ascii=False), encoding="utf-8")
    answer_path.write_text(json.dumps(answer_key, ensure_ascii=False), encoding="utf-8")
    session_id = db.sessions.create_grading_session(
        "单元测试", str(rubric_path), str(answer_path)
    )

    with sqlite3.connect(db.db_path) as conn:
        students = {}
        for code, name in (("001", "张三"), ("002", "李四"), ("003", "王五")):
            students[name] = int(
                conn.execute(
                    "INSERT INTO students (student_code, name, class_name) VALUES (?, ?, ?)",
                    (code, name, "1 班"),
                ).lastrowid
            )
        for name, total, awarded, review in (
            ("张三", 100, 90, 0),
            ("李四", 100, 50, 1),
        ):
            student_id = students[name]
            paper_id = int(
                conn.execute(
                    """
                    INSERT INTO exam_papers (
                        session_id, front_image, back_image, student_id,
                        match_status, processing_status
                    ) VALUES (?, '', '', ?, 'matched', 'graded')
                    """,
                    (session_id, student_id),
                ).lastrowid
            )
            result_id = int(
                conn.execute(
                    """
                    INSERT INTO session_results (
                        session_id, student_id, paper_id, total_score, student_score,
                        needs_human_review, raw_json
                    ) VALUES (?, ?, ?, 100, ?, ?, ?)
                    """,
                    (
                        session_id,
                        student_id,
                        paper_id,
                        awarded,
                        review,
                        analysis_report_COMPLETE_RAW_JSON,
                    ),
                ).lastrowid
            )
            conn.execute(
                """
                INSERT INTO session_details (
                    result_id, question_id, score_awarded, deduction_reason,
                    knowledge_ids, error_category, error_summary
                ) VALUES (?, 'Q1', ?, ?, '["UNKNOWN"]', ?, ?)
                """,
                (
                    result_id,
                    60 if awarded >= 60 else 30,
                    None if awarded >= 60 else "objective_answer=C",
                    None if awarded >= 60 else "答错",
                    None,
                ),
            )
            if review:
                conn.execute(
                    "UPDATE session_details SET confidence_score=70 WHERE result_id=? AND question_id='Q1'",
                    (result_id,),
                )
            conn.execute(
                """
                INSERT INTO session_details (
                    result_id, question_id, score_awarded, deduction_reason,
                    knowledge_ids, error_category, error_summary
                ) VALUES (?, 'Q2', ?, ?, '["UNKNOWN"]', ?, ?)
                """,
                (
                    result_id,
                    30 if awarded >= 60 else 20,
                    "缺关键步骤",
                    "过程不完整",
                    "缺 BE⊥AC 步骤",
                ),
            )
        for name, status in (
            ("张三", "present"),
            ("李四", "present"),
            ("王五", "absent"),
        ):
            conn.execute(
                """
                INSERT INTO session_attendance (
                    session_id, student_id, attendance_status, source_reason
                ) VALUES (?, ?, ?, ?)
                """,
                (
                    session_id,
                    students[name],
                    status,
                    "测试" if status != "present" else None,
                ),
            )
    return session_id


def analysis_report__patch_configured(monkeypatch: pytest.MonkeyPatch, configured: bool) -> None:
    import backend.reporting.analysis_report_exporter as exporter
    import backend.model_profiles.content_generation as content_generation
    from backend.llm.llm_client import LLMSettings

    settings = (
        LLMSettings(
            api_key="k",
            base_url="https://example.com/v1",
            ocr_model="m",
            grading_model="m",
            config_model="content-model",
        )
        if configured
        else None
    )
    monkeypatch.setattr(
        exporter, "resolve_content_generation_settings", lambda: settings
    )
    monkeypatch.setattr(
        exporter,
        "content_generation_public_info",
        lambda: (
            ("测试服务 @ example.com", "content-model") if configured else (None, None)
        ),
    )
    monkeypatch.setattr(
        content_generation, "resolve_content_generation_settings", lambda: settings
    )
    monkeypatch.setattr(
        content_generation,
        "content_generation_public_info",
        lambda: (
            ("测试服务 @ example.com", "content-model") if configured else (None, None)
        ),
    )


def analysis_report__add_personal_report_scans(db, session_id: int, root: Path) -> list[dict]:
    from PIL import Image

    with sqlite3.connect(db.db_path) as conn:
        conn.row_factory = sqlite3.Row
        papers = [
            dict(row)
            for row in conn.execute(
                "SELECT id, student_id FROM exam_papers WHERE session_id=? ORDER BY id",
                (session_id,),
            )
        ]
        for index, paper in enumerate(papers):
            path = root / f"synthetic-paper-{paper['id']}.png"
            Image.new(
                "RGB", (400, 300), (220, 30, 30) if index == 0 else (30, 30, 220)
            ).save(path)
            conn.execute(
                "UPDATE exam_papers SET front_image=? WHERE id=?",
                (str(path), paper["id"]),
            )
        template_id = conn.execute(
            "INSERT INTO session_templates (session_id, front_template_path, back_template_path) VALUES (?, ?, '')",
            (session_id, str(root / f"synthetic-paper-{papers[0]['id']}.png")),
        ).lastrowid
        for index, qid in enumerate(("Q1", "Q2")):
            conn.execute(
                """INSERT INTO answer_regions (
                    region_uuid, session_id, template_id, page, region_order,
                    x, y, w, h, mapped_question_id
                ) VALUES (?, ?, ?, 'front', ?, 10, ?, 300, 100, ?)""",
                (
                    f"report-{qid}",
                    session_id,
                    template_id,
                    index,
                    10 + index * 110,
                    qid,
                ),
            )
    return papers


def _seed_review_db(tmp_path: Path, *, result_count: int = 1):
    from backend.api.app import create_app
    from backend.api.dependencies import get_grading_db, get_job_manager
    from backend.jobs.manager import JobManager
    from backend.jobs.store import JobStore
    

    db_dir = tmp_path / "databases"
    db_dir.mkdir(parents=True, exist_ok=True)
    db = open_grading_repositories(db_dir / "grading.db")
    db.initialize()
    rubric_path = tmp_path / "rubric.json"
    rubric_path.write_text(
        json.dumps(
            {
                "questions": [
                    {
                        "question_id": "Q1",
                        "question_type": "choice",
                        "max_score": 10,
                    },
                    {
                        "question_id": "Q2",
                        "question_type": "proof",
                        "max_score": 5,
                    },
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    session_id = db.sessions.create_grading_session("Exam A", str(rubric_path), "answer.json")
    with sqlite3.connect(db.db_path) as conn:
        conn.row_factory = sqlite3.Row
        result_id = 0
        q1_detail_id = 0
        for index in range(result_count):
            student_id = int(
                conn.execute(
                    "INSERT INTO students (student_code, name, class_name) VALUES (?, ?, 'Class 1')",
                    (
                        f"S{index + 1:03d}",
                        "Alice" if index == 0 else f"Student {index + 1:03d}",
                    ),
                ).lastrowid
            )
            paper_id = int(
                conn.execute(
                    """
                    INSERT INTO exam_papers (
                        session_id, front_image, back_image, ocr_name, student_id,
                        match_status, processing_status
                    ) VALUES (?, ?, ?, ?, ?, 'matched', 'graded')
                    """,
                    (
                        session_id,
                        f"front-{index}.jpg",
                        f"back-{index}.jpg",
                        "Alice" if index == 0 else f"Student {index + 1:03d}",
                        student_id,
                    ),
                ).lastrowid
            )
            current_result_id = int(
                conn.execute(
                    """
                    INSERT INTO session_results (
                        session_id, student_id, paper_id, total_score, student_score,
                        needs_human_review, raw_json
                    ) VALUES (?, ?, ?, 15, 10, 1, ?)
                    """,
                    (
                        session_id,
                        student_id,
                        paper_id,
                        json.dumps(
                            {
                                "detail_metadata": {
                                    "Q1": {
                                        "question_id": "Q1",
                                        "evidence_steps": [
                                            "student step",
                                            str(tmp_path / "private" / "evidence.png"),
                                        ],
                                        "missing_steps": ["final conclusion"],
                                        "candidate_scores": [
                                            {
                                                "score": 8,
                                                "confidence": 0.55,
                                                "reason": "unclear handwriting",
                                                "image_path": str(
                                                    tmp_path
                                                    / "private"
                                                    / "candidate.png"
                                                ),
                                            }
                                        ],
                                        "source": "legacy-import",
                                        "image_path": str(
                                            tmp_path / "private" / "metadata.png"
                                        ),
                                        "configApiKey": "metadata-secret",
                                    }
                                }
                            },
                            ensure_ascii=False,
                        ),
                    ),
                ).lastrowid
            )
            current_detail_id = int(
                conn.execute(
                    """
                    INSERT INTO session_details (
                        result_id, question_id, score_awarded, deduction_reason, knowledge_ids,
                        error_category, error_summary, confidence_score
                    ) VALUES (?, 'Q1', 8, '需复核：字迹不清', '["K1"]', '需复核', 'unclear', 55)
                    """,
                    (current_result_id,),
                ).lastrowid
            )
            conn.execute(
                """
                INSERT INTO session_details (
                    result_id, question_id, score_awarded, deduction_reason, knowledge_ids,
                    error_category, error_summary, confidence_score
                ) VALUES (?, 'Q2', 2, '计算错误', '["K2"]', '计算错误', 'wrong', 92)
                """,
                (current_result_id,),
            )
            if index == 0:
                result_id = current_result_id
                q1_detail_id = current_detail_id
        conn.commit()

    app = create_app()
    manager = JobManager(JobStore(tmp_path / "jobs.db"), max_workers=1)
    app.dependency_overrides[get_grading_db] = lambda: db
    app.dependency_overrides[get_job_manager] = lambda: manager
    return TestClient(app), db, session_id, result_id, q1_detail_id




def _pipeline_job_recorder(client):
    """在 review_api 的 manager 上注册 class_analysis_generate 记录桩。"""
    from backend.api.dependencies import get_job_manager

    manager = client.app.dependency_overrides[get_job_manager]()
    submitted: list[dict] = []
    manager.register(
        "class_analysis_generate",
        lambda context: submitted.append(dict(context.payload))
        or {"kind": "pipeline", "status": "ready"},
    )
    return manager, submitted


def _sync_pipeline_trigger(monkeypatch: pytest.MonkeyPatch) -> list[dict]:
    """把复核确认后的后台触发线程改成同步执行，便于断言；返回启动记录。"""
    from backend.api.routers import review as review_router

    launched: list[dict] = []

    def sync_launch(**kwargs):
        launched.append(dict(kwargs))
        review_router._report_pipeline_trigger_runner(**kwargs)

    monkeypatch.setattr(
        review_router, "_launch_report_pipeline_trigger", sync_launch
    )
    return launched


def test_confirm_last_pending_item_triggers_report_pipeline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """清掉最后一个待复核条目 → 自动提交「AI 整理」管线（mode=auto）。"""
    from tests.test_api_review_routes import analysis_report__patch_configured as _patch_configured
    from backend.api.dependencies import get_reports_dir

    from datetime import datetime, timedelta

    from backend.api.dependencies import get_scan_grading_workspace
    from backend.files.session_originals import (
        originals_state,
        release_stale_reviewed_session_scans,
    )
    from backend.jobs.manager import JobManager
    from backend.jobs.store import JobStore

    client, db, session_id, result_id, detail_id = _seed_review_db(tmp_path)
    manager, submitted = _pipeline_job_recorder(client)
    reports_dir = tmp_path / "reports"
    reports_dir.mkdir(exist_ok=True)
    client.app.dependency_overrides[get_reports_dir] = lambda: reports_dir
    _patch_configured(monkeypatch, True)
    launched = _sync_pipeline_trigger(monkeypatch)

    # 自动释放扫描文件与手动操作共用同一份放行条件；复核未完成时不释放。
    data_root = tmp_path / "data"
    files_dir = (
        data_root / "exams" / f"session_{session_id}"
        / "scan_batches" / "batch_1" / "files"
    )
    pages_dir = files_dir / "_pdf_pages" / "scan"
    pages_dir.mkdir(parents=True)
    scan_pdf = files_dir / "scan.pdf"
    scan_pdf.write_bytes(b"%PDF-1.4 fake scan")
    page_image = pages_dir / "page_001.jpg"
    page_image.write_bytes(b"page")
    (pages_dir / "source_manifest.json").write_text(
        '{"page_count": 1}', encoding="utf-8"
    )
    workspace = get_scan_grading_workspace(
        db=db,
        manager=JobManager(JobStore(tmp_path / "jobs-housekeeping.db"), max_workers=1),
        exams_dir=data_root / "exams",
        templates_dir=data_root / "templates",
        data_root=data_root,
        question_bank_db_path=tmp_path / "qb.db",
    )
    review_service = ReviewApplicationService(db, ManualReviewService(db))
    now = datetime(2026, 10, 17)
    activity_columns = (
        ("exam_papers", "session_id", "created_at"),
        ("session_results", "session_id", "graded_at"),
        ("teacher_score_locks", "session_id", "updated_at"),
        ("annotated_results", "session_id", "updated_at"),
        ("grading_runs", "session_id", "updated_at"),
        ("grading_runs", "session_id", "finished_at"),
        ("answer_regions", "session_id", "updated_at"),
        ("session_templates", "session_id", "updated_at"),
        ("grading_sessions", "id", "updated_at"),
    )

    def set_last_activity(stamp: str) -> None:
        with sqlite3.connect(db.db_path) as conn:
            for table, key_column, column in activity_columns:
                conn.execute(
                    f"UPDATE {table} SET {column}=? WHERE {key_column}=?",
                    (stamp, session_id),
                )

    stale_stamp = (now - timedelta(days=8)).isoformat(sep=" ", timespec="seconds")
    fresh_stamp = (now - timedelta(days=6)).isoformat(sep=" ", timespec="seconds")
    set_last_activity(stale_stamp)
    assert release_stale_reviewed_session_scans(
        db, data_root, workspace, review_service, now=now
    ) == []
    assert scan_pdf.exists()

    with sqlite3.connect(db.db_path) as conn:
        conn.execute(
            "UPDATE session_results SET raw_json=?",
            (json.dumps({"grading_completeness": {"status": "complete"}}),),
        )
    response = client.post(
        f"/api/sessions/{session_id}/review/questions/Q1/confirm",
        json={
            "items": [
                {
                    "result_id": result_id,
                    "detail_id": detail_id,
                    "score_awarded": 8,
                }
            ]
        },
    )
    assert response.status_code == 200
    assert len(launched) == 1
    jobs, total = manager.list(
        session_id=session_id, job_types=("class_analysis_generate",), limit=5
    )
    assert total == 1
    manager.wait(jobs[0].id, timeout=5)
    assert submitted and submitted[0]["kind"] == "pipeline"
    assert submitted[0]["mode"] == "auto"

    # 复核完成后末次活动未满 7 天仍不释放；满 7 天按手动路径释放。
    set_last_activity(fresh_stamp)
    assert release_stale_reviewed_session_scans(
        db, data_root, workspace, review_service, now=now
    ) == []
    assert scan_pdf.exists()
    set_last_activity(stale_stamp)
    released = release_stale_reviewed_session_scans(
        db, data_root, workspace, review_service, now=now
    )
    assert [item["session_id"] for item in released] == [session_id]
    assert released[0]["freed_bytes"] > 0
    assert not scan_pdf.exists()
    assert page_image.exists()
    assert originals_state(data_root, session_id) == "scans_released"

    # 复核完成后的彩色压缩：准备、确认、别名读图、中断续做与整场恢复。
    import hashlib
    import io
    import os
    import zipfile
    from PIL import ImageFilter
    from backend.api.dependencies import (
        get_backups_dir, get_data_root, get_media_service,
        get_ops_self_check_service, get_review_application_service,
        get_scan_grading_workspace,
    )
    from backend.files import page_archive
    from backend.files.page_archive import (
        apply_reviewed_page_archive, resolve_archived_page_path,
        restore_archived_pages,
    )
    from backend.media.service import ReviewMediaService
    from backend.scan_grading.workspace import ScanGradingWorkspaceError

    paper_dir = data_root / "exams" / f"session_{session_id}" / "papers"
    card_dir = data_root / "exams" / f"session_{session_id}" / "score_import" / "cards" / "u1"
    paper_dir.mkdir(parents=True)
    card_dir.mkdir(parents=True)
    sizes = {}
    for name in ("front.png", "back.png"):
        path = paper_dir / name
        Image.frombytes("RGB", (400, 300), os.urandom(400 * 300 * 3)).filter(
            ImageFilter.GaussianBlur(1.5)).save(path)
        sizes[path] = path.stat().st_mtime_ns
    card_path = card_dir / "page-1.png"
    Image.frombytes("RGB", (320, 240), os.urandom(320 * 240 * 3)).filter(
        ImageFilter.GaussianBlur(1.5)).save(card_path)
    card_rel = card_path.relative_to(data_root).as_posix()
    with sqlite3.connect(db.db_path) as conn:
        paper_id, student_id = conn.execute(
            "SELECT id, student_id FROM exam_papers WHERE session_id=?",
            (session_id,)).fetchone()
        conn.execute(
            "UPDATE exam_papers SET front_image=?, back_image=? WHERE id=?",
            (str(paper_dir / "front.png"), str(paper_dir / "back.png"), paper_id))
        conn.execute(
            "INSERT INTO import_answer_pages "
            "(session_id, upload_id, filename, page_number, image_path, width, height, student_id) "
            "VALUES (?, 'u1', 'scan.png', 1, ?, 320, 240, ?)",
            (session_id, card_rel, student_id))
        template_id = conn.execute(
            "INSERT INTO session_templates (session_id, front_template_path, back_template_path) "
            "VALUES (?, ?, '')", (session_id, str(paper_dir / "front.png"))).lastrowid
        conn.execute(
            "INSERT INTO answer_regions (region_uuid, session_id, template_id, page, region_order,"
            " x, y, w, h, mapped_question_id) VALUES ('r1', ?, ?, 'front', 1, 10, 10, 100, 60, 'Q1')",
            (session_id, template_id))
        conn.execute(
            "INSERT INTO answer_regions (region_uuid, session_id, template_id, page, region_order,"
            " x, y, w, h, mapped_question_id) VALUES ('r2', ?, ?, 'front', 2, 125, 65, 90, 60, 'Q1')",
            (session_id, template_id))
    backups_dir = data_root / "backups"
    backups_dir.mkdir(parents=True, exist_ok=True)
    members = {
        f"user_data/{(paper_dir / name).relative_to(data_root).as_posix()}": (paper_dir / name).read_bytes()
        for name in ("front.png", "back.png")
    }
    members[f"user_data/{card_rel}"] = card_path.read_bytes()
    backup = backups_dir / "backup_20261029_000000_manual.zip"
    with zipfile.ZipFile(backup, "w") as archive:
        for name, blob in members.items():
            archive.writestr(name, blob)
    media_service = ReviewMediaService(
        db, data_root=data_root, exams_dir=data_root / "exams",
        templates_dir=data_root / "templates",
        crop_cache_dir=data_root / "cache" / "review_crops")

    class _Backups:
        paths = type("P", (), {"backups_dir": backups_dir})()

        def list_backups(self, limit):
            return {"items": [{"kind": "zip", "filename": backup.name,
                               "created_at": "2026-10-29T00:00:00",
                               "reason": "manual", "size_bytes": backup.stat().st_size}]}

    client.app.dependency_overrides[get_data_root] = lambda: data_root
    client.app.dependency_overrides[get_backups_dir] = lambda: backups_dir
    client.app.dependency_overrides[get_scan_grading_workspace] = lambda: workspace
    client.app.dependency_overrides[get_review_application_service] = lambda: review_service
    client.app.dependency_overrides[get_media_service] = lambda: media_service
    client.app.dependency_overrides[get_ops_self_check_service] = lambda: _Backups()

    crop_url = f"/api/sessions/{session_id}/results/{result_id}/details/{detail_id}/crop?outline=0"
    before_archive = client.get(crop_url)
    assert before_archive.status_code == 200 and before_archive.headers["content-type"] == "image/jpeg"
    media_service.clear_detail_crop_cache()

    snapshot = client.get(f"/api/sessions/{session_id}/originals").json()
    assert snapshot["page_archive"]["state"] == "none"
    assert snapshot["page_archive"]["can_archive"] is True

    # 事先存在的同字节 JPEG 也不能被归档操作认领，更不能被恢复删除。
    foreign_jpg = paper_dir / "front.archive.jpg"
    with Image.open(paper_dir / "front.png") as _src:
        _src.save(foreign_jpg, "JPEG", quality=88, subsampling=0, optimize=True)
    foreign_bytes = foreign_jpg.read_bytes()

    prepared = client.post(
        f"/api/sessions/{session_id}/originals/archive/prepare",
        json={"backup_filename": backup.name})
    assert prepared.status_code == 200, prepared.text
    body = prepared.json()
    assert body["state"] == "prepared" and body["page_count"] == 3, body
    assert body["saved_bytes"] > 0
    revision = body["revision"]

    # 预览逐页可读原图与候选；候选保持尺寸与 RGB。
    first = client.get(body["files"][0]["preview_url"])
    assert first.status_code == 200 and first.headers["content-type"] == "image/jpeg"
    original = client.get(body["files"][0]["original_url"])
    assert original.status_code == 200 and original.headers["content-type"] == "image/png"
    with Image.open(io.BytesIO(first.content)) as candidate:
        candidate.load()
        assert candidate.size == (400, 300) and candidate.mode == "RGB"

    # 备份缺失或过时的修订都在改图前阻止。
    assert client.post(f"/api/sessions/{session_id}/originals/archive/apply",
        json={"expected_revision": "stale", "confirmation_phrase": "确认压缩"}).status_code == 409
    hidden = backup.with_suffix(".missing")
    backup.rename(hidden)
    assert client.post(f"/api/sessions/{session_id}/originals/archive/apply",
        json={"expected_revision": revision, "confirmation_phrase": "确认压缩"}).status_code == 409
    hidden.rename(backup)

    # 预览后改分不使候选失效：分数 8→7，教师最终分锁照旧。
    rescored = client.post(
        f"/api/sessions/{session_id}/review/questions/Q1/confirm",
        json={"items": [{"result_id": result_id, "detail_id": detail_id, "score_awarded": 7}]})
    assert rescored.status_code == 200

    applied = client.post(
        f"/api/sessions/{session_id}/originals/archive/apply",
        json={"expected_revision": page_archive.page_archive_revision(db, session_id, data_root=data_root),
              "confirmation_phrase": "确认压缩"})
    assert applied.status_code == 200, applied.text
    assert applied.json()["state"] == "archived"
    assert applied.json()["processed_pages"] == 3
    assert not (paper_dir / "front.png").exists()
    assert not card_path.exists()
    # 本操作没有覆盖外来文件：已有 front.archive.jpg 原样保留，新图分配别的名字。
    assert foreign_jpg.read_bytes() == foreign_bytes
    archive_jpgs = sorted(paper_dir.glob("front.archive-*.jpg"))
    assert archive_jpgs and resolve_archived_page_path(
        data_root, str(paper_dir / "front.png")).name == archive_jpgs[0].name

    # 业务路径仍按逻辑引用读图：别名解析到压缩页，且保持尺寸与 RGB。
    alias = resolve_archived_page_path(data_root, str(paper_dir / "front.png"))
    assert alias.name == "front.archive-2.jpg" and alias.is_file()
    with Image.open(alias) as image:
        assert image.size == (400, 300) and image.mode == "RGB"
    card_alias = resolve_archived_page_path(data_root, card_rel)
    assert card_alias.name == "page-1.archive.jpg" and card_alias.is_file()

    # 归档页的题区裁剪按当前请求生成，不新增持久裁剪缓存。
    media_service.render_detail_crop(session_id, result_id, detail_id)
    assert not any((data_root / "cache" / "review_crops").glob("*.jpg"))

    # AI 入口对已归档场明确阻止，不触发任何模型请求。
    with pytest.raises(ScanGradingWorkspaceError, match="恢复原图"):
        workspace._require_original_pages(session_id)

    # 重复提交是幂等完成；模拟首次切换中断后可续做且读图不中断。
    again = apply_reviewed_page_archive(
        db, data_root, session_id, workspace, review_service,
        expected_revision=page_archive.page_archive_revision(db, session_id, data_root=data_root))
    assert again["state"] == "archived" and again["processed_pages"] == 0
    receipt_path = data_root / "exams" / f"session_{session_id}" / "page_archive_receipt.json"
    receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    restored_item = next(item for item in receipt["files"]
                         if item["path"].endswith("back.png"))
    (paper_dir / "back.png").write_bytes(
        members[f"user_data/exams/session_{session_id}/papers/back.png"])
    os.utime(paper_dir / "back.png", ns=(
        restored_item["original_mtime_ns"], restored_item["original_mtime_ns"]))
    receipt["state"] = "applying"
    restored_item["released"] = False
    receipt_path.write_text(json.dumps(receipt, ensure_ascii=False), encoding="utf-8")
    resumed = apply_reviewed_page_archive(
        db, data_root, session_id, workspace, review_service,
        expected_revision=page_archive.page_archive_revision(db, session_id, data_root=data_root))
    assert resumed["state"] == "archived"
    assert not (paper_dir / "back.png").exists()
    assert (paper_dir / "back.archive.jpg").is_file()

    restored = client.post(
        f"/api/sessions/{session_id}/originals/archive/restore",
        json={"expected_revision": page_archive.page_archive_revision(db, session_id, data_root=data_root),
              "confirmation_phrase": "确认恢复原图"})
    assert restored.status_code == 200, restored.text
    assert restored.json()["restored_pages"] == 3
    for name in ("front.png", "back.png"):
        restored_file = paper_dir / name
        assert restored_file.is_file()
        assert restored_file.stat().st_mtime_ns == sizes[restored_file]
    assert card_path.is_file()
    # 本操作创建的 JPEG 已被清除，外来同名字节仍原样保留。
    assert foreign_jpg.read_bytes() == foreign_bytes
    assert not any((paper_dir / name).exists() for name in (
        "front.archive-2.jpg", "back.archive.jpg", "back.archive-2.jpg"))
    assert restore_archived_pages(data_root, session_id) == 0
    after_restore = client.get(crop_url)
    assert after_restore.status_code == 200
    assert after_restore.content == before_archive.content
    # 恢复只还原页面文件，改分后的成绩、最终分锁与页记录不变。
    with sqlite3.connect(db.db_path) as conn:
        assert conn.execute("SELECT front_image FROM exam_papers WHERE id=?",
                            (paper_id,)).fetchone()[0] == str(paper_dir / "front.png")
        assert conn.execute("SELECT revision FROM import_answer_pages WHERE session_id=?",
                            (session_id,)).fetchone()[0] == 1
        assert conn.execute("SELECT score_awarded FROM session_details WHERE id=?",
                            (detail_id,)).fetchone()[0] == 7


def test_confirm_with_remaining_pending_item_does_not_trigger_pipeline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """同一题还有别的待复核条目：确认单条后该题仍待复核，不启动触发。"""
    from tests.test_api_review_routes import analysis_report__patch_configured as _patch_configured
    from backend.api.dependencies import get_reports_dir

    client, db, session_id, result_id, detail_id = _seed_review_db(
        tmp_path, result_count=2
    )
    rubric_path = tmp_path / "rubric.json"
    rubric = json.loads(rubric_path.read_text(encoding="utf-8"))
    q1 = rubric["questions"][0]
    del q1["max_score"]
    q1["parts"] = [{"part_id": "Q1", "part_score": 3}]
    rubric_path.write_text(json.dumps(rubric), encoding="utf-8")
    _manager, submitted = _pipeline_job_recorder(client)
    reports_dir = tmp_path / "reports"
    reports_dir.mkdir(exist_ok=True)
    client.app.dependency_overrides[get_reports_dir] = lambda: reports_dir
    _patch_configured(monkeypatch, True)
    launched = _sync_pipeline_trigger(monkeypatch)
    with sqlite3.connect(db.db_path) as conn:
        conn.execute(
            "UPDATE session_results SET raw_json=?",
            (json.dumps({"grading_completeness": {"status": "complete"}}),),
        )
    # Warm the public reads before confirmation. No view may retain the old
    # effective score or remove the other student's pending item afterwards.
    base = f"/api/sessions/{session_id}"
    queue = client.get(f"{base}/review/questions/Q1/items").json()
    assert queue["total"] == 2
    review = ReviewApplicationService(db)
    session = db.sessions.get_grading_session(session_id)
    assert review.ai_review_summary(session_id, session) == {"question_count": 1, "item_count": 2}
    assert client.get(f"{base}/results-center").json()["summary"]["needs_review_item_count"] == 2
    overview = client.get(f"{base}/results-center?include_items=false").json()
    assert overview["summary"]["needs_review_item_count"] == 2
    assert all(not student["items"] for student in overview["students"])
    analysis = client.get(f"{base}/analysis/questions/Q1/students").json()["items"]
    original = next(row for row in analysis if row["detail_id"] == detail_id)
    assert original["score_awarded"] == 8 and original["max_score"] == 3 and original["needs_review"]
    # Reject the entire batch if a later detail belongs to another result,
    # is outside SQLite's integer range, or occurs twice.
    first = {"result_id": result_id, "detail_id": detail_id, "score_awarded": 3}
    other_id = next(item["detail_id"] for item in queue["items"] if item["result_id"] != result_id)
    for invalid_id, expected in ((other_id, 404), (2**64, 404), (detail_id, 422)):
        rejected = client.post(
            f"{base}/review/questions/Q1/confirm",
            json={"items": [first, {**first, "detail_id": invalid_id}]},
        )
        assert rejected.status_code == expected
        assert dual_track_ai_scores__detail_by_question(db, result_id)["Q1"]["score_awarded"] == 8
    response = client.post(
        f"/api/sessions/{session_id}/review/questions/Q1/confirm",
        json={"items": [first]},
    )
    assert response.status_code == 200
    assert dual_track_ai_scores__detail_by_question(db, result_id)["Q1"]["score_awarded"] == 3
    pending = client.get(f"{base}/review/questions/Q1/items").json()["items"]
    assert len(pending) == 1 and pending[0]["detail_id"] != detail_id
    snapshot = client.get(f"{base}/results-center").json()
    assert snapshot["summary"]["needs_review_item_count"] == 1
    assert review.ai_review_summary(session_id, session) == {"question_count": 1, "item_count": 1}
    overview = client.get(f"{base}/results-center?include_items=false").json()
    assert overview == {**snapshot, "students": [{**student, "items": []} for student in snapshot["students"]]}
    assert next(item for student in snapshot["students"] for item in student["items"]
                if item["detail_id"] == detail_id)["score_awarded"] == 3
    analysis = client.get(f"{base}/analysis/questions/Q1/students").json()["items"]
    updated = next(row for row in analysis if row["detail_id"] == detail_id)
    assert updated["score_awarded"] == 3 and updated["needs_review"] is False
    assert launched == []
    assert submitted == []

    # A legacy file without complete version triggers uses commit monitoring.
    # Reopening its monitor must never make the old public final score current.
    from integration import data_generation
    monkeypatch.setattr(data_generation, "live_results_token", lambda _path: None)
    monkeypatch.setattr(data_generation, "_MONITOR_LIMIT", 1)
    other = tmp_path / "unopened.db"
    data_generation.commit_generation(other)
    assert client.get(f"{base}/results-center").json() == snapshot
    data_generation.commit_generation(other)
    with sqlite3.connect(db.db_path) as conn:
        conn.execute("UPDATE session_details SET score_awarded=2 WHERE id=?", (detail_id,))
    refreshed = client.get(f"{base}/results-center").json()
    assert next(item for student in refreshed["students"] for item in student["items"]
                if item["detail_id"] == detail_id)["score_awarded"] == 2


def test_confirm_already_final_item_does_not_trigger_pipeline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """已是最终分的条目再次确认：不触发自动整理，避免复核改分外的花费。"""
    from tests.test_api_review_routes import analysis_report__patch_configured as _patch_configured
    from backend.api.dependencies import get_reports_dir

    client, db, session_id, result_id, _detail_id = _seed_review_db(tmp_path)
    rubric_path = tmp_path / "rubric.json"
    rubric = json.loads(rubric_path.read_text(encoding="utf-8"))
    members = ["Q10(P1)", "Q10(P2)"]
    rubric["questions"].append({"question_id": "Q10", "max_score": 10,
                                "parts": [{"part_id": qid, "part_score": 5} for qid in members]})
    rubric["combined_scoring_groups"] = [{"group_id": "G", "label": "第10题合计", "max_score": 10,
                                          "question_ids": ["Q10(1)", "Q10(P1)", "Q10(2)"]}]
    rubric_path.write_text(json.dumps(rubric), encoding="utf-8")
    _manager, submitted = _pipeline_job_recorder(client)
    reports_dir = tmp_path / "reports"
    reports_dir.mkdir(exist_ok=True)
    client.app.dependency_overrides[get_reports_dir] = lambda: reports_dir
    _patch_configured(monkeypatch, True)
    launched = _sync_pipeline_trigger(monkeypatch)
    with sqlite3.connect(db.db_path) as conn:
        conn.execute(
            "UPDATE session_results SET raw_json=?",
            (json.dumps({"grading_completeness": {"status": "complete"},
                         "combined_scores": {"G": {"score": 7, "max_score": 10, "question_ids": members}}}),),
        )
        q2_detail_id = conn.execute(
            "SELECT id FROM session_details WHERE result_id=? AND question_id='Q2'",
            (result_id,),
        ).fetchone()[0]
    review_url = f"/api/sessions/{session_id}/review/questions"
    groups = client.get(review_url, params={"scope": "teacher_final"}).json()["items"]
    assert [(group["question_id"], group["total_count"]) for group in groups] == [("第10题合计", 1)]
    center = client.get(f"/api/sessions/{session_id}/results-center").json()
    # 全班只有合并分、无人持有小问分时，卷面满分也必须包含这一组。
    assert center["summary"]["max_score"] == center["students"][0]["max_score"]
    assert sum(item["max_score"] for item in center["students"][0]["items"] if item.get("combined_group")) == 10
    service = ReviewApplicationService(db)
    session = db.sessions.get_grading_session(session_id)
    assert service.ai_review_summary(session_id, session) == {"question_count": 1, "item_count": 1}
    for member in members:
        response = client.get(f"{review_url}/{member}/items", params={"scope": "all"})
        assert response.status_code == 200
        (group,) = response.json()["items"]
        assert group["detail_id"] is None
        assert group["media"]["crop_url"] is None
        assert (group["score_awarded"], group["max_score"]) == (7, 10)
        assert group["metadata"]["combined_group_members"] == members
    response = client.post(
        f"{review_url}/Q2/confirm",
        json={
            "items": [
                {
                    "result_id": result_id,
                    "detail_id": q2_detail_id,
                    "score_awarded": 2,
                }
            ]
        },
    )
    assert response.status_code == 200
    assert launched == []
    assert submitted == []


def dual_track_ai_scores__detail_by_question(db: DBManager, result_id: int) -> dict[str, dict[str, object]]:
    return {str(row["question_id"]): row for row in db.results.get_result_details(result_id)}


def test_hybrid_run_grades_locked_questions_and_teacher_score_wins(
    tmp_path: Path,
) -> None:
    from backend.answer_regions.answer_region_commit_service import AnswerRegionCommitService
    from backend.answer_regions.answer_region_draft_service import AnswerRegionDraftService
    from backend.scan_grading.grading_service import GradingService
    from backend.scan_grading.ai_batch_grading_service import AIBatchRunResult, PaperEntry
    from backend.llm.llm_client import LLMClient
    from backend.scan_grading.scanner import ExamPaperGroup

    exams_dir = tmp_path / "exams"
    exams_dir.mkdir()
    front_image = exams_dir / "front.jpg"
    front_image.touch()
    back_image = exams_dir / "back.jpg"
    back_image.touch()
    from path_manager import get_path_manager

    controlled_root = (
        get_path_manager().data_root / "config" / "uploaded" / "dual-track"
    )
    controlled_root.mkdir(parents=True, exist_ok=True)
    rubric_path = controlled_root / "rubric.json"
    rubric_path.write_text(
        json.dumps(
            {
                "questions": [
                    {"question_id": "Q1", "max_score": 5, "parts": []},
                    {"question_id": "Q2", "max_score": 5, "parts": []},
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    answer_key_path = controlled_root / "answer_key.json"
    answer_key_path.write_text("{}", encoding="utf-8")

    db = open_grading_repositories(tmp_path / "hybrid-locks.db")
    db.initialize()
    session_id = db.sessions.create_grading_session(
        "混合双轨", str(rubric_path), str(answer_key_path)
    )

    from PIL import Image

    templates_root = (
        get_path_manager().data_root / "templates" / f"session_{session_id}"
    )
    templates_root.mkdir(parents=True, exist_ok=True)
    front_template = templates_root / "front.png"
    back_template = templates_root / "back.png"
    image_sizes = {"front": (2831, 1960), "back": (2800, 1900)}
    Image.new("RGB", image_sizes["front"], "white").save(front_template)
    Image.new("RGB", image_sizes["back"], "white").save(back_template)
    template_id = db.templates.upsert_session_template(
        session_id, str(front_template), str(back_template)
    )
    regions = [
        {
            "region_uuid": f"ru-{index}",
            "page": "front",
            "region_order": index,
            "x": 10,
            "y": 20 + 60 * (index - 1),
            "w": 100,
            "h": 50,
            "detected_question_id": question_id,
            "mapped_question_id": question_id,
            "confidence": 0.9,
            "is_confirmed": True,
            "mapping_status": "manual",
        }
        for index, question_id in enumerate(("Q1", "Q2"), start=1)
    ]
    draft_service = AnswerRegionDraftService(templates_root)
    confirmation = AnswerRegionCommitService(db, templates_root, draft_service).commit(
        session_id=session_id,
        template_id=template_id,
        regions=regions,
        image_sizes=image_sizes,
        template_matches=True,
    )
    assert confirmation.committed and not confirmation.snapshot_pending, confirmation

    with sqlite3.connect(db.db_path) as conn:
        student_id = int(
            conn.execute(
                "INSERT INTO students (student_code, name) VALUES ('001', 'Alice')"
            ).lastrowid
        )
        paper_id = int(
            conn.execute(
                """
                INSERT INTO exam_papers (
                    session_id, front_image, back_image, ocr_name, student_id,
                    match_status, processing_status
                ) VALUES (?, ?, ?, 'Alice', ?, 'matched', 'failed')
                """,
                (session_id, str(front_image), str(back_image), student_id),
            ).lastrowid
        )
        conn.commit()

    db.reviews.confirm_teacher_score_locks(
        session_id,
        "batch-1",
        [
            {
                "student_id": student_id,
                "question_id": "Q1",
                "score_awarded": 5.0,
                "max_score": 5.0,
                "deduction_reason": "教师认定满分",
                "source_target_type": "exam_paper",
                "source_target_id": paper_id,
                "expected_revision": 0,
            }
        ],
    )

    group = ExamPaperGroup(
        front_image=front_image,
        back_image=back_image,
        student_name="Alice",
        student_id=student_id,
    )
    entry = PaperEntry(
        paper_key="Alice",
        student_id=student_id,
        student_name="Alice",
        group=group,
    )
    ai_result = GradingResult(
        student_name="Alice",
        total_score=10.0,
        student_score=7.0,
        needs_human_review=False,
        grading_details=[
            QuestionGradingDetail(
                question_id="Q1",
                score_awarded=4.0,
                deduction_reason="AI 扣分",
                knowledge_id="K1",
                knowledge_ids=["K1"],
                confidence_score=95.0,
            ),
            QuestionGradingDetail(
                question_id="Q2",
                score_awarded=3.0,
                deduction_reason="计算错误",
                knowledge_id="K2",
                knowledge_ids=["K2"],
                confidence_score=92.0,
            ),
        ],
        raw_json={"Q1": {"score": 4.0}, "Q2": {"score": 3.0}},
    )
    batch_result = AIBatchRunResult(
        paper_entries=[entry],
        results_by_paper_key={"Alice": ai_result},
        fallback_items=[],
        usage_records=[],
        usage_summary={},
    )

    service = GradingService(db, MagicMock(spec=LLMClient))
    with patch(
        "backend.scan_grading.grading_service.run_ai_batch_grading", return_value=batch_result
    ) as run:
        events = list(
            service.run_session_grading(
                session_id,
                exams_dir,
                rubric_path,
                answer_key_path,
                grading_mode="ai",
                scan_batch_id="batch-1",
                failed_only=True,
            )
        )

    # Locked questions are no longer excluded from the AI run.
    assert run.call_args.kwargs["skipped_questions_by_student"] == {}
    assert any(event.get("event") == "graded" for event in events)

    saved = db.results.get_session_results(session_id)[0]
    assert saved["student_score"] == 8.0
    assert saved["ai_student_score"] == 7.0
    details = dual_track_ai_scores__detail_by_question(db, int(saved["result_id"]))
    assert details["Q1"]["score_awarded"] == 5.0
    assert details["Q1"]["ai_score_awarded"] == 4.0
    assert details["Q2"]["score_awarded"] == 3.0
    assert details["Q2"]["ai_score_awarded"] == 3.0

    review = ReviewApplicationService(db)
    session = db.sessions.get_grading_session(session_id)
    context = {"scan_batch_id": "batch-1", "papers": [{"student_id": student_id}]}
    with sqlite3.connect(db.db_path) as conn:
        conn.execute("UPDATE session_results SET raw_json=json_set(raw_json, "
                     "'$.detail_metadata.Q1.need_review', json('true'), "
                     "'$.detail_metadata.Q2.need_review', json('true')) WHERE id=?", (saved["result_id"],))
    (pending,) = review.list_items(session_id, session, scope="ai_review", manual_context=context, include_evidence=False)
    assert pending.question_id == "Q2"
    assert review.ai_review_summary(session_id, session, manual_context=context) == {"question_count": 1, "item_count": 1}

    # A second stored alias conflicts with the current Q2 even if it is high-confidence.
    with sqlite3.connect(db.db_path) as conn:
        conn.execute("INSERT INTO session_details (result_id, question_id, score_awarded, knowledge_ids, confidence_score) "
                     "VALUES (?, 'Q2(1)', 3, ?, 1)", (saved["result_id"], json.dumps(["K2"])))
    assert review.list_items(session_id, session, scope="ai_review", manual_context=context, include_evidence=False) == []
    assert review.ai_review_summary(session_id, session, manual_context=context) == {"question_count": 0, "item_count": 0}


def test_locked_question_without_detail_row_is_inserted(tmp_path: Path) -> None:
    db = open_grading_repositories(tmp_path / "lock-missing.db")
    db.initialize()
    session_id = db.sessions.create_grading_session(
        "锁题补行", "rubric.json", "answer_key.json"
    )
    with sqlite3.connect(db.db_path) as conn:
        student_id = int(
            conn.execute(
                "INSERT INTO students (student_code, name) VALUES ('003', 'Cara')"
            ).lastrowid
        )
        paper_id = int(
            conn.execute(
                """
                INSERT INTO exam_papers (
                    session_id, front_image, back_image, ocr_name, student_id,
                    match_status, processing_status
                ) VALUES (?, 'f.jpg', 'b.jpg', 'Cara', ?, 'matched', 'graded')
                """,
                (session_id, student_id),
            ).lastrowid
        )
        conn.commit()

    result_id = db.results.save_session_result(
        session_id,
        student_id,
        paper_id,
        GradingResult(
            student_name="Cara",
            total_score=5.0,
            student_score=3.0,
            needs_human_review=False,
            grading_details=[
                QuestionGradingDetail(question_id="Q1", score_awarded=3.0, deduction_reason="")
            ],
            raw_json={"Q1": {"score": 3.0}},
        ),
        scan_batch_id="batch-lock",
    )
    db.reviews.confirm_teacher_score_locks(
        session_id,
        "batch-lock",
        [
            {
                "student_id": student_id,
                "question_id": "Q9",
                "score_awarded": 4.0,
                "max_score": 5.0,
                "deduction_reason": "教师认定",
                "source_target_type": "exam_paper",
                "source_target_id": paper_id,
                "expected_revision": 0,
            }
        ],
    )
    # 模拟不完整 AI 结果留下的缺口：锁题没有对应明细行。
    with sqlite3.connect(db.db_path) as conn:
        conn.execute(
            "DELETE FROM session_details WHERE result_id = ? AND question_id = 'Q9'",
            (result_id,),
        )
        conn.commit()

    db.results.replace_result_details_atomic(
        result_id,
        ["Q1"],
        [QuestionGradingDetail(question_id="Q1", score_awarded=2.0, deduction_reason="")],
        student_score=6.0,
        needs_human_review=False,
        raw_json={"Q1": {"score": 2.0}},
        scan_batch_id="batch-lock",
    )

    details = dual_track_ai_scores__detail_by_question(db, result_id)
    assert details["Q9"]["score_awarded"] == 4.0
    assert details["Q9"]["error_summary"] == "teacher_score_locked"
    assert details["Q9"]["error_category"] == "教师已确认"
    assert details["Q1"]["score_awarded"] == 2.0


def manual_review_atomic__seed_two_review_results(tmp_path: Path) -> tuple[DBManager, int, dict[str, int]]:
    db = open_grading_repositories(tmp_path / "manual-review-atomic.db")
    db.initialize()
    session_id = db.sessions.create_grading_session(
        "Atomic review", "rubric.json", "answer.json"
    )
    foreign_session_id = db.sessions.create_grading_session(
        "Foreign atomic review",
        "rubric.json",
        "answer.json",
    )
    ids: dict[str, int] = {"foreign_session_id": foreign_session_id}

    with sqlite3.connect(db.db_path) as conn:
        for label, target_score, other_score in (
            ("first", 4.0, 2.0),
            ("second", 3.0, 1.0),
        ):
            student_id = int(
                conn.execute(
                    "INSERT INTO students (student_code, name) VALUES (?, ?)",
                    (f"S-{label}", f"Student {label}"),
                ).lastrowid
            )
            paper_id = int(
                conn.execute(
                    """
                    INSERT INTO exam_papers (
                        session_id, front_image, back_image, ocr_name, student_id,
                        match_status, processing_status
                    ) VALUES (?, ?, ?, ?, ?, 'matched', 'graded')
                    """,
                    (
                        session_id,
                        f"{label}-front.jpg",
                        f"{label}-back.jpg",
                        f"Student {label}",
                        student_id,
                    ),
                ).lastrowid
            )
            result_id = int(
                conn.execute(
                    """
                    INSERT INTO session_results (
                        session_id, student_id, paper_id, total_score, student_score,
                        needs_human_review, raw_json
                    ) VALUES (?, ?, ?, 15, ?, 1, '{}')
                    """,
                    (session_id, student_id, paper_id, target_score + other_score),
                ).lastrowid
            )
            target_detail_id = int(
                conn.execute(
                    """
                    INSERT INTO session_details (
                        result_id, question_id, score_awarded, deduction_reason,
                        knowledge_ids, error_category, error_summary
                    ) VALUES (?, 'Q1', ?, ?, '["K1"]', ?, ?)
                    """,
                    (
                        result_id,
                        target_score,
                        f"{label} original reason",
                        f"{label} original category",
                        f"{label} original summary",
                    ),
                ).lastrowid
            )
            conn.execute(
                """
                INSERT INTO session_details (
                    result_id, question_id, score_awarded, deduction_reason,
                    knowledge_ids, error_category, error_summary
                ) VALUES (?, 'Q2', ?, 'untouched reason', '["K2"]', 'untouched category', 'untouched summary')
                """,
                (result_id, other_score),
            )
            ids[f"{label}_result_id"] = result_id
            ids[f"{label}_detail_id"] = target_detail_id
        conn.commit()

    return db, session_id, ids


def manual_review_atomic__adjustments(session_id: int, ids: dict[str, int]) -> list[dict[str, Any]]:
    return [
        {
            "session_id": session_id,
            "result_id": ids["first_result_id"],
            "detail_id": ids["first_detail_id"],
            "question_id": "Q1",
            "score_awarded": 8.0,
            "deduction_reason": "first reviewed reason",
            "error_category": "first reviewed category",
            "error_summary": "first reviewed summary",
        },
        {
            "session_id": session_id,
            "result_id": ids["second_result_id"],
            "detail_id": ids["second_detail_id"],
            "question_id": "Q1",
            "score_awarded": 7.0,
            "deduction_reason": "second reviewed reason",
            "error_category": "second reviewed category",
            "error_summary": "second reviewed summary",
        },
    ]


def manual_review_atomic__review_state(
    db: DBManager,
    ids: dict[str, int],
) -> tuple[list[tuple[Any, ...]], list[tuple[Any, ...]]]:
    detail_ids = (ids["first_detail_id"], ids["second_detail_id"])
    result_ids = (ids["first_result_id"], ids["second_result_id"])
    with sqlite3.connect(db.db_path) as conn:
        details = conn.execute(
            """
            SELECT id, score_awarded, deduction_reason, error_category, error_summary
            FROM session_details
            WHERE id IN (?, ?)
            ORDER BY id
            """,
            detail_ids,
        ).fetchall()
        results = conn.execute(
            """
            SELECT id, student_score
            FROM session_results
            WHERE id IN (?, ?)
            ORDER BY id
            """,
            result_ids,
        ).fetchall()
    return details, results


@pytest.mark.parametrize("forged_owner", ["result_id"])
def test_atomic_write_revalidates_session_result_and_question_ownership(
    tmp_path: Path,
    forged_owner: str,
) -> None:
    db, session_id, ids = manual_review_atomic__seed_two_review_results(tmp_path)
    adjustment = manual_review_atomic__adjustments(session_id, ids)[0]
    requested_session_id = session_id
    if forged_owner == "session_id":
        requested_session_id = ids["foreign_session_id"]
        adjustment["session_id"] = requested_session_id
    elif forged_owner == "result_id":
        adjustment["result_id"] = ids["second_result_id"]
    else:
        adjustment["question_id"] = "Q2"
    before = manual_review_atomic__review_state(db, ids)

    with pytest.raises(ValueError, match="does not belong"):
        db.reviews.apply_session_review_adjustments(requested_session_id, [adjustment])

    assert manual_review_atomic__review_state(db, ids) == before


def test_second_result_detail_failure_rolls_back_entire_review_batch(
    tmp_path: Path,
) -> None:
    db, session_id, ids = manual_review_atomic__seed_two_review_results(tmp_path)
    before = manual_review_atomic__review_state(db, ids)
    with sqlite3.connect(db.db_path) as conn:
        conn.execute(
            f"""
            CREATE TRIGGER fail_second_review_update
            BEFORE UPDATE ON session_details
            WHEN OLD.id = {ids["second_detail_id"]}
            BEGIN
                SELECT RAISE(ABORT, 'forced second review write failure');
            END;
            """
        )
        conn.commit()

    with pytest.raises(
        sqlite3.IntegrityError, match="forced second review write failure"
    ):
        db.reviews.apply_session_review_adjustments(session_id, manual_review_atomic__adjustments(session_id, ids))

    assert manual_review_atomic__review_state(db, ids) == before

    # A skipped total (no SQLite error) must also roll back both detail edits.
    with sqlite3.connect(db.db_path) as conn:
        conn.execute("DROP TRIGGER fail_second_review_update")
        conn.execute(
            f"""CREATE TRIGGER skip_second_total BEFORE UPDATE OF student_score ON session_results
                WHEN OLD.id = {ids["second_result_id"]} BEGIN SELECT RAISE(IGNORE); END"""
        )
    adjustments = manual_review_atomic__adjustments(session_id, ids)
    with pytest.raises(RuntimeError, match="Review result update affected"):
        db.reviews.apply_session_review_adjustments(session_id, adjustments)
    assert manual_review_atomic__review_state(db, ids) == before

    with sqlite3.connect(db.db_path) as conn:
        conn.execute("DROP TRIGGER skip_second_total")
        conn.execute(
            "UPDATE session_results SET raw_json=? WHERE id=?",
            (json.dumps({"combined_scores": {"group": {"score": 2.5}}}), ids["first_result_id"]),
        )
    assert db.reviews.apply_session_review_adjustments(session_id, adjustments) == {
        "updated_details": 2, "updated_results": 2,
    }
    assert manual_review_atomic__review_state(db, ids)[1] == [
        (ids["first_result_id"], 12.5), (ids["second_result_id"], 8.0),
    ]


@dataclass(frozen=True)
class review_media_service_SeededMedia:
    service: object
    db: object
    data_root: Path
    exams_dir: Path
    templates_dir: Path
    annotated_dir: Path
    session_id: int
    result_id: int
    detail_id: int
    front_path: Path
    back_path: Path


def review_media_service__image(path: Path, *, color: tuple[int, int, int] = (245, 245, 245)) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (400, 300), color).save(path, format="JPEG", quality=95)


def review_media_service__seed_media(tmp_path: Path) -> review_media_service_SeededMedia:
    from backend.media.service import ReviewMediaService


    data_root = tmp_path / "data"
    exams_dir = data_root / "exams"
    templates_dir = data_root / "templates"
    annotated_dir = data_root / "cache" / "annotated_pages"
    db_path = data_root / "databases" / "grading.db"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    db = open_grading_repositories(db_path)
    db.initialize()

    front_path = exams_dir / "session_1" / "front.jpg"
    back_path = exams_dir / "session_1" / "back.jpg"
    template_front = templates_dir / "session_1" / "template_front.jpg"
    template_back = templates_dir / "session_1" / "template_back.jpg"
    for path in (front_path, back_path, template_front, template_back):
        review_media_service__image(path)

    session_id = db.sessions.create_grading_session("Media Exam", "rubric.json", "answer.json")
    template_id = db.templates.upsert_session_template(
        session_id,
        str(template_front),
        str(template_back),
    )

    db.templates.add_answer_region(
        session_id,
        template_id,
        {
            "region_uuid": "region-q1",
            "page": "front",
            "region_order": 1,
            "x": 80,
            "y": 60,
            "w": 160,
            "h": 100,
            "mapped_question_id": "Q1",
            "mapping_status": "manual",
            "is_confirmed": True,
        },
    )
    with sqlite3.connect(db.db_path) as conn:
        student_id = int(
            conn.execute(
                "INSERT INTO students (student_code, name, class_name) VALUES ('S001', 'Alice', '1班')"
            ).lastrowid
        )
        paper_id = int(
            conn.execute(
                """
                INSERT INTO exam_papers (
                    session_id, front_image, back_image, ocr_name, student_id,
                    match_status, processing_status
                ) VALUES (?, ?, ?, 'Alice', ?, 'matched', 'graded')
                """,
                (session_id, str(front_path), str(back_path), student_id),
            ).lastrowid
        )
        result_id = int(
            conn.execute(
                """
                INSERT INTO session_results (
                    session_id, student_id, paper_id, total_score, student_score,
                    needs_human_review, raw_json
                ) VALUES (?, ?, ?, 10, 8, 1, '{}')
                """,
                (session_id, student_id, paper_id),
            ).lastrowid
        )
        detail_id = int(
            conn.execute(
                """
                INSERT INTO session_details (
                    result_id, question_id, score_awarded, deduction_reason,
                    knowledge_ids, error_category, error_summary, confidence_score
                ) VALUES (?, 'Q1', 8, '需复核', '["K1"]', '需复核', 'unclear', 55)
                """,
                (result_id,),
            ).lastrowid
        )
        conn.commit()

    service = ReviewMediaService(
        db,
        data_root=data_root,
        exams_dir=exams_dir,
        templates_dir=templates_dir,
        crop_cache_dir=data_root / "cache" / "review_crops",
    )
    return review_media_service_SeededMedia(
        service=service,
        db=db,
        data_root=data_root,
        exams_dir=exams_dir,
        templates_dir=templates_dir,
        annotated_dir=annotated_dir,
        session_id=session_id,
        result_id=result_id,
        detail_id=detail_id,
        front_path=front_path,
        back_path=back_path,
    )


def review_step_confirmation_seed_step_review(tmp_path):
    seed = review_media_service__seed_media(tmp_path)
    rubric_path = seed.data_root / "rubric.json"
    rubric_path.write_text(
        json.dumps(
            {
                "questions": [
                    {
                        "question_id": "Q1",
                        "question_type": "calculation",
                        "max_score": 7,
                        "parts": [
                            {
                                "part_id": "Q1",
                                "part_score": 7,
                                "response_mode": "process_required",
                                "steps": [
                                    {
                                        "step_id": "S1",
                                        "step_score": 4,
                                        "core_goal": "establish relation",
                                        "evidence_point_ids": ["p1"],
                                    },
                                    {
                                        "step_id": "S2",
                                        "step_score": 3,
                                        "core_goal": "calculate result",
                                        "evidence_point_ids": ["p2"],
                                    },
                                ],
                            }
                        ],
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    with sqlite3.connect(seed.db.db_path) as conn:
        conn.execute(
            "UPDATE grading_sessions SET rubric_path=? WHERE id=?",
            (str(rubric_path), seed.session_id),
        )
        conn.execute(
            "UPDATE session_results SET total_score=7, student_score=7, raw_json=?",
            (
                json.dumps(
                    {
                        "detail_metadata": {
                            "Q1": {
                                "step_assessments": [
                                    {
                                        "step_id": "S1",
                                        "achievement": "full",
                                        "score_awarded": 4,
                                    }
                                ]
                            }
                        }
                    }
                ),
            ),
        )
        conn.execute("UPDATE session_details SET score_awarded=7, ai_score_awarded=7")
    session = seed.db.sessions.get_grading_session(seed.session_id)
    context = {
        "scan_batch_id": "test-step-batch",
        "papers": [{"student_id": 1, "target_type": "group", "target_id": "test"}],
    }
    service = ReviewApplicationService(
        seed.db, ManualReviewService(seed.db)
    )
    return seed, session, context, service


def review_step_confirmation_confirmation(seed, **overrides):
    return ReviewConfirmationInput(
        result_id=seed.result_id,
        detail_id=seed.detail_id,
        score_awarded=6,
        step_scores=[
            {"part_id": "Q1", "step_id": "S1", "score_awarded": 4},
            {"part_id": "Q1", "step_id": "S2", "score_awarded": 2},
        ],
        **overrides,
    )


def test_step_confirmation_roundtrip_partial_means_not_achieved_and_total_only_clears_steps(
    tmp_path,
):
    seed, session, context, service = review_step_confirmation_seed_step_review(tmp_path)
    confirmation = review_step_confirmation_confirmation(seed)
    confirmation.step_scores[1]["learning_impact"] = "local"
    outcome = service.confirm(
        seed.session_id,
        session,
        "Q1",
        [confirmation],
        manual_context=context,
    )
    assert outcome.updated_details == 1
    (item,) = service.list_items(seed.session_id, session, manual_context=context)
    assert item.score_awarded == 6 and item.revision == 1
    assert item.metadata["ai_score_awarded"] == 7
    # 无批语且仍有扣分：明细保留原理由，教师锁存确认占位。
    assert review_step_confirmation__detail_reason_and_lock(seed) == ((6.0, "需复核"), "人工复核已确认")
    assert item.needs_review is False
    review = item.metadata["teacher_review"]
    assert [(s["score_awarded"], s["achievement"]) for s in review["steps"]] == [
        (4, "full"),
        (2, "none"),
    ]
    assert review["steps"][1]["evidence_point_ids"] == ["p2"]
    assert review["steps"][1]["learning_impact"] == "local"
    reopened = ReviewApplicationService(seed.db, ManualReviewService(seed.db))
    assert reopened.list_items(seed.session_id, session, manual_context=context)[0].metadata["teacher_review"] == review
    rows = seed.db.results.get_active_assessment_evidence(
        student_ids=["1"], session_ids=[seed.session_id]
    )
    assert rows[0]["assessment_state"]["teacher_review"] == review
    overview_rows = seed.db.results.get_active_assessment_evidence(
        student_ids=["1"], session_ids=[seed.session_id], include_diagnostics=False,
    )
    from integration.diagnosis_profile_service import _teacher_step_records
    from types import SimpleNamespace
    projected = SimpleNamespace(steps=[
        {"part_id": "Q1", "step_id": "S1", "step_score": 4, "evidence_point_ids": ["p1"]},
        {"part_id": "Q1", "step_id": "S2", "step_score": 3, "evidence_point_ids": ["p2"]},
    ])
    assert _teacher_step_records(projected, overview_rows[0]) == review["steps"]
    # Reassigning a reviewed paper preserves the teacher's step evidence and
    # removes it from the wrong owner while the paper is unclaimed.
    from backend.scan_grading.paper_assignment import PaperAssignmentService
    from backend.scan_grading.workspace import ScanGradingWorkspace
    assignment = PaperAssignmentService(seed.db, ScanGradingWorkspace(
        exams_root=seed.exams_dir, templates_root=seed.templates_dir,
        grading_db_path=seed.db.db_path))
    student_id = rows[0]["student_id"]
    link_scope = dict(student_ids=[int(student_id)], session_ids=[seed.session_id], question_ids=("Q1",))
    (link,) = seed.db.results.get_active_assessment_links(**link_scope)
    assert (link["result_id"], link["detail_id"]) == (seed.result_id, seed.detail_id)
    with seed.db._connect() as conn:
        paper_id = conn.execute("SELECT paper_id FROM session_results WHERE id=?", (seed.result_id,)).fetchone()[0]
    locks = seed.db.reviews.list_teacher_score_locks(seed.session_id)
    from backend.cause_analysis import load_analysis

    def visible_results():
        return load_analysis(seed.db, seed.session_id, seed.data_root / "reports", "", 3)

    before_unlink = visible_results()
    assert set(before_unlink.scope.members) == {int(student_id)}
    assert "Alice" not in json.dumps(before_unlink.summary())
    assert before_unlink.current.coverage["scan"] == 1
    from backend.cause_scope import read_data
    from backend.reporting.personal_learning import read_semester

    def report_owners():
        data = read_data(seed.db, seed.data_root, seed.session_id)
        by_owner = read_semester(seed.db, data, seed.data_root / "reports", seed.data_root, {},
                                 {int(student_id)})
        return {uid for uid, exams in by_owner.items() if seed.session_id in exams}

    assert report_owners() == {int(student_id)}
    revision = assignment.list(seed.session_id)["revision"]
    assignment.unlink(seed.session_id, paper_id, int(student_id), revision)
    unlinked = visible_results()
    assert unlinked.revision != before_unlink.revision
    assert not unlinked.scope.members and not unlinked.current.events and not unlinked.current.missing
    assert report_owners() == set()
    assert seed.db.reviews.list_teacher_score_locks(seed.session_id) == []
    assert seed.db.results.get_active_assessment_evidence(student_ids=[str(student_id)], session_ids=[seed.session_id]) == []
    assert seed.db.results.get_active_assessment_links(**link_scope) == []
    retained = assignment.detail(seed.session_id, paper_id)
    assert retained["score"] == 6 and retained["items"][0]["teacher_final"] is True
    assignment.claim(seed.session_id, paper_id, int(student_id), retained["revision"])
    assert set(visible_results().scope.members) == {int(student_id)}
    assert report_owners() == {int(student_id)}
    assert seed.db.reviews.list_teacher_score_locks(seed.session_id) == locks
    restored = seed.db.results.get_active_assessment_evidence(student_ids=[str(student_id)], session_ids=[seed.session_id])
    assert restored[0]["assessment_state"]["teacher_review"] == review
    assert seed.db.results.get_active_assessment_links(**link_scope) == [link]
    with pytest.raises(ReviewRevisionConflictError):
        service.confirm(
            seed.session_id,
            session,
            "Q1",
            [review_step_confirmation_confirmation(seed)],
            manual_context=context,
        )
    (unchanged,) = service.list_items(seed.session_id, session, manual_context=context)
    assert unchanged.metadata["teacher_review"] == review
    total_only = replace(
        review_step_confirmation_confirmation(seed), expected_revision=1, score_awarded=5, step_scores=None
    )
    service.confirm(
        seed.session_id,
        session,
        "Q1",
        [total_only],
        manual_context=context,
    )
    (final,) = service.list_items(seed.session_id, session, manual_context=context)
    assert (
        final.score_awarded == 5
        and final.revision == 2
        and "teacher_review" not in final.metadata
    )

    # 非过程作答的评分单元不保留教师提交的失分影响。
    rubric_path = seed.data_root / "rubric.json"
    non_process = json.loads(rubric_path.read_text(encoding="utf-8"))
    non_process["questions"][0]["parts"][0]["response_mode"] = "exact_objective"
    rubric_path.write_text(json.dumps(non_process), encoding="utf-8")
    impact = replace(
        review_step_confirmation_confirmation(seed, expected_revision=2),
        result_id=final.result_id,
        detail_id=final.detail_id,
    )
    impact.step_scores[1]["learning_impact"] = "local"
    service.confirm(seed.session_id, session, "Q1", [impact], manual_context=context)
    (saved,) = service.list_items(seed.session_id, session, manual_context=context)
    saved_steps = saved.metadata["teacher_review"]["steps"]
    assert saved_steps[1]["score_awarded"] == 2
    assert "learning_impact" not in saved_steps[1]

    # 同一小问多步仍只计一次。关联前置、教师总分和无法判定均不能生成独立失分。
    from backend.step_diagnosis import SessionStepDiagnosis, collect_student_key_step_repeats
    from backend.step_trace import observations, trace
    import backend.api.app  # 单独运行本用例时也先初始化应用，再加载路由。
    from backend.api.routers.training import _key_step_type_stats
    from question_bank.taxonomy.key_step_prerequisites import (
        catalog, contextual_prerequisites, describe, prerequisites, release_prerequisites, validate_prerequisites,
    )

    names, graph, _ = catalog()
    validate_prerequisites(graph)
    root = "sk_bnu24_math_g8_upper_2_3_107"
    hot = "sk_bnu24_math_g8_upper_2_3_105"
    good = "sk_bnu24_math_g8_upper_2_3_109"
    warn = "sk_bnu24_math_g7_upper_2_4_201"
    support = "sk_bnu24_math_g7_lower_1_3_201"
    assert support not in prerequisites(root)
    assert prerequisites(root, [support, "kp_bad", root]) == (support, *graph[root])
    with pytest.raises(ValueError, match="成环"):
        validate_prerequisites({**graph, root: (root,)})
    with pytest.raises(ValueError, match="无法追溯"):
        validate_prerequisites({**graph, root: ()})
    assert {k for k in graph if not prerequisites(k) and ("_g8_" in k or "_g9_" in k)} == {
        "sk_bnu24_math_g8_upper_1_1_101", "sk_bnu24_math_g8_upper_3_1_201",
        "sk_bnu24_math_g8_upper_7_2_202", "sk_bnu24_math_g8_lower_3_2_101",
        "sk_bnu24_math_g8_lower_6_2_902", "sk_bnu24_math_g8_lower_6_2_cd1ea0cfb4238",
        "sk_bnu24_math_g9_upper_1_3_902", "sk_bnu24_math_g9_upper_1_3_904",
        "sk_bnu24_math_g9_upper_1_4_901", "sk_bnu24_math_g9_upper_2_2_981",
        "sk_bnu24_math_g9_upper_3_1_973", "sk_bnu24_math_g9_upper_3_3_901"}
    assert release_prerequisites(names) == release_prerequisites(set(names)) == graph
    assert all(describe(k)[0] == title and not title.startswith("sk_") for k, title in names.items())
    assert set(names) == set(graph)
    # 扩展发布版使用合成身份，验证公开词表之外的章节规则也能接入七年级。
    additions = {f"sk_bnu24_math_g{grade}_{term}_{chapter}_1_9999"
                 for grade, term, chapters in [(8, "upper", 7), (8, "lower", 6), (9, "upper", 6)]
                 for chapter in range(1, chapters + 1)}
    expanded = release_prerequisites(set(names) | additions | {"kp_bad"})
    assert len(names) == 351 and set(expanded) == names.keys() | additions and all(expanded[key] for key in additions)
    validate_prerequisites(expanded)
    # 扩展词条只在指定小节按名称认领先修。相同词语换到另一节不能套用，也不能覆盖公共身份。
    extension = "sk_bnu24_math_g8_lower_4_3_9999"
    product = "sk_bnu24_math_g7_lower_1_2_203"
    factor = "sk_bnu24_math_g8_lower_4_3_901"
    extension_name = "用十字相乘分解二次三项式"
    labeled = release_prerequisites({**names, extension: extension_name, factor: extension_name})
    assert product in labeled[extension] and labeled[factor] == graph[factor]
    elsewhere = "sk_bnu24_math_g8_lower_4_2_9999"
    assert prerequisites(elsewhere, name=extension_name) == prerequisites(elsewhere)
    # 先修排查允许跨册，但不能反向传播失分。移项还有有理数加减这个排查方向。
    addition = "sk_bnu24_math_g7_upper_2_2_201"
    subtraction = "sk_bnu24_math_g7_upper_2_2_202"
    assert subtraction in graph["sk_bnu24_math_g7_upper_5_2_202"] and addition in graph[subtraction]
    assert "sk_bnu24_math_g7_upper_5_3_201" in graph["sk_bnu24_math_g8_upper_1_3_102"]
    intersection = "sk_bnu24_math_g9_lower_2_3_901"
    check_root = "sk_bnu24_math_g8_lower_5_3_902"
    assert check_root not in graph[intersection]
    assert (check_root, "conditional") in {(k, kind) for k, kind, _ in contextual_prerequisites()[intersection]}
    exams = []
    for exam in (1, 2):
        diagnosis = SessionStepDiagnosis({}, {}, {}, exam, f"合成考试{exam}")
        diagnosis.supporting["Q1", "s1", root] = ((support, names[support]),)
        for student in range(1, 7):
            steps = []
            for number, (key, state) in enumerate((
                (root, "independent" if student <= 2 else "met"),
                (hot, "independent" if student <= 2 else "met"),
                (good, "met"), (warn, "independent" if student == 1 and exam == 1 else "met"),
                ("kp_bad", "independent"), (support, "uncertain"), (root, "met"),
            ), 1):
                steps.append({"key_steps": [{"key": key, "name": names.get(key, key)}],
                              "step_id": f"s{number}", "state": state})
            diagnosis.students[student] = {"Q1": {"steps": steps}}
        exams.append(diagnosis)
    rows = {str(s): list(observations(exams, s)) for s in range(1, 7)}
    personal = trace({"1": rows["1"]}, personal=True)
    repeats = collect_student_key_step_repeats(exams, 1)
    assert {r["key"] for r in repeats["repeated"]} == {root, hot}
    assert repeats["singles"][0]["key"] == warn
    same = SessionStepDiagnosis({}, {}, {1: {"Q1": exams[0].students[1]["Q1"],
                                             "Q2": exams[0].students[1]["Q1"]}}, 1, "合成同场")
    assert not collect_student_key_step_repeats([same], 1)["repeated"]
    assert not trace({"1": list(observations([same], 1))})["nodes"][root]["repeated_students"]
    assert personal["nodes"][root]["observed"] == 2
    assert personal["nodes"][support]["uncertain"] == 2
    assert personal["paths"][root][warn]["tone"] == "warn"
    result = _key_step_type_stats({"students": [{"student_id": s} for s in rows],
        "traces": rows, "rows": {}, "sessions": [], "stuck_counts": {"1": 2}})
    assert result.types == {} and result.student_stuck_counts == {"1": 2}
    path = result.trace["paths"][root]
    assert [path[k]["tone"] for k in (hot, warn, good, support)] == ["hot", "warn", "ok", "check"]
    assert path[hot]["shared"] == 2 and result.trace["nodes"][support]["observed"] == 0
    assert len(result.trace["nodes"][root]["repeated_students"]) == 2
    assert "kp_bad" not in result.trace["nodes"]
    exam_path = trace(rows, current_exam=2)["paths"][root]
    assert exam_path[warn]["tone"] == "warn"
    assert trace({"1": rows["1"]})["paths"][root][hot]["tone"] == "warn"
    assert trace({}) == {"nodes": {}, "paths": {}}

    # 跨册过程证据只认独立、明确的错误。同小问直接挂接、批注和多步重复不重复计次。
    standard = "sk_bnu24_math_g8_upper_5_2_204"
    move = "sk_bnu24_math_g7_upper_5_2_202"
    multiply = "sk_bnu24_math_g7_upper_5_2_201"
    algebra = {"key_steps": [{"key": standard, "name": names[standard]}], "step_id": "a",
               "state": "independent", "goal": "整理方程", "reason": "去分母时漏乘了整数项"}
    sign = {**algebra, "step_id": "b", "reason": "左边的 +5 移到右边仍写 +5，应为 -5", "brief": "移项未变号"}
    first = SessionStepDiagnosis({}, {}, {1: {"Q2": {"steps": [algebra, sign, {**sign, "step_id": "c"}]}}},
                                 11, "合成甲")
    second = SessionStepDiagnosis({}, {}, {1: {"Q2": {"steps": [
        {**algebra, "reason": "去分母时常数项没有乘最小公倍数"},
        {**sign, "key_steps": [{"key": move, "name": names[move]}]},
    ]}}}, 12, "合成乙")
    ignored = [
        {**sign, "state": state} for state in ("carried", "met", "blank", "uncertain", "unknown")
    ] + [{**algebra, "reason": reason} for reason in (
        "移项正确，合并同类项错误", "并非移项未变号", "疑似移项未变号", "去分母时没有漏乘整数项",
        "移项未变号或有理数加减算错", "移项符号有误还是减法算错，卷面无法区分",
        "去括号时漏乘整数项", "去分母后计算错误", "符号与变向失误", "漏项/漏乘/系数失误",
    )]
    ignored.append({**sign, "process_unconfirmed": True})
    first.students[2] = {"Q3": {"steps": ignored}}
    process_exams = [first, second]
    from integration.step_mastery import _exam_actions, summarize_actions
    times = {"11": "2026-04-01", "12": "2026-04-02"}
    actions = list(_exam_actions(process_exams, times, {}))
    summary = summarize_actions(actions)
    assert set(summary) == {"1"}
    assert {item["key"] for item in summary["1"]} == {move, multiply}
    assert all((item["losses"], item["failed"], item["status"]) == (2, 2, "repeated")
               for item in summary["1"])
    from backend.step_trace import verified_actions
    teacher = dict(key_steps=[{"key": move, "name": "移项"}], explicit_step=True, teacher_step=True, state="met")
    assert verified_actions(teacher) == {move: "met"}
    assert verified_actions({**teacher, "state": "independent"}) == {move: "independent"}
    assert not verified_actions({**teacher, "teacher_step": False})
    assert not verified_actions({**teacher, "process_unconfirmed": True})
    from backend.reporting.personal_portrait import _common_step
    failed = {**teacher, "state": "independent"}
    diagnosis = SimpleNamespace(students={
        uid: {"Q1": {"steps": [step]}} for uid, step in enumerate(
            [teacher, failed, failed, {**failed, "process_unconfirmed": True}], 1)
    })
    assert _common_step(diagnosis, ["Q1"])[1:] == (2 / 3, {2, 3}, {1})
    same_paper = [("1", move, a[2], ("Q4",), *a[4:]) for a in actions if a[1] == move]
    one_session = [a for a in (*actions, *same_paper) if a[2] == ("exam", 11) and a[1] == move]
    multiple, = summarize_actions(one_session)["1"]
    assert (multiple["status"], multiple["failed"], multiple["losses"]) == ("multiple", 1, 2)
    from datetime import datetime, timezone
    later = ("1", move, ("training", "T", 1), ("A", "P"), datetime(2026, 4, 3, tzinfo=timezone.utc),
             "met", ("kp_test_t01",), ())
    summary = summarize_actions([later, *actions, later])
    recovered_move = next(row for row in summary["1"] if row["key"] == move)
    assert (recovered_move["status"], recovered_move["activities"], len(recovered_move["events"])) == ("improved", 3, 3)
    other = ("2", *later[1:])
    summary.update(summarize_actions([other]))
    traces = {str(s): list(observations(process_exams, s)) for s in (1, 2)}
    learned = trace(traces)
    errors = {r["key"]: r for r in collect_student_key_step_repeats(process_exams, 1)["repeated"]}
    for key in (move, multiply):
        assert key in learned["paths"][standard]
        node = learned["nodes"][key]
        assert (node["observed"], node["independent"], node["process_count"]) == (1, 1, 1)
        assert node["repeated_students"] == [{"student_id": "1", "student_name": "1", "fails": 2}]
        assert trace({"1": traces["1"]}, personal=True)["nodes"][key]["independent"] == 2
        assert [(i["session_id"], i["question_id"]) for i in errors[key]["items"]] == [(11, "Q2"), (12, "Q2")]
    assert "移项未变号" in errors[move]["items"][0]["reason"]
    assert algebra["key_steps"] == [{"key": standard, "name": names[standard]}]
    assert not any(row[2] in {move, multiply} for row in traces["2"])
    # 按学生和动作跨场统计，机制只细分。同问的重复证据不增加次数。
    from backend.action_repeats import foundations
    from backend.cause_evidence import Paper, _row
    from backend.cause_analysis import Analysis
    from backend.step_trace import record_pattern
    expand = "sk_bnu24_math_g7_upper_3_2_202"
    earlier, latest = Paper(21, {1, 2}), Paper(22, {1, 2})
    kind, pattern = "符号与变向失误", "去括号时漏变号"
    def loss(paper, uid, qid, *, state="independent", skill=expand, cause=kind, title=pattern):
        return _row(paper, uid, qid, "ai", skill=skill, state=state, kind=cause, pattern=title,
                    context_skill=standard, step="s", name=names[skill])
    earlier.events.extend([loss(earlier, 1, "Q1"), loss(earlier, 1, "Q2", state="met", cause="", title=""),
                           loss(earlier, 2, "Q1", cause="漏项/漏乘/系数失误", title="去括号时漏乘括号内的项")])
    latest.events.extend([loss(latest, 1, "Q1", title="括号内第二项符号错"), loss(latest, 1, "Q1", title=""),
                          loss(latest, 1, "Q3", title=""),
                          loss(latest, 2, "Q1"), loss(latest, 1, "Q4", state="carried", title="", cause="")])
    papers = [latest, earlier]
    analysis = Analysis(SimpleNamespace(members={1: 1, 2: 2}), papers, "TEST")
    facts = analysis.detail("skill", expand)["events"]
    assert {e["uid"] for e in facts if e.get("repeated")} == {1, 2}
    assert len({e["case_id"] for e in facts if e.get("repeated")}) == 1
    assert all(pattern not in e["label"] for e in facts if e.get("case_id"))
    cases, pending = foundations(papers, 1, "skill", standard)
    assert not pending and len(cases) == 1
    assert (cases[0]["errors"], cases[0]["observed"], cases[0]["exams"]) == (3, 4, 2)
    assert cases[0]["pattern"] == ""
    combined, = foundations(papers, 2, "skill", expand)[0]
    assert (combined["exams"], combined["errors"], combined["observed"]) == (2, 2, 2)
    assert {m["kind"]: m["errors"] for m in combined["mechanisms"]} == {kind: 1, "漏项/漏乘/系数失误": 1}
    assert len(foundations([latest], 1, "skill", expand)[0]) == 1
    assert foundations([latest], 1, "skill", expand)[0][0]["exams"] == 1
    from backend.action_repeats import series
    assert not series([loss(latest, 1, "Q1"), loss(latest, 1, "Q1", cause="公式/运算法则错用"),
                       loss(latest, 1, "Q2", cause="做了一半没做完"), loss(latest, 1, "Q3", cause="")])
    # 两个错误动作共用一个评分点。不能把一个机制硬分给两者，也不能漏掉跨场反复。
    from backend.cause_evidence import _item_events, _deduplicate
    both = dict(algebra, reason="展开和移项均有误", mechanism=kind,
                operation_checks=[dict(stable_key=k, state="independent") for k in (expand, move)])
    record = dict(student_evidence="2(x-1)=8，2x-1=8，2x=8-1", achievement="none")
    source = dict(active={expand, move, standard}, supporting={}, records={
        (1, "Q5", "a"): dict(original="a", record=record, valid=False, single=False, part="Q5",
                            points=[], version="", refs=[], remapped=False)})
    mixed = Paper(23, {1, 2})
    mixed.events = _item_events(mixed, 1, "Q5", dict(source="ai", steps=[both]), [], {}, source, {}, True)
    assert {e["skill"] for e in mixed.events if e.get("action_confirmed")} == {expand, move}
    assert all(not e["kind"] and not e["pattern"] for e in mixed.events)
    case, = foundations([mixed, earlier], 1, "skill", expand)[0]
    assert (case["exams"], case["errors"], case["observed"], case["kind"]) == (2, 2, 3, "")
    assert case["mechanisms"] == [dict(kind=kind, errors=1)]
    mixed_analysis = Analysis(SimpleNamespace(members={1: 1, 2: 2}), [mixed, earlier], "TEST")
    assert [e["uid"] for e in mixed_analysis.detail("skill", expand)["events"] if e.get("repeated")] == [1]
    first_hit = next(e for e in mixed.events if e["skill"] == expand)
    assert not series(_deduplicate([first_hit, dict(first_hit, state="met")]))
    assert not series(_deduplicate([dict(first_hit, kind=kind), dict(first_hit, kind="公式/运算法则错用")]))
    assert series([first_hit, first_hit])[expand]["errors"] == 1
    assert not series([dict(first_hit, state="carried"), dict(first_hit, state="uncertain")])
    # 一次个人分析只能引用该生实际送出的失分步骤。重开、重复点击和失效版本不再次计费。
    from backend.students.cause_review import pending_review, saved_review
    from backend.reporting.analysis_report_exporter import AnalysisReportGenerator
    from backend.reporting.parent_view import recurring_card
    from backend.students.recurring_causes import History, Review, INPUT_LIMIT
    from backend.session_analysis import StudentQuestionRecord
    student = SimpleNamespace(student_id=1, student_name="合成同学", student_code="SYN-001", class_name="合成班")
    book = History(1, {21: "合成一", 22: "合成二"}, events=earlier.events + latest.events)
    for exam in book.exams:
        record = StudentQuestionRecord("Q1", 1, 3, "整题批注不能覆盖步骤", "", "")
        raw = dict(session_id=exam, assessment_state={})
        steps = [dict(step_id=s, state=state, reason=note, goal="这是目标")
                 for s, state, note in [("s", "independent", "括号中第二项未变号"),
                                        ("t", "independent", "等式右侧没有整体同除"),
                                        ("m", "met", "错误的旧批注"), ("c", "carried", "沿用前错")]]
        sources = {s["step_id"]: dict(student_evidence="-(x+2)=-x+2" if s["step_id"] == "s" else "2x=y+3")
                   for s in steps}
        book.record(student, record, dict(steps=steps), sources, raw)
        book.record(student, record, dict(steps=steps), sources, dict(raw, assessment_state={"need_review": True}))
        book.record(student, StudentQuestionRecord("Q6", 0, 3, "误取了定值", "", "", student_answer="设长度为5，x²＝2"),
                    {}, {}, raw)
    view = Review(book)
    # 不同册中同向且已核实的判定可共用计次，反向、未核实和沿用前错均不补证。
    earlier_angle = "sk_bnu24_math_g7_lower_2_3_101"
    proof_angle = "sk_bnu24_math_g8_upper_7_3_202"
    pair = [dict(uid=1, exam=n, q="Q1", step="s", skill=key, state="independent",
                 kind="概念/定理混淆或误用", action_confirmed=True)
            for n, key in [(21, earlier_angle), (22, proof_angle)]]
    across = Review(replace(book, events=pair + pair))
    merged, = across.result()["cards"]
    assert (merged["key"], merged["errors"], merged["exams"]) == (earlier_angle, 2, 2)
    for changes in (dict(skill="sk_bnu24_math_g8_upper_7_3_201"), dict(state="carried"), dict(uid=2),
                    dict(action_confirmed=False), dict(kind="缺少推理依据或前提")):
        assert not Review(replace(book, events=[pair[0], {**pair[1], **changes}])).result()["cards"]
    # 旧版扩展编号参与过缓存摘要。核对同一份材料后重开，不能因补全名称再次付费。
    legacy = "sk_bnu24_math_g8_lower_4_3_c0f45a3611d3a"
    renamed = Review(replace(book, events=[dict(event, skill=legacy) for event in pair]))
    assert renamed.previous_revision and legacy not in renamed.prompt
    legacy_path = tmp_path / "cache" / "recurring_causes" / "1" / (renamed.previous_revision + ".json")
    legacy_path.parent.mkdir(parents=True, exist_ok=True)
    legacy_path.write_text(json.dumps({"revision": renamed.previous_revision, "groups": []}), encoding="utf-8")
    assert not pending_review(tmp_path, renamed)
    assert saved_review(tmp_path, renamed)["cards"][0]["name"] == "用十字相乘法分解二次三项式"
    assert len(view.sent) == 6 and len(view.prompt) < INPUT_LIMIT
    assert all(x not in view.prompt for x in ("合成同学", "合成一", "错误的旧批注", "整题批注", "沿用前错"))
    def finding(label, a, b, quote, writing=False):
        return dict(action=label, pattern=label, writing=writing, refs=[dict(id=i, quote=quote) for i in (a, b)])
    assert pending_review(tmp_path, Review(replace(book, skipped=1)))
    paraphrase = finding("去括号", "1.1", "2.1", "第二项没有变号")
    paraphrase["pattern"] = "不会给第二项变号"
    paraphrase["refs"].insert(0, None)
    checked = view.result(view.validate(dict(groups=[None, paraphrase])))
    assert [r["quote"] for r in checked["cards"][0]["patterns"][0]["refs"]] == ["第二项未变号"] * 2
    assert not view.validate(dict(groups=[finding("反转含义", "1.1", "2.1", "第二项已变号"),
                                          finding("改写算式", "1.1", "2.1", "-x-2")]))
    assert not view.validate(dict(groups=[finding("误引上标", "1.3", "2.3", "x2=2")]))
    # 引文真实但结论反转时，保留标准动作计数，不显示错误的说明。
    reversed_note = dict(paraphrase, pattern="第二项已变号，第一项未变号")
    guarded = view.result(view.validate(dict(groups=[reversed_note])))
    assert guarded["cards"][0]["errors"] == 3 and not guarded["cards"][0]["patterns"]
    # 三场的同一具体错法可能分成前两场、后两场两组。缺码的第三场不扩大标准计数。
    third = replace(book.facts[0], exam=23)
    repeated = replace(book, exams={**book.exams, 23: "合成三"}, facts=[*book.facts, third])
    overlap = finding("漏分配负号", "2.1", "3.1", "第二项未变号")
    partial = Review(repeated)
    combined = partial.result(partial.validate(dict(groups=[overlap, paraphrase])))
    assert not combined["extra"] and combined["cards"] == checked["cards"]
    unkeyed = Review(replace(repeated, events=[]))
    only, = unkeyed.result(unkeyed.validate(dict(groups=[paraphrase, overlap])))["extra"]
    assert {ref["exam"] for ref in only["refs"]} == set(repeated.exams.values())
    # 旧记录只剩具体批注时保留该步。评分要求、前错沿用和教师改分前的旧判断均不补入。
    legacy = History(1, book.exams)
    legacy_record = StudentQuestionRecord("Q3", 0, 3, "", "", "")
    steps = [dict(step_id=s, state="independent", reason=reason, goal="展开整式") for s, reason in (
        ("a", "展开时漏乘第二项"), ("b", "卷面依据未达到本步要求：展开整式"), ("c", "漏乘常数项"))]
    sources = {"a": {}, "b": {}, "c": {"carried_error_from": "a"}}
    for r in (legacy_record, replace(legacy_record, teacher_score_changed=True)):
        legacy.record(student, r, dict(steps=steps), sources, dict(session_id=21))
    assert [(f.step, f.ink, f.note) for f in legacy.facts] == [("a", "", "展开时漏乘第二项")]
    # 旧步骤有独立证据时，即使模型返回空数组也能核对到早学动作。
    from backend.students.recurring_causes import Fact
    old_steps = [
        Fact(21, "P1", "a", "", "平方差写成两项之和，符号错误", "运用平方差公式展开"),
        Fact(22, "P2", "b", "7+2", "平方差计算错误", "由平方差公式得结果"),
        Fact(21, "P3", "c", "将7a的值当作a代回", "代入错误", "代入消元"),
        Fact(22, "P4", "d", "a=4b+7÷6", "应写a=(4b+7)/6", "等式变形后代入"),
    ]
    old_history = History(1, book.exams, facts=old_steps + [old_steps[2]])
    local = Review(old_history).result([])
    assert {(c["volume"], c["exams"], c["errors"]) for c in local["cards"]} == {(1, 2, 2), (2, 2, 2)}
    assert len(local["cards"]) == 2 and not local["extra"]
    assert any("整体同除" in c["name"] for c in local["cards"])
    from question_bank.taxonomy.linked_operations import FORMULA
    broad = loss(earlier, 1, "P1", skill=FORMULA, cause="公式/运算法则错用")
    paired = Review(replace(old_history, events=[dict(broad, step="a")]))
    formula = finding("平方差公式", "1.1", "2.1", "平方差")
    linked = paired.result(paired.validate(dict(groups=[formula])))
    assert not linked["extra"] and sum(len(c["patterns"]) for c in linked["cards"]) == 1
    counterexamples = [old_steps[0], old_steps[2],
                       replace(old_steps[1], note="平方差计算错误已改正"),
                       replace(old_steps[1], note="计算错误"),
                       replace(old_steps[1], goal="逆用平方差公式分解因式"),
                       replace(old_steps[0], ink="过程", goal="二次根式", note="二次根式计算错误"),
                       replace(old_steps[1], goal="二次根式", note="二次根式计算错误"),
                       replace(old_steps[3], ink="a=(4b+7)÷6"),
                       replace(old_steps[3], ink="a=4b+7÷2"),
                       replace(old_steps[3], ink="没有把7a的值当作a代回")]
    assert not Review(replace(old_history, facts=counterexamples)).result([])["cards"]
    prior_success = loss(latest, 1, "P2", state="met", skill="sk_bnu24_math_g7_lower_1_3_201", cause="")
    remaining, = Review(replace(old_history, events=[prior_success])).result([])["cards"]
    assert remaining["volume"] == 1
    exact = view.result(view.validate(dict(groups=[finding("保留上标", "1.3", "2.3", "x²=2")])))
    assert exact["extra"][0]["refs"][0]["quote"] == "x²＝2"
    response = dict(groups=[
        finding("括号内变号", "1.1", "2.1", "第二项未变号"),
        finding("去括号丢符号", "1.1", "2.1", "括号中第二项未变号"),
        finding("合并了不同步骤", "1.1", "2.2", "第二项未变号"),
        finding("整式同除", "1.2", "2.2", "右侧没有整体同除"),
        finding("引自目标", "1.2", "2.2", "这是目标"),
        finding("不足两场", "1.1", "1.1", "第二项未变号"),
        finding("未知引用", "1.1", "3.1", "第二项未变号"),
        finding("缺少依据", "1.3", "2.3", "设长度为5", True)])
    cache = tmp_path / "reviews"
    client = MagicMock()
    generator = AnalysisReportGenerator(seed.db, tmp_path, llm_client_factory=lambda: client, data_root=cache)
    with patch.object(client, "json_from_text_once") as call:
        call.return_value = {**analysis_report_PERSONAL_NARRATIVE, **response}
        assert pending_review(cache, view) and not saved_review(cache, view)["cached"] and not call.called
        report = generator._narrative(prompt="本场报告", max_output_tokens=2000, review=view)
        assert report == analysis_report_PERSONAL_NARRATIVE and "groups" not in report
        assert view.prompt in call.call_args.args[0] and "本场报告" in call.call_args.args[0]
        assert "groups" in call.call_args.kwargs["response_format"]["schema"]["properties"]
        result = saved_review(cache, view)
        card, = result["cards"]
        assert (card["volume"], card["exams"], card["errors"], card["observed"]) == (1, 2, 3, 4)
        assert [p["action"] for p in card["patterns"]] == ["括号内变号"]
        assert [p["action"] for p in result["extra"]] == ["整式同除", "缺少依据"]
        assert result["extra"][1]["writing"] and len(card["patterns"][0]["refs"]) == 2
        assert result == saved_review(cache, Review(book)) and not pending_review(cache, view)
        unrelated = replace(book, exams={**book.exams, 23: "合成无关场次"})
        assert saved_review(cache, Review(unrelated))["cached"]
        assert generator._narrative(prompt="", max_output_tokens=2000, review=view) == {}
        html, shown = recurring_card(dict(review=view, root=cache))
        assert shown == {expand} and "七上" in html and "括号内变号" in html and "书写提醒" in html
        assert "引自目标" not in html and "去括号丢符号" not in html
        assert "第二项未变号" not in next(cache.rglob("*.json")).read_text(encoding="utf-8")
        changed = Review(replace(book, facts=book.facts[:-1]))
        assert not saved_review(cache, changed)["cached"] and pending_review(cache, changed)
        assert call.call_count == 1
        call.return_value = {"groups": []}
        generator._narrative(prompt="", max_output_tokens=2000, review=changed)
        assert call.call_count == 2 and call.call_args.args[0] == changed.prompt
        assert not pending_review(cache, changed) and saved_review(cache, changed)["cached"]
        # 只允许跨场附件局部失效，正规正文仍受网关约束。无论请求前后出错均不补发。
        from backend.llm.structured_output import LLMResponseFormatError, parse_strict_json, response_validator
        from backend.reporting.analysis_report_prompts import PERSONAL_SYSTEM_PROMPT, personal_request
        from backend.reporting.analysis_report_exporter import build_report_prompt
        joint, fmt = personal_request(build_report_prompt(PERSONAL_SYSTEM_PROMPT, {"exam": "本场"}), view)
        example = json.loads(joint.split("只返回 JSON 对象：")[1].split("输入 JSON：")[0])
        assert list(example) == list(fmt["schema"]["properties"]) and list(example)[0] == "groups"
        assert joint.index(view.prompt) > joint.index('"exam"')
        validate = response_validator({"text": {"format": fmt}})
        body = dict(question_analyses=[], strengths=[], problems=[], suggestions=[])
        for payload in (body, dict(body, groups="异常"), dict(body, groups=[None, paraphrase])):
            assert parse_strict_json(json.dumps(payload), validate) == payload
        assert "groups" in fmt["schema"]["required"]
        with pytest.raises(LLMResponseFormatError):
            parse_strict_json(json.dumps(dict(body, question_analyses="损坏", groups=[])), validate)
        _, extra_fmt = personal_request("", view)
        validate_extra = response_validator({"text": {"format": extra_fmt}})
        mixed_groups = parse_strict_json(json.dumps(dict(groups=[None, paraphrase])), validate_extra)
        assert view.result(view.validate(mixed_groups)) == checked
        with pytest.raises(LLMResponseFormatError):
            parse_strict_json('{"groups":false}', validate_extra)
        fresh = Review(History(1, book.exams, facts=book.facts[:1] + book.facts[3:4]))
        call.return_value = dict(body, groups=[])
        with patch("backend.students.cause_review.write_json_atomic", side_effect=OSError):
            assert generator._narrative(prompt="本场", max_output_tokens=2000, review=fresh) == body
            assert call.call_count == 3 and pending_review(cache, fresh)
        with patch("backend.students.cause_review.OpsOperationLock", side_effect=OSError):
            assert generator._narrative(prompt="本场", max_output_tokens=2000, review=fresh) == body
            assert call.call_count == 4 and call.call_args.args[0] == "本场"
        call.side_effect = TimeoutError
        assert generator._narrative(prompt="本场", max_output_tokens=2000, review=fresh) is None
        assert call.call_count == 5
    # 读回旧评分记录后，六册的标准细项均能自己跨场归并。既不与兄弟细项混用，也不产生整项失分。
    from backend.cause_evidence import _saved_operations
    from backend.action_repeats import verified_aspects
    from question_bank.taxonomy.key_step_aspects import ASPECTS
    for parent, labels in ASPECTS.items():
        parts = [dict(stable_key=parent, aspect=name, state="independent") for name, _ in labels]
        entry = dict(step_id="a", explicit_step=True, key_steps=[{"key": parent, "name": parent}],
                     state="independent", mechanism=kind, learning_impact="method", aspect_checks=parts[:1])
        assert not verified_actions(entry)
        assert not verified_actions(dict(entry, state="met", aspect_checks=[dict(parts[0], state="met")]))
        for field in ("teacher_step", "process_unconfirmed", "carried_error_from"):
            assert not verified_aspects({**entry, field: True})
        assert not verified_aspects(dict(entry, aspect_checks=[dict(parts[0], aspect="其他操作")]))
        trace_exams = []
        granular = []
        for exam in (21, 22):
            first = dict(entry, mechanism="做了一半没做完" if exam == 21 else kind)
            trace_exams.append(SessionStepDiagnosis({}, {}, {1: {"Q": {"steps": [first]}}}, exam, "TEST"))
            p = Paper(exam, {1})
            granular.append(p)
            original = dict(first, student_evidence="有中间过程", achievement="none", score_awarded=0,
                            missing_or_error="本步出错")
            inputs = dict(active={parent}, supporting={}, records={})
            saved = SimpleNamespace(scoring_steps=[original], score=0, teacher_confirmed=False, answer_state="")
            assert not _saved_operations(1, "Q", {"teacher_final_revision": 1}, saved, inputs)
            projected = _saved_operations(1, "Q", {}, saved, inputs)
            p.events = _item_events(p, 1, "Q", projected, [], {}, inputs, {}, True)
            assert len(p.events) == 1 and p.events[0]["skill"] != parent
        detail_key = p.events[0]["skill"]
        assert detail_key not in verified_aspects(dict(entry, aspect_checks=parts[1:]))
        granular[0].events *= 2
        case, = foundations(granular, 1, "skill", detail_key)[0]
        assert (case["errors"], case["exams"], case["volume"]) == (2, 2, describe(parent)[1])
        personal = Review(History(1, {21: "甲", 22: "乙"}, events=granular[0].events + granular[1].events))
        only, = personal.result()["cards"]
        assert only["volume"] == describe(parent)[1] and only["errors"] == 2
        assert not case["mechanisms"] and not foundations(granular, 2, "skill", detail_key)[0]
        trace_nodes = trace({"1": list(observations(trace_exams, 1))}, current_exam=22)["nodes"]
        assert parent not in trace_nodes and trace_nodes[detail_key]["causes"][0]["repeated"]
        repeated_part, = collect_student_key_step_repeats(trace_exams, 1)["repeated"]
        assert repeated_part["key"] == detail_key and repeated_part["fails"] == 2
        assert not series(_deduplicate([p.events[0], dict(p.events[0], state="met")]))
    latest.events.append(loss(latest, 1, "Q3", state="met", cause="", title=""))
    assert foundations(papers, 1, "skill", expand)[0][0]["errors"] == 2
    # 同一人两道不同方法题共享的直接先修，只有排查价值。旁人出错不能成为本人的证据。
    related = "sk_bnu24_math_g8_upper_5_2_201"
    hints = Paper(23, {1, 2})
    for i, skill in enumerate([standard, related]):
        hints.events.append(dict(loss(hints, 1, f"Q{i}", skill=skill, cause="公式/运算法则错用", title=""),
                                 context_skill="", method_loss=True))
    hints.events.append(loss(hints, 2, "Q2"))
    confirmed, suggestions = foundations([hints], 1, "skill", standard)
    assert [r["key"] for r in confirmed] == [standard] and expand not in {r["key"] for r in suggestions}
    hints.events.append(loss(hints, 1, "Q4", state="met", cause="", title=""))
    assert expand not in {r["key"] for r in foundations([hints], 1, "skill", standard)[1]}
    sample = dict(sign, mechanism=kind, learning_impact="local",
                  operation_checks=[dict(stable_key=move, state="independent")])
    record_pattern(sample, "2x+3=8，2x=8+3")
    traced = [SessionStepDiagnosis({}, {}, {1: {"Q1": {"steps": [dict(sample), dict(sample, step_id="c")]}}},
                                   n, "TEST") for n in (21, 22)]
    sources = trace({"1": list(observations(traced, 1))}, current_exam=22)["nodes"][standard]["causes"]
    assert len(sources) == 1 and sources[0]["pattern"] == "移项未变号" and sources[0]["repeated"]
    # 一场没有可命名的具体偏差仍能归并，不能顺带把评分目标也判成反复出错。
    for item in traced[0].students[1]["Q1"]["steps"]:
        item.pop("action_pattern", None)
        item["mechanism"] = "公式/运算法则错用"
    assert trace({"1": list(observations(traced, 1))}, current_exam=22)["nodes"][move]["causes"][0]["repeated"]
    traced[1].students[1]["Q1"]["steps"] = [both]
    nodes = trace({"1": list(observations(traced, 1))}, current_exam=22)["nodes"]
    assert nodes[move]["causes"][0]["repeated"] and not nodes[move]["causes"][0]["mechanism"]
    assert not nodes[expand]["causes"][0]["repeated"]
    assert not nodes[standard]["causes"][0]["repeated"]
    old_rows = [e[:10] + (True,) for e in observations(traced, 1)]
    assert not trace({"1": old_rows}, current_exam=22)["nodes"][move]["causes"][0]["repeated"]
    from backend.step_trace import confirmed_errors
    for change in (dict(process_unconfirmed=True), dict(state="carried"), dict(learning_impact="unknown"),
                   dict(mechanism="做了一半没做完"), dict(mechanism="仅有错答，过程原因未明")):
        assert not confirmed_errors({**both, **change})
    traced[1].students[1]["Q1"]["steps"] = [dict(algebra, reason="整理有误", mechanism=kind)]
    assert not trace({"1": list(observations(traced, 1))}, current_exam=22)["nodes"][standard]["causes"][0]["repeated"]
    # 缺少分母条件时不展示去分母，移项只作排查线索。
    indirect = trace({"2": traces["2"]}, personal=True)
    assert multiply not in indirect["nodes"][standard]["parents"]
    assert move in indirect["nodes"][standard]["parents"]
    assert indirect["nodes"][move]["observed"] == 0
    assert indirect["paths"][standard][move]["tone"] == "check"

    # 旧版缺少过程来源，发布前不能当成新统计，也不能泄漏未选学生的逐题行。
    from integration.semester_mastery_store import SemesterMasteryStore, _key_step_responses
    import sqlite3
    from contextlib import closing

    store = SemesterMasteryStore(tmp_path / "synthetic-steps.sqlite")
    traces["1"].extend(observations(trace_exams, 1))
    traces["1"].append((12, "Q3", extension, extension_name, "independent", (), "", False))
    evidence = {"students": [{"student_id": s, "student_name": f"学生{s}", "student_code": s,
                              "class_id": "A"} for s in rows],
                "sessions": [], "traces": traces, "step_mastery": summary,
                "steps": {(1, "Q1", "s1"): ("type", ((root, names[root]),), ())},
                "rows": {"1": [(0, 1, "Q1", "s1", "met")]}}
    with closing(sqlite3.connect(store.db_path)) as connection:
        connection.executescript("""
            CREATE TABLE semester_mastery_publications(volume_id,source_revision,natural_week,parameter_version);
            CREATE TABLE semester_mastery_responses(volume_id,request_key,validity,content);
            INSERT INTO semester_mastery_publications VALUES ('v','rev',0,'old');
            INSERT INTO semester_mastery_responses VALUES ('v','key-step-evidence-v3:','','old');
            INSERT INTO semester_mastery_responses VALUES ('v','key-step-evidence-v4:','','old');
            INSERT INTO semester_mastery_responses VALUES ('v','key-step-evidence-v5:','','old');
            INSERT INTO semester_mastery_responses VALUES ('v','key-step-evidence-v6:','','old');
        """)
        assert store.read_key_step_evidence("v", "rev", lambda _: ["1"]) is None
        connection.executemany("INSERT INTO semester_mastery_responses VALUES ('v',?,?,?)",
                               _key_step_responses({"scope": {}}, evidence))
        connection.commit()
    published, stale = store.read_key_step_evidence("v", "rev", lambda _: ["1"])
    assert stale and published["rows"] == evidence["rows"]
    assert published["traces"] == {"1": traces["1"]}
    assert published["step_mastery"] == {"1": summary["1"]}
    assert set(_key_step_type_stats(published).step_mastery) == {"1"}
    recovered_trace = _key_step_type_stats(published).trace
    assert recovered_trace["nodes"][detail_key]["causes"][0]["repeated"]
    assert tuple(recovered_trace["nodes"][extension]["parents"]) == labeled[extension]
    assert recovered_trace["paths"][extension][product]["tone"] == "check"
    recovered = recovered_trace["nodes"][multiply]
    assert recovered["process_count"] == 1 and recovered["repeated_students"][0]["fails"] == 2
    assert "漏乘了整数项" not in str(published["traces"])


def test_teacher_steps_survive_full_ai_regrade_and_missing_ai_metadata(tmp_path):
    from backend.domain_models import GradingResult, QuestionGradingDetail

    seed, session, context, service = review_step_confirmation_seed_step_review(tmp_path)
    service.confirm(
        seed.session_id,
        session,
        "Q1",
        [review_step_confirmation_confirmation(seed)],
        manual_context=context,
    )
    (warm,) = service.list_items(seed.session_id, session, manual_context=context)
    warm.metadata["teacher_review"]["steps"][1]["score_awarded"] = -1
    (reread,) = service.list_items(seed.session_id, session, manual_context=context)
    assert reread.metadata["teacher_review"]["steps"][1]["score_awarded"] == 2
    with sqlite3.connect(seed.db.db_path) as conn:
        paper_id = conn.execute(
            "SELECT paper_id FROM session_results WHERE id=?", (seed.result_id,)
        ).fetchone()[0]
    incoming = GradingResult(
        student_name="test",
        total_score=7,
        student_score=0,
        needs_human_review=False,
        grading_details=[
            QuestionGradingDetail(
                question_id="Q1",
                score_awarded=0,
                deduction_reason="new AI",
                knowledge_ids=["K1"],
            )
        ],
        raw_json={"teacher_reviews": {"Q1": {"revision": 999, "steps": []}}},
    )
    seed.db.results.save_session_result(
        seed.session_id, 1, paper_id, incoming, scan_batch_id=context["scan_batch_id"]
    )
    (final,) = service.list_items(seed.session_id, session, manual_context=context)
    assert final.score_awarded == 6 and final.metadata["ai_score_awarded"] == 0
    assert final.metadata["teacher_review"]["revision"] == 1
    assert final.metadata["teacher_review"]["steps"][1]["score_awarded"] == 2
    tagged = replace(review_step_confirmation_confirmation(seed, expected_revision=1), result_id=final.result_id, detail_id=final.detail_id)
    tagged.step_scores[1]["learning_impact"] = "local"
    service.confirm(seed.session_id, session, "Q1", [tagged], manual_context=context)
    clearing = replace(tagged, expected_revision=2)
    clearing.step_scores[1]["learning_impact"] = None
    service.confirm(seed.session_id, session, "Q1", [clearing], manual_context=context)
    service = ReviewApplicationService(seed.db, ManualReviewService(seed.db))
    assert service.list_items(seed.session_id, session, manual_context=context)[0].metadata["teacher_review"]["steps"][1]["learning_impact"] is None
    service.confirm(seed.session_id, session, "Q1", [replace(review_step_confirmation_confirmation(seed, expected_revision=3), result_id=final.result_id, detail_id=final.detail_id)], manual_context=context)
    assert service.list_items(seed.session_id, session, manual_context=context)[0].metadata["teacher_review"]["steps"][1].get("learning_impact") is None


def review_step_confirmation__detail_reason_and_lock(seed):
    with sqlite3.connect(seed.db.db_path) as conn:
        detail = conn.execute(
            "SELECT score_awarded, deduction_reason FROM session_details WHERE id=?",
            (seed.detail_id,),
        ).fetchone()
        lock = conn.execute(
            "SELECT deduction_reason FROM teacher_score_locks WHERE session_id=?",
            (seed.session_id,),
        ).fetchone()
    return detail, lock[0]


@pytest.mark.parametrize("first,second,override,expected", [
    (0, 0, {}, "S1"), (4, 0, {}, None),
    (0, 0, {"carried_error_from": None}, None),
    (0, 0, {"carried_error_from": "OTHER"}, None),
])
def test_carried_error_validates_teacher_scores_and_explicit_null(tmp_path, first, second, override, expected):
    from backend.review.service import _normalize_teacher_steps
    seed, session, context, service = review_step_confirmation_seed_step_review(tmp_path)
    (item,) = service.list_items(seed.session_id, session, manual_context=context)
    item = replace(item, metadata={"step_assessments": [
        {"part_id": "Q1", "step_id": "S2", "score_awarded": 0, "carried_error_from": "S1"}]})
    rubric = json.loads((seed.data_root / "rubric.json").read_text(encoding="utf-8"))
    normalized = _normalize_teacher_steps([
        {"part_id": "Q1", "step_id": "S1", "score_awarded": first},
        {"part_id": "Q1", "step_id": "S2", "score_awarded": second, **override},
    ], rubric, item, first + second)
    assert normalized[1].get("carried_error_from") == expected
    assert "carried_error_from" not in _normalize_teacher_steps([
        {"part_id": "Q1", "step_id": "S1", "score_awarded": 0, "carried_error_from": "S2"},
        {"part_id": "Q1", "step_id": "S2", "score_awarded": 0},
    ], rubric, item, 0)[0]
    rubric["questions"][0]["parts"] = [
        {"part_id": "P1", "part_score": 4, "steps": [{"step_id": "S1", "step_score": 4}]},
        {"part_id": "P2", "part_score": 3, "steps": [{"step_id": "S2", "step_score": 3}]},
    ]
    normalized = _normalize_teacher_steps([
        {"part_id": "P1", "step_id": "S1", "score_awarded": 0},
        {"part_id": "P2", "step_id": "S2", "score_awarded": 0, "carried_error_from": "S1"},
    ], rubric, item, 0)
    assert "carried_error_from" not in normalized[1]
