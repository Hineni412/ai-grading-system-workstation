from __future__ import annotations
from backend.llm.execution import LLMExecutionGovernorRegistry
from types import SimpleNamespace
import pytest
from backend.llm.diagnostics import JsonlDiagnosticJournal
from backend.llm.gateway import LLMGateway

from backend.llm.policy import LLMRequestKind
import importlib
import subprocess
from pathlib import Path
from tools import check_tracked_user_data, run_test_suite


TEST_FORMAT = {"type": "json_schema", "name": "test_result", "strict": True,
               "schema": {"type": "object", "properties": {"ok": {"type": "boolean"}},
                          "required": ["ok"], "additionalProperties": False}}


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
        *,
        should_stop=None,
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
        output_text='{"ok":true}',
        usage=SimpleNamespace(
            input_tokens=7,
            output_tokens=3,
            input_tokens_details=SimpleNamespace(cached_tokens=5),
            output_tokens_details=SimpleNamespace(reasoning_tokens=2),
            total_tokens=10,
        )
    )


def _gateway(
    *,
    profile=None,
    sink: object | None = None,
    sleeper=lambda _seconds: None,
    reasoning_effort: str | None = None,
    diagnostic_sink: object | None = None,
) -> LLMGateway:
    clock = StepClock()

    def advance_time(seconds: float) -> None:
        sleeper(seconds)
        clock.value += seconds

    return LLMGateway(
        profile=profile,
        config_key="profile-a",
        pacers=RecordingPacer(),
        governors=LLMExecutionGovernorRegistry(clock=clock),
        usage_sink=sink or RecordingSink(),
        trace_sink=RecordingSink(),
        reasoning_effort=reasoning_effort,
        diagnostic_sink=diagnostic_sink,
        clock=clock,
        sleeper=advance_time,
    )


def test_rate_limit_retries_are_bounded_and_share_request_id():
    result = _response()
    operation = FakeCreate([StatusError(429), StatusError(429), result])
    sink = RecordingSink()
    gateway = _gateway(sink=sink, reasoning_effort="max")
    client = SimpleNamespace(responses=operation, base_url="https://api.openai.com/v1")

    actual = gateway.responses(
        request_kind=LLMRequestKind.GRADING,
        client=client,
        model="gpt-6.1-terra",
        kwargs={"input": "TEST-grading", "text": {"format": TEST_FORMAT}, "temperature": 0, "max_output_tokens": 32000},
        request_id="req-fixed",
    )

    assert actual is result
    assert len(operation.calls) == 3
    assert [
        {key: value for key, value in call.items() if key != "timeout"}
        for call in operation.calls
    ] == [{"model": "gpt-6.1-terra", "input": "TEST-grading", "reasoning": {"effort": "max"}, "max_output_tokens": 64000, "text": {"format": TEST_FORMAT}}] * 3
    assert {event.request_id for event in sink.events} == {"req-fixed"}
    assert [event.attempt for event in sink.events] == [1, 2, 3]
    assert [event.success for event in sink.events] == [False, False, True]
    assert all(event.protocol == "responses" for event in sink.events)
    assert (sink.events[-1].prompt_tokens, sink.events[-1].completion_tokens) == (7, 3)
    assert (sink.events[-1].cached_tokens, sink.events[-1].reasoning_tokens) == (5, 2)
    assert [event.error_category for event in sink.events[:2]] == ["rate_limit", "rate_limit"]
    assert gateway.governors.status(gateway.governor_scope)["physical_request_count"] == 3


