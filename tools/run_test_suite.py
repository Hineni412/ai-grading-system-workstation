from __future__ import annotations

import argparse
import ast
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence


PROJECT_ROOT = Path(__file__).resolve().parents[1]
FRONTEND_ROOT = PROJECT_ROOT / "frontend"
PROJECT_RUNNER = str(PROJECT_ROOT / "tools" / "run_project_module.py")
# A worktree inside the project test directory already has a short, isolated
# parent for uniquely named runs. Nesting it again can exceed Windows path limits.
RUN_PARENT = (
    PROJECT_ROOT.parent
    if PROJECT_ROOT.parent.name == ".test-runs" and (PROJECT_ROOT / ".git").is_file()
    else PROJECT_ROOT / ".test-runs"
)
TEST_FILE_LIMIT = 21
TEST_FUNCTION_LIMIT = 102
BACKEND_CASE_LIMIT = 85
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from tools.test_suite_manifest import (  # noqa: E402
    PROCESS_ISOLATED_TEST_PATHS,
    QUICK_FRONTEND_TEST_PATHS,
    QUICK_TEST_PATHS,
    RELEASE_AUDIT_TEST_PATHS,
    REVIEW_FRONTEND_TEST_PATHS,
    REVIEW_TEST_PATHS,
    SERIAL_TEST_PATHS,
)


_SUMMARY_PATTERNS = (
    re.compile(r"\b\d+ passed\b"),
    re.compile(r"\b\d+ failed\b"),
    re.compile(r"^ Test Files "),
    re.compile(r"^      Tests "),
    re.compile(r"^   Duration "),
    re.compile(r"^ℹ (?:tests|pass|fail|duration_ms) "),
)
_DURATION_PATTERN = re.compile(r"^\s*\d+(?:\.\d+)?s\s+(?:setup|call|teardown)\s+")


@dataclass(frozen=True)
class CommandResult:
    label: str
    command: tuple[str, ...]
    return_code: int
    elapsed_seconds: float
    output: str
    skipped: bool = False

    @property
    def ok(self) -> bool:
        return self.return_code == 0


def _configure_console_encoding() -> None:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:
            continue
        try:
            reconfigure(encoding="utf-8", errors="replace")
        except (OSError, ValueError):
            continue


def default_worker_count(cpu_count: int | None = None) -> int:
    available = max(1, int(cpu_count or os.cpu_count() or 1))
    if available <= 2:
        return 1
    if available <= 4:
        return 2
    if available <= 8:
        return 4
    return 6


def check_test_inventory() -> tuple[int, int]:
    files: list[Path] = []
    functions = 0
    for relative in ("tests", "frontend/src", "frontend/e2e", "frontend/demo", "components"):
        for path in (PROJECT_ROOT / relative).rglob("*"):
            if not path.is_file() or "__pycache__" in path.parts:
                continue
            python_test = path.suffix == ".py" and (
                path.name.startswith("test_") or path.name.endswith("_test.py")
            )
            javascript_test = bool(re.search(r"\.(?:spec|test)\.[cm]?[jt]sx?$", path.name))
            if not (python_test or javascript_test):
                continue
            files.append(path)
            source = path.read_text(encoding="utf-8-sig")
            if python_test:
                functions += sum(
                    isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                    and node.name.startswith("test_")
                    for node in ast.walk(ast.parse(source, filename=str(path)))
                )
            else:
                functions += len(re.findall(r"(?<![\w.])(?:it|test)(?:\.(?:each|skip|only|todo))?\s*\(", source))
    print(f"测试文件：{len(files)}/{TEST_FILE_LIMIT}；测试函数：{functions}/{TEST_FUNCTION_LIMIT}", flush=True)
    if len(files) > TEST_FILE_LIMIT or functions > TEST_FUNCTION_LIMIT:
        raise ValueError("测试数量超过上限。合并业务流程检查并删除重复测试；增加总量需用户授权。")
    return len(files), functions


def _validate_paths(paths: Sequence[Path]) -> None:
    missing = [path for path in paths if not (PROJECT_ROOT / path).is_file()]
    if missing:
        raise FileNotFoundError(f"测试清单包含不存在的文件：{missing[0].as_posix()}")


