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
    def payload(reason, category="计算与化简"):
        return {"groups": [{
            "kind": "error", "category": category, "reason": reason,
            "manifestation": reason, "evidence_ids": [q1["evidence"][0]["id"]],
        }]}
    overview_url = f"/api/sessions/{sid}/class-analysis/cause-overview"
    if failure == "replace_failed":
        from backend.cause_quality import generic_cause
        from backend.class_analysis import _resolve_cause_name_merges, _merge_known_patterns

        assert generic_cause(" 计算 错误。") and generic_cause("步骤不完整")
        assert not generic_cause("去括号时符号错误")
        names = {"计算错误": {"category": "计算与化简"}, "移项未变号": {"category": "计算与化简"}}
        assert _resolve_cause_name_merges({"merges": [{"from": a, "to": b} for a, b in
            (("计算错误", "移项未变号"), ("移项未变号", "计算错误"))]}, names, {}) == {}
        assert [p["reason"] for p in _merge_known_patterns(
            [{"reason": r, **v} for r, v in names.items()])] == ["移项未变号"]
        # 粗粒度仍能原样保存、只读提示，不增加重试和模型调用。两个问题同组只计一次。
        save_cause_result(causes, sid, q1, payload("计算错误"), data=data)
        snapshot = causes._path(sid).read_bytes()
        quality = client.get(overview_url).json()["quality"]
        assert quality["groups"] == quality["flagged_groups"] == 1
        assert quality["questions"] == [{"question_id": "Q1", "generic_groups": 1,
                                         "weak_detail_groups": 1, "possible_reserve_groups": 0}]
        assert client.get(overview_url, params={"class_name": "TEST-不存在"}).json()["quality"]["groups"] == 0
        assert "student" not in json.dumps(quality) and "计算错误" not in json.dumps(quality, ensure_ascii=False)
        assert plan_cause_calls(db, sid, reports_dir=reports, retry_failed=True)["pending_question_ids"] == ["Q2"]
        assert causes._path(sid).read_bytes() == snapshot
    previous_body = save_cause_result(causes, sid, q1, payload(previous_reason), data=data)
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
            if request["question_id"] == "Q1":
                if failure == "replace_failed":
                    return payload(new_reason)
                return payload(new_reason, category="TEST-无法确定大类")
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
    if failure == "no_result":
        assert q1_entry["result"] == previous_body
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
        from backend.llm.structured_output import LLMResponseFormatError, parse_strict_json, response_validator

        sources = {source["question_id"]: source for source in build_cause_inputs(data)}
        reasons = {"Q1": "TEST-名称归并甲", "Q2": "TEST-名称归并乙"}
        target_name = "TEST-统一名称"

        def body(question_id, reason, *, kind="process"):
            return {"groups": [{"kind": kind, "category": "书写与规范", "reason": reason,
                                "manifestation": reason, "source_question_id": None,
                                "evidence_ids": [sources[question_id]["evidence"][0]["id"]]}],
                    "positive_ids": [], "uncertain_ids": []}

        # Keep both name sources fresh and use the earlier body only as a library target.
        save_cause_result(causes, sid, q1, body("Q1", target_name), data=data)
        legacy_receipt = body("Q2", reasons["Q2"], kind="error")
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
        retry_formats = []

        class MergeModel:
            def json_from_text(self, prompt, **options):
                request = json.loads(prompt.rsplit("\n", 1)[-1])
                if prompt.startswith(CAUSE_NAME_MERGE_PROMPT):
                    assert "去括号漏变号" in prompt
                    return {"merges": [{"from": reason, "to": target_name} for reason in reasons.values()]}
                if prompt.startswith(CAUSE_THEME_PROMPT):
                    real_theme_payloads.append({item["reason"] for item in request["patterns"]})
                    return {"assignments": []}
                if request["question_id"] == "Q2":
                    assert "换掉题号" in prompt and "移项未变号" in prompt
                    retry_formats.append(options["response_format"])
                    return legacy_receipt
                return body(request["question_id"], reasons[request["question_id"]])

        with monkeypatch.context() as unavailable:
            unavailable.setattr(results.os, "replace", fail_second_name_merge)
            merge_result = run_cause_analysis(context, db=db, data_root=tmp_path, store=causes,
                                              llm_client_factory=MergeModel, regenerate_existing=True)
        assert merge_result["failed_question_ids"] == []
        assert merge_result["saved_question_ids"] == ["Q1", "Q2"]
        assert merge_result["status"] == "partial" and merge_result["name_merges"] == 1
        assert failed_renames == ["Q2"]
        assert merge_result["auxiliary_failed_question_ids"] == ["Q2"]
        assert real_theme_payloads == [{target_name, reasons["Q2"]}]
        saved = causes.load(sid)
        for qid, reason in [("Q1", target_name), ("Q2", reasons["Q2"])]:
            entry = saved["cause_analysis"]["questions"][qid]
            group = entry["result"]["groups"][0]
            evidence_id = sources[qid]["evidence"][0]["id"]
            assert entry["failed"] is False and not entry.get("last_generation_failed")
            assert (group["kind"], group["category"], group["reason"], group["evidence_ids"]) == (
                "process", "书写与规范", reason, [evidence_id])
            assert group["manifestations"] == [
                {"description": reasons[qid], "source_question_id": None, "evidence_ids": [evidence_id]}]
            expected_students = {papers[1]["student_id"]} if qid == "Q1" else {paper["student_id"] for paper in papers}
            assert entry["input"]["evidence_students"][evidence_id] == sorted(expected_students)
            assert {(row["student_id"], row["evidence_id"], row["pattern"])
                    for row in saved["error_records"][qid]["records"]} == {
                (student_id, evidence_id, reason) for student_id in expected_students}
        validator = response_validator({"text": {"format": retry_formats[0]}})
        compliant_receipt = body("Q2", reasons["Q2"])
        assert parse_strict_json(json.dumps(compliant_receipt), validator) == compliant_receipt
        with pytest.raises(LLMResponseFormatError):
            parse_strict_json(json.dumps(legacy_receipt), validator)
        assert saved["cause_analysis"]["name_merges"]["cause_name_merges"] == [
            {"from": reasons["Q1"], "to": target_name, "question_ids": ["Q1"]}]

        from backend.cause_catalog import combine_classifications, load_catalog, match_predictions
        from backend.cause_curation import curate, reserve_inventory, review_inventory
        from backend.class_analysis import normalize_cause_result, plan_cause_question
        from backend.error_patterns import additions_from_v3_result, find_answer_patterns, synthesize_answer_result
        from integration.question_tag_projection_service import ProjectedQuestionTags, QuestionTagProjection

        monkeypatch.setattr(results.os, "replace", replace_file)
        bank = tmp_path / "catalog-test.db"
        question_bank_database(bank)
        standard = {"id": "SC_TEST", "category": "书写与规范", "name": "TEST-漏标单位",
                    "definition": "TEST-结果未标单位", "aliases": [target_name, reasons["Q2"]],
                    "targets": ["TEST-skill"], "exclusions": "TEST-单位换算有误"}
        refs = review_inventory(causes, [sid], bank)
        assert len(refs) == 2
        quality = client.get(overview_url).json()["quality"]
        assert quality["groups"] == 2 and quality["generic_groups"] == 0
        assert quality["weak_detail_groups"] == 1 and quality["questions"][0]["question_id"] == "Q2"
        decisions = {ref: standard["id"] for ref in refs}
        # 备选可以先收录单场的同义错因。两场复用原题不能达标，新增不同题后按原编号转正。
        reserve_store = ClassAnalysisStateStore(tmp_path / "TEST-reserve")
        reserve_db = tmp_path / "reserve-test.db"
        question_bank_database(reserve_db)
        reserve_store.save(sid, cause_analysis=saved["cause_analysis"], error_records=saved["error_records"])
        provisional = {**standard, "targets": []}
        draft = dict(standards=[], reserves=[provisional], decisions=decisions)
        assert curate(reserve_store, reserve_db, **draft)["new_reserves"] == 1
        assert not reserve_inventory(reserve_store, [sid], reserve_db)
        reserve_run = curate(reserve_store, reserve_db, apply=True, **draft)
        assert (reserve_run["links"], reserve_run["reserve_links"]) == (0, 2)
        assert curate(reserve_store, reserve_db, apply=True, **draft)["changed_questions"] == 0
        assert not review_inventory(reserve_store, [sid], reserve_db) and not load_catalog(reserve_db)
        with closing(sqlite3.connect(reserve_db)) as conn:
            assert not conn.execute("SELECT 1 FROM cause_group_reviews").fetchone()
        reserve_rows = reserve_store.load(sid)["error_records"]["Q1"]["records"]
        # 无范围备选按原场冻结的判定点召回。不能把本题待测分组作为自己的参考答案。
        from backend.cause_curation import reserve_candidates

        with monkeypatch.context() as scope:
            snapshots = {"questions": {"Q1": {"usable": True, "source_evidence_version_id": "TEST-v1",
                "links": {"TEST-p": [{"role": "direct", "resolution_status": "resolved",
                                      "stable_key": "TEST-skill"}]}}}}
            scope.setattr("question_bank.solution_evidence.evidence_snapshot.load_snapshot", lambda *_: snapshots)
            historical = reserve_store.load(sid)
            for row in historical["error_records"]["Q1"]["records"]:
                row.update(evidence_point_ids=["TEST-p"], evidence_version_id="TEST-v1")
            scope.setattr(reserve_store, "load", lambda _: historical)
            test_rubric = {"questions": [{"question_id": "Q1", "source_evidence_version_id": "TEST-v1",
                "parts": [{"part_id": "Q1", "steps": [
                    {"step_id": "S1", "step_score": 1, "evidence_point_ids": ["TEST-p"]}]}]}]}
            assert not reserve_candidates(reserve_store, sid, test_rubric)
            recalled = reserve_candidates(reserve_store, sid + 1, test_rubric)["Q1"]
            assert [term["id"] for term in recalled] == ["SC_TEST"] and recalled[0]["step_ids"] == ["S1"]
            assert "student_id" not in json.dumps(recalled) and "evidence_ids" not in json.dumps(recalled)
            test_rubric["questions"][0]["source_evidence_version_id"] = "TEST-v2"
            assert not reserve_candidates(reserve_store, sid + 1, test_rubric)
        assert reserve_rows == [{**row, "pattern": standard["name"], "pattern_status": "candidate",
                                 "reserve_cause_id": "SC_TEST"} for row in saved["error_records"]["Q1"]["records"]]
        with monkeypatch.context() as scoped:
            families = {sid: 1, sid + 1: 1}
            scoped.setattr("backend.cause_curation.session_bank_context",
                           lambda _path, s: {q: {"bank_ids": {families[s]}} for q in ("Q1", "Q2")})
            pool = reserve_inventory(reserve_store, [sid], reserve_db)["SC_TEST"]
            assert pool["source_groups"] == 2 and pool["session_count"] == 1 and not pool["ready_for_review"]
            reserve_store.save(sid + 1,
                cause_analysis={"questions": {"Q1": saved["cause_analysis"]["questions"]["Q1"]}},
                error_records={"Q1": saved["error_records"]["Q1"]})
            # 只写最终答案，不能因恰好同名就收集为备选证据。
            def refreshed():
                return reserve_inventory(reserve_store, [sid + 1, sid, sid + 1], reserve_db)["SC_TEST"]

            assert not refreshed()["pending_refs"]
            # 在另一场保留独立步骤证据。不同大类、未确认步骤和教师改名均不参与。
            test_data = replace(data, students=[replace(s, records=[
                replace(r, teacher_confirmed=False, error_summary="书写不规范", failed_steps=[{
                    "step_id": "S1", "achievement": "none", "student_evidence": "TEST-5",
                    "missing_or_error": "TEST-结果5后没有单位"}])
                for r in s.records if r.question_id == "Q1"]) for s in data.students],
                rubric={"questions": [{"question_id": "Q1", "parts": [{"part_id": "Q1", "steps": [
                    {"step_id": "S1", "step_score": 1}]}]}]})
            fresh_source = build_cause_inputs(test_data)[0]
            step_id = fresh_source["evidence"][0]["failed_steps"][0]["id"]
            receipt = body("Q1", target_name)
            receipt["groups"][0].update(evidence_ids=[step_id], manifestation="TEST-没在5后标米")

            def save_observation():
                save_cause_result(reserve_store, sid + 1, fresh_source, receipt, data=test_data)

            receipt["groups"][0]["category"] = "过程与依据"
            save_observation()
            assert not refreshed()["pending_refs"]
            receipt["groups"][0]["category"] = "书写与规范"
            save_observation()
            observed = reserve_store.load(sid + 1)
            entry = observed["cause_analysis"]["questions"]["Q1"]
            step = entry["input"]["evidence"][0]["failed_steps"][0]
            original_step = dict(step)
            entry["input"]["reserve_causes"] = [{**recalled[0], "step_ids": ["S2"]}]
            reserve_store.save(sid + 1, cause_analysis=observed["cause_analysis"])
            assert not refreshed()["pending_refs"]
            entry["input"].pop("reserve_causes")
            for changes in ({"achievement": "uncertain"}, {"missing_or_error": "过程原因未明"},
                            {"student_evidence": ""}, {"carried_error_from": "S0"}):
                step.update(changes)
                reserve_store.save(sid + 1, cause_analysis=observed["cause_analysis"])
                assert not refreshed()["pending_refs"]
                step.clear()
                step.update(original_step)
            for flag in ("failed", "needs_update", "last_generation_failed"):
                entry[flag] = True
                reserve_store.save(sid + 1, cause_analysis=observed["cause_analysis"])
                assert not refreshed()["pending_refs"]
                entry.pop(flag)
            entry["result"]["groups"][0]["teacher_edited"] = True
            reserve_store.save(sid + 1, cause_analysis=observed["cause_analysis"])
            assert not refreshed()["pending_refs"]
            save_observation()
            extra = review_inventory(reserve_store, [sid + 1], reserve_db)
            suggestion = refreshed()
            assert suggestion["pending_refs"] == list(extra) and suggestion["pending_session_count"] == 1
            assert not suggestion["would_qualify_if_confirmed"] and suggestion["source_groups"] == 2
            # 异名建议只形成待核对线索。部分命中不得用整组计数，失效编号也不得复用。
            from backend.cause_curation import ReserveMatches
            fresh = reserve_store.load(sid + 1)["cause_analysis"]["questions"]["Q1"]
            alternative = {**fresh["result"]["groups"][0], "reason": "长度结果未标明单位"}
            match = ReserveMatches()
            match.register(reserve_store.load(sid)["cause_analysis"]["questions"]["Q1"]["result"]["groups"][0])
            proposed = dict(detail_kind="reserve", detail=standard["name"], suggested_term_id="SC_TEST")
            for i, change in enumerate([{}, {"variants": {"test": {}}}, {"suggested_term_id": "SC_OTHER"}]):
                match.consider((sid + 1, "Q1", i), fresh, alternative, {**proposed, **change})
            assert [(ref[2], code) for ref, _, code in match.matches()] == [(0, "SC_TEST")]
            from backend.cause_themes import build_cause_overview

            with monkeypatch.context() as view:
                view.setattr("backend.session_analysis.assemble_session_analysis", lambda *_a, **_kw: test_data)
                view.setattr("backend.cause_themes.earlier_sessions",
                             lambda *_: [{"id": sid, "session_name": "TEST-早场"}])
                view.setattr("backend.class_analysis.session_error_records", lambda *_a, **_kw: {
                    reserve_rows[0]["student_id"]: {"Q1": reserve_rows}})
                before_read = reserve_store._path(sid + 1).read_bytes()
                quality = build_cause_overview(db, sid + 1, tmp_path / "TEST-reserve", None)["quality"]
                assert quality["generic_summaries"] == quality["graded_summaries"] == 1
                assert quality["groups"] == quality["previous"]["groups"] == 1
                assert quality["previous"]["session_id"] == sid and not quality["flagged_groups"]
                assert quality["questions"][0]["possible_reserve_groups"] == 1
                assert not quality["reserve_groups"] and not quality["standard_groups"]
                assert reserve_store._path(sid + 1).read_bytes() == before_read
                # 旧场次备选资料残缺时只隐藏线索，不丢当前场次或历史对照。
                legacy = reserve_store.load(sid)
                for question in legacy["cause_analysis"]["questions"].values():
                    question["result"]["groups"][0]["reserve_term"] = None
                original_load = ClassAnalysisStateStore.load
                view.setattr(ClassAnalysisStateStore, "load", lambda store, key:
                             legacy if key == sid else original_load(store, key))
                fallback = build_cause_overview(db, sid + 1, tmp_path / "TEST-reserve", None)
                assert fallback["categories"] and fallback["quality"]["questions"] == []
                assert fallback["quality"]["previous"] == quality["previous"]
            families[sid + 1] = 2
            assert refreshed()["would_qualify_if_confirmed"] and not refreshed()["ready_for_review"]
            assert not load_catalog(reserve_db)
            families[sid + 1] = 1
            curate(reserve_store, reserve_db, standards=[],
                   decisions=dict.fromkeys(suggestion["pending_refs"], "SC_TEST"), apply=True)
            both = reserve_inventory(reserve_store, [sid, sid + 1], reserve_db)["SC_TEST"]
            assert not both["pending_refs"]
            assert both["source_groups"] == 3 and both["question_count"] == 1 and not both["ready_for_review"]
            promotion = dict(standards=[standard], decisions=dict.fromkeys(both["refs"], "SC_TEST"))
            with pytest.raises(ValueError, match="两场"):
                curate(reserve_store, reserve_db, **promotion)
            families[sid + 1] = 2
            assert reserve_inventory(reserve_store, [sid, sid + 1], reserve_db)["SC_TEST"]["ready_for_review"]
            with pytest.raises(ValueError, match="所有有效证据"):
                curate(reserve_store, reserve_db, standards=[standard], decisions={both["refs"][0]: "SC_TEST"})
            assert curate(reserve_store, reserve_db, apply=True, **promotion)["saved_sessions"] == [sid, sid + 1]
            assert not reserve_inventory(reserve_store, [sid, sid + 1], reserve_db)
            assert set(load_catalog(reserve_db)) == {"SC_TEST"}
            assert curate(reserve_store, reserve_db, apply=True, **promotion)["changed_questions"] == 0
            published = reserve_store.load(sid)["error_records"]["Q1"]["records"]
            assert all(r["standard_cause_id"] == "SC_TEST" and "reserve_cause_id" not in r for r in published)
        with pytest.raises(ValueError, match="两场"):
            curate(causes, bank, standards=[standard], decisions=decisions)
        arguments = dict(standards=[standard], decisions=decisions, teacher_confirmed_ids=["SC_TEST"])
        preview = curate(causes, bank, **arguments)
        assert preview["changed_questions"] == 2 and not load_catalog(bank)
        assert causes.load(sid) == saved
        with monkeypatch.context() as scoped:
            def offline(*_args, **_kwargs):
                raise OSError("TEST-session-unavailable")
            scoped.setattr(causes, "save", offline)
            assert curate(causes, bank, apply=True, **arguments)["pending_sessions"] == [sid]
        assert causes.load(sid) == saved
        assert curate(causes, bank, apply=True, **arguments)["saved_sessions"] == [sid]
        assert curate(causes, bank, apply=True, **arguments)["changed_questions"] == 0
        linked = causes.load(sid)
        assert client.get(overview_url).json()["quality"]["standard_groups"] == 2
        for qid in sources:
            assert linked["cause_analysis"]["questions"][qid]["input"] == saved["cause_analysis"]["questions"][qid]["input"]
            rows = linked["error_records"][qid]["records"]
            old_rows = saved["error_records"][qid]["records"]
            assert rows == [{**row, "pattern": standard["name"], "standard_cause_id": "SC_TEST",
                             "pattern_status": "existing"} for row in old_rows]
        with pytest.raises(ValueError, match="歧义"):
            curate(causes, bank, standards=[{**standard, "id": "SC_OTHER", "name": "TEST-另一条"}],
                   decisions={}, teacher_confirmed_ids=["SC_OTHER"], apply=True)
        assert len(load_catalog(bank)) == 1
        renamed = {**standard, "name": "TEST-缺少结果单位"}
        assert curate(causes, bank, standards=[renamed], decisions={}, apply=True)["updated_standards"] == 1
        assert curate(causes, bank, standards=[renamed], decisions={})["updated_standards"] == 0
        assert standard["name"] in load_catalog(bank)["SC_TEST"]["aliases"]
        assert match_predictions([{"category": standard["category"], "pattern": target_name}],
                                 load_catalog(bank), ["TEST-skill"])[0]["standard_cause_id"] == "SC_TEST"

        # 新题号、同判定点。部分命中仅将剩下的步骤交给模型，模型越界引用不能覆盖已选项。
        projection = QuestionTagProjection((
            ProjectedQuestionTags("Q9", "Q9", 99, {}, step_targets={"S1": ("TEST-type",)},
                                  cause_step_targets={"S1": ("TEST-skill",)}),
            ProjectedQuestionTags("Q10", "Q10", 100, {}, step_targets={"S1": ("TEST-other",)}),
        ), bank)
        choices = projection.context_by_item()
        assert set(choices) == {"Q9"}
        unit = {"id": "E1.S1", "step_id": "S1", "achievement": "none", "student_evidence": "TEST-10",
                "missing_or_error": "TEST-漏写米", "standard_cause_id": "SC_TEST"}
        source = {"question_id": "Q9", **choices["Q9"], "evidence": [{"id": "E1", "failed_steps": [unit]}]}
        inputs = dict(qtype="solution", ctx={}, confirmed_by_bank={}, question_bank_path=bank, retry_failed=False)
        local = plan_cause_question(causes, sid, source, **inputs)
        assert not local["needs_call"]
        parsed = normalize_cause_result(local["payload"], source)
        assert parsed["groups"][0]["standard_cause_id"] == "SC_TEST" and not parsed["uncertain_ids"]
        source["evidence"][0]["failed_steps"].append({
            **unit, "id": "E1.S2", "step_id": "S2", "standard_cause_id": "SC_WRONG"})
        partial = plan_cause_question(causes, sid, source, **inputs)
        assert partial["needs_call"]
        assert [u["id"] for u in partial["pending_source"]["evidence"][0]["failed_steps"]] == ["E1.S2"]
        combined = combine_classifications(partial, {"groups": [], "uncertain_ids": ["E1", "E1.S1"]})
        parsed = normalize_cause_result(combined, source)
        assert parsed["uncertain_ids"] == ["E1.S2"] and parsed["groups"][0]["step_ids"] == ["S1"]
        group = local["payload"]["groups"][0]
        mismatched = normalize_cause_result({"groups": [{**group, "evidence_ids": ["E1.S1", "E1.S2"]}]}, source)
        assert mismatched["review_issues"] == [{"type": "wrong_standard_step", "evidence_ids": ["E1.S2"]}]
        assert not mismatched["uncertain_ids"]
        by_kind = {g["kind"]: g for g in mismatched["groups"]}
        assert by_kind["process"]["evidence_ids"] == ["E1.S1"] and by_kind["process"]["standard_cause_id"] == "SC_TEST"
        assert by_kind["review"]["evidence_ids"] == ["E1.S2"] and "standard_cause_id" not in by_kind["review"]
        assert group["manifestation"] in by_kind["review"]["manifestations"][0]["description"]
        from backend.class_analysis import cause_merge_request, merged_cause_payload, resolve_merge_request
        suggestion_source = {"question_id": "Q9", "reserve_causes": recalled, "evidence": source["evidence"]}
        candidate = normalize_cause_result({"groups": [{**group, "reason": target_name}]}, suggestion_source)
        assert candidate["groups"][0]["reason"] == standard["name"]
        assert not {"standard_cause_id", "reserve_cause_id"} & candidate["groups"][0].keys()
        first, second = "TEST-答案缺单位", "TEST-未标结果单位"
        before = normalize_cause_result({"groups": [
            {**group, "reason": first}, {**group, "reason": second, "evidence_ids": ["E1.S2"]},
        ]}, suggestion_source)
        request = cause_merge_request({"Q9": {"source": suggestion_source, "result": before}})
        assert "备选" in request["prompt"] and standard["exclusions"] in request["prompt"]
        assert "student_evidence" not in request["prompt"] and "evidence_ids" not in request["prompt"]
        proposed = {"merges": [{"from": name, "to": standard["name"]} for name in (first, second)]}
        accepted = resolve_merge_request(proposed, request)
        assert accepted == {first: standard["name"]}
        broad, formula = "完全平方展开漏掉交叉项", "完全平方展开(a-b)²漏掉-2ab项"
        formula_request = {**request, "fresh": {broad: {"category": "计算与化简"}},
                           "library": {formula: "计算与化简"}}
        assert resolve_merge_request({"merges": [{"from": broad, "to": formula}]}, formula_request) == {}
        merged = normalize_cause_result(merged_cause_payload(before, accepted), suggestion_source)
        assert [g["evidence_ids"] for g in merged["groups"]] == [["E1.S1"], ["E1.S2"]]
        assert all("reserve_cause_id" not in g for g in merged["groups"])
        # 一条作废与独立扣分冲突，只将重叠部分转待核对，保留另一份作答。
        confusing = {"evidence": [*source["evidence"], {"id": "E2"}]}
        bad = {"kind": "response_state", "category": "未作答", "reason": "原作答全部作废",
               "manifestation": "TEST-已作废", "evidence_ids": ["E1"]}
        result = normalize_cause_result({"groups": [bad, {**group, "evidence_ids": ["E1.S1", "E2"]}]}, confusing)
        assert result["review_issues"] == [{"type": "response_state_conflict", "evidence_ids": ["E1.S1"]}]
        assert {g["kind"]: g["evidence_ids"] for g in result["groups"]} == {
            "response_state": ["E1.S2"], "process": ["E2"], "review": ["E1.S1"]}
        discarded = normalize_cause_result({"groups": [bad, {**group, "evidence_ids": ["E1"]}]}, confusing)
        assert [(g["kind"], g["evidence_ids"]) for g in discarded["groups"]] == [("review", ["E1.S1", "E1.S2"])]
        split = normalize_cause_result({"groups": [group, {**group, "category": "过程与依据",
            "evidence_ids": ["E1.S2"]}]}, source)
        assert len(split["groups"]) == 2 and "standard_cause_id" not in split["groups"][1]
        from backend.cause_themes import _theme_for
        assert _theme_for({group["reason"]: {"category": "书写与规范", "theme": "TEST-书写"}},
                          group["reason"], "过程与依据")[1:] == ("过程与依据", "unmapped")
        conflict = normalize_cause_result({"groups": [group, {**group, "reason": "TEST-另一个错法",
            "evidence_ids": ["E1.S2"]}], "positive_ids": ["E1.S2"]}, source)
        assert len(conflict["groups"]) == 1 and conflict["uncertain_ids"] == ["E1.S2"]
        mixed = normalize_cause_result({"groups": [group, {**group, "category": "TEST-未知",
            "evidence_ids": ["E1.S2"]}]}, source)
        assert mixed["uncertain_ids"] == ["E1.S2"] and mixed["review_issues"][0]["type"] == "invalid_category"
        with pytest.raises(ValueError, match="no usable"):
            normalize_cause_result({"groups": [{**group, "evidence_ids": ["E99"]}]}, source)
        whole = normalize_cause_result({"groups": [{**group, "category": None, "reason": "待核对",
                                                   "kind": "review", "evidence_ids": ["E1"]}]}, source)
        assert not whole["uncertain_ids"]

        # 同一份作答两步失分。模型超时仍能看到已识别的步骤，手动重试只提交另一处。
        partial_store = ClassAnalysisStateStore(tmp_path / "TEST-partial")
        student = data.students[0]
        lost = replace(student.records[0], question_id="Q9", score=0, max_score=2,
                       teacher_confirmed=False, failed_steps=source["evidence"][0]["failed_steps"])
        two_steps = replace(data, questions=[replace(data.questions[0], question_id="Q9", question_type="solution")],
            students=[replace(student, records=[lost])],
            rubric={"questions": [{"question_id": "Q9", "parts": [{"part_id": "Q9", "steps": [
                {"step_id": "S1", "step_score": 1}, {"step_id": "S2", "step_score": 1}]}]}]})
        pending_requests = []

        def partial_model(prompt, **_kwargs):
            if prompt.startswith(CAUSE_THEME_PROMPT):
                return {"assignments": []}
            request = json.loads(prompt.rsplit("\n", 1)[-1])
            pending_requests.append([s["id"] for s in request["evidence"][0]["failed_steps"]])
            if len(pending_requests) == 1:
                raise TimeoutError("TEST-remaining")
            return {"groups": [{**group, "reason": "TEST-未写答句", "manifestation": "TEST-缺结论",
                                "evidence_ids": ["E1.S2"]}]}

        with monkeypatch.context() as scoped:
            scoped.setattr("backend.class_analysis.assemble_cause_data", lambda *_a, **_k: two_steps)
            scoped.setattr("backend.cause_catalog.session_candidates", lambda *_: {"Q9": choices["Q9"]["standard_causes"]})
            params = dict(db=db, store=partial_store, data_root=tmp_path,
                          llm_client_factory=lambda: SimpleNamespace(json_from_text=partial_model))
            first = run_cause_analysis(context, **params)
            assert first["partial_local_question_ids"] == ["Q9"] and first["status"] == "partial"
            partial_state = partial_store.load(sid)
            assert partial_state["error_records"]["Q9"]["records"][0]["standard_cause_id"] == "SC_TEST"
            assert partial_state["cause_analysis"]["questions"]["Q9"]["result"]["uncertain_ids"] == ["E1.S2"]
            run_cause_analysis(context, retry_failed=False, **params)
            assert len(pending_requests) == 1
            assert run_cause_analysis(context, retry_failed=True, **params)["saved_question_ids"] == ["Q9"]
            assert pending_requests == [["E1.S2"], ["E1.S2"]]
            finished = partial_store.load(sid)
            assert [(row["step_id"], row["manifestation"]) for row in finished["error_records"]["Q9"]["records"]] == [
                ("S1", "TEST-漏写米"), ("S2", "TEST-缺结论")]
            assert not finished["cause_analysis"]["questions"]["Q9"].get("local_only_partial")

        # 同题跨场换号、同名错法下的不同表现和等价正确答案。
        answer_map = {answer: {"category": "计算与化简", "pattern": "TEST-计算", "explanation": "TEST-" + answer}
                      for answer in ("2", "3", "0.5")}
        history = {sid + 1: {"answer_patterns": {"Q7": answer_map, "Q1": {"999": {}}}}}
        assert find_answer_patterns(SimpleNamespace(load=history.get), sid, "Q1", [(sid + 1, "Q7")]) == answer_map
        answers = {"evidence": [{"student_answer": n, "id": "E" + n} for n in ("2", "3")]}
        mapped = normalize_cause_result(synthesize_answer_result(answers, answer_map, "1/2"), answers)
        assert len(mapped["groups"][0]["manifestations"]) == 2
        restored = additions_from_v3_result(answers, mapped, "1/2")
        assert all(item["explanation"] == "TEST-" + item["answer"] for item in restored)
        answers["evidence"][0]["student_answer"] = "0.5"
        assert synthesize_answer_result(answers, answer_map, "1/2") is None
        assert [item["answer"] for item in additions_from_v3_result(answers, mapped, "1/2")] == ["3"]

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
        assert calls == ["personal", "personal", "theme"]
        assert job.result["causes"]["themes"]["pending"] == 2
        saved = causes.load(sid)
        assert {qid: entry["result"] for qid, entry in saved["cause_analysis"]["questions"].items()} == saved_bodies
        assert sorted(qid for qid, entry in saved["error_records"].items() if entry["records"]) == ["Q1", "Q2"]
        report_results__check_teaching_vocabulary()
        report_results__check_teaching_recovery(tmp_path, monkeypatch)
        report_results__check_classroom(api_report_jobs_personal_api, tmp_path, monkeypatch, question_bank_database)


