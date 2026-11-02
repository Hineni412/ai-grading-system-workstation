from __future__ import annotations
import sqlite3
import pytest
from fastapi.testclient import TestClient
from backend.repositories.grading_database import open_grading_repositories
import json

from pathlib import Path
import pandas
from backend.repositories.db_manager import DBManager
from backend.reporting.report import ReportGenerator
import threading


from backend.report_results import PersonalReportStore, resolve_result_state


@pytest.fixture
def api_report_jobs_personal_api(tmp_path):
    from tests.test_api_review_routes import analysis_report__seed_analysis_session as _seed_analysis_session, analysis_report__add_personal_report_scans as _add_personal_report_scans
    from backend.api.app import create_app
    from backend.api.dependencies import get_grading_db, get_job_manager, get_reports_dir, get_job_file_service
    from backend.jobs.manager import JobManager
    from backend.jobs.store import JobStore
    from backend.files.service import JobFileService
    db = open_grading_repositories(tmp_path / "databases" / "grading.db")
    db.initialize()
    sid = _seed_analysis_session(db, tmp_path)
    papers = _add_personal_report_scans(db, sid, tmp_path)
    reports = tmp_path / "reports"
    manager = JobManager(JobStore(tmp_path / "jobs.db"), max_workers=1)
    manager.register("report_export", lambda _c: dict(generated=1, failed=0, skipped=0))
    def bundle_handler(context):
        target = reports / "test-personal-download.html"
        return dict(file_path=str(target), filename=target.name, generated=1, failed=0, skipped=0)
    manager.register("personal_report_bundle", bundle_handler)
    app = create_app()
    app.dependency_overrides[get_grading_db] = lambda: db
    app.dependency_overrides[get_job_manager] = lambda: manager
    app.dependency_overrides[get_reports_dir] = lambda: reports
    app.dependency_overrides[get_job_file_service] = lambda: JobFileService(reports)
    with TestClient(app) as client:
        try:
            yield client, db, sid, papers, reports, manager
        finally:
            manager.shutdown()
            db.close()


