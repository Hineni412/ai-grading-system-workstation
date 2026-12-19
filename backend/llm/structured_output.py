"""Strict Responses API contracts shared by text, image and receipt consumers."""
from __future__ import annotations

import json
import math
from collections.abc import Mapping
from typing import Any

import fastjsonschema


class LLMResponseFormatError(ValueError):
    """The model's first response cannot be used under its requested contract."""


def object_schema(**fields: dict) -> dict:
    return {"type": "object", "properties": fields,
            "required": list(fields), "additionalProperties": False}


def array_of(items: dict) -> dict:
    return {"type": "array", "items": items}


STRING = {"type": "string"}
NUMBER = {"type": "number"}
INTEGER = {"type": "integer"}
BOOLEAN = {"type": "boolean"}
NULLABLE_STRING = {"type": ["string", "null"]}
STRINGS = array_of(STRING)


def strict_format(name: str, **fields: dict) -> dict:
    return {"type": "json_schema", "name": name, "strict": True,
            "schema": object_schema(**fields)}


def response_validator(options: Mapping[str, Any]):
    fmt = (options.get("text") or {}).get("format") or {}
    if (fmt.get("type") != "json_schema" or fmt.get("strict") is not True
            or not fmt.get("name") or (fmt.get("schema") or {}).get("type") != "object"):
        raise ValueError("该任务缺少严格 JSON 返回结构，请求未发送。")
    schema = fmt["schema"]
    _check_closed_objects(schema)
    if fmt["name"] in {"solution_grading", "assistant_scan_grading"}:
        # 发给模型的契约仍要求文本。评分落库前独立清洗可选标签，类型异常也不能吞掉有效成绩。
        schema = _allow_untrusted_diagnostics(schema)
    elif fmt["name"] == "objective_paper":
        # 旧版允许两种读数显式为 null。只兼容这两处空值，由逐题校验隔离无读数项。
        # 不修改发给模型的 schema，不放宽必填键、分值、题号或其他类型。
        answers = schema["properties"].get("answers", {})
        item = answers.get("items", {})
        fields = item.get("properties", {})
        if fields.get("recognized_answer") == fields.get("raw_answer") == STRING:
            fields = {**fields, "recognized_answer": NULLABLE_STRING, "raw_answer": NULLABLE_STRING}
            answers = {**answers, "items": {**item, "properties": fields}}
            schema = {**schema, "properties": {**schema["properties"], "answers": answers}}
    elif fmt["name"] == "personal_report_with_history":
        # 仅放宽本地接收的跨场附件，逐条核对由 Review.validate 负责。发往模型的结构及正文约束不变。
        schema = {**schema, "properties": {**schema["properties"], "groups": {}},
                  "required": [key for key in schema["required"] if key != "groups"]}
    elif fmt["name"] == "recurring_causes":
        # 已有正文时单独补历史，仍要求返回数组，坏引用只影响对应证据。
        schema = object_schema(groups=array_of({}))
    return fastjsonschema.compile(schema, use_default=False)


def _allow_untrusted_diagnostics(schema):
    if isinstance(schema, list):
        return [_allow_untrusted_diagnostics(child) for child in schema]
    if not isinstance(schema, dict):
        return schema
    checked = {key: {} if key == "mechanism" else _allow_untrusted_diagnostics(value)
               for key, value in schema.items()}
    fields = checked.get("properties", {})
    if {"mechanism", "achievement", "step_id", "score_awarded"} <= fields.keys():
        # 只有步骤的辅助诊断允许缺失或格式异常，分数和证据仍按原契约校验。
        if "ops" in fields:
            fields["ops"] = {}
        checked["required"] = [k for k in checked["required"] if k not in {"ops", "mechanism"}]
    return checked


def _check_closed_objects(node: dict) -> None:
    kind = node.get("type", [])
    if kind == "object" or (isinstance(kind, list) and "object" in kind):
        if node.get("additionalProperties") is not False or set(node.get("required", [])) != set(node.get("properties", {})):
            raise ValueError("任务的严格 JSON 对象须声明全部字段并禁止额外字段，请求未发送。")
    for key in ("properties", "$defs"):
        for child in node.get(key, {}).values():
            _check_closed_objects(child)
    for child in node.get("anyOf", []):
        _check_closed_objects(child)
    if "items" in node:
        _check_closed_objects(node["items"])


def response_contract_error(response: object) -> str:
    if isinstance(response, Mapping):
        return str(response.get("_strict_output_error", ""))
    return str(getattr(response, "_strict_output_error", ""))


def _unique_fields(pairs: list[tuple[str, Any]]) -> dict:
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("返回包含重复字段")
    return obj


def _invalid_number(_value: str) -> None:
    raise ValueError("返回包含非法 JSON 数值")


def _finite_number(value: str) -> float:
    number = float(value)
    if not math.isfinite(number):
        raise ValueError("返回的数值超出可处理范围")
    return number


def parse_strict_json(text: str, validator) -> dict:
    try:
        data = json.loads(text, object_pairs_hook=_unique_fields, parse_constant=_invalid_number, parse_float=_finite_number)
    except (ValueError, TypeError) as exc:
        raise LLMResponseFormatError("模型返回不是完整、有效的 JSON 对象。") from exc
    try:
        validator(data)
    except fastjsonschema.JsonSchemaValueException as exc:
        raise LLMResponseFormatError(f"模型返回不符合本次严格 JSON 结构（{exc.name}，{exc.rule}）。") from exc
    return data
