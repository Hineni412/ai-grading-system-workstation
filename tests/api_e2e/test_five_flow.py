from __future__ import annotations
from pathlib import Path
from types import SimpleNamespace
import pytest

from fastapi.testclient import TestClient
from backend.api.app import create_app
from backend.api import dependencies
from backend.api.dependencies import get_job_manager, get_ops_write_service
from backend.jobs.manager import JobManager
from backend.jobs.store import JobStore




def test_api_five_flow_persists_reviewed_score_in_downloaded_report(
    api_e2e,
    monkeypatch,
    tmp_path,
) -> None:
    from io import BytesIO
    from random import Random

    import fitz
    from PIL import Image, ImageChops, ImageDraw, ImageStat

    from integration.semester_mastery_updates import SemesterMasteryUpdates
    from question_bank.database.schema import connect
    from question_bank.mastery.current import CURRENT_MASTERY_PARAMETERS
    from question_bank.services.source_question_link_service import SourceQuestionLinkService
    from question_bank.taxonomy.curriculum_catalog import curriculum_volume
    from tests.api_e2e.harness import SyntheticOCR, settle_semester_mastery
    from backend.scan_grading.scan_identity import (
        RosterEntry, assign_identities, build_vocabulary, extract_paper_evidence,
    )

    # With identical names only the class can disambiguate the owner. The
    # recognizer sees two printed labels and a separate handwritten class digit.
    class SeparateFields(SyntheticOCR):
        def __call__(self, image):
            return [([[x, 50], [x+50, 50], [x+50, 70], [x, 70]], label, .99)
                    for x, label in ((70, "班级"), (370, "姓名"))], 0.

        def line_probabilities(self, image, columns, *, detect=True):
            lines = super().line_probabilities(image, columns, detect=detect)
            if list(columns) == [0] and image.min() < 128:
                return [("3", .99, lines[0][-1])]
            return lines

    roster = [RosterEntry(i, "Synthetic Student A", str(i)) for i in (3, 4)]
    page = Image.new("RGB", (800, 1000), "#ccc")
    ImageDraw.Draw(page).text((710, 52), "3", fill="black")  # Seat number, outside the identity fields.
    fields = {"x": 0, "y": 0, "w": 600, "h": 120}
    for expected in (None, 3):
        if expected:
            ImageDraw.Draw(page).text((160, 52), "3", fill="black")
        evidence = extract_paper_evidence(page, fields, roster, build_vocabulary(roster),
                                          key="sheet", file_key="file", ocr=SeparateFields())
        owner, = assign_identities([evidence], roster)
        assert owner.student_id == expected
        assert owner.status == ("review" if expected is None else "auto")

    monkeypatch.setattr(SyntheticOCR, "name_prefix", "班级：姓名：")
    volume = "bnu24-math-g8-lower"
    mastery_target = curriculum_volume(volume_id=volume)["chapters"][0]["sections"][0]["knowledge_points"][0]["id"]
    worker = SemesterMasteryUpdates(api_e2e.paths, api_e2e.manager)
    assert settle_semester_mastery(worker)["published_semesters"] > 0
    student_pages = api_e2e.paths.scan_pdf.parent
    # Keep the printed layout and name box shared while varying the written answers.
    for seed, path in (
        (1, api_e2e.paths.template_front),
        (2, api_e2e.paths.template_back),
        (11, student_pages / "SYN-001_front.png"),
        (12, student_pages / "SYN-001_back.png"),
        (13, student_pages / "SYN-002_front.png"),
        (14, student_pages / "SYN-002_back.png"),
    ):
        with Image.open(path) as original:
            written = original.copy()
        rng = Random(seed)
        drawing = ImageDraw.Draw(written)
        for _ in range(26):
            x, y = rng.randrange(7, 98), rng.randrange(53, 150)
            stroke = [(x + dx, y + rng.randrange(-3, 4)) for dx in range(0, 16, 3)]
            drawing.line(stroke, fill="#282828", width=2)
        written.save(path)
    with fitz.open() as mixed_scan:
        for image, rotation in (
            (student_pages / "SYN-001_front.png", 0),
            (student_pages / "SYN-001_back.png", 0),
            (api_e2e.paths.template_back, 0),
            (student_pages / "SYN-002_back.png", 180),
            (student_pages / "SYN-002_front.png", 180),
            (api_e2e.paths.template_front, 0),
            (None, 0),
            (api_e2e.paths.template_front, 0),
        ):
            page = mixed_scan.new_page(width=120, height=160)
            if image is not None:
                page.insert_image(page.rect, filename=str(image), rotate=rotation)
        original_scan = mixed_scan.tobytes()
    session_id = api_e2e.create_configured_session(upload=False)
    api_e2e.upload_scans(session_id, original_scan)
    assert api_e2e.controls.fake_llm_calls == []
    assert api_e2e.client.patch(f"/api/sessions/{session_id}", json={"curriculum_volume_id": volume}).status_code == 200
    with connect(api_e2e.paths.qb_db_path) as bank:
        bank.execute("INSERT INTO papers(id,title,import_status) VALUES (101,'Synthetic linked paper','ready')")
        bank.execute("INSERT INTO questions(id,paper_id,question_number,question_type,question_text) "
                     "VALUES (101,101,'1','计算题','Synthetic calculation')")
        bank.execute("INSERT INTO question_tags(question_id,tag_type,tag_value) VALUES (101,'knowledge_point',?)", (mastery_target,))
    SourceQuestionLinkService(api_e2e.paths.qb_db_path).confirm_link(
        grading_session_id=session_id, source_question_id="Q1", bank_question_id=101, link_method="teacher")

    config_response = api_e2e.client.get(f"/api/sessions/{session_id}/config")
    assert config_response.status_code == 200
    config = config_response.json()
    config_questions = config["rubric"]["questions"]
    assert [(q["question_id"], q["max_score"]) for q in config_questions] == [
        ("Q1", 17), ("Q2", 17), ("Q3", 17), ("Q4", 16), ("Q5", 16), ("Q6", 17)]
    assert Path(config["rubric_path"]).is_file()
    assert Path(config["answer_key_path"]).is_file()
    assert api_e2e.db.templates.is_template_ready(session_id) is True
    regions_response = api_e2e.client.get(f"/api/sessions/{session_id}/regions")
    assert regions_response.status_code == 200
    regions = regions_response.json()
    assert {row["mapped_question_id"] for row in regions["items"]} == {"Q1", "Q2", "Q3", "Q4", "Q5", "Q6"}

    scan_job = api_e2e.scan(session_id)
    assert scan_job["result"]["summary"] == {
        "auto_matched": 2,
        "issues": 4,
        "absent_candidates": 0,
        "total_pages": 8,
    }
    preflight = api_e2e.client.get(f"/api/sessions/{session_id}/scan/preflight").json()
    assert preflight["summary"]["ready_to_grade"] == 2
    assert preflight["summary"]["pending_missing_pages"] == 1
    assert preflight["pending_issue_count"] == 4
    assert [(issue["source_label"].split()[-2], issue["issue_type"]) for issue in preflight["issues"]] == [
        ("3", "orphan_page"),
        ("6", "page_layout_unconfirmed"),
        ("7", "page_layout_unconfirmed"),
        ("8", "page_layout_unconfirmed"),
    ]
    assert all(issue["message"] and not issue["back_media_url"] for issue in preflight["issues"])
    assert preflight["identity"]["model_requests"] == 0
    corrected = next(row for row in preflight["groups"] if row["student_name"] == "Synthetic Student B")
    assert corrected["source_label"].endswith("第 5-4 页")
    preview_pages = {}
    for side in ("front", "back"):
        preview = api_e2e.client.get(corrected[f"{side}_media_url"])
        assert preview.status_code == 200
        preview_pages[side] = preview.content
        with Image.open(BytesIO(preview.content)) as displayed, Image.open(student_pages / f"SYN-002_{side}.png") as original:
            target = original.convert("L")
            actual = displayed.convert("L").resize(target.size, Image.Resampling.LANCZOS)
            upright_error = ImageStat.Stat(ImageChops.difference(actual, target)).mean[0]
            inverted_error = ImageStat.Stat(ImageChops.difference(actual, target.rotate(180))).mean[0]
            assert upright_error < inverted_error / 2
    frozen_copy = next((api_e2e.paths.exams_dir / f"session_{session_id}").glob("scan_batches/*/files/*.pdf"))
    assert frozen_copy.read_bytes() == original_scan
    assert api_e2e.paper_statuses(session_id) == []
    assert settle_semester_mastery(worker) is None

    grading_job = api_e2e.grade(session_id, confirm_pending_issues=True)
    assert grading_job["result"]["state"] == "completed"
    assert grading_job["result"]["summary"]["graded"] == 2
    assert grading_job["result"]["summary"]["failed"] == 0
    assert api_e2e.paper_statuses(session_id) == ["graded", "graded"]
    assert api_e2e.result_scores(session_id) == {"SYN-001": 85.0, "SYN-002": 70.0}
    answered_on_back = api_e2e.client.get(
        f"/api/sessions/{session_id}/review/questions/Q4/items",
        params={"student_id": corrected["student_id"], "scope": "all"},
    )
    assert answered_on_back.status_code == 200
    [corrected_detail] = answered_on_back.json()["items"]
    assert api_e2e.client.get(corrected_detail["media"]["original_back_url"]).content == preview_pages["back"]
    assert api_e2e.client.get(corrected_detail["media"]["crop_url"]).status_code == 200
    invalid_issues = [
        {"target_type": "issue", "target_id": issue["id"], "action": "invalid"}
        for issue in preflight["issues"]
    ]
    after_grading = api_e2e.client.get(f"/api/sessions/{session_id}/scan/preflight").json()
    saved_issues = api_e2e.client.put(f"/api/sessions/{session_id}/scan/preflight/decisions", json={
        "expected_revision": after_grading["revision"],
        "decisions": after_grading["decisions"] + invalid_issues,
    })
    assert saved_issues.status_code == 200, saved_issues.text
    assert saved_issues.json()["pending_issue_count"] == 0
    before = settle_semester_mastery(worker)
    assert before == {"published_semesters": 1, "reused_fits": 0}
    revision = worker.store.publication_identity(volume)[0]
    before_observations = worker.store.read_model_observations(volume, revision)
    assert before_observations

    published_target = next(iter(before_observations[0]["links"]))
    old_values, _ = worker.store.read(volume, revision, CURRENT_MASTERY_PARAMETERS,
                                      target_keys={published_target}, include_unobserved=False)
    assert old_values and all(value.reference_difficulty == 4.0 for value in old_values.values())
    # A bank-only formula edit refreshes the fitted reference and published pages.
    with connect(api_e2e.paths.qb_db_path) as bank:
        bank.execute("INSERT INTO questions(id,paper_id,question_number,question_type,question_text) "
                     "VALUES (102,101,'2','计算题','Synthetic practice question')")
        bank.execute("INSERT INTO question_tags(question_id,tag_type,tag_value) VALUES (102,'knowledge_point',?)", (published_target,))
        bank.execute("INSERT INTO question_part_difficulty_features "
                     "(question_id,part_id,features_json,formula_difficulty,formula_version) VALUES (102,'p1','{}',5.8,'synthetic')")
    assert settle_semester_mastery(worker) == {"published_semesters": 1, "reused_fits": 0}
    revised = worker.store.publication_identity(volume)[0]
    assert revised != revision and worker.store.read_model_observations(volume, revised) == before_observations
    overview_request = {"scope": {"mode": "all"}, "exam_scope": {"mode": "semester", "curriculum_volume_id": volume}}
    overview = api_e2e.client.post("/api/training/overview", json=overview_request)
    assert overview.status_code == 200, overview.text
    overview_body = overview.json()
    target_overview = next(node for node in overview_body["nodes"] if node["knowledge_key"] == published_target)
    assert target_overview["reference_difficulty"] == pytest.approx(5.8)
    assert target_overview["exam_session_count"] == 1
    evidence = target_overview["students"]
    assert evidence and all(row["reference_difficulty"] == pytest.approx(5.8) for row in evidence)
    assert all("常考难度 5.8" in row["reason"] for row in evidence)
    assert all(row["focus_priority"] in {"priority", "stretch"} if row["tier"] in {"weak", "unsteady"}
               else row["focus_priority"] is None for row in evidence)
    marked = [row for row in evidence if row["focus_priority"]]
    assert marked
    priority_counts = {tier: sum(row["tier"] == tier and row["focus_priority"] == "priority" for row in marked)
                       for tier in ("weak", "unsteady")}
    assert overview_body["summary"]["priority_counts_by_target"][published_target] == priority_counts
    class_id = next(student["class_id"] for student in overview_body["students"] if student["student_id"] == evidence[0]["student_id"])
    class_overview = api_e2e.client.post("/api/training/overview", json={
        **overview_request, "scope": {"mode": "class", "class_ids": [class_id]},
        "include_student_detail": False,
    })
    assert class_overview.status_code == 200, class_overview.text
    class_body = class_overview.json()
    class_target = next(node for node in class_body["nodes"] if node["knowledge_key"] == published_target)
    assert class_target["reference_difficulty"] == target_overview["reference_difficulty"]
    assert class_target["exam_session_count"] == 1
    assert class_body["students"] == class_target["students"] == []
    assert class_body["summary"]["priority_counts_by_target"][published_target] == priority_counts
    summary = api_e2e.client.post("/api/training/diagnosis", json={
        "scope": {"mode": "all"}, "exam_scope": {"mode": "semester", "curriculum_volume_id": volume},
        "include_student_detail": False,
    })
    assert summary.status_code == 200, summary.text
    student = next(student for student in summary.json()["students"] if student["student_id"] == evidence[0]["student_id"])
    point = next(point for point in student["weak_points"] if point["knowledge_key"] == published_target)
    assert point["reason"] == evidence[0]["reason"]

    questions_response = api_e2e.client.get(
        f"/api/sessions/{session_id}/review/questions"
    )
    assert questions_response.status_code == 200
    q1 = next(
        item
        for item in questions_response.json()["items"]
        if item["question_id"] == "Q1"
    )
    assert q1["needs_review_count"] == 1

    items_url = f"/api/sessions/{session_id}/review/questions/Q1/items"
    items_response = api_e2e.client.get(items_url)
    assert items_response.status_code == 200
    first = next(
        item
        for item in items_response.json()["items"]
        if item["student_code"] == "SYN-001"
    )
    assert first["score_awarded"] == 12.0
    assert first["max_score"] == 17.0
    assert first["needs_review"] is True

    import json

    # Reopen the already-scored paper after the installation directory moved.
    media_keys = ("original_front_url", "original_back_url", "crop_url")
    originals = [api_e2e.client.get(first["media"][key]) for key in media_keys]
    assert all(response.status_code == 200 and response.headers["content-type"].startswith("image/")
               for response in originals)
    data_root = api_e2e.paths.data_root
    # 即使共享页面仍在磁盘上，清理开始后也不能再从原链接读取。
    from backend.files.session_originals import receipt_path
    receipt = receipt_path(data_root, session_id)
    saved_receipt = receipt.read_bytes() if receipt.is_file() else None
    try:
        for state in ("scans_released", "clearing", "cleared"):
            receipt.write_text(json.dumps({
                "version": 1, "session_id": session_id, "state": state, "deleted_files": 1,
                "freed_bytes": {"scans": 1, "pages": 0, "annotations": 0},
            }), encoding="utf-8")
            available = state == "scans_released"
            media = api_e2e.client.get(items_url).json()["items"][0]["media"]
            assert media["originals_available"] is available
            codes = [api_e2e.client.get(first["media"][key]).status_code for key in media_keys]
            assert codes == ([200, 200, 200] if available else [404, 404, 410])
    finally:
        if saved_receipt is None:
            receipt.unlink(missing_ok=True)
        else:
            receipt.write_bytes(saved_receipt)
    old_root = Path(data_root.anchor) / "TEST-previous-installation" / "user_data"
    scan_snapshot = api_e2e.paths.templates_dir / f"session_{session_id}" / "scan_analysis_latest.json"
    saved_snapshot = scan_snapshot.read_bytes()
    moved_snapshot = json.loads(saved_snapshot)
    for group in moved_snapshot["groups"]:
        for field in ("front_image", "back_image"):
            group[field] = str(old_root / Path(group[field]).relative_to(data_root))
    try:
        scan_snapshot.write_text(json.dumps(moved_snapshot), encoding="utf-8")
        reopened_items = api_e2e.client.get(
            items_url, params={"scope": "all", "student_id": first["student_id"]}
        )
        assert reopened_items.status_code == 200
        [item] = reopened_items.json()["items"]
        assert item["result_id"] == first["result_id"]
        for key, expected in zip(media_keys, originals, strict=True):
            reopened = api_e2e.client.get(item["media"][key])
            assert reopened.status_code == 200
            assert reopened.content == expected.content
    finally:
        scan_snapshot.write_bytes(saved_snapshot)

    confirmed = api_e2e.client.post(
        f"/api/sessions/{session_id}/review/questions/Q1/confirm",
        json={
            "items": [
                {
                    "result_id": first["result_id"],
                    "detail_id": first["detail_id"],
                    "score_awarded": 17,
                    "deduction_reason": "synthetic teacher confirmation",
                }
            ]
        },
    )
    assert confirmed.status_code == 200
    assert confirmed.json()["updated_details"] == 1
    assert confirmed.json()["updated_results"] == 1
    assert api_e2e.result_scores(session_id)["SYN-001"] == 90.0
    assert settle_semester_mastery(worker) == {"published_semesters": 1, "reused_fits": 0}
    new_revision = worker.store.publication_identity(volume)[0]
    after_observations = worker.store.read_model_observations(volume, new_revision)
    assert any(row["student"] == str(first["student_id"]) and row["y"] == 1 for row in after_observations)
    assert after_observations != before_observations

    cleared_questions = api_e2e.client.get(
        f"/api/sessions/{session_id}/review/questions"
    )
    assert cleared_questions.status_code == 200
    cleared_q1 = next(
        item
        for item in cleared_questions.json()["items"]
        if item["question_id"] == "Q1"
    )
    assert cleared_q1["needs_review_count"] == 0
    cleared_items = api_e2e.client.get(
        f"/api/sessions/{session_id}/review/questions/Q1/items"
    )
    assert cleared_items.status_code == 200
    assert cleared_items.json() == {"items": [], "total": 0}

    exported = api_e2e.client.post(
        f"/api/sessions/{session_id}/reports/export"
    )
    assert exported.status_code == 202
    report_job = api_e2e.poll_job(exported.json()["id"], "succeeded")
    assert report_job["result"] == {
        "session_id": session_id,
        "file_path": report_job["result"]["file_path"],
        "filename": report_job["result"]["filename"],
        "download_url": f"/api/jobs/{report_job['id']}/download",
    }
    assert Path(report_job["result"]["filename"]).name == report_job["result"][
        "filename"
    ]
    assert str(api_e2e.paths.data_root) in str(report_job["result"]["file_path"])

    import os
    import time
    from backend.files.service import JobFileService

    files = JobFileService(api_e2e.paths.reports_dir)
    store = api_e2e.manager.store
    export_path = Path(report_job["result"]["file_path"])
    retained_path = api_e2e.paths.reports_dir / "synthetic-retained.html"
    retained_path.write_text("synthetic paid report", encoding="utf-8")
    retained = store.create_job("report_export", {"report_type": "personal_analysis_html"})
    store.finish(retained.id, "succeeded", result={"file_path": str(retained_path)})
    original_path = api_e2e.paths.exams_dir / "synthetic-original.pdf"
    original_path.write_bytes(b"synthetic original paper")
    outside = store.create_job("report_export", {})
    store.finish(outside.id, "succeeded", result={"file_path": str(original_path)})
    legacy_export_path = old_root / export_path.relative_to(api_e2e.paths.data_root)
    with store._connect() as conn:
        conn.execute(
            "UPDATE jobs SET result_json=json_set(result_json, '$.file_path', ?) WHERE id=?",
            (str(legacy_export_path), report_job["id"]),
        )
    cutoff = time.time() - 7 * 24 * 60 * 60
    assert files.reclaim_expired_files(store, cutoff=cutoff) == 0
    assert export_path.is_file()
    with store._connect() as conn:
        conn.execute(
            "UPDATE jobs SET finished_at = datetime('now','localtime','-8 days') WHERE id IN (?, ?, ?)",
            (report_job["id"], retained.id, outside.id),
        )
    assert files.reclaim_expired_files(store, cutoff=cutoff) == 0
    os.utime(export_path, (cutoff - 86400, cutoff - 86400))
    os.utime(retained_path, (cutoff - 86400, cutoff - 86400))
    os.utime(original_path, (cutoff - 86400, cutoff - 86400))
    original_unlink = Path.unlink

    def busy_export(path, *args, **kwargs):
        if path == export_path:
            raise PermissionError("synthetic export is being downloaded")
        return original_unlink(path, *args, **kwargs)

    with monkeypatch.context() as busy:
        busy.setattr(Path, "unlink", busy_export)
        assert files.reclaim_expired_files(store, cutoff=cutoff) == 0
    assert export_path.is_file()
    assert store.get_job(report_job["id"]).result["file_path"] == str(legacy_export_path)
    assert files.reclaim_expired_files(store, cutoff=cutoff) == 1
    assert not export_path.exists()
    assert retained_path.read_text(encoding="utf-8") == "synthetic paid report"
    assert original_path.read_bytes() == b"synthetic original paper"
    assert store.get_job(retained.id).result["file_path"] == str(retained_path)
    assert store.get_job(outside.id).result["file_path"] == str(original_path)
    assert api_e2e.client.get(report_job["result"]["download_url"]).status_code == 410

    exported = api_e2e.client.post(f"/api/sessions/{session_id}/reports/export")
    assert exported.status_code == 202
    report_job = api_e2e.poll_job(exported.json()["id"], "succeeded")
    download = api_e2e.client.get(report_job["result"]["download_url"])
    assert download.status_code == 200
    assert download.headers["cache-control"] == "no-store"
    assert download.headers["content-type"].startswith(
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )
    assert api_e2e.xlsx_score(download.content, "SYN-001") == 90.0
    from io import BytesIO
    from openpyxl import load_workbook
    report_book = load_workbook(BytesIO(download.content), read_only=True, data_only=True)
    try:
        rows = report_book["成绩与小题明细"].iter_rows(values_only=True)
        headers = list(next(rows))
        ranks = {str(row[headers.index("学号")]): row[headers.index("班级排名")]
                 for row in rows}
        assert ranks == {"SYN-001": 1, "SYN-002": 2}
    finally:
        report_book.close()
    assert not Path(report_job["result"]["file_path"]).exists()

    # Continue the saved-score lifecycle: a wrong owner can be removed after
    # review/export, then the same evidence can be claimed without regrading.
    from backend.api.dependencies import get_scan_grading_workspace
    from backend.report_results import PersonalReportStore
    from backend.personal_reports import personal_report_states, render_personal_report
    from backend.repositories.students import StudentRecord
    from backend.scan_grading.grading_run_store import GradingRunStore

    client = api_e2e.client
    db = api_e2e.db
    base = f"/api/sessions/{session_id}"
    calls_before = list(api_e2e.controls.fake_llm_calls)
    with db._connect() as conn:
        original = dict(conn.execute("SELECT * FROM session_results WHERE id=?", (first["result_id"],)).fetchone())
        details_before = [dict(row) for row in conn.execute("SELECT * FROM session_details WHERE result_id=? ORDER BY id", (original["id"],))]
        raw_before = original["raw_json"]
    paper_id = original["paper_id"]
    student_id = original["student_id"]

    def standing_portrait(uid, *sessions, published_only=False):
        response = client.get(f"/api/students/{uid}/mechanisms",
                              params={"inspector": True, "session_ids": sessions or (session_id,),
                                      "published_only": published_only})
        assert response.status_code == 200, response.text
        assert response.headers["cache-control"] == "no-store"
        view = response.json()
        if not published_only or view is not None:
            assert view["student_id"] == uid
        return view

    # 答卷解除关联后，后台尚未重新发布也不能把上一个归属人的证据展示给他。
    assert standing_portrait(student_id)["session_count"] == 1
    assignments = client.get(base + "/paper-assignments").json()
    request = {"student_id": student_id, "expected_revision": assignments["revision"]}
    workspace = get_scan_grading_workspace(
        exams_dir=api_e2e.paths.exams_dir, templates_dir=api_e2e.paths.templates_dir,
        db=db, manager=api_e2e.manager, data_root=api_e2e.paths.data_root,
        question_bank_db_path=api_e2e.paths.qb_db_path)
    client.app.dependency_overrides[get_scan_grading_workspace] = lambda: workspace
    report_store = PersonalReportStore(api_e2e.paths.reports_dir)
    report_store.save(session_id, student_id, narrative={"overall_comment": "Synthetic saved wrong-owner report"})
    other_student_id = next(row["id"] for row in db.students.list_students() if row["student_code"] == "SYN-002")
    report_store.save(session_id, other_student_id, narrative={"overall_comment": "Synthetic saved class statistics"})
    report_bytes = report_store._path(session_id, student_id).read_bytes()
    with monkeypatch.context() as failure:
        failure.setattr(workspace, "_atomic_write_json", lambda *_args: (_ for _ in ()).throw(OSError("synthetic archive failure")))
        rejected = client.post(base + f"/papers/{paper_id}/assignment/unlink", json=request)
        assert rejected.status_code == 500
    assert api_e2e.result_scores(session_id) == {"SYN-001": 90.0, "SYN-002": 70.0}
    # An error after removing detail rows must roll back the whole write.
    with db._connect() as conn:
        conn.execute("CREATE TRIGGER test_unlink_write_failure BEFORE DELETE ON session_results BEGIN SELECT RAISE(ABORT,'synthetic write failure'); END")
    try:
        assert client.post(base + f"/papers/{paper_id}/assignment/unlink", json=request).status_code == 500
    finally:
        with db._connect() as conn:
            conn.execute("DROP TRIGGER test_unlink_write_failure")
    assert api_e2e.result_scores(session_id) == {"SYN-001": 90.0, "SYN-002": 70.0}
    with db._connect() as conn:
        assert [dict(row) for row in conn.execute("SELECT * FROM session_details WHERE result_id=? ORDER BY id", (original["id"],))] == details_before
    assert not [row for row in client.get(base + "/paper-assignments").json()["papers"] if row["student_id"] is None]
    active_job = api_e2e.manager.store.create_job("report_export", {"session_id": session_id})
    assert client.post(base + f"/papers/{paper_id}/assignment/unlink", json=request).status_code == 409
    api_e2e.manager.store.finish(active_job.id, "cancelled")
    released = client.post(base + f"/papers/{paper_id}/assignment/unlink", json=request)
    assert released.status_code == 200, released.text
    assert released.json()["backup_created"] is True
    assert standing_portrait(student_id, published_only=True) is None
    unlinked = standing_portrait(student_id)
    assert unlinked["session_count"] == 0
    assert not (unlinked["timelines"] or unlinked["related_losses"] or unlinked["practice"])
    assert client.post(base + f"/papers/{paper_id}/assignment/unlink", json=request).status_code == 200
    assert api_e2e.result_scores(session_id) == {"SYN-002": 70.0}
    assert db.papers.get_session_progress(session_id)["progress_percent"] == 100
    assert not db.results.get_active_assessment_evidence(student_ids=[str(student_id)], session_ids=[session_id])
    assert next(row for row in db.sessions.get_session_attendance(session_id) if row["student_id"] == student_id)["attendance_status"] == "absent"
    assert report_store._path(session_id, student_id).read_bytes() == report_bytes
    states = personal_report_states(db, session_id, api_e2e.paths.reports_dir)
    assert next(row for row in states["students"] if row["student_id"] == student_id)["status"] == "unavailable"
    assert next(row for row in states["students"] if row["student_id"] == other_student_id)["status"] == "stale"
    with pytest.raises(ValueError, match="personal_report_unavailable"):
        render_personal_report(db, session_id, student_id, api_e2e.paths.reports_dir)
    saved = client.get(base + f"/papers/{paper_id}/unclaimed")
    assert saved.status_code == 200, saved.text
    assert saved.json()["score"] == 90
    assert [(row["question_id"], row["score"]) for row in saved.json()["items"]] == [
        ("Q1", 17), ("Q2", 17), ("Q3", 17), ("Q4", 16), ("Q5", 16), ("Q6", 7)]
    assert client.get(base + f"/papers/{paper_id}/unclaimed/pages/front").status_code == 200
    archive_path = api_e2e.paths.templates_dir / f"session_{session_id}" / "unclaimed_papers" / f"{paper_id}.json"
    archive = json.loads(archive_path.read_text(encoding="utf-8"))
    assert archive["results"][0]["raw_json"] == raw_before
    assert archive["details"] == details_before
    assert list(db.backup_dir.glob("grading_before_unlink_graded_paper_*.db"))
    db.students.upsert_students([StudentRecord("SYN-003", "Synthetic Correct Owner", "Synthetic Class")])
    owner = next(row for row in db.students.list_students() if row["student_code"] == "SYN-003")
    preflight_url = base + "/scan/preflight"
    pending = client.get(preflight_url).json()
    assert pending["pending_issue_count"] == 1
    archived_url = base + f"/papers/{paper_id}/unclaimed"
    assignment_url = base + f"/papers/{paper_id}/assignment"
    discard_request = {"expected_revision": pending["assignment_revision"]}
    archive_bytes = archive_path.read_bytes()
    original_page = client.get(archived_url + "/pages/front").content
    discard = client.post(assignment_url + "/discard", json=discard_request)
    assert discard.status_code == 200, discard.text
    assert discard.json() == {"paper_id": paper_id, "discarded": True}
    assert client.post(assignment_url + "/discard", json=discard_request).json() == discard.json()

    # Re-running preflight sees the saved disposition, even if OCR still points to the old owner.
    api_e2e.scan(session_id)
    preflight = client.get(preflight_url).json()
    assert preflight["pending_issue_count"] == 0
    assert preflight["summary"]["ready_to_grade"] == 1
    assert preflight["summary"]["invalid_papers"] == len(invalid_issues)
    assert preflight["summary"]["discarded_papers"] == 1
    [excluded] = [item for item in preflight["groups"] + preflight["issues"] if item.get("discarded")]
    assert excluded["assignment_paper_id"] == paper_id
    run = GradingRunStore(db.db_path).latest(session_id)
    assert run is not None
    with monkeypatch.context() as model_profile:
        model_profile.setattr(workspace, "config_fingerprint_resolver", lambda *_: run.config_fingerprint)
        supplement = client.post(base + f"/grading/runs/{run.id}/supplement-new-matches")
        assert supplement.status_code == 202, supplement.text
        api_e2e.poll_job(supplement.json()["id"], "succeeded")
    assert client.get(preflight_url).json()["summary"]["discarded_papers"] == 1

    assignments = client.get(base + "/paper-assignments").json()
    [retained] = [row for row in assignments["papers"] if row["student_id"] is None]
    assert retained["paper_id"] == paper_id and retained["discarded"] is True
    revision = assignments["revision"]
    refused = client.post(assignment_url + "/claim", json={"student_id": owner["id"], "expected_revision": revision})
    assert refused.status_code == 409
    on_disk = client.get(archived_url).json()
    assert on_disk["discarded"] is True
    assert on_disk["score"] == 90 and on_disk["items"][0]["teacher_final"] is True
    assert client.get(archived_url + "/pages/front").content == original_page
    assert archive_path.read_bytes() == archive_bytes
    assert api_e2e.result_scores(session_id) == {"SYN-002": 70.0}
    assert not db.results.get_active_assessment_evidence(student_ids=[str(student_id), str(owner["id"])],
                                                        session_ids=[session_id])

    assert client.post(assignment_url + "/restore", json=discard_request).status_code == 409
    restored = client.post(assignment_url + "/restore", json={"expected_revision": revision})
    assert restored.status_code == 200, restored.text
    assert restored.json() == {"paper_id": paper_id, "discarded": False}
    assert client.get(preflight_url).json()["pending_issue_count"] == 1
    assert client.get(archived_url).json()["discarded"] is False

    stale = client.post(base + f"/papers/{paper_id}/assignment/claim",
                        json={"student_id": owner["id"], "expected_revision": request["expected_revision"]})
    assert stale.status_code == 409
    revision = client.get(base + "/paper-assignments").json()["revision"]
    conflicting = client.post(base + f"/papers/{paper_id}/assignment/claim",
                              json={"student_id": next(row["id"] for row in db.students.list_students() if row["student_code"] == "SYN-002"), "expected_revision": revision})
    assert conflicting.status_code == 409
    claimed = client.post(base + f"/papers/{paper_id}/assignment/claim", json={"student_id": owner["id"], "expected_revision": revision})
    assert claimed.status_code == 200, claimed.text
    assert api_e2e.result_scores(session_id) == {"SYN-002": 70.0, "SYN-003": 90.0}
    with db._connect() as conn:
        assert [dict(row) for row in conn.execute("SELECT * FROM session_details WHERE result_id=? ORDER BY id", (original["id"],))] == details_before
    assert client.get(base + f"/papers/{paper_id}/unclaimed").status_code == 409
    assert not [row for row in client.get(base + "/paper-assignments").json()["papers"] if row["student_id"] is None]
    assert archive_path.is_file() and report_store._path(session_id, student_id).read_bytes() == report_bytes
    assert api_e2e.controls.fake_llm_calls == calls_before

    db.sessions.set_grading_session_created_at(session_id, "2026-11-01 10:00:00")
    claimed_view = standing_portrait(owner["id"])
    assert claimed_view["session_count"] == 1
    settle_semester_mastery(worker)
    assert standing_portrait(owner["id"], published_only=True) == claimed_view == standing_portrait(owner["id"])
    assert standing_portrait(student_id) == unlinked
    later = api_e2e.create_configured_session(name="Synthetic later exam")
    db.sessions.update_grading_session(later, curriculum_volume_id=volume, curriculum_volume_provided=True)
    db.sessions.set_grading_session_created_at(later, "2026-11-02 10:00:00")
    SourceQuestionLinkService(api_e2e.paths.qb_db_path).confirm_link(
        grading_session_id=later, source_question_id="Q1", bank_question_id=101, link_method="teacher")
    api_e2e.scan(later)
    assert api_e2e.grade(later)["result"]["summary"]["graded"] == 2
    assert settle_semester_mastery(worker) == {"published_semesters": 1, "reused_fits": 0}
    assert standing_portrait(owner["id"]) == claimed_view
    assert standing_portrait(owner["id"], published_only=True) is None
    assert set(standing_portrait(owner["id"], later, session_id)["session_views"]) == {str(session_id), str(later)}
    before_revision = worker.store.publication_identity(volume)[0]
    before_observations = worker.store.read_model_observations(volume, before_revision)
    two_exams = api_e2e.client.post("/api/training/overview", json=overview_request)
    assert two_exams.status_code == 200, two_exams.text
    assert next(node["exam_session_count"] for node in two_exams.json()["nodes"]
                if node["knowledge_key"] == published_target) == 2

    # Changing a score denominator used by an older exam exercises its historical cutoff.
    rubric_path = Path(config["rubric_path"])
    revised_rubric = json.loads(rubric_path.read_text(encoding="utf-8"))
    revised_q1 = next(question for question in revised_rubric["questions"] if question["question_id"] == "Q1")
    revised_q1["max_score"] = 20
    revised_q1["parts"][0]["part_score"] = 20
    revised_q1["parts"][0]["steps"][0]["step_score"] = 20
    revised_rubric["total_score"] = 103
    corrected_path = rubric_path.with_name("TEST-revised-older-rubric.json")
    corrected_path.write_text(json.dumps(revised_rubric), encoding="utf-8")
    db.sessions.update_grading_session_config(
        session_id, rubric_path=str(corrected_path), answer_key_path=config["answer_key_path"])
    # A report status can land between classification and the pinned read.
    # The same job must publish the corrected denominator from a fresh read.
    from backend.class_analysis import ClassAnalysisStateStore
    from integration import semester_mastery_updates

    original_revision = semester_mastery_updates.source_revision
    classifications = []

    def finish_report(service, volume_id=None):
        if volume_id == volume and not classifications:
            ClassAnalysisStateStore(api_e2e.paths.reports_dir).save(session_id, generated_at="2026-11-03T00:00:00Z")
        revision = original_revision(service, volume_id)
        if volume_id == volume:
            classifications.append(json.loads(revision)[0] == "unclassified")
        return revision

    with monkeypatch.context() as reporting:
        reporting.setattr(semester_mastery_updates, "source_revision", finish_report)
        assert settle_semester_mastery(worker) == {"published_semesters": 1, "reused_fits": 0}
    assert classifications == [True, False]
    revised_revision = worker.store.publication_identity(volume)[0]
    assert worker.store.read_model_observations(volume, revised_revision) != before_observations
    assert worker.store.read_personal_portrait(volume, session_id) is not None

    SourceQuestionLinkService(api_e2e.paths.qb_db_path).reject_link(
        grading_session_id=session_id, source_question_id="Q1", bank_question_id=101)
    assert settle_semester_mastery(worker) == {"published_semesters": 1, "reused_fits": 0}
    unlinked_revision = worker.store.publication_identity(volume)[0]
    remaining = worker.store.read_model_observations(volume, unlinked_revision)
    assert remaining and {row["session"] for row in remaining} == {later}
    _check_diagnosis_after_replacement(api_e2e.paths, tmp_path)


