"""Class-only ranking signals from the published local question bank."""
from __future__ import annotations

import json
from collections import Counter, defaultdict
from dataclasses import dataclass, replace
from math import log
from statistics import mean, median

from question_bank.recommendation.personalized import (
    _is_written_question,
    _loss_practice_parts,
    _single_practice_task,
    paper_similarity_allowed,
)
from question_bank.services.question_projection import attach_projection
from question_bank.services.question_read_service import _read_connection
from question_bank.services.similar_question_ranker import (
    WEIGHTED_TAGS,
    SimilarityRules,
    _stored_question,
)


@dataclass
class RankingBatch:
    questions: dict
    frequencies: dict
    checked: set

    def similarities(self, ids, source_id):
        if source_id not in self.questions:
            return {}
        # Keep IDF local to this target and this source, never the entire batch.
        questions = {i: self.questions[i] for i in ids | {source_id} if i in self.questions}
        idf = {}
        for dim in WEIGHTED_TAGS:
            counts = Counter(t for q in questions.values() for t in q.tags.get(dim, ()))
            idf[dim] = {t: 1 + log((len(questions) + 1) / (n + 1)) for t, n in counts.items()}
        rules = SimilarityRules(idf)
        return {qid: rules.components(questions[source_id], q) for qid, q in questions.items()}


def read_ranking_batch(module, volume, ids, source_ids):
    """One read snapshot and one data query, including older optional projections."""
    result = RankingBatch({}, {}, set())
    if not ids:
        return result
    with _read_connection(module.db_path) as bank:
        attach_projection(bank, module.db_path, module.data_root)
        available = {row[0] for row in bank.execute("SELECT name FROM proj.sqlite_master WHERE type='table'")}
        fields = ["w.value AS question_id", "p.evidence_version_id", "p.teacher_versions"]
        joins = ["LEFT JOIN proj.question_projection p ON p.question_id=w.value"]
        params = [json.dumps(sorted(ids | source_ids))]
        frequency = "question_exam_frequency" in available
        similarity = bool(source_ids) and "similarity_question" in available
        if frequency:
            fields.extend(("f.midterm", "f.final"))
            joins.append("LEFT JOIN proj.question_exam_frequency f ON f.question_id=w.value AND f.volume_id=?")
            params.append(volume)
        if similarity:
            fields.extend(("s.tags", "s.parts", "s.difficulty", "q.id AS live_id", "q.question_text"))
            joins.extend(("LEFT JOIN proj.similarity_question s ON s.question_id=w.value",
                          "LEFT JOIN questions q ON q.id=s.question_id"))
        sql = f"SELECT {', '.join(fields)} FROM json_each(?) w {' '.join(joins)}"
        for row in bank.execute(sql, params):
            i = row["question_id"]
            versions = row["teacher_versions"]
            if versions and versions != "[]" and row["evidence_version_id"] in json.loads(versions):
                result.checked.add(i)
            if frequency:
                levels = [v for v in (row["midterm"], row["final"]) if v is not None]
                if levels:
                    result.frequencies[i] = mean(levels)
            if similarity and row["live_id"] is not None:
                result.questions[i] = replace(_stored_question(row), text=row["question_text"] or "")
    return result


def ranking_signals(module, volume, ids, source_id):
    batch = read_ranking_batch(module, volume, ids, {source_id} if source_id else set())
    return batch.similarities(ids, source_id), batch.frequencies, batch.checked


def source_signals(mastery, frozen):
    """Count each student's observed causes once, using only aligned failed points."""
    steps = defaultdict(set)
    causes = Counter()
    seen = set()
    written = False
    by_point = frozen.get("frozen_step_keys") or {}
    for (sid, key), target in sorted(mastery.items()):
        for ref in target.get("source_question_refs", ()):
            for cause in ref.get("causes", ()):
                if cause.get("pattern_status") in {"rejected", "merged"}:
                    continue
                for field in ("standard_cause_id", "pattern", "category"):
                    value = cause.get(field)
                    if value and (sid, field, value) not in seen:
                        causes[field, value] += 1
                        seen.add((sid, field, value))
            if not frozen or not ref.get("task_evidence_version_matches"):
                continue
            assessment = ref.get("assessment") or {}
            if assessment.get("eligible") is False or assessment.get("loss_scope") == "local_only":
                continue
            written |= _is_written_question(ref)
            observed = assessment.get("point_observations") or []
            for part in _loss_practice_parts(ref, key):
                written |= part.get("response_mode") == "process_required"
                failed = set(part.get("loss_point_ids", ()))
                for point in part.get("evidence_points", ()):
                    pid = point.get("evidence_point_id")
                    if not observed or pid in failed:
                        steps[key].update(k for k in by_point.get(pid, ()) if k.startswith("sk_"))
    return steps, causes, written


