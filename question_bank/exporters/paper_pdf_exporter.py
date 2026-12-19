"""Prepare rich questions and publish PDFs through the shared paper layout."""

from __future__ import annotations

import hashlib
import os
import re
import tempfile
import xml.etree.ElementTree as ET
from itertools import groupby
from pathlib import Path

from docx import Document

from question_bank.document_pipeline.legacy_exports import data_root_for_database
from question_bank.personalized_papers import latex_render as lr
from question_bank.personalized_papers.latex_render import LatexRenderError
from question_bank.services.assembly_basket_state import SectionSpec
from question_bank.services.rich_content_service import strip_answer_question_echo
from question_bank.services.stem_printing import clean_stem_blocks, clean_stem_text

from .paper_docx_exporter import (
    _add_text_and_images,
    _answer_owned_image_paths,
    _dedupe_paths,
    _default_title,
    _group_indexed_questions,
    _image_paths_from_text,
    _resolve_image_path,
    _rich_blocks,
    _safe_filename,
    _strip_plain_answer_echo,
    _unembedded_image_paths,
)


def _checked_image(value: str, data_root: Path) -> Path:
    path = _resolve_image_path(value, data_root=data_root)
    if path is None:
        raise LatexRenderError("题目配图缺失，请检查题目或选择 Word 导出")
    resolved = path.resolve()
    if data_root.resolve() not in resolved.parents:
        raise LatexRenderError("题目配图超出题库文件范围，请检查题目")
    return resolved


def _blocks(
    question: dict,
    metadata,
    key: str,
    data_root: Path,
    *,
    strip_echo: bool = False,
    editable: bool = False,
    fallback_sink=None,
) -> list[dict]:
    """Use original rich XML, or parse text through the existing Word parser.

    The temporary Word document lives only in memory; image relationships point
    at original assets. No preview preparation or real data writes occur.
    """
    answer = key == "answer_blocks"
    blocks = [] if answer and metadata.render_saved_answer_text else _rich_blocks(metadata.rich_content, key)
    source_id = str(question.get("_source_id") or f"question-{question['id']}") + ("-answer" if answer else "")
    selected_parts = not answer and bool(question.get("_selected_part_count"))
    removed_images: set[str] = set()
    text = str(question.get("answer_text" if answer else "question_text") or "")
    if answer and strip_echo:
        if blocks:
            blocks = strip_answer_question_echo(
                _rich_blocks(metadata.rich_content, "question_blocks"),
                blocks,
                data_root=data_root,
                removed_image_paths=removed_images,
            )
        else:
            text = _strip_plain_answer_echo(question, metadata.rich_content, text, data_root, removed_images)
    if not answer:
        blocks = clean_stem_blocks(blocks)
        if blocks and selected_parts:
            blocks[0]["selected_calculation_parts"] = True
        text = clean_stem_text(text)
    image_values = _dedupe_paths(
        [
            *(question.get("answer_image_paths" if answer else "image_paths") or []),
            *_image_paths_from_text(text),
            # Older text blocks can own a drawing without an XML reference.
            *(value for block in blocks if not str(block.get("xml") or "").strip()
              for value in (block.get("image_relationships") or {}).values()),
        ]
    )
    paths = [_checked_image(value, data_root) for value in image_values if value not in removed_images]
    if paths and not answer:
        paths = [
            Path(path)
            for path in _unembedded_image_paths(
                paths,
                _answer_owned_image_paths(question, metadata.rich_content, data_root),
            )
        ]
    if blocks:
        embedded = set()
        for block in blocks:
            refs = _image_paths_from_text(block.get("text") or "")
            if str(block.get("xml") or "").strip():
                refs = [*refs, *(block.get("image_relationships") or {}).values()]
            embedded.update(_checked_image(value, data_root) for value in refs)
        paths = [Path(path) for path in _unembedded_image_paths(paths, embedded)]
        rich_blocks = []
        for has_xml, group in groupby(blocks, key=lambda block: bool(str(block.get("xml") or "").strip())):
            if has_xml:
                rich_blocks.extend(group)
                continue
            plain = "\n".join(str(block.get("text") or "") for block in group).strip()
            if plain:
                rich_blocks.extend(_text_blocks(plain, [], metadata, data_root, selected_parts, editable, fallback_sink, source_id))
        blocks = rich_blocks
        text = ""
        if not paths:
            return blocks
    return blocks + _text_blocks(text or ("暂无答案" if answer and not blocks else ""), paths,
                                 metadata, data_root, selected_parts, editable, fallback_sink, source_id)


# Some pasted questions have unmarked fractions or LaTeX delimiters instead of
# dollars. Leave existing equations, systems and image references in one piece.
_PRINT_MATH = re.compile(
    r"\[\[IMAGE:[^\]]+\]\]|\$\$.+?\$\$|\$[^$]+\$|\\begin\{cases\}.*?\\end\{cases\}"
    r"|(?P<delimited>\\\(.+?\\\)|\\\[.+?\\\])"
    r"|(?P<bare>\\(?:[dt]?frac(?:\{[^{}\n$]+\}\{[^{}\n$]+\}|[0-9]{2}(?!\d))|sqrt\{[^{}\n$]+\}))",
    re.DOTALL,
)


