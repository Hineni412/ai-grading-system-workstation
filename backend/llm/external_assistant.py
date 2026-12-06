"""Local model requests answered by a human-directed external assistant."""
from __future__ import annotations

import asyncio
import base64
from collections.abc import Iterator
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import threading
import time
import uuid

from fastapi import FastAPI, HTTPException, Request
from starlette.concurrency import run_in_threadpool

from backend.files.data_transfer_service import ensure_controlled_path
from question_bank.atomic_files import write_byte_chunks_atomic

REQUEST_ID_HEADER = "x-ai-grading-request-id"
_CHUNK_CHARS = 64 * 1024
_FINGERPRINT_ENCODER = json.JSONEncoder(sort_keys=True, ensure_ascii=False, allow_nan=False)


def _request_fingerprint(protocol: str, payload: dict) -> str:
    digest = hashlib.sha256(protocol.encode("utf-8"))
    # Retain the original canonical JSON bytes so restarts can replay old tasks.
    for token in _FINGERPRINT_ENCODER.iterencode(payload):
        for start in range(0, len(token), _CHUNK_CHARS):
            digest.update(token[start:start + _CHUNK_CHARS].encode("utf-8"))
    return digest.hexdigest()


def _decoded_image_chunks(value: str, start: int) -> Iterator[bytes]:
    for offset in range(start, len(value), _CHUNK_CHARS):
        stop = offset + _CHUNK_CHARS
        encoded = value[offset:stop]
        if stop < len(value) and ("=" in encoded or value[stop] == "="):
            # Let the standard decoder validate a legacy noncanonical padding suffix as a unit.
            yield base64.b64decode(value[offset:], validate=True)
            return
        yield base64.b64decode(encoded, validate=True)


class AssistantTasks:
    def __init__(self, root: Path, *, wait_seconds: float = 600):
        self.root = Path(root)
        self.wait_seconds = wait_seconds
        self.lock = threading.RLock()

    def _folder(self, task_id: str) -> Path:
        try:
            return self.root / str(uuid.UUID(task_id))
        except ValueError as exc:
            raise HTTPException(422, "任务编号无效") from exc

    def _save(self, task_id: str, state: dict) -> None:
        from backend.files.storage_ledger import track_storage_files
        path = self._folder(task_id) / "state.json"
        with track_storage_files(path) as storage_temporary:
            temporary = path.with_suffix(".tmp")
            storage_temporary.append(temporary)
            temporary.write_text(json.dumps({**state, "prompt_file": "prompt.json"}, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")
            temporary.replace(path)

    def read(self, task_id: str) -> dict:
        path = self._folder(task_id) / "state.json"
        if not path.is_file():
            raise HTTPException(404, "任务不存在")
        state = json.loads(path.read_text(encoding="utf-8"))
        state["prompt_file"] = str((path.parent / "prompt.json").resolve())
        return state

    def _store_image(self, value: str) -> dict[str, str]:
        separator = value.find(",")
        header = value[:separator] if separator >= 0 else ""
        if ";base64" not in header:
            raise HTTPException(422, "图片必须使用 base64 数据格式")
        start = separator + 1
        try:
            chunks = _decoded_image_chunks(value, start)
            first = next(chunks, b"")
            digest = hashlib.sha256(first)
            for chunk in chunks:
                digest.update(chunk)
        except ValueError as exc:
            raise HTTPException(422, "图片数据无效") from exc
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

    def prepare_json(self, protocol: str, body_chunks: list[bytes], request_id: str) -> str:
        body = b"".join(body_chunks)
        body_chunks.clear()
        payload = json.loads(body)
        del body
        if not isinstance(payload, dict) or payload.get("stream"):
            raise HTTPException(422, "仅支持完整结构化结果，不支持流式返回")
        return self.prepare(protocol, payload, request_id)

    def prepare(self, protocol: str, payload: dict, request_id: str) -> str:
        # A cache key for paid model input. New logical requests have new IDs.
        task_id = str(uuid.uuid5(uuid.NAMESPACE_URL, request_id)) if request_id else str(uuid.uuid4())
        fingerprint = _request_fingerprint(protocol, payload)
        with self.lock:
            folder = self._folder(task_id)
            if (folder / "state.json").exists():
                previous = self.read(task_id)
                if previous["input_fingerprint"] != fingerprint:
                    raise HTTPException(409, "同一请求编号的输入发生变化，未创建第二次模型任务")
                return task_id
            folder.mkdir(parents=True, exist_ok=True)
            def materialize(value):
                if isinstance(value, str) and value.startswith("data:image/"):
                    return self._store_image(value)
                if isinstance(value, dict):
                    return {k: materialize(v) for k, v in value.items()}
                if isinstance(value, list):
                    return [materialize(v) for v in value]
                return value
            prompt = materialize(payload)
            from backend.files.storage_ledger import track_storage_files
            with track_storage_files(folder / 'prompt.json'):
                (folder / "prompt.json").write_text(json.dumps(prompt, ensure_ascii=False, indent=2), encoding="utf-8")
            self._save(task_id, {"id": task_id, "status": "pending", "protocol": protocol,
                "requested_model": payload.get("model", ""), "input_fingerprint": fingerprint,
                "created_at": datetime.now(timezone.utc).isoformat(),
                "deadline": time.time() + self.wait_seconds,
                "prompt_file": str((folder / "prompt.json").resolve())})
        return task_id

    def pending(self) -> list[dict]:
        result = []
        with self.lock:
            for path in sorted(self.root.glob("*/state.json")):
                state = self.read(path.parent.name)
                if state["status"] == "pending":
                    if time.time() >= state["deadline"]:
                        state["status"] = "expired"
                        self._save(state["id"], state)
                    else:
                        result.append({k: state[k] for k in ("id", "requested_model", "created_at", "deadline", "prompt_file")})
        return result

    def abandon(self, task_id: str, status: str) -> None:
        with self.lock:
            state = self.read(task_id)
            if state["status"] == "pending":
                state["status"] = status
                self._save(task_id, state)

    def reply(self, task_id: str, result, model: str, usage: dict | None = None) -> dict:
        if not model.strip():
            raise HTTPException(422, "请记录实际使用的模型名称")
        try:
            json.dumps(result, allow_nan=False)
        except (TypeError, ValueError) as exc:
            raise HTTPException(422, "模型结果不是有效 JSON") from exc
        with self.lock:
            state = self.read(task_id)
            if state["status"] == "completed":
                if state["result"] == result and state["executor_model"] == model:
                    return {"id": task_id, "status": "completed", "already_received": True}
                raise HTTPException(409, "已有不同返回，未覆盖已接收结果")
            if state["status"] != "pending" or time.time() >= state["deadline"]:
                raise HTTPException(409, "请求已结束或过期，不再接收模型返回")
            state.update(status="completed", result=result, executor_model=model,
                         usage=usage, completed_at=datetime.now(timezone.utc).isoformat())
            self._save(task_id, state)
        return {"id": task_id, "status": "completed", "already_received": False}

    def response(self, task_id: str) -> dict:
        state = self.read(task_id)
        text = state["result"] if isinstance(state["result"], str) else json.dumps(state["result"], ensure_ascii=False)
        common = {"id": task_id, "model": state["executor_model"]}
        if state["protocol"] == "chat":
            value = {**common, "object": "chat.completion", "created": int(time.time()),
                "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": text}}]}
        else:
            value = {**common, "object": "response", "status": "completed", "created_at": int(time.time()),
                "output": [{"id": "message-" + task_id, "type": "message", "role": "assistant", "status": "completed",
                            "content": [{"type": "output_text", "text": text, "annotations": []}]}]}
        if state.get("usage") is not None:
            value["usage"] = state["usage"]
        return value


