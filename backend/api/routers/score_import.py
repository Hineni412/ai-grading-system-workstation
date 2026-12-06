"""智学网成绩导入接口：上传 Excel、预览计划、确认写入。

导入考试（kind == "zhixue_import"）没有扫描批改环节：成绩在这里以
教师最终分的形式写入冻结批次上下文。同一批计划逻辑由
``build_import_plan`` 在 preview 与 confirm 中重算，靠 preview_revision
发现输入或评分结构变化。
"""

from __future__ import annotations

import hashlib
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from fastapi import APIRouter, Depends, Request, Query, Path as ApiPath
from fastapi.responses import FileResponse
from starlette.concurrency import run_in_threadpool

from backend.api.app import ApiError, ErrorResponse
from backend.api.dependencies import (
    get_data_root,
    get_grading_db,
    get_job_manager,
    get_templates_dir,
    get_upload_config_dir,
)
from backend.api.routers.sessions import _require_active_session
from backend.api.schemas.score_import import (
    ScoreImportConfirmRequest,
    ScoreImportPlanRequest,
    ImportCardMapping, ImportCardMappings, ImportDiagnosisRecovery, ImportDiagnosisStart,
)
from backend.config_workspace.publish import ConfigRevisionConflict
from backend.config_workspace.editor import ConfigEditorValidationError
from backend.jobs.manager import JobManager
from backend.jobs.store import ConfigSessionBusyError
from backend.repositories.access import GradingRepositoryAccess
from backend.repositories.sessions import SessionDeletionActiveWork
from backend.score_import.context import (
    KIND_ZHIXUE_IMPORT,
    _atomic_write_json,
    list_upload_metas,
    read_import_context,
    read_receipt,
    session_kind,
    session_exam_date,
    upload_meta_path,
    upload_path,
)
from backend.score_import.parsing import parse_upload, sheet_inventory
from backend.score_import.planning import build_import_plan
from backend.score_import.writer import ScoreImportWriteError, confirm_import
from backend.score_import.diagnosis_repository import ImportDiagnosisRepository, DiagnosisConflict
from backend.score_import.diagnosis import load_exam, diagnosis_plan, recover_diagnosis

router = APIRouter(prefix="/api", tags=["score-import"])
MAX_CARD_UPLOAD_BYTES = 200 * 1024 * 1024


@router.get('/sessions/{session_id}/score-import/cards')
def list_import_cards(session_id: int, db=Depends(get_grading_db), templates_dir=Depends(get_templates_dir),
                      student_id: int | None = None):
    from backend.score_import.cards import iter_filename_metadata
    _require_import_session(db, templates_dir, session_id)
    pages = ImportDiagnosisRepository(db.db_path).pages(session_id, student_id)
    roster = db.students.list_students()
    for page, metadata in zip(pages, iter_filename_metadata(pages, roster), strict=True):
        page['image_url'] = f"/api/sessions/{session_id}/score-import/cards/{page['id']}/image"
        page.update(metadata)
    return {'items': pages}


@router.post('/sessions/{session_id}/score-import/cards')
async def upload_import_cards(session_id: int, request: Request, db=Depends(get_grading_db),
                              templates_dir=Depends(get_templates_dir), data_root=Depends(get_data_root)):
    from backend.config_workspace.sources import decode_upload_filename
    from backend.files.session_cleanup import session_lifecycle_guard
    from backend.score_import.cards import attach_cards
    _require_import_session(db, templates_dir, session_id)
    filename = decode_upload_filename(request.headers.get('x-upload-filename'))
    if Path(filename).suffix.lower() not in {'.pdf', '.png', '.jpg', '.jpeg', '.tif', '.tiff', '.bmp', '.webp'}:
        raise ApiError(422, 'invalid_card_file', '请上传答题卡图片或扫描 PDF')
    try:
        declared = int(request.headers.get('content-length') or 0)
    except ValueError:
        declared = 0
    if declared > MAX_CARD_UPLOAD_BYTES:
        raise ApiError(413, 'card_too_large', '单个答题卡文件不能超过 200 MiB')

    def save_cards(content: Path) -> None:
        with session_lifecycle_guard(session_id):
            _require_import_session(db, templates_dir, session_id)
            attach_cards(db.db_path, data_root, session_id, filename, content)

    try:
        with TemporaryDirectory(prefix='import-card-upload-') as raw:
            content = Path(raw) / 'upload'
            with content.open('xb') as destination:
                received = 0
                async for chunk in request.stream():
                    received += len(chunk)
                    if received > MAX_CARD_UPLOAD_BYTES:
                        raise ApiError(413, 'card_too_large', '单个答题卡文件不能超过 200 MiB')
                    destination.write(chunk)
            await run_in_threadpool(save_cards, content)
    except (ValueError, OSError) as exc:
        raise ApiError(422, 'invalid_card_file', str(exc)) from exc
    return list_import_cards(session_id, db, templates_dir)


