from __future__ import annotations

import math
import re
import sqlite3
from dataclasses import asdict
from pathlib import Path

from backend.repositories.access import GradingRepositoryAccess
from backend.students.exam_evidence import student_exam_evidence
from question_bank.services.question_read_service import QuestionBankReadService
from question_bank.taxonomy.curriculum_catalog import curriculum_volume
from question_bank.document_pipeline.legacy_exports import data_root_for_database
from question_bank.services.knowledge_order import (
    OrderEntry, knowledge_sections, parsed_difficulty, question_primary_skills,
    section_placements, skill_placements, target_label,
)
from backend.question_id_contract import question_id_coordinates


def _question_order(question_id: str) -> tuple:
    coordinates = question_id_coordinates(question_id)
    return (coordinates[0], coordinates[1] or 0, question_id) if coordinates else (10**9, 0, question_id)


def _parent_id(question_id: str) -> str:
    coordinates = question_id_coordinates(question_id)
    return f"Q{coordinates[0]}" if coordinates else question_id


def _outcome(row: dict) -> str:
    if row.get('diagnosis_source') == 'import_diagnosis' and row.get('teacher_final_revision') is None:
        if not row.get('import_diagnosis_usable'):
            return 'unknown'
        value = row.get('diagnosis_is_wrong')
        if value is True:
            return 'wrong'
        points = (row.get('import_diagnosis') or {}).get('points', [])
        return 'achieved' if value is False and points and all(point.get('state') == 'met' for point in points) else 'unknown'
    awarded, maximum = row.get('score_awarded'), row.get('max_score')
    if awarded is None or maximum is None or not math.isfinite(float(awarded)) or not math.isfinite(float(maximum)) or float(maximum) <= 0:
        return 'unknown'
    return 'wrong' if float(awarded) < float(maximum) else 'correct'


def _select_representative_tasks(book, task_parts, questions, placements, filtered_items):
    """Keep one recent task per known operation and nearby difficulty level."""
    def priority(qid):
        latest = max(str(source.get('exam_created_at') or '') for source in book['sources'][qid])
        form = int('填空' in str(questions[qid].get('question_type') or ''))
        return latest, form, qid

    representatives = {}
    removed = 0
    for qid in sorted(list(book['sources']), key=priority, reverse=True):
        placement = placements.get(qid)
        target = placement.skill_key if placement else None
        labels = book['part_labels'].get(qid, {})
        independent = all(row.get('independent_calculation') for rows in task_parts.get(qid, {}).values() for row in rows)
        if not target or len(labels) > 1 and not independent:
            continue
        selected = book['selected_parts'].get(qid)
        if selected is None:
            continue
        for pid in sorted(list(selected)):
            rows = task_parts.get(qid, {}).get(pid, [])
            if not rows or not rows[0].get('task_key'):
                continue
            if any(row.get('task_key') != rows[0]['task_key'] or row.get('difficulty') is None for row in rows):
                continue
            mode = rows[0].get('response_mode')
            if mode is None or any(row.get('response_mode') != mode for row in rows):
                continue
            difficulty = max(float(row['difficulty']) for row in rows)
            key = target, rows[0]['task_key'], mode
            peers = representatives.setdefault(key, [])
            matched = next((peer for peer in peers if abs(peer[2] - difficulty) <= 1), None)
            if matched is None:
                peers.append((qid, pid, difficulty))
                continue
            kept_qid, kept_pid, _ = matched
            retained = book['sources'][kept_qid][-1]
            kept_label = book['part_labels'][kept_qid].get(kept_pid) or '整题'
            filtered_items.append(dict(student_id=book['student']['id'], student_name=book['student']['name'],
                bank_question_id=qid, part_id=pid, part_label=labels.get(pid) or '整题',
                reason=f"同类任务已保留代表题：{retained['session_name']} {retained['question_label']} {kept_label}",
                source_label='、'.join(source['session_name'] + ' ' + source['question_label'] for source in book['sources'][qid])))
            selected.remove(pid)
            removed += 1
        if not selected:
            del book['sources'][qid]
    return removed


