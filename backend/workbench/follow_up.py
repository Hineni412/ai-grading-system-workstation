"""只对照上次考试直接关联的关键步骤，不把未交卷、未判定或冲突记录当作未达成。"""
from __future__ import annotations

from datetime import timedelta, timezone
from pathlib import Path

from question_bank.current_knowledge import CurrentKnowledgeResolver
from question_bank.mastery.current import CurrentMasteryCalculator, _parse_datetime


def training_follow_up(exam: dict, facts: list[dict], bank: Path | None,
                       resolver: CurrentKnowledgeResolver | None) -> list[dict]:
    links = {(r["student_id"], r["skill"]["key"]) for r in facts if r["skill"]}
    start = _parse_datetime(exam.get("created_at"))
    volume = exam.get("curriculum_volume_id")
    if not links or not volume or start is None or not bank or resolver is None:
        return []

    observations = CurrentMasteryCalculator(bank, resolver).training_observations(
        exclude_evidence_ids=frozenset(),
        allowed_student_ids=frozenset(str(sid) for sid, _ in links),
        curriculum_volume_id=volume,
        semester_session_ids=frozenset({int(exam["id"])}),
    )
    result = []
    for sid, key in sorted(links):
        usable = [r for r in observations.get((str(sid), key), ())
                  if r.occurred_at and r.occurred_at > start and r.total_points == 1
                  and r.achieved_points in (0, 1)]
        if not usable:
            continue
        latest = max(r.occurred_at for r in usable)
        states = {bool(r.achieved_points) for r in usable if r.occurred_at == latest}
        if len(states) == 1:
            result.append({"student_id": sid, "skill": key, "met": states.pop(),
                           "date": latest.astimezone(timezone(timedelta(hours=8))).date().isoformat()})
    return result
