from __future__ import annotations

import gzip
import hashlib
import json
import re
import unicodedata
import zlib
from pathlib import Path

from docx.oxml import parse_xml
from docx.oxml.ns import qn
from lxml.etree import XMLSyntaxError

from question_bank.database.paths import project_data_root
from question_bank.services.asset_path_service import resolve_question_bank_asset_path
from question_bank.services.file_cache import cached_parsed_file, file_is_file

RICH_CONTENT_VERSION = 3
_QUESTION_SECTION_HEADING = re.compile(
    r"^\s*(?:[一二三四五六七八九十]+|\d+)\s*[、.．]\s*"
    r"(?:选择|填空|解答|计算|证明|作图)题[^\n]*\s*$"
)
_IMAGE_MARKER = re.compile(r"\[\[IMAGE:.+?\]\]", re.IGNORECASE | re.DOTALL)


_STEM_DISPLAY_MARKUP = re.compile(
    r"\[\[IMAGE:[^\]]+\]\]|</?(?:p|span|b|strong|i|em|u|sup|sub)\b[^>]*>",
    re.IGNORECASE,
)


def _source_score_span(text: str, question_number: str | None = None):
    # Frozen blocks normally carry their original number. For older blocks
    # without that metadata, accept an unambiguous main-question label only.
    number_prefix = r"(?:(?:第\s*)?\d+\s*(?:[.．、]|题)\s*)?"
    if question_number:
        number = re.escape(str(question_number))
        number_prefix = (
            rf"(?:(?:(?:第\s*)?{number}\s*(?:[.．、]|题)|"
            rf"[（(]\s*{number}\s*[）)])\s*)?"
        )
    return re.match(
        rf"^\s*{number_prefix}(?:(?:计算(?:下列各[题式])?|化简(?:下列各式)?|"
        r"解(?:下列)?(?:方程(?:组)?|不等式(?:组)?))[ \t\u3000]*)?"
        r"(?P<score>[（(][ \t\u3000]*(?:本小题|本题|满分|每题)?[ \t\u3000]*"
        r"\d+(?:\.\d+)?[ \t\u3000]*分(?:[，,][ \t\u3000]*共[ \t\u3000]*\d+(?:\.\d+)?[ \t\u3000]*分)?"
        r"[ \t\u3000]*[）)][ \t\u3000]*)",
        text,
    )


def _stem_visible_characters(text: str) -> tuple[str, list[int]]:
    offsets = []
    cursor = 0
    for marker in _STEM_DISPLAY_MARKUP.finditer(text):
        offsets.extend(range(cursor, marker.start()))
        cursor = marker.end()
    offsets.extend(range(cursor, len(text)))
    return "".join(text[index] for index in offsets), offsets


def strip_question_source_score(text: str, *, question_number: str | None = None) -> str:
    """Remove only a complete leading printed score; keep formatting tokens."""
    visible, offsets = _stem_visible_characters(text)
    match = _source_score_span(visible, question_number)
    if match is None:
        return text
    start, end = match.span("score")
    removed = set(offsets[start:end])
    return "".join(char for index, char in enumerate(text) if index not in removed)


def _source_score_xml_pieces(root):
    pieces = []
    for node in root.iter():
        if node.tag == qn("w:t"):
            pieces.append((node, node.text or ""))
        elif node.tag in {qn("m:oMath"), qn("m:oMathPara"), qn("w:br")}:
            pieces.append((None, "\0"))
        elif node.tag == qn("w:tab"):
            pieces.append((None, "\0"))
    return pieces


def _strip_source_score_xml(xml: str, question_number: str | None) -> str:
    # Parse a fresh element and touch only ordinary Word text. OMML formulas,
    # drawing relationships, run styles and paragraph structure stay intact.
    root = parse_xml(xml)
    pieces = _source_score_xml_pieces(root)
    match = _source_score_span("".join(text for _, text in pieces), question_number)
    if match is None:
        # A few Word papers store the score's brackets/digits as literal OMML
        # runs. Expose only those literal glyphs; real formulas stay opaque.
        pieces = []
        def walk(node):
            if node.tag == qn('w:t'):
                pieces.append((node, node.text or ''))
            elif node.tag in {qn('m:oMath'), qn('m:oMathPara')}:
                texts = list(node.iter(qn('m:t')))
                value = ''.join(item.text or '' for item in texts)
                structural = {qn('m:f'), qn('m:rad'), qn('m:d'), qn('m:sSup'), qn('m:sSub')}
                if re.fullmatch(r'[\d()（）.\s]+', value) and not any(child.tag in structural for child in node.iter()):
                    pieces.extend((item, item.text or '') for item in texts)
                else:
                    pieces.append((None, '\0'))
            elif node.tag in {qn('w:br'), qn('w:tab')}:
                pieces.append((None, '\0'))
            else:
                for child in node:
                    walk(child)
        walk(root)
        match = _source_score_span(''.join(text for _, text in pieces), question_number)
    if match is None:
        raise ValueError("题干分值与 Word 文字无法一致清理，请核对原文件")
    start, end = match.span("score")
    offset = 0
    for node, text in pieces:
        if node is not None:
            node.text = "".join(
                char for index, char in enumerate(text, offset)
                if not start <= index < end
            )
        offset += len(text)
    return root.xml


