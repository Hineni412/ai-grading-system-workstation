from __future__ import annotations

import json
import math
import os
import pickle
import re
import sqlite3
import stat
import tempfile
import threading
import time
import unicodedata
from collections import OrderedDict
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from copy import deepcopy
from dataclasses import dataclass, field, replace
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any, BinaryIO, TypeVar

from backend.file_access import (
    ControlledFileForbidden,
    ResolvedFile,
    resolve_controlled_file,
)
from backend.performance.metrics import instrument_sqlite_connection
from question_bank.current_knowledge import (
    CurrentKnowledgeResolver,
    CurrentKnowledgeUnavailable,
    ResolvedKnowledge,
)
from question_bank.models.question import (
    ALLOWED_TAG_TYPES,
    has_complete_analysis_tags,
)
from question_bank.models.tag_schema import ERROR_PRONE_CATEGORIES, TagAnalysis
from question_bank.parsers.type_detector import ESSAY_SUBTYPE_TAG, ESSAY_SUBTYPES
from question_bank.services.asset_path_service import (
    AmbiguousQuestionBankAssetPathError,
    resolve_question_bank_asset_path,
)
from question_bank.services.calculation_layout import layout_calculation_preview
from question_bank.services.preview_html import block_preview_html
from question_bank.services.question_progress import progress_volume_order
from question_bank.services.question_revision import (
    question_revision,
    question_revisions,
)
from question_bank.services.stem_printing import clean_stem_blocks, clean_stem_text, printed_stem_points
from question_bank.services.similar_question_ranker import rank_stored
from question_bank.taxonomy.curriculum_catalog import (
    curriculum_chapter_exam_scope_values,
    curriculum_knowledge_ancestors,
    curriculum_knowledge_node,
    curriculum_volume,
    load_curriculum_catalog,
    teaching_progress_allowed_exam_scope_values,
    teaching_progress_allowed_prefixes,
    teaching_progress_allowed_stable_keys,
)
from question_bank.taxonomy.governance import get_taxonomy_governance

ANALYSIS_TAG_TYPES = (
    "knowledge_point",
    "method",
    "thought",
    "ability",
    "model",
    "error_type",
    "exam_scope",
)

_IMAGE_MARKER_PATTERN = re.compile(
    r"\[\[IMAGE:(?P<path>[^\]|]*?)(?:\|[^\]]*)?\]\]",
    re.DOTALL | re.IGNORECASE,
)
_RICH_INLINE_TOKEN_PATTERN = re.compile(
    r"(<br\s*/?>|</?(?:sup|sub|u)>)",
    re.IGNORECASE,
)
_RICH_TABLE_ROW_PATTERN = re.compile(
    r"<tr>(.*?)</tr>",
    re.IGNORECASE | re.DOTALL,
)
_RICH_TABLE_CELL_PATTERN = re.compile(
    r"<td>(.*?)</td>",
    re.IGNORECASE | re.DOTALL,
)
_FILE_URI_TOKEN_PATTERN = re.compile(
    r"(?<![A-Za-z0-9_])file:",
    re.IGNORECASE,
)
_WINDOWS_PATH_TOKEN_PATTERN = re.compile(
    r"(?<![A-Za-z0-9_])[A-Za-z]:[\\/]"
)
_UNC_PATH_TOKEN_PATTERN = re.compile(
    r"(?<![A-Za-z0-9_:/\\])(?:\\\\|//)[^\\/\s]+[\\/][^\\/\s]+"
)
_POSIX_PATH_TOKEN_PATTERN = re.compile(
    r"(?<![\w/])/(?!/)(?:[^\s/\\]+/)+[^\s/\\]+"
)
_TAG_STATUS_MAP = {
    "all": None,
    "tagged": "已打标签",
    "untagged": "未打标签",
}

# 归属就绪：判定点关联已派生出知识点+章/小节标签，或写入侧已标记
# derived_pending（打标完成、等判定点关联）。与 models/question.py
# 的 analysis_ownership_satisfied 同口径：只有前置知识行（全部
# supporting_prerequisite 关联）也算归属就绪。
_OWNERSHIP_READY_SQL = """
    (
        EXISTS (SELECT 1 FROM question_tags t WHERE t.question_id = q.id
                AND t.tag_type = 'knowledge_point' AND COALESCE(t.tag_value, '') <> '')
        AND EXISTS (SELECT 1 FROM question_tags t WHERE t.question_id = q.id
                AND t.tag_type IN ('exam_scope', 'curriculum_section')
                AND COALESCE(t.tag_value, '') <> '')
    )
    OR EXISTS (SELECT 1 FROM question_tags t WHERE t.question_id = q.id
               AND t.tag_type = 'prerequisite' AND COALESCE(t.tag_value, '') <> '')
    OR EXISTS (SELECT 1 FROM question_tags t WHERE t.question_id = q.id
               AND t.tag_type = 'tag_status' AND t.tag_value = 'derived_pending')
"""


def _text_match_question_ids(
    keyword: str,
    *,
    db_path: Path | None,
    data_root: Path | None,
) -> set[int] | None:
    """Keyword hits from the stored trigram index; ``None`` means the index
    cannot answer (keyword under 3 chars or no bank path) and the caller
    keeps the LIKE scan."""
    if db_path is None:
        return None
    try:
        from question_bank.services.question_projection import text_match_ids
        with _read_connection(db_path) as conn:
            return text_match_ids(conn, db_path, data_root, keyword)
    except Exception:
        return None


def build_question_filter_query(
    *,
    question_number: str | None = None,
    keyword: str | None = None,
    knowledge_point: str | None = None,
    difficulty: str | None = None,
    difficulty_range: tuple[float, float] | None = None,
    question_types: list[str] | None = None,
    question_ids: list[int] | None = None,
    paper_ids: list[int] | None = None,
    years: list[str] | None = None,
    exam_types: list[str] | None = None,
    source_paper_ids: tuple[int, ...] | None = None,
    grades: list[str] | None = None,
    curriculum_volume_ids: list[str] | None = None,
    tag_filters: dict[str, list[str]] | None = None,
    is_deleted: bool = False,
    tag_status: str | None = None,
    db_path: Path | None = None,
    data_root: Path | None = None,
) -> tuple[list[str], list[str], list[Any]]:
    """Build the shared read query without depending on the retired service."""

    cleaned_paper_ids = [int(value) for value in paper_ids or [] if int(value) > 0]
    cleaned_question_ids = [int(value) for value in question_ids or [] if int(value) > 0]
    # Reused questions have no questions row in this paper; their
    # paper-local membership lives in paper_question_occurrences.  The
    # join literalizes already-sanitized integer ids so join params do
    # not interleave with WHERE params.  When a paper filter is active,
    # ``papers p`` resolves to the viewing paper so paper attributes and
    # the question number display the importing paper's own values.
    joins: list[str] = []
    join_params: list[Any] = []
    if source_paper_ids is not None:
        # Choose one matching appearance before pagination. Prefer the original
        # paper when it matches, then the first matching reuse by paper ID.
        joins.extend((
            "JOIN papers p ON p.id = CASE WHEN q.paper_id IN (SELECT value FROM json_each(?)) "
            "THEN q.paper_id ELSE (SELECT MIN(o.paper_id) FROM paper_question_occurrences o "
            "WHERE o.question_id=q.id AND o.paper_id IN (SELECT value FROM json_each(?))) END",
            "LEFT JOIN paper_question_occurrences occ ON occ.id = (SELECT MIN(o.id) "
            "FROM paper_question_occurrences o WHERE o.question_id=q.id AND o.paper_id=p.id "
            "AND o.paper_id<>q.paper_id)",
        ))
        encoded_ids = json.dumps(source_paper_ids)
        join_params.extend((encoded_ids, encoded_ids))
    elif cleaned_paper_ids:
        inline_ids = ", ".join(str(value) for value in cleaned_paper_ids)
        joins.append(
            "LEFT JOIN paper_question_occurrences occ "
            f"ON occ.question_id = q.id AND occ.paper_id IN ({inline_ids})"
        )
        joins.append(
            "LEFT JOIN papers p ON p.id = COALESCE(occ.paper_id, q.paper_id)"
        )
    else:
        joins.append("LEFT JOIN papers p ON p.id = q.paper_id")
    # JOIN clauses precede WHERE in the SQL text, so a parameterised JOIN
    # contributes its markers to the head of the returned params list.
    where = ["q.is_deleted = ?", "COALESCE(p.import_status, '') <> 'deleted'"]
    params: list[Any] = [1 if is_deleted else 0]
    if clean := _filter_text(knowledge_point):
        joins.append(
            "JOIN question_tags kt ON kt.question_id = q.id "
            "AND kt.tag_type = 'knowledge_point' AND kt.tag_value LIKE ?"
        )
        join_params.append(f"%{clean}%")
    if clean := _filter_text(question_number):
        number_column = (
            "COALESCE(occ.question_number, q.question_number)"
            if cleaned_paper_ids or source_paper_ids is not None
            else "q.question_number"
        )
        where.append(f"{number_column} = ?")
        params.append(clean)
    if clean := _filter_text(keyword):
        matched = _text_match_question_ids(clean, db_path=db_path, data_root=data_root)
        if matched is None:
            where.append(
                "(q.question_text LIKE ? OR COALESCE(q.answer_text, '') LIKE ?)"
            )
            params.extend([f"%{clean}%", f"%{clean}%"])
        elif not matched:
            where.append("1 = 0")
        else:
            where.append(
                "q.id IN (SELECT CAST(value AS INTEGER) FROM json_each(?))"
            )
            params.append(json.dumps(sorted(matched)))
    if clean := _filter_text(difficulty):
        # 精确难度是档位语义：数值输入匹配最近整数档（7 命中 6.5–7.4）；
        # 非数值输入沿用原文精确匹配。
        try:
            level = float(clean)
        except (TypeError, ValueError):
            where.append("q.difficulty = ?")
            params.append(clean)
        else:
            where.append(
                "CAST(q.difficulty AS REAL) >= ? "
                "AND CAST(q.difficulty AS REAL) < ?"
            )
            params.extend([level - 0.5, level + 0.5])
    if difficulty_range is not None:
        first, second = (
            float(difficulty_range[0]),
            float(difficulty_range[1]),
        )
        # 闭区间：两端都含（[4,6] 含 4.0 与 6.0，不含 3.9 与 6.1）。
        where.append("CAST(q.difficulty AS REAL) BETWEEN ? AND ?")
        params.extend([min(first, second), max(first, second)])
    for column, values in (
        ("q.question_type", question_types),
        ("CAST(p.year AS TEXT)", years),
        ("p.exam_type", exam_types if source_paper_ids is None else None),
        ("p.grade", grades),
    ):
        cleaned = [item for value in values or [] if (item := _filter_text(value))]
        if cleaned:
            placeholders = ", ".join("?" for _ in cleaned)
            where.append(f"{column} IN ({placeholders})")
            params.extend(cleaned)
    requested_volume_ids = list(
        dict.fromkeys(
            item
            for value in curriculum_volume_ids or []
            if (item := _filter_text(value))
        )
    )
    if requested_volume_ids:
        volumes = [
            volume
            for volume_id in requested_volume_ids
            if (volume := curriculum_volume(volume_id=volume_id)) is not None
        ]
        if len(volumes) != len(requested_volume_ids):
            where.append("1 = 0")
        else:
            clauses = []
            for volume in volumes:
                clauses.append(
                    "(p.grade = ? AND p.semester = ? AND p.textbook_version = ?)"
                )
                params.extend(
                    [
                        str(volume["grade"]),
                        str(volume["semester"]),
                        str(volume["textbook_version"]),
                    ]
                )
            where.append(f"({' OR '.join(clauses)})")
    if cleaned_paper_ids and source_paper_ids is None:
        placeholders = ", ".join("?" for _ in cleaned_paper_ids)
        where.append(
            f"(q.paper_id IN ({placeholders}) OR occ.question_id IS NOT NULL)"
        )
        params.extend(cleaned_paper_ids)
    if cleaned_question_ids:
        placeholders = ", ".join("?" for _ in cleaned_question_ids)
        where.append(f"q.id IN ({placeholders})")
        params.extend(cleaned_question_ids)
    for tag_type, tag_values in (tag_filters or {}).items():
        cleaned = [item for value in tag_values if (item := _filter_text(value))]
        if not cleaned:
            continue
        placeholders = ", ".join("?" for _ in cleaned)
        if tag_type == "thought":
            where.append(
                "EXISTS (SELECT 1 FROM question_tags tf "
                "WHERE tf.question_id = q.id "
                "AND tf.tag_type IN ('thought', 'method') "
                f"AND tf.tag_value IN ({placeholders}))"
            )
            params.extend(cleaned)
        else:
            where.append(
                "EXISTS (SELECT 1 FROM question_tags tf "
                "WHERE tf.question_id = q.id AND tf.tag_type = ? "
                f"AND tf.tag_value IN ({placeholders}))"
            )
            params.extend([tag_type, *cleaned])
    if (clean := _filter_text(tag_status)) and clean != "全部":
        complete = f"""
            EXISTS (SELECT 1 FROM question_tags t WHERE t.question_id = q.id
                    AND t.tag_type = 'ability' AND COALESCE(t.tag_value, '') <> '')
            AND ({_OWNERSHIP_READY_SQL})
            AND CAST(q.difficulty AS REAL) BETWEEN 1 AND 10
        """
        if clean == "已打标签":
            where.append(complete)
        elif clean == "未打标签":
            where.append(f"NOT ({complete})")
    return joins, where, [*join_params, *params]


def _filter_text(value: object) -> str:
    return str(value or "").strip()


def _analysis_from_question(
    question: Mapping[str, Any],
) -> tuple[TagAnalysis, str | None]:
    grouped: dict[str, list[str]] = {}
    model_name: str | None = None
    confidences: list[float] = []
    for tag in question.get("tags", []):
        if not isinstance(tag, dict):
            continue
        tag_type = str(tag.get("tag_type") or "").strip()
        tag_value = str(tag.get("tag_value") or "").strip()
        if tag_type and tag_value:
            grouped.setdefault(tag_type, [])
            if tag_value not in grouped[tag_type]:
                grouped[tag_type].append(tag_value)
        if model_name is None:
            model_name = str(tag.get("model_name") or "").strip() or None
        try:
            confidences.append(float(tag.get("confidence")))
        except (TypeError, ValueError):
            pass
    confidence = min(max(confidences), 0.9) if confidences else 0.9
    return (
        TagAnalysis.from_dict(
            {
                "knowledge_points": grouped.get("knowledge_point", []),
                "method_tags": grouped.get("method", []),
                "thought_tags": grouped.get("thought", []),
                "ability_tags": grouped.get("ability", []),
                "math_model_tags": grouped.get("model", []),
                "special_type_tags": grouped.get("special_type", []),
                "difficulty": question.get("difficulty") or 1,
                "error_prone_points": grouped.get("error_type", []),
                "prerequisite_points": grouped.get("prerequisite", []),
                "textbook_chapters": grouped.get("exam_scope", []),
                "curriculum_sections": grouped.get("curriculum_section", []),
                "teaching_stage": _first_grouped_value(grouped, "teaching_stage"),
                "suitable_student_level": _first_grouped_value(
                    grouped,
                    "student_level",
                ),
                "reason": question.get("reason") or "",
                "confidence": confidence,
                "canonical_knowledge_id": _first_grouped_value(
                    grouped,
                    "canonical_knowledge_id",
                ),
                "sub_skills": grouped.get("sub_skill", []),
                "measured_skills": grouped.get("measured_skill_name", []),
                "supporting_skills": grouped.get("supporting_skill_name", []),
            }
        ),
        model_name,
    )


def _first_grouped_value(grouped: dict[str, list[str]], key: str) -> str:
    values = grouped.get(key, [])
    return str(values[0] if values else "").strip()
_QUESTION_SORT_CLAUSES = {
    "newest": "q.created_at DESC, q.id DESC",
    "paper_order": """
        CASE
            WHEN TRIM(COALESCE(q.question_number, '')) <> ''
             AND TRIM(COALESCE(q.question_number, '')) NOT GLOB '*[^0-9]*'
            THEN 0
            ELSE 1
        END ASC,
        CASE
            WHEN TRIM(COALESCE(q.question_number, '')) <> ''
             AND TRIM(COALESCE(q.question_number, '')) NOT GLOB '*[^0-9]*'
            THEN CAST(TRIM(q.question_number) AS INTEGER)
            ELSE NULL
        END ASC,
        q.id ASC
    """,
    "difficulty_desc": """
        CASE WHEN CAST(q.difficulty AS REAL) BETWEEN 1 AND 10 THEN 0 ELSE 1 END,
        CAST(q.difficulty AS REAL) DESC,
        q.id DESC
    """,
    "difficulty_asc": """
        CASE WHEN CAST(q.difficulty AS REAL) BETWEEN 1 AND 10 THEN 0 ELSE 1 END,
        CAST(q.difficulty AS REAL) ASC,
        q.id ASC
    """,
    "frequency_desc": """
        CASE WHEN qfc.question_id IS NULL THEN 1 ELSE 0 END,
        MAX(qfc.score_midterm, qfc.score_final, qfc.score_zhongkao) DESC,
        q.id DESC
    """,
    "frequency_asc": """
        CASE WHEN qfc.question_id IS NULL THEN 1 ELSE 0 END,
        MAX(qfc.score_midterm, qfc.score_final, qfc.score_zhongkao) ASC,
        q.id ASC
    """,
    # Legacy API aliases stay readable for older local clients. The current UI
    # exposes only the unified difficulty and frequency controls above.
    "difficulty": "CAST(q.difficulty AS REAL) DESC, q.id DESC",
    "frequency_midterm": "COALESCE(qfc.score_midterm, 0.0) DESC, q.created_at DESC, q.id DESC",
    "frequency_final": "COALESCE(qfc.score_final, 0.0) DESC, q.created_at DESC, q.id DESC",
    "frequency_zhongkao": "COALESCE(qfc.score_zhongkao, 0.0) DESC, q.created_at DESC, q.id DESC",
    "frequency_contextual": """
        CASE
            WHEN COALESCE(p.exam_type, '') LIKE '%期中%' THEN COALESCE(qfc.score_midterm, 0.0)
            WHEN COALESCE(p.exam_type, '') LIKE '%期末%' THEN COALESCE(qfc.score_final, 0.0)
            ELSE COALESCE(qfc.score_zhongkao, 0.0)
        END DESC,
        q.created_at DESC,
        q.id DESC
    """,
}
_FREQUENCY_SORTS = {
    "frequency_desc",
    "frequency_asc",
    "frequency_midterm",
    "frequency_final",
    "frequency_zhongkao",
    "frequency_contextual",
}
_RETIRED_PUBLIC_TAG_TYPES = {
    "canonical_knowledge_id",
    "measured_skill_name",
    "sub_skill",
    "supporting_skill_name",
    "teaching_stage",
}
_PUBLIC_TAG_TYPES = tuple(
    sorted((ALLOWED_TAG_TYPES | {ESSAY_SUBTYPE_TAG}) - _RETIRED_PUBLIC_TAG_TYPES)
)
_CURRENT_PREVIEW_ORDER_SQL = "updated_at DESC, id DESC"
_READ_RESULT_CACHE_LIMIT = 48
_BROWSE_CACHE_LIMITS = {
    "skill_questions": 8, "facets": 4, "papers": 2, "exam_references": 2,
    "detail": 6, "media": 10, "analysis_status": 4,
}
_ReadResult = TypeVar("_ReadResult")
_READ_RESULT_CACHE_LOCK = threading.Lock()
_READ_RESULT_CACHE: OrderedDict[tuple[object, ...], object] = OrderedDict()
_CACHE_MISS = object()
# An index is shared across different target questions; no database-side index
# or result writes. Keep at most two prepared source generations in memory.
_ACTIVE_QUESTION_PREDICATE_SQL = """
    q.id = ?
    AND COALESCE(q.is_deleted, 0) = 0
    AND COALESCE(p.import_status, '') <> 'deleted'
"""
_QUESTION_ASSET_SUBDIR = "question_bank/extracted_images"
_QUESTION_PREVIEW_SUBDIR = "question_bank/previews"
_QUESTION_IMAGE_SUFFIXES = (".bmp", ".jpeg", ".jpg", ".png", ".webp")
_SNAPSHOT_CHUNK_SIZE = 1024 * 1024
_SNAPSHOT_MAX_ATTEMPTS = 4
_SNAPSHOT_DEADLINE_SECONDS = 5.0
_SNAPSHOT_REQUIRED_TABLES = frozenset(
    {
        "papers",
        "questions",
        "question_tags",
        "question_frequency_cache",
        "question_previews",
    }
)
_CURRENT_KNOWLEDGE_NOT_LOADED = object()


@dataclass(slots=True)
class _ActiveQuestionReadScope:
    source: Path
    connection: sqlite3.Connection
    current_knowledge: object = _CURRENT_KNOWLEDGE_NOT_LOADED
    identities: dict[str, dict[int, str]] = field(default_factory=dict)
    duplicate_groups: dict[int, list[int]] = field(default_factory=dict)
    skill_inventory: dict[str, Any] | None = None
    analysis_materials: dict[str, dict[int, dict[str, bool]]] = field(default_factory=dict)
    asset_generations: dict[str, tuple[tuple | None, dict | None]] = field(default_factory=dict)
    generation: tuple[object, ...] | None = None


_ACTIVE_READ_SCOPE: ContextVar[_ActiveQuestionReadScope | None] = ContextVar(
    "question_bank_active_read_scope",
    default=None,
)


class QuestionMediaNotFound(LookupError):
    """Raised when a question does not own an addressable media resource."""


class QuestionBankSnapshotError(RuntimeError):
    """Base class for path-free read-snapshot failures."""


class QuestionBankSnapshotBusy(QuestionBankSnapshotError):
    """Raised when bounded capture cannot observe a stable source generation."""


class QuestionBankSnapshotUnavailable(QuestionBankSnapshotError):
    """Raised when a stable source cannot produce a usable read snapshot."""


class _SnapshotChanged(RuntimeError):
    """Internal retry signal for a source generation change."""


class _SnapshotSourceUnavailable(RuntimeError):
    """Internal signal for a stable source that cannot be captured."""


@dataclass(frozen=True, slots=True)
class _FileIdentity:
    mode: int
    device: int | None
    inode: int | None
    size: int
    mtime_ns: int
    ctime_ns: int


@dataclass(frozen=True, slots=True)
class QuestionReadFilters:
    page: int = 1
    page_size: int = 20
    question_number: str | None = None
    keyword: str | None = None
    knowledge_point: str | None = None
    knowledge_points: tuple[str, ...] = ()
    abilities: tuple[str, ...] = ()
    methods: tuple[str, ...] = ()
    thoughts: tuple[str, ...] = ()
    models: tuple[str, ...] = ()
    special_types: tuple[str, ...] = ()
    error_types: tuple[str, ...] = ()
    error_pattern_categories: tuple[str, ...] = ()
    student_levels: tuple[str, ...] = ()
    teaching_stages: tuple[str, ...] = ()
    sub_skills: tuple[str, ...] = ()
    difficulty_min: float | None = None
    difficulty_max: float | None = None
    question_types: tuple[str, ...] = ()
    essay_terms: tuple[str, ...] = ()
    essay_mode: str = "any"
    question_ids: tuple[int, ...] = ()
    paper_ids: tuple[int, ...] = ()
    years: tuple[str, ...] = ()
    exam_types: tuple[str, ...] = ()
    grades: tuple[str, ...] = ()
    curriculum_volume_ids: tuple[str, ...] = ()
    exam_scopes: tuple[str, ...] = ()
    curriculum_sections: tuple[str, ...] = ()
    tag_status: str = "all"
    analysis_status: str = "all"
    sort: str = "newest"
    criteria_needs_review: bool = False
    teaching_progress_chapter: str = ""
    collapse_duplicates: bool = False
    scope_mode: str = "any"
    type_keys: tuple[str, ...] = ()
    missing_type: bool = False
    missing_knowledge: bool = False
    skill_keys: tuple[str, ...] = ()
    skill_unlinked: bool = False
    exam_same_type: bool = False
    include_skills: bool = False
    primary_type_only: bool = False
    excluded_question_ids: tuple[int, ...] = ()

    @property
    def selected_exam_types(self) -> frozenset[str]:
        return frozenset(filter(None, map(_filter_text, self.exam_types)))