def isolated_environment(sandbox_root: Path) -> dict[str, str]:
    environment = os.environ.copy()
    for key in tuple(environment):
        upper = key.upper()
        if "API_KEY" in upper or upper in {"AUTHORIZATION", "OPENAI_API_KEY"}:
            environment.pop(key, None)
    data_root = sandbox_root / "user_data"
    local_root = sandbox_root / "local"
    temporary_root = sandbox_root / "t"
    config_root = local_root / "AIGradingSystem" / "config"
    ops_root = local_root / "AIGradingSystem" / "ops"
    data_root.mkdir(parents=True, exist_ok=True)
    local_root.mkdir(parents=True, exist_ok=True)
    temporary_root.mkdir(parents=True, exist_ok=True)
    for variable in ("TEMP", "TMP", "TMPDIR"):
        environment[variable] = str(temporary_root)
    environment["AI_GRADING_DATA_DIR"] = str(data_root)
    environment["AI_GRADING_WORKTREE_DATA_DIR"] = str(data_root)
    environment["AI_GRADING_API_PROFILES_PATH"] = str(
        config_root / "api_profiles.json"
    )
    environment["AI_GRADING_TAXONOMY_STATE_PATH"] = str(
        config_root / "taxonomy_state_v2.json"
    )
    environment["AI_GRADING_OPS_STATE_DIR"] = str(ops_root)
    environment["LOCALAPPDATA"] = str(local_root)
    environment["PYTHONDONTWRITEBYTECODE"] = "1"
    environment["PYTHONUTF8"] = "1"
    return environment


def _run_command(
    label: str,
    command: Sequence[str],
    *,
    cwd: Path,
    environment: dict[str, str],
    timeout_seconds: float = 900,
) -> CommandResult:
    print(f"[开始] {label}", flush=True)
    command = [str(part) for part in command]
    temporary_base = None
    if command[1:3] == [PROJECT_RUNNER, "pytest"] and environment.get("TEMP"):
        # Short, unique paths avoid SQLite's Windows filename limit. Nested test
        # processes inherit TEMP, not this pytest instance's destructive basetemp.
        temporary_base = tempfile.TemporaryDirectory(
            prefix="p_", dir=environment["TEMP"], ignore_cleanup_errors=True,
        )
        command.append(f"--basetemp={temporary_base.name}")
    started = time.perf_counter()
    try:
        completed = subprocess.run(
            command,
            cwd=cwd,
            env=environment,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_seconds,
        )
    except subprocess.TimeoutExpired as exc:
        def decoded(value):
            return value.decode("utf-8", errors="replace") if isinstance(value, bytes) else (value or "")
        completed = subprocess.CompletedProcess(command, 124, stdout=decoded(exc.stdout),
            stderr=decoded(exc.stderr) + f"\nTimeoutError: {label} exceeded {timeout_seconds:g} seconds")
    finally:
        # A finished subprocess has released Windows handles. Remove its files
        # before the next lane instead of accumulating every lane's databases.
        if temporary_base is not None:
            temporary_base.cleanup()
    elapsed = time.perf_counter() - started
    output = "\n".join(
        part for part in (completed.stdout, completed.stderr) if part
    ).strip()
    return CommandResult(
        label=label,
        command=tuple(str(part) for part in command),
        return_code=completed.returncode,
        elapsed_seconds=elapsed,
        output=output,
    )


def _pytest_command(
    *,
    workers: int,
    durations: int,
    paths: Sequence[Path] = (),
    ignored_paths: Sequence[Path] = (),
) -> list[str]:
    command = [
        sys.executable,
        PROJECT_RUNNER,
        "pytest",
        "-q",
        "--strict-markers",
    ]
    if durations:
        command.append(f"--durations={durations}")
    if workers > 1:
        command.extend(["-n", str(workers), "--dist", "loadfile"])
    command.extend(f"--ignore={path.as_posix()}" for path in ignored_paths)
    command.extend(path.as_posix() for path in paths)
    return command


def _run_backend_pair(
    *,
    label_prefix: str,
    parallel_paths: Sequence[Path],
    serial_paths: Sequence[Path],
    ignored_paths: Sequence[Path],
    workers: int,
    durations: int,
    environment: dict[str, str],
) -> list[CommandResult]:
    results: list[CommandResult] = []
    parallel = _run_command(
        f"{label_prefix}后端并行车道（{workers}进程）",
        _pytest_command(
            workers=workers,
            durations=durations,
            paths=parallel_paths,
            ignored_paths=ignored_paths,
        ),
        cwd=PROJECT_ROOT,
        environment=environment,
    )
    results.append(parallel)
    if not parallel.ok or not serial_paths:
        return results
    results.extend(
        _run_serial_paths(
            label=f"{label_prefix}后端隔离车道",
            paths=serial_paths,
            durations=durations,
            environment=environment,
        )
    )
    return results


