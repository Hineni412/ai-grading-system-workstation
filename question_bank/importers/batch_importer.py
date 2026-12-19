from __future__ import annotations

import base64
import hashlib
import html
import json
import logging
import re
import sqlite3
import tempfile
from collections.abc import Callable, Mapping
from contextlib import closing, nullcontext
from copy import deepcopy
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

from docx.oxml import parse_xml
from docx.oxml.ns import qn
from lxml.etree import XMLSyntaxError

from question_bank.database.schema import connect, initialize_database
from question_bank.document_pipeline.contracts import TextLayerState
from question_bank.importers.docx_importer import import_docx
from question_bank.importers.mineru_parse import normalize_ocr_blanks, parse_pdf_full
from question_bank.importers.pdf_importer import embedded_text_usable, import_pdf
from question_bank.importers.types import ExtractedDocument
from question_bank.parsers.paper_markup import rich_blocks_plain_text
from question_bank.parsers.paper_numbering import (
    question_number_key,
    split_answer_text,
    ANSWER_HEADING,
    IMAGE_MARKER,
    MAIN_QUESTION_MARKER,
    PAREN_QUESTION_MARKER,
    boundary_text,
)
from question_bank.parsers.paper_text import (
    ANSWER_CONTENT_LABEL,
    ParsedPaperText,
    ParsedQuestion,
    parse_paper_text,
    parse_question_range,
    question_in_range,
)
from question_bank.parsers.type_detector import (
    ESSAY_SUBTYPE_TAG, RepeatedQuestionNumberError, question_section_type,
    question_type_from_rubric, validate_section_numbering,
)
from question_bank.parsers.word_rich_content import (
    map_rich_content_by_number,
    partition_ambiguous_floating_images,
    rich_question_positions as _rich_question_positions,
    split_word_question_paragraphs,
    warn_ambiguous_floating_images,
    without_picture_paths as _without_picture_paths,
)
from question_bank.services.duplicate_analysis_copy_service import (
    answers_conflict,
    ensure_content_index,
    exact_question_key,
    record_paper_occurrence,
    upsert_content_index,
)
from question_bank.services.question_identity import SameQuestionIndex
from question_bank.services.import_notes import import_notes, write_notes
from question_bank.services.rich_content_service import save_question_rich_content
from question_bank.services.similarity_service import (
    QuestionTextProfile,
    WordingCandidateIndex,
    profiled_text_similarity,
    question_text_profile,
)
from question_bank.services.source_paper_archive_service import archive_source_paper
from question_bank.services.stem_printing import clean_stem_blocks, prepare_stem_for_import

if TYPE_CHECKING:
    from question_bank.document_pipeline.pipeline import QuestionDocumentPipeline


LOGGER = logging.getLogger(__name__)
SUPPORTED_PAPER_SUFFIXES = {".pdf", ".docx"}
_DUPLICATE_NORMALIZE = re.compile(r"[\s\u3000，。！？；：、,.!?;:（）()【】\[\]{}《》<>“”\"'`~·…—_\-]+")

_MARKDOWN_HEADING = re.compile(r"(?m)^[ \t]{0,3}#{1,6}[ \t]+")
# MinerU 裁图固定 200dpi；落盘时给 JPEG/PNG 补上 dpi 元数据。
_MINERU_IMAGE_DPI = 200
# 装饰小图丢弃阈值：0.4 英寸 * 200dpi 的面积、任一边 40px。
_DECORATIVE_IMAGE_MIN_AREA_PX = int(0.4 * _MINERU_IMAGE_DPI) ** 2
_DECORATIVE_IMAGE_MIN_SIDE_PX = 40
# 图注行：紧跟 [[IMAGE:]] 行、去空白后整行命中且不超过 12 字。
_IMAGE_CAPTION_LINE = re.compile(
    r"^(?:第\s*\d+\s*题\s*图?|图\s*\d+|实物图|示意图|变式题图|第\s*\d+\s*题)$"
)
_IMAGE_CAPTION_MAX_LEN = 12
_BARE_LATEX_COMMAND = re.compile(r"\\[A-Za-z]{2,}")
_CJK_CHAR = re.compile(r"[一-鿿]")
_BARE_LATEX_CJK_LIMIT = 4

# MinerU Markdown 中的图片引用：![](data:image/…;base64,…) 或 ![](文件路径)。
_MARKDOWN_IMAGE = re.compile(r"!\[(?P<alt>[^\]]*)\]\((?P<src>[^)\s]+)\)")
_DATA_URI_MIME_EXT = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/gif": ".gif",
    "image/webp": ".webp",
    "image/bmp": ".bmp",
}


def _pdf_text_layer_covers_all_pages(path: Path) -> bool:
    """每一页都有实质文字层才算全覆盖；扫描页/纯图页返回 0 字符。"""
    try:
        import fitz

        document = fitz.open(path)
        try:
            return all(
                len(str(page.get_text() or "").strip()) >= 10 for page in document
            )
        finally:
            document.close()
    except Exception:
        return False


def _materialize_markdown_images(
    text: str, image_dir: Path | None, *, data_root: Path | None = None,
) -> tuple[str, list[str]]:
    """把 Markdown 图片引用落盘并改写成题库通用的 [[IMAGE:path]] 标记。"""
    saved: list[str] = []
    if image_dir is None:
        return text, saved

    def _replace(match: re.Match[str]) -> str:
        src = match.group("src").strip()
        try:
            if src.startswith("data:"):
                header, _, payload = src.partition(",")
                mime = header[5:].split(";")[0].strip().lower()
                ext = _DATA_URI_MIME_EXT.get(mime, ".png")
                blob = base64.b64decode(payload)
            else:
                source_path = Path(src)
                if not source_path.is_file():
                    return match.group(0)
                blob = source_path.read_bytes()
                ext = source_path.suffix.lower() or ".png"
            if not blob:
                return match.group(0)
            normalized_blob = _stamped_image_blob(blob, ext)
            if normalized_blob is None:
                # 装饰小图（图标/分隔符）：不落盘、不保留标记。
                return ""
            blob, ext = normalized_blob
            digest = hashlib.sha1(blob).hexdigest()[:12]
            output_path = image_dir / f"mineru_{digest}{ext}"
            image_dir.mkdir(parents=True, exist_ok=True)
            if not output_path.exists():
                from backend.files.storage_ledger import track_storage_paths
                with track_storage_paths(data_root, output_path) if data_root is not None else nullcontext():
                    output_path.write_bytes(blob)
            saved.append(str(output_path))
            alt = re.sub(r"[\[\]|]", " ", (match.group("alt") or "").strip())
            alt = re.sub(r"\s+", " ", alt).strip()
            if alt:
                return f"[[IMAGE:{output_path}|caption={alt}]]"
            return f"[[IMAGE:{output_path}]]"
        except Exception:
            return match.group(0)

    return _MARKDOWN_IMAGE.sub(_replace, text), saved


def _stamped_image_blob(blob: bytes, ext: str) -> tuple[bytes, str] | None:
    """重存图片并写入 MinerU 裁图的 200dpi 元数据；装饰小图返回 None。

    PIL 打不开时原样保留（不做尺寸判断）。
    """
    try:
        import io

        from PIL import Image
    except Exception:
        return blob, ext
    try:
        with Image.open(io.BytesIO(blob)) as image:
            image.load()
            width_px, height_px = image.size
            if (
                width_px * height_px < _DECORATIVE_IMAGE_MIN_AREA_PX
                or min(width_px, height_px) < _DECORATIVE_IMAGE_MIN_SIDE_PX
            ):
                return None
            image_format = image.format
            buffer = io.BytesIO()
            if image_format == "JPEG" and image.mode not in ("L", "RGB", "CMYK"):
                image = image.convert("RGB")
            if image_format:
                image.save(buffer, format=image_format, dpi=(_MINERU_IMAGE_DPI, _MINERU_IMAGE_DPI))
            else:
                image.save(buffer, format="PNG", dpi=(_MINERU_IMAGE_DPI, _MINERU_IMAGE_DPI))
                ext = ".png"
            return buffer.getvalue(), ext
    except Exception:
        return blob, ext


def _caption_line_text(line: str) -> str | None:
    collapsed = re.sub(r"\s+", "", str(line or ""))
    if not collapsed or len(collapsed) > _IMAGE_CAPTION_MAX_LEN:
        return None
    return collapsed if _IMAGE_CAPTION_LINE.match(collapsed) else None


def _merge_image_caption_lines(text: str) -> str:
    """把紧邻 [[IMAGE:]] 行的图注行折进标记的 |caption= 后缀；孤立图注删除。"""
    lines = str(text or "").splitlines()
    result: list[str] = []
    index = 0
    while index < len(lines):
        caption = _caption_line_text(lines[index])
        if caption is None:
            result.append(lines[index])
            index += 1
            continue
        following = index + 1
        while following < len(lines) and not lines[following].strip():
            following += 1
        merged = False
        if following < len(lines):
            marker = IMAGE_MARKER.fullmatch(lines[following].strip())
            if marker is not None and marker.group("caption") is None:
                result.append(
                    f"[[IMAGE:{marker.group('path').strip()}|caption={caption}]]"
                )
                index = following + 1
                merged = True
        if not merged:
            previous = len(result) - 1
            while previous >= 0 and not result[previous].strip():
                previous -= 1
            if previous >= 0:
                marker = IMAGE_MARKER.fullmatch(result[previous].strip())
                if marker is not None and marker.group("caption") is None:
                    result[previous] = (
                        f"[[IMAGE:{marker.group('path').strip()}|caption={caption}]]"
                    )
                    merged = True
        index += 1
    return "\n".join(result)


