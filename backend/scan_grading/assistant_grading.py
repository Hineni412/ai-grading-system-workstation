"""Prepare frozen scan evidence and publish validated external grading."""
from __future__ import annotations

import hashlib
import json
import os
import re
from collections import Counter
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import UUID, uuid4

import fastjsonschema

from backend.answer_regions.answer_region_geometry import answer_regions_with_template_source_sizes
from backend.config_workspace.atomic import write_json_atomic
from backend.config_workspace.publish import load_editor_config
from backend.config_workspace.sources import ConfigSourceError, ConfigSourceService
from backend.files.page_archive import resolve_original_page_path
from backend.files.storage_ledger import track_storage_paths
from backend.llm.structured_output import (
    INTEGER, STRING, array_of, object_schema, parse_strict_json, response_validator, strict_format,
)
from backend.question_id_contract import canonicalize_grading_config_payload
from backend.scan_grading.ai_batch_grading_service import (
    FullPageEvidenceBuilder, PaperEntry, _build_result, _detail_full_score, _major_reference_image,
    build_ai_major_prompt, build_major_question_specs, validate_ai_major_response,
)
from backend.scan_grading.answer_normalizer import match_fill_blank_answer, numeric_variable_assignment
from backend.scan_grading.grading_service import _attach_enhanced_paths, apply_scan_manual_decisions
from backend.scan_grading.objective_batch_recognition_service import (
    OBJECTIVE_AUTO_SCORE_MIN_CONFIDENCE, ObjectivePaperAtlasBuilder, ObjectivePaperEntry,
    _choice_answer_labels, _choice_option_labels, _normalize_choice_text,
    build_objective_question_specs, validate_objective_paper_response,
)
from backend.scan_grading.paper_assignment import corrected_scan_decisions, graded_paper_assignments
from backend.scan_grading.scanner import ScanAnalysis
from backend.scan_grading.scoring_prompt_rules import (
    CHOICE_READING_RULES, DISCARDED_WORK_RULES, FILL_UNDERLINE_READING_RULES, OBJECTIVE_CAUSE_RULE,
    major_response_format, objective_response_format,
)
from backend.scan_grading.solution_answer_guard import integer_business_score, rubric_scoring_unit_steps
from integration.question_tag_projection_service import QuestionTagProjectionService


_OBSERVATION_FIELDS = (
    "question_id", "question_type", "recognized_answer", "confidence", "answer_state",
    "has_discarded_content", "answer_evidence", "answer_evidence_box", "answer_regions",
)


class AssistantGradingError(ValueError):
    """A task or a paper result needs correction before publication."""


def _observation_schema(specs):
    types = [spec.question_type for spec in specs]
    source = objective_response_format(types)["schema"]["properties"]["answers"]["items"]["properties"]
    fields = {name: source[name] for name in _OBSERVATION_FIELDS}
    fields["recognized_answer"] = STRING
    fields["candidate_readings"] = array_of(STRING)
    if "choice" in types:
        fields["option_labels"] = source["option_labels"]
    return object_schema(**fields)


def _result_format(specs, *, with_causes=False):
    return strict_format(
        "assistant_scan_grading",
        paper_key=STRING,
        student_id=INTEGER,
        objective=array_of(_observation_schema(specs)),
        subjective=array_of(major_response_format(with_causes=with_causes)["schema"]),
    )


def _task_directory(workspace, task_id: str) -> Path:
    try:
        identifier = str(UUID(task_id))
    except (ValueError, AttributeError) as exc:
        raise AssistantGradingError("批改任务编号无效。") from exc
    return (workspace.data_root or workspace.exams_root.parent) / "assistant_tasks" / "grading" / identifier


def _load_configuration(db, session_id, binding):
    current = load_editor_config(db, session_id)
    if current.revision != binding["config_revision"]:
        raise AssistantGradingError("评分依据已变更，请重新领取批改任务。")
    return current.session, canonicalize_grading_config_payload(current.payload)


