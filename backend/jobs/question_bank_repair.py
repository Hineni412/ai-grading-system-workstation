"""Explicit, previewed question-bank gaps; never submit the whole library."""
from __future__ import annotations

from collections import OrderedDict
from contextlib import closing
from dataclasses import replace
from hashlib import sha256
import json
from pathlib import Path
import re
import sqlite3
import threading
from typing import Any, Callable

from integration.data_generation import (
    commit_generation,
    data_version_token,
    question_version_state,
)
from question_bank.database.schema import connect
from question_bank.question_types import is_type_key, type_candidate_fingerprint
from question_bank.services.question_read_service import (
    QuestionBankReadService,
    _read_connection,
    _taxonomy_generation_token,
)
from question_bank.solution_evidence.part_assessments import load_profiles
from question_bank.taxonomy.curriculum_catalog import curriculum_volume
from question_bank.taxonomy.governance import TaxonomyGovernance, get_taxonomy_governance
from question_bank.training_criteria import QuestionAnalysisInputLoader
from question_bank.training_criteria.analysis import source_content_hash_reuse
from question_bank.training_criteria.versioning import saved_analysis_states

from .manager import JobCancellationRequested, JobContext
from .tagging_sync import _failure, _load_tagging_candidates, _plan_taxonomy


_TYPE_CONTRACT_CACHE_LIMIT = 256
_TYPE_CONTRACT_CACHE_LOCK = threading.Lock()
# Snapshots are deeply immutable, so hits share the object directly.
_TYPE_CONTRACT_CACHE: OrderedDict[tuple, tuple[Any, int]] = OrderedDict()

# Entrance papers have no own volume; their analysis runs under the canonical
# all-junior scope (the governance expands their candidates to every volume).
# 保存结论的题面核对只依赖现行 source_content_hash，它不含册别参数；
# 兼容集里带册别的旧版哈希不影响现行标记的有效性。
ENTRANCE_ANALYSIS_VOLUME = 'bnu24-math-g9-lower'


def analysis_volumes(conn, question_ids, entrance_ids) -> dict[int, str | None]:
    """每题的分析册别：学期试卷题用其试卷册别，中考题固定用九下。

    中考题无论传哪一册，题型候选与现行题面哈希都相同（治理层对中考卷
    展开为全初中），统一用 ENTRANCE_ANALYSIS_VOLUME 使补齐分组稳定。
    """
    ids = sorted(int(qid) for qid in question_ids)
    result: dict[int, str | None] = {}
    for start in range(0, len(ids), 500):
        batch = ids[start:start + 500]
        marks = ','.join('?' for _ in batch)
        for qid, grade, semester, version in conn.execute(
                "SELECT q.id,p.grade,p.semester,p.textbook_version FROM questions q "
                f"LEFT JOIN papers p ON p.id=q.paper_id WHERE q.id IN ({marks})", batch):
            if int(qid) in entrance_ids:
                result[int(qid)] = ENTRANCE_ANALYSIS_VOLUME
            else:
                volume = curriculum_volume(grade=grade, semester=semester,
                                           textbook_version=version)
                result[int(qid)] = volume['id'] if volume else None
    return {qid: result.get(qid) for qid in ids}


_GOVERNANCE_BY_DB: dict[tuple[str, str], TaxonomyGovernance] = {}
_GOVERNANCE_LOCK = threading.Lock()


def _governance_for(db_path: Path) -> TaxonomyGovernance:
    """One long-lived governance per state file and question-bank database."""
    current = get_taxonomy_governance()
    state_path = current.state_path
    if current.knowledge_graph_db_path.resolve() == Path(db_path).resolve():
        return current
    key = (str(state_path), str(db_path))
    with _GOVERNANCE_LOCK:
        if key not in _GOVERNANCE_BY_DB:
            _GOVERNANCE_BY_DB[key] = TaxonomyGovernance(
                state_path=state_path, knowledge_graph_db_path=db_path)
        return _GOVERNANCE_BY_DB[key]


def _with_type_contracts(questions, db_path: Path, governance=None,
                         junior_ids: set[int] | None = None):
    governance = governance or _governance_for(db_path)
    taxonomy_token = _taxonomy_generation_token()
    qv_state = question_version_state(db_path)
    generation = (None if qv_state is not None
                  else data_version_token(db_path, "materials") or commit_generation(db_path))
    state_path = str(getattr(governance, "state_path", "") or "")
    keys: dict[int, tuple] = {}
    contracts: dict[int, Any] = {}
    revisions: set[int] = set()
    missing = []
    for question in questions:
        scope = 'junior' if junior_ids and question.question_id in junior_ids else 'volume'
        if qv_state is not None:
            key = ("type-contract-v2", scope, int(question.question_id),
                   str(getattr(question, "source_content_hash", "") or ""),
                   qv_state.versions.get(int(question.question_id), 0),
                   qv_state.materials_global,
                   taxonomy_token, state_path)
        else:
            key = ("type-contract-v1", scope, int(question.question_id),
                   str(getattr(question, "source_content_hash", "") or ""),
                   taxonomy_token, generation, state_path)
        keys[question.question_id] = key
        with _TYPE_CONTRACT_CACHE_LOCK:
            entry = _TYPE_CONTRACT_CACHE.get(key)
            if entry is not None:
                _TYPE_CONTRACT_CACHE.move_to_end(key)
        if entry is None:
            missing.append(question)
            continue
        snapshot, revision = entry
        contracts[question.question_id] = snapshot
        revisions.add(revision)
    if missing:
        # Contracts are planned per question from one shared snapshot, so only
        # questions whose content or taxonomy era changed are re-planned.
        junior_set = junior_ids or set()
        contexts = {}
        for question in missing:
            context = question.tagging_context
            if question.question_id in junior_set:
                context = replace(context, type_candidate_scope='junior')
            contexts[question.question_id] = context
        planned, revision = _plan_taxonomy(None, governance, contexts=contexts)
        revisions.add(revision)
        with _TYPE_CONTRACT_CACHE_LOCK:
            for question_id, snapshot in planned.items():
                contracts[question_id] = snapshot
                _TYPE_CONTRACT_CACHE[keys[question_id]] = (snapshot, revision)
                _TYPE_CONTRACT_CACHE.move_to_end(keys[question_id])
            while len(_TYPE_CONTRACT_CACHE) > _TYPE_CONTRACT_CACHE_LIMIT:
                _TYPE_CONTRACT_CACHE.popitem(last=False)
    if len(revisions) > 1:
        raise ValueError("per-question taxonomy plans do not share one revision")
    return [replace(question, taxonomy_contract=contracts.get(question.question_id, {}))
            for question in questions]


def _current_type_review(value: str, question) -> dict[str, Any] | None:
    from question_bank.training_criteria.analysis import compatible_source_content_hashes
    try:
        review = json.loads(value)
    except (TypeError, ValueError):
        return None
    if (isinstance(review, dict) and review.get('status') == 'type_unclassified'
            and review.get('review_source') == 'model_result'
            and isinstance(review.get('reason'), str) and review['reason'].strip()
            and review.get('source_hash') in compatible_source_content_hashes(question, kind='tag')
            and review.get('type_candidate_fingerprint') == type_candidate_fingerprint(question.taxonomy_contract)):
        return review
    return None


def _status_marker(value: str, status: str) -> dict[str, Any] | None:
    """Parse a tag_status value; return it only when its status matches."""
    try:
        marker = json.loads(value)
    except (TypeError, ValueError):
        return None
    if isinstance(marker, dict) and marker.get('status') == status:
        return marker
    return None


def _stem_preview(text: str, limit: int = 60) -> str:
    """Single-line stem excerpt for list rows; markup stripped best-effort."""
    from question_bank.services.calculation_layout import calculation_text_lines

    calculation = calculation_text_lines(str(text), first_part_only=True)
    if calculation:
        text = " ".join(calculation) + " …"
    text = re.sub(r'!\[[^\]]*\]\([^)]*\)', ' ', str(text))
    text = re.sub(r'<[^>]+>', ' ', text)
    text = re.sub(r'\$+', '', text)
    return ' '.join(text.split())[:limit]


def _repair_model_name() -> str | None:
    """补齐任务实际使用的模型名；未配置可用模型时返回 None。

    与 backend/jobs/default_handlers.py 的 resolved_tagging_factory
    构造方式完全一致（resolved_link_gateway_factory 由同一服务构建），
    分析步骤与关联步骤共用同一模型名。
    """
    from question_bank.services.ai_tagging_service import resolved_tagging_model_name
    return resolved_tagging_model_name()


def repair_preview(service: QuestionBankReadService, kind: str,
                   question_ids: list[int] | None = None, *,
                   response_mode: str = 'full', lane: str | None = None,
                   page: int = 1, page_size: int = 20, step: str | None = None) -> dict[str, Any]:
    """全部试卷的补齐清单：指定题目时现场核对，否则读取已保存的逐题结论。"""
    if kind not in {'skills', 'analysis', 'all'}:
        raise ValueError('请选择有效的补齐范围')
    if question_ids is not None:
        preview = _compute_repair_preview(service, kind, question_ids)
    else:
        preview = stored_repair_preview(service, kind=kind, response_mode=response_mode,
                                        lane=lane, page=page, page_size=page_size, step=step)
    preview['model_name'] = _repair_model_name()
    return preview


