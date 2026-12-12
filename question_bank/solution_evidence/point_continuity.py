"""Resolve saved point decisions against current evidence without changing the source records."""
from __future__ import annotations

from collections import Counter, defaultdict
import json

from question_bank.canonical_hash import canonical_hash
from question_bank.stored_json import load_stored_json


def _point_keys(part):
    """Compare the work, including dependencies, independently of IDs, marks and grading notes."""
    keys = {}
    for point in part.get('evidence_points', ()):
        pid = point['evidence_point_id']
        dependencies = point.get('depends_on', ())
        # A missing or ambiguous prerequisite cannot prove equivalent work.
        if not point.get('target') or any(dep not in keys for dep in dependencies):
            continue
        keys[pid] = canonical_hash([
            part.get('response_mode'), part.get('proof_obligations', []),
            part.get('visual_requirements', []), part.get('allow_alternative_methods'),
            point['target'], point.get('observable_evidence'), point.get('answer_anchor'),
            point.get('justification'), point.get('answer_kind', 'fixed'),
            point.get('equivalent_rules', []), sorted(keys[dep] for dep in dependencies),
        ])
    return keys


def matching_points(before, after, *, destination_part=None):
    """Require one-to-one correspondence inside the same or explicitly regrouped part."""
    old_parts, new_parts = before['parts'], after['parts']
    if destination_part is not None:
        if len(old_parts) != 1 or not 0 <= destination_part < len(new_parts):
            return {}
        pairs = [(old_parts[0], new_parts[destination_part])]
    else:
        by_id = {part['part_id']: part for part in new_parts}
        pairs = [(part, by_id[part['part_id']]) for part in old_parts if part['part_id'] in by_id]
    mapped = {}
    for old, new in pairs:
        left, right = _point_keys(old), _point_keys(new)
        old_counts, new_counts = Counter(left.values()), Counter(right.values())
        unique = {key: pid for pid, key in right.items() if new_counts[key] == 1}
        for pid, key in left.items():
            if right.get(pid) == key:
                mapped[pid] = pid
            elif pid not in right and old_counts[key] == 1 and key in unique and unique[key] not in left:
                mapped[pid] = unique[key]
    return mapped


def _regrouped_parts(conn, ids):
    """Legacy merged exams retain the confirmed ordered source numbers and detached originals."""
    result = defaultdict(list)
    rows = conn.execute("""
        SELECT g.bank_question_id, g.grading_session_id, g.evidence_json, old.id, old.question_number,
               regroup.source_content_hash
        FROM grading_question_links g
        JOIN questions q ON q.id=g.bank_question_id
        JOIN question_solution_evidence_versions regroup ON regroup.question_id=q.id
          AND regroup.source_kind='teacher_manual' AND regroup.source_reference LIKE 'local-regroup:%'
          AND regroup.status<>'rejected'
        JOIN questions old ON old.source_file=q.source_file AND old.paper_id IS NULL
        WHERE g.bank_question_id IN (SELECT value FROM json_each(?))
          AND g.status='confirmed' AND g.link_method='teacher_manual'
          AND instr(g.evidence_json,'"original_source_question_ids"')>0
          AND old.id<>q.id AND old.is_deleted=0 AND q.source_file<>'' AND old.question_text<>''
          AND instr(q.question_text,old.question_text)>0
          AND EXISTS (SELECT 1 FROM question_solution_evidence_versions v
                      WHERE v.question_id=old.id AND v.source_kind='teacher_manual'
                      AND v.source_reference LIKE 'exam-editor:' || g.grading_session_id || ':%')
    """, (json.dumps(ids),))
    candidates = defaultdict(list)
    for target, session, raw, source, number, source_hash in rows:
        try:
            info = json.loads(raw)
        except (ValueError, TypeError):
            continue
        refs = info.get('original_source_question_ids') if isinstance(info, dict) else None
        ref = f'Q{number}'
        if isinstance(refs, list) and refs.count(ref) == 1:
            candidates[target, refs.index(ref)].append((source, session, len(refs), source_hash))
    for (target, index), sources in candidates.items():
        if len(sources) == 1:
            source, session, size, source_hash = sources[0]
            result[source].append((target, index, size, session, source_hash))
    return result


