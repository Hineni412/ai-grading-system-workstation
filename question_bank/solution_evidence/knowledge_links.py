"""Single read entry for evidence-point knowledge links.

The immutable evidence JSON remains the factual source for point text; link
membership lives in ``evidence_point_knowledge_links`` so reads do not depend
on embedded ``fine_term_links``. Embedded links still arriving with newly
written evidence are projected into the table at write time so this stays the
only read path.
"""
from __future__ import annotations

import json
from question_bank.stored_json import load_stored_json
import sqlite3
import threading
from collections import Counter, OrderedDict
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from contextlib import contextmanager
from contextvars import ContextVar
from functools import lru_cache
from pathlib import Path
from typing import Any

from integration.data_generation import data_version_token
from question_bank.question_types import is_type_key
from question_bank.solution_evidence.part_assessments import reading

LINK_JOB_KIND = "link_job"
MIGRATED_KIND = "migrated_from_embedded"
TEACHER_KIND = "teacher"
_LINK_ROLES = ("direct", "supporting_prerequisite")
_RELEASE_REASON_PREFIX = "current_release:"
_PARENT_TARGETS: ContextVar[tuple | None] = ContextVar('knowledge_parent_write_batch', default=None)


def constrain_skill_links(links: Sequence[Mapping[str, Any]], *, objective: bool) -> list:
    """One key-step policy for imported evidence and model link results."""
    result, direct_seen = [], False
    for link in links:
        skill = str(link.get('stable_key') or link.get('term_id') or '').startswith('sk_')
        if skill and objective:
            continue
        if skill and link.get('role') == 'direct':
            if direct_seen:
                continue
            direct_seen = True
        result.append(link)
    return result


def reviewed_skill_points(connection, question_ids) -> dict[str, dict[str, str]]:
    """Teacher decisions are bound to evidence versions, not vocabulary releases."""
    ids = sorted(set(int(qid) for qid in question_ids))
    result: dict[str, dict[str, str]] = {}
    if not ids:
        return result
    for row in connection.execute(
            "SELECT tag_value FROM question_tags WHERE tag_type='tag_status' "
            "AND question_id IN (SELECT value FROM json_each(?)) "
            "AND json_valid(tag_value)=1 "
            "AND json_extract(tag_value,'$.status')='skill_requirement_review' ORDER BY id",
            (json.dumps(ids),)):
        record = json.loads(row[0])
        version = str(record.get('evidence_version_id') or '')
        if not version or record.get('review_source') != 'teacher':
            continue
        points = result.setdefault(version, {})
        for pid, reason in (record.get('point_reasons') or {}).items():
            if record.get('required') is True:
                points.pop(str(pid), None)
            elif record.get('required') is False and isinstance(reason, str) and reason.strip():
                points[str(pid)] = reason.strip()
    return result


def review_skill_requirement(connection, *, question_id: int, evidence_version_id: str,
                             point_reasons: Mapping[str, str], source_reference: str,
                             required: bool = False) -> None:
    """Save a confirmed per-point decision inside the caller's write transaction."""
    row = connection.execute(
        "SELECT evidence_json FROM question_solution_evidence_versions "
        "WHERE evidence_version_id=? AND question_id=? AND status IN ('approved','proposed')",
        (evidence_version_id, question_id)).fetchone()
    if row is None:
        raise ValueError('判定资料已变化，不能保存关键步骤审定')
    evidence = load_stored_json(row[0])
    points = {str(p.get('evidence_point_id') or '') for part in evidence.get('parts', [])
              if part.get('response_mode') != 'exact_objective' for p in part.get('evidence_points', [])}
    if (not point_reasons or not set(point_reasons) <= points
            or any(not isinstance(r, str) or not r.strip() for r in point_reasons.values())):
        raise ValueError('关键步骤审定必须指定当前解答步骤，并填写理由')
    record = {'status': 'skill_requirement_review', 'review_source': 'teacher',
        'evidence_version_id': evidence_version_id, 'required': required,
        'point_reasons': {str(pid): reason.strip() for pid, reason in point_reasons.items()},
        'source_reference': source_reference}
    value = json.dumps(record, ensure_ascii=False, sort_keys=True)
    existing = reviewed_skill_points(connection, [question_id]).get(evidence_version_id, {})
    if all((pid not in existing if required else existing.get(pid) == reason.strip())
           for pid, reason in point_reasons.items()):
        return
    connection.execute("INSERT INTO question_tags(question_id,tag_type,tag_value,source,model_name) "
        "VALUES(?,'tag_status',?,'teacher','')", (question_id, value))


@contextmanager
def parent_target_batch(connection):
    """Prepare parent lookups once inside the caller's bank write transaction."""
    by_key: dict[str, list[tuple[str, str]]] = {}
    for key, target, release in connection.execute(
            "SELECT source_key,target_key,release_id FROM knowledge_graph_release_relations WHERE relation_type='parent'"):
        by_key.setdefault(str(key), []).append((str(release), str(target)))
    token = _PARENT_TARGETS.set((connection, by_key))
    try:
        yield
    finally:
        _PARENT_TARGETS.reset(token)


@dataclass(frozen=True, slots=True)
class KnowledgeLink:
    term_id: str
    stable_key: str
    role: str
    weight: float
    resolution_status: str = "resolved"
    source_kind: str = ""
    graph_release_id: str = ""


def _rows_as_dicts(cursor: sqlite3.Cursor) -> list[dict[str, Any]]:
    """Fetch rows as dicts regardless of the connection's ``row_factory``."""
    columns = [column[0] for column in cursor.description or []]
    return [dict(zip(columns, row)) for row in cursor.fetchall()]


def load_point_links(
    db_path: Path,
    evidence_version_ids: Sequence[str],
    graph_release_id: str | None,
    *,
    connection: sqlite3.Connection | None = None,
) -> dict[str, dict[str, tuple[KnowledgeLink, ...]]]:
    """Load links grouped ``{version_id: {point_id: (KnowledgeLink, ...)}}``.

    Each version resolves to one release's rows: the requested release (or the
    active release when omitted) when it has rows, otherwise the latest rows, so
    links migrated under an older release keep working after activation moves
    on. Within a (version, point), ``link_job`` rows take precedence over any
    other source.
    """
    ids = [
        str(value)
        for value in dict.fromkeys(evidence_version_ids)
        if str(value or "").strip()
    ]
    if not ids:
        return {}
    token = _point_links_token(db_path, connection)
    if token is None:
        return _load_point_links(db_path, ids, graph_release_id, connection=connection)
    map_key = (
        "point-link-map",
        token,
        str(graph_release_id or "").strip(),
    )
    with _POINT_LINK_MAPS_LOCK:
        loaded = _POINT_LINK_MAPS.get(map_key)
        if loaded is None:
            loaded = {}
            _POINT_LINK_MAPS[map_key] = loaded
        else:
            _POINT_LINK_MAPS.move_to_end(map_key)
        missing = [identifier for identifier in ids if identifier not in loaded]
        if not missing:
            return {
                identifier: dict(loaded[identifier])
                for identifier in ids
                if loaded.get(identifier)
            }
        fresh = _load_point_links(
            db_path, missing, graph_release_id, connection=connection
        )
        if _point_links_token(db_path, connection) != token:
            # The snapshot moved mid-read; reload for one consistent view.
            return _load_point_links(
                db_path, ids, graph_release_id, connection=connection
            )
        for identifier in missing:
            loaded[identifier] = fresh.get(identifier, {})
        _POINT_LINK_MAPS.move_to_end(map_key)
        while len(_POINT_LINK_MAPS) > _POINT_LINK_MAPS_LIMIT:
            _POINT_LINK_MAPS.popitem(last=False)
        return {
            identifier: dict(loaded[identifier])
            for identifier in ids
            if loaded.get(identifier)
        }


