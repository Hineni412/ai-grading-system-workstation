"""Publish confirmed classification groups through the existing KG/link transaction."""
from __future__ import annotations
import copy
import json
from hashlib import sha256
from pathlib import Path
from typing import Any, Mapping, Sequence

from question_bank.atomic_files import write_json_atomic
from question_bank.current_knowledge import CurrentKnowledgeResolver
from question_bank.database.schema import connect
from question_bank.knowledge_graph_release.contracts import KnowledgeGraphRelease, compute_content_hash, stable_record_hash
from question_bank.knowledge_graph_release.loader import load_taxonomy_catalog_for_release
from question_bank.knowledge_graph_release.repository import load_active_release, stage_release, activate_release
from question_bank.services.classification_reserve import ClassificationReserveInvalid
from question_bank.services.pool_type_service import pool_question_snapshot
from question_bank.question_types import is_type_key


def _candidate(base, field, groups, *, release_id, revision, automatic=False):
    payload = copy.deepcopy(base.payload)
    catalog = copy.deepcopy(load_taxonomy_catalog_for_release(base))
    nodes = {n['stable_key']: n for n in payload['core_nodes']}
    key_map = {}
    source = 'classification:' + release_id
    for group in groups:
        gid = group['id']
        if group['action'] == 'not_applicable':
            key_map[gid] = ''
            continue
        if group['action'] == 'existing':
            key = key_map[gid] = group['target_id']
            if automatic:
                term = next(t for t in catalog['terms'] if t['id'] == key)
                for target in (nodes[key], term):
                    target.setdefault('aliases', []).append(group['name'])
            continue
        suffix = sha256((release_id + ':' + gid).encode()).hexdigest()[:12]
        section = group['section_id']
        if field == 'types':
            number = 1
            while f'{section}_t{number:02d}' in nodes or f'{section}_t{number:02d}' in key_map.values():
                number += 1
            if number > 99:
                raise ClassificationReserveInvalid('本小节题型数量已满，保留提案')
            key = f'{section}_t{number:02d}'
        elif field == 'knowledge':
            key = section + '_c' + suffix
        elif field == 'skills':
            key = 'sk_' + section.removeprefix('kp_') + '_c' + suffix
        else:
            key = 'local_' + field + '_' + suffix
        key_map[gid] = key
        name = group['name']
        if field in {'types', 'knowledge', 'skills'}:
            if section not in nodes:
                raise ClassificationReserveInvalid('分类所属小节已不可用')
            prefix = {'types': '题型·', 'knowledge': '知识点·', 'skills': '技能·'}[field]
            name = nodes[section]['display_name'] + '｜' + prefix + name
            anchors = [section]
            node = {'stable_key': key, 'display_name': name, 'aliases': [],
                'node_kind': 'skill' if field == 'skills' else 'core', 'status': 'active',
                'definition': group['definition'], 'include_scope': group['include_scope'],
                'exclude_scope': group['exclude_scope'], 'curriculum_anchors': anchors,
                'observable_evidence': group['definition'], 'rationale': group['reason'],
                'evidence_source_ids': [source]}
            payload['core_nodes'].append(node)
            nodes[key] = node
            payload['fine_term_dispositions'].append({'fine_term_id': key, 'display_name': name,
                'disposition': 'direct_core', 'definition': group['definition'],
                'include_scope': group['include_scope'], 'exclude_scope': group['exclude_scope'],
                'curriculum_anchors': anchors, 'rationale': group['reason'], 'confidence': 0.9,
                'review_priority': 'normal', 'evidence_source_ids': [source]})
            payload['mappings'].append({'fine_term_id': key, 'stable_key': key,
                'mapping_role': 'primary', 'rationale': '分类词与同名节点一对一关联。'})
            payload['relations'].append({'relation_key': '', 'source_key': key, 'target_key': section,
                'relation_type': 'parent', 'basis_kind': 'empirical_evidence', 'strength': 'required',
                'rationale': group['reason'], 'evidence_source_ids': [source], 'source_locator': source})
        catalog['terms'].append({'id': key, 'name': name,
            'dimension': 'knowledge' if field in {'types', 'knowledge', 'skills'} else field,
            'aliases': [], 'status': 'approved', 'origin': source,
            'source_paths': [[group['section_label'], group['name']]] if section else [],
            'retrieval_hints': [group['name']], 'definition': group['definition'],
            'include_scope': group['include_scope'], 'exclude_scope': group['exclude_scope']})
    # A confirmed attribute grouping can teach an unambiguous spelling as an alias.
    # Chapter-scoped knowledge names keep their qualified IDs instead.
    if field not in {'types', 'knowledge', 'skills'}:
        owners = {}
        for group in groups:
            for alias in group.get('aliases', []):
                owners.setdefault(alias.casefold(), set()).add(key_map[group['id']])
        terms = {term['id']: term for term in catalog['terms']}
        taken = {str(value).casefold(): term['id'] for term in catalog['terms'] if term['dimension'] == field
            for value in (term['name'], *term.get('aliases', []))}
        for group in groups:
            key = key_map[group['id']]
            term = terms.get(key)
            if term is None:
                continue
            for alias in group.get('aliases', []):
                if (len(owners[alias.casefold()]) == 1 and taken.get(alias.casefold(), key) == key
                        and alias != term['name'] and alias not in term['aliases']):
                    term['aliases'].append(alias)
                    taken[alias.casefold()] = key
    catalog['revision'] = revision
    catalog['expected_approved_knowledge_count'] = sum(t['dimension'] == 'knowledge' and t['status'] == 'approved' for t in catalog['terms'])
    payload.update(release_id=release_id, taxonomy_revision=revision, predecessor_release_id=base.release_id)
    payload['sources'].append({'source_id': source, 'reference': source,
        'kind': 'intake_type' if automatic else 'teacher_classification_review',
        'title': '六册核对后的入库题型' if automatic else '教师确认的分类储备整理'})
    for r in payload['relations']:
        r['relation_key'] = stable_record_hash('release-relation', release_id, r['source_key'], r['target_key'], r['relation_type'])
    payload['taxonomy_catalog'] = catalog
    payload['content_hash'] = compute_content_hash(payload)
    candidate = KnowledgeGraphRelease.from_mapping(payload)
    from question_bank.knowledge_graph_release.validation import validate_release
    validate_release(candidate, catalog).raise_for_errors()
    return candidate, catalog, key_map


