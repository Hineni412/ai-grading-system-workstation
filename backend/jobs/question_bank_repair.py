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

from .manager import JobContext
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


def _with_type_contracts(questions, db_path: Path, governance=None,
                         junior_ids: set[int] | None = None):
    governance = governance or TaxonomyGovernance(
        state_path=get_taxonomy_governance().state_path, knowledge_graph_db_path=db_path)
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
    try:
        from question_bank.services.ai_tagging_service import AITaggingService
        service = AITaggingService(taxonomy_governance=get_taxonomy_governance())
    except Exception:
        return None
    if getattr(service, 'llm_client', None) is None and not getattr(service, 'api_key', ''):
        return None
    return str(getattr(service, 'model', '') or '').strip() or None


def repair_preview(service: QuestionBankReadService, kind: str,
                   question_ids: list[int] | None = None) -> dict[str, Any]:
    """全部试卷的补齐清单：指定题目时现场核对，否则读取已保存的逐题结论。"""
    if kind not in {'skills', 'analysis', 'all'}:
        raise ValueError('请选择有效的补齐范围')
    if question_ids is not None:
        preview = _compute_repair_preview(service, kind, question_ids)
    else:
        preview = _preview_kind(stored_repair_preview(service), kind)
    preview['model_name'] = _repair_model_name()
    return preview


# 逐题补齐结论存在 cache/question_projection.db：题目版本或所属试卷资料变化
# 只重算该题；知识标准或本规则变化时全部重算。词表修订号变化只影响
# “AI 已核对，没有合适条目”的知识点与关键步骤结论，只重算带这类结论的题；
# 打标签写入词表状态文件但修订号不变时不重算。付费前仍由任务现场核对。
REPAIR_ROW_RULES = 2
_REPAIR_SCHEMA = """
DROP TABLE IF EXISTS repair_row_state;
CREATE TABLE IF NOT EXISTS question_repair_row (
    question_id INTEGER PRIMARY KEY,
    version TEXT NOT NULL,
    item TEXT
);
CREATE TABLE IF NOT EXISTS repair_rows_state (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    basis TEXT NOT NULL,
    taxonomy_token TEXT NOT NULL,
    taxonomy_revision INTEGER
);
"""
_REPAIR_ROW_LOCK = threading.Lock()


def _repair_basis(conn) -> str:
    from question_bank.services.question_projection import _identity
    return sha256(json.dumps([REPAIR_ROW_RULES, _identity(conn)],
                             default=str, ensure_ascii=False).encode()).hexdigest()


def _taxonomy_revision_now() -> int | None:
    try:
        return int(get_taxonomy_governance().snapshot()['revision'])
    except Exception:
        return None


def _has_link_no_match(item_text: str) -> bool:
    no_match = json.loads(item_text).get('no_match') or {}
    return 'knowledge_points' in no_match or 'skills' in no_match


def _repair_row_tokens(conn) -> dict[int, str]:
    """每题的重算标记：题目版本 + 决定分析册别与中考身份的试卷资料。"""
    from question_bank.services.question_skill_index import load_skill_inventory
    inventory = load_skill_inventory(conn)
    entrance = inventory['entrance_ids']
    tokens = {}
    for qid, version, *paper in conn.execute(
            "SELECT q.id, COALESCE(v.version, 0), p.grade, p.semester, p.textbook_version, "
            "p.exam_type, p.title FROM questions q JOIN papers p ON p.id=q.paper_id "
            "LEFT JOIN question_versions v ON v.question_id=q.id"):
        if int(qid) in inventory['questions']:
            paper_key = sha256(json.dumps([*paper, int(qid) in entrance], default=str,
                                          ensure_ascii=False).encode()).hexdigest()[:16]
            tokens[int(qid)] = f'{int(version)}:{paper_key}'
    return tokens


