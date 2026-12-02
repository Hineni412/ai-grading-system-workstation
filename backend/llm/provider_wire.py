"""Translate the grading contract at the single paid request boundary."""
from __future__ import annotations

import json
from collections.abc import Mapping
from typing import TYPE_CHECKING
from urllib.parse import quote

if TYPE_CHECKING:
    from openai.types.responses import Response

from .provider_catalog import LLMProtocol, PROVIDERS, ZHIPU_TEXT_JSON_MODELS


def _claude_schema(schema: dict) -> dict:
    # Claude enforces the structure. Keep unsupported bounds as instructions
    # here; the gateway checks the complete original schema on the first reply.
    result = dict(schema)
    local_bounds = ("minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum",
                    "minLength", "maxLength", "minItems", "maxItems", "multipleOf")
    constraints = []
    for key in local_bounds:
        if key in result and not (key == "minItems" and result[key] in (0, 1)):
            constraints.append(f"{key}={result.pop(key)}")
    if constraints:
        result["description"] = " ".join(filter(None, (result.get("description"), ", ".join(constraints))))
    for key in ("properties", "$defs"):
        if key in result:
            result[key] = {name: _claude_schema(child) for name, child in result[key].items()}
    if "items" in result:
        result["items"] = _claude_schema(result["items"])
    for key in ("anyOf", "oneOf", "allOf"):
        if key in result:
            result[key] = [_claude_schema(child) for child in result[key]]
    return result


def _content_part(part: dict, protocol: LLMProtocol) -> dict:
    if part.get("type") in {"input_text", "output_text", "text"}:
        text = part["text"]
        return {"text": text} if protocol == LLMProtocol.GEMINI else {"type": "text", "text": text}
    if part.get("type") != "input_image":
        raise ValueError("当前服务接口无法发送这种输入。")
    url = part["image_url"]
    if protocol == LLMProtocol.CHAT:
        image = {"url": url}
        if part.get("detail"):
            image["detail"] = part["detail"]
        return {"type": "image_url", "image_url": image}
    header, separator, data = url.partition(";base64,")
    if url.startswith("data:") and separator:
        mime = header[5:]
        if protocol == LLMProtocol.GEMINI:
            return {"inlineData": {"mimeType": mime, "data": data}}
        return {"type": "image", "source": {"type": "base64", "media_type": mime, "data": data}}
    if protocol == LLMProtocol.GEMINI:
        return {"fileData": {"fileUri": url}}
    return {"type": "image", "source": {"type": "url", "url": url}}


def _messages(payload: Mapping, protocol: LLMProtocol, *, native_chat: bool) -> tuple[list, list]:
    inputs = payload["input"]
    if isinstance(inputs, str):
        inputs = [{"role": "user", "content": inputs}]
    if payload.get("instructions"):
        inputs = [{"role": "system", "content": payload["instructions"]}, *inputs]
    messages, system = [], []
    for message in inputs:
        role, content = message["role"], message["content"]
        if isinstance(content, str):
            content = [{"type": "input_text", "text": content}]
        parts = [_content_part(part, protocol) for part in content]
        if role in ("system", "developer") and (native_chat or protocol != LLMProtocol.CHAT):
            system.extend(parts)
        elif protocol == LLMProtocol.GEMINI:
            messages.append({"role": "model" if role == "assistant" else "user", "parts": parts})
        elif native_chat and all(part["type"] == "text" for part in parts):
            messages.append({"role": role, "content": "\n\n".join(part["text"] for part in parts)})
        else:
            messages.append({"role": role, "content": parts})
    return messages, system


def prepare_request(provider: str, protocol: LLMProtocol, model: str, payload: dict) -> tuple[str, dict]:
    fmt = payload["text"]["format"]
    inputs = payload["input"]
    has_images = not isinstance(inputs, str) and any(
        isinstance(message, dict) and isinstance(message.get("content"), list)
        and any(part.get("type") == "input_image" for part in message["content"])
        for message in inputs
    )
    preset = PROVIDERS[provider]
    if has_images and preset.get("schema_text_only"):
        raise ValueError(f"{preset['name']}的严格输出仅用于纯文字任务，本次带图请求未发送。请选择支持带图严格输出的服务。")
    if has_images and model in preset.get("text_only_models", ()):
        raise ValueError(f"{model} 仅支持文字，本次带图请求未发送。请选择支持图片的模型。")
    if protocol == LLMProtocol.RESPONSES:
        if provider == "deepseek":
            # The native API mandates schema adherence for type=json_schema.
            fmt = {key: value for key, value in fmt.items() if key != "strict"}
            payload = {**payload, "text": {"format": fmt}}
        return "/responses", {**payload, "model": model}

    messages, system = _messages(payload, protocol, native_chat=protocol == LLMProtocol.CHAT and provider != "custom")
    maximum = payload["max_output_tokens"]
    effort = (payload.get("reasoning") or {}).get("effort")
    if protocol == LLMProtocol.GEMINI:
        config = {"responseMimeType": "application/json", "responseJsonSchema": fmt["schema"],
                  "maxOutputTokens": maximum}
        if effort:
            native = effort.upper() if provider != "custom" or effort in {"minimal", "low", "medium", "high", "xhigh"} else effort
            config["thinkingConfig"] = {"thinkingLevel": native}
        body = {"contents": messages, "generationConfig": config}
        if system:
            body["systemInstruction"] = {"parts": system}
        return f"/models/{quote(model.removeprefix('models/'), safe='')}:generateContent", body
    if protocol == LLMProtocol.CLAUDE:
        output = {"format": {"type": "json_schema", "schema": _claude_schema(fmt["schema"])}}
        if effort:
            output["effort"] = effort
        body = {"model": model, "messages": messages, "max_tokens": maximum, "output_config": output}
        if system:
            body["system"] = system
        return "/messages", body
    limit_field = "max_tokens" if provider in {"zhipu", "qianfan"} else "max_completion_tokens"
    body = {"model": model, "messages": messages, limit_field: maximum}
    if preset.get("schema_in_prompt"):
        schema_text = json.dumps(fmt["schema"], ensure_ascii=False, separators=(",", ":"))
        system.append({"type": "text", "text": f"按以下 JSON Schema 返回一个完整的 JSON 对象，仅输出对象正文。\n{schema_text}"})
        # Zhipu's vision request does not declare response_format.
        if not has_images and model in ZHIPU_TEXT_JSON_MODELS:
            body["response_format"] = {"type": "json_object"}
    else:
        body["response_format"] = {"type": "json_schema", "json_schema": {
            "name": fmt["name"], "schema": fmt["schema"], "strict": True}}
    if system:
        if any(part["type"] != "text" for part in system):
            raise ValueError("该服务的系统说明仅支持文字，请求未发送。")
        messages.insert(0, {"role": "system", "content": "\n\n".join(part["text"] for part in system)})
    if provider == "qianfan" and effort == "none":
        body["thinking"] = {"type": "disabled"}
    elif effort:
        body["reasoning_effort"] = effort
    return "/chat/completions", body


