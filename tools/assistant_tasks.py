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

PROFILE_NAME = "本机外部助手"


def api(url: str, *, method: str = "GET", data=None, timeout: int = 10):
    payload = json.dumps(data, ensure_ascii=False, allow_nan=False).encode("utf-8") if data is not None else None
    request = urllib.request.Request(url, data=payload, method=method,
                                     headers={"Content-Type": "application/json"})
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(request, timeout=timeout) as response:
            return json.load(response)
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f"本机接口拒绝操作：{exc.code} {exc.read().decode('utf-8')}") from exc


def configure(app_url: str, broker_url: str, state_root: Path, *, restore: bool = False) -> dict:
    """Only profile names and routing are recorded; real keys stay in the app."""
    health = api(app_url + "/api/healthz")
    if not health.get("data_root") or Path(health["data_root"]).resolve() != state_root.parent.resolve():
        raise RuntimeError("正在运行的程序没有使用此文件夹的数据，请先核对窗口和启动位置")
    profile_path = "/api/model-profiles"
    state = api(app_url + profile_path)
    if api(app_url + "/api/jobs?status=queued&status=running&page_size=1").get("total", 0):
        raise RuntimeError("仍有正在执行或等待中的业务任务，未切换模型通道")
    saved = state_root / "routing_before.json"
    if restore:
        if not saved.is_file():
            raise RuntimeError("没有本次助手操作前的通道记录")
        before = json.loads(saved.read_text(encoding="utf-8"))
        # Never overwrite routing changed by a teacher after assistant setup.
        expected = {"profile_name": PROFILE_NAME, "model": "external-assistant"}
        if any(binding != expected for binding in state["task_bindings"].values()):
            raise RuntimeError("模型通道已被修改，请在设置页选择要使用的配置；未覆盖当前选择")
        if before.get("active_profile_name"):
            name = urllib.parse.quote(before["active_profile_name"], safe="")
            api(app_url + profile_path + "/" + name + "/activate", method="POST")
        result = api(app_url + profile_path + "/routing/task-bindings", method="PUT", data=before["task_bindings"])
        saved.unlink()
        return result
    health = api(broker_url + "/health")
    if health.get("service") != "ai-grading-external-assistant" or Path(health["task_root"]).resolve() != state_root.resolve():
        raise RuntimeError("外部助手通道不属于此文件夹，未更改模型配置")
    base = broker_url + "/assistant/v1"
    existing = next((profile for profile in state["profiles"] if profile["name"] == PROFILE_NAME), None)
    if existing and (existing["base_url"].rstrip("/") != base or existing["config_base_url"].rstrip("/") != base):
        raise RuntimeError("已有同名配置指向其他服务，未覆盖；请先在设置页核对这条配置")
    if not saved.exists():
        state_root.mkdir(parents=True, exist_ok=True)
        saved.write_text(json.dumps({"active_profile_name": state["active_profile_name"], "task_bindings": state["task_bindings"]}, ensure_ascii=False, indent=2), encoding="utf-8")
    from backend.llm.policy import REQUEST_TIMEOUT_MAX
    settings = {"base_url": base, "config_base_url": base,
                "api_key": "local-assistant-no-api-key", "config_api_key": "local-assistant-no-api-key",
                "ocr_model": "external-assistant", "grading_model": "external-assistant",
                "config_model": "external-assistant", "class_teacher_model": "external-assistant",
                "request_speed_mode": "custom", "max_concurrent_requests": 1,
                "requests_per_minute": 60, "max_auto_retries": 0,
                "request_timeout_seconds": min(600, int(REQUEST_TIMEOUT_MAX))}
    name = urllib.parse.quote(PROFILE_NAME, safe="")
    api(app_url + profile_path + "/" + name, method="PUT", data=settings)
    api(app_url + profile_path + "/" + name + "/activate", method="POST")
    binding = {"profile_name": PROFILE_NAME, "model": "external-assistant"}
    return api(app_url + profile_path + "/routing/task-bindings", method="PUT",
               data={"content_generation": binding, "grading": binding})


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="外部助手任务：领取扫描批改任务、验收入库和原通道管理。")
    parser.add_argument("--app-url", default="http://127.0.0.1:8035")
    parser.add_argument("--port", type=int, default=8036)
    commands = parser.add_subparsers(dest="command")
    commands.add_parser("serve")
    commands.add_parser("pending")
    commands.add_parser("configure")
    commands.add_parser("restore")
    prepare = commands.add_parser("grade-prepare", help="领取已预检的扫描答卷批改任务")
    prepare.add_argument("session_id", type=int, help="考试编号")
    prepare.add_argument("--limit", type=int, default=8, help="本次领取的答卷份数")
    prepare.add_argument("--confirm-skipped", action="store_true", help="已核对未匹配答卷，按预检范围跳过")
    submit = commands.add_parser("grade-submit", help="验收并写入一份完整答卷的评分结果")
    submit.add_argument("session_id", type=int, help="考试编号")
    submit.add_argument("task_id", help="领取时返回的任务编号")
    submit.add_argument("--file", required=True, type=Path, help="该份答卷的原始 JSON 结果")
    submit.add_argument("--model", required=True, help="实际使用的 Agent 模型名称")
    show = commands.add_parser("show")
    show.add_argument("task_id")
    reply = commands.add_parser("reply")
    reply.add_argument("task_id")
    reply.add_argument("--file", required=True, help="模型结果 JSON 文件")
    reply.add_argument("--model", required=True, help="实际使用的模型名称")
    args = parser.parse_args(argv)
    if not args.command:
        parser.print_help()
        return 0
    if not 1024 <= args.port <= 65535:
        parser.error("端口必须在 1024 到 65535 之间")
    url = f"http://127.0.0.1:{args.port}"
    if urllib.parse.urlparse(args.app_url).hostname not in {"127.0.0.1", "localhost"}:
        parser.error("只连接本机阅卷系统")
    from path_manager import get_path_manager
    state_root = get_path_manager().data_root / "assistant_tasks"
    if args.command in {"grade-prepare", "grade-submit"}:
        app_url = args.app_url.rstrip("/")
        health = api(app_url + "/api/healthz")
        if not health.get("data_root") or Path(health["data_root"]).resolve() != state_root.parent.resolve():
            raise RuntimeError("当前阅卷程序使用的数据目录与本工具不一致。")
        route = f"{app_url}/api/sessions/{args.session_id}/grading/assistant-task"
        if args.command == "grade-prepare":
            result = api(route, method="POST", timeout=60, data={
                "limit": args.limit, "confirm_pending_issues": args.confirm_skipped,
            })
        else:
            result = api(f"{route}/{urllib.parse.quote(args.task_id, safe='')}/submit", method="POST", data={
                "result_json": args.file.read_text(encoding="utf-8-sig"), "model": args.model,
            })
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    if args.command == "serve":
        from backend.llm.external_assistant import create_assistant_app
        import uvicorn
        # No model client, credentials, login, external connection or API forwarding.
        uvicorn.run(create_assistant_app(state_root), host="127.0.0.1", port=args.port, access_log=False)
        return 0
    if args.command in {"configure", "restore"}:
        result = configure(args.app_url.rstrip("/"), url, state_root, restore=args.command == "restore")
        print(json.dumps({"active_profile_name": result["active_profile_name"], "task_bindings": result["task_bindings"]}, ensure_ascii=False, indent=2))
        return 0
    if args.command == "pending":
        result = api(url + "/tasks")
    elif args.command == "show":
        result = api(url + "/tasks/" + args.task_id)
    else:
        result = api(url + "/tasks/" + args.task_id + "/reply", method="POST",
                     data={"result": json.loads(Path(args.file).read_text(encoding="utf-8")), "model": args.model})
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, ValueError, RuntimeError) as exc:
        print(f"助手操作未完成：{exc}", file=sys.stderr)
        raise SystemExit(1)
