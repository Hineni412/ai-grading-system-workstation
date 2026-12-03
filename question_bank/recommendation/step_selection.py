"""Compare complete personal papers at fixed length and weak-type coverage."""
from collections import Counter
from dataclasses import dataclass
from statistics import median


@dataclass
class StepSlot:
    entry: dict
    group: list
    typ: str
    needs: set
    steps: frozenset
    written: bool
    observed_step: bool

    @property
    def question(self):
        return self.entry["candidate"]

    @property
    def qid(self):
        return self.question["question_id"]

    @property
    def difficulty(self):
        return self.question["difficulty"]

    @property
    def purpose(self):
        return self.entry["practice_purpose"]


def _exchange(original, candidates, losses, foundation, rules, can_insert, *, prefer_steps):
    paper = original.copy()
    ids = {v.qid for v in paper}
    coverage = Counter(key for v in paper for key in v.needs)
    types = Counter(v.typ for v in paper if v.typ in losses)
    skills = {(v.typ, key) for v in paper for key in v.steps}
    written = sum(v.written for v in paper)
    written_limit = rules.max_written_questions if prefer_steps else written
    levels = [v.difficulty for v in paper]
    low, high, middle = min(levels), max(levels), median(levels)
    for i, old in enumerate(original):
        if old.steps or old.observed_step or old.purpose != "remediation" or old.entry.get("local_practice"):
            continue
        unique_needs = {k for k in old.needs if coverage[k] == 1}
        topics = set(old.entry.get("matched_topic_keys", ()))
        choices = []
        for new in candidates:
            if new.qid in ids or not low <= new.difficulty <= high or (foundation and new.difficulty > old.difficulty):
                continue
            if not unique_needs <= new.needs or (types[old.typ] == 1 and old.typ != new.typ):
                continue
            if not prefer_steps and (abs(new.difficulty - old.difficulty) > .500001
                                     or not topics.issubset(new.entry.get("matched_topic_keys", ()))):
                continue
            if old.entry.get("practice_role") == "full_response" and new.entry.get("practice_role") != "full_response":
                continue
            if written - old.written + new.written <= written_limit:
                choices.append(new)
        if not choices:
            continue
        kept = [v.question for j, v in enumerate(paper) if j != i]
        def rank(new):
            return (new.typ != old.typ, all((new.typ, key) in skills for key in new.steps),
                    abs(new.difficulty - old.difficulty), -len(new.steps), new.qid)
        for new in sorted(choices, key=rank):
            if prefer_steps and abs(median(levels[:i] + [new.difficulty] + levels[i+1:]) - middle) > .500001:
                continue
            if can_insert(new.question, kept):
                ids.remove(old.qid)
                ids.add(new.qid)
                coverage.subtract(old.needs)
                coverage.update(new.needs)
                if old.typ in losses:
                    types[old.typ] -= 1
                types[new.typ] += 1
                skills.update((new.typ, key) for key in new.steps)
                written += int(new.written) - int(old.written)
                levels[i] = new.difficulty
                paper[i] = new
                break
    return paper


@dataclass
class _Coverage:
    purposes: Counter
    needs: set
    types: set
    type_hits: int
    skills: set
    observed_tasks: Counter
    levels: list

    @classmethod
    def of(cls, paper, losses):
        return cls(Counter(v.purpose for v in paper), {k for v in paper for k in v.needs},
                   {v.typ for v in paper if v.typ in losses}, sum(v.typ in losses for v in paper),
                   {(v.typ, k) for v in paper for k in v.steps},
                   Counter(v.entry["key"] for v in paper if v.observed_step), sorted(v.difficulty for v in paper))

    def preserves(self, old, foundation):
        return (self.purposes == old.purposes and self.needs >= old.needs and self.types >= old.types
                and self.type_hits >= old.type_hits and self.skills >= old.skills and self.observed_tasks >= old.observed_tasks
                and self.levels[0] >= old.levels[0] and self.levels[-1] <= old.levels[-1]
                and abs(median(self.levels) - median(old.levels)) <= .500001
                and (not foundation or all(new <= previous for new, previous in zip(self.levels, old.levels))))


def select_step_paper(original, alternatives, preferred, losses, foundation, rules, seen, can_insert):
    """Keep the original unless a valid, equally long paper improves verified step hits."""
    original_ids = {v.qid for v in original}
    if len(preferred) < len(original):
        missing = Counter(v.purpose for v in original) - Counter(v.purpose for v in preferred)
        used = {v.qid for v in preferred}
        for slot in original:
            if missing[slot.purpose] and slot.qid not in used and can_insert(slot.question, [v.question for v in preferred]):
                preferred.append(slot)
                used.add(slot.qid)
                missing[slot.purpose] -= 1
                if len(preferred) == len(original):
                    break
    old = _Coverage.of(original, losses)
    winner = original
    hits = sum(bool(v.steps) for v in original)
    for paper in (_exchange(original, alternatives, losses, foundation, rules, can_insert, prefer_steps=False),
                  _exchange(original, alternatives, losses, foundation, rules, can_insert, prefer_steps=True), preferred):
        if len(paper) != len(original) or any(v.qid in seen and v.qid not in original_ids for v in paper):
            continue
        identities = {v.question.get("duplicate_identity") or v.qid for v in paper}
        count = sum(bool(v.steps) for v in paper)
        if (count > hits and len(identities) == len(original) and _Coverage.of(paper, losses).preserves(old, foundation)):
            winner, hits = paper, count
    return winner
