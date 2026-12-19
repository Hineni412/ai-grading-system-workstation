from __future__ import annotations
import json
import threading
from concurrent.futures import ThreadPoolExecutor
from fastapi.testclient import TestClient
from backend.repositories.grading_database import open_grading_repositories

from pathlib import Path
from typing import Any
import pytest
from PIL import Image
import backend.scan_grading.grading_service as grading_service
from backend.scan_grading.ai_batch_grading_service import AIBatchRunResult, PaperEntry
from backend.repositories.db_manager import DBManager
from backend.scan_grading.grading_run_store import GradingRunStore
from backend.scan_grading.scanner import ExamPaperGroup


def _configure_preflight_binding(db, tmp_path, session_id: int) -> dict:
    from PIL import Image

    from backend.config_workspace.publish import load_editor_config
    from backend.exam_intake.template_upload_service import TemplateUploadService

    config_dir = tmp_path / "config"
    config_dir.mkdir(parents=True, exist_ok=True)
    rubric_path = config_dir / f"rubric-{session_id}.json"
    answer_path = config_dir / f"answer-{session_id}.json"
    rubric_path.write_text(
        json.dumps({"total_score": 5, "questions": [
            {"question_id": "Q1", "question_type": "comprehensive", "max_score": 5},
        ]}),
        encoding="utf-8",
    )
    answer_path.write_text(
        json.dumps({"questions": []}),
        encoding="utf-8",
    )
    db.sessions.update_grading_session_config(
        session_id,
        rubric_path=str(rubric_path),
        answer_key_path=str(answer_path),
    )
    session_dir = tmp_path / "templates" / f"session_{session_id}"
    session_dir.mkdir(parents=True, exist_ok=True)
    front_path = session_dir / "front.png"
    back_path = session_dir / "back.png"
    Image.new("RGB", (16, 16), "white").save(front_path)
    Image.new("RGB", (16, 16), "black").save(back_path)
    template_id = db.templates.upsert_session_template(
        session_id,
        str(front_path),
        str(back_path),
    )
    db.templates.mark_template_confirmed(session_id, True)
    current = TemplateUploadService(tmp_path / "templates").load_current(
        db=open_grading_repositories(db.db_path),
        session_id=session_id,
    )
    return {
        "config_revision": load_editor_config(db, session_id).revision,
        "template_id": template_id,
        "template_fingerprint": current.template_fingerprint,
        "template_first_page_role": current.first_page_role,
        "expected_rubric_path": str(rubric_path),
        "expected_answer_key_path": str(answer_path),
        "expected_template_id": template_id,
        "expected_front_template_path": str(front_path),
        "expected_back_template_path": str(back_path),
    }


def _system(tmp_path, *, config_fingerprint_resolver=None):
    from backend.api.app import create_app
    from backend.api.dependencies import get_exams_dir, get_grading_db, get_job_manager, get_templates_dir
    from backend.jobs.manager import JobManager
    from backend.jobs.store import JobStore
    

    db = open_grading_repositories(tmp_path / "databases" / "grading.db")
    db.initialize()
    manager = JobManager(JobStore(db.db_path), max_workers=1)
    app = create_app()
    app.dependency_overrides[get_grading_db] = lambda: db
    app.dependency_overrides[get_job_manager] = lambda: manager
    app.dependency_overrides[get_exams_dir] = lambda: tmp_path / "exams"
    app.dependency_overrides[get_templates_dir] = lambda: tmp_path / "templates"
    if config_fingerprint_resolver is not None:
        from backend.api.dependencies import get_scan_grading_workspace
        from backend.scan_grading.workspace import ScanGradingWorkspace

        grading_workspace = ScanGradingWorkspace(
            exams_root=tmp_path / "exams",
            templates_root=tmp_path / "templates",
            grading_db_path=db.db_path,
            job_manager=manager,
            config_fingerprint_resolver=config_fingerprint_resolver,
        )
        app.dependency_overrides[get_scan_grading_workspace] = lambda: grading_workspace
    return TestClient(app), db, manager


def _prepare_ready_scan_batch(client, db, tmp_path, session_id: int) -> dict:
    from backend.repositories.students import StudentRecord

    if not db.students.list_students():
        db.students.upsert_students([StudentRecord("S001", "学生甲", "测试班")])
    student = db.students.list_students()[0]
    binding = _configure_preflight_binding(db, tmp_path, session_id)
    content = b"\xff\xd8\xffready scan"
    uploaded = client.post(
        f"/api/sessions/{session_id}/scan-uploads",
        content=content,
        headers={
            "content-type": "image/jpeg",
            "x-upload-filename": "ready.jpg",
        },
    )
    assert uploaded.status_code == 201
    frozen = client.post(
        f"/api/sessions/{session_id}/scan-uploads/freeze",
        json={"expected_revision": 1},
    )
    assert frozen.status_code == 200
    scan_file = next((tmp_path / "exams").rglob("*.jpg"))
    analysis_path = (
        tmp_path / "templates" / f"session_{session_id}" / "scan_analysis_latest.json"
    )
    analysis_path.write_text(
        json.dumps(
            {
                "scan_batch_id": frozen.json()["batch_id"],
                "scan_upload_revision": frozen.json()["revision"],
                "groups": [
                    {
                        "source_label": "001",
                        "front_image": str(scan_file),
                        "back_image": None,
                        "student_id": int(student["id"]),
                        "student_name": student["name"],
                        "match_method": "exact",
                        "match_score": 1.0,
                    }
                ],
                "issues": [],
                "absent_students": [],
                "warnings": [],
                "total_pages": 1,
                "config_revision": binding["config_revision"],
                "template_id": binding["template_id"],
                "template_fingerprint": binding["template_fingerprint"],
                "template_first_page_role": binding["template_first_page_role"],
            }
        ),
        encoding="utf-8",
    )
    result = frozen.json()
    result["_binding"] = binding
    return result


def test_concurrent_start_requests_create_only_one_grading_job(tmp_path) -> None:
    from backend.repositories.students import StudentRecord

    client, db, manager = _system(tmp_path)
    db.students.upsert_students([StudentRecord("S001", "学生甲", "测试班")])
    session_id = db.sessions.create_grading_session("并发启动测试", "rubric.json", "answer.json")
    binding = _configure_preflight_binding(db, tmp_path, session_id)
    content = b"\xff\xd8\xfffront"
    client.post(
        f"/api/sessions/{session_id}/scan-uploads",
        content=content,
        headers={
            "content-type": "image/jpeg",
            "x-upload-filename": "front.jpg",
        },
    )
    frozen = client.post(
        f"/api/sessions/{session_id}/scan-uploads/freeze",
        json={"expected_revision": 1},
    )
    scan_file = next((tmp_path / "exams").rglob("*.jpg"))
    analysis_path = (
        tmp_path / "templates" / f"session_{session_id}" / "scan_analysis_latest.json"
    )
    analysis_path.write_text(
        json.dumps(
            {
                "scan_batch_id": frozen.json()["batch_id"],
                "groups": [
                    {
                        "source_label": "001",
                        "front_image": str(scan_file),
                        "back_image": None,
                        "student_id": 1,
                        "match_method": "exact",
                        "match_score": 1.0,
                    }
                ],
                "issues": [],
                "absent_students": [],
                "warnings": [],
                "total_pages": 1,
                "config_revision": binding["config_revision"],
                "template_id": binding["template_id"],
                "template_fingerprint": binding["template_fingerprint"],
                "template_first_page_role": binding["template_first_page_role"],
            }
        ),
        encoding="utf-8",
    )
    release_handler = threading.Event()

    def wait_for_release(_context):
        release_handler.wait(timeout=5)
        return {"state": "completed"}

    manager.register("grading_run", wait_for_release)
    request = {
        "grading_mode": "ai",
        "upload_revision": 2,
        "decision_revision": 0,
        "confirm_pending_issues": False,
    }
    try:
        with ThreadPoolExecutor(max_workers=2) as executor:
            responses = list(
                executor.map(
                    lambda _index: client.post(
                        f"/api/sessions/{session_id}/grading/run",
                        json=request,
                    ),
                    range(2),
                )
            )
        assert sorted(response.status_code for response in responses) == [202, 409]
        jobs, total = manager.list(
            session_id=session_id,
            job_types=("grading_run",),
            limit=10,
        )
        assert total == 1
        assert len(jobs) == 1
        assert "max_workers" not in jobs[0].payload
        projected = client.get(f"/api/sessions/{session_id}/grading-workspace")
        assert projected.status_code == 200
        assert projected.json()["grading_run"] is None
        grading_job = projected.json()["grading_job"]
        assert grading_job["id"] == jobs[0].id
        assert grading_job["status"] in {"queued", "running"}
        assert grading_job["scan_batch_id"] == frozen.json()["batch_id"]
        assert grading_job["cancel_requested"] is False
        release_handler.set()
        manager.wait(jobs[0].id, timeout=2)
        completed = client.get(f"/api/sessions/{session_id}/grading-workspace")
        assert completed.status_code == 200
        assert completed.json()["grading_run"] is None
        assert completed.json()["grading_job"]["status"] == "succeeded"
        repeated = client.post(
            f"/api/sessions/{session_id}/grading/run",
            json=request,
        )
        assert repeated.status_code == 409
        _jobs, repeated_total = manager.list(
            session_id=session_id,
            job_types=("grading_run",),
            limit=10,
        )
        assert repeated_total == 1
    finally:
        release_handler.set()
        manager.shutdown()


def test_start_requires_current_frozen_preflight_and_pending_issue_confirmation(
    tmp_path,
) -> None:
    client, db, manager = _system(tmp_path)
    from backend.jobs.grading_run import _read_current_manual_decisions
    from backend.repositories.students import StudentRecord
    from backend.scan_grading.scanner import ScanAnalysis

    db.students.upsert_students([StudentRecord("S001", "学生甲", "测试班"),
                                 StudentRecord("S002", "学生乙", "测试班"),
                                 StudentRecord("S003", "同名学生", "一班"),
                                 StudentRecord("S004", "同名学生", "二班")])
    session_id = db.sessions.create_grading_session("匿名期末", "rubric.json", "answer.json")
    binding = _configure_preflight_binding(db, tmp_path, session_id)
    observed_decisions = []
    observed_students = []
    observed_unresolved = []

    def observe_decisions(_context):
        decisions = _read_current_manual_decisions(analysis_path.parent, analysis_path) or []
        observed_decisions.extend(decisions)
        snapshot = ScanAnalysis.from_dict(json.loads(analysis_path.read_text(encoding="utf-8")))
        groups = grading_service.apply_scan_manual_decisions(snapshot, decisions, db.students.list_students())
        observed_students.extend(group.student_id for group in groups)
        observed_unresolved.extend(issue.source_label for issue in snapshot.issues)
        return {"state": "completed"}
    manager.register("grading_run", observe_decisions)
    content = b"\xff\xd8\xfffront"
    try:
        client.post(
            f"/api/sessions/{session_id}/scan-uploads",
            content=content,
            headers={
                "content-type": "image/jpeg",
                "x-upload-filename": "front.jpg",
                },
        )
        frozen = client.post(
            f"/api/sessions/{session_id}/scan-uploads/freeze",
            json={"expected_revision": 1},
        )
        scan_file = next((tmp_path / "exams").rglob("*.jpg"))
        analysis_path = (
            tmp_path
            / "templates"
            / f"session_{session_id}"
            / "scan_analysis_latest.json"
        )
        analysis_path.write_text(
            json.dumps(
                {
                    "scan_batch_id": frozen.json()["batch_id"],
                    "groups": [],
                    "issues": [
                        {
                            "issue_id": "issue-1",
                            "issue_type": "missing_back",
                            "message": "missing back",
                            "front_image": str(scan_file),
                            "back_image": None,
                            "source_label": "001",
                        }
                    ],
                    "absent_students": [],
                    "warnings": [],
                    "total_pages": 1,
                    "config_revision": binding["config_revision"],
                    "template_id": binding["template_id"],
                    "template_fingerprint": binding["template_fingerprint"],
                    "template_first_page_role": binding["template_first_page_role"],
                }
            ),
            encoding="utf-8",
        )

        rejected_path = client.post(
            f"/api/sessions/{session_id}/grading/run",
            json={"exams_dir": "C:/private", "grading_mode": "ai"},
        )
        assert rejected_path.status_code == 422

        plan_url = f"/api/sessions/{session_id}/grading/plan"
        start_url = f"/api/sessions/{session_id}/grading/run"
        batch_id = frozen.json()["batch_id"]
        blocked_plan = client.post(plan_url, json={"grading_mode": "ai"}).json()
        assert blocked_plan["status"] == "blocked"
        assert blocked_plan["blockers"][0]["code"] == "no_matched_papers"
        no_matches = client.post(start_url, json={
            "expected_batch_id": batch_id, "upload_revision": 2, "decision_revision": 0,
            "confirm_pending_issues": True,
        })
        assert no_matches.status_code == 409
        assert no_matches.json()["error"]["details"]["blockers"] == blocked_plan["blockers"]

        analysis = json.loads(analysis_path.read_text(encoding="utf-8"))
        first = {"source_label": "001", "front_image": str(scan_file), "back_image": str(scan_file),
                 "student_id": 1, "student_name": "学生甲", "match_method": "exact"}
        analysis["groups"] = [first]
        import hashlib
        from backend.config_workspace.publish import load_editor_config

        config = load_editor_config(db, session_id)
        legacy_binding = {
            "session_id": session_id, "rubric": config.payload["rubric"],
            "answer_key": config.payload["answer_key"],
            "source_sha256": str(config.session.get("source_paper_sha256") or ""),
        }
        analysis["config_revision"] = "0" * 64
        analysis_path.write_text(json.dumps(analysis), encoding="utf-8")
        stale = client.post(plan_url, json={"grading_mode": "ai"})
        assert stale.status_code == 409
        assert stale.json()["error"]["code"] == "grading_preflight_stale"
        analysis["config_revision"] = hashlib.sha256(json.dumps(
            legacy_binding, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
        ).encode("utf-8")).hexdigest()
        analysis_path.write_text(json.dumps(analysis), encoding="utf-8")

        unconfirmed = client.post(
            f"/api/sessions/{session_id}/grading/run",
            json={
                "grading_mode": "ai",
                "upload_revision": 2,
                "decision_revision": 0,
                "confirm_pending_issues": False,
            },
        )
        assert unconfirmed.status_code == 409
        assert (
            unconfirmed.json()["error"]["code"] == "pending_scan_issues_not_confirmed"
        )

        analysis["groups"].append({**first, "source_label": "duplicate"})
        analysis_path.write_text(json.dumps(analysis), encoding="utf-8")
        preflight_url = f"/api/sessions/{session_id}/scan/preflight"
        conflicted = client.get(preflight_url).json()
        assert conflicted["scan_batch_id"] == batch_id
        assert conflicted["summary"]["conflicting_papers"] == 2
        assert conflicted["summary"]["conflicting_students"] == 1
        assert conflicted["summary"]["unresolved_papers"] == 1
        assert conflicted["summary"]["pending_missing_pages"] == 1
        assert len(conflicted["match_conflicts"]) == 1
        assert len(conflicted["absent_students"]) == 4
        assert client.post(start_url, json={
            "upload_revision": 2, "decision_revision": conflicted["revision"],
            "confirm_pending_issues": True,
        }).json()["error"]["code"] == "scan_student_multiple_papers"

        duplicate_group = next(item for item in conflicted["groups"] if item["source_label"] == "duplicate")
        saved = client.put(f"{preflight_url}/decisions", json={
            "expected_revision": conflicted["revision"], "expected_batch_id": batch_id,
            "decisions": [{"target_type": "group", "target_id": duplicate_group["id"], "action": "invalid"}],
        })
        assert saved.status_code == 200
        assert saved.json()["summary"]["ready_to_grade"] == 1
        assert saved.json()["summary"]["invalid_papers"] == 1
        assert {item["id"] for item in saved.json()["absent_students"]} == {2, 3, 4}

        # Reuse the same paper decisions through the API without a preflight GET.
        appended = client.post(f"/api/sessions/{session_id}/scan-uploads?append=true",
                               content=b"\xff\xd8\xfflate scan", headers={
                                   "content-type": "image/jpeg", "x-upload-filename": "late.jpg"})
        assert appended.status_code == 201
        analysis["groups"].extend([
            {**first, "student_id": None, "student_name": "学生乙", "source_label": "legacy-unique"},
            {**first, "student_id": None, "student_name": "同名学生", "source_label": "legacy-ambiguous"},
        ])
        analysis["scan_upload_revision"] = 3
        analysis_path.write_text(json.dumps(analysis), encoding="utf-8")
        plan = client.post(plan_url, json={"grading_mode": "ai"}).json()
        assert plan["status"] == "ready"
        assert plan["decision_revision"] == saved.json()["revision"] + 1
        assert plan["counts"]["eligible_papers"] == 2
        assert plan["counts"]["skipped_papers"] == 2
        assert plan["requests"]["total"] == 2
        assert _read_current_manual_decisions(analysis_path.parent, analysis_path) is None

        started = client.post(
            f"/api/sessions/{session_id}/grading/run",
            json={
                "grading_mode": "ai",
                "upload_revision": plan["upload_revision"],
                "decision_revision": plan["decision_revision"],
                "expected_batch_id": plan["scan_batch_id"],
                "confirm_pending_issues": True,
            },
        )
        assert started.status_code == 202
        assert started.json()["payload"]["grading_mode"] == "ai"
        assert started.json()["payload"]["enhance_images"] is False
        assert "exams_dir" in started.json()["payload"]
        manager.wait(started.json()["id"], timeout=3)
        assert [(row["group_source_label"], row["action"]) for row in observed_decisions] == [("duplicate", "invalid")]
        assert observed_students == [1, 2]
        assert observed_unresolved == ["001", "legacy-ambiguous"]

        from backend.scan_grading.grading_run_store import GradingRunStore

        active_run = GradingRunStore(db.db_path).begin(
            session_id, "d" * 64, "ai"
        )
        duplicate = client.post(
            f"/api/sessions/{session_id}/grading/run",
            json={
                "grading_mode": "ai",
                "upload_revision": plan["upload_revision"],
                "decision_revision": plan["decision_revision"],
                "confirm_pending_issues": True,
            },
        )
        assert duplicate.status_code == 409
        assert duplicate.json()["error"]["code"] == "grading_input_not_ready"
        GradingRunStore(db.db_path).finish(active_run.run_token, "completed")
    finally:
        manager.shutdown()


def test_resume_rejects_changed_grading_configuration_before_submitting_job(
    tmp_path,
) -> None:
    from backend.repositories.students import StudentRecord
    from backend.scan_grading.grading_run_store import GradingRunStore

    client, db, manager = _system(
        tmp_path,
        config_fingerprint_resolver=lambda _session_id, _mode: "b" * 64,
    )
    db.students.upsert_students([StudentRecord("S001", "学生甲", "测试班")])
    student_id = int(db.students.list_students()[0]["id"])
    session_id = db.sessions.create_grading_session("配置变化恢复", "rubric.json", "answer.json")
    store = GradingRunStore(db.db_path)
    run = store.begin(session_id, "a" * 64, "ai")
    store.add_item(
        run.id,
        source_label="001",
        student_id=student_id,
        paper_fingerprint="c" * 64,
        config_fingerprint="a" * 64,
        status="pending",
    )
    store.finish(run.run_token, "paused")
    manager.register("grading_run", lambda _context: {"state": "completed"})
    try:
        response = client.post(
            f"/api/sessions/{session_id}/grading/runs/{run.id}/resume"
        )
        assert response.status_code == 409
        assert response.json()["error"]["code"] == "grading_config_changed"
        jobs, total = manager.list(
            session_id=session_id,
            job_types=("grading_run",),
            limit=10,
        )
        assert total == 0
        assert jobs == []
        assert store.latest(session_id).id == run.id
    finally:
        manager.shutdown()