def _run_serial_paths(
    *,
    label: str,
    paths: Sequence[Path],
    durations: int,
    environment: dict[str, str],
) -> list[CommandResult]:
    isolated_keys = {path.as_posix() for path in PROCESS_ISOLATED_TEST_PATHS}
    shared_process_paths = tuple(
        path for path in paths if path.as_posix() not in isolated_keys
    )
    isolated_paths = tuple(
        path for path in paths if path.as_posix() in isolated_keys
    )
    results: list[CommandResult] = []
    if shared_process_paths:
        results.append(
            _run_command(
                label,
                _pytest_command(
                    workers=1,
                    durations=durations,
                    paths=shared_process_paths,
                ),
                cwd=PROJECT_ROOT,
                environment=environment,
            )
        )
    for path in isolated_paths:
        results.append(
            _run_command(
                f"{label}（独立进程：{path.name}）",
                _pytest_command(
                    workers=1,
                    durations=durations,
                    paths=(path,),
                ),
                cwd=PROJECT_ROOT,
                environment=environment,
            )
        )
    return results


def _npm_command(*arguments: str) -> list[str]:
    executable = shutil.which("npm.cmd") or shutil.which("npm")
    if executable is None:
        raise FileNotFoundError("找不到 npm，无法运行前端验收。")
    return [executable, *arguments]


def _run_frontend(
    *,
    full: bool,
    environment: dict[str, str],
) -> list[CommandResult]:
    if full:
        results: list[CommandResult] = []
        build_root = Path(environment["AI_GRADING_DATA_DIR"]).parent / "frontend-dist"
        for label, arguments in (
            ("前端代码规范", ("run", "lint")),
            ("前端单元测试与题框编辑器", ("run", "test:all")),
            ("前端类型检查", ("run", "typecheck")),
            ("前端隔离构建", ("exec", "--no", "--", "vite", "build", "--configLoader", "runner", "--outDir", str(build_root))),
        ):
            result = _run_command(label, _npm_command(*arguments), cwd=FRONTEND_ROOT, environment=environment)
            results.append(result)
            if not result.ok:
                return results
        budget = _run_command(
            "前端包体积检查", (shutil.which("node") or "node", "scripts/check-js-bundle-budget.mjs", str(build_root)),
            cwd=FRONTEND_ROOT, environment=environment,
        )
        results.append(budget)
        if budget.ok:
            results.append(_run_review_browser(environment=environment))
        return results
    selected_paths = tuple(
        (PROJECT_ROOT / path).relative_to(FRONTEND_ROOT).as_posix()
        for path in QUICK_FRONTEND_TEST_PATHS
    )
    result = _run_command(
        "前端关键流程测试",
        _npm_command("run", "test", "--", *selected_paths),
        cwd=FRONTEND_ROOT,
        environment=environment,
    )
    if not result.ok:
        return [result]
    results = [result, _run_command(
        "题框编辑器测试",
        _npm_command("run", "test:editor"),
        cwd=FRONTEND_ROOT,
        environment=environment,
    )]
    if results[-1].ok:
        results.append(_run_review_browser(environment=environment, files=("session-config.spec.ts",)))
    return results


def _split_paths(
    paths: Sequence[Path],
) -> tuple[tuple[Path, ...], tuple[Path, ...]]:
    serial_keys = {path.as_posix() for path in SERIAL_TEST_PATHS}
    parallel = tuple(path for path in paths if path.as_posix() not in serial_keys)
    serial = tuple(path for path in paths if path.as_posix() in serial_keys)
    return parallel, serial