def _print_math(match):
    value = match[0]
    if value.startswith("[[IMAGE:"):
        return value
    if match["delimited"]:
        value = "$" + " ".join(value[2:-2].splitlines()) + "$"
    elif match["bare"]:
        value = "$" + value + "$"
    # The restricted Word converter requires explicit groups for both digits.
    return re.sub(r"(\\[dt]?frac)([0-9])([0-9])(?!\d)", r"\1{\2}{\3}", value)


def _text_blocks(text, paths, metadata, data_root, selected_parts, editable, fallback_sink, source_id):
    """Use the Word text/LaTeX parser for legacy paragraphs without Word XML."""
    document = Document()
    fallbacks = []
    marked = [_checked_image(value, data_root) for value in _image_paths_from_text(text)]
    _add_text_and_images(
        document,
        _PRINT_MATH.sub(_print_math, text) if "\\" in text and not metadata.expressions else text,
        extra_image_paths=_unembedded_image_paths(paths, marked),
        expressions=metadata.expressions,
        question_id=source_id,
        fallback_sink=fallbacks,
        data_root=data_root,
    )
    # Word can keep a formula's editable source when OMML conversion fails.
    if fallback_sink is not None:
        fallback_sink.extend(fallbacks)
    if fallbacks and not editable:
        raise LatexRenderError("公式暂不支持 PDF，请检查题目或选择 Word 导出")
    by_hash = {hashlib.sha256(path.read_bytes()).digest(): path for path in (*paths, *marked)}
    for fallback in fallbacks:
        if fallback.asset_path and _resolve_image_path(fallback.asset_path, data_root=data_root):
            path = _checked_image(fallback.asset_path, data_root)
            by_hash[hashlib.sha256(path.read_bytes()).digest()] = path
    relationships = {}
    for relationship_id, relationship in document.part.rels.items():
        if relationship.reltype.endswith("/image"):
            asset = by_hash.get(hashlib.sha256(relationship.target_part.blob).digest())
            if asset is None:
                raise LatexRenderError("无法核对题目配图，请选择 Word 导出")
            relationships[relationship_id] = asset.relative_to(
                data_root.resolve()
            ).as_posix()
    blocks = []
    for node in document.element.body:
        if lr._local_name(node.tag) in {"p", "tbl"}:
            blocks.append({"xml": node.xml, "image_relationships": relationships,
                           "selected_calculation_parts": selected_parts})
    return blocks


def _groups(questions: list[dict], grouped_by_type: bool, sections):
    if sections:
        by_id = {int(question["id"]): question for question in questions}
        seen = set()
        groups = []
        index = 1
        for section in sections:
            group = []
            for question_id in section.question_ids:
                if question_id in by_id and question_id not in seen:
                    group.append((index, by_id[question_id]))
                    seen.add(question_id)
                    index += 1
            if group:
                groups.append((section.title.strip(), group))
        if seen != set(by_id):
            raise ValueError("分节未包含全部题目，请重新核对草稿")
        return groups
    if grouped_by_type:
        return [
            (title, group)
            for title, group in zip(
                ("选择题", "填空题", "解答题"), _group_indexed_questions(questions)
            )
            if group
        ]
    return [("", list(enumerate(questions, start=1)))]


def export_question_paper_pdf(
    db_path: str | Path, question_ids: list[int], output_dir: str | Path, *,
    title: str, compiler=None, check_cancelled=None, **settings,
) -> Path:
    paper = dict(settings, title=title, question_ids=question_ids, output_dir=output_dir)
    return export_question_paper_pdf_batch(db_path, [paper], output_dir, compiler=compiler,
                                           check_cancelled=check_cancelled)[0]


def export_question_paper_pdf_batch(db_path, papers: list[dict], output_dir, *, compiler=None, check_cancelled=None) -> list[Path]:
    """Compile shared fragments once. Every student gets independent physical pages."""
    from backend.files.storage_ledger import track_storage_files
    from .print_jobs import job_paper
    from .print_paper import compose_pdfs

    if not papers:
        return []
    root = data_root_for_database(db_path)
    inputs, destinations = [], []
    for request in papers:
        if check_cancelled:
            check_cancelled()
        options = dict(request)
        parent = Path(options.pop("output_dir", output_dir))
        options.pop("check_cancelled", None)
        options["title"] = options["title"].strip() or _default_title()
        inputs.append((*job_paper(db_path, **options), "student"))
        destinations.append(parent / ((_safe_filename(options["title"]) or "question_paper") + ".pdf"))
    if len(set(destinations)) != len(destinations):
        raise ValueError("不同试卷不能写入同一文件")
    try:
        results = compose_pdfs(inputs, root, compiler=compiler, check_cancelled=check_cancelled)
    except (ET.ParseError, ValueError, KeyError, OSError) as exc:
        raise LatexRenderError("题目排版失败，请核对公式及配图，或选择 Word 导出") from exc

    for destination, (data, _) in zip(destinations, results, strict=True):
        if check_cancelled:
            check_cancelled()
        destination.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=destination.parent, prefix=".paper-") as stage:
            temp = Path(stage) / "paper.pdf"
            with track_storage_files(temp, destination):
                temp.write_bytes(data)
                os.replace(temp, destination)
    return destinations


__all__ = ["export_question_paper_pdf", "export_question_paper_pdf_batch"]
