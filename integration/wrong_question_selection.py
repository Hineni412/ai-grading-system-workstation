"""Publish compact, read-only decisions for the student wrong-question book.

Only publication prepares history and frozen evidence. Export reads saved rows;
it never fits mastery, rebuilds history, or changes grading/training evidence.
"""
from __future__ import annotations

import json
import math
import pickle
import re
import sqlite3
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

from question_bank.stored_json import encode_stored_blob, load_stored_json, stored_blob

SUMMARY_PREFIX = "wrong-book:"
SUMMARY_VERSION = "wrong-book-v5-local-loss"
_MODES = {"exact_objective": 0, "short_answer_points": 1, "process_required": 2}


def _number(value):
    try:
        value = float(value)
        return value if math.isfinite(value) else None
    except (TypeError, ValueError):
        return None


def _time(value):
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return parsed.replace(tzinfo=timezone(timedelta(hours=8))).timestamp() if parsed.tzinfo is None else parsed.timestamp()
    except (ValueError, TypeError):
        return None


def _precise(ref):
    assessment = ref.get("assessment") or {}
    return (assessment.get("eligible") is not False
            and assessment.get("granularity") in {"part", "step"}
            and (_number(assessment.get("evidence_weight", 1)) or 0) >= .999)


def _success(ref):
    full, score = _number(ref.get("full_score")), _number(ref.get("score_awarded"))
    return full is not None and full > 0 and score is not None and score >= full


def _failed(ref):
    full = _number(ref.get("question_full_score", ref.get("full_score")))
    score = _number(ref.get("question_score_awarded", ref.get("score_awarded")))
    return full is not None and full > 0 and score is not None and score < full


def _source(ref):
    return f"{ref.get('session_id')}:{ref.get('question_id')}"


