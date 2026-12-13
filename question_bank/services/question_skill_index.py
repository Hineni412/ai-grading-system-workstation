"""Skill browsing projections from the authoritative current evidence readers."""
from __future__ import annotations

import json
import sqlite3
from collections import Counter, defaultdict
from collections.abc import MutableMapping
from pathlib import Path
from statistics import median
from typing import Any
from question_bank.current_knowledge import CurrentKnowledgeResolver, CurrentKnowledgeUnavailable

from question_bank.question_types import chapter_target_kinds, is_type_key
from question_bank.solution_evidence.contracts import requires_key_step
from question_bank.solution_evidence.knowledge_links import load_point_links, reviewed_skill_points
from question_bank.solution_evidence.part_assessments import SourceHash, load_profiles
from question_bank.taxonomy.curriculum_catalog import (
    curriculum_knowledge_ancestors, curriculum_knowledge_node, curriculum_volume,
)


def short_node_name(value: str) -> str:
    return value.replace("/", "｜").replace("|", "｜").split("｜")[-1].strip().removeprefix("技能·").removeprefix("题型·")


def _anchor_names(volume: dict[str, Any]) -> dict[str, str]:
    names = {chapter['display_name']: chapter['knowledge_id'] for chapter in volume['chapters']}
    for chapter in volume['chapters']:
        for section in chapter['sections']:
            names[section['display_name']] = section['knowledge_id']
            names.update({point['display_name']: point['id'] for point in section['knowledge_points']})
    return names


def _anchor_key(value: str, volume: dict[str, Any], names=None) -> str:
    if curriculum_knowledge_node(value):
        return value
    names = names if names is not None else _anchor_names(volume)
    path = value.replace('/', '｜').replace('|', '｜')
    # Match the longest whole path prefix without scanning every anchor.
    while path not in names:
        path, separator, _ = path.rpartition('｜')
        if not separator:
            return ''
    return names[path]


def skill_anchor_ids(node_row, volume: dict[str, Any], *, names=None) -> list[str]:
    """Resolve this volume's anchors, promoting knowledge points to sections."""
    anchors = []
    for raw in json.loads(node_row['curriculum_anchors_json']):
        anchor = _anchor_key(raw, volume, names)
        target = curriculum_knowledge_node(anchor)
        if not target or target['volume_id'] != volume['id']:
            continue
        if target['level'] == 3:
            anchor = target['parent_id']
        if anchor not in anchors:
            anchors.append(anchor)
    return anchors


def volume_uses_key_steps(conn: sqlite3.Connection, volume_id: object) -> bool:
    """Whether this volume keeps an active key-step (sk_) vocabulary.

    True only when the active standard anchors at least one active sk_ node in
    this volume and its chapters train on something other than pure knowledge
    points (type or skill rules). Repair previews and skill-candidate runs must
    not offer key-step gaps or candidates outside these volumes.
    """
    volume = curriculum_volume(volume_id=str(volume_id or "").strip())
    if volume is None:
        return False
    try:
        resolver = CurrentKnowledgeResolver.from_connection(conn)
    except (CurrentKnowledgeUnavailable, sqlite3.Error):
        return False
    kinds = chapter_target_kinds(resolver, volume["id"])
    if not kinds or not any(kind != "knowledge" for kind in kinds.values()):
        return False
    rows = conn.execute(
        "SELECT curriculum_anchors_json FROM knowledge_graph_node_profiles "
        "WHERE release_id=(SELECT release_id FROM knowledge_graph_releases WHERE status='active') "
        "AND status='active' AND stable_key LIKE 'sk\\_%' ESCAPE '\\'")
    names = _anchor_names(volume)
    return any(skill_anchor_ids({"curriculum_anchors_json": row[0]}, volume, names=names) for row in rows)


def _skill_nodes(conn: sqlite3.Connection, release_id: str | None, keys=None) -> dict[str, Any]:
    columns = "*" if keys is None else "stable_key, display_name"
    restriction = "" if keys is None else " AND stable_key IN (SELECT value FROM json_each(?))"
    parameters = (release_id,) if keys is None else (release_id, json.dumps(sorted(keys)))
    return {str(row["stable_key"]): dict(row) for row in conn.execute(
        f"SELECT {columns} FROM knowledge_graph_node_profiles WHERE release_id=? AND status='active'" + restriction,
        parameters)}