def test_saved_personal_report_can_open_and_export_without_current_grade_or_model(api_report_jobs_personal_api, monkeypatch):
    from backend.report_results import PersonalReportStore
    from tests.test_api_review_routes import analysis_report_PERSONAL_NARRATIVE as PERSONAL_NARRATIVE
    client, db, sid, papers, reports, manager = api_report_jobs_personal_api
    student_id = papers[0]['student_id']
    store = PersonalReportStore(reports)
    store.save(sid, student_id, narrative=PERSONAL_NARRATIVE,
               source={'student_name': 'TEST-saved-name', 'session_name': 'TEST-saved-exam'})
    with sqlite3.connect(db.db_path) as connection:
        connection.execute("UPDATE session_attendance SET attendance_status='absent' WHERE session_id=? AND student_id=?", (sid, student_id))
    monkeypatch.setattr('backend.model_profiles.content_generation.resolve_content_generation_settings',
                        lambda: pytest.fail('读取和导出保存正文不得初始化模型配置'))
    before = {path: path.read_bytes() for path in reports.rglob('*.json')}
    state = client.get(f'/api/sessions/{sid}/personal-reports').json()['students']
    assert next(row for row in state if row['student_id'] == student_id)['status'] == 'current'
    html = client.get(f'/api/sessions/{sid}/personal-reports/{student_id}/html')
    assert html.status_code == 200
    assert '选择题全对，基础扎实' in html.text
    assert 'TEST-saved-name' in html.text
    assert '当前没有可展示的成绩' in html.text
    exported = client.post(f'/api/sessions/{sid}/reports/export', json={'report_type': 'personal_analysis_html'})
    assert exported.status_code == 202
    manager.wait(exported.json()['id'], timeout=5)
    assert before == {path: path.read_bytes() for path in reports.rglob('*.json')}

    # 离线自包含渲染：同一物理页只嵌一次，多题区通过共享 <use> 引用。
    import shutil
    import zipfile
    from types import SimpleNamespace
    from PIL import Image
    from backend.personal_reports import render_personal_report
    from backend.session_analysis import infer_data_root
    present_id = next(p['student_id'] for p in papers if p['student_id'] != student_id)
    offline_html = render_personal_report(db, sid, present_id, reports,
                                          narrative_mode='none', online=False)
    assert offline_html.count('data-answer-page-key=') == 1
    assert '<use href="#ap-' in offline_html
    assert 'data:image' in offline_html  # 自包含单 HTML 仍内嵌唯一页面



    # ZIP 打包同一物理页只落一个资源文件，解包搬到新目录后仍可显示。
    from backend.reporting.analysis_report_exporter import _write_personal_zip, _personal_image_inputs
    single = reports.parent / 'report-one.html'
    single.write_text(offline_html, encoding='utf-8')
    target_zip = reports.parent / 'TEST-personal.zip'
    with zipfile.ZipFile(target_zip, 'w', zipfile.ZIP_DEFLATED) as bundle:
        _write_personal_zip(bundle, [single])
    with zipfile.ZipFile(target_zip) as bundle:
        page_members = [n for n in bundle.namelist() if n.startswith('answer_pages/')]
        zipped_html = bundle.read('report-one.html').decode('utf-8')
    assert len(page_members) == 1
    assert 'data:image' not in zipped_html and 'answer_pages/' in zipped_html
    extracted = reports.parent / 'TEST-report-extracted'
    with zipfile.ZipFile(target_zip) as bundle:
        bundle.extractall(extracted)
    moved = reports.parent / 'TEST-report-moved'
    shutil.copytree(extracted, moved)
    page_resource = next((moved / 'answer_pages').iterdir())
    with Image.open(page_resource) as page_image:
        page_image.load()
        assert page_image.size[0] > 0 and page_image.size[1] > 0
    assert (moved / 'report-one.html').is_file()

    # 已切换的 V2 归档不能作为 AI 原图输入；已存正文阅读不受影响。
    data_root = infer_data_root(db.db_path)
    archive_receipt = data_root / 'exams' / f'session_{sid}' / 'page_archive_receipt.json'
    archive_receipt.parent.mkdir(parents=True, exist_ok=True)
    archive_receipt.write_text(json.dumps({
        'version': 2, 'session_id': sid, 'state': 'archived', 'source_revision': 'r',
        'files': []}), encoding='utf-8')
    with pytest.raises(ValueError, match='压缩归档'):
        _personal_image_inputs(SimpleNamespace(session_id=sid), SimpleNamespace(material_notes=[]),
                               {}, None, data_root)
    archive_receipt.unlink()
    assert before == {path: path.read_bytes() for path in reports.rglob('*.json')}


def _write_rubric(tmp_path: Path) -> Path:
    from path_manager import get_path_manager

    controlled_dir = (
        get_path_manager().data_root / "config" / "uploaded" / "report-test"
    )
    controlled_dir.mkdir(parents=True, exist_ok=True)
    rubric_path = controlled_dir / f"rubric-{tmp_path.name}.json"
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
    return rubric_path


