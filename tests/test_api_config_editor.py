from __future__ import annotations
import json
import copy
from dataclasses import replace
from pathlib import Path
import pytest
from fastapi.testclient import TestClient
from backend.api.app import create_app
from backend.api.dependencies import get_grading_db, get_job_manager, get_upload_config_dir
from backend.jobs.manager import JobManager
from backend.jobs.store import JobStore
from backend.repositories.db_manager import DBManager
from backend.repositories.grading_database import open_grading_repositories


from backend.api.dependencies import get_config_source_service
from backend.config_workspace.sources import ConfigSourceService


def _payload() -> dict:
    rubric_questions = []
    answer_questions = []
    for index, score in enumerate((17, 17, 17, 17, 17, 15), start=1):
        qid = f"Q{index}"
        pid = f"{qid}-P1"
        rubric_questions.append(
            {
                "question_id": qid,
                "question_type": "comprehensive",
                "max_score": score,
                "knowledge_id": f"K{index}",
                "parts": [
                    {
                        "part_id": pid,
                        "part_score": score,
                        "steps": [
                            {
                                "step_id": f"{pid}-S1",
                                "step_score": score,
                                "core_goal": "reason correctly",
                                "required_elements": ["reasoning"],
                                "allow_alternative_methods": True,
                            }
                        ],
                    }
                ],
            }
        )
        answer_questions.append(
            {
                "question_id": qid,
                "canonical_answer": f"Answer {index}",
                "accepted_forms": [f"Answer {index}"],
                "method_variants": [],
                "parts": [
                    {
                        "part_id": pid,
                        "answer": f"Answer {index}",
                        "analysis": "analysis",
                        "step_milestones": ["reasoning"],
                    }
                ],
            }
        )
    return {
        "rubric": {
            "exam_title": "Editor exam",
            "total_score": 100,
            "questions": rubric_questions,
        },
        "answer_key": {"questions": answer_questions},
        "meta": {"warnings": []},
    }


def _write_config(tmp_path: Path, db: DBManager, payload: dict | None = None) -> int:
    value = payload or _payload()
    root = tmp_path / "initial"
    root.mkdir(exist_ok=True)
    rubric = root / "rubric.json"
    answer = root / "answer.json"
    rubric.write_text(json.dumps(value["rubric"], ensure_ascii=False), encoding="utf-8")
    answer.write_text(
        json.dumps(value["answer_key"], ensure_ascii=False), encoding="utf-8"
    )
    return db.sessions.create_grading_session("Editor exam", str(rubric), str(answer))


@pytest.mark.parametrize(
    'q14_total,choice_score', [(48, 3), (68, 3), (148, 3.5), (48, -1)]
)
def test_teacher_scores_save_exactly_with_advisories_and_structure_command(
    editor_env, q14_total, choice_score
) -> None:
    client, db, _manager, tmp_path = editor_env
    payload = _payload()
    question_template = payload["rubric"]["questions"][0]
    answer_template = payload["answer_key"]["questions"][0]
    payload["rubric"]["questions"] = []
    payload["answer_key"]["questions"] = []
    requested: dict[str, list[list[float]]] = {}
    for number in [*range(1, 13), 14, 17]:
        qid = f"Q{number}"
        if number <= 6:
            scores = [[choice_score if number != 2 else 3]]
        elif number <= 11:
            scores = [[3]]
        elif number == 12:
            scores = [[1, 2] for _ in range(4)]
        elif number == 14:
            scores = [[q14_total / 16] * 2 for _ in range(8)]
            scores[3] = [q14_total / 24] * 3
        else:
            scores = [[2, 2, 2, 1]]
        requested[qid] = scores
        question = copy.deepcopy(question_template)
        answer = copy.deepcopy(answer_template)
        question.update(
            question_id=qid,
            question_type="choice"
            if number <= 6
            else "fill_blank"
            if number <= 11
            else "calculation",
        )
        answer["question_id"] = qid
        question["parts"] = []
        answer["parts"] = []
        for index, step_scores in enumerate(scores, 1):
            pid = qid if len(scores) == 1 else f"{qid}(P{index})"
            part = copy.deepcopy(question_template["parts"][0])
            part.update(
                part_id=pid,
                part_score=len(step_scores),
                steps=[
                    {
                        **copy.deepcopy(part["steps"][0]),
                        "step_id": f"S{step_index}",
                        "step_score": 1,
                    }
                    for step_index in range(1, len(step_scores) + 1)
                ],
            )
            question["parts"].append(part)
            answer["parts"].append(
                {**copy.deepcopy(answer_template["parts"][0]), "part_id": pid}
            )
        question["max_score"] = sum(part["part_score"] for part in question["parts"])
        payload["rubric"]["questions"].append(question)
        payload["answer_key"]["questions"].append(answer)
    session_id = _write_config(tmp_path, db, payload)
    url = f"/api/sessions/{session_id}/config/editor"
    first = client.get(url).json()
    desired = {
        qid: [score for part in parts for score in part]
        for qid, parts in requested.items()
    }
    edits = []
    for qid, scores in desired.items():
        rows = [row for row in first["rows"] if row["question_id"] == qid]
        edits.extend(
            {"row_id": row["row_id"], "score": score}
            for row, score in zip(rows, scores, strict=True)
        )
    # The existing browser can queue its unchanged structure to clear a stale
    # validation response, while retaining all its unsaved score edits.
    command = {
        "kind": "replace_question_structure",
        "question_id": "Q14",
        "parts": [
            {
                "part_id": f"Q14(P{index})",
                "steps": [
                    {
                        "step_id": f"S{step_index}",
                        "score": score,
                        "core_goal": "reason correctly",
                    }
                    for step_index, score in enumerate(scores, 1)
                ],
            }
            for index, scores in enumerate(requested["Q14"], 1)
        ],
    }
    saved = client.put(
        url, json={"revision": first["revision"], "edits": edits, "commands": [command]}
    )
    assert saved.status_code == 200, saved.json()
    reopened = client.get(url).json()
    assert reopened["total_score"] == pytest.approx(
        sum(sum(scores) for scores in desired.values())
    )
    for qid, scores in desired.items():
        assert [
            row["score"] for row in reopened["rows"] if row["question_id"] == qid
        ] == pytest.approx(scores)
    assert reopened["issues"] and all(
        issue["severity"] == "warning" for issue in reopened["issues"]
    )


@pytest.fixture
def editor_env(tmp_path: Path):
    db = open_grading_repositories(tmp_path / "databases" / "grading.db")
    db.initialize()
    manager = JobManager(
        JobStore(tmp_path / "databases" / "grading.db"),
        max_workers=1,
        interrupted_input_root=tmp_path / "uploaded",
    )
    manager.register(
        "config_generation",
        lambda context: {
            "session_id": context.payload["session_id"],
            "outcome": "complete",
        },
    )
    app = create_app()
    app.dependency_overrides[get_grading_db] = lambda: db
    app.dependency_overrides[get_job_manager] = lambda: manager
    app.dependency_overrides[get_upload_config_dir] = lambda: tmp_path / "uploaded"
    with TestClient(app) as client:
        yield client, db, manager, tmp_path
    manager.shutdown()


