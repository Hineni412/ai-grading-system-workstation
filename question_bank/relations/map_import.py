"""Read the reviewed local audit package, retaining locators rather than bodies."""
from __future__ import annotations

import json
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

from question_bank.relations.map_storage import MapImport, json_text


SCOPE_NOTES = {
    'co': '同判定资料点或同小问共同使用；不确定学习先后。',
    'step': '仅表示所列题目或解法中明确保存的步骤依赖。',
    'support': '仅表示所列题目或解法使用的辅助基础；不是通用强制先修。',
}


def load_audit_package(audit_root: Path) -> MapImport:
    root = Path(audit_root)
    def read(name: str):
        return json.loads((root / name).read_text(encoding='utf-8'))

    scope = read('knowledge-only-plan/scope.json')
    manifest = read('review-manifest.json')
    review = read('teacher-batch-approval-20261031.json')
    nodes = read('audit-nodes.json')
    questions = read('audit-questions.json')
    rows = read('review-relations.json')
    selection = [key for path in sorted((root / 'knowledge-only-plan/selection').glob('*.json'))
                 for key in json.loads(path.read_text(encoding='utf-8'))]
    expected = {r['id'] for r in rows if r['status'] != 'insufficient'
                and nodes[r['from']]['kind'] == nodes[r['to']]['kind'] == 'knowledge'}
    if len(selection) != len(set(selection)) or set(selection) != expected:
        raise ValueError('已确认的知识点关系选择范围不一致')
    if (review['decision'] != 'accepted'
            or review['scope']['audit_captured_at'] != scope['source_audit_at']
            or manifest['captured_at'] != scope['source_audit_at']
            or manifest['versions'] != scope['source_versions']
            or manifest['release'] != scope['release']
            or manifest['taxonomy_revision'] != scope['taxonomy_revision']):
        raise ValueError('范围、原核查或教师通过记录不对应')
    selected = sorted((r for r in rows if r['id'] in expected), key=lambda r: r['id'])
    pairs = defaultdict(set)
    for r in selected:
        pairs[tuple(sorted((r['from'], r['to'])))].update(ref['q'] for ref in r['refs'])
    link_rows = []
    source_rows = []
    for r in selected:
        if r['kind'] not in SCOPE_NOTES or r['from'] == r['to']:
            raise ValueError('范围包含非展示关系或自关联')
        qids = {ref['q'] for ref in r['refs']}
        if len(qids) != r['questions'] or len(r['refs']) != r['records']:
            raise ValueError('声明的题数或定位数与来源不一致')
        pair = tuple(sorted((r['from'], r['to'])))
        link_rows.append((
            r['id'], r['from'], r['to'], r['kind'], SCOPE_NOTES[r['kind']], r['status'],
            'teacher_batch_passed' if r['status'] == 'review' else 'rule_recommended',
            r['reason'], json_text(r['flags']), r['questions'], r['records'],
            '|'.join(pair), len(pairs[pair]),
        ))
        for ref in r['refs']:
            q = questions[str(ref['q'])]
            if q['status'] != 'usable' or ref['a'] not in q['points'] or ref['b'] not in q['points']:
                raise ValueError('定位没有对应的可用资料点')
            a, b = q['points'][ref['a']], q['points'][ref['b']]
            source_rows.append((
                r['id'], ref['q'], ref['a'], ref['b'], ref['basis'],
                a[0], a[1], b[0], b[1], q['criterion'], q['evidence'], q['criterion_status'],
                json_text(ref['origins']), json_text(ref['flags']),
            ))
    summary = {
        'declarations': len(link_rows), 'source_records': len(source_rows),
        'node_pairs': len(pairs),
        'knowledge_nodes': len({k for r in selected for k in (r['from'], r['to'])}),
        'source_questions': len({row[1] for row in source_rows}),
        'by_kind': dict(Counter(r['kind'] for r in selected)),
        'original_classification': dict(Counter(r['status'] for r in selected)),
    }
    if any(summary[k] != scope[k] for k in summary):
        raise ValueError('拟导入条数与已确认方案不一致')
    if len(source_rows) != len({row[:5] for row in source_rows}):
        raise ValueError('依据定位存在重复身份')
    captured = datetime.fromisoformat(scope['source_audit_at'])
    batch_id = f'kmap_{captured:%Y%m%d_%H%M%S}_knowledge_only'
    return MapImport(
        batch_id=batch_id, graph_release_id=scope['release'],
        taxonomy_revision=scope['taxonomy_revision'], source_audit_at=scope['source_audit_at'],
        source_versions=scope['source_versions'], review_record=review, summary=summary,
        links=tuple(link_rows), sources=tuple(source_rows),
    )
