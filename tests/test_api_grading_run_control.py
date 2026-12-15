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
    from backend.scan_grading.assistant_grading import _objective_record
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
            item = {"recognized_answer": recognized, "answer_state": "clear", "confidence": 1,
                    "candidate_readings": []}
            grade = _objective_record(item, by_id[qid], "TEST-objective", {"solution_variable": ""})
            assert grade["score_awarded"] == expected_score, (qid, recognized, by_id[qid].standard_answer)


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
    assert 4 <= len(plan.operations) <= 8 and "去分母漏乘" not in plan.guidance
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
                   student_evidence="直角在A", reason="确认直角", missing_or_error="", brief="", mechanism=None,
                   carried_error_from=None, learning_impact=None, evidence_box=dict(x1=540, y1=600, x2=640, y2=640))
        for extra in ({}, {"ops": {}}, {"ops": ["2对", "8错"]}):
            validate({"step": dict(raw, **extra)})
        assert "ops" in step["required"]
        with pytest.raises(ValueError):
            validate({"step": dict(raw, score_awarded="1")})
        details = []
        for i, q in enumerate(spec.detail_question_ids):
            steps = [dict(raw, part_id=q, ops=["2对", "2对", "1错", "9错", "3对", "3错", "未知"]),
                     dict(raw, part_id=q, step_id="S2", score_awarded=0, achievement="none",
                          student_evidence="5²+12²=13", missing_or_error="斜边未平方", reason="等式右边未平方",
                          learning_impact="local", ops=["1错", "2对"])]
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
    a, b = first["step_assessments"]
    assert a["operation_checks"] == [{"stable_key": plan.operations[1], "state": "met"}]
    assert [c["state"] for c in b["operation_checks"]] == ["independent", "met"]
    assert reviewed["needs_human_review"] and all("operation_checks" not in s for s in reviewed["step_assessments"])


def test_mixed_grading_uses_saved_answers_and_rejects_conflicting_question_ids(tmp_path, monkeypatch):
    _check_model_alternatives_against_canonical_answer()
    _check_system_solution_grading()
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
        {"question_id": "Q34", "question_type": "choice", "max_score": 3, "options": {"A": "甲", "B": "乙", "C": "丙", "D": "丁"}},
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
                 "has_discarded_content": True},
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
    from backend.scan_grading.ai_grader import _normalize_question_tag_context
    batch_args = dict(session_id=session_id, paper_groups=[group], answer_regions=regions,
        rubric=grading_rubric, answer_key=grading_answers, llm_client=model,
        question_tag_context=_normalize_question_tag_context({"Q33(P1)": {"standard_causes": [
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
