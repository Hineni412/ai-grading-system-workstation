"""Backfill generation-time knowledge snapshots into saved personal reports.

Dry-run by default: lists which saved reports would receive a knowledge
snapshot. ``--apply`` writes them. Grading/question-bank databases are only
read; the only writes are the ``knowledge`` key inside
``reports/.personal_reports/session_<id>/<student>.json`` files.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))


def _candidates_by_session(reports_dir: Path, session_ids: list[int] | None) -> dict[int, list[int]]:
    from backend.personal_reports import personal_report_knowledge_candidates

    if session_ids is not None:
        return {
            sid: personal_report_knowledge_candidates(reports_dir, sid)
            for sid in session_ids
        }
    base = Path(reports_dir) / ".personal_reports"
    result: dict[int, list[int]] = {}
    try:
        directories = sorted(base.glob("session_*"))
    except OSError:
        return result
    for directory in directories:
        try:
            session_id = int(directory.name.removeprefix("session_"))
        except ValueError:
            continue
        candidates = personal_report_knowledge_candidates(reports_dir, session_id)
        if candidates:
            result[session_id] = candidates
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--session", type=int, action="append", default=[],
                        help="session id to backfill (repeatable)")
    parser.add_argument("--all", action="store_true",
                        help="every session that has saved reports")
    parser.add_argument("--apply", action="store_true",
                        help="write the knowledge key (default is a dry run)")
    parser.add_argument("--data-root", type=Path, default=None,
                        help="data root containing databases/ (default: configured user_data)")
    parser.add_argument("--reports-dir", type=Path, default=None,
                        help="reports directory (default: <data-root>/reports)")
    args = parser.parse_args()
    if not args.session and not args.all:
        parser.error("specify --session N (repeatable) or --all")

    from path_manager import PathManager

    paths = PathManager()
    data_root = Path(args.data_root).resolve() if args.data_root else Path(paths.data_root)
    db_path = data_root / "databases" / "grading_system.db"
    reports_dir = (
        Path(args.reports_dir).resolve() if args.reports_dir else data_root / "reports"
    )
    targets = _candidates_by_session(
        reports_dir, args.session if args.session else None,
    )

    if not args.apply:
        for sid in sorted(targets):
            print(f"session {sid}: {len(targets[sid])} report(s) "
                  f"would receive a knowledge snapshot: {targets[sid]}")
        total = sum(len(candidates) for candidates in targets.values())
        print(f"dry run: {total} report(s) across {len(targets)} session(s); "
              "pass --apply to write")
        return 0

    from backend.personal_reports import backfill_personal_report_knowledge
    from backend.repositories.grading_database import open_grading_repositories

    repositories = open_grading_repositories(db_path)
    try:
        for sid in sorted(targets):
            result = backfill_personal_report_knowledge(repositories, sid, reports_dir)
            print(f"session {sid}: candidates={result['candidates']} "
                  f"attached={result['attached']} missing={result['missing']}")
    finally:
        repositories.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
