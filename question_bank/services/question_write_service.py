from __future__ import annotations

import hashlib
import json
from question_bank.stored_json import load_stored_json
import logging
import ntpath
import os
import re
import shutil
import sqlite3
import tempfile
import threading
import time
import uuid
from collections.abc import AsyncIterable, Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from contextlib import AbstractContextManager, closing
from contextvars import ContextVar
from datetime import datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

import anyio

from question_bank.atomic_files import replace_with_retry
from question_bank.current_knowledge import CurrentKnowledgeResolver
from question_bank.database.schema import connect, initialize_database
from backend.files.storage_housekeeping import ReclaimPass, schedule_storage_reclaim
from backend.files.storage_ledger import track_storage_paths
from question_bank.models.question import (
    ALLOWED_TAG_TYPES,
    QuestionCreate,
    TagCreate,
)
from question_bank.models.tag_schema import MAX_TAG_LENGTH, TagAnalysis
from question_bank.parsers.type_detector import ESSAY_SUBTYPE_TAG, ESSAY_SUBTYPES, QUESTION_TYPES
from question_bank.services.question_progress import PROGRESS_FLOOR_TAG, RELEASED, save_progress_floor_tag, volume_ids
from question_bank.services.question_revision import question_revision
from question_bank.services.rich_content_service import save_question_rich_content
from question_bank.services.stem_printing import prepare_stem_for_import
from question_bank.solution_evidence.knowledge_links import (
    load_point_links,
    resolve_anchor_keys,
    parent_target_batch,
)
from question_bank.solution_evidence.link_storage import insert_own_links
from question_bank.solution_evidence.part_assessments import LEGACY_ESSAY_TYPES
from question_bank.taxonomy.curriculum_catalog import load_curriculum_catalog

if TYPE_CHECKING:
    from question_bank.taxonomy.governance import TaxonomyGovernance
    from question_bank.training_criteria.analysis import QuestionAnalysisInput


LOGGER = logging.getLogger(__name__)
_IMPORT_UPLOAD_RETENTION = timedelta(days=30)
_DEFERRED_OWNERSHIP: ContextVar[tuple | None] = ContextVar('question_ownership_write_batch', default=None)
_REQUEST_LOCKS_GUARD = threading.Lock()
_REQUEST_LOCKS: dict[str, threading.Lock] = {}
# 八上重打方案：模型输出只剩这些整题维度。知识点、章与小节归属全部由
# 判定点关联派生；error_type、学生层次、教学阶段、canonical_knowledge_id
# 等旧维度不再写入，重打时按下方 _RETIRED_ANALYSIS_TAG_TYPES 清理。
_TAG_ANALYSIS_MAP = {
    "method_tags": "method",
    "thought_tags": "thought",
    "ability_tags": "ability",
    "math_model_tags": "model",
    "special_type_tags": "special_type",
}
# 重打时一并清除的停用维度（仅限 ai/taxonomy 等非手工来源）。
_RETIRED_ANALYSIS_TAG_TYPES = (
    "knowledge_point",
    "exam_scope",
    "curriculum_section",
    "error_type",
    "canonical_knowledge_id",
    "student_level",
    "teaching_stage",
    "sub_skill",
    "measured_skill_name",
    "supporting_skill_name",
)
# 历史自动来源：重打时与 ai/taxonomy 一起覆盖，保证全库口径统一。
_NON_MANUAL_TAG_SOURCES = (
    "ai",
    "taxonomy",
    "question_type_migration",
    "question_type_suggestion",
    "type_detector",
)
_TAG_STATUS_TYPE = "tag_status"
_DERIVED_PENDING_STATUS = "derived_pending"
_ANSWERED_AI_CONFIDENCE = 0.8
_ANSWERLESS_AI_CONFIDENCE = 0.55
_PAPER_DELETE_ASSET_SUBDIRS = (
    "question_bank/raw_papers",
    "question_bank/extracted_images",
    "question_bank/previews",
    "question_bank/rich_content",
    "question_bank/document_pages",
    "question_bank/cache/latex",
)


@dataclass(frozen=True)
class ConfirmedQuestionTag:
    tag_type: str
    tag_value: str
    confidence: float | None = None


@dataclass(frozen=True)
class QuestionWriteResult:
    question_id: int
    revision: str
    deleted: bool
    tags: tuple[ConfirmedQuestionTag, ...]


@dataclass(frozen=True)
class PaperMetadataUpdate:
    title: str
    year: str | None = None
    province: str | None = None
    city: str | None = None
    district: str | None = None
    exam_type: str | None = None
    grade: str | None = None
    semester: str | None = None
    folder_name: str | None = None
    textbook_version: str | None = None


@dataclass(frozen=True)
class PaperMetadataWriteResult:
    id: int
    title: str
    year: str | None
    province: str | None
    city: str | None
    district: str | None
    exam_type: str | None
    grade: str | None
    semester: str | None
    folder_name: str | None
    textbook_version: str | None
    updated_at: str
    display_only: bool = False


@dataclass(frozen=True)
class PaperStateWriteResult:
    id: int
    deleted: bool
    import_status: str
    updated_at: str
    affected_question_count: int


@dataclass(frozen=True)
class PaperPermanentDeleteSelection:
    id: int
    expected_updated_at: str


@dataclass(frozen=True)
class PaperPermanentDeleteImpact:
    paper_count: int
    question_count: int
    retained_shared_question_count: int
    permanent_delete_phrase: str


@dataclass(frozen=True)
class PaperPermanentDeleteResult:
    deleted_paper_ids: tuple[int, ...]
    deleted_question_count: int
    deleted_tag_count: int
    deleted_analysis_record_count: int
    removed_training_link_count: int
    removed_knowledge_graph_link_count: int
    deleted_file_count: int
    skipped_shared_file_count: int
    storage_cleanup_pending: bool
    post_delete_updates_pending: bool


@dataclass(frozen=True)
class _QuestionRehome:
    question_id: int
    paper_id: int
    occurrence_id: int
    question_number: str
    original_paper_id: int
    original_question_number: str


@dataclass(frozen=True)
class _PaperDeleteScope:
    paper_ids: tuple[int, ...]
    delete_question_ids: tuple[int, ...]
    retained_question_ids: tuple[int, ...]
    rehomes: tuple[_QuestionRehome, ...]


class QuestionWriteNotFound(LookupError):
    pass


class QuestionWriteConflict(RuntimeError):
    def __init__(self, current_revision: str) -> None:
        super().__init__("Question state changed")
        self.current_revision = current_revision


class PaperMetadataNotFound(LookupError):
    pass


class PaperMetadataConflict(RuntimeError):
    def __init__(self, current_updated_at: str) -> None:
        super().__init__("Paper metadata changed")
        self.current_updated_at = current_updated_at


class PaperStateNotFound(LookupError):
    pass


class PaperStateConflict(RuntimeError):
    def __init__(self, current_updated_at: str, *, deleted: bool) -> None:
        super().__init__("Paper state changed")
        self.current_updated_at = current_updated_at
        self.deleted = bool(deleted)


class PaperPermanentDeleteConflict(RuntimeError):
    pass


class PaperPermanentDeleteConfirmationMismatch(ValueError):
    pass


class PaperPermanentDeleteStorageIncomplete(RuntimeError):
    pass


class PaperPermanentDeleteDependencyConflict(RuntimeError):
    pass


class QuestionImportUploadNotFound(LookupError):
    pass


class QuestionImportTypeNotSupported(ValueError):
    pass


class QuestionImportStorageForbidden(RuntimeError):
    pass


class QuestionImportTooLarge(ValueError):
    pass


@dataclass(frozen=True)
class StagedImportUpload:
    upload_id: str
    filename: str
    suffix: str
    size: int
    sha256: str

    def to_dict(self) -> dict[str, str | int]:
        return {
            "upload_id": self.upload_id,
            "filename": self.filename,
            "suffix": self.suffix,
            "size": self.size,
            "sha256": self.sha256,
        }


@dataclass(frozen=True)
class QuestionImportRequest:
    request_id: str
    upload_id: str
    filename: str
    size: int
    sha256: str
    status: str = "pending"

    def to_dict(self) -> dict[str, str | int]:
        return {
            "request_id": self.request_id,
            "upload_id": self.upload_id,
            "filename": self.filename,
            "size": self.size,
            "sha256": self.sha256,
            "status": self.status,
        }


@dataclass(frozen=True)
class QuestionImportResource:
    request_id: str
    upload_id: str
    filename: str
    suffix: str
    size: int
    sha256: str
    source_path: Path


class _TagAnalysisWriteBatch:
    """One prepared tag-write run sharing a current-knowledge resolver."""

    def __init__(self, service: QuestionBankWriteService, *, connection=None,
                 question_inputs: Mapping[int, Any] | None = None) -> None:
        self._service = service
        self.connection = connection
        self.question_inputs = dict(question_inputs or {})
        self.derived: dict[int, Any] = {}
        self._ownership_token = None
        self._ownership_ids: set[int] = set()
        self._resolver: CurrentKnowledgeResolver | None = None
        self._prepare_error: Exception | None = None
        self._entered = False
        self._read_model_batch = None
        self._parent_batch = None

    def __enter__(self) -> _TagAnalysisWriteBatch:
        with self._service._tag_analysis_batch_lock:
            if self._service._active_tag_analysis_batch is not None:
                raise RuntimeError("tag analysis write batch is already active")
            from question_bank.services.question_projection import read_model_write_batch
            self._read_model_batch = read_model_write_batch(self._service.db_path, self._service.data_root)
            self._read_model_batch.__enter__()
            try:
                if self.connection is None:
                    initialize_database(self._service.db_path, data_root=self._service.data_root)
                    self._resolver = CurrentKnowledgeResolver.from_active_database(self._service.db_path)
                else:
                    self._parent_batch = parent_target_batch(self.connection)
                    self._parent_batch.__enter__()
                    self._resolver = CurrentKnowledgeResolver.from_connection(self.connection)
                    if self.question_inputs:
                        self.derived = _derived_ownership_many(self.connection, self._service.db_path,
                            list(self.question_inputs), data_root=self._service.data_root,
                            question_inputs=self.question_inputs)
            except Exception as error:  # Keep the existing per-question failure seam.
                self._prepare_error = error
            if self.connection is not None:
                self._ownership_token = _DEFERRED_OWNERSHIP.set((self.connection, self._ownership_ids))
            self._service._active_tag_analysis_batch = self
            self._entered = True
        return self

    def __exit__(
        self,
        _exc_type: object,
        exc: BaseException | None,
        _traceback: object,
    ) -> bool:
        try:
            if self._ownership_token is not None:
                _DEFERRED_OWNERSHIP.reset(self._ownership_token)
                self._ownership_token = None
                if self._ownership_ids:
                    refresh_derived_ownership_tags_many(self.connection, sorted(self._ownership_ids),
                        data_root=self._service.data_root, question_inputs=self.question_inputs)
        finally:
            with self._service._tag_analysis_batch_lock:
                if self._service._active_tag_analysis_batch is self:
                    self._service._active_tag_analysis_batch = None
                self._entered = False
            if self._parent_batch is not None:
                self._parent_batch.__exit__(_exc_type, exc, _traceback)
                self._parent_batch = None
            if self._read_model_batch is not None:
                self._read_model_batch.__exit__(_exc_type, exc, _traceback)
                self._read_model_batch = None
        return False

    def save_tag_analysis(
        self,
        question_id: int,
        analysis: TagAnalysis,
        *,
        overwrite_manual: bool,
        edited_fields: set[str] | None,
        model_name: str | None,
        confidence: float | None,
        taxonomy_governance: object | None,
        fill_missing_only: bool = False,
        pending_fields: Sequence[str] = (),
        beyond_volume_solution: Mapping[str, Any] | None = None,
    ) -> bool:
        resolver = self._resolver
        if not self._entered:
            raise RuntimeError("tag analysis write batch is not active")
        if self._prepare_error is not None:
            raise self._prepare_error
        if resolver is None:
            raise RuntimeError("tag analysis write batch was not prepared")
        saved = self._service._save_tag_analysis_with_resolver(
            question_id,
            analysis,
            overwrite_manual=overwrite_manual,
            edited_fields=edited_fields,
            model_name=model_name,
            confidence=confidence,
            taxonomy_governance=taxonomy_governance,
            resolver=resolver,
            fill_missing_only=fill_missing_only,
            pending_fields=pending_fields,
            beyond_volume_solution=beyond_volume_solution,
            connection=self.connection,
            question_input=self.question_inputs.get(int(question_id)),
            derived_by_question=self.derived,
        )
        return saved