def _seed_mixed_session(tmp_path: Path) -> Path:
    """AI-graded session where Q1 was overridden by a teacher lock."""
    db_path = tmp_path / "grading.db"
    rubric_path = _write_rubric(tmp_path)
    db = DBManager(db_path)
    db.initialize()
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            """
            INSERT INTO grading_sessions (id, session_name, rubric_path, answer_key_path)
            VALUES (1, '期末测试', ?, '')
            """,
            (str(rubric_path),),
        )
        conn.execute(
            "INSERT INTO students (id, student_code, name, class_name) "
            "VALUES (1, '001', '张三', '一班')"
        )
        conn.execute(
            """
            INSERT INTO exam_papers (
                id, session_id, front_image, back_image, student_id,
                match_status, processing_status
            ) VALUES (1, 1, 'front.jpg', 'back.jpg', 1, 'matched', 'graded')
            """
        )
        conn.execute(
            """
            INSERT INTO session_results (
                id, session_id, student_id, paper_id, total_score, student_score,
                ai_student_score, needs_human_review, raw_json
            ) VALUES (1, 1, 1, 1, 10, 8, 7, 0, '{}')
            """
        )
        conn.execute(
            """
            INSERT INTO session_details (
                id, result_id, question_id, score_awarded, ai_score_awarded,
                deduction_reason, knowledge_ids, error_category, error_summary
            ) VALUES
                (1, 1, 'Q1', 5, 4, '教师认定满分', '["K1"]', '教师已确认', 'teacher_score_locked'),
                (2, 1, 'Q2', 3, 3, '计算错误', '["K2"]', NULL, NULL)
            """
        )
        conn.execute(
            """
            INSERT INTO teacher_score_locks (
                session_id, scan_batch_id, student_id, question_id,
                score_awarded, max_score, deduction_reason,
                source_target_type, source_target_id
            ) VALUES (1, 'batch-1', 1, 'Q1', 5, 5, '教师认定满分', 'session_detail', 1)
            """
        )
        conn.commit()
    return db_path


def _seed_manual_only_session(tmp_path: Path) -> Path:
    """No AI results at all; only teacher score locks exist."""
    db_path = tmp_path / "grading.db"
    rubric_path = _write_rubric(tmp_path)
    db = DBManager(db_path)
    db.initialize()
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            """
            INSERT INTO grading_sessions (id, session_name, rubric_path, answer_key_path)
            VALUES (1, '纯人工测试', ?, '')
            """,
            (str(rubric_path),),
        )
        conn.execute(
            "INSERT INTO students (id, student_code, name, class_name) "
            "VALUES (1, '001', '张三', '一班')"
        )
        conn.execute(
            """
            INSERT INTO exam_papers (
                id, session_id, front_image, back_image, student_id,
                match_status, processing_status
            ) VALUES (1, 1, 'front.jpg', 'back.jpg', 1, 'matched', 'graded')
            """
        )
        conn.execute(
            """
            INSERT INTO teacher_score_locks (
                session_id, scan_batch_id, student_id, question_id,
                score_awarded, max_score, deduction_reason,
                source_target_type, source_target_id
            ) VALUES
                (1, 'batch-1', 1, 'Q1', 4, 5, '步骤分', 'exam_paper', 1),
                (1, 'batch-1', 1, 'Q2', 3, 5, NULL, 'exam_paper', 1)
            """
        )
        conn.commit()
    return db_path


def test_comparison_sheet_shows_ai_teacher_and_final_scores(tmp_path: Path) -> None:
    db_path = _seed_mixed_session(tmp_path)

    export_path = ReportGenerator(db_path, tmp_path / "reports").export_session(1)
    compare = pandas.read_excel(export_path, sheet_name="AI与人工分对比", header=2)

    assert list(compare.columns) == [
        "班级",
        "学号",
        "学生姓名",
        "题号",
        "满分",
        "AI 得分",
        "人工得分",
        "最终得分",
    ]
    rows = {str(row["题号"]): row for _, row in compare.iterrows()}
    # 只保留教师实际打过分的行；Q2 没有人工得分，不再出现在对比页。
    assert set(rows) == {"Q1"}
    assert rows["Q1"]["AI 得分"] == 4
    assert rows["Q1"]["人工得分"] == 5
    assert rows["Q1"]["最终得分"] == 5


def test_manual_only_session_exports_with_empty_ai_track(tmp_path: Path) -> None:
    db_path = _seed_manual_only_session(tmp_path)

    export_path = ReportGenerator(db_path, tmp_path / "reports").export_session(1)

    compare = pandas.read_excel(export_path, sheet_name="AI与人工分对比", header=2)
    assert len(compare) == 2
    rows = {str(row["题号"]): row for _, row in compare.iterrows()}
    assert pandas.isna(rows["Q1"]["AI 得分"])
    assert rows["Q1"]["人工得分"] == 4
    assert rows["Q1"]["最终得分"] == 4
    assert rows["Q2"]["人工得分"] == 3
    assert rows["Q2"]["最终得分"] == 3

    scores = pandas.read_excel(export_path, sheet_name="班级成绩总表", header=None)
    assert "张三" in scores.astype(str).values
    assert 7 in scores.values


