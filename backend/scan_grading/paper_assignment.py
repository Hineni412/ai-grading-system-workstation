"""Correct a graded paper's owner without discarding its paid grading evidence."""
from __future__ import annotations

import json
import os
from contextlib import closing
from datetime import datetime
from pathlib import Path

from backend.file_access import ControlledFileForbidden, stored_file_location
from backend.repositories.papers import DISCARDED_PAPER_KEY_PREFIX
from path_manager import resolve_stored_file_path


class PaperAssignmentError(ValueError):
    pass


_DISCARDED_JOIN = (
    "LEFT JOIN app_settings discarded ON discarded.setting_key = ? || p.session_id || ':' || p.id"
)


def _graded_paper_assignments(conn, session_id: int) -> list[dict]:
    return [dict(row) for row in conn.execute(
        f"""SELECT p.id AS paper_id, p.front_image, p.back_image, p.student_id, p.match_status,
                   s.name AS student_name, discarded.setting_key IS NOT NULL AS discarded
            FROM exam_papers p LEFT JOIN students s ON s.id=p.student_id
            {_DISCARDED_JOIN}
            WHERE p.session_id=? AND p.processing_status='graded' ORDER BY p.id""",
        (DISCARDED_PAPER_KEY_PREFIX, session_id),
    )]


def graded_paper_assignments(db, session_id: int) -> list[dict]:
    with closing(db._connect()) as conn:
        return _graded_paper_assignments(conn, session_id)


def assignment_revision(conn) -> int:
    row = conn.execute("SELECT version FROM data_versions WHERE domain='results'").fetchone()
    return int(row[0]) if row else 0


def corrected_scan_decisions(
    analysis: dict, decisions: list[dict], assignments: list[dict], *, data_root: Path,
) -> list[dict]:
    """Keep the DB owner authoritative when old OCR/manual snapshots are reused."""
    if not assignments:
        return list(decisions)
    root = data_root.resolve()
    normalized: dict[str, str] = {}

    def key(path: object) -> str:
        if not path:
            return ""
        raw = str(path)
        if raw in normalized:
            return normalized[raw]
        try:
            path = stored_file_location(path, root=root, data_root=root)
        except ControlledFileForbidden:
            pass
        normalized[raw] = os.path.normcase(os.path.normpath(str(path)))
        return normalized[raw]

    # Imported scores have no paper images; an empty path is not a paper identity.
    by_front = {key(row["front_image"]): row for row in assignments
                if str(row.get("front_image") or "").strip()}
    result = dict(enumerate(decisions))
    fields = ("group_front_image", "issue_front_image")
    by_target: dict[str, dict[str, list[int]]] = {field: {} for field in fields}
    for index, decision in result.items():
        for field in fields:
            by_target[field].setdefault(key(decision.get(field)), []).append(index)
    next_index = len(result)
    for kind, items in (("group", analysis.get("groups", [])), ("issue", analysis.get("issues", []))):
        for item in items:
            front_key = key(item.get("front_image"))
            paper = by_front.get(front_key)
            if paper is None:
                continue
            field = "group_front_image" if kind == "group" else "issue_front_image"
            for index in by_target[field].pop(front_key, []):
                result.pop(index, None)
            action = "invalid" if paper["discarded"] else "pending"
            if paper["student_id"] is not None:
                action = "match"
            decision = {field: str(item["front_image"]), "action": action, "paper_id": paper["paper_id"]}
            if kind == "group":
                decision["group_source_label"] = str(item.get("source_label") or "")
            else:
                decision["issue_id"] = str(item.get("issue_id") or "")
                decision["issue_source_label"] = str(item.get("source_label") or "")
            if paper["student_id"] is not None:
                decision["student_id"] = paper["student_id"]
            result[next_index] = decision
            for target_field in fields:
                by_target[target_field].setdefault(key(decision.get(target_field)), []).append(next_index)
            next_index += 1
    return list(result.values())


