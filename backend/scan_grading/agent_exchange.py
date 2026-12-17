"""Job-scoped external transport. All prompt and scoring decisions belong to formal grading."""
from __future__ import annotations

import json
import time
from pathlib import Path
from threading import Lock

from backend.files.data_transfer_service import ensure_controlled_path
from backend.llm.errors import AwaitingAgentReply
from backend.llm.external_assistant import (
    ASSISTANT_BASE_URL, AssistantEndpoint, AssistantTaskError, AssistantTasks, _assistant_response,
)
from backend.llm.llm_client import LLMClient, LLMSettings
from backend.llm.structured_output import parse_strict_json, response_validator
from question_bank.atomic_files import write_json_atomic

from .grading_run_identity import AGENT_MODEL


class AgentGradingClient(LLMClient):
    """An isolated client: never load an account, change settings or fall back to a provider."""

    def __init__(self):
        super().__init__(LLMSettings(
            api_key="local-assistant-no-api-key", base_url=ASSISTANT_BASE_URL,
            ocr_model=AGENT_MODEL, grading_model=AGENT_MODEL, config_model=AGENT_MODEL,
            policy_profile={"max_auto_retries": 0, "request_speed_mode": "custom",
                            "requests_per_minute": 10000, "max_concurrent_requests": 4},
        ))

        self.client = self.config_client = AssistantEndpoint(exchange=self._exchange)
        self._lock = Lock()
        self._pending = []
        self._queue = None

    def bind_run(self, data_root, run, records):
        self._queue = AgentQueue(data_root, run)
        # Resuming a subset changes positional IDs and the paper source label in
        # the original scanner. Preserve the exact initial model inputs instead.
        roster = self._queue.load("papers.json", {})
        for paper_id, group, student_id in records:
            row = roster.setdefault(str(paper_id), {
                "index": len(roster) + 1, "source": group.source_label, "student_id": student_id,
            })
            if row["student_id"] != student_id:
                raise AssistantTaskError("答卷归属发生变化，不能复用请求。")
            group.request_position = row["index"]
            group.source_label = row["source"]
        self._queue.save("papers.json", roster)

    def _exchange(self, protocol, payload):
        if self._queue is None or protocol != "responses":
            raise AssistantTaskError("缺少外部 Agent 批改任务。")
        tasks = self._queue
        task_id = tasks.prepare(protocol, payload, "", scope=tasks.scope)
        state = tasks.read(task_id)
        if state["status"] == "completed":
            return _assistant_response(state)
        if state["status"] != "pending":
            raise AssistantTaskError("外部请求已终止。")
        with self._lock:
            self._pending.append(task_id)
        raise AwaitingAgentReply()

    def finish_round(self):
        self._queue.save("active.json", {"requests": self._pending})


class AgentQueue(AssistantTasks):
    """A paused run owns its receipts. No live server worker or API timeout is needed."""

    def __init__(self, data_root, run):
        if run.executor != "external_agent":
            raise AssistantTaskError("该任务未指定外部 Agent。")
        self.scope = f"{run.session_id}-{run.id}-{run.run_token}"
        root = Path(data_root) / "assistant_tasks" / "runs" / self.scope
        ensure_controlled_path(root, Path(data_root))
        super().__init__(root, wait_seconds=None)

    def load(self, name, default):
        path = self.root / name
        ensure_controlled_path(path, self.root)
        return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else default

    def save(self, name, data):
        path = self.root / name
        ensure_controlled_path(path, self.root)
        write_json_atomic(path, data)

    def batch(self, limit: int, worker: str):
        # A second reader with the same name can recover its outstanding batch.
        # Leases expire, answers do not. This is independent of the API timeout.
        with self._lock.acquire():
            ids = self.load("active.json", {}).get("requests", [])
            states = [self.read(task_id) for task_id in ids]
            pending = [state for state in states if state["status"] == "pending"]
            now = time.time()
            owned, available = [], []
            for state in pending:
                if state.get("leased_until", 0) <= now:
                    available.append(state)
                elif state.get("worker") == worker:
                    owned.append(state)
            tasks = []
            for state in (owned + available)[:limit]:
                state.update(worker=worker, leased_until=now + 1800)
                tasks.append({"id": state["id"], "prompt_file": state["prompt_file"],
                              "leased_until": state["leased_until"]})
                self._save(state["id"], state)
            return {"pending": len(pending), "received": len(ids) - len(pending),
                    "available": len(owned) + len(available), "requests": tasks}

    def receive(self, task_id: str, text: str, model: str, worker: str):
        state = self.read(task_id)
        if state["status"] == "pending":
            if task_id not in self.load("active.json", {}).get("requests", []):
                raise AssistantTaskError("该请求不属于当前待批范围。")
            if state.get("worker") != worker:
                raise AssistantTaskError("请先由当前执行者领取请求。")
        payload = json.loads(Path(state["prompt_file"]).read_text(encoding="utf-8"))
        answer = parse_strict_json(text, response_validator(payload))
        return self.reply(task_id, answer, model.strip())
