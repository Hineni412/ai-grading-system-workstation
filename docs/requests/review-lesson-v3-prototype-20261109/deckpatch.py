"""Process-local monkeypatches for the v3 prototype (never touches formal code).

- Sort each grading cause's evidence by group size (teacher_confirmed tie-break)
  before the formal attach_error_cards runs, so the representative transcript
  is the most common wrong answer rather than the first/teacher entry.
- _cause_transcript picks the first evidence entry with a non-empty
  student_answer (the most common one after the sort above).
- After attachment, reorder each real card's samples so the picked group's
  students come first.
"""
from __future__ import annotations

import re

import backend.review_lessons.deck as _deck_mod
import backend.review_lessons.errors as _errors_mod
from backend.reporting.analysis_report_exporter import _report_inline_math

_orig_attach = _deck_mod.attach_error_cards


def _sort_cause_evidence(qpage):
    for cause in qpage.get("causes") or ():
        ev = cause.get("evidence")
        if isinstance(ev, list):
            ev.sort(key=lambda e: (-len(e.get("student_ids") or []),
                                   0 if e.get("teacher_confirmed") else 1))


def _cause_transcript(cause):
    entries = [e for e in cause.get("evidence") or ()
               if str(e.get("student_answer") or "").strip()]
    if not entries:
        return ""
    picked = entries[0]
    cause["_picked_student_ids"] = set(picked.get("student_ids") or ())
    return _report_inline_math(str(picked.get("student_answer") or ""))


_errors_mod._cause_transcript = _cause_transcript


def _attach_error_cards(item, ctx):
    _sort_cause_evidence(ctx["qpage"])
    _orig_attach(item, ctx)
    label_of = ctx["label_of"]
    picked = {}
    for i, cause in enumerate(ctx["qpage"].get("causes") or ()):
        sids = cause.get("_picked_student_ids")
        if sids:
            picked[f"::cause{i}$"] = {label_of(s) for s in sids}
    if not picked:
        return
    cards = [e for p in item["parts"] for s in p["steps"] for e in s["errors"]]
    cards += list(item["errors_unplaced"])
    for ec in cards:
        if ec.get("predicted") or not ec.get("transcript_html"):
            continue
        for pattern, labels in picked.items():
            if re.search(pattern, str(ec.get("id") or "")):
                ec["samples"].sort(key=lambda s: 0 if s.get("label") in labels else 1)
                break


_deck_mod.attach_error_cards = _attach_error_cards
