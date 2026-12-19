from __future__ import annotations
import json
import copy
import re
from dataclasses import replace
from pathlib import Path
from shutil import copytree
import pytest
import path_manager
from fastapi.testclient import TestClient
from backend.api.app import create_app
from backend.api.dependencies import get_grading_db, get_job_manager, get_upload_config_dir
from backend.jobs.manager import JobManager
from backend.jobs.store import JobStore
from backend.repositories.db_manager import DBManager
from backend.repositories.grading_database import open_grading_repositories


from backend.api.dependencies import get_config_source_service
from backend.config_workspace.sources import ConfigSourceParseError, ConfigSourceService


def _check_pdf_crops(pdf_path, expected, record, prepared, role):
    """Compare the delivered pictures to ink owned by each question on the source pages."""
    import base64
    from io import BytesIO
    from itertools import groupby

    import fitz
    from PIL import Image, ImageChops, ImageDraw

    scale = fitz.Matrix(2, 2)
    with fitz.open(pdf_path) as doc:
        pages = []
        for page in doc:
            pix = page.get_pixmap(matrix=scale, colorspace=fitz.csGRAY, alpha=False)
            pages.append(Image.frombytes("L", (pix.width, pix.height), pix.samples))
        blocks = {b["question_id"]: b for b in record.private_blocks}
        assert blocks.keys() == expected.keys(), pdf_path.name
        for qid, gold in expected.items():
            label = f"{pdf_path.name} {qid} {role}"
            actual = blocks[qid]["pdf_regions"][role]
            for pg, page_image in enumerate(pages, 1):
                def covered(boxes):
                    mask = Image.new("L", page_image.size)
                    draw = ImageDraw.Draw(mask)
                    for bbox in boxes:
                        x0, y0, x1, y1 = (fitz.Rect(bbox) * scale).irect
                        draw.rectangle((x0, y0, x1-1, y1-1), fill=255)
                    return mask

                wanted = covered(bbox for number, *bbox in gold if number == pg)
                found = covered(part["bbox"] for part in actual if part["page"] == pg)
                ink = page_image.point(lambda gray: 255 if gray < 235 else 0)
                for name, a, b in (("遗漏", wanted, found), ("混入", found, wanted)):
                    wrong = ImageChops.multiply(ink, ImageChops.subtract(a, b)).getbbox()
                    assert wrong is None, f"{label} 第{pg}页{name}原卷内容，像素区域 {wrong}"

            page_order = [page for page, _ in groupby(part["page"] for part in actual)]
            expected_order = [page for page, _ in groupby(row[0] for row in gold)]
            assert page_order == expected_order, f"{label} 应按 {expected_order} 页拼接，实际为 {page_order}"
            # The original review crop remains pixel accurate after material extraction.
            strips = []
            for part in actual:
                box = (fitz.Rect(part["bbox"]) * scale).irect
                strips.append(pages[part["page"] - 1].crop(tuple(box)))
            original = Image.new("L", (max(s.width for s in strips), sum(s.height for s in strips)), 255)
            y = 0
            for strip in strips:
                original.paste(strip, (0, y))
                y += strip.height
            owned = record.private_question_files if role == "question" else record.private_answer_files
            with Image.open(owned[qid]) as sent:
                assert sent.size == original.size, label
                difference = ImageChops.difference(original, sent.convert("L"))
                defect = difference.point(lambda delta: 255 if delta > 55 else 0).getbbox()
                assert defect is None, f"{label} 待分析图片与原页内容不同，像素区域 {defect}"


def _check_pdf_bank_copy(record, bank_root):
    import sqlite3
    from question_bank.importers.batch_importer import ScannedPaper, import_scanned_papers
    from question_bank.services.rich_content_service import load_question_rich_content
    from backend.jobs.config_generation import config_analysis_source_questions
    from question_bank.training_criteria.adapters import QuestionAnalysisInputLoader, model_question_material

    db = bank_root / "databases" / "questions.db"
    result = import_scanned_papers(
        [ScannedPaper(str(record.private_source_path), "pdf")], db,
        data_root=bank_root, source_answers=record.bank_source_material(),
    ).files[0]
    expected_count = len(record.questions)
    assert result.imported, result.message
    assert (result.question_count, result.answer_match_count) == (expected_count, expected_count)
    with sqlite3.connect(db) as conn:
        copies = conn.execute("SELECT id, question_number, image_paths, question_text FROM questions WHERE paper_id=?",
                              (result.paper_id,)).fetchall()
    stems = {b["question_id"]: b for b in record.private_blocks}
    assert {f"Q{n}" for _, n, _, _ in copies} == stems.keys()
    assert len(copies) == expected_count
    for bank_id, number, paths, text in copies:
        qid = f"Q{number}"
        if "question" in stems[qid].get("pdf_material_roles", ()):
            source, _ = config_analysis_source_questions([stems[qid]], record.private_question_images,
                curriculum_volume_id="bnu24-math-g8-upper", volume={})
            bank, = QuestionAnalysisInputLoader(db_path=db, data_root=bank_root).load([bank_id])
            assert model_question_material(bank) == model_question_material(source[0].question), qid
            assert all(Path(p).is_relative_to(bank_root) for p in json.loads(paths))
            continue
        assert text == stems[qid]["question_text"]
        stem, = map(Path, json.loads(paths))
        rich = load_question_rich_content(bank_id, bank_root / "question_bank" / "rich_content")
        solution, = {Path(path) for p in rich["answer_blocks"] for path in p["image_relationships"].values()}
        assert stem.is_relative_to(bank_root) and stem.read_bytes() == Path(record.private_question_files[qid]).read_bytes()
        assert solution.is_relative_to(bank_root) and solution.read_bytes() == Path(record.private_answer_files[qid]).read_bytes()
    return db, {f"Q{number}": bank_id for bank_id, number, _, _ in copies}


def _check_pdf_answer_reuse(db, bank_ids, prepared, *, text_inputs=()):
    import base64
    from io import BytesIO
    from PIL import Image, ImageDraw
    from backend.config_workspace.sources import QuestionDecision
    from backend.jobs.config_generation import config_analysis_source_questions, _reused_analysis_items
    from question_bank.current_knowledge import CurrentFineTermResolver
    from question_bank.services.duplicate_analysis_copy_service import source_answers_conflict
    from question_bank.solution_evidence import QuestionSolutionEvidence
    from question_bank.solution_evidence.repository import SolutionEvidenceRepository
    from question_bank.training_criteria.adapters import QuestionAnalysisInputLoader
    from question_bank.training_criteria.analysis import solution_evidence_source_content_hash
    from question_bank.training_criteria.combined_analysis import DeferredAnalysisFailure
    from tests.current_knowledge_support import install_current_knowledge

    root = db.parent.parent
    install_current_knowledge(db, taxonomy_revision=12)
    bank_id = bank_ids["Q1"]
    bank_question, second_question = QuestionAnalysisInputLoader(db_path=db, data_root=root).load(
        [bank_id, bank_ids["Q2"]])
    def explicit_answer(kind, bank_text, incoming_text):
        source = replace(bank_question, answer_semantic_source="text", tagging_context=replace(
            bank_question.tagging_context, question_type=kind, answer_text=incoming_text))
        return source_answers_conflict(bank_text, source, data_root=root)

    assert not explicit_answer("choice", "（3分）解析[[IMAGE:a]]，故选：B。", "2. 故选 B。【点评】[[IMAGE:b]]")
    assert explicit_answer("choice", "故选 A。", "故选 B。")
    assert not explicit_answer("fill_blank", "答案为：−3。", "4. 解法不同。故答案为：-3。")
    assert not explicit_answer("fill_blank", "答案为：1/2。", "故答案为：0.5。")
    assert explicit_answer("fill_blank", "答案为：3。", "故答案为：-3。")
    assert not explicit_answer("解答题", "9. （5分）【答案】(1)x=3；(2)y=4。【详解】[[IMAGE:a]]",
                               "【答案】(1)x=3；(2)y=4。【解析】另一种解法。")
    assert explicit_answer("解答题", "【答案】(1)x=3；(2)y=4。", "【答案】(1)x=3；(2)y=-4。")
    evidence = QuestionSolutionEvidence.from_model_dict({
        "schema_version": "question-solution-evidence-v2", "question_id": bank_id,
        "parts": [{"part_id": "part-1", "label": "", "response_mode": "exact_objective",
                   "canonical_answer": "37", "accepted_forms": [], "full_answer": "分母为37",
                   "proof_obligations": [], "visual_requirements": [], "deduction_policy": ["分母写错则未达成"],
                   "allow_alternative_methods": False, "evidence_points": [{
                       "evidence_point_id": "point-1", "step_index": 1, "target": "写出分母",
                       "justification": "题面给出17/37", "answer_anchor": "37", "observable_evidence": "37",
                       "depends_on": [], "fine_term_links": [], "equivalent_rules": [], "counterexamples": [],
                   }]}], "auxiliary_rules": [], "rationale": "原卷答案为37", "confidence": 1,
    }, question_id=bank_id, source_content_hash=solution_evidence_source_content_hash(bank_question),
       resolver=CurrentFineTermResolver.from_active_database(db))
    SolutionEvidenceRepository(db).save(evidence, source_kind="combined_model",
                                        source_reference="TEST-pdf-answer", created_by="TEST")
    block = next(block for block in prepared.confirmed_blocks if block["question_id"] == "Q1")
    original = prepared.question_images["Q1"]
    decision = QuestionDecision(question_id="Q1", excluded=False, bank_match="same", bank_question_id=bank_id)

    def reuse_with(answer_image):
        encoded = None
        if answer_image is not None:
            body = BytesIO()
            answer_image.save(body, format="PNG")
            encoded = base64.b64encode(body.getvalue()).decode("ascii")
        images = {"Q1": {**original, "answer": encoded}}
        sources, _ = config_analysis_source_questions([block], images, curriculum_volume_id="bnu24-math-g8-upper",
                                                     volume={})
        return _reused_analysis_items(db, data_root=root, sources=sources, decisions=[decision],
                                      operation_id="TEST-pdf-answer")["Q1"]

    with Image.open(BytesIO(base64.b64decode(original["answer"]))) as image:
        answer = image.convert("RGB")
    # JPEG in the bank, lossless PNG at the source: different bytes, identical pixels.
    reused = reuse_with(answer)
    assert reused.reused_from_question_id == bank_id
    assert reused.solution_evidence.parts[0].canonical_answer == "37"
    # Change the answer itself without changing the question, prompt or teacher decision.
    answer.paste("white", (0, 0, answer.width, answer.height))
    ImageDraw.Draw(answer).text((1, 1), "38", fill="black")
    blocked = reuse_with(answer)
    assert isinstance(blocked, DeferredAnalysisFailure) and blocked.category == "duplicate_content_uncertain"
    assert isinstance(reuse_with(None), DeferredAnalysisFailure)
    for modern, ref, can_reuse, second_cell_changed in text_inputs:
        second = next(b for b in modern.confirmed_blocks if b["question_id"] == "Q2")
        candidates, _ = config_analysis_source_questions([second], modern.question_images,
            curriculum_volume_id="bnu24-math-g8-upper", volume={})
        assert source_answers_conflict(second_question.tagging_context.answer_text, candidates[0].question,
            data_root=root, bank_question_number=second_question.tagging_context.question_number) == second_cell_changed
        row = next(b for b in modern.confirmed_blocks if b["question_id"] == ref)
        src, _ = config_analysis_source_questions([row], modern.question_images,
            curriculum_volume_id="bnu24-math-g8-upper", volume={})
        incoming = src[0].question
        assert incoming.answer_semantic_source == "text"
        from question_bank.training_criteria.adapters import model_question_material
        assert "_original_pdf_answer_crop" not in json.dumps(model_question_material(incoming))
        match = _reused_analysis_items(db, data_root=root, sources=src, decisions=[replace(decision, question_id=ref)],
            operation_id="TEST-pdf-original-answer")[ref]
        if can_reuse:
            assert match.reused_from_question_id == bank_id and match.solution_evidence.parts[0].canonical_answer == "37"
        else:
            assert isinstance(match, DeferredAnalysisFailure), ref


def _analysis_inputs(service, session_id, source):
    """Inspect actual question text and image bytes without exposing them in fee estimates."""
    from backend.jobs.config_generation import config_analysis_source_questions
    from question_bank.training_criteria.adapters import model_question_material

    record = service.load_for_generation(session_id=session_id, source_id=source["source_id"],
                                         source_revision=source["source_revision"])
    prepared = service.prepare_generation_input(record, [], "batched")
    inputs, _ = config_analysis_source_questions(prepared.confirmed_blocks, prepared.question_images,
                                                 curriculum_volume_id="bnu24-math-g8-upper", volume={})
    return {
        item.source_question_ref: {
            **model_question_material(item.question),
            "question_images": [image.content for image in item.question.images if image.role == "question"],
            "answer_images": [image.content for image in item.question.images if image.role == "answer"],
        }
        for item in inputs
    }


def _check_same_word_pdf_material(client, service, session_id, root):
    import base64
    import re
    import sqlite3
    from io import BytesIO
    import fitz
    from docx import Document
    from PIL import Image, ImageChops, ImageDraw, ImageStat
    from backend.api.schemas.config import ConfigSourceResponse
    from backend.jobs.config_generation import config_analysis_source_questions
    from question_bank.document_pipeline.word_renderer import SharedWordQuestionRenderer
    from question_bank.importers.batch_importer import ScannedPaper, import_scanned_papers
    from question_bank.training_criteria.analysis import PlannedAnalysisBatch
    from question_bank.training_criteria.adapters import _combined_prompt, QuestionAnalysisInputLoader

    angle = Document().add_paragraph()
    assert not SharedWordQuestionRenderer().add_to_paragraph(angle, r"$\angle ABC=60°$", question_id="1")
    assert "<m:t>°</m:t>" in angle._p.xml

    drawing = Image.new("RGB", (92, 64), "white")
    ImageDraw.Draw(drawing).polygon([(5, 4), (5, 58), (84, 58)], outline="black", width=3)
    picture = BytesIO()
    drawing.save(picture, "PNG")
    stem = "1. （4分）看图求值。"
    first = "（1）已知关系式"
    second = "（2）求当 x=3 时的函数值。"
    doc = Document()
    doc.add_paragraph("一、解答题（共2小题，每小题5分）")
    doc.add_paragraph(stem)
    paragraph = doc.add_paragraph(first)
    assert not SharedWordQuestionRenderer().add_to_paragraph(paragraph, "$y=x+2$", question_id="1")
    assert "<m:oMath" in paragraph._p.xml
    doc.add_picture(BytesIO(picture.getvalue()))
    doc.add_paragraph(second)
    doc.add_picture(BytesIO(picture.getvalue()))
    blob = BytesIO()
    doc.save(blob)
    with fitz.open() as pdf:
        page = pdf.new_page()
        for y, value in [(44, "一、解答题（每小题4分）"), (70, "1. 看图求值。"),
                         (105, first+"y=x+2"), (210, second)]:
            page.insert_text((75, y), value, fontname="china-s")
        for y in [120, 225]:
            page.insert_image(fitz.Rect(75,y,167,y+64), stream=picture.getvalue())
        paper_pdf = pdf.tobytes()
    with fitz.open() as pdf:
        page = pdf.new_page()
        page.insert_text((75, 70), "1. （1）y=x+2 （2）5", fontname="china-s")
        key = pdf.tobytes()

    def actual_input(q):
        schema = {"properties":{"results":{"items":{"properties":{}}}}}
        parts = _combined_prompt(PlannedAnalysisBatch((q,), 0, 0), "combined", schema)[-1]["content"]
        assert "[[IMAGE:" not in parts[0]["text"] and str(root) not in parts[0]["text"]
        data = json.loads(parts[0]["text"])["questions"][0]["question"]
        def flatten(value):
            return re.sub(r"[\s{}\\$]", "", value)
        body = flatten(data["question_text"])
        assert body.count("4分") == 1 and "5分" not in body
        assert all(s in body for s in ("（1）", "y=x+2", "（2）", "x=3"))
        assert body.count("〔题图1〕") == 2
        assert body.index("〔题图1〕") < body.index("（2）") < body.rindex("〔题图1〕")
        assert "y=x+2" in flatten(data["answer_text"]) and "5" in data["answer_text"]
        attached, = [p["image_url"] for p in parts if p["type"] == "input_image"]
        im = Image.open(BytesIO(base64.b64decode(attached.split(",",1)[1]))).convert("L")
        def shape(im):
            mask = im.point(lambda value: 255 if value < 150 else 0)
            return mask.crop(mask.getbbox()).resize((64,48))
        diff = ImageChops.difference(shape(im), shape(drawing.convert("L")))
        assert ImageStat.Stat(diff).mean[0] < 22
        return body, flatten(data["answer_text"])

    results = []
    for kind, paper in (("docx", blob.getvalue()), ("pdf", paper_pdf)):
        response = client.post(f"/api/sessions/{session_id}/config/sources", content=paper+key,
            headers={"x-upload-filename": "TEST-equal."+kind, "x-answer-filename": "key.pdf",
                     "x-answer-size": str(len(key))})
        assert response.status_code == 201, response.text
        row = response.json()
        req = {"source_id": row["source_id"], "source_revision": row["source_revision"],
               "sync_to_question_bank": True, "curriculum_volume_id": "bnu24-math-g8-upper"}
        if kind == "pdf":
            assert row["printed_question_count"] is None
            for url in ("generation-preview", "generate-from-source"):
                for count, reason in (({}, "按原卷"), ({"expected_question_count": 2}, "缺第 2 题")):
                    blocked = client.post(f"/api/sessions/{session_id}/config/{url}", json={**req, **count})
                    assert blocked.status_code == 422 and blocked.json()["error"]["details"]["reason"] == "question_count_unconfirmed", blocked.text
                    assert reason in blocked.json()["error"]["message"]
            req["expected_question_count"] = 1
        else:
            assert row["printed_question_count"] == 2 and len(row["questions"]) == 1
        preview = client.post(f"/api/sessions/{session_id}/config/generation-preview", json=req)
        assert preview.status_code == 200 and preview.json()["analysis_request_estimate"] == 1, preview.text
        assert preview.json()["link_plan"] == {
            "question_count": 1, "request_limit": 2, "completion_version": 1, "classification_request_limit": 1,
        }
        assert "materials" not in preview.json()
        legacy = client.post(f"/api/sessions/{session_id}/config/generation-preview?include_material=true", json=req)
        assert legacy.status_code == 200 and "materials" not in legacy.json()
        uploaded = service.load_for_generation(session_id=session_id, source_id=row["source_id"],
                                               source_revision=row["source_revision"])
        assert row == ConfigSourceResponse.model_validate(uploaded.public_snapshot()).model_dump(mode="json")
        uploaded.require_analysis_layout()
        prepared = service.prepare_generation_input(uploaded, [], "batched")
        sources, _ = config_analysis_source_questions(prepared.confirmed_blocks, prepared.question_images,
                      curriculum_volume_id="bnu24-math-g8-upper", volume={})
        result = actual_input(sources[0].question)
        for role in ("question", "answer"):
            shown = [client.get(asset["asset_url"]).content for asset in row["assets"]
                     if asset["question_id"] == "Q1" and asset["asset_kind"] == role]
            assert shown == [image.content for image in sources[0].question.images if image.role == role]
        bank = root / ("test-material-"+kind)
        db = bank / "databases/questions.db"
        imported = import_scanned_papers([ScannedPaper(str(uploaded.private_source_path),kind)], db,
            data_root=bank, source_answers=uploaded.bank_source_material()).files[0]
        assert imported.imported, imported.message
        with sqlite3.connect(db) as conn:
            qid, = conn.execute("SELECT id FROM questions WHERE paper_id=?", (imported.paper_id,)).fetchone()
        saved, = QuestionAnalysisInputLoader(db_path=db,data_root=bank).load([qid])
        assert actual_input(saved) == result
        results.append(result)
        if kind == "docx":
            with pytest.MonkeyPatch.context() as damaged:
                damaged.setattr("backend.document_parsing.docx._extract_rich_question_blocks", lambda *a,**kw: None)
                damaged.setattr("backend.api.routers.config._submit_config_generation",
                                lambda *a,**kw: pytest.fail("Word equations were lost before the paid queue"))
                converted = client.post(f"/api/sessions/{session_id}/config/sources",content=paper+key,
                    headers={"x-upload-filename":"fallback.docx","x-answer-filename":"key.pdf","x-answer-size":str(len(key))})
                assert converted.status_code == 201,converted.text
                broken = {**req, "expected_question_count":1, **{k:converted.json()[k] for k in ("source_id","source_revision")}}
                for op in ("generation-preview","generate-from-source"):
                    response = client.post(f"/api/sessions/{session_id}/config/{op}",json=broken)
                    assert response.status_code==422 and "Word 原件含公式" in response.json()["error"]["message"],response.text
    assert results[0] == results[1]
    # Exercise both real request builders through a recording local transport.
    from types import SimpleNamespace
    from backend.jobs.knowledge_link_job import build_knowledge_link_gateway
    from question_bank.training_criteria.adapters import model_question_material
    calls = []
    def receive(**options):
        calls.append(options["kwargs"]["input"])
        return SimpleNamespace(output_text='{"questions":[]}', model="TEST-local", usage=None)
    fake = SimpleNamespace(mock_mode=False, model="TEST-local",
        _protocol_adapter=lambda: SimpleNamespace(responses=receive))
    gateway = build_knowledge_link_gateway(fake, data_root=bank)
    item = {"question_id": qid, "evidence_version_id": "fixture", "candidates": [], **model_question_material(saved)}
    for mode in ("missing_links", "intake_completion"):
        request = {"mode": mode, "questions": [item], "candidate_catalogs": {}, "request_id": "fixture-"+mode}
        with pytest.raises(ValueError, match="尚未发送"):
            gateway(request)
        assert len(calls) == int(mode == "intake_completion")
        gateway(request, material_images={qid: saved.images})
        sent = calls[-1][0]["content"]
        assert [p["image_url"] for p in sent if p["type"] == "input_image"] == [im.data_url() for im in saved.images]
        assert item["question_text"] in sent[0]["text"] or json.dumps(item["question_text"],ensure_ascii=False)[1:-1] in sent[0]["text"]
        assert "[[IMAGE:" not in sent[0]["text"]
        gateway(request)  # Re-open an already received reply without rereading any media or sending.
        assert gateway.reused_saved_response
    assert len(calls) == 2
    _check_completion_batch_budget(db, bank)


def _check_pdf_answer_marker_after_page_break():
    import fitz

    from backend.document_parsing.rubric_auto_cropper import locate_pdf_question_regions

    for competing_marker in (False, True):
        with fitz.open() as pdf:
            pages = (
                [(50, 70, "1. 第一题"), (50, 120, "2. 第二题"), (50, 170, "3. 第三题")],
                [(50, 45, "参考答案"), (50, 85, "1. 第一题答案")],
                [(155, 80, "1. 前一题中的式子"), (155, 115, "1. 式子的下一行"),
                 (50, 175, "2. 第二题答案"), (240, 220, "2. 缩进的算式")],
                [(50, 85, "3. 第三题答案")],
            )
            if competing_marker:
                pages[2].append((50, 260, "2. 同样位置的第二题标记"))
                pages[2].append((155, 290, "1. 再一行算式"))
            for lines in pages:
                page = pdf.new_page(width=540, height=720)
                for x, y, text in lines:
                    page.insert_text((x, y), text, fontname="china-s", fontsize=10)
            layout = locate_pdf_question_regions(pdf)
        answer_ids = [qid for _, qid, _ in layout["answer_marks"]]
        assert answer_ids == (["Q1", "Q3"] if competing_marker else ["Q1", "Q2", "Q3"])
        assert any("疑似第 2 题" in issue for issue in layout["issues"]) == competing_marker