def _matching_source_paper_ids(
    conn: sqlite3.Connection, filters: QuestionReadFilters, exam_types: frozenset[str],
) -> tuple[int, ...]:
    from question_bank.services.exam_reference import is_entrance_paper

    years = set(filter(None, map(_filter_text, filters.years)))
    grades = set(filter(None, map(_filter_text, filters.grades)))
    paper_ids = {paper_id for paper_id in filters.paper_ids if paper_id > 0}
    matching = []
    for row in conn.execute(
        "SELECT id,title,exam_type,year,grade,semester,textbook_version FROM papers "
        "WHERE deleted_at IS NULL AND COALESCE(import_status,'')<>'deleted'",
    ):
        if (paper_ids and row['id'] not in paper_ids
                or years and str(row['year']) not in years
                or grades and row['grade'] not in grades):
            continue
        recorded_type = _filter_text(row['exam_type'])
        term_type = next((label for label in ('期中', '期末') if label in recorded_type), None)
        entrance = term_type is None and is_entrance_paper(dict(row))
        paper_type = '中考' if entrance else term_type or recorded_type
        if paper_type not in exam_types and recorded_type not in exam_types:
            continue
        if paper_type == '中考' and not entrance:
            continue
        if filters.curriculum_volume_ids and not entrance:
            volume = curriculum_volume(
                grade=row['grade'], semester=row['semester'], textbook_version=row['textbook_version'],
            )
            if volume is None or volume['id'] not in filters.curriculum_volume_ids:
                continue
        matching.append(int(row['id']))
    return tuple(matching)


@dataclass(frozen=True, slots=True)
class QuestionReadPage:
    items: list[dict[str, Any]]
    total: int
    page: int
    page_size: int
    total_pages: int


@contextmanager
def _read_connection(db_path: Path) -> Iterator[sqlite3.Connection]:
    requested = Path(db_path).resolve(strict=False)
    active = _ACTIVE_READ_SCOPE.get()
    if active is not None and active.source == requested:
        yield active.connection
        return
    from question_bank.training_criteria.analysis import source_content_hash_reuse
    generation = _source_generation_token(requested)
    connection = _open_direct_read_connection(requested)
    token = _ACTIVE_READ_SCOPE.set(
        _ActiveQuestionReadScope(
            source=requested,
            connection=connection,
            generation=generation,
        )
    )
    try:
        with source_content_hash_reuse():
            yield connection
    except sqlite3.Error as exc:
        raise _direct_read_error(exc) from exc
    finally:
        _ACTIVE_READ_SCOPE.reset(token)
        connection.close()


# WAL readers never block the grading/import writers; the busy timeout only
# covers -shm handover windows.  Reads run inside one deferred transaction so
# every statement of a request observes the same committed generation.
_DIRECT_READ_BUSY_TIMEOUT_SECONDS = 5.0


def _open_direct_read_connection(source: Path) -> sqlite3.Connection:
    try:
        connection = sqlite3.connect(
            f"{source.as_uri()}?mode=ro",
            uri=True,
            timeout=_DIRECT_READ_BUSY_TIMEOUT_SECONDS,
        )
    except sqlite3.Error as exc:
        raise _direct_read_error(exc) from exc
    connection.row_factory = sqlite3.Row
    try:
        connection.execute("PRAGMA query_only = ON")
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("BEGIN DEFERRED")
    except sqlite3.Error as exc:
        connection.close()
        raise _direct_read_error(exc) from exc
    return connection


def _direct_read_error(exc: sqlite3.Error) -> QuestionBankSnapshotError:
    text = str(exc).casefold()
    if "locked" in text or "busy" in text:
        return QuestionBankSnapshotBusy(
            "Question bank is busy; retry shortly"
        )
    return QuestionBankSnapshotUnavailable(
        "Question bank is unavailable"
    )


@contextmanager
def captured_sqlite_read_connection(
    db_path: Path,
    *,
    required_tables: frozenset[str],
    check_same_thread: bool = True,
) -> Iterator[sqlite3.Connection]:
    with _captured_snapshot_candidate(db_path) as candidate:
        conn = _open_snapshot_connection(
            candidate,
            required_tables=required_tables,
            check_same_thread=check_same_thread,
        )
        try:
            yield conn
        except sqlite3.DatabaseError as exc:
            raise QuestionBankSnapshotUnavailable(
                "Question bank snapshot is unavailable"
            ) from exc
        finally:
            conn.close()


@contextmanager
def captured_sqlite_snapshot_path(
    db_path: Path,
    *,
    required_tables: frozenset[str],
) -> Iterator[Path]:
    with _captured_snapshot_candidate(db_path) as candidate:
        validation = _open_snapshot_connection(
            candidate,
            required_tables=required_tables,
        )
        validation.close()
        yield candidate


def _snapshot_compare_hook(_source: Path, _attempt: int) -> None:
    """Deterministic capture barrier; production intentionally does nothing."""


@contextmanager
def _captured_snapshot_candidate(db_path: Path) -> Iterator[Path]:
    source = Path(db_path).resolve(strict=False)
    deadline = time.monotonic() + _SNAPSHOT_DEADLINE_SECONDS

    for attempt in range(1, _SNAPSHOT_MAX_ATTEMPTS + 1):
        if attempt > 1 and time.monotonic() >= deadline:
            break
        try:
            temporary = tempfile.TemporaryDirectory(
                prefix="question-bank-snapshot-"
            )
        except OSError as exc:
            raise QuestionBankSnapshotUnavailable(
                "Question bank snapshot is unavailable"
            ) from exc

        try:
            candidate = _capture_snapshot_attempt(
                source,
                Path(temporary.name),
                attempt=attempt,
                deadline=deadline,
            )
        except _SnapshotChanged:
            temporary.cleanup()
            continue
        except _SnapshotSourceUnavailable as exc:
            temporary.cleanup()
            raise QuestionBankSnapshotUnavailable(
                "Question bank snapshot is unavailable"
            ) from exc

        try:
            yield candidate
        finally:
            temporary.cleanup()
        return

    raise QuestionBankSnapshotBusy(
        "Question bank snapshot is temporarily busy"
    )


def _capture_snapshot_attempt(
    source: Path,
    attempt_root: Path,
    *,
    attempt: int,
    deadline: float,
) -> Path:
    candidate = attempt_root / source.name
    source_wal = Path(f"{source}-wal")
    candidate_wal = Path(f"{candidate}-wal")
    rollback_journal = Path(f"{source}-journal")

    _reject_visible_rollback_journal(rollback_journal)
    main_first = _copy_required_source(source, candidate, deadline=deadline)
    _reject_visible_rollback_journal(rollback_journal)
    wal_first = _copy_optional_source(
        source_wal,
        candidate_wal,
        deadline=deadline,
    )
    _reject_visible_rollback_journal(rollback_journal)

    _snapshot_compare_hook(source, attempt)

    wal_second = _compare_optional_source(
        source_wal,
        candidate_wal,
        expected=wal_first,
        deadline=deadline,
    )
    _reject_visible_rollback_journal(rollback_journal)
    main_second = _compare_required_source(
        source,
        candidate,
        deadline=deadline,
    )
    _reject_visible_rollback_journal(rollback_journal)

    if main_first != main_second or wal_first != wal_second:
        raise _SnapshotChanged("Question bank source generation changed")
    return candidate


def _copy_required_source(
    source: Path,
    candidate: Path,
    *,
    deadline: float,
) -> _FileIdentity:
    try:
        with source.open("rb") as source_handle, candidate.open("xb") as target:
            before = _regular_file_identity(source_handle)
            _stream_copy(source_handle, target, deadline=deadline)
            after = _regular_file_identity(source_handle)
    except FileNotFoundError as exc:
        raise _SnapshotSourceUnavailable("Question bank source is unavailable") from exc
    except OSError as exc:
        raise _SnapshotSourceUnavailable("Question bank source is unavailable") from exc
    if before != after:
        raise _SnapshotChanged("Question bank source changed during copy")
    return before


def _copy_optional_source(
    source: Path,
    candidate: Path,
    *,
    deadline: float,
) -> _FileIdentity | None:
    try:
        source_handle = source.open("rb")
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise _SnapshotSourceUnavailable("Question bank WAL is unavailable") from exc

    try:
        with source_handle, candidate.open("xb") as target:
            before = _regular_file_identity(source_handle)
            _stream_copy(source_handle, target, deadline=deadline)
            after = _regular_file_identity(source_handle)
    except OSError as exc:
        raise _SnapshotSourceUnavailable("Question bank WAL is unavailable") from exc
    if before != after:
        raise _SnapshotChanged("Question bank WAL changed during copy")
    return before


def _compare_required_source(
    source: Path,
    candidate: Path,
    *,
    deadline: float,
) -> _FileIdentity:
    try:
        return _compare_source_to_candidate(source, candidate, deadline=deadline)
    except FileNotFoundError as exc:
        raise _SnapshotChanged("Question bank source disappeared") from exc
    except OSError as exc:
        raise _SnapshotChanged("Question bank source comparison failed") from exc


def _compare_optional_source(
    source: Path,
    candidate: Path,
    *,
    expected: _FileIdentity | None,
    deadline: float,
) -> _FileIdentity | None:
    if expected is not None:
        try:
            return _compare_source_to_candidate(source, candidate, deadline=deadline)
        except FileNotFoundError as exc:
            raise _SnapshotChanged("Question bank WAL disappeared") from exc
        except OSError as exc:
            raise _SnapshotChanged("Question bank WAL comparison failed") from exc

    try:
        source_handle = source.open("rb")
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise _SnapshotSourceUnavailable("Question bank WAL is unavailable") from exc
    with source_handle:
        before = _regular_file_identity(source_handle)
        after = _regular_file_identity(source_handle)
    if before != after:
        raise _SnapshotChanged("Question bank WAL changed while appearing")
    raise _SnapshotChanged("Question bank WAL appeared during capture")


def _compare_source_to_candidate(
    source: Path,
    candidate: Path,
    *,
    deadline: float,
) -> _FileIdentity:
    with source.open("rb") as source_handle, candidate.open("rb") as target:
        before = _regular_file_identity(source_handle)
        target_info = os.fstat(target.fileno())
        if not stat.S_ISREG(target_info.st_mode):
            raise _SnapshotSourceUnavailable(
                "Question bank snapshot candidate is unavailable"
            )
        while True:
            _check_snapshot_deadline(deadline)
            source_chunk = source_handle.read(_SNAPSHOT_CHUNK_SIZE)
            target_chunk = target.read(_SNAPSHOT_CHUNK_SIZE)
            if source_chunk != target_chunk:
                raise _SnapshotChanged("Question bank source bytes changed")
            if not source_chunk:
                break
        after = _regular_file_identity(source_handle)
    if before != after:
        raise _SnapshotChanged("Question bank source changed during comparison")
    return before


def _stream_copy(
    source: BinaryIO,
    target: BinaryIO,
    *,
    deadline: float,
) -> None:
    while True:
        _check_snapshot_deadline(deadline)
        chunk = source.read(_SNAPSHOT_CHUNK_SIZE)
        if not chunk:
            return
        target.write(chunk)


def _regular_file_identity(handle: BinaryIO) -> _FileIdentity:
    info = os.fstat(handle.fileno())
    if not stat.S_ISREG(info.st_mode):
        raise _SnapshotSourceUnavailable("Question bank source is not a regular file")
    device = int(info.st_dev) if getattr(info, "st_dev", 0) else None
    inode = int(info.st_ino) if getattr(info, "st_ino", 0) else None
    return _FileIdentity(
        mode=int(info.st_mode),
        device=device,
        inode=inode,
        size=int(info.st_size),
        mtime_ns=int(info.st_mtime_ns),
        ctime_ns=int(info.st_ctime_ns),
    )


def _reject_visible_rollback_journal(journal: Path) -> None:
    try:
        handle = journal.open("rb")
    except FileNotFoundError:
        return
    except OSError as exc:
        raise _SnapshotChanged("Question bank rollback journal is unstable") from exc
    with handle:
        before = _regular_file_identity(handle)
        after = _regular_file_identity(handle)
    if before != after:
        raise _SnapshotChanged("Question bank rollback journal changed")
    raise _SnapshotChanged("Question bank rollback journal is visible")


def _check_snapshot_deadline(deadline: float) -> None:
    if time.monotonic() >= deadline:
        raise _SnapshotChanged("Question bank snapshot deadline elapsed")


def _open_snapshot_connection(
    candidate: Path,
    *,
    required_tables: frozenset[str] = _SNAPSHOT_REQUIRED_TABLES,
    check_same_thread: bool = True,
    validate_snapshot: bool = True,
) -> sqlite3.Connection:
    conn: sqlite3.Connection | None = None
    try:
        uri = f"{candidate.resolve(strict=True).as_uri()}?mode=ro"
        conn = instrument_sqlite_connection(
            sqlite3.connect(
                uri,
                uri=True,
                isolation_level=None,
                check_same_thread=check_same_thread,
            )
        )
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA query_only = ON")
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA busy_timeout = 5000")
        conn.execute("BEGIN")
        if validate_snapshot:
            quick_check = conn.execute("PRAGMA quick_check").fetchall()
            if len(quick_check) != 1 or str(quick_check[0][0]).casefold() != "ok":
                raise sqlite3.DatabaseError("Snapshot quick_check failed")
            placeholders = ", ".join("?" for _ in required_tables)
            rows = conn.execute(
                f"""
                SELECT name
                FROM sqlite_master
                WHERE type = 'table' AND name IN ({placeholders})
                """,
                tuple(sorted(required_tables)),
            ).fetchall()
            available_tables = {str(row[0]) for row in rows}
            if not required_tables.issubset(available_tables):
                raise sqlite3.DatabaseError("Snapshot schema is unavailable")
        return conn
    except (OSError, sqlite3.DatabaseError) as exc:
        if conn is not None:
            conn.close()
        raise QuestionBankSnapshotUnavailable(
            "Question bank snapshot is unavailable"
        ) from exc


def _source_generation_token(db_path: Path) -> tuple[object, ...] | None:
    source = Path(db_path).resolve(strict=False)
    journal = Path(f"{source}-journal")
    if journal.exists():
        return None
    from integration.data_generation import data_versions
    versions = data_versions(source)
    materials = versions.get("materials") if versions is not None else None
    if materials is not None:
        # 触发器按类别记数：训练草稿与作业簿记不再使题库读缓存失效。
        try:
            info = source.stat()
        except OSError:
            return None
        return (str(source), "dv", int(materials), int(versions.get("essay_tasks", 0)),
                info.st_dev, info.st_ino, int(versions.get("materials_global", 0)))
    token: list[object] = [str(source)]
    for candidate in (source, Path(f"{source}-wal")):
        try:
            info = candidate.stat()
        except FileNotFoundError:
            if candidate == source:
                return None
            token.append(None)
            continue
        except OSError:
            return None
        if not stat.S_ISREG(info.st_mode):
            return None
        identity = (
            int(info.st_dev),
            int(info.st_ino),
            int(info.st_size),
            int(info.st_mtime_ns),
            int(info.st_ctime_ns),
        )
        if candidate != source and int(info.st_size) == 0:
            # An empty WAL carries no frames; read-only connections delete it
            # on close, so "absent" and "zero length" must share one token or
            # every read would mint a fresh generation for identical data.
            identity = None
        token.append(identity)
    return tuple(token)


def _taxonomy_generation_token() -> tuple[object, ...]:
    from path_manager import get_path_manager
    state_path = get_path_manager().taxonomy_state_path.resolve(strict=False)
    token: list[object] = [str(state_path)]
    for candidate in (
        state_path,
        state_path.with_name(f"{state_path.name}.bak"),
    ):
        try:
            info = candidate.stat()
        except (FileNotFoundError, OSError):
            token.append(None)
            continue
        token.append(
            (
                int(info.st_size),
                int(info.st_mtime_ns),
                int(info.st_ctime_ns),
            )
        )
    return tuple(token)


def _read_result_cache_get(key: tuple[object, ...], *, shared: bool = False) -> object:
    with _READ_RESULT_CACHE_LOCK:
        value = _READ_RESULT_CACHE.get(key, _CACHE_MISS)
        if value is _CACHE_MISS:
            return _CACHE_MISS
        _READ_RESULT_CACHE.move_to_end(key)
    # Only in-process snapshots produced below are deserialized. No file or
    # request supplies a pickle. Readers get independent, mutable page trees.
    return value if shared else pickle.loads(value)


def _read_cache_group(key: tuple[object, ...]) -> object:
    if key[0] == "questions" and key[-1].include_skills:
        return "skill_questions"
    return key[0]


def _read_result_cache_put(key: tuple[object, ...], value: object) -> None:
    # Serialize outside the lock so a large page never blocks unrelated hits.
    stored = value if key[0] == "exam_references" else pickle.dumps(value, pickle.HIGHEST_PROTOCOL)
    with _READ_RESULT_CACHE_LOCK:
        # Exam references are an internal read-only index; public results
        # receive independent copies.
        _READ_RESULT_CACHE[key] = stored
        _READ_RESULT_CACHE.move_to_end(key)
        if key[0] == "collapsed_ids":
            # Group keys contain a candidate set, not just a 20-row page.
            # Keep fewer of these so changing filters cannot retain dozens
            # of full-bank identity maps.
            group_keys = [candidate for candidate in _READ_RESULT_CACHE if candidate[0] == "collapsed_ids"]
            for stale in group_keys[:-8]:
                del _READ_RESULT_CACHE[stale]
        group = _read_cache_group(key)
        if group in _BROWSE_CACHE_LIMITS:
            group_keys = [candidate for candidate in _READ_RESULT_CACHE if _read_cache_group(candidate) == group]
            for stale in group_keys[:-_BROWSE_CACHE_LIMITS[group]]:
                del _READ_RESULT_CACHE[stale]
        while len(_READ_RESULT_CACHE) > _READ_RESULT_CACHE_LIMIT:
            # Browsing many pages/filters must not evict the expensive bank
            # projection and force thousands of source checks on refresh.
            stale = next(candidate for candidate in _READ_RESULT_CACHE if _read_cache_group(candidate) not in _BROWSE_CACHE_LIMITS)
            del _READ_RESULT_CACHE[stale]