def _run_review_suite(
    *, workers: int, durations: int, environment: dict[str, str],
) -> list[CommandResult]:
    results = [_run_command(
        "复核保存规则与原子写入",
        _pytest_command(workers=workers, durations=durations, paths=REVIEW_TEST_PATHS),
        cwd=PROJECT_ROOT, environment=environment,
    )]
    if not results[-1].ok:
        return results
    results.append(_run_command(
        "复核页面草稿、确认与失败处理",
        _npm_command("run", "test", "--", *(
            path.relative_to("frontend").as_posix()
            for path in REVIEW_FRONTEND_TEST_PATHS
        )),
        cwd=FRONTEND_ROOT, environment=environment,
    ))
    if not results[-1].ok:
        return results

    results.append(_run_review_browser(environment=environment,
        files=("session-config.spec.ts", "review-scoring.spec.ts")))
    return results


def _run_review_browser(*, environment: dict[str, str], files: Sequence[str] = ()) -> CommandResult:
    output_root = PROJECT_ROOT / "output"
    output_root.mkdir(exist_ok=True)
    artifacts = Path(tempfile.mkdtemp(prefix="TEST-browser-", dir=output_root))
    browser_environment = environment.copy()
    with socket.socket() as api_socket, socket.socket() as web_socket:
        api_socket.bind(("127.0.0.1", 0))
        web_socket.bind(("127.0.0.1", 0))
        api_port = api_socket.getsockname()[1]
        web_port = web_socket.getsockname()[1]
    browser_environment.update({
        "AI_GRADING_REVIEW_API_PORT": str(api_port),
        "AI_GRADING_REVIEW_WEB_PORT": str(web_port),
        "AI_GRADING_REVIEW_PYTHON": sys.executable,
        "AI_GRADING_REVIEW_ARTIFACTS": str(artifacts),
        "PLAYWRIGHT_BROWSERS_PATH": os.environ.get("PLAYWRIGHT_BROWSERS_PATH",
            str(Path(os.environ.get("LOCALAPPDATA", str(Path.home() / ".cache"))) / "ms-playwright")),
    })
    node = shutil.which("node") or "node"
    vite = ("import { createServer } from 'vite'; const server = await createServer({"
        "configLoader: 'runner', cacheDir: process.env.AI_GRADING_WORKTREE_DATA_DIR + '/vite-cache',"
        f"server: {{ host: '127.0.0.1', port: {web_port}, strictPort: true, proxy: {{"
        f"'/api': {{ target: 'http://127.0.0.1:{api_port}' }},"
        f"'/__test__': {{ target: 'http://127.0.0.1:{api_port}' }} }} }} }}); await server.listen();")
    command = [node, str(FRONTEND_ROOT / "node_modules/@playwright/test/cli.js"),
        "test", "--config", "playwright.review.config.ts", *files]
    started = time.perf_counter()
    label = "真实 API 浏览器流程（批改、恢复、复核、题库）"
    RUN_PARENT.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="web_", dir=RUN_PARENT, ignore_cleanup_errors=True) as sandbox:
        browser_environment.update(isolated_environment(Path(sandbox)))
        # Own both direct server processes. Windows browser teardown must not
        # depend on discovering/killing a shell's descendant process tree.
        servers = []
        logs = []
        try:
            for name, args, cwd, url in (
                ("api", [sys.executable, "-B", PROJECT_RUNNER, "tests.api_e2e.harness", "--port", str(api_port)],
                 PROJECT_ROOT, f"http://127.0.0.1:{api_port}/api/healthz"),
                ("web", [node, "--input-type=module", "-e", vite], FRONTEND_ROOT, f"http://127.0.0.1:{web_port}"),
            ):
                log = (artifacts / f"{name}.log").open("w", encoding="utf-8")
                logs.append(log)
                server = subprocess.Popen(args, cwd=cwd, env=browser_environment,
                    stdout=log, stderr=subprocess.STDOUT)
                servers.append(server)
                deadline = time.monotonic() + 90
                while True:
                    if server.poll() is not None:
                        raise RuntimeError(f"{name} test server exited with {server.returncode}")
                    try:
                        with urllib.request.urlopen(url, timeout=1) as response:
                            if response.status == 200:
                                break
                    except (urllib.error.URLError, TimeoutError):
                        pass
                    if time.monotonic() >= deadline:
                        raise TimeoutError(f"{name} test server did not become ready")
                    time.sleep(0.1)
            result = _run_command(label, command, cwd=FRONTEND_ROOT,
                environment=browser_environment, timeout_seconds=330)
        except Exception as exc:
            result = CommandResult(label, tuple(command), 1, time.perf_counter() - started,
                f"{type(exc).__name__}: {exc}")
        finally:
            for server in reversed(servers):
                if server.poll() is None:
                    server.terminate()
                try:
                    server.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    server.kill()
                    server.wait(timeout=10)
            for log in logs:
                log.close()
        if not result.ok:
            detail = "\n".join(path.read_text(encoding="utf-8", errors="replace")[-6000:]
                for path in (artifacts / "api.log", artifacts / "web.log") if path.exists())
            result = CommandResult(result.label, result.command, result.return_code,
                result.elapsed_seconds, result.output + "\n" + detail)
    (artifacts / "run.log").write_text(result.output, encoding="utf-8")
    print(f"浏览器验收截图与日志：{artifacts}", flush=True)
    return result