def overlay_graded_assignments(workspace, session_id: int, analysis: dict, payload: dict) -> None:
    if workspace.grading_db_path is None:
        return
    from backend.repositories.grading_database import open_grading_repositories
    db = open_grading_repositories(workspace.grading_db_path)
    with closing(db._connect()) as conn, conn:
        conn.execute("BEGIN")
        payload["assignment_revision"] = assignment_revision(conn)
        assignments = _graded_paper_assignments(conn, session_id)
    decisions = corrected_scan_decisions(
        analysis, [], assignments, data_root=workspace.data_root or workspace.exams_root.parent,
    )
    public = {(d["target_type"], d["target_id"]): d for d in payload["decisions"]}
    papers = {paper["paper_id"]: paper for paper in assignments}
    for kind, items in (("group", analysis.get("groups", [])), ("issue", analysis.get("issues", []))):
        field = "group_front_image" if kind == "group" else "issue_front_image"
        by_front = {}
        for decision in decisions:
            by_front.setdefault(decision.get(field), decision)
        by_id = {}
        for row in payload["groups" if kind == "group" else "issues"]:
            by_id.setdefault(row["id"], row)
        for item in items:
            front = str(item.get("front_image") or "")
            decision = by_front.get(front)
            if decision is None:
                continue
            paper = papers[decision["paper_id"]]
            target_id = workspace._group_id(item) if kind == "group" else str(item.get("issue_id") or "")
            public[(kind, target_id)] = {"target_type": kind, "target_id": target_id,
                                         "action": decision["action"],
                                         **({"student_id": decision["student_id"]} if "student_id" in decision else {})}
            row = by_id[target_id]
            row["assignment_locked"] = True
            row["unclaimed"] = decision["action"] == "pending"
            if paper["student_id"] is None and paper["match_status"] == "unmatched":
                row["assignment_paper_id"] = paper["paper_id"]
                row["discarded"] = bool(paper["discarded"])
            if kind == "group":
                row["student_id"] = decision.get("student_id")
                row["student_name"] = paper["student_name"] or "待认领答卷"
    payload["decisions"] = list(public.values())


