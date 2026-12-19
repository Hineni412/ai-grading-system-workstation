from __future__ import annotations

from collections.abc import Callable
from contextlib import ExitStack
import asyncio
import tempfile
from pathlib import Path

from question_bank.database.schema import connect
from question_bank.importers.batch_importer import (
    BatchImportResult,
    PaperImportFileResult,
    PaperMetadata,
    ScannedPaper,
    import_scanned_papers,
    infer_metadata_from_filename,
)
from question_bank.services.question_write_service import (
    QuestionBankWriteService,
    QuestionImportResource,
    QuestionImportUploadNotFound,
)

from .execution_locks import keyed_execution_locks
from .manager import JobContext

ImportRunner = Callable[..., BatchImportResult]


def _paired_material(paper, answer, root):
    """Use the exam editor's paired parser without creating a grading session."""
    from backend.config_workspace.sources import ConfigSourceService
    from question_bank.importers.paper_roles import contains_solutions, document_role, matching_stem
    if (paper.sha256 == answer.sha256
            or matching_stem(paper.filename) != matching_stem(answer.filename)
            or document_role(paper.source_path, Path(paper.filename).stem) != "paper"
            or contains_solutions(paper.source_path)
            or document_role(answer.source_path, Path(answer.filename).stem) != "answer"):
        raise ValueError("invalid companion")

    async def chunks():
        for item in (paper, answer):
            with item.source_path.open("rb") as stream:
                while chunk := stream.read(1024 * 1024):
                    yield chunk

    source = asyncio.run(ConfigSourceService(root).stage_and_parse(
        session_id=1, filename=paper.filename, chunks=chunks(),
        answer_filename=answer.filename, answer_size=answer.size))
    material = source.bank_source_material()
    if (not material or len(material) != len(source.private_blocks)
            or any(not entry.get("answer_blocks") for entry in material.values())
            or any(block.get("material_issues") or block.get("pdf_layout_issues")
                   or any("答案文件有题面未出现的题号" in reason for reason in block.get("parse_warnings", ()))
                   for block in source.private_blocks)):
        raise ValueError("incomplete companion")
    if answer.suffix == ".docx":
        # The Word blocks have already lost their source number. The exam
        # preview may still carry it in answer_html. Keep decimal answers intact.
        import re
        for number, entry in material.items():
            entry["answer_text"] = re.sub(
                rf"^\s*{re.escape(number)}\s*[.。、．](?!\d)\s*", "", entry["answer_text"], count=1)
    return material


def run_question_import_job(
    *,
    context: JobContext,
    question_bank_db_path: Path,
    data_root: Path,
    write_service: QuestionBankWriteService,
    importer: ImportRunner = import_scanned_papers,
    document_pipeline: object | None = None,
    source_answers: dict[str, dict] | None = None,
) -> dict[str, object]:
    request_id = str(context.payload.get("request_id") or "").strip().casefold()
    context.raise_if_cancelled()
    try:
        resource = write_service.load_import_resource(request_id)
    except QuestionImportUploadNotFound:
        raise ValueError("question import request is unavailable") from None
    database_identity = Path(question_bank_db_path).resolve(strict=False)
    lock_keys = [
        f"question-import:{database_identity}:{request_id}",
        f"question-import-content:{database_identity}:{resource.sha256}",
    ]
    with keyed_execution_locks(
        lock_keys,
        cancel_check=context.raise_if_cancelled,
    ):
        return _run_question_import_job_locked(
            context=context,
            question_bank_db_path=question_bank_db_path,
            data_root=data_root,
            write_service=write_service,
            importer=importer,
            document_pipeline=document_pipeline,
            source_answers=source_answers,
        )