class QuestionBankWriteService:
    def __init__(
        self,
        db_path: Path,
        *,
        data_root: Path,
        max_upload_bytes: int = 200 * 1024 * 1024,
        taxonomy_governance: TaxonomyGovernance | None = None,
    ) -> None:
        self.db_path = Path(db_path)
        self.data_root = Path(data_root)
        self.max_upload_bytes = int(max_upload_bytes)
        self._taxonomy_governance = taxonomy_governance
        self._tag_analysis_batch_lock = threading.Lock()
        self._active_tag_analysis_batch: _TagAnalysisWriteBatch | None = None

    def _live_question_exists(self, question_id: int) -> bool:
        with connect(self.db_path, data_root=self.data_root) as conn:
            row = conn.execute(
                "SELECT 1 FROM questions "
                "WHERE id = ? AND COALESCE(is_deleted, 0) = 0",
                (int(question_id),),
            ).fetchone()
        return row is not None

    def tag_analysis_batch(self, *, connection=None,
                           question_inputs: Mapping[int, Any] | None = None) -> _TagAnalysisWriteBatch:
        return _TagAnalysisWriteBatch(self, connection=connection, question_inputs=question_inputs)

    def add_question(self, question: QuestionCreate) -> int:
        """Insert an imported question through the canonical write boundary."""

        initialize_database(self.db_path, data_root=self.data_root)
        from question_bank.services.duplicate_analysis_copy_service import (
            copy_duplicate_analysis,
            link_new_question_duplicate,
        )
        with connect(self.db_path, data_root=self.data_root, projection_write_kind='materials') as conn:
            conn.execute("BEGIN IMMEDIATE")
            question_id = self.insert_in_transaction(conn, question)
            source_id = link_new_question_duplicate(conn, question_id=question_id, data_root=self.data_root)
        if source_id is not None:
            copy_duplicate_analysis(self.db_path, source_question_id=source_id,
                                    target_question_id=question_id, data_root=self.data_root)
        return question_id

    def insert_in_transaction(self, conn, question: QuestionCreate) -> int:
        """Insert canonical material inside an import or generation publication transaction."""
        _validate_question_create(question)
        stem, stem_source = prepare_stem_for_import(question.question_text.strip())
        cursor = conn.execute(
            """
            INSERT INTO questions (
                paper_id, question_number, question_type, question_text,
                answer_text, source_file, page_range, image_paths,
                difficulty, needs_review, has_images, needs_image_review
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                question.paper_id,
                question.question_number.strip(),
                _clean_optional(question.question_type),
                stem,
                _clean_optional(question.answer_text),
                _clean_optional(question.source_file),
                _clean_optional(question.page_range),
                json.dumps(question.image_paths, ensure_ascii=False),
                _clean_optional(question.difficulty),
                int(question.needs_review),
                int(question.has_images),
                int(question.needs_image_review),
            ),
        )
        question_id = int(cursor.lastrowid)
        save_question_rich_content(
            question_id, root=self.data_root / "question_bank" / "rich_content", **stem_source,
        )
        # Explicit input takes precedence over labels inherited from an
        # identical older question. The duplicate helper fills empty types.
        _insert_imported_tags(conn, question_id, question.tags)
        return question_id

    def save_tag_analysis(
        self,
        question_id: int,
        analysis: TagAnalysis,
        *,
        overwrite_manual: bool = False,
        edited_fields: set[str] | None = None,
        model_name: str | None = None,
        confidence: float | None = None,
        taxonomy_governance: object | None = None,
        fill_missing_only: bool = False,
        pending_fields: Sequence[str] = (),
        beyond_volume_solution: Mapping[str, Any] | None = None,
    ) -> bool:
        """Persist one governed analysis without rewriting unrelated tags."""

        with self._tag_analysis_batch_lock:
            active_batch = self._active_tag_analysis_batch
        if active_batch is not None:
            return active_batch.save_tag_analysis(
                question_id,
                analysis,
                overwrite_manual=overwrite_manual,
                edited_fields=edited_fields,
                model_name=model_name,
                confidence=confidence,
                taxonomy_governance=taxonomy_governance,
                fill_missing_only=fill_missing_only,
                pending_fields=pending_fields,
                beyond_volume_solution=beyond_volume_solution,
            )
        initialize_database(self.db_path, data_root=self.data_root)
        resolver = CurrentKnowledgeResolver.from_active_database(self.db_path)
        saved = self._save_tag_analysis_with_resolver(
            question_id,
            analysis,
            overwrite_manual=overwrite_manual,
            edited_fields=edited_fields,
            model_name=model_name,
            confidence=confidence,
            taxonomy_governance=taxonomy_governance,
            resolver=resolver,
            fill_missing_only=fill_missing_only,
            pending_fields=pending_fields,
            beyond_volume_solution=beyond_volume_solution,
        )
        if not saved:
            return False
        return True

    def _save_tag_analysis_with_resolver(
        self,
        question_id: int,
        analysis: TagAnalysis,
        *,
        overwrite_manual: bool,
        edited_fields: set[str] | None,
        model_name: str | None,
        confidence: float | None,
        taxonomy_governance: object | None,
        resolver: CurrentKnowledgeResolver,
        fill_missing_only: bool = False,
        pending_fields: Sequence[str] = (),
        beyond_volume_solution: Mapping[str, Any] | None = None,
        connection=None,
        question_input: Any | None = None,
        derived_by_question: dict[int, Any] | None = None,
    ) -> bool:
        with connect(self.db_path, data_root=self.data_root, external_connection=connection,
                     projection_write_kind='materials') as conn:
            if fill_missing_only and not conn.in_transaction:
                conn.execute('BEGIN IMMEDIATE')
            question = conn.execute(
                """
                SELECT id, answer_text, question_text, question_type,
                       has_images, image_paths, difficulty, reason
                FROM questions WHERE id = ? AND is_deleted = 0
                """,
                (int(question_id),),
            ).fetchone()
            if question is None:
                return False
            derived = derived_by_question.pop(int(question_id)) if (
                derived_by_question is not None and int(question_id) in derived_by_question
            ) else _derived_ownership(
                conn,
                self.db_path,
                int(question_id),
                data_root=self.data_root,
            )
            # prerequisite 也属派生维度（来自 supporting_prerequisite 关联），
            # 重打时同样清理非手工旧值后由 _derived_ownership 重写。
            # 只替换本次确实核对过的维度。漏项不能清空之前的有效值。
            covered = tuple(
                dimension for field, dimension in _TAG_ANALYSIS_MAP.items()
                if field not in pending_fields and "tag_analysis" not in pending_fields
            ) + (
                *_RETIRED_ANALYSIS_TAG_TYPES,
                "prerequisite",
                _TAG_STATUS_TYPE,
            )
            placeholders = ", ".join("?" for _ in covered)
            source_placeholders = ", ".join("?" for _ in _NON_MANUAL_TAG_SOURCES)
            conn.execute(
                f"""
                DELETE FROM question_tags
                WHERE question_id = ?
                  AND tag_type IN ({placeholders})
                  AND (source IN ({source_placeholders}) OR ? = 1)
                  AND ? = 0
                """,
                (
                    int(question_id),
                    *covered,
                    *_NON_MANUAL_TAG_SOURCES,
                    int(overwrite_manual),
                    int(fill_missing_only),
                ),
            )
            fallback = (
                _ANSWERED_AI_CONFIDENCE
                if _clean_optional(question["answer_text"])
                else _ANSWERLESS_AI_CONFIDENCE
            )
            resolved_confidence = _normalize_confidence(
                confidence
                if confidence is not None
                else getattr(analysis, "confidence", fallback)
            )
            rows = _tag_analysis_rows(
                question_id=int(question_id),
                analysis=analysis,
                confidence=resolved_confidence,
                edited_fields=edited_fields or set(),
                model_name=_clean_optional(model_name),
            )
            if derived is not None:
                rows.extend(
                    (
                        int(question_id),
                        tag_type,
                        value,
                        resolved_confidence,
                        "taxonomy",
                        _clean_optional(model_name),
                    )
                    for tag_type, values in (
                        ("exam_scope", derived["exam_scope"]),
                        ("curriculum_section", derived["curriculum_section"]),
                        ("knowledge_point", derived["direct_keys"]),
                        ("prerequisite", derived["prerequisite_keys"]),
                    )
                    for value in values
                )
            if derived is None or not (
                derived["exam_scope"] or derived["curriculum_section"]
            ):
                rows.append(
                    (
                        int(question_id),
                        _TAG_STATUS_TYPE,
                        _DERIVED_PENDING_STATUS,
                        resolved_confidence,
                        "taxonomy",
                        _clean_optional(model_name),
                    )
                )
            rows = _dedupe_tag_rows(rows)
            if fill_missing_only or pending_fields:
                present_types = {str(row[0]) for row in conn.execute(
                    "SELECT DISTINCT tag_type FROM question_tags WHERE question_id=? AND TRIM(tag_value)<>''",
                    (int(question_id),))}
                rows = [row for row in rows if row[1] not in present_types]
            conn.executemany(
                """
                INSERT INTO question_tags (
                    question_id, tag_type, tag_value, confidence, source,
                    model_name
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                rows,
            )
            if beyond_volume_solution is not None:
                save_progress_floor_tag(
                    conn, int(question_id), "ai", beyond_volume_solution,
                    model_name=_clean_optional(model_name),
                )
            # 整题难度：有逐小问特征时按公式取最难小问的一位小数分数
            # （如 8.8），限幅到 1.0—10.0；无特征时回退到模型给的整题难度。
            difficulty_value = analysis.difficulty
            part_records: list[dict[str, Any]] = []
            if analysis.part_features:
                from question_bank.services import standard_difficulty

                part_records = standard_difficulty.build_part_records(
                    analysis.part_features
                )
                if part_records:
                    max_formula = max(
                        float(part["formula"]) for part in part_records
                    )
                    difficulty_value = (
                        f"{max(1.0, min(10.0, max_formula)):.1f}"
                    )
            if fill_missing_only or "part_features" in pending_fields or "tag_analysis" in pending_fields:
                try:
                    retain_difficulty = 1 <= float(question['difficulty']) <= 10
                except (TypeError, ValueError):
                    retain_difficulty = False
                if retain_difficulty:
                    difficulty_value = question['difficulty']
                    part_records = []
            conn.execute(
                """
                UPDATE questions
                SET difficulty = ?, reason = ?,
                    updated_at = datetime('now','localtime')
                WHERE id = ? AND is_deleted = 0
                """,
                (
                    (
                        str(difficulty_value)
                        if difficulty_value is not None
                        else None
                    ),
                    (_clean_optional(question['reason']) or _clean_optional(analysis.reason))
                    if fill_missing_only or not analysis.reason else _clean_optional(analysis.reason),
                    int(question_id),
                ),
            )
            # 预测典型错法：写入典型错法表（仅预测候选项），不再是 error_type 标签。
            from question_bank.services.predicted_error_patterns import (
                record_predicted_patterns,
            )

            if not fill_missing_only:
                incomplete = {"tag_analysis", "predicted_error_patterns"}.intersection(pending_fields)
                if not incomplete or analysis.predicted_error_patterns:
                    record_predicted_patterns(conn, int(question_id), analysis.predicted_error_patterns,
                                              replace_candidates=not incomplete)
            # 标准难度：独立表存储特征与公式版本。
            if part_records:
                from question_bank.services import standard_difficulty
                from question_bank.training_criteria.adapters import QuestionAnalysisInputLoader

                content_input = question_input or QuestionAnalysisInputLoader(
                    db_path=self.db_path, data_root=self.data_root, external_connection=conn,
                ).load((int(question_id),))[0]

                standard_difficulty.save_assessment(
                    conn,
                    question_id=int(question_id),
                    part_features=analysis.part_features,
                    content_fingerprint=standard_difficulty.question_content_fingerprint(
                        content_input
                    ),
                    model_name=_clean_optional(model_name),
                )
        return True

    def apply_question_type_suggestion(
        self,
        question_id: int,
        *,
        suggested_type: str,
        question_type_confirmed: bool,
        reason: str,
        model_name: str | None,
        operation_id: str,
        suggested_subtype: str | None = None,
        analysis_question: QuestionAnalysisInput | None = None,
    ) -> dict[str, Any]:
        """应用联合分析的题型建议；教师确认的题型只登记冲突不改数据。

        子类建议独立保存为 essay_subtype，教师标注优先。
        """

        question_id = int(question_id)
        suggested = str(suggested_type or "").strip()
        if suggested not in QUESTION_TYPES:
            raise ValueError("suggested question type is not a supported type")
        subtype = str(suggested_subtype or "").strip() or None
        if subtype is not None and (
            subtype not in ESSAY_SUBTYPES or suggested != "解答题"
        ):
            raise ValueError("suggested essay subtype is not a supported subtype")
        batch = self._active_tag_analysis_batch
        connection = batch.connection if batch is not None else None
        if connection is None:
            initialize_database(self.db_path, data_root=self.data_root)
        with connect(self.db_path, data_root=self.data_root, external_connection=connection,
                     projection_write_kind='materials') as conn:
            if not conn.in_transaction:
                conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT question_type FROM questions "
                "WHERE id = ? AND is_deleted = 0",
                (question_id,),
            ).fetchone()
            if row is None:
                raise QuestionWriteNotFound("Question not found")
            local_type = str(row["question_type"] or "").strip()
            audit: dict[str, Any] = {
                "local_type": local_type,
                "suggested_type": suggested,
                "suggested_subtype": subtype,
                "reason": str(reason or "").strip(),
                "model_name": str(model_name or "").strip(),
                "operation_id": str(operation_id or "").strip(),
            }
            if question_type_confirmed:
                audit["action"] = "conflict_only"
            else:
                if local_type == suggested:
                    audit["action"] = "unchanged"
                else:
                    if (analysis_question is not None
                            and local_type != str(analysis_question.tagging_context.question_type or "").strip()):
                        raise ValueError("作答形式已变化，请重新核对题目。")
                    conn.execute("SAVEPOINT apply_question_type")
                    try:
                        conn.execute(
                            "UPDATE questions SET question_type=?, updated_at=datetime('now','localtime') WHERE id=?",
                            (suggested, question_id),
                        )
                        compatible_type = local_type in LEGACY_ESSAY_TYPES and suggested == "解答题"
                        if not compatible_type or analysis_question is not None:
                            saved = refresh_question_content_source(conn, self.db_path, self.data_root, question_id,
                                                                    compatible_type=compatible_type)
                            if analysis_question is not None and (saved is None or saved.source_content_hash !=
                                    analysis_question.with_question_type(suggested).source_content_hash):
                                raise ValueError("题目内容已变化，请重新核对题目。")
                        if analysis_question is not None:
                            from question_bank.training_criteria.repository import CombinedAnalysisRepository

                            CombinedAnalysisRepository(self.db_path).record_type_correction(
                                conn, operation_id, analysis_question, {**audit, "action": "applied"},
                            )
                    except Exception:
                        conn.execute("ROLLBACK TO apply_question_type")
                        raise
                    finally:
                        conn.execute("RELEASE apply_question_type")
                    audit["action"] = "applied"
                    if batch is not None:
                        batch.question_inputs.pop(question_id, None)
                if subtype is not None:
                    manual_subtype = conn.execute(
                        """
                        SELECT 1 FROM question_tags
                        WHERE question_id = ?
                          AND tag_type IN (?, 'special_type')
                          AND tag_value IN (?, ?, ?)
                          AND source = 'manual'
                        """,
                        (question_id, ESSAY_SUBTYPE_TAG, *ESSAY_SUBTYPES),
                    ).fetchone()
                    if manual_subtype is not None:
                        audit["subtype_action"] = "existing_kept"
                    else:
                        # 重打后模型重判的子类替代早期迁移/建议来源，仅保留手工标注。
                        conn.execute(
                            """
                            DELETE FROM question_tags
                            WHERE question_id = ?
                              AND tag_type IN (?, 'special_type')
                              AND tag_value IN (?, ?, ?)
                            """,
                            (question_id, ESSAY_SUBTYPE_TAG, *ESSAY_SUBTYPES),
                        )
                        conn.execute(
                            """
                            INSERT INTO question_tags (
                                question_id, tag_type, tag_value,
                                confidence, source, model_name
                            ) VALUES (?, ?, ?, 0.8,
                                      'question_type_suggestion', ?)
                            """,
                            (
                                question_id,
                                ESSAY_SUBTYPE_TAG,
                                subtype,
                                str(model_name or "").strip() or None,
                            ),
                        )
                        audit["subtype_action"] = "applied"
        return audit

    def save_question_preview(
        self,
        question_id: int,
        *,
        preview_type: str,
        source_file: str | None = None,
        page_number: int | None = None,
        image_path: str | None = None,
        bbox: dict[str, object] | None = None,
        status: str = "ready",
        message: str | None = None,
    ) -> None:
        initialize_database(self.db_path, data_root=self.data_root)
        with connect(self.db_path, data_root=self.data_root) as conn:
            conn.execute(
                """
                DELETE FROM question_previews
                WHERE question_id = ? AND preview_type = ?
                """,
                (int(question_id), str(preview_type)),
            )
            conn.execute(
                """
                INSERT INTO question_previews (
                    question_id, preview_type, source_file, page_number,
                    image_path, bbox_json, status, message
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    int(question_id),
                    str(preview_type),
                    _clean_optional(source_file),
                    page_number,
                    _clean_optional(image_path),
                    json.dumps(dict(bbox or {}), ensure_ascii=False),
                    str(status),
                    _clean_optional(message),
                ),
            )

    def get_revision(self, question_id: int) -> str:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        try:
            revision = question_revision(conn, int(question_id))
        finally:
            conn.close()
        if revision is None:
            raise QuestionWriteNotFound("Question not found")
        return revision

    def update_paper_metadata(
        self,
        paper_id: int,
        *,
        expected_updated_at: str,
        metadata: PaperMetadataUpdate,
    ) -> PaperMetadataWriteResult:
        target = _normalize_paper_metadata(metadata)
        from question_bank.services.exam_reference import exam_year, is_entrance_paper, is_shenzhen_paper, region_known
        target_source = {"title": target.title, "city": target.city, "exam_type": target.exam_type}
        reference_allowed = bool(is_entrance_paper(target_source) and is_shenzhen_paper(target_source))
        expected = str(expected_updated_at or "").strip()
        if not expected:
            raise ValueError("Paper metadata version is required")
        paper_id = int(paper_id)
        display_change = None
        with connect(self.db_path, data_root=self.data_root,
                     projection_paper_display=lambda: display_change) as conn:
            conn.execute("BEGIN IMMEDIATE")
            current_row = _load_paper_metadata(conn, paper_id)
            if current_row is None:
                raise PaperMetadataNotFound("Paper not found")
            current = _paper_metadata_result(current_row)
            confirm_year = bool(target.year and re.fullmatch(r"20\d{2}", target.year))
            changed_fields = _changed_paper_metadata(current, target)
            if not changed_fields and (not confirm_year or current_row["year_confirmed"]):
                return replace(current, display_only=current.updated_at == expected)
            if current.updated_at != expected:
                raise PaperMetadataConflict(current.updated_at)
            next_updated_at = _next_paper_updated_at(current.updated_at)
            if (changed_fields <= {'title', 'folder_name'}
                    and bool(current_row['year_confirmed']) == confirm_year
                    and (not current_row['is_exam_reference'] or reference_allowed)):
                old_source = dict(current_row)
                renamed = {**old_source, 'title': target.title}
                if ('title' not in changed_fields or (
                        not is_entrance_paper(old_source) and not is_entrance_paper(renamed)
                        and is_shenzhen_paper(old_source) == is_shenzhen_paper(renamed)
                        and region_known(old_source) == region_known(renamed)
                        and exam_year(old_source) == exam_year(renamed))):
                    display_change = (paper_id, target.title if 'title' in changed_fields else None)
                    conn.execute('UPDATE papers SET title=?,folder_name=?,updated_at=? WHERE id=?',
                                 (target.title, target.folder_name, next_updated_at, paper_id))
                    return replace(current, title=target.title, folder_name=target.folder_name,
                                   updated_at=next_updated_at, display_only=True)
            cursor = conn.execute(
                """
                UPDATE papers
                SET title = ?,
                    year = ?,
                    year_confirmed = ?,
                    is_exam_reference = CASE WHEN ? THEN is_exam_reference ELSE 0 END,
                    province = ?,
                    city = ?,
                    district = ?,
                    exam_type = ?,
                    grade = ?,
                    semester = ?,
                    folder_name = ?,
                    textbook_version = ?,
                    updated_at = ?
                WHERE id = ?
                  AND updated_at = ?
                  AND COALESCE(import_status, '') <> 'deleted'
                """,
                (
                    target.title,
                    target.year,
                    int(confirm_year),
                    int(reference_allowed),
                    target.province,
                    target.city,
                    target.district,
                    target.exam_type,
                    target.grade,
                    target.semester,
                    target.folder_name,
                    target.textbook_version,
                    next_updated_at,
                    paper_id,
                    expected,
                ),
            )
            if cursor.rowcount != 1:
                latest_row = _load_paper_metadata(conn, paper_id)
                if latest_row is None:
                    raise PaperMetadataNotFound("Paper not found")
                raise PaperMetadataConflict(
                    str(latest_row["updated_at"] or "")
                )
            updated_row = _load_paper_metadata(conn, paper_id)
            if updated_row is None:
                raise PaperMetadataNotFound("Paper not found")
            return _paper_metadata_result(updated_row)

    def set_exam_reference(self, paper_id: int, *, expected_updated_at: str, starred: bool) -> dict:
        from question_bank.services.exam_reference import is_entrance_paper, is_shenzhen_paper
        if not expected_updated_at:
            raise ValueError("缺少试卷版本")
        with connect(self.db_path, data_root=self.data_root) as conn:
            conn.execute("BEGIN IMMEDIATE")
            row = _load_paper_metadata(conn, paper_id)
            if row is None:
                raise PaperMetadataNotFound("试卷不存在")
            paper = dict(row)
            if starred and not (is_entrance_paper(paper) and is_shenzhen_paper(paper)):
                raise ValueError("只能将深圳中考真题卷设为参照，请先核对地区和考试类型")
            if bool(paper["is_exam_reference"]) == starred:
                return {"id": paper_id, "is_exam_reference": starred, "updated_at": paper["updated_at"]}
            if paper["updated_at"] != expected_updated_at:
                raise PaperMetadataConflict(paper["updated_at"])
            updated = _next_paper_updated_at(paper["updated_at"])
            conn.execute("UPDATE papers SET is_exam_reference=?,updated_at=? WHERE id=?", (int(starred), updated, paper_id))
            return {"id": paper_id, "is_exam_reference": starred, "updated_at": updated}

    def set_paper_deleted(
        self,
        paper_id: int,
        *,
        expected_updated_at: str,
        deleted: bool,
    ) -> PaperStateWriteResult:
        expected = str(expected_updated_at or "").strip()
        if not expected:
            raise ValueError("Paper state version is required")
        paper_id = int(paper_id)
        desired = bool(deleted)
        with connect(self.db_path, data_root=self.data_root, projection_write_kind='materials') as conn:
            conn.execute("BEGIN IMMEDIATE")
            current = _load_paper_state(conn, paper_id)
            if current is None:
                raise PaperStateNotFound("Paper not found")
            current_deleted = _paper_row_is_deleted(current)
            if current_deleted == desired:
                return _paper_state_result(conn, current, desired=desired)
            current_updated_at = str(current["updated_at"] or "")
            if current_updated_at != expected:
                raise PaperStateConflict(
                    current_updated_at,
                    deleted=current_deleted,
                )
            next_updated_at = _next_paper_updated_at(current_updated_at)
            if desired:
                operation_id = uuid.uuid4().hex
                # A canonical question still referenced by a live paper keeps
                # its bank identity: the oldest surviving occurrence becomes
                # its new host instead of being trashed with this paper.
                _rehome_surviving_questions(conn, (paper_id,), None)
                question_cursor = conn.execute(
                    """
                    UPDATE questions
                    SET is_deleted = 1,
                        deleted_at = COALESCE(deleted_at, ?),
                        paper_delete_operation_id = ?,
                        updated_at = ?
                    WHERE paper_id = ?
                      AND COALESCE(is_deleted, 0) = 0
                    """,
                    (
                        next_updated_at,
                        operation_id,
                        next_updated_at,
                        paper_id,
                    ),
                )
                affected_question_count = int(question_cursor.rowcount)
                paper_cursor = conn.execute(
                    """
                    UPDATE papers
                    SET import_status = 'deleted',
                        deleted_at = ?,
                        deleted_from_status = import_status,
                        delete_operation_id = ?,
                        updated_at = ?
                    WHERE id = ?
                      AND updated_at = ?
                      AND COALESCE(import_status, '') <> 'deleted'
                    """,
                    (
                        next_updated_at,
                        operation_id,
                        next_updated_at,
                        paper_id,
                        expected,
                    ),
                )
            else:
                operation_id = str(current["delete_operation_id"] or "")
                affected_question_count = 0
                if operation_id:
                    count_row = conn.execute(
                        """
                        SELECT COUNT(*)
                        FROM questions
                        WHERE paper_id = ?
                          AND paper_delete_operation_id = ?
                        """,
                        (paper_id, operation_id),
                    ).fetchone()
                    affected_question_count = int(count_row[0] or 0)
                    conn.execute(
                        """
                        UPDATE questions
                        SET is_deleted = 0,
                            deleted_at = NULL,
                            paper_delete_operation_id = NULL,
                            updated_at = ?
                        WHERE paper_id = ?
                          AND paper_delete_operation_id = ?
                        """,
                        (next_updated_at, paper_id, operation_id),
                    )
                restored_status = (
                    str(current["deleted_from_status"] or "").strip()
                    or "needs_review"
                )
                paper_cursor = conn.execute(
                    """
                    UPDATE papers
                    SET import_status = ?,
                        deleted_at = NULL,
                        deleted_from_status = NULL,
                        delete_operation_id = NULL,
                        updated_at = ?
                    WHERE id = ?
                      AND updated_at = ?
                      AND COALESCE(import_status, '') = 'deleted'
                    """,
                    (
                        restored_status,
                        next_updated_at,
                        paper_id,
                        expected,
                    ),
                )
            if paper_cursor.rowcount != 1:
                latest = _load_paper_state(conn, paper_id)
                if latest is None:
                    raise PaperStateNotFound("Paper not found")
                raise PaperStateConflict(
                    str(latest["updated_at"] or ""),
                    deleted=_paper_row_is_deleted(latest),
                )
            updated = _load_paper_state(conn, paper_id)
            if updated is None:
                raise PaperStateNotFound("Paper not found")
            return PaperStateWriteResult(
                id=paper_id,
                deleted=desired,
                import_status=str(updated["import_status"] or ""),
                updated_at=str(updated["updated_at"] or ""),
                affected_question_count=affected_question_count,
            )

    def preview_paper_permanent_delete(
        self,
        selections: Iterable[PaperPermanentDeleteSelection],
    ) -> PaperPermanentDeleteImpact:
        normalized = _normalize_paper_delete_selections(selections)
        paper_ids = tuple(selection.id for selection in normalized)
        uri = self.db_path.absolute().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True)) as conn:
            conn.row_factory = sqlite3.Row
            conn.execute("BEGIN")
            _load_paper_delete_rows(conn, paper_ids)
            scope = _paper_delete_scope(conn, paper_ids)
        return PaperPermanentDeleteImpact(
            paper_count=len(paper_ids),
            question_count=len(scope.delete_question_ids),
            retained_shared_question_count=len(scope.retained_question_ids),
            permanent_delete_phrase=f"彻底删除 {len(paper_ids)} 份试卷",
        )

    def permanently_delete_papers(
        self,
        selections: Iterable[PaperPermanentDeleteSelection],
        *,
        confirmation_phrase: str,
        request_token: str,
    ) -> PaperPermanentDeleteResult:
        normalized = _normalize_paper_delete_selections(selections)
        expected_phrase = f"彻底删除 {len(normalized)} 份试卷"
        if str(confirmation_phrase or "") != expected_phrase:
            raise PaperPermanentDeleteConfirmationMismatch(
                "Permanent paper deletion confirmation does not match"
            )
        token = str(request_token or "").strip().lower()
        if not re.fullmatch(r"[0-9a-f]{32}", token):
            raise ValueError("Permanent paper deletion request token is invalid")
        paper_ids = tuple(selection.id for selection in normalized)
        try:
            with connect(self.db_path, data_root=self.data_root, update_read_models=False) as conn:
                conn.execute("BEGIN IMMEDIATE")
                paper_rows = _load_paper_delete_rows(conn, paper_ids)
                expected = {selection.id: selection.expected_updated_at for selection in normalized}
                if any(str(row["updated_at"] or "") != expected[int(row["id"])] for row in paper_rows):
                    raise PaperPermanentDeleteConflict("Paper changed before permanent deletion")
                scope = _paper_delete_scope(conn, paper_ids)
                candidates = _paper_delete_asset_candidates(conn, self.data_root, paper_rows, scope)
                counts = _execute_paper_database_delete(conn, scope)
                conn.execute(
                    "INSERT INTO paper_delete_cleanup (request_token,asset_paths_json,question_ids_json) VALUES (?,?,?)",
                    (token, json.dumps(candidates) if candidates else None, json.dumps(scope.delete_question_ids)),
                )
        except sqlite3.IntegrityError as exc:
            raise PaperPermanentDeleteDependencyConflict(
                "Paper deletion is blocked by dependent question-bank data"
            ) from exc
        schedule_storage_reclaim(self.data_root, "paper_deletes", token)
        return PaperPermanentDeleteResult(
            deleted_paper_ids=paper_ids,
            deleted_question_count=counts["questions"],
            deleted_tag_count=counts["tags"],
            deleted_analysis_record_count=counts["analysis"],
            removed_training_link_count=counts["training"],
            removed_knowledge_graph_link_count=counts["graph"],
            deleted_file_count=0,
            skipped_shared_file_count=0,
            storage_cleanup_pending=bool(candidates),
            post_delete_updates_pending=True,
        )

    def finish_paper_deletions(
        self,
        *,
        request_tokens: Sequence[int | str] | None = None,
        plan: ReclaimPass,
        asset_gate: Callable[[], AbstractContextManager[bool]],
    ) -> bool:
        """Resume committed deletions and return whether display data was published."""
        if request_tokens is None:
            try:
                _recover_pending_paper_deletes(self.db_path, self.data_root)
            except PaperPermanentDeleteStorageIncomplete:
                LOGGER.warning("legacy_paper_delete_recovery_failed")
        selection = " WHERE request_token IN (SELECT value FROM json_each(?))" if request_tokens is not None else ""
        parameters = (json.dumps(list(request_tokens)),) if request_tokens is not None else ()
        with closing(sqlite3.connect(self.db_path.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
            pending = conn.execute(
                "SELECT request_token,asset_paths_json,question_ids_json FROM paper_delete_cleanup" + selection,
                parameters,
            ).fetchall()

        assets_done: list[tuple[str]] = []
        updates_ready: list[tuple[str]] = []
        for token, assets, questions in pending:
            if assets is not None:
                try:
                    if _remove_unreferenced_paper_files(self.db_path, self.data_root, json.loads(assets), asset_gate):
                        assets_done.append((token,))
                    else:
                        plan.revisit_at(token, time.time() + 2)
                except (OSError, sqlite3.Error, ValueError, PaperPermanentDeleteStorageIncomplete):
                    plan.failed.add(token)
                    LOGGER.warning("paper_delete_file_cleanup_failed operation=%s", token)
            if questions is not None:
                try:
                    if self._taxonomy_governance is not None:
                        self._taxonomy_governance.prune_proposals_for_deleted_questions(
                            json.loads(questions), question_exists=self._live_question_exists, request_token=token,
                        )
                    updates_ready.append((token,))
                except Exception:
                    plan.failed.add(token)
                    LOGGER.warning("paper_delete_post_commit_update_failed phase=taxonomy operation=%s", token)

        if updates_ready:
            try:
                from question_bank.services.question_projection import maintain_read_models
                maintain_read_models(self.db_path, self.data_root)
            except Exception:
                plan.failed.update(token for (token,) in updates_ready)
                updates_ready.clear()
                LOGGER.warning("paper_delete_post_commit_update_failed phase=display")

        if assets_done or updates_ready:
            with connect(self.db_path, update_read_models=False) as conn:
                conn.executemany("UPDATE paper_delete_cleanup SET asset_paths_json=NULL WHERE request_token=?", assets_done)
                conn.executemany("UPDATE paper_delete_cleanup SET question_ids_json=NULL WHERE request_token=?", updates_ready)
                conn.executemany("DELETE FROM paper_delete_cleanup WHERE request_token=? "
                                 "AND asset_paths_json IS NULL AND question_ids_json IS NULL", assets_done + updates_ready)
        return bool(updates_ready)


    def replace_reference_answers(
        self,
        answers: Mapping[int, str],
        *,
        expected_revisions: Mapping[int, str],
    ) -> dict[int, str]:
        """Correct confirmed answer text atomically without replacing source assets."""
        normalized = {int(qid): str(text).strip() for qid, text in answers.items()}
        if not normalized or any(not text for text in normalized.values()):
            raise ValueError("Reference answers must be nonblank")
        with connect(self.db_path, data_root=self.data_root, projection_write_kind='materials') as conn:
            conn.execute("BEGIN IMMEDIATE")
            changed: list[int] = []
            for question_id, text in normalized.items():
                row = conn.execute(
                    "SELECT answer_text,is_deleted FROM questions WHERE id=?",
                    (question_id,),
                ).fetchone()
                if row is None or bool(row["is_deleted"]):
                    raise QuestionWriteNotFound("Question not found")
                if str(row["answer_text"] or "") == text:
                    continue
                current = question_revision(conn, question_id)
                if expected_revisions.get(question_id) != current:
                    raise QuestionWriteConflict(current)
                changed.append(question_id)
            for question_id in changed:
                conn.execute(
                    "UPDATE questions SET answer_text=? WHERE id=?",
                    (normalized[question_id], question_id),
                )
                _touch_question(conn, question_id)
                refresh_question_content_source(conn, self.db_path, self.data_root, question_id)
            return {
                question_id: question_revision(conn, question_id)
                for question_id in normalized
            }

    def set_teaching_progress(
        self, question_id: int, *, expected_revision: str, mode: str, min_volume_id: str | None,
    ) -> None:
        if mode == "set" and min_volume_id in volume_ids():
            value = min_volume_id
        elif mode in {"release", "auto"} and min_volume_id is None:
            value = RELEASED if mode == "release" else None
        else:
            raise ValueError("请选择有效的最低适用册别或操作")
        with connect(self.db_path, data_root=self.data_root, projection_write_kind="materials") as conn:
            conn.execute("BEGIN IMMEDIATE")
            state = _load_question_state(conn, question_id)
            if state is None or bool(state["is_deleted"]):
                raise QuestionWriteNotFound("Question not found")
            current_revision = question_revision(conn, question_id)
            assert current_revision is not None
            if expected_revision != current_revision:
                raise QuestionWriteConflict(current_revision)
            save_progress_floor_tag(conn, question_id, "manual", value)

    def replace_tags(
        self,
        question_id: int,
        *,
        expected_revision: str,
        tags: Iterable[ConfirmedQuestionTag],
    ) -> QuestionWriteResult:
        normalized = _normalize_tags(tags)
        question_id = int(question_id)
        with connect(self.db_path, data_root=self.data_root, projection_write_kind='manual_tags') as conn:
            conn.execute("BEGIN IMMEDIATE")
            state = _load_question_state(conn, question_id)
            if state is None or bool(state["is_deleted"]):
                raise QuestionWriteNotFound("Question not found")
            current_revision = question_revision(conn, question_id)
            assert current_revision is not None
            if _is_exact_manual_tag_state(conn, question_id, normalized):
                return QuestionWriteResult(
                    question_id=question_id,
                    revision=current_revision,
                    deleted=False,
                    tags=normalized,
                )
            if str(expected_revision) != current_revision:
                raise QuestionWriteConflict(current_revision)

            from question_bank.question_types import is_type_key
            protected_rows = [dict(row) for row in conn.execute(
                "SELECT tag_type,tag_value,confidence,source,model_name FROM question_tags WHERE question_id=?", (question_id,))
                if row['tag_type'] == 'secondary_type' or (row['tag_type'] in {'knowledge_point', 'prerequisite'}
                    and (is_type_key(row['tag_value']) or conn.execute("SELECT 1 FROM knowledge_graph_releases WHERE status='active'").fetchone()))]
            active_standard = conn.execute("SELECT 1 FROM knowledge_graph_releases WHERE status='active'").fetchone() is not None
            normalized = tuple(tag for tag in normalized if tag.tag_type not in {'knowledge_point', 'prerequisite'} or not active_standard)
            conn.execute(
                "DELETE FROM question_tags WHERE question_id = ? AND tag_type <> ?",
                (question_id, PROGRESS_FLOOR_TAG),
            )
            conn.executemany(
                """
                INSERT INTO question_tags (
                    question_id, tag_type, tag_value, confidence, source, model_name
                ) VALUES (?, ?, ?, ?, 'manual', NULL)
                """,
                [
                    (question_id, tag.tag_type, tag.tag_value, tag.confidence)
                    for tag in normalized
                ],
            )
            conn.executemany(
                "INSERT INTO question_tags(question_id,tag_type,tag_value,confidence,source,model_name) VALUES(?,?,?,?,?,?)",
                [(question_id, row['tag_type'], row['tag_value'], row['confidence'], row['source'], row['model_name']) for row in protected_rows],
            )
            _touch_question(conn, question_id)
            updated_revision = question_revision(conn, question_id)
            assert updated_revision is not None
            saved_tags = tuple(tag for tag in _load_current_tags(conn, question_id) if tag.tag_type in ALLOWED_TAG_TYPES)

        return QuestionWriteResult(
            question_id=question_id,
            revision=updated_revision,
            deleted=False,
            tags=saved_tags,
        )

    def replace_essay_tasks(self, question_id: int, revision: str, parts: list[dict]) -> QuestionWriteResult:
        from question_bank.services.essay_tasks import save_tasks
        with connect(self.db_path, data_root=self.data_root, update_read_models=False) as conn:
            conn.execute("BEGIN IMMEDIATE")
            current = question_revision(conn, question_id)
            if current is None:
                raise QuestionWriteNotFound("Question not found")
            if current != revision:
                raise QuestionWriteConflict(current)
            save_tasks(conn, self.db_path, question_id, parts, source="manual", data_root=self.data_root)
            return QuestionWriteResult(question_id, question_revision(conn, question_id), False,
                tuple(tag for tag in _load_current_tags(conn, question_id) if tag.tag_type in ALLOWED_TAG_TYPES))

    def fill_skill_link(
        self, question_id: int, *, expected_revision: str, evidence_version_id: str,
        graph_release_id: str, part_id: str, point_id: str, skill_key: str,
    ) -> QuestionWriteResult:
        """Append a single direct key step without rewriting criteria or exam snapshots."""
        from question_bank.services.question_read_service import QuestionBankReadService
        from question_bank.services.repair_preview import manual_skill_points, repair_preview
        from question_bank.solution_evidence.contracts import requires_key_step
        from question_bank.solution_evidence.knowledge_links import (
            LINK_JOB_KIND, TEACHER_KIND, carry_forward_effective_links, replace_point_links,
            reviewed_skill_points,
        )
        from question_bank.solution_evidence.part_assessments import load_profiles

        with connect(self.db_path, data_root=self.data_root, projection_write_kind='materials') as conn:
            conn.execute("BEGIN IMMEDIATE")
            reader = QuestionBankReadService(self.db_path, data_root=self.data_root)
            if not reader.has_active_question(question_id):
                raise QuestionWriteNotFound("Question not found")
            current = question_revision(conn, question_id)
            active = conn.execute("SELECT release_id FROM knowledge_graph_releases WHERE status='active'").fetchone()
            if current != expected_revision or not active or active[0] != graph_release_id:
                raise QuestionWriteConflict(current)
            if not skill_key.startswith('sk_') or not conn.execute(
                "SELECT 1 FROM knowledge_graph_node_profiles WHERE release_id=? AND stable_key=? AND status='active'",
                (graph_release_id, skill_key),
            ).fetchone():
                raise ValueError("Unknown key step")
            # A teacher may still complete an old protected point explicitly.
            # Eligibility is independent of the daily material-repair queue.
            reserve = repair_preview(reader, 'all', [question_id], response_mode='reserve')
            item = next(iter(reserve['items']), {})
            if (item.get('evidence_version_id') != evidence_version_id
                    or (part_id, point_id) not in manual_skill_points(item)):
                raise QuestionWriteConflict(current)
            profile = load_profiles(self.db_path, [question_id], connection=conn, data_root=self.data_root,
                                    verify_source=True).get(question_id, {})
            if not profile.get('available') or profile['evidence_version_id'] != evidence_version_id:
                raise QuestionWriteConflict(current)
            parts = [part for part in profile['evidence']['parts'] for point in part['evidence_points']
                     if point['evidence_point_id'] == point_id]
            if (len(parts) != 1 or parts[0]['part_id'] != part_id or not requires_key_step(parts[0])
                    or point_id in reviewed_skill_points(conn, [question_id]).get(evidence_version_id, {})):
                raise QuestionWriteConflict(current)
            links = load_point_links(self.db_path, [evidence_version_id], graph_release_id, connection=conn)
            existing = links.get(evidence_version_id, {}).get(point_id, ())
            if any(link.stable_key.startswith('sk_') and link.resolution_status == 'resolved' for link in existing):
                raise QuestionWriteConflict(current)

            carry_forward_effective_links(conn, db_path=self.db_path, question_id=question_id,
                evidence_version_id=evidence_version_id, graph_release_id=graph_release_id, skip_points=())
            # The reader gives a point's link_job group precedence. Append to
            # that group if present so none of its other links are hidden.
            source = LINK_JOB_KIND if any(link.source_kind == LINK_JOB_KIND for link in existing) else TEACHER_KIND
            replace_point_links(conn, question_id=question_id, evidence_version_id=evidence_version_id,
                graph_release_id=graph_release_id, source_kind=source, source_reference='teacher_skill_review',
                replace=False, data_root=self.data_root, points=[{
                    'part_id': part_id, 'evidence_point_id': point_id,
                    'links': [{'term_id': skill_key, 'stable_key': skill_key, 'role': 'direct', 'weight': 1.0}],
                }])
            return QuestionWriteResult(question_id, question_revision(conn, question_id), False,
                tuple(tag for tag in _load_current_tags(conn, question_id) if tag.tag_type in ALLOWED_TAG_TYPES))

    def replace_question_types(
        self, question_id: int, *, expected_revision: str,
        primary_type_key: str, secondary_type_keys: Iterable[str] = (),
    ) -> QuestionWriteResult:
        with connect(self.db_path, data_root=self.data_root, projection_write_kind='materials') as conn:
            conn.execute("BEGIN IMMEDIATE")
            state = _load_question_state(conn, question_id)
            if state is None or bool(state["is_deleted"]):
                raise QuestionWriteNotFound("Question not found")
            current = question_revision(conn, question_id)
            if expected_revision != current:
                raise QuestionWriteConflict(current)
            resolver = CurrentKnowledgeResolver.from_connection(conn)
            from question_bank.solution_evidence.part_assessments import load_profiles
            profile = load_profiles(self.db_path, [question_id], connection=conn, data_root=self.data_root, verify_source=True).get(question_id, {})
            sync_question_type_labels(conn, question_id, primary_type_key,
                secondary_type_keys, resolver, source="manual",
                expected_evidence_version_id=str(profile['evidence_version_id']) if profile.get('available') else '',
                data_root=self.data_root)
            updated = question_revision(conn, question_id)
            return QuestionWriteResult(question_id, updated, False,
                                       tuple(tag for tag in _load_current_tags(conn, question_id) if tag.tag_type in ALLOWED_TAG_TYPES))

    def add_tags(
        self,
        question_id: int,
        *,
        tags: Iterable[ConfirmedQuestionTag],
    ) -> QuestionWriteResult:
        """Add teacher-confirmed tags without replacing unrelated current tags."""

        additions = _normalize_tags(tags)
        question_id = int(question_id)
        with connect(self.db_path, data_root=self.data_root, projection_write_kind='materials') as conn:
            conn.execute("BEGIN IMMEDIATE")
            state = _load_question_state(conn, question_id)
            if state is None or bool(state["is_deleted"]):
                raise QuestionWriteNotFound("Question not found")
            current = _load_current_tags(conn, question_id)
            existing = {(tag.tag_type, tag.tag_value) for tag in current}
            missing = tuple(
                tag
                for tag in additions
                if (tag.tag_type, tag.tag_value) not in existing
            )
            current_revision = question_revision(conn, question_id)
            assert current_revision is not None
            if not missing:
                return QuestionWriteResult(
                    question_id=question_id,
                    revision=current_revision,
                    deleted=False,
                    tags=current,
                )
            conn.executemany(
                """
                INSERT INTO question_tags (
                    question_id, tag_type, tag_value, confidence, source, model_name
                ) VALUES (?, ?, ?, ?, 'manual', NULL)
                """,
                [
                    (
                        question_id,
                        tag.tag_type,
                        tag.tag_value,
                        tag.confidence,
                    )
                    for tag in missing
                ],
            )
            _touch_question(conn, question_id)
            updated_revision = question_revision(conn, question_id)
            assert updated_revision is not None
            updated_tags = _load_current_tags(conn, question_id)

        return QuestionWriteResult(
            question_id=question_id,
            revision=updated_revision,
            deleted=False,
            tags=updated_tags,
        )

    def set_deleted(
        self,
        question_id: int,
        *,
        expected_revision: str,
        deleted: bool,
    ) -> QuestionWriteResult:
        question_id = int(question_id)
        desired = bool(deleted)
        with connect(self.db_path, data_root=self.data_root, projection_write_kind='materials') as conn:
            conn.execute("BEGIN IMMEDIATE")
            state = _load_question_state(conn, question_id)
            if state is None:
                raise QuestionWriteNotFound("Question not found")
            current_revision = question_revision(conn, question_id)
            assert current_revision is not None
            tags = _load_current_tags(conn, question_id)
            if bool(state["is_deleted"]) == desired:
                return QuestionWriteResult(
                    question_id=question_id,
                    revision=current_revision,
                    deleted=desired,
                    tags=tags,
                )
            if str(expected_revision) != current_revision:
                raise QuestionWriteConflict(current_revision)
            conn.execute(
                """
                UPDATE questions
                SET is_deleted = ?,
                    deleted_at = CASE
                        WHEN ? = 1 THEN strftime('%Y-%m-%d %H:%M:%f', 'now', 'localtime')
                        ELSE NULL
                    END,
                    updated_at = strftime('%Y-%m-%d %H:%M:%f', 'now', 'localtime')
                WHERE id = ?
                """,
                (int(desired), int(desired), question_id),
            )
            updated_revision = question_revision(conn, question_id)
            assert updated_revision is not None
        return QuestionWriteResult(
            question_id=question_id,
            revision=updated_revision,
            deleted=desired,
            tags=tags,
        )

    def stage_upload(self, *, filename: str, content: bytes) -> StagedImportUpload:
        if not content:
            raise ValueError("Question import upload is empty")
        if len(content) > self.max_upload_bytes:
            raise QuestionImportTooLarge("Question import upload is too large")
        safe_filename = _safe_client_filename(filename)
        suffix = Path(safe_filename).suffix.casefold()
        if suffix not in {".docx", ".pdf"}:
            raise QuestionImportTypeNotSupported(
                "Question import file type is not supported"
            )
        upload_id = uuid.uuid4().hex
        uploads_root = self._controlled_staging_path("uploads")
        uploads_root.mkdir(parents=True, exist_ok=True)
        temporary = Path(tempfile.mkdtemp(prefix=".upload-", dir=uploads_root))
        destination = uploads_root / upload_id
        digest = hashlib.sha256(content).hexdigest()
        upload = StagedImportUpload(
            upload_id=upload_id,
            filename=safe_filename,
            suffix=suffix,
            size=len(content),
            sha256=digest,
        )
        with track_storage_paths(self.data_root, temporary, destination):
            try:
                (temporary / f"source{suffix}").write_bytes(content)
                (temporary / "upload.json").write_text(
                    json.dumps(upload.to_dict(), ensure_ascii=False, sort_keys=True),
                    encoding="utf-8",
                )
                replace_with_retry(temporary, destination)
            except Exception:
                shutil.rmtree(temporary, ignore_errors=True)
                raise
        self._schedule_upload_recycle(upload_id)
        return upload

    async def stage_upload_stream(
        self,
        *,
        filename: str,
        chunks: AsyncIterable[bytes],
    ) -> StagedImportUpload:
        safe_filename = _safe_client_filename(filename)
        suffix = Path(safe_filename).suffix.casefold()
        if suffix not in {".docx", ".pdf"}:
            raise QuestionImportTypeNotSupported(
                "Question import file type is not supported"
            )
        upload_id = uuid.uuid4().hex
        uploads_root = self._controlled_staging_path("uploads")
        uploads_root.mkdir(parents=True, exist_ok=True)
        temporary = Path(tempfile.mkdtemp(prefix=".upload-", dir=uploads_root))
        destination = uploads_root / upload_id
        digest = hashlib.sha256()
        size = 0

        def write_chunk(handle: Any, chunk: bytes) -> None:
            # Disk writes and hashing run in the worker thread pool so a long
            # upload cannot stall the API event loop for other requests.
            digest.update(chunk)
            handle.write(chunk)

        with track_storage_paths(self.data_root, temporary, destination):
            try:
                with (temporary / f"source{suffix}").open("wb") as handle:
                    async for chunk in chunks:
                        if not chunk:
                            continue
                        size += len(chunk)
                        if size > self.max_upload_bytes:
                            raise QuestionImportTooLarge(
                                "Question import upload is too large"
                            )
                        await anyio.to_thread.run_sync(
                            write_chunk, handle, chunk
                        )
                if size == 0:
                    raise ValueError("Question import upload is empty")
                upload = StagedImportUpload(
                    upload_id=upload_id,
                    filename=safe_filename,
                    suffix=suffix,
                    size=size,
                    sha256=digest.hexdigest(),
                )
                (temporary / "upload.json").write_text(
                    json.dumps(upload.to_dict(), ensure_ascii=False, sort_keys=True),
                    encoding="utf-8",
                )
                await anyio.to_thread.run_sync(replace_with_retry, temporary, destination)
            except Exception:
                shutil.rmtree(temporary, ignore_errors=True)
                raise
        self._schedule_upload_recycle(upload_id)
        return upload

    def upload_part(self, filename: str, size: int, digest: str, token: str,
                    offset: int, chunk: bytes) -> dict:
        """Probe with an empty body. Only publish a fully verified upload."""
        from question_bank.atomic_files import write_json_atomic
        safe = _safe_client_filename(filename)
        suffix = Path(safe).suffix.casefold()
        if (suffix not in {".docx", ".pdf"} or not 0 < size <= self.max_upload_bytes
                or not re.fullmatch("[0-9a-f]{64}", digest)
                or (token and not re.fullmatch("[0-9a-f]{32}", token))
                or not 0 <= offset <= size or len(chunk) > min(4 * 1024**2, size - offset)):
            raise ValueError("invalid chunk")
        if not token:
            if chunk:
                raise ValueError("missing token")
            token = uuid.uuid4().hex
            root = self._controlled_staging_path("uploads", token)
            root.mkdir(parents=True)
            upload = StagedImportUpload(upload_id=token, filename=safe, suffix=suffix,
                                        size=size, sha256=digest)
            with track_storage_paths(self.data_root, root):
                write_json_atomic(root / "upload.json", {**upload.to_dict(), "partial": True})
            self._schedule_upload_recycle(token)
            return {"token": token, "offset": 0}
        manifest = self._controlled_staging_path("uploads", token, "upload.json")
        path = self._controlled_staging_path("uploads", token, f"source{suffix}")
        with _shared_request_lock(manifest), track_storage_paths(self.data_root, path, manifest):
            meta = json.loads(manifest.read_text(encoding="utf-8"))
            if (meta.get("upload_id") != token or meta.get("filename") != safe or meta.get("size") != size
                    or meta.get("sha256") != digest or meta.get("payload_recycled_at")
                    or meta.get("archived_source")):
                raise ValueError("upload changed")
            current = path.stat().st_size if path.exists() else 0
            if meta.get("partial") and chunk and offset == current:
                with path.open("ab") as target:
                    target.write(chunk)
                current += len(chunk)
            if current == size and meta.get("partial"):
                if _file_size_and_sha256(path) != (size, digest):
                    raise ValueError("upload checksum mismatch")
                meta.pop("partial")
                write_json_atomic(manifest, meta)
            return {"token": token, "offset": current}

    def _schedule_upload_recycle(self, upload_id: str) -> None:
        schedule_storage_reclaim(
            self.data_root, "import_uploads", upload_id,
            (datetime.now() + _IMPORT_UPLOAD_RETENTION).timestamp(),
        )

    def create_import_request(self, *, upload_id: str) -> QuestionImportRequest:
        upload, _source_path = self._load_staged_upload(upload_id)

        request = QuestionImportRequest(
            request_id=hashlib.sha256(
                f"question-import:{upload.upload_id}".encode("ascii")
            ).hexdigest()[:32],
            upload_id=upload.upload_id,
            filename=upload.filename,
            size=upload.size,
            sha256=upload.sha256,
        )
        requests_root = self._controlled_staging_path("requests")
        requests_root.mkdir(parents=True, exist_ok=True)
        destination = requests_root / f"{request.request_id}.json"
        with _shared_request_lock(destination):
            if destination.exists():
                return _load_existing_import_request(destination, request)
            temporary = requests_root / f".{request.request_id}.{uuid.uuid4().hex}.tmp"
            with track_storage_paths(self.data_root, temporary, destination):
                try:
                    temporary.write_text(
                        json.dumps(request.to_dict(), ensure_ascii=False, sort_keys=True),
                        encoding="utf-8",
                    )
                    os.replace(temporary, destination)
                except Exception:
                    temporary.unlink(missing_ok=True)
                    raise
        return request

    def load_import_resource(self, request_id: str) -> QuestionImportResource:
        normalized_request_id = str(request_id).strip().casefold()
        if re.fullmatch(r"[0-9a-f]{32}", normalized_request_id) is None:
            raise QuestionImportUploadNotFound("Question import request not found")
        request_path = self._controlled_staging_path(
            "requests", f"{normalized_request_id}.json"
        )
        try:
            payload = json.loads(request_path.read_text(encoding="utf-8"))
            upload, source_path = self._load_staged_upload(str(payload["upload_id"]))
            expected_request_id = hashlib.sha256(
                f"question-import:{upload.upload_id}".encode("ascii")
            ).hexdigest()[:32]
            if normalized_request_id != expected_request_id:
                raise QuestionImportUploadNotFound(
                    "Question import request not found"
                )
            expected = QuestionImportRequest(
                request_id=expected_request_id,
                upload_id=upload.upload_id,
                filename=upload.filename,
                size=upload.size,
                sha256=upload.sha256,
            )
        except (
            OSError,
            KeyError,
            TypeError,
            ValueError,
            json.JSONDecodeError,
            QuestionImportUploadNotFound,
        ) as exc:
            raise QuestionImportUploadNotFound(
                "Question import request not found"
            ) from exc
        if payload != expected.to_dict():
            raise QuestionImportUploadNotFound("Question import request not found")
        return QuestionImportResource(
            request_id=expected.request_id,
            upload_id=upload.upload_id,
            filename=upload.filename,
            suffix=upload.suffix,
            size=upload.size,
            sha256=upload.sha256,
            source_path=source_path,
        )

    def _load_staged_upload(
        self,
        upload_id: str,
    ) -> tuple[StagedImportUpload, Path]:
        normalized_upload_id = str(upload_id).strip().casefold()
        if re.fullmatch(r"[0-9a-f]{32}", normalized_upload_id) is None:
            raise QuestionImportUploadNotFound("Question import upload not found")
        upload_root = self._controlled_staging_path("uploads", normalized_upload_id)
        manifest_path = upload_root / "upload.json"
        with _shared_request_lock(manifest_path):
            try:
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                if manifest.get("partial"):
                    raise ValueError("upload is not complete")
                raw_filename = str(manifest["filename"])
                safe_filename = _safe_client_filename(raw_filename)
                upload = StagedImportUpload(
                    upload_id=str(manifest["upload_id"]),
                    filename=safe_filename,
                    suffix=str(manifest["suffix"]),
                    size=int(manifest["size"]),
                    sha256=str(manifest["sha256"]),
                )
                if manifest.get("archived_source"):
                    source_path = self._import_archive_path(manifest["archived_source"])
                else:
                    source_path = upload_root / f"source{upload.suffix}"
                actual_size, actual_sha256 = _file_size_and_sha256(source_path)
            except (OSError, KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
                raise QuestionImportUploadNotFound(
                    "Question import upload not found"
                ) from exc
            if (
                upload.upload_id != normalized_upload_id
                or upload.filename != raw_filename
                or upload.suffix not in {".docx", ".pdf"}
                or Path(upload.filename).suffix.casefold() != upload.suffix
                or actual_size != upload.size
                or actual_sha256 != upload.sha256
            ):
                raise QuestionImportUploadNotFound("Question import upload not found")
        return upload, source_path

    def release_import_upload(
        self,
        resource: QuestionImportResource,
        *,
        archived_source: str,
    ) -> bool:
        from backend.files.data_transfer_service import ensure_controlled_path

        upload_root = self._controlled_staging_path("uploads", resource.upload_id)
        manifest_path = upload_root / "upload.json"
        source_path = upload_root / f"source{resource.suffix}"
        with _shared_request_lock(manifest_path):
            temporary = upload_root / f".upload.{uuid.uuid4().hex}.tmp"
            with track_storage_paths(self.data_root, temporary, manifest_path, source_path):
                try:
                    ensure_controlled_path(source_path, self.data_root)
                    ensure_controlled_path(self.data_root / archived_source, self.data_root)
                    archive = self._import_archive_path(archived_source)
                    if archive.suffix.casefold() != resource.suffix:
                        return False
                    if _file_size_and_sha256(archive) != (resource.size, resource.sha256):
                        return False
                    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                    manifest["archived_source"] = archive.relative_to(
                        self.data_root.resolve()
                    ).as_posix()
                    temporary.write_text(
                        json.dumps(manifest, ensure_ascii=False, sort_keys=True),
                        encoding="utf-8",
                    )
                    # The source reference must survive a restart before its upload is removed.
                    os.replace(temporary, manifest_path)
                    source_path.unlink(missing_ok=True)
                    return True
                except (OSError, TypeError, ValueError):
                    LOGGER.warning("Question import upload retained for request %s", resource.request_id)
                    return False
                finally:
                    try:
                        temporary.unlink(missing_ok=True)
                    except OSError:
                        pass

    def recycle_stale_import_uploads(
        self,
        *,
        now: datetime | None = None,
        upload_ids: tuple[int | str, ...] | None = None,
        plan: ReclaimPass | None = None,
        imports_active: Callable[[], bool] | None = None,
    ) -> list[dict[str, Any]]:
        """Delete source files of unarchived uploads idle over 30 days.

        Keeps ``upload.json`` (marked with ``payload_recycled_at``) and every
        record under ``import_staging/requests/``; a later retry then fails
        through the normal ``QuestionImportUploadNotFound`` path. When called
        in the application, due uploads wait for active import jobs to settle.
        """
        from backend.files.data_transfer_service import ensure_controlled_path

        uploads_root = self._controlled_staging_path("uploads")
        current = now or datetime.now()
        recycled: list[dict[str, Any]] = []
        if upload_ids is None:
            entries = sorted(uploads_root.iterdir()) if uploads_root.is_dir() else ()
        else:
            entries = (uploads_root / str(upload_id) for upload_id in upload_ids)
        active = None
        for entry in entries:
            manifest_path = entry / "upload.json"
            try:
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            except (FileNotFoundError, NotADirectoryError, ValueError):
                continue
            except OSError:
                if plan is not None:
                    plan.failed.add(entry.name)
                continue
            if (not isinstance(manifest, dict)
                    or manifest.get("archived_source")
                    or str(manifest.get("upload_id") or "") != entry.name
                    or str(manifest.get("suffix") or "") not in {".docx", ".pdf"}):
                continue
            source_path = entry / f"source{manifest['suffix']}"
            try:
                source_stat = source_path.stat()
            except FileNotFoundError:
                continue
            except OSError:
                if plan is not None:
                    plan.failed.add(entry.name)
                continue
            due_at = datetime.fromtimestamp(source_stat.st_mtime) + _IMPORT_UPLOAD_RETENTION
            if current < due_at:
                if plan is not None:
                    plan.revisit_at(entry.name, due_at.timestamp())
                continue
            if active is None:
                active = imports_active is not None and imports_active()
            if active:
                if plan is not None:
                    plan.blocked.add(entry.name)
                continue
            with _shared_request_lock(manifest_path):
                temporary = entry / f".upload.{uuid.uuid4().hex}.tmp"
                with track_storage_paths(self.data_root, temporary, manifest_path, source_path):
                    try:
                        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                        if (not isinstance(manifest, dict)
                                or manifest.get("archived_source")
                                or str(manifest.get("upload_id") or "") != entry.name
                                or str(manifest.get("suffix") or "") not in {".docx", ".pdf"}):
                            continue
                        ensure_controlled_path(source_path, uploads_root)
                        manifest["payload_recycled_at"] = datetime.now().isoformat()
                        temporary.write_text(
                            json.dumps(manifest, ensure_ascii=False, sort_keys=True),
                            encoding="utf-8",
                        )
                        # The recycle record must survive a restart before the copy is removed.
                        os.replace(temporary, manifest_path)
                        source_path.unlink(missing_ok=True)
                        recycled.append(
                            {"upload_id": entry.name, "freed_bytes": source_stat.st_size}
                        )
                    except FileNotFoundError:
                        continue
                    except (OSError, TypeError, ValueError) as exc:
                        LOGGER.warning(
                            "Question import upload recycle skipped for %s", entry.name
                        )
                        if plan is not None and isinstance(exc, OSError):
                            plan.failed.add(entry.name)
                    finally:
                        try:
                            temporary.unlink(missing_ok=True)
                        except OSError:
                            pass
        return recycled

    def _import_archive_path(self, stored_path: str) -> Path:
        raw_root = (self.data_root / "question_bank" / "raw_papers").resolve()
        raw_root.relative_to(self.data_root.resolve())
        source = (self.data_root / stored_path).resolve()
        source.relative_to(raw_root)
        if source.suffix.casefold() not in {".docx", ".pdf"}:
            raise ValueError("Question import archive type is not supported")
        return source

    def _controlled_staging_path(self, *parts: str) -> Path:
        self.data_root.mkdir(parents=True, exist_ok=True)
        canonical_root = self.data_root.resolve()
        target = self.data_root.joinpath(
            "question_bank",
            "import_staging",
            *parts,
        )
        resolved = target.resolve(strict=False)
        # Concurrent directory creation can leave a Windows extended-length
        # prefix on only one of the two paths. Compare directory identity then.
        if not resolved.is_relative_to(canonical_root) and not (
            os.name == "nt" and any(parent.is_dir() and parent.samefile(canonical_root) for parent in resolved.parents)
        ):
            raise QuestionImportStorageForbidden(
                "Question import storage is outside the data root"
            )
        return target


def _normalize_tags(
    tags: Iterable[ConfirmedQuestionTag],
) -> tuple[ConfirmedQuestionTag, ...]:
    normalized: list[ConfirmedQuestionTag] = []
    seen: set[tuple[str, str]] = set()
    for item in tags:
        tag_type = str(item.tag_type).strip()
        # skill 是读取层的展示类型；写回时仍按 knowledge_point 存储。
        if tag_type == "skill":
            tag_type = "knowledge_point"
        tag_value = str(item.tag_value).strip()
        if tag_type not in ALLOWED_TAG_TYPES:
            raise ValueError("Unsupported question tag type")
        if not tag_value:
            raise ValueError("Question tag value is required")
        if len(tag_value) > MAX_TAG_LENGTH:
            raise ValueError("Question tag value is too long")
        key = (tag_type, tag_value)
        if key in seen:
            continue
        seen.add(key)
        confidence = item.confidence
        if confidence is not None:
            confidence = float(confidence)
            if not 0.0 <= confidence <= 1.0:
                raise ValueError("Question tag confidence is out of range")
        normalized.append(ConfirmedQuestionTag(tag_type, tag_value, confidence))
    return tuple(normalized)


def _normalize_paper_metadata(
    metadata: PaperMetadataUpdate,
) -> PaperMetadataUpdate:
    title = str(metadata.title or "").strip()
    if not title:
        raise ValueError("Paper title is required")
    if len(title) > 255:
        raise ValueError("Paper title is too long")

    def optional(value: object, *, max_length: int) -> str | None:
        clean = str(value or "").strip()
        if len(clean) > max_length:
            raise ValueError("Paper metadata value is too long")
        return clean or None

    return PaperMetadataUpdate(
        title=title,
        year=optional(metadata.year, max_length=24),
        province=optional(metadata.province, max_length=48),
        city=optional(metadata.city, max_length=48),
        district=optional(metadata.district, max_length=48),
        exam_type=optional(metadata.exam_type, max_length=48),
        grade=optional(metadata.grade, max_length=48),
        semester=optional(metadata.semester, max_length=48),
        folder_name=optional(metadata.folder_name, max_length=80),
        textbook_version=optional(
            metadata.textbook_version,
            max_length=100,
        ),
    )


def _load_paper_metadata(
    conn: sqlite3.Connection,
    paper_id: int,
) -> sqlite3.Row | None:
    return conn.execute(
        """
        SELECT
            id, title, year, province, city, district, exam_type, grade,
            semester, folder_name, textbook_version, updated_at, year_confirmed, is_exam_reference, source_file
        FROM papers
        WHERE id = ?
          AND COALESCE(import_status, '') <> 'deleted'
        """,
        (int(paper_id),),
    ).fetchone()


def _load_paper_state(
    conn: sqlite3.Connection,
    paper_id: int,
) -> sqlite3.Row | None:
    return conn.execute(
        """
        SELECT
            id, import_status, updated_at, deleted_at,
            deleted_from_status, delete_operation_id
        FROM papers
        WHERE id = ?
        """,
        (int(paper_id),),
    ).fetchone()


def _paper_row_is_deleted(row: sqlite3.Row) -> bool:
    return str(row["import_status"] or "") == "deleted"


def _paper_state_result(
    conn: sqlite3.Connection,
    row: sqlite3.Row,
    *,
    desired: bool,
) -> PaperStateWriteResult:
    affected_question_count = 0
    operation_id = str(row["delete_operation_id"] or "")
    if desired and operation_id:
        count_row = conn.execute(
            """
            SELECT COUNT(*)
            FROM questions
            WHERE paper_id = ?
              AND paper_delete_operation_id = ?
            """,
            (int(row["id"]), operation_id),
        ).fetchone()
        affected_question_count = int(count_row[0] or 0)
    return PaperStateWriteResult(
        id=int(row["id"]),
        deleted=desired,
        import_status=str(row["import_status"] or ""),
        updated_at=str(row["updated_at"] or ""),
        affected_question_count=affected_question_count,
    )


def _paper_metadata_result(row: sqlite3.Row) -> PaperMetadataWriteResult:
    return PaperMetadataWriteResult(
        id=int(row["id"]),
        title=str(row["title"] or ""),
        year=_optional_row_text(row["year"]),
        province=_optional_row_text(row["province"]),
        city=_optional_row_text(row["city"]),
        district=_optional_row_text(row["district"]),
        exam_type=_optional_row_text(row["exam_type"]),
        grade=_optional_row_text(row["grade"]),
        semester=_optional_row_text(row["semester"]),
        folder_name=_optional_row_text(row["folder_name"]),
        textbook_version=_optional_row_text(row["textbook_version"]),
        updated_at=str(row["updated_at"] or ""),
    )


def _optional_row_text(value: object) -> str | None:
    clean = str(value or "").strip()
    return clean or None


def _changed_paper_metadata(
    current: PaperMetadataWriteResult,
    target: PaperMetadataUpdate,
) -> set[str]:
    return {
        field for field in (
            "title",
            "year",
            "province",
            "city",
            "district",
            "exam_type",
            "grade",
            "semester",
            "folder_name",
            "textbook_version",
        ) if getattr(current, field) != getattr(target, field)
    }


def _next_paper_updated_at(current: str) -> str:
    now = datetime.now()
    try:
        current_time = datetime.fromisoformat(str(current))
    except ValueError:
        current_time = None
    if current_time is not None and now <= current_time:
        now = current_time + timedelta(microseconds=1)
    return now.strftime("%Y-%m-%d %H:%M:%S.%f")


def _load_question_state(
    conn: sqlite3.Connection,
    question_id: int,
) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT id, is_deleted, updated_at FROM questions WHERE id = ?",
        (question_id,),
    ).fetchone()


def _is_exact_manual_tag_state(
    conn: sqlite3.Connection,
    question_id: int,
    target: tuple[ConfirmedQuestionTag, ...],
) -> bool:
    rows = conn.execute(
        """
        SELECT tag_type, tag_value, confidence, source, model_name
        FROM question_tags
        WHERE question_id = ? AND tag_type <> ?
        ORDER BY id
        """,
        (question_id, PROGRESS_FLOOR_TAG),
    ).fetchall()
    current = tuple(
        ConfirmedQuestionTag(
            str(row["tag_type"]),
            str(row["tag_value"]),
            float(row["confidence"]) if row["confidence"] is not None else None,
        )
        for row in rows
    )
    order_key = lambda tag: (
        tag.tag_type,
        tag.tag_value,
        -1.0 if tag.confidence is None else tag.confidence,
    )
    return sorted(current, key=order_key) == sorted(target, key=order_key) and all(
        row["source"] == "manual" and row["model_name"] is None for row in rows
    )


def _load_current_tags(
    conn: sqlite3.Connection,
    question_id: int,
) -> tuple[ConfirmedQuestionTag, ...]:
    rows = conn.execute(
        """
        SELECT tag_type, tag_value, confidence
        FROM question_tags
        WHERE question_id = ?
        ORDER BY id
        """,
        (question_id,),
    ).fetchall()
    return tuple(
        ConfirmedQuestionTag(
            str(row["tag_type"]),
            str(row["tag_value"]),
            float(row["confidence"]) if row["confidence"] is not None else None,
        )
        for row in rows
    )


def _touch_question(conn: sqlite3.Connection, question_id: int) -> None:
    conn.execute(
        """
        UPDATE questions
        SET updated_at = strftime('%Y-%m-%d %H:%M:%f', 'now', 'localtime')
        WHERE id = ?
        """,
        (question_id,),
    )


def refresh_question_content_source(
    conn: sqlite3.Connection, db_path: Path, data_root: Path, question_id: int, *,
    compatible_type: bool = False,
) -> QuestionAnalysisInput | None:
    """Refresh saved eligibility in the transaction that changes question content."""
    from question_bank.services.duplicate_analysis_copy_service import upsert_content_index
    from question_bank.services.standard_difficulty import compatible_difficulty_content_hashes, invalidate_difficulty_source
    from question_bank.solution_evidence.knowledge_links import refresh_question_scope_summary
    from question_bank.solution_evidence.part_assessments import current_inputs, input_source_hashes
    from question_bank.solution_evidence.repository import SolutionEvidenceRepository
    from question_bank.training_criteria.analysis import source_content_hash_reuse
    from question_bank.training_criteria.versioning import TrainingCriterionModule

    with source_content_hash_reuse():
        question = current_inputs(db_path, [question_id], conn, data_root=data_root, load_failures={}).get(question_id)
        if compatible_type:
            return question
        evidence_hashes = ()
        difficulty_hashes = ()
        if question is not None:
            source = input_source_hashes(question)
            evidence_hashes = (source.current, *source.compatible, *(value for _, value in source.legacy))
            row = dict(conn.execute("SELECT * FROM questions WHERE id=?", (question_id,)).fetchone())
            difficulty_hashes = compatible_difficulty_content_hashes(row, analysis_input=question)
        TrainingCriterionModule(db_path, data_root=data_root).sync_source(
            question_id, question, connection=conn,
        )
        evidence_changed = SolutionEvidenceRepository(db_path, data_root=data_root).invalidate_source(
            question_id, compatible_hashes=evidence_hashes, connection=conn,
        )
        invalidate_difficulty_source(conn, question_id, compatible_fingerprints=difficulty_hashes)
        if evidence_changed:
            refresh_question_scope_summary(conn, question_id, db_path=db_path, data_root=data_root)
    upsert_content_index(conn, question_id=question_id, key="")
    conn.execute(
        "UPDATE question_error_patterns SET confirm_token='source-stale' "
        "WHERE question_id=? AND source='ai_predicted'",
        (question_id,),
    )
    return question


def _safe_client_filename(filename: str) -> str:
    normalized = str(filename).replace("\\", "/")
    safe = normalized.rsplit("/", 1)[-1].strip()
    if not safe or safe in {".", ".."}:
        raise ValueError("Question import filename is required")
    return safe


def _load_existing_import_request(
    path: Path,
    expected: QuestionImportRequest,
) -> QuestionImportRequest:
    try:
        existing = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise QuestionImportUploadNotFound(
            "Question import request is invalid"
        ) from exc
    if existing != expected.to_dict():
        raise QuestionImportUploadNotFound("Question import request is invalid")
    return expected


def _shared_request_lock(path: Path) -> threading.Lock:
    key = os.path.normcase(str(path.resolve(strict=False)))
    with _REQUEST_LOCKS_GUARD:
        return _REQUEST_LOCKS.setdefault(key, threading.Lock())


def _file_size_and_sha256(path: Path) -> tuple[int, str]:
    digest = hashlib.sha256()
    size = 0
    with path.open("rb") as handle:
        while chunk := handle.read(1024 * 1024):
            size += len(chunk)
            digest.update(chunk)
    return size, digest.hexdigest()


def _normalize_paper_delete_selections(
    selections: Iterable[PaperPermanentDeleteSelection],
) -> tuple[PaperPermanentDeleteSelection, ...]:
    normalized = tuple(
        PaperPermanentDeleteSelection(
            id=int(selection.id),
            expected_updated_at=str(selection.expected_updated_at or "").strip(),
        )
        for selection in selections
    )
    if not normalized or any(
        selection.id <= 0 or not selection.expected_updated_at
        for selection in normalized
    ):
        raise ValueError("Permanent paper deletion selection is invalid")
    if len({selection.id for selection in normalized}) != len(normalized):
        raise ValueError("Permanent paper deletion selection contains duplicates")
    return normalized


def _load_paper_delete_rows(
    conn: sqlite3.Connection,
    paper_ids: tuple[int, ...],
) -> list[sqlite3.Row]:
    placeholders = ",".join("?" for _ in paper_ids)
    rows = conn.execute(
        f"SELECT id, source_file, import_status, updated_at FROM papers "
        f"WHERE id IN ({placeholders}) ORDER BY id",
        paper_ids,
    ).fetchall()
    if len(rows) != len(paper_ids):
        raise PaperStateNotFound("Paper not found")
    return list(rows)


def _paper_delete_scope(
    conn: sqlite3.Connection,
    paper_ids: tuple[int, ...],
) -> _PaperDeleteScope:
    placeholders = ",".join("?" for _ in paper_ids)
    hosted = {
        int(row[0])
        for row in conn.execute(
            f"SELECT id FROM questions WHERE paper_id IN ({placeholders})",
            paper_ids,
        ).fetchall()
    }
    rehomes: dict[int, _QuestionRehome] = {}
    for row in conn.execute(
        f"""SELECT occ.id AS occurrence_id,occ.question_id,occ.paper_id,
                   occ.question_number,q.paper_id AS original_paper_id,
                   q.question_number AS original_question_number
            FROM questions q JOIN paper_question_occurrences occ ON occ.question_id=q.id
            WHERE q.paper_id IN ({placeholders}) AND occ.paper_id NOT IN ({placeholders})
            ORDER BY occ.question_id,occ.paper_id,occ.id""",
        (*paper_ids, *paper_ids),
    ).fetchall():
        question_id = int(row["question_id"])
        if question_id not in rehomes:
            rehomes[question_id] = _QuestionRehome(
                question_id=question_id,
                paper_id=int(row["paper_id"]),
                occurrence_id=int(row["occurrence_id"]),
                question_number=str(row["question_number"]),
                original_paper_id=int(row["original_paper_id"]),
                original_question_number=str(row["original_question_number"]),
            )
    involved = hosted | {
        int(row[0]) for row in conn.execute(
            f"SELECT DISTINCT question_id FROM paper_question_occurrences "
            f"WHERE paper_id IN ({placeholders})", paper_ids,
        ).fetchall()
    }
    deleted = hosted - rehomes.keys()
    return _PaperDeleteScope(
        paper_ids=paper_ids,
        delete_question_ids=tuple(sorted(deleted)),
        retained_question_ids=tuple(sorted(involved - deleted)),
        rehomes=tuple(rehomes.values()),
    )


def _table_exists(conn: sqlite3.Connection, table: str) -> bool:
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
        (table,),
    ).fetchone() is not None


@dataclass
class _PaperDatabaseDeleteCounts:
    questions: int = 0
    tags: int = 0
    analysis: int = 0
    training: int = 0
    graph: int = 0

    def record(self, table: str, affected: int) -> None:
        count = max(0, int(affected))
        if table == "questions":
            self.questions += count
        elif table == "question_tags":
            self.tags += count
        elif (
            table == "question_analysis_items"
            or table == "question_solution_evidence_versions"
            or table.startswith("training_criterion_")
        ):
            self.analysis += count
        elif table in {"training_set_items", "training_task_items"}:
            self.training += count
        elif table == "grading_question_links":
            self.graph += count

    def as_dict(self) -> dict[str, int]:
        return {
            "questions": self.questions,
            "tags": self.tags,
            "analysis": self.analysis,
            "training": self.training,
            "graph": self.graph,
        }


@dataclass(frozen=True)
class _IncomingForeignKey:
    child_table: str
    child_column: str
    parent_table: str
    parent_column: str
    on_delete: str
    nullable: bool


def _quote_sqlite_identifier(value: str) -> str:
    text = str(value or "")
    if not text or "\x00" in text:
        raise PaperPermanentDeleteDependencyConflict(
            "Question-bank dependency metadata is invalid"
        )
    return '"' + text.replace('"', '""') + '"'


def _incoming_foreign_keys(
    conn: sqlite3.Connection,
    parent_table: str,
) -> tuple[_IncomingForeignKey, ...]:
    dependencies: list[_IncomingForeignKey] = []
    for row in conn.execute("""SELECT child.name AS child_table,fk.id,fk.seq,fk."from" AS child_column,
    fk."to" AS parent_column,fk.on_delete,info.name AS column_name,info."notnull" AS not_null,info.pk,
    COUNT(*) OVER (PARTITION BY child.name,fk.id) AS parts
    FROM sqlite_master child JOIN pragma_foreign_key_list(child.name) fk
    LEFT JOIN pragma_table_info(child.name) info ON info.name=fk."from"
    WHERE child.type='table' AND child.name NOT LIKE 'sqlite_%' AND fk."table"=?
    ORDER BY child.name,fk.id,fk.seq""", (parent_table,)):
        if row["parts"] != 1 or row["seq"] != 0:
            raise PaperPermanentDeleteDependencyConflict(
                "Composite question-bank dependencies cannot be deleted safely"
            )
        if row["column_name"] is None:
            raise PaperPermanentDeleteDependencyConflict(
                "Question-bank dependency metadata is incomplete"
            )
        dependencies.append(_IncomingForeignKey(
            child_table=str(row["child_table"]),
            child_column=str(row["child_column"]),
            parent_table=parent_table,
            parent_column=str(row["parent_column"] or "id"),
            on_delete=str(row["on_delete"] or "NO ACTION").upper(),
            nullable=not bool(row["not_null"]) and not bool(row["pk"]),
        ))
    return tuple(dependencies)


def _dependency_action(dependency: _IncomingForeignKey) -> str:
    if dependency.on_delete == "CASCADE":
        return "delete"
    if dependency.on_delete == "SET NULL":
        return "set_null"
    if dependency.on_delete not in {"NO ACTION", "RESTRICT"}:
        raise PaperPermanentDeleteDependencyConflict(
            "Question-bank dependency uses an unsupported delete rule"
        )
    if (
        dependency.parent_table == "papers"
        and dependency.child_table == "questions"
        and dependency.child_column == "paper_id"
    ):
        return "delete"
    return "set_null" if dependency.nullable else "delete"


def _selected_column_values(
    conn: sqlite3.Connection,
    *,
    table: str,
    selected_column: str,
    selected_values: tuple[object, ...],
    projected_column: str,
) -> tuple[object, ...]:
    if not selected_values:
        return ()
    placeholders = ",".join("?" for _ in selected_values)
    table_sql = _quote_sqlite_identifier(table)
    selected_sql = _quote_sqlite_identifier(selected_column)
    projected_sql = _quote_sqlite_identifier(projected_column)
    return tuple(
        row[0]
        for row in conn.execute(
            f"SELECT DISTINCT {projected_sql} FROM {table_sql} "
            f"WHERE {selected_sql} IN ({placeholders}) "
            f"AND {projected_sql} IS NOT NULL",
            selected_values,
        ).fetchall()
    )


def _delete_selected_rows(
    conn: sqlite3.Connection,
    *,
    table: str,
    selected_column: str,
    selected_values: tuple[object, ...],
    counts: _PaperDatabaseDeleteCounts,
    active: set[tuple[str, str, tuple[object, ...]]],
) -> None:
    if not selected_values:
        return
    selection = (table, selected_column, selected_values)
    if selection in active:
        raise PaperPermanentDeleteDependencyConflict(
            "Question-bank dependencies contain an unsafe delete cycle"
        )
    active.add(selection)
    try:
        for dependency in _incoming_foreign_keys(conn, table):
            parent_values = _selected_column_values(
                conn,
                table=table,
                selected_column=selected_column,
                selected_values=selected_values,
                projected_column=dependency.parent_column,
            )
            if not parent_values:
                continue
            child_table_sql = _quote_sqlite_identifier(
                dependency.child_table
            )
            child_column_sql = _quote_sqlite_identifier(
                dependency.child_column
            )
            placeholders = ",".join("?" for _ in parent_values)
            action = _dependency_action(dependency)
            if action == "set_null":
                cursor = conn.execute(
                    f"UPDATE {child_table_sql} SET {child_column_sql} = NULL "
                    f"WHERE {child_column_sql} IN ({placeholders})",
                    parent_values,
                )
                counts.record(dependency.child_table, cursor.rowcount)
                continue
            _delete_selected_rows(
                conn,
                table=dependency.child_table,
                selected_column=dependency.child_column,
                selected_values=parent_values,
                counts=counts,
                active=active,
            )
        table_sql = _quote_sqlite_identifier(table)
        selected_sql = _quote_sqlite_identifier(selected_column)
        placeholders = ",".join("?" for _ in selected_values)
        cursor = conn.execute(
            f"DELETE FROM {table_sql} "
            f"WHERE {selected_sql} IN ({placeholders})",
            selected_values,
        )
        counts.record(table, cursor.rowcount)
    finally:
        active.remove(selection)


def _rehome_surviving_questions(
    conn: sqlite3.Connection,
    paper_ids: tuple[int, ...],
    counts: _PaperDatabaseDeleteCounts | None = None,
) -> None:
    if not paper_ids:
        return
    _apply_paper_rehomes(conn, _paper_delete_scope(conn, paper_ids), counts)


def _apply_paper_rehomes(
    conn: sqlite3.Connection,
    scope: _PaperDeleteScope,
    counts: _PaperDatabaseDeleteCounts | None = None,
) -> None:
    paper_ids = scope.paper_ids
    placeholders = ",".join("?" for _ in paper_ids)
    for rehome in scope.rehomes:
        cursor = conn.execute(
            f"""
            UPDATE questions
            SET paper_id = ?, question_number = ?
            WHERE id = ? AND paper_id IN ({placeholders})
            """,
            [
                rehome.paper_id,
                rehome.question_number,
                rehome.question_id,
                *paper_ids,
            ],
        )
        if cursor.rowcount != 1:
            continue
        # 迁走的是规范题的托管位置，原卷中的出现关系必须保留供恢复。
        conn.execute(
            """INSERT OR IGNORE INTO paper_question_occurrences
               (paper_id, question_id, question_number) VALUES (?, ?, ?)""",
            (rehome.original_paper_id, rehome.question_id, rehome.original_question_number),
        )
        removed = conn.execute(
            """
            DELETE FROM paper_question_occurrences
            WHERE id = ?
            """,
            (rehome.occurrence_id,),
        )
        if counts is not None:
            counts.record("paper_question_occurrences", removed.rowcount)


def _execute_paper_database_delete(
    conn: sqlite3.Connection,
    scope: _PaperDeleteScope,
) -> dict[str, int]:
    counts = _PaperDatabaseDeleteCounts()
    _apply_paper_rehomes(conn, scope, counts)
    _delete_selected_rows(
        conn,
        table="papers",
        selected_column="id",
        selected_values=scope.paper_ids,
        counts=counts,
        active=set(),
    )
    return counts.as_dict()


def _paper_delete_path_text(value: object) -> str:
    text = str(value or "").strip()
    if not text or "\x00" in text:
        return ""
    normalized = ntpath.normpath(text).replace("\\", "/")
    if normalized.casefold().startswith("//?/unc/"):
        return "//" + normalized[8:]
    return normalized[4:] if normalized.startswith("//?/") else normalized


def _paper_delete_asset_relatives(value: object, root_key: str) -> tuple[str, ...]:
    normalized = _paper_delete_path_text(value)
    if not normalized:
        return ()
    lowered = normalized.casefold()
    parts = normalized.split("/")
    candidates: list[str] = []
    if lowered.startswith(root_key + "/"):
        candidates.append("/".join(parts[len(root_key.split("/")):]))
    elif not ntpath.isabs(normalized) and not ntpath.splitdrive(normalized)[0]:
        candidates.append(normalized)
    lowered_parts = [part.casefold() for part in parts]
    for marker in ("user_data", "data"):
        if marker in lowered_parts:
            candidates.append("/".join(parts[lowered_parts.index(marker) + 1:]))
    relatives: dict[str, str] = {}
    for candidate in candidates:
        if any(candidate.casefold().startswith(subdir + "/") for subdir in _PAPER_DELETE_ASSET_SUBDIRS):
            relatives.setdefault(candidate.casefold(), candidate)
    return tuple(relatives.values())


def _is_paper_delete_asset_path(data_root: Path, path: Path) -> bool:
    resolved = path.resolve(strict=False)
    for subdir in _PAPER_DELETE_ASSET_SUBDIRS:
        controlled_root = (data_root / subdir).resolve(strict=False)
        try:
            relative = resolved.relative_to(controlled_root)
        except ValueError:
            continue
        if relative.parts:
            return True
    return False


def _paper_delete_asset_candidates(
    conn: sqlite3.Connection,
    data_root: Path,
    paper_rows: list[sqlite3.Row],
    scope: _PaperDeleteScope,
) -> list[str]:
    raw_selected: list[object] = [row["source_file"] for row in paper_rows]
    raw_selected.extend(f"question_bank/rich_content/paper_{row['id']}.review.json" for row in paper_rows)
    deleted = json.dumps(scope.delete_question_ids)
    selected_questions = "IN (SELECT value FROM json_each(?))"
    if scope.delete_question_ids:
        for row in conn.execute(
            f"SELECT source_file,image_paths FROM questions WHERE id {selected_questions}",
            (deleted,),
        ).fetchall():
            raw_selected.append(row["source_file"])
            try:
                raw_selected.extend(json.loads(str(row["image_paths"] or "[]")))
            except (json.JSONDecodeError, TypeError):
                pass
        if _table_exists(conn, "question_previews"):
            for row in conn.execute(
                f"SELECT source_file,image_path FROM question_previews WHERE question_id {selected_questions}",
                (deleted,),
            ).fetchall():
                raw_selected.extend((row["source_file"], row["image_path"]))
        if _table_exists(conn, "question_content_revisions"):
            raw_selected.extend(row[0] for row in conn.execute(
                f"SELECT rich_content_path FROM question_content_revisions WHERE question_id {selected_questions}",
                (deleted,),
            ).fetchall())
        for question_id in scope.delete_question_ids:
            for suffix in (".json.gz", ".json"):
                raw_selected.append(f"question_bank/rich_content/question_{question_id}{suffix}")

    root = data_root.resolve(strict=False)
    root_key = _paper_delete_path_text(root).casefold().rstrip("/")
    selected: dict[str, str] = {}
    for value in raw_selected:
        relatives = _paper_delete_asset_relatives(value, root_key)
        if len(relatives) > 1:
            raise PaperPermanentDeleteStorageIncomplete("Selected paper file matches multiple controlled paths")
        if relatives:
            selected.setdefault(relatives[0].casefold(), relatives[0])
    return [selected[key] for key in sorted(selected)]


def _unreferenced_paper_files(conn: sqlite3.Connection, root: Path, candidates: list[str]) -> list[Path]:
    root_key = _paper_delete_path_text(root).casefold().rstrip("/")
    controlled_roots = tuple((root / subdir).resolve(strict=False) for subdir in _PAPER_DELETE_ASSET_SUBDIRS)
    selected: dict[str, Path] = {}
    for relative in candidates:
        if not isinstance(relative, str) or _paper_delete_asset_relatives(relative, root_key) != (relative,):
            raise PaperPermanentDeleteStorageIncomplete("Invalid paper deletion asset path")
        key = relative.casefold()
        path = root.joinpath(*relative.split("/"))
        resolved = path.resolve(strict=False)
        resolved_keys = {value.casefold() for value in _paper_delete_asset_relatives(resolved, root_key)}
        if (not resolved.is_relative_to(root) or resolved_keys != {key}
                or not any(resolved.is_relative_to(directory) for directory in controlled_roots)):
            raise PaperPermanentDeleteStorageIncomplete("Selected paper file has an ambiguous controlled path")
        if resolved.is_file():
            selected[key] = resolved
    if not selected:
        return []

    retained = [
        "SELECT source_file AS path FROM papers",
        "SELECT source_file FROM questions",
        "SELECT image.value FROM questions q,json_each(CASE WHEN json_valid(q.image_paths) "
        "THEN q.image_paths ELSE '[]' END) image WHERE image.type='text'",
    ]
    if _table_exists(conn, "question_previews"):
        retained.extend([
            "SELECT source_file FROM question_previews",
            "SELECT image_path FROM question_previews",
        ])
    if _table_exists(conn, "question_content_revisions"):
        retained.append("SELECT rich_content_path FROM question_content_revisions")
    if _table_exists(conn, "question_document_items"):
        retained.extend([
            "SELECT rich_content_path FROM question_document_items",
            "SELECT asset.value FROM question_document_items d,json_each(CASE "
            "WHEN json_valid(d.asset_paths_json) THEN d.asset_paths_json ELSE '[]' END) asset "
            "WHERE asset.type='text'",
        ])

    candidate_names = re.compile('|'.join(re.escape(path.name.casefold()) for path in selected.values()))

    def retained_asset_keys(value: object) -> str | None:
        if candidate_names.search(str(value or '').casefold()) is None:
            return None
        keys = [relative.casefold() for relative in _paper_delete_asset_relatives(value, root_key)
                if relative.casefold() in selected]
        return json.dumps(keys) if keys else None

    conn.create_function("paper_delete_asset_keys", 1, retained_asset_keys, deterministic=True)
    try:
        shared = {key for row in conn.execute(
            "WITH retained(path) AS (" + " UNION ALL ".join(retained) + ") "
            "SELECT DISTINCT paper_delete_asset_keys(retained.path) FROM retained "
            "WHERE paper_delete_asset_keys(retained.path) IS NOT NULL",
        ).fetchall() for key in json.loads(row[0])}
    finally:
        conn.create_function("paper_delete_asset_keys", 1, None)
    return [path for key, path in selected.items() if key not in shared]


def _remove_unreferenced_paper_files(
    db_path: Path,
    data_root: Path,
    candidates: list[str],
    asset_gate: Callable[[], AbstractContextManager[bool]],
) -> bool:
    with asset_gate() as can_remove:
        if not can_remove:
            return False
    with closing(sqlite3.connect(db_path, timeout=0)) as conn:
        generation = conn.execute("PRAGMA data_version").fetchone()[0]
        conn.execute("BEGIN")
        owned = _unreferenced_paper_files(conn, data_root.resolve(), candidates)
        conn.rollback()
        if not owned:
            return True
        # Check shared references outside the writer lock. A concurrent commit
        # invalidates the scan before any file is touched.
        with track_storage_paths(data_root, *owned), asset_gate() as can_remove:
            if not can_remove:
                return False
            try:
                conn.execute("BEGIN IMMEDIATE")
            except sqlite3.OperationalError as exc:
                if exc.sqlite_errorcode in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                    return False
                raise
            with conn:
                if conn.execute("PRAGMA data_version").fetchone()[0] != generation:
                    return False
                for path in owned:
                    if path.resolve(strict=False) != path:
                        raise PaperPermanentDeleteStorageIncomplete("Paper asset changed during cleanup")
                    path.unlink(missing_ok=True)
        return True

def _restore_staged_paper_files(
    entries: Iterable[tuple[Path, Path]], *, data_root: Path,
) -> None:
    entries = list(entries)
    with track_storage_paths(data_root, *(path for pair in entries for path in pair)):
        for source, staged in reversed(entries):
            if not staged.exists():
                continue
            source.parent.mkdir(parents=True, exist_ok=True)
            os.replace(staged, source)


def _recover_pending_paper_deletes(db_path: Path, data_root: Path) -> None:
    root = data_root / "question_bank" / ".paper-delete-staging"
    if not root.is_dir():
        return
    for operation in root.iterdir():
        if (
            not operation.is_dir()
            or operation.is_symlink()
            or re.fullmatch(r"[0-9a-f]{32}", operation.name) is None
        ):
            continue
        lock = _shared_request_lock(operation)
        if not lock.acquire(blocking=False):
            continue
        try:
            manifest_path = operation / "manifest.json"
            if not manifest_path.is_file() or manifest_path.is_symlink():
                continue
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            if not isinstance(manifest, dict):
                raise ValueError("Paper deletion recovery manifest is invalid")
            raw_paper_ids = manifest.get("paper_ids")
            if not isinstance(raw_paper_ids, list):
                raise ValueError("Paper deletion recovery paper ids are invalid")
            paper_ids = [int(value) for value in raw_paper_ids]
            if (
                not paper_ids
                or any(value <= 0 for value in paper_ids)
                or len(paper_ids) != len(set(paper_ids))
            ):
                raise ValueError("Paper deletion recovery has no paper ids")
            entries = _paper_delete_manifest_entries(
                manifest,
                data_root=data_root,
                staging_root=root,
                operation=operation,
            )
            placeholders = ",".join("?" for _ in paper_ids)
            with connect(db_path) as conn:
                remaining = int(conn.execute(
                    f"SELECT COUNT(*) FROM papers WHERE id IN ({placeholders})",
                    tuple(paper_ids),
                ).fetchone()[0])
            if remaining == len(paper_ids):
                if any(
                    source.exists() and staged.exists()
                    for source, staged in entries
                ):
                    raise PaperPermanentDeleteStorageIncomplete(
                        "Interrupted paper deletion would overwrite an existing file"
                    )
                _restore_staged_paper_files(entries, data_root=data_root)
            elif remaining != 0:
                raise PaperPermanentDeleteStorageIncomplete(
                    "Interrupted paper deletion has inconsistent database state"
                )
            with track_storage_paths(data_root, operation):
                shutil.rmtree(operation)
        except PaperPermanentDeleteStorageIncomplete:
            raise
        except Exception as exc:
            raise PaperPermanentDeleteStorageIncomplete(
                "Unable to recover interrupted paper deletion"
            ) from exc
        finally:
            lock.release()


def _relative_manifest_path(root: Path, path: Path) -> str:
    controlled_root = root.resolve(strict=False)
    resolved = path.resolve(strict=False)
    try:
        relative = resolved.relative_to(controlled_root)
    except ValueError as exc:
        raise PaperPermanentDeleteStorageIncomplete(
            "Paper deletion file is outside its controlled root"
        ) from exc
    if not relative.parts:
        raise PaperPermanentDeleteStorageIncomplete(
            "Paper deletion file path is invalid"
        )
    return relative.as_posix()


def _resolve_manifest_path(
    root: Path,
    value: object,
    *,
    require_relative: bool,
) -> Path:
    text = str(value or "").strip()
    if not text:
        raise ValueError("Paper deletion recovery path is empty")
    stored = Path(text)
    if require_relative and stored.is_absolute():
        raise ValueError("Paper deletion recovery path must be relative")
    candidate = stored if stored.is_absolute() else root / stored
    if candidate.is_symlink():
        raise ValueError("Paper deletion recovery path cannot be a symlink")
    controlled_root = root.resolve(strict=False)
    resolved = candidate.resolve(strict=False)
    try:
        relative = resolved.relative_to(controlled_root)
    except ValueError as exc:
        raise ValueError(
            "Paper deletion recovery path leaves its controlled root"
        ) from exc
    if not relative.parts:
        raise ValueError("Paper deletion recovery path targets its root")
    return resolved


def _paper_delete_manifest_entries(
    manifest: dict[str, object],
    *,
    data_root: Path,
    staging_root: Path,
    operation: Path,
) -> list[tuple[Path, Path]]:
    raw_entries = manifest.get("entries")
    if not isinstance(raw_entries, list) or len(raw_entries) > 100_000:
        raise ValueError("Paper deletion recovery entries are invalid")
    version = manifest.get("manifest_version")
    if version == 1:
        source_key = "source_relative"
        staged_key = "staged_relative"
        require_relative = True
    elif version is None:
        # Legacy manifests used absolute paths. They remain readable only after
        # both sides are proven to be inside their original controlled roots.
        source_key = "source"
        staged_key = "staged"
        require_relative = False
    else:
        raise ValueError("Paper deletion recovery manifest version is unsupported")
    entries: list[tuple[Path, Path]] = []
    seen_sources: set[Path] = set()
    seen_staged: set[Path] = set()
    operation_root = operation.resolve(strict=False)
    for index, item in enumerate(raw_entries):
        if not isinstance(item, dict):
            raise ValueError("Paper deletion recovery entry is invalid")
        source = _resolve_manifest_path(
            data_root,
            item.get(source_key),
            require_relative=require_relative,
        )
        staged = _resolve_manifest_path(
            operation,
            item.get(staged_key),
            require_relative=require_relative,
        )
        if not _is_paper_delete_asset_path(data_root, source):
            raise ValueError(
                "Paper deletion recovery source is not a question-bank asset"
            )
        staged_relative = staged.relative_to(operation_root)
        if (
            staged_relative.parts != (f"{index:05d}", source.name)
            and not (version == 1 and staged_relative.parts == (f"{index:05d}",))
        ):
            raise ValueError(
                "Paper deletion recovery staged path is invalid"
            )
        try:
            source.relative_to(staging_root.resolve(strict=False))
        except ValueError:
            pass
        else:
            raise ValueError("Paper deletion recovery source is inside staging")
        if source in seen_sources or staged in seen_staged:
            raise ValueError("Paper deletion recovery entries contain duplicates")
        seen_sources.add(source)
        seen_staged.add(staged)
        entries.append((source, staged))
    return entries


def _validate_question_create(question: QuestionCreate) -> None:
    if not str(question.question_number or "").strip():
        raise ValueError("题号不能为空")
    if not str(question.question_text or "").strip():
        raise ValueError("题干不能为空")


def _clean_optional(value: object) -> str | None:
    text = str(value or "").strip()
    return text or None


def _insert_imported_tags(
    conn: sqlite3.Connection,
    question_id: int,
    tags: list[TagCreate],
) -> None:
    rows: list[tuple[object, ...]] = []
    for tag in tags:
        tag_type = tag.tag_type.strip()
        tag_value = tag.tag_value.strip()
        if tag_type not in ALLOWED_TAG_TYPES:
            raise ValueError(f"未知题目标签类型: {tag_type}")
        if tag_value:
            rows.append(
                (
                    question_id,
                    tag_type,
                    tag_value,
                    tag.confidence,
                    _clean_optional(tag.source),
                )
            )
    conn.executemany(
        """
        INSERT INTO question_tags (
            question_id, tag_type, tag_value, confidence, source
        ) VALUES (?, ?, ?, ?, ?)
        """,
        rows,
    )


def _normalize_confidence(value: object) -> float:
    try:
        confidence = float(value)
    except (TypeError, ValueError):
        confidence = _ANSWERED_AI_CONFIDENCE
    return round(min(1.0, max(0.0, confidence)), 4)


def _tag_analysis_rows(
    *,
    question_id: int,
    analysis: TagAnalysis,
    confidence: float,
    edited_fields: set[str],
    model_name: str | None,
) -> list[tuple[int, str, str, float, str, str | None]]:
    rows: list[tuple[int, str, str, float, str, str | None]] = []
    payload = analysis.to_dict()
    for field_name, tag_type in _TAG_ANALYSIS_MAP.items():
        source = "manual" if field_name in edited_fields else "ai"
        values = payload.get(field_name)
        if isinstance(values, str):
            values = [values] if values.strip() else []
        rows.extend(
            (
                question_id,
                tag_type,
                str(tag_value),
                confidence,
                source,
                model_name if source == "ai" else None,
            )
            for tag_value in values or []
            if str(tag_value or "").strip()
        )
    return rows


def _dedupe_tag_rows(
    rows: list[tuple[int, str, str, float, str, str | None]],
) -> list[tuple[int, str, str, float, str, str | None]]:
    seen: set[tuple[int, str, str]] = set()
    result: list[tuple[int, str, str, float, str, str | None]] = []
    for row in rows:
        key = (row[0], row[1], row[2])
        if key in seen:
            continue
        seen.add(key)
        result.append(row)
    return result


def refresh_derived_ownership_tags(
    conn: sqlite3.Connection, question_id: int, *, data_root: Path | None = None,
    question_inputs: Mapping[int, Any] | None = None,
) -> bool:
    """Refresh changed ownership values without recreating unchanged records."""
    return bool(refresh_derived_ownership_tags_many(
        conn, [question_id], data_root=data_root, question_inputs=question_inputs))


def refresh_derived_ownership_tags_many(
    conn: sqlite3.Connection, question_ids: Sequence[int], *,
    data_root: Path | None = None,
    question_inputs: Mapping[int, Any] | None = None,
) -> int:
    """Batch form of :func:`refresh_derived_ownership_tags`; identical writes.

    Profiles, links and existing tags are read once. Only stale or missing
    derived tags are written; manual tags keep their original rows.
    """
    from question_bank.question_types import is_type_key

    qids = [int(q) for q in question_ids]
    if not qids:
        return 0
    deferred = _DEFERRED_OWNERSHIP.get()
    if deferred is not None and deferred[0] is conn:
        deferred[1].update(qids)
        return len(qids)
    db_path = Path(next(row[2] for row in conn.execute('PRAGMA database_list') if row[1] == 'main'))
    derived_map = _derived_ownership_many(conn, db_path, qids, data_root=data_root,
                                         question_inputs=question_inputs)
    need = [qid for qid in qids if derived_map.get(qid) is not None]
    rows_by_q: dict[int, list] = {}
    for start in range(0, len(need), 500):
        batch = need[start:start + 500]
        marks = ",".join("?" for _ in batch)
        for row in conn.execute(
                'SELECT id,question_id,tag_type,tag_value,source FROM question_tags '
                f'WHERE question_id IN ({marks}) ORDER BY question_id,id', batch):
            rows_by_q.setdefault(int(row[1]), []).append(row)
    stale_ids = []
    additions = []
    updated = []
    seen = set()
    count = 0
    for qid in qids:
        derived = derived_map.get(qid)
        if derived is None:
            continue
        count += 1
        if qid in seen:
            continue
        seen.add(qid)
        desired = {
            'exam_scope': set(derived['exam_scope']),
            'curriculum_section': set(derived['curriculum_section']),
            'knowledge_point': set(derived['direct_keys']),
            'prerequisite': set(derived['prerequisite_keys']),
        }
        retained = set()
        for row in rows_by_q.get(qid, []):
            row_id, kind, value, source = row[0], row[2], row[3], row[4]
            if source == 'manual' or is_type_key(value):
                retained.add((kind, value))
                continue
            managed = (
                kind in {'exam_scope', 'curriculum_section', 'canonical_knowledge_id'}
                or (kind == 'tag_status' and value == 'derived_pending')
                or (kind == 'knowledge_point' and (str(value).startswith('sk_') or source == 'taxonomy'))
                or kind == 'prerequisite'
            )
            if managed and value not in desired.get(kind, set()):
                stale_ids.append((row_id,))
            else:
                retained.add((kind, value))
        for kind, values in desired.items():
            for value in sorted(values):
                if (kind, value) not in retained:
                    additions.append((qid, kind, value))
        updated.append(qid)
    conn.executemany('DELETE FROM question_tags WHERE id=?', stale_ids)
    conn.executemany("INSERT INTO question_tags(question_id,tag_type,tag_value,confidence,source) "
                     "VALUES(?,?,?,1.0,'taxonomy')", additions)
    conn.execute("UPDATE questions SET updated_at=datetime('now','localtime') "
                 'WHERE id IN (SELECT value FROM json_each(?))', (json.dumps(updated),))
    return count


def _derived_ownership(
    conn: sqlite3.Connection,
    db_path: Path,
    question_id: int,
    *, data_root: Path | None = None,
) -> dict[str, Any] | None:
    """Derive chapter/section ownership from the current usable evidence
    version's resolved ``direct`` links. Returns ``None`` when no usable link
    exists so the caller can keep model-written values."""
    return _derived_ownership_many(
        conn, db_path, [question_id], data_root=data_root).get(int(question_id))


def _derived_ownership_many(
    conn: sqlite3.Connection,
    db_path: Path,
    question_ids: Sequence[int],
    *, data_root: Path | None = None,
    question_inputs: Mapping[int, Any] | None = None,
) -> dict[int, dict[str, Any] | None]:
    """Batch form of :func:`_derived_ownership` keyed by question id."""
    from question_bank.solution_evidence.part_assessments import load_profiles
    qids = [int(q) for q in question_ids]
    profiles = load_profiles(db_path, qids, connection=conn, data_root=data_root,
                             verify_source=True, question_inputs=question_inputs)
    usable = {qid: p for qid, p in profiles.items() if p.get('available')}
    grouped_all = load_point_links(
        Path(db_path),
        [str(p['evidence_version_id']) for p in usable.values()],
        None,
        connection=conn,
    )
    section_ids, scope_values = _catalog_ownership_indexes()
    anchor_cache: dict[tuple[str, str | None], dict[str, list[str]]] = {}

    def anchors(key: str, release_id: str | None) -> dict[str, list[str]]:
        pair = (key, release_id)
        hit = anchor_cache.get(pair)
        if hit is None:
            hit = resolve_anchor_keys(
                conn, [key], preferred_release_id=release_id)
            anchor_cache[pair] = hit
        return hit

    result: dict[int, dict[str, Any] | None] = {}
    for qid in qids:
        profile = profiles.get(qid, {})
        if not profile.get('available'):
            result[qid] = None
            continue
        version_id = str(profile['evidence_version_id'])
        grouped = grouped_all.get(version_id, {})
        release_id = next((link.graph_release_id for links in grouped.values()
                           for link in links), None)
        direct_keys = [
            key
            for key in dict.fromkeys(
                str(link.stable_key or link.term_id)
                for links in grouped.values()
                for link in links
                if link.role == "direct" and link.resolution_status == "resolved"
            )
            if key.strip()
        ]
        # 前置知识标签同口径派生：resolved supporting_prerequisite 关联的稳定键。
        prerequisite_keys = [
            key
            for key in dict.fromkeys(
                str(link.stable_key or link.term_id)
                for links in grouped.values()
                for link in links
                if link.role == "supporting_prerequisite"
                and link.resolution_status == "resolved"
            )
            if key.strip()
        ]
        if not direct_keys and not prerequisite_keys:
            result[qid] = None
            continue
        key_anchors = {key: anchors(key, release_id) for key in direct_keys}
        anchor_sections = list(
            dict.fromkeys(
                section
                for key in direct_keys
                for section in key_anchors[key]["sections"]
            )
        )
        # 章归属只统计能落到小节的键：只挂章级锚点的跨章节技能词（如挂在
        # 综合与实践章的新定义技能）不产生考试范围归属，但仍保留为
        # knowledge_point 直接键。
        anchor_chapters = list(
            dict.fromkeys(
                chapter
                for key in direct_keys
                if key_anchors[key]["sections"]
                for chapter in key_anchors[key]["chapters"]
            )
        )
        exam_scope = [
            scope_values[key]
            for key in anchor_chapters
            if key in scope_values
        ]
        curriculum_sections = [
            section_ids[key]
            for key in anchor_sections
            if key in section_ids
        ]
        if not exam_scope and not curriculum_sections and not prerequisite_keys:
            result[qid] = None
            continue
        result[qid] = {
            "exam_scope": exam_scope,
            "curriculum_section": curriculum_sections,
            "direct_keys": direct_keys,
            "prerequisite_keys": prerequisite_keys,
        }
    return result


def _catalog_ownership_indexes() -> tuple[dict[str, str], dict[str, str]]:
    """Build ``knowledge_id`` → catalog section id / exam_scope value maps."""
    section_ids: dict[str, str] = {}
    scope_values: dict[str, str] = {}
    for volume in load_curriculum_catalog()["volumes"]:
        for chapter in volume["chapters"]:
            chapter_scopes = chapter.get("exam_scope_values") or ()
            if chapter_scopes:
                scope_values[str(chapter["knowledge_id"])] = str(
                    chapter_scopes[0]
                )
            for section in chapter["sections"]:
                section_ids[str(section["knowledge_id"])] = str(section["id"])
    return section_ids, scope_values


def teacher_owns_classification(conn: sqlite3.Connection, question_id: int, version: str | None) -> bool:
    return bool(conn.execute(
        "SELECT 1 FROM question_tags WHERE question_id=? AND source IN ('manual','teacher') "
        "AND tag_type IN ('knowledge_point','secondary_type','exam_scope','curriculum_section') "
        "UNION ALL SELECT 1 FROM own_evidence_point_knowledge_links WHERE question_id=? "
        "AND source_kind='teacher' AND (? IS NULL OR evidence_version_id=?) LIMIT 1",
        (question_id, question_id, version, version)).fetchone())



def sync_question_type_labels(
    conn: sqlite3.Connection, question_id: int, primary_type_key: str,
    secondary_type_keys: Iterable[str], resolver: CurrentKnowledgeResolver, *,
    expected_evidence_version_id: str | None = None, source: str = "ai",
    expected_release_id: str | None = None, data_root: Path | None = None,
    allow_cross_volume: bool = False,
    question_inputs: Mapping[int, Any] | None = None,
) -> tuple[str, ...]:
    from question_bank.question_types import is_type_key
    from question_bank.solution_evidence.knowledge_links import carry_forward_effective_links
    active = conn.execute("SELECT release_id FROM knowledge_graph_releases WHERE status='active'").fetchone()
    release_id = str(resolver.release_id)
    expected = expected_release_id or release_id
    if active is None or str(active[0]) != expected:
        raise ValueError("question type release changed before persistence")
    if source != 'manual' and teacher_owns_classification(conn, question_id, expected_evidence_version_id):
        return ()
    primary = str(primary_type_key or "").strip()
    secondary = tuple(str(key).strip() for key in secondary_type_keys)
    if ((not primary and secondary) or len(secondary) > 2 or len(set(secondary)) != len(secondary)
            or primary in secondary or any(not is_type_key(key) or resolver.node(key) is None
                                           for key in ((primary,) if primary else ()) + secondary)):
        raise ValueError("question type labels are invalid")
    if conn.execute("SELECT 1 FROM questions WHERE id=? AND is_deleted=0", (question_id,)).fetchone() is None:
        raise QuestionWriteNotFound("Question not found")
    from question_bank.taxonomy.curriculum_catalog import curriculum_knowledge_ancestors, curriculum_knowledge_node
    def chapter_of(key: str) -> str:
        current_key = key
        seen = set()
        parents = {relation.source_key: relation.target_key for relation in resolver.relations if relation.relation_type == 'parent'}
        while current_key and current_key not in seen:
            seen.add(current_key)
            node = curriculum_knowledge_node(current_key)
            if node:
                if node['level'] == 1:
                    return current_key
                return next((ancestor for ancestor in curriculum_knowledge_ancestors(current_key)
                             if curriculum_knowledge_node(ancestor)['level'] == 1), '')
            current_key = parents.get(current_key, '')
        return ''
    scope_row = conn.execute("SELECT primary_section_id,direct_section_ids_json FROM question_scope_summary WHERE question_id=?", (question_id,)).fetchone()
    own_chapter = chapter_of(str(scope_row[0] or '')) if scope_row else ''
    section_keys: dict[str, str] | None = None

    def section_knowledge_id(section_id: str) -> str:
        nonlocal section_keys
        if section_keys is None:
            section_keys = {str(section['id']): str(section['knowledge_id']) for volume in load_curriculum_catalog()['volumes']
                            for chapter in volume['chapters'] for section in chapter['sections']}
        return section_keys.get(section_id, section_id)

    if not own_chapter:
        for row in conn.execute("SELECT tag_value FROM question_tags WHERE question_id=? AND tag_type='curriculum_section'", (question_id,)):
            own_chapter = chapter_of(section_knowledge_id(str(row[0])))
            if own_chapter:
                break
    if not own_chapter:
        stored_scopes = {str(row[0]) for row in conn.execute("SELECT tag_value FROM question_tags WHERE question_id=? AND tag_type='exam_scope'", (question_id,))}
        possible = {str(chapter['knowledge_id']) for volume in load_curriculum_catalog()['volumes']
                    for chapter in volume['chapters'] if stored_scopes.intersection(
                        {str(chapter['id']), str(chapter['knowledge_id']), str(chapter['display_name']), *map(str, chapter.get('exam_scope_values', ()))})}
        if len(possible) == 1:
            own_chapter = next(iter(possible))
    new_model_type = False
    if primary and source == 'taxonomy':
        has_type = any(is_type_key(target.stable_key) for row in conn.execute(
            "SELECT tag_value FROM question_tags WHERE question_id=? AND tag_type='knowledge_point'",
            (question_id,)) for target in resolver.resolve(row[0]))
        manual_ownership = conn.execute(
            "SELECT 1 FROM question_tags WHERE question_id=? AND source='manual' "
            "AND tag_type IN ('knowledge_point','exam_scope','curriculum_section') LIMIT 1",
            (question_id,)).fetchone()
        paper = conn.execute(
            "SELECT p.grade,p.semester,p.textbook_version,p.exam_type,p.title FROM questions q JOIN papers p "
            "ON p.id=q.paper_id WHERE q.id=?", (question_id,)).fetchone()
        from question_bank.taxonomy.curriculum_catalog import curriculum_volume
        volume = curriculum_volume(grade=paper[0], semester=paper[1], textbook_version=paper[2]) if paper else None
        chapter = curriculum_knowledge_node(chapter_of(primary))
        from question_bank.services.exam_reference import is_entrance_paper
        entrance = bool(paper and is_entrance_paper(dict(paper)))
        new_model_type = bool((not has_type or allow_cross_volume) and manual_ownership is None and chapter
                              and (entrance or allow_cross_volume
                                   or (volume and chapter['volume_id'] == volume['id'])))
    if new_model_type:
        own_chapter = chapter_of(primary)
    dropped: tuple[str, ...] = ()
    if source == 'manual':
        # 人工选题型可用本题关联到的任意章：主小节所属章、判定点直接小节
        # 与教材小节标签所属章。
        allowed_chapters = {own_chapter} if own_chapter else set()
        try:
            direct_sections = json.loads(str(scope_row[1] or '[]')) if scope_row else []
        except ValueError:
            direct_sections = []
        if isinstance(direct_sections, list):
            for section in direct_sections:
                chapter = chapter_of(section_knowledge_id(str(section)))
                if chapter:
                    allowed_chapters.add(chapter)
        for row in conn.execute("SELECT tag_value FROM question_tags WHERE question_id=? AND tag_type='curriculum_section'", (question_id,)):
            chapter = chapter_of(section_knowledge_id(str(row[0])))
            if chapter:
                allowed_chapters.add(chapter)
        if primary:
            if chapter_of(primary) not in allowed_chapters:
                raise ValueError('所选题型不属于本题关联的章节')
            own_chapter = chapter_of(primary)
        if own_chapter and any(chapter_of(key) != own_chapter for key in secondary):
            raise ValueError('question type must belong to the current chapter')
    else:
        if primary and not own_chapter:
            raise ValueError('question chapter is unavailable; confirm its section first')
        if own_chapter:
            if primary and chapter_of(primary) != own_chapter:
                raise ValueError('question type must belong to the current chapter')
            dropped = tuple(key for key in secondary if chapter_of(key) != own_chapter)
            secondary = tuple(key for key in secondary if chapter_of(key) == own_chapter)
    if source != 'manual' and conn.execute(
        "SELECT tag_value FROM question_tags WHERE question_id=? AND tag_type='knowledge_point' AND source='manual'",
        (question_id,),
    ).fetchall():
        manual = [row[0] for row in conn.execute(
            "SELECT tag_value FROM question_tags WHERE question_id=? AND tag_type='knowledge_point' AND source='manual'", (question_id,))]
        if any(is_type_key(target.stable_key) for value in manual for target in resolver.resolve(value)):
            return ()
    if expected_evidence_version_id is not None:
        evidence = conn.execute(
            "SELECT evidence_version_id,evidence_json FROM question_solution_evidence_versions "
            "WHERE question_id=? AND evidence_version_id=? AND status IN ('approved','proposed')",
            (question_id, expected_evidence_version_id),
        ).fetchone() if expected_evidence_version_id else None
        if expected_evidence_version_id and evidence is None:
            raise ValueError('question evidence changed before type persistence')
    else:
        evidence = conn.execute(
            "SELECT evidence_version_id,evidence_json FROM question_solution_evidence_versions "
            "WHERE question_id=? AND status IN ('approved','proposed') "
            "ORDER BY status='approved' DESC,created_at DESC,rowid DESC LIMIT 1", (question_id,),
        ).fetchone()
    version = str(evidence[0]) if evidence else ''
    rows = conn.execute("SELECT id,tag_type,tag_value FROM question_tags WHERE question_id=?", (question_id,)).fetchall()
    conn.execute(
        "DELETE FROM question_tags WHERE question_id=? AND tag_type='tag_status' "
        "AND CASE WHEN json_valid(tag_value) THEN json_extract(tag_value,'$.status') END='type_unclassified'",
        (question_id,),
    )
    if primary:
        conn.execute("DELETE FROM question_tags WHERE question_id=? AND tag_type='tag_status' "
            "AND json_valid(tag_value)=1 AND json_extract(tag_value,'$.status')='intake_classification' "
            "AND json_extract(tag_value,'$.field')='types'", (question_id,))
    stale = [int(row[0]) for row in rows if row[1] == 'secondary_type'
             or (row[1] == 'knowledge_point' and any(is_type_key(target.stable_key) for target in resolver.resolve(row[2])))]
    conn.executemany("DELETE FROM question_tags WHERE id=?", [(value,) for value in stale])
    conn.executemany(
        "INSERT INTO question_tags(question_id,tag_type,tag_value,confidence,source) VALUES(?,?,?,1.0,?)",
        ([ (question_id, 'knowledge_point', primary, source) ] if primary else []) +
        [(question_id, 'secondary_type', key, source) for key in secondary],
    )
    if evidence:
        payload = load_stored_json(evidence[1])
        db_path = Path(next(row[2] for row in conn.execute('PRAGMA database_list') if row[1] == 'main'))
        carry_forward_effective_links(conn, db_path=db_path, question_id=question_id,
            evidence_version_id=version, graph_release_id=release_id, skip_points=())
        existing = conn.execute(
            "SELECT link_order,stable_key,evidence_point_id,weight,source_kind FROM own_evidence_point_knowledge_links WHERE evidence_version_id=? AND graph_release_id=?",
            (version, release_id),
        ).fetchall()
        previous_weights = {}
        for row in existing:
            if is_type_key(row[1]):
                previous_weights[str(row[2])] = previous_weights.get(str(row[2]), 0.0) + float(row[3])
        conn.executemany("DELETE FROM evidence_point_knowledge_links WHERE link_order=?",
                         [(row[0],) for row in existing if is_type_key(row[1])])
        job_points = {str(row[2]) for row in existing if not is_type_key(row[1]) and row[4] == 'link_job'}
        points = [(str(part.get('part_id') or ''), str(point['evidence_point_id']))
                  for part in payload.get('parts', []) for point in part.get('evidence_points', [])]
        if primary:
            insert_own_links(conn, (
                (version, question_id, part_id, point_id, release_id, 'direct', primary, primary, 'resolved',
                 previous_weights.get(point_id, 1.0),
                 'link_job' if point_id in job_points else 'teacher' if source == 'manual' else 'migrated_from_embedded',
                 'question_type_label', None) for part_id, point_id in points
            ))
        direct_by_point = {}
        for row in conn.execute("SELECT link_order,weight,source_kind,evidence_point_id FROM own_evidence_point_knowledge_links "
                "WHERE evidence_version_id=? AND graph_release_id=? AND role='direct' AND resolution_status='resolved'",
                (version, release_id)):
            direct_by_point.setdefault(str(row[3]), []).append(row)
        weights = []
        for _, point_id in points:
            direct = direct_by_point.get(point_id, [])
            effective = [row for row in direct if row[2] == 'link_job'] or direct
            total = sum(float(row[1]) for row in effective)
            if total > 0:
                weights.extend((float(row[1]) / total, row[0]) for row in effective)
        conn.executemany("UPDATE evidence_point_knowledge_links SET weight=? WHERE link_order=?", weights)
        from question_bank.solution_evidence.knowledge_links import refresh_question_scope_summary
        refresh_question_scope_summary(conn, question_id, db_path=db_path, data_root=data_root)
        refresh_derived_ownership_tags(conn, question_id, data_root=data_root,
                                       question_inputs=question_inputs)
    _touch_question(conn, question_id)
    return dropped