# 逐题补齐结论存在 cache/question_projection.db：题目版本或所属试卷资料变化
# 只重算该题；知识标准、本规则或实际已发布字段候选变化时重算补齐结论。
# 词表观察变化不等于候选变化。付费前仍由任务现场核对。
REPAIR_ROW_RULES = 14
_REPAIR_SCHEMA = """
DROP TABLE IF EXISTS repair_row_state;
DROP TABLE IF EXISTS repair_rows_state;
CREATE TABLE IF NOT EXISTS question_repair_row (
    question_id INTEGER PRIMARY KEY,
    version TEXT NOT NULL,
    item TEXT,
    summary TEXT,
    canonical_item TEXT
);
CREATE TABLE IF NOT EXISTS repair_row_basis (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    basis TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS repair_row_lane ON question_repair_row(
    json_extract(item, '$.lane'), question_id);
"""
_REPAIR_ROW_LOCK = threading.Lock()


def _repair_basis(conn) -> str:
    from question_bank.services.question_projection import _identity
    return sha256(json.dumps([REPAIR_ROW_RULES, _identity(conn)],
                             default=str, ensure_ascii=False).encode()).hexdigest()


def _repair_row_tokens(conn, question_ids=None) -> dict[int, str]:
    """每题的重算标记：题目版本 + 决定分析册别与中考身份的试卷资料。"""
    from question_bank.services.question_skill_index import load_skill_inventory
    inventory = load_skill_inventory(conn, question_ids, include_nodes=False)
    entrance = inventory['entrance_ids']
    tokens = {}
    restriction = '' if question_ids is None else ' WHERE q.id IN (SELECT value FROM json_each(?))'
    parameters = () if question_ids is None else (json.dumps(sorted(question_ids)),)
    for qid, version, *paper in conn.execute(
            "SELECT q.id, COALESCE(v.version, 0), p.grade, p.semester, p.textbook_version, "
            "p.exam_type, p.title FROM questions q JOIN papers p ON p.id=q.paper_id "
            "LEFT JOIN question_versions v ON v.question_id=q.id" + restriction, parameters):
        if int(qid) in inventory['questions']:
            paper_key = sha256(json.dumps([*paper, int(qid) in entrance], default=str,
                                          ensure_ascii=False).encode()).hexdigest()[:16]
            tokens[int(qid)] = f'{int(version)}:{paper_key}'
    return tokens


def refresh_repair_rows(service: QuestionBankReadService, *, question_ids: set[int] | None = None,
                        display_source: str | None = None) -> Path:
    """Maintain repair rows after source writes; ordinary reads never call this."""
    from question_bank.services.question_projection import projection_path, _projection_store
    from question_bank.services.question_read_service import _taxonomy_generation_token
    db = service.db_path
    path = projection_path(db, service.data_root)
    taxonomy_generation = json.dumps(_taxonomy_generation_token(), ensure_ascii=False)
    with _REPAIR_ROW_LOCK:
        with _read_connection(db) as conn:
            basis = _repair_basis(conn)
            source = [basis, int(conn.execute(
                "SELECT version FROM data_versions WHERE domain='materials'").fetchone()[0]),
                int(conn.execute("SELECT version FROM data_versions WHERE domain='materials_global'").fetchone()[0])]
        path.parent.mkdir(parents=True, exist_ok=True)
        with _projection_store(path) as store:
            if store.execute('PRAGMA journal_mode').fetchone()[0] != 'wal':
                store.execute("PRAGMA journal_mode=WAL")
            store.executescript(_REPAIR_SCHEMA)
            columns = {row[1] for row in store.execute('PRAGMA table_info(question_repair_row)')}
            layout_ready = {'summary', 'canonical_item'} <= columns
            if layout_ready:
                layout_ready = store.execute(
                    'SELECT 1 FROM question_repair_row WHERE summary IS NULL LIMIT 1').fetchone() is None
            for column in ('summary', 'canonical_item'):
                if column not in columns:
                    store.execute(f'ALTER TABLE question_repair_row ADD COLUMN {column} TEXT')
            state = store.execute("SELECT basis FROM repair_row_basis").fetchone()
            try:
                previous = json.loads(state[0]) if state else {}
            except ValueError:
                # Compatibility input: the former basis stored only this token.
                previous = {'basis': state[0]} if state else {}
            if not layout_ready:
                previous = {}
            field_catalog_fingerprints = previous.get('field_catalog_fingerprints')
            if (not field_catalog_fingerprints
                    or previous.get('taxonomy_generation') != taxonomy_generation):
                from question_bank.services.intake_classification import complete_candidates, scope_proof
                field_catalog_fingerprints = {field: scope_proof(field, rows, release_id='',
                    taxonomy_revision=None)['candidate_fingerprint'] for field, rows in
                    complete_candidates(_governance_for(db)).items()}
                if previous.get('field_catalog_fingerprints') != field_catalog_fingerprints:
                    previous = {}
            if (previous.get('rules') == REPAIR_ROW_RULES and previous.get('source') == source
                    and previous.get('taxonomy_generation') == taxonomy_generation):
                if display_source is not None:
                    with store:
                        store.execute("UPDATE repair_row_basis SET basis=json_set(basis,'$.display_source',?) WHERE id=1",
                                      (display_source,))
                return path
            selected = (question_ids if previous.get('basis') == basis
                        and previous.get('source', [None, None, None])[2] == source[2] else None)
            with _read_connection(db) as conn:
                versions = _repair_row_tokens(conn, selected)
            if previous.get('basis') == basis:
                restriction = '' if selected is None else ' WHERE question_id IN (SELECT value FROM json_each(?))'
                stored = dict(store.execute("SELECT question_id, version FROM question_repair_row" + restriction,
                    () if selected is None else (json.dumps(sorted(selected)),)))
            else:
                stored = {}
                with store:
                    store.execute("DELETE FROM question_repair_row")
                    store.execute("INSERT OR REPLACE INTO repair_row_basis VALUES (1, '')")
            changed = sorted(qid for qid, version in versions.items() if stored.get(qid) != version)
            removed = [qid for qid in stored if qid not in versions]
            changed_rows = (json.dumps([*changed, *removed]),)
            incremental = (previous.get('basis') == basis and previous.get('link_groups') is not None
                and previous.get('taxonomy_generation') == taxonomy_generation
                and previous.get('source', [None, None, None])[2] == source[2])
            old_rows = {int(qid): json.loads(value) for qid, value in store.execute(
                'SELECT question_id,summary FROM question_repair_row '
                'WHERE question_id IN (SELECT value FROM json_each(?))', changed_rows)} if incremental else None
            if changed:
                preview = _compute_repair_preview(service, 'all', changed)
                items = {item['id']: item for item in preview['items']}
                with store:
                    store.executemany(
                        "INSERT OR REPLACE INTO question_repair_row VALUES (?,?,?,?,?)",
                        [(qid, versions[qid], json.dumps({
                            'item': items.get(qid),
                            'completion': preview['completion_by_question'][qid],
                        }, ensure_ascii=False), json.dumps({
                            'item': {key: value for key, value in items[qid].items() if key in {
                                'id', 'curriculum_volume_id', 'missing', 'blocked_reason', 'blocked_kind',
                                'completion', 'no_match', 'type_pending_reason', 'type_scope'}
                            } if qid in items else None,
                            'completion': preview['completion_by_question'][qid],
                        }, ensure_ascii=False), json.dumps(items[qid], sort_keys=True, ensure_ascii=False)
                            if qid in items else None) for qid in changed])
            with store:
                store.executemany("DELETE FROM question_repair_row WHERE question_id=?",
                                  [(qid,) for qid in removed])
            facets = (previous.get('previews', {}).get('facet_catalog')
                      if previous.get('basis') == basis
                      and previous.get('taxonomy_generation') == taxonomy_generation else None)
            previous_counts = (previous.get('previews', {}).get('all') if previous.get('basis') == basis
                and previous.get('source', [None, None, None])[2] == source[2] else None)
            link_groups = {}
            metadata = _repair_metadata(service, store, facet_catalog=facets, catalog_counts=previous_counts,
                previous=previous.get('previews') if incremental else None, old_rows=old_rows,
                changed_ids=set(changed) | set(removed), previous_groups=previous.get('link_groups'),
                link_groups=link_groups)
            with store:
                store.execute("INSERT OR REPLACE INTO repair_row_basis VALUES (1, ?)",
                              (json.dumps({'rules': REPAIR_ROW_RULES, 'basis': basis, 'source': source, 'previews': metadata,
                                           'field_catalog_fingerprints': field_catalog_fingerprints,
                                           'taxonomy_generation': taxonomy_generation, 'link_groups': link_groups,
                                           **({'display_source': display_source} if display_source is not None else {})},
                                          ensure_ascii=False),))
    return path


