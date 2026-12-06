"""Bounded checks against the real gateway and local storage operations."""
from __future__ import annotations

import json
import os
from itertools import product
from types import SimpleNamespace
from unittest.mock import patch

from fastapi import HTTPException

from backend.llm.diagnostics import NullDiagnosticSink
from backend.llm.execution import LLMExecutionGovernorRegistry, execution_snapshot_from_profile
from backend.llm.external_assistant import AssistantTasks
from backend.llm.json_repair import parse_json_object_locally
from backend.llm.policy import LLMRequestKind
from question_bank.services.assembly_workspace_service import AssemblyDraftConflict, AssemblyWorkspaceService
from tests.test_llm_gateway import FakeCreate, RecordingSink, StatusError, TEST_FORMAT, _gateway, _response
from tools.ensure_frontend import frontend_inputs, validate_prepared_application
from update_tools.application_build import ApplicationBuildError, BUILD_MANIFEST, write_build_manifest


def check_model_and_build(root) -> None:
    verify_gateway_budget()
    verify_gateway_stop()
    verify_permit_accounting()
    verify_existing_assistant_reply(root)
    verify_shared_basket(root)
    verify_json_passthrough()
    replay_frontend_source_change(root)


def verify_gateway_budget() -> None:
    # At most six sends, with successful, retryable and terminal replies.
    # The timeout-only and transient-server exam policies classify the
    # same failure differently, so check them separately.
    modes = [(True, False, False, retry) for retry in range(6)]
    modes += [(False, False, False, 0), (False, True, False, 2), (False, True, True, 2)]
    count = 0
    for general, timeout_twice, transient, limit in modes:
        alphabet = ("success", "timeout", "fatal")
        if timeout_twice:
            alphabet += ("http520",)
        for sequence in product(alphabet, repeat=limit + 1):
            replies = {"success": _response(), "timeout": TimeoutError(),
                       "fatal": StatusError(401), "http520": StatusError(520)}
            expected = next(
                (i for i, event in enumerate(sequence, 1)
                 if event not in ({"timeout", "http520"} if transient else {"timeout"})),
                limit + 1,
            )
            operation = FakeCreate([replies[event] for event in sequence])
            sink = RecordingSink()
            gateway = _gateway(sink=sink, diagnostic_sink=NullDiagnosticSink(),
                               profile={"llm_tagging_max_retries": limit})
            try:
                returned = gateway.responses(
                    request_kind=LLMRequestKind.TAGGING, client=SimpleNamespace(responses=operation),
                    model="synthetic", kwargs={"input": "Synthetic", "text": {"format": TEST_FORMAT}},
                    request_id="synthetic-logical-request", allow_retry=general,
                    retry_timeouts_twice=timeout_twice, retry_server_errors=transient,
                )
            except (StatusError, TimeoutError):
                assert sequence[expected - 1] != "success"
            else:
                assert returned is replies["success"] and sequence[expected - 1] == "success"
            assert len(operation.calls) == expected
            assert [event.attempt for event in sink.events] == list(range(1, expected + 1))
            assert {event.request_id for event in sink.events} == {"synthetic-logical-request"}
            assert gateway.governors.status(gateway.governor_scope)["physical_request_count"] == expected
            count += 1
    print(f"O03 FINITE: {count} reply sequences preserve physical send limits and request identity")


def verify_gateway_stop() -> None:
    from backend.llm.execution import LLMRequestDeferred

    for stop_boundary in ("before_recording", "after_recording", "receipt_error"):
        state = {"stop": stop_boundary == "before_recording", "attempts": 0}

        def record(_number):
            if stop_boundary == "receipt_error":
                raise OSError("Synthetic receipt failure")
            state.update(stop=True, attempts=1)

            def rollback():
                state["attempts"] -= 1

            return rollback

        gateway = _gateway(diagnostic_sink=NullDiagnosticSink())
        gateway.pacers = SimpleNamespace(acquire=lambda *_args, **_kwargs: None)
        operation = FakeCreate([])
        try:
            gateway.responses(
                request_kind=LLMRequestKind.TAGGING, client=SimpleNamespace(responses=operation),
                model="synthetic", kwargs={"input": "Synthetic", "text": {"format": TEST_FORMAT}},
                should_stop=lambda: state["stop"], _record_attempt=record,
            )
        except (LLMRequestDeferred, OSError):
            assert operation.calls == [] and state["attempts"] == 0
        else:
            raise AssertionError("The gateway continued after a pre-send stop or receipt failure")
        status = gateway.governors.status(gateway.governor_scope)
        assert (status["physical_request_count"], status["active"], status["queued"]) == (0, 0, 0)
    print("O03 TRANSPORT STUB: three pre-send paths send zero calls and release their permits")