def _point_links_token(
    db_path: Path, connection: sqlite3.Connection | None
) -> tuple | None:
    """Materials-domain token for load_point_links; None disables caching.

    Every table ``_load_point_links`` reads is tracked under ``materials``
    (dv_* triggers on evidence_point_knowledge_links,
    question_solution_evidence_versions and knowledge_graph_releases).  A
    borrowed connection reads the same version row through that connection,
    so the token names exactly the snapshot it sees; an open read-write
    transaction bypasses caching entirely.
    """
    if connection is None:
        return data_version_token(db_path, "materials")
    if connection.in_transaction:
        try:
            query_only = bool(
                connection.execute("PRAGMA query_only").fetchone()[0]
            )
        except (sqlite3.Error, TypeError, IndexError):
            return None
        if not query_only:
            return None
    from integration.data_generation import data_versions

    if data_versions(db_path) is None:
        return None
    try:
        row = connection.execute(
            "SELECT version FROM data_versions WHERE domain='materials'"
        ).fetchone()
    except (sqlite3.Error, TypeError):
        return None
    if row is None:
        return None
    # Same shape as data_version_token so borrowed-connection callers share
    # the map with connection-less ones.
    return (
        str(Path(db_path).resolve(strict=False)),
        f"materials:{int(row[0])}",
    )


# Per-(db, materials version, release) live maps filled incrementally;
# callers always receive fresh dicts whose immutable leaf tuples they may
# keep.  Live objects avoid re-(un)pickling the whole accumulated map per
# call the way ResultCache would.
_POINT_LINK_MAPS_LIMIT = 4
_POINT_LINK_MAPS: OrderedDict[tuple, dict[str, dict]] = OrderedDict()
_POINT_LINK_MAPS_LOCK = threading.Lock()


def _load_point_links(
    db_path: Path,
    ids: Sequence[str],
    graph_release_id: str | None,
    *,
    connection: sqlite3.Connection | None = None,
) -> dict[str, dict[str, tuple[KnowledgeLink, ...]]]:
    with reading(Path(db_path), connection) as conn:
        active_release = _active_release_id(conn)
        wanted = str(graph_release_id or active_release or "").strip()
        # Versions with rows under the wanted release use them directly; the
        # primary key serves that lookup. Only the rest rank their releases.
        columns = ("l.evidence_version_id,l.evidence_point_id,l.graph_release_id,"
                   "l.role,l.term_id,l.stable_key,l.resolution_status,l.weight,"
                   "l.source_kind,l.created_at")
        rows = []
        for start in range(0, len(ids), 500):
            batch = ids[start:start + 500]
            marks = ",".join("?" for _ in batch)
            rows.extend(_rows_as_dicts(conn.execute(
                f"SELECT {columns} FROM effective_evidence_point_knowledge_links l "
                f"WHERE l.evidence_version_id IN ({marks}) AND l.graph_release_id=?",
                [*batch, wanted])))
        linked_ids = {str(row["evidence_version_id"]) for row in rows}
        others = [identifier for identifier in ids if identifier not in linked_ids]
        for start in range(0, len(others), 500):
            batch = others[start:start + 500]
            marks = ",".join("?" for _ in batch)
            rows.extend(_rows_as_dicts(conn.execute(
                f"""WITH releases AS (
                    SELECT evidence_version_id, graph_release_id,
                           MAX(created_at) AS newest, COUNT(*) AS link_count,
                           MIN(evidence_point_id) AS first_point
                    FROM effective_evidence_point_knowledge_links
                    WHERE evidence_version_id IN ({marks})
                    GROUP BY evidence_version_id, graph_release_id
                ), preferred AS (
                    SELECT evidence_version_id, graph_release_id,
                           ROW_NUMBER() OVER (PARTITION BY evidence_version_id ORDER BY
                               newest DESC, link_count DESC,
                               first_point, graph_release_id) AS position
                    FROM releases
                )
                SELECT {columns}
                FROM preferred p JOIN effective_evidence_point_knowledge_links l
                  ON l.evidence_version_id=p.evidence_version_id
                 AND l.graph_release_id=p.graph_release_id
                WHERE p.position=1""",
                batch)))
        rows.sort(key=lambda row: (row["evidence_version_id"], row["evidence_point_id"],
                                   row["graph_release_id"], row["role"], row["term_id"]))
        linked_ids = {str(row["evidence_version_id"]) for row in rows}
        missing_ids = [identifier for identifier in ids if identifier not in linked_ids]
        if missing_ids:
            missing_marks = ",".join("?" for _ in missing_ids)
            metadata_rows = _rows_as_dicts(conn.execute(
                f"""SELECT l.evidence_version_id,l.evidence_point_id,l.graph_release_id,l.role,l.term_id,
                           l.stable_key,l.resolution_status,l.weight,l.source_kind,l.created_at,l.link_order AS link_order
                    FROM effective_evidence_point_knowledge_links l WHERE question_id IN (
                        SELECT question_id FROM question_solution_evidence_versions
                        WHERE evidence_version_id IN ({missing_marks}))""", missing_ids))
            # Adoption compares only the requested versions and versions that
            # actually own links. Other historical bodies cannot contribute.
            evidence_ids = list(dict.fromkeys([*missing_ids,
                *(str(row["evidence_version_id"]) for row in metadata_rows)]))
            evidence_rows = []
            for start in range(0, len(evidence_ids), 500):
                batch = evidence_ids[start:start + 500]
                selected_marks = ",".join("?" for _ in batch)
                evidence_rows.extend(_rows_as_dicts(conn.execute(
                    f"""SELECT evidence_version_id,question_id,evidence_json,status,graph_release_id
                        FROM question_solution_evidence_versions
                        WHERE evidence_version_id IN ({selected_marks}) AND question_id IN (
                            SELECT question_id FROM question_solution_evidence_versions
                            WHERE evidence_version_id IN ({missing_marks}))""",
                    [*batch, *missing_ids])))
            wanted = str(graph_release_id or active_release or "").strip()
            rows.extend(_adopted_point_metadata(missing_ids, evidence_rows, metadata_rows, wanted))
    wanted = str(graph_release_id or active_release or "").strip()
    return _links_by_version(rows, wanted)


def _links_by_version(
    rows: Sequence[Mapping[str, Any]],
    wanted: str,
) -> dict[str, dict[str, tuple[KnowledgeLink, ...]]]:
    """Per version pick one release group (wanted first, newest otherwise)."""
    by_version: dict[str, dict[str, list[sqlite3.Row]]] = {}
    for row in rows:
        by_version.setdefault(str(row["evidence_version_id"]), {}).setdefault(
            str(row["graph_release_id"]), []
        ).append(row)
    result: dict[str, dict[str, tuple[KnowledgeLink, ...]]] = {}
    for version_id, release_groups in by_version.items():
        if wanted and wanted in release_groups:
            chosen = release_groups[wanted]
        else:
            chosen = max(
                release_groups.values(),
                key=lambda group: (
                    max(str(row["created_at"]) for row in group),
                    len(group),
                ),
            )
        raw_points: dict[str, list[sqlite3.Row]] = {}
        for row in chosen:
            raw_points.setdefault(str(row["evidence_point_id"]), []).append(row)
        points: dict[str, tuple[KnowledgeLink, ...]] = {}
        for point_id, point_rows in raw_points.items():
            job_rows = [
                row for row in point_rows if str(row["source_kind"]) == LINK_JOB_KIND
            ]
            points[point_id] = tuple(
                KnowledgeLink(
                    term_id=str(row["term_id"]),
                    stable_key=str(row["stable_key"] or ""),
                    role=str(row["role"]),
                    weight=float(row["weight"]),
                    resolution_status=str(row["resolution_status"]),
                    source_kind=str(row["source_kind"]),
                    graph_release_id=str(row["graph_release_id"]),
                )
                for row in (job_rows or point_rows)
            )
        result[version_id] = points
    return result