def test_appended_scan_blocks_supplement_until_preflight_rerun(tmp_path) -> None:
    from backend.repositories.students import StudentRecord
    from backend.scan_grading.grading_run_store import GradingRunStore

    client, db, manager = _system(
        tmp_path,
        config_fingerprint_resolver=lambda _session_id, _mode: "a" * 64,
    )
    session_id = db.sessions.create_grading_session(
        "追加答卷补批", "rubric.json", "answer.json"
    )
    late_content = b"\xff\xd8\xfflate scan"
    headers = {
        "content-type": "image/jpeg",
        "x-upload-filename": "late.jpg",
    }
    try:
        draft_append = client.post(
            f"/api/sessions/{session_id}/scan-uploads?append=true",
            content=late_content,
            headers=headers,
        )
        assert draft_append.status_code == 409
        assert draft_append.json()["error"]["code"] == "scan_append_requires_frozen_batch"

        frozen = _prepare_ready_scan_batch(client, db, tmp_path, session_id)
        batch_id = frozen["batch_id"]
        scan_api = f"/api/sessions/{session_id}/scan-uploads"
        workspace_api = f"/api/sessions/{session_id}/grading-workspace"
        assert client.post(f"{scan_api}/freeze", json={
            "expected_batch_id": batch_id, "expected_revision": 1,
        }).json()["revision"] == 2
        store = GradingRunStore(db.db_path)
        run = store.begin(session_id, "a" * 64, "ai")
        store.finish(run.run_token, "completed")

        mode_conflict = client.post(
            f"/api/sessions/{session_id}/scan-uploads?append=true&replacement=true",
            content=late_content,
            headers=headers,
        )
        assert mode_conflict.status_code == 422
        assert mode_conflict.json()["error"]["code"] == "scan_upload_mode_conflict"

        candidate = client.post(f"{scan_api}/replacement").json()
        assert client.post(f"{scan_api}?append=true", content=late_content, headers=headers).status_code == 409
        assert client.get(workspace_api).json()["upload_actions"]["allowed"] == ["upload_replacement", "cancel_replacement"]
        assert client.post(f"{scan_api}/replacement/cancel", params={"expected_batch_id": candidate["batch_id"]}).status_code == 200

        pending = client.post(f"{scan_api}?append=true", content=late_content, headers=headers)
        assert pending.status_code == 201
        pending_id = pending.json()["file"]["id"]
        duplicate = client.post(f"{scan_api}?append=true", content=late_content, headers=headers)
        assert duplicate.status_code == 200
        assert duplicate.json()["file"]["id"] == pending_id
        workspace = client.get(workspace_api).json()
        assert workspace["upload_batch"]["revision"] == 3
        assert workspace["upload_actions"]["removable_appended_ids"] == [pending_id]
        assert client.delete(f"{scan_api}/{pending_id}", params={
            "append": True, "expected_revision": 2, "expected_batch_id": batch_id,
        }).status_code == 409
        removed = client.delete(f"{scan_api}/{pending_id}", params={
            "append": True, "expected_revision": 3, "expected_batch_id": batch_id,
        })
        assert removed.status_code == 200
        assert removed.json()["batch_id"] == batch_id

        appended = client.post(
            f"/api/sessions/{session_id}/scan-uploads?append=true",
            content=late_content,
            headers=headers,
        )
        assert appended.status_code == 201
        assert appended.json()["file"]["appended"] is True

        stale = client.get(f"/api/sessions/{session_id}/scan/preflight")
        assert stale.status_code == 200
        assert stale.json()["input_changed"] is True
        assert stale.json()["appended_file_count"] == 1

        blocked = client.post(
            f"/api/sessions/{session_id}/grading/runs/{run.id}/supplement-new-matches"
        )
        assert blocked.status_code == 409
        assert blocked.json()["error"]["code"] == "scan_preflight_outdated"

        # 重新预检让结果版本追上批次后，补批放行、只处理新匹配的答卷。
        db.students.upsert_students([StudentRecord("S002", "学生乙", "测试班")])
        new_student = next(
            item for item in db.students.list_students() if item["name"] == "学生乙"
        )
        session_dir = tmp_path / "templates" / f"session_{session_id}"
        manifest = json.loads(
            (session_dir / "scan_upload_batch.json").read_text(encoding="utf-8")
        )
        late_scan = next(
            (
                tmp_path / "exams" / f"session_{session_id}"
                / "scan_batches" / manifest["batch_id"] / "files"
            ).glob(f"{appended.json()['file']['sha256_prefix']}*")
        )
        analysis_path = session_dir / "scan_analysis_latest.json"
        analysis = json.loads(analysis_path.read_text(encoding="utf-8"))
        analysis["scan_upload_revision"] = manifest["revision"]
        analysis["enhance_images"] = True
        analysis["groups"].append(
            {
                "source_label": "002",
                "front_image": str(late_scan),
                "back_image": None,
                "student_id": int(new_student["id"]),
                "student_name": "学生乙",
                "match_method": "exact",
                "match_score": 1.0,
            }
        )
        analysis_path.write_text(json.dumps(analysis), encoding="utf-8")

        current = client.get(f"/api/sessions/{session_id}/scan/preflight")
        assert current.json()["input_changed"] is False
        assert client.get(workspace_api).json()["upload_actions"]["removable_appended_ids"] == []
        covered = client.delete(f"{scan_api}/{appended.json()['file']['id']}", params={
            "append": True, "expected_revision": manifest["revision"], "expected_batch_id": batch_id,
        })
        assert covered.json()["error"]["code"] == "scan_append_file_not_removable"
        assert late_scan.exists()
        manager.register("grading_run", lambda _context: {"state": "completed"})
        submitted = client.post(
            f"/api/sessions/{session_id}/grading/runs/{run.id}/supplement-new-matches"
        )
        assert submitted.status_code == 202
        assert submitted.json()["payload"]["supplement_only"] is True
        assert submitted.json()["payload"]["supplement_run_id"] == run.id
        assert submitted.json()["payload"]["enhance_images"] is True
        manager.wait(submitted.json()["id"], timeout=3)
        new = client.post(f"{scan_api}/new-batch").json()
        assert new["batch_id"] != batch_id and new["state"] == "draft"
        assert store.get_run(run.id) is not None
        workspace = client.get(workspace_api).json()
        assert workspace["grading_run"] is None and workspace["grading_job"] is None
        assert client.get(f"/api/sessions/{session_id}").json()["grading_state"] == "created"
    finally:
        manager.shutdown()


class grading_pause_resume__CountingGrader:
    """假 AIGrader：不调用模型，只承载 rubric/answer_key 供服务读取。"""

    def __init__(self, **kwargs: Any) -> None:
        self.rubric = {
            "questions": [{"question_id": "Q1", "parts": [{"part_id": "P1"}]}]
        }
        self.answer_key = {
            "questions": [{"question_id": "Q1", "parts": [{"part_id": "P1"}]}]
        }
        self.question_tag_context = {}
        self.call_count = 0


def grading_pause_resume__stub_result(student_name: str) -> Any:
    class _Result:
        pass

    result = _Result()
    result.student_name = student_name
    result.student_score = 1.0
    result.total_score = 1.0
    result.needs_human_review = False
    result.raw_json = {"questions": []}
    result.grading_details = []
    return result


def grading_pause_resume__batch_result_for_groups(
    paper_groups: list[ExamPaperGroup],
    *,
    paused: bool = False,
) -> AIBatchRunResult:
    entries = [
        PaperEntry(
            paper_key=f"paper-{group.student_id}",
            student_id=int(group.student_id),
            student_name=group.student_name,
            group=group,
        )
        for group in paper_groups
    ]
    results = {
        entry.paper_key: grading_pause_resume__stub_result(entry.student_name) for entry in entries
    }
    return AIBatchRunResult(
        paper_entries=entries,
        results_by_paper_key=results,
        fallback_items=[],
        usage_records=[],
        usage_summary={},
        paused=paused,
    )


def grading_pause_resume__make_group(
    tmp_path: Path, name: str, student_id: int, content: bytes
) -> ExamPaperGroup:
    front = tmp_path / f"{name}_front.png"
    back = tmp_path / f"{name}_back.png"
    Image.new("RGB", (20, 20), "white").save(front)
    back.write_bytes(content)
    return ExamPaperGroup(
        front_image=front,
        back_image=back,
        student_name=name,
        student_id=student_id,
        detected_name=name,
        source_label=name,
    )


def grading_pause_resume__seed(tmp_path: Path, students: list[tuple[int, str]]) -> tuple[DBManager, int]:
    # db 放在 databases/ 子目录下，data_root 才能推断为 tmp_path；
    # 否则解析相对路径（如 "rubric.json"）会落到会话级共享临时根，全量跑时被其他测试的同名文件干扰。
    databases_dir = tmp_path / "databases"
    databases_dir.mkdir()
    db = open_grading_repositories(databases_dir / "grading.db")
    db.initialize()
    session_id = db.sessions.create_grading_session("测试", "rubric.json", "answer.json")
    import sqlite3

    conn = sqlite3.connect(db.db_path)
    for sid, name in students:
        conn.execute(
            "INSERT INTO students (id, student_code, name) VALUES (?, ?, ?)",
            (sid, f"S{sid}", name),
        )
    conn.commit()
    conn.close()
    return db, session_id


@pytest.fixture
def grading_pause_resume_patched(monkeypatch, tmp_path):
    """打桩 AIGrader、AI 批次运行与扫描/模板重环节，用真实账本但不触碰模型。"""
    grader = grading_pause_resume__CountingGrader()

    def fake_batch(**kwargs: Any) -> AIBatchRunResult:
        grader.call_count += len(kwargs["paper_groups"])
        return grading_pause_resume__batch_result_for_groups(kwargs["paper_groups"])

    monkeypatch.setattr(grading_service, "AIGrader", lambda **kwargs: grader)
    monkeypatch.setattr(grading_service, "run_ai_batch_grading", fake_batch)
    monkeypatch.setattr(
        grading_service, "_load_rubric_for_preflight", lambda path: grader.rubric
    )
    monkeypatch.setattr(
        grading_service, "_validate_session_exam_identity", lambda session, rubric: None
    )
    monkeypatch.setattr(
        grading_service,
        "_target_question_ids_from_regions",
        lambda regions, rubric=None: ["Q1"],
    )
    monkeypatch.setattr(
        grading_service, "student_name_region_from_regions", lambda regions: None
    )
    monkeypatch.setattr(
        grading_service,
        "_session_front_page_parity",
        lambda session_id, scan_analysis=None: "odd",
    )

    import backend.answer_regions.answer_region_geometry as answer_region_geometry

    monkeypatch.setattr(
        answer_region_geometry,
        "answer_regions_with_template_source_sizes",
        lambda db, session_id, *, data_root=None, include_blank_template=False: [],
    )
    return grader


def grading_pause_resume__service(db) -> Any:
    return grading_service.GradingService(db_manager=db, llm_client=object())


def test_pause_stops_batch_and_marks_run_paused(grading_pause_resume_patched, tmp_path, monkeypatch):
    from backend.domain_models import QuestionGradingDetail

    db, session_id = grading_pause_resume__seed(tmp_path, [(1, "stu1"), (2, "stu2")])
    groups = [
        grading_pause_resume__make_group(tmp_path, f"stu{i}", i, f"paper-{i}".encode()) for i in (1, 2)
    ]
    # 让服务把这些 group 当作已匹配答卷
    monkeypatch.setattr(
        grading_service,
        "_apply_manual_decisions",
        lambda analysis, decisions, students: groups,
    )
    monkeypatch.setattr(db.templates, "is_template_ready", lambda session_id: True)
    monkeypatch.setattr(
        db.students,
        "find_student_by_name",
        lambda name: {"id": int(name[3:]), "name": name},
    )

    service = grading_pause_resume__service(db)
    store = GradingRunStore(db.db_path)

    grading_pause_resume_patched.rubric = {
        "total_score": 2,
        "questions": [
            {"question_id": "Q1", "question_type": "choice", "max_score": 1},
            {"question_id": "Q2", "question_type": "essay", "max_score": 1},
        ],
    }
    model_requests: list[tuple[int, str]] = []

    def pausing_batch(**kwargs: Any) -> AIBatchRunResult:
        paused = kwargs["should_pause"]()
        batch = grading_pause_resume__batch_result_for_groups(kwargs["paper_groups"], paused=paused)
        for entry in batch.paper_entries:
            targets = kwargs["target_questions_by_student"].get(entry.student_id, {"Q1", "Q2"})
            if paused and entry.student_id == 2:
                batch.deferred_questions[entry.paper_key] = ["Q2"]
                targets = {"Q1"}
            result = batch.results_by_paper_key[entry.paper_key]
            result.total_score = 2
            result.grading_details = []
            for question_id in sorted(targets):
                model_requests.append((entry.student_id, question_id))
                result.grading_details.append(QuestionGradingDetail(question_id, 1.0, None))
            result.student_score = len(result.grading_details)
            result.raw_json["grading_completeness"] = grading_service.audit_grading_details(
                grading_pause_resume_patched.rubric, result.grading_details,
            )
        return batch

    monkeypatch.setattr(grading_service, "run_ai_batch_grading", pausing_batch)

    inputs = dict(
        session_id=session_id,
        exams_dir=tmp_path,
        rubric_path=tmp_path / "rubric.json",
        answer_key_path=tmp_path / "answer.json",
        scan_analysis={"groups": [], "issues": []},
        max_workers=2,
        grading_mode="ai",
        enhance_images=False,
        scan_batch_id="TEST-pause-batch",
    )
    events = []
    write_item = GradingRunStore.set_item_status
    mark_grading = GradingRunStore.mark_grading
    mark_failed = False

    def fail_first_mark(self, item_id):
        nonlocal mark_failed
        if not mark_failed:
            mark_failed = True
            raise OSError("synthetic run item start write failure")
        return mark_grading(self, item_id)

    def fail_pending_ledger_write(self, item_id, status, **kwargs):
        if status == "pending" and kwargs.get("result_id") is not None:
            raise OSError("synthetic grading ledger write failure")
        return write_item(self, item_id, status, **kwargs)

    monkeypatch.setattr(GradingRunStore, "set_item_status", fail_pending_ledger_write)
    monkeypatch.setattr(GradingRunStore, "mark_grading", fail_first_mark)
    for event in service.run_session_grading(**inputs):
        events.append(event)
        if event.get("event") == "grading_started" and event["current"] == 1:
            assert store.request_pause(session_id)
            assert store.latest(session_id).state == "pause_requested"

    run = store.latest(session_id)
    assert run.state == "paused"
    assert events[-1]["event"] == "session_paused"
    assert events[-1]["run_record_write_failed"] is True
    paused_counts = store.counts(run.id)
    partial = db.results.get_student_result_for_retry(session_id, 2)
    assert partial["raw_json"]["deferred_question_ids"] == ["Q2"]
    assert [(row["question_id"], row["score_awarded"]) for row in partial["details"]] == [("Q1", 1.0)]
    first = db.results.get_student_result_for_retry(session_id, 1)
    detail_id = db.results.get_result_details(first["result_id"])[0]["detail_id"]
    db.reviews.confirm_teacher_score_locks(session_id, "TEST-pause-batch", [{
        "student_id": 1, "question_id": "Q1", "score_awarded": 0.0, "max_score": 1.0,
        "deduction_reason": "测试教师最终分", "source_target_type": "session_detail",
        "source_target_id": detail_id, "expected_revision": 0,
    }])
    locks = db.reviews.list_teacher_score_locks(session_id, "TEST-pause-batch")

    monkeypatch.setattr(GradingRunStore, "set_item_status", write_item)
    resumed_events = list(service.run_session_grading(**inputs, resume_run_id=run.id))

    assert {key: paused_counts[key] for key in ("graded", "pending", "failed")} == {
        "graded": 1, "pending": 1, "failed": 0,
    }
    assert resumed_events[-1]["event"] == "session_completed"
    assert model_requests == [(1, "Q1"), (1, "Q2"), (2, "Q1"), (2, "Q2")]
    assert store.latest(session_id).id == run.id
    assert store.counts(run.id)["graded"] == 2
    assert db.reviews.list_teacher_score_locks(session_id, "TEST-pause-batch") == locks
    preserved = db.results.get_student_result_for_retry(session_id, 1)
    assert (preserved["result_id"], preserved["paper_id"]) == (first["result_id"], first["paper_id"])
    scores = {row["student_id"]: row for row in db.results.get_session_results(session_id)}
    assert {student_id: row["student_score"] for student_id, row in scores.items()} == {1: 1.0, 2: 2.0}
    assert scores[2]["result_id"] == partial["result_id"]
    assert "deferred_question_ids" not in scores[2]["raw_json"]
    assert [(row["question_id"], row["score_awarded"]) for row in db.results.get_result_details(scores[2]["result_id"])] == [
        ("Q1", 1.0), ("Q2", 1.0),
    ]


def test_cancel_discards_unpublished_batch_results(grading_pause_resume_patched, tmp_path, monkeypatch):
    db, session_id = grading_pause_resume__seed(tmp_path, [(1, "stu1")])
    group = grading_pause_resume__make_group(tmp_path, "stu1", 1, b"paper-1")
    monkeypatch.setattr(
        grading_service,
        "_apply_manual_decisions",
        lambda _analysis, _decisions, _students: [group],
    )
    monkeypatch.setattr(db.templates, "is_template_ready", lambda _session_id: True)
    started = threading.Event()
    release = threading.Event()
    cancelled = threading.Event()

    def blocking_batch(**kwargs: Any) -> AIBatchRunResult:
        started.set()
        assert release.wait(3)
        return grading_pause_resume__batch_result_for_groups(kwargs["paper_groups"], paused=True)

    monkeypatch.setattr(grading_service, "run_ai_batch_grading", blocking_batch)
    events: list[dict[str, Any]] = []
    errors: list[BaseException] = []

    def consume() -> None:
        try:
            events.extend(
                grading_pause_resume__service(db).run_session_grading(
                    session_id=session_id,
                    exams_dir=tmp_path,
                    rubric_path=tmp_path / "rubric.json",
                    answer_key_path=tmp_path / "answer.json",
                    scan_analysis={"groups": [], "issues": []},
                    grading_mode="ai",
                    enhance_images=False,
                    should_cancel=cancelled.is_set,
                )
            )
        except BaseException as exc:  # pragma: no cover - asserted below
            errors.append(exc)

    worker = threading.Thread(target=consume)
    worker.start()
    started_in_time = started.wait(3)
    cancelled.set()
    release.set()
    worker.join(5)

    assert started_in_time, errors
    assert not worker.is_alive()
    assert errors == []
    assert any(event.get("event") == "session_cancelled" for event in events)
    with db._connect() as conn:
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM session_results WHERE session_id = ?",
                (session_id,),
            ).fetchone()[0]
            == 0
        )
        assert (
            conn.execute(
                "SELECT processing_status FROM exam_papers WHERE session_id = ?",
                (session_id,),
            ).fetchone()[0]
            == "pending"
        )
    run = GradingRunStore(db.db_path).latest(session_id)
    assert run is not None
    assert run.state == "failed"


def test_supplement_grades_only_new_sources_without_clearing_prior_results(
    grading_pause_resume_patched,
    tmp_path,
    monkeypatch,
):
    from dataclasses import replace

    db, session_id = grading_pause_resume__seed(tmp_path, [(1, "stu1"), (2, "stu2")])
    scan_dir = tmp_path / "exams" / f"session_{session_id}" / "scans"
    scan_dir.mkdir(parents=True)
    first = grading_pause_resume__make_group(scan_dir, "stu1", 1, b"paper-one")
    second = grading_pause_resume__make_group(scan_dir, "stu2", 2, b"paper-two")
    visible_groups = [first]
    monkeypatch.setattr(
        grading_service,
        "_apply_manual_decisions",
        lambda _analysis, _decisions, _students: list(visible_groups),
    )
    monkeypatch.setattr(db.templates, "is_template_ready", lambda _session_id: True)

    first_events = list(
        grading_pause_resume__service(db).run_session_grading(
            session_id=session_id,
            exams_dir=tmp_path,
            rubric_path=tmp_path / "rubric.json",
            answer_key_path=tmp_path / "answer.json",
            scan_analysis={"groups": [], "issues": []},
            grading_mode="ai",
            enhance_images=False,
        )
    )
    assert any(event.get("event") == "graded" for event in first_events)
    run = GradingRunStore(db.db_path).latest(session_id)
    assert run is not None and run.state == "completed"
    assert grading_pause_resume_patched.call_count == 1

    old_root = Path(tmp_path.anchor) / "TEST-previous-installation" / "user_data"
    with db._connect() as conn:
        conn.execute("UPDATE exam_papers SET front_image = ?, back_image = ? WHERE session_id = ?", (
            str(old_root / first.front_image.relative_to(tmp_path)),
            str(old_root / first.back_image.relative_to(tmp_path)), session_id,
        ))
    visible_groups[:] = [first, replace(
        second, front_image=old_root / second.front_image.relative_to(tmp_path),
        back_image=old_root / second.back_image.relative_to(tmp_path),
    )]
    run_batch = grading_service.run_ai_batch_grading
    supplement_sources = []

    def record_supplement_sources(**kwargs):
        supplement_sources.extend((group.front_image, group.back_image) for group in kwargs["paper_groups"])
        return run_batch(**kwargs)

    monkeypatch.setattr(grading_service, "run_ai_batch_grading", record_supplement_sources)
    supplement_events = list(
        grading_pause_resume__service(db).run_session_grading(
            session_id=session_id,
            exams_dir=tmp_path,
            rubric_path=tmp_path / "rubric.json",
            answer_key_path=tmp_path / "answer.json",
            scan_analysis={"groups": [], "issues": []},
            grading_mode="ai",
            enhance_images=False,
            supplement_only=True,
            supplement_run_id=run.id,
        )
    )

    assert [event["student_name"] for event in supplement_events if event["event"] == "paper_skipped"] == ["stu1"]
    assert sum(event.get("event") == "graded" for event in supplement_events) == 1
    assert supplement_sources == [(second.front_image, second.back_image)]
    assert grading_pause_resume_patched.call_count == 2
    with db._connect() as conn:
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM exam_papers WHERE session_id = ?",
                (session_id,),
            ).fetchone()[0]
            == 2
        )
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM session_results WHERE session_id = ?",
                (session_id,),
            ).fetchone()[0]
            == 2
        )
    refreshed = GradingRunStore(db.db_path).latest(session_id)
    assert refreshed is not None and refreshed.id == run.id
    assert refreshed.state == "completed"
    assert GradingRunStore(db.db_path).counts(run.id)["graded"] == 2

    # 补批列表支持顶层完整性记录和需要按旧题号重算的合并给分。
    with db._connect() as conn:
        first_id, second_id = (row[0] for row in conn.execute(
            "SELECT id FROM session_results WHERE session_id=? ORDER BY id", (session_id,)
        ))
        conn.executemany("UPDATE session_results SET raw_json=? WHERE id=?", [
            (json.dumps({"status": "incomplete", "missing_question_ids": ["Q1"],
                         "affected_major_question_ids": ["Q1"],
                         "grading_completeness": {"status": "complete"},
                         "grading_retry_attempts": [{"error": "TEST 作答页暂缺"}]}), first_id),
            (json.dumps({"combined_scores": {"G": {"question_ids": ["Q10(1)", "Q10-2"], "score": 7}},
                         "detail_metadata": {"Q1": {"student_answer": "TEST 学生作答正文"}}}), second_id),
        ])
        conn.execute("DELETE FROM session_details WHERE result_id=?", (second_id,))
    rubric = {"questions": [{"question_id": "Q1", "max_score": 5}, {
        "question_id": "Q10", "parts": [
            {"part_id": "Q10(P1)", "part_score": 5}, {"part_id": "Q10(P2)", "part_score": 5},
        ],
    }]}
    pending = db.results.list_incomplete_results(session_id, rubric=rubric)
    assert [(row["result_id"], row["missing_question_ids"], row["affected_major_question_ids"])
            for row in pending] == [(first_id, ["Q1"], ["Q1"]), (second_id, ["Q1"], ["Q1"])]
    assert pending[0]["retry_attempt_count"] == 1
    assert pending[0]["last_failure_reason"] == "TEST 作答页暂缺"

    # 返回卷键追加分隔符尾巴时按已知键本地接收；学生号不符或前缀歧义仍判未知。
    from backend.scan_grading.ai_batch_grading_service import (
        MajorQuestionSpec,
        validate_ai_major_response,
    )
    key = f"paper_001_student_1_{'a' * 64}"
    spec = MajorQuestionSpec(
        question_id="Q1", detail_question_ids=["Q1"],
        rubric={}, answer_key={}, max_score=5.0)
    manifest = {"items": [{"paper_key": key, "student_id": 1,
                           "target_detail_question_ids": ["Q1"]}]}
    detail = {"question_id": "Q1", "score_awarded": 5.0, "confidence_score": 100}
    accepted, failed = validate_ai_major_response(
        {"question_id": "Q1", "items": [
            {"paper_key": f"{key}.pdf_40-39", "student_id": 1,
             "grading_details": [detail]}]},
        manifest, spec)
    assert [item["paper_key"] for item in accepted] == [key]
    accepted, failed = validate_ai_major_response(
        {"question_id": "Q1", "items": [
            {"paper_key": f"{key}.pdf_40-39", "student_id": 2,
             "grading_details": [detail]}]},
        manifest, spec)
    assert accepted == []
    assert {entry["reason"] for entry in failed} >= {"unknown_paper_key"}
    ambiguous = {"items": [
        {"paper_key": "paper_1", "student_id": 1, "target_detail_question_ids": ["Q1"]},
        {"paper_key": "paper_1_x", "student_id": 1, "target_detail_question_ids": ["Q1"]},
    ]}
    accepted, failed = validate_ai_major_response(
        {"question_id": "Q1", "items": [
            {"paper_key": "paper_1_x.pdf", "student_id": 1,
             "grading_details": [detail]}]},
        ambiguous, spec)
    assert accepted == []
    assert any(entry["reason"] == "unknown_paper_key" for entry in failed)


