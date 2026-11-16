"""Serve a disposable exam copy with the production readers and no job handlers."""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path
from urllib.request import url2pathname

PROJECT = Path(__file__).resolve().parents[2]
READ_POSTS = {"/api/jobs/status-batch", "/api/training/overview"}
FILE_MUTATIONS = {"os.mkdir", "os.rmdir", "os.remove", "os.chmod", "os.utime", "os.truncate"}
MOVE_EVENTS = {"os.rename", "os.link", "os.symlink"}
WRITE_FLAGS = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND


def limit_service_writes(directory: Path) -> None:
    def require_local(value) -> None:
        if isinstance(value, int):
            return  # Existing descriptors were opened before the audit hook.
        path = os.fsdecode(value)
        if path.startswith("file:"):
            path = url2pathname(path[5:].split("?", 1)[0])
        if not Path(path).resolve().is_relative_to(directory):
            raise PermissionError("measurement service attempted to write outside its temporary directory")

    def audit(event: str, args: tuple) -> None:
        if event == "open" and args[2] & WRITE_FLAGS:
            require_local(args[0])
        elif event == "sqlite3.connect" and args[0] not in (":memory:", "file::memory:"):
            require_local(args[0])
        elif event in FILE_MUTATIONS:
            require_local(args[0])
        elif event in MOVE_EVENTS:
            require_local(args[0])
            require_local(args[1])
        elif event == "socket.connect":
            address = args[1]
            if not isinstance(address, tuple) or address[0] not in ("127.0.0.1", "::1"):
                raise PermissionError("measurement service cannot connect to an external address")

    sys.addaudithook(audit)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--request-metrics", action="store_true")
    args = parser.parse_args()
    fixture = Path(os.environ["AI_GRADING_WORKTREE_DATA_DIR"]).resolve()
    if not fixture.is_relative_to((PROJECT / ".test-runs").resolve()) or not (fixture / "data/databases/grading_system.db").is_file():
        parser.error("a disposable measurement copy is required")
    os.environ["AI_GRADING_WORKTREE_DATA_DIR"] = str(fixture / "data")
    limit_service_writes(fixture.parent)

    import uvicorn
    from fastapi.responses import JSONResponse

    import path_manager
    from path_manager import PathManager

    paths = PathManager(project_root=fixture)
    paths.migration_project_root = PROJECT
    paths.ensure_directories()
    path_manager._instance = paths

    from backend.api.app import create_app
    from backend.api.dependencies import get_job_manager, get_ops_write_service
    from backend.jobs.manager import JobManager
    from backend.jobs.store import JobStore
    from tools.performance.page_report import RequestMetricsFile

    sink = RequestMetricsFile(fixture / "request-metrics.jsonl") if args.request_metrics else None
    app = create_app(path_manager=paths, performance_sink=sink)
    manager = JobManager(JobStore(paths.db_path), cleanup_interrupted=False)
    app.dependency_overrides[get_job_manager] = lambda: manager
    app.dependency_overrides[get_ops_write_service] = lambda: None

    @app.middleware("http")
    async def measurement_only(request, call_next):
        # The browser also uses this server as a non-forwarding proxy for
        # external resource URLs. Only the measurement origin is served.
        if request.headers.get("host") != f"127.0.0.1:{args.port}":
            return JSONResponse({"detail": "measurement origin required"}, status_code=403)
        if request.method not in {"GET", "HEAD"} and not (
            request.method == "POST" and request.url.path in READ_POSTS
        ):
            return JSONResponse({"detail": "read-only measurement"}, status_code=405)
        return await call_next(request)

    try:
        uvicorn.run(app, host="127.0.0.1", port=args.port, access_log=False, log_level="error")
    finally:
        manager.shutdown()


if __name__ == "__main__":
    main()