class QuestionBankReadService:
    def __init__(self, db_path: Path, *, data_root: Path | None = None) -> None:
        self.db_path = Path(db_path)
        self.data_root = Path(data_root) if data_root is not None else None
        self._cache_data_root = (
            str(self.data_root.resolve(strict=False))
            if self.data_root is not None
            else None
        )

    def _browse_version(self, kind: str) -> tuple | None:
        if _ACTIVE_READ_SCOPE.get() is not None:
            # An outer read may have pinned an earlier SQLite snapshot.
            return None
        generation = _source_generation_token(self.db_path)
        if not generation or generation[1] != "dv":
            # The materials version covers assets too. Without trigger
            # coverage we must read the source, even if its mtime is unchanged.
            return None
        taxonomy = _taxonomy_generation_token() if kind in {"facets", "question_refs", "detail", "questions"} else None
        projection = None
        if kind != "media":
            from integration.data_generation import database_change_stamp
            from question_bank.services.question_projection import projection_path

            try:
                projection = database_change_stamp(projection_path(self.db_path, self.data_root))
            except OSError:
                return None
        return generation, self._cache_data_root, taxonomy, projection

    def _browse(
        self, kind: str, args: tuple, read: Callable[[], _ReadResult],
    ) -> _ReadResult:
        version = self._browse_version(kind)
        key = (kind, version, *args)
        if version is not None:
            cached = _read_result_cache_get(key)
            if cached is not _CACHE_MISS:
                return cached  # type: ignore[return-value]
        with _read_connection(self.db_path):
            result = read()
        if version is not None and version == self._browse_version(kind):
            _read_result_cache_put(key, result)
        return result

    def _asset_generation(self, *, refresh: bool = False) -> tuple[tuple | None, dict | None]:
        """Reuse safe asset metadata within a request; unsafe reads disable caching."""
        root = self._cache_data_root or str(self.db_path.parent.parent.resolve(strict=False))
        scope = _ACTIVE_READ_SCOPE.get()
        if not refresh and scope is not None and root in scope.asset_generations:
            return scope.asset_generations[root]
        from integration.data_generation import data_versions
        versions = data_versions(self.db_path)
        materials = versions.get("materials") if versions is not None else None
        if materials is not None:
            # 资源文件只能随题库写入变化；materials 版本覆盖扫描结果，跳过目录扫描。
            result = (("dv", str(self.db_path.resolve(strict=False)),
                       int(materials)), None)
        else:
            # Uncovered versions disable the existing read cache; ordinary
            # reads never replace a missing category with a whole asset scan.
            result = (None, None)
        if not refresh and scope is not None:
            scope.asset_generations[root] = result
        return result

    def _analysis_materials(
        self, conn: sqlite3.Connection, question_ids: Iterable[int],
    ) -> dict[int, dict[str, bool]]:
        """Saved evidence and criterion readiness from the stored question projection."""
        from question_bank.services.question_projection import analysis_states
        return analysis_states(conn, self.db_path, self.data_root, question_ids)

    def _display_page_tags(self, conn: sqlite3.Connection, question_ids: list[int], *,
                           allow_legacy: bool = False) -> dict[int, list[dict[str, Any]]]:
        """Only the page's already-normalized display names; paid inputs keep their source reader."""
        from question_bank.services.question_projection import attach_projection
        attach_projection(conn, self.db_path, self.data_root)
        if not question_ids:
            return {}
        rows = conn.execute("SELECT question_id,json_extract(payload,'$.public_tags') "
            'FROM proj.question_projection WHERE question_id IN (SELECT value FROM json_each(?))',
            (json.dumps(question_ids),)).fetchall()
        tags = {int(qid): json.loads(value) for qid, value in rows if value is not None}
        missing = [qid for qid in question_ids if qid not in tags]
        if missing:
            if not allow_legacy:
                raise QuestionBankSnapshotUnavailable('题目标签展示资料尚未整理，请先完成题库资料维护。')
            tags.update(_load_page_tags(conn, missing, current_knowledge=self.current_knowledge))
        return tags

    def _criteria_needs_review_ids(
        self, conn: sqlite3.Connection, question_ids: Iterable[int],
    ) -> set[int]:
        return {qid for qid, material in self._analysis_materials(conn, question_ids).items()
                if material["criteria_needs_review"]}

    @property
    def current_knowledge(self) -> CurrentKnowledgeResolver | None:
        active = _ACTIVE_READ_SCOPE.get()
        if (
            active is None
            or active.source != self.db_path.resolve(strict=False)
        ):
            return None
        if active.current_knowledge is _CURRENT_KNOWLEDGE_NOT_LOADED:
            try:
                active.current_knowledge = CurrentKnowledgeResolver.from_connection(
                    active.connection
                )
            except CurrentKnowledgeUnavailable:
                active.current_knowledge = None
        if isinstance(active.current_knowledge, CurrentKnowledgeResolver):
            return active.current_knowledge
        return None

    def _skill_snapshot(self, *, volume_id: str | None = None,
                        question_ids: tuple[int, ...] | None = None,
                        card_labels: bool = False) -> dict[str, Any]:
        """Skill snapshot of one volume, some questions or the whole bank from stored rows."""
        from question_bank.services.question_projection import load_snapshot
        from question_bank.services.question_skill_index import load_skill_inventory, _skill_nodes
        with _read_connection(self.db_path) as conn:
            if question_ids is not None:
                return load_snapshot(conn, self.db_path, self.data_root, question_ids,
                                     card_labels=card_labels)
            scope = _ACTIVE_READ_SCOPE.get()
            if scope is not None and scope.skill_inventory is None:
                scope.skill_inventory = load_skill_inventory(conn)
            inventory = scope.skill_inventory if scope is not None else load_skill_inventory(conn)
            if not inventory["nodes"]:
                inventory["nodes"] = _skill_nodes(conn, inventory["release"])
            selected = (sorted(inventory["volumes"].get(volume_id, ())) if volume_id is not None
                        else sorted(question_ids) if question_ids is not None else None)
            return load_snapshot(conn, self.db_path, self.data_root, selected, inventory=inventory)

    def _skill_inventory(self, conn, generation):
        from question_bank.services.question_skill_index import load_skill_inventory
        scope = _ACTIVE_READ_SCOPE.get()
        if scope is not None and scope.skill_inventory is not None:
            return scope.skill_inventory
        inventory = load_skill_inventory(conn, include_nodes=False)
        if scope is not None:
            scope.skill_inventory = inventory
        return inventory

    def volume_source_version(self, volume_id: str):
        from integration.data_generation import question_version_state
        state = question_version_state(self.db_path)
        if state is None:
            return self._asset_generation(refresh=True)[0]
        with _read_connection(self.db_path) as conn:
            inventory = self._skill_inventory(conn, None)
            ids = set(inventory['volumes'].get(volume_id, ()))
            # A reused question may belong to several papers; every contributing
            # paper's metadata participates even if its canonical owner is elsewhere.
            papers = tuple(tuple(row) for row in conn.execute(
                'SELECT id,title,exam_type,year,grade,semester,textbook_version,updated_at FROM papers ORDER BY id')
                if ids.intersection(inventory['members'].get(int(row[0]), ())))
        return ('volume-materials-v1', str(self.db_path.resolve(strict=False)), state.materials_global,
                tuple((qid, state.versions.get(qid, 0)) for qid in sorted(ids)), papers)

    def skill_index(self, curriculum_volume_id: str) -> dict[str, Any]:
        from question_bank.services.question_projection import attach_projection
        with _read_connection(self.db_path) as conn:
            attach_projection(conn, self.db_path, self.data_root)
            row = conn.execute(
                "SELECT payload FROM proj.volume_skill_index WHERE volume_id=?",
                (curriculum_volume_id,)).fetchone()
            if row is None:
                raise QuestionBankSnapshotUnavailable('本册题目统计尚未整理，请先完成题库资料维护。')
            return json.loads(row[0])

    def chapter_exam_profile(self, curriculum_volume_id: str, *,
                             section_ids: Iterable[str] | None = None) -> dict[str, Any]:
        """章节考情：本册期中/期末卷的出卷统计，只读、无模型调用。"""
        from question_bank.services.question_projection import volume_exam_profile
        from question_bank.taxonomy.curriculum_catalog import curriculum_volume

        if curriculum_volume(volume_id=curriculum_volume_id) is None:
            raise ValueError("请选择有效的教学学期")
        with _read_connection(self.db_path) as conn:
            profile = volume_exam_profile(conn, self.db_path, self.data_root, curriculum_volume_id)
            # 仅整册章节考情需要跨节去重。试卷评价按小节读取，保持原来的返回结构。
            if section_ids is None:
                from question_bank.services.chapter_exam_profile import include_chapter_group_counts
                inputs = conn.execute(
                    "SELECT json_extract(payload, '$.recs') FROM proj.volume_exam_inputs WHERE volume_id=?",
                    (curriculum_volume_id,),
                ).fetchone()
                if inputs and inputs[0]:
                    include_chapter_group_counts(profile, json.loads(inputs[0]).values())
        if section_ids is None:
            return profile
        selected = frozenset(section_ids)
        return {**profile, 'chapters': [
            {**chapter, 'sections': sections}
            for chapter in profile['chapters']
            if (sections := [section for section in chapter['sections'] if section['id'] in selected])
        ]}

    def exam_frequency(self) -> dict[int, tuple[float | None, float | None]]:
        """每题考频：(期中同源卷组覆盖率, 期末同源卷组覆盖率)，章节考情口径。

        某阶段剔除自有卷组后没有卷组时该阶段为 None，表示没有分母而不是 0%。"""
        from question_bank.services.question_projection import exam_frequencies

        with _read_connection(self.db_path) as conn:
            return exam_frequencies(conn, self.db_path, self.data_root)

    def standard_summary(self, curriculum_volume_id: str) -> dict[str, Any]:
        """Current teaching standard, release history and volume-level counts."""
        from question_bank.services.question_skill_index import _anchor_names, skill_anchor_ids
        from question_bank.services.question_projection import teacher_versions
        from question_bank.services.skill_gaps import gap_items
        from question_bank.taxonomy.curriculum_catalog import curriculum_volume

        volume = curriculum_volume(volume_id=curriculum_volume_id)
        if volume is None:
            raise ValueError("请选择有效的教学学期")
        with _read_connection(self.db_path) as conn:
            snapshot = self._skill_snapshot(volume_id=curriculum_volume_id)
            rows = conn.execute(
                "SELECT release_id, taxonomy_revision, status, activated_at, created_at "
                "FROM knowledge_graph_releases ORDER BY created_at DESC, release_id DESC"
            ).fetchall()
            events = {
                str(row["release_id"]): str(row["reason"] or "")
                for row in conn.execute(
                    "SELECT release_id, reason FROM knowledge_graph_release_events "
                    "WHERE event_type = 'activated'"
                )
            }
            protected = teacher_versions(conn, self.db_path, self.data_root)
        versions = [
            {
                "release_id": str(row["release_id"]),
                "label": _release_label(str(row["release_id"])),
                "taxonomy_revision": row["taxonomy_revision"],
                "status": str(row["status"]),
                "activated_at": row["activated_at"],
                "reason": events.get(str(row["release_id"]), ""),
            }
            for row in rows
        ]
        versions.sort(
            key=lambda item: (
                str(item["activated_at"] or ""),
                str(item["release_id"]),
            ),
            reverse=True,
        )
        active = next(
            (
                {
                    key: item[key]
                    for key in (
                        "release_id",
                        "label",
                        "taxonomy_revision",
                        "activated_at",
                        "reason",
                    )
                }
                for item in versions
                if item["status"] == "active"
            ),
            None,
        )
        volume = dict(volume)
        anchor_names = _anchor_names(volume)
        skill_count = sum(
            1
            for key, node in snapshot["nodes"].items()
            if key.startswith("sk_") and skill_anchor_ids(node, volume, names=anchor_names)
        )
        question_ids = set(snapshot["volumes"].get(curriculum_volume_id, ()))
        gaps = gap_items(snapshot, curriculum_volume_id, protected, volume)
        return {
            "curriculum_volume_id": curriculum_volume_id,
            "graph_release_id": snapshot["release"],
            "active_release": active,
            "versions": versions,
            "skill_count": skill_count,
            "question_count": len(question_ids),
            "unlinked_question_count": len(
                (question_ids & snapshot["unlinked"]) - snapshot["no_usable"]
            ),
            "no_usable_evidence_count": len(
                question_ids & snapshot["no_usable"]
            ),
            "gap_point_count": len(gaps),
            "unlocated_gap_point_count": sum(
                1
                for item in gaps
                if not item["section_key"] and not item["chapter_key"]
            ),
            "model_calls": 0,
        }

    def list_papers(self, *, deleted: bool = False, include_analysis: bool = True,
                    paper_ids: Iterable[int] | None = None) -> list[dict[str, Any]]:
        selected = None if paper_ids is None else tuple(sorted({int(qid) for qid in paper_ids if int(qid) > 0}))
        if selected == ():
            return []
        def read() -> list[dict[str, Any]]:
            items = self._list_papers(deleted=deleted, include_analysis=include_analysis, paper_ids=selected)
            # Legacy needs_review also meant OCR or missing answers. Only show
            # actionable evidence saved with a particular import.
            from question_bank.services.import_notes import read_notes
            for item in items:
                if self.data_root and item.get("import_status") == "needs_review":
                    try:
                        item["import_issue_count"] = len(read_notes(self.data_root, item["id"])["issues"])
                    except (OSError, ValueError, KeyError, TypeError):
                        pass  # A damaged optional note must not hide a paper.
            if not include_analysis:
                for item in items:
                    item["analysis_loaded"] = False
            return items

        return self._browse("papers", (bool(deleted), include_analysis, selected), read)

    def _list_papers(self, *, deleted: bool = False, include_analysis: bool = True,
                     paper_ids: tuple[int, ...] | None = None) -> list[dict[str, Any]]:
        paper_tag_types = ANALYSIS_TAG_TYPES + (
            "curriculum_section",
            "prerequisite",
            "tag_status",
        )
        tag_placeholders = ", ".join("?" for _ in paper_tag_types)
        visible_question_sql = (
            """
            q.id IS NOT NULL
            AND q.paper_delete_operation_id = p.delete_operation_id
            """
            if deleted
            else """
            q.id IS NOT NULL
            AND COALESCE(q.is_deleted, 0) = 0
            """
        )
        paper_state_sql = (
            "COALESCE(p.import_status, '') = 'deleted'"
            if deleted
            else "COALESCE(p.import_status, '') <> 'deleted'"
        )
        if paper_ids is not None:
            paper_state_sql += ' AND p.id IN (' + ','.join(str(pid) for pid in paper_ids) + ')'
        order_sql = (
            "p.updated_at DESC, p.id DESC"
            if deleted
            else "p.created_at DESC, p.id DESC"
        )
        tag_conditions = {
            "has_analysis_tag": f"tag.tag_type IN ({tag_placeholders})",
            "has_ability": "tag.tag_type='ability'",
            "has_knowledge": "tag.tag_type='knowledge_point'",
            "has_prerequisite": "tag.tag_type='prerequisite'",
            "has_scope": "tag.tag_type IN ('exam_scope','curriculum_section')",
            "derived_pending": "tag.tag_type='tag_status' AND tag.tag_value='derived_pending'",
        }
        tag_summary_sql = "SELECT id AS question_id," + ",".join(
            "EXISTS(SELECT 1 FROM question_tags tag WHERE tag.question_id=questions.id "
            f"AND ({condition}) AND COALESCE(tag.tag_value,'')<>'') AS {name}"
            for name, condition in tag_conditions.items()) + " FROM questions"
        with _read_connection(self.db_path) as conn:
            if include_analysis and not deleted:
                from question_bank.services.question_projection import attach_projection
                attach_projection(conn, self.db_path, self.data_root)
                material_source = ('SELECT question_id,evidence_ready,criteria_ready,criteria_needs_review,'
                    'nonobjective_points FROM proj.question_projection')
                unlinked_sql = ('material.nonobjective_points>0 AND NOT EXISTS ('
                    'SELECT 1 FROM proj.question_projection_skill skill WHERE skill.question_id=q.id)')
            else:
                material_source = ('SELECT NULL AS question_id,0 AS evidence_ready,0 AS criteria_ready,'
                                   '0 AS criteria_needs_review,0 AS nonobjective_points WHERE 0')
                unlinked_sql = '0'
            rows = conn.execute(
                f"""
                WITH material_state AS (
                    {material_source}
                ), tag_summary AS (
                    {tag_summary_sql}
                )
                SELECT
                    p.id,
                    p.title,
                    p.source_file AS _source_file,
                    p.is_exam_reference,
                    p.year_confirmed,
                    p.year,
                    p.province,
                    p.city,
                    p.district,
                    p.exam_type,
                    p.grade,
                    p.semester,
                    p.folder_name,
                    p.textbook_version,
                    p.import_status,
                    p.created_at,
                    p.updated_at,
                    COUNT(CASE
                        WHEN {visible_question_sql}
                        THEN 1
                    END) AS question_count,
                    COUNT(CASE
                        WHEN {visible_question_sql}
                         AND ts.has_analysis_tag = 1
                        THEN 1
                    END) AS tagged_any_question_count,
                    COUNT(CASE
                        WHEN {visible_question_sql}
                         AND ts.has_ability = 1
                         AND (
                            (
                                 ts.has_knowledge = 1
                                AND ts.has_scope = 1
                            )
                             OR ts.has_prerequisite = 1
                            OR ts.derived_pending = 1
                         )
                         AND CAST(q.difficulty AS REAL) BETWEEN 1 AND 10
                        THEN 1
                    END) AS tagged_question_count,
                    COUNT(CASE
                        WHEN {visible_question_sql}
                         AND material.evidence_ready = 1
                        THEN 1
                    END) AS evidence_question_count,
                    COUNT(CASE
                        WHEN {visible_question_sql}
                         AND material.criteria_ready = 1
                        THEN 1
                    END) AS criteria_question_count,
                    COUNT(CASE
                        WHEN {visible_question_sql}
                         AND material.criteria_needs_review = 1
                        THEN 1
                    END) AS criteria_needs_review_count,
                    COUNT(DISTINCT CASE WHEN {visible_question_sql} AND ({unlinked_sql})
                        THEN q.id END) AS skill_unlinked_question_count,
                    COUNT(CASE
                        WHEN {visible_question_sql}
                         AND ts.has_ability = 1
                         AND (
                            (
                                 ts.has_knowledge = 1
                                AND ts.has_scope = 1
                            )
                             OR ts.has_prerequisite = 1
                            OR ts.derived_pending = 1
                         )
                         AND CAST(q.difficulty AS REAL) BETWEEN 1 AND 10
                         AND material.evidence_ready = 1
                         AND material.criteria_ready = 1
                        THEN 1
                    END) AS complete_analysis_count
                FROM papers p
                LEFT JOIN (
                    SELECT id, is_deleted, difficulty, paper_delete_operation_id,
                           paper_id AS _member_paper_id
                    FROM questions
                    UNION ALL
                    SELECT questions.id, questions.is_deleted, questions.difficulty,
                           questions.paper_delete_operation_id, occ.paper_id
                    FROM paper_question_occurrences occ
                    JOIN questions ON questions.id = occ.question_id
                ) q ON q._member_paper_id = p.id
                LEFT JOIN tag_summary ts ON ts.question_id = q.id
                LEFT JOIN material_state material ON material.question_id = q.id
                WHERE {paper_state_sql}
                GROUP BY p.id
                ORDER BY {order_sql}
                """,
                paper_tag_types,
            ).fetchall()
        items: list[dict[str, Any]] = []
        for row in rows:
            item = dict(row)
            from question_bank.services.exam_reference import exam_year, is_entrance_paper, is_shenzhen_paper
            item["exam_year"] = exam_year(item)
            item["is_exam_reference"] = bool(item["is_exam_reference"])
            item["can_be_exam_reference"] = bool(is_entrance_paper(item) and is_shenzhen_paper(item))
            item["is_entrance_exam"] = bool(is_entrance_paper(item))
            item.pop("year_confirmed", None)
            item["source_type"] = _safe_source_type(item.pop("_source_file", None))
            volume = curriculum_volume(
                grade=item.get("grade"),
                semester=item.get("semester"),
                textbook_version=item.get("textbook_version"),
            )
            item["curriculum_volume_id"] = (
                None if volume is None else str(volume["id"])
            )
            items.append(item)
        return items

    def list_questions(self, filters: QuestionReadFilters) -> QuestionReadPage:
        return self._browse("questions", (filters,), lambda: self._list_questions(filters))

    def session_analysis_status(
        self,
        grading_session_id: int,
        *,
        include_question_ids: bool = False,
    ) -> dict[str, Any]:
        """Return the current saved projections for a grading session's linked questions."""
        return self._browse(
            "analysis_status", (int(grading_session_id), include_question_ids),
            lambda: self._session_analysis_status(grading_session_id, include_question_ids),
        )

    def _session_analysis_status(
        self, grading_session_id: int, include_question_ids: bool,
    ) -> dict[str, Any]:
        with _read_connection(self.db_path) as conn:
            rows = conn.execute(
                f"""
                SELECT DISTINCT
                    q.id,
                    q.question_number,
                    CAST(q.difficulty AS REAL) BETWEEN 1 AND 10 AS difficulty_ready,
                    (
                        EXISTS (SELECT 1 FROM question_tags qt
                                WHERE qt.question_id = q.id
                                  AND qt.tag_type = 'ability'
                                  AND COALESCE(qt.tag_value, '') <> '')
                        AND ({_OWNERSHIP_READY_SQL})
                    ) AS tags_ready
                FROM grading_question_links link
                JOIN questions q ON q.id = link.bank_question_id
                WHERE link.grading_session_id = ?
                  AND link.status = 'confirmed'
                  AND COALESCE(q.is_deleted, 0) = 0
                ORDER BY q.id
                """,
                [str(int(grading_session_id))],
            ).fetchall()
            materials = self._analysis_materials(conn, [int(row["id"]) for row in rows])
            items = [dict(row, **materials[int(row["id"])]) for row in rows]
        tagged_ids = [int(item["id"]) for item in items if item["difficulty_ready"] and item["tags_ready"]]
        evidence_ids = [int(item["id"]) for item in items if item["evidence_ready"]]
        criteria_ids = [int(item["id"]) for item in items if item["criteria_ready"]]
        incomplete = [
            item
            for item in items
            if not (
                bool(item["difficulty_ready"])
                and bool(item["tags_ready"])
                and bool(item["evidence_ready"])
                and bool(item["criteria_ready"])
            )
        ]
        return {
            "question_count": len(items),
            "tagged_count": len(tagged_ids),
            "evidence_count": len(evidence_ids),
            "criteria_count": len(criteria_ids),
            "complete_count": len(items) - len(incomplete),
            "incomplete_question_ids": [int(item["id"]) for item in incomplete],
            "incomplete_source_refs": [
                str(item["question_number"] or f"Q{item['id']}")
                for item in incomplete
            ],
            **({"tagged_question_ids": tagged_ids, "evidence_question_ids": evidence_ids,
                "criteria_question_ids": criteria_ids} if include_question_ids else {}),
        }

    def _read_filter_parts(self, filters: QuestionReadFilters, *, taxonomy_expansions: dict[str, tuple[str, ...]] | None = None):
        across_semesters = bool(filters.curriculum_volume_ids)
        scoped_filters = replace(filters, curriculum_volume_ids=()) if across_semesters else filters
        needs_knowledge = bool(filters.knowledge_point or filters.knowledge_points or
            (filters.scope_mode in {'strict', 'primary'} and (filters.exam_scopes or filters.curriculum_sections)))
        source_paper_ids = None
        if exam_types := filters.selected_exam_types:
            with _read_connection(self.db_path) as conn:
                source_paper_ids = _matching_source_paper_ids(conn, filters, exam_types)
        joins, where, params = _question_filter_parts(
            scoped_filters,
            current_knowledge=self.current_knowledge if needs_knowledge else None,
            taxonomy_expansions=taxonomy_expansions,
            source_paper_ids=source_paper_ids,
            db_path=self.db_path,
            data_root=self.data_root,
        )
        progress_order = progress_volume_order(filters.teaching_progress_chapter)
        if not filters.teaching_progress_chapter and filters.scope_mode == "strict":
            progress_order = max(
                (progress_volume_order(key) or 0 for key in
                 (*filters.curriculum_volume_ids, *filters.exam_scopes, *filters.curriculum_sections)),
                default=0,
            )
        if progress_order:
            from question_bank.services.question_projection import attach_projection
            with _read_connection(self.db_path) as conn:
                attach_projection(conn, self.db_path, self.data_root)
            where.append("EXISTS (SELECT 1 FROM proj.question_projection progress "
                         "WHERE progress.question_id=q.id AND progress.effective_min_volume_order<=?)")
            params.append(progress_order)
        if across_semesters:
            from question_bank.services.question_projection import attach_projection
            from question_bank.taxonomy.curriculum_catalog import curriculum_knowledge_node
            volumes = json.dumps(filters.curriculum_volume_ids)
            with _read_connection(self.db_path) as conn:
                attach_projection(conn, self.db_path, self.data_root)
                # Paperless variants, like cross-volume entrance items, are discoverable by
                # direct knowledge without creating a paper occurrence or changing exam counts.
                by_knowledge = {int(qid) for qid, key in conn.execute(
                    "SELECT DISTINCT k.question_id,k.knowledge_key FROM proj.question_projection_knowledge k "
                    "WHERE k.question_id IN (SELECT CAST(json_extract(m.value,'$[0]') AS INTEGER) "
                    "FROM proj.volume_skill_index v,json_each(v.source,'$.entrance') m "
                    "WHERE v.volume_id IN (SELECT value FROM json_each(?)) "
                    "UNION SELECT id FROM questions WHERE paper_id IS NULL AND is_deleted=0 "
                    "AND origin_type='ai_variant')", (volumes,))
                    if (node := curriculum_knowledge_node(key))
                    and node['volume_id'] in filters.curriculum_volume_ids}
            where.append("q.id IN (SELECT CAST(json_extract(m.value,'$[0]') AS INTEGER) "
                "FROM proj.volume_skill_index v,json_each(v.source,'$.volume') m "
                "WHERE v.volume_id IN (SELECT value FROM json_each(?)) AND json_array_length(m.value)=2 "
                "UNION SELECT CAST(value AS INTEGER) FROM json_each(?))")
            params.extend((volumes, json.dumps(sorted(by_knowledge))))
        if filters.analysis_status in {"complete", "incomplete"} or filters.criteria_needs_review:
            from question_bank.services.question_projection import attach_projection
            with _read_connection(self.db_path) as conn:
                attach_projection(conn, self.db_path, self.data_root)
            complete_sql = ("(CAST(q.difficulty AS REAL) BETWEEN 1 AND 10 "
                "AND EXISTS (SELECT 1 FROM question_tags qt WHERE qt.question_id=q.id "
                "AND qt.tag_type='ability' AND COALESCE(qt.tag_value,'')<>'') "
                f"AND ({_OWNERSHIP_READY_SQL}) AND EXISTS (SELECT 1 FROM proj.question_projection material "
                "WHERE material.question_id=q.id AND material.evidence_ready=1 AND material.criteria_ready=1))")
            if filters.analysis_status in {'complete', 'incomplete'}:
                where.append(('' if filters.analysis_status == 'complete' else 'NOT COALESCE')
                             + (complete_sql if filters.analysis_status == 'complete' else f'({complete_sql},0)'))
            if filters.criteria_needs_review:
                where.append('EXISTS (SELECT 1 FROM proj.question_projection material '
                             'WHERE material.question_id=q.id AND material.criteria_needs_review=1)')
        if (filters.type_keys or filters.missing_type or filters.missing_knowledge
                or filters.skill_keys or filters.skill_unlinked):
            from question_bank.services.question_projection import attach_projection
            with _read_connection(self.db_path) as conn:
                attach_projection(conn, self.db_path, self.data_root)
            where.append("p.id IS NOT NULL")
        if filters.type_keys:
            marks = ','.join('?' for _ in filters.type_keys)
            matched = f"SELECT question_id FROM proj.question_projection_type WHERE type_key IN ({marks})"
            params.extend(filters.type_keys)
            if not filters.primary_type_only:
                matched += f" UNION SELECT question_id FROM question_tags WHERE tag_type='secondary_type' AND tag_value IN ({marks})"
                params.extend(filters.type_keys)
            where.append(f"q.id IN ({matched})")
        if filters.excluded_question_ids:
            from question_bank.services.question_identity import same_question_ids
            with _read_connection(self.db_path) as conn:
                originals = same_question_ids(conn, filters.excluded_question_ids, db_path=self.db_path,
                                              data_root=self.data_root or self.db_path.parent.parent)
            where.append("q.id NOT IN (SELECT value FROM json_each(?))")
            params.append(json.dumps(sorted(set().union(*originals.values()))))
        if filters.missing_type:
            where.append("NOT EXISTS (SELECT 1 FROM proj.question_projection_type pt WHERE pt.question_id=q.id)")
        if filters.missing_knowledge:
            where.append("NOT EXISTS (SELECT 1 FROM proj.question_projection pk "
                         "WHERE pk.question_id=q.id AND pk.knowledge_covered=1)")
        if filters.skill_keys:
            marks = ','.join('?' for _ in filters.skill_keys)
            where.append("q.id IN (SELECT question_id FROM proj.question_projection_skill "
                         f"WHERE skill_key IN ({marks}))")
            params.extend(filters.skill_keys)
        if filters.skill_unlinked:
            where.append("EXISTS (SELECT 1 FROM proj.question_projection pu "
                         "WHERE pu.question_id=q.id AND pu.nonobjective_points>0) "
                         "AND NOT EXISTS (SELECT 1 FROM proj.question_projection_skill ps WHERE ps.question_id=q.id)")
        if filters.exam_same_type:
            from question_bank.services.question_projection import same_type_question_ids
            with _read_connection(self.db_path) as conn:
                ids = same_type_question_ids(conn, self.db_path, self.data_root)
            where.append("q.id IN (SELECT CAST(value AS INTEGER) FROM json_each(?))" if ids else "1=0")
            if ids:
                params.append(json.dumps(sorted(ids)))
        if filters.type_keys and not filters.question_ids:
            from question_bank.services.question_projection import blocked_exam_reference_ids
            with _read_connection(self.db_path) as conn:
                blocked = blocked_exam_reference_ids(conn, self.db_path, self.data_root)
            if blocked:
                where.append("q.id NOT IN (SELECT CAST(value AS INTEGER) FROM json_each(?))")
                params.append(json.dumps(blocked))
        if filters.collapse_duplicates:
            from question_bank.services.duplicate_analysis_copy_service import (
                canonical_question_ranks,
                exact_identity_map,
            )
            with _read_connection(self.db_path) as conn:
                ids = [int(row[0]) for row in conn.execute(" ".join([
                    "SELECT DISTINCT q.id FROM questions q", *joins,
                    "WHERE " + " AND ".join(where), "ORDER BY q.id"]), params).fetchall()]
                scope = _ACTIVE_READ_SCOPE.get()
                known = scope.identities.setdefault(self._cache_data_root or str(self.db_path.parent.parent), {}) if scope is not None else {}
                missing = [qid for qid in ids if qid not in known]
                known.update(exact_identity_map(conn, data_root=self.data_root or self.db_path.parent.parent,
                                               question_ids=missing, persist=False))
                identities = {qid: known[qid] for qid in ids if qid in known}
                # Page/sort changes share the same candidate set. Identity
                # revisions still validate file edits; the DB token also
                # invalidates representative choices after manual relabelling.
                generation = scope.generation if scope is not None else _source_generation_token(self.db_path)
                collapse_key = ("collapsed_ids", generation, self._cache_data_root, tuple(ids), tuple(identities.items()))
                cached = _read_result_cache_get(collapse_key) if generation is not None else _CACHE_MISS
                if cached is not _CACHE_MISS:
                    hidden, groups = cached
                    if scope is not None:
                        scope.duplicate_groups = groups
                    if hidden:
                        where.append("q.id NOT IN (" + ",".join("?" for _ in hidden) + ")")
                        params.extend(hidden)
                    return joins, where, params
                ranks = canonical_question_ranks(conn, ids)
            representatives: dict[str, int] = {}
            groups: dict[int, list[int]] = {}
            hidden = []
            for qid in sorted(ids, key=lambda qid: ranks[qid]):
                key = identities.get(qid)
                if key and key in representatives:
                    hidden.append(qid)
                    groups.setdefault(representatives[key], []).append(qid)
                elif key:
                    representatives[key] = qid
            if scope is not None:
                scope.duplicate_groups = groups
            if generation is not None and generation == _source_generation_token(self.db_path):
                _read_result_cache_put(collapse_key, (hidden, groups))
            if hidden:
                where.append("q.id NOT IN (" + ",".join("?" for _ in hidden) + ")")
                params.extend(hidden)
        return joins, where, params

    def _list_questions(self, filters: QuestionReadFilters) -> QuestionReadPage:
        joins, where, params = self._read_filter_parts(filters)
        where_sql = "WHERE " + " AND ".join(where) if where else ""
        count_sql = " ".join(
            [
                "SELECT COUNT(DISTINCT q.id) FROM questions q",
                *joins,
                where_sql,
            ]
        )

        list_joins = list(joins)
        list_params = list(params)
        frequency = None
        frequency_volumes = [str(volume["id"]) for volume in load_curriculum_catalog()["volumes"]]
        if filters.sort in _FREQUENCY_SORTS:
            from question_bank.services.question_projection import prepare_exam_frequency
            with _read_connection(self.db_path) as conn:
                frequency = prepare_exam_frequency(conn, self.db_path, self.data_root)
            if frequency is None:
                frequency_source = ("SELECT question_id, COALESCE(midterm,0.0) AS score_midterm, "
                                    "COALESCE(final,0.0) AS score_final, 0.0 AS score_zhongkao "
                                    "FROM proj.question_exam_frequency WHERE volume_id IN (SELECT value FROM json_each(?))")
                frequency_values = frequency_volumes
            else:
                frequency_source = ("SELECT CAST(json_extract(value, '$[0]') AS INTEGER) AS question_id, "
                                    "json_extract(value, '$[1]') AS score_midterm, "
                                    "json_extract(value, '$[2]') AS score_final, 0.0 AS score_zhongkao FROM json_each(?)")
                frequency_values = [[qid, mid if mid is not None else 0.0, final if final is not None else 0.0]
                                    for qid, (mid, final) in sorted(frequency.items())]
            list_joins.append(
                "LEFT JOIN (" + frequency_source + ") qfc ON qfc.question_id = q.id"
            )
            # The join marker sits after earlier JOIN ?s and before the WHERE ?s;
            # insert the JSON payload at that textual position.
            join_markers = sum(sql.count("?") for sql in joins)
            list_params.insert(
                join_markers,
                json.dumps(frequency_values),
            )
        # A reused question displays the importing paper's own number.
        filtered_by_type = bool(filters.selected_exam_types)
        paper_column = "p.id" if filtered_by_type else "q.paper_id"
        number_select = (
            "COALESCE(occ.question_number, q.question_number) AS question_number"
            if filters.paper_ids or filtered_by_type
            else "q.question_number"
        )
        order_clause = _QUESTION_SORT_CLAUSES[filters.sort]
        prefer_reference = bool(filters.curriculum_volume_ids and not filters.paper_ids and filters.sort == "newest")
        if prefer_reference:
            list_joins.append("LEFT JOIN proj.question_exam_reference qref ON qref.question_id=q.id")
            order_clause = ("CASE WHEN json_extract(qref.assessment,'$.status')='matched' THEN 0 ELSE 1 END, "
                            "COALESCE(json_extract(qref.assessment,'$.matched_paper_count'),0) DESC, "
                            "COALESCE(json_extract(qref.assessment,'$.recent_weight'),0) DESC, " + order_clause)
        if (filters.paper_ids or filtered_by_type) and filters.sort == "paper_order":
            order_clause = order_clause.replace(
                "q.question_number",
                "COALESCE(occ.question_number, q.question_number)",
            )
        list_sql = " ".join(
            [
                f"""
                SELECT DISTINCT
                    q.id,
                    {paper_column} AS paper_id,
                    q.question_number,
                    q.question_type,
                    q.question_text,
                    q.answer_text,
                    q.image_paths AS _image_paths,
                    q.difficulty,
                    q.typicality,
                    q.reason,
                    q.needs_review,
                    q.has_images,
                    q.needs_image_review,
                    q.created_at,
                    q.updated_at,
                    q.origin_type,
                    p.title AS paper_title,
                    p.year,
                    p.province,
                    p.city,
                    p.district,
                    p.exam_type,
                    p.grade,
                    p.semester,
                    p.textbook_version,
                    essay.summary AS _essay_title
                FROM questions q
                """,
                ("JOIN json_each(?) matched ON CAST(matched.key AS INTEGER)=q.id "
                 "JOIN papers p ON p.id=matched.value"
                 if filtered_by_type else "LEFT JOIN papers p ON p.id=q.paper_id"),
                "LEFT JOIN essay_task_records essay ON essay.question_id=q.id AND essay.active=1",
                "WHERE q.id IN ({page_ids})",
            ]
        )
        offset = (filters.page - 1) * filters.page_size

        with _read_connection(self.db_path) as conn:
            if prefer_reference:
                from question_bank.services.question_projection import attach_projection
                attach_projection(conn, self.db_path, self.data_root)
            count_row = conn.execute(count_sql, params).fetchone()
            total = int(count_row[0] or 0)
            if total == 0:
                return QuestionReadPage(items=[], total=0, page=filters.page,
                                        page_size=filters.page_size, total_pages=1)
            # Sort/filter narrow identity rows first; only load the page's
            # long stems/answers afterwards. Preserve occurrence numbering
            # and DISTINCT semantics, including a question in multiple papers.
            page_rows = conn.execute(
                " ".join([f"SELECT DISTINCT q.id, {number_select}, {paper_column} AS paper_id FROM questions q",
                          *list_joins, where_sql, f"ORDER BY {order_clause}", "LIMIT ? OFFSET ?"]),
                [*list_params, filters.page_size, offset],
            ).fetchall()
            page_ids = list(dict.fromkeys(int(row["id"]) for row in page_rows))
            matched_papers = [json.dumps({row['id']: row['paper_id'] for row in page_rows})] if filtered_by_type else []
            full_rows = conn.execute(
                list_sql.format(page_ids=",".join("?" for _ in page_ids)), [*matched_papers, *page_ids],
            ).fetchall() if page_ids else []
            by_id = {int(row["id"]): dict(row) for row in full_rows}
            essay_summaries = {qid: {"title": title, "matches": {}} for qid, row in by_id.items()
                              if (title := row.pop("_essay_title"))}
            if filters.essay_terms and essay_summaries:
                from question_bank.services.essay_tasks import add_matching_labels
                add_matching_labels(conn, essay_summaries, filters.essay_terms)
            rows = [dict(by_id[int(row["id"])], question_number=row["question_number"]) for row in page_rows]
            from question_bank.services.question_projection import load_progress_floors
            tags_by_question = self._display_page_tags(conn, page_ids)
            progress_by_question = load_progress_floors(conn, self.db_path, self.data_root, page_ids)
            revisions = question_revisions(conn, page_ids)
            review_ids = self._criteria_needs_review_ids(
                conn,
                [int(row["id"]) for row in rows],
            )
            scope = _ACTIVE_READ_SCOPE.get()
            groups = scope.duplicate_groups if scope and filters.collapse_duplicates else {}
            member_ids = list({qid for parent in page_ids for qid in groups.get(parent, [])})
            members = {int(row['id']): dict(row) for row in conn.execute(
                "SELECT q.id,q.paper_id,q.question_number,p.title AS paper_title FROM questions q "
                "LEFT JOIN papers p ON p.id=q.paper_id WHERE q.id IN (" + ','.join('?' for _ in member_ids) + ')', member_ids)} if member_ids else {}


        items = [
            self._public_question_with_rich_content(
                row,
                tags_by_question.get(int(row["id"]), []),
                revision=revisions[int(row["id"])],
            )
            for row in rows
        ]
        from question_bank.services.question_projection import exam_reference_assessments
        with _read_connection(self.db_path) as conn:
            assessments = exam_reference_assessments(
                conn, self.db_path, self.data_root, [int(item["id"]) for item in items])
        for item in items:
            item["criteria_needs_review"] = int(item["id"]) in review_ids
            item["teaching_progress"] = progress_by_question.get(item["id"])
            if item["id"] in essay_summaries:
                item["essay_summary"] = essay_summaries[item["id"]]
            item["exam_reference"] = assessments.get(int(item["id"]))
        if filters.include_skills:
            from question_bank.services.question_skill_index import short_node_name
            snapshot = self._skill_snapshot(question_ids=tuple(int(item["id"]) for item in items),
                                            card_labels=True)
            from question_bank.services.question_projection import prepare_exam_frequency
            with _read_connection(self.db_path) as conn:
                if filters.sort not in _FREQUENCY_SORTS:
                    frequency = prepare_exam_frequency(conn, self.db_path, self.data_root)
                if frequency is None:
                    frequency = {int(qid): (mid, final) for qid, mid, final in conn.execute(
                        "SELECT question_id, midterm, final FROM proj.question_exam_frequency "
                        "WHERE question_id IN (SELECT value FROM json_each(?)) "
                        "AND volume_id IN (SELECT value FROM json_each(?))",
                        (json.dumps(page_ids), json.dumps(frequency_volumes)))}
            for item in items:
                skills = snapshot["by_question"].get(int(item["id"]), {})
                item["labels"] = _question_labels(snapshot, int(item["id"]))
                item["evidence_point_count"] = snapshot["point_counts"].get(int(item["id"]), 0)
                freq = frequency.get(int(item["id"]))
                item["exam_frequency"] = (
                    {"midterm": freq[0], "final": freq[1]} if freq is not None else None
                )
                item["duplicate_members"] = [members[qid] for qid in groups.get(int(item["id"]), []) if qid in members]
                item["skills"] = [{"stable_key": key, "display_name": short_node_name(
                    snapshot["nodes"].get(key, {}).get("display_name", key))} for key in skills]
                item['diagnostic_skills'] = [{'stable_key': key, 'display_name': short_node_name(
                    snapshot['nodes'].get(key, {}).get('display_name', key))}
                    for key in snapshot['diagnostic_skills_by_question'].get(int(item['id']), {})]
                item["skill_hits"] = deepcopy(list({hit["point_id"]: hit for key in filters.skill_keys
                    for hit in skills.get(key, [])}.values()))
        return QuestionReadPage(
            items=items,
            total=total,
            page=filters.page,
            page_size=filters.page_size,
            total_pages=max(math.ceil(total / filters.page_size), 1),
        )

    def list_question_refs(self, filters: QuestionReadFilters) -> QuestionReadPage:
        """Slim question identity rows for UI refresh cascades.

        Returns only id/paper_id/question_number so poll-driven refreshes do
        not drag rich content, tags or asset files across the wire.
        """
        if filters.collapse_duplicates:
            with _read_connection(self.db_path):
                return self._list_question_refs(filters)
        return self._browse("question_refs", (filters,), lambda: self._list_question_refs(filters))

    def _list_question_refs(self, filters: QuestionReadFilters) -> QuestionReadPage:
        joins, where, params = self._read_filter_parts(filters)
        where_sql = "WHERE " + " AND ".join(where) if where else ""
        count_sql = " ".join(
            [
                "SELECT COUNT(DISTINCT q.id) FROM questions q",
                *joins,
                where_sql,
            ]
        )
        filtered_by_type = bool(filters.selected_exam_types)
        number_select = (
            "COALESCE(occ.question_number, q.question_number) AS question_number"
            if filters.paper_ids or filtered_by_type
            else "q.question_number"
        )
        paper_select = (
            "COALESCE(occ.paper_id, q.paper_id)" if filters.paper_ids and not filtered_by_type
            else "p.id" if filtered_by_type else "q.paper_id"
        )
        order_clause = _QUESTION_SORT_CLAUSES["paper_order"]
        if filters.paper_ids or filtered_by_type:
            order_clause = order_clause.replace(
                "q.question_number",
                "COALESCE(occ.question_number, q.question_number)",
            )
        list_sql = " ".join(
            [
                f"""
                SELECT DISTINCT
                    q.id,
                    {paper_select} AS paper_id,
                    {number_select}
                FROM questions q
                """,
                *joins,
                where_sql,
                f"ORDER BY {order_clause}",
                "LIMIT ? OFFSET ?",
            ]
        )
        offset = (filters.page - 1) * filters.page_size
        with _read_connection(self.db_path) as conn:
            total = int(conn.execute(count_sql, params).fetchone()[0] or 0)
            rows = conn.execute(
                list_sql,
                [*params, filters.page_size, offset],
            ).fetchall()
        items = [
            {
                "id": int(row["id"]),
                "paper_id": int(row["paper_id"]) if row["paper_id"] is not None else None,
                "question_number": str(row["question_number"] or ""),
            }
            for row in rows
        ]
        return QuestionReadPage(
            items=items,
            total=total,
            page=filters.page,
            page_size=filters.page_size,
            total_pages=max(math.ceil(total / filters.page_size), 1),
        )

    def list_facets(
        self,
        filters: QuestionReadFilters,
    ) -> dict[str, list[dict[str, Any]]]:
        return self._browse("facets", (filters,), lambda: self._list_facets(filters))

    def tag_value_counts(
        self,
        tag_type: str,
        tag_values: Iterable[str],
    ) -> dict[str, int]:
        normalized_type = str(tag_type or "").strip()
        normalized_values = list(
            dict.fromkeys(
                str(value or "").strip()
                for value in tag_values
                if str(value or "").strip()
            )
        )
        if not normalized_values:
            return {}
        placeholders = ", ".join("?" for _ in normalized_values)
        with _read_connection(self.db_path) as conn:
            rows = conn.execute(
                f"""
                SELECT t.tag_value, COUNT(DISTINCT t.question_id) AS question_count
                FROM question_tags t
                JOIN questions q ON q.id = t.question_id
                LEFT JOIN papers p ON p.id = q.paper_id
                WHERE t.tag_type = ?
                  AND t.tag_value IN ({placeholders})
                  AND COALESCE(q.is_deleted, 0) = 0
                  AND COALESCE(p.import_status, '') <> 'deleted'
                GROUP BY t.tag_value
                """,
                [normalized_type, *normalized_values],
            ).fetchall()
        counts = {
            str(row["tag_value"]): int(row["question_count"] or 0)
            for row in rows
        }
        return {value: counts.get(value, 0) for value in normalized_values}

    def _list_facets(
        self,
        filters: QuestionReadFilters,
    ) -> dict[str, list[dict[str, Any]]]:
        taxonomy_expansions = _taxonomy_filter_expansions(
            filters,
            current_knowledge=self.current_knowledge,
        )
        source_cache: dict[QuestionReadFilters, tuple[str, list[Any], dict[int, list[int]]]] = {}

        def facet_source(
            **excluded_dimension: object,
        ) -> tuple[str, list[Any], dict[int, list[int]]]:
            facet_filters = replace(filters, **excluded_dimension)
            if facet_filters in source_cache:
                return source_cache[facet_filters]
            joins, where, params = self._read_filter_parts(facet_filters, taxonomy_expansions=taxonomy_expansions)
            where_sql = "WHERE " + " AND ".join(where) if where else ""
            scope = _ACTIVE_READ_SCOPE.get()
            result = (
                " ".join(
                    [
                        """
                        SELECT DISTINCT
                            q.id,
                            q.question_type,
                            p.year,
                            p.exam_type,
                            p.grade
                        FROM questions q
                        """,
                        *joins,
                        where_sql,
                    ]
                ),
                params,
                scope.duplicate_groups if scope is not None and facet_filters.collapse_duplicates else {},
            )
            source_cache[facet_filters] = result
            return result

        sources = {
            "exam_scopes": facet_source(exam_scopes=()),
            "curriculum_sections": facet_source(
                curriculum_sections=(),
            ),
            "primary_sections": facet_source(curriculum_sections=(), exam_scopes=()),
            "task_types": facet_source(type_keys=()),
            "knowledge_points": facet_source(
                knowledge_point=None,
                knowledge_points=(),
            ),
            "curriculum_chapters": facet_source(exam_scopes=()),
            "abilities": facet_source(abilities=()),
            "methods": facet_source(methods=()),
            "thoughts": facet_source(thoughts=()),
            "models": facet_source(models=()),
            "special_types": facet_source(special_types=()),
            "error_types": facet_source(error_types=()),
            "error_pattern_categories": facet_source(error_pattern_categories=()),
            "student_levels": facet_source(student_levels=()),
            "teaching_stages": facet_source(teaching_stages=()),
            "sub_skills": facet_source(sub_skills=()),
            "question_types": facet_source(question_types=()),
            "years": facet_source(years=()),
            "exam_types": facet_source(exam_types=()),
            "grades": facet_source(grades=()),
        }

        if "解答题" in filters.question_types or filters.essay_terms:
            sources["essay_terms"] = facet_source(essay_terms=())
        tag_specs = {
            "exam_scopes": ("exam_scope", None),
            "curriculum_sections": ("curriculum_section", None),
            "task_types": ("knowledge_point", None),
            "knowledge_points": ("knowledge_point", "knowledge"),
            "abilities": ("ability", "ability"),
            "methods": ("method", "method"),
            "thoughts": ("thought", "thought"),
            "models": ("model", "model"),
            "special_types": ("special_type", "special_type"),
            "error_types": ("error_type", None),
            "student_levels": ("student_level", None),
            "teaching_stages": ("teaching_stage", None),
            "sub_skills": ("sub_skill", None),
        }
        column_specs = {
            "question_types": "question_type", "years": "year",
            "exam_types": "exam_type", "grades": "grade",
        }
        # Each facet excludes only its own selection. Most facets share the
        # same source, so read its tags/columns once within this snapshot.
        grouped: dict[tuple[str, tuple[Any, ...]], list[str]] = {}
        for name, (sql, params, _duplicates) in sources.items():
            grouped.setdefault((sql, tuple(params)), []).append(name)
        current_knowledge = self.current_knowledge
        from question_bank.services.question_projection import attach_projection
        with _read_connection(self.db_path) as conn:
            attach_projection(conn, self.db_path, self.data_root)
            catalog = conn.execute("SELECT json_extract(basis,'$.previews.facet_catalog') "
                                   'FROM proj.repair_row_basis WHERE id=1').fetchone()
        if catalog is None or catalog[0] is None:
            raise QuestionBankSnapshotUnavailable('筛选名称尚未整理，请先完成题库资料维护。')
        catalog = json.loads(catalog[0])
        taxonomy_snapshot = catalog['snapshot']
        taxonomy_identity_lookup = catalog['identity_lookup']
        result: dict[str, list[dict[str, Any]]] = {}
        with _read_connection(self.db_path) as conn:
            for (sql, parameters), names in grouped.items():
                params = list(parameters)
                tag_types = {
                    tag_specs[name][0] for name in names if name in tag_specs
                }
                if "task_types" in names:
                    tag_types.add("secondary_type")
                if "thoughts" in names:
                    tag_types.add("method")
                if "curriculum_chapters" in names:
                    tag_types.add("exam_scope")
                tags: dict[str, list[Any]] = {}
                if tag_types:
                    placeholders = ", ".join("?" for _ in tag_types)
                    rows = conn.execute(
                        f"""
                        WITH filtered_questions AS ({sql})
                        SELECT f.id AS question_id,
                               t.tag_type, t.tag_value AS value
                        FROM filtered_questions f
                        JOIN question_tags t ON t.question_id = f.id
                        WHERE t.tag_type IN ({placeholders})
                          AND COALESCE(t.tag_value, '') <> ''
                        """,
                        [*params, *sorted(tag_types)],
                    ).fetchall()
                    for row in rows:
                        tags.setdefault(str(row["tag_type"]), []).append(row)
                columns = (
                    conn.execute(sql, params).fetchall()
                    if any(name in column_specs for name in names) else []
                )
                for name in names:
                    if name in tag_specs:
                        tag_type, dimension = tag_specs[name]
                        tag_rows = tags.get(tag_type, [])
                        if name == 'task_types':
                            from question_bank.question_types import is_type_key
                            tag_rows = [{'question_id': row['question_id'], 'value': target.stable_key}
                                        for row in [*tag_rows, *tags.get('secondary_type', [])]
                                        for target in (current_knowledge.resolve(row['value']) if current_knowledge else ())
                                        if is_type_key(target.stable_key)]
                        if dimension == "thought":
                            tag_rows = [*tag_rows, *tags.get("method", [])]
                        if name == "special_types" and (duplicates := sources[name][2]):
                            # A tag on any eligible copy makes the folded question selectable.
                            members = {member: representative for representative, copies in duplicates.items()
                                       for member in copies}
                            tag_rows = [*tag_rows, *conn.execute(
                                "SELECT m.value AS question_id,t.tag_type,t.tag_value AS value "
                                "FROM json_each(?) m JOIN question_tags t ON t.question_id=CAST(m.key AS INTEGER) "
                                "WHERE t.tag_type='special_type' AND COALESCE(t.tag_value,'')<>''",
                                (json.dumps(members),),
                            )]
                        result[name] = _tag_facet(
                            tag_rows,
                            taxonomy_dimension=dimension,
                            taxonomy_snapshot=taxonomy_snapshot,
                            taxonomy_identity_lookup=taxonomy_identity_lookup,
                            current_knowledge=self.current_knowledge,
                            allowed_values=(
                                frozenset(ERROR_PRONE_CATEGORIES)
                                if name == "error_types" else None
                            ),
                        )
                        if name == "task_types" and current_knowledge is not None:
                            for item in result[name]:
                                node = current_knowledge.node(item["value"])
                                item["label"] = node.display_name if node else item["value"]
                    elif name == "essay_terms":
                        from question_bank.services.essay_tasks import add_filter

                        # Match tasks on each question before counting its duplicate group once.
                        _, _, duplicate_groups = sources[name]
                        duplicate_members = {member: representative for representative, members in duplicate_groups.items()
                                             for member in members}
                        selected_where: list[str] = []
                        selected_params: list[Any] = []
                        if filters.essay_mode == "any":
                            add_filter(selected_where, selected_params, filters.essay_terms, filters.essay_mode)
                        selected = f" FILTER (WHERE {' AND '.join(selected_where)})" if selected_where else ""
                        whole = "AND h.whole=1" if filters.essay_mode == "all" else ""
                        result[name] = [dict(row) for row in conn.execute(
                            f"WITH f AS ({sql}), members(id, group_id) AS ("
                            "SELECT id, id FROM f UNION ALL SELECT CAST(key AS INTEGER), value FROM json_each(?)) "
                            f"SELECT h.term AS value,COUNT(DISTINCT q.group_id){selected} AS count "
                            "FROM members q JOIN essay_task_records r ON r.question_id=q.id AND r.active=1 "
                            f"JOIN essay_task_hits h ON h.record_id=r.id {whole} GROUP BY h.term ORDER BY h.term",
                            [*params, json.dumps(duplicate_members), *selected_params])]
                    elif name == "primary_sections":
                        result[name] = [
                            {"value": str(row["value"]), "count": int(row["count"])}
                            for row in conn.execute(
                                f"""
                                WITH filtered_questions AS ({sql})
                                SELECT COALESCE(s.primary_section_id, '') AS value,
                                       COUNT(DISTINCT f.id) AS count
                                FROM filtered_questions f
                                LEFT JOIN question_scope_summary s ON s.question_id = f.id
                                GROUP BY COALESCE(s.primary_section_id, '')
                                ORDER BY count DESC, value
                                """,
                                params,
                            ).fetchall()
                        ]
                    elif name == "curriculum_chapters":
                        result[name] = _curriculum_chapter_facet(
                            tags.get("exam_scope", []),
                        )
                    elif name == "error_pattern_categories":
                        result[name] = [
                            {
                                "value": str(row["value"]),
                                "count": int(row["count"]),
                            }
                            for row in conn.execute(
                                f"""
                                WITH filtered_questions AS ({sql})
                                SELECT ep.category AS value,
                                       COUNT(DISTINCT f.id) AS count
                                FROM filtered_questions f
                                JOIN question_error_patterns ep
                                  ON ep.question_id = f.id
                                WHERE ep.status = 'confirmed'
                                  AND COALESCE(TRIM(ep.category), '') <> ''
                                GROUP BY ep.category
                                ORDER BY count DESC, value
                                """,
                                params,
                            ).fetchall()
                        ]
                    else:
                        result[name] = _column_facet(
                            columns, column=column_specs[name],
                        )
        return result

    def find_similar_questions(
        self,
        question_id: int,
        *,
        limit: int,
    ) -> list[dict[str, Any]] | None:
        # 题库文件未变时整份结果可直接复用；与 list_questions 同一代际令牌。
        generation: tuple[object, ...] | None = None
        taxonomy_token: tuple[object, ...] = ()
        if _ACTIVE_READ_SCOPE.get() is None:
            try:
                generation = _source_generation_token(self.db_path)
                taxonomy_token = _taxonomy_generation_token()
            except (AttributeError, OSError):
                # 治理替身在测试中没有状态文件；无法计算代际时不缓存。
                generation = None
        asset_generation, _manifest = self._asset_generation()
        key = (
            "similar_questions",
            generation,
            self._cache_data_root,
            asset_generation,
            taxonomy_token,
            int(question_id),
            int(limit),
        )
        if generation is not None and asset_generation is not None:
            cached = _read_result_cache_get(key)
            if cached is not _CACHE_MISS:
                return cached  # type: ignore[return-value]
        result = self._find_similar_questions(question_id, limit=limit)
        if (
            generation is not None
            and asset_generation is not None
            and generation == _source_generation_token(self.db_path)
            and asset_generation == self._asset_generation(refresh=True)[0]
            and taxonomy_token == _taxonomy_generation_token()
        ):
            _read_result_cache_put(key, result)
        return result

    def exam_references(self, *, reference_only: bool = False):
        """One saved-evidence rule set for the entrance-exam report paths.

        Per-question assessments live in the projection file and are read
        through ``exam_reference_assessments``; this keeps only the group,
        tier and label data the summary and report endpoints need.
        """
        from question_bank.services.exam_reference import (
            ExamReferences, RULE_VERSION, load_reference_state)
        if reference_only:
            with _read_connection(self.db_path) as conn:
                state = load_reference_state(conn, reference_only=True)
            return ExamReferences(state["papers"], state["members"], state["rows"], None,
                                  aliases=state["aliases"], numbers=state["numbers"])
        generation = _source_generation_token(self.db_path)
        assets = self._asset_generation()[0]
        key = ("exam_references", generation, self._cache_data_root, _taxonomy_generation_token(), assets, RULE_VERSION)
        cached = _read_result_cache_get(key, shared=True) if generation is not None and assets is not None else _CACHE_MISS
        if cached is not _CACHE_MISS:
            return cached
        with _read_connection(self.db_path) as conn:
            state = load_reference_state(conn)
            result = ExamReferences(state["papers"], state["members"], state["rows"], None,
                                    aliases=state["aliases"], numbers=state["numbers"])
            if state["starred"]:
                result.tier_data = self._exam_tier_data(
                    result, state["papers"], state["members"], state["rows"])
        if generation is not None and assets is not None and generation == _source_generation_token(self.db_path) and assets == self._asset_generation(refresh=True)[0]:
            _read_result_cache_put(key, result)
        return result

    def _exam_tier_data(self, refs, papers, members, rows) -> dict[int, dict]:
        """Knowledge/form/difficulty inputs for the 3-tier correspondence.

        K(q) = saved direct fine-knowledge keys (sk_ skills and type keys
        excluded); sections = level-2 curriculum nodes of K(q); form =
        normalized answer form; difficulty = saved question difficulty.
        """
        from question_bank.services.exam_reference import build_tier_data, tier_scope
        needed = tier_scope(papers, members, refs.groups)
        if not needed:
            return {}
        snapshot = self._skill_snapshot(question_ids=tuple(sorted(needed)))
        return build_tier_data(rows, needed, snapshot["knowledge_by_question"])

    def entrance_exam_profile(self, volume_id: str | None = None) -> dict:
        from question_bank.services.question_projection import attach_projection
        with _read_connection(self.db_path) as conn:
            attach_projection(conn, self.db_path, self.data_root)
            row = conn.execute("SELECT json_extract(basis,'$.summary') "
                               'FROM proj.exam_reference_state WHERE id=1').fetchone()
            if row is None or row[0] is None:
                raise QuestionBankSnapshotUnavailable('中考参照统计尚未整理，请先完成题库资料维护。')
            return json.loads(row[0])

    def entrance_correspondence(self, question_id: int, tier: str) -> dict:
        """Other-region questions matching one reference question at a tier."""
        from question_bank.services.exam_reference import (
            is_entrance_paper, is_shenzhen_paper)
        refs = self.exam_references()
        tier = str(tier or "").strip().upper()
        qid = refs.aliases.get(int(question_id), int(question_id))
        if tier not in {"A", "B", "C"}:
            raise ValueError("tier 参数需为 A、B 或 C")
        items = []
        for candidate_id, info in refs._tier_index().items():
            if info["tier"] != tier:
                continue
            for match in info["matches"]:
                if int(match["question_id"]) != qid:
                    continue
                paper = next((refs.papers[p] for p in refs.sources.get(candidate_id, ())
                              if is_entrance_paper(refs.papers[p])
                              and not is_shenzhen_paper(refs.papers[p])), {})
                items.append({"question_id": candidate_id, "tier": tier,
                              "reason": match["reason"],
                              "paper_title": str(paper.get("title") or ""),
                              "year": paper.get("year"),
                              "region": str(paper.get("city") or paper.get("province") or ""),
                              "question_number": refs.numbers.get(
                                  (int(paper.get("id") or 0), candidate_id),
                                  str((refs.rows.get(candidate_id) or {})
                                      .get("question_number") or ""))})
        items.sort(key=lambda item: (item["paper_title"], item["question_id"]))
        return {"items": items}

    def _entrance_same_type_rows(self, conn, refs, type_keys):
        """Read matching canonical questions through the stored type index."""
        from question_bank.services.exam_reference import is_entrance_paper
        excluded = {qid for group in refs.used_groups for qid in group["question_ids"]}
        for row in conn.execute(
                "SELECT t.type_key,q.id,q.paper_id,q.question_number,q.difficulty,p.title,p.year "
                "FROM proj.question_projection_type t JOIN questions q ON q.id=t.question_id "
                "JOIN papers p ON p.id=q.paper_id "
                "WHERE t.type_key IN (SELECT value FROM json_each(?)) "
                "AND q.is_deleted=0 AND COALESCE(p.import_status,'')<>'deleted' "
                "AND NOT EXISTS (SELECT 1 FROM proj.question_projection_type other "
                "WHERE other.question_id=t.question_id AND other.type_key<t.type_key)",
                (json.dumps(sorted(set(type_keys))),)):
            qid = int(row["id"])
            if qid in excluded or refs.aliases.get(qid) != qid:
                continue
            yield {**dict(row), "kind": ("entrance" if any(
                is_entrance_paper(refs.papers[pid]) for pid in refs.sources.get(qid, ()))
                else "ordinary")}

    def entrance_same_type(self, question_id: int) -> dict:
        """题库中与一道参考题主题型相同的题，按已保存主题型索引读取。"""
        from question_bank.services.question_projection import attach_projection
        refs = self.exam_references(reference_only=True)
        qid = refs.aliases.get(int(question_id), int(question_id))
        used_ids = {rid for group in refs.used_groups for rid in group["question_ids"]}
        if qid not in used_ids:
            return {"items": []}
        items = []
        with _read_connection(self.db_path) as conn:
            attach_projection(conn, self.db_path, self.data_root)
            refs.primary_types = {int(r[0]): str(r[1]) for r in conn.execute(
                "SELECT question_id,MIN(type_key) FROM proj.question_projection_type "
                "WHERE question_id IN (SELECT value FROM json_each(?)) GROUP BY question_id",
                (json.dumps(sorted(used_ids)),))}
            type_key = refs.primary_types.get(qid)
            for row in self._entrance_same_type_rows(conn, refs, [type_key] if type_key else []):
                root = int(row["id"])
                refs.rows[root] = row
                refs.primary_types[root] = row["type_key"]
                match = next(m for m in refs._same_type(root)["matches"] if m["question_id"] == qid)
                items.append({
                    "question_id": root, "kind": row["kind"],
                    "paper_title": str(row["title"] or ""),
                    "question_number": str(row["question_number"] or ""),
                    "year": row["year"], "difficulty": row["difficulty"],
                    "difficulty_gap": match["difficulty_gap"], "relation": match["relation"]})
        items.sort(key=lambda item: (
            item["kind"] != "ordinary",
            abs(item["difficulty_gap"]) if item["difficulty_gap"] is not None else float("inf"),
            item["question_id"]))
        return {"items": items}

    def entrance_profile(self, curriculum_volume_id: str) -> dict:
        """中考考情 report: used reference set, structure, positions, types."""
        from collections import defaultdict
        from question_bank.services.exam_reference import YEAR_DECAY, build_tier_data
        from question_bank.services.question_projection import attach_projection
        from question_bank.services.question_skill_index import _skill_nodes, short_node_name
        volume = curriculum_volume(volume_id=curriculum_volume_id)
        if volume is None:
            raise ValueError("学期知识目录尚未就绪")
        refs = self.exam_references(reference_only=True)
        catalog = load_curriculum_catalog()
        selected_order = int(volume["order"])
        scope = sorted(
            ({"id": str(v["id"]), "label": str(v.get("label") or v["id"]),
              "order": int(v["order"]), "learned": True}
             for v in catalog["volumes"] if int(v["order"]) <= selected_order),
            key=lambda v: -v["order"])
        used = refs.used_groups
        labels = refs._position_labels()
        qids = sorted({q for g in used for q in g["question_ids"]})
        snapshot = {"knowledge_by_question": defaultdict(set), "primary_types": {}, "nodes": {}}
        same_type_by_key: dict[str, dict[str, int]] = {}
        with _read_connection(self.db_path) as conn:
            if qids:
                attach_projection(conn, self.db_path, self.data_root)
                selected = (json.dumps(qids),)
                snapshot["primary_types"] = {int(r[0]): str(r[1]) for r in conn.execute(
                    "SELECT question_id,MIN(type_key) FROM proj.question_projection_type "
                    "WHERE question_id IN (SELECT value FROM json_each(?)) GROUP BY question_id", selected)}
                for qid, key in conn.execute(
                        "SELECT question_id,knowledge_key FROM proj.question_projection_knowledge "
                        "WHERE question_id IN (SELECT value FROM json_each(?))", selected):
                    snapshot["knowledge_by_question"][int(qid)].add(str(key))
                release = conn.execute(
                    "SELECT release_id FROM knowledge_graph_releases WHERE status='active'").fetchone()
                snapshot["nodes"] = _skill_nodes(
                    conn, str(release[0]) if release else None,
                    set(snapshot["primary_types"].values()))
                for row in self._entrance_same_type_rows(conn, refs, snapshot["primary_types"].values()):
                    same_type_by_key.setdefault(row["type_key"], {"ordinary": 0, "entrance": 0})[row["kind"]] += 1
            primary_sections = {int(r[0]): str(r[1] or "") for r in conn.execute(
                "SELECT question_id,primary_section_id FROM question_scope_summary "
                f"WHERE question_id IN ({','.join('?' for _ in qids) or "''"})", qids)}
        nodes = snapshot["nodes"]
        tier_data = build_tier_data(refs.rows, qids, snapshot["knowledge_by_question"])

        def points_of(qid) -> float | None:
            text = str((refs.rows.get(qid) or {}).get("question_text") or "")
            legacy_points = printed_stem_points(text)
            if legacy_points is not None:
                return legacy_points
            saved = (self._load_rich_content(qid) or {}).get("source_points")
            return float(saved) if isinstance(saved, (int, float)) else None

        def type_of(qid):
            key = str(snapshot["primary_types"].get(qid) or "")
            if not key:
                return None
            return {"key": key, "name": short_node_name(
                str((nodes.get(key) or {}).get("display_name") or key))}

        def section_items(qid):
            out = []
            for key in sorted(tier_data.get(qid, {}).get("sections") or ()):
                node = curriculum_knowledge_node(key) or {}
                out.append({"key": key,
                            "name": short_node_name(str(node.get("name") or key)),
                            "volume_id": str(node.get("volume_id") or "")})
            return out

        def learned_state(qid) -> str:
            vols = {int((curriculum_knowledge_node(s["key"]) or {}).get("volume_order") or 0)
                    for s in section_items(qid)} - {0}
            if not vols:
                return "unknown"
            if max(vols) <= selected_order:
                return "learned"
            return "partial" if min(vols) <= selected_order else "unlearned"

        papers_out, structures, cells = [], {}, defaultdict(dict)
        volume_years: dict[str, dict[int, float]] = defaultdict(lambda: defaultdict(float))
        type_acc: dict[str, dict] = {}
        form_order = {"选择": 0, "填空": 1, "解答": 2}

        def pos_order(position_key: str) -> tuple[int, int]:
            form, _, ordinal = position_key.partition("|")
            try:
                return (form_order.get(form, 9), int(ordinal))
            except ValueError:
                return (9, 0)
        gaps = {"missing_type": 0, "missing_knowledge": 0,
                "missing_difficulty": 0, "missing_points": 0,
                "pending_years": sum(g["year"] is None for g in refs.groups)}
        used_years = sorted({g["year"] for g in used})
        for group in used:
            pid = group["id"]
            ordered = sorted(group["question_ids"],
                             key=lambda q: (float((refs.numbers.get((pid, q)) or "0").replace(" ", "") or 0)
                                            if str(refs.numbers.get((pid, q)) or "").replace(" ", "").replace(".", "", 1).isdigit() else 0, q))
            papers_out.append({"id": pid, "title": group["title"], "year": group["year"],
                               "year_status": group["year_status"], "is_recall": group["is_recall"],
                               "question_count": len(ordered), "total_points": 0.0})
            struct = defaultdict(lambda: {"count": 0, "points": 0.0})
            for qid in ordered:
                key, label = labels.get((pid, qid), ("|", ""))
                form = key.split("|", 1)[0]
                points = points_of(qid)
                if points is not None:
                    struct[form]["points"] += points
                    papers_out[-1]["total_points"] += points
                else:
                    gaps["missing_points"] += 1
                struct[form]["count"] += 1
                row = refs.rows.get(qid) or {}
                if row.get("difficulty") is None:
                    gaps["missing_difficulty"] += 1
                ptype = type_of(qid)
                if ptype is None:
                    gaps["missing_type"] += 1
                sections = section_items(qid)
                if not tier_data.get(qid, {}).get("knowledge"):
                    gaps["missing_knowledge"] += 1
                cells[key][pid] = {
                    "question_id": qid,
                    "number": str(refs.numbers.get((pid, qid)) or ""),
                    "position": label, "points": points,
                    "difficulty": row.get("difficulty"),
                    "primary_type": ptype, "sections": sections,
                    "learned": learned_state(qid),
                    "type_key": ptype["key"] if ptype else None}
                primary_sec = primary_sections.get(qid, "")
                pvol = str((curriculum_knowledge_node(primary_sec) or {}).get("volume_id") or "")
                if not pvol:
                    psec = (ptype or {}).get("key", "").rsplit("_t", 1)[0] if ptype else ""
                    pvol = str((curriculum_knowledge_node(psec) or {}).get("volume_id") or "")
                if not pvol and sections:
                    pvol = str(sections[0]["volume_id"])
                if pvol and points is not None:
                    volume_years[pvol][group["year"]] += points
                # 重点题型行：有主题型按主题型聚合，没有时按主小节归入
                # “题型待归类”行（key 为 section:<小节 key>）。
                if ptype:
                    row_key, row_kind = ptype["key"], "type"
                    row_name = ptype["name"]
                    home_node = curriculum_knowledge_node(ptype["key"].rsplit("_t", 1)[0]) or {}
                else:
                    fallback_sec = primary_sec or (sections[0]["key"] if sections else "")
                    if not fallback_sec:
                        continue
                    row_key, row_kind = f"section:{fallback_sec}", "knowledge"
                    sec_node = curriculum_knowledge_node(fallback_sec) or {}
                    row_name = short_node_name(str(sec_node.get("name") or fallback_sec))
                    home_node = sec_node
                cells[key][pid]["type_row_key"] = row_key
                entry = type_acc.setdefault(row_key, {
                    "key": row_key, "name": row_name, "kind": row_kind,
                    "type_pending": ptype is None,
                    "home_volume_id": str(home_node.get("volume_id") or ""),
                    "papers": set(), "points_by_year": defaultdict(float),
                    "total_points": 0.0, "occurrences": []})
                entry["papers"].add(pid)
                if points is not None:
                    entry["points_by_year"][group["year"]] += points
                    entry["total_points"] += points
                entry["occurrences"].append({
                    "paper_id": pid, "year": group["year"], "question_id": qid,
                    "position": label, "position_key": key, "points": points,
                    "difficulty": row.get("difficulty"),
                    "learned": learned_state(qid)})
            structures[pid] = dict(struct)
        positions_out = []
        for key, per_paper in cells.items():
            form, ordinal = key.split("|", 1)
            positions_out.append({"key": key, "form": form,
                                  "ordinal": int(ordinal),
                                  "label": next(iter(per_paper.values()))["position"],
                                  "cells": {str(pid): cell for pid, cell in per_paper.items()}})
        positions_out.sort(key=lambda p: pos_order(p["key"]))

        year_count = len(used_years)
        newest_year = used_years[-1] if used_years else None
        types_out = []
        for entry in type_acc.values():
            occ = sorted(entry["occurrences"],
                         key=lambda o: (-(o["year"] or 0), pos_order(o["position_key"])))
            years = sorted({o["year"] for o in occ})
            paper_count = len(entry["papers"])
            positions = list(dict.fromkeys(
                o["position"] for o in
                sorted(occ, key=lambda o: pos_order(o["position_key"]))))
            diffs = [float(o["difficulty"]) for o in occ if o["difficulty"] is not None]
            states = {o["learned"] for o in occ}
            learned = ("learned" if states == {"learned"}
                       else "unlearned" if states == {"unlearned"}
                       else "unknown" if states == {"unknown"}
                       else "partial")
            tags = []
            avg = entry["total_points"] / paper_count if paper_count else 0.0
            if year_count >= 2 and paper_count == year_count:
                tags.append("all_years")
            if year_count >= 2 and paper_count >= 2 and len({o["position_key"] for o in occ}) == 1:
                tags.append("fixed_position")
            if avg >= 10:
                tags.append("high_points")
            if year_count >= 2 and years == [newest_year]:
                tags.append("new_in_newest")
            if year_count >= 2 and newest_year not in years:
                tags.append("absent_in_newest")
            if year_count >= 2 and len(occ) >= 2:
                by_year = sorted((o for o in occ if o["difficulty"] is not None),
                                 key=lambda o: o["year"])
                if (by_year and by_year[0]["year"] != by_year[-1]["year"]
                        and float(by_year[-1]["difficulty"]) - float(by_year[0]["difficulty"]) >= 0.8):
                    tags.append("difficulty_up")
            weight = (sum(YEAR_DECAY ** (int(newest_year) - int(y)) for y in years)
                      if newest_year else 0.0)
            types_out.append({
                "key": entry["key"], "name": entry["name"], "kind": entry["kind"],
                "type_pending": entry["type_pending"],
                "home_volume_id": entry["home_volume_id"],
                "years": years, "paper_count": paper_count,
                "positions": positions,
                "points_by_year": {str(y): round(p, 1) for y, p in entry["points_by_year"].items()},
                "total_points": round(entry["total_points"], 1),
                "difficulty_min": min(diffs) if diffs else None,
                "difficulty_max": max(diffs) if diffs else None,
                "learned": learned, "occurrences": occ, "tags": tags,
                "same_type_counts": (same_type_by_key.get(entry["key"])
                                     if entry["kind"] == "type" else None),
                "_weight": weight, "_first_pos": pos_order(occ[0]["position_key"])})
        if year_count >= 2:
            types_out.sort(key=lambda t: (-t["paper_count"], -t["_weight"],
                                          -t["total_points"] / max(t["paper_count"], 1),
                                          t["_first_pos"]))
        else:
            types_out.sort(key=lambda t: (-t["total_points"], t["_first_pos"]))
        for row in types_out:
            del row["_weight"], row["_first_pos"]

        unused = [{"id": g["id"], "title": g["title"], "year": g["year"],
                   "year_status": g["year_status"], "reason": g["unused_reason"]}
                  for g in refs.groups if not g.get("used")]
        return {
            "curriculum_volume_id": curriculum_volume_id,
            "rule_version": refs.summary()["rule_version"],
            "reference": {"used": papers_out, "unused": unused,
                          "pending_year_count": gaps["pending_years"]},
            "scope": scope,
            "structure": {str(pid): dict(struct) for pid, struct in structures.items()},
            "positions": positions_out,
            "types": types_out,
            "volume_points_by_year": {v: {str(y): round(p, 1) for y, p in ys.items()}
                                      for v, ys in volume_years.items()},
            "gaps": gaps,
            "used_years": used_years,
        }

    def _find_similar_questions(
        self,
        question_id: int,
        *,
        limit: int,
    ) -> list[dict[str, Any]] | None:
        from question_bank.services.question_projection import attach_projection

        limit = max(1, min(int(limit), 20))
        with _read_connection(self.db_path) as conn:
            row = conn.execute("SELECT q.question_text FROM questions q LEFT JOIN papers p ON p.id=q.paper_id "
                               "WHERE q.id=? AND COALESCE(q.is_deleted,0)=0 AND COALESCE(p.import_status,'')<>'deleted'",
                               (question_id,)).fetchone()
            if row is None:
                return None
            attach_projection(conn, self.db_path, self.data_root)
            selected = rank_stored(conn, question_id, row[0], limit)
            selected_ids = [entry[0] for entry in selected]
            rows = conn.execute(
                """
                SELECT
                    q.id,
                    q.paper_id,
                    q.question_number,
                    q.question_type,
                    q.question_text,
                    q.answer_text,
                    q.image_paths AS _image_paths,
                    q.difficulty,
                    q.typicality,
                    q.reason,
                    q.needs_review,
                    q.has_images,
                    q.needs_image_review,
                    q.created_at,
                    q.updated_at,
                    q.origin_type,
                    p.title AS paper_title,
                    p.year,
                    p.province,
                    p.city,
                    p.district,
                    p.exam_type,
                    p.grade,
                    p.semester,
                    p.textbook_version
                FROM questions q
                LEFT JOIN papers p ON p.id = q.paper_id
                WHERE q.id IN (SELECT value FROM json_each(?))
                """, (json.dumps([question_id, *selected_ids]),)
            ).fetchall()
            rows_by_id = {int(row["id"]): row for row in rows}
            target = rows_by_id.get(int(question_id))
            if target is None:
                return None
            display_tags = _load_page_tags(
                conn,
                [int(question_id), *selected_ids],
                current_knowledge=self.current_knowledge,
            )
            target_tags = display_tags.get(int(question_id), [])
            revisions = question_revisions(conn, selected_ids)
            review_ids = self._criteria_needs_review_ids(conn, selected_ids)

        items: list[dict[str, Any]] = []
        for candidate_id, score, wording_score, candidate_types, target_types in selected:
            candidate = rows_by_id[candidate_id]
            candidate_tags = display_tags.get(candidate_id, [])
            reasons = _similarity_reasons(
                target,
                target_tags,
                candidate,
                candidate_tags,
                wording_score=wording_score,
                shared_type_values=tuple(self.current_knowledge.node(key).display_name for key in sorted(target_types & candidate_types) if self.current_knowledge and self.current_knowledge.node(key)),
                type_values=frozenset(value for key in target_types | candidate_types
                    for value in (key, self.current_knowledge.node(key).display_name if self.current_knowledge and self.current_knowledge.node(key) else key)),
            )
            item = self._public_question_with_rich_content(
                candidate,
                candidate_tags,
                revision=revisions[candidate_id],
            )
            item["criteria_needs_review"] = candidate_id in review_ids
            item["similarity_score"] = score
            item["similarity_reasons"] = reasons
            items.append(item)
        return items

    def has_active_question(self, question_id: int) -> bool:
        """Check visibility without building the card a second time for its evidence."""
        with _read_connection(self.db_path) as conn:
            return conn.execute(
                f"SELECT 1 FROM questions q LEFT JOIN papers p ON p.id=q.paper_id "
                f"WHERE {_ACTIVE_QUESTION_PREDICATE_SQL}", (int(question_id),)
            ).fetchone() is not None

    def get_question(self, question_id: int) -> dict[str, Any] | None:
        qid = int(question_id)
        fields = self._browse("detail", (qid,), lambda: self._question_fields(qid))
        if fields is None:
            return None
        row, tags, revision, extra = fields
        # The optional rich-content file has its own lifetime. Re-read it via
        # the controlled loader even on a database cache hit.
        item = self._public_question_with_rich_content(row, tags, revision=revision)
        item.update(extra)
        item["assets"] = [
            {"index": index, "url": f"/api/question-bank/questions/{question_id}/assets/{index}"}
            for index in range(len(item["asset_urls"]))
        ]
        return item

    def _question_fields(self, question_id: int) -> tuple | None:
        from question_bank.services.question_projection import load_progress_floors

        with _read_connection(self.db_path) as conn:
            row = conn.execute(
                f"""
                SELECT
                    q.id,
                    q.paper_id,
                    q.question_number,
                    q.question_type,
                    q.question_text,
                    q.answer_text,
                    q.page_range,
                    q.image_paths AS _image_paths,
                    q.difficulty,
                    q.typicality,
                    q.reason,
                    q.needs_review,
                    q.has_images,
                    q.needs_image_review,
                    q.created_at,
                    q.updated_at,
                    q.origin_type,
                    p.title AS paper_title,
                    p.year,
                    p.province,
                    p.city,
                    p.district,
                    p.exam_type,
                    p.grade,
                    p.semester,
                    p.textbook_version
                FROM questions q
                LEFT JOIN papers p ON p.id = q.paper_id
                WHERE {_ACTIVE_QUESTION_PREDICATE_SQL}
                """,
                (int(question_id),),
            ).fetchone()
            if row is None:
                return None
            tags = _load_page_tags(
                conn,
                [int(question_id)],
                current_knowledge=self.current_knowledge,
            ).get(
                int(question_id),
                [],
            )
            previews = _load_question_previews(conn, int(question_id))
            from question_bank.services.essay_tasks import task_details
            essay_parts = task_details(conn, self.db_path, question_id, self.data_root) if row["question_type"] == "解答题" else None
            revision = question_revision(conn, int(question_id))
            review_ids = self._criteria_needs_review_ids(conn, [int(question_id)])
            progress = load_progress_floors(conn, self.db_path, self.data_root, [int(question_id)])
            from question_bank.services.error_pattern_service import (
                list_patterns,
                pattern_skill_index,
                preferred_active_patterns,
            )

            pattern_rows = preferred_active_patterns(list_patterns(
                conn, [int(question_id)], statuses=("confirmed", "candidate")
            )[int(question_id)])
            pattern_skills = pattern_skill_index(
                conn, self.db_path, int(question_id), pattern_rows,
                knowledge=self.current_knowledge,
            )
            selectable_skills = _question_skill_options(
                tags, self.current_knowledge,
            )
            training = None
            if row["origin_type"] == "ai_variant":
                from question_bank.generation.training import published_training
                training = published_training(conn, row)
            snapshot = self._skill_snapshot(question_ids=(int(question_id),))

        item: dict[str, Any] = {}
        if training is not None:
            item["generation_training"] = training
        item["criteria_needs_review"] = int(question_id) in review_ids
        item["teaching_progress"] = progress.get(int(question_id))
        item["labels"] = _question_labels(snapshot, int(question_id))
        item["essay_parts"] = essay_parts
        item["selectable_skills"] = selectable_skills
        item["error_patterns"] = [
            {
                "id": int(pattern["id"]),
                "category": pattern["category"],
                "pattern": pattern["pattern"],
                "explanation": pattern["explanation"],
                "trigger_kind": pattern["trigger_kind"],
                "trigger_value": pattern["trigger_value"],
                "status": pattern["status"],
                "source": pattern["source"],
                "has_evidence": bool(pattern["occurrences"]),
                "skill_key": pattern_skills.get(int(pattern["id"]), {}).get("skill_key"),
                "skill_label": pattern_skills.get(int(pattern["id"]), {}).get("skill_label"),
                "skill_keys": pattern_skills.get(int(pattern["id"]), {}).get("skill_keys") or [],
                "skill_labels": pattern_skills.get(int(pattern["id"]), {}).get("skill_labels") or [],
                "skill_source": pattern_skills.get(int(pattern["id"]), {}).get("skill_source"),
            }
            for pattern in pattern_rows if pattern.get("id") is not None
        ]
        from backend.error_patterns import (
            extract_canonical_option,
            normalize_option_answer,
            parse_option_letters,
        )

        correct = normalize_option_answer(row["answer_text"]) or extract_canonical_option(
            row["answer_text"]
        )
        item["wrong_option_letters"] = (
            [letter for letter in parse_option_letters(row["question_text"]) if letter != correct]
            if str(row["question_type"] or "").strip() in {
                "choice", "single_choice", "选择题", "单选题",
            } else []
        )
        item["page_range"] = row["page_range"]
        item["previews"] = previews
        return dict(row), tags, revision, item

    def question_skill_options(self, question_id: int) -> list[dict[str, str]]:
        """本题可关联的技能 [{key, label}]；与题目详情 ``selectable_skills`` 同源。"""
        with _read_connection(self.db_path) as conn:
            knowledge = self.current_knowledge
            if knowledge is None:
                return []
            tags = _load_page_tags(
                conn, [int(question_id)], current_knowledge=knowledge,
            ).get(int(question_id), [])
            return _question_skill_options(tags, knowledge)

    def find_exact_duplicate_tag_analysis(
        self,
        question_id: int,
    ) -> tuple[TagAnalysis, str | None] | None:
        with _read_connection(self.db_path) as conn:
            target = conn.execute(
                """
                SELECT id, question_number, question_text, answer_text, difficulty, reason, image_paths, has_images
                FROM questions
                WHERE id = ? AND COALESCE(is_deleted, 0) = 0
                """,
                (int(question_id),),
            ).fetchone()
            if target is None:
                return None
            from question_bank.services.duplicate_analysis_copy_service import (
                exact_question_key,
            )
            target_key = exact_question_key(dict(target), data_root=self.data_root or self.db_path.parent.parent)
            if not target_key:
                return None
            rows = conn.execute(
                """
                SELECT q.id, q.question_number, q.question_text, q.answer_text, q.difficulty, q.reason, q.image_paths, q.has_images
                FROM questions q
                LEFT JOIN papers p ON p.id = q.paper_id
                WHERE q.id <> ? AND q.is_deleted = 0
                  AND COALESCE(p.import_status, '') <> 'deleted'
                ORDER BY q.updated_at DESC, q.id DESC
                """,
                (int(question_id),),
            ).fetchall()
            for row in rows:
                if exact_question_key(dict(row), data_root=self.data_root or self.db_path.parent.parent) != target_key:
                    continue
                tags = [
                    dict(tag)
                    for tag in conn.execute(
                        """
                        SELECT tag_type, tag_value, confidence, source, model_name
                        FROM question_tags
                        WHERE question_id = ?
                        ORDER BY id
                        """,
                        (int(row["id"]),),
                    ).fetchall()
                ]
                candidate = {**dict(row), "tags": tags}
                if has_complete_analysis_tags(candidate):
                    return _analysis_from_question(candidate)
        return None

    def get_questions(self, question_ids: Iterable[int], *, include_analysis: bool = True,
                      for_assembly: bool = False) -> list[dict[str, Any]]:
        return self._get_questions_by_id(question_ids, include_storage_fields=False,
                                         include_analysis=include_analysis, for_assembly=for_assembly)

    def task_papers(
        self, *, question_ids: Iterable[int] = (), paper_ids: Iterable[int] = (),
    ) -> list[dict[str, Any]]:
        """Read only identities and titles, without loading question content."""
        questions = sorted(set(question_ids))
        papers = sorted(set(paper_ids))
        if not questions and not papers:
            return []
        found: dict[int, dict[str, Any]] = {}
        with _read_connection(self.db_path) as conn:
            for ids, by_question in ((papers, False), (questions, True)):
                for offset in range(0, len(ids), 400):
                    batch = ids[offset:offset + 400]
                    placeholders = ','.join('?' for _ in batch)
                    condition = f"p.id IN ({placeholders})"
                    if by_question:
                        condition = (
                            f"p.id IN (SELECT paper_id FROM questions WHERE id IN ({placeholders}) AND COALESCE(is_deleted, 0) = 0 "
                            "UNION SELECT occ.paper_id FROM paper_question_occurrences occ "
                            "JOIN questions q ON q.id = occ.question_id "
                            f"WHERE occ.question_id IN ({placeholders}) AND COALESCE(q.is_deleted, 0) = 0)"
                        )
                    rows = conn.execute(
                        f"SELECT p.id, p.title FROM papers p WHERE {condition} "
                        "AND COALESCE(p.import_status, '') <> 'deleted' ORDER BY p.id",
                        [*batch, *batch] if by_question else batch,
                    ).fetchall()
                    for row in rows:
                        found[int(row['id'])] = {'id': int(row['id']), 'title': row['title']}
        return [found[key] for key in sorted(found)]

    def import_task_filename(self, request_id: str) -> str | None:
        """Read import display metadata without creating directories or hashing input."""
        if self.data_root is None or re.fullmatch(r'[0-9a-f]{32}', request_id) is None:
            return None
        try:
            data_root = self.data_root.resolve()
            requests_root = (data_root / 'question_bank' / 'import_staging' / 'requests').resolve()
            requests_root.relative_to(data_root)
            request_path = (requests_root / f'{request_id}.json').resolve()
            request_path.relative_to(requests_root)
            payload = json.loads(request_path.read_text(encoding='utf-8'))
            if payload.get('request_id') != request_id:
                return None
            filename = payload.get('filename')
            if not isinstance(filename, str) or not filename.strip():
                return None
            return PureWindowsPath(PurePosixPath(filename).name).name
        except (OSError, ValueError, AttributeError):
            return None

    def get_questions_for_export(
        self,
        question_ids: Iterable[int],
    ) -> list[dict[str, Any]]:
        """Return the private storage fields needed by local document exporters."""

        ids = list(dict.fromkeys(int(value) for value in question_ids if int(value) > 0))
        if not ids:
            return []
        if len(ids) > 500:
            raise ValueError("At most 500 question IDs are supported")
        with _read_connection(self.db_path) as connection:
            rows = connection.execute("""
                SELECT q.id, q.question_number, q.question_type, q.question_text,
                       q.answer_text, q.source_file, q.page_range, q.image_paths
                FROM questions q LEFT JOIN papers p ON p.id = q.paper_id
                WHERE q.id IN (SELECT value FROM json_each(?))
                  AND COALESCE(q.is_deleted, 0) = 0 AND COALESCE(p.import_status, '') <> 'deleted'
            """, (json.dumps(ids),)).fetchall()
        by_id = {row["id"]: dict(row) for row in rows}
        for item in by_id.values():
            item["question_text"] = str(item["question_text"] or "")
            item["image_paths"] = _question_asset_paths(
                item["image_paths"], item["question_text"], item["answer_text"] or "",
            )
        return [by_id[qid] for qid in ids if qid in by_id]

    def get_question_for_preview(self, question_id: int) -> dict[str, Any] | None:
        """Return one question with its private source reference for preview rendering."""

        questions = self._get_questions_by_id(
            [int(question_id)],
            include_storage_fields=True,
        )
        return questions[0] if questions else None

    def _get_questions_by_id(
        self,
        question_ids: Iterable[int],
        *,
        include_storage_fields: bool,
        include_analysis: bool = True,
        for_assembly: bool = False,
    ) -> list[dict[str, Any]]:
        # An empty/invalid id list must not require a database connection;
        # the dedupe keeps parity with _load_questions_by_id's own guard.
        ordered_ids: list[int] = []
        for value in question_ids:
            question_id = int(value)
            if question_id > 0 and question_id not in ordered_ids:
                ordered_ids.append(question_id)
        if not ordered_ids:
            return []
        with _read_connection(self.db_path):
            return self._load_questions_by_id(ordered_ids, include_storage_fields=include_storage_fields,
                                              include_analysis=include_analysis, for_assembly=for_assembly)

    def _load_questions_by_id(
        self, question_ids: Iterable[int], *, include_storage_fields: bool,
        include_analysis: bool = True, for_assembly: bool = False,
    ) -> list[dict[str, Any]]:
        ordered_ids: list[int] = []
        for value in question_ids:
            question_id = int(value)
            if question_id > 0 and question_id not in ordered_ids:
                ordered_ids.append(question_id)
        if not ordered_ids:
            return []
        if len(ordered_ids) > 500:
            raise ValueError("At most 500 question IDs are supported")

        placeholders = ", ".join("?" for _ in ordered_ids)
        with _read_connection(self.db_path) as conn:
            rows = conn.execute(
                f"""
                SELECT
                    q.id,
                    q.paper_id,
                    q.question_number,
                    q.question_type,
                    q.question_text,
                    q.answer_text,
                    q.source_file AS _source_file,
                    q.page_range,
                    q.image_paths AS _image_paths,
                    q.difficulty,
                    q.typicality,
                    q.reason,
                    q.needs_review,
                    q.has_images,
                    q.needs_image_review,
                    q.created_at,
                    q.updated_at,
                    q.origin_type,
                    p.title AS paper_title,
                    p.year,
                    p.province,
                    p.city,
                    p.district,
                    p.exam_type,
                    p.grade,
                    p.semester,
                    p.textbook_version
                FROM questions q
                LEFT JOIN papers p ON p.id = q.paper_id
                WHERE q.id IN ({placeholders})
                  AND COALESCE(q.is_deleted, 0) = 0
                  AND COALESCE(p.import_status, '') <> 'deleted'
                """,
                ordered_ids,
            ).fetchall()
            rows_by_id = {int(row["id"]): row for row in rows}
            found_ids = list(rows_by_id)
            if for_assembly and found_ids:
                tags_by_question = self._display_page_tags(conn, found_ids, allow_legacy=True)
            else:
                tags_by_question = _load_page_tags(conn, found_ids, current_knowledge=self.current_knowledge)
            revisions = question_revisions(conn, found_ids)
            review_ids = self._criteria_needs_review_ids(conn, found_ids) if include_analysis else set()

        items: list[dict[str, Any]] = []
        for question_id in ordered_ids:
            row = rows_by_id.get(question_id)
            if row is None:
                continue
            item = self._public_question_with_rich_content(
                rows_by_id[question_id],
                tags_by_question.get(question_id, []),
                revision=revisions[question_id],
                include_duplicate_info=include_analysis,
            )
            if include_analysis:
                item["criteria_needs_review"] = question_id in review_ids
            if for_assembly:
                # The public stem has already had its printed score removed.
                item["score_value"] = assembly_score(row["question_text"])
            if include_storage_fields:
                raw_question_text = str(row["question_text"] or "")
                raw_answer_text = (
                    str(row["answer_text"] or "")
                    if row["answer_text"] is not None
                    else None
                )
                item.update(
                    {
                        "question_text": clean_stem_text(raw_question_text),
                        "answer_text": raw_answer_text,
                        "source_file": row["_source_file"],
                        "page_range": row["page_range"],
                        "image_paths": _question_asset_paths(
                            row["_image_paths"],
                            raw_question_text,
                            raw_answer_text or "",
                        ),
                    }
                )
            items.append(item)
        return items

    def _public_question_with_rich_content(
        self,
        row: sqlite3.Row | dict[str, Any],
        tags: list[dict[str, Any]],
        *,
        revision: str,
        include_duplicate_info: bool = True,
    ) -> dict[str, Any]:
        question_id = int(row["id"])
        rich_payload = self._load_rich_content(question_id)
        # Generated math has no imported Word XML. Preserve each image's owner
        # when converting the local markers to public, indexed asset URLs.
        if rich_payload is None and any("[[IMAGE:question_bank/extracted_images/ai_figures/" in
                                        str(row[k] or "") for k in ("question_text", "answer_text")):
            rich_payload = {
                group: [{"text": line} for line in str(row[key] or "").splitlines() if line.strip()]
                for group, key in (("question_blocks", "question_text"), ("answer_blocks", "answer_text"))
            }
        asset_paths, rich_blocks = _ordered_question_assets(row, rich_payload)
        item = _public_question_item(
            row,
            tags,
            asset_paths=asset_paths,
            revision=revision,
        )
        item["question_text"] = clean_stem_text(item["question_text"])
        item["rich_content"] = _public_rich_content(
            question_id,
            rich_payload is not None,
            rich_blocks,
            asset_paths,
        )
        if include_duplicate_info:
            item["duplicate_of_question_id"] = None
            item["duplicate_labels_reused"] = False
        return item

    def _media_row(self, question_id: int) -> dict[str, Any]:
        with _read_connection(self.db_path) as conn:
            row = _load_question_media_row(conn, question_id)
        if row is None:
            raise QuestionMediaNotFound("Question media resource not found")
        return dict(row)

    def resolve_asset(self, question_id: int, asset_index: int) -> ResolvedFile:
        qid = int(question_id)
        row = self._browse("media", (qid, "assets"), lambda: self._media_row(qid))
        rich_payload = self._load_rich_content(qid)
        asset_paths, _ = _ordered_question_assets(row, rich_payload)
        index = int(asset_index)
        if index < 0 or index >= len(asset_paths):
            raise QuestionMediaNotFound("Question media resource not found")
        return self._resolve_media_path(
            asset_paths[index],
            search_subdir=_QUESTION_ASSET_SUBDIR,
        )

    def resolve_preview(self, question_id: int, preview_type: str) -> ResolvedFile:
        normalized_type = str(preview_type)
        if normalized_type not in {"question", "answer"}:
            raise QuestionMediaNotFound("Question media resource not found")

        def preview_path() -> str:
            with _read_connection(self.db_path) as conn:
                if _load_question_media_row(conn, int(question_id)) is None:
                    raise QuestionMediaNotFound("Question media resource not found")
                rows = _select_current_preview_rows(conn, int(question_id), preview_type=normalized_type)
            if not rows or not str(rows[0]["_image_path"] or "").strip():
                raise QuestionMediaNotFound("Question media resource not found")
            return rows[0]["_image_path"]

        # The database association is versioned, file access is always live.
        path = self._browse("media", (int(question_id), normalized_type), preview_path)
        return self._resolve_media_path(path, search_subdir=_QUESTION_PREVIEW_SUBDIR)

    def _resolve_media_path(
        self,
        path_value: Any,
        *,
        search_subdir: str,
    ) -> ResolvedFile:
        if self.data_root is None:
            raise ControlledFileForbidden(
                "Question media storage boundary is unavailable"
        )
        try:
            data_root = self.data_root.resolve(strict=False)
            expected_root = data_root / search_subdir
            route_root = expected_root.resolve(strict=False)
            route_root.relative_to(data_root)
            if route_root != expected_root:
                raise ValueError("Question media route root is redirected")
            candidate = resolve_question_bank_asset_path(
                path_value,
                data_root=data_root,
                search_subdirs=(search_subdir,),
            )
        except (AmbiguousQuestionBankAssetPathError, OSError, ValueError) as exc:
            raise ControlledFileForbidden(
                "Question media storage boundary could not be resolved"
            ) from exc
        return resolve_controlled_file(
            candidate,
            root=route_root,
            data_root=data_root,
            allowed_suffixes=_QUESTION_IMAGE_SUFFIXES,
        )

    def _load_rich_content(self, question_id: int) -> dict[str, Any] | None:
        if self.data_root is None:
            return None
        try:
            data_root = self.data_root.resolve(strict=True)
            expected_root = data_root / "question_bank" / "rich_content"
            rich_root = expected_root.resolve(strict=True)
            rich_root.relative_to(data_root)
            if rich_root != expected_root:
                return None
            sidecar = None
            for suffix in (".json.gz", ".json"):
                candidate = rich_root / f"question_{int(question_id)}{suffix}"
                try:
                    resolved = candidate.resolve(strict=True)
                except FileNotFoundError:
                    continue
                resolved.relative_to(rich_root)
                if resolved.is_file():
                    sidecar = resolved
                    break
            if sidecar is None:
                return None
            from question_bank.services.rich_content_service import load_question_rich_content
            payload = load_question_rich_content(question_id, rich_root)
        except (OSError, ValueError, json.JSONDecodeError):
            return None
        if not isinstance(payload, dict):
            return None
        # The loader owns the sole parsed-file cache. Public preparation still
        # receives an independent tree so it cannot mutate that shared input.
        return deepcopy(payload)


