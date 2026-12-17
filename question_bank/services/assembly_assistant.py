"""Teacher shortlist: aggregate the same per-student matching used by training."""
from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from statistics import mean, median
from typing import Any

from question_bank.question_types import (
    is_training_target,
    chapter_target_kind,
    target_kind_for_key,
)
from question_bank.recommendation.personalized import (
    PersonalizedRecommendationConfig,
    PersonalizedRecommendationModule,
    _allowed_keys_for_config,
    _candidate_training_keys,
    _is_written_question,
    _difficulty,
    _gap_breakdown,
    _exam_ref_key,
    _loss_refs,
    _practice_matches,
    _reference_difficulty,
    resolve_practice_scope,
)
from question_bank.services.assembly_ranking import (
    filter_reason, fold_similar, rank_candidate, ranking_signals, source_signals,
)
from question_bank.services.question_projection import training_gap_candidates
from question_bank.services.question_read_service import QuestionBankReadService, _read_connection
from question_bank.taxonomy.curriculum_catalog import curriculum_volume


def class_weaknesses(diagnosis: Mapping[str, Any], *, volume_id: str, chapter_id: str,
                    resolver: Any = None, scope_keys: Sequence[str] = ()) -> list[dict[str, Any]]:
    volume = curriculum_volume(volume_id=volume_id)
    if volume is None:
        raise ValueError("Unknown teaching term")
    chapters = [chapter for chapter in volume["chapters"] if not chapter_id or chapter["id"] == chapter_id]
    if scope_keys:
        chapters = [chapter for chapter in chapters if chapter['knowledge_id'] in scope_keys]
    if not chapters:
        raise ValueError("Chapter is outside teaching term")
    # Topics decide scope; the selected volume decides the training target kind.
    topics = {point["id"] for chapter in chapters for section in chapter["sections"] for point in section["knowledge_points"]}
    allowed = {str(edge["skill_key"]) for edge in diagnosis.get("knowledge_associations", ())
               if edge.get("topic_key") in topics and edge.get("same_part_question_count", 0) > 0}
    sections = {section["knowledge_id"] for chapter in chapters for section in chapter["sections"]}
    if resolver is not None:
        from question_bank.recommendation.target_matching import target_index
        allowed.update(key for key, node in target_index(resolver).items()
                       if node["section"] in sections and is_training_target(key, resolver, volume_id))
    else:
        # The diagnosis already carries the active standard, including skills.
        allowed.update(str(node["knowledge_key"]) for node in diagnosis.get("knowledge_catalog", ())
                       if str(node.get("knowledge_key", "")).startswith("sk_")
                       and node.get("parent_knowledge_key") in sections)
    allowed = {key for key in allowed
               if (is_training_target(key, resolver, volume_id) if resolver is not None
                   else str(key).startswith("sk_"))}
    members: dict[str, dict[str, Mapping[str, Any]]] = defaultdict(dict)
    for student in diagnosis.get("students", []):
        for point in student.get("weak_points", []):
            key = point["knowledge_key"]
            if key in allowed and point.get("mastery") is not None and point.get("evidence_count", 0) > 0:
                members[key][student["student_id"]] = point
    result = []
    # Reuse the current knowledge graph's evidence-weighted aggregate; never
    # reinterpret missing student evidence as zero or recompute mastery here.
    for point in diagnosis.get("group_weak_points", []):
        key = point["knowledge_key"]
        if not (is_training_target(key, resolver, volume_id) if resolver is not None
                else str(key).startswith("sk_")):
            continue
        evidence = list(members.get(key, {}).values())
        weak = sum(item.get("tier") in {"weak", "unsteady"} for item in evidence)
        clearly_weak = sum(item.get("tier") == "weak" for item in evidence)
        if not evidence or point.get("mastery") is None:
            continue
        score = sum(float(item.get("score_sum", 0)) for item in evidence)
        full = sum(float(item.get("full_score_sum", 0)) for item in evidence)
        focused = [e for e in evidence if e.get("tier") in {"weak", "unsteady"}
                   and e.get("focus_priority") in {"priority", "stretch"}]
        priority = Counter(e["tier"] for e in focused if e["focus_priority"] == "priority")
        exam_sessions = {str(ref["session_id"]) for e in evidence for ref in e.get("source_question_refs", ())
                         if ref.get("session_id") and ref.get("source_kind") not in {"training", "historical_exam"}}
        result.append({
            "priority_weak": priority["weak"] if focused else None,
            "priority_unsteady": priority["unsteady"] if focused else None,
            "reference_difficulty": next((v for e in evidence if (v := _difficulty(e.get("reference_difficulty")))
                                          is not None and 3 <= v <= 6), None),
            "exam_session_count": len(exam_sessions) or None,
            "mean_mastery": mean(float(e["mastery"]) for e in evidence),
            "knowledge_key": key, "knowledge_point": point["knowledge_point"],
            "target_kind": target_kind_for_key(key, resolver, volume_id),
            "mastery": point["mastery"], "weak_student_count": weak, "weak_tier_student_count": clearly_weak, "tier": point.get("tier", "insufficient"),
            "evidence_student_count": len(evidence),
            "exam_score_rate": round(score / full, 4) if full > 0 else None,
            "evidence_count": int(point.get("evidence_count", 0)),
            "candidate_count": None,
            "target_difficulty": None,
        })
    present = {item["knowledge_key"] for item in result}
    names = {point["id"]: point["display_name"] for chapter in chapters for section in chapter["sections"] for point in section["knowledge_points"]}
    for key in sorted(allowed - present):
        node = resolver.node(key) if resolver else None
        result.append({"knowledge_key": key, "knowledge_point": node.display_name if node else names.get(key, key),
                       "target_kind": target_kind_for_key(key, resolver, volume_id),
                       "mastery": None, "weak_student_count": 0, "weak_tier_student_count": 0, "tier": "insufficient", "evidence_student_count": 0,
                       "exam_score_rate": None, "evidence_count": 0, "candidate_count": None, "target_difficulty": None})
    return sorted(result, key=lambda item: (item["weak_student_count"] == 0, -item["weak_tier_student_count"], -item["weak_student_count"], item["mastery"] if item["mastery"] is not None else 1, item["knowledge_key"]))