def build_wrong_question_books(
    db: GradingRepositoryAccess,
    question_bank_db_path: Path,
    student_ids: list[int],
    curriculum_volume_id: str,
    session_ids: list[int] | None = None,
    scope_keys=(),
    *, for_export: bool = False,
    filter_current_needs: bool = True,
) -> dict:
    volume = curriculum_volume(volume_id=curriculum_volume_id)
    if volume is None:
        raise ValueError("请先选择有效的教学学期")
    requested = set(student_ids)
    students = [row for row in db.students.list_students() if int(row["id"]) in requested]
    if not requested or len(students) != len(requested):
        raise ValueError("所选学生不存在，请刷新学生名单")
    rows = student_exam_evidence(db, question_bank_db_path, sorted(requested), curriculum_volume_id)
    session_map = {}
    for row in rows:
        sid = int(row["session_id"])
        session_map[sid] = dict(session_id=sid, session_name=row["session_name"],
                                exam_created_at=row.get("exam_created_at"))
    sessions = sorted(session_map.values(), key=lambda row: (row["exam_created_at"] or "", row["session_id"]))
    selected = set(session_map) if session_ids is None else set(session_ids)
    if not selected.issubset(session_map):
        raise ValueError("所选考试不属于当前学期的学生成绩范围，请刷新考试列表")
    rows.sort(key=lambda row: (row.get("exam_created_at") or "", int(row["session_id"]),
                               _question_order(str(row["question_id"])), int(row["detail_id"])))
    bank_ids = sorted({int(row["bank_question_id"]) for row in rows if row.get("bank_question_id") is not None and _outcome(row) == 'wrong'})
    service = QuestionBankReadService(question_bank_db_path)
    read = service.get_questions_for_export if for_export else service.get_questions
    questions = {int(row["id"]): row for row in read(bank_ids)} if bank_ids and question_bank_db_path.exists() else {}
    placements, same_questions = {}, {}
    if questions:
        conn = sqlite3.connect(question_bank_db_path.resolve().as_uri() + '?mode=ro', uri=True)
        conn.row_factory = sqlite3.Row
        try:
            from question_bank.services.question_identity import same_question_ids
            same_questions = same_question_ids(conn, questions, data_root=data_root_for_database(question_bank_db_path),
                                               db_path=question_bank_db_path, printed_rows=questions)
            skills = question_primary_skills(conn, question_bank_db_path,
                                            data_root_for_database(question_bank_db_path), list(questions))
            located = skill_placements(conn, [key for key in skills.values() if key], curriculum_volume_id)
            fallback = section_placements(conn, [qid for qid in questions if not skills.get(qid)], curriculum_volume_id)
            placements = {qid: located.get(skills[qid]) if skills.get(qid) else fallback.get(qid) for qid in questions}
        finally:
            conn.close()
    books = {int(student["id"]): dict(student=student, sections=[], notes={}, sources={},
              missing_items=[], wrong_count=0, out_of_scope_count=0, part_results={}, wrong_parts={}, history_notes={}) for student in students}
    from integration.wrong_question_selection import read_summaries

    summaries = read_summaries(question_bank_db_path, curriculum_volume_id, student_ids) if filter_current_needs else {}
    decisions = {student_id: {} for student_id in books}
    filtered_items = []
    unchecked_questions = set()
    duplicate_count = 0
    similar_part_count = 0
    seen_source = set()
    seen_questions = {student_id: set() for student_id in books}
    counts = {sid: set() for sid in session_map}
    scope = set(scope_keys)
    for row in rows:
        student_id, session_id = int(row["student_id"]), int(row["session_id"])
        bank_id = row.get('bank_question_id')
        coordinates = question_id_coordinates(str(row['question_id']))
        outcome = _outcome(row)
        if session_id in selected and bank_id in questions and coordinates and coordinates[1] is not None:
            books[student_id]['part_results'].setdefault(bank_id, {}).setdefault(session_id, {})[coordinates[1]] = outcome
        if outcome != 'wrong':
            continue
        if session_id in selected and bank_id in questions:
            books[student_id]['wrong_parts'].setdefault(bank_id, set()).add(coordinates[1] if coordinates else None)
            decisions[student_id].setdefault(bank_id, []).append((row, summaries.get(student_id, {}).get(f"{session_id}:{row['question_id']}")))
        parent_id = _parent_id(str(row["question_id"]))
        source_key = student_id, session_id, parent_id
        if source_key in seen_source:
            continue
        seen_source.add(source_key)
        bank_id = row.get("bank_question_id")
        placement = placements.get(bank_id)
        in_scope = not scope or placement is not None and bool({placement.section_id, placement.chapter_id} & scope)
        if bank_id in questions and in_scope:
            counts[session_id].add((student_id, bank_id))
        if session_id not in selected:
            continue
        book = books[student_id]
        if bank_id not in questions:
            book["wrong_count"] += 1
            book["missing_items"].append(dict(student_id=student_id, student_name=book["student"]["name"],
                session_id=session_id, session_name=row["session_name"], question_id=parent_id))
            continue
        if bank_id not in seen_questions[student_id]:
            seen_questions[student_id].add(bank_id)
            book["wrong_count"] += 1
            if not in_scope:
                book["out_of_scope_count"] += 1
        if not in_scope:
            continue
        coordinates = question_id_coordinates(parent_id)
        label = f"第{coordinates[0]}题" if coordinates else parent_id
        book["sources"].setdefault(bank_id, []).append(dict(session_map[session_id], question_id=parent_id, question_label=label))
    empty_students = []
    for book in books.values():
        had_printable = bool(book['sources'])
        task_parts = {}
        book['selected_parts'], book['part_labels'], book['blocked_slices'] = {}, {}, set()
        for qid, references in decisions[book['student']['id']].items():
            if qid not in book['sources']:
                continue
            known = all(parts for _, parts in references)
            parts = [part for _, items in references for part in (items or [])]
            labels = {pid: label for part in parts for pid, label in part.get('all_labels', {}).items()}
            book['part_labels'][qid] = labels
            if any(part.get('all_labels') != labels for part in parts):
                known = False
                book['blocked_slices'].add(qid)
            if not filter_current_needs or not known:
                if filter_current_needs:
                    unchecked_questions.add((book['student']['id'], qid))
                continue
            kept = {part['part_id'] for part in parts if not part['learned'] and not part['too_hard'] and not part.get('local_only')}
            all_parts = {part['part_id'] for part in parts}
            if (kept and kept != all_parts and any(part.get('independent_calculation') for part in parts)
                    and not all(part.get('can_slice') for part in parts)):
                unchecked_questions.add((book['student']['id'], qid))
                continue
            # Repeated appearances of a part remain until every source supports
            # exclusion; an unresolved/newer failure keeps that part in print.
            book['selected_parts'][qid] = kept
            task_parts[qid] = {}
            for part in parts:
                task_parts[qid].setdefault(part['part_id'], []).append(part)
            for pid in sorted(all_parts - kept):
                matches = [part for part in parts if part['part_id'] == pid]
                reason = ('仅局部失误，无需整题重做' if all(part.get('local_only') for part in matches)
                          else '已经学会' if all(part['learned'] for part in matches) else '当前难度过高')
                filtered_items.append(dict(student_id=book['student']['id'], student_name=book['student']['name'],
                    bank_question_id=qid, part_id=pid, part_label=matches[0]['label'] or '整题', reason=reason,
                    source_label='、'.join(source['session_name'] + ' ' + source['question_label'] for source in book['sources'][qid])))
            if not kept:
                del book['sources'][qid]
        representatives = {}
        for qid in sorted(list(book['sources'])):
            # Different multipart contracts are not interchangeable. Exact
            # single-question identities can share one printed source entry.
            numbered = set(re.findall(r'[（(]([1-9]\d?)[）)]', str(questions[qid].get('question_text') or '')))
            if len(book['part_labels'].get(qid, {})) > 1 or {'1', '2'}.issubset(numbered):
                continue
            peers = set(same_questions.get(qid, (qid,))) & set(questions)
            representative = next((representatives[peer] for peer in peers if peer in representatives), qid)
            representatives[qid] = representative
            if representative != qid:
                book['sources'][representative].extend(book['sources'].pop(qid))
                for sid, results in book['part_results'].get(qid, {}).items():
                    book['part_results'].setdefault(representative, {}).setdefault(sid, {}).update(results)
                duplicate_count += 1
        if filter_current_needs:
            similar_part_count += _select_representative_tasks(book, task_parts, questions, placements, filtered_items)
        entries = [OrderEntry(qid, parsed_difficulty(questions[qid].get('difficulty')),
                             str(questions[qid].get('question_type') or ''),
                             str(questions[qid].get('question_text') or '')) for qid in book['sources']]
        book['sections'] = [asdict(section) for section in knowledge_sections(entries, placements)]
        for qid, sources in book['sources'].items():
            placement = placements.get(qid)
            skill_note = f"{target_label(placement.skill_key)}：{placement.skill_name} · " if placement and placement.skill_name else ''
            source_note = '、'.join(f"{source['session_name']} {source['question_label']}" for source in sources)
            book['notes'][qid] = f"{skill_note}来源：{source_note}"
            labels = {'correct': '已得满分', 'achieved': '诊断达成', 'wrong': '失分', 'unknown': '结果未知'}
            history = []
            for source in sources:
                results = book['part_results'].get(qid, {}).get(source['session_id'], {})
                if results:
                    groups = {status: [str(number) for number, value in sorted(results.items()) if value == status]
                              for status in ('wrong', 'correct', 'achieved', 'unknown')}
                    summary = '；'.join(labels[status] + '（' + '、'.join(numbers) + '）' for status, numbers in groups.items() if numbers)
                    history.append((source['session_name'] + '：' if len(sources) > 1 else '') + '原阅卷：' + summary)
            book['history_notes'][qid] = '；'.join(history)
        if not entries:
            reason = ('没有错题' if not book['wrong_count'] else '当前可用错题均已学会或难度过高' if had_printable
                      else '错题均不在所选章节' if book['out_of_scope_count']
                      else '错题均缺少题库原题')
            empty_students.append(dict(student_id=book['student']['id'], student_name=book['student']['name'], reason=reason))
    result = {
        "students": students, "sessions": sessions,
        "session_ids": [row["session_id"] for row in sessions if row["session_id"] in selected],
        "semester_label": str(volume.get("label") or volume.get("title") or f"{volume['grade']} {volume['semester']}"),
        "books": list(books.values()),
        "question_count": sum(len(book['sources']) for book in books.values()),
        "missing_items": [item for book in books.values() for item in book['missing_items']],
        "session_wrong_counts": {str(sid): len(items) for sid, items in counts.items()},
        "out_of_scope_count": sum(book['out_of_scope_count'] for book in books.values()),
        "empty_students": empty_students,
        "filter_current_needs": filter_current_needs,
        "filtered_items": filtered_items,
        "learned_part_count": sum(item['reason'] == '已经学会' for item in filtered_items),
        "too_hard_part_count": sum(item['reason'] == '当前难度过高' for item in filtered_items),
        "filter_pending": filter_current_needs and any(sid not in summaries for sid in requested),
        "unchecked_question_count": len(unchecked_questions),
        "duplicate_question_count": duplicate_count,
        "similar_part_count": similar_part_count,
    }
    if for_export:
        result['export_questions'] = questions
    return result
