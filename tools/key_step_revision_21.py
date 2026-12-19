"""六册关键步骤第 21 版。默认只读预检，使用题库活动第 20 版，拒绝用旧发布包替代。"""
import argparse
import json
from pathlib import Path

from question_bank.current_knowledge import CurrentKnowledgeResolver
from question_bank.database.schema import connect
from question_bank.knowledge_graph_release.contracts import KnowledgeGraphRelease, stable_record_hash
from question_bank.knowledge_graph_release.repository import (
    activate_release, load_active_release, rollback_release, stage_release,
)
from question_bank.knowledge_graph_release.validation import validate_release
from question_bank.solution_evidence.knowledge_links import inherit_release_links_many, load_point_links
from question_bank.taxonomy.key_step_prerequisites import catalog
from question_bank.taxonomy.step_observation import release_step_index

BASE = "kgr_g8_lower_types_20261110_v1"
BASE_HASH = "359e0daeade4995be49807b826b680b45a5e4f978cc1baf3ea6117e7cf913366"
RELEASE = "kgr_key_steps_20261218_v21"
NEW = "sk_bnu24_math_g9_upper_3_3_901"
SOURCE = "question_bank/taxonomy/catalogs/key_step_revision_21.json"
REASON = "按六册关键步骤核对可观察动作、推理方向和适用条件"


def build(base):
    if not base or (base.release_id, base.taxonomy_revision, base.content_hash) != (BASE, 20, BASE_HASH):
        raise ValueError("活动标准与审计基准不符，请重新核对版本")
    data = base.to_dict()
    data.pop("content_hash")
    data.update(release_id=RELEASE, taxonomy_revision=21, predecessor_release_id=BASE,
                created_at="2026-12-18T20:30:00")
    data["sources"].append(dict(source_id=RELEASE, kind="teaching_operation_review",
                                title=REASON, reference=SOURCE))
    vocabulary = data["taxonomy_catalog"]
    vocabulary["revision"] = 21
    nodes = {x["stable_key"]: x for x in data["core_nodes"]}
    terms = {x["id"]: x for x in vocabulary["terms"]}
    dispositions = {x["fine_term_id"]: x for x in data["fine_term_dispositions"]}
    names, graph, _ = catalog()
    if {k for k, x in nodes.items() if k.startswith("sk_") and x["status"] == "active"} != names.keys() - {NEW}:
        raise ValueError("活动技能与六册词表不一致")
    parent = "kp_bnu24_math_g9_upper_3_3"
    if NEW in nodes or NEW in terms or NEW in dispositions:
        raise ValueError("新技能编号已使用")
    nodes[NEW] = dict(stable_key=NEW, node_kind="skill", status="active")
    data["core_nodes"].append(nodes[NEW])
    terms[NEW] = dict(id=NEW, dimension="knowledge", status="approved", origin=RELEASE)
    vocabulary["terms"].append(terms[NEW])
    vocabulary["expected_approved_knowledge_count"] += 1
    dispositions[NEW] = dict(fine_term_id=NEW, disposition="direct_core", confidence=0.9,
                             review_priority="normal")
    data["fine_term_dispositions"].append(dispositions[NEW])
    data["mappings"].append(dict(fine_term_id=NEW, stable_key=NEW, mapping_role="primary",
                                 rationale="平行截线列比单独对应可观察步骤"))
    data["relations"].append(dict(
        relation_key=stable_record_hash("release-relation", RELEASE, NEW, parent, "parent"),
        relation_type="parent", source_key=NEW, target_key=parent, strength="required",
        basis_kind="empirical_evidence", rationale=REASON, source_locator=SOURCE, evidence_source_ids=[RELEASE]))
    changes = json.loads((Path(__file__).resolve().parents[1] / SOURCE).read_text(encoding="utf-8"))
    for suffix, (definition, evidence, exclude) in changes.items():
        key = "sk_bnu24_math_" + suffix
        node, term = nodes[key], terms[key]
        old = node.get("display_name")
        section = old.rsplit("｜", 1)[0] if old else nodes[parent]["display_name"]
        name = names[key]
        title = section + "｜技能·" + name
        path = title.split("｜")
        aliases = list(term.get("aliases", ()))
        if title != old:
            aliases.append(name)
        if old and title != old:
            aliases.extend([old, term["name"]])
        aliases = list(dict.fromkeys(aliases))
        fields = dict(display_name=title, definition=definition, include_scope=definition,
                      exclude_scope=exclude, curriculum_anchors=["/".join(path)],
                      evidence_source_ids=[RELEASE], rationale=REASON)
        node.update(**fields, observable_evidence=evidence, aliases=list(dict.fromkeys([*node.get("aliases", ()), *aliases])))
        dispositions[key].update(fields)
        term.update(name=title, aliases=aliases, source_paths=[path], retrieval_hints=[name, evidence])
    candidate = KnowledgeGraphRelease.from_mapping(data)
    validate_release(candidate, vocabulary).raise_for_errors()
    resolver = CurrentKnowledgeResolver(candidate, vocabulary, validated=True)
    if release_step_index(resolver).parents != graph:
        raise ValueError("发布后步骤索引缺失或先修不一致")
    previous = CurrentKnowledgeResolver(base, base.payload["taxonomy_catalog"])
    for node in previous.nodes:
        if node.stable_key.startswith("sk_"):
            for value in previous.stored_values_for_term(node.stable_key):
                if previous.resolve(value) and [x.stable_key for x in resolver.resolve(value)] != [
                        x.stable_key for x in previous.resolve(value)]:
                    raise ValueError("历史技能映射变化 " + node.stable_key)
    return candidate


