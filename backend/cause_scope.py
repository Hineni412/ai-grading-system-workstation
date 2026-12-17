"""Read-only exam windows for the results centre. Never join student names."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

from backend.session_analysis import assemble_session_analysis, session_analysis_class_names
from question_bank.taxonomy.curriculum_catalog import curriculum_volume

_LOCAL = timezone(timedelta(hours=8))


def exam_time(value):
    try:
        stamp = datetime.fromisoformat(str(value))
        return stamp.astimezone(_LOCAL) if stamp.tzinfo else stamp.replace(tzinfo=_LOCAL)
    except (TypeError, ValueError, OverflowError):
        return None


@dataclass(frozen=True)
class Exam:
    id: int
    name: str
    volume: str
    time: datetime | None

    @classmethod
    def from_row(cls, row):
        return cls(int(row["id"]), str(row.get("session_name") or "考试"),
                   str(row.get("curriculum_volume_id") or "").strip(), exam_time(row.get("created_at")))

    def info(self):
        volume = curriculum_volume(volume_id=self.volume) if self.volume else None
        return dict(id=self.id, name=self.name, volume=self.volume,
                    order=int(volume["order"]) if volume else 0,
                    date=self.time.isoformat() if self.time else "")


def candidates(current, rows, *, earlier_volumes=False):
    if not current.volume or not current.time:
        return []
    book = curriculum_volume(volume_id=current.volume)
    if not book:
        return []
    result = []
    for row in rows:
        if row.get("is_deleted") or not row.get("has_results", True):
            continue
        other = Exam.from_row(row)
        if (other.id == current.id or not other.volume or not other.time or other.time >= current.time):
            continue
        if earlier_volumes:
            before = curriculum_volume(volume_id=other.volume)
            if (not book or not before or before["textbook_version"] != book["textbook_version"]
                    or int(before["order"]) >= int(book["order"])):
                continue
        elif other.volume != current.volume:
            continue
        result.append(other)
    return sorted(result, key=lambda e: (e.time, e.id), reverse=True)


@dataclass
class Scope:
    current: Exam
    classes: list[str]
    members: dict[int, dict]
    skipped: int
    exams: list[Exam] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def read_data(db, root: Path, sid: int, ids=None):
    """Use the same completeness, final score and attendance checks as the report."""
    single = next(iter(ids)) if ids and len(ids) == 1 else None
    return assemble_session_analysis(db, sid, data_root=root, page_only=True,
                                     include_answer_evidence=True, student_scope_id=single)


def current_scope(db, root, sid, class_name):
    data = read_data(db, root, sid)
    exam = Exam.from_row(db.sessions.get_grading_session(sid))
    selected = [s for s in data.students if not class_name or s.class_name == class_name]
    members = {s.student_id: dict(id=s.student_id, name=s.student_name, group=s.class_name)
               for s in selected if s.student_id > 0}
    skipped = sum(not class_name or row.get("class_name") == class_name for row in data.skipped)
    scope = Scope(exam, session_analysis_class_names(data), members, skipped, [exam])
    if not exam.volume or not curriculum_volume(volume_id=exam.volume):
        scope.warnings.append("本场未指定教材册，仅统计本场。")
    elif not exam.time:
        scope.warnings.append("本场日期不明确，仅统计本场。")
    return scope, data