def _repair_store(service: QuestionBankReadService):
    from question_bank.services.question_projection import projection_path, PROJECTION_RULES
    from question_bank.services.question_read_service import QuestionBankSnapshotUnavailable
    path = projection_path(service.db_path, service.data_root).resolve()
    try:
        store = sqlite3.connect(f'{path.as_uri()}?mode=ro', uri=True)
        state = store.execute('SELECT basis FROM repair_row_basis WHERE id=1').fetchone()
        metadata = json.loads(state[0]) if state else {}
        rule = store.execute('SELECT rules FROM projection_state WHERE id=1').fetchone()
        if not rule or int(rule[0]) != PROJECTION_RULES:
            raise ValueError('repair display rules not prepared')
        if (metadata.get('rules') != REPAIR_ROW_RULES or not metadata.get('field_catalog_fingerprints')
                or 'previews' not in metadata or not metadata.get('display_source')):
            raise ValueError('repair results not published')
        with _read_connection(service.db_path) as bank:
            versions = [int(bank.execute('SELECT version FROM data_versions WHERE domain=?',
                         (domain,)).fetchone()[0]) for domain in ('materials', 'materials_global')]
        if metadata.get('source', [])[1:] != versions:
            raise ValueError('repair results not current')
    except (OSError, sqlite3.Error, ValueError) as exc:
        if 'store' in locals():
            store.close()
        raise QuestionBankSnapshotUnavailable('题库处理结果尚未整理，请先完成题库资料维护。') from exc
    return store, metadata['previews']


def stored_repair_rows(service: QuestionBankReadService,
                       question_ids: list[int] | None = None) -> dict[int, dict[str, Any]]:
    store, _ = _repair_store(service)
    restriction = '' if question_ids is None else ' AND question_id IN (SELECT value FROM json_each(?))'
    parameters = () if question_ids is None else (json.dumps(question_ids),)
    with closing(store):
        return {int(qid): value['item'] for qid, text in store.execute(
            'SELECT question_id, item FROM question_repair_row WHERE item IS NOT NULL'
            + restriction + ' ORDER BY question_id', parameters)
            if (value := json.loads(text)).get('item') is not None}