def test_report_cancel_during_export_does_not_publish_xlsx(tmp_path) -> None:
    from backend.jobs.default_handlers import register_default_job_handlers
    from backend.jobs.manager import JobManager
    from backend.jobs.store import JobStore

    started = threading.Event()
    release = threading.Event()

    class BlockingReportGenerator:
        def __init__(self, _db_path: Path, reports_dir: Path) -> None:
            self.reports_dir = reports_dir

        def export_session(self, session_id: int) -> Path:
            output_path = self.reports_dir / f"session-{session_id}.xlsx"
            output_path.parent.mkdir(parents=True, exist_ok=True)
            output_path.write_bytes(b"staged")
            started.set()
            assert release.wait(3)
            return output_path

    reports_dir = tmp_path / "reports"
    manager = JobManager(JobStore(tmp_path / "jobs.db"), max_workers=1)
    register_default_job_handlers(
        manager,
        db_path=tmp_path / "grading.db",
        reports_dir=reports_dir,
        report_generator_factory=BlockingReportGenerator,
    )
    try:
        job = manager.submit("report_export", {"session_id": 42})
        assert started.wait(3)
        assert manager.cancel(job.id) is True
        requested = manager.get(job.id)
        assert requested is not None
        assert requested.status == "running"

        release.set()
        manager.wait(job.id, timeout=5)

        loaded = manager.get(job.id)
        assert loaded is not None
        assert loaded.status == "cancelled"
        assert list(reports_dir.glob("*.xlsx")) == []
        assert list(reports_dir.glob(".job-*")) == []
    finally:
        release.set()
        manager.shutdown()


