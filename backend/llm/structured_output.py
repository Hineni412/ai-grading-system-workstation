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
