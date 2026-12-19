"""Prepare external grading tasks and operate the existing assistant channel."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
import urllib.error
import urllib.parse
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.files.data_transfer_service import ensure_controlled_path
from backend.llm.external_assistant import ASSISTANT_BASE_URL, AssistantTasks, assistant_task_root, is_assistant_url
from backend.llm.policy import REQUEST_TIMEOUT_MAX
from backend.local_http import is_loopback_url, open_local_url
from question_bank.atomic_files import write_json_atomic

PROFILE_NAME = "本机外部助手"
ASSISTANT_MODEL = "external-assistant"
ASSISTANT_BINDINGS = {
    "general": {"profile_name": PROFILE_NAME, "model": ASSISTANT_MODEL, "reasoning_effort": None},
    "question_generation": {"profile_name": None, "model": "", "reasoning_effort": None},
}


def api(url: str, *, method: str = "GET", data=None, timeout: int = 10):
    payload = json.dumps(data, ensure_ascii=False, allow_nan=False).encode("utf-8") if data is not None else None
    request = urllib.request.Request(url, data=payload, method=method,
                                     headers={"Content-Type": "application/json"})
    try:
        with open_local_url(request, timeout=timeout) as response:
            return json.load(response)
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f"本机接口拒绝操作：{exc.code} {exc.read().decode('utf-8')}") from exc


def _check_app_data(app_url: str, data_root: Path) -> None:
    health = api(app_url + "/api/healthz")
    if not health.get("data_root") or Path(health["data_root"]).resolve() != data_root.resolve():
        raise RuntimeError("正在运行的程序没有使用此文件夹的数据，请先核对窗口和启动位置")


def _routing(state: dict) -> dict:
    return {
        "active_profile_name": state.get("active_profile_name"),
        "task_bindings": {task: {"reasoning_effort": None, **binding}
                          for task, binding in state["task_bindings"].items()},
    }


def configure(app_url: str, state_root: Path, *, restore: bool = False) -> dict:
    """Only profile names and routing are recorded; real keys stay in the app."""
    _check_app_data(app_url, state_root.parent)
    profile_path = "/api/model-profiles"
    state = api(app_url + profile_path)
    if api(app_url + "/api/jobs?status=queued&status=running&page_size=1").get("total", 0):
        raise RuntimeError("仍有正在执行或等待中的业务任务，未切换模型通道")
    saved = state_root / "routing_before.json"
    ensure_controlled_path(saved, state_root)
    current = _routing(state)
    before = _routing(json.loads(saved.read_text(encoding="utf-8"))) if saved.is_file() else None
    if before and "general" not in before["task_bindings"]:
        old = before["task_bindings"]
        if not old.get("grading") or old["grading"] != old.get("content_generation"):
            raise RuntimeError("旧通道记录中两个模型不同，请在设置页确认通用模型")
        before["task_bindings"] = {"general": old["grading"], "question_generation": ASSISTANT_BINDINGS["question_generation"]}
    if state["profiles"] and not current["task_bindings"]["general"].get("profile_name"):
        raise RuntimeError("请先在设置页确认通用模型")
    bindings = {**ASSISTANT_BINDINGS, "question_generation": (before or current)["task_bindings"]["question_generation"]}
    expected = {"active_profile_name": PROFILE_NAME, "task_bindings": bindings}
    existing = next((profile for profile in state["profiles"] if profile["name"] == PROFILE_NAME), None)
    if existing:
        base_url = existing["base_url"]
        if not (is_assistant_url(base_url) and is_assistant_url(existing["config_base_url"] or base_url)):
            raise RuntimeError("已有同名配置指向其他服务，未覆盖；请先在设置页核对这条配置")
    bindings_url = app_url + profile_path + "/routing/task-bindings"
    if restore:
        if before is None:
            raise RuntimeError("没有本次助手操作前的通道记录")
        if current not in (expected, before):
            raise RuntimeError("模型通道已被修改，请在设置页选择要使用的配置；未覆盖当前选择")
        original_name = before["active_profile_name"]
        if current != before and original_name is not None:
            if not any(profile["name"] == original_name for profile in state["profiles"]):
                raise RuntimeError("原模型配置已移除，请在设置页选择要使用的配置")
            state = api(bindings_url, method="PUT", data=before["task_bindings"])
            if original_name != PROFILE_NAME:
                name = urllib.parse.quote(original_name, safe="")
                state = api(app_url + profile_path + "/" + name + "/activate", method="POST")
        saved.unlink(missing_ok=True)
        return state

    if before is not None and current == expected:
        return state
    if before is not None and current != before:
        raise RuntimeError("模型通道已被修改，请先在设置页核对当前选择")
    if before is None:
        write_json_atomic(saved, current)
    profile_url = app_url + profile_path + "/" + urllib.parse.quote(PROFILE_NAME, safe="")
    if existing is None:
        api(profile_url, method="PUT", data={
            "create_only": True, "base_url": ASSISTANT_BASE_URL, "config_base_url": ASSISTANT_BASE_URL,
            "api_key": "local-assistant-no-api-key", "config_api_key": "local-assistant-no-api-key",
            "ocr_model": ASSISTANT_MODEL, "grading_model": ASSISTANT_MODEL,
            "config_model": ASSISTANT_MODEL, "class_teacher_model": ASSISTANT_MODEL,
            "request_speed_mode": "custom", "max_concurrent_requests": 1,
            "requests_per_minute": 60, "max_auto_retries": 0,
            "request_timeout_seconds": min(600, int(REQUEST_TIMEOUT_MAX)),
        })
    if current["active_profile_name"] != PROFILE_NAME:
        api(profile_url + "/activate", method="POST")
    return api(bindings_url, method="PUT", data=bindings)


def _grade_command(app_url, args):
    base = f"{app_url}/api/sessions/{args.session_id}/grading"

    def post(path, body):
        return api(base + path, method="POST", timeout=60, data=body)

    if args.command == "grade-start":
        plan = post("/plan", {"grading_mode": "ai"})
        if plan["blockers"]:
            raise RuntimeError(plan["blockers"][0]["message"])
        job = post("/run", {
            "executor": "external_agent", "expected_batch_id": plan["scan_batch_id"],
            "upload_revision": plan["upload_revision"], "decision_revision": plan["decision_revision"],
            "confirm_pending_issues": args.confirm_skipped,
        })
        return {"job_id": job["id"], "status": job["status"], "requests": plan["requests"]}
    result = api(base + "/agent-status")
    run = result["run"]
    if args.command == "grade-status":
        if run and run["executor"] == "external_agent" and run["state"] == "paused":
            result["batch"] = post(f"/runs/{run['run_id']}/agent/batch", {"limit": 0, "worker": args.worker})
        return result
    if not run or run.get("executor") != "external_agent" or run["run_id"] != args.run_id:
        raise RuntimeError("本场当前任务编号或执行方式不符，未提交。")
    route = f"/runs/{args.run_id}"
    if args.command == "grade-batch":
        return post(route + "/agent/batch", {"limit": args.limit, "worker": args.worker})
    if args.command == "grade-reply":
        from uuid import UUID
        return post(route + f"/agent/{UUID(args.task_id)}/reply", {
            "worker": args.worker, "model": args.model, "result_json": args.file.read_text(encoding="utf-8-sig"),
        })
    action = {"grade-resume": "resume", "grade-retry": "retry-failed",
              "grade-supplement": "supplement-new-matches"}[args.command]
    job = post(route + "/" + action, {})
    return {"job_id": job["id"], "status": job["status"]}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="外部助手任务：本地文件接题、扫描批改和模型通道管理。")
    parser.add_argument("--app-url", default="http://127.0.0.1:8035")
    commands = parser.add_subparsers(dest="command")
    commands.add_parser("pending", help="列出待回填的本地任务")
    commands.add_parser("configure", help="启用本机外部助手模型通道")
    commands.add_parser("restore", help="恢复启用助手前的模型通道")
    for name, help_text in (
        ("grade-start", "按已预检范围启动正式批改，仅本次交给外部 Agent"),
        ("grade-status", "查询本场批改进度和外部请求数量"),
        ("grade-batch", "领取一组正式模型请求"),
        ("grade-reply", "交回一个模型请求结果，续批后由系统验收、入库"),
        ("grade-resume", "沿用原执行方式续批并保存已交回的结果"),
        ("grade-retry", "通过原批改流程重试失败项"),
        ("grade-supplement", "补批新匹配的答卷"),
    ):
        command = commands.add_parser(name, help=help_text)
        command.add_argument("session_id", type=int)
        if name not in {"grade-start", "grade-status"}:
            command.add_argument("run_id", type=int)
        if name == "grade-start":
            command.add_argument("--confirm-skipped", action="store_true")
        if name in {"grade-batch", "grade-reply", "grade-status"}:
            command.add_argument("--worker", default="default", help="并行领取时指定不同的执行者代号")
        if name == "grade-batch":
            command.add_argument("--limit", type=int, default=8)
        if name == "grade-reply":
            command.add_argument("task_id")
            command.add_argument("--file", required=True, type=Path)
            command.add_argument("--model", required=True)
    show = commands.add_parser("show", help="查看本地任务状态和提示文件位置")
    show.add_argument("task_id")
    reply = commands.add_parser("reply", help="将模型结果回填到本地任务")
    reply.add_argument("task_id")
    reply.add_argument("--file", required=True, type=Path, help="模型结果 JSON 文件")
    reply.add_argument("--model", required=True, help="实际使用的模型名称")
    args = parser.parse_args(argv)
    if not args.command:
        parser.print_help()
        return 0
    app_url = args.app_url.rstrip("/")
    state_root = assistant_task_root()
    if (args.command in {"configure", "restore"} or args.command.startswith("grade-")) and not is_loopback_url(app_url):
        parser.error("只连接本机阅卷系统")
    if args.command.startswith("grade-"):
        _check_app_data(app_url, state_root.parent)
        result = _grade_command(app_url, args)
    elif args.command in {"configure", "restore"}:
        result = _routing(configure(app_url, state_root, restore=args.command == "restore"))
    else:
        tasks = AssistantTasks(state_root)
        if args.command == "pending":
            result = {"tasks": tasks.pending()}
        elif args.command == "show":
            result = {key: value for key, value in tasks.read(args.task_id).items()
                      if key not in {"result", "input_fingerprint"}}
        else:
            result = tasks.reply(args.task_id, json.loads(args.file.read_text(encoding="utf-8-sig")), args.model)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, ValueError, RuntimeError) as exc:
        print(f"助手操作未完成：{exc}", file=sys.stderr)
        raise SystemExit(1)