def _effective_links(conn, db_path, ids, release, active_keys):
    """按应用读回的版本、判定点及关联顺序核对。停用旧词条仍按原有历史映射解析。"""
    groups = load_point_links(db_path, ids, release, connection=conn)
    result = {}
    for version, points in groups.items():
        for point, links in points.items():
            if release == RELEASE and any(link.stable_key in active_keys and link.graph_release_id != release
                                          for link in links):
                raise ValueError("活动词条未继承到新版本")
            result[version, point] = tuple((link.term_id, link.stable_key, link.role, link.weight,
                                            link.resolution_status) for link in links)
    return result


def publish(db_path, candidate, actor):
    """切换及判定点继承同一事务。原判定点组、冻结评分细则和替换映射不改写。"""
    with connect(db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        active = conn.execute("SELECT release_id,content_hash FROM knowledge_graph_releases "
                              "WHERE status='active'").fetchall()
        if (list(map(tuple, active)) != [(BASE, BASE_HASH)] or candidate.release_id != RELEASE
                or candidate.payload.get("predecessor_release_id") != BASE):
            raise ValueError("发布基准变化")
        versions = conn.execute("SELECT question_id,evidence_version_id FROM question_solution_evidence_versions "
                                "WHERE status IN ('approved','proposed') ORDER BY question_id,rowid").fetchall()
        ids = [vid for _, vid in versions]
        keys = {n["stable_key"] for n in candidate.payload["core_nodes"] if n["status"] == "active"}
        before = _effective_links(conn, db_path, ids, BASE, keys)
        stage_release(db_path, candidate, actor_ref=actor, source_reference=SOURCE, external_connection=conn)
        count = inherit_release_links_many(conn, db_path=db_path, versions=versions,
                                           graph_release_id=RELEASE, source_release_id=BASE)
        if before != _effective_links(conn, db_path, ids, RELEASE, keys):
            raise ValueError("切换前后判定点关联不一致，取消发布")
        activate_release(db_path, RELEASE, expected_active_release_id=BASE, actor_ref=actor,
                         reason=REASON, external_connection=conn)
        return count


def rollback(db_path, actor):
    return rollback_release(db_path, BASE, expected_active_release_id=RELEASE, actor_ref=actor,
                            reason="恢复六册关键步骤修订前的活动版本和映射")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--actor")
    parser.add_argument("--action", choices=("check", "publish", "rollback"), default="check")
    args = parser.parse_args()
    if not args.db.is_file():
        parser.error("请指定已有题库文件")
    if args.action != "check" and not (args.actor or "").strip():
        parser.error("写入操作须指定 --actor")
    if args.action == "rollback":
        print(rollback(args.db, args.actor))
        return
    candidate = build(load_active_release(args.db))
    print(candidate.release_id, candidate.content_hash)
    if args.action == "publish":
        print("继承判定点关联", publish(args.db, candidate, args.actor))


if __name__ == "__main__":
    main()