def report_results__check_teaching_vocabulary():
    from dataclasses import replace
    from backend.teaching_causes import BATCH_SIZE, MAX_PROMPT, Observation, request, resolve

    calc, process, method = "计算与化简", "过程与依据", "方法与思路"
    roots = [
        (calc, "根式乘法把被开方数相加", "把两个根式相乘时将根号里的数相加。",
         "root_product", "根式乘法错误", "根式除法错误"),
        (calc, "根式除法把相除写成相乘", "把两个根式的商处理成了积。",
         "root_quotient", "根式除法错误", "分母有理化错误"),
        (calc, "异类根式直接相加", "化简后根号下仍不同，却把系数相加。",
         "unlike_roots", "异类根式误合并", "同类根式合并错误"),
        (calc, "完全平方交叉项符号处理错误", "含根式的完全平方展开时把交叉项变号。",
         "square", "完全平方展开错误", "回代求值错误"),
        (process, "分母有理化做到一半未完成", "已开始同乘，分母仍有根号。",
         "finish_rationalize", "分母有理化未完成", "分母有理化过程缺失"),
        (process, "省略了分母有理化过程", "已写出正确结果，未给同乘因子。",
         "show_rationalize", "分母有理化过程缺失", "分母有理化未完成"),
        (process, "根式化简停在中间式", "已提取因子但没有继续合并同类根式。",
         "finish_roots", "根式化简未完成", "根式化简过程缺失"),
    ]
    proof = [
        (process, "用勾股定理前未证明垂直", "先写了勾股关系，未交代为何是直角。",
         "right_angle", "直角条件缺少依据", "几何证明过程缺失"),
        (process, "几何证明中断，未推出结论", "已经推到一组角相等，卷面未再推进。",
         "finish_proof", "几何证明未完成", "几何证明过程缺失"),
        (process, "只写结论，几何证明过程缺失", "结论已给出，证明显著跳步。",
         "show_proof", "几何证明过程缺失", "几何证明未完成"),
    ]
    application = [
        (method, "数量约束把至多写成至少", "限制条件本应给出上界，列式方向写反。",
         "model_limit", "数量约束列式错误", "数量关系列式错误"),
        (process, "数量关系列式未完成", "只定义未知量，尚未得到所需的等量关系。",
         "finish_model", "数量关系列式未完成", "数量模型求解未完成"),
        (process, "列方程后求解中断", "已得到可解的费用等式，尚未算出所求数量。",
         "finish_model_solution", "数量模型求解未完成", "数量关系列式未完成"),
        (process, "方案选择缺少比较依据", "已经选定其中一种方案，未说明比较的量和条件。",
         "compare_basis", "方案选择缺少比较依据", "方案比较未完成"),
    ]
    mixed = []
    for qtype, cases, unrelated in [
        ("二次根式混合运算", roots, "数量约束列式错误"),
        ("直角三角形证明", proof, "分母有理化未完成"),
        ("应用题方案比较", application, "消元操作错误"),
    ]:
        items = [Observation(f"Q{i}", category, reason, "calculation", {}, primary_type=qtype,
                             examples=[example])
                 for i, (category, reason, example, *_) in enumerate(cases)]
        prompt, _, inputs, refs = request(items, [])
        included = {title for _, title, _ in json.loads(prompt.splitlines()[-1])["teaching"]}
        assert unrelated not in included
        assert {case[4] for case in cases} <= included

        def reply(titles):
            return {"assignments": [dict(id=code, theme=title, relation="theme_only", links=[])
                                    for code, title in zip(inputs, titles)]}

        resolved = resolve(reply(case[4] for case in cases), inputs, refs)
        assert {key: row["teaching_id"] for key, row in resolved.items()} == {
            item.key: case[3] for item, case in zip(items, cases)}
        assert not resolve(reply(case[5] for case in cases), inputs, refs)
        mixed.extend(items)

    # 长表现和历史参照仍有空间，混合题型的词表也受请求字数上限约束。
    batch = [replace(mixed[i % len(mixed)], qid=f"QB{i}", examples=["合成表现" * 30])
             for i in range(BATCH_SIZE)]
    library = [(replace(row, qid=f"QH{i}", reason=f"相近{row.reason}示例{i}"), {})
               for i, row in enumerate(batch)]
    prompt, _, _, refs = request(batch, library)
    payload = json.loads(prompt.splitlines()[-1])
    assert len(payload["patterns"]) == BATCH_SIZE and refs
    assert 2 < len(json.dumps(payload["teaching"], ensure_ascii=False, separators=(",", ":"))) <= 700
    assert 0 < len(payload["teaching"]) <= 12 and len(prompt) <= MAX_PROMPT


