from __future__ import annotations

import os
import gc
import re
import tempfile
from datetime import datetime
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

from backend.jobs.manager import JobCancellationRequested, JobContext
from backend.repositories.grading_database import open_grading_repositories
from backend.students.wrong_question_book import build_wrong_question_books
from backend.students.wrong_question_parts import (
    _label_path, normalize_print_content, select_question_parts,
)
from question_bank.document_pipeline.legacy_exports import data_root_for_database, published_math_metadata
from question_bank.exporters.export_config import ExportConfig
from question_bank.exporters.paper_docx_exporter import export_question_paper_docx
from question_bank.exporters.paper_pdf_exporter import export_question_paper_pdf, export_question_paper_pdf_batch
from question_bank.services.assembly_basket_state import SectionSpec


def _filename_part(value: str) -> str:
    return re.sub(r'[<>:"/\\|?*\x00-\x1f]', '_', value).strip(' .') or '未命名'


def prepare_book_question(book, qid, questions, metadata, variants):
    """Reuse one print variant for every student who needs the same small parts."""
    question = questions[qid]
    labels = book.get('part_labels', {}).get(qid) or question.get('_print_labels') or {}
    selected = book.get('selected_parts', {}).get(qid)
    if qid in book.get('blocked_slices', set()):
        labels = {}
    if selected is None and labels:
        wrong = book['wrong_parts'].get(qid, set())
        instruction = str(question.get('question_text') or '').split('\n', 1)[0]
        if wrong and None not in wrong and re.match(r'^\s*(?:计算|化简|求值|解方程|解不等式)', instruction):
            mapped = {pid for pid, label in labels.items() if _label_path(label)[1].isdigit()
                      and int(_label_path(label)[1]) in wrong}
            if len(mapped) == len(wrong):
                selected = mapped
    key = qid, tuple(sorted(selected)) if selected is not None else None, tuple(sorted(labels.items()))
    if key not in variants:
        prepared, rich, partial = select_question_parts(question, metadata[qid], selected or set(labels), labels)
        actual = selected if prepared.get('_selected_part_count') is not None else None
        actual = (None if actual is None else set(actual) if prepared.get('_retained_context')
                  else set(actual) | set(prepared.get('_reference_part_ids', [])))
        tasks = [part for part in question.get('_print_parts', [])
                 if actual is None or part['part_id'] in actual]
        if tasks:
            modes = {part.get('response_mode') for part in tasks}
            process_points = sum(len(part.get('evidence_points', [])) for part in tasks
                                 if part.get('response_mode') == 'process_required')
            lines = 0 if modes == {'exact_objective'} else min(8, max(2, len(tasks), (process_points + 1) // 2))
            prepared = dict(prepared, _answer_space_lines=lines)
        variants[key] = prepared, rich, partial
    return variants[key]


def prepare_book_materials(db_path, questions, metadata=None):
    from question_bank.solution_evidence.part_assessments import load_profiles

    data_root = data_root_for_database(db_path)
    metadata = metadata if metadata is not None else {
        qid: published_math_metadata(qid, data_root=data_root,
            question_text=str(question.get('question_text') or ''), answer_text=str(question.get('answer_text') or ''))
        for qid, question in questions.items()}
    profiles = load_profiles(db_path, list(questions))
    for qid in questions:
        questions[qid], metadata[qid] = normalize_print_content(questions[qid], metadata[qid], data_root=data_root)
        parts = profiles.get(qid, {}).get('evidence', {}).get('parts', [])
        questions[qid]['_print_labels'] = {part['part_id']: part.get('label') or '' for part in parts}
        questions[qid]['_print_parts'] = parts
    return metadata


def prepare_book_note(book, qid, question, partial, *, include_source_label=True):
    note = book['notes'][qid]
    if not include_source_label:
        note = note.split(' · 来源：', 1)[0] if note.startswith(('题型：', '知识点：', '技能：')) else ''
    selected = book['selected_parts'].get(qid)
    labels = book['part_labels'].get(qid) or question.get('_print_labels') or {}
    required = []
    for pid, label in labels.items():
        if selected is not None and len(selected) < len(labels) and pid in selected:
            stage, major, minor = _label_path(label)
            compact = stage + (f'（{major}）' if major else '') + minor
            if compact and compact not in required:
                required.append(compact)
    suffix = '本次练' + '、'.join(required) if required else ''
    if question.get('_retained_context') and question.get('_reference_part_ids'):
        suffix += '；其余小问供参考'
    elif question.get('_reference_part_ids'):
        suffix += '；保留前问条件'
    elif partial and not suffix:
        suffix = '本次练所列小问'
    return ' · '.join(filter(None, (note, suffix.lstrip('；'), book['history_notes'].get(qid, ''))))


def run_wrong_question_export(
    *, context: JobContext, db_path: Path, question_bank_db_path: Path,
    reports_dir: Path, docx_exporter=export_question_paper_docx, pdf_exporter=export_question_paper_pdf,
) -> dict:
    context.raise_if_cancelled()
    context.report(0.02, "wrong_question_export", "正在读取错题")
    db = open_grading_repositories(db_path)
    try:
        plan = build_wrong_question_books(
            db, question_bank_db_path, context.payload["student_ids"],
            context.payload["curriculum_volume_id"], context.payload["session_ids"],
            context.payload.get("scope_keys", ()), for_export=True,
            filter_current_needs=context.payload.get('filter_current_needs', False),
        )
    finally:
        db.close()
    selected = set(plan["session_ids"])
    exam_range = "、".join(item["session_name"] for item in plan["sessions"] if item["session_id"] in selected)
    format_name = context.payload.get('format', 'docx')
    if format_name not in {'pdf', 'docx'}:
        raise ValueError('请选择 PDF 或 Word 格式')
    format_label = 'PDF' if format_name == 'pdf' else 'Word'
    required = {qid for book in plan['books'] for section in book['sections'] for qid in section['question_ids']}
    questions = {qid: plan['export_questions'][qid] for qid in required}
    metadata = prepare_book_materials(question_bank_db_path, questions)
    variants = {}
    class_folders = {}
    for name in sorted({str(student.get('class_name') or '未分班') for student in plan['students']}):
        folder = _filename_part(name)
        while folder in class_folders.values():
            folder += '_'
        class_folders[name] = folder
    output_root = Path(reports_dir) / "wrong_question_books"
    output_root.mkdir(parents=True, exist_ok=True)
    result = dict(generated_students=[], empty_students=plan['empty_students'], failed_students=[],
                  missing_items=plan["missing_items"], out_of_scope_count=plan['out_of_scope_count'], question_count=0,
                  format=format_name, partial_question_count=0)
    result.update({key: plan[key] for key in ('filtered_items', 'learned_part_count', 'too_hard_part_count',
                                             'unchecked_question_count', 'filter_pending', 'duplicate_question_count', 'similar_part_count')})
    from contextlib import ExitStack as _StorageExitStack
    from pathlib import Path as _StoragePath
    from backend.files.storage_ledger import track_storage_files
    with _StorageExitStack() as _storage_lifecycle_43:
        with tempfile.TemporaryDirectory(dir=output_root, prefix=f".job-{context.job_id}-") as staging:
            _storage_lifecycle_43.enter_context(track_storage_files(_StoragePath(staging)))
            staging_root = Path(staging)
            files = []
            pending_pdf = []
            def finish_file(file, student, question_ids, partial_count):
                student_root = staging_root / str(student['id'])
                file = Path(file)
                file.resolve(strict=True).relative_to(student_root.resolve())
                if file.suffix.lower() != f'.{format_name}':
                    raise ValueError('排版器未生成所选格式')
                filename = f"{_filename_part(student['student_code'])}_{_filename_part(student['name'])}_错题本.{format_name}"
                target = student_root / filename
                if file != target:
                    with track_storage_files(file, target):
                        os.replace(file, target)
                files.append((target, class_folders[str(student.get('class_name') or '未分班')]))
                result['generated_students'].append(dict(student_id=student['id'], student_name=student['name'], question_count=len(question_ids)))
                result['question_count'] += len(question_ids)
                result['partial_question_count'] += partial_count
            for index, book in enumerate(plan["books"]):
                context.raise_if_cancelled()
                student = book["student"]
                student_result = {"student_id": student["id"], "student_name": student["name"]}
                question_ids = [qid for section in book["sections"] for qid in section["question_ids"]]
                if not question_ids:
                    pass
                else:
                    student_root = staging_root / str(student["id"])
                    student_root.mkdir()
                    try:
                        prepared_questions, prepared_metadata, notes = [], {}, {}
                        partial_count = 0
                        for qid in question_ids:
                            question, math_metadata, partial = prepare_book_question(book, qid, questions, metadata, variants)
                            prepared_questions.append(question)
                            prepared_metadata[qid] = math_metadata
                            partial_count += int(partial)
                            notes[qid] = prepare_book_note(book, qid, question, partial,
                                include_source_label=context.payload.get('include_source_label', True))
                        options = dict(title=f"{student['name']} 错题本", include_answer=True,
                            sections=[SectionSpec(title=section["title"], question_ids=section["question_ids"]) for section in book["sections"]],
                            include_answer_space=context.payload.get('include_answer_space', True), include_student_fields=False,
                            include_choice_answer_table=False, question_notes=notes,
                            strip_answer_echo=True,
                            prepared_questions=prepared_questions, prepared_metadata=prepared_metadata)
                        if format_name == 'docx':
                            options.update(config=ExportConfig(answer_key_position='end'),
                                page_header_text=f"{plan['semester_label']} · 考试范围：{exam_range}")
                            file = Path(docx_exporter(question_bank_db_path, question_ids, student_root, **options))
                        else:
                            options.update(header_text=f"{plan['semester_label']} · 考试范围：{exam_range}", check_cancelled=context.raise_if_cancelled)
                            pending_pdf.append(dict(options=options, student=student, question_ids=question_ids,
                                                    partial_count=partial_count, output_dir=student_root))
                        if format_name == 'docx':
                            finish_file(file, student, question_ids, partial_count)
                    except JobCancellationRequested:
                        raise
                    except Exception as exc:
                        result["failed_students"].append(dict(student_result, reason=f'{format_label} 生成失败：{exc}'))
                fraction = (index + 1) / len(plan['books'])
                context.report(0.05 + (0.1 if format_name == 'pdf' else 0.85) * fraction, 'wrong_question_export',
                    f"{'已准备' if format_name == 'pdf' else '已处理'} {index + 1}/{len(plan['books'])} 名学生")
                if format_name == 'docx' and (index + 1) % 8 == 0:
                    gc.collect()
            batches, batch, batch_questions = [], [], 0
            for item in pending_pdf:
                size = len(item['question_ids'])
                if batch and batch_questions + size > 3000:
                    batches.append(batch)
                    batch, batch_questions = [], 0
                batch.append(item)
                batch_questions += size
            if batch:
                batches.append(batch)
            start = 0
            for batch in batches:
                context.raise_if_cancelled()
                context.report(0.15 + 0.75 * start / len(pending_pdf), 'wrong_question_export',
                               f'正在排版 PDF {start + 1}–{start + len(batch)}/{len(pending_pdf)} 份')
                try:
                    papers = [dict(item['options'], output_dir=item['output_dir']) for item in batch]
                    produced = export_question_paper_pdf_batch(question_bank_db_path, papers, staging_root,
                                                               check_cancelled=context.raise_if_cancelled)
                except JobCancellationRequested:
                    raise
                except Exception:
                    # A bad question only fails the students who actually include it.
                    produced = []
                    for item in batch:
                        context.raise_if_cancelled()
                        try:
                            produced.append(pdf_exporter(question_bank_db_path, item['question_ids'], item['output_dir'], **item['options']))
                        except JobCancellationRequested:
                            raise
                        except Exception as exc:
                            result['failed_students'].append(dict(student_id=item['student']['id'], student_name=item['student']['name'], reason=f'PDF 生成失败：{exc}'))
                            produced.append(None)
                for item, file in zip(batch, produced):
                    if file is not None:
                        finish_file(file, item['student'], item['question_ids'], item['partial_count'])
                context.report(0.15 + 0.75 * (start + len(batch)) / len(pending_pdf), 'wrong_question_export',
                               f'已处理 {start + len(batch)}/{len(pending_pdf)} 份 PDF')
                start += len(batch)
                gc.collect()
            if not files:
                result['outcome'] = 'failed' if result['failed_students'] else 'complete'
                return result
            if len(plan["students"]) == 1:
                staged = files[0][0]
                filename = staged.name
            else:
                classes = {student.get("class_name") for student in plan["students"] if student.get("class_name")}
                class_name = next(iter(classes)) if len(classes) == 1 else "所选学生"
                filename = f"{_filename_part(class_name)}_{datetime.now():%Y-%m-%d}_错题本.zip"
                staged = staging_root / filename
                with ZipFile(staged, "w", ZIP_DEFLATED) as archive:
                    used_names = set()
                    for file, folder in files:
                        entry = f'{folder}/{file.name}'
                        if entry in used_names:
                            entry = f'{folder}/{file.stem}_{file.parent.name}.{format_name}'
                        used_names.add(entry)
                        archive.write(file, entry)
            context.raise_if_cancelled()
            published_root = output_root / f"job-{context.job_id}"
            published_root.mkdir(exist_ok=True)
            published = published_root / filename
            from backend.files.storage_ledger import track_storage_files
            with track_storage_files(staged, published):
                os.replace(staged, published)
            result.update(file_path=str(published), filename=filename,
                          outcome='partial' if result['failed_students'] else 'complete')
    return result