def _repair_metadata(service: QuestionBankReadService, store, *, facet_catalog=None, catalog_counts=None,
                     previous=None, old_rows=None, changed_ids=None, previous_groups=None,
                     link_groups=None) -> dict[str, Any]:
    """Save display counts at the same write boundary as the per-question rows."""
    from question_bank.services.question_skill_index import volume_uses_key_steps
    from question_bank.taxonomy.curriculum_catalog import load_curriculum_catalog
    restriction = (' WHERE question_id IN (SELECT value FROM json_each(?))' if previous is not None else '')
    parameters = (json.dumps(sorted(changed_ids)),) if previous is not None else ()
    saved = {int(qid): json.loads(text) for qid, text in store.execute(
        'SELECT question_id,summary FROM question_repair_row' + restriction + ' ORDER BY question_id', parameters)}
    rows = {qid: value['item'] for qid, value in saved.items() if value.get('item')}
    completion = {qid: value['completion'] for qid, value in saved.items()}
    with _read_connection(service.db_path) as conn:
        review_ids = [int(row[0]) for row in store.execute(
            "SELECT question_id FROM question_projection WHERE criteria_needs_review=1" +
            (' AND question_id IN (SELECT value FROM json_each(?))' if previous is not None else '') +
            ' ORDER BY question_id', parameters)]
        scanned = (previous['all']['scanned_count'] + len(saved) - len(old_rows) if previous is not None else conn.execute(
            "SELECT COUNT(*) FROM questions q JOIN papers p ON p.id=q.paper_id "
            "WHERE q.is_deleted=0 AND COALESCE(p.import_status,'')<>'deleted'").fetchone()[0])
        review = [row for row in previous['all']['criteria_review'] if row['id'] not in changed_ids] if previous is not None else []
        for start in range(0, len(review_ids), 500):
            batch = review_ids[start:start + 500]
            marks = ','.join('?' for _ in batch)
            review.extend({'id': int(row[0]), 'question_number': str(row[1]), 'paper_title': str(row[2] or '')}
                          for row in conn.execute(
                f"SELECT q.id,q.question_number,p.title FROM questions q JOIN papers p ON p.id=q.paper_id "
                f"WHERE q.id IN ({marks}) AND q.is_deleted=0 AND COALESCE(p.import_status,'')<>'deleted' "
                "ORDER BY q.id", batch))
        review.sort(key=lambda row: row['id'])
        if catalog_counts is not None:
            key_steps = catalog_counts['key_step_volume_ids']
            type_count = catalog_counts['junior_type_candidate_count']
        else:
            key_steps = [volume['id'] for volume in load_curriculum_catalog()['volumes']
                         if volume_uses_key_steps(conn, volume['id'])]
            type_count = sum(1 for (key,) in conn.execute(
                "SELECT n.stable_key FROM knowledge_graph_node_profiles n JOIN knowledge_graph_releases r "
                "ON r.release_id=n.release_id WHERE r.status='active' AND n.status='active'") if is_type_key(key))
        if facet_catalog is None:
            from question_bank.current_knowledge import CurrentKnowledgeResolver, CurrentKnowledgeUnavailable
            try:
                taxonomy_revision = CurrentKnowledgeResolver.from_connection(conn).taxonomy_revision
            except CurrentKnowledgeUnavailable:
                taxonomy_revision = None
            taxonomy, lookup = _governance_for(service.db_path).snapshot_and_identity_lookup(taxonomy_revision=taxonomy_revision)
    review_by_id = {row['id']: row for row in review}
    lanes = dict(previous['all']['todo_counts']) if previous is not None else dict.fromkeys(('ai', 'criteria', 'source', 'no_link', 'pool'), 0)
    steps = dict(previous['all']['repair_step_counts']) if previous is not None else dict.fromkeys(('analysis', 'types', 'types_junior', 'knowledge_points', 'skills', 'attributes'), 0)
    for value in (old_rows or {}).values():
        if value.get('lane') in lanes:
            lanes[value['lane']] -= 1
        for part in value.get('steps', []):
            steps[part] -= 1
    updates = []
    for qid, value in saved.items():
        item = value.get('item')
        lane = ('criteria' if qid in review_by_id else
                'source' if item and item.get('blocked_reason') and item.get('blocked_kind') in {'source', 'review'} else
                'pool' if item and (value['completion']['workflow'] == 'awaiting_classification'
                                   or item.get('blocked_reason')) else 'ai' if item else 'complete')
        if lane in lanes:
            lanes[lane] += 1
        item_steps = []
        if item and lane == 'ai':
            missing, no_match = set(item['missing']), item.get('no_match', {})
            if missing & {'tags', 'evidence', 'criteria'}:
                item_steps.append('analysis')
            if 'types' in missing and not no_match.get('types') and not item.get('type_pending_reason'):
                item_steps.append('types_junior' if item.get('type_scope') == 'junior' else 'types')
            item_steps.extend(part for part in ('knowledge_points', 'skills') if part in missing and not no_match.get(part))
            if 'attributes' in missing and not no_match.get('attributes'):
                item_steps.append('attributes')
            for part in item_steps:
                steps[part] += 1
        review_item = review_by_id.get(qid)
        changed = (value.get('lane') != lane or value.get('review') != review_item
                   or value.get('steps') != item_steps)
        value.update(lane=lane, review=review_item, steps=item_steps)
        if changed:
            updates.append((json.dumps(value, ensure_ascii=False), lane,
                            json.dumps(review_item, ensure_ascii=False), json.dumps(item_steps), qid))
    with store:
        store.executemany("UPDATE question_repair_row SET summary=?,item=json_set(item,"
            "'$.lane',?,'$.review',json(?),'$.steps',json(?)) WHERE question_id=?", updates)
    full = {**_preview('all', list(rows.values()), int(scanned), key_step_volume_ids=key_steps,
                       junior_type_candidate_count=type_count, completion_by_question=completion),
            'criteria_review': review}
    metadata = {}
    for kind in ('all', 'skills', 'analysis'):
        preview = dict(_preview_kind(full, kind))
        groups = _repair_link_groups(preview['items'])
        if previous is not None:
            prior_full = _preview('all', [value['item'] for value in old_rows.values() if value.get('item')],
                int(scanned), completion_by_question={qid: value['completion'] for qid, value in old_rows.items()})
            prior = _preview_kind(prior_full, kind)
            old_groups = _repair_link_groups(prior['items'])
            for volume, count in previous_groups[kind].items():
                groups[volume] = groups.get(volume, 0) + count - old_groups.pop(volume, 0)
            for volume, count in old_groups.items():
                groups[volume] = groups.get(volume, 0) - count
            base = previous[kind]
            for field in ('question_count', 'repairable_count'):
                preview[field] += base[field] - prior[field]
            for field in ('counts', 'completion_summary', 'request_plan'):
                preview[field] = {key: value + base[field][key] - prior[field][key]
                                  for key, value in preview[field].items()}
        groups = {key: value for key, value in groups.items() if value}
        if link_groups is not None:
            link_groups[kind] = groups
        preview['request_plan']['link_requests'] = 2 * sum((count + 7) // 8 for count in groups.values())
        preview['request_plan']['request_limit'] = (2 * preview['request_plan']['analysis_requests']
            + preview['request_plan']['link_requests'] + preview['request_plan']['classification_requests'])
        # Preserve the paid-preview fingerprint exactly, without parsing every
        # saved question body again just to serialize the same canonical bytes.
        digest = sha256((json.dumps([kind], ensure_ascii=False)[:-1] + ', [').encode())
        separator = b''
        condition = '' if kind == 'all' else (
            " AND (EXISTS (SELECT 1 FROM json_each(summary,'$.item.missing') WHERE value IN " +
            ("('skills')" if kind == 'skills' else "('tags','evidence','criteria')") + ')' +
            (" OR json_extract(summary,'$.completion.basic') IN ('incomplete','source_review')" if kind == 'analysis' else '') + ')')
        for (canonical,) in store.execute('SELECT canonical_item FROM question_repair_row '
                'WHERE canonical_item IS NOT NULL' + condition + ' ORDER BY question_id'):
            digest.update(separator)
            digest.update(canonical.encode())
            separator = b', '
        digest.update(b']]')
        preview['fingerprint'] = digest.hexdigest()
        preview.pop('items')
        preview.pop('completion_by_question')
        preview.update(todo_counts=lanes, repair_step_counts=steps, criteria_review_count=len(review))
        metadata[kind] = preview
    metadata['facet_catalog'] = facet_catalog if facet_catalog is not None else {
        'identity_lookup': lookup, 'snapshot': {
            'terms_by_dimension': {dimension: [] if lookup.get(dimension) else [
                {key: term[key] for key in ('id', 'name', 'aliases') if key in term} for term in terms]
                for dimension, terms in taxonomy['terms_by_dimension'].items()}}}
    return metadata


def stored_repair_preview(service: QuestionBankReadService, *, kind: str = 'all',
                          response_mode: str = 'full', lane: str | None = None,
                          page: int = 1, page_size: int = 20, step: str | None = None) -> dict[str, Any]:
    store, metadata = _repair_store(service)
    preview = dict(metadata[kind])
    preview.update(items=[], completion_by_question={})
    if response_mode == 'summary':
        store.close()
        preview['criteria_review'] = []
        return preview
    conditions, parameters = [], []
    if kind != 'all':
        parts = ['skills'] if kind == 'skills' else ['tags', 'evidence', 'criteria']
        conditions.append("(EXISTS (SELECT 1 FROM json_each(json_extract(item,'$.item.missing')) "
                          "WHERE value IN (SELECT value FROM json_each(?)))"
                          + (" OR json_extract(item,'$.completion.basic') IN ('incomplete','source_review'))"
                             if kind == 'analysis' else ')'))
        parameters.append(json.dumps(parts))
    if lane:
        conditions.append("json_extract(item,'$.lane') IN (SELECT value FROM json_each(?))")
        parameters.append(json.dumps(['criteria', 'source', 'no_link'] if lane == 'manual' else [lane]))
    if step:
        conditions.append("EXISTS (SELECT 1 FROM json_each(json_extract(item,'$.steps')) WHERE value=?)")
        parameters.append(step)
    if response_mode == 'reserve':
        conditions.append("json_extract(item,'$.lane') NOT IN ('criteria','source') AND ("
            "json_extract(item,'$.item.blocked_kind')='standard' OR "
            "json_extract(item,'$.item.no_match.types') IS NOT NULL OR "
            "json_extract(item,'$.item.no_match.skills') IS NOT NULL OR "
            "json_extract(item,'$.item.no_match.knowledge_points') IS NOT NULL OR "
            "json_extract(item,'$.item.no_match.attributes') IS NOT NULL OR "
            "json_extract(item,'$.item.knowledge_point_reasons') NOT IN ('{}','null') OR "
            "json_extract(item,'$.item.skill_point_reasons') NOT IN ('{}','null'))")
    where = ' WHERE ' + ' AND '.join(conditions) if conditions else ''
    with closing(store):
        if response_mode == 'page':
            total = int(store.execute('SELECT COUNT(*) FROM question_repair_row' + where, parameters).fetchone()[0])
            where += ' ORDER BY question_id LIMIT ? OFFSET ?'
            parameters.extend((page_size, (page - 1) * page_size))
            preview.update(page=page, page_size=page_size, page_total=total)
            preview['criteria_review'] = []
        for qid, text in store.execute('SELECT question_id,item FROM question_repair_row' + where, parameters):
            value = json.loads(text)
            if value.get('item'):
                preview['items'].append(value['item'])
            if response_mode == 'page' and value.get('review'):
                preview['criteria_review'].append(value['review'])
            if response_mode == 'full' and not conditions:
                preview['completion_by_question'][int(qid)] = value['completion']
    return preview


def _preview_kind(preview: dict[str, Any], kind: str) -> dict[str, Any]:
    if preview['kind'] == kind:
        return preview
    wanted = {'skills'} if kind == 'skills' else {'tags', 'evidence', 'criteria'}
    items = [item for item in preview['items'] if set(item['missing']) & wanted
             or (kind == 'analysis' and item.get('completion', {}).get('basic') in {'incomplete', 'source_review'})]
    return {**_preview(kind, items, preview['scanned_count'],
                       key_step_volume_ids=preview.get('key_step_volume_ids', []),
                        junior_type_candidate_count=preview.get('junior_type_candidate_count', 0),
                        completion_by_question=preview.get('completion_by_question', {})),
            'criteria_review': preview.get('criteria_review', [])}


def load_inputs_by_volume(db_path: Path, data_root: Path, question_ids, *,
                          load_failures: dict[int, str] | None = None,
                          entrance_ids: set[int] | None = None) -> list[Any]:
    """按每题分析册别分组读取分析输入；题目顺序与册别无关。"""
    ids = sorted({int(qid) for qid in question_ids})
    if not ids:
        return []
    with _read_connection(db_path) as conn:
        if entrance_ids is None:
            from question_bank.services.question_skill_index import load_skill_inventory
            entrance_ids = load_skill_inventory(conn)['entrance_ids']
        volumes = analysis_volumes(conn, ids, entrance_ids)
    groups: dict[str, list[int]] = {}
    for qid in ids:
        groups.setdefault(volumes.get(qid) or '', []).append(qid)
    loader = QuestionAnalysisInputLoader(db_path=db_path, data_root=data_root)
    loaded = []
    for volume_id, group in sorted(groups.items()):
        loaded.extend(loader.load(group, curriculum_volume_id=volume_id,
                                  load_failures=load_failures))
    return loaded


def _compute_repair_preview(service: QuestionBankReadService, kind: str,
                            question_ids) -> dict[str, Any]:
    if kind not in {'skills', 'analysis', 'all'}:
        raise ValueError('请选择有效的补齐范围')
    from question_bank.services.question_projection import analysis_states, load_snapshot
    from question_bank.services.question_skill_index import load_skill_inventory, volume_uses_key_steps
    from question_bank.current_knowledge import CurrentKnowledgeResolver, CurrentKnowledgeUnavailable
    from question_bank.question_types import is_training_target
    db = service.db_path
    root = service.data_root or db.parent.parent
    with _read_connection(db) as conn:
        inventory = load_skill_inventory(conn, question_ids)
        scoped = {int(qid) for qid in question_ids}
        if not scoped.issubset(inventory['questions']):
            raise ValueError('补齐题目已不存在')
        entrance_ids = inventory['entrance_ids']
        volumes = analysis_volumes(conn, scoped, entrance_ids)
        key_step_volumes = {volume for volume in set(volumes.values())
                            if volume and volume_uses_key_steps(conn, volume)}
        # 关键步骤只属于学期试卷所在册；中考题不报关键步骤缺口。
        skill_capable = {qid for qid in scoped if qid not in entrance_ids
                         and volumes.get(qid) in key_step_volumes}
        # Readiness and skill links come from the stored projection; question
        # content is loaded below only for questions that land in the gap list.
        snapshot = load_snapshot(conn, db, service.data_root, sorted(scoped), inventory=inventory)
        # Earlier learned skills are valid step associations. Keep their role
        # for diagnosis/training; only truly unassociated steps need filling.
        skill_gaps = {qid: gaps for qid, points in snapshot['gap_points'].items()
                      if (gaps := [point for point in points if not point.get('prerequisite_skill_linked')])}
        if kind == 'skills':
            scoped.intersection_update(skill_gaps)
            scoped.intersection_update(skill_capable)
        ids = sorted(scoped)
        states = analysis_states(conn, db, service.data_root, ids)
        # These are the same saved, source-checked candidate targets used by
        # training selection. Student level and original-question exclusion
        # remain later selection rules, not question classification rules.
        try:
            resolver = CurrentKnowledgeResolver.from_connection(conn)
        except CurrentKnowledgeUnavailable:
            resolver = None
        training_ready = set()
        for qid, target in conn.execute(
                "SELECT t.question_id,t.target_key FROM proj.question_candidate_target t "
                "JOIN proj.question_candidate_filter f ON f.question_id=t.question_id "
                "WHERE f.scope_complete=1 AND t.question_id IN (SELECT value FROM json_each(?))",
                (json.dumps(ids),)):
            if resolver is not None and is_training_target(target, resolver, volumes.get(int(qid)) or ''):
                training_ready.add(int(qid))
    if not ids:
        return _preview(kind, [], 0)
    _, tag_complete, _ = _load_tagging_candidates(db, ids, require_difficulty=True)
    tags_ready = set(tag_complete)
    with connect(db) as conn:
        marks = ','.join('?' for _ in ids)
        rows = {int(row['id']): dict(row) for row in conn.execute(
            f'SELECT q.*,p.title AS paper_title FROM questions q JOIN papers p ON p.id=q.paper_id WHERE q.id IN ({marks})', ids)}
        teacher = {str(row[0]) for row in conn.execute(
            f"SELECT DISTINCT evidence_version_id FROM evidence_point_knowledge_links WHERE question_id IN ({marks}) AND source_kind='teacher'", ids)}
        type_reviews = {}
        for review in conn.execute(
                f"SELECT question_id,tag_value FROM question_tags WHERE question_id IN ({marks}) "
                "AND tag_type='tag_status' AND (json_valid(tag_value)=0 OR "
                "COALESCE(json_extract(tag_value,'$.status'),'')<>'classification_deferred') ORDER BY id", ids):
            type_reviews.setdefault(int(review[0]), []).append(str(review[1]))
        heads = {int(row['question_id']): dict(row) for row in conn.execute(
            f'SELECT * FROM training_criterion_heads WHERE question_id IN ({marks})', ids)}
        from question_bank.services.intake_classification import SIX_VOLUME_FIELDS, markers
        from question_bank.services.intake_classification import reconcile_marker_sends
        intake_marks = reconcile_marker_sends(markers(conn, ids), service.data_root)
        from question_bank.taxonomy.curriculum_catalog import curriculum_knowledge_node
        fine_points = {(int(qid), version, pid) for qid, version, pid, key in conn.execute(
            f"SELECT question_id,evidence_version_id,evidence_point_id,stable_key FROM effective_evidence_point_knowledge_links "
            f"WHERE question_id IN ({marks}) AND resolution_status='resolved' AND weight>0 "
            "AND graph_release_id=?", [*ids, snapshot.get('release')])
            if (curriculum_knowledge_node(key) or {}).get('level') == 3}
    items = []
    completion = {}
    pending: dict[int, list[str]] = {}
    missing_answers = {qid for qid in ids if not str(rows[qid]['answer_text'] or '').strip()}
    # At this write-side calculation, inspect only answerless questions. Older
    # evidence may contain targets without answers; readiness alone is not proof.
    answer_profiles = load_profiles(db, [qid for qid in missing_answers if states[qid]['evidence_ready']],
                                   data_root=root, verify_source=True) if missing_answers else {}
    for qid, profile in answer_profiles.items():
        parts = (profile.get('evidence') or {}).get('parts') or []
        if profile.get('available') and parts and all(
                str(part.get('canonical_answer' if part.get('response_mode') == 'exact_objective'
                             else 'full_answer') or '').strip() for part in parts):
            missing_answers.discard(qid)
    junior_type_count = 0
    profiles_all = snapshot['profiles']
    scanned_count = len(ids)
    for qid in ids:
        missing = []
        if qid not in tags_ready:
            missing.append('tags')
        state = states[qid]
        if not state['evidence_ready'] or not snapshot['point_counts'].get(qid):
            missing.append('evidence')
        if not state['criteria_ready']:
            missing.append('criteria')
        if qid in skill_capable and qid in skill_gaps:
            missing.append('skills')
        if qid not in snapshot.get('primary_types', {}):
            missing.append('types')
        version = profiles_all.get(qid, {}).get('evidence_version_id')
        pending_point_knowledge = any(
            field == 'knowledge' and pid and marker.get('evidence_version_id') == version
            and marker.get('scope', {}).get('graph_release_id') == snapshot.get('release')
            and marker.get('state') not in {'matched', 'no_match'} and (qid, version, pid) not in fine_points
            for (field, pid), marker in intake_marks.get(qid, {}).items())
        if pending_point_knowledge or not snapshot.get('knowledge_coverage_by_question', snapshot.get('knowledge_by_question', {})).get(qid):
            missing.append('knowledge_points')
        has_point_reserve = any(m.get('state') == 'no_match' and m.get('full_scope')
            and m.get('scope', {}).get('graph_release_id') == snapshot.get('release')
            for (field, _), m in intake_marks.get(qid, {}).items() if field in SIX_VOLUME_FIELDS)
        basic_ready = not set(missing) & {'tags', 'evidence', 'criteria'} and qid not in missing_answers
        completion[qid] = {
            'workflow': ('needs_attention' if not basic_ready or state.get('criteria_needs_review')
                         or missing else 'complete'),
            'basic': 'complete' if basic_ready else 'incomplete',
            'training': 'ready' if basic_ready and qid in training_ready else 'blocked' if not basic_ready else 'missing_target',
            'diagnostics': ('unavailable' if not state['evidence_ready'] else 'pending'
                            if qid in skill_capable and qid in snapshot['gap_points'] else 'linked' if snapshot['by_question'].get(qid)
                            else 'out_of_scope' if qid in snapshot['unlinked'] and qid not in skill_capable
                            else 'not_required'),
            'classification': 'pending' if set(missing) & {'types', 'knowledge_points', 'skills', 'attributes'} else 'matched',
        }
        if ((not missing and qid not in missing_answers and not has_point_reserve) or (kind == 'skills' and 'skills' not in missing)
                or (kind == 'analysis' and not set(missing) & {'tags', 'evidence', 'criteria'} and qid not in missing_answers)):
            continue
        pending[qid] = missing
    if pending:
        with _read_connection(db) as conn:
            pending_states = saved_analysis_states(
                conn, sorted(pending), load_profiles(db, sorted(pending), connection=conn, data_root=root))
        # Contracts and inputs are shared across the whole preview; batching
        # them per 64 questions would rebuild the taxonomy catalogue each time.
        with source_content_hash_reuse():
            governance = _governance_for(db)
            from question_bank.services.intake_classification import complete_candidates, scope_proof
            intake_catalogues = complete_candidates(governance) if any(intake_marks.values()) else {}
            intake_fingerprints = {field: scope_proof(field, candidates, release_id=snapshot.get('release'),
                taxonomy_revision=None)['candidate_fingerprint'] for field, candidates in intake_catalogues.items()}

            def _with_type_candidates(questions, junior: bool = False):
                # 清单只需题型候选；完整候选目录只在付费任务里构建。
                contexts = {question.question_id: (
                    replace(question.tagging_context, type_candidate_scope='junior') if junior
                    else question.tagging_context).to_dict() for question in questions}
                rows = governance.type_candidates(contexts)
                return [replace(question, taxonomy_contract={
                    'question_type_mode': bool(rows[question.question_id]),
                    'candidates': {'knowledge': rows[question.question_id]},
                    **({'type_candidate_scope': 'junior'} if junior else {})}) for question in questions]

            load_failures: dict[int, str] = {}
            inputs = {q.question_id: q for q in load_inputs_by_volume(
                db, root, pending, load_failures=load_failures, entrance_ids=entrance_ids)}
            type_questions = _with_type_candidates(
                [question for qid, question in inputs.items() if 'types' in pending[qid]])
            inputs.update({question.question_id: question for question in type_questions})
            # 与 knowledge_link_job 相同的来源核对：保存的判定点不再对应
            # 当前题面时，补知识细项没有可用输入，需先重新分析。
            knowledge_pending = [
                qid for qid, missing in pending.items()
                if 'knowledge_points' in missing and qid in inputs
            ]
            verified = load_profiles(
                db, knowledge_pending, data_root=root, verify_source=True,
                question_inputs={qid: inputs[qid] for qid in knowledge_pending},
            ) if knowledge_pending else {}
            # 本册题型无匹配结论仍有效的题，题型候选扩大到全初中再试一次：
            # 全初中也无匹配的结论进入新题型储备（type_pool）。
            junior_eligible = [
                qid for qid, missing in pending.items()
                if 'types' in missing and qid in inputs
                and inputs[qid].taxonomy_contract.get('question_type_mode') is True
                and any((marker := _status_marker(value, 'type_unclassified')) is not None
                        and marker.get('review_source') == 'model_result'
                        and str(marker.get('reason') or '').strip()
                        for value in type_reviews.get(qid, ()))]
            junior_reviews: dict[int, dict[str, Any]] = {}
            if junior_eligible:
                junior_inputs = {question.question_id: question for question in _with_type_candidates(
                    [inputs[qid] for qid in junior_eligible], junior=True)}
                for qid, question in junior_inputs.items():
                    if not junior_type_count:
                        junior_type_count = sum(
                            1 for row in question.taxonomy_contract.get('candidates', {}).get('knowledge', ())
                            if is_type_key(str(row.get('id') or '')))
                    for value in type_reviews.get(qid, ()):
                        review = _current_type_review(value, question)
                        if review is not None:
                            junior_reviews[qid] = review
                            break
            for qid, missing in pending.items():
                profile = profiles_all.get(qid, {})
                row = rows[qid]
                blocked = ''
                blocked_kind = ''
                if qid in load_failures:
                    blocked = str(_failure(qid, 'validation', reason_code=load_failures[qid])['message'])
                    blocked_kind = 'source'
                elif qid in missing_answers:
                    blocked = '缺少参考答案，请先核对原卷并补齐答案'
                    blocked_kind = 'source'
                elif qid not in inputs or not inputs[qid].has_required_images:
                    blocked = '题目内容或图片无法读取，请先检查原题'
                    blocked_kind = 'source'
                elif ('knowledge_points' in missing
                        and verified.get(qid, {}).get('reason') == 'part_assessment_source_changed'):
                    blocked = '题目内容已更新，判定点需按新题面重新分析；请对所在试卷使用“重新打标签”'
                    blocked_kind = 'source'
                elif not snapshot['release']:
                    blocked = '当前知识标准不可用'
                    blocked_kind = 'standard'
                elif any(part in missing for part in ('skills', 'knowledge_points')) and str(profile.get('evidence_version_id', '')) in teacher:
                    blocked = '教师已确认关联，请打开题目人工核对'
                    blocked_kind = 'review'
                if pending_states[qid]['workspace'].get('state') == 'rejected':
                    blocked = '训练判定已拒绝，请先核对题面或人工修正'
                    blocked_kind = 'review'
                type_pending = ''
                type_review = None
                if 'types' in missing and qid in inputs:
                    for value in type_reviews.get(qid, ()):
                        type_review = _current_type_review(value, inputs[qid])
                        if type_review is not None:
                            break
                # 中考题首轮候选已是全初中题型：有效结论直接按 junior 复核计，
                # 不走“到全初中题型里找”，也不重复送检同一候选范围。
                entrance_item = qid in entrance_ids
                if entrance_item and type_review is not None:
                    junior_reviews.setdefault(qid, type_review)
                type_scope = 'junior' if (
                    type_review is not None and qid not in junior_reviews
                    and not entrance_item) else 'volume'
                no_match: dict[str, str] = {}
                gap_points = skill_gaps.get(qid, [])
                gap_ids = {point['point_id'] for point in gap_points}
                skill_point_reasons: dict[str, str] = {}
                from question_bank.services.intake_classification import valid_marker
                large_field_marks = {key: marker for key, marker in intake_marks.get(qid, {}).items()
                    if key[0] in SIX_VOLUME_FIELDS}
                current_marks = {key: marker for key, marker in large_field_marks.items()
                    if valid_marker(marker, source_hash=inputs[qid].source_content_hash if qid in inputs else '',
                        evidence_version_id=str(profile.get('evidence_version_id') or '') if key[1] else None,
                        release_id=snapshot.get('release'),
                        candidate_fingerprint=intake_fingerprints.get(key[0]))
                    or (marker.get('state') in {'sending', 'unknown', 'save_failed'}
                        and qid in inputs and marker.get('source_hash') == inputs[qid].source_content_hash
                        and (not key[1] or marker.get('evidence_version_id') == profile.get('evidence_version_id')))}
                full_unmatched = {key: marker['reason'] for key, marker in current_marks.items()
                    if marker.get('state') == 'no_match' and marker.get('full_scope') and marker.get('reason')}
                full_unmatched = {(field, pid): reason for (field, pid), reason in full_unmatched.items()
                    if (field == 'types' and 'types' in missing)
                    or (field == 'skills' and pid in gap_ids)
                    or (field == 'knowledge' and (qid, profile.get('evidence_version_id'), pid) not in fine_points)}
                if not missing and not full_unmatched:
                    continue
                skill_point_reasons = {pid: reason for (field, pid), reason in full_unmatched.items()
                    if field == 'skills'}
                unexplained = [point for point in gap_points if point['point_id'] not in skill_point_reasons]
                if 'types' in missing and ('types', '') in full_unmatched:
                    no_match['types'] = 'AI 已核对全初中候选题型：' + full_unmatched[('types', '')]
                elif ('types' in missing and qid in junior_reviews
                        and junior_reviews[qid].get('release_id') == snapshot.get('release')
                        and not any(field == 'types' and marker.get('state') in {'sending', 'unknown', 'invalid', 'save_failed'}
                                    for (field, _), marker in current_marks.items())):
                    # Compatibility: an exact full-catalog type fingerprint is
                    # already a verifiable scope, unlike a bare legacy label.
                    no_match['types'] = 'AI 已核对全初中候选题型：' + junior_reviews[qid]['reason'].strip()
                if 'skills' in missing and gap_points and not unexplained:
                    no_match['skills'] = f'{len(gap_points)} 个判定点已核对六册，无合适关键步骤'
                knowledge_reasons = {pid: reason for (field, pid), reason in full_unmatched.items() if field == 'knowledge'}
                required_points = {point['evidence_point_id'] for part in verified.get(qid, profile).get('evidence', {}).get('parts', [])
                                   for point in part.get('evidence_points', [])
                                   if (qid, profile.get('evidence_version_id'), point['evidence_point_id']) not in fine_points}
                if 'knowledge_points' in missing and required_points and required_points <= set(knowledge_reasons):
                    no_match['knowledge_points'] = '已核对六册，无合适细项知识点'
                # First-round reasons cover only the candidates shown then. Keep the
                # six-volume work pending, while distinguishing it from missing answers.
                from question_bank.services.intake_classification import valid_no_match_reason
                initial_reasons = {
                    key: marker.get('initial_reason') or marker.get('reason')
                    for key, marker in large_field_marks.items()
                    if qid in inputs and valid_marker(marker, source_hash=inputs[qid].source_content_hash,
                        evidence_version_id=profile.get('evidence_version_id') if key[1] else None,
                        release_id=snapshot.get('release'))
                    and (marker.get('state') == 'initial_no_match' or marker.get('initial_reason'))
                    and valid_no_match_reason(marker.get('initial_reason') or marker.get('reason'))
                }
                pending_catalogs = {}
                if ('types' in missing and 'types' not in no_match
                        and (('types', '') in initial_reasons or type_review is not None)):
                    pending_catalogs['types'] = '主题型'
                if ('knowledge_points' in missing and required_points and 'knowledge_points' not in no_match
                        and all(pid in knowledge_reasons or ('knowledge', pid) in initial_reasons
                                for pid in required_points)):
                    pending_catalogs['knowledge_points'] = '细项知识点'
                if ('skills' in missing and unexplained
                        and all(('skills', point['point_id']) in initial_reasons for point in unexplained)):
                    pending_catalogs['skills'] = '关键步骤'
                legacy_unclassified = bool(
                    'types' in missing and 'types' not in no_match
                    and any(_status_marker(value, 'type_unclassified') is not None
                            for value in type_reviews.get(qid, ())))
                supplemental_receipt_pending = False
                if not blocked:
                    unavailable = [marker for (field, pid), marker in current_marks.items()
                        if marker.get('state') in {'sending', 'unknown', 'invalid', 'save_failed'}
                        and (field != 'skills' or pid in gap_ids)]
                    if unavailable:
                        supplemental_receipt_pending = True
                        blocked = '六册补打尚未可靠完成：' + '；'.join(str(m.get('reason') or m['state']) for m in unavailable)
                        blocked_kind = 'review'
                    if type_pending and missing == ['types']:
                        blocked = type_pending
                        blocked_kind = 'type_pending'
                    elif not blocked and missing and all(part in no_match for part in missing):
                        blocked = '；'.join(no_match[part] for part in missing)
                        blocked_kind = 'type_pool' if no_match.get('types') else 'no_match'
                item = {'id': qid, 'question_number': str(row['question_number']), 'paper_title': row['paper_title'],
                        'missing': missing, 'blocked_reason': blocked, 'blocked_kind': blocked_kind,
                        'type_pending_reason': type_pending, 'no_match': no_match,
                        'type_scope': type_scope,
                        'curriculum_volume_id': volumes.get(qid),
                        'evidence_version_id': profile.get('evidence_version_id'),
                        'skill_gap_points': skill_gaps.get(qid, []),
                        'skill_point_reasons': skill_point_reasons,
                        'knowledge_point_reasons': knowledge_reasons,
                        'attribute_no_match': {},
                        'classification_states': [{'field': field, 'point_id': pid, 'state': marker.get('state'),
                            'reason': marker.get('reason', '')} for (field, pid), marker in current_marks.items()],
                        'legacy_unclassified': legacy_unclassified and type_scope == 'volume',
                        'stem_preview': (_stem_preview(inputs[qid].tagging_context.question_text)
                                         if qid in inputs else '')}
                conclusion_parts = set(no_match)
                if blocked_kind == 'source':
                    completion[qid]['basic'] = 'source_review'
                    completion[qid]['training'] = 'blocked'
                if 'skills' in missing and 'skills' in conclusion_parts:
                    completion[qid]['diagnostics'] = 'unmatched'
                classification_missing = set(missing) & {'types', 'knowledge_points', 'skills', 'attributes'}
                if classification_missing and classification_missing <= conclusion_parts:
                    completion[qid]['classification'] = 'unmatched'
                if (completion[qid]['basic'] == 'complete' and not states[qid].get('criteria_needs_review')
                        and blocked_kind not in {'source', 'review', 'standard'}
                        and (missing or full_unmatched)
                        and set(missing) <= {part for part, reason in no_match.items() if reason.strip()}):
                    completion[qid]['workflow'] = 'awaiting_classification'
                unresolved = set(missing) - no_match.keys()
                if (pending_catalogs and unresolved == pending_catalogs.keys()
                        and completion[qid]['basic'] == 'complete' and not states[qid].get('criteria_needs_review')
                        and (not blocked or blocked_kind == 'type_pending' or supplemental_receipt_pending)):
                    item['supplemental_fields'] = list(pending_catalogs.values())
                item['completion'] = completion[qid]
                if completion[qid]['workflow'] == 'needs_attention':
                    if blocked_kind in {'source', 'review', 'standard'}:
                        attention = blocked
                    elif completion[qid]['basic'] != 'complete' or set(missing) & {'tags', 'evidence', 'criteria'}:
                        labels = {'tags': '标签', 'evidence': '解题证据', 'criteria': '判定点'}
                        attention = '基础分析未完成：缺' + '、'.join(labels[part] for part in missing if part in labels)
                    elif 'knowledge_points' in missing and 'knowledge_points' not in no_match:
                        attention = '缺细项知识点：AI 未给出'
                    elif unexplained:
                        attention = '第 ' + '、'.join(str(point['number']) for point in unexplained) + ' 步没有关联技能，也没有说明'
                    else:
                        attention = '缺主题型，也没有说明'
                    item['attention_reason'] = attention
                if qid in load_failures:
                    item['blocked_reason_code'] = load_failures[qid]
                # Internal revision has no question body and is never returned in job diagnostics.
                revision = [dict(row), heads.get(qid), profile.get('evidence_version_id'),
                            inputs[qid].source_content_hash if qid in inputs else '', snapshot['release'],
                            snapshot.get('primary_types', {}).get(qid), sorted(snapshot.get('knowledge_coverage_by_question', {}).get(qid, ())),
                            # 只取题型候选（来自知识标准），新增词条不改变修订号。
                            type_candidate_fingerprint(inputs[qid].taxonomy_contract) if qid in inputs else '',
                            type_reviews.get(qid, ())]
                item['revision'] = sha256(json.dumps(revision, sort_keys=True, default=str).encode()).hexdigest()
                items.append(item)
    return _preview(kind, items, scanned_count, key_step_volume_ids=sorted(key_step_volumes),
                    junior_type_candidate_count=junior_type_count, completion_by_question=completion)


def _preview(kind: str, items: list[dict[str, Any]], scanned_count: int, *,
             key_step_volume_ids=(), junior_type_candidate_count: int = 0,
             completion_by_question=None) -> dict[str, Any]:
    completion = completion_by_question or {}
    summary = {
        'question_count': len(completion),
        'complete_count': sum(row['workflow'] == 'complete' for row in completion.values()),
        'awaiting_classification_count': sum(row['workflow'] == 'awaiting_classification' for row in completion.values()),
        'needs_attention_count': sum(row['workflow'] == 'needs_attention' for row in completion.values()),
        'basic_complete_count': sum(row['basic'] == 'complete' for row in completion.values()),
        'training_ready_count': sum(row['training'] == 'ready' for row in completion.values()),
        'diagnostics_pending_count': sum(row['diagnostics'] in {'pending', 'unavailable'} for row in completion.values()),
        'diagnostics_unmatched_count': sum(row['diagnostics'] == 'unmatched' for row in completion.values()),
        'classification_matched_count': sum(row['classification'] == 'matched' for row in completion.values()),
        'classification_unmatched_count': sum(row['classification'] == 'unmatched' for row in completion.values()),
        'classification_pending_count': sum(row['classification'] == 'pending' for row in completion.values()),
    }
    digest = sha256(json.dumps([kind, items], sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    return {'kind': kind, 'fingerprint': digest,
            'scanned_count': scanned_count, 'question_count': len(items),
            'key_step_volume_ids': list(key_step_volume_ids),
            'repairable_count': sum(not item['blocked_reason'] for item in items),
            'counts': {part: sum(part in item['missing'] for item in items)
                       for part in ('tags', 'evidence', 'criteria', 'skills', 'types', 'knowledge_points', 'attributes')},
            'items': items, 'model_calls': 0,
            'request_plan': repair_request_plan(items),
            'completion_summary': summary, 'completion_by_question': completion,
            'junior_type_candidate_count': junior_type_candidate_count}


def link_request_bound(items, *, uncertain_ids=()) -> int:
    """B 请求按册别候选集分批发送，授权按各册别批数之和给出。"""
    groups = {}
    for item in items:
        key = (str(item.get('curriculum_volume_id') or ''), item['id'] in uncertain_ids)
        groups[key] = groups.get(key, 0) + 1
    return 2 * sum((count + 7) // 8 for count in groups.values())


def intake_link_plan(count: int, *, completion: bool = True, pending_count: int = 0) -> dict[str, int]:
    plan = {'question_count': count + pending_count, 'request_limit': 2 * ((count + 7) // 8 + (pending_count + 7) // 8)}
    if completion:
        plan.update(completion_version=1, classification_request_limit=count + pending_count)
    return plan


def missing_link_question_ids(items, *, failed_ids: set[int] | None = None) -> list[int]:
    """Select questions eligible for the B missing-links step."""
    failed = failed_ids or set()
    return [item['id'] for item in items if not item['blocked_reason']
            and any(part in item['missing'] and part not in item.get('no_match', {})
                    for part in ('skills', 'knowledge_points', 'types', 'attributes'))
            and not set(item['missing']) & {'tags', 'evidence', 'criteria'}
            and item['id'] not in failed]


def run_missing_link_requests(*, context: JobContext, question_bank_db_path: Path,
        data_root: Path, link_runner: Callable, link_gateway_factory: Callable,
        taxonomy_governance: Any, items, link_ids: list[int],
        authorization: dict[str, Any], source_materials=None) -> dict[str, Any]:
    """Send the B missing-links batches for the selected question ids."""
    link_bound = link_request_bound((item for item in items if item['id'] in link_ids),
        uncertain_ids=set(authorization.get('uncertain_question_ids') or ()))
    child = replace(context, payload={'question_ids': link_ids, 'mode': 'missing_links',
        'authorization': {**authorization,
            'request_limit': min(link_bound, int(authorization.get('request_limit', link_bound)))}})
    return link_runner(context=child, question_bank_db_path=question_bank_db_path,
            data_root=data_root, link_gateway=link_gateway_factory(),
            taxonomy_governance=taxonomy_governance,
            **({"source_materials": source_materials} if source_materials else {}))


def _repair_request_ids(items):
    eligible = [item for item in items if not item.get('blocked_reason')]
    analysis = {item['id'] for item in eligible if set(item['missing']) & {'tags', 'evidence', 'criteria'}}
    links = analysis | {item['id'] for item in eligible if any(
        part in item['missing'] and part not in item.get('no_match', {}) for part in ('skills', 'knowledge_points', 'types', 'attributes'))}
    return eligible, analysis, links


def _repair_link_groups(items) -> dict[str, int]:
    eligible, _, links = _repair_request_ids(items)
    groups = {}
    for item in eligible:
        if item['id'] in links:
            key = str(item.get('curriculum_volume_id') or '')
            groups[key] = groups.get(key, 0) + 1
    return groups


def repair_request_plan(items, *, completion: bool = True) -> dict[str, int]:
    items = list(items)
    eligible, analysis, links = _repair_request_ids(items)
    if not completion:
        analysis |= {item['id'] for item in eligible if 'types' in item['missing']
            and not item.get('type_pending_reason') and 'types' not in item.get('no_match', {})}
        links = analysis | {item['id'] for item in eligible if any(part in item['missing']
            and part not in item.get('no_match', {}) for part in ('skills', 'knowledge_points'))}
    a, b = len(analysis), len(links)
    link_requests = link_request_bound(item for item in eligible if item['id'] in links)
    plan = {'analysis_questions': a, 'link_questions': b, 'analysis_requests': a, 'repair_requests': a,
            'link_requests': link_requests, 'request_limit': 2 * a + link_requests}
    if completion:
        plan.update(classification_requests=b, request_limit=plan['request_limit'] + b)
    return plan


def run_question_bank_repair_job(*, context: JobContext, question_bank_db_path: Path,
        data_root: Path, tagging_runner: Callable, link_runner: Callable,
        ai_service_factory: Callable, link_gateway_factory: Callable,
        taxonomy_governance: Any = None) -> dict[str, Any]:
    from .execution_locks import keyed_execution_locks
    with keyed_execution_locks(
            [f"question-bank-analysis:{Path(question_bank_db_path).resolve(strict=False)}"],
            cancel_check=context.raise_if_cancelled,
            on_wait=lambda: context.report(0.01, "等待题库分析", "其他题库分析完成后继续；本任务尚未发送模型请求。")):
        return _run_question_bank_repair_job(context=context, question_bank_db_path=question_bank_db_path,
            data_root=data_root, tagging_runner=tagging_runner, link_runner=link_runner,
            ai_service_factory=ai_service_factory, link_gateway_factory=link_gateway_factory,
            taxonomy_governance=taxonomy_governance)


def _run_question_bank_repair_job(*, context: JobContext, question_bank_db_path: Path,
        data_root: Path, tagging_runner: Callable, link_runner: Callable,
        ai_service_factory: Callable, link_gateway_factory: Callable,
        taxonomy_governance: Any = None) -> dict[str, Any]:
    payload = context.payload
    ids = payload.get('question_ids')
    if not isinstance(ids, list) or not ids:
        raise ValueError('补齐任务必须指定题目')
    service = QuestionBankReadService(question_bank_db_path, data_root=data_root)
    preview = repair_preview(service, payload['kind'], ids)
    expected = payload.get('revisions', {})
    candidates = [item for item in preview['items'] if not item['blocked_reason'] and
                  item['revision'] == expected.get(str(item['id']))]
    analysis_ids = [item['id'] for item in candidates if set(item['missing']) & {'tags', 'evidence', 'criteria'}]
    type_ids = []
    junior_ids = {item['id'] for item in candidates if item.get('type_scope') == 'junior'}
    type_candidates = [item['id'] for item in candidates if 'classification_requests' not in (payload.get('request_plan') or {})
                       and 'types' in item['missing']
                       and not item.get('type_pending_reason')
                       and 'types' not in item.get('no_match', {})]
    if type_candidates:
        questions = load_inputs_by_volume(question_bank_db_path, data_root, type_candidates)
        questions = _with_type_contracts(questions, question_bank_db_path, taxonomy_governance,
                                         junior_ids=junior_ids)
        type_ids = [question.question_id for question in questions if question.taxonomy_contract.get('question_type_mode') is True]
    analysis_ids = list(dict.fromkeys([*analysis_ids, *type_ids]))
    result: dict[str, Any] = {'requested_count': len(ids), 'analysis_count': len(analysis_ids),
                              'skill_count': 0, 'completed_count': 0, 'remaining': []}
    analysis_failures: dict[int, str] = {}
    analysis_result: dict[str, Any] = {}
    analysis_not_sent: set[int] = set()
    stop_category = ''

    def may_dispatch() -> bool:
        nonlocal stop_category
        if not stop_category and context.is_cancel_requested():
            stop_category = 'cancelled'
        return not stop_category

    if analysis_ids and may_dispatch():
        from question_bank.services.question_skill_index import load_skill_inventory
        with _read_connection(question_bank_db_path) as conn:
            volumes = analysis_volumes(conn, analysis_ids, load_skill_inventory(conn)['entrance_ids'])
        groups: dict[str, list[int]] = {}
        for qid in analysis_ids:
            groups.setdefault(volumes.get(qid) or '', []).append(qid)
        analysis_result = {'failures': [], 'notes': []}
        # 每个分析册别单独一次标签分析；各组题目互不重叠，按题记录的请求编号不冲突。
        grouped = sorted(groups.items())
        for group_index, (volume_id, group) in enumerate(grouped):
            members = set(group)
            child = replace(context, payload={'question_ids': group,
                'curriculum_volume_id': volume_id, 'repair_missing_only': True,
                'intake_completion': 'classification_requests' in (payload.get('request_plan') or {}),
                'repair_type_question_ids': [qid for qid in type_ids if qid in members],
                'junior_type_question_ids': sorted(junior_ids & members)})
            try:
                part = tagging_runner(context=child, question_bank_db_path=question_bank_db_path,
                    data_root=data_root, ai_service_factory=ai_service_factory,
                    taxonomy_governance=taxonomy_governance) or {}
            except JobCancellationRequested:
                part = {'stop_category': 'cancelled'}
            analysis_result['failures'].extend(part.get('failures', []))
            analysis_result['notes'].extend(part.get('notes', []))
            analysis_not_sent.update(part.get('not_sent_question_ids', ()))
            stop_category = str(part.get('stop_category') or next(
                (row['category'] for row in part.get('failures', [])
                 if row.get('category') in {'local_storage', 'response_archive', 'outcome_unknown'}), ''))
            if not may_dispatch():
                unsent = [qid for _, pending in grouped[group_index + 1:] for qid in pending]
                analysis_not_sent.update(unsent)
                analysis_result['failures'].extend({'question_id': qid, 'category': stop_category,
                    'message': '任务已停止，后续分析未发送'}
                    for qid in unsent)
                break
        for failure in analysis_result['failures']:
            question_id = int(failure['question_id'])
            reason = '；'.join(str(failure.get(key) or '').strip()
                              for key in ('message', 'detail') if failure.get(key))
            if reason:
                previous = analysis_failures.get(question_id, '')
                analysis_failures[question_id] = f'{previous}；{reason}' if previous else reason
    after = repair_preview(service, 'all',
                           [item['id'] for item in candidates]) if candidates else {'items': []}
    # B uses only usable A results and keeps all saved point content.
    link_ids = missing_link_question_ids(after['items'],
        failed_ids={int(qid) for qid in analysis_failures})
    result['skill_count'] = len(link_ids)
    link_failures: dict[int, str] = {}
    if link_ids:
        if may_dispatch():
            try:
                link_result = run_missing_link_requests(context=context,
                    question_bank_db_path=question_bank_db_path, data_root=data_root,
                    link_runner=link_runner, link_gateway_factory=link_gateway_factory,
                    taxonomy_governance=taxonomy_governance,
                    items=after['items'], link_ids=link_ids,
                    authorization={'request_limit': int((payload.get('request_plan') or {}).get(
                            'link_requests', link_request_bound(
                                item for item in after['items'] if item['id'] in link_ids))),
                        **({'confirmed': True, 'completion_version': 1,
                            'classification_request_limit': int(payload['request_plan']['classification_requests'])}
                           if 'classification_requests' in (payload.get('request_plan') or {}) else {})})
            except JobCancellationRequested:
                stop_category = 'cancelled'
        if stop_category:
            link_result = {'stop_category': stop_category, 'not_sent': link_ids,
                'not_sent_reasons': [{'question_id': qid, 'reason': '任务已停止，后续关联未发送'} for qid in link_ids]}
        for failure in (link_result or {}).get('receive_failures', []):
            if isinstance(failure, dict) and str(failure.get('reason') or '').strip():
                link_failures[int(failure['question_id'])] = str(failure['reason']).strip()
        for failure in (link_result or {}).get('not_sent_reasons', []):
            if isinstance(failure, dict) and str(failure.get('reason') or '').strip():
                link_failures[int(failure['question_id'])] = str(failure['reason']).strip()
        completion_result = (link_result or {}).get('classification_completion') or {}
        result['link_stop_category'] = str((link_result or {}).get('stop_category')
            or completion_result.get('stop_category') or '')
        result['link_not_sent'] = sorted(set((link_result or {}).get('not_sent') or [])
            | set(completion_result.get('not_sent') or []))
        for question_id in result['link_not_sent']:
            link_failures.setdefault(int(question_id),
                '本次尚未发送补关联或六册补打请求')
    final = repair_preview(service, 'all', ids)
    result['remaining'] = [{'id': item['id'], 'question_number': item['question_number'],
        'missing': item['missing'], 'reason': analysis_failures.get(item['id'])
        or link_failures.get(item['id']) or item['blocked_reason'] or item.get('attention_reason')
        or '；'.join(item.get('no_match', {}).values())
        or item.get('type_pending_reason') or
        ('题目已变化，请重新查看补齐清单' if item['id'] not in {i['id'] for i in candidates}
         else '本次未补齐，请打开题目核对；再次请求需要重新确认')}
        for item in final['items']]
    question_numbers = {int(item['id']): str(item['question_number'])
                        for item in [*preview['items'], *final['items']]}
    missing_ids = set(ids) - final['completion_by_question'].keys()
    result['remaining'].extend(
        {'id': qid, 'question_number': question_numbers.get(qid, str(qid)),
         'missing': [], 'reason': '题目已变化或无法读取，请重新查看补齐清单'}
        for qid in sorted(missing_ids)
    )
    result['notes'] = [
        {'id': int(note['question_id']),
         'question_number': question_numbers.get(int(note['question_id']), ''),
         'message': str(note['message'])}
        for note in (analysis_result or {}).get('notes', [])
        if isinstance(note, dict) and str(note.get('message') or '').strip()
    ]
    completion = final['completion_summary']
    result['completion_summary'] = completion
    result['completed_count'] = completion['complete_count']
    result['awaiting_classification_count'] = completion['awaiting_classification_count']
    # A requested question that disappeared while the job ran is still unresolved.
    result['needs_attention_count'] = len(ids) - result['completed_count'] - result['awaiting_classification_count']
    result['outcome'] = 'partial' if result['needs_attention_count'] else 'complete'
    result['stop_category'] = result.get('link_stop_category') or stop_category
    result['not_sent_question_ids'] = sorted(analysis_not_sent)
    detail = f"补齐 {result['completed_count']}/{len(ids)} 题"
    if context.is_cancel_requested():
        context.report(1.0, 'question_bank_repair', f"已停止发送。{detail}")
        raise JobCancellationRequested("题库补齐已取消", result=result)
    context.report(1.0, 'question_bank_repair', detail)
    return result
