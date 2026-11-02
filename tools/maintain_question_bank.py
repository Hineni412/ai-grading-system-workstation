"""题库维护：只读预演，备份后执行，再核对。不调用模型。

errors --sessions 3 4 5：把仍匹配当前答卷的既有整理成果回挂题库。
standard --release PATH [--links PATH]：沿用未变化关联；变化部分须提供已整理的关联。
source-scores：只读预览题干分值的显示差异，不支持 --apply。
compress-rich-content：把 question_*.json 富文本压缩为 question_*.json.gz。
knowledge-map --audit-dir PATH：只读列示已审核的知识点关系；--apply 备份后原子导入未启用批次。
默认只预演；--apply 仅供已获得本次真实数据操作授权后使用，执行前须关闭应用。
"""
from __future__ import annotations

import argparse
import json
import re
import sqlite3
import sys
import tempfile
from contextlib import closing
from collections import Counter
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def readonly(path: Path):
    conn = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only=ON")
    return conn


def snapshot(source: Path, target: Path) -> None:
    from backend.files.storage_ledger import track_storage_paths
    with track_storage_paths(source.parent.parent, target), closing(readonly(source)) as src, closing(sqlite3.connect(target)) as dst:
        src.backup(dst)


def verify_database(path: Path) -> dict[str, bool]:
    with closing(readonly(path)) as conn:
        result = {"integrity_ok": conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok",
                  "foreign_keys_ok": not conn.execute("PRAGMA foreign_key_check").fetchall()}
    if not all(result.values()):
        raise ValueError("数据库完整性或引用检查未通过，停止本次维护")
    return result


def pattern_snapshot(path: Path) -> dict[int, tuple]:
    with closing(readonly(path)) as conn:
        return {int(row[0]): tuple(row) for row in conn.execute("SELECT * FROM question_error_patterns")}


def reconcile_errors(bank: Path, grading: Path, data_root: Path, sessions: list[int]) -> dict:
    from backend.repositories.db_manager import DBManager
    from backend.class_analysis import (
        ClassAnalysisStateStore, assemble_cause_data, build_cause_inputs,
        cause_source_state, CAUSE_ANALYSIS_VERSION, CAUSE_PRE_STEP_VERSION,
    )
    from backend.error_patterns import session_bank_context, sync_session_patterns_to_bank

    before = pattern_snapshot(bank)
    store = ClassAnalysisStateStore(data_root / "reports")
    totals = []
    with closing(readonly(grading)) as conn:
        db = DBManager(grading, external_connection=conn)
        for sid in sessions:
            state = store.load(sid) or {}
            saved = ((state.get("cause_analysis") or {}).get("questions")) or {}
            data = assemble_cause_data(db, sid, data_root=data_root)
            sources = build_cause_inputs(data)
            valid = [source for source in sources if
                     (((saved.get(source["question_id"]) or {}).get("version") == CAUSE_ANALYSIS_VERSION
                       and cause_source_state(saved.get(source["question_id"]) or {}, source) == "fresh")
                      or ((saved.get(source["question_id"]) or {}).get("version") == CAUSE_PRE_STEP_VERSION
                          and cause_source_state(saved.get(source["question_id"]) or {}, source) in ("fresh", "pre_step")))]
            context = session_bank_context(bank, sid)
            written = sync_session_patterns_to_bank(store, sid, bank, context, current_sources=valid)
            totals.append({"session_id": sid, "saved_questions": len(saved),
                           "valid_questions": len(valid), "skipped_questions": len(saved) - len(valid),
                           "linked_parent_questions": len(context), "inserted_patterns": written})
    after = pattern_snapshot(bank)
    return {"sessions": totals, "inserted_patterns": len(after.keys() - before.keys()),
            "updated_patterns": sum(before[key] != after[key] for key in before.keys() & after.keys()),
            "model_calls": 0}