def _strip_leading_number_xml(xml: str, pattern: "re.Pattern[str]") -> str:
    root = parse_xml(xml)
    pieces = _source_score_xml_pieces(root)
    match = pattern.match("".join(text for _, text in pieces))
    if match is None:
        return xml
    start, end = match.span()
    offset = 0
    for node, text in pieces:
        if node is not None:
            node.text = "".join(
                char for index, char in enumerate(text, offset)
                if not start <= index < end
            )
        offset += len(text)
    return root.xml


def strip_leading_question_number(
    blocks: list[dict[str, object]], question_number: str | None = None,
) -> list[dict[str, object]]:
    """Remove a residual source-paper number (``8.``/``8．``/``8、`` plus
    optional spaces) from the first text-bearing block's text and XML."""
    num = str(question_number or "").strip()
    cleaned = [dict(block) for block in blocks]
    if not num:
        return cleaned
    pattern = re.compile(rf"^\s*{re.escape(num)}\s*[.。、．](?!\d)\s*")
    for block in cleaned:
        text = str(block.get("text") or "")
        xml = str(block.get("xml") or "")
        if not text.strip() and not xml.strip():
            continue
        if text.strip():
            visible, offsets = _stem_visible_characters(text)
            match = pattern.match(visible)
            if match is not None:
                removed = set(offsets[: match.end()])
                block["text"] = "".join(
                    char for index, char in enumerate(text) if index not in removed
                )
        if xml.strip():
            block["xml"] = _strip_leading_number_xml(xml, pattern)
        break
    return cleaned


def _echo_normalized_text(text: str) -> str:
    text = unicodedata.normalize("NFKC", text)
    stripped = strip_question_source_score(text)
    visible, _ = _stem_visible_characters(stripped)
    visible = re.sub(r"^\s*\d+\s*[.。、．](?!\d)\s*", "", visible)
    return re.sub(r"\s+", "", visible)


def _block_echo_text(block: dict[str, object]) -> str:
    text = str(block.get("text") or "")
    if text.strip():
        return text
    xml = str(block.get("xml") or "")
    if xml.strip():
        try:
            pieces = _source_score_xml_pieces(parse_xml(xml))
        except (XMLSyntaxError, ValueError):
            return ""
        return "".join(piece for _, piece in pieces)
    return ""


_IMAGE_MARKER_INNER = re.compile(
    r"\[\[IMAGE:([^\]]+?)\]\]", re.IGNORECASE | re.DOTALL
)


def _block_image_paths(block: dict[str, object]) -> set[str]:
    paths = {
        str(marker.group(1)).strip()
        for marker in _IMAGE_MARKER_INNER.finditer(str(block.get("text") or ""))
        if str(marker.group(1)).strip()
    }
    for value in (block.get("image_relationships") or {}).values():
        path = str(value).strip()
        if path:
            paths.add(path)
    return paths


def _complete_question_echo_end(question_text: str, answer_blocks: list[dict[str, object]]) -> int | None:
    if not question_text:
        return None
    for index, block in enumerate(answer_blocks, 1):
        text = _echo_normalized_text(_block_echo_text(block))
        if not question_text.startswith(text):
            return None
        question_text = question_text[len(text):]
        if not question_text:
            return index
    return None


