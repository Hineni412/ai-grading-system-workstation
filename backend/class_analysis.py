"""错因整理与个人报告共用的错因保存、读取和统计。"""

from __future__ import annotations

import json
import logging
import os
import threading
from collections.abc import Callable, Iterable
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from datetime import datetime
from pathlib import Path
from typing import Any

from backend.error_causes import CAUSE_KIND_CATEGORIES, normalize_cause_category
from backend import cause_catalog
from backend.cause_quality import generic_cause, introduces_notation
from backend.jobs.manager import (
    ActiveJobExistsError,
    JobContext,
    JobManager,
)
from backend.jobs.store import JobRecord
from backend.llm.structured_output import STRING, STRINGS, array_of, object_schema, strict_format
from backend.repositories.access import GradingRepositoryAccess, as_grading_repositories

LOGGER = logging.getLogger(__name__)

from backend.report_results import (
    resolve_result_state,
)

CLASS_ANALYSIS_JOB_TYPE = "class_analysis_generate"
CLASS_ANALYSIS_STATE_DIRNAME = ".class_analysis"
CLASS_ANALYSIS_REPORT_KEY = "class:session"
NARRATIVE_CACHE_DIRNAME = ".analysis_narrative_cache"
CAUSE_KINDS = frozenset(CAUSE_KIND_CATEGORIES) | {"carry_forward", "review"}

CAUSE_ANALYSIS_PROMPT = """你是数学教师，依据本场考试的题目、参考解答、已有作答证据与批语整理失分情况，不重新评分。
evidence 的每个 id 代表相同的批语、作答及前问证据组合，不是学生身份。批语是解释来源，不是不可质疑的事实。
先看 question_text、reference_analysis 与 canonical_answer，再对照 rubric 和作答；只用现有证据，缺资料应明确待核对，不重新识别图片。
每组分为 kind：
error：作答支持的数学或单位错误。只描述可观察的错误，不猜粗心、态度、不会某知识。
process：未写依据、关键推导未展示、未完成求解等过程缺项，与数学错误分开。
response_state：未作答、全部作废无有效内容、仅无关作答；不能依据低分或默认字段猜空白。
carry_forward：沿用前问错误量，当前关系在该输入下成立。必须给出该证据 previous_answers 中的 source_question_id。若另有独立新错，可另列 error，不能把每个受影响步骤重复归错。
review：字迹辨认、标准与参考解答冲突、等价形式争议、证据不足等需要核对的具体问题。仅确认分数不消除辨认疑点；teacher_comment 明确核实或更正作答时，以教师说明为准，不再用旧识别或旧批语推翻已核实内容。
error 的 category 只能是概念理解、计算与化简、审题与条件、方法与思路。
process 的 category 只能是过程与依据、书写与规范。
response_state 的 category 固定为未作答。carry_forward 和 review 的 category 固定为 null。
仅 carry_forward 填前问的 source_question_id，其余类型的 source_question_id 固定为 null。
概念理解：概念、定义、公式、定理本身的理解或记忆有误。
计算与化简：运算、符号、通分约分、结果没化到最简等。
审题与条件：读错题意、漏用条件、读图或单位有误、多选漏选。
方法与思路：选错方法、缺辅助线、漏分类讨论、不会建立模型。
过程与依据：关键步骤或理由没写、推理断裂、未完成求解。
书写与规范：可以确认的答句、单位标注、格式等书写要求缺项。字迹辨认不清归 review。
未作答：空白、全部作废、只有无关内容。
evidence 带 failed_steps 时，每个元素是一处独立扣分的评分步骤，附该步要求（core_goal）和阅卷扣分说明，并有自己的 id。error 与 process 组逐步引用这些步骤 id：每个步骤只按它自己的扣分说明和作答判断，不把其他步骤的问题归到这一步；同一步骤可进入多个组。response_state、review 与 carry_forward 可引用整条证据 id。没有 failed_steps 的证据照旧引用整条证据 id。
有 standard_causes 时，先对照定义、排除条件和适用步骤。有充分证据且语义一致才复用该项的 name 作为 reason，照抄其 kind 和 category。仍需写本题的具体表现，不能只凭相同答案猜测同一错因。
再看 reserve_causes 中的备选词。仅在同一大类、符合定义与适用步骤且不触及排除条件时沿用 name，别名也写为规范名。备选只作建议，不能据词条反推作答。没有匹配就独立判断。不要输出编号。
其次参考 known_patterns 中本题或本场已有的名称。同义才复用，确实不同的错法可新命名，不能确定就留待核对。候选名称不改变评分。
先逐步核实证据，最后按老师要讲的纠正方法检查所有组。reason 是老师扫读的共性错误，manifestation 单独写每种表现。只换语序、具体系数、字母、正误结果或项的位置，不另起名字。例如“回代求值过程未展示”和“未展示回代求值过程”统一写“未展示回代求值过程”。相减时算错常数或系数可共用“方程相减计算出错”，具体算错哪一项放 manifestation。相减顺序不一致需另讲，单列。
不同教学环节要分开。未完成消元、已消元未求值、未回代、已得两值但没写回代过程，不能统称“未完成方程组求解”。同一操作中漏项与漏变号也分开。已有明确观察时保留观察，只有原因无法判断时才把原因留待核对。
最后核对整条证据和各步骤。未作答、全部作废或仅无关作答只列 response_state，不再给这条证据及其任何步骤分配 error、process 或 carry_forward。无法确认是否有有效作答只列 review。沿用前错的影响不再算独立新错。
先定位有作答依据的独立偏差，再问换掉题号、字母、数值和情境后，学生要改正的操作或条件是否仍相同。相同就用同一 reason，保留能区分错法的动作和偏差。不要照抄大类、题干或只写“计算错误”“步骤不完整”。
例如“常数换边仍保留原符号”和“含未知数的项移到等号另一边没变号”都可叫“移项未变号”。“去括号漏变号”需要改正的操作不同，另列一组。manifestation 指明本题实际写法与要求的差异或缺少的具体依据，不重复组名，不补造笔迹。
reason 为可复用的规范名称，例如“选错目标量的组成部分”；manifestation 为本题具体表现，例如“求绳长时多加水平边”。同一规范错因的不同表现用相同 reason 分别列组，系统合并人数并保留表现。
每个有分歧的方面单独处理；一份可以同时有过程缺项、确定错误与待核对项。不得用不确定猜测填满数学错因。
判断边界：只写直角结论没证明是 process；先假设待证直角再据此论证才是循环论证。停在12x=28是未完成求解，算出x=2才是计算错。
28/12与7/3等价，是否必须化简属于书写要求；参考解答也未展开平方时，不把未展开直接判为数学错误。已改正并保留的最终答案不能仍算成旧的划去答案。
绳长中多加一段与替错一段可共用规范名称，但 manifestation 必须区分。沿用前问错误绳长后运算自洽，不再推断不会勾股定理。
没有作答过程时，不从选项或错误数字推测具体认知错因；保留可观察的选答表现，并归 review 的“过程原因未明”。
肯定表述不成为错因；全部证据只支持正确、且没有任何待核对方面时放 positive_ids。整条不足以整理的放 uncertain_ids，遗漏项也由系统保留待核对。
仅返回 JSON：{"groups":[{"kind":"error","category":"计算与化简","reason":"规范错因","manifestation":"本题证据支持的具体表现","evidence_ids":["E1"],"source_question_id":null}],"positive_ids":[],"uncertain_ids":[]}。
覆盖全部输入 id（带 failed_steps 的证据以其步骤 id 计），只用输入 id；同一 id 可在多个组，但 positive_ids、uncertain_ids 与组成员互斥。不要输出人数、姓名、分数或评分调整；人数由系统去重。
"""

CAUSE_NAME_MERGE_PROMPT = """你是数学教师，负责统一一场考试里各题刚整理出的错法名称。
fresh 是本场各题新起的规范错因名（reason），library 是题库和本场已有的名称。
只做一件事：找出 fresh 里与 library 或其他 fresh 项同义的名称，把它们并到一个名称上。
规则：同一 category 内才能合并；优先并到 library 里已有的名称；两个 fresh 同义时并到更通用、更规范的那个；表现不同但本质相同的错法应合并，只是场景不同的不同错法不要合并；拿不准就不合并。
忽略题号、数值、字母和情境，核对要纠正的操作和偏差都相同才合并。“等式换边忘记变号”可并到“移项未变号”。不能与“去括号漏变号”合并，也不能把“计算错误”与某种具体错法互换。只用输入中已有的完整名称。
先逐项检查跨题语序和近义词。“未展示回代求值过程”和“回代求值过程未展示”应合并。看 fresh 的具体表现和 library 的定义、排除条件、适用题号，优先标准，其次备选。某个名字在多题使用时必须每题都符合，不能一词多义强行合并。未写过程和没有求出结果、消元和回代、漏项和符号错分别保留。不得把多个明确错误降为同一个笼统上位词。
仅返回 JSON：{"merges":[{"from":"被合并的 fresh 名称","to":"保留的名称"}]}。没有可合并的返回 {"merges":[]}。
"""

FILL_ANSWER_ALIAS_PROMPT = """本题是填空题。除上面的字段外，在同一个 JSON 里再返回 same_answer_ids：把 student_answer 只是写法不同、写的是同一个答案的证据 id 放进同一组，例如“不同”与“不相同”、“平行”与“互相平行”，或只差标点、空格、全角半角、记号写法（如 ½ 与 1/2、x² 与 x^2）。数值、符号、单位、范围不同，多写或少写内容，或者等值但形式不同的式子（如 2/4 与 1/2、0.5 与 1/2）都不能放进同一组；拿不准就不合并。每组至少 2 个 id，只用 evidence 的整条 id（E 开头、不带 .S），一个 id 最多出现在一组；没有可合并的写法时返回 "same_answer_ids":[]。这个字段只用于合并作答分布的显示，不影响 groups、positive_ids、uncertain_ids 的整理。"""


def _cause_response_format(qtype: str) -> dict[str, Any]:
    from backend.error_patterns import FILL_TYPES

    null = {"type": "null"}
    category_schemas = {
        kind: {"type": "string", "enum": sorted(categories)}
        for kind, categories in CAUSE_KIND_CATEGORIES.items()
    }
    group_schemas = [
        object_schema(
            kind={"type": "string", "enum": [kind]},
            category=category_schemas.get(kind, null),
            reason=STRING,
            manifestation=STRING,
            evidence_ids=STRINGS,
            source_question_id=STRING if kind == "carry_forward" else null,
        )
        for kind in sorted(CAUSE_KINDS)
    ]
    fields = dict(groups=array_of({"anyOf": group_schemas}), positive_ids=STRINGS, uncertain_ids=STRINGS)
    if qtype in FILL_TYPES:
        fields["same_answer_ids"] = array_of(STRINGS)
    return strict_format("cause_groups", **fields)


def cause_analysis_prompt(source: dict[str, Any], qtype: str = "") -> str:
    """整题整理请求文本；填空题在同一次请求里顺带归并同义作答写法。"""
    from backend.error_patterns import FILL_TYPES

    prompt = CAUSE_ANALYSIS_PROMPT
    if qtype in FILL_TYPES:
        prompt += "\n" + FILL_ANSWER_ALIAS_PROMPT
    return prompt + "\n" + json.dumps(source, ensure_ascii=False)


def _cause_text(record: Any) -> str:
    from backend.error_causes import clean_cause_text

    parts = []
    seen = set()
    for label, value in (("扣分理由", record.deduction_reason), ("错因", record.error_summary),
                         ("错误类别", record.error_category), ("教师批语", record.teacher_comment)):
        text = clean_cause_text(value)
        if text and text not in seen:
            seen.add(text)
            parts.append(f"{label}：{text}")
    return "\n".join(parts) or "未记录具体错因"


def assemble_cause_data(db: Any, session_id: int, *, data_root: Path | None = None, include_markup: bool = True) -> Any:
    """复用成绩快照、作答文字和已绑定题目，跳过报告图片与题库回填。"""
    from backend.session_analysis import (
        assemble_session_analysis,
        enrich_personal_questions,
    )
    repositories = as_grading_repositories(db)
    data = assemble_session_analysis(repositories, session_id, data_root=data_root,
                                     page_only=True, include_answer_evidence=True)
    enrich_personal_questions(repositories, data, data_root, include_images=False, include_markup=include_markup)
    return data


def _cause_rubric(data: Any, question_id: str) -> dict[str, Any]:
    from backend.session_analysis import parent_question_id
    allowed = {"question_id", "question_type", "part_id", "max_score", "stem_summary", "question_text",
               "text", "parts", "deduction_policy", "proof_obligations", "steps", "canonical_answer",
               "step_id", "description", "evidence", "evidence_required", "score", "points",
               "deduction_rules", "answer_only", "final_answer_required", "equivalent_answers",
               "part_score", "step_score", "core_goal", "required_elements", "allow_alternative_methods",
               "presentation_rules", "rule_id", "rule", "max_deduction", "require_final_answer",
               "answer_only_max_score", "response_mode", "accepted_forms", "answer"}

    def project(value: Any) -> Any:
        if isinstance(value, dict):
            return {key: project(item) for key, item in value.items() if key in allowed}
        if isinstance(value, list):
            return [project(item) for item in value]
        return value

    return {key: value for q in data.rubric.get("questions", []) if isinstance(q, dict)
            and parent_question_id(str(q.get("question_id") or "")) == parent_question_id(question_id)
            for key, value in project(q).items()}


def _rubric_step_lookup(
    steps: list[dict[str, Any]], step_id: Any, part_id: Any,
) -> dict[str, Any] | None:
    """按 step_id 定位评分步骤；双方都带 part_id 时还必须相同。"""
    for step in steps:
        if str(step.get("step_id") or "") != str(step_id or ""):
            continue
        if part_id and step.get("part_id") and str(step["part_id"]) != str(part_id):
            continue
        return step
    return None