def test_retry_budget_exhaustion_reraises_last_error():
    errors = [StatusError(503), StatusError(503), StatusError(503)]
    operation = FakeCreate(list(errors))
    sink = RecordingSink()
    gateway = _gateway(sink=sink)

    with pytest.raises(StatusError) as raised:
        gateway.responses(
            request_kind=LLMRequestKind.GRADING,
            client=SimpleNamespace(responses=operation),
            model="g",
            kwargs={"input": "TEST-grading", "text": {"format": TEST_FORMAT}},
        )

    assert raised.value is errors[-1]
    assert len(operation.calls) == 3
    assert [event.attempt for event in sink.events] == [1, 2, 3]

    for errors in ([TimeoutError()] * 3, [TimeoutError(), StatusError(503)], [StatusError(520)]):
        operation = FakeCreate(list(errors))
        gateway = _gateway()
        with pytest.raises(type(errors[-1])):
            gateway.responses(request_kind=LLMRequestKind.TAGGING, client=SimpleNamespace(responses=operation),
                              model="test", kwargs={"input": "TEST-exam", "text": {"format": TEST_FORMAT}},
                              allow_retry=False, retry_timeouts_twice=True)
        assert len(operation.calls) == len(errors)

    response = _response()
    for failures, expected in (([StatusError(520), TimeoutError(), response], 3),
                               ([StatusError(520)] * 3, 3), ([StatusError(401)], 1)):
        operation = FakeCreate(list(failures))
        recorded = []
        def run_exam():
            return _gateway().responses(
                request_kind=LLMRequestKind.TAGGING, client=SimpleNamespace(responses=operation),
                model="test", kwargs={"input": "TEST-exam", "text": {"format": TEST_FORMAT}},
                allow_retry=False, retry_timeouts_twice=True, retry_server_errors=True,
                _record_attempt=recorded.append)
        if failures[-1] is response:
            assert run_exam() is response
        else:
            with pytest.raises(StatusError) as failure:
                run_exam()
            assert failure.value is failures[-1]
        assert recorded == list(range(1, expected + 1))
        assert len(operation.calls) == expected

    operation = FakeCreate([TimeoutError(), TimeoutError(), response])
    attempts = []
    from backend.jobs.knowledge_link_job import _LinkAuthorizationExhausted, _send_link_request

    def link(request, *, check_limit, record_send, retry_timeouts_twice, **_):
        check_limit()
        def record(attempt):
            attempts.append(attempt)
            return record_send(attempt)
        return _gateway().responses(
            request_kind=LLMRequestKind.TAGGING, client=SimpleNamespace(responses=operation),
            model="test", kwargs={"input": request, "text": {"format": TEST_FORMAT}},
            allow_retry=False, retry_timeouts_twice=retry_timeouts_twice, _record_attempt=record)

    link.tracks_physical_sends = True
    context = SimpleNamespace(is_cancel_requested=lambda: False, job_id=1)
    summary = {"requests_sent": 0}
    assert _send_link_request(context, link, "TEST-exam", summary, limit=1, retry_timeouts_twice=True) is response
    with pytest.raises(_LinkAuthorizationExhausted):
        _send_link_request(context, link, "TEST-next", summary, limit=1, retry_timeouts_twice=True)
    assert attempts == [1, 2, 3]
    assert summary == {"requests_sent": 3, "timeout_retries": 2}
    initial = operation.calls[0]["timeout"]
    assert [call["timeout"] for call in operation.calls[1:]] == [min(2 * initial, 1200)] * 2


