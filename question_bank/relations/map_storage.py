"""Disabled knowledge-map imports, separate from governed prerequisite edges."""
from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from typing import Any


LINK_FIELDS = (
    'relation_id', 'source_key', 'target_key', 'relation_kind', 'scope_note',
    'original_status', 'decision_kind', 'original_note', 'original_flags_json',
    'source_question_count', 'source_record_count', 'pair_key', 'pair_question_count',
)
SOURCE_FIELDS = (
    'relation_id', 'question_id', 'from_point_id', 'to_point_id', 'basis',
    'from_part_no', 'from_point_no', 'to_part_no', 'to_point_no',
    'criterion_version_id', 'evidence_version_id', 'criterion_status',
    'origins_json', 'source_flags_json',
)


def json_text(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'))


@dataclass(frozen=True)
class MapImport:
    batch_id: str
    graph_release_id: str
    taxonomy_revision: int
    source_audit_at: str
    source_versions: dict[str, int]
    review_record: dict[str, Any]
    summary: dict[str, Any]
    links: tuple[tuple[Any, ...], ...]
    sources: tuple[tuple[Any, ...], ...]


def verify_live_sources(connection: sqlite3.Connection, package: MapImport) -> None:
    versions = dict(connection.execute('SELECT domain,version FROM data_versions'))
    if versions != package.source_versions:
        raise ValueError('题库资料版本已变化，本批未写入；须重新核对受影响资料')
    active = connection.execute(
        "SELECT release_id,taxonomy_revision FROM knowledge_graph_releases WHERE status='active'"
    ).fetchall()
    if [tuple(row) for row in active] != [(package.graph_release_id, package.taxonomy_revision)]:
        raise ValueError('活动知识标准已变化，本批未写入')
    keys = {key for row in package.links for key in row[1:3]}
    actual = {row[0] for row in connection.execute(
        "SELECT stable_key FROM knowledge_graph_node_profiles WHERE release_id=? AND status='active'",
        (package.graph_release_id,),
    )}
    if not keys <= actual:
        raise ValueError('关联端点缺少活动知识身份')
    qids = {row[1] for row in package.sources}
    versions_by_id = {row[10]: row[1] for row in package.sources}
    found_questions: set[int] = set()
    found_versions: dict[str, int] = {}
    for start in range(0, len(qids), 400):
        part = sorted(qids)[start:start + 400]
        marks = ','.join('?' for _ in part)
        found_questions.update(row[0] for row in connection.execute(
            f'SELECT id FROM questions WHERE is_deleted=0 AND id IN ({marks})', part))
    ids = sorted(versions_by_id)
    for start in range(0, len(ids), 400):
        part = ids[start:start + 400]
        marks = ','.join('?' for _ in part)
        found_versions.update(connection.execute(
            f'SELECT evidence_version_id,question_id FROM question_solution_evidence_versions '
            f'WHERE evidence_version_id IN ({marks})', part))
    if found_questions != qids or found_versions != versions_by_id:
        raise ValueError('题目或解题资料身份不再对应，本批未写入')


def _stored_rows(connection: sqlite3.Connection, table: str, fields: tuple[str, ...],
                 batch_id: str) -> list[tuple[Any, ...]]:
    columns = ','.join(fields)
    return [tuple(row) for row in connection.execute(
        f'SELECT {columns} FROM {table} WHERE batch_id=? ORDER BY {columns}', (batch_id,))]


def verify_import(connection: sqlite3.Connection, package: MapImport) -> dict[str, Any]:
    header = connection.execute(
        'SELECT graph_release_id,taxonomy_revision,source_audit_at,source_versions_json,'
        'review_record_json,summary_json,status,revision,backup_path '
        'FROM knowledge_map_batches WHERE batch_id=?', (package.batch_id,)).fetchone()
    if header is None:
        raise ValueError('图谱批次不存在')
    expected = (
        package.graph_release_id, package.taxonomy_revision, package.source_audit_at,
        json_text(package.source_versions), json_text(package.review_record), json_text(package.summary),
    )
    if tuple(header[:6]) != expected:
        raise ValueError('同一图谱批次对应不同来源或内容，拒绝覆盖')
    if _stored_rows(connection, 'knowledge_map_links', LINK_FIELDS, package.batch_id) != sorted(package.links):
        raise ValueError('关系记录与已确认清单不一致')
    if _stored_rows(connection, 'knowledge_map_link_sources', SOURCE_FIELDS, package.batch_id) != sorted(package.sources):
        raise ValueError('依据记录与已确认清单不一致')
    return {'batch_id': package.batch_id, 'status': header[6], 'revision': header[7],
            'backup_path': header[8], **package.summary}


def import_disabled_batch(connection: sqlite3.Connection, package: MapImport, *,
                          actor_ref: str, backup_path: str) -> dict[str, Any]:
    """Caller owns the transaction, including schema conversion and commit."""
    if not connection.in_transaction:
        raise ValueError('批次导入必须在事务内完成')
    if connection.execute('SELECT 1 FROM knowledge_map_batches WHERE batch_id=?',
                          (package.batch_id,)).fetchone():
        return verify_import(connection, package) | {'reused': True}
    if not actor_ref.strip() or not backup_path.strip():
        raise ValueError('缺少执行人或本次备份位置')
    connection.execute(
        'INSERT INTO knowledge_map_batches '
        '(batch_id,graph_release_id,taxonomy_revision,source_audit_at,source_versions_json,'
        'review_record_json,summary_json,status,imported_by,backup_path) '
        "VALUES (?,?,?,?,?,?,?,'inactive',?,?)",
        (package.batch_id, package.graph_release_id, package.taxonomy_revision,
         package.source_audit_at, json_text(package.source_versions),
         json_text(package.review_record), json_text(package.summary), actor_ref, backup_path),
    )
    for table, fields, rows in (
        ('knowledge_map_links', LINK_FIELDS, package.links),
        ('knowledge_map_link_sources', SOURCE_FIELDS, package.sources),
    ):
        columns = 'batch_id,' + ','.join(fields)
        marks = ','.join('?' for _ in range(len(fields) + 1))
        connection.executemany(f'INSERT INTO {table} ({columns}) VALUES ({marks})',
                               [(package.batch_id, *row) for row in rows])
    return verify_import(connection, package) | {'reused': False}


def withdraw_batch(connection: sqlite3.Connection, batch_id: str, *, actor_ref: str,
                   reason: str) -> dict[str, Any]:
    """Withdraw only this display layer; keep links and historical locators."""
    if not connection.in_transaction or not actor_ref.strip() or not reason.strip():
        raise ValueError('撤回批次需要事务、执行人和原因')
    changed = connection.execute(
        "UPDATE knowledge_map_batches SET status='withdrawn',revision=revision+1,"
        "withdrawn_by=?,withdrawal_note=?,withdrawn_at=datetime('now','localtime') "
        "WHERE batch_id=? AND status<>'withdrawn'", (actor_ref, reason, batch_id)).rowcount
    row = connection.execute('SELECT status,revision FROM knowledge_map_batches WHERE batch_id=?',
                              (batch_id,)).fetchone()
    if row is None:
        raise ValueError('图谱批次不存在')
    return {'batch_id': batch_id, 'status': row[0], 'revision': row[1], 'changed': bool(changed)}
