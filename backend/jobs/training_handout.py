from __future__ import annotations

import os
import tempfile
import zipfile
from pathlib import Path

from backend.jobs.manager import JobContext
from question_bank.database.schema import connect
from question_bank.exporters.paper_docx_exporter import SectionSpec, export_question_paper_docx
from question_bank.exporters.paper_pdf_exporter import export_question_paper_pdf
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


def checked_handout_draft(module: PersonalizedRecommendationModule, draft_id: str,
                          expected_revision: int) -> dict:
    draft = module.ensure_current(draft_id)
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


def run_training_handout_export(*, context: JobContext, question_bank_db_path: Path,
                                data_root: Path, reports_dir: Path) -> dict[str, object]:
    module = PersonalizedRecommendationModule(db_path=question_bank_db_path, data_root=data_root)
    draft_id = str(context.payload["draft_id"])
    revision = int(context.payload["expected_revision"])
    draft = checked_handout_draft(module, draft_id, revision)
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
            export_paper = export_question_paper_pdf if fmt == "pdf" else export_question_paper_docx
            paths = []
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
                common = dict(grouped_by_type=False, sections=sections or None,
                              include_choice_answer_table=False, answer_space_cap=6,
                              question_notes=notes or None, strip_answer_echo=True)
                if fmt != "pdf":
                    common["keep_question_together"] = True
                try:
                    paths.append(export_paper(question_bank_db_path, ids, student_root,
                        title=f"{label} 讲义", include_answer=True, **common))
                except LatexRenderError as exc:
                    raise LatexRenderError(f"{label} 讲义：{exc}") from exc
                context.report(.9 * index / len(students), "handout_export", "正在生成讲义")
            if len(paths) == 1:
                staged = paths[0]
                filename = f"{staged.stem}-{context.job_id}{staged.suffix}"
                result_format = fmt
            else:
                filename = f"个性化讲义-{context.job_id}.zip"
                staged = staging_root / filename
                result_format = "zip"
                with zipfile.ZipFile(staged, "w", compression=zipfile.ZIP_DEFLATED) as archive:
                    for index, path in enumerate(paths, 1):
                        archive.write(path, f"{index:03d}-{path.name}")
            # Sources/revision may change while Word files are rendering. Publish only the checked content.
            checked_handout_draft(module, draft_id, revision)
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
