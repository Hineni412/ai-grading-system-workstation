"""Local model requests answered by a human-directed external assistant."""
from __future__ import annotations

import base64
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import time
from typing import TYPE_CHECKING
from urllib.parse import urlsplit
import uuid

from backend.files.data_transfer_service import ensure_controlled_path
from backend.local_http import is_loopback_url
from backend.ops.lock import OpsOperationLock
from path_manager import current_data_root
from question_bank.atomic_files import write_byte_chunks_atomic, write_json_atomic

from .errors import LLMRequestDeferred

if TYPE_CHECKING:
    from openai.types.responses import Response

ASSISTANT_BASE_URL = "local://assistant"
_CHUNK_CHARS = 64 * 1024
_FINGERPRINT_ENCODER = json.JSONEncoder(sort_keys=True, ensure_ascii=False, allow_nan=False)


class AssistantTaskError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class AssistantEndpoint:
    base_url: str = ASSISTANT_BASE_URL
    exchange: Callable[[str, dict], object] | None = None


def is_assistant_url(base_url: object) -> bool:
    url = str(base_url or "").strip().rstrip("/")
    if url == ASSISTANT_BASE_URL:
        return True
    # Existing assistant profiles can keep their original loopback address.
    if not is_loopback_url(url):
        return False
    try:
        parsed = urlsplit(url)
        return (parsed.scheme == "http" and parsed.port is not None and parsed.path == "/assistant/v1"
                and parsed.username is None and parsed.password is None and not parsed.query and not parsed.fragment)
    except ValueError:
        return False


def assistant_task_root() -> Path:
    return current_data_root() / "assistant_tasks"


def _request_fingerprint(protocol: str, payload: dict) -> str:
    digest = hashlib.sha256(protocol.encode("utf-8"))
    # Retain the original canonical JSON bytes so restarts can replay old tasks.
    for token in _FINGERPRINT_ENCODER.iterencode(payload):
        for start in range(0, len(token), _CHUNK_CHARS):
            digest.update(token[start:start + _CHUNK_CHARS].encode("utf-8"))
    return digest.hexdigest()


def _decoded_image_chunks(value: str, start: int) -> Iterator[bytes]:
    end = len(value)
    padding = value.find("=", start)
    if padding != -1:
        # Python 3.12 patch releases disagree on redundant trailing '=' after
        # complete quartets. Preserve legacy images, never discard payload data.
        if value.count("=", padding) != end - padding:
            raise ValueError("Data after base64 padding")
        if padding > start and (padding - start) % 4 == 0:
            end = padding
    for offset in range(start, end, _CHUNK_CHARS):
        yield base64.b64decode(value[offset:min(offset + _CHUNK_CHARS, end)], validate=True)