def _three_root_answer_steps():
    from question_bank.parsers.type_detector import source_question_tasks
    from question_bank.solution_evidence.contracts import QuestionSolutionEvidence
    from question_bank.solution_evidence.normalization import SourceTaskContractError, normalize_model_solution_evidence
    from question_bank.training_criteria.analysis import rubric_skeleton_from_solution_evidence

    roots = ["x=-2", "x=1", "x=3"]
    part = {"label": "1", "response_mode": "short_answer_points", "canonical_answer": " 或 ".join(roots),
            "full_answer": "由零乘积性质得到三个根。", "evidence_points": [
                {"target": "填出 " + root, "observable_evidence": root, "answer_anchor": root} for root in roots]}
    args = dict(question_id=36, expected_tasks=source_question_tasks("（1）方程的全部根是____。"), taxonomy_contract={})
    with pytest.raises(SourceTaskContractError, match="只有 1 个答案位置"):
        normalize_model_solution_evidence({"parts": [part]}, question_type="fill_blank", **args)
    normalized = normalize_model_solution_evidence({"parts": [part]}, question_type="calculation", **args)
    evidence = QuestionSolutionEvidence.from_model_dict(normalized.payload, question_id=36,
                                                        source_content_hash="a" * 64, resolver=None)
    steps = rubric_skeleton_from_solution_evidence(evidence)["parts"][0]["steps"]
    assert [step["required_elements"] for step in steps] == [["x=-2"], ["x=1"], ["x=3"]]
    return [{**step, "step_score": 1} for step in steps]


def _check_model_alternatives_against_canonical_answer():
    from copy import deepcopy

    from backend.config_generation.normalization import normalize_new_generated_config_payload
    from backend.scan_grading.answer_normalizer import match_fill_blank_answer
    from backend.scan_grading.objective_batch_recognition_service import build_objective_question_specs

    generated_config = {
        "rubric": {"questions": [
            {"question_id": "Q1", "question_type": "fill_blank", "max_score": 3, "parts": [{
                "part_id": "Q1", "part_score": 3, "response_mode": "exact_objective", "steps": [{
                    "step_id": "Q1", "step_score": 3, "core_goal": "写出方程的解", "answer_kind": "fixed",
                    "required_elements": ["x=2"], "equivalent_rules": ["x=3", "4/2=x"],
                }],
            }]},
            {"question_id": "Q2", "question_type": "fill_blank", "max_score": 3},
        ]},
        "answer_key": {"questions": [
            {"question_id": "Q1", "canonical_answer": "x=2",
             "accepted_forms": ["x=3", "3＝x", "4/2=x"]},
            {"question_id": "Q2", "canonical_answer": "1/2", "accepted_forms": ["0.5"]},
        ]},
    }
    saved_config = deepcopy(generated_config)
    saved_config["rubric"]["questions"].append({"question_id": "Q3", "question_type": "fill_blank", "max_score": 3})
    saved_config["answer_key"]["questions"].append({
        "question_id": "Q3", "canonical_answer": "x=2", "accepted_forms": ["x=3"], "_manual_accepted_forms": True,
    })
    normalize_new_generated_config_payload(generated_config)
    new_forms = generated_config["answer_key"]["questions"][0]["accepted_forms"]
    assert {"x=3", "3＝x"}.isdisjoint(new_forms)
    new_step = generated_config["rubric"]["questions"][0]["parts"][0]["steps"][0]
    assert new_step["equivalent_rules"] == ["4/2=x"]

    cases = (("Q1", "x=3", 0), ("Q1", "3＝x", 0), ("Q1", "4/2=x", 3),
             ("Q2", "1/2", 3), ("Q2", "0.5", 3))
    for config, expected in ((saved_config, (*cases, ("Q3", "x=3", 3))), (generated_config, cases)):
        specs = build_objective_question_specs(
            0, config["rubric"], config["answer_key"], allow_legacy_sources=False,
        )
        by_id = {spec.question_id: spec for spec in specs}
        grading_step = by_id["Q1"].rubric["parts"][0]["steps"][0]
        assert grading_step["equivalent_rules"] == ["4/2=x"]
        for qid, recognized, expected_score in expected:
            matched = match_fill_blank_answer(recognized, by_id[qid].standard_answer)["matched"]
            assert bool(matched) == bool(expected_score), (qid, recognized, by_id[qid].standard_answer)


def _check_system_solution_grading():
    from copy import deepcopy

    from backend.scan_grading.ai_batch_grading_service import MajorQuestionSpec, validate_ai_major_response

    canonical = r"$\begin{cases} x=0.5 \\ y=2 \end{cases}$"
    rubric = {"questions": [{"question_id": "Q38", "question_type": "calculation",
        "max_score": 5, "parts": [{"part_id": "Q38", "part_score": 5,
        "response_mode": "process_required", "steps": [
            {"step_id": "S1", "core_goal": "消元", "step_score": 2},
            {"step_id": "S2", "core_goal": "写出方程组的解", "answer_anchor": canonical, "step_score": 3},
        ]}]}]}
    spec = MajorQuestionSpec(
        question_id="Q38", detail_question_ids=["Q38"], rubric=rubric, max_score=5,
        answer_key={"questions": [{"question_id": "Q38", "canonical_answer": canonical}]},
    )
    cases = [
        (r"$\begin{cases} y=2 \\ x=\frac{1}{2} \end{cases}$", "", False, 5, 3, 0),
        ("x＝1/2，y＝2", "", True, 4, 3, 1),
        ("x=0.5, y=2", "未写大括号", False, 4, 3, 1),
        ("(x,y)=(0.5,2)", "", False, 2, 0, 0),
        ("(0.5,2)", "", False, 2, 0, 0),
    ]
    manifest = {"items": []}
    replies = {"question_id": "Q38", "items": []}
    for index, (written, missing, simplified_flag, _, _, _) in enumerate(cases, start=1):
        paper_key = f"TEST-system-{index}"
        manifest["items"].append({"paper_key": paper_key, "student_id": index,
                                  "target_detail_question_ids": ["Q38"]})
        result_step = {"step_id": "S2", "achievement": "none" if missing else "full",
                       "score_awarded": 0 if missing else 3, "student_evidence": written,
                       "missing_or_error": missing, "reason": missing or "给出各变量的值"}
        detail = {
            "question_id": "Q38", "confidence_score": 100, "score_awarded": 2 + result_step["score_awarded"],
            "observed_answer": "2x=1\n" + written, "step_assessments": [
                {"step_id": "S1", "achievement": "full", "score_awarded": 2,
                 "student_evidence": "2x=1", "reason": "消元正确"},
                result_step,
            ],
        }
        if simplified_flag:
            detail["final_answer_simplification"] = {
                "required": True, "equivalent": True, "simplified": False,
                "student_evidence": written, "requirement_evidence": "按规范写出结果",
            }
        replies["items"].append({"paper_key": paper_key, "student_id": index, "grading_details": [detail]})
    parameter_reply = deepcopy(replies["items"][2])
    accepted, failed = validate_ai_major_response(replies, manifest, spec)
    assert failed == []
    assert [
        (item["details"][0].score_awarded, item["metadata"][0]["step_assessments"][1]["score_awarded"],
         item["metadata"][0]["presentation_deduction"])
        for item in accepted
    ] == [(score, final_step, deduction) for _, _, _, score, final_step, deduction in cases]
    assert all(item["metadata"][0]["step_assessments"][0]["score_awarded"] == 2 for item in accepted)
    assert accepted[1]["details"][0].error_category == "表达不规范"

    # 联立求参数的中间值可直接写“解得”，不能再按独立方程组答案扣大括号分。
    parameters = deepcopy(spec)
    parameter_part = parameters.rubric["questions"][0]["parts"][0]
    parameter_answer = r"$\begin{cases} k=2 \\ b=1 \end{cases}$"
    parameters.answer_key["questions"][0]["canonical_answer"] = parameter_answer
    parameter_part["steps"][0]["core_goal"] = "列出联立关系"
    parameter_part["steps"][1].update(core_goal="求 k 和 b 的值", answer_anchor=parameter_answer)
    solution_step = parameter_reply["grading_details"][0]
    solution_step.update(score_awarded=5, observed_answer="k+b=3，2k+b=5，解得 k=2, b=1")
    solution_step["step_assessments"][0].update(student_evidence="k+b=3，2k+b=5", reason="列式正确")
    solution_step["step_assessments"][1].update(achievement="full", score_awarded=3,
        student_evidence="k=2, b=1", missing_or_error="", reason="参数值正确")
    for kind, calculation, deduction in (
        ("general", False, 0), ("values", False, 0), ("values", True, 1), ("system", False, 1),
    ):
        parameter_part["equation_policy"] = dict(kind=kind, require_setup=False,
            require_conclusion=False, require_calculation=calculation, require_selection=False)
        accepted, failed = validate_ai_major_response(dict(question_id="Q38", items=[deepcopy(parameter_reply)]),
            dict(items=[manifest["items"][2]]), parameters)
        assert not failed and accepted[0]["details"][0].score_awarded == 5 - deduction, (kind, calculation)
        assert accepted[0]["metadata"][0]["presentation_deduction"] == deduction

    # 同一大题的实际结论、代数值和整数方案采用各自的要求，书写分独立于数学步骤。
    from types import SimpleNamespace
    from backend.equation_policy import configure_equation_parts
    from backend.scan_grading.ai_batch_grading_service import build_ai_major_prompt, build_major_question_specs
    from backend.scan_grading.equation_checks import uses_checks
    from backend.scan_grading.scoring_prompt_rules import major_response_format

    labels = ["求两种票价", "求 x 和 y 的值", "列出所有整数方案"]
    ids = [f"Q8(P{i})" for i in range(1, 4)]
    parts = [dict(part_id=qid, evidence_part_id=f"part-{i}", response_mode="process_required",
                  part_score=6, steps=[dict(step_id="S1", step_score=3, core_goal="列式"),
                                      dict(step_id="S2", step_score=3, core_goal="求值")])
             for i, qid in enumerate(ids, 1)]
    config = {"rubric": {"questions": [dict(question_id="Q8", question_type="calculation",
                                            parts=parts, max_score=18)]}}
    evidence = [SimpleNamespace(part_id=f"part-{i}", label=f"（{i}）", full_answer="列方程组，解得。",
                                evidence_points=[]) for i in range(1, 4)]
    tasks = [dict(label=str(i), tasks=[dict(kind="求指定量", application=True, grid=False, basis=t)])
             for i, t in enumerate(labels, 1)]
    item = SimpleNamespace(source_question_ref="Q8", reused_from_question_id=None, essay_tasks=tasks,
                           solution_evidence=SimpleNamespace(parts=evidence), tag_analysis={})
    block = dict(question_id="Q8", question_text="".join(f"（{i}）{t}。" for i, t in enumerate(labels, 1)))
    configure_equation_parts(config, [item], [block], {})
    assert [p["equation_policy"]["kind"] for p in parts] == ["application", "values", "plans"]
    assert not parts[2]["equation_policy"]["require_selection"]
    assert not parts[0]["equation_policy"]["require_calculation"]
    spec, = build_major_question_specs(config["rubric"], {})
    assert uses_checks(spec)
    instructions, static, _ = build_ai_major_prompt(spec, {"items": []})
    assert "列对方程组再直接写解得" in instructions and "清单本身是有效作答" in instructions
    assert "equation_policy" in static and "conclusion_evidence" in instructions
    schema = major_response_format(with_equations=True)["schema"]["properties"]["items"]["items"]
    assert "equation_check" in schema["properties"]["grading_details"]["items"]["required"]
    qid = ids[0]
    equations = "{x+y=13,2x+y=21}"
    solution = "解得{x=8,y=5}"

    def grade(qid, setup, conclusion, text, *, check=True, step_loss="", only_answer=False, start=None):
        if start is None:
            start = "甲票每张x元，乙票每张y元" if setup == "present" else ""
        detail = dict(question_id=qid, score_awarded=6, confidence_score=100,
                      observed_answer=start + equations + solution + text,
                      step_assessments=[dict(part_id=qid, step_id=f"S{i}", achievement="full",
                                             score_awarded=3, student_evidence=w, reason="关系或数值正确")
                                        for i, w in enumerate((equations, solution), 1)])
        if step_loss:
            detail["step_assessments"][1].update(achievement="none", score_awarded=0,
                missing_or_error=step_loss, reason=step_loss)
            detail["score_awarded"] = 3
        if only_answer:
            detail.update(observed_answer=solution, answer_only_correct=True, score_awarded=1)
            for step in detail["step_assessments"]:
                step.update(achievement="none", score_awarded=0, student_evidence="",
                            missing_or_error="只有正确结论，没有列式", reason="未见独立过程")
        if check:
            detail["equation_check"] = dict(setup=setup, setup_evidence=start or equations,
                conclusion=conclusion, conclusion_evidence=text or solution, unit="correct")
        reply = dict(question_id="Q8", items=[dict(paper_key="sample", student_id=1, grading_details=[detail])])
        request = dict(items=[dict(paper_key="sample", student_id=1, target_detail_question_ids=[qid])])
        accepted, failed = validate_ai_major_response(reply, request, spec)
        assert failed == []
        metadata = accepted[0]["metadata"][0]
        expected_steps = [0, 0] if only_answer else [3, 0 if step_loss else 3]
        assert [s["score_awarded"] for s in metadata["step_assessments"]] == expected_steps
        return (accepted[0]["details"][0].score_awarded, metadata["presentation_deduction"],
                metadata["needs_human_review"])

    statement = "∴甲票每张8元，乙票每张5元"
    assert grade(qid, "present", "present", statement) == (6, 0, False)
    assert grade(qid, "missing", "present", statement) == (5, 1, False)
    assert grade(qid, "present", "missing", "") == (5, 1, False)
    assert grade(qid, "missing", "missing", "") == (4, 2, False)
    assert grade(qid, "present", "reversed", "答：甲票5元，乙票8元") == (5, 1, True)
    assert grade(qid, "present", "unclear", "") == (6, 0, True)
    assert grade(qid, "present", "present", "", check=False) == (6, 0, True)
    assert grade(ids[1], "not_applicable", "not_applicable", "", check=False) == (6, 0, False)
    assert grade(qid, "present", "missing", statement) == (6, 0, True)
    assert grade(qid, "present", "missing", "∴x=8,y=5") == (5, 1, False)
    assert grade(qid, "present", "present", "∴x=8,y=5") == (6, 0, True)
    assert grade(qid, "present", "present", statement, start=equations) == (6, 0, True)
    assert grade(qid, "missing", "present", statement, start="甲票每张x元，乙票每张y元") == (6, 0, True)
    assert grade(qid, "present", "missing", "未写答句") == (6, 0, True)
    assert grade(qid, "missing", "missing", "", only_answer=True) == (1, 0, False)
    assert grade(qid, "present", "present", statement, step_loss="未写消元过程") == (3, 0, True)
    assert grade(qid, "present", "missing", "", step_loss="未写答句") == (3, 0, True)
    assert grade(qid, "present", "missing", "", step_loss="只列出方程，未求值") == (3, 0, False)
    assert grade(qid, "present", "missing", "", step_loss="结果计算错误") == (3, 0, False)
    assert grade(qid, "present", "reversed", "答：甲票5元，乙票8元", step_loss="结果错误") == (3, 0, False)
    assert grade(qid, "missing", "missing", "", step_loss="结果错误") == (2, 1, False)
    assert grade(qid, "missing", "missing", "", step_loss="未写设元说明") == (3, 0, True)
    assert grade(qid, "present", "missing", "甲票每张8元，乙票每张5元") == (6, 0, True)
    assert grade(ids[2], "not_applicable", "missing", "") == (5, 1, False)
    assert grade(ids[2], "not_applicable", "present", "甲方案和乙方案", step_loss="未说明筛选过程") == (3, 0, True)
    assert grade(ids[2], "not_applicable", "present", "甲方案和乙方案", step_loss="费用相加出错") == (3, 0, False)
    explicit = dict(block, question_text="（1）求票价，写出详细求解过程。（2）求x和y的值。（3）列全方案并说明筛选依据。")
    configure_equation_parts(config, [item], [explicit], {})
    assert parts[0]["equation_policy"]["require_calculation"] and parts[2]["equation_policy"]["require_selection"]
    assert grade(ids[2], "not_applicable", "present", "甲方案和乙方案", step_loss="未说明筛选过程") == (3, 0, False)

    # 含费用最优目标的枚举题分开计算各方案、完整性、比较和结果。
    assert not parts[2].get("requires_plan_enumeration")
    choice_only = dict(block, question_text="（1）求票价。（2）求x和y的值。（3）已给两种方案，写出费用最低的方案。")
    configure_equation_parts(config, [item], [choice_only], {})
    assert not parts[2].get("requires_plan_enumeration")
    limited = dict(block, question_text="（1）求票价。（2）求x和y的值。（3）最多可买5件。列出所有方案并说明理由。")
    configure_equation_parts(config, [item], [limited], {})
    assert not parts[2].get("requires_plan_enumeration") and parts[2]["equation_policy"]["require_selection"]
    goals = ["建立方案约束 订单数量", "列出可行方案 甲1乙3", "列出可行方案 甲2乙2",
             "列出可行方案 甲3乙1", "列全3种方案", "比较各方案费用", "确定最优结果 最低费用"]
    part = parts[2]
    values = [2, 1, 1, 1, 2, 2, 1]
    part.update(part_score=10, steps=[dict(step_id=f"S{n}", step_score=v, core_goal=g)
                for n, (v, g) in enumerate(zip(values, goals), 1)])
    config["rubric"]["questions"][0]["max_score"] = 22
    tasks[2]["tasks"][0].update(kind="解不等式组", basis="列出所有方案并选费用最低的方案")
    evidence[2].evidence_points = [SimpleNamespace(target=g) for g in goals]
    opt = dict(block, question_text="（1）求票价。（2）求x和y的值。（3）列出所有方案，选择费用最低的并说明理由。")
    configure_equation_parts(config, [item], [opt], {})
    assert part["requires_plan_enumeration"] and not part["equation_policy"]["require_selection"]
    spec, = build_major_question_specs(config["rubric"], {})
    assert "同一方案重复出现只计一次" in build_ai_major_prompt(spec, {"items": []})[0]

    def check_options(credits, expected, *, duplicate=False, review=False):
        excerpts = ["x+y=4", "甲1乙3", "甲1乙3" if duplicate else "甲2乙2", "甲3乙1",
                    "共三种", "7<8<9", "最少7元"]
        steps = [dict(part_id=ids[2], step_id=f"S{j}", achievement="full" if v else "none",
                      score_awarded=v, student_evidence=excerpt if v else "",
                      missing_or_error="" if v else "未给出对应成果", reason="核对数量及费用")
                 for j, (v, excerpt) in enumerate(zip(credits, excerpts, strict=True), 1)]
        detail = dict(question_id=ids[2], score_awarded=sum(credits), confidence_score=99,
                      observed_answer="设甲x件、乙y件。" + "，".join(s["student_evidence"] for s in steps),
                      step_assessments=steps, equation_check=dict(setup="present", setup_evidence="设甲x件、乙y件",
                      conclusion="present", conclusion_evidence="甲1乙3", unit="correct"))
        reply = dict(question_id="Q8", items=[dict(paper_key="sample", student_id=1, grading_details=[detail])])
        request = dict(items=[dict(paper_key="sample", student_id=1, target_detail_question_ids=[ids[2]])])
        accepted, failed = validate_ai_major_response(reply, request, spec)
        assert not failed and accepted[0]["details"][0].score_awarded == expected
        assert accepted[0]["metadata"][0]["needs_human_review"] is review

    check_options([2, 1, 1, 0, 0, 0, 0], 4)
    check_options([2, 1, 1, 1, 2, 2, 0], 9)
    check_options([2, 1, 1, 1, 2, 0, 1], 8)
    check_options([2, 1, 1, 0, 2, 0, 0], 6, review=True)
    check_options(values, 10, duplicate=True, review=True)
    check_options(values, 10)

    from backend.scan_grading.equation_checks import assess_writing, uses_verification
    from question_bank.essay_tasks import PARENT, TASK_REQUIREMENTS

    # 仅列举时以方案产出判定是否查答句。只列约束和漏列均保留已得分，不提示缺答。
    listing = part["steps"][:5]
    for outputs in (listing[1:], [listing[1]], [listing[-1]], [dict(listing[-1], core_goal="写出全部采购方案")]):
        rubric_steps = [listing[0], *outputs]
        for earned in sorted({0, len(outputs) - 1, len(outputs)}):
            complete = earned == len(outputs)
            assessments = [dict(step_id=s["step_id"], achievement="full" if i <= earned else "none",
                                score_awarded=s["step_score"] if i <= earned else 0)
                           for i, s in enumerate(rubric_steps)]
            score = sum(s["score_awarded"] for s in assessments)
            check = dict(setup="not_applicable", conclusion="present" if complete else "not_applicable",
                         conclusion_evidence="甲1乙3，甲2乙2，甲3乙1" if complete else "", unit="not_applicable")
            detail = dict(step_assessments=assessments, equation_check=check)
            assert assess_writing(part["equation_policy"], detail, score, rubric_steps=rubric_steps) == (0, [], [])
            assert detail["equation_check"]["conclusion"] == check["conclusion"]
            if complete:
                detail["equation_check"] = dict(check, conclusion="reversed", conclusion_evidence="答：第一种甲3件、乙1件")
                charged, _, concerns = assess_writing(part["equation_policy"], detail, score, rubric_steps=rubric_steps)
                assert charged == 1 and concerns

    assert len(PARENT) == 23 and set(TASK_REQUIREMENTS) == set(PARENT)
    item.reused_from_question_id = 123
    item.tag_analysis["part_features"] = [{"part_id": "part-2", "cases": 1}]
    for variables in ("m", "a、b、c", "a，b和c"):
        prompt = dict(block, question_text=f"（1）求{variables}的值。（2）求函数关系式。（3）列全方案。")
        configure_equation_parts(config, [item], [prompt], {})
        assert parts[0]["equation_policy"]["kind"] == "values"
        assert not parts[0]["equation_policy"]["require_conclusion"]
    tasks[0]["tasks"] = [dict(kind="解方程", application=False, object="分式", grid=False, basis="解分式方程")]
    tasks[1]["tasks"] = [dict(kind=k, application=False, grid=False, basis=k)
                         for k in ("求函数关系式", "几何求量", "判断并说明理由", "函数作图")]
    tasks[2]["tasks"] = [dict(kind="解不等式组", application=True, grid=False, basis="列出所有方案")]
    evidence[2].evidence_points = []
    parts[2]["steps"] = [dict(step_id="S1", core_goal="列不等式组", step_score=2),
                         dict(step_id="S2", core_goal="列出方案", step_score=3)]
    mixed = dict(block, question_text="（1）解分式方程。（2）求函数关系式，作图并说明理由。（3）最多买5件，列出所有方案。")
    configure_equation_parts(config, [item], [mixed], {})
    assert parts[0]["equation_policy"]["require_calculation"]
    assert not parts[1]["equation_policy"]["require_calculation"]
    assert not parts[2].get("requires_plan_enumeration")
    assert all(term in " ".join(parts[1]["task_requirements"]) for term in ("取值范围", "几何依据", "判断结论", "关键点", "分支"))
    assert not parts[2]["equation_policy"]["require_calculation"]
    spec, = build_major_question_specs(config["rubric"], {})
    assert uses_verification(spec) and "verification_evidence" in build_ai_major_prompt(spec, {"items": []})[0]
    policy = parts[0]["equation_policy"]
    assert policy["require_verification"] and not policy["require_setup"] and not policy["require_conclusion"]
    for status, evidence_text, deduction, review in (
        ("missing", "x=2", 1, False), ("invalid", "x=2或x=1", 1, False),
        ("missing", "经检验，x=2是原方程的解", 0, True), ("unclear", "", 0, True),
    ):
        result = dict(step_id="S2", achievement="full", score_awarded=3)
        detail = dict(step_assessments=[result], equation_check=dict(verification=status, verification_evidence=evidence_text))
        charged, _, concerns = assess_writing(policy, detail, 3, rubric_steps=parts[0]["steps"])
        assert charged == deduction and bool(concerns) is review
    steps = [*parts[0]["steps"], dict(step_id="S3", core_goal="验根", step_score=1)]
    detail = dict(step_assessments=[result, dict(step_id="S3", achievement="none", score_awarded=0, reason="未验根")],
                  equation_check=dict(verification="missing", verification_evidence="x=2"))
    assert assess_writing(policy, detail, 3, rubric_steps=steps) == (0, [], [])
    partial = dict(step_assessments=[result, dict(step_id="S3", achievement="none", score_awarded=0)],
                   equation_check=dict(conclusion="missing", conclusion_evidence="甲=8"))
    parallel = [dict(step_id="S2", core_goal="求甲"), dict(step_id="S3", core_goal="求乙")]
    application = dict(policy, require_conclusion=True, require_verification=False)
    assert assess_writing(application, partial, 3, rubric_steps=parallel) == (0, [], [])


