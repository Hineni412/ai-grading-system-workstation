"""Translate saved selections into the same print inputs as the live basket."""
from __future__ import annotations

from pathlib import Path

from question_bank.document_pipeline.legacy_exports import data_root_for_database, published_math_metadata
from question_bank.services.question_read_service import QuestionBankReadService

from .print_layout import PrintDraft
from .print_settings import PaperPrintLayout


def job_paper(db_path, *, title, question_ids=None, prepared_questions=None, prepared_metadata=None,
              grouped_by_type=False, sections=None, print_layout=None, include_answer=False,
              include_answer_space=True, answer_space_cap=None, include_student_fields=True,
              include_choice_answer_table=False, question_notes=None, header_text=None, page_header_text=None,
              strip_answer_echo=True):
    """Use supplied partial questions/answers verbatim. They may differ for each student."""
    ids = list(question_ids) if question_ids is not None else [q["id"] for q in prepared_questions or ()]
    if prepared_questions is None:
        prepared_questions = QuestionBankReadService(Path(db_path)).get_questions_for_export(ids)
    by_id = {int(q["id"]): q for q in prepared_questions if q}
    if not ids or len(by_id) != len(ids) or set(ids) != by_id.keys():
        raise ValueError("题目为空或已不可用，请重新核对草稿")
    root = data_root_for_database(db_path)
    draft = PrintDraft(title, header_text or "",
                       "sections" if sections else "grouped_by_type" if grouped_by_type else "sequential",
                       sections or ())
    spec = PaperPrintLayout.model_validate(print_layout or {}).model_dump()
    if not include_student_fields:
        spec["fields"] = ""
    spec.update(answer_key=include_answer, answer_space_cap=answer_space_cap if include_answer_space else 0,
                page_header=page_header_text, choice_table=include_answer_space and include_choice_answer_table)
    questions = []
    for qid in ids:
        q = by_id[qid]
        metadata = prepared_metadata[qid] if prepared_metadata is not None else published_math_metadata(
            qid, data_root=root, question_text=str(q.get("question_text") or ""),
            answer_text=str(q.get("answer_text") or ""), source_file=q.get("source_file") if include_answer else None,
            question_number=str(q.get("question_number") or ""))
        questions.append(dict(q, _metadata=metadata, _note=(question_notes or {}).get(qid),
                              _answer_key=include_answer, _strip_echo=strip_answer_echo))
    return draft, spec, questions


def choice_rows(group, spec):
    if spec.get("choice_table"):
        numbers = [str(i) for i, q in group if q["kind"] == "选择题"]
        for start in range(0, len(numbers), 10):
            yield numbers[start:start + 10]