def _focus_exam_mastery(module, diagnosis, mastery, source_exam_item):
    session_id, question_id = source_exam_item
    identity = (str(session_id), question_id)
    frozen = (diagnosis.get("_exam_source_metadata") or {}).get(identity[0], {}).get(question_id)
    if not frozen or not frozen.get("bank_question_id"):
        return {}, None
    metadata = {int(frozen["bank_question_id"]): {"exam_sources": {identity[0]: {question_id: frozen}}}}
    focused = {}
    difficulties = set()
    for owner, target in mastery.items():
        rows = [ref for ref in target.get("source_question_refs", ())
                if ref.get("source_kind") != "training" and _exam_ref_key(ref) == identity]
        refs = []
        for ref in _loss_refs({**target, "source_question_refs": rows}):
            enriched = module._enrich_source_ref(ref, metadata, copy_fields=False)
            if not enriched.get("task_evidence_version_matches"):
                continue
            difficulty = _reference_difficulty(enriched)
            if difficulty is not None:
                difficulties.add(difficulty)
                enriched["question_difficulty"] = difficulty
            refs.append(enriched)
        if refs:
            focused[owner] = {**target, "source_question_refs": refs}
    return focused, next(iter(difficulties)) if len(difficulties) == 1 else None


def _matched_exam_tasks(entry):
    if entry.get("task_evidence_level") not in {"observed_step", "observed_task"}:
        return []
    return [task["label"] for task in entry["target"]["training_tasks"]
            if task["code"] == "point_task" and _practice_matches(
                entry["candidate"], entry["key"], [task], part_id=entry.get("candidate_part_id"))]


@dataclass
class CandidateBatch:
    """Shared inputs for one request with identical class and paper rules."""

    target_keys: tuple[str, ...]
    data_version: tuple | None = None
    profile: tuple | None = None
    recent: tuple | None = None
    stale: bool = False
    weaknesses: list[dict] | None = None
    snapshot: dict | None = None