def strip_answer_question_echo(
    question_blocks: list[dict[str, object]],
    answer_blocks: list[dict[str, object]],
    *,
    data_root: Path | None = None,
    removed_image_paths: set[str] | None = None,
    require_complete_question: bool = False,
) -> list[dict[str, object]]:
    """Drop leading answer blocks that merely reprint the question.

    A bank answer section often opens with the stem, its source score and
    figures before the real solution. Leading blocks whose normalized text
    (NFKC punctuation folding, no whitespace, image markers, question number
    or score) is contained in the normalized question text are echoes;
    media-only leading blocks whose images already appear in the question
    are echoes too (images compare by file content when data_root resolves
    them, falling back to the stored path). Stripping stops at the first
    block that is not an echo. If every block would be removed the original
    list is returned unchanged.

    When comparing plain text, require a complete copy of the question so
    a short answer that also occurs in the stem cannot be removed.
    """
    normalized_question = "".join(
        _echo_normalized_text(_block_echo_text(block))
        for block in question_blocks
    )
    echo_end = None
    if require_complete_question:
        echo_end = _complete_question_echo_end(normalized_question, answer_blocks)
        if echo_end is None:
            return list(answer_blocks)
    identity_cache: dict[str, str] = {}

    def image_identity(path: str) -> str:
        key = path.strip()
        if key not in identity_cache:
            digest = None
            resolved = None
            try:
                resolved = resolve_question_bank_asset_path(
                    key,
                    data_root=data_root,
                    search_subdirs=(
                        "question_bank/extracted_images",
                        "question_bank/previews",
                    ),
                )
            except Exception:
                resolved = None
            if resolved is None or not resolved.is_file():
                candidate = Path(key)
                resolved = (
                    candidate
                    if candidate.is_absolute() and candidate.is_file()
                    else None
                )
            if resolved is not None and resolved.is_file():
                digest = hashlib.sha256(resolved.read_bytes()).hexdigest()
            identity_cache[key] = (
                f"sha256:{digest}" if digest else f"path:{key}"
            )
        return identity_cache[key]

    question_images = {
        image_identity(path)
        for block in question_blocks
        for path in _block_image_paths(block)
    }
    retained_media = []
    for index, block in enumerate(answer_blocks):
        normalized = _echo_normalized_text(_block_echo_text(block))
        images = _block_image_paths(block)
        standalone_choice = normalized.upper() in {"A", "B", "C", "D"} and not images
        text_echo = index < echo_end if echo_end is not None else (
            normalized in normalized_question and not standalone_choice
        )
        if normalized and text_echo:
            continue
        if not normalized and images and {
            image_identity(path) for path in images
        } <= question_images:
            continue
        if not normalized and images:
            # A solution may use a redrawn figure before repeating the options.
            # Retain that figure and continue removing exact text echoes.
            retained_media.append(block)
            continue
        if removed_image_paths is not None:
            retained_ids = {id(item) for item in retained_media}
            for removed in answer_blocks[:index]:
                if id(removed) not in retained_ids:
                    removed_image_paths.update(_block_image_paths(removed))
        if removed_image_paths is not None and retained_media and normalized:
            # Put a redrawn solution figure under its own numbered explanation.
            # A leading standalone image otherwise lands after the previous answer.
            return [block, *retained_media, *answer_blocks[index + 1:]]
        return [*retained_media, *answer_blocks[index:]]
    return list(answer_blocks)


def strip_question_source_score_blocks(
    blocks: list[dict[str, object]], *, question_number: str | None = None,
) -> list[dict[str, object]]:
    """Clean the first visible stem block on copies; never change answers."""
    cleaned = [dict(block) for block in blocks]
    for block in cleaned:
        text = str(block.get("text") or "")
        xml = str(block.get("xml") or "")
        if not text.strip() and xml.strip():
            text = "".join(value for _, value in _source_score_xml_pieces(parse_xml(xml)))
        if not clean_question_blocks([{"text": text}]):
            continue
        visible, _ = _stem_visible_characters(text)
        if not visible.strip():
            continue
        stripped = strip_question_source_score(text, question_number=question_number)
        if stripped != text:
            if xml.strip():
                block["xml"] = _strip_source_score_xml(xml, question_number)
            if str(block.get("text") or "").strip():
                block["text"] = stripped
        break
    return cleaned


def clean_question_blocks(
    blocks: list[dict[str, object]] | None,
) -> list[dict[str, object]]:
    return [
        block
        for block in blocks or []
        if not _QUESTION_SECTION_HEADING.fullmatch(
            _IMAGE_MARKER.sub(
                "", str(block.get("text") or "").replace("\r", "")
            ).strip()
        )
    ]


def rich_content_root(root: str | Path | None = None) -> Path:
    return Path(root) if root is not None else project_data_root() / "question_bank" / "rich_content"


def rich_content_path(question_id: int, root: str | Path | None = None) -> Path:
    return rich_content_root(root) / f"question_{int(question_id)}.json.gz"


def _legacy_rich_content_path(question_id: int, root: str | Path | None = None) -> Path:
    return rich_content_root(root) / f"question_{int(question_id)}.json"