def _check_diagnosis_after_replacement(paths, tmp_path):
    """A restored class must never see another class's cached student names."""
    import sqlite3
    from contextlib import closing
    from integration.data_generation import data_versions, suspend_generation_connections
    from integration.diagnosis_profile_service import DiagnosisProfileService

    current, alternate = tmp_path / "a.db", tmp_path / "b.db"
    with closing(sqlite3.connect(paths.db_path)) as source:
        for path, name in ((current, "TEST First"), (alternate, "TEST Second")):
            with closing(sqlite3.connect(path)) as copy:
                source.backup(copy)
                copy.execute("PRAGMA journal_mode=DELETE").fetchone()
                copy.execute("UPDATE students SET name=? WHERE student_code='SYN-001'", (name,))
                copy.commit()

    def read_name():
        service = DiagnosisProfileService(current, paths.qb_db_path, data_root=paths.data_root)
        try:
            profile = service.build_tag_profiles(scope={"mode": "all"}, exam_scope={"mode": "cross_exam"})
            return next(s["student_name"] for s in profile["students"] if s["student_code"] == "SYN-001")
        finally:
            service.db.close()

    assert read_name() == "TEST First"
    versions = data_versions(current)
    with suspend_generation_connections(current):
        alternate.replace(current)
    assert versions is not None and data_versions(current) == versions
    assert read_name() == "TEST Second"




