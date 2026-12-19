"""Membership is the source of counts. Never put database IDs into the deck."""

from collections import defaultdict
from statistics import mean, median

from backend.cause_analysis import LOST, _groups
from backend.cause_scope import read_data
from backend.error_causes import BLANK, UNKNOWN
from backend.reporting.paper_review import TAIL_SHARE
from backend.session_analysis import BAND_CUTOFFS, student_cell_status

from .stage_materials import short


def classroom(name):
    return name if name.endswith("班") else name + "班"


class Groups:
    def __init__(self, students, single, full):
        self.index = {s.student_id: i for i, s in enumerate(students)}
        self.roster = [
            s.student_name if single else f"{classroom(s.class_name)} · {s.student_name}" for s in students
        ]
        mid = median(s.student_score for s in students)
        self.profiles = [
            {
                "cls": classroom(s.class_name),
                "total": s.student_score,
                "rate": 100 * s.student_score / full,
                "topHalf": s.student_score >= mid or s.student_score * 100 >= 60 * full,
            }
            for s in students
        ]
        self.rates = {}
        self.losses = defaultdict(dict)
        self.topic_cases = []
        self.rows = []
        self.members = {}

    def loss(self, uid, record, blank, tag):
        self.losses[record.question_id][self.index[uid]] = {
            "score": record.score,
            "max": record.max_score,
            "partial": 0 < record.score < record.max_score,
            "blank": blank,
            "tag": "空白" if blank else (tag or "未细分"),
        }

    def standouts(self, qid, records, class_rate, objective):
        if class_rate >= 85:
            return None
        ranking = []
        for uid, record in records.items():
            if record.max_score <= 0:
                continue
            i = self.index[uid]
            profile = self.profiles[i]
            rate = record.score * 100 / record.max_score
            delta = rate - profile["rate"]
            if (
                rate >= (100 if objective else 80)
                and profile["rate"] < 85
                and delta >= 18 - 1e-9
                and rate > class_rate + 10 + 1e-9
            ):
                ranking.append((-round(delta, 9), -record.score, profile["total"], i, rate))
        if not ranking:
            return None
        # Preserve the merit order independently of the deduplicated, roster-ordered cohorts.
        rates = {i: rate for _, _, _, i, rate in sorted(ranking)}
        self.rates[qid] = rates
        self.rows.append({"count": len(rates), "people": list(rates)})
        return len(self.rows) - 1

    def classroom_data(self):
        return {
            "roster": self.roster,
            "profiles": self.profiles,
            "standoutRates": self.rates,
            "losses": self.losses,
            "topicCases": self.topic_cases,
        }

    def __call__(self, ids):
        key = tuple(sorted({self.index[i] for i in ids}))
        if key not in self.members:
            self.members[key] = len(self.rows)
            self.rows.append({"count": len(key), "people": list(key)})
        return self.members[key]