def _adopted_point_metadata(ids, evidence_rows, link_rows, wanted):
    points = {}
    questions = {}
    records = {str(row["evidence_version_id"]): row for row in evidence_rows}
    for row in evidence_rows:
        version = str(row["evidence_version_id"])
        questions[version] = int(row["question_id"])
        try:
            payload = load_stored_json(row["evidence_json"])
            points[version] = {
                str(point["evidence_point_id"]): {
                    "part_id": part.get("part_id"), "response_mode": part.get("response_mode"),
                    **{key: value for key, value in point.items() if key != "fine_term_links"},
                }
                for part in payload.get("parts", []) for point in part.get("evidence_points", [])
            }
        except (ValueError, TypeError, AttributeError, KeyError):
            points[version] = {}
    grouped = {}
    rows_by_version = {}
    for row in link_rows:
        version = str(row["evidence_version_id"])
        rows_by_version.setdefault(version, []).append(row)
        grouped.setdefault((version, str(row["evidence_point_id"]),
                            str(row["graph_release_id"])), []).append(row)
    groups_by_question_point = {}
    for (version, point_id, _release), group in grouped.items():
        groups_by_question_point.setdefault((questions.get(version), point_id), []).append((version, group))
    result = []
    for identifier in ids:
        own_rows = rows_by_version.get(identifier, [])
        if own_rows:
            result.extend(own_rows)
            continue
        for point_id, obligation in points.get(identifier, {}).items():
            candidates = [group for version, group in groups_by_question_point.get(
                          (questions.get(identifier), point_id), [])
                          if records[version]["status"] in {"proposed", "approved"}
                          and (not wanted or str(records[version]["graph_release_id"] or "") in {"", wanted})
                          and points.get(version, {}).get(point_id) == obligation]
            if not candidates:
                continue
            chosen = max(candidates, key=lambda group: (
                str(group[0]["graph_release_id"]) == wanted,
                any(row["source_kind"] == LINK_JOB_KIND for row in group),
                max(str(row["created_at"]) for row in group),
                max(int(row["link_order"]) for row in group),
            ))
            result.extend({**row, "evidence_version_id": identifier} for row in chosen)
    return result


def direct_links_for_part(
    part: Mapping[str, Any],
    links: Mapping[str, Sequence[KnowledgeLink]],
) -> tuple[KnowledgeLink, ...]:
    """Resolved ``direct`` links across a part's evidence points, in order."""
    result: list[KnowledgeLink] = []
    seen: set[tuple[str, str]] = set()
    for point in part.get("evidence_points", []) or []:
        point_id = str(point.get("evidence_point_id") or "")
        for link in links.get(point_id, ()):
            if link.role != "direct" or link.resolution_status != "resolved":
                continue
            if not link.stable_key or link.stable_key in seen:
                continue
            seen.add(link.stable_key)
            result.append(link)
    return tuple(result)


def direct_targets_for_part(
    part: Mapping[str, Any],
    links: Mapping[str, Sequence[KnowledgeLink]],
) -> tuple[str, ...]:
    """Stable keys of a part's resolved direct links."""
    return tuple(link.stable_key for link in direct_links_for_part(part, links))


def skill_parent_targets(
    conn: sqlite3.Connection,
    skill_keys: Sequence[str],
    preferred_release_id: str | None = None,
) -> dict[str, str]:
    """Map ``sk_*`` keys to their ``parent`` relation target section keys,
    preferring relations from the given graph release."""
    keys = [key for key in dict.fromkeys(skill_keys) if str(key or "").strip()]
    if not keys:
        return {}
    prepared = _PARENT_TARGETS.get()
    if prepared is not None and prepared[0] is conn:
        preferred = str(preferred_release_id or '').strip()
        return {key: next((target for release, target in rows if release == preferred), rows[0][1])
                for key in keys if (rows := prepared[1].get(key))}
    marks = ",".join("?" for _ in keys)
    rows = _rows_as_dicts(
        conn.execute(
            f"""
            SELECT source_key, target_key, release_id
            FROM knowledge_graph_release_relations
            WHERE relation_type = 'parent'
              AND source_key IN ({marks})
            """,
            keys,
        )
    )
    preferred = str(preferred_release_id or "").strip()
    rows.sort(
        key=lambda row: 0
        if str(row["release_id"] or "") == preferred
        else 1
    )
    result: dict[str, str] = {}
    for row in rows:
        result.setdefault(str(row["source_key"]), str(row["target_key"]))
    return result


def resolve_anchor_keys(
    conn: sqlite3.Connection,
    keys: Sequence[str],
    *,
    preferred_release_id: str | None = None,
) -> dict[str, list[str]]:
    """Climb each stable key to its curriculum section/chapter anchor.

    ``sk_*`` keys and question-type keys (``kp_*_tNN``, which are ``core``
    nodes absent from the bundled curriculum catalog) resolve through
    graph-release ``parent`` relations; other ``kp_*`` leaves/sections climb
    the bundled curriculum catalog.  Returns ``{"sections": [...],
    "chapters": [...]}`` (ordered, deduplicated).
    """
    from question_bank.taxonomy.curriculum_catalog import (
        curriculum_knowledge_ancestors,
        curriculum_knowledge_node,
    )

    ordered = [
        str(key) for key in dict.fromkeys(keys) if str(key or "").strip()
    ]
    skill_map = skill_parent_targets(
        conn,
        [
            key
            for key in ordered
            if key.startswith("sk_") or is_type_key(key)
        ],
        preferred_release_id,
    )
    sections: list[str] = []
    chapters: list[str] = []
    for key in ordered:
        anchor = skill_map.get(key, key)
        node = curriculum_knowledge_node(anchor)
        if node is None:
            continue
        level = int(node.get("level") or 0)
        if level == 1:
            chapters.append(anchor)
            continue
        if level == 2:
            sections.append(anchor)
        ancestors = curriculum_knowledge_ancestors(anchor)
        if level >= 3 and ancestors:
            sections.append(ancestors[0])
        chapters.extend(
            parent
            for parent in ancestors
            if (curriculum_knowledge_node(parent) or {}).get("level") == 1
        )
    return {
        "sections": list(dict.fromkeys(sections)),
        "chapters": list(dict.fromkeys(chapters)),
    }


def _iter_embedded_links(
    payload: Mapping[str, Any],
) -> list[dict[str, Any]]:
    """Flatten resolved embedded ``fine_term_links`` into plain row dicts."""
    parts = payload.get("parts")
    if parts is None:
        parts = [payload] if "evidence_points" in payload else []
    rows: list[dict[str, Any]] = []
    for part in parts or []:
        if not isinstance(part, Mapping):
            continue
        part_id = str(part.get("part_id") or "")
        for point in part.get("evidence_points", []) or []:
            if not isinstance(point, Mapping):
                continue
            resolved = []
            for raw in point.get("fine_term_links", []) or []:
                if not isinstance(raw, Mapping):
                    continue
                resolution = raw.get("core_resolution")
                keys = (
                    resolution.get("stable_keys")
                    if isinstance(resolution, Mapping)
                    else None
                ) or []
                if (
                    not isinstance(resolution, Mapping)
                    or str(resolution.get("status") or "") != "resolved"
                    or not keys
                ):
                    continue
                role = str(raw.get("role") or "").strip()
                if role not in _LINK_ROLES:
                    continue
                resolved.append(
                    {
                        "part_id": part_id,
                        "evidence_point_id": str(
                            point.get("evidence_point_id") or ""
                        ),
                        "role": role,
                        "term_id": str(
                            raw.get("fine_term_id") or keys[0]
                        ).strip(),
                        "stable_key": str(keys[0]),
                        "release_hint": str(
                            resolution.get("reason") or ""
                        ),
                    }
                )
            direct_count = sum(1 for item in resolved if item["role"] == "direct")
            for item in resolved:
                item["weight"] = (
                    1.0 / direct_count
                    if item["role"] == "direct" and direct_count
                    else 1.0
                )
            rows.extend(resolved)
    return rows