class PaperAssignmentService:
    def __init__(self, db, workspace):
        self.db = db
        self.workspace = workspace
        self.root = workspace.templates_root

    def _archive(self, session_id: int, paper_id: int) -> Path:
        return self.root / f"session_{session_id}" / "unclaimed_papers" / f"{paper_id}.json"

    def list(self, session_id: int) -> dict:
        with closing(self.db._connect()) as conn, conn:
            conn.execute("BEGIN")
            revision = assignment_revision(conn)
            rows = [dict(row) for row in conn.execute(
                f"""SELECT p.id AS paper_id, p.student_id, s.name AS student_name,
                           r.id AS result_id, discarded.setting_key IS NOT NULL AS discarded
                   FROM exam_papers p LEFT JOIN students s ON s.id=p.student_id
                   LEFT JOIN session_results r ON r.session_id=p.session_id
                       AND r.student_id=p.student_id AND r.paper_id=p.id
                   {_DISCARDED_JOIN}
                   WHERE p.session_id=? AND p.processing_status='graded'
                     AND (p.student_id IS NOT NULL OR p.match_status='unmatched')
                   ORDER BY p.id""",
                (DISCARDED_PAPER_KEY_PREFIX, session_id))]
        for row in rows:
            row["discarded"] = bool(row["discarded"])
        return {"revision": revision, "papers": rows}

    def _retained(self, conn, session_id: int, paper_id: int) -> dict:
        row = conn.execute(
            f"""SELECT p.id, p.front_image, p.back_image, discarded.setting_key IS NOT NULL AS discarded
                FROM exam_papers p {_DISCARDED_JOIN}
                WHERE p.id=? AND p.session_id=? AND p.student_id IS NULL
                  AND p.match_status='unmatched' AND p.processing_status='graded'""",
            (DISCARDED_PAPER_KEY_PREFIX, paper_id, session_id),
        ).fetchone()
        if row is None:
            raise PaperAssignmentError("这份答卷已离开待认领或已弃用列表，请刷新后重试。")
        return dict(row)

    def _read_archive(self, session_id: int, paper_id: int) -> dict:
        try:
            data = json.loads(self._archive(session_id, paper_id).read_text(encoding="utf-8"))
            if data["paper"]["session_id"] != session_id or data["paper"]["id"] != paper_id:
                raise ValueError("archive identity mismatch")
            return data
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise PaperAssignmentError("保留的批改资料无法读取，请保留现状并检查备份。") from exc

    def detail(self, session_id: int, paper_id: int) -> dict:
        with closing(self.db._connect()) as conn, conn:
            conn.execute("BEGIN")
            paper = self._retained(conn, session_id, paper_id)
            revision = assignment_revision(conn)
        saved = self._read_archive(session_id, paper_id)
        result = saved["results"][0]
        locks = {row["question_id"]: row for row in saved["locks"]}
        return {"paper_id": paper_id, "revision": revision, "discarded": bool(paper["discarded"]),
                "released_from": saved["student"]["name"], "released_at": saved["released_at"],
                "max_score": result["total_score"],
                "score": sum(locks.get(row["question_id"], row)["score_awarded"]
                             for row in saved["details"]),
                "front_available": bool(paper["front_image"]),
                "back_available": bool(paper["back_image"]),
                "items": [{"question_id": row["question_id"],
                           "score": locks.get(row["question_id"], row)["score_awarded"],
                           "reason": locks.get(row["question_id"], row).get("deduction_reason"),
                           "teacher_final": row["question_id"] in locks}
                          for row in saved["details"]]}

    def page(self, session_id: int, paper_id: int, side: str) -> Path:
        with closing(self.db._connect()) as conn:
            paper = self._retained(conn, session_id, paper_id)
        path = resolve_stored_file_path(paper[f"{side}_image"], data_root=self.root.parent)
        if path is None or not path.is_file():
            raise FileNotFoundError("本面原卷图片不可用。")
        return path

    def _writable(self, conn, session_id: int, expected_revision: int) -> None:
        active_run = conn.execute("SELECT 1 FROM grading_runs WHERE session_id=? "
                                  "AND state IN ('running','pause_requested','paused') LIMIT 1", (session_id,)).fetchone()
        active_job = conn.execute("""SELECT 1 FROM jobs WHERE status IN ('queued','running','paused')
                                  AND json_valid(payload_json)=1
                                  AND CAST(json_extract(payload_json,'$.session_id') AS TEXT)=? LIMIT 1""",
                                  (str(session_id),)).fetchone()
        if active_run or active_job:
            raise PaperAssignmentError("本场仍有进行中或暂停的任务，请先完成或取消任务。")
        if assignment_revision(conn) != expected_revision:
            raise PaperAssignmentError("成绩或学生对应已更新，请刷新后重新确认。")

    def set_discarded(self, session_id: int, paper_id: int, expected_revision: int, *, discarded: bool) -> dict:
        with self.workspace._lock(session_id), closing(self.db._connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            paper = self._retained(conn, session_id, paper_id)
            if bool(paper["discarded"]) != discarded:
                self._writable(conn, session_id, expected_revision)
                key = f"{DISCARDED_PAPER_KEY_PREFIX}{session_id}:{paper_id}"
                if discarded:
                    conn.execute("INSERT INTO app_settings (setting_key, setting_value) VALUES (?, '1')", (key,))
                else:
                    conn.execute("DELETE FROM app_settings WHERE setting_key=?", (key,))
        return {"paper_id": paper_id, "discarded": discarded}

    def unlink(self, session_id: int, paper_id: int, student_id: int, expected_revision: int) -> dict:
        with self.workspace._lock(session_id), closing(self.db._connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            paper = conn.execute("SELECT * FROM exam_papers WHERE id=? AND session_id=?",
                                 (paper_id, session_id)).fetchone()
            if paper is None:
                raise PaperAssignmentError("未找到这份答卷，请刷新后重试。")
            if paper["student_id"] is None and paper["processing_status"] == "graded":
                return {"paper_id": paper_id, "backup_created": True}
            self._writable(conn, session_id, expected_revision)
            if paper["student_id"] != student_id or paper["processing_status"] != "graded":
                raise PaperAssignmentError("答卷归属或批改状态已变化，请刷新后重试。")
            rows = lambda sql, args: [dict(row) for row in conn.execute(sql, args)]
            results = rows("SELECT * FROM session_results WHERE session_id=? AND student_id=?",
                           (session_id, student_id))
            if len(results) != 1 or results[0]["paper_id"] != paper_id:
                raise PaperAssignmentError("该学生的成绩与答卷不能唯一对应，请先核对重复答卷。")
            result_id = results[0]["id"]
            saved = {"paper": dict(paper), "results": results,
                     "student": dict(conn.execute("SELECT * FROM students WHERE id=?", (student_id,)).fetchone()),
                     "details": rows("SELECT * FROM session_details WHERE result_id=? ORDER BY id", (result_id,)),
                     "annotations": rows("SELECT * FROM annotated_results WHERE result_id=?", (result_id,)),
                     "locks": rows("SELECT * FROM teacher_score_locks WHERE session_id=? AND student_id=?",
                                   (session_id, student_id)),
                     "run_items": rows("SELECT * FROM grading_run_items WHERE paper_id=?", (paper_id,)),
                     "released_at": datetime.now().isoformat(timespec="seconds")}
            backup = self.db.create_backup("unlink_graded_paper")
            if backup is None:
                raise OSError("更正前备份未完成，原有数据未更改。")
            # The durable evidence is written before removing any active result.
            # A failed transaction leaves the original owner/result intact; an
            # unused archive is never exposed unless the DB paper is unclaimed.
            archive = self._archive(session_id, paper_id)
            self.workspace._atomic_write_json(archive, saved)
            conn.execute("UPDATE grading_run_items SET result_id=NULL, status='skipped_existing', "
                         "disposition_reason='unclaimed' WHERE paper_id=?", (paper_id,))
            conn.execute("DELETE FROM teacher_score_locks WHERE session_id=? AND student_id=?", (session_id, student_id))
            conn.execute("DELETE FROM annotated_results WHERE result_id=?", (result_id,))
            conn.execute("DELETE FROM session_details WHERE result_id=?", (result_id,))
            conn.execute("DELETE FROM session_results WHERE id=?", (result_id,))
            conn.execute("UPDATE exam_papers SET student_id=NULL, match_status='unmatched', "
                         "error_message='已解除学生关联，批改结果待认领' WHERE id=?", (paper_id,))
            conn.execute("""INSERT INTO session_attendance
                         (session_id,student_id,attendance_status,source_reason,matched_paper_id)
                         VALUES (?,?,'absent','教师解除错误答卷关联',NULL)
                         ON CONFLICT(session_id,student_id) DO UPDATE SET attendance_status='absent',
                         source_reason=excluded.source_reason,matched_paper_id=NULL""", (session_id, student_id))
            conn.execute("UPDATE session_attendance SET created_at=? WHERE session_id=? AND student_id=?",
                         (datetime.now().isoformat(sep=" "), session_id, student_id))
        from backend.files.storage_housekeeping import schedule_storage_reclaim

        schedule_storage_reclaim(self.db.db_path, "session_scans", session_id)
        return {"paper_id": paper_id, "backup_created": True}

    def claim(self, session_id: int, paper_id: int, student_id: int, expected_revision: int) -> dict:
        with self.workspace._lock(session_id), closing(self.db._connect()) as conn, conn:
            conn.execute("BEGIN IMMEDIATE")
            current = conn.execute("SELECT student_id FROM exam_papers WHERE id=? AND session_id=?",
                                   (paper_id, session_id)).fetchone()
            if current and current["student_id"] == student_id:
                return {"paper_id": paper_id, "backup_created": True}
            self._writable(conn, session_id, expected_revision)
            paper = self._retained(conn, session_id, paper_id)
            if paper["discarded"]:
                raise PaperAssignmentError("这份答卷已弃用，请先恢复为待认领。")
            student = conn.execute("SELECT * FROM students WHERE id=?", (student_id,)).fetchone()
            if student is None:
                raise PaperAssignmentError("学生已不在名单中，请重新选择。")
            conflict = conn.execute("""SELECT 1 FROM exam_papers WHERE session_id=? AND student_id=?
                                    UNION ALL SELECT 1 FROM session_results WHERE session_id=? AND student_id=?
                                    UNION ALL SELECT 1 FROM teacher_score_locks WHERE session_id=? AND student_id=?""",
                                    (session_id, student_id, session_id, student_id, session_id, student_id)).fetchone()
            if conflict:
                raise PaperAssignmentError("该学生本场已有答卷、成绩或教师确认分，不能覆盖，请先核对。")
            from backend.grading_workflow import effective_preflight_papers
            from backend.scan_grading.workspace import ScanGradingWorkspaceError
            try:
                preflight = self.workspace.get_preflight(session_id, read_only=True)
            except ScanGradingWorkspaceError:
                preflight = {"groups": [], "issues": [], "decisions": []}
            if any(row["student_id"] == student_id for row in effective_preflight_papers(preflight)):
                raise PaperAssignmentError("该学生在答卷预检中已有另一份答卷，请先核对。")
            saved = self._read_archive(session_id, paper_id)
            if self.db.create_backup("claim_graded_paper") is None:
                raise OSError("认领前备份未完成，待认领资料未更改。")
            for table, rows in (("session_results", saved["results"]),
                                ("session_details", saved["details"]),
                                ("annotated_results", saved["annotations"]),
                                ("teacher_score_locks", saved["locks"])):
                for original in rows:
                    row = dict(original)
                    if "student_id" in row:
                        row["student_id"] = student_id
                    if table == "session_results":
                        raw = json.loads(row["raw_json"])
                        raw["student_name"] = student["name"]
                        if "student_id" in raw:
                            raw["student_id"] = student_id
                        row["raw_json"] = json.dumps(raw, ensure_ascii=False)
                        row["graded_at"] = datetime.now().isoformat(sep=" ")
                    columns = ",".join(row)
                    placeholders = ",".join("?" for _ in row)
                    conn.execute(f"INSERT INTO {table} ({columns}) VALUES ({placeholders})", tuple(row.values()))
            conn.execute("UPDATE exam_papers SET student_id=?,ocr_name=?,match_status='matched',error_message=NULL WHERE id=?",
                         (student_id, student["name"], paper_id))
            for item in saved["run_items"]:
                conn.execute("UPDATE grading_run_items SET student_id=?,result_id=?,status=?,disposition_reason=? WHERE id=?",
                             (student_id, item["result_id"], item["status"], item["disposition_reason"], item["id"]))
            conn.execute("""INSERT INTO session_attendance
                         (session_id,student_id,attendance_status,source_reason,matched_paper_id)
                         VALUES (?,?,'present','教师认领已批改答卷',?)
                         ON CONFLICT(session_id,student_id) DO UPDATE SET attendance_status='present',
                         source_reason=excluded.source_reason,matched_paper_id=excluded.matched_paper_id""",
                         (session_id, student_id, paper_id))
            conn.execute("UPDATE session_attendance SET created_at=? WHERE session_id=? AND student_id=?",
                         (datetime.now().isoformat(sep=" "), session_id, student_id))
        return {"paper_id": paper_id, "backup_created": True}
