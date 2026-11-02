"""新题型储备的整理与发布：请求载荷、返回校验、标准版本构建与勾选发布。"""
from __future__ import annotations

import json
import re
from collections import Counter
from hashlib import sha256
from pathlib import Path
from typing import Any, Mapping, Sequence

from question_bank.knowledge_graph_release.repository import load_active_release
from question_bank.question_types import is_type_key
from question_bank.services.chapter_type_service import _hash, _reading
from question_bank.solution_evidence.part_assessments import load_profiles, source_input_key
from question_bank.taxonomy.curriculum_catalog import (
    curriculum_volume_contract, load_curriculum_catalog,
)

POOL_QUESTION_LIMIT = 60
MAX_POOL_INPUT_CHARS = 180_000


class PoolTypeInvalid(Exception):
    pass


def load_pool_question_rows(db_path: Path, data_root: Path, question_ids: Sequence[int]) -> list[dict[str, Any]]:
    """读取待整理题的载荷正文与快照（只读，不写库）。"""
    from question_bank.services.question_revision import question_revision
    from question_bank.solution_evidence.knowledge_links import load_point_links
    from question_bank.taxonomy.curriculum_catalog import curriculum_knowledge_node
    rows: list[dict[str, Any]] = []
    with _reading(db_path) as conn:
        marks = ','.join('?' for _ in question_ids)
        found = {int(row['id']): dict(row) for row in conn.execute(
            f'SELECT * FROM questions WHERE is_deleted=0 AND id IN ({marks})', list(question_ids))}
        active_row = conn.execute("SELECT release_id FROM knowledge_graph_releases WHERE status='active'").fetchone()
        release_id = str(active_row[0]) if active_row else ''
        profiles = load_profiles(db_path, [int(row['id']) for row in found.values()],
                                 connection=conn, data_root=data_root, verify_source=True)
        linked = load_point_links(db_path, [str(p['evidence_version_id']) for p in profiles.values()],
                                  release_id, connection=conn) if release_id else {}
        reasons: dict[int, str] = {}
        for status_qid, value in conn.execute(
                "SELECT question_id, tag_value FROM question_tags "
                f"WHERE tag_type='tag_status' AND question_id IN ({marks}) ORDER BY id",
                list(question_ids)):
            try:
                marker = json.loads(str(value))
            except (json.JSONDecodeError, TypeError):
                continue
            if marker.get('status') == 'type_unclassified' and str(marker.get('reason') or '').strip():
                reasons[int(status_qid)] = str(marker['reason']).strip()
        for qid in sorted(question_ids):
            row = found.get(qid)
            if row is None:
                continue
            profile = profiles.get(qid, {})
            point_knowledge = {}
            for point_id, links in linked.get(str(profile.get('evidence_version_id') or ''), {}).items():
                point_knowledge[point_id] = [
                    {'stable_key': link.stable_key, 'role': link.role,
                     'name': node['label'], 'volume_id': node['volume_id']}
                    for link in links if link.resolution_status == 'resolved'
                    and (node := curriculum_knowledge_node(link.stable_key)) is not None
                    and node['level'] == 3]
            rows.append({'id': qid, 'question_ref': f'q{qid}',
                'question_text': str(row.get('question_text') or ''),
                'answer_text': str(row.get('answer_text') or ''),
                'solution_evidence': profile.get('evidence') or {},
                'point_knowledge': point_knowledge,
                'point_links': {pid: [{'stable_key': link.stable_key, 'role': link.role,
                    'resolved': link.resolution_status == 'resolved', 'source_kind': link.source_kind}
                    for link in links] for pid, links in linked.get(
                        str(profile.get('evidence_version_id') or ''), {}).items()},
                'no_match_reason': (f'AI 已核对全初中候选题型：{reasons[qid]}' if qid in reasons else ''),
                'question_revision': question_revision(conn, qid)})
    return rows