@router.get('/sessions/{session_id}/score-import/cards/{page_id}/image')
def import_card_image(session_id: int, page_id: int, db=Depends(get_grading_db),
                      templates_dir=Depends(get_templates_dir), data_root=Depends(get_data_root)):
    _require_import_session(db, templates_dir, session_id)
    page = ImportDiagnosisRepository(db.db_path).page(session_id, page_id)
    if page is None:
        raise ApiError(404, 'card_not_found', '原卷页面不存在')
    from backend.file_access import MEDIA_TYPES
    from backend.files.page_archive import resolve_archived_page_path
    image_path = resolve_archived_page_path(Path(data_root), page['image_path'])
    if not image_path.is_file():
        raise ApiError(410, 'original_unavailable', '原卷已清理或文件不存在，诊断记录仍保留')
    media_type = MEDIA_TYPES.get(image_path.suffix.lower())
    if media_type is None:
        raise ApiError(410, 'original_unavailable', '原卷文件类型不受支持，诊断记录仍保留')
    return FileResponse(image_path, media_type=media_type)


@router.post('/sessions/{session_id}/score-import/cards/{page_id}/proposal')
def propose_import_card(session_id: int, page_id: int, db=Depends(get_grading_db), templates_dir=Depends(get_templates_dir),
                        data_root=Depends(get_data_root), upload_config_dir=Depends(get_upload_config_dir),
                        reuse_layout: bool = True):
    from backend.score_import.cards import propose_page
    _require_import_session(db, templates_dir, session_id)
    repository = ImportDiagnosisRepository(db.db_path)
    page = repository.page(session_id, page_id)
    if page is None:
        raise ApiError(404, 'card_not_found', '原卷页面不存在')
    rubric, _, _ = load_exam(db, session_id, data_root, upload_config_dir)
    try:
        return propose_page(page, rubric, db.students.list_students(), data_root,
                            layouts=repository.pages(session_id) if reuse_layout else (),
                            keep_regions=reuse_layout)
    except (ValueError, OSError, ImportError) as exc:
        raise ApiError(422, 'card_recognition_failed', str(exc)) from exc


@router.put('/sessions/{session_id}/score-import/cards/{page_id}')
def map_import_card(session_id: int, page_id: int, request: ImportCardMapping, db=Depends(get_grading_db),
                    templates_dir=Depends(get_templates_dir), data_root=Depends(get_data_root),
                    upload_config_dir=Depends(get_upload_config_dir)):
    from backend.score_import.cards import validate_regions
    _require_import_session(db, templates_dir, session_id)
    repository = ImportDiagnosisRepository(db.db_path)
    page = repository.page(session_id, page_id)
    if page is None:
        raise ApiError(404, 'card_not_found', '原卷页面不存在')
    rubric, _, _ = load_exam(db, session_id, data_root, upload_config_dir)
    try:
        if request.student_id is not None and request.student_id not in {s['id'] for s in db.students.list_students()}:
            raise ValueError('学生不在当前名单中')
        regions = [r.model_dump() for r in request.regions]
        validate_regions(regions, page, {q['question_id'] for q in rubric.get('questions', [])})
        repository.update_page(session_id, page_id, request.revision, request.student_id, regions)
    except DiagnosisConflict as exc:
        raise ApiError(409, 'diagnosis_stale', str(exc)) from exc
    except ValueError as exc:
        raise ApiError(422, 'invalid_card_mapping', str(exc)) from exc
    return list_import_cards(session_id, db, templates_dir)