def _scope_mode_selection(
    filters: QuestionReadFilters,
    expanded_scopes: tuple[str, ...],
    current_knowledge,
) -> dict[str, Any] | None:
    """Resolve chapter and section filters for strict/primary matching."""
    if not (filters.exam_scopes or filters.curriculum_sections):
        return None
    catalog = load_curriculum_catalog()
    chapter_by_scope: dict[str, dict[str, Any]] = {}
    sections_of_chapter: dict[str, tuple[str, ...]] = {}
    section_key_of_id: dict[str, str] = {}
    section_id_of_key: dict[str, str] = {}
    volume_order: dict[str, int] = {}
    for volume in catalog["volumes"]:
        order = int(volume["order"])
        for chapter in volume["chapters"]:
            chapter_key = str(chapter["knowledge_id"])
            volume_order[chapter_key] = order
            sections_of_chapter[chapter_key] = tuple(
                str(section["knowledge_id"]) for section in chapter["sections"]
            )
            for value in chapter.get("exam_scope_values") or ():
                chapter_by_scope.setdefault(str(value), chapter)
            for section in chapter["sections"]:
                section_key = str(section["knowledge_id"])
                volume_order[section_key] = order
                section_key_of_id[str(section["id"])] = section_key
                section_id_of_key[section_key] = str(section["id"])
                for point in section["knowledge_points"]:
                    volume_order[str(point["id"])] = order

    parent_of = {
        str(relation.source_key): str(relation.target_key)
        for relation in current_knowledge.relations
        if relation.relation_type == "parent"
    }

    def anchor_sections(key: str) -> tuple[str, ...]:
        node = curriculum_knowledge_node(key)
        if node is None:
            parent = parent_of.get(key)
            if parent:
                node = curriculum_knowledge_node(parent)
                key = parent
            if node is None:
                return ()
        level = int(node.get("level") or 0)
        if level == 1:
            return sections_of_chapter.get(key, ())
        if level == 2:
            return (key,)
        ancestors = curriculum_knowledge_ancestors(key)
        return ancestors[:1] if ancestors else ()

    section_keys: set[str] = set()
    volume_orders: set[int] = set()

    def absorb_key(key: str) -> None:
        for section_key in anchor_sections(key):
            section_keys.add(section_key)
            if section_key in volume_order:
                volume_orders.add(volume_order[section_key])

    for value in expanded_scopes:
        chapter = chapter_by_scope.get(str(value))
        if chapter is None:
            continue
        chapter_key = str(chapter["knowledge_id"])
        section_keys.update(sections_of_chapter.get(chapter_key, ()))
        if chapter_key in volume_order:
            volume_orders.add(volume_order[chapter_key])

    for value in filters.curriculum_sections:
        absorb_key(section_key_of_id.get(str(value), str(value)))

    return {
        "section_keys": tuple(sorted(section_keys)),
        # Tag fallback compares against stored tag values, which are the raw
        # selected ids (catalog section ids or free values like 小节甲).
        "section_tag_ids": tuple(
            sorted(
                {section_id_of_key[key] for key in section_keys if key in section_id_of_key}
                | {str(value) for value in filters.curriculum_sections}
            )
        ),
        "volume_order_max": max(volume_orders) if volume_orders else 0,
        "scope_values": expanded_scopes if filters.exam_scopes else (),
        "selected_sections": bool(filters.curriculum_sections),
    }


