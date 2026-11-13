from __future__ import annotations
from backend.llm.execution import LLMExecutionGovernorRegistry
from types import SimpleNamespace
import pytest
from backend.llm.gateway import LLMGateway

from backend.llm.policy import LLMRequestKind
import importlib
import subprocess
from pathlib import Path
from tools import check_tracked_user_data, run_test_suite


class StatusError(Exception):
    def __init__(
        self,
        status_code: int,
        message: str = "request failed",
        *,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.response = SimpleNamespace(
            status_code=status_code,
            headers=headers or {},
        )


class FakeCreate:
    def __init__(self, outcomes: list[object]) -> None:
        self._outcomes = list(outcomes)
        self.calls: list[dict[str, object]] = []

    def create(self, **kwargs: object) -> object:
        self.calls.append(kwargs)
        outcome = self._outcomes.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome


class RecordingPacer:
    def __init__(self) -> None:
        self.calls: list[tuple[str, LLMRequestKind, int]] = []

    def acquire(
        self,
        config_key: str,
        kind: LLMRequestKind,
        requests_per_minute: int,
    ) -> None:
        self.calls.append((config_key, kind, requests_per_minute))


class RecordingSink:
    def __init__(self) -> None:
        self.events = []

    def write(self, event: object) -> None:
        self.events.append(event)


class StepClock:
    def __init__(self, step: float = 0.025) -> None:
        self.value = 0.0
        self.step = step

    def __call__(self) -> float:
        current = self.value
        self.value += self.step
        return current


def _response() -> SimpleNamespace:
    return SimpleNamespace(
        usage=SimpleNamespace(
            prompt_tokens=7,
            completion_tokens=3,
            total_tokens=10,
        )
    )


def _client_for(protocol: str, operation: FakeCreate) -> SimpleNamespace:
    if protocol == "chat":
        return SimpleNamespace(
            chat=SimpleNamespace(completions=operation),
        )
    return SimpleNamespace(responses=operation)


def _gateway(
    *,
    sink: object | None = None,
    sleeper=lambda _seconds: None,
) -> LLMGateway:
    clock = StepClock()

    def advance_time(seconds: float) -> None:
        sleeper(seconds)
        clock.value += seconds

    return LLMGateway(
        profile=None,
        config_key="profile-a",
        pacers=RecordingPacer(),
        governors=LLMExecutionGovernorRegistry(clock=clock),
        usage_sink=sink or RecordingSink(),
        trace_sink=RecordingSink(),
        clock=clock,
        sleeper=advance_time,
    )


def test_rate_limit_retries_are_bounded_and_share_request_id():
    result = _response()
    operation = FakeCreate([StatusError(429), StatusError(429), result])
    sink = RecordingSink()
    gateway = _gateway(sink=sink)

    actual = gateway.chat_completions(
        request_kind=LLMRequestKind.GRADING,
        client=_client_for("chat", operation),
        model="g",
        kwargs={"messages": []},
        request_id="req-fixed",
    )

    assert actual is result
    assert len(operation.calls) == 3
    assert {event.request_id for event in sink.events} == {"req-fixed"}
    assert [event.attempt for event in sink.events] == [1, 2, 3]
    assert [event.success for event in sink.events] == [False, False, True]
    assert [event.error_category for event in sink.events[:2]] == ["rate_limit", "rate_limit"]
    assert gateway.governors.status(gateway.governor_scope)["physical_request_count"] == 3


def test_retry_budget_exhaustion_reraises_last_error():
    errors = [StatusError(503), StatusError(503), StatusError(503)]
    operation = FakeCreate(list(errors))
    sink = RecordingSink()
    gateway = _gateway(sink=sink)

    with pytest.raises(StatusError) as raised:
        gateway.chat_completions(
            request_kind=LLMRequestKind.GRADING,
            client=_client_for("chat", operation),
            model="g",
            kwargs={"messages": []},
        )

    assert raised.value is errors[-1]
    assert len(operation.calls) == 3
    assert [event.attempt for event in sink.events] == [1, 2, 3]


def test_allow_retry_false_makes_exactly_one_physical_request(tmp_path):
    error = StatusError(429)
    operation = FakeCreate([error])
    sleeper_calls: list[float] = []
    gateway = _gateway(sleeper=sleeper_calls.append)

    with pytest.raises(StatusError) as raised:
        gateway.responses(
            request_kind=LLMRequestKind.TAGGING,
            client=_client_for("responses", operation),
            model="t",
            kwargs={"input": "x"},
            allow_retry=False,
        )

    assert raised.value is error
    assert len(operation.calls) == 1
    assert sleeper_calls == []
    assert gateway.governors.status(gateway.governor_scope)["physical_request_count"] == 1

    # The external channel answers this same single-request workflow. Replaying
    # its transport or reply must not ask the paid model to solve it twice.
    import json
    import time
    from concurrent.futures import ThreadPoolExecutor
    import httpx
    from fastapi.testclient import TestClient
    from openai import OpenAI
    from backend.llm.external_assistant import AssistantTasks, create_assistant_app

    broker = create_assistant_app(tmp_path / "TEST-assistant", wait_seconds=10)
    with TestClient(broker) as local, ThreadPoolExecutor(max_workers=1) as pool:
        sent = []
        def forward(request):
            sent.append(request)
            response = local.request(request.method, request.url.path,
                                     content=request.content, headers=dict(request.headers))
            return httpx.Response(response.status_code, content=response.content, headers=response.headers)
        with httpx.Client(transport=httpx.MockTransport(forward)) as http:
            client = OpenAI(api_key="local-no-key", base_url="http://127.0.0.1:8036/assistant/v1", http_client=http, max_retries=0)
            request_args = dict(request_kind=LLMRequestKind.TAGGING, client=client,
                                model="external-assistant", kwargs={"input": "TEST-question", "text": {"format": {"type": "json_object"}}}, request_id="TEST-one-logical-request")
            future = pool.submit(_gateway().responses, **request_args)
            deadline = time.monotonic() + 5
            pending = []
            while not pending and time.monotonic() < deadline:
                pending = local.get("/tasks").json()["tasks"]
                time.sleep(0.01)
            assert len(pending) == 1
            task_id = pending[0]["id"]
            body = {"result": {"tags": ["TEST-知识点"]}, "model": "TEST-model"}
            assert local.post(f"/tasks/{task_id}/reply", json=body).status_code == 200
            assert json.loads(future.result(timeout=5).output_text) == body["result"]
            assert sent[0].headers["x-ai-grading-request-id"] == "TEST-one-logical-request"
            assert local.post(f"/tasks/{task_id}/reply", json=body).json()["already_received"] is True
            assert local.post(f"/tasks/{task_id}/reply", json={**body, "result": {"tags": []}}).status_code == 409
            assert json.loads(_gateway().responses(**request_args).output_text) == body["result"]
            reopened = AssistantTasks(tmp_path / "TEST-assistant")
            assert reopened.read(task_id)["executor_model"] == "TEST-model"
            assert len(list((tmp_path / "TEST-assistant").glob("*/state.json"))) == 1
            assert local.post("/assistant/v1/responses", headers={"x-ai-grading-request-id": "TEST-one-logical-request"},
                              json={"input": "changed"}).status_code == 409
            stopped = reopened.prepare("chat", {"model": "local", "messages": []}, "TEST-stopped")
            reopened.abandon(stopped, "expired")
            assert local.post(f"/tasks/{stopped}/reply", json=body).status_code == 409


def llm_transport__transport():
    return importlib.import_module("backend.llm.transport")


def test_sdk_client_disables_sdk_retries_and_uses_a_bounded_default_timeout() -> None:
    transport = llm_transport__transport()
    factory_calls: list[dict[str, object]] = []
    fake_client = object()

    def fake_factory(**kwargs: object) -> object:
        factory_calls.append(kwargs)
        return fake_client

    created = transport.create_openai_client(
        " secret ",
        "https://example.test/",
        client_factory=fake_factory,
    )

    assert created is fake_client
    assert factory_calls == [
        {
            "api_key": "secret",
            "base_url": "https://example.test/v1",
            "timeout": 120.0,
            "max_retries": 0,
        }
    ]


def test_repository_check_rejects_private_files_outside_user_data(monkeypatch, capsys):
    blocked = [
        'user_data/databases/grading_system.db', 'question_bank/QUESTION_BANK.DB',
        'config/api_profiles.json.bak', 'config/.env.production', 'keys/client.pem',
        'question_bank/question_bank.db-wal', 'temporary/export.sqlite3.bak',
        'backups/private.zip', 'output/TEST-report.html', 'runtime/python/python.exe',
        'frontend/dist/index.html', 'scratch/private\nexam.json',
    ]
    paths = [
        *blocked, 'backend/repositories/db_manager.py', 'docs/security/SECURITY.md',
        'config/.env.example', 'frontend/src/api/sessions.ts',
    ]

    def git_listing(command, **kwargs):
        assert command == ['git', 'ls-files', '-z']
        return subprocess.CompletedProcess(command, 0, stdout='\0'.join(paths) + '\0')

    monkeypatch.setattr(check_tracked_user_data.subprocess, 'run', git_listing)
    assert check_tracked_user_data.main() == 1
    output = capsys.readouterr().out
    assert all(repr(path) in output for path in blocked)
    assert 'backend/repositories/db_manager.py' not in output


def test_isolated_environment_removes_api_keys_and_uses_sandbox(
    tmp_path: Path,
    monkeypatch,
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "secret")
    monkeypatch.setenv("EXAMPLE_API_KEY", "secret")
    monkeypatch.setenv("AI_GRADING_DATA_DIR", "D:/real-data")
    monkeypatch.setenv("AI_GRADING_WORKTREE_DATA_DIR", "D:/real-worktree-data")
    monkeypatch.setenv("AI_GRADING_API_PROFILES_PATH", "D:/real-profile.json")
    monkeypatch.setenv("AI_GRADING_TAXONOMY_STATE_PATH", "D:/real-taxonomy.json")
    monkeypatch.setenv("AI_GRADING_OPS_STATE_DIR", "D:/real-ops")

    environment = run_test_suite._isolated_environment(tmp_path)

    assert "OPENAI_API_KEY" not in environment
    assert "EXAMPLE_API_KEY" not in environment
    assert environment["AI_GRADING_DATA_DIR"] == str(tmp_path / "user_data")
    assert environment["AI_GRADING_WORKTREE_DATA_DIR"] == str(tmp_path / "user_data")
    assert environment["AI_GRADING_API_PROFILES_PATH"] == str(
        tmp_path / "local" / "AIGradingSystem" / "config" / "api_profiles.json"
    )
    assert environment["AI_GRADING_TAXONOMY_STATE_PATH"] == str(
        tmp_path / "local" / "AIGradingSystem" / "config" / "taxonomy_state_v2.json"
    )
    assert environment["AI_GRADING_OPS_STATE_DIR"] == str(
        tmp_path / "local" / "AIGradingSystem" / "ops"
    )
    assert environment["LOCALAPPDATA"] == str(tmp_path / "local")
    assert all(
        environment[key] == str(tmp_path / "t") for key in ("TEMP", "TMP", "TMPDIR")
    )
    assert environment["PYTHONUTF8"] == "1"