def _wrap_bare_latex_lines(text: str) -> str:
    """一行含 LaTeX 命令但没有 $ 定界符时整行包成 $...$（正文行除外）。"""
    wrapped: list[str] = []
    for line in str(text or "").splitlines():
        stripped = line.strip()
        if (
            stripped
            and "$" not in stripped
            and _BARE_LATEX_COMMAND.search(stripped)
            and len(_CJK_CHAR.findall(stripped)) < _BARE_LATEX_CJK_LIMIT
        ):
            wrapped.append(f"${stripped}$")
        else:
            wrapped.append(line)
    return "\n".join(wrapped)


def _normalize_mineru_formulas(text: str) -> str:
    """MinerU 公式归一化：多行 $$..$$ 折成单行，$$..$$ 统一为行内 $..$。"""
    normalized = re.sub(
        r"\$\$\s*\n([^$]+?)\n\s*\$\$",
        lambda match: "$" + " ".join(match.group(1).split()) + "$",
        str(text or ""),
    )
    normalized = re.sub(r"\$\$([^$\n]+?)\$\$", r"$\1$", normalized)
    return _wrap_bare_latex_lines(normalized)


@dataclass(frozen=True)
class ScannedPaper:
    source_file: str
    file_type: str
    metadata: PaperMetadata = field(default_factory=lambda: PaperMetadata())
    title: str | None = None
    as_paper: bool = False


@dataclass(frozen=True)
class PaperMetadata:
    year: str | None = None
    province: str | None = None
    city: str | None = None
    district: str | None = None
    exam_type: str | None = None
    grade: str | None = None
    semester: str | None = None
    textbook_version: str | None = None


@dataclass(frozen=True)
class PaperImportFileResult:
    source_file: str
    status: str
    question_count: int = 0
    answer_match_count: int = 0
    questions_needing_review: int = 0
    review_reasons: tuple[str, ...] = ()
    message: str | None = None
    paper_id: int | None = None
    exact_duplicate_count: int = 0
    analysis_reused_count: int = 0
    exact_duplicates: tuple[dict[str, Any], ...] = ()
    near_duplicate_hints: tuple[dict[str, Any], ...] = ()

    @property
    def imported(self) -> bool:
        return self.paper_id is not None and self.status in {"imported", "needs_review"}

    @property
    def completed(self) -> bool:
        return self.imported or self.status == "auxiliary" or (self.paper_id is not None and self.status == "duplicate")


@dataclass(frozen=True)
class BatchImportResult:
    files: list[PaperImportFileResult]
    imported_papers: int
    question_count: int
    answer_match_count: int
    questions_needing_review: int
    skipped_duplicate_files: int
    failed_files: int
    exact_duplicate_count: int = 0
    analysis_reused_count: int = 0
    exact_duplicates: tuple[dict[str, Any], ...] = ()
    near_duplicate_hints: tuple[dict[str, Any], ...] = ()


@dataclass
class _WordingIndex:
    questions: list[dict[str, Any]]
    _wording_index: WordingCandidateIndex | None = field(default=None, init=False, repr=False)

    def candidates(self, profile: QuestionTextProfile) -> list[tuple[int, float]]:
        if self._wording_index is None:
            for candidate in self.questions:
                candidate["profile"] = question_text_profile(candidate["question_text"])
            self._wording_index = WordingCandidateIndex([item["profile"] for item in self.questions])
        return self._wording_index.candidates(profile)


def _load_near_duplicate_questions(conn: sqlite3.Connection, question_ids: set[int] | None = None) -> list[dict[str, Any]]:
    if question_ids is not None and not question_ids:
        return []
    selected = "AND q.id IN (SELECT value FROM json_each(?))" if question_ids is not None else ""
    parameters = (json.dumps(sorted(question_ids)),) if question_ids is not None else ()
    return [
        {"id": int(row["id"]), **{name: str(row[name] or "") for name in
         ("question_text", "question_type", "question_number", "paper_title")}}
        for row in conn.execute(
            """SELECT q.id, q.question_text, q.question_type, q.question_number, p.title AS paper_title
               FROM questions q LEFT JOIN papers p ON p.id = q.paper_id
               WHERE COALESCE(q.is_deleted, 0) = 0
                 AND COALESCE(p.import_status, '') <> 'deleted' """ + selected + " ORDER BY q.id", parameters)
    ]


def _near_duplicate_hint(
    question: ParsedQuestion,
    index: _WordingIndex,
    *,
    profile: QuestionTextProfile | None = None,
) -> dict[str, Any] | None:
    text = str(question.question_text or "")
    if not text.strip():
        return None
    new_type = str(question.question_type or "")
    best: dict[str, Any] | None = None
    profile = profile if profile is not None else question_text_profile(text)
    best_position = len(index.questions)
    for position, upper_bound in index.candidates(profile):
        threshold = max(0.7, float(best["similarity"]) if best else 0.7)
        if upper_bound < threshold - 0.00005:
            break
        candidate = index.questions[position]
        candidate_type = str(candidate["question_type"])
        candidate_text = str(candidate["question_text"])
        score = profiled_text_similarity(profile, candidate["profile"])
        if score < 0.7:
            continue
        if best is None or score > float(best["similarity"]) or (score == float(best["similarity"]) and position < best_position):
            best_position = position
            math_tokens = lambda value: re.findall(r"\d+(?:\.\d+)?|[+\-−×÷=<>≤≥≠]", re.sub(r"\[\[IMAGE:.*?\]\]", "", value))
            changed_conditions = math_tokens(text) != math_tokens(candidate_text)
            best = {
                "question_number": question.question_number,
                "matched_question_id": int(candidate["id"]),
                "matched_paper_title": str(candidate["paper_title"]),
                "matched_question_number": str(candidate.get("question_number") or ""),
                "similarity": score,
                "high": score >= 0.9,
                "match_kind": "variant" if changed_conditions else "suspected",
                "requires_review": True,
                "reason": ("数字或运算条件不同，保留为不同题目" if changed_conditions else "题面相似，需核对条件、选项及图片") + ("；题型标注不同" if new_type and candidate_type != new_type else ""),
            }
    return best


def _attach_duplicate_projection(conn: sqlite3.Connection, db_path: Path, data_root: Path) -> bool:
    from question_bank.services.question_projection import attach_projection
    from question_bank.services.question_read_service import QuestionBankSnapshotUnavailable

    try:
        attach_projection(conn, db_path, data_root)
        return conn.execute("""SELECT COUNT(*) FROM proj.sqlite_master WHERE type='table' AND name IN (
            'question_original_identity', 'question_wording_profile', 'question_wording_character'
        )""").fetchone()[0] == 3
    except (QuestionBankSnapshotUnavailable, sqlite3.OperationalError):
        return False


def _paper_near_duplicate_hints(conn: sqlite3.Connection, questions: list[ParsedQuestion], *,
                                projected: bool) -> list[dict[str, Any]]:
    from question_bank.services.question_projection import wording_candidate_ids

    profiles = [question_text_profile(item.question_text) for item in questions]
    if not any(profile.normalized for profile in profiles):
        return []
    question_ids = None
    if projected:
        question_ids = {qid for group in wording_candidate_ids(conn, profiles) for qid in group}
    index = _WordingIndex(_load_near_duplicate_questions(conn, question_ids))
    if not index.questions:
        return []
    return [hint for question, profile in zip(questions, profiles, strict=True)
            if (hint := _near_duplicate_hint(question, index, profile=profile)) is not None]


def scan_paper_folder(folder: str | Path) -> list[ScannedPaper]:
    root = Path(folder).expanduser()
    if not root.exists() or not root.is_dir():
        return []
    return [
        ScannedPaper(
            source_file=str(path),
            file_type=path.suffix.lower().lstrip("."),
            metadata=infer_metadata_from_filename(path.name),
        )
        for path in sorted(root.iterdir(), key=lambda item: item.name.lower())
        if path.is_file() and _is_supported_paper(path)
    ]


def import_paper_folder(
    folder: str | Path,
    db_path: str | Path,
    *,
    metadata: PaperMetadata,
    question_range: str | None = None,
) -> BatchImportResult:
    return import_scanned_papers(
        scan_paper_folder(folder),
        db_path,
        default_metadata=metadata,
        question_range=question_range,
    )