def _choice_answers(spec) -> set[str]:
    answers = _choice_answer_labels(spec.standard_answer)
    if not answers or not all(re.fullmatch("[A-F]", answer) for answer in answers):
        raise AssistantGradingError(f"{spec.question_id}的选择题参考答案缺少有效选项字母。")
    return answers


def _check_objective_rules(specs, session, root):
    printed = {}
    bound_source = session.get("source_paper_sha256")
    if bound_source:
        try:
            source = ConfigSourceService(root / "config" / "uploaded").load_active_record(
                session_id=int(session["id"]), include_media=False, include_whole_pages=False,
            )
        except ConfigSourceError:
            source = None
        if source and source.sha256 == bound_source:
            for block in source.private_blocks:
                labels = _choice_option_labels({**block, "question_text": block.get("question_text") or block.get("text")})
                if labels:
                    printed[str(block.get("question_id"))] = labels
    validated = []
    for spec in specs:
        if not spec.standard_answer or spec.max_score <= 0 or integer_business_score(spec.max_score) is None:
            raise AssistantGradingError(f"{spec.question_id}缺少参考答案或满分。")
        if spec.question_type == "choice":
            declared = _choice_option_labels(spec.rubric, allow_text=False)
            observed = printed.get(spec.question_id)
            if declared and observed and declared != observed:
                raise AssistantGradingError(
                    f"{spec.question_id}的评分依据列出{'、'.join(declared)}，"
                    f"已发布题面列出{'、'.join(observed)}，请先核对选项标签。"
                )
            available = observed or declared or _choice_option_labels(spec.rubric)
            answers = _choice_answers(spec)
            if available and not answers <= set(available):
                raise AssistantGradingError(f"{spec.question_id}的参考选项不在题面选项中。")
            spec = replace(spec, rubric={"option_labels": available})
        validated.append(spec)
    return validated


def _conditional_fill(spec):
    return any(isinstance(node, dict) and node.get("answer_kind") == "conditions" for node in (
        spec.rubric, *(spec.rubric.get("parts") or []), *rubric_scoring_unit_steps(spec.rubric, spec.question_id),
    ))


def _solution_variables(specs, answer_key):
    edited = {
        node.get("question_id") for node in answer_key.get("questions", [])
        if isinstance(node, dict) and (node.get("_manual_accepted_forms") or any(
            isinstance(part, dict) and part.get("_manual_accepted_forms") for part in node.get("parts") or []
        ))
    }
    variables = {}
    for spec in specs:
        if spec.question_type != "fill_blank" or spec.question_id not in edited or _conditional_fill(spec):
            continue
        forms = spec.standard_answer if isinstance(spec.standard_answer, list) else [spec.standard_answer]
        assignments = [numeric_variable_assignment(form) for form in forms]
        if assignments and all(assignments) and len({item[0] for item in assignments}) == 1:
            variables[spec.question_id] = assignments[0][0]
    return variables


def _matched_papers(db, session_id, analysis, decisions, root):
    saved = graded_paper_assignments(db, session_id)
    decisions = corrected_scan_decisions(analysis, decisions, saved, data_root=root)
    return apply_scan_manual_decisions(ScanAnalysis.from_dict(analysis), decisions, db.students.list_students())


def _original_paths(root, front, back):
    return (
        resolve_original_page_path(root, front),
        resolve_original_page_path(root, back) if back else None,
    )


