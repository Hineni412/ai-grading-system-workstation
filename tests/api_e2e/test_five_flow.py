from __future__ import annotations
from pathlib import Path
from types import SimpleNamespace
import pytest
import path_manager

from fastapi.testclient import TestClient
from backend.api.app import create_app
from backend.api import dependencies
from backend.api.dependencies import get_job_manager, get_ops_write_service
from backend.jobs.manager import JobManager
from backend.jobs.store import JobStore


@pytest.fixture(autouse=True)
def _controlled_synthetic_data_root(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # tests/conftest.py isolates the global PathManager into its own temporary
    # directory, so the harness data root (tmp_path / "synthetic_data") falls
    # outside every controlled root and resolve_stored_file_path rejects the
    # session's stored rubric/template paths during region commit. Point the
    # data root at tmp_path so the whole synthetic tree is controlled here.
    monkeypatch.setattr(path_manager.get_path_manager(), "_data_root", tmp_path)


def test_auto_regions_supplement_commit_scan_and_complete_grading_plan(api_e2e, monkeypatch):
    import hashlib
    from PIL import Image, ImageDraw
    from backend.scan_grading.workspace import ScanGradingWorkspace
    from backend.scan_grading.grading_service import _target_question_ids_from_regions
    from backend.reporting.original_paper_exporter import detect_printed_question_anchors
    from tests.api_e2e.test_five_flow import original_paper_score_contract__ocr_row as _ocr_row

    client = api_e2e.client
    created = client.post('/api/sessions', json={
        'name': 'Synthetic Auto Region Exam',
        'rubric_path': str(api_e2e.paths.bootstrap_rubric),
        'answer_key_path': str(api_e2e.paths.bootstrap_answer),
    })
    assert created.status_code == 201
    sid = created.json()['id']
    payload = api_e2e.config_payload()
    assert client.put(f'/api/sessions/{sid}/config', json=payload).status_code == 200
    paths = {'front': api_e2e.paths.template_front, 'back': api_e2e.paths.template_back}
    for marker, (page, path) in enumerate(paths.items(), 1):
        image = Image.new('RGB', (2000, 1400), 'white')
        draw = ImageDraw.Draw(image)
        for number, y in zip((1, 2) if marker == 1 else (3, 4), (450, 800)):
            draw.text((50, y), f'{number}. synthetic printed question', fill='black')
        draw.text((1050, 200), 'continued answer from left column', fill='black')
        if marker == 2:
            draw.text((1050, 500), '5. synthetic printed question', fill='black')
        image.putpixel((0, 0), (marker, marker, marker))
        image.save(path)
    bound = client.put(f'/api/sessions/{sid}/template', json={
        'front_template_path': str(paths['front']), 'back_template_path': str(paths['back']),
    })
    assert bound.status_code == 200

    def ocr(image):
        marker = int(image[0, 0, 0])
        if image.shape[1] != 2000:
            return [], 0.0
        ids = (1, 2) if marker == 1 else (3, 4)  # Teacher must supplement Q6.
        rows = [_ocr_row('①. printed question' if marker == 2 and number == 4 else f'{number}. printed', 50, y, w=820)
                for number, y in zip(ids, (450, 800))]
        rows.append(_ocr_row('continued answer from left column', 1050, 200, w=820))
        if marker == 1:
            rows.insert(0, _ocr_row('姓名：', 220, 70, w=50))
            rows.append(_ocr_row('printed text at the top of the right column', 1050, 60, w=820))
            # No new question number anywhere in the front right column.
            rows.append(_ocr_row('final line of Q2', 1050, 350, w=820))
        else:
            rows.extend([_ocr_row('数学答卷（反面）', 50, 40),
                         _ocr_row('第2页 共2页', 50, 90),
                         _ocr_row('continued Q2 from front', 50, 150, w=820),
                         _ocr_row('5. printed', 1050, 500, w=820)])
        return rows, 0.0

    monkeypatch.setattr('backend.document_parsing.local_ocr.get_local_ocr', lambda: ocr)
    anchors_before = detect_printed_question_anchors(paths, [f'Q{i}' for i in range(1, 7)])
    proposed = client.get(f'/api/sessions/{sid}/regions/auto-proposal')
    assert proposed.status_code == 200
    proposal = proposed.json()
    assert proposal['missing_question_ids'] == ['Q6']
    regions = proposal['regions']
    assert [(r['page'], r['mapped_question_id'], r['x']) for r in regions] == [
        ('front', '__student_name__', 140), ('front', 'Q1', 0), ('front', 'Q2', 0),
        ('front', 'Q2', 1000), ('back', 'Q2', 0), ('back', 'Q3', 0),
        ('back', 'Q4', 0), ('back', 'Q4', 1000), ('back', 'Q5', 1000),
    ]
    assert all(r['w'] == 1000 for r in regions if r['mapped_question_id'] != '__student_name__')
    name_region = next(r for r in regions if r['mapped_question_id'] == '__student_name__')
    assert name_region['x'] + name_region['w'] < 1000
    assert next(r for r in regions if r['page'] == 'back' and r['mapped_question_id'] == 'Q2')['y'] == 122
    request = {'revision': 1, 'expected_revision': 0, 'regions': regions,
               'expected_template_fingerprint': proposal['template_fingerprint']}
    assert client.put(f'/api/sessions/{sid}/regions/draft', json=request).status_code == 200
    q5 = next(region for region in regions if region['mapped_question_id'] == 'Q5')
    q5['h'] = 300
    regions.append({**q5, 'region_uuid': 'test-manual-Q6', 'mapped_question_id': 'Q6',
                    'detected_question_id': None, 'confidence': 0.0, 'mapping_status': 'manual',
                    'region_order': 10, 'y': 900, 'h': 480})
    request.update(revision=2, expected_revision=1, regions=regions)
    assert client.put(f'/api/sessions/{sid}/regions/draft', json=request).status_code == 200
    reopened = client.get(f'/api/sessions/{sid}/regions/draft').json()
    assert reopened['draft']['regions'] == regions
    commit_request = {
        'regions': regions, 'image_sizes': {'front': [2000, 1400], 'back': [2000, 1400]},
        'expected_template_fingerprint': proposal['template_fingerprint'],
    }
    unconfirmed = client.post(f'/api/sessions/{sid}/regions/commit', json=commit_request)
    assert unconfirmed.status_code == 200 and not unconfirmed.json()['committed']
    assert {issue['code'] for issue in unconfirmed.json()['issues']} == {'unconfirmed_multi_region'}
    for region in regions:
        if region['mapped_question_id'] in {'Q2', 'Q4'}:
            region['multi_region_confirmed'] = True
    committed = client.post(f'/api/sessions/{sid}/regions/commit', json=commit_request)
    assert committed.status_code == 200 and committed.json()['committed']
    assert not committed.json()['snapshot_pending']
    formal = api_e2e.db.templates.list_answer_regions(sid)
    assert [(r['page'], r['mapped_question_id'], r['x'], r['y'], r['w'], r['h']) for r in formal] == [
        (r['page'], r['mapped_question_id'], r['x'], r['y'], r['w'], r['h']) for r in regions
    ]
    assert _target_question_ids_from_regions(formal, rubric=payload['rubric']) == [f'Q{i}' for i in range(1, 7)]
    assert detect_printed_question_anchors(paths, [f'Q{i}' for i in range(1, 7)]) == anchors_before

    uploaded = {}
    for marker, source in enumerate(sorted(api_e2e.paths.exams_dir.glob('SYN-*.png'))):
        with Image.open(source) as image:
            image.putpixel((0, 0), (marker, 0, 0))
            image.save(source)
        content = source.read_bytes()
        digest = hashlib.sha256(content).hexdigest()
        response = client.post(f'/api/sessions/{sid}/scan-uploads', content=content,
                               headers={'content-type': 'image/png', 'x-upload-filename': source.name})
        assert response.status_code == 201, response.json()
        uploaded[source.name] = digest
    frozen = client.post(f'/api/sessions/{sid}/scan-uploads/freeze', json={'expected_revision': len(uploaded)})
    assert frozen.status_code == 200
    workspace = ScanGradingWorkspace(exams_root=api_e2e.paths.exams_dir,
                                     templates_root=api_e2e.paths.templates_dir,
                                     grading_db_path=api_e2e.paths.db_path)
    api_e2e.controls.uploaded_scan_paths = {
        name: workspace.frozen_scan_dir(sid) / f'{digest}.png' for name, digest in uploaded.items()
    }
    import numpy as np
    from backend.scan_grading.scan_identity import (
        PaperEvidence, RosterEntry, assign_identities, build_vocabulary, extract_paper_evidence,
    )

    roster = [RosterEntry(1, '甲乙', '9'), RosterEntry(2, '丙丁戊', '9'), RosterEntry(3, '己庚辛', '9')]
    vocabulary = build_vocabulary(roster)
    blank = np.full((80, len(vocabulary)), 1e-8)
    blank[:, 0] = 0.99

    class IdentityOcr:
        def __init__(self, name):
            self.name = name

        def __call__(self, image):
            return [], 0.0

        def character_columns(self, chars):
            return {char: index for index, char in enumerate(chars)}

        def line_probabilities(self, image, columns, *, detect=True):
            if list(columns) == [0]:
                return [('班级9', 0.99, np.ones((1, 1)))]
            if not self.name:
                return [('姓名：班级9', 0.99, blank), ('', 0.0, blank)]
            reading = np.full((9, len(vocabulary)), 1e-8)
            reading[:, 0] = 0.8
            for index, char in zip((1, 4, 7), self.name):
                reading[index, 0] = 0.05
                reading[index, vocabulary.index(char)] = 0.8
            return [(self.name, 0.3, reading * 0.04), ('第10周学情小结', 0.99, blank), ('', 0.0, blank)]

    evidence = [extract_paper_evidence(
        Image.new('RGB', (300, 100), 'white'), {'x': 0, 'y': 0, 'w': 100, 'h': 40},
        roster, vocabulary, key=f'TEST-name-{student.student_id}', file_key='TEST',
        ocr=IdentityOcr(student.name),
    ) for student in roster[1:]]
    assert [decision.suggestions[0][0] for decision in assign_identities(evidence, roster)] == [2, 3]
    no_name = extract_paper_evidence(
        Image.new('RGB', (300, 100), 'white'), None, roster, vocabulary,
        key='TEST-empty-name', file_key='TEST', ocr=IdentityOcr(None),
    )
    empty_decision = assign_identities([no_name], roster)[0]
    assert empty_decision.status == 'review' and empty_decision.suggestions == ()
    duplicate_readings = [
        PaperEvidence('TEST-clear', 'TEST', '丙丁戊', '9', np.array([-9.0, 0.0, -9.0])),
        PaperEvidence('TEST-duplicate', 'TEST', '丙丁戊', '9', np.array([-9.0, 0.0, -2.4])),
    ]
    clear, uncertain = assign_identities(duplicate_readings, roster)
    assert clear.student_id == 2 and clear.status == 'auto'
    assert uncertain.student_id is None and uncertain.status == 'review'
    from backend.media.image_preprocessor import enhance_image_file

    original = next(iter(api_e2e.controls.uploaded_scan_paths.values()))
    original_content = original.read_bytes()
    enhanced = enhance_image_file(original, original.parent / '_enhanced')
    assert enhanced != original and enhanced.is_file()
    assert original.read_bytes() == original_content
    assert enhance_image_file(original, original.parent / '_enhanced') == enhanced
    legacy_enhanced = enhanced.parent / 'prior-enhanced.jpg'
    with Image.open(enhanced) as image:
        image.save(legacy_enhanced, format='JPEG', comment=b'ai-grading-enhancer:v6')
    legacy_content = legacy_enhanced.read_bytes()
    assert enhance_image_file(legacy_enhanced) == legacy_enhanced
    assert legacy_enhanced.read_bytes() == legacy_content
    api_e2e.scan(sid)
    assert client.get(f'/api/sessions/{sid}/scan/preflight').json()['enhance_images'] is False
    plan = client.post(f'/api/sessions/{sid}/grading/plan', json={'grading_mode': 'ai'})
    assert plan.status_code == 200, plan.json()
    assert plan.json()['status'] == 'ready'
    assert plan.json()['counts']['total_score_items'] == 12  # Two students, all six questions.
    assert api_e2e.controls.fake_llm_calls == []


def test_api_five_flow_persists_reviewed_score_in_downloaded_report(
    api_e2e,
    monkeypatch,
) -> None:
    session_id = api_e2e.create_configured_session()
    assert api_e2e.controls.fake_llm_calls == []

    config_response = api_e2e.client.get(f"/api/sessions/{session_id}/config")
    assert config_response.status_code == 200
    config = config_response.json()
    config_questions = config["rubric"]["questions"]
    assert [question["question_id"] for question in config_questions] == [
        "Q1",
        "Q2",
        "Q3",
        "Q4",
        "Q5",
        "Q6",
    ]
    assert [question["max_score"] for question in config_questions] == [
        17,
        17,
        17,
        16,
        16,
        17,
    ]
    assert Path(config["rubric_path"]).is_file()
    assert Path(config["answer_key_path"]).is_file()
    assert api_e2e.db.templates.is_template_ready(session_id) is True
    regions_response = api_e2e.client.get(f"/api/sessions/{session_id}/regions")
    assert regions_response.status_code == 200
    regions = regions_response.json()
    assert regions["total"] == 1
    assert regions["items"][0]["mapped_question_id"] == "Q1"

    scan_job = api_e2e.scan(session_id)
    assert scan_job["result"]["summary"] == {
        "auto_matched": 2,
        "issues": 0,
        "absent_candidates": 0,
        "total_pages": 4,
    }
    assert api_e2e.paper_statuses(session_id) == []

    grading_job = api_e2e.grade(session_id)
    assert grading_job["result"]["state"] == "completed"
    assert grading_job["result"]["summary"]["graded"] == 1
    assert grading_job["result"]["summary"]["failed"] == 1
    assert api_e2e.paper_statuses(session_id) == ["failed", "graded"]
    assert api_e2e.result_scores(session_id) == {"SYN-001": 85.0}

    recovery_job = api_e2e.grade(session_id, failed_only=True)
    assert recovery_job["result"]["state"] == "completed"
    assert recovery_job["result"]["summary"]["graded"] == 1
    assert recovery_job["result"]["summary"]["failed"] == 0
    assert api_e2e.paper_statuses(session_id) == ["graded", "graded"]
    assert api_e2e.result_scores(session_id) == {
        "SYN-001": 85.0,
        "SYN-002": 70.0,
    }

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

    items_response = api_e2e.client.get(
        f"/api/sessions/{session_id}/review/questions/Q1/items"
    )
    assert items_response.status_code == 200
    first = next(
        item
        for item in items_response.json()["items"]
        if item["student_code"] == "SYN-001"
    )
    assert first["score_awarded"] == 12.0
    assert first["max_score"] == 17.0
    assert first["needs_review"] is True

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
    assert store.get_job(report_job["id"]).result["file_path"] == str(export_path)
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
    assert not Path(report_job["result"]["file_path"]).exists()


def original_paper_score_contract__ocr_row(text, x, y, w=250, h=24, confidence=0.95):
    return [[[x, y], [x + w, y], [x + w, y + h], [x, y + h]], text, confidence]


def test_scan_failure_can_be_retried_without_half_published_state(
    api_e2e,
    prepared_session_id,
) -> None:
    # Exercise the frozen batch used by the page, including its saved choice.
    from PIL import Image

    for index, source in enumerate(sorted(api_e2e.paths.exams_dir.glob('SYN-*.png'))):
        with Image.open(source) as image:
            image.putpixel((0, 0), (index, 0, 0))
            image.save(source)
        uploaded = api_e2e.client.post(
            f"/api/sessions/{prepared_session_id}/scan-uploads", content=source.read_bytes(),
            headers={'content-type': 'image/png', 'x-upload-filename': source.name},
        )
        assert uploaded.status_code == 201
    batch = api_e2e.client.get(f"/api/sessions/{prepared_session_id}/grading-workspace").json()["upload_batch"]
    frozen = api_e2e.client.post(
        f"/api/sessions/{prepared_session_id}/scan-uploads/freeze",
        json={"expected_revision": batch["revision"]},
    )
    assert frozen.status_code == 200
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
    assert api_e2e.controls.scan_runner_calls == 1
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
    assert api_e2e.controls.scan_runner_calls == 2
    assert api_e2e.controls.scanner_analyze_calls == 2


def test_partial_grading_uses_completed_semantics_and_failed_only_recovery(
    api_e2e,
    scanned_session_id,
) -> None:
    assert api_e2e.paths.qb_db_path.is_file()
    api_e2e.paths.qb_db_path.resolve().relative_to(api_e2e.paths.data_root.resolve())
    submitted = api_e2e.client.post(
        f"/api/sessions/{scanned_session_id}/grading/run",
        json={"grading_mode": "ai", "enhance_images": False},
    )
    assert submitted.status_code == 202
    assert submitted.json()["payload"]["enhance_images"] is False
    job = api_e2e.poll_job(submitted.json()["id"], "succeeded")
    assert job["result"]["state"] == "completed"
    assert job["result"]["summary"]["graded"] == 1
    assert job["result"]["summary"]["failed"] == 1
    assert api_e2e.paper_statuses(scanned_session_id) == ["failed", "graded"]
    assert api_e2e.result_scores(scanned_session_id) == {"SYN-001": 85.0}
    assert api_e2e.result_review_flags(scanned_session_id) == {
        "SYN-001": True,
    }
    assert api_e2e.result_details(scanned_session_id) == {
        "SYN-001": [
            ("Q1", 12.0),
            ("Q2", 17.0),
            ("Q3", 17.0),
            ("Q4", 17.0),
            ("Q5", 17.0),
            ("Q6", 5.0),
        ]
    }
    successful_result_ids = api_e2e.result_ids(scanned_session_id)

    retried = api_e2e.client.post(
        f"/api/sessions/{scanned_session_id}/grading/run",
        json={"failed_only": True, "enhance_images": False},
    )
    assert retried.status_code == 202
    assert retried.json()["payload"]["enhance_images"] is False
    recovered = api_e2e.poll_job(retried.json()["id"], "succeeded")
    assert recovered["result"]["state"] == "completed"
    assert recovered["result"]["summary"]["graded"] == 1
    assert recovered["result"]["summary"]["failed"] == 0
    assert api_e2e.paper_statuses(scanned_session_id) == ["graded", "graded"]
    assert api_e2e.result_scores(scanned_session_id) == {
        "SYN-001": 85.0,
        "SYN-002": 70.0,
    }
    assert api_e2e.result_ids(scanned_session_id)["SYN-001"] == (
        successful_result_ids["SYN-001"]
    )
    details = api_e2e.result_details(scanned_session_id)
    assert details["SYN-001"] == [
        ("Q1", 12.0),
        ("Q2", 17.0),
        ("Q3", 17.0),
        ("Q4", 17.0),
        ("Q5", 17.0),
        ("Q6", 5.0),
    ]
    assert [question_id for question_id, _score in details["SYN-002"]] == [
        "Q1",
        "Q2",
        "Q3",
        "Q4",
        "Q5",
        "Q6",
    ]
    assert sum(score for _question_id, score in details["SYN-002"]) == 70.0
    assert api_e2e.controls.grading_qbank_paths == [
        api_e2e.paths.qb_db_path,
        api_e2e.paths.qb_db_path,
    ]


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

        assert queued_response.status_code == 200
        assert running_response.status_code == 200
        assert succeeded_response.status_code == 200
        assert queued_response.json()["status"] == "failed"
        assert running_response.json()["status"] == "failed"
        assert succeeded_response.json()["status"] == "succeeded"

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
    from openpyxl import Workbook
    from backend.repositories.students import StudentRecord

    client = api_e2e.client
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
    # single 「3」 total column forces the grade-wide 「whole」 decision;
    # Q4-Q6 are fill-blank single items covered only by the 「4-6」 column.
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
    configured = client.put(f"/api/sessions/{session_id}/config", json=payload)
    assert configured.status_code == 200, configured.json()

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

    # Originals and unscored evidence share this import lifecycle, while the
    # existing final-score assertions continue to guard formal results.
    import fitz
    from types import SimpleNamespace
    from unittest.mock import patch
    from backend.score_import.diagnosis import diagnosis_plan, load_exam, validate_solution, solution_prompt
    from backend.score_import.diagnosis_repository import ImportDiagnosisRepository
    from backend.jobs.import_diagnosis import run_import_diagnosis
    from backend.score_import.evidence import attach_import_diagnoses
    from backend.score_import.parsing import parse_sheet

    long_sheet = parse_sheet('different-system', [
        (1, ['期末考试']), (2, ['学生姓名', '班级', '题号', '得分']),
        (3, ['A', '八年级1班', '第1题', '3']), (4, ['A', '八年级1班', '第2题', '0']),
        (5, ['平均分', '', '', '1.5']),
    ])
    assert len(long_sheet.rows) == 1
    assert {c.question_no for c in long_sheet.columns if c.role == 'question'} == {1, 2}
    multi_header = parse_sheet('different-header', [
        (1, ['姓名', '第14题', '']), (2, ['', '(1)', '(2)']),
        (3, ['A', '3', '4'])], {'header_rows': None})
    assert [c.sub_index for c in multi_header.columns if c.role == 'sub'] == [1, 2]
    mixed_rows = [(1, ['姓名', '科目', '卷别', '1']), (2, ['A', '数学', 'A', '3']), (3, ['A', '英语', 'B', '0'])]
    assert parse_sheet('mixed', mixed_rows).warnings
    selected_sheet = parse_sheet('mixed', mixed_rows, {'filters': {1: '数学', 2: 'A'}})
    assert not selected_sheet.warnings and len(selected_sheet.rows) == 1

    # 统计行（均分/得分率）不进入学生行，供满分推算；标签可带 %，也可
    # 落在题号列之前的非身份列。
    stat_sheet = parse_sheet('stat-rows', [
        (1, ['组号', '姓名', '1(1)', '1(2)']),
        (2, ['1', 'Synthetic Student A', '3', '5']),
        (3, ['班级均分', '', '2.51', '4.11']),
        (4, ['班级得分率%', '', '83.72', '82.2']),
        (5, ['', '年级均分', '2.5', '4.1']),
        (6, ['年级得分率', '', '0.84', '0.82']),
    ])
    assert len(stat_sheet.rows) == 1
    assert stat_sheet.stat_rows['class:mean']['cells'][2] == '2.51'
    assert stat_sheet.stat_rows['class:rate']['percent'] is True
    assert stat_sheet.stat_rows['grade:mean']['cells'][3] == '4.1'
    assert stat_sheet.stat_rows['grade:rate']['percent'] is False

    paper = fitz.open()
    for page_number in range(3):
        page = paper.new_page(width=200, height=200)
        page.insert_text((20, 30), f'SYNTHETIC CARD {page_number + 1}')
    card_bytes = paper.tobytes()
    paper.close()
    card_response = client.post(f'/api/sessions/{session_id}/score-import/cards',
        content=card_bytes, headers={'x-upload-filename': 'SYN-003_Synthetic Student C.pdf'})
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
        ocr_rows[0] = (ocr_rows[0][0], 'SYN-002', .99)
        reused = client.post(f"/api/sessions/{session_id}/score-import/cards/{cards[1]['id']}/proposal").json()
        assert reused['layout_source_id'] == cards[0]['id']
        assert reused['regions'] == first['regions']
        assert reused['student_id'] == student_c_id  # Printed/handwritten OCR does not replace filename ownership.
        # Equal dimensions do not make the back side the same layout.
        ocr_rows[1] = (ocr_rows[1][0], '5. synthetic', .99)
        ocr_rows[2] = (ocr_rows[2][0], '6. synthetic', .99)
        other = client.post(f"/api/sessions/{session_id}/score-import/cards/{cards[2]['id']}/proposal").json()
        assert other['layout_source_id'] is None
        assert [r['question_id'] for r in other['regions']] == ['Q5', 'Q6']
        ocr_rows[0] = (ocr_rows[0][0], 'SYN-001 Synthetic Student B', .99)
        ambiguous = client.post(f"/api/sessions/{session_id}/score-import/cards/{cards[2]['id']}/proposal").json()
        assert ambiguous['student_id'] == student_c_id
    from backend.score_import.cards import filename_metadata, propose_page
    roster = api_e2e.db.students.list_students()
    assert filename_metadata({'filename': 'folder/01_Synthetic Student B（2）.png'}, roster) == {
        'card_side': 'back', 'filename_student_id': student_ids['SYN-002']}
    assert filename_metadata({'filename': 'SYN-001_Synthetic Student B(1).png'}, roster)['filename_student_id'] is None
    named_source = {**cards[0], 'filename': 'Synthetic Student C(1).png'}
    named_target = {**cards[1], 'filename': 'Synthetic Student B(1).png', 'page_number': 1}
    with patch('backend.document_parsing.local_ocr.get_local_ocr', side_effect=AssertionError('same side needs no OCR')):
        named = propose_page(named_target, {'questions': [{'question_id': q} for q in ('Q3', 'Q4')]}, roster, api_e2e.paths.data_root, layouts=[named_source])
    assert named['student_id'] == student_ids['SYN-002'] and named['layout_source_id'] == named_source['id']
    assert named['regions'] == first['regions']
    # Whole-page OCR reads the last clear label "13." as "3". A compact
    # frame read must repair that label before this layout is shared.
    import cv2
    import numpy as np
    from backend.score_import.card_regions import propose_card_frames
    card_pixels = np.full((350, 1200, 3), 255, dtype=np.uint8)
    cv2.rectangle(card_pixels, (40, 100), (540, 170), (0, 0, 0), 2)
    full_labels = [('9.', .99), ('10.', .99), ('12.', .99), ('3', .624)]
    frame_labels = [('9.', 1.), ('10.', 1.), ('12.', 1.), ('13.', 1.)]
    detected = propose_card_frames(card_pixels, {'questions': [
        {'question_id': f'Q{n}', 'question_type': 'choice' if n == 3 else 'fill_blank'}
        for n in (3, 9, 10, 11, 12, 13)]}, ocr_engine=lambda pixels: [
            ([[x, y], [x+30, y], [x+30, y+20], [x, y+20]], text, confidence)
            for x, (text, confidence) in zip(
                (55, 150, 350, 450) if pixels.shape[1] == 1200 else (15, 110, 310, 410),
                full_labels if pixels.shape[1] == 1200 else frame_labels)
            for y in (120 if pixels.shape[1] == 1200 else 20,)
        ])
    assert [region['question_id'] for region in detected] == ['Q9', 'Q10', 'Q11', 'Q12', 'Q13']
    assert len({tuple(region[key] for key in ('x', 'y', 'w', 'h')) for region in detected}) == 1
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
    calls = []
    def recognize_import(task, images, _client):
        calls.append(task['question_id'])
        assert images
        if task['question_id'] == 'Q3':
            assert 'max_score' not in solution_prompt(task)
            return validate_solution({'answer_state': 'clear', 'recognized_answer': 'synthetic work',
                'points': [{'evidence_point_id': 'Q3:P1', 'state': 'not_met', 'error_kind': 'independent',
                            'evidence': 'visible incorrect expression', 'page': 1, 'bbox': [1, 1, 20, 20]}]}, task)
        correct = task['question_id'] != 'Q6'
        return {'points': [], 'recognized_answer': 'synthetic', 'answer_state': 'clear',
                'is_correct': correct, 'is_wrong': not correct, 'needs_review': False,
                'check_score': 16.0 if correct else 0.0}
    with patch('backend.score_import.diagnosis.load_exam', return_value=frozen), \
         patch('backend.jobs.import_diagnosis.load_exam', return_value=frozen), \
         patch('backend.jobs.import_diagnosis.recognize', side_effect=recognize_import):
        scope = diagnosis_plan(api_e2e.db, session_id, api_e2e.paths.data_root, api_e2e.paths.upload_config_dir)
        assert scope['request_count'] == 4
        context = SimpleNamespace(job_id=10001, payload={'session_id': session_id, 'confirmed': True,
            'fingerprint': scope['fingerprint'], 'request_limit': 4},
            raise_if_cancelled=lambda: None, report=lambda *args: None)
        outcome = run_import_diagnosis(context=context, db_path=api_e2e.db.db_path,
            data_root=api_e2e.paths.data_root, upload_config_dir=api_e2e.paths.upload_config_dir,
            solution_client_factory=object, objective_client_factory=object)
        assert outcome['completed'] == 4 and outcome['failed'] == 0
        assert diagnosis_plan(api_e2e.db, session_id, api_e2e.paths.data_root, api_e2e.paths.upload_config_dir)['request_count'] == 0
    assert len(calls) == 4
    diagnoses = repository.list(session_id)
    group_check = next(c for c in diagnoses['checks'] if c['scope_id'] == 'G4-6')
    assert (group_check['official_score'], group_check['check_score'], group_check['difference']) == (30, 32, 2)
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
    from backend.score_import.evidence import projected_observations
    projected = SimpleNamespace(evidence_points={'P1': {}, 'P2': {}},
        steps=[{'evidence_point_ids': ['P1']}], is_single_result=False,
        tags={'knowledge_point': ['target']}, point_links={pid: [{'role': 'direct',
            'resolution_status': 'resolved', 'stable_key': 'target', 'weight': 1}] for pid in ['P1', 'P2']})
    row = {'import_diagnosis_usable': True, 'import_diagnosis': {'points': [
        {'evidence_point_id': 'P1', 'state': 'not_met', 'error_kind': 'independent'},
        {'evidence_point_id': 'P2', 'state': 'met', 'error_kind': 'none'}]}}
    assert [p['point_id'] for p in projected_observations(projected, row)] == ['P1']
    row['import_diagnosis']['points'][0]['error_kind'] = 'carried'
    assert projected_observations(projected, row) == []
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
    interrupted = api_e2e.manager.store.create_job('import_diagnosis', {'session_id': session_id})
    repository.prepare(session_id, student_c_id, 'Q6', 'fill_blank', q6_after['source_revision'],
        q6_after['source'], q6_after['criteria'], retry=True)
    assert repository.claim(session_id, student_c_id, 'Q6', interrupted.id)
    active_page = repository.pages(session_id)[0]
    during_request = client.put(f"/api/sessions/{session_id}/score-import/cards/{active_page['id']}", json={
        'revision': active_page['revision'], 'student_id': student_c_id, 'regions': active_page['regions']})
    assert during_request.status_code == 409
    api_e2e.manager.store.fail_interrupted_jobs()
    recovered = next(r for r in repository.list(session_id)['items'] if r['question_id'] == 'Q6')
    assert recovered['state'] == 'unknown_result' and not recovered['usable']
    assert recovered['teacher'] == q6_after['teacher']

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
    from backend.score_import.source_scores import normalize_import_score_state, prepare_import_criteria
    from backend.config_workspace.publish import publish_generated_config
    # 旧单题重分析会丢失来源标记；同一旧导入中明确标注的零满分仍保留。
    legacy_retry = json.loads(json.dumps(missing_rubric))
    legacy_retry['questions'][0].pop('import_max_source')
    legacy_retry['questions'][0].pop('import_parts_unassigned')
    legacy_retry['questions'].append({
        'question_id': 'Q2', 'question_type': 'choice', 'max_score': 0.0,
        'import_max_source': 'original', 'parts': [{
            'part_id': 'Q2', 'part_score': 0.0, 'steps': [{'step_score': 0.0}]}]})
    normalize_import_score_state(legacy_retry)
    assert legacy_retry['questions'][0]['max_score'] is None
    assert all(part['part_score'] is None for part in legacy_retry['questions'][0]['parts'])
    assert legacy_retry['questions'][1]['max_score'] == 0.0
    assert legacy_retry['questions'][1]['parts'][0]['steps'][0]['step_score'] == 0.0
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
    from backend.config_generation.targeted import merge_targeted_regeneration
    regenerated = json.loads(json.dumps(source_payload))
    regenerated['rubric']['questions'][0]['max_score'] = 20.0
    for part in regenerated['rubric']['questions'][0]['parts']:
        part['part_score'] = 10.0
        part['steps'][0]['step_score'] = 10.0
    retried = merge_targeted_regeneration(existing_payload=source_payload,
        regenerated_structure=regenerated, targeted_question_ids=['Q1'])
    assert retried['rubric']['total_score'] is None
    assert retried['rubric']['questions'][0]['max_score'] is None
    assert all(part['part_score'] is None and all(step['step_score'] is None for step in part['steps'])
               for part in retried['rubric']['questions'][0]['parts'])
    assert retried['answer_key']['questions'][0]['max_score'] is None
    # 整题满分明确、小问未赋分时，合并沿用整题满分；明确的 0 不等于未知。
    from backend.score_import.writer import apply_import_structure
    from backend.config_workspace.editor import validate_config_editor_candidate
    marked = json.loads(json.dumps(source_payload))
    marked['rubric']['questions'][0].update(max_score=8.0, import_max_source='original')
    marked['answer_key']['questions'][0]['max_score'] = 8.0
    marked['rubric']['total_score'] = 8.0
    whole_marked = apply_import_structure(marked, collapses=['Q1'], item_max={})
    validate_config_editor_candidate(whole_marked)
    assert whole_marked['rubric']['total_score'] == 8.0
    zero_marked = json.loads(json.dumps(marked))
    zero_marked['rubric']['questions'][0]['max_score'] = 0.0
    zero_marked['answer_key']['questions'][0]['max_score'] = 0.0
    zero_marked['rubric']['total_score'] = 0.0
    assert zero_marked['rubric']['questions'][0]['max_score'] == 0.0
    whole_zero = apply_import_structure(zero_marked, collapses=['Q1'], item_max={})
    validate_config_editor_candidate(whole_zero)
    assert whole_zero['rubric']['total_score'] == 0.0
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

    # (a) 均分÷得分率推算：2.51/83.72→3、4.11/82.2→5，合计与原卷大题分一致。
    stats_upload_id, stats_plan = missing_preview(
        build_missing_workbook(stats=True), 'missing-stats.xlsx')
    assert [i for i in stats_plan['issues'] if i['level'] == 'block'] == []
    stats_q1 = stats_plan['questions'][0]
    assert stats_q1['choice'] == 'parts'
    assert [item['max_source'] for item in stats_q1['items']] == ['sheet_rate', 'sheet_rate']
    assert [item['max_score'] for item in stats_q1['items']] == [3.0, 5.0]
    assert stats_plan['section_checks'] == [
        {'label': '三、解答题', 'total': 8.0, 'sum': 8.0, 'status': 'ok'}]

    # (b) 无统计行时表中最高分与原卷大题合计相符才采用，不符阻断。
    _match_id, match_plan = missing_preview(
        build_missing_workbook(stats=False), 'missing-match.xlsx')
    match_items = match_plan['questions'][0]['items']
    assert [item['max_source'] for item in match_items] == ['sheet_max', 'sheet_max']
    assert [item['max_score'] for item in match_items] == [3.0, 5.0]
    _short_id, short_plan = missing_preview(
        build_missing_workbook(stats=False, scores=((3, 4), (2, 4))), 'missing-short.xlsx')
    short_blocks = [i for i in short_plan['issues'] if i['level'] == 'block']
    assert [i['code'] for i in short_blocks] == ['section_total_mismatch']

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
    assert client.delete(f'/api/sessions/{missing_session}/score-import/uploads/{_short_id}').status_code == 200
    assert client.delete(f'/api/sessions/{missing_session}/score-import/uploads/{_short_id}').status_code == 200
    remaining = client.get(f'/api/sessions/{missing_session}/score-import').json()['uploads']
    assert _short_id not in {u['upload_id'] for u in remaining}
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

    # 原卷未标注分值的多小问题按整题导入时，推算满分必须能发布并保存最终分。
    whole_created = client.post('/api/sessions', json={
        'name': 'Synthetic Missing Max Whole Exam', 'kind': 'zhixue_import',
        'exam_date': '2026-07-01',
        'rubric_path': str(missing_rubric_path), 'answer_key_path': str(missing_answer_path)})
    assert whole_created.status_code == 201, whole_created.json()
    whole_session = int(whole_created.json()['id'])
    whole_upload = client.post(
        f'/api/sessions/{whole_session}/score-import/uploads',
        content=build_missing_workbook(stats='parent', scores=((3, 5), (0, 0))),
        headers={'x-upload-filename': 'missing-max-whole.xlsx'})
    assert whole_upload.status_code == 201, whole_upload.json()
    whole_request = {
        'upload_ids': [whole_upload.json()['upload_id']],
        'part_choices': {'Q1': 'whole'},
    }
    whole_preview = client.post(
        f'/api/sessions/{whole_session}/score-import/preview', json=whole_request)
    assert whole_preview.status_code == 200, whole_preview.json()
    whole_plan = whole_preview.json()
    assert [i for i in whole_plan['issues'] if i['level'] == 'block'] == []
    assert whole_plan['questions'][0]['choice'] == 'whole'
    assert whole_plan['questions'][0]['items'][0]['max_score'] == 8.0
    whole_confirmed = client.post(
        f'/api/sessions/{whole_session}/score-import/confirm',
        json={**whole_request, 'preview_revision': whole_plan['preview_revision']})
    assert whole_confirmed.status_code == 200, whole_confirmed.json()
    assert api_e2e.result_scores(whole_session) == {'SYN-001': 8.0, 'SYN-002': 0.0}
    assert api_e2e.result_details(whole_session) == {
        'SYN-001': [('Q1', 8.0)], 'SYN-002': [('Q1', 0.0)]}
    whole_rubric = json.loads(Path(
        api_e2e.db.sessions.get_grading_session(whole_session)['rubric_path']
    ).read_text(encoding='utf-8'))
    assert whole_rubric['total_score'] == 8.0
    assert whole_rubric['questions'][0]['max_score'] == 8.0
    assert len(whole_rubric['questions'][0]['parts']) == 1
    whole_part = whole_rubric['questions'][0]['parts'][0]
    assert whole_part['part_score'] == 8.0
    assert sum(step['step_score'] for step in whole_part['steps']) == 8.0
    assert whole_confirmed.json()['absent_students'] == 1
    assert api_e2e.controls.fake_llm_calls == []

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

    # 旧版 PNG 兼容：真实导入已保存为 JPEG，在此显式构造旧页面，验证归档别名读图、
    # 诊断阻止、最终分锁与模型计数不变，恢复后精确还原。
    from backend.files.page_archive import page_archive_revision, resolve_archived_page_path, restore_archived_pages
    bound_pages = [page for page in repository.pages(session_id) if page['student_id']]
    assert bound_pages
    with api_e2e.db._connect() as connection:
        connection.execute("UPDATE import_answer_diagnostics SET state='confirmed'"
                           " WHERE session_id=? AND state='unknown_result'", (session_id,))
        for page in bound_pages:
            page['image_path'] = Path(page['image_path']).with_suffix('.png').as_posix()
            connection.execute(
                'UPDATE import_answer_pages SET image_path=? WHERE id=? AND session_id=?',
                (page['image_path'], page['id'], session_id))
    import os
    from PIL import ImageFilter
    page_files = {page['id']: api_e2e.paths.data_root / page['image_path'] for page in bound_pages}
    for index, path in enumerate(page_files.values()):
        Image.frombytes('RGB', (400, 600), os.urandom(400 * 600 * 3)).filter(
            ImageFilter.GaussianBlur(1.5)).save(path)
    originals_bytes = {page_id: path.read_bytes() for page_id, path in page_files.items()}
    mtimes = {page_id: path.stat().st_mtime_ns for page_id, path in page_files.items()}
    backups_dir = api_e2e.paths.data_root / 'backups'
    backups_dir.mkdir(parents=True, exist_ok=True)
    archive_backup = backups_dir / 'backup_20260702_000000_manual.zip'
    import zipfile
    with zipfile.ZipFile(archive_backup, 'w') as bundle:
        for page in bound_pages:
            bundle.writestr('user_data/' + page['image_path'], (api_e2e.paths.data_root / page['image_path']).read_bytes())
    prepared = client.post(f'/api/sessions/{session_id}/originals/archive/prepare',
                           json={'backup_filename': archive_backup.name})
    assert prepared.status_code == 200, prepared.json()
    preview = prepared.json()
    assert preview['state'] == 'prepared' and preview['page_count'] == len(bound_pages), preview
    applied = client.post(f'/api/sessions/{session_id}/originals/archive/apply',
                          json={'expected_revision': preview['revision'], 'confirmation_phrase': '确认压缩'})
    assert applied.status_code == 200, applied.json()
    assert applied.json()['state'] == 'archived'
    assert all(not path.exists() for path in page_files.values())

    image_response = client.get(f'/api/sessions/{session_id}/score-import/cards/{bound_pages[0]["id"]}/image')
    assert image_response.status_code == 200
    assert image_response.headers['content-type'] == 'image/jpeg'
    listed = {page['id']: page for page in repository.pages(session_id)}
    assert all(listed[page['id']]['student_id'] == page['student_id'] and listed[page['id']]['regions'] == page['regions']
               and listed[page['id']]['revision'] == page['revision'] for page in bound_pages)
    plan = diagnosis_plan(api_e2e.db, session_id, api_e2e.paths.data_root, api_e2e.paths.upload_config_dir)
    assert all('压缩' in item['reason'] for item in plan['blocked'])
    assert api_e2e.result_scores(session_id) == saved_scores
    assert api_e2e.controls.fake_llm_calls == []
    with api_e2e.db._connect() as connection:
        assert [tuple(row) for row in connection.execute(
            'SELECT * FROM teacher_score_locks WHERE session_id=? ORDER BY id', (session_id,))] == saved_locks

    restored = client.post(f'/api/sessions/{session_id}/originals/archive/restore',
        json={'expected_revision': page_archive_revision(api_e2e.db, session_id, data_root=api_e2e.paths.data_root),
              'confirmation_phrase': '确认恢复原图'})
    assert restored.status_code == 200, restored.json()
    assert all(path.is_file() and path.read_bytes() == originals_bytes[page_id]
               and path.stat().st_mtime_ns == mtimes[page_id]
               for page_id, path in page_files.items())
    assert restore_archived_pages(api_e2e.paths.data_root, session_id) == 0
    assert not list(api_e2e.paths.data_root.glob('exams/**/*.archive*.jpg'))