def _check_step_selection():
    from backend.scan_grading.ai_batch_grading_service import MajorQuestionSpec
    from backend.scan_grading.compact_grading_prompt import compact_plan
    from backend.scan_grading.operation_labels import SHORT_LABELS
    from backend.scan_grading.operation_evidence import retain_operations
    from question_bank.taxonomy.key_step_aspects import ASPECTS, REFINED, match_aspect
    from question_bank.taxonomy.key_step_matching import StepIndex, public_index

    prefix = "sk_bnu24_math_"

    def select(text, *, index=None, tags=None):
        spec = MajorQuestionSpec("Q", ["Q"], {"stem_summary": text}, {}, 1)
        plan = compact_plan(spec, tags, index=index)
        assert len(plan.operations) == len(set(plan.operations)) <= 8
        return {key.removeprefix(prefix) for key in plan.operations}

    for task, expected in (
        ("区分样本与总体，判断抽样代表性", "g7_upper_6_2_971"),
        ("树状图求两次抽取的概率", "g7_lower_3_3_101"),
        ("用尺规作线段的垂直平分线", "g7_lower_5_2_201"),
        ("两种票价和总收入，列出等量关系", "g8_upper_5_3_201"),
        ("根据图像求一次函数的解析式", "g8_upper_4_3_206"),
        ("用样本估计总体人数", "g8_upper_6_3_203"),
        ("解分式方程并排除增根", "g8_lower_5_3_902"),
        ("不等式两边同除以负数", "g8_lower_2_1_901"),
        ("用配方法求抛物线的顶点", "g9_upper_5_2_901"),
        ("说明为什么这条直线是圆的切线", "g9_lower_3_3_903"),
    ):
        assert expected in select(task)
    forward = select("已知两直线平行，证明同位角相等")
    reverse = select("根据角的关系证明两直线互相平行")
    assert "g7_lower_2_3_101" in forward and "g8_upper_7_3_201" not in forward
    assert "g8_upper_7_3_201" in reverse and "g7_lower_2_3_101" not in reverse
    assert "g8_upper_4_3_206" not in select("用待定系数法求二次函数解析式")
    assert "g7_lower_5_2_103" not in select("尺规作线段垂直平分线")
    assert "g8_upper_6_1_202" not in select("用平方差公式进行化简")
    assert "g8_upper_6_1_202" in select("比较两组数据的方差")
    assert not select("独立完成下列问题", tags={"Q": {"error_type": ["移项"], "prerequisite": ["去分母"]}})
    index = public_index()
    extra = prefix + "g8_lower_4_3_x2b9c0"
    current = StepIndex({**index.names, extra: "用十字相乘分解二次三项式"})
    assert "g8_lower_4_3_x2b9c0" in select("十字相乘法", index=current)
    assert extra in current.select([("A", 16, extra + " " + prefix + "g7_upper_3_2_201")])
    cross = prefix + "g8_lower_4_3_c0f45a3611d3a"
    assert cross[len(prefix):] in select("十字相乘法")
    assert not select("十字相乘法", index=StepIndex({k: v for k, v in index.names.items() if k != cross}))
    assert not select(extra + "0", index=current)
    from integration.question_tag_projection_service import _operation_keys, _type_overlaid_question
    from backend.scan_grading.ai_batch_grading_service import build_ai_major_prompt
    from backend.scan_grading.ai_grader import _normalize_question_tag_context

    parallel = prefix + "g9_upper_3_3_901"
    similar = prefix + "g9_upper_3_1_901"
    judging = prefix + "g9_upper_3_2_902"
    evidence = {"parts": [{"part_id": part, "evidence_points": [{"evidence_point_id": pid}]}
                          for part, pid in [("P1", "p"), ("P2", "other")]]}
    direct = dict(role="direct", resolution_status="resolved", weight=1.0)
    frozen = dict(evidence=evidence, links={
        "p": [dict(direct, stable_key=parallel), dict(direct, stable_key=similar, role="supporting_prerequisite")],
        "other": [dict(direct, stable_key=judging)]})
    from types import SimpleNamespace
    keys = _operation_keys(frozen, {"part_id": "P1"}, ["p", "other"], SimpleNamespace(node=index.names.get),
                           single=False)
    assert keys == (parallel,)
    overlay = _type_overlaid_question(frozen, "type")
    assert [link["stable_key"] for link in overlay["links"]["p"] if link["role"] == "direct"] == ["type"]
    paired = MajorQuestionSpec("Q", ["P1", "P2"], {"parts": [
        dict(part_id="P1", task_requirements=["移项变号"]),
        dict(part_id="P2", task_requirements=["有理数除法"])]}, {}, 2)
    tags = _normalize_question_tag_context({"P1": {"knowledge_point": ["type"], "operation_keys": keys}})
    initial = compact_plan(paired)
    filled = compact_plan(paired, tags)
    for part in paired.detail_question_ids:
        assert initial.choices_for(part).items() <= filled.choices_for(part).items()
    local = next(c for c, (k, _) in filled.choices_for("P1").items() if k == parallel)
    assert local not in filled.choices_for("P2") and len(filled.guidance) <= len(initial.guidance) + 24
    assert not compact_plan(paired, tags, action_parts={"P2"}).choices_for("P1")
    # 前一问已补过动作。另一问还要有本问依据才能再补，原字母和细项都应可用。
    substitute = prefix + "g7_upper_3_1_202"
    overlap = prefix + "g8_lower_2_4_901"
    linked = {"P1": {"operation_keys": [substitute]}, "P2": {"operation_keys": [overlap]}}
    basis = "分别求解再取交集确定公共解"
    for scope, reason, expected in (("P1", basis, False), ("P2", "不允许" + basis, False), ("P2", basis, True)):
        answer = {"parts": [dict(part_id=scope, step_milestones=[dict(justification=reason)])]}
        example = MajorQuestionSpec("Q", ["P1", "P2"], paired.rubric, answer, 2)
        result = compact_plan(example, linked)
        for part in example.detail_question_ids:
            assert initial.choices_for(part).items() <= result.choices_for(part).items()
            offered = {k for k, _ in result.choices_for(part).values()}
            assert (substitute in offered) == (part == "P1")
            assert (overlap in offered) == (part == "P2" and expected)
        assert len(result.guidance) <= len(initial.guidance) + 24
    identical = MajorQuestionSpec("Q", ["P1", "P2"], {"parts": [
        dict(part_id=q, task_requirements=["移项变号"]) for q in ("P1", "P2")]}, answer, 2)
    scoped = compact_plan(identical, linked)
    code = next(c for c, (k, _) in scoped.choices_for("P2").items() if k == overlap)
    assert code not in scoped.choices_for("P1") and f"P2专用:{code}=" in scoped.guidance
    tags["P1"]["operation_anchors"] = [parallel + ":private-point"]
    for actual in (filled, None):
        prompt = build_ai_major_prompt(paired, {"items": []}, question_tag_context=tags, plan=actual)[1]
        assert "operation_keys" not in prompt and parallel not in prompt and "type" in prompt
        assert "operation_anchors" not in prompt and "private-point" not in prompt
    # 合问保留前九个字母。第十个来自本步直接依据，其他分段与单写的坐标对不能借用。
    geo, read = prefix + "g8_upper_3_2_101", prefix + "g8_upper_3_2_201"
    cube, rational = prefix + "g8_upper_2_2_104", prefix + "g8_upper_2_3_106"
    existing = [read, prefix + "g7_lower_1_3_201", prefix + "g7_lower_1_3_202",
                *(prefix + "g8_upper_" + s for s in ("2_3_102", "2_3_104", "2_3_105", "2_1_105", "1_1_101"))]
    steps = [dict(step_id="s", measured_skills=existing, evidence_point_ids=["u"]),
             dict(step_id="t", evidence_point_ids=["v"])]
    one = MajorQuestionSpec("Q", ["P"], {"parts": [dict(part_id="P", steps=steps)]}, {}, 2)
    points = [dict(evidence_point_id="u", justification="负数的立方根"),
              dict(evidence_point_id="v", justification="折叠后到轴的距离决定横坐标")]
    frozen = dict(evidence={"parts": [dict(part_id="P", evidence_points=points)]},
                  links={"u": [dict(direct, stable_key=cube)], "v": [dict(direct, stable_key=geo)]})
    anchors = []
    keys = _operation_keys(frozen, {"part_id": "P"}, ["u", "v"], SimpleNamespace(node=index.names.get),
                           single=True, anchors=anchors)
    prior = compact_plan(one, {"P": {"operation_keys": keys}})
    merged = compact_plan(one, _normalize_question_tag_context(
        {"P": {"operation_keys": keys, "operation_anchors": anchors}}))
    assert prior.choices.items() <= merged.choices.items() and len(merged.guidance) <= len(compact_plan(one).guidance) + 24
    assert merged.choices["I"][0] == cube and merged.choices["J"][0] == geo and "J=由几何条件求坐标" in merged.guidance
    derivation = "由直角三角形推得x=7，y=9，M(7,9)"
    for sid, ink, ops, expected in (
        ("t", derivation, ["对J", "对A"], geo),
        ("t", derivation, ["对由几何条件确定点的坐标"], geo),
        ("s", derivation, ["对J"], None),
        ("t", "M(7,9)", ["对由几何条件求坐标"], None),
        ("t", "x=7，y=9，M(7,9)", ["对J"], None),
        ("t", "x=7，y=9，M(7,9)", ["对读点"], read),
        ("t", "令y=0，M(7,0)", ["对J"], None),
        ("t", "由折叠得长为7，在负半轴，M(-7,0)", ["对J"], geo),
        ("s", "∛(-125)=-5", ["对I"], cube),
        ("s", "(-5)^3=-125", ["对I"], None),
        ("s", "(√7+5)(√7-5)=7-25", ["对B", "对用乘法公式化简根式"], existing[1]),
    ):
        answer = dict(part_id="P", step_id=sid, achievement="full", evidence_box=[1, 2, 30, 40],
                      student_evidence=ink, score_awarded=1)
        retain_operations([answer], [dict(answer, ops=ops)], merged)
        assert answer.get("operation_checks", []) == ([dict(stable_key=expected, state="met")] if expected else [])
        assert answer["score_awarded"] == 1 and answer["evidence_box"] == [1, 2, 30, 40]
    from backend.step_diagnosis import _observed_targets
    # 相邻算式要能证实具体动作和对错。旧的动作标记不能让后续算错倒灌到正确的提取步骤。
    for ink, pos, state, supported in (
        ("√12=2√3", 3, "met", True),
        ("√12=3√3", 3, "independent", True),
        (r"\sqrt{12}=2\sqrt{3}，2√3+√3=4√3", 3, "independent", False),
        ("√12=2√3，2√3+√3=4√3", 4, "independent", True),
        ("3√11-3√11=0", 4, "met", True),
        ("3√11-3√11=0", 4, "independent", False),
        ("√2+√3=√5", 4, "independent", False),
        ("√2+√3=√5", 3, "independent", False),
        ("1/√7=√7/7", 3, "independent", False),
        ("(√7+5)²=7+25", 3, "independent", False),
        ("√8+√2=3√2", 3, "independent", False),
        ("2(√7+1)=2√7+1", 4, "independent", False),
    ):
        key = existing[pos]
        code = next(code for code, (k, _) in merged.choices.items() if k == key)
        met = state == "met"
        row = dict(part_id="P", step_id="s", achievement="full" if met else "none",
                   score_awarded=int(met), evidence_box=[1, 2, 20, 50], student_evidence=ink,
                   missing_or_error="" if met else "计算错误", learning_impact="method")
        retain_operations([row], [dict(row, ops=[("对" if met else "错") + code])], merged)
        check = dict(stable_key=key, state=state)
        assert row.get("operation_checks", []) == ([check] if supported else []), ink
        old = dict(row, operation_checks=[check])
        assert bool(_observed_targets([dict(key=key)], set(), old, state)) == supported, ink
    for ink in ("√2+3=5", "√2+√3=√5", "(√2+3)²=2+9", "√2+3=5√3"):
        assert not _observed_targets([dict(key=prefix + "g8_upper_2_3_110")], set(),
                                     dict(student_evidence=ink), "independent")
    from backend.scan_grading.operation_evidence import operation_supported
    for key, good, wrong in (
        (rational, r"\frac{1}{\sqrt{7}}=\frac{\sqrt{7}}{7}", "1/√7=√7/5"),
        (prefix + "g8_upper_2_3_110", "16+25=41", "16+25=51"),
    ):
        assert operation_supported(key, "met", good) and not operation_supported(key, "independent", good)
        assert operation_supported(key, "independent", wrong) and not operation_supported(key, "met", wrong)
    from backend.cause_evidence import _outcomes
    old = dict(key_steps=[], state="independent", learning_impact="method")
    frozen_step = dict(record=dict(student_evidence="√2+√3=√5", achievement="none"),
                       valid=True, single=False, direct={existing[4]})
    source = dict(active=set(existing))
    assert not _outcomes(old, frozen_step, source, False)
    assert _outcomes(dict(old, teacher_step=True), frozen_step, source, False)[existing[4]][0] == "independent"
    frozen_step["record"]["student_evidence"] = "2√3+√3=4√3"
    assert _outcomes(old, frozen_step, source, False)[existing[4]][0] == "independent"
    for ink, ops, expected in (
        (derivation, ["错J", "错A"], geo),
        (derivation, ["错由几何条件求坐标"], geo),
        ("由折叠得x=7，y=9，M(9,7)", ["错J", "错A"], read),
        ("M(9,7)", ["错A", "错J"], None),
        ("由坐标求距离，M(7,9)，OM=√130", ["错J"], None),
    ):
        row = dict(part_id="P", step_id="t", achievement="none", evidence_box=[1, 2, 30, 40],
                   student_evidence=ink, score_awarded=0, missing_or_error="结论不成立", learning_impact="method")
        retain_operations([row], [dict(row, ops=ops)], merged)
        assert row.get("operation_checks", []) == ([dict(stable_key=expected, state="independent")] if expected else [])
        targets = _observed_targets([dict(key=geo), dict(key=read)], {geo}, row, "independent")
        assert targets == ([dict(key=expected)] if expected else [])
        row["carried_error_from"] = "s"
        retain_operations([row], [dict(row, ops=ops)], merged)
        assert not row.get("operation_checks")
    points[0].update(justification="分母有理化", observable_evidence="1/√7=√7/7")
    points[1].update(depends_on=["u"], target="合并得最终结果", justification="合并")
    frozen["links"] = {"v": [dict(direct, stable_key=rational)]}
    anchors, moves = [], {}
    _operation_keys(frozen, {"part_id": "P"}, ["u", "v"], SimpleNamespace(node=index.names.get),
                    single=True, anchors=anchors, moves=moves)
    assert anchors == [rational + ":u"] and moves == {"v": "u"} and list(frozen["links"]) == ["v"]
    anchors, moves = [], {}
    _operation_keys(frozen, {"part_id": "P"}, ["v"], SimpleNamespace(node=index.names.get),
                    single=True, anchors=anchors, moves=moves)
    assert not anchors and not moves
    from question_bank.taxonomy.linked_operations import observed_work
    for suffix, yes, no in (
        ("1_1_106", "AB=AC-BC=11-5=6", "AB=AC-DE=6"),
        ("7_2_971", "两式均等于平方和，所以等量代换得u=v", "AB²+BC²=AC²，故DE²+EF²=DF²"),
        ("2_3_106", "1/√7=√7/7", "最终结果=√7/7"),
        ("2_1_105", "√7-3<0，|√7-3|=3-√7", "结果=3-√7"),
        ("2_3_104", "3√11-3√11=0", "√11-√7=√11"),
        ("2_3_110", "16+25=41", "代入x=4得x²=16"),
    ):
        key = prefix + "g8_upper_" + suffix
        assert observed_work(key, yes) and not observed_work(key, no)
    for task, right, wrong in (
        ("由几何条件求坐标", geo, read),
        ("根据折叠等距确定点的坐标", geo, read),
        ("按横纵坐标顺序读点", read, geo),
        ("由平行线截得对应线段列比例", parallel, similar),
        ("三组对应边成比例判相似", judging, prefix + "g9_upper_3_2_901"),
        ("由矩形推出对角线相等", prefix + "g9_upper_1_3_902", prefix + "g9_upper_1_3_904"),
        ("证明矩形的对角线相等", prefix + "g9_upper_1_3_902", prefix + "g9_upper_1_3_904"),
        ("由对角线垂直判定菱形", prefix + "g9_upper_1_2_905", prefix + "g9_upper_1_2_902"),
        ("根式去括号", prefix + "g8_upper_2_3_109", prefix + "g7_upper_3_2_202"),
        ("中垂线推等距", prefix + "g7_lower_5_2_102", prefix + "g7_lower_5_2_201"),
        ("尺规作中垂线", prefix + "g7_lower_5_2_201", prefix + "g7_lower_5_2_102"),
        ("由角平分线定义求半角", prefix + "g7_upper_4_2_202", prefix + "g7_lower_5_2_201"),
        ("由角平分线得到垂距相等", prefix + "g7_lower_5_2_103", prefix + "g7_lower_5_2_201"),
        ("两直线交点即方程组的解", prefix + "g8_upper_5_4_201", prefix + "g8_upper_4_4_204"),
        ("约去分子分母的公因式", prefix + "g8_lower_5_2_901", prefix + "g8_lower_4_2_901"),
        ("把已知解代入方程组求参数", prefix + "g8_upper_5_1_204", prefix + "g7_upper_5_1_202"),
    ):
        assert index.match_action(task, (right, wrong)) == right
        assert index.match_action(task, (wrong,)) is None
    for phrase, expected, ink in (("由两底角相等推出两腰相等", "等角对等边", "∠B=∠C，所以AB=BC"),
                                  ("等腰三角形三线合一", "三线合一", "AB=AC，BD平分底角B，所以AD=DC")):
        detail = compact_plan(MajorQuestionSpec("Q", ["Q"], {"stem_summary": phrase}, {}, 1))
        code = next(c for c, (_, name) in detail.choices_for("Q").items() if name == expected)
        row = dict(step_id="S", part_id="Q", achievement="none", student_evidence=ink,
                   evidence_box={"x1": 1, "y1": 2, "x2": 100, "y2": 200}, missing_or_error="推理不成立")
        retain_operations([row], [dict(row, ops=["错" + code, "错" + code[0]])], detail)
        assert "operation_checks" not in row
        assert row["aspect_checks"] == [dict(stable_key=prefix + "g7_lower_5_2_101", aspect=expected,
                                             state="independent")]
        row["carried_error_from"] = "earlier"
        retain_operations([row], [dict(row, ops=["错" + code])], detail)
        assert "aspect_checks" not in row
    # 不同小问的两个字眼不得拼成一个条件，公共标签也不能淹没小问的独有目标。
    assert "g8_upper_5_3_201" not in select("票价", tags={"Q": {"method": ["总收入"]}})
    a = "设未知数，列方程组，去分母，去括号，移项，合并同类项，加减消元，回代"
    mixed = index.select([("a", 16, a)] * 8 + [("b", 16, "作树状图")])
    assert len(mixed) == 8 and prefix + "g7_lower_3_3_201" in mixed
    # 同一步可以有已完成的消元和未能确定的符号错误。没有笔迹的推测不进入诊断。
    plan = compact_plan(MajorQuestionSpec("Q", ["Q"], {"stem_summary": "代入消元、移项、有理数加法"}, {}, 1))
    step = dict(step_id="S", achievement="none", student_evidence="①代入②得2u-8=1，2u=-7",
                evidence_box={"x1": 1, "y1": 2, "x2": 100, "y2": 200}, score_awarded=0,
                missing_or_error="移项未变号或有理数加法出错")
    no_ink = dict(step, student_evidence="")
    raw = dict(step, ops=["对代入消元", "错移项", "错有理数加法"])
    retain_operations([step, no_ink], [raw, raw], plan)
    assert [c["state"] for c in step["operation_checks"]] == ["met", "uncertain", "uncertain"]
    assert "operation_checks" not in no_ink and step["score_awarded"] == 0
    assert {key[len(prefix):].rsplit("_", 3)[0] for key in ASPECTS} == {
        f"g{g}_{v}" for g in (7, 8, 9) for v in ("upper", "lower")
    }
    assert {prefix + suffix for suffix in SHORT_LABELS} == set(index.names) - (ASPECTS.keys() - REFINED) - {prefix + "g8_upper_5_2_981"}
    assert len(set(SHORT_LABELS.values())) == len(SHORT_LABELS)
    assert SHORT_LABELS["g8_lower_5_2_901"] == "约分（约去公因式）"
    assert SHORT_LABELS["g7_lower_1_3_201"] == "平方差公式"
    assert SHORT_LABELS["g7_lower_1_3_202"] == "完全平方公式"
    for key, aspects in ASPECTS.items():
        for action, _ in aspects:
            assert index.match_action(action, (key,)) == key and match_aspect(key, action) == action
    assert match_aspect(prefix + "g7_lower_5_2_201", "垂直平分线的性质") is None
    assert {"g7_upper_5_2_101", "g7_upper_5_2_202"} <= select("由车费方程解得里程")
    assert "g7_upper_5_2_202" in select("联立两条直线求交点")
    assert "g7_upper_5_2_202" not in select("已知里程代入关系式求车费")
    assert "g7_upper_5_2_202" not in select("联立一次函数与反比例函数求交点")

    def check(goal, ink, actions, error=""):
        spec = MajorQuestionSpec("Q", ["Q"], {"parts": [{"part_id": "Q", "task_requirements": [goal]}]}, {}, 1)
        item = dict(part_id="Q", step_id="S", achievement="none" if error else "full",
                    student_evidence=ink, evidence_box=step["evidence_box"], score_awarded=int(not error),
                    missing_or_error=error, learning_impact="local" if error else None)
        original = item.copy()
        retain_operations([item], [dict(item, ops=actions)], compact_plan(spec))
        assert all(item[k] == v for k, v in original.items())
        return item.get("operation_checks", []), item.get("aspect_checks", [])

    move = prefix + "g7_upper_5_2_202"
    expand, clear = prefix + "g7_upper_3_2_202", prefix + "g7_upper_5_2_201"
    from backend.step_trace import verified_actions
    def observed(goal, ink, actions, error=""):
        ops, _ = check(goal, ink, actions, error)
        return verified_actions(dict(operation_checks=ops, state="independent" if error else "met"))

    # 评分点失分时可独立认定有算式证明的正确操作，反向冲突不能成为改善。
    assert observed("去括号并移项", "2(x+1)=8，2x+2=8，2x=8+2", ["对去括号", "错移项"],
                    "移项未变号") == {expand: "met", move: "independent"}
    assert not observed("去括号", "2(x+1)=8，2x+1=8", ["对去括号"], "去括号漏乘常数项")
    assert not observed("去括号", "x=3", ["对去括号"])
    # 首行省写题干。只从同一小问原式核验，绝不把参考式补入学生笔迹。
    from types import SimpleNamespace
    from backend.cause_evidence import _example, _saved_operations
    from backend.cause_math import ADD, POWER, SUBTRACT
    rubric = {"stem_summary": "（1）解方程 2(x+3)=14，写出过程。（2）解方程 3(x+2)=14。",
              "parts": [{"part_id": f"Q8(P{i})", "task_requirements": ["去括号"]} for i in (1, 2)]}
    scoped = compact_plan(MajorQuestionSpec("Q8", ["Q8(P1)", "Q8(P2)"], rubric, {}, 2))
    for n, ink, state in [(1, "2x+6=14", "met"), (2, "2x+6=14", "uncertain"),
                          (1, "x+3=7", "uncertain"), (1, "x=4", "uncertain"), (1, "2x+3=14", "independent")]:
        wrong = state == "independent"
        row = dict(part_id=f"Q8(P{n})", step_id="S1", achievement="none" if wrong else "full",
                   score_awarded=int(not wrong), student_evidence=ink, evidence_box=step["evidence_box"],
                   learning_impact="local" if wrong else None, missing_or_error="常数项仍为3" if wrong else "")
        retain_operations([row], [dict(row, ops=["错去括号" if wrong else "对去括号"])], scoped, rubric=rubric)
        assert row["operation_checks"][0]["state"] == state
        assert row["score_awarded"] == int(not wrong) and row["student_evidence"] == ink
        if wrong:
            assert _example(row, expand, "漏项/漏乘/系数失误", ink) == "去括号时漏乘括号内的项"
    ops, aspects = check("勾股定理", "6²+8²=36+64=90", ["对计算平方", "错有理数加法"], "36+64写成90")
    assert ops == [dict(stable_key=ADD, state="independent")]
    assert aspects == [dict(stable_key=POWER, state="met", aspect="计算乘方")]
    assert not any(check("勾股定理", "6²+8²=90", ["对计算平方", "错有理数加法"], "仅写平方和"))
    assert observed("移项", "2x+6=14，2x=14-6=20", ["对移项", "错有理数减法"], "14-6算成20") == {
        move: "met", SUBTRACT: "independent"}
    assert not observed("勾股定理", "36+64=90", ["对有理数加法"])
    goal = "列勾股等式，用完全平方公式展开并算对结果"
    error = "勾股列式正确，但把(x-2)²写成x²-4"
    assert observed(goal, "c²=3²+(x-2)²=9+x²-4", ["对勾股等式", "错完全平方公式"], error) == {
        prefix + "g8_upper_1_1_102": "met", prefix + "g7_lower_1_3_202": "independent"}
    assert not observed(goal, "c²=3²-(x-2)²=9-x²+4", ["对勾股等式"], error)
    # 不依赖母题标签。每册至少核对一对同结构的正确、错误操作，并拒绝对错矛盾。
    from backend.step_trace import record_pattern
    for suffix, action, wrong, right, kind, pattern in [
        ("g7_upper_2_4_201", "负数平方", "(-3)²=-9", "(-3)²=9", "符号与变向失误", "负数的平方写成负数"),
        ("g7_upper_2_3_202", "有理数除法", "12÷(-3)=4", "12÷(-3)=-4", "常规计算/化简失误", "除法求商错误"),
        ("g7_lower_1_1_201", "同底数幂乘法", "x²×x³=x^6", "x²×x³=x^5", "公式/运算法则错用", "同底数幂相乘时结果指数写错"),
        ("g7_lower_1_3_202", "完全平方公式", "(x-3)²=x²+9", "(x-3)²=x²-6x+9", "公式/运算法则错用", "完全平方公式漏掉中间项"),
        ("g8_upper_2_2_102", "算术平方根", "√49=-7", "√49=7", "概念/定理混淆或误用", "算术平方根取负值"),
        ("g8_lower_2_1_901", "同除负数", "-2x<6，x<-3", "-2x<6，x>-3", "符号与变向失误", "同除负数未改变不等号方向"),
        ("g9_upper_2_2_904", "判断实根个数", "Δ>0，无实根", "Δ<0，无实根", "公式/运算法则错用", "判别式符号与实根情况对应错误"),
        ("g9_lower_1_1_902", "特殊角三角函数值", "sin30°=√3/2", "sin30°=1/2", "概念/定理混淆或误用", "特殊角三角函数值用错"),
    ]:
        key = prefix + suffix
        assert observed("综合应用", right, ["对" + action]) == {key: "met"}
        assert not observed("综合应用", right, ["错" + action], "此处错误")
        ops, _ = check("综合应用", wrong, ["错" + action], "此处错误")
        entry = dict(state="independent", operation_checks=ops, mechanism=kind, learning_impact="local", reason="此处错误")
        record_pattern(entry, wrong)
        assert entry["action_pattern"] == (key, pattern)
        # 六册都能用本题短码，错误、正确、矛盾仍按同一笔迹校验。
        goal = index.names[key]
        coded = compact_plan(MajorQuestionSpec("Q", ["Q"], {
            "parts": [{"part_id": "Q", "task_requirements": [goal]}]}, {}, 1))
        code = next(c for c, pair in coded.choices.items() if pair[0] == key)
        label = coded.choices[code][1] if len(code) > 1 else SHORT_LABELS.get(suffix, coded.choices[code][1])
        assert f"{code}={label}" in coded.guidance
        assert "动作相同必须用码" in coded.guidance and "确无匹配才用动作短名" in coded.guidance
        assert observed(goal, wrong, ["错" + code], "此处错误") == {key: "independent"}
        assert observed(goal, right, ["对" + code]) == {key: "met"}
        assert not observed(goal, right, ["错" + code], "此处错误")
        assert not observed(goal, right, ["对Z99"])
        assert not observed(goal, "x=3", ["错" + code], "答案错")
        # 本问常规候选为空才看等价解法。兄弟小问、否定要求和跨问短码不能补证。
        sparse = MajorQuestionSpec("Q", ["A", "B"], {"parts": [
            {"part_id": "A", "steps": [{"equivalent_rules": [goal]}]},
            {"part_id": "B", "steps": [{"equivalent_rules": ["不得使用" + goal]}]}]}, {}, 1)
        supplement = compact_plan(sparse)
        assert key in {pair[0] for pair in supplement.choices_for("A").values()}
        assert not supplement.choices_for("B")
        assert "就在源步标错" in supplement.guidance

        # 源步只报对，后步标续。基于源步等式单独核对，不动评分、位置和后步的性质。
        for work, actions, recover in [(wrong, ["对有理数加法"], True), (right, [], False),
                                       (wrong, ["疑" + code], False), (wrong, ["错Z99"], False),
                                       (wrong, ["对" + code], False), ("x=3", [], False)]:
            source = dict(step, part_id="Q", step_id="S", student_evidence="2+3=5，" + work,
                          mechanism=kind, learning_impact="local", missing_or_error="本步有误")
            source.pop("operation_checks", None)
            later = dict(source, step_id="T", student_evidence=wrong, carried_error_from="S")
            original = [dict(source, ops=actions), dict(later, ops=["续" + code])]
            retain_operations([source, later], original, coded)
            errors = [c for f in ("operation_checks", "aspect_checks") for c in source.get(f, ())
                      if c["state"] == "independent"]
            assert [c["stable_key"] for c in errors] == ([key] if recover else [])
            assert not any(c["state"] == "independent" for f in ("operation_checks", "aspect_checks")
                           for c in later.get(f, ()))
            for entry, raw in zip((source, later), original):
                assert all(entry[k] == v for k, v in raw.items() if k != "ops")

    alignment = prefix + "g8_upper_5_2_202"
    by_method = compact_plan(MajorQuestionSpec("Q", ["Q"], {"parts": [{"part_id": "Q"}]}, {
        "parts": [{"part_id": "Q", "step_milestones": [{"justification": index.names[alignment]}]}]}, 1))
    for work, expected in [("①×3得6a-9b=4", True), ("①×3得6a-9b=12", False),
                           ("②×3得6a-9b=4", False), ("6a-9b=4", False), ("①×3得6a-3b=4", False)]:
        source = dict(step, part_id="Q", step_id="S", student_evidence="2a-3b=4①，" + work,
                      mechanism="漏项/漏乘/系数失误", learning_impact="local", missing_or_error="倍乘漏项")
        later = dict(source, step_id="T", student_evidence="a=2", carried_error_from="S")
        retain_operations([source, later], [dict(source, ops=[]), dict(later, ops=[])], by_method)
        assert not source.get("operation_checks")
        assert source.get("aspect_checks", []) == (
            [dict(stable_key=alignment, aspect="对齐系数", state="independent")] if expected else [])
    assert not observed("综合应用", "7÷0=3", ["错有理数除法"], "商错误")
    # 模拟同题名额已分好，第二问独有的除法未上榜。补码只能用于该问。
    from unittest.mock import patch

    from backend.scan_grading.operation_diagnostics import OperationDiagnostics
    division = prefix + "g7_upper_2_3_202"
    spec = MajorQuestionSpec("Q", ["Q(P1)", "Q(P2)"], {"parts": []}, {}, 2)
    book = StepIndex()
    ranked = [(expand, clear), (expand,), (clear, division)]
    with patch.object(book, "select", side_effect=ranked * 2):
        scoped = compact_plan(spec, index=book)
        limited = compact_plan(spec, index=book, action_parts={"Q(P1)"})
    assert scoped.extra_part == "Q(P2)" and scoped.choices["I"][0] == division
    assert "各问限用（含细项）P1:A P2:BI" in scoped.guidance
    assert "各问限用" not in limited.guidance
    assert 0 < len(scoped.guidance.split("｜P2:")[1]) + len("｜P2:") <= 24
    assert not limited.extra_part and list(limited.choices) == ["A"]

    def diagnose(ink, codes, part="Q(P2)", **fields):
        row = dict(step, part_id=part, student_evidence=ink, missing_or_error="除法符号错", learning_impact="local")
        row.update(fields)
        raw = [dict(row, ops=codes)]
        diag = OperationDiagnostics(raw, scoped, part)
        retain_operations([row], raw, scoped, diagnostics=diag)
        assert row["score_awarded"] == 0 and row["evidence_box"] == raw[0]["evidence_box"]
        stats = diag.snapshot([row])
        assert stats["proposed"] == sum(stats["outcomes"].values())
        return stats, row.get("operation_checks", [])

    # 本地不能复算的表达式仍可采信；可复算出相反结论、跨问、缺框和仅有答案时不能采信。
    ink = "(-3/5)÷(-2/7)=-21/10"
    stats, checks = diagnose(ink, ["错I", "错I", "错Z", "错无效名称"])
    assert checks == [{"stable_key": division, "state": "independent"}]
    assert stats["coded"] == 3 and stats["in_scope"] == 2 and stats["added"] == 1
    assert stats["outcomes"] == {"accepted": 1, "duplicate": 1, "unknown_code": 1, "unmatched_name": 1}
    for work, reason, options in (
        ("12÷(-3)=-4", "conflict", {}), (ink, "wrong_part", {"part": "Q(P1)"}),
        (ink, "missing_evidence", {"evidence_box": None}), ("x=2，y=1", "result_only", {}),
        (ink, "incompatible", {"learning_impact": "unknown"}),
    ):
        stats, checks = diagnose(work, ["错I"], **options)
        assert stats["outcomes"] == {reason: 1} and all(c["state"] != "independent" for c in checks)
    stats, checks = diagnose(ink, ["错I"], carried_error_from="S0")
    assert not checks and stats["carried"] == 1 and stats["proposed"] == 0
    stats, checks = diagnose(ink, ["对I", "错I"])
    assert stats["outcomes"] == {"conflict": 1} and checks[0]["state"] == "uncertain"
    # 同题其他小问的代码不能借用。缺码时，唯一可复算的错误仍须匹配原有机制。
    multi = compact_plan(MajorQuestionSpec("Q", ["P1", "P2"], {"parts": [
        {"part_id": "P1", "task_requirements": ["完全平方公式"]},
        {"part_id": "P2", "task_requirements": ["算术平方根"]}]}, {}, 2))
    foreign = next(c for c, (k, _) in multi.choices.items() if k == prefix + "g7_lower_1_3_202")
    evidence = dict(part_id="P2", step_id="S", achievement="none", student_evidence="√49=-7",
                    evidence_box=step["evidence_box"], score_awarded=0, missing_or_error="根取负值", learning_impact="local")
    for codes, cause, found in [(["错" + foreign], "公式/运算法则错用", False),
                                ([], "概念/定理混淆或误用", True), ([], "审题偏差/抄录错漏", False)]:
        result = dict(evidence, mechanism=cause)
        raw = [dict(result, ops=codes)]
        diag = OperationDiagnostics(raw, multi, "P2")
        retain_operations([result], raw, multi, diagnostics=diag)
        assert diag.snapshot([result])["local_only"] == int(found)
        assert result.get("operation_checks", []) == (
            [dict(stable_key=prefix + "g8_upper_2_2_102", state="independent")] if found else [])
    assert not observed("综合应用", "x=-3", ["错同除负数"], "方向错误")
    assert observed("坐标距离", "y=(-4)²=16", ["对负数平方"]) == {POWER: "met"}
    assert observed("综合应用", "由三角形内角和得∠A=180°-80°-60°=40°", ["对三角形内角和"]) == {
        prefix + "g7_lower_4_1_101": "met"}
    assert not observed("综合应用", "∠A=40°", ["对三角形内角和"])
    assert _example({"reason": "右边仍是正数"}, move, "符号与变向失误", "2x+6=14\n2x=14+6=20") == "移项未变号"
    assert not _example({"reason": "移项未变号"}, move, "符号与变向失误", "2x+6=14\n2x=20")
    # 未关联冻结判定点时，也应保留本步的错法短语。教师确认后不再补用 AI 的独立操作。
    missed = dict(step_id="S", achievement="none", score_awarded=0, student_evidence="x+4=15",
                  mechanism="漏项/漏乘/系数失误", missing_or_error="4应变成12", brief="去分母漏乘整数项",
                  operation_checks=[dict(stable_key=clear, state="independent")])
    record = SimpleNamespace(scoring_steps=[missed], score=0, teacher_confirmed=False, answer_state="clear")
    sources = {"active": {clear}, "records": {}}
    saved = _saved_operations(1, "Q", {}, record, sources)["steps"][0]
    assert _example(saved, clear, missed["mechanism"], missed["student_evidence"]) == "去分母漏乘整数项"
    record.teacher_confirmed = True
    assert not _saved_operations(1, "Q", {}, record, sources)
    assert observed("去分母", "x/2+3=5，x+6=10", ["对去分母"]) == {clear: "met"}
    assert not observed("去分母", "x/2+3=5，x+3=10", ["对去分母"], "漏乘整数项")
    assert observed("解方程组，参考加减消元", "x=3-y，2(3-y)+y=5", ["对代入消元"]) == {
        prefix + "g8_upper_5_2_201": "met"}
    assert observed("解方程组，参考代入消元", "①-②得2x=6", ["对加减消元"]) == {
        prefix + "g8_upper_5_2_202": "met"}
    assert not observed("解方程组，参考代入消元", "x=2，y=1", ["对代入消元"])
    assert not observed("解方程组，参考代入消元", "①-②得2x=6", ["对代入消元"])
    assert not observed("解方程组，参考加减消元", "x=2，y=1", ["对加减消元"])
    assert not observed("解方程组，参考加减消元", "加减消元，x=2，y=1", ["对加减消元"])
    # 作差后两个变量仍在，按实际代入动作判定；不据末尾的解或“代入”字样推断。
    sub = prefix + "g8_upper_5_2_201"
    assert observed("解方程组", "②−①得2x+4y=7，x=7/2-2y，将x=7/2-2y代入①得7-3y=1", ["对代入消元"]) == {sub: "met"}
    assert observed("解方程组", "①−②得a−b=3，b=a−3③，将③代入②得a=4", ["对代入消元"]) == {sub: "met"}
    for work in ("①−②得a−b=3，b=a−3，a=4", "①−②得x=3，代入②得y=2",
                 "①−②得a−b=3，b=a−3③，将③代入②得b=2", "①−②得a−b=3，b=a+3③，将③代入②得a=4",
                 "①−②得x−y=3，b=a−3③，将③代入②得a=4"):
        assert not observed("解方程组", work, ["对代入消元"])
    assert observed("去分母", "(3x-1)/4-1=(1-y)/2，3x+2y=7", ["对去分母"]) == {clear: "met"}
    for wrong in ("3x+2y=4", "3x-2y=7", "3x+2y=8", "x=2"):
        assert not observed("去分母", "(3x-1)/4-1=(1-y)/2，" + wrong, ["对去分母"])
    original = r"（1）$\begin{cases}\frac{3x-1}{4}-1=\frac{1-y}{2}\\x+y=3\end{cases}$"
    for num, note, confirmed in ((1, "由①得3x+2y=7", True), (2, "由①得3x+2y=7", False),
                                 (1, "由②得3x+2y=7", False), (1, "由①得3x+2y=6", False)):
        qid = f"Q8(P{num})"
        scoped = MajorQuestionSpec("Q8", [qid], {"stem_summary": original, "parts": [
            {"part_id": qid, "task_requirements": ["去分母"]}]}, {}, 1)
        row = dict(part_id=qid, step_id="S", student_evidence=note, evidence_box=step["evidence_box"],
                   achievement="full", score_awarded=1)
        retain_operations([row], [dict(row, ops=["对去分母"])], compact_plan(scoped))
        assert (verified_actions(dict(row, state="met")) == {clear: "met"}) == confirmed
    from backend.step_trace import trace_outcomes
    actual, expected = prefix + "g8_upper_5_2_201", prefix + "g8_upper_5_2_202"
    row = dict(state="met", explicit_step=True, key_steps=[{"key": expected}],
               operation_checks=[dict(stable_key=actual, state="met")])
    assert verified_actions(row) == {actual: "met"}
    assert [(r["key"], state) for r, state in trace_outcomes(row)] == [(actual, "met")]
    row["operation_checks"].append(dict(stable_key=actual, state="independent"))
    assert not verified_actions(row) and not list(trace_outcomes(row))
    # 旧记录未保存动作时，保留原有教师确认的步骤。
    del row["operation_checks"]
    assert verified_actions(dict(row, teacher_step=True)) == {expected: "met"}
    assert check("由水费方程解得用量", "80=2x-4，84=2x，x=42", [])[0] == [{"stable_key": move, "state": "met"}]
    assert not check("解一元一次方程", "x=42", ["对移项"])[0]
    assert check("移项", "3x-6=2，3x=-4", ["错移项"], "计算错误")[0][0]["state"] == "uncertain"
    for part, box, expected in (("P", True, True), ("P", False, False), ("Q", True, False)):
        first = dict(part_id=part, step_id="S1", achievement="none", missing_or_error="未说明所属档位",
                     student_evidence="80=2x-4", evidence_box=step["evidence_box"] if box else None, score_awarded=0)
        second = dict(part_id="P", step_id="S2", achievement="full", student_evidence="84=2x，x=42",
                      evidence_box=step["evidence_box"], score_awarded=2)
        retain_operations([first, second], [dict(first), dict(second)], plan)
        assert second.get("operation_checks", []) == (
            [{"stable_key": move, "state": "met", "previous_step_id": "S1"}] if expected else [])
        assert first["score_awarded"] == 0 and second["score_awarded"] == 2
    assert not check("读点写坐标", "A(2,-3)", ["错坐标"], "坐标错误")[0]
    assert not check("读点写坐标", "x=2,y=-3,A(2,-3)", ["错横纵坐标"], "纵坐标错误")[0]
    coord = check("读点写坐标", "x=2,y=-3,A(-3,2)", ["错横纵坐标"], "顺序颠倒")[0][0]
    assert coord["state"] == "independent"
    assert _example({}, coord["stable_key"], "审题偏差/抄录错漏", "x=2，y=-3，A(-3,2)") == "横纵坐标顺序颠倒"
    for ink in ("A(-3,2)", "2x=2，y=-3，A(-3,2)", "x=2，y=2，A(2,2)"):
        assert not _example({}, coord["stable_key"], "审题偏差/抄录错漏", ink)
    for ink, action, expected in (
        ("射线OS，未见作图痕迹", "对作角平分线", "核对成图"),
        ("两组圆弧相交于R", "对作弧", "作相交圆弧"),
    ):
        whole, aspects = check("尺规作角平分线", ink, [action])
        assert not whole and [c["aspect"] for c in aspects] == [expected]
    _, events = check("求概率并写出有利结果", "只列(2,4)", ["错漏列有利结果"], "漏列有利结果")
    assert [(s["aspect"], s["state"]) for s in events] == [("列全有利结果", "independent")]
    for goal, action, expected in (
        ("验根并排除增根", "对排除增根", "舍去增根"),
        ("判别式与求根公式", "对计算判别式", "计算判别式"),
        ("联立一次函数与反比例函数求交点并检验", "对检验交点", "检验交点"),
    ):
        assert check(goal, action[1:], [action])[1][0]["aspect"] == expected
    # 数量关系式可以用笔迹和目标相互印证。残缺式子、只写数值、非线性关系均不能当作一次函数建模。
    model_spec = MajorQuestionSpec("Q", ["Q"], {"parts": [
        dict(part_id="Q", steps=[dict(step_id="S", core_goal="建立一次函数表示路程与时间的关系式")])
    ]}, {}, 2)
    for ink, credited in (("s=4.5t+12", True), ("s=4.5t²+12", False), ("s=30", False), ("s=4t+", False)):
        s = dict(part_id="Q", step_id="S", achievement="full", student_evidence=ink, evidence_box=step["evidence_box"])
        retain_operations([s], [dict(s, ops=[])], compact_plan(model_spec))
        assert any(c["stable_key"] == prefix + "g8_upper_4_4_201" for c in s.get("operation_checks", ())) == credited
    # 仅判结果时，直接写出的关系式仍能核实，不信任原始 ops 或反推其余运算。
    from backend.scan_grading.ai_batch_grading_service import _detail_from_ai_item
    part = model_spec.rubric["parts"][0]
    part.update(response_mode="short_answer_points", part_score=2)
    part["steps"][0]["step_score"] = 2
    for ink, expected in (("s=4.5t+12", 1), ("s=30", 0)):
        s = dict(part_id="Q", step_id="S", achievement="full", student_evidence=ink,
                 reason="结果达成", score_awarded=2, evidence_box=step["evidence_box"], ops=["对建立一次函数"])
        detail = dict(question_id="Q", score_awarded=2, observed_answer=ink, confidence_score=97,
                      step_assessments=[s])
        page = dict(page="front", composite_bbox=dict(x=0, y=0, w=900, h=1400))
        scored, error, meta = _detail_from_ai_item(detail, {"Q"}, 80, spec=model_spec, manifest=dict(pages=[page]),
                                                   operation_plan=compact_plan(model_spec))
        assert not error and scored.score_awarded == 2 and not meta["needs_human_review"]
        checks = meta["step_assessments"][0].get("operation_checks", [])
        assert len(checks) == expected

    goal = "根据点在直线上确定参数，列出7=3a+b"
    model_spec.rubric["parts"][0]["steps"][0]["core_goal"] = goal
    for ink, credited in (("7=3a+b", True), ("a=2，b=1", False), ("作答体现：" + goal, False)):
        s = dict(part_id="Q", step_id="S", achievement="full", student_evidence=ink, evidence_box=step["evidence_box"])
        retain_operations([s], [dict(s, ops=["对代入"])], compact_plan(model_spec))
        assert any(c["stable_key"] == prefix + "g8_upper_4_3_208" for c in s.get("operation_checks", ())) == credited

    draw = compact_plan(MajorQuestionSpec("Q", ["A", "B"], {"parts": [
        dict(part_id=p, task_requirements=["尺规作垂直平分线"]) for p in ("A", "B")
    ]}, {}, 4))
    rows = [dict(part_id=p, step_id=sid, achievement="full", score_awarded=1, evidence_box=step["evidence_box"],
                 student_evidence="圆弧相交于两点，连接两点作直线") for p, sid in (("A", "U"), ("A", "V"), ("B", "U"))]
    originals = [dict(s, ops=["对作弧", "对连接两点"]) for s in rows]
    for _ in range(2):
        retain_operations(rows, originals, draw)
        assert [(c["aspect"], c["source_step_ids"]) for c in rows[0]["aspect_checks"]] == [
            ("作相交圆弧", ["U", "V"]), ("连接或作射线", ["U", "V"])]
        assert "aspect_checks" not in rows[1] and len(rows[2]["aspect_checks"]) == 2
    rows[1].update(achievement="none", score_awarded=0, missing_or_error="两弧没有交点")
    originals[1]["ops"] = ["错作弧"]
    retain_operations(rows, originals, draw)
    assert rows[0]["aspect_checks"][0]["state"] == "uncertain"
    raw = [dict(rows[1], ops=["错作弧"])]
    diag = OperationDiagnostics(raw, draw, "A")
    retain_operations([rows[1]], raw, draw, diagnostics=diag)
    assert diag.snapshot([rows[1]])["outcomes"] == {"aspect_only": 1}
    assert not rows[1].get("operation_checks")