def _paper_requests(group, session_id, root, specs, majors, regions, tags, folder, reference_images, enhance_images,
                    solution_variables):
    paper_key = f"paper_{group.student_id}"
    folder.mkdir()
    task_images = folder.parent / "images"
    front, back = _original_paths(root, group.front_image, group.back_image)
    image_group = replace(
        group, front_image=front, back_image=back, enhanced_front_image=None, enhanced_back_image=None,
    )
    if enhance_images:
        _attach_enhanced_paths([image_group], folder / "enhanced", root)
    paper = {"paper_key": paper_key, "student_id": group.student_id,
             "front_image": str(front), "back_image": str(back or "")}
    if specs:
        questions = [spec.question_id for spec in specs]
        atlas = ObjectivePaperAtlasBuilder().build(
            session_id=session_id, entry=ObjectivePaperEntry(paper_key, group.student_id, group.student_name, image_group),
            specs=specs, answer_regions=regions, target_question_ids=questions, request_index=1,
        )
        manifest = atlas["manifest"]
        if manifest["missing_target_question_ids"]:
            raise AssistantGradingError(f"{paper_key}缺少客观题题区 {manifest['missing_target_question_ids']}。")
        paper["objective"] = {
            "manifest": manifest,
            "images": _save_images(task_images, [*atlas.get("focus_images", ()), atlas["atlas_bytes"]]),
            "questions": [
                {"question_id": spec.question_id, "question_type": spec.question_type,
                 "max_score": spec.max_score, "standard_answer": spec.standard_answer,
                 "solution_variable": solution_variables.get(spec.question_id),
                 "option_labels": _choice_option_labels(spec.rubric) if spec.question_type == "choice" else []}
                for spec in specs
            ],
        }
    subjective = {}
    with closing(FullPageEvidenceBuilder().build_paper(
        session_id=session_id, entry=PaperEntry(paper_key, group.student_id, group.student_name, image_group),
        specs=majors, answer_regions=regions,
    )) as grouped:
        for index, spec, atlas in grouped:
            stem, key = reference_images[spec.question_id]
            prompt = build_ai_major_prompt(spec, atlas["manifest"], bool(key), bool(stem), question_tag_context=tags)
            references = [path for path in (stem, key) if path]
            evidence = [*atlas.get("focus_images", ()), atlas["atlas_bytes"]]
            subjective[index] = {
                "question_id": spec.question_id, "manifest": atlas["manifest"], "prompt": "\n\n".join(prompt),
                "images": references + _save_images(task_images, evidence),
            }
    paper["subjective"] = [subjective[index] for index in sorted(subjective)]
    return paper


def _save_images(folder, images):
    folder.mkdir(exist_ok=True)
    paths = []
    for image in images:
        suffix = ".png" if image.startswith(b"\x89PNG") else ".jpg"
        path = folder / (hashlib.sha256(image).hexdigest() + suffix)
        if not path.is_file():
            path.write_bytes(image)
        paths.append(f"{folder.name}/{path.name}")
    return paths


def _save_reference_images(folder, specs, reference_dir):
    paths = {}
    for spec in specs:
        stem = _major_reference_image(spec.rubric.get("question_image_base64"), reference_dir, f"{spec.question_id}_stem")
        key = _major_reference_image(spec.answer_key.get("answer_image_base64"), reference_dir, spec.question_id)
        paths[spec.question_id] = (
            _save_images(folder, [stem])[0] if stem else None,
            _save_images(folder, [key])[0] if key else None,
        )
    return paths