def point_display_labels(db_path: Path, version: str) -> dict[str, dict[str, list[str]]]:
    """Resolve this card's adopted links against the vocabulary used by those links."""
    from question_bank.solution_evidence.part_assessments import reading

    with reading(db_path) as conn:
        points = load_point_links(db_path, [version], None, connection=conn).get(version, {})
        links = [link for group in points.values() for link in group
                 if link.resolution_status == "resolved" and link.stable_key]
        if not links:
            return {}
        names = _skill_nodes(conn, links[0].graph_release_id, {link.stable_key for link in links})
    result = {}
    for point_id, group in points.items():
        labels = {"knowledge": [], "skills": [], "prerequisites": []}
        for link in group:
            key = link.stable_key
            if link.resolution_status != "resolved" or not key or is_type_key(key):
                continue
            node = curriculum_knowledge_node(key) or {}
            if link.role == "supporting_prerequisite":
                field = "prerequisites"
            elif link.role == "direct" and key.startswith("sk_"):
                field = "skills"
            elif link.role == "direct" and node.get("level") == 3:
                field = "knowledge"
            else:
                continue
            name = short_node_name(str(names.get(key, {}).get("display_name") or node.get("label") or ""))
            if name and name not in labels[field]:
                labels[field].append(name)
        if any(labels.values()):
            result[point_id] = labels
    return result


def load_skill_inventory(conn: sqlite3.Connection, question_ids=None, *, include_nodes: bool = True) -> dict[str, Any]:
    """只读题目归属和节点；不打开题目正文或图片。"""
    active = conn.execute("SELECT release_id FROM knowledge_graph_releases WHERE status='active'").fetchone()
    release = str(active[0]) if active else None
    nodes = _skill_nodes(conn, release) if include_nodes else {}
    restriction = "" if question_ids is None else " AND q.id IN (SELECT value FROM json_each(?))"
    parameters = () if question_ids is None else (json.dumps(sorted(set(question_ids))),)
    questions = {int(row["id"]): dict(row) for row in conn.execute(
        "SELECT q.id,q.question_type,q.difficulty FROM questions q "
        "JOIN papers p ON p.id=q.paper_id WHERE q.is_deleted=0 AND COALESCE(p.import_status,'')<>'deleted'" + restriction,
        parameters)}
    members: dict[int, set[int]] = defaultdict(set)
    volumes: dict[str, set[int]] = defaultdict(set)
    paper_volumes: dict[int, str | None] = {}
    entrance_papers: dict[int, bool] = {}
    entrance_ids: set[int] = set()
    from question_bank.services.exam_reference import is_entrance_paper
    member_filter = "" if question_ids is None else " WHERE id IN (SELECT value FROM json_each(?))"
    occurrence_filter = "" if question_ids is None else " WHERE question_id IN (SELECT value FROM json_each(?))"
    for row in conn.execute(
        "SELECT p.id,p.grade,p.semester,p.textbook_version,p.title,p.exam_type,"
        "json_group_array(q.id) AS question_ids FROM papers p "
        "JOIN (SELECT id,paper_id FROM questions" + member_filter +
        " UNION SELECT question_id,paper_id FROM paper_question_occurrences" + occurrence_filter + ") m "
        "ON m.paper_id=p.id JOIN questions q ON q.id=m.id "
        "WHERE q.is_deleted=0 AND COALESCE(p.import_status,'')<>'deleted' GROUP BY p.id", parameters * 2):
        question_ids = set(json.loads(row["question_ids"])) & questions.keys()
        if not question_ids:
            continue
        paper_id = int(row["id"])
        members[paper_id].update(question_ids)
        if paper_id not in entrance_papers:
            entrance_papers[paper_id] = is_entrance_paper(dict(row))
        if entrance_papers[paper_id]:
            entrance_ids.update(question_ids)
        if paper_id not in paper_volumes:
            volume = curriculum_volume(grade=row["grade"], semester=row["semester"], textbook_version=row["textbook_version"])
            paper_volumes[paper_id] = volume["id"] if volume else None
        volume_id = paper_volumes[paper_id]
        if volume_id:
            volumes[volume_id].update(question_ids)
    return {"release": release, "nodes": nodes, "questions": questions,
            "members": dict(members), "volumes": dict(volumes), "entrance_ids": entrance_ids}


