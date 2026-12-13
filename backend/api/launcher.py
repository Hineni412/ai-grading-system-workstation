from __future__ import annotations

import os  # cap math-library thread pools before numpy loads; OpenBLAS buffers ~0.5 GiB

os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")

import argparse
import copy
import socket
import sys
import threading
import time
import webbrowser
from collections.abc import Callable, Iterable
from pathlib import Path
from subprocess import SubprocessError
from typing import Any

from backend.ops.lock import OpsLockBusy, OpsOperationLock
from backend.schema_migrations import (
    SchemaMigrationRequired,
    SchemaVersionError,
    ensure_application_schema,
)
from path_manager import get_path_manager
from tools.ensure_frontend import SourceChangedDuringBuild, ensure_frontend, validate_prepared_application
from update_tools.application_build import (
    PROGRAM_STATE_DIR,
    ApplicationBuildError,
    ProgramUpdatePending,
    require_no_pending_update,
)

LOOPBACK_HOST = "127.0.0.1"
PROJECT_ROOT = Path(__file__).resolve().parents[2]


def _port(value: str) -> int:
    port = int(value)
    if not 1024 <= port <= 65535:
        raise argparse.ArgumentTypeError("port must be between 1024 and 65535")
    return port


def open_browser_when_started(
    server: Any,
    url: str,
    *,
    browser_open: Callable[[str], bool] = webbrowser.open,
    sleep: Callable[[float], None] = time.sleep,
    monotonic: Callable[[], float] = time.monotonic,
    timeout_seconds: float = 30.0,
) -> bool:
    deadline = monotonic() + max(0.0, float(timeout_seconds))
    while not bool(getattr(server, "started", False)):
        if bool(getattr(server, "should_exit", False)) or monotonic() >= deadline:
            print(
                f"浏览器未自动打开，请在服务启动后手动访问 {url}",
                file=sys.stderr,
            )
            return False
        sleep(0.05)
    try:
        opened = bool(browser_open(url))
    except OSError:
        opened = False
    if not opened:
        print(f"浏览器未自动打开，请手动访问 {url}", file=sys.stderr)
    return opened


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="启动 AI 阅卷系统 Vue/FastAPI 入口")
    parser.add_argument("--host", choices=(LOOPBACK_HOST,), default=LOOPBACK_HOST)
    parser.add_argument("--port", type=_port, default=8000)
    parser.add_argument("--check-frontend", action="store_true")
    parser.add_argument(
        "--startup-checks",
        action="store_true",
        help="check the port, build the frontend if needed, and prepare storage before startup",
    )
    parser.add_argument("--no-browser", action="store_true")
    return parser


# 运行.bat 依退出码显示对应的处理方法。
EXIT_PORT_IN_USE = 11
EXIT_TAXONOMY_STORAGE = 12
EXIT_FRONTEND_DIST = 13
EXIT_OFFLINE_OPS = 14
EXIT_UPDATE_PENDING = 15
EXIT_SOURCE_CHANGED = 16


def _run_startup_checks(paths: Any) -> int | None:
    try:
        from backend.startup_storage_preflight import (
            TaxonomyStoragePreflightError,
            preflight_taxonomy_storage,
        )

        preflight_taxonomy_storage(paths.taxonomy_state_path)
    except TaxonomyStoragePreflightError as exc:
        print(
            "Taxonomy storage preflight failed; the service was not started.",
            file=sys.stderr,
        )
        print(f"Location: {exc.state_path}", file=sys.stderr)
        print(f"Reason: {exc.user_message}", file=sys.stderr)
        return EXIT_TAXONOMY_STORAGE
    # 受保护操作会替换数据库文件，必须在任何打开数据库的动作之前完成。
    try:
        from backend.ops.offline import apply_pending_operation

        if apply_pending_operation(paths=paths) != 0:
            return EXIT_OFFLINE_OPS
    except Exception:  # noqa: BLE001 - 任何失败都按受保护操作失败处理
        import traceback

        traceback.print_exc()
        return EXIT_OFFLINE_OPS
    return None