def _check_omission_preserves_grade(tmp_path):
    from copy import deepcopy
    from backend.scan_grading.ai_batch_grading_service import _build_result, _detail_from_ai_item, MajorQuestionSpec
    from backend.scan_grading.compact_grading_prompt import compact_plan

    p = "Q1(P1)"
    steps = [dict(step_id="R", core_goal="写出最终结果", step_score=2),
             dict(step_id="T", core_goal="使用等价变形求值", step_score=3)]
    part = dict(part_id=p, response_mode="process_required", part_score=5, steps=steps)
    rubric = dict(question_id="Q1", question_type="calculation", max_score=5, parts=[part])
    spec = MajorQuestionSpec("Q1", [p], rubric, {}, 5)
    box = dict(x1=100, y1=100, x2=300, y2=250)
    result = dict(part_id=p, step_id="R", score_awarded=2, achievement="full",
                  student_evidence="t=5", reason="结果正确", missing_or_error="", evidence_box=box)
    loss = dict(part_id=p, step_id="T", score_awarded=0, achievement="none", student_evidence="2(t+1)=12，2t=10",
                reason="省写了中间化简", missing_or_error="未展示全部过程", evidence_box=box)
    detail = dict(question_id=p, score_awarded=2, observed_answer="2(t+1)=12，2t=10，t=5",
                  confidence_score=99, step_assessments=[result, loss])
    manifest = dict(pages=[dict(page="front", composite_bbox=dict(x=0, y=0, w=900, h=1400))])
    # 结果正确且有推导笔迹时，过程失分过半本身不改变分数或复核状态。
    plan = compact_plan(spec)
    # 前后两行都用 2，中间誊写成 3。数学点保留，独立扣分不能进入薄弱点。
    from backend.review.service import _detail_metadata_for_qid, _row_needs_ai_review
    from backend.scan_grading.scoring_prompt_rules import MAJOR_GRADING_RULES
    from question_bank.solution_evidence.part_assessments import exam_assessment_state

    slip = deepcopy(detail)
    work = "2(t+1)=12，2t+3=12，2t=12-2=10"
    slip.update(score_awarded=5, observed_answer=work + "，t=5", error_summary="局部笔误",
                deduction_reason="展开时把2误写成3，前式及下一行减2均能核实原意",
                answer_regions=[dict(kind="work", box=box)])
    slip["step_assessments"][1].update(achievement="equivalent", score_awarded=3,
        student_evidence=work, reason="前后均按加2变形，正确求值", missing_or_error="")
    for instructions, current_plan in ((MAJOR_GRADING_RULES, None), (plan.instructions, plan)):
        assert "局部笔误" in instructions and "保留独立达成点" in instructions
        graded, error, meta = _detail_from_ai_item(deepcopy(slip), {p}, 80, spec=spec, manifest=manifest,
                                                  operation_plan=current_plan)
        assert not error and graded.score_awarded == 4 and graded.error_category == "表达不规范"
        assert meta["presentation_deduction"] == 1 and meta["clerical_slip"]
        assert meta["answer_regions"] and all(s.get("evidence_box") for s in meta["step_assessments"])
        assert [s["score_awarded"] for s in meta["step_assessments"]] == [2, 3]
        assert not any(s.get("mechanism") for s in meta["step_assessments"])
        saved = _detail_metadata_for_qid({"detail_metadata": {p: meta}}, p)
        assert saved["clerical_slip"] and not saved["needs_human_review"]
        assert not _row_needs_ai_review(dict(deduction_reason=graded.deduction_reason,
            error_category=graded.error_category, confidence_score=99), "calculation", saved)
        assessment = {"granularity": "part"}
        assert exam_assessment_state(assessment, saved, teacher_final=False)["loss_scope"] == "local_only"
        assert "loss_scope" not in exam_assessment_state(assessment, saved, teacher_final=True, teacher_score=2)

    result_with_slip = _build_result("TEST-student", {"questions": [rubric]}, 5, [graded], [meta], "TEST-slip")
    assert result_with_slip.student_score == 4 and not result_with_slip.needs_human_review
    (tmp_path / "slip").mkdir()
    db, sid = grading_pause_resume__seed(tmp_path / "slip", [(1, "TEST-student")])
    with db._connect() as connection:
        paper = connection.execute(
            "INSERT INTO exam_papers(session_id,front_image,back_image,student_id,ocr_name,match_status,processing_status) "
            "VALUES(?,'TEST.png','',1,'TEST-student','matched','graded')", (sid,),
        ).lastrowid
        connection.commit()
    db.results.save_session_result(sid, 1, paper, result_with_slip)
    reopened = open_grading_repositories(db.db_path).results
    row, = reopened.get_active_assessment_rows(student_ids=[1], session_ids=[sid])
    assert row["student_score"] == row["score_awarded"] == 4 and row["assessment_state"]["clerical_slip"]
    assert exam_assessment_state(assessment, row["assessment_state"], teacher_final=False)["loss_scope"] == "local_only"

    for change in (dict(needs_human_review=True), dict(confidence_score=60), dict(deduction_reason=""),
                   dict(scoring_conflicts=["读数有歧义"]), dict(missing_steps=["推理依据"])):
        graded, error, meta = _detail_from_ai_item(dict(deepcopy(slip), **change), {p}, 80, spec=spec,
                                                  manifest=manifest, operation_plan=plan)
        assert not error and graded.score_awarded == 5 and meta["needs_human_review"]
        assert not meta.get("clerical_slip") and not meta["presentation_deduction"]
    for change, expected, review in (
        (dict(error_summary="未见笔误"), 5, False),
        (dict(score_awarded=2, step_assessments=detail["step_assessments"]), 2, True),
        (dict(final_answer_simplification=dict(required=True, equivalent=True, simplified=False,
              student_evidence="10/2", requirement_evidence="化简")), 4, False),
    ):
        graded, error, meta = _detail_from_ai_item(deepcopy({**slip, **change}), {p}, 80, spec=spec,
                                                  manifest=manifest, operation_plan=plan)
        assert not error and graded.score_awarded == expected and meta["needs_human_review"] is review
        assert not meta.get("clerical_slip")
    for flagged in (False, True):
        answer = deepcopy(detail)
        answer["needs_human_review"] = flagged
        graded, error, meta = _detail_from_ai_item(answer, {p}, 80, spec=spec, manifest=manifest,
                                                  operation_plan=plan)
        assert not error and graded.score_awarded == 2
        assert meta["needs_human_review"] == flagged and not meta["scoring_conflicts"]
    answer = deepcopy(detail)
    answer["score_awarded"] = 3
    answer["step_assessments"][1].update(achievement="partial", score_awarded=1)
    graded, error, _ = _detail_from_ai_item(answer, {p}, 80, spec=spec, manifest=manifest, operation_plan=plan)
    assert graded is None and error == "score_contract_error:step_assessments"

    # 评分点明确要求推导时，“承认省写但给分”只转复核，不改分或重试。
    steps[1]["core_goal"] = "由直线位置关系推出系数"
    for mode, reason, expected in (
        ("process_required", "虽省写平行条件，直接得到系数", True),
        ("process_required", "前文已给出平行条件，本步省略推导", False),
        ("process_required", "由联立方程无解得到系数，省略中间化简", False),
        ("short_answer_points", "只写结论", False),
    ):
        part["response_mode"] = mode
        submitted = deepcopy(detail)
        submitted["score_awarded"] = 5
        submitted["step_assessments"][1].update(
            score_awarded=3, achievement="equivalent", missing_or_error="", reason=reason)
        graded, error, meta = _detail_from_ai_item(submitted, {p}, 80, spec=spec, manifest=manifest)
        assert not error and graded.score_awarded == 5 and meta["needs_human_review"] is expected
        assert bool(meta["scoring_conflicts"]) is expected
    assert "连接前提与结论" in compact_plan(spec).instructions