def refresh_repair_rows(service: QuestionBankReadService) -> Path:
    """Bring the stored per-question repair rows up to date; return the store path."""
    from question_bank.services.question_projection import projection_path
    db = service.db_path
    path = projection_path(db, service.data_root)
    with _REPAIR_ROW_LOCK:
        with _read_connection(db) as conn:
            basis = _repair_basis(conn)
            versions = _repair_row_tokens(conn)
        token = json.dumps(_taxonomy_generation_token(), default=str)
        path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(path)) as store:
            store.execute("PRAGMA journal_mode=WAL")
            store.executescript(_REPAIR_SCHEMA)
            state = store.execute(
                "SELECT basis, taxonomy_token, taxonomy_revision FROM repair_rows_state").fetchone()
            # 词表状态文件每次打标签都会改写；文件变了才读一次修订号。
            revision = state[2] if state is not None and state[1] == token else _taxonomy_revision_now()
            if state is not None and state[0] == basis:
                stored = dict(store.execute("SELECT question_id, version FROM question_repair_row"))
                if revision != state[2]:
                    for qid, text in store.execute(
                            "SELECT question_id, item FROM question_repair_row WHERE item IS NOT NULL"):
                        if _has_link_no_match(text):
                            stored.pop(int(qid), None)
            else:
                stored = {}
                with store:
                    store.execute("DELETE FROM question_repair_row")
                    store.execute("INSERT OR REPLACE INTO repair_rows_state VALUES (1, '', '', NULL)")
            changed = sorted(qid for qid, version in versions.items() if stored.get(qid) != version)
            removed = [qid for qid in stored if qid not in versions]
            if changed:
                items = {item['id']: item for item in
                         _compute_repair_preview(service, 'all', changed)['items']}
                with store:
                    store.executemany(
                        "INSERT OR REPLACE INTO question_repair_row VALUES (?,?,?)",
                        [(qid, versions[qid], json.dumps(items[qid], ensure_ascii=False)
                          if qid in items else None) for qid in changed])
            with store:
                store.executemany("DELETE FROM question_repair_row WHERE question_id=?",
                                  [(qid,) for qid in removed])
                store.execute("INSERT OR REPLACE INTO repair_rows_state VALUES (1, ?, ?, ?)",
                              (basis, token, revision))
    return path


def stored_repair_rows(service: QuestionBankReadService) -> dict[int, dict[str, Any]]:
    path = refresh_repair_rows(service)
    with closing(sqlite3.connect(path)) as store:
        return {int(qid): json.loads(text) for qid, text in store.execute(
            "SELECT question_id, item FROM question_repair_row WHERE item IS NOT NULL ORDER BY question_id")}


def stored_repair_preview(service: QuestionBankReadService) -> dict[str, Any]:
    from question_bank.services.question_projection import refresh_projection
    from question_bank.services.question_skill_index import volume_uses_key_steps
    from question_bank.taxonomy.curriculum_catalog import load_curriculum_catalog
    rows = stored_repair_rows(service)
    with _read_connection(service.db_path) as conn:
        projection = refresh_projection(service.db_path, service.data_root, conn)
        with closing(sqlite3.connect(projection)) as store:
            review_ids = [int(row[0]) for row in store.execute(
                "SELECT question_id FROM question_projection WHERE criteria_needs_review=1 ORDER BY question_id")]
        scanned = conn.execute(
            "SELECT COUNT(*) FROM questions q JOIN papers p ON p.id=q.paper_id "
            "WHERE q.is_deleted=0 AND COALESCE(p.import_status,'')<>'deleted'").fetchone()[0]
        review = []
        for start in range(0, len(review_ids), 500):
            batch = review_ids[start:start + 500]
            marks = ','.join('?' for _ in batch)
            review.extend({'id': int(row[0]), 'question_number': str(row[1]), 'paper_title': str(row[2] or '')}
                          for row in conn.execute(
                f"SELECT q.id,q.question_number,p.title FROM questions q JOIN papers p ON p.id=q.paper_id "
                f"WHERE q.id IN ({marks}) AND q.is_deleted=0 AND COALESCE(p.import_status,'')<>'deleted' "
                "ORDER BY q.id", batch))
        key_steps = [volume['id'] for volume in load_curriculum_catalog()['volumes']
                     if volume_uses_key_steps(conn, volume['id'])]
        type_count = sum(1 for (key,) in conn.execute(
            "SELECT n.stable_key FROM knowledge_graph_node_profiles n JOIN knowledge_graph_releases r "
            "ON r.release_id=n.release_id WHERE r.status='active' AND n.status='active'") if is_type_key(key))
    return {**_preview('all', list(rows.values()), int(scanned), key_step_volume_ids=key_steps,
                       junior_type_candidate_count=type_count),
            'criteria_review': review}