def test_personal_report_export_reuses_pipeline_content_without_model_calls(
    tmp_path,
    monkeypatch,
) -> None:
    """报告导出复用「AI 整理」产物：cache_only 口径、不持有客户端、零模型调用。"""
    from backend.jobs.default_handlers import register_default_job_handlers
    from backend.jobs.manager import JobManager
    from backend.jobs.store import JobStore
    from backend.repositories.grading_database import open_grading_repositories
    from tests.test_api_review_routes import analysis_report__seed_analysis_session as _seed_analysis_session

    db = open_grading_repositories(tmp_path / "databases" / "grading.db")
    db.initialize()
    session_id = _seed_analysis_session(db, tmp_path)

    class FailingClient:
        def __init__(self) -> None:
            self.calls = 0

        def json_from_text(self, prompt, **kwargs):
            self.calls += 1
            raise TimeoutError("synthetic")

    captured: dict[str, object] = {}

    class FakeAnalysisExporter:
        def __init__(self, db, output_dir: Path, **kwargs) -> None:
            captured.update(kwargs)
            self.output_dir = output_dir

        def export_session(self, session_id: int, report_type: str, **kwargs) -> Path:
            captured["export_kwargs"] = kwargs
            output_path = self.output_dir / "个人分析报告.zip"
            output_path.write_bytes(b"zip")
            return output_path

    failing = FailingClient()
    manager = JobManager(JobStore(tmp_path / "jobs.db"), max_workers=1)
    register_default_job_handlers(
        manager,
        db_path=db.db_path,
        reports_dir=tmp_path / "reports",
        analysis_report_exporter_factory=FakeAnalysisExporter,
        analysis_llm_client_factory=lambda: failing,
    )
    job = manager.submit(
        "report_export",
        {"session_id": session_id, "report_type": "personal_analysis_html"},
    )
    manager.wait(job.id, timeout=10)
    loaded = manager.get(job.id)
    assert loaded.status == "succeeded"
    assert captured["llm_client_factory"] is None
    assert captured["export_kwargs"]["narrative_mode"] == "cache_only"
    assert failing.calls == 0  # 导出不再运行错因整理或叙述生成
    assert "cause_analysis" not in loaded.result
    assert Path(loaded.result["file_path"]).is_file()

    # 同一个保存后再导出的业务流程也覆盖课堂课件：错因卡、修订冲突、
    # 独立资源与来源更新，不新增测试文件或用例。
    from backend.api.app import create_app
    from backend.api.dependencies import (get_grading_db, get_job_manager, get_reports_dir,
        get_data_root, get_question_bank_db_path, get_job_file_service)
    from backend.files.service import JobFileService
    from backend.class_analysis import assemble_cause_data, build_cause_inputs, save_cause_result, ClassAnalysisStateStore
    from tests.test_api_review_routes import analysis_report__add_personal_report_scans
    from types import SimpleNamespace
    import copy
    import re

    papers = analysis_report__add_personal_report_scans(db, session_id, tmp_path)
    rubric_path = Path(db.sessions.get_grading_session(session_id)["rubric_path"])
    rubric = json.loads(rubric_path.read_text(encoding="utf-8"))
    rubric["questions"][1]["steps"] = [dict(step_id="S1", core_goal="TEST-建立等量关系", step_score=20),
                                          dict(step_id="S2", core_goal="TEST-完成推导", step_score=20)]
    rubric_path.write_text(json.dumps(rubric, ensure_ascii=False), encoding="utf-8")
    with sqlite3.connect(db.db_path) as conn:
        from PIL import Image
        (tmp_path / "exams").mkdir(exist_ok=True)
        for paper in papers:
            target = tmp_path / "exams" / f"TEST-{paper['id']}.png"
            Image.new("RGB", (400, 300), "white").save(target)
            conn.execute("UPDATE exam_papers SET front_image=? WHERE id=?", (str(target), paper["id"]))
            conn.execute("UPDATE session_details SET deduction_reason=?,error_summary=? WHERE question_id='Q2' "
                         "AND result_id IN (SELECT id FROM session_results WHERE paper_id=?)",
                         (f"TEST-不同错误表现-{paper['id']}", f"TEST-错误-{paper['id']}", paper["id"]))
    # The scan helper inserts rows directly; complete their normal region
    # identities before taking a lesson snapshot.
    db.initialize()
    data = assemble_cause_data(db, session_id, data_root=tmp_path, include_markup=False)
    source = next(s for s in build_cause_inputs(data) if s["question_id"] == "Q2")
    evidence_ids = [s["id"] for s in source["evidence"]]
    assert len(evidence_ids) == 2
    save_cause_result(ClassAnalysisStateStore(tmp_path / "reports"), session_id, source, dict(groups=[
        dict(kind="error", category="概念理解", reason="TEST-条件理解错误", manifestation="TEST-遗漏条件", evidence_ids=evidence_ids[:1]),
        dict(kind="error", category="方法与思路", reason="TEST-推导方向错误", manifestation="TEST-误用关系", evidence_ids=evidence_ids[1:]),
        dict(kind="process", category="过程与依据", reason="TEST-依据缺项", manifestation="TEST-缺少依据", evidence_ids=evidence_ids[1:]),
    ]), origin="teacher", data=data)
    app = create_app()
    def lesson_dependency(value):
        return lambda: value
    for dependency, value in ((get_grading_db, db), (get_job_manager, manager),
            (get_reports_dir, tmp_path / "reports"), (get_data_root, tmp_path),
            (get_question_bank_db_path, tmp_path / "no-bank.db"), (get_job_file_service, JobFileService(tmp_path / "reports"))):
        app.dependency_overrides[dependency] = lesson_dependency(value)
    base = f"/api/sessions/{session_id}/review-lesson"
    with TestClient(app) as client:
        first = client.get(base).json()
        assert first["draft"] is None and first["legacy_draft"] is False
        created = client.post(base)
        assert created.status_code == 200, created.text
        draft = created.json()["draft"]
        assert draft["student_count"] == 2 and draft["revision"] == 1
        deck = created.json()["deck"]
        card = next(c for c in deck["cards"].values()
                    if any(i["id"] == "Q2" for i in c["items"]))
        item = next(i for i in card["items"] if i["id"] == "Q2")
        assert [s["id"] for p in item["parts"] for s in p["steps"]] == ["S1", "S2"]
        real_cards = [e for p in item["parts"] for s in p["steps"]
                      for e in s["errors"] if not e["predicted"]] \
            + [e for e in item["errors_unplaced"] if not e["predicted"]]
        assert len(real_cards) == 3 and all(e["included"] for e in real_cards)
        assert all(s.get("key") and s.get("label")
                   for e in real_cards for s in e["samples"])
        blob = json.dumps(deck, ensure_ascii=False)
        assert "张三" not in blob and "student_id" not in blob
        expected = ("不讲" if card["rate"] >= 0.70 else
                    "略讲" if card["rate"] >= 0.55 else "精讲")
        assert card["tier"] == expected and card["arranged"] == (card["tier"] != "不讲")
        plan = copy.deepcopy(draft["plan"])
        cplan = plan["cards"][card["id"]]
        cplan["tier"] = "精讲"
        cplan["arranged"] = True
        iplan = cplan["items"]["Q2"]
        err_ids = [e["id"] for e in real_cards]
        iplan["errors"][err_ids[0]]["included"] = False
        iplan["errors"][err_ids[1]]["focus"] = [0.1, 0.1, 0.5, 0.5]
        iplan["steps"]["S1"]["prompt_html"] = "TEST-先找等量关系"
        pool_key = item["crop_pool"][0]["key"]
        iplan["added"] = [dict(id=f"Q2::S2::pool::{pool_key}", step="S2",
                               key=pool_key, included=True, focus=None,
                               title="TEST-补充原卷")]
        saved = client.put(base, json=dict(revision=draft["revision"], plan=plan))
        assert saved.status_code == 200, saved.text
        saved = saved.json()["draft"]
        assert saved["revision"] == 2
        reopened = client.get(base).json()
        assert reopened["draft"]["plan"] == saved["plan"]
        wdeck = reopened["deck"]
        witem = next(i for i in wdeck["cards"][card["id"]]["items"] if i["id"] == "Q2")
        wsteps = {s["id"]: s for p in witem["parts"] for s in p["steps"]}
        assert wsteps["S1"]["prompt_html"] == "TEST-先找等量关系"
        werrs = {e["id"]: e for p in witem["parts"] for s in p["steps"] for e in s["errors"]}
        werrs.update({e["id"]: e for e in witem["errors_unplaced"]})
        assert werrs[err_ids[0]]["included"] is False
        assert werrs[err_ids[1]]["focus"] == [0.1, 0.1, 0.5, 0.5]
        assert any(e.get("added") and e["step"] == "S2" for e in wsteps["S2"]["errors"])
        stale = client.put(base, json=dict(revision=draft["revision"], plan=plan))
        assert stale.status_code == 409
        bad = copy.deepcopy(saved["plan"])
        bad["cards"][card["id"]]["items"]["Q2"]["added"][0]["key"] = "999999:999999"
        assert client.put(base, json=dict(revision=saved["revision"], plan=bad)).status_code == 422
        # Restart initialization leaves an unchanged lesson usable without
        # asking the teacher to discard and reselect the original samples.
        db.initialize()
        reopened = client.get(base).json()
        assert reopened["source_changed"] is False
        assert reopened["draft"]["plan"] == saved["plan"]
        exported = client.post(base + "/exports", json=dict(revision=saved["revision"]))
        assert exported.status_code == 200, exported.text
        exported = exported.json()
        manager.wait(exported["id"], timeout=30)
        artifact = manager.get(exported["id"])
        assert artifact.status == "succeeded", artifact.error
        assert artifact.result["model_calls"] == 0 and failing.calls == 0
        rendered = client.get(base + f"/exports/{artifact.id}/html")
        assert rendered.status_code == 200
        assert "张三" not in rendered.text
        assert not re.search(r'<(?:script|link)[^>]+(?:src|href)=["\'](?:https?:|/api/)', rendered.text)
        lesson = json.loads(re.search(r'<script type="application/json" id="lesson-data">(.*?)</script>', rendered.text, re.S)[1])
        q2_item = next(i for i in lesson["cards"][card["id"]]["items"] if i["id"] == "Q2")
        kept = [e for p in q2_item["parts"] for s in p["steps"] for e in s["errors"]] \
            + q2_item["errors_unplaced"]
        assert err_ids[0] not in {e["id"] for e in kept}
        assert "TEST-先找等量关系" in json.dumps(lesson, ensure_ascii=False)
        assert all(v.startswith("data:image/") for v in lesson["assets"].values())
        sample_keys = {s["key"] for e in kept for s in e["samples"]}
        assert len(lesson["assets"]) == len(sample_keys)
        assert client.post(base + "/exports", json=dict(revision=saved["revision"])).json()["id"] == artifact.id
        assert any(j["id"] == artifact.id for j in client.get(f"/api/sessions/{session_id}/reports/context").json()["jobs"])
        assert client.post("/api/jobs/review_lesson_export", json={"payload": {}}).status_code == 422

        # 来源更新须先确认，更新前完整稿可恢复；错因卡设置回到新默认。
        before_update = client.get(base).json()["draft"]
        with sqlite3.connect(db.db_path) as conn:
            conn.execute("UPDATE session_details SET deduction_reason=deduction_reason || ' TEST-更新' WHERE question_id='Q2'")
        assert client.get(base).json()["source_changed"] is True
        proposed = client.post(base + "/refresh", json=dict(revision=before_update["revision"]))
        assert proposed.status_code == 200, proposed.text
        assert proposed.json()["errors_to_review"] >= 1
        assert client.get(base).json()["draft"]["source_id"] == before_update["source_id"]
        refreshed = client.post(base + "/refresh", json=dict(revision=before_update["revision"], source_id=proposed.json()["source_id"]))
        assert refreshed.status_code == 200, refreshed.text
        new_iplan = refreshed.json()["draft"]["plan"]["cards"][card["id"]]["items"]["Q2"]
        assert refreshed.json()["draft"]["plan"]["cards"][card["id"]]["tier"] == "精讲"
        assert new_iplan["steps"]["S1"]["prompt_html"] == "TEST-先找等量关系"
        assert new_iplan["added"] == []
        assert all(v["focus"] is None for v in new_iplan["errors"].values())
        restored = client.post(base + "/restore-before-refresh", json=dict(revision=refreshed.json()["draft"]["revision"]))
        assert restored.status_code == 200, restored.text
        assert restored.json()["draft"]["plan"] == before_update["plan"]
        download = client.get(f"/api/jobs/{artifact.id}/download")
        assert download.status_code == 200 and 'id="lesson-data"' in download.text
        assert manager.get(artifact.id).result.get("file_path") in (None, "")
        assert failing.calls == 0
    manager.shutdown()
    db.close()