def import_scanned_papers(
    scanned_papers: list[ScannedPaper],
    db_path: str | Path,
    *,
    default_metadata: PaperMetadata | None = None,
    question_range: str | None = None,
    data_root: str | Path | None = None,
    raw_papers_dir: str | Path | None = None,
    archive_sources: bool = True,
    asset_overrides: list[dict[str, Any]] | None = None,
    type_overrides: Mapping[str, str] | None = None,
    confirmed_duplicates: Mapping[str, int | None] | None = None,
    source_answers: Mapping[str, dict[str, Any]] | None = None,
    document_pipeline: QuestionDocumentPipeline | None = None,
    full_parser: Callable[[Path], str | None] | None = None,
) -> BatchImportResult:
    database_path = Path(db_path)
    # Existing teacher-governed identities must not block an ordinary paper
    # import. Preserve them and skip only the conflicting builtin seed.
    initialize_database(
        database_path,
        preserve_governed_conflicts=True,
    )
    rich_content_directory = _rich_content_root_for_database(
        database_path,
        data_root=data_root,
        raw_papers_dir=raw_papers_dir,
    )
    asset_directory = _asset_root_for_database(
        database_path,
        data_root=data_root,
        raw_papers_dir=raw_papers_dir,
    )
    file_results: list[PaperImportFileResult] = []
    with connect(database_path) as conn:
        ensure_content_index(conn, data_root=rich_content_directory.parent.parent)

    for scanned in scanned_papers:
        original_path = Path(scanned.source_file)
        try:
            if not scanned.as_paper and not source_answers:
                from .paper_roles import document_role, ROLE_LABELS
                role = document_role(original_path, scanned.title or original_path.stem)
                if role != "paper":
                    file_results.append(PaperImportFileResult(
                        str(original_path), "auxiliary", message=ROLE_LABELS[role]))
                    continue
            if archive_sources:
                archived = archive_source_paper(
                    original_path,
                    data_root=data_root,
                    raw_papers_dir=raw_papers_dir,
                )
                physical_path = archived.physical_path
                stored_source_file = archived.stored_path
            else:
                physical_path = original_path
                stored_source_file = str(original_path)
            file_results.append(
                _import_scanned_paper(
                    physical_path,
                    database_path,
                    stored_source_file=stored_source_file,
                    source_title=scanned.title or original_path.stem,
                    as_paper=scanned.as_paper,
                    metadata=_merge_metadata(default_metadata or PaperMetadata(), scanned.metadata),
                    question_range=question_range,
                    rich_content_root=rich_content_directory,
                    asset_root=asset_directory,
                    asset_overrides=asset_overrides,
                    type_overrides=type_overrides,
                    confirmed_duplicates=confirmed_duplicates,
                    source_answers=source_answers,
                    document_pipeline=document_pipeline,
                    full_parser=full_parser,
                )
            )
        except Exception as exc:
            LOGGER.exception("Failed to import local paper %s", original_path)
            file_results.append(
                PaperImportFileResult(
                    source_file=str(original_path),
                    status="failed",
                    message=str(exc),
                )
            )

    return BatchImportResult(
        files=file_results,
        imported_papers=sum(item.imported for item in file_results),
        question_count=sum(item.question_count for item in file_results),
        answer_match_count=sum(item.answer_match_count for item in file_results),
        questions_needing_review=sum(item.questions_needing_review for item in file_results),
        skipped_duplicate_files=sum(1 for item in file_results if item.status == "duplicate"),
        failed_files=sum(1 for item in file_results if item.status in {"failed", "no_questions"}),
        exact_duplicate_count=sum(item.exact_duplicate_count for item in file_results),
        analysis_reused_count=sum(item.analysis_reused_count for item in file_results),
        exact_duplicates=tuple(
            entry for item in file_results for entry in item.exact_duplicates
        ),
        near_duplicate_hints=tuple(
            hint for item in file_results for hint in item.near_duplicate_hints
        ),
    )


def infer_metadata_from_filename(filename: str) -> PaperMetadata:
    text = Path(filename).stem
    year_match = re.search(r"(20\d{2})", text)
    year = year_match.group(1) if year_match else None
    province = _infer_province(text)
    city = _infer_city(text)
    district = _infer_district(text)
    exam_type = _infer_exam_type(text)
    grade = _infer_grade(text) or ("九年级" if exam_type == "中考" else None)
    semester = _infer_semester(text)
    return PaperMetadata(
        year=year,
        province=province,
        city=city,
        district=district,
        exam_type=exam_type,
        grade=grade,
        semester=semester,
    )


