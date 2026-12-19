from __future__ import annotations

import asyncio
import base64
import copy
import hashlib
import html
import io
import json
import mmap
import os
import re
import tempfile
import threading
import uuid
import zipfile
from collections import OrderedDict
from collections.abc import AsyncIterator, Callable, Collection, Mapping, Sequence
from contextlib import ExitStack, closing, contextmanager, nullcontext
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, BinaryIO, ContextManager, Literal
from urllib.parse import unquote

from PIL import Image

from backend.config_workspace.formula_preview import (
    paragraph_xml_index,
    preview_html_for_text,
)
from backend.config_workspace.locks import session_config_lock
from backend.config_workspace.secure_fs import (
    SecureFilesystemError,
    SecureRootFilesystem,
    is_reparse_path,
)
from backend.document_parsing import (
    extract_docx_text,  # noqa: F401  (kept: tests monkeypatch this seam)
    extract_pdf_text,  # noqa: F401  (kept: tests monkeypatch this seam)
    parse_docx_question_blocks,
)
from backend.document_parsing.question_blocks import flag_question_number_gaps
from question_bank.services.stem_printing import clean_stem_blocks, clean_stem_text

MAX_UPLOAD_BYTES = 200 * 1024 * 1024
MAX_DOCX_MEMBER_BYTES = 256 * 1024 * 1024
MAX_DOCX_EXPANDED_BYTES = 1024 * 1024 * 1024
MAX_PDF_PAGES = 500
PDF_BOUNDARY_REVISION = 4  # Includes verified boundaries between numbered parts.
MAX_IMAGE_BYTES = 20 * 1024 * 1024
MAX_IMAGE_PIXELS = 40_000_000
MAX_TOTAL_IMAGE_BYTES = 64 * 1024 * 1024
MAX_TOTAL_IMAGE_PIXELS = 160_000_000
MAX_MANIFEST_BYTES = 16 * 1024 * 1024
PUBLIC_PREVIEW_CHARACTERS = 500