def prepare_assistant_grading(db, workspace, session_id, *, limit=None, confirm_pending_issues=False):
    task_id = str(uuid4())
    target = _task_directory(workspace, task_id)
    root = workspace.data_root or workspace.exams_root.parent
    with workspace.assistant_grading_inputs(session_id, confirm_pending_issues=confirm_pending_issues) as inputs:
        binding, analysis, decisions = inputs
        session, config = _load_configuration(db, session_id, binding)
        rubric, answer_key = config["rubric"], config["answer_key"]
        specs = _check_objective_rules(
            build_objective_question_specs(session_id, rubric, answer_key, allow_legacy_sources=False), session, root,
        )
        majors = build_major_question_specs(rubric, answer_key)
        solution_variables = _solution_variables(specs, answer_key)
        groups = _matched_papers(db, session_id, analysis, decisions, root)
        if not groups:
            raise AssistantGradingError("当前预检没有已匹配的答卷。")
        incomplete = {row["result_id"] for row in db.results.list_incomplete_results(session_id, rubric=rubric)}
        existing = {row["student_id"]: row["result_id"] for row in db.results.get_session_results(session_id, include_raw_json=False)}
        pending = [group for group in groups if group.student_id not in existing or existing[group.student_id] in incomplete]
        selected = pending[:limit]
        if not selected:
            return {"task_id": None, "total_papers": len(groups), "pending_papers": 0, "issued_papers": 0}
        regions = answer_regions_with_template_source_sizes(db, session_id, data_root=root, include_blank_template=True)
        bank_path = root / "databases" / "question_bank.db"
        tags = (QuestionTagProjectionService(bank_path).project_session(grading_session_id=session_id, rubric=rubric)
                .context_by_item() if bank_path.is_file() else {})
        target.parent.mkdir(parents=True, exist_ok=True)
        with track_storage_paths(root, target), TemporaryDirectory(prefix=".prepare-", dir=target.parent) as scratch:
            staging = Path(scratch)
            references = _save_reference_images(
                staging / "images", majors, workspace.templates_root / f"session_{session_id}" / "rubric_images",
            )
            papers = []
            for group in selected:
                paper = _paper_requests(group, session_id, root, specs, majors, regions, tags,
                                        staging / f"paper_{group.student_id}",
                                        references,
                                        binding["enhance_images"], solution_variables)
                paper["expected_result_id"] = existing.get(group.student_id, 0)
                papers.append(paper)
            task = {
                "session_id": session_id, "session_name": session["session_name"], "task_id": task_id,
                "source": binding, "confirm_pending_issues": confirm_pending_issues, "papers": papers,
                "issued_cause_ids": {qid: [item["id"] for item in row["standard_causes"]]
                                     for qid, row in tags.items() if row.get("standard_causes")},
                "instructions": (
                    "每份答卷交一个 JSON，照抄 paper_key、student_id 和各题号。\n"
                    f"{DISCARDED_WORK_RULES}\n"
                    f"{CHOICE_READING_RULES}\n"
                    f"{FILL_UNDERLINE_READING_RULES}\n"
                    f"{OBJECTIVE_CAUSE_RULE}\n"
                    "选择题把笔迹的直接读法照录到 answer_evidence。填空题逐字照录有效作答，勿补写变量。"
                    "额外写了且未作废的填空答案也照录。"
                    "用 answer_state 区分 clear、blank、discarded_only、uncertain。"
                    "认不出时 recognized_answer 填空字符串；有其他合理读法时一并列在 candidate_readings。"
                    "客观题定位到有效笔迹时，在 answer_evidence_box 填最后一张客观题图上的 0–1000 整数框；"
                    "作答空白、已作废或无法确认位置时填 null。"
                    "所有客观题和解答小问都要返回 answer_regions，"
                    "有效笔迹标 work，空答位标 slot，无固定答位时返回精确小问题面位置 question。"
                    "解答题有评分步骤时，逐项照抄 part_id 和 step_id 并填写结果。"
                    "引用笔迹的步骤须附作答证据，坐标以各题最后一张图为准。"
                    "没有本步骤笔迹时，student_evidence 留空，evidence_box 填 null，并在 reason 交代原因。"
                ),
                "result_schema": _result_format(
                    specs, with_causes=any(row.get("standard_causes") for row in tags.values()))["schema"],
            }
            write_json_atomic(staging / "task.json", task)
            os.replace(staging, target)
    return {"task_id": task_id, "task_file": str(target / "task.json"), "total_papers": len(groups),
            "pending_papers": len(pending), "issued_papers": len(papers)}


def _exact_ids(records, field, expected, label):
    actual, required = Counter(item[field] for item in records), Counter(expected)
    if actual != required:
        missing = "、".join(sorted(required - actual)) or "无"
        extra = "、".join(sorted(actual - required)) or "无"
        raise AssistantGradingError(f"{label}编号不符，缺少 {missing}，重复或多出 {extra}。")


def _parse_result(text, schema):
    fmt = {"type": "json_schema", "name": "assistant_scan_grading", "strict": True, "schema": schema}
    validate = response_validator({"text": {"format": fmt}})

    def check(data):
        try:
            validate(data)
        except fastjsonschema.JsonSchemaValueException as exc:
            current, location = data, []
            for part in exc.path[1:]:
                try:
                    current = current[int(part)] if isinstance(current, list) else current[part]
                except (IndexError, KeyError, TypeError, ValueError):
                    break
                if isinstance(current, dict):
                    for key in ("question_id", "step_id"):
                        if current.get(key) and (not location or location[-1] != current[key]):
                            location.append(str(current[key]))
            if isinstance(data, dict) and isinstance(data.get("paper_key"), str):
                location.insert(0, data["paper_key"])
            raise AssistantGradingError(f"{' '.join(location)} 返回字段不符合任务格式（{exc.message}）。") from exc
    return parse_strict_json(text, check)