def test_allow_retry_false_makes_exactly_one_physical_request(tmp_path, monkeypatch):
    error = StatusError(429)
    operation = FakeCreate([error])
    sleeper_calls: list[float] = []
    journal = JsonlDiagnosticJournal(tmp_path / "TEST-reasoning.jsonl")
    gateway = _gateway(sleeper=sleeper_calls.append, reasoning_effort="max", diagnostic_sink=journal)
    client = SimpleNamespace(responses=operation, base_url="https://api.openai.com/v1")

    with pytest.raises(StatusError) as raised:
        gateway.responses(
            request_kind=LLMRequestKind.TAGGING,
            client=client,
            model="gpt-6.1-terra",
            kwargs={"input": "x", "text": {"format": TEST_FORMAT}, "reasoning": {"summary": "auto"}},
            allow_retry=False,
        )

    assert raised.value is error
    assert len(operation.calls) == 1
    assert operation.calls[0]["reasoning"] == {"summary": "auto", "effort": "max"}
    call_id = journal.list_calls()["items"][0]["call_id"]
    recorded_call = journal.get_call(call_id)
    assert recorded_call["reasoning_effort"] == "max"
    assert recorded_call["request"]["reasoning"] == operation.calls[0]["reasoning"]
    assert sleeper_calls == []
    assert gateway.governors.status(gateway.governor_scope)["physical_request_count"] == 1

    _verify_assistant_file_exchange(tmp_path, monkeypatch)
    _verify_assistant_image_maintenance(tmp_path)