_SOURCE_ID = re.compile(r"^[0-9a-f]{32}$")
_SOURCE_REVISION = re.compile(r"^[0-9a-f]{64}$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_QUESTION_ID = re.compile(r"^[A-Za-z0-9_-]{1,100}$")
_IMAGE_MARKER = re.compile(r"\[\[IMAGE:.+?\]\]", re.IGNORECASE)
_IMAGE_PATH_MARKER = re.compile(r"\[\[IMAGE:(?P<path>.+?)\]\]", re.IGNORECASE)
_HTML_TAG = re.compile(r"</?(?:p|span|div|table|tbody|thead|tr|td|th|b|strong|i|em|img|sup|sub|u|br)\b[^>]*>", re.IGNORECASE)
_QUESTION_SECTION_HEADING = re.compile(
    r"(?:^|\n)\s*(?:[一二三四五六七八九十]+|\d+)\s*[、.．]\s*"
    r"(?:选择|填空|解答|计算|证明|作图)题[^\n]*",
    re.MULTILINE,
)
_HTML_QUESTION_SECTION_HEADING = re.compile(
    r"<p\b[^>]*>\s*(?:<[^>]+>\s*)*(?:[一二三四五六七八九十]+|\d+)\s*"
    r"[、.．]\s*(?:选择|填空|解答|计算|证明|作图)题.*",
    re.IGNORECASE | re.DOTALL,
)
_RICH_TABLE_PATTERN = re.compile(r"<table\b[^>]*>.*?</table>", re.IGNORECASE | re.DOTALL)
_WORD_IMAGE_POSITION_WARNING = re.compile(r"嵌图 I[0-9]+ 的内容块号需核对，已按原图编号取图。")
_OLD_WORD_FLOAT_WARNING = re.compile(
    r"第 \d+ 题(?:第（\d+）问)?(题面|参考答案)无法确定"
    r"(?:公式图是否已包含旁边的数式|公式图、数值或分值的先后顺序|第（\d+）问和第（\d+）问之间公式或配图的归属)"
    r"。请核对原件，尚未发送 AI。"
)
_RICH_TABLE_ROW_PATTERN = re.compile(r"<tr\b[^>]*>(.*?)</tr>", re.IGNORECASE | re.DOTALL)
_RICH_TABLE_CELL_PATTERN = re.compile(
    r"<(?:td|th)\b[^>]*>(.*?)</(?:td|th)>",
    re.IGNORECASE | re.DOTALL,
)
_RICH_INLINE_TOKEN_PATTERN = re.compile(
    r"<br\b[^>]*>|</?(?:sup|sub|u)>",
    re.IGNORECASE,
)
# Read complete formulas before looking for paragraph boundaries. A comparison
# like "0<p<1, q>2" must never be consumed as a tag, even outside TeX.
_PREVIEW_TOKEN = re.compile(
    r"(?P<math>\$\$.*?\$\$|\$[^$\n]+\$|\\\(.*?\\\)|\\\[.*?\\\]"
    r"|\\begin\{(?P<env>cases|aligned|array)\}.*?\\end\{(?P=env)\})"
    r"|</?(?P<tag>p|div|span|b|strong|i|em|br|u|sup|sub|table|thead|tbody|tfoot|tr|td|th|img)"
    r"""(?:\s+[\w:.-]+\s*=\s*(?:"[^"]*"|'[^']*'|[^\s<>"']+))*\s*/?>"""
    r"|&lt;/?(?P<escaped>p|div|br)\s*/?&gt;",
    re.IGNORECASE | re.DOTALL,
)
_ALLOWED_QUESTION_TYPES = {
    "choice",
    "multi_choice",
    "fill_blank",
    "calculation",
    "proof",
    "comprehensive",
}
_IMAGE_FORMATS = {
    "JPEG": (".jpg", "image/jpeg"),
    "PNG": (".png", "image/png"),
    "GIF": (".gif", "image/gif"),
    "WEBP": (".webp", "image/webp"),
    "BMP": (".bmp", "image/bmp"),
}
_PARSE_LOCKS_GUARD = threading.Lock()
_PARSE_LOCKS: dict[tuple[str, int], threading.Lock] = {}
class ConfigSourceError(RuntimeError):
    pass


class ConfigSourceTooLargeError(ConfigSourceError):
    def __init__(self) -> None:
        super().__init__("config source is too large")


class ConfigSourceTypeUnsupportedError(ConfigSourceError):
    def __init__(self) -> None:
        super().__init__("config source type is unsupported")


class ConfigSourceInvalidError(ConfigSourceError):
    def __init__(self) -> None:
        super().__init__("config source is invalid")


class ConfigSourceParseError(ConfigSourceInvalidError):
    """A known, actionable parsing failure with a fixed public explanation."""

    def __init__(
        self,
        reason: Literal[
            "repeated_numbering",
            "no_questions",
            "missing_crops",
            "answer_unmatched",
            "answer_numbering_mismatch",
            "pdf_layout_unconfirmed",
            "material_unconfirmed",
            "question_count_unconfirmed",
            "whole_paper_read",
            "whole_paper_question_count",
        ],
        message: str | None = None,
    ) -> None:
        self.reason = reason
        ConfigSourceError.__init__(self, message or {
            "repeated_numbering": "试卷各分节重复使用大题编号，无法可靠对应答案。请将整卷大题改为连续编号后重新上传。",
            "no_questions": "未识别到可用题目。请检查原卷清晰度及本地 PDF 识别是否可用，再重新上传。",
            "missing_crops": "部分题目缺少完整题干裁图，无法用于分析。请核对原卷题号和版面。",
            "answer_unmatched": "答案文件里没有找到和试卷题号对应的答案，请确认上传的是这份试卷的答案。",
            "answer_numbering_mismatch": "答案文件的题号和试卷对不上（答案里有试卷没有的题号），请确认上传的是这份试卷的答案。",
            "pdf_layout_unconfirmed": "请核对 PDF 拆题后再开始分析。",
            "material_unconfirmed": "待发题目资料不完整，请核对原件。",
            "question_count_unconfirmed": "请对照原卷确认全卷题数。",
            "whole_paper_read": "整卷识读未完成。",
            "whole_paper_question_count": "请按原卷填写总题数，再接收本次识读。",
        }[reason])


class ConfigSourceNotFoundError(ConfigSourceError):
    def __init__(self) -> None:
        super().__init__("config source was not found")


class ConfigSourceChangedError(ConfigSourceError):
    def __init__(self) -> None:
        super().__init__("config source has changed")


class ConfigAssetNotFoundError(ConfigSourceError):
    def __init__(self) -> None:
        super().__init__("config asset was not found")


@dataclass(frozen=True, slots=True)
class ConfigQuestionPreview:
    question_id: str
    question_type: str
    question_preview: str
    answer_preview: str
    answer_present: bool
    needs_review: bool
    local_answer_trusted: bool
    has_question_asset: bool
    has_answer_asset: bool


@dataclass(frozen=True, slots=True)
class ConfigSourceRecord:
    session_id: int
    source_id: str
    source_revision: str
    safe_filename: str
    suffix: Literal[".docx", ".pdf"]
    size_bytes: int
    sha256: str
    questions: tuple[ConfigQuestionPreview, ...]
    manifest_path: Path
    private_source_path: Path
    private_source_bytes: bytes
    private_blocks: tuple[dict[str, Any], ...]
    private_document_text: str
    private_question_images: dict[str, dict[str, str | list[str] | None]]
    private_whole_page_images: tuple[bytes, ...]
    answer_safe_filename: str | None = None
    private_answer_files: dict[str, str] = field(default_factory=dict)
    private_answer_source_path: Path | None = None
    private_question_files: dict[str, str] = field(default_factory=dict)

    @property
    def whole_paper_read_token(self) -> str | None:
        return self.private_blocks[0].get("whole_paper_read_token") if self.private_blocks else None

    def require_analysis_layout(self) -> None:
        pending_scan_questions = [block["question_id"][1:] for block in self.private_blocks
                                  if block.get("scan_review", {}).get("issues")]
        if pending_scan_questions:
            raise ConfigSourceParseError("material_unconfirmed",
                f"第 {'、'.join(pending_scan_questions)} 题的扫描识别稿待核对。请在拆题结果中打开「核对并修改题面」。")
        issues = [issue for block in self.private_blocks for issue in block.get("material_issues", ())]
        if issues:
            raise ConfigSourceParseError("material_unconfirmed", " ".join(dict.fromkeys(issues)))
        if self.suffix != ".pdf" and not (self.answer_safe_filename or "").lower().endswith(".pdf"):
            return
        issues = [issue for block in self.private_blocks for issue in block.get("pdf_layout_issues", ())]
        if issues:
            raise ConfigSourceParseError("pdf_layout_unconfirmed",
                "拆题待核对，尚未发送 AI。" + " ".join(dict.fromkeys(issues)))
        if self.whole_paper_read_token:
            return  # The model draft uses cited pages and separate figure crops.
        if not all(block.get("pdf_boundaries_checked") == PDF_BOUNDARY_REVISION for block in self.private_blocks):
            raise ConfigSourceParseError("pdf_layout_unconfirmed",
                "这份 PDF 来源缺少新版题面、题间裁线或页脚核对记录。请重新上传原文件，再开始新的分析。")

    def require_question_count(self, teacher_count: int | None) -> None:
        if self.suffix == ".docx" and not self.whole_paper_read_token:
            return  # Local Word input is the set of numbered questions actually split.
        printed = self.private_blocks[0].get("printed_question_count") if self.private_blocks else None
        actual = len(self.questions)
        if printed is None and teacher_count is None:
            raise ConfigSourceParseError("question_count_unconfirmed",
                f"已拆出 {actual} 题。卷面缺少可独立核对的总题数，请按原卷或答题卡填写全卷题数。")
        present = {q.question_id for q in self.questions}
        for expected in (printed, teacher_count):
            if expected is None:
                continue
            missing = [str(n) for n in range(1, expected+1) if f"Q{n}" not in present]
            if not missing and actual == expected:
                continue
            detail = "，缺第 " + "、".join(missing) + " 题" if missing else ""
            raise ConfigSourceParseError("question_count_unconfirmed",
                f"全卷应有 {expected} 题，实际拆出 {actual} 题{detail}。请核对来源，尚未发送 AI。")

    def bank_source_material(self, *, asset_overrides=()) -> dict[str, dict[str, Any]]:
        """Keep the confirmed source material and original solutions through bank import."""
        from question_bank.parsers.paper_markup import rich_blocks_plain_text
        from question_bank.services.rich_content_service import strip_leading_question_number
        result = {}
        for block in self.private_blocks:
            qid = str(block["question_id"])
            paragraphs = [copy.deepcopy({key: value for key, value in paragraph.items()
                                         if key in {"text", "xml", "image_relationships", "parse_warnings"}})
                          for paragraph in block.get("answer_blocks") or []]
            number = qid.lstrip("Qq")
            material = result.setdefault(number, {})
            if self.suffix == ".docx" and (block.get("question_blocks") or asset_overrides):
                stem = block.get("question_html") or block["question_text"]
                stem_blocks = copy.deepcopy(block.get("question_blocks")) or [{"text": stem}]
                if asset_overrides and qid in self.private_question_files and not block.get("question_blocks"):
                    path = self.private_question_files[qid]
                    if path not in stem:
                        stem_blocks.append({"text": f"[[IMAGE:{path}]]"})
                        stem += f"\n[[IMAGE:{path}]]"
                material["source_question"] = {
                    "question_id": "Q" + str(block.get("printed_question_number") or number),
                    "question_text": stem, "question_blocks": stem_blocks,
                }
            elif self.suffix == ".pdf" and "pdf_regions" in block and qid in self.private_question_files:
                question = {
                    "question_id": qid, "question_text": block.get("question_text", ""),
                    "pdf_regions": block["pdf_regions"].get("question", []),
                }
                if "question" in block.get("pdf_material_roles", ()):
                    question["question_blocks"] = copy.deepcopy(block["question_blocks"])
                else:
                    question["question_image"] = self.private_question_files[qid]
                material["pdf_question"] = question
            legacy_answer_crop = ("answer" not in block.get("pdf_material_roles", ())
                    and (self.answer_safe_filename or self.safe_filename).lower().endswith(".pdf"))
            if legacy_answer_crop:
                paragraphs = ([{"text": f"[[IMAGE:{self.private_answer_files[qid]}]]"}]
                              if qid in self.private_answer_files else [])
            elif not paragraphs:
                # Compatibility for uploads saved before rich answer paragraphs.
                pieces = [str(block.get(rich) or block.get(plain) or "").strip()
                          for rich, plain in (("answer_html", "answer_text"), ("analysis_html", "analysis"))]
                paragraphs = [{"text": part} for part in dict.fromkeys(pieces) if part]
            if not paragraphs and qid in self.private_answer_files:
                paragraphs = [{"text": f"[[IMAGE:{self.private_answer_files[qid]}]]"}]
            if paragraphs:
                paragraphs = strip_leading_question_number(paragraphs, number)
                source_text = "\n".join(dict.fromkeys(str(block.get(field) or "").strip()
                    for field in ("answer_html", "analysis_html") if str(block.get(field) or "").strip()))
                paragraph_text = "\n".join(str(p.get("text") or "") for p in paragraphs)
                material.update({
                    "answer_text": paragraph_text if legacy_answer_crop else
                        source_text or rich_blocks_plain_text(paragraphs) or paragraph_text,
                    "answer_blocks": paragraphs,
                    "source_file": str(self.private_answer_source_path or ""),
                })
        if asset_overrides:
            _apply_bank_image_decisions(self, result, asset_overrides)
        return result

    def public_snapshot(self) -> dict[str, Any]:
        return _public_source_snapshot(self, source_docx=self.private_source_bytes)


@dataclass(frozen=True, slots=True)
class _ConfigSourceMetadata:
    session_id: int
    source_id: str
    source_revision: str
    activation_revision: str
    safe_filename: str
    suffix: Literal[".docx", ".pdf"]
    size_bytes: int
    sha256: str
    questions: tuple[ConfigQuestionPreview, ...]
    manifest_path: Path
    source_path: Path
    owned_names: frozenset[str]
    file_inventory: dict[str, dict[str, Any]]
    private_blocks: tuple[dict[str, Any], ...]
    private_document_text: str
    asset_files: dict[str, dict[str, str | None]]
    whole_page_files: tuple[str, ...]
    answer_safe_filename: str | None = None

    def public_snapshot(
        self,
        *,
        source_bytes: bytes | None = None,
    ) -> dict[str, Any]:
        return _public_source_snapshot(self, source_docx=source_bytes)


def _public_source_snapshot(
    source: ConfigSourceRecord | _ConfigSourceMetadata,
    *,
    source_docx: bytes | None,
) -> dict[str, Any]:
    blocks = source.private_blocks
    first_block = blocks[0] if blocks else {}
    return {
        "session_id": source.session_id,
        "source_id": source.source_id,
        "source_revision": source.source_revision,
        "safe_filename": source.safe_filename,
        "suffix": source.suffix,
        "size_bytes": source.size_bytes,
        "sha256_prefix": source.sha256[:12],
        "parse_state": "ready",
        "read_method": "whole_paper" if first_block.get("whole_paper_read_token") else "local",
        "answer_filename": source.answer_safe_filename,
        "printed_question_count": first_block.get("printed_question_count"),
        "questions": _public_questions_with_rich_content(
            source.questions,
            blocks,
            session_id=source.session_id,
            source_id=source.source_id,
            source_revision=source.source_revision,
            source_suffix=source.suffix,
            source_docx=source_docx,
        ),
        "ambiguous_assets": _public_ambiguous_assets(
            blocks,
            session_id=source.session_id,
            source_id=source.source_id,
        ),
        "assets": _public_source_assets(
            source.questions,
            blocks,
            session_id=source.session_id,
            source_id=source.source_id,
        ),
    }


class _OwnedFileRegistry:
    def __init__(self, filesystem: SecureRootFilesystem) -> None:
        self._filesystem = filesystem
        self._cleanup_paths: list[Path] = []
        self._cleanup_keys: set[str] = set()
        self._owned_paths: list[Path] = []
        self._owned_keys: set[str] = set()

    def register(self, path: Path, *, manifest_owned: bool = False) -> None:
        clean_path = Path(path)
        key = os.path.normcase(str(clean_path.resolve(strict=False)))
        if key not in self._cleanup_keys:
            self._cleanup_keys.add(key)
            self._cleanup_paths.append(clean_path)
        if manifest_owned and key not in self._owned_keys:
            self._owned_keys.add(key)
            self._owned_paths.append(clean_path)

    @property
    def owned_paths(self) -> tuple[Path, ...]:
        return tuple(self._owned_paths)

    def cleanup(self) -> None:
        try:
            self._filesystem.unlink_many(reversed(self._cleanup_paths))
        except SecureFilesystemError:
            pass


class ConfigSourceActivationBusyError(ConfigSourceError):
    pass


@dataclass(frozen=True, slots=True)
class QuestionDecision:
    question_id: str
    excluded: bool
    question_type: Literal[
        "choice",
        "multi_choice",
        "fill_blank",
        "calculation",
        "proof",
        "comprehensive",
    ] | None = None
    answer_confirmed: bool = False
    answer_override: str | None = None
    bank_match: Literal["same", "different", "reanalyze"] | None = None
    bank_question_id: int | None = None


@dataclass(frozen=True, slots=True)
class AmbiguousAssetDecision:
    candidate_id: str
    action: Literal["bind", "ignore"]
    question_id: str | None = None
    asset_kind: Literal["question", "answer"] | None = None


@dataclass(frozen=True, slots=True)
class PreparedGenerationInput:
    confirmed_blocks: tuple[dict[str, Any], ...]
    document_text: str
    question_images: dict[str, dict[str, str | list[str] | None]]
    whole_page_images: tuple[bytes, ...]


def decode_upload_filename(value: str | None) -> str:
    try:
        decoded = unquote(str(value or ""), errors="strict").strip()
    except (UnicodeError, ValueError):
        raise ConfigSourceInvalidError() from None
    if not decoded or len(decoded) > 1024 or any(ord(char) < 32 for char in decoded):
        raise ConfigSourceInvalidError()
    return decoded


class ConfigSourceService:
    def __init__(
        self,
        upload_config_dir: Path,
        *,
        max_upload_bytes: int = MAX_UPLOAD_BYTES,
        max_docx_member_bytes: int = MAX_DOCX_MEMBER_BYTES,
        max_docx_expanded_bytes: int = MAX_DOCX_EXPANDED_BYTES,
        max_pdf_pages: int = MAX_PDF_PAGES,
        max_image_bytes: int = MAX_IMAGE_BYTES,
        max_image_pixels: int = MAX_IMAGE_PIXELS,
        max_total_image_bytes: int = MAX_TOTAL_IMAGE_BYTES,
        max_total_image_pixels: int = MAX_TOTAL_IMAGE_PIXELS,
        max_manifest_bytes: int = MAX_MANIFEST_BYTES,
    ) -> None:
        self._files = SecureRootFilesystem(Path(upload_config_dir))
        self.upload_config_dir = self._files.root
        self.max_upload_bytes = int(max_upload_bytes)
        self.max_docx_member_bytes = int(max_docx_member_bytes)
        self.max_docx_expanded_bytes = int(max_docx_expanded_bytes)
        self.max_pdf_pages = int(max_pdf_pages)
        self.max_image_bytes = int(max_image_bytes)
        self.max_image_pixels = int(max_image_pixels)
        self.max_total_image_bytes = int(max_total_image_bytes)
        self.max_total_image_pixels = int(max_total_image_pixels)
        self.max_manifest_bytes = int(max_manifest_bytes)
        self._metadata_cache: OrderedDict[Path, tuple[dict[str, Any], _ConfigSourceMetadata]] = OrderedDict()
        self._metadata_cache_lock = threading.Lock()
        if min(
            self.max_upload_bytes,
            self.max_docx_member_bytes,
            self.max_docx_expanded_bytes,
            self.max_pdf_pages,
            self.max_image_bytes,
            self.max_image_pixels,
            self.max_total_image_bytes,
            self.max_total_image_pixels,
            self.max_manifest_bytes,
        ) <= 0:
            raise ValueError("config source limits must be positive")

    async def stage_and_parse(
        self,
        *,
        session_id: int,
        filename: str,
        chunks: AsyncIterator[bytes],
        answer_filename: str | None = None,
        answer_size: int | None = None,
        activation_guard: Callable[[], ContextManager[None]] | None = None,
        source_read_token: str | None = None,
        receive_read_only: bool = False,
        read_question_count: int | None = None,
        public_only: bool = False,
    ) -> ConfigSourceRecord | dict[str, Any]:
        clean_session_id = _positive_session_id(session_id)
        if source_read_token is not None and not _SOURCE_ID.fullmatch(source_read_token):
            raise ConfigSourceInvalidError()
        if (receive_read_only or read_question_count is not None) and source_read_token is None:
            raise ConfigSourceInvalidError()
        safe_filename, suffix = _safe_filename(filename)
        answer_safe_filename: str | None = None
        answer_suffix: str | None = None
        if answer_filename is not None:
            answer_safe_filename, answer_suffix = _safe_filename(answer_filename)
        clean_source_id = uuid.uuid4().hex
        source_dir = self._source_dir(clean_session_id, clean_source_id)
        from backend.files.storage_ledger import track_storage_files
        with track_storage_files(source_dir):
            self._prepare_source_dir(source_dir)
            # source_dir is already unique; atomic rewrites add their own UUID.
            temporary_path = source_dir / ".source.tmp"
            source_path = source_dir / f"source{suffix}"
            registry = _OwnedFileRegistry(self._files)
            digest = hashlib.sha256()
            prefix = b""
            size_bytes = 0
            answer_path = None
            completed = False
            try:
                registry.register(temporary_path)
                with self._files.create_exclusive(temporary_path, readable=answer_suffix is not None) as stream:
                    async for raw_chunk in chunks:
                        chunk = bytes(raw_chunk or b"")
                        if not chunk:
                            continue
                        size_bytes += len(chunk)
                        if size_bytes > self.max_upload_bytes:
                            raise ConfigSourceTooLargeError()
                        stream.write(chunk)
                        if answer_suffix is None:
                            digest.update(chunk)
                            if len(prefix) < 1024:
                                prefix += chunk[:1024 - len(prefix)]
                    if size_bytes <= 0:
                        raise ConfigSourceInvalidError()
                    if answer_suffix is not None:
                        if answer_size is None or not 0 < answer_size < size_bytes:
                            raise ConfigSourceInvalidError()
                        # 双文件请求按试卷、答案的顺序发送。公开大小只统计试卷。
                        size_bytes -= answer_size
                        answer_path = source_dir / f"answer-source{answer_suffix}"
                        source_sha256 = self._split_staged_pair(
                            stream, (suffix, size_bytes), (answer_path, answer_suffix, answer_size), registry,
                        )
                    else:
                        _validate_magic(prefix, suffix)
                        source_sha256 = digest.hexdigest()
                registry.register(source_path, manifest_owned=True)
                self._files.replace(temporary_path, source_path)
                answer_source_file = answer_path.name if answer_path is not None else None

                source_before_read = None
                answer_sha256 = None
                answer_bytes = None
                if source_read_token is not None:
                    answer_bytes = self._files.read_bytes(answer_path) if answer_path is not None else None
                    receipt_path = self._session_dir(clean_session_id) / f"whole-paper-{source_read_token}.json"
                    answer_sha256 = hashlib.sha256(answer_bytes).hexdigest() if answer_bytes is not None else None
                    inputs = {"paper": [safe_filename, source_sha256], "answer": [answer_safe_filename, answer_sha256]}
                    with session_config_lock(self.upload_config_dir, clean_session_id):
                        source_before_read = self._active_source_identity(clean_session_id)
                        receipt = self._read_json_object(receipt_path) if receipt_path.is_file() else {}
                        if not receipt and (receive_read_only or read_question_count is not None):
                            raise ConfigSourceParseError("whole_paper_read",
                                "找不到本次识读回执。可用「上传并拆题」继续，或清除选择后发起新识读。")
                        if receipt and receipt.get("inputs") != inputs:
                            raise ConfigSourceParseError("whole_paper_read", "这次识读对应的文件已变更，请重新选择文件。")
                        if receipt and receipt.get("source_before_read") != source_before_read:
                            return self._recovered_source_read(clean_session_id, source_read_token, public_only=public_only)
                    parse = asyncio.to_thread(
                        self._parse_staged_whole_paper, clean_session_id, source_path, registry,
                        answer_bytes, answer_suffix, source_read_token, receipt_path, receipt,
                        {"inputs": inputs, "source_before_read": source_before_read},
                        read_question_count,
                    )
                else:
                    parse = asyncio.to_thread(self._parse_staged_source, clean_session_id, suffix, source_path,
                                              source_dir, registry, answer_path)
                parse_task = asyncio.create_task(parse)
                try:
                    blocks, document_text, asset_files, whole_page_files = await asyncio.shield(parse_task)
                except asyncio.CancelledError:
                    await parse_task
                    raise
                del answer_bytes
                for block in blocks:
                    _strip_embedded_question_section_heading(block)
                if suffix == ".docx" and not source_read_token:
                    for block in blocks:
                        block["word_material_refs"] = _word_material_refs(block)
                questions = _question_previews(blocks, asset_files)
                manifest_path = source_dir / "manifest.json"
                registry.register(manifest_path, manifest_owned=True)
                expected_roles = _expected_inventory_roles(
                    source_dir=source_dir,
                    source_file=source_path.name,
                    answer_source_file=answer_source_file,
                    private_blocks=blocks,
                    asset_files=asset_files,
                    whole_page_files=whole_page_files,
                )
                registered_names = [
                    path.name
                    for path in registry.owned_paths
                    if path.name != "manifest.json"
                ]
                if (
                    len(registered_names) != len(set(registered_names))
                    or set(registered_names) != set(expected_roles)
                ):
                    raise ConfigSourceInvalidError()
                budgeted_assets = {
                    filename for entry in asset_files.values()
                    for filename in entry.values() if filename
                }
                file_inventory = self._staged_inventory(
                    source_path, size_bytes, source_sha256, expected_roles, budgeted_assets,
                    answer_sha256=answer_sha256,
                )
                owned_names = sorted({*expected_roles, "manifest.json"})
                manifest = {
                    "version": 2,
                    "session_id": clean_session_id,
                    "source_id": clean_source_id,
                    "source_revision": "",
                    "safe_filename": safe_filename,
                    "suffix": suffix,
                    "size_bytes": size_bytes,
                    "sha256": source_sha256,
                    "parse_state": "ready",
                    "source_file": source_path.name,
                    "owned_files": owned_names,
                    "file_inventory": file_inventory,
                    "questions": [asdict(question) for question in questions],
                    "private_blocks": blocks,
                    "private_document_text": document_text,
                    "asset_files": asset_files,
                    "whole_page_files": whole_page_files,
                }
                if answer_safe_filename is not None:
                    manifest["answer_safe_filename"] = answer_safe_filename
                    manifest["answer_source_file"] = answer_source_file
                source_revision = _canonical_source_revision(manifest)
                manifest["source_revision"] = source_revision
                if len((json.dumps(manifest, ensure_ascii=False, indent=2) + "\n").encode("utf-8")) > self.max_manifest_bytes:
                    # Preview acceleration must not reduce the accepted document
                    # size. Large sources can use the existing read-time fallback.
                    for block in blocks:
                        block.pop("_word_paragraphs", None)
                    source_revision = _canonical_source_revision(manifest)
                    manifest["source_revision"] = source_revision
                if len((json.dumps(manifest, ensure_ascii=False, indent=2) + "\n").encode("utf-8")) > self.max_manifest_bytes:
                    raise ConfigSourceInvalidError()
                with session_config_lock(self.upload_config_dir, clean_session_id):
                    guard = activation_guard() if activation_guard is not None else nullcontext()
                    with guard:
                        if source_read_token is not None and self._active_source_identity(clean_session_id) != source_before_read:
                            return self._recovered_source_read(clean_session_id, source_read_token, public_only=public_only)
                        record = self._activate_source_locked(manifest_path, manifest, public_only=public_only)
                completed = True
                if isinstance(record, _ConfigSourceMetadata):
                    return record.public_snapshot(source_bytes=self._snapshot_source_bytes(record))
                return record
            except ConfigSourceError:
                raise
            except Exception:
                raise ConfigSourceInvalidError() from None
            finally:
                if not completed:
                    registry.cleanup()

    def _active_source_identity(self, session_id: int) -> list[str] | None:
        path = self._active_path(session_id)
        self._assert_controlled_path(path)
        return list(self._read_active(session_id)) if path.is_file() else None

    def _recovered_source_read(
        self, session_id: int, token: str, *, public_only: bool,
    ) -> ConfigSourceRecord | dict[str, Any]:
        metadata = self._load_active_metadata(session_id)
        if not metadata.private_blocks or metadata.private_blocks[0].get("whole_paper_read_token") != token:
            raise ConfigSourceChangedError()
        if public_only:
            return metadata.public_snapshot(source_bytes=self._snapshot_source_bytes(metadata))
        return self._record_from_metadata(metadata)

    def _parse_staged_whole_paper(
        self, session_id: int, source_path: Path, registry: _OwnedFileRegistry,
        answer_bytes: bytes | None, answer_suffix: str | None, token: str,
        receipt_path: Path, receipt: dict, identity: dict, read_question_count: int | None,
    ) -> tuple[list[dict[str, Any]], str, dict[str, dict[str, str | None]], list[str]]:
        from backend.config_workspace.whole_paper_read import materialize_read, open_read_document, request_read

        unknown = "这次整卷识读尚无可确认的返回。请核对调用记录。"
        if receipt and "raw" not in receipt:
            raise ConfigSourceParseError("whole_paper_read", unknown)
        source_dir = source_path.parent

        def record_attempt(attempt: int) -> None:
            with session_config_lock(self.upload_config_dir, session_id):
                if self._active_source_identity(session_id) != identity["source_before_read"]:
                    raise ConfigSourceChangedError()
                if attempt != 1 or receipt_path.is_file():
                    raise ConfigSourceParseError("whole_paper_read", unknown)
                with self._files.create_exclusive(receipt_path) as stream:
                    stream.write(json.dumps(identity, ensure_ascii=False).encode("utf-8"))

        def open_document(stack, raw, suffix, name):
            if suffix == ".docx":
                _validate_docx_archive(raw, max_member_bytes=self.max_docx_member_bytes,
                                       max_expanded_bytes=self.max_docx_expanded_bytes)
            return stack.enter_context(open_read_document(raw, suffix, source_dir / name, max_pdf_pages=self.max_pdf_pages))

        with ExitStack() as stack:
            paper = open_document(stack, self._files.read_bytes(source_path), source_path.suffix, "paper")
            answer = open_document(stack, answer_bytes, answer_suffix, "answer") if answer_bytes is not None else None
            if "raw" not in receipt:
                result = request_read(paper, answer, token=token, record_attempt=record_attempt,
                                      max_image_bytes=self.max_total_image_bytes)
                receipt = {**identity, **result}
                self._files.write_json_atomic(receipt_path, receipt)
            return materialize_read(
                receipt, paper, answer or paper, source_dir=source_dir, token=token,
                separate_answer=answer is not None, max_image_pixels=self.max_image_pixels,
                write_asset=lambda path, data: _write_bytes_atomic(path, data, registry=registry, filesystem=self._files),
                teacher_count=read_question_count,
            )

    def _activate_source_locked(
        self,
        manifest_path: Path,
        manifest: dict[str, Any],
        *,
        public_only: bool,
    ) -> ConfigSourceRecord | _ConfigSourceMetadata:
        self._assert_controlled_directory(manifest_path.parent)
        active_path = self._active_path(manifest["session_id"])
        self._assert_controlled_path(active_path)
        metadata = self._metadata_from_manifest(manifest_path, manifest)
        if public_only:
            self._verify_staged_files(metadata)
            record = metadata
        else:
            record = self._record_from_metadata(metadata)
        self._files.write_json_atomic(manifest_path, manifest)
        self._files.write_json_atomic(
            active_path,
            {"source_id": manifest["source_id"], "source_revision": manifest["source_revision"]},
        )
        return record

    def _verify_staged_files(self, metadata: _ConfigSourceMetadata) -> None:
        directory = metadata.manifest_path.parent
        entries = metadata.file_inventory
        with closing(self._files.open_sibling_files(directory / name for name in entries)) as streams:
            for name, stream in zip(entries, streams, strict=True):
                entry = entries[name]
                if os.fstat(stream.fileno()).st_size != entry["size_bytes"]:
                    raise ConfigSourceInvalidError()
                if entry["role"] in {"question_asset", "whole_page"}:
                    _image_type(stream)

    def _parse_staged_source(
        self,
        session_id: int,
        suffix: str,
        source_path: Path,
        source_dir: Path,
        registry: _OwnedFileRegistry,
        answer_path: Path | None = None,
    ) -> tuple[list[dict[str, Any]], str, dict[str, dict[str, str | None]], list[str]]:
        key = (os.path.normcase(str(self.upload_config_dir)), int(session_id))
        with _PARSE_LOCKS_GUARD:
            parse_lock = _PARSE_LOCKS.setdefault(key, threading.Lock())
        with parse_lock:
            from question_bank.parsers.type_detector import RepeatedQuestionNumberError
            answer_suffix = answer_path.suffix if answer_path is not None else None
            try:
                if suffix == ".docx":
                    result = self._parse_docx(source_path, source_dir, registry)
                else:
                    result = self._parse_pdf(
                        source_path, source_dir, registry,
                        answer_path=answer_path if answer_suffix == ".pdf" else None,
                    )
                if answer_path is not None and (suffix == ".docx" or answer_suffix == ".docx"):
                    self._attach_separate_answers(result, answer_path, source_dir, registry)
            except RepeatedQuestionNumberError:
                raise ConfigSourceParseError("repeated_numbering") from None
            if not result[0]:
                raise ConfigSourceParseError("no_questions")
            for block in result[0]:
                block["material_order_checked"] = 2
            from backend.document_parsing.question_blocks import printed_paper_question_count
            if expected := printed_paper_question_count(result[1]):
                result[0][0]["printed_question_count"] = expected
            return result

    def _attach_separate_answers(self, result, answer_path: Path, source_dir, registry) -> None:
        """Reuse the same rich Word reader and PDF answer cropper for separate sources."""
        from backend.files.storage_ledger import track_storage_files
        with track_storage_files(source_dir):
            blocks, _text, assets, _pages = result
            if answer_path.suffix == ".pdf":
                from question_bank.document_pipeline.pipeline import QuestionDocumentPipeline
                from question_bank.importers.batch_importer import _extract_paper

                with self._open_staged_pdf(answer_path) as document:
                    with ExitStack() as tracked:
                        with tempfile.TemporaryDirectory(prefix="config-answer-") as temporary:
                            root = Path(temporary)
                            tracked.enter_context(track_storage_files(root))
                            extracted = _extract_paper(answer_path, asset_root=root / "images",
                                document_pipeline=QuestionDocumentPipeline(root / "ocr"),
                                operation_id="config-source-answer", colored_layers=False, read_material=True)
                    layout = extracted.pdf_layout or {}
                    raw, table_numbers = _paired_pdf_answers(document, blocks, layout.get("pages"))
                    self._read_pdf_material(document, blocks, "answer", source_dir, registry, table_numbers,
                                            layout.get("material_pages"))
                for block in blocks:
                    qid = str(block["question_id"])
                    image = raw.get(qid, {}).get("question")
                    if image:
                        ext, _ = _image_type(image)
                        output = source_dir / f"asset-{qid}-answer{ext}"
                        _write_bytes_atomic(output, image, registry=registry, filesystem=self._files)
                        assets.setdefault(qid, {"question": None})["answer"] = output.name
                    else:
                        block["needs_review"] = True
                return
            from backend.document_parsing.docx import separate_docx_answer_blocks
            content = self._files.read_bytes(answer_path)
            _validate_docx_archive(content, max_member_bytes=self.max_docx_member_bytes,
                max_expanded_bytes=self.max_docx_expanded_bytes)
            parser_root = source_dir / "a"
            self._files.ensure_directory(parser_root)
            parser_registry = _OwnedFileRegistry(self._files)
            def write_asset(path, data):
                parser_registry.register(path)
                self._files.ensure_directory(path.parent)
                self._files.atomic_write_bytes(path, data)
            try:
                answer_blocks = separate_docx_answer_blocks(content, blocks,
                    asset_root=parser_root, write_created_file=write_asset)
                _require_unambiguous_grid_answer_numbers(
                    blocks, {b["question_id"] for b in answer_blocks if b.get("answer_blocks")})
                copied, answer_assets = _copy_docx_assets(answer_blocks, source_dir=source_dir,
                    parser_root=parser_root, registry=registry, filesystem=self._files,
                    existing_candidates=sum(len(b.get("_ambiguous_assets", ())) for b in blocks))
                by_id = {b["question_id"]: b for b in copied}
                for block in blocks:
                    answer = by_id.get(block["question_id"], {})
                    block['answer_semantic_source'] = 'text'
                    for key in ("answer_text", "answer_html", "answer_blocks", "canonical_answer", "analysis", "analysis_html", "local_answer_trusted", "answer_evidence"):
                        if key in answer:
                            block[key] = answer[key]
                    if answer.get("parse_warnings"):
                        block.setdefault("parse_warnings", []).extend(answer["parse_warnings"])
                        block["needs_review"] = True
                    if answer.get("_ambiguous_assets"):
                        block.setdefault("_ambiguous_assets", []).extend(answer["_ambiguous_assets"])
                    if answer.get("material_issues"):
                        block.setdefault("material_issues", []).extend(answer["material_issues"])
                    qid = str(block["question_id"])
                    if answer_assets.get(qid, {}).get("answer"):
                        assets.setdefault(qid, {"question": None})["answer"] = answer_assets[qid]["answer"]
                    if not answer.get("answer_text") and not answer.get("answer_html"):
                        block["needs_review"] = True
                if not any(b.get("answer_text") or b.get("answer_html") or b.get("canonical_answer")
                           or b.get("_ambiguous_assets") or b.get("unlocated_word_answer_pictures") for b in copied):
                    raise ConfigSourceParseError('answer_unmatched')
            finally:
                parser_registry.cleanup()

    def _split_staged_pair(
        self,
        staged: io.BufferedRandom,
        paper: tuple[str, int],
        answer: tuple[Path, str, int],
        registry: _OwnedFileRegistry,
    ) -> str:
        """Keep the paper in the staging file and stream its appended answer out."""
        paper_suffix, paper_size = paper
        answer_path, answer_suffix, answer_size = answer
        paper_digest = hashlib.sha256()
        if staged.tell() != paper_size + answer_size:
            raise ConfigSourceInvalidError()
        staged.seek(0)
        _validate_magic(staged.read(min(paper_size, 1024)), paper_suffix)
        staged.seek(paper_size)
        _validate_magic(staged.read(min(answer_size, 1024)), answer_suffix)
        staged.seek(0)
        remaining = paper_size
        while remaining:
            chunk = staged.read(min(remaining, 1024 * 1024))
            if not chunk:
                raise ConfigSourceInvalidError()
            paper_digest.update(chunk)
            remaining -= len(chunk)
        registry.register(answer_path, manifest_owned=True)
        with self._files.create_exclusive(answer_path) as output:
            while chunk := staged.read(1024 * 1024):
                output.write(chunk)
        staged.truncate(paper_size)
        return paper_digest.hexdigest()

    def _staged_inventory(
        self,
        source_path: Path,
        source_size: int,
        source_sha256: str,
        roles: dict[str, dict[str, Any]],
        budgeted_assets: set[str],
        *,
        answer_sha256: str | None = None,
    ) -> dict[str, dict[str, Any]]:
        inventory = {source_path.name: {
            "role": "source", "size_bytes": source_size, "sha256": source_sha256,
        }}
        total_bytes = 0
        total_pixels = 0
        for name in sorted(roles.keys() - {source_path.name}):
            role = roles[name]
            path = self._owned_path(source_path.parent, name)
            if role["role"] == "answer_source":
                with self._files.open_read(path) as stream:
                    size = os.fstat(stream.fileno()).st_size
                    digest = answer_sha256 or hashlib.file_digest(stream, "sha256").hexdigest()
                if not size:
                    raise ConfigSourceInvalidError()
                inventory[name] = {**role, "size_bytes": size, "sha256": digest}
                continue
            content = self._files.read_bytes(path)
            size = len(content)
            if not size:
                raise ConfigSourceInvalidError()
            if name in budgeted_assets or role["role"] != "question_asset":
                width, height = _image_dimensions(content)
                pixels = width * height
                total_bytes += size
                total_pixels += pixels
                if (size > self.max_image_bytes or pixels > self.max_image_pixels
                        or total_bytes > self.max_total_image_bytes
                        or total_pixels > self.max_total_image_pixels):
                    raise ConfigSourceInvalidError()
            else:
                _image_type(content)
            inventory[name] = {**role, "size_bytes": size, "sha256": hashlib.sha256(content).hexdigest()}
        return inventory

    def load(
        self,
        *,
        session_id: int,
        source_id: str,
        require_active: bool = True,
        include_media: bool = True,
        question_media_only: bool = False,
    ) -> ConfigSourceRecord:
        metadata = self._load_metadata(
            session_id=session_id,
            source_id=source_id,
            require_active=require_active,
            include_media=include_media,
        )
        return self._record_from_metadata(
            metadata, include_media=include_media, question_media_only=question_media_only,
        )

    def load_for_generation(
        self,
        *,
        session_id: int,
        source_id: str,
        source_revision: str,
    ) -> ConfigSourceRecord:
        clean_revision = str(source_revision or "").strip()
        if not _SOURCE_REVISION.fullmatch(clean_revision):
            raise ConfigSourceChangedError()
        record = self.load(
            session_id=session_id,
            source_id=source_id,
            require_active=True,
        )
        if record.source_revision != clean_revision:
            raise ConfigSourceChangedError()
        return record

    def load_public(
        self,
        *,
        session_id: int,
        source_id: str,
        require_active: bool = False,
    ) -> dict[str, Any]:
        metadata = self._load_metadata(
            session_id=session_id,
            source_id=source_id,
            require_active=require_active,
        )
        return metadata.public_snapshot(
            source_bytes=self._snapshot_source_bytes(metadata),
        )

    def save_scan_question(
        self, *, session_id: int, source_id: str, source_revision: str, question_id: str,
        draft: str, activation_guard: Callable[[], ContextManager[None]],
    ) -> dict[str, Any]:
        from backend.document_parsing.pdf_scan_material import compile_scan_draft

        with session_config_lock(self.upload_config_dir, session_id), activation_guard():
            metadata = self._load_metadata(session_id=session_id, source_id=source_id, require_active=True)
            if metadata.source_revision != source_revision:
                raise ConfigSourceChangedError()
            block = next((item for item in metadata.private_blocks if item["question_id"] == question_id), None)
            if block is None or not (review := block.get("scan_review")):
                raise ConfigSourceNotFoundError()
            try:
                compile_scan_draft(draft, review["figures"], strict=True)
            except ValueError as exc:
                raise ConfigSourceParseError("material_unconfirmed", str(exc)) from None
            manifest = self._read_json_object(metadata.manifest_path)
            manifest.setdefault("scan_question_corrections", {})[question_id] = draft.strip()
            if len((json.dumps(manifest, ensure_ascii=False, indent=2) + "\n").encode("utf-8")) > self.max_manifest_bytes:
                raise ConfigSourceTooLargeError()
            corrected = self._metadata_from_manifest(metadata.manifest_path, manifest)
            self._files.write_json_atomic(metadata.manifest_path, manifest)
        return corrected.public_snapshot()

    def compare_word_material(self, *, session_id: int, source_id: str) -> dict[str, Any]:
        metadata = self._load_metadata(session_id=session_id, source_id=source_id,
                                       require_active=True, include_media=False)
        if metadata.suffix != ".docx" or (metadata.private_blocks and metadata.private_blocks[0].get("whole_paper_read_token")):
            raise ConfigSourceParseError("word_material", "原卷归属对照适用于本地拆题的 Word 试卷。")
        source = self._files.read_bytes(metadata.source_path)
        extracted_images: dict[str, bytes] = {}

        def remember_image(path, content):
            extracted_images[str(path)] = content

        fresh = parse_docx_question_blocks(
            source, temporary_root=metadata.source_path.parent, asset_root=metadata.source_path.parent,
            write_created_file=remember_image, read_created_file=extracted_images.__getitem__, preserve_preview_xml=True,
        )
        if not fresh or any("question_blocks" not in block for block in fresh):
            raise ConfigSourceParseError("word_material", "本次未能从原卷读到完整图文，无法比较归属。")
        saved_images = {name: entry["sha256"] for name, entry in metadata.file_inventory.items()
                        if entry["role"] == "question_asset" and entry["asset_kind"] == "question"}
        before = _word_material_locations(metadata.private_blocks, lambda path: saved_images.get(Path(path).name),
                                          legacy_assets=metadata.asset_files)
        fresh_images = {p: hashlib.sha256(extracted_images[p]).hexdigest()
                        for p in {p for block in fresh for p in _block_image_paths(block, "question")}}
        after = _word_material_locations(fresh, fresh_images.get)
        moves = []
        warnings = []
        for key in dict.fromkeys([*before, *after]):
            old = before.get(key, {})
            new = after.get(key, {})
            # Cancel identical occurrences, including a diagram reused by multiple questions.
            for place in old.keys() & new.keys():
                old_count, new_count = len(old[place]), len(new[place])
                old[place] = old[place][min(old_count, new_count):]
                new[place] = new[place][min(old_count, new_count):]
            old_items = [(qid, i) for qid, indexes in old.items() for i in indexes]
            new_items = [(qid, i) for qid, indexes in new.items() for i in indexes]
            if not old_items and not new_items:
                continue
            kind = key[0]
            if len(old_items) == len(new_items) == 1:
                moves.append({"kind": kind, "from_question_id": old_items[0][0],
                              "to_question_id": new_items[0][0], "asset_index": old_items[0][1]})
            else:
                prior = "、".join(dict.fromkeys(q for q, _ in old_items)) or "未定位"
                current = "、".join(dict.fromkeys(q for q, _ in new_items)) or "未定位"
                noun = "配图" if kind == "figure" else "表格"
                warnings.append(f"{noun}无法逐项对应。保存时：{prior}；本次重拆：{current}。")
        for block in fresh:
            if not _block_image_paths(block, "question"):
                for reference in _word_material_refs(block):
                    missing = "题图" if reference == "figure" else "表格"
                    warnings.append(f"{block['question_id']} 的原卷重拆题面仍缺{missing}。")
        for candidate in fresh[0].get("_ambiguous_assets", ()):
            if candidate["source_section"] == "question":
                warnings.append(f"原卷浮动图在 {candidate['previous_question_id']} 与 {candidate['next_question_id']} 之间，归属待核对。")
        return {"moves": moves, "warnings": list(dict.fromkeys(warnings))}

    def load_active_public(self, *, session_id: int) -> dict[str, Any]:
        metadata = self._load_active_metadata(session_id, recheck_active=False)
        return metadata.public_snapshot(
            source_bytes=self._snapshot_source_bytes(metadata),
        )

    def load_active_question_public(
        self, *, session_id: int, question_id: str, expected_sha256: str,
    ) -> dict[str, Any] | None:
        """Project one bound question. The asset endpoint reads its images on demand."""
        metadata = self._load_active_metadata(session_id, include_media=False)
        if metadata.sha256 != expected_sha256:
            return None
        question = next((item for item in metadata.questions if item.question_id == question_id), None)
        if question is None:
            return None
        source_dir = metadata.manifest_path.parent
        for filename in _question_asset_filenames(
            source_dir=source_dir, blocks=metadata.private_blocks,
            asset_files=metadata.asset_files, question_id=question_id, asset_kind="question",
        ):
            if not self._owned_path(source_dir, filename).is_file():
                raise ConfigSourceInvalidError()
        return _public_questions_with_rich_content(
            (question,), metadata.private_blocks,
            session_id=metadata.session_id, source_id=metadata.source_id,
            source_revision=metadata.source_revision, source_suffix=metadata.suffix,
            source_docx=self._snapshot_source_bytes(metadata),
        )[0]

    def _load_active_metadata(
        self, session_id: int, *, include_media: bool = True, recheck_active: bool = True,
    ) -> _ConfigSourceMetadata:
        clean_session_id = _positive_session_id(session_id)
        try:
            source_id, source_revision = self._read_active(clean_session_id)
            metadata = self._load_metadata(
                session_id=clean_session_id,
                source_id=source_id,
                require_active=recheck_active,
                include_media=include_media,
            )
        except ConfigSourceError:
            raise
        except Exception:
            raise ConfigSourceInvalidError() from None
        if metadata.activation_revision != source_revision:
            raise ConfigSourceChangedError()
        return metadata

    def _snapshot_source_bytes(
        self,
        metadata: _ConfigSourceMetadata,
    ) -> bytes | None:
        if metadata.suffix != ".docx" or _preview_word_paragraphs(metadata.private_blocks) is not None:
            return None
        try:
            return self._files.read_bytes(metadata.source_path)
        except SecureFilesystemError:
            return None

    def load_active_record(
        self, *, session_id: int, include_media: bool = True, question_media_only: bool = False,
        include_whole_pages: bool = True,
    ) -> ConfigSourceRecord:
        metadata = self._load_active_metadata(
            session_id, include_media=include_media and include_whole_pages,
        )
        return self._record_from_metadata(
            metadata, include_media=include_media,
            question_media_only=question_media_only,
            include_whole_pages=include_whole_pages,
        )

    def _load_metadata(
        self,
        *,
        session_id: int,
        source_id: str,
        require_active: bool,
        include_media: bool = True,
    ) -> _ConfigSourceMetadata:
        clean_session_id = _positive_session_id(session_id)
        clean_source_id = str(source_id or "").strip()
        if not _SOURCE_ID.fullmatch(clean_source_id):
            raise ConfigSourceNotFoundError()
        source_dir = self._source_dir(clean_session_id, clean_source_id)
        manifest_path = source_dir / "manifest.json"
        try:
            manifest = self._read_source_json(manifest_path, ConfigSourceNotFoundError)
            with self._metadata_cache_lock:
                cached = self._metadata_cache.get(manifest_path)
                metadata = cached[1] if cached is not None and cached[0] == manifest else None
            if metadata is None:
                metadata = self._metadata_from_manifest(manifest_path, manifest, check_media_files=include_media)
                with self._metadata_cache_lock:
                    self._metadata_cache[manifest_path] = (manifest, metadata)
                    self._metadata_cache.move_to_end(manifest_path)
                    while len(self._metadata_cache) > 8:
                        self._metadata_cache.popitem(last=False)
            else:
                # Cached parsing never bypasses the existing controlled-path
                # and missing-file checks; actual file bodies are checked when read.
                names = metadata.owned_names if include_media else (metadata.source_path.name,)
                self._files.require_sibling_files(source_dir, names)
        except ConfigSourceError:
            raise
        except Exception:
            raise ConfigSourceInvalidError() from None
        if require_active:
            try:
                active_source_id, active_revision = self._read_active(clean_session_id)
            except ConfigSourceError:
                raise ConfigSourceChangedError() from None
            if (
                active_source_id != metadata.source_id
                or active_revision != metadata.activation_revision
            ):
                raise ConfigSourceChangedError()
        return metadata

    def _asset_manifest(self, session_id: int, source_id: str) -> tuple[Path, dict[str, Any]]:
        """Read the asset directory only; do not rebuild every question preview."""
        clean_session_id = _positive_session_id(session_id)
        clean_source_id = str(source_id or "").strip()
        if not _SOURCE_ID.fullmatch(clean_source_id):
            raise ConfigSourceNotFoundError()
        source_dir = self._source_dir(clean_session_id, clean_source_id)
        try:
            manifest = self._read_json_object(source_dir / "manifest.json")
            if (
                manifest.get("parse_state") != "ready"
                or manifest.get("session_id") != clean_session_id
                or manifest.get("source_id") != clean_source_id
            ):
                raise ConfigSourceInvalidError()
        except ConfigSourceError:
            raise
        except Exception:
            raise ConfigSourceNotFoundError() from None
        return source_dir, manifest

    def _read_manifest_asset(
        self, source_dir: Path, manifest: dict[str, Any], filename: str,
        expected_role: dict[str, str],
    ) -> tuple[bytes, str]:
        try:
            inventory_entry = manifest["file_inventory"][filename]
            if (
                filename not in manifest["owned_files"]
                or not isinstance(inventory_entry, dict)
                or any(inventory_entry.get(key) != value for key, value in expected_role.items())
            ):
                raise ConfigSourceInvalidError()
            content = self._files.read_bytes(self._owned_path(source_dir, filename))
            if len(content) != inventory_entry.get("size_bytes"):
                raise ConfigSourceInvalidError()
            _suffix, media_type = _image_type(content)
        except Exception:
            raise ConfigAssetNotFoundError() from None
        return content, media_type

    def read_asset(
        self,
        *,
        session_id: int,
        source_id: str,
        question_id: str,
        asset_kind: str,
        asset_index: int | None = None,
    ) -> tuple[bytes, str]:
        kind = str(asset_kind or "").strip()
        clean_question_id = str(question_id or "").strip()
        if kind not in {"question", "answer"} or not _QUESTION_ID.fullmatch(
            clean_question_id
        ):
            raise ConfigAssetNotFoundError()
        source_dir, manifest = self._asset_manifest(session_id, source_id)
        entry = manifest.get("asset_files", {}).get(clean_question_id)
        legacy_filename = entry.get(kind) if isinstance(entry, dict) else None
        if asset_index is None:
            filename = legacy_filename
        else:
            if (
                not isinstance(asset_index, int)
                or isinstance(asset_index, bool)
                or asset_index < 0
            ):
                raise ConfigAssetNotFoundError()
            try:
                filenames = _question_asset_filenames(
                    source_dir=source_dir,
                    blocks=manifest["private_blocks"],
                    asset_files=manifest["asset_files"],
                    question_id=clean_question_id,
                    asset_kind=kind,
                )
            except Exception:
                raise ConfigAssetNotFoundError() from None
            filename = (
                filenames[asset_index]
                if asset_index < len(filenames)
                else None
            )
        if not isinstance(filename, str) or not filename:
            raise ConfigAssetNotFoundError()
        return self._read_manifest_asset(source_dir, manifest, filename, {
            "role": "question_asset", "question_id": clean_question_id, "asset_kind": kind,
        })

    def read_ambiguous_asset(
        self,
        *,
        session_id: int,
        source_id: str,
        candidate_id: str,
    ) -> tuple[bytes, str]:
        clean_candidate_id = str(candidate_id or "").strip()
        if not re.fullmatch(r"A[1-9]\d{0,3}", clean_candidate_id):
            raise ConfigAssetNotFoundError()
        source_dir, manifest = self._asset_manifest(session_id, source_id)
        candidate = next(
            (
                item
                for item in _ambiguous_assets_from_blocks(manifest["private_blocks"])
                if item["candidate_id"] == clean_candidate_id
            ),
            None,
        )
        if candidate is None:
            raise ConfigAssetNotFoundError()
        filename = str(candidate["filename"])
        return self._read_manifest_asset(source_dir, manifest, filename, {
            "role": "ambiguous_asset", "candidate_id": clean_candidate_id,
        })

    def apply_teacher_decisions(
        self,
        record: ConfigSourceRecord,
        decisions: Sequence[QuestionDecision],
        asset_decisions: Sequence[AmbiguousAssetDecision] = (),
    ) -> PreparedGenerationInput:
        known = {question.question_id for question in record.questions}
        by_id: dict[str, QuestionDecision] = {}
        for decision in decisions:
            question_id = str(decision.question_id or "").strip()
            if question_id not in known:
                raise ValueError("unknown question decision")
            if question_id in by_id:
                raise ValueError("duplicate question decision")
            if (
                decision.question_type is not None
                and decision.question_type not in _ALLOWED_QUESTION_TYPES
            ):
                raise ValueError("unsupported question type")
            if decision.bank_match is not None and decision.bank_match not in {
                "same",
                "different",
                "reanalyze",
            }:
                raise ValueError("unsupported bank match decision")
            if decision.bank_match == "same" and (
                not isinstance(decision.bank_question_id, int)
                or isinstance(decision.bank_question_id, bool)
                or decision.bank_question_id <= 0
            ):
                raise ValueError("bank decision requires a bank question")
            by_id[question_id] = decision

        ambiguous_candidates = {
            item["candidate_id"]: item
            for item in _ambiguous_assets_from_blocks(record.private_blocks)
        }
        automatic_assets = _automatic_asset_bindings(record)
        candidates = {**automatic_assets, **ambiguous_candidates}
        asset_by_id: dict[str, AmbiguousAssetDecision] = {}
        for decision in asset_decisions:
            candidate_id = str(decision.candidate_id or "").strip()
            candidate = candidates.get(candidate_id)
            if candidate is None or candidate_id in asset_by_id:
                raise ValueError("invalid ambiguous asset decision")
            if decision.action == "ignore":
                if decision.question_id is not None or decision.asset_kind is not None:
                    raise ValueError("ignored asset cannot have a binding target")
            elif decision.action == "bind":
                if (
                    decision.question_id not in known
                    or decision.asset_kind not in {"question", "answer"}
                ):
                    raise ValueError("asset target is invalid")
            else:
                raise ValueError("ambiguous asset action is invalid")
            asset_by_id[candidate_id] = decision

        unresolved_question_ids = {
            str(candidate[key])
            for candidate_id, candidate in ambiguous_candidates.items()
            if candidate_id not in asset_by_id
            for key in ("previous_question_id", "next_question_id")
        }
        question_images: dict[str, dict[str, str | list[str] | None]] = {
            question_id: {"question": None, "answer": None}
            for question_id in known
        }

        def append_image(question_id: str, asset_kind: str, encoded: str) -> None:
            target = question_images.setdefault(
                question_id, {"question": None, "answer": None}
            )
            existing = target.get(asset_kind)
            if existing is None:
                target[asset_kind] = encoded
            elif isinstance(existing, str):
                target[asset_kind] = [existing, encoded]
            elif isinstance(existing, list) and all(
                isinstance(item, str) and item for item in existing
            ):
                if len(existing) >= 32:
                    raise ValueError("asset target contains too many images")
                existing.append(encoded)
            else:
                raise ConfigSourceInvalidError()

        for asset_id, automatic in automatic_assets.items():
            decision = asset_by_id.get(asset_id)
            if decision is not None and decision.action == "ignore":
                continue
            target_question_id = (
                str(decision.question_id)
                if decision is not None
                else str(automatic["question_id"])
            )
            target_kind = (
                str(decision.asset_kind)
                if decision is not None
                else str(automatic["asset_kind"])
            )
            append_image(target_question_id, target_kind, str(automatic["encoded"]))

        current_metadata: _ConfigSourceMetadata | None = None
        if any(
            candidate_id in ambiguous_candidates and decision.action == "bind"
            for candidate_id, decision in asset_by_id.items()
        ):
            current_metadata = self._load_metadata(
                session_id=record.session_id,
                source_id=record.source_id,
                require_active=True,
            )
            if current_metadata.source_revision != record.source_revision:
                raise ConfigSourceChangedError()
        for candidate_id, decision in asset_by_id.items():
            if candidate_id not in ambiguous_candidates or decision.action != "bind":
                continue
            assert current_metadata is not None
            candidate = candidates[candidate_id]
            filename = str(candidate["filename"])
            content = self._files.read_bytes(
                self._owned_path(record.manifest_path.parent, filename)
            )
            self._validate_inventory_content(current_metadata, filename, content)
            inventory_entry = current_metadata.file_inventory.get(filename)
            if (
                not isinstance(inventory_entry, dict)
                or inventory_entry.get("role") != "ambiguous_asset"
                or inventory_entry.get("candidate_id") != candidate_id
            ):
                raise ConfigSourceInvalidError()
            _image_type(content)
            encoded = base64.b64encode(content).decode("ascii")
            assert decision.asset_kind is not None
            append_image(str(decision.question_id), decision.asset_kind, encoded)

        confirmed: list[dict[str, Any]] = []
        included_ids: set[str] = set()
        for private_block in record.private_blocks:
            block = copy.deepcopy(private_block)
            block.pop("_word_paragraphs", None)
            question_id = str(block.get("question_id") or "").strip()
            decision = by_id.get(question_id)
            if decision is not None and decision.excluded:
                continue
            if question_id in unresolved_question_ids:
                continue
            _strip_embedded_question_section_heading(block)
            block.pop("response_form_fact", None)
            if decision is not None and decision.question_type is not None:
                block["question_type"] = decision.question_type
                block["question_type_confirmed"] = True
            else:
                block["question_type_confirmed"] = False
            if decision is not None and decision.answer_confirmed:
                if decision.answer_override is not None:
                    block["answer_text"] = decision.answer_override
                block["answer_confirmed"] = True
            if (not record.whole_paper_read_token and "answer" in block.get("pdf_material_roles", ())
                    and question_id in record.private_answer_files
                    and block.get("answer_text") == private_block.get("answer_text")
                    and question_images[question_id].get("answer")
                        == record.private_question_images.get(question_id, {}).get("answer")):
                block["_original_pdf_answer_crop"] = record.private_answer_files[question_id]
            confirmed.append(block)
            included_ids.add(question_id)
        return PreparedGenerationInput(
            confirmed_blocks=tuple(confirmed),
            document_text=record.private_document_text,
            question_images={
                question_id: copy.deepcopy(images)
                for question_id, images in question_images.items()
                if question_id in included_ids
                and any(images.get(kind) is not None for kind in ("question", "answer"))
            },
            whole_page_images=record.private_whole_page_images,
        )

    def resolve_asset_decision_overrides(
        self,
        record: ConfigSourceRecord,
        asset_decisions: Sequence[AmbiguousAssetDecision],
    ) -> tuple[dict[str, Any], ...]:
        """Translate teacher asset decisions into import-time image overrides.

        Word decisions carry the selected asset ID and the revision that assigned it.
        The digest remains available for older jobs and other source formats.
        Validation mirrors apply_teacher_decisions.
        """
        known = {question.question_id for question in record.questions}
        ambiguous_candidates = {
            item["candidate_id"]: item
            for item in _ambiguous_assets_from_blocks(record.private_blocks)
        }
        automatic_assets = _automatic_asset_bindings(record)
        candidates = {**automatic_assets, **ambiguous_candidates}
        seen: set[str] = set()
        overrides: list[dict[str, Any]] = []
        for decision in asset_decisions:
            candidate_id = str(decision.candidate_id or "").strip()
            candidate = candidates.get(candidate_id)
            if candidate is None or candidate_id in seen:
                raise ValueError("invalid ambiguous asset decision")
            seen.add(candidate_id)
            action = str(decision.action or "").strip()
            if action == "ignore":
                if decision.question_id is not None or decision.asset_kind is not None:
                    raise ValueError("ignored asset cannot have a binding target")
            elif action == "bind":
                if (
                    decision.question_id not in known
                    or decision.asset_kind not in {"question", "answer"}
                ):
                    raise ValueError("asset target is invalid")
            else:
                raise ValueError("ambiguous asset action is invalid")
            if candidate_id in automatic_assets:
                content = base64.b64decode(str(candidate["encoded"]), validate=True)
            else:
                content = self._files.read_bytes(
                    self._owned_path(
                        record.manifest_path.parent,
                        str(candidate["filename"]),
                    )
                )
            digest = hashlib.sha256(content).hexdigest()
            if action == "ignore":
                overrides.append(
                    {
                        "sha256": digest,
                        "action": "ignore",
                        "question_number": None,
                        "asset_kind": None,
                    }
                )
            else:
                overrides.append(
                    {
                        "sha256": digest,
                        "action": "bind",
                        "question_number": str(decision.question_id).removeprefix("Q"),
                        "asset_kind": str(decision.asset_kind),
                    }
                )
            if record.suffix == ".docx" or str(record.answer_safe_filename or "").lower().endswith(".docx"):
                overrides[-1].update(candidate_id=candidate_id, source_id=record.source_id,
                                     source_revision=record.source_revision)
        return tuple(overrides)

    def prepare_generation_input(
        self,
        record: ConfigSourceRecord,
        decisions: Sequence[QuestionDecision],
        generation_mode: str,
        asset_decisions: Sequence[AmbiguousAssetDecision] = (),
        *,
        required_question_ids: Collection[str] = (),
    ) -> PreparedGenerationInput:
        mode = str(generation_mode or "").strip()
        if mode == "per_question":
            mode = "batched"
        if mode != "batched":
            raise ValueError("unsupported config generation mode")
        prepared = self.apply_teacher_decisions(record, decisions, asset_decisions)
        included = {block["question_id"] for block in prepared.confirmed_blocks}
        pending = [qid for qid in required_question_ids if qid not in included]
        if pending:
            raise ConfigSourceParseError("material_unconfirmed",
                f"{'、'.join(pending)} 的配图归属待核对，请在拆题结果中指定图片位置。")
        if not prepared.confirmed_blocks:
            raise ValueError("at least one included question is required")
        return prepared

    def cleanup_inactive(
        self,
        *,
        session_id: int,
        referenced_source_ids: Collection[str],
    ) -> tuple[str, ...]:
        clean_session_id = _positive_session_id(session_id)
        referenced = {
            str(item).strip()
            for item in referenced_source_ids
            if _SOURCE_ID.fullmatch(str(item).strip())
        }
        pending_source_ids: list[str] = []
        pending_paths: list[Path] = []
        with session_config_lock(self.upload_config_dir, clean_session_id):
            try:
                active_source_id, active_revision = self._read_active(clean_session_id)
                active_metadata = self._load_metadata(
                    session_id=clean_session_id,
                    source_id=active_source_id,
                    require_active=False,
                )
                if active_metadata.activation_revision != active_revision:
                    return ()
            except ConfigSourceError:
                return ()
            session_dir = self._session_dir(clean_session_id)
            try:
                self._assert_controlled_directory(session_dir)
            except ConfigSourceError:
                return ()
            for source_dir in sorted(session_dir.iterdir(), key=lambda item: item.name):
                source_id = source_dir.name
                if (
                    not _SOURCE_ID.fullmatch(source_id)
                    or source_id == active_source_id
                    or source_id in referenced
                    or not source_dir.is_dir()
                    or is_reparse_path(source_dir)
                ):
                    continue
                manifest_path = source_dir / "manifest.json"
                try:
                    self._assert_controlled_path(manifest_path)
                    manifest = self._read_json_object(manifest_path)
                    metadata = self._metadata_from_manifest(manifest_path, manifest)
                    if metadata.source_id != source_id:
                        continue
                    owned_paths = [
                        self._owned_path(source_dir, name)
                        for name in sorted(metadata.owned_names)
                    ]
                except Exception:
                    continue
                pending_paths.extend(
                    path for path in owned_paths if path != manifest_path
                )
                pending_paths.append(manifest_path)
                pending_source_ids.append(source_id)
            try:
                self._files.unlink_many(pending_paths)
            except SecureFilesystemError:
                return ()
        return tuple(pending_source_ids)

    def _validate_inventory_content(
        self,
        metadata: _ConfigSourceMetadata,
        filename: str,
        content: bytes,
    ) -> None:
        inventory_entry = metadata.file_inventory.get(filename)
        if (
            not isinstance(inventory_entry, dict)
            or len(content) != inventory_entry.get("size_bytes")
        ):
            raise ConfigSourceInvalidError()

    def _parse_docx(
        self,
        source_path: Path,
        source_dir: Path,
        registry: _OwnedFileRegistry,
    ) -> tuple[
        list[dict[str, Any]],
        str,
        dict[str, dict[str, str | None]],
        list[str],
    ]:
        file_bytes = self._files.read_bytes(source_path)
        _validate_docx_archive(
            file_bytes,
            max_member_bytes=self.max_docx_member_bytes,
            max_expanded_bytes=self.max_docx_expanded_bytes,
        )
        parser_root = source_dir / "p"
        self._files.ensure_directory(parser_root)
        parser_io_root = _extended_length_path(parser_root)
        parser_registry = _OwnedFileRegistry(self._files)

        def write_parser_asset(path: Path, content: bytes) -> None:
            parser_registry.register(path)
            self._files.ensure_directory(path.parent)
            self._files.atomic_write_bytes(path, content)

        try:
            document_text_parts: list[str] = []
            blocks = parse_docx_question_blocks(
                file_bytes,
                temporary_root=parser_io_root,
                asset_root=parser_io_root / "assets",
                register_created_file=parser_registry.register,
                write_created_file=write_parser_asset,
                document_text_out=document_text_parts,
                preserve_preview_xml=True,
            )
            document_text = "\n".join(document_text_parts)
            for block in blocks:
                if isinstance(block, dict):
                    block.setdefault("semantic_source", "text")
            private_blocks, asset_files = _copy_docx_assets(
                blocks,
                source_dir=source_dir,
                parser_root=parser_io_root,
                registry=registry,
                filesystem=self._files,
            )
            return private_blocks, document_text, asset_files, []
        finally:
            parser_registry.cleanup()

    @contextmanager
    def _open_staged_pdf(self, path: Path):
        import fitz

        with ExitStack() as stack:
            try:
                stream = stack.enter_context(self._files.open_read(path, stable=True))
                try:
                    mapped = stack.enter_context(mmap.mmap(stream.fileno(), 0, access=mmap.ACCESS_READ))
                except (OSError, ValueError):
                    document = fitz.open(stream=stream.read(), filetype="pdf")
                else:
                    data = stack.enter_context(memoryview(mapped))
                    try:
                        document = fitz.open(stream=data, filetype="pdf")
                    except TypeError:
                        document = fitz.open(stream=stream.read(), filetype="pdf")
                stack.enter_context(document)
            except Exception:
                raise ConfigSourceInvalidError() from None
            yield document

    def _parse_pdf(
        self,
        source_path: Path,
        source_dir: Path,
        registry: _OwnedFileRegistry,
        *,
        answer_path: Path | None = None,
    ) -> tuple[
        list[dict[str, Any]],
        str,
        dict[str, dict[str, str | None]],
        list[str],
    ]:
        from backend.files.storage_ledger import track_storage_files
        with track_storage_files(source_dir), ExitStack() as documents:
            paper_document = documents.enter_context(self._open_staged_pdf(source_path))
            answer_document = documents.enter_context(self._open_staged_pdf(answer_path)) if answer_path else None
            for document in (paper_document, answer_document):
                if document is None:
                    continue
                page_count = len(document)
                if page_count > self.max_pdf_pages:
                    raise ConfigSourceTooLargeError()
                if page_count <= 0:
                    raise ConfigSourceInvalidError()

            from question_bank.document_pipeline.pipeline import QuestionDocumentPipeline
            from question_bank.importers.batch_importer import _extract_paper
            from backend.document_parsing.rubric_auto_cropper import (
                extract_pdf_images,
                extract_pdf_question_images,
                locate_pdf_question_regions,
                parse_pdf_question_blocks,
            )

            # Reuse the bank's local PDF extraction, including layout coordinates.
            # Temporary OCR assets never become persistent source references.
            with ExitStack() as tracked:
                with tempfile.TemporaryDirectory(prefix="config-pdf-") as workdir:
                    tracked.enter_context(track_storage_files(Path(workdir)))
                    extracted = _extract_paper(
                        source_path, asset_root=Path(workdir) / "images",
                        document_pipeline=QuestionDocumentPipeline(Path(workdir) / "ocr"),
                        operation_id="config-source", read_material=True,
                    )
                    document_text = extracted.text
                    layout = extracted.pdf_layout
                    answer_layout = {}
                    answer_layout_pages = None
                    if answer_path is not None:
                        # 答案文件里的红字分数不是彩色答案层，跳过按颜色拆层。
                        answer_extracted = _extract_paper(
                            answer_path, asset_root=Path(workdir) / "answer-images",
                            document_pipeline=QuestionDocumentPipeline(
                                Path(workdir) / "answer-ocr"
                            ),
                            operation_id="config-source-answer",
                            colored_layers=False, read_material=True,
                        )
                        answer_layout = answer_extracted.pdf_layout or {}
                        answer_layout_pages = answer_layout.get("pages")
            question_pdf = layout.get("question_pdf", paper_document)
            regions = locate_pdf_question_regions(question_pdf, layout_pages=layout.get("pages"),
                                                  original_pdf=paper_document)
            blocks = flag_question_number_gaps(parse_pdf_question_blocks(
                regions, separate_answer_text=document_text if layout.get("answer_pdf") else "",
                source_only=True,
            ))
            positions = {}
            table_numbers = set()
            crop_options = {"question_regions": regions, "crop_positions": positions, "answer_table_numbers": table_numbers}
            if layout.get("answer_pdf"):
                raw_assets = extract_pdf_question_images(question_pdf, blocks, include_answer=False, **crop_options)
                answer_assets = extract_pdf_question_images(layout["answer_pdf"], blocks, include_answer=False,
                                                           question_regions=regions)
                for qid, values in raw_assets.items():
                    values["answer"] = answer_assets.get(qid, {}).get("question")
                    if values["answer"]:
                        positions[qid]["answer"] = positions[qid]["question"]
            else:
                raw_assets = extract_pdf_question_images(paper_document, blocks, **crop_options) if blocks else {}
            for block in blocks:
                block["pdf_regions"] = positions.get(block["question_id"], {})
                block["pdf_boundaries_checked"] = PDF_BOUNDARY_REVISION
            if answer_document is not None and blocks:
                answer_assets, table_numbers = _paired_pdf_answers(answer_document, blocks, answer_layout_pages)
                for qid, values in raw_assets.items():
                    values["answer"] = answer_assets.get(qid, {}).get("question")
            if any(not raw_assets.get(str(block.get("question_id")), {}).get("question") for block in blocks):
                raise ConfigSourceParseError("missing_crops")
            self._read_pdf_material(question_pdf, blocks, "question", source_dir, registry,
                                    recognized=layout.get("material_pages"),
                                    complete_question_crops={qid for qid, images in raw_assets.items() if images.get("question")})
            answer_pdf = answer_document if answer_document is not None else layout.get("answer_pdf") or paper_document
            self._read_pdf_material(answer_pdf,
                                    blocks, "answer", source_dir, registry, table_numbers,
                                    answer_layout.get("material_pages") if answer_document is not None else
                                    layout.get("answer_material_pages" if layout.get("answer_pdf") else "material_pages"),
                                    complete_answer_crops={qid for qid, images in raw_assets.items() if images.get("answer")})
            raw_pages = extract_pdf_images(paper_document)
            asset_files: dict[str, dict[str, str | None]] = {}
            known_ids = {str(block.get("question_id") or "") for block in blocks}
            for question_id, values in raw_assets.items():
                if question_id not in known_ids or not isinstance(values, dict):
                    continue
                entry: dict[str, str | None] = {"question": None, "answer": None}
                for kind in ("question", "answer"):
                    content = values.get(kind)
                    if not isinstance(content, bytes) or not content:
                        continue
                    suffix, _media_type = _image_type(content)
                    output = source_dir / f"asset-{question_id}-{kind}{suffix}"
                    _write_bytes_atomic(
                        output,
                        content,
                        registry=registry,
                        filesystem=self._files,
                    )
                    entry[kind] = output.name
                if entry["question"] or entry["answer"]:
                    asset_files[question_id] = entry
            whole_page_files: list[str] = []
            for index, content in enumerate(raw_pages, start=1):
                if not isinstance(content, bytes) or not content:
                    raise ConfigSourceInvalidError()
                suffix, _media_type = _image_type(content)
                output = source_dir / f"whole-page-{index:04d}{suffix}"
                _write_bytes_atomic(
                    output,
                    content,
                    registry=registry,
                    filesystem=self._files,
                )
                whole_page_files.append(output.name)
            return blocks, document_text, asset_files, whole_page_files

    def _read_pdf_material(self, content, blocks, role, source_dir, registry, table_numbers=(),
                           recognized=None, *, complete_answer_crops=(), complete_question_crops=()):
        from backend.document_parsing.pdf_material import read_pdf_material

        def save(qid, kind, index, data):
            path = source_dir / f"material-{qid}-{kind}-{index}.png"
            _write_bytes_atomic(path, data, registry=registry, filesystem=self._files)
            return path

        read_pdf_material(content, blocks, role, save, table_numbers=table_numbers, recognized=recognized,
                          complete_answer_crops=complete_answer_crops, complete_question_crops=complete_question_crops)

    def _metadata_from_manifest(
        self,
        manifest_path: Path,
        manifest: dict[str, Any],
        *, check_media_files: bool = True,
    ) -> _ConfigSourceMetadata:
        self._assert_controlled_path(manifest_path)
        expected_manifest_keys = {
            "version",
            "session_id",
            "source_id",
            "source_revision",
            "safe_filename",
            "suffix",
            "size_bytes",
            "sha256",
            "parse_state",
            "source_file",
            "owned_files",
            "file_inventory",
            "questions",
            "private_blocks",
            "private_document_text",
            "asset_files",
            "whole_page_files",
        }
        if not (expected_manifest_keys - {"version"}).issubset(manifest):
            raise ConfigSourceInvalidError()
        session_id = int(manifest.get("session_id"))
        source_id = str(manifest.get("source_id") or "")
        source_revision = str(manifest.get("source_revision") or "")
        safe_filename = str(manifest.get("safe_filename") or "")
        suffix = str(manifest.get("suffix") or "")
        sha256 = str(manifest.get("sha256") or "")
        size_bytes = int(manifest.get("size_bytes"))
        if (
            manifest.get("parse_state") != "ready"
            or session_id <= 0
            or not _SOURCE_ID.fullmatch(source_id)
            or not _SOURCE_REVISION.fullmatch(source_revision)
            or not _SHA256.fullmatch(sha256)
            or suffix not in {".docx", ".pdf"}
            or size_bytes <= 0
            or _safe_filename(safe_filename) != (safe_filename, suffix)
            or manifest_path.parent.name != source_id
            or manifest_path.parent.parent.name != f"session-{session_id}"
        ):
            raise ConfigSourceInvalidError()
        answer_safe_filename = manifest.get("answer_safe_filename")
        if answer_safe_filename is not None:
            try:
                valid_answer_name = _safe_filename(answer_safe_filename)[0] == answer_safe_filename
            except ConfigSourceError:
                valid_answer_name = False
            if not isinstance(answer_safe_filename, str) or not valid_answer_name:
                raise ConfigSourceInvalidError()

        owned_names = manifest.get("owned_files")
        if (
            not isinstance(owned_names, list)
            or "manifest.json" not in owned_names
            or len(owned_names) != len(set(owned_names))
            or owned_names != sorted(owned_names)
        ):
            raise ConfigSourceInvalidError()
        if any(not isinstance(name, str) or not name or Path(name).name != name
               or name in {".", ".."} for name in owned_names):
            raise ConfigSourceInvalidError()
        owned = frozenset(owned_names)
        source_file = str(manifest.get("source_file") or "")
        if source_file not in owned or source_file == "manifest.json":
            raise ConfigSourceInvalidError()
        source_path = manifest_path.parent / source_file
        required_files = {source_file}

        raw_questions = manifest.get("questions")
        if not isinstance(raw_questions, list) or len(raw_questions) > MAX_PDF_PAGES:
            raise ConfigSourceInvalidError()
        questions = tuple(_question_from_dict(item) for item in raw_questions)
        private_blocks = manifest.get("private_blocks")
        if not isinstance(private_blocks, list) or any(
            not isinstance(block, dict) for block in private_blocks
        ):
            raise ConfigSourceInvalidError()
        document_text = manifest.get("private_document_text")
        if not isinstance(document_text, str):
            raise ConfigSourceInvalidError()

        asset_files = manifest.get("asset_files")
        if not isinstance(asset_files, dict):
            raise ConfigSourceInvalidError()
        normalized_assets: dict[str, dict[str, str | None]] = {}
        for question_id, raw_entry in asset_files.items():
            if (
                not _QUESTION_ID.fullmatch(str(question_id))
                or not isinstance(raw_entry, dict)
                or set(raw_entry) != {"question", "answer"}
            ):
                raise ConfigSourceInvalidError()
            normalized: dict[str, str | None] = {"question": None, "answer": None}
            for kind in ("question", "answer"):
                filename = raw_entry.get(kind)
                if filename is None:
                    continue
                if not isinstance(filename, str) or filename not in owned:
                    raise ConfigSourceInvalidError()
                if check_media_files:
                    required_files.add(filename)
                normalized[kind] = filename
            if normalized["question"] or normalized["answer"]:
                normalized_assets[str(question_id)] = normalized

        whole_page_files = manifest.get("whole_page_files")
        if (
            not isinstance(whole_page_files, list)
            or len(whole_page_files) > self.max_pdf_pages
            or len(whole_page_files) != len(set(whole_page_files))
        ):
            raise ConfigSourceInvalidError()
        normalized_whole_pages: list[str] = []
        for filename in whole_page_files:
            if not isinstance(filename, str) or filename not in owned:
                raise ConfigSourceInvalidError()
            if check_media_files:
                required_files.add(filename)
            normalized_whole_pages.append(filename)
        try:
            self._files.require_sibling_files(manifest_path.parent, required_files)
        except (OSError, SecureFilesystemError):
            raise ConfigSourceInvalidError() from None
        block_question_ids = {
            str(block.get("question_id") or "").strip() for block in private_blocks
        }
        if not set(normalized_assets).issubset(block_question_ids):
            raise ConfigSourceInvalidError()
        # Enrich a legacy preview in memory. Its files, revision and saved teacher decisions stay intact.
        from backend.document_parsing.question_blocks import check_saved_material_order
        private_blocks = copy.deepcopy(private_blocks)
        word_roles = set()
        if suffix == ".docx":
            word_roles.add("题面")
        if (answer_safe_filename or safe_filename).lower().endswith(".docx"):
            word_roles.add("参考答案")
        for block in private_blocks:
            if word_roles and block.get("material_issues"):
                # Old manifests stored the warning text, without a code or source format.
                block["material_issues"] = [
                    issue for issue in block["material_issues"]
                    if not ((match := _OLD_WORD_FLOAT_WARNING.fullmatch(issue)) and match[1] in word_roles)
                ]
            if suffix == ".docx" and not private_blocks[0].get("whole_paper_read_token") and "word_material_refs" not in block:
                block["word_material_refs"] = _word_material_refs(block)
            if block.get("material_order_checked") != 2:
                check_saved_material_order(block)
        # Stored previews may predate current preview rules. The immutable
        # source revision is reused; reading does not re-hash its contents.
        current_questions = _question_previews(private_blocks, normalized_assets)
        if [question.question_id for question in questions] != [question.question_id for question in current_questions]:
            raise ConfigSourceInvalidError()

        expected_roles = _expected_inventory_roles(
            source_dir=manifest_path.parent,
            source_file=source_file,
            answer_source_file=manifest.get("answer_source_file"),
            private_blocks=private_blocks,
            asset_files=normalized_assets,
            whole_page_files=normalized_whole_pages,
        )
        if owned != frozenset({*expected_roles, "manifest.json"}):
            raise ConfigSourceInvalidError()
        raw_inventory = manifest.get("file_inventory")
        if not isinstance(raw_inventory, dict) or set(raw_inventory) != set(expected_roles):
            raise ConfigSourceInvalidError()
        file_inventory: dict[str, dict[str, Any]] = {}
        for filename, expected_role in expected_roles.items():
            raw_entry = raw_inventory.get(filename)
            expected_keys = {*expected_role, "size_bytes", "sha256"}
            if not isinstance(raw_entry, dict) or set(raw_entry) != expected_keys:
                raise ConfigSourceInvalidError()
            size = raw_entry.get("size_bytes")
            file_sha256 = raw_entry.get("sha256")
            if (
                any(raw_entry.get(key) != value for key, value in expected_role.items())
                or not isinstance(size, int)
                or isinstance(size, bool)
                or size <= 0
                or not isinstance(file_sha256, str)
                or not _SHA256.fullmatch(file_sha256)
            ):
                raise ConfigSourceInvalidError()
            file_inventory[filename] = {
                **expected_role,
                "size_bytes": size,
                "sha256": file_sha256,
            }
        source_inventory = file_inventory.get(source_file)
        if source_inventory != {
            "role": "source",
            "size_bytes": size_bytes,
            "sha256": sha256,
        }:
            raise ConfigSourceInvalidError()

        activation_revision = source_revision
        corrections = manifest.get("scan_question_corrections", {})
        if corrections:
            from backend.document_parsing.pdf_scan_material import compile_scan_draft
            from backend.document_parsing.question_blocks import apply_printed_section_score

            if not isinstance(corrections, dict):
                raise ConfigSourceInvalidError()
            by_id = {block["question_id"]: block for block in private_blocks}
            for qid, draft in corrections.items():
                block = by_id.get(qid, {})
                if not isinstance(draft, str) or not (review := block.get("scan_review")):
                    raise ConfigSourceInvalidError()
                try:
                    parts = compile_scan_draft(draft, review["figures"], strict=True)
                except ValueError:
                    raise ConfigSourceInvalidError() from None
                value = "\n".join(part["text"] for part in parts)
                block.update(question_text=value, question_html=value, question_blocks=parts, image_paths=[])
                block["image_paths"] = _block_image_paths(block, "question")
                review.update(draft=draft, issues=[])
                apply_printed_section_score(block, block.get("section_item_points", ""))
            current_questions = _question_previews(private_blocks, normalized_assets)
            source_revision = hashlib.sha256(
                (activation_revision + json.dumps(corrections, ensure_ascii=False, sort_keys=True)).encode("utf-8")
            ).hexdigest()

        return _ConfigSourceMetadata(
            session_id=session_id,
            source_id=source_id,
            source_revision=source_revision,
            activation_revision=activation_revision,
            safe_filename=safe_filename,
            suffix=suffix,
            size_bytes=size_bytes,
            sha256=sha256,
            questions=current_questions,
            manifest_path=manifest_path,
            source_path=source_path,
            owned_names=owned,
            file_inventory=file_inventory,
            private_blocks=tuple(private_blocks),
            private_document_text=document_text,
            asset_files=normalized_assets,
            whole_page_files=tuple(normalized_whole_pages),
            answer_safe_filename=answer_safe_filename,
        )

    def _record_from_metadata(
        self,
        metadata: _ConfigSourceMetadata,
        *,
        include_media: bool = True,
        question_media_only: bool = False,
        include_whole_pages: bool = True,
    ) -> ConfigSourceRecord:
        include_document_media = include_media and not question_media_only
        source_dir = metadata.manifest_path.parent
        source_name = (
            metadata.source_path.name
            if include_document_media and (include_whole_pages or metadata.suffix == ".docx")
            else None
        )
        pages = metadata.whole_page_files if include_document_media and include_whole_pages else ()
        asset_question_ids = dict.fromkeys(
            entry["question_id"] for entry in metadata.file_inventory.values()
            if entry["role"] == "question_asset"
        ) if include_media else {}
        assets = {
            question_id: {
                kind: _question_asset_filenames(
                    source_dir=source_dir, blocks=metadata.private_blocks, asset_files=metadata.asset_files,
                    question_id=question_id, asset_kind=kind,
                )
                for kind in ("question", "answer")
            }
            for question_id in asset_question_ids
        }
        filenames = [source_name] if source_name else []
        filenames.extend(name for kinds in assets.values() for names in kinds.values() for name in names)
        filenames.extend(pages)
        private_images: dict[str, dict[str, str | list[str] | None]] = {}
        whole_pages: list[bytes] = []
        with closing(self._files.read_sibling_files(source_dir / name for name in filenames)) as payloads:
            def read_owned(name: str) -> bytes:
                content = next(payloads)
                self._validate_inventory_content(metadata, name, content)
                return content

            source_content = read_owned(source_name) if source_name else b""
            for question_id, kinds in assets.items():
                encoded: dict[str, str | list[str] | None] = {}
                for kind, names in kinds.items():
                    values: list[str] = []
                    for filename in names:
                        content = read_owned(filename)
                        _image_type(content)
                        values.append(base64.b64encode(content).decode("ascii"))
                    encoded[kind] = values[0] if len(values) == 1 else values or None
                private_images[question_id] = encoded
            for filename in pages:
                content = read_owned(filename)
                _image_type(content)
                whole_pages.append(content)
        private_blocks = copy.deepcopy(list(metadata.private_blocks))
        for block in private_blocks:
            block.setdefault("semantic_source", "images" if metadata.suffix == ".pdf" else "text")
            if metadata.answer_safe_filename:
                block.setdefault("answer_semantic_source",
                    "images" if metadata.answer_safe_filename.lower().endswith(".pdf") else "text"
                )
            for kind in ("question", "answer"):
                replacements = {
                    raw_path: str(source_dir / Path(raw_path).name)
                    for raw_path in _block_image_paths(block, kind)
                }
                if any(old != new for old, new in replacements.items()):
                    _replace_block_paths(block, replacements, kind=kind)
        return ConfigSourceRecord(
            session_id=metadata.session_id,
            source_id=metadata.source_id,
            source_revision=metadata.source_revision,
            safe_filename=metadata.safe_filename,
            suffix=metadata.suffix,
            size_bytes=metadata.size_bytes,
            sha256=metadata.sha256,
            questions=metadata.questions,
            manifest_path=metadata.manifest_path,
            private_source_path=metadata.source_path,
            private_source_bytes=source_content,
            private_blocks=tuple(private_blocks),
            private_document_text=metadata.private_document_text,
            private_question_images=private_images,
            private_whole_page_images=tuple(whole_pages),
            answer_safe_filename=metadata.answer_safe_filename,
            private_question_files={qid: str(metadata.manifest_path.parent / entry["question"])
                                    for qid, entry in metadata.asset_files.items() if entry.get("question")},
            private_answer_files={qid: str(metadata.manifest_path.parent / entry["answer"])
                                  for qid, entry in metadata.asset_files.items() if entry.get("answer")},
            private_answer_source_path=next((metadata.manifest_path.parent / name
                for name, entry in metadata.file_inventory.items() if entry["role"] == "answer_source"), None),
        )

    def _prepare_source_dir(self, source_dir: Path) -> None:
        config_sources = source_dir.parent.parent
        session_dir = source_dir.parent
        for directory in (config_sources, session_dir, source_dir):
            self._assert_controlled_path(directory)
            try:
                self._files.ensure_directory(directory)
            except SecureFilesystemError:
                raise ConfigSourceInvalidError() from None
            self._assert_controlled_directory(directory)

    def _assert_controlled_directory(self, directory: Path) -> None:
        self._assert_controlled_path(directory)
        if not directory.is_dir():
            raise ConfigSourceInvalidError()

    def _assert_controlled_path(self, path: Path) -> None:
        candidate = Path(path)
        try:
            relative = candidate.relative_to(self.upload_config_dir)
        except ValueError:
            raise ConfigSourceInvalidError() from None
        trusted_root = self.upload_config_dir.resolve(strict=False)
        current = self.upload_config_dir
        for part in relative.parts:
            current = current / part
            if is_reparse_path(current):
                raise ConfigSourceInvalidError()
            try:
                resolved = current.resolve(strict=False)
            except OSError:
                raise ConfigSourceInvalidError() from None
            if not resolved.is_relative_to(trusted_root):
                raise ConfigSourceInvalidError()

    def _owned_path(self, source_dir: Path, name: Any) -> Path:
        if (
            not isinstance(name, str)
            or not name
            or Path(name).name != name
            or name in {".", ".."}
        ):
            raise ConfigSourceInvalidError()
        self._assert_controlled_directory(source_dir)
        path = source_dir / name
        self._assert_controlled_path(path)
        if path.resolve(strict=False).parent != source_dir.resolve(strict=False):
            raise ConfigSourceInvalidError()
        return path

    def _read_active(self, session_id: int) -> tuple[str, str]:
        active_path = self._active_path(session_id)
        try:
            active = self._read_source_json(active_path, ConfigSourceChangedError)
        except ConfigSourceError:
            raise
        except Exception:
            raise ConfigSourceChangedError() from None
        source_id = str(active.get("source_id") or "")
        source_revision = str(active.get("source_revision") or "")
        if (
            not _SOURCE_ID.fullmatch(source_id)
            or not _SOURCE_REVISION.fullmatch(source_revision)
        ):
            raise ConfigSourceChangedError()
        return source_id, source_revision

    def _read_source_json(self, path: Path, missing: type[ConfigSourceError]) -> dict[str, Any]:
        # SecureRootFilesystem checks the root, every parent and the open file handle.
        # Only a failed read needs a separate lookup to distinguish a missing entry.
        try:
            return self._read_json_object(path)
        except ConfigSourceInvalidError:
            self._assert_controlled_path(path)
            if not path.is_file():
                raise missing() from None
            raise

    def _read_json_object(self, path: Path) -> dict[str, Any]:
        try:
            payload = json.loads(
                self._files.read_text(
                    path,
                    encoding="utf-8",
                    max_bytes=self.max_manifest_bytes,
                )
            )
        except (SecureFilesystemError, json.JSONDecodeError, UnicodeError):
            raise ConfigSourceInvalidError() from None
        if not isinstance(payload, dict):
            raise ConfigSourceInvalidError()
        return payload

    def _session_dir(self, session_id: int) -> Path:
        return self.upload_config_dir / "config_sources" / f"session-{int(session_id)}"

    def _source_dir(self, session_id: int, source_id: str) -> Path:
        return self._session_dir(session_id) / source_id

    def _active_path(self, session_id: int) -> Path:
        return self._session_dir(session_id) / "active.json"

def _require_unambiguous_grid_answer_numbers(blocks, answer_ids):
    paper_ids = {block["question_id"] for block in blocks}
    original_ids = {f"Q{block['pdf_printed_question_number']}" for block in blocks
                    if "pdf_printed_question_number" in block}
    original_ids.update(f"Q{block['renumbered_from']}" for block in blocks if "renumbered_from" in block)
    if answer_ids != paper_ids and answer_ids & original_ids:
        raise ConfigSourceParseError(
            "answer_numbering_mismatch",
            "试卷分节重新编号，答案中的题号可能对应不同分节。请按拆题后的连续题号提供完整答案。")


def _paired_pdf_answers(content, blocks, layout_pages):
    from backend.document_parsing.rubric_auto_cropper import (
        add_pdf_layout_issues, extract_pdf_question_images, locate_pdf_question_regions,
    )
    regions = locate_pdf_question_regions(content, layout_pages=layout_pages, whole_document_is_answer=True)
    table_numbers, positions = set(), {}
    unassigned_image_pages = set()
    images = extract_pdf_question_images(content, blocks, question_regions=regions, include_answer=False,
        whole_document_is_answer=True, answer_table_numbers=table_numbers, crop_positions=positions,
        unassigned_image_pages=unassigned_image_pages)
    paper_ids = {block["question_id"] for block in blocks}
    if any(f"Q{n}" not in paper_ids for n in table_numbers):
        raise ConfigSourceParseError("answer_numbering_mismatch")
    _require_unambiguous_grid_answer_numbers(
        blocks, {qid for qid, asset in images.items() if asset.get("question")})
    unmatched_marks = [(pos, qid) for pos, qid, _ in regions["question_marks"] if qid not in paper_ids]
    if not images and (unmatched_marks or not unassigned_image_pages):
        raise ConfigSourceParseError("answer_unmatched")
    issues = list(regions["issues"])
    for page in sorted(unassigned_image_pages):
        issues.append(f"答案第 {page} 页有图片无法确定所属题号，已保留答案 PDF 原页，请核对。")
    for pos, qid in unmatched_marks:
        issues.append(f"答案第 {pos[0]+1} 页有第 {qid[1:]} 题，试卷没有对应的题区。")
    for block in blocks:
        block.setdefault("pdf_regions", {})["answer"] = positions.get(block["question_id"], {}).get("question", [])
        block["pdf_boundaries_checked"] = PDF_BOUNDARY_REVISION
    add_pdf_layout_issues(blocks, issues)
    return images, table_numbers


def _positive_session_id(value: int) -> int:
    try:
        clean = int(value)
    except (TypeError, ValueError):
        raise ConfigSourceInvalidError() from None
    if clean <= 0:
        raise ConfigSourceInvalidError()
    return clean


def _safe_filename(filename: str) -> tuple[str, Literal[".docx", ".pdf"]]:
    raw = str(filename or "").strip().replace("\\", "/")
    safe = raw.rsplit("/", 1)[-1].strip()
    if not safe or safe in {".", ".."} or len(safe) > 255 or "\x00" in safe:
        raise ConfigSourceInvalidError()
    suffix = Path(safe).suffix.casefold()
    if suffix not in {".docx", ".pdf"}:
        raise ConfigSourceTypeUnsupportedError()
    return safe, suffix


def _validate_magic(prefix: bytes, suffix: str) -> None:
    if suffix == ".docx" and not prefix.startswith(b"PK\x03\x04"):
        raise ConfigSourceTypeUnsupportedError()
    if suffix == ".pdf" and b"%PDF-" not in prefix:
        raise ConfigSourceTypeUnsupportedError()


def _validate_docx_archive(
    content: bytes,
    *,
    max_member_bytes: int,
    max_expanded_bytes: int,
) -> None:
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            members = archive.infolist()
            names = {member.filename for member in members}
            if "[Content_Types].xml" not in names or "word/document.xml" not in names:
                raise ConfigSourceInvalidError()
            expanded = 0
            for member in members:
                if member.is_dir():
                    continue
                size = int(member.file_size)
                if size > max_member_bytes:
                    raise ConfigSourceTooLargeError()
                expanded += size
                if expanded > max_expanded_bytes:
                    raise ConfigSourceTooLargeError()
    except ConfigSourceError:
        raise
    except (OSError, zipfile.BadZipFile, zipfile.LargeZipFile):
        raise ConfigSourceInvalidError() from None


def _canonical_source_revision(manifest: dict[str, Any]) -> str:
    payload = {
        key: manifest[key]
        for key in (
            "version",
            "session_id",
            "source_id",
            "safe_filename",
            "suffix",
            "size_bytes",
            "sha256",
            "parse_state",
            "source_file",
            "owned_files",
            "file_inventory",
            "questions",
            "private_blocks",
            "private_document_text",
            "asset_files",
            "whole_page_files",
        )
    }
    # 旧清单没有这个可选键；存在时才参与修订号计算。
    if "answer_safe_filename" in manifest:
        payload["answer_safe_filename"] = manifest["answer_safe_filename"]
    if "answer_source_file" in manifest:
        payload["answer_source_file"] = manifest["answer_source_file"]
    try:
        canonical = json.dumps(
            payload,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        ).encode("utf-8")
    except (KeyError, TypeError, ValueError):
        raise ConfigSourceInvalidError() from None
    return hashlib.sha256(canonical).hexdigest()


def _expected_inventory_roles(
    *,
    source_dir: Path,
    source_file: str,
    private_blocks: Sequence[dict[str, Any]],
    asset_files: dict[str, dict[str, str | None]],
    whole_page_files: Sequence[str],
    answer_source_file: str | None = None,
) -> dict[str, dict[str, Any]]:
    roles: dict[str, dict[str, Any]] = {}

    def register(filename: str, role: dict[str, Any]) -> None:
        if (
            not isinstance(filename, str)
            or not filename
            or Path(filename).name != filename
            or filename == "manifest.json"
        ):
            raise ConfigSourceInvalidError()
        existing = roles.get(filename)
        if existing is not None and existing != role:
            raise ConfigSourceInvalidError()
        roles[filename] = role

    register(source_file, {"role": "source"})
    if answer_source_file is not None:
        if answer_source_file not in {"answer-source.docx", "answer-source.pdf"}:
            raise ConfigSourceInvalidError()
        register(answer_source_file, {"role": "answer_source"})
    for block in private_blocks:
        question_id = str(block.get("question_id") or "").strip()
        if not _QUESTION_ID.fullmatch(question_id):
            raise ConfigSourceInvalidError()
        for kind in ("question", "answer"):
            role = {
                "role": "question_asset",
                "question_id": question_id,
                "asset_kind": kind,
            }
            for raw_path in _block_image_paths(block, kind):
                register(_semantic_owned_name(raw_path, source_dir), role)
        for candidate in block.get("_ambiguous_assets") or []:
            if not isinstance(candidate, dict):
                raise ConfigSourceInvalidError()
            candidate_id = str(candidate.get("candidate_id") or "")
            filename = str(candidate.get("filename") or "")
            if not re.fullmatch(r"A[1-9]\d{0,3}", candidate_id):
                raise ConfigSourceInvalidError()
            register(
                filename,
                {"role": "ambiguous_asset", "candidate_id": candidate_id},
            )
    for question_id, entry in asset_files.items():
        if not _QUESTION_ID.fullmatch(str(question_id)):
            raise ConfigSourceInvalidError()
        for kind in ("question", "answer"):
            filename = entry.get(kind)
            if filename is not None:
                register(
                    filename,
                    {
                        "role": "question_asset",
                        "question_id": str(question_id),
                        "asset_kind": kind,
                    },
                )
    for page_index, filename in enumerate(whole_page_files, start=1):
        register(
            filename,
            {"role": "whole_page", "page_index": page_index},
        )
    return roles


def _semantic_owned_name(raw_path: str, source_dir: Path) -> str:
    try:
        clean = Path(os.path.abspath(str(raw_path)))
        clean_root = Path(os.path.abspath(str(source_dir)))
    except (OSError, TypeError, ValueError):
        raise ConfigSourceInvalidError() from None
    # A copied installation keeps the same config_sources/session/source
    # directory. File contents are read from the current source's inventory.
    if Path(*clean.parent.parts[-3:]) != Path(*clean_root.parts[-3:]):
        raise ConfigSourceInvalidError()
    return clean.name


def _copy_docx_assets(
    blocks: Sequence[dict[str, Any]],
    *,
    source_dir: Path,
    parser_root: Path,
    registry: _OwnedFileRegistry,
    filesystem: SecureRootFilesystem,
    existing_candidates: int = 0,
) -> tuple[
    list[dict[str, Any]],
    dict[str, dict[str, str | None]],
]:
    private_blocks = copy.deepcopy(list(blocks))
    asset_files: dict[str, dict[str, str | None]] = {}
    parser_resolved = parser_root.resolve(strict=False)
    known_question_ids = {
        str(block.get("question_id") or "").strip()
        for block in private_blocks
        if isinstance(block, dict)
    }
    ambiguous_index = existing_candidates
    for block_index, block in enumerate(private_blocks, start=1):
        question_id = str(block.get("question_id") or "").strip()
        if not _QUESTION_ID.fullmatch(question_id):
            raise ConfigSourceInvalidError()
        entry: dict[str, str | None] = {"question": None, "answer": None}
        raw_candidates = block.get("_ambiguous_assets")
        copied_candidates: list[dict[str, str]] = []
        if raw_candidates is not None:
            if not isinstance(raw_candidates, list):
                raise ConfigSourceInvalidError()
            for raw_candidate in raw_candidates:
                if not isinstance(raw_candidate, dict):
                    raise ConfigSourceInvalidError()
                raw_path = str(raw_candidate.get("path") or "").strip()
                previous_id = str(raw_candidate.get("previous_question_id") or "").strip()
                next_id = str(raw_candidate.get("next_question_id") or "").strip()
                source_section = str(raw_candidate.get("source_section") or "").strip()
                if (
                    not raw_path
                    or not _QUESTION_ID.fullmatch(previous_id)
                    or not _QUESTION_ID.fullmatch(next_id)
                    or previous_id == next_id
                    or previous_id not in known_question_ids
                    or next_id not in known_question_ids
                    or source_section not in {"question", "answer"}
                ):
                    raise ConfigSourceInvalidError()
                path = Path(raw_path)
                try:
                    resolved = path.resolve(strict=True)
                    if not resolved.is_relative_to(parser_resolved) or is_reparse_path(path):
                        raise ConfigSourceInvalidError()
                    content = filesystem.read_bytes(path)
                    suffix, _media_type = _image_type(content)
                except ConfigSourceError:
                    raise
                except Exception:
                    raise ConfigSourceInvalidError() from None
                if ambiguous_index >= 5_000:
                    raise ConfigSourceInvalidError()
                ambiguous_index += 1
                candidate_id = f"A{ambiguous_index}"
                output = source_dir / f"ambiguous-{ambiguous_index}{suffix}"
                _write_bytes_atomic(
                    output,
                    content,
                    registry=registry,
                    filesystem=filesystem,
                )
                copied_candidates.append(
                    {
                        "candidate_id": candidate_id,
                        "filename": output.name,
                        "previous_question_id": previous_id,
                        "next_question_id": next_id,
                        "source_section": source_section,
                    }
                )
            block["_ambiguous_assets"] = copied_candidates
        by_kind = {
            "question": _block_image_paths(block, "question"),
            "answer": _block_image_paths(block, "answer"),
        }
        for kind, raw_paths in by_kind.items():
            # Word can reuse one embedded image in both the question and its
            # answer. Keep replacements scoped to the role being copied.
            replacements: dict[str, str] = {}
            copied_index = 0
            for raw_path in raw_paths:
                path = Path(raw_path)
                try:
                    resolved = path.resolve(strict=True)
                    if not resolved.is_relative_to(parser_resolved) or is_reparse_path(path):
                        continue
                    content = filesystem.read_bytes(path)
                    suffix, _media_type = _image_type(content)
                except Exception:
                    block.setdefault("parse_warnings", []).append("有一张配图未能生成预览，请核对原卷图片格式。")
                    block["needs_review"] = True
                    continue
                output = source_dir / (
                    f"asset-{question_id}-{kind}-{copied_index + 1}{suffix}"
                )
                _write_bytes_atomic(
                    output,
                    content,
                    registry=registry,
                    filesystem=filesystem,
                )
                replacements[raw_path] = str(output)
                copied_index += 1
                if entry[kind] is None:
                    entry[kind] = output.name
            if copied_index == 0:
                entry[kind] = None
            _replace_block_paths(block, replacements, kind=kind)
        if entry["question"] or entry["answer"]:
            asset_files[question_id] = entry
    return private_blocks, asset_files


def _ambiguous_assets_from_blocks(
    blocks: Sequence[dict[str, Any]],
) -> list[dict[str, str]]:
    result: list[dict[str, str]] = []
    seen: set[str] = set()
    known_question_ids = {
        str(block.get("question_id") or "").strip()
        for block in blocks
        if isinstance(block, dict)
    }
    for block in blocks:
        raw_candidates = block.get("_ambiguous_assets")
        if raw_candidates is None:
            continue
        if not isinstance(raw_candidates, list):
            raise ConfigSourceInvalidError()
        for raw in raw_candidates:
            if not isinstance(raw, dict):
                raise ConfigSourceInvalidError()
            candidate = {
                "candidate_id": str(raw.get("candidate_id") or ""),
                "filename": str(raw.get("filename") or ""),
                "previous_question_id": str(raw.get("previous_question_id") or ""),
                "next_question_id": str(raw.get("next_question_id") or ""),
                "source_section": str(raw.get("source_section") or ""),
            }
            if (
                not re.fullmatch(r"A[1-9]\d{0,3}", candidate["candidate_id"])
                or candidate["candidate_id"] in seen
                or Path(candidate["filename"]).name != candidate["filename"]
                or not _QUESTION_ID.fullmatch(candidate["previous_question_id"])
                or not _QUESTION_ID.fullmatch(candidate["next_question_id"])
                or candidate["previous_question_id"] == candidate["next_question_id"]
                or candidate["previous_question_id"] not in known_question_ids
                or candidate["next_question_id"] not in known_question_ids
                or candidate["source_section"] not in {"question", "answer"}
            ):
                raise ConfigSourceInvalidError()
            seen.add(candidate["candidate_id"])
            result.append(candidate)
    return result


def _public_ambiguous_assets(
    blocks: Sequence[dict[str, Any]],
    *,
    session_id: int,
    source_id: str,
) -> list[dict[str, str]]:
    return [
        {
            "candidate_id": item["candidate_id"],
            "previous_question_id": item["previous_question_id"],
            "next_question_id": item["next_question_id"],
            "source_section": item["source_section"],
            "asset_url": (
                f"/api/sessions/{session_id}/config/sources/{source_id}"
                f"/ambiguous-assets/{item['candidate_id']}"
            ),
        }
        for item in _ambiguous_assets_from_blocks(blocks)
    ]


def _public_source_assets(
    questions: Sequence[ConfigQuestionPreview],
    blocks: Sequence[dict[str, Any]],
    *,
    session_id: int,
    source_id: str,
) -> list[dict[str, Any]]:
    blocks_by_id = {
        str(block.get("question_id") or "").strip(): block
        for block in blocks
        if isinstance(block, dict)
    }
    assets: list[dict[str, Any]] = []
    automatic_index = 0
    for question in questions:
        block = blocks_by_id.get(question.question_id)
        for asset_kind in ("question", "answer"):
            has_legacy_asset = (
                question.has_question_asset
                if asset_kind == "question"
                else question.has_answer_asset
            )
            urls = _config_asset_urls(
                block,
                session_id=session_id,
                source_id=source_id,
                question_id=question.question_id,
                asset_kind=asset_kind,
                has_legacy_asset=has_legacy_asset,
            )
            for url in urls:
                automatic_index += 1
                assets.append(
                    {
                        "asset_id": f"P{automatic_index}",
                        "asset_url": url,
                        "assignment_state": "automatic",
                        "question_id": question.question_id,
                        "asset_kind": asset_kind,
                        "candidate_question_ids": [],
                    }
                )
    for item in _public_ambiguous_assets(
        blocks,
        session_id=session_id,
        source_id=source_id,
    ):
        assets.append(
            {
                "asset_id": item["candidate_id"],
                "asset_url": item["asset_url"],
                "assignment_state": "uncertain",
                "question_id": None,
                "asset_kind": item["source_section"],
                "candidate_question_ids": [
                    item["previous_question_id"],
                    item["next_question_id"],
                ],
            }
        )
    return assets


class WordImageDecisionError(ValueError):
    """The saved source cannot identify the occurrence a teacher selected."""


def _apply_bank_image_decisions(record, material, overrides):
    """Project the teacher's selected source assets onto the bank's upload copy."""
    from question_bank.parsers.word_rich_content import picture_occurrences, without_picture_paths
    from question_bank.parsers.paper_numbering import question_number_key

    root = record.manifest_path.parent
    catalog = {cid: (item["question_id"][1:], item["asset_kind"], str(root / item["filename"]))
               for cid, item in _automatic_asset_bindings(record, include_filenames=True).items()}
    for item in _ambiguous_assets_from_blocks(record.private_blocks):
        catalog[item["candidate_id"]] = (None, item["source_section"], str(root / item["filename"]))

    digests = {}
    def image_digest(path):
        if path not in digests:
            digests[path] = hashlib.sha256(Path(path).read_bytes()).hexdigest()
        return digests[path]

    def section(number, role):
        entry = material[number]
        if role == "answer":
            return entry
        return entry.get("source_question") or entry["pdf_question"]

    placements = {}
    for decision in overrides:
        digest = decision["sha256"]
        cid = decision.get("candidate_id")
        if cid:
            if (decision.get("source_revision") != record.source_revision or decision.get("source_id") != record.source_id
                    or cid not in catalog or image_digest(catalog[cid][2]) != digest):
                raise WordImageDecisionError("图片决定与保存的来源修订不一致，请重新打开对应来源。")
        else:
            matches = [key for key, (_, _, path) in catalog.items() if image_digest(path) == digest]
            if len(matches) != 1:
                raise WordImageDecisionError("旧图片决定仅含摘要，无法唯一确定原图位置，请在来源中选择具体图片。")
            cid = matches[0]
            number, role, path = catalog[cid]
            if number is not None and sum(
                picture_occurrences(p, path) for p in section(number, role).get(role + "_blocks", ())
            ) > 1:
                raise WordImageDecisionError("旧图片决定仅含摘要，无法唯一确定原图位置，请在来源中选择具体图片。")
        target = None
        if decision["action"] == "bind":
            number = question_number_key(str(decision["question_number"]).lstrip("Qq"))
            if number not in material or decision["asset_kind"] not in ("answer", "question"):
                raise WordImageDecisionError("图片绑定的目标题号或用途不存在。")
            target = (number, decision["asset_kind"])
        if cid in placements and placements[cid] != target:
            raise WordImageDecisionError("同一来源图片有不同的绑定决定，请核对。")
        placements[cid] = target

    changed = []
    for cid, target in placements.items():
        number, role, path = catalog[cid]
        if target == (number, role):
            continue
        if number is not None:
            part = section(number, role)
            if part.get("question_image") == path:
                part.pop("question_image")
            blocks_key, text_key = role + "_blocks", role + "_text"
            blocks = [without_picture_paths(p, {path}) for p in part.get(blocks_key, ())]
            part[blocks_key] = [p for p in blocks if p["text"].strip() or p.get("xml")]
            part[text_key] = _IMAGE_PATH_MARKER.sub(
                lambda m: "" if m["path"] == path else m[0], str(part.get(text_key) or "")).strip()
        if target:
            part = section(*target)
            blocks_key, text_key = target[1] + "_blocks", target[1] + "_text"
            blocks = part.setdefault(blocks_key, [])
            if crop := part.pop("question_image", None):
                blocks.append({"text": f"[[IMAGE:{crop}]]"})
            marker = f"[[IMAGE:{path}]]"
            blocks.append({"text": marker})
            part[text_key] = (str(part.get(text_key) or "") + "\n" + marker).strip()
        changed.append((cid, image_digest(path), target))
    if changed:
        # Only images appended to the same destination depend on selection order.
        changed.sort(key=lambda placement: placement[2] or ("", placement[0]))
        next(iter(material.values()))["word_image_decisions"] = changed


def _automatic_asset_bindings(
    record: ConfigSourceRecord, *, include_filenames: bool = False,
) -> dict[str, dict[str, str]]:
    result: dict[str, dict[str, str]] = {}
    asset_index = 0
    for question in record.questions:
        entry = record.private_question_images.get(question.question_id) or {}
        for asset_kind in ("question", "answer"):
            raw = entry.get(asset_kind)
            values = [raw] if isinstance(raw, str) else raw if isinstance(raw, list) else []
            if include_filenames and values:
                qid = question.question_id
                files = record.private_question_files if asset_kind == "question" else record.private_answer_files
                legacy = {qid: {asset_kind: Path(files[qid]).name}} if qid in files else {}
                names = _question_asset_filenames(source_dir=record.manifest_path.parent, blocks=record.private_blocks,
                                                 asset_files=legacy, question_id=qid, asset_kind=asset_kind)
                if len(names) != len(values):
                    raise ConfigSourceInvalidError()
            for index, encoded in enumerate(values):
                if not isinstance(encoded, str) or not encoded:
                    raise ConfigSourceInvalidError()
                asset_index += 1
                result[f"P{asset_index}"] = {
                    "question_id": question.question_id,
                    "asset_kind": asset_kind,
                    "encoded": encoded,
                    **({"filename": names[index]} if include_filenames else {}),
                }
    return result


def _block_image_paths(block: dict[str, Any], kind: str) -> list[str]:
    values: list[str] = []
    if kind == "question":
        raw_list = block.get("image_paths")
        if isinstance(raw_list, list):
            values.extend(str(item) for item in raw_list if str(item).strip())
        fields = ("question_html",)
    else:
        fields = ("answer_html", "analysis_html")
    for paragraph in block.get(kind+"_blocks") or []:
        values.extend(match.group("path").strip() for match in _IMAGE_PATH_MARKER.finditer(str(paragraph.get("text") or "")))
        values.extend(str(path) for path in (paragraph.get("image_relationships") or {}).values())
    for field in fields:
        text = str(block.get(field) or "")
        values.extend(match.group("path").strip() for match in _IMAGE_PATH_MARKER.finditer(text))
    return list(dict.fromkeys(value for value in values if value))


def _question_asset_filenames(
    *,
    source_dir: Path,
    blocks: Sequence[dict[str, Any]],
    asset_files: dict[str, Any],
    question_id: str,
    asset_kind: str,
) -> list[str]:
    block = next(
        (
            item
            for item in blocks
            if str(item.get("question_id") or "").strip() == question_id
        ),
        None,
    )
    filenames: list[str] = []
    if isinstance(block, dict):
        filenames.extend(
            _semantic_owned_name(raw_path, source_dir)
            for raw_path in _block_image_paths(block, asset_kind)
        )
    entry = asset_files.get(question_id)
    legacy_filename = entry.get(asset_kind) if isinstance(entry, dict) else None
    if isinstance(legacy_filename, str) and legacy_filename and asset_kind not in (block or {}).get("pdf_material_roles", ()):
        filenames.append(legacy_filename)
    return list(dict.fromkeys(filenames))


def _replace_block_paths(
    block: dict[str, Any], replacements: dict[str, str], *, kind: str,
) -> None:
    raw_paths = block.get("image_paths")
    if kind == "question" and isinstance(raw_paths, list):
        block["image_paths"] = [
            replacements[str(path)] for path in raw_paths if str(path) in replacements
        ]
    fields = ("question_html", "question_text") if kind == "question" else ("answer_html", "answer_text", "analysis_html")
    for field in fields:
        if field not in block:
            continue
        text = str(block.get(field) or "")
        text = _IMAGE_PATH_MARKER.sub(
            lambda match: (
                f"[[IMAGE:{replacements[match.group('path').strip()]}]]"
                if match.group("path").strip() in replacements
                else ""
            ),
            text,
        )
        block[field] = text
    if block.get(kind+"_blocks"):
        for paragraph in block.get(kind+"_blocks") or []:
            for key in ("text", "html"):
                if key in paragraph:
                    for old, new in replacements.items():
                        paragraph[key] = paragraph[key].replace(old, new)
            if "image_relationships" in paragraph:
                paragraph["image_relationships"] = {
                    key: replacements.get(path, path)
                    for key, path in paragraph["image_relationships"].items()}


def _word_material_locations(blocks, image_identity, *, legacy_assets=None):
    """Index the same visible question-side image or table across both splits."""
    result = {}
    for block in blocks:
        qid = block["question_id"]
        paths = _block_image_paths(block, "question")
        legacy = (legacy_assets or {}).get(qid, {}).get("question")
        if legacy and all(Path(path).name != legacy for path in paths):
            paths.append(legacy)
        for index, path in enumerate(paths):
            identity = image_identity(path)
            if identity:
                result.setdefault(("figure", identity), {}).setdefault(qid, []).append(index)
        for table in _RICH_TABLE_PATTERN.findall(str(block.get("question_html") or "")):
            def cell_value(cell):
                content = _IMAGE_PATH_MARKER.sub(lambda m: image_identity(m["path"]) or "[图]", cell)
                return " ".join(html.unescape(_HTML_TAG.sub("", content)).split())
            cells = tuple(tuple(cell_value(cell) for cell in _RICH_TABLE_CELL_PATTERN.findall(row))
                          for row in _RICH_TABLE_ROW_PATTERN.findall(table))
            if cells:
                result.setdefault(("table", cells), {}).setdefault(qid, []).append(None)
    return result


def _word_material_refs(block):
    """Materials still requiring a question-side image (a Word table can itself be an image)."""
    markup = str(block.get("question_html") or block.get("question_text") or "")
    stem = _HTML_TAG.sub("", _RICH_TABLE_PATTERN.sub("", _IMAGE_MARKER.sub("", markup)))
    refs = []
    if re.search(r"如[下左右]?图|见[下左右]?图|[下左右]图|图中阴影", stem):
        refs.append("figure")
    if not _RICH_TABLE_PATTERN.search(markup) and re.search(r"如下?表|见下?表|下表|表中所示", stem):
        refs.append("table")
    return refs


def _preview_word_paragraphs(blocks: Sequence[dict[str, Any]]) -> list[dict[str, Any]] | None:
    return next((block["_word_paragraphs"] for block in blocks if isinstance(block.get("_word_paragraphs"), list)), None)


def _public_questions_with_rich_content(
    questions: Sequence[ConfigQuestionPreview],
    private_blocks: Sequence[dict[str, Any]],
    *,
    session_id: int,
    source_id: str,
    source_revision: str = "",
    source_suffix: Literal[".docx", ".pdf"],
    source_docx: bytes | None = None,
) -> list[dict[str, Any]]:
    formula_index: Mapping[str, str] | None = None
    paragraphs = _preview_word_paragraphs(private_blocks) if source_suffix == ".docx" else None
    if source_suffix == ".docx" and (paragraphs is not None or source_docx):
        try:
            formula_index = paragraph_xml_index(
                session_id,
                source_id,
                source_revision,
                source_docx,
                paragraphs=paragraphs,
            )
        except Exception:
            formula_index = None
    blocks_by_id = {
        str(block.get("question_id") or "").strip(): block
        for block in private_blocks
        if str(block.get("question_id") or "").strip()
    }
    result: list[dict[str, Any]] = []
    for question in questions:
        payload = asdict(question)
        original_block = blocks_by_id.get(question.question_id)
        # Only the section heading fields are rewritten. Copy the nested values
        # exposed to the caller below, not the entire private document per question.
        block = dict(original_block) if isinstance(original_block, dict) else None
        if block is not None:
            _strip_embedded_question_section_heading(block)
        image_semantic_source = (block or {}).get("semantic_source", "images" if source_suffix == ".pdf" else "text") == "images"
        if image_semantic_source:
            answer_text = str((block or {}).get('answer_html') or (block or {}).get('answer_text')
                              or (block or {}).get('analysis_html') or (block or {}).get('analysis')
                              or (block or {}).get('canonical_answer') or '')
            payload.update(
                {
                    "question_preview": "",
                    "answer_preview": _public_preview(answer_text),
                    "answer_present": bool(question.has_answer_asset or answer_text),
                    "needs_review": bool(question.needs_review or not question.has_question_asset),
                    "local_answer_trusted": False,
                }
            )
        elif block is not None:
            question_value = (
                block.get("question_html")
                or block.get("question_text")
                or block.get("text")
                or ""
            )
            payload.update(
                {
                    "question_preview": _public_preview(clean_stem_text(str(question_value))),
                    "answer_preview": _answer_summary(block),
                }
            )
        warnings = [*(block or {}).get("pdf_layout_issues", ()), *(block or {}).get("material_issues", ())]
        parse_warnings = (block or {}).get("parse_warnings", ())
        if (block or {}).get("whole_paper_read_token"):
            # Earlier receipts mixed model commentary with the local Word image-position warning.
            warnings.extend(value for value in parse_warnings if _WORD_IMAGE_POSITION_WARNING.fullmatch(str(value)))
            payload["needs_review"] = bool(warnings or not payload["answer_present"])
        else:
            warnings.extend(parse_warnings)
        payload["parse_warnings"] = [str(value)[:200] for value in warnings][:20]
        if (block or {}).get("scan_review"):
            review = block["scan_review"]
            payload["scan_review"] = {"draft": review["draft"], "issues": copy.deepcopy(review["issues"])}
            payload["needs_review"] = payload["needs_review"] or bool(review["issues"])
        if block and "word_material_refs" in block:
            if block["word_material_refs"] and not question.has_question_asset:
                payload["needs_review"] = True
            payload["word_material_refs"] = copy.deepcopy(block["word_material_refs"])
            payload["placement_notes"] = copy.deepcopy(block.get("placement_notes", []))
        payload["rich_content"] = _config_rich_content(
            block,
            session_id=session_id,
            source_id=source_id,
            question_id=question.question_id,
            has_question_asset=question.has_question_asset,
            has_answer_asset=question.has_answer_asset,
            force_image_semantics=image_semantic_source,
            formula_index=formula_index,
        )
        result.append(payload)
    return result


def _config_rich_content(
    block: dict[str, Any] | None,
    *,
    session_id: int,
    source_id: str,
    question_id: str,
    has_question_asset: bool,
    has_answer_asset: bool,
    force_image_semantics: bool = False,
    formula_index: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    image_semantic_source = force_image_semantics or (
        isinstance(block, dict)
        and str(block.get("semantic_source") or "").strip() == "images"
    )
    if not isinstance(block, dict) or image_semantic_source:
        question_blocks: list[dict[str, Any]] = []
        answer_blocks: list[dict[str, Any]] = []
    else:
        question_blocks = _project_config_rich_blocks(
            block.get("question_html") or block.get("question_text") or block.get("text") or "",
            formula_index=formula_index,
            calculation_stem=True,
        )
    if isinstance(block, dict) and (not image_semantic_source or block.get('answer_semantic_source') == 'text'):
        answer_blocks = _deduplicate_config_rich_blocks(
            _project_config_rich_blocks(
                block.get("answer_html")
                or block.get("answer_text")
                or block.get("canonical_answer")
                or "",
                formula_index=formula_index,
            ),
            _project_config_rich_blocks(
                block.get("analysis_html")
                or block.get("analysis")
                or "",
                formula_index=formula_index,
            ),
        )
    question_blocks = _append_config_asset_block(
        question_blocks,
        _config_asset_urls(
            block,
            session_id=session_id,
            source_id=source_id,
            question_id=question_id,
            asset_kind="question",
            has_legacy_asset=has_question_asset,
        ),
    )
    answer_blocks = _append_config_asset_block(
        answer_blocks,
        _config_asset_urls(
            block,
            session_id=session_id,
            source_id=source_id,
            question_id=question_id,
            asset_kind="answer",
            has_legacy_asset=has_answer_asset,
        ),
    )
    return {
        "available": bool(question_blocks or answer_blocks),
        "question_block_count": len(question_blocks),
        "answer_block_count": len(answer_blocks),
        "question_blocks": question_blocks,
        "answer_blocks": answer_blocks,
    }


def _config_asset_urls(
    block: dict[str, Any] | None,
    *,
    session_id: int,
    source_id: str,
    question_id: str,
    asset_kind: Literal["question", "answer"],
    has_legacy_asset: bool,
) -> list[str]:
    marker_count = (
        len(_block_image_paths(block, asset_kind))
        if isinstance(block, dict)
        else 0
    )
    asset_count = marker_count or int(has_legacy_asset and asset_kind not in (block or {}).get("pdf_material_roles", ()))
    base = (
        f"/api/sessions/{session_id}/config/sources/{source_id}"
        f"/questions/{question_id}/assets/{asset_kind}"
    )
    return [f"{base}/{asset_index}" for asset_index in range(asset_count)]


def _append_config_asset_block(
    blocks: list[dict[str, Any]],
    asset_urls: Sequence[str],
) -> list[dict[str, Any]]:
    if not asset_urls:
        return blocks
    result = list(blocks)
    result.append(
        {
            "kind": "paragraph",
            "text": "",
            "segments": [],
            "rows": [],
            "html": "",
            "asset_indexes": list(range(len(asset_urls))),
            "asset_urls": list(asset_urls),
        }
    )
    return result


def _preview_text(text: str, *, summary: bool = False) -> str:
    """Interpret source formatting only on the copy used for display."""
    closed = {tag.lower() for tag in re.findall(r"</([pbi])\s*>", text, re.I)}

    def replace(match: re.Match[str]) -> str:
        if match["math"]:
            return re.sub(r"[\r\n]+", " ", match[0])
        tag = (match["tag"] or match["escaped"]).lower()
        # An unpaired single letter between comparisons may be the variable in a<b>c.
        if (tag not in closed and match[0].lower() in ("<p>", "<b>", "<i>")
                and match.start() and text[match.start() - 1].isascii()
                and text[match.start() - 1].isalnum()):
            return match[0]
        if summary and tag in ("sup", "sub"):
            if match[0].startswith("</"):
                return "}"
            return "^{" if tag == "sup" else "_{"
        if tag in ("p", "div") or match["escaped"]:
            return "\n"
        if tag in ("span", "b", "strong", "i", "em"):
            return ""
        return " " if summary else match[0]

    return _PREVIEW_TOKEN.sub(replace, text)


def _project_config_rich_blocks(
    value: Any,
    *,
    formula_index: Mapping[str, str] | None = None,
    calculation_stem: bool = False,
) -> list[dict[str, Any]]:
    source = _preview_text(_IMAGE_PATH_MARKER.sub("", str(value or "")))
    if not source.strip():
        return []
    chunks: list[str] = []
    cursor = 0
    for match in _RICH_TABLE_PATTERN.finditer(source):
        chunks.extend(
            line
            for line in source[cursor : match.start()].splitlines()
            if line.strip()
        )
        chunks.append(match.group(0))
        cursor = match.end()
    chunks.extend(line for line in source[cursor:].splitlines() if line.strip())
    if not chunks and source.strip():
        chunks.append(source)

    # Match the original Word paragraph before removing its printed prefix.
    paragraphs = [{"text": chunk.strip(), "html": preview_html_for_text(formula_index, chunk.strip())}
                  for chunk in chunks if chunk.strip()]
    if calculation_stem:
        paragraphs = clean_stem_blocks(paragraphs)
    result: list[dict[str, Any]] = []
    for paragraph in paragraphs:
        chunk = paragraph["text"]
        structured = _structured_config_rich_text(chunk)
        result.append(
            {
                "kind": structured["kind"],
                "text": chunk,
                "segments": structured["segments"],
                "rows": structured["rows"],
                "html": paragraph["html"],
                "asset_indexes": [],
                "asset_urls": [],
            }
        )
    if calculation_stem:
        from question_bank.services.calculation_layout import layout_calculation_preview
        return layout_calculation_preview(result)
    return result


def _deduplicate_config_rich_blocks(
    *groups: Sequence[dict[str, Any]],
) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    seen: set[str] = set()
    for group in groups:
        for block in group:
            signature = json.dumps(
                {
                    "kind": block.get("kind"),
                    "text": block.get("text"),
                    "segments": block.get("segments"),
                    "rows": block.get("rows"),
                },
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            )
            if signature in seen:
                continue
            seen.add(signature)
            result.append(block)
    return result


def _structured_config_rich_text(text: str) -> dict[str, Any]:
    normalized = str(text or "")
    if normalized.casefold().startswith("<table"):
        rows: list[dict[str, Any]] = []
        for row_match in _RICH_TABLE_ROW_PATTERN.finditer(normalized):
            cells = [
                {"segments": _config_rich_inline_segments(cell_match.group(1))}
                for cell_match in _RICH_TABLE_CELL_PATTERN.finditer(
                    row_match.group(1)
                )
            ]
            if cells:
                rows.append({"cells": cells})
        if rows:
            return {"kind": "table", "segments": [], "rows": rows}
    return {
        "kind": "paragraph",
        "segments": _config_rich_inline_segments(normalized),
        "rows": [],
    }


def _config_rich_inline_segments(text: str) -> list[dict[str, Any]]:
    segments: list[dict[str, Any]] = []
    superscript_depth = 0
    subscript_depth = 0
    underline_depth = 0

    def append_segment(value: str, *, line_break: bool = False) -> None:
        decoded = html.unescape(value)
        if not decoded and not line_break:
            return
        segment = {
            "text": decoded,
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
            segments[-1]["text"] += decoded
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


def _question_previews(
    blocks: Sequence[dict[str, Any]],
    asset_files: dict[str, dict[str, str | None]],
) -> tuple[ConfigQuestionPreview, ...]:
    questions: list[ConfigQuestionPreview] = []
    seen: set[str] = set()
    for block in blocks:
        question_id = str(block.get("question_id") or "").strip()
        if not _QUESTION_ID.fullmatch(question_id) or question_id in seen:
            raise ConfigSourceInvalidError()
        seen.add(question_id)
        question_value = (
            block.get("question_html")
            or block.get("question_text")
            or block.get("text")
            or ""
        )
        assets = asset_files.get(question_id, {})
        image_semantic_source = (
            str(block.get("semantic_source") or "").strip() == "images"
        )
        questions.append(
            ConfigQuestionPreview(
                question_id=question_id,
                question_type=str(block.get("printed_question_type") or "pending"),
                question_preview=(
                    "" if image_semantic_source else _public_preview(question_value)
                ),
                answer_preview=_answer_summary(block),
                answer_present=(
                    bool(
                        str(block.get("answer_text") or "").strip()
                        or str(block.get("canonical_answer") or "").strip()
                        or str(block.get("analysis") or "").strip()
                        or str(block.get("analysis_html") or "").strip()
                        or assets.get("answer")
                    )
                ),
                needs_review=bool(block.get("needs_review")) or (image_semantic_source and not assets.get("question")),
                local_answer_trusted=(
                    False
                    if image_semantic_source
                    else bool(block.get("local_answer_trusted"))
                ),
                has_question_asset=bool(assets.get("question")),
                has_answer_asset=bool(assets.get("answer")),
            )
        )
    return tuple(questions)


def _public_preview(value: Any) -> str:
    text = _IMAGE_MARKER.sub(" ", str(value or ""))
    text = _preview_text(html.unescape(text), summary=True)
    text = " ".join(text.split())
    return text[:PUBLIC_PREVIEW_CHARACTERS]


def _answer_summary(block: dict[str, Any]) -> str:
    canonical = _public_preview(block.get("canonical_answer") or "")
    answer = _public_preview(
        block.get("answer_html") or block.get("answer_text") or ""
    )
    lead = canonical or answer
    if canonical and not canonical.startswith("答案"):
        lead = f"答案 {canonical}"
    return lead[:220]


def _strip_embedded_question_section_heading(block: dict[str, Any]) -> None:
    for field in ("question_text", "text"):
        value = str(block.get(field) or "")
        match = _QUESTION_SECTION_HEADING.search(value.replace("\r", ""))
        if match:
            block[field] = value[: match.start()].rstrip()
    html_value = str(block.get("question_html") or "")
    match = None
    for paragraph in re.finditer(
        r"<p\b[^>]*>.*?</p>",
        html_value,
        re.IGNORECASE | re.DOTALL,
    ):
        plain_paragraph = html.unescape(
            _HTML_TAG.sub("", paragraph.group(0))
        ).replace("\r", "").strip()
        if _QUESTION_SECTION_HEADING.fullmatch(plain_paragraph):
            match = paragraph
            break
    if match is None:
        match = _HTML_QUESTION_SECTION_HEADING.search(html_value)
    if match is None:
        # DOCX rich text is sometimes stored as newline-delimited plain text in
        # question_html.  Treat that representation exactly like question_text.
        match = _QUESTION_SECTION_HEADING.search(html_value.replace("\r", ""))
    if match:
        block["question_html"] = html_value[: match.start()].rstrip()


def _question_from_dict(value: Any) -> ConfigQuestionPreview:
    if not isinstance(value, dict):
        raise ConfigSourceInvalidError()
    try:
        question = ConfigQuestionPreview(
            question_id=str(value["question_id"]),
            question_type=str(value["question_type"]),
            question_preview=str(value["question_preview"]),
            answer_preview=str(value["answer_preview"]),
            answer_present=value["answer_present"] is True,
            needs_review=value["needs_review"] is True,
            local_answer_trusted=value["local_answer_trusted"] is True,
            has_question_asset=value["has_question_asset"] is True,
            has_answer_asset=value["has_answer_asset"] is True,
        )
    except (KeyError, TypeError):
        raise ConfigSourceInvalidError() from None
    if (
        not _QUESTION_ID.fullmatch(question.question_id)
        or len(question.question_preview) > PUBLIC_PREVIEW_CHARACTERS
        or len(question.answer_preview) > PUBLIC_PREVIEW_CHARACTERS
    ):
        raise ConfigSourceInvalidError()
    return question


def _write_bytes_atomic(
    path: Path,
    content: bytes,
    *,
    registry: _OwnedFileRegistry | None = None,
    filesystem: SecureRootFilesystem,
) -> None:
    if registry is not None:
        registry.register(path, manifest_owned=True)
    filesystem.atomic_write_bytes(path, content)


def _image_type(content: bytes | BinaryIO) -> tuple[str, str]:
    try:
        stream = content if hasattr(content, "read") else io.BytesIO(content)
        with Image.open(stream) as image:
            image.verify()
            image_format = str(image.format or "").upper()
    except Exception:
        raise ConfigSourceInvalidError() from None
    result = _IMAGE_FORMATS.get(image_format)
    if result is None:
        raise ConfigSourceInvalidError()
    return result


def _image_dimensions(content: bytes) -> tuple[int, int]:
    try:
        with Image.open(io.BytesIO(content)) as image:
            width, height = image.size
            image_format = str(image.format or "").upper()
            image.verify()
    except Exception:
        raise ConfigSourceInvalidError() from None
    if image_format not in _IMAGE_FORMATS or width <= 0 or height <= 0:
        raise ConfigSourceInvalidError()
    return int(width), int(height)


def _extended_length_path(path: Path) -> Path:
    resolved = str(path.resolve(strict=False))
    if os.name != "nt" or resolved.startswith("\\\\?\\"):
        return Path(resolved)
    if resolved.startswith("\\\\"):
        return Path("\\\\?\\UNC\\" + resolved.lstrip("\\"))
    return Path("\\\\?\\" + resolved)


__all__ = [
    "ConfigAssetNotFoundError",
    "ConfigQuestionPreview",
    "ConfigSourceChangedError",
    "ConfigSourceInvalidError",
    "ConfigSourceNotFoundError",
    "ConfigSourceRecord",
    "ConfigSourceService",
    "ConfigSourceTooLargeError",
    "ConfigSourceTypeUnsupportedError",
    "PreparedGenerationInput",
    "QuestionDecision",
    "decode_upload_filename",
]