def pool_question_snapshot(db_path: Path, data_root: Path, question_ids: Sequence[int], *, connection=None) -> dict[int, dict[str, Any]]:
    """每题快照：修订号、正文哈希、判定版本与证据哈希，供发布前核对。"""
    from question_bank.services.question_revision import question_revision
    snapshot: dict[int, dict[str, Any]] = {}
    with _reading(db_path, external_connection=connection) as conn:
        profiles = load_profiles(db_path, [int(q) for q in question_ids],
                                 connection=conn, data_root=data_root, verify_source=True)
        for qid in question_ids:
            row = conn.execute('SELECT * FROM questions WHERE id=? AND is_deleted=0', (qid,)).fetchone()
            if row is None:
                continue
            profile = profiles.get(qid, {})
            snapshot[qid] = {
                'revision': question_revision(conn, qid),
                'source_hash': source_input_key(dict(row)),
                'evidence_version_id': str(profile.get('evidence_version_id') or ''),
                'evidence_hash': _hash(profile.get('evidence') or {}),
                'available': bool(profile.get('available')),
            }
    return snapshot


def pool_model_payload(base, rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    existing = [{'stable_key': node['stable_key'], 'display_name': node['display_name']}
                for node in base.payload['core_nodes']
                if is_type_key(str(node.get('stable_key') or '')) and node.get('status') == 'active']
    sections = []
    for volume in load_curriculum_catalog()['volumes']:
        contract = curriculum_volume_contract(volume['id'])
        for section in contract['sections']:
            sections.append({'section_id': str(section['knowledge_id']),
                             'name': str(section['name']),
                             'chapter': str(section.get('chapter_name') or ''),
                             'volume': str(volume['label'])})
    payload = {'task': 'organize_pool_question_types',
               'existing_types': existing, 'sections': sections,
               'questions': [{'question_ref': row['question_ref'],
                              'question_text': row['question_text'],
                              'answer_text': row['answer_text'],
                              'solution_evidence': row['solution_evidence'],
                              'point_knowledge': row['point_knowledge'],
                              'no_match_reason': str(row.get('no_match_reason') or '')}
                             for row in rows]}
    if len(json.dumps(payload, ensure_ascii=False)) > MAX_POOL_INPUT_CHARS:
        raise PoolTypeInvalid('本次整理资料超过单次请求容量，未发送也不追加请求')
    return payload


def _normalized_name(value: object) -> str:
    return re.sub(r'\s+', '', str(value or '')).rsplit('题型·', 1)[-1]


def validate_pool_result(response: object, payload: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(response, Mapping) or set(response) != {'types', 'assignments'}:
        raise PoolTypeInvalid('新题型返回字段不完整')
    raw_types, assignments = response['types'], response['assignments']
    if not isinstance(raw_types, list) or not isinstance(assignments, list):
        raise PoolTypeInvalid('新题型清单与归类必须为数组')
    wanted = {row['question_ref'] for row in payload['questions']}
    sections = {row['section_id'] for row in payload['sections']}
    ids = {row['stable_key'] for row in payload['existing_types']}
    names = {_normalized_name(row['display_name']) for row in payload['existing_types']}
    types = []
    for row in raw_types:
        if not isinstance(row, Mapping) or set(row) != {'type_id', 'name', 'definition',
                'include_scope', 'exclude_scope', 'section_id', 'anchors'}:
            raise PoolTypeInvalid('新题型缺少定义或边界')
        strings = {key: str(row[key]).strip() for key in
                   ('type_id', 'name', 'definition', 'include_scope', 'exclude_scope', 'section_id')}
        if any(not isinstance(row[key], str) for key in strings) or any(not value for value in strings.values()):
            raise PoolTypeInvalid('新题型文字或标识为空')
        if not re.fullmatch(r'new_[a-z0-9_]{1,60}', strings['type_id']) or strings['type_id'] in ids:
            raise PoolTypeInvalid('新题型标识重复或非法')
        if strings['section_id'] not in sections:
            raise PoolTypeInvalid('新题型小节不在给定小节中')
        name = re.sub(r'\s+', '', strings['name'])
        if name in names:
            raise PoolTypeInvalid('新题型与已有题型重名，保留原有标准')
        anchors = row['anchors']
        if (not isinstance(anchors, list) or not 1 <= len(anchors) <= 2
                or len(set(anchors)) != len(anchors)
                or any(value not in wanted for value in anchors)):
            raise PoolTypeInvalid('新题型代表题不属于本次资料')
        types.append({**strings, 'anchors': list(anchors)})
        names.add(name)
        ids.add(strings['type_id'])
    counts: Counter[str] = Counter()
    primary_for: dict[str, str] = {}
    seen: set[str] = set()
    cleaned = []
    for row in assignments:
        if not isinstance(row, Mapping) or set(row) != {'question_ref', 'primary_type_id'}:
            raise PoolTypeInvalid('归类字段不完整')
        ref, primary = row['question_ref'], row['primary_type_id']
        if ref not in wanted or ref in seen or primary not in ids:
            raise PoolTypeInvalid('归类题目重复、遗漏或主题型未定义')
        seen.add(ref)
        counts[primary] += 1
        primary_for[ref] = primary
        cleaned.append(dict(row))
    for row in types:
        if counts[row['type_id']] < 3 or any(primary_for.get(ref) != row['type_id'] for ref in row['anchors']):
            raise PoolTypeInvalid('新题型少于 3 道主题型题目或代表题与归类不一致')
    return {'types': types, 'assignments': cleaned}


POOL_TYPE_PROMPT = (
    '按整题核心任务提出新题型，不以知识点组合定义题型。只使用给定题目资料。'
    '新题型不得与 existing_types 的名称或含义重复；section_id 只能照抄给定小节，'
    '选题目内容所属的册与小节。每个新类型至少有 3 道主题型题目，'
    'anchors 选 1 到 2 个归入该类型的 question_ref。'
    '只把明确符合的题写入 assignments，拿不准的题不写、留在储备；不返回次题型。'
    '新增类型提供简体中文 name、definition、include_scope、exclude_scope。拿不准的边界不能猜造。'
    '只返回 types 与 assignments 两个数组，不返回学生信息或额外说明。'
)


def pool_type_response_format() -> dict[str, Any]:
    text = {'type': 'string'}

    def object_schema(properties):
        return {'type': 'object', 'additionalProperties': False,
                'properties': properties, 'required': list(properties)}

    type_schema = object_schema({key: text for key in
        ('type_id', 'name', 'definition', 'include_scope', 'exclude_scope', 'section_id')})
    type_schema['properties']['anchors'] = {'type': 'array', 'items': text, 'minItems': 1, 'maxItems': 2}
    type_schema['required'].append('anchors')
    assignment = object_schema({'question_ref': text, 'primary_type_id': text})
    return {'type': 'json_schema', 'name': 'pool_question_types_v1', 'strict': True,
            'schema': object_schema({'types': {'type': 'array', 'items': type_schema},
                                     'assignments': {'type': 'array', 'items': assignment}})}


def build_pool_release(base, types: Sequence[Mapping[str, Any]], *,
                       taxonomy_revision: int, release_id: str) -> tuple[Any, dict, dict[str, str]]:
    """为勾选的新题型构建候选标准版本（只增题型节点，不动其他内容）。"""
    from question_bank.knowledge_graph_release.contracts import KnowledgeGraphRelease, compute_content_hash
    from question_bank.knowledge_graph_release.validation import validate_release
    from question_bank.knowledge_graph_release.loader import load_taxonomy_catalog_for_release
    from question_bank.taxonomy.attribute_definitions import enrich_attribute_definitions
    from question_bank.services.chapter_type_service import _build_type_release
    vocabulary = enrich_attribute_definitions(load_taxonomy_catalog_for_release(base))
    keys = {str(node['stable_key']) for node in base.payload['core_nodes']}
    new_types = []
    for row in types:
        section = str(row['section_id'])
        number = next((value for value in range(1, 100) if f'{section}_t{value:02d}' not in keys), None)
        if number is None:
            raise PoolTypeInvalid('小节题型数量已满，保留原活动版')
        stable_key = f'{section}_t{number:02d}'
        keys.add(stable_key)
        new_types.append({'type_id': row['type_id'], 'stable_key': stable_key,
            'section_key': section, 'name': row['name'], 'definition': row['definition'],
            'include': row['include_scope'], 'exclude': row['exclude_scope'],
            'anchors': [], 'source_leaves': '新题型储备整理',
            'rationale': f"锚题 { '；'.join(row['anchors']) }。教师勾选后发布。"})
    payload, catalog, key_map = _build_type_release(
        base.payload, vocabulary, new_types, release_id=release_id,
        taxonomy_revision=taxonomy_revision, source_id=f'pool-type-organize:{release_id}',
        source_locator=f'question-bank-pool-types:{release_id}')
    payload['taxonomy_catalog'] = catalog
    payload['content_hash'] = compute_content_hash(payload)
    candidate = KnowledgeGraphRelease.from_mapping(payload)
    validate_release(candidate, catalog).raise_for_errors()
    return candidate, catalog, key_map


def publish_pool_types(*, db_path: Path, data_root: Path, base_release_id: str,
                       selected: Sequence[Mapping[str, Any]], assignments: Mapping[str, str],
                       snapshots: Mapping[int, Mapping[str, Any]], ref_to_qid: Mapping[str, int],
                       on_candidate=None) -> dict[str, Any]:
    """事务内核对→构建→发布勾选的新题型。assignments 为 question_ref→type_id。"""
    from question_bank.current_knowledge import CurrentKnowledgeResolver
    from question_bank.database.schema import connect
    from question_bank.knowledge_graph_release.repository import stage_release, activate_release
    from question_bank.services.question_revision import question_revision
    from question_bank.services.question_write_service import (
        refresh_derived_ownership_tags_many, sync_question_type_labels)
    from question_bank.solution_evidence.knowledge_links import (
        inherit_release_links_many, refresh_question_scope_summary_many)
    from question_bank.atomic_files import write_json_atomic
    assigned: list[int] = []
    excluded: list[dict[str, Any]] = []
    dropped_types: list[dict[str, Any]] = []
    with connect(db_path, data_root=data_root) as conn:
        conn.execute('BEGIN IMMEDIATE')
        active = conn.execute("SELECT release_id FROM knowledge_graph_releases WHERE status='active'").fetchone()
        if active is None or str(active[0]) != base_release_id:
            raise PoolTypeInvalid('知识标准已变化，请重新整理')
        base = load_active_release(db_path)
        if base is None or base.release_id != base_release_id:
            raise PoolTypeInvalid('知识标准已变化，请重新整理')
        kept: dict[str, str] = {}
        kept_types: list[Mapping[str, Any]] = []
        for type_row in selected:
            valid: list[str] = []
            for ref, type_id in assignments.items():
                if type_id != type_row['type_id']:
                    continue
                qid = ref_to_qid[ref]
                saved = snapshots.get(qid)
                row = conn.execute('SELECT * FROM questions WHERE id=? AND is_deleted=0', (qid,)).fetchone()
                if row is None or saved is None:
                    excluded.append({'id': qid, 'reason': '题目已删除'})
                    continue
                profile = load_profiles(db_path, [qid], connection=conn, data_root=data_root).get(qid, {})
                has_type = any(is_type_key(str(tag[0])) for tag in conn.execute(
                    "SELECT tag_value FROM question_tags WHERE question_id=? AND tag_type='knowledge_point'",
                    (qid,)))
                if has_type:
                    excluded.append({'id': qid, 'reason': '已有主题型'})
                elif (question_revision(conn, qid) != saved['revision']
                        or source_input_key(dict(row)) != saved['source_hash']
                        or str(profile.get('evidence_version_id') or '') != saved['evidence_version_id']
                        or _hash(profile.get('evidence') or {}) != saved['evidence_hash']):
                    excluded.append({'id': qid, 'reason': '题目或判定资料已变化'})
                else:
                    valid.append(ref)
            if len(valid) < 3:
                dropped_types.append({'type_id': type_row['type_id'], 'name': type_row['name'],
                                      'reason': '可归类题目不足 3 道'})
                continue
            kept_types.append(type_row)
            for ref in valid:
                kept[ref] = type_row['type_id']
        if not kept:
            raise PoolTypeInvalid('勾选的题型均无可归类题目，未发布：'
                                  + '；'.join(row['reason'] for row in dropped_types))
        revision = max(13, int(conn.execute(
            'SELECT COALESCE(MAX(taxonomy_revision),0) FROM knowledge_graph_releases').fetchone()[0]) + 1)
        release_id = 'kgr_pool_types_' + sha256(
            json.dumps(sorted(kept.items()), ensure_ascii=False).encode()).hexdigest()[:16]
        candidate, catalog, key_map = build_pool_release(
            base, kept_types, taxonomy_revision=revision, release_id=release_id)
        published = [{'type_id': row['type_id'], 'name': row['name'],
                      'stable_key': key_map[row['type_id']],
                      'section_label': str(row.get('section_label') or ''),
                      'question_count': sum(1 for ref, tid in kept.items() if tid == row['type_id'])}
                     for row in kept_types]
        kept_keys = {ref: key_map[tid] for ref, tid in kept.items()}
        directory = Path(data_root) / 'question_bank' / 'knowledge_releases' / candidate.release_id
        from backend.files.data_transfer_service import ensure_controlled_path
        ensure_controlled_path(directory, Path(data_root) / 'question_bank')
        directory.mkdir(parents=True, exist_ok=True)
        write_json_atomic(directory / 'release.json', candidate.to_dict())
        write_json_atomic(directory / 'taxonomy.json', dict(catalog))
        stage_release(db_path, candidate, actor_ref='pool-new-types',
                      source_reference=candidate.release_id, taxonomy_catalog=catalog,
                      external_connection=conn)
        if on_candidate is not None:
            on_candidate(candidate.release_id, kept_keys, published,
                         list(excluded), list(dropped_types))
        activate_release(db_path, candidate.release_id, expected_active_release_id=base_release_id,
                         actor_ref='pool-new-types', reason='新题型储备整理，教师勾选发布。',
                         external_connection=conn)
        resolver = CurrentKnowledgeResolver(candidate, catalog)
        versions = conn.execute(
            "SELECT v.question_id,v.evidence_version_id FROM question_solution_evidence_versions v "
            "JOIN questions q ON q.id=v.question_id WHERE q.is_deleted=0 "
            "AND v.status IN ('approved','proposed')").fetchall()
        inherit_release_links_many(conn, db_path=db_path,
            versions=[(int(row[0]), str(row[1])) for row in versions],
            graph_release_id=candidate.release_id)
        for ref, stable_key in kept_keys.items():
            qid = ref_to_qid[ref]
            sync_question_type_labels(conn, qid, stable_key, [], resolver,
                                      source='taxonomy', data_root=data_root,
                                      allow_cross_volume=True)
            assigned.append(qid)
        refresh_qids = {int(row[0]) for row in versions}
        refresh_question_scope_summary_many(conn, refresh_qids, db_path=db_path, data_root=data_root)
        refresh_derived_ownership_tags_many(conn, refresh_qids, data_root=data_root)
        if conn.execute('PRAGMA foreign_key_check').fetchone() is not None:
            raise PoolTypeInvalid('发布引用校验失败，事务已回退')
    return {'release_id': candidate.release_id, 'published': published,
            'assigned': assigned, 'excluded': excluded, 'dropped_types': dropped_types}


def apply_existing_type_assignments(*, db_path, data_root, base, assignments, snapshots) -> int:
    """Existing terms may be selected by AI; this never creates vocabulary."""
    if not assignments:
        return 0
    from question_bank.current_knowledge import CurrentKnowledgeResolver
    from question_bank.database.schema import connect
    from question_bank.services.question_write_service import sync_question_type_labels
    ids = [int(a['question_ref'][1:]) for a in assignments]
    current = pool_question_snapshot(db_path, data_root, ids)
    from question_bank.knowledge_graph_release.loader import load_taxonomy_catalog_for_release
    resolver = CurrentKnowledgeResolver(base, load_taxonomy_catalog_for_release(base))
    matched = 0
    with connect(db_path, data_root=data_root) as conn:
        conn.execute('BEGIN IMMEDIATE')
        active = conn.execute("SELECT release_id FROM knowledge_graph_releases WHERE status='active'").fetchone()
        if not active or str(active[0]) != base.release_id:
            raise PoolTypeInvalid('知识标准已变化，未应用已有题型匹配')
        for a in assignments:
            qid = int(a['question_ref'][1:])
            saved = snapshots.get(str(qid), snapshots.get(qid))
            if current.get(qid) != saved:
                continue
            if any(is_type_key(str(r[0])) for r in conn.execute(
                    "SELECT tag_value FROM question_tags WHERE question_id=? AND tag_type='knowledge_point'", (qid,))):
                continue
            sync_question_type_labels(conn, qid, a['primary_type_id'], a.get('secondary_type_ids', []),
                resolver, source='taxonomy', data_root=data_root, allow_cross_volume=True)
            matched += 1
    return matched