def _scope_mode_sql(mode: str, selection: dict[str, Any]) -> tuple[str, list[Any]]:
    """WHERE clause for strict/primary scope matching.

    ``question_scope_summary`` (rebuilt when evidence links are written) is the
    authoritative scope source.  Questions without a summary row fall back to
    the legacy tag checks so unlinked questions stay visible under their
    model-derived ownership tags.
    """
    section_keys = selection["section_keys"]
    section_tag_ids = selection["section_tag_ids"]
    placeholders = ",".join("?" for _ in section_keys) or "''"
    # Tag fallback keeps the legacy per-dimension AND semantics: each selected
    # dimension contributes one required EXISTS clause.
    tag_clauses: list[str] = []
    tag_params: list[Any] = []
    if selection["scope_values"]:
        tag_clauses.append(
            "(tag_type = 'exam_scope' AND tag_value IN ("
            + ",".join("?" for _ in selection["scope_values"])
            + "))"
        )
        tag_params.extend(selection["scope_values"])
    if selection["selected_sections"]:
        tag_clauses.append(
            "(tag_type = 'curriculum_section' AND tag_value IN ("
            + ",".join("?" for _ in section_tag_ids)
            + "))"
        )
        tag_params.extend(section_tag_ids)
    legacy_match = (
        " AND ".join(
            "EXISTS (SELECT 1 FROM question_tags lt "
            "WHERE lt.question_id = q.id AND "
            + clause
            + ")"
            for clause in tag_clauses
        )
        if tag_clauses
        else "0"
    )
    no_summary = (
        "NOT EXISTS (SELECT 1 FROM question_scope_summary s0 "
        "WHERE s0.question_id = q.id)"
    )
    if mode == "primary":
        clause = (
            "EXISTS ("
            "SELECT 1 FROM question_scope_summary s "
            "WHERE s.question_id = q.id "
            f"AND s.primary_section_id IN ({placeholders})"
            ")"
        )
        return (
            f"({clause} OR ({no_summary} AND {legacy_match}))",
            [*section_keys, *tag_params],
        )
    # strict: every direct-link section must sit inside the selection and
    # supporting prerequisites must come from earlier volumes.
    clause = (
        "EXISTS ("
        "SELECT 1 FROM question_scope_summary s "
        "WHERE s.question_id = q.id "
        "AND json_array_length(s.direct_section_ids_json) > 0 "
        "AND s.supporting_max_volume_order < ? "
        "AND NOT EXISTS ("
        "SELECT 1 FROM json_each(s.direct_section_ids_json) je "
        f"WHERE je.value NOT IN ({placeholders})"
        ")"
        ")"
    )
    strict_fallback = f"({legacy_match}"
    strict_params: list[Any] = [
        selection["volume_order_max"],
        *section_keys,
        *tag_params,
    ]
    if section_tag_ids:
        strict_fallback += (
            " AND NOT EXISTS (SELECT 1 FROM question_tags ft "
            "WHERE ft.question_id = q.id AND ft.tag_type = 'curriculum_section' "
            "AND ft.tag_value NOT IN ("
            + ",".join("?" for _ in section_tag_ids)
            + "))"
        )
        strict_params.extend(section_tag_ids)
    if selection["scope_values"]:
        strict_fallback += (
            " AND NOT EXISTS (SELECT 1 FROM question_tags ft "
            "WHERE ft.question_id = q.id AND ft.tag_type = 'exam_scope' "
            "AND ft.tag_value NOT IN ("
            + ",".join("?" for _ in selection["scope_values"])
            + "))"
        )
        strict_params.extend(selection["scope_values"])
    strict_fallback += ")"
    return (
        f"({clause} OR ({no_summary} AND {strict_fallback}))",
        strict_params,
    )