def step_hits(candidate, keys, steps):
    # Never promote whole-question tags, supporting links or an unrelated part.
    return {term for key in keys if steps.get(key)
            for part in candidate.get("practice_observations_by_key", {}).get(key, ())
            for point in part.get("evidence_points", ())
            for term in point.get("task_terms", ()) if term in steps[key]}


def _cause_score(candidate, causes):
    for field, weight in (("standard_cause_id", 1.), ("pattern", .85), ("category", .5)):
        common = [value for (kind, value), _ in causes.most_common() if kind == field][:2]
        if common and any(p.get(field) in common for p in candidate.get("error_patterns", ())):
            return weight
    return 0.


def filter_reason(candidate, *, relative, source_level, single, shenzhen, entrance):
    if relative and source_level is not None:
        delta = candidate["difficulty"] - source_level
        relation = "easier" if delta < -.8 else "harder" if delta > .8 else "similar"
        if relation != relative:
            return "relative"
    status = (candidate.get("exam_reference") or {}).get("status")
    if single and not _single_practice_task(candidate):
        return "single"
    if shenzhen and status != "matched":
        return "shenzhen"
    if entrance and status in (None, "ordinary"):
        return "entrance"
    return ""


def rank_candidate(item, members, *, steps, causes, written, focused, similarity, frequency, checked, resolver, class_size):
    entries = list(members.values())
    candidate = entries[0]["candidate"]
    status = (candidate.get("exam_reference") or {}).get("status")
    item.update(shenzhen=status == "matched", entrance=status not in (None, "ordinary"),
                exam_frequency=frequency, teacher_checked=checked)
    topics = {k for e in entries for k in e.get("matched_topic_keys", ())}
    hits = step_hits(candidate, item["target_keys"], steps)
    if focused:
        if hits or item["task_labels"]:
            tier, label = 1, "直击失分步骤"
            names = [node.display_name.split("｜")[-1] for k in sorted(hits) if (node := resolver.node(k))]
            item["task_labels"] = list(dict.fromkeys([*names, *item["task_labels"]]))[:2]
            reason = "判定点与原题冻结步骤一致" if hits else "与原题失分小问的作答任务一致"
        elif topics or similarity.get("method") or similarity.get("model"):
            tier, label = 2, "同题型精练"
            reason = "命中相同细知识点" if topics else "共有解题方法或模型"
        else:
            tier, label = 3, "同题型变式"
            reason = "练习相同目标，未确认相同步骤"
        item.update(match_tier=tier, match_label=label, match_reason=reason)
    else:
        tier = item["match_level"]
    # A full-class coverage difference of about ten percentage points
    # outweighs the secondary signals. Each learner contributes only once.
    coverage = sum(e["fit_weight"] * (1 if e["practice_purpose"] == "remediation" else .2)
                   for e in entries) / max(1, class_size)
    affinity = (.04 * item["shenzhen"] + .02 * (frequency or 0)
                + .025 * similarity.get("final", 0) + .015 * _cause_score(candidate, causes))
    return (tier, not bool(hits), not bool(topics), written and not _is_written_question(candidate),
            -round(coverage + affinity, 8), median(e["distance"] for e in entries),
            -mean(e["preference"] for e in entries), item["question_id"])


def fold_similar(candidates, descriptors, ranks):
    """Retain ranked variants so the basket can promote an available member."""
    groups = []
    for item in sorted(candidates, key=lambda c: ranks[c["question_id"]]):
        for group in groups:
            if not paper_similarity_allowed(descriptors[item["question_id"]], [descriptors[group[0]["question_id"]]]):
                group.append(item)
                break
        else:
            groups.append([item])
    folded, variants = [], []
    for group in groups:
        group.sort(key=lambda c: (ranks[c["question_id"]][:4], not c["teacher_checked"],
                                  -(c["exam_frequency"] or 0), ranks[c["question_id"]]))
        head, *tail = group
        head["similar_question_ids"] = [v["question_id"] for v in tail]
        folded.append(head)
        variants.extend(tail)
    folded.sort(key=lambda c: ranks[c["question_id"]])
    return folded, variants