@lru_cache(maxsize=1)
def _curriculum_chapter_maps() -> tuple[
    dict[str, str], dict[str, tuple[int, int]], list[tuple[str, str]]
]:
    """term stable key -> chapter key; chapter key -> (volume, chapter) order.

    The third element is a longest-first (section/chapter key, chapter key)
    prefix table for terms that are not leaf ids themselves.
    """
    from question_bank.taxonomy.curriculum_catalog import load_curriculum_catalog

    term_chapter: dict[str, str] = {}
    chapter_order: dict[str, tuple[int, int]] = {}
    prefixes: list[tuple[str, str]] = []
    for volume in load_curriculum_catalog()["volumes"]:
        volume_order = int(volume["order"])
        for chapter in volume["chapters"]:
            chapter_id = str(chapter["knowledge_id"])
            chapter_order[chapter_id] = (volume_order, int(chapter["order"]))
            term_chapter.setdefault(chapter_id, chapter_id)
            prefixes.append((chapter_id, chapter_id))
            for section in chapter["sections"]:
                section_id = str(section["knowledge_id"])
                term_chapter.setdefault(section_id, chapter_id)
                prefixes.append((section_id, chapter_id))
                for point in section.get("knowledge_points", []):
                    term_chapter.setdefault(str(point["id"]), chapter_id)
    prefixes.sort(key=lambda item: len(item[0]), reverse=True)
    return term_chapter, chapter_order, prefixes


def _chapter_of_term(term_key: object, maps: tuple[Any, Any, Any]) -> str:
    term_chapter, _order, prefixes = maps
    key = str(term_key or "").strip()
    if not key:
        return ""
    hit = term_chapter.get(key)
    if hit:
        return hit
    for prefix, chapter_id in prefixes:
        if key.startswith(f"{prefix}_"):
            return chapter_id
    return ""