@router.put('/sessions/{session_id}/score-import/card-mappings')
def map_import_cards(session_id: int, request: ImportCardMappings, db=Depends(get_grading_db),
                     templates_dir=Depends(get_templates_dir), data_root=Depends(get_data_root),
                     upload_config_dir=Depends(get_upload_config_dir)):
    from backend.score_import.cards import validate_regions
    _require_import_session(db, templates_dir, session_id)
    repository = ImportDiagnosisRepository(db.db_path)
    pages = {p['id']: p for p in repository.pages(session_id)}
    rubric, _, _ = load_exam(db, session_id, data_root, upload_config_dir)
    question_ids = {q['question_id'] for q in rubric.get('questions', [])}
    students = {s['id'] for s in db.students.list_students()}
    mappings = [item.model_dump() for item in request.items]
    try:
        for item in mappings:
            page = pages.get(item['page_id'])
            if page is None:
                raise ValueError('原卷页面不存在')
            if item['student_id'] is not None and item['student_id'] not in students:
                raise ValueError('学生不在当前名单中')
            validate_regions(item['regions'], page, question_ids)
        repository.update_pages(session_id, mappings)
    except DiagnosisConflict as exc:
        raise ApiError(409, 'diagnosis_stale', str(exc)) from exc
    except ValueError as exc:
        raise ApiError(422, 'invalid_card_mapping', str(exc)) from exc
    return list_import_cards(session_id, db, templates_dir)


@router.post('/sessions/{session_id}/score-import/diagnosis/preview')
def preview_import_diagnosis(session_id: int, request: ImportDiagnosisStart, db=Depends(get_grading_db),
                            templates_dir=Depends(get_templates_dir), data_root=Depends(get_data_root),
                            upload_config_dir=Depends(get_upload_config_dir)):
    _require_import_session(db, templates_dir, session_id)
    plan = diagnosis_plan(db, session_id, data_root, upload_config_dir, request.student_ids, request.retry_items)
    return {k: v for k, v in plan.items() if k != 'tasks'}


@router.post('/sessions/{session_id}/score-import/diagnosis/start')
def start_import_diagnosis(session_id: int, request: ImportDiagnosisStart, db=Depends(get_grading_db),
                          templates_dir=Depends(get_templates_dir), manager=Depends(get_job_manager)):
    from backend.jobs.manager import ActiveJobExistsError
    _require_import_session(db, templates_dir, session_id)
    if not request.confirmed or not request.fingerprint or request.request_limit <= 0:
        raise ApiError(422, 'diagnosis_authorization_required', '请先预览并确认本次原卷诊断请求数量')
    try:
        job = manager.submit_unique_active('import_diagnosis', {'session_id': session_id, **request.model_dump()})
    except ActiveJobExistsError as exc:
        raise ApiError(409, 'diagnosis_running', '本场作答诊断正在运行，请查看已有任务') from exc
    return {'job_id': job.id}


@router.post('/sessions/{session_id}/score-import/diagnosis/recover')
def recover_import_diagnosis(session_id: int, request: ImportDiagnosisRecovery, db=Depends(get_grading_db),
                             templates_dir=Depends(get_templates_dir), data_root=Depends(get_data_root),
                             upload_config_dir=Depends(get_upload_config_dir)):
    _require_import_session(db, templates_dir, session_id)
    try:
        return recover_diagnosis(db, session_id, data_root, upload_config_dir, **request.model_dump())
    except DiagnosisConflict as exc:
        raise ApiError(409, 'diagnosis_stale', str(exc)) from exc
    except ValueError as exc:
        raise ApiError(422, 'diagnosis_return_unavailable', str(exc)) from exc
    except OSError as exc:
        raise ApiError(422, 'diagnosis_source_unavailable', '无法读取本场诊断依据，请检查考试配置。') from exc