def _question_filter_parts(
    filters: QuestionReadFilters,
    *,
    taxonomy_expansions: dict[str, tuple[str, ...]] | None = None,
    current_knowledge: CurrentKnowledgeResolver | None = None,
    source_paper_ids: tuple[int, ...] | None = None,
    db_path: Path | None = None,
    data_root: Path | None = None,
) -> tuple[list[str], list[str], list[Any]]:
    difficulty_range = None
    if filters.difficulty_min is not None and filters.difficulty_max is not None:
        difficulty_range = (filters.difficulty_min, filters.difficulty_max)

    def expand(
        dimension: str,
        values: tuple[str, ...],
    ) -> tuple[str, ...]:
        if not values:
            return ()
        if taxonomy_expansions is not None:
            cached = taxonomy_expansions.get(dimension)
            if cached is not None:
                return cached
        if dimension == "knowledge":
            if current_knowledge is None:
                return ()
            return tuple(
                dict.fromkeys(
                    stored
                    for value in values
                    for stored in current_knowledge.stored_values_for_term(
                        value
                    )
                    if current_knowledge.resolve(stored)
                )
            )
        return get_taxonomy_governance().expand_filter_values(
            dimension,
            values,
        )

    requested_knowledge = tuple(
        value
        for value in (
            *filters.knowledge_points,
            filters.knowledge_point,
        )
        if value
    )
    expanded_knowledge = expand("knowledge", requested_knowledge)
    expanded_scopes = expand("curriculum", filters.exam_scopes)
    special_types = tuple(
        value for value in expand("special_type", filters.special_types)
        if value.strip() not in ESSAY_SUBTYPES
    )
    scope_mode = str(filters.scope_mode or "any").strip().casefold()
    scope_clause: tuple[str, list[Any]] | None = None
    if (
        scope_mode in {"strict", "primary"}
        and current_knowledge is not None
        and (expanded_scopes or filters.curriculum_sections)
    ):
        selection = _scope_mode_selection(
            filters,
            expanded_scopes,
            current_knowledge,
        )
        if selection is not None:
            scope_clause = _scope_mode_sql(scope_mode, selection)
    joins, where, params = build_question_filter_query(
        question_number=filters.question_number,
        keyword=filters.keyword,
        knowledge_point=None,
        difficulty_range=difficulty_range,
        question_types=list(filters.question_types),
        question_ids=list(filters.question_ids),
        paper_ids=list(filters.paper_ids),
        years=list(filters.years),
        exam_types=list(filters.exam_types),
        source_paper_ids=source_paper_ids,
        grades=list(filters.grades),
        curriculum_volume_ids=list(filters.curriculum_volume_ids),
        tag_filters={
            tag_type: list(values)
            for tag_type, values in (
                *(
                    ()
                    if scope_clause is not None
                    else (
                        (
                            "exam_scope",
                            expanded_scopes,
                        ),
                        ("curriculum_section", filters.curriculum_sections),
                    )
                ),
                ("knowledge_point", expanded_knowledge),
                (
                    "ability",
                    expand("ability", filters.abilities),
                ),
                (
                    "method",
                    expand("method", filters.methods),
                ),
                (
                    "thought",
                    expand("thought", filters.thoughts),
                ),
                (
                    "model",
                    expand("model", filters.models),
                ),
                (
                    "special_type",
                    special_types,
                ),
                # 错因不在治理维度内，直接精确匹配，不做别名扩展。
                ("error_type", filters.error_types),
                ("student_level", filters.student_levels),
                ("teaching_stage", filters.teaching_stages),
                ("sub_skill", filters.sub_skills),
            )
            if values
        },
        is_deleted=False,
        tag_status=_TAG_STATUS_MAP[filters.tag_status],
        db_path=db_path,
        data_root=data_root,
    )
    if filters.special_types and not special_types:
        where.append("1 = 0")
    if requested_knowledge and not expanded_knowledge:
        where.append("1 = 0")
    if filters.essay_terms:
        from question_bank.services.essay_tasks import add_filter
        add_filter(where, params, filters.essay_terms, filters.essay_mode)
    error_pattern_categories = list(
        dict.fromkeys(
            item
            for value in filters.error_pattern_categories
            if (item := _filter_text(value))
        )
    )
    if error_pattern_categories:
        placeholders = ", ".join("?" for _ in error_pattern_categories)
        where.append(
            "EXISTS (SELECT 1 FROM question_error_patterns ep "
            "WHERE ep.question_id = q.id "
            "AND ep.status = 'confirmed' "
            f"AND ep.category IN ({placeholders}))"
        )
        params.extend(error_pattern_categories)
    if filters.teaching_progress_chapter.strip():
        allowed_prefixes = teaching_progress_allowed_prefixes(
            filters.teaching_progress_chapter
        )
        allowed_scope_values = teaching_progress_allowed_exam_scope_values(
            filters.teaching_progress_chapter
        )
        if allowed_prefixes is None or allowed_scope_values is None:
            # 无法解析进度上限时失败关闭，不静默放行。
            where.append("1 = 0")
        else:
            allowed_keys = teaching_progress_allowed_stable_keys(
                filters.teaching_progress_chapter
            )
            exact_keys, key_prefixes = (
                allowed_keys if allowed_keys is not None else ((), ())
            )
            allowed_clauses = [
                "tp.tag_value LIKE ?" for _ in allowed_prefixes
            ]
            allowed_clauses.extend(
                "tp.tag_value LIKE ?" for _ in key_prefixes
            )
            if exact_keys:
                allowed_clauses.append(
                    "tp.tag_value IN ("
                    + ", ".join("?" for _ in exact_keys)
                    + ")"
                )
            allowed_sql = " OR ".join(allowed_clauses)
            scope_placeholders = ", ".join("?" for _ in allowed_scope_values)
            # knowledge_point 与 prerequisite 可为层级路径或稳定键，
            # 须落在已学范围内；exam_scope 为空格分隔值，须整体落在
            # 已学 exam_scope 值集合内。
            where.append(
                "NOT EXISTS ("
                "SELECT 1 FROM question_tags tp "
                "WHERE tp.question_id = q.id "
                "AND COALESCE(tp.tag_value, '') <> '' "
                "AND ("
                "(tp.tag_type IN ('knowledge_point', 'prerequisite') "
                f"AND NOT ({allowed_sql})) "
                "OR (tp.tag_type = 'exam_scope' "
                f"AND tp.tag_value NOT IN ({scope_placeholders}))"
                ")"
                ")"
            )
            params.extend(f"{prefix}%" for prefix in allowed_prefixes)
            params.extend(f"{prefix}%" for prefix in key_prefixes)
            params.extend(exact_keys)
            params.extend(allowed_scope_values)
    if scope_clause is not None:
        where.append(scope_clause[0])
        params.extend(scope_clause[1])
    return joins, where, params


