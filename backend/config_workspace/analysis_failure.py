from __future__ import annotations

import json
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from backend.config_workspace.deferred_analysis import DeferredAnalysisArtifactStore
from backend.config_workspace.secure_fs import SecureFilesystemError
from backend.jobs.config_generation import load_config_generation_input
from backend.jobs.store import JobRecord
from question_bank.question_types import is_type_key
from question_bank.training_criteria.analysis import AnalysisRecoveryError
from question_bank.training_criteria.repository import AnalysisResponseArchive

_PATH = re.compile(r"[a-zA-Z_]\w*(?:\[\d{1,4}\]|\.[a-zA-Z_]\w*)*")
_PATH_SEGMENT = re.compile(r"[a-zA-Z_]\w*|\[(\d+)\]")
_EVIDENCE_LOCATION = re.compile(r"solution_evidence\.parts\[(\d+)\](?:\.evidence_points\[(\d+)\])?")
_OLD_POINT = re.compile(r"\bpart-(\d+)-step-(\d+) 的 depends_on\b")
_OLD_PART_COUNT = re.compile(r"题干包含\s*(\d+)\s*个(?:作答任务|小问)，模型返回\s*(\d+)\s*个")
_FIELD_NAMES = {
    "answer_anchor": "答案依据",
    "answer_kind": "作答形式",
    "canonical_answer": "标准答案",
    "confidence": "置信度",
    "depends_on": "前置判定点",
    "evidence_points": "判定点",
    "fine_term_id": "关联标识",
    "fine_term_links": "知识与关键步骤关联",
    "fine_term_name": "关联名称",
    "full_answer": "完整解答",
    "observable_evidence": "作答要求",
    "part_features": "逐小问难度",
    "parts": "作答任务",
    "predicted_error_patterns": "典型错法",
    "question_id": "题号",
    "response_mode": "判定方式",
    "target": "判定目标",
}
_ABSENT = object()


def read_config_analysis_failure(
    job: JobRecord, question_id: str, *, upload_config_dir: Path, data_root: Path,
) -> dict[str, Any] | None:
    """Project one failed question from its existing checkpoint and paid receipt."""
    batch = next(
        (row for row in _rows(job.result.get("failed_batches")) if question_id in (row.get("question_ids") or [])),
        None,
    )
    if batch is None:
        return None
    message = _text(batch.get("error"))
    _, separator, location = message.partition("具体位置：")
    detail = location.strip() if separator else message
    failure, checkpoint = _failure_checkpoint(job, question_id, upload_config_dir)
    saved_detail = _text(failure.get("validation_error"))
    if separator and detail and not saved_detail.startswith(detail):
        # Old jobs have no saved checkpoint version. Keep their own summary
        # when a later retry has replaced the failure with a different one.
        failure, checkpoint = {}, {}
    else:
        detail = saved_detail or detail
    returned, parse_issue = _saved_return(failure, checkpoint, data_root)
    issues = _project_issues(detail, failure.get("allowed_changes"), returned)
    if parse_issue and batch.get("category") == "model_response_parse":
        issues.append(parse_issue)
    if issues and all(issue["path"].endswith(".depends_on") for issue in issues):
        detail = "有判定点引用了不符合要求的前置判定点。"
    return {
        "question_id": question_id,
        "message": {
            "solution evidence question_id is invalid": "解题证据中的题号未通过校验。",
            "evidence type link conflicts with the whole-question primary type": "判定点的题型关联未通过当时的校验。",
        }.get(detail, detail),
        "issues": issues[:50],
        "parts": _project_parts(returned),
    }


def _failure_checkpoint(
    job: JobRecord, question_id: str, upload_config_dir: Path,
) -> tuple[Mapping[str, Any], Mapping[str, Any]]:
    if not job.payload.get("input_id"):
        return {}, {}
    try:
        staged = load_config_generation_input(upload_config_dir, str(job.payload["input_id"]))
        if any(staged.get(key) != job.payload.get(key) for key in ("session_id", "source_id", "source_revision")):
            return {}, {}
        checkpoint = DeferredAnalysisArtifactStore(upload_config_dir).read_checkpoint(
            str(staged.get("analysis_artifact_id") or ""),
            session_id=int(staged["session_id"]),
            source_id=str(staged["source_id"]),
            source_revision=str(staged["source_revision"]),
            curriculum_volume_id=str(staged.get("curriculum_volume_id") or ""),
            expected_content_hash=_text(job.result.get("analysis_checkpoint_hash")) or None,
        )
    except (SecureFilesystemError, OSError, ValueError, TypeError, KeyError, RecursionError):
        # Older consumed jobs may only retain their public summary.
        return {}, {}
    failure = next((row for row in _rows(checkpoint.get("failures")) if row.get("source_question_ref") == question_id), {})
    return failure, checkpoint