def entrance_ids_by_volume(
    conn: sqlite3.Connection,
    db_path: Path,
    data_root: Path | None,
    inventory: dict[str, Any],
    volume_ids,
) -> tuple[set[int], set[int]]:
    """Entrance-exam question ids scoped to the given teaching volumes.

    Returns ``(placed, unplaced)``: ``placed`` questions carry direct
    knowledge resolving to one of ``volume_ids`` — the same rule the
    question list applies; ``unplaced`` questions have no direct knowledge
    resolving to any volume (e.g. not yet analysed) and may be surfaced in
    every volume by callers that need them.
    """
    from question_bank.services.question_projection import knowledge_keys
    wanted = {str(volume_id) for volume_id in volume_ids}
    keys = knowledge_keys(conn, db_path, data_root, inventory["entrance_ids"])
    placed: set[int] = set()
    unplaced: set[int] = set()
    for qid in inventory["entrance_ids"]:
        volumes = {node["volume_id"] for key in keys.get(qid, ())
                   if (node := curriculum_knowledge_node(key))}
        if not volumes:
            unplaced.add(qid)
        elif volumes & wanted:
            placed.add(qid)
    return placed, unplaced


def build_skill_snapshot(
    conn: sqlite3.Connection, db_path: Path, data_root: Path | None,
    *, inventory: dict[str, Any] | None = None, question_ids: tuple[int, ...] | None = None,
    source_hashes: MutableMapping[int, SourceHash] | None = None,
    profiles: dict[int, Any] | None = None,
) -> dict[str, Any]:
    inventory = inventory if inventory is not None else load_skill_inventory(conn)
    release, nodes = inventory["release"], inventory["nodes"]
    questions = inventory["questions"] if question_ids is None else {
        qid: inventory["questions"][qid] for qid in question_ids if qid in inventory["questions"]}
    selected = set(questions)
    members = {key: ids & selected for key, ids in inventory["members"].items()}
    volumes = {key: ids & selected for key, ids in inventory["volumes"].items()}
    if profiles is None:
        profiles = load_profiles(db_path, list(questions), connection=conn, data_root=data_root,
                                 source_hashes=source_hashes)
    usable = {qid: profile for qid, profile in profiles.items() if profile.get("available")}
    links = load_point_links(db_path, [profile["evidence_version_id"] for profile in usable.values()], release, connection=conn)
    parts = _profile_parts(usable, links, reviewed_skill_points(conn, usable))
    tag_aggregates = _tag_aggregates(conn, set(questions), nodes)
    return _assemble_skill_snapshot(inventory, questions, members, volumes,
                                    profiles, usable, parts, tag_aggregates)