def overview(db, root, analysis, data, students, groups):
    totals = {s.student_id: s.student_score for s in students}
    full = data.full_score
    by_class, bands = defaultdict(list), defaultdict(list)
    for s in students:
        by_class[s.class_name].append(s.student_id)
        cutoff = next((n for n in BAND_CUTOFFS if totals[s.student_id] * 100 >= full * n), 0)
        bands[cutoff].append(s.student_id)
    classes = [
        {"name": classroom(key), "avg": round(mean(totals[i] for i in ids), 1), "group": groups(ids)}
        for key, ids in sorted(by_class.items())
    ]
    gap = max(c["avg"] for c in classes) - min(c["avg"] for c in classes)
    # Mirror paper_review.time_fit, retaining the actual middle-half and tail cohorts.
    ranked = sorted(students, key=lambda s: s.student_score)
    n = len(ranked)
    middle = ranked[n // 4 : n - n // 4]
    tail = []
    for s in middle:
        records = {r.question_id: r for r in s.records}
        run = 0
        for q in reversed(data.questions):
            record = records.get(q.question_id)
            if not record or student_cell_status(record) != "blank":
                break
            run += q.max_score
        if run >= full * TAIL_SHARE:
            tail.append(s.student_id)

    prior, praise = None, []
    for paper in analysis.papers[1:]:
        previous = read_data(db, root, paper.id)
        if not previous.full_score:
            continue
        old = {
            s.student_id: s.student_score / previous.full_score
            for s in previous.students
            if s.student_id in totals
        }
        if not old:
            continue
        delta = mean(totals[i] / full - rate for i, rate in old.items())
        prior = {"sid": paper.id, "delta": round(delta * 100, 1), "group": groups(old)}
        for threshold in (85, 60):
            crossed = {i for i, rate in old.items() if rate * 100 < threshold <= totals[i] / full * 100}
            if crossed:
                praise.append({"label": f"跨过 {threshold}% 线", "group": groups(crossed)})
                break
        break

    result = {
        "avg": round(mean(totals.values()), 1),
        "median": round(median(totals.values()), 1),
        "full": full,
        "group": groups(totals),
        "classes": classes,
        "gap": round(gap, 1),
        "prior": prior,
        "bands": [{"low": cut, "group": groups(bands[cut])} for cut in BAND_CUTOFFS],
        "middle": groups(s.student_id for s in middle),
        "tail": groups(tail),
    }
    return result, praise


def v4(analysis, groups, assets):
    """Use exactly the current V4 loss, recurrence, conflict and improvement sets."""
    topics, improvements = [], defaultdict(set)
    by_question = defaultdict(list)
    axes = {}
    for axis in ("skill", "kind"):
        rows = []
        index = analysis.index(axis)
        for row in analysis.rows(axis):
            events = index[row["key"]]
            ids = _groups(events, analysis.current.id)
            assert all(len(ids[k]) == n for k, n in row["counts"].items())
            title = assets.text(row["name"])
            if axis == "skill":
                for uid in ids["better"]:
                    improvements[uid].add(row["key"])
            if title in (UNKNOWN, BLANK, "做了一半没做完", ""):
                continue
            cells = defaultdict(set)
            for e in events:
                if e["exam"] == analysis.current.id and e["state"] == LOST:
                    cells[e["q"]].add(e["uid"])
            for key, members in cells.items():
                by_question[key].append((axis, title, members))
            if len(cells) < 2:
                continue
            top = sorted(cells, key=lambda q: -len(cells[q]))[:3]
            rows.append(
                {
                    "_cases": cells,
                    "axis": axis,
                    "title": title,
                    "lost": groups(ids["all"]),
                    "repeat": groups(ids["repeat"]),
                    "again": groups(ids["again"]) if row["comparable"] else None,
                    "cells": [{"q": q, "group": groups(cells[q])} for q in top],
                }
            )
        axes[axis] = rows

    for axis in ("skill", "kind", "kind", "skill"):
        item = next((r for r in axes[axis] if r not in topics), None)
        if item:
            topics.append(item)
        if len(topics) == 3:
            break
    for topic in topics:
        # Keep every contributing question, including those outside the three examples.
        cases = defaultdict(list)
        for qid, members in topic.pop("_cases").items():
            for uid in members:
                cases[groups.index[uid]].append(qid)
        groups.topic_cases.append(cases)
        caption = short(topic["title"], 21)
        topic["lead"] = (
            f"把这几题并排看，哪一步都要用到「{caption}」？"
            if topic["axis"] == "skill"
            else f"换了题面，「{caption}」最早会在哪一行出现？"
        )
    for items in by_question.values():
        items.sort(key=lambda item: (item[0] != "kind", -len(item[2])))
    return topics, by_question, improvements


def highlights(students, questions, improvements, stars, groups, praise):
    if improvements:
        best = max(map(len, improvements.values()))
        winners = {uid for uid, keys in improvements.items() if len(keys) == best}
        praise.append(
            {"label": f"V4 改善榜 · {best} 项", "group": groups(winners), "all": groups(improvements)}
        )
    totals = {s.student_id: s.student_score for s in students}
    mid = median(totals.values())
    for q in sorted(questions, key=lambda q: q["rate"]):
        if q["rate"] > 60:
            break
        winners = {
            s.student_id
            for s in students
            if totals[s.student_id] < mid
            and any(r.question_id == q["id"] and r.score >= r.max_score > 0 for r in s.records)
        }
        if winners:
            praise.append({"label": f"黑马满分 · {q['label']}", "group": groups(winners)})
            break
    if stars:
        praise.append({"label": "另解达人", "group": groups(stars)})
    if not praise:
        praise.append(
            {
                "label": "本场最高分",
                "group": groups(i for i, n in totals.items() if n == max(totals.values())),
            }
        )
