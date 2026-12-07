from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import zipfile
from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass
from pathlib import Path

from docx.oxml import parse_xml
from docx.oxml.ns import qn
from lxml.etree import XMLSyntaxError

from question_bank.models.question import normalize_identity_text
from question_bank.parsers.paper_markup import strip_inline_html
from question_bank.parsers.paper_numbering import (
    IMAGE_MARKER,
    MAIN_QUESTION_MARKER,
    main_marker_is_decimal,
    main_marker_starts_block,
    question_number_key,
)
from question_bank.services.rich_content_service import (
    load_question_rich_content,
    strip_answer_question_echo,
)

from .contracts import (
    ExportReceipt,
    ExportState,
    FormulaFallback,
    MathExpression,
    canonical_hash,
    math_expression_from_payload,
    sha256_bytes,
)
from .word_renderer import WordStyleProfile, validate_docx


@dataclass(frozen=True, slots=True)
class PublishedMathMetadata:
    content_revision: str
    expressions: tuple[MathExpression, ...]
    rich_content: Mapping[str, object] | None
    render_saved_answer_text: bool = False


def data_root_for_database(db_path: str | Path) -> Path:
    database = Path(db_path).resolve()
    if database.parent.name.casefold() in {"databases", "question_bank"}:
        return database.parent.parent
    return database.parent


def published_math_metadata(
    question_id: int,
    *,
    data_root: str | Path,
    question_text: str,
    answer_text: str = "",
    source_file: str | None = None,
    question_number: str = "",
    prefer_saved_answer: bool = False,
) -> PublishedMathMetadata:
    root = Path(data_root).resolve()
    rich_root = root / "question_bank" / "rich_content"
    payload = load_question_rich_content(int(question_id), root=rich_root)
    render_saved_answer_text = bool(prefer_saved_answer and payload and _saved_answer_differs(
        payload, answer_text, question_number=question_number, data_root=root,
    ))
    answers = (payload.get("answer_blocks") or []) if payload else []
    if (
        not render_saved_answer_text and len(answers) >= 2 and source_file
        and question_number.isdecimal() and answer_text.rstrip().endswith(("：", ":", "，", ","))
    ):
        source = root / source_file
        if source.suffix.lower() == ".docx" and source.is_file():
            tail = _decimal_answer_continuation(source, answers, int(question_number))
            if tail:
                payload = {**payload, "answer_blocks": [*answers, *tail]}
                answer_text += "\n" + "\n".join(block["text"] for block in tail)
    expressions: list[MathExpression] = []
    if isinstance(payload, Mapping):
        raw_expressions = payload.get("math_expressions")
        if not isinstance(raw_expressions, (list, tuple)):
            raw_expressions = ()
        for raw in raw_expressions:
            if not isinstance(raw, Mapping):
                continue
            try:
                expressions.append(math_expression_from_payload(raw))
            except (KeyError, TypeError, ValueError):
                continue
    revision = str(payload.get("content_revision") or "") if payload else ""
    if len(revision) != 64 or render_saved_answer_text:
        revision = canonical_hash(
            {
                "question_id": int(question_id),
                "question_text": str(question_text or ""),
                "answer_text": str(answer_text or ""),
            }
        )
    return PublishedMathMetadata(
        content_revision=revision,
        expressions=tuple(expressions),
        rich_content=payload,
        render_saved_answer_text=render_saved_answer_text,
    )


def _answer_text_key(text: str, question_number: str) -> str:
    visible = strip_inline_html(IMAGE_MARKER.sub("", text)).strip()
    number = MAIN_QUESTION_MARKER.match(visible)
    if (
        number and not main_marker_is_decimal(number)
        and question_number_key(number["number"]) == question_number_key(question_number)
    ):
        visible = visible[number.end():]
    return normalize_identity_text(visible.lstrip().removeprefix("【答案】"))


def _saved_answer_differs(
    payload: dict[str, object], answer_text: str, *, question_number: str, data_root: Path,
) -> bool:
    """Keep archived Word formatting when it still represents the saved answer."""
    saved = _answer_text_key(answer_text, question_number)
    answers = payload.get("answer_blocks") or []
    if not saved or not answers:
        return False

    def matches(blocks):
        text = "\n".join(block["text"] for block in blocks)
        return _answer_text_key(text, question_number) == saved

    if matches(answers):
        return False
    without_echo = strip_answer_question_echo(payload.get("question_blocks") or [], answers, data_root=data_root)
    return not matches(without_echo)


def _decimal_answer_continuation(source: Path, answers: list, number: int) -> list[dict]:
    """Older imports treated a decimal at the start of a line as a question number."""
    def visible(node):
        return "".join(child.text or "" for child in node.iter(qn("w:t"), qn("m:t"))).strip()

    if not all(block.get("xml") for block in answers[-2:]):
        return []
    try:
        anchor = [visible(parse_xml(block["xml"])) for block in answers[-2:]]
        with zipfile.ZipFile(source) as archive:
            body = parse_xml(archive.read("word/document.xml")).body
    except (KeyError, OSError, zipfile.BadZipFile, XMLSyntaxError):
        return []
    if not all(anchor):
        return []
    nodes = list(body)
    texts = [visible(node) for node in nodes]
    ends = [i + 2 for i in range(len(texts) - 2) if texts[i:i + 2] == anchor]
    if len(ends) != 1 or not re.match(r"^\d+[.．]\d", texts[ends[0]]):
        return []
    result = []
    for node, text in zip(nodes[ends[0]:], texts[ends[0]:]):
        marker = MAIN_QUESTION_MARKER.match(text)
        if marker and main_marker_starts_block(marker, number):
            return result if int(marker.group("number")) == number + 1 else []
        # Only self-contained source paragraphs can be copied without rebinding assets.
        if node.tag != qn("w:p") or node.xpath(".//w:drawing | .//w:pict | .//w:object | .//w:hyperlink | .//w:fldChar"):
            return []
        if text:
            result.append({"text": text, "xml": node.xml})
        if text.startswith("【点评】"):
            return result
    return []