def report_results__check_teaching_recovery(root, monkeypatch):
    from types import SimpleNamespace
    from backend.cause_themes import (
        build_cause_overview, classify_cause_themes, set_cause_theme, teaching_mapping, theme_plan,
    )
    from backend.class_analysis import ClassAnalysisStateStore
    from backend.teaching_causes import (
        BATCH_SIZE, MAX_PROMPT, batches, observations, pending, request, resolve,
    )

    reports = root / "TEST-teaching"
    store = ClassAnalysisStateStore(reports)
    sessions = [{"id": sid, "curriculum_volume_id": "TEST", "created_at": str(sid)} for sid in (1, 2)]
    db = SimpleNamespace(sessions=SimpleNamespace(list_grading_sessions=lambda: sessions))
    cat = "计算与化简"
    names = ["消元前配系数选错倍数", "消元前方程倍乘漏项", "两式相减时符号处理错误"]

    def make(qids):
        records, questions = {}, {}
        for i in qids:
            name = names[i % len(names)]
            qid = f"Q{i}"
            group = dict(category=cat, kind="error", reason=name)
            questions[qid] = {"result": {"groups": [group]}, "input": {
                "evidence": [{"student_answer": "TEST-private"}], "rubric": {"question_type": "calculation"}}}
            records[qid] = {"records": [
                dict(student_id=sid, student_name="TEST-private", step_id="S1", pattern=name,
                     category=cat, kind="error", manifestation=f"TEST-表现{i}", score=0)
                for sid in ([11, 12] if i == 0 else [11])]}
        return {"cause_analysis": {"questions": questions}, "error_records": records}

    store.save(1, **make([0]), cause_themes={"patterns": {
        names[0]: {"category": cat, "source": "teacher", "theme": "消元操作错误"}}})
    original = make(range(BATCH_SIZE + 2))
    store.save(2, **original)
    before = store._path(1).read_bytes()
    sent = []

    class TeachingModel:
        def json_from_text(self, prompt, **opts):
            assert "TEST-private" not in prompt and "student_id" not in prompt and "score" not in prompt
            assert len(prompt) <= MAX_PROMPT and opts["response_format"]["strict"]
            data = json.loads(prompt.splitlines()[-1])
            assert any(ref["theme"] == "消元操作错误" for ref in data["references"])
            sent.append(len(data["patterns"]))
            if len(sent) == 2:
                raise TimeoutError("TEST-temporary")
            return {"assignments": [dict(id=r["id"], theme="消元操作错误", relation="distinct", links=[])
                                    for r in data["patterns"]]}

    def classify():
        return classify_cause_themes(store=store, repositories=db, session_id=2, client=TeachingModel())

    assert classify()["status"] == "partial"
    assert len(store.load(2)["cause_themes"]["groups"]) == BATCH_SIZE
    assert classify()["classified"] == 2 and classify()["status"] == "skipped"
    assert sent == [BATCH_SIZE, 2, 2] and store._path(1).read_bytes() == before
    state = store.load(2)
    assert state["cause_analysis"] == original["cause_analysis"] and state["error_records"] == original["error_records"]
    assert {row["teaching_id"] for row in state["cause_themes"]["groups"].values()} == {"eliminate"}
    assert not pending(state, observations(state))
    assert not theme_plan(state, pending_question_ids=[], manual=False, configured=True, data=None,
                          repositories=db, session_id=2, regenerate_existing=False)["call_count"]
    with monkeypatch.context() as view:
        pupils = [SimpleNamespace(student_id=i, class_name="TEST", student_name=f"TEST-{i}", records=[])
                  for i in (11, 12)]
        view.setattr("backend.session_analysis.assemble_session_analysis",
                     lambda *_a, **_k: SimpleNamespace(students=pupils))
        view.setattr("backend.session_analysis.split_session_analysis_by_class", lambda *_: {})
        view.setattr("backend.class_analysis._index_saved_error_records", lambda *_: {})
        view.setattr("backend.class_analysis.student_error_map", lambda _state, student, *_a, **_k: {
            q: [r for r in rows["records"] if r["student_id"] == student.student_id]
            for q, rows in original["error_records"].items()})
        view.setattr("backend.class_analysis.session_error_records",
                     lambda *_a, **_k: {11: {"Q0": original["error_records"]["Q0"]["records"][:1]}})
        topic, = build_cause_overview(db, 2, reports, None)["categories"][0]["themes"]
        assert (topic["student_count"], topic["within_count"], topic["earlier_count"]) == (2, 1, 1)
        assert len(topic["manifestations"]) == 3
        first = next(m for m in topic["manifestations"] if m["reason"] == names[0])
        assert first["questions"][0]["examples"] == [{"description": "TEST-表现0", "student_ids": [11, 12]}]
    state["error_records"]["Q0"]["records"][0]["manifestation"] = "TEST-更正"
    store.save(2, error_records=state["error_records"])
    todo = pending(state, observations(state))
    assert len(todo) == 1
    _, _, inputs, refs = request(todo, [])
    row = {"id": "P0", "theme": "消元操作错误", "relation": "distinct", "links": []}
    assert not resolve({"assignments": [row, row]}, inputs, refs)
    for title in ("", "计算错误", "回代求值错误", "消元过程书写不完整"):
        assert not resolve({"assignments": [{**row, "theme": title}]}, inputs, refs)
    # 题型分批，数学操作只用作检索提示。混合根式的乘法公式仍归入展开错误。
    sample = make([0, 1, 2])
    matched = list(observations(sample, primary_types={"Q0": "甲", "Q1": "乙", "Q2": "甲"}).values())
    assert sorted(sorted(v.qid for v in group) for group in batches(matched)) == [["Q0", "Q2"], ["Q1"]]
    for reason, title in [("有理化变形后两式不再等价", "分母有理化错误"),
                          ("完全平方交叉项误写成根式之和", "完全平方展开错误")]:
        case = make([0])
        case["cause_analysis"]["questions"]["Q0"]["result"]["groups"][0]["reason"] = reason
        case["error_records"]["Q0"]["records"][0]["pattern"] = reason
        item, = observations(case).values()
        assert resolve({"assignments": [{**row, "theme": title}]}, {"P0": item}, {})[item.key]["teaching_id"]
    item, ref = matched[:2]
    select = {"H0": (ref, {"theme": row["theme"]})}
    def suggest(target="H0"):
        link = {"target": target, "positions": ["1"], "new_detail": ""}
        suggestion = {**row, "relation": "equivalent", "links": [link]}
        return resolve({"assignments": [suggestion]}, {"P0": item}, select)[item.key]
    assert "detail" not in suggest()  # 配错倍数与倍乘漏项可以一起讲，不可互换。
    ref.reason = "消元前配系数的倍数选择错误"
    assert suggest()["detail"] == ref.reason
    item.reason = "消元求解结果错误"
    assert "detail" not in suggest()
    assert "detail" not in suggest("H9")
    item.reason, ref.reason = "抄写题设数值时出错", "将本问用量抄成前问用量"
    assert "detail" not in suggest()
    item.reason, ref.reason = "最终结果无法从算式推出", "合并同类项出错"
    assert "detail" not in suggest()
    item.reason = "第一式乘倍数后右端仍为原常数"
    item.primary_type = "解二元一次方程组"
    item.operation = "方程组"
    item.examples = ["方程左边乘倍数，右边未同时乘"]
    item.example_scopes = {item.examples[0]: {("S1", ())}}
    item.allowed_steps = {"SC_MULTIPLY": {"S1"}}
    ref.reason, ref.operation = "消元前方程倍乘漏项", "方程组"
    ref.group = {"standard_cause_id": "SC_MULTIPLY"}
    ref.term = {"id": "SC_MULTIPLY", "name": ref.reason}
    assert suggest()["suggested_term_id"] == "SC_MULTIPLY"
    item.examples = ["去分母时右边未同时乘"]
    item.example_scopes = {item.examples[0]: {("S1", ())}}
    assert "detail" not in suggest()
    report_results__check_detail_links(store, db, make, monkeypatch, reports)
    from backend.cause_themes import _commit_batch
    late = resolve({"assignments": [row]}, inputs, refs)
    set_cause_theme(store, 2, names[0], "教师指定教学主题")
    assert not _commit_batch(store, 2, todo, late)
    assert classify()["status"] == "skipped"
    assert teaching_mapping(store.load(2))[("Q0", cat, names[0])]["theme"] == "教师指定教学主题"