def standard_plan(bank: Path, release, *, data_root: Path | None = None) -> dict:
    """Compare existing immutable standards and authoritative point-link rows."""
    from question_bank.knowledge_graph_release.repository import preview_install
    from question_bank.solution_evidence.part_assessments import load_profiles
    from question_bank.solution_evidence.knowledge_links import load_point_links

    preview = preview_install(bank, release).to_dict()
    with closing(readonly(bank)) as conn:
        row = conn.execute("SELECT payload_json FROM knowledge_graph_releases WHERE status='active'").fetchone()
        old = json.loads(row[0]) if row else {}
        old_nodes = {item["stable_key"]: item for item in old.get("core_nodes", [])}
        new_nodes = {item["stable_key"]: item for item in release.payload.get("core_nodes", [])}
        changed = {key for key in old_nodes.keys() | new_nodes.keys() if old_nodes.get(key) != new_nodes.get(key)}
        # 新增或移动技能时，原来挂在该小节的题也需要重新判断。
        def relations(payload):
            return {(item["source_key"], item["target_key"], item["relation_type"]) for item in payload.get("relations", [])}
        for source, target, _kind in relations(old) ^ relations(release.payload):
            changed.update((source, target))
        def mappings(payload):
            return {(item["fine_term_id"], item["stable_key"]) for item in payload.get("mappings", [])}
        changed_terms = {term for term, _ in mappings(old) ^ mappings(release.payload)}
        old_terms = {item["fine_term_id"]: item for item in old.get("fine_term_dispositions", [])}
        new_terms = {item["fine_term_id"]: item for item in release.payload.get("fine_term_dispositions", [])}
        changed_terms.update(key for key in old_terms.keys() | new_terms.keys() if old_terms.get(key) != new_terms.get(key))
        ids = [int(row[0]) for row in conn.execute("SELECT id FROM questions WHERE is_deleted=0")]
        profiles = load_profiles(bank, ids, connection=conn, verify_source=data_root is not None, data_root=data_root)
        unavailable = sorted(qid for qid, profile in profiles.items() if not profile["available"])
        versions = {qid: p["evidence_version_id"] for qid, p in profiles.items()}
        links = load_point_links(bank, list(versions.values()), preview["current_release_id"], connection=conn)
        affected, reusable = [], []
        for qid, vid in versions.items():
            rows = [row for rows in links.get(vid, {}).values() for row in rows]
            if not rows or any(row.stable_key in changed or row.term_id in changed_terms for row in rows):
                affected.append(qid)
            else:
                reusable.append(qid)
        return {"preview": preview, "changed_key_count": len(changed),
                "affected_question_ids": sorted(affected), "reusable_question_ids": sorted(reusable),
                "versions": versions, "unavailable_question_ids": unavailable,
                "source_versions": {qid: p["current_source_content_hash"] for qid, p in profiles.items()},
                "model_calls": 0}


