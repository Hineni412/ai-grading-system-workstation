from __future__ import annotations
import sqlite3
from contextlib import closing
import pytest
from fastapi.testclient import TestClient
from backend.repositories.grading_database import open_grading_repositories
import json

from pathlib import Path
import pandas
from backend.repositories.db_manager import DBManager
from backend.reporting.report import ReportGenerator


from backend.report_results import PersonalReportStore, resolve_result_state


@pytest.fixture
def api_report_jobs_personal_api(tmp_path):
    from tests.test_api_review_routes import analysis_report__seed_analysis_session as _seed_analysis_session, analysis_report__add_personal_report_scans as _add_personal_report_scans
    from backend.api.app import create_app
    from backend.api.dependencies import get_grading_db, get_job_manager, get_reports_dir, get_job_file_service, get_ops_write_service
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
    from types import SimpleNamespace

    # The app uses its real routes. Use the fixture's already initialized grading
    # DB rather than starting background maintenance against an unrelated root.
    app = create_app(path_manager=SimpleNamespace(project_root=tmp_path, version="TEST"))
    app.dependency_overrides[get_grading_db] = lambda: db
    app.dependency_overrides[get_job_manager] = lambda: manager
    app.dependency_overrides[get_ops_write_service] = object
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
               source={'student_name': 'TEST-saved-name', 'session_name': 'TEST-saved-exam'},
               score_revision=db.reports.score_revisions(sid).get(student_id, 0))
    states_url = f'/api/sessions/{sid}/personal-reports'
    state = client.get(states_url).json()['students']
    assert next(row for row in state if row['student_id'] == student_id)['status'] == 'current'

    # 掌握度每次渲染都读后台发布；学情肖像读发布行，渲染不做按时间的现算。
    from backend.reporting import analysis_report_exporter as exporter_module
    from integration.diagnosis_profile_service import DiagnosisProfileService
    from question_bank.database.schema import initialize_database
    from question_bank.stored_json import encode_stored_blob
    from tests.current_knowledge_support import install_current_knowledge
    import pickle
    from backend.session_analysis import infer_data_root
    qb_path = infer_data_root(db.db_path) / "databases" / "question_bank.db"
    qb_path.parent.mkdir(parents=True, exist_ok=True)
    initialize_database(qb_path)
    install_current_knowledge(qb_path)
    volume = "TEST-volume"
    with closing(sqlite3.connect(db.db_path)) as connection, connection:
        connection.execute(
            "UPDATE grading_sessions SET curriculum_volume_id=? WHERE id=?",
            (volume, sid))
    present_id = next(p['student_id'] for p in papers if p['student_id'] != student_id)
    portrait = {str(present_id): {"k-portrait": {
        "tier": "stable", "observation_count": 3,
        "full_correct_count": 2, "recent_trend": "up"}}}
    with closing(sqlite3.connect(qb_path)) as connection, connection:
        connection.execute(
            "INSERT INTO semester_mastery_responses (volume_id,request_key,validity,content) "
            "VALUES(?,?,?,?)",
            (volume, f"personal-portrait:{sid}", "personal-portrait",
             encode_stored_blob(pickle.dumps(portrait))))
    mastery_calls = []
    real_semester_mastery = DiagnosisProfileService.semester_mastery
    def _spy_semester_mastery(self, profile, **kwargs):
        mastery_calls.append(kwargs)
        return real_semester_mastery(self, profile, **kwargs)
    seen_knowledge = []
    real_knowledge_view = exporter_module._personal_knowledge_view
    def _spy_knowledge_view(data, student):
        seen_knowledge.append((data.knowledge_structure, student.knowledge_mastery,
                               student.portrait_mastery))
        return real_knowledge_view(data, student)
    monkeypatch.setattr(DiagnosisProfileService, "semester_mastery", _spy_semester_mastery)
    monkeypatch.setattr(exporter_module, "_personal_knowledge_view", _spy_knowledge_view)

    with closing(sqlite3.connect(db.db_path)) as connection, connection:
        connection.execute("UPDATE session_attendance SET attendance_status='absent' WHERE session_id=? AND student_id=?", (sid, student_id))
    monkeypatch.setattr('backend.model_profiles.content_generation.resolve_content_generation_settings',
                        lambda: pytest.fail('读取和导出保存正文不得初始化模型配置'))
    before = {path: path.read_bytes() for path in reports.rglob('*.json')}
    state = client.get(states_url).json()['students']
    assert next(row for row in state if row['student_id'] == student_id)['status'] == 'stale'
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
    from io import BytesIO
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
    # 在册学生渲染从发布行读到学情肖像；渲染全程不按时间现算掌握度。
    assert any(
        portrait.get('k-portrait', {}).get('observation_count') == 3
        for _, _, portrait in seen_knowledge
    )
    assert all(call.get('evidence_until') is None for call in mastery_calls)

    shots_url = f'/api/sessions/{sid}/personal-reports/{present_id}/shots'
    shot = client.get(f'{shots_url}/Q1')
    assert shot.status_code == 200 and shot.headers['content-type'] == 'image/jpeg'
    assert shot.headers['cache-control'] == 'no-store'
    with Image.open(BytesIO(shot.content)) as image:
        red, green, blue = image.getpixel((image.width // 2, image.height // 2))
        assert blue > 200 and red < 50 and green < 50
    assert client.get(f'{shots_url}/Q99').status_code == 404
    assert client.get(f'/api/sessions/{sid}/personal-reports/{student_id}/shots/Q1').status_code == 404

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

    # A reassigned paper makes the other saved report stale. A revoked student's
    # ordinary absence had been readable above, but the revoked report must be hidden.
    store.save(sid, present_id, narrative=PERSONAL_NARRATIVE, generated_at="2000-01-01T00:00:00")
    historical_url = f'/api/students/{student_id}/personal-reports'
    historical = client.get(historical_url).json()['sessions']
    assert next(report for report in historical if report['session_id'] == sid)['status'] == 'stale'
    with closing(sqlite3.connect(db.db_path)) as connection, connection:
        connection.execute(
            "UPDATE session_attendance SET source_reason='教师解除错误答卷关联', created_at='2099-01-01 00:00:00' "
            "WHERE session_id=? AND student_id=?", (sid, student_id),
        )
    current = {row['student_id']: row for row in client.get(f'/api/sessions/{sid}/personal-reports').json()['students']}
    for report_student_id, expected in [(student_id, 'unavailable'), (present_id, 'stale')]:
        history = client.get(f'/api/students/{report_student_id}/personal-reports').json()['sessions']
        report = next(row for row in history if row['session_id'] == sid)
        assert (report['status'], report['reason']) == (expected, current[report_student_id]['reason'])
        assert current[report_student_id]['status'] == expected
    revoked = client.get(f'/api/sessions/{sid}/personal-reports/{student_id}/html')
    assert revoked.status_code == 409 and revoked.json()['error']['code'] == 'personal_report_unavailable'
    stale = client.get(f'/api/sessions/{sid}/personal-reports/{present_id}/html')
    assert stale.status_code == 200 and '选择题全对，基础扎实' in stale.text
    assert store.load(sid, student_id)['narrative'] == PERSONAL_NARRATIVE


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


def test_manual_only_session_exports_with_empty_ai_track(tmp_path: Path) -> None:
    from backend.session_analysis import assemble_session_analysis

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

    with closing(open_grading_repositories(db_path)) as repositories:
        scope = assemble_session_analysis(repositories, 1, page_only=True, student_scope_id=1)
        [student] = scope.students
        assert student.result_id == -1 and student.student_score == 7
        assert [(row.question_id, row.teacher_confirmed) for row in student.records] == [('Q1', True), ('Q2', True)]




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

    # Production generation picks only students with current usable grades.
    # Saved bodies continue to read even if their current grades have disappeared.
    from backend.report_pipeline import build_report_pipeline_status, generate_pending_personal_reports
    from backend.reporting import analysis_report_exporter as report_exporter
    from tests.test_api_review_routes import analysis_report_PERSONAL_NARRATIVE
    from types import SimpleNamespace

    reports = tmp_path / "reports"
    store = PersonalReportStore(reports)
    absent_id = next(row['student_id'] for row in db.sessions.get_session_attendance(session_id)
                     if row['attendance_status'] == 'absent')
    store.save(session_id, absent_id, narrative={"overall_comment": "TEST-old report without grades"})
    eligible = [row["student_id"] for row in db.results.get_session_results(session_id)]
    previous = store.save(session_id, eligible[1], narrative={"overall_comment": "TEST-previous body"})
    preflight = report_exporter.build_analysis_preflight(
        db, session_id, "personal_analysis_html", reports_dir=reports, include_causes=False,
    )
    assert preflight["call_count"] == 1
    assert preflight["cache_hits"] == 1
    assert preflight["estimated_total_tokens"] > 0
    bad_report = store._path(session_id, eligible[0])
    bad_report.write_text("TEST-invalid-json", encoding="utf-8")
    blocked = report_exporter.build_analysis_preflight(
        db, session_id, "personal_analysis_html", reports_dir=reports, include_causes=False,
    )
    assert (blocked["call_count"], blocked["cache_hits"], blocked["estimated_total_tokens"]) == (0, 1, 0)
    assert bad_report.read_text(encoding="utf-8") == "TEST-invalid-json"
    bad_report.unlink()

    def mock_render(data, student, *_args, **_kwargs):
        if student.student_id == eligible[0]:
            raise OSError("TEST-temporary-render-failure")
        return "<html>TEST-rendered</html>"
    monkeypatch.setattr(report_exporter, "_render_personal_html", mock_render)

    class StubModel:
        calls = 0

        def json_from_text(self, *_args, **_kwargs):
            self.calls += 1
            return (analysis_report_PERSONAL_NARRATIVE if self.calls == 1 else
                    {**analysis_report_PERSONAL_NARRATIVE, "question_analyses": []})

        json_from_images_once = json_from_text

    model = StubModel()
    try:
        plan = build_report_pipeline_status(
            db=db, session_id=session_id, reports_dir=reports, review_pending=0,
            active_job_id=None, regenerate_existing=True,
        )["personal_reports"]
        assert plan["pending"] == plan["total"] == plan["call_count"] == 2
        summary = generate_pending_personal_reports(
            SimpleNamespace(job_id=2, report=lambda *_args: None, raise_if_cancelled=lambda: None),
            db=db, session_id=session_id, reports_dir=reports, data_root=tmp_path, client=model,
            exporter_factory=None, regenerate_existing=True,
        )
        assert model.calls == plan["call_count"]
        assert summary == {"generated": 1, "failed": 1, "skipped": 0, "render_failed": 1}
        generated = store.load(session_id, eligible[0])
        assert generated["narrative"] == analysis_report_PERSONAL_NARRATIVE
        assert generated["score_revision"] == db.reports.score_revisions(session_id)[eligible[0]]
        assert store.load(session_id, eligible[1]) == previous
        assert store.load(session_id, absent_id)["narrative"]["overall_comment"] == "TEST-old report without grades"
    finally:
        manager.shutdown()
        db.close()


def report_results__tree_contents(root: Path) -> dict:
    return {str(path.relative_to(root)): (path.read_bytes(), path.stat().st_mtime_ns)
            if path.is_file() else None for path in root.rglob('*')}


@pytest.mark.parametrize('failure', ['no_result', 'replace_failed'])
def test_unsuccessful_save_keeps_previous_success_and_leaves_no_temporary_file(
    tmp_path, monkeypatch, failure, api_report_jobs_personal_api, question_bank_database,
):
    import backend.report_results as results
    from backend.review_lessons.store import LessonStore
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

    if failure == 'replace_failed':
        from backend.review_lessons.store import write_json_atomic

        def newer_source(version):
            return {"session_id": 1, "class_name": "", "source_version": version}, empty_deck, {}

        monkeypatch.setattr(results.os, 'replace', original)
        first_preview = lesson.propose_refresh(1, lambda: newer_source('TEST-v2'))
        first_update = lesson.apply_refresh(1, first_preview['source_id'])
        second_preview = lesson.propose_refresh(first_update['revision'], lambda: newer_source('TEST-v3'))
        previous_backup = lesson.root / f"before-refresh-{first_update['backup_slots']['before-refresh']}.json"
        previous_copy = previous_backup.read_bytes()

        with monkeypatch.context() as failed_write:
            failed_write.setattr(results.os, 'replace', fail_selected)
            with pytest.raises(OSError, match='TEST-atomic-replace-failed'):
                lesson.apply_refresh(first_update['revision'], second_preview['source_id'])
        assert lesson.load() == first_update
        assert previous_backup.read_bytes() == previous_copy

        second_update = lesson.apply_refresh(first_update['revision'], second_preview['source_id'])
        restored = lesson.restore_before_refresh(second_update['revision'])
        assert restored['source_id'] == first_update['source_id']
        assert restored['plan'] == first_update['plan']

        renewed = lesson.propose_refresh(restored['revision'], lambda: newer_source('TEST-v4'))
        third_update = lesson.apply_refresh(restored['revision'], renewed['source_id'])
        additional_edit = lesson.save(third_update['revision'], changed_plan)
        previous_backup = lesson.root / f"before-restore-{restored['backup_slots']['before-restore']}.json"
        previous_copy = previous_backup.read_bytes()
        with monkeypatch.context() as failed_write:
            failed_write.setattr(results.os, 'replace', fail_selected)
            with pytest.raises(OSError, match='TEST-atomic-replace-failed'):
                lesson.restore_before_refresh(additional_edit['revision'])
        assert lesson.load() == additional_edit
        assert previous_backup.read_bytes() == previous_copy
        retry = lesson.restore_before_refresh(additional_edit['revision'])
        assert retry['source_id'] == restored['source_id']
        assert retry['plan'] == restored['plan']
        assert not list(lesson.root.glob('.*.tmp'))

        legacy_lesson = LessonStore(tmp_path, 2)
        first_legacy = legacy_lesson.create(lambda: (
            {"session_id": 2, "class_name": "", "source_version": "TEST-legacy"}, empty_deck, {}))
        write_json_atomic(legacy_lesson.root / 'before-refresh.json', first_legacy)
        saved_legacy = legacy_lesson.save(first_legacy['revision'], changed_plan)
        assert legacy_lesson.restore_before_refresh(saved_legacy['revision'])['plan'] == first_legacy['plan']

    from dataclasses import replace
    from types import SimpleNamespace
    from backend.cause_themes import CAUSE_THEME_PROMPT
    from backend.class_analysis import ClassAnalysisStateStore, assemble_cause_data, build_cause_inputs
    from backend.class_analysis import run_cause_analysis, save_cause_result
    from backend.reporting.analysis_report_exporter import build_analysis_preflight, plan_cause_calls

    client, db, sid, papers, reports, _manager = api_report_jobs_personal_api
    session = db.sessions.get_grading_session(sid)
    rubric_path = Path(session["rubric_path"])
    rubric = json.loads(rubric_path.read_text(encoding="utf-8"))
    rubric["questions"][0]["question_type"] = "fill_blank"
    rubric_path.write_text(json.dumps(rubric), encoding="utf-8")
    with closing(sqlite3.connect(db.db_path)) as conn, conn:
        conn.execute(
            "UPDATE session_results SET raw_json=json_set(raw_json, '$.grading_details', json(?)) WHERE student_id=?",
            (json.dumps([{"question_id": "Q1", "observed_answer": "5"}]), papers[1]["student_id"]),
        )
    causes = ClassAnalysisStateStore(reports)
    data = assemble_cause_data(db, sid)
    q1 = next(source for source in build_cause_inputs(data) if source["question_id"] == "Q1")
    assert q1["evidence"][0]["student_answer"] == "5"
    standalone = plan_cause_calls(db, sid, reports_dir=reports, retry_failed=False)
    preflight = client.get(
        f"/api/sessions/{sid}/reports/analysis-preflight",
        params={"report_type": "personal_analysis_html"},
    )
    assert preflight.status_code == 200
    assert standalone["estimated_tokens"] > 0
    estimate = preflight.json()
    scoped_estimate = build_analysis_preflight(
        db, sid, "personal_analysis_html", reports_dir=reports,
        prepared_data=replace(data, students=[]),
    )
    assert scoped_estimate["call_count"] == 0
    for field in ("call_count", "total_questions", "estimated_tokens"):
        assert estimate[f"cause_{field}"] == standalone[field]
        assert scoped_estimate[f"cause_{field}"] == standalone[field]
    previous_reason, new_reason = "TEST-原有错法", "TEST-新错法"
    def payload(reason):
        return {"groups": [{
            "kind": "error", "category": "计算与化简", "reason": reason,
            "manifestation": reason, "evidence_ids": [q1["evidence"][0]["id"]],
        }]}
    save_cause_result(causes, sid, q1, payload(previous_reason), data=data)
    state_path = causes._path(sid)
    observed_new_body = []
    replace_file = results.os.replace
    def fail_answer_library(temp, target):
        if Path(target) == state_path:
            proposed = json.loads(Path(temp).read_text(encoding="utf-8"))
            if "5" in proposed["answer_patterns"].get("Q1", {}):
                saved = json.loads(state_path.read_text(encoding="utf-8"))
                observed_new_body.append(saved["cause_analysis"]["questions"]["Q1"]["result"]["groups"][0]["reason"])
                raise OSError("TEST-answer-library-unavailable")
        return replace_file(temp, target)
    monkeypatch.setattr(results.os, "replace", fail_answer_library)

    class CauseModel:
        def json_from_text(self, prompt, **_options):
            if prompt.startswith(CAUSE_THEME_PROMPT):
                return {"assignments": []}
            request = json.loads(prompt.rsplit("\n", 1)[-1])
            if request["question_id"] == "Q1" and failure == "replace_failed":
                return payload(new_reason)
            raise TimeoutError("TEST-model-unavailable")

    context = SimpleNamespace(payload={"session_id": sid}, report=lambda *_args: None,
                              raise_if_cancelled=lambda: None)
    regenerate_plan = plan_cause_calls(db, sid, reports_dir=reports, retry_failed=True, regenerate_existing=True)
    outcome = run_cause_analysis(context, db=db, data_root=tmp_path, store=causes,
                                 llm_client_factory=CauseModel, regenerate_existing=True)
    saved = json.loads(state_path.read_text(encoding="utf-8"))
    q1_entry = saved["cause_analysis"]["questions"]["Q1"]
    expected_reason = new_reason if failure == "replace_failed" else previous_reason
    assert q1_entry["result"]["groups"][0]["reason"] == expected_reason
    assert [row["pattern"] for row in saved["error_records"]["Q1"]["records"]] == [expected_reason]
    assert not saved["answer_patterns"]
    assert regenerate_plan["pending_question_ids"] == ["Q1", "Q2"]
    assert outcome["failed_question_ids"] == (["Q2"] if failure == "replace_failed" else ["Q1", "Q2"])
    assert outcome["saved_question_ids"] == (["Q1"] if failure == "replace_failed" else [])
    assert observed_new_body == ([new_reason] if failure == "replace_failed" else [])
    assert outcome["auxiliary_failed_question_ids"] == (["Q1"] if failure == "replace_failed" else [])
    diagnosis = client.get(f"/api/sessions/{sid}/class-analysis", params={"class_name": "", "view": "overview"})
    assert diagnosis.status_code == 200
    assert diagnosis.json()["cause_analysis"]["failed_update_question_ids"] == (
        ["Q1"] if failure == "no_result" else [])
    assert plan_cause_calls(db, sid, reports_dir=reports, retry_failed=True)["pending_question_ids"] == ["Q2"]
    assert plan_cause_calls(db, sid, reports_dir=reports, retry_failed=False)["pending_question_ids"] == []

    if failure == "replace_failed":
        from backend.class_analysis import CAUSE_NAME_MERGE_PROMPT

        sources = {source["question_id"]: source for source in build_cause_inputs(data)}
        reasons = {"Q1": "TEST-名称归并甲", "Q2": "TEST-名称归并乙"}
        target_name = "TEST-统一名称"

        def body(question_id, reason):
            return {"groups": [{"kind": "error", "category": "计算与化简", "reason": reason,
                                "manifestation": reason, "evidence_ids": [sources[question_id]["evidence"][0]["id"]]}]}

        # Keep both name sources fresh and use the earlier body only as a library target.
        save_cause_result(causes, sid, q1, body("Q1", target_name), data=data)
        failed_renames = []

        def fail_second_name_merge(temp, target):
            if Path(target) == state_path and not failed_renames:
                proposed = json.loads(Path(temp).read_text(encoding="utf-8"))
                q2 = proposed["cause_analysis"]["questions"]["Q2"].get("result")
                if q2 and q2["groups"][0]["reason"] == target_name:
                    failed_renames.append("Q2")
                    raise OSError("TEST-name-merge-unavailable")
            return replace_file(temp, target)

        real_theme_payloads = []

        class MergeModel:
            def json_from_text(self, prompt, **_options):
                request = json.loads(prompt.rsplit("\n", 1)[-1])
                if prompt.startswith(CAUSE_NAME_MERGE_PROMPT):
                    return {"merges": [{"from": reason, "to": target_name} for reason in reasons.values()]}
                if prompt.startswith(CAUSE_THEME_PROMPT):
                    real_theme_payloads.append({item["reason"] for item in request["patterns"]})
                    return {"assignments": []}
                return body(request["question_id"], reasons[request["question_id"]])

        with monkeypatch.context() as unavailable:
            unavailable.setattr(results.os, "replace", fail_second_name_merge)
            merge_result = run_cause_analysis(context, db=db, data_root=tmp_path, store=causes,
                                              llm_client_factory=MergeModel, regenerate_existing=True)
        assert failed_renames == ["Q2"]
        assert merge_result["status"] == "partial" and merge_result["name_merges"] == 1
        assert merge_result["saved_question_ids"] == ["Q1", "Q2"]
        assert merge_result["failed_question_ids"] == []
        assert merge_result["auxiliary_failed_question_ids"] == ["Q2"]
        assert real_theme_payloads == [{target_name, reasons["Q2"]}]
        saved = causes.load(sid)
        for qid, reason in [("Q1", target_name), ("Q2", reasons["Q2"])]:
            assert saved["cause_analysis"]["questions"][qid]["result"]["groups"][0]["reason"] == reason
            assert {row["pattern"] for row in saved["error_records"][qid]["records"]} == {reason}
        assert saved["cause_analysis"]["name_merges"]["cause_name_merges"] == [
            {"from": reasons["Q1"], "to": target_name, "question_ids": ["Q1"]}]

    else:
        from backend.report_pipeline import run_report_pipeline
        from backend.api.dependencies import get_scan_grading_workspace
        from backend.scan_grading.workspace import ScanGradingWorkspaceError
        from tests.test_api_review_routes import analysis_report_PERSONAL_NARRATIVE, analysis_report__patch_configured

        saved_bodies = {}
        for source in build_cause_inputs(data):
            qid = source["question_id"]
            old_payload = payload("TEST-旧错法-" + qid)
            old_payload["groups"][0]["evidence_ids"] = [source["evidence"][0]["id"]]
            save_cause_result(causes, sid, source, old_payload, data=data)
            saved_bodies[qid] = causes.load(sid)["cause_analysis"]["questions"][qid]["result"]
        legacy_cause = causes.load(sid)["cause_analysis"]
        # Q1 only knows old evidence contents; Q2 still carries saved member IDs.
        del legacy_cause["questions"]["Q1"]["input"]["evidence_students"]
        causes.save(sid, cause_analysis=legacy_cause, cause_themes={}, error_records={})
        analysis_report__patch_configured(monkeypatch, True)
        def no_scan_preflight(*_args, **_kwargs):
            raise ScanGradingWorkspaceError("TEST-no-scan-preflight")

        monkeypatch.setitem(client.app.dependency_overrides, get_scan_grading_workspace,
                            lambda: SimpleNamespace(get_preflight=no_scan_preflight))
        calls = []

        class BackfillModel:
            def json_from_text(self, prompt, **_options):
                if prompt.startswith(CAUSE_THEME_PROMPT):
                    calls.append("theme")
                    return {"assignments": []}
                return self.json_from_images_once(prompt, [])

            def json_from_images_once(self, prompt, _images, **_options):
                calls.append("personal")
                questions = json.loads(prompt.split("输入 JSON：\n", 1)[1])["questions"]
                return {**analysis_report_PERSONAL_NARRATIVE, "question_analyses": [
                    {"question_id": row["question_id"], "feedback": "TEST-本题反馈"}
                    for row in questions if row["lost"]]}

        def organize(job):
            return run_report_pipeline(job, db_path=db.db_path, reports_dir=reports,
                                       data_root=tmp_path, llm_client_factory=BackfillModel)

        _manager.register("class_analysis_generate", organize)
        route = f"/api/sessions/{sid}/report-pipeline"
        before_plan = state_path.read_bytes()
        plan_response = client.get(route)
        assert plan_response.status_code == 200
        plan = plan_response.json()
        assert plan["causes"]["pending_question_ids"] == [] and plan["causes"]["call_count"] == 0
        assert plan["themes"]["call_count"] == 1 and plan["themes"]["pending_patterns"] == 2
        assert plan["personal_reports"]["call_count"] == 2 and not plan["complete"]
        assert state_path.read_bytes() == before_plan and calls == []
        submitted = client.post(route, json={"regenerate_existing": False})
        assert submitted.status_code == 202
        job_id = submitted.json()["id"]
        _manager.wait(job_id, timeout=10)
        job = _manager.get(job_id)
        assert job.status == "succeeded"
        assert job.result["causes"]["saved_question_ids"] == []
        assert job.result["personal_reports"]["generated"] == 2
        assert calls == ["theme", "personal", "personal"]
        saved = causes.load(sid)
        assert {qid: entry["result"] for qid, entry in saved["cause_analysis"]["questions"].items()} == saved_bodies
        assert sorted(qid for qid, entry in saved["error_records"].items() if entry["records"]) == ["Q1", "Q2"]
        report_results__check_classroom(api_report_jobs_personal_api, tmp_path, monkeypatch, question_bank_database)


def report_results__check_classroom(api, root, monkeypatch, question_bank_database):
    from base64 import b64decode
    from copy import deepcopy
    from io import BytesIO
    from PIL import Image

    from backend.api.dependencies import get_data_root, get_question_bank_db_path
    from backend.media.service import ReviewMediaService
    from backend.review_lessons.jobs import run_export
    from backend.review_lessons.plan import default_plan
    from backend.review_lessons.source import source_version
    from backend.review_lessons.store import LessonStore, write_json_atomic
    from backend.review_lessons.variants import attach_variants

    client, db, sid, _, reports, manager = api
    bank_path = root / "databases" / "lesson-bank.db"
    route = f"/api/sessions/{sid}/review-lesson"
    with monkeypatch.context() as scoped:
        scoped.setitem(client.app.dependency_overrides, get_data_root, lambda: root)
        scoped.setitem(client.app.dependency_overrides, get_question_bank_db_path, lambda: bank_path)
        created = client.post(route)
        assert created.status_code == 200, created.text
        store = LessonStore(reports, sid)
        draft = store.load()
        deck = store.source_deck(draft["source_id"])
        first, second = deck["card_order"]
        roster = deck["classroom"]["roster"]
        assert roster and deck["classroom"]["stats"]["avg"] is not None
        student_id = int(next(iter(roster)))
        student = roster[str(student_id)]
        name, code = student["name"], student["code"]
        deck["classroom"]["praise"] = [{"label": "另解亮点", "item_id": first, "student_ids": [student_id]}]
        topic = dict(key="cause-test", kind="cause", title="忽略条件", student_ids=[student_id])
        item = deck["cards"][first]["items"][0]
        for cid in (first, second):
            card = deck["cards"][cid]
            card["tier"] = "精讲" if cid == first else "略讲"
            card["arranged"] = True
            card["items"][0]["topics"] = [topic]
            card["items"][0]["parts"][0]["included"] = True
        answer = f"姓名：{name}；学号：{code}；合成错答"
        item["wrong_answers"] = {"frequent": [{"answer_html": answer, "count": 1, "student_ids": [student_id]}], "other": []}
        marks = [dict(step=1, brief=f"{name} 忽略条件", box=dict(page="front", x=.4, y=.4, w=.2, h=.2))]
        sample = dict(key="503:907", label=name, answer_html=answer, alternative=False, marks=marks)
        item["lesson_samples"] = {"wrong": [sample, dict(sample, key="503:908")],
                                  "comparison": [dict(sample, key="504:907", alternative=True)]}
        part = item["parts"][0]
        part["steps"] = [dict(id="S1", prompt_html="", hint_html="", task_html="", results_html=["规范步骤甲"],
                              errors=[], keys=[], counts={"met": 1, "independent": 1}, first_loss_students=[student_id])]
        item["distribution"] = {"total": 2, "groups": [
            dict(answer="B", answer_html="B", blank=False, count=1, matches_answer=True, note=None),
            dict(answer="C", answer_html="C", blank=False, count=1, matches_answer=False,
                 note={"category": "审题错误"})]}

        question_bank_database(bank_path)
        with closing(sqlite3.connect(bank_path)) as conn, conn:
            conn.execute("INSERT INTO papers (id,title,import_status) VALUES (1,'合成变式来源','imported')")
            conn.executemany("INSERT INTO questions (id,paper_id,question_number,question_text,answer_text) "
                             "VALUES (?,1,?,?,?)", [(101, "1", "合成原题", "原题答案"), (102, "2", "合成变式题", "变式答案")])
            conn.executemany("INSERT INTO question_tags(question_id,tag_type,tag_value,source) "
                             "VALUES (?,'knowledge_point','type-test','manual')", [(101,), (102,)])
        deck["cards"][first]["bank_id"] = item["bank_id"] = 101
        item["type_key"] = "type-test"
        attach_variants(deck["cards"], bank_path, root)
        assert [v["id"] for v in deck["cards"][first]["variant_candidates"]] == [102]
        legacy = default_plan(deck)
        legacy["orders"].pop("themes")
        legacy.pop("settings")
        for card in legacy["cards"].values():
            card.pop("variants")
            for ip in card["items"].values():
                ip.pop("samples")
        store.publish_source(draft["source_id"], deck, {})
        draft.update(plan=deepcopy(legacy), source_version=source_version(db, sid, reports, bank_path))
        write_json_atomic(store.path, draft)

        working = client.get(route).json()["deck"]
        assert working["settings"] == {"opening": True, "recap": True, "praise_names": False}
        assert working["cards"][second]["tier"] == "略讲"
        assert working["views"]["chapter"] and working["views"]["paper"]
        assert working["views"]["themes"][0]["cards"] == [first, second]
        assert "classroom" not in working and "student_ids" not in working["cards"][first]["items"][0]["topics"][0]
        plan = default_plan(store.working_deck(draft))
        plan["view"] = "themes"
        plan["orders"]["themes"]["theme-order"] = [second, first]
        plan["cards"][first]["items"][item["id"]]["samples"]["wrong"] = ["503:907"]
        saved = client.put(route, json={"revision": draft["revision"], "plan": plan})
        assert saved.status_code == 200, saved.text
        revision = saved.json()["draft"]["revision"]
        query = f"?revision={revision}"
        assert client.get(route + "/basket-variants" + query).json() == {"ids": [102]}

        canvas = BytesIO()
        with Image.new("RGB", (64, 64), "black") as img:
            img.save(canvas, format="JPEG")
        layout = [dict(page="front", x=0, y=0, w=1, h=1, left=0, top=0, width=1, height=1,
                       identity_masks=[dict(page="front", x=0, y=0, w=1, h=.18)])]
        crops = []
        scoped.setattr(ReviewMediaService, "detail_crop_layout", lambda *_args, **_kwargs: layout)

        def crop(_self, _sid, result_id, detail_id, **_kwargs):
            crops.append((result_id, detail_id))
            return canvas.getvalue()

        scoped.setattr(ReviewMediaService, "render_detail_crop", crop)
        projected = client.get(route + "/classroom" + query)
        assert projected.status_code == 200, projected.text
        public = projected.json()
        assert public["blocks"][0]["cards"] == [second, first]
        assert public["opening"]["themes"] == public["recap"]["themes"]
        assert name not in projected.text and "503:907" not in projected.text and answer not in projected.text
        assert crops == [(503, 907), (504, 907)]
        assert len(public["assets"]) == 1
        image = next(iter(public["assets"].values())).split(",", 1)[1]
        with Image.open(BytesIO(b64decode(image))) as masked:
            assert masked.getpixel((20, 4)) == (255, 255, 255)
            assert masked.getpixel((20, 50)) == (0, 0, 0)
        assert public["cards"][first]["items"][0]["solution"][0]["html"] == ["规范步骤甲"]
        assert public["cards"][first]["variants"][0]["answer_html"] == "<div class=\"pb\">变式答案</div>"
        assert "samples" not in public["cards"][second]["items"][0]
        handout = client.get(route + "/handout" + query + "&download=true")
        assert handout.status_code == 200 and name in handout.text
        assert handout.text.index("第 2 题 ·") < handout.text.index("第 1 题 · 精讲")
        assert "attachment" in handout.headers["Content-Disposition"]

        manager.register("review_lesson_export", lambda context: run_export(
            context, db_path=db.db_path, reports_dir=reports, data_root=root, bank_path=bank_path))
        job_id = client.post(route + "/exports", json={"revision": revision}).json()["id"]
        manager.wait(job_id, timeout=20)
        job = manager.get(job_id)
        assert job.status == "succeeded" and job.result["model_calls"] == 0
        document = client.get(f"{route}/exports/{job_id}/html").text
        payload = document.split('id="lesson-data">', 1)[1].split("</script>", 1)[0]
        assert json.loads(payload) == public
        assert "font/woff2;base64" in document and "https://cdn" not in document
        assert name not in document

        scoped.setattr(ReviewMediaService, "detail_crop_layout", lambda *_args, **_kwargs: None)
        plan["settings"] = {"opening": True, "recap": False, "praise_names": True}
        saved = client.put(route, json={"revision": revision, "plan": plan}).json()["draft"]
        degraded = client.get(route + "/classroom", params={"revision": saved["revision"]}).json()
        assert degraded["opening"]["praise"][0]["names"] == [name] and degraded["recap"] is None
        example = degraded["cards"][first]["items"][0]["samples"]["wrong"][0]
        assert not example["image"] and "合成错答" in example["answer_html"] and name not in example["answer_html"]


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
    batch = dict(store.iter_entries(7, (11, 22, 99)))
    assert batch[11] == saved
    assert batch[22]['narrative'] == narratives[22]
    assert 99 not in batch
    assert store.list(7)[11]['narrative'] == narratives[11]
    assert report_results__tree_contents(reports) == before