def report_results__tree_contents(root: Path) -> dict:
    return {str(path.relative_to(root)): (path.read_bytes(), path.stat().st_mtime_ns)
            if path.is_file() else None for path in root.rglob('*')}


@pytest.mark.parametrize('failure', ['no_result', 'replace_failed'])
def test_unsuccessful_save_keeps_previous_success_and_leaves_no_temporary_file(tmp_path, monkeypatch, failure):
    import backend.report_results as results
    from backend.review_lessons.store import LessonStore
    import copy
    store = PersonalReportStore(tmp_path)
    previous = store.save(1, 2, narrative={'summary': 'TEST-上次成功'}, needs_update=True)
    lesson = LessonStore(tmp_path, 1)
    empty_deck = {"cards": {}, "views": {"chapter": [], "paper": []},
                  "view": "chapter", "card_order": [], "data_level": {"notices": []}}
    previous_lesson = lesson.create(lambda: (
        {"session_id": 1, "class_name": "", "source_version": "TEST-v1"}, empty_deck, {}))
    changed_plan = {"view": "paper",
                    "orders": {"chapter": {}, "paper": {}}, "cards": {}}
    before = report_results__tree_contents(tmp_path)
    if failure == 'no_result':
        with pytest.raises(ValueError):
            store.save(1, 2, narrative=None)
        with pytest.raises(ValueError):
            lesson.save(1, dict(modules=[], items={}))
    else:
        original = results.os.replace
        def fail_selected(source, target):
            if Path(target) in {store._path(1, 2), lesson.path}:
                raise OSError('TEST-atomic-replace-failed')
            return original(source, target)
        monkeypatch.setattr(results.os, 'replace', fail_selected)
        with pytest.raises(OSError):
            store.save(1, 2, narrative={'summary': 'TEST-未采用的新内容'})
        with pytest.raises(OSError):
            lesson.save(1, changed_plan)
    assert store.load(1, 2) == previous
    assert lesson.load() == previous_lesson
    assert report_results__tree_contents(tmp_path) == before