def install_standard(bank: Path, release, plan: dict, replacements: list[dict]) -> None:
    from question_bank.database.schema import connect
    from question_bank.knowledge_graph_release.repository import stage_release, activate_release
    from question_bank.solution_evidence.knowledge_links import inherit_release_links_many, replace_point_links
    from question_bank.services.question_write_service import refresh_derived_ownership_tags_many

    by_id = {int(item["question_id"]): item for item in replacements}
    affected = set(plan["affected_question_ids"])
    if set(by_id) != affected or len(by_id) != len(replacements):
        raise ValueError("关联文件必须恰好覆盖受影响题目，不能缺题、重复或改动无关题目")
    if not plan["preview"]["can_activate"]:
        raise ValueError("标准预演有阻断项，不能执行")
    if affected.intersection(plan.get("unavailable_question_ids", [])):
        raise ValueError("有判定点与当前题面不一致，请先处理这些题目后再换版")
    targets = {node["stable_key"] for node in release.payload["core_nodes"]}
    term_ids = {item["fine_term_id"] for item in release.payload.get("fine_term_dispositions", [])} | targets
    for qid, item in by_id.items():
        if item["evidence_version_id"] != plan["versions"][qid]:
            raise ValueError("判定点版本已变化，请重新整理关联")
        if not item.get("points") or any(not p.get("links") for p in item["points"]):
            raise ValueError("受影响题目的关联不能为空")
        if any(link["stable_key"] not in targets for p in item["points"] for link in p["links"]):
            raise ValueError("关联目标不属于候选标准")
        with closing(readonly(bank)) as conn:
            evidence = load_stored_json(conn.execute(
                "SELECT evidence_json FROM question_solution_evidence_versions WHERE evidence_version_id=?",
                (item["evidence_version_id"],)).fetchone()[0])
            expected = {(part["part_id"], point["evidence_point_id"]) for part in evidence["parts"]
                        for point in part["evidence_points"]}
            actual = [(point["part_id"], point["evidence_point_id"]) for point in item["points"]]
            if len(actual) != len(set(actual)) or set(actual) != expected:
                raise ValueError("关联文件必须覆盖该题全部当前判定点，不能遗漏或借用别题判定点")
            if conn.execute("SELECT 1 FROM evidence_point_knowledge_links WHERE evidence_version_id=? AND source_kind='teacher' LIMIT 1",
                            (item["evidence_version_id"],)).fetchone():
                raise ValueError("受影响题目含教师指定关联，须单独核对后再修订，不能自动覆盖")
        for point in item["points"]:
            if not any(link.get("role") == "direct" for link in point["links"]):
                raise ValueError("每个判定点至少需要一个直接关联")
            for link in point["links"]:
                if link.get("term_id") not in term_ids or link.get("role") not in {"direct", "supporting_prerequisite"}:
                    raise ValueError("关联词条或角色不属于候选标准")
                if "weight" in link and not 0 < float(link["weight"]) <= 1:
                    raise ValueError("关联权重必须大于 0 且不超过 1")
    with connect(bank) as conn:
        conn.execute("BEGIN IMMEDIATE")
        stage_release(bank, release, actor_ref="maintenance", source_reference="maintenance:standard", external_connection=conn)
        # Unchanged groups share their old rows; edits materialize only that group.
        inherit_release_links_many(conn, db_path=bank,
            versions=[(qid, plan["versions"][qid]) for qid in plan["reusable_question_ids"]],
            graph_release_id=release.release_id, effective_only=False,
            source_release_id=plan["preview"]["current_release_id"])
        for qid, item in by_id.items():
            replace_point_links(conn, evidence_version_id=item["evidence_version_id"], question_id=qid,
                                graph_release_id=release.release_id, points=item["points"],
                                source_reference="maintenance:standard")
        activate_release(bank, release.release_id,
                         expected_active_release_id=plan["preview"]["current_release_id"],
                         actor_ref="maintenance", reason="预演及关联核对完成后启用", external_connection=conn)
        refresh_derived_ownership_tags_many(conn, affected)