def _check_alternative_point_scores():
    from backend.scan_grading.ai_batch_grading_service import MajorQuestionSpec, _detail_from_ai_item
    from backend.scan_grading.compact_grading_prompt import compact_plan
    from backend.scan_grading.scoring_prompt_rules import MAJOR_GRADING_RULES

    q = "Q1(P1)"
    steps = [dict(step_id="A", core_goal="求出两个候选根", step_score=2),
             dict(step_id="B", core_goal="排除增根，写出原方程的解", step_score=1)]
    part = dict(part_id=q, response_mode="process_required", allow_alternative_methods=True,
                part_score=3, steps=steps)
    rubric = dict(question_id="Q1", question_type="calculation", max_score=3, parts=[part])
    spec = MajorQuestionSpec("Q1", [q], rubric, {}, 3)
    compact = compact_plan(spec)
    for instructions in (MAJOR_GRADING_RULES, compact.instructions):
        assert "方法可行或答案正确均不能代替过程证据" in instructions
        assert "一处笔迹支持多点时分别说明" in instructions
        assert "只漏列条件" in instructions and "后续正确列式、计算、结论照给" in instructions
        assert "全部依赖才全部扣" in instructions and "已纠正、另有有效依据或独立达标的照给" in instructions

    # 同样用配方法解 √(2x+3)=x，结论也相同，仅第二份写出了排除增根的依据。
    work = "x²=2x+3，(x-1)²=4，x=3或-1"
    for plan in (None, compact):
        for checked in (False, True):
            end = "x≥0，舍去-1，故x=3" if checked else "故x=3"
            answer = dict(question_id=q, observed_answer=work + "，" + end, confidence_score=99,
                          score_awarded=2 + int(checked), alternative_solution_detected=True,
                          alternative_solution_summary="用配方法代替因式分解", step_assessments=[
                dict(part_id=q, step_id="A", achievement="equivalent", score_awarded=2,
                     student_evidence=work, reason="配方后取正负两支得到两个候选根"),
                dict(part_id=q, step_id="B", achievement="full" if checked else "none",
                     score_awarded=int(checked), student_evidence=end,
                     reason="非负性排除负根" if checked else "只报结论，未说明为何舍去负根",
                     missing_or_error="" if checked else "缺少排除负根的依据"),
            ])
            graded, error, meta = _detail_from_ai_item(answer, {q}, 80, spec=spec, operation_plan=plan)
            assert not error and graded.score_awarded == (3 if checked else 2)
            assert meta["alternative_solution_detected"] and not meta["needs_human_review"]
            assert [s["score_awarded"] for s in meta["step_assessments"]] == [2, int(checked)]