def verify_permit_accounting() -> None:
    for actions in product(("mark_sent", "complete"), repeat=5):
        registry = LLMExecutionGovernorRegistry()
        permit = registry.acquire("synthetic", execution_snapshot_from_profile({}))
        for action in actions:
            getattr(permit, action)()
        state = registry.status("synthetic")
        assert state["active"] == int("complete" not in actions)
        assert state["physical_request_count"] == int(actions[0] == "mark_sent")
    print("O04 FINITE: 32 permit operation sequences")


def verify_existing_assistant_reply(root) -> None:
    tasks = AssistantTasks(root / "assistant")
    with patch("backend.llm.external_assistant.time.time", return_value=100):
        task = tasks.prepare("responses", {"model": "Synthetic"}, "SYN-existing")
        assert tasks.prepare("responses", {"model": "Synthetic"}, "SYN-existing") == task
        assert tasks.reply(task, {"answer": 1}, "Synthetic")["already_received"] is False
        expired = tasks.prepare("responses", {"model": "Synthetic"}, "SYN-expired")
    with patch("backend.llm.external_assistant.time.time", return_value=1000):
        assert tasks.reply(task, {"answer": 1}, "Synthetic")["already_received"] is True
        for key, data in ((task, {"answer": 2}), (expired, {"answer": 1})):
            try:
                tasks.reply(key, data, "Synthetic")
            except HTTPException as error:
                assert error.status_code == 409
            else:
                raise AssertionError("Ended task accepted a new result")
    assert tasks.read(task)["result"] == {"answer": 1}
    print("O05 FILE: duplicate reply reuses receipt, different and expired first replies fail")


def verify_shared_basket(root) -> None:
    basket = AssemblyWorkspaceService(root / "basket")
    initial = basket.load_draft()
    saved = basket.add_questions(expected_revision=initial.revision, question_ids=[101, 101, 102])
    assert list(saved.order_ids) == [101, 102]
    assert basket.add_questions(expected_revision=initial.revision, question_ids=[101]) == saved
    try:
        basket.add_questions(expected_revision=initial.revision, question_ids=[103])
    except AssemblyDraftConflict:
        pass
    else:
        raise AssertionError("Stale operation overwrote the shared basket")
    assert not basket.clear_if_revision(initial.revision)
    assert basket.load_draft() == saved
    print("T01 FILE: stale additions and clearing leave the basket unchanged")


def verify_json_passthrough() -> None:
    strings = ('', '":{', r'\right [x]', 'line\nbreak', '\\', 'Synthetic text', '数学')
    for key, value in product(strings, repeat=2):
        payload = {key: {"value": [value, "}", ']']}}
        parsed = parse_json_object_locally(json.dumps(payload, ensure_ascii=False))
        assert parsed.payload == payload and not parsed.report.repaired
    print(f"P01 FINITE: {len(strings) ** 2} valid JSON string pairs are unchanged")


def replay_frontend_source_change(root) -> None:
    project = root / "simulated-project"
    frontend = project / "frontend"
    dist = frontend / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("Synthetic A", encoding="utf-8")
    (dist / "assets" / "synthetic.js").write_text("first", encoding="utf-8")
    (project / "VERSION").write_text("1.0", encoding="ascii")
    for name in ("path_manager.py", "backend/api/launcher.py", "tools/run_project_module.py", "运行.bat"):
        path = project / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("synthetic", encoding="utf-8")
    source = frontend / "index.html"
    source.write_bytes(b"Synthetic A")
    manifest_path = project / BUILD_MANIFEST
    write_build_manifest(project, dist, manifest_path, frontend_inputs=frontend_inputs(project))
    validate_prepared_application(project)
    stamps = source.stat()
    source.write_bytes(b"Synthetic B")
    os.utime(source, ns=(stamps.st_atime_ns, stamps.st_mtime_ns))
    assert (source.stat().st_size, source.stat().st_mtime_ns) == (stamps.st_size, stamps.st_mtime_ns)
    assert source.read_bytes() != (dist / "index.html").read_bytes()
    try:
        validate_prepared_application(project)
    except ApplicationBuildError as error:
        assert "前端源码或依赖发生变化" in str(error)
    else:
        raise AssertionError("Stale frontend output passed after a same-size, same-mtime source edit")
    (dist / "index.html").write_bytes(source.read_bytes())
    manifest = write_build_manifest(project, dist, manifest_path, frontend_inputs=frontend_inputs(project))
    validate_prepared_application(project)
    manifest["frontend_inputs"] = {
        "frontend/index.html": {"size": stamps.st_size, "mtime_ns": stamps.st_mtime_ns},
    }
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    try:
        validate_prepared_application(project)
    except ApplicationBuildError as error:
        assert "前端源码或依赖发生变化" in str(error)
    else:
        raise AssertionError("Legacy metadata-only source manifest still passed")
    write_build_manifest(project, dist, manifest_path)
    validate_prepared_application(project)
    print("O13 FIXED: equal-size and equal-mtime edits fail source validation; fresh and portable builds pass")