def _objective_match(spec, answer, solution_variable):
    if not answer:
        return False
    if spec.question_type == "choice":
        return _normalize_choice_text(answer) in _choice_answers(spec)
    matched = match_fill_blank_answer(answer, spec.standard_answer)["matched"]
    if _conditional_fill(spec):
        return True if matched is True else None
    if solution_variable and matched is not True:
        forms = spec.standard_answer if isinstance(spec.standard_answer, list) else [spec.standard_answer]
        values = [numeric_variable_assignment(form)[1] for form in forms]
        assignment = numeric_variable_assignment(answer)
        if assignment is not None:
            variable, value = assignment
            return variable == solution_variable and match_fill_blank_answer(value, values)["matched"]
        if answer.count("=") > 1 or match_fill_blank_answer(answer, values)["matched"] is not None:
            return False
    return matched


def _objective_record(item, spec, paper_key, rule):
    answer = item["recognized_answer"].strip()
    variable = rule["solution_variable"]
    if item["answer_state"] in {"blank", "discarded_only"}:
        if answer:
            raise AssistantGradingError(f"{paper_key} {spec.question_id} 的作答状态与识别文字冲突。")
        matched = False
    else:
        if not answer and item["answer_state"] == "clear":
            raise AssistantGradingError(f"{paper_key} {spec.question_id} 的清晰作答缺少识别文字。")
        matched = _objective_match(spec, answer, variable) if answer else None
    if not 0 <= item["confidence"] <= 1:
        raise AssistantGradingError(f"{paper_key} {spec.question_id} 的识读置信度应在 0 到 1 之间。")
    if spec.question_type == "choice":
        returned = item.get("option_labels", [])
        known = _choice_option_labels(spec.rubric)
        normalized = _choice_option_labels({"option_labels": returned})
        if returned and (len(returned) != len(normalized) or known and known != normalized):
            raise AssistantGradingError(f"{paper_key} {spec.question_id} 的卷面选项标签与评分依据冲突。")
    candidates = [
        (text, _objective_match(spec, text.strip(), variable)) for text in item["candidate_readings"]
    ]
    candidate_scores = [
        {"answer": text, "score_awarded": spec.max_score if match else 0}
        for text, match in candidates
    ] if all(match is not None for _, match in candidates) else []
    if spec.question_type == "choice" and matched is None and candidates:
        readings_match = {match for _, match in candidates}
        if len(readings_match) == 1:
            matched = readings_match.pop()
    review = matched is None or any(match is None for _, match in candidates)
    reason = "按本题评分依据未能确定该写法是否等价，需复核。" if review else ""
    mismatch_reason = (f"作答须写出只含 {variable} 的完整解，且符合参考答案。" if variable
                       else "作答不符合本题参考答案及可接受写法。")
    deduction = {
        "blank": "未作答。", "discarded_only": "作答已全部作废。",
    }.get(item["answer_state"], reason or mismatch_reason)
    return {
        **item, "raw_answer": (item.get("answer_evidence") or answer) if spec.question_type == "choice" else answer,
        "score_awarded": spec.max_score if matched else 0,
        "candidate_readings": candidate_scores, "need_review": review, "review_reason": reason,
        "deduction_reason": "" if matched else deduction,
    }


