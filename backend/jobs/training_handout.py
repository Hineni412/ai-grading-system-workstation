from __future__ import annotations

import json
import os
import sqlite3
import tempfile
import zipfile
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path

from backend.jobs.manager import JobContext, JobManager
from integration.data_generation import data_versions
from question_bank.database.schema import connect
from question_bank.exporters.paper_docx_exporter import SectionSpec, export_question_paper_docx
from question_bank.exporters.print_settings import PRINT_LAYOUT_VERSION
from question_bank.document_pipeline.legacy_exports import published_math_metadata
from question_bank.exporters.paper_pdf_exporter import export_question_paper_pdf, export_question_paper_pdf_batch
from question_bank.services.question_read_service import QuestionBankReadService
from question_bank.personalized_papers.latex_render import LatexRenderError
from question_bank.recommendation.personalized import (
    PersonalizedRecommendationModule,
    RecommendationRevisionConflict,
)


def _target_note(item: dict) -> str | None:
    name = str(item.get("primary_skill_name") or "").strip()
    if not name:
        return None
    label = str(item.get("primary_target_label") or "训练目标").strip() or "训练目标"
    prefix = f"{label}·"
    if name.startswith(prefix):
        name = name[len(prefix):]
    return f"{label}：{name}"


def recent_handout_exports(db_path: Path, *, days: int, as_of: datetime) -> tuple[tuple[str, int], ...]:
    """Find successfully exported revisions using the job store's local timestamps."""
    if days == 0 or not db_path.is_file():
        return ()
    now = as_of.astimezone().replace(tzinfo=None)
    since = now - timedelta(days=min(days, (now - datetime.min).days))
    revisions = set()
    with closing(sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True)) as connection:
        connection.execute("PRAGMA query_only = ON")
        if connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='jobs'").fetchone() is None:
            return ()
        for (payload_json,) in connection.execute("""
            SELECT payload_json FROM jobs
            WHERE job_type = 'personalized_handout_export' AND status = 'succeeded'
              AND julianday(COALESCE(NULLIF(finished_at, ''), created_at))
                  BETWEEN julianday(?) AND julianday(?)
              AND json_valid(payload_json)
            """, (since.isoformat(sep=" "), now.isoformat(sep=" "))):
            payload = json.loads(payload_json)
            if not isinstance(payload, dict):
                continue
            draft_id, revision = payload.get("draft_id"), payload.get("expected_revision")
            if isinstance(draft_id, str) and type(revision) is int and revision > 0:
                revisions.add((draft_id, revision))
    return tuple(sorted(revisions))


def checked_handout_draft(db_path: Path, draft_id: str,
                          expected_revision: int) -> dict:
    draft = PersonalizedRecommendationModule.read_saved_draft(db_path, draft_id)
    if draft["revision"] != expected_revision:
        raise RecommendationRevisionConflict(expected_revision, draft["revision"])
    if draft.get("config", {}).get("purpose", "training") != "handout":
        raise ValueError("请使用讲义草稿导出讲义。")
    personal_remediation = draft.get("config", {}).get("remediation_only") and draft.get("config", {}).get("paper_mode", "individual") == "individual"
    if not draft["students"] or not any(student["items"] for student in draft["students"]):
        raise ValueError("当前没有可导出的题目，请核对补弱依据与候选缺口。")
    if not personal_remediation and any(not student["items"] for student in draft["students"]):
        raise ValueError("讲义草稿含空卷，请调整规则后重新生成。")
    return draft


def submit_handout_export(db_path: Path, manager: JobManager,
                          draft_id: str, revision: int, fmt: str):
    checked_handout_draft(db_path, draft_id, revision)
    payload = {"draft_id": draft_id, "expected_revision": revision, "format": fmt}
    versions = data_versions(db_path)
    if versions is not None:
        payload.update(layout_version=PRINT_LAYOUT_VERSION, materials=versions.get("materials", 0),
                       materials_global=versions.get("materials_global", 0))
        existing = manager.store.find_latest_job_by_payload(
            job_type="personalized_handout_export", payload_equals=payload, statuses=("succeeded",),
        )
        if existing is not None and Path(str(existing.result.get("file_path") or "")).is_file():
            return existing
    return manager.submit("personalized_handout_export", payload)


