"""Deterministic, local-only repair for model JSON responses.

The repairer only fixes syntax that can be decided without inventing business
content. It never closes content that simply stops mid-value and never asks a
model for help. A malformed final run made only of closing brackets may be
replaced with the uniquely implied closer sequence.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True, slots=True)
class LocalJsonRepairReport:
    repaired: bool
    operations: tuple[str, ...]
    response_chars: int
    response_sha256: str


@dataclass(frozen=True, slots=True)
class LocalJsonParseResult:
    payload: dict[str, Any]
    report: LocalJsonRepairReport


_MISSING_COLON = re.compile(
    r'(?P<prefix>(?:^|[{,])\s*)(?P<key>"(?:\\.|[^"\\])*")'
    r'(?P<gap>\s*)(?P<value>["{\[\-0-9tfn])'
)
_SWALLOWED_OBJECT_KEY = re.compile(
    r"([A-Za-z_][A-Za-z0-9_]*)((?:\s|\\[nrtbf])*)"
    r"((?:[\[{](?:\s|\\[nrtbf])*)*)"
)


def parse_json_object_locally(text: str) -> LocalJsonParseResult:
    """Parse one JSON object after conservative, deterministic syntax repair."""
    original = str(text or "")
    response_chars = len(original)
    response_sha256 = (
        hashlib.sha256(original.encode("utf-8")).hexdigest() if original else ""
    )
    operations: list[str] = []
    candidate = _strip_code_fence(original)
    # Valid strings, including unusual object keys, must remain untouched.
    parsed = _loads_object(candidate)
    if parsed is not None:
        return _result(parsed, operations, response_chars, response_sha256)
    candidate, repaired_keys = _repair_missing_key_quotes(candidate)
    if repaired_keys:
        operations.append("close_object_key_quote")
    try:
        extracted = _extract_complete_object(candidate)
    except ValueError:
        # Misaligned quotes can hide the closing brackets from the scan; the
        # parser-located repairs below may still recover a complete object.
        extracted = candidate
    if extracted != candidate.strip():
        operations.append("extract_json_object")
    candidate = extracted

    parsed = _loads_object(candidate)
    if parsed is not None:
        return _result(parsed, operations, response_chars, response_sha256)

    candidate, changed = _repair_string_escapes(candidate)
    if "control" in changed:
        operations.append("escape_control_character")
    if "backslash" in changed:
        operations.append("escape_invalid_backslash")

    candidate, count = _MISSING_COLON.subn(
        lambda match: (
            f'{match.group("prefix")}{match.group("key")}:'
            f'{match.group("gap")}{match.group("value")}'
        ),
        candidate,
    )
    if count:
        operations.append("insert_missing_colon")

    candidate, removed = _remove_trailing_commas(candidate)
    if removed:
        operations.append("remove_trailing_comma")

    candidate, parser_operations = _apply_parser_located_repairs(candidate)
    operations.extend(parser_operations)

    candidate, terminal_closers_repaired = _repair_terminal_closer_sequence(
        candidate
    )
    if terminal_closers_repaired:
        operations.append("repair_terminal_closers")

    parsed = _loads_object(candidate)
    if parsed is None:
        raise _safe_parse_error(original, response_chars, response_sha256)
    return _result(parsed, operations, response_chars, response_sha256)


def _repair_missing_key_quotes(text: str) -> tuple[str, bool]:
    """Close an identifier key before a complete primitive value, never a value string."""
    pattern = re.compile(
        r'"([A-Za-z_][A-Za-z0-9_]*)[ \t]*:'
        r'(?=[ \t]*(?:-?\d+(?:\.\d+)?|true|false|null)[ \t]*[,}])'
    )
    output: list[str] = []
    stack: list[str] = []
    in_string = escaped = changed = False
    previous = ""
    index = 0
    while index < len(text):
        char = text[index]
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
        elif char == '"':
            key_position = stack and stack[-1] == "{" and previous in {"{", ","}
            match = pattern.match(text, index) if key_position else None
            if match:
                output.append('"' + match.group(1) + '":')
                index = match.end()
                previous = ":"
                changed = True
                continue
            in_string = True
        elif char in "{[":
            stack.append(char)
        elif char in "}]" and stack:
            stack.pop()
        output.append(char)
        if not char.isspace() and not in_string:
            previous = char
        index += 1
    return "".join(output), changed


def _result(
    payload: dict[str, Any],
    operations: list[str],
    response_chars: int,
    response_sha256: str,
) -> LocalJsonParseResult:
    return LocalJsonParseResult(
        payload=payload,
        report=LocalJsonRepairReport(
            repaired=bool(operations),
            operations=tuple(dict.fromkeys(operations)),
            response_chars=response_chars,
            response_sha256=response_sha256,
        ),
    )


def _loads_object(candidate: str) -> dict[str, Any] | None:
    try:
        parsed = json.loads(candidate)
    except json.JSONDecodeError:
        return None
    if not isinstance(parsed, dict):
        raise ValueError("模型返回 JSON 顶层必须为对象")
    return parsed


def _strip_code_fence(text: str) -> str:
    cleaned = text.strip().lstrip("\ufeff")
    if not cleaned.startswith("```"):
        return cleaned
    lines = cleaned.splitlines()
    if lines:
        lines = lines[1:]
    if lines and lines[-1].strip() == "```":
        lines = lines[:-1]
    return "\n".join(lines).strip()


def _extract_complete_object(text: str) -> str:
    cleaned = text.strip()
    start = cleaned.find("{")
    if start < 0:
        raise _safe_parse_error(cleaned, len(cleaned), _sha256(cleaned))
    stack: list[str] = []
    in_string = False
    escaped = False
    for index in range(start, len(cleaned)):
        char = cleaned[index]
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
        elif char in "{[":
            stack.append(char)
        elif char in "}]":
            if not stack or (stack[-1], char) not in {("{", "}"), ("[", "]")}:
                return cleaned[start:]
            stack.pop()
            if not stack:
                return cleaned[start : index + 1]
    raise _safe_parse_error(cleaned, len(cleaned), _sha256(cleaned))


def _repair_string_escapes(text: str) -> tuple[str, set[str]]:
    output: list[str] = []
    changed: set[str] = set()
    in_string = False
    index = 0
    while index < len(text):
        char = text[index]
        if not in_string:
            output.append(char)
            if char == '"':
                in_string = True
            index += 1
            continue
        if char == '"':
            output.append(char)
            in_string = False
            index += 1
            continue
        if char == "\\":
            next_char = text[index + 1] if index + 1 < len(text) else ""
            if next_char in '"\\/bfnrt':
                output.extend((char, next_char))
                index += 2
                continue
            if next_char == "u" and re.match(r"^[0-9a-fA-F]{4}$", text[index + 2 : index + 6]):
                output.append(text[index : index + 6])
                index += 6
                continue
            output.append("\\\\")
            changed.add("backslash")
            index += 1
            continue
        if ord(char) < 0x20:
            output.append(json.dumps(char)[1:-1])
            changed.add("control")
        else:
            output.append(char)
        index += 1
    if in_string:
        # With unbalanced quotes the string model is inverted; escaping
        # whitespace outside real strings would corrupt structural JSON.
        return text, set()
    return "".join(output), changed


def _remove_trailing_commas(text: str) -> tuple[str, int]:
    output: list[str] = []
    removed = 0
    in_string = False
    escaped = False
    index = 0
    while index < len(text):
        char = text[index]
        if in_string:
            output.append(char)
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            index += 1
            continue
        if char == '"':
            in_string = True
            output.append(char)
            index += 1
            continue
        if char == ",":
            lookahead = index + 1
            while lookahead < len(text) and text[lookahead].isspace():
                lookahead += 1
            if lookahead < len(text) and text[lookahead] in "}]":
                removed += 1
                index += 1
                continue
        output.append(char)
        index += 1
    return "".join(output), removed


def _container_stack(text: str) -> list[str]:
    stack: list[str] = []
    in_string = escaped = False
    for char in text:
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
        elif char in "{[":
            stack.append(char)
        elif char in "}]" and stack:
            stack.pop()
    return stack


def _apply_parser_located_repairs(text: str) -> tuple[str, list[str]]:
    """Apply one parser-located token fix per error.

    Comma insertions and control-character escapes carry forward to later
    stages even when the object still fails; structural edits (missing
    closers, swallowed keys) are all or nothing.
    """
    candidate = text
    operations: list[str] = []
    bounded_edits = 0
    for _attempt in range(32):
        try:
            json.loads(candidate)
            return candidate, operations
        except json.JSONDecodeError as exc:
            position = exc.pos
            if position < 0 or position >= len(candidate):
                break
            if exc.msg == "Expecting ',' delimiter":
                next_char = candidate[position]
                previous_index = position - 1
                while previous_index >= 0 and candidate[previous_index].isspace():
                    previous_index -= 1
                previous_char = candidate[previous_index] if previous_index >= 0 else ""
                # Only structural token boundaries are safe. A letter at the
                # error position is usually an unescaped quote in business text.
                if (
                    previous_char in '}]"eElL0123456789'
                    and next_char in '{["tfn-0123456789'
                ):
                    candidate = (
                        candidate[:position] + "," + candidate[position:]
                    )
                    operations.append("insert_missing_comma")
                    continue
                # A closer was dropped before a closer that still matches an
                # enclosing container: `["x"}` inside an object needs its `]`.
                # The mismatched closer must pair with a deeper opener, else
                # it belongs to the malformed-suffix path handled later.
                stack = _container_stack(candidate[:position])
                if bounded_edits < 2 and stack and (
                    (next_char == "}" and stack[-1] == "[" and "{" in stack[:-1])
                    or (next_char == "]" and stack[-1] == "{" and "[" in stack[:-1])
                ):
                    closer = "]" if stack[-1] == "[" else "}"
                    candidate = (
                        candidate[:position] + closer + candidate[position:]
                    )
                    bounded_edits += 1
                    operations.append("insert_missing_closer")
                    continue
                break
            if exc.msg.startswith("Invalid control character"):
                # The parser, not the string scan, knows this character sits
                # inside a string even when quotes are misaligned.
                candidate = (
                    candidate[:position]
                    + json.dumps(candidate[position])[1:-1]
                    + candidate[position + 1 :]
                )
                operations.append("escape_control_character")
                continue
            if exc.msg == "Expecting ':' delimiter" and bounded_edits < 2:
                # A key's closing quote and colon were swallowed together with
                # the following bracket run: `"deduction_policy ["x"]`.
                end = position - 1
                while end >= 0 and candidate[end].isspace():
                    end -= 1
                start = (
                    candidate.rfind('"', 0, end)
                    if end >= 0 and candidate[end] == '"'
                    else -1
                )
                match = (
                    _SWALLOWED_OBJECT_KEY.fullmatch(candidate[start + 1 : end])
                    if start >= 0
                    else None
                )
                if match is None or candidate[start + 1 : end] == match.group(1):
                    break
                bracket_run = match.group(3)
                if "\\" in bracket_run:
                    # String-escape repair may have escaped real newlines that
                    # belong to the swallowed bracket run; decode them back.
                    bracket_run = json.loads(f'"{bracket_run}"')
                candidate = (
                    candidate[:start]
                    + '"' + match.group(1) + '":' + bracket_run + '"'
                    + candidate[end + 1 :]
                )
                bounded_edits += 1
                operations.append("close_swallowed_object_key")
                continue
            break
    return (text, []) if bounded_edits else (candidate, operations)


def _repair_terminal_closer_sequence(text: str) -> tuple[str, bool]:
    """Replace a malformed closer-only suffix with its unique valid suffix."""
    stack: list[str] = []
    in_string = False
    escaped = False
    mismatch_at: int | None = None
    for index, char in enumerate(text):
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
        elif char in "{[":
            stack.append(char)
        elif char in "}]":
            if not stack or (stack[-1], char) not in {("{", "}"), ("[", "]")}:
                mismatch_at = index
                break
            stack.pop()
    if mismatch_at is None or in_string or not stack:
        return text, False
    suffix = text[mismatch_at:]
    if len(suffix) > 64 or any(char not in "}] \t\r\n" for char in suffix):
        return text, False
    closers = "".join("}" if opener == "{" else "]" for opener in reversed(stack))
    candidate = text[:mismatch_at] + closers
    return (candidate, True) if _loads_object(candidate) is not None else (text, False)


def _safe_parse_error(text: str, response_chars: int, response_sha256: str) -> ValueError:
    try:
        json.loads(text)
    except json.JSONDecodeError as exc:
        location = f"解析位置 line {exc.lineno}, col {exc.colno}: {exc.msg}。"
    else:
        location = ""
    return ValueError(
        "模型返回非 JSON，本地修复后仍无法解析。"
        f"{location}响应字符数: {response_chars}；响应摘要: {response_sha256 or '无'}。"
    )


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest() if text else ""