def export_receipt_path(artifact_path: str | Path) -> Path:
    artifact = Path(artifact_path)
    return artifact.with_suffix(f"{artifact.suffix}.receipt.json")


def save_validated_legacy_export(
    document,
    output_path: str | Path,
    *,
    operation_namespace: str,
    question_ids: Iterable[str],
    content_revisions: Iterable[str],
    style: WordStyleProfile,
    fallbacks: Iterable[FormulaFallback],
) -> ExportReceipt:
    output = Path(output_path).resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        prefix=f".{output.stem}-",
        suffix=".docx",
        dir=output.parent,
        delete=False,
    ) as handle:
        staging = Path(handle.name)
    try:
        from backend.files.storage_ledger import track_storage_files
        with track_storage_files(staging):
            document.save(staging)
        validation_errors = validate_docx(staging)
        if validation_errors:
            raise ValueError("; ".join(validation_errors))
        with staging.open("rb") as stream:
            artifact_hash = hashlib.file_digest(stream, "sha256").hexdigest()
        ids = tuple(str(item) for item in question_ids)
        revisions = tuple(str(item) for item in content_revisions)
        snapshot_revision = canonical_hash(
            {
                "operation_namespace": operation_namespace,
                "question_ids": ids,
                "content_revisions": revisions,
                "style_profile_sha256": style.sha256,
            }
        )
        fallback_items = tuple(fallbacks)
        receipt = ExportReceipt(
            operation_id=f"{operation_namespace}-{artifact_hash[:24]}",
            snapshot_revision=snapshot_revision,
            state=(
                ExportState.COMPLETE_WITH_FALLBACKS
                if fallback_items
                else ExportState.COMPLETE
            ),
            artifact_path=str(output),
            artifact_sha256=artifact_hash,
            question_ids=ids,
            content_revisions=revisions,
            style_profile_sha256=style.sha256,
            converter_version="legacy-export+restricted-math-omml-v1",
            fallbacks=fallback_items,
            validation_errors=(),
        )
        from backend.files.storage_ledger import track_storage_files
        with track_storage_files(staging, output):
            os.replace(staging, output)
        _atomic_write_json(export_receipt_path(output), asdict(receipt))
        return receipt
    finally:
        if staging.exists():
            from backend.files.storage_ledger import track_storage_files
            with track_storage_files(staging):
                staging.unlink()


def load_legacy_export_receipt(artifact_path: str | Path) -> ExportReceipt:
    artifact = Path(artifact_path).resolve()
    payload = json.loads(export_receipt_path(artifact).read_text(encoding="utf-8"))
    receipt = ExportReceipt(
        operation_id=str(payload["operation_id"]),
        snapshot_revision=str(payload["snapshot_revision"]),
        state=ExportState(str(payload["state"])),
        artifact_path=str(payload["artifact_path"]),
        artifact_sha256=str(payload["artifact_sha256"]),
        question_ids=tuple(str(item) for item in payload.get("question_ids") or ()),
        content_revisions=tuple(
            str(item) for item in payload.get("content_revisions") or ()
        ),
        style_profile_sha256=str(payload["style_profile_sha256"]),
        converter_version=str(payload["converter_version"]),
        fallbacks=tuple(
            FormulaFallback(
                question_id=str(item["question_id"]),
                expression_id=str(item["expression_id"]),
                reason=str(item["reason"]),
                asset_path=item.get("asset_path"),
            )
            for item in payload.get("fallbacks") or ()
        ),
        validation_errors=tuple(payload.get("validation_errors") or ()),
    )
    if not artifact.is_file() or sha256_bytes(artifact.read_bytes()) != receipt.artifact_sha256:
        raise ValueError("export artifact no longer matches its receipt")
    return receipt


def _atomic_write_json(path: Path, payload: Mapping[str, object]) -> None:
    encoded = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        prefix=f".{path.name}-",
        suffix=".tmp",
        dir=path.parent,
        delete=False,
    ) as handle:
        staging = Path(handle.name)
        handle.write(encoded)
        handle.flush()
        os.fsync(handle.fileno())
    try:
        from backend.files.storage_ledger import track_storage_files
        with track_storage_files(staging, path):
            os.replace(staging, path)
    finally:
        if staging.exists():
            from backend.files.storage_ledger import track_storage_files
            with track_storage_files(staging):
                staging.unlink()


__all__ = [
    "PublishedMathMetadata",
    "data_root_for_database",
    "export_receipt_path",
    "load_legacy_export_receipt",
    "published_math_metadata",
    "save_validated_legacy_export",
]