def _run_current_suite(
    *,
    mode: str,
    workers: int,
    durations: int,
    skip_frontend: bool,
    environment: dict[str, str],
) -> list[CommandResult]:
    if mode == "quick":
        parallel_paths, serial_paths = _split_paths(QUICK_TEST_PATHS)
        ignored_paths: tuple[Path, ...] = ()
        label_prefix = "快速"
        frontend_full = False
    else:
        release_keys = {path.as_posix() for path in RELEASE_AUDIT_TEST_PATHS}
        serial_paths = tuple(
            path
            for path in SERIAL_TEST_PATHS
            if path.as_posix() not in release_keys
        )
        parallel_paths = ()
        ignored_paths = tuple(
            dict.fromkeys((*SERIAL_TEST_PATHS, *RELEASE_AUDIT_TEST_PATHS))
        )
        label_prefix = "完整"
        frontend_full = True

    def run_backend() -> list[CommandResult]:
        return _run_backend_pair(
            label_prefix=label_prefix,
            parallel_paths=parallel_paths,
            serial_paths=serial_paths,
            ignored_paths=ignored_paths,
            workers=workers,
            durations=durations,
            environment=environment,
        )

    if skip_frontend:
        return run_backend()

    with ThreadPoolExecutor(max_workers=2, thread_name_prefix="acceptance") as executor:
        backend_future = executor.submit(run_backend)
        frontend_future = executor.submit(
            _run_frontend,
            full=frontend_full,
            environment=environment,
        )
        backend_results = backend_future.result()
        frontend_results = frontend_future.result()
    return [*backend_results, *frontend_results]


def _run_release_audit(
    *,
    workers: int,
    durations: int,
    environment: dict[str, str],
) -> list[CommandResult]:
    parallel_paths, serial_paths = _split_paths(RELEASE_AUDIT_TEST_PATHS)
    return _run_backend_pair(
        label_prefix="发布证据",
        parallel_paths=parallel_paths,
        serial_paths=serial_paths,
        ignored_paths=(),
        workers=workers,
        durations=durations,
        environment=environment,
    )


def _summary_lines(output: str, *, failure: bool) -> list[str]:
    lines = [line.rstrip() for line in output.splitlines() if line.strip()]
    durations = [line for line in lines if _DURATION_PATTERN.match(line)]
    if failure:
        highlights: list[str] = []
        for line in lines:
            stripped = line.strip()
            if (
                re.match(r"^(?:FAILED|FAIL|ERROR)(?:\s|$)", stripped)
                or re.match(r"^E\s+", stripped)
                # Playwright reports the test, waiting locator and failing
                # click site on separate lines from the timeout itself.
                or re.match(r"^(?:\d+\) \[|at ).*\.spec\.ts:\d+:\d+", stripped)
                or stripped.startswith("- waiting for ")
                or re.search(
                    r"\b(?:Error|AssertionError|[A-Za-z_][\w.]*Error|"
                    r"[A-Za-z_][\w.]*Exception)(?::|$)",
                    stripped,
                )
                or re.search(r"\b\d+ failed\b", stripped)
            ):
                if line not in highlights:
                    highlights.append(line)
        if highlights:
            return [*highlights[-120:], *durations]
        return lines[-120:]
    summaries = [
        line
        for line in lines
        if any(pattern.search(line) for pattern in _SUMMARY_PATTERNS)
    ]
    if summaries or durations:
        return [*summaries[-12:], *durations]
    return lines[-8:]