def _profile_parts(
    usable: dict[int, Any],
    links: dict[str, Any],
    skill_reviews: dict[str, dict[str, str]] | None = None,
) -> dict[int, dict[str, Any]]:
    """每题证据投影：技能命中、题型命中、判定点数、缺口、知识点覆盖。"""
    parts: dict[int, dict[str, Any]] = {}
    for qid, profile in usable.items():
        skills: dict[str, list[dict[str, str]]] = {}
        diagnostic_skills: dict[str, list[dict[str, str]]] = {}
        types: dict[str, list[dict[str, str]]] = {}
        point_links = links.get(profile["evidence_version_id"], {})
        number = 0
        gaps: list[dict[str, Any]] = []
        knowledge: set[str] = set()
        coverage: set[str] = set()
        required_step_count = 0
        for part in profile["evidence"].get("parts", []):
            part_id = str(part.get("part_id") or "")
            objective = str(part.get("response_mode") or "") == "exact_objective"
            step_required = requires_key_step(part)
            for point in part.get("evidence_points", []):
                number += 1
                required_step_count += int(step_required)
                point_id = str(point["evidence_point_id"])
                point_link_rows = point_links.get(point_id, ())
                has_skill_link = False
                has_prerequisite_skill = False
                for link in point_link_rows:
                    if (link.role == 'supporting_prerequisite' and link.resolution_status == 'resolved'
                            and link.stable_key.startswith('sk_')):
                        has_prerequisite_skill = True
                    if (link.role in {'direct', 'supporting_prerequisite'}
                            and link.resolution_status == 'resolved'
                            and not link.stable_key.startswith('sk_') and not is_type_key(link.stable_key)):
                        fine = curriculum_knowledge_node(link.stable_key)
                        if fine and fine['level'] == 3:
                            coverage.add(link.stable_key)
                    if link.role == 'direct' and link.resolution_status == 'resolved':
                        if is_type_key(link.stable_key):
                            types.setdefault(link.stable_key, []).append({'point_id': point_id, 'point_label': str(point.get('target') or '')})
                        elif not link.stable_key.startswith('sk_'):
                            anchor = curriculum_knowledge_node(link.stable_key)
                            if anchor and anchor['level'] == 3:
                                knowledge.add(link.stable_key)
                    if link.role == "direct" and link.resolution_status == "resolved" and link.stable_key.startswith("sk_"):
                        has_skill_link = True
                        hit = {"point_id": point_id, "point_label": f"判定点 {number}：{point.get('target', '')}"}
                        if hit not in skills.setdefault(link.stable_key, []):
                            skills[link.stable_key].append(hit)
                reviewed = (skill_reviews or {}).get(str(profile['evidence_version_id']), {})
                if step_required and not has_skill_link and point_id not in reviewed:
                    gaps.append({"point_id": point_id, "part_id": part_id, "number": number,
                                 "prerequisite_skill_linked": has_prerequisite_skill,
                                 "target": str(point.get("target") or ""),
                                 "observable_evidence": str(point.get("observable_evidence") or ""),
                                 "direct_keys": [link.stable_key for link in point_link_rows
                                                 if link.role == "direct" and link.resolution_status == "resolved"
                                                 and link.stable_key and not link.stable_key.startswith("sk_")]})
                if not objective:
                    candidates = [link for link in point_link_rows if link.resolution_status == 'resolved' and link.stable_key.startswith('sk_')]
                    selected = [link for link in candidates if link.role == 'direct'] or [
                        link for link in candidates if link.role == 'supporting_prerequisite']
                    for key in dict.fromkeys(link.stable_key for link in selected):
                        diagnostic_skills.setdefault(key, []).append({'point_id': point_id,
                            'point_label': f"判定点 {number}：{point.get('target', '')}"})
        parts[qid] = {"skills": skills, "diagnostic_skills": diagnostic_skills, "types": types, "point_count": number,
                      "nonobjective_points": required_step_count,
                      "gaps": gaps, "evidence_version_id": str(profile["evidence_version_id"]),
                      "knowledge": knowledge, "coverage": coverage}
    return parts


def _tag_aggregates(
    conn: sqlite3.Connection,
    questions: set[int],
    nodes: dict[str, Any],
    *, topic_order: dict | None = None,
) -> dict[str, Any]:
    """question_tags 派生的聚合：题型归属、主题、章节。标签扫描本身很轻。"""
    topics: dict[str, set[int]] = defaultdict(set)
    topic_keys: dict[str, str] = {}
    sections: dict[str, set[int]] = defaultdict(set)
    by_type: dict[str, set[int]] = defaultdict(set)
    resolver = None
    resolver_loaded = False
    primary_types: dict[int, str] = {}
    secondary_types: dict[int, list[str]] = defaultdict(list)
    resolved_topics: dict[str, tuple[str, str] | None] = {}
    wanted = "tag_type IN ('knowledge_point','secondary_type','curriculum_section','exam_scope')"
    if len(questions) > 2000:
        rows = conn.execute(f"SELECT question_id,tag_type,tag_value,id FROM question_tags WHERE {wanted} "
                            "ORDER BY tag_type,tag_value,id").fetchall()
    else:
        # A few questions read through the question index; keep the same row order.
        ids = sorted(questions)
        rows = []
        for start in range(0, len(ids), 500):
            batch = ids[start:start + 500]
            rows.extend(conn.execute(
                f"SELECT question_id,tag_type,tag_value,id FROM question_tags WHERE {wanted} "
                f"AND question_id IN ({','.join('?' for _ in batch)})", batch).fetchall())
        rows.sort(key=lambda row: (row[1], row[2], row[3]))
    for row in rows:
        qid = int(row["question_id"])
        if qid not in questions:
            continue
        if row['tag_type'] == 'secondary_type':
            if is_type_key(row['tag_value']) and row['tag_value'] in nodes:
                secondary_types[qid].append(str(row['tag_value']))
            continue
        if row["tag_type"] == "knowledge_point":
            value = str(row['tag_value'])
            if is_type_key(value):
                if value in nodes:
                    primary_types.setdefault(qid, value)
                    by_type[value].add(qid)
                continue
            if value not in resolved_topics:
                if not resolver_loaded:
                    try:
                        resolver = CurrentKnowledgeResolver.from_connection(conn)
                    except CurrentKnowledgeUnavailable:
                        resolver = None
                    resolver_loaded = True
                term = resolver.canonical_term(value) if resolver else None
                targets = resolver.resolve(value) if resolver else ()
                target = next((item for item in targets if item.stable_key.startswith('kp_')), None)
                resolved_topics[value] = (term[1] if term else value, target.stable_key) if target else None
            resolved = resolved_topics[value]
            if resolved:
                value, topic_key = resolved
                if is_type_key(topic_key):
                    primary_types.setdefault(qid, topic_key)
                    by_type[topic_key].add(qid)
                    continue
                topic_keys[value] = topic_key
                topics[value].add(qid)
                if topic_order is not None:
                    topic_order.setdefault((qid, value), (str(row['tag_value']), int(row['id'])))
        else:
            sections[str(row["tag_value"])].add(qid)
    return {"primary_types": primary_types, "secondary_types": dict(secondary_types),
            "by_type": dict(by_type), "topics": dict(topics), "topic_keys": topic_keys,
            "sections": dict(sections)}