def _taxonomy_filter_expansions(
    filters: QuestionReadFilters,
    *,
    current_knowledge: CurrentKnowledgeResolver | None = None,
) -> dict[str, tuple[str, ...]]:
    result: dict[str, tuple[str, ...]] = {}
    for dimension, values in (
        ("curriculum", filters.exam_scopes),
        (
            "knowledge",
            tuple(
                value
                for value in (
                    *filters.knowledge_points,
                    filters.knowledge_point,
                )
                if value
            ),
        ),
        ("ability", filters.abilities),
        ("method", filters.methods),
        ("thought", filters.thoughts),
        ("model", filters.models),
        ("special_type", filters.special_types),
    ):
        if not values:
            continue
        if dimension == "knowledge":
            result[dimension] = (
                ()
                if current_knowledge is None
                else tuple(
                    dict.fromkeys(
                        stored
                        for value in values
                        for stored in current_knowledge.stored_values_for_term(
                            value
                        )
                        if current_knowledge.resolve(stored)
                    )
                )
            )
        else:
            result[dimension] = get_taxonomy_governance().expand_filter_values(
                dimension, values
            )
    return result


def _tag_facet(
    rows: list[sqlite3.Row],
    *,
    taxonomy_dimension: str | None = None,
    taxonomy_snapshot: dict[str, Any] | None = None,
    taxonomy_identity_lookup: dict[str, dict[str, str]] | None = None,
    current_knowledge: CurrentKnowledgeResolver | None = None,
    allowed_values: frozenset[str] | None = None,
) -> list[dict[str, Any]]:
    if taxonomy_dimension is not None:
        items = _controlled_taxonomy_facet(
            rows,
            dimension=taxonomy_dimension,
            taxonomy_snapshot=taxonomy_snapshot,
            taxonomy_identity_lookup=taxonomy_identity_lookup,
        )
        if taxonomy_dimension == "knowledge":
            return _current_knowledge_facet(items, current_knowledge)
        return items
    questions_by_value: dict[str, set[int]] = {}
    for row in rows:
        questions_by_value.setdefault(row["value"], set()).add(row["question_id"])
    items = _public_facet_items(
        {"value": value, "count": len(ids)}
        for value, ids in questions_by_value.items()
    )
    if allowed_values is not None:
        items = [item for item in items if item["value"] in allowed_values]
    return items


def _controlled_taxonomy_facet(
    rows: list[sqlite3.Row],
    *,
    dimension: str,
    taxonomy_snapshot: dict[str, Any] | None = None,
    taxonomy_identity_lookup: dict[str, dict[str, str]] | None = None,
) -> list[dict[str, Any]]:
    snapshot = (
        taxonomy_snapshot
        if taxonomy_snapshot is not None
        else get_taxonomy_governance().snapshot()
    )
    terms = snapshot["terms_by_dimension"].get(dimension, [])
    alias_index = dict(
        (taxonomy_identity_lookup or {}).get(dimension, {})
    )
    if not alias_index:
        for term in terms:
            canonical_name = str(term.get("name") or "").strip()
            if not canonical_name:
                continue
            for value in (
                term.get("id"),
                canonical_name,
                *term.get("aliases", []),
            ):
                key = _taxonomy_value_key(value)
                if key:
                    alias_index[key] = canonical_name
    thought_index = dict(
        (taxonomy_identity_lookup or {}).get("thought", {})
    )
    questions_by_value: dict[str, set[int]] = {}
    public_values: dict[tuple[str, str], str | None] = {}
    for row in rows:
        raw_value = str(row["value"] or "").strip()
        if not raw_value or (dimension == "special_type" and raw_value in ESSAY_SUBTYPES):
            continue
        identity = (str(row["tag_type"]), raw_value)
        if identity not in public_values:
            key = _taxonomy_value_key(raw_value)
            public_value = alias_index.get(key)
            if dimension == "method" and key in thought_index:
                public_value = None
            elif public_value is None and not (
                dimension == "thought" and identity[0] == "method"
            ):
                public_value = raw_value
            public_values[identity] = public_value
        public_value = public_values[identity]
        if public_value is None:
            continue
        questions_by_value.setdefault(public_value, set()).add(
            int(row["question_id"])
        )
    return [
        {"value": value, "count": len(question_ids)}
        for value, question_ids in sorted(
            questions_by_value.items(),
            key=lambda item: (-len(item[1]), item[0].casefold()),
        )
    ]


def _taxonomy_value_key(value: object) -> str:
    normalized = unicodedata.normalize(
        "NFKC", str(value or "")
    ).casefold()
    return re.sub(r"[\s\W_]+", "", normalized)


def _curriculum_chapter_facet(rows: list[sqlite3.Row]) -> list[dict[str, Any]]:
    chapters_by_value: dict[str, list[str]] = {}
    for chapter, values in curriculum_chapter_exam_scope_values().items():
        for value in values:
            chapters_by_value.setdefault(value, []).append(chapter)
    questions_by_chapter: dict[str, set[int]] = {}
    for row in rows:
        for chapter in chapters_by_value.get(row["value"], []):
            questions_by_chapter.setdefault(chapter, set()).add(row["question_id"])
    return _public_facet_items(
        {"value": value, "count": len(ids)}
        for value, ids in questions_by_chapter.items()
    )


def _column_facet(
    rows: list[sqlite3.Row], *, column: str,
) -> list[dict[str, Any]]:
    questions_by_value: dict[Any, set[int]] = {}
    for row in rows:
        if row[column] is not None and row[column] != "":
            questions_by_value.setdefault(row[column], set()).add(row["id"])
    return _public_facet_items(
        {"value": value, "count": len(ids)}
        for value, ids in questions_by_value.items()
    )


def _public_facet_items(rows: Iterable[sqlite3.Row | Mapping[str, Any]]) -> list[dict[str, Any]]:
    counts: dict[str, int] = {}
    for row in rows:
        value = _public_tag_value(row["value"])
        if value is None:
            continue
        counts[value] = counts.get(value, 0) + int(row["count"] or 0)
    return [
        {"value": value, "count": count}
        for value, count in sorted(
            counts.items(),
            key=lambda item: (-item[1], item[0].casefold()),
        )
        if count > 0
    ]


def _current_knowledge_facet(
    items: list[dict[str, Any]],
    resolver: CurrentKnowledgeResolver | None,
) -> list[dict[str, Any]]:
    if resolver is None:
        return []
    from question_bank.taxonomy.curriculum_catalog import curriculum_knowledge_node
    from question_bank.question_types import is_type_key
    distinguish_types = any(is_type_key(node.stable_key) for node in resolver.nodes)
    counts: dict[str, int] = {}
    for item in items:
        term = resolver.canonical_term(item.get("value"))
        if term is None or not resolver.resolve(term[0]):
            continue
        if distinguish_types and not any((curriculum_knowledge_node(target.stable_key) or {}).get('level') == 3
                                        for target in resolver.resolve(term[0])):
            continue
        counts[term[1]] = counts.get(term[1], 0) + int(
            item.get("count") or 0
        )
    return [
        {"value": value, "count": count}
        for value, count in sorted(
            counts.items(), key=lambda pair: (-pair[1], pair[0].casefold())
        )
    ]


def assembly_score(text: str | None) -> float | None:
    points = printed_stem_points(text or "")
    if points is None or not 0 <= points <= 100 or round(points, 1) != points:
        return None
    return points


def _combined_similarity_score(tag_score: float, wording_score: float) -> float:
    normalized_tag = max(0.0, min(float(tag_score), 1.0))
    normalized_wording = max(0.0, min(float(wording_score), 1.0))
    if normalized_tag > 0:
        return round((normalized_tag * 0.8) + (normalized_wording * 0.2), 4)
    return round(normalized_wording * 0.5, 4)