def _verify_assistant_file_exchange(tmp_path, monkeypatch):
    import base64
    import json
    import sys
    import time
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    from backend.llm.errors import LLMRequestDeferred
    from backend.llm.external_assistant import ASSISTANT_BASE_URL, AssistantTaskError, AssistantTasks
    from backend.llm.structured_output import LLMResponseFormatError
    from path_manager import get_path_manager

    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
        monkeypatch.setenv(name, "http://127.0.0.1:1")
    monkeypatch.delenv("NO_PROXY", raising=False)
    monkeypatch.setattr("backend.llm.gateway.send_request", lambda *_: pytest.fail("Unexpected HTTP request"))

    assistant_data = tmp_path / "assistant-data"
    task_root = assistant_data / "assistant_tasks"
    monkeypatch.setattr(get_path_manager(), "_data_root", assistant_data)
    monkeypatch.setenv("AI_GRADING_WORKTREE_DATA_DIR", str(assistant_data))
    monkeypatch.setenv("AI_GRADING_API_PROFILES_PATH", str(tmp_path / "synthetic-profiles.json"))
    project = Path(__file__).resolve().parents[1]
    cli = [sys.executable, "-B", "tools/run_project_module.py", "tools.assistant_tasks"]
    if sys.platform == "win32" and (project / "runtime/python/python.exe").is_file():
        cli = ["cmd.exe", "/d", "/c", "助手工具.bat"]

    def command(*args):
        return subprocess.run([*cli, *args], cwd=project, capture_output=True, encoding="utf-8", timeout=15)

    def json_command(*args):
        outcome = command(*args)
        assert outcome.returncode == 0, outcome.stderr
        return json.loads(outcome.stdout)

    tasks = AssistantTasks(task_root)

    def pending_task():
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            if pending := tasks.pending():
                [task] = pending
                return task
            time.sleep(0.02)
        pytest.fail("Gateway did not publish the assistant task")

    image_bytes = b"TEST same synthetic image"
    image = {"type": "input_image", "image_url": "data:image/png;base64," + base64.b64encode(image_bytes).decode()}
    schema = {"type": "object", "properties": {
        "tags": {"type": "array", "items": {"type": "string"}},
        "details": {"type": "object", "properties": {"evidence": {"type": "string"}},
                    "required": ["evidence"], "additionalProperties": False},
    }, "required": ["tags", "details"], "additionalProperties": False}
    kwargs = {"input": [{"role": "user", "content": [{"type": "input_text", "text": "TEST 动态题干"}, image, image]}],
              "instructions": "TEST 系统提示", "text": {"format": {**TEST_FORMAT, "schema": schema}}}
    transport = llm_transport__transport()
    client = transport.create_openai_client("", ASSISTANT_BASE_URL,
                                            client_factory=lambda **_: pytest.fail("Created an SDK client for file exchange"))
    request_args = dict(request_kind=LLMRequestKind.TAGGING, client=client, model="external-assistant",
                        kwargs=kwargs, request_id="TEST-one-logical-request", retry_timeouts_twice=True)
    sink = RecordingSink()
    outcomes = [
        {"tags": ["TEST-知识点"], "details": {"evidence": "TEST 证据"}},
        {"tags": [], "details": {"evidence": "TEST 另一份证据"}},
    ]
    filenames = [tmp_path / f"answer-{index}.json" for index in range(len(outcomes))]
    for filename, outcome in zip(filenames, outcomes):
        filename.write_text(json.dumps(outcome, ensure_ascii=False), encoding="utf-8")

    with ThreadPoolExecutor(max_workers=3) as pool:
        future = pool.submit(_gateway(profile={"request_timeout_seconds": 30}, sink=sink).responses, **request_args)
        task_id = pending_task()["id"]
        [listed] = json_command("pending")["tasks"]
        assert listed["id"] == task_id
        shown = json_command("show", task_id)
        prompt_file = Path(shown["prompt_file"])
        prompt = json.loads(prompt_file.read_bytes())
        assert shown["status"] == "pending"
        assert prompt["text"] == kwargs["text"] and prompt["instructions"] == kwargs["instructions"]
        text, first, second = prompt["input"][0]["content"]
        assert text["text"] == "TEST 动态题干" and first == second
        image_path = (prompt_file.parent / first["image_url"]["local_image"]).resolve(strict=True)
        assert image_path.read_bytes() == image_bytes
        assert list((task_root / "image_assets").iterdir()) == [image_path]
        replies = [pool.submit(command, "reply", task_id, "--file", str(path), "--model", f"TEST-model-{index}")
                   for index, path in enumerate(filenames)]
        receipts = [reply.result(timeout=15) for reply in replies]
        [winner] = [index for index, receipt in enumerate(receipts) if receipt.returncode == 0]
        assert "已有不同返回" in receipts[1 - winner].stderr
        response = future.result(timeout=5)
        assert response.model == f"TEST-model-{winner}" and response.usage is None
        assert json.loads(response.output_text) == outcomes[winner]
        assert sink.events[0].actual_model_used == response.model and sink.events[0].usage_reported is False
        repeated = json_command("reply", task_id, "--file", str(filenames[winner]), "--model", response.model)
        assert repeated == {"id": task_id, "status": "completed", "already_received": True}
        assert tasks.read(task_id)["result"] == outcomes[winner]

        legacy = {**request_args, "client": SimpleNamespace(base_url="http://localhost:8036/assistant/v1/")}
        assert json.loads(_gateway().responses(**legacy).output_text) == outcomes[winner]
        with pytest.raises(AssistantTaskError, match="输入发生变化"):
            _gateway().responses(**{**legacy, "kwargs": {**kwargs, "input": "changed"}})
        assert len(list(task_root.glob("*/state.json"))) == 1

        cancel = Event()
        future = pool.submit(_gateway().responses, **{**request_args, "request_id": "TEST-cancel"},
                             should_stop=cancel.is_set)
        stopped_id = pending_task()["id"]
        cancel.set()
        with pytest.raises(LLMRequestDeferred, match="已停止等待"):
            future.result(timeout=3)
        assert tasks.read(stopped_id)["status"] == "cancelled"
        assert command("reply", stopped_id, "--file", str(filenames[0]), "--model", "TEST-model").returncode == 1

        future = pool.submit(_gateway().responses, **{**request_args, "request_id": "TEST-invalid-schema"})
        invalid_id = pending_task()["id"]
        tasks.reply(invalid_id, {"tags": ["缺少详情"]}, "TEST-invalid-model")
        with pytest.raises(LLMResponseFormatError):
            future.result(timeout=3)

    before = set(task_root.glob("*/state.json"))
    with pytest.raises(TimeoutError, match="等待外部助手超时"):
        _gateway(sink=sink).responses(**{**request_args, "request_id": "TEST-timeout"}, timeout_override_seconds=1)
    [expired] = set(task_root.glob("*/state.json")) - before
    assert tasks.read(expired.parent.name)["status"] == "expired"
    with pytest.raises(AssistantTaskError, match="已结束或过期"):
        tasks.reply(expired.parent.name, outcomes[0], "TEST-model")
    assert [event.attempt for event in sink.events] == [1, 1]
    assert sink.events[-1].error_category == "timeout"
    assert json_command("pending") == {"tasks": []}