def _objective_results(data, paper, specs):
    items = data["objective"]
    key = paper["paper_key"]
    _exact_ids(items, "question_id", [spec.question_id for spec in specs], f"{key} 客观题")
    if not specs:
        return []
    rules = {rule["question_id"]: rule for rule in paper["objective"]["questions"]}
    specs = [replace(spec, rubric={"option_labels": rules[spec.question_id]["option_labels"]})
             if spec.question_type == "choice" else spec for spec in specs]
    by_id = {spec.question_id: spec for spec in specs}
    numbers = [_objective_record(item, by_id[item["question_id"]], key, rules[item["question_id"]]) for item in items]
    manifest = paper["objective"]["manifest"]
    accepted, rejected = validate_objective_paper_response(
        response={"paper_key": key, "student_id": paper["student_id"], "answers": numbers},
        manifest=manifest, specs=specs, min_confidence=OBJECTIVE_AUTO_SCORE_MIN_CONFIDENCE,
    )
    if rejected:
        item = rejected[0]
        raise AssistantGradingError(f"{key} {item['question_id']} 客观题结果无法接收（{item['reason']}）。")
    for item in accepted:
        item["metadata"]["score_source"] = "assistant_objective_rules"
        item["metadata"].pop("model_score_awarded", None)
    return accepted


def _check_step_before_conversion(step, location):
    box = step["evidence_box"]
    brief = step["brief"].strip()
    if step["achievement"] in {"none", "uncertain"} and not 1 <= len(brief) <= 12:
        raise AssistantGradingError(f"{location} 应提供 12 字内的失分或待核短批注。")
    if step["achievement"] in {"full", "equivalent"} and brief:
        raise AssistantGradingError(f"{location} 已达成步骤的短批注应留空。")
    if not step["reason"].strip():
        raise AssistantGradingError(f"{location} 缺少具体评分理由。")
    if box is None:
        if step["student_evidence"].strip() or step["achievement"] in {"full", "equivalent"}:
            raise AssistantGradingError(f"{location} 引用了笔迹，须返回 evidence_box 坐标。")
    elif not step["student_evidence"].strip():
        raise AssistantGradingError(f"{location} 提供了坐标，须写明该框对应的作答证据。")
    elif not (0 <= box["x1"] < box["x2"] <= 1000 and 0 <= box["y1"] < box["y2"] <= 1000):
        raise AssistantGradingError(f"{location} 的 evidence_box 超出整图 0 到 1000 坐标或框大小为零。")


def _subjective_results(data, paper, majors, tags):
    key, student_id = paper["paper_key"], paper["student_id"]
    _exact_ids(data["subjective"], "question_id", [spec.question_id for spec in majors], f"{key} 解答题")
    specs = {spec.question_id: spec for spec in majors}
    requests = {item["question_id"]: item for item in paper["subjective"]}
    for response in data["subjective"]:
        spec = specs[response["question_id"]]
        if len(response["items"]) != 1:
            raise AssistantGradingError(f"{key} {spec.question_id} 须提交恰好一份答卷。")
        item = response["items"][0]
        if item["paper_key"] != key or item["student_id"] != student_id:
            raise AssistantGradingError(f"{key} {spec.question_id} 的答卷或学生编号与任务不一致。")
        _exact_ids(item["grading_details"], "question_id", spec.detail_question_ids, f"{key} {spec.question_id} 小问")
        raw_boxes = set()
        for detail in item["grading_details"]:
            qid = detail["question_id"]
            score = integer_business_score(detail["score_awarded"])
            maximum = _detail_full_score(spec, qid)
            if score is None or maximum is None or not 0 <= score <= maximum:
                raise AssistantGradingError(f"{key} {qid} 的得分超限或不是有效整数。")
            if not 0 <= detail["confidence_score"] <= 100:
                raise AssistantGradingError(f"{key} {qid} 的置信度应在 0 到 100 之间。")
            expected_steps = Counter((str(step["part_id"]), str(step["step_id"]))
                                     for step in rubric_scoring_unit_steps(spec.rubric, qid))
            actual_steps = Counter((step["part_id"], step["step_id"]) for step in detail["step_assessments"])
            if expected_steps != actual_steps:
                absent = sorted(expected_steps - actual_steps)
                extras = sorted(actual_steps - expected_steps)
                raise AssistantGradingError(f"{key} {qid} 的评分步骤编号不符，缺少 {absent}，多出 {extras}。")
            for step in detail["step_assessments"]:
                _check_step_before_conversion(step, f"{key} {qid} {step['step_id']}")
                if step["evidence_box"] is not None:
                    raw_boxes.add((qid, step["part_id"], step["step_id"]))
        accepted, rejected = validate_ai_major_response(
            response, requests[spec.question_id]["manifest"], spec, question_tag_context=tags,
        )
        if rejected:
            issue = rejected[0]
            qids = issue.get("target_detail_question_ids") or [spec.question_id]
            raise AssistantGradingError(f"{key} {', '.join(qids)} 的逐步评分无法接收（{issue['reason']}）。")
        if len(accepted) != 1:
            raise AssistantGradingError(f"{key} {spec.question_id} 未返回有效逐题明细。")
        for metadata in accepted[0]["metadata"]:
            qid = metadata["question_id"]
            if reason := metadata.get("step_assessments_error") or metadata.get("score_contract_error"):
                raise AssistantGradingError(f"{key} {qid} 的评分合同不通过（{reason}）。")
            for step in metadata.get("step_assessments") or []:
                box = step.get("evidence_box")
                if box and box["w"] > 0 and box["h"] > 0:
                    raw_boxes.discard((qid, step.get("part_id", ""), step["step_id"]))
        if raw_boxes:
            qid, _, step_id = sorted(raw_boxes)[0]
            raise AssistantGradingError(f"{key} {qid} {step_id} 的证据框无法换算到原卷页，请重新定位。")
        yield accepted[0]