def _similarity_reasons(
    target: sqlite3.Row,
    target_tags: list[dict[str, Any]],
    candidate: sqlite3.Row,
    candidate_tags: list[dict[str, Any]],
    *,
    wording_score: float,
    shared_type_values: tuple[str, ...] = (),
    type_values: frozenset[str] = frozenset(),
) -> list[dict[str, Any]]:
    """按维度分组的推荐理由；kind 是稳定标识，前端据其决定标签和样式。

    标签类维度返回原始 tag_value（知识点/技能是全路径，叶子名由前端截取），
    信号类维度的 values 直接是展示短语。
    """

    reasons: list[dict[str, Any]] = ([{"kind": "type", "values": list(shared_type_values[:2])}] if shared_type_values else [])
    for kind, tag_types in (
        ("knowledge_point", ("knowledge_point",)),
        ("skill", ("skill",)),
        ("method", ("method",)),
        ("model", ("model",)),
    ):
        shared = _shared_tag_values(target_tags, candidate_tags, tag_types)
        if kind == "knowledge_point":
            shared = [value for value in shared if value not in type_values]
        if shared:
            reasons.append({"kind": kind, "values": shared[:2]})
    target_difficulty = _numeric_difficulty(target["difficulty"])
    candidate_difficulty = _numeric_difficulty(candidate["difficulty"])
    if (
        target_difficulty is not None
        and candidate_difficulty is not None
        and abs(target_difficulty - candidate_difficulty) <= 1
    ):
        reasons.append({"kind": "difficulty", "values": ["难度接近"]})
    if wording_score >= 0.55:
        reasons.append({"kind": "wording", "values": ["题干表述相近"]})
    if (
        not reasons
        and str(target["question_type"] or "").strip()
        and target["question_type"] == candidate["question_type"]
    ):
        reasons.append({"kind": "question_type", "values": ["题型相同"]})
    if not reasons:
        reasons.append({"kind": "text_fragment", "values": ["题干存在相似片段"]})
    return reasons[:4]


def _shared_tag_values(
    left: list[dict[str, Any]],
    right: list[dict[str, Any]],
    tag_types: tuple[str, ...],
) -> list[str]:
    allowed_types = set(tag_types)
    left_values = {
        str(tag.get("tag_value") or "").strip()
        for tag in left
        if tag.get("tag_type") in allowed_types
        and str(tag.get("tag_value") or "").strip()
    }
    right_values = {
        str(tag.get("tag_value") or "").strip()
        for tag in right
        if tag.get("tag_type") in allowed_types
        and str(tag.get("tag_value") or "").strip()
    }
    return sorted(left_values & right_values)


def _numeric_difficulty(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _safe_source_type(value: Any) -> str:
    suffix = Path(str(value or "")).suffix.casefold()
    if suffix == ".docx":
        return "docx"
    if suffix == ".pdf":
        return "pdf"
    return "other"


def _load_question_media_row(
    conn: sqlite3.Connection,
    question_id: int,
) -> sqlite3.Row | None:
    return conn.execute(
        f"""
        SELECT
            q.id,
            q.question_text,
            q.answer_text,
            q.image_paths AS _image_paths
        FROM questions q
        LEFT JOIN papers p ON p.id = q.paper_id
        WHERE {_ACTIVE_QUESTION_PREDICATE_SQL}
        """,
        (int(question_id),),
    ).fetchone()


def _ordered_question_assets(
    row: sqlite3.Row | dict[str, Any],
    rich_payload: dict[str, Any] | None,
) -> tuple[list[str], list[tuple[str, list[dict[str, Any]]]]]:
    asset_paths = _question_asset_paths(
        row["_image_paths"],
        str(row["question_text"] or ""),
        str(row["answer_text"] or ""),
    )
    rich_blocks = _rich_blocks(rich_payload)
    for _, blocks in rich_blocks:
        for block in blocks:
            for asset_path in block["_asset_paths"]:
                if asset_path not in asset_paths:
                    asset_paths.append(asset_path)
    return asset_paths, rich_blocks


def _current_knowledge_key_tags(
    conn: sqlite3.Connection,
    question_ids: list[int],
    resolver: CurrentKnowledgeResolver | None,
) -> dict[int, list[dict[str, Any]]]:
    """按原始存储值投影规范键，与考频统计共用同一套身份规则。

    粗粒度标签（如只标到章的题）与细粒度标签（标到小节的题）解析
    到不同层级的节点，直接比较会漏掉明显的同族重合；这里沿 parent
    关系把每个规范键的祖先一并计入，让层级包含关系也能得分。
    """
    if not question_ids or resolver is None:
        return {}
    parent_of = {
        relation.source_key: relation.target_key
        for relation in resolver.relations
        if relation.relation_type == "parent"
    }

    def _lineage(stable_key: str) -> set[str]:
        lineage = {stable_key}
        current = stable_key
        while current in parent_of:
            current = parent_of[current]
            if current in lineage:
                break
            lineage.add(current)
        return lineage

    placeholders = ", ".join("?" for _ in question_ids)
    rows = conn.execute(
        f"""
        SELECT question_id, tag_value
        FROM question_tags
        WHERE question_id IN ({placeholders})
          AND tag_type IN ('knowledge_point', 'canonical_knowledge_id')
        """,
        question_ids,
    ).fetchall()
    keys_by_question: dict[int, set[str]] = {}
    resolve_cache: dict[str, tuple[ResolvedKnowledge, ...]] = {}
    lineage_cache: dict[str, set[str]] = {}
    for row in rows:
        raw_value = str(row["tag_value"] or "")
        resolved_items = resolve_cache.get(raw_value)
        if resolved_items is None:
            resolved_items = resolver.resolve(raw_value)
            resolve_cache[raw_value] = resolved_items
        for resolved in resolved_items:
            lineage = lineage_cache.get(resolved.stable_key)
            if lineage is None:
                lineage = _lineage(resolved.stable_key)
                lineage_cache[resolved.stable_key] = lineage
            keys_by_question.setdefault(int(row["question_id"]), set()).update(
                lineage
            )
    return {
        question_id: [
            {"tag_type": "current_knowledge_key", "tag_value": key}
            for key in sorted(keys)
        ]
        for question_id, keys in keys_by_question.items()
    }


_TAG_LOOKUP_CACHE_LOCK = threading.Lock()
# (taxonomy_generation_token, lookups)；状态文件代际变化即自动失效。
_TAG_LOOKUP_CACHE: tuple[
    tuple[object, ...],
    tuple[dict[str, dict[str, str]], dict[str, dict[str, str]]],
] | None = None


def _identity_and_teacher_lookup() -> (
    tuple[dict[str, dict[str, str]], dict[str, dict[str, str]]]
):
    """治理查找表重建一次约数百毫秒，按 taxonomy 状态代际缓存复用。

    返回的查找表在进程内共享，调用方只读不写。
    """

    global _TAG_LOOKUP_CACHE
    try:
        token: tuple[object, ...] | None = _taxonomy_generation_token()
    except (AttributeError, OSError):
        token = None
    if token is not None:
        with _TAG_LOOKUP_CACHE_LOCK:
            if _TAG_LOOKUP_CACHE is not None and _TAG_LOOKUP_CACHE[0] == token:
                return _TAG_LOOKUP_CACHE[1]
    lookups = get_taxonomy_governance().identity_and_teacher_lookup()
    if token is not None:
        with _TAG_LOOKUP_CACHE_LOCK:
            _TAG_LOOKUP_CACHE = (token, lookups)
    return lookups


def _load_page_tags(
    conn: sqlite3.Connection,
    question_ids: list[int],
    *,
    current_knowledge: CurrentKnowledgeResolver | None,
    tag_types: Iterable[str] | None = None,
) -> dict[int, list[dict[str, Any]]]:
    if not question_ids:
        return {}
    selected_types = tuple(_PUBLIC_TAG_TYPES if tag_types is None else tag_types)
    if not selected_types:
        return {}
    question_placeholders = ", ".join("?" for _ in question_ids)
    tag_type_placeholders = ", ".join("?" for _ in selected_types)
    rows = conn.execute(
        f"""
        SELECT question_id, tag_type, tag_value, confidence
        FROM question_tags
        WHERE question_id IN ({question_placeholders})
          AND tag_type IN ({tag_type_placeholders})
        ORDER BY id ASC
        """,
        [*question_ids, *selected_types],
    ).fetchall()
    identity_lookup, teacher_lookup = _identity_and_teacher_lookup()
    tags_by_question: dict[int, list[dict[str, Any]]] = {}
    # 同一标签值在不同题上反复出现（全库扫描时可达上万行），规范值解析
    # 是纯函数，按 (tag_type, tag_value) 记忆化避免每行重跑正则与查询。
    resolved_tag_cache: dict[tuple[str, str], tuple[str, str] | None] = {}
    for row in rows:
        raw_type = str(row["tag_type"])
        raw_value = str(row["tag_value"] or "")
        cache_key = (raw_type, raw_value)
        if cache_key in resolved_tag_cache:
            resolved = resolved_tag_cache[cache_key]
        else:
            resolved = _resolve_public_tag(
                raw_type,
                raw_value,
                current_knowledge=current_knowledge,
                identity_lookup=identity_lookup,
                teacher_lookup=teacher_lookup,
            )
            resolved_tag_cache[cache_key] = resolved
        if resolved is None:
            continue
        tag_type, tag_value = resolved
        bucket = tags_by_question.setdefault(int(row["question_id"]), [])
        if any(
            item["tag_type"] == tag_type
            and item["tag_value"] == tag_value
            for item in bucket
        ):
            continue
        bucket.append(
            {
                "tag_type": tag_type,
                "tag_value": tag_value,
                "confidence": (
                    float(row["confidence"])
                    if row["confidence"] is not None
                    else None
                ),
            }
        )
    return tags_by_question


def _resolve_public_tag(
    tag_type: str,
    raw_value: str,
    *,
    current_knowledge: CurrentKnowledgeResolver | None,
    identity_lookup: dict[str, dict[str, str]],
    teacher_lookup: dict[str, dict[str, str]],
) -> tuple[str, str] | None:
    """把一行存储标签解析成公开 (tag_type, tag_value)；不可公开返回 None。"""

    tag_value = _public_tag_value(raw_value)
    if tag_value is None:
        return None
    if tag_type == "special_type" and tag_value in ESSAY_SUBTYPES:
        return ESSAY_SUBTYPE_TAG, tag_value
    if tag_type in {"knowledge_point", "prerequisite"}:
        if current_knowledge is None:
            return None
        term = current_knowledge.canonical_term(tag_value)
        if term is not None and current_knowledge.resolve(term[0]):
            tag_value = term[1]
            if tag_type == "knowledge_point" and term[0].startswith("sk_"):
                # 技能节点在存储层与知识点同列，对外读取单列成 skill；
                # prerequisite 保持原类型（前置技能仍是前置知识）。
                tag_type = "skill"
        else:
            teacher_name = teacher_lookup["knowledge"].get(
                _taxonomy_value_key(tag_value)
            )
            if teacher_name is None:
                return None
            tag_value = teacher_name
    dimension = {
        "knowledge_point": "knowledge",
        "method": "method",
        "thought": "thought",
        "ability": "ability",
        "model": "model",
        "special_type": "special_type",
        "exam_scope": "curriculum",
    }.get(tag_type)
    key = _taxonomy_value_key(tag_value)
    if tag_type == "method":
        thought_value = identity_lookup["thought"].get(key)
        if thought_value:
            tag_type = "thought"
            tag_value = thought_value
            dimension = "thought"
    if dimension:
        tag_value = identity_lookup[dimension].get(key, tag_value)
    return tag_type, tag_value


def _question_skill_options(
    tags: Iterable[dict[str, Any]],
    knowledge: CurrentKnowledgeResolver | None,
) -> list[dict[str, str]]:
    """题目当前技能标签 → 可关联技能 [{key, label}]，key 为规范术语 id（sk_*）。"""
    if knowledge is None:
        return []
    options: list[dict[str, str]] = []
    seen: set[str] = set()
    for tag in tags:
        if tag.get("tag_type") != "skill":
            continue
        term = knowledge.canonical_term(tag.get("tag_value"))
        if term is None or not str(term[0]).startswith("sk_") or term[0] in seen:
            continue
        seen.add(term[0])
        options.append({"key": term[0], "label": term[1]})
    return options



def _public_question_item(
    row: sqlite3.Row | dict[str, Any],
    tags: list[dict[str, Any]],
    *,
    asset_paths: list[str] | None = None,
    revision: str,
) -> dict[str, Any]:
    question_text = str(row["question_text"] or "")
    answer_text = str(row["answer_text"] or "") if row["answer_text"] is not None else None
    if asset_paths is None:
        asset_paths = _question_asset_paths(
            row["_image_paths"],
            question_text,
            answer_text or "",
        )
    question_id = int(row["id"])
    return {
        "id": question_id,
        "revision": revision,
        "origin_type": row["origin_type"] if "origin_type" in row.keys() else "legacy",
        "paper_id": int(row["paper_id"]) if row["paper_id"] is not None else None,
        "question_number": str(row["question_number"]),
        "question_type": row["question_type"],
        "question_text": _strip_image_markers(question_text),
        "answer_text": _strip_image_markers(answer_text) if answer_text is not None else None,
        "difficulty": row["difficulty"],
        "typicality": row["typicality"],
        "reason": (
            _strip_image_markers(str(row["reason"]))
            if row["reason"] is not None
            else None
        ),
        "needs_review": bool(row["needs_review"]),
        "criteria_needs_review": False,
        "has_images": bool(row["has_images"]) or bool(asset_paths),
        "needs_image_review": bool(row["needs_image_review"]),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "paper_title": row["paper_title"],
        "year": row["year"],
        "province": row["province"],
        "city": row["city"],
        "district": row["district"],
        "exam_type": row["exam_type"],
        "grade": row["grade"],
        "semester": row["semester"],
        "textbook_version": row["textbook_version"],
        "tags": tags,
        "asset_urls": [
            f"/api/question-bank/questions/{question_id}/assets/{index}"
            for index in range(len(asset_paths))
        ],
    }


def _question_asset_paths(image_paths_json: Any, *text_values: str) -> list[str]:
    try:
        parsed = json.loads(str(image_paths_json or "[]"))
    except (json.JSONDecodeError, TypeError):
        parsed = []
    candidates = [str(value).strip() for value in parsed] if isinstance(parsed, list) else []
    for text_value in text_values:
        candidates.extend(
            match.group("path").strip()
            for match in _IMAGE_MARKER_PATTERN.finditer(text_value)
        )
    return list(dict.fromkeys(value for value in candidates if value))


def _strip_image_markers(value: str) -> str:
    return _IMAGE_MARKER_PATTERN.sub("", value)


def _rich_blocks(
    payload: dict[str, Any] | None,
) -> list[tuple[str, list[dict[str, Any]]]]:
    if payload is None:
        return [("question_blocks", []), ("answer_blocks", [])]
    result: list[tuple[str, list[dict[str, Any]]]] = []
    for key in ("question_blocks", "answer_blocks"):
        public_blocks: list[dict[str, Any]] = []
        for block in payload[key]:
            text = block["text"]
            marker_paths = _question_asset_paths(None, text)
            relationship_paths = [
                path.strip()
                for path in block.get("image_relationships", {}).values()
                if path.strip()
            ]
            public_blocks.append(
                {
                    "text": _strip_image_markers(text),
                    "xml": str(block.get("xml") or ""),
                    "_rels": {
                        str(rel_id): path.strip()
                        for rel_id, path in block.get("image_relationships", {}).items()
                        if path.strip()
                    },
                    "_asset_paths": list(
                        dict.fromkeys([*marker_paths, *relationship_paths])
                    ),
                }
            )
        result.append((key, public_blocks))
    return result


def _public_rich_content(
    question_id: int,
    available: bool,
    rich_blocks: list[tuple[str, list[dict[str, Any]]]],
    asset_paths: list[str],
) -> dict[str, Any]:
    asset_indexes = {path: index for index, path in enumerate(asset_paths)}
    public: dict[str, Any] = {
        "available": available,
        "question_block_count": 0,
        "answer_block_count": 0,
        "question_blocks": [],
        "answer_blocks": [],
    }
    for key, blocks in rich_blocks:
        if key == "question_blocks":
            blocks = clean_stem_blocks(blocks)
        projected_blocks = []
        for block in blocks:
            indexes = [
                asset_indexes[path]
                for path in block["_asset_paths"]
                if path in asset_indexes
            ]
            structured = _structured_rich_text(block["text"])
            rel_urls = {
                rel_id: f"/api/question-bank/questions/{question_id}/assets/{asset_indexes[path]}"
                for rel_id, path in block["_rels"].items()
                if path in asset_indexes
            }
            preview_html = block_preview_html(
                block["xml"],
                rel_urls,
                expected_text=block["text"],
                allow_text_without_formulas=key == "answer_blocks",
            ) or ""
            projected_blocks.append(
                {
                    "kind": structured["kind"],
                    "text": block["text"],
                    "segments": structured["segments"],
                    "rows": structured["rows"],
                    "html": preview_html,
                    "asset_indexes": indexes,
                    "asset_urls": [
                        f"/api/question-bank/questions/{question_id}/assets/{index}"
                        for index in indexes
                    ],
                }
            )
        if key == "question_blocks":
            projected_blocks = layout_calculation_preview(projected_blocks)
        public[key] = projected_blocks
        public[key.replace("blocks", "block_count")] = len(projected_blocks)
    return public


def _structured_rich_text(text: str) -> dict[str, Any]:
    normalized = str(text or "")
    if normalized.strip().casefold().startswith("<table"):
        rows: list[dict[str, Any]] = []
        for row_match in _RICH_TABLE_ROW_PATTERN.finditer(normalized):
            cells = [
                {"segments": _rich_inline_segments(cell_match.group(1))}
                for cell_match in _RICH_TABLE_CELL_PATTERN.finditer(
                    row_match.group(1)
                )
            ]
            if cells:
                rows.append({"cells": cells})
        if rows:
            return {
                "kind": "table",
                "segments": [],
                "rows": rows,
            }
    return {
        "kind": "paragraph",
        "segments": _rich_inline_segments(normalized),
        "rows": [],
    }


def _rich_inline_segments(text: str) -> list[dict[str, Any]]:
    segments: list[dict[str, Any]] = []
    superscript_depth = 0
    subscript_depth = 0
    underline_depth = 0

    def append_segment(value: str, *, line_break: bool = False) -> None:
        if not value and not line_break:
            return
        segment = {
            "text": value,
            "superscript": superscript_depth > 0,
            "subscript": subscript_depth > 0,
            "underline": underline_depth > 0,
            "line_break": line_break,
        }
        if (
            segments
            and not line_break
            and not segments[-1]["line_break"]
            and all(
                segments[-1][key] == segment[key]
                for key in ("superscript", "subscript", "underline")
            )
        ):
            segments[-1]["text"] += value
        else:
            segments.append(segment)

    cursor = 0
    for match in _RICH_INLINE_TOKEN_PATTERN.finditer(str(text or "")):
        append_segment(text[cursor : match.start()])
        token = match.group(0).casefold()
        if token.startswith("<br"):
            append_segment("", line_break=True)
        elif token == "<sup>":
            superscript_depth += 1
        elif token == "</sup>":
            superscript_depth = max(0, superscript_depth - 1)
        elif token == "<sub>":
            subscript_depth += 1
        elif token == "</sub>":
            subscript_depth = max(0, subscript_depth - 1)
        elif token == "<u>":
            underline_depth += 1
        elif token == "</u>":
            underline_depth = max(0, underline_depth - 1)
        cursor = match.end()
    append_segment(text[cursor:])
    return segments


def _select_current_preview_rows(
    conn: sqlite3.Connection,
    question_id: int,
    *,
    preview_type: str | None = None,
) -> list[sqlite3.Row]:
    preview_filter = ""
    params: list[Any] = [int(question_id)]
    if preview_type is not None:
        preview_filter = "AND preview_type = ?"
        params.append(str(preview_type))
    return conn.execute(
        f"""
        WITH ranked_previews AS (
            SELECT
                id,
                preview_type,
                page_number,
                image_path,
                bbox_json,
                status,
                updated_at,
                ROW_NUMBER() OVER (
                    PARTITION BY preview_type
                    ORDER BY {_CURRENT_PREVIEW_ORDER_SQL}
                ) AS current_rank
            FROM question_previews
            WHERE question_id = ?
              AND preview_type IN ('question', 'answer')
        )
        SELECT
            preview_type,
            page_number,
            image_path AS _image_path,
            bbox_json,
            status,
            updated_at
        FROM ranked_previews
        WHERE current_rank = 1
          {preview_filter}
        ORDER BY
            CASE preview_type WHEN 'question' THEN 0 ELSE 1 END
        """,
        params,
    ).fetchall()


def _load_question_previews(
    conn: sqlite3.Connection,
    question_id: int,
) -> list[dict[str, Any]]:
    rows = _select_current_preview_rows(conn, int(question_id))
    previews: list[dict[str, Any]] = []
    for row in rows:
        preview_type = str(row["preview_type"])
        previews.append(
            {
                "preview_type": preview_type,
                "status": str(row["status"] or ""),
                "page_number": (
                    int(row["page_number"])
                    if row["page_number"] is not None
                    else None
                ),
                "bbox": _public_preview_box(row["bbox_json"]),
                "updated_at": str(row["updated_at"]),
                "url": (
                    f"/api/question-bank/questions/{question_id}/previews/{preview_type}"
                    if str(row["_image_path"] or "").strip()
                    else None
                ),
            }
        )
    return previews


def _public_preview_box(value: Any) -> dict[str, float | None] | None:
    try:
        parsed = json.loads(str(value or "{}"))
    except (json.JSONDecodeError, TypeError):
        return None
    if not isinstance(parsed, dict) or not parsed:
        return None
    box: dict[str, float | None] = {}
    for key in ("x0", "y0", "x1", "y1"):
        raw_value = parsed.get(key)
        if raw_value is None:
            box[key] = None
            continue
        try:
            number = float(raw_value)
        except (TypeError, ValueError):
            number = math.nan
        box[key] = number if math.isfinite(number) else None
    return box


def _public_tag_value(value: Any) -> str | None:
    raw_value = str(value or "").strip()
    clean_value = _strip_image_markers(raw_value).strip()
    if (
        not clean_value
        or "[[image:" in clean_value.casefold()
        or _contains_filesystem_token(clean_value)
    ):
        return None
    return clean_value


def _contains_filesystem_token(value: str) -> bool:
    text = str(value or "").strip()
    return bool(
        text
        and (
            _is_absolute_or_file_uri(text)
            or _FILE_URI_TOKEN_PATTERN.search(text)
            or _WINDOWS_PATH_TOKEN_PATTERN.search(text)
            or _UNC_PATH_TOKEN_PATTERN.search(text)
            or _POSIX_PATH_TOKEN_PATTERN.search(text)
        )
    )


def _is_absolute_or_file_uri(value: str) -> bool:
    clean_value = value.strip()
    return (
        clean_value.casefold().startswith("file:")
        or PureWindowsPath(clean_value).is_absolute()
        or PurePosixPath(clean_value).is_absolute()
    )


def _release_label(release_id: str) -> str:
    match = re.search(r"_v(\d+)$", release_id)
    return f"v{match.group(1)}" if match else release_id


def _question_labels(snapshot: dict[str, Any], question_id: int) -> dict[str, Any]:
    from question_bank.services.question_skill_index import short_node_name
    key = snapshot.get('primary_types', {}).get(question_id, '')
    def label(value: str) -> dict[str, str]:
        node = snapshot.get('nodes', {}).get(value, {})
        return {'key': value, 'label': short_node_name(str(node.get('display_name') or value))}
    knowledge = [label(value) for value in sorted(snapshot.get('knowledge_by_question', {}).get(question_id, ()))]
    coverage = snapshot.get('knowledge_coverage_by_question', snapshot.get('knowledge_by_question', {}))
    return {'primary_type': label(key) if key else None, 'secondary_types': [label(value) for value in snapshot.get('secondary_types', {}).get(question_id, ())], 'knowledge_points': knowledge, 'knowledge_coverage': bool(coverage.get(question_id))}