def _check_prepared_application(args: argparse.Namespace) -> int:
    try:
        if args.startup_checks and not args.check_frontend:
            require_no_pending_update(PROJECT_ROOT)
            with socket.socket() as client:
                client.settimeout(0.75)
                if client.connect_ex((args.host, args.port)) == 0:
                    return EXIT_PORT_IN_USE
            ensure_frontend(PROJECT_ROOT)
        else:
            validate_prepared_application(PROJECT_ROOT)
    except ProgramUpdatePending as exc:
        print(exc, file=sys.stderr)
        return EXIT_UPDATE_PENDING
    except SourceChangedDuringBuild as exc:
        # 由运行.bat 启动新进程，避免复用构建前已导入的后端模块。
        print(exc, file=sys.stderr)
        return EXIT_SOURCE_CHANGED
    except (ApplicationBuildError, OSError, SubprocessError) as exc:
        print(exc, file=sys.stderr)
        if (PROJECT_ROOT / "frontend" / "package.json").is_file():
            print("请按上方提示处理后，再双击 运行.bat。", file=sys.stderr)
        else:
            print("请使用同一次构建的完整工作机包或原更新包回退。", file=sys.stderr)
        return EXIT_FRONTEND_DIST
    return 0


def main(argv: Iterable[str] | None = None) -> int:
    args = _parser().parse_args(list(argv) if argv is not None else None)
    if args.check_frontend:
        code = _check_prepared_application(args)
        if code == 0:
            print("程序与前端成品配套检查通过。")
        return code
    try:
        with OpsOperationLock(PROJECT_ROOT / PROGRAM_STATE_DIR, timeout_seconds=0).acquire():
            code = _check_prepared_application(args)
            return code or _serve(args)
    except OpsLockBusy:
        print("系统、前端构建或更新正在运行。请等当前操作结束。", file=sys.stderr)
        return EXIT_PORT_IN_USE


def _serve(args: argparse.Namespace) -> int:
    paths = get_path_manager()
    if args.startup_checks:
        check_code = _run_startup_checks(paths)
        if check_code is not None:
            return check_code
    try:
        ensure_application_schema(paths)
    except SchemaMigrationRequired as exc:
        print(
            "检测到已有数据库需要升级；普通启动没有修改数据。"
            "请由维护人员通过受保护维护入口确认数据库迁移后再重试。"
            f"维护目标：{exc.target}",
            file=sys.stderr,
        )
        return 3
    except SchemaVersionError:
        print(
            "数据库版本与当前程序不兼容，系统为保护数据已停止启动。"
            "请保留当前数据和备份，交由维护人员处理后再重试。",
            file=sys.stderr,
        )
        return 3

    import uvicorn

    from backend.api.app import app

    class LocalServer(uvicorn.Server):
        async def shutdown(self, sockets=None):
            app.state.task_updates.close()
            await super().shutdown(sockets=sockets)

    log_config = copy.deepcopy(uvicorn.config.LOGGING_CONFIG)
    log_config["loggers"]["ai_grading.api"] = {
        "handlers": ["default"], "level": "INFO", "propagate": False,
    }
    url = f"http://{args.host}:{args.port}/"
    server = LocalServer(
        uvicorn.Config(
            app,
            host=args.host,
            port=args.port,
            log_config=log_config,
        )
    )
    browser_thread = None
    if not args.no_browser:
        browser_thread = threading.Thread(
            target=open_browser_when_started,
            args=(server, url),
            daemon=True,
            name="open-ai-grading-browser",
        )
        browser_thread.start()
    server.run()
    if browser_thread is not None:
        browser_thread.join(timeout=0.2)
    if not bool(getattr(server, "started", False)):
        print(
            "FastAPI 未能成功监听，请确认端口未被占用。",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