def shortlist_candidates(
    *, diagnosis: Mapping[str, Any], read_service: QuestionBankReadService,
    volume_id: str, chapter_id: str, target_keys: list[str] | None,
    question_type: str, difficulty_min: float, difficulty_max: float,
    excluded_question_ids: set[int], limit: int | None = None,
    recommendations: PersonalizedRecommendationModule | None = None,
    teaching_progress_chapter_id: str = '',
    graded_activities: Sequence[Mapping[str, Any]] | None = None,
    recent_activity_count: int = 3, purpose: str = 'training',
    published_mastery=None, prepared_recent=None, explain_gaps: bool = True,
    batch: CandidateBatch | None = None,
    source_exam_item: tuple[int, str] | None = None,
    relative_difficulty: str = "", single_only: bool = False,
    shenzhen_only: bool = False, entrance_only: bool = False,
) -> dict[str, Any]:
    module = recommendations or PersonalizedRecommendationModule(db_path=read_service.db_path,
        data_root=read_service.data_root or read_service.db_path.parent.parent)
    resolver = module.current_knowledge
    volume = curriculum_volume(volume_id=volume_id)
    if volume is None or (chapter_id and not any(c['id'] == chapter_id for c in volume['chapters'])):
        raise ValueError('Chapter is outside teaching term')
    scope = tuple(c['knowledge_id'] for c in volume['chapters'] if c['id'] == chapter_id)
    config = resolve_practice_scope(PersonalizedRecommendationConfig(scope_keys=scope,
        curriculum_volume_id=volume_id, difficulty_max=float(difficulty_max), purpose=purpose,
        recent_activity_count=recent_activity_count,
        teaching_progress_chapter_id=teaching_progress_chapter_id), diagnosis, resolver)
    weaknesses = batch.weaknesses if batch else None
    if weaknesses is None:
        weaknesses = class_weaknesses(diagnosis, volume_id=volume_id, chapter_id=chapter_id,
                                      resolver=resolver, scope_keys=config.scope_keys)
    if batch is not None:
        batch.weaknesses = weaknesses
        # Each page fills its own candidate counts and median difficulties.
        weaknesses = [row.copy() for row in weaknesses]
    by_key = {item["knowledge_key"]: item for item in weaknesses}
    selected = [key for key in dict.fromkeys(target_keys) if is_training_target(key, resolver, volume_id)] if target_keys is not None else [item["knowledge_key"] for item in weaknesses[:1]]
    if any(not str(key).startswith("sk_") and resolver.node(str(key)) is None for key in target_keys or ()):
        raise ValueError("Selected target is no longer in the current class scope")
    if any(key not in by_key for key in selected):
        raise ValueError("Selected target is no longer in the current class scope")
    students = diagnosis.get("students", [])
    scores = [float(p["score_rate"]) for p in students if p.get("score_rate") is not None]
    output = {"student_count": len(students), "exam_student_count": len(scores),
        "evidence_student_count": sum(any(p.get("mastery") is not None and p.get("evidence_count", 0) > 0 for p in student.get("weak_points", [])) for student in students),
        "exam_score_rate": round(sum(scores)/len(scores), 4) if scores else None,
        "exam_count": len(diagnosis.get("exam_scope", {}).get("session_ids", [])),
        "weaknesses": weaknesses, "selected_target_keys": selected, "candidate_total": 0, "candidates": [],
        "target_kind": chapter_target_kind(resolver, volume_id, chapter_id),
        "selection_summary": {"scope_candidate_count": 0, "reference_reserved_count": 0,
                              "student_fit_count": 0, "form_and_level_count": 0,
                              "similar_folded_count": 0, "preferred_count": 0}}
    if source_exam_item is not None:
        output["source_match"] = {"session_id": source_exam_item[0], "question_id": source_exam_item[1],
                                  "kind": "target_reference", "difficulty": None}
    if not selected or not students:
        return output
    config = replace(config, paper_mode='shared', target_keys=tuple(selected))
    if batch is None:
        mastery = module._mastery_snapshot(diagnosis, calculated=published_mastery, target_keys=selected)
    else:
        # Read the requested mastery rows together. Focus, task matching and
        # ranking below still see only this page's targets and original.
        if batch.snapshot is None:
            batch.snapshot = module._mastery_snapshot(diagnosis, calculated=published_mastery,
                                                       target_keys=batch.target_keys)
        mastery = {owner: row for owner, row in batch.snapshot.items() if owner[1] in selected}
    focused = {}
    source_difficulty = None
    if source_exam_item is not None:
        focused, source_difficulty = _focus_exam_mastery(module, diagnosis, mastery, source_exam_item)
        output["source_match"].update(kind="question" if focused else "target_reference", difficulty=source_difficulty)
    frozen = ((diagnosis.get("_exam_source_metadata") or {}).get(str(source_exam_item[0]), {})
              .get(source_exam_item[1], {}) if source_exam_item else {})
    steps, causes, written = source_signals(focused or mastery, frozen if focused else {})
    recent, counts = prepared_recent or module.assembly_recent(
        tuple(str(p["student_id"]) for p in students), diagnosis=diagnosis,
        graded_activities=graded_activities, recent_activity_count=recent_activity_count, purpose=purpose)
    excluded = excluded_question_ids.union(*recent.values())
    direction = relative_difficulty if source_difficulty is not None else ""
    evaluated = module.evaluate_candidates(
        diagnosis=diagnosis, config=config, excluded=excluded,
        recent=recent, core_only=True, mastery=focused or mastery,
        student_ids=frozenset(owner for owner, _ in focused) if focused else None,
        _assembly_window=direction, _borrow_inputs=True, _explain_gaps=explain_gaps,
    )
    descriptors = {q["question_id"]: q for q in evaluated["candidates"]}
    groups = defaultdict(list)
    task_labels = defaultdict(Counter)
    student_fit_ids = set()
    rejected = {}
    for entries in evaluated["pools"].values():
        for entry in entries:
            candidate = entry["candidate"]
            qid = candidate["question_id"]
            if qid not in student_fit_ids:
                student_fit_ids.add(qid)
                reason = ("difficulty" if not difficulty_min <= candidate["difficulty"] <= difficulty_max
                          else "form" if question_type and candidate["question_type"] != question_type
                          else filter_reason(candidate, relative=direction, source_level=source_difficulty,
                                             single=single_only, shenzhen=shenzhen_only, entrance=entrance_only))
                if reason:
                    rejected[qid] = reason
            if qid not in rejected:
                groups[qid].append(entry)
                if focused and not steps.get(entry["key"]):
                    task_labels[qid].update(set(_matched_exam_tasks(entry)))
    for key in selected:
        entries = [e for group in groups.values() for e in group if e["key"] == key]
        by_key[key]["candidate_count"] = len({e["candidate"]["question_id"] for e in entries})
        by_key[key]["target_difficulty"] = median(e["target"]["target_difficulty"] for e in entries) if entries else None
    source_id = frozen.get("bank_question_id") if focused else None
    similarities, frequencies, checked = ranking_signals(module, volume_id, set(groups), source_id)
    tiers = {str(p["student_id"]): (p.get("exam_standing_tier")
             or diagnosis.get("_exam_standing_tiers", {}).get(str(p["student_id"]))
             or ((p.get("standing") or {}).get("semester") or {}).get("tier") or "unknown") for p in students}
    candidates, ranks = [], {}
    for qid, group in groups.items():
        members = {}
        for e in sorted(group, key=lambda e: (e["practice_purpose"] != "remediation", e["match_level"],
                                              -e["fit_weight"], e["key"])):
            members.setdefault(e["student_id"], e)
        entries = list(members.values())
        # Relative filters also admit a wider differentiated range. Keep it
        # separate from the usual half-level buffer.
        best_fit = Counter()
        for e in group:
            sid = e["student_id"]
            best_fit[sid] = max(best_fit[sid], e["fit_weight"])
        core = sum(weight == 1 for weight in best_fit.values())
        extended = 0
        if direction in {"easier", "harder"}:
            within_buffer = set()
            for entry in group:
                plan = entry["target"]["difficulty_plan"]
                level = descriptors[qid]["difficulty"]
                if max(plan["minimum"] - level, level - plan["maximum"]) < .5:
                    within_buffer.add(entry["student_id"])
            extended = len(members) - len(within_buffer)
        typical = sorted(entries, key=lambda e: (e["match_level"], e["distance"], e["student_id"]))[len(entries) // 2]
        purposes = Counter(e["practice_purpose"] for e in entries)
        item = {"question_id": qid, "target_keys": sorted({e["key"] for e in group}),
            "practice_kind": "focus" if purposes["remediation"] else "foundation", "match_level": typical["match_level"],
            "match_label": typical["match_label"], "selection_kind": typical["selection_kind"],
            "difficulty": descriptors[qid]["difficulty"], "difficulty_band": "suitable",
            "suitable_student_count": len(members), "remediation_student_count": purposes["remediation"],
            "core_count": core, "buffer_count": len(members) - core - extended, "extended_count": extended,
            "consolidation_student_count": purposes["consolidation"], "new_practice_student_count": purposes["new"],
            "uncertain_student_count": sum(e["evidence_confidence"] != "repeated" for e in entries),
            "task_labels": sorted(task_labels[qid], key=lambda label: (-task_labels[qid][label], label))[:2],
            "difficulty_basis": typical["difficulty_basis"], "similar_question_ids": [],
            "coverage_by_tier": dict(Counter(tiers.get(sid, "unknown") for sid in members)),
            "recent_student_count": counts[qid],
            "differentiated": direction in {"easier", "harder"} and any(e["fit_weight"] < 1 for e in entries),
            "direct_target_keys": sorted({e["key"] for e in group if e["selection_kind"] == "direct"})}
        ranks[qid] = rank_candidate(item, members, steps=steps, causes=causes, written=written,
            focused=bool(focused), similarity=similarities.get(qid, {}), frequency=frequencies.get(qid),
            checked=qid in checked, resolver=resolver, class_size=len(students))
        candidates.append(item)
    folded, variants = fold_similar(candidates, descriptors, ranks)
    gaps = Counter(rejected.values())
    if explain_gaps and len(folded) < 5:
        # Count each rejected original once, even when learners disagree on fit.
        with _read_connection(module.db_path) as bank:
            rows = training_gap_candidates(bank, module.db_path, module.data_root, set(selected), config,
                                           include_other_targets=True)
        gaps.update(_gap_breakdown(
            [row for row in rows if row["question_id"] not in student_fit_ids],
            types=set(selected), selections=[], pool=[], recent=excluded,
            rejections={pair: reason for reasons in evaluated["gap_rejections"].values()
                        for pair, reason in reasons.items()}, config=config,
            allowed=_allowed_keys_for_config(config, resolver), pair_memo={}))
    output["candidate_total"] = len(folded)
    output["selection_summary"] = {**output["selection_summary"], **evaluated.get("selection_summary", {}),
        "student_fit_count": len(student_fit_ids), "form_and_level_count": len(groups),
        "similar_folded_count": len(candidates) - len(folded),
        "gap_breakdown": {k: n for k, n in gaps.items() if n},
        "preferred_count": sum(item["shenzhen"] for item in folded)}
    output["candidates"] = folded if limit is None else folded[:limit]
    shown_variants = {qid for c in output["candidates"] for qid in c["similar_question_ids"]}
    output["variants"] = [v for v in variants if v["question_id"] in shown_variants]
    return output


def compose_class_paper(module, basket, rules, goals, pools, skipped):
    """Cover distinct targets first. Only use remaining slots for variants."""
    selected = list(dict.fromkeys(basket))
    if not goals or len(selected) >= rules["question_count"]:
        return []
    wanted = set(selected).union(*(pools[k] for k in goals))
    rows, _, _ = module._source_snapshot(question_ids=sorted(wanted), include_relations=False)
    cache = dict.fromkeys(wanted)
    cache.update((q["question_id"], q) for q in rows)
    covered, sections, levels = Counter(), Counter(), Counter()
    additions = []

    def section_keys(q):
        return {k for part in q.get("target_facets", ()) for k in part.get("section_keys", ())}

    def record(q):
        covered.update(_candidate_training_keys(q))
        sections.update(section_keys(q))
        levels[round(q["difficulty"] or 0)] += 1

    for qid in selected:
        if cache[qid]:
            record(cache[qid])

    def violations(qid):
        return module.paper_rule_violations([*selected, qid], rules, _candidate_cache=cache)

    def options(key):
        return [qid for qid in pools[key] if qid not in selected and cache[qid]]

    # Only currently legal alternatives make a written-only target flexible.
    # Process scarce targets first, so no flexible target can take their slot.
    def needs_written(key):
        if not rules["max_written_questions"]:
            return False
        choices = options(key)
        return (any(_is_written_question(cache[qid]) for qid in choices)
                and not any(not _is_written_question(cache[qid]) and not violations(qid) for qid in choices))

    def choose(key, *, variant):
        rejected = set()

        def order(qid):
            candidate = cache[qid]
            priority, _ = pools[key][qid]
            if not variant:
                return priority, qid
            spread = sum(sections[k] for k in section_keys(candidate))
            level = round(candidate["difficulty"] or 0)
            return priority[0], spread, levels[level], priority, qid

        for qid in sorted(options(key), key=order):
            problems = violations(qid)
            if problems:
                rejected.update(v["code"] for v in problems)
                continue
            selected.append(qid)
            record(cache[qid])
            if key not in _candidate_training_keys(cache[qid]):
                covered[key] += 1
            additions.append({"question_id": qid, "source": pools[key][qid][1]})
            return True
        if not variant:
            for code in rejected or {"unavailable"}:
                skipped[code if code in skipped else "unavailable"] += 1
        return False

    pending = [k for k in goals if not covered[k]]
    skipped["skill"] += sum(covered[k] >= rules["max_questions_per_skill"] for k in goals)
    for key in sorted(pending, key=lambda k: not needs_written(k)):
        if len(selected) >= rules["question_count"]:
            break
        if not covered[key]:
            choose(key, variant=False)
    # One extra per weak target per pass. The quota counts the existing basket too.
    if rules["max_questions_per_skill"] > 1:
        while len(selected) < rules["question_count"]:
            before = len(selected)
            for key in goals:
                if len(selected) >= rules["question_count"]:
                    break
                if 0 < covered[key] < rules["max_questions_per_skill"]:
                    choose(key, variant=True)
            if len(selected) == before:
                break
    additions.sort(key=lambda a: cache[a["question_id"]]["difficulty"])
    return additions
