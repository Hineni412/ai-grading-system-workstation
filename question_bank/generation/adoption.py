"""Bind a checked draft to the bank's governed tags and unscored evidence."""
import json

from question_bank.current_knowledge import CurrentFineTermResolver, CurrentKnowledgeResolver
from question_bank.models.question import QuestionCreate
from question_bank.models.tag_schema import TagAnalysis
from question_bank.services.duplicate_analysis_copy_service import (
    content_index_lookup, ensure_content_index, exact_question_key, upsert_content_index,
)
from question_bank.services.question_write_service import QuestionBankWriteService
from question_bank.services.standard_difficulty import build_part_records, summarize_parts
from question_bank.solution_evidence.contracts import QuestionSolutionEvidence
from question_bank.solution_evidence.repository import SolutionEvidenceRepository
from question_bank.training_criteria.analysis import question_content_hash
from . import figures
from .board import Conflict, bump, card, row, version
from .training import INSTRUCTIONS, bank_material, distractor_labels, material
from .weduboard import compact, messages, safe_text, unresolved


def analysis_prompt(q, training_context=None, image=None):
    data = material(q)
    # Legacy plans still need an identical message hash for local recovery.
    if training_context is not None:
        data.update(training_context=training_context, distractor_labels=distractor_labels(q))
    return messages(
        "你负责数学题的 A 题目分析。只读题面数据，重新核对实际考法。只输出 JSON 对象，含 tags 和 parts。"
        "tags 按 TagAnalysis 提供 method_tags、thought_tags、ability_tags、math_model_tags、special_type_tags 字符串数组，"
        "reason 为分析依据。tags.part_features 为逐小问难度特征数组，逐项给出与 parts 一致的 part_id、part_label 和各项特征。"
        "solo（1 单点/2 多点/3 关联/4 拓展抽象）、reasoning（0 直接识别或代公式/"
        "1 三步以内推理或转化/2 超过三步或多次连续转化）、computation"
        "（0 无或口算/1 常规数值或简单符号运算/2 复杂符号运算）、context"
        "（0 无情境/1 熟悉生活情境/2 陌生、科学跨学科、数学文化或新定义情境）、"
        "context_kind（无情境/生活情境/科学跨学科/数学文化/新定义）、hidden"
        "（0 条件直接给出/1 一次转化或一个隐含条件/2 需辅助构造或多个隐含条件）、"
        "cases（0 不分类/1 两种情况/2 三种及以上或需判断存在性）、param_dynamic"
        "（0 否/1 含参数或动点）、trap（0/1）、knowledge（0 一个知识点/1 两个/"
        "2 三个及以上），全部给完后给一句 evidence。整题难度由程序合成，不另报 difficulty。"
        "parts 按小问给出无分判定资料数组，禁止设置分值。"
        "每项含 part_id,label,response_mode(选填判断用 exact_objective，解答用 process_required),canonical_answer,"
        "accepted_forms[],full_answer,proof_obligations[],visual_requirements[],deduction_policy[],"
        "allow_alternative_methods 布尔值，evidence_points 数组。每点含 evidence_point_id,step_index(从1开始),"
        "target,justification,answer_anchor,observable_evidence,depends_on[],fine_term_links 空数组,equivalent_rules[],counterexamples[]。"
        + (INSTRUCTIONS if training_context is not None else ""),
        safe_text(compact(data)), image)


def link_candidates(resolver, q, parts):
    """Offer a bounded selection from this release. Only the model selects links."""
    def pairs(text):
        return set(zip(text, text[1:]))

    context = pairs(" ".join([q["stem"], *q["knowledgePoints"], *(
        str(p["target"]) for part in parts for p in part["evidence_points"])]))
    def rank(name):
        return len(pairs(name) & context) + 2 * len(pairs(name.split("｜")[-1]) & context)
    ranked = [(rank(name), name) for name in resolver.current.unambiguous_term_names]
    return [name for score, name in sorted(ranked, reverse=True)[:32] if score]


def links_prompt(q, parts, candidates):
    return messages(
        "你负责数学题的 B 补关联。只输出 JSON 对象，links 为数组。逐判定点提供 evidence_point_id、"
        "term（从 candidates 中逐字选择完整教材细项知识名称）、role（direct 或 supporting_prerequisite）。"
        "无可靠对应时留空数组，禁止杜撰编号。",
        safe_text(compact({"question": material(q), "parts": parts, "candidates": candidates})))