def create_assistant_app(root: Path, *, wait_seconds: float = 600) -> FastAPI:
    app = FastAPI(title="本机外部助手任务通道", docs_url=None, redoc_url=None)
    store = AssistantTasks(root, wait_seconds=wait_seconds)
    app.state.tasks = store

    @app.get("/health")
    def health():
        return {"service": "ai-grading-external-assistant", "task_root": str(store.root.resolve())}

    @app.get("/tasks")
    def pending():
        return {"tasks": store.pending()}

    @app.get("/tasks/{task_id}")
    def show(task_id: str):
        state = store.read(task_id)
        return {k: v for k, v in state.items() if k not in {"result", "input_fingerprint"}}

    @app.post("/tasks/{task_id}/reply")
    async def reply(task_id: str, request: Request):
        payload = await request.json()
        if not isinstance(payload, dict) or "result" not in payload or not isinstance(payload.get("model"), str):
            raise HTTPException(422, "需要 result 和实际 model")
        return await run_in_threadpool(store.reply, task_id, payload["result"], payload["model"], payload.get("usage"))

    async def complete(request: Request, protocol: str):
        chunks = [chunk async for chunk in request.stream() if chunk]
        task_id = await run_in_threadpool(store.prepare_json, protocol, chunks, request.headers.get(REQUEST_ID_HEADER, ""))
        while True:
            state = store.read(task_id)
            if state["status"] == "completed":
                return store.response(task_id)
            if state["status"] != "pending":
                raise HTTPException(409, "此前请求已结束；请先核对任务状态，不会自动追加模型任务")
            if time.time() >= state["deadline"]:
                store.abandon(task_id, "expired")
                raise HTTPException(408, "等待外部助手超时；请求已保留，未自动追加模型任务")
            if await request.is_disconnected():
                store.abandon(task_id, "disconnected")
                raise HTTPException(409, "调用方已断开，请先核对业务任务状态")
            await asyncio.sleep(0.2)

    @app.post("/assistant/v1/chat/completions")
    async def chat(request: Request):
        return await complete(request, "chat")

    @app.post("/assistant/v1/responses")
    async def responses(request: Request):
        return await complete(request, "responses")

    return app