def preview_source_scores(bank: Path, data_root: Path) -> dict:
    """Read original data in place; emit counts and score-only differences."""
    import gzip
    import zlib

    from docx.oxml import parse_xml
    from docx.oxml.ns import qn
    from lxml.etree import XMLSyntaxError
    from question_bank.document_pipeline.word_renderer import answer_space_lines
    from question_bank.services.rich_content_service import (
        strip_question_source_score, strip_question_source_score_blocks,
    )

    changed_ids = set()
    variants, types = Counter(), Counter()
    rich_changes = blocked = missing = preserved_layout = unsafe_xml = 0
    body_candidates = 0
    with closing(readonly(bank)) as conn:
        conn.execute("BEGIN")
        rows = conn.execute("""SELECT q.id,q.question_number,q.question_type,q.question_text
            FROM questions q LEFT JOIN papers p ON p.id=q.paper_id
            WHERE COALESCE(q.is_deleted,0)=0 AND COALESCE(p.import_status,'')<>'deleted'
            ORDER BY q.id""").fetchall()
        for row in rows:
            original = str(row["question_text"] or "")
            cleaned = strip_question_source_score(original)
            body_candidates += bool(re.search(r"[（(]\s*\d+(?:\.\d+)?\s*分\s*[）)]", cleaned))
            if original == cleaned:
                continue
            changed_ids.add(row["id"])
            types[str(row["question_type"] or "未分类")] += 1
            match = re.search(r"[（(]\s*\d+(?:\.\d+)?\s*分\s*[）)]", original)
            if match:
                variants[match.group(0)] += 1
            rich_root = data_root / "question_bank" / "rich_content"
            path = rich_root / f"question_{row['id']}.json.gz"
            if not path.is_file():
                path = rich_root / f"question_{row['id']}.json"
            if not path.is_file():
                missing += 1
                continue
            try:
                raw = path.read_bytes()
                if path.suffix == ".gz":
                    try:
                        raw = gzip.decompress(raw)
                    except (OSError, EOFError, zlib.error) as exc:
                        raise ValueError("gz 解压失败") from exc
                payload = json.loads(raw.decode("utf-8"))
                if not isinstance(payload, dict):
                    raise ValueError("富内容不是对象")
                blocks = payload.get("question_blocks") or []
                if not isinstance(blocks, list) or any(not isinstance(block, dict) for block in blocks):
                    raise ValueError("题干富内容不是段落列表")
                proposed = strip_question_source_score_blocks(blocks, question_number=str(row["question_number"]))
            except (OSError, ValueError, TypeError, XMLSyntaxError):
                blocked += 1
                continue
            rich_changes += blocks != proposed
            # Compare every XML node except its ordinary text; mathematical
            # text, attributes, relationships and node order must stay equal.
            for old, new in zip(blocks, proposed):
                if old.get("xml") == new.get("xml"):
                    continue
                def structure(xml):
                    return [(n.tag, dict(n.attrib), None if len(n) or n.tag == qn("w:t") else n.text)
                            for n in parse_xml(str(xml)).iter()]
                unsafe_xml += structure(old["xml"]) != structure(new["xml"])
            old_lines = answer_space_lines(row["question_type"], original)
            if old_lines != answer_space_lines(row["question_type"], cleaned):
                preserved_layout += 1
        saved_analysis = {}
        for table in ("training_criterion_heads", "question_solution_evidence_heads"):
            if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone():
                saved_analysis[table] = len(changed_ids.intersection(
                    row[0] for row in conn.execute(f"SELECT question_id FROM {table}")))
    return {
        "mode": "readonly_display_preview", "active_questions": len(rows),
        "changed_stem_questions": len(changed_ids), "changed_stems_by_type": dict(types),
        "changed_rich_stem_questions": rich_changes, "missing_rich_files": missing,
        "blocked_rich_questions": blocked, "unexpected_xml_structure_changes": unsafe_xml,
        "questions_using_original_answer_space": preserved_layout,
        "remaining_nonprefix_bracket_candidates": body_candidates,
        "saved_analysis_heads_kept": saved_analysis,
        "score_only_differences": [
            {"before": prefix + "［其余题干保持原样］", "after": "［其余题干保持原样］", "question_count": count}
            for prefix, count in variants.most_common()
        ],
        "answers_changed": 0, "model_calls": 0, "applied": False,
        "source_content_unchanged": True, "analysis_unchanged": True,
    }