def _check_pdf_calculation_grid(tmp_path):
    from io import BytesIO

    import fitz
    from docx import Document

    from backend.answer_regions.answer_region_auto_proposal import propose_answer_regions
    from backend.answer_regions.answer_region_models import load_question_binding_catalog
    from backend.config_generation.printed_score_marks import read_printed_scores
    from backend.config_workspace.sources import _paired_pdf_answers
    from backend.media.annotation_renderer import _resolve_score_box_anchors
    from backend.reporting.original_paper_exporter import detect_printed_question_anchors
    from backend.document_parsing.docx import parse_docx_question_blocks
    from backend.document_parsing.pdf_material import read_pdf_material
    from backend.document_parsing.question_blocks import printed_paper_question_count, printed_question_scores
    from backend.document_parsing.rubric_auto_cropper import (
        extract_pdf_question_images, locate_pdf_question_regions, parse_pdf_question_blocks,
    )

    word = Document()
    for line in ("一、算一算（共3小题，每小题3分）", "（1）x+y    （2）x-y", "2.25z", "（3）xy",
                 "二、解答题（共2题）", "1. Explain", "2. Check"):
        word.add_paragraph(line)
    data = BytesIO()
    word.save(data)
    parts = parse_docx_question_blocks(data.getvalue(), temporary_root=tmp_path, preserve_preview_xml=True)
    assert printed_paper_question_count("\n".join(p.text for p in word.paragraphs)) == 3
    assert [p["question_id"] for p in parts] == ["Q1", "Q2", "Q3"]
    assert printed_question_scores(parts) == {"Q1": 9}
    assert "2.25z" in parts[0]["question_text"] and "（3）xy" in parts[0]["question_text"]
    assert parts[1]["question_text"] == "Explain" and parts[2]["question_text"] == "Check"

    with fitz.open() as pdf:
        page = pdf.new_page()
        page.insert_text((40, 65), "一、计算题（4分一题）", fontname="china-s")
        for first in (1, 4, 7):
            numbers = range(first, min(first + 3, 9))
            y = 102 + (first - 1) * 28
            row = (" " * 32).join(f"({n}) x + y = {20+n}" for n in numbers)
            page.insert_text((40, y), row)
            for n in numbers:
                page.insert_text((62 + (n - first) * 167, y + 20), f"x - y = {40+n}")
        page.insert_text((40, 317), "1.25z")
        page.insert_text((40, 387), "二、解答题", fontname="china-s")
        page.insert_text((40, 426), "1. Solve these equations.")
        page.insert_text((55, 456), "(1) Find x.")
        page.insert_text((40, 545), "2. Explain your answer.")
        page.insert_text((260, 780), "第1页共1页", fontname="china-s")
        page.insert_text((40, 811), "Hidden producer metadata", fontsize=8, render_mode=3)

        regions = locate_pdf_question_regions(pdf)
        blocks = parse_pdf_question_blocks(regions, source_only=True)
        assert [block["question_id"] for block in blocks] == ["Q1", "Q2", "Q3"]
        assert not regions["issues"]
        assert "(1) Find x." in blocks[1]["question_text"]
        assert regions["body_bounds"][0][3] < 780
        positions = {}
        assets = extract_pdf_question_images(pdf, blocks, question_regions=regions, crop_positions=positions)
        assert set(assets) == {block["question_id"] for block in blocks}
        assert all(entry["question"] for entry in assets.values())
        for block in blocks:
            block["pdf_regions"] = positions[block["question_id"]]
        read_pdf_material(pdf, blocks, "question", lambda *_: "test-image")
        assert printed_question_scores(blocks) == {"Q1": 32}
        total, scores = read_printed_scores(blocks[0])
        assert total == 32 and {n: p.total for n, p in scores.items()} == {n: 4 for n in range(1, 9)}
        parts = re.split(r"[（(]\s*\d+\s*[）)]", blocks[0]["question_text"])[1:]
        assert len(parts) == 8
        assert "1.25z" in parts[6]
        for n, part in enumerate(parts, 1):
            assert f"x + y = {20+n}" in part and f"x - y = {40+n}" in part
            assert part.count("x + y") == part.count("x - y") == 1
        assert blocks[1]["question_text"].startswith("Solve these equations.")
        assert blocks[2]["question_text"].startswith("Explain your answer.")

        # A confirmed parent with eight scored parts gets one box. The printed
        # 1 below it must be bound to the next parent, even across a page break.
        rubric_path = tmp_path / "grouped-rubric.json"
        rubric_path.write_text(json.dumps({"questions": [
            {"question_id": "Q1", "parts": [{"part_id": f"Q1(P{n})"} for n in range(1, 9)]},
            {"question_id": "Q2"}, {"question_id": "Q3"},
        ]}), encoding="utf-8")
        catalog = load_question_binding_catalog(rubric_path)
        images = {side: tmp_path / f"grouped-{side}.png" for side in ("front", "back")}
        page.get_pixmap().save(images["front"])
        pdf.new_page(width=560, height=820).get_pixmap().save(images["back"])

        def line(x, y, text):
            return ([[x, y], [x+90, y], [x+90, y+14], [x, y+14]], text, .99)

        front = [line(80, 18, "班级"), line(240, 18, "姓名"), line(40, 65, "一．计算题"),
                 *(line(40+n%3*167, 102+n//3*84, f"（{n+1}）x+y") for n in range(8)),
                 line(40, 317, "1.25z"), line(40, 387, "二、解答题"), line(40, 426, "1．Solve"),
                 line(55, 456, "(1) Find x.")]
        back = [line(40, 54, "2. Explain")]

        def ocr(image):
            if image.shape[1] < 500:
                return []
            return front if image.shape[1] == 595 else back

        proposal = propose_answer_regions(images, catalog, ocr_engine=ocr)
        assert proposal["missing_question_ids"] == []
        boxes = {r["mapped_question_id"]: r for r in proposal["regions"]}
        assert boxes["Q1"]["y"] < 102 < 270 < boxes["Q1"]["y"] + boxes["Q1"]["h"]
        assert 300 < boxes["Q2"]["y"] < 426 and boxes["Q2"]["page"] == "front"
        assert boxes["Q3"]["page"] == "back"
        awarded = {qid: {"score_awarded": 3} for qid in ("Q1", "Q2", "Q3")}
        anchors = detect_printed_question_anchors(images, list(awarded), ocr_engine=ocr)
        marks = _resolve_score_box_anchors(proposal["regions"], awarded, anchors)
        assert marks["Q1"]["y"] < 102 and marks["Q2"]["y"] > 300 and marks["Q3"]["page"] == "back"

        front[2:12] = [line(40, 65, "一、计算题"), line(40, 112, "1. Calculate"),
                       line(40, 169, "（1）x+y"), line(40, 242, "（2）x-y")]
        front[-2] = line(40, 426, "2. Solve")
        back[0] = line(40, 54, "3. Explain")
        numbered = propose_answer_regions(images, catalog, ocr_engine=ocr)
        assert not numbered["missing_question_ids"]
        assert [r["mapped_question_id"] for r in numbered["regions"]] == ["__student_name__", "Q1", "Q2", "Q3"]

        with fitz.open() as key:
            key.new_page().insert_text((40, 75), "1. Existing answer")
            with pytest.raises(ConfigSourceParseError, match="题号可能对应不同分节"):
                _paired_pdf_answers(key, blocks, None)


def _check_pdf_native_equation_system():
    import fitz

    from backend.document_parsing.pdf_material import read_pdf_material
    from question_bank.document_pipeline.math_omml import parse_restricted_latex

    with fitz.open() as pdf:
        page = pdf.new_page(width=370, height=200)
        page.insert_text((47, 80), "(1) {")
        page.insert_text((75, 62), "3x-2", fontsize=9)
        page.draw_line((74, 68), (95, 68), width=.5)
        page.insert_text((82, 78), "7", fontsize=9)
        page.insert_text((99, 71), "+y=8")
        page.insert_text((75, 94), "x-y=6")
        block = {"question_id": "Q1", "pdf_grid_cell": True,
                 "pdf_regions": {"question": [{"page": 1, "bbox": [41, 48, 155, 113]}]}}
        read_pdf_material(pdf, [block], "question", lambda *_: "test-image")
        formula = r"$\begin{cases}\frac{3x-2}{7}+y=8\\x-y=6\end{cases}$"
        assert block["question_text"].strip() == formula
        assert not block["image_paths"]
        parse_restricted_latex(formula)

        page = pdf.new_page(width=460, height=200)
        page.insert_text((32, 83), "1. 已知方程组", fontname="china-s")
        page.insert_text((120, 83), "{")
        page.insert_text((125, 76), "p+q=8")
        page.insert_text((125, 90), "2p-q=1")
        page.insert_text((164, 83), "和", fontname="china-s")
        page.insert_text((184, 83), "{")
        page.insert_text((189, 76), "p+aq=b")
        page.insert_text((189, 90), "ap-q=4")
        page.insert_text((237, 83), "有相同的解。", fontname="china-s")
        page.insert_text((43, 124), "(1) 求出这个解。", fontname="china-s")
        page.insert_text((43, 155), "(2) 求出常数。", fontname="china-s")
        stem = {"question_id": "Q1", "pdf_regions": {"question": [{"page": 2, "bbox": [25, 58, 360, 175]}]}}
        read_pdf_material(pdf, [stem], "question", lambda *_: "test-image")
        left = r"$\begin{cases}p+q=8\\2p-q=1\end{cases}$"
        right = r"$\begin{cases}p+aq=b\\ap-q=4\end{cases}$"
        assert re.search(re.escape(left) + r"\s*和\s*" + re.escape(right), stem["question_text"])
        assert "(1)" in stem["question_text"] and "(2)" in stem["question_text"]
        assert not stem["image_paths"] and not stem.get("material_issues")


def _check_pdf_shared_stem_table():
    import fitz

    from backend.document_parsing.pdf_material import read_pdf_material

    with fitz.open() as pdf:
        page = pdf.new_page(width=400, height=200)
        page.insert_text((38, 45), "1. 资料如右表所示。", fontname="china-s")
        page.insert_text((43, 78), "(1) 求第一组数值。", fontname="china-s")
        page.insert_text((43, 114), "(2) 求第二组数值。", fontname="china-s")
        page.draw_rect(fitz.Rect(258, 53, 353, 131))
        page.draw_line((258, 95), (353, 95))
        page.draw_line((303, 53), (303, 131))
        page.insert_text((272, 78), "A")
        page.insert_text((314, 78), "B")
        page.insert_text((272, 116), "5")
        page.insert_text((314, 116), "x²+1")
        table = {"kind": "table", "text": "|A|B|\n|5|x²+1|", "bbox": (.645, .265, .8825, .655)}
        block = {"question_id": "Q1", "question_text": "资料如右表所示。\n(1) 求第一组数值。\n(2) 求第二组数值。",
                 "pdf_regions": {"question": [{"page": 1, "bbox": [30, 26, 370, 150]}]}}
        read_pdf_material(pdf, [block], "question", lambda *_: "test-image", recognized={0: [table]},
                          complete_question_crops={"Q1"})
        assert block["semantic_source"] == "text"
        assert block["question_text"].count("<table>") == 1
        assert "<td>$x^{2}+1$</td>" in block["question_text"]
        assert not block.get("image_paths") and not block.get("material_issues")
        assert "(1)" in block["question_text"] and "(2)" in block["question_text"]


def _check_whole_paper_receipt_numbering(client, service, session_id, monkeypatch):
    import fitz

    with fitz.open() as pdf:
        page = pdf.new_page(width=440, height=365)
        page.insert_text((38, 50), "一、计算题", fontname="china-s")
        page.insert_text((38, 89), "(1) p+q=8")
        page.insert_text((220, 89), "(2) p-q=2")
        page.insert_text((38, 137), "二、解答题", fontname="china-s")
        page.insert_text((38, 180), "1. 求出 p 的值。", fontname="china-s")
        page.insert_text((38, 250), "2. 检验 q 的值。", fontname="china-s")
        paper = pdf.tobytes()

    calls = []
    numbers = (1, 2, 1, 2)

    def read(*_args, token, record_attempt, **_kwargs):
        record_attempt(1)
        calls.append(token)
        result = {"paper_title": "TEST", "declared_total": 2, "general_notes": [],
            "questions": [{"number": n, "kind": "解答题", "max_score": None,
                "question_pages": [1], "answer_pages": [], "figures": [],
                "question_lines": lines, "answer_lines": []}
                for n, lines in zip(numbers, (["$p+q=8$"], ["$p-q=2$"],
                    ["求出 p 的值。", "|变量|值|", "|$|p|$|4|"], ["检验 q 的值。"]))]}
        return {"status": "completed", "finish_reason": "stop", "raw": json.dumps(result)}

    base = f"/api/sessions/{session_id}/config"
    endpoint = base + "/sources"
    previous = client.get(endpoint + "/active")
    headers = {"x-upload-filename": "sections.pdf", "x-source-read-token": "7" * 32}
    receive = {**headers, "x-source-read-receive-only": "1"}
    with monkeypatch.context() as patch:
        patch.setattr("backend.config_workspace.whole_paper_read.request_read", read)
        missing = client.post(endpoint, content=paper, headers=receive)
        assert missing.status_code == 422 and "找不到本次识读回执" in missing.json()["error"]["message"]
        assert calls == []
        pending = client.post(endpoint, content=paper, headers=headers)
        assert pending.status_code == 422
        assert pending.json()["error"]["details"]["reason"] == "whole_paper_question_count"
        wrong = client.post(endpoint, content=paper, headers={**receive, "x-source-read-question-count": "4"})
        assert wrong.status_code == 422 and wrong.json()["error"]["details"]["reason"] == "whole_paper_question_count"
        assert client.get(endpoint + "/active").status_code == previous.status_code
        if previous.is_success:
            assert client.get(endpoint + "/active").json() == previous.json()
        adopted = client.post(endpoint, content=paper, headers={**receive, "x-source-read-question-count": "3"})
        assert adopted.status_code == 201, adopted.text
        source = adopted.json()
        assert source["read_method"] == "whole_paper"
        assert [q["question_id"] for q in source["questions"]] == ["Q1", "Q2", "Q3"]
        material = _analysis_inputs(service, session_id, source)
        first = material["Q1"]["question_text"]
        assert "（1）" in first and "（2）" in first and "p+q=8" in first and "p-q=2" in first
        question = material["Q2"]["question_text"]
        assert "求出 p" in question and "$|p|$ | 4" in question
        assert calls == [headers["x-source-read-token"]]

        numbers = (1, 2, 2, 1)
        bad = client.post(endpoint, content=paper, headers={**headers, "x-source-read-token": "8" * 32})
        assert bad.status_code == 422 and "题号有缺漏、重复或顺序冲突" in bad.json()["error"]["message"]
        assert client.get(endpoint + "/active").json() == source


def _upload_synthetic_scan(client, session_id, monkeypatch):
    from types import SimpleNamespace

    import fitz

    with fitz.open() as original:
        page = original.new_page(width=390, height=395)
        page.insert_text((35, 56), "1. Find the value.")
        page.insert_text((48, 103), "x+y=3")
        page.draw_rect(fitz.Rect(43, 138, 202, 196))
        page.draw_line((43, 166), (202, 166))
        page.draw_line((121, 138), (121, 196))
        for x, y, text in ((55, 155, "A"), (133, 155, "B"), (55, 185, "x+1"), (133, 185, "y²+1")):
            page.insert_text((x, y), text)
        page.draw_circle((300, 159), 22)
        page.insert_text((35, 276), "2. Explain the result.")
        page.insert_text((48, 322), "x+y=4")
        with fitz.open() as raster:
            target = raster.new_page(width=390, height=395)
            target.insert_image(target.rect, pixmap=page.get_pixmap(matrix=fitz.Matrix(2, 2)))
            source = raster.tobytes()

    def item(kind, box, text):
        x0, y0, x1, y1 = box
        return {"kind": kind, "bbox": (x0/390, y0/395, x1/390, y1/395), "text": text,
                **({"confidence": .99} if kind == "scan_line" else {})}

    headings = [
        item("text", (33, 45, 134, 63), "1. Find the value."),
        item("text", (33, 265, 153, 283), "2. Explain the result."),
    ]
    records = [
        *headings,
        *(dict(row, kind="scan_line", confidence=.99) for row in headings),
        item("text", (45, 91, 97, 109), "$$x+y=3$$"),
        item("scan_line", (45, 91, 97, 109), "x+y=3"),
        item("table", (40, 135, 205, 199), "|A|B|\n|---|---|\n|x+1|y²+1|"),
        item("scan_line", (53, 145, 144, 161), "A B"),
        item("scan_line", (53, 175, 162, 191), "x+1 y²+1"),
        item("image", (275, 134, 325, 184), ""),
        item("text", (45, 310, 97, 329), "$$x+y=9$$"),
        item("scan_line", (45, 310, 97, 329), "x+y=4"),
    ]
    with monkeypatch.context() as local:
        local.setattr("question_bank.importers.batch_importer._extract_paper", lambda _path, **_kw:
                      SimpleNamespace(text="1. Find the value.\n2. Explain the result.",
                                      pdf_layout={"pages": {0: headings}, "material_pages": {0: records}}))
        url = f"/api/sessions/{session_id}/config"
        uploaded = client.post(f"{url}/sources", content=source, headers={"x-upload-filename": "scan-reviews.pdf"})
    assert uploaded.status_code == 201, uploaded.text
    return uploaded.json()


def _check_scanned_pdf_review(client, session_id, monkeypatch, tmp_path):
    from contextlib import closing
    import sqlite3

    from question_bank.importers.batch_importer import ScannedPaper, import_scanned_papers

    url = f"/api/sessions/{session_id}/config"
    initial = _upload_synthetic_scan(client, session_id, monkeypatch)
    first, second = initial["questions"]
    assert first["scan_review"]["issues"] == []
    assert second["scan_review"]["issues"]
    assert "$x+1$" in first["scan_review"]["draft"]
    assert first["scan_review"]["draft"].count("[[图1]]") == 1
    source_id, revision = initial["source_id"], initial["source_revision"]
    stem_url = f"{url}/sources/{source_id}/questions/Q2/assets/question"
    assert client.get(stem_url).status_code == 200
    preview = {"source_id": source_id, "source_revision": revision, "expected_question_count": 2,
               "curriculum_volume_id": "bnu24-math-g8-upper"}
    assert client.post(f"{url}/generation-preview", json=preview).status_code == 422
    review_url = f"{url}/sources/{source_id}/questions/Q2/scan-review"
    assert client.put(review_url, json={"source_revision": revision, "draft": "$x+y=4"}).status_code == 422
    saved = client.put(review_url, json={"source_revision": revision, "draft": "Explain the result.\n$x+y=4$"})
    assert saved.status_code == 200, saved.text
    current = saved.json()
    assert current["source_revision"] != revision
    assert current["questions"][1]["scan_review"]["issues"] == []
    assert client.put(review_url, json={"source_revision": revision, "draft": "$x+y=5$"}).status_code == 409
    assert client.get(f"{url}/sources/active").json()["source_revision"] == current["source_revision"]
    assert client.post(f"{url}/generation-preview", json=preview).status_code == 409
    preview["source_revision"] = current["source_revision"]
    estimate = client.post(f"{url}/generation-preview", json=preview)
    assert estimate.status_code == 200, estimate.text
    service = ConfigSourceService(tmp_path / "uploaded")
    material = _analysis_inputs(service, session_id, preview)
    assert "$x+y=4$" in material["Q2"]["question_text"]
    assert "A | B" in material["Q1"]["question_text"] and "$x+1$ | $y^{2}+1$" in material["Q1"]["question_text"]
    assert len(material["Q1"]["question_images"]) == 1 and not material["Q2"]["question_images"]
    record = service.load_for_generation(session_id=session_id, source_id=source_id, source_revision=preview["source_revision"])
    bank_root = tmp_path / "scan-review-bank"
    bank = bank_root / "databases" / "questions.db"
    imported = import_scanned_papers(
        [ScannedPaper(str(record.private_source_path), "pdf")], bank,
        data_root=bank_root, source_answers=record.bank_source_material(),
    ).files[0]
    assert imported.imported, imported.message
    with closing(sqlite3.connect(bank)) as conn:
        first, second = conn.execute("SELECT question_text, image_paths FROM questions ORDER BY id").fetchall()
    assert "<table>" in first[0] and "$x+1$" in first[0] and "$y^{2}+1$" in first[0]
    assert len(json.loads(first[1])) == 1
    assert "$x+y=4$" in second[0] and not json.loads(second[1] or "[]")
    without_figure = initial["questions"][0]["scan_review"]["draft"].replace("[[图1]]", "")
    revised = client.put(f"{url}/sources/{source_id}/questions/Q1/scan-review",
                         json={"source_revision": current["source_revision"], "draft": without_figure})
    assert revised.status_code == 200, revised.text
    preview["source_revision"] = revised.json()["source_revision"]
    assert client.post(f"{url}/generation-preview", json=preview).status_code == 200
    assert not _analysis_inputs(service, session_id, preview)["Q1"]["question_images"]


def _check_subpart_material(client, service, session_id, monkeypatch, tmp_path):
    from io import BytesIO
    import re
    from types import SimpleNamespace
    import fitz
    from docx import Document
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from docx.shared import Pt
    from PIL import Image, ImageDraw
    from question_bank.parsers.type_detector import source_question_tasks

    stem = (
        "【概念解读】定义已给出，请回答下列问题：\n"
        "【应用】（1）写出一个例子。\n"
        "【拓展】（2）说明理由。"
    )
    assert [task.label for task in source_question_tasks(stem)] == ["应用（1）", "拓展（2）"]
    with_question = stem.replace("定义已给出，", "计算这个值，然后")
    assert [task.label for task in source_question_tasks(with_question)] == ["概念解读", "应用（1）", "拓展（2）"]
    statements = "下列说法：①甲成立；②乙成立；③丙成立；④丁成立。正确的序号为____。"
    assert [(t.label, t.answer_count) for t in source_question_tasks(statements)] == [("", 1)]
    assert [t.label for t in source_question_tasks("①填____；②填____；③证明结论；④选择 A.甲 B.乙 C.丙 D.丁")] == list("①②③④")

    # Two different formula images, with unique colours to detect a swapped or shared attachment.
    def picture(text, colour):
        image = Image.new("RGB", (82, 18), "white")
        ImageDraw.Draw(image).text((2, 1), text, fill=colour)
        stream = BytesIO()
        image.save(stream, "PNG")
        return stream.getvalue()

    images = [picture("x + 12", "red"), picture("T = 7/9", "blue")]
    docs = {}
    def sample(kind, joined):
        labels = ("（2）猜想", "（3）计算")
        if kind == "docx":
            doc = Document()
            doc.add_paragraph("1. （8分）完成下列各问。")
            for i, label in enumerate(labels):
                p = doc.add_paragraph(label)
                shape = p.add_run().add_picture(BytesIO(images[i]), width=Pt(41))
                if joined and i == 0:
                    shape._inline.tag = qn("wp:anchor")
                    position = OxmlElement("wp:positionV")
                    position.set("relativeFrom", "page")
                    shape._inline.insert(0, position)
            blob = BytesIO()
            doc.save(blob)
            return blob.getvalue()
        with fitz.open() as pdf:
            page = pdf.new_page(width=320, height=190)
            lines = [(40, "1. （8分）完成下列各问。"), (83, labels[0]), (109, labels[1])]
            for y, line in lines:
                page.insert_text((28, y), line, fontname="china-s", fontsize=12)
            graphic = Image.new("RGB", (82, 70), "white")
            for i, blob in enumerate(images):
                graphic.paste(Image.open(BytesIO(blob)), (0, i*52))
            if joined:
                ImageDraw.Draw(graphic).line((25, 5, 25, 66), fill="black", width=3)
            blob = BytesIO()
            graphic.save(blob, "PNG")
            page.insert_image(fitz.Rect(105, 75, 146, 110), stream=blob.getvalue())
            content = pdf.tobytes()
            docs[content] = SimpleNamespace(text="\n".join(t for _,t in lines), pdf_layout={"pages": {}})
            return content

    url = f"/api/sessions/{session_id}/config"
    with monkeypatch.context() as local:
        local.setattr("question_bank.importers.batch_importer._extract_paper", lambda path, **kw: docs[path.read_bytes()])
        local.setattr("backend.api.routers.config._submit_config_generation", lambda *a, **kw: pytest.fail("ambiguous subparts reached the paid queue"))
        for kind in ("docx", "pdf"):
            for joined in (False, True):
                response = client.post(url+"/sources", content=sample(kind, joined),
                                       headers={"x-upload-filename": "parts."+kind})
                assert response.status_code == 201, response.text
                row = response.json()
                req = {k:row[k] for k in ("source_id", "source_revision")}
                req["expected_question_count"] = 1
                intake = {**req, "sync_to_question_bank": True}
                with_term = {**intake, "curriculum_volume_id": "bnu24-math-g8-upper"}
                preview = client.post(url+"/generation-preview", json=with_term)
                if kind == "pdf" and joined:
                    for blocked in (preview, client.post(url+"/generate-from-source", json=with_term)):
                        assert blocked.status_code == 422, (kind, blocked.text)
                        message = blocked.json()["error"]["message"]
                        assert all(s in message for s in ("第 1 题", "第（2）问", "第（3）问")), message
                    continue
                assert preview.status_code == 200, preview.text
                for operation in ("generation-preview", "generate-from-source"):
                    missing_term = client.post(url + "/" + operation, json=intake)
                    assert missing_term.status_code == 422 and "所属教学学期" in missing_term.json()["error"]["message"]
                material = _analysis_inputs(service, session_id, row)["Q1"]
                body = material["question_text"]
                refs = re.findall(r"〔题图(\d+)〕", body)
                assert refs == ["1", "2"] and body.index("猜想") < body.index("〔题图1〕") < body.index("计算") < body.index("〔题图2〕"), body
                assert len(material["question_images"]) == len(refs)
                for i, data in enumerate(material["question_images"]):
                    pixels = list(Image.open(BytesIO(data)).convert("RGB").getdata())
                    assert any(r-b > 80 for r, g, b in pixels) == (i == 0)
                    assert any(b-r > 80 for r, g, b in pixels) == (i == 1)

        answer = sample("pdf", True)
        paired = client.post(url+"/sources", content=sample("pdf", False)+answer, headers={
            "x-upload-filename": "paper.pdf", "x-answer-filename": "answer.pdf", "x-answer-size": str(len(answer)),
        })
        assert paired.status_code == 201, paired.text
        row = paired.json()
        assert any("完整答案图" in warning for warning in row["questions"][0]["parse_warnings"])
        material = _analysis_inputs(service, session_id, row)["Q1"]
        answer_image, = material["answer_images"]
        assert "猜想" not in material["answer_text"] and "计算" not in material["answer_text"]
        pixels = Image.open(BytesIO(answer_image)).convert("RGB").getdata()
        assert any(r-b > 80 for r, g, b in pixels) and any(b-r > 80 for r, g, b in pixels)

    _check_pdf_answer_marker_after_page_break()
    _check_pdf_calculation_grid(tmp_path)
    _check_pdf_native_equation_system()
    _check_pdf_shared_stem_table()
    _check_scored_formula_order(client, service, session_id, monkeypatch)


def _check_word_floating_ownership(client, session_url, tmp_path, monkeypatch):
    from io import BytesIO

    import fitz
    from docx import Document
    from PIL import Image, ImageDraw

    from question_bank.document_pipeline.word_renderer import add_floating_picture

    picture = tmp_path / "TEST-word-ownership.png"
    image = Image.new("RGB", (120, 64), "white")
    ImageDraw.Draw(image).polygon([(4, 60), (70, 3), (115, 60)], outline="black", width=3)
    image.save(picture)

    def upload(*, shared):
        doc = Document()
        if shared:
            doc.add_paragraph("第1、2题共用下图。")
        first = "1. 如图，求三角形的面积。" if shared else "1. 计算三加五的值。"
        second = "2. 如图，求三角形的周长。"
        third = "3. 写出九的平方根。"
        assert add_floating_picture(doc.add_paragraph(first), picture, width_inches=.85)
        doc.add_paragraph(second)
        doc.add_paragraph(third)
        source = BytesIO()
        doc.save(source)

        def marked_pdf(_doc, drawings, _composite):
            key, = drawings
            with fitz.open() as pdf:
                page = pdf.new_page(width=612, height=792)
                page.insert_text((44, 92), first, fontsize=11, fontname="china-s")
                x = 44 if shared else 324
                page.insert_text((x, 185 if shared else 94), second, fontsize=11, fontname="china-s")
                page.insert_text((x, 253 if shared else 160), third, fontsize=11, fontname="china-s")
                if shared:
                    page.insert_text((44, 67), "第1、2题共用下图。", fontsize=11, fontname="china-s")
                    box = fitz.Rect(280, 120, 341, 152)
                else:
                    top = page.search_for("2.")[0].y0 - 2.4
                    box = fitz.Rect(465, top, 526, top + 32)
                page.insert_image(box, filename=str(picture))
                page.insert_link({"kind": fitz.LINK_URI, "from": box,
                                  "uri": f"https://word-layout.invalid/drawing/{key}"})
                return pdf.tobytes()

        with monkeypatch.context() as office:
            office.setattr("question_bank.parsers.word_layout._marked_pdf", marked_pdf)
            response = client.post(f"{session_url}/config/sources", content=source.getvalue(),
                                   headers={"x-upload-filename": "TEST-word-ownership.docx"})
        assert response.status_code == 201, response.text
        reopened = client.get(f"{session_url}/config/sources/active")
        assert reopened.json() == response.json()
        return reopened.json()

    shared = upload(shared=True)
    candidate, = shared["ambiguous_assets"]
    assert (candidate["previous_question_id"], candidate["next_question_id"]) == ("Q1", "Q2")
    assert not any(q["has_question_asset"] for q in shared["questions"])
    assert any("共用配图" in warning for q in shared["questions"] for warning in q["parse_warnings"])

    columns = upload(shared=False)
    assert columns["ambiguous_assets"] == []
    assert [q["question_id"] for q in columns["questions"] if q["has_question_asset"]] == ["Q2"]

    _check_wrapped_and_duplicate_word_drawings(tmp_path / "word-wrap", monkeypatch)


def _make_word_floating_exam(directory):
    from docx import Document
    from docx.oxml import parse_xml
    from docx.oxml.ns import nsdecls, qn
    from docx.shared import Pt
    from PIL import Image

    from question_bank.document_pipeline.word_renderer import add_floating_picture

    directory.mkdir()
    doc = Document()
    for number in range(1, 7):
        if number == 5:
            heading = doc.add_paragraph("第5、6题共用下图。")
            heading.paragraph_format.line_spacing = Pt(16)
            heading.paragraph_format.space_after = Pt(8)
        question = doc.add_paragraph(f"{number}. 如图，求线段的长度。")
        question.paragraph_format.line_spacing = Pt(16)
        question.paragraph_format.space_after = Pt(64)
    anchor_paragraph = doc.paragraphs[3]
    figures = (("red", 105), ("green", 185), ("blue", 265), ("yellow", 345), ("magenta", 450))
    for color, top in figures:
        path = directory / f"{color}.png"
        Image.new("RGB", (120, 64), color).save(path)
        assert add_floating_picture(anchor_paragraph, path, width_inches=.8, descr=color)
        anchor = anchor_paragraph._p.xpath(".//wp:anchor")[-1]
        for axis, offset in (("H", 350), ("V", top)):
            position = anchor.find(qn(f"wp:position{axis}"))
            position.set("relativeFrom", "page")
            position.replace(position[0], parse_xml(f'<wp:posOffset {nsdecls("wp")}>{offset * 12700}</wp:posOffset>'))
        if color in ("red", "green", "magenta"):
            extent = anchor.find(qn("wp:extent"))
            cx, cy = extent.get("cx"), extent.get("cy")
            group_uri = "http://schemas.microsoft.com/office/word/2010/wordprocessingGroup"
            group = parse_xml(
                f'<wpg:wgp xmlns:wpg="{group_uri}" {nsdecls("a")}><wpg:cNvGrpSpPr/>'
                f'<wpg:grpSpPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="{cx}" cy="{cy}"/>'
                f'<a:chOff x="0" y="0"/><a:chExt cx="{cx}" cy="{cy}"/></a:xfrm></wpg:grpSpPr></wpg:wgp>'
            )
            graphic, = anchor.xpath("./a:graphic/a:graphicData")
            graphic.set("uri", group_uri)
            picture = graphic[0]
            transform = picture.find(".//" + qn("a:xfrm"))
            transform.find(qn("a:ext")).attrib.update({"cx": str(int(cx) // 2), "cy": str(int(cy) // 2)})
            group.append(picture)
            other = copy.deepcopy(picture)
            other.find(".//" + qn("pic:cNvPr")).set("id", "1")
            other.find(".//" + qn("a:off")).attrib.update({"x": str(int(cx) // 2), "y": str(int(cy) // 2)})
            group.append(other)
            graphic.append(group)
        if color == "green":
            anchor.replace(anchor.find(qn("wp:wrapSquare")), parse_xml(
                f'<wp:wrapTight {nsdecls("wp")} wrapText="bothSides"><wp:wrapPolygon edited="0">'
                '<wp:start x="0" y="0"/><wp:lineTo x="21600" y="0"/><wp:lineTo x="21600" y="21600"/>'
                '<wp:lineTo x="10800" y="21600"/><wp:lineTo x="0" y="10800"/><wp:lineTo x="0" y="0"/>'
                '</wp:wrapPolygon></wp:wrapTight>'
            ))

    inline = directory / "cyan.png"
    Image.new("RGB", (12, 12), "cyan").save(inline)
    anchor_paragraph.add_run().add_picture(str(inline), width=Pt(6))
    for prop in anchor_paragraph._p.xpath(".//wp:docPr"):
        if prop.get("descr") in ("blue", "yellow") or prop.getparent().tag == qn("wp:inline"):
            prop.set("id", "71")
    source = directory / "exam.docx"
    doc.save(source)
    return source


def _assert_word_floating_exam(source, temporary_root):
    from PIL import Image, ImageColor

    from backend.document_parsing.docx import parse_docx_question_blocks
    from backend.document_parsing.question_blocks import image_paths_from_rich_text

    def color_at(path):
        with Image.open(path) as image:
            return image.convert("RGB").getpixel((image.width // 4, image.height // 4))

    data = source.read_bytes()
    blocks = parse_docx_question_blocks(data, temporary_root=temporary_root, asset_root=temporary_root)
    assert [block["question_id"] for block in blocks] == [f"Q{n}" for n in range(1, 7)]
    assigned = [
        sorted(map(color_at, image_paths_from_rich_text(block["question_html"]))) for block in blocks
    ]
    assert assigned == [sorted(map(ImageColor.getrgb, colors)) for colors in (
        ("red",), ("green",), ("blue",), ("yellow", "cyan"), (), (),
    )]
    candidate, = blocks[0]["_ambiguous_assets"]
    assert (candidate["previous_question_id"], candidate["next_question_id"]) == ("Q5", "Q6")
    assert candidate["shared_in_source"] is True
    assert color_at(candidate["path"]) == ImageColor.getrgb("magenta")
    assert source.read_bytes() == data


def _check_wrapped_and_duplicate_word_drawings(directory, monkeypatch):
    from types import SimpleNamespace

    import fitz
    from docx import Document
    from docx.oxml.ns import qn

    from question_bank.parsers import word_layout

    source = _make_word_floating_exam(directory)
    exports = []

    def export_word(command, **_kwargs):
        staged = Document(command[command.index("-InputPath") + 1])
        output = command[command.index("-OutputPath") + 1]
        with fitz.open() as pdf:
            page = pdf.new_page(width=612, height=792)
            for paragraph, baseline in zip(staged.paragraphs, (88, 168, 248, 328, 408, 432, 512), strict=True):
                page.insert_text((72, baseline), paragraph.text, fontsize=11, fontname="china-s")
            for anchor in staged.element.body.xpath(".//wp:anchor"):
                prop = anchor.find(qn("wp:docPr"))
                link = prop.find(qn("a:hlinkClick"))
                if link is None:
                    continue
                x, y = [int(node.text) / 12700 for node in anchor.xpath("./wp:positionH/* | ./wp:positionV/*")]
                extent = anchor.find(qn("wp:extent"))
                box = fitz.Rect(x, y, x + int(extent.get("cx")) / 12700, y + int(extent.get("cy")) / 12700)
                page.insert_image(box, filename=str(directory / f'{prop.get("descr")}.png'))
                uri = staged.part.rels[link.get(qn("r:id"))].target_ref
                page.insert_link({"kind": fitz.LINK_URI, "from": box, "uri": uri})
            pdf.save(output)
        exports.append(staged.element.body.xpath(".//wp:docPr/@id"))
        return SimpleNamespace(returncode=0)

    with monkeypatch.context() as office:
        office.setattr(word_layout, "subprocess", SimpleNamespace(
            run=export_word, DEVNULL=None, TimeoutExpired=word_layout.subprocess.TimeoutExpired,
        ))
        _assert_word_floating_exam(source, directory)
    ids, = exports
    assert len(ids) == len(set(ids))


def _check_scored_formula_order(client, service, session_id, monkeypatch):
    from io import BytesIO
    from tempfile import TemporaryDirectory
    from types import SimpleNamespace
    import re
    import fitz
    from docx import Document
    from docx.shared import Pt
    from PIL import Image, ImageDraw
    from question_bank.document_pipeline.word_renderer import add_floating_picture

    def word_bytes(document):
        output = BytesIO()
        document.save(output)
        return output.getvalue()

    paper = Document()
    paper.add_paragraph("1. （8分）完成下列各问。")
    for line in ("（1）求边长。", "（2）求周长。", "（3）求面积比。"):
        paper.add_paragraph(line)
    stem = word_bytes(paper)
    picture = Image.new("RGB", (78, 38), "white")
    drawing = ImageDraw.Draw(picture)
    drawing.text((3, 0), "A(x)", fill="black")
    drawing.line((0, 19, 70, 19), fill="black", width=2)
    drawing.text((3, 21), "B(x)", fill="black")
    buf = BytesIO()
    picture.save(buf, format="PNG")
    graphic = buf.getvalue()
    headings = ("1. 解答如下。", "（1）边长为二。", "（2）周长为八。", "（3）计算面积比。")
    pdfs = {}

    def answer(kind, unclear):
        if kind == "docx":
            doc = Document()
            for line in headings:
                doc.add_paragraph(line)
            p = doc.add_paragraph()
            if unclear:
                with TemporaryDirectory() as directory:
                    path = Path(directory)/"ratio.png"
                    path.write_bytes(graphic)
                    assert add_floating_picture(p, path, width_inches=39/72)
                position, = p._p.xpath(".//wp:anchor/wp:positionV")
                position.set("relativeFrom", "page")
                position[0].text = "2286000"
            else:
                p.add_run().add_picture(BytesIO(graphic), width=Pt(39))
            p.add_run(" = 7/12\t…… 5分")
            p = doc.add_paragraph("9/13 = ")
            p.add_run().add_picture(BytesIO(graphic), width=Pt(39))
            p.add_run("\t…… 8分")
            return word_bytes(doc)
        with fitz.open() as pdf:
            page = pdf.new_page(width=350, height=280)
            for i, line in enumerate(headings):
                page.insert_text((30, 32+i*24), line, fontsize=11, fontname="china-s")
            # Continued subpart on a new page. Draw the score and values before the
            # images in the PDF stream. One printed row even has the result on the left.
            page = pdf.new_page(width=350, height=260)
            for y, score in ((63, 5), (113, 8)):
                page.insert_text((228, y), f"…… {score}分", fontsize=11, fontname="china-s")
            page.insert_text((103, 63), "=", fontsize=11)
            page.insert_text((120, 57), "7", fontsize=9)
            page.draw_line((116, 59.8), (131, 59.8), width=.7)
            page.insert_text((118, 70), "12", fontsize=9)
            if unclear:
                page.insert_text((103, 113), "= 9/13", fontsize=11)
                page.insert_image(fitz.Rect(59, 49, 99, 117), stream=graphic, keep_proportion=False)
            else:
                page.insert_text((60, 113), "9/13 =", fontsize=11)
                page.insert_image(fitz.Rect(59, 43, 99, 78), stream=graphic, keep_proportion=False)
                page.insert_image(fitz.Rect(95, 96, 135, 124), stream=graphic, keep_proportion=False)
            blob = pdf.tobytes()
        pdfs[blob] = SimpleNamespace(text="\n".join(headings), pdf_layout={"pages": {}})
        return blob

    url = f"/api/sessions/{session_id}/config"
    with monkeypatch.context() as local:
        local.setattr("question_bank.importers.batch_importer._extract_paper", lambda path, **kw: pdfs[path.read_bytes()])
        local.setattr("backend.api.routers.config._submit_config_generation",
                      lambda *a, **kw: pytest.fail("unresolved formula order reached the paid queue"))
        for kind in ("pdf", "docx"):
            for unclear in (False, True):
                key = answer(kind, unclear)
                uploaded = client.post(url+"/sources", content=stem+key, headers={"x-upload-filename":"order.docx",
                    "x-answer-filename":"key."+kind, "x-answer-size":str(len(key))})
                assert uploaded.status_code == 201, uploaded.text
                request = {k: uploaded.json()[k] for k in ("source_id", "source_revision")}
                request["expected_question_count"] = 1
                preview = client.post(url+"/generation-preview",
                                      json={**request, "curriculum_volume_id": "bnu24-math-g8-upper"})
                if kind == "pdf" and unclear:
                    intake = {**request, "curriculum_volume_id":"bnu24-math-g8-upper", "sync_to_question_bank":True}
                    for response in (preview, client.post(url+"/generate-from-source", json=intake)):
                        assert response.status_code == 422, response.text
                        message = response.json()["error"]["message"]
                        assert all(term in message for term in ("第 1 题", "第（3）问", "参考答案", "顺序")), message
                    continue
                assert preview.status_code == 200, preview.text
                body = _analysis_inputs(service, session_id, request)["Q1"]["answer_text"]
                lines = [re.sub(r"\s+", "", line) for line in body.splitlines()]
                result = r"\$\\frac\{7\}\{12\}\$" if kind == "pdf" else "7/12"
                assert any(re.search(r"〔答案图\d+〕="+result+r".*5分", line) for line in lines), body
                assert any(re.search(r"9/13=〔答案图\d+〕.*8分", line) for line in lines), body

    # A source saved by the previous reader has no geometry to repair these detached runs.
    from backend.document_parsing.question_blocks import check_saved_material_order
    stored = {"question_id":"Q7", "pdf_material_roles":["answer"], "answer_blocks":[
        {"text":"（3）计算面积比。"}, {"text":r"= $\frac{7}{12}$ …… 5分"}, {"text":"[[IMAGE:formula.png]]"}]}
    check_saved_material_order(stored)
    issue, = stored["material_issues"]
    assert all(s in issue for s in ("第 7 题第（3）问", "顺序", "重新上传"))
    _check_formula_occurrences_and_conditions(client, service, session_id, url, stem, monkeypatch)


def _check_formula_occurrences_and_conditions(client, service, session_id, url, stem, monkeypatch):
    from io import BytesIO
    from types import SimpleNamespace
    import re
    import cv2
    import fitz
    import numpy as np
    from docx import Document
    from docx.oxml import parse_xml
    from docx.shared import Pt
    from lxml import etree

    records = {}
    lines = ("a=b", "c=d", "e=f")
    ns = "http://schemas.openxmlformats.org/officeDocument/2006/math"
    def pdf_key(dx, fault):
        with fitz.open() as doc:
            page = doc.new_page(width=330,height=300)
            for y, line in [(29,"1. 解答如下。"),(53,"（1）求边长。"),(126,"（2）说明理由。"),
                            (246,"（3）结论成立。")]:
                page.insert_text((26+dx,y),line,fontsize=11,fontname="china-s")
            for x in (92+dx,148+dx):
                # Independently printed fractions with the very same value.
                page.insert_text((x,76),"1",fontsize=9)
                page.draw_line((x-1,79),(x+7,79),width=.65)
                page.insert_text((x,88),"2",fontsize=9)
            page.insert_text((58+dx,83),"s =",fontsize=11)
            page.insert_text((118+dx,83),"+",fontsize=11)
            x = 61+dx
            top = 150
            bottom = 192 if fault=="group" else 198
            mid = (top+bottom)/2
            shape = page.new_shape()
            for points in [[(x+6,top),(x+2,top),(x+4,mid-6),(x+3,mid-4)],
                           [(x+3,mid-4),(x+3,mid-1),(x+1,mid),(x,mid)],
                           [(x,mid),(x+1,mid),(x+3,mid+1),(x+3,mid+4)],
                           [(x+3,mid+4),(x+4,mid+6),(x+2,bottom),(x+6,bottom)]]:
                shape.draw_bezier(*points)
            shape.finish(width=.8,closePath=False)
            shape.commit()
            for i in reversed(range(3)):
                page.insert_text((x+8,159+18*i),lines[i],fontsize=10)
            # The reprint's options crop ends at the bar. A detached crop of
            # just the numerator has no bar to establish which expression owns it.
            bottom = 74 if fault == "overlap" else (80 if dx else 89)
            record = {"bbox":[((90 if fault=="overlap" else 57)+dx)/330,67.5/300,(101+dx)/330,bottom/300],
                      "kind":"image","text":""}
            data = doc.tobytes()
        records[data] = SimpleNamespace(text="1. 解答如下。",pdf_layout={"pages":{},"material_pages":{0:[record]}})
        return data

    def word_key(dx, fault):
        document = Document()
        document.add_paragraph("1. 解答如下。")
        document.add_paragraph("（1）求边长。")
        p = document.add_paragraph("s = ")
        with fitz.open() as graphic:
            page = graphic.new_page(width=22,height=27)
            page.insert_text((8,10),"1",fontsize=10)
            page.draw_line((6,13),(16,13))
            page.insert_text((8,24),"2",fontsize=10)
            img = page.get_pixmap(matrix=fitz.Matrix(2,2)).tobytes("png")
        fraction = f'<m:oMath xmlns:m="{ns}"><m:f><m:num><m:r><m:t>1</m:t></m:r></m:num><m:den><m:r><m:t>2</m:t></m:r></m:den></m:f></m:oMath>'
        if fault == "overlap":
            from tempfile import TemporaryDirectory
            from question_bank.document_pipeline.word_renderer import add_floating_picture
            with TemporaryDirectory() as directory:
                path = Path(directory)/"fraction.png"
                path.write_bytes(img)
                assert add_floating_picture(p,path,width_inches=.25)
        else:
            p.add_run().add_picture(BytesIO(img),width=Pt(14+dx/3))
        alternate = parse_xml('<mc:AlternateContent xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006"><mc:Choice Requires="wps"/><mc:Fallback/></mc:AlternateContent>')
        run = p._p.xpath(".//w:drawing")[0].getparent()
        run.addprevious(alternate)
        alternate[0].append(run)
        alternate[1].append(parse_xml(fraction))
        p.add_run(" + ")
        p._p.append(parse_xml(fraction))  # independent Word object of the same value
        document.add_paragraph("（2）说明理由。")
        p = document.add_paragraph()
        grid = "eqArr" if dx else "m"
        rows = []
        for i, value in enumerate(lines):
            cell = "<m:e/>" if fault=="group" and i==1 else f"<m:e><m:r><m:t>{value}</m:t></m:r></m:e>"
            rows.append(cell if dx else "<m:mr>"+cell+"</m:mr>")
        p._p.append(etree.fromstring((f'<m:oMath xmlns:m="{ns}"><m:d><m:dPr><m:begChr m:val="{{"/><m:endChr m:val=""/></m:dPr><m:e><m:{grid}>'
                                      + "".join(rows)+f"</m:{grid}></m:e></m:d></m:oMath>").encode()))
        document.add_paragraph("（3）结论成立。")
        output = BytesIO()
        document.save(output)
        return output.getvalue()

    def grayscale(data):
        return cv2.imdecode(np.frombuffer(data,np.uint8),cv2.IMREAD_GRAYSCALE)

    with monkeypatch.context() as local:
        local.setattr("question_bank.importers.batch_importer._extract_paper",lambda path,**kw: records[path.read_bytes()])
        local.setattr("backend.api.routers.config._submit_config_generation",lambda *a,**kw: pytest.fail("unclear formula reached paid queue"))
        for kind, make in (("pdf",pdf_key),("docx",word_key)):
            for dx, fault in [(0,""), (22,""), (22,"overlap"), (22,"group")]:
                key = make(dx,fault)
                record = client.post(url+"/sources",content=stem+key,headers={"x-upload-filename":"proof.docx",
                    "x-answer-filename":"proof-key."+kind,"x-answer-size":str(len(key))})
                assert record.status_code == 201,record.text
                row = record.json()
                req = {**{k:row[k] for k in ("source_id","source_revision")},"expected_question_count":1}
                preview = client.post(url+"/generation-preview",
                                      json={**req, "curriculum_volume_id": "bnu24-math-g8-upper"})
                if fault == "group" or (kind == "pdf" and fault == "overlap"):
                    formal = client.post(url+"/generate-from-source",json={**req,"curriculum_volume_id":"bnu24-math-g8-upper","sync_to_question_bank":True})
                    owner, cause = ("第（1）问","已包含") if fault=="overlap" else ("第（2）问","大括号")
                    for result in (preview,formal):
                        assert result.status_code == 422,result.text
                        assert all(t in result.json()["error"]["message"] for t in ("第 1 题",owner,"参考答案",cause)),result.text
                    continue
                assert preview.status_code == 200,preview.text
                material = _analysis_inputs(service, session_id, row)["Q1"]
                text = material["answer_text"]
                halves, proof = text.split("（2）",1)
                assert halves.count("〔答案图")==1 and "+" in halves,halves
                if kind=="docx":
                    assert halves.count("(1)/(2)")==1,halves
                    assert re.search(r"\\begin\{cases\}a=b\s*\\\\\s*c=d\s*\\\\\s*e=f\\end\{cases\}",proof),proof
                else:
                    assert halves.count(r"\frac{1}{2}")==1,halves
                    group, = re.findall(r"〔答案图(\d+)〕",proof)
                    def image(n):
                        return grayscale(material["answer_images"][n-1])
                    with fitz.open(stream=key,filetype="pdf") as original:
                        for n, box in [(1,(90,69,100,89)), *((int(group),(69,y-9,87,y+1)) for y in (159,177,195)),
                                       (int(group),(60,149,68,199))]:
                            crop = fitz.Rect(box) + (dx,0,dx,0)
                            patch = grayscale(original[0].get_pixmap(matrix=fitz.Matrix(2,2),clip=crop).tobytes("png"))
                            x,y,w,h = cv2.boundingRect((patch < 245).astype(np.uint8))
                            patch = patch[y:y+h,x:x+w]
                            assert cv2.matchTemplate(image(n),patch,cv2.TM_CCOEFF_NORMED).max()>.97,(n,box)


def _check_scanned_material(client, service, session_id, root, monkeypatch):
    """Hold the two OCR readings fixed. Vary real printed pixels, alignment and missing material."""
    from types import SimpleNamespace
    import fitz
    from backend.jobs.config_generation import config_analysis_source_questions
    from question_bank.training_criteria.analysis import PlannedAnalysisBatch
    from question_bank.training_criteria.adapters import _combined_prompt

    papers = {}
    def scanned(is_key=False, cover=False, offset=0):
        with fitz.open() as printed, fitz.open() as raster:
            page = printed.new_page(width=360, height=230)
            lines = []
            def line(x, y, actual, recognized=None, font="china-s"):
                page.insert_text((x+offset, y), actual, fontname=font, fontsize=12)
                width = fitz.get_text_length(actual, fontname=font, fontsize=12)
                lines.append({"kind": "scan_line", "text": recognized or actual, "confidence": .99,
                              "bbox": [(x+offset-1)/360, (y-13)/230, (x+offset+width+1)/360, (y+3)/230]})
            if is_key:
                line(30, 50, "题号")
                line(30, 80, "答案")
                for number, x, letter in [(1, 100, "B"), (2, 163, "C"), (3, 251, "D")]:
                    line(x, 50, str(number), font="helv")
                    line(x, 80, letter, font="helv")
                if cover:  # The OCR still claims 'C', but half the second letter has been erased.
                    page.draw_rect(fitz.Rect(167+offset, 65, 180+offset, 83), color=None, fill=(1,1,1))
                table = {"kind":"table", "text":"|题号|1|2|3|\n|---|---|---|---|\n|答案|B|C|D|",
                         "bbox":[.05, .14, .85, .38]}
                material = [table, *lines]
            else:
                line(30, 31, "一、填空题（共3小题，每小题3分）")
                line(30, 71, "1. （4分）", "1. （4分）若代数式√x-5的取值范围是C")
                line(110, 71, "x-5", font="helv")
                page.draw_polyline([(101+offset,65),(103+offset,63),(107+offset,72),
                                    (111+offset,56),(132+offset,56)],width=1)
                page.draw_line((150+offset,72),(190+offset,72))
                line(30, 130, "2. 对于自定义运算a※b", "2. 对于自定义运算a≤b")
                line(30, 185, "3. 填写结果。")
                material = [{**entry,"kind":"text"} for entry in lines] + lines
            pix = page.get_pixmap(matrix=fitz.Matrix(2,2), alpha=False)
            raster.new_page(width=360,height=230).insert_image(page.rect, stream=pix.tobytes("png"))
            data = raster.tobytes()
            papers[data] = SimpleNamespace(text="\n".join(l["text"] for l in lines),
                pdf_layout={"pages": {0: lines}, "material_pages": {0: material}})
            return data

    url = f"/api/sessions/{session_id}/config"
    def upload(paper,key):
        response = client.post(url+"/sources", content=paper+key,
            headers={"x-upload-filename":"scan.pdf", "x-answer-filename":"key.pdf", "x-answer-size":str(len(key))})
        assert response.status_code == 201, response.text
        row = response.json()
        return {"source_id":row["source_id"],"source_revision":row["source_revision"],
                "curriculum_volume_id":"bnu24-math-g8-upper","sync_to_question_bank":True}

    def correct(req):
        for qid, draft in (("Q1", r"（4分）$\sqrt{x-5}$ 的取值范围是 ____。"),
                           ("Q2", "对于自定义运算 $a※b$")):
            saved = client.put(
                f"{url}/sources/{req['source_id']}/questions/{qid}/scan-review",
                json={"source_revision": req["source_revision"], "draft": draft},
            )
            assert saved.status_code == 200, saved.text
            req["source_revision"] = saved.json()["source_revision"]

    with monkeypatch.context() as fixtures:
        fixtures.setattr("question_bank.importers.batch_importer._extract_paper", lambda path, **kw: papers[path.read_bytes()])
        fixtures.setattr("backend.api.routers.config._submit_config_generation", lambda *a,**kw: pytest.fail("invalid material reached the paid queue"))
        for offset in (0, 22):
            paper, key = scanned(offset=offset), scanned(True,offset=offset)
            req = upload(paper,key)
            blocked = client.post(url+"/generate-from-source", json=req)
            assert blocked.status_code == 422 and "扫描识别稿待核对" in blocked.text
            correct(req)
            response = client.post(url+"/generation-preview", json=req)
            assert response.status_code == 200, response.text
            rec = service.load_for_generation(session_id=session_id,source_id=req["source_id"],source_revision=req["source_revision"])
            prep = service.prepare_generation_input(rec, [], "batched")
            sources,_ = config_analysis_source_questions(prep.confirmed_blocks,prep.question_images, curriculum_volume_id=req["curriculum_volume_id"],volume={})
            schema = {"properties":{"results":{"items":{"properties":{}}}}}
            for i, source in enumerate(sources):
                parts = _combined_prompt(PlannedAnalysisBatch((source.question,),0,0), "combined",schema)[-1]["content"]
                item = json.loads(parts[0]["text"])["questions"][0]["question"]
                assert item["answer_text"] == "BCD"[i]
                if i == 0:
                    assert r"\sqrt{x-5}" in item["question_text"] and "（3分）" not in item["question_text"]
                if i == 1:
                    assert "a※b" in item["question_text"] and "≤" not in item["question_text"]
                assert "〔题图1〕" not in item["question_text"]
        req = upload(paper,scanned(True,cover=True,offset=22))
        correct(req)
        for op in ("generation-preview","generate-from-source"):
            blocked = client.post(url+"/"+op,json=req)
            assert blocked.status_code==422 and "第 2 题答案表" in blocked.json()["error"]["message"],blocked.text


def _check_completion_batch_budget(db, bank):
    from types import SimpleNamespace
    from backend.jobs import knowledge_link_job as job
    from question_bank.services import intake_classification as classification

    # Mixed whole-question type checks and per-point topics share one request.
    gaps = {19: [('', 'types'), ('4-4', 'knowledge'), ('5-1', 'knowledge')],
            20: [(pid, 'knowledge') for pid in ('1-3', '1-6', '2-4', '2-7', '3-14', '3-15', '3-16')]
                + [('', 'types')]}
    work = [{'question_id': qid, 'source_hash': f'TEST-{qid}', 'evidence_version_id': f'e-{qid}',
             'units': [{'field': field, 'point_id': pid, 'part_id': pid.split('-')[0], 'scope': {}}
                       for pid, field in items]} for qid, items in gaps.items()]
    work[0]['units'].append({'field': 'skills', 'point_id': '4-3', 'part_id': '4', 'scope': {}})
    def catalog(field, count, width):
        rows = []
        for i in range(count):
            definition = f'词条{i}-' + '适' * width
            row = {'id': f'{field}-{i}', 'name': f'名称{i}', 'volume_id': str(i * 6 // count),
                   'definition': definition, 'include_scope': definition, 'exclude_scope': f'例外{i}'}
            if i % 9:
                row['observable_evidence'] = definition if i % 9 != 1 else f'独立证据{i}'
            rows.append(row)
        return rows

    catalogs = {'knowledge': catalog('k', 1090, 150), 'types': catalog('t', 350, 150)}
    assert len(json.dumps(catalogs, ensure_ascii=False)) > 500_000
    sent, saved = [], []

    def receive(**options):
        assert options['allow_retry'] is False
        payload = options['kwargs']
        assert payload['max_output_tokens'] == job._LINK_REPLY_TOKENS
        prompt = payload['input']
        wire = json.loads(prompt.split('\n')[-1])
        for field, packed in wire['candidate_catalogs'].items():
            restored = []
            for group in packed['groups']:
                rows = group['entries']
                if isinstance(rows, dict):
                    rows = [dict(table.get('defaults', {}), **dict(zip(table['columns'], row, strict=True)))
                            for table in rows['tables'] for row in table['rows']]
                for row in rows:
                    row.update({key: row['definition'] for key in group.get('same_as_definition', [])})
                restored.extend(rows)
            assert restored == catalogs[field]
        sent.append(wire)
        return SimpleNamespace(output_text='{"questions":[]}', model='TEST-batch', usage=None)

    gateway = job.build_knowledge_link_gateway(SimpleNamespace(mock_mode=False, model='TEST-batch',
        _protocol_adapter=lambda: SimpleNamespace(responses=receive)), data_root=bank)
    def run(job_id, allowance, *, held=(), missing_skills=()):
        context = SimpleNamespace(job_id=job_id, payload={'question_ids': [19, 20],
            'authorization': {'confirmed': True, 'classification_request_limit': allowance}},
            report=lambda *args: None, is_cancel_requested=lambda: False)
        return job._complete_intake_classification(context=context, question_bank_db_path=db, data_root=bank,
            link_gateway=gateway, taxonomy_governance=object(), prior_summary={'uncertain_question_ids': held,
                'unresolved_links': [{'question_id': qid, 'evidence_point_id': pid,
                                      'reason_code': 'missing_skill_or_reason'} for qid, pid in missing_skills]})

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(classification, 'build_completion_work', lambda db, root, ids, *args, **kw:
            ([item for item in work if item['question_id'] in ids], catalogs))
        patch.setattr(classification, 'save_marker', lambda conn, qid, marker: saved.append(marker))
        patch.setattr(classification, 'apply_completion', lambda *a, **kw: [])
        first = run(801, 1)
        assert first['stop_category'] == '' and first['requests_sent'] == len(sent) == 1
        assert {q['question_id']: [(u['point_id'], u['field']) for u in q['units']]
                for q in sent[0]['questions']} == gaps
        assert set(sent[0]['candidate_catalogs']) == {'types', 'knowledge'} and len(saved) == 11
        assert sent[0]['textbook_sections']
        recovered = run(802, 0)
        assert recovered['reused_saved_response'] == 1 and recovered['requests_sent'] == 0 and len(sent) == 1

        # A disconnected B batch cannot be silently retried by the six-volume stage.
        assert run(805, 1, held=[20], missing_skills=[(19, '4-3')])['requests_sent'] == 1
        assert [(q['question_id'], u['point_id']) for q in sent.pop()['questions'] for u in q['units']] == [
            (19, ''), (19, '4-4'), (19, '5-1')]

        # Both fields together exceed the limit, while each complete field fits.
        catalogs.update(knowledge=catalog('k', 1090, 340), types=catalog('t', 350, 520))
        marker_count = len(saved)
        refused = run(803, 1)
        assert (refused['stop_category'], refused['planned_requests'], refused['requests_sent'],
                refused['not_sent']) == ('authorization_limit', 2, 0, [19, 20])
        assert len(sent) == 1 and len(saved) == marker_count
        split = run(804, 2)
        assert split['stop_category'] == '' and split['requests_sent'] == 2
        assert [list(w['candidate_catalogs']) for w in sent[1:]] == [['knowledge'], ['types']]
        assert sorted((q['question_id'], u['point_id'], u['field']) for w in sent[1:]
                      for q in w['questions'] for u in q['units']) == sorted(
                          (qid, pid, field) for qid, entries in gaps.items() for pid, field in entries)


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


def _check_exam_score_allocation_modes():
    from backend.config_generation.compat import allocate_grading_config_scores
    from backend.config_generation.exam_score_allocation import allocate_exam_scores
    from backend.config_generation.exam_workload import Workload
    from backend.config_generation.score_policy import apply_integer_question_score

    def part(label):
        return {"part_id": f"part-{label}", "label": f"（{label}）",
                "steps": [{"step_id": "S1", "core_goal": "化简", "step_score": 0},
                          {"step_id": "S2", "core_goal": "计算结果", "step_score": 0}]}

    def question(number, *parts):
        return {"question_id": f"Q{number}", "question_type": "calculation", "parts": list(parts)}

    def step_scores(payload):
        return [[step["step_score"] for step in p["steps"]] for q in payload["rubric"]["questions"] for p in q["parts"]]

    printed = {"question_id": "Q14", "question_text": "（6 分）计算。",
               "answer_text": "（6 分）（1）（3 分）解\n第一步……2 分\n结果……3 分\n"
                              "（2）（3 分）解\n化简……5 分\n结果……6 分"}
    original = {"rubric": {"questions": [question(14, part(1), part(2))]}}
    allocate_exam_scores(original, [printed], use_printed_scores=True,
                         request_scores=lambda _: pytest.fail("完整的原卷分值无需请求模型"))
    assert original["rubric"]["total_score"] == 6
    assert step_scores(original) == [[2, 1], [2, 1]]

    structure = _payload()
    structure["rubric"]["questions"] = [question(14, part(1), part(2))]
    answer = structure["answer_key"]["questions"][0]
    answer["question_id"] = "Q14"
    answer["parts"] = [{**answer["parts"][0], "part_id": f"part-{n}"} for n in (1, 2)]
    structure["answer_key"]["questions"] = [answer]
    allocated = allocate_grading_config_scores(
        structure, [printed], "",
        score_rubric=lambda payload, blocks: allocate_exam_scores(payload, blocks, use_printed_scores=True),
    )
    assert not allocated["meta"].get("score_allocation_pending"), allocated["meta"]
    assert allocated["rubric"]["total_score"] == 6
    assert step_scores(allocated) == [[2, 1], [2, 1]]

    marked_stem = {**printed, "question_text": "（6 分）计算。\n（1）化简。（3 分）\n（2）求值。（3 分）",
                   "answer_text": "（1）2。\n（2）3。",
                   "analysis": "（1）解\n第一步……2 分\n结果……3 分\n（2）解\n化简……5 分\n结果……6 分"}
    allocate_exam_scores(original, [marked_stem], use_printed_scores=True,
                         request_scores=lambda _: pytest.fail("题面小问分值可核对答案中的累计分"))
    assert step_scores(original) == [[2, 1], [2, 1]]

    questions = [question(n, part(1)) for n in range(1, 11)]
    automatic = {"rubric": {"questions": questions}}
    blocks = [{"question_id": f"Q{n}", "question_text": "（3分）计算"} for n in range(1, 11)]
    calls = []

    def proposal(plan):
        calls.append(plan)
        return {n: 6 if n % 2 else 4 for n in range(1, 21)}

    allocate_exam_scores(automatic, blocks, request_scores=proposal)
    assert not calls and automatic["rubric"]["total_score"] == 100
    assert step_scores(automatic) == [[5, 5]] * 10
    # 同一类题的每种方案各给一分，方案数量与题号、变量名、整卷分数无关。
    from backend.config_generation.normalization import preserve_regenerated_question_scores
    from backend.config_workspace.editor import _score_policy_warnings
    from backend.equation_policy import apply_policy
    from copy import deepcopy

    choice = part(1)
    choice.update(response_mode="process_required", requires_plan_enumeration=True)
    apply_policy(choice, dict(kind="plans", require_setup=True, require_conclusion=True,
                              require_calculation=False, require_selection=False))
    goals = ["建立方案约束 采购预算", "列出可行方案 甲1乙3", "列出可行方案 甲2乙2",
             "列出可行方案 甲3乙1", "列全3种方案", "比较各方案总成本", "确定最优结果及最低成本"]
    choice["steps"] = [dict(step_id=f"S{i}", core_goal=g, step_score=0) for i, g in enumerate(goals, 1)]
    procurement = {"rubric": {"questions": [question(14, choice)]}}
    allocate_exam_scores(procurement, [{"question_id": "Q14", "question_text": "（10分）列出所有采购方案，哪种更省钱？"}],
                         use_printed_scores=True, request_scores=lambda _: pytest.fail("方案题已知小问分值可直接配分"))
    assert step_scores(procurement) == [[2, 1, 1, 1, 2, 2, 1]]
    auto_plans = {"rubric": {"questions": [question(n, deepcopy(choice)) for n in range(1, 11)]}}
    allocate_exam_scores(auto_plans, [dict(question_id=f"Q{n}", question_text="列全方案并择优") for n in range(1, 11)])
    assert step_scores(auto_plans) == [[2, 1, 1, 1, 2, 2, 1]] * 10
    from question_bank.solution_evidence.plan_scoring import expand_listed_plans
    bundled = [choice["steps"][0], dict(step_id="S2", core_goal="列全3种方案：甲1乙3、甲2乙2、甲3乙1",
               evidence_point_ids=["part-1-step-2"]), *choice["steps"][-2:]]
    expanded = expand_listed_plans(bundled)
    assert [s["core_goal"] for s in expanded] == goals and len(bundled) == 4
    assert all(s["evidence_point_ids"] == ["part-1-step-2"] for s in expanded[1:5])
    for total in (5, 6, 7):
        tight = deepcopy(procurement)
        allocate_exam_scores(tight, [dict(question_id="Q14", question_text=f"（{total}分）列全方案并择优")],
                             use_printed_scores=True, request_scores=lambda _: pytest.fail("紧分方案在本地配分"))
        assert step_scores(tight) == [[1] * total]
        compact = tight["rubric"]["questions"][0]["parts"][0]
        assert all(g in "；".join(s["core_goal"] for s in compact["steps"]) for g in goals)
        assert not any(w["code"] == "check_plan_scoring" for w in _score_policy_warnings(tight))
    from backend.config_generation.integer_budget import goal_scores

    assert goal_scores(["列方程组", "求甲", "求乙"], 5) == [3, 1, 1]
    assert goal_scores(["建立数量关系", "情况一", "情况二"], 5) == [3, 1, 1]
    assert goal_scores(["去分母", "解得候选根", "验根"], 6)[-1] == 1
    parallel = part(1)
    parallel["steps"] = [dict(step_id=f"S{i}", core_goal=g) for i, g in enumerate(("列方程组", "求甲", "求乙"), 1)]
    example = {"rubric": {"questions": [question(14, parallel)]}}
    allocate_exam_scores(example, [dict(question_id="Q14", question_text="（5分）求甲、乙两种票价")],
                         use_printed_scores=True, request_scores=lambda _: {1: 2, 2: 2, 3: 1})
    assert step_scores(example) == [[3, 1, 1]]
    allocate_exam_scores(example, [dict(question_id="Q14", answer_text="（5分）列式……2分\n求甲……4分\n求乙……5分")],
                         use_printed_scores=True)
    assert step_scores(example) == [[2, 2, 1]]
    allocate_exam_scores(example, [dict(question_id="Q14", answer_text="（5分）列式……2分\n求甲……4分\n求乙……5分")])
    assert step_scores(example) == [[2, 2, 1]] and example["rubric"]["total_score"] == 5
    original_plan = procurement["rubric"]["questions"][0]
    revised = deepcopy(original_plan)
    revised_part = revised["parts"][0]
    revised_part["steps"].pop(3)
    revised_part["steps"][3]["core_goal"] = "列全2种方案"
    preserve_regenerated_question_scores(original_plan, revised)
    assert [s["step_score"] for s in revised_part["steps"]] == [3, 1, 1, 2, 2, 1]
    assert revised_part["part_score"] == 10
    choice["steps"][3]["core_goal"] = choice["steps"][2]["core_goal"]
    assert any(w["code"] == "check_plan_scoring" for w in _score_policy_warnings(procurement))
    # A section may be read as one parent or as separate exercises.
    section = {"rubric": {"questions": [question(1, *(part(i) for i in range(1, 7))),
                                       *(question(i, part(1)) for i in range(2, 6))]}}
    sources = [{"question_id": "Q1", "question_text": "计算（每小题3分，共18分）\n" +
                "\n".join(f"（{i}）化简。" for i in range(1, 7))}]
    sources.extend({"question_id": f"Q{i}", "question_text": f"（{mark}分）求值。"}
                   for i, mark in enumerate((4, 5, 5, 8), 2))
    allocate_exam_scores(section, sources, request_scores=proposal)
    unit_totals = [sum(pair) for pair in step_scores(section)]
    assert not calls and sum(unit_totals) == 100
    assert len(set(unit_totals[:6])) == 1
    assert unit_totals[0] < unit_totals[6] < unit_totals[7] == unit_totals[8] < unit_totals[9]
    assert all(value > 0 and float(value).is_integer() for pair in step_scores(section) for value in pair)
    separate = [{"question_id": f"Q{i}", "question_text": f"（{mark}分）化简。"}
                for i, mark in enumerate([3] * 6 + [4, 5, 5, 8], 1)]
    allocate_exam_scores(automatic, separate, request_scores=proposal)
    assert [q["max_score"] for q in questions] == unit_totals

    plain = [{"question_id": f"Q{i}", "question_text": "化简。"} for i in range(1, 11)]
    questions[0]["parts"][0]["steps"].append({"step_id": "S3", "core_goal": "写出结果", "step_score": 0})
    allocate_exam_scores(automatic, plain, request_scores=proposal)
    assert not calls and [q["max_score"] for q in questions] == [10] * 10
    questions[0]["parts"][0]["steps"].pop()
    # Unmarked paper: a multi-part question can exceed 18. Subtasks
    # with the same printed label still have distinct evidence identities.
    short = {"rubric": {"questions": [question(i, part(1)) for i in range(1, 8)]}}
    short_q = short["rubric"]["questions"]
    short_q[-1]["parts"].extend([part(2), part(3)])
    short_q[-1]["parts"][1]["label"] = "（2）①"
    short_q[-1]["parts"][2]["label"] = "（2）②"
    short_q[-1]["parts"][0]["steps"][0]["core_goal"] = "设未知数"
    short_q[-1]["parts"][0]["steps"][1]["core_goal"] = "列出方程"
    allocate_exam_scores(short, plain[:7], request_scores=proposal, profiles={
        "Q7": Workload(features=[
            {"part_id": f"part-{i}", "solo": 3, "reasoning": 2, "hidden": 2, "cases": 2}
            for i in range(1, 4)
        ]),
    })
    assert not calls and sum(q["max_score"] for q in short_q) == 100
    assert short_q[-1]["max_score"] > 18 and len({q["max_score"] for q in short_q[:-1]}) == 1
    setup, model = step_scores(short)[-3]
    assert 0 < setup < model
    assert all(sum(s["step_score"] for s in p["steps"]) == p["part_score"] <= 18
               for p in short_q[-1]["parts"])
    # One multi-blank item must not force four points on every single blank.
    mixed = [question(i, part(1)) for i in range(1, 21)]
    for i, q in enumerate(mixed, 1):
        if i <= 15:
            q["question_type"] = "choice" if i <= 10 else "fill_blank"
            if i < 15:
                q["parts"][0]["steps"].pop()
            else:
                q["parts"].append(part(2))
        else:
            q["parts"][0]["steps"] = [
                {"step_id": f"S{n}", "core_goal": "推导", "step_score": 0} for n in range(13)]
    allocate_exam_scores({"rubric": {"questions": mixed}}, [
        {"question_id": q["question_id"], "question_text": "合成练习"} for q in mixed])
    assert sum(q["max_score"] for q in mixed) == 100
    assert len({q["max_score"] for q in mixed[10:14]}) == 1
    assert mixed[10]["max_score"] < 4 <= mixed[14]["max_score"]
    unscorable = copy.deepcopy(short)
    unscorable["rubric"]["questions"][0]["parts"][0]["steps"] *= 51
    prior = copy.deepcopy(unscorable)
    with pytest.raises(ValueError, match="正分"):
        allocate_exam_scores(unscorable, plain[:7], request_scores=proposal)
    assert prior == unscorable and not calls
    # Older requests with an existing receipt must still validate their original response.
    allocate_exam_scores(automatic, blocks, request_scores=proposal, reuse_receipt=True)
    assert len(calls) == 1 and step_scores(automatic) == [[6, 4]] * 10
    with pytest.raises(ValueError, match="正分"):
        allocate_exam_scores(automatic, blocks, request_scores=lambda _: {**proposal(None), 1: 0}, reuse_receipt=True)
    assert step_scores(automatic) == [[6, 4]] * 10

    partial = {"rubric": {"questions": [question(14, part(1), part(2)), *copy.deepcopy(questions)]}}
    whole_question_only = [{"question_id": "Q14", "question_text": "（6 分）计算。"}, *[
        {"question_id": f"Q{n}", "question_text": "计算。"} for n in range(1, 11)
    ]]
    allocate_exam_scores(partial, whole_question_only)
    assert partial["rubric"]["questions"][0]["max_score"] == 6
    assert sum(q["max_score"] for q in partial["rubric"]["questions"]) == 100

    def constrained_proposal(plan):
        q14, *_ = plan["questions"]
        assert q14["fixed_score"] == 6
        assert all(p["fixed_score"] is None for p in q14["parts"])
        return dict(enumerate([1, 1, 2, 2, *([5, 4] * 6), *([5, 5] * 4)], 1))

    allocate_exam_scores(partial, whole_question_only, use_printed_scores=True, request_scores=constrained_proposal)
    assert step_scores(partial)[:2] == [[1, 1], [2, 2]]
    too_few_points = {"rubric": {"questions": [question(14, part(1))]}}
    with pytest.raises(ValueError, match="正分"):
        allocate_exam_scores(too_few_points, [{"question_id": "Q14", "question_text": "（1 分）计算。"}],
                             use_printed_scores=True, request_scores=lambda _: pytest.fail("无解约束不能发送"))
    with pytest.raises(ValueError, match="评分点"):
        apply_integer_question_score(question(14, part(1)), 1)


@pytest.mark.parametrize(
    'q14_total,choice_score', [(148, 3.5), (48, -1)]
)
def test_teacher_scores_save_exactly_with_advisories_and_structure_command(
    editor_env, q14_total, choice_score, monkeypatch
) -> None:
    if q14_total == 48:
        _check_exam_score_allocation_modes()
        from backend.config_generation.score_policy import enforce_integer_scores_by_type
        automatic = [{"question_type": "choice" if index < 6 else "fill_blank" if index < 12 else "calculation",
                      "max_score": 5, "parts": [{"part_id": f"Q{index + 1}", "steps": [
                          {"step_id": "S1", "step_score": 5, "core_goal": "TEST-auto-target"}]}]}
                     for index in range(20)]
        enforce_integer_scores_by_type(automatic)
        assert [question["max_score"] for question in automatic] == [3] * 12 + [8] * 8
        from backend.config_generation.normalization import force_payload_total_score
        from backend.document_parsing.question_blocks import apply_printed_section_score, printed_question_scores

        blocks = [
            {"question_id": "Q1", "question_text": "1．求面积。（6分）"},
            {"question_id": "Q2", "question_text": "判断下列说法。"},
            {"question_id": "Q3", "question_text": "（1）求边长。（4分）"},
            {"question_id": "Q13", "question_text": "计算（每小题6分，共24分）："},
        ]
        for block in blocks[:2]:
            apply_printed_section_score(block, "3")
        printed = printed_question_scores(blocks)
        assert printed == {"Q1": 6, "Q2": 3, "Q13": 24}
        mixed = {"rubric": {"questions": copy.deepcopy(automatic)}, "meta": {"printed_question_scores": printed}}
        for idx, q in enumerate(mixed["rubric"]["questions"], 1):
            q["question_id"] = f"Q{idx}"
        force_payload_total_score(mixed)
        distributed = {q["question_id"]: q["max_score"] for q in mixed["rubric"]["questions"]}
        assert {qid: distributed[qid] for qid in printed} == printed
        assert sum(distributed.values()) == 100
        assert all(1 <= score <= 18 for qid, score in distributed.items() if qid not in printed)
        mixed["rubric"]["questions"] = mixed["rubric"]["questions"][:2]
        mixed["meta"]["printed_question_scores"] = {"Q1": 7.5, "Q2": 12}
        force_payload_total_score(mixed)
        assert [q["max_score"] for q in mixed["rubric"]["questions"]] == [7.5, 12]
        assert mixed["rubric"]["total_score"] == 19.5
        del mixed["meta"]["printed_question_scores"]["Q2"]
        with pytest.raises(ValueError, match="原卷已标 7.5 分"):
            force_payload_total_score(mixed)
        assert [q["max_score"] for q in mixed["rubric"]["questions"]] == [7.5, 0]
        all_objective = [{"question_type": "choice", "max_score": 1, "parts": []} for _ in range(10)]
        enforce_integer_scores_by_type(all_objective)
        assert [question["max_score"] for question in all_objective] == [10] * 10
        short_paper = copy.deepcopy(automatic[:5] + automatic[6:9] + automatic[12:15])
        for question, steps in zip(short_paper, [1] * 8 + [6, 12, 7], strict=True):
            question["max_score"] = steps
            question["parts"][0]["steps"] = [{"step_score": 1} for _ in range(steps)]
        enforce_integer_scores_by_type(short_paper)
        assert [q["max_score"] for q in short_paper] == [5] * 5 + [7] * 3 + [18] * 3
        with pytest.raises(ValueError):
            enforce_integer_scores_by_type(short_paper[:5])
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
    # Whole-config compatibility saves must preserve the same teacher values
    # as the scoring table, including fractions, non-100 totals and advisories.
    _check_scoped_suggestions(client, url, reopened, monkeypatch)
    session = db.sessions.get_grading_session(session_id)
    whole = {"rubric": json.loads(Path(session["rubric_path"]).read_text(encoding="utf-8")),
             "answer_key": json.loads(Path(session["answer_key_path"]).read_text(encoding="utf-8")),
             "meta": {"warnings": []}}
    with monkeypatch.context() as paths:
        paths.setattr(path_manager.get_path_manager(), "_data_root", tmp_path)
        response = client.put(f"/api/sessions/{session_id}/config", json=whole)
        assert response.status_code == 200, response.json()
        assert response.json()["rubric"] == whole["rubric"]
        persisted = client.get(url).json()
    assert [(row["row_id"], row["score"]) for row in persisted["rows"]] == [
        (row["row_id"], row["score"]) for row in reopened["rows"]]
    manual = next(row for row in persisted["rows"] if row["question_id"] == "Q2")
    ai_edit = {"row_id": manual["row_id"], "score": manual["score"] + 1, "suggested_score": True}
    assert client.put(url, json={"revision": persisted["revision"], "edits": [ai_edit]}).status_code == 200
    latest = {r["row_id"]: r for r in client.get(url).json()["rows"]}
    assert latest[manual["row_id"]]["score"] == ai_edit["score"]
    assert not latest[manual["row_id"]]["manual_score"]
    assert any(r["manual_score"] for r in latest.values() if r["question_id"] == "Q17")


def _check_scoped_suggestions(client, url, editor, monkeypatch):
    """Use an isolated protocol double. No real credentials or model adapter."""
    from question_bank.services import ai_tagging_service

    calls = []
    choice = next(r for r in editor["rows"] if r["question_id"] == "Q2")
    step = next(r for r in editor["rows"] if r["question_id"] == "Q17")
    assert choice["manual_score"] and step["manual_score"]
    def note(row, text):
        return {"anchor": row["row_id"], "row_ids": [row["row_id"]], "text": text}

    def patch(**values):
        defaults = dict(score=None, core_goal=None, required_elements=None, equivalent_rules=None,
                        deduction_rules=None, standard_answer=None, accepted_answers=None,
                        part_deduction_rules=None, justification=None, answer_anchor=None)
        return {**defaults, **values}

    class FakeService:
        model = "test"

        def _protocol_adapter(self):
            return self

        def responses(self, **options):
            calls.append(options)
            assert options["allow_retry"] is False
            scopes = json.loads(options["kwargs"]["input"][1]["content"][0]["text"])
            assert [r["question_id"] for n in scopes for r in n["rows"]] == ["Q2", "Q17"]
            assert all("evidence" not in r and "row_id" not in r for n in scopes for r in n["rows"])
            def split(label):
                return patch(score=1, core_goal=label, required_elements=[label], equivalent_rules=[],
                             deduction_rules=[], justification=label, answer_anchor=label)
            return {"output_text": json.dumps({"items": [
                {"index": 0, "operation": "edit", "reason": "", "patches": [patch(score=4)]},
                {"index": 1, "operation": "split", "reason": "", "patches": [split("代入"), split("化简")]},
            ]})}

    body = {"revision": editor["revision"], "request_limit": 1, "confirmed": True,
            "notes": [note(choice, "改成4分"), note(step, "拆成两步")]}
    with monkeypatch.context() as model:
        model.setattr(ai_tagging_service, "AITaggingService", FakeService)
        path = url + "/suggestions"
        assert client.post(path, json={**body, "confirmed": False}).status_code == 422
        assert client.post(path, json={**body, "revision": "stale"}).status_code == 409
        locked = {**body["notes"][0], "anchor": None}
        assert client.post(path, json={**body, "notes": [locked]}).status_code == 422
        assert client.post(path, json={**body, "notes": [note(choice, r"参考 \\host\private")]}).status_code == 422
        assert not calls
        response = client.post(path, json=body)
        assert response.status_code == 200, response.json()
        items = response.json()["items"]
        assert items[0]["patches"] == [{"score": 4}]
        assert [r["score"] for r in items[1]["patches"]] == [1, 1]
        assert items[1]["patches"][1]["row_id"] not in {r["row_id"] for r in editor["rows"]}
        body["notes"][0]["text"] = r"只核对答案 \alpha\beta，不改分值"
        assert client.post(path, json=body).json()["items"][0]["patches"] == [{}]
        assert len(calls) == 2
        assert client.get(url).json() == editor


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


def test_put_saves_once_preserves_source_and_rejects_stale_revision(editor_env, monkeypatch) -> None:
    client, db, _manager, tmp_path = editor_env
    source_payload = _payload()
    source_payload['rubric']['questions'][0]['parts'][0]['part_label'] = '（1）①'
    session_id = _write_config(tmp_path, db, source_payload)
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
    assert saved_row['part_label'] == '（1）①'
    reopened_rows = client.get(f'/api/sessions/{session_id}/config/editor').json()['rows']
    assert reopened_rows[0]['part_label'] == '（1）①'
    reopened = client.get(f"/api/sessions/{session_id}/config/workspace").json()
    assert reopened["source"] is None and reopened["latest_job"] is None
    assert reopened["editor"]["rows"] == reopened_rows
    assert reopened["editor"]["revision"] == body["revision"]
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

    from backend.answer_regions import answer_region_commit_service
    from backend.answer_regions.answer_region_draft_service import (
        AnswerRegionDraftService,
        legacy_template_content_hash,
    )
    from backend.api.dependencies import get_templates_dir
    from question_bank.database.schema import initialize_database

    templates_dir = tmp_path / "templates"
    monkeypatch.setitem(client.app.dependency_overrides, get_templates_dir, lambda: templates_dir)
    monkeypatch.setattr(path_manager.get_path_manager(), "_data_root", tmp_path)
    initialize_database(tmp_path / "databases" / "question_bank.db")
    session_url = f"/api/sessions/{session_id}"
    draft_file = templates_dir / f"session_{session_id}" / "region_draft.json"
    upload_headers = {"Content-Type": "application/pdf", "X-Upload-Filename": "TEST-template.pdf"}

    def two_page_template(label: str) -> bytes:
        with fitz.open() as document:
            document.new_page(width=384, height=512).insert_text((24, 32), f"{label} page 1")
            document.new_page(width=512, height=384).insert_text((32, 24), f"{label} page 2")
            return document.tobytes()

    # A back-first scan is assigned from local header evidence and survives reopening.
    header_box = [[10, 10], [150, 10], [150, 30], [10, 30]]
    headers = iter([([[header_box, "试卷（反面）", 0.99]], 0),
                    ([[header_box, "试卷（正面）", 0.99]], 0)])
    # A scanner briefly holds the package before the first version is published.
    import os

    versions = draft_file.parent / "template-versions"
    real_replace = os.replace
    blocked_once = False

    def busy_package(src, dst, *args, **kwargs):
        nonlocal blocked_once
        if not blocked_once and isinstance(dst, Path) and dst.parent == versions:
            blocked_once = True
            raise PermissionError("TEST busy template package")
        return real_replace(src, dst, *args, **kwargs)

    with monkeypatch.context() as recognition:
        recognition.setattr(os, "replace", busy_package)
        recognition.setattr("backend.document_parsing.local_ocr.get_local_ocr",
                            lambda: lambda image: next(headers))
        automatic = client.post(f"{session_url}/template", content=two_page_template("TEST-auto"),
                                headers=upload_headers)
    assert automatic.status_code == 201, automatic.text
    assert blocked_once and len(list(versions.glob("upload-*"))) == 1
    assert automatic.json()["first_page_role"] == "back"
    assert [(automatic.json()["pages"][side]["width"], automatic.json()["pages"][side]["height"])
            for side in ("front", "back")] == [(820, 615), (615, 820)]
    reopened_auto = client.get(f"{session_url}/regions/workspace").json()
    assert reopened_auto["template"] == automatic.json()
    assert reopened_auto["formal_regions"] == []

    uploaded_template = client.post(f"{session_url}/template?first_page_role=front",
                                    content=two_page_template("Original"), headers=upload_headers)
    assert uploaded_template.status_code == 201, uploaded_template.text
    original = uploaded_template.json()
    box = {"region_uuid": "TEST-q6", "page": "front", "region_order": 1,
           "x": 24, "y": 30, "w": 116, "h": 54, "mapped_question_id": "Q6",
           "mapping_status": "manual", "is_confirmed": False, "multi_region_confirmed": True}
    draft = client.put(f"{session_url}/regions/draft", json={
        "revision": 1, "expected_revision": 0, "regions": [box],
        "expected_template_fingerprint": original["template_fingerprint"],
    })
    assert draft.status_code == 200, draft.text
    assert draft.json()["issues"] == []
    assert client.get(f"{session_url}/regions/readiness").json()["template_ready"] is False

    # Uncertain auto-detection leaves the current template and saved draft intact.
    current_template = db.templates.get_session_template(session_id)
    current_draft = draft_file.read_bytes()
    with monkeypatch.context() as recognition:
        recognition.setattr("backend.document_parsing.local_ocr.get_local_ocr", lambda: lambda image: ([], 0))
        uncertain = client.post(f"{session_url}/template", content=two_page_template("TEST-uncertain"),
                                headers=upload_headers)
    assert uncertain.status_code == 422, uncertain.text
    assert uncertain.json()["error"]["code"] == "template_page_role_required"
    assert db.templates.get_session_template(session_id) == current_template
    assert draft_file.read_bytes() == current_draft

    save_draft = AnswerRegionDraftService.save
    injected = False

    def fail_first_swap_save(self, **kwargs):
        nonlocal injected
        if kwargs["revision"] == 2 and not injected:
            injected = True
            raise OSError("TEST interrupted draft sync")
        return save_draft(self, **kwargs)

    monkeypatch.setattr(AnswerRegionDraftService, "save", fail_first_swap_save)
    swap_url = f"{session_url}/template/page-assignment"
    swap_request = {"first_page_role": "back",
                    "expected_template_fingerprint": original["template_fingerprint"]}
    first_swap = client.put(swap_url, json=swap_request)
    assert first_swap.status_code == 200, first_swap.text
    assert first_swap.json()["changed"] is True and first_swap.json()["draft_sync_pending"] is True
    assert first_swap.json()["template"]["first_page_role"] == "back"
    swapped_fingerprint = first_swap.json()["template"]["template_fingerprint"]
    interrupted = json.loads(draft_file.read_text(encoding="utf-8"))
    assert (interrupted["revision"], interrupted["template_fingerprint"], interrupted["regions"]) == (
        1, original["template_fingerprint"], [box]
    )
    pending = client.get(f"{session_url}/regions/workspace").json()["draft"]
    assert pending["status"] == "swap_pending" and pending["regions"] == []
    recovered = client.put(swap_url, json=swap_request)
    assert recovered.status_code == 200, recovered.text
    assert recovered.json()["changed"] is False and recovered.json()["draft_sync_pending"] is False
    assert recovered.json()["template"]["template_fingerprint"] == swapped_fingerprint
    assert client.put(swap_url, json=swap_request).json() == recovered.json()
    stored = json.loads(draft_file.read_text(encoding="utf-8"))
    switched_box = {**box, "page": "back"}
    assert (stored["revision"], stored["template_fingerprint"], stored["regions"]) == (
        2, swapped_fingerprint, [switched_box]
    )

    replacement = client.post(f"{session_url}/template?first_page_role=front",
                              content=two_page_template("Replacement"), headers=upload_headers)
    assert replacement.status_code == 201, replacement.text
    template = replacement.json()
    fingerprint = template["template_fingerprint"]
    assert fingerprint != swapped_fingerprint
    reuse_workspace = client.get(f"{session_url}/regions/workspace").json()
    assert reuse_workspace["draft"]["status"] == "compatible"
    assert reuse_workspace["draft"]["needs_template_check"] is True
    assert reuse_workspace["draft"]["regions"] == [switched_box]
    assert json.loads(draft_file.read_text(encoding="utf-8")) == stored

    current_assignment = {"first_page_role": "back", "expected_template_fingerprint": fingerprint}
    different_images = client.put(swap_url, json=current_assignment)
    assert different_images.status_code == 409
    assert different_images.json()["error"]["code"] == "template_page_assignment_draft_conflict"
    assert json.loads(draft_file.read_text(encoding="utf-8")) == stored

    # A legacy manifest and draft used the image-content hash. The user can
    # continue the saved boxes and bind them to the current page order.
    front, back = map(Path, json.loads(fingerprint))
    legacy_fingerprint = legacy_template_content_hash(front, back)
    manifest_file = front.with_name("template_upload_manifest.json")
    manifest = json.loads(manifest_file.read_text(encoding="utf-8"))
    manifest_file.write_text(json.dumps({**manifest, "template_fingerprint": legacy_fingerprint}),
                             encoding="utf-8")
    draft_service = AnswerRegionDraftService(draft_file.parent)
    save_draft(draft_service, session_id=session_id, template_fingerprint=legacy_fingerprint,
               revision=2, regions=[switched_box])
    legacy = client.put(swap_url, json=current_assignment)
    assert legacy.status_code == 409 and legacy.json()["error"]["code"] == "template_page_assignment_draft_conflict"
    assert client.get(f"{session_url}/regions/workspace").json()["draft"]["regions"] == [switched_box]
    assert client.put(f"{session_url}/regions/draft", json={
        "revision": 3, "expected_revision": 2, "regions": [switched_box],
        "expected_template_fingerprint": fingerprint,
    }).status_code == 200
    swapped = client.put(swap_url, json=current_assignment)
    assert swapped.status_code == 200 and swapped.json()["draft_sync_pending"] is False
    template = swapped.json()["template"]
    fingerprint = template["template_fingerprint"]
    switched_box = {**switched_box, "page": "front"}
    legacy_rebound = client.get(f"{session_url}/regions/workspace").json()["draft"]
    assert (legacy_rebound["revision"], legacy_rebound["regions"]) == (4, [switched_box])

    changed = _payload()
    for key in ("rubric", "answer_key"):
        question = changed[key]["questions"][-1]
        question["question_id"] = "Q7"
        part = question["parts"][0]
        part["part_id"] = "Q7-P1"
        for step in part.get("steps", []):
            step["step_id"] = "Q7-P1-S1"
    assert client.put(f"{session_url}/config", json=changed).status_code == 200
    workspace = client.get(f"{session_url}/regions/workspace").json()
    assert workspace["template_ready"] is False
    assert [(issue["code"], issue["region_uuid"], issue["question_id"]) for issue in workspace["issues"]] == [
        ("unknown_question_id", box["region_uuid"], "Q6")
    ]
    assert "Q7" in workspace["automatic_candidates"] and "Q6" not in workspace["automatic_candidates"]
    commit_url = f"{session_url}/regions/commit"
    commit_request = {
        "image_sizes": {page: [value["width"], value["height"]] for page, value in template["pages"].items()},
        "expected_template_fingerprint": fingerprint,
        "expected_draft_revision": 4,
        "regions": [switched_box],
    }
    invalid = client.post(commit_url, json=commit_request).json()
    assert invalid["committed"] is False and invalid["issues"] == workspace["issues"]
    repaired_box = {**switched_box, "mapped_question_id": "Q7"}
    repaired = client.put(f"{session_url}/regions/draft", json={
        "revision": 5, "expected_revision": 4, "regions": [repaired_box],
        "expected_template_fingerprint": fingerprint,
    })
    assert repaired.status_code == 200 and repaired.json()["issues"] == []
    later_box = {**repaired_box, "x": 81}
    draft_url = f"{session_url}/regions/draft"
    later_request = {
        "revision": 6, "expected_revision": 5, "regions": [later_box],
        "expected_template_fingerprint": fingerprint,
    }
    assert client.put(draft_url, json=later_request).status_code == 200
    stale_confirmation = {**commit_request, "expected_draft_revision": 5, "regions": [repaired_box]}
    stale_response = client.post(commit_url, json=stale_confirmation)
    assert stale_response.status_code == 409
    assert stale_response.json()["error"]["code"] == "region_draft_revision_conflict"
    legacy_confirmation = {key: value for key, value in stale_confirmation.items() if key != "expected_draft_revision"}
    assert client.post(commit_url, json=legacy_confirmation).status_code == 409
    current_workspace = client.get(f"{session_url}/regions/workspace").json()
    assert (current_workspace["draft"]["revision"], current_workspace["draft"]["regions"]) == (6, [later_box])
    assert current_workspace["formal_regions"] == []
    assert current_workspace["template"]["regions_snapshot_pending"] is False
    assert client.put(draft_url, json={**later_request, "revision": 7, "expected_revision": 6,
                                      "regions": [repaired_box]}).status_code == 200
    current_confirmation = {**stale_confirmation, "expected_draft_revision": 7}

    publish_snapshot = answer_region_commit_service._atomic_write_json
    interrupted_snapshot = False

    def fail_first_snapshot(path, data):
        nonlocal interrupted_snapshot
        if path.name.startswith("regions_confirmed_") and not interrupted_snapshot:
            interrupted_snapshot = True
            raise OSError("TEST interrupted snapshot publication")
        return publish_snapshot(path, data)

    monkeypatch.setattr(answer_region_commit_service, "_atomic_write_json", fail_first_snapshot)
    result = client.post(commit_url, json=current_confirmation).json()
    assert result["committed"] is True and result["snapshot_pending"] is True
    pending_workspace = client.get(f"{session_url}/regions/workspace").json()
    assert pending_workspace["template_ready"] is False
    assert pending_workspace["template"]["regions_snapshot_pending"] is True
    assert pending_workspace["formal_regions"][0]["mapped_question_id"] == "Q7"
    ready_url = f"{session_url}/regions/readiness"
    assert client.get(ready_url).json()["template_ready"] is False
    pending_file = json.loads(draft_file.read_text(encoding="utf-8"))
    pending_draft_write = client.put(draft_url, json={**later_request, "revision": 8, "expected_revision": 7})
    assert pending_draft_write.status_code == 409
    assert pending_draft_write.json()["error"]["code"] == "region_snapshot_pending"
    assert json.loads(draft_file.read_text(encoding="utf-8")) == pending_file
    pending_commit = client.post(commit_url, json={**commit_request, "regions": [later_box]})
    assert pending_commit.status_code == 409
    assert pending_commit.json()["error"]["code"] == "region_snapshot_pending"
    assert client.delete(f"{session_url}/regions/draft").status_code == 409
    before_swap = db.templates.get_session_template(session_id)
    pending_swap = client.put(swap_url, json={"first_page_role": "front",
                                             "expected_template_fingerprint": fingerprint})
    assert pending_swap.status_code == 409
    assert pending_swap.json()["error"]["code"] == "region_snapshot_pending"
    assert db.templates.get_session_template(session_id) == before_swap
    assert json.loads(draft_file.read_text(encoding="utf-8")) == pending_file
    retry_url = f"{session_url}/regions/snapshot/retry"
    retry_request = {"expected_template_fingerprint": fingerprint}
    retry = client.post(retry_url, json=retry_request).json()
    assert retry["committed"] is True and retry["snapshot_pending"] is False
    assert client.get(ready_url).json()["template_ready"] is True
    workflow = json.loads(draft_file.with_name("workflow_state.json").read_text(encoding="utf-8"))
    assert workflow["template_ready"] is True
    assert not draft_file.exists()

    # Reproduce a newer draft already saved by an older application while
    # confirmation was pending. Recovery publishes the original formal boxes.
    interrupted_snapshot = False
    assert client.post(commit_url, json={**current_confirmation, "expected_draft_revision": 0}).json()["snapshot_pending"]
    save_draft(draft_service, session_id=session_id, template_fingerprint=fingerprint,
               revision=8, regions=[later_box])
    retry = client.post(retry_url, json=retry_request).json()
    assert retry["committed"] is True and retry["snapshot_pending"] is False
    recovered = client.get(f"{session_url}/regions/workspace").json()
    assert recovered["template_ready"] is True and recovered["formal_regions"][0]["x"] == 24
    assert (recovered["draft"]["revision"], recovered["draft"]["regions"]) == (8, [later_box])

    # Publishing new scoring criteria cancels an earlier pending confirmation.
    interrupted_snapshot = False
    assert client.post(commit_url, json={**current_confirmation, "expected_draft_revision": 8,
                                        "regions": [later_box]}).json()["snapshot_pending"]
    before_config_change = json.loads(draft_file.read_text(encoding="utf-8"))
    assert client.put(f"{session_url}/config", json=_payload()).status_code == 200
    expired_snapshot = client.post(retry_url, json=retry_request).json()
    assert expired_snapshot["committed"] is False and expired_snapshot["snapshot_pending"] is False
    refreshed = client.get(f"{session_url}/regions/workspace").json()
    assert not refreshed["template_ready"] and refreshed["draft"]["revision"] == 8
    assert [(issue["code"], issue["question_id"]) for issue in refreshed["issues"]] == [("unknown_question_id", "Q7")]
    assert json.loads(draft_file.read_text(encoding="utf-8")) == before_config_change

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

    # 单文件内的答案也有独立题号，上传与重进时使用同一匹配结果。
    combined_pdf = _pdf_bytes([
        ((72, 72), "1. What is 1+1? A.1 B.2"),
        ((72, 100), "2. （6分）已知 0<p<1，且 q>2。"),
        ((72, 128), "求解 u+pv=8，qu-v=4"),
        ((72, 190), "参考答案"), ((72, 220), "1. B"),
    ])
    sources_url = f"/api/sessions/{session_id}/config/sources"
    paper_only = client.post(sources_url, content=combined_pdf, headers={"x-upload-filename": "paper.pdf"})
    assert paper_only.status_code == 201
    assert paper_only.json()["answer_filename"] is None
    assert [(row["question_id"], row["answer_present"])
            for row in paper_only.json()["questions"]] == [("Q1", True), ("Q2", False)]
    assert [row["question_type"] for row in paper_only.json()["questions"]] == ["pending", "pending"]
    single_dir = (
        tmp_path / "uploaded" / "config_sources" / f"session-{session_id}"
        / paper_only.json()["source_id"]
    )
    old_manifest = json.loads((single_dir / "manifest.json").read_text(encoding="utf-8"))
    assert "answer_safe_filename" not in old_manifest
    service = ConfigSourceService(tmp_path / "uploaded")
    reopened_source = service.load_active_public(session_id=session_id)
    assert reopened_source["source_revision"] == paper_only.json()["source_revision"]
    assert [(row["question_id"], row["answer_present"])
            for row in reopened_source["questions"]] == [("Q1", True), ("Q2", False)]

    # 本机采用中断时，同一次整卷识读沿用已保存的返回，不会再次计费。
    from types import SimpleNamespace

    read_headers = {"x-upload-filename": "paper.pdf", "x-source-read-token": "f" * 32}
    read_calls = []
    read_schema = {}

    def whole_paper_reply(**request):
        request["_record_attempt"](1)
        read_calls.append(request["request_id"])
        read_schema.update(request["kwargs"]["text"]["format"]["schema"]["$defs"])
        items = [
            {"number": 1, "question_lines": ["What is 1+1? A.1 B.2"],
             "answer_lines": ["B", r"$1+1=2\ (\text{B})$"], "answer_pages": [1]},
            {"number": 2, "question_lines": [
                "<p>（6分）</p>", r"已知 $0<p<1$，且 $q>2$。<p></p>",
                r"求解 $\begin{cases}u+pv=8\\", r"qu-v=4\end{cases}$",
            ], "answer_lines": [], "answer_pages": []},
        ]
        return {"output_text": json.dumps({"paper_title": "TEST", "declared_total": None, "general_notes": [],
            "questions": [dict(item, kind="其他", max_score=None, question_pages=[1], figures=[],
                               review_notes=["TEST 模型的额外数学点评"])
                          for item in items]}), "status": "completed"}

    def interrupt_adoption(*args):
        raise OSError("TEST local source activation interrupted")

    with monkeypatch.context() as patch_read:
        patch_read.setattr("backend.jobs.default_handlers._active_llm_settings", lambda: SimpleNamespace(
            api_key="TEST-key", config_api_key="TEST-key", config_model="TEST-model",
            config_base_url="https://compatible.example/v1", policy_profile={}, config_reasoning_effort=None,
        ))

        def fake_read_transport(_key, base_url, _profile, *, reasoning_effort):
            assert base_url == "https://compatible.example/v1" and reasoning_effort is None
            return SimpleNamespace(responses=whole_paper_reply)

        patch_read.setattr("backend.config_workspace.whole_paper_read.LLMProtocolAdapter", fake_read_transport)
        with monkeypatch.context() as patch_save:
            patch_save.setattr(ConfigSourceService, "_activate_source_locked", interrupt_adoption)
            interrupted = client.post(sources_url, content=combined_pdf, headers=read_headers)
        assert interrupted.status_code == 422
        assert client.get(sources_url + "/active").json()["source_id"] == reopened_source["source_id"]
        recovered = client.post(sources_url, content=combined_pdf, headers=read_headers)
        assert recovered.status_code == 201
        assert recovered.json()["read_method"] == "whole_paper"
        assert [(row["question_id"], row["answer_present"]) for row in recovered.json()["questions"]] == [
            ("Q1", True), ("Q2", False),
        ]
        assert [row["question_type"] for row in recovered.json()["questions"]] == ["pending", "pending"]
        assert all(not row["parse_warnings"] for row in recovered.json()["questions"])
        assert "review_notes" not in read_schema["_Question"]["properties"]
        assert "image_description" not in read_schema["_Figure"]["properties"]
        reopened = client.get(sources_url + "/active")
        assert reopened.status_code == 200 and reopened.json() == recovered.json()
        # Reopening the saved receipt must preserve comparisons and the entire system.
        second = reopened.json()["questions"][1]
        condition = "已知 $0<p<1$，且 $q>2$。"
        assert condition in second["question_preview"]
        blocks = second["rich_content"]["question_blocks"]
        assert [b["text"] for b in blocks] == [
            condition, r"求解 $\begin{cases}u+pv=8\\ qu-v=4\end{cases}$",
        ]
        assert client.post(sources_url, content=combined_pdf, headers=read_headers).json()["source_id"] == recovered.json()["source_id"]
        assert read_calls == [read_headers["x-source-read-token"]]
        from docx.oxml import parse_xml
        from question_bank.importers.batch_importer import _freeze_source_answer_blocks

        read_source = service.load_active_record(session_id=session_id)
        answer_blocks = read_source.bank_source_material()["1"]["answer_blocks"]
        stored = _freeze_source_answer_blocks(answer_blocks)
        math_text = "".join(text for block in stored
                            for text in parse_xml(block["xml"]).xpath(".//m:oMath//m:t/text()"))
        assert math_text == "1+1=2 (B)"

        from io import BytesIO
        from docx import Document
        from PIL import Image

        def word_with_figure(text, color):
            figure = BytesIO()
            Image.new("RGB", (24, 16), color).save(figure, "PNG")
            doc = Document()
            paragraph = doc.add_paragraph(text)
            paragraph.add_run().add_picture(BytesIO(figure.getvalue()))
            output = BytesIO()
            doc.save(output)
            return output.getvalue(), figure.getvalue()

        word, stem_figure = word_with_figure("1. 如图，选择正确图形。 A.", "red")
        key, answer_figure = word_with_figure("1. 【答案】A", "blue")

        def word_read(_paper, _answer, *, record_attempt, **_options):
            record_attempt(1)
            return {"status": "completed", "finish_reason": "stop", "raw": json.dumps({
                "paper_title": "TEST", "declared_total": None, "general_notes": [],
                "questions": [{"number": 1, "kind": "其他", "max_score": None,
                    "question_pages": [1], "answer_pages": [1],
                    "question_lines": ["如图，选择正确图形。 A.[[FIG:q1-I01]]"],
                    "answer_lines": ["【答案】A[[FIG:a1-I01]]"],
                    "figures": [{"ref": ref, "document": role, "page": 1, "box1000": [0, 0, 1000, 1000]}
                        for ref, role in (("q1-I01", "paper"), ("a1-I01", "answer"))]}],
            })}

        patch_read.setattr("backend.config_workspace.whole_paper_read.request_read", word_read)
        read_word = client.post(sources_url, content=word + key, headers={
            "x-upload-filename": "paper.docx", "x-answer-filename": "key.docx",
            "x-answer-size": str(len(key)), "x-source-read-token": "e" * 32,
        })
        assert read_word.status_code == 201, read_word.text
        assert read_word.json()["questions"][0]["question_type"] == "pending"
        material = _analysis_inputs(service, session_id, read_word.json())["Q1"]
        assert "A.〔题图1〕" in material["question_text"]
        assert "A〔答案图1〕" in material["answer_text"]
        assert material["question_images"] == [stem_figure]
        assert material["answer_images"] == [answer_figure]
        for asset in read_word.json()["assets"]:
            assert client.get(asset["asset_url"]).content in material[asset["asset_kind"] + "_images"]

    _check_whole_paper_receipt_numbering(client, service, session_id, monkeypatch)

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
    assert all(item["has_answer_asset"] and item["answer_present"] for item in body["questions"])

    source_dir = (
        tmp_path / "uploaded" / "config_sources" / f"session-{session_id}"
        / body["source_id"]
    )
    manifest = json.loads((source_dir / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["answer_safe_filename"] == "answer.pdf"
    assert all(item["answer"] for item in manifest["asset_files"].values())
    inventory = manifest["file_inventory"]
    assert inventory["source.pdf"]["role"] == "source"
    assert inventory["answer-source.pdf"]["role"] == "answer_source"
    assert (source_dir / "source.pdf").read_bytes() == paper_bytes
    assert (source_dir / "answer-source.pdf").read_bytes() == answer_bytes
    assert not (source_dir / ".source.tmp").exists()
    for name, item in inventory.items():
        data = (source_dir / name).read_bytes()
        assert (item["size_bytes"], item["sha256"]) == (len(data), hashlib.sha256(data).hexdigest())
    for question_id, assets in manifest["asset_files"].items():
        for kind, name in assets.items():
            if name:
                assert (inventory[name]["question_id"], inventory[name]["asset_kind"]) == (question_id, kind)
    assert [inventory[name]["page_index"] for name in manifest["whole_page_files"]] == [1]

    from backend.config_workspace.secure_fs import SecureRootFilesystem
    from contextlib import contextmanager

    create_file = SecureRootFilesystem.create_exclusive

    @contextmanager
    def interrupt_answer_archive(self, path, **options):
        with create_file(self, path, **options) as stream:
            yield stream
            if path.name == "answer-source.pdf":
                raise OSError("TEST answer archive interrupted")

    existing_sources = set(source_dir.parent.iterdir())
    with monkeypatch.context() as interrupted:
        interrupted.setattr(SecureRootFilesystem, "create_exclusive", interrupt_answer_archive)
        failed = client.post(
            f"/api/sessions/{session_id}/config/sources",
            content=paper_bytes + answer_bytes,
            headers={"x-upload-filename": "paper.pdf", "x-answer-filename": "answer.pdf",
                     "x-answer-size": str(len(answer_bytes))},
        )
    assert failed.status_code == 422
    assert service.load_active_public(session_id=session_id)["source_revision"] == body["source_revision"]
    for abandoned in set(source_dir.parent.iterdir()) - existing_sources:
        assert not any(path.is_file() for path in abandoned.rglob("*"))

    write_json = SecureRootFilesystem.write_json_atomic

    def fail_active_write(self, path, value):
        if path.name == "active.json":
            raise OSError("TEST active source write interrupted")
        return write_json(self, path, value)

    with monkeypatch.context() as interrupted:
        interrupted.setattr(SecureRootFilesystem, "write_json_atomic", fail_active_write)
        failed = client.post(
            f"/api/sessions/{session_id}/config/sources",
            content=paper_bytes + answer_bytes,
            headers={"x-upload-filename": "paper.pdf", "x-answer-filename": "answer.pdf",
                     "x-answer-size": str(len(answer_bytes))},
        )
    assert failed.status_code == 422
    assert service.load_active_public(session_id=session_id)["source_revision"] == body["source_revision"]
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

    examples = Path(__file__).parent / "fixtures" / "pdf_layout"
    _check_same_word_pdf_material(client, service, session_id, tmp_path)
    _check_subpart_material(client, service, session_id, monkeypatch, tmp_path)
    _check_scanned_pdf_review(client, session_id, monkeypatch, tmp_path)
    _check_scanned_material(client, service, session_id, tmp_path, monkeypatch)
    # Reprint at a different scale with physical crop marks; changing only TrimBox
    # must not turn a clean footer into a cut through a continuation or a score.
    from backend.document_parsing.rubric_auto_cropper import locate_pdf_question_regions
    with fitz.open(examples / "continued-footer.pdf") as original, fitz.open() as reprint:
        for index, source_page in enumerate(original):
            page = reprint.new_page(width=640, height=410)
            dest = fitz.Rect(26, 24, 26+source_page.rect.width*.94, 24+source_page.rect.height*.94)
            page.show_pdf_page(dest, original,index)
            for x,dx in [(8,1),(632,-1)]:
                for y,dy in [(8,1),(402,-1)]:
                    page.draw_polyline([(x+11*dx,y),(x,y),(x,y+11*dy)],width=.6)
        absent = reprint.tobytes()
        for page in reprint:
            page.set_trimbox(fitz.Rect(20,20,620,390))
        supplied = reprint.tobytes()
    for changed in (absent,supplied):
        located = locate_pdf_question_regions(changed)
        assert not located["issues"] and [q for _,q,_ in located["question_marks"]] == ["Q1","Q2","Q3","Q4"]
        texts = [record[2] for record in located["records"]]
        assert any("接上页" in text for text in texts) and any("3分" in text for text in texts)
        assert not any("练习册" in text for text in texts)
    three = _pdf_bytes([((60,45),"1. 计算 1+1。"),((60,95),"2. 计算 2+2。"),((60,145),"3. 计算 3+3。")])
    key3 = _pdf_bytes([((60,45),"1. 2"),((60,95),"2. 4"),((60,145),"3. 6")])
    partial = client.post(f"{session_url}/config/sources",content=three+key3,
        headers={"x-upload-filename":"three.pdf","x-answer-filename":"three-key.pdf","x-answer-size":str(len(key3))})
    assert partial.status_code == 201,partial.text
    req = {k: partial.json()[k] for k in ("source_id","source_revision")}
    req.update(expected_question_count=4,sync_to_question_bank=True,curriculum_volume_id="bnu24-math-g8-upper")
    with monkeypatch.context() as billing:
        billing.setattr("backend.api.routers.config._submit_config_generation",lambda *a,**kw: pytest.fail("missing last question queued"))
        for op in ("generation-preview","generate-from-source"):
            resp=client.post(f"{session_url}/config/{op}",json=req)
            assert resp.status_code==422 and "缺第 4 题" in resp.json()["error"]["message"],resp.text
    gold = json.loads((examples / "expected.json").read_text(encoding="utf-8"))
    for case_number, (paper_name, key_name) in enumerate(gold["pairs"], 1):
        paper_file, key_file = examples / paper_name, examples / key_name
        key_bytes = key_file.read_bytes()
        checked = client.post(f"{session_url}/config/sources", content=paper_file.read_bytes() + key_bytes,
                              headers={"x-upload-filename": paper_name, "x-answer-filename": key_name,
                                       "x-answer-size": str(len(key_bytes))})
        assert checked.status_code == 201, (paper_name, checked.text)
        body = checked.json()
        assert [(q["question_id"], q["has_question_asset"], q["has_answer_asset"]) for q in body["questions"]] == [
            (qid, True, True) for qid in gold["contents"]
        ], paper_name
        source_record = service.load_for_generation(session_id=session_id, source_id=body["source_id"],
                                                    source_revision=body["source_revision"])
        source_record.require_analysis_layout()
        if paper_name == "compact.pdf":
            # A residual OCR crop contains just the rule of this printed fraction.
            fraction = source_record.private_blocks[3]["question_text"]
            assert fraction.count(r"\frac{6}{15}") == 1 and "[[IMAGE:" not in fraction, fraction
        if footer := gold["footer_cases"].get(paper_name):
            stems = {b["question_id"]: "".join(b["question_text"].split()) for b in source_record.private_blocks}
            assert all(footer["exclude"] not in stem for stem in stems.values()), paper_name
            for qid, phrases in footer["keep"].items():
                assert all(phrase in stems[qid] for phrase in phrases), (paper_name, qid, stems[qid])
        prepared_pdf = service.prepare_generation_input(source_record, [], "batched")
        _check_pdf_crops(paper_file, gold["regions"][paper_name], source_record, prepared_pdf, "question")
        _check_pdf_crops(key_file, gold["regions"][key_name], source_record, prepared_pdf, "answer")
        bank_db, bank_ids = _check_pdf_bank_copy(source_record, tmp_path / f"qb{case_number}")
        if key_name == "piecewise-key.pdf":
            from xml.etree import ElementTree as ET
            from question_bank.services.rich_content_service import load_question_rich_content
            answer = source_record.private_blocks[1]["answer_text"]
            assert r"\begin{cases}-3x+2 & (x≥0) \\ 3x-2 & (x<0)\end{cases}" in answer
            rich = load_question_rich_content(bank_ids["Q2"], bank_db.parent.parent / "question_bank/rich_content")
            math = {"m": "http://schemas.openxmlformats.org/officeDocument/2006/math"}
            rows = [row for block in rich["answer_blocks"] for row in ET.fromstring(block["xml"]).findall(".//m:d/m:e/m:m/m:mr", math)]
            assert [["".join(t.text or "" for t in cell.findall(".//m:t", math))
                     for cell in row.findall("m:e", math)] for row in rows] == [
                ["-3x+2", "(x≥0)"], ["3x-2", "(x<0)"]]
        if key_name == "table-key.pdf":
            # Previously imported image-only questions still compare the original answer pixels.
            import base64
            legacy = replace(source_record, private_blocks=tuple({
                **b, "pdf_material_roles": [], "semantic_source": "images", "answer_semantic_source": "images",
                "question_text": f"第 {b['question_id'][1:]} 道图片试题", "answer_text": "",
                "question_blocks": [], "answer_blocks": [],
            } for b in source_record.private_blocks), private_question_images={
                qid: {"question": base64.b64encode(Path(path).read_bytes()).decode(),
                      "answer": base64.b64encode(Path(source_record.private_answer_files[qid]).read_bytes()).decode()}
                for qid, path in source_record.private_question_files.items()})
            legacy_db, legacy_ids = _check_pdf_bank_copy(legacy, tmp_path / "legacy-bank")
            def changed_table(ref, printed, corrected):
                with fitz.open(key_file) as document:
                    page = document[0]
                    span, = [s for block in page.get_text("dict")["blocks"] for line in block.get("lines", ())
                             for s in line["spans"] if s["text"] == printed]
                    page.add_redact_annot(fitz.Rect(span["bbox"]), fill=(1, 1, 1))
                    page.apply_redactions()
                    page.insert_text(span["origin"], corrected, fontsize=span["size"], fontname="china-s")
                    revised = document.tobytes()
                # Each example represents a separate import whose source is still active.
                exam = db.sessions.create_grading_session(f"TEST-table-{ref}", "", "")
                resp = client.post(f"/api/sessions/{exam}/config/sources", content=paper_file.read_bytes()+revised,
                    headers={"x-upload-filename": paper_name, "x-answer-filename": key_name, "x-answer-size": str(len(revised))})
                assert resp.status_code == 201, resp.text
                new = resp.json()
                rec = service.load_for_generation(session_id=exam, source_id=new["source_id"], source_revision=new["source_revision"])
                rec.require_analysis_layout()
                values = {b["question_id"]: b["answer_text"] for b in rec.private_blocks}
                assert values[ref] == corrected, values
                return service.prepare_generation_input(rec, [], "batched")
            from backend.config_workspace.sources import QuestionDecision
            edited = service.prepare_generation_input(source_record,
                [QuestionDecision(question_id="Q1", excluded=False,answer_confirmed=True,answer_override="38")], "batched")
            cases = [(prepared_pdf, "Q1", True, False), (prepared_pdf, "Q2", False, False),
                     (edited, "Q1", False, False), (changed_table("Q2", "12/7", "13/7"), "Q1", True, True),
                     (changed_table("Q1", "37", "38"), "Q1", False, False)]
            _check_pdf_answer_reuse(legacy_db, legacy_ids, service.prepare_generation_input(legacy, [], "batched"),
                                    text_inputs=cases)

    old_pdf = replace(source_record, private_blocks=tuple(
        {**block, "pdf_boundaries_checked": True} for block in source_record.private_blocks))
    with pytest.raises(ConfigSourceParseError, match="页脚核对记录"):
        old_pdf.require_analysis_layout()

    for case in gold["blocked"]:
        paper = (examples / case["paper"]).read_bytes()
        headers = {"x-upload-filename": case["paper"]}
        if case["key"]:
            key = (examples / case["key"]).read_bytes()
            headers.update({"x-answer-filename": case["key"], "x-answer-size": str(len(key))})
            paper += key
        broken = client.post(f"{session_url}/config/sources", content=paper, headers=headers)
        assert broken.status_code == 201, case
        source = broken.json()
        assert any(case["reason"] in warning for q in source["questions"] for warning in q["parse_warnings"]), case
        request = {"source_id": source["source_id"], "source_revision": source["source_revision"],
                   "generation_mode": "batched", "sync_to_question_bank": True,
                   "curriculum_volume_id": "bnu24-math-g8-upper"}
        with monkeypatch.context() as billing:
            billing.setattr("backend.api.routers.config._submit_config_generation",
                            lambda *a, **kw: pytest.fail("incomplete PDF reached the paid job queue"))
            result = client.post(f"{session_url}/config/generate-from-source", json=request)
        assert result.status_code == 422 and result.json()["error"]["details"]["reason"] == "pdf_layout_unconfirmed", case
        assert "第 1 页" in result.json()["error"]["message"], case

    # Separate Word answers use the same ingestion source and survive reload.
    from io import BytesIO
    from docx import Document
    from PIL import Image

    # A Word drawing reused in both the stem and answer must survive upload,
    # reopening after relocation, and both public image previews without a role collision.
    picture = BytesIO()
    Image.new("RGB", (32, 32), "white").save(picture, format="PNG")
    illustrated = Document()
    title = illustrated.add_paragraph("数学测试试卷")
    placeholder = BytesIO()
    Image.new("RGB", (36, 35), (255, 255, 254)).save(placeholder, format="PNG")
    title.add_run().add_picture(BytesIO(placeholder.getvalue()))
    illustrated.add_paragraph("01. 看图计算。")
    illustrated.add_paragraph("7.64 是图中标出的长度。")
    illustrated.add_picture(BytesIO(picture.getvalue()))
    illustrated.add_paragraph("2. 如图，求三角形的周长。")
    illustrated.add_paragraph("3. 如下表所示，求平均数。")
    illustrated.add_paragraph("参考答案")
    illustrated.add_paragraph("1. 【答案】2")
    illustrated.add_picture(BytesIO(picture.getvalue()))
    illustrated.add_paragraph("【解析】根据图形可得。")
    illustrated.add_paragraph("Q2: 【答案】12")
    illustrated.add_picture(BytesIO(picture.getvalue()))
    illustrated.add_paragraph("3. 【答案】5")
    combined = BytesIO()
    illustrated.save(combined)
    shared_image = client.post(f"/api/sessions/{session_id}/config/sources",
        content=combined.getvalue(), headers={"x-upload-filename": "shared-image.docx"})
    assert shared_image.status_code == 201, shared_image.json()
    source_group = Path("config_sources") / f"session-{session_id}"
    moved_upload = tmp_path / "TEST-moved" / "uploaded"
    copytree(tmp_path / "uploaded" / source_group, moved_upload / source_group)
    # Older Word drafts stored a whole-paper blocker for a floating drawing inside one question.
    manifest_path = moved_upload / source_group / shared_image.json()["source_id"] / "manifest.json"
    old_manifest = json.loads(manifest_path.read_bytes())
    old_manifest["private_blocks"][0]["material_issues"] = [
        "第 1 题题面无法确定公式图是否已包含旁边的数式。请核对原件，尚未发送 AI。",
    ]
    manifest_path.write_text(json.dumps(old_manifest, ensure_ascii=False), encoding="utf-8")
    image_url = f"/api/sessions/{session_id}/config/sources/{shared_image.json()['source_id']}/questions/Q1/assets"
    with monkeypatch.context() as moved:
        moved.setitem(client.app.dependency_overrides, get_config_source_service, lambda: ConfigSourceService(moved_upload))
        reopened_image = client.get(f"/api/sessions/{session_id}/config/sources/active")
        assert reopened_image.status_code == 200
        stem_image = client.get(f"{image_url}/question/0")
        answer_image = client.get(f"{image_url}/answer/0")
    assert reopened_image.json() == shared_image.json()
    image_question = reopened_image.json()["questions"][0]
    assert reopened_image.json()["ambiguous_assets"] == []
    assert "7.64" in image_question["question_preview"]
    assert "12" in reopened_image.json()["questions"][1]["answer_preview"]
    assert not image_question["parse_warnings"]
    assert image_question["has_question_asset"] and image_question["has_answer_asset"]
    assert stem_image.status_code == answer_image.status_code == 200
    assert stem_image.content == answer_image.content == picture.getvalue()
    missing_figure, missing_table = shared_image.json()["questions"][1:]
    assert missing_figure["word_material_refs"] == ["figure"] and missing_figure["has_answer_asset"]
    assert missing_table["word_material_refs"] == ["table"]
    request = {key: shared_image.json()[key] for key in ("source_id", "source_revision")}
    request.update(expected_question_count=3, sync_to_question_bank=True, curriculum_volume_id="bnu24-math-g8-upper")
    with monkeypatch.context() as guarded:
        guarded.setattr("backend.api.routers.config._submit_config_generation",
                        lambda *a, **kw: pytest.fail("缺少题面图表时不能创建付费任务"))
        blocked = client.post(f"{session_url}/config/generate-from-source", json=request)
    assert blocked.status_code == 422, blocked.text
    assert all(issue in blocked.json()["error"]["message"] for issue in ("Q2", "缺题图", "Q3", "缺表格"))
    unchanged = client.get(f"{session_url}/config/sources/{request['source_id']}/word-material-comparison")
    assert unchanged.status_code == 200 and unchanged.json()["moves"] == []
    assert unchanged.json()["warnings"] == ["Q2 的原卷重拆题面仍缺题图。", "Q3 的原卷重拆题面仍缺表格。"]
    _check_word_floating_ownership(client, session_url, tmp_path, monkeypatch)


def _seed_linked_editor_evidence(client, db, tmp_path):
    from backend.api.dependencies import get_question_bank_db_path
    from question_bank.database.schema import connect, initialize_database
    from question_bank.solution_evidence.contracts import CoreResolution, QuestionSolutionEvidence
    from question_bank.solution_evidence.repository import SolutionEvidenceRepository
    from question_bank.solution_evidence.part_assessments import current_inputs
    from question_bank.solution_evidence.evidence_snapshot import build_session_snapshot, write_snapshot
    from question_bank.solution_evidence.knowledge_links import replace_point_links
    from question_bank.training_criteria.analysis import solution_evidence_source_content_hash
    from question_bank.taxonomy.curriculum_catalog import curriculum_volume
    from tests.current_knowledge_support import install_current_knowledge

    bank = tmp_path / "databases" / "question_bank.db"
    initialize_database(bank)
    release = install_current_knowledge(bank, taxonomy_revision=12)
    with connect(bank) as conn:
        volume = curriculum_volume(volume_id="bnu24-math-g7-upper")
        conn.execute("INSERT INTO papers(id,title,import_status,grade,semester,textbook_version) "
                     "VALUES(1,'TEST-editor-paper','ready',?,?,?)",
                     (volume["grade"], volume["semester"], volume["textbook_version"]))
        conn.execute("INSERT INTO questions(id,paper_id,question_number,question_text,answer_text,question_type,difficulty) "
                     "VALUES(1,1,'1','TEST-解方程并证明结果','TEST-先代入，再计算并检验','解答题',5)")
        skill_rows = conn.execute("SELECT stable_key,display_name FROM knowledge_graph_node_profiles "
            "WHERE release_id=? AND node_kind='skill' AND status='active' ORDER BY stable_key LIMIT 2", (release,)).fetchall()
        if len(skill_rows) != 2:
            skill_rows = conn.execute("SELECT stable_key,display_name FROM knowledge_graph_node_profiles "
                "WHERE release_id=? AND stable_key LIKE 'sk_%' AND status='active' ORDER BY stable_key LIMIT 2", (release,)).fetchall()
        skills = [str(row[0]) for row in skill_rows]
        assert len(skills) == 2
        question = current_inputs(bank, [1], conn, data_root=tmp_path)[1]

    class Resolver:
        def resolve(self, key):
            return CoreResolution("resolved", (key,))

    points = [{
        "evidence_point_id": f"point-{index}", "step_index": index,
        "target": f"TEST-target-{index}", "justification": f"TEST-reason-{index}",
        "answer_anchor": f"TEST-anchor-{index}", "observable_evidence": f"TEST-observable-{index}",
        "depends_on": [f"point-{index - 1}"] if index > 1 else [],
        "fine_term_links": [{"fine_term_id": skills[(index - 1) % 2],
                             "fine_term_name": str(skill_rows[(index - 1) % 2][1]), "role": "direct"}],
        "equivalent_rules": [f"TEST-equivalent-{index}"], "counterexamples": [f"TEST-counterexample-{index}"],
    } for index in (1, 2, 3)]
    part = {"part_id": "part-1", "label": "(1)", "response_mode": "process_required",
            "canonical_answer": "", "accepted_forms": [], "full_answer": "TEST-complete-solution",
            "proof_obligations": [], "visual_requirements": [], "deduction_policy": ["TEST-process-required"],
            "allow_alternative_methods": True, "evidence_points": points}
    second = copy.deepcopy(part)
    second.update(part_id="part-2", label="(2)", evidence_points=[{
        **copy.deepcopy(points[0]), "evidence_point_id": "point-4", "step_index": 1,
        "target": "TEST-target-4", "observable_evidence": "TEST-observable-4",
    }])
    evidence = QuestionSolutionEvidence.from_model_dict({
        "schema_version": "question-solution-evidence-v2", "question_id": 1,
        "parts": [part, second], "auxiliary_rules": [], "rationale": "TEST-teacher-seed", "confidence": 1,
    }, question_id=1, source_content_hash=solution_evidence_source_content_hash(question), resolver=Resolver())
    with connect(bank) as conn:
        version = SolutionEvidenceRepository(bank).adopt_editor_revision(
            evidence, source_reference="TEST-initial-editor", graph_release_id=release, connection=conn)
        from question_bank.solution_evidence.link_storage import delete_own_links
        delete_own_links(conn, version)
        replace_point_links(conn, evidence_version_id=version, question_id=1, graph_release_id=release,
            source_kind="teacher", source_reference="TEST-effective-links", points=[{
                "part_id": source_part["part_id"], "evidence_point_id": point["evidence_point_id"],
                "links": [{"stable_key": point["fine_term_links"][0]["fine_term_id"],
                           "term_id": point["fine_term_links"][0]["fine_term_id"], "role": "direct", "weight": 0.7}],
            } for source_part in (part, second) for point in source_part["evidence_points"]])
        training_before = dict(conn.execute("SELECT * FROM training_criterion_versions WHERE version_id=?", (version,)).fetchone())
    payload = _payload()
    rubric = payload["rubric"]["questions"][0]
    rubric.update(question_type="calculation", source_evidence_version_id=version)
    rubric["parts"] = [{"part_id": f"Q1(P{index})", "part_score": 6 if index == 1 else 11,
        "steps": [{"step_id": f"S{offset}", "step_score": 2 if index == 1 else 11,
                   "core_goal": point["target"], "required_elements": ["TEST-stale-required"],
                   "deduction_rules": ["TEST-stale-deduction"], "equivalent_rules": ["TEST-stale-equivalent"],
                   "evidence_point_ids": [point["evidence_point_id"]], "allow_alternative_methods": True}
                  for offset, point in enumerate(source_part["evidence_points"], 1)]}
        for index, source_part in enumerate((part, second), 1)]
    answer = payload["answer_key"]["questions"][0]
    answer["parts"] = [{"part_id": p["part_id"], "answer": "TEST-answer", "analysis": "TEST-analysis", "step_milestones": []}
                       for p in rubric["parts"]]
    initial = tmp_path / "TEST-editor-config"
    initial.mkdir()
    (initial / "rubric.json").write_text(json.dumps(payload["rubric"]), encoding="utf-8")
    (initial / "answer.json").write_text(json.dumps(payload["answer_key"]), encoding="utf-8")
    session_id = db.sessions.create_grading_session("TEST-linked-editor", str(initial / "rubric.json"), str(initial / "answer.json"))
    snapshot = build_session_snapshot(bank, source_to_bank={"Q1": 1}, data_root=tmp_path)
    write_snapshot(tmp_path / "uploaded", session_id, snapshot)
    db.sessions.update_question_bank_sync_state(session_id, state="ready", details={"exam_intake_complete": True})
    history = db.sessions.create_grading_session("TEST-old-exam", str(initial / "rubric.json"), str(initial / "answer.json"))
    history_path = write_snapshot(tmp_path / "uploaded", history, snapshot)
    client.app.dependency_overrides[get_question_bank_db_path] = lambda: bank
    return session_id, bank, version, skills, training_before, history_path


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

    whole = {"rubric": json.loads(Path(old["rubric_path"]).read_text(encoding="utf-8")),
             "answer_key": json.loads(Path(old["answer_key_path"]).read_text(encoding="utf-8")),
             "meta": {"warnings": []}}
    with monkeypatch.context() as paths:
        paths.setattr(path_manager.get_path_manager(), "_data_root", tmp_path)
        with pytest.raises(RuntimeError, match="private database failure"):
            client.put(f"/api/sessions/{session_id}/config", json=whole)
    current = db.sessions.get_grading_session(session_id)
    assert (current["rubric_path"], current["answer_key_path"]) == (old["rubric_path"], old["answer_key_path"])
    assert list((tmp_path / "uploaded").glob("*editor*")) == []

    original_bind = type(manager.store).update_session_config_if_idle.__get__(manager.store)
    session_id, bank, old_version, skills, training_before, history_path = _seed_linked_editor_evidence(client, db, tmp_path)
    from question_bank.database.schema import connect
    from question_bank.solution_evidence.evidence_snapshot import load_snapshot
    from question_bank.solution_evidence.repository import SolutionEvidenceRepository
    from question_bank.solution_evidence.knowledge_links import load_point_links
    from backend.config_workspace import evidence_save

    history_bytes = history_path.read_bytes()
    url = f"/api/sessions/{session_id}/config/editor"
    original = client.get(url).json()
    rows = [row for row in original["rows"] if row["question_id"] == "Q1"]
    assert all(row["evidence"]["version_id"] == old_version for row in rows)
    assert rows[0]["evidence"]["points"][0]["links"] == [{
        "stable_key": skills[0], "name": rows[0]["evidence"]["points"][0]["links"][0]["name"],
        "role": "direct", "weight": 0.7,
    }]
    assert rows[0]["evidence"]["points"][0]["links"][0]["name"] != skills[0]

    def explicit_step(row):
        point = row["evidence"]["points"][0]
        return {"step_id": row["step_id"], "score": row["score"], "core_goal": row["core_goal"],
                "source_step_ids": [row["step_id"]], "evidence": {
                    **{key: copy.deepcopy(point[key]) for key in (
                        "justification", "answer_anchor", "observable_evidence", "depends_on",
                        "equivalent_rules", "counterexamples", "answer_kind")},
                    "links": [{key: link[key] for key in ("stable_key", "role", "weight")} for link in point["links"]]}}

    merged = explicit_step(rows[0])
    merged.update(step_id="S12", source_step_ids=["S1", "S2"], score=4, core_goal="TEST-combined-target")
    merged["evidence"].update(justification="TEST-teacher-merged-reason", answer_anchor="TEST-teacher-merged-anchor",
        observable_evidence="TEST-teacher-merged-observable", depends_on=["point-1"], equivalent_rules=["TEST-teacher-equivalent"],
        counterexamples=["TEST-teacher-counterexample"])
    added = copy.deepcopy(merged)
    added.update(step_id="S-new", source_step_ids=[], score=1, core_goal="TEST-new-target")
    added["evidence"].update(justification="TEST-new-reason", answer_anchor="TEST-new-anchor",
        observable_evidence="TEST-new-observable", depends_on=["S12"], links=[])
    command = {"kind": "replace_question_structure", "question_id": "Q1",
        "sync_evidence": {"operation_id": "TEST-adjacent-merge", "evidence_version_id": old_version}, "parts": [
            {"part_id": "Q1(P1)", "steps": [merged, added, explicit_step(rows[2])]},
            {"part_id": "Q1(P2)", "steps": [explicit_step(rows[3])]},
        ]}
    request = {"revision": original["revision"], "edits": [
        {"row_id": rows[2]["row_id"], "answer_only_max_score": None,
         "required_elements": ["TEST-condition-a", "TEST-condition-b"], "deduction_rules": ["TEST-explicit-rule"]},
        {"row_id": rows[3]["row_id"], "score": rows[3]["score"]},
    ], "commands": [command]}
    conflict = copy.deepcopy(request)
    conflict["commands"][0]["parts"][0]["steps"][0]["evidence"]["links"].append(
        {"stable_key": skills[1], "role": "direct", "weight": 0.7})
    assert client.put(url, json=conflict).status_code == 422
    nonadjacent = copy.deepcopy(request)
    nonadjacent["commands"][0]["parts"][0]["steps"][0]["source_step_ids"] = ["S1", "S3"]
    assert client.put(url, json=nonadjacent).status_code == 422
    future = copy.deepcopy(request)
    future["commands"][0]["parts"][0]["steps"][1]["evidence"]["depends_on"] = ["point-3"]
    assert client.put(url, json=future).status_code == 422
    missing_resolution = copy.deepcopy(request)
    del missing_resolution["commands"][0]["parts"][0]["steps"][0]["evidence"]["answer_anchor"]
    assert client.put(url, json=missing_resolution).status_code == 422
    assert SolutionEvidenceRepository(bank).latest(1)["evidence_version_id"] == old_version
    unchanged = {"kind": "replace_question_structure", "question_id": "Q1",
        "sync_evidence": {"operation_id": "TEST-unchanged-version", "evidence_version_id": old_version},
        "parts": [{"part_id": part_id, "steps": [explicit_step(row) for row in rows if row["part_id"] == part_id]}
                  for part_id in ("Q1(P1)", "Q1(P2)")]}
    assert client.put(url, json={"revision": original["revision"], "edits": [], "commands": [unchanged]}).status_code == 500
    assert SolutionEvidenceRepository(bank).latest(1)["evidence_version_id"] == old_version
    assert client.get(url).json()["rows"] == original["rows"]

    before = db.sessions.get_grading_session(session_id)
    original_link_write = evidence_save.replace_point_links
    real_write = evidence_save.write_json_atomic
    status_url = url + "?evidence_operation_id=TEST-adjacent-merge"
    absent_url = url + "?evidence_operation_id=TEST-unknown-operation"
    assert client.get(absent_url).json()["evidence_save"] == {"bank_saved": False, "config_saved": False}

    def fail_bank_write(*_args, **_kwargs):
        raise RuntimeError("TEST-bank-write-failed")

    monkeypatch.setattr(evidence_save, "replace_point_links", fail_bank_write)
    assert client.put(url, json=request).status_code == 500
    uncommitted = client.get(status_url).json()["evidence_save"]
    assert not uncommitted["bank_saved"] and not uncommitted["config_saved"]
    assert SolutionEvidenceRepository(bank).latest(1)["evidence_version_id"] == old_version
    assert db.sessions.get_grading_session(session_id)["rubric_path"] == before["rubric_path"]
    monkeypatch.setattr(evidence_save, "replace_point_links", original_link_write)

    def lose_bank_receipt(path, payload):
        if Path(path).name.startswith("evidence-edit-") and payload.get("bank_saved"):
            raise OSError("TEST-bank-committed-before-receipt")
        return real_write(path, payload)

    monkeypatch.setattr(evidence_save, "write_json_atomic", lose_bank_receipt)
    assert client.put(url, json=request).status_code == 500
    interrupted = client.get(status_url).json()
    assert interrupted["revision"] == original["revision"]
    status = interrupted["evidence_save"]
    assert status == {"bank_saved": True, "config_saved": False, "request": request}
    recovered_request = status["request"]

    monkeypatch.setattr(evidence_save, "write_json_atomic", real_write)
    monkeypatch.setattr(evidence_save, "replace_point_links", fail_bank_write)
    failed = client.put(url, json=recovered_request)
    assert failed.status_code == 500
    assert db.sessions.get_grading_session(session_id)["rubric_path"] == before["rubric_path"]
    assert load_snapshot(tmp_path / "uploaded", session_id)["questions"]["Q1"]["source_evidence_version_id"] == old_version
    assert client.get(url).json()["rows"] == original["rows"]
    adopted = SolutionEvidenceRepository(bank).latest(1)
    new_version = adopted["evidence_version_id"]
    assert new_version != old_version and adopted["status"] == "approved"
    bank_after_failure = adopted["evidence"]
    assert history_path.read_bytes() == history_bytes
    with connect(bank) as conn:
        assert dict(conn.execute("SELECT * FROM training_criterion_versions WHERE version_id=?", (old_version,)).fetchone()) == training_before
        assert conn.execute("SELECT approved_version_id FROM training_criterion_heads WHERE question_id=1").fetchone()[0] == new_version

    monkeypatch.setattr(manager.store, "update_session_config_if_idle", original_bind)
    stage_snapshot = evidence_save.stage_snapshot_publication

    def unexpected_snapshot_write(*_args, **_kwargs):
        pytest.fail("already staged snapshot must be reused")

    monkeypatch.setattr(evidence_save, "stage_snapshot_publication", unexpected_snapshot_write)

    def lose_final_receipt(path, payload):
        if Path(path).name.startswith("evidence-edit-") and payload.get("completed"):
            raise OSError("TEST-response-lost-after-binding")
        return real_write(path, payload)

    monkeypatch.setattr(evidence_save, "write_json_atomic", lose_final_receipt)
    lost_response = client.put(url, json=request)
    assert lost_response.status_code == 500
    authoritative = client.get(url).json()
    complete_status = {"bank_saved": True, "config_saved": True, "request": request}
    assert client.get(status_url).json()["evidence_save"] == complete_status
    saved_rows = [row for row in authoritative["rows"] if row["question_id"] == "Q1"]
    assert all(row["evidence"]["operation_id"] == "TEST-adjacent-merge" for row in saved_rows)
    assert [row["step_id"] for row in saved_rows] == ["S12", "S-new", "S3", "S1"]
    assert [row["score"] for row in saved_rows] == [4, 1, 2, 11]
    saved_points = [row["evidence"]["points"][0] for row in saved_rows]
    merged_id, added_id = saved_points[0]["point_id"], saved_points[1]["point_id"]
    assert merged_id not in {"point-1", "point-2"} and added_id != merged_id
    assert saved_points[0]["depends_on"] == []
    assert saved_points[1]["depends_on"] == [merged_id]
    assert saved_points[2]["point_id"] == "point-3" and saved_points[2]["depends_on"] == [merged_id]
    assert saved_points[1]["links"] == []
    assert saved_rows[0]["required_elements"] == ["TEST-teacher-merged-observable"]
    assert saved_rows[0]["deduction_rules"] == []
    assert saved_rows[2]["required_elements"] == ["TEST-condition-a", "TEST-condition-b"]
    assert saved_rows[2]["deduction_rules"] == ["TEST-explicit-rule"]
    assert saved_rows[0]["equivalent_rules"] == ["TEST-teacher-equivalent"]
    current_links = load_point_links(bank, [new_version], None)[new_version]
    assert current_links[merged_id][0].weight == 0.7
    assert added_id not in current_links
    assert SolutionEvidenceRepository(bank).latest(1)["evidence"] == bank_after_failure
    monkeypatch.setattr(evidence_save, "write_json_atomic", real_write)
    recovered = client.put(url, json=request)
    assert recovered.status_code == 200, recovered.json()
    assert recovered.json()["revision"] == authoritative["revision"]
    assert client.put(url, json=request).json()["revision"] == authoritative["revision"]
    reused = copy.deepcopy(request)
    reused["commands"][0]["parts"][0]["steps"][0]["core_goal"] = "TEST-other-content"
    assert client.put(url, json=reused).status_code == 422
    monkeypatch.setattr(evidence_save, "stage_snapshot_publication", stage_snapshot)
    assert history_path.read_bytes() == history_bytes
    score_only = client.put(url, json={"revision": authoritative["revision"], "edits": [
        {"row_id": saved_rows[0]["row_id"], "score": 5}], "commands": []})
    assert score_only.status_code == 200, score_only.json()
    assert score_only.json()["rows"][0]["evidence"]["version_id"] == new_version
    replay = client.put(url, json=request)
    assert replay.json()["revision"] == score_only.json()["revision"]
    assert client.get(status_url).json()["evidence_save"] == complete_status
    with monkeypatch.context() as mapping_read:
        def unavailable_template(*_args, **_kwargs):
            raise OSError("TEST-template-read-unavailable")

        mapping_read.setattr(db.templates, "is_template_ready", unavailable_template)
        replay = client.put(url, json=request)
        assert replay.status_code == 200, replay.text
        assert replay.json()["save_result"]["config_saved"] is True
        assert replay.json()["save_result"]["mapping_status"] == "reconfirm_required"
    assert SolutionEvidenceRepository(bank).latest(1)["evidence"] == bank_after_failure
    assert db.sessions.get_grading_session(session_id)["question_bank_sync_state"] == "ready"
    from question_bank.services.repair_preview import repair_preview
    from question_bank.services.question_read_service import QuestionBankReadService
    pending = repair_preview(QuestionBankReadService(bank, data_root=tmp_path), "all")
    assert not any(item["id"] == 1 for item in pending["items"])
    assert pending["completion_summary"]["classification_pending_count"] == 0
    assert added_id in {point["evidence_point_id"] for part in bank_after_failure["parts"]
                        for point in part["evidence_points"]}
    assert not any("score" in key for part in bank_after_failure["parts"] for point in part["evidence_points"] for key in point)
    snapshot_name = f"evidence_snapshot-{session_id}.json"
    envelope = json.loads((tmp_path / "uploaded" / snapshot_name).read_text(encoding="utf-8"))
    assert len(envelope["editor_publications"]) == 1
    assert not Path(envelope["editor_grading_db_path"]).is_absolute()
    before_move = client.get(url)
    assert before_move.status_code == 200
    # An older snapshot stores the original installation's full database path.
    envelope["editor_grading_db_path"] = str(tmp_path / "TEST-old" / "user_data" / "databases" / db.db_path.name)
    moved_upload = tmp_path / "config" / "uploaded"
    moved_upload.mkdir(parents=True)
    (moved_upload / snapshot_name).write_text(json.dumps(envelope), encoding="utf-8")
    with monkeypatch.context() as moved:
        moved.setitem(client.app.dependency_overrides, get_upload_config_dir, lambda: moved_upload)
        reopened = client.get(url)
    assert reopened.status_code == 200
    assert reopened.json() == before_move.json()

    monkeypatch.setattr(evidence_save, "replace_point_links", original_link_write)
    canonical = r"$\begin{cases} x=1 \\ y=2 \end{cases}$"
    alternative = r"$\begin{cases} y=2 \\ x=1 \end{cases}$"
    full_answer = f"TEST 先消元，再写出解 {canonical}"
    policy = ["TEST 只漏大括号时按表达不规范扣 1 分"]
    atomic_command = {
        "kind": "replace_question_structure", "question_id": "Q1",
        "sync_evidence": {"operation_id": "TEST-atomic-answers", "evidence_version_id": new_version},
        "parts": [{"part_id": part_id, "steps": [explicit_step(row) for row in score_only.json()["rows"]
                    if row["question_id"] == "Q1" and row["part_id"] == part_id]}
                  for part_id in ("Q1(P1)", "Q1(P2)")],
    }
    atomic_command["parts"][0]["answer_update"] = {
        "canonical_answer": canonical, "accepted_forms": ["(1,2)", "x=1,y=2", "{y=2,x=1}"],
        "full_answer": full_answer, "deduction_policy": policy,
    }
    atomic_request = {"revision": score_only.json()["revision"], "edits": [], "commands": [atomic_command]}
    uploaded = tmp_path / "uploaded"
    old_files = {path.name for path in uploaded.iterdir()}
    old_snapshot_bytes = (uploaded / snapshot_name).read_bytes()
    old_bank = SolutionEvidenceRepository(bank).latest(1)
    old_session = db.sessions.get_grading_session(session_id)
    atomic_status = url + "?evidence_operation_id=TEST-atomic-answers"
    # A grading note changes the stored point ID but not the operation being classified.
    from question_bank.services.intake_classification import save_marker, markers, scope_proof, complete_candidates
    from question_bank.taxonomy.governance import governance_for_database
    from question_bank.solution_evidence.knowledge_links import review_skill_requirement, reviewed_skill_points
    atomic_command["parts"][0]["steps"][1]["evidence"]["counterexamples"] = ["TEST-修订扣分说明"]
    prior_point = added_id
    prior_version = new_version
    scope = scope_proof("skills", complete_candidates(governance_for_database(bank))["skills"],
                        release_id=adopted["graph_release_id"], taxonomy_revision=None)
    conclusion = {"field": "skills", "point_id": prior_point, "evidence_version_id": prior_version,
                  "source_hash": old_bank["evidence"]["source_content_hash"], "scope": scope,
                  "state": "no_match", "full_scope": True, "reason": "TEST-六册词表未覆盖此操作"}
    with connect(bank) as conn:
        save_marker(conn, 1, conclusion)
        review_skill_requirement(conn, question_id=1, evidence_version_id=prior_version,
                                 point_reasons={prior_point: "TEST-无需独立技能"}, source_reference="TEST-skip")
    reached_snapshot = False
    with monkeypatch.context() as rollback:
        def fail_after_snapshot(*args, **kwargs):
            nonlocal reached_snapshot
            stage_snapshot(*args, **kwargs)
            reached_snapshot = True
            raise OSError("TEST-failure-after-both-writes")

        rollback.setattr(evidence_save, "stage_snapshot_publication", fail_after_snapshot)
        assert client.put(url, json=atomic_request).status_code == 500
    assert reached_snapshot
    assert db.sessions.get_grading_session(session_id) == old_session
    assert SolutionEvidenceRepository(bank).latest(1) == old_bank
    assert (uploaded / snapshot_name).read_bytes() == old_snapshot_bytes
    assert {path.name for path in uploaded.iterdir()} == old_files
    assert client.get(atomic_status).json()["evidence_save"] == {"bank_saved": False, "config_saved": False}

    score_only = client.put(url, json=atomic_request)
    assert score_only.status_code == 200, score_only.json()
    bank_after_save = SolutionEvidenceRepository(bank).latest(1)
    bank_after_failure = bank_after_save["evidence"]
    new_version = bank_after_save["evidence_version_id"]
    assert new_version != old_bank["evidence_version_id"]
    bank_part = bank_after_failure["parts"][0]
    assert (bank_part["canonical_answer"], bank_part["accepted_forms"]) == (canonical, [alternative])
    assert bank_part["full_answer"] == full_answer and bank_part["deduction_policy"] == policy
    saved_session = db.sessions.get_grading_session(session_id)
    answer_file = Path(saved_session["answer_key_path"])
    answer = json.loads(answer_file.read_text(encoding="utf-8"))["questions"][0]
    assert (answer["parts"][0]["canonical_answer"], answer["parts"][0]["accepted_forms"]) == (canonical, [alternative])
    saved_snapshot = load_snapshot(uploaded, session_id)
    assert saved_snapshot["questions"]["Q1"]["evidence"] == bank_after_failure
    first_part = next(row for row in score_only.json()["rows"] if row["part_id"] == "Q1(P1)")
    assert first_part["standard_answer"] == full_answer and first_part["accepted_answers"] == [alternative]
    assert first_part["part_deduction_rules"] == policy
    assert client.get(atomic_status).json()["evidence_save"]["config_saved"] is True
    assert client.put(url, json=atomic_request).json()["revision"] == score_only.json()["revision"]

    added_id = bank_part["evidence_points"][1]["evidence_point_id"]
    assert added_id != prior_point
    with connect(bank) as conn:
        assert added_id in reviewed_skill_points(conn, [1])[new_version]
        review_skill_requirement(conn, question_id=1, evidence_version_id=new_version,
                                 point_reasons={added_id: "TEST-撤回"}, required=True, source_reference="TEST-revoke")
        assert not reviewed_skill_points(conn, [1]).get(new_version)
    reader = QuestionBankReadService(bank, data_root=tmp_path)
    assert not any(row['id'] == 1 for row in repair_preview(reader, "all")["items"])
    reopened = repair_preview(reader, "all", [1], response_mode="reserve")["items"][0]
    assert reopened["skill_point_reasons"] == {added_id: conclusion["reason"]}
    assert "skills" in reopened["no_match"]
    with connect(bank) as conn:
        # Keep the original receipt. A changed catalog must still invalidate its conclusion.
        assert markers(conn, [1])[1]["skills", prior_point]["evidence_version_id"] == prior_version
        save_marker(conn, 1, {**conclusion, "scope": {**scope, "candidate_fingerprint": "changed"}})

    # 补关联只写入尚缺的那一个判定点，不改本场冻结依据或教师保留的其他关联。
    from backend.api.dependencies import get_question_bank_read_service, get_question_bank_write_service
    from question_bank.services.question_write_service import QuestionBankWriteService
    writer = QuestionBankWriteService(bank, data_root=tmp_path)
    client.app.dependency_overrides[get_question_bank_read_service] = lambda: QuestionBankReadService(bank, data_root=tmp_path)
    client.app.dependency_overrides[get_question_bank_write_service] = lambda: writer
    manual_url = "/api/question-bank/repair-preview?response_mode=page&lane=manual"
    manual = client.get(manual_url).json()
    assert not any(row["id"] == 1 for row in manual["items"])
    assert not manual.get("skill_catalog")
    assert manual["model_calls"] == 0
    link_url = "/api/question-bank/questions/1/skill-link"
    link = {"expected_revision": writer.get_revision(1), "evidence_version_id": new_version,
            "graph_release_id": adopted["graph_release_id"], "part_id": "part-1",
            "point_id": added_id, "skill_key": skills[1]}
    previous_links = load_point_links(bank, [new_version], None)[new_version]
    assert client.put(link_url, json={**link, "point_id": merged_id}).status_code == 409
    assert client.put(link_url, json={**link, "graph_release_id": "TEST-old"}).status_code == 409
    assert client.put(link_url, json={**link, "skill_key": "sk_missing"}).status_code == 422
    saved_link = client.put(link_url, json=link)
    assert saved_link.status_code == 200, saved_link.text
    assert saved_link.json()["revision"] != link["expected_revision"]
    assert client.put(link_url, json={**link, "skill_key": skills[0]}).status_code == 409
    reopened_links = load_point_links(bank, [new_version], None)[new_version]
    assert [(row.stable_key, row.role, row.source_kind) for row in reopened_links.pop(added_id)] == [
        (skills[1], "direct", "teacher")]
    assert reopened_links == previous_links
    assert not any(row.get("manual_skill_gaps") for row in client.get(manual_url).json()["items"])
    assert SolutionEvidenceRepository(bank).latest(1)["evidence"] == bank_after_failure
    assert load_snapshot(uploaded, session_id) == saved_snapshot
    assert history_path.read_bytes() == history_bytes

    from backend.domain_models import GradingResult, QuestionGradingDetail
    from backend.repositories.students import StudentRecord
    db.students.upsert_students([StudentRecord("TEST-evidence-student", "TEST-student")])
    student_id = db.students.list_students()[0]["id"]
    paper_id = db.papers.create_exam_paper(session_id, "TEST-front.png", "TEST-back.png",
        "TEST-student", student_id, "matched", "graded")
    graded_command = {"kind": "replace_question_structure", "question_id": "Q1",
        "sync_evidence": {"operation_id": "TEST-graded-rejected", "evidence_version_id": new_version},
        "parts": [{"part_id": part_id, "steps": [explicit_step(row) for row in score_only.json()["rows"]
            if row["question_id"] == "Q1" and row["part_id"] == part_id]} for part_id in ("Q1(P1)", "Q1(P2)")]}
    newer = replace(evidence_save.decode_evidence(bank_after_failure), rationale="TEST-newer-bank-revision")
    with connect(bank) as conn:
        SolutionEvidenceRepository(bank).adopt_editor_revision(newer, source_reference="TEST-newer-bank-edit",
            graph_release_id=adopted["graph_release_id"], connection=conn)
    newer_bank = SolutionEvidenceRepository(bank).latest(1)
    assert newer_bank["evidence_version_id"] != new_version
    stale = client.put(url, json={"revision": score_only.json()["revision"], "edits": [], "commands": [graded_command]})
    assert stale.status_code == 409
    assert SolutionEvidenceRepository(bank).latest(1) == newer_bank
    db.reviews.confirm_teacher_score_lock(session_id=session_id, scan_batch_id="TEST-evidence-batch",
        student_id=student_id, question_id="Q1", score_awarded=18, max_score=19, deduction_reason="TEST-final-score",
        source_target_type="exam_paper", source_target_id=paper_id, expected_revision=0, sync_existing_detail=False)
    locks_before = db.reviews.list_teacher_score_locks(session_id)
    assert client.put(url, json={"revision": score_only.json()["revision"], "edits": [], "commands": [graded_command]}).status_code == 422
    assert db.reviews.list_teacher_score_locks(session_id) == locks_before
    result_id = db.results.save_session_result(session_id, student_id, paper_id, GradingResult(
        "TEST-student", 102, 18, False, [QuestionGradingDetail("Q1", 18, None)], {}))
    results_before = db.results.get_result_details(result_id)
    blocked = client.put(url, json={"revision": score_only.json()["revision"], "edits": [], "commands": [graded_command]})
    assert blocked.status_code == 422
    assert db.results.get_result_details(result_id) == results_before
    assert SolutionEvidenceRepository(bank).latest(1) == newer_bank

    from question_bank.services.question_write_service import QuestionBankWriteService
    from question_bank.solution_evidence.part_assessments import load_profiles

    exam_snapshot = load_snapshot(tmp_path / "uploaded", session_id)
    _check_regrouped_decisions(bank, conclusion)
    writer = QuestionBankWriteService(bank, data_root=tmp_path)
    writer.replace_reference_answers({1: "TEST-修订参考答案"}, expected_revisions={1: writer.get_revision(1)})
    assert not load_profiles(bank, [1])
    assert load_snapshot(tmp_path / "uploaded", session_id) == exam_snapshot
    assert history_path.read_bytes() == history_bytes
    assert db.reviews.list_teacher_score_locks(session_id) == locks_before
    assert db.results.get_result_details(result_id) == results_before


def _check_regrouped_decisions(bank, conclusion):
    from question_bank.database.schema import connect
    from question_bank.services.intake_classification import current_markers, save_marker

    # Model the persisted source mapping of a regrouped exam. Only the second
    # part came from the original, even though the first one has the same goal.
    original = {"part_id": "p", "response_mode": "process_required", "evidence_points": [
        {"evidence_point_id": "a", "target": "TEST-移项", "observable_evidence": "TEST-等式"},
        {"evidence_point_id": "b", "target": "TEST-求解", "depends_on": ["a"]}]}
    regrouped = {**original, "part_id": "p2", "evidence_points": [
        {**original["evidence_points"][0], "evidence_point_id": "c", "counterexamples": ["TEST-扣分"]},
        {**original["evidence_points"][1], "evidence_point_id": "d", "depends_on": ["c"]}]}
    with connect(bank, update_read_models=False) as conn:
        conn.execute("BEGIN")
        conn.executemany("INSERT INTO questions(id,paper_id,question_number,question_type,source_file,question_text) "
                         "VALUES(?,?,?,'解答题','TEST-file',?)",
                         [(101, None, "2", "TEST-B"), (102, 1, "10", "TEST-A TEST-B")])
        conn.execute("INSERT INTO grading_question_links(grading_session_id,source_question_id,bank_question_id,"
                     "link_method,status,evidence_json) VALUES('TEST-merge','Q10',102,'teacher_manual','confirmed',?)",
                     (json.dumps({"original_source_question_ids": ["Q1", "Q2"]}),))
        conn.executemany("INSERT INTO question_solution_evidence_versions(evidence_version_id,question_id,"
                         "source_content_hash,schema_version,content_hash,evidence_json,status,source_kind,"
                         "source_reference,created_by) VALUES(?,?,?,'question-solution-evidence-v2',?,?,"
                         "'approved','teacher_manual',?,'teacher')", [
            ("a"*64, 101, "b"*64, "c"*64, json.dumps({"parts": [original]}), "exam-editor:TEST-merge:1"),
            ("d"*64, 102, "e"*64, "f"*64, json.dumps({"parts": [original, regrouped]}), "local-regroup:TEST")])
        for pid, field in (("a", "knowledge"), ("b", "skills")):
            save_marker(conn, 101, {**conclusion, "point_id": pid, "field": field,
                                    "source_hash": "b"*64, "evidence_version_id": "a"*64})
        mapped = current_markers(conn, [102])[102]
        assert set(mapped) == {("knowledge", "c"), ("skills", "d")}
        assert mapped["skills", "d"]["source_hash"] == "e"*64
        assert mapped["skills", "d"]["evidence_version_id"] == "d"*64
        # A changed goal invalidates dependent work. Ambiguous matches and
        # an unconfirmed regroup must not import a decision from another question.
        for points in ([{**regrouped["evidence_points"][0], "target": "TEST-不同目标"},
                        regrouped["evidence_points"][1]],
                       [regrouped["evidence_points"][0], {**regrouped["evidence_points"][0], "evidence_point_id": "x"}]):
            conn.execute("UPDATE question_solution_evidence_versions SET evidence_json=? WHERE question_id=102",
                         (json.dumps({"parts": [original, {**regrouped, "evidence_points": points}]}),))
            assert not current_markers(conn, [102])
        conn.execute("UPDATE question_solution_evidence_versions SET evidence_json=? WHERE question_id=102",
                     (json.dumps({"parts": [original, regrouped]}),))
        conn.execute("UPDATE grading_question_links SET status='rejected' WHERE bank_question_id=102")
        assert not current_markers(conn, [102])
        conn.execute("UPDATE grading_question_links SET status='confirmed' WHERE bank_question_id=102")
        conn.execute("INSERT INTO question_solution_evidence_versions(evidence_version_id,question_id,"
                     "source_content_hash,schema_version,content_hash,evidence_json,status,source_kind,"
                     "source_reference,created_by) SELECT ?,question_id,?,schema_version,?,evidence_json,"
                     "status,source_kind,'exam-editor:TEST-merge:2',created_by "
                     "FROM question_solution_evidence_versions WHERE question_id=102", ("1"*64, "2"*64, "3"*64))
        assert not current_markers(conn, [102])
        conn.rollback()


def test_open_answer_round_trip_through_config_editor_api_keeps_conditions(editor_env) -> None:
    from types import SimpleNamespace
    from backend.equation_policy import configure_equation_parts
    from tests.test_api_config_editor import config_generation_contract__open_generated_config as _open_generated_config
    from backend.config_generation.normalization import normalize_new_generated_config_payload

    client, db, _manager, tmp_path = editor_env
    payload = _open_generated_config()
    payload["rubric"]["reference_process_notes"] = {"Q5": [{
        "part_id": "part-1", "evidence_point_id": "part-1-step-1", "message": "旧版提醒", "reviewed": True,
    }]}
    reference = "解：消去 y 得 2x=1。\n代入得 x=0.5, y=2。"
    system_answer = r"$\begin{cases} x=0.5 \\ y=2 \end{cases}$"
    swapped = r"$\begin{cases} y=2 \\ x=0.5 \end{cases}$"
    fraction = r"$\begin{cases} x=\frac{1}{2} \\ y=2 \end{cases}$"
    swapped_fraction = r"$\begin{cases} y=2 \\ x=\frac{1}{2} \end{cases}$"
    payload["rubric"]["questions"].append({
        "question_id": "Q6", "question_type": "calculation", "question_type_confirmed": True,
        "stem_summary": "解方程组", "max_score": 5,
        "parts": [{"part_id": "Q6", "evidence_part_id": "part-1", "part_score": 5, "steps": [
            {"step_id": "S1", "core_goal": "消去 y", "required_elements": ["2x=1"], "step_score": 2},
            {"step_id": "S2", "core_goal": "写出方程组的解",
             "required_elements": ["各变量和值正确"], "step_score": 3,
             "equivalent_rules": ["(x,y)=(0.5,2)", "x=0.5, y=2", swapped],
             "deduction_rules": ["用有序数对表示方程组的解"]},
        ]}],
    })
    payload["answer_key"]["questions"].append({
        "question_id": "Q6", "canonical_answer": "x=0.5, y=2",
        "parts": [{"part_id": "Q6", "answer": reference, "canonical_answer": "x=0.5, y=2",
                   "accepted_forms": [reference, "(0.5,2)", "x＝0.5，y＝2", "{y=2,x=0.5}", "{x=5,y=2}"],
                   "step_milestones": [{"step_id": "S2", "answer_anchor": "x=0.5, y=2",
                                        "equivalent_rules": ["(0.5,2)", swapped]}]}],
    })
    normalize_new_generated_config_payload(payload)
    answer = payload["answer_key"]["questions"][1]
    assert answer["canonical_answer"] == system_answer
    assert answer["parts"][0]["answer"] == reference
    assert answer["parts"][0]["accepted_forms"] == [swapped, fraction, swapped_fraction]
    assert answer["parts"][0]["step_milestones"][0]["equivalent_rules"] == [swapped]
    steps = payload["rubric"]["questions"][1]["parts"][0]["steps"]
    assert steps[0]["deduction_rules"] == []
    assert steps[1]["deduction_rules"] == ["用有序数对表示方程组的解"]
    assert steps[1]["equivalent_rules"] == [swapped]
    source = dict(question_id="Q6", question_text="解方程组。")
    generated = SimpleNamespace(source_question_ref="Q6", reused_from_question_id=None,
        solution_evidence=SimpleNamespace(parts=[SimpleNamespace(
            part_id="part-1", label="", full_answer=reference, evidence_points=[])]),
        essay_tasks=[], tag_analysis={})
    configure_equation_parts(payload, [generated], [dict(source, answer_text=reference)], {})
    system_part = payload["rubric"]["questions"][1]["parts"][0]
    assert system_part.pop("equation_policy")["require_calculation"]
    generated.reused_from_question_id = 91
    from backend.jobs.config_generation import _exam_scoring_items
    from question_bank.essay_tasks import packed
    from dataclasses import dataclass
    import sqlite3

    bank_path = tmp_path / "TEST-old-tasks.db"
    record = [dict(part_id="part-1", label="整题", tasks=[dict(
        kind="解方程组", application=False, grid=False, basis="解方程组")])]
    with sqlite3.connect(bank_path) as conn:
        conn.execute("CREATE TABLE essay_task_records(question_id,layout,parts,active)")
        conn.execute("INSERT INTO essay_task_records VALUES (91,?,?,1)",
                     (packed([("part-1", "整题")]), packed(record)))
    conn.close()
    @dataclass(frozen=True)
    class SavedItem:
        reused_from_question_id: int
        essay_tasks: tuple
        solution_evidence_payload: dict

    frozen = SavedItem(91, (), {"parts": [{"part_id": "part-1"}]})
    restored, = _exam_scoring_items((frozen,), bank_path)
    assert restored.essay_tasks == tuple(record) and not frozen.essay_tasks
    generated.essay_tasks = restored.essay_tasks
    configure_equation_parts(payload, [generated], [dict(source, answer_semantic_source="images")],
                             {"Q6": {"answer": ["TEST"]}})
    assert system_part.pop("equation_policy")["kind"] == "system"
    configure_equation_parts(payload, [generated], [source], {}, import_mode=True)
    assert "equation_policy" not in system_part
    printed = dict(source, answer_text="（5分）消元……3分\n回代……5分")
    configure_equation_parts(payload, [generated], [printed], {})
    assert "equation_policy" not in system_part
    assert generated.solution_evidence.parts[0].full_answer == reference
    configure_equation_parts(payload, [generated], [source], {})
    session_id = _write_config(tmp_path, db, payload)
    first = client.get(f"/api/sessions/{session_id}/config/editor").json()
    assert first["rows"][0]["answer_kind"] == "conditions"
    assert first["rows"][0]["required_elements"] == ["答案是整数且大于 2"]
    first_system = next(row for row in first["rows"] if row["question_id"] == "Q6")
    assert first_system["equation_policy"] == dict(kind="system", require_calculation=True, require_verification=False,
        require_conclusion=False, require_setup=False, require_selection=False)
    override = dict(first_system["equation_policy"], require_calculation=False)
    response = client.put(f"/api/sessions/{session_id}/config/editor", json={
        "revision": first["revision"], "edits": [
            {"row_id": first["rows"][0]["row_id"], "standard_answer": "100"},
            {"row_id": first_system["row_id"], "equation_policy": override}], "commands": [],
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
    reopened = client.get(f"/api/sessions/{session_id}/config/editor").json()["rows"]
    assert reopened[0]["standard_answer"] == "100"
    assert reopened[0]["required_elements"] == ["答案是整数且大于 2"]
    assert "reference_notes" not in reopened[0] and "reviewed_reference_notes" not in reopened[0]
    system_rows = [row for row in reopened if row["question_id"] == "Q6"]
    assert system_rows[0]["standard_answer"] == reference
    assert system_rows[0]["equation_policy"] == override
    assert system_rows[1]["equation_policy"] is None
    assert system_rows[0]["accepted_answers"] == [swapped, fraction, swapped_fraction]
    assert any("表达不规范单扣1分" in rule for rule in system_rows[0]["part_deduction_rules"])

    from backend.config_workspace.editor import ConfigEditorEdit, apply_config_editor_changes, project_config_editor

    system_part.pop("equation_policy")
    payload["rubric"]["questions"][1]["question_type"] = "proof"
    for enabled in (True, False):
        row = next(r for r in project_config_editor(payload) if r.question_id == "Q6")
        manual = dict(override, kind="general", require_setup=enabled, require_verification=enabled)
        payload = apply_config_editor_changes(payload, edits=(ConfigEditorEdit(row.row_id, equation_policy=manual),), commands=())
        assert payload["rubric"]["questions"][1]["parts"][0]["equation_policy"] == manual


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
    from question_bank.services.repair_preview import intake_link_plan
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
        "session_id": session_id, "outcome": "failed", "exam_intake_retryable": True, "failed_batches": [],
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
        "intake_uncertain_link_question_ids": [3, 4],
        "intake_uncertain_link_plan": intake_link_plan(2),
    })
    assert client.post(f"/api/sessions/{session_id}/config/generate/retry",
        json={"source_job_id": gapped.id, "local_only": True,
              "link_authorization": {**intake_link_plan(1), "confirmed": True}}).status_code == 409
    assert client.post(f"/api/sessions/{session_id}/config/generate/retry",
        json={"source_job_id": gapped.id, "local_only": True, "link_authorization": {
            **confirmed_plan, "uncertain_question_ids": [1, 4]}}).status_code == 409
    paid = client.post(f"/api/sessions/{session_id}/config/generate/retry",
        json={"source_job_id": gapped.id, "local_only": True,
              "link_authorization": dict(confirmed_plan),
              "client_request_token": "d" * 32})
    assert paid.status_code == 202
    paid_job = manager.get(paid.json()["id"])
    assert paid_job.payload["link_authorization"] == confirmed_plan
    # A second old task can resume both groups together. A source task accepts one continuation.
    previous = manager.get(gapped.id)
    gapped = manager.store.create_job("config_generation", dict(source.payload))
    manager.store.finish(gapped.id, "succeeded", result=previous.result)
    combined = {**intake_link_plan(2, pending_count=2), "confirmed": True,
                "include_pending_links": True, "uncertain_question_ids": [3, 4]}
    for budget in [confirmed_plan["request_limit"], combined["request_limit"] + 1]:
        stale = client.post(f"/api/sessions/{session_id}/config/generate/retry",
            json={"source_job_id": gapped.id, "local_only": True,
                  "link_authorization": {**combined, "request_limit": budget}})
        assert stale.status_code == 409
    resumed = client.post(f"/api/sessions/{session_id}/config/generate/retry",
        json={"source_job_id": gapped.id, "local_only": True, "link_authorization": combined})
    assert resumed.status_code == 202, resumed.text
    assert manager.get(resumed.json()["id"]).payload["link_authorization"] == combined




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


def _exam_intake_flow__env(tmp_path: Path, *, a_reply):
    """Real API + real job chain; only the model seam is faked."""
    import asyncio
    from io import BytesIO
    from types import SimpleNamespace
    from docx import Document
    from backend.api.dependencies import (
        get_config_mapping_output_dir, get_data_root, get_question_bank_db_path)
    from backend.jobs.config_generation import run_config_generation_job
    from backend.jobs.default_handlers import _build_config_generation_handler
    from backend.jobs.knowledge_link_job import (
        build_knowledge_link_gateway, run_knowledge_link_job)
    from question_bank.database.schema import initialize_database
    from question_bank.services.ai_tagging_service import AITaggingService
    from question_bank.taxonomy.governance import TaxonomyGovernance
    from tests.current_knowledge_support import install_current_knowledge

    data_root = tmp_path / "data"
    qb_db = data_root / "databases" / "question_bank.db"
    initialize_database(qb_db)
    install_current_knowledge(qb_db, taxonomy_revision=12)
    uploaded = tmp_path / "uploaded"
    db = open_grading_repositories(tmp_path / "databases" / "grading.db")
    db.initialize()
    # The bind step queries grading_sessions through the store's own
    # connection, so the store must sit on the grading DB, not a jobs.db.
    manager = JobManager(JobStore(db.db_path), max_workers=1)

    calls = []

    def responses(**kwargs):
        payload = kwargs.get('kwargs') or kwargs
        source = payload.get('input')
        fmt = (payload.get('text') or {}).get('format') or {}
        fmt_name = str(fmt.get('name') or '')
        if fmt_name == 'exam_example_review':
            kind = '范例'
            prompt = json.loads(source[-1]['content'][0]['text'])
        elif 'combined_analysis' in fmt_name or 'combined' in fmt_name:
            kind = 'A'
            text = source if isinstance(source, str) else source[-1]['content'][0]['text']
            prompt = json.loads(text if text.lstrip().startswith('{') else text[text.index('{'):])
        else:
            text = str(source or '')
            kind = ('六册'
                    if 'intake_completion' in text or 'intake-completion' in text
                    else 'B' if 'knowledge_links' in fmt_name else '六册')
            prompt = text
        calls.append({'kind': kind, 'format': fmt_name, 'prompt': prompt})
        return SimpleNamespace(output_text=a_reply(kind, kwargs, prompt))

    governance = TaxonomyGovernance(knowledge_graph_db_path=qb_db)
    service = AITaggingService(
        env={'QUESTION_BANK_TAGGING_API_KEY': 'TEST-key',
             'QUESTION_BANK_TAGGING_MODEL': 'TEST-model'},
        protocol_adapter=SimpleNamespace(responses=responses),
        taxonomy_governance=governance)
    handler = _build_config_generation_handler(
        db_path=db.db_path, question_bank_db_path=qb_db, data_root=data_root,
        mapping_output_dir=data_root / "templates", upload_config_dir=uploaded,
        config_generation_runner=run_config_generation_job,
        tagging_ai_service_factory=lambda: service,
        taxonomy_governance=governance,
        link_runner=run_knowledge_link_job,
        link_gateway_factory=lambda: build_knowledge_link_gateway(
            service, data_root=data_root))
    manager.register("config_generation", handler)
    app = create_app()
    app.dependency_overrides[get_grading_db] = lambda: db
    app.dependency_overrides[get_job_manager] = lambda: manager
    app.dependency_overrides[get_upload_config_dir] = lambda: uploaded
    app.dependency_overrides[get_config_source_service] = (
        lambda: ConfigSourceService(uploaded))
    app.dependency_overrides[get_question_bank_db_path] = lambda: qb_db
    app.dependency_overrides[get_data_root] = lambda: data_root
    app.dependency_overrides[get_config_mapping_output_dir] = (
        lambda: data_root / "templates")
    return TestClient(app), db, manager, calls


_EXAM_FLOW__TEXTS = (
    '下列各数中是无理数的是 A.0.25 B.√13 C.1/2 D.-6',
    '规定一种运算 a★b=a+b+1，则 2★3 的值是（ ） A.5 B.6 C.7 D.8',
    '下列各数中是无理数的是 A.0.5 B.√2 C.1/3 D.9',
    '16的算术平方根是（ ） A.2 B.4 C.8 D.16',
    '点P(3,-2)在平面直角坐标系的第几象限？ A.一 B.二 C.三 D.四',
    '化简√8的结果是（ ） A.2√2 B.4 C.√4 D.8',
    '下列实数中是无理数的是 A.√4 B.√3 C.0.25 D.-5',
    '一个直角三角形斜边为10，一直角边为6，另一直角边为（ ） A.4 B.6 C.8 D.9',
    '9的平方根是（ ） A.3 B.±3 C.√3 D.81',
    '点A(-1,5)关于x轴对称的点的坐标是（ ） A.(1,5) B.(-1,-5) C.(1,-5) D.(-1,5)',
)


def _exam_intake_flow__source(tmp_path: Path, session_id: int, *, questions: int = 6):
    """Stage a real DOCX paper + answer through ConfigSourceService."""
    import asyncio
    from io import BytesIO
    from docx import Document
    paper = Document()
    answer = Document()
    paper.add_paragraph(f'八年级数学上学期试卷（全卷共{questions}题）')
    paper.add_paragraph('一、选择题')
    answer.add_paragraph('参考答案')
    for index, text in enumerate(_EXAM_FLOW__TEXTS[:questions], start=1):
        paper.add_paragraph(f'{index}. {text}')
        answer.add_paragraph(f'{index}. 【答案】B')
        answer.add_paragraph(f'【解析】TEST reasoning {index}.')
    pbuf, abuf = BytesIO(), BytesIO()
    paper.save(pbuf)
    answer.save(abuf)
    async def chunks():
        yield pbuf.getvalue() + abuf.getvalue()
    service = ConfigSourceService(tmp_path / "uploaded")
    return asyncio.run(service.stage_and_parse(
        session_id=session_id, filename='paper.docx', chunks=chunks(),
        answer_filename='answer.docx', answer_size=len(abuf.getvalue())))


def _exam_flow__a_item(qid):
    return {
        "question_id": qid,
        "question_type_suggestion": {"question_type": "选择题", "reason": "", "essay_subtype": None},
        "reference_assessment": "consistent",
        "reference_assessment_reason": "与参考答案一致",
        "tag_analysis": {
            "method_tags": [], "thought_tags": [],
            "ability_tags": ["ability-551aabf0e3d591c7"], "math_model_tags": [],
            "special_type_tags": [],
            "predicted_error_patterns": [],
            "confidence": 0.95,
        },
        "solution_evidence": {
            "parts": [{
                "label": "第1题",
                "tasks": [], "pending_reason": "",
                "features": {
                    "solo": 1, "reasoning": 0, "computation": 1, "context": 0, "hidden": 0,
                    "cases": 0, "param_dynamic": 0, "trap": 0, "knowledge": 0,
                    "context_kind": "无情境", "evidence": "TEST",
                },
                "response_mode": "exact_objective", "canonical_answer": "B",
                "accepted_forms": [], "full_answer": "B",
                "proof_obligations": [], "visual_requirements": [],
                "deduction_policy": ["答案不等价则未达成"],
                "allow_alternative_methods": False,
                "evidence_points": [{
                    "target": "选出正确答案", "answer_kind": "fixed",
                    "justification": "与参考答案一致", "answer_anchor": "B",
                    "observable_evidence": "作答为 B", "depends_on": [],
                    "equivalent_rules": [], "counterexamples": ["作答为 A"],
                }],
            }],
            "auxiliary_rules": [], "confidence": 0.95,
        },
    }


def _exam_flow__terms(doc, prefix, *, level3=False):
    """Collect candidate ids from the request's own candidate catalogs."""
    found = []
    def walk(value):
        if isinstance(value, dict):
            cid = value.get('id')
            if isinstance(cid, str) and cid.startswith(prefix):
                found.append(cid)
            for item in value.values():
                walk(item)
        elif isinstance(value, list):
            if value and isinstance(value[0], str) and value[0].startswith(prefix):
                found.append(value[0])
            for item in value:
                walk(item)
    walk(doc.get('candidate_catalogs') or {})
    if not level3:
        return sorted(set(found))
    def depth(cid):
        return len([part for part in cid.split('_')
                    if part.isdigit()])
    level3_ids = [cid for cid in set(found) if depth(cid) >= 3]
    return sorted(level3_ids)


def _exam_flow__b_reply(kind, kwargs, prompt):
    """B/六册 fake answering from the real request payload."""
    text = str(prompt)
    doc = json.loads(text[text.index('{'):])
    mode = doc.get('mode')
    if mode == 'intake_completion':
        catalogs = doc.get('candidate_catalogs') or {}
        questions = []
        for q in doc.get('questions') or []:
            units = []
            for unit in q.get('units') or []:
                field = str(unit.get('field') or '')
                if field == 'knowledge':
                    terms = _exam_flow__terms(
                        {'candidate_catalogs': {field: catalogs.get(field)}},
                        'kp_', level3=True)
                elif field == 'types':
                    terms = _exam_flow__terms(
                        {'candidate_catalogs': {field: catalogs.get(field)}},
                        'kp_')
                    terms = [t for t in terms
                             if t.rsplit('_t', 1)[-1].isdigit()]
                elif field == 'ability':
                    raise AssertionError('能力分类不得进入六册付费请求')
                else:
                    terms = _exam_flow__terms(
                        {'candidate_catalogs': {field: catalogs.get(field)}},
                        'sk_')
                units.append({'field': field, 'new_type': None,
                              'point_id': str(unit.get('point_id') or ''),
                              'term_ids': terms[:1], 'role': 'direct',
                              'reason': (''
                                         if terms else
                                         'TEST-已核对全部候选题型无合适项')})
            questions.append({'question_id': int(q['question_id']),
                              'matches': units})
        return json.dumps({'questions': questions}, ensure_ascii=False)
    kp = (_exam_flow__terms(doc, 'kp_', level3=True) or [None])[0]
    sk = (_exam_flow__terms(doc, 'sk_') or [None])[0]
    links = [{'fine_term_id': kp, 'role': 'direct'}] if kp else []
    if sk:
        links.append({'fine_term_id': sk, 'role': 'direct'})
    questions = []
    for q in doc.get('questions') or []:
        point_ids = []
        def collect(value):
            if isinstance(value, dict):
                for key, item in value.items():
                    if key == 'evidence_point_id' and isinstance(item, str):
                        point_ids.append(item)
                    else:
                        collect(item)
            elif isinstance(value, list):
                for item in value:
                    collect(item)
        collect(q)
        questions.append({'question_id': int(q['question_id']),
            'points': [{'evidence_point_id': pid, 'links': links,
                        'no_match_reason': '', 'knowledge_no_match_reason': ''} for pid in point_ids]})
    return json.dumps({'questions': questions}, ensure_ascii=False)








def _check_exam_first_pass_format_and_classification():
    from copy import deepcopy
    from dataclasses import replace
    from types import SimpleNamespace

    from backend.jobs.config_generation import _exam_intake_status, config_analysis_source_questions
    from question_bank.models.tag_schema import predicted_pattern_categories
    from question_bank.training_criteria.adapters import OpenAICombinedAnalysisGateway, _combined_prompt
    from question_bank.training_criteria.analysis import (
        PlannedAnalysisBatch, combined_response_format, plan_analysis_batches, receive_analysis_results,
    )

    rows = [
        ("选择题", "下列说法正确的是 A.错误 B.正确 C.错误 D.错误", "B"),
        ("填空题", "两直线同位角相等，则这两条直线____。", "平行"),
        ("填空题", "二加三等于____。", "5"),
        ("选择题", "请选择 A.错误 B.正确 C.错误 D.错误", "B"),
    ]
    sources, _ = config_analysis_source_questions(
        [{"question_id": f"Q{i}", "question_type": kind, "printed_question_type": kind,
          "question_text": stem, "answer_text": answer} for i, (kind, stem, answer) in enumerate(rows, 1)],
        {}, curriculum_volume_id="bnu24-math-g8-upper", volume={},
    )
    questions = tuple(source.question for source in sources)
    mixed_sources, _ = config_analysis_source_questions(
        [{"question_id": "Q1", "question_type": "选择题", "printed_question_type": "选择题",
          "question_text": rows[0][1], "answer_text": rows[0][2]},
         {"question_id": "Q2", "question_type": "解答题", "printed_question_type": "解答题",
          "question_text": "解方程组 x+y=3，x-y=1。"}],
        {}, curriculum_volume_id="bnu24-math-g8-upper", volume={},
    )
    scope_questions = tuple(source.question for source in mixed_sources)
    scope_schema = combined_response_format(deferred_links=True, questions=scope_questions)["schema"]
    scope_batch = PlannedAnalysisBatch(scope_questions, 0, 0)
    prompt = json.loads(_combined_prompt(scope_batch, "combined", scope_schema)[-1]["content"][0]["text"])
    volume_id = "bnu24-math-g8-upper"
    assert "solution_scope" not in prompt["questions"][0]
    assert prompt["questions"][1]["solution_scope"] == volume_id
    assert set(prompt["solution_chapters"]) == {volume_id}
    assert len(prompt["solution_chapters"][volume_id]) == 3
    assert any("二元一次方程组" in title for title in prompt["solution_chapters"][volume_id][-1]["章节"])
    assert "必须只使用清单中的章节知识" in prompt["rules"]
    assert "列出可行方案" in prompt["rules"] and "确定最优结果" in prompt["rules"]
    full_question = replace(questions[1], taxonomy_contract={
        "candidates": {"method": [{"id": "TEST-current-method", "name": "合成方法"}]},
    })
    standard = _exam_flow__a_item(2)
    standard["question_type_suggestion"]["question_type"] = "填空题"
    standard["solution_evidence"]["parts"][0]["canonical_answer"] = "平行"
    standard["tag_analysis"]["ability_tags"] = []
    standard["tag_analysis"]["method_tags"] = ["TEST-current-method", "TEST-other-question-method"]
    standard["tag_analysis"]["predicted_error_patterns"] = [
        {"category": predicted_pattern_categories()[0], "pattern": "错用平行线判定",
         "explanation": "仍可保存的合成错法", "trigger_kind": "wrong_answer", "trigger_value": "相交"},
        {"category": predicted_pattern_categories()[0], "pattern": "引用不存在的判定点",
         "explanation": "待补的合成错法", "trigger_kind": "step", "trigger_value": "part-1-step-2"},
        {"category": predicted_pattern_categories()[0], "pattern": "   ",
         "explanation": "有说明，缺名称", "trigger_kind": "observation", "trigger_value": ""},
        {"category": predicted_pattern_categories()[0], "pattern": "wrong_answer",
         "explanation": "名称误填触发方式", "trigger_kind": "wrong_answer", "trigger_value": "重合"},
        {"category": predicted_pattern_categories()[0], "pattern": "漏填触发方式"},
    ]
    schema = combined_response_format(
        deferred_links=True, questions=(full_question,),
        allowed_term_ids={"method": ["TEST-current-method", "TEST-other-question-method"]},
    )["schema"]
    report_schema = schema["properties"]["results"]["items"]["properties"]["beyond_volume_solution"]
    assert report_schema["type"] == ["object", "null"]
    assert len(report_schema["properties"]["required_min_volume_id"]["enum"]) == 6
    items, errors, notes = receive_analysis_results(
        {"results": [standard]}, (2,), output_schema=schema, questions=(full_question,),
    )
    assert not errors and items[2]["solution_evidence"]["parts"][0]["canonical_answer"] == "平行", errors
    assert [p["pattern"] for p in items[2]["tag_analysis"]["predicted_error_patterns"]] == ["错用平行线判定"]
    assert items[2]["tag_analysis"]["method_tags"] == ["TEST-current-method"]
    assert items[2]["classification_pending_fields"] == ["method_tags", "predicted_error_patterns"]
    assert "取值无效" in notes[2]

    dependency_error = deepcopy(standard)
    dependency_error["solution_evidence"]["parts"][0]["evidence_points"][0]["depends_on"] = ["part-1-step-2"]
    items, errors, _ = receive_analysis_results(
        {"results": [dependency_error]}, (2,), output_schema=schema, questions=(full_question,),
    )
    assert not items and "应留空" in errors[2].detail

    compact = {"question_id": 1, "result_answer": "B", "reference_assessment": "consistent",
               "reference_assessment_reason": "合成答案已核对"}
    compact_schema = combined_response_format(deferred_links=True, questions=questions[:1])["schema"]
    items, errors, _ = receive_analysis_results(
        {"results": [compact]}, (1,), output_schema=compact_schema, questions=questions[:1],
    )
    assert not errors and items[1]["classification_pending_fields"] == ["tag_analysis"]
    assert items[1]["solution_evidence"]["parts"][0]["canonical_answer"] == "B"

    batches = plan_analysis_batches(questions)
    requests = []

    def responses(**options):
        request = options["kwargs"]
        shape = request["text"]["format"]["schema"]["properties"]["results"]["items"]
        assert "anyOf" not in shape
        prompt = json.loads(request["input"][-1]["content"][0]["text"])
        requests.append(([item["question_id"] for item in prompt["questions"]], set(shape["properties"])))
        return SimpleNamespace(output_text='{"results": []}')

    gateway = OpenAICombinedAnalysisGateway(
        protocol_adapter=SimpleNamespace(responses=responses), model_name="TEST-formats", deferred_links=True,
    )
    for index, batch in enumerate(batches):
        gateway.analyze(batch, projection="both", operation_id="TEST-formats", request_id=f"TEST-{index}")
    assert [ids for ids, _ in requests] == [[1, 4], [2], [3]]
    assert "result_answer" in requests[0][1] and "accepted_forms" not in requests[0][1]
    assert "solution_evidence" in requests[1][1]
    assert {"result_answer", "accepted_forms"} <= requests[2][1]
    _check_intake_catalog_and_material(questions)

    # A single printed example can describe an infinite answer set.
    from question_bank.training_criteria.analysis import receive_archived_analysis, validate_combined_output
    open_source, _ = config_analysis_source_questions(
        [dict(question_id="Q1", question_type="填空题", printed_question_type="填空题",
              question_text="写出一个大于2的整数：____。", answer_text="3")],
        {}, curriculum_volume_id=volume_id, volume={})
    open_q = open_source[0].question
    fmt = combined_response_format(deferred_links=True, questions=(open_q,))
    form = fmt["schema"]
    reply = dict(question_id=1, result_answer="3", accepted_forms=[], reference_assessment="consistent",
                 answer_kind="conditions", condition="填写的数是整数且严格大于2")
    record = {"request": {"text": {"format": fmt}}, "raw_response": json.dumps({"results": [reply]})}
    for result, bad, _ in (receive_analysis_results({"results": [reply]}, (1,), output_schema=form, questions=(open_q,)),
                           receive_archived_analysis(record, (1,), (open_q,))):
        assert not bad, bad
        point = result[1]["solution_evidence"]["parts"][0]["evidence_points"][0]
        assert point["answer_kind"] == "conditions" and point["observable_evidence"] == reply["condition"]
        assert point["answer_anchor"] == "3" and not point["equivalent_rules"]
    for changed in ({"condition": ""}, {"answer_kind": "fixed"}, {"answer_kind": "fixed", "condition": ""}):
        result, bad, _ = receive_analysis_results({"results": [{**reply, **changed}]}, (1,),
                                                  output_schema=form, questions=(open_q,))
        assert not result and "condition" in bad[1].invalid_paths
    from question_bank.training_criteria.analysis import question_with_repair_context
    repair_q = question_with_repair_context(
        open_q, validation_error=bad[1].detail, previous_result=bad[1].previous_result,
        scopes=("tag", "training_criteria"), allowed_changes=bad[1].allowed_changes,
    )
    repair_form = combined_response_format(deferred_links=True, questions=(repair_q,), include_beyond_volume=False)
    result, bad, _ = receive_analysis_results(
        {"results": [{**reply, "result_answer": "7"}]}, (1,),
        output_schema=repair_form["schema"], questions=(repair_q,))
    assert not bad and result[1]["solution_evidence"]["parts"][0]["canonical_answer"] == "3"
    old_format = deepcopy(fmt)
    old_format["name"] = "question_bank_combined_analysis_v5"
    old_shape = old_format["schema"]["properties"]["results"]["items"]
    for key in ("answer_kind", "condition"):
        old_shape["properties"].pop(key)
        old_shape["required"].remove(key)
    fixed = dict(question_id=3, result_answer="5", accepted_forms=[], reference_assessment="consistent",
                 reference_assessment_reason="核对一致")
    old_shape["properties"]["question_id"]["enum"] = [3]
    old_record = {"request": {"text": {"format": old_format}}, "raw_response": json.dumps({"results": [fixed]})}
    result, bad, _ = receive_archived_analysis(old_record, (3,), (questions[2],))
    assert not bad and result[3]["solution_evidence"]["parts"][0]["canonical_answer"] == "5"

    # The two entry points must derive the same positions even for unlabeled parts.
    paired = _exam_flow__a_item(2)
    paired["question_type_suggestion"]["question_type"] = "解答题"
    paired["tag_analysis"]["ability_tags"] = []
    left = paired["solution_evidence"]["parts"][0]
    left.update(label="", tasks=[dict(kind="数值计算", object="", construction=None, purpose=None, basis="计算")])
    right = deepcopy(left)
    right["features"]["reasoning"] = 2
    right["tasks"] = [dict(kind="几何作图", object="", purpose=None, basis="作图",
                           construction=dict(tool="尺规", grid=True))]
    paired["solution_evidence"]["parts"].append(right)
    paired["beyond_volume_solution"] = None
    validate_combined_output({"results": [paired]}, schema)
    paired.pop("reference_assessment_reason")
    paired["tag_analysis"].pop("thought_tags")
    for q in (full_question, replace(full_question, exam_source_type=None)):
        result, bad, notes = receive_analysis_results({"results": [paired]}, (2,), output_schema=schema, questions=(q,))
        assert not bad and result[2]["classification_pending_fields"] == ["thought_tags"]
        assert notes[2] == "数学思想未返回"
        assert [(row["part_id"], row["reasoning"]) for row in result[2]["tag_analysis"]["part_features"]] == [
            ("part-1", 0), ("part-2", 2)]
        assert [row["part_id"] for row in result[2]["essay_tasks"]] == ["part-1", "part-2"]
        assert result[2]["essay_tasks"][1]["tasks"][0]["tool"] == "尺规"

    classified = _exam_intake_status({"outcome": "complete", "imported_count": 2, "adoption_results": [
        {"question_id": 1, "source_question_ref": "Q1", "intake_complete": True,
         "classification_pending_fields": ["question_type_labels"]},
        {"question_id": 2, "source_question_ref": "Q2", "intake_complete": True,
         "classification_pending_fields": ["predicted_error_patterns", "question_type_labels"]},
    ]})
    assert classified["classification_pending_source_refs"] == []


def _check_intake_catalog_and_material(questions):
    from copy import deepcopy
    from dataclasses import replace
    from question_bank.training_criteria.analysis import PlannedAnalysisBatch, combined_response_format
    from question_bank.training_criteria.adapters import _combined_prompt, _type_catalog

    items = [dict(id=f"TEST-{i}", name=f"教材｜节{i // 2}｜类型{i}", definition=f"定义{i}",
                  include_scope="纳入", exclude_scope="排除", observable_evidence=f"定义{i}的可见依据")
             for i in range(4)]
    packed = _type_catalog(items)
    assert [dict(id=key, name=prefix+"｜"+name, definition=definition, include_scope=include,
                 exclude_scope=exclude, observable_evidence=definition+extra)
            for prefix, entries in packed["sections"]
            for key, name, definition, include, exclude, extra in entries] == items
    special = {**items[-1], "aliases": ["TEST-别名"]}
    assert _type_catalog([special])["chapters"] == [special]

    rows = [dict(id=f"TEST-{i}", name=f"模型{i}", definition="相同定义", exclude_scope="排除") for i in range(8)]
    batch = tuple(replace(q, taxonomy_contract={"candidates": {"model": order}})
                  for q, order in zip((questions[0], questions[3]), (rows, rows[::-1])))
    original = deepcopy(batch[0].reference_solution)
    fmt = combined_response_format(deferred_links=True, questions=batch)
    prompt = json.loads(_combined_prompt(PlannedAnalysisBatch(batch, 0, 0), "both", fmt["schema"],
                                         deferred_links=True)[1]["content"][0]["text"])
    catalogs = prompt["candidate_contracts"]
    table = catalogs["catalog-1"]["candidates"]["model"]["tables"][0]
    link = catalogs["catalog-2"]["candidates"]["model"]
    assert link["same_as"] == "catalog-1"
    assert [dict(table["defaults"], **dict(zip(table["columns"], table["rows"][i])))
            for i in link["row_order"]] == rows[::-1]
    assert "proposed_tags" not in json.dumps([prompt, fmt])
    assert "repair_context" not in prompt["rules"]
    assert original == batch[0].reference_solution


def test_config_generation_intake_flow_recovers_failed_batch_with_paid_resume(
        tmp_path: Path, monkeypatch):
    """Recover analysis and classification around a published exam and a manual scoring draft."""
    _check_exam_first_pass_format_and_classification()
    _check_exam_example_review(tmp_path / "TEST-examples")
    from backend.jobs import knowledge_link_job
    from backend.jobs import config_generation as generation
    from question_bank.services import intake_classification
    from question_bank.training_criteria.repository import AnalysisResponseArchive
    from question_bank.database.schema import connect
    from question_bank.models.tag_schema import predicted_pattern_categories
    from question_bank.services.intake_classification import markers
    from question_bank.services.question_read_service import QuestionBankReadService, QuestionReadFilters
    from question_bank.training_criteria.analysis import QuestionAnalysisInput, receive_analysis_results

    state = {'a': 0, 'regenerate': False}
    new_definition_id = "special_type-5dd4d64068b1c6aa"
    clear_exam_result = QuestionAnalysisInput.clear_exam_result
    monkeypatch.setattr(QuestionAnalysisInput, "clear_exam_result",
                        lambda q: clear_exam_result(q) if state.get("short") else "")
    gap_ids = {1, 9}
    send_link_request = knowledge_link_job._send_link_request

    # Interrupt a real archived six-volume response. Scoring remains available.
    actual_receive = intake_classification.apply_completion
    received_questions = set()

    def stop_before_receiving_link(*args, **kwargs):
        item = args[2]
        if item.get("request_id") and item["question_id"] not in received_questions:
            received_questions.add(item["question_id"])
            if len(received_questions) == 2:
                raise OSError("TEST-link-return-stored-before-business-write")
        return actual_receive(*args, **kwargs)

    monkeypatch.setattr(intake_classification, "apply_completion", stop_before_receiving_link)

    def a_reply(kind, kwargs, prompt):
        if kind == 'A':
            state['a'] += 1
            questions = prompt['questions']
            if state.get("short"):
                assert "evidence_examples" not in prompt
                results = []
                response_schema = (kwargs.get("kwargs") or kwargs)["text"]["format"]["schema"]
                sent_schema = response_schema["properties"]["results"]["items"]
                for question in questions:
                    qid = question["question_id"]
                    assert question["source_result"] == "B"
                    item = _exam_flow__a_item(qid)
                    tags = item["tag_analysis"]
                    features = item["solution_evidence"]["parts"][0]["features"]
                    results.append({
                        "question_id": qid, "canonical_answer": "ｂ", "reference_assessment": "consistent",
                        "reference_assessment_reason": "与参考答案一致",
                        "question_type_labels": {"primary_type_id": "TEST-outside-vocabulary",
                                                 "secondary_type_ids": [], "reason": "合成分类"},
                        "tag_analysis": {**{k: v for k, v in tags.items()
                                            if k not in {"proposed_tags", "part_features"}},
                                         "method_tags": "TEST-错误类型",
                                         "predicted_error_patterns": [{
                                             "category": predicted_pattern_categories()[0], "pattern": "错引步骤",
                                             "explanation": "合成错法", "trigger_kind": "step",
                                             "trigger_value": "part-1-step-2",
                                         }, {
                                             "category": predicted_pattern_categories()[0], "pattern": " Option ",
                                             "explanation": "误填名称", "trigger_kind": "option", "trigger_value": "C",
                                         }, {
                                             "category": predicted_pattern_categories()[0], "pattern": "漏加常数项",
                                             "explanation": "只算了两数的和", "trigger_kind": "option", "trigger_value": "A",
                                         }],
                                         "special_type_tags": [new_definition_id],
                                         "part_features": {k: v for k, v in features.items() if k != "part_id"}},
                    })
                assert not {"solution_evidence", "question_type_suggestion", "essay_tasks"} & sent_schema["properties"].keys()
                state["short_schema"] = response_schema
                state["short_reply"] = results[0]
                return json.dumps({"results": results})
            if all(q['question_id'] in {7, 8} and q.get('repair_context') for q in questions):
                from copy import deepcopy
                corrected = []
                for question in questions:
                    if question['question_id'] == 7:
                        assert question['dependency_choices'] == {'part-1-step-1': []}
                        assert question['repair_context']['previous_result'] == state['seventh_original']
                        corrected.append({'question_id': 7, 'dependencies': {'part-1-step-1': []}})
                    else:
                        repair = question['repair_context']
                        assert repair['allowed_changes'] == ['solution_evidence.parts[0].evidence_points[0].answer_kind']
                        result = deepcopy(repair['previous_result'])
                        result['solution_evidence']['parts'][0]['evidence_points'][0]['answer_kind'] = 'fixed'
                        result['solution_evidence']['auxiliary_rules'] = ['TEST-额外改动']
                        corrected.append(result)
                return json.dumps({'results': corrected})
            for question in questions:
                assert question['exam_source'] is True
                assert not {'source_tasks', 'expected_part_count', 'explicit_part_labels', 'response_shape'} & question.keys()
            items = [_exam_flow__a_item(q['question_id'])
                     for q in prompt['questions']]
            for item in items:
                if item['question_id'] == 1 and not state['regenerate']:
                    item['tag_analysis']['ability_tags'] = []
                item['question_type_labels'] = {
                    'primary_type_id': '',
                    'secondary_type_ids': [],
                    'reason': 'TEST-已核对全部候选题型无合适项'}
                if item['question_id'] == 7:
                    item['solution_evidence']['parts'][0]['evidence_points'][0]['depends_on'] = ['part-1-step-2']
                    item['solution_evidence']['auxiliary_rules'] = ['TEST-只修步骤引用']
                    state['seventh_original'] = item
                if item['question_id'] == 8:
                    item['solution_evidence']['parts'][0]['evidence_points'][0]['answer_kind'] = 'TEST-invalid'
                    item['solution_evidence']['auxiliary_rules'] = ['TEST-保留原件']
                    item['beyond_volume_solution'] = {
                        "required_min_volume_id": "bnu24-math-g9-upper",
                        "concepts": ["相似三角形"],
                        "reason": "合成参考答案使用三角形相似",
                    }
                if state['regenerate']:
                    point = item['solution_evidence']['parts'][0]['evidence_points'][0]
                    point["equivalent_rules"] = ["选B", "TEST-接受小写 b"]
                    point["counterexamples"] = ["A", "C、D", "同时选中两项且未改正"]
                    item["solution_evidence"]["auxiliary_rules"] = ["TEST-原分析返回保留"]
            if state['a'] in {1, 2}:
                state['failed_request'] = (kwargs['request_id'], kwargs['operation_id'])
                for item in items:
                    del item['solution_evidence']['parts'][0]['evidence_points'][0]['answer_kind']
                state['readable_return'] = json.dumps({'results': items}, ensure_ascii=False)
                if state['a'] == 1:
                    state['originals'] = {item['question_id']: item for item in items}
                    return state['readable_return']
                for question in prompt['questions']:
                    repair = question['repair_context']
                    assert repair['previous_result'] == state['originals'][question['question_id']]
                    assert repair['allowed_changes'] == ['solution_evidence.parts[0].evidence_points[0].answer_kind']
                return '{"results": [{"question_id": "Q1", '  # unrepairable
            return json.dumps({'results': items}, ensure_ascii=False)
        body = _exam_flow__b_reply(kind, kwargs, prompt)
        if kind == 'B':
            from httpx import RemoteProtocolError
            batch = json.loads(prompt.split('\n')[-1])
            ids = [q['question_id'] for q in batch['questions']]
            if 'lost_ids' not in state:
                state['lost_ids'] = ids
                raise RemoteProtocolError('TEST-lost-link-response')
            if batch.get('confirmed_retry_job_id'):
                assert batch.get('round') == 2 and ids == state['lost_ids']
                state['lost_resends'] = state.get('lost_resends', 0) + 1
        # The same questions stay missing across the B retries. The later
        # classification reply may fill them once the paid resume starts.
        if kind == 'B' and not state['regenerate']:
            parsed = json.loads(body)
            parsed['questions'] = [item for item in parsed['questions'] if item['question_id'] not in gap_ids]
            body = json.dumps(parsed, ensure_ascii=False)
        return body

    client, db, manager, calls = _exam_intake_flow__env(
        tmp_path, a_reply=a_reply)
    session_id = db.sessions.create_grading_session(
        "流程考试", str(tmp_path / "rubric.json"), str(tmp_path / "answer.json"))
    uploaded = _exam_intake_flow__source(tmp_path, session_id, questions=10)
    request = {"source_id": uploaded.source_id,
        "source_revision": uploaded.source_revision,
        "generation_mode": "batched", "decisions": [], "asset_decisions": [],
        "sync_to_question_bank": True,
        "curriculum_volume_id": "bnu24-math-g8-upper"}
    preview = client.post(
        f"/api/sessions/{session_id}/config/generation-preview", json=request)
    assert preview.status_code == 200, preview.text
    request["link_authorization"] = {
        **preview.json()["link_plan"], "confirmed": True, "retry_uncertain_once": True}
    submitted = client.post(
        f"/api/sessions/{session_id}/config/generate-from-source", json=request)
    assert submitted.status_code == 202, submitted.text
    job = manager.get(submitted.json()["id"])
    manager.wait(job.id, timeout=120)
    first = manager.get(job.id).result
    assert first.get('outcome') == 'partial'
    assert not first.get("config_saved") and not first.get("scoring_draft_available")
    failed_ids = list(first.get('failed_question_ids') or [])
    assert failed_ids == ['Q1', 'Q2', 'Q3', 'Q4'], first
    unsent = ['Q5', 'Q6', 'Q7', 'Q8', 'Q9', 'Q10']
    assert first['not_sent_question_ids'] == unsent
    assert len(calls) == 1
    assert all(call['kind'] == 'A' for call in calls)

    failure_detail = client.get(
        f"/api/sessions/{session_id}/config/generation-jobs/{job.id}/failure-detail",
        params={"question_id": "Q1"},
    )
    assert failure_detail.status_code == 200, failure_detail.text
    detail = failure_detail.json()
    assert detail["parts"][0]["points"][0]["number"] == 1
    assert any(
        issue["path"] == "solution_evidence.parts[0].evidence_points[0].answer_kind"
        for issue in detail["issues"]
    )

    # The bank holds the analysed questions; duplicates are same-session.
    duplicates = client.get(
        f"/api/sessions/{session_id}/config/sources/active/duplicates")
    assert duplicates.status_code == 200, duplicates.text
    assert not [item for item in duplicates.json().get('items', [])
                if item.get('kind') != 'same_session']

    # Paid retry of the failed batch inherits the source authorization.
    # Even if the saved JSON is readable now, the v5 request cannot adopt a
    # return without answer_kind through the older compatibility path.
    first_retry = client.post(f"/api/sessions/{session_id}/config/generate/retry",
        json={"source_job_id": job.id, "retry_question_ids": failed_ids, "continue_unsent": True})
    assert first_retry.status_code == 202
    job = manager.get(first_retry.json()["id"])
    manager.wait(job.id, timeout=120)
    assert len(calls) == 2
    assert manager.get(job.id).result['not_sent_question_ids'] == unsent
    read_saved_response = AnalysisResponseArchive.load

    def saved_response(archive, operation_id, request_id):
        record = read_saved_response(archive, operation_id, request_id)
        if record and (request_id, operation_id) == state['failed_request']:
            state['read_original'] = True
            return {**record, 'raw_response': state['readable_return']}
        return record

    monkeypatch.setattr(AnalysisResponseArchive, "load", saved_response)
    calls_before_retry = len(calls)
    retried = client.post(
        f"/api/sessions/{session_id}/config/generate/retry",
        json={"source_job_id": job.id, "retry_question_ids": failed_ids, "continue_unsent": True})
    assert retried.status_code == 202, retried.text
    retry_job = manager.get(retried.json()["id"])
    assert retry_job.payload.get('link_authorization')
    manager.wait(retry_job.id, timeout=120)
    assert state['read_original']
    retried_questions = {
        f"Q{question['question_id']}" for call in calls[calls_before_retry:] if call['kind'] == 'A'
        for question in call['prompt']['questions']
    }
    assert retried_questions == set(failed_ids + unsent)
    assert set(manager.get(retry_job.id).result['failed_question_ids']) == {'Q7', 'Q8'}
    # Successful admission now removes staged input immediately. Check the two
    # checkpoint encodings just before publication, while staging is still live.
    original_intake = generation._run_exam_paper_intake

    def verify_staging(**kwargs):
        staged = generation.load_config_generation_input(tmp_path / "uploaded", kwargs['context'].payload["input_id"])
        saved = generation._load_staged_generation_analysis(tmp_path / "uploaded", staged, session_id)
        seventh = saved.bundle.get('Q7').solution_evidence
        assert not seventh.parts[0].evidence_points[0].depends_on
        assert list(seventh.auxiliary_rules) == ['TEST-只修步骤引用']
        assert list(saved.bundle.get('Q8').solution_evidence.auxiliary_rules) == ['TEST-保留原件']
        assert saved.bundle.get("Q8").beyond_volume_solution == {
            "required_min_volume_id": "bnu24-math-g9-upper",
            "concepts": ["相似三角形"],
            "reason": "合成参考答案使用三角形相似",
        }
        assert saved.bundle.get("Q3").beyond_volume_solution is None
        question_one = next(item for item in saved.bundle.items if item.source_question_ref == 'Q1')
        assert question_one.taxonomy_audit['tag_quality_status'] == 'complete'
        assert question_one.solution_evidence.parts[0].canonical_answer == 'B'
        assert saved.bundle.get("Q3").reference_assessment == "consistent"
        checkpoint = tmp_path / "uploaded" / f"deferred_question_analysis_{saved.artifact_id}.json"
        assert checkpoint.read_bytes().startswith(b"PK\x03\x04")
        # The same recovery must also read a checkpoint written before compression.
        checkpoint.write_text(json.dumps({
            "schema_version": "deferred-analysis-artifact-v1",
            "artifact_id": saved.artifact_id,
            "session_id": saved.session_id,
            "source_id": saved.source_id,
            "source_revision": saved.source_revision,
            "curriculum_volume_id": saved.curriculum_volume_id,
            "bundle": saved.bundle.to_checkpoint_dict(),
            "content_hash": saved.content_hash,
        }, ensure_ascii=False), encoding="utf-8")
        assert generation._load_staged_generation_analysis(tmp_path / "uploaded", staged, session_id).content_hash == saved.content_hash
        return original_intake(**kwargs)

    monkeypatch.setattr(generation, "_run_exam_paper_intake", verify_staging)
    before_dependency_repair = len(calls)
    corrected = client.post(f"/api/sessions/{session_id}/config/generate/retry",
        json={"source_job_id": retry_job.id, "retry_question_ids": ["Q7", "Q8"]})
    assert corrected.status_code == 202, corrected.text
    retry_job = manager.get(corrected.json()["id"])
    manager.wait(retry_job.id, timeout=120)
    assert [[q['question_id'] for q in call['prompt']['questions']] for call in calls[before_dependency_repair:]
            if call['kind'] == 'A'] == [[7, 8]]
    completed_analysis = manager.get(retry_job.id)
    blocked = completed_analysis.result
    assert blocked.get('exam_intake_complete') is True, (completed_analysis.error, blocked)
    assert blocked["config_saved"] and not blocked.get("scoring_draft_available")
    scoring_revision = client.get(f"/api/sessions/{session_id}/config/editor").json()["revision"]
    restored = client.get(f"/api/sessions/{session_id}/config/workspace")
    assert restored.status_code == 200 and restored.headers["cache-control"] == "no-store"
    workspace = restored.json()
    assert workspace["source"] == client.get(f"/api/sessions/{session_id}/config/sources/active").json()
    assert workspace["latest_job"]["id"] == retry_job.id
    assert workspace["latest_job"]["result"]["config_saved"]
    assert workspace["editor"] == client.get(f"/api/sessions/{session_id}/config/editor").json()
    assert not blocked.get('exam_intake_failed_source_refs') and not blocked.get('intake_uncertain_link_question_ids')
    assert blocked['intake_link_question_ids'] == [2, 3, 4, 5, 6, 7, 10]
    assert {row["question_id"] for row in blocked["intake_question_notes"] if row["kind"] == "saved"} == {"Q8", "Q9"}
    assert state['lost_resends'] == 1
    states_url = f"/api/sessions/{session_id}/config/generation-jobs"
    blocked_states = client.get(f"{states_url}/{retry_job.id}/question-states").json()["questions"]
    assert all(item["state"] == "passed" for item in blocked_states)
    assert {item["question_id"] for item in blocked_states if item.get("reason") == "classification_pending"} == set(
        blocked["classification_pending_source_refs"])
    assert blocked["classification_pending_source_refs"]
    assert {item["question_type"] for item in blocked_states} == {"choice"}
    monkeypatch.setattr(generation, "_run_exam_paper_intake", original_intake)
    qb_path = tmp_path / "data" / "databases" / "question_bank.db"
    from question_bank.services.question_read_service import QuestionBankReadService
    progress = QuestionBankReadService(qb_path, data_root=tmp_path / "data").get_question(8)["teaching_progress"]
    assert (progress["effective_min_volume_order"], progress["source"]) == (5, "ai")
    with connect(qb_path) as connection:
        assert markers(connection, [1])[1][('ability', '')]['state'] == 'reviewed_empty'
        assert not connection.execute(
            "SELECT 1 FROM question_tags WHERE question_id=1 AND tag_type='ability'").fetchone()

    # A saved background classification can be recovered locally, without
    # re-opening scoring, reissuing requests or requiring teacher approval.
    monkeypatch.setattr(intake_classification, "apply_completion", actual_receive)
    calls_before = len(calls)
    assert len(received_questions) == 2
    plan = request["link_authorization"]
    assert 1 <= sum(call["kind"] == "六册" for call in calls) <= plan["classification_request_limit"]
    recovery = client.post(f"/api/sessions/{session_id}/config/generate/retry",
        json={"source_job_id": retry_job.id, "local_only": True})
    assert recovery.status_code == 202, recovery.text
    received_job_id = recovery.json()["id"]
    manager.wait(received_job_id, timeout=90)
    completed = manager.get(received_job_id)
    assert completed.status == "succeeded", completed.error
    assert completed.result["classification_pending_source_refs"] == blocked['intake_link_source_refs']
    with connect(qb_path) as connection:
        assert all(record['state'] not in {'sending', 'save_failed', 'unknown', 'invalid'}
                   for fields in markers(connection, range(1, 11)).values() for record in fields.values())
    assert len(calls) == calls_before
    # Only the seven unsent questions may use a new, explicitly confirmed plan.
    paid = client.post(f"/api/sessions/{session_id}/config/generate/retry",
        json={"source_job_id": received_job_id, "local_only": True,
              "link_authorization": {**completed.result["intake_link_plan"], "confirmed": True}})
    assert paid.status_code == 202, paid.text
    received_job_id = paid.json()["id"]
    manager.wait(received_job_id, timeout=90)
    completed = manager.get(received_job_id)
    assert not completed.result["classification_pending_source_refs"], completed.result["intake_question_notes"]
    assert [call['kind'] for call in calls[calls_before:]] == ["六册"]
    real_publish = generation._publish_config_generation

    def stop_before_publish(**_kwargs):
        raise OSError("TEST-publication-interrupted")

    assert QuestionBankReadService(qb_path, data_root=tmp_path / "data").get_question(8)["teaching_progress"] == progress
    with connect(qb_path) as connection:
        assert markers(connection, [1])[1][('ability', '')]['state'] == 'reviewed_empty'
        assert not connection.execute(
            "SELECT 1 FROM question_tags WHERE question_id=1 AND tag_type='ability'").fetchone()
    assert completed.status == "succeeded" and completed.result["outcome"] == "complete"
    assert completed.result["config_saved"]
    assert client.get(f"/api/sessions/{session_id}/config/editor").json()["revision"] == scoring_revision
    monkeypatch.setattr(generation, "_publish_config_generation", real_publish)
    reopened_states = client.get(f"{states_url}/{received_job_id}/question-states").json()["questions"]
    assert [(item["question_id"], item["state"], item["question_type"]) for item in reopened_states] == [
        (f"Q{index}", "passed", "choice") for index in range(1, 11)
    ]
    assert reopened_states == completed.result["questions"]
    finalizer = generation._refresh_mapping_and_finalize_job

    def stop_after_binding(*, store, job_id, **_kwargs):
        running = store.get_job(job_id)
        assert running.status == "running" and running.stage == "config_mapping"
        assert running.result["config_saved"] is True
        raise OSError("TEST-stop-after-config-binding")

    from backend.config_workspace.publish import load_editor_config
    loaded = load_editor_config(db, session_id)
    assert loaded.configured
    assert float((loaded.payload.get('rubric') or {}).get('total_score')
                 or 0) == 100.0
    for question in loaded.payload["rubric"]["questions"]:
        assert sum(p["part_score"] for p in question["parts"]) == question["max_score"]
        for part in question["parts"]:
            scores = [s["step_score"] for s in part["steps"]]
            assert all(v > 0 and float(v).is_integer() for v in scores)
            assert sum(scores) == part["part_score"]

    from question_bank.solution_evidence.evidence_snapshot import load_snapshot, validate_rubric_evidence_coverage
    from question_bank.solution_evidence.repository import SolutionEvidenceRepository

    upload_config_dir = tmp_path / "uploaded"
    original = load_snapshot(upload_config_dir, session_id)
    assert original is not None
    old_questions = {q["question_id"]: q for q in loaded.payload["rubric"]["questions"]}
    state['regenerate'] = True
    request.update(
        regenerate_question_ids=["Q1"],
        base_revision=loaded.revision,
        decisions=[{"question_id": "Q1", "excluded": False, "bank_match": "reanalyze"}],
    )
    request.pop("link_authorization")
    intake = generation._run_exam_paper_intake
    classify = generation._classify_exam_paper_intake

    def stop_before_target_intake(**_kwargs):
        raise OSError("TEST-target-analysis-saved-before-intake")

    def stop_after_target_intake(**kwargs):
        result = classify(**kwargs)
        assert result["complete"], result
        raise OSError("TEST-target-analysis-saved-before-publication-checkpoint")

    monkeypatch.setattr(generation, "_run_exam_paper_intake", stop_before_target_intake)
    restarted = client.post(f"/api/sessions/{session_id}/config/generate-from-source", json=request)
    assert restarted.status_code == 202, restarted.text
    restarted_id = restarted.json()["id"]
    manager.wait(restarted_id, timeout=120)
    interrupted = manager.get(restarted_id)
    assert interrupted.status == "failed" and interrupted.result["outcome"] == "complete"
    assert interrupted.error == "TEST-target-analysis-saved-before-intake"
    assert load_editor_config(db, session_id).revision == loaded.revision
    staged = generation.load_config_generation_input(upload_config_dir, interrupted.payload["input_id"])
    analysis = generation._load_staged_generation_analysis(upload_config_dir, staged, session_id)
    assert analysis is not None
    saved_evidence = analysis.bundle.get("Q1").solution_evidence.to_dict()
    assert saved_evidence["auxiliary_rules"] == ["TEST-原分析返回保留"], (state["a"], calls[-1]["kind"])

    monkeypatch.setattr(generation, "_run_exam_paper_intake", intake)
    monkeypatch.setattr(generation, "_classify_exam_paper_intake", stop_after_target_intake)
    calls_before_target_resume = len(calls)
    resumed = client.post(
        f"/api/sessions/{session_id}/config/generate/retry",
        json={"source_job_id": restarted_id, "local_only": True},
    )
    assert resumed.status_code == 202, resumed.text
    resumed_id = resumed.json()["id"]
    manager.wait(resumed_id, timeout=120)
    assert len(calls) == calls_before_target_resume
    interrupted = manager.get(resumed_id)
    assert interrupted.status == "failed" and not interrupted.result.get("config_saved")
    assert interrupted.error == "TEST-target-analysis-saved-before-publication-checkpoint", interrupted.error
    assert load_editor_config(db, session_id).revision == loaded.revision
    assert load_snapshot(upload_config_dir, session_id) == original
    from backend.exam_intake import exam_intake_blocks_progress
    assert not exam_intake_blocks_progress(db.sessions.get_grading_session(session_id))
    old_q1 = original["questions"]["Q1"]
    bank = SolutionEvidenceRepository(tmp_path / "data" / "databases" / "question_bank.db")
    adopted = bank.latest(old_q1["bank_question_id"])
    assert adopted["evidence"]["auxiliary_rules"] == saved_evidence["auxiliary_rules"]
    assert adopted["evidence_version_id"] != old_q1["source_evidence_version_id"]

    monkeypatch.setattr(generation, "_classify_exam_paper_intake", classify)
    monkeypatch.setattr(generation, "_publish_config_generation", stop_before_publish)
    calls_before_target_publish = len(calls)
    target_candidate = client.post(
        f"/api/sessions/{session_id}/config/generate/retry",
        json={"source_job_id": resumed_id, "local_only": True},
    )
    assert target_candidate.status_code == 202, target_candidate.text
    target_candidate_id = target_candidate.json()["id"]
    manager.wait(target_candidate_id, timeout=120)
    assert len(calls) == calls_before_target_publish
    prepared_target = manager.get(target_candidate_id)
    assert prepared_target.status == "failed" and prepared_target.result["publication_pending"] is True
    assert prepared_target.error == "TEST-publication-interrupted"
    assert load_editor_config(db, session_id).revision == loaded.revision
    assert load_snapshot(upload_config_dir, session_id) == original
    latest = client.get(f"{states_url}/latest", params={key: request[key]
        for key in ("source_id", "source_revision", "generation_mode")})
    assert latest.status_code == 200 and latest.json()["id"] == target_candidate_id

    monkeypatch.setattr(generation, "_publish_config_generation", real_publish)
    monkeypatch.setattr(generation, "_refresh_mapping_and_finalize_job", stop_after_binding)
    monkeypatch.setattr(generation, "_run_exam_paper_intake", lambda **_kwargs:
                        pytest.fail("complete targeted candidate must only publish"))
    published_target = client.post(
        f"/api/sessions/{session_id}/config/generate/retry",
        json={"source_job_id": target_candidate_id, "local_only": True},
    )
    assert published_target.status_code == 202, published_target.text
    published_target_id = published_target.json()["id"]
    manager.wait(published_target_id, timeout=120)
    assert len(calls) == calls_before_target_publish
    bound = manager.get(published_target_id)
    assert bound.status == "failed" and bound.stage == "config_mapping"
    assert bound.result["config_saved"] is True and bound.error == "TEST-stop-after-config-binding"
    monkeypatch.setattr(generation, "_refresh_mapping_and_finalize_job", finalizer)
    restarted_manager = JobManager(manager.store, interrupted_input_root=tmp_path / "uploaded")
    try:
        regenerated = restarted_manager.get(published_target_id)
        assert regenerated.status == "succeeded", (regenerated.error, regenerated.result)
        assert regenerated.result["mapping_status"] == "not_present"
        assert regenerated.result["config_saved"] is True
    finally:
        restarted_manager.shutdown()
    after_target = client.get(f"{states_url}/{published_target_id}/question-states").json()["questions"]
    assert [item for item in after_target if item["question_id"] != "Q1"] == reopened_states[1:]

    published = load_editor_config(db, session_id)
    snapshot = load_snapshot(upload_config_dir, session_id)
    q1 = next(q for q in published.payload["rubric"]["questions"] if q["question_id"] == "Q1")
    q1_snapshot = snapshot["questions"]["Q1"]
    point = q1_snapshot["evidence"]["parts"][0]["evidence_points"][0]
    assert q1_snapshot["evidence"]["auxiliary_rules"] == saved_evidence["auxiliary_rules"]
    assert point["equivalent_rules"] == ["TEST-接受小写 b"]
    assert point["counterexamples"] == ["同时选中两项且未改正"]
    assert q1["parts"][0]["steps"][0]["deduction_rules"] == point["counterexamples"]
    assert point["equivalent_rules"] == saved_evidence["parts"][0]["evidence_points"][0]["equivalent_rules"]
    assert q1["parts"][0]["steps"][0]["evidence_point_ids"] == [point["evidence_point_id"]]
    assert q1["source_evidence_version_id"] == q1_snapshot["source_evidence_version_id"]
    assert q1["source_evidence_version_id"] != original["questions"]["Q1"]["source_evidence_version_id"]
    assert q1["max_score"] == old_questions["Q1"]["max_score"]
    assert all(q == old_questions[q["question_id"]]
               for q in published.payload["rubric"]["questions"] if q["question_id"] != "Q1")
    assert all(entry == original["questions"][ref] for ref, entry in snapshot["questions"].items() if ref != "Q1")
    assert validate_rubric_evidence_coverage(published.payload["rubric"], snapshot) == []

    # A short ordinary paper can reuse one question and reanalyse only the
    # other one, then publish teacher scores even with classification pending.
    from backend.config_workspace.drafts import create_session_draft
    from threading import Event

    state["short"] = True
    waiting_for_links = Event()
    release_links = Event()

    def hold_short_link_reply(context, gateway, request, summary, **options):
        waiting_for_links.set()
        assert release_links.wait(25), "等待教师保存合成赋分超时"
        return send_link_request(context, gateway, request, summary, **options)

    monkeypatch.setattr(knowledge_link_job, "_send_link_request", hold_short_link_reply)
    monkeypatch.setattr(generation, "_run_exam_paper_intake", intake)
    short_id = create_session_draft(db.sessions, upload_config_dir, name="TEST-short-manual",
                                    curriculum_volume_id=request["curriculum_volume_id"])
    short_source = _exam_intake_flow__source(tmp_path, short_id, questions=2)
    url = f"/api/sessions/{short_id}/config"
    reusable = generation.reusable_same_question_analysis
    monkeypatch.setattr(generation, "reusable_same_question_analysis",
        lambda *args, **kwargs: None if kwargs["target_question"].question_id == 2 else reusable(*args, **kwargs))
    before = len(calls)
    short_request = {
        "source_id": short_source.source_id, "source_revision": short_source.source_revision,
        "sync_to_question_bank": True, "curriculum_volume_id": request["curriculum_volume_id"],
    }
    preview = client.post(url + "/generation-preview", json=short_request)
    assert preview.status_code == 200, preview.text
    assert preview.json()["duplicate_reanalysis_question_ids"] == ["Q2"]
    stale = client.post(url + "/generate-from-source", json={**short_request, "reanalyze_duplicate_ids": ["Q1", "Q2"]})
    assert stale.status_code == 409 and len(calls) == before
    created = client.post(url + "/generate-from-source", json={
        **short_request, "reanalyze_duplicate_ids": ["Q2"],
        "link_authorization": {**preview.json()["link_plan"], "confirmed": True},
    })
    assert created.status_code == 202, created.text
    short_job = created.json()["id"]
    try:
        assert waiting_for_links.wait(18), manager.get(short_job)
        result = manager.get(short_job).result
        assert result["classification_running"] and result["scoring_draft_available"] and result["score_allocation_failed"]
        assert result["analysis_reused_question_ids"] == ["Q1"]
        assert [[q["question_id"] for q in c["prompt"]["questions"]]
                for c in calls[before:] if c["kind"] == "A"] == [[2]]
        draft = client.get(url + "/editor", params={"draft_job_id": short_job}).json()
        assert draft["revision"] == f"scoring-draft:{short_job}"
        assert not client.get(url + "/editor").json()["configured"]
        changes = {"revision": draft["revision"], "commands": [], "edits": []}
        assert client.put(url + "/editor", json=changes).status_code == 422
        changes["edits"] = [{"row_id": row["row_id"], "score": i + 3} for i, row in enumerate(draft["rows"])]
        confirmed = client.put(url + "/editor", json=changes)
        assert confirmed.status_code == 200, confirmed.text
        frozen = load_snapshot(upload_config_dir, short_id)
        revision = client.get(url + "/editor").json()["revision"]
    finally:
        release_links.set()
        manager.wait(short_job, timeout=60)
    finished = manager.get(short_job).result
    assert finished["config_saved"] and not finished["scoring_draft_available"]
    assert not finished["classification_pending_source_refs"]
    assert all(row["reason"] != "classification_pending" for row in finished["questions"])
    assert client.get(url + "/editor").json()["revision"] == revision
    after_links = load_snapshot(upload_config_dir, short_id)["questions"]
    assert {ref: v["evidence"] for ref, v in after_links.items()} == {
        ref: v["evidence"] for ref, v in frozen["questions"].items()
    }
    assert not frozen["questions"]["Q2"]["links"] and after_links["Q2"]["links"]
    assert frozen["questions"]["Q2"]["evidence"]["parts"][0]["canonical_answer"] == "B"
    simple_point = frozen["questions"]["Q2"]["evidence"]["parts"][0]["evidence_points"][0]
    assert simple_point["counterexamples"] == simple_point["equivalent_rules"] == []
    assert client.get(url + "/editor").json()["total_score"] == 7
    assert client.put(url + "/editor", json=changes).status_code == 409
    tagged = QuestionBankReadService(qb_path, data_root=qb_path.parent.parent).list_questions(
        QuestionReadFilters(curriculum_volume_ids=(request["curriculum_volume_id"],), scope_mode="primary",
                            special_types=("新定义题",), difficulty_min=1, difficulty_max=10, collapse_duplicates=True)
    )
    assert [item["id"] for item in tagged.items] == [after_links["Q2"]["bank_question_id"]]
    with connect(qb_path, data_root=qb_path.parent.parent) as conn:
        assert [tuple(row) for row in conn.execute(
            "SELECT trigger_value, pattern FROM question_error_patterns WHERE question_id=?",
            (after_links["Q2"]["bank_question_id"],),
        )] == [("A", "漏加常数项")]

    prepared = ConfigSourceService(upload_config_dir).prepare_generation_input(short_source, (), "batched")
    inputs, _ = generation.config_analysis_source_questions(
        prepared.confirmed_blocks, prepared.question_images,
        curriculum_volume_id=request["curriculum_volume_id"], volume={},
    )
    questions = [item.question for item in inputs]
    original_reply = state["short_reply"]
    agreed, errors, _ = receive_analysis_results(
        {"results": [{**original_reply, "result_answer": "B"}]}, (2,),
        output_schema=state["short_schema"], questions=questions,
    )
    assert not errors and agreed[2]["solution_evidence"]["parts"][0]["canonical_answer"] == "B"
    assert agreed[2]["classification_pending_fields"] == [
        "method_tags", "predicted_error_patterns", "question_type_labels",
    ]
    assert [p["pattern"] for p in agreed[2]["tag_analysis"]["predicted_error_patterns"]] == ["漏加常数项"]
    for reply, reason in (
        ({**original_reply, "result_answer": "C"}, "冲突"),
        ({**original_reply, "canonical_answer": "C"}, "参考答案"),
        ({**original_reply, "question_id": "Q2 或 Q3"}, "题目编号"),
        ({**original_reply, "answer": "B"}, "多出字段"),
    ):
        items, errors, _ = receive_analysis_results(
            {"results": [reply]}, (2,), output_schema=state["short_schema"], questions=questions,
        )
        assert not items and reason in errors[2].detail

    # Leave room for atomic-write file names under Windows pytest paths.
    _check_exam_source_task_conflicts(tmp_path / "TEST-tasks")


def _check_exam_example_review(tmp_path):
    """A second exam can use the first exam's example without an extra user action."""
    from io import BytesIO
    from docx import Document
    from backend.config_generation.example_review import review_candidates
    from backend.config_workspace.drafts import create_session_draft

    assert review_candidates([
        {"question_id": "Q1", "printed_question_type": "choice"},
        {"question_id": "Q2", "answer_text": "仅有答案"},
        {"question_id": "Q3", "analysis": "仅有解析"},
        {"question_id": "Q4", "_original_pdf_answer_crop": True},
        {"question_id": "Q5"}, {"question_id": "Q6"},
        {"question_id": "Q7", "answer_text": "（4分）列式……2分\n求解……4分"},
    ], {"Q5": {"answer": ["TEST-image"]}}) == {"Q2", "Q3", "Q4", "Q5", "Q6"}

    volume = "bnu24-math-g8-upper"
    def point(text):
        return dict(target=text, observable_evidence=text, justification="等式性质", answer_anchor=text,
                    depends_on=[], equivalent_rules=[], counterexamples=[])

    def reply(kind, kwargs, prompt):
        if kind == "范例":
            if offset == 20:
                raise TimeoutError("TEST lost response")
            cap = next(q["parts"][0]["max_points"] for q in prompt["questions"] if q["question_id"] == "Q4")
            excessive = [f"展开第{i}步" for i in range(cap)] + ["x=14，y=1"]
            return json.dumps({"changes": [{
                "question_id": "Q1", "part_id": "part-1",
                "full_answer": "相加消元得2x=22，解得x=11，回代得到y=1",
                "points": [point("2x=22"), dict(point("x=11"), depends_on=[1]), point("回代得到y=1")],
            }, {
                "question_id": "Q2", "part_id": "part-1",
                "full_answer": "相加得2x=24，x=12，回代得到y=1",
                "points": [dict(point("2x=24"), depends_on=[1]), point("x=12"), point("回代得到y=1")],
            }, {
                "question_id": "Q3", "part_id": "part-1",
                "full_answer": "相加得2x=22，x=11，回代得到y=1",
                "points": [point("2x=22"), point("x=11"), point("回代得到y=1")],
            }, {
                "question_id": "Q4", "part_id": "part-1",
                "full_answer": "，".join(excessive),
                "points": [point(text) for text in excessive],
            }]})
        if kind != "A":
            assert kind == "B"
            body = json.loads(_exam_flow__b_reply(kind, kwargs, prompt))
            for row in body["questions"]:
                # A process point can have a matching skill, or simply none.
                last = row["points"][-1]
                last["links"] = [link for link in last["links"] if not link["fine_term_id"].startswith("sk_")]
            return json.dumps(body)
        items = []
        for question in prompt["questions"]:
            qid = question["question_id"]
            item = _exam_flow__a_item(qid)
            item["question_type_suggestion"]["question_type"] = "解答题"
            item["question_type_labels"] = dict(primary_type_id="kp_bnu24_math_g8_upper_5_2_t04",
                                                secondary_type_ids=[], reason="TEST 分类")
            item["solution_evidence"]["parts"][0]["tasks"] = [dict(
                kind="解方程组", construction=None, object="", purpose=None, basis="解方程组")]
            n = offset + qid
            item["solution_evidence"]["parts"][0].update(
                response_mode="process_required", label="第1问", canonical_answer=f"x={n}，y=1",
                full_answer=f"相加得2x={2*n}，x={n}，回代得到y=1", allow_alternative_methods=True,
                evidence_points=[dict(point(s), answer_kind="fixed") for s in (f"2x={2*n}，x={n}", "回代得到y=1")])
            items.append(item)
        return json.dumps({"results": items})

    client, db, manager, calls = _exam_intake_flow__env(tmp_path, a_reply=reply)
    try:
        for offset in (0, 10, 20):
            session = create_session_draft(db.sessions, tmp_path / "uploaded", name=f"TEST-范例-{offset}",
                                           curriculum_volume_id=volume)
            url = f"/api/sessions/{session}/config"
            paper, key = Document(), Document()
            paper.add_paragraph("八年级数学试卷（全卷共6题）")
            paper.add_paragraph("一、解答题")
            key.add_paragraph("参考答案")
            for i in range(1, 7):
                n = offset + i
                paper.add_paragraph(f"{i}. 解方程组 x+y={n+1}，x-y={n-1}，写出过程。")
                key.add_paragraph(f"{i}. 【答案】x={n}，y=1 【解析】2x={2*n}，x={n}，回代得到y=1。")
            body, answers = BytesIO(), BytesIO()
            paper.save(body)
            headers = {"x-upload-filename": "TEST-paper.docx"}
            if not offset:
                key.save(answers)
                headers.update({"x-answer-filename": "TEST-key.docx", "x-answer-size": str(answers.tell())})
            source = client.post(url + "/sources", content=body.getvalue()+answers.getvalue(), headers=headers)
            assert source.status_code == 201, source.text
            request = dict(source_id=source.json()["source_id"], source_revision=source.json()["source_revision"],
                           curriculum_volume_id=volume, sync_to_question_bank=True, decisions=[])
            preview = client.post(url + "/generation-preview", json=request)
            assert preview.status_code == 200, preview.text
            plan = preview.json()
            assert plan["example_review_request_limit"] == 6
            start = len(calls)
            submit = {**request, "client_request_token": "a" * 32,
                "example_review_request_limit": plan["example_review_request_limit"],
                "link_authorization": {**plan["link_plan"], "confirmed": True}}
            started = client.post(url + "/generate-from-source", json=submit)
            assert started.status_code == 202, started.text
            job_id = started.json()["id"]
            manager.wait(job_id, timeout=30)
            job = manager.get(job_id)
            assert job.result and job.result.get("config_saved"), (job.error, job.result)
            replay = client.post(url + "/generate-from-source", json=submit)
            assert replay.json()["id"] == job_id
            exams = [c["prompt"] for c in calls[start:] if c["kind"] == "范例"]
            assert [c["kind"] for c in calls[start:] if c["kind"] in {"B", "六册"}] == ["B"]
            assert job.result["exam_intake_complete"] and not job.result["classification_pending_source_refs"]
            if offset == 0:
                from question_bank.database.schema import connect
                with connect(tmp_path / "data/databases/question_bank.db") as conn:
                    links = list(conn.execute("SELECT evidence_point_id,stable_key,role,weight "
                        "FROM effective_evidence_point_knowledge_links WHERE question_id=1"))
                assert {pid for pid, k, _, _ in links if k.startswith("sk_")} == {"part-1-step-1"}
                assert {pid for pid, k, role, _ in links if "g7_" in k and role == "direct"} == {
                    "part-1-step-1", "part-1-step-2"}
                assert all(sum(w for pid, _, role, w in links if pid == point_id and role == "direct") == pytest.approx(1.)
                           for point_id in {"part-1-step-1", "part-1-step-2"})
                from question_bank.solution_evidence.evidence_snapshot import load_snapshot
                frozen = load_snapshot(tmp_path / "uploaded", session)["questions"]["Q1"]["links"]
                assert {(pid, link["stable_key"], link["role"], link["weight"])
                        for pid, group in frozen.items() for link in group} == {tuple(row) for row in links}
            assert len(exams) == int(bool(offset))
            if exams:
                assert job.result["example_review"] == {
                    "requests": 1, "questions": 6, "updated": int(offset == 10),
                    "fallback": 3 if offset == 10 else 6,
                }
                assert len(exams[0]["questions"]) == 6 and 1 <= len(exams[0]["examples"]) <= 2
                assert sum(q["parts"][0]["max_points"] for q in exams[0]["questions"]) == 100
                assert exams[0]["examples"][0]["parts"][0]["goals"]
                if offset == 10:
                    assert exams[0]["examples"][0]["answer_text"]
                assert str(tmp_path) not in str(exams)
            rows = client.get(url + "/editor").json()["rows"]
            assert len(rows) == (13 if offset == 10 else 12)
            policies = [row["equation_policy"] for row in rows if row.get("equation_policy")]
            assert len(policies) == 6
            assert all(rule["kind"] == "system" and rule["require_calculation"] and not rule["require_conclusion"]
                       for rule in policies)
            assert all(row["score"] > 0 and float(row["score"]).is_integer() for row in rows)
            assert sum(row["score"] for row in rows) == 100
            assert ("2x=22" in [row["core_goal"] for row in rows]) == (offset == 10)
    finally:
        manager.shutdown()


def _check_exam_source_task_conflicts(tmp_path):
    from copy import deepcopy
    from io import BytesIO

    from docx import Document

    from backend.config_workspace.drafts import create_session_draft

    stems_and_keys = (
        ("计算：2＋2＝____，3＋3＝____。", "4，6"),
        ("已知等边三角形ABC，证明角A等于角B，并写出证明过程。", "AC＝BC，所以角A＝角B。"),
        ("尺规作图：作一条长4厘米的线段AB，并标出中点M。", "作AB并用垂直平分线确定中点M。"),
        ("任写一组相邻偶数，填出 a＝____，b＝____。", "2，4"),
        ("下面是示例：证明奇数相加的奇偶性。请直接写出2＋4的结果。", "6"),
        ("选出正确说明 A. 在几何推理中，证明不用依据 B. 推理须有依据 C. 任意结论都成立 D. 无法判断", "B"),
        ("（1）只写出2＋2的结果；（2）已知AC＝BC，证明角A等于角B。", "（1）4 （2）等边对等角。"),
        ("根据给出的等边三角形判断角A与角B的关系。", "角A＝角B。"),
    )
    paper, key = Document(), Document()
    paper.add_paragraph(f"八年级数学试卷（全卷共{len(stems_and_keys)}题）")
    paper.add_paragraph("一、解答题")
    key.add_paragraph("参考答案")
    for index, (stem, answer) in enumerate(stems_and_keys, 1):
        paper.add_paragraph(f"{index}. {stem}")
        key.add_paragraph(f"{index}. 【答案】{answer}")
    paper_bytes, key_bytes = BytesIO(), BytesIO()
    paper.save(paper_bytes)
    key.save(key_bytes)

    def set_part(part, mode, answer, target, *, answer_kind="fixed"):
        part.update(response_mode=mode, canonical_answer=answer, full_answer=target)
        part["evidence_points"][0].update(target=target, answer_kind=answer_kind,
            answer_anchor=answer, observable_evidence=target, justification=target, counterexamples=[])

    def reply(kind, kwargs, prompt):
        assert kind == "A", "评分要求冲突时应先停在出错题"
        items = []
        for question in prompt["questions"]:
            qid = question["question_id"]
            item = _exam_flow__a_item(qid)
            item["question_type_labels"] = {
                "primary_type_id": "", "secondary_type_ids": [], "reason": "合成分类"}
            part = item["solution_evidence"]["parts"][0]
            if qid in {4, 5, 7}:
                item["question_type_suggestion"].update(question_type="解答题")
            if qid == 4:
                set_part(part, "short_answer_points", "2，4", "两个数均为偶数且相差2", answer_kind="conditions")
            if qid == 5:
                set_part(part, "short_answer_points", "6", "写出6")
            if qid == 7:
                proof = deepcopy(part)
                part["label"], proof["label"] = "（1）", "（2）"
                set_part(part, "short_answer_points", "4", "写出4")
                set_part(proof, "process_required", "角A＝角B", "由AC＝BC用等边对等角得到结论")
                proof["proof_obligations"] = ["说明两等边所对的角相等"]
                item["solution_evidence"]["parts"].append(proof)
                proof["features"]["reasoning"] = 2
            items.append(item)
        return json.dumps({"results": items}, ensure_ascii=False)

    volume = "bnu24-math-g8-upper"
    client, db, manager, calls = _exam_intake_flow__env(tmp_path, a_reply=reply)
    try:
        session = create_session_draft(db.sessions, tmp_path / "uploaded", name="TEST-明确作答要求",
                                       curriculum_volume_id=volume)
        url = f"/api/sessions/{session}/config"
        uploaded = client.post(url + "/sources", content=paper_bytes.getvalue() + key_bytes.getvalue(),
            headers={"x-upload-filename": "TEST-paper.docx", "x-answer-filename": "TEST-key.docx",
                     "x-answer-size": str(len(key_bytes.getvalue()))})
        assert uploaded.status_code == 201, uploaded.text
        source = uploaded.json()
        request = {"source_id": source["source_id"], "source_revision": source["source_revision"],
                   "curriculum_volume_id": volume, "sync_to_question_bank": True,
                   "decisions": [{"question_id": "Q8", "excluded": False, "question_type": "proof"}]}
        preview = client.post(url + "/generation-preview", json=request)
        assert preview.status_code == 200, preview.text
        started = client.post(url + "/generate-from-source", json={**request,
            "link_authorization": {**preview.json()["link_plan"], "confirmed": True}})
        assert started.status_code == 202, started.text
        job_id = started.json()["id"]
        manager.wait(job_id, timeout=30)
        result = manager.get(job_id).result
        assert result["failed_question_ids"] == ["Q1", "Q2", "Q3", "Q8"], result
        errors = {entry["question_ids"][0]: entry["error"] for entry in result["failed_batches"]}
        assert "每个空" in errors["Q1"] and "过程判定点" in errors["Q2"] and "作图判定点" in errors["Q3"]
        assert [q["question_id"] for q in result["questions"] if q["state"] == "passed"] == ["Q4", "Q5", "Q6", "Q7"]
        assert sorted(q["question_id"] for call in calls for q in call["prompt"]["questions"]) == list(range(1, 9))
        assert client.get(url + "/editor", params={"draft_job_id": job_id}).status_code == 409
    finally:
        manager.shutdown()


def test_stale_job_cannot_overwrite_a_newer_sync_owner(editor_env, monkeypatch):
    import hashlib
    from types import SimpleNamespace

    from backend.config_workspace.publish import load_editor_config
    from backend.jobs import question_bank_sync as sync
    from backend.jobs.manager import JobContext
    from question_bank.services.question_read_service import QuestionBankReadService
    from question_bank.services.source_question_link_service import SourceQuestionLinkService
    from question_bank.solution_evidence import evidence_snapshot

    client, db, manager, tmp_path = editor_env
    session_id = _write_config(tmp_path, db)
    paper = tmp_path / "TEST-sync.docx"
    paper.write_bytes(b"TEST-synthetic-source")
    source_sha256 = hashlib.sha256(paper.read_bytes()).hexdigest()
    db.sessions.bind_grading_session_source(session_id, source_paper_path=str(paper),
                                           source_paper_sha256=source_sha256)
    loaded = load_editor_config(db, session_id)
    store = manager.store
    job = store.create_job("question_bank_sync", {
        "session_id": session_id, "mode": "sync", "config_revision": loaded.revision,
        "source_paper_sha256": source_sha256, "curriculum_volume_id": "bnu24-math-g7-upper",
        "analysis_artifact_id": "TEST-synthetic-analysis",
    })
    store.mark_running(job.id)
    newer = {
        "config_revision": "d" * 64, "job_id": 999,
        "source_paper_sha256": source_sha256, "stage": "tagging",
    }
    artifact = SimpleNamespace(source_id="TEST-source", source_revision="TEST-revision")
    confirm_exam_links = SourceQuestionLinkService.confirm_imported_questions_for_session
    monkeypatch.setattr(sync, "_load_deferred_artifact", lambda *_args, **_kw: artifact)
    monkeypatch.setattr(sync.ConfigSourceService, "load_for_generation", lambda *_args, **_kw:
                        SimpleNamespace(bank_source_material=lambda: {}))
    monkeypatch.setattr(sync, "_bank_questions", lambda *_args, **_kw: [])
    monkeypatch.setattr(SourceQuestionLinkService, "confirm_imported_questions_for_session",
                        lambda *_args, **_kw: {"confirmed": 1, "unresolved_question_ids": ["Q2"]})

    def save_then_lose_ownership(**_kwargs):
        db.sessions.update_question_bank_sync_state(session_id, state="running", details=newer)
        return {
            "outcome": "partial", "requested_count": 6, "tagged_count": 1,
            "evidence_count": 1, "criteria_count": 1, "successful_question_ids": [1],
        }

    def must_not_freeze(*_args, **_kwargs):
        pytest.fail("A stale job cannot publish the exam snapshot")

    monkeypatch.setattr(sync, "_adopt_deferred_analysis", save_then_lose_ownership)
    monkeypatch.setattr(evidence_snapshot, "freeze_session_evidence_snapshot", must_not_freeze)
    def run_sync(record, *, imported=None):
        return sync.run_session_question_bank_sync_job(
            context=JobContext(record.id, record.job_type, record.payload, store), grading_db=db,
            question_bank_db_path=tmp_path / "TEST-bank.db", data_root=tmp_path,
            write_service=SimpleNamespace(stage_upload=lambda **_kw: SimpleNamespace(upload_id="TEST-upload"),
                                          create_import_request=lambda **_kw: SimpleNamespace(request_id="TEST-import")),
            question_import_runner=lambda **_kw: imported or {
                "outcome": "partial", "successful_question_ids": [1], "failed_count": 5,
            },
            ai_service_factory=lambda: pytest.fail("sync must use the saved analysis"),
            taxonomy_governance=object(), analysis_artifact_root=tmp_path / "uploaded",
        )

    result = run_sync(job)
    assert result["outcome"] == "stale"
    assert result["imported_count"] == result["tagged_count"] == result["evidence_count"] == 1
    assert result["unresolved_question_ids"] == ["Q2"]
    assert "snapshot" in result["missing_steps"] and result["evidence_snapshot_frozen"] is False
    unchanged = db.sessions.get_grading_session(session_id)
    assert unchanged is not None
    assert unchanged["question_bank_sync_state"] == "running"
    assert json.loads(unchanged["question_bank_sync_details_json"]) == newer

    db.sessions.update_question_bank_sync_state(session_id, state="not_started", details={})
    second = store.create_job("question_bank_sync", job.payload)
    store.mark_running(second.id)

    def fail_after_losing_ownership(**_kwargs):
        db.sessions.update_question_bank_sync_state(session_id, state="running", details=newer)
        raise RuntimeError("TEST-sync-save-failed-after-owner-changed")

    monkeypatch.setattr(sync, "_adopt_deferred_analysis", fail_after_losing_ownership)
    failed = run_sync(second)
    assert failed["outcome"] == "stale" and failed["retryable"] is False
    assert failed["imported_count"] == 1
    assert json.loads(db.sessions.get_grading_session(session_id)["question_bank_sync_details_json"]) == newer

    db.sessions.update_question_bank_sync_state(session_id, state="not_started", details={})
    old_config = store.create_job("question_bank_sync", {
        key: value for key, value in job.payload.items() if key != "analysis_artifact_id"
    })
    store.mark_running(old_config.id)
    editor_url = f"/api/sessions/{session_id}/config/editor"

    def import_while_config_changes(**_kwargs):
        editor = client.get(editor_url).json()
        row = editor["rows"][0]
        saved = client.put(editor_url, json={"revision": editor["revision"], "edits": [
            {"row_id": row["row_id"], "score": row["score"] + 1},
        ]})
        assert saved.status_code == 200, saved.text
        assert saved.json()["revision"] != loaded.revision
        current = db.sessions.get_grading_session(session_id)
        assert current["question_bank_sync_state"] == "running"
        assert json.loads(current["question_bank_sync_details_json"])["job_id"] == old_config.id
        return {"outcome": "complete", "successful_question_ids": [1]}

    monkeypatch.setattr(sync, "_load_deferred_artifact", lambda *_args, **_kwargs: None)
    invalidated = sync.run_session_question_bank_sync_job(
        context=JobContext(old_config.id, old_config.job_type, old_config.payload, store), grading_db=db,
        question_bank_db_path=tmp_path / "TEST-bank.db", data_root=tmp_path,
        write_service=SimpleNamespace(stage_upload=lambda **_kw: SimpleNamespace(upload_id="TEST-upload"),
                                      create_import_request=lambda **_kw: SimpleNamespace(request_id="TEST-import")),
        question_import_runner=import_while_config_changes,
        ai_service_factory=lambda: pytest.fail("sync must use the saved analysis"),
        taxonomy_governance=object(), analysis_artifact_root=tmp_path / "uploaded",
    )
    assert invalidated["outcome"] == "stale" and invalidated["retryable"] is False
    assert invalidated["reason"] == "grading_configuration_changed"
    current = db.sessions.get_grading_session(session_id)
    assert current["question_bank_sync_state"] == "not_started"
    assert json.loads(current["question_bank_sync_details_json"])["outcome"] == "stale"
    job.payload["config_revision"] = load_editor_config(db, session_id).revision
    monkeypatch.setattr(sync, "_load_deferred_artifact", lambda *_args, **_kwargs: artifact)

    ready = {"intake_required": True, "linked_count": 6}
    db.sessions.update_question_bank_sync_state(session_id, state="ready", details=ready)
    no_artifact = {key: value for key, value in job.payload.items() if key != "analysis_artifact_id"}
    unnecessary = store.create_job("question_bank_sync", no_artifact)
    store.mark_running(unnecessary.id)
    skipped = sync.run_session_question_bank_sync_job(
        context=JobContext(unnecessary.id, unnecessary.job_type, unnecessary.payload, store),
        grading_db=db, question_bank_db_path=tmp_path / "TEST-bank.db", data_root=tmp_path,
        write_service=SimpleNamespace(),
        question_import_runner=lambda **_kw: pytest.fail("complete intake stays usable"),
        ai_service_factory=lambda: pytest.fail("complete intake needs no analysis"),
        taxonomy_governance=object(),
    )
    assert skipped["reason"] == "intake_already_complete" and skipped["retryable"] is False
    current = db.sessions.get_grading_session(session_id)
    assert current["question_bank_sync_state"] == "ready"
    assert json.loads(current["question_bank_sync_details_json"]) == ready
    from backend.exam_intake import exam_intake_blocks_progress
    assert not exam_intake_blocks_progress(current)

    db.sessions.update_question_bank_sync_state(session_id, state="not_started", details={})
    cancelled = store.create_job("question_bank_sync", job.payload)
    store.mark_running(cancelled.id)
    from backend.jobs.manager import JobCancellationRequested

    def cancel_after_adoption(on_committed, **_kwargs):
        on_committed(sync._committed_adoption_summary([{
            "question_id": 1, "tag_status": "succeeded", "evidence_status": "succeeded", "criteria_status": "succeeded",
        }], 2, []))
        store.request_cancel(cancelled.id)
        raise JobCancellationRequested("TEST-cancelled-after-one-adoption")

    monkeypatch.setattr(sync, "_adopt_deferred_analysis", cancel_after_adoption)
    with pytest.raises(JobCancellationRequested) as cancelled_error:
        run_sync(cancelled, imported={"outcome": "complete", "successful_question_ids": [1, 2]})
    partial = cancelled_error.value.result
    assert partial["outcome"] == "partial"
    assert [partial[key] for key in ("imported_count", "tagged_count", "evidence_count", "criteria_count")] == [2, 1, 1, 1]
    assert json.loads(db.sessions.get_grading_session(session_id)["question_bank_sync_details_json"])["tagged_count"] == 1

    parent = store.create_job("question_bank_sync", job.payload)
    previous_result = {
        "outcome": "partial", "import_complete": True, "imported_count": 3, "question_count": 3,
        "tagged_count": 1, "evidence_count": 2, "criteria_count": 1,
        "successful_question_ids": [101], "failed_question_ids": [102, 103],
        "linked_count": 2, "unresolved_question_ids": ["Q3"],
    }
    store.finish(parent.id, "succeeded", result=previous_result)
    retry = store.create_job("question_bank_sync", {**job.payload, "mode": "tag_retry",
        "retry_of_job_id": parent.id, "question_ids": [102, 103]})
    already_saved = {"question_id": 101, "tag_status": "succeeded", "evidence_status": "succeeded", "criteria_status": "succeeded"}
    repeated = sync._committed_adoption_summary([already_saved], 2, [])
    only_old = sync._merge_tag_retry_result(
        previous={**previous_result, "tagged_question_ids": [101], "evidence_question_ids": [101, 103],
                  "criteria_question_ids": [101]},
        current=repeated, retried_question_ids=[102, 103], links_checked=False,
    )
    assert [only_old[key] for key in ("tagged_count", "evidence_count", "criteria_count")] == [1, 2, 1]
    assert only_old["failed_question_ids"] == [102, 103]
    assert only_old["unresolved_question_ids"] == ["Q3"] and only_old["linked_count"] == 2
    without_saved_ids = sync._merge_tag_retry_result(
        previous=previous_result, current=repeated, retried_question_ids=[102, 103], links_checked=False,
    )
    sync._sync_missing_steps(without_saved_ids, 3)
    assert "evidence_count" in without_saved_ids["unverified_counts"]
    assert "evidence" not in without_saved_ids["missing_steps"]

    all_three = _payload()
    for section in ("rubric", "answer_key"):
        all_three[section]["questions"] = all_three[section]["questions"][:3]
    with monkeypatch.context() as scoped:
        scoped.setattr(sync, "_load_current_inputs", lambda *_args, **_kwargs:
                       (replace(load_editor_config(db, session_id), payload=all_three), paper))
        scoped.setattr(SourceQuestionLinkService, "confirm_imported_questions_for_session",
                       lambda *_args, **_kwargs: {"confirmed": 3, "unresolved": 0, "unresolved_question_ids": []})
        prepared_sessions = []

        def saved_status(_service, sid, *, include_question_ids=False):
            assert include_question_ids is True
            prepared_sessions.append(sid)
            return {"tagged_question_ids": [101], "evidence_question_ids": [101, 103], "criteria_question_ids": [101]}

        scoped.setattr(QuestionBankReadService, "session_analysis_status", saved_status)
        additional = sync._committed_adoption_summary([already_saved, {**already_saved, "question_id": 102}], 2, [])

        def cancel_tag_retry(on_committed, target_question_ids, **_kwargs):
            assert target_question_ids == {102, 103}
            on_committed(additional)
            on_committed({**additional, "successful_question_ids": [102]})
            store.request_cancel(retry.id)
            raise JobCancellationRequested("TEST-tag-retry-cancelled-after-Q2")

        scoped.setattr(sync, "_adopt_deferred_analysis", cancel_tag_retry)
        db.sessions.update_question_bank_sync_state(session_id, state="not_started", details={})
        store.mark_running(retry.id)
        with pytest.raises(JobCancellationRequested) as retry_cancelled:
            run_sync(retry)
        completed_retry = retry_cancelled.value.result
        assert prepared_sessions == [session_id]

        from question_bank.database.schema import connect, initialize_database

        bank_path = tmp_path / "TEST-bank.db"
        initialize_database(bank_path)
        with connect(bank_path) as conn:
            conn.executemany("INSERT INTO questions(id,question_number,question_text) VALUES(?,?,?)", [
                (101, "1", "TEST-Q1"), (102, "2", "TEST-Q2"), (103, "3", "TEST-Q3"),
            ])
        links = SourceQuestionLinkService(bank_path)
        for ref, qid in (("Q1", 101), ("Q2", 102)):
            links.confirm_link(grading_session_id=session_id, source_question_id=ref,
                               bank_question_id=qid, link_method="manual", reviewed_by="TEST-teacher")
        teacher_q2 = links.list_links(session_id)[1]
        rollback_retry = store.create_job("question_bank_sync", retry.payload)
        store.mark_running(rollback_retry.id)

        def confirm_with_rollback_records(service, **kwargs):
            confirmed = confirm_exam_links(service, **{
                **kwargs, "imported_bank_questions": [{"id": 103, "question_number": "3"}],
            })
            assert confirmed["confirmed"] == 3 and confirmed["unresolved_question_ids"] == []
            assert confirmed["_rollback_changes"] == [{"source_question_id": "Q3", "before": None}]
            # Exercise restoration of a prior teacher-confirmed row as well.
            links.confirm_link(grading_session_id=session_id, source_question_id="Q2", bank_question_id=103,
                               link_method="paper_question_number", evidence={"sync_job_id": rollback_retry.id})
            confirmed["_rollback_changes"].append({"source_question_id": "Q2", "before": teacher_q2})
            return confirmed

        scoped.setattr(SourceQuestionLinkService, "confirm_imported_questions_for_session", confirm_with_rollback_records)
        db.sessions.update_question_bank_sync_state(session_id, state="not_started", details={})
        with pytest.raises(JobCancellationRequested) as rollback_cancelled:
            run_sync(rollback_retry)
        after_rollback = rollback_cancelled.value.result
        assert after_rollback["linked_count"] == 2 and after_rollback["unresolved_question_ids"] == ["Q3"]
        assert "links" in after_rollback["missing_steps"] and "snapshot" in after_rollback["missing_steps"]
        remaining = links.list_links(session_id)
        assert [(item["source_question_id"], item["bank_question_id"]) for item in remaining] == [("Q1", 101), ("Q2", 102)]
        assert remaining[1]["reviewed_by"] == "TEST-teacher"
    assert [completed_retry[key] for key in ("tagged_count", "evidence_count", "criteria_count")] == [2, 3, 2]
    assert completed_retry["evidence_question_ids"] == [101, 102, 103]
    assert completed_retry["successful_question_ids"] == [101, 102]
    assert completed_retry["failed_question_ids"] == [103]
    assert completed_retry["unresolved_question_ids"] == [] and completed_retry["linked_count"] == 3
    assert "evidence" not in completed_retry["missing_steps"] and "links" not in completed_retry["missing_steps"]

    gap = {
        "question_count": 2, "import_complete": True, "imported_count": 2,
        "tagged_count": 2, "evidence_count": 2, "criteria_count": 2,
        "linked_count": 2, "evidence_snapshot_frozen": True,
        "failures": [{"missing_required_fields": ["knowledge_points", "skills"]}],
    }
    sync._sync_missing_steps(gap, 2)
    assert gap["missing_steps"] == []
    gap["failures"] = [{"missing_required_fields": ["attributes"]}]
    sync._sync_missing_steps(gap, 2)
    assert gap["missing_steps"] == []
    from backend.exam_intake import classify_intake_result
    gap.update(outcome="partial", failed_question_ids=[101], failures=[{
        "question_id": 101, "reason_code": "required_analysis_incomplete",
        "missing_required_fields": ["types", "skills", "knowledge_points"],
    }])
    assert classify_intake_result(gap)["complete"]
    gap["failures"][0]["missing_required_fields"].append("evidence")
    assert not classify_intake_result(gap)["complete"]
    gap.update(failures=[], linked_count=1, unresolved_question_ids=[])
    sync._sync_missing_steps(gap, 2)
    assert gap["missing_steps"] == ["links"]