def prepare_summaries(profile, connection, *, db_path, volume_id):
    """Compute a batch once, using the same frozen identities as diagnosis."""
    from question_bank.recommendation.personalized import _difficulty_plan
    from question_bank.solution_evidence.part_assessments import load_profiles
    from backend.students.wrong_question_parts import independent_calculation

    connection.row_factory = sqlite3.Row
    students = profile.get("students", [])
    references = [ref for student in students for point in student.get("weak_points", [])
                  for ref in point.get("source_question_refs", [])]
    ids = sorted({int(ref["bank_question_id"]) for ref in references if ref.get("bank_question_id")})
    version_ids = sorted({str((ref.get("assessment") or {}).get("evidence_version_id"))
                          for ref in references if (ref.get("assessment") or {}).get("evidence_version_id")})
    versions, assessments, questions = {}, {}, {}
    for start in range(0, len(version_ids), 400):
        batch = version_ids[start:start + 400]
        for row in connection.execute(
            "SELECT evidence_version_id,evidence_json FROM question_solution_evidence_versions "
            "WHERE evidence_version_id IN (" + ",".join("?" for _ in batch) + ")", batch):
            versions[str(row[0])] = load_stored_json(row[1])
    for start in range(0, len(ids), 400):
        assessments.update(load_profiles(Path(db_path), ids[start:start + 400], connection=connection))
        for row in connection.execute('SELECT id,question_text,question_type,question_number,answer_text,has_images FROM questions '
                'WHERE id IN (' + ','.join('?' for _ in ids[start:start + 400]) + ')', ids[start:start + 400]):
            questions[int(row['id'])] = dict(row)
            questions[int(row['id'])]['independent_calculation'] = independent_calculation(dict(row))
    print_catalog = {}
    task_catalog = {}
    metadata_catalog = {}

    def question_metadata(bank_id):
        from question_bank.document_pipeline.legacy_exports import data_root_for_database, published_math_metadata

        if bank_id not in metadata_catalog:
            question = questions[bank_id]
            metadata_catalog[bank_id] = published_math_metadata(bank_id, data_root=data_root_for_database(db_path),
                question_text=question['question_text'], answer_text=question.get('answer_text') or '')
        return metadata_catalog[bank_id]

    def task_key(ref, part):
        from backend.students.wrong_question_parts import practice_task_key, select_question_parts

        bank_id = int(ref.get('bank_question_id') or 0)
        pid = part['part_id']
        if assessments.get(bank_id, {}).get('evidence_version_id') != (ref.get('assessment') or {}).get('evidence_version_id'):
            return None
        key = bank_id, pid
        if key not in task_catalog:
            question = questions.get(bank_id)
            labels, _ = print_info(ref)
            task_catalog[key] = None
            if question and len(labels) <= 1:
                candidate = practice_task_key(question)
                if candidate:
                    blocks = (question_metadata(bank_id).rich_content or {}).get('question_blocks', [])
                    images = any('[[IMAGE:' in str(block.get('text') or '') or
                        re.search(r'<(?:[\w.-]+:)?(?:drawing|pict)\b', str(block.get('xml') or '')) for block in blocks)
                    if not images and (blocks or not question.get('has_images')):
                        task_catalog[key] = candidate
            elif question and question['independent_calculation']:
                metadata = question_metadata(bank_id)
                sliced, _, partial = select_question_parts(question, metadata, {pid}, labels)
                if partial and not sliced.get('image_paths'):
                    task_catalog[key] = practice_task_key(sliced)
        return task_catalog[key]

    def print_info(ref):
        from backend.students.wrong_question_parts import select_question_parts

        vid = str((ref.get("assessment") or {}).get("evidence_version_id"))
        if vid not in print_catalog:
            bank_id = int(ref.get("bank_question_id") or 0)
            labels = {part["part_id"]: str(part.get("label") or "") for part in versions.get(vid, {}).get("parts", [])}
            capable = len(labels) == 1
            if len(labels) > 1:
                question = questions.get(bank_id)
                if question:
                    metadata = question_metadata(bank_id)
                    capable = select_question_parts(question, metadata, {next(iter(labels))}, labels)[2]
            print_catalog[vid] = labels, capable
        return print_catalog[vid]

    def parts_for(ref):
        assessment = ref.get("assessment") or {}
        evidence = versions.get(str(assessment.get("evidence_version_id")), {})
        parts = evidence.get("parts", [])
        assigned = str(assessment.get("evidence_part_id") or "")
        if assigned:
            return [part for part in parts if part.get("part_id") == assigned]
        return parts

    training = _training_references(connection, students, volume_id)
    results = []
    for student in students:
        collected = defaultdict(lambda: defaultdict(list))
        for point in student.get("weak_points", []):
            refs = list(point.get("source_question_refs", []))
            refs.extend(training.get((str(student["student_id"]), point["knowledge_key"]), []))
            if not any(ref.get('source_kind') != 'training' and _failed(ref) for ref in refs):
                continue
            target = dict(point, source_question_refs=refs)
            plan = _difficulty_plan({}, student.get("score_rate"), 10, target, student, anchor_losses=False)
            maximum = plan["maximum"] if plan.get("model_based") or plan.get("evidence_count", 0) else None
            events = defaultdict(list)
            for ref in refs:
                activity = str(ref.get("activity_id") or f"exam:{ref.get('session_id')}")
                events[activity].append(ref)
            last_error = max((_time(ref.get("occurred_at")) or 0 for ref in refs
                              if _failed(ref) and (ref.get("assessment") or {}).get("loss_scope") != "local_only"), default=0)
            proofs = []
            for activity, observations in events.items():
                precise = [ref for ref in observations if _precise(ref)]
                when = max((_time(ref.get("occurred_at")) or 0 for ref in observations), default=0)
                if not precise or when <= last_error or any(_failed(ref) for ref in observations) or not all(_success(ref) for ref in precise):
                    continue
                for ref in precise:
                    for part in ([ref["training_part"]] if ref.get("training_part") else parts_for(ref)):
                        mode = _MODES.get(part.get("response_mode"))
                        difficulty = _number((ref.get("assessment") or {}).get("part_difficulty"))
                        if mode is not None and difficulty is not None:
                            proofs.append((when, difficulty, mode))
            stable = point.get("target_kind") == "type" and point.get("tier") == "stable"
            for ref in refs:
                if ref.get("source_kind") == "training" or not _failed(ref):
                    continue
                bank_id = int(ref.get("bank_question_id") or 0)
                assessment = ref.get("assessment") or {}
                active = assessments.get(bank_id, {})
                current = {part["part_id"]: part.get("difficulty") for part in active.get("parts", [])}
                if active.get("evidence_version_id") != assessment.get("evidence_version_id"):
                    current = {}
                assigned = str(assessment.get("evidence_part_id") or "")
                labels, can_slice = print_info(ref)
                for part in parts_for(ref):
                    pid = part["part_id"]
                    difficulty = _number(assessment.get("part_difficulty")) if pid == assigned else None
                    if difficulty is None:
                        difficulty = _number(current.get(pid))
                    mode = _MODES.get(part.get("response_mode"))
                    when = _time(ref.get("occurred_at"))
                    learned = bool(stable and _precise(ref) and assigned == pid and mode is not None
                                   and difficulty is not None and when is not None
                                   and any(t > when and d >= difficulty - 1 and m >= mode for t, d, m in proofs))
                    collected[_source(ref)][pid].append(dict(
                        part_id=pid, label=str(part.get("label") or ""), difficulty=difficulty,
                        response_mode=part.get("response_mode"), learned=learned,
                        local_only=(assessment.get("loss_scope") == "local_only"
                                    or pid in assessment.get("local_loss_parts", ())),
                        too_hard=bool(difficulty is not None and maximum is not None and difficulty > maximum),
                        maximum=maximum, bank_question_id=bank_id,
                        all_labels=labels, can_slice=can_slice,
                        task_key=task_key(ref, part),
                        independent_calculation=questions.get(bank_id, {}).get('independent_calculation', False),
                    ))
        items = {}
        for source, groups in collected.items():
            parts = []
            for pid, candidates in groups.items():
                part = dict(candidates[0])
                part["learned"] = all(item["learned"] for item in candidates)
                part["too_hard"] = any(item["too_hard"] for item in candidates)
                part["local_only"] = all(item.get("local_only", False) for item in candidates)
                if any(item.get('task_key') != part.get('task_key') for item in candidates):
                    part['task_key'] = None
                parts.append(part)
            items[source] = parts
        results.append((str(student["student_id"]), items))
    return [(SUMMARY_PREFIX + sid, SUMMARY_VERSION,
             encode_stored_blob(pickle.dumps(items, pickle.HIGHEST_PROTOCOL))) for sid, items in results]


