"""Build, measure and compare the four local desktop page scenarios."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import re
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
FRONTEND = ROOT / "frontend"
OUTPUT = ROOT / "output" / "performance"
sys.path.insert(0, str(ROOT))

from tools.performance.page_report import (  # noqa: E402
    ACTIONS, SCHEMA, apply_request_metrics, render_comparison, render_report,
)
from tools.run_test_suite import PROJECT_RUNNER, RUN_PARENT, isolated_environment  # noqa: E402

SOURCE_PATHS = (
    "backend", "integration", "question_bank", "migrations", "components", "path_manager.py",
    "frontend/src", "frontend/public", "frontend/index.html", "frontend/vite.config.ts",
    "frontend/vite.adblock-filenames.ts", "frontend/package.json", "frontend/package-lock.json",
    "frontend/scripts/measure-pages.mjs", "tests/api_e2e/harness.py",
    "tests/question_bank_support.py", "tools/run_performance.py", "tools/run_test_suite.py",
    "tools/run_project_module.py", "tools/performance/page_report.py", "tools/scale_experiment/replay.py",
    "tools/performance/real_exam.py", "tools/performance/real_service.py",
    "tools/scale_experiment/build.py",
    "VERSION", "config/app_config.yaml",
)
MEMORY_INTERVAL_MS = 50
BROWSER_FIXTURE = (sys.executable, "-B", PROJECT_RUNNER, "tests.api_e2e.harness")
REAL_SERVICE = (sys.executable, "-B", PROJECT_RUNNER, "tools.performance.real_service")


def source_identity() -> dict:
    def git(*args: str) -> bytes:
        return subprocess.check_output(["git", "-c", "core.safecrlf=false", *args], cwd=ROOT)

    commit = git("rev-parse", "HEAD").decode("ascii").strip()
    changed = set(git("diff", "--name-only", "-z", "HEAD", "--", *SOURCE_PATHS).split(b"\0")) - {b""}
    untracked = set(git("ls-files", "--others", "--exclude-standard", "-z", "--", *SOURCE_PATHS).split(b"\0")) - {b""}
    digest = hashlib.sha256(git("diff", "--binary", "--no-ext-diff", "HEAD", "--", *SOURCE_PATHS))
    for name in sorted(untracked):
        digest.update(name + b"\0")
        digest.update(hashlib.sha256((ROOT / name.decode("utf-8")).read_bytes()).digest())
    return {"commit": commit, "changed_files": len(changed | untracked), "changes_sha256": digest.hexdigest()}


def checked_process(args, *, cwd: Path, env: dict[str, str], logs: Path, label: str, timeout: int) -> None:
    with logs.open("wb") as log:
        result = subprocess.run(args, cwd=cwd, env=env, stdout=log, stderr=subprocess.STDOUT, timeout=timeout)
    if result.returncode:
        detail = logs.read_text(encoding="utf-8", errors="replace").splitlines()[-12:]
        raise RuntimeError(f"{label}失败（退出码 {result.returncode}）\n" + "\n".join(detail))


@contextmanager
def prepared_service(env: dict[str, str], logs: Path, *, diagnose: bool, real: bool):
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    instance = uuid4().hex
    environment = {**env, "AI_GRADING_PREVIEW_INSTANCE_ID": instance}
    command = [*(REAL_SERVICE if real else (*BROWSER_FIXTURE, "--prepared")), "--port", str(port)]
    if diagnose:
        command.append("--request-metrics")
    base = f"http://127.0.0.1:{port}"
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with logs.open("wb") as log:
        server = subprocess.Popen(command, cwd=ROOT, env=environment, stdout=log, stderr=subprocess.STDOUT)
        try:
            deadline = time.monotonic() + 90
            while time.monotonic() < deadline and server.poll() is None:
                try:
                    with opener.open(base + "/api/healthz", timeout=1) as response:
                        if json.load(response).get("preview_instance_id") == instance:
                            break
                except (OSError, ValueError):
                    pass
                time.sleep(0.1)
            else:
                detail = [] if real else logs.read_text(encoding="utf-8", errors="replace").splitlines()[-12:]
                raise RuntimeError("隔离服务未就绪\n" + "\n".join(detail))
            yield base, server.pid
        finally:
            if server.poll() is None:
                server.terminate()
            try:
                server.wait(timeout=10)
            except subprocess.TimeoutExpired:
                server.kill()
                server.wait(timeout=10)


@contextmanager
def process_samples(pid: int):
    from tools.scale_experiment.replay import ProcessMemory

    memory = ProcessMemory(pid)
    done = threading.Event()
    samples = []

    def sample() -> None:
        values = memory.read()
        if values:
            samples.append((time.time_ns() / 1_000_000, values))

    def poll() -> None:
        while not done.wait(MEMORY_INTERVAL_MS / 1000):
            sample()

    worker = threading.Thread(target=poll, name="performance-memory", daemon=True)
    try:
        sample()
        worker.start()
        try:
            yield samples
        finally:
            done.set()
            worker.join()
            sample()
    finally:
        memory.close()


def add_backend_memory(rows: list[dict], samples: list[tuple[float, dict]]) -> None:
    for row in rows:
        start = row.pop("start_epoch_ms")
        end = row.pop("end_epoch_ms")
        earlier = [values for ms, values in samples if ms <= start]
        later = [values for ms, values in samples if ms >= end]
        if not earlier or not later:
            raise RuntimeError("后端内存采样未覆盖完整页面操作")
        window = [earlier[-1], *(values for ms, values in samples if start < ms < end), later[0]]
        for name, field in (("backend_working_set_mib", "ws_mb"), ("backend_private_mib", "private_mb")):
            values = [item[field] for item in window]
            row[name] = {"start": round(values[0], 2), "peak": round(max(values), 2), "end": round(values[-1], 2)}
        row["backend_memory_samples"] = len(window)


def sample_pages(args, *, node: str, directory: Path, dist: Path, browser_path: str, snapshot) -> tuple[dict, dict]:
    env = isolated_environment(directory)
    env.update({"PLAYWRIGHT_BROWSERS_PATH": browser_path, "OPENBLAS_NUM_THREADS": "1"})
    fixture = Path(env["AI_GRADING_WORKTREE_DATA_DIR"])
    if snapshot is None:
        shutil.copytree(dist, fixture / "frontend" / "dist")
        checked_process([*BROWSER_FIXTURE, "--prepare-only"], cwd=ROOT, env=env,
                        logs=directory / "fixture.log", label="合成考试准备", timeout=90)
        inputs = json.loads((fixture / "browser-fixture.json").read_text(encoding="utf-8"))
        volume = ""
    else:
        inputs = {"session_id": snapshot.session_id, "counts": snapshot.counts}
        volume = snapshot.volume_id or ""
    browser_json = directory / "browser.json"
    with prepared_service(env, directory / "backend.log", diagnose=args.diagnose, real=snapshot is not None) as (base, pid):
        with process_samples(pid) as samples:
            checked_process([
                node, str(FRONTEND / "scripts" / "measure-pages.mjs"), base,
                str(inputs["session_id"]), str(browser_json), *map(str, args.viewport),
                str(args.device_scale), str(args.revisits), volume,
                "real" if snapshot is not None else "synthetic", json.dumps(args.actions),
            ], cwd=FRONTEND, env=env, logs=directory / "browser.log",
                label="桌面页面测量", timeout=180 + args.revisits * 120 + len(args.actions) * 30)
    browser = json.loads(browser_json.read_text(encoding="utf-8"))
    rows = browser["rows"]
    add_backend_memory(rows, samples)
    apply_request_metrics(rows, fixture / "request-metrics.jsonl" if args.diagnose else None)
    return {"chromium": browser["chromium"], "inputs": inputs["counts"]}, {"operations": rows}


def measure(args) -> None:
    if sys.platform != "win32":
        raise ValueError("当前版本使用 Windows 进程内存采样，请在项目工作机上运行")
    node = shutil.which("node")
    if node is None:
        raise ValueError("找不到 Node.js，请先配置项目前端开发环境")
    browser_path = os.environ.get("PLAYWRIGHT_BROWSERS_PATH")
    if browser_path is None:
        browser_path = str(Path(os.environ["LOCALAPPDATA"]) / "ms-playwright")
    code = source_identity()
    scratch = RUN_PARENT if args.real_session is None else ROOT / ".test-runs"
    scratch.mkdir(exist_ok=True)
    runs = []
    sample_conditions = None
    with tempfile.TemporaryDirectory(prefix="TEST-perf-", dir=scratch) as tmp:
        root = Path(tmp).resolve()
        snapshot = None
        active = root / "real-run"
        prepared = root / "real-baseline"
        if args.real_session is not None:
            from path_manager import PathManager
            from tools.performance.real_exam import capture_real_exam, relocate_real_exam

            real_env = isolated_environment(active)
            print("正在只读采集真实考试资料…", flush=True)
            fixture = Path(real_env["AI_GRADING_WORKTREE_DATA_DIR"])
            snapshot = capture_real_exam(PathManager(), fixture, args.real_session)
            print(f"已采集 {snapshot.counts['students']} 位有成绩的学生、"
                  f"{snapshot.counts['session_details']} 条评分记录。", flush=True)
            print("正在转换临时副本的文件路径…", flush=True)
            relocate_real_exam(snapshot, Path(real_env["AI_GRADING_TAXONOMY_STATE_PATH"]))
        print("正在构建隔离前端…", flush=True)
        dist = root / "dist"
        env = isolated_environment(root / "build")
        checked_process([node, str(FRONTEND / "node_modules" / "vite" / "bin" / "vite.js"),
                         "build", "--configLoader", "runner", "--outDir", str(dist)],
                        cwd=FRONTEND, env=env, logs=root / "build.log", label="隔离前端构建", timeout=120)
        if snapshot is not None:
            shutil.copytree(dist, fixture / "frontend" / "dist")
            if args.samples > 1:
                shutil.copytree(active, prepared)
        for index in range(1, args.samples + 1):
            directory = root / f"r{index}" if snapshot is None else active
            if snapshot is not None and index > 1:
                resolved = active.resolve(strict=True)
                if resolved != active or not resolved.is_relative_to(root):
                    raise RuntimeError("临时测量目录位置发生变化")
                shutil.rmtree(resolved)
                shutil.copytree(prepared, active)
            print(f"正在测量第 {index}/{args.samples} 轮…", flush=True)
            conditions, run = sample_pages(args, node=node, directory=directory, dist=dist,
                                           browser_path=browser_path, snapshot=snapshot)
            if sample_conditions is not None and conditions != sample_conditions:
                raise RuntimeError("各轮浏览器版本或考试规模不同")
            sample_conditions = conditions
            runs.append(run)
    if source_identity() != code:
        raise RuntimeError("测量期间源码发生变化，请重新运行")
    report = {
        "schema": SCHEMA,
        "label": args.label,
        "created_utc": datetime.now(UTC).isoformat(timespec="seconds"),
        "code": code,
        **({"target_ms": args.target_ms} if args.target_ms is not None else {}),
        "conditions": {
            "mode": "接口诊断" if args.diagnose else "常规测量",
            "fixture": "synthetic-browser-exam-v1" if snapshot is None else "readonly-real-exam-v1",
            **({"input_revision": snapshot.input_revision} if snapshot is not None else {}),
            **({"semester_overview_source": "calculate"} if snapshot is not None else {}),
            **({"actions": args.actions} if args.actions else {}),
            "config_ready": "point-preview",
            "viewport": args.viewport,
            "device_scale": args.device_scale,
            "samples": args.samples,
            "revisits": args.revisits,
            "os": platform.platform(),
            "cpu": platform.processor(),
            "logical_cpus": os.cpu_count(),
            "python": platform.python_version(),
            "sqlite": sqlite3.sqlite_version,
            "node": subprocess.check_output([node, "--version"], text=True).strip(),
            **sample_conditions,
        },
        "runs": runs,
    }
    folder = save_measurement(report)
    print(f"测量完成。报告目录为 {folder.relative_to(ROOT)}")


def update_latest(name: str, content: str) -> None:
    latest = OUTPUT / "latest"
    latest.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".publish-", dir=latest) as directory:
        temporary = Path(directory) / name
        temporary.write_text(content, encoding="utf-8")
        temporary.replace(latest / name)


def save_measurement(report: dict) -> Path:
    data = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
    markdown = render_report(report)
    OUTPUT.mkdir(parents=True, exist_ok=True)
    folder = Path(tempfile.mkdtemp(prefix=f"{report['label']}-", dir=OUTPUT))
    (folder / "report.json").write_text(data, encoding="utf-8")
    (folder / "report.md").write_text(markdown, encoding="utf-8")
    update_latest("report.json", data)
    update_latest("report.md", markdown)
    return folder


def compare(args) -> None:
    before = json.loads(args.before.read_text(encoding="utf-8"))
    after = json.loads(args.after.read_text(encoding="utf-8"))
    comparison = render_comparison(before, after)
    OUTPUT.mkdir(parents=True, exist_ok=True)
    folder = Path(tempfile.mkdtemp(prefix="comparison-", dir=OUTPUT))
    (folder / "comparison.md").write_text(comparison, encoding="utf-8")
    update_latest("comparison.md", comparison)
    print(f"比较完成。报告为 {(folder / 'comparison.md').relative_to(ROOT)}")


def positive(value: str) -> int:
    result = int(value)
    if result < 1:
        raise argparse.ArgumentTypeError("请输入正整数")
    return result


def viewport(value: str) -> list[int]:
    parts = value.lower().split("x")
    if len(parts) != 2:
        raise argparse.ArgumentTypeError("窗口尺寸格式为 1432x683")
    return [positive(part) for part in parts]


def label(value: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,31}", value):
        raise argparse.ArgumentTypeError("运行标记限 1–32 个英文字母、数字、下划线或短横线")
    return value


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("measure", help="在隔离服务上测量四个桌面页面")
    run.add_argument("--label", type=label, default="pages")
    run.add_argument("--samples", type=positive, default=3)
    run.add_argument("--revisits", type=positive, default=1)
    run.add_argument("--viewport", type=viewport, default=[1432, 683])
    run.add_argument("--device-scale", type=float, default=2)
    run.add_argument("--real-session", type=positive, help="从正式数据只读复制指定扫描考试的输入")
    run.add_argument("--actions", nargs="+", choices=["all", *ACTIONS], default=[],
                     help="追加页内只读操作，all 表示全部")
    run.add_argument("--diagnose", action="store_true", help="另测后端处理耗时与 SQL 次数")
    run.add_argument("--target-ms", type=positive, help="记录请求稳定目标，各轮均达标才通过")
    diff = commands.add_parser("compare", help="比较两份测量 JSON")
    diff.add_argument("before", type=Path)
    diff.add_argument("after", type=Path)
    args = parser.parse_args()
    try:
        if args.command == "compare":
            compare(args)
        else:
            if not 0 < args.device_scale <= 10:
                parser.error("--device-scale 必须在 0 到 10 之间")
            args.actions = list(ACTIONS) if "all" in args.actions else list(dict.fromkeys(args.actions))
            measure(args)
    except (OSError, RuntimeError, ValueError, KeyError, subprocess.SubprocessError) as error:
        print(str(error), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