@router.get('/sessions/{session_id}/score-import/diagnoses')
def list_import_diagnoses(session_id: int, student_id: int | None = None, pending_only: bool = False,
                         limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0),
                         db=Depends(get_grading_db), templates_dir=Depends(get_templates_dir)):
    _require_import_session(db, templates_dir, session_id)
    return ImportDiagnosisRepository(db.db_path).list(session_id, student_id=student_id,
        pending_only=pending_only, limit=limit, offset=offset)

MAX_IMPORT_UPLOAD_BYTES = 50 * 1024 * 1024

SCORE_IMPORT_ERROR_RESPONSES = {
    404: {"model": ErrorResponse, "description": "Session or upload not found"},
    409: {"model": ErrorResponse, "description": "Import conflicts with current session state"},
    413: {"model": ErrorResponse, "description": "Upload too large"},
    422: {"model": ErrorResponse, "description": "Import input invalid or blocked"},
}


def reject_if_import_session(templates_dir: Path, session_id: int) -> None:
    """Shared guard: import-kind sessions have no scan/grading steps."""
    if session_kind(Path(templates_dir), int(session_id)) == KIND_ZHIXUE_IMPORT:
        raise ApiError(
            422,
            "session_kind_import",
            "这是已有考试成绩导入考试，请在导入成绩页上传成绩表和答题卡。",
            {"session_id": int(session_id)},
        )


def require_import_config_editable(
    db: GradingRepositoryAccess,
    templates_dir: Path,
    session_id: int,
) -> None:
    """Imported results freeze the scoring structure until re-import."""
    if session_kind(Path(templates_dir), int(session_id)) != KIND_ZHIXUE_IMPORT:
        return
    if db.results.get_session_results(int(session_id)):
        raise ApiError(
            422,
            "score_import_structure_locked",
            "已导入成绩，修改评分结构请重新导入。",
            {"session_id": int(session_id)},
        )


def _require_import_session(
    db: GradingRepositoryAccess,
    templates_dir: Path,
    session_id: int,
) -> dict[str, Any]:
    session = _require_active_session(db.sessions, session_id)
    if session_kind(templates_dir, int(session_id)) != KIND_ZHIXUE_IMPORT:
        raise ApiError(
            422,
            "session_kind_not_import",
            "这不是智学网成绩导入考试。",
            {"session_id": int(session_id)},
        )
    return session


def _has_results(db: GradingRepositoryAccess, session_id: int) -> bool:
    return bool(db.results.get_session_results(int(session_id)))


@router.get(
    "/sessions/{session_id}/score-import",
    responses=SCORE_IMPORT_ERROR_RESPONSES,
)
def get_score_import_state(
    session_id: int,
    db: GradingRepositoryAccess = Depends(get_grading_db),
    templates_dir: Path = Depends(get_templates_dir),
    data_root: Path = Depends(get_data_root),
) -> dict[str, Any]:
    _require_active_session(db.sessions, session_id)
    return {
        "kind": session_kind(templates_dir, int(session_id)),
        "exam_date": session_exam_date(templates_dir, int(session_id)),
        "uploads": list_upload_metas(data_root, int(session_id)),
        "receipt": read_receipt(data_root, int(session_id)),
        "has_results": _has_results(db, session_id),
    }