def _import_scanned_paper(
    path: Path,
    db_path: Path,
    *,
    stored_source_file: str | None = None,
    source_title: str | None = None,
    as_paper: bool = False,
    metadata: PaperMetadata,
    question_range: str | None,
    rich_content_root: Path | None = None,
    asset_root: Path | None = None,
    asset_overrides: list[dict[str, Any]] | None = None,
    type_overrides: Mapping[str, str] | None = None,
    confirmed_duplicates: Mapping[str, int | None] | None = None,
    source_answers: Mapping[str, dict[str, Any]] | None = None,
    document_pipeline: QuestionDocumentPipeline | None = None,
    full_parser: Callable[[Path], str | None] | None = None,
) -> PaperImportFileResult:
    source_value = stored_source_file or str(path)
    fingerprint = _file_fingerprint(path)
    legacy_image_names: dict[str, str] = {}
    reuse_legacy_assets = False
    if source_answers:
        with connect(db_path) as conn:
            reuse_legacy_assets = conn.execute(
                "SELECT 1 FROM papers WHERE source_file=? AND COALESCE(import_status, '') <> 'deleted' LIMIT 1",
                (source_value,),
            ).fetchone() is not None
    answers = _materialize_source_answers(
        source_answers or {}, asset_root, legacy_image_names, reuse_legacy_assets=reuse_legacy_assets,
    )
    companion_identity = {
        number: {key: value for key, value in entry.items() if key not in {"pdf_question", "source_question", "word_image_decisions"}}
        for number, entry in answers.items()
        if "answer_blocks" in entry and (not ({"pdf_question", "source_question"} & entry.keys())
                                         or (source_answers or {})[number].get("source_file"))
    }
    if decisions := next((entry["word_image_decisions"] for entry in answers.values() if entry.get("word_image_decisions")), None):
        companion_identity["word_image_decisions"] = decisions
    if companion_identity:
        # The same paper with a different supplied solution is a distinct input.
        identity = json.dumps(companion_identity, ensure_ascii=False, sort_keys=True)
        identity = identity.replace(json.dumps(str(asset_root), ensure_ascii=False)[1:-1], "question_bank/extracted_images")
        if legacy_image_names:
            identity = re.sub(r"answer_[0-9a-f]{64}\.png",
                              lambda match: legacy_image_names.get(match[0], match[0]), identity)
        fingerprint = hashlib.sha256(f"{fingerprint}\n{identity}".encode("utf-8")).hexdigest()
    with connect(db_path) as conn:
        collision = _find_paper_collision(
            conn,
            fingerprint=fingerprint,
            source_file=source_value,
            source_title=source_title,
        )
        if collision is not None:
            paper_id, _is_deleted = collision
            return PaperImportFileResult(
                source_file=source_value,
                status="duplicate",
                paper_id=paper_id,
                message="paper already imported",
            )

    located_blocks = [material for entry in answers.values()
                      if (material := entry.get("pdf_question") or (entry.get("source_question") if not asset_overrides else None))]
    if located_blocks:
        # The exam source already owns these exact pixels, including OCR/coloured layers.
        pages = [rect["page"] for block in located_blocks for rect in block.get("pdf_regions", [])]
        extracted = ExtractedDocument(str(path), f"{min(pages)}-{max(pages)}" if pages else "document", "")
    else:
        extracted = _extract_paper(
            path, asset_root=asset_root, document_pipeline=document_pipeline, full_parser=full_parser,
            operation_id=f"import-{fingerprint}" if fingerprint else None,
            read_material=True,
        )
        if asset_overrides:
            extracted = apply_asset_overrides(extracted, asset_overrides)
        if extracted.ocr_applied and not as_paper and not source_answers:
            from .paper_roles import classify_text, ROLE_LABELS
            role = classify_text(extracted.text, source_title or "")
            if role != "paper":
                return PaperImportFileResult(source_value, "auxiliary", message=ROLE_LABELS[role])
    layout_warnings = []
    if path.suffix.lower() == ".pdf" and not located_blocks and not extracted.ocr_applied:
        from backend.document_parsing.rubric_auto_cropper import (
            extract_pdf_question_images, locate_pdf_question_regions, parse_pdf_question_blocks,
        )
        layout = extracted.pdf_layout or {}
        paper_pdf = layout.get("question_pdf") or path.read_bytes()
        regions = locate_pdf_question_regions(paper_pdf, layout_pages=layout.get("pages"))
        # These are preview boundaries, never approval for paid analysis.
        # Collect evidence only in the bank import path. Keep the original PDF.
        layout_warnings.extend(regions["issues"])
        located_blocks = parse_pdf_question_blocks(regions)
        ambiguous_key = any("答案未覆盖" in reason for b in located_blocks
                            for reason in b.get("pdf_layout_issues", ()))
        from backend.document_parsing.pdf_material import read_pdf_material
        positions, table_numbers = {}, set()
        assets = extract_pdf_question_images(paper_pdf, located_blocks, question_regions=regions,
                                             crop_positions=positions, answer_table_numbers=table_numbers)
        def store_pdf_image(qid, role, index, data):
            return _store_source_image(data, asset_root, role, ".png")
        for block in located_blocks:
            qid = block["question_id"]
            if not assets.get(qid, {}).get("question"):
                block.setdefault("pdf_layout_issues", []).append(f"第 {qid[1:]} 题未取得题面裁图，请对照原页。")
            block["pdf_regions"] = positions.get(qid, {})
            if layout.get("answer_pdf") and block["pdf_regions"].get("question"):
                block["pdf_regions"]["answer"] = positions[qid]["question"]
        read_pdf_material(paper_pdf, located_blocks, "question", store_pdf_image, recognized=layout.get("material_pages"))
        read_pdf_material(layout.get("answer_pdf") or paper_pdf, located_blocks, "answer", store_pdf_image,
                          table_numbers=table_numbers, recognized=layout.get(
                              "answer_material_pages" if layout.get("answer_pdf") else "material_pages"))
        for block in located_blocks:
            if ambiguous_key or any("答案表无法定位" in msg
                   for msg in block.get("pdf_layout_issues", ())):
                # Do not bind an unreadable answer cell to a guessed question.
                block.pop("answer_blocks", None)
                block.pop("answer_text", None)
                block.pop("analysis", None)
            if block.get("answer_blocks"):
                try:
                    frozen = _freeze_source_answer_blocks(block["answer_blocks"])
                except ValueError:
                    # Keep the extracted runs when conversion to Word math fails.
                    frozen = block["answer_blocks"]
                    n = block["question_id"][1:]
                    block.setdefault("pdf_layout_issues", []).append(f"第 {n} 题答案公式未完整转换，已保留提取内容。")
                answers.setdefault(block["question_id"][1:], {"answer_text": block["answer_text"],
                    "answer_blocks": frozen})
    if not source_answers and not located_blocks:
        extracted = _continuous_section_numbers(extracted, layout_warnings)
    located_types = {block["question_id"][1:]: bank_type for block in located_blocks
                     if (bank_type := question_type_from_rubric(block.get("question_type")))}
    parsed = parse_paper_text(
        extracted.text,
        source_file=source_value,
        page_range=extracted.page_range,
        question_range=question_range,
        has_images=extracted.has_images,
        needs_image_review=extracted.needs_image_review,
        image_paths=extracted.image_paths,
        # 提取层推断的题型（彩色答案层）先填，调用方显式覆盖优先。
        type_overrides={**located_types, **extracted.type_overrides, **dict(type_overrides or {})},
        # OCR/MinerU 路径保留 [[IMAGE:]] 标记在题文内，保住图片的原位置。
        keep_image_markers=extracted.ocr_applied or any(b.get("question_blocks") for b in located_blocks),
        ocr_noise=extracted.ocr_applied,
        located_blocks=located_blocks if located_blocks and not extracted.ocr_applied else None,
        infer_question_types=not source_answers,
    )
    unassigned = (extracted.pdf_layout or {}).get("unassigned_answers") or []
    if extracted.ocr_applied:
        # 教辅扫描件常把答案/解析印在题干里，入库前再切一次。
        parsed = _split_inline_teacher_answers(parsed)
    snapshot = extracted.document_snapshot
    needs_ocr_review = extracted.ocr_applied or (
        snapshot is not None
        and any(
            page.text_layer_state == TextLayerState.LOCAL_OCR for page in snapshot.pages
        )
    )
    if not parsed.questions:
        return PaperImportFileResult(
            source_file=source_value,
            status="needs_ocr" if extracted.needs_ocr else "no_questions",
            review_reasons=parsed.review_reasons,
        )
    # An exact match in a different paper is saved as an occurrence.
    # Looser matches are reported in the import result.
    try:
        rich_content = map_rich_content_by_number(
            getattr(extracted, "rich_paragraphs", []), source_file=source_value,
        )
    except RepeatedQuestionNumberError as exc:
        if source_answers:
            raise
        # A second rich answer with the same number cannot safely replace
        # the text parser's result. Keep the full archive available.
        rich_content = {"question": {}, "answer": {}}
        layout_warnings.append(str(exc))
    printed_numbers = {question_number_key(q.question_number): q.question_number for q in parsed.questions}
    matched_answers = {}
    for number, entry in answers.items():
        printed = printed_numbers.get(question_number_key(number), number)
        if printed in matched_answers and matched_answers[printed] != entry:
            if source_answers:
                raise ValueError(f"第 {printed} 题有两份不同的配套答案，请核对。")
            layout_warnings.append(f"第 {printed} 题有两份不同答案，已保留原卷供对照。")
            matched_answers[printed] = {}
            continue
        matched_answers[printed] = entry
    answers = matched_answers
    requested_range = parse_question_range(question_range)
    missing = {n for n in answers if question_in_range(n, requested_range)} - {
        item.question_number for item in parsed.questions}
    if missing and source_answers:
        raise ValueError(f"配套答案题号未匹配到入库题目：{', '.join(sorted(missing))}")
    if missing:
        layout_warnings.append(f"答案区编号 {'、'.join(sorted(missing))} 无对应题目。")
    for block in located_blocks:
        if block.get("question_blocks"):
            rich_content["question"][block["question_id"][1:]] = block["question_blocks"]
        elif block.get("question_image"):
            marker = f"[[IMAGE:{block['question_image']}]]"
            rich_content["question"][block["question_id"][1:]] = [{"text": marker}]
    for number, answer in answers.items():
        if "answer_blocks" in answer:
            rich_content["answer"][number] = answer["answer_blocks"]
    warned_numbers = {
        number for section in rich_content.values() for number, paragraphs in section.items()
        if any(paragraph.get("parse_warnings") for paragraph in paragraphs)
    }
    questions = []
    answer_match_count = 0
    stem_sources = {}
    for item in parsed.questions:
        # The parser still sees the original numbering and points. Compare and
        # persist the same cleaned material, including the Word representation.
        number = item.question_number
        blocks = rich_content["question"].get(number, [])
        stem, stem_sources[number] = prepare_stem_for_import(item.question_text, blocks)
        if blocks:
            rich_content["question"][number] = clean_stem_blocks(blocks)
        companion = answers.get(item.question_number)
        answer_text = companion.get("answer_text", item.answer_text) if companion else item.answer_text
        answer_present = _has_import_answer_material(
            answer_text, rich_content["answer"].get(item.question_number, []), item.question_number,
        )
        answer_match_count += answer_present
        questions.append(replace(
            item, question_text=stem,
            answer_text=answer_text if answer_present else None,
            needs_review=(not answer_present or item.review_without_missing_answer
                          or needs_ocr_review or item.question_number in warned_numbers),
        ))
    parsed = replace(parsed, questions=questions, answer_match_count=answer_match_count)
    bank_data_root = (rich_content_root or _rich_content_root_for_database(db_path)).parent.parent
    exact_keys: dict[str, str] = {}
    keyed_questions: list[tuple[ParsedQuestion, str]] = []
    duplicate_decisions = confirmed_duplicates or {}
    # Missing answers and OCR provenance still protect downstream answer use.
    # Neither alone is a reason to ask the teacher to proofread a paper.
    notes = import_notes(parsed, located_blocks, rich_content, unassigned, layout_warnings)
    notices = []
    if extracted.formula_summary:
        notices.append(extracted.formula_summary)
    if not answer_match_count:
        notices.append("未提取到配套答案")
    if notices:
        notes["info"] = " · ".join(notices)
    questions_requiring_review = {issue["number"] for issue in notes["issues"] if issue["number"]}
    for item in parsed.questions:
        key = exact_question_key(asdict(item), data_root=bank_data_root, rich_content={
            "question_blocks": rich_content["question"].get(item.question_number, []),
            "answer_blocks": rich_content["answer"].get(item.question_number, []),
        })
        exact_keys[item.question_number] = key
        keyed_questions.append((item, key))
    with closing(sqlite3.connect(db_path.resolve().as_uri() + '?mode=ro', uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute('BEGIN')
        projected = _attach_duplicate_projection(conn, db_path, bank_data_root)
        same_questions = SameQuestionIndex.load(conn, keys=exact_keys.values(), projected=projected)
        near_hints = _paper_near_duplicate_hints(conn, [
            item for item, key in keyed_questions
            if item.question_number not in duplicate_decisions and same_questions.match(key) is None
        ], projected=projected)
    import_status = "needs_review" if notes["issues"] else "imported"
    pending_rich_content: list[tuple[int, str]] = []
    pending_analysis_reuse: list[tuple[int, str]] = []

    from question_bank.services.question_projection import read_model_write_batch

    with read_model_write_batch(db_path, bank_data_root):
        with connect(db_path, update_read_models=False) as conn:
            # The source may have taken long enough to parse for another request to
            # finish importing it.  Serialize the final active-paper check and the
            # insert so retries and concurrent workers still create at most one new
            # active paper.  Deleted papers intentionally do not participate: a
            # teacher who uploads the same source again is starting a fresh paper.
            conn.execute("BEGIN IMMEDIATE")
            collision = _find_paper_collision(
                conn,
                fingerprint=fingerprint,
                source_file=source_value,
                source_title=source_title,
            )
            if collision is not None:
                paper_id, _is_deleted = collision
                return PaperImportFileResult(
                    source_file=source_value,
                    status="duplicate",
                    paper_id=paper_id,
                    message="paper already imported",
                )
            # Recheck under the write lock so concurrent imports remain visible.
            same_questions = SameQuestionIndex.load(
                conn, keys=exact_keys.values(), data_root=bank_data_root,
                projected=_attach_duplicate_projection(conn, db_path, bank_data_root),
            )
            paper_cursor = conn.execute(
                """
                INSERT INTO papers (
                    title, source_file, year, province, city, district, exam_type, grade, semester,
                    textbook_version, import_status, content_fingerprint
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    source_title or path.stem,
                    source_value,
                    _clean_optional(metadata.year),
                    _clean_optional(metadata.province),
                    _clean_optional(metadata.city),
                    _clean_optional(metadata.district),
                    _clean_optional(metadata.exam_type),
                    _clean_optional(metadata.grade),
                    _clean_optional(metadata.semester),
                    _clean_optional(metadata.textbook_version),
                    import_status,
                    fingerprint,
                ),
            )
            paper_id = int(paper_cursor.lastrowid)
            for item in parsed.questions:
                key = exact_keys[item.question_number]
                raw_confirmed = duplicate_decisions.get(item.question_number)
                confirmed_bank_id: int | None = None
                if raw_confirmed is not None:
                    try:
                        confirmed_bank_id = int(raw_confirmed)
                    except (TypeError, ValueError):
                        confirmed_bank_id = None
                    if confirmed_bank_id is not None and conn.execute(
                        "SELECT 1 FROM questions WHERE id=? AND COALESCE(is_deleted,0)=0",
                        (confirmed_bank_id,),
                    ).fetchone() is None:
                        # A stale decision falls back to the normal match-and-insert path.
                        confirmed_bank_id = None
                if confirmed_bank_id is not None:
                    near_hints[:] = [
                        hint for hint in near_hints
                        if hint["question_number"] != item.question_number
                    ]
                    record_paper_occurrence(
                        conn,
                        paper_id=paper_id,
                        question_id=confirmed_bank_id,
                        question_number=item.question_number,
                        signature=key,
                    )
                    pending_analysis_reuse.append((confirmed_bank_id, item.question_number))
                    continue
                confirmed_different = item.question_number in duplicate_decisions and raw_confirmed is None
                match = None if confirmed_different else same_questions.match(key)
                source_id = match.question_id if match is not None else None
                answer_conflict = False
                if source_id is not None and item.answer_text:
                    source_row = conn.execute(
                        """SELECT q.answer_text, q.question_number, p.title AS paper_title
                           FROM questions q LEFT JOIN papers p ON p.id = q.paper_id
                           WHERE q.id=?""",
                        (source_id,),
                    ).fetchone()
                    if source_row and answers_conflict(source_row[0], item.answer_text, data_root=bank_data_root,
                                                       question_type=item.question_type):
                        answer_conflict = True
                        questions_requiring_review.add(item.question_number)
                        notes["issues"].append({"number": item.question_number,
                            "message": f"第 {item.question_number} 题与库中同题的答案不同，已分别保留。",
                            "page": notes["pages"].get(item.question_number, 0)})
                        near_hints.append({
                            "question_number": item.question_number,
                            "matched_question_id": source_id,
                            "matched_paper_title": str(source_row["paper_title"] or ""),
                            "matched_question_number": str(source_row["question_number"] or ""),
                            "similarity": 1.0, "high": True,
                            "match_kind": "answer_conflict", "requires_review": True,
                            "reason": "题面相同但答案文本不同，保留两个来源并等待核对",
                        })
                        source_id = None
                if source_id is not None:
                    # Determined reuse: keep this paper's number as an occurrence
                    # record instead of inserting a second canonical question row.
                    near_hints[:] = [hint for hint in near_hints if hint["question_number"] != item.question_number]
                    record_paper_occurrence(
                        conn,
                        paper_id=paper_id,
                        question_id=source_id,
                        question_number=item.question_number,
                        signature=key,
                    )
                    pending_analysis_reuse.append((source_id, item.question_number))
                    continue
                question_cursor = conn.execute(
                    """
                    INSERT INTO questions (
                        paper_id, question_number, question_type, question_text, answer_text, source_file,
                        page_range, image_paths, needs_review, has_images, needs_image_review
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        paper_id,
                        item.question_number,
                        item.question_type,
                        item.question_text,
                        _clean_optional(item.answer_text),
                        item.source_file,
                        item.page_range,
                        json.dumps(item.image_paths, ensure_ascii=False),
                        int(item.needs_review or answer_conflict or item.question_number in questions_requiring_review),
                        int(item.has_images),
                        int(item.needs_image_review),
                    ),
                )
                question_id = int(question_cursor.lastrowid)
                for hint in near_hints:
                    if hint["question_number"] == item.question_number:
                        hint["question_id"] = question_id
                if item.essay_subtype:
                    # 解答题子类标签与题目同事务写入；confidence 0.8 表示规则
                    # 猜测、低于人工确认，source 标注来自题型检测器。
                    conn.execute(
                        """
                        INSERT INTO question_tags (
                            question_id, tag_type, tag_value, confidence, source, model_name
                        ) VALUES (?, ?, ?, 0.8, 'type_detector', NULL)
                        """,
                        (question_id, ESSAY_SUBTYPE_TAG, item.essay_subtype),
                    )
                if key:
                    # New canonical question: persist its identity key so later
                    # batches match it without recomputing image content.
                    upsert_content_index(conn, question_id=question_id, key=key)
                    same_questions.register(key, question_id)
                pending_rich_content.append((question_id, item.question_number))
            if import_status == "imported" and questions_requiring_review:
                import_status = "needs_review"
                conn.execute("UPDATE papers SET import_status=? WHERE id=?", (import_status, paper_id))
            if notes["issues"] or notes["pages"] or notes.get("info"):
                try:
                    write_notes(bank_data_root, paper_id, notes)
                except OSError:
                    LOGGER.warning("Could not save optional review notes for paper %s", paper_id)
            conn.commit()

        for question_id, number in pending_rich_content:
            try:
                save_question_rich_content(
                    question_id,
                    question_blocks=rich_content["question"].get(number, []),
                    answer_blocks=rich_content["answer"].get(number, []),
                    root=rich_content_root or _rich_content_root_for_database(db_path),
                    **stem_sources[number],
                )
            except OSError:
                LOGGER.exception("Failed to save rich question content for question %s", question_id)

    # Reused occurrences share the canonical question's analysis products
    # directly; count how many actually carry usable analysis.
    analysis_reused_count = 0
    matched_lookup: dict[int, dict[str, str]] = {}
    if pending_analysis_reuse:
        source_ids = sorted({source_id for source_id, _ in pending_analysis_reuse})
        with connect(db_path) as conn:
            placeholders = ",".join(
                "?" for _ in source_ids
            )
            analysed = {
                int(row["question_id"])
                for row in conn.execute(
                    f"""SELECT DISTINCT question_id FROM question_tags
                        WHERE question_id IN ({placeholders})
                        UNION
                        SELECT DISTINCT question_id FROM question_solution_evidence_versions
                        WHERE question_id IN ({placeholders})""",
                    source_ids * 2,
                ).fetchall()
            }
            matched_lookup = {
                int(row["id"]): {
                    "question_number": str(row["question_number"] or ""),
                    "paper_title": str(row["paper_title"] or ""),
                }
                for row in conn.execute(
                    f"""SELECT q.id, q.question_number, p.title AS paper_title
                        FROM questions q LEFT JOIN papers p ON p.id = q.paper_id
                        WHERE q.id IN ({placeholders})""",
                    source_ids,
                ).fetchall()
            }
        analysis_reused_count = sum(
            1 for source_id, _ in pending_analysis_reuse if source_id in analysed
        )
    return PaperImportFileResult(
        source_file=source_value,
        status=import_status,
        paper_id=paper_id,
        question_count=len(parsed.questions),
        answer_match_count=parsed.answer_match_count,
        questions_needing_review=len(questions_requiring_review),
        review_reasons=tuple(issue["message"] for issue in notes["issues"]),
        message=notes.get("info"),
        exact_duplicate_count=len(pending_analysis_reuse),
        analysis_reused_count=analysis_reused_count,
        exact_duplicates=tuple(
            {
                "question_number": number,
                "matched_question_id": bank_id,
                "matched_paper_title": matched_lookup.get(bank_id, {}).get("paper_title", ""),
                "matched_question_number": matched_lookup.get(bank_id, {}).get("question_number", ""),
            }
            for bank_id, number in pending_analysis_reuse
        ),
        near_duplicate_hints=tuple(near_hints),
    )


def _rich_content_root_for_database(
    db_path: Path,
    *,
    data_root: str | Path | None = None,
    raw_papers_dir: str | Path | None = None,
) -> Path:
    if data_root is not None:
        root = Path(data_root).expanduser().resolve()
    elif raw_papers_dir is not None:
        raw_root = Path(raw_papers_dir).expanduser().resolve()
        root = raw_root.parent.parent
    else:
        resolved_db = Path(db_path).expanduser().resolve()
        root = (
            resolved_db.parent.parent
            if resolved_db.parent.name == "databases"
            else resolved_db.parent
        )
    return root / "question_bank" / "rich_content"


def _asset_root_for_database(
    db_path: Path,
    *,
    data_root: str | Path | None = None,
    raw_papers_dir: str | Path | None = None,
) -> Path:
    if data_root is not None:
        root = Path(data_root).expanduser().resolve()
    elif raw_papers_dir is not None:
        raw_root = Path(raw_papers_dir).expanduser().resolve()
        root = raw_root.parent.parent
    else:
        resolved_db = Path(db_path).expanduser().resolve()
        root = (
            resolved_db.parent.parent
            if resolved_db.parent.name == "databases"
            else resolved_db.parent
        )
    return root / "question_bank" / "extracted_images"


def _continuous_section_numbers(extracted: ExtractedDocument, warnings: list[str]) -> ExtractedDocument:
    """Number restarted sections for independent bank imports only."""
    body, key = split_answer_text(extracted.text)
    try:
        validate_section_numbering(body)
    except RepeatedQuestionNumberError:
        pass
    else:
        return extracted
    lines = []
    offset = last = 0
    start = False
    for line in body.splitlines():
        if question_section_type(line) is not None:
            start = True
        elif match := MAIN_QUESTION_MARKER.match(line):
            number = int(match["number"])
            if start and number + offset <= last:
                offset = last + 1 - number
            start = False
            number += offset
            last = max(last, number)
            line = line[:match.start("number")] + str(number) + line[match.end("number"):]
        lines.append(line)
    warnings.append("分节题号重复，已按卷面顺序连续编号。" +
                    ("独立答案区归属不明，已保留在原卷中。" if key else ""))
    # Printed numbers no longer key the same rows. Avoid binding the first
    # section's answers, type hints or Word XML to a later section.
    return replace(extracted, text="\n".join(lines), rich_paragraphs=[], type_overrides={})


def _extract_paper(
    path: Path,
    *,
    asset_root: Path | None = None,
    document_pipeline: QuestionDocumentPipeline | None = None,
    full_parser: Callable[[Path], str | None] | None = None,
    operation_id: str | None = None,
    colored_layers: bool = True,
    read_material: bool = False,
):
    if path.suffix.lower() == ".pdf":
        extracted = import_pdf(path)
        layout: dict = {}
        image_dir = None
        if asset_root is not None:
            digest = hashlib.sha1(str(path.resolve()).encode("utf-8")).hexdigest()[:10]
            image_dir = asset_root / f"{path.stem}_{digest}"
        markdown = None
        extracted_type_overrides: dict[str, str] = {}
        # 已带显式答案区标题、且每页都有文字层的文档不需要按颜色拆答案层——
        # 普通黑字答案文件里的红字分数会被误读成彩色答案层。部分页缺文字层
        # 时保持原路径，让彩色拆层或 MinerU/OCR 覆盖这些页面。
        if (
            colored_layers
            and ANSWER_HEADING.search(extracted.text or "")
            and _pdf_text_layer_covers_all_pages(path)
        ):
            colored_layers = False
        if colored_layers and full_parser is None:
            markdown, extracted_type_overrides = _extract_with_colored_layers(
                path, image_dir=image_dir, layout_out=layout,
            )
        if markdown or not embedded_text_usable(extracted.text):
            # 无文字层或文字层乱码（自定义字体映射出 "!"#$% 类字符）的 PDF
            # 先走 MinerU 完整解析（版面+公式识别+OCR），输出带 LaTeX 的
            # Markdown；不可用或为空再退回行级 OCR 管线。
            parser = parse_pdf_full if full_parser is None else full_parser
            if markdown is None:
                markdown = parser(path, layout_out=layout) if full_parser is None else parser(path)
            if markdown:
                if read_material and full_parser is None and not layout.get("question_pdf"):
                    from backend.document_parsing.pdf_material import add_scan_lines
                    add_scan_lines(path, layout)
                # MinerU 标题（## 参考答案）会挡住答案区切分，先还原成普通行。
                normalized = _MARKDOWN_HEADING.sub("", markdown)
                # 多行块公式折成单行，$$...$$ 统一成行内 $...$ 供渲染层处理。
                normalized = _normalize_mineru_formulas(normalized)
                # 空格线的各种 OCR 形态统一成 "____"。
                normalized = normalize_ocr_blanks(normalized)
                normalized, saved_images = _materialize_markdown_images(normalized, image_dir,
                    data_root=asset_root.parent.parent if asset_root is not None else None)
                normalized = _merge_image_caption_lines(normalized)
                return replace(
                    extracted,
                    text=normalized,
                    needs_ocr=False,
                    ocr_applied=True,
                    has_images=bool(saved_images) or extracted.has_images,
                    image_paths=[*extracted.image_paths, *saved_images],
                    type_overrides=extracted_type_overrides,
                    pdf_layout=layout,
                )
            if document_pipeline is not None and operation_id:
                # 重算 needs_ocr：OCR 产出文本后不再按"待 OCR"处理。
                extracted = import_pdf(
                    path,
                    document_pipeline=document_pipeline,
                    operation_id=operation_id,
                    source_id=f"paper-{operation_id}",
                )
                extracted = replace(
                    extracted,
                    needs_ocr=not embedded_text_usable(extracted.text),
                    ocr_applied=bool(extracted.text.strip()),
                )
            elif not extracted.needs_ocr:
                extracted = replace(extracted, needs_ocr=True)
        if read_material and full_parser is None and "material_pages" not in layout:
            import fitz
            from question_bank.importers.mineru_parse import read_material_layout
            with fitz.open(path) as document:
                needs_layout = any(page.get_images() or page.get_drawings() for page in document)
            if needs_layout:
                layout["material_pages"] = read_material_layout(path)
        if extracted.document_snapshot:
            layout["pages"] = {
                page.page_number - 1: [
                    {"text": block.text, "bbox": block.region.bbox}
                    for block in page.blocks if block.text
                ] for page in extracted.document_snapshot.pages
            }
        if read_material and full_parser is None:
            from backend.document_parsing.pdf_material import add_scan_lines
            add_scan_lines(path, layout)
        return replace(extracted, pdf_layout=layout)
    extracted = import_docx(path, asset_root=asset_root, use_page_layout=True)
    paragraphs = split_word_question_paragraphs(extracted.rich_paragraphs)
    from question_bank.parsers.word_rich_content import restore_word_boundary_material
    paragraphs = restore_word_boundary_material(paragraphs)
    return replace(extracted, rich_paragraphs=paragraphs, text="\n".join(str(p["text"]) for p in paragraphs))


def _extract_with_colored_layers(
    path: Path, *, image_dir: Path | None, layout_out: dict | None = None,
) -> tuple[str | None, dict[str, str]]:
    """彩色答案层路径：拆分 student/answers 双 PDF 并各自跑 MinerU。

    返回 (带参考答案段的 Markdown 或 None, 题型覆盖表)。
    """
    from question_bank.importers.mineru_parse import parse_pdf_full_with_answers
    from question_bank.importers.pdf_importer import split_colored_answer_layers

    work_dir: Path | None = None
    temp_dir = None
    if image_dir is not None:
        work_dir = image_dir / "layers"
    else:
        temp_dir = tempfile.TemporaryDirectory(prefix="qb_layers_")
        work_dir = Path(temp_dir.name)
    try:
        try:
            layers = split_colored_answer_layers(path, work_dir)
        except Exception:
            LOGGER.warning("彩色答案层拆分失败，退回普通 MinerU 路径: %s", path, exc_info=True)
            return None, {}
        if layers is None:
            return None, {}
        kwargs = {"layout_out": layout_out} if layout_out is not None else {}
        parsed = parse_pdf_full_with_answers(
            layers.student_pdf, layers.answers_pdf, regions=layers.regions, **kwargs
        )
        if parsed is None:
            return None, {}
        if layout_out is not None:
            layout_out["question_pdf"] = layers.student_pdf.read_bytes()
            layout_out["answer_pdf"] = layers.answers_pdf.read_bytes()
            if "answer_material_pages" not in layout_out:
                from question_bank.importers.mineru_parse import read_material_layout
                layout_out["answer_material_pages"] = read_material_layout(layers.answers_pdf)
        markdown, answers, types = parsed
        if answers:
            lines = ["参考答案"]
            for number in sorted(answers):
                # 答案区切分按题号配对，多行答案折成一行。
                answer = re.sub(r"\s*\n\s*", "  ", str(answers[number]).strip())
                lines.append(f"{number}. {answer}")
            markdown = markdown.rstrip() + "\n\n" + "\n".join(lines)
        return markdown, {str(number): qtype for number, qtype in types.items()}
    finally:
        if temp_dir is not None:
            temp_dir.cleanup()


def _has_import_answer_material(
    answer_text: str | None, blocks: list[dict[str, object]], question_number: str,
) -> bool:
    def visible_text(source: str) -> str:
        # Empty underlining and table cells emit formatting characters in plain text.
        text = ANSWER_CONTENT_LABEL.sub("", rich_blocks_plain_text([source]))
        return text.strip(" |_\t\r\n\u00a0\u3000")

    # The matched answer body can itself be a number followed by a period.
    if answer_text and (IMAGE_MARKER.search(answer_text) or visible_text(answer_text)):
        return True
    for block in blocks:
        source_text = str(block.get("text") or "")
        if block.get("image_relationships") or IMAGE_MARKER.search(source_text):
            return True
        text = visible_text(source_text)
        marker = MAIN_QUESTION_MARKER.fullmatch(text) or PAREN_QUESTION_MARKER.fullmatch(text)
        if text and (marker is None or marker.group("number") != question_number):
            return True
        # Frozen companion formulas may be present only in the Word XML.
        xml = str(block.get("xml") or "")
        if xml:
            try:
                root = parse_xml(xml)
            except (XMLSyntaxError, ValueError):
                continue
            if any(str(node.text or "").strip() for node in root.iter(qn("m:t"))):
                return True
    return False


def _store_source_image(content: bytes, asset_root: Path | None, role: str, suffix: str) -> str:
    from question_bank.atomic_files import write_bytes_atomic

    if asset_root is None:
        raise ValueError("试卷图片缺少题库存储目录")
    digest = hashlib.sha256(content).hexdigest()
    target = asset_root / f"{role}_{digest}{suffix.lower()}"
    if not target.is_file():
        write_bytes_atomic(target, content)
    return str(target)


def _materialize_source_answers(
    answers: Mapping[str, dict[str, Any]], asset_root: Path | None,
    legacy_image_names: dict[str, str],
    *, reuse_legacy_assets: bool,
) -> dict[str, dict[str, Any]]:
    """Copy source-owned question crops and solution media before the upload can be retired."""
    result = deepcopy(dict(answers))
    replacements = {}
    originals = {}
    for answer in result.values():
        question = answer.get("pdf_question") or answer.get("source_question")
        if question:
            if question.get("question_image"):
                path = Path(question["question_image"])
                question["question_image"] = _store_source_image(path.read_bytes(), asset_root, "question", path.suffix)
            if question.get("question_blocks"):
                _copy_material_media(question, "question", asset_root, replacements,
                                     reuse_legacy_assets=reuse_legacy_assets)
        if "answer_blocks" not in answer:
            continue
        source_file = answer.pop("source_file", "")
        if source_file and source_file not in originals:
            if asset_root is None:
                raise ValueError("配套答案缺少题库存储目录")
            originals[source_file] = archive_source_paper(
                Path(source_file), data_root=asset_root.parent.parent).stored_path
        has_companion_identity = source_file or not ({"pdf_question", "source_question"} & answer.keys())
        _copy_material_media(answer, "answer", asset_root, replacements,
                             legacy_image_names=legacy_image_names if has_companion_identity else None,
                             reuse_legacy_assets=reuse_legacy_assets)
        answer["answer_blocks"] = _freeze_source_answer_blocks(answer.get("answer_blocks") or [])
        if source_file and answer["answer_blocks"]:
            answer["answer_blocks"][0]["source_file"] = originals[source_file]
    return result


def _copy_material_media(item, role, asset_root, replacements, *, legacy_image_names=None, reuse_legacy_assets=False):
    from backend.document_parsing.pdf_material import legacy_material_png_digest

    def store(source):
        key = (role, source)
        stored = replacements.get(key)
        path = Path(stored or source)
        need_identity = path.suffix.lower() == ".png" and legacy_image_names is not None
        if stored is not None and (not need_identity or path.name in legacy_image_names):
            return stored
        content = path.read_bytes()
        legacy_digest = (legacy_material_png_digest(content)
                         if need_identity or (reuse_legacy_assets and path.suffix.lower() == ".png") else None)
        if stored is None:
            prior = asset_root / f"{role}_{legacy_digest}.png" if asset_root is not None and legacy_digest else None
            if reuse_legacy_assets and prior is not None and _file_fingerprint(prior) == legacy_digest:
                stored = str(prior)
            else:
                stored = _store_source_image(content, asset_root, role, path.suffix)
            replacements[key] = stored
        if need_identity:
            name = Path(stored).name
            legacy_image_names[name] = f"{role}_{legacy_digest}.png" if legacy_digest else name
        return stored

    def relocate(text):
        return IMAGE_MARKER.sub(lambda m: "[[IMAGE:" + store(m.group("path").strip()) + "]]", text)

    for block in item[role+"_blocks"]:
        for key in ("text", "html"):
            if key in block:
                block[key] = relocate(block[key])
        if "image_relationships" in block:
            block["image_relationships"] = {key: store(path) for key, path in block["image_relationships"].items()}
    item[role+"_text"] = relocate(str(item.get(role+"_text") or ""))


def _freeze_source_answer_blocks(blocks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Freeze legacy answer HTML/crops using the shared Word formula renderer."""
    from docx import Document
    from question_bank.document_pipeline.word_renderer import SharedWordQuestionRenderer

    result = []
    for block in blocks:
        if block.get("xml"):
            result.append(block)
            continue
        document = Document()
        renderer = SharedWordQuestionRenderer()
        relationships = {}
        paragraph = document.add_paragraph()
        superscript = subscript = False
        tags = r"</?(?:sup|sub|br|p|b|i|em|strong|span)(?:\s[^>]*)?\s*/?>"
        for token in re.split(rf"(\[\[IMAGE:[^\]]+\]\]|{tags}|\n)", str(block.get("text") or ""), flags=re.I):
            if token.startswith("[[IMAGE:"):
                path = token[8:-2]
                paragraph.add_run().add_picture(path)
                relationship, _ = document.part.get_or_add_image(path)
                relationships[relationship] = path
            elif token in {"\n", "<br>", "<br/>", "<br />", "</p>"}:
                paragraph = document.add_paragraph()
            elif token.lower() in {"<sup>", "</sup>"}:
                superscript = not token.startswith("</")
            elif token.lower() in {"<sub>", "</sub>"}:
                subscript = not token.startswith("</")
            elif token and not re.fullmatch(tags, token, flags=re.I):
                start = len(paragraph.runs)
                fallbacks = renderer.add_to_paragraph(paragraph, html.unescape(token), question_id="source-answer")
                if fallbacks:
                    raise ValueError("原答案公式未能完整转换，请核对原答案")
                for run in paragraph.runs[start:]:
                    if superscript:
                        run.font.superscript = True
                    if subscript:
                        run.font.subscript = True
        result.extend({"text": paragraph.text, "xml": paragraph._p.xml,
                       "image_relationships": dict(relationships)} for paragraph in document.paragraphs)
    return result


def _find_paper_collision(
    conn,
    *,
    fingerprint: str | None,
    source_file: str,
    source_title: str | None = None,
) -> tuple[int, bool] | None:
    # A matching filename (even an exact title) says nothing about the bytes.
    # Only the content-addressed archive may stand in for a missing old digest.
    if fingerprint:
        row = conn.execute(
            """
            SELECT id, COALESCE(import_status, '') AS import_status
            FROM papers
            WHERE content_fingerprint = ?
              AND COALESCE(import_status, '') <> 'deleted'
            ORDER BY id
            LIMIT 1
            """,
            (fingerprint,),
        ).fetchone()
        if row is None and source_file.replace("\\", "/").startswith("question_bank/raw_papers/"):
            row = conn.execute(
                """
                SELECT id, COALESCE(import_status, '') AS import_status
                FROM papers
                WHERE COALESCE(content_fingerprint, '') = ''
                  AND COALESCE(import_status, '') <> 'deleted'
                  AND source_file = ?
                ORDER BY id
                LIMIT 1
                """,
                (source_file,),
            ).fetchone()
    else:
        return None
    if row is None:
        return None
    return int(row["id"]), False


def _paper_exists(
    conn,
    *,
    fingerprint: str | None,
    source_file: str,
    source_title: str | None = None,
) -> bool:
    return _find_paper_collision(
        conn,
        fingerprint=fingerprint,
        source_file=source_file,
        source_title=source_title,
    ) is not None


def _file_fingerprint(path: Path) -> str | None:
    try:
        digest = hashlib.sha256()
        with path.open("rb") as source:
            for block in iter(lambda: source.read(1024 * 1024), b""):
                digest.update(block)
        return digest.hexdigest()
    except OSError:
        LOGGER.exception("Unable to fingerprint local paper %s", path)
        return None


def _is_supported_paper(path: Path) -> bool:
    return path.suffix.lower() in SUPPORTED_PAPER_SUFFIXES and not path.name.startswith("~$")


# 教辅扫描件题干里的内嵌答案：`（D）` 出现在题干末尾或选项区起始之前。
_INLINE_CHOICE_ANSWER = re.compile(r"[（(]\s*([A-D])\s*[)）]")
# 行首“解:/答:/分析:/解答:”起及其后内容都属于答案区。
_INLINE_ANSWER_LEAD_LINE = re.compile(r"(?m)^[ \t]*(?:分析|解答|解|答)\s*[:：]")
# 选项区起始（A. / A、 / A) / A） 等），用于判定内嵌答案的位置。
_OPTION_BLOCK_START = re.compile(r"(?<![A-Za-z])A(?:[.．、\)]|）)")


def _split_inline_teacher_answers(parsed: ParsedPaperText) -> ParsedPaperText:
    """把 OCR 题干里内嵌的教辅答案/解析切到 answer_text（ocr_applied 路径）。"""
    questions: list[ParsedQuestion] = []
    for item in parsed.questions:
        question_text = str(item.question_text or "")
        answer_text = item.answer_text
        lead = _INLINE_ANSWER_LEAD_LINE.search(question_text)
        if lead is not None:
            tail = question_text[lead.start() :].strip()
            if tail and not answer_text:
                answer_text = tail
            question_text = question_text[: lead.start()].rstrip()
        # 从前往后取第一个紧跟选项区（或位于题末）的括号字母：教辅把答案印在
        # 题干与选项之间；块尾若并入了“变式”子题，其答案不能顶掉本题答案。
        for match in _INLINE_CHOICE_ANSWER.finditer(question_text):
            start, end = match.start(), match.end()
            prev_char = question_text[start - 1] if start > 0 else ""
            if prev_char and prev_char.isascii() and prev_char.isalnum():
                continue
            rest = question_text[end:].strip()
            if rest and _OPTION_BLOCK_START.match(rest) is None:
                continue
            if not answer_text:
                answer_text = match.group(1)
            question_text = (
                question_text[:start].rstrip() + (" " + rest if rest else "")
            ).strip()
            break
        if question_text != item.question_text or answer_text != item.answer_text:
            item = replace(
                item,
                question_text=question_text,
                answer_text=answer_text,
            )
        questions.append(item)
    return replace(parsed, questions=questions)


def apply_asset_overrides(
    extracted: ExtractedDocument,
    overrides: list[dict[str, Any]],
) -> ExtractedDocument:
    """Re-apply teacher image ownership decisions before parsing.

    Match the saved digest to the extracted bytes. A reviewed Word anchor
    moves independently of inline uses of the same picture. A bind puts
    the picture at the end of the selected question or answer span.
    """
    paragraphs = [dict(item) for item in getattr(extracted, "rich_paragraphs", [])]
    if not paragraphs:
        LOGGER.warning("Asset overrides skipped: document has no paragraph stream")
        return extracted
    paths_by_sha256: dict[str, list[str]] = {}
    for raw_path in extracted.image_paths:
        candidate = Path(str(raw_path))
        try:
            digest = hashlib.sha256(candidate.read_bytes()).hexdigest()
        except OSError:
            LOGGER.warning("Asset override image is unreadable: %s", candidate.name)
            continue
        paths_by_sha256.setdefault(digest, []).append(str(raw_path))

    applied = {}
    for override in overrides:
        digest = str(override.get("sha256") or "").strip().casefold()
        matched_paths = paths_by_sha256.get(digest) or []
        if override.get("candidate_id"):
            raise ValueError("本次图片决定需要对应的来源快照，请从保存的来源入库。")
        if not matched_paths and Path(extracted.source_file).suffix.lower() == ".docx":
            raise ValueError("原卷中找不到旧决定对应的图片，请在来源中确认图片位置。")
        if not matched_paths:
            LOGGER.warning("Asset override matched no extracted image; skipped")
            continue
        action = str(override.get("action") or "").strip()
        target_section = (
            "answer"
            if str(override.get("asset_kind") or "").strip() == "answer"
            else "question"
        )
        target_number = str(override.get("question_number") or "").strip()
        if action == "bind" and _question_span_end(
            paragraphs,
            section=target_section,
            number=target_number,
        ) is None:
            LOGGER.warning(
                "Asset override target question %s was not found; skipped",
                target_number,
            )
            continue
        decision = (action, target_section, question_number_key(target_number))
        if digest in applied:
            if applied[digest] != decision:
                raise ValueError("同一图片摘要有不同的绑定决定，请核对图片的原始位置。")
            continue
        applied[digest] = decision
        if Path(extracted.source_file).suffix.lower() == ".docx":
            occurrences = sum(m["path"] in matched_paths for p in paragraphs
                              for m in IMAGE_MARKER.finditer(str(p.get("text") or "")))
            if occurrences != 1:
                raise ValueError("旧图片决定仅含摘要，无法唯一确定原图位置，请在来源中选择具体图片。")
        cleaned, uncertain = partition_ambiguous_floating_images(paragraphs, only_paths=set(matched_paths))
        if len(uncertain) > 1:
            raise ValueError("同一图片摘要对应多处待核对的浮动图，请核对原卷中的绑定位置。")
        if uncertain:
            paragraphs = cleaned
            matched_paths = [uncertain[0]["path"]]
        else:
            paragraphs = _remove_image_marker_paths(paragraphs, matched_paths)
        if action == "bind":
            insert_at = _question_span_end(
                paragraphs,
                section=target_section,
                number=target_number,
            )
            assert insert_at is not None
            for path in matched_paths:
                paragraphs.insert(
                    insert_at,
                    {
                        "text": f"[[IMAGE:{path}]]",
                        "teacher_bound_image": True,
                        "xml": "",
                        "image_relationships": {},
                    },
                )
                insert_at += 1
    return ExtractedDocument(
        source_file=extracted.source_file,
        page_range=extracted.page_range,
        text="\n".join(
            str(item.get("text") or "")
            for item in paragraphs
            if str(item.get("text") or "").strip()
        ),
        needs_ocr=extracted.needs_ocr,
        has_images=extracted.has_images,
        needs_image_review=extracted.needs_image_review,
        image_paths=list(extracted.image_paths),
        rich_paragraphs=warn_ambiguous_floating_images(paragraphs),
        document_snapshot=extracted.document_snapshot,
    )


def _question_span_end(
    paragraphs: list[dict[str, Any]],
    *,
    section: str,
    number: str,
) -> int | None:
    """Index just past the span of question ``number`` inside ``section``."""
    number = question_number_key(number.removeprefix("Q").removeprefix("q"))
    positions = _rich_question_positions(paragraphs)
    start = next((index for index, value in positions.items() if value == (section, number)), None)
    if start is None:
        return None
    for index in range(start + 1, len(paragraphs)):
        if index in positions or ANSWER_HEADING.fullmatch(boundary_text(str(paragraphs[index].get("text") or ""))):
            return index
    return len(paragraphs)


def _remove_image_marker_paths(
    paragraphs: list[dict[str, Any]],
    paths: list[str],
) -> list[dict[str, Any]]:
    cleaned: list[dict[str, Any]] = []
    selected = set(paths)

    def prior_binding(item):
        return item.get("teacher_bound_image") and any(
            m["path"] in selected for m in IMAGE_MARKER.finditer(str(item.get("text") or "")))

    replay = any(prior_binding(item) for item in paragraphs)
    for paragraph in paragraphs:
        if prior_binding(paragraph):
            continue
        if not replay:
            paragraph = _without_picture_paths(paragraph, selected)
        if str(paragraph.get("text") or "").strip():
            cleaned.append(paragraph)
    return cleaned


def _question_duplicate_signature(value: object) -> str:
    text = IMAGE_MARKER.sub("", str(value or ""))
    text = re.split(r"【(?:分析|解答|点评|解析|答案)】|参考答案及评分标准", text)[0]
    text = re.sub(r"[　\s]*\([^)]*从[^)]*选一个填空[^)]*\)[　\s]*", "", text)
    text = re.sub(r"^\s*(?:第\s*)?\d+\s*(?:[.．、]|题|[)）])\s*", "", text)
    return _DUPLICATE_NORMALIZE.sub("", text).lower()


def _clean_optional(value: object) -> str | None:
    text = str(value or "").strip()
    return text or None


def _merge_metadata(default: PaperMetadata, inferred: PaperMetadata) -> PaperMetadata:
    return PaperMetadata(
        year=_clean_optional(default.year) or _clean_optional(inferred.year),
        province=_clean_optional(default.province) or _clean_optional(inferred.province),
        city=_clean_optional(default.city) or _clean_optional(inferred.city),
        district=_clean_optional(default.district) or _clean_optional(inferred.district),
        exam_type=_clean_optional(default.exam_type) or _clean_optional(inferred.exam_type),
        grade=_clean_optional(default.grade) or _clean_optional(inferred.grade),
        semester=_clean_optional(default.semester) or _clean_optional(inferred.semester),
        textbook_version=_clean_optional(default.textbook_version) or _clean_optional(inferred.textbook_version),
    )


def _province_region(text: str) -> tuple[str, str] | None:
    """(规范省名, 标题中实际命中的文字)；全称优先，匹配不到再认简称。"""
    provinces = (
        "北京市", "天津市", "上海市", "重庆市",
        "河北省", "山西省", "辽宁省", "吉林省", "黑龙江省",
        "江苏省", "浙江省", "安徽省", "福建省", "江西省", "山东省",
        "河南省", "湖北省", "湖南省", "广东省", "海南省",
        "四川省", "贵州省", "云南省", "陕西省", "甘肃省", "青海省",
        "内蒙古自治区", "广西壮族自治区", "西藏自治区", "宁夏回族自治区", "新疆维吾尔自治区",
        "香港特别行政区", "澳门特别行政区", "台湾省",
    )
    for province in provinces:
        if province in text:
            return province, province
    for short, full in (("内蒙古", "内蒙古自治区"), ("广西", "广西壮族自治区"),
                        ("西藏", "西藏自治区"), ("宁夏", "宁夏回族自治区"),
                        ("新疆", "新疆维吾尔自治区")):
        if short in text:
            return full, short
    return None


def _infer_province(text: str) -> str | None:
    region = _province_region(text)
    return region[0] if region else None


def _infer_city(text: str) -> str | None:
    municipality = next((city for city in ("北京市", "天津市", "上海市", "重庆市") if city in text), None)
    if municipality:
        return municipality
    region = _province_region(text)
    search_text = text.split(region[1], 1)[1] if region else text
    search_text = re.sub(r"^\d{4}年?", "", search_text)
    match = re.match(r"([\u4e00-\u9fff]{2,8}?市)", search_text)
    if match:
        return match.group(1)
    return "深圳市" if "深圳" in text else None


def _infer_district(text: str) -> str | None:
    district_aliases = {
        "南山": "南山区",
        "福田": "福田区",
        "罗湖": "罗湖区",
        "宝安": "宝安区",
        "龙岗": "龙岗区",
        "龙华": "龙华区",
        "盐田": "盐田区",
        "坪山": "坪山区",
        "光明": "光明区",
        "大鹏": "大鹏新区",
        "深圳": "深圳市",
    }
    for token, normalized in district_aliases.items():
        if token in text:
            return normalized
    return None


def _infer_exam_type(text: str) -> str | None:
    for token in ("中考", "期末", "期中", "一模", "二模", "三模", "模拟", "月考"):
        if token in text:
            return token
    return None


def _infer_grade(text: str) -> str | None:
    grade_aliases = {
        "七年级": "七年级",
        "初一": "七年级",
        "七上": "七年级",
        "七下": "七年级",
        "八年级": "八年级",
        "初二": "八年级",
        "八上": "八年级",
        "八下": "八年级",
        "九年级": "九年级",
        "初三": "九年级",
        "九上": "九年级",
        "九下": "九年级",
    }
    for token, normalized in grade_aliases.items():
        if token in text:
            return normalized
    return None


def _infer_semester(text: str) -> str | None:
    if any(token in text for token in ("上学期", "上册", "七上", "八上", "九上", "（上）", "(上)")):
        return "上学期"
    if any(token in text for token in ("下学期", "下册", "七下", "八下", "九下", "（下）", "(下)")):
        return "下学期"
    return None