def _grading_result(data, paper, config, specs, tags):
    rubric = config["rubric"]
    objective = _objective_results(data, paper, specs)
    majors = build_major_question_specs(rubric, config["answer_key"])
    subjective = list(_subjective_results(data, paper, majors, tags))
    result = _build_result(
        "", rubric, rubric["total_score"],
        [*[item["detail"] for item in objective], *[detail for part in subjective for detail in part["details"]]],
        [*[item["metadata"] for item in objective], *[entry for part in subjective for entry in part["metadata"]]],
        paper["paper_key"],
    )
    audit = result.raw_json["grading_completeness"]
    if audit["status"] != "complete":
        raise AssistantGradingError(f"{paper['paper_key']} 的评分项未收齐或有重复：{audit}。")
    return result


def _evidence_locations(payload):
    metadata = payload.get("detail_metadata") or {}
    boxes = {
        (qid, step.get("part_id"), step["step_id"]): step["evidence_box"]
        for qid, detail in metadata.items()
        for step in detail.get("step_assessments") or []
        if step.get("evidence_box")
    }
    boxes.update({(qid, None, None): detail["answer_evidence_box"]
                  for qid, detail in metadata.items() if detail.get("answer_evidence_box")})
    boxes.update({(qid, "answer_regions", index): region for qid, detail in metadata.items()
                  for index, region in enumerate(detail.get("answer_regions") or [])})
    return boxes


def _receipt(saved, paper, status):
    metadata = saved["raw_json"].get("detail_metadata") or {}
    return {
        "status": status, "paper_key": paper["paper_key"], "result_id": saved["result_id"],
        "score": saved["student_score"], "saved_items": len(saved["details"]),
        "saved_evidence_boxes": len(_evidence_locations(saved["raw_json"])),
        "saved_answer_locations": sum(bool(item.get("answer_regions")) for item in metadata.values()),
        "answer_locations_pending": [qid for qid, item in metadata.items() if item.get("answer_location_pending")],
        "needs_human_review": saved["needs_human_review"],
    }


def _current_paper_id(db, session_id, paper, analysis, decisions, root):
    student_id = paper["student_id"]
    group = next((group for group in _matched_papers(db, session_id, analysis, decisions, root)
                  if group.student_id == student_id), None)
    original = _original_paths(root, paper["front_image"], paper["back_image"])
    if group is None or _original_paths(root, group.front_image, group.back_image) != original:
        raise AssistantGradingError(f"{paper['paper_key']} 的原卷归属已变化，请重新领取。")
    rows = db.papers.get_session_paper_identities(session_id)
    matching = [row for row in rows if row["match_status"] == "matched"
                and _original_paths(root, row["front_image"], row["back_image"]) == original]
    if any(row["student_id"] != student_id for row in matching):
        raise AssistantGradingError(f"{paper['paper_key']} 的原卷已绑定其他学生，请核对归属。")
    if matching:
        return matching[-1]["id"]
    return db.papers.create_exam_paper(
        session_id, paper["front_image"], paper["back_image"], group.student_name, student_id, "matched", "pending",
    )