def _cause_evidence(student: Any, record: Any, data: Any = None, *, by_step: bool = True,
                    previous: list[Any] | None = None, steps: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    from backend.error_causes import clean_cause_text
    if previous is None:
        from backend.session_analysis import natural_question_order, parent_question_id
        parent = parent_question_id(record.question_id)
        siblings = {item.question_id: item for item in student.records
                    if parent_question_id(item.question_id) == parent}
        order = natural_question_order(siblings)
        previous = [siblings[qid] for qid in order[:order.index(record.question_id)]]
    evidence = {
        "text": _cause_text(record), "student_answer": record.student_answer,
        "evidence_steps": record.evidence_steps, "missing_steps": record.missing_steps,
        "teacher_confirmed": record.teacher_confirmed,
        "previous_answers": [{"question_id": item.question_id, "student_answer": item.student_answer,
                              "text": _cause_text(item), "evidence_steps": item.evidence_steps}
                             for item in previous],
    }
    teacher_comment = clean_cause_text(getattr(record, "teacher_comment", None))
    if getattr(record, "answer_state", ""):
        evidence["answer_state"] = record.answer_state
    if record.teacher_confirmed and teacher_comment:
        evidence["teacher_comment"] = teacher_comment
    rubric = getattr(data, "rubric", None)
    if by_step and getattr(record, "failed_steps", None) and isinstance(rubric, dict):
        if steps is None:
            from backend.scan_grading.solution_answer_guard import rubric_scoring_unit_steps
            steps = rubric_scoring_unit_steps(rubric, record.question_id)
        units = []
        for failed in record.failed_steps:
            step = _rubric_step_lookup(steps, failed.get("step_id"), failed.get("part_id"))
            if step is None:
                continue
            unit = dict(failed)
            if step.get("core_goal") is not None:
                unit["core_goal"] = step["core_goal"]
            if step.get("step_score") is not None:
                unit["step_score"] = step["step_score"]
            units.append(unit)
        if units:
            evidence["failed_steps"] = units
    return evidence


def _evidence_key(evidence: dict[str, Any]) -> str:
    item = {key: value for key, value in evidence.items() if key != "id"}
    if isinstance(item.get("failed_steps"), list):
        item["failed_steps"] = [
            {key: value for key, value in step.items() if key != "id"}
            if isinstance(step, dict) else step
            for step in item["failed_steps"]
        ]
    return json.dumps(item, ensure_ascii=False, sort_keys=True)




def _merge_known_patterns(*groups: Any) -> list[dict[str, Any]]:
    """合并多个来源的已知错法名，按大类和名称去重，控制提示词长度。"""
    merged: dict[tuple[str, str], dict[str, Any]] = {}
    for group in groups:
        for item in group or []:
            if not isinstance(item, dict):
                continue
            reason = str(item.get("reason") or "").strip()
            key = (str(item.get("category") or ""), reason)
            if reason and key not in merged and not generic_cause(reason):
                merged[key] = {
                    "reason": reason,
                    "category": item.get("category"),
                    "scope": str(item.get("scope") or "以往整理"),
                }
            if len(merged) >= 20:
                return list(merged.values())
    return list(merged.values())


def _numbered_evidence(item: dict[str, Any], index: int) -> dict[str, Any]:
    """证据 id 为 E{n}；独立扣分步骤单元为 E{n}.S{k}，供模型逐步引用。"""
    evidence_id = f"E{index}"
    entry = {"id": evidence_id, **item}
    steps = entry.get("failed_steps")
    if isinstance(steps, list) and steps:
        entry["failed_steps"] = [
            {**unit, "id": f"{evidence_id}.S{step_index}"} if isinstance(unit, dict) else unit
            for step_index, unit in enumerate(steps, start=1)
        ]
    return entry


def build_cause_inputs(
    data: Any, *, known_patterns: dict[str, Any] | None = None, by_step: bool = True,
    question_ids: set[str] | None = None,
) -> list[dict[str, Any]]:
    """全场共用逐题输入；只有批语、作答及前问证据都相同才合并，不发送身份。

    by_step 为兼容判定保留 False 口径（v3 输入形状）：不带 failed_steps。
    """
    from backend.scan_grading.solution_answer_guard import rubric_scoring_unit_steps
    from backend.session_analysis import natural_question_order, parent_question_id

    patterns = known_patterns or {}
    shared = patterns.get("shared") or []
    by_question = patterns.get("questions") or {}
    evidence: dict[str, dict[str, dict[str, Any]]] = {}
    rubric = getattr(data, "rubric", None)
    parent_by_question: dict[str, str] = {}
    steps_by_question: dict[str, list[dict[str, Any]]] = {}
    for student in data.students:
        siblings_by_parent: dict[str, dict[str, Any]] = {}
        for record in student.records:
            qid = record.question_id
            if qid not in parent_by_question:
                parent_by_question[qid] = parent_question_id(qid)
            siblings_by_parent.setdefault(parent_by_question[qid], {})[qid] = record
        ordered_siblings: dict[str, list[str]] = {}
        for record in student.records:
            qid = record.question_id
            if (question_ids is not None and qid not in question_ids) or not record.lost:
                continue
            if getattr(record, "teacher_step_reviewed", False) and not record.failed_steps:
                continue
            parent = parent_by_question[qid]
            siblings = siblings_by_parent[parent]
            if parent not in ordered_siblings:
                ordered_siblings[parent] = natural_question_order(siblings)
            order = ordered_siblings[parent]
            previous = [siblings[earlier] for earlier in order[:order.index(qid)]]
            if by_step and getattr(record, "failed_steps", None) and isinstance(rubric, dict) and qid not in steps_by_question:
                steps_by_question[qid] = rubric_scoring_unit_steps(rubric, qid)
            item = _cause_evidence(student, record, data, by_step=by_step,
                                   previous=previous, steps=steps_by_question.get(qid))
            evidence.setdefault(qid, {})[_evidence_key(item)] = item

    return [{
        "question_id": info.question_id, "max_score": info.max_score,
        "stem_summary": info.stem_summary, "canonical_answer": info.canonical_answer,
        "question_text": info.question_text, "reference_analysis": info.reference_analysis,
        "rubric": _cause_rubric(data, info.question_id),
        **({"standard_causes": choices}
           if (choices := (patterns.get("standards") or {}).get(info.question_id)) else {}),
        **({"reserve_causes": suggestions}
           if (suggestions := (patterns.get("reserves") or {}).get(info.question_id)) else {}),
        "evidence": [_numbered_evidence(item, index) for index, (_key, item) in
                     enumerate(sorted(evidence[info.question_id].items()), start=1)],
        "known_patterns": _merge_known_patterns(
            by_question.get(parent_question_id(info.question_id)), shared,
        ),
    } for info in data.questions if evidence.get(info.question_id)]


def display_cause_inputs(data: Any, state: Any, *, question_ids: set[str] | None = None) -> list[dict[str, Any]]:
    """读取沿用已保存输入；只有旧结果缺少输入时补对应题的作答投影。"""
    stored = ((state or {}).get("cause_analysis") or {}).get("questions") or {}
    inputs = {qid: source for qid, saved in stored.items()
              if isinstance(source := (saved or {}).get("input"), dict) and source.get("evidence")}
    eligible = {
        record.question_id for student in data.students for record in student.records
        if record.lost and not (record.teacher_step_reviewed and not record.failed_steps)
    }
    missing = {
        qid for qid in eligible if (question_ids is None or qid in question_ids)
        and isinstance((stored.get(qid) or {}).get("result"), dict)
        and qid not in inputs
    }
    fallback = {source["question_id"]: source for source in build_cause_inputs(data, question_ids=missing)} if missing else {}
    return [
        inputs.get(info.question_id) or fallback.get(info.question_id)
        or {"question_id": info.question_id, "evidence": []}
        for info in data.questions if info.question_id in eligible
    ]


def known_cause_patterns(
    store: Any, question_bank_db_path: Path | None, session_id: int, *,
    state: dict[str, Any] | None = None,
    rubric: dict[str, Any] | None = None,
    bank_context: dict[str, Any] | None = None,
    confirmed_by_bank: dict[int, list[dict[str, Any]]] | None = None,
) -> dict[str, Any]:
    """整理时可复用的错法名：本场其他题已整理的（shared）+ 跨场次同题的（questions）。"""
    from backend.session_analysis import parent_question_id

    def usable_groups(state: Any) -> Iterable[dict[str, Any]]:
        stored = (((state or {}).get("cause_analysis") or {}).get("questions")) or {}
        for entry in stored.values():
            for group in ((entry.get("result") or {}).get("groups") or []):
                if isinstance(group, dict) and group.get("kind") in CAUSE_KIND_CATEGORIES:
                    yield group

    if state is None:
        state = store.load(session_id) or {}
    shared: dict[tuple[str, str], dict[str, Any]] = {}
    for group in usable_groups(state):
        reason = str(group.get("reason") or "").strip()
        if reason:
            shared.setdefault((str(group.get("category") or ""), reason), {
                "reason": reason, "category": group.get("category"), "scope": "本场已整理",
            })
    questions: dict[str, dict[tuple[str, str], dict[str, Any]]] = {}

    def collect(parent: str, reason: Any, category: Any, scope: str) -> None:
        text = str(reason or "").strip()
        if text:
            questions.setdefault(parent, {}).setdefault((str(category or ""), text), {
                "reason": text, "category": category, "scope": scope,
            })

    from backend.error_patterns import (
        answer_pattern_map,
        bank_confirmed_triggers,
        option_analysis_entries,
        session_bank_context,
    )

    # 本场候选库（选项诊断 + 填空错误答案）也作为可复用名称进入提示词。
    for parent, bucket in answer_pattern_map(state).items():
        for answer, item in bucket.items():
            if str(answer).startswith("_") or not isinstance(item, dict):
                continue
            collect(parent, item.get("pattern"), item.get("category"), "本题候选")
    for qid, entry in option_analysis_entries(state).items():
        for item in (entry.get("analysis") or {}).values():
            if isinstance(item, dict):
                collect(parent_question_id(str(qid)), item.get("pattern"),
                        item.get("category"), "本题候选")
    if bank_context is None:
        bank_context = session_bank_context(question_bank_db_path, session_id)
    if confirmed_by_bank is None:
        confirmed_by_bank = bank_confirmed_triggers(
            question_bank_path=question_bank_db_path,
            question_ids=sorted({bid for ctx in bank_context.values() for bid in ctx["bank_ids"]}),
        )
    from question_bank.services.error_pattern_service import preferred_active_patterns

    for parent, ctx in bank_context.items():
        for bank_id in ctx["bank_ids"]:
            for row in preferred_active_patterns(confirmed_by_bank.get(bank_id) or []):
                collect(parent, row.get("pattern"), row.get("category"), "题库已有")
        for other_sid, other_parent in set(ctx["linked"]):
            other = store.load(other_sid)
            stored = (((other or {}).get("cause_analysis") or {}).get("questions")) or {}
            for qid, entry in stored.items():
                if parent_question_id(qid) != other_parent:
                    continue
                for group in (entry.get("result") or {}).get("groups") or []:
                    if isinstance(group, dict) and group.get("kind") in CAUSE_KIND_CATEGORIES:
                        collect(parent, group.get("reason"), group.get("category"), "同题以往整理")
            # 关联场次的选项诊断与填空错法同样可复用名称。
            for item in (answer_pattern_map(other).get(other_parent) or {}).values():
                if isinstance(item, dict):
                    collect(parent, item.get("pattern"), item.get("category"), "同题以往整理")
            for qid, entry in option_analysis_entries(other).items():
                if parent_question_id(str(qid)) != other_parent:
                    continue
                for item in (entry.get("analysis") or {}).values():
                    if isinstance(item, dict):
                        collect(parent, item.get("pattern"), item.get("category"), "同题以往整理")
    reserves = {}
    if rubric:
        from backend.cause_curation import reserve_candidates
        try:
            reserves = reserve_candidates(store, session_id, rubric)
        except (OSError, ValueError, TypeError, AttributeError, KeyError):
            LOGGER.warning("备选错因资料不可用，本次不提供备选建议")
    return {
        "standards": cause_catalog.session_candidates(question_bank_db_path, session_id, rubric) if rubric else {},
        "reserves": reserves,
        "shared": list(shared.values()),
        "questions": {key: list(items.values()) for key, items in questions.items()},
    }


def _step_units(source: dict[str, Any]) -> dict[str, tuple[str, dict[str, Any]]]:
    """{单元 id: (所属证据 id, 单元)}：按步骤拆分产生的可引用单元。"""
    units: dict[str, tuple[str, dict[str, Any]]] = {}
    for item in source.get("evidence") or []:
        for unit in item.get("failed_steps") or []:
            if isinstance(unit, dict) and isinstance(unit.get("id"), str) and unit["id"]:
                units[unit["id"]] = (item["id"], unit)
    return units


def _review_response_conflicts(groups, meta, units_by_evidence, evidence, issues):
    """作答状态和独立失分互斥。只隔离冲突成员，保留同组其他人的真实错因。"""
    def leaves(member):
        return set(units_by_evidence.get(member) or [member])

    state, diagnosis = set(), set()
    for (kind, _, _), variants in groups.items():
        if kind not in {"response_state", "error", "process", "carry_forward"}:
            continue
        target = state if kind == "response_state" else diagnosis
        for members in variants.values():
            for member in members:
                target.update(leaves(member))
    definite = {item["id"] for item in evidence.values()
                if item.get("answer_state") in {"blank", "discarded_only", "blank_or_no_valid_work"}}
    for member in definite:
        state.update(leaves(member))
    conflict = state & diagnosis
    if not conflict:
        return
    issues.append({"type": "response_state_conflict", "evidence_ids": sorted(conflict)})
    review = ("review", None, "作答状态与扣分归因冲突")
    pending = {}
    for key, variants in list(groups.items()):
        kind, _, reason = key
        if kind not in {"response_state", "error", "process", "carry_forward"}:
            continue
        for variant, members in list(variants.items()):
            for member in list(members):
                affected = leaves(member) & conflict
                if not affected or (kind == "response_state" and member.split(".")[0] in definite):
                    continue
                members.remove(member)
                members.update(leaves(member) - affected)
                pending.setdefault((f"{reason}｜{variant[0]}", None), set()).update(affected)
            if not members:
                del variants[variant]
        if not variants:
            del groups[key]
    for variant, members in pending.items():
        groups.setdefault(review, {}).setdefault(variant, set()).update(members)
    meta.setdefault(review, {"pattern_status": "candidate"})


def normalize_cause_result(payload: Any, source: dict[str, Any]) -> dict[str, Any]:
    """保存类型、大类、规范名称、本题表现与证据映射；人数不采纳模型输出。

    步骤单元 id（E{n}.S{k}）与整条证据 id（E{n}）都是合法引用；模型输出的
    step_id 一律忽略，步骤归属以单元引用为准。未被任何组/列表引用的单元
    自动归入待核对。
    """
    if not isinstance(payload, dict) or not isinstance(payload.get("groups"), list):
        raise ValueError("invalid cause classification")
    units = _step_units(source)
    units_by_evidence: dict[str, list[str]] = {}
    for unit_id, (evidence_id, _unit) in units.items():
        units_by_evidence.setdefault(evidence_id, []).append(unit_id)
    known = {item["id"] for item in source["evidence"]} | set(units)
    known_reasons = {
        (normalize_cause_category(item.get("category")), str(item.get("reason") or "").strip())
        for item in source.get("known_patterns") or []
        if isinstance(item, dict)
    }

    def ids(value: Any) -> set[str]:
        if not isinstance(value, list):
            raise ValueError("invalid evidence reference")
        return {item for item in value if isinstance(item, str) and item in known}

    groups: dict[tuple[str, str | None, str], dict[tuple[str, str | None], set[str]]] = {}
    meta: dict[tuple[str, str | None, str], dict[str, Any]] = {}
    issues: list[dict[str, Any]] = []
    standards = source.get("standard_causes") or []
    source_evidence = {item["id"]: item for item in source["evidence"]}

    def review_scope(field, invalid, label, description):
        # 词条的范围不适用，不等于这条观察没有价值。仍能按原步骤回看表现。
        issues.append({"type": field, "evidence_ids": sorted(invalid)})
        key = ("review", None, "错因词条与评分步骤不匹配")
        variant = (f"{label}｜{description.strip()}", None)
        groups.setdefault(key, {}).setdefault(variant, set()).update(invalid)
        meta[key] = {"pattern_status": "candidate"}

    for group in payload["groups"]:
        if not isinstance(group, dict) or not isinstance(group.get("reason"), str) or not group["reason"].strip():
            raise ValueError("invalid cause label")
        kind, manifestation = group.get("kind"), group.get("manifestation")
        if (
            not isinstance(kind, str) or kind not in CAUSE_KINDS
            or not isinstance(manifestation, str) or not manifestation.strip()
        ):
            raise ValueError("invalid cause kind or manifestation")
        members = ids(group.get("evidence_ids"))
        if not members:
            issues.append({"type": "unknown_evidence", "evidence_ids": []})
            continue
        category = None
        if kind in CAUSE_KIND_CATEGORIES:
            category = normalize_cause_category(group.get("category"))
            # 旧回执保留原大类和证据，只纠正书写规范组的类型。
            if kind == "error" and category == "书写与规范":
                kind = "process"
            if category not in CAUSE_KIND_CATEGORIES[kind]:
                issues.append({"type": "invalid_category", "evidence_ids": sorted(members)})
                continue
        previous_id = group.get("source_question_id")
        if kind == "carry_forward":
            valid = {key for key in members if isinstance(previous_id, str) and previous_id in {
                    item["question_id"]
                    for item in source_evidence[units.get(key, (key,))[0]].get("previous_answers", [])
                }}
            if valid != members:
                issues.append({"type": "invalid_previous", "evidence_ids": sorted(members - valid)})
                members = valid
        elif previous_id is not None:
            issues.append({"type": "unexpected_previous", "evidence_ids": sorted(members)})
            continue
        if members:
            reason = group["reason"].strip()
            standard = cause_catalog.resolve_name(standards, category, reason) if category else None
            if standard and standard.get("step_ids"):
                eligible = {key for key in members if key in units
                            and units[key][1].get("step_id") in standard["step_ids"]}
                if not units:
                    # 没有步骤的旧观察仍可保留名称，不把它升级成某一步的证据。
                    standard = None
                elif eligible != members:
                    review_scope("wrong_standard_step", members - eligible, standard["name"], manifestation)
                    members = eligible
                    if not members:
                        continue
            if standard:
                reason = standard["name"]
            elif (suggestion := cause_catalog.resolve_name(source.get("reserve_causes") or [], category, reason)):
                # 只统一名称，不建立已审核的备选关联，也不改变评分或证据。
                if not suggestion.get("step_ids") or all(
                    key in units and units[key][1].get("step_id") in suggestion["step_ids"] for key in members
                ):
                    reason = suggestion["name"]
                elif cause_catalog.is_code(reason):
                    review_scope("wrong_reserve_step", members, suggestion["name"], manifestation)
                    continue
            elif cause_catalog.is_code(reason):
                issues.append({"type": "invalid_standard", "evidence_ids": sorted(members)})
                continue
            key = (kind, category, reason)
            groups.setdefault(key, {}).setdefault(
                (manifestation.strip(), previous_id), set()).update(members)
            meta.setdefault(key, {
                **({"standard_cause_id": standard["id"]} if standard else {}),
                "pattern_status": "existing" if standard or (category, reason) in known_reasons else "candidate",
            })
    _review_response_conflicts(groups, meta, units_by_evidence, source_evidence, issues)
    positive = ids(payload.get("positive_ids", []))
    uncertain = ids(payload.get("uncertain_ids", []))
    assigned = {key for variants in groups.values() for members in variants.values() for key in members}
    conflicts = (assigned & (positive | uncertain)) | (positive & uncertain)
    if conflicts:
        issues.append({"type": "conflicting_classification", "evidence_ids": sorted(conflicts)})
        positive -= conflicts
        assigned -= conflicts
        uncertain |= conflicts
        for key, variants in list(groups.items()):
            groups[key] = {variant: refs - conflicts for variant, refs in variants.items() if refs - conflicts}
            if not groups[key]:
                del groups[key]
        if not (assigned or positive or uncertain - conflicts):
            raise ValueError("conflicting evidence classification")
    covered = assigned | positive | uncertain
    if known and not covered:
        raise ValueError("no usable cause evidence")
    # 整条未作答、待核对或沿用前错已经解释了其下的步骤，避免重复统计原因未明。
    whole = {key for (kind, _, _), variants in groups.items()
             if kind in {"response_state", "review", "carry_forward"}
             for members in variants.values() for key in members} | positive | uncertain
    uncertain |= {
        key for key in known - covered
        if (units[key][0] not in whole if key in units
            else not any(unit_id in covered for unit_id in units_by_evidence.get(key, ())))
    }
    result = {
        "groups": [{"kind": kind, "reason": reason,
                    "category": category,
                    **meta[(kind, category, reason)],
                    "step_ids": sorted({
                        str(units[key][1]["step_id"])
                        for members in variants.values() for key in members
                        if key in units and units[key][1].get("step_id")
                    }),
                    "evidence_ids": sorted({key for members in variants.values() for key in members}),
                    "manifestations": [{"description": description, "source_question_id": previous_id,
                                        "evidence_ids": sorted(members)}
                                       for (description, previous_id), members in variants.items()]}
                   for (kind, category, reason), variants in groups.items()],
        "positive_ids": sorted(positive), "uncertain_ids": sorted(uncertain),
    }
    if issues:
        result["review_issues"] = issues
    aliases = _answer_aliases(payload, source)
    if aliases:
        result["answer_aliases"] = aliases
    return result


def _merge_overlapping(sets: list[set[str]]) -> list[set[str]]:
    """有交集的键集并成一组；输入集合不被修改。"""
    merged: list[set[str]] = []
    for keyset in sets:
        overlap = [group for group in merged if group & keyset]
        for group in overlap:
            keyset |= group
            merged.remove(group)
        merged.append(set(keyset))
    return merged


def _answer_aliases(payload: Any, source: dict[str, Any]) -> list[list[str]]:
    """同义作答写法分组（只用于作答分布显示）；任何异常都不影响结果本体。

    来源两个：(a) 模型返回的 same_answer_ids（整条证据 id 列表），映射到
    规范化作答键，空白作答与步骤单元 id 不计；(b) 内部回传的 answer_aliases
    （键列表，名称合并重写时沿用），只保留仍在本题证据里出现的键。
    有重叠的组并成一组；每组至少 2 个不同键。
    """
    from backend.error_patterns import is_blank_answer, normalize_wrong_answer

    try:
        key_by_id = {}
        for item in source.get("evidence") or []:
            if not isinstance(item, dict) or is_blank_answer(item.get("student_answer")):
                continue
            key = normalize_wrong_answer(item.get("student_answer"))
            if key:
                key_by_id[str(item.get("id") or "")] = key
        sets: list[set[str]] = []
        same = payload.get("same_answer_ids") if isinstance(payload, dict) else None
        if isinstance(same, list):
            for entry in same:
                if not isinstance(entry, list):
                    continue
                keys = {key_by_id[eid] for eid in entry
                        if isinstance(eid, str) and eid in key_by_id}
                if len(keys) >= 2:
                    sets.append(keys)
        saved_aliases = payload.get("answer_aliases") if isinstance(payload, dict) else None
        if isinstance(saved_aliases, list):
            present = set(key_by_id.values())
            for entry in saved_aliases:
                if not isinstance(entry, list):
                    continue
                keys = {str(key) for key in entry
                        if isinstance(key, str) and key in present}
                if len(keys) >= 2:
                    sets.append(keys)
        return sorted(sorted(group) for group in _merge_overlapping(sets))
    except Exception:
        LOGGER.warning("answer alias normalization failed", exc_info=True)
        return []


def student_error_records(
    data: Any, source: dict[str, Any], result: dict[str, Any], *, by_step: bool = True,
) -> list[dict[str, Any]]:
    """把本题归并结果投影成学生×题错因记录，保存成员编号直接读取。

    按步骤整理的证据中，步骤单元成员各自物化一行（带判定点与证据版本）；
    整条证据成员仍物化为题级记录（step 字段为空）。by_step=False 按 v3
    口径物化兼容输入的结果。
    """
    from backend.session_analysis import parent_question_id
    from backend.scan_grading.solution_answer_guard import rubric_scoring_unit_steps

    members = _saved_evidence_members(data, source, by_step=by_step)
    units = _step_units(source)
    rubric = getattr(data, "rubric", None)
    rubric_steps = rubric_scoring_unit_steps(
        rubric if isinstance(rubric, dict) else {}, source["question_id"])
    version_id = next(
        (
            str(question["source_evidence_version_id"])
            for question in ((rubric or {}).get("questions") or [])
            if isinstance(question, dict)
            and parent_question_id(str(question.get("question_id") or ""))
            == parent_question_id(source["question_id"])
            and question.get("source_evidence_version_id")
        ),
        "",
    ) if isinstance(rubric, dict) else ""
    rows: list[dict[str, Any]] = []
    for student in data.students:
        for record in student.records:
            if record.question_id != source["question_id"] or not record.lost:
                continue
            evidence_id = next((key for key, values in members.items()
                                if student.student_id in values), None)
            if evidence_id is None:
                continue
            for group in result.get("groups") or []:
                if group.get("kind") not in CAUSE_KIND_CATEGORIES:
                    continue
                bare_descriptions: list[str] = []
                unit_rows: list[tuple[dict[str, Any], str]] = []
                seen_units: set[tuple[str, str]] = set()
                for variant in group.get("manifestations") or []:
                    for member in variant.get("evidence_ids") or []:
                        if member in units:
                            parent_id, unit = units[member]
                            if parent_id != evidence_id:
                                continue
                            key = (member, str(variant.get("description") or ""))
                            if key not in seen_units:
                                seen_units.add(key)
                                unit_rows.append((unit, str(variant.get("description") or "")))
                        elif member == evidence_id:
                            bare_descriptions.append(str(variant.get("description") or ""))
                if not bare_descriptions and not unit_rows:
                    continue
                base = {
                    "student_id": student.student_id,
                    "question_id": source["question_id"],
                    "evidence_id": evidence_id,
                    "kind": group["kind"],
                    "category": group.get("category"),
                    "pattern": group["reason"],
                    **({"standard_cause_id": group["standard_cause_id"]} if group.get("standard_cause_id") else {}),
                    "pattern_status": group.get("pattern_status") or "candidate",
                    "score": record.score,
                    "max_score": record.max_score,
                    "lost_points": record.lost_points,
                }
                if bare_descriptions:
                    rows.append({**base,
                                 "manifestation": "；".join(bare_descriptions),
                                 "step_id": group.get("step_id"), "part_id": None,
                                 "evidence_point_ids": None, "evidence_version_id": None})
                for unit, description in unit_rows:
                    rubric_step = _rubric_step_lookup(
                        rubric_steps, unit.get("step_id"), unit.get("part_id")) or {}
                    rows.append({**base,
                                 "manifestation": description,
                                 "step_id": unit.get("step_id"),
                                 "part_id": unit.get("part_id") or rubric_step.get("part_id"),
                                 "evidence_point_ids": list(rubric_step.get("evidence_point_ids") or []),
                                 "evidence_version_id": version_id or None})
    return rows


def save_cause_result(
    store: Any, session_id: int, source: dict[str, Any], payload: Any,
    *, origin: str = "model", data: Any = None, incomplete: bool = False, prior_issues=(),
) -> dict[str, Any]:
    """校验成功后替换本题结果；保存学生归属，不保存内容指纹或分析版本。"""
    result = normalize_cause_result(payload, source)
    for issue in prior_issues:
        if issue not in result.setdefault("review_issues", []):
            result["review_issues"].append(issue)
    result.pop("version", None)
    state = store.load(session_id) or {}
    current = state.get("cause_analysis") or {}
    questions = dict(current.get("questions") or {})
    if incomplete and (questions.get(source["question_id"]) or {}).get("result"):
        raise ValueError("partial result cannot replace a saved classification")
    saved_input = {**source, "by_step": True}
    if data is not None:
        saved_input["evidence_students"] = {
            key: sorted(values) for key, values in _saved_evidence_members(data, source, by_step=True).items()
        }
    generated_at = _now_iso()
    questions[source["question_id"]] = {
        "result": result, "input": saved_input,
        "generated_at": generated_at, "origin": origin,
        "failed": incomplete, "needs_update": False,
        **({"local_only_partial": True} if incomplete else {}),
    }
    fields: dict[str, Any] = {
        "cause_analysis": {
            **{key: value for key, value in current.items() if key != "questions"},
            "questions": questions,
        }
    }
    if data is not None:
        records = dict(state.get("error_records") or {})
        records[source["question_id"]] = {
            "generated_at": generated_at,
            "records": student_error_records(data, saved_input, result),
        }
        fields["error_records"] = records
    store.save(session_id, **fields)
    return result


def apply_cause_results(
    page: dict[str, Any] | None, data: Any, all_inputs: list[dict[str, Any]],
    state: Any, *, session_id: int | None = None,
    question_bank_path: Path | None = None,
    option_only: bool = False,
    include_evidence_details: bool = True,
) -> dict[str, Any]:
    """按保存结果和学生归属投影到当前班级，更新提醒不阻止展示和统计。"""
    from backend.error_causes import CAUSE_CATEGORIES
    from backend.error_patterns import CHOICE_TYPES, session_bank_context
    from backend.session_analysis import parent_question_id

    stored = ((state or {}).get("cause_analysis") or {}).get("questions") or {}
    bank_map: dict[str, int] = {}
    if session_id is not None and question_bank_path is not None:
        bank_context = session_bank_context(question_bank_path, int(session_id), include_related=False)
        bank_map = {parent: int(ctx["bank_id"]) for parent, ctx in bank_context.items()}
    sources = {source["question_id"]: source for source in all_inputs}
    if option_only:
        # 成绩导入考试只整理有题库链接的选择题；其余题目不计入待整理。
        option_qtypes = {
            str(info.question_id): str(info.question_type or "")
            for info in getattr(data, "questions", [])
        }
        sources = {
            question_id: source
            for question_id, source in sources.items()
            if option_qtypes.get(question_id) in CHOICE_TYPES
            and parent_question_id(question_id) in bank_map
        }
    counts = {"current": 0, "stale": 0, "missing": 0}
    failed_ids, failed_update_ids = [], []
    times, origins = [], set()
    question_pages = {item["question_id"]: item for item in (page or {}).get("questions", [])}
    prepared_records = _index_saved_error_records(state, data, all_inputs, question_ids=set(question_pages))
    lost_students: dict[str, set[int]] = {}
    for student in data.students:
        for record in student.records:
            if record.lost and record.question_id in question_pages:
                lost_students.setdefault(record.question_id, set()).add(student.student_id)
    for question_id, source in sources.items():
        saved = stored.get(question_id) or {}
        has_result = isinstance(saved.get("result"), dict)
        question_state = resolve_result_state(saved if has_result else None, "causes")["status"]
        counts[question_state] += 1
        if _cause_attempt_failed(saved):
            failed_ids.append(question_id)
            if has_result and not saved.get("local_only_partial"):
                failed_update_ids.append(question_id)
        if not has_result:
            continue
        by_step = _saved_uses_step_evidence(saved)
        display_source = (
            saved["input"]
            if isinstance(saved.get("input"), dict) and saved["input"].get("evidence")
            else source
        )
        times.append(saved.get("generated_at") or "")
        origins.add(saved.get("origin") or "model")
        question = question_pages.get(question_id)
        if question is None:
            continue
        members_by_id = _saved_evidence_members(data, display_source, by_step=by_step)
        evidence = {item["id"]: item for item in display_source["evidence"]}
        units = _step_units(display_source)

        def details(member_ids: list[str]) -> list[dict[str, Any]]:
            result = []
            for key in member_ids:
                evidence_id, unit = units.get(key, (key, {}))
                item = evidence.get(evidence_id)
                if item is None:
                    continue
                members = members_by_id.get(evidence_id, set()) & active_ids
                if not members:
                    continue
                visible = (
                    {field: value for field, value in item.items() if field != "id"}
                    if include_evidence_details else {"text": ""}
                )
                visible["student_ids"] = sorted(members)
                if include_evidence_details and unit.get("step_id") and question_state == "current":
                    visible["matched_step"] = {
                        "part_id": str(unit.get("part_id") or ""),
                        "step_id": str(unit["step_id"]),
                    }
                result.append(visible)
            return result

        saved_rows = prepared_records.get(question_id, {})
        active_ids = lost_students.get(question_id, set())
        causes = []
        for group in saved["result"]["groups"]:
            items = details(group["evidence_ids"])
            members = {sid for item in items for sid in item["student_ids"]}
            saved_members = {sid for sid, rows in saved_rows.items() if sid in active_ids
                             and any(row.get("pattern") == group.get("reason")
                                     and (not group.get("category") or row.get("category") == group.get("category"))
                                     and (not group.get("kind") or row.get("kind") == group.get("kind"))
                                     for row in rows)}
            members = saved_members or (members & active_ids)
            if members:
                cause = {"reason": group["reason"], "count": len(members), "evidence": items}
                if group.get("kind") is not None:
                    cause["kind"] = group["kind"]
                    if include_evidence_details:
                        cause["manifestations"] = [
                            {"description": variant["description"], "source_question_id": variant["source_question_id"],
                             "evidence": visible}
                            for variant in group["manifestations"] if (visible := details(variant["evidence_ids"]))
                        ]
                if not include_evidence_details:
                    member_ids = sorted({sid for entry in items for sid in entry["student_ids"]})
                    cause["evidence"] = [{"text": "", "student_ids": member_ids}] if member_ids else []
                if group.get("category"):
                    cause["category"] = group["category"]
                if group.get("step_id"):
                    cause["step_id"] = group["step_id"]
                if group.get("step_ids"):
                    cause["step_ids"] = group["step_ids"]
                if group.get("pattern_status"):
                    cause["pattern_status"] = group["pattern_status"]
                if group.get("standard_cause_id"):
                    cause["standard_cause_id"] = group["standard_cause_id"]
                if group.get("reserve_cause_id"):
                    cause["reserve_cause_id"] = group["reserve_cause_id"]
                cause["teacher_edited"] = bool(group.get("teacher_edited"))
                causes.append(cause)
        question["causes"] = sorted(causes, key=lambda item: -item["count"])
        category_members: dict[str, set[int]] = {}
        for student_id, rows in saved_rows.items():
            if student_id not in active_ids:
                continue
            for row in rows:
                category = str(row.get("category") or "")
                if category:
                    category_members.setdefault(category, set()).add(student_id)
        category_order = {name: index for index, name in enumerate(CAUSE_CATEGORIES)}
        question["cause_category_counts"] = [
            {"category": category, "count": len(members)}
            for category, members in sorted(
                category_members.items(),
                key=lambda kv: (-len(kv[1]), category_order.get(kv[0], len(category_order)), kv[0]),
            )
        ]
        question["bank_question_id"] = bank_map.get(parent_question_id(question_id))
        if include_evidence_details:
            question["cause_review"] = {
                "positive": details(saved["result"].get("positive_ids") or []),
                "uncertain": details(saved["result"].get("uncertain_ids") or []),
            }
        question["causes_grouped"] = True
        question["state"] = question_state
        question["causes_legacy"] = any(not group.get("kind") for group in saved["result"].get("groups") or [])
        question["causes_by_step"] = by_step
    total = len(sources)
    displayable = counts["current"] + counts["stale"]
    incomplete = sum(bool((stored.get(qid) or {}).get("local_only_partial")) for qid in sources)
    return {"status": ("ready" if displayable == total and not incomplete else
                       "partial" if displayable or failed_ids else "not_generated"),
            "pending_questions": counts["missing"] + incomplete,
            "total_questions": total,
            "question_states": {
                "current": counts["current"],
                "stale": counts["stale"],
                "failed": len(failed_ids),
            },
             "failed_questions": len(failed_ids),
             "failed_question_ids": failed_ids,
             "failed_update_question_ids": failed_update_ids,
            "stale": counts["stale"] > 0,
            "generated_at": max(times, default="") or None,
            "origin": "assistant" if origins == {"assistant"} else "model" if origins else None}


def apply_answer_distribution(
    page: dict[str, Any] | None, data: Any, state: Any, *, choice_overview: bool = False,
) -> None:
    """选择/填空题失分学生按识别出的作答文字归组；本地统计，不调用模型。

    写法相同才合并；填空题可沿用已存整理结果里的同义写法（answer_aliases）
    再合并一层。失分记录没有识别到作答文字时不写出该字段，页面沿用分数段。
    成绩总览只返回单选题的错误选项及学生编号。
    """
    from backend.error_patterns import (
        CHOICE_TYPES,
        FILL_TYPES,
        extract_canonical_option,
        is_blank_answer,
        normalize_option_answer,
        normalize_wrong_answer,
    )

    if not isinstance(page, dict):
        return
    question_pages = {
        str(item.get("question_id") or ""): item
        for item in page.get("questions") or []
        if isinstance(item, dict)
    }
    stored = ((state or {}).get("cause_analysis") or {}).get("questions") or {}
    question_types = CHOICE_TYPES if choice_overview else CHOICE_TYPES | FILL_TYPES
    question_ids = {info.question_id for info in data.questions
                    if info.question_type in question_types and info.question_id in question_pages}
    rubric_questions = {}
    if choice_overview:
        from backend.scan_grading.objective_batch_recognition_service import _choice_option_labels

        rubric_questions = {item.get("question_id"): item for item in (data.rubric.get("questions") or [])
                            if isinstance(item, dict)}
    records: dict[str, list[tuple[int, Any]]] = {}
    for student in data.students:
        for record in student.records:
            if record.question_id in question_ids and isinstance(record.score, (int, float)):
                records.setdefault(record.question_id, []).append(
                    (int(student.student_id), record))
    for info in data.questions:
        qtype = str(info.question_type or "")
        if info.question_id not in question_ids:
            continue
        question = question_pages[info.question_id]
        entries = records.get(info.question_id) or []
        if not entries:
            continue
        canonical = (
            (normalize_option_answer(info.canonical_answer)
             or extract_canonical_option(info.canonical_answer))
            if qtype in CHOICE_TYPES
            else normalize_wrong_answer(info.canonical_answer)
        )
        keyed: list[tuple[int, str, str]] = []
        for student_id, record in entries:
            if not record.lost:
                continue
            raw = str(record.student_answer or "").strip()
            if is_blank_answer(raw):
                keyed.append((student_id, "", ""))
                continue
            option = normalize_option_answer(raw) if qtype in CHOICE_TYPES else ""
            key = option or ("" if choice_overview else normalize_wrong_answer(raw))
            keyed.append((student_id, key, raw))
        if not any(key for _sid, key, _raw in keyed):
            continue
        if choice_overview:
            if len(canonical) != 1:
                continue
            members_by_option: dict[str, set[int]] = {}
            for student_id, option, _raw in keyed:
                if len(option) == 1 and option != canonical:
                    members_by_option.setdefault(option, set()).add(student_id)
            labels = _choice_option_labels(rubric_questions.get(info.question_id, {}))
            if not labels:
                labels = sorted(set("ABCD").union(canonical, members_by_option))
            if canonical in labels and any(option in members_by_option for option in labels):
                question["wrong_choice_options"] = [
                    {"option": option, "student_ids": sorted(members_by_option.get(option) or ())}
                    for option in labels if option != canonical
                ]
            continue
        # 填空题沿用已存整理结果的同义写法归并；有重叠的组并成一组。
        merged_of: dict[str, str] = {}
        if qtype in FILL_TYPES:
            saved = stored.get(info.question_id) or {}
            result = saved.get("result") if isinstance(saved, dict) else None
            present = {key for _sid, key, _raw in keyed if key}
            sets: list[set[str]] = []
            for entry in (result or {}).get("answer_aliases") or []:
                if not isinstance(entry, list):
                    continue
                keys = {str(key) for key in entry if str(key) in present}
                if len(keys) >= 2:
                    sets.append(keys)
            for group in _merge_overlapping(sets):
                representative = sorted(group)[0]
                for key in group:
                    merged_of[key] = representative
        grouped: dict[str, dict[str, Any]] = {}
        for student_id, key, raw in keyed:
            group_key = merged_of.get(key, key) if key else ""
            bucket = grouped.setdefault(group_key, {"students": [], "raws": [], "keys": set()})
            bucket["students"].append(student_id)
            bucket["raws"].append(raw)
            bucket["keys"].add(key)
        groups = []
        for group_key, bucket in grouped.items():
            counts: dict[str, int] = {}
            for raw in bucket["raws"]:
                counts[raw] = counts.get(raw, 0) + 1
            answer = (
                min(counts, key=lambda text: (-counts[text], len(text), text))
                if counts else ""
            )
            group = {
                "answer": "" if group_key == "" else answer,
                "blank": group_key == "",
                "student_ids": sorted(set(bucket["students"])),
                "merged_by_ai": len(bucket["keys"]) >= 2,
                "matches_answer": bool(
                    group_key and canonical and canonical in bucket["keys"]),
            }
            if len(counts) > 1:
                group["variants"] = sorted(
                    ({"answer": text, "count": count}
                     for text, count in counts.items()),
                    key=lambda item: (-item["count"], item["answer"]),
                )
            groups.append(group)
        groups.sort(key=lambda item: (
            item["blank"], -len(item["student_ids"]), item["answer"]))
        question["answer_distribution"] = {
            "correct": sum(1 for _sid, record in entries if not record.lost),
            "total": len(entries),
            "groups": groups,
        }


def _resolve_option_source(
    source: dict[str, Any], bank_row: dict[str, Any] | None,
) -> tuple[str, list[str], str]:
    """选项分析的题目来源：题干优先用整理输入，解析不出选项时退回题库正文。"""
    from backend.error_patterns import (
        extract_canonical_option,
        normalize_option_answer,
        parse_option_letters,
    )

    text = str(source.get("question_text") or "")
    letters = parse_option_letters(text)
    bank_text = str((bank_row or {}).get("question_text") or "")
    if len(letters) < 2 and bank_text:
        text, letters = bank_text, parse_option_letters(bank_text)
    correct = normalize_option_answer(source.get("canonical_answer")) or extract_canonical_option(
        (bank_row or {}).get("answer_text"))
    return text, letters, correct


def _bank_pattern_rows(ctx: dict[str, Any], confirmed_by_bank: dict[int, list[dict[str, Any]]]) -> list[dict[str, Any]]:
    return [
        row for bank_id in (ctx.get("bank_ids") or set())
        for row in confirmed_by_bank.get(int(bank_id)) or []
    ]


def _cause_attempt_failed(saved: dict[str, Any]) -> bool:
    return bool(saved.get("last_generation_failed", saved.get("failed")))


def cause_question_needs_attempt(
    saved: dict[str, Any], *, retry_failed: bool, regenerate_existing: bool,
) -> bool:
    """预估和执行共用。已有正文须由教师明确选择更新。"""
    if saved.get("local_only_partial"):
        return retry_failed or regenerate_existing
    if isinstance(saved.get("result"), dict):
        return regenerate_existing
    return retry_failed or not _cause_attempt_failed(saved)


def cause_questions_to_restore_members(
    state: dict[str, Any], question_ids: Iterable[str], *, regenerate_existing: bool,
) -> dict[str, dict[str, Any]]:
    """已有结果且本次复用时，只补从未保存的逐生记录。"""
    if regenerate_existing:
        return {}
    questions = (state.get("cause_analysis") or {}).get("questions") or {}
    records = state.get("error_records") or {}
    return {
        qid: saved for qid in question_ids
        if isinstance((saved := questions.get(qid)), dict)
        and isinstance(saved.get("result"), dict)
        and not isinstance((records.get(qid) or {}).get("records"), list)
    }


def cause_rows_from_saved(data: Any, source: dict[str, Any], saved: dict[str, Any]) -> list[dict[str, Any]]:
    match_source = saved.get("input") if isinstance(saved.get("input"), dict) else source
    return student_error_records(data, match_source, saved["result"], by_step=_saved_uses_step_evidence(saved))


def _record_failed_cause_attempt(store: Any, session_id: int, question_id: str) -> None:
    state = store.load(session_id) or {}
    cause = state.get("cause_analysis") or {}
    questions = dict(cause.get("questions") or {})
    questions[question_id] = {
        **(questions.get(question_id) or {}), "failed": True, "last_generation_failed": True,
    }
    try:
        store.save(session_id, cause_analysis={**cause, "questions": questions})
    except OSError:
        LOGGER.warning("could not record failed cause attempt", exc_info=True)


def plan_cause_question(
    store: Any, session_id: int, source: dict[str, Any], *,
    qtype: str, ctx: dict[str, Any],
    confirmed_by_bank: dict[int, list[dict[str, Any]]],
    question_bank_path: Path | None, retry_failed: bool,
    regenerate_existing: bool = False,
    option_only: bool = False,
) -> dict[str, Any]:
    """整理路径决策，任务执行与报告 preflight 共用同一口径。

    path:
    - "option"：选择题选项映射（option.patterns 已有时零调用）。
    - "fill_covered"：填空错误答案库全覆盖，直接合成（零调用）。
    - "fill_v3" / "v3"：走 v3 整题整理（fill_v3 成功后回写答案库）。
    - "skip"：选项诊断此前失败且输入未变、本次不重试。
    needs_call：本次是否会产生一次模型调用。
    option_only=True（成绩导入考试）：只保留选择题选项路径，其余跳过。
    """
    from backend.error_patterns import (
        CHOICE_TYPES,
        FILL_TYPES,
        bank_question_row,
        find_option_analysis,
        merge_bank_triggers_into_patterns,
        synthesize_answer_result,
    )
    from backend.session_analysis import parent_question_id

    parent = parent_question_id(source["question_id"])
    if not option_only and any(
        evidence.get("teacher_confirmed") and evidence.get("teacher_comment")
        for evidence in source.get("evidence") or []
    ):
        # 教师可能已更正旧识别，不能只按原选项或原答案套用错法。
        return {"path": "v3", "needs_call": True}
    if qtype in CHOICE_TYPES and ctx.get("bank_id"):
        text, letters, correct = _resolve_option_source(
            source, bank_question_row(question_bank_path, int(ctx["bank_id"])),
        )
        if len(letters) < 2 or not correct:
            if option_only:
                return {"path": "skip", "needs_call": False}
            return {"path": "v3", "needs_call": True}
        source_input = {"question_text": text, "canonical_answer": correct}
        option = {"text": text, "letters": letters, "correct": correct,
                  "source_input": source_input, "patterns": None,
                  "patterns_source": None, "bank_id": int(ctx["bank_id"])}
        bank_rows = _bank_pattern_rows(ctx, confirmed_by_bank)
        blocked = {
            str(row.get("trigger_value") or "").strip()
            for row in bank_rows
            if row.get("trigger_kind") == "option" and row.get("status") == "rejected"
        }
        available = merge_bank_triggers_into_patterns(
            bank_rows, trigger_kind="option")
        available = {key: value for key, value in available.items() if key not in blocked}
        required = set(letters) - {correct} - blocked
        option["required"] = sorted(required)
        option["blocked"] = sorted(blocked)
        entry = find_option_analysis(
            store, session_id, parent, source_input, ctx.get("linked") or ()) if not regenerate_existing else None
        if entry and entry.get("analysis") and not entry.get("failed"):
            saved_patterns = {
                key: dict(value) for key, value in entry["analysis"].items()
                if isinstance(value, dict) and key not in blocked
            }
            saved_patterns.update(available)
            option["patterns"] = saved_patterns
            if required.issubset(saved_patterns) or entry.get("source") == "model":
                return {"path": "option", "needs_call": False, "option": option}
            option["base_patterns"] = saved_patterns
            option["patterns"] = None
            return {"path": "option", "needs_call": True, "option": option}
        if entry and entry.get("failed") and not retry_failed:
            return {"path": "skip", "needs_call": False, "option": option}
        if required.issubset(available):
            option["patterns"] = available
            option["patterns_source"] = "bank_confirmed"
            return {"path": "option", "needs_call": False, "option": option}
        option["base_patterns"] = available
        return {"path": "option", "needs_call": True, "option": option}
    if option_only:
        # 成绩导入考试：填空/解答题不走整题整理路径，只保留选择题选项映射。
        return {"path": "skip", "needs_call": False}
    if qtype in FILL_TYPES:
        library = _fill_answer_library(
            store=store, session_id=session_id, parent=parent,
            ctx=ctx, confirmed_by_bank=confirmed_by_bank,
        )
        payload = synthesize_answer_result(source, library, source.get("canonical_answer"))
        if payload is not None:
            return {"path": "fill_covered", "needs_call": False, "payload": payload}
        return {"path": "fill_v3", "needs_call": True}
    if source.get("standard_causes"):
        local, pending = cause_catalog.partition_evidence(source)
        if local and not pending["evidence"]:
            return {"path": "standard", "needs_call": False, "payload": {"groups": local}}
        if local:
            return {"path": "v3", "needs_call": True, "local_groups": local, "pending_source": pending}
    return {"path": "v3", "needs_call": True}


def _option_model_call(client: Any, plan: dict[str, Any], source: dict[str, Any]) -> dict[str, Any]:
    """纯模型调用：选项诊断返回补全后的 {选项: 错法}；不写任何状态。"""
    from backend.error_patterns import (
        OPTION_ANALYSIS_PROMPT,
        build_option_analysis_input,
        normalize_option_analysis,
    )

    call_input = build_option_analysis_input(
        plan["text"], plan["correct"], str(source.get("reference_analysis") or ""))
    call_input["missing_options"] = [
        letter for letter in plan["required"]
        if letter not in plan.get("base_patterns", {})
    ]
    payload = client.json_from_text(
        OPTION_ANALYSIS_PROMPT + "\n" + json.dumps(call_input, ensure_ascii=False),
        response_format=strict_format("option_analysis", options=array_of(object_schema(
            option=STRING, category=STRING, pattern=STRING, explanation=STRING))),
    )
    predicted = normalize_option_analysis(
        payload, option_letters=plan["letters"], correct_option=plan["correct"])
    blocked = set(plan.get("blocked") or ())
    return {
        letter: item
        for letter, item in {**predicted, **plan.get("base_patterns", {})}.items()
        if letter not in blocked
    }


def _save_option_plan(
    *, store: Any, session_id: int, source: dict[str, Any], data: Any,
    plan: dict[str, Any], patterns: dict[str, Any], source_label: str,
) -> None:
    """选项映射的持久化：诊断结果归档 + 错因结果保存；只在主线程调用。"""
    from backend.error_patterns import (
        save_option_analysis,
        synthesize_option_result,
    )

    save_option_analysis(store, session_id, source["question_id"], {
        "source_input": plan["source_input"],
        "bank_question_id": plan["bank_id"], "analysis": patterns,
        "source": source_label, "analyzed_at": _now_iso(), "failed": False,
    })
    save_cause_result(store, session_id, source,
                      synthesize_option_result(source, patterns),
                      origin="option_map", data=data)


def _option_failure_record(plan: dict[str, Any]) -> dict[str, Any]:
    return {
        "source_input": plan["source_input"],
        "bank_question_id": plan["bank_id"], "failed": True,
    }


def _run_option_plan(
    *, store: Any, session_id: int, source: dict[str, Any], data: Any,
    plan: dict[str, Any], get_client: Callable[[], Any],
) -> None:
    """执行选择题选项映射：patterns 缺失时调用一次模型做选项诊断。"""
    from backend.error_patterns import (
        save_option_analysis,
        synthesize_option_result,
    )

    patterns = plan.get("patterns")
    if patterns is None:
        client = get_client()
        if client is None:
            raise ValueError("content generation model is not configured")
        try:
            patterns = _option_model_call(client, plan, source)
        except Exception:
            save_option_analysis(store, session_id, source["question_id"],
                                 _option_failure_record(plan))
            raise
        _save_option_plan(store=store, session_id=session_id, source=source,
                          data=data, plan=plan, patterns=patterns,
                          source_label="model")
        return
    if plan.get("patterns_source") == "bank_confirmed":
        save_option_analysis(store, session_id, source["question_id"], {
            "source_input": plan["source_input"],
            "bank_question_id": plan["bank_id"], "analysis": patterns,
            "source": "bank_confirmed", "analyzed_at": _now_iso(), "failed": False,
        })
    save_cause_result(store, session_id, source,
                      synthesize_option_result(source, patterns),
                      origin="option_map", data=data)


def _fill_answer_library(
    *, store: Any, session_id: int, parent: str, ctx: dict[str, Any],
    confirmed_by_bank: dict[int, list[dict[str, Any]]],
) -> dict[str, dict[str, Any]]:
    """填空错误答案库：本场次 + 关联场次候选 + 题库已确认（确认优先）。"""
    from backend.error_patterns import (
        find_answer_patterns,
        merge_bank_triggers_into_patterns,
    )

    library = find_answer_patterns(store, session_id, parent, sorted(ctx.get("linked") or set()))
    rows = _bank_pattern_rows(ctx, confirmed_by_bank)
    blocked = {
        str(row.get("trigger_value") or "").strip()
        for row in rows
        if row.get("trigger_kind") == "wrong_answer" and row.get("status") == "rejected"
    }
    confirmed = merge_bank_triggers_into_patterns(rows, trigger_kind="wrong_answer")
    return {**{key: value for key, value in library.items() if key not in blocked},
            **{key: value for key, value in confirmed.items() if key not in blocked}}


def _organize_fill_question(
    *, store: Any, session_id: int, source: dict[str, Any], data: Any,
    ctx: dict[str, Any], confirmed_by_bank: dict[int, list[dict[str, Any]]],
) -> str:
    """填空题：错误答案库全覆盖时直接映射（0 次调用）；否则退回 v3 整理。"""
    from backend.error_patterns import synthesize_answer_result
    from backend.session_analysis import parent_question_id

    parent = parent_question_id(source["question_id"])
    library = _fill_answer_library(
        store=store, session_id=session_id, parent=parent,
        ctx=ctx, confirmed_by_bank=confirmed_by_bank,
    )
    payload = synthesize_answer_result(source, library, source.get("canonical_answer"))
    if payload is None:
        return "v3"
    save_cause_result(store, session_id, source, payload,
                      origin="pattern_library", data=data)
    return "done"


def run_cause_analysis(
    context: Any, *, db: Any, data_root: Path | None, store: Any,
    llm_client_factory: Callable[[], Any] | None,
    retry_failed: bool = True,
    regenerate_existing: bool = False,
    progress_band: tuple[float, float] = (0.0, 1.0),
    progress_stage: str = "class_analysis",
    defer_themes: bool = False,
) -> dict[str, object]:
    """默认补缺失；明确选择更新时重整已有结果，成功才替换，失败保留原结果。"""
    from backend.error_patterns import (
        FILL_TYPES,
        additions_from_v3_result,
        bank_confirmed_triggers,
        record_answer_patterns,
        session_bank_context,
        sync_session_patterns_to_bank,
    )
    from backend.session_analysis import infer_data_root, parent_question_id, question_bank_db_path

    session_id = int(context.payload["session_id"])
    state = store.load(session_id) or {}
    if state.get("read_error"):
        raise ValueError(state["read_error"])
    stored_questions = ((state.get("cause_analysis") or {}).get("questions") or {})
    # 成绩导入考试只整理选择题选项，填空/解答题不发模型。
    from backend.score_import.context import is_import_session_data_root

    data_root = data_root or infer_data_root(Path(db.db_path))
    option_only = is_import_session_data_root(data_root, session_id)
    question_bank_path = question_bank_db_path(Path(db.db_path))
    bank_context = session_bank_context(question_bank_path, session_id)
    confirmed_by_bank = bank_confirmed_triggers(
        question_bank_path,
        sorted({bid for ctx in bank_context.values() for bid in ctx["bank_ids"]}),
    )
    data = assemble_cause_data(db, session_id, data_root=data_root)
    known = known_cause_patterns(
        store, question_bank_path, session_id, rubric=getattr(data, "rubric", None),
        state=state, bank_context=bank_context, confirmed_by_bank=confirmed_by_bank)
    sources = build_cause_inputs(data, known_patterns=known)
    restore_members = cause_questions_to_restore_members(
        state, (source["question_id"] for source in sources),
        regenerate_existing=regenerate_existing,
    )
    qtypes = {info.question_id: str(info.question_type or "") for info in data.questions}
    client = None

    def get_client() -> Any:
        nonlocal client
        if client is None:
            client = llm_client_factory() if llm_client_factory else None
        return client

    saved_ids: set[str] = set()
    failed_ids: set[str] = set()
    auxiliary_failed_ids: set[str] = set()
    partial_local_ids: set[str] = set()
    lo, hi = progress_band
    specs: list[dict[str, Any]] = []
    # 第一阶段（主线程，无模型调用）：复用/跳过判定与零调用路径原样执行；
    # 需要模型的题只收集调用规格，整理完成后统一发并行请求。
    for index, source in enumerate(sources):
        context.raise_if_cancelled()
        question_id = source["question_id"]
        saved = stored_questions.get(question_id) or {}
        if not cause_question_needs_attempt(saved, retry_failed=retry_failed,
                                            regenerate_existing=regenerate_existing):
            if question_id in restore_members:
                try:
                    records = dict((store.load(session_id) or {}).get("error_records") or {})
                    records[question_id] = {
                        "generated_at": saved.get("generated_at") or _now_iso(),
                        "records": cause_rows_from_saved(data, source, restore_members[question_id]),
                    }
                    store.save(session_id, error_records=records)
                except Exception:
                    context.raise_if_cancelled()
                    auxiliary_failed_ids.add(question_id)
                    LOGGER.warning("could not save existing cause membership", exc_info=True)
            continue
        context.report(
            lo + (hi - lo) * (index + 0.2) / max(1, len(sources)),
            progress_stage, "grouping_error_causes",
        )
        qtype = qtypes.get(question_id, "")
        ctx = bank_context.get(parent_question_id(question_id)) or {}
        try:
            plan = plan_cause_question(
                store, session_id, source, qtype=qtype,
                ctx=ctx, confirmed_by_bank=confirmed_by_bank,
                question_bank_path=question_bank_path, retry_failed=retry_failed,
                regenerate_existing=regenerate_existing,
                option_only=option_only,
            )
            if plan["path"] == "skip":
                continue
            if plan["path"] == "option":
                if plan.get("needs_call"):
                    specs.append({
                        "kind": "option", "source": source, "plan": plan["option"],
                    })
                else:
                    _run_option_plan(store=store, session_id=session_id,
                                     source=source, data=data,
                                     plan=plan["option"], get_client=get_client)
                    saved_ids.add(question_id)
                continue
            if plan["path"] in {"fill_covered", "standard"}:
                save_cause_result(store, session_id, source, plan["payload"],
                                  origin="standard_catalog" if plan["path"] == "standard" else "pattern_library", data=data)
                saved_ids.add(question_id)
                continue
            specs.append({
                "kind": "v3",
                "source": source,
                "plan": plan,
                "prompt": cause_analysis_prompt(plan.get("pending_source", source), qtype),
                "qtype": qtype,
                "ctx": ctx,
            })
        except Exception:
            context.raise_if_cancelled()
            failed_ids.add(question_id)
            _record_failed_cause_attempt(store, session_id, question_id)
    name_merges = 0
    if specs:
        if get_client() is None and not any(spec["plan"].get("local_groups") for spec in specs):
            raise ValueError("content generation model is not configured")
        # 第二阶段（工作线程）：只做模型调用，不写状态；
        # 并发数跟随 AI 服务设置页的并发配置，网关仍按实际限速节流。
        execution = getattr(
            getattr(client, "config_gateway", None), "execution_snapshot", None
        )
        parallel_limit = max(1, int(getattr(execution, "max_in_flight", 1)))
        saved_v3: dict[str, dict[str, Any]] = {}

        def _cause_call(spec: dict[str, Any]) -> Any:
            context.raise_if_cancelled()
            if client is None:
                raise ValueError("content generation model is not configured")
            if spec["kind"] == "option":
                return _option_model_call(client, spec["plan"], spec["source"])
            return client.json_from_text(
                spec["prompt"],
                response_format=_cause_response_format(spec["qtype"]),
            )

        # 第三阶段（主线程）：按完成顺序做与串行版相同的持久化与失败登记。
        done = 0
        with ThreadPoolExecutor(
            max_workers=min(len(specs), parallel_limit),
            thread_name_prefix="cause-analysis",
        ) as executor:
            inflight = {executor.submit(_cause_call, spec): spec for spec in specs}
            while inflight:
                finished, _ = wait(inflight, return_when=FIRST_COMPLETED)
                for future in finished:
                    spec = inflight.pop(future)
                    source = spec["source"]
                    question_id = source["question_id"]
                    call_error = future.exception()
                    result = None
                    try:
                        if call_error is not None:
                            raise call_error
                        payload = future.result()
                        context.raise_if_cancelled()
                        if spec["kind"] == "option":
                            _save_option_plan(store=store, session_id=session_id,
                                              source=source, data=data,
                                              plan=spec["plan"], patterns=payload,
                                              source_label="model")
                        else:
                            payload = cause_catalog.combine_classifications(spec["plan"], payload)
                            result = save_cause_result(
                                store, session_id, source, payload, data=data)
                    except Exception:
                        context.raise_if_cancelled()
                        failed_ids.add(question_id)
                        # 首次整理的剩余步骤失败时，保留已经核实的本地证据。更新失败仍沿用旧正文。
                        local = spec["plan"].get("local_groups")
                        if local and not (stored_questions.get(question_id) or {}).get("result"):
                            try:
                                save_cause_result(store, session_id, source, {"groups": local},
                                                  data=data, origin="standard_catalog", incomplete=True)
                                partial_local_ids.add(question_id)
                            except (OSError, ValueError):
                                LOGGER.warning("could not retain local cause groups for %s", question_id)
                        if question_id not in partial_local_ids:
                            _record_failed_cause_attempt(store, session_id, question_id)
                        if spec["kind"] == "option" and call_error is not None:
                            from backend.error_patterns import save_option_analysis

                            try:
                                save_option_analysis(store, session_id, question_id, _option_failure_record(spec["plan"]))
                            except OSError:
                                LOGGER.warning("could not save cause option failure", exc_info=True)
                    else:
                        saved_ids.add(question_id)
                    if result is not None:
                        saved_v3[question_id] = {"source": source, "result": result}
                        if spec["qtype"] in FILL_TYPES:
                            try:
                                additions = additions_from_v3_result(
                                    source, result, source.get("canonical_answer"))
                                if additions:
                                    record_answer_patterns(
                                        store, session_id,
                                        parent_question_id(question_id),
                                        additions,
                                        bank_question_id=spec["ctx"].get("bank_id"),
                                    )
                            except Exception:
                                auxiliary_failed_ids.add(question_id)
                                LOGGER.warning("could not save cause answer patterns", exc_info=True)
                    done += 1
                    context.report(
                        lo + (hi - lo) * done / max(1, len(sources)),
                        progress_stage, "grouping_error_causes",
                    )
                    context.raise_if_cancelled()
        # 第四阶段（主线程）：新错法名不少于 2 个时发一次小请求统一同义名称；
        # 合并失败只记日志，不影响本场整理结果。
        try:
            request = cause_merge_request(saved_v3)
            rename = resolve_merge_request(client.json_from_text(
                request["prompt"], response_format=request["format"]), request) if request else {}
        except Exception:
            LOGGER.warning("session %s cause name merge failed", session_id, exc_info=True)
            rename = {}
        if rename:
            name_merges, merge_failures = _apply_cause_name_merges(
                store, session_id, saved_v3, rename, data)
            auxiliary_failed_ids.update(merge_failures)
    # 整理产出自动回挂题库；回挂失败只记日志，不影响本场整理结果。
    try:
        written = sync_session_patterns_to_bank(
            store, session_id, question_bank_path, bank_context, current_sources=sources)
    except Exception:
        LOGGER.warning("sync session %s patterns to bank failed", session_id, exc_info=True)
        written = 0
    # 报告任务先完成个人报告，再在该后台任务末尾分批整理教学错因。
    themes: dict[str, Any] = {"status": "skipped"}
    if retry_failed or saved_ids:
        from backend.cause_themes import run_teaching_stage

        themes = {"status": "deferred"} if defer_themes else run_teaching_stage(
            context, store, db, session_id, get_client)
    status = "ready"
    if failed_ids or auxiliary_failed_ids:
        status = "partial" if saved_ids or partial_local_ids or not failed_ids else "failed"
    return {"session_id": session_id, "kind": "causes", "failed_questions": len(failed_ids),
            "saved_question_ids": sorted(saved_ids),
            "partial_local_question_ids": sorted(partial_local_ids),
            "failed_question_ids": sorted(failed_ids),
            "auxiliary_failed_question_ids": sorted(auxiliary_failed_ids),
            "bank_patterns_written": written, "name_merges": name_merges,
            "themes": themes, "status": status}


def cause_merge_request(saved_v3):
    """本场一次同义检查。只提供词条和小问表现，不传成员、原卷或评分。"""
    library, fresh, ambiguous, scopes = {}, {}, set(), {}
    for qid, item in sorted(saved_v3.items()):
        source = item["source"]
        for row in source.get("known_patterns") or []:
            name = row.get("reason")
            if not name or generic_cause(name):
                continue
            current = library.setdefault(name, {"reason": name, "category": row.get("category")})
            if current["category"] != row.get("category"):
                ambiguous.add(name)
        for field, label in (("standard_causes", "标准"), ("reserve_causes", "备选")):
            for term in source.get(field) or []:
                name = term["name"]
                if generic_cause(name):
                    continue
                prior = library.get(name) or {}
                if (prior and prior["category"] != term["category"]) or (
                        prior.get("scope") and (prior["scope"] != label
                        or prior["definition"] != term.get("definition", ""))):
                    ambiguous.add(name)
                    continue
                library[name] = {"reason": name, "category": term["category"], "scope": label,
                                 "definition": term.get("definition", ""),
                                 "exclusions": term.get("exclusions", ""),
                                 "aliases": term.get("aliases", [])}
                scopes.setdefault(name, {})[qid] = set(term.get("step_ids") or [])
    for name, scope in scopes.items():
        library[name]["question_ids"] = sorted(scope)
    for qid, item in sorted(saved_v3.items()):
        for group in item["result"]["groups"]:
            name = group["reason"]
            if (group["kind"] not in {"error", "process"} or generic_cause(name)
                    or group.get("standard_cause_id") or group.get("teacher_edited")):
                continue
            if name in library:
                if library[name]["category"] != group["category"]:
                    ambiguous.add(name)
                continue
            bucket = fresh.setdefault(name, {"reason": name, "category": group["category"],
                                             "question_ids": [], "examples": []})
            if bucket["category"] != group["category"]:
                ambiguous.add(name)
            bucket["question_ids"].append(qid)
            examples = sorted(group["manifestations"], key=lambda v: -len(v["evidence_ids"]))
            bucket["examples"].append({"question_id": qid,
                                       "manifestations": [v["description"][:100] for v in examples[:2]]})
    fresh = {k: v for k, v in fresh.items() if k not in ambiguous}
    if len(fresh) < 2:
        return None
    library = {k: v for k, v in library.items() if k not in ambiguous and v["category"]}
    body = {"library": list(library.values()), "fresh": list(fresh.values())}
    return {"prompt": CAUSE_NAME_MERGE_PROMPT + "\n" + json.dumps(body, ensure_ascii=False),
            "format": strict_format("cause_merges", merges=array_of(object_schema(**{"from": STRING, "to": STRING}))),
            "fresh": fresh, "library": {k: v["category"] for k, v in library.items()},
            "scopes": scopes, "saved": saved_v3}


def resolve_merge_request(payload, request):
    """一个名称可能用于多题，所有关联步骤都适用才可将其统一到词条。"""
    rename = _resolve_cause_name_merges(payload, request["fresh"], request["library"])
    for name, target in list(rename.items()):
        if introduces_notation(name, target):
            del rename[name]
            continue
        scope = request["scopes"].get(target)
        if scope is None:
            continue
        for qid in request["fresh"][name]["question_ids"]:
            item = request["saved"][qid]
            units = _step_units(item["source"])
            if qid not in scope or (scope[qid] and any(
                eid not in units or units[eid][1].get("step_id") not in scope[qid]
                for g in item["result"]["groups"] if g["reason"] == name for eid in g["evidence_ids"]
            )):
                del rename[name]
                break
    return rename


def _resolve_cause_name_merges(
    payload: Any,
    fresh: dict[str, dict[str, Any]],
    library_names: dict[str, Any],
) -> dict[str, str]:
    """校验并解析合并建议：from 只接受本次新名，to 可为库中已有名或新名，
    大类必须一致且 from != to；链式合并解析到最终保留名，成环的丢弃。"""
    direct: dict[str, str] = {}
    ambiguous = set()
    for item in (payload or {}).get("merges") or []:
        if not isinstance(item, dict):
            continue
        source_name = str(item.get("from") or "").strip()
        target = str(item.get("to") or "").strip()
        if not source_name or not target or source_name == target:
            continue
        if source_name not in fresh or generic_cause(source_name) or generic_cause(target):
            continue
        if target in library_names:
            target_category = library_names[target]
        elif target in fresh:
            target_category = fresh[target].get("category")
        else:
            continue
        if target_category != fresh[source_name].get("category"):
            continue
        if direct.setdefault(source_name, target) != target:
            ambiguous.add(source_name)
    resolved: dict[str, str] = {}
    for start in direct:
        node = start
        seen = {start}
        while node in direct and node not in ambiguous:
            node = direct[node]
            if node in seen:
                break
            seen.add(node)
        if node in direct:
            continue  # 回到环内节点：整条链丢弃。
        resolved[start] = node
    return resolved


def _can_rename(group):
    return group["kind"] in {"error", "process"} and not any(
        group.get(k) for k in ("standard_cause_id", "reserve_cause_id", "teacher_edited"))


def merged_cause_payload(result, rename):
    """同义归并只替换规范名。各个具体表现及其原证据单独保留。"""
    return {
        "groups": [
            {"kind": group["kind"], "category": group.get("category"),
             "reason": rename.get(group["reason"], group["reason"]) if _can_rename(group) else group["reason"],
             "manifestation": str(variant.get("description") or ""),
             "evidence_ids": list(variant.get("evidence_ids") or []),
             "source_question_id": variant.get("source_question_id")}
            for group in result.get("groups") or [] for variant in group.get("manifestations") or []
        ],
        "positive_ids": list(result.get("positive_ids") or []),
        "uncertain_ids": list(result.get("uncertain_ids") or []),
        "answer_aliases": result.get("answer_aliases") or [],
    }


def _apply_cause_name_merges(
    store: Any,
    session_id: int,
    saved_v3: dict[str, dict[str, Any]],
    rename: dict[str, str],
    data: Any,
) -> tuple[int, set[str]]:
    """把合并后的规范名写回本题结果：由已存结果重建模型口径的 payload 重新走
    save_cause_result，normalize 会合并同名分组并去重人数。返回合并数和辅助写入失败题号。"""
    applied: dict[str, set[str]] = {}
    failed_ids: set[str] = set()
    for question_id, item in saved_v3.items():
        result = item["result"]
        groups = result.get("groups") or []
        if not any(_can_rename(group) and group["reason"] in rename for group in groups):
            continue
        payload = merged_cause_payload(result, rename)
        try:
            with _save_lock:
                entry = ((((store.load(session_id) or {}).get("cause_analysis") or {})
                          .get("questions") or {}).get(question_id)) or {}
                if entry.get("result") != result or entry.get("needs_update"):
                    continue
                save_cause_result(
                    store, session_id, item["source"], payload, prior_issues=result.get("review_issues", []),
                    origin=entry.get("origin") or "model", data=data,
                )
        except (OSError, ValueError):
            failed_ids.add(question_id)
            LOGGER.warning("could not save merged cause name for %s", question_id, exc_info=True)
            continue
        for group in groups:
            reason = str(group.get("reason") or "")
            if _can_rename(group) and reason in rename:
                applied.setdefault(reason, set()).add(question_id)
    recorded = [
        {"from": source_name, "to": rename[source_name],
         "question_ids": sorted(question_ids)}
        for source_name, question_ids in applied.items()
        if question_ids
    ]
    if recorded:
        cause = dict((store.load(session_id) or {}).get("cause_analysis") or {})
        cause["name_merges"] = {
            "cause_name_merges": recorded,
            "merged_at": _now_iso(),
        }
        try:
            store.save(session_id, cause_analysis=cause)
        except OSError:
            failed_ids.update(qid for question_ids in applied.values() for qid in question_ids)
            LOGGER.warning("could not save cause name merge summary", exc_info=True)
    return len(recorded), failed_ids


def _saved_uses_step_evidence(saved: dict[str, Any]) -> bool:
    source = saved.get("input") if isinstance(saved.get("input"), dict) else {}
    if isinstance(source.get("by_step"), bool):
        return source["by_step"]
    return any(isinstance(item, dict) and item.get("failed_steps")
               for item in source.get("evidence") or [])


def _saved_evidence_members(
    data: Any, source: dict[str, Any], *, by_step: bool | None = None,
) -> dict[str, set[int]]:
    """读保存的成员编号；早期输入仅按当时证据形状补对应，不校验新旧。"""
    allowed = {student.student_id for student in data.students}
    explicit = source.get("evidence_students")
    if isinstance(explicit, dict):
        return {str(key): {value for value in values if isinstance(value, int) and value in allowed}
                for key, values in explicit.items() if isinstance(values, (list, tuple, set))}
    evidence = [item for item in source.get("evidence") or [] if isinstance(item, dict)]
    if by_step is None:
        by_step = source.get("by_step") if isinstance(source.get("by_step"), bool) else any(item.get("failed_steps") for item in evidence)
    out: dict[str, set[int]] = {str(item.get("id") or ""): set() for item in evidence}
    prepared = []
    for item in evidence:
        saved = {key: value for key, value in item.items() if key not in ("id", "student_ids")}
        if not by_step:
            saved.pop("failed_steps", None)
        structured = any(key in saved for key in ("student_answer", "evidence_steps", "previous_answers"))
        prepared.append((str(item.get("id") or ""), _evidence_key(saved) if structured else None, saved.get("text")))
    uses_structured_evidence = any(key is not None for _, key, _ in prepared)
    has_answer_state = any("answer_state" in item for item in evidence)
    question_id = str(source.get("question_id") or "")
    for student in data.students:
        for record in student.records:
            if record.question_id != question_id or not record.lost:
                continue
            current = _cause_evidence(student, record, data, by_step=by_step)
            if not has_answer_state:
                current.pop("answer_state", None)
            current_key = _evidence_key(current) if uses_structured_evidence else None
            for evidence_id, saved_key, saved_text in prepared:
                matches = saved_key == current_key if saved_key is not None else saved_text == current["text"]
                if matches:
                    out[evidence_id].add(student.student_id)
    return out


def _index_saved_error_records(state: Any, data: Any, sources: list[dict[str, Any]] | None = None,
                               *, question_ids: set[str] | None = None) -> dict:
    envelopes = (state or {}).get("error_records") or {}
    questions = ((state or {}).get("cause_analysis") or {}).get("questions") or {}
    sources_by_id = {source["question_id"]: source for source in sources} if sources is not None else None
    out: dict = {}
    for question_id in set(envelopes) | set(questions):
        if question_ids is not None and question_id not in question_ids:
            continue
        envelope = envelopes.get(question_id) or {}
        rows = envelope.get("records")
        if not isinstance(rows, list):
            saved = questions.get(question_id) or {}
            source = saved.get("input")
            if not isinstance(source, dict):
                if sources_by_id is None:
                    sources_by_id = {source["question_id"]: source for source in build_cause_inputs(data)}
                source = sources_by_id.get(question_id)
            if not isinstance(saved.get("result"), dict) or not isinstance(source, dict):
                continue
            rows = student_error_records(data, source, saved["result"], by_step=_saved_uses_step_evidence(saved))
        by_student: dict = {}
        for row in rows:
            if not isinstance(row, dict) or str(row.get("question_id") or question_id) != str(question_id):
                continue
            student_id = row.get("student_id")
            if isinstance(student_id, int):
                by_student.setdefault(student_id, []).append(row)
        out[question_id] = by_student
    return out



def student_error_map(
    state: Any, student: Any, sources: list[dict[str, Any]] | None, data: Any,
    *, _prepared: dict | None = None,
) -> dict[str, list[dict[str, Any]]]:
    """按学生与题目编号读取已存错因；改动提醒不排除旧归类。"""
    index = _index_saved_error_records(state, data, sources) if _prepared is None else _prepared
    out: dict[str, list[dict[str, Any]]] = {}
    for record in student.records:
        if not record.lost:
            continue
        rows = index.get(record.question_id, {}).get(student.student_id, [])
        if rows:
            out[record.question_id] = [
                {**row, "score": record.score, "max_score": record.max_score,
                 "lost_points": record.lost_points}
                for row in rows
            ]
    return out


def collect_student_error_index(store: Any, session_ids: Iterable[int], *, db: Any,
                                data_root: Path | None = None) -> dict[int, dict[str, dict[str, set[int]]]]:
    """跨场次历史错因索引：{student_id: {"categories": {大类: {场次id}}, "patterns": {错法名: {场次id}}}}。

    历史场次同样直接读取已保存归类，按当前选择的学生和失分范围统计。
    """
    index: dict[int, dict[str, dict[str, set[int]]]] = {}
    for sid in session_ids:
        students = session_error_records(db, sid, store.state_dir.parent, data_root=data_root)
        for questions in students.values():
            for row in (row for rows in questions.values() for row in rows):
                student_id = row.get("student_id")
                if not isinstance(student_id, int):
                    continue
                entry = index.setdefault(student_id, {"categories": {}, "patterns": {}})
                category = row.get("category")
                if category:
                    entry["categories"].setdefault(str(category), set()).add(int(sid))
                pattern = row.get("pattern")
                if pattern:
                    entry["patterns"].setdefault(str(pattern), set()).add(int(sid))
    return index


def _map_session_error_records(
    db: Any, state: dict, data: Any, *, sources: list[dict[str, Any]] | None,
    question_ids: set[str] | None, include_skills: bool,
) -> dict[int, dict[str, list[dict[str, Any]]]]:
    prepared = _index_saved_error_records(state, data, sources, question_ids=question_ids)
    out: dict[int, dict[str, list[dict[str, Any]]]] = {}
    for student in data.students:
        mapped = student_error_map(state, student, sources, data, _prepared=prepared)
        if mapped:
            out[int(student.student_id)] = mapped
    if include_skills:
        _enrich_error_record_skills(data, out, db)
    return out


def diagnosis_session_error_records(
    db: Any, session_id: int, reports_dir: Path, *, data_root: Path,
) -> dict[int, dict[str, list[dict[str, Any]]]]:
    """供诊断读取整场错因。记录不齐或首次读取失败时，用报告入口重新读取。"""
    try:
        state = ClassAnalysisStateStore(reports_dir).load(session_id)
        envelopes = (state or {}).get("error_records") or {}
        cause = (state or {}).get("cause_analysis") or {}
        questions = (cause.get("questions") or {}) if isinstance(cause, dict) else None
        question_ids = (
            set(envelopes) | set(questions)
            if isinstance(envelopes, dict) and isinstance(questions, dict) else ()
        )
        if question_ids and not state.get("read_error") and all(
            isinstance(envelopes.get(question_id), dict)
            and isinstance(envelopes[question_id].get("records"), list)
            for question_id in question_ids
        ):
            from backend.session_analysis import assemble_session_analysis

            data = assemble_session_analysis(
                db, session_id, data_root=data_root, page_only=True, include_answer_evidence=False,
            )
            return _map_session_error_records(
                db, state, data, sources=[], question_ids=None, include_skills=True,
            )
    except Exception:
        pass
    return session_error_records(db, session_id, reports_dir, data_root=data_root)


def session_error_records(
    db: Any, session_id: int, reports_dir: Path,
    *, data_root: Path | None = None, student_ids: set[int] | None = None,
    include_skills: bool = True, pattern_names: set[str] | None = None,
) -> dict[int, dict[str, list[dict[str, Any]]]]:
    """本场全部学生的物化错因记录 {student_id: {question_id: [记录]}}。

    已存记录按稳定学生与题目编号归属；没有物化记录的旧输入在内存补对应。
    读取不改写保存文件，也不比较题面、解析或分析版本。
    """
    try:
        state = ClassAnalysisStateStore(Path(reports_dir)).load(int(session_id))
        if not state:
            return {}
        from backend.session_analysis import assemble_session_analysis
        envelopes = state.get("error_records") or {}
        questions = (state.get("cause_analysis") or {}).get("questions") or {}
        question_ids = None
        if pattern_names is not None:
            question_ids = set()
            for qid in envelopes.keys() | questions.keys():
                rows = (envelopes.get(qid) or {}).get("records")
                if isinstance(rows, list):
                    if any(
                        isinstance(row, dict)
                        and isinstance(row.get("student_id"), int)
                        and (student_ids is None or row.get("student_id") in student_ids)
                        and str(row.get("pattern") or "") in pattern_names
                        for row in rows
                    ):
                        question_ids.add(qid)
                elif isinstance((questions.get(qid) or {}).get("result"), dict):
                    # Old records still go through the existing evidence matching.
                    question_ids.add(qid)
            if not question_ids:
                return {}
        needs_evidence = any(
            not isinstance((envelopes.get(qid) or {}).get("records"), list)
            for qid in questions if question_ids is None or qid in question_ids
        )
        data = assemble_session_analysis(db, int(session_id), data_root=data_root, page_only=True,
                                        include_answer_evidence=needs_evidence)
        if student_ids is not None:
            from dataclasses import replace
            data = replace(data, students=[student for student in data.students if student.student_id in student_ids])
        return _map_session_error_records(
            db, state, data, sources=None, question_ids=question_ids, include_skills=include_skills,
        )
    except Exception:
        LOGGER.warning("load session %s error records failed", session_id, exc_info=True)
        return {}


def _enrich_error_record_skills(data: Any, out: dict[int, dict[str, list[dict[str, Any]]]], db: Any) -> None:
    """给物化记录补充技能链接；任何失败只跳过补充，绝不丢记录。"""
    try:
        from backend.session_analysis import parent_question_id, question_bank_db_path
        from question_bank.solution_evidence.knowledge_links import load_point_links
        from backend.scan_grading.solution_answer_guard import rubric_scoring_unit_steps

        bank_path = question_bank_db_path(Path(db.db_path))
        rubric = getattr(data, "rubric", None)
        if bank_path is None or not isinstance(rubric, dict):
            return
        rubric_questions = {
            str(question.get("question_id") or ""): question
            for question in rubric.get("questions") or []
            if isinstance(question, dict)
        }
        version_by_qid = {
            source_qid: next(
                (str(question.get("source_evidence_version_id") or "")
                 for qid, question in rubric_questions.items()
                 if parent_question_id(qid) == parent_question_id(source_qid)
                 and question.get("source_evidence_version_id")),
                "",
            )
            for source_qid in {
                str(row.get("question_id") or "")
                for by_question in out.values() for rows in by_question.values() for row in rows
            }
        }
        versions = {version for version in version_by_qid.values() if version} | {
            str(row.get("evidence_version_id") or "")
            for by_question in out.values() for rows in by_question.values() for row in rows
            if row.get("evidence_version_id")
        }
        if not versions:
            return
        grouped = load_point_links(bank_path, sorted(versions), None)
        question_point_ids = {
            qid: list(dict.fromkeys(
                str(point)
                for step in rubric_scoring_unit_steps(rubric, qid)
                for point in step.get("evidence_point_ids") or []
            ))
            for qid in version_by_qid
        }

        def direct_keys(version_id: str, point_ids: Iterable[str]) -> list[str]:
            return sorted({
                str(link.stable_key)
                for point_id in point_ids
                for link in grouped.get(version_id, {}).get(str(point_id), ())
                if link.role == "direct" and link.resolution_status == "resolved"
                and str(link.stable_key or "").startswith("sk_")
            })

        rows = [
            row
            for by_question in out.values() for entries in by_question.values() for row in entries
        ]
        enriched: list[tuple[dict[str, Any], list[str], str | None]] = []
        for row in rows:
            if row.get("evidence_version_id") and row.get("evidence_point_ids"):
                enriched.append((
                    row,
                    direct_keys(str(row["evidence_version_id"]), row["evidence_point_ids"]),
                    "step",
                ))
                continue
            keys = direct_keys(
                version_by_qid.get(str(row.get("question_id") or ""), ""),
                question_point_ids.get(str(row.get("question_id") or ""), []),
            )
            enriched.append((row, keys if len(keys) == 1 else [], "question" if len(keys) == 1 else None))
        for row, keys, basis in enriched:
            row["skill_keys"] = keys
            row["skill_basis"] = basis
    except Exception:
        LOGGER.warning("enrich error record skills failed", exc_info=True)


def question_category_counts(
    records_by_student: dict[int, dict[str, list[dict[str, Any]]]],
    student_ids: Iterable[int] | None = None,
) -> dict[str, list[tuple[str, int]]]:
    """{question_id: [(大类, 学生数)]}：每大类按去重学生数统计，降序。"""
    from backend.error_causes import CAUSE_CATEGORIES

    allowed = {int(sid) for sid in student_ids} if student_ids is not None else None
    per_question: dict[str, dict[str, set[int]]] = {}
    for sid, by_question in (records_by_student or {}).items():
        try:
            student_id = int(sid)
        except (TypeError, ValueError):
            continue
        if allowed is not None and student_id not in allowed:
            continue
        for qid, rows in (by_question or {}).items():
            buckets = per_question.setdefault(str(qid), {})
            for row in rows or []:
                category = str(row.get("category") or "").strip()
                if category:
                    buckets.setdefault(category, set()).add(student_id)
    order = {name: index for index, name in enumerate(CAUSE_CATEGORIES)}
    return {
        qid: sorted(
            ((category, len(members)) for category, members in buckets.items()),
            key=lambda item: (-item[1], order.get(item[0], len(order)), item[0]),
        )
        for qid, buckets in per_question.items()
    }


class CausePatternEditError(Exception):
    """错法修改失败；code 供 API 层映射为 409/422。"""

    def __init__(self, code: str, message: str, status: int = 409) -> None:
        super().__init__(message)
        self.code = code
        self.status = status


def edit_cause_pattern(
    store: Any, session_id: int, *,
    question_id: str, kind: str, reason: str, new_reason: str,
    category: str | None,
    question_bank_path: Path | None = None,
    bank_context: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """教师修改错法名称/大类（可选操作，非必经步骤）。

    已关联题库时先把本场整理结果回挂，再按选项/错误答案触发位或主观题
    具体错法的改名记录找到当前条目；不能确定旧主观题错法的对应关系时
    提示核对。未关联时仅改会话状态。会话内同步更新错因分组、物化记录、
    选项诊断与填空候选库中的同名条目，并标记 ``teacher_edited``。
    """
    from backend.error_patterns import (
        answer_pattern_map,
        bank_confirmed_triggers,
        option_analysis_entries,
        sync_session_patterns_to_bank,
    )
    from backend.session_analysis import parent_question_id
    from question_bank.services.error_pattern_service import (
        current_pattern_for_snapshot,
        preferred_active_patterns,
        rename_patterns,
    )

    question_id = str(question_id)
    kind = str(kind or "").strip()
    reason = str(reason or "").strip()
    new_reason = str(new_reason or "").strip()
    if not new_reason:
        raise CausePatternEditError(
            "cause_pattern_name_blank", "错法名称不能为空", status=422)
    state = store.load(session_id) or {}
    questions = dict(((state.get("cause_analysis") or {}).get("questions")) or {})
    saved = questions.get(question_id) or {}
    if not isinstance(saved.get("result"), dict):
        raise CausePatternEditError(
            "cause_pattern_not_ready", "该题尚未保存错因整理结果，不能修改错法")
    group = next(
        (item for item in saved["result"].get("groups") or []
         if isinstance(item, dict)
         and str(item.get("reason") or "").strip() == reason
         and str(item.get("kind") or "") == kind),
        None,
    )
    if group is None:
        raise CausePatternEditError(
            "cause_pattern_group_missing", "未找到对应的错因分组，请先重新整理错因")
    if sum(item.get("reason") == reason and item.get("kind") == kind
           for item in saved["result"]["groups"]) > 1:
        raise CausePatternEditError("cause_pattern_ambiguous", "同名错法属于不同大类，无法唯一定位")
    if kind not in ("error", "process"):
        raise CausePatternEditError(
            "cause_pattern_category_invalid", "仅错误与过程类分组支持修改", status=422)
    category = normalize_cause_category(category)
    if category is None or category not in CAUSE_KIND_CATEGORIES[kind]:
        raise CausePatternEditError(
            "cause_pattern_category_invalid", "错误大类与分组类型不匹配", status=422)

    parent = parent_question_id(question_id)
    ctx = (bank_context or {}).get(parent) or {}
    if question_bank_path is not None and ctx.get("bank_ids"):
        sync_session_patterns_to_bank(store, session_id, question_bank_path, bank_context)
        triggers: set[tuple[str, str]] = set()
        for qid, entry in option_analysis_entries(state).items():
            if parent_question_id(str(qid)) != parent or not isinstance(entry, dict):
                continue
            analysis = entry.get("analysis")
            if not isinstance(analysis, dict):
                continue
            for letter, item in analysis.items():
                if isinstance(item, dict) and str(item.get("pattern") or "").strip() == reason:
                    triggers.add(("option", str(letter)))
        for answer, item in (answer_pattern_map(state).get(parent) or {}).items():
            if str(answer).startswith("_") or not isinstance(item, dict):
                continue
            if str(item.get("pattern") or "").strip() == reason[:40]:
                triggers.add(("wrong_answer", str(answer)))
        bank_rows = bank_confirmed_triggers(question_bank_path, ctx["bank_ids"])
        current = preferred_active_patterns(
            row for bank_id in ctx["bank_ids"] for row in bank_rows.get(bank_id) or []
        )
        targets = [
            row for row in current
            if (row["trigger_kind"], row["trigger_value"]) in triggers
        ]
        if not targets and not triggers:
            from backend.error_patterns import cause_group_bank_triggers
            from question_bank.database.schema import connect

            envelope = ((state.get("error_records") or {}).get(question_id)) or {}
            candidates = cause_group_bank_triggers(
                saved, group, envelope.get("records"))
            with connect(question_bank_path) as conn:
                for bank_id in ctx["bank_ids"]:
                    for trigger_kind, trigger_value in candidates:
                        target = current_pattern_for_snapshot(
                            conn, question_id=int(bank_id), old_pattern=reason,
                            trigger_kind=trigger_kind, trigger_value=trigger_value,
                        )
                        if target is not None and all(
                            target["id"] != existing["id"] for existing in targets
                        ):
                            targets.append(target)
        if targets:
            from question_bank.database.schema import connect

            with connect(question_bank_path) as conn:
                for row in targets:
                    rename_patterns(
                        question_bank_path, question_ids=[row["question_id"]],
                        pattern_id=row["id"], old_pattern=row["pattern"],
                        new_pattern=new_reason, category=category, connection=conn,
                    )
        else:
            changed = rename_patterns(
                question_bank_path, question_ids=ctx["bank_ids"],
                old_pattern=reason, new_pattern=new_reason, category=category,
            )
            if not changed:
                from backend.error_patterns import cause_group_bank_triggers

                envelope = ((state.get("error_records") or {}).get(question_id)) or {}
                candidates = set(cause_group_bank_triggers(
                    saved, group, envelope.get("records")))
                archived = any(
                    row["status"] == "merged" and row["pattern"] == reason
                    and (row["trigger_kind"], row["trigger_value"]) in candidates
                    for rows in bank_rows.values() for row in rows
                )
                if archived:
                    raise CausePatternEditError(
                        "cause_pattern_bank_changed",
                        "题库错法已被调整，无法确定当前对应条目，请在题目详情核对后重试",
                    )

    original_category = group.get("category")
    for key in ("standard_cause_id", "review_digests", "reserve_cause_id", "reserve_term", "reserve_digests"):
        group.pop(key, None)
    group["reason"] = new_reason
    group["category"] = category
    group["teacher_edited"] = True
    saved.pop("local_only_partial", None)
    from backend.teaching_causes import group_key
    prior_theme = ((state.get("cause_themes") or {}).get("groups") or {}).get(
        group_key(question_id, original_category, reason))
    store_fields: dict[str, Any] = {"cause_analysis": {**state["cause_analysis"], "questions": questions}}

    records_state = dict(state.get("error_records") or {})
    envelope = records_state.get(question_id)
    if isinstance(envelope, dict) and isinstance(envelope.get("records"), list):
        for row in envelope["records"]:
            if (str(row.get("pattern") or "").strip() == reason and row.get("kind") == kind
                    and row.get("category") == original_category):
                row.pop("standard_cause_id", None)
                row.pop("reserve_cause_id", None)
                row["pattern"] = new_reason
                row["category"] = category
        store_fields["error_records"] = records_state

    option_entries = dict(option_analysis_entries(state))
    touched_option = False
    for qid, entry in option_entries.items():
        if parent_question_id(str(qid)) != parent or not isinstance(entry, dict):
            continue
        analysis = entry.get("analysis")
        if not isinstance(analysis, dict):
            continue
        for item in analysis.values():
            if isinstance(item, dict) and str(item.get("pattern") or "").strip() == reason:
                item["pattern"] = new_reason
                item["category"] = category
                touched_option = True
    if touched_option:
        store_fields["option_analysis"] = option_entries

    library = {key: dict(value) for key, value in answer_pattern_map(state).items()}
    bucket = library.get(parent)
    touched_answers = False
    if isinstance(bucket, dict):
        for answer, item in bucket.items():
            if str(answer).startswith("_") or not isinstance(item, dict):
                continue
            if str(item.get("pattern") or "").strip() == reason[:40]:
                item["pattern"] = new_reason[:40]
                item["category"] = category
                touched_answers = True
    if touched_answers:
        store_fields["answer_patterns"] = library

    store.save(session_id, **store_fields)
    try:
        from backend.cause_themes import carry_theme_on_rename

        carry_theme_on_rename(store, session_id, old_reason=reason,
                              new_reason=new_reason, category=category, qid=question_id,
                              prior=prior_theme)
    except Exception:
        LOGGER.warning("carry cause theme on rename failed for session %s",
                       session_id, exc_info=True)
    return {"ok": True, "question_id": question_id, "reason": new_reason,
            "category": category, "bank_linked": bool(ctx.get("bank_ids"))}


def class_question_preview(
    db: GradingRepositoryAccess, session_id: int, question_id: str, *, source_service: Any,
    current_part_only: bool = False,
) -> dict[str, Any]:
    """按需读取考试绑定的原题，复用配置页图文投影及图片读取入口。"""
    from backend.config_workspace.sources import _project_config_rich_blocks
    from backend.question_id_contract import canonical_part_id, question_id_coordinates
    from backend.review.question_preview import (
        printed_part_number,
        review_display_text,
        select_review_question_blocks,
    )
    from backend.session_analysis import (
        infer_data_root,
        load_rubric,
        parent_question_id,
    )

    repositories = as_grading_repositories(db)
    session = repositories.sessions.get_grading_session(session_id) or {}
    root = infer_data_root(repositories.db_path)
    parent = parent_question_id(question_id)
    coordinates = question_id_coordinates(question_id) if current_part_only else None
    part_index = coordinates[1] if coordinates else None
    bound_source = str(session.get("source_paper_sha256") or "").strip()
    original = None
    if bound_source:
        try:
            original = source_service.load_active_question_public(
                session_id=session_id, question_id=parent, expected_sha256=bound_source,
            )
        except (OSError, ValueError, RuntimeError):
            pass
    if original is not None and part_index is None:
        content = original["rich_content"]
        return {
            "question_id": question_id,
            "parent_question_id": parent,
            "text": original["question_preview"],
            "rich_content": {**content, "answer_blocks": [], "answer_block_count": 0,
                             "available": bool(content["question_blocks"])},
            "notice": "",
        }

    rubric = load_rubric(session, root)
    question = next((item for item in rubric.get("questions", []) if isinstance(item, dict)
                     and parent_question_id(str(item.get("question_id") or "")) == parent), {})
    text = next((str(question[key]).strip() for key in ("question_html", "question_text", "text", "stem")
                 if question.get(key)), "")
    full_text = bool(text)
    text = text or str(question.get("stem_summary") or "")
    options = question.get("options")
    if isinstance(options, dict):
        text += "\n" + "\n".join(f"{label}. {value}" for label, value in options.items())
    elif isinstance(options, list):
        text += "\n" + "\n".join(str(value) for value in options)
    text = review_display_text(text)
    blocks = _project_config_rich_blocks(text, calculation_stem=True)
    notice = ("原文件预览不可用，显示考试配置中的题目文字。" if full_text else
              "未找到可预览的完整原题，以下仅为已保存的题干摘要。")
    if part_index is not None:
        part_id = canonical_part_id(parent, part_index)
        parts = [item for item in question.get("parts", []) if isinstance(item, dict)]
        part = next((item for item in parts if item.get("part_id") == part_id), {})
        part_number = printed_part_number(str(part.get("part_label") or part.get("label") or ""), part_index)
        source_blocks = original["rich_content"]["question_blocks"] if original else []
        selected = select_review_question_blocks(source_blocks, part_number, part_count=len(parts)) if part_number else []
        if selected:
            notice = ""
        elif part_number:
            selected = select_review_question_blocks(blocks, part_number, part_count=len(parts))
        if selected:
            text = "\n".join(block["text"] for block in selected)
            blocks = selected
        else:
            fields = ("question_html", "question_text", "text", "stem", "stem_summary")
            part_text = next((review_display_text(str(part[field])) for field in fields if part.get(field)), "")
            text = part_text if part_text != text else ""
            blocks = _project_config_rich_blocks(text)
            notice = ("显示考试配置中保存的小问内容。" if blocks else
                      "现有资料无法单独显示这小问的原题。")
    return {
        "question_id": question_id,
        "parent_question_id": parent,
        "text": text,
        "rich_content": {"available": bool(blocks), "question_block_count": len(blocks),
                         "answer_block_count": 0, "question_blocks": blocks, "answer_blocks": []},
        "notice": notice,
    }

# 状态文件 status 取值：ready / failed / not_configured；None 表示从未生成。
_STATE_STATUSES = frozenset({"ready", "failed", "not_configured"})

_save_lock = threading.RLock()  # 审核一批历史分组时，持锁核对后仍通过 store.save 原子替换。


def _now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


class ClassAnalysisStateStore:
    """每场次一个状态文件；旧格式原地读取，损坏时提示并保留原文件。"""

    def __init__(self, reports_dir: Path) -> None:
        self.state_dir = Path(reports_dir) / CLASS_ANALYSIS_STATE_DIRNAME

    def _path(self, session_id: int) -> Path:
        return self.state_dir / f"{int(session_id)}.json"

    @staticmethod
    def _default() -> dict[str, Any]:
        return {
            "auto_generate": True,
            "status": None,
            "generated_at": None,
            "small_sample": False,
            "cause_analysis": None,
            "error_records": {},
            "option_analysis": {},
            "answer_patterns": {},
        }

    def load(self, session_id: int) -> dict[str, Any] | None:
        try:
            payload = json.loads(self._path(session_id).read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            return {**self._default(), "read_error": "保存的错因和报告文件无法读取，原文件已保留。"}
        if not isinstance(payload, dict):
            return {**self._default(), "read_error": "保存的错因和报告内容无法读取，原文件已保留。"}
        state = self._default()
        state.update({key: value for key, value in payload.items() if key not in {"version", "results_version"}})
        if state["status"] not in _STATE_STATUSES:
            state["status"] = None
        state["auto_generate"] = bool(state["auto_generate"])
        return state

    def save(self, session_id: int, **fields: Any) -> dict[str, Any]:
        """合并写入（保留未提及字段，如 auto_generate 开关），原子替换。"""
        with _save_lock:
            state = self.load(session_id) or self._default()
            if state.get("read_error"):
                raise ValueError(state["read_error"])
            state.update(fields)
            self.state_dir.mkdir(parents=True, exist_ok=True)
            target = self._path(session_id)
            temp = target.with_name(f".{target.stem}.tmp")
            from backend.files.storage_ledger import track_storage_paths
            from integration.data_generation import notify_source_file_write

            with track_storage_paths(self.state_dir.parent.parent, target, temp):
                try:
                    temp.write_text(
                        json.dumps(state, ensure_ascii=False),
                        encoding="utf-8",
                    )
                    os.replace(temp, target)
                except OSError:
                    temp.unlink(missing_ok=True)
                    raise
                notify_source_file_write(self.state_dir)
            return state

    def set_auto_generate(self, session_id: int, enabled: bool) -> dict[str, Any]:
        return self.save(session_id, auto_generate=bool(enabled))


def submit_class_analysis_generate(
    *,
    manager: JobManager,
    session_id: int,
    mode: str = "manual",
    regenerate_existing: bool = False,
) -> JobRecord:
    """提交「AI 整理」管线 job；已有 queued/running 同类 job 时直接复用返回。"""
    payload = {
        "session_id": int(session_id),
        "kind": "pipeline",
        "mode": "auto" if mode == "auto" else "manual",
        "regenerate_existing": bool(regenerate_existing) and mode != "auto",
    }
    try:
        return manager.submit_unique_active(CLASS_ANALYSIS_JOB_TYPE, payload)
    except ActiveJobExistsError:
        jobs, _total = manager.list(
            session_id=int(session_id),
            job_types=(CLASS_ANALYSIS_JOB_TYPE,),
            statuses=("queued", "running"),
            limit=1,
        )
        if jobs:
            return jobs[0]
        raise


def run_class_analysis_generate(
    context: JobContext,
    *,
    db_path: Path,
    reports_dir: Path,
    data_root: Path | None,
    llm_client_factory: Callable[[], Any] | None,
    exporter_factory: Callable[..., Any] | None = None,
) -> dict[str, object]:
    """错因整理与个人报告的统一整理任务。"""
    if context.payload.get("session_id") is None:
        raise ValueError("session_id is required")
    if str(context.payload.get("kind") or "") != "pipeline":
        raise ValueError(
            f"unsupported class_analysis_generate kind: {context.payload.get('kind')!r}"
        )
    # 延迟导入：backend.report_pipeline 反向引用本模块的整理与状态函数。
    from backend.report_pipeline import run_report_pipeline

    return run_report_pipeline(
        context,
        db_path=Path(db_path),
        reports_dir=Path(reports_dir),
        data_root=data_root,
        llm_client_factory=llm_client_factory,
        exporter_factory=exporter_factory,
    )
