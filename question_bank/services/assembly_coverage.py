"""Aggregate one class matching pass across the loss items selected by the teacher."""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, field, replace

from question_bank.recommendation.personalized import (
    PersonalizedRecommendationConfig,
    _aligned_exam_source,
    _exam_ref_key,
    _is_written_question,
    resolve_practice_scope,
)
from question_bank.services.assembly_optimizer import Coverage
from question_bank.services.assembly_ranking import (
    _cause_score,
    read_ranking_batch,
    source_signals,
    step_hits,
)
from question_bank.taxonomy.curriculum_catalog import curriculum_volume


@dataclass
class DraftPool:
    metrics: dict = field(default_factory=dict)
    by_target: dict[str, dict[int, tuple[Coverage, str]]] = field(default_factory=dict)
    # Kept only in the in-process metrics cache. Never serialize pupil masks to the client.
    fit_by_question: dict[int, int] = field(default_factory=dict, repr=False)

    def preview(self, basket, replacements):
        """Count distinct remediation fits, including the loss of a replaced question."""
        def covered(except_id=None):
            mask = 0
            for qid in basket:
                if qid != except_id:
                    mask |= self.fit_by_question.get(qid, 0)
            return mask

        bases = {qid: covered(qid) for qid in {None, *replacements.values()}}
        return {
            "current": bases[None].bit_count(),
            "after": {qid: (bases[removed] | self.fit_by_question.get(qid, 0)).bit_count()
                      for qid, removed in replacements.items()},
        }

    def select(self, ordered_keys, basket):
        """Apply left-pane filters to additions, without losing the existing basket's coverage."""
        keys = self.by_target if ordered_keys is None else dict.fromkeys(ordered_keys)
        choices, sources = {}, {}
        for key in dict.fromkeys([*keys, *self.by_target]):
            for i, (item, source) in self.by_target.get(key, {}).items():
                if key not in keys and i not in basket:
                    continue
                previous = choices.get(i, Coverage())
                if not previous.fit or previous.quality < item.quality:
                    sources[i] = source
                choices[i] = previous.merge(item)._replace(quality=max(previous.quality, item.quality))
        return choices, sources


@dataclass
class _Target:
    attempted: int = 0
    avoidable: int = 0
    eligible: int = 0
    eligible_avoidable: int = 0
    steps: dict = field(default_factory=lambda: defaultdict(int))
    causes: Counter = field(default_factory=Counter)
    sources: dict = field(default_factory=dict)

    def loss_counts(self):
        return {"attempted_loss_student_count": self.attempted.bit_count(),
                "avoidable_loss_count": self.avoidable.bit_count()}


def _loss_targets(questions, losses, bits):
    targets = {}
    for k, originals in questions.items():
        target = targets[k] = _Target()
        for q in originals:
            loss = losses.get((q["session_id"], q["question_id"]))
            if not loss:
                continue
            target.attempted |= sum(bits.get(s, 0) for s in loss.attempted)
            target.avoidable |= sum(bits.get(s, 0) for s in loss.avoidable)
            target.sources[str(q["session_id"]), q["question_id"]] = (q, loss)
    return targets


def exam_loss_counts(questions, losses):
    """Deduplicate class losses without loading mastery or matching a single candidate."""
    students = {s for loss in losses.values() for s in loss.attempted}
    bits = {s: 1 << i for i, s in enumerate(students)}
    return {key: target.loss_counts() for key, target in _loss_targets(questions, losses, bits).items()}


def _targets(questions, losses, bits, mastery, diagnosis, *, metrics_only):
    targets = _loss_targets(questions, losses, bits)
    frozen = diagnosis.get("_exam_source_metadata") or {}
    for (s, key), row in mastery.items():
        if s not in bits or key not in targets:
            continue
        target = targets[key]
        for ref in row.get("source_question_refs", ()):
            identity = _exam_ref_key(ref)
            if ref.get("source_kind") == "training" or identity not in target.sources:
                continue
            _, loss = target.sources[identity]
            obs = ref.get("assessment") or {}
            if (s not in loss.attempted or obs.get("eligible") is False or obs.get("loss_scope") == "local_only"
                    or obs.get("granularity") not in ("part", "step") or float(obs.get("evidence_weight", 1) or 0) < .999
                    or ref.get("score_awarded") is None or ref["score_awarded"] >= (ref.get("full_score") or 0)):
                continue
            target.eligible |= bits[s]
            if metrics_only:
                continue
            if s in loss.avoidable:
                target.eligible_avoidable |= bits[s]
            source = frozen.get(identity[0], {}).get(identity[1])
            if not source or not _aligned_exam_source(ref, source):
                continue
            enriched = {**ref, "task_evidence_version_matches": True,
                        "practice_observations_by_key": source.get("practice_observations_by_key", {})}
            steps, causes, _ = source_signals({(s, key): {"source_question_refs": [enriched]}}, source)
            target.causes.update(causes)
            for term in steps[key]:
                target.steps[term] |= bits[s]
    return targets