def _type_spelling(name):
    """Only fold equivalent wording. Retain numbers, signs and mathematical qualifiers."""
    import unicodedata
    # Preserve x² vs x₂ vs x2, A vs a, AB vs A、B and ratios like 1:2.
    word = unicodedata.normalize('NFC', name.split('题型·')[-1]).strip().rstrip('。')
    word = word.replace('，', ',').replace('：', ':')
    for variant, canonical in (('图像', '图象'), ('求解', '解'), ('利用', '用'), ('运用', '用'),
                               ('使用', '用'), ('的', ''), ('求取', '求'), ('计算', '求'),
                               ('判别', '判断'), ('判定', '判断'), ('作辅助线', '构造辅助线')):
        word = word.replace(variant, canonical)
    return word.removesuffix('问题').removesuffix('题')


def intake_descendant(conn, current, frozen):
    """Only an unbroken sequence of additive intake releases permits rebasing."""
    seen = set()
    while current != frozen:
        if current in seen or not current.startswith('kgr_intake_'):
            return False
        seen.add(current)
        row = conn.execute('SELECT predecessor_release_id FROM knowledge_graph_releases WHERE release_id=?',
                           (current,)).fetchone()
        if not row or not row[0] or row[0] == current:
            return False
        current = row[0]
    return True


