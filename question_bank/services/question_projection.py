"""Per-question browsing projection stored beside the question bank.

One row per question holds what the skill index, chapter profile, repair
preview and question cards read: evidence-point skill and type hits, point
counts, unlinked gaps, knowledge coverage and analysis readiness. A row is
recomputed only when ``question_versions`` moved for that question, or for
every question when the active knowledge release or the projection rules
change. Reads assemble page results from these rows with plain SQL instead
of re-parsing evidence and link tables for the whole bank.

The rows live in ``cache/question_projection.db``. Source writes publish them
through ``maintain_read_models``; a missing or replaced derived file requires
explicit preparation. Ordinary page reads never rebuild the file.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import logging
import threading
from collections.abc import Iterator
from contextlib import closing, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from question_bank.services.question_progress import compute_progress_floors
from question_bank.services.repair_row_basis import read_repair_row_basis, write_repair_row_basis
from question_bank.solution_evidence.knowledge_links import load_point_links
from question_bank.solution_evidence.part_assessments import load_profiles

if TYPE_CHECKING:
    from question_bank.services.similarity_service import QuestionTextProfile

# Bump when the published calculations change. The SQLite layout has its own version.
PROJECTION_RULES = 19
_CONTENTLESS_KEYWORDS = sqlite3.sqlite_version_info >= (3, 43, 0)
_PROJECTION_LAYOUT = 19 if _CONTENTLESS_KEYWORDS else PROJECTION_RULES
_KEYWORD_TOKENIZER = "tokenize='trigram'"
_KEYWORD_COMPACT_OPTIONS = f"{_KEYWORD_TOKENIZER}, content='', contentless_delete=1"
_BATCH = 500
_LOCKS: dict[str, Any] = {}
_LOCKS_GUARD = threading.Lock()
_MAINTAINING: ContextVar[bool] = ContextVar('question_read_models_maintaining', default=False)
_PROJECTION_STORE: ContextVar[tuple[Path, sqlite3.Connection] | None] = ContextVar('question_projection_store', default=None)


@dataclass(frozen=True)
class ProjectionWrite:
    before: int
    after: int
    question_ids: set[int]
    kind: str
    paper_display: tuple[int, str | None] | None = None


_DEFERRED_WRITE: ContextVar[tuple[Path, list[ProjectionWrite]] | None] = ContextVar(
    'question_read_models_batch', default=None)


def active_write_batch(db_path: Path) -> list[ProjectionWrite] | None:
    batch = _DEFERRED_WRITE.get()
    return batch[1] if batch and Path(db_path).resolve() == batch[0] else None


def covered_question_ids(writes: list[ProjectionWrite], before: int, after: int
                         ) -> tuple[set[int], set[int]] | None:
    """Use write-side IDs only when they cover every intervening source revision."""
    question_ids: set[int] = set()
    candidate_ids: set[int] = set()
    for write in writes:
        if write.after <= before:
            continue
        if write.before != before or write.after > after:
            return None
        before = write.after
        question_ids.update(write.question_ids)
        if write.kind != 'exam_links':
            candidate_ids.update(write.question_ids)
    return (question_ids, candidate_ids) if before == after else None


_PROFILE_SCHEMA = """
CREATE TABLE IF NOT EXISTS volume_exam_profile (
    volume_id TEXT PRIMARY KEY,
    source TEXT NOT NULL,
    profile TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS volume_exam_inputs (
    volume_id TEXT PRIMARY KEY,
    source TEXT NOT NULL,
    payload TEXT NOT NULL,
    templates TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS volume_exam_review_sections (
    volume_id TEXT NOT NULL,
    section_id TEXT NOT NULL,
    revision TEXT NOT NULL,
    has_coverage INTEGER NOT NULL,
    PRIMARY KEY (volume_id, section_id)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS question_exam_frequency (
    question_id INTEGER PRIMARY KEY,
    volume_id TEXT NOT NULL,
    midterm REAL,
    final REAL
);
"""

_KEYWORD_FINGERPRINT_SCHEMA = """
CREATE TABLE IF NOT EXISTS question_text_fingerprint (
    question_id INTEGER PRIMARY KEY,
    stem BLOB NOT NULL,
    answer BLOB NOT NULL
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
    knowledge_covered INTEGER NOT NULL,
    effective_min_volume_order INTEGER NOT NULL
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
    duplicate_identity TEXT NOT NULL,
    effective_min_volume_order INTEGER NOT NULL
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
CREATE TABLE IF NOT EXISTS question_wording_profile (
    question_id INTEGER PRIMARY KEY,
    normalized_length INTEGER NOT NULL,
    ngram_count INTEGER NOT NULL,
    image_stem_key TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS question_print_version (
    question_id INTEGER PRIMARY KEY,
    version INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS wording_image_stem ON question_wording_profile(image_stem_key, question_id);
CREATE TABLE IF NOT EXISTS question_wording_character (
    question_id INTEGER NOT NULL,
    character TEXT NOT NULL,
    occurrences INTEGER NOT NULL,
    PRIMARY KEY (question_id, character)
) WITHOUT ROWID;
CREATE INDEX IF NOT EXISTS wording_character_lookup
    ON question_wording_character(character, question_id, occurrences);
CREATE TABLE IF NOT EXISTS volume_skill_index (
    volume_id TEXT PRIMARY KEY,
    source TEXT NOT NULL,
    payload TEXT NOT NULL
);
""" + _PROFILE_SCHEMA + _KEYWORD_FINGERPRINT_SCHEMA + """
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


def upgrade_read_models(db_path: Path, data_root: Path) -> None:
    """Upgrade existing display data and resume an incomplete publication."""
    from question_bank.services.similar_question_ranker import needs_postings_compaction

    path = projection_path(db_path, data_root).resolve()
    if not path.is_file():
        return
    try:
        with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)) as store:
            store.execute('BEGIN')
            layout = store.execute('PRAGMA user_version').fetchone()[0]
            if not 0 <= layout <= _PROJECTION_LAYOUT:
                return
            compact_postings = needs_postings_compaction(store)
            try:
                ready = store.execute("""
                    SELECT json_extract(basis, '$.display_source'), json_extract(basis, '$.source[1]'),
                           (SELECT source FROM similarity_state WHERE id=1)
                    FROM repair_row_basis WHERE id=1
                """).fetchone()
            except sqlite3.OperationalError:
                ready = None
        display_upgraded = False
        if layout == 15 and PROJECTION_RULES == 16 and ready and ready[0]:
            try:
                display_upgraded = _upgrade_paper_title_rule(db_path, path, ready[0])
            except (IndexError, TypeError, ValueError, sqlite3.OperationalError):
                pass
        if not display_upgraded and (layout < PROJECTION_RULES or not _published_read_models_current(db_path, ready)):
            maintain_read_models(db_path, data_root)
        if layout < _PROJECTION_LAYOUT or compact_postings:
            with _lock(path), _projection_store(path) as store:
                _compact_search_indexes(store)
    except (sqlite3.Error, OSError):
        logging.getLogger(__name__).warning('题库展示资料未能升级；请运行题库展示资料维护。')


def _published_read_models_current(
    db_path: Path, ready: tuple[str | None, int | None, str | None] | None,
) -> bool:
    if ready is None:
        return False
    display, materials, similarity = ready
    if not display or materials == -1 or not similarity:
        return False
    with closing(sqlite3.connect(Path(db_path).resolve().as_uri() + '?mode=ro', uri=True)) as bank:
        bank.execute('BEGIN')
        source = display_source(bank)
    return display_source_matches(display, source) and display_source_matches(similarity, source)


def _has_stored_keyword_text(store: sqlite3.Connection) -> bool:
    return store.execute(
        "SELECT 1 FROM sqlite_master WHERE name='question_text_fts_content'"
    ).fetchone() is not None


def _compact_search_indexes(store: sqlite3.Connection) -> None:
    from question_bank.services.similar_question_ranker import needs_postings_compaction, rewrite_postings

    if not _CONTENTLESS_KEYWORDS or not (_has_stored_keyword_text(store) or needs_postings_compaction(store)):
        return
    if store.execute('PRAGMA auto_vacuum').fetchone()[0] == 0:
        # Enable page reclamation before creating the new virtual tables.
        store.execute('PRAGMA auto_vacuum=INCREMENTAL')
        store.execute('VACUUM')
    with store:
        store.execute('BEGIN IMMEDIATE')
        compact_keywords = _has_stored_keyword_text(store)
        compact_postings = needs_postings_compaction(store)
        if not compact_keywords and not compact_postings:
            return
        if compact_keywords:
            store.execute(_KEYWORD_FINGERPRINT_SCHEMA)
            with closing(store.execute('SELECT rowid,question_text,answer_text FROM question_text_fts')) as rows:
                store.executemany('INSERT OR REPLACE INTO question_text_fingerprint VALUES (?,?,?)',
                                  ((qid, *_text_fingerprints(str(stem or ''), str(answer or '')))
                                   for qid, stem, answer in rows))
            store.execute('CREATE VIRTUAL TABLE question_text_fts_compact USING '
                          f'fts5(question_text, answer_text, {_KEYWORD_COMPACT_OPTIONS})')
            store.execute('INSERT INTO question_text_fts_compact (rowid,question_text,answer_text) '
                          'SELECT rowid,question_text,answer_text FROM question_text_fts')
            store.execute('DROP TABLE question_text_fts')
            store.execute('ALTER TABLE question_text_fts_compact RENAME TO question_text_fts')
            store.execute(f'PRAGMA user_version = {_PROJECTION_LAYOUT}')
        # VACUUM can put shadow tables before their virtual table in sqlite_master.
        # Older writers need the virtual tables first when rebuilding a newer layout.
        reorder_postings = compact_keywords and store.execute(
            "SELECT 1 FROM sqlite_master AS p JOIN sqlite_master AS shadow ON shadow.rowid < p.rowid "
            "WHERE p.name='similarity_postings' AND shadow.name='similarity_postings_config'"
        ).fetchone() is not None
        if compact_postings or reorder_postings:
            rewrite_postings(store, stored_terms=compact_postings)
        for _ in store.execute('PRAGMA incremental_vacuum'):
            pass


def _lock(path: Path):
    key = str(path.resolve(strict=False))
    with _LOCKS_GUARD:
        return _LOCKS.setdefault(key, threading.RLock())


@contextmanager
def _projection_store(path: Path) -> Iterator[sqlite3.Connection]:
    """Share a write handle for regenerable projections; source writes stay separate."""
    path = path.absolute()
    current = _PROJECTION_STORE.get()
    if current is not None and current[0] == path:
        yield current[1]
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as store:
        if store.execute('PRAGMA journal_mode').fetchone()[0] != 'wal':
            store.execute('PRAGMA journal_mode=WAL')
        store.execute('PRAGMA synchronous=NORMAL')
        token = _PROJECTION_STORE.set((path, store))
        try:
            yield store
        finally:
            _PROJECTION_STORE.reset(token)


def display_source(bank: sqlite3.Connection) -> str:
    from question_bank.services.repair_preview import REPAIR_ROW_RULES
    from question_bank.services.question_read_service import _taxonomy_generation_token
    return json.dumps([_identity(bank), _data_version(bank, 'materials'), _data_version(bank, 'materials_global'),
                       _taxonomy_generation_token(), REPAIR_ROW_RULES], ensure_ascii=False)


def display_source_matches(published_source: str, current_source: str) -> bool:
    if published_source == current_source:
        return True
    try:
        published = json.loads(published_source)
        current = json.loads(current_source)
        # Without a state file or backup, both paths use the default taxonomy.
        if published[3][1:] != [None, None] or current[3][1:] != [None, None]:
            return False
        published[3] = current[3]
    except (IndexError, KeyError, TypeError, ValueError):
        return False
    return published == current


def rebase_display_after_storage_migration(db_path: Path, data_root: Path, previous_source: str) -> None:
    """Carry forward ready display rows when storage changes preserve their inputs."""
    from question_bank.services.repair_preview import _repair_basis

    path = projection_path(db_path, data_root).resolve()
    if not path.is_file():
        return
    # The offline migration has checkpointed and closed the source database.
    with _lock(path), closing(sqlite3.connect(db_path.resolve().as_uri() + '?mode=ro&immutable=1', uri=True)) as bank:
        bank.execute('BEGIN')
        marker = display_source(bank)
        before, after = json.loads(previous_source), json.loads(marker)
        old_identity, new_identity = before[0], after[0]
        if (marker == previous_source or before[1:] != after[1:]
                or old_identity[:3] != new_identity[:3]
                or old_identity[3].rsplit(':', 1)[0] != new_identity[3].rsplit(':', 1)[0]):
            return
        with _projection_store(path) as store, store:
            store.execute('BEGIN IMMEDIATE')
            state = store.execute('SELECT rules,release_id,release_hash,catalog,materials,type_global '
                                  'FROM projection_state WHERE id=1').fetchone()
            repair, _ = read_repair_row_basis(store)
            if (state != (*old_identity, *before[1:3]) or repair.get('display_source') != previous_source
                    or store.execute('SELECT source FROM similarity_state WHERE id=1').fetchone() != (previous_source,)):
                return

            for table in ('volume_exam_profile', 'volume_exam_inputs'):
                for volume_id, raw in store.execute(f'SELECT volume_id,source FROM {table}').fetchall():
                    source = json.loads(raw)
                    if source and source[0] == old_identity:
                        source[0] = new_identity
                        store.execute(f'UPDATE {table} SET source=? WHERE volume_id=?',
                                      (json.dumps(source, ensure_ascii=False), volume_id))

            store.execute("UPDATE exam_reference_state SET basis=json_set(basis,'$.identity',json(?)) "
                          "WHERE id=1 AND json_extract(basis,'$.identity')=json(?)",
                          (json.dumps(new_identity, ensure_ascii=False), json.dumps(old_identity, ensure_ascii=False)))
            repair['basis'] = repair['source'][0] = _repair_basis(bank)
            repair['display_source'] = marker
            write_repair_row_basis(store, repair)
            store.execute('UPDATE similarity_state SET source=? WHERE id=1', (marker,))
            store.execute('UPDATE projection_state SET catalog=? WHERE id=1', (new_identity[3],))


def _upgrade_paper_title_rule(db_path: Path, path: Path, published: str) -> bool:
    """Rules 15 and 16 share a layout. Republish only calculations with changed inputs."""
    from question_bank.services.exam_reference import is_entrance_paper
    from question_bank.services.repair_preview import _repair_basis

    with _lock(path), closing(sqlite3.connect(db_path.resolve().as_uri() + '?mode=ro', uri=True)) as bank, _projection_store(path) as store:
        bank.row_factory = sqlite3.Row
        bank.execute('BEGIN')
        current_source = json.loads(display_source(bank))
        source = current_source.copy()
        source[0] = source[0].copy()
        source[0][0] = 15
        if json.dumps(source, ensure_ascii=False) != published:
            return False
        if store.execute('SELECT rules,materials,type_global FROM projection_state WHERE id=1').fetchone() != (15, *source[1:3]):
            return False
        if store.execute('SELECT source FROM similarity_state WHERE id=1').fetchone() != (published,):
            return False
        reclassified = []
        for row in bank.execute("SELECT id,title,exam_type FROM papers WHERE COALESCE(import_status,'')<>'deleted' "
                                "AND (title LIKE '%期中考%' OR exam_type LIKE '%期中考%')"):
            paper = dict(row)
            if is_entrance_paper(paper, include_midterm_titles=True) != is_entrance_paper(paper):
                reclassified.append(paper['id'])
        materials = -1 if reclassified else current_source[1]
        current_source[1] = materials
        marker = json.dumps(current_source, ensure_ascii=False)
        basis = _repair_basis(bank)
        with store:
            for table in ('volume_exam_profile', 'volume_exam_inputs'):
                for volume_id, raw in store.execute(f'SELECT volume_id,source FROM {table}').fetchall():
                    content = json.loads(raw)
                    content[0][0] = PROJECTION_RULES
                    store.execute(f'UPDATE {table} SET source=? WHERE volume_id=?',
                                  (json.dumps(content, ensure_ascii=False), volume_id))
            if reclassified:
                # A negative published version keeps the old display unavailable
                # until the affected rows and aggregates have been published again.
                ids = json.dumps(reclassified)
                related = json.dumps([qid for (qid,) in bank.execute(
                    'SELECT id FROM questions WHERE paper_id IN (SELECT value FROM json_each(?)) '
                    'UNION SELECT question_id FROM paper_question_occurrences '
                    'WHERE paper_id IN (SELECT value FROM json_each(?))', (ids, ids))])
                for table in ('question_projection', 'similarity_question'):
                    store.execute(f'UPDATE {table} SET version=-1 WHERE question_id IN (SELECT value FROM json_each(?))',
                                  (related,))
            else:
                store.execute("UPDATE exam_reference_state SET basis=json_set(basis,'$.identity[0]',?) WHERE id=1",
                              (PROJECTION_RULES,))
            store.execute("UPDATE repair_row_basis SET basis=json_set(basis,'$.basis',?,'$.source[0]',?,'$.source[1]',?,'$.display_source',?) WHERE id=1",
                          (basis, basis, materials, marker))
            store.execute('UPDATE similarity_state SET source=? WHERE id=1', (marker,))
            store.execute('UPDATE projection_state SET rules=?,materials=? WHERE id=1', (PROJECTION_RULES, materials))
            store.execute(f'PRAGMA user_version={PROJECTION_RULES}')
    return not reclassified


def _publish_paper_display(bank: sqlite3.Connection, store: sqlite3.Connection,
                           write: ProjectionWrite, old_source: str, marker: str) -> bool:
    """Carry unchanged calculations forward and replace the affected display labels."""
    from question_bank.services.repair_preview import refresh_paper_display_rows

    assert write.paper_display is not None
    before, after = json.loads(old_source), json.loads(marker)
    if (before[1] != write.before or after[1] != write.after
            or before[0] != after[0] or before[2:] != after[2:]):
        return False
    if store.execute('SELECT materials,type_global FROM projection_state WHERE id=1').fetchone() != tuple(before[1:3]):
        return False
    if store.execute('SELECT source FROM similarity_state WHERE id=1').fetchone() != (old_source,):
        return False
    paper_id, new_title = write.paper_display
    title, updated_at = bank.execute('SELECT title,updated_at FROM papers WHERE id=?', (paper_id,)).fetchone()
    versions = dict(bank.execute('SELECT question_id,version FROM question_versions '
                                 'WHERE question_id IN (SELECT value FROM json_each(?))',
                                 (json.dumps(sorted(write.question_ids)),)))
    with store:
        for table in ('question_projection', 'question_exam_reference', 'similarity_question'):
            store.executemany(f'UPDATE {table} SET version=? WHERE question_id=?',
                              [(version, qid) for qid, version in versions.items()])
        _refresh_paper_display_sources(store, paper_id, title, updated_at, versions, new_title is not None)
        refresh_paper_display_rows(bank, store, versions.keys(), new_title, write.after, marker)
        store.execute('UPDATE exam_reference_state SET basis=json_set(basis,\'$.materials\',?) WHERE id=1',
                      (write.after,))
        store.execute('UPDATE similarity_state SET source=? WHERE id=1', (marker,))
        store.execute('UPDATE projection_state SET materials=? WHERE id=1', (write.after,))
    return True


def _refresh_paper_display_sources(store, paper_id, title, updated_at, versions, renamed):
    """Keep existing per-volume dependencies and merged-paper labels in sync."""
    def update_members(entries):
        # _volume_source stores [question ID, version] followed by the paper rows.
        changed = False
        for entry in entries:
            if len(entry) == 2 and entry[0] in versions:
                entry[1] = versions[entry[0]]
                changed = True
            elif len(entry) > 2 and entry[0] == paper_id:
                entry[1], entry[-1] = title, updated_at
                changed = True
        return changed

    for volume_id, raw in store.execute('SELECT volume_id,source FROM volume_skill_index').fetchall():
        source = json.loads(raw)
        members_changed = update_members(source['volume'])
        entrance_changed = update_members(source['entrance'])
        if members_changed or entrance_changed:
            store.execute('UPDATE volume_skill_index SET source=? WHERE volume_id=?',
                          (json.dumps(source, ensure_ascii=False, sort_keys=True), volume_id))

    for volume_id, raw in store.execute('SELECT volume_id,source FROM volume_exam_profile').fetchall():
        source = json.loads(raw)
        members = json.loads(source[2])
        if not update_members(members):
            continue
        source[2] = json.dumps(members, ensure_ascii=False)
        store.execute('UPDATE volume_exam_profile SET source=? WHERE volume_id=?',
                      (json.dumps(source, ensure_ascii=False), volume_id))
        if renamed:
            groups = json.loads(store.execute("SELECT json_extract(profile,'$.merged_groups') "
                                              'FROM volume_exam_profile WHERE volume_id=?', (volume_id,)).fetchone()[0])
            papers = [paper for group in groups for paper in group['papers'] if paper['id'] == paper_id]
            if papers:
                for paper in papers:
                    paper['title'] = title
                store.execute("UPDATE volume_exam_profile SET profile=json_set(profile,'$.merged_groups',json(?)) "
                              'WHERE volume_id=?', (json.dumps(groups, ensure_ascii=False), volume_id))

    if renamed:
        for volume_id, raw in store.execute('SELECT volume_id,source FROM volume_exam_inputs').fetchall():
            source = json.loads(raw)
            for paper in source[3]:
                if paper[0] == paper_id:
                    paper[1] = title
                    store.execute('UPDATE volume_exam_inputs SET source=?,payload=json_replace(payload,?,?) WHERE volume_id=?',
                                  (json.dumps(source, ensure_ascii=False), f'$.papers."{paper_id}".title', title, volume_id))
                    break


def maintain_read_models(db_path: Path, data_root: Path | None = None, *,
                         writes: list[ProjectionWrite] | None = None) -> None:
    """Update the existing display projections at the question-bank write boundary.

    This is also the explicit rebuild entry for a replaced bank or removed
    derived file. It never calls a model. Reads do not invoke this function.
    """
    if _MAINTAINING.get() or active_write_batch(db_path) is not None:
        return
    from question_bank.services.repair_preview import refresh_repair_rows, REPAIR_ROW_RULES
    from question_bank.services.similar_question_ranker import maintain_similarity
    from question_bank.services.question_read_service import (
        QuestionBankReadService, _ACTIVE_READ_SCOPE, _ActiveQuestionReadScope)
    from question_bank.services.question_skill_index import load_skill_inventory, skill_index, _skill_nodes
    from question_bank.taxonomy.curriculum_catalog import load_curriculum_catalog
    volumes = load_curriculum_catalog()["volumes"]
    db_path = Path(db_path).resolve()
    root = Path(data_root) if data_root is not None else db_path.parent.parent
    path = projection_path(db_path, root)
    active = _MAINTAINING.set(True)
    try:
        with _lock(path), _projection_store(path) as store, closing(sqlite3.connect(db_path.as_uri() + '?mode=ro', uri=True)) as bank:
            bank.row_factory = sqlite3.Row
            bank.execute('PRAGMA busy_timeout=5000')
            bank.execute('BEGIN')
            marker = display_source(bank)
            refresh_tags = True
            display_ready = False
            old_source = []
            review_sources_ready = False
            if path.is_file():
                with _projection_store(path) as store:
                    try:
                        previous, _ = read_repair_row_basis(store)
                        review_sources_ready = store.execute(
                            "SELECT count(*) FROM volume_exam_review_sections WHERE section_id=''").fetchone()[0] == len(volumes)
                    except sqlite3.OperationalError:
                        previous = {}
                    previous_marker = previous.get('display_source')
                    display_ready = bool(previous_marker == marker and previous.get('rules') == REPAIR_ROW_RULES
                                         and previous.get('field_catalog_fingerprints'))
                    try:
                        old_source = json.loads(previous_marker) if previous_marker else []
                        refresh_tags = old_source[3] != json.loads(marker)[3]
                    except (ValueError, TypeError, IndexError):
                        pass
            if (writes and len(writes) == 1 and writes[0].paper_display and review_sources_ready
                    and previous_marker and previous.get('rules') == REPAIR_ROW_RULES
                    and previous.get('field_catalog_fingerprints')
                    and _publish_paper_display(bank, store, writes[0], previous_marker, marker)):
                return
            scope = _ACTIVE_READ_SCOPE.set(_ActiveQuestionReadScope(
                source=db_path, connection=bank, generation=None))
            try:
                changed_ids: set[int] = set()
                changed_keys: set[str] = set()
                if display_ready and review_sources_ready:
                    maintain_similarity(store, bank, db_path, root, marker, writes=writes or [])
                    return
                refresh_projection(db_path, root, bank, refresh_tags=refresh_tags, changed_ids=changed_ids,
                                   changed_keys=changed_keys, writes=writes)
                refresh_exam_references(bank, db_path, root, writes=writes)
                inventory = load_skill_inventory(bank, include_nodes=False)
                reviews = {qid for qid, review in bank.execute(
                    'SELECT question_id,criteria_needs_review FROM proj.question_projection') if review}
                affected_volumes = None
                current_source = json.loads(marker)
                if (review_sources_ready and old_source and changed_ids and old_source[0] == current_source[0]
                        and old_source[2:] == current_source[2:]):
                    affected_volumes = {volume for volume, ids in inventory['volumes'].items() if ids & changed_ids}
                    for volume, value in bank.execute('SELECT volume_id,source FROM proj.volume_skill_index'):
                        saved = json.loads(value)
                        if any(entry[0] in changed_ids for entry in saved.get('entrance', [])):
                            affected_volumes = None
                            break
                        if any(len(entry) == 2 and entry[0] in changed_ids for entry in saved['volume']):
                            affected_volumes.add(volume)
                    if inventory['entrance_ids'] & changed_ids:
                        affected_volumes = None
                for volume in volumes:
                    volume_id = str(volume['id'])
                    if affected_volumes is not None and volume_id not in affected_volumes:
                        continue
                    source = _skill_index_source(bank, inventory, volume_id)
                    row = bank.execute('SELECT source,payload FROM proj.volume_skill_index WHERE volume_id=?',
                                       (volume_id,)).fetchone()
                    if not inventory['nodes']:
                        inventory['nodes'] = _skill_nodes(bank, inventory['release'])
                    _volume_profile_row(bank, db_path, root, volume_id, inventory,
                                        changed_ids=changed_ids)
                    if row and row[0] == source:
                        continue
                    snapshot = _skill_index_snapshot(bank, inventory, volume_id)
                    previous_index = (json.loads(row[1]) if row and not refresh_tags
                        and json.loads(row[0]).get('materials_global') == json.loads(source)['materials_global'] else None)
                    payload = skill_index(snapshot, volume_id, reviews, previous=previous_index,
                                          changed_keys=changed_keys)
                    write_volume_skill_index(db_path, root, volume_id, source,
                                             json.dumps(payload, ensure_ascii=False))
                refresh_repair_rows(QuestionBankReadService(db_path, data_root=root),
                                    question_ids=changed_ids if affected_volumes is not None else None,
                                    display_source=marker)
                maintain_similarity(store, bank, db_path, root, marker, writes=writes or [])
            finally:
                _ACTIVE_READ_SCOPE.reset(scope)
    finally:
        _MAINTAINING.reset(active)


@contextmanager
def read_model_write_batch(db_path: Path, data_root: Path | None, *, require_ready: bool = False):
    """Publish once after an existing multi-question write operation finishes."""
    source = Path(db_path).resolve()
    previous = _DEFERRED_WRITE.get()
    if previous and previous[0] == source:
        yield
        return
    writes: list[ProjectionWrite] = []
    token = _DEFERRED_WRITE.set((source, writes))
    try:
        yield
    finally:
        _DEFERRED_WRITE.reset(token)
        try:
            maintain_read_models(source, data_root, writes=writes)
        except Exception:
            if require_ready:
                raise
            logging.getLogger(__name__).warning('题库批次已保存；展示资料未发布，请运行题库展示资料维护。')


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
                  question_ids: list[int], versions: dict[int, int], release_id: str,
                  *, card_types: dict[int, dict[str, Any]], statistics: dict[str, Any]) -> list[tuple]:
    from question_bank.services.question_skill_index import _profile_parts
    from question_bank.services.question_read_service import _load_page_tags
    from question_bank.current_knowledge import CurrentKnowledgeResolver, CurrentKnowledgeUnavailable
    from question_bank.training_criteria.versioning import saved_analysis_states
    profiles = load_profiles(db_path, question_ids, connection=bank, data_root=data_root)
    marks = ",".join("?" for _ in question_ids)
    texts = {int(qid): (str(text or ""), str(answer or "")) for qid, text, answer in bank.execute(
        f"SELECT id, question_text, answer_text FROM questions WHERE id IN ({marks})",
        question_ids)}
    usable = {qid: profile for qid, profile in profiles.items() if profile.get("available")}
    links = load_point_links(db_path, [profile["evidence_version_id"] for profile in usable.values()],
                             release_id or None, connection=bank)
    from question_bank.solution_evidence.knowledge_links import reviewed_skill_points
    parts = _profile_parts(usable, links, reviewed_skill_points(bank, usable))
    states = saved_analysis_states(bank, question_ids, profiles, include_history=False)
    try:
        resolver = CurrentKnowledgeResolver.from_connection(bank)
    except CurrentKnowledgeUnavailable:
        resolver = None
    public_tags = _load_page_tags(bank, question_ids, current_knowledge=resolver)
    progress_floors = compute_progress_floors(bank, texts, public_tags)
    teacher: dict[int, set[str]] = {}
    for qid, version_id in bank.execute(
            f"SELECT DISTINCT question_id, evidence_version_id FROM own_evidence_point_knowledge_links "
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
        payload['public_tags'] = public_tags.get(qid, [])
        payload['teaching_progress'] = progress_floors[qid]
        payload['card_types'] = card_types[qid]
        payload['statistics'] = _question_tag_statistics(statistics, qid)
        rows.append((
            qid, versions.get(qid, 0),
            str(profile["evidence_version_id"]) if profile else "",
            1 if part else 0,
            part["point_count"] if part else 0,
            part["nonobjective_points"] if part else 0,
            1 if state["evidence_ready"] else 0,
            1 if state["criteria_ready"] else 0,
            1 if state["criteria_needs_review"] else 0,
            *(profile.get("evidence_order", (0, "", 0)) if profile else (0, "", 0)),
            json.dumps(sorted(teacher.get(qid, ()))),
            json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
            int(bool(part and part["coverage"])),
            progress_floors[qid]["effective_min_volume_order"],
        ))
    return rows, texts


def _candidate_filter_rows(db_path: Path, data_root: Path | None, question_ids: list[int],
                           release_id: str, floor_orders: dict[int, int]
                           ) -> tuple[list[tuple], list[tuple], dict[int, str]]:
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
                                        eligible_out=candidates, selection_keys_out=selection_keys,
                                        include_relations=False)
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
                         _stored_identity(candidate["duplicate_identity"]), floor_orders[qid]))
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


def _wording_rows(bank: sqlite3.Connection, question_ids: list[int]) -> tuple[list[tuple], list[tuple]]:
    """Maintain the original near-duplicate bounds and uncertain-image identity at writes."""
    import re
    from question_bank.models.question import normalize_identity_text
    from question_bank.services.duplicate_analysis_copy_service import _exam_original_text
    from question_bank.services.similarity_service import question_text_profile

    marks = ",".join("?" for _ in question_ids)
    rows = bank.execute(f"SELECT id,question_text,question_number FROM questions WHERE id IN ({marks})", question_ids)
    profiles, characters = [], []
    for qid, text, number in rows:
        profile = question_text_profile(text)
        stem = normalize_identity_text(re.sub(r"\[\[IMAGE:.*?\]\]", "",
            _exam_original_text({"question_text": text, "question_number": number}), flags=re.I | re.S))
        profiles.append((int(qid), len(profile.normalized), len(profile.ngrams), _stored_identity(stem)))
        characters.extend((int(qid), char, count) for char, count in profile.char_counts.items())
    return profiles, characters


def _question_tag_statistics(tags: dict[str, Any], qid: int) -> dict[str, Any]:
    return {'topics': [[value, tags['topic_keys'][value], tags['topic_order'][qid, value]]
                       for value, ids in tags['topics'].items() if qid in ids],
            'sections': [value for value, ids in tags['sections'].items() if qid in ids],
            'types': [value for value, ids in tags['by_type'].items() if qid in ids]}


def _type_rows(bank: sqlite3.Connection, question_ids: list[int], release_id: str
               ) -> tuple[list[tuple[str, int]], dict[int, dict[str, Any]], dict[str, Any]]:
    from question_bank.services.question_skill_index import _tag_aggregates
    nodes = {str(row[0]): {} for row in bank.execute(
        "SELECT stable_key FROM knowledge_graph_node_profiles WHERE release_id=? AND status='active'",
        (release_id,))}
    topic_order = {}
    tags = _tag_aggregates(bank, set(question_ids), nodes, topic_order=topic_order)
    tags['topic_order'] = topic_order
    return ([(key, qid) for key, ids in tags['by_type'].items() for qid in ids],
            {qid: {'primary': tags['primary_types'].get(qid),
                   'secondary': tags['secondary_types'].get(qid, [])} for qid in question_ids}, tags)


def _text_fingerprints(stem: str, answer: str) -> tuple[bytes, bytes]:
    return hashlib.sha256(stem.encode('utf-8')).digest(), hashlib.sha256(answer.encode('utf-8')).digest()


def _update_search_text(store: sqlite3.Connection, batch: list[int],
                        texts: dict[int, tuple[str, str]]) -> list[int]:
    """Index changed text and return the questions whose printed stem changed."""
    ids = (json.dumps(batch),)
    compact = (_CONTENTLESS_KEYWORDS
               and store.execute('PRAGMA user_version').fetchone()[0] == _PROJECTION_LAYOUT)
    if compact:
        current = {qid: _text_fingerprints(*texts[qid]) for qid in batch}
        previous = {qid: (stem, answer) for qid, stem, answer in store.execute(
            'SELECT question_id,stem,answer FROM question_text_fingerprint '
            'WHERE question_id IN (SELECT value FROM json_each(?))', ids)}
    else:
        current = texts
        previous = {qid: (str(stem or ''), str(answer or '')) for qid, stem, answer in store.execute(
            'SELECT rowid,question_text,answer_text FROM question_text_fts '
            'WHERE rowid IN (SELECT value FROM json_each(?))', ids)}
    changed = [qid for qid in batch if previous.get(qid) != current[qid]]
    if changed:
        store.execute('DELETE FROM question_text_fts WHERE rowid IN (SELECT value FROM json_each(?))',
                      (json.dumps(changed),))
        store.executemany('INSERT INTO question_text_fts (rowid,question_text,answer_text) VALUES (?,?,?)',
                          ((qid, *texts[qid]) for qid in changed))
        if compact:
            store.executemany('INSERT OR REPLACE INTO question_text_fingerprint VALUES (?,?,?)',
                              ((qid, *current[qid]) for qid in changed))
    return [qid for qid in changed if qid not in previous or previous[qid][0] != current[qid][0]]


def refresh_projection(db_path: Path, data_root: Path | None, bank: sqlite3.Connection,
                       *, refresh_tags: bool = False, changed_ids: set[int] | None = None,
                       changed_keys: set[str] | None = None,
                       writes: list[ProjectionWrite] | None = None) -> Path:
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
        with _projection_store(path) as store:
            if store.execute('PRAGMA journal_mode').fetchone()[0] != 'wal':
                store.execute("PRAGMA journal_mode=WAL")
            layout = store.execute('PRAGMA user_version').fetchone()[0]
            if layout not in (PROJECTION_RULES, _PROJECTION_LAYOUT):
                # Derived rows only: a new layout drops the old tables and rebuilds.
                with store:
                    store.execute('BEGIN IMMEDIATE')
                    for (table,) in store.execute(
                            "SELECT name FROM sqlite_master WHERE type='table' "
                            "ORDER BY (sql LIKE 'CREATE VIRTUAL TABLE%') DESC").fetchall():
                        # Dropping an FTS table also removes its shadow tables.
                        store.execute(f'DROP TABLE IF EXISTS "{table}"')
                    layout = _PROJECTION_LAYOUT
                    store.execute(f'PRAGMA user_version = {layout}')
            store.executescript(_SCHEMA)
            keyword_options = (_KEYWORD_COMPACT_OPTIONS if _CONTENTLESS_KEYWORDS and layout == _PROJECTION_LAYOUT
                               else _KEYWORD_TOKENIZER)
            store.execute('CREATE VIRTUAL TABLE IF NOT EXISTS question_text_fts USING '
                          f'fts5(question_text, answer_text, {keyword_options})')
            state = store.execute(
                "SELECT rules, release_id, release_hash, catalog, materials, type_global FROM projection_state").fetchone()
            # Invalidate display readiness in the first projection transaction.
            # Every published batch then has either no ready marker or all of
            # the previous rows; a separate marker-only commit is unnecessary.
            try:
                basis, _ = read_repair_row_basis(store)
                if 'display_source' in basis:
                    del basis['display_source']
                    write_repair_row_basis(store, basis)
            except sqlite3.OperationalError:
                pass
            if (state is not None and state[:4] == identity and state[4] == materials
                    and state[5] == type_global and not refresh_tags):
                store.commit()
                return path
            rebuild = state is None or state[:4] != identity or state[4] > materials
            selected = (covered_question_ids(writes, int(state[4]), materials)
                        if writes and not rebuild and not refresh_tags and state[5] == type_global else None)
            source_scope = ' AND q.id IN (SELECT value FROM json_each(?))' if selected is not None else ''
            stored_scope = ' WHERE question_id IN (SELECT value FROM json_each(?))' if selected is not None else ''
            parameters = (json.dumps(sorted(selected[0])),) if selected is not None else ()
            versions = {int(qid): int(version) for qid, version in bank.execute(
                "SELECT q.id, COALESCE(v.version, 0) FROM questions q "
                "LEFT JOIN question_versions v ON v.question_id = q.id WHERE q.is_deleted = 0" + source_scope, parameters)}
            if rebuild:
                stored: dict[int, int] = {}
                with store:
                    for table in ("question_projection", "question_projection_skill", "question_projection_type",
                                  "question_projection_knowledge", "volume_exam_profile",
                                  "question_exam_frequency", "question_text_fts", "question_text_fingerprint",
                                  "question_candidate_filter", "question_candidate_target", "question_original_identity",
                                  "question_wording_profile", "question_wording_character",
                                  "question_exam_reference", "exam_reference_state", "volume_skill_index",
                                  "volume_exam_inputs", "volume_exam_review_sections", "question_print_version"):
                        store.execute(f"DELETE FROM {table}")
                    store.execute("INSERT OR REPLACE INTO projection_state VALUES (1, ?, ?, ?, ?, ?, ?)",
                                  (*identity, -1, -1))
            else:
                stored = dict(store.execute("SELECT question_id, version FROM question_projection" + stored_scope, parameters))
            removed = [qid for qid in stored if qid not in versions]
            # A reader on an older snapshot never replaces rows a newer one wrote.
            changed = sorted(qid for qid, version in versions.items() if stored.get(qid, -1) < version)
            if changed_ids is not None:
                changed_ids.update(changed)
                changed_ids.update(removed)
            if changed_keys is not None:
                changed_parameters = (json.dumps([*changed, *removed]),)
                for table, column in (('question_projection_skill', 'skill_key'),
                                      ('question_projection_type', 'type_key'),
                                      ('question_projection_knowledge', 'knowledge_key')):
                    changed_keys.update(str(row[0]) for row in store.execute(
                        f'SELECT {column} FROM {table} WHERE question_id IN (SELECT value FROM json_each(?))', changed_parameters))
            for start in range(0, len(changed), _BATCH):
                batch = changed[start:start + _BATCH]
                types, cards, statistics = _type_rows(bank, batch, release_id)
                rows, texts = _compute_rows(bank, db_path, data_root, batch, versions, release_id,
                                           card_types=cards, statistics=statistics)
                if changed_keys is not None:
                    changed_keys.update(key for key, _qid in types)
                    for row in rows:
                        payload = json.loads(row[13])
                        changed_keys.update(payload.get('skills', {}))
                        changed_keys.update(payload.get('knowledge', []))
                candidate_batch = batch if selected is None else [qid for qid in batch if qid in selected[1]]
                candidate_rows, candidate_targets, originals = [], [], []
                if candidate_batch:
                    candidate_rows, candidate_targets, original_keys = _candidate_filter_rows(
                        db_path, data_root, candidate_batch, release_id, {row[0]: row[-1] for row in rows})
                    originals = _original_identity_rows(bank, data_root or db_path.parent.parent, candidate_batch, original_keys)
                with store:
                    marks = ",".join("?" for _ in batch)
                    store.execute(f"DELETE FROM question_projection_skill WHERE question_id IN ({marks})", batch)
                    store.execute(f"DELETE FROM question_projection_knowledge WHERE question_id IN ({marks})", batch)
                    store.execute(f"DELETE FROM question_projection_type WHERE question_id IN ({marks})", batch)
                    changed_stems = _update_search_text(store, batch, texts)
                    wording_profiles, wording_characters = _wording_rows(bank, changed_stems) if changed_stems else ([], [])
                    for table in ("question_candidate_filter", "question_candidate_target"):
                        store.execute(f"DELETE FROM {table} WHERE question_id IN (SELECT value FROM json_each(?))",
                                      (json.dumps(candidate_batch),))
                    for table in ('question_wording_profile', 'question_wording_character'):
                        store.execute(f'DELETE FROM {table} WHERE question_id IN (SELECT value FROM json_each(?))',
                                      (json.dumps(changed_stems),))
                    store.executemany('INSERT OR REPLACE INTO question_print_version VALUES (?,?)',
                                      [(qid, versions[qid]) for qid in changed_stems])
                    store.executemany("INSERT INTO question_candidate_filter VALUES (?,?,?,?,?,?,?,?,?)", candidate_rows)
                    store.executemany("INSERT INTO question_candidate_target VALUES (?,?)", candidate_targets)
                    store.executemany("INSERT OR REPLACE INTO question_original_identity VALUES (?,?,?,?)", originals)
                    store.executemany("INSERT INTO question_wording_profile VALUES (?,?,?,?)", wording_profiles)
                    store.executemany("INSERT INTO question_wording_character VALUES (?,?,?)", wording_characters)
                    store.executemany("INSERT OR REPLACE INTO question_projection VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)
                    store.executemany("INSERT INTO question_projection_type VALUES (?, ?)", types)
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
                                      "question_candidate_filter", "question_candidate_target",
                                      "question_wording_profile", "question_wording_character", "question_print_version",
                                      "question_text_fingerprint"):
                            store.execute(f"DELETE FROM {table} WHERE question_id IN ({marks})", batch)
                        store.execute(f"DELETE FROM question_original_identity WHERE question_id IN ({marks})", batch)
                        store.execute(f"DELETE FROM question_text_fts WHERE rowid IN ({marks})", batch)
            # Shared names change display tags and canonical types without
            # changing the question's evidence or its wording statistics.
            type_ids = (sorted(set(versions) - set(changed))
                        if refresh_tags or state is None or state[:4] != identity
                        or state[5] != type_global or state[4] > materials else [])
            if type_ids:
                from question_bank.current_knowledge import CurrentKnowledgeResolver, CurrentKnowledgeUnavailable
                from question_bank.services.question_read_service import _load_page_tags
                try:
                    resolver = CurrentKnowledgeResolver.from_connection(bank)
                except CurrentKnowledgeUnavailable:
                    resolver = None
            for start in range(0, len(type_ids), _BATCH):
                batch = type_ids[start:start + _BATCH]
                types, cards, statistics = _type_rows(bank, batch, release_id)
                tags = _load_page_tags(bank, batch, current_knowledge=resolver)
                with store:
                    marks = ",".join("?" for _ in batch)
                    store.execute(f"DELETE FROM question_projection_type WHERE question_id IN ({marks})", batch)
                    store.executemany("INSERT INTO question_projection_type VALUES (?, ?)", types)
                    store.executemany("UPDATE question_projection SET payload=json_set(payload,'$.public_tags',json(?),"
                                      "'$.card_types',json(?),'$.statistics',json(?)) "
                                      "WHERE question_id=?",
                                      [(json.dumps(tags.get(qid, []), ensure_ascii=False),
                                        json.dumps(cards[qid], ensure_ascii=False),
                                        json.dumps(_question_tag_statistics(statistics, qid), ensure_ascii=False), qid) for qid in batch])
            # Publish the marker only after every batch completed successfully.
            with store:
                store.execute("UPDATE projection_state SET materials = ?, type_global = ? WHERE id = 1", (materials, type_global))
    return path


def _data_version(bank: sqlite3.Connection, domain: str) -> int:
    row = bank.execute("SELECT version FROM data_versions WHERE domain=?", (domain,)).fetchone()
    return int(row[0]) if row else 0


def refresh_exam_references(bank: sqlite3.Connection, db_path: Path, data_root: Path | None,
                            *, writes: list[ProjectionWrite] | None = None) -> None:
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
    with _lock(path), _projection_store(path) as store:
        if store.execute('PRAGMA journal_mode').fetchone()[0] != 'wal':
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
        comparable = bool(previous and all(previous.get(key) == value for key, value in quick.items()
                                          if key != 'materials'))
        selected = (covered_question_ids(writes, previous['materials'], quick['materials'])
                    if writes and comparable and 'materials' in previous else None)
        if selected is not None and writes and all(
                write.kind in {'manual_tags', 'exam_links'} or not write.question_ids
                for write in writes if write.after > previous['materials']):
            ids = (json.dumps(sorted(selected[0])),)
            states = store.execute("SELECT json_extract(assessment,'$.status') FROM question_exam_reference "
                                   'WHERE question_id IN (SELECT value FROM json_each(?))', ids).fetchall()
            # Manual tag replacement preserves primary types. Neither write
            # changes paper membership, duplicate roots, or ordinary difficulty.
            if len(states) == len(selected[0]) and all(status == 'ordinary' for (status,) in states):
                with store:
                    store.execute('UPDATE question_exam_reference SET version=('
                                  'SELECT version FROM question_projection p WHERE p.question_id=question_exam_reference.question_id) '
                                  'WHERE question_id IN (SELECT value FROM json_each(?))', ids)
                    store.execute('INSERT OR REPLACE INTO exam_reference_state VALUES (1,?)',
                                  (json.dumps({**previous, **quick}, ensure_ascii=False, sort_keys=True),))
                return
        stored = {int(qid): (int(version), int(root)) for qid, version, root in store.execute(
            'SELECT question_id, version, alias_root FROM question_exam_reference')}
        if not stored:
            selected = None
        known_ids = selected[0] if selected is not None else None
        parameters = (json.dumps(sorted(known_ids)),) if known_ids is not None else ()
        restriction = ' WHERE question_id IN (SELECT value FROM json_each(?))' if parameters else ''
        # The base projection just published the same question versions. An
        # unchanged question can keep its prior reference version, even when a
        # change to its duplicate group forces a new assessment.
        versions = dict(store.execute('SELECT question_id, version FROM question_projection' + restriction, parameters))

        def version(qid):
            if known_ids is not None and qid not in known_ids and qid in stored:
                return stored[qid][0]
            return versions.get(qid, 0)

        if comparable and all(group['members'] for group in previous.get('groups', [])):
            scope = ' AND q.id IN (SELECT value FROM json_each(?))' if parameters else ''
            live = {int(qid) for (qid,) in bank.execute(
                "SELECT q.id FROM questions q JOIN papers p ON p.id=q.paper_id "
                "WHERE q.is_deleted=0 AND COALESCE(p.import_status,'')<>'deleted'" + scope, parameters)}
            removed_ids = (set(stored) if known_ids is None else stored.keys() & known_ids) - live
            references = {int(row['id']) for row in bank.execute(
                "SELECT * FROM papers WHERE is_exam_reference AND COALESCE(import_status,'')<>'deleted'")
                if is_entrance_paper(dict(row)) and is_shenzhen_paper(dict(row))}
            old_references = {pid for group in previous.get('groups', []) for pid in group['paper_ids']}
            if (removed_ids and references == old_references
                    and all(qid in stored and stored[qid][0] == version(qid) for qid in live)
                    and not any((root in removed_ids) != (qid in removed_ids)
                                for qid, (_version, root) in stored.items())
                    and not any(int(qid) in removed_ids for group in previous.get('groups', [])
                                for qid in group['members'])):
                with store:
                    for start in range(0, len(removed_ids), _BATCH):
                        batch = sorted(removed_ids)[start:start + _BATCH]
                        marks = ','.join('?' for _ in batch)
                        store.execute(f'DELETE FROM question_exam_reference WHERE question_id IN ({marks})', batch)
                    store.execute('INSERT OR REPLACE INTO exam_reference_state VALUES (1,?)',
                                  (json.dumps({**previous, **quick}, ensure_ascii=False, sort_keys=True),))
                return
        state = load_reference_state(bank)
        refs = ExamReferences(state["papers"], state["members"], state["rows"], None,
                              aliases=state["aliases"], numbers=state["numbers"])
        basis = {**quick, "groups": [{
            "id": group["id"], "paper_ids": sorted(group["paper_ids"]),
            "year": group["year"], "weight": group["weight"], "used": bool(group["used"]),
            "members": {str(qid): version(qid) for qid in group["question_ids"]},
        } for group in sorted(refs.groups, key=lambda group: group["id"])]}
        basis['summary'] = refs.summary()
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
                       if stored.get(qid) != (version(qid), state['aliases'].get(qid, qid))]
            affected = {stored[qid][1] for qid in [*changed, *removed] if qid in stored}
            affected |= {state["aliases"].get(qid, qid) for qid in changed}
            changed = sorted(set(changed)
                             | {qid for qid, (_, root) in stored.items() if qid in active and root in affected}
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
            from question_bank.services.question_skill_index import short_node_name, _skill_nodes
            primary_types = {int(qid): str(key) for qid, key in bank.execute(
                "SELECT question_id,json_extract(payload,'$.card_types.primary') FROM proj.question_projection "
                "WHERE question_id IN (SELECT value FROM json_each(?)) "
                "AND json_extract(payload,'$.card_types.primary') IS NOT NULL",
                (json.dumps(sorted(snapshot_ids)),))}
            points = knowledge_keys(bank, db_path, data_root, snapshot_ids)
            nodes = _skill_nodes(bank, _identity(bank)[1], set(primary_types.values()))
            if tier_needed:
                refs.tier_data = build_tier_data(
                    state["rows"], tier_needed, points)
            refs.primary_types = primary_types
            refs.type_names = {
                key: short_node_name(str((nodes.get(key) or {}).get("display_name") or key))
                for key in dict.fromkeys(primary_types.values())}
        rows_out = [(qid, version(qid), int(state["aliases"].get(qid, qid)),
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
    attach_projection(bank, db_path, data_root)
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
    attach_projection(bank, db_path, data_root)
    with closing(sqlite3.connect(projection_path(db_path, data_root))) as store:
        return [int(qid) for (qid,) in store.execute(
            "SELECT question_id FROM question_exam_reference "
            "WHERE json_extract(assessment,'$.status') = 'reference'")]


def same_type_question_ids(bank: sqlite3.Connection, db_path: Path,
                           data_root: Path | None) -> list[int]:
    """Questions whose stored assessment carries a 深圳同型 match."""
    attach_projection(bank, db_path, data_root)
    with closing(sqlite3.connect(projection_path(db_path, data_root))) as store:
        return [int(qid) for (qid,) in store.execute(
            "SELECT question_id FROM question_exam_reference "
            "WHERE json_extract(assessment,'$.same_type') IS NOT NULL")]


def attach_projection(bank: sqlite3.Connection, db_path: Path, data_root: Path | None) -> None:
    """Attach the already-maintained projection; never rebuild it during a read."""
    if any(row[1] == "proj" for row in bank.execute("PRAGMA database_list")):
        return
    path = projection_path(db_path, data_root).resolve()
    if not path.is_file():
        from question_bank.services.question_read_service import QuestionBankSnapshotUnavailable
        raise QuestionBankSnapshotUnavailable('题库展示资料尚未整理，请先完成题库资料维护。')
    bank.execute("ATTACH DATABASE ? AS proj", (str(path),))
    if not _MAINTAINING.get():
        try:
            state = bank.execute("SELECT rules,materials,type_global FROM proj.projection_state WHERE id=1").fetchone()
            basis, _ = read_repair_row_basis(bank, database='proj')
            versions = (PROJECTION_RULES, _data_version(bank, 'materials'), _data_version(bank, 'materials_global'))
        except sqlite3.Error as exc:
            from question_bank.services.question_read_service import QuestionBankSnapshotUnavailable
            raise QuestionBankSnapshotUnavailable('题库展示资料尚未发布，请先完成题库资料维护。') from exc
        if state is None or tuple(state) != versions or not basis.get('display_source'):
            from question_bank.services.question_read_service import QuestionBankSnapshotUnavailable
            raise QuestionBankSnapshotUnavailable('题库展示资料尚未发布，请先完成题库资料维护。')


def load_progress_floors(bank: sqlite3.Connection, db_path: Path, data_root: Path | None,
                         question_ids: list[int]) -> dict[int, dict[str, Any]]:
    if not question_ids:
        return {}
    attach_projection(bank, db_path, data_root)
    return {qid: json.loads(payload) for qid, payload in bank.execute(
        "SELECT question_id,json_extract(payload,'$.teaching_progress') "
        "FROM proj.question_projection WHERE question_id IN (SELECT value FROM json_each(?))",
        (json.dumps(question_ids),),
    )}


def _candidate_source_filters(config) -> tuple[list[str], list[str]]:
    if config is None:
        return [], []
    filters = [(column, values) for column, values in (
        ("TRIM(p.year)", config.source_years),
        ("TRIM(p.exam_type)", config.source_exam_types),
        ("p.id", config.source_paper_ids),
    ) if values]
    return ([f"{column} IN (SELECT value FROM json_each(?))" for column, _ in filters],
            [json.dumps(values) for _, values in filters])


def training_gap_candidates(bank: sqlite3.Connection, db_path: Path, data_root: Path | None,
                            type_keys: set[str], config, *, include_other_targets=False) -> list[dict[str, Any]]:
    """Read scoped same-target identities, including questions without criteria."""
    if not type_keys:
        return []
    attach_projection(bank, db_path, data_root)
    filters, parameters = _candidate_source_filters(config)
    sources = ""
    if filters:
        sources = """ AND EXISTS (
            SELECT 1 FROM papers p WHERE p.deleted_at IS NULL
            AND COALESCE(p.import_status, '') <> 'deleted'
            AND (p.id = q.paper_id OR EXISTS (
                SELECT 1 FROM paper_question_occurrences o WHERE o.paper_id = p.id AND o.question_id = q.id
            )) AND """ + " AND ".join(filters) + ")"
    targets = "proj.question_projection_type"
    if include_other_targets:
        targets = """(
            SELECT question_id, type_key FROM proj.question_projection_type
            UNION ALL SELECT question_id, target_key FROM proj.question_candidate_target
            UNION ALL SELECT question_id, skill_key FROM proj.question_projection_skill
            UNION ALL SELECT question_id, knowledge_key FROM proj.question_projection_knowledge
        )"""
    rows = bank.execute(f"""
        SELECT q.id AS question_id, t.type_key, m.criteria_ready, m.effective_min_volume_order,
               COALESCE(c.required_keys, json_extract(m.payload, '$.knowledge'), '[]') AS required_keys,
               COALESCE(c.difficulty, q.difficulty) AS difficulty,
               NULLIF(i.original_key, '') AS original_key
        FROM {targets} t
        JOIN questions q ON q.id = t.question_id
        JOIN papers home ON home.id = q.paper_id
        JOIN proj.question_projection m ON m.question_id = q.id
        LEFT JOIN proj.question_candidate_filter c ON c.question_id = q.id
        LEFT JOIN proj.question_original_identity i ON i.question_id = q.id
        WHERE t.type_key IN (SELECT value FROM json_each(?))
          AND COALESCE(q.is_deleted, 0) = 0
          AND home.deleted_at IS NULL AND COALESCE(home.import_status, '') <> 'deleted'
        """ + sources + " ORDER BY q.id, t.type_key", [json.dumps(sorted(type_keys)), *parameters])
    return [{**dict(row), "required_keys": json.loads(row["required_keys"])} for row in rows]


def candidate_question_ids(bank: sqlite3.Connection, db_path: Path, data_root: Path | None, *,
                           knowledge_keys, config, resolver, question_ids=(), excluded=(), deferred=(),
                           matching_keys=None, secondary_targets=(), core_scope_keys=None
                           ) -> list[tuple[int, bool, list[str], tuple[str, str] | None, int]]:
    """Filter all eligible identities in SQL; never cap the candidate set."""
    from question_bank.recommendation.personalized import (
        _allowed_keys_for_config, _progress_chapter, _progress_volume_order, _scope_descendants, _single_chapter)
    attach_projection(bank, db_path, data_root)
    conditions, parameters = [], []
    source_conditions, source_parameters = _candidate_source_filters(config)
    parameters.extend(source_parameters)
    source_ctes, source_join = "", ""
    source_columns = "NULL AS source_title, NULL AS source_number"
    core_column, core_keys = "NULL", set()
    if source_conditions:
        # All dimensions must match the same active paper. Within that set,
        # prefer the canonical occurrence, then the earliest paper ID.
        source_ctes = (
            "source_papers AS (SELECT p.id, COALESCE(NULLIF(TRIM(p.title), ''), '未命名试卷 #' || p.id) AS title "
            "FROM papers p WHERE p.deleted_at IS NULL AND COALESCE(p.import_status, '') <> 'deleted' AND "
            + " AND ".join(source_conditions) + "), "
            "source_occurrences AS ("
            "SELECT q.id AS question_id, p.id AS paper_id, p.title, q.question_number, 0 AS from_occurrence "
            "FROM source_papers p JOIN questions q ON q.paper_id=p.id "
            "UNION ALL "
            "SELECT o.question_id, p.id, p.title, o.question_number, 1 "
            "FROM source_papers p JOIN paper_question_occurrences o ON o.paper_id=p.id), "
            "sources AS (SELECT *, ROW_NUMBER() OVER (PARTITION BY question_id "
            "ORDER BY from_occurrence, paper_id, question_number) AS source_order FROM source_occurrences), "
        )
        source_join = " JOIN sources s ON s.question_id=c.question_id AND s.source_order=1"
        source_columns = "s.title AS source_title, s.question_number AS source_number"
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
        if progress_order := _progress_volume_order(config):
            conditions.append("c.effective_min_volume_order <= ?")
            parameters.append(progress_order)
        allowed = _allowed_keys_for_config(config, resolver)
        if allowed is not None:
            conditions.append("json_array_length(c.required_keys)>0 AND NOT EXISTS "
                              "(SELECT 1 FROM json_each(c.required_keys) WHERE value NOT IN (SELECT value FROM json_each(?)))")
            parameters.append(json.dumps(sorted(allowed)))
            if _progress_chapter(config, resolver) is not None:
                conditions.append("c.scope_complete=1")
        if config.scope_keys:
            selected = _scope_descendants(frozenset(config.scope_keys), resolver)
            direct = "NOT EXISTS (SELECT 1 FROM json_each(c.direct_scope) WHERE value NOT IN (SELECT value FROM json_each(?)))"
            parameters.append(json.dumps(sorted(selected)))
            if chapter := _single_chapter(config):
                core_keys = set(selected) | {s["display_name"] for s in chapter["sections"]}
                core_column = ("COALESCE((SELECT json_extract(payload,'$.card_types.primary') FROM proj.question_projection "
                               "WHERE question_id=c.question_id), (SELECT tag_value FROM question_tags WHERE "
                               "question_id=c.question_id AND tag_type='curriculum_section' ORDER BY id LIMIT 1))")
                direct = ("((" + direct + " AND core_key IS NULL) OR (core_key IN (SELECT value FROM json_each(?)) AND EXISTS "
                          "(SELECT 1 FROM json_each(c.direct_scope) WHERE value IN (SELECT value FROM json_each(?)))))")
                parameters.extend((json.dumps(sorted(core_keys)), json.dumps(sorted(selected))))
            conditions.append(direct)
    where = " AND ".join(conditions) or "1"
    # The original source reader folds exact duplicates after scope/difficulty,
    # before recent-original exclusions. Preserve that representative and order.
    sql = ("WITH " + source_ctes + "qualified AS (SELECT c.question_id, c.stable_keys, c.target_keys, "
           "c.effective_min_volume_order, "
           + source_columns + ", " + core_column + " AS core_key, ROW_NUMBER() OVER "
           "(PARTITION BY c.duplicate_identity ORDER BY c.question_id) AS position "
           "FROM proj.question_candidate_filter c" + source_join + " WHERE " + where + ") "
           "SELECT question_id, question_id IN (SELECT value FROM json_each(?)), stable_keys, "
           "source_title, source_number, core_key, effective_min_volume_order "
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
    result = []
    for qid, skip, keys, title, number, core, floor in bank.execute(sql, parameters):
        if core_scope_keys is not None and core:
            core_scope_keys[int(qid)] = core
        result.append((int(qid), bool(skip), json.loads(keys),
                       (title, str(number or qid)) if title is not None else None, floor))
    return result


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
                  question_ids=None, *, inventory: dict[str, Any] | None = None,
                  card_labels: bool = False) -> dict[str, Any]:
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
    tags = None
    if page_only and card_labels:
        # Cards need canonical primary/secondary types, not the full topic
        # resolver. Save exactly these original tag results at the write boundary.
        tags = {key: {} for key in ('primary_types', 'secondary_types', 'by_type',
                                    'topics', 'topic_keys', 'sections')}
        keys = {key for part in parts.values()
                for field in ('skills', 'diagnostic_skills', 'types', 'knowledge') for key in part[field]}
        for qid, text in bank.execute(
                "SELECT question_id,json_extract(payload,'$.card_types') FROM proj.question_projection "
                "WHERE question_id IN (SELECT value FROM json_each(?))", (json.dumps(sorted(selected)),)):
            if text is None:
                from question_bank.services.question_read_service import QuestionBankSnapshotUnavailable
                raise QuestionBankSnapshotUnavailable('题目展示名称尚未整理，请先完成题库资料维护。')
            card = json.loads(text)
            if card['primary']:
                tags['primary_types'][int(qid)] = card['primary']
                keys.add(card['primary'])
            if card['secondary']:
                tags['secondary_types'][int(qid)] = card['secondary']
                keys.update(card['secondary'])
        inventory['nodes'] = _skill_nodes(bank, inventory['release'], keys)
    elif page_only:
        from question_bank.current_knowledge import CurrentKnowledgeResolver, CurrentKnowledgeUnavailable
        from question_bank.question_types import is_type_key
        keys = {key for part in parts.values() for field in ("skills", "diagnostic_skills", "types", "knowledge") for key in part[field]}
        resolver = None
        resolver_loaded = False
        for value, kind in bank.execute(
                "SELECT tag_value, tag_type FROM question_tags WHERE tag_type IN ('knowledge_point','secondary_type') "
                "AND question_id IN (SELECT value FROM json_each(?))", (json.dumps(sorted(selected)),)):
            if kind == "secondary_type" or is_type_key(value):
                keys.add(str(value))
            else:
                if not resolver_loaded:
                    try:
                        resolver = CurrentKnowledgeResolver.from_connection(bank)
                    except CurrentKnowledgeUnavailable:
                        resolver = None
                    resolver_loaded = True
                target = next((item for item in resolver.resolve(value) if item.stable_key.startswith('kp_')), None) if resolver else None
                if target is not None:
                    keys.add(target.stable_key)
        inventory["nodes"] = _skill_nodes(bank, inventory["release"], keys)
    usable = {qid: profiles[qid] for qid in parts}
    return _assemble_skill_snapshot(inventory, questions, members, volumes, profiles, usable,
                                    parts, tags if tags is not None else _tag_aggregates(bank, selected, inventory["nodes"]))


def _skill_index_snapshot(bank: sqlite3.Connection, inventory: dict[str, Any], volume_id: str) -> dict[str, Any]:
    """Read count/index fields only; volume statistics need no point text or images."""
    from collections import defaultdict
    ids = set(inventory['volumes'].get(volume_id, ()))
    parameters = (json.dumps(sorted(ids)),)
    tags = {field: defaultdict(set) for field in ('topics', 'sections', 'by_type')}
    tags.update(topic_keys={}, primary_types={}, secondary_types={})
    topics = []
    no_usable, needs_skill, covered = set(ids), set(), {}
    for qid, saved, usable, nonobjective, coverage in bank.execute(
            "SELECT question_id,json_extract(payload,'$.statistics','$.card_types'),"
            "usable,nonobjective_points,knowledge_covered "
            'FROM proj.question_projection WHERE question_id IN (SELECT value FROM json_each(?))', parameters):
        qid = int(qid)
        values, card = json.loads(saved)
        topics.extend((order, value, key, qid) for value, key, order in values['topics'])
        for field, name in (('sections', 'sections'), ('types', 'by_type')):
            for value in values[field]:
                tags[name][value].add(qid)
        if card['primary']:
            tags['primary_types'][qid] = card['primary']
        if card['secondary']:
            tags['secondary_types'][qid] = card['secondary']
        if usable:
            no_usable.discard(qid)
            if coverage:
                covered[qid] = True
        if nonobjective > 0:
            needs_skill.add(qid)
    for _order, value, key, qid in sorted(topics):
        tags['topics'][value].add(qid)
        tags['topic_keys'][value] = key
    by_skill: dict[str, set[int]] = {}
    linked: set[int] = set()
    for qid, key in bank.execute('SELECT question_id,skill_key FROM proj.question_projection_skill '
            'WHERE question_id IN (SELECT value FROM json_each(?))', parameters):
        by_skill.setdefault(str(key), set()).add(int(qid))
        linked.add(int(qid))
    knowledge: dict[int, set[str]] = {}
    for qid, key in bank.execute('SELECT question_id,knowledge_key FROM proj.question_projection_knowledge '
            'WHERE question_id IN (SELECT value FROM json_each(?))', parameters):
        knowledge.setdefault(int(qid), set()).add(str(key))
    volumes = {key: set(value) & ids for key, value in inventory['volumes'].items()}
    from question_bank.taxonomy.curriculum_catalog import curriculum_knowledge_node
    for qid in inventory['entrance_ids']:
        for key in knowledge.get(qid, ()):
            node = curriculum_knowledge_node(key)
            if node:
                volumes.setdefault(node['volume_id'], set()).add(qid)
    return {**inventory, **tags, 'volumes': volumes, 'by_skill': by_skill,
            'knowledge_by_question': knowledge, 'knowledge_coverage_by_question': covered,
            'no_usable': no_usable, 'unlinked': needs_skill - linked}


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
    """Persist one volume's skill-index JSON through the current write handle."""
    path = projection_path(db_path, data_root)
    path.parent.mkdir(parents=True, exist_ok=True)
    with _lock(path), _projection_store(path) as store:
        if store.execute('PRAGMA journal_mode').fetchone()[0] != 'wal':
            store.execute("PRAGMA journal_mode=WAL")
        store.executescript(_SCHEMA)
        with store:
            store.execute("INSERT OR REPLACE INTO volume_skill_index VALUES (?,?,?)",
                          (volume_id, source, payload))


def _volume_profile_source(bank: sqlite3.Connection, inventory: dict[str, Any], volume_id: str) -> tuple:
    return (_identity(bank), _data_version(bank, "materials_global"),
            _volume_source(bank, inventory, volume_id))


def _chapter_profile_inputs(volume_source: str, grouping_source: str) -> list:
    """Keep only the midterm/final inputs actually consumed by chapter statistics."""
    from question_bank.services.question_frequency_service import normalize_exam_type
    rows = json.loads(volume_source)
    grouping = json.loads(grouping_source)
    papers = {int(row[0]) for row in grouping[3]
              if normalize_exam_type(row[2]) in {'期中', '期末'}
              and row[4] is None and row[5] != 'deleted'}
    members = [row for row in grouping[2] if int(row[0]) in papers]
    question_ids = {int(qid) for _paper, ids in members for qid in ids}
    return [members,
            [row for row in rows if len(row) > 2 and int(row[0]) in papers],
            [row for row in rows if len(row) == 2 and int(row[0]) in question_ids],
            [row for row in grouping[4] if int(row[0]) in question_ids]]


def _save_review_sections(bank, store, volume_id, profile):
    """Publish the chapter inputs used by review, including its typical stems."""
    from question_bank.services.chapter_exam_profile import review_coverage_skills

    sections = [(chapter["label"], section, review_coverage_skills(section))
                for chapter in profile["chapters"] for section in chapter["sections"]]
    difficulty_ids, typical_ids = set(), set()
    for _label, _section, skills in sections:
        for skill in skills:
            difficulty_ids.update(qid for stage in skill["cells"].values()
                                  for tier in stage.values() for qid in tier)
            typical_ids.update(ref["question_id"] for ref in skill.get("typical", ()) if ref.get("question_id"))
    difficulties = dict(bank.execute(
        "SELECT id,difficulty FROM questions WHERE id IN (SELECT value FROM json_each(?))",
        (json.dumps(sorted(difficulty_ids)),)))
    stems = dict(bank.execute(
        "SELECT id,question_text FROM questions WHERE id IN (SELECT value FROM json_each(?))",
        (json.dumps(sorted(typical_ids)),)))
    rows = [("", "ready", False)]
    for label, section, skills in sections:
        basis = [label, section["label"], [
            (skill["key"], skill["name"], skill["group_count"],
             [(qid, difficulties.get(qid)) for stage in skill["cells"].values()
              for tier in stage.values() for qid in tier],
             [(qid, ref.get("role"), stems.get(qid))
              for ref in skill.get("typical", ()) if (qid := ref.get("question_id"))])
            for skill in skills]]
        revision = hashlib.blake2b(
            json.dumps(basis, ensure_ascii=False).encode(), digest_size=16).hexdigest()
        rows.append((section["id"], revision, bool(skills)))
    store.executemany(
        "INSERT INTO volume_exam_review_sections(volume_id,section_id,revision,has_coverage) VALUES(?,?,?,?) "
        "ON CONFLICT(volume_id,section_id) DO UPDATE SET revision=excluded.revision,"
        "has_coverage=excluded.has_coverage WHERE revision<>excluded.revision",
        ((volume_id, *row) for row in rows))
    store.execute(
        "DELETE FROM volume_exam_review_sections WHERE volume_id=? "
        "AND section_id NOT IN (SELECT value FROM json_each(?))",
        (volume_id, json.dumps([section for section, _, _ in rows])))


def backfill_review_sections(bank, db_path, data_root):
    """Derive missing revisions from a previously published chapter profile."""
    from question_bank.services.question_read_service import QuestionBankSnapshotUnavailable

    path = projection_path(db_path, data_root)
    if not path.is_file():
        return
    with _lock(path), _projection_store(path) as store:
        try:
            volumes = store.execute(
                "SELECT volume_id FROM volume_exam_profile WHERE volume_id NOT IN "
                "(SELECT volume_id FROM volume_exam_review_sections WHERE section_id='')").fetchall()
        except sqlite3.OperationalError:
            try:
                volumes = store.execute("SELECT volume_id FROM volume_exam_profile").fetchall()
            except sqlite3.OperationalError:
                return
        if not volumes:
            return
        try:
            attach_projection(bank, db_path, data_root)
        except QuestionBankSnapshotUnavailable:
            return
        store.executescript(_PROFILE_SCHEMA)
        with store:
            for (volume_id,) in volumes:
                profile, = store.execute("SELECT profile FROM volume_exam_profile WHERE volume_id=?",
                                         (volume_id,)).fetchone()
                _save_review_sections(bank, store, volume_id, json.loads(profile))


def review_section_versions(bank, db_path, data_root, sections):
    """Read only published revisions for the sections that the review will use."""
    if not sections:
        return (), False
    attach_projection(bank, db_path, data_root)
    volumes = set(sections.values())
    rows = bank.execute(
        "SELECT volume_id,section_id,revision,has_coverage FROM proj.volume_exam_review_sections "
        "WHERE volume_id IN (SELECT value FROM json_each(?)) "
        "AND section_id IN (SELECT value FROM json_each(?)) ORDER BY volume_id,section_id",
        (json.dumps(sorted(volumes)), json.dumps(["", *sections]))).fetchall()
    if {row[0] for row in rows if not row[1]} != volumes:
        return None
    relevant = [row for row in rows if sections.get(row[1]) == row[0]]
    return tuple((row[1], row[2]) for row in relevant), any(row[3] for row in relevant)


def _volume_profile_row(bank: sqlite3.Connection, db_path: Path, data_root: Path | None,
                        volume_id: str, inventory: dict[str, Any] | None = None,
                        *, snapshot: dict[str, Any] | None = None,
                        changed_ids: set[int] | None = None,
                        ) -> tuple[str, dict[int, tuple[float | None, float | None]] | None]:
    """Stored chapter profile JSON of one volume; rebuilt with its frequencies when the source moved.

    A rebuild also returns the new frequencies: the caller's read transaction
    keeps its earlier view of the attached projection file.
    """
    from question_bank.services.chapter_exam_profile import build_volume_exam_profile, _prepare
    from question_bank.services.question_skill_index import load_skill_inventory, _skill_nodes
    from question_bank.taxonomy.curriculum_catalog import curriculum_volume
    inventory = inventory if inventory is not None else load_skill_inventory(bank)
    identity, type_global, volume_source = _volume_profile_source(bank, inventory, volume_id)
    source = json.dumps([identity, type_global, volume_source], ensure_ascii=False)
    path = projection_path(db_path, data_root)
    path.parent.mkdir(parents=True, exist_ok=True)
    with _lock(path), _projection_store(path) as store:
        # Chapter statistics do not depend on the recommendation/text projections.
        # Keep their existing tables usable while those other projections are stale.
        store.executescript(_PROFILE_SCHEMA)
        row = store.execute("SELECT source, profile FROM volume_exam_profile WHERE volume_id=?",
                            (volume_id,)).fetchone()
        review_ready = store.execute(
            "SELECT 1 FROM volume_exam_review_sections WHERE volume_id=? AND section_id=''", (volume_id,)).fetchone()
        if row is not None and row[0] == source:
            if review_ready is None:
                with store:
                    _save_review_sections(bank, store, volume_id, json.loads(row[1]))
            return str(row[1]), None
        if row is not None and row[0] == volume_source:
            # Compatibility input: old profiles shared the question-row marker.
            state = store.execute(
                "SELECT rules,release_id,release_hash,catalog,materials,type_global FROM projection_state").fetchone()
            if (state is not None and state[:4] == identity
                    and state[4] == _data_version(bank, "materials") and state[5] == type_global):
                if review_ready is None:
                    with store:
                        _save_review_sections(bank, store, volume_id, json.loads(row[1]))
                return str(row[1]), None
        if not inventory["nodes"]:
            inventory["nodes"] = _skill_nodes(bank, inventory["release"])
        volume = curriculum_volume(volume_id=volume_id)
        # Exact stored wording and paper membership determine grouping. Analysis
        # versions do not invalidate it; text edits still do, including short stems.
        ids = sorted(inventory['volumes'].get(volume_id, ()))
        id_set = set(ids)
        member_basis = [[pid, sorted(id_set & members)] for pid, members in sorted(inventory['members'].items())
                        if id_set & members]
        paper_basis = [list(value) for value in bank.execute(
            'SELECT id,title,exam_type,year,deleted_at,import_status FROM papers ORDER BY id')
            if int(value[0]) in {entry[0] for entry in member_basis}]
        print_basis = [list(value) for value in bank.execute(
            'SELECT question_id,version FROM proj.question_print_version '
            'WHERE question_id IN (SELECT value FROM json_each(?)) ORDER BY question_id', (json.dumps(ids),))]
        grouping_source = json.dumps([identity, type_global, member_basis, paper_basis, print_basis], ensure_ascii=False)
        saved = store.execute('SELECT source,payload FROM volume_exam_inputs WHERE volume_id=?', (volume_id,)).fetchone()
        old_source = json.loads(row[0]) if row is not None and saved is not None else None
        stored_inputs = json.loads(saved[1]) if saved is not None and changed_ids is not None else None
        if (changed_ids is not None and id_set.isdisjoint(changed_ids)
                and isinstance(old_source, list) and len(old_source) == 3
                and {'by_question', 'primary_types', 'point_counts'} <= stored_inputs.keys()
                and old_source[:2] == json.loads(source)[:2]
                and _chapter_profile_inputs(old_source[2], saved[0])
                    == _chapter_profile_inputs(volume_source, grouping_source)
                and store.execute('SELECT COUNT(*) FROM question_exam_frequency WHERE volume_id=? '
                    'AND question_id IN (SELECT value FROM json_each(?))',
                    (volume_id, json.dumps(ids))).fetchone()[0] == len(ids)):
            inputs = stored_inputs
            for field in ('by_question', 'primary_types', 'point_counts'):
                inputs[field] = {key: value for key, value in inputs[field].items() if int(key) in id_set}
            with store:
                if review_ready is None:
                    _save_review_sections(bank, store, volume_id, json.loads(row[1]))
                store.execute('UPDATE volume_exam_profile SET source=? WHERE volume_id=?', (source, volume_id))
                store.execute('UPDATE volume_exam_inputs SET source=?,payload=? WHERE volume_id=?',
                              (grouping_source, json.dumps(inputs, ensure_ascii=False), volume_id))
                store.execute('DELETE FROM question_exam_frequency WHERE volume_id=? '
                    'AND question_id NOT IN (SELECT value FROM json_each(?))', (volume_id, json.dumps(ids)))
            frequency = {int(qid): (mid, final) for qid, mid, final in store.execute(
                'SELECT question_id,midterm,final FROM question_exam_frequency WHERE volume_id=?', (volume_id,))}
            return str(row[1]), frequency
        previous = stored_inputs if saved and saved[0] == grouping_source else None
        if previous is not None and not {'by_question', 'primary_types', 'point_counts'} <= previous.keys():
            previous = None
        if snapshot is None:
            selected = ids if previous is None else sorted(set(ids) & changed_ids)
            snapshot = load_snapshot(bank, db_path, data_root, inventory=inventory, question_ids=selected)
            snapshot['volumes'] = inventory['volumes']
        if previous is not None:
            previous['tpl_sets'] = {}
        prepared = _prepare(bank, snapshot, volume, previous=previous, changed_ids=changed_ids)
        affected = None
        if previous is not None:
            old_records = {int(key): value for key, value in previous['recs'].items()}
            affected = {chapter for qid in changed_ids for rec in
                        (old_records.get(qid), prepared['recs'].get(qid)) if rec
                        for chapter in [rec['chapter'], *rec['direct_chapters']] if chapter}
            template_ids = [qid for qid, rec in prepared['recs'].items() if rec['chapter'] in affected]
            prepared['tpl_sets'] = {int(qid): frozenset(json.loads(value)) for qid, value in store.execute(
                'SELECT key,value FROM volume_exam_inputs,json_each(templates) '
                'WHERE volume_id=? AND CAST(key AS INTEGER) IN (SELECT value FROM json_each(?))',
                (volume_id, json.dumps(template_ids)))}
        sections = (frozenset(section['knowledge_id'] for chapter in volume['chapters']
                            if chapter['knowledge_id'] in affected for section in chapter['sections'])
                    | frozenset(f"{chapter}#synthesis" for chapter in affected)) if affected is not None else None
        profile, frequency = build_volume_exam_profile(bank, snapshot, volume, section_ids=sections, prepared=prepared)
        if affected is not None and row is not None:
            chapters = {chapter['id']: chapter for chapter in json.loads(row[1])['chapters']
                        if chapter['id'] not in affected}
            chapters.update((chapter['id'], chapter) for chapter in profile['chapters'])
            profile['chapters'] = [chapters[chapter['knowledge_id']] for chapter in volume['chapters']
                                   if chapter['knowledge_id'] in chapters]
        inputs = {key: prepared[key] for key in ('papers', 'groups', 'group_of', 'counted', 'recs', 'by_question', 'primary_types', 'point_counts')}
        inputs['counted'] = sorted(inputs['counted'])
        with store:
            _save_review_sections(bank, store, volume_id, profile)
            profile = json.dumps(profile, ensure_ascii=False)
            if previous is None:
                templates = {key: sorted(value) for key, value in prepared['tpl_sets'].items()}
                store.execute('INSERT OR REPLACE INTO volume_exam_inputs VALUES (?,?,?,?)',
                    (volume_id, grouping_source, json.dumps(inputs, ensure_ascii=False), json.dumps(templates, ensure_ascii=False)))
            else:
                store.execute('UPDATE volume_exam_inputs SET payload=? WHERE volume_id=?',
                              (json.dumps(inputs, ensure_ascii=False), volume_id))
            store.execute("INSERT OR REPLACE INTO volume_exam_profile VALUES (?, ?, ?)", (volume_id, source, profile))
            old_frequency = {int(qid): (mid, final) for qid, mid, final in store.execute(
                'SELECT question_id,midterm,final FROM question_exam_frequency WHERE volume_id=?', (volume_id,))}
            store.executemany('DELETE FROM question_exam_frequency WHERE question_id=? AND volume_id=?',
                              [(qid, volume_id) for qid in old_frequency.keys() - frequency.keys()])
            store.executemany("INSERT OR REPLACE INTO question_exam_frequency VALUES (?, ?, ?, ?)",
                              [(qid, volume_id, mid, final) for qid, (mid, final) in frequency.items()
                               if old_frequency.get(qid) != (mid, final)])
    return profile, frequency


def volume_exam_profile(bank: sqlite3.Connection, db_path: Path, data_root: Path | None,
                        volume_id: str, inventory: dict[str, Any] | None = None) -> dict[str, Any]:
    attach_projection(bank, db_path, data_root)
    row = bank.execute('SELECT profile FROM proj.volume_exam_profile WHERE volume_id=?',
                       (volume_id,)).fetchone()
    if row is None:
        from question_bank.services.question_read_service import QuestionBankSnapshotUnavailable
        raise QuestionBankSnapshotUnavailable('本册章节考情尚未整理，请先完成题库资料维护。')
    return json.loads(row[0])


def prepare_exam_frequency(bank: sqlite3.Connection, db_path: Path, data_root: Path | None,
                           inventory: dict[str, Any] | None = None) -> None:
    """Frequency sorting reads the rows maintained with the chapter profile."""
    attach_projection(bank, db_path, data_root)


def exam_frequencies(bank: sqlite3.Connection, db_path: Path, data_root: Path | None,
                     inventory: dict[str, Any] | None = None) -> dict[int, tuple[float | None, float | None]]:
    """Per-question exam frequency of every volume, in catalogue order."""
    from question_bank.taxonomy.curriculum_catalog import load_curriculum_catalog
    attach_projection(bank, db_path, data_root)
    result: dict[int, tuple[float | None, float | None]] = {}
    for volume in load_curriculum_catalog()["volumes"]:
        volume_id = str(volume["id"])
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


def wording_candidate_ids(bank: sqlite3.Connection, targets: list[QuestionTextProfile]) -> list[list[int]]:
    """Filter a paper's wording matches using an already validated, attached projection."""
    result: list[list[int]] = [[] for _ in targets]
    if not any(target.normalized for target in targets):
        return result

    from itertools import groupby

    import numpy as np

    profiles = bank.execute("""SELECT question_id,normalized_length,ngram_count
        FROM proj.question_wording_profile WHERE normalized_length>0 ORDER BY question_id""").fetchall()
    if not profiles:
        return result
    positions = {int(row[0]): index for index, row in enumerate(profiles)}
    lengths = np.array([row[1] for row in profiles], dtype=np.int64)
    grams = np.array([row[2] for row in profiles], dtype=np.int64)
    # Bound the working array even when the caller supplies a large paper.
    step = max(1, min(32, 500_000 // len(profiles)))
    for start in range(0, len(targets), step):
        batch = targets[start:start + step]
        wanted: dict[str, list[tuple[int, int]]] = {}
        for offset, target in enumerate(batch):
            for character, count in target.char_counts.items():
                wanted.setdefault(character, []).append((offset, count))
        if not wanted:
            continue
        shared = np.zeros((len(batch), len(profiles)), dtype=np.int64)
        rows = bank.execute("""SELECT character,question_id,occurrences FROM proj.question_wording_character
            WHERE character IN (SELECT value FROM json_each(?)) ORDER BY character,question_id""",
            (json.dumps(sorted(wanted), ensure_ascii=False),))
        for character, entries in groupby(rows, key=lambda row: row[0]):
            posting = [(positions[int(row[1])], int(row[2])) for row in entries if int(row[1]) in positions]
            if posting:
                indices, counts = np.asarray(posting, dtype=np.int64).T
                for offset, count in wanted[character]:
                    shared[offset, indices] += np.minimum(counts, count)
        for offset, target in enumerate(batch):
            if not target.normalized:
                continue
            common = shared[offset]
            sequence_bound = 2.0 * common / (lengths + len(target.normalized))
            # Each common n-gram consumes a first character in both wordings.
            gram_upper = np.minimum(np.minimum(common, grams), len(target.ngrams))
            denominator = grams + len(target.ngrams) - gram_upper
            jaccard_bound = np.divide(gram_upper, denominator, out=np.zeros(len(profiles)), where=denominator > 0)
            selected = np.flatnonzero(np.maximum(sequence_bound, jaccard_bound) >= 0.69995)
            result[start + offset] = [int(profiles[position][0]) for position in selected]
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