def _assemble_skill_snapshot(
    inventory: dict[str, Any],
    questions: dict[int, Any],
    members: dict[Any, set[int]],
    volumes: dict[Any, set[int]],
    profiles: dict[int, Any],
    usable: dict[int, Any],
    parts: dict[int, dict[str, Any]],
    tag_aggregates: dict[str, Any],
) -> dict[str, Any]:
    """由每题投影还原聚合并按原构建顺序落位。"""
    by_skill: dict[str, set[int]] = defaultdict(set)
    by_question: dict[int, dict[str, list[dict[str, str]]]] = {}
    diagnostic_skills_by_question: dict[int, dict[str, list[dict[str, str]]]] = {}
    type_hits: dict[int, dict[str, list[dict[str, str]]]] = {}
    point_counts: dict[int, int] = {}
    gap_points: dict[int, list[dict[str, Any]]] = {}
    evidence_versions: dict[int, str] = {}
    knowledge_by_question: dict[int, set[str]] = {}
    knowledge_coverage_by_question: dict[int, set[str]] = {}
    for qid in usable:
        part = parts[qid]
        by_question[qid] = part["skills"]
        diagnostic_skills_by_question[qid] = part['diagnostic_skills']
        type_hits[qid] = part["types"]
        point_counts[qid] = part["point_count"]
        evidence_versions[qid] = part["evidence_version_id"]
        if part["gaps"]:
            gap_points[qid] = part["gaps"]
        if part["knowledge"]:
            knowledge_by_question[qid] = part["knowledge"]
        if part["coverage"]:
            knowledge_coverage_by_question[qid] = part["coverage"]
        for skill_key in part["skills"]:
            by_skill[skill_key].add(qid)
    for qid in inventory.get("entrance_ids", ()):
        for key in knowledge_by_question.get(qid, ()):
            node = curriculum_knowledge_node(key)
            if node:
                volumes.setdefault(node["volume_id"], set()).add(qid)
    release, nodes = inventory["release"], inventory["nodes"]
    return {"release": release, "nodes": nodes, "questions": questions, "members": dict(members),
            'diagnostic_skills_by_question': diagnostic_skills_by_question,
            "volumes": dict(volumes), "by_skill": dict(by_skill), "by_question": by_question,
            "point_counts": point_counts, "no_usable": set(questions) - set(usable),
            # 只要求答案的题目不计入缺关键步骤。
            "unlinked": {qid for qid in questions if not by_question.get(qid)
                         and parts.get(qid, {}).get("nonobjective_points", 0) > 0},
            "evidence_versions": evidence_versions, "gap_points": gap_points,
            "primary_types": tag_aggregates["primary_types"],
            "secondary_types": tag_aggregates["secondary_types"],
            "by_type": tag_aggregates["by_type"], "type_hits": type_hits,
            "knowledge_by_question": knowledge_by_question,
            "knowledge_coverage_by_question": knowledge_coverage_by_question,
            "profiles": profiles,
            "topics": tag_aggregates["topics"], "topic_keys": tag_aggregates["topic_keys"],
            "sections": tag_aggregates["sections"]}