def drop_later_chapter_supporting_links(
    rows: Sequence[Mapping[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Drop supporting links from chapters later than the primary chapter.

    ``rows`` are flat link dicts carrying ``role``, ``term_id``/``stable_key``,
    ``evidence_point_id`` and optionally ``weight`` (missing direct weights
    default to ``1 / direct-count`` of their point, matching the write path).
    The primary chapter is the chapter with the largest summed direct-link
    weight; ties resolve to the earliest curriculum order. Terms that cannot
    be placed in the bundled catalog are kept. Returns ``(kept, dropped)``;
    dropped rows gain ``drop_reason`` and ``primary_chapter``.
    """
    term_chapter, chapter_order, prefixes = _curriculum_chapter_maps()
    maps = (term_chapter, chapter_order, prefixes)
    direct_counts = Counter(
        str(row.get("evidence_point_id") or "")
        for row in rows
        if str(row.get("role") or "") == "direct"
    )

    def _weight(row: Mapping[str, Any]) -> float:
        raw = row.get("weight")
        if raw is not None:
            return float(raw)
        point_id = str(row.get("evidence_point_id") or "")
        count = direct_counts.get(point_id, 0)
        return 1.0 / count if count else 1.0

    chapter_weight: dict[str, float] = {}
    for row in rows:
        if str(row.get("role") or "") != "direct":
            continue
        chapter = _chapter_of_term(
            row.get("stable_key") or row.get("term_id"), maps
        )
        if chapter:
            chapter_weight[chapter] = chapter_weight.get(chapter, 0.0) + _weight(row)
    if not chapter_weight:
        return [dict(row) for row in rows], []
    primary = max(
        chapter_weight,
        key=lambda chapter: (
            chapter_weight[chapter],
            -chapter_order[chapter][0],
            -chapter_order[chapter][1],
        ),
    )
    primary_order = chapter_order[primary]
    kept: list[dict[str, Any]] = []
    dropped: list[dict[str, Any]] = []
    for row in rows:
        if str(row.get("role") or "") == "supporting_prerequisite":
            chapter = _chapter_of_term(
                row.get("stable_key") or row.get("term_id"), maps
            )
            if chapter and chapter_order[chapter] > primary_order:
                dropped.append(
                    {
                        **dict(row),
                        "drop_reason": "later_than_primary_chapter",
                        "primary_chapter": primary,
                    }
                )
                continue
        kept.append(dict(row))
    return kept, dropped


def links_from_embedded(
    payload: Mapping[str, Any],
) -> dict[str, tuple[KnowledgeLink, ...]]:
    """Convert embedded links to :class:`KnowledgeLink` rows keyed by point id.

    Used by the write-time projection and by tests; production reads always go
    through :func:`load_point_links`.
    """
    result: dict[str, list[KnowledgeLink]] = {}
    for row in _iter_embedded_links(payload):
        if not row["term_id"]:
            continue
        result.setdefault(row["evidence_point_id"], []).append(
            KnowledgeLink(
                term_id=row["term_id"],
                stable_key=row["stable_key"],
                role=row["role"],
                weight=row["weight"],
                resolution_status="resolved",
                source_kind=MIGRATED_KIND,
            )
        )
    return {point_id: tuple(items) for point_id, items in result.items()}


def refresh_question_scope_summary(
    connection: sqlite3.Connection,
    question_id: int,
    *,
    db_path: Path | None = None, data_root: Path | None = None,
) -> None:
    """Recompute the §8 ``question_scope_summary`` row for one question."""
    refresh_question_scope_summary_many(
        connection, [question_id], db_path=db_path, data_root=data_root)


def refresh_question_scope_summary_many(
    connection: sqlite3.Connection,
    question_ids: Sequence[int],
    *,
    db_path: Path | None = None, data_root: Path | None = None,
) -> None:
    """Batch form of :func:`refresh_question_scope_summary`; identical rows.

    The summary always describes the question's current usable evidence
    version's resolved links; questions without a usable version lose their
    row so scope filters fall back to tag matching.  Reads are batched once
    (profiles, point links, tag rows, anchor lookups memoized per key); the
    per-question writes keep the caller's ``question_ids`` order.
    """
    qids = [int(q) for q in question_ids]
    if not qids:
        return
    from question_bank.solution_evidence.part_assessments import load_profiles
    db_path = Path(db_path) if db_path is not None else Path(next(
        row[2] for row in connection.execute('PRAGMA database_list') if row[1] == 'main'))
    profiles = load_profiles(db_path, qids, connection=connection, data_root=data_root)
    version_of = {qid: str(p["evidence_version_id"]) for qid, p in profiles.items()
                  if p.get("available")}
    grouped_all = load_point_links(db_path, list(version_of.values()), None,
                                   connection=connection)
    type_tags: dict[int, list[str]] = {}
    for start in range(0, len(qids), 500):
        batch = qids[start:start + 500]
        marks = ",".join("?" for _ in batch)
        for row in connection.execute(
                "SELECT question_id,tag_value FROM question_tags "
                f"WHERE question_id IN ({marks}) AND tag_type='knowledge_point' "
                "ORDER BY question_id,id", batch):
            type_tags.setdefault(int(row[0]), []).append(str(row[1]))
    anchor_cache: dict[tuple[str, str | None], dict[str, list[str]]] = {}

    def anchors(key: str, release_id: str | None) -> dict[str, list[str]]:
        pair = (key, release_id)
        hit = anchor_cache.get(pair)
        if hit is None:
            hit = resolve_anchor_keys(
                connection, [key], preferred_release_id=release_id)
            anchor_cache[pair] = hit
        return hit

    from question_bank.taxonomy.curriculum_catalog import (
        curriculum_knowledge_node,
    )
    for qid in qids:
        version_id = version_of.get(qid)
        if version_id is None:
            connection.execute('DELETE FROM question_scope_summary WHERE question_id = ?', (qid,))
            continue
        grouped = grouped_all.get(version_id, {})
        release_id = next((link.graph_release_id for links in grouped.values()
                           for link in links), "")
        direct_weight: dict[str, float] = {}
        supporting_keys: list[str] = []
        for links in grouped.values():
            for link in links:
                if link.resolution_status != "resolved" or not link.stable_key:
                    continue
                # 关键步骤（sk_）只是失分诊断层，不决定题目的小节归属。
                if str(link.stable_key).startswith("sk_"):
                    continue
                if link.role == "direct":
                    direct_weight[link.stable_key] = (
                        direct_weight.get(link.stable_key, 0.0) + link.weight
                    )
                elif link.role == "supporting_prerequisite":
                    supporting_keys.append(link.stable_key)
        if not direct_weight:
            # No resolved direct links: drop the row so scope filters fall back
            # to the question's model-derived ownership tags.
            connection.execute(
                "DELETE FROM question_scope_summary WHERE question_id = ?",
                (qid,),
            )
            continue
        key_anchors = {
            key: anchors(key, release_id or None) for key in direct_weight
        }
        direct_anchors = {
            "sections": list(dict.fromkeys(
                s for key in direct_weight for s in key_anchors[key]["sections"])),
            "chapters": list(dict.fromkeys(
                c for key in direct_weight for c in key_anchors[key]["chapters"])),
        }
        # 主小节只在能解析出小节的 direct 键中选：跨章节技能词（如只挂到
        # 综合与实践章、没有小节锚点的 sk_*）权重再高也不占主小节位置；
        # 没有任何键能解析出小节时退回原有全量选主逻辑。
        sectioned_keys = [
            key for key in direct_weight if key_anchors[key]["sections"]
        ]
        primary_type = next((value for value in type_tags.get(qid, [])
                             if is_type_key(value) and value in direct_weight
                             and key_anchors[value]["sections"]), None)
        primary_key = primary_type or max(
            sectioned_keys or list(direct_weight),
            key=lambda key: (direct_weight[key], key),
        )
        primary_anchors = key_anchors[primary_key]
        supporting_orders = [
            int(node["volume_order"])
            for key in dict.fromkeys(supporting_keys)
            if (
                node := curriculum_knowledge_node(
                    (anchors(key, release_id or None)["sections"] or [key])[-1]
                )
            )
            is not None
            and node.get("volume_order") is not None
        ]
        connection.execute(
            """
            INSERT INTO question_scope_summary (
                question_id, evidence_version_id, graph_release_id,
                primary_section_id, direct_section_ids_json,
                supporting_max_volume_order, has_cross_chapter_direct,
                updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, datetime('now', 'localtime'))
            ON CONFLICT(question_id) DO UPDATE SET
                evidence_version_id = excluded.evidence_version_id,
                graph_release_id = excluded.graph_release_id,
                primary_section_id = excluded.primary_section_id,
                direct_section_ids_json = excluded.direct_section_ids_json,
                supporting_max_volume_order = excluded.supporting_max_volume_order,
                has_cross_chapter_direct = excluded.has_cross_chapter_direct,
                updated_at = excluded.updated_at
            """,
            (
                qid,
                version_id,
                release_id,
                primary_anchors["sections"][-1] if primary_anchors["sections"] else "",
                json.dumps(direct_anchors["sections"], ensure_ascii=False),
                max(supporting_orders) if supporting_orders else 0,
                1 if len(set(direct_anchors["chapters"])) > 1 else 0,
            ),
        )


def rebuild_question_scope_summaries(
    db_path: Path,
    *,
    connection: sqlite3.Connection | None = None,
) -> int:
    """Recompute ``question_scope_summary`` for every question with evidence.

    Used once after link migrations/backfills; regular writes refresh rows
    incrementally through :func:`refresh_question_scope_summary`.
    Returns the number of questions processed.
    """
    from question_bank.database.schema import connect

    if connection is not None:
        conn = connection
        ids = [
            int(row[0])
            for row in conn.execute(
                "SELECT DISTINCT question_id "
                "FROM question_solution_evidence_versions"
            )
        ]
        existing = {
            int(row[0])
            for row in conn.execute(
                "SELECT question_id FROM question_scope_summary"
            )
        }
        for qid in sorted(set(ids) | existing):
            refresh_question_scope_summary(conn, qid, db_path=db_path)
        return len(set(ids) | existing)
    with connect(Path(db_path)) as conn:
        return rebuild_question_scope_summaries(db_path, connection=conn)


def _active_release_id(connection: sqlite3.Connection) -> str | None:
    row = connection.execute(
        """
        SELECT release_id FROM knowledge_graph_releases
        WHERE status = 'active'
        ORDER BY activated_at DESC, created_at DESC
        LIMIT 1
        """
    ).fetchone()
    return str(row[0]) if row is not None else None


def project_embedded_links(
    connection: sqlite3.Connection,
    *,
    evidence_version_id: str,
    question_id: int,
    evidence_payload: Mapping[str, Any],
    default_release_id: str | None = None,
) -> int:
    """Project embedded resolved links of a written evidence version.

    ``INSERT OR IGNORE`` keeps existing ``link_job`` rows authoritative when
    both sources name the same target. Returns the number of inserted rows.
    """
    installed = {
        str(row["release_id"])
        for row in connection.execute(
            "SELECT release_id FROM knowledge_graph_releases"
        )
    }
    fallback = str(default_release_id or "").strip()
    if fallback not in installed:
        fallback = _active_release_id(connection) or ""
    if not fallback:
        return 0
    projected, _dropped = drop_later_chapter_supporting_links(
        _iter_embedded_links(evidence_payload)
    )
    # 客观题判定点不挂关键步骤；同一判定点 direct 关键步骤只保留第一条。
    parts = evidence_payload.get("parts")
    if parts is None:
        parts = [evidence_payload] if "evidence_points" in evidence_payload else []
    objective_parts = {
        str(part.get("part_id") or "")
        for part in parts
        if isinstance(part, Mapping)
        and str(part.get("response_mode") or "") == "exact_objective"
    }
    grouped: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for item in projected:
        point_key = (str(item["part_id"]), str(item["evidence_point_id"]))
        grouped.setdefault(point_key, []).append(item)
    constrained = [item for key, rows in grouped.items()
                   for item in constrain_skill_links(rows, objective=key[0] in objective_parts)]
    inserted = 0
    prepared_releases: set[str] = set()
    for item in constrained:
        if not item["term_id"]:
            continue
        release = item["release_hint"]
        release = (
            release[len(_RELEASE_REASON_PREFIX):]
            if release.startswith(_RELEASE_REASON_PREFIX)
            else ""
        ) or fallback
        if release not in installed:
            release = fallback
        if release not in prepared_releases:
            materialize_release_links(connection, str(evidence_version_id), release)
            prepared_releases.add(release)
        cursor = connection.execute(
            """
            INSERT OR IGNORE INTO evidence_point_knowledge_links (
                evidence_version_id, question_id, part_id, evidence_point_id,
                graph_release_id, role, term_id, stable_key, resolution_status,
                weight, source_kind, source_reference
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'resolved', ?, ?, ?)
            """,
            (
                str(evidence_version_id),
                int(question_id),
                item["part_id"],
                item["evidence_point_id"],
                release,
                item["role"],
                item["term_id"],
                item["stable_key"],
                float(item["weight"]),
                MIGRATED_KIND,
                f"evidence:{evidence_version_id}",
            ),
        )
        inserted += int(cursor.rowcount > 0)
    refresh_question_scope_summary(connection, int(question_id))
    from question_bank.services.question_write_service import (
        refresh_derived_ownership_tags,
    )
    refresh_derived_ownership_tags(connection, int(question_id))
    return inserted


def replace_point_links(
    connection: sqlite3.Connection,
    *,
    evidence_version_id: str,
    question_id: int,
    graph_release_id: str,
    points: Sequence[Mapping[str, Any]],
    source_kind: str = LINK_JOB_KIND,
    source_reference: str = "",
    replace: bool = True,
    refresh_projections: bool = True,
    data_root: Path | None = None,
) -> int:
    """Write link rows for a version under one release.

    ``points`` items carry ``part_id``, ``evidence_point_id`` and ``links``
    (iterables of ``{term_id, stable_key, role, weight}``). With ``replace``
    the existing rows of the same ``source_kind`` for this (version, release)
    are deleted first; migrated and teacher rows are never touched and stay as
    fallback for points the job did not cover. With ``refresh_projections=False``,
    the caller must refresh ownership and scope within the same transaction.
    """
    release = str(graph_release_id or "").strip()
    if not release:
        raise ValueError("graph_release_id is required")
    # Validate before any replacement. Appends must include the saved rows of
    # this source group; otherwise two individually valid writes could add two skills.
    evidence_row = connection.execute(
        "SELECT evidence_json FROM question_solution_evidence_versions WHERE evidence_version_id=?",
        (str(evidence_version_id),)).fetchone()
    evidence = load_stored_json(evidence_row[0]) if evidence_row else {}
    objective_parts = {str(part.get('part_id') or '') for part in evidence.get('parts', [])
                       if part.get('response_mode') == 'exact_objective'}
    grouped: dict[tuple[str, str], list] = {}
    for point in points:
        key = (str(point.get('part_id') or ''), str(point.get('evidence_point_id') or ''))
        grouped.setdefault(key, []).extend(point.get('links', []))
    if not replace:
        for part_id, pid, role, stable_key in connection.execute(
                "SELECT part_id,evidence_point_id,role,stable_key FROM effective_evidence_point_knowledge_links "
                "WHERE evidence_version_id=? AND graph_release_id=? AND source_kind=?",
                (str(evidence_version_id), release, source_kind)):
            if (key := (str(part_id), str(pid))) in grouped:
                grouped[key].append({'role': role, 'stable_key': stable_key})
    for (part_id, pid), links in grouped.items():
        if len(constrain_skill_links(links, objective=part_id in objective_parts)) != len(links):
            raise ValueError(f'判定点 {pid} 的关键步骤关联无效：客观结果点不挂关键步骤，解答步骤最多一个直接关键步骤')
    materialize_release_links(connection, str(evidence_version_id), release)
    if replace:
        connection.execute(
            """
            DELETE FROM evidence_point_knowledge_links
            WHERE evidence_version_id = ? AND graph_release_id = ?
              AND source_kind = ?
            """,
            (str(evidence_version_id), release, source_kind),
        )
    inserted = 0
    for point in points:
        direct = [
            link for link in point.get("links", [])
            if str(link.get("role") or "") == "direct"
        ]
        for link in point.get("links", []):
            role = str(link.get("role") or "").strip()
            if role not in _LINK_ROLES:
                raise ValueError(f"link role is invalid: {role!r}")
            term_id = str(link.get("term_id") or "").strip()
            if not term_id:
                raise ValueError("link term_id must not be empty")
            stable_key = str(link.get("stable_key") or term_id)
            weight = link.get("weight")
            weight = (
                float(weight)
                if weight is not None
                else (1.0 / len(direct) if role == "direct" and direct else 1.0)
            )
            connection.execute(
                """
                INSERT INTO evidence_point_knowledge_links (
                    evidence_version_id, question_id, part_id, evidence_point_id,
                    graph_release_id, role, term_id, stable_key,
                    resolution_status, weight, source_kind, source_reference
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'resolved', ?, ?, ?)
                """,
                (
                    str(evidence_version_id),
                    int(question_id),
                    str(point.get("part_id") or ""),
                    str(point.get("evidence_point_id") or ""),
                    release,
                    role,
                    term_id,
                    stable_key,
                    weight,
                    source_kind,
                    str(source_reference or ""),
                ),
            )
            inserted += 1
    if refresh_projections:
        refresh_question_scope_summary(connection, int(question_id), data_root=data_root)
        from question_bank.services.question_write_service import (
            refresh_derived_ownership_tags,
        )
        refresh_derived_ownership_tags(connection, int(question_id), data_root=data_root)
    return inserted


def materialize_release_links(connection: sqlite3.Connection, version: str, release: str) -> None:
    """Copy on edit, preserving every point and all publications using it."""
    dependents = connection.execute(
        "SELECT graph_release_id FROM evidence_link_release_sources "
        "WHERE evidence_version_id=? AND source_release_id=?", (version, release)
    ).fetchall()
    for row in dependents:
        materialize_release_links(connection, version, str(row[0]))
    if not connection.execute(
        "SELECT 1 FROM evidence_link_release_sources WHERE evidence_version_id=? AND graph_release_id=?",
        (version, release),
    ).fetchone():
        return
    columns = ("evidence_version_id,question_id,part_id,evidence_point_id,graph_release_id,"
               "role,term_id,stable_key,resolution_status,weight,source_kind,source_reference,created_at")
    rows = connection.execute(
        f"SELECT {columns} FROM effective_evidence_point_knowledge_links "
        "WHERE evidence_version_id=? AND graph_release_id=?", (version, release)
    ).fetchall()
    connection.executemany(
        f"INSERT OR IGNORE INTO evidence_point_knowledge_links({columns}) VALUES({','.join('?' for _ in range(13))})",
        [tuple(row) for row in rows],
    )
    connection.execute("DELETE FROM evidence_link_release_sources WHERE evidence_version_id=? AND graph_release_id=?",
                       (version, release))


def inherit_release_links(connection: sqlite3.Connection, *, db_path: Path, question_id: int,
                          evidence_version_id: str, graph_release_id: str, effective_only: bool = True,
                          source_release_id: str | None = None) -> int:
    """Bind a new publication to an existing physical group, without chains."""
    return inherit_release_links_many(
        connection, db_path=db_path,
        versions=[(int(question_id), str(evidence_version_id))],
        graph_release_id=graph_release_id, effective_only=effective_only,
        source_release_id=source_release_id)


def inherit_release_links_many(connection: sqlite3.Connection, *, db_path: Path,
                               versions: Sequence[tuple[int, str]], graph_release_id: str,
                               effective_only: bool = True,
                               source_release_id: str | None = None) -> int:
    """Batch form of :func:`inherit_release_links`; identical results.

    All link loads happen before any insert, which matches the per-version
    loop except when a version with no links of its own adopts a sibling
    version's rows: inside one question, rows carried forward under
    ``graph_release_id`` by an earlier sibling are adoption candidates for
    later siblings.  Those questions replay sequentially in the original
    order with the same metadata the loop would have seen, so adopted
    sources match exactly.  Returns the total carried row count.
    """
    release, wanted = str(graph_release_id), str(source_release_id or graph_release_id)
    pairs = [(int(qid), str(vid)) for qid, vid in versions]
    if not pairs:
        return 0
    unique = list(dict.fromkeys(v for _, v in pairs))
    snapshot = load_point_links(db_path, unique, wanted, connection=connection)
    present: set[str] = set()
    for start in range(0, len(unique), 500):
        batch = unique[start:start + 500]
        marks = ",".join("?" for _ in batch)
        present.update(str(row[0]) for row in connection.execute(
            "SELECT DISTINCT evidence_version_id FROM effective_evidence_point_knowledge_links "
            f"WHERE evidence_version_id IN ({marks})", batch))
    missing = {v for v in unique if v not in present}
    affected = {q for q, v in pairs if v in missing}
    active_keys: set[str] | None = None
    if effective_only:
        active_keys = {str(row[0]) for row in connection.execute(
            "SELECT stable_key FROM knowledge_graph_node_profiles "
            "WHERE release_id=? AND status='active'", (release,))}
    meta: dict[int, list[dict[str, Any]]] = {}
    evidence_by_q: dict[int, list[dict[str, Any]]] = {}
    if affected:
        qids = sorted(affected)
        for start in range(0, len(qids), 400):
            batch = qids[start:start + 400]
            marks = ",".join("?" for _ in batch)
            for row in _rows_as_dicts(connection.execute(
                    f"SELECT l.evidence_version_id,l.question_id,l.evidence_point_id,l.graph_release_id,l.role,l.term_id,"
                    f"l.stable_key,l.resolution_status,l.weight,l.source_kind,l.created_at,l.link_order "
                    f"FROM effective_evidence_point_knowledge_links l WHERE l.question_id IN ({marks})",
                    batch)):
                meta.setdefault(int(row["question_id"]), []).append(row)
        evidence_ids = list(dict.fromkeys([*missing,
            *(str(row["evidence_version_id"]) for rows in meta.values() for row in rows)]))
        for start in range(0, len(evidence_ids), 500):
            batch = evidence_ids[start:start + 500]
            marks = ",".join("?" for _ in batch)
            for row in _rows_as_dicts(connection.execute(
                    f"SELECT evidence_version_id,question_id,evidence_json,status,graph_release_id "
                    f"FROM question_solution_evidence_versions "
                    f"WHERE evidence_version_id IN ({marks})", batch)):
                evidence_by_q.setdefault(int(row["question_id"]), []).append(row)
    virtual: dict[int, list[dict[str, Any]]] = {q: [] for q in affected}
    deferred: list[tuple] = []
    seen: set[str] = set()
    total = 0
    for qid, version in pairs:
        if version in seen:
            continue
        seen.add(version)
        if qid in affected:
            if version in missing:
                adopted = _adopted_point_metadata(
                    [version], evidence_by_q.get(qid, []),
                    [*meta.get(qid, []), *virtual[qid]], wanted)
                links = _links_by_version(adopted, wanted).get(version, {})
            else:
                links = snapshot.get(version, {})
            count, params = _inherit_release_links_one(
                connection, qid, version, release, effective_only,
                source_release_id, links, active_keys)
            total += count
            if params is not None:
                connection.execute(
                    "INSERT INTO evidence_link_release_sources(evidence_version_id,question_id,"
                    "graph_release_id,source_release_id,allowed_keys_json,effective_only,"
                    "source_reference) VALUES(?,?,?,?,?,?,?)", params)
                virtual[qid].extend(_rows_as_dicts(connection.execute(
                    "SELECT * FROM effective_evidence_point_knowledge_links "
                    "WHERE evidence_version_id=? AND graph_release_id=?",
                    (version, release))))
        else:
            count, params = _inherit_release_links_one(
                connection, qid, version, release, effective_only,
                source_release_id, snapshot.get(version, {}), active_keys)
            total += count
            if params is not None:
                deferred.append(params)
    connection.executemany(
        "INSERT INTO evidence_link_release_sources(evidence_version_id,question_id,"
        "graph_release_id,source_release_id,allowed_keys_json,effective_only,"
        "source_reference) VALUES(?,?,?,?,?,?,?)", deferred)
    return total


def _inherit_release_links_one(connection: sqlite3.Connection, question_id: int,
                               version: str, release: str, effective_only: bool,
                               source_release_id: str | None,
                               links: Mapping[str, tuple[KnowledgeLink, ...]],
                               active_keys: set[str] | None) -> tuple[int, tuple | None]:
    """Decide one version's inheritance from preloaded links.

    Returns ``(carried_row_count, insert_params_or_None)``.  The caller
    performs the insert so batched callers can defer it via executemany.
    """
    carrying = effective_only
    source = next((link.graph_release_id for group in links.values()
                   for link in group), "")
    if not source or source == release:
        return 0, None
    rows = _rows_as_dicts(connection.execute(
        "SELECT * FROM effective_evidence_point_knowledge_links WHERE evidence_version_id=? AND graph_release_id=?",
        (version, source)))
    allowed = None
    if effective_only:
        if active_keys is None:
            active_keys = {str(row[0]) for row in connection.execute(
                "SELECT stable_key FROM knowledge_graph_node_profiles WHERE release_id=? AND status='active'", (release,))}
        chosen = {link.stable_key for group in links.values() for link in group if link.stable_key in active_keys}
        rows = [row for row in rows if row["stable_key"] in chosen]
        allowed = json.dumps(sorted(chosen), separators=(",", ":"))
    inherited = connection.execute(
        "SELECT source_release_id,allowed_keys_json,effective_only,source_reference FROM evidence_link_release_sources "
        "WHERE evidence_version_id=? AND graph_release_id=?", (version, source)).fetchone()
    if inherited:
        physical_source = str(inherited[0])
        if not effective_only:
            allowed = inherited[1]
        effective_only = effective_only or bool(inherited[2])
        reference = inherited[3]
    else:
        physical_source, reference = source, None
    if not rows:
        return 0, None
    if carrying:
        reference = f"carry_forward:{source}"
    params = (version, int(question_id), release, physical_source, allowed,
              int(effective_only), reference)
    return len(rows), params


def carry_forward_effective_links(
    connection: sqlite3.Connection,
    *,
    db_path: Path,
    question_id: int,
    evidence_version_id: str,
    graph_release_id: str,
    skip_points: Collection[str],
) -> int:
    """Copy a version's effective links into ``graph_release_id``.

    The caller holds a write transaction (``BEGIN IMMEDIATE``).  When the
    version's effective link group still sits under an older release, every
    effective row of every point not in ``skip_points`` is copied into
    ``graph_release_id`` so that writes under the new release do not make
    the untouched points lose their links on the read side.  ``link_job``
    rows take precedence within a point, and rows whose stable key is not
    an active node of the target release are skipped.  Returns the number
    of inserted rows; a no-op (0) when the effective group is already the
    target release or the version has no links.
    """
    release = str(graph_release_id)
    version = str(evidence_version_id)
    materialize_release_links(connection, version, release)
    skipped = {str(point) for point in skip_points}
    grouped = load_point_links(
        Path(db_path), [version], release, connection=connection
    )
    effective = grouped.get(version, {})
    group_release = next(
        (
            link.graph_release_id
            for links in effective.values()
            for link in links
        ),
        "",
    )
    inserted = 0
    if group_release and group_release != release:
        active_keys = {
            str(row[0])
            for row in connection.execute(
                "SELECT stable_key FROM knowledge_graph_node_profiles "
                "WHERE release_id = ? AND status = 'active'",
                (release,),
            )
        }
        raw_rows = _rows_as_dicts(
            connection.execute(
                """
                SELECT evidence_point_id, part_id, role, term_id, stable_key,
                       resolution_status, weight, source_kind
                FROM effective_evidence_point_knowledge_links
                WHERE evidence_version_id = ? AND graph_release_id = ?
                """,
                (version, group_release),
            )
        )
        by_point: dict[str, list[dict[str, Any]]] = {}
        for row in raw_rows:
            by_point.setdefault(str(row["evidence_point_id"]), []).append(row)
        for point_id, rows in by_point.items():
            if point_id in skipped:
                continue
            job_rows = [
                row for row in rows if str(row["source_kind"]) == LINK_JOB_KIND
            ]
            for row in job_rows or rows:
                stable_key = str(row["stable_key"] or "")
                if not stable_key or stable_key not in active_keys:
                    continue
                connection.execute(
                    """
                    INSERT OR IGNORE INTO evidence_point_knowledge_links (
                        evidence_version_id, question_id, part_id,
                        evidence_point_id, graph_release_id, role, term_id,
                        stable_key, resolution_status, weight, source_kind,
                        source_reference
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        version,
                        int(question_id),
                        str(row["part_id"]),
                        point_id,
                        release,
                        str(row["role"]),
                        str(row["term_id"]),
                        stable_key,
                        str(row["resolution_status"]),
                        float(row["weight"]),
                        str(row["source_kind"]),
                        f"carry_forward:{group_release}",
                    ),
                )
                inserted += 1
    return inserted


def link_points_to_skill(
    connection: sqlite3.Connection,
    *,
    db_path: Path,
    question_id: int,
    evidence_version_id: str,
    graph_release_id: str,
    point_skills: Mapping[str, str],
    part_ids: Mapping[str, str],
    source_reference: str,
) -> int:
    """Link specific evidence points to a skill under the active release.

    The caller holds a write transaction (``BEGIN IMMEDIATE``).  When the
    version's effective link group still sits under an older release, every
    effective row of every untouched point is first copied into
    ``graph_release_id`` so the read-side switch to the active-release group
    does not silently drop the other points' links.  For each target point
    its existing ``link_job`` rows under the release are replaced by one
    ``direct`` link to the skill (weight 1.0) plus copies of the point's
    effective knowledge, type and prerequisite links; only previous direct
    skill links are dropped. Returns the number of inserted rows.
    """
    release = str(graph_release_id or "").strip()
    if not release:
        raise ValueError("graph_release_id is required")
    version = str(evidence_version_id)
    if not point_skills:
        return 0
    return _link_points_to_skill_locked(
        connection,
        db_path=Path(db_path),
        question_id=question_id,
        evidence_version_id=version,
        graph_release_id=release,
        point_skills=point_skills,
        part_ids=part_ids,
        source_reference=source_reference,
    )


def _link_points_to_skill_locked(
    connection: sqlite3.Connection,
    *,
    db_path: Path,
    question_id: int,
    evidence_version_id: str,
    graph_release_id: str,
    point_skills: Mapping[str, str],
    part_ids: Mapping[str, str],
    source_reference: str,
) -> int:
    release = str(graph_release_id)
    version = str(evidence_version_id)
    grouped = load_point_links(
        Path(db_path), [version], release, connection=connection
    )
    effective = grouped.get(version, {})
    inserted = carry_forward_effective_links(
        connection,
        db_path=Path(db_path),
        question_id=question_id,
        evidence_version_id=version,
        graph_release_id=release,
        skip_points=set(point_skills),
    )
    for point_id in point_skills:
        connection.execute(
            """
            DELETE FROM evidence_point_knowledge_links
            WHERE evidence_version_id = ? AND graph_release_id = ?
              AND evidence_point_id = ? AND source_kind = ?
            """,
            (version, release, str(point_id), LINK_JOB_KIND),
        )
    points = []
    for point_id, skill_key in point_skills.items():
        links = [
            {
                "term_id": str(skill_key),
                "stable_key": str(skill_key),
                "role": "direct",
                "weight": 1.0,
            }
        ]
        for link in effective.get(str(point_id), ()):
            if link.role == "direct" and link.stable_key.startswith('sk_'):
                continue
            links.append(
                {
                    "term_id": link.term_id,
                    "stable_key": link.stable_key,
                    "role": link.role,
                    "weight": link.weight,
                }
            )
        points.append(
            {
                "part_id": str(part_ids.get(str(point_id)) or ""),
                "evidence_point_id": str(point_id),
                "links": links,
            }
        )
    inserted += replace_point_links(
        connection,
        evidence_version_id=version,
        question_id=int(question_id),
        graph_release_id=release,
        points=points,
        source_kind=LINK_JOB_KIND,
        source_reference=str(source_reference or ""),
        replace=False,
    )
    return inserted


def skill_layer_report(
    connection: sqlite3.Connection,
    graph_release_id: str,
) -> dict[str, Any]:
    """Read-only routine report: underused skills and co-occurring pairs."""
    latest = """
        SELECT v.evidence_version_id, v.question_id
        FROM question_solution_evidence_versions v
        JOIN (
            SELECT question_id, MAX(created_at) AS max_created
            FROM question_solution_evidence_versions
            WHERE status IN ('proposed', 'approved')
            GROUP BY question_id
        ) m
          ON m.question_id = v.question_id AND m.max_created = v.created_at
        WHERE v.status IN ('proposed', 'approved')
    """
    usage_rows = connection.execute(
        f"""
        SELECT l.stable_key, l.question_id
        FROM effective_evidence_point_knowledge_links l
        JOIN ({latest}) m ON m.evidence_version_id = l.evidence_version_id
        WHERE l.graph_release_id = ? AND l.role = 'direct'
          AND l.resolution_status = 'resolved'
        """,
        (str(graph_release_id),),
    ).fetchall()
    questions_by_skill: dict[str, set[int]] = {}
    for row in usage_rows:
        questions_by_skill.setdefault(str(row["stable_key"]), set()).add(
            int(row["question_id"])
        )
    skill_names = {
        str(row["stable_key"]): str(row["display_name"] or "")
        for row in connection.execute(
            """
            SELECT stable_key, display_name FROM knowledge_tag_identities
            WHERE status = 'active' AND stable_key LIKE 'sk\\_%' ESCAPE '\\'
            """
        )
    }
    skills = [
        {
            "stable_key": key,
            "display_name": name,
            "question_count": len(questions_by_skill.get(key, set())),
            "underused": len(questions_by_skill.get(key, set())) < 5,
        }
        for key, name in sorted(skill_names.items())
    ]
    # Co-occurrence: skill pairs linked from the same question.
    skills_by_question: dict[int, set[str]] = {}
    for row in usage_rows:
        key = str(row["stable_key"])
        if key in skill_names:
            skills_by_question.setdefault(int(row["question_id"]), set()).add(key)
    pair_counts: dict[tuple[str, str], int] = {}
    for keys in skills_by_question.values():
        ordered = sorted(keys)
        for index, left in enumerate(ordered):
            for right in ordered[index + 1:]:
                pair_counts[(left, right)] = pair_counts.get((left, right), 0) + 1
    pairs = [
        {
            "left": left,
            "right": right,
            "shared_questions": shared,
            "cooccurrence": round(
                shared
                / min(
                    len(questions_by_skill.get(left, {0})) or 1,
                    len(questions_by_skill.get(right, {0})) or 1,
                ),
                4,
            ),
        }
        for (left, right), shared in sorted(pair_counts.items())
        if shared >= 3
        and shared
        / min(
            len(questions_by_skill.get(left, {0})) or 1,
            len(questions_by_skill.get(right, {0})) or 1,
        )
        > 0.9
    ]
    return {
        "graph_release_id": str(graph_release_id),
        "linked_questions": len(skills_by_question),
        "skills": skills,
        "underused_skills": [item for item in skills if item["underused"]],
        "cooccurring_pairs": pairs,
    }


__all__ = [
    "KnowledgeLink",
    "LINK_JOB_KIND",
    "MIGRATED_KIND",
    "TEACHER_KIND",
    "load_point_links",
    "carry_forward_effective_links",
    "direct_links_for_part",
    "direct_targets_for_part",
    "drop_later_chapter_supporting_links",
    "link_points_to_skill",
    "links_from_embedded",
    "project_embedded_links",
    "replace_point_links",
    "skill_layer_report",
]
