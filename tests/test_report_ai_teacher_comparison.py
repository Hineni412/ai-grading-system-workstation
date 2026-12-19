from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path

import pandas
import pytest
from fastapi.testclient import TestClient

from backend.report_results import PersonalReportStore, resolve_result_state
from backend.reporting.report import ReportGenerator
from backend.repositories.db_manager import DBManager
from backend.repositories.grading_database import open_grading_repositories


@pytest.fixture
def api_report_jobs_personal_api(tmp_path):
    from backend.api.app import create_app
    from backend.api.dependencies import (
        get_grading_db,
        get_job_file_service,
        get_job_manager,
        get_ops_write_service,
        get_reports_dir,
    )
    from backend.files.service import JobFileService
    from backend.jobs.manager import JobManager
    from backend.jobs.store import JobStore
    from tests.test_api_review_routes import (
        analysis_report__add_personal_report_scans as _add_personal_report_scans,
    )
    from tests.test_api_review_routes import (
        analysis_report__seed_analysis_session as _seed_analysis_session,
    )
    db = open_grading_repositories(tmp_path / "databases" / "grading.db")
    db.initialize()
    sid = _seed_analysis_session(db, tmp_path)
    papers = _add_personal_report_scans(db, sid, tmp_path)
    reports = tmp_path / "reports"
    manager = JobManager(JobStore(tmp_path / "jobs.db"), max_workers=1)
    manager.register("report_export", lambda _c: {"generated": 1, "failed": 0, "skipped": 0})
    def bundle_handler(context):
        target = reports / "test-personal-download.html"
        return {"file_path": str(target), "filename": target.name, "generated": 1, "failed": 0, "skipped": 0}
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
    from tests.test_api_review_routes import (
        analysis_report_PERSONAL_NARRATIVE as PERSONAL_NARRATIVE,
    )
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
    import pickle

    from backend.reporting import analysis_report_exporter as exporter_module
    from backend.session_analysis import infer_data_root
    from integration.diagnosis_profile_service import DiagnosisProfileService
    from question_bank.database.schema import initialize_database
    from question_bank.stored_json import encode_stored_blob
    from tests.current_knowledge_support import install_current_knowledge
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

    # Before the answer evidence is even requested, expose only the owner and anonymous class totals.
    from backend.personal_reports import personal_report_html_parts
    stream = personal_report_html_parts(db, sid, present_id, reports, narrative_mode='none', streaming=True)
    first = next(stream)
    assert 'class="summaryCard"' in first and 'class="bars"' in first
    assert '<h1>李四</h1>' in first and '<b>50</b><small> / 100</small>' in first
    assert '<b>2</b><small> / 2</small>' in first and '张三' not in first
    assert 'class="v2-top-row"' not in first and 'data-q=' not in first
    trend, paper, portrait = stream
    assert 'id="parent-scores"' in trend and 'class="card native-score"' in trend
    assert f'/personal-reports/{present_id}/shots/' in paper and 'id="parent-data"' not in paper
    assert 'id="parent-data"' in portrait and '张三' not in trend + paper + portrait
    assert f'/personal-reports/{student_id}/shots/' not in paper + portrait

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
    assert offline_html.count('<h2>数学学习肖像</h2>') == 1 and '本学期错因光谱' not in offline_html
    assert 'data-view="semester"' not in offline_html and 'data-online="0"' in offline_html
    assert '.lp .lp-switch' in offline_html and '@media print' in offline_html
    response = client.get(f'/api/students/{present_id}/mechanisms', params={'session_ids': sid})
    assert response.status_code == 200 and len(response.json()['dimensions']) == 6
    findings_url = f'/api/sessions/{sid}/class-analysis/overview-findings'
    overview = client.get(findings_url)
    assert overview.status_code == 200 and set(overview.json()) == {"facts", "statuses", "history"}
    assert all(row["student_id"] != student_id for rows in overview.json().values() for row in rows)
    # 首页跟进不返回其他场次的作答，名单也不能混入缺考学生。
    home = client.get(f'/api/sessions/{sid}/workbench-findings', params={"follow_up": True})
    assert home.status_code == 200 and home.headers['cache-control'] == 'no-store'
    assert home.json() == {**overview.json(), "history": [], "follow_up": []}
    assert client.get(findings_url, params={"class_name": "TEST-无此班级"}).json() == {
        "facts": [], "statuses": [], "history": []}
    assert before == {path: path.read_bytes() for path in reports.rglob('*.json')}
    assert store.load(sid, student_id)['narrative'] == PERSONAL_NARRATIVE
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
    from backend.reporting.analysis_report_exporter import (
        _personal_image_inputs,
        _write_personal_zip,
    )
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

    # 同场数据跨学生复用。每次真实版本变化后立即读取新分、补标和题库特征。
    from backend import learning_portrait as lp
    from backend.cause_themes import student_profile
    from backend.class_analysis import ClassAnalysisStateStore
    from backend.mechanism_analysis import mechanism_index
    from backend.session_analysis import assemble_session_analysis
    rebuilds = []
    real_project = lp.project_exam
    def project(*args, **kwargs):
        rebuilds.append(1)
        return real_project(*args, **kwargs)
    monkeypatch.setattr(lp, "project_exam", project)
    trial = reports.parent / "portrait-cache"
    def read_profile(uid=present_id):
        return student_profile(db, trial, [sid], uid, data_root=data_root)
    first = read_profile()
    assert read_profile(student_id)["session_count"] == 0
    assert read_profile() == first and len(rebuilds) == 1
    assert first["objective_summary"]["score_rate"] == 50
    with closing(sqlite3.connect(db.db_path)) as conn, conn:
        conn.execute("UPDATE session_details SET score_awarded=15 WHERE question_id='Q1' AND result_id IN "
                     "(SELECT id FROM session_results WHERE session_id=? AND student_id=?)", (sid, present_id))
    assert read_profile()["objective_summary"]["score_rate"] == 25 and len(rebuilds) == 2
    fresh = assemble_session_analysis(db, sid, data_root=data_root, page_only=True, include_answer_evidence=True)
    row = mechanism_index(fresh)["Q2"][present_id][0]
    state = ClassAnalysisStateStore(trial)
    state.save(sid, mechanism_history={"Q2": {"records": [{**row, "mechanism": "缺少推理依据或前提"}]}})
    assert read_profile()["dimensions"][4]["error_count"] == 1 and len(rebuilds) == 3
    with closing(sqlite3.connect(qb_path)) as conn, conn:
        conn.execute("INSERT INTO papers (id,title,import_status) VALUES (1,'TEST-特征','imported')")
        conn.execute("INSERT INTO questions(id,paper_id,question_number,question_text) VALUES(101,1,'1','TEST-Q1')")
        conn.execute("INSERT INTO grading_question_links(grading_session_id,source_question_id,bank_question_id,"
                     "link_method,status,evidence_json) VALUES(?,'Q1',101,'teacher_manual','confirmed','{}')",(str(sid),))
        conn.execute("INSERT INTO question_part_difficulty_features(question_id,part_id,features_json,"
                     "formula_difficulty,formula_version,source_content_hash) VALUES(101,'p1',?,5,'TEST',?)",
                     (json.dumps({"computation": 1}), "a"*64))
    pure = read_profile()
    assert pure["related_losses"][0]["dimensions"] == ["运算与化简"] and len(rebuilds) == 4
    with closing(sqlite3.connect(qb_path)) as conn, conn:
        conn.execute("UPDATE question_part_difficulty_features SET features_json=? WHERE question_id=101",
                     (json.dumps({"hidden": 1, "knowledge": 1, "param_dynamic": 1}),))
    assert set(read_profile()["related_losses"][0]["dimensions"]) == {"概念辨析", "审题与识图", "方法与建模"}
    with closing(sqlite3.connect(qb_path)) as conn, conn:
        conn.execute("INSERT INTO question_tags(question_id,tag_type,tag_value,source) "
                     "VALUES(101,'ability','运算能力','manual')")
    assert "运算与化简" in read_profile()["related_losses"][0]["dimensions"] and len(rebuilds) == 6
    from integration.question_tag_projection_service import QuestionTagProjectionService
    rubric = {"questions": [{"question_id": "Q1", "parts": [{"part_id": "p1"}, {"part_id": "p2"}]}]}
    projection = QuestionTagProjectionService(qb_path).project_session(
        grading_session_id=sid, rubric=rubric, include_assessment=False, include_learning_features=True,
    )
    assert projection.items[0].assessment["features"]["hidden"] == 1
    assert projection.items[1].assessment["features"] == {}
    assert store.load(sid, student_id)['narrative'] == PERSONAL_NARRATIVE

    # A correction between the first byte and the answer lookup must not mix two score versions.
    changing = personal_report_html_parts(db, sid, present_id, reports, streaming=True)
    assert '<b>50</b><small> / 100</small>' in next(changing)
    with closing(sqlite3.connect(db.db_path)) as conn, conn:
        conn.execute("UPDATE session_results SET student_score=35 WHERE session_id=? AND student_id=?",
                     (sid, present_id))
    remainder = ''.join(changing)
    assert '重新打开' in remainder and '/shots/' not in remainder
    updated = client.get(f'/api/sessions/{sid}/personal-reports/{present_id}/html')
    assert '<b>35</b><small> / 100</small>' in updated.text and 'id="parent-data"' in updated.text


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
    from backend.analytics.service import score_type_maps_from_rubric
    from backend.grading_workflow import rubric_scoring_item_scores
    from backend.review.service import _load_scoring_item_map
    from backend.scan_grading.ai_batch_grading_service import (
        _detail_full_score,
        build_major_question_specs,
    )
    from backend.scan_grading.grading_completeness import GradingCompletenessChecker
    from backend.scan_grading.solution_answer_guard import rubric_question_meta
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

    from openpyxl import Workbook

    from backend.session_analysis import _score_distribution

    sheet = Workbook().active
    students = pandas.DataFrame([
        {"class_name": "A", "student_id": i, "student_code": str(i), "student_name": str(i),
             "student_score": score, "total_score": 110}
        for i, score in enumerate([66, 94, 94, 65], 1)
    ])
    ReportGenerator(db_path, tmp_path / "reports")._write_class_score_sheet(sheet, "合成考试", students)
    assert [row[0] for row in sheet.values if isinstance(row[0], int)] == [1, 1, 3, 4]
    distribution = _score_distribution([66, 94, 94, 65], 110)
    assert distribution["pass_rate"] == .75
    assert [band["count"] for band in distribution["bands"]] == [2, 0, 1, 1, 0]

    with closing(open_grading_repositories(db_path)) as repositories:
        rubric = {"questions": [
            {"question_id": "Q1", "max_score": 5, "parts": [{"part_id": "Q1"}]},
            {"question_id": "Q2", "parts": [{"part_id": "Q2", "part_score": 3}]},
            {"question_id": "Q3", "parts": [
                {"part_id": "Q3(1)", "part_score": 2}, {"part_id": "Q3(2)", "part_score": 4}]},
        ]}
        leaves = {"Q1": 5, "Q2": 3, "Q3(1)": 2, "Q3(2)": 4}
        specs = build_major_question_specs(rubric, {})
        assert [spec.max_score for spec in specs] == [5, 3, 6]
        assert {qid: _detail_full_score(spec, qid) for spec in specs for qid in spec.detail_question_ids} == leaves
        assert {qid: rubric_question_meta(rubric, qid)[1] for qid in leaves} == leaves
        assert rubric_scoring_item_scores(rubric) == leaves
        assert sorted(GradingCompletenessChecker(rubric)._question_lookup[1].values()) == [2, 3, 4, 5]
        assert _load_scoring_item_map(rubric)[0] == leaves
        assert score_type_maps_from_rubric(rubric)[0] == {**leaves, "Q3": 6}
        assert repositories.results._load_rubric_maps_for_session(1, rubric=rubric)["score"] == {**leaves, "Q3": 6}
        scope = assemble_session_analysis(repositories, 1, page_only=True, student_scope_id=1)
        [student] = scope.students
        assert student.result_id == -1 and student.student_score == 7
        assert [(row.question_id, row.teacher_confirmed) for row in student.records] == [('Q1', True), ('Q2', True)]
        from backend.cause_themes import student_profile
        profile = student_profile(repositories, tmp_path / "reports", [1], 1)
        assert profile["honest_states"]["unknown_count"] == 2
        with closing(sqlite3.connect(db_path)) as conn, conn:
            conn.execute("UPDATE teacher_score_locks SET score_awarded=5 WHERE student_id=1 AND question_id='Q1'")
        changed = student_profile(repositories, tmp_path / "reports", [1], 1)
        assert changed["honest_states"]["unknown_count"] == 1




