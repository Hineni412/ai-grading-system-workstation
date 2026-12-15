"""Class assembly peer comparisons. No scores from the exam being labelled enter its prior."""
from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone
from itertools import groupby
from statistics import mean


@dataclass(frozen=True)
class ItemLoss:
    attempted: frozenset[str] = frozenset()
    avoidable: frozenset[str] = frozenset()
    low_confidence: frozenset[str] = frozenset()

    def selected(self, roster):
        return ItemLoss(self.attempted & roster, self.avoidable & roster, self.low_confidence & roster)


def _time(value):
    try:
        stamp = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    return stamp if stamp.tzinfo else stamp.replace(tzinfo=timezone.utc)


def _compare(answers, prior):
    lost = frozenset(s for s, full in answers.items() if not full)
    high, low = set(), set()
    peers = [(s, prior[s], full) for s, full in answers.items() if s in prior]
    for student in lost.intersection(prior):
        rank = prior[student]
        near = sorted((abs(rank - p), full) for s, p, full in peers
                      if s != student and abs(rank - p) <= .20 + 1e-12)
        if len(near) < 8:
            continue
        if len(near) > 20:
            boundary = near[19][0]
            near = [row for row in near if row[0] <= boundary + 1e-12]
        if 5 * sum(full for _, full in near) >= 3 * len(near):
            (high if len(near) >= 12 else low).add(student)
    return ItemLoss(lost, frozenset(high), frozenset(low))


def compare_exams(dates, scores, attempts):
    """Rank valid exams across all attendees, compare only valid answers to the same item."""
    totals = defaultdict(lambda: defaultdict(list))
    for (session, _), rows in scores.items():
        for student, pair in rows.items():
            totals[session][student].append(pair)
    items = defaultdict(dict)
    for (session, item), answers in attempts.items():
        items[session][item] = answers
    result = {}
    history = defaultdict(list)
    dated = []
    for session, date in dates.items():
        stamp = _time(date)
        if stamp is None:
            for item, answers in items[session].items():
                result[session, item] = _compare(answers, {})
        else:
            dated.append((stamp, session))
    for _, group in groupby(sorted(dated), key=lambda pair: pair[0]):
        # Simultaneous exams share the same strictly earlier history.
        prior = {s: mean(ranks[-3:]) for s, ranks in history.items()}
        for _, session in group:
            for item, answers in items[session].items():
                result[session, item] = _compare(answers, prior)
            rates = {s: sum(x for x, _ in rows) / sum(m for _, m in rows)
                     for s, rows in totals[session].items() if len(rows) >= 8}
            ordered = sorted(rates.values())
            for s, rate in rates.items():
                history[s].append((bisect_left(ordered, rate) + bisect_right(ordered, rate))
                                  / (2 * len(ordered)))
    return result
