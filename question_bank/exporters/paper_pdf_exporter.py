"""Ordinary assembly PDF export using the local LaTeX engine.

Reuses published question content and the existing Word text/OMML parser.
PDF is explicit: unsupported content fails without publishing a partial file.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import tempfile
import xml.etree.ElementTree as ET
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
from itertools import groupby
from threading import Lock
from pathlib import Path

from docx import Document

from question_bank.document_pipeline.legacy_exports import (
    data_root_for_database,
    published_math_metadata,
    PublishedMathMetadata,
)
from question_bank.document_pipeline.word_renderer import answer_space_lines, asks_to_plot
from question_bank.personalized_papers import latex_render as lr
from question_bank.personalized_papers.latex_render import (
    LatexRenderError,
    TectonicCompiler,
)
from question_bank.personalized_papers.rendering import lone_tail_question
from question_bank.services.assembly_basket_state import SectionSpec
from question_bank.services.question_read_service import QuestionBankReadService
from question_bank.services.rich_content_service import (
    strip_answer_question_echo,
    strip_leading_question_number,
    strip_question_source_score,
    strip_question_source_score_blocks,
)

from .latex_layout import (
    MACROS,
    TABLE_PROBE_MACROS,
    PaperLatexLayout,
    continuation_footer,
    escape_text,
    table_choices,
)
from .paper_docx_exporter import (
    _add_text_and_images,
    _answer_owned_image_paths,
    _canonical_type_group,
    _dedupe_paths,
    _default_title,
    _group_indexed_questions,
    _image_paths_from_text,
    _resolve_image_path,
    _rich_blocks,
    _safe_filename,
    _section_index_label,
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
) -> list[dict]:
    """Use original rich XML, or parse text through the existing Word parser.

    The temporary Word document lives only in memory; image relationships point
    at original assets. No preview preparation or real data writes occur.
    """
    answer = key == "answer_blocks"
    blocks = [] if answer and metadata.render_saved_answer_text else _rich_blocks(metadata.rich_content, key)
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
        blocks = strip_question_source_score_blocks(
            blocks, question_number=str(question.get("question_number") or ""),
        )
        blocks = strip_leading_question_number(blocks, str(question.get('question_number') or ''))
        if blocks and selected_parts:
            blocks[0]["selected_calculation_parts"] = True
        text = strip_question_source_score(
            text, question_number=str(question.get("question_number") or ""),
        )
    image_values = _dedupe_paths(
        [
            *(question.get("answer_image_paths" if answer else "image_paths") or []),
            *_image_paths_from_text(text),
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
        embedded = {
            _checked_image(value, data_root)
            for block in blocks
            for value in [*(block.get("image_relationships") or {}).values(),
                          *_image_paths_from_text(block.get("text") or "")]
        }
        paths = [Path(path) for path in _unembedded_image_paths(paths, embedded)]
        rich_blocks = []
        for has_xml, group in groupby(blocks, key=lambda block: bool(str(block.get("xml") or "").strip())):
            if has_xml:
                rich_blocks.extend(group)
                continue
            plain = "\n".join(str(block.get("text") or "") for block in group).strip()
            if plain:
                rich_blocks.extend(_text_blocks(plain, [], metadata, data_root, selected_parts))
        blocks = rich_blocks
        text = ""
        if not paths:
            return blocks
    return blocks + _text_blocks(text or ("暂无答案" if answer and not blocks else ""), paths,
                                 metadata, data_root, selected_parts)


def _text_blocks(text, paths, metadata, data_root, selected_parts):
    """Use the Word text/LaTeX parser for legacy paragraphs without Word XML."""
    document = Document()
    fallbacks = []
    marked = [_checked_image(value, data_root) for value in _image_paths_from_text(text)]
    _add_text_and_images(
        document,
        text,
        extra_image_paths=_unembedded_image_paths(paths, marked),
        expressions=metadata.expressions,
        fallback_sink=fallbacks,
        data_root=data_root,
    )
    if fallbacks:
        raise LatexRenderError("公式暂不支持 PDF，请检查题目或选择 Word 导出")
    by_hash = {hashlib.sha256(path.read_bytes()).digest(): path for path in (*paths, *marked)}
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


def _choice_answer_table(group) -> str:
    numbers = [
        index
        for index, question in group
        if _canonical_type_group(question.get("question_type")) == "选择题"
    ]
    chunks = []
    for start in range(0, len(numbers), 10):
        row = numbers[start : start + 10]
        width = (174 - 3 * len(row) - 0.141 * (len(row) + 1)) / len(row)
        spec = "|" + "|".join(f"p{{{width:.3f}mm}}" for _ in row) + "|"
        chunks.append(
            r"\LayoutKeep{\setlength{\tabcolsep}{1.5mm}\begin{tabular}{"
            + spec
            + r"}\hline "
            + " & ".join(map(str, row))
            + r"\\\hline "
            + " & ".join(r"\rule{0pt}{6mm}" for _ in row)
            + r"\\\hline\end{tabular}}"
        )
    return "\n".join(chunks)


def _render_source(
    groups,
    prepared,
    *,
    data_root,
    title,
    header_text,
    include_answer,
    include_answer_space,
    include_student_fields,
    choices,
    footer,
    probes,
    include_choice_answer_table=True,
    answer_space_cap=None,
    question_notes=None,
    entry_templates=None,
):
    layout = PaperLatexLayout(choices, entry_templates)
    body = [r"\begin{center}{\Large\bfseries " + escape_text(title) + r"}\end{center}"]
    if header_text:
        body.append(r"\begin{center}" + escape_text(header_text) + r"\end{center}")
    if include_student_fields:
        body.append(
            r"姓名：\underline{\hspace{30mm}}\hspace{8mm}班级：\underline{\hspace{30mm}}"
            r"\hspace{8mm}日期：\underline{\hspace{30mm}}\par"
        )
    for section_index, (heading, group) in enumerate(groups):
        lead_in = ''
        if heading:
            lead_in = (
                r"\section*{"
                + escape_text(f"{_section_index_label(section_index)}、{heading}")
                + "}"
            )
            answer_table = _choice_answer_table(group) if include_answer_space and include_choice_answer_table else ''
            if answer_table:
                body.append(lead_in + answer_table)
                lead_in = ''
        for index, question in group:
            lines = question.get('_answer_space_lines')
            if lines is None:
                lines = answer_space_lines(question.get("question_type"), question.get("question_text"))
            if answer_space_cap is not None:
                lines = min(lines, answer_space_cap)
            note = (question_notes or {}).get(int(question["id"]))
            if note:
                lead_in += (
                    r"\noindent{\small\color{black!60}"
                    + escape_text(note)
                    + r"}\par\nopagebreak\vspace{2pt}"
                )
            try:
                flow = layout.flow(
                    prepared[int(question["id"])][0],
                    data_root=data_root,
                    number=index,
                    answer_lines=lines if include_answer_space else 0,
                    side_answer_space=asks_to_plot(question.get("question_text")),
                    lead_in=lead_in,
                )
            except (LatexRenderError, ET.ParseError, ValueError, TypeError, KeyError) as exc:
                raise LatexRenderError(
                    f"第 {index} 题（题库编号 {int(question['id'])}）暂不支持 PDF，请换掉这道题或选择 Word 导出"
                ) from exc
            body.append(flow)
            lead_in = ''
    if include_answer:
        body.append(r"\newpage\setlength{\parskip}{1.5pt}")
        lead_in = r"\LayoutAnswerHeading{答案解析}"
        layout.mode = "answer"
        for section_index, (heading, group) in enumerate(groups):
            if heading:
                lead_in += (
                    r"\LayoutAnswerHeading{"
                    + escape_text(
                        f"{_section_index_label(section_index)}、{heading}答案"
                    )
                    + "}"
                )
            for index, question in group:
                try:
                    flow = layout.flow(
                        prepared[int(question["id"])][1],
                        data_root=data_root,
                        number=index,
                        lead_in=lead_in,
                    )
                except (LatexRenderError, ET.ParseError, ValueError, TypeError, KeyError) as exc:
                    raise LatexRenderError(
                        f"第 {index} 题（题库编号 {int(question['id'])}）暂不支持 PDF，请换掉这道题或选择 Word 导出"
                    ) from exc
                body.append(flow)
                lead_in = ''
    header = lr._HEADER.replace(
        r"\setmainfont{SimSun}", r"\setmainfont{Times New Roman}"
    )
    header = header.replace("__HEADER_LINE__", "")
    # 训练卷首页标题样式只给训练卷用；讲义与组卷 PDF 沿用原页眉。
    header = header.replace("\\thispagestyle{titlepage}\n", "")
    header = header.replace(
        r"\begin{document}",
        MACROS + TABLE_PROBE_MACROS + "\n" + footer + "\n" + r"\begin{document}",
    )
    return (
        header
        + "\n"
        + ("\n".join(layout.probes) if probes else "")
        + "\n"
        + "\n".join(body)
        + lr._FOOTER
    )


def export_question_paper_pdf(
    db_path: str | Path,
    question_ids: list[int],
    output_dir: str | Path,
    *,
    title: str,
    include_answer: bool = False,
    grouped_by_type: bool = False,
    header_text: str | None = None,
    sections: list[SectionSpec] | None = None,
    include_answer_space: bool = True,
    include_choice_answer_table: bool = True,
    answer_space_cap: int | None = None,
    include_student_fields: bool = True,
    question_notes: Mapping[int, str] | None = None,
    compiler: TectonicCompiler | None = None,
    check_cancelled=None,
    strip_answer_echo: bool = False,
    prepared_questions: list[dict] | None = None,
    prepared_metadata: Mapping[int, PublishedMathMetadata] | None = None,
) -> Path:
    engine = compiler or TectonicCompiler()
    if not engine.available:
        raise LatexRenderError("本机缺少 PDF 排版引擎，请选择 Word 导出")
    questions = prepared_questions if prepared_questions is not None else QuestionBankReadService(Path(db_path)).get_questions_for_export(question_ids)
    if not questions or len(questions) != len(question_ids):
        raise ValueError("题目为空或已不可用，请重新核对草稿")
    data_root = data_root_for_database(db_path)
    prepared = {}
    for question in questions:
        metadata = prepared_metadata[int(question['id'])] if prepared_metadata is not None else published_math_metadata(
            int(question["id"]),
            data_root=data_root,
            question_text=str(question.get("question_text") or ""),
            answer_text=str(question.get("answer_text") or ""),
            source_file=question.get("source_file") if include_answer else None,
            question_number=str(question.get("question_number") or ""),
        )
        prepared[int(question["id"])] = (
            _blocks(question, metadata, "question_blocks", data_root),
            _blocks(question, metadata, "answer_blocks", data_root, strip_echo=strip_answer_echo)
            if include_answer
            else [],
        )
    groups = _groups(questions, grouped_by_type, sections)
    output_root = Path(output_dir).resolve()
    output_root.mkdir(parents=True, exist_ok=True)
    destination = output_root / ((_safe_filename(title) or "question_paper") + ".pdf")
    choices = {}
    footer = ""
    from contextlib import ExitStack as _StorageExitStack
    from pathlib import Path as _StoragePath
    from backend.files.storage_ledger import track_storage_files
    with _StorageExitStack() as _storage_lifecycle_358:
        with tempfile.TemporaryDirectory(dir=output_root, prefix=".latex-") as temporary:
            _storage_lifecycle_358.enter_context(track_storage_files(_StoragePath(temporary)))
            work = Path(temporary)

            def compile_once(cap: int | None) -> Path:
                nonlocal choices, footer
                for attempt in range(4):
                    if check_cancelled:
                        check_cancelled()
                    try:
                        source = _render_source(
                            groups,
                            prepared,
                            data_root=data_root,
                            title=title.strip() or _default_title(),
                            header_text=header_text,
                            include_answer=include_answer,
                            include_answer_space=include_answer_space,
                            include_choice_answer_table=include_choice_answer_table,
                            answer_space_cap=cap,
                            question_notes=question_notes,
                            include_student_fields=include_student_fields,
                            choices=choices,
                            footer=footer,
                            probes=attempt == 0,
                        )
                    except (
                        LatexRenderError,
                        ET.ParseError,
                        ValueError,
                        TypeError,
                        KeyError,
                        OSError,
                    ) as exc:
                        if isinstance(exc, LatexRenderError) and "题库编号" in str(exc):
                            raise
                        raise LatexRenderError(
                            "题目内容暂不支持 PDF，请检查题目或选择 Word 导出"
                        ) from None
                    try:
                        engine.compile(
                            source,
                            work / "paper.pdf",
                            auxiliary_directory=work,
                            offline=True,
                            validate_layout=attempt > 0,
                            measure_only=attempt == 0,
                        )
                    except (
                        RuntimeError,
                        OSError,
                        subprocess.SubprocessError,
                        UnicodeError,
                    ):
                        # Compiler logs may contain question text and real asset paths.
                        raise LatexRenderError(
                            "PDF 编译失败，请检查本机排版环境或选择 Word 导出"
                        ) from None
                    if check_cancelled:
                        check_cancelled()
                    try:
                        next_choices = (
                            table_choices(
                                (work / "paper.measures").read_text(encoding="utf-8")
                            )
                            if attempt == 0 and r"\LayoutTableProbe{" in source
                            else choices
                        )
                        next_footer = continuation_footer(
                            (work / "paper.positions").read_text(encoding="utf-8")
                        )
                    except (OSError, ValueError, KeyError):
                        raise LatexRenderError("PDF 分页测量失败，请选择 Word 导出") from None
                    if attempt > 0 and next_choices == choices and next_footer == footer:
                        produced = work / f"paper-cap{cap}.pdf"
                        from backend.files.storage_ledger import track_storage_files
                        with track_storage_files(produced):
                            shutil.copyfile(work / "paper.pdf", produced)
                        return produced
                    choices, footer = next_choices, next_footer
                raise LatexRenderError("PDF 分页未稳定，请选择 Word 导出")

            best = compile_once(answer_space_cap)
            if (
                answer_space_cap is not None
                and not include_answer
                and lone_tail_question(best, len(question_ids))
            ):
                for cap in (5, 4):
                    candidate = compile_once(cap)
                    import fitz as _fitz

                    with _fitz.open(best) as before, _fitz.open(candidate) as after:
                        fewer = after.page_count < before.page_count
                    if fewer or not lone_tail_question(candidate, len(question_ids)):
                        best = candidate
                        break
            from backend.files.storage_ledger import track_storage_files
            with track_storage_files(destination):
                shutil.copyfile(best, destination)
            return destination


def export_question_paper_pdf_batch(db_path, papers: list[dict], output_dir, *, compiler=None, check_cancelled=None) -> list[Path]:
    """Compile independent papers together; split only at measured page boundaries."""
    import fitz
    from backend.files.storage_ledger import track_storage_files

    if not papers:
        return []
    engine = compiler or TectonicCompiler()
    if not engine.available:
        raise LatexRenderError('本机缺少 PDF 排版引擎，请选择 Word 导出')
    data_root = data_root_for_database(db_path)
    contents, prepared_variants = [], {}
    for paper in papers:
        questions = paper['prepared_questions']
        prepared = {}
        for question in questions:
            qid = int(question['id'])
            metadata = paper['prepared_metadata'][qid]
            key = qid, id(metadata), bool(paper.get('include_answer')), bool(paper.get('strip_answer_echo'))
            if key not in prepared_variants:
                prepared_variants[key] = (_blocks(question, metadata, 'question_blocks', data_root),
                    _blocks(question, metadata, 'answer_blocks', data_root,
                            strip_echo=paper.get('strip_answer_echo', False)) if paper.get('include_answer') else [])
            prepared[qid] = prepared_variants[key]
        contents.append((_groups(questions, False, paper.get('sections')), prepared))
    root = Path(output_dir).resolve()
    root.mkdir(parents=True, exist_ok=True)
    # Convert each table-free rich variant once; numbering belongs to its paper.
    # Real tables keep their paper-local measurements and continuation labels.
    entry_templates = {}
    template_layout = PaperLatexLayout()
    for question_blocks, answer_blocks in prepared_variants.values():
        for mode, blocks in (('question', question_blocks), ('answer', answer_blocks)):
            if any(lr._local_name(ET.fromstring(str(block['xml'])).tag) == 'tbl'
                   for block in blocks if block.get('xml')):
                continue
            template_layout.mode = mode
            entry_templates[id(blocks), mode] = template_layout.question_entries(
                blocks, data_root=data_root, number=r'\LayoutNumber')
    total_questions = sum(len(paper['prepared_questions']) for paper in papers)
    worker_count = min(2, len(papers), max(1, (os.cpu_count() or 1) // 2),
                       max(1, (total_questions + 749) // 750))
    parts, assigned = [[]], 0
    for index, paper in enumerate(papers):
        if parts[-1] and len(parts) < worker_count and assigned >= total_questions * len(parts) / worker_count:
            parts.append([])
        parts[-1].append(index)
        assigned += len(paper['prepared_questions'])
    with tempfile.TemporaryDirectory(dir=root, prefix='.pdf-batch-') as temporary:
        work_root = Path(temporary)
        with track_storage_files(work_root):
            render_lock = Lock()

            def compile_part(indexes):
                part_papers = [papers[index] for index in indexes]
                part_contents = [contents[index] for index in indexes]
                work = work_root / str(indexes[0])
                work.mkdir()
                choices = [{} for _ in part_papers]
                footers = ['' for _ in part_papers]
                boundaries = []
                for attempt in range(4):
                    if check_cancelled:
                        check_cancelled()
                    with render_lock:
                        bodies, preamble = [], ''
                        for index, (paper, (groups, prepared)) in enumerate(zip(part_papers, part_contents)):
                            source = _render_source(groups, prepared, data_root=data_root, title=paper['title'],
                                header_text=paper.get('header_text'), include_answer=paper.get('include_answer', False),
                                include_answer_space=paper.get('include_answer_space', True),
                                include_student_fields=paper.get('include_student_fields', False),
                                answer_space_cap=paper.get('answer_space_cap'),
                                include_choice_answer_table=False, question_notes=paper.get('question_notes'),
                                choices=choices[index], footer='', probes=attempt == 0, entry_templates=entry_templates)
                            preamble, _, body = source.partition(r'\begin{document}')
                            body = body.rsplit(r'\end{document}', 1)[0]
                            bodies.append(r'\clearpage\setcounter{page}{1}\begingroup' + '\n'
                                + rf'\immediate\write\LayoutPositions{{S|{index}|\the\ExportAbsolutePage}}' + '\n'
                                + rf'\immediate\write\LayoutMeasures{{S|{index}}}' + '\n'
                                + footers[index] + '\n' + body + r'\clearpage\endgroup' + '\n')
                        source = preamble + r'''
\newcount\ExportAbsolutePage
\ExportAbsolutePage=0
\AddToHook{shipout/after}{\global\advance\ExportAbsolutePage by1}
\begin{document}
''' + ''.join(bodies) + rf'\immediate\write\LayoutPositions{{S|{len(part_papers)}|\the\ExportAbsolutePage}}' + '\n' + lr._FOOTER
                    try:
                        engine.compile(source, work / 'paper.pdf', auxiliary_directory=work,
                                       offline=True, validate_layout=attempt > 0, measure_only=attempt == 0)
                    except (RuntimeError, OSError, subprocess.SubprocessError, UnicodeError):
                        raise LatexRenderError('PDF 批量排版失败，请核对题目或选择 Word 导出') from None
                    if check_cancelled:
                        check_cancelled()
                    position_groups = [[] for _ in part_papers]
                    boundaries = []
                    active = 0
                    for line in (work / 'paper.positions').read_text(encoding='utf-8').splitlines():
                        if line.startswith('S|'):
                            _, index, page = line.split('|')
                            active = int(index)
                            if active != len(boundaries):
                                raise LatexRenderError('PDF 学生分页边界不完整')
                            boundaries.append(int(page))
                        elif active < len(part_papers) and line:
                            position_groups[active].append(line)
                    next_footers = [continuation_footer('\n'.join(lines)) for lines in position_groups]
                    next_choices = choices
                    if attempt == 0:
                        measurements = [[] for _ in part_papers]
                        active = 0
                        for line in (work / 'paper.measures').read_text(encoding='utf-8').splitlines():
                            if line.startswith('S|'):
                                active = int(line.split('|')[1])
                            elif line:
                                measurements[active].append(line)
                        next_choices = [table_choices('\n'.join(lines)) for lines in measurements]
                    if attempt > 0 and next_choices == choices and next_footers == footers:
                        break
                    choices, footers = next_choices, next_footers
                else:
                    raise LatexRenderError('PDF 批量分页未稳定，请选择 Word 导出')
                return work, part_papers, boundaries

            # Only the external TeX engines run concurrently. Rich conversion is
            # serialized, and PyMuPDF splitting stays in this calling thread.
            files = []
            with ThreadPoolExecutor(max_workers=len(parts), thread_name_prefix='pdf-compile') as pool:
                futures = [pool.submit(compile_part, indexes) for indexes in parts]
                for future in futures:
                    work, part_papers, boundaries = future.result()
                    with fitz.open(work / 'paper.pdf') as reader:
                        if (len(boundaries) != len(part_papers) + 1 or boundaries[0] != 0
                                or boundaries[-1] != reader.page_count or any(a >= b for a, b in zip(boundaries, boundaries[1:]))):
                            raise LatexRenderError('PDF 学生分页范围不完整，未发布下载文件')
                        for index, paper in enumerate(part_papers):
                            if check_cancelled:
                                check_cancelled()
                            target = Path(paper['output_dir']) / ((_safe_filename(paper['title']) or 'question_paper') + '.pdf')
                            target.parent.mkdir(parents=True, exist_ok=True)
                            with fitz.open() as writer:
                                writer.insert_pdf(reader, from_page=boundaries[index], to_page=boundaries[index + 1] - 1)
                                with track_storage_files(target):
                                    writer.save(target, garbage=3, deflate=True)
                            files.append(target)
            return files



__all__ = ["export_question_paper_pdf", "export_question_paper_pdf_batch"]