def publish_intake_type(conn, db_path, data_root, proposal, *, job_id, frozen_keys, frozen_release, active):
    """Caller holds BEGIN IMMEDIATE until both publication and assignment succeed."""
    from question_bank.taxonomy.curriculum_catalog import load_curriculum_catalog
    from question_bank.solution_evidence.knowledge_links import (
        inherit_release_links_many, refresh_question_scope_summary_many)
    from question_bank.services.question_write_service import refresh_derived_ownership_tags_many
    if not conn.in_transaction or not isinstance(proposal, dict):
        return ''
    fields = ('name', 'section_id', 'definition', 'include_scope', 'exclude_scope')
    if any(not isinstance(proposal.get(k), str) or not proposal[k].strip()
           or len(proposal[k]) > (40 if k == 'name' else 240) for k in fields):
        return ''
    group = {k: proposal[k].strip() for k in fields}
    section, name = group['section_id'], group['name']
    spelling = _type_spelling(name)
    import re
    if (any(re.search(r'[\x00-\x1f]|第\s*[零一二三四五六七八九十百\d]+\s*题|本题|如图所示|'
                      r'小[明红华强丽]|(?:^|\s)Q\d+\b|\d{2,}(?:厘米|千米|米|元|人|秒|分钟|年)', value)
            for value in group.values())
            or any(len(value) < 4 or value in {'暂无定义', '暂无说明', '不适用此项'}
                   for value in (group['definition'], group['include_scope'], group['exclude_scope']))
            or group['include_scope'] == group['exclude_scope']):
        return ''
    sections = {s['knowledge_id']: s['display_name'] for v in load_curriculum_catalog()['volumes']
                for ch in v['chapters'] for s in ch['sections']}
    if (not spelling or section not in sections or '｜' in name or '题型·' in name
            or any(c in name for c in '\r\n') or len(spelling) < 2):
        return ''
    row = conn.execute("SELECT payload_json FROM knowledge_graph_releases WHERE release_id=? AND status='active'",
                       (active,)).fetchone()
    if not row:
        return ''
    from question_bank.stored_json import load_stored_json
    base = KnowledgeGraphRelease.from_mapping(load_stored_json(row[0]))
    nodes = {n['stable_key']: n for n in base.payload['core_nodes'] if n['status'] == 'active'}
    # The shipped graph is sparse. Require an active parent for the proposal
    # and every published type in the frozen request, even in sparse volumes.
    if section not in nodes:
        return ''
    # Verify coverage against the release on which the request was frozen.
    # Newer additive releases participate in deduplication below.
    published = {r[0] for r in conn.execute(
        "SELECT stable_key FROM knowledge_graph_node_profiles WHERE release_id=? AND status='active'",
        (frozen_release,)) if is_type_key(r[0])}
    if not published or frozen_keys != published:
        return ''
    matches = []
    for key, node in nodes.items():
        if not is_type_key(key):
            continue
        if not key.startswith(section + '_t'):
            continue
        names = [v.split('题型·')[-1] for v in [node['display_name'], *node.get('aliases', [])]]
        if name in names:
            return key
        if any(_type_spelling(v) == spelling for v in names):
            matches.append(key)
    if len(matches) > 1:
        return ''
    group.update(id='intake', action='existing' if matches else 'new',
                 target_id=matches[0] if matches else '', section_label=sections[section],
                 reason='已核对七上至九下教材目录及当前已发布的全部标准题型。')
    revision = max(13, conn.execute(
        'SELECT COALESCE(MAX(taxonomy_revision),0)+1 FROM knowledge_graph_releases').fetchone()[0])
    release_id = f'kgr_intake_{revision}'
    try:
        candidate, catalog, keys = _candidate(base, 'types', [group], release_id=release_id,
                                               revision=revision, automatic=True)
    except (ClassificationReserveInvalid, ValueError, StopIteration):
        return ''
    stage_release(db_path, candidate, actor_ref='intake', source_reference=str(job_id),
                  taxonomy_catalog=catalog, external_connection=conn)
    activate_release(db_path, release_id, expected_active_release_id=active, actor_ref='intake',
                     reason='六册题型核对', external_connection=conn)
    versions = conn.execute("SELECT v.question_id,v.evidence_version_id FROM question_solution_evidence_versions v "
        "JOIN questions q ON q.id=v.question_id WHERE q.is_deleted=0 AND v.status IN ('approved','proposed')").fetchall()
    inherit_release_links_many(conn, db_path=db_path, versions=[(r[0], r[1]) for r in versions],
                               graph_release_id=release_id)
    affected = {r[0] for r in versions}
    refresh_question_scope_summary_many(conn, affected, db_path=db_path, data_root=data_root)
    refresh_derived_ownership_tags_many(conn, affected, data_root=data_root)
    return keys['intake']