def _print_results(results: Sequence[CommandResult], elapsed_seconds: float) -> None:
    print("\n测试结果")
    for result in results:
        status = "跳过" if result.skipped else ("通过" if result.ok else "失败")
        print(f"[{status}] {result.label}（{result.elapsed_seconds:.1f} 秒）")
        for line in _summary_lines(result.output, failure=not result.ok):
            print(f"  {line}")
    print(f"总墙钟耗时：{elapsed_seconds:.1f} 秒")


def main(argv: Sequence[str] | None = None) -> int:
    _configure_console_encoding()
    parser = argparse.ArgumentParser(description="AI 阅卷系统分层验收测试")
    parser.add_argument(
        "--inventory",
        action="store_true",
        help="检查测试数量上限，并收集全部后端用例；不执行业务测试。",
    )
    parser.add_argument(
        "mode",
        choices=("quick", "full", "serial", "release", "review", "browser"),
        nargs="?",
        default="quick",
        help="quick=日常快速；full=完整验收；serial=隔离组；release=含升级回退；review=复核保存；browser=全部真实API浏览器流程",
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=default_worker_count(),
        help="后端并行进程数；默认按本机处理器数选择，最多 6。",
    )
    parser.add_argument(
        "--durations",
        type=int,
        default=10,
        help="每条车道输出最慢用例数量，默认 10；0 关闭耗时明细。",
    )
    parser.add_argument(
        "--skip-frontend",
        action="store_true",
        help="仅排查后端测试时使用；正式 full/release 不应跳过前端。",
    )
    parser.add_argument("--browser-files", nargs="+", choices=(
        "session-config.spec.ts", "review-scoring.spec.ts", "question-bank-real-api.spec.ts"),
        help="browser 入口只运行所选浏览器文件；默认运行全部。")
    args = parser.parse_args(argv)
    if args.workers < 1:
        parser.error("--workers 必须至少为 1")
    if args.durations < 0:
        parser.error("--durations 不能为负数")
    if args.mode in {"review", "browser"} and args.skip_frontend:
        parser.error(f"{args.mode} 包含真实浏览器操作，不能使用 --skip-frontend")
    if args.browser_files and args.mode != "browser":
        parser.error("--browser-files 只用于 browser 入口")

    try:
        check_test_inventory()
    except ValueError as error:
        print(str(error))
        return 1

    _validate_paths(
        tuple(dict.fromkeys((
            *QUICK_TEST_PATHS,
            *QUICK_FRONTEND_TEST_PATHS,
            *SERIAL_TEST_PATHS,
            *RELEASE_AUDIT_TEST_PATHS,
            *REVIEW_TEST_PATHS,
            *REVIEW_FRONTEND_TEST_PATHS,
        )))
    )
    started = time.perf_counter()
    RUN_PARENT.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(
        prefix="run_",
        dir=RUN_PARENT,
        ignore_cleanup_errors=True,
    ) as sandbox_name:
        environment = isolated_environment(Path(sandbox_name))
        if args.inventory:
            collected = _run_command(
                "收集全部后端用例",
                [sys.executable, PROJECT_RUNNER, "pytest", "--collect-only", "-q"],
                cwd=PROJECT_ROOT, environment=environment,
            )
            match = re.search(r"(\d+) tests? collected", collected.output)
            if not collected.ok or match is None:
                print(collected.output)
                return 1
            cases = int(match.group(1))
            print(f"后端展开用例：{cases}/{BACKEND_CASE_LIMIT}")
            return 0
        if args.mode == "browser":
            results = [_run_review_browser(environment=environment, files=args.browser_files or ())]
        elif args.mode == "review":
            results = _run_review_suite(
                workers=args.workers, durations=args.durations, environment=environment,
            )
        elif args.mode == "serial":
            results = _run_serial_paths(
                label="后端隔离车道",
                paths=SERIAL_TEST_PATHS,
                durations=args.durations,
                environment=environment,
            )
        else:
            current_mode = "quick" if args.mode == "quick" else "full"
            results = _run_current_suite(
                mode=current_mode,
                workers=args.workers,
                durations=args.durations,
                skip_frontend=args.skip_frontend,
                environment=environment,
            )
            if args.mode == "release" and all(result.ok for result in results):
                results.extend(
                    _run_release_audit(
                        workers=args.workers,
                        durations=args.durations,
                        environment=environment,
                    )
                )

    elapsed = time.perf_counter() - started
    _print_results(results, elapsed)
    return 0 if all(result.ok for result in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