@pytest.fixture
def assistant_app_url(api_e2e, monkeypatch):
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from threading import Thread
    import urllib.request

    class Handler(BaseHTTPRequestHandler):
        def _forward(self):
            if not self.path.startswith("/"):
                self.send_error(502, "Local API must bypass the proxy")
                return
            size = int(self.headers.get("Content-Length", "0"))
            response = api_e2e.client.request(
                self.command, self.path,
                content=self.rfile.read(size) if size else None,
                headers={"Content-Type": self.headers.get("Content-Type", "application/json")},
            )
            self.send_response(response.status_code)
            self.send_header("Content-Type", response.headers.get("Content-Type", "application/json"))
            self.send_header("Content-Length", str(len(response.content)))
            self.end_headers()
            self.wfile.write(response.content)

        do_GET = do_POST = do_PUT = _forward

        def log_message(self, *_args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        url = f"http://127.0.0.1:{server.server_port}"
        for name in ("HTTP_PROXY", "HTTPS_PROXY"):
            monkeypatch.setenv(name, url)
        monkeypatch.delenv("NO_PROXY", raising=False)
        monkeypatch.setattr(urllib.request, "proxy_bypass", lambda _host: False)
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield url, server.server_port
        finally:
            server.shutdown()
            thread.join(timeout=3)


def _verify_assistant_routing(client, run_assistant):
    from urllib.parse import quote

    from backend.llm.api_profiles import get_api_profile_store
    from tools.assistant_tasks import ASSISTANT_BASE_URL, ASSISTANT_BINDINGS, PROFILE_NAME

    profile_url = "/api/model-profiles"
    account = client.put(profile_url + "/TEST-teacher", json={
        "base_url": "https://teacher.example.invalid/v1", "api_key": "TEST-teacher-key",
        "config_model": "TEST-content", "grading_model": "TEST-grading",
    })
    assert account.status_code == 200, account.text
    from unittest.mock import patch
    from backend.jobs.default_handlers import _active_llm_settings
    from backend.jobs.generation_models import configured_routes, GenerationDispatch
    from backend.llm.api_profiles import get_objective_api_config
    from question_bank.services.ai_tagging_service import resolved_tagging_model_name

    store = get_api_profile_store()
    original = account.json()["task_bindings"]
    assert set(original) == {"general", "question_generation"}
    assert not original["question_generation"]["model"]
    general = {"profile_name":"TEST-teacher", "model":"TEST-common"}
    author = {**general, "model":"TEST-math", "reasoning_effort":"high"}
    routing = profile_url + "/routing/task-bindings"
    store.replace_task_bindings({"grading":general, "content_generation":general})
    persisted = store.task_bindings_path.read_bytes()
    assert client.get(profile_url).json()["task_bindings"]["general"]["model"] == general["model"]
    assert store.task_bindings_path.read_bytes() == persisted
    assert get_objective_api_config()["model"] == resolved_tagging_model_name() == "TEST-common"
    settings = _active_llm_settings()
    assert settings.ocr_model == settings.grading_model == settings.config_model == "TEST-common"
    store.replace_task_bindings({"grading":general, "content_generation":author})
    persisted = store.task_bindings_path.read_bytes()
    assert not client.get(profile_url).json()["task_bindings"]["general"]["profile_name"]
    assert _active_llm_settings() is None and resolved_tagging_model_name() is None
    assert store.task_bindings_path.read_bytes() == persisted
    with patch.dict("os.environ", {"YUEZHI_ENABLE_MATH_GENERATION":"1"}), patch(
            "backend.jobs.generation_models.LLMClient", side_effect=AssertionError("network disabled")):
        assert configured_routes() is None
        saved = client.put(routing, json={"general":general,"question_generation":author})
        assert saved.status_code == 200, saved.text
        dispatch = GenerationDispatch(SimpleNamespace(submit=lambda *args, **kwargs: None))
        selected = dispatch.current()
        assert selected.models == {"general":"TEST-common","question_generation":"TEST-math"}
        assert selected.clients["question_generation"].settings.config_reasoning_effort == "high"
        assert not selected.clients["general"].settings.config_reasoning_effort
        dispatch.submit("queued", selected)
        assert client.put(routing, json={"general":general,"question_generation":dict(author, model="TEST-new")}).status_code == 200
        assert dispatch.current().profile != selected.profile
        assert dispatch.for_job("queued").models["question_generation"] == "TEST-math"
        assert client.put(routing, json=original).status_code == 200
        assert dispatch.current() is None
    assert client.get(profile_url).json()["task_bindings"] == original
    assert run_assistant("configure")["task_bindings"] == ASSISTANT_BINDINGS
    assistant = client.get(profile_url).json()["active_profile"]
    assert assistant["base_url"] == assistant["config_base_url"] == ASSISTANT_BASE_URL
    assert run_assistant("restore") == {"active_profile_name": "TEST-teacher", "task_bindings": original}

    store = get_api_profile_store()
    legacy_url = "http://127.0.0.1:8036/assistant/v1"
    store.update_named(PROFILE_NAME, {
        "base_url": legacy_url, "config_base_url": legacy_url, "api_key": "TEST-existing-key",
    })
    assert run_assistant("configure")["task_bindings"] == ASSISTANT_BINDINGS
    active_url = f"{profile_url}/{quote(PROFILE_NAME, safe='')}/activate"
    assert client.post(f"{profile_url}/TEST-teacher/activate").status_code == 200
    with pytest.raises(RuntimeError, match="模型通道已被修改"):
        run_assistant("restore")
    assert client.get(profile_url).json()["active_profile_name"] == "TEST-teacher"
    assert client.post(active_url).status_code == 200
    assert run_assistant("restore") == {"active_profile_name": "TEST-teacher", "task_bindings": original}
    accounts = {row["name"]: row for row in store.load()}
    assert accounts[PROFILE_NAME]["base_url"] == legacy_url
    assert accounts[PROFILE_NAME]["api_key"] == "TEST-existing-key"
    assert accounts["TEST-teacher"]["api_key"] == "TEST-teacher-key"


def test_scan_failure_can_be_retried_without_half_published_state(
    api_e2e,
    monkeypatch,
    assistant_app_url,
    capsys,
) -> None:
    import json
    from contextlib import closing
    from threading import Event

    from tools import assistant_tasks, start_service

    app_url, port = assistant_app_url
    assert start_service._healthy(port)
    def run_assistant(*args):
        capsys.readouterr()
        assert assistant_tasks.main(["--app-url", app_url, *args]) == 0
        return json.loads(capsys.readouterr().out)

    config = api_e2e.config_payload()
    for index, kind, forms in [(2, "choice", ["B"]), (3, "fill_blank", ["x=1", "1=x"]),
                               (4, "fill_blank", ["x=1", "1=x"])]:
        rubric = config["rubric"]["questions"][index]
        rubric["question_type"] = kind
        rubric["parts"][0]["response_mode"] = "exact_objective"
        if kind == "choice":
            rubric["option_labels"] = ["A", "B", "C", "D"]
        answer = config["answer_key"]["questions"][index]
        answer.update(canonical_answer=forms[0], accepted_forms=forms, _manual_accepted_forms=True)
        answer["parts"][0].update(answer=forms[0], accepted_forms=forms)
    monkeypatch.setattr(api_e2e, "config_payload", lambda: config)
    prepared_session_id = api_e2e.create_configured_session()
    session_url = f"/api/sessions/{prepared_session_id}"

    api_e2e.controls.scan_failures_remaining = 1
    failed = api_e2e.client.post(
        f"/api/sessions/{prepared_session_id}/scan/analyze",
    )
    assert failed.status_code == 202
    assert failed.json()["payload"]["enhance_images"] is False
    first_job = api_e2e.poll_job(failed.json()["id"], "failed")
    assert first_job["error"] == "synthetic scan failure"
    assert not (
        api_e2e.paths.templates_dir
        / f"session_{prepared_session_id}"
        / "scan_analysis_latest.json"
    ).exists()
    assert list(
        (
            api_e2e.paths.templates_dir
            / f"session_{prepared_session_id}"
        ).glob(".scan_analysis_latest.*.tmp")
    ) == []
    assert api_e2e.paper_statuses(prepared_session_id) == []

    conflicting_choice = api_e2e.client.post(
        f"/api/sessions/{prepared_session_id}/scan/analyze",
        json={"enhance_images": True},
    )
    assert conflicting_choice.status_code == 409
    assert api_e2e.client.get(f"/api/sessions/{prepared_session_id}/grading-workspace").json()["upload_batch"]["enhance_images"] is False

    retried = api_e2e.client.post(
        f"/api/sessions/{prepared_session_id}/scan/analyze",
        json={"enhance_images": False},
    )
    assert retried.status_code == 202
    second_job = api_e2e.poll_job(retried.json()["id"], "succeeded")
    assert second_job["result"]["summary"] == {
        "auto_matched": 2,
        "issues": 0,
        "absent_candidates": 0,
        "total_pages": 4,
    }
    assert api_e2e.client.get(session_url).json()["grading_state"] is None

    settings_before = api_e2e.client.get("/api/model-profiles").json()
    # Synthetic archived rows exercise compatibility without a retired model protocol.
    paper, next_paper = _archived_papers(api_e2e, prepared_session_id)
    _save_archived(api_e2e, prepared_session_id, paper)
    center = api_e2e.client.get(session_url + "/results-center").json()
    assert (center["summary"]["complete_student_count"], center["summary"]["student_count"]) == (1, 2)
    assert api_e2e.client.get(session_url).json()["grading_state"] == "partial"
    overview_url = f"/api/workbench/overview?session_id={prepared_session_id}"
    partial = api_e2e.client.get(overview_url).json()
    assert partial["current_session"]["grading_state"] == "partial"
    assert (partial["progress"]["graded_papers"], partial["progress"]["matched_papers"]) == (1, 2)
    reviewed = api_e2e.client.get(session_url + "/review/questions/Q1/items", params={
        "student_id": paper["student_id"], "scope": "all",
    }).json()["items"][0]
    [saved_step] = reviewed["metadata"]["step_assessments"]
    assert saved_step["brief"] == "算式有误"
    assert saved_step["evidence_box"] == {
        "page": "front", "x": 0.12, "y": 0.12, "w": 0.26, "h": 0.16,
    }
    assert api_e2e.client.get(reviewed["media"]["crop_layout_url"]).status_code == 200

    _save_archived(api_e2e, prepared_session_id, next_paper, review=True)
    assert api_e2e.client.get(session_url).json()["grading_state"] == "review_required"
    [pending] = api_e2e.client.get(session_url + "/review/questions/Q3/items", params={
        "student_id": next_paper["student_id"], "scope": "ai_review",
    }).json()["items"]
    confirmed = api_e2e.client.post(session_url + "/review/questions/Q3/confirm", json={"items": [{
        "result_id": pending["result_id"], "detail_id": pending["detail_id"], "score_awarded": 17,
    }]})
    assert confirmed.status_code == 200, confirmed.json()

    # The committed teacher score and empty review queue must survive a fresh
    # first read. A later out-of-band change must invalidate the saved page.
    landing_url = f"/api/workbench/initial?session_id={prepared_session_id}&landing=true"
    saved = api_e2e.client.get(landing_url)
    assert saved.headers.get("x-exam-publication") == "1"
    overview = saved.json()["home"]["overview"]
    assert overview["current_session"]["grading_state"] == "completed"
    assert overview["review"]["item_count"] == 0
    assert api_e2e.client.get("/api/sessions").json() == saved.json()["home"]["sessions"]

    workspace = api_e2e.client.get(session_url + "/grading-workspace").json()
    batch_id = workspace["upload_batch"]["batch_id"]
    assert workspace["grading_job"] is None and workspace["grading_run"] is None
    db = api_e2e.db
    first_result = db.results.get_student_result_for_retry(prepared_session_id, paper["student_id"])
    assert first_result["raw_json"]["assistant_scan_batch_id"] == batch_id
    # Results saved by the old assistant carry a task ID and original page paths.
    with closing(db._connect()) as conn, conn:
        conn.execute("UPDATE session_results SET raw_json = json_remove(raw_json, '$.assistant_scan_batch_id') "
                     "WHERE session_id = ?", (prepared_session_id,))
    detail = api_e2e.client.get(session_url).json()
    assert (detail["status"], detail["grading_state"]) == ("created", "completed")
    [listed] = api_e2e.client.get("/api/sessions").json()["items"]
    assert listed["grading_state"] == "completed"
    finished = api_e2e.client.get(overview_url).json()
    assert finished["current_session"]["grading_state"] == "completed" and finished["review"]["item_count"] == 0
    initial_url = f"/api/workbench/initial?session_id={prepared_session_id}"
    initial = api_e2e.client.get(initial_url)
    assert initial.status_code == 200 and initial.headers["cache-control"] == "no-store"
    assert initial.json()["results"] == api_e2e.client.get(session_url + "/results-center").json()
    assert initial.json()["home"]["sessions"]["items"] == [listed]
    landing = api_e2e.client.get(initial_url + "&landing=true").json()
    assert landing["results"] is None and "findings" not in landing["home"]
    assert landing["home"]["sessions"]["items"] == [listed]
    for field in ("current_session", "progress", "review", "anomalies", "personal_reports", "recent_sessions"):
        assert landing["home"]["overview"][field] == finished[field]

    db.papers.update_exam_paper_status(first_result["paper_id"], "failed", "TEST synthetic paper failure")
    assert api_e2e.client.get(session_url).json()["grading_state"] == "partial"
    invalidated = api_e2e.client.get(landing_url)
    assert "x-exam-publication" not in invalidated.headers
    assert invalidated.json()["home"]["overview"]["current_session"]["grading_state"] == "partial"
    after_failure = api_e2e.client.get(initial_url).json()
    assert after_failure["home"]["overview"]["current_session"]["grading_state"] == "partial"
    assert after_failure["results"] is None and "findings" not in after_failure["home"]
    db.papers.update_exam_paper_status(first_result["paper_id"], "graded", None)
    with closing(db._connect()) as conn, conn:
        conn.execute("UPDATE session_details SET question_id = 'TEST-unscored' WHERE id = ?", (reviewed["detail_id"],))
    assert api_e2e.client.get(session_url).json()["grading_state"] == "partial"
    with closing(db._connect()) as conn, conn:
        conn.execute("UPDATE session_details SET question_id = 'Q1' WHERE id = ?", (reviewed["detail_id"],))
        conn.execute("UPDATE grading_sessions SET status = 'completed' WHERE id = ? AND status = 'created'",
                     (prepared_session_id,))
    assert api_e2e.client.get(session_url).json()["grading_state"] == "completed"

    uploads_url = session_url + "/scan-uploads"
    candidate = api_e2e.client.post(uploads_url + "/replacement").json()
    assert api_e2e.client.get(session_url).json()["grading_state"] == "created"
    cancelled = api_e2e.client.post(uploads_url + "/replacement/cancel",
                                   params={"expected_batch_id": candidate["batch_id"]})
    assert cancelled.status_code == 200
    assert api_e2e.client.get(session_url).json()["grading_state"] == "completed"

    started, release = Event(), Event()

    def fail_regular_grading(_context):
        started.set()
        assert release.wait(10)
        raise RuntimeError("synthetic ordinary grading failure")

    _verify_formal(api_e2e, monkeypatch, run_assistant)
    monkeypatch.setitem(api_e2e.manager._handlers, "grading_run", fail_regular_grading)
    preflight = api_e2e.client.get(session_url + "/scan/preflight").json()
    regular = api_e2e.client.post(session_url + "/grading/run", json={
        "grading_mode": "ai", "upload_revision": workspace["upload_batch"]["revision"],
        "decision_revision": preflight["revision"], "confirm_pending_issues": False,
    })
    assert regular.status_code == 202, regular.json()
    try:
        assert started.wait(5)
        assert api_e2e.client.get(session_url).json()["grading_state"] == "starting"
    finally:
        release.set()
    api_e2e.poll_job(regular.json()["id"], "failed")
    assert api_e2e.client.get(session_url).json()["grading_state"] == "failed"

    new_batch = api_e2e.client.post(uploads_url + "/new-batch").json()
    assert new_batch["batch_id"] != batch_id
    assert api_e2e.client.get(session_url).json()["grading_state"] == "created"
    api_e2e.upload_scans(prepared_session_id)
    api_e2e.scan(prepared_session_id)
    assert api_e2e.client.get(session_url).json()["grading_state"] == "created"
    assert api_e2e.controls.fake_llm_calls == []
    assert api_e2e.client.get("/api/model-profiles").json() == settings_before
    _verify_assistant_routing(api_e2e.client, run_assistant)


def test_partial_grading_uses_completed_semantics_and_failed_only_recovery(
    api_e2e, monkeypatch,
) -> None:
    from collections import Counter
    from copy import deepcopy
    import json
    import threading
    from tests.api_e2e.harness import FakeLLM

    config = api_e2e.config_payload()
    for index in (1, 2):
        rubric = config["rubric"]["questions"][index - 1]
        answer = config["answer_key"]["questions"][index - 1]
        first_part = rubric["parts"][0]
        first_part.update(part_id=f"Q{index}(P1)", part_score=8)
        first_part["steps"][0]["step_score"] = 8
        second_part = deepcopy(first_part)
        second_part.update(part_id=f"Q{index}(P2)", part_score=9)
        second_part["steps"][0]["step_score"] = 9
        rubric["parts"] = [first_part, second_part]
        first_answer = answer["parts"][0]
        answer["parts"] = [{**first_answer, "part_id": part["part_id"]} for part in rubric["parts"]]
    monkeypatch.setattr(api_e2e, "config_payload", lambda: config)
    sid = api_e2e.create_configured_session()
    client = api_e2e.client
    base = f"/api/sessions/{sid}"
    api_e2e.scan(sid)

    phase = "initial"
    first_retry_reply = threading.Event()
    release = threading.Event()
    reply = FakeLLM.json_from_images_once

    def reply_with_partial_results(self, prompt, images, **kwargs):
        result = reply(self, prompt, images, **kwargs)
        question_id = result.get("question_id")
        if question_id not in ("Q1", "Q2"):
            return result
        item = result["items"][0]
        if item["student_id"] == 2 and phase == "continue" and question_id == "Q2":
            raise OSError("synthetic Q2 continuation failed")
        manifest = json.JSONDecoder().raw_decode(
            kwargs["dynamic_prompt"].split("【本批次清单 (BATCH_MANIFEST_JSON)】：\n", 1)[1]
        )[0]
        targets = manifest["items"][0]["target_detail_question_ids"]
        item["grading_details"] = [
            {**item["grading_details"][0], "question_id": target,
             "score_awarded": 3 if phase == "initial" else 6,
             "observed_answer": f"synthetic {phase} {target}"}
            for target in targets
        ]
        if phase == "initial" and item["student_id"] == 2:
            item["grading_details"][-1]["score_awarded"] = 99
        if phase == "pause" and question_id == "Q1":
            first_retry_reply.set()
            assert release.wait(10)
        return result

    monkeypatch.setattr(FakeLLM, "json_from_images_once", reply_with_partial_results)
    original_init = FakeLLM.__init__

    def single_worker_model(self, controls):
        original_init(self, controls)
        self.settings.grading_model = "TEST-partial-grading"
        self.settings.policy_profile = {
            "request_speed_mode": "custom", "max_concurrent_requests": 1, "requests_per_minute": 10000,
        }

    monkeypatch.setattr(FakeLLM, "__init__", single_worker_model)
    monkeypatch.setattr("backend.scan_grading.config_fingerprint.resolve_profile_for_task",
                        lambda *_: {"grading_model": "TEST-partial-grading"})
    first = api_e2e.grade(sid)
    assert first["result"]["state"] == "completed"
    assert first["result"]["outcome"] == "partial"
    assert first["result"]["remaining"]["incomplete"] == 1
    db = api_e2e.db
    initial = db.results.get_student_result_for_retry(sid, 2)
    rows = {row["question_id"]: row for row in initial["details"]}
    assert rows["Q1(P1)"]["score_awarded"] == rows["Q2(P1)"]["score_awarded"] == 3
    assert "Q1(P2)" not in rows and "Q2(P2)" not in rows
    # Simulate scores saved with supported historical question IDs.
    replaced_old_id = "Q1(1)"
    locked_old_id = "Q2(1)"
    locked_question_id = "Q2(P1)"
    with db._connect() as conn:
        raw = initial["raw_json"]
        for current_id, old_id in (("Q1(P1)", replaced_old_id), (locked_question_id, locked_old_id)):
            raw["detail_metadata"][old_id] = raw["detail_metadata"].pop(current_id)
            conn.execute("UPDATE session_details SET question_id = ? WHERE id = ?", (old_id, rows[current_id]["detail_id"]))
        for issue in raw["hybrid_batch_fallback"]["items"]:
            if issue["question_id"] == "Q1":
                issue["target_detail_question_ids"] = ["Q1(2)"]
        conn.execute("UPDATE session_results SET raw_json = ? WHERE id = ?", (json.dumps(raw), initial["result_id"]))

    locked_detail_id = rows[locked_question_id]["detail_id"]
    confirmed = client.post(base + f"/review/questions/{locked_question_id}/confirm", json={"items": [{
        "result_id": initial["result_id"], "detail_id": locked_detail_id, "score_awarded": 5,
        "deduction_reason": "synthetic teacher final",
        "step_scores": [{"part_id": locked_question_id, "step_id": "S1", "score_awarded": 5,
                         "teacher_note": "synthetic teacher step"}],
    }]})
    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json()["updated_details"] == 1
    batch_id = client.get(base + "/grading-workspace").json()["upload_batch"]["batch_id"]
    locks = db.reviews.list_teacher_score_locks(sid, batch_id)
    assert [(lock["question_id"], lock["score_awarded"]) for lock in locks] == [(locked_question_id, 5)]
    reviewed = db.results.get_student_result_for_retry(sid, 2)
    teacher_reviews = reviewed["raw_json"]["teacher_reviews"]
    assert teacher_reviews[locked_old_id]["steps"][0]["score_awarded"] == 5
    data_root = api_e2e.paths.data_root
    old_root = Path(data_root.anchor) / "TEST-previous-installation" / "user_data"
    with db._connect() as conn:
        paper = conn.execute("SELECT front_image, back_image FROM exam_papers WHERE id = ?",
                             (reviewed["paper_id"],)).fetchone()
        conn.execute("UPDATE exam_papers SET front_image = ?, back_image = ? WHERE id = ?", (
            *(str(old_root / Path(image).relative_to(data_root)) for image in paper), reviewed["paper_id"],
        ))
    before_ids = api_e2e.result_ids(sid)
    before_calls = Counter(api_e2e.controls.fake_llm_calls)
    first_run = client.get(base + "/grading-workspace").json()["grading_run"]
    phase = "pause"
    retry = client.post(base + f"/grading/runs/{first_run['run_id']}/retry-failed")
    assert retry.status_code == 202, retry.text
    try:
        assert first_retry_reply.wait(10)
        retry_run = client.get(base + "/grading-workspace").json()["grading_run"]
        paused = client.post(base + f"/grading/runs/{retry_run['run_id']}/pause")
        assert paused.status_code == 200, paused.text
    finally:
        release.set()
    pause_job = api_e2e.poll_job(retry.json()["id"], "succeeded", timeout=15)
    assert pause_job["result"]["state"] == "paused"
    saved = db.results.get_student_result_for_retry(sid, 2)
    saved_rows = {row["question_id"]: row for row in saved["details"]}
    assert saved["student_score"] == 65.0
    assert saved_rows["Q1(P1)"]["score_awarded"] == 6
    assert saved_rows["Q1(P2)"]["score_awarded"] == 6
    metadata = saved["raw_json"]["detail_metadata"]
    assert replaced_old_id not in saved_rows and replaced_old_id not in metadata
    assert locked_question_id not in saved_rows and locked_question_id not in metadata
    assert saved_rows[locked_old_id]["detail_id"] == locked_detail_id
    assert saved_rows[locked_old_id]["score_awarded"] == 5
    assert saved_rows[locked_old_id]["ai_score_awarded"] == 3
    assert metadata[locked_old_id] == reviewed["raw_json"]["detail_metadata"][locked_old_id]
    assert saved["raw_json"]["teacher_reviews"] == teacher_reviews
    assert saved["raw_json"]["deferred_question_ids"] == ["Q2(P1)", "Q2(P2)"]
    assert [issue["question_id"] for issue in saved["raw_json"]["hybrid_batch_fallback"]["items"]] == ["Q2"]
    assert db.reviews.list_teacher_score_locks(sid, batch_id) == locks

    phase = "continue"
    resumed = client.post(base + f"/grading/runs/{retry_run['run_id']}/resume")
    assert resumed.status_code == 202, resumed.text
    continued = api_e2e.poll_job(resumed.json()["id"], "succeeded", timeout=15)
    assert continued["result"]["outcome"] == "partial"
    after = db.results.get_student_result_for_retry(sid, 2)
    assert after["student_score"] == 65.0
    assert after["details"] == saved["details"]
    assert after["raw_json"]["detail_metadata"] == saved["raw_json"]["detail_metadata"]
    assert after["raw_json"]["teacher_reviews"] == teacher_reviews
    assert "deferred_question_ids" not in after["raw_json"]

    phase = "recover"
    recovered = api_e2e.grade(sid, failed_only=True)
    assert recovered["result"]["state"] == "completed"
    assert recovered["result"]["summary"]["graded"] == 1
    assert recovered["result"]["remaining"]["incomplete"] == 0
    assert api_e2e.result_ids(sid) == before_ids
    final = db.results.get_student_result_for_retry(sid, 2)
    final_rows = {row["question_id"]: row for row in final["details"]}
    assert final["student_score"] == 71.0
    assert {qid: row["score_awarded"] for qid, row in final_rows.items()} == {
        "Q1(P1)": 6, "Q1(P2)": 6, locked_old_id: 5, "Q2(P2)": 6,
        "Q3": 12, "Q4": 12, "Q5": 11, "Q6": 13,
    }
    assert final_rows[locked_old_id]["detail_id"] == locked_detail_id
    assert final_rows[locked_old_id]["ai_score_awarded"] == 6
    assert final["raw_json"]["teacher_reviews"] == teacher_reviews
    final_metadata = final["raw_json"]["detail_metadata"]
    assert locked_question_id not in final_metadata
    assert final_metadata[locked_old_id]["question_id"] == locked_old_id
    assert final_metadata[locked_old_id]["observed_answer"] == f"synthetic recover {locked_question_id}"
    assert db.reviews.list_teacher_score_locks(sid, batch_id) == locks
    assert Counter(api_e2e.controls.fake_llm_calls) - before_calls == Counter(
        {f"grading:{sid}:2:Q1": 1, f"grading:{sid}:2:Q2": 2})


def test_restart_marks_inflight_jobs_failed_and_preserves_terminal(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ops_factory_calls = 0

    def fail_if_ops_service_is_created():
        nonlocal ops_factory_calls
        ops_factory_calls += 1
        raise AssertionError("restart test must not create a root-bound ops service")

    monkeypatch.setattr(
        dependencies,
        "create_ops_write_service",
        fail_if_ops_service_is_created,
    )
    store = JobStore(tmp_path / "restart.db")
    queued = store.create_job("scan_analysis", {"session_id": 1})
    running = store.create_job("grading_run", {"session_id": 1})
    succeeded = store.create_job("report_export", {"session_id": 1})
    assert store.mark_running(running.id) is True
    store.finish(succeeded.id, "succeeded", result={"session_id": 1})
    assert store.get_jobs([running.id, succeeded.id])[running.id].status == "running"

    restarted = JobManager(
        JobStore(store.db_path),
        max_workers=1,
        cleanup_interrupted=True,
    )
    try:
        app = create_app()
        app.dependency_overrides[get_job_manager] = lambda: restarted
        app.dependency_overrides[get_ops_write_service] = lambda: SimpleNamespace()
        with TestClient(app) as client:
            queued_response = client.get(f"/api/jobs/{queued.id}")
            running_response = client.get(f"/api/jobs/{running.id}")
            succeeded_response = client.get(f"/api/jobs/{succeeded.id}")
            batch = client.post("/api/jobs/status-batch", json={
                "ids": [succeeded.id, running.id, succeeded.id, queued.id, 999999],
            })

        assert queued_response.status_code == 200
        assert running_response.status_code == 200
        assert succeeded_response.status_code == 200
        assert queued_response.json()["status"] == "failed"
        assert running_response.json()["status"] == "failed"
        assert succeeded_response.json()["status"] == "succeeded"
        assert batch.status_code == 200
        assert batch.json()["items"] == [
            {"id": succeeded.id, "found": True, "job": succeeded_response.json()},
            {"id": running.id, "found": True, "job": running_response.json()},
            {"id": queued.id, "found": True, "job": queued_response.json()},
            {"id": 999999, "found": False, "job": None},
        ]

        stored_running = restarted.get(running.id)
        assert stored_running is not None
        assert stored_running.error == "interrupted by process restart"
        for response in (queued_response, running_response):
            assert response.json()["error"] == stored_running.error
        assert ops_factory_calls == 0
    finally:
        restarted.shutdown()


def test_zhixue_score_import_writes_teacher_final_scores_and_combined_groups(
    api_e2e,
) -> None:
    from io import BytesIO
    import json
    import sqlite3
    from openpyxl import Workbook
    from backend.repositories.students import StudentRecord

    client = api_e2e.client
    # A duplicate in a later batch must leave both the roster and its
    # revision intact before student matching and final-score import.
    original = api_e2e.db.students.student_roster_snapshot()
    extra = [StudentRecord(f"TEST-{i:04d}", "Synthetic Student") for i in range(10)]
    with pytest.raises(sqlite3.IntegrityError):
        api_e2e.db.students.upsert_students_if_revision([*extra, extra[0]], expected_revision=original[1])
    assert api_e2e.db.students.student_roster_snapshot() == original
    # A third student is needed for the three combined-score cases
    # (full, zero and intermediate); put the roster into class 1 so the
    # workbook title's 「1班」 hint participates in matching.
    api_e2e.db.students.upsert_students(
        [
            StudentRecord("SYN-001", "Synthetic Student A", "1"),
            StudentRecord("SYN-002", "Synthetic Student B", "1"),
            StudentRecord("SYN-003", "Synthetic Student C", "1"),
        ]
    )
    created = client.post(
        "/api/sessions",
        json={
            "name": "Synthetic Zhixue Import Exam",
            "rubric_path": str(api_e2e.paths.bootstrap_rubric),
            "answer_key_path": str(api_e2e.paths.bootstrap_answer),
            "kind": "zhixue_import",
            "exam_date": "2026-07-01",
        },
    )
    assert created.status_code == 201, created.json()
    session_id = int(created.json()["id"])
    assert created.json()["kind"] == "zhixue_import"
    assert created.json()["exam_date"] == "2026-07-01"

    # 17+17+18+16+16+16 = 100. Q3 stays multi-part so the workbook's
    # single 「3」 total column forces the grade-wide 「whole」 decision.
    # The 「4-6」 group contains one choice item and two fill-blank items.
    payload = api_e2e.config_payload()
    q3 = payload["rubric"]["questions"][2]
    q3["max_score"] = 18
    q3["parts"] = [
        {
            "part_id": "Q3-1",
            "part_score": 9,
            "response_mode": "short_answer_points",
            "visual_requirements": [],
            "steps": [
                {
                    "step_id": "S1",
                    "step_score": 9,
                    "core_goal": "synthetic answer",
                    "required_elements": ["synthetic evidence"],
                    "allow_alternative_methods": True,
                }
            ],
        },
        {
            "part_id": "Q3-2",
            "part_score": 9,
            "response_mode": "short_answer_points",
            "visual_requirements": [],
            "steps": [
                {
                    "step_id": "S1",
                    "step_score": 9,
                    "core_goal": "synthetic answer",
                    "required_elements": ["synthetic evidence"],
                    "allow_alternative_methods": True,
                }
            ],
        },
    ]
    answer_q3 = payload["answer_key"]["questions"][2]
    answer_q3["parts"] = [
        {
            "part_id": "Q3-1",
            "answer": "synthetic answer Q3",
            "accepted_forms": [],
            "analysis": "synthetic analysis",
            "step_milestones": ["synthetic evidence"],
        },
        {
            "part_id": "Q3-2",
            "answer": "synthetic answer Q3",
            "accepted_forms": [],
            "analysis": "synthetic analysis",
            "step_milestones": ["synthetic evidence"],
        },
    ]
    for question in payload["rubric"]["questions"][3:]:
        question["question_type"] = "fill_blank"
        question["max_score"] = 16
        question["parts"][0]["part_score"] = 16
        question["parts"][0]["steps"][0]["step_score"] = 16
    payload['rubric']['questions'][3]['question_type'] = 'choice'
    payload['answer_key']['questions'][3]['canonical_answer'] = 'B'
    configured = client.put(f"/api/sessions/{session_id}/config", json=payload)
    assert configured.status_code == 200, configured.json()
    saved = configured.json()
    assert [question["max_score"] for question in saved["rubric"]["questions"]] == [17, 17, 18, 16, 16, 16]
    assert [part["part_score"] for part in saved["rubric"]["questions"][2]["parts"]] == [9, 9]
    assert client.get(f"/api/sessions/{session_id}/config").json() == saved
    binding = api_e2e.db.sessions.get_grading_session(session_id)
    config_dir = Path(binding["rubric_path"]).parent
    files_before_invalid_save = set(config_dir.glob("*.json"))
    invalid = json.loads(json.dumps(payload))
    invalid["rubric"]["questions"][0]["parts"][0]["steps"][0]["step_score"] = 16
    rejected = client.put(f"/api/sessions/{session_id}/config", json=invalid)
    assert rejected.status_code == 422
    assert api_e2e.db.sessions.get_grading_session(session_id) == binding
    assert set(config_dir.glob("*.json")) == files_before_invalid_save
    assert client.get(f"/api/sessions/{session_id}/config").json() == saved

    def build_scores_workbook(student_b_q1: float = 17) -> bytes:
        workbook = Workbook()
        sheet = workbook.active
        sheet.title = "小题得分明细"
        sheet.append(["【测试】八年级1班数学学生小题得分明细"])
        sheet.append(
            ["姓名", "客观分", "主观分", "总分", "1", "2", "3", "4-6"]
        )
        student_b_total = 32.5 + float(student_b_q1)
        sheet.append(
            ["Synthetic Student A", 0, 100, 100, 17, 17, 18, 48]
        )
        sheet.append(
            [
                "Synthetic Student B",
                0,
                student_b_total,
                student_b_total,
                student_b_q1,
                15.5,
                17,
                0,
            ]
        )
        sheet.append(["Synthetic Student C", 0, 71, 71, 15, 14, 12, 30])
        buffer = BytesIO()
        workbook.save(buffer)
        workbook.close()
        return buffer.getvalue()

    upload = client.post(
        f"/api/sessions/{session_id}/score-import/uploads",
        content=build_scores_workbook(),
        headers={"x-upload-filename": "scores.xlsx"},
    )
    assert upload.status_code == 201, upload.json()
    upload_id = upload.json()["upload_id"]

    preview = client.post(
        f"/api/sessions/{session_id}/score-import/preview",
        json={"upload_ids": [upload_id]},
    )
    assert preview.status_code == 200, preview.json()
    plan = preview.json()
    assert [
        issue for issue in plan["issues"] if issue["level"] == "block"
    ] == []
    plan_by_question = {
        question["question_id"]: question
        for question in plan["questions"]
    }
    assert plan_by_question["Q3"]["choice"] == "whole"
    assert plan_by_question["Q4"]["choice"] == "combined"
    group = plan["groups"][0]
    assert group["group_id"] == "G4-6"
    assert group["question_ids"] == ["Q4", "Q5", "Q6"]
    assert group["max_score"] == 48.0
    assert group["observed_max"] == 48.0
    assert group["counts"] == {
        "full": 1,
        "zero": 1,
        "intermediate": 1,
        "derived": 0,
    }
    assert plan["students"]["matched"] == 3

    confirmed = client.post(
        f"/api/sessions/{session_id}/score-import/confirm",
        json={
            "upload_ids": [upload_id],
            "preview_revision": plan["preview_revision"],
            "replace_existing": False,
        },
    )
    assert confirmed.status_code == 200, confirmed.json()

    assert api_e2e.result_scores(session_id) == {
        "SYN-001": 100.0,
        "SYN-002": 49.5,
        "SYN-003": 71.0,
    }
    details = api_e2e.result_details(session_id)
    assert [question_id for question_id, _ in details["SYN-003"]] == [
        "Q1",
        "Q2",
        "Q3",
    ]
    assert dict(details["SYN-001"])["Q4"] == 16.0
    assert dict(details["SYN-002"])["Q4"] == 0.0

    with api_e2e.db._connect() as connection:
        raw_payloads = {
            str(row["student_code"]): json.loads(row["raw_json"])
            for row in connection.execute(
                "SELECT s.student_code, sr.raw_json FROM session_results sr "
                "JOIN students s ON s.id = sr.student_id "
                "WHERE sr.session_id = ?",
                (session_id,),
            )
        }
        lock_keys = {
            (str(row["student_code"]), str(row["question_id"]))
            for row in connection.execute(
                "SELECT s.student_code, l.question_id "
                "FROM teacher_score_locks l "
                "JOIN students s ON s.id = l.student_id "
                "WHERE l.session_id = ?",
                (session_id,),
            )
        }
        student_ids = {
            str(row["student_code"]): int(row["id"])
            for row in connection.execute(
                "SELECT id, student_code FROM students"
            )
        }
    combined = raw_payloads["SYN-003"].get("combined_scores")
    assert combined is not None
    assert combined["G4-6"]["score"] == 30.0
    assert combined["G4-6"]["max_score"] == 48.0
    assert "combined_scores" not in raw_payloads["SYN-001"]
    # Extreme students keep member details and teacher locks; the
    # intermediate student carries only the combined group score.
    assert ("SYN-001", "Q4") in lock_keys
    assert ("SYN-002", "Q5") in lock_keys
    assert ("SYN-003", "Q4") not in lock_keys
    assert raw_payloads["SYN-003"]["grading_completeness"]["status"] == (
        "complete"
    )

    center = client.get(f"/api/sessions/{session_id}/results-center")
    assert center.status_code == 200
    center_body = center.json()
    initial = client.get(f"/api/workbench/initial?session_id={session_id}").json()
    assert initial["results"] == center_body
    assert "findings" not in initial["home"]
    center_scores = {
        student["student_code"]: student["current_score"]
        for student in center_body["students"]
    }
    assert center_scores == {
        "SYN-001": 100.0,
        "SYN-002": 49.5,
        "SYN-003": 71.0,
    }
    student_c = next(
        student
        for student in center_body["students"]
        if student["student_code"] == "SYN-003"
    )
    group_cell = next(
        item
        for item in student_c["items"]
        if item["question_id"] == "4-6"
    )
    assert group_cell["score_awarded"] == 30.0
    assert group_cell["max_score"] == 48.0
    assert group_cell["combined_group"] is True
    assert group_cell["combined_group_members"] == ["Q4", "Q5", "Q6"]
    assert center_body["summary"]["max_score"] == 100
    assert {s["max_score"] for s in center_body["students"]} == {100}
    assert all(
        item["question_id"] not in {"Q4", "Q5", "Q6"}
        for item in student_c["items"]
    )
    student_a = next(
        student
        for student in center_body["students"]
        if student["student_code"] == "SYN-001"
    )
    assert {"Q4", "Q5", "Q6"} <= {
        item["question_id"] for item in student_a["items"]
    }

    assessment_rows = api_e2e.db.results.get_active_assessment_rows(
        student_ids=list(student_ids.values()),
        session_ids=[session_id],
    )
    member_rows = {
        (str(row["student_code"]), str(row["question_id"]))
        for row in assessment_rows
        if str(row["question_id"]) in {"Q4", "Q5", "Q6"}
    }
    assert ("SYN-001", "Q4") in member_rows
    assert ("SYN-002", "Q4") in member_rows
    assert all(student_code != "SYN-003" for student_code, _ in member_rows)
    assert {str(row["exam_created_at"]) for row in assessment_rows} == {
        "2026-07-01 08:00:00"
    }

    from question_bank.database.schema import connect
    from question_bank.services.source_question_link_service import SourceQuestionLinkService
    from question_bank.taxonomy.curriculum_catalog import curriculum_volume

    volume = "bnu24-math-g8-lower"
    target = curriculum_volume(volume_id=volume)["chapters"][0]["sections"][0]["knowledge_points"][0]["id"]
    assert client.patch(f"/api/sessions/{session_id}", json={"curriculum_volume_id": volume}).status_code == 200
    with connect(api_e2e.paths.qb_db_path) as bank:
        bank.execute("INSERT INTO papers(id,title,import_status) VALUES (101,'Synthetic import paper','ready')")
        bank.execute("INSERT INTO questions(id,paper_id,question_number,question_type,question_text) "
                     "VALUES (101,101,'4','选择题','Synthetic imported item')")
        bank.execute("INSERT INTO question_tags(question_id,tag_type,tag_value) VALUES (101,'knowledge_point',?)", (target,))
    SourceQuestionLinkService(api_e2e.paths.qb_db_path).confirm_link(
        grading_session_id=session_id, source_question_id="Q4", bank_question_id=101, link_method="teacher")
    diagnosis = client.post("/api/training/diagnosis", json={
        "scope": {"mode": "selected", "student_ids": [str(student_ids["SYN-002"])], "use_historical_fallback": False},
        "exam_scope": {"mode": "semester", "curriculum_volume_id": volume},
        "include_student_detail": False,
    })
    assert diagnosis.status_code == 200, diagnosis.text
    [student_b] = diagnosis.json()["students"]
    [source] = [reference for point in student_b["weak_points"] for reference in point["source_question_refs"]
                if reference["bank_question_id"] == 101]
    assert (source["question_id"], source["combined_group_id"], source["question_score_awarded"],
            source["question_full_score"]) == ("Q4", "G4-6", 0.0, 16.0)

    # Originals and unscored evidence share this import lifecycle, while the
    # existing final-score assertions continue to guard formal results.
    import fitz
    from functools import partial
    from types import SimpleNamespace
    from unittest.mock import patch
    from backend.llm.diagnostics import JsonlDiagnosticJournal
    from backend.llm.gateway import LLMGateway
    from backend.llm.llm_client import LLMClient, LLMSettings
    from backend.llm.transport import LLMProtocolAdapter
    from backend.score_import.cards import iter_filename_metadata
    from backend.score_import.context import score_import_dir
    from backend.score_import.diagnosis import diagnosis_plan, load_exam
    from backend.score_import.diagnosis_repository import ImportDiagnosisRepository, DiagnosisConflict
    from backend.jobs.import_diagnosis import run_import_diagnosis
    from backend.score_import.evidence import attach_import_diagnoses
    from backend.scan_grading.objective_batch_recognition_service import ObjectiveBatchRecognitionClient

    paper = fitz.open()
    for page_number in range(3):
        page = paper.new_page(width=200, height=200)
        page.insert_text((20, 30), f'SYNTHETIC CARD {page_number + 1}')
    card_bytes = paper.tobytes()
    paper.close()

    hints = iter_filename_metadata(
        [{'filename': '【甲 乙】A-2（１）.png'}, {'filename': '甲 乙.pdf'},
         {'filename': 'A-12_乙.pdf'}, {'filename': r'folder\甲(2).tiff', 'page_number': 2}],
        [{'id': 1, 'name': '甲', 'student_code': 'A-1'},
         {'id': 2, 'name': '甲 乙', 'student_code': 'A-2'},
         {'id': 3, 'name': '乙', 'student_code': 'A-3'}],
    )
    assert list(hints) == [
        {'card_side': 'front', 'filename_student_id': 2},
        {'card_side': None, 'filename_student_id': None},
        {'card_side': None, 'filename_student_id': 3},
        {'card_side': None, 'filename_student_id': 1},
    ]

    render_card = fitz.Page.get_pixmap

    def fail_second_card(page, *args, **kwargs):
        if page.number == 1:
            raise OSError('synthetic late card failure')
        return render_card(page, *args, **kwargs)

    cards_url = f'/api/sessions/{session_id}/score-import/cards'
    card_headers = {'x-upload-filename': 'SYN-003_Synthetic Student C.pdf'}
    with patch.object(fitz.Page, 'get_pixmap', fail_second_card):
        failed_cards = client.post(cards_url, content=card_bytes, headers=card_headers)
    assert failed_cards.status_code == 422, failed_cards.json()
    assert client.get(cards_url).json()['items'] == []
    assert not list(score_import_dir(api_e2e.paths.data_root, session_id).rglob('*.jpg'))

    with patch.object(ImportDiagnosisRepository, 'add_pages', side_effect=OSError('synthetic card save failure')):
        failed_save = client.post(cards_url, content=card_bytes, headers=card_headers)
    assert failed_save.status_code == 422, failed_save.json()
    assert client.get(cards_url).json()['items'] == []
    assert not list(score_import_dir(api_e2e.paths.data_root, session_id).rglob('*.jpg'))

    card_response = client.post(cards_url, content=card_bytes, headers=card_headers)
    assert card_response.status_code == 200, card_response.json()
    cards = card_response.json()['items']
    assert len(cards) == 3
    assert all(p['card_side'] is None and p['filename_student_id'] == student_ids['SYN-003'] for p in cards)
    repeated_cards = client.post(f'/api/sessions/{session_id}/score-import/cards',
        content=card_bytes, headers={'x-upload-filename': 'renamed-card.pdf'})
    assert [p['id'] for p in repeated_cards.json()['items']] == [p['id'] for p in cards]
    student_c_id = student_ids['SYN-003']
    # Aligned pages reuse regions, but never borrow another page's student.
    # The OCR boundary is synthetic; proposals and persistence use production code.
    ocr_rows = [
        ([[20, 5], [80, 5], [80, 15], [20, 15]], 'SYN-003', .99),
        ([[20, 36], [45, 36], [45, 46], [20, 46]], '3. synthetic', .99),
        ([[20, 160], [45, 160], [45, 170], [20, 170]], '4. synthetic', .99),
    ]
    with patch('backend.document_parsing.local_ocr.get_local_ocr', return_value=lambda image: ocr_rows):
        proposed = client.post(f"/api/sessions/{session_id}/score-import/cards/{cards[0]['id']}/proposal")
        assert proposed.status_code == 200, proposed.json()
        first = proposed.json()
        assert first['student_id'] == student_c_id and first['layout_source_id'] is None
        assert [r['question_id'] for r in first['regions']] == ['Q3', 'Q4']
        saved = client.put(f"/api/sessions/{session_id}/score-import/cards/{cards[0]['id']}", json={
            'revision': cards[0]['revision'], 'student_id': student_c_id, 'regions': first['regions']})
        assert saved.status_code == 200, saved.json()
        cards = saved.json()['items']
    mappings = [{'page_id': p['id'], 'revision': p['revision'], 'regions': first['regions'],
                 'student_id': student_c_id if i == 0 else student_ids['SYN-002']}
                for i, p in enumerate(cards[:2])]
    batch = client.put(f'/api/sessions/{session_id}/score-import/card-mappings', json={'items': mappings})
    assert batch.status_code == 200, batch.json()
    cards = client.get(f'/api/sessions/{session_id}/score-import/cards').json()['items']
    assert [p['student_id'] for p in cards[:2]] == [student_c_id, student_ids['SYN-002']]
    assert cards[0]['regions'] == cards[1]['regions'] == first['regions']
    # A stale second page rolls back the first page, including its revision.
    conflicting = [{'page_id': p['id'], 'revision': p['revision'] - i,
                    'student_id': p['student_id'],
                    'regions': [{**r, 'w': r['w'] - 1} for r in p['regions']]}
                   for i, p in enumerate(cards[:2])]
    conflict = client.put(f'/api/sessions/{session_id}/score-import/card-mappings', json={'items': conflicting})
    assert conflict.status_code == 409
    assert client.get(f'/api/sessions/{session_id}/score-import/cards').json()['items'] == cards
    for i, page in enumerate(cards):
        qids = ['Q3', 'Q4'] if i == 0 else [f'Q{i + 4}']
        mapped = client.put(f"/api/sessions/{session_id}/score-import/cards/{page['id']}", json={
            'revision': page['revision'], 'student_id': student_c_id,
            'regions': [{'question_id': qid, 'x': 0, 'y': 0, 'w': 100, 'h': 100} for qid in qids]})
        assert mapped.status_code == 200, mapped.json()
    repository = ImportDiagnosisRepository(api_e2e.db.db_path)
    # Inject a frozen ingestion snapshot, never a real question bank or model.
    exam = load_exam(api_e2e.db, session_id, api_e2e.paths.data_root, api_e2e.paths.upload_config_dir)
    snapshots = {qid: {'usable': True, 'source_evidence_version_id': f'synthetic-{qid}',
        'evidence': {'parts': [{'part_id': qid, 'evidence_points': [
            {'evidence_point_id': f'{qid}:P1', 'target': 'visible answer', 'depends_on': []}]}]}}
        for qid in ('Q3', 'Q4', 'Q5', 'Q6')}
    frozen = (exam[0], exam[1], snapshots)
    data_root = api_e2e.paths.data_root
    old_root = Path(data_root.anchor) / "TEST-former-installation" / "user_data"
    with api_e2e.db._connect() as connection:
        card_id, image_path = connection.execute(
            "SELECT id, image_path FROM import_answer_pages WHERE id=?",
            (cards[0]["id"],),
        ).fetchone()
        connection.execute(
            "UPDATE import_answer_pages SET image_path=? WHERE id=?",
            (str(old_root / image_path), card_id),
        )
    upload_config = api_e2e.paths.upload_config_dir
    store = api_e2e.manager.store
    api_base = f'/api/sessions/{session_id}/score-import/diagnosis'
    calls = []
    saved_before_diagnosis = api_e2e.result_details(session_id)
    fail_save = None
    disconnect = None
    interrupt_after_return = None
    solution_unavailable = False
    fail_archive = False
    truncated_question = None
    incomplete_reason = 'max_output_tokens'

    class ProcessInterrupted(BaseException):
        pass

    def fake_create(**kwargs):
        assert kwargs['text']['format']['strict'] is True and kwargs['max_output_tokens'] == 64000
        content = kwargs['input'][0]['content']
        prompt = content[0]['text']
        assert content[0]['type'] == 'input_text' and content[1]['type'] == 'input_image'
        assert content[1]['image_url'].startswith('data:image/jpeg;base64,')
        if '只识别有效选项' in prompt:
            qid = json.loads(prompt)['question_id']
            value = {'recognized_answer': 'B', 'answer_state': 'clear', 'evidence': 'visible selected option'}
        elif 'SCORING_CONTEXT_JSON:' not in prompt:
            request = json.loads(prompt)
            qid = request['question']['question_id']
            assert 'max_score' not in prompt
            value = {'answer_state': 'clear', 'recognized_answer': 'synthetic work', 'points': [
                {'evidence_point_id': 'Q3:P1', 'state': 'not_met', 'error_kind': 'independent', 'depends_on': [],
                 'evidence': 'visible incorrect expression', 'page': 1, 'bbox': [1, 1, 20, 20]}]}
        else:
            manifest = json.loads(prompt.split('BATCH_MANIFEST_JSON:\n', 1)[1])
            qid = manifest['target_question_ids'][0]
            value = {'paper_key': manifest['paper_key'], 'student_id': student_c_id, 'answers': [
                {'question_id': qid, 'question_type': 'fill_blank', 'recognized_answer': 'x=2',
                 'raw_answer': 'x=2', 'normalized_answer': 'x=2', 'answer_state': 'clear', 'confidence': 0.99,
                 'need_review': False, 'review_reason': '', 'candidate_readings': [], 'has_discarded_content': False,
                 'answer_evidence': 'visible answer', 'answer_evidence_box': None, 'answer_regions': [],
                 'error_category': None, 'error_summary': None,
                 'score_awarded': 0 if qid == 'Q6' else 16, 'deduction_reason': 'incorrect' if qid == 'Q6' else ''}]}
        calls.append(qid)
        row = repository.diagnosis(session_id, student_c_id, qid)
        assert row['state'] == 'running' and row['job_id']
        if qid == disconnect:
            raise ConnectionError('synthetic connection lost')
        truncated = qid == truncated_question
        return SimpleNamespace(
            status='incomplete' if truncated else 'completed',
            incomplete_details=SimpleNamespace(reason=incomplete_reason) if truncated else None,
            output_text=json.dumps(value),
        )

    fake_sdk = SimpleNamespace(responses=SimpleNamespace(create=fake_create))
    journal = JsonlDiagnosticJournal(data_root / 'logs' / 'TEST-import-diagnosis.jsonl')
    gateways = []

    def make_gateway(**options):
        gateway = LLMGateway(**{**options, 'diagnostic_sink': journal})
        gateways.append(gateway)
        return gateway

    def solution_client():
        if solution_unavailable:
            raise ValueError('active LLM API configuration is missing')
        return LLMClient(LLMSettings('synthetic', 'http://127.0.0.1:1/v1', 'fake', 'fake', 'fake'),
                         gateway_factory=make_gateway)

    def handle_diagnosis(context):
        return run_import_diagnosis(context=context, db_path=api_e2e.db.db_path,
            data_root=data_root, upload_config_dir=upload_config, solution_client_factory=solution_client)

    original_save = repository.save_candidate.__func__

    def save_or_fail(repo, sid, student, qid, *args):
        if qid == interrupt_after_return:
            raise ProcessInterrupted()
        if qid == fail_save:
            raise OSError('synthetic storage failure')
        return original_save(repo, sid, student, qid, *args)

    def start_diagnosis(*, retry=None):
        targets = [] if retry is None else [{'student_id': student_c_id, 'question_id': retry['question_id'], 'revision': retry['revision']}]
        scope = client.post(f'{api_base}/preview', json={'retry_items': targets}).json()
        response = client.post(f'{api_base}/start', json={
            'confirmed': True, 'fingerprint': scope['fingerprint'], 'request_limit': scope['request_count'], 'retry_items': targets})
        assert response.status_code == 200, response.json()
        return response.json()['job_id']

    objective_config = {'enabled': True, 'api_key': 'synthetic', 'base_url': 'http://127.0.0.1:1/v1', 'model': 'fake'}
    from backend.jobs.import_diagnosis import save_diagnosis_response

    def archive_or_fail(*args, **kwargs):
        if fail_archive:
            raise OSError('synthetic archive failure')
        save_diagnosis_response(*args, **kwargs)

    with patch('backend.score_import.diagnosis.load_exam', return_value=frozen), \
         patch('backend.jobs.import_diagnosis.load_exam', return_value=frozen), \
         patch('backend.llm.llm_client._create_openai_client', return_value=fake_sdk), \
         patch('backend.llm.api_profiles.get_objective_api_config', return_value=objective_config), \
         patch('backend.scan_grading.objective_batch_recognition_service.LLMProtocolAdapter',
               partial(LLMProtocolAdapter, client=fake_sdk, gateway_factory=make_gateway, diagnostic_sink_factory=lambda: journal)), \
         patch('backend.jobs.import_diagnosis.save_diagnosis_response', side_effect=archive_or_fail), \
         patch.object(ImportDiagnosisRepository, 'save_candidate', save_or_fail), \
         patch.dict(api_e2e.manager._handlers, {'import_diagnosis': handle_diagnosis}):
        scope = diagnosis_plan(api_e2e.db, session_id, data_root, upload_config)
        assert scope['request_count'] == 4
        fail_save = 'Q6'
        initial_job = start_diagnosis()
        outcome = api_e2e.poll_job(initial_job, 'succeeded', timeout=15)['result']
        assert outcome == {'completed': 3, 'failed': 1, 'unknown_results': 0, 'response_saved': 1,
                           'request_count': 4, 'outcome': 'partial'}
        assert calls == ['Q3', 'Q4', 'Q5', 'Q6']
        assert diagnosis_plan(api_e2e.db, session_id, data_root, upload_config)['request_count'] == 0
        q6 = repository.diagnosis(session_id, student_c_id, 'Q6')
        assert q6['state'] == 'response_saved' and q6['job_id'] == initial_job and q6['candidate'] is None
        assert 'visible incorrect expression' not in json.dumps(outcome)
        fail_save = None
        recovery = {'student_id': student_c_id, 'question_id': 'Q6', 'revision': q6['revision']}
        with patch('backend.score_import.diagnosis.JsonlDiagnosticJournal', side_effect=AssertionError('business receipt must suffice')):
            response = client.post(f'{api_base}/recover', json=recovery)
            assert response.status_code == 200, response.json()
            assert response.json() == {'status': 'recovered', 'request_count': 0}
        assert client.post(f'{api_base}/recover', json=recovery).status_code == 409
        assert repository.diagnosis(session_id, student_c_id, 'Q6')['candidate']['recognized_answer'] == 'x=2'
    assert api_e2e.result_details(session_id) == saved_before_diagnosis
    assert len(calls) == 4
    diagnoses = repository.list(session_id)
    group_check = next(c for c in diagnoses['checks'] if c['scope_id'] == 'G4-6')
    assert (group_check['official_score'], group_check['check_score'], group_check['difference']) == (30, 32, 2)
    choice = repository.diagnosis(session_id, student_c_id, 'Q4')['candidate']
    assert (choice['recognized_answer'], choice['is_correct'], choice['points']) == ('B', True, [])
    assert all(not r['usable'] for r in diagnoses['items'] if r['question_id'] in {'Q4', 'Q5', 'Q6'})
    q6 = next(r for r in diagnoses['items'] if r['question_id'] == 'Q6')
    confirmed_answer = client.post(f'/api/sessions/{session_id}/review/diagnoses/confirm', json={
        'items': [{'student_id': student_c_id, 'question_id': 'Q6', 'revision': q6['revision'],
                   'diagnosis': {'is_correct': True, 'recognized_answer': 'teacher checked'}}]})
    assert confirmed_answer.status_code == 200, confirmed_answer.json()
    stale_confirm = client.post(f'/api/sessions/{session_id}/review/diagnoses/confirm', json={
        'items': [{'student_id': student_c_id, 'question_id': 'Q6', 'revision': q6['revision'],
                   'diagnosis': {'is_correct': False}}]})
    assert stale_confirm.status_code == 409
    check = next(c for c in repository.list(session_id)['checks'] if c['scope_id'] == 'G4-6')
    assert check['check_score'] == 48
    acknowledged = client.post(f'/api/sessions/{session_id}/review/diagnoses/confirm', json={
        'checks': [{'student_id': student_c_id, 'scope_id': 'G4-6', 'revision': check['revision']}]})
    assert acknowledged.status_code == 200
    assert all(r['usable'] for r in repository.list(session_id)['items'])
    observations = attach_import_diagnoses(api_e2e.db.db_path, assessment_rows, session_ids=[session_id])
    member = next(r for r in observations if r['student_id'] == student_c_id and r['question_id'] == 'Q6')
    assert member['score_awarded'] is None and member['student_code'] == 'SYN-003'
    evidence = api_e2e.db.results.get_active_assessment_evidence(
        session_ids=[session_id], student_ids=list(student_ids.values()),
        question_ids=('Q6',), include_assessment_state=False,
    )
    confirmed_evidence = next(row for row in evidence if row['student_id'] == student_c_id)
    assert confirmed_evidence['import_diagnosis']['recognized_answer'] == 'teacher checked'
    assert confirmed_evidence['score_awarded'] is None
    assert confirmed_evidence['diagnosis_evidence_url'] == member['diagnosis_evidence_url']
    assert all('import_diagnosis' not in row for row in evidence if row['student_id'] != student_c_id)
    causes = f'/api/sessions/{session_id}/class-analysis/cause-analysis'
    summary = client.get(causes)
    assert summary.status_code == 200 and summary.headers['cache-control'] == 'no-store'
    assert 'teacher checked' not in summary.text and 'SYN-003' not in summary.text
    assert summary.json()['total'] == 3
    # Imported final scores without process evidence must stay distinct from teacher edits.
    assert summary.json()['coverage'][0]['import_only'] > 0
    assert not summary.json()['coverage'][0].get('total')
    outside = client.get(causes, params={'class_name': 'no-such-class'}).json()
    assert outside['total'] == 0 and not outside['skill'] and not outside['kind']
    request = {'axis': 'missing', 'key': '', 'revision': summary.json()['revision']}
    missing = client.get(causes + '/detail', params=request).json()['missing']
    assert any(item['reason'] == '导入成绩，暂无过程诊断' for item in missing)
    assert all(item['reason'] != '教师仅改总分' for item in missing)
    assert client.get(causes + '/detail', params={**request, 'class_name': 'no-such-class'}).status_code == 409
    assert api_e2e.result_scores(session_id)['SYN-003'] == 71.0

    changed = client.post(
        f"/api/sessions/{session_id}/score-import/uploads",
        content=build_scores_workbook(student_b_q1=16),
        headers={"x-upload-filename": "scores-v2.xlsx"},
    )
    assert changed.status_code == 201, changed.json()
    second_upload_id = changed.json()["upload_id"]
    second_preview = client.post(
        f"/api/sessions/{session_id}/score-import/preview",
        json={"upload_ids": [second_upload_id]},
    )
    assert second_preview.status_code == 200, second_preview.json()
    diff = second_preview.json()["diff"]
    assert diff == [
        {
            "student_id": student_ids["SYN-002"],
            "item_id": "Q1",
            "old_score": 17.0,
            "new_score": 16.0,
            "teacher_edited": False,
        }
    ]

    rejected = client.post(
        f"/api/sessions/{session_id}/score-import/confirm",
        json={
            "upload_ids": [second_upload_id],
            "preview_revision": second_preview.json()["preview_revision"],
            "replace_existing": False,
        },
    )
    assert rejected.status_code == 422
    replaced = client.post(
        f"/api/sessions/{session_id}/score-import/confirm",
        json={
            "upload_ids": [second_upload_id],
            "preview_revision": second_preview.json()["preview_revision"],
            "replace_existing": True,
        },
    )
    assert replaced.status_code == 200, replaced.json()
    assert client.get(causes + '/detail', params=request).status_code == 409
    assert api_e2e.result_scores(session_id) == {
        "SYN-001": 100.0,
        "SYN-002": 48.5,
        "SYN-003": 71.0,
    }
    assert api_e2e.controls.fake_llm_calls == []
    assert len(repository.pages(session_id)) == 3
    assert len(repository.list(session_id)['items']) == 4
    q6_after = next(r for r in repository.list(session_id)['items'] if r['question_id'] == 'Q6')
    assert q6_after['state'] == 'confirmed' and q6_after['teacher']['is_correct'] is True
    before_failure_details = api_e2e.result_details(session_id)
    with api_e2e.db._connect() as connection:
        before_failure_locks = [tuple(row) for row in connection.execute(
            'SELECT * FROM teacher_score_locks WHERE session_id=? ORDER BY id', (session_id,))]
    with patch('backend.score_import.diagnosis.load_exam', return_value=frozen), \
         patch('backend.jobs.import_diagnosis.load_exam', return_value=frozen), \
         patch('backend.llm.llm_client._create_openai_client', return_value=fake_sdk), \
         patch('backend.llm.api_profiles.get_objective_api_config', return_value=objective_config), \
         patch('backend.scan_grading.objective_batch_recognition_service.LLMProtocolAdapter',
               partial(LLMProtocolAdapter, client=fake_sdk, gateway_factory=make_gateway, diagnostic_sink_factory=lambda: journal)), \
         patch('backend.jobs.import_diagnosis.save_diagnosis_response', side_effect=archive_or_fail), \
         patch.object(ImportDiagnosisRepository, 'save_candidate', save_or_fail), \
         patch.dict(api_e2e.manager._handlers, {'import_diagnosis': handle_diagnosis}):
        q3 = repository.diagnosis(session_id, student_c_id, 'Q3')
        solution_unavailable = True
        local_job = start_diagnosis(retry=q3)
        local_outcome = api_e2e.poll_job(local_job, 'succeeded')['result']
        q3_failed = repository.diagnosis(session_id, student_c_id, 'Q3')
        assert local_outcome['request_count'] == 0 and len(calls) == 4
        assert q3_failed['state'] == 'failed' and '本题未发送' in q3_failed['review_reason']
        assert q3_failed['candidate'] == q3['candidate']
        solution_unavailable = False

        fail_archive = True
        archive_job = start_diagnosis(retry=q3_failed)
        archive_outcome = api_e2e.poll_job(archive_job, 'succeeded')['result']
        q3_archiving = repository.diagnosis(session_id, student_c_id, 'Q3')
        assert archive_outcome['request_count'] == 1 and archive_outcome['unknown_results'] == 0
        assert q3_archiving['state'] == 'failed' and '已返回' in q3_archiving['review_reason']
        assert q3_archiving['candidate'] == q3['candidate'] and calls[-1] == 'Q3'
        fail_archive = False
        with patch('backend.score_import.diagnosis.JsonlDiagnosticJournal', return_value=journal):
            recovered = client.post(f'{api_base}/recover', json={
                'student_id': student_c_id, 'question_id': 'Q3', 'revision': q3_archiving['revision']})
        assert recovered.status_code == 200 and recovered.json()['request_count'] == 0
        assert repository.diagnosis(session_id, student_c_id, 'Q3')['candidate'] == q3['candidate']

        # Pause at the real gateway's last stop check. Neither the prior
        # teacher observation nor the acknowledged combined score may change.
        previous_checks = repository.list(session_id)['checks']
        assert next(check for check in previous_checks if check['scope_id'] == 'G4-6')['state'] == 'acknowledged'
        observed = []
        original_claim = ImportDiagnosisRepository.claim

        def claim_then_cancel(repo, task, job_id):
            recorded = original_claim(repo, task, job_id)
            observed.append(repository.diagnosis(session_id, student_c_id, 'Q6')['state'])
            assert store.request_cancel(job_id)
            return recorded

        with patch.object(ImportDiagnosisRepository, 'claim', claim_then_cancel):
            cancelled_job = start_diagnosis(retry=q6_after)
            cancelled = api_e2e.poll_job(cancelled_job, 'cancelled')['result']
        assert observed == ['running'] and cancelled['request_count'] == 0 and len(calls) == 5
        assert repository.diagnosis(session_id, student_c_id, 'Q6') == {
            key: value for key, value in q6_after.items() if key not in {'student_name', 'class_name'}}
        assert repository.list(session_id)['checks'] == previous_checks
        assert client.post(f'{api_base}/preview', json={}).json()['request_count'] == 0

        # A valid choice JSON fragment does not make a provider-truncated
        # response eligible for online adoption or free recovery.
        q4_before = repository.diagnosis(session_id, student_c_id, 'Q4')
        group_peers = {qid: repository.diagnosis(session_id, student_c_id, qid) for qid in ('Q5', 'Q6')}
        assert all(row['usable'] for row in group_peers.values())
        truncated_question = 'Q4'
        truncated_job = start_diagnosis(retry=q4_before)
        truncated = api_e2e.poll_job(truncated_job, 'succeeded')['result']
        q4_truncated = repository.diagnosis(session_id, student_c_id, 'Q4')
        assert (truncated['request_count'], truncated['completed'], truncated['response_saved']) == (1, 0, 1)
        assert q4_truncated['state'] == 'response_saved' and not q4_truncated['usable']
        assert q4_truncated['candidate'] == q4_before['candidate']
        group_check = next(check for check in repository.list(session_id, student_id=student_c_id)['checks']
                           if check['scope_id'] == 'G4-6')
        assert (group_check['state'], group_check['difference'], group_check['confirmed_revision']) == ('review', None, None)
        for qid, previous in group_peers.items():
            assert repository.diagnosis(session_id, student_c_id, qid) == {**previous, 'usable': 0}
        replay_truncated = client.post(f'{api_base}/recover', json={
            'student_id': student_c_id, 'question_id': 'Q4', 'revision': q4_truncated['revision']})
        assert replay_truncated.status_code == 422
        assert '输出上限' in replay_truncated.json()['error']['message']
        assert calls == ['Q3', 'Q4', 'Q5', 'Q6', 'Q3', 'Q4']
        truncated_question = None

        disconnect = 'Q6'
        disconnected_job = start_diagnosis(retry=q6_after)
        assert api_e2e.poll_job(disconnected_job, 'succeeded')['result']['unknown_results'] == 1
        unknown = repository.diagnosis(session_id, student_c_id, 'Q6')
        assert unknown['state'] == 'unknown_result' and unknown['teacher'] == q6_after['teacher']
        unknown_payload = {'student_id': student_c_id, 'question_id': 'Q6', 'revision': unknown['revision']}
        with patch('backend.score_import.diagnosis.JsonlDiagnosticJournal', return_value=journal):
            assert client.post(f'{api_base}/recover', json=unknown_payload).status_code == 422
        assert calls == ['Q3', 'Q4', 'Q5', 'Q6', 'Q3', 'Q4', 'Q6']
        disconnect = None

        interrupt_after_return = 'Q6'
        interrupted_job = start_diagnosis(retry=unknown)
        api_e2e.poll_job(interrupted_job, 'failed')
        running = repository.diagnosis(session_id, student_c_id, 'Q6')
        assert running['state'] == 'running' and running['job_id'] == interrupted_job
        with pytest.raises(DiagnosisConflict):
            original_save(repository, session_id, student_c_id, 'Q6', running['source_revision'], running['revision'],
                          disconnected_job, {'recognized_answer': 'late previous result'}, frozen[0])
        api_e2e.manager.store.fail_interrupted_jobs()
        interrupted = repository.diagnosis(session_id, student_c_id, 'Q6')
        assert interrupted['state'] == 'response_saved' and interrupted['teacher'] == q6_after['teacher']
        assert calls == ['Q3', 'Q4', 'Q5', 'Q6', 'Q3', 'Q4', 'Q6', 'Q6']
        assert sum({gateway.governor_scope: gateway.governors.status(gateway.governor_scope)['physical_request_count']
                    for gateway in gateways}.values()) == len(calls)
        interrupt_after_return = None
        interrupted_payload = {**unknown_payload, 'revision': interrupted['revision']}
        stale_snapshots = {**snapshots, 'Q6': {**snapshots['Q6'], 'source_evidence_version_id': 'changed-version'}}
        with patch('backend.score_import.diagnosis.load_exam', return_value=(frozen[0], frozen[1], stale_snapshots)):
            assert client.post(f'{api_base}/recover', json=interrupted_payload).status_code == 409
        confirmed = client.post(f'/api/sessions/{session_id}/review/diagnoses/confirm', json={'items': [
            {**interrupted_payload, 'diagnosis': {'is_correct': True, 'recognized_answer': 'teacher checked'}}]})
        assert confirmed.status_code == 200, confirmed.json()
        assert client.post(f'{api_base}/recover', json=interrupted_payload).status_code == 409
        assert repository.diagnosis(session_id, student_c_id, 'Q6')['teacher'] == q6_after['teacher']
        assert len(calls) == 8

        # Responses can also have an incomplete status without hitting the token limit.
        truncated_question, incomplete_reason = 'Q4', 'content_filter'
        filtered_job = start_diagnosis(retry=q4_truncated)
        filtered = api_e2e.poll_job(filtered_job, 'succeeded')['result']
        q4_filtered = repository.diagnosis(session_id, student_c_id, 'Q4')
        assert (filtered['request_count'], filtered['completed'], filtered['response_saved']) == (1, 0, 1)
        assert q4_filtered['state'] == 'response_saved' and not q4_filtered['usable']
        replay_filtered = client.post(f'{api_base}/recover', json={
            'student_id': student_c_id, 'question_id': 'Q4', 'revision': q4_filtered['revision']})
        assert replay_filtered.status_code == 422
        assert '原返回未完成' in replay_filtered.json()['error']['message']
        assert len(calls) == 9
    assert api_e2e.result_details(session_id) == before_failure_details
    with api_e2e.db._connect() as connection:
        assert [tuple(row) for row in connection.execute(
            'SELECT * FROM teacher_score_locks WHERE session_id=? ORDER BY id', (session_id,))] == before_failure_locks

    # Saved imported cards remain readable and exportable without rewriting scores.
    from PIL import Image
    from backend.files.session_originals import _write_receipt, originals_state, receipt_path
    from backend.media.annotation_renderer import AnnotationCoverageError
    from backend.reporting.original_paper_exporter import OriginalPaperExporter

    assert not receipt_path(api_e2e.paths.data_root, session_id).exists()
    saved_scores = api_e2e.result_scores(session_id)
    saved_details = api_e2e.result_details(session_id)
    with api_e2e.db._connect() as connection:
        saved_locks = [tuple(row) for row in connection.execute(
            'SELECT * FROM teacher_score_locks WHERE session_id=? ORDER BY id', (session_id,))]
    exporter = OriginalPaperExporter(api_e2e.db, api_e2e.paths.outputs_dir)
    with pytest.raises(AnnotationCoverageError, match='尚未归卷'):
        exporter.export_session_originals(session_id)
    for student_index, code in enumerate(('SYN-001', 'SYN-002')):
        for side in (1, 2):
            card_buffer = BytesIO()
            Image.new('RGB', (400, 600), (240 + student_index, 240 + side, 250)).save(card_buffer, format='PNG')
            uploaded_card = client.post(f'/api/sessions/{session_id}/score-import/cards',
                content=card_buffer.getvalue(), headers={'x-upload-filename': f'{code}({side}).png'})
            assert uploaded_card.status_code == 200, uploaded_card.json()
            new_card = uploaded_card.json()['items'][-1]
            mapped_card = client.put(f"/api/sessions/{session_id}/score-import/cards/{new_card['id']}", json={
                'revision': new_card['revision'], 'student_id': student_ids[code],
                'regions': [{'question_id': f'Q{number}', 'x': 30, 'y': 30 + offset * 150, 'w': 320, 'h': 120}
                            for offset, number in enumerate(range(1, 4) if side == 1 else range(4, 7))]})
            assert mapped_card.status_code == 200, mapped_card.json()
    filtered = client.get(f"/api/sessions/{session_id}/score-import/cards?student_id={student_ids['SYN-002']}").json()['items']
    assert len(filtered) == 2 and {card['card_side'] for card in filtered} == {'front', 'back'}
    assert all(card['student_id'] == student_ids['SYN-002'] for card in filtered)
    result_b = next(row for row in api_e2e.db.results.get_session_results(session_id) if row['student_code'] == 'SYN-002')
    result_page = f"/api/sessions/{session_id}/results/{result_b['result_id']}/pages"
    assert client.get(f'{result_page}/front').status_code == 200
    assert client.get(f'{result_page}/back').status_code == 200
    legacy_receipt = {'version': 1, 'session_id': session_id, 'state': 'cleared',
        'scans_released_at': '2026-07-01', 'cleared_at': '2026-07-01',
        'freed_bytes': {'scans': 0, 'pages': 0, 'annotations': 0}, 'deleted_files': 0, 'kept_unrendered': 0}
    _write_receipt(api_e2e.paths.data_root, session_id, legacy_receipt)
    legacy_bytes = receipt_path(api_e2e.paths.data_root, session_id).read_bytes()
    assert originals_state(api_e2e.paths.data_root, session_id) == 'complete'
    assert client.get(f'{result_page}/front').status_code == 200
    assert receipt_path(api_e2e.paths.data_root, session_id).read_bytes() == legacy_bytes
    _write_receipt(api_e2e.paths.data_root, session_id, {
        **legacy_receipt, 'freed_bytes': {'scans': 0, 'pages': 1, 'annotations': 0}, 'deleted_files': 1})
    assert client.get(f'{result_page}/front').status_code == 410
    _write_receipt(api_e2e.paths.data_root, session_id, legacy_receipt)
    first_c = repository.pages(session_id, student_c_id)[0]
    missing_c = client.put(f"/api/sessions/{session_id}/score-import/cards/{first_c['id']}", json={
        'revision': first_c['revision'], 'student_id': student_c_id,
        'regions': first_c['regions'] + [
            {'question_id': qid, 'x': 0, 'y': 100, 'w': 100, 'h': 50} for qid in ('Q1', 'Q2')]})
    assert missing_c.status_code == 200, missing_c.json()
    exported_pdf = exporter.export_session_originals(session_id)
    with fitz.open(exported_pdf) as exported_cards:
        assert len(exported_cards) == 7
    assert api_e2e.result_scores(session_id) == saved_scores
    assert api_e2e.result_details(session_id) == saved_details
    with api_e2e.db._connect() as connection:
        assert [tuple(row) for row in connection.execute(
            'SELECT * FROM teacher_score_locks WHERE session_id=? ORDER BY id', (session_id,))] == saved_locks

    # 原卷未标注满分：小问满分在导入成绩时按均分÷得分率推算，或与原卷
    # 大题合计核对采用表中最高分，都推不出则阻断待教师填写。
    missing_rubric = {
        'exam_title': 'Synthetic Missing Max',
        'total_score': 0.0,
        'import_section_totals': [
            {'label': '三、解答题', 'total': 8.0, 'question_ids': ['Q1']},
        ],
        'questions': [{
            'question_id': 'Q1', 'question_type': 'comprehensive',
            'max_score': 0.0, 'import_max_source': 'missing',
            'import_parts_unassigned': True,
            'parts': [
                {'part_id': 'Q1(P1)', 'part_score': 0.0, 'steps': [
                    {'step_id': 'S1', 'step_score': 0.0, 'core_goal': 'synthetic goal',
                     'required_elements': ['synthetic evidence'], 'allow_alternative_methods': True}]},
                {'part_id': 'Q1(P2)', 'part_score': 0.0, 'steps': [
                    {'step_id': 'S1', 'step_score': 0.0, 'core_goal': 'synthetic goal',
                     'required_elements': ['synthetic evidence'], 'allow_alternative_methods': True}]},
            ],
        }],
    }
    missing_rubric_path = api_e2e.paths.upload_config_dir / 'rubric_missing_max.json'
    missing_rubric_path.write_text(json.dumps(missing_rubric, ensure_ascii=False), encoding='utf-8')
    missing_answer_path = api_e2e.paths.upload_config_dir / 'answer_key_missing_max.json'
    missing_answer_path.write_text(json.dumps({'questions': [{
        'question_id': 'Q1', 'max_score': 0.0,
        'canonical_answer': 'synthetic', 'accepted_forms': [], 'method_variants': [],
        'parts': [
            {'part_id': 'Q1(P1)', 'answer': 'synthetic', 'accepted_forms': [],
             'analysis': '', 'step_milestones': []},
            {'part_id': 'Q1(P2)', 'answer': 'synthetic', 'accepted_forms': [],
             'analysis': '', 'step_milestones': []},
        ],
    }]}, ensure_ascii=False), encoding='utf-8')
    created_missing = client.post('/api/sessions', json={
        'name': 'Synthetic Missing Max Exam', 'kind': 'zhixue_import',
        'exam_date': '2026-07-01',
        'rubric_path': str(missing_rubric_path), 'answer_key_path': str(missing_answer_path)})
    assert created_missing.status_code == 201, created_missing.json()
    missing_session = int(created_missing.json()['id'])
    legacy_source = missing_rubric_path.read_bytes()
    legacy_editor = client.get(f'/api/sessions/{missing_session}/config/editor')
    assert legacy_editor.status_code == 200, legacy_editor.json()
    assert legacy_editor.json()['total_score'] is None
    assert all(row['score'] is None for row in legacy_editor.json()['rows'])
    assert missing_rubric_path.read_bytes() == legacy_source

    # 新导入真实保存 null；旧版带缺失标记的 0 只在读取时兼容，不改源文件。
    from backend.score_import.source_scores import prepare_import_criteria
    from backend.config_workspace.publish import publish_generated_config
    source_payload = prepare_import_criteria(
        {'rubric': missing_rubric, 'answer_key': json.loads(missing_answer_path.read_text(encoding='utf-8')),
         'meta': {'warnings': []}})
    assert source_payload['rubric']['total_score'] is None
    assert source_payload['rubric']['questions'][0]['max_score'] is None
    assert all(part['part_score'] is None and all(step['step_score'] is None for step in part['steps'])
               for part in source_payload['rubric']['questions'][0]['parts'])
    assert source_payload['meta']['score_allocation_mode'] == 'not_required'
    # Compatibility input: section totals saved by an older import still constrain
    # the later score-import preview. New intake no longer reads these from paper.
    source_payload['rubric']['import_section_totals'] = [
        {'label': '三、解答题', 'total': 8.0, 'question_ids': ['Q1']}]
    publication = publish_generated_config(api_e2e.paths.upload_config_dir, source_payload,
        token='f' * 32, preserve_scores=True, allow_unknown_scores=True)
    missing_rubric_path, missing_answer_path = publication.rubric_path, publication.answer_key_path
    created_missing = client.post('/api/sessions', json={
        'name': 'Synthetic Nullable Max Exam', 'kind': 'zhixue_import', 'exam_date': '2026-07-01',
        'rubric_path': str(missing_rubric_path), 'answer_key_path': str(missing_answer_path)})
    assert created_missing.status_code == 201, created_missing.json()
    missing_session = int(created_missing.json()['id'])
    nullable_editor = client.get(f'/api/sessions/{missing_session}/config/editor').json()
    edited_unknown = client.put(f'/api/sessions/{missing_session}/config/editor', json={
        'revision': nullable_editor['revision'], 'commands': [],
        'edits': [{'row_id': nullable_editor['rows'][0]['row_id'], 'standard_answer': 'synthetic updated answer'}]})
    assert edited_unknown.status_code == 200, edited_unknown.json()
    assert edited_unknown.json()['total_score'] is None
    assert all(row['score'] is None for row in edited_unknown.json()['rows'])
    saved_session = api_e2e.db.sessions.get_grading_session(missing_session)
    missing_rubric_path = Path(saved_session['rubric_path'])
    missing_answer_path = Path(saved_session['answer_key_path'])
    missing_rubric = json.loads(missing_rubric_path.read_text(encoding='utf-8'))
    assert missing_rubric['questions'][0]['max_score'] is None

    def build_missing_workbook(*, stats: bool | str, scores=((3, 5), (2, 4))) -> bytes:
        workbook = Workbook()
        sheet = workbook.active
        sheet.title = '小题得分明细'
        sheet.append(['Synthetic Missing Max 1班'])
        if stats == 'parent':
            sheet.append(['姓名', '班级', '1', '1(1)', '1(2)', '总分', '单选题'])
            for student, pair in zip(['Synthetic Student A', 'Synthetic Student B'], scores):
                sheet.append([student, '1', sum(pair), *pair, sum(pair), 0])
            sheet.append(['Synthetic Student C', '1', '-', '-', '-', '未扫，不计排名', 0])
            sheet.append(['班级均分', '', '6.00', '-', '-', '', ''])
            sheet.append(['班级得分率%', '', '75.00', '-', '-', '', ''])
            summary = workbook.create_sheet('成绩简表')
            summary.append(['姓名', '班级', '得分'])
            summary.append(['Synthetic Student A', '1', 8])
        else:
            sheet.append(['姓名', '班级', '1(1)', '1(2)'])
            for student, pair in zip(['Synthetic Student A', 'Synthetic Student B'], scores):
                sheet.append([student, '1', *pair])
            if stats:
                sheet.append(['班级均分', '', '2.51', '4.11'])
                sheet.append(['班级得分率%', '', '83.72', '82.2'])
        buffer = BytesIO()
        workbook.save(buffer)
        workbook.close()
        return buffer.getvalue()

    def missing_preview(content: bytes, filename: str) -> tuple[str, dict]:
        uploaded = client.post(
            f'/api/sessions/{missing_session}/score-import/uploads',
            content=content, headers={'x-upload-filename': filename})
        assert uploaded.status_code == 201, uploaded.json()
        response = client.post(f'/api/sessions/{missing_session}/score-import/preview',
            json={'upload_ids': [uploaded.json()['upload_id']]})
        assert response.status_code == 200, response.json()
        return uploaded.json()['upload_id'], response.json()

    # 实际导出格式仅有整题统计，小问统计为空；总表无逐题分的未扫行不当零分。
    missing_rubric['import_section_totals'] = []
    missing_rubric_path.write_text(json.dumps(missing_rubric), encoding='utf-8')
    parent_id, parent_plan = missing_preview(build_missing_workbook(stats='parent'), 'parent-stats.xlsx')
    assert [i for i in parent_plan['issues'] if i['level'] == 'block'] == []
    assert [item['max_score'] for item in parent_plan['questions'][0]['items']] == [3.0, 5.0]
    assert [item['max_source'] for item in parent_plan['questions'][0]['items']] == ['sheet_parent_rate', 'sheet_parent_rate']
    assert parent_plan['students']['matched'] == 2
    assert [(s['name'], s['reason']) for s in parent_plan['students']['absent']] == [('Synthetic Student C', 'unscanned')]
    assert parent_plan['section_checks'] == [{'label': 'Q1', 'total': 8.0, 'sum': 8.0, 'status': 'ok', 'source': 'sheet_rate'}]
    parent_short_id, parent_short = missing_preview(build_missing_workbook(stats='parent', scores=((3, 4), (2, 4))), 'parent-short.xlsx')
    assert [i['code'] for i in parent_short['issues'] if i['level'] == 'block'] == ['section_total_mismatch']
    assert all(item['max_score'] is None for item in parent_short['questions'][0]['items'])
    assert parent_short['proposed_rubric_total'] is None
    still_unknown = client.post(f'/api/sessions/{missing_session}/score-import/confirm', json={
        'upload_ids': [parent_short_id], 'preview_revision': parent_short['preview_revision']})
    assert still_unknown.status_code == 422
    assert api_e2e.result_scores(missing_session) == {}
    # 移除未采用的上传文件可重复操作，不影响其他文件；已采用来源禁止删除。
    assert client.delete(f'/api/sessions/{missing_session}/score-import/uploads/{parent_short_id}').status_code == 200
    assert client.delete(f'/api/sessions/{missing_session}/score-import/uploads/{parent_short_id}').status_code == 200
    remaining = client.get(f'/api/sessions/{missing_session}/score-import').json()['uploads']
    assert parent_short_id not in {u['upload_id'] for u in remaining}
    assert parent_id in {u['upload_id'] for u in remaining}
    stats_upload_id, stats_plan = parent_id, parent_plan

    confirmed_missing = client.post(
        f'/api/sessions/{missing_session}/score-import/confirm',
        json={
            'upload_ids': [stats_upload_id],
            'preview_revision': stats_plan['preview_revision'],
            'replace_existing': False,
        })
    assert confirmed_missing.status_code == 200, confirmed_missing.json()
    saved_rubric = json.loads(Path(
        api_e2e.db.sessions.get_grading_session(missing_session)['rubric_path']
    ).read_text(encoding='utf-8'))
    assert saved_rubric['questions'][0]['max_score'] == 8.0
    assert [part['part_score'] for part in saved_rubric['questions'][0]['parts']] == [3.0, 5.0]
    assert saved_rubric['total_score'] == 8.0

    assert confirmed_missing.json()['absent_students'] == 1
    assert client.delete(f'/api/sessions/{missing_session}/score-import/uploads/{parent_id}').status_code == 409
    retained = client.get(f'/api/sessions/{missing_session}/score-import').json()
    assert retained['has_results'] is True
    assert parent_id in {u['upload_id'] for u in retained['uploads']}

    # 合并给分的满分未知时仍能读取原成绩，只报待定满分，不误报缺成绩或总分不符。
    pending_group_payload = json.loads(json.dumps(payload))
    pending_group_payload['rubric']['import_score_version'] = 2
    group_member = pending_group_payload['rubric']['questions'][3]
    group_member['max_score'] = None
    group_member['parts'][0]['part_score'] = None
    for step in group_member['parts'][0]['steps']:
        step['step_score'] = None
    pending_group_config = publish_generated_config(api_e2e.paths.upload_config_dir, pending_group_payload,
        token='e' * 32, preserve_scores=True, allow_unknown_scores=True)
    pending_group_exam = client.post('/api/sessions', json={
        'name': 'Synthetic Pending Group Maximum', 'kind': 'zhixue_import', 'exam_date': '2026-07-01',
        'rubric_path': str(pending_group_config.rubric_path), 'answer_key_path': str(pending_group_config.answer_key_path)})
    assert pending_group_exam.status_code == 201, pending_group_exam.json()
    pending_group_session = pending_group_exam.json()['id']
    pending_group_upload = client.post(f'/api/sessions/{pending_group_session}/score-import/uploads',
        content=build_scores_workbook(), headers={'x-upload-filename': 'pending-group.xlsx'})
    assert pending_group_upload.status_code == 201, pending_group_upload.json()
    pending_group_preview = client.post(f'/api/sessions/{pending_group_session}/score-import/preview',
        json={'upload_ids': [pending_group_upload.json()['upload_id']]})
    assert pending_group_preview.status_code == 200, pending_group_preview.json()
    pending_group_plan = pending_group_preview.json()
    assert pending_group_plan['groups'][0]['max_score'] is None
    assert pending_group_plan['proposed_rubric_total'] is None
    assert [issue['code'] for issue in pending_group_plan['issues'] if issue['level'] == 'block'] == ['original_maximum_missing']


def _sample_detail(qid):
    written = qid == "Q1"
    evidence = "TEST wrong equation" if written else ""
    reason = "算式有误" if written else "未见本步骤笔迹"
    step = dict(part_id=qid, step_id="S1", achievement="none", score_awarded=0,
                reason=reason, brief=reason, student_evidence=evidence, missing_or_error=reason,
                evidence_box={"x1": 120, "y1": 120, "x2": 380, "y2": 280} if written else None,
                carried_error_from=None, learning_impact="local" if written else None)
    detail = dict(question_id=qid, score_awarded=0, deduction_reason=reason, confidence_score=100,
                  needs_human_review=False, error_category=None, error_summary=None, secondary_errors=[],
                  smudged_or_crossed_out=False, answer_discarded_by_smudge=False,
                  answer_is_blank_or_no_valid_work=not written, prompt_injection_detected=False,
                  ignored_prompt_injection_text=None, observed_answer=evidence, evidence_steps=[], missing_steps=[],
                  answer_evidence=evidence, answer_evidence_box=None, answer_regions=[],
                  scoring_conflicts=[], answer_only_correct=False, step_assessments=[step],
                  alternative_solution_detected=False, alternative_solution_summary=None,
                  candidate_scores=[], final_answer_simplification=None)
    return detail


def _formal_return(payload):
    import json

    text = "\n".join(part["text"] for part in payload["input"][-1]["content"] if "text" in part)
    if "SCORING_CONTEXT_JSON:" in text:
        sample = json.loads(text.split("RESPONSE_SCHEMA_JSON:\n")[1].split("\n")[0])
        for item in sample["answers"]:
            qid = item["question_id"]
            answer = {"Q3": "B", "Q4": "1", "Q5": "1=x"}[qid]
            item.update(recognized_answer=answer, raw_answer=answer, normalized_answer=answer,
                        confidence=1, answer_state="clear", answer_evidence=answer,
                        score_awarded=17 if qid == "Q3" else 16,
                        option_labels=list("ABCD") if qid == "Q3" else [])
            if sample["student_id"] == 2 and qid == "Q3":
                item.update(confidence=0.3, answer_state="uncertain", need_review=True, review_reason="TEST unclear")
        return sample
    manifest = json.loads(text.split("【本批次清单 (BATCH_MANIFEST_JSON)】：\n")[1].split("\n")[0])
    entry = manifest["items"][0]
    qid = entry["target_detail_question_ids"][0]
    detail = _sample_detail(qid)
    step = detail["step_assessments"][0]
    for old_field in ("brief", "missing_or_error"):
        step.pop(old_field)
    result = {"question_id": qid, "items": [{"paper_key": entry["paper_key"], "student_id": entry["student_id"],
                                              "grading_details": [detail]}]}
    if qid == "Q1":
        ink = "2(x+1)=8，2x+2=8，2x=8+2"
        detail.update(observed_answer=ink, answer_evidence=ink)
        step.update(student_evidence=ink, reason="移项未变号", mechanism="符号与变向失误",
                    ops=["对去括号", "错移项"])
    return result


def _verify_formal(harness, monkeypatch, cli):
    import json
    from contextlib import closing
    from copy import deepcopy
    from question_bank.taxonomy.key_step_prerequisites import catalog
    from question_bank.taxonomy.step_observation import release_step_index

    cfg = deepcopy(harness.config_payload())
    part = cfg["rubric"]["questions"][0]["parts"][0]
    part.update(response_mode="process_required")
    part["steps"][0]["core_goal"] = "去括号并移项"
    class FixtureRelease:
        nodes = [SimpleNamespace(stable_key=k, display_name=v) for k, v in catalog()[0].items()]

    with monkeypatch.context() as m:
        m.setattr(harness, "config_payload", lambda: cfg)
        m.setattr("backend.scan_grading.grading_service.GradingService._operation_index", lambda _: release_step_index(FixtureRelease))
        sid = harness.create_configured_session(name="Agent fixture")
        harness.scan(sid)
        before = harness.client.get("/api/model-profiles").json()

        def unexpected_api(*_args):
            pytest.fail("External run must not call the network")

        m.setattr("backend.llm.gateway.send_request", unexpected_api)
        started = cli("grade-start", str(sid))
        job = harness.poll_job(started["job_id"], "succeeded", timeout=20)
        assert job["result"]["state"] == "paused", job["result"]
        assert harness.result_scores(sid) == {}
        status = cli("grade-status", str(sid))
        assert status["run"]["executor"] == "external_agent"
        desktop = harness.client.get(f"/api/sessions/{sid}/grading-workspace").json()["grading_run"]
        assert desktop["run_id"] == status["run"]["run_id"] and "executor" not in desktop
        args = (str(sid), str(status["run"]["run_id"]))
        assert status["batch"]["pending"] == 8
        first = cli("grade-batch", *args, "--limit", "3")["requests"]
        assert len(first) == 3

        def ids(items):
            return {item["id"] for item in items}

        assert ids(cli("grade-batch", *args, "--limit", "3")["requests"]) == ids(first)
        assert cli("grade-status", str(sid), "--worker", "second")["batch"]["available"] == 5
        tasks = cli("grade-batch", *args)["requests"]
        assert cli("grade-batch", *args, "--worker", "second")["requests"] == []
        assert len(tasks) == 8

        def respond(task):
            path = Path(task["prompt_file"])
            payload = json.loads(path.read_text(encoding="utf8"))
            answer = _formal_return(payload)
            out = path.with_name("answer.json")
            out.write_text(json.dumps(answer), encoding="utf8")
            params = ("grade-reply", *args, task["id"], "--model", "TEST", "--file", str(out))
            assert not cli(*params)["already_received"]
            assert cli(*params)["already_received"]

        route = f"/api/sessions/{sid}/grading/runs/{args[1]}/agent/{tasks[0]['id']}/reply"
        rejected = harness.client.post(route, json={"worker": "default", "result_json": "{}", "model": "TEST"})
        assert rejected.status_code == 422
        wrong_worker = harness.client.post(route, json={
            "worker": "second", "result_json": "{}", "model": "TEST"})
        assert wrong_worker.status_code == 422 and "领取" in wrong_worker.text
        assert cli("grade-status", str(sid))["batch"]["pending"] == 8
        rest = []
        for task in tasks:
            sample = _formal_return(json.loads(Path(task["prompt_file"]).read_text(encoding="utf8")))
            if "items" in sample and sample["items"][0]["student_id"] == 2:
                rest.append(task)
            else:
                respond(task)
        assert len(rest) == 3
        assert cli("grade-status", str(sid))["batch"]["received"] == 5
        # Simulate losing the process after some replies are durable but before
        # the next job can finish, then use the normal interrupted-run recovery.
        with closing(harness.db._connect()) as conn, conn:
            conn.execute("UPDATE grading_runs SET state='running' WHERE id=?", (args[1],))
            conn.execute("UPDATE grading_run_items SET status='grading' WHERE run_id=?", (args[1],))
            conn.execute("UPDATE exam_papers SET processing_status='grading' WHERE session_id=?", (sid,))
            conn.execute("UPDATE grading_sessions SET status='running' WHERE id=?", (sid,))
        assert cli("grade-status", str(sid))["run"]["state"] == "interrupted"
        partial = harness.poll_job(cli("grade-resume", *args)["job_id"], "succeeded", timeout=20)
        assert partial["result"]["state"] == "paused", partial["result"]
        assert partial["result"]["summary"]["graded"] == 1
        assert ids(cli("grade-batch", *args)["requests"]) == ids(rest)
        for task in rest:
            respond(task)
        job = harness.poll_job(cli("grade-resume", *args)["job_id"], "succeeded", timeout=20)
        assert job["result"]["state"] == "completed", job["result"]
        assert harness.client.get("/api/model-profiles").json() == before
        for student in (1, 2):
            result = harness.db.results.get_student_result_for_retry(sid, student)
            assert result["student_score"] == 49, result
            assert bool(result["needs_human_review"]) == (student == 2)
            step = result["raw_json"]["detail_metadata"]["Q1"]["step_assessments"][0]
            assert [x["state"] for x in step["operation_checks"]] == ["met", "independent"]
        assert harness.client.post(route, json={
            "worker": "default", "result_json": "{}", "model": "TEST"}).status_code == 409
        # A grading-only authorization must never start paid report generation.
        from backend.report_pipeline import maybe_auto_generate_report_pipeline
        paths = harness.paths
        workspace = dependencies.get_scan_grading_workspace(harness.db, harness.manager, paths.exams_dir,
            paths.templates_dir, paths.data_root, paths.qb_db_path)
        with m.context() as check:
            check.setattr("backend.report_pipeline.pending_review_count", lambda *_: 0)
            check.setattr("backend.report_pipeline.build_report_pipeline_status",
                          lambda **_: {"configured": True, "complete": False})
            check.setattr("backend.report_pipeline.submit_class_analysis_generate",
                          lambda **_: pytest.fail("Unexpected paid report"))
            assert maybe_auto_generate_report_pipeline(manager=harness.manager, db=harness.db, session_id=sid,
                reports_dir=paths.reports_dir, workspace=workspace) is None
        _compare_formal_api(harness, m, sid, tasks)
        _resume_legacy_partial(harness, cli)


def _archived_papers(harness, sid):
    from backend.scan_grading.grading_service import apply_scan_manual_decisions
    from backend.scan_grading.scanner import ScanAnalysis

    paths = harness.paths
    workspace = dependencies.get_scan_grading_workspace(harness.db, harness.manager, paths.exams_dir,
        paths.templates_dir, paths.data_root, paths.qb_db_path)
    manifest = workspace._load_or_create_manifest(sid)
    analysis, identity = workspace._read_analysis(sid, manifest=manifest)
    decisions = workspace._read_decision_state(sid, analysis, identity, persist=False)
    groups = apply_scan_manual_decisions(ScanAnalysis.from_dict(analysis),
                                        decisions["internal_decisions"], harness.db.students.list_students())
    return [dict(student_id=g.student_id, front_image=str(g.front_image), back_image=str(g.back_image),
                 batch=manifest["batch_id"], name=g.student_name) for g in groups]


def _save_archived(harness, sid, paper, review=False):
    from backend.domain_models import GradingResult, QuestionGradingDetail

    student = paper["student_id"]
    pid = harness.db.papers.create_exam_paper(sid, paper["front_image"], paper["back_image"],
                                              paper["name"], student, "matched", "pending")
    details = [QuestionGradingDetail(f"Q{i}", score, None) for i, score in enumerate((0, 0, 17, 0, 16, 0), 1)]
    metadata = {d.question_id: {"question_id": d.question_id} for d in details}
    step = _sample_detail("Q1")["step_assessments"][0]
    step["evidence_box"] = {"page": "front", "x": 0.12, "y": 0.12, "w": 0.26, "h": 0.16}
    metadata["Q1"].update(step_assessments=[step], observed_answer="TEST wrong equation")
    metadata["Q3"].update(need_review=review, needs_human_review=review, recognized_answer="B",
                          review_reason="TEST unclear" if review else "", auto_scored=not review)
    raw = dict(mode="ai", assistant_task_id="TEST-archived", assistant_scan_batch_id=paper["batch"],
               detail_metadata=metadata)
    result = GradingResult(paper["name"], 100, 33, review, details, raw)
    assert harness.db.results.publish_session_result_if_current_assignment(sid, student, pid, result)


def _compare_formal_api(harness, m, agent_sid, tasks):
    import base64
    import hashlib
    import json
    from backend.llm.llm_client import LLMClient, LLMSettings

    def signature(payload, sid, path=None):
        # Only the synthetic exam ID and wire encoding differ. Hash each image
        # after decoding to check both the rendered evidence and its ordering.
        rows = []
        for message in payload["input"]:
            parts = []
            for part in message["content"]:
                if part["type"] == "input_image":
                    url = part["image_url"]
                    if path is None:
                        data = base64.b64decode(url.split(",", 1)[1])
                    else:
                        image = (path.parent / url["local_image"]).resolve()
                        assert image.is_relative_to(harness.paths.data_root)
                        data = image.read_bytes()
                    parts.append(hashlib.sha256(data).hexdigest())
                else:
                    parts.append(part["text"].replace(f'"session_id":{sid}', '"session_id":0'))
            rows.append((message["role"], parts))
        return hashlib.sha256(json.dumps([rows, payload["text"]["format"]], sort_keys=True).encode()).hexdigest()

    api_sid = harness.create_configured_session(name="API fixture")
    harness.scan(api_sid)
    captured = []

    def send(_client, _protocol, _path, payload, _timeout):
        captured.append(signature(payload, api_sid))
        return SimpleNamespace(status="completed", output_text=json.dumps(_formal_return(payload)),
                               model="TEST", usage=None, output=[])

    client = LLMClient(LLMSettings("test-not-a-key", "https://fixture.invalid/v1", "TEST", "TEST", "TEST"))
    with m.context() as api:
        api.setattr("backend.llm.gateway.send_request", send)
        api.setattr("tests.api_e2e.harness.FakeLLM", lambda _: client)
        job = harness.grade(api_sid)
    assert job["result"]["summary"]["graded"] == 2, job["result"]
    expected = []
    for task in tasks:
        path = Path(task["prompt_file"])
        expected.append(signature(json.loads(path.read_text(encoding="utf8")), agent_sid, path))
    assert len(captured) == 8 and sorted(captured) == sorted(expected)
    for student in (1, 2):
        def saved(sid):
            result = harness.db.results.get_student_result_for_retry(sid, student)
            scores = {d["question_id"]: d["score_awarded"] for d in result["details"]}
            raw = result["raw_json"]
            assert raw["grading_completeness"]["status"] == "complete"
            return scores, result["student_score"], result["needs_human_review"], raw["detail_metadata"]
        assert saved(api_sid) == saved(agent_sid)


def _resume_legacy_partial(harness, cli):
    import json
    sid = harness.create_configured_session(name="Legacy partial")
    harness.scan(sid)
    paper = _archived_papers(harness, sid)[0]
    _save_archived(harness, sid, paper)
    saved = harness.db.results.get_student_result_for_retry(sid, paper["student_id"])
    job = harness.poll_job(cli("grade-start", str(sid))["job_id"], "succeeded", timeout=20)
    assert job["result"]["summary"]["skipped"] == 1
    args = (str(sid), str(job["result"]["last_event"]["run_id"]))
    batch = cli("grade-batch", *args)
    assert batch["pending"] == 4
    for item in batch["requests"]:
        path = Path(item["prompt_file"])
        reply = _formal_return(json.loads(path.read_text(encoding="utf8")))
        assert reply.get("items", [reply])[0]["student_id"] != paper["student_id"]
        answer = path.with_name("answer.json")
        answer.write_text(json.dumps(reply), encoding="utf8")
        cli("grade-reply", *args, item["id"], "--model", "TEST", "--file", str(answer))
    result = harness.poll_job(cli("grade-resume", *args)["job_id"], "succeeded", timeout=20)
    assert result["result"]["state"] == "completed"
    assert harness.db.results.get_student_result_for_retry(sid, paper["student_id"]) == saved
    assert sorted(harness.result_scores(sid).values()) == [33, 49]
