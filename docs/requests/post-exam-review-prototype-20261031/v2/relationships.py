"""Prototype teaching groups built from actual scoped question identities."""
from collections import defaultdict
import re


def natural(value):
    return tuple((0, int(x)) if x.isdigit() else (1, x) for x in re.split(r'(\d+)', value))


def build_modules(questions, published_relations):
    by_id = {q['id']: q for q in questions}
    remaining = {q['id'] for q in questions if not q['combined']}
    anchors = defaultdict(list)
    definitions = {}
    for q in questions:
        for core in q['cores']:
            anchors[core['key']].append(q['id'])
            definitions[core['key']] = core
    groups = []
    while remaining:
        choices = []
        for key, ids in anchors.items():
            members = set(ids) & remaining
            if len(members) < 2:
                continue
            core = definitions[key]
            # Require one common core across the whole group; never merge by a chain of weak overlaps.
            choices.append((core['weight'] * min(len(members), 5), core['weight'], key, members))
        if not choices:
            break
        _, _, key, members = max(choices, key=lambda c: (c[0], c[1], c[2]))
        core = definitions[key]
        groups.append({'id': f'm{len(groups)+1}', 'title': core['name'], 'core': core,
                       'ids': sorted(members, key=natural), 'basis': f'共享{core["kind"]}',
                       'needs_review': False})
        remaining -= members
    # Ungrouped parts of one parent retain their shared problem context.
    parents = defaultdict(list)
    for qid in sorted(remaining, key=natural):
        parents[by_id[qid]['parent']].append(qid)
    for parent, ids in parents.items():
        strongest = max((c for qid in ids for c in by_id[qid]['cores']),
                        key=lambda c: c['weight'], default=None)
        groups.append({'id': f'm{len(groups)+1}', 'title': strongest['name'] if strongest else f'{parent} · 待归组',
                       'core': strongest, 'ids': ids,
                       'basis': '同一原题的连续小问' if len(ids) > 1 else '单题讲解；尚无同卷强关联题',
                       'needs_review': not bool(strongest)})
    merged = [q['id'] for q in questions if q['combined']]
    if merged:
        groups.append({'id': 'unresolved', 'title': '合并给分或关联待核对', 'core': None,
                       'ids': merged, 'basis': '保留原始统计粒度，不拆猜作答', 'needs_review': True})
    assignment = {qid: group['id'] for group in groups for qid in group['ids']}
    for group in groups:
        group['ids'].sort(key=lambda qid: (
            by_id[qid]['difficulty'] is None,
            by_id[qid]['difficulty'] if by_id[qid]['difficulty'] is not None else 0, natural(qid)))
        group['possible'] = sum(by_id[x]['possible'] for x in group['ids'])
        group['lost_points'] = sum(by_id[x]['lost_points'] for x in group['ids'])
        group['loss'] = group['lost_points']/group['possible'] if group['possible'] else None
        group['roles'] = {qid: ('主讲入口' if i == 0 else '进阶对比' if (
            by_id[qid]['difficulty'] is not None and by_id[group['ids'][0]]['difficulty'] is not None
            and by_id[qid]['difficulty'] > by_id[group['ids'][0]]['difficulty'] + 1) else '联系对比')
                          for i, qid in enumerate(group['ids'])}
        group['dependencies'] = []
    for q in questions:
        for dependency in q.get('core_dependencies', ()):
            before = next((g for g in groups if (g['core'] or {}).get('key') == dependency['before']), None)
            after = next((g for g in groups if (g['core'] or {}).get('key') == dependency['after']), None)
            if before and after and before is not after:
                after['dependencies'].append(before['id'])
                after['dependency_basis'] = '同问冻结判定点的前置关系，作为教学顺序线索'
    group_by_id = {g['id']: g for g in groups}
    direct = {g['id']: {c['key'] for qid in g['ids'] for c in by_id[qid]['cores']} for g in groups}
    for relation in published_relations:
        if relation.relation_type != 'prerequisite':
            continue
        for target in groups:
            if relation.source_key not in direct[target['id']]:
                continue
            for prior in groups:
                if prior is not target and relation.target_key in direct[prior['id']]:
                    target['dependencies'].append(prior['id'])
    for group in groups:
        group['dependencies'] = sorted(set(group['dependencies']))
    ordered, waiting = [], list(groups)
    while waiting:
        ready = [g for g in waiting if not (set(g['dependencies']) & {x['id'] for x in waiting})]
        if not ready:
            ready = waiting[:]  # Preserve a visible teacher review state if the projection is cyclic.
            for group in ready:
                group['order_notice'] = '关联顺序需教师核对'
        chosen = min(ready, key=lambda g: (g['needs_review'], -(g['loss'] or 0), g['id']))
        ordered.append(chosen)
        waiting.remove(chosen)
    edges = []
    for group in ordered:
        for a, b in zip(group['ids'], group['ids'][1:]):
            common = {c['key'] for c in by_id[a]['cores']} & {c['key'] for c in by_id[b]['cores']}
            edges.append({'a': a, 'b': b, 'module': group['id'],
                          'kind': group['basis'], 'keys': sorted(common),
                          'source': '已存题库关联；讲解次序为本地建议'})
    return ordered, edges