@router.post(
    "/sessions/{session_id}/score-import/uploads",
    status_code=201,
    responses=SCORE_IMPORT_ERROR_RESPONSES,
)
async def upload_score_import_file(
    session_id: int,
    request: Request,
    db: GradingRepositoryAccess = Depends(get_grading_db),
    templates_dir: Path = Depends(get_templates_dir),
    data_root: Path = Depends(get_data_root),
) -> dict[str, Any]:
    """Stream one .xlsx per request (same convention as scan/config uploads)."""
    _require_import_session(db, templates_dir, session_id)
    from backend.config_workspace.sources import decode_upload_filename

    filename = decode_upload_filename(request.headers.get("x-upload-filename"))
    if Path(str(filename)).suffix.lower() not in {".xlsx", ".xls", ".csv"}:
        raise ApiError(
            422,
            "score_import_invalid_upload",
            "请上传 .xlsx、.xls 或 .csv 成绩表。",
        )
    try:
        declared = int(request.headers.get("content-length") or 0)
    except ValueError:
        declared = 0
    if declared > MAX_IMPORT_UPLOAD_BYTES:
        raise ApiError(413, "score_import_upload_too_large", "导入文件过大。")
    body = bytearray()
    async for chunk in request.stream():
        body.extend(chunk)
        if len(body) > MAX_IMPORT_UPLOAD_BYTES:
            raise ApiError(413, "score_import_upload_too_large", "导入文件过大。")
    if not body:
        raise ApiError(422, "score_import_invalid_upload", "上传内容为空。")
    upload_id = hashlib.sha256(bytes(body)).hexdigest()
    path = upload_path(data_root, int(session_id), upload_id)
    existing = None
    if path.exists():
        from backend.score_import.context import read_upload_meta

        existing = read_upload_meta(data_root, int(session_id), upload_id)
    if existing is not None:
        return existing
    path.parent.mkdir(parents=True, exist_ok=True)
    from backend.files.storage_ledger import track_storage_files
    with track_storage_files(path):
        path.write_bytes(bytes(body))
    try:
        parsed = parse_upload(upload_id, str(filename), path)
    except Exception as exc:
        from backend.files.storage_ledger import track_storage_files
        with track_storage_files(path):
            path.unlink(missing_ok=True)
        raise ApiError(
            422,
            "score_import_invalid_upload",
            f"Excel 文件无法解析：{exc}",
        ) from exc
    meta = {
        "upload_id": upload_id,
        "filename": str(filename),
        "uploaded_at": datetime.now().isoformat(timespec="seconds"),
        "sheets": sheet_inventory(parsed.sheets),
    }
    _atomic_write_json(
        upload_meta_path(data_root, int(session_id), upload_id),
        meta,
    )
    return meta


@router.delete("/sessions/{session_id}/score-import/uploads/{upload_id}", responses=SCORE_IMPORT_ERROR_RESPONSES)
def delete_score_import_file(
    session_id: int,
    upload_id: str = ApiPath(pattern=r"^[0-9a-f]{64}$"),
    db: GradingRepositoryAccess = Depends(get_grading_db),
    templates_dir: Path = Depends(get_templates_dir),
    data_root: Path = Depends(get_data_root),
) -> dict[str, Any]:
    _require_import_session(db, templates_dir, session_id)
    receipt = read_receipt(data_root, session_id)
    if upload_id in (receipt or {}).get("upload_ids", []):
        raise ApiError(409, "score_import_upload_in_use", "此文件是已导入成绩的来源，请保留。可取消勾选，使其不参与本次预览。")
    from backend.files.storage_ledger import track_storage_paths
    source_path = upload_path(data_root, session_id, upload_id)
    meta_path = upload_meta_path(data_root, session_id, upload_id)
    with track_storage_paths(data_root, source_path, meta_path):
        source_path.unlink(missing_ok=True)
        meta_path.unlink(missing_ok=True)
    return {"deleted": True}


def _load_uploads(
    data_root: Path,
    session_id: int,
    upload_ids: list[str],
    sheet_mappings: dict[str, Any] | None = None,
) -> list[Any]:
    uploads = []
    for upload_id in upload_ids:
        path = upload_path(data_root, int(session_id), upload_id)
        if not path.exists():
            raise ApiError(
                404,
                "score_import_upload_not_found",
                f"导入文件 {upload_id[:12]}… 不存在，请重新上传。",
                {"upload_id": upload_id},
            )
        meta = None
        from backend.score_import.context import read_upload_meta

        meta = read_upload_meta(data_root, int(session_id), upload_id)
        filename = str((meta or {}).get("filename") or f"{upload_id[:12]}.xlsx")
        try:
            uploads.append(parse_upload(upload_id, filename, path, (sheet_mappings or {}).get(upload_id)))
        except Exception as exc:
            raise ApiError(
                422,
                "score_import_invalid_upload",
                f"导入文件「{filename}」无法解析：{exc}",
            ) from exc
    return uploads