def report_results__write_legacy_results(root: Path, style: str, session_id: int = 7) -> dict[int, dict]:
    if style == 'class_state':
        cache = root / '.cache'
        index = root / '.class_analysis' / f'{session_id}.json'
        key = 'personal_index'
    else:
        cache = root / '.analysis_narrative_cache'
        index = cache / 'personal_index' / f'session_{session_id}.json'
        key = 'students'
    cache.mkdir(parents=True, exist_ok=True)
    index.parent.mkdir(parents=True, exist_ok=True)
    narratives = {11: {'summary': 'TEST-旧缓存正文'}, 22: {'summary': 'TEST-旧内嵌正文'}}
    (cache / 'TEST-key-11.json').write_text(json.dumps({'version': 99, 'narrative': narratives[11]}), encoding='utf-8')
    (cache / 'TEST-orphan.json').write_text(json.dumps({'version': 1, 'narrative': {'summary': 'TEST-无归属正文'}}), encoding='utf-8')
    index.write_text(json.dumps({'version': 99, key: {
        '11': {'cache_key': 'TEST-key-11', 'student_revision': 'TEST-old-value', 'prompt_version': 'TEST-old-method',
               'generated_at': '2026-01-01T00:00:00'},
        '22': {'narrative': narratives[22], 'generated_at': '2026-01-02T00:00:00'},
        'ignored-entry': {'cache_key': 'TEST-orphan'},
    }}), encoding='utf-8')
    return narratives