def _preview_kind(preview: dict[str, Any], kind: str) -> dict[str, Any]:
    if preview['kind'] == kind:
        return preview
    wanted = {'skills'} if kind == 'skills' else {'tags', 'evidence', 'criteria'}
    items = [item for item in preview['items'] if set(item['missing']) & wanted]
    return {**_preview(kind, items, preview['scanned_count'],
                       key_step_volume_ids=preview.get('key_step_volume_ids', []),
                       junior_type_candidate_count=preview.get('junior_type_candidate_count', 0)),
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
    db = service.db_path
    root = service.data_root or db.parent.parent
    with _read_connection(db) as conn:
        inventory = load_skill_inventory(conn)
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
        if kind == 'skills':
            scoped.intersection_update(snapshot['unlinked'])
            scoped.intersection_update(skill_capable)
        ids = sorted(scoped)
        states = analysis_states(conn, db, service.data_root, ids)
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
                "AND tag_type='tag_status' ORDER BY id", ids):
            type_reviews.setdefault(int(review[0]), []).append(str(review[1]))
        heads = {int(row['question_id']): dict(row) for row in conn.execute(
            f'SELECT * FROM training_criterion_heads WHERE question_id IN ({marks})', ids)}
    items = []
    pending: dict[int, list[str]] = {}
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
        if qid in skill_capable and qid in snapshot['unlinked']:
            missing.append('skills')
        if qid not in snapshot.get('primary_types', {}):
            missing.append('types')
        if not snapshot.get('knowledge_coverage_by_question', snapshot.get('knowledge_by_question', {})).get(qid):
            missing.append('knowledge_points')
        if not missing or (kind == 'skills' and 'skills' not in missing) or (kind == 'analysis' and not set(missing) & {'tags', 'evidence', 'criteria'}):
            continue
        pending[qid] = missing
    if pending:
        with _read_connection(db) as conn:
            pending_states = saved_analysis_states(
                conn, sorted(pending), load_profiles(db, sorted(pending), connection=conn, data_root=root))
        # Contracts and inputs are shared across the whole preview; batching
        # them per 64 questions would rebuild the taxonomy catalogue each time.
        with source_content_hash_reuse():
            governance = TaxonomyGovernance(
                state_path=get_taxonomy_governance().state_path,
                knowledge_graph_db_path=db)
            taxonomy_revision_state: dict[str, Any] = {}

            def _taxonomy_revision() -> int | None:
                # 只在确有 link_unmatched 记录候选时才读治理快照。
                if 'value' not in taxonomy_revision_state:
                    try:
                        taxonomy_revision_state['value'] = governance.snapshot()['revision']
                    except Exception:
                        taxonomy_revision_state['value'] = None
                return taxonomy_revision_state['value']

            def _link_no_match_text(values, part: str, evidence_version_id: str,
                                    release_id: str) -> str:
                record = next((marker for value in values
                               if (marker := _status_marker(value, 'link_unmatched')) is not None
                               and marker.get('part') == part
                               and str(marker.get('evidence_version_id') or '') == evidence_version_id
                               and str(marker.get('graph_release_id') or '') == release_id), None)
                if record is None:
                    return ''
                revision = _taxonomy_revision()
                if revision is None or record.get('taxonomy_revision') != revision:
                    return ''
                if record.get('review_source') == 'model_result':
                    return ('AI 已核对当前知识细项，没有合适条目' if part == 'knowledge_points'
                            else 'AI 已核对当前关键步骤，没有合适条目')
                if record.get('review_source') == 'no_candidates':
                    return ('当前知识细项表没有本题可用的候选' if part == 'knowledge_points'
                            else '当前关键步骤表没有本题可用的候选')
                return ''

            load_failures: dict[int, str] = {}
            inputs = {q.question_id: q for q in load_inputs_by_volume(
                db, root, pending, load_failures=load_failures, entrance_ids=entrance_ids)}
            type_questions = _with_type_contracts(
                [question for qid, question in inputs.items() if 'types' in pending[qid]],
                db, governance=governance)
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
                junior_inputs = {question.question_id: question for question in _with_type_contracts(
                    [inputs[qid] for qid in junior_eligible], db, governance=governance,
                    junior_ids=set(junior_eligible))}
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
                type_pending = '本章尚无候选题型，需在基础分析完成后按章整理题型' if 'types' in missing and qid in inputs and inputs[qid].taxonomy_contract.get('question_type_mode') is not True else ''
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
                if type_review is not None and type_scope == 'volume' and not entrance_item:
                    type_pending = '已核对当前候选，暂无合适题型；保留待归类，整理题型或调整候选范围后再匹配'
                no_match: dict[str, str] = {}
                if qid in junior_reviews:
                    no_match['types'] = f"AI 已核对全初中候选题型：{junior_reviews[qid]['reason'].strip()}"
                elif type_review is not None and type_scope == 'volume' and not entrance_item:
                    no_match['types'] = f"AI 已核对当前候选题型：{type_review['reason'].strip()}"
                elif type_pending:
                    no_match['types'] = type_pending
                for part in ('knowledge_points', 'skills'):
                    if part not in missing:
                        continue
                    text = _link_no_match_text(
                        type_reviews.get(qid, ()), part,
                        str(profile.get('evidence_version_id') or ''),
                        str(snapshot.get('release') or ''))
                    if text:
                        no_match[part] = text
                legacy_unclassified = bool(
                    'types' in missing and 'types' not in no_match
                    and any(_status_marker(value, 'type_unclassified') is not None
                            for value in type_reviews.get(qid, ())))
                if not blocked:
                    if type_pending and missing == ['types']:
                        blocked = type_pending
                        blocked_kind = 'type_pending'
                    elif all(part in no_match for part in missing):
                        blocked = '；'.join(no_match[part] for part in missing)
                        blocked_kind = 'type_pool' if qid in junior_reviews else 'no_match'
                item = {'id': qid, 'question_number': str(row['question_number']), 'paper_title': row['paper_title'],
                        'missing': missing, 'blocked_reason': blocked, 'blocked_kind': blocked_kind,
                        'type_pending_reason': type_pending, 'no_match': no_match,
                        'type_scope': type_scope,
                        'legacy_unclassified': legacy_unclassified and type_scope == 'volume',
                        'stem_preview': (_stem_preview(inputs[qid].tagging_context.question_text)
                                         if qid in inputs else '')}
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
                    junior_type_candidate_count=junior_type_count)