def _build_plan_or_raise(
    *,
    db: GradingRepositoryAccess,
    data_root: Path,
    session_id: int,
    params: dict[str, Any],
) -> dict[str, Any]:
    if not params["upload_ids"]:
        raise ApiError(
            422,
            "score_import_no_uploads",
            "请先上传智学网成绩 Excel。",
        )
    uploads = _load_uploads(data_root, int(session_id), params["upload_ids"], params.get("sheet_mappings"))
    try:
        plan = build_import_plan(
            session_id=int(session_id),
            db=db,
            data_root=data_root,
            uploads=uploads,
            raw_params=params,
        )
        plan["sheets"] = {u.upload_id: [
            {key: value for key, value in sheet.items() if key != "preview_rows"}
            for sheet in sheet_inventory(u.sheets)
        ] for u in uploads}
        return plan
    except FileNotFoundError as exc:
        raise ApiError(
            409,
            "score_import_config_not_ready",
            "评分依据尚未配置，请先完成「本场赋分」。",
        ) from exc


def _public_plan(plan: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in plan.items() if not key.startswith("_")}


@router.post(
    "/sessions/{session_id}/score-import/preview",
    responses=SCORE_IMPORT_ERROR_RESPONSES,
)
def preview_score_import(
    session_id: int,
    request: ScoreImportPlanRequest,
    db: GradingRepositoryAccess = Depends(get_grading_db),
    templates_dir: Path = Depends(get_templates_dir),
    data_root: Path = Depends(get_data_root),
) -> dict[str, Any]:
    _require_import_session(db, templates_dir, session_id)
    plan = _build_plan_or_raise(
        db=db,
        data_root=data_root,
        session_id=session_id,
        params=request.model_dump(),
    )
    return _public_plan(plan)


@router.post(
    "/sessions/{session_id}/score-import/confirm",
    responses=SCORE_IMPORT_ERROR_RESPONSES,
)
def confirm_score_import(
    session_id: int,
    request: ScoreImportConfirmRequest,
    db: GradingRepositoryAccess = Depends(get_grading_db),
    manager: JobManager = Depends(get_job_manager),
    templates_dir: Path = Depends(get_templates_dir),
    upload_config_dir: Path = Depends(get_upload_config_dir),
    data_root: Path = Depends(get_data_root),
) -> dict[str, Any]:
    _require_import_session(db, templates_dir, session_id)
    params = request.model_dump()
    plan = _build_plan_or_raise(
        db=db,
        data_root=data_root,
        session_id=session_id,
        params=params,
    )
    if str(plan["preview_revision"]) != str(request.preview_revision):
        raise ApiError(
            409,
            "score_import_preview_stale",
            "导入预览已过期（文件或评分结构有变化），请重新预览后再确认。",
        )
    try:
        result = confirm_import(
            db=db,
            job_store=manager.store,
            upload_config_dir=upload_config_dir,
            templates_dir=templates_dir,
            data_root=data_root,
            session_id=int(session_id),
            plan=plan,
            params=params,
            roster=db.students.list_students(),
            replace_existing=bool(request.replace_existing),
        )
    except ConfigSessionBusyError as exc:
        raise ApiError(
            409,
            "config_generation_in_progress",
            "这场考试还有进行中的配置或批改任务，结束后再导入。",
        ) from exc
    except SessionDeletionActiveWork as exc:
        raise ApiError(
            409,
            "score_import_active_work",
            "这场考试还有进行中的任务，结束后再导入。",
        ) from exc
    except ConfigRevisionConflict as exc:
        raise ApiError(
            409,
            "config_revision_conflict",
            "评分依据在导入期间被修改，请重新预览。",
        ) from exc
    except ConfigEditorValidationError as exc:
        raise ApiError(
            422,
            "invalid_config_editor",
            "合并小问后的评分结构未通过校验。",
            {"issues": [dict(issue) for issue in exc.issues]},
        ) from exc
    except ScoreImportWriteError as exc:
        raise ApiError(422, "score_import_rejected", str(exc)) from exc
    except ValueError as exc:
        raise ApiError(
            422,
            "score_import_rejected",
            f"导入写入校验未通过：{exc}",
        ) from exc
    return {"status": "imported", **result}