def run_training_handout_export(*, context: JobContext, question_bank_db_path: Path,
                                data_root: Path, reports_dir: Path) -> dict[str, object]:
    draft_id = str(context.payload["draft_id"])
    revision = int(context.payload["expected_revision"])
    draft = checked_handout_draft(question_bank_db_path, draft_id, revision)
    shared = draft["config"].get("paper_mode") == "shared"
    students = draft["students"][:1] if shared else [student for student in draft["students"] if student["items"]]
    skipped = 0 if shared else len(draft["students"]) - len(students)
    output_root = Path(reports_dir) / "training_handouts"
    output_root.mkdir(parents=True, exist_ok=True)
    from contextlib import ExitStack as _StorageExitStack
    from pathlib import Path as _StoragePath
    from backend.files.storage_ledger import track_storage_files
    with _StorageExitStack() as _storage_lifecycle_56:
        with tempfile.TemporaryDirectory(dir=output_root, prefix=f".job-{context.job_id}-") as staging:
            _storage_lifecycle_56.enter_context(track_storage_files(_StoragePath(staging)))
            staging_root = Path(staging)
            fmt = str(context.payload.get("format") or "docx")
            paths = []
            pending = []
            pending_count = 0

            def write_batch():
                ids = list(dict.fromkeys(qid for paper in pending for qid in paper["question_ids"]))
                service = QuestionBankReadService(question_bank_db_path)
                questions = {q["id"]: q for start in range(0, len(ids), 500)
                             for q in service.get_questions_for_export(ids[start:start + 500])}
                if len(questions) != len(ids):
                    raise ValueError("草稿中的题目已不可用，请重新核对讲义。")
                metadata = {qid: published_math_metadata(qid, data_root=data_root,
                    question_text=q["question_text"], answer_text=q["answer_text"] or "",
                    source_file=q["source_file"], question_number=str(q["question_number"] or ""),
                    prefer_saved_answer=True)
                    for qid, q in questions.items()}
                for paper in pending:
                    paper["prepared_questions"] = [questions[qid] for qid in paper["question_ids"]]
                    paper["prepared_metadata"] = metadata
                context.raise_if_cancelled()
                if fmt == "pdf" and len(pending) > 1:
                    try:
                        paths.extend(export_question_paper_pdf_batch(question_bank_db_path, pending, staging_root,
                                     check_cancelled=context.raise_if_cancelled))
                    except LatexRenderError:
                        # Standalone pagination can succeed when a combined layout
                        # cannot. A failing student still prevents publication.
                        for paper in pending:
                            paths.append(single_pdf(paper))
                elif fmt == "pdf":
                    paths.append(single_pdf(pending[0]))
                else:
                    for paper in pending:
                        context.raise_if_cancelled()
                        paths.append(export_question_paper_docx(question_bank_db_path, **paper,
                                     keep_question_together=True))
                context.report(.9 * len(paths) / len(students), "handout_export", "正在生成讲义")
                pending.clear()

            def single_pdf(paper):
                context.raise_if_cancelled()
                try:
                    return export_question_paper_pdf(question_bank_db_path, **paper,
                                                     check_cancelled=context.raise_if_cancelled)
                except LatexRenderError as exc:
                    raise LatexRenderError(f"{paper['title']}：{exc}") from exc

            for index, student in enumerate(students, 1):
                context.raise_if_cancelled()
                # Each student gets a separate directory, so repeated names cannot overwrite a file.
                student_root = staging_root / str(index)
                student_root.mkdir()
                label = "小组" if shared else str(student.get("student_name") or student["student_id"])
                items = sorted(student["items"], key=lambda item: item["item_order"])
                ids = [int(item["question_id"]) for item in items]
                sections = []
                if any(item.get("knowledge_section") for item in items):
                    for item in items:
                        title = str((item.get("knowledge_section") or {}).get("title") or "未归入章节")
                        if not sections or sections[-1].title != title:
                            sections.append(SectionSpec(title=title, question_ids=[]))
                        sections[-1].question_ids.append(int(item["question_id"]))
                notes = {int(item["question_id"]): note
                         for item in items if (note := _target_note(item))}
                if pending and pending_count + len(ids) > 192:
                    write_batch()
                    pending_count = 0
                pending.append(dict(question_ids=ids, output_dir=student_root, title=f"{label} 讲义",
                                    sections=sections or None, include_student_fields=True, include_answer=True,
                                    include_choice_answer_table=False, answer_space_cap=6,
                                    question_notes=notes or None, strip_answer_echo=True))
                pending_count += len(ids)
            write_batch()
            if len(paths) == 1:
                staged = paths[0]
                filename = f"{staged.stem}-{context.job_id}{staged.suffix}"
                result_format = fmt
            else:
                filename = f"个性化讲义-{context.job_id}.zip"
                staged = staging_root / filename
                result_format = "zip"
                # Both file formats already compress their document streams.
                with zipfile.ZipFile(staged, "w", compression=zipfile.ZIP_STORED) as archive:
                    for index, path in enumerate(paths, 1):
                        archive.write(path, f"{index:03d}-{path.name}")
            # Sources/revision may change while Word files are rendering. Publish only the checked content.
            checked_handout_draft(question_bank_db_path, draft_id, revision)
            context.raise_if_cancelled()
            published = output_root / filename
            from backend.files.storage_ledger import track_storage_files
            with track_storage_files(staged, published):
                os.replace(staged, published)
    with connect(question_bank_db_path) as connection:
        connection.execute("BEGIN IMMEDIATE")
        connection.execute(
            "UPDATE personalized_recommendation_drafts SET handout_exported_at = datetime('now','localtime'), handout_export_format = ? WHERE draft_id = ?",
            (fmt, draft_id),
        )
        connection.commit()
    return {"file_path": str(published), "filename": filename,
            "format": result_format, "paper_count": len(students),
            "skipped_student_count": skipped,
            "question_count": sum(len(student["items"]) for student in students)}