def _verify_assistant_image_maintenance(tmp_path):
    import base64
    import hashlib
    import json
    from io import BytesIO
    from random import Random

    from PIL import Image
    from backend.llm.external_assistant import AssistantTaskError, AssistantTasks, _CHUNK_CHARS
    from tools.assistant_image_maintenance import maintain_assistant_images

    data_root = tmp_path / "legacy-assistant-data"
    tasks = AssistantTasks(data_root / "assistant_tasks")
    buffer = BytesIO()
    with Image.frombytes("RGB", (192, 160), Random(12).randbytes(192 * 160 * 3)) as image:
        image.save(buffer, format="PNG")
    image_bytes = buffer.getvalue()
    prompt = {
        "model": "TEST-模型",
        "input": "data:image/png;base64," + base64.b64encode(image_bytes).decode("ascii"),
        "metadata": {"notes": [None, False, -0.0, '多行\n"批语"']},
    }
    legacy_hash = hashlib.sha256(
        b"responses" + json.dumps(prompt, sort_keys=True, ensure_ascii=False, allow_nan=False).encode("utf-8")
    ).hexdigest()
    shared = []
    legacy_tasks = []
    for request_id in ("TEST-image-a", "TEST-image-b"):
        image_task = tasks.prepare("responses", prompt, request_id)
        state = tasks.read(image_task)
        assert state["input_fingerprint"] == legacy_hash
        assert tasks.prepare("responses", dict(reversed(list(prompt.items()))), request_id) == image_task
        prompt_path = Path(state["prompt_file"])
        reference = json.loads(prompt_path.read_bytes())["input"]["local_image"]
        shared.append((prompt_path.parent / reference).resolve(strict=True))
        legacy_tasks.append((request_id, image_task, prompt_path))
    assert shared[0] == shared[1] and shared[0].read_bytes() == image_bytes
    invalid = {**prompt, "input": prompt["input"][:-1] + "!"}
    with pytest.raises(AssistantTaskError, match="图片数据无效"):
        tasks.prepare("responses", invalid, "TEST-invalid-image")
    assert list(shared[0].parent.iterdir()) == [shared[0]]

    boundary_bytes = b"test" * (_CHUNK_CHARS * 3 // 16)
    encoded = base64.b64encode(boundary_bytes).decode("ascii")
    padded = encoded + "===="
    # Only redundant padding after complete quartets is compatible. Invalid
    # tails must not publish even the first chunk or leave a pending task.
    for malformed in (padded + "AAAA", encoded + "YQ===", encoded[:-1] + "!===="):
        with pytest.raises(AssistantTaskError, match="图片数据无效"):
            tasks.prepare("responses", {"input": "data:image/png;base64," + malformed}, "TEST-padded-image")
    assert list(shared[0].parent.iterdir()) == [shared[0]]
    padded_task = tasks.prepare("responses", {"input": "data:image/png;base64," + padded}, "TEST-padded-image")
    saved_prompt = Path(tasks.read(padded_task)["prompt_file"])
    saved_image = json.loads(saved_prompt.read_bytes())["input"]["local_image"]
    assert (saved_prompt.parent / saved_image).resolve(strict=True).read_bytes() == boundary_bytes

    legacy_prompt = json.dumps({**prompt, "input": {"local_image": "page.png"}}, ensure_ascii=False).encode()
    legacy_states = {}
    for _, image_task, prompt_path in legacy_tasks:
        tasks.reply(image_task, {"tags": ["TEST-知识点"]}, "TEST-model")
        prompt_path.write_bytes(legacy_prompt)
        (prompt_path.parent / "page.png").write_bytes(image_bytes)
        legacy_states[image_task] = (prompt_path.parent / "state.json").read_bytes()
    shared[0].unlink()
    backup = {"apply": True, "backup_name": "TEST-assistant.zip"}
    assert maintain_assistant_images(data_root)["image_bytes_saved"] == len(image_bytes)
    assert maintain_assistant_images(data_root, **backup)["image_bytes_saved"] == len(image_bytes)
    assert maintain_assistant_images(data_root, **backup)["image_bytes_saved"] == 0
    for request_id, image_task, prompt_path in legacy_tasks:
        assert not (prompt_path.parent / "page.png").exists()
        reference = json.loads(prompt_path.read_bytes())["input"]["local_image"]
        assert (prompt_path.parent / reference).resolve(strict=True).read_bytes() == image_bytes
        assert tasks.prepare("responses", prompt, request_id) == image_task
        assert (prompt_path.parent / "state.json").read_bytes() == legacy_states[image_task]
    assert maintain_assistant_images(data_root, restore=True, **backup)["status"] == "restored"
    for _, _, prompt_path in legacy_tasks:
        assert prompt_path.read_bytes() == legacy_prompt
        assert (prompt_path.parent / "page.png").read_bytes() == image_bytes


def llm_transport__transport():
    return importlib.import_module("backend.llm.transport")


def _verify_loopback_model_transport(monkeypatch):
    import json
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from threading import Thread

    from openai import APIConnectionError

    requests = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            requests.append(self.path)
            self.rfile.read(int(self.headers["Content-Length"]))
            body = json.dumps({
                "id": "TEST-loopback", "object": "response", "created_at": 0, "model": "TEST-model",
                "status": "completed", "output": [{"id": "TEST-message", "role": "assistant", "type": "message",
                                                   "status": "completed", "content": [
                                                       {"type": "output_text", "text": '{"ok":true}', "annotations": []},
                                                   ]}],
            }).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_CONNECT(self):
            requests.append(self.path)
            self.send_error(502, "TEST HTTPS proxy")

        def log_message(self, *_args):
            pass

    transport = llm_transport__transport()
    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        proxy = f"http://127.0.0.1:{server.server_port}"
        monkeypatch.setenv("HTTP_PROXY", proxy)
        monkeypatch.setenv("HTTPS_PROXY", proxy)
        monkeypatch.delenv("NO_PROXY", raising=False)
        server_thread = Thread(target=server.serve_forever, daemon=True)
        server_thread.start()
        try:
            for base_url in (proxy, f"http://localhost:{server.server_port}", "http://model.example.invalid"):
                with transport.create_openai_client("TEST synthetic", base_url) as client:
                    assert client.responses.create(model="TEST-model", input="TEST", timeout=3).output_text == '{"ok":true}'
            monkeypatch.setenv("OPENAI_BASE_URL", f"http://localhost:{server.server_port}/v1")
            with transport.create_openai_client("TEST synthetic", "") as client:
                assert client.responses.create(model="TEST-model", input="TEST", timeout=3).output_text == '{"ok":true}'
            with transport.create_openai_client("TEST synthetic", "https://model.example.invalid") as client:
                with pytest.raises(APIConnectionError):
                    client.responses.create(model="TEST-model", input="TEST", timeout=3)
        finally:
            server.shutdown()
            server_thread.join(timeout=3)
    assert requests == ["/v1/responses", "/v1/responses", "http://model.example.invalid/v1/responses",
                        "/v1/responses", "model.example.invalid:443"]


def test_sdk_client_disables_sdk_retries_and_uses_a_bounded_default_timeout(monkeypatch, tmp_path) -> None:
    import json

    import httpx
    from openai import NotFoundError, OpenAI
    from backend.llm import llm_client
    from backend.llm.usage import NullUsageSink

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
    _verify_loopback_model_transport(monkeypatch)

    requests = []

    def respond(request):
        requests.append((request.method, str(request.url), json.loads(request.content)))
        if request.url.path.endswith(":generateContent"):
            assert request.headers["x-goog-api-key"] == "synthetic-relay"
            assert "authorization" not in request.headers
            return httpx.Response(200, json={"candidates": [{"finishReason": "STOP", "content": {"parts": [
                {"text": '{"ok":true,"extra":1}'},
            ]}}]}, headers={"x-request-id": "TEST-relay-receipt"})
        if request.url.path.endswith("/chat/completions"):
            return httpx.Response(200, json={"choices": [
                {"finish_reason": "stop", "message": {"content": '{"ok":1}'}},
            ]})
        if len(requests) == 3:
            return httpx.Response(404, json={"error": {"message": "Responses endpoint unavailable"}})
        invalid = len(requests) == 4
        return httpx.Response(200, json={
            "status": "completed", "output": [{"type": "message", "role": "assistant", "content": [
                {"type": "output_text", "text": '{"ok":true,"extra":1}' if invalid else '{"ok":true}', "annotations": []},
            ]}],
        })

    journal = JsonlDiagnosticJournal(tmp_path / "TEST-compatible.jsonl")
    schema_format = {"type": "json_schema", "name": "test_result", "strict": True, "schema": {
        "type": "object", "properties": {"ok": {"type": "boolean"}},
        "required": ["ok"], "additionalProperties": False,
    }}
    with httpx.Client(transport=httpx.MockTransport(respond)) as http:
        def sdk_client(key, url, profile=None):
            return transport.create_openai_client(
                key, url, profile=profile, client_factory=lambda **kwargs: OpenAI(**kwargs, http_client=http),
            )

        monkeypatch.setattr(llm_client, "_create_openai_client", sdk_client)
        llm = llm_client.LLMClient(
            llm_client.LLMSettings(
                "synthetic", "https://compatible.example", "test-vision", "test-grading", "gpt-6.1-terra",
                config_base_url="https://compatible.example/proxy/v1", config_reasoning_effort="max",
            ),
            gateway_factory=lambda **kwargs: _gateway(
                diagnostic_sink=journal, reasoning_effort=kwargs["reasoning_effort"],
            ),
            usage_sink_factory=NullUsageSink,
        )
        assert llm.json_from_images_once(
            "TEST-template", [b"student"], system_prompt="TEST-system",
            static_image_blobs=[b"rubric"], dynamic_prompt="TEST-instance", response_format=schema_format,
        ) == {"ok": True}
        assert llm.json_from_text("TEST-config", extra_kwargs={"max_output_tokens": 32123},
                                  response_format=schema_format) == {"ok": True}
        with pytest.raises(NotFoundError):
            llm.json_from_text_once("TEST-unavailable", response_format=schema_format)
        with pytest.raises(ValueError, match="请求未发送"):
            llm.json_from_text_once("TEST-missing-schema")
        receipts = []
        with pytest.raises(llm_client.LLMResponseFormatError, match="严格 JSON"):
            llm.json_from_text_once("TEST-invalid", response_format=schema_format, on_response=receipts.append)
        assert [r.output_text for r in receipts] == ['{"ok":true,"extra":1}']

        def native_client(provider, model, url):
            return llm_client.LLMClient(
                llm_client.LLMSettings("synthetic-relay", url, model, model, model,
                                       policy_profile={"provider_id": provider}, config_reasoning_effort="high"),
                gateway_factory=lambda **kwargs: _gateway(profile=kwargs["profile"], diagnostic_sink=journal,
                                                           reasoning_effort=kwargs["reasoning_effort"]),
                usage_sink_factory=NullUsageSink,
            )

        relay = native_client("gemini", "gemini-3.8-flash", "https://relay.example/native/v1beta")
        relay_receipts = []
        with pytest.raises(llm_client.LLMResponseFormatError, match="严格 JSON"):
            relay.json_from_text_once("TEST-native", response_format=schema_format, on_response=relay_receipts.append)
        assert [r._request_id for r in relay_receipts] == ["TEST-relay-receipt"]
        qwen = native_client("qwen", "qwen4-max", "https://relay.example/qwen/v1")
        with pytest.raises(ValueError, match="带图请求未发送"):
            qwen.json_from_images_once("TEST-image", [b"sample"], response_format=schema_format)
        retired = native_client("qianfan", "TEST-old-model", "https://relay.example/retired/v2")
        with pytest.raises(ValueError, match="服务商预置已移除.*请求未发送"):
            retired.json_from_text_once("TEST-retired", response_format=schema_format)
        glm = native_client("zhipu", "glm-5.4", "https://relay.example/glm/v4")
        with pytest.raises(llm_client.LLMResponseFormatError, match="严格 JSON"):
            glm.json_from_images_once("TEST-image", [b"sample"], response_format=schema_format)

    assert [(method, url) for method, url, _ in requests] == [
        ("POST", "https://compatible.example/v1/responses"),
        ("POST", "https://compatible.example/proxy/v1/responses"),
        ("POST", "https://compatible.example/proxy/v1/responses"),
        ("POST", "https://compatible.example/proxy/v1/responses"),
        ("POST", "https://relay.example/native/v1beta/models/gemini-3.8-flash:generateContent"),
        ("POST", "https://relay.example/glm/v4/chat/completions"),
    ]
    image_input = requests[0][2]["input"]
    assert [message["role"] for message in image_input] == ["system", "user"]
    assert image_input[1]["content"] == [
        {"type": "input_text", "text": "TEST-template"},
        {"type": "input_image", "image_url": "data:image/jpeg;base64,cnVicmlj"},
        {"type": "input_text", "text": "TEST-instance"},
        {"type": "input_image", "image_url": "data:image/jpeg;base64,c3R1ZGVudA=="},
    ]
    responses_requests = requests[:4]
    assert all(body["text"] == {"format": schema_format} for _, _, body in responses_requests)
    assert [body["max_output_tokens"] for _, _, body in responses_requests] == [64000] * 4
    assert all("reasoning" not in payload and payload["store"] is False for _, _, payload in responses_requests)
    config = requests[4][2]["generationConfig"]
    assert config == {"responseMimeType": "application/json", "responseJsonSchema": schema_format["schema"],
                      "maxOutputTokens": 64000, "thinkingConfig": {"thinkingLevel": "HIGH"}}
    recorded = [row["request"] for row in map(json.loads, journal.path.read_text(
        encoding="utf-8").splitlines()) if row["event"] == "request"]
    assert [body["max_output_tokens"] for body in recorded[:4]] == [64000] * 4
    assert len(recorded) == 6 and recorded[4]["generationConfig"] == config
    glm_body = requests[5][2]
    assert "response_format" not in glm_body
    assert json.loads(glm_body["messages"][0]["content"].splitlines()[-1]) == schema_format["schema"]


def test_repository_check_rejects_private_files_outside_user_data(monkeypatch, capsys):
    blocked = [
        'user_data/databases/grading_system.db', 'question_bank/QUESTION_BANK.DB',
        'config/api_profiles.json.bak', 'config/.env.production', 'keys/client.pem',
        'question_bank/question_bank.db-wal', 'temporary/export.sqlite3.bak',
        'backups/private.zip', 'output/TEST-report.html', 'runtime/python/python.exe',
        'frontend/dist/index.html', 'scratch/private\nexam.json',
        '.audit/TEST-transcript.jsonl', '.ryugi/TEST-note.md', '.tmp/TEST-return.json',
        'analysis_outputs/TEST-answer.json', 'retag_run/TEST-labels.json',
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

    environment = run_test_suite.isolated_environment(tmp_path)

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