def report_results__check_detail_links(store, db, make, monkeypatch, reports):
    from backend.cause_equivalence import attach_terms, detail_for
    from backend.cause_themes import _commit_batch, build_cause_overview, teaching_mapping
    from backend.teaching_causes import observations, request, resolve
    from backend.llm.structured_output import parse_strict_json, response_validator
    from types import SimpleNamespace

    cat, title = "计算与化简", "完全平方展开错误"
    source = make([0])
    original = "完全平方展开漏交叉项或符号错"
    group = source["cause_analysis"]["questions"]["Q0"]["result"]["groups"][0]
    group["reason"] = original
    records = source["error_records"]["Q0"]["records"]
    examples = ["完全平方漏交叉项", "完全平方展开交叉项符号错误", "漏写交叉项",
                "完全平方展开中间项漏项", "完全平方展开系数写错"]
    records[:] = [{**records[0], "pattern": original, "student_id": sid, "manifestation": text,
                   "step_id": "S1" if i != 2 else "S2"}
                  for i, (sid, text) in enumerate(zip((11, 12, 13, 11, 14), examples))]
    entry = source["cause_analysis"]["questions"]["Q0"]
    entry["input"]["standard_causes"] = [{"id": "SC_MISS", "step_ids": ["S1"]}]
    entry["input"]["reserve_causes"] = [{"id": "SC_SIGN", "step_ids": ["S1"]}]
    current, = observations(source).values()
    terms, library = {}, []
    for i, (code, reason) in enumerate([("SC_MISS", "完全平方漏交叉项"), ("SC_SIGN", "完全平方交叉项符号错")]):
        saved = make([i])
        old = saved["cause_analysis"]["questions"][f"Q{i}"]["result"]["groups"][0]
        term = dict(id=code, name=reason, category=cat, definition="TEST-适用条件", exclusions="TEST-排除")
        old["reason"] = reason
        if not i:
            terms[code] = term
            old["standard_cause_id"] = code
        else:
            old.update(reserve_cause_id=code, reserve_term=term)
        for r in saved["error_records"][f"Q{i}"]["records"]:
            r.update(pattern=reason, manifestation=reason + "的具体表现")
        ref, = observations(saved).values()
        attach_terms([ref], terms)
        library.append((ref, {"theme": title}))
    prompt, fmt, inputs, selected = request([current], library)
    assert all(x in prompt for x in examples) and "TEST-适用条件" in prompt
    targets = {v.group.get("standard_cause_id") or v.group.get("reserve_cause_id"): k
               for k, (v, _) in selected.items()}
    def link(code, *ids, new=""):
        return {"target": targets.get(code, code), "positions": list(ids), "new_detail": new}
    def apply(links, relation="partial"):
        payload = {"assignments": [{"id": "P0", "theme": title, "relation": relation, "links": links}]}
        validator = response_validator({"text": {"format": fmt}})
        receipt = parse_strict_json(json.dumps(payload), validator)
        return resolve(receipt, inputs, selected)[current.key]
    miss = link("SC_MISS", "1", "4")
    sign = link("SC_SIGN", "2")
    result = apply([miss, sign, link("", "5", new="完全平方交叉项系数错误")])
    assert result["relation"] == "partial" and "detail" not in result
    assert [detail_for(result, x) for x in examples] == [
        "完全平方漏交叉项", "完全平方交叉项符号错", None, "完全平方漏交叉项", "完全平方交叉项系数错误"]
    assert {v["kind"] for v in result["variants"].values()} == {"standard", "reserve", "candidate"}
    for malformed in ([miss, link("SC_SIGN", "1")], [link("SC_MISS", "3")], [link("H99", "2")],
                      [link("SC_MISS", "2")], [link("SC_MISS", "99")]):
        assert "variants" not in apply(malformed)
    assert "detail" not in apply([miss], "equivalent")
    for flag in ("teacher_edited", "catalog_rejected", "standard_cause_id", "reserve_cause_id"):
        group[flag] = True
        assert "variants" not in apply([miss])
        group.pop(flag)
    current.disputed.add(examples[0])
    safe = apply([miss])
    assert not detail_for(safe, examples[0]) and detail_for(safe, examples[3]) == "完全平方漏交叉项"
    current.disputed.clear()
    assert "variants" not in apply([link("", "2", new="消元步骤未完成")])
    assert "variants" not in apply([link("", "3", new="完全平方漏交叉项")])
    assert "variants" not in apply([link("", "1", new="完全平方展开漏写交叉项")])
    # 已有五种不同表述也可整组复用，前提是每条都符合该词的适用步骤。
    from dataclasses import replace
    many = [f"完全平方漏交叉项的合成表现{i}" for i in range(5)]
    old = current
    current = inputs["P0"] = replace(old, examples=many, reason="完全平方展开遗漏交叉项",
        example_scopes={x: {("S1", ())} for x in many})
    full = link("SC_MISS", "1", "2", "3", "4", "5")
    assert apply([full], "equivalent")["suggested_term_id"] == "SC_MISS"
    assert "variants" not in apply([full])
    current.example_scopes[many[4]] = {("S2", ())}
    assert "detail" not in apply([full], "equivalent")
    # 已绑定组即便收到错误改名建议，仍可作同批目标。其余互指不落地。
    current.example_scopes[many[4]] = {("S1", ())}
    peer = selected[targets["SC_MISS"]][0]
    both = {"assignments": [
        dict(id="P0", theme=title, relation="equivalent", links=[{**full, "target": "P1"}]),
        dict(id="P1", theme=title, relation="equivalent", links=[link("P0", "1")])]}
    pair = {"P0": current, "P1": peer}
    merged = resolve(both, pair, {})
    assert merged[current.key]["suggested_term_id"] == "SC_MISS" and "detail" not in merged[peer.key]
    pair["P1"] = replace(peer, group={})
    assert all("detail" not in v for v in resolve(both, pair, {}).values())
    current = inputs["P0"] = old
    store.save(3, **source)
    _commit_batch(store, 3, [current], {current.key: result})
    after = store.load(3)
    assert after["error_records"] == source["error_records"] and after["cause_analysis"] == source["cause_analysis"]
    assert teaching_mapping(after)["Q0", cat, original]["variants"] == result["variants"]
    with monkeypatch.context() as view:
        pupils = [SimpleNamespace(student_id=i, class_name="TEST", student_name=f"TEST-{i}", records=[])
                  for i in (11, 12, 13, 14)]
        view.setattr("backend.session_analysis.assemble_session_analysis",
                     lambda *_a, **_k: SimpleNamespace(students=pupils))
        view.setattr("backend.session_analysis.split_session_analysis_by_class", lambda *_: {})
        view.setattr("backend.class_analysis._index_saved_error_records", lambda *_: {})
        view.setattr("backend.class_analysis.student_error_map", lambda _state, student, *_a, **_k: {
            "Q0": [r for r in records if r["student_id"] == student.student_id]})
        topic, = build_cause_overview(db, 3, reports, None)["categories"][0]["themes"]
        assert topic["student_count"] == 4
        details = {d["reason"]: d["questions"][0] for d in topic["manifestations"]}
        assert len(details) == 4 and details[original]["student_ids"] == [13]
        assert details["完全平方漏交叉项"]["student_ids"] == [11]
        assert len(details["完全平方漏交叉项"]["examples"]) == 2