def _assert_safe_editor(body: dict, tmp_path: Path) -> None:
    assert not any("path" in str(key).casefold() for key in body)
    assert str(tmp_path) not in json.dumps(body, ensure_ascii=False)
    assert body["revision"]


def test_put_saves_once_preserves_source_and_rejects_stale_revision(editor_env) -> None:
    client, db, _manager, tmp_path = editor_env
    session_id = _write_config(tmp_path, db)
    db.sessions.bind_grading_session_source(
        session_id,
        source_paper_path="papers/original.docx",
        source_paper_sha256="c" * 64,
    )
    first = client.get(f"/api/sessions/{session_id}/config/editor").json()
    row = first["rows"][0]

    saved = client.put(
        f"/api/sessions/{session_id}/config/editor",
        json={
            "revision": first["revision"],
            "edits": [{
                "row_id": row["row_id"],
                "standard_answer": "Teacher answer",
                "core_goal": "edited scoring target",
                "equivalent_rules": ["alternative method"],
            }],
            "commands": [],
        },
    )
    assert saved.status_code == 200
    body = saved.json()
    assert body["revision"] != first["revision"]
    assert body["save_result"]["config_saved"] is True
    saved_row = next(
        item for item in body["rows"] if item["question_id"] == "Q1"
    )
    assert saved_row["core_goal"] == "edited scoring target"
    assert saved_row["equivalent_rules"] == ["alternative method"]
    current = db.sessions.get_grading_session(session_id)
    assert current["source_paper_path"] == "papers/original.docx"
    assert current["source_paper_sha256"] == "c" * 64
    stored_rubric = json.loads(Path(current["rubric_path"]).read_text(encoding="utf-8"))
    stored_answer_key = json.loads(
        Path(current["answer_key_path"]).read_text(encoding="utf-8")
    )
    assert [question["question_id"] for question in stored_rubric["questions"]] == [
        f"Q{index}" for index in range(1, 7)
    ]
    assert [
        question["parts"][0]["part_id"] for question in stored_rubric["questions"]
    ] == [f"Q{index}" for index in range(1, 7)]
    stored_step = stored_rubric["questions"][0]["parts"][0]["steps"][0]
    assert stored_step["core_goal"] == "edited scoring target"
    assert stored_step["equivalent_rules"] == ["alternative method"]
    assert [
        question["parts"][0]["part_id"] for question in stored_answer_key["questions"]
    ] == [f"Q{index}" for index in range(1, 7)]
    _assert_safe_editor(body, tmp_path)

    stale = client.put(
        f"/api/sessions/{session_id}/config/editor",
        json={"revision": first["revision"], "edits": [], "commands": []},
    )
    assert stale.status_code == 409
    assert stale.json()["error"]["code"] == "config_revision_conflict"

    # 同一考试配置流程：试卷和答案分两个 PDF 上传时，请求正文按
    # x-answer-size 拆成试卷与答案两段，来源元数据只计试卷部分。
    import hashlib

    import fitz

    def _pdf_bytes(rows: list[tuple[tuple[float, float], str]]) -> bytes:
        document = fitz.open()
        page = document.new_page()
        page.insert_font(fontname="china-s")
        for point, text in rows:
            page.insert_text(point, text, fontname="china-s", fontsize=11)
        output = document.tobytes()
        document.close()
        return output

    paper_bytes = _pdf_bytes([
        ((72, 72), "1. What is 1+1? A.1 B.2"),
        ((72, 100), "2. What is 2+2? A.3 B.4"),
        ((72, 128), "3. Compute 3+3."),
        ((72, 156), "4. Prove that x=x."),
    ])
    answer_bytes = _pdf_bytes([
        ((72, 60), "八年级数学参考答案及评分标准"),
        ((72, 100), "题号"), ((132, 100), "1"), ((172, 100), "2"), ((212, 100), "3"),
        ((72, 130), "答案"), ((132, 130), "A"), ((172, 130), "B"), ((212, 130), "6"),
        ((72, 180), "4. 解：由题意得。"),
    ])

    # 旧版清单没有答案文件名，单文件上传保持原有加载行为。
    paper_only = client.post(
        f"/api/sessions/{session_id}/config/sources",
        content=paper_bytes,
        headers={"x-upload-filename": "paper.pdf"},
    )
    assert paper_only.status_code == 201
    assert paper_only.json()["answer_filename"] is None
    single_dir = (
        tmp_path / "uploaded" / "config_sources" / f"session-{session_id}"
        / paper_only.json()["source_id"]
    )
    old_manifest = json.loads((single_dir / "manifest.json").read_text(encoding="utf-8"))
    assert "answer_safe_filename" not in old_manifest
    service = ConfigSourceService(tmp_path / "uploaded")
    assert service.load_active_public(session_id=session_id)["source_revision"] == (
        paper_only.json()["source_revision"]
    )

    uploaded = client.post(
        f"/api/sessions/{session_id}/config/sources",
        content=paper_bytes + answer_bytes,
        headers={
            "x-upload-filename": "paper.pdf",
            "x-answer-filename": "answer.pdf",
            "x-answer-size": str(len(answer_bytes)),
        },
    )
    assert uploaded.status_code == 201
    body = uploaded.json()
    assert body["answer_filename"] == "answer.pdf"
    assert body["size_bytes"] == len(paper_bytes)
    assert body["sha256_prefix"] == hashlib.sha256(paper_bytes).hexdigest()[:12]
    assert {item["question_id"] for item in body["questions"]} == {
        "Q1", "Q2", "Q3", "Q4",
    }
    assert all(item["has_answer_asset"] for item in body["questions"])

    source_dir = (
        tmp_path / "uploaded" / "config_sources" / f"session-{session_id}"
        / body["source_id"]
    )
    manifest = json.loads((source_dir / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["answer_safe_filename"] == "answer.pdf"
    assert all(item["answer"] for item in manifest["asset_files"].values())
    # 表格题号（1-3）共用同一张答案表裁图。
    table_crops = {
        qid: (source_dir / entry["answer"]).read_bytes()
        for qid, entry in manifest["asset_files"].items()
    }
    assert table_crops["Q1"] == table_crops["Q2"] == table_crops["Q3"]

    # 清单重读保持修订号不变，快照仍带答案文件名。
    reloaded = service.load_active_public(session_id=session_id)
    assert reloaded["source_revision"] == body["source_revision"]
    assert reloaded["answer_filename"] == "answer.pdf"

    unmatched_answer = _pdf_bytes([
        ((72, 60), "参考答案"),
        ((72, 100), "9. A"),
        ((72, 130), "10. B"),
    ])
    rejected = client.post(
        f"/api/sessions/{session_id}/config/sources",
        content=paper_bytes + unmatched_answer,
        headers={
            "x-upload-filename": "paper.pdf",
            "x-answer-filename": "other.pdf",
            "x-answer-size": str(len(unmatched_answer)),
        },
    )
    assert rejected.status_code == 422
    assert "答案" in rejected.json()["error"]["message"]
    assert rejected.json()["error"]["details"]["reason"] == "answer_unmatched"
    assert service.load_active_public(session_id=session_id)["source_revision"] == (
        body["source_revision"]
    )

    # 试卷自带的空白答题表（题号/答案两栏、无答案区标题）不能被当成答案裁图。
    blank_grid_paper = _pdf_bytes([
        ((72, 60), "1. What is 1+1? A.1 B.2"),
        ((72, 90), "2. What is 2+2? A.3 B.4"),
        ((72, 120), "3. Compute 3+3."),
        ((72, 200), "题号"), ((132, 200), "1"), ((172, 200), "2"), ((212, 200), "3"),
        ((72, 230), "答案"),
    ])
    grid_only = client.post(
        f"/api/sessions/{session_id}/config/sources",
        content=blank_grid_paper,
        headers={"x-upload-filename": "grid.pdf"},
    )
    assert grid_only.status_code == 201
    assert {item["question_id"] for item in grid_only.json()["questions"]} == {
        "Q1", "Q2", "Q3",
    }
    assert all(
        not item["has_answer_asset"] for item in grid_only.json()["questions"]
    )

    # Separate Word answers use the same ingestion source and survive reload.
    from io import BytesIO
    from docx import Document
    from PIL import Image

    # A Word drawing reused in both the stem and answer must survive upload,
    # reopening, and both public image previews without a role collision.
    picture = BytesIO()
    Image.new("RGB", (32, 32), "white").save(picture, format="PNG")
    illustrated = Document()
    title = illustrated.add_paragraph("数学测试试卷")
    placeholder = BytesIO()
    Image.new("RGB", (36, 35), (255, 255, 254)).save(placeholder, format="PNG")
    title.add_run().add_picture(BytesIO(placeholder.getvalue()))
    illustrated.add_paragraph("1. 看图计算。")
    illustrated.add_picture(BytesIO(picture.getvalue()))
    illustrated.add_paragraph("参考答案")
    illustrated.add_paragraph("1. 【答案】2")
    illustrated.add_picture(BytesIO(picture.getvalue()))
    illustrated.add_paragraph("【解析】根据图形可得。")
    combined = BytesIO()
    illustrated.save(combined)
    shared_image = client.post(f"/api/sessions/{session_id}/config/sources",
        content=combined.getvalue(), headers={"x-upload-filename": "shared-image.docx"})
    assert shared_image.status_code == 201, shared_image.json()
    reopened_image = client.get(f"/api/sessions/{session_id}/config/sources/active")
    assert reopened_image.status_code == 200
    assert reopened_image.json() == shared_image.json()
    image_question = reopened_image.json()["questions"][0]
    assert reopened_image.json()["ambiguous_assets"] == []
    assert not image_question["parse_warnings"]
    assert image_question["has_question_asset"] and image_question["has_answer_asset"]
    image_url = f"/api/sessions/{session_id}/config/sources/{shared_image.json()['source_id']}/questions/Q1/assets"
    stem_image = client.get(f"{image_url}/question")
    answer_image = client.get(f"{image_url}/answer")
    assert stem_image.status_code == answer_image.status_code == 200
    assert stem_image.content == answer_image.content == picture.getvalue()

    def word_bytes(lines, table=None):
        document = Document()
        for line in lines:
            document.add_paragraph(line)
        if table:
            grid = document.add_table(rows=len(table), cols=len(table[0]))
            for row, values in zip(grid.rows, table):
                for cell, value in zip(row.cells, values):
                    cell.text = value
        buffer = BytesIO()
        document.save(buffer)
        return buffer.getvalue()
    inline_choices = client.post(f"/api/sessions/{session_id}/config/sources",
        content=word_bytes([
            "1. What is 1+1? A.1 B.2 C.3 D.4", "【答案】B", "【解析】故选B。",
            "第2题 What is 2+2? A.4 B.3 C.2 D.1", "【答案】A", "【解析】故选A。",
            "3. What is 1+1? A.1 B.2 C.3 D.4", "【答案】B", "【解析】故选A。",
            "4. What is 2+2? A.4 B.3 C.2 D.1",
            "5. What is 1+1? A.1 B.2 C.3 D.4",
            "6. What is 1+1? A.1 B.2 C.3 D.4",
            "参考答案",
        ], table=[["题号", "4", "5"], ["答案", "A", "B"]]), headers={"x-upload-filename": "inline-choices.docx"})
    assert inline_choices.status_code == 201, inline_choices.json()
    inline_reopened = client.get(f"/api/sessions/{session_id}/config/sources/active").json()
    assert [q["answer_preview"] for q in inline_reopened["questions"]] == [
        "答案 B", "答案 A", "B", "答案 A", "答案 B", "",
    ]
    assert [q["local_answer_trusted"] for q in inline_reopened["questions"]] == [True, True, False, True, True, False]
    assert inline_reopened["questions"][2]["needs_review"] is True
    assert any("Q3 同题答案不一致" in message for message in inline_reopened["questions"][2]["parse_warnings"])
    assert inline_reopened["questions"][5]["answer_present"] is False
    assert inline_reopened == inline_choices.json()

    word_paper = word_bytes(['1. What is 1+1? A.1 B.2', '2. What is 2+2? A.3 B.4',
                             '3. Compute 3+3.', '4. Prove that x=x.'])
    word_answer = word_bytes(['参考答案', '1. A', '2. B', '3. 6', '4. 解：由题意得 x=x。'])
    detailed_answer = Document(BytesIO(word_answer))
    detailed_answer.add_paragraph("【解析】TEST-original complete reasoning；（1）先计算；（2）再检验。")
    from docx.oxml import parse_xml
    detailed_answer.add_paragraph()._p.append(parse_xml(
        '<m:oMath xmlns:m="http://schemas.openxmlformats.org/officeDocument/2006/math">'
        '<m:f><m:num><m:r><m:t>1</m:t></m:r></m:num>'
        '<m:den><m:r><m:t>2</m:t></m:r></m:den></m:f></m:oMath>'))
    detailed_answer.add_picture(BytesIO(picture.getvalue()))
    detailed_bytes = BytesIO()
    detailed_answer.save(detailed_bytes)
    word_answer = detailed_bytes.getvalue()
    from backend.score_import.source_scores import prepare_import_criteria
    original = prepare_import_criteria({'rubric': {'questions': [
        {'question_id': 'Q1', 'question_type': 'fill_blank', 'max_score': 3, 'parts': []},
        {'question_id': 'Q2', 'question_type': 'calculation', 'parts': [
            {'part_id': 'Q2-1', 'part_score': 3, 'steps': [{'step_score': 3}]},
            {'part_id': 'Q2-2', 'part_score': 5, 'steps': [{'step_score': 5}]}]}]},
        'answer_key': {'questions': [{'question_id': 'Q1', 'max_score': 3, 'parts': []}]}})
    assert original['rubric']['total_score'] is None
    assert all(q['max_score'] is None for q in original['rubric']['questions'])
    assert original['answer_key']['questions'][0]['max_score'] is None
    assert all(p['part_score'] is None and p['steps'][0]['step_score'] is None
               for p in original['rubric']['questions'][1]['parts'])
    assert original['meta']['score_allocation_mode'] == 'not_required'
    assert original['meta']['score_allocation_pending'] is False
    assert 'import_section_totals' not in original['rubric']
    for paper_name, paper_data, answer_name, answer_data in (
        ('paper.docx', word_paper, 'answer.docx', word_answer),
        ('paper.pdf', paper_bytes, 'answer.docx', word_answer),
        ('paper.docx', word_paper, 'answer.pdf', answer_bytes),
        ('paper.pdf', paper_bytes, 'answer.pdf', answer_bytes),
    ):
        mixed = client.post(f'/api/sessions/{session_id}/config/sources',
            content=paper_data + answer_data, headers={'x-upload-filename': paper_name,
                'x-answer-filename': answer_name, 'x-answer-size': str(len(answer_data))})
        assert mixed.status_code == 201, mixed.json()
        snapshot = service.load_active_public(session_id=session_id)
        assert snapshot['answer_filename'] == answer_name
        assert len(snapshot['questions']) == 4
        assert all(item['answer_present'] for item in snapshot['questions'])
        record = service.load_active_record(session_id=session_id)
        manifest = json.loads(record.manifest_path.read_text(encoding='utf-8'))
        assert (record.manifest_path.parent / manifest['answer_source_file']).read_bytes() == answer_data
        # Continue through the real intake/import/storage path. Only the already
        # completed model-analysis adoption is replaced; no model is called.
        from types import SimpleNamespace
        from unittest.mock import patch
        from backend.jobs.question_bank_sync import run_deferred_question_bank_intake
        from question_bank.services.rich_content_service import load_question_rich_content
        from question_bank.database.schema import connect
        bank_root = tmp_path / f'TEST-bank-{paper_name}-{answer_name}'
        bank_db = bank_root / 'databases/question_bank.db'
        artifact = SimpleNamespace(curriculum_volume_id='bnu24-math-g7-upper', bundle=SimpleNamespace(
            source_fingerprints=tuple((f'Q{i}', '0' * 64) for i in range(1, 5)),
            items=tuple(SimpleNamespace(source_question_ref=f'Q{i}', reused_from_question_id=None) for i in range(1, 5))))
        context = SimpleNamespace(raise_if_cancelled=lambda: None, report=lambda *args: None)
        with patch('backend.jobs.question_bank_sync._adopt_deferred_analysis_with_links', return_value={
            'outcome': 'complete', 'successful_question_ids': [], 'failed_count': 0,
        }):
            result = run_deferred_question_bank_intake(context=context, session_id=session_id,
                artifact=artifact, source_filename=paper_name, source_content=paper_data,
                source_record=record, question_bank_db_path=bank_db, data_root=bank_root,
                ai_service_factory=lambda: pytest.fail('No real model allowed'), taxonomy_governance=None)
            retried = run_deferred_question_bank_intake(context=context, session_id=session_id,
                artifact=artifact, source_filename=paper_name, source_content=paper_data,
                source_record=record, question_bank_db_path=bank_db, data_root=bank_root,
                ai_service_factory=lambda: pytest.fail('No real model allowed'), taxonomy_governance=None)
        assert result['imported_count'] == result['provisional_match_count'] == 4, result
        assert retried['imported_count'] == retried['provisional_match_count'] == 4, retried
        with connect(bank_db) as conn:
            bank_questions = [dict(row) for row in conn.execute('SELECT * FROM questions ORDER BY id')]
            assert conn.execute('SELECT count(*) FROM papers').fetchone()[0] == 1
        assert len(bank_questions) == 4
        saved_rich = [load_question_rich_content(q['id'], root=bank_root / 'question_bank/rich_content')
                      for q in bank_questions]
        assert all(rich['answer_blocks'] for rich in saved_rich)
        assert (bank_root / saved_rich[0]['answer_blocks'][0]['source_file']).read_bytes() == answer_data
        from question_bank.exporters.paper_pdf_exporter import _blocks
        from question_bank.document_pipeline.legacy_exports import published_math_metadata
        # Both export entry points use these original solution blocks.
        exported = _blocks(bank_questions[-1], published_math_metadata(
            bank_questions[-1]['id'], data_root=bank_root,
            question_text=bank_questions[-1]['question_text'],
            answer_text=bank_questions[-1]['answer_text'] or ''), 'answer_blocks', bank_root)
        if answer_name.endswith('.docx'):
            assert 'TEST-original complete reasoning' in bank_questions[-1]['answer_text']
            assert '<m:f>' in json.dumps(saved_rich[-1]['answer_blocks'])
            assert 'TEST-original complete reasoning' in json.dumps(exported)
            images = [path for b in saved_rich[-1]['answer_blocks'] for path in b.get('image_relationships', {}).values()]
            assert images and all(Path(path).read_bytes() == picture.getvalue() for path in images)
        else:
            images = [path for b in exported for path in b.get('image_relationships', {}).values()]
            assert images and all(Path(path).read_bytes() == Path(record.private_answer_files['Q4']).read_bytes() for path in images)
        assert str(record.manifest_path.parent).replace('\\', '\\\\') not in json.dumps(saved_rich)
        if paper_name == 'paper.pdf' and answer_name == 'answer.docx':
            import base64
            from question_bank.training_criteria.adapters import question_analysis_input_from_config_source
            from question_bank.training_criteria.analysis import QuestionAnalysisImage
            record = service.load_active_record(session_id=session_id)
            prepared = service.apply_teacher_decisions(record, [])
            block = next(b for b in prepared.confirmed_blocks if b['question_id'] == 'Q1')
            image = base64.b64decode(prepared.question_images['Q1']['question'])
            analysis_input = question_analysis_input_from_config_source(block, question_id=1,
                curriculum_volume_id='math-8-up', images=[QuestionAnalysisImage('question', 'image/png', image)])
            assert 'A' in analysis_input.tagging_context.answer_text
            assert analysis_input.semantic_source == 'images'

    # The local color-layer reader supplies numbered answers separately from
    # the student-page coordinates. Saving must retain both representations.
    from unittest.mock import patch
    from question_bank.importers.types import ExtractedDocument
    color_extracted = ExtractedDocument('colored.pdf', 'document',
        '1. What is 1+1? A.1 B.2\n2. What is 2+2? A.3 B.4\n'
        '3. Compute 3+3.\n4. Prove that x=x.\n参考答案\n1. A\n2. B\n3. 6\n4. 解：x=x。',
        ocr_applied=True, pdf_layout={'question_pdf': paper_bytes, 'answer_pdf': answer_bytes})
    with patch('question_bank.importers.batch_importer._extract_paper', return_value=color_extracted):
        colored = client.post(f'/api/sessions/{session_id}/config/sources',
            content=paper_bytes, headers={'x-upload-filename': 'colored.pdf'})
    assert colored.status_code == 201, colored.json()
    assert [q['answer_preview'] for q in colored.json()['questions']][:3] == ['A', 'B', '6']
    assert all(q['has_answer_asset'] for q in colored.json()['questions'])
    assert client.get(f'/api/sessions/{session_id}/config/sources/active').json() == colored.json()

    # A stem starting with a digit ("4．9的平方根"), a decimal-looking answer-area
    # line ("102.56…"), a stem section label (【问题情境】) and a numbering gap
    # must not confuse the Word splitter.
    from io import BytesIO
    from docx import Document
    from PIL import Image
    marked_picture = BytesIO()
    Image.new("RGB", (32, 32), "black").save(marked_picture, format="PNG")
    marked = Document()
    for line in ['1. 计算 1+1。', '2. 计算 2+2。', '3. 判断对错并说明理由。',
                 '4．9的平方根是（　）', '5. 观察下列现象。',
                 '【问题情境】如图，点P在直线l上运动。']:
        marked.add_paragraph(line)
    marked.add_picture(BytesIO(marked_picture.getvalue()))
    for line in ['7. 综合题：证明结论成立。', '【答案】【小题1】2；【小题2】4。',
                 '参考答案',
                 '1. 【答案】2', '2. 【答案】4', '3. 【答案】正确', '4. 【答案】±3',
                 '5. 【答案】略', '102.56?3.2x=102.4 经检验成立。', '7. 【答案】证明如下。']:
        marked.add_paragraph(line)
    marked_buffer = BytesIO()
    marked.save(marked_buffer)
    marked_upload = client.post(f'/api/sessions/{session_id}/config/sources',
        content=marked_buffer.getvalue(), headers={'x-upload-filename': 'marked.docx'})
    assert marked_upload.status_code == 201, marked_upload.json()
    marked_questions = {q['question_id']: q for q in marked_upload.json()['questions']}
    assert set(marked_questions) == {'Q1', 'Q2', 'Q3', 'Q4', 'Q5', 'Q7'}
    assert '9的平方根' in marked_questions['Q4']['question_preview']
    assert '【问题情境】' in marked_questions['Q5']['question_preview']
    assert marked_questions['Q5']['has_question_asset']
    assert marked_questions['Q7']['answer_present']
    assert '小题1' in marked_questions['Q7']['answer_preview']
    gap_warnings = marked_questions['Q7']['parse_warnings']
    assert any('缺第 6 题' in warning for warning in gap_warnings)
    assert marked_questions['Q7']['needs_review'] is True

    # Task-local numbering must not merge distinct headings into two parts.
    from question_bank.training_criteria.adapters import question_analysis_input_from_config_source
    headed_input = question_analysis_input_from_config_source({
        'question_id': 'Q20', 'question_type': 'comprehensive', 'answer_text': '见解析',
        'question_text': '【问题情境】阅读材料。\n【探索新知】说明理由。\n'
                         '【知识迁移】（1）求AB。（2）求CD。\n【拓展延伸】求EF。',
    }, question_id=20, curriculum_volume_id='math-8-up')
    assert headed_input.explicit_part_labels == ('探索新知', '知识迁移（1）', '知识迁移（2）', '拓展延伸')
    # A reading passage's numbered methods are not answerable subquestions.
    material_text = ('TEST-阅读材料：常用方法有（1）观察；（2）设元；（3）代入；（4）求和。\n'
                     '例1：说明一种方法。\n请根据阅读材料解答下列问题：\n'
                     '（1）求甲。（2）求乙。（3）求丙。')
    material_input = question_analysis_input_from_config_source({
        'question_id': 'Q20', 'question_type': 'comprehensive',
        'question_text': material_text, 'answer_text': 'TEST-答案',
    }, question_id=20, curriculum_volume_id='math-8-up')
    assert material_input.explicit_part_labels == ('1', '2', '3')
    # Receiving a corrected structure must not invalidate saved paid results.
    assert material_input.source_content_hash == '6ba6e0be1f4aeb5c3a45b35c41932df42e56f06153c19eb8606a12887e7e69b6'
    from question_bank.solution_evidence.normalization import normalize_model_solution_evidence
    material_evidence = {'parts': [
        {'part_id': f'part-{index}', 'response_mode': 'exact_objective',
         'canonical_answer': str(index), 'evidence_points': [
             {'target': 'TEST-给出结果', 'observable_evidence': str(index)}]}
        for index in (1, 2, 3)]}
    normalized = normalize_model_solution_evidence(material_evidence, question_id=20,
        question_type='解答题', taxonomy_contract={},
        expected_part_count=len(material_input.explicit_part_labels))
    assert len(normalized.payload['parts']) == 3
    with pytest.raises(ValueError, match='题干包含 3 个小问，模型返回 2 个'):
        normalize_model_solution_evidence({'parts': material_evidence['parts'][:2]},
            question_id=20, question_type='解答题', taxonomy_contract={}, expected_part_count=3)
    from question_bank.parsers.type_detector import subq_mark_labels
    assert subq_mark_labels(material_text + '（4）求丁。') == ('1', '2', '3', '4')
    assert subq_mark_labels('（1）阅读材料。请回答下列问题：（2）说明理由。') == ('1', '2')
    from question_bank.training_criteria.analysis import source_content_hash_matches
    # Supported stored hashes keep their original numeric-only structure facts.
    assert source_content_hash_matches(headed_input,
        'dde9f5d565eaac394c3085b65e0db2d0c98144a82f80ef8444ec4c13325567e8', kind='training_criteria')
    legacy_tag_hash = 'cef645764ab64522a08fd2db0c5f9ff425def6e7332b6fd6d5b10571515e63df'
    assert source_content_hash_matches(headed_input, legacy_tag_hash, kind='tag')
    # Candidate scope is model-routing metadata, not a change to historical content.
    scoped_input = replace(headed_input, tagging_context=replace(
        headed_input.tagging_context, type_candidate_scope='junior'))
    assert source_content_hash_matches(scoped_input, legacy_tag_hash, kind='tag')
    changed_stem = replace(headed_input, tagging_context=replace(
        headed_input.tagging_context,
        question_text=headed_input.tagging_context.question_text.replace('求AB', '求AC')))
    assert not source_content_hash_matches(changed_stem, legacy_tag_hash, kind='tag')
    changed_answer = replace(headed_input, tagging_context=replace(
        headed_input.tagging_context, answer_text='AB=2'))
    assert not source_content_hash_matches(changed_answer, legacy_tag_hash, kind='tag')

    saved_source = client.get(f'/api/sessions/{session_id}/config/sources/active')
    assert saved_source.status_code == 200
    repeated_upload = client.post(f'/api/sessions/{session_id}/config/sources',
        content=word_bytes(['一、选择题', '第1题 计算1+1。 A.1 B.2 C.3 D.4',
                            '二、填空题', '第1题 计算2+2：____。']),
        headers={'x-upload-filename': 'repeated-ordinal.docx'})
    assert repeated_upload.status_code == 422, repeated_upload.json()
    assert repeated_upload.json()['error']['details']['reason'] == 'repeated_numbering'
    assert client.get(f'/api/sessions/{session_id}/config/sources/active').json() == saved_source.json()


def test_database_failure_cleans_both_new_files_and_keeps_binding(
    editor_env, monkeypatch
) -> None:
    client, db, manager, tmp_path = editor_env
    session_id = _write_config(tmp_path, db)
    first = client.get(f"/api/sessions/{session_id}/config/editor").json()
    old = db.sessions.get_grading_session(session_id)

    def fail_db(*_args, **_kwargs):
        raise RuntimeError("private database failure")

    monkeypatch.setattr(manager.store, "update_session_config_if_idle", fail_db)
    response = client.put(
        f"/api/sessions/{session_id}/config/editor",
        json={
            "revision": first["revision"],
            "edits": [{"row_id": first["rows"][0]["row_id"], "standard_answer": "x"}],
            "commands": [],
        },
    )
    assert response.status_code == 500
    current = db.sessions.get_grading_session(session_id)
    assert (current["rubric_path"], current["answer_key_path"]) == (
        old["rubric_path"],
        old["answer_key_path"],
    )
    assert list((tmp_path / "uploaded").glob("*editor*")) == []
    assert "private database failure" not in response.text


def test_open_answer_round_trip_through_config_editor_api_keeps_conditions(editor_env) -> None:
    from tests.test_api_config_editor import config_generation_contract__open_generated_config as _open_generated_config
    from backend.config_generation.normalization import normalize_new_generated_config_payload

    client, db, _manager, tmp_path = editor_env
    payload = _open_generated_config()
    normalize_new_generated_config_payload(payload)
    session_id = _write_config(tmp_path, db, payload)
    first = client.get(f"/api/sessions/{session_id}/config/editor").json()
    assert first["rows"][0]["answer_kind"] == "conditions"
    assert first["rows"][0]["required_elements"] == ["答案是整数且大于 2"]
    response = client.put(f"/api/sessions/{session_id}/config/editor", json={
        "revision": first["revision"], "edits": [{"row_id": first["rows"][0]["row_id"], "standard_answer": "100"}], "commands": [],
    })
    assert response.status_code == 200
    assert response.json()["rows"][0]["answer_kind"] == "conditions"
    assert response.json()["rows"][0]["required_elements"] == ["答案是整数且大于 2"]
    current = db.sessions.get_grading_session(session_id)
    persisted = json.loads(Path(current["rubric_path"]).read_text(encoding="utf-8"))
    step = persisted["questions"][0]["parts"][0]["steps"][0]
    assert step["answer_kind"] == "conditions"
    assert step["required_elements"] == ["答案是整数且大于 2"]
    assert db.results.get_session_results(session_id) == []


def api_config_generation_jobs__client(
    tmp_path: Path,
    *,
    config_generation_handler=None,
) -> tuple[TestClient, DBManager, JobManager]:
    # db lives under a "databases" directory so load_editor_config infers
    # tmp_path as the controlled data root for the session config files.
    db = open_grading_repositories(tmp_path / "databases" / "grading.db")
    db.initialize()
    manager = JobManager(JobStore(tmp_path / "jobs.db"), max_workers=1)
    manager.register(
        "config_generation",
        config_generation_handler
        or (
            lambda context: {
                "session_id": int(context.payload["session_id"]),
                "outcome": "partial",
                "total_questions": 1,
                "generated_questions": 0,
                "failed_count": 1,
                "failed_question_ids": ["Q1"],
                "retryable": True,
            }
        ),
    )
    app = create_app()
    app.dependency_overrides[get_grading_db] = lambda: db
    app.dependency_overrides[get_job_manager] = lambda: manager
    app.dependency_overrides[get_upload_config_dir] = lambda: tmp_path / "uploaded"
    app.dependency_overrides[get_config_source_service] = lambda: ConfigSourceService(
        tmp_path / "uploaded"
    )
    return TestClient(app), db, manager


def api_config_generation_jobs__session(db: DBManager, tmp_path: Path) -> int:
    rubric = tmp_path / "rubric.json"
    answer = tmp_path / "answer.json"
    rubric.write_text("{}", encoding="utf-8")
    answer.write_text("{}", encoding="utf-8")
    return db.sessions.create_grading_session("Config Job", str(rubric), str(answer))


def test_config_generation_retry_rejects_unknown_external_request_outcome_without_confirmation(
    tmp_path: Path, monkeypatch,
) -> None:
    from backend.jobs import config_generation as generation
    from backend.jobs.manager import JobContext

    client, db, manager = api_config_generation_jobs__client(tmp_path)
    session_id = api_config_generation_jobs__session(db, tmp_path)
    source = manager.store.create_job("config_generation", {
        "session_id": session_id, "mode": "generate",
        "generation_mode": "batched", "input_id": "a" * 32,
    })
    uploaded = tmp_path / "uploaded"
    uploaded.mkdir(exist_ok=True)
    input_path = uploaded / f"config_generation_input_{'a' * 32}.json"
    input_path.write_text('{"session_id": 1}', encoding="utf-8")
    draft = {
        "rubric": {"questions": []},
        "meta": {
            "analysis_total_questions": 1, "uncertain_question_ids": ["Q1"],
            "question_states": [{"question_id": "Q1", "state": "running"}],
        },
    }
    generation._write_json_atomic(generation._draft_path(uploaded, source.id), draft)
    manager.store.mark_running(source.id)

    def fail_checkpoint(**_kwargs):
        raise RuntimeError("TEST checkpoint could not be saved")

    monkeypatch.setattr(generation, "_run_config_generation_job_impl", fail_checkpoint)
    context = JobContext(job_id=source.id, job_type=source.job_type,
                         payload=source.payload, store=manager.store)
    with pytest.raises(RuntimeError, match="TEST checkpoint"):
        generation.run_config_generation_job(context=context, db=db, upload_config_dir=uploaded)
    # The manager's generic finalizer must not erase the preserved summary.
    manager.store.finish(source.id, "failed", error="TEST checkpoint could not be saved")
    stored = manager.get(source.id)
    assert stored is not None and stored.status == "failed"
    assert input_path.is_file()
    assert stored.result["uncertain_question_ids"] == ["Q1"]
    assert stored.result["outcome"] == "partial"
    states = client.get(
        f"/api/sessions/{session_id}/config/generation-jobs/{source.id}/question-states",
    ).json()["questions"]
    assert states[0]["state"] == "blocked"
    assert states[0]["retryable"] is False

    response = client.post(
        f"/api/sessions/{session_id}/config/generate/retry",
        json={"source_job_id": source.id, "retry_question_ids": ["Q1"]},
    )
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "config_generation_retry_not_available"


def test_config_generation_retry_separates_paid_confirmation_and_local_intake_recovery(
    tmp_path: Path,
    monkeypatch,
) -> None:
    client, db, manager = api_config_generation_jobs__client(tmp_path)
    session_id = api_config_generation_jobs__session(db, tmp_path)
    from backend.jobs.question_bank_repair import intake_link_plan
    confirmed_plan = {**intake_link_plan(2), "confirmed": True}
    source = manager.store.create_job(
        "config_generation",
        {
            "session_id": session_id,
            "mode": "generate",
            "generation_mode": "batched",
            "input_id": "a" * 32,
            "sync_to_question_bank": True,
            "link_authorization": dict(confirmed_plan),
        },
    )
    manager.store.finish(
        source.id,
        "succeeded",
        result={
            "session_id": session_id,
            "outcome": "partial",
            "failed_question_ids": [],
            "failed_batches": [],
            "uncertain_question_ids": ["Q10"],
            "needs_teacher_resolution": True,
            "uncertain_retry_available": True,
            "retryable": False,
        },
    )

    response = client.post(
        f"/api/sessions/{session_id}/config/generate/retry",
        json={
            "source_job_id": source.id,
            "retry_question_ids": ["Q10"],
            "confirm_uncertain_retry": True,
            "client_request_token": "b" * 32,
        },
    )

    assert response.status_code == 202
    stored = manager.get(response.json()["id"])
    assert stored is not None
    assert stored.payload["retry_question_ids"] == ["Q10"]
    assert stored.payload["confirm_uncertain_retry"] is True
    assert stored.payload["sync_to_question_bank"] is True
    assert stored.payload["link_authorization"] == confirmed_plan
    manager.wait(stored.id, timeout=5)

    # All analysis is saved, but publication is still blocked by intake.
    # This continuation must explicitly stay local and must not reuse a
    # paid-retry confirmation to authorize another model request.
    intake = manager.store.create_job("config_generation", dict(source.payload))
    manager.store.finish(intake.id, "succeeded", result={
        "session_id": session_id, "outcome": "partial", "failed_batches": [],
        "total_questions": 2, "generated_questions": 2, "failed_count": 0,
        "exam_intake_complete": False,
    })
    assert client.post(f"/api/sessions/{session_id}/config/generate/retry",
        json={"source_job_id": intake.id}).status_code == 409
    continued = client.post(f"/api/sessions/{session_id}/config/generate/retry",
        json={"source_job_id": intake.id, "local_only": True,
              "client_request_token": "c" * 32})
    assert continued.status_code == 202
    local_job = manager.get(continued.json()["id"])
    assert local_job.payload["local_only"] is True
    assert "confirm_uncertain_retry" not in local_job.payload
    assert "retry_question_ids" not in local_job.payload
    # The free local resume never carries the paid authorization forward.
    assert "link_authorization" not in local_job.payload

    # A resume job has no draft of its own yet; question-states must project
    # from the nearest ancestor job's draft instead of reporting every
    # question pending while saved analysis is being relinked.
    from backend.jobs import config_generation as generation
    uploaded = tmp_path / "uploaded"
    generation._write_json_atomic(
        generation._draft_path(uploaded, intake.id),
        {"rubric": {"questions": [{"question_id": "Q1"},
                                  {"question_id": "Q2"}]},
         "meta": {"question_states": [
             {"question_id": "Q1", "state": "passed"},
             {"question_id": "Q2", "state": "blocked"}]}},
    )
    states = client.get(
        f"/api/sessions/{session_id}/config/generation-jobs/{local_job.id}"
        "/question-states",
    ).json()["questions"]
    assert [(item["question_id"], item["state"]) for item in states] == [
        ("Q1", "passed"), ("Q2", "blocked")]

    # A result that still lists fillable bank ids accepts a matching paid
    # authorization for the local resume; a stale plan is rejected.
    gapped = manager.store.create_job("config_generation", dict(source.payload))
    manager.store.finish(gapped.id, "succeeded", result={
        "session_id": session_id, "outcome": "partial", "failed_batches": [],
        "total_questions": 2, "generated_questions": 2, "failed_count": 0,
        "exam_intake_complete": False,
        "intake_link_question_ids": [101, 102],
        "intake_link_plan": intake_link_plan(2),
    })
    assert client.post(f"/api/sessions/{session_id}/config/generate/retry",
        json={"source_job_id": gapped.id, "local_only": True,
              "link_authorization": {**intake_link_plan(1), "confirmed": True}}).status_code == 409
    paid = client.post(f"/api/sessions/{session_id}/config/generate/retry",
        json={"source_job_id": gapped.id, "local_only": True,
              "link_authorization": dict(confirmed_plan),
              "client_request_token": "d" * 32})
    assert paid.status_code == 202
    paid_job = manager.get(paid.json()["id"])
    assert paid_job.payload["link_authorization"] == confirmed_plan

    # Job level: a confirmed B authorization runs the existing missing-links
    # step inside the intake and rechecks completeness; without it the link
    # runner is never called and the result exposes the preview plan instead.
    from types import SimpleNamespace
    import backend.jobs.question_bank_repair as repair_module
    from backend.jobs.config_generation import _run_exam_paper_intake
    from backend.jobs.manager import JobContext

    saved_item = {"question_id": 55, "source_question_ref": "Q2",
        "tag_status": "succeeded", "evidence_status": "succeeded",
        "criteria_status": "succeeded",
        "intake_complete": False,
        "missing_required_fields": ["knowledge_points"],
        "completeness_error": "缺细项知识点：AI 未给出"}
    gap_item = {"id": 55, "question_number": "2",
        "missing": ["knowledge_points"], "no_match": {}, "blocked_reason": "",
        "curriculum_volume_id": "v1", "revision": 1}
    link_calls: list = []
    monkeypatch.setattr(repair_module, "repair_preview",
        lambda *args, **kwargs: (
            {"items": [], "completion_by_question": {55: {"workflow": "complete"}}}
            if link_calls else
            {"items": [dict(gap_item)],
             "completion_by_question": {55: {"workflow": "needs_attention"}}}))
    runner_job = manager.store.create_job("config_generation",
        {"session_id": session_id, "mode": "generate",
         "generation_mode": "batched"})

    def intake_result() -> dict:
        return {"outcome": "partial", "requested_count": 1,
            "imported_count": 1, "tagged_count": 1, "criteria_count": 1,
            "adoption_results": [dict(saved_item)],
            "unresolved_question_ids": [], "taxonomy_retry_question_ids": [],
            "failures": [dict(question_id=55, source_question_ref="Q2",
                category="validation", reason_code="required_analysis_incomplete",
                message="缺细项知识点：AI 未给出",
                missing_required_fields=["knowledge_points"])],
            "successful_question_ids": [],
            "failed_question_ids": [55], "failed_count": 1, "retryable": True}

    def intake_context(*, authorized: bool) -> JobContext:
        payload = {"session_id": session_id, "mode": "generate"}
        if authorized:
            payload["link_authorization"] = dict(confirmed_plan)
        return JobContext(job_id=runner_job.id,
            job_type="config_generation", payload=payload, store=manager.store)

    def call_intake(*, authorized: bool, link_calls: list) -> dict:
        return _run_exam_paper_intake(
            context=intake_context(authorized=authorized), db=db,
            session_id=session_id, analysis_artifact=object(),
            source_record=SimpleNamespace(safe_filename="t.docx",
                private_source_bytes=b"x"),
            question_bank_db_path=tmp_path / "question_bank.db",
            data_root=tmp_path, tagging_ai_service_factory=lambda: object(),
            taxonomy_governance=object(),
            question_bank_intake_runner=lambda **kwargs: intake_result(),
            link_runner=lambda **kwargs: link_calls.append(kwargs) or {"outcome": "complete"},
            link_gateway_factory=lambda: object())

    classified = call_intake(authorized=True, link_calls=link_calls)
    assert classified["complete"] is True
    assert "intake_link_plan" not in classified
    assert len(link_calls) == 1
    child_payload = link_calls[0]["context"].payload
    assert child_payload["question_ids"] == [55]
    child_authorization = child_payload["authorization"]
    assert child_authorization["confirmed"] is True
    assert child_authorization["completion_version"] == 1
    assert child_authorization["request_limit"] <= confirmed_plan["request_limit"]
    assert (child_authorization["classification_request_limit"]
            <= confirmed_plan["classification_request_limit"])

    link_calls = []
    classified = call_intake(authorized=False, link_calls=link_calls)
    assert link_calls == []
    assert classified["complete"] is False
    assert classified["intake_link_question_ids"] == [55]
    assert classified["intake_link_plan"] == intake_link_plan(1)
    assert classified["exam_intake_failed_source_refs"] == ["Q2"]

    # Regression: the production handler chain threads link_runner and
    # link_gateway_factory through run_config_generation_job into the impl.
    # The impl must reach an ordinary business error, not die on an
    # unexpected keyword argument.
    from backend.jobs.config_generation import run_config_generation_job
    from backend.jobs.default_handlers import _build_config_generation_handler
    handler = _build_config_generation_handler(
        db_path=db.db_path,
        question_bank_db_path=tmp_path / "question_bank.db",
        data_root=tmp_path,
        mapping_output_dir=tmp_path,
        upload_config_dir=tmp_path,
        config_generation_runner=run_config_generation_job,
        tagging_ai_service_factory=lambda: object(),
        taxonomy_governance=object(),
        link_runner=lambda **_kwargs: {},
        link_gateway_factory=lambda: object(),
    )
    probe = manager.store.create_job("config_generation",
        {"session_id": session_id, "mode": "bogus",
         "generation_mode": "batched"})
    probe_context = JobContext(job_id=probe.id, job_type="config_generation",
        payload=dict(probe.payload), store=manager.store)
    with pytest.raises(ValueError, match="unsupported config generation mode"):
        handler(probe_context)


def config_generation_contract__open_generated_config(*, second_fixed_blank: bool = False) -> dict:
    from question_bank.solution_evidence import CoreResolution, QuestionSolutionEvidence
    from question_bank.training_criteria.analysis import grading_config_skeleton_from_solution_evidence
    from question_bank.training_criteria.combined_analysis import compose_generated_config_from_skeletons

    class UnmappedResolver:
        def resolve(self, _term_id):
            return CoreResolution(status="unmapped")

    points = [{
        "evidence_point_id": "part-1-step-1", "step_index": 1,
        "answer_kind": "conditions", "target": "给出一个大于 2 的整数",
        "justification": "题目要求整数且大于 2", "answer_anchor": "3",
        "observable_evidence": "答案是整数且大于 2", "depends_on": [], "fine_term_links": [],
        "equivalent_rules": ["任意满足全部条件的整数均正确"],
        "counterexamples": ["2 不大于 2", "2.5 不是整数"],
    }]
    if second_fixed_blank:
        points.append({
            "evidence_point_id": "part-1-step-2", "step_index": 2,
            "target": "给出 9 的算术平方根", "justification": "非负平方根", "answer_anchor": "3",
            "observable_evidence": "第二空为 3", "depends_on": [], "fine_term_links": [],
            "equivalent_rules": [], "counterexamples": ["-3 不是算术平方根"],
        })
    evidence = QuestionSolutionEvidence.from_model_dict({
        "schema_version": "question-solution-evidence-v2", "question_id": 1,
        "parts": [{"part_id": "part-1", "label": "", "response_mode": "short_answer_points" if second_fixed_blank else "exact_objective",
            "canonical_answer": "3；3" if second_fixed_blank else "3", "accepted_forms": [],
            "full_answer": "第一空例如 3，第二空为 3" if second_fixed_blank else "",
            "proof_obligations": [], "visual_requirements": [], "deduction_policy": ["逐空独立判定"],
            "allow_alternative_methods": True, "evidence_points": points}],
        "auxiliary_rules": [], "rationale": "合成开放答案", "confidence": 1,
    }, question_id=1, source_content_hash="0" * 64, resolver=UnmappedResolver())
    result = compose_generated_config_from_skeletons(
        [grading_config_skeleton_from_solution_evidence(evidence, question_ref="Q5")], exam_title="TEST-open-answer")
    question = result["rubric"]["questions"][0]
    question["question_type"] = "fill_blank"
    question["max_score"] = 2 if second_fixed_blank else 1
    question["parts"][0]["part_score"] = question["max_score"]
    for step in question["parts"][0]["steps"]:
        step["step_score"] = 1
    return result