@pytest.mark.parametrize('style', ['class_state', 'narrative_cache'])
def test_current_success_wins_without_erasing_legacy_sources(tmp_path, style):
    reports = tmp_path / 'TEST-reports'
    narratives = report_results__write_legacy_results(reports, style)
    store = PersonalReportStore(reports)
    legacy_before = report_results__tree_contents(reports)
    saved = store.save(7, 11, narrative={'summary': 'TEST-当前采用正文'})
    current_before = report_results__tree_contents(reports)
    assert store.load(7, 11) == saved
    assert store.list(7)[22]['narrative'] == narratives[22]
    assert set(store.list(7)) == {11, 22}
    assert report_results__tree_contents(reports) == current_before
    assert all(report_results__tree_contents(reports)[name] == value for name, value in legacy_before.items())
    assert len(list(store._session_dir(7).glob('*.json'))) == 1


@pytest.mark.parametrize('style', ['class_state', 'narrative_cache'])
def test_bad_primary_file_can_show_legacy_body_without_repairing_either_file(tmp_path, style):
    reports = tmp_path / 'TEST-reports'
    narratives = report_results__write_legacy_results(reports, style)
    store = PersonalReportStore(reports)
    target = store._path(7, 11)
    target.parent.mkdir(parents=True)
    target.write_text('TEST-bad-json', encoding='utf-8')
    before = report_results__tree_contents(reports)
    saved = store.load(7, 11)
    assert saved['narrative'] == narratives[11] and saved['read_error']
    assert resolve_result_state(saved, 'personal_report')['status'] == 'current'
    assert store.list(7)[11]['narrative'] == narratives[11]
    assert report_results__tree_contents(reports) == before