def report_results__check_classroom(api, root, monkeypatch, question_bank_database):
    from base64 import b64decode
    from copy import deepcopy
    from io import BytesIO
    from PIL import Image

    from backend.api.dependencies import get_data_root, get_question_bank_db_path
    from backend.media.service import ReviewMediaService
    from backend.review_lessons.content import _reference_for_part
    from backend.review_lessons.deck import _objective_distribution
    from backend.review_lessons.errors import _card
    from backend.review_lessons.jobs import run_export
    from backend.review_lessons.plan import default_plan
    from backend.review_lessons.source import source_version
    from backend.review_lessons.store import LessonStore, write_json_atomic
    from backend.review_lessons.variants import attach_variants

    client, db, sid, _, reports, manager = api
    bank_path = root / "databases" / "lesson-bank.db"
    route = f"/api/sessions/{sid}/review-lesson"
    objective = {"answer_html": "C", "distribution": None}
    option_records = {1: {"lost": True}, 2: {"lost": False}, 3: {"lost": False}}
    option_page = {
        "answer_distribution": {"correct": 2, "total": 3, "groups": [
            {"answer": "A", "student_ids": [1], "blank": False, "matches_answer": False}
        ]},
        "causes": [{"kind": "error", "reason": "未校验定义域", "category": "审题",
                    "evidence": [{"student_ids": [1]}],
                    "manifestations": [{"description": "直接代入使分母为零", "student_ids": [1]}]}],
    }
    option_bank = [{"trigger_kind": "option", "trigger_value": "A",
                    "pattern": "题库候选错法", "explanation": "题库候选表现"}]
    dist = _objective_distribution(objective, option_page, option_records, {}, option_bank, "C", choice=True)
    assert dist["correct"] == 2 and dist["answer_html"] == "C" and dist["groups"][0]["count"] == 1
    assert dist["groups"][0]["note"] == {
        "category": "审题", "pattern": "未校验定义域", "explanation": "直接代入使分母为零",
    }
    assert _objective_distribution(objective, {}, {2: {"lost": False}}, {}, [], "C", choice=True)["correct"] == 1
    fill_page = {"answer_distribution": {"total": 2, "correct": 1, "groups": [
        {"answer": "-2", "student_ids": [1], "blank": False, "matches_answer": False}
    ]}}
    fill_bank = [{"trigger_kind": "wrong_answer", "trigger_value": "－2", "pattern": "漏写绝对值"}]
    fill = _objective_distribution(objective, fill_page, option_records, {}, fill_bank, "2", choice=False)
    assert fill["groups"][0]["note"]["pattern"] == "漏写绝对值"
    parts = [{"label": "（1）"}, {"label": "（2）"}]
    combined = {"parts": parts, "answer_html": "（1）<b>甲</b><br>（2）乙"}
    assert _reference_for_part(combined, parts[0]) == ("<b>甲</b>", "")
    assert _reference_for_part(combined, parts[1]) == ("乙", "")
    combined["answer_html"] = "整问参考"
    assert _reference_for_part(combined, parts[0]) == ("", "整问参考")
    with monkeypatch.context() as scoped:
        scoped.setitem(client.app.dependency_overrides, get_data_root, lambda: root)
        scoped.setitem(client.app.dependency_overrides, get_question_bank_db_path, lambda: bank_path)
        created = client.post(route)
        assert created.status_code == 200, created.text
        assert created.json()["deck"]["settings"] == {
            "opening": True, "theme_names": True, "recap": False, "praise_names": False,
        }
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
        item["distribution"] = {"total": 2, "correct": 1, "answer_html": "标准填空答案", "groups": [
            dict(answer="C", answer_html="C", blank=False, count=1, matches_answer=False,
                 note={"category": "审题错误", "pattern": "忽略符号条件", "explanation": "将负数直接开方"})]}
        proof = deck["cards"][second]["items"][0]
        proof["errors_unplaced"] = [_card("SYN-cause", source="整理错因", predicted=False,
                                          title=f"{name} 漏写边长依据", count=1, details=[f"{code} 直接列式"])]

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
        legacy["settings"] = {"opening": True, "recap": True, "praise_names": False}
        for card in legacy["cards"].values():
            card.pop("variants")
            for ip in card["items"].values():
                ip.pop("samples")
        store.publish_source(draft["source_id"], deck, {})
        draft.update(plan=deepcopy(legacy), source_version=source_version(db, sid, reports, bank_path))
        write_json_atomic(store.path, draft)

        working = client.get(route).json()["deck"]
        assert working["settings"] == {"opening": True, "theme_names": True, "recap": True, "praise_names": False}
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
        topic = public["theme_diagnosis"]["themes"][0]
        assert topic == dict(title="忽略条件", questions=["1", "2"], count=1,
                             names=[f"{name}（{student['class_name']}）" if student["class_name"] else name])
        assert "themes" not in public["opening"] and "themes" not in public["recap"]
        assert [row["question"] for row in public["recap"]["corrections"]] == ["2", "1"]
        assert name not in json.dumps(public["cards"], ensure_ascii=False)
        assert "503:907" not in projected.text and f"学号：{code}" not in projected.text and answer not in projected.text
        assert crops == [(503, 907), (504, 907)]
        assert len(public["assets"]) == 1
        image = next(iter(public["assets"].values())).split(",", 1)[1]
        with Image.open(BytesIO(b64decode(image))) as masked:
            assert masked.getpixel((20, 4)) == (255, 255, 255)
            assert masked.getpixel((20, 50)) == (0, 0, 0)
        taught = public["cards"][first]["items"][0]
        assert taught["solution"][0]["html"] == ["规范步骤甲"]
        assert taught["distribution"][0] == dict(answer_html="答对", count=1, correct=True, blank=False)
        assert taught["distribution"][1]["tag"] == "忽略符号条件"
        assert public["cards"][first]["variants"][0]["answer_html"] == "<div class=\"pb\">变式答案</div>"
        short = public["cards"][second]["items"][0]
        assert "samples" not in short and short["causes"][0]["count"] == 1
        assert "漏写边长依据" in short["causes"][0]["title"] and "直接列式" in short["causes"][0]["example"]
        handout = client.get(route + "/handout" + query + "&download=true")
        assert handout.status_code == 200 and name in handout.text
        assert handout.text.index("第 2 题 ·") < handout.text.index("第 1 题 · 精讲")
        assert "attachment" in handout.headers["Content-Disposition"]

        manager.register("review_lesson_export", lambda context: run_export(
            context, db_path=db.db_path, reports_dir=reports, data_root=root, bank_path=bank_path))
        job_id = client.post(route + "/exports", json={"revision": revision}).json()["id"]
        manager.wait(job_id, timeout=20)
        job = manager.get(job_id)
        assert job.status == "succeeded" and job.result["model_calls"] == 0 and job.payload["layout_version"] == 5
        document = client.get(f"{route}/exports/{job_id}/html").text
        payload = document.split('id="lesson-data">', 1)[1].split("</script>", 1)[0]
        assert json.loads(payload) == public
        assert "font/woff2;base64" in document and "https://cdn" not in document
        assert name in document and f"学号：{code}" not in document

        scoped.setattr(ReviewMediaService, "detail_crop_layout", lambda *_args, **_kwargs: None)
        plan["settings"] = {"opening": True, "theme_names": False, "recap": False, "praise_names": True}
        saved = client.put(route, json={"revision": revision, "plan": plan}).json()["draft"]
        preview_without_names = client.get(route + "/classroom", params={"revision": saved["revision"]})
        degraded = preview_without_names.json()
        assert degraded["opening"]["praise"][0]["names"] == [] and degraded["recap"] is None
        assert degraded["theme_diagnosis"]["themes"][0]["names"] == []
        assert name not in preview_without_names.text and f"学号：{code}" not in preview_without_names.text
        example = degraded["cards"][first]["items"][0]["samples"]["wrong"][0]
        assert not example["image"] and "合成错答" in example["answer_html"] and name not in example["answer_html"]
        masked_job = client.post(route + "/exports", json={"revision": saved["revision"]}).json()["id"]
        manager.wait(masked_job, timeout=20)
        masked_html = client.get(f"{route}/exports/{masked_job}/html").text
        assert masked_job != job_id and name not in masked_html and f"学号：{code}" not in masked_html
        assert json.loads(masked_html.split('id="lesson-data">', 1)[1].split("</script>", 1)[0]) == degraded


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