def _preview(kind: str, items: list[dict[str, Any]], scanned_count: int, *,
             key_step_volume_ids=(), junior_type_candidate_count: int = 0) -> dict[str, Any]:
    digest = sha256(json.dumps([kind, items], sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    return {'kind': kind, 'fingerprint': digest,
            'scanned_count': scanned_count, 'question_count': len(items),
            'key_step_volume_ids': list(key_step_volume_ids),
            'repairable_count': sum(not item['blocked_reason'] for item in items),
            'counts': {part: sum(part in item['missing'] for item in items)
                       for part in ('tags', 'evidence', 'criteria', 'skills', 'types', 'knowledge_points')},
            'items': items, 'model_calls': 0,
            'junior_type_candidate_count': junior_type_candidate_count}


def run_question_bank_repair_job(*, context: JobContext, question_bank_db_path: Path,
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
    type_candidates = [item['id'] for item in candidates if 'types' in item['missing']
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
    context.raise_if_cancelled()
    if analysis_ids:
        from question_bank.services.question_skill_index import load_skill_inventory
        with _read_connection(question_bank_db_path) as conn:
            volumes = analysis_volumes(conn, analysis_ids, load_skill_inventory(conn)['entrance_ids'])
        groups: dict[str, list[int]] = {}
        for qid in analysis_ids:
            groups.setdefault(volumes.get(qid) or '', []).append(qid)
        analysis_result = {'failures': [], 'notes': []}
        # 每个分析册别单独一次标签分析；各组题目互不重叠，按题记录的请求编号不冲突。
        for volume_id, group in sorted(groups.items()):
            members = set(group)
            child = replace(context, payload={'question_ids': group,
                'curriculum_volume_id': volume_id, 'repair_missing_only': True,
                'repair_type_question_ids': [qid for qid in type_ids if qid in members],
                'junior_type_question_ids': sorted(junior_ids & members)})
            part = tagging_runner(context=child, question_bank_db_path=question_bank_db_path,
                data_root=data_root, ai_service_factory=ai_service_factory,
                taxonomy_governance=taxonomy_governance) or {}
            analysis_result['failures'].extend(part.get('failures', []))
            analysis_result['notes'].extend(part.get('notes', []))
            context.raise_if_cancelled()
        for failure in analysis_result['failures']:
            question_id = int(failure['question_id'])
            reason = '；'.join(str(failure.get(key) or '').strip()
                              for key in ('message', 'detail') if failure.get(key))
            if reason:
                previous = analysis_failures.get(question_id, '')
                analysis_failures[question_id] = f'{previous}；{reason}' if previous else reason
    context.raise_if_cancelled()
    after = repair_preview(service, 'all',
                           [item['id'] for item in candidates]) if candidates else {'items': []}
    # A failed earlier stage never adds a second paid request to the same question.
    link_ids = [item['id'] for item in after['items'] if not item['blocked_reason']
                and 'skills' in item['missing'] and 'skills' not in item.get('no_match', {})
                and not set(item['missing']) & {'tags', 'evidence', 'criteria'}]
    knowledge_ids = [item['id'] for item in after['items'] if not item['blocked_reason']
                     and 'knowledge_points' in item['missing'] and 'knowledge_points' not in item.get('no_match', {})
                     and not set(item['missing']) & {'tags', 'evidence', 'criteria'}
                     and item['id'] not in analysis_ids and item['id'] not in link_ids]
    result['skill_count'] = len(link_ids)
    link_failures: dict[int, str] = {}
    if link_ids:
        child = replace(context, payload={'question_ids': link_ids, 'mode': 'missing_skills'})
        link_runner(context=child, question_bank_db_path=question_bank_db_path,
                    data_root=data_root, link_gateway=link_gateway_factory(),
                    taxonomy_governance=taxonomy_governance)
    if knowledge_ids:
        child = replace(context, payload={'question_ids': knowledge_ids, 'mode': 'missing_knowledge'})
        link_result = link_runner(context=child, question_bank_db_path=question_bank_db_path,
                    data_root=data_root, link_gateway=link_gateway_factory(),
                    taxonomy_governance=taxonomy_governance)
        for failure in (link_result or {}).get('receive_failures', []):
            if isinstance(failure, dict) and str(failure.get('reason') or '').strip():
                link_failures[int(failure['question_id'])] = str(failure['reason']).strip()
    context.raise_if_cancelled()
    final = repair_preview(service, 'all', ids)
    result['remaining'] = [{'id': item['id'], 'question_number': item['question_number'],
        'missing': item['missing'], 'reason': item['blocked_reason'] or analysis_failures.get(item['id'])
        or link_failures.get(item['id'])
        or '；'.join(item.get('no_match', {}).values())
        or item.get('type_pending_reason') or
        ('题目已变化，请重新查看补齐清单' if item['id'] not in {i['id'] for i in candidates}
         else '本次未补齐，请打开题目核对；再次请求需要重新确认')}
        for item in final['items']]
    question_numbers = {int(item['id']): str(item['question_number'])
                        for item in [*preview['items'], *final['items']]}
    result['notes'] = [
        {'id': int(note['question_id']),
         'question_number': question_numbers.get(int(note['question_id']), ''),
         'message': str(note['message'])}
        for note in (analysis_result or {}).get('notes', [])
        if isinstance(note, dict) and str(note.get('message') or '').strip()
    ]
    result['completed_count'] = len(ids) - len(final['items'])
    result['outcome'] = 'partial' if final['items'] else 'complete'
    context.report(1.0, 'question_bank_repair', f"补齐 {result['completed_count']}/{len(ids)} 题")
    return result