def _run_question_import_job_locked(
    *,
    context: JobContext,
    question_bank_db_path: Path,
    data_root: Path,
    write_service: QuestionBankWriteService,
    importer: ImportRunner,
    document_pipeline: object | None = None,
    source_answers: dict[str, dict] | None = None,
) -> dict[str, object]:
    request_id = str(context.payload.get("request_id") or "").strip().casefold()
    context.raise_if_cancelled()
    context.report(0.05, "question_import", "正在读取试卷文件。")
    try:
        resource = write_service.load_import_resource(request_id)
    except QuestionImportUploadNotFound:
        raise ValueError("question import request is unavailable") from None

    context.raise_if_cancelled()
    context.report(0.15, "question_import", "正在导入题目记录。")
    metadata = _metadata_with_defaults(
        infer_metadata_from_filename(resource.filename),
        context.payload.get("paper_defaults"),
    )
    raw_overrides = context.payload.get("asset_overrides")
    asset_overrides = raw_overrides if isinstance(raw_overrides, list) else None
    raw_type_overrides = context.payload.get("type_overrides")
    type_overrides = (
        {
            str(number): str(question_type)
            for number, question_type in raw_type_overrides.items()
            if str(number).strip() and str(question_type).strip()
        }
        if isinstance(raw_type_overrides, dict)
        else None
    )
    raw_confirmed = context.payload.get("confirmed_duplicates")
    confirmed_duplicates = (
        {
            str(number): int(bank_id) if bank_id is not None else None
            for number, bank_id in raw_confirmed.items()
            if str(number).strip() and (bank_id is None or (str(bank_id).strip().isdigit() and int(bank_id) > 0))
        }
        if isinstance(raw_confirmed, dict)
        else None
    )
    importer_kwargs: dict[str, object] = {}
    if document_pipeline is not None:
        importer_kwargs["document_pipeline"] = document_pipeline
    if source_answers:
        importer_kwargs["source_answers"] = source_answers
    def perform():
        return importer(
            [
                ScannedPaper(
                    source_file=str(resource.source_path),
                    file_type=resource.suffix.lstrip("."),
                    metadata=metadata,
                    title=Path(resource.filename).stem,
                    as_paper=context.payload.get("as_paper") is True,
                )
            ],
            Path(question_bank_db_path),
            data_root=Path(data_root),
            asset_overrides=asset_overrides,
            type_overrides=type_overrides,
            confirmed_duplicates=confirmed_duplicates,
            **importer_kwargs,
        )
    paired = False
    companion = context.payload.get("answer_request_id")
    try:
        with ExitStack() as stack:
            if companion and not source_answers:
                context.report(0.18, "question_import", "正在与原卷逐题匹配配套答案。")
                try:
                    answer = write_service.load_import_resource(str(companion))
                    root = stack.enter_context(tempfile.TemporaryDirectory(prefix="bank-pair-"))
                    importer_kwargs["source_answers"] = _paired_material(resource, answer, Path(root))
                    paired = True
                except (OSError, ValueError, RuntimeError, QuestionImportUploadNotFound):
                    # Ambiguous answers must not prevent intake of the paper itself.
                    pass
            result = perform()
            if paired and all(x.status in {"failed", "no_questions"} for x in result.files):
                importer_kwargs.pop("source_answers")
                paired = False
                result = perform()
    except Exception:
        raise RuntimeError("question import failed") from None
    context.raise_if_cancelled()

    context.report(0.9, "question_import", "正在登记导入结果。")
    files = [_finish_file(item, resource, write_service) for item in result.files]
    if companion and files:
        files[0]["companion"] = "matched" if paired else "unmatched"
    trash_collisions = [item for item in result.files if item.status == "duplicate_in_trash"]
    imported_paper_ids = sorted({
        int(item.paper_id) for item in result.files
        if item.completed and item.paper_id is not None and int(item.paper_id) > 0
    })
    question_ids = _active_question_ids(Path(question_bank_db_path), imported_paper_ids)
    failed_count = sum(item.status in {"failed", "no_questions", "duplicate_in_trash"} for item in result.files)
    incomplete_count = sum(not item.completed for item in result.files)
    outcome = (
        "complete" if files and not incomplete_count
        else "partial" if imported_paper_ids else "failed"
    )
    detail = {
        "complete": "题目记录已导入。",
        "partial": "题目记录部分导入，仍有未完成项目。",
        "failed": "题目记录导入未完成。",
    }[outcome]
    if len(files) == 1:
        single_status = files[0]["status"]
        detail = {
            "duplicate": "已匹配题库中的试卷，跳过重复导入。",
            "needs_review": "试卷已入库，可随时对照原卷。",
            "needs_ocr": "试卷尚未入库，需先进行文字识别。",
            "no_questions": "未从文件中提取到题目。",
            "auxiliary": "已识别为辅助材料，未生成试题。",
        }.get(single_status, detail)
    context.report(1.0, "question_import", detail)
    public_result: dict[str, object] = {
        "request_id": resource.request_id,
        "outcome": outcome,
        "files": files,
        "imported_papers": int(result.imported_papers),
        "imported_paper_ids": imported_paper_ids,
        "question_count": len(question_ids),
        "failed_count": failed_count,
        "successful_question_ids": question_ids,
        "failed_question_ids": [],
        "failure_category": (
            "duplicate_in_trash"
            if trash_collisions
            else ("import" if failed_count else "")
        ),
        "retryable": any(item.status in {"needs_ocr", "failed"} for item in result.files),
        "exact_duplicate_count": int(result.exact_duplicate_count),
        "analysis_reused_count": int(result.analysis_reused_count),
        "exact_duplicates": [
            {
                "question_number": str(entry.get("question_number") or ""),
                "matched_question_id": int(entry.get("matched_question_id") or 0),
                "matched_paper_title": str(entry.get("matched_paper_title") or ""),
                "matched_question_number": str(entry.get("matched_question_number") or ""),
            }
            for entry in result.exact_duplicates
        ],
        "near_duplicate_hints": [
            {
                "question_number": str(hint.get("question_number") or ""),
                "matched_question_id": int(hint.get("matched_question_id") or 0),
                "matched_paper_title": str(hint.get("matched_paper_title") or ""),
                "matched_question_number": str(hint.get("matched_question_number") or ""),
                "question_id": int(hint.get("question_id") or 0) or None,
                "similarity": float(hint.get("similarity") or 0),
                "high": bool(hint.get("high")),
                "match_kind": str(hint.get("match_kind") or "suspected"),
                "requires_review": True,
                "reason": str(hint.get("reason") or "题面相似，需要核对"),
            }
            for hint in result.near_duplicate_hints
        ],
        "duplicate_papers": _duplicate_paper_summaries(
            Path(question_bank_db_path), result.files,
        ),
    }
    if trash_collisions:
        public_result.update(
            restore_required=True,
            restore_paper_id=trash_collisions[0].paper_id,
        )
    return public_result