def compress_rich_content(data_root: Path, *, apply: bool = False) -> dict:
    """One-time gzip conversion of ``question_<id>.json`` rich-content files.

    Preview by default: counts and bytes before/estimated after, no writes.
    With ``apply`` each source file is verified twice (parsed before and
    reloaded from the written gz) before the original is removed.
    """
    import gzip

    from question_bank.atomic_files import write_bytes_atomic
    from question_bank.services.rich_content_service import (
        _parse_rich_content,
        load_question_rich_content,
    )

    rich_root = data_root / "question_bank" / "rich_content"
    bank = data_root / "databases" / "question_bank.db"
    published: set[str] = set()
    if bank.is_file():
        try:
            with closing(readonly(bank)) as conn:
                if conn.execute(
                    "SELECT 1 FROM sqlite_master "
                    "WHERE type='table' AND name='question_document_items'"
                ).fetchone():
                    published = {
                        str(row[0])
                        for row in conn.execute(
                            "SELECT rich_content_path FROM question_document_items"
                        )
                    }
        except sqlite3.Error:
            published = set()
    files = []
    if rich_root.is_dir():
        files = sorted(
            path for path in rich_root.iterdir()
            if path.is_file()
            and re.fullmatch(r"question_(\d+)\.json", path.name)
        )
    converted = skipped = 0
    failed: list[dict] = []
    bytes_before = bytes_after = 0
    for path in files:
        size = path.stat().st_size
        bytes_before += size
        relative = path.relative_to(data_root).as_posix()
        gz_path = path.with_name(path.name + ".gz")
        question_id = int(re.fullmatch(r"question_(\d+)\.json", path.name)[1])
        if relative in published:
            skipped += 1
            bytes_after += size
            continue
        try:
            source_bytes = path.read_bytes()
            payload_a = _parse_rich_content(path)
        except (OSError, ValueError) as exc:
            failed.append({"file": relative, "reason": str(exc)})
            bytes_after += size
            continue
        if gz_path.is_file():
            try:
                payload_b = _parse_rich_content(gz_path)
            except (OSError, ValueError) as exc:
                skipped += 1
                failed.append({"file": relative, "reason": f"existing_gz:{exc}"})
                bytes_after += size + gz_path.stat().st_size
                continue
            if payload_b != payload_a:
                skipped += 1
                bytes_after += size + gz_path.stat().st_size
                continue
            if apply:
                from backend.files.storage_ledger import track_storage_paths
                with track_storage_paths(data_root, path, gz_path):
                    try:
                        path.unlink()
                    except OSError as exc:
                        failed.append({"file": relative, "reason": str(exc)})
                        bytes_after += size + gz_path.stat().st_size
                        continue
            converted += 1
            bytes_after += gz_path.stat().st_size
            continue
        gz_bytes = gzip.compress(source_bytes, compresslevel=6, mtime=0)
        if apply:
            from backend.files.storage_ledger import track_storage_paths
            with track_storage_paths(data_root, path, gz_path):
                try:
                    write_bytes_atomic(gz_path, gz_bytes)
                    payload_b = load_question_rich_content(question_id, rich_root)
                except (OSError, ValueError) as exc:
                    payload_b = None
                    failed.append({"file": relative, "reason": str(exc)})
                if payload_b != payload_a:
                    if not failed or failed[-1]["file"] != relative:
                        failed.append({"file": relative, "reason": "payload_mismatch"})
                    gz_path.unlink(missing_ok=True)
                    bytes_after += size
                    continue
                try:
                    path.unlink()
                except OSError as exc:
                    failed.append({"file": relative, "reason": str(exc)})
                    bytes_after += size + gz_path.stat().st_size
                    continue
        converted += 1
        bytes_after += len(gz_bytes)
    return {
        "mode": "apply" if apply else "preview",
        "applied": apply,
        "files": len(files),
        "published_sidecars_kept": len(published),
        "converted": converted,
        "skipped": skipped,
        "failed": failed,
        "bytes_before": bytes_before,
        "bytes_after": bytes_after,
        "model_calls": 0,
    }


