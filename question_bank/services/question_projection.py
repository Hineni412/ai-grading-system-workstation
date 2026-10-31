"""Per-question browsing projection stored beside the question bank.

One row per question holds what the skill index, chapter profile, repair
preview and question cards read: evidence-point skill and type hits, point
counts, unlinked gaps, knowledge coverage and analysis readiness. A row is
recomputed only when ``question_versions`` moved for that question, or for
every question when the active knowledge release or the projection rules
change. Reads assemble page results from these rows with plain SQL instead
of re-parsing evidence and link tables for the whole bank.

The rows live in ``cache/question_projection.db`` so the question bank keeps
its schema and its backups; deleting the file only costs one rebuild.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
from contextlib import closing
from pathlib import Path
from typing import Any

from question_bank.solution_evidence.knowledge_links import load_point_links
from question_bank.solution_evidence.part_assessments import load_profiles

# Bump when the stored projection or its derivation changes.
PROJECTION_RULES = 10
_BATCH = 500
_LOCKS: dict[str, threading.Lock] = {}
_LOCKS_GUARD = threading.Lock()

_PROFILE_SCHEMA = """
CREATE TABLE IF NOT EXISTS volume_exam_profile (
    volume_id TEXT PRIMARY KEY,
    source TEXT NOT NULL,
    profile TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS question_exam_frequency (
    question_id INTEGER PRIMARY KEY,
    volume_id TEXT NOT NULL,
    midterm REAL,
    final REAL
);
"""

_SCHEMA = """
CREATE TABLE IF NOT EXISTS projection_state (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    rules INTEGER NOT NULL,
    release_id TEXT NOT NULL,
    release_hash TEXT NOT NULL,
    catalog TEXT NOT NULL,
    materials INTEGER NOT NULL,
    type_global INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS question_projection (
    question_id INTEGER PRIMARY KEY,
    version INTEGER NOT NULL,
    evidence_version_id TEXT NOT NULL,
    usable INTEGER NOT NULL,
    point_count INTEGER NOT NULL,
    nonobjective_points INTEGER NOT NULL,
    evidence_ready INTEGER NOT NULL,
    criteria_ready INTEGER NOT NULL,
    criteria_needs_review INTEGER NOT NULL,
    order_approved INTEGER NOT NULL,
    order_created_at TEXT NOT NULL,
    order_rowid INTEGER NOT NULL,
    teacher_versions TEXT NOT NULL,
    payload TEXT NOT NULL,
    knowledge_covered INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS question_projection_type (
    type_key TEXT NOT NULL,
    question_id INTEGER NOT NULL,
    PRIMARY KEY (type_key, question_id)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS projection_type_question ON question_projection_type(question_id);
CREATE TABLE IF NOT EXISTS question_projection_skill (
    question_id INTEGER NOT NULL,
    skill_key TEXT NOT NULL,
    PRIMARY KEY (skill_key, question_id)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS projection_skill_question ON question_projection_skill(question_id);
CREATE TABLE IF NOT EXISTS question_projection_knowledge (
    question_id INTEGER NOT NULL,
    knowledge_key TEXT NOT NULL,
    PRIMARY KEY (knowledge_key, question_id)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS projection_knowledge_question ON question_projection_knowledge(question_id);
CREATE TABLE IF NOT EXISTS question_candidate_filter (
    question_id INTEGER PRIMARY KEY,
    difficulty REAL,
    scope_complete INTEGER NOT NULL,
    required_keys TEXT NOT NULL,
    direct_scope TEXT NOT NULL,
    target_keys TEXT NOT NULL,
    stable_keys TEXT NOT NULL,
    duplicate_identity TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS candidate_difficulty ON question_candidate_filter(difficulty, question_id);
CREATE TABLE IF NOT EXISTS question_candidate_target (
    target_key TEXT NOT NULL,
    question_id INTEGER NOT NULL,
    PRIMARY KEY (target_key, question_id)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS candidate_target_question ON question_candidate_target(question_id);
CREATE TABLE IF NOT EXISTS question_original_identity (
    question_id INTEGER PRIMARY KEY,
    original_key TEXT NOT NULL,
    content_key TEXT NOT NULL,
    text_key TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS original_identity_key ON question_original_identity(original_key, question_id);
CREATE INDEX IF NOT EXISTS original_content_key ON question_original_identity(content_key, question_id);
CREATE INDEX IF NOT EXISTS original_text_key ON question_original_identity(text_key, question_id);
CREATE TABLE IF NOT EXISTS volume_skill_index (
    volume_id TEXT PRIMARY KEY,
    source TEXT NOT NULL,
    payload TEXT NOT NULL
);
""" + _PROFILE_SCHEMA + """
CREATE VIRTUAL TABLE IF NOT EXISTS question_text_fts USING fts5(
    question_text, answer_text, tokenize='trigram'
);
CREATE TABLE IF NOT EXISTS question_exam_reference (
    question_id INTEGER PRIMARY KEY,
    version INTEGER NOT NULL,
    alias_root INTEGER NOT NULL,
    assessment TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS exam_reference_state (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    basis TEXT NOT NULL
);
"""


def projection_path(db_path: Path, data_root: Path | None) -> Path:
    root = Path(data_root) if data_root is not None else Path(db_path).parent.parent
    return root / "cache" / "question_projection.db"


def _lock(path: Path) -> threading.Lock:
    key = str(path.resolve(strict=False))
    with _LOCKS_GUARD:
        return _LOCKS.setdefault(key, threading.Lock())


def _identity(bank: sqlite3.Connection) -> tuple[int, str, str, str]:
    """Inputs shared by every row: rules, active release and bundled catalogue file."""
    from question_bank.taxonomy.curriculum_catalog import _CATALOG_PATH
    row = bank.execute(
        "SELECT release_id, content_hash FROM knowledge_graph_releases WHERE status='active'"
    ).fetchone()
    release_id, release_hash = (str(row[0]), str(row[1])) if row else ("", "")
    info = _CATALOG_PATH.stat()
    filename = next((row[2] for row in bank.execute("PRAGMA database_list") if row[1] == "main"), "")
    source = Path(filename).stat() if filename else None
    # A restored/replaced bank or a schema upgrade must not reuse another bank's marker.
    database = (source.st_dev, source.st_ino) if source is not None else (0, 0)
    schema = int(bank.execute("PRAGMA schema_version").fetchone()[0])
    return PROJECTION_RULES, release_id, release_hash, f"{_CATALOG_PATH.name}:{info.st_size}:{info.st_mtime_ns}:{database}:{schema}"


def _compute_rows(bank: sqlite3.Connection, db_path: Path, data_root: Path | None,
                  question_ids: list[int], versions: dict[int, int], release_id: str) -> list[tuple]:
    from question_bank.services.question_skill_index import _profile_order_keys, _profile_parts
    from question_bank.training_criteria.versioning import saved_analysis_states
    profiles = load_profiles(db_path, question_ids, connection=bank, data_root=data_root)
    marks = ",".join("?" for _ in question_ids)
    texts = {int(qid): (str(text or ""), str(answer or "")) for qid, text, answer in bank.execute(
        f"SELECT id, question_text, answer_text FROM questions WHERE id IN ({marks})",
        question_ids)}
    usable = {qid: profile for qid, profile in profiles.items() if profile.get("available")}
    links = load_point_links(db_path, [profile["evidence_version_id"] for profile in usable.values()],
                             release_id or None, connection=bank)
    parts = _profile_parts(usable, links)
    states = saved_analysis_states(bank, question_ids, profiles, include_history=False)
    # load_profiles orders questions by their chosen evidence row; keep that key
    # so assembled snapshots iterate in the same order as a full build.
    order = _profile_order_keys(bank, list(profiles))
    teacher: dict[int, set[str]] = {}
    for qid, version_id in bank.execute(
            f"SELECT DISTINCT question_id, evidence_version_id FROM evidence_point_knowledge_links "
            f"WHERE question_id IN ({marks}) AND source_kind = 'teacher'", question_ids):
        teacher.setdefault(int(qid), set()).add(str(version_id))
    rows = []
    for qid in question_ids:
        profile = profiles.get(qid)
        part = parts.get(qid)
        state = states[qid]
        payload = ({"skills": part["skills"], "types": part["types"], "gaps": part["gaps"],
                    "diagnostic_skills": part['diagnostic_skills'],
                    "knowledge": sorted(part["knowledge"]), "coverage": sorted(part["coverage"])}
                   if part else {})
        rows.append((
            qid, versions.get(qid, 0),
            str(profile["evidence_version_id"]) if profile else "",
            1 if part else 0,
            part["point_count"] if part else 0,
            part["nonobjective_points"] if part else 0,
            1 if state["evidence_ready"] else 0,
            1 if state["criteria_ready"] else 0,
            1 if state["criteria_needs_review"] else 0,
            *order.get(qid, (0, "", 0)),
            json.dumps(sorted(teacher.get(qid, ()))),
            json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
            int(bool(part and part["coverage"])),
        ))
    return rows, texts


def _candidate_filter_rows(db_path: Path, data_root: Path | None, question_ids: list[int],
                           release_id: str) -> tuple[list[tuple], list[tuple], dict[int, str]]:
    """Persist only selection fields, using the original material reader in bounded batches."""
    if not release_id:
        return [], [], {}
    from question_bank.recommendation.personalized import PersonalizedRecommendationModule
    module = PersonalizedRecommendationModule(
        db_path=db_path, data_root=data_root or db_path.parent.parent)
    rows, targets = [], []
    originals = {}
    for start in range(0, len(question_ids), 64):
        candidates, selection_keys = {}, {}
        module._load_candidate_materials(question_ids=question_ids[start:start + 64],
                                        eligible_out=candidates, selection_keys_out=selection_keys)
        for qid, candidate in candidates.items():
            originals[qid] = candidate["practice_identity"]
            facets = candidate.get("target_facets", ())
            context = {key for part in facets for key in part.get("topic_keys", ())}
            # Source preparation checks evidence prerequisites here. Additional
            # whole-question prerequisite tags remain the later eligibility rule.
            required = set(candidate["required_keys"]) | context
            direct = context if facets and all(part.get("topic_keys") for part in facets) else set(candidate["stable_keys"])
            rows.append((qid, candidate["difficulty"], int(candidate["scope_complete"]),
                         json.dumps(sorted(required)), json.dumps(sorted(direct)),
                         json.dumps(sorted(set(candidate["stable_keys"]) | context)),
                         json.dumps(candidate["stable_keys"]),
                         _stored_identity(candidate["duplicate_identity"])))
            targets.extend((key, qid) for key in selection_keys.get(qid, ()))
    return rows, targets, originals


def _stored_identity(value: str) -> str:
    """Equality-only deduplication keys; save the digest once, without copied text."""
    return hashlib.sha256(value.encode("utf-8")).hexdigest() if value else ""


def _original_identity_rows(bank: sqlite3.Connection, data_root: Path, question_ids: list[int],
                            prepared: dict[int, str]) -> list[tuple]:
    from question_bank.services.duplicate_analysis_copy_service import exam_original_key
    from question_bank.services.question_identity import text_identity_from_exact_key
    marks = ",".join("?" for _ in question_ids)
    rows = bank.execute(
        "SELECT q.*, COALESCE(p.import_status,'') AS paper_status, i.content_key "
        "FROM questions q LEFT JOIN papers p ON p.id=q.paper_id "
        "LEFT JOIN question_content_index i ON i.question_id=q.id "
        f"WHERE q.id IN ({marks})", question_ids)
    image_cache = {}
    result = []
    columns = [column[0] for column in rows.description]
    for row in rows:
        question = dict(zip(columns, row))
        qid = int(question["id"])
        key = str(question["content_key"] or "") if question["paper_status"] != "deleted" else ""
        # Candidate preparation already computed this exact printing identity.
        original = prepared[qid] if qid in prepared else exam_original_key(question, data_root=data_root, image_cache=image_cache)
        result.append((qid, _stored_identity(original),
                       _stored_identity(key), _stored_identity(text_identity_from_exact_key(key))))
    return result


def _type_rows(bank: sqlite3.Connection, question_ids: list[int], release_id: str) -> list[tuple[str, int]]:
    from question_bank.services.question_skill_index import _tag_aggregates
    nodes = {str(row[0]): {} for row in bank.execute(
        "SELECT stable_key FROM knowledge_graph_node_profiles WHERE release_id=? AND status='active'",
        (release_id,))}
    types = _tag_aggregates(bank, set(question_ids), nodes)["by_type"]
    return [(key, qid) for key, ids in types.items() for qid in ids]


def refresh_projection(db_path: Path, data_root: Path | None, bank: sqlite3.Connection) -> Path:
    """Bring the projection file up to date with ``question_versions``; return its path."""
    path = projection_path(db_path, data_root)
    with _lock(path):
        identity = _identity(bank)
        release_id = identity[1]
        # Every materials write bumps this counter; a smaller value means the
        # bank was restored from a backup and per-question versions restarted.
        materials = int(bank.execute(
            "SELECT version FROM data_versions WHERE domain='materials'").fetchone()[0])
        type_global = _data_version(bank, "materials_global")
        path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(path)) as store:
            store.execute("PRAGMA journal_mode=WAL")
            if store.execute("PRAGMA user_version").fetchone()[0] != PROJECTION_RULES:
                # Derived rows only: a new layout drops the old tables and rebuilds.
                with store:
                    for (table,) in store.execute(
                            "SELECT name FROM sqlite_master WHERE type='table'").fetchall():
                        # Dropping an FTS table also removes its shadow tables.
                        store.execute(f'DROP TABLE IF EXISTS "{table}"')
                store.execute(f"PRAGMA user_version = {PROJECTION_RULES}")
            store.executescript(_SCHEMA)
            state = store.execute(
                "SELECT rules, release_id, release_hash, catalog, materials, type_global FROM projection_state").fetchone()
            if state is not None and state[:4] == identity and state[4] == materials and state[5] == type_global:
                return path
            versions = {int(qid): int(version) for qid, version in bank.execute(
                "SELECT q.id, COALESCE(v.version, 0) FROM questions q "
                "LEFT JOIN question_versions v ON v.question_id = q.id WHERE q.is_deleted = 0")}
            if state is None or state[:4] != identity or state[4] > materials:
                stored: dict[int, int] = {}
                with store:
                    for table in ("question_projection", "question_projection_skill", "question_projection_type",
                                  "question_projection_knowledge", "volume_exam_profile",
                                  "question_exam_frequency", "question_text_fts",
                                  "question_candidate_filter", "question_candidate_target", "question_original_identity",
                                  "question_exam_reference", "exam_reference_state", "volume_skill_index"):
                        store.execute(f"DELETE FROM {table}")
                    store.execute("INSERT OR REPLACE INTO projection_state VALUES (1, ?, ?, ?, ?, ?, ?)",
                                  (*identity, -1, -1))
            else:
                stored = dict(store.execute("SELECT question_id, version FROM question_projection"))
            removed = [qid for qid in stored if qid not in versions]
            # A reader on an older snapshot never replaces rows a newer one wrote.
            changed = sorted(qid for qid, version in versions.items() if stored.get(qid, -1) < version)
            for start in range(0, len(changed), _BATCH):
                batch = changed[start:start + _BATCH]
                rows, texts = _compute_rows(bank, db_path, data_root, batch, versions, release_id)
                types = _type_rows(bank, batch, release_id)
                candidate_rows, candidate_targets, original_keys = _candidate_filter_rows(db_path, data_root, batch, release_id)
                originals = _original_identity_rows(bank, data_root or db_path.parent.parent, batch, original_keys)
                with store:
                    marks = ",".join("?" for _ in batch)
                    store.execute(f"DELETE FROM question_projection_skill WHERE question_id IN ({marks})", batch)
                    store.execute(f"DELETE FROM question_projection_knowledge WHERE question_id IN ({marks})", batch)
                    store.execute(f"DELETE FROM question_projection_type WHERE question_id IN ({marks})", batch)
                    store.execute(f"DELETE FROM question_text_fts WHERE rowid IN ({marks})", batch)
                    for table in ("question_candidate_filter", "question_candidate_target"):
                        store.execute(f"DELETE FROM {table} WHERE question_id IN ({marks})", batch)
                    store.executemany("INSERT INTO question_candidate_filter VALUES (?,?,?,?,?,?,?,?)", candidate_rows)
                    store.executemany("INSERT INTO question_candidate_target VALUES (?,?)", candidate_targets)
                    store.executemany("INSERT OR REPLACE INTO question_original_identity VALUES (?,?,?,?)", originals)
                    store.executemany("INSERT OR REPLACE INTO question_projection VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)
                    store.executemany("INSERT INTO question_projection_type VALUES (?, ?)", types)
                    store.executemany("INSERT INTO question_text_fts (rowid, question_text, answer_text) VALUES (?, ?, ?)",
                                      [(qid, *texts.get(qid, ("", ""))) for qid in batch])
                    for row in rows:
                        payload = json.loads(row[13])
                        store.executemany("INSERT INTO question_projection_skill VALUES (?, ?)",
                                          [(row[0], key) for key in payload.get("skills", {})])
                        store.executemany("INSERT INTO question_projection_knowledge VALUES (?, ?)",
                                          [(row[0], key) for key in payload.get("knowledge", [])])
            if removed:
                with store:
                    for start in range(0, len(removed), _BATCH):
                        batch = removed[start:start + _BATCH]
                        marks = ",".join("?" for _ in batch)
                        for table in ("question_projection", "question_projection_skill", "question_projection_knowledge", "question_projection_type",
                                      "question_candidate_filter", "question_candidate_target"):
                            store.execute(f"DELETE FROM {table} WHERE question_id IN ({marks})", batch)
                        store.execute(f"DELETE FROM question_original_identity WHERE question_id IN ({marks})", batch)
                        store.execute(f"DELETE FROM question_text_fts WHERE rowid IN ({marks})", batch)
            # Shared node changes affect canonical type labels, not evidence rows.
            type_ids = (sorted(set(versions) - set(changed))
                        if state is None or state[:4] != identity or state[5] != type_global or state[4] > materials else [])
            for start in range(0, len(type_ids), _BATCH):
                batch = type_ids[start:start + _BATCH]
                types = _type_rows(bank, batch, release_id)
                with store:
                    marks = ",".join("?" for _ in batch)
                    store.execute(f"DELETE FROM question_projection_type WHERE question_id IN ({marks})", batch)
                    store.executemany("INSERT INTO question_projection_type VALUES (?, ?)", types)
            # Publish the marker only after every batch completed successfully.
            with store:
                store.execute("UPDATE projection_state SET materials = ?, type_global = ? WHERE id = 1", (materials, type_global))
    return path


def _data_version(bank: sqlite3.Connection, domain: str) -> int:
    row = bank.execute("SELECT version FROM data_versions WHERE domain=?", (domain,)).fetchone()
    return int(row[0]) if row else 0


def refresh_exam_references(bank: sqlite3.Connection, db_path: Path, data_root: Path | None) -> None:
    """Keep per-question entrance-reference assessments inside the projection file.

    Every input moves with ``question_versions`` (tags, evidence, paper rows
    fan out to members, occurrence and duplicate-link writes bump both sides),
    ``materials_global`` (shared rule inputs such as releases) or the taxonomy
    governance token (tag normalisation). An unchanged ``materials`` domain
    proves a no-change hit before any loading; otherwise only rows whose
    question version or alias root moved are recomputed, and a used-group
    version/membership or rules change rebuilds every row.
    """
    from question_bank.services.exam_reference import (
        ExamReferences, RULE_VERSION, build_tier_data, is_entrance_paper,
        is_shenzhen_paper, load_reference_state)
    path = projection_path(db_path, data_root)
    attach_projection(bank, db_path, data_root)
    try:
        from question_bank.services.question_read_service import _taxonomy_generation_token
        taxonomy = _taxonomy_generation_token()
    except (AttributeError, OSError, ImportError):
        taxonomy = None
    # Normalize through JSON so tuple members (the token's file-stat triples)
    # compare equal to the persisted basis on every caller and process.
    quick = json.loads(json.dumps({
        "rules": RULE_VERSION,
        "identity": list(_identity(bank)),
        "materials": _data_version(bank, "materials"),
        "materials_global": _data_version(bank, "materials_global"),
        "taxonomy": taxonomy,
    }, ensure_ascii=False, sort_keys=True))
    path.parent.mkdir(parents=True, exist_ok=True)
    with _lock(path), closing(sqlite3.connect(path)) as store:
        store.execute("PRAGMA journal_mode=WAL")
        try:
            row = store.execute("SELECT basis FROM exam_reference_state WHERE id=1").fetchone()
        except sqlite3.OperationalError:
            row = None
        try:
            previous = json.loads(row[0]) if row else {}
        except ValueError:
            previous = {}
        if previous and all(previous.get(k) == v for k, v in quick.items()):
            return
        store.executescript(_SCHEMA)
        state = load_reference_state(bank)
        versions = {int(qid): int(version) for qid, version in bank.execute(
            "SELECT q.id, COALESCE(v.version, 0) FROM questions q "
            "LEFT JOIN question_versions v ON v.question_id = q.id WHERE q.is_deleted = 0")}
        refs = ExamReferences(state["papers"], state["members"], state["rows"], None,
                              aliases=state["aliases"], numbers=state["numbers"])
        basis = {**quick, "groups": [{
            "id": group["id"], "paper_ids": sorted(group["paper_ids"]),
            "year": group["year"], "weight": group["weight"], "used": bool(group["used"]),
            "members": {str(qid): versions.get(qid, 0) for qid in group["question_ids"]},
        } for group in sorted(refs.groups, key=lambda group: group["id"])]}
        stored = {int(qid): (int(version), int(root)) for qid, version, root in store.execute(
            "SELECT question_id, version, alias_root FROM question_exam_reference")}
        active = set(state["rows"])
        removed = [qid for qid in stored if qid not in active]
        # A lone materials bump is per-question work; only rules/global/
        # taxonomy/group input changes rebuild every row.
        full = not stored or any(
            previous.get(k) != v for k, v in basis.items() if k != "materials")
        if full:
            changed = sorted(active)
        else:
            changed = [qid for qid in sorted(active)
                       if stored.get(qid, (-1, 0))[0] != versions.get(qid, 0)]
            affected = {stored[qid][1] for qid in changed if qid in stored}
            affected |= {state["aliases"].get(qid, qid) for qid in changed}
            changed = sorted(set(changed)
                             | {qid for qid, (_, root) in stored.items() if root in affected}
                             | {qid for qid in active
                                if state["aliases"].get(qid, qid) in affected})
        if not changed and not removed:
            with store:
                store.execute("INSERT OR REPLACE INTO exam_reference_state VALUES (1, ?)",
                              (json.dumps(basis, ensure_ascii=False, sort_keys=True),))
            return
        # Only non-Shenzhen entrance roots reach pair eligibility/tier, and
        # only when reference groups exist; group references get
        # SimilarityQuestion objects just for those roots.
        if full:
            needs = {qid for pid, paper in state["papers"].items()
                     if is_entrance_paper(paper) and not is_shenzhen_paper(paper)
                     for qid in state["members"].get(pid, ())}
        else:
            other_region = {qid for pid, paper in state["papers"].items()
                            if is_entrance_paper(paper) and not is_shenzhen_paper(paper)
                            for qid in state["members"].get(pid, ())}
            roots = {state["aliases"].get(qid, qid) for qid in changed}
            needs = roots & other_region
        used_rids = {rid for group in refs.used_groups
                     for rid in group["question_ids"]}
        tier_needed = (needs | used_rids) if needs and refs.groups else set()
        if tier_needed:
            from question_bank.current_knowledge import (
                CurrentKnowledgeResolver, CurrentKnowledgeUnavailable)
            from question_bank.services.question_read_service import _load_page_tags
            from question_bank.services.similar_question_ranker import build_similarity_questions
            try:
                resolver = CurrentKnowledgeResolver.from_connection(bank)
            except CurrentKnowledgeUnavailable:
                resolver = None
            selected = [state["rows"][qid] for qid in sorted(tier_needed)]
            tags = _load_page_tags(bank, sorted(tier_needed), current_knowledge=resolver)
            refs.by_question = {question.qid: question for question in build_similarity_questions(
                selected, tags, resolver, db_path=db_path, connection=bank, data_root=data_root)}
        # 深圳同型标注读取被评估根题与已用参考题的主题型；增量刷新只覆盖
        # 变化题的别根，参考题标签版本在 basis 中，其变化已触发整批重建。
        snapshot_ids = set(tier_needed)
        if changed and used_rids:
            snapshot_ids |= {state["aliases"].get(qid, qid) for qid in changed} | used_rids
        if snapshot_ids:
            from question_bank.services.question_skill_index import short_node_name
            snapshot = load_snapshot(bank, db_path, data_root, sorted(snapshot_ids))
            if tier_needed:
                refs.tier_data = build_tier_data(
                    state["rows"], tier_needed, snapshot["knowledge_by_question"])
            refs.primary_types = snapshot["primary_types"]
            refs.type_names = {
                key: short_node_name(str((snapshot["nodes"].get(key) or {}).get("display_name") or key))
                for key in dict.fromkeys(snapshot["primary_types"].values())}
        rows_out = [(qid, versions.get(qid, 0), int(state["aliases"].get(qid, qid)),
                     json.dumps(refs.assess(qid), ensure_ascii=False, separators=(",", ":")))
                    for qid in changed]
        with store:
            for start in range(0, len(removed), _BATCH):
                batch = removed[start:start + _BATCH]
                marks = ",".join("?" for _ in batch)
                store.execute(
                    f"DELETE FROM question_exam_reference WHERE question_id IN ({marks})", batch)
            store.executemany(
                "INSERT OR REPLACE INTO question_exam_reference VALUES (?,?,?,?)", rows_out)
            store.execute("INSERT OR REPLACE INTO exam_reference_state VALUES (1, ?)",
                          (json.dumps(basis, ensure_ascii=False, sort_keys=True),))


def exam_reference_assessments(bank: sqlite3.Connection, db_path: Path, data_root: Path | None,
                               question_ids) -> dict[int, dict[str, Any]]:
    """Stored entrance-reference assessments keyed by question id.

    Reads a fresh connection to the projection file: the request connection's
    deferred-transaction snapshot predates any refresh it triggered, so a
    ``proj.``-attached read would miss rows written seconds earlier.
    """
    refresh_exam_references(bank, db_path, data_root)
    ids = list(dict.fromkeys(int(qid) for qid in question_ids))
    found: dict[int, dict[str, Any]] = {}
    with closing(sqlite3.connect(projection_path(db_path, data_root))) as store:
        for start in range(0, len(ids), _BATCH):
            batch = ids[start:start + _BATCH]
            marks = ",".join("?" for _ in batch)
            for qid, text in store.execute(
                    "SELECT question_id, assessment FROM question_exam_reference "
                    f"WHERE question_id IN ({marks})", batch):
                found[int(qid)] = json.loads(text)
    return found


def blocked_exam_reference_ids(bank: sqlite3.Connection, db_path: Path,
                               data_root: Path | None) -> list[int]:
    """Reference originals stay reserved; regional alignment only ranks practice."""
    refresh_exam_references(bank, db_path, data_root)
    with closing(sqlite3.connect(projection_path(db_path, data_root))) as store:
        return [int(qid) for (qid,) in store.execute(
            "SELECT question_id FROM question_exam_reference "
            "WHERE json_extract(assessment,'$.status') = 'reference'")]


def same_type_question_ids(bank: sqlite3.Connection, db_path: Path,
                           data_root: Path | None) -> list[int]:
    """Questions whose stored assessment carries a 深圳同型 match."""
    refresh_exam_references(bank, db_path, data_root)
    with closing(sqlite3.connect(projection_path(db_path, data_root))) as store:
        return [int(qid) for (qid,) in store.execute(
            "SELECT question_id FROM question_exam_reference "
            "WHERE json_extract(assessment,'$.same_type') IS NOT NULL")]


def attach_projection(bank: sqlite3.Connection, db_path: Path, data_root: Path | None) -> None:
    """Refresh and attach the projection as schema ``proj`` on a read connection."""
    if any(row[1] == "proj" for row in bank.execute("PRAGMA database_list")):
        return
    path = refresh_projection(db_path, data_root, bank)
    bank.execute("ATTACH DATABASE ? AS proj", (str(path),))


def candidate_question_ids(bank: sqlite3.Connection, db_path: Path, data_root: Path | None, *,
                           knowledge_keys, config, resolver, question_ids=(), excluded=(), deferred=(),
                           matching_keys=None, secondary_targets=()) -> list[tuple[int, bool, list[str]]]:
    """Filter all eligible identities in SQL; never cap the candidate set."""
    from question_bank.recommendation.personalized import (
        _allowed_keys_for_config, _progress_chapter, _scope_descendants)
    attach_projection(bank, db_path, data_root)
    conditions, parameters = [], []
    if question_ids:
        conditions.append("c.question_id IN (SELECT value FROM json_each(?))")
        parameters.append(json.dumps(sorted(set(question_ids))))
    if excluded:
        conditions.append("c.question_id NOT IN (SELECT value FROM json_each(?))")
        parameters.append(json.dumps(sorted(excluded)))
    if matching_keys is not None:
        # Narrow whole duplicate groups through the target index before the
        # expensive JSON scope checks. Keep every member until ROW_NUMBER:
        # a matching copy must never replace the original representative.
        conditions.append(
            "c.duplicate_identity IN (SELECT f.duplicate_identity "
            "FROM proj.question_candidate_filter f WHERE f.question_id IN "
            "(SELECT question_id FROM proj.question_candidate_target WHERE target_key IN "
            "(SELECT value FROM json_each(?))) OR f.question_id IN "
            "(SELECT question_id FROM question_tags WHERE tag_type='secondary_type' "
            "AND TRIM(tag_value) IN (SELECT value FROM json_each(?))))")
        parameters.extend((json.dumps(sorted(matching_keys)), json.dumps(sorted(secondary_targets))))
    if knowledge_keys:
        keys = json.dumps(sorted(set(knowledge_keys)))
        conditions.extend((
            "c.question_id IN (SELECT question_id FROM proj.question_candidate_target "
            "WHERE target_key IN (SELECT value FROM json_each(?)))",
            "EXISTS (SELECT 1 FROM json_each(c.target_keys) WHERE value IN (SELECT value FROM json_each(?)))"))
        parameters.extend((keys, keys))
    if config is not None:
        conditions.append("c.difficulty BETWEEN ? AND ?")
        parameters.extend((config.difficulty_min, config.difficulty_max))
        allowed = _allowed_keys_for_config(config, resolver)
        if allowed is not None:
            conditions.append("json_array_length(c.required_keys)>0 AND NOT EXISTS "
                              "(SELECT 1 FROM json_each(c.required_keys) WHERE value NOT IN (SELECT value FROM json_each(?)))")
            parameters.append(json.dumps(sorted(allowed)))
            if _progress_chapter(config, resolver) is not None:
                conditions.append("c.scope_complete=1")
        if config.scope_keys:
            conditions.append("NOT EXISTS (SELECT 1 FROM json_each(c.direct_scope) "
                              "WHERE value NOT IN (SELECT value FROM json_each(?)))")
            parameters.append(json.dumps(sorted(_scope_descendants(frozenset(config.scope_keys), resolver))))
    where = " AND ".join(conditions) or "1"
    # The original source reader folds exact duplicates after scope/difficulty,
    # before recent-original exclusions. Preserve that representative and order.
    sql = ("WITH qualified AS (SELECT c.question_id, c.stable_keys, c.target_keys, ROW_NUMBER() OVER "
           "(PARTITION BY c.duplicate_identity ORDER BY c.question_id) AS position "
           "FROM proj.question_candidate_filter c WHERE " + where + ") "
           "SELECT question_id, question_id IN (SELECT value FROM json_each(?)), stable_keys "
           "FROM qualified WHERE position=1")
    parameters.append(json.dumps(sorted(deferred)))
    if matching_keys is not None:
        # Filter after duplicate representatives are chosen. Filtering before
        # ROW_NUMBER could promote a different copy of the same question.
        sql += (" AND (EXISTS (SELECT 1 FROM json_each(qualified.target_keys) "
                "WHERE value IN (SELECT value FROM json_each(?))) "
                "OR question_id IN (SELECT question_id FROM question_tags "
                "WHERE tag_type='secondary_type' AND TRIM(tag_value) IN "
                "(SELECT value FROM json_each(?))))")
        parameters.extend((json.dumps(sorted(matching_keys)), json.dumps(sorted(secondary_targets))))
    sql += " ORDER BY question_id"
    return [(int(qid), bool(skip), json.loads(keys))
            for qid, skip, keys in bank.execute(sql, parameters)]


def load_parts(bank: sqlite3.Connection, question_ids) -> tuple[dict[int, dict[str, Any]], dict[int, dict[str, Any]]]:
    """Stored per-question parts (``_profile_parts`` shape) and minimal profiles."""
    parts: dict[int, dict[str, Any]] = {}
    profiles: dict[int, dict[str, Any]] = {}
    ids = sorted(int(qid) for qid in question_ids)
    rows = []
    for start in range(0, len(ids), _BATCH):
        batch = ids[start:start + _BATCH]
        marks = ",".join("?" for _ in batch)
        rows.extend(bank.execute(
            "SELECT question_id, evidence_version_id, usable, point_count, nonobjective_points, payload, "
            "order_approved, order_created_at, order_rowid "
            f"FROM proj.question_projection WHERE question_id IN ({marks})", batch))
    rows.sort(key=lambda row: (row[6], row[7], row[8]), reverse=True)
    for qid, version_id, usable, point_count, nonobjective, payload, *_ in rows:
        qid = int(qid)
        if version_id:
            profiles[qid] = {"question_id": qid, "evidence_version_id": str(version_id),
                             "available": bool(usable)}
        if not usable:
            continue
        data = json.loads(payload)
        parts[qid] = {"skills": data["skills"], "types": data["types"],
                      'diagnostic_skills': data['diagnostic_skills'],
                      "point_count": int(point_count), "nonobjective_points": int(nonobjective),
                      "gaps": data["gaps"], "evidence_version_id": str(version_id),
                      "knowledge": set(data["knowledge"]), "coverage": set(data["coverage"])}
    return parts, profiles


def load_snapshot(bank: sqlite3.Connection, db_path: Path, data_root: Path | None,
                  question_ids=None, *, inventory: dict[str, Any] | None = None) -> dict[str, Any]:
    """Skill snapshot for the selected questions, assembled from stored rows."""
    from question_bank.services.question_skill_index import (
        _assemble_skill_snapshot, _tag_aggregates, _skill_nodes, load_skill_inventory)
    attach_projection(bank, db_path, data_root)
    page_only = inventory is None and question_ids is not None
    inventory = inventory if inventory is not None else load_skill_inventory(
        bank, question_ids, include_nodes=not page_only)
    questions = inventory["questions"] if question_ids is None else {
        qid: inventory["questions"][qid] for qid in question_ids if qid in inventory["questions"]}
    selected = set(questions)
    members = {key: ids & selected for key, ids in inventory["members"].items()}
    volumes = {key: ids & selected for key, ids in inventory["volumes"].items()}
    parts, profiles = load_parts(bank, selected)
    if page_only:
        from question_bank.current_knowledge import CurrentKnowledgeResolver, CurrentKnowledgeUnavailable
        from question_bank.question_types import is_type_key
        keys = {key for part in parts.values() for field in ("skills", "diagnostic_skills", "types", "knowledge") for key in part[field]}
        try:
            resolver = CurrentKnowledgeResolver.from_connection(bank)
        except CurrentKnowledgeUnavailable:
            resolver = None
        for value, kind in bank.execute(
                "SELECT tag_value, tag_type FROM question_tags WHERE tag_type IN ('knowledge_point','secondary_type') "
                "AND question_id IN (SELECT value FROM json_each(?))", (json.dumps(sorted(selected)),)):
            if kind == "secondary_type" or is_type_key(value):
                keys.add(str(value))
            elif resolver is not None:
                target = next((item for item in resolver.resolve(value) if item.stable_key.startswith('kp_')), None)
                if target is not None:
                    keys.add(target.stable_key)
        inventory["nodes"] = _skill_nodes(bank, inventory["release"], keys)
    usable = {qid: profiles[qid] for qid in parts}
    return _assemble_skill_snapshot(inventory, questions, members, volumes, profiles, usable,
                                    parts, _tag_aggregates(bank, selected, inventory["nodes"]))


def analysis_states(bank: sqlite3.Connection, db_path: Path, data_root: Path | None,
                    question_ids) -> dict[int, dict[str, bool]]:
    """Saved evidence and criterion readiness from stored rows."""
    attach_projection(bank, db_path, data_root)
    ids = list(dict.fromkeys(int(qid) for qid in question_ids))
    result: dict[int, dict[str, bool]] = {}
    for start in range(0, len(ids), _BATCH):
        batch = ids[start:start + _BATCH]
        marks = ",".join("?" for _ in batch)
        for qid, evidence, criteria, review in bank.execute(
                "SELECT question_id, evidence_ready, criteria_ready, criteria_needs_review "
                f"FROM proj.question_projection WHERE question_id IN ({marks})", batch):
            result[int(qid)] = {"evidence_ready": bool(evidence), "criteria_ready": bool(criteria),
                                "criteria_needs_review": bool(review)}
    empty = {"evidence_ready": False, "criteria_ready": False, "criteria_needs_review": False}
    return {qid: result.get(qid, dict(empty)) for qid in ids}


def _volume_source(bank: sqlite3.Connection, inventory: dict[str, Any], volume_id: str) -> str:
    """Versions of the volume's questions plus the metadata of every contributing paper."""
    ids = sorted(inventory["volumes"].get(volume_id, ()))
    versions = {}
    for start in range(0, len(ids), _BATCH):
        batch = ids[start:start + _BATCH]
        marks = ",".join("?" for _ in batch)
        versions.update(bank.execute(
            f"SELECT question_id, version FROM question_versions WHERE question_id IN ({marks})", batch))
    selected = set(ids)
    papers = [list(row) for row in bank.execute(
        "SELECT id,title,exam_type,year,grade,semester,textbook_version,updated_at FROM papers ORDER BY id")
        if selected.intersection(inventory["members"].get(int(row[0]), ()))]
    return json.dumps([[qid, versions.get(qid, 0)] for qid in ids] + papers, ensure_ascii=False)


def _skill_index_source(bank: sqlite3.Connection, inventory: dict[str, Any], volume_id: str) -> str:
    """Normalized basis of one volume's skill index: member versions, paper
    metadata, entrance-question versions (added to the volume by knowledge,
    not covered by ``_volume_source``), and shared/global inputs."""
    try:
        from question_bank.services.question_read_service import _taxonomy_generation_token
        taxonomy = _taxonomy_generation_token()
    except (AttributeError, ImportError, OSError):
        taxonomy = None
    entrance = sorted(inventory["entrance_ids"])
    versions = {}
    for start in range(0, len(entrance), _BATCH):
        batch = entrance[start:start + _BATCH]
        marks = ",".join("?" for _ in batch)
        versions.update(bank.execute(
            f"SELECT question_id, version FROM question_versions WHERE question_id IN ({marks})", batch))
    return json.dumps(json.loads(json.dumps({
        "volume": json.loads(_volume_source(bank, inventory, volume_id)),
        "entrance": [[qid, versions.get(qid, 0)] for qid in entrance],
        "materials_global": _data_version(bank, "materials_global"),
        "taxonomy": taxonomy}, ensure_ascii=False, sort_keys=True)),
        ensure_ascii=False, sort_keys=True)


def write_volume_skill_index(db_path: Path, data_root: Path | None,
                             volume_id: str, source: str, payload: str) -> None:
    """Persist one volume's skill-index JSON through a fresh connection."""
    path = projection_path(db_path, data_root)
    path.parent.mkdir(parents=True, exist_ok=True)
    with _lock(path), closing(sqlite3.connect(path)) as store:
        store.execute("PRAGMA journal_mode=WAL")
        store.executescript(_SCHEMA)
        with store:
            store.execute("INSERT OR REPLACE INTO volume_skill_index VALUES (?,?,?)",
                          (volume_id, source, payload))


def _volume_profile_source(bank: sqlite3.Connection, inventory: dict[str, Any], volume_id: str) -> tuple:
    return (_identity(bank), _data_version(bank, "materials_global"),
            _volume_source(bank, inventory, volume_id))


def _volume_profile_row(bank: sqlite3.Connection, db_path: Path, data_root: Path | None,
                        volume_id: str, inventory: dict[str, Any] | None = None
                        ) -> tuple[str, dict[int, tuple[float | None, float | None]] | None]:
    """Stored chapter profile JSON of one volume; rebuilt with its frequencies when the source moved.

    A rebuild also returns the new frequencies: the caller's read transaction
    keeps its earlier view of the attached projection file.
    """
    from question_bank.services.chapter_exam_profile import build_volume_exam_profile
    from question_bank.services.question_skill_index import build_skill_snapshot, load_skill_inventory, _skill_nodes
    from question_bank.taxonomy.curriculum_catalog import curriculum_volume
    inventory = inventory if inventory is not None else load_skill_inventory(bank)
    identity, type_global, volume_source = _volume_profile_source(bank, inventory, volume_id)
    source = json.dumps([identity, type_global, volume_source], ensure_ascii=False)
    path = projection_path(db_path, data_root)
    path.parent.mkdir(parents=True, exist_ok=True)
    with _lock(path), closing(sqlite3.connect(path)) as store:
        # Chapter statistics do not depend on the recommendation/text projections.
        # Keep their existing tables usable while those other projections are stale.
        store.executescript(_PROFILE_SCHEMA)
        row = store.execute("SELECT source, profile FROM volume_exam_profile WHERE volume_id=?",
                            (volume_id,)).fetchone()
        if row is not None and row[0] == source:
            return str(row[1]), None
        if row is not None and row[0] == volume_source:
            # Compatibility input: old profiles shared the question-row marker.
            state = store.execute(
                "SELECT rules,release_id,release_hash,catalog,materials,type_global FROM projection_state").fetchone()
            if (state is not None and state[:4] == identity
                    and state[4] == _data_version(bank, "materials") and state[5] == type_global):
                return str(row[1]), None
        if not inventory["nodes"]:
            inventory["nodes"] = _skill_nodes(bank, inventory["release"])
        snapshot = build_skill_snapshot(bank, db_path, data_root, inventory=inventory,
            question_ids=tuple(sorted(inventory["volumes"].get(volume_id, ()))))
        profile, frequency = build_volume_exam_profile(bank, snapshot, curriculum_volume(volume_id=volume_id))
        profile = json.dumps(profile, ensure_ascii=False)
        with store:
            store.execute("INSERT OR REPLACE INTO volume_exam_profile VALUES (?, ?, ?)", (volume_id, source, profile))
            store.execute("DELETE FROM question_exam_frequency WHERE volume_id=?", (volume_id,))
            store.executemany("INSERT OR REPLACE INTO question_exam_frequency VALUES (?, ?, ?, ?)",
                              [(qid, volume_id, mid, final) for qid, (mid, final) in frequency.items()])
    return profile, frequency


def volume_exam_profile(bank: sqlite3.Connection, db_path: Path, data_root: Path | None,
                        volume_id: str, inventory: dict[str, Any] | None = None) -> dict[str, Any]:
    return json.loads(_volume_profile_row(bank, db_path, data_root, volume_id, inventory)[0])


def prepare_exam_frequency(bank: sqlite3.Connection, db_path: Path, data_root: Path | None,
                           inventory: dict[str, Any]) -> dict[int, tuple[float | None, float | None]] | None:
    """Use stored rows when current; preserve the original merge when rebuilding."""
    from question_bank.taxonomy.curriculum_catalog import load_curriculum_catalog
    attach_projection(bank, db_path, data_root)
    sources = dict(bank.execute("SELECT volume_id, source FROM proj.volume_exam_profile"))
    for volume in load_curriculum_catalog()["volumes"]:
        version = _volume_profile_source(bank, inventory, str(volume["id"]))
        if sources.get(str(volume["id"])) not in (version[2], json.dumps(version, ensure_ascii=False)):
            break
    else:
        return None
    # A just-rebuilt profile is not in this request's older attached snapshot.
    return exam_frequencies(bank, db_path, data_root, inventory)


def exam_frequencies(bank: sqlite3.Connection, db_path: Path, data_root: Path | None,
                     inventory: dict[str, Any] | None = None) -> dict[int, tuple[float | None, float | None]]:
    """Per-question exam frequency of every volume, in catalogue order."""
    from question_bank.services.question_skill_index import load_skill_inventory
    from question_bank.taxonomy.curriculum_catalog import load_curriculum_catalog
    inventory = inventory if inventory is not None else load_skill_inventory(bank)
    result: dict[int, tuple[float | None, float | None]] = {}
    for volume in load_curriculum_catalog()["volumes"]:
        volume_id = str(volume["id"])
        _profile, rebuilt = _volume_profile_row(bank, db_path, data_root, volume_id, inventory)
        if rebuilt is not None:
            result.update(rebuilt)
            continue
        for qid, mid, final in bank.execute(
                "SELECT question_id, midterm, final FROM proj.question_exam_frequency WHERE volume_id=?",
                (volume_id,)):
            result[int(qid)] = (mid, final)
    return result


def knowledge_keys(bank: sqlite3.Connection, db_path: Path, data_root: Path | None,
                   question_ids) -> dict[int, set[str]]:
    """Directly linked fine knowledge points of the selected usable questions."""
    attach_projection(bank, db_path, data_root)
    ids = sorted(int(qid) for qid in question_ids)
    result: dict[int, set[str]] = {}
    for start in range(0, len(ids), _BATCH):
        batch = ids[start:start + _BATCH]
        marks = ",".join("?" for _ in batch)
        for qid, key in bank.execute(
                "SELECT question_id, knowledge_key FROM proj.question_projection_knowledge "
                f"WHERE question_id IN ({marks})", batch):
            result.setdefault(int(qid), set()).add(str(key))
    return result


def teacher_versions(bank: sqlite3.Connection, db_path: Path, data_root: Path | None) -> set[str]:
    """Evidence versions with teacher-confirmed links, from stored rows."""
    attach_projection(bank, db_path, data_root)
    result: set[str] = set()
    for (value,) in bank.execute(
            "SELECT teacher_versions FROM proj.question_projection WHERE teacher_versions <> '[]'"):
        result.update(json.loads(value))
    return result


def text_match_ids(bank: sqlite3.Connection, db_path: Path, data_root: Path | None,
                   keyword: str) -> set[int] | None:
    """Questions whose text or answer contains ``keyword`` via the stored trigram index.

    Returns ``None`` when the keyword is too short for the index (< 3 chars);
    the caller then falls back to a LIKE scan.
    """
    keyword = keyword.strip()
    if len(keyword) < 3:
        return None
    attach_projection(bank, db_path, data_root)
    return {int(row[0]) for row in bank.execute(
        "SELECT rowid FROM proj.question_text_fts WHERE question_text_fts MATCH ?",
        (f'"{keyword}"',))}