def _saved_return(
    failure: Mapping[str, Any], checkpoint: Mapping[str, Any], data_root: Path,
) -> tuple[Mapping[str, Any], dict[str, Any] | None]:
    rejected = failure.get("rejected_result")
    if isinstance(rejected, Mapping):
        return rejected, None
    request_id = _text(failure.get("request_id"))
    operation_id = _text(checkpoint.get("operation_id"))
    if not request_id or not operation_id:
        return {}, None
    try:
        archive = AnalysisResponseArchive(data_root)
        receipt = archive.load(operation_id, request_id)
    except (AnalysisRecoveryError, OSError, ValueError, RecursionError):
        receipt = None
    raw = (
        receipt.get("raw_response")
        if receipt and archive.state(receipt) == "received" and not archive.incomplete(receipt)
        else None
    )
    if isinstance(raw, str) and raw.strip():
        text = raw.strip()
        fenced = re.fullmatch(r"```(?:json)?\s*(.*?)\s*```", text, flags=re.I | re.S)
        if fenced:
            text = fenced.group(1)
        try:
            return _match_return(json.loads(text), failure), None
        except json.JSONDecodeError as exc:
            expected = {
                "Expecting ',' delimiter": "逗号（,）",
                "Expecting property name enclosed in double quotes": "双引号括起的字段名",
                "Expecting ':' delimiter": "冒号（:）",
                "Expecting value": "一个有效的值",
                "Unterminated string starting at": "闭合的字符串",
                "Extra data": "此处应结束",
            }.get(exc.msg, "符合 JSON 格式")
            return {}, _issue(
                f"JSON 内容的第 {exc.lineno} 行、第 {exc.colno} 列无法读取。",
                field="回复格式", expected=expected,
                actual=f"字符「{text[exc.pos]}」" if exc.pos < len(text) else "回复已结束",
            )
        except RecursionError:
            return {}, None
    # Early checkpoints sometimes retained the parsed return instead of a receipt.
    for request in reversed(_rows(checkpoint.get("requests"))):
        if request.get("request_id") == request_id:
            returned = _match_return(request.get("raw_payload"), failure)
            if returned:
                return returned, None
    return {}, None


def _match_return(payload: object, failure: Mapping[str, Any]) -> Mapping[str, Any]:
    number = str(failure.get("analysis_question_id") or "")
    if not number:
        return {}
    if isinstance(payload, Mapping):
        results = payload.get("results")
        candidates = _rows(results) if isinstance(results, list) else [payload]
    else:
        candidates = _rows(payload)
    matches = [row for row in candidates if str(row.get("question_id") or "") == number]
    return matches[0] if len(matches) == 1 else {}