def validate_analysis(resolver, q, analysis):
    parts = analysis["parts"]
    if not isinstance(parts, list) or not 1 <= len(parts) <= 30:
        raise ValueError("缺少小问")
    tags = TagAnalysis.from_dict(analysis["tags"])
    if (not tags.reason or tags.part_feature_issues or
            [item["part_id"] for item in tags.part_features] != [part["part_id"] for part in parts]
            or not all(item["evidence"] for item in tags.part_features)):
        raise ValueError("题目分析缺少逐小问的难度依据")
    score = summarize_parts(build_part_records(tags.part_features))
    if score is None:
        raise ValueError("无法合成整题难度")
    points = {}
    for part in parts:
        for point in part["evidence_points"]:
            point["fine_term_links"] = []
            if point["evidence_point_id"] in points:
                raise ValueError("判定点编号重复")
            points[point["evidence_point_id"]] = point
    data = dict(schema_version="question-solution-evidence-v2", question_id=1, parts=parts,
                auxiliary_rules=[], rationale=tags.reason, confidence=tags.confidence)
    evidence(data, 1, material(q), resolver)
    return tags, score, data, points


def resolve_analysis(resolver, q, validated, links, candidates):
    tags, score, data, points = validated
    for link in links["links"]:
        if link["term"] not in candidates:
            continue
        target = points.get(link["evidence_point_id"])
        term = resolver.current.canonical_term(link["term"])
        if target and term and resolver.resolve(term[0]).status == "resolved":
            target["fine_term_links"].append(dict(fine_term_id=term[0], fine_term_name=term[1], role=link["role"]))
    evidence(data, 1, material(q), resolver)
    pending = not all(any(t["role"] == "direct" for t in point["fine_term_links"]) for point in points.values())
    return dict(tags={**tags.to_dict(), "difficulty": round(max(1, min(10, score)), 1)},
                evidence=data, pending=pending, standard=resolver.release_id)


def evidence(payload, number, question, resolver):
    return QuestionSolutionEvidence.from_model_dict({**payload, "question_id": number}, question_id=number,
             source_content_hash=question_content_hash(question), resolver=resolver)


def identity(board, db, q):
    key = exact_question_key(bank_material(q), data_root=board.root)
    if not key:
        raise ValueError("请检查题目内容或配图")
    return key, content_index_lookup(db, [key], data_root=board.root).get(key)


def publish(board, key, expected, model):
    with board.tx(publish=True) as db:
        c = card(db, key, expected)
        if c["published"]:
            if c["published"] != expected or not c["question_id"]:
                raise Conflict("这份题面已归档，请打开最新版本")
            row(db, "SELECT id FROM questions WHERE id=? AND is_deleted=0", c["question_id"])
            return {"id": c["question_id"]}
        if not c["reviewed"] or c["version"] != c["head"]:
            raise Conflict("请先核对当前版本")
        q = version(db, c["node_id"], expected)
        check = row(db, """SELECT a.result,a.run_id,r.plan FROM generation_checks a JOIN generation_runs r
            ON a.run_id=r.id WHERE a.node_id=? AND a.version=?""", c["node_id"], expected)
        result = json.loads(check["result"])
        plan = json.loads(check["plan"])
        figures.ensure_ready(board.root, q)
        if (not result["passed"] or unresolved(q) or not model
                or plan["model"] != model):
            raise Conflict("复核未通过、模型已变更或缺图，暂不能入库")
        resolver = CurrentFineTermResolver(CurrentKnowledgeResolver.from_connection(db))
        if resolver.release_id != result["standard"]:
            raise Conflict("知识标准已变化，请按新标准重新分析")
        ensure_content_index(db, data_root=board.root)
        signature, matched = identity(board, db, q)
        if matched:
            return {"duplicate": matched}
        data = bank_material(q)
        service = QuestionBankWriteService(board.path, data_root=board.root)
        qid = service.insert_in_transaction(db, QuestionCreate(question_number="AI-" + c["node_id"][:10], **data))
        db.execute("UPDATE questions SET origin_type='ai_variant' WHERE id=?", (qid,))
        upsert_content_index(db, question_id=qid, key=signature)
        stored = row(db, "SELECT question_text,question_type,answer_text FROM questions WHERE id=?", qid)
        bound = evidence(result["evidence"], qid, stored, resolver)
        SolutionEvidenceRepository(board.path, data_root=board.root).save(
            bound, source_kind="combined_model", source_reference="generation:" + check["run_id"],
            created_by="question_generation", graph_release_id=result["standard"] or None, connection=db)
        with service.tag_analysis_batch(connection=db):
            if not service.save_tag_analysis(qid, TagAnalysis.from_dict(result["tags"]), model_name=plan.get("models", {}).get("general", model)):
                raise Conflict("题目标注未能保存")
        db.execute("UPDATE lineage_nodes SET question_id=?,published=? WHERE id=?", (qid, expected, c["node_id"]))
        db.execute("UPDATE generation_board_cards SET state='bank' WHERE id=?", (key,))
        db.execute("INSERT INTO generation_publications(node_id,version,question_id) VALUES(?,?,?)",
                   (c["node_id"], expected, qid))
        bump(db)
        return {"id": qid}
