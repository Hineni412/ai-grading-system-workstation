"""Write physical point links in the caller's transaction."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable, Sequence


_GROUP_ID = "SELECT group_id FROM evidence_link_groups WHERE evidence_version_id = ? AND graph_release_id = ?"
_DELETE_EMPTY_GROUP = (
    "DELETE FROM evidence_link_groups WHERE group_id = ? "
    "AND NOT EXISTS (SELECT 1 FROM evidence_point_knowledge_links WHERE group_id = ?)"
)


def _ensure_group(connection: sqlite3.Connection, scope: tuple[str, str]) -> tuple[int, bool]:
    row = connection.execute(_GROUP_ID, scope).fetchone()
    if row is not None:
        return int(row[0]), False
    row = connection.execute(
        "INSERT INTO evidence_link_groups(evidence_version_id, graph_release_id) VALUES (?, ?) "
        "ON CONFLICT(evidence_version_id, graph_release_id) DO NOTHING RETURNING group_id",
        scope,
    ).fetchone()
    if row is not None:
        return int(row[0]), True
    return int(connection.execute(_GROUP_ID, scope).fetchone()[0]), False


def insert_own_links(
    connection: sqlite3.Connection, rows: Iterable[Sequence], *, ignore_existing: bool = False,
) -> int:
    """Insert rows in input order, using the logical link columns except link_order.

    The final created_at field can be None to request the database timestamp.
    """
    scopes: dict[tuple[str, str], int] = {}
    new_groups: list[int] = []
    bound = []
    inserted = -1
    try:
        for row in rows:
            version, question_id, part_id, point_id, release, *details = row
            scope = (version, release)
            if scope not in scopes:
                group_id, created = _ensure_group(connection, scope)
                scopes[scope] = group_id
                if created:
                    new_groups.append(group_id)
            bound.append((scopes[scope], question_id, part_id, point_id, *details))
        if not bound:
            return 0
        insert = "INSERT OR IGNORE" if ignore_existing else "INSERT"
        cursor = connection.executemany(
            f"{insert} INTO evidence_point_knowledge_links "
            "(group_id, question_id, part_id, evidence_point_id, role, term_id, stable_key, "
            "resolution_status, weight, source_kind, source_reference, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, COALESCE(?, datetime('now','localtime')))",
            bound,
        )
        inserted = cursor.rowcount
        return inserted
    finally:
        if new_groups and inserted != len(bound):
            connection.executemany(_DELETE_EMPTY_GROUP, ((group, group) for group in new_groups))


def delete_own_links(
    connection: sqlite3.Connection, version: str, release: str | None = None, *,
    point_id: str | None = None, source_kind: str | None = None,
) -> int:
    scope = "SELECT group_id FROM evidence_link_groups WHERE evidence_version_id = ?"
    params = [version]
    if release is not None:
        scope += " AND graph_release_id = ?"
        params.append(release)
    conditions = [f"group_id IN ({scope})"]
    for column, value in (("evidence_point_id", point_id), ("source_kind", source_kind)):
        if value is not None:
            conditions.append(f"{column} = ?")
            params.append(value)
    return connection.execute(
        "DELETE FROM evidence_point_knowledge_links WHERE " + " AND ".join(conditions), params,
    ).rowcount


def mark_non_teacher_links_as_job(
    connection: sqlite3.Connection, version: str, release: str, point_id: str,
) -> None:
    connection.execute(
        "UPDATE evidence_point_knowledge_links SET source_kind = 'link_job' "
        f"WHERE group_id = ({_GROUP_ID}) AND evidence_point_id = ? AND source_kind != 'teacher'",
        (version, release, point_id),
    )