class AssistantTasks:
    def __init__(self, root: Path, *, wait_seconds: float | None = 600):
        self.root = Path(root)
        self.wait_seconds = wait_seconds
        self._lock = OpsOperationLock(self.root)
        ensure_controlled_path(self._lock.lock_path, self.root)

    def _state_path(self, task_id: str) -> Path:
        try:
            path = self.root / str(uuid.UUID(task_id)) / "state.json"
        except ValueError as exc:
            raise AssistantTaskError("任务编号无效") from exc
        ensure_controlled_path(path, self.root)
        return path

    def _save(self, task_id: str, state: dict) -> None:
        write_json_atomic(self._state_path(task_id), {**state, "prompt_file": "prompt.json"})

    def read(self, task_id: str) -> dict:
        # On Windows the CLI can briefly deny opens while replacing state.json.
        # Retry only this read, never the task or a model request. Recheck the
        # controlled directory after each delay and close before decoding.
        for attempt in range(4):
            try:
                path = self._state_path(task_id)
                raw = path.read_bytes()
                break
            except FileNotFoundError as exc:
                raise AssistantTaskError("任务不存在") from exc
            except PermissionError:
                if attempt == 3:
                    raise
                time.sleep(0.005 * (2 ** attempt))
        state = json.loads(raw.decode("utf-8"))
        prompt_path = path.with_name("prompt.json")
        ensure_controlled_path(prompt_path, self.root)
        state["prompt_file"] = str(prompt_path.resolve())
        return state

    def _store_image(self, value: str) -> dict[str, str]:
        separator = value.find(",")
        header = value[:separator] if separator >= 0 else ""
        if ";base64" not in header:
            raise AssistantTaskError("图片必须使用 base64 数据格式")
        start = separator + 1
        try:
            chunks = _decoded_image_chunks(value, start)
            first = next(chunks, b"")
            digest = hashlib.sha256(first)
            for chunk in chunks:
                digest.update(chunk)
        except ValueError as exc:
            raise AssistantTaskError("图片数据无效") from exc
        suffix = ".png" if "png" in header else ".jpg"
        checksum = digest.hexdigest()
        asset = self.root / "image_assets" / f"{checksum}{suffix}"
        ensure_controlled_path(asset, self.root)
        try:
            with asset.open("rb") as existing:
                available = hashlib.file_digest(existing, "sha256").hexdigest() == checksum
        except FileNotFoundError:
            available = False
        if not available:
            contents = (first,) if len(value) - start <= _CHUNK_CHARS else _decoded_image_chunks(value, start)
            write_byte_chunks_atomic(asset, contents)
        return {"local_image": f"../{asset.relative_to(self.root).as_posix()}"}

    def prepare(self, protocol: str, payload: dict, request_id: str, *, scope: str = "") -> str:
        if payload.get("stream"):
            raise AssistantTaskError("仅支持完整结构化结果，暂不接收流式返回")
        fingerprint = _request_fingerprint(protocol, payload)
        if scope:
            request_id = f"{scope}:{fingerprint}"
        task_id = str(uuid.uuid5(uuid.NAMESPACE_URL, request_id)) if request_id else str(uuid.uuid4())
        with self._lock.acquire():
            path = self._state_path(task_id)
            if path.is_file():
                previous = self.read(task_id)
                if previous["input_fingerprint"] != fingerprint:
                    raise AssistantTaskError("同一请求编号的输入发生变化，未创建第二次模型任务")
                return task_id
            prompt_path = path.with_name("prompt.json")
            ensure_controlled_path(prompt_path, self.root)
            write_json_atomic(prompt_path, self._materialize(payload))
            self._save(task_id, {
                "id": task_id, "status": "pending", "protocol": protocol,
                "requested_model": payload.get("model", ""), "input_fingerprint": fingerprint,
                "created_at": datetime.now(timezone.utc).isoformat(),
                "deadline": time.time() + self.wait_seconds if self.wait_seconds is not None else None,
            })
        return task_id

    def _materialize(self, value):
        if isinstance(value, str) and value.startswith("data:image/"):
            return self._store_image(value)
        if isinstance(value, dict):
            return {key: self._materialize(child) for key, child in value.items()}
        if isinstance(value, list):
            return [self._materialize(child) for child in value]
        return value

    def pending(self) -> list[dict]:
        result = []
        for path in sorted(self.root.glob("*/state.json")):
            state = self.read(path.parent.name)
            if state["status"] == "pending":
                if state["deadline"] is not None and time.time() >= state["deadline"]:
                    self.abandon(path.parent.name, "expired")
                else:
                    result.append({k: state[k] for k in ("id", "requested_model", "created_at", "deadline", "prompt_file")})
        return result

    def abandon(self, task_id: str, status: str) -> dict:
        with self._lock.acquire():
            state = self.read(task_id)
            if state["status"] == "pending":
                state["status"] = status
                self._save(task_id, state)
            return state

    def reply(self, task_id: str, result, model: str, usage: dict | None = None) -> dict:
        if not model.strip():
            raise AssistantTaskError("请记录实际使用的模型名称")
        try:
            encoded_result = _FINGERPRINT_ENCODER.encode(result)
            json.dumps(usage, allow_nan=False)
        except (TypeError, ValueError) as exc:
            raise AssistantTaskError("模型结果不是有效 JSON") from exc
        with self._lock.acquire():
            state = self.read(task_id)
            if state["status"] == "completed":
                if state["executor_model"] == model and _FINGERPRINT_ENCODER.encode(state["result"]) == encoded_result:
                    return {"id": task_id, "status": "completed", "already_received": True}
                raise AssistantTaskError("已有不同返回，未覆盖已接收结果")
            if state["status"] == "pending" and state["deadline"] is not None and time.time() >= state["deadline"]:
                state["status"] = "expired"
                self._save(task_id, state)
            if state["status"] != "pending":
                raise AssistantTaskError("请求已结束或过期，不再接收模型返回")
            state.update(status="completed", result=result, executor_model=model,
                         usage=usage, completed_at=datetime.now(timezone.utc).isoformat())
            self._save(task_id, state)
        return {"id": task_id, "status": "completed", "already_received": False}

    def wait(self, task_id: str, *, should_stop: Callable[[], bool] | None = None) -> Response:
        if self.wait_seconds is None:
            raise AssistantTaskError("持久任务须通过原业务续批。")
        deadline = time.monotonic() + self.wait_seconds
        while True:
            state = self.read(task_id)
            if state["status"] == "pending":
                remaining = min(deadline - time.monotonic(), state["deadline"] - time.time())
                if should_stop is not None and should_stop():
                    state = self.abandon(task_id, "cancelled")
                elif remaining <= 0:
                    state = self.abandon(task_id, "expired")
                else:
                    time.sleep(min(0.2, remaining))
                    continue
            status = state["status"]
            if status == "completed":
                return _assistant_response(state)
            if status == "cancelled":
                raise LLMRequestDeferred("已停止等待外部助手，任务已保留")
            if status == "expired":
                raise TimeoutError("等待外部助手超时；任务已保留，未自动追加模型任务")
            raise AssistantTaskError("此前请求已结束；请先核对任务状态")


def _assistant_response(state: dict) -> Response:
    from openai.types.responses import Response

    result = state["result"]
    text = result if isinstance(result, str) else json.dumps(result, ensure_ascii=False)
    task_id = state["id"]
    return Response.model_construct(
        id=task_id, object="response", model=state["executor_model"],
        status="completed", created_at=int(time.time()), usage=state.get("usage"),
        output=[{"id": f"message-{task_id}", "type": "message", "role": "assistant", "status": "completed",
                 "content": [{"type": "output_text", "text": text, "annotations": []}]}],
    )