def _project_issues(
    detail: str, allowed_paths: object, returned: Mapping[str, Any],
) -> list[dict[str, Any]]:
    paths: dict[str, str] = {}
    for line in re.split("[；;]", detail):
        for action, value in re.findall(r"(缺少必填字段|多出字段)\s+(.+)", line):
            paths.update((path.strip(), action) for path in value.split(",") if _PATH.fullmatch(path.strip()))
        match = re.fullmatch(
            r"(?:题目\s*\d+[:：]\s*)?(\S+)\s+(的字段类型不符|超出允许的值|的条目数超出允许范围|的数值超出允许范围|缺少内容或格式不符)",
            line.strip(),
        )
        if match and _PATH.fullmatch(match[1]):
            paths.setdefault(match[1], match[2].removeprefix("的"))
        if match := re.fullmatch(r"第 (\d{1,4}) 小问第 (\d{1,4}) 步引用了 .+，(?:只能引用.+|只判断答案，应留空)", line.strip()):
            paths.setdefault(
                f"solution_evidence.parts[{int(match[1]) - 1}].evidence_points[{int(match[2]) - 1}].depends_on",
                "引用不合规",
            )
    if isinstance(allowed_paths, (list, tuple)):
        for path in allowed_paths:
            if isinstance(path, str) and _PATH.fullmatch(path):
                paths.setdefault(path, "字段未通过校验")
    legacy_point = _OLD_POINT.search(detail)
    if legacy_point:
        part, point = (int(value) for value in legacy_point.groups())
        paths.setdefault(f"solution_evidence.parts[{part - 1}].evidence_points[{point - 1}].depends_on", "引用不合规")
    if "solution evidence question_id is invalid" in detail:
        paths.setdefault("solution_evidence.question_id", "解题证据的题号无效")
    if "逐小问难度必须与实际小问一一对应" in detail:
        paths.setdefault("tag_analysis.part_features", "必须与实际小问一一对应")
    if match := re.search(r"\bpart-(\d{1,4})-step-(\d{1,4}) 的作答形式不能使用 (\w+)", detail):
        part, point, answer_kind = match.groups()
        paths.setdefault(
            f"solution_evidence.parts[{int(part) - 1}].evidence_points[{int(point) - 1}].answer_kind",
            f"此判定点不能使用 {answer_kind}",
        )

    issues = [_field_issue(path, problem, returned) for path, problem in list(paths.items())[:50]]
    count = _OLD_PART_COUNT.search(detail)
    if count:
        issues.append(_issue(
            "当时的小问数量校验未通过。", field="作答任务数", path="solution_evidence.parts",
            expected=f"当时按 {count[1]} 项校验", actual=f"模型返回 {count[2]} 项",
        ))
    if "evidence type link conflicts with the whole-question primary type" in detail:
        issues.extend(_legacy_type_issues(returned))
    return issues


def _field_issue(path: str, problem: str, returned: Mapping[str, Any]) -> dict[str, Any]:
    last = re.sub(r"\[\d+\]$", "", path.rsplit(".", 1)[-1])
    field = _FIELD_NAMES.get(last, last)
    value = _value_at(returned, path)
    expected = "与本题编号一致的整数" if last == "question_id" else ""
    actual = _display_value(value)
    if problem == "缺少必填字段" or (
        last == "question_id" and value is _ABSENT and _mapping(returned.get("solution_evidence"))
    ):
        actual = "未返回该字段"
    if last == "depends_on":
        return _dependency_issue(path, problem, returned, value, actual)
    return _issue(problem, field=field, path=path, expected=expected, actual=actual)


def _dependency_issue(
    path: str, problem: str, returned: Mapping[str, Any], value: object, actual: str,
) -> dict[str, Any]:
    location = _EVIDENCE_LOCATION.match(path)
    if not location or location[2] is None:
        return _issue(problem, field="前置判定点", path=path, actual=actual)
    part, point = int(location[1]) + 1, int(location[2]) + 1
    result_only = _value_at(returned, f"solution_evidence.parts[{part - 1}].response_mode") in (
        "exact_objective", "short_answer_points",
    )
    expected = "只判结果，应留空。" if result_only else "只能引用本小问中更早的判定点，每点最多一次。"
    issue = _issue("引用不合规" if problem == "字段未通过校验" else problem,
                   field="前置判定点", path=path, expected=expected, actual=actual)
    if isinstance(value, list) and all(isinstance(ref, str) for ref in value):
        refs = []
        seen: set[str] = set()
        for ref in value[:40]:
            address = re.fullmatch(r"part-(\d{1,4})-step-(\d{1,4})", ref)
            label = _text(ref, 100) or "空编号"
            if address:
                label = f"第 {address[2]} 点" if int(address[1]) == part else f"第 {address[1]} 小问第 {address[2]} 点"
            reason = ""
            if result_only:
                reason = "只判结果，应留空"
            elif not address or ref != f"part-{int(address[1])}-step-{int(address[2])}" or int(address[2]) == 0:
                reason = "编号无效"
            elif int(address[1]) != part:
                reason = "不在本小问"
            elif int(address[2]) == point:
                reason = "引用了本点"
            elif int(address[2]) > point:
                reason = "排在本点之后"
            elif ref in seen:
                reason = "重复引用"
            refs.append({"label": label, "problem": reason})
            seen.add(ref)
        issue["references"] = refs
    return issue