def publish_classifications(*, db_path: Path, data_root: Path, prepared: Mapping[str, Any],
        groups: Sequence[Mapping[str, Any]], source_job_id: int, on_candidate) -> dict[str, Any]:
    if groups and all(group['action'] == 'not_applicable' for group in groups):
        return _publish_skill_reviews(db_path, data_root, prepared, groups, source_job_id)
    from question_bank.services.question_write_service import sync_question_type_labels, refresh_derived_ownership_tags_many
    from question_bank.solution_evidence.knowledge_links import (load_point_links, inherit_release_links_many,
        replace_point_links, refresh_question_scope_summary_many, materialize_release_links)
    from question_bank.solution_evidence.link_storage import mark_non_teacher_links_as_job
    field = prepared['field']
    units = {item['id']: item for item in prepared['payload']['items']}
    ids = sorted({units[mid]['question_id'] for g in groups for mid in g['members']})
    base_id = prepared['base_release_id']
    excluded, kept_groups = [], []
    with connect(db_path, data_root=data_root) as conn:
        conn.execute('BEGIN IMMEDIATE')
        active = conn.execute("SELECT release_id FROM knowledge_graph_releases WHERE status='active'").fetchone()
        if active is None or str(active[0]) != base_id:
            raise ClassificationReserveInvalid('知识标准已变化，本次提案不能直接发布；未修改词表')
        # One check at the write boundary. Preserve any edit made since the paid input was frozen.
        current = pool_question_snapshot(db_path, data_root, ids, connection=conn)
        valid = {qid for qid in ids if current.get(qid) == prepared['question_snapshots'].get(str(qid), prepared['question_snapshots'].get(qid))}
        for qid in list(valid):
            version = current[qid]['evidence_version_id']
            if conn.execute("SELECT 1 FROM own_evidence_point_knowledge_links WHERE evidence_version_id=? AND source_kind='teacher' LIMIT 1", (version,)).fetchone():
                valid.remove(qid)
        excluded = [{'id': qid, 'reason': '题目、判定资料或教师确认的关联已变化'} for qid in ids if qid not in valid]
        for group in groups:
            members = [mid for mid in group['members'] if units[mid]['question_id'] in valid]
            qids = sorted({units[mid]['question_id'] for mid in members})
            if not members or (group['action'] == 'new' and len(qids) < 3):
                continue
            kept_groups.append({**group, 'members': members, 'question_ids': qids, 'question_count': len(qids),
                'aliases': sorted({str(units[mid].get('proposed_name') or '').strip() for mid in members} - {''})})
        if not kept_groups:
            raise ClassificationReserveInvalid('没有可发布分组；新增分类需至少 3 道未变化的题目')
        base = load_active_release(db_path)
        if base is None or base.release_id != base_id:
            raise ClassificationReserveInvalid('当前知识标准不可用')
        revision = max(13, int(conn.execute('SELECT COALESCE(MAX(taxonomy_revision),0) FROM knowledge_graph_releases').fetchone()[0]) + 1)
        release_id = f'kgr_classification_{int(source_job_id)}'
        candidate, catalog, key_map = _candidate(base, field, kept_groups, release_id=release_id, revision=revision)
        affected = sorted({qid for g in kept_groups for qid in g['question_ids']})
        summary = {'outcome': 'published', 'source_job_id': int(source_job_id), 'release_id': release_id,
            'field': field, 'published_count': sum(g['action'] == 'new' for g in kept_groups),
            'confirmed_count': len(kept_groups), 'assigned_count': len(affected), 'excluded': excluded,
            'published_groups': [{'id': g['id'], 'name': g['name'], 'stable_key': key_map[g['id']],
                'question_count': g['question_count']} for g in kept_groups], 'model_calls': 0}
        directory = Path(data_root) / 'question_bank' / 'knowledge_releases' / release_id
        from backend.files.data_transfer_service import ensure_controlled_path
        ensure_controlled_path(directory, Path(data_root) / 'question_bank')
        directory.mkdir(parents=True, exist_ok=True)
        write_json_atomic(directory / 'release.json', candidate.to_dict())
        write_json_atomic(directory / 'taxonomy.json', catalog)
        stage_release(db_path, candidate, actor_ref='classification-review', source_reference=str(source_job_id),
            taxonomy_catalog=catalog, external_connection=conn)
        on_candidate(release_id, summary)
        activate_release(db_path, release_id, expected_active_release_id=base_id, actor_ref='classification-review',
            reason='教师勾选确认分类提案。', external_connection=conn)
        resolver = CurrentKnowledgeResolver(candidate, catalog)
        versions = conn.execute("SELECT v.question_id,v.evidence_version_id FROM question_solution_evidence_versions v "
            "JOIN questions q ON q.id=v.question_id WHERE q.is_deleted=0 AND v.status IN ('approved','proposed')").fetchall()
        inherit_release_links_many(conn, db_path=db_path, versions=[(int(row[0]), str(row[1])) for row in versions], graph_release_id=release_id)
        written_points = {}
        for group in kept_groups:
            key = key_map[group['id']]
            for mid in group['members']:
                unit = units[mid]
                qid, pid = unit['question_id'], unit['point_id']
                if group['action'] == 'not_applicable':
                    from question_bank.solution_evidence.knowledge_links import review_skill_requirement
                    review_skill_requirement(conn, question_id=qid,
                        evidence_version_id=current[qid]['evidence_version_id'],
                        point_reasons={pid: group['reason']}, source_reference=f'classification:{source_job_id}')
                elif field == 'types':
                    has_type = any(is_type_key(str(r[0])) for r in conn.execute(
                        "SELECT tag_value FROM question_tags WHERE question_id=? AND tag_type='knowledge_point'", (qid,)))
                    if not has_type:
                        sync_question_type_labels(conn, qid, key, [], resolver, source='taxonomy', data_root=data_root, allow_cross_volume=True)
                elif pid:
                    version = current[qid]['evidence_version_id']
                    point_links = written_points.setdefault((qid, pid), [])
                    point_links.append({'term_id': key, 'stable_key': key, 'role': 'direct', 'weight': 1.0})
                else:
                    tag_type = 'knowledge_point' if field == 'knowledge' else field
                    conn.execute("INSERT INTO question_tags(question_id,tag_type,tag_value,source,model_name) "
                        "SELECT ?,?,?,'taxonomy','' WHERE NOT EXISTS(SELECT 1 FROM question_tags WHERE question_id=? AND tag_type=? AND tag_value=?)",
                        (qid, tag_type, key, qid, tag_type, key))
                marker = {'status': 'classification_applied', 'reserve_key': unit['reserve_key'],
                    'source_job_id': int(source_job_id), 'reserve_revision': str(unit.get('reserve_revision') or '')}
                conn.execute("INSERT INTO question_tags(question_id,tag_type,tag_value,source,model_name) VALUES(?,'tag_status',?,'taxonomy','')",
                    (qid, json.dumps(marker, ensure_ascii=False, sort_keys=True)))
        for (qid, pid), point_links in written_points.items():
            unit = next(u for u in units.values() if u['question_id'] == qid and u['point_id'] == pid)
            version = current[qid]['evidence_version_id']
            materialize_release_links(conn, version, release_id)
            # Adopt the preserved non-teacher rows into this point's effective job group.
            # Their roles/keys/weights stay intact; only the missing association is appended.
            mark_non_teacher_links_as_job(conn, version, release_id, pid)
            replace_point_links(conn, evidence_version_id=version, question_id=qid, graph_release_id=release_id,
                points=[{'part_id': unit['part_id'], 'evidence_point_id': pid, 'links': point_links}],
                source_reference=f'classification:{source_job_id}', replace=False, refresh_projections=False, data_root=data_root)
        all_affected = {int(row[0]) for row in versions} | set(affected)
        refresh_question_scope_summary_many(conn, all_affected, db_path=db_path, data_root=data_root)
        refresh_derived_ownership_tags_many(conn, all_affected, data_root=data_root)
        if conn.execute('PRAGMA foreign_key_check').fetchone() is not None:
            raise ClassificationReserveInvalid('分类发布引用校验失败，修改已回退')
    return summary