def _finish_file(
    item: PaperImportFileResult,
    resource: QuestionImportResource,
    write_service: QuestionBankWriteService,
) -> dict[str, object]:
    if item.completed and item.status != "auxiliary":
        write_service.release_import_upload(resource, archived_source=item.source_file)
    return {
        "filename": resource.filename,
        "status": item.status,
        "paper_id": item.paper_id,
        "question_count": item.question_count,
        "answer_match_count": item.answer_match_count,
        "questions_needing_review": item.questions_needing_review,
        "review_reasons": list(item.review_reasons),
        "message": item.message,
    }


def _duplicate_paper_summaries(db_path: Path, files: list[object]) -> list[dict[str, object]]:
    paper_ids = sorted(
        {
            int(item.paper_id)
            for item in files
            if getattr(item, "status", None) == "duplicate"
            and getattr(item, "paper_id", None) is not None
            and int(item.paper_id) > 0
        }
    )
    if not paper_ids or not db_path.exists():
        return []
    placeholders = ",".join("?" for _ in paper_ids)
    with connect(db_path) as conn:
        rows = conn.execute(
            f"SELECT id, title FROM papers WHERE id IN ({placeholders})",
            paper_ids,
        ).fetchall()
    titles = {int(row["id"]): str(row["title"] or "") for row in rows}
    return [
        {"paper_id": paper_id, "title": titles.get(paper_id, "")}
        for paper_id in paper_ids
    ]


def _active_question_ids(db_path: Path, paper_ids: list[int]) -> list[int]:
    if not paper_ids or not db_path.exists():
        return []
    placeholders = ",".join("?" for _ in paper_ids)
    with connect(db_path) as conn:
        rows = conn.execute(
            f"""
            SELECT id FROM questions
            WHERE COALESCE(is_deleted, 0) = 0 AND paper_id IN ({placeholders})
            UNION
            SELECT q.id FROM paper_question_occurrences occ
            JOIN questions q ON q.id = occ.question_id
            WHERE COALESCE(q.is_deleted, 0) = 0 AND occ.paper_id IN ({placeholders})
            ORDER BY id
            """, [*paper_ids, *paper_ids],
        ).fetchall()
    return [int(row["id"]) for row in rows]


def _metadata_with_defaults(
    inferred: PaperMetadata,
    raw_defaults: object,
) -> PaperMetadata:
    defaults = raw_defaults if isinstance(raw_defaults, dict) else {}

    def fallback(field: str) -> str | None:
        value = str(defaults.get(field) or "").strip()
        return value or None

    return PaperMetadata(
        year=inferred.year or fallback("year"),
        province=inferred.province or fallback("province"),
        city=inferred.city or fallback("city"),
        district=inferred.district or fallback("district"),
        exam_type=inferred.exam_type or fallback("exam_type"),
        grade=inferred.grade or fallback("grade"),
        semester=inferred.semester or fallback("semester"),
        textbook_version=(
            inferred.textbook_version or fallback("textbook_version")
        ),
    )