def _point_decision(record):
    if record.get('status') == 'skill_requirement_review':
        return record.get('review_source') == 'teacher' and isinstance(record.get('point_reasons'), dict)
    return (record.get('status') == 'intake_classification' and record.get('field') in ('skills', 'knowledge')
            and record.get('point_id') and record.get('state') == 'no_match'
            and record.get('full_scope') is True and bool(record.get('reason')))


def has_point_decision(conn, question_id, version):
    """Tags reference their comparison basis in JSON, outside SQLite's foreign keys."""
    rows = conn.execute("""
        SELECT tag_value FROM question_tags WHERE question_id=? AND tag_type='tag_status'
          AND CASE WHEN json_valid(tag_value) THEN json_extract(tag_value,'$.evidence_version_id') END=?
    """, (question_id, version))
    return any(_point_decision(json.loads(value)) for value, in rows)


def decision_rows(conn, question_ids, status):
    """Replay saved decisions in order so newer decisions and withdrawals take precedence.

    The translated rows exist only in this read. In particular, an earlier model request
    or an exam snapshot is never rewritten to point at a different version.
    """
    from question_bank.solution_evidence.repository import current_evidence_rows

    ids = set(question_ids)
    if not ids:
        return
    merged = _regrouped_parts(conn, sorted(ids))
    rows = conn.execute("""
        SELECT question_id, tag_value FROM question_tags
        WHERE tag_type='tag_status' AND question_id IN (SELECT value FROM json_each(?))
        AND CASE WHEN json_valid(tag_value) THEN json_extract(tag_value,'$.status') END=?
        ORDER BY id
    """, (json.dumps(sorted(ids | merged.keys())), status))
    events = [(qid, json.loads(value)) for qid, value in rows]
    originals = {(source, record['evidence_version_id']) for source, record in events
                 if record.get('evidence_version_id') and _point_decision(record)}

    relevant = {qid for qid, _ in originals}
    targets = {t for qid in relevant for t, *_ in merged.get(qid, ())}
    current = {row['question_id']: row for row in current_evidence_rows(conn, sorted(relevant | targets))}
    translations = defaultdict(list)
    for source, version in originals:
        head = current.get(source)
        if not head:
            continue
        if source not in merged and head['evidence_version_id'] == version:
            continue
        prior = conn.execute("""
            SELECT source_content_hash,evidence_json,rowid FROM question_solution_evidence_versions
            WHERE question_id=? AND evidence_version_id=? AND status<>'rejected'
        """, (source, version)).fetchone()
        if not prior or prior[0] != head['source_content_hash'] or prior[2] > head['evidence_rowid']:
            continue
        old = load_stored_json(prior[1])
        if source in ids and head['evidence_version_id'] != version:
            mapping = matching_points(old, load_stored_json(head['evidence_json']))
            translations[source, version].append((head, prior[0], mapping))
        for target, index, size, session, source_hash in merged.get(source, ()):
            latest = current.get(target)
            if (not latest or latest['source_content_hash'] != source_hash
                    or not head['source_reference'].startswith(f'exam-editor:{session}:')
                    or head['evidence_rowid'] >= latest['evidence_rowid']):
                continue
            new = load_stored_json(latest['evidence_json'])
            if len(new['parts']) == size:
                mapping = matching_points(old, new, destination_part=index)
                translations[source, version].append((latest, prior[0], mapping))

    for source, record in events:
        if source in ids:
            yield source, record
        if not _point_decision(record):
            continue
        version = record.get('evidence_version_id')
        for target, original_hash, mapping in translations.get((source, version), ()):
            new_version = target['evidence_version_id']
            if status == 'skill_requirement_review':
                reasons = {mapping[pid]: reason for pid, reason in record.get('point_reasons', {}).items()
                           if pid in mapping}
                if reasons:
                    yield target['question_id'], {**record, 'evidence_version_id': new_version,
                                                 'point_reasons': reasons}
            elif record['point_id'] in mapping and record.get('source_hash') == original_hash:
                yield target['question_id'], {**record, 'evidence_version_id': new_version,
                                              'point_id': mapping[record['point_id']],
                                              'source_hash': target['source_content_hash']}