def standard_storage_report(bank: Path, data_root: Path) -> dict:
    """Read-only reference inventory. Retirement never authorizes deletion."""
    from collections import Counter
    from question_bank.stored_json import load_stored_json
    external = Counter()
    evidence_ids = set()
    def visit(value):
        if isinstance(value, dict):
            for key, child in value.items():
                if key in {"graph_release_id", "knowledge_graph_release_id"} and isinstance(child, str) and child:
                    external[child] += 1
                elif key == "source_evidence_version_id" and isinstance(child, str):
                    evidence_ids.add(child)
                elif isinstance(child, (dict, list)):
                    visit(child)
        elif isinstance(value, list):
            for child in value:
                visit(child)
    exam_files = 0
    for path in (Path(data_root) / "config" / "uploaded").glob("evidence_snapshot-*.json"):
        visit(json.loads(path.read_text(encoding="utf-8")))
        exam_files += 1
    with closing(readonly(bank)) as conn:
        frozen = 0
        for row in conn.execute("SELECT snapshot_json FROM personalized_paper_instances WHERE status='frozen'"):
            visit(load_stored_json(row[0]))
            frozen += 1
        for row in conn.execute("SELECT question_snapshot_json,criterion_snapshot_json,recommendation_snapshot_json FROM personalized_paper_items"):
            for payload in row:
                visit(load_stored_json(payload))
        for identifier in evidence_ids:
            row = conn.execute("SELECT graph_release_id FROM question_solution_evidence_versions WHERE evidence_version_id=?", (identifier,)).fetchone()
            if row and row[0]:
                external[str(row[0])] += 1
        references = []
        for row in conn.execute("SELECT release_id,status FROM knowledge_graph_releases ORDER BY release_id"):
            release, status = str(row[0]), str(row[1])
            foreign = {}
            for table in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall():
                quoted = '"' + str(table[0]).replace('"', '""') + '"'
                for fk in conn.execute(f"PRAGMA foreign_key_list({quoted})").fetchall():
                    if fk[2] == "knowledge_graph_releases":
                        column = '"' + str(fk[3]).replace('"', '""') + '"'
                        count = conn.execute(f"SELECT COUNT(*) FROM {quoted} WHERE {column}=?", (release,)).fetchone()[0]
                        if count:
                            foreign[f"{table[0]}.{fk[3]}"] = count
            references.append({"release_id": release, "status": status, "database_references": foreign,
                               "snapshot_reference_count": external[release],
                               "may_remove": status == "retired" and not foreign and not external[release]})
        # Current reads also use fallback groups when the active release has no rows.
        from question_bank.solution_evidence.knowledge_links import load_point_links
        active = conn.execute("SELECT release_id FROM knowledge_graph_releases WHERE status='active'").fetchone()
        current = Counter()
        upgraded = bool(conn.execute("SELECT 1 FROM sqlite_master WHERE name='effective_evidence_point_knowledge_links'").fetchone())
        ids = [str(row[0]) for row in conn.execute("SELECT DISTINCT evidence_version_id FROM question_scope_summary WHERE evidence_version_id<>''")]
        for start in range(0, len(ids) if upgraded else 0, 500):
            for groups in load_point_links(bank, ids[start:start+500], str(active[0]) if active else None, connection=conn).values():
                for release in {link.graph_release_id for links in groups.values() for link in links}:
                    current[release] += 1
        for item in references:
            item["current_effective_version_count"] = current[item["release_id"]] if upgraded else None
            item["may_remove"] = upgraded and item["may_remove"] and not current[item["release_id"]]
        return {"releases": references, "exam_snapshot_files": exam_files, "frozen_paper_instances": frozen,
                "physical_link_rows": conn.execute("SELECT COUNT(*) FROM evidence_point_knowledge_links").fetchone()[0],
                "shared_link_groups": conn.execute("SELECT COUNT(*) FROM evidence_link_release_sources").fetchone()[0] if upgraded else 0,
                "current_read_inventory_complete": upgraded,
                "applied": False}