def _check_compact_solution_prompt(group, regions, rubric, answers):
    from copy import deepcopy
    from types import SimpleNamespace
    from backend.llm.structured_output import response_validator, strict_format
    from backend.scan_grading.ai_batch_grading_service import build_major_question_specs, grade_major_question_batch
    from backend.scan_grading.compact_grading_prompt import compact_plan

    spec = next(s for s in build_major_question_specs(deepcopy(rubric), deepcopy(answers)) if s.question_id == "Q33")
    tags = {qid: {"method": ["勾股定理"]} for qid in spec.detail_question_ids}
    for i, part in enumerate(spec.rubric["parts"]):
        part.update(presentation_rules={"require_units": True}, visual_requirements={"draw": bool(i)})
    spec.answer_key["parts"] = [dict(part_id=q, answer="13", analysis="13") for q in spec.detail_question_ids]
    before = deepcopy(spec)
    plan = compact_plan(spec, tags)
    from question_bank.taxonomy.key_step_matching import StepIndex
    other = compact_plan(spec, tags, index=StepIndex({}))
    assert other.operations != plan.operations and other.instructions == plan.instructions
    assert plan.choices and not other.choices and "sk_" not in plan.guidance
    assert "本题动作 " in plan.guidance and "本题动作 " not in other.guidance
    from backend.scan_grading.scoring_prompt_rules import MECHANISM_RULE
    assert 4 <= len(plan.operations) <= 8 and MECHANISM_RULE in plan.guidance
    assert "移项与有理数加减无法区分" not in plan.guidance
    assert "缺少的前提" in plan.guidance and "大括号联立" not in plan.instructions
    assert "大括号联立" in compact_plan(spec, {spec.detail_question_ids[0]: {"method": ["消元"]}}).instructions
    attempts = []

    def respond(prompt, images, **kwargs):
        attempts.append(len(images))
        material = json.loads(prompt.split("QUESTION_PAYLOAD_JSON:\n")[1])
        assert material["common_question_tags"] == {"method": ["勾股定理"]}
        assert material["rubric"]["common_part_rules"] == {"presentation_rules": {"require_units": True}}
        assert [p["visual_requirements"]["draw"] for p in material["rubric"]["parts"]] == [False, True]
        assert material["answer_key"]["analysis_equals_answer"] and "analysis" not in material["answer_key"]["parts"][0]
        assert "RESPONSE_SCHEMA_JSON" not in kwargs["dynamic_prompt"] and "sub_items" in kwargs["dynamic_prompt"]
        fmt = kwargs["response_format"]
        step = fmt["schema"]["properties"]["items"]["items"]["properties"]["grading_details"]["items"]["properties"]["step_assessments"]["items"]
        validate = response_validator({"text": {"format": strict_format(fmt["name"], step=step)}})
        raw = dict(part_id="Q33(P1)", step_id="S1", score_awarded=1, achievement="full",
                   student_evidence="直角在A", reason="确认直角", mechanism=None,
                   carried_error_from=None, learning_impact=None, evidence_box=dict(x1=540, y1=600, x2=640, y2=640))
        for extra in ({}, {"ops": {}}, {"ops": ["2对", "8错"]}):
            validate({"step": dict(raw, **extra)})
        assert "ops" in step["required"]
        assert not {"brief", "missing_or_error"}.intersection(step["properties"])
        assert {"reason", "evidence_box", "student_evidence", "carried_error_from"} <= set(step["required"])
        with pytest.raises(ValueError):
            validate({"step": dict(raw, score_awarded="1")})
        details = []
        for i, q in enumerate(spec.detail_question_ids):
            steps = [dict(raw, part_id=q, ops=["对确认直角条件", "对确认直角条件", "错勾股定理", "9错", "未知"]),
                     dict(raw, part_id=q, step_id="S2", score_awarded=0, achievement="none",
                          student_evidence="5²+12²=13", reason="等式右边斜边未平方",
                          learning_impact="local", ops=["错勾股等式", "对直角条件"])]
            details.append(dict(question_id=q, score_awarded=1, observed_answer="直角在A，5²+12²=13",
                                confidence_score=98, needs_human_review=bool(i), step_assessments=steps))
        return dict(question_id="Q33", items=[dict(paper_key="test", student_id=1, grading_details=details)])

    result = grade_major_question_batch(
        session_id=1, spec=spec, paper_entries=[PaperEntry("test", 1, "TEST", group)],
        answer_regions=regions, llm_client=SimpleNamespace(json_from_images_once=respond), grading_model="TEST",
        batch_index=1, question_tag_context=tags, compact_prompt=True,
    )
    assert len(attempts) == 1 and not result["failed"] and before == spec
    item, = result["accepted"]
    assert [d.score_awarded for d in item["details"]] == [1, 1]
    first, reviewed = item["metadata"]
    assert "_operation_diagnostics" not in first and "_operation_diagnostics" not in reviewed
    a, b = first["step_assessments"]
    assert b["missing_or_error"] == b["reason"] == "等式右边斜边未平方"
    assert b["evidence_box"] == dict(page="front", x=.54, y=.6, w=.1, h=.04)
    assert a["operation_checks"] == [{"stable_key": "sk_bnu24_math_g8_upper_1_1_101", "state": "met",
                                      "source_step_ids": ["S1", "S2"]}]
    assert [c["state"] for c in b["operation_checks"]] == ["independent"]
    assert reviewed["needs_human_review"] and all("operation_checks" not in s for s in reviewed["step_assessments"])
    assert all("ops" not in s for m in item["metadata"] for s in m["step_assessments"])

    # 走完整请求、评分契约和区域换算。首步只报对，下一步明确沿用前错，复核问不可补证。
    def carried_reply(prompt, images, **kwargs):
        reply = respond(prompt, images, **kwargs)
        for detail in reply["items"][0]["grading_details"]:
            source, later = detail["step_assessments"]
            source.update(achievement="none", score_awarded=0, student_evidence="6²+8²=36+64=90",
                          reason="36+64算成90", learning_impact="local", mechanism="常规计算/化简失误",
                          ops=["对计算平方"])
            later.update(student_evidence="c=√90", reason="沿用前步结果", learning_impact=None,
                         carried_error_from="S1", ops=["续求平方根"])
            detail.update(score_awarded=0, observed_answer="6²+8²=36+64=90，c=√90")
        return reply

    run = grade_major_question_batch(
        session_id=1, spec=spec, paper_entries=[PaperEntry("test", 1, "TEST", group)],
        answer_regions=regions, llm_client=SimpleNamespace(json_from_images_once=carried_reply), grading_model="TEST",
        batch_index=1, question_tag_context=tags, compact_prompt=True)
    recorded, = run["accepted"]
    assert [d.score_awarded for d in recorded["details"]] == [0, 0]
    accepted_meta, review_meta = recorded["metadata"]
    source, later = accepted_meta["step_assessments"]
    assert not accepted_meta["needs_human_review"] and review_meta["needs_human_review"]
    assert source["evidence_box"] == a["evidence_box"] and later["evidence_box"] == b["evidence_box"]
    assert source["operation_checks"] == [dict(stable_key="sk_bnu24_math_g7_upper_2_2_201", state="independent")]
    assert later["carried_error_from"] == "S1"
    assert all("operation_checks" not in s for s in review_meta["step_assessments"])

    def unsupported_losses(prompt, images, **kwargs):
        reply = carried_reply(prompt, images, **kwargs)
        first, other = reply["items"][0]["grading_details"]
        src, downstream = first["step_assessments"]
        src.update(student_evidence="AB=6，BC=8", reason="未说明直角条件")
        downstream.update(student_evidence="c=√(36+64)=10", reason="沿用未写的直角条件")
        first.update(observed_answer="AB=6，BC=8，c=√(36+64)=10", step_assessments=[downstream, src])
        src, downstream = other["step_assessments"]
        src.update(student_evidence="2√(2xy)=√(8xy)", reason="根号内外系数变换错误", mechanism=None)
        downstream.update(student_evidence="比较相同时间的距离", reason="另解正确，但没有按参考路线比较时间",
                          carried_error_from=None)
        other.update(observed_answer="2√(2xy)=√(8xy)，比较相同时间的距离", needs_human_review=False)
        return reply

    count = len(attempts)
    disputed = grade_major_question_batch(
        session_id=1, spec=spec, paper_entries=[PaperEntry("test", 1, "TEST", group)],
        answer_regions=regions, llm_client=SimpleNamespace(json_from_images_once=unsupported_losses),
        grading_model="TEST", batch_index=1, question_tag_context=tags, compact_prompt=True)
    assert len(attempts) == count + 1 and not disputed["failed"]
    record, = disputed["accepted"]
    assert [d.score_awarded for d in record["details"]] == [0, 0]
    carry, alternative = record["metadata"]
    assert carry["needs_human_review"] and alternative["needs_human_review"]
    downstream = carry["step_assessments"][0]
    assert downstream["achievement"] == "uncertain" and "carried_error_from" not in downstream
    assert all("operation_checks" not in s for m in (carry, alternative) for s in m["step_assessments"])
    assert "根式等式成立" in record["details"][1].deduction_reason and "等价推导" in record["details"][1].deduction_reason
    from backend.cause_math import same_root_value
    assert same_root_value(r"2\sqrt{3}=\sqrt{12}") and not same_root_value("2√3=-√12")
    assert not same_root_value("2√2xy=√(8xy)")
    assert not same_root_value("2√(2xy)=√(4xy)") and not same_root_value("2√(2xy)=√(8xz)")

    # 对照统计只保留结构和计量，不泄漏笔迹、原图或身份；费用未知不能记作免费。
    from backend.scan_grading.grading_comparison import GradingComparison, differences

    def measured(prompt, images, **kwargs):
        answer = respond(prompt, images, **kwargs)
        manifest = json.loads(kwargs["dynamic_prompt"].split("BATCH_MANIFEST_JSON)】：\n")[-1])
        record = manifest["items"][0]
        answer["items"][0].update(paper_key=record["paper_key"], student_id=record["student_id"])
        kwargs["usage_callback"]({"model": "gpt-test", "usage": {"input_tokens": 17, "output_tokens": 3,
                                   "total_tokens": 20}}, {"secret": "TEST_SECRET"})
        return answer

    experiment = GradingComparison()
    batch = experiment.grade(1, session_id=1, paper_groups=[group], answer_regions=regions, include_objective_local=False,
                             rubric={"questions": [spec.rubric]}, answer_key={"questions": [spec.answer_key]},
                             llm_client=SimpleNamespace(json_from_images_once=measured), grading_model="TEST",
                             question_tag_context=tags)
    assert not batch.fallback_items
    snapshot = experiment.snapshot()
    sample, = snapshot["samples"]
    receipt, = sample["requests"]
    assert receipt["cost"] is None and receipt["tokens"]["total_tokens"] == 20 and receipt["model"] == "gpt-test"
    assert [u["review"] for u in sample["units"]] == [False, True]
    accepted, skipped = (u["diagnostics"] for u in sample["units"])
    assert accepted["not_lost"] == 1 and accepted["proposed"] == 1 and accepted["outcomes"] == {"accepted": 1}
    assert skipped["outcomes"] == {"review": 1} and not skipped["local_only"]
    assert all("_operation_diagnostics" not in m for result in batch.results_by_paper_key.values()
               for m in result.raw_json["detail_metadata"].values())
    encoded = json.dumps(snapshot, ensure_ascii=False)
    assert all(secret not in encoded for secret in ("TEST_SECRET", "直角在A", "13²", "Q33", "student_id",
                                                      "paper_key", "evidence_box", "prompt_file", "5²+12²", "错勾股等式"))
    copy = experiment.snapshot()
    for unit in copy["samples"][0]["units"]:
        unit.pop("diagnostics")
    assert differences(snapshot, copy) == []
    copy["samples"][0]["units"][0]["steps"][1]["actions"] = []
    assert snapshot == experiment.snapshot()
    assert differences(snapshot, copy) == [{"sample": 1, "unit": 1, "fields": [], "steps": {2: ["actions"]}}]
    copy["samples"][0]["requests"][0]["material"] = "different"
    with pytest.raises(ValueError):
        differences(snapshot, copy)

    # 旧版请求与旧返回照常核对已有笔迹，保留整点分和原始失分性质。
    from integration.diagnosis_profile_service import _targeted_step_records, _observed_step_points, _local_loss_assessment
    move = "sk_bnu24_math_g7_upper_5_2_202"
    def regular(prompt, images, **kwargs):
        assert '"ops"' not in json.dumps(kwargs["response_format"])
        details = []
        for q, ink in zip(spec.detail_question_ids, ("3x+5=11，3x=11+5", "x=2")):
            unit = dict(part_id=q, step_id="S1", score_awarded=1, achievement="full",
                        student_evidence="3x+5=11，3x=11-5" if ink == "x=2" else "3x+5=11",
                        reason="列式正确", missing_or_error="",
                        evidence_box=dict(x1=540, y1=600, x2=640, y2=640))
            steps = [unit, dict(unit, step_id="S2", score_awarded=0, achievement="none",
                                student_evidence=ink, missing_or_error="变形错误",
                                reason="计算错误", learning_impact="local")]
            details.append(dict(question_id=q, score_awarded=1, observed_answer=ink,
                                confidence_score=98, needs_human_review=False, step_assessments=steps))
        return dict(question_id="Q33", items=[dict(paper_key="test", student_id=1, grading_details=details)])

    def legacy(**options):
        return grade_major_question_batch(
            session_id=1, spec=spec, paper_entries=[PaperEntry("test", 1, "TEST", group)],
            answer_regions=regions, llm_client=SimpleNamespace(json_from_images_once=regular), grading_model="TEST",
            batch_index=1, question_tag_context={q: {"method": ["解一元一次方程", "移项"]}
                                                  for q in spec.detail_question_ids}, **options)
    regular_result = legacy()
    without_ops = legacy(compact_prompt=True, request_ops=False)
    assert without_ops["accepted"] == regular_result["accepted"]
    assert " ops" not in compact_plan(spec, tags, with_ops=False).guidance
    graded, = regular_result["accepted"]
    assert [d.score_awarded for d in graded["details"]] == [1, 1]
    shown, skipped = (m["step_assessments"] for m in graded["metadata"])
    assert shown[1]["operation_checks"] == [{"stable_key": move, "state": "independent"}]
    assert skipped[0]["operation_checks"] == [{"stable_key": move, "state": "met"}]
    assert not skipped[1].get("operation_checks")
    from backend.step_trace import verified_actions
    assert verified_actions({**shown[1], "state": "independent"}) == {move: "independent"}
    assert verified_actions({**skipped[0], "state": "met"}) == {move: "met"}
    assert not verified_actions({**skipped[1], "state": "independent"})
    goal = SimpleNamespace(
        steps=[dict(part_id=s["part_id"], step_id=s["step_id"], step_score=1, evidence_point_ids=[pid])
               for s, pid in zip(shown, ("a", "p"))],
        evidence_points={"a": {}, "p": {"depends_on": ["a"]}},
        source_practice_metadata={"frozen_step_keys": {"a": [move], "p": [move]}})
    targeted = _targeted_step_records(goal, shown)
    assert _observed_step_points(goal, targeted)["p"] == (0.0, 1.0, "method")
    assert _local_loss_assessment(goal, targeted, 1)["loss_scope"] == "other"
    assert _targeted_step_records(goal, [{**shown[1], "part_id": "elsewhere"}])[0]["learning_impact"] == "local"
    assert _targeted_step_records(goal, skipped)[1]["learning_impact"] == "local"
    goal.source_practice_metadata["frozen_step_keys"]["a"] = ["sk_bnu24_math_g8_upper_4_4_201"]
    assert _targeted_step_records(goal, shown)[1]["learning_impact"] == shown[1]["learning_impact"] == "local"
    assert _local_loss_assessment(goal, shown, 1)["loss_scope"] == "local_only"