def _profile_order_keys(
    conn: sqlite3.Connection,
    question_ids,
) -> dict[int, tuple[int, Any, int]]:
    """每题在 load_profiles 输出中的次序键（选中版本行的 (approved, created_at, rowid)）。"""
    ids = sorted(int(qid) for qid in question_ids)
    keys: dict[int, tuple[int, Any, int]] = {}
    for start in range(0, len(ids), 500):
        batch = ids[start:start + 500]
        marks = ",".join("?" for _ in batch)
        for row in conn.execute(
            "SELECT question_id, status = 'approved', created_at, rowid "
            "FROM question_solution_evidence_versions "
            "WHERE status IN ('proposed', 'approved') "
            f"AND question_id IN ({marks})",
            batch,
        ):
            key = (int(row[1]), row[2] if row[2] is not None else "", int(row[3]))
            qid = int(row["question_id"])
            if qid not in keys or key > keys[qid]:
                keys[qid] = key
    return keys


def skill_index(snapshot: dict[str, Any], volume_id: str, review_ids: set[int], *,
                previous: dict[str, Any] | None = None, changed_keys: set[str] | None = None) -> dict[str, Any]:
    volume = curriculum_volume(volume_id=volume_id)
    if volume is None:
        raise ValueError("请选择有效的教学学期")
    ids = snapshot["volumes"].get(volume_id, set())
    anchor_names = _anchor_names(volume)
    def stats(question_ids: set[int]) -> dict[str, Any]:
        selected = question_ids & ids
        types = Counter(snapshot["questions"][qid]["question_type"] for qid in selected)
        difficulties = []
        for qid in selected:
            try:
                difficulty = float(snapshot["questions"][qid]["difficulty"])
            except (ValueError, TypeError):
                continue
            if 1 <= difficulty <= 10:
                difficulties.append(difficulty)
        return {"question_count": len(selected),
                "type_counts": {kind: types[kind] for kind in ("选择题", "多选题", "填空题", "解答题")},
                "difficulty": {"min": min(difficulties), "median": median(difficulties), "max": max(difficulties)} if difficulties else None,
                "criteria_needs_review_count": len(selected & review_ids)}

    previous_skills = {row['stable_key']: row for chapter in (previous or {}).get('chapters', [])
        for row in [*chapter['cross_section_skills'], *(row for section in chapter['sections'] for row in section['skills'])]}
    previous_types = {row['value']: row for row in (previous or {}).get('types', [])}
    previous_topic_sections: dict[str, list[tuple[str, str]]] = defaultdict(list)
    for chapter in (previous or {}).get('chapters', []):
        for section in chapter['sections']:
            for topic in section['topics']:
                previous_topic_sections[topic['filter_value']].append((topic['stable_key'], section['id']))

    def skill_stats(key, qids):
        old = previous_skills.get(key)
        if old is not None and changed_keys is not None and key not in changed_keys:
            return {field: old[field] for field in ('question_count', 'type_counts', 'difficulty', 'criteria_needs_review_count')}
        return stats(qids)

    def type_row(key, anchors, qids):
        if key in previous_types and changed_keys is not None and key not in changed_keys:
            return previous_types[key]
        return {'value': key, 'label': short_node_name(snapshot['nodes'][key]['display_name']),
            'section_id': next((anchor for anchor in anchors if curriculum_knowledge_node(anchor)['level'] == 2), anchors[0]),
            'count': len(qids & ids), 'definition': str(snapshot['nodes'][key].get('definition') or ''),
            'common_knowledge_points': [{'key': point, 'label': short_node_name(snapshot['nodes'].get(point, {}).get('display_name', point)), 'question_count': count}
                for point, count in sorted(Counter(point for qid in qids & ids for point in snapshot.get('knowledge_by_question', {}).get(qid, ())).items(), key=lambda item: (-item[1], item[0]))]}

    skill_rows: dict[str, list[dict[str, Any]]] = defaultdict(list)
    if previous is not None:
        for chapter in previous['chapters']:
            for anchor, rows in [(chapter['id'], chapter['cross_section_skills']),
                                 *((section['id'], section['skills']) for section in chapter['sections'])]:
                skill_rows[anchor] = [{**row, **skill_stats(row['stable_key'], snapshot['by_skill'].get(row['stable_key'], set()))}
                                     for row in rows]
    for key, node in (() if previous is not None else snapshot["nodes"].items()):
        if not key.startswith("sk_"):
            continue
        anchors = skill_anchor_ids(node, volume, names=anchor_names)
        for anchor in anchors:
            skill_rows[anchor].append({"stable_key": key, "display_name": short_node_name(node["display_name"]),
                "full_name": node["display_name"], **skill_stats(key, snapshot["by_skill"].get(key, set())),
                "cross_section": len(anchors) > 1 or any(curriculum_knowledge_node(key)["level"] == 1 for key in anchors),
                "definition": {name: node[name] for name in ("observable_evidence", "include_scope", "exclude_scope")}})
    topic_rows: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for value, question_ids in snapshot["topics"].items():
        if not question_ids.intersection(ids):
            continue
        # Preserve the actual stored filter value; public names are only presentation.
        key = snapshot['topic_keys'][value]
        prior = previous_topic_sections.get(value, [])
        if prior and all(old_key == key for old_key, _section in prior):
            sections = [section for _key, section in prior]
        else:
            node = snapshot['nodes'].get(key)
            anchors = [_anchor_key(anchor, volume, anchor_names) for anchor in json.loads(node["curriculum_anchors_json"])] if node else []
            sections = [section['knowledge_id'] for chapter in volume['chapters'] for section in chapter['sections']
                        if (section['knowledge_id'] in anchors or value == section['display_name']
                            or value.startswith(section['display_name'] + '｜')
                            or any(section['knowledge_id'] in curriculum_knowledge_ancestors(anchor) for anchor in anchors))]
        for section in sections:
            topic_rows[section].append({"stable_key": key, "filter_value": value,
                                       "display_name": short_node_name(value), **stats(question_ids)})
    chapters = []
    for chapter in volume["chapters"]:
        chapter_ids: set[int] = set()
        section_rows = []
        for section in chapter["sections"]:
            key = section["knowledge_id"]
            section_ids: set[int] = set()
            for skill in skill_rows[key]:
                section_ids.update(snapshot["by_skill"].get(skill["stable_key"], set()))
            for topic in topic_rows[key]:
                section_ids.update(snapshot["topics"].get(topic["filter_value"], set()))
            section_ids.update(snapshot["sections"].get(section["display_name"], set()))
            chapter_ids.update(section_ids)
            section_rows.append({"id": key, "label": section["label"], "question_count": len(section_ids & ids),
                                 "skills": skill_rows[key], "topics": topic_rows[key]})
        key = chapter["knowledge_id"]
        for skill in skill_rows[key]:
            chapter_ids.update(snapshot["by_skill"].get(skill["stable_key"], set()))
        for value in chapter["exam_scope_values"]:
            chapter_ids.update(snapshot["sections"].get(value, set()))
        chapters.append({"id": key, "label": chapter["label"], "question_count": len(chapter_ids & ids),
                         "cross_section_skills": skill_rows[key], "sections": section_rows})
    return {"graph_release_id": snapshot["release"], "curriculum_volume_id": volume_id, "model_calls": 0,
            "question_count": len(ids),
            "types": [type_row(key, anchors, qids)
                      for key in (previous_types if previous is not None else sorted(snapshot['nodes'])) if is_type_key(key)
                      for anchors in [[previous_types[key]['section_id']] if previous is not None else
                                      skill_anchor_ids(snapshot['nodes'][key], volume, names=anchor_names)] if anchors
                      for qids in [snapshot.get('by_type', {}).get(key, set())]],
            "coverage": {"types": sum(qid in snapshot.get('primary_types', {}) for qid in ids),
                         "knowledge_points": sum(bool(snapshot.get('knowledge_coverage_by_question', {}).get(qid)) for qid in ids)},
            "gaps": {"types": sum(qid not in snapshot.get('primary_types', {}) for qid in ids),
                     "knowledge_points": sum(not snapshot.get('knowledge_coverage_by_question', {}).get(qid) for qid in ids)}, "unlinked": {"no_usable_evidence": len(ids & snapshot["no_usable"]),
            "no_skill_link": len((ids & snapshot["unlinked"]) - snapshot["no_usable"])}, "chapters": chapters}