def test_personal_report_export_reuses_pipeline_content_without_model_calls(
    tmp_path,
    monkeypatch,
) -> None:
    """报告导出复用「AI 整理」产物：cache_only 口径、不持有客户端、零模型调用。"""
    from backend.jobs.default_handlers import register_default_job_handlers
    from backend.jobs.manager import JobManager
    from backend.jobs.store import JobStore
    from backend.repositories.grading_database import open_grading_repositories
    from tests.test_api_review_routes import (
        analysis_report__seed_analysis_session as _seed_analysis_session,
    )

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
    from types import SimpleNamespace

    from backend.report_pipeline import (
        build_report_pipeline_status,
        generate_pending_personal_reports,
    )
    from backend.reporting import analysis_report_exporter as report_exporter
    from tests.test_api_review_routes import analysis_report_PERSONAL_NARRATIVE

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
            lesson.save(1, {"modules": [], "items": {}})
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

    from backend.class_analysis import (
        ClassAnalysisStateStore,
        apply_answer_distribution,
        apply_cause_results,
        assemble_cause_data,
        build_cause_inputs,
        run_cause_analysis,
    )
    from backend.reporting.analysis_report_exporter import (
        build_analysis_preflight,
        plan_cause_calls,
    )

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
    assert estimate["cause_call_count"] == scoped_estimate["cause_call_count"] == 0
    assert standalone["call_count"] == 1 and standalone["pending_question_ids"] == ["Q2"]
    from backend.cause_history import rerun_history, run_history_batch
    from backend.cause_themes import build_cause_overview, student_profile
    from backend.class_analysis import _index_saved_error_records, student_error_map
    from backend.error_causes import (
        BLANK,
        CAUSE_CATEGORIES,
        MECHANISMS,
        UNKNOWN,
        retain_mechanisms,
    )
    from backend.mechanism_analysis import mechanism_index, spectrum
    from backend.question_summary import summary_prompt, summary_result
    from backend.session_analysis import _independently_failed_steps

    assert len(MECHANISMS) == 17 and {v[0] for v in MECHANISMS.values()} == set(CAUSE_CATEGORIES)
    from backend.error_causes import PORTRAIT_DIMENSIONS
    mapped = [name for names in PORTRAIT_DIMENSIONS.values() for name in names]
    assert len(PORTRAIT_DIMENSIONS) == 6 and len(mapped) == 15
    assert set(mapped) == set(MECHANISMS) - {BLANK, UNKNOWN}
    raw = [{"mechanism": label} for label in MECHANISMS] + [{"mechanism": []}, {}]
    steps = [{"achievement": "none", "step_id": str(i), "missing_or_error": "TEST-偏差",
              "student_evidence": "TEST-原式"} for i in range(len(raw))]
    retain_mechanisms(steps, raw)
    assert [s["mechanism"] for s in steps] == [UNKNOWN if k == BLANK else k for k in MECHANISMS] + [UNKNOWN, UNKNOWN]
    omissions = {
        "跳步/省略关键过程", "缺少推理依据或前提", "做了一半没做完",
        "书写/作图不规范", "漏分类讨论/漏解", "漏判限制条件/未验根取舍",
    }
    assert omissions <= MECHANISMS.keys()
    for evidence, impact in [("", "unknown"), ("", "local"), ("TEST-原式", "unknown")]:
        checked = [{"achievement": "none", "missing_or_error": "TEST-缺少依据",
                        "student_evidence": evidence, "learning_impact": impact} for _ in MECHANISMS]
        retain_mechanisms(checked, raw)
        assert [s["mechanism"] for s in checked] == [k if k in omissions else UNKNOWN for k in MECHANISMS]
    no_detail = [{"achievement": "none", "missing_or_error": "  ", "student_evidence": "TEST-原式"}]
    retain_mechanisms(no_detail, [{"mechanism": "漏分类讨论/漏解"}])
    assert no_detail[0]["mechanism"] == UNKNOWN
    assert _independently_failed_steps([{**steps[0], "carried_error_from": "S0"}]) == []
    context = SimpleNamespace(payload={"session_id": sid}, report=lambda *_args: None,
                              raise_if_cancelled=lambda: None)
    state_path = causes._path(sid)
    calls = []

    class SummaryModel:
        def json_from_text(self, prompt, **kwargs):
            assert "student_id" not in prompt and "evidence_students" not in prompt and "data:image" not in prompt
            assert all(s.student_name not in prompt and (not s.student_code or s.student_code not in prompt)
                       for s in data.students)
            evidence = json.loads(prompt.rsplit("\n", 1)[1])["evidence"]
            calls.append(len(evidence))
            return {"groups": [{"reason": "TEST-缺垂直关系依据", "evidence_ids": [e["id"] for e in evidence]}],
                    "assignments": [{"id": e["id"], "mechanism": "缺少推理依据或前提"} for e in evidence]}

    class Timeout:
        def json_from_text(self, *_args, **_kwargs):
            raise TimeoutError()

    if failure == "replace_failed":
        outcome = run_cause_analysis(context, db=db, data_root=tmp_path, store=causes, llm_client_factory=Timeout)
        assert outcome["failed_question_ids"] == ["Q2"]
        saved = causes.load(sid)
        page = {"questions": [{"question_id": "Q2"}]}
        apply_cause_results(page, data, build_cause_inputs(data), saved)
        assert page["questions"][0]["summary_local"] and page["questions"][0]["causes"][0]["count"] == 2
        assert plan_cause_calls(db, sid, reports_dir=reports, retry_failed=False)["call_count"] == 0
        assert plan_cause_calls(db, sid, reports_dir=reports, retry_failed=True)["call_count"] == 1
        before = state_path.read_bytes()
        db_before = Path(db.db_path).read_bytes()
        estimate = run_history_batch(db.db_path, [sid, sid], reports_dir=reports, data_root=tmp_path)
        assert list(estimate) == [sid] and estimate[sid]["pending"] == ["Q2"]
        assert estimate[sid]["estimated_tokens"] > 0 and estimate[sid]["call_count"] == 1
        assert state_path.read_bytes() == before and not calls
        with monkeypatch.context() as scoped:
            def reject(*_args):
                raise OSError("TEST-模拟中断")
            scoped.setattr(results.os, "replace", reject)
            assert rerun_history(db, sid, reports, data_root=tmp_path, apply=True, client=SummaryModel())["failed"] == ["Q2"]
        assert state_path.read_bytes() == before and not list(state_path.parent.glob("*.tmp"))
        written = run_history_batch(db.db_path, [sid], reports_dir=reports, data_root=tmp_path,
                                    apply=True, client=SummaryModel())
        assert written[sid]["saved"] == ["Q2"]
        assert Path(db.db_path).read_bytes() == db_before
        success = state_path.read_bytes()
        assert rerun_history(db, sid, reports, data_root=tmp_path, apply=True, client=SummaryModel())["call_count"] == 0
        assert len(calls) == 2 and state_path.read_bytes() == success
        assert all(row["pattern"] == "缺少推理依据或前提"
                   for rows in _index_saved_error_records(causes.load(sid), data)["Q2"].values() for row in rows)
        source = next(q for q in build_cause_inputs(data) if q["question_id"] == "Q2")
        sample = data.students[0]
        question = next(r for r in sample.records if r.question_id == "Q2")
        actual = replace(question, failed_steps=steps[:4], scoring_steps=steps[:4])
        other = replace(actual, question_id="Q3", failed_steps=steps[:1])
        carry = replace(question, question_id="Q4", failed_steps=[], scoring_steps=[{"carried_error_from": "S1"}])
        synthetic = replace(data, questions=[*data.questions, replace(data.questions[-1], question_id="Q3")],
                            students=[replace(sample, records=[actual, other, carry])])
        index = mechanism_index(synthetic)
        assert set(index) == {"Q2", "Q3"} and len(index["Q2"][sample.student_id]) == 4
        assert len(spectrum(index["Q2"][sample.student_id])) == 4
        assert spectrum(index["Q2"][sample.student_id])[0]["percent"] == 100
        source = build_cause_inputs(synthetic)[0]
        source["evidence"][0]["text"] = sample.student_name + sample.student_code + "data:image/png;base64,dGVzdA=="
        prompt = summary_prompt(source, synthetic, historical=True)
        assert sample.student_name not in prompt and "data:image" not in prompt
        payload = {"groups": [{"reason": f"TEST-病灶{i}", "evidence_ids": [f"E1.S{i}"]} for i in range(1, 5)]}
        valid = summary_result(source, payload)
        assert len(valid["groups"]) == 4 and not valid["local_sparse"]
        assert valid["groups"][0]["manifestations"][0]["source_question_id"] is None
        ids = [f"E1.S{i}" for i in range(1, 7)]
        six = {**source, "evidence": [{**source["evidence"][0], "failed_steps": [
            {**step, "id": key} for step, key in zip(steps, ids)]}]}
        for partitions in ([ids], [ids[:3], ids[3:]], [[key] for key in ids[:4]] + [ids[4:]]):
            groups = [{"reason": f"TEST-共性{i}", "evidence_ids": keys} for i, keys in enumerate(partitions)]
            result = summary_result(six, {"groups": groups})
            assert not result["local_sparse"] and [g["evidence_ids"] for g in result["groups"]] == partitions
        for partitions in ([], [ids, []], [ids, ids[:1]], [[key] for key in ids]):
            groups = [{"reason": f"TEST-无效{i}", "evidence_ids": keys} for i, keys in enumerate(partitions)]
            with pytest.raises(ValueError):
                summary_result(six, {"groups": groups})
        sparse = summary_result(build_cause_inputs(synthetic)[1], {"groups": []})
        assert sparse["local_sparse"] and len(sparse["groups"]) == 1
        payload["groups"].pop()
        with pytest.raises(ValueError):
            summary_result(source, payload)
        with monkeypatch.context() as scoped:
            scoped.setattr("backend.session_analysis.assemble_session_analysis", lambda *a, **kw: synthetic)
            scoped.setattr("backend.cause_themes._sessions_table", lambda *_: [
                {"id": n, "session_name": str(n), "created_at": str(n), "is_deleted": False,
                 "curriculum_volume_id": "TEST"} for n in [1, 2]])
            view = build_cause_overview(db, 2, reports, None, data_root=tmp_path)
            first = next(t for c in view["categories"] for t in c["themes"] if t["theme"] == steps[0]["mechanism"])
            assert first["within_count"] == first["earlier_count"] == first["repeat_count"] == 1
            assert len(first["questions"]) == 2 and {"step", "type"} <= {x["axis"] for x in view["crosses"]}
            profile = student_profile(db, reports, [2, 1], sample.student_id)
            assert profile["spectrum"][0]["count"] == 10
            events = profile["timelines"][0]["events"]
            assert len(events) == 4 and events[-1]["previous"] and not events[0]["previous"]
            from types import SimpleNamespace

            from backend.reporting import analysis_report_exporter as exporter
            from backend.reporting.personal_portrait import learning_portrait_html

            arithmetic = {**steps[0], "mechanism": "代入/回代失误"}
            unknown = {**steps[1], "mechanism": UNKNOWN}
            pending = {**steps[2], "achievement": "uncertain"}
            full = [{"step_id": f"F{i}", "achievement": "full"} for i in range(4)]
            work = replace(actual, score=1, failed_steps=[arithmetic, unknown, pending], answer_state="clear",
                           scoring_steps=[arithmetic, unknown, pending, *full[:3],
                                          {"achievement": "full", "carried_error_from": "F1"}])
            union = replace(work, question_id="Q3", failed_steps=[arithmetic], scoring_steps=[arithmetic])
            obj = replace(next(r for r in sample.records if r.question_id == "Q1"),
                          score=0, answer_state="blank", student_answer="")
            peer = replace(sample, student_id=501, records=[
                replace(work, score=work.max_score, failed_steps=[], scoring_steps=full, teacher_confirmed=True),
                replace(obj, score=obj.max_score, answer_state="clear")])
            mine = replace(sample, records=[work, union, obj, replace(carry, answer_state="discarded_only",
                                                                      scoring_steps=[], score=0)])
            current = replace(synthetic, students=[mine, peer, replace(peer, student_id=502, class_name="TEST-other")],
                              session_id=2, session_name="TEST-本场", graded_at="2026-02",
                              question_assessments={"Q2": {"computation": 1, "reasoning": 1, "solo": 3},
                                                    "Q3": {"computation": 0}})
            # 成绩总览只能返回当前班级、当前最终分对应的证据，不能把历史作答泄露给其他班。
            from backend.overview_findings import (
                build_overview_findings,
                project_findings,
            )

            rubric = {"questions": [{"question_id": "Q2", "source_evidence_version_id": "TEST-v1",
                      "parts": [{"part_id": "Q2", "steps": [{"step_id": arithmetic["step_id"],
                                 "core_goal": "TEST-代入", "evidence_point_ids": ["P"]}]}]}]}
            frozen = {"source_evidence_version_id": "TEST-v1", "links": {"P": [
                {"role": "direct", "stable_key": "sk_test", "resolution_status": "resolved"}]},
                "evidence": {"parts": [{"evidence_points": [
                    {"evidence_point_id": "P", "answer_anchor": "TEST-参考"}]}]}}
            snapshot = {"questions": {"Q2": frozen}}
            resolver = SimpleNamespace(node=lambda _: SimpleNamespace(display_name="技能·TEST-代入"))
            missed = {**arithmetic, "mechanism": "做了一半没做完"}
            unclassified = replace(peer, student_id=503, records=[
                replace(work, failed_steps=[missed]), replace(union, failed_steps=[unknown])])
            scoped_data = replace(current, rubric=rubric, students=[mine, peer, unclassified])
            finding = project_findings(scoped_data, {}, snapshot, resolver)
            assert [(r["student_id"], r["question_id"]) for r in finding["facts"]] == [
                (mine.student_id, "Q2"), (mine.student_id, "Q3")]
            assert {s["state"] for s in finding["statuses"]} == {"blank", "unfinished", "unknown"}
            assert finding["facts"][0]["refs"] == ["TEST-参考"]
            assert finding["facts"][0]["skill"] == {"key": "sk_test", "label": "TEST-代入"}
            assert not finding["facts"][1]["skill"]
            # 其他学生、其他步骤、考试前的证据和相互冲突的最新判定不能改写跟进名单。
            from datetime import datetime as dt
            from datetime import timezone as tz

            from backend.workbench.follow_up import training_follow_up
            from question_bank.mastery.current import TrainingEvidence

            follow_exam = {"id": 2, "created_at": "2026-02-02T00:00:00+08:00", "curriculum_volume_id": "TEST-volume"}

            def training_check(day, met):
                return TrainingEvidence("TEST", "sk_test", dt(2026, 2, day, tzinfo=tz.utc), met, 1)

            with monkeypatch.context() as check:
                observations = {(str(mine.student_id), "sk_test"): [training_check(1, 1)],
                                (str(mine.student_id), "sk_other"): [training_check(3, 1)],
                                ("502", "sk_test"): [training_check(3, 1)]}

                def read_checks(self, **kw):
                    assert kw["curriculum_volume_id"] == "TEST-volume"
                    assert kw["allowed_student_ids"] == {str(mine.student_id)}
                    return observations

                check.setattr("backend.workbench.follow_up.CurrentMasteryCalculator.training_observations", read_checks)
                args = (follow_exam, finding["facts"], tmp_path / "TEST.db", resolver)
                assert training_follow_up(*args) == []
                current_checks = observations[str(mine.student_id), "sk_test"]
                current_checks.extend([training_check(3, 0), training_check(4, 1)])
                assert training_follow_up(*args) == [{"student_id": mine.student_id, "skill": "sk_test",
                                                     "met": True, "date": "2026-02-04"}]
                current_checks.append(training_check(4, 0))
                assert training_follow_up(*args) == []
            changed = replace(scoped_data, students=[replace(mine, records=[replace(work, teacher_score_changed=True)])])
            assert not project_findings(changed, {}, snapshot, resolver)["facts"][0]["refs"]
            stale = {"questions": {"Q2": {**frozen, "source_evidence_version_id": "TEST-old"}}}
            mismatch = project_findings(scoped_data, {}, stale, resolver)["facts"][0]
            assert not mismatch["refs"] and not mismatch["skill"]
            with monkeypatch.context() as scope:
                foreign = replace(mine, class_name="TEST-other", student_id=502)
                view_data = replace(scoped_data, students=[replace(mine, class_name="TEST-class"), foreign, peer])
                scope.setattr("backend.overview_findings.assemble_session_analysis", lambda *a, **kw: view_data)
                selected = build_overview_findings(db, 2, reports, "TEST-class", data_root=tmp_path)
                assert selected["history"] and all(row["student_id"] == mine.student_id
                    for rows in selected.values() for row in rows)
                assert all(row["session_id"] == 1 and "ink" not in row for row in selected["history"])
                assert not any(build_overview_findings(db, 2, reports, "TEST-empty", data_root=tmp_path).values())
            old = replace(current, session_id=1, session_name="TEST-旧场", graded_at="2026-01", students=[
                replace(mine, records=[replace(work, failed_steps=[{"step_id": "old"}],
                                               scoring_steps=full + [{"step_id": "old", "achievement": "none"}])])])
            future = replace(current, session_id=3, session_name="TEST-未来", graded_at="2026-03")
            exams = {1: old, 2: current, 3: future}
            def assemble(_db, exam_id, **kwargs):
                return exams[exam_id]
            scoped.setattr("backend.session_analysis.assemble_session_analysis", assemble)
            scoped.setattr(exporter, "assemble_session_analysis", assemble)
            scoped.setattr("backend.learning_portrait.question_bank_db_path", lambda _: None)
            scoped.setattr("backend.cause_themes._sessions_table", lambda *_: [
                {"id": n, "session_name": d.session_name, "created_at": d.graded_at, "is_deleted": False}
                for n, d in exams.items()])
            profile = student_profile(db, reports, [1, 2, 2], mine.student_id)
            dims = {d["dimension"]: d for d in profile["dimensions"]}
            calc = dims["运算与化简"]
            assert (calc["error_count"], calc["error_share"]) == (2, 100)
            assert all(d["comparison"]["gap"] is None for d in dims.values())
            assert profile["session_views"]["1"]["dimensions"][3]["error_count"] == 0
            assert profile["session_views"]["2"]["dimensions"] == profile["dimensions"]
            assert profile["objective_summary"] == {"score_rate": 0, "class_score_rate": 50}
            assert profile["honest_states"] == {"blank_count": 2, "unknown_count": 2,
                                                "unlabeled_sessions": [{"session_id": 1, "session_name": "TEST-旧场"}]}
            # 名单与训练快览采用同一个对照，单场不借用其他场次的失分或同学。
            from backend.student_insights import practice_items
            inspector = student_profile(db, reports, [2, 1], mine.student_id, inspector=True)
            assert profile["dimensions"] == inspector["dimensions"]
            assert inspector["practice"] == [] and "practice" not in profile
            assert inspector["timelines"] == profile["timelines"]
            assert all(d["comparison"]["status"] == "limited" for d in inspector["dimensions"])
            def event(n, lost):
                return ("sk_test", "整理方程", {"session_id": n, "question_id": "Q1", "lost": lost,
                                             "causes": ["移项未变号"] if lost else []})
            errors = [event(1, True), event(2, True)]
            assert practice_items(errors[:1])[0]["status"] == "retest"
            assert practice_items(errors + [event(2, False)])[0]["status"] == "priority"
            assert practice_items(errors + [event(3, False)])[0]["status"] == "improved"
            from backend.learning_portrait import project_exam
            old_index = mechanism_index(old)
            saved_unknown = {"Q2": {"records": old_index["Q2"][mine.student_id]}}
            marked = project_exam(db, old, old_index, {mine.student_id}, 1, "TEST-补标", history=saved_unknown)
            assert not marked[mine.student_id].unlabeled
            from backend.learning_portrait import profile as portrait
            # 只导出一人也要从同班全体取对照。四项运算都失分、四项概念全对。
            objective = next(q for q in current.questions if q.question_id == "Q1")
            questions = [replace(objective, question_id=f"T{i}") for i in range(9)]
            def pupil(uid, rates, level=.7, room="甲"):
                return replace(mine, student_id=uid, class_name=room, student_score=level * 100, records=[
                    replace(obj, question_id=q.question_id, score=obj.max_score * (rate or 0),
                            answer_state="clear" if rate is not None else "blank")
                    for q, rate in zip(questions, rates)])
            rates = [0]*4 + [1]*4 + [None]
            cohort = [pupil(i, [.5]*9, .82) for i in range(501, 506)]
            others = [pupil(506, rates, .83), pupil(507, rates, room="乙"), pupil(508, [None]*9)]
            uid = mine.student_id
            tiers = replace(current, questions=questions, full_score=100,
                            students=[pupil(uid, rates), *cohort, *others],
                            question_assessments={q.question_id: {"knowledge" if 4 <= i < 8 else "computation": 1}
                                                  for i, q in enumerate(questions)})
            def project(data, ids):
                return project_exam(db, data, mechanism_index(data), ids, 2, "TEST")[uid]
            one = project(tiers, {uid})
            single = portrait(uid, [one])
            assert single["dimensions"][3]["comparison"] == {
                "count": 4, "exams": 1, "own": 0, "expected": 50, "gap": -50, "status": "limited"}
            assert single == portrait(uid, [project(tiers, {s.student_id for s in tiers.students})])
            assert single["dimensions"][0]["comparison"]["gap"] == 50
            assert single["honest_states"]["blank_count"] == 1
            assert [r["kind"] for r in single["related_losses"]] == ["objective"]*4 + ["blank"]
            short = replace(tiers, students=[tiers.students[0], *cohort[:-1], *others])
            assert all(d["comparison"]["count"] == 0 for d in portrait(uid, [project(short, {uid})])["dimensions"])
            tagged = replace(tiers, question_assessments={
                "T0": {"tags": {"能力": ["运算能力", "概念辨析"]}},
                "T4": {"tags": ["概念理解"]}, "T5": {"knowledge": 1},
            })
            weighted = portrait(uid, [project(tagged, {uid})])["dimensions"]
            assert weighted[0]["comparison"] == {
                "count": 3, "exams": 1, "own": 80, "expected": 50, "gap": 30, "status": "limited"}
            assert weighted[3]["comparison"]["count"] == 1 and weighted[3]["comparison"]["gap"] is None
            multi = replace(work, scoring_steps=[arithmetic,{**arithmetic,"step_id":"B"}],
                            failed_steps=[arithmetic,{**arithmetic,"step_id":"B"}])
            blank_work = replace(work, score=0, answer_state="blank", failed_steps=[], scoring_steps=[])
            for item, expected in [(multi, 2), (blank_work, 0)]:
                entry = project(replace(current, students=[replace(mine, records=[item])]), {uid})
                assert portrait(uid, [entry])["dimensions"][3]["error_count"] == expected
                assert bool(entry.related) == (expected == 0)
            sessions = SimpleNamespace(get_grading_session=lambda _: {"curriculum_volume_id": "TEST"},
                                       list_grading_sessions=lambda: [
                                           {"id": n, "curriculum_volume_id": "TEST"} for n in exams])
            histories = exporter._load_student_histories(SimpleNamespace(sessions=sessions), current, tmp_path)
            assert [e["session_id"] for e in histories[mine.student_id]] == [1, 2]
            views = exporter._load_personal_error_histories(
                db, histories, current, reports, tmp_path, student_ids={mine.student_id}, index=mechanism_index(current)
            )[mine.student_id]["portrait"]
            assert views["semester"]["dimensions"] == profile["dimensions"]
            assert views["current"]["honest_states"]["unknown_count"] == 1
            assert views["current"]["session_count"] == 1 and views["semester"]["session_count"] == 2
            # 家长端只能使用本人的已计分小问。跨场关联按考试时间和步骤，
            # 不能靠场次编号排序，也不能沿用另一位学生或总分复核前的错因。
            from backend.reporting.personal_learning import ExamWork, summarize

            def report_exam_work(number, who, results):
                paper = replace(current, session_id=number, students=[who])
                questions, events = {}, []
                for q, score, status in results:
                    questions[q] = {"steps": [{
                        "step_id": "S1", "state": status, "score_awarded": score, "max_score": 10,
                        "key_steps": [{"key": "sk_test", "name": "移项"}], "explicit_step": True}]}
                    events.append({"uid": who.student_id, "exam": number, "q": q, "step": "S1", "state": status,
                                       "skill": "sk_test", "name": "移项", "goal": "移项", "source": "teacher",
                                       "kind": "符号处理", "note": "核对符号"})
                return ExamWork(paper, who, questions, events, {})

            failed = replace(work, question_id="Q2", score=4, max_score=10)
            earlier = replace(mine, records=[failed, replace(failed, question_id="Q5")])
            successful = replace(mine, records=[replace(failed, score=10)])
            past = report_exam_work(10, earlier, [("Q2", 4, "independent"), ("Q5", 4, "independent")])
            owned = {10: past, 2: report_exam_work(2, successful, [("Q2", 10, "met")]),
                     3: report_exam_work(3, peer, [("Q2", 0, "independent")]),
                     4: report_exam_work(4, earlier, [("Q5", 4, "independent")])}
            timeline = [{"session_id": s, "score": 5} for s in (10, 3, 2)]
            progress = summarize(current, successful, timeline, owned, None, {})
            assert set(progress["records"]) == {"10:Q2", "10:Q5", "2:Q2"}
            assert [x["ref"] for x in progress["gains"][0]["before"]] == ["10:Q2", "10:Q5"]
            assert progress["gains"][0]["now"][0]["teacher"]
            past.events[1]["state"] = "carried"
            assert not summarize(current, successful, timeline, owned, None, {})["gains"]
            owned[2] = report_exam_work(2, mine, [("Q2", 4, "independent")])
            loss = summarize(current, replace(mine, records=[failed]), timeline, owned, None, {})
            assert loss["records"]["2:Q2"]["sameStep"] == {"sk_test": ["10:Q2"]}
            final = replace(mine, records=[replace(failed, score=9)])
            revised = summarize(current, final, timeline, owned, None, {})["records"]["2:Q2"]
            assert revised["loss"] == {"uncertain": 1} and not revised["skills"]
            offline = learning_portrait_html(views, 2, online=False)
            assert "如何判断强弱" not in offline and "未作答与原因未明的题目" not in offline
            assert "TEST-未来" not in offline and "TEST-旧场" in offline
            assert 'data-view="semester"' in offline and 'data-view="current"' in offline
            assert 'lp-scale' in offline and 'lp-print' in offline and 'lp-legend' in offline
            from backend.reporting.personal_portrait import PORTRAIT_CSS
            assert "同水平" in offline and "百分点" in offline
            assert '.lp .lp-print' in PORTRAIT_CSS and '.lp .lp-switch' in PORTRAIT_CSS
            # 相同考试范围核对名单、训练快览、在线和单人导出，保留按报告截止时间截取的规则。
            exams.update({1: replace(tiers, session_id=1, graded_at="2026-01"), 2: tiers})
            with scoped.context() as refresh:
                from integration.result_cache import ResultCache
                refresh.setattr("backend.learning_portrait._EXAMS", ResultCache(4))
                roster = student_profile(db, reports, [1, 2], uid, inspector=True)
                quick = student_profile(db, reports, [1, 2], uid)
                for cached in (None, project_exam(db, tiers, mechanism_index(tiers), {uid}, 2, tiers.session_name)):
                    pair = exporter._load_personal_error_histories(
                        db, histories, tiers, reports, tmp_path, student_ids={uid}, index=mechanism_index(tiers),
                        current_exams=cached)[uid]["portrait"]
                    for key in ("dimensions", "focus_index", "summary", "radar_span"):
                        assert pair["semester"][key] == roster[key] == quick[key]
                        assert pair["current"][key] == roster["session_views"]["2"][key] == single[key]
                    assert pair["semester"]["dimensions"][3]["comparison"] == {
                        "count": 8, "exams": 2, "own": 0, "expected": 50, "gap": -50, "status": "weak"}
                    assert pair["semester"]["dimensions"][0]["comparison"]["status"] == "strong"
                    assert pair["semester"]["radar_span"] == 50
                    html = learning_portrait_html(pair, 2, online=False)
                    assert "TEST-未来" not in html and "TEST-other" not in html
                    assert all("student_id" not in loss for loss in pair["semester"]["related_losses"])
            assert state_path.read_bytes() == success and len(calls) == 2
        actual.score = actual.max_score
        assert "Q2" not in student_error_map({}, synthetic.students[0], None, synthetic, _prepared=index)
        objective = next(r for r in sample.records if r.question_id == "Q1")
        local = replace(data, students=[replace(sample, student_id=i, records=[
            replace(objective, score=0, student_answer=value, answer_state="clear")])
            for i, value in enumerate(["1/2", "0.5", "½"], 1)])
        assert not mechanism_index(local)
        page = {"questions": [{"question_id": "Q1", "answer_hints": {"1/2": "TEST-提示"}}]}
        apply_answer_distribution(page, local, {})
        answer = page["questions"][0]["answer_distribution"]["groups"][0]
        assert answer["student_ids"] == [1, 2, 3] and answer["reference_hint"] == "TEST-提示"
        local.students[0].records[0].answer_state = "blank"
        assert mechanism_index(local)["Q1"][1][0]["pattern"] == BLANK
    else:
        from backend.api.dependencies import get_scan_grading_workspace
        from backend.report_pipeline import run_report_pipeline
        from backend.scan_grading.workspace import ScanGradingWorkspaceError
        from tests.test_api_review_routes import (
            analysis_report__patch_configured,
            analysis_report_PERSONAL_NARRATIVE,
        )

        # 只读旧讲评。新个人报告即使 Q2 总结超时也先生成。
        legacy = {"questions": {"Q1": {"input": {k: v for k, v in q1.items() if k != "evidence_students"},
                  "result": {"groups": [{"reason": "TEST-旧错法", "evidence_ids": ["E1"]}]}}}}
        causes.save(sid, cause_analysis=legacy)
        body = state_path.read_bytes()
        page = {"questions": [{"question_id": "Q1"}]}
        apply_cause_results(page, data, build_cause_inputs(data), causes.load(sid))
        assert page["questions"][0]["causes"][0]["reason"] == "TEST-旧错法" and body == state_path.read_bytes()
        analysis_report__patch_configured(monkeypatch, True)
        def no_scan_preflight(*_args, **_kwargs):
            raise ScanGradingWorkspaceError("TEST-no-scan-preflight")

        monkeypatch.setitem(client.app.dependency_overrides, get_scan_grading_workspace,
                            lambda: SimpleNamespace(get_preflight=no_scan_preflight))
        calls = []

        class BackfillModel:
            def json_from_text(self, prompt, **_options):
                if prompt.startswith("只整理这道"):
                    calls.append("summary")
                    raise TimeoutError()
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
        assert plan["causes"]["pending_question_ids"] == ["Q2"] and plan["causes"]["call_count"] == 1
        assert plan["themes"]["call_count"] == 0 and plan["themes"]["pending_patterns"] == 0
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
        assert calls == ["personal", "personal", "summary"]
        assert job.result["causes"]["failed_question_ids"] == ["Q2"]
        assert causes.load(sid)["cause_analysis"]["questions"]["Q1"] == legacy["questions"]["Q1"]
        report_results__check_classroom(api_report_jobs_personal_api, tmp_path, monkeypatch, question_bank_database)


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
    option_page["answer_distribution"]["groups"][0]["reference_hint"] = "题库候选表现"
    dist = _objective_distribution(objective, option_page, option_records, "C", choice=True)
    assert dist["correct"] == 2 and dist["answer_html"] == "C" and dist["groups"][0]["count"] == 1
    assert dist["groups"][0]["note"] == {
        "pattern": "参考诱因", "explanation": "题库候选表现",
    }
    assert _objective_distribution(objective, {}, {2: {"lost": False}}, "C", choice=True)["correct"] == 1
    fill_page = {"answer_distribution": {"total": 2, "correct": 1, "groups": [
        {"answer": "-2", "student_ids": [1], "blank": False, "matches_answer": False}
    ]}}
    fill_page["answer_distribution"]["groups"][0]["reference_hint"] = "漏写绝对值"
    fill = _objective_distribution(objective, fill_page, option_records, "2", choice=False)
    assert fill["groups"][0]["note"]["explanation"] == "漏写绝对值"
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
        topic = {"key": "cause-test", "kind": "cause", "title": "忽略条件", "student_ids": [student_id]}
        item = deck["cards"][first]["items"][0]
        for cid in (first, second):
            card = deck["cards"][cid]
            card["tier"] = "精讲" if cid == first else "略讲"
            card["arranged"] = True
            card["items"][0]["topics"] = [topic]
            card["items"][0]["parts"][0]["included"] = True
        answer = f"姓名：{name}；学号：{code}；合成错答"
        item["wrong_answers"] = {"frequent": [{"answer_html": answer, "count": 1, "student_ids": [student_id]}], "other": []}
        marks = [{"step": 1, "brief": f"{name} 忽略条件", "box": {"page": "front", "x": .4, "y": .4, "w": .2, "h": .2}}]
        sample = {"key": "503:907", "label": name, "answer_html": answer, "alternative": False, "marks": marks}
        item["lesson_samples"] = {"wrong": [sample, dict(sample, key="503:908")],
                                  "comparison": [dict(sample, key="504:907", alternative=True)]}
        part = item["parts"][0]
        part["steps"] = [{"id": "S1", "prompt_html": "", "hint_html": "", "task_html": "", "results_html": ["规范步骤甲"],
                              "errors": [], "keys": [], "counts": {"met": 1, "independent": 1}, "first_loss_students": [student_id]}]
        item["distribution"] = {"total": 2, "correct": 1, "answer_html": "标准填空答案", "groups": [
            {"answer": "C", "answer_html": "C", "blank": False, "count": 1, "matches_answer": False,
                 "note": {"category": "审题错误", "pattern": "忽略符号条件", "explanation": "将负数直接开方"}}]}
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
            conn.executemany(
                "INSERT INTO question_error_patterns(question_id,trigger_kind,trigger_value,pattern,source,status) "
                "VALUES (?,?,?,?,?,?)", [
                    (101, "option", "A", "TEST-选项提示", "ai_predicted", "candidate"),
                    (101, "option", "A", "TEST-历史归并", "ai_auto", "confirmed"),
                    (102, "wrong_answer", "－2", "TEST-填空提示", "teacher_edit", "confirmed"),
                ])
        from backend.error_patterns import answer_hints
        assert answer_hints(bank_path, [101, 102]) == {
            101: {"A": "TEST-选项提示"}, 102: {"-2": "TEST-填空提示"},
        }
        deck["cards"][first]["bank_id"] = item["bank_id"] = 101
        part["steps"][0].update(task_html="<b>保持等式成立</b>", title="配方")
        part["steps"][0]["errors"] = [
            _card("real-test", source="整理错因", predicted=False, title="遗漏等号成立条件", count=1),
            _card("name-test", source="整理错因", predicted=False, title=f"{name} 漏减常数", count=1),
            _card("code-test", source="整理错因", predicted=False, title=f"{code} 未配方", count=1),
            _card("guess-test", source="题库预测", predicted=True, title="审题不完整", count=1),
        ]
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
        selection = dict(source_id=draft["source_id"], item_id=item["id"], revision=draft["revision"])
        assert client.post(route + "/generation-source", params={**selection, "revision":0}).status_code == 409
        assert client.post(route + "/generation-source", params={**selection,"step_id":"S1","error_id":"name-test"}).status_code == 409
        attached = client.post(route + "/generation-source", params={**selection,"step_id":"S1","error_id":"real-test"})
        assert attached.status_code == 200, attached.text
        cards = client.get("/api/question-generation/board").json()["cards"]
        source_card = next(c for c in cards if c["id"] == attached.json()["card"])
        assert [(t["label"], t["count"]) for t in source_card["targets"]] == [("遗漏等号成立条件", 1)]
        target = source_card["targets"][0]
        assert target["id"] == attached.json()["target"] and target["correct_requirement"] == "保持等式成立"
        assert "配方" in target["target_step"] and "规范步骤甲" not in str(target)
        assert "student_ids" not in str(source_card) and "合成错答" not in str(source_card)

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
        layout = [{"page": "front", "x": 0, "y": 0, "w": 1, "h": 1, "left": 0, "top": 0, "width": 1, "height": 1,
                       "identity_masks": [{"page": "front", "x": 0, "y": 0, "w": 1, "h": .18}]}]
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
        assert topic == {"title": "忽略条件", "questions": ["1", "2"], "count": 1,
                             "names": [f"{name}（{student['class_name']}）" if student["class_name"] else name]}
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
        assert taught["distribution"][0] == {"answer_html": "答对", "count": 1, "correct": True, "blank": False}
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
        assert job.status == "succeeded" and job.result["model_calls"] == 0 and job.payload["layout_version"] == 6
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

        # Opening a compatible parent draft must not overwrite it or lose teacher revisions.
        parent_store = LessonStore(reports, sid, "TEST-legacy")
        parent_store.publish_source(draft["source_id"], deck, {})
        write_json_atomic(parent_store.legacy_path, draft)
        assert parent_store.load() == draft
        assert not parent_store.path.exists()
        for card_plan in legacy["cards"].values():
            for old_item in card_plan["items"].values():
                old_item.pop("teaching", None)
        from backend.api.schemas.review_lessons import LessonPlan
        LessonPlan.model_validate(legacy)

        teaching = working["cards"][first]["items"][0]["teaching"]
        teaching.update(included=True, countdown=90, variantIds=[102], sampleIds=[])
        teaching["plugins"]["paper"] = False
        plan["cards"][first]["items"][item["id"]]["teaching"] = teaching
        body = {"revision": saved["revision"], "plan": plan}
        for invalid in ({"countdown": 0}, {"sampleIds": ["bogus"]}, {"displayMode": "compare"},
                        {"variantIds": [102, 102]}, {"plugins": {"unknown": True}}):
            bad = deepcopy(body)
            bad["plan"]["cards"][first]["items"][item["id"]]["teaching"].update(invalid)
            assert client.put(route, json=bad).status_code == 422
        updated = client.put(route, json=body)
        assert updated.status_code == 200
        revision = updated.json()["draft"]["revision"]
        assert client.get(route).json()["deck"]["cards"][first]["items"][0]["teaching"] == teaching
        preview = client.post(route + "/stage", params={"source_id": draft["source_id"]},
                              json={**body, "revision": revision, "question": item["id"]})
        assert preview.status_code == 200
        documents = {}
        for mode in ("classroom", "share"):
            request = {"revision": revision, "exportMode": mode}
            job_id = client.post(route + "/exports", json=request).json()["id"]
            manager.wait(job_id, timeout=20)
            result = manager.get(job_id)
            assert result.status == "succeeded" and result.result["model_calls"] == 0
            assert client.post(route + "/exports", json=request).json()["id"] == job_id
            html = client.get(f"{route}/exports/{job_id}/html").text
            documents[mode] = html
            data = json.loads(html.split('id="lesson" type="application/json">')[1].split("</script>")[0])
            assert data["private"] is (mode == "classroom")
            question = next(q for q in data["questions"] if q["id"] == item["id"])
            assert question["countdown"] == 90 and question["variants"][0]["id"] == 102
            assert "font/woff2;base64" in html and "connect-src 'none'" in html
            if mode == "share":
                # Short numeric codes can also occur inside embedded font metrics.
                assert name not in html and f'学号：{code}' not in html
                assert f'"{code}"' not in json.dumps(data, ensure_ascii=False)
                assert "audience" not in data and all(set(g) == {"count"} for g in data["groups"])
                for key in ("profiles", "losses", "people", "score", "student_id", "sampleIds", "roster"):
                    assert f'"{key}":' not in json.dumps(data)
            else:
                assert name in html and data["audience"]["roster"]
                assert all(len(set(g["people"])) == g["count"] for g in data["groups"])
        assert documents["classroom"] != documents["share"]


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