def stem_display_key(text: str, blocks: list) -> str:
    return hashlib.sha256(json.dumps([text, blocks], ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def analysis_stem(rich: dict, text: str) -> tuple[str, list]:
    """Keep the original analysis input only while the verified display is intact."""
    blocks = rich.get("question_blocks", [])
    source = rich.get("reextract_source")
    if isinstance(source, dict) and source.get("display_key") == stem_display_key(text, blocks):
        return source["text"], source["blocks"]
    return text, blocks


def save_question_rich_content(
    question_id: int,
    *,
    question_blocks: list[dict[str, object]] | None = None,
    answer_blocks: list[dict[str, object]] | None = None,
    source_points: float | None = None,
    source_question_text: str | None = None,
    reextract_source: dict | None = None,
    root: str | Path | None = None,
) -> Path | None:
    if not question_blocks and not answer_blocks and source_points is None and not source_question_text:
        return None
    from question_bank.atomic_files import write_bytes_atomic

    output_path = rich_content_path(question_id, root)
    payload = {
        "version": RICH_CONTENT_VERSION,
        "question_id": int(question_id),
        "question_blocks": clean_question_blocks(question_blocks),
        "answer_blocks": answer_blocks or [],
    }
    if source_points is not None:
        payload["source_points"] = source_points
    if source_question_text is not None:
        payload["source_question_text"] = source_question_text
    if reextract_source:
        payload["reextract_source"] = reextract_source
    text = json.dumps(payload, ensure_ascii=False, indent=2)
    compressed = gzip.compress(text.encode("utf-8"), compresslevel=6, mtime=0)
    write_bytes_atomic(output_path, compressed)
    from backend.files.storage_ledger import track_storage_files
    legacy = _legacy_rich_content_path(question_id, root)
    with track_storage_files(legacy):
        legacy.unlink(missing_ok=True)
    return output_path


class RichContentReadError(ValueError):
    """An existing sidecar cannot supply the supported content structure."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


def _parse_rich_content(path: Path) -> dict[str, object]:
    try:
        raw = path.read_bytes()
        if path.suffix == ".gz":
            raw = gzip.decompress(raw)
    except (OSError, EOFError, zlib.error) as exc:
        raise RichContentReadError("rich_content_unreadable") from exc
    try:
        payload = json.loads(raw.decode("utf-8-sig"))
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise RichContentReadError("rich_content_invalid_json") from exc
    if not isinstance(payload, dict) or not any(
        key in payload for key in ("question_blocks", "answer_blocks")
    ):
        raise RichContentReadError("rich_content_unknown_structure")
    for key in ("question_blocks", "answer_blocks"):
        blocks = payload.get(key, [])
        if not isinstance(blocks, list):
            raise RichContentReadError("rich_content_invalid_blocks")
        normalized: list[dict[str, object]] = []
        for block in blocks:
            if not isinstance(block, dict):
                raise RichContentReadError("rich_content_invalid_blocks")
            text = block.get("text", "")
            xml = block.get("xml", "")
            relationships = block.get("image_relationships", {})
            if (
                not isinstance(text, str)
                or not isinstance(xml, str)
                or not isinstance(relationships, dict)
                or any(
                    not isinstance(name, str) or not isinstance(source, str)
                    for name, source in relationships.items()
                )
                or not any(name in block for name in ("text", "xml", "image_relationships"))
            ):
                raise RichContentReadError("rich_content_invalid_blocks")
            if xml.strip():
                try:
                    element = parse_xml(xml.encode("utf-8"))
                except (XMLSyntaxError, UnicodeError) as exc:
                    raise RichContentReadError("rich_content_invalid_xml") from exc
                if element.tag not in {qn("w:p"), qn("w:tbl")}:
                    raise RichContentReadError("rich_content_unknown_structure")
            normalized.append({**block, "text": text})
        payload[key] = clean_question_blocks(normalized) if key == "question_blocks" else normalized
    return payload


def load_question_rich_content(
    question_id: int,
    root: str | Path | None = None,
    *,
    strict: bool = False,
) -> dict[str, object] | None:
    path = rich_content_path(question_id, root)
    try:
        if not file_is_file(path):
            path = _legacy_rich_content_path(question_id, root)
            if not file_is_file(path):
                return None
        # Format metadata does not decide whether the supported blocks can be read.
        payload = cached_parsed_file(path, _parse_rich_content)
        stored_id = payload.get("question_id")
        if stored_id is not None and (
            isinstance(stored_id, bool)
            or str(stored_id) != str(int(question_id))
        ):
            raise RichContentReadError("rich_content_question_mismatch")
        return payload
    except OSError as exc:
        if strict:
            raise RichContentReadError("rich_content_unreadable") from exc
        return None
    except RichContentReadError:
        if strict:
            raise
        return None


def is_question_rich_content_current(question_id: int, root: str | Path | None = None) -> bool:
    return load_question_rich_content(question_id, root) is not None


__all__ = [
    "RichContentReadError",
    "clean_question_blocks",
    "is_question_rich_content_current",
    "load_question_rich_content",
    "save_question_rich_content",
    "strip_question_source_score",
    "strip_question_source_score_blocks",
]