def _legacy_type_issues(returned: Mapping[str, Any]) -> list[dict[str, Any]]:
    primary = _mapping(returned.get("question_type_labels")).get("primary_type_id")
    if not primary:
        return []
    issues = []
    name_fields = []
    for part_index, part in _numbered_rows(_parts(returned), 50):
        for point_index, point in _numbered_rows(part.get("evidence_points"), 100):
            links = _rows(point.get("fine_term_links"))
            primary_name = next((row.get("fine_term_name") for row in links if row.get("fine_term_id") == primary), "")
            for link_index, link in _numbered_rows(point.get("fine_term_links"), 50):
                key = link.get("fine_term_id")
                if not is_type_key(key):
                    continue
                path = f"solution_evidence.parts[{part_index}].evidence_points[{point_index}].fine_term_links[{link_index}]"
                if key != primary:
                    issue = _issue(
                        "此挂接位置不符合旧规则。判定点的题型关联沿用整题主题型。",
                        field="判定点题型关联", path=f"{path}.fine_term_id",
                        expected=_text(primary_name or primary),
                        actual=_text(link.get("fine_term_name") or key),
                    )
                    issue["actual_is_context"] = True
                    issues.append(issue)
                elif link.get("role") != "direct":
                    issues.append(_issue("题型关联方式与当时的约定不符。", field="题型关联方式",
                                         path=f"{path}.role", expected="直接关联", actual=_display_value(link.get("role"))))
                else:
                    name_fields.append((path, link.get("fine_term_name")))
    # The old check only compared the identifier, name and role. A lone
    # matching identifier and role pin the remaining issue to the name.
    if not issues and len(name_fields) == 1:
        path, name = name_fields[0]
        issues.append(_issue("题型名称与当时的词表不符。", field="题型名称", path=f"{path}.fine_term_name",
                             expected="与当时词表中的正式全名一致", actual=_display_value(name)))
    return issues


def _issue(message: str, *, field: str, path: str = "", expected: str = "", actual: str = "") -> dict[str, Any]:
    location = _EVIDENCE_LOCATION.match(path)
    return {
        "message": message,
        "field": field,
        "path": path,
        "part": int(location[1]) + 1 if location else None,
        "point": int(location[2]) + 1 if location and location[2] is not None else None,
        "expected": expected,
        "actual": actual,
        "references": [],
        "actual_is_context": False,
    }


def _project_parts(returned: Mapping[str, Any]) -> list[dict[str, Any]]:
    return [
        {
            "number": number + 1,
            "label": _text(part.get("label"), 120),
            "points": [
                {
                    "number": step + 1,
                    "target": _text(point.get("target"), 300),
                    "requirement": _text(point.get("observable_evidence"), 800),
                    "answer_anchor": _text(point.get("answer_anchor"), 300),
                    "anchor_truncated": len(_text(point.get("answer_anchor"), 301)) > 300,
                }
                for step, point in _numbered_rows(part.get("evidence_points"), 100)
            ],
        }
        for number, part in _numbered_rows(_parts(returned), 50)
    ]


def _value_at(returned: Mapping[str, Any], path: str) -> object:
    value: object = returned
    for segment in _PATH_SEGMENT.finditer(path):
        if segment[1] is not None:
            index = int(segment[1])
            if not isinstance(value, list) or index >= len(value):
                return _ABSENT
            value = value[index]
        elif isinstance(value, Mapping) and segment[0] in value:
            value = value[segment[0]]
        else:
            return _ABSENT
    return value


def _display_value(value: object) -> str:
    if value is _ABSENT or isinstance(value, Mapping):
        return ""
    if value is None:
        return "空值（null）"
    if value == "":
        return "空字符串"
    if isinstance(value, list):
        if not value:
            return "空列表"
        if all(isinstance(item, (str, int, float, bool, type(None))) for item in value):
            return _text("、".join(_display_value(item) for item in value), 400)
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    return _text(str(value), 400)


def _parts(returned: Mapping[str, Any]) -> object:
    return _mapping(returned.get("solution_evidence")).get("parts")


def _mapping(value: object) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _rows(value: object) -> list[Mapping[str, Any]]:
    return [row for row in value if isinstance(row, Mapping)] if isinstance(value, list) else []


def _numbered_rows(value: object, limit: int) -> list[tuple[int, Mapping[str, Any]]]:
    if not isinstance(value, list):
        return []
    return [(index, row) for index, row in enumerate(value[:limit]) if isinstance(row, Mapping)]


def _text(value: object, maximum: int = 1000) -> str:
    return value.strip()[:maximum] if isinstance(value, str) else ""