def _publish_skill_reviews(db_path, data_root, prepared, groups, source_job_id):
    """A point review changes no vocabulary, so it needs no standard release."""
    from question_bank.solution_evidence.knowledge_links import reviewed_skill_points, review_skill_requirement
    if prepared['field'] != 'skills':
        raise ClassificationReserveInvalid('只有关键步骤可以审定为无需独立技能')
    units = {unit['id']: unit for unit in prepared['payload']['items']}
    ids = sorted({units[mid]['question_id'] for group in groups for mid in group['members']})
    excluded, accepted = [], set()
    with connect(db_path, data_root=data_root) as conn:
        conn.execute('BEGIN IMMEDIATE')
        current = pool_question_snapshot(db_path, data_root, ids, connection=conn)
        reviews = reviewed_skill_points(conn, ids)
        for group in groups:
            for mid in group['members']:
                unit = units[mid]
                qid, pid = unit['question_id'], unit['point_id']
                before = prepared['question_snapshots'].get(str(qid), prepared['question_snapshots'].get(qid, {}))
                now = current.get(qid, {})
                already = (now.get('available') and now.get('evidence_version_id') == before.get('evidence_version_id')
                    and reviews.get(now.get('evidence_version_id'), {}).get(pid) == group['reason'])
                protected = conn.execute("SELECT 1 FROM own_evidence_point_knowledge_links "
                    "WHERE evidence_version_id=? AND source_kind='teacher' LIMIT 1", (now.get('evidence_version_id'),)).fetchone()
                if not already and (now != before or protected):
                    excluded.append({'id': qid, 'reason': '题目、判定资料或教师确认的关联已变化'})
                    continue
                if not already:
                    review_skill_requirement(conn, question_id=qid, evidence_version_id=now['evidence_version_id'],
                        point_reasons={pid: group['reason']}, source_reference=f'classification:{source_job_id}')
                accepted.add(qid)
    return {'outcome': 'published', 'source_job_id': int(source_job_id),
        'release_id': prepared['base_release_id'], 'field': 'skills', 'published_count': 0,
        'confirmed_count': len(groups), 'assigned_count': len(accepted), 'excluded': excluded,
        'published_groups': [], 'model_calls': 0}