def _check_legacy_page_input(tmp_path):
    import hashlib
    import io
    import fitz
    from backend.media.image_preprocessor import open_grading_page, restore_legacy_enhanced_page
    from backend.scan_grading.ai_batch_grading_service import FullPageEvidenceBuilder, MajorQuestionSpec
    from backend.scan_grading.objective_batch_recognition_service import (
        ObjectivePaperAtlasBuilder, ObjectivePaperEntry, ObjectiveQuestionSpec,
    )

    pdf = tmp_path / "TEST-light.pdf"
    folder = tmp_path / "_pdf_pages" / pdf.stem
    folder.mkdir(parents=True)
    frozen, manifest = folder / "page_001.jpg", folder / "source_manifest.json"
    with fitz.open() as doc:
        page = doc.new_page(width=400, height=300)
        page.draw_line((100, 150), (300, 150), color=(.82, .82, .82), width=5)
        page.draw_line((12, 24), (64, 24), color=(0, 0, 0), width=4)
        doc.new_page(width=400, height=300)
        doc.save(pdf)
    with fitz.open(pdf) as doc:
        pix = doc[0].get_pixmap(matrix=fitz.Matrix(1.6, 1.6), alpha=False)
        with Image.frombytes("RGB", (640, 480), pix.samples) as raw, restore_legacy_enhanced_page(raw) as old:
            old.save(frozen, quality=88, optimize=True)
            assert old.getpixel((320, 240))[0] == 255
    original = pdf.read_bytes()
    data = dict(enhance_images=True, enhancer_version="v6", source_pdf_name=pdf.name, render_scale=1.6,
                page_count=2, source_pdf_size=len(original), source_pdf_sha1=hashlib.sha1(original).hexdigest(),
                page_quality=88)
    manifest.write_text(json.dumps(data), encoding="utf-8")
    saved = frozen.read_bytes()
    group = ExamPaperGroup(front_image=frozen, back_image=None, student_name="TEST", student_id=1)
    regions = [dict(mapped_question_id="Q1", page="front", x=200, y=180, w=240, h=120)]
    full = FullPageEvidenceBuilder().build(session_id=1, spec=MajorQuestionSpec("Q1", ["Q1"], {}, {}, 1),
        paper_entries=[PaperEntry("test", 1, "TEST", group)], answer_regions=regions, batch_index=1)
    objective = ObjectivePaperAtlasBuilder().build(session_id=1, entry=ObjectivePaperEntry("test", 1, "TEST", group),
        specs=[ObjectiveQuestionSpec("Q1", "choice", "A", 1, {})], answer_regions=regions,
        target_question_ids=["Q1"], request_index=1)
    for encoded in (full["atlas_bytes"], objective["atlas_bytes"], *full["focus_images"]):
        with Image.open(io.BytesIO(encoded)) as image:
            assert 195 < image.getpixel((image.width // 2, image.height // 2))[0] < 225
    assert saved == frozen.read_bytes() and original == pdf.read_bytes()
    wrong_page = folder / "page_002.jpg"
    wrong_page.write_bytes(saved)
    for path, changes in ((wrong_page, {}), (frozen, dict(enhancer_version="v7")),
                          (frozen, dict(source_pdf_name="missing.pdf")), (frozen, dict(source_pdf_sha1="bad")),
                          (frozen, dict(render_scale=1.5)), (frozen, dict(source_pdf_name="../" + pdf.name))):
        manifest.write_text(json.dumps({**data, **changes}), encoding="utf-8")
        with open_grading_page(path) as image:
            assert image.size == (640, 480) and image.getpixel((320, 240))[0] > 250 and image.getpixel((48, 38))[0] < 20


def _check_result_contract(group, regions):
    from types import SimpleNamespace
    from backend.llm.structured_output import LLMResponseFormatError, response_validator, parse_strict_json
    from backend.scan_grading.grading_comparison import GradingComparison
    from backend.scan_grading.objective_batch_recognition_service import (
        ObjectiveQuestionSpec, validate_objective_paper_response,
    )
    from backend.scan_grading.scoring_prompt_rules import objective_response_format
    fmt = objective_response_format({"fill_blank", "choice"})
    validate = response_validator({"text": {"format": fmt}})
    props = fmt["schema"]["properties"]["answers"]["items"]["properties"]
    assert props["recognized_answer"] == props["raw_answer"] == {"type": "string"}
    answer = dict(question_id="Q1", question_type="choice", recognized_answer="B", raw_answer=None,
                  normalized_answer=None, confidence=.99, need_review=False, review_reason="", candidate_readings=[],
                  answer_state="clear", has_discarded_content=False, score_awarded=3, deduction_reason="",
                  answer_evidence="B", answer_evidence_box=None, answer_regions=[], error_category=None,
                  error_summary=None, option_labels=list("ABCD"))
    legacy = dict(paper_key="test", student_id=1, answers=[answer, dict(answer, question_id="Q2", recognized_answer=None)])
    ok, issues = validate_objective_paper_response(
        response=parse_strict_json(json.dumps(legacy), validate),
        manifest=dict(paper_key="test", student_id=1, target_question_ids=["Q1", "Q2"]),
        specs=[ObjectiveQuestionSpec(q, "choice", "B", 3, {}) for q in ("Q1", "Q2")], min_confidence=.8)
    assert len(ok) == 1 and ok[0]["detail"].score_awarded == 3
    assert len(issues) == 1 and issues[0]["reason"] == "missing_answer_field" and issues[0]["question_id"] == "Q2"
    for invalid in (dict(answer, raw_answer=1), dict(answer, score_awarded="3"),
                    {k: v for k, v in answer.items() if k != "recognized_answer"}):
        with pytest.raises(LLMResponseFormatError):
            parse_strict_json(json.dumps(dict(legacy, answers=[invalid])), validate)
    for kind, correct, written, score, flagged in (
        ("choice", "A", "B", 3, True), ("choice", "B", "B", 0, True),
        ("choice", "A", "D", 0, False), ("choice", "D", "D", 3, False),
        ("fixed", "2", "2.0", 3, False), ("fixed", "2", "-2", 3, True),
        ("conditions", "2", "3", 3, False), ("fixed", "2", "", 0, False),
        ("fixed", "2", "2", None, False),
    ):
        typ = "choice" if kind == "choice" else "fill_blank"
        spec = ObjectiveQuestionSpec("Q1", typ, [correct], 3, dict(parts=[dict(steps=[dict(answer_kind=kind)])]))
        item = dict(question_id="Q1", question_type=typ, score_awarded=score, recognized_answer=written,
                    raw_answer="", answer_state="clear" if written else "blank", confidence=.99,
                    option_labels=list("ABCD"), deduction_reason="" if score else "未答对")
        ok, bad = validate_objective_paper_response(
            response=dict(answers=[item]), manifest=dict(target_question_ids=["Q1"]), specs=[spec], min_confidence=.8)
        if score is None:
            assert not ok and bad[0]["reason"] == "missing_model_score"
        else:
            assert not bad and ok[0]["detail"].score_awarded == score
            assert ok[0]["metadata"]["need_review"] is flagged and ok[0]["metadata"]["recognized_answer"] == written

    # 不能仅凭候选都报零分排除正确读法。开放题的参考例不限定得分。
    for kind, target, alternate, score, alternate_score, review in (
        ("fixed", "8", "5", 0, 0, False), ("fixed", "5", "5", 0, 3, True),
        ("fixed", "5.0", "5", 0, 0, True), ("fixed", "−5", "-5", 0, 0, True),
        ("conditions", "8", "5", 3, 3, False),
    ):
        spec = ObjectiveQuestionSpec("Q1", "fill_blank", [target], 3, dict(parts=[dict(steps=[dict(answer_kind=kind)])]))
        fill = dict(answer, question_type="fill_blank", answer_state="uncertain", confidence=.61,
                    raw_answer="3", recognized_answer="3", answer_evidence=f"3 或 {alternate}", score_awarded=score,
                    need_review=True, deduction_reason="" if score else "最可能读作 3", option_labels=[],
                    candidate_readings=[dict(answer="3", score_awarded=score),
                                        dict(answer=alternate, score_awarded=alternate_score)])
        ok, bad = validate_objective_paper_response(
            response=parse_strict_json(json.dumps(dict(legacy, answers=[fill])), validate),
            manifest=dict(paper_key="test", student_id=1, target_question_ids=["Q1"]), specs=[spec], min_confidence=.8)
        assert not bad and ok[0]["detail"].score_awarded == score
        meta = ok[0]["metadata"]
        assert meta["need_review"] is review and meta["auto_scored"] is (not review)
        assert meta["candidate_readings"] == fill["candidate_readings"]
        assert ("review_waiver" in meta) is (not review)

    ids = ["Q33(P1)", "Q33(P2)"]
    parts = [dict(part_id=q, part_score=1, response_mode="short_answer_points",
                  steps=[dict(step_id="S", core_goal="写出数值", step_score=1)]) for q in ids]
    question = dict(question_id="Q33", question_type="comprehensive", max_score=2, parts=parts)
    calls = []
    def respond(prompt, images, **kwargs):
        calls.append(1)
        if len(calls) == 3:
            raise TimeoutError("TEST_PRIVATE")
        if len(calls) == 4:
            raise LLMResponseFormatError("TEST_PRIVATE")
        manifest = json.loads(kwargs["dynamic_prompt"].split("BATCH_MANIFEST_JSON)】：\n")[-1])
        paper = manifest["items"][0]
        a, b = [dict(question_id=q, score_awarded=1, confidence_score=99, observed_answer="7",
                     answer_only_correct=True, step_assessments=[]) for q in ids]
        b.update(score_awarded=0, observed_answer="", answer_is_blank_or_no_valid_work=True, answer_only_correct=False)
        if len(calls) == 2:
            step = dict(step_id="S", score_awarded=1, student_evidence="7", reason="正确", achievement="full")
            a.update(step_assessments=[dict(step, step_id="TEST_PRIVATE", part_id=ids[0])])
            b.update(step_assessments=[dict(step, part_id=ids[1])], answer_is_blank_or_no_valid_work=False,
                     observed_answer="7")
        return dict(question_id="Q33", items=[dict(paper_key=paper["paper_key"], student_id=1, grading_details=[a, b])])

    exp = GradingComparison()
    for number in (1, 2, 3, 4):
        exp.grade(number, session_id=1, paper_groups=[group], answer_regions=regions,
                  rubric={"questions": [question]}, answer_key={"questions": [dict(question_id="Q33")]},
                  llm_client=SimpleNamespace(json_from_images_once=respond), grading_model="TEST")
        assert len(calls) == number
    good, bad, timed, malformed = exp.snapshot()["samples"]
    assert [u["score"] for u in good["units"]] == [1, 0] and not good["failures"]
    assert all(u["single_result_from_score"] for u in good["units"])
    assert bad["failures"] == [dict(unit=1, reason="unknown_step"), dict(unit=2, reason="step_total")]
    assert timed["failures"] == [dict(unit=n, reason="request_timeout") for n in (1, 2)]
    assert malformed["failures"] == [dict(unit=n, reason="response_format_error") for n in (1, 2)]
    assert "TEST_PRIVATE" not in json.dumps(exp.snapshot())


def test_mixed_grading_uses_saved_answers_and_rejects_conflicting_question_ids(tmp_path, monkeypatch):
    _check_legacy_page_input(tmp_path)
    _check_model_alternatives_against_canonical_answer()
    _check_system_solution_grading()
    _check_step_selection()
    _check_omission_preserves_grade(tmp_path)
    _check_alternative_point_scores()
    db, session_id = grading_pause_resume__seed(tmp_path, [(1, "TEST-student")])
    # A fresh paper uses the production grading path with synthetic model
    # replies. Review disagreements stay candidates without extra requests.
    import copy
    import io
    from types import SimpleNamespace
    from PIL import ImageDraw
    from backend.scan_grading.ai_batch_grading_service import run_ai_batch_grading

    image_path = tmp_path / "TEST-general-grading.png"
    template_path = tmp_path / "TEST-blank-template.png"
    with Image.new("RGB", (1200, 900), "white") as image:
        draw = ImageDraw.Draw(image)
        draw.line((65, 382, 185, 382), fill="black", width=2)
        image.save(template_path)
        draw.line((120, 366, 135, 372, 120, 378), fill="black", width=3)
        draw.line((117, 382, 135, 382), fill="black", width=4)
        image.save(image_path)
    group = ExamPaperGroup(front_image=image_path, back_image=None, student_name="TEST-student", student_id=1)
    calc_steps = [{"step_id": "S1", "step_score": 1, "core_goal": "合并根式"},
                  {"step_id": "S2", "step_score": 2, "core_goal": "得出最简结果"}]
    premise_steps = [{"step_id": "S1", "step_score": 1, "core_goal": "重述直角条件"},
                     {"step_id": "S2", "step_score": 2, "core_goal": "列式并求出边长"}]
    grading_rubric = {"total_score": 24, "questions": [
        {"question_id": "Q31", "question_type": "calculation", "max_score": 3,
         "parts": [{"part_id": "Q31(P1)", "part_score": 3, "response_mode": "process_required", "steps": calc_steps}]},
        {"question_id": "Q32", "question_type": "choice", "max_score": 3,
         "stem_summary": "比较 y=(b)/(a)x 与 y=ax+b 的图象。"},
        {"question_id": "Q33", "question_type": "proof", "max_score": 6, "parts": [
            {"part_id": "Q33(P1)", "part_score": 3, "response_mode": "process_required", "steps": premise_steps},
            {"part_id": "Q33(P2)", "part_score": 3, "response_mode": "process_required", "steps": [
                premise_steps[0], {**premise_steps[1], "core_goal": "5²+12²=169"}]},
        ]},
        {"question_id": "Q34", "question_type": "choice", "max_score": 3, "options": {"A": "甲", "B": "乙", "C": "丙", "D": "丁"},
         "parts": [{"part_id": "Q34", "response_mode": "exact_objective", "part_score": 3, "steps": [{
             "step_id": "S1", "step_score": 3, "core_goal": "作答为B", "required_elements": ["作答仅选择B。"],
             "equivalent_rules": ["选B", "小写 b 也可"], "counterexamples": ["A", "C", "D", "多选未改正"],
             "deduction_rules": ["A", "C", "D", "多选未改正"],
         }]}]},
        {"question_id": "Q35", "question_type": "choice", "max_score": 3, "option_labels": ["A", "B", "C", "D"]},
        {"question_id": "Q37", "question_type": "fill_blank", "max_score": 3, "stem_summary": "写出 x 的取值范围。"},
        {"question_id": "Q36", "question_type": "calculation", "max_score": 3,
         "parts": [{"part_id": "Q36(P1)", "part_score": 3, "response_mode": "short_answer_points",
                    "steps": _three_root_answer_steps()}]},
    ]}
    grading_answers = {"questions": [
        {"question_id": "Q31", "max_score": 99, "canonical_answer": "3√2",
         "parts": [{"part_id": "Q31(P1)", "part_score": 99, "answer": "3√2", "analysis": "TEST-mathematics"}]},
        {"question_id": "Q32", "canonical_answer": "A"},
        {"question_id": "Q33", "max_score": 99, "canonical_answer": "13"},
        {"question_id": "Q34", "canonical_answer": "B"},
        {"question_id": "Q35", "canonical_answer": "A"},
        {"question_id": "Q37", "canonical_answer": "x≥1"},
        {"question_id": "Q36", "canonical_answer": "x=-2 或 x=1 或 x=3"},
    ]}
    unchanged_answers = copy.deepcopy(grading_answers)
    regions = [
        {"page": "front", "mapped_question_id": "Q31(P1)", "x": 600, "y": 100, "w": 400, "h": 250},
        {"page": "front", "mapped_question_id": "Q33(P1)", "x": 600, "y": 500, "w": 400, "h": 250},
        {"page": "front", "mapped_question_id": "Q33(P2)", "x": 600, "y": 755, "w": 400, "h": 130},
        {"page": "front", "mapped_question_id": "Q32", "x": 50, "y": 50, "w": 350, "h": 80},
        {"page": "front", "mapped_question_id": "Q34", "x": 50, "y": 140, "w": 350, "h": 80},
        {"page": "front", "mapped_question_id": "Q35", "x": 50, "y": 230, "w": 350, "h": 80},
        {"page": "front", "mapped_question_id": "Q37", "x": 95, "y": 348, "w": 65, "h": 45,
         "blank_template_path": str(template_path)},
        {"page": "front", "mapped_question_id": "Q36(P1)", "x": 50, "y": 500, "w": 350, "h": 80},
    ]
    calls = []
    request_material = {}
    sent_prompts = []

    def model_once(prompt, images, **kwargs):
        calls.append(len(images))
        sent_prompts.append("\n".join((kwargs.get("system_prompt") or "", prompt)))
        for data in images:
            with Image.open(io.BytesIO(data)) as sent_image:
                sent_image.verify()
        if "QUESTION_PAYLOAD_JSON:\n" not in prompt:
            context = json.loads(prompt.split("SCORING_CONTEXT_JSON:\n", 1)[1].split("\nBATCH_MANIFEST_JSON:", 1)[0])
            manifest = json.loads(prompt.split("BATCH_MANIFEST_JSON:\n", 1)[1])
            request_material["objective"] = context
            assert [region["question_ids"] for region in manifest["focus_regions"]] == [["Q37"], ["Q32", "Q34", "Q35"]]
            detail = manifest["focus_regions"][0]
            assert detail["kind"] == "range_fill_blank" and detail["blank_template"] is True
            bounds = detail["source_bbox"]
            assert bounds["x"] < 65 and bounds["x"] + bounds["w"] > 185
            with Image.open(io.BytesIO(images[0])) as paired:
                assert paired.format == "PNG" and paired.height > bounds["h"] * 2
            return {"paper_key": manifest["paper_key"], "student_id": 1, "answers": [
                {"question_id": "Q32", "recognized_answer": "a", "raw_answer": "𝓪", "option_labels": ["A", "B", "C", "D"],
                 "score_awarded": 3, "confidence": .98, "answer_state": "clear", "need_review": False,
                 "has_discarded_content": True, "answer_evidence": "连笔小写 a，右侧收笔上挑"},
                {"question_id": "Q34", "recognized_answer": "H", "raw_answer": "H", "option_labels": ["A", "B", "C", "D"],
                 "score_awarded": 0, "confidence": .66, "answer_state": "uncertain", "need_review": True,
                 "review_reason": "字形可能是H或A", "deduction_reason": "需复核：字形可能是H或A", "error_category": "需复核",
                 "candidate_readings": [{"answer": "H", "score_awarded": 0}, {"answer": "A", "score_awarded": 0}]},
                {"question_id": "Q35", "recognized_answer": "a", "option_labels": ["A", "B", "C", "D"],
                 "score_awarded": 3, "confidence": .98, "answer_state": "clear", "need_review": False,
                 "candidate_readings": [{"answer": "A", "score_awarded": 3}, {"answer": "D", "score_awarded": 3}]},
                {"question_id": "Q37", "raw_answer": "x≥1", "score_awarded": 3, "confidence": .95,
                 "answer_state": "clear", "need_review": False},
            ]}
        payload = json.loads(prompt.split("QUESTION_PAYLOAD_JSON:\n", 1)[1])
        manifest = json.loads(kwargs["dynamic_prompt"].split("【本批次清单 (BATCH_MANIFEST_JSON)】：\n", 1)[1])
        qid = payload["question_id"]
        request_material[qid] = payload
        target_parts = [f"{qid}(P1)", f"{qid}(P2)"] if qid == "Q33" else [f"{qid}(P1)"]
        assert manifest["focus_regions"][0]["part_ids"] == target_parts
        if qid == "Q31":
            grade = {"question_id": "Q31(P1)", "score_awarded": 1, "confidence_score": 98,
                     "observed_answer": "√18", "deduction_reason": "未化为最简根式",
                     "step_assessments": [
                         {"step_id": "S1", "achievement": "full", "score_awarded": 1, "student_evidence": "√18", "reason": "合并根式正确"},
                         {"step_id": "S2", "achievement": "none", "score_awarded": 0, "student_evidence": "√18", "missing_or_error": "未化为最简根式", "reason": "未化为最简根式"}],
                     "final_answer_simplification": {"required": True, "equivalent": True, "simplified": False,
                                                     "student_evidence": "√18", "requirement_evidence": "计算"}}
        elif qid == "Q36":
            assert '"ops"' not in json.dumps(kwargs["response_format"])
            grade = {"question_id": "Q36(P1)", "score_awarded": 2, "confidence_score": 98,
                     "observed_answer": "3，-2", "step_assessments": [
                         {"step_id": "part-1-step-1", "achievement": "full", "score_awarded": 1,
                          "student_evidence": "-2", "reason": "写出负根"},
                         {"step_id": "part-1-step-2", "achievement": "none", "score_awarded": 0,
                          "missing_or_error": "漏根 1", "reason": "未写 1"},
                         {"step_id": "part-1-step-3", "achievement": "full", "score_awarded": 1,
                          "student_evidence": "3", "reason": "写出根 3"}]}
        else:
            grade = {"question_id": "Q33(P1)", "score_awarded": 2, "confidence_score": 98,
                     "observed_answer": "5²+12²=169，边长13", "deduction_reason": "未重述直角条件",
                     "smudged_or_crossed_out": True,
                     "step_assessments": [
                         {"step_id": "S1", "achievement": "none", "score_awarded": 0, "student_evidence": "5²+12²=169", "missing_or_error": "未重述直角条件", "reason": "仅套用定理算式不能代替重述前提", "learning_impact": "local"},
                         {"step_id": "S2", "achievement": "full", "score_awarded": 2, "student_evidence": "5²+12²=169，边长13", "reason": "列式与计算正确", "learning_impact": "local"}]}
        grades = [grade]
        if qid == "Q33":
            assert "SC_TEST" not in str(payload)
            from backend.llm.structured_output import response_validator
            fmt = kwargs["response_format"]
            response_validator({"text": {"format": fmt}})
            from backend.llm.structured_output import NULLABLE_STRING, STRING, object_schema, strict_format
            probe = strict_format(fmt["name"], step={"anyOf": [
                object_schema(reason=STRING, mechanism=NULLABLE_STRING), object_schema(reason=STRING)]})
            validate = response_validator({"text": {"format": probe}})
            validate({"step": {"reason": "TEST-无标签"}})
            validate({"step": {"reason": "TEST-类型异常", "mechanism": []}})
            assert probe["schema"]["properties"]["step"]["anyOf"][0]["properties"]["mechanism"] == NULLABLE_STRING
            assert "mechanism" in str(kwargs["response_format"])
            grade["step_assessments"][0]["mechanism"] = "缺少推理依据或前提"
            grade["step_assessments"][1]["mechanism"] = "SC_UNKNOWN"
            if '"ops"' in json.dumps(fmt):
                grade["step_assessments"][1].update(
                    part_id="Q33(P1)", ops=["对勾股等式"],
                    evidence_box=dict(x1=540, y1=600, x2=640, y2=640))
            grades.append({
                "question_id": "Q33(P2)", "score_awarded": 3, "confidence_score": 98,
                "observed_answer": "5²+12²=169，边长13", "alternative_solution_detected": True,
                "step_assessments": [
                    {"step_id": "S1", "achievement": "equivalent", "score_awarded": 1,
                     "student_evidence": "有效作答体现重述直角条件。", "reason": "卷面证据满足本判定点。"},
                    {"step_id": "S2", "achievement": "full", "score_awarded": 2,
                     "student_evidence": "5²+12²=169", "reason": "列式得到正确的边长平方"},
                ],
            })
        return {"question_id": qid, "items": [{"paper_key": manifest["items"][0]["paper_key"],
                 "student_id": 1, "grading_details": grades}]}

    from path_manager import get_path_manager
    from backend.config_generation.template_analyzer import create_template_mapping_package
    from backend.question_id_contract import QuestionIdContractError
    paths = get_path_manager()
    monkeypatch.setattr(paths, "_project_root", tmp_path)
    monkeypatch.setattr(paths, "_data_root", tmp_path)
    package = create_template_mapping_package(image_path, image_path, rubric=grading_rubric,
        answer_key=grading_answers, output_dir=paths.templates_dir / f"session_{session_id}")
    model = SimpleNamespace(json_from_images_once=model_once)
    _check_compact_solution_prompt(group, regions, grading_rubric, grading_answers)
    _check_result_contract(group, regions)
    from backend.scan_grading.ai_grader import _normalize_question_tag_context
    batch_args = dict(session_id=session_id, paper_groups=[group], answer_regions=regions,
        rubric=grading_rubric, answer_key=grading_answers, llm_client=model,
        question_tag_context=_normalize_question_tag_context({"Q33(P1)": {"method": ["勾股定理"], "standard_causes": [
            {"id": "SC_TEST", "category": "过程与依据", "name": "未交代前提", "step_ids": ["S1"]}]}}),
        grading_model="TEST-no-network", batch_workers=1)
    graded = run_ai_batch_grading(**batch_args)
    result = next(iter(graded.results_by_paper_key.values()))
    metadata = result.raw_json["detail_metadata"]
    assert all("从候选读法和给分证据中排除" in prompt for prompt in sent_prompts)
    assert any("移项未变号" in prompt and "过程原因未明" in prompt and "沿用前错不重复诊断" in prompt
               and "去分母漏乘整数项" in prompt and "两式相减漏变号" in prompt
               for prompt in sent_prompts)
    assert any("客观题错因只说可核实的差异" in prompt for prompt in sent_prompts)
    assert [(d.question_id, d.score_awarded) for d in result.grading_details] == [
        ("Q31(P1)", 1), ("Q32", 3), ("Q33(P1)", 2), ("Q33(P2)", 3), ("Q34", 0), ("Q35", 3), ("Q36(P1)", 2), ("Q37", 3)]
    assert result.student_score == 17 and result.needs_human_review is True
    assert metadata["Q31(P1)"]["presentation_deduction"] == 0
    assert metadata["Q31(P1)"]["presentation_deduction_pending_review"] is True
    assert metadata["Q31(P1)"]["needs_human_review"] is True
    assert metadata["Q32"]["normalized_answer"] == "A" and metadata["Q32"]["need_review"] is False
    assert metadata["Q32"]["recognized_answer"] == "A" and metadata["Q32"]["raw_answer"] == "𝓪"
    assert metadata["Q32"]["answer_evidence"] == "连笔小写 a，右侧收笔上挑"
    assert next(q for q in request_material["objective"] if q["question_id"] == "Q32")["standard_answer"] == ["A"]
    assert metadata["Q32"]["has_discarded_content"] is True
    assert metadata["Q33(P1)"]["smudged_or_crossed_out"] is True
    assert metadata["Q33(P1)"]["needs_human_review"] is False
    assert metadata["Q33(P1)"]["step_assessments"][0]["achievement"] == "none"
    assert metadata["Q33(P1)"]["step_assessments"][0]["learning_impact"] == "local"
    assert metadata["Q33(P1)"]["step_assessments"][0]["mechanism"] == "缺少推理依据或前提"
    assert "mechanism" not in metadata["Q33(P1)"]["step_assessments"][1]
    assert "learning_impact" not in metadata["Q33(P1)"]["step_assessments"][1]
    assert metadata["Q34"]["need_review"] is False and metadata["Q35"]["need_review"] is True
    assert metadata["Q34"]["recognized_answer"] == "" and metadata["Q34"]["raw_answer"] == "H"
    assert metadata["Q34"]["review_waiver"] == "all_readings_same_score"
    same_score_detail = next(d for d in result.grading_details if d.question_id == "Q34")
    assert "需复核" not in same_score_detail.deduction_reason and same_score_detail.error_category != "需复核"
    assert metadata["Q37"]["recognized_answer"] == "x≥1" and metadata["Q37"]["need_review"] is False
    assert calls == [3, 2, 2, 2]  # The range comparison stays in the original objective request.
    assert request_material["Q31"]["answer_key"] == {
        "question_id": "Q31", "canonical_answer": "3√2",
        "parts": [{"part_id": "Q31(P1)", "answer": "3√2", "analysis": "TEST-mathematics"}]}
    assert [q["option_labels"] for q in request_material["objective"] if q["question_type"] == "choice"] == [[], ["A", "B", "C", "D"], ["A", "B", "C", "D"]]
    choice = next(q for q in request_material["objective"] if q["question_id"] == "Q34")
    assert choice["standard_answer"] == ["B"] and choice["max_score"] == 3
    assert choice["rubric"]["parts"][0]["steps"] == [{
        "step_id": "S1", "step_score": 3, "equivalent_rules": ["小写 b 也可"], "deduction_rules": ["多选未改正"],
    }]
    assert grading_rubric["questions"][3]["parts"][0]["steps"][0]["deduction_rules"] == ["A", "C", "D", "多选未改正"]
    assert grading_answers == unchanged_answers
    saved_session = db.sessions.create_grading_session("TEST-general-grading", "rubric.json", "answer.json")
    with db._connect() as connection:
        saved_paper = connection.execute(
            "INSERT INTO exam_papers(session_id,front_image,back_image,student_id,ocr_name,match_status,processing_status) "
            "VALUES(?,?,'',1,'TEST-student','matched','graded')", (saved_session, str(image_path)),
        ).lastrowid
        connection.commit()
    db.results.save_session_result(saved_session, 1, saved_paper, result)
    reopened = open_grading_repositories(db.db_path).results.get_session_results(saved_session)[0]
    assert reopened["student_score"] == 17 and reopened["needs_human_review"] == 1
    assert reopened["raw_json"]["detail_metadata"] == metadata
    saved_step = reopened["raw_json"]["detail_metadata"]["Q33(P1)"]["step_assessments"][1]
    assert saved_step["operation_checks"] == [{"stable_key": "sk_bnu24_math_g8_upper_1_1_102", "state": "met"}]
    assert "ops" not in saved_step and saved_step["score_awarded"] == 2
    review = reopened["raw_json"]["detail_metadata"]["Q33(P2)"]
    assert review["needs_human_review"] is True
    assert [(step["achievement"], step["score_awarded"]) for step in review["step_assessments"]] == [
        ("uncertain", 1), ("full", 2)]
    assert "复述了评分要求" in review["step_assessments"][0]["reason"]
    saved_items = reopened["raw_json"]["detail_metadata"]["Q36(P1)"]["step_assessments"]
    assert [(item["step_id"], item["score_awarded"]) for item in saved_items] == [
        ("part-1-step-1", 1), ("part-1-step-2", 0), ("part-1-step-3", 1)]
    assert saved_items[1]["missing_or_error"] == "漏根 1"
    from integration.diagnosis_profile_service import _observed_step_points
    result_steps = grading_rubric["questions"][-1]["parts"][0]["steps"]
    projected = SimpleNamespace(steps=result_steps, evidence_points={
        pid: {"depends_on": []} for step in result_steps for pid in step["evidence_point_ids"]})
    observed = _observed_step_points(projected, saved_items)
    assert {pid: item[0] for pid, item in observed.items()} == {
        "part-1-step-1": 1, "part-1-step-2": 0, "part-1-step-3": 1}

    # A different top-level question using the same canonical identity must
    # still stop before another paid request, even when its part is valid.
    mapping_path = Path(package["paths"]["config_path"])
    mapping = json.loads(mapping_path.read_text(encoding="utf-8"))
    mapping["questions"].append({**mapping["questions"][0], "question_id": "第31题"})
    mapping_path.write_text(json.dumps(mapping, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(QuestionIdContractError, match="同一题号 Q31"):
        run_ai_batch_grading(**batch_args)
    assert calls == [3, 2, 2, 2]

    # 非过程作答的评分单元不保留模型上报的失分影响。
    from backend.scan_grading.solution_answer_guard import validate_step_assessments
    assert validate_step_assessments(None, rubric=grading_rubric, question_id="Q36(P1)", score_awarded=2)[1]
    non_process_rubric = {"question_id": "Q33", "question_type": "proof", "parts": [
        {"part_id": "Q33(P1)", "part_score": 3, "response_mode": "short_answer_points", "steps": premise_steps}]}
    normalized_steps, steps_error = validate_step_assessments(
        [
            {"step_id": "S1", "achievement": "none", "score_awarded": 0,
             "student_evidence": "5²+12²=169", "missing_or_error": "未重述直角条件",
             "reason": "仅套用定理算式不能代替重述前提", "learning_impact": "local"},
            {"step_id": "S2", "achievement": "full", "score_awarded": 2,
             "student_evidence": "5²+12²=169，边长13", "reason": "列式与计算正确"},
        ],
        rubric=non_process_rubric, question_id="Q33(P1)", score_awarded=2,
    )
    assert steps_error is None and normalized_steps is not None
    assert normalized_steps[0]["achievement"] == "none"
    assert "learning_impact" not in normalized_steps[0]
    assert "learning_impact" not in normalized_steps[1]