def send_request(client, protocol: LLMProtocol, path: str, body: dict, timeout: float):
    if protocol == LLMProtocol.RESPONSES:
        return client.responses.create(**body, timeout=timeout)
    from httpx import Response as HTTPResponse
    from openai import omit

    headers = {"Authorization": f"Bearer {client.api_key}"}
    if protocol == LLMProtocol.GEMINI:
        headers = {"Authorization": omit, "x-goog-api-key": client.api_key}
    elif protocol == LLMProtocol.CLAUDE:
        headers = {"Authorization": omit, "x-api-key": client.api_key, "anthropic-version": "2023-06-01"}
    http_response = client.post(path, cast_to=HTTPResponse, body=body, options={"timeout": timeout, "headers": headers})
    response = _response(protocol, http_response.json())
    response._request_id = (
        http_response.headers.get("request-id") or http_response.headers.get("x-request-id")
        or http_response.headers.get("x-goog-request-id")
    )
    return response


def _response(protocol: LLMProtocol, raw: dict) -> Response:
    from openai.types.responses import Response

    if protocol == LLMProtocol.GEMINI:
        candidate = (raw.get("candidates") or [{}])[0]
        parts = (candidate.get("content") or {}).get("parts", [])
        text = "".join(part.get("text", "") for part in parts if not part.get("thought"))
        finish = candidate.get("finishReason") or (raw.get("promptFeedback") or {}).get("blockReason")
        model, identifier = raw.get("modelVersion"), raw.get("responseId")
        usage = raw.get("usageMetadata") or {}
        inputs = usage.get("promptTokenCount", 0)
        reasoning = usage.get("thoughtsTokenCount", 0)
        outputs = usage.get("candidatesTokenCount", 0) + reasoning
        cached, total = usage.get("cachedContentTokenCount", 0), usage.get("totalTokenCount")
        complete = finish == "STOP"
    elif protocol == LLMProtocol.CLAUDE:
        text = "".join(part.get("text", "") for part in raw.get("content", []) if part.get("type") == "text")
        finish = raw.get("stop_reason")
        model, identifier = raw.get("model"), raw.get("id")
        usage = raw.get("usage") or {}
        cached = usage.get("cache_read_input_tokens", 0)
        inputs = usage.get("input_tokens", 0) + cached + usage.get("cache_creation_input_tokens", 0)
        outputs, reasoning, total = usage.get("output_tokens", 0), 0, None
        complete = finish == "end_turn"
    else:
        choice = (raw.get("choices") or [{}])[0]
        message = choice.get("message") or {}
        content = message.get("content") or ""
        text = content if isinstance(content, str) else "".join(
            part.get("text", "") for part in content if part.get("type") == "text")
        finish = "refusal" if message.get("refusal") else choice.get("finish_reason")
        model, identifier = raw.get("model"), raw.get("id")
        usage = raw.get("usage") or {}
        inputs, outputs = usage.get("prompt_tokens", 0), usage.get("completion_tokens", 0)
        cached = (usage.get("prompt_tokens_details") or {}).get("cached_tokens", 0)
        reasoning = (usage.get("completion_tokens_details") or {}).get("reasoning_tokens", 0)
        total = usage.get("total_tokens")
        complete = finish == "stop"
    reason = str(finish or "unknown").lower()
    if reason in {"max_tokens", "max_output_tokens", "length"}:
        reason = "max_output_tokens"
    elif reason in {"safety", "refusal", "blocklist", "recitation", "prohibited_content", "spii", "image_safety"}:
        reason = "content_filter"
    return Response.model_construct(
        id=identifier, model=model, status="completed" if complete else "incomplete",
        provider_stop_reason=finish, incomplete_details=None if complete else {"reason": reason},
        output=[{"type": "message", "role": "assistant", "content": [
            {"type": "output_text", "text": text, "annotations": []}]}],
        usage={"input_tokens": inputs, "output_tokens": outputs, "total_tokens": total if total is not None else inputs + outputs,
               "input_tokens_details": {"cached_tokens": cached}, "output_tokens_details": {"reasoning_tokens": reasoning}},
    )