def _compare_original_tables(before_path: Path, connection: sqlite3.Connection,
                             migration_added: bool) -> dict:
    """Compare original records in bounded batches; never export their bodies."""
    tables_compared, records_compared = 0, 0
    with closing(readonly(before_path)) as before:
        objects = before.execute(
            "SELECT type,name,sql FROM sqlite_master WHERE sql IS NOT NULL AND name NOT LIKE 'sqlite_%'"
        ).fetchall()
        for kind, name, sql in objects:
            current = connection.execute('SELECT sql FROM sqlite_master WHERE type=? AND name=?',
                                          (kind, name)).fetchone()
            if current is None or current[0] != sql:
                raise ValueError('已有数据库结构发生了范围之外的变化')
        tables = before.execute(
            "SELECT name,sql FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        ).fetchall()
        for name, sql in tables:
            quoted = '"' + name.replace('"', '""') + '"'
            if name == 'schema_migrations':
                old_rows = [tuple(r) for r in before.execute(f'SELECT * FROM {quoted} ORDER BY id')]
                new_rows = [tuple(r) for r in connection.execute(f'SELECT * FROM {quoted} ORDER BY id')]
                if new_rows[:len(old_rows)] != old_rows or len(new_rows) != len(old_rows) + int(migration_added):
                    raise ValueError('已有迁移记录被改变')
                continue
            order = 'rowid'
            if 'WITHOUT ROWID' in str(sql).upper():
                info = before.execute(f'PRAGMA table_info({quoted})').fetchall()
                order = ','.join('"' + r[1].replace('"', '""') + '"'
                                 for r in sorted(info, key=lambda x: x[5]) if r[5])
            old = before.execute(f'SELECT * FROM {quoted} ORDER BY {order}')
            new = connection.execute(f'SELECT * FROM {quoted} ORDER BY {order}')
            while True:
                a = [tuple(r) for r in old.fetchmany(100)]
                b = [tuple(r) for r in new.fetchmany(100)]
                if a != b:
                    raise ValueError('已有业务记录发生了范围之外的变化')
                records_compared += len(a)
                if not a:
                    break
            tables_compared += 1
    return {'original_tables_compared': tables_compared,
            'original_rows_compared': records_compared,
            'original_schema_unchanged': True, 'original_records_unchanged': True}


def knowledge_map_import(bank: Path, data_root: Path, audit_dir: Path, *, apply: bool) -> dict:
    from backend.schema_migrations import inspect_schema_version
    from question_bank.relations.map_import import load_audit_package
    from question_bank.relations.map_storage import (
        import_disabled_batch, verify_import, verify_live_sources,
    )
    from update_tools.migrate_db import MigrationFile, _execute_sql_safe, _record_migration

    package = load_audit_package(audit_dir)
    report = {'batch_id': package.batch_id, **package.summary, 'model_calls': 0, 'applied': False}
    with closing(readonly(bank)) as c:
        exists = c.execute("SELECT 1 FROM sqlite_master WHERE name='knowledge_map_batches'").fetchone()
        if exists and c.execute('SELECT 1 FROM knowledge_map_batches WHERE batch_id=?',
                                 (package.batch_id,)).fetchone():
            saved = verify_import(c, package)
            if saved['status'] == 'active':
                raise ValueError('该批已启用，本命令不会改变启用状态')
            return report | saved | {'reused': True}
    if not apply:
        return report | {'status': 'preview', 'backup_created': False}

    backup_dir = data_root / 'backups' / ('knowledge_map_' + datetime.now().strftime('%Y%m%d_%H%M%S_%f'))
    backup_dir.mkdir(parents=True, exist_ok=False)
    backup = backup_dir / 'question_bank.before.db'
    snapshot(bank, backup)
    backup_check = verify_database(backup)
    migration_path = ROOT / 'migrations/question_bank/062_inactive_knowledge_map.sql'
    migration = MigrationFile.from_path(migration_path)
    committed = False
    try:
        with closing(sqlite3.connect(bank)) as c:
            c.row_factory = sqlite3.Row
            c.execute('PRAGMA foreign_keys=ON')
            c.execute('PRAGMA busy_timeout=5000')
            c.execute('BEGIN IMMEDIATE')
            try:
                gate = inspect_schema_version('question_bank', bank)
                if gate.pending not in ((), (migration.name,)):
                    raise ValueError('除本次三张表外还有待处理结构升级，停止本次入库')
                verify_live_sources(c, package)
                if gate.pending:
                    error = _execute_sql_safe(c, migration.sql)
                    if error:
                        raise ValueError(error)
                    _record_migration(c, migration.name, migration.checksum, True, commit=False)
                inserted = import_disabled_batch(c, package,
                    actor_ref='teacher-authorized-local-maintenance', backup_path=str(backup.resolve()))
                if inserted['status'] != 'inactive':
                    raise ValueError('本次导入批次没有保持未启用')
                unchanged = _compare_original_tables(backup, c, bool(gate.pending))
                if c.execute('PRAGMA foreign_key_check').fetchall():
                    raise ValueError('入库后的引用检查未通过')
                c.commit()
                committed = True
            except Exception:
                c.rollback()
                raise
        # Reopen after commit to verify durable contents and disabled state.
        with closing(readonly(bank)) as c:
            saved = verify_import(c, package)
            active_count = c.execute("SELECT COUNT(*) FROM knowledge_map_batches WHERE status='active'").fetchone()[0]
        final_gate = inspect_schema_version('question_bank', bank)
        report |= saved | unchanged | {'applied': True, 'reused': False,
            'backup_path': str(backup.resolve()), 'backup_check': backup_check,
            'active_batches': active_count, 'schema_version': final_gate.current_version,
            'schema_pending': list(final_gate.pending), 'database_check': verify_database(bank)}
    except Exception as exc:
        failure = report | {'status': 'failed', 'committed': committed,
                            'transaction_rolled_back': not committed,
                            'backup_path': str(backup.resolve()), 'error': str(exc)}
        (backup_dir / 'result.json').write_text(json.dumps(failure, ensure_ascii=False, indent=2), encoding='utf-8')
        raise
    (backup_dir / 'result.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=("errors", "standard", "source-scores", "compress-rich-content", "standard-storage", "knowledge-map"))
    parser.add_argument("--data-root", type=Path, default=ROOT / "user_data")
    parser.add_argument("--sessions", type=int, nargs="+", default=[])
    parser.add_argument("--release", type=Path)
    parser.add_argument("--links", type=Path)
    parser.add_argument("--audit-dir", type=Path)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    root = args.data_root.resolve()
    bank, grading = root / "databases/question_bank.db", root / "databases/grading_system.db"
    if args.operation == 'knowledge-map':
        if not args.audit_dir:
            parser.error('knowledge-map 必须指定 --audit-dir')
        print(json.dumps(knowledge_map_import(bank, root, args.audit_dir.resolve(), apply=args.apply),
                         ensure_ascii=False, indent=2))
        return 0
    if args.operation == "standard-storage":
        if args.apply:
            parser.error("standard-storage 只提供引用预览；退役不表示无引用")
        print(json.dumps(standard_storage_report(bank, root), ensure_ascii=False, indent=2))
        return 0
    if args.operation == "compress-rich-content":
        print(json.dumps(compress_rich_content(root, apply=args.apply), ensure_ascii=False, indent=2))
        return 0
    if args.operation == "source-scores":
        if args.apply:
            parser.error("source-scores 只提供只读预览，不支持 --apply")
        print(json.dumps(preview_source_scores(bank, root), ensure_ascii=False, indent=2))
        return 0
    if args.operation == "errors" and not args.sessions:
        parser.error("errors 必须指定 --sessions")
    if args.operation == "standard" and not args.release:
        parser.error("standard 必须指定 --release")
    release, replacements = None, []
    if args.operation == "standard":
        from question_bank.knowledge_graph_release.loader import load_release
        release = load_release(args.release)
        replacements = json.loads(args.links.read_text(encoding="utf-8")) if args.links else []
    # 预演所有写入都发生在隔离副本，真实库只以 mode=ro 打开。
    with tempfile.TemporaryDirectory(prefix="qb-maintenance-") as directory:
        copy = Path(directory) / "question_bank.db"
        snapshot(bank, copy)
        if args.operation == "errors":
            report = reconcile_errors(copy, grading, root, sorted(set(args.sessions)))
        else:
            report = standard_plan(copy, release, data_root=root)
            if (report["preview"]["can_activate"]
                    and not set(report["unavailable_question_ids"]).intersection(report["affected_question_ids"])
                    and (args.links or not report["affected_question_ids"])):
                install_standard(copy, release, report, replacements)
                report["rehearsal_passed"] = True
            else:
                report["rehearsal_passed"] = False
        report.update(verify_database(copy))
        if args.apply:
            if args.operation == "standard" and not report.get("rehearsal_passed"):
                raise ValueError("请先为受影响题目提供 --links 并通过预演")
            from update_tools.backup_core import compress_database_snapshot
            backup_dir = root / "backups"
            backup_dir.mkdir(parents=True, exist_ok=True)
            raw_backup = backup_dir / ("question_bank_before_maintenance_" + datetime.now().strftime("%Y%m%d_%H%M%S_%f") + ".db")
            snapshot(bank, raw_backup)
            backup = compress_database_snapshot(raw_backup)
            if args.operation == "errors":
                report = reconcile_errors(bank, grading, root, sorted(set(args.sessions)))
            else:
                current = standard_plan(bank, release, data_root=root)
                if current != {key: value for key, value in report.items()
                               if key not in {"rehearsal_passed", "integrity_ok", "foreign_keys_ok"}}:
                    raise ValueError("数据已变化，请重新预演")
                install_standard(bank, release, current, replacements)
            report["backup"] = backup.name
            report["applied"] = True
        if args.apply:
            report.update(verify_database(bank))
        report.pop("versions", None)
        report.pop("source_versions", None)
        print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