def submit_assistant_grading(db, workspace, session_id, task_id, text, model):
    folder = _task_directory(workspace, task_id)
    try:
        task = json.loads((folder / "task.json").read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise AssistantGradingError("找不到本机批改任务，请重新领取。") from exc
    if task["session_id"] != session_id:
        raise AssistantGradingError("批改任务属于另一场考试。")
    task_id = task["task_id"]
    model = model.strip()
    if not model:
        raise AssistantGradingError("请记录实际使用的 Agent 模型名称。")
    root = workspace.data_root or workspace.exams_root.parent
    with workspace.assistant_grading_inputs(session_id, confirm_pending_issues=task["confirm_pending_issues"]) as inputs:
        binding, analysis, decisions = inputs
        if binding != task["source"]:
            raise AssistantGradingError("评分依据、答卷批次或归属已变化，请重新领取批改任务。")
        _, config = _load_configuration(db, session_id, binding)
        specs = build_objective_question_specs(
            session_id, config["rubric"], config["answer_key"], allow_legacy_sources=False,
        )
        data = _parse_result(text, task["result_schema"])
        paper = next((entry for entry in task["papers"] if entry["paper_key"] == data["paper_key"]), None)
        if paper is None or data["student_id"] != paper["student_id"]:
            raise AssistantGradingError(f"{data['paper_key']} 不属于本次任务或学生编号不匹配。")
        original = folder / f"{paper['paper_key']}-returned.json"
        existing = db.results.get_student_result_for_retry(session_id, paper["student_id"])
        if existing and existing["raw_json"].get("assistant_task_id") == task_id:
            initial = json.loads(original.read_text(encoding="utf-8"))
            if initial["model"] == model and json.loads(initial["result_json"]) == data:
                return _receipt(existing, paper, "already_saved")
            raise AssistantGradingError(f"{paper['paper_key']} 已接收另一份结果，请从复核入口改分。")
        if (existing["result_id"] if existing else 0) != paper["expected_result_id"]:
            raise AssistantGradingError(f"{paper['paper_key']} 已有新的成绩，请重新核对任务范围。")
        bank_path = root / "databases" / "question_bank.db"
        tags = (QuestionTagProjectionService(bank_path).project_session(grading_session_id=session_id, rubric=config["rubric"])
                .context_by_item() if bank_path.is_file() else {})
        for qid, row in tags.items():
            if row.get("standard_causes"):
                issued = (task.get("issued_cause_ids") or {}).get(qid, [])
                row["standard_causes"] = [item for item in row["standard_causes"] if item["id"] in issued]
        result = _grading_result(data, paper, config, specs, tags)
        result.raw_json.update(assistant_task_id=task_id, assistant_scan_batch_id=binding["scan_batch_id"],
                               executor_model=model)
        expected_boxes = _evidence_locations(result.raw_json)
        paper_id = _current_paper_id(db, session_id, paper, analysis, decisions, root)
        with track_storage_paths(root, original):
            write_json_atomic(original, {"model": model, "result_json": text})
        result_id = db.results.publish_session_result_if_current_assignment(
            session_id, paper["student_id"], paper_id, result,
            scan_batch_id=binding["scan_batch_id"], expected_result_id=paper["expected_result_id"],
        )
        if result_id is None:
            raise AssistantGradingError(f"{paper['paper_key']} 的答卷归属或成绩已变化，未写入。")
        saved = db.results.get_student_result_for_retry(session_id, paper["student_id"])
        if not saved or saved["result_id"] != result_id or _evidence_locations(saved["raw_json"]) != expected_boxes:
            raise AssistantGradingError(f"{paper['paper_key']} 入库后读回的结果或证据框不一致。")
        return _receipt(saved, paper, "saved")