def _training_references(connection, students, volume_id):
    from question_bank.mastery.current import _saved_training_material, training_scope
    from question_bank.solution_evidence.knowledge_links import links_from_embedded
    from question_bank.solution_evidence.part_assessments import training_part_observations

    result = defaultdict(list)
    tables = {str(row[0]) for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if "training_evidence_records" not in tables or not students:
        return result
    rows = connection.execute(
        "SELECT * FROM training_evidence_records WHERE status='active' "
        "AND student_id IN (SELECT value FROM json_each(?)) ORDER BY occurred_at,evidence_id",
        (json.dumps([str(student["student_id"]) for student in students]),),
    ).fetchall()
    scopes, materials = {}, {}
    seen = set()
    for row in rows:
        source = json.loads(row["source_json"])
        draft = str(source.get("draft_id") or "")
        if draft not in scopes:
            scopes[draft] = training_scope(connection, draft)[0]
        if scopes[draft] != volume_id:
            continue
        key = source.get("paper_instance_id"), row["task_item_code"], row["criterion_version_id"]
        if key not in materials:
            materials[key] = _saved_training_material(connection, row, source, tables)
        criteria, assessment = materials[key]
        embedded = criteria.get("solution_evidence") or {}
        final_points = json.loads(row["final_points_json"])
        observations = training_part_observations(
            {"parts": assessment.get("parts", [])}, criteria, final_points,
            links=links_from_embedded(embedded),
        ) if criteria else None
        if observations is None:
            continue
        parts = {part["part_id"]: part for part in embedded.get("parts", [])}
        point_ids = [str(point.get('evidence_point_id') or '') for part in parts.values()
                     for point in part.get('evidence_points', [])]
        if not all(point_ids):
            point_ids = [str(point.get('point_id') or '') for point in criteria.get('points', [])]
        states = {str(point['point_id']): point['state'] for point in final_points}
        raw_outcomes, offset = {}, 0
        for pid, part in parts.items():
            own = point_ids[offset:offset + len(part.get('evidence_points', []))]
            offset += len(own)
            raw_outcomes[pid] = len(own), sum(states.get(point) == 'met' for point in own)
        grouped = defaultdict(dict)
        for observation in observations:
            grouped[observation["part_id"], observation["stable_key"]][observation["point_id"]] = observation
        for (pid, target), points in grouped.items():
            identity = str(row["student_id"]), str(row["submission_id"]), row["task_item_code"], pid, target
            if identity in seen or pid not in parts:
                continue
            seen.add(identity)
            values = list(points.values())
            result[str(row["student_id"]), target].append(dict(
                source_kind="training", activity_id=f"training:{row['submission_id']}:{row['submission_revision']}",
                question_id=f"{row['task_item_code']}:{pid}", bank_question_id=source.get("bank_question_id"),
                occurred_at=str(row["occurred_at"]), full_score=len(values),
                score_awarded=sum(value["achieved"] for value in values), training_part=parts[pid],
                question_full_score=raw_outcomes[pid][0], question_score_awarded=raw_outcomes[pid][1],
                assessment=dict(granularity="part", eligible=True, part_id=pid, evidence_part_id=pid,
                    loss_scope=("local_only" if any(value["achieved"] < 1 for value in values)
                        and all(value["achieved"] >= 1 or value.get("learning_impact") == "local" for value in values)
                        else "mixed" if any(value["achieved"] < 1 and value.get("learning_impact") == "local" for value in values) else "other"),
                    part_difficulty=values[0]["difficulty"], evidence_weight=_number(row["evidence_weight"]) or 0),
            ))
    return result


def read_summaries(db_path, volume_id, student_ids):
    """Read only selected student summaries; a pending publication retains originals."""
    if not Path(db_path).is_file():
        return {}
    with sqlite3.connect(Path(db_path).resolve().as_uri() + "?mode=ro", uri=True) as connection:
        try:
            rows = connection.execute(
                "SELECT r.request_key,r.content FROM semester_mastery_responses r "
                "JOIN semester_mastery_publications p USING(volume_id) "
                "JOIN semester_mastery_updates u USING(volume_id) "
                "WHERE r.volume_id=? AND r.validity=? "
                "AND u.source_revision=p.source_revision AND u.natural_week=p.natural_week "
                "AND u.parameter_version=p.parameter_version "
                "AND r.request_key IN (SELECT ? || value FROM json_each(?))",
                (volume_id, SUMMARY_VERSION, SUMMARY_PREFIX, json.dumps([str(sid) for sid in student_ids])),
            ).fetchall()
        except sqlite3.OperationalError:
            return {}
    return {int(key[len(SUMMARY_PREFIX):]): pickle.loads(stored_blob(content)) for key, content in rows}