def _quality(batch, target, ids):
    """Weight source similarities by attempted losses. Keep source attribution for the basket."""
    scores = Counter()
    most_similar = {}
    topic = set()
    total = 0
    comparisons = {}
    for q, loss in target.sources.values():
        n = len(loss.attempted)
        if not n:
            continue
        total += n
        source = q.get("bank_question_id")
        if source not in comparisons:
            comparisons[source] = batch.similarities(ids, source)
        signals = comparisons[source]
        for i in ids:
            signal = signals.get(i, {})
            similarity = signal.get("final", 0)
            scores[i] += n * similarity
            if any(signal.get(f) for f in ("method", "model", "topic")):
                topic.add(i)
            if i not in most_similar or similarity > most_similar[i][0]:
                most_similar[i] = similarity, q["key"]
    return {i: (scores[i] / max(total, 1), i in topic, batch.frequencies.get(i) or 0,
                i in batch.checked, most_similar[i][1]) for i in ids}


def build_draft_pool(module, diagnosis, published, recent, questions, losses, *,
                     volume_id, chapter_id, progress, rules, metrics_only=False):
    volume = curriculum_volume(volume_id=volume_id)
    scope = tuple(c["knowledge_id"] for c in volume["chapters"] if c["id"] == chapter_id) if volume else ()
    if not volume or (chapter_id and not scope):
        raise ValueError("Chapter is outside teaching term")
    config = resolve_practice_scope(PersonalizedRecommendationConfig(
        scope_keys=scope, curriculum_volume_id=volume_id, difficulty_max=rules["difficulty_max"],
        purpose=rules["purpose"], recent_activity_count=rules["recent_activity_count"],
        teaching_progress_chapter_id=progress), diagnosis, module.current_knowledge)
    config = replace(config, paper_mode="shared", target_keys=tuple(questions))
    students = {str(p["student_id"]): p for p in diagnosis["students"]}
    bits = {s: 1 << i for i, s in enumerate(sorted(students))}
    mastery = module._mastery_snapshot(diagnosis, calculated=published, target_keys=tuple(questions))
    targets = _targets(questions, losses, bits, mastery, diagnosis, metrics_only=metrics_only)
    # Keep the entire class for progress, reference levels and recent originals.
    # Only pupils with an eligible loss can contribute a fit.
    participants = None
    if metrics_only:
        eligible = 0
        for target in targets.values():
            eligible |= target.eligible
        participants = frozenset(s for s, bit in bits.items() if bit & eligible)
    pools = {}
    if participants is None or participants:
        pools = module.evaluate_candidates(
            diagnosis=diagnosis, config=config, recent=recent, excluded=set().union(*recent.values()),
            core_only=True, mastery=mastery, student_ids=participants,
            _assembly_window="", _borrow_inputs=True)["pools"]
    fits, cores, weights = defaultdict(Counter), defaultdict(Counter), defaultdict(Counter)
    descriptors = {}
    for s, entries in pools.items():
        for entry in entries:
            key, candidate = entry["key"], entry["candidate"]
            if (key not in targets or entry["practice_purpose"] != "remediation"
                    or entry["selection_kind"] != "direct" or not targets[key].eligible & bits[s]
                    or not candidate["difficulty"] or candidate["difficulty"] > config.difficulty_max):
                continue
            i = candidate["question_id"]
            descriptors[i] = candidate
            fits[key][i] |= bits[s]
            if metrics_only:
                continue
            weights[key][i] += entry["fit_weight"]
            if entry["fit_weight"] == 1:
                cores[key][i] |= bits[s]

    pool = DraftPool()
    for key, target in targets.items():
        matching = fits[key]
        if metrics_only:
            for qid, mask in matching.items():
                pool.fit_by_question[qid] = pool.fit_by_question.get(qid, 0) | mask
        max_fit = max((mask.bit_count() for i, mask in matching.items()
                       if rules["max_written_questions"] or not _is_written_question(descriptors[i])), default=0)
        pool.metrics[key] = {**target.loss_counts(), "max_fit_count": max_fit}
    if metrics_only or not descriptors:
        return pool

    tiers = diagnosis.get("_exam_standing_tiers") or {}
    upper = sum(bits[s] for s, p in students.items() if (
        p.get("exam_standing_tier") or tiers.get(s) or ((p.get("standing") or {}).get("semester") or {}).get("tier")
    ) in {"upper", "top"})
    sources = {q["bank_question_id"] for k, target in targets.items() if fits[k]
               for q, loss in target.sources.values() if loss.attempted and q.get("bank_question_id")}
    batch = read_ranking_batch(module, volume_id, set(descriptors), sources)
    for key, target in targets.items():
        matching = fits[key]
        if not matching:
            continue
        quality = _quality(batch, target, set(matching))
        pool.by_target[key] = {}
        for i, mask in sorted(matching.items()):
            q = descriptors[i]
            direct = 0
            for term in step_hits(q, [key], {key: target.steps}):
                direct |= target.steps[term]
            direct &= mask
            similarity, topic, frequency, checked, source = quality[i]
            shenzhen = (q.get("exam_reference") or {}).get("status") == "matched"
            affinity = (.40 * shenzhen + .20 * frequency + .25 * similarity + .15 * _cause_score(q, target.causes))
            quality_score = round(1000 * (.35 * bool(direct) + .10 * topic + .05 * checked + .5 * affinity)
                                  + 100 * weights[key][i] / max(1, target.attempted.bit_count()))
            item = Coverage(mask, mask & target.eligible_avoidable, direct, cores[key][i],
                            mask & upper if q["difficulty"] >= 4.5 else 0, quality_score)
            pool.by_target[key][i] = item, source
    return pool
