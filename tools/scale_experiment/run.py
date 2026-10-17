"""TEST scale experiment: start an isolated service on one scale root and replay.

Rounds: ``cold`` (fresh process, no cache directories), ``warm`` (same process
again), ``restart`` (new process, disk caches kept). Every path written lies
below ``--root``; the service uses an empty model profile path, so no model
request can be sent.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from tools.scale_experiment.replay import ProcessMemory, available_mb, load_specs, replay

PROJECT = Path(__file__).resolve().parents[2]
PYTHON = PROJECT / "runtime" / "python" / "python.exe"
REAL = (PROJECT / "user_data").resolve()
CACHE_DIRS = ("cache", "reports/.training_diagnosis")
FORBIDDEN_PORTS = {8035, 8036}


def log(*parts: object) -> None:
    print(time.strftime("%H:%M:%S"), *parts, flush=True)


def listener_pid(port: int) -> int | None:
    output = subprocess.run(["netstat", "-ano", "-p", "TCP"], capture_output=True,
                            text=True, check=False).stdout
    for line in output.splitlines():
        parts = line.split()
        if len(parts) >= 5 and parts[1] == f"127.0.0.1:{port}" and parts[3] == "LISTENING":
            return int(parts[4])
    return None


def healthy(port: int) -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/healthz", timeout=2) as resp:
            return resp.status == 200
    except OSError:
        return False


def service_env(root: Path) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items()
           if "API_KEY" not in k.upper() and k.upper() not in {"AUTHORIZATION"}}
    data = root / "data"
    isolated_config = root / "isolated_config"
    isolated_config.mkdir(exist_ok=True)
    env.update({
        "AI_GRADING_WORKTREE_DATA_DIR": str(data), "AI_GRADING_DATA_DIR": str(data),
        "AI_GRADING_API_PROFILES_PATH": str(isolated_config / "api_profiles.json"),
        "AI_GRADING_TAXONOMY_STATE_PATH": str(root / "taxonomy" / "taxonomy_state_v2.json"),
        "AI_GRADING_OPS_STATE_DIR": str(data / "runtime_state" / "ops"),
        "PYTHONUTF8": "1"})
    return env


def start(root: Path, port: int, wait_s: float) -> tuple[int, float]:
    if listener_pid(port) is not None:
        raise SystemExit(f"port {port} already in use")
    t0 = time.perf_counter()
    completed = subprocess.run(
        [str(PYTHON), str(PROJECT / "tools" / "start_service.py"), "--port", str(port),
         "--wait-seconds", "30"], cwd=PROJECT, env=service_env(root),
        capture_output=True, text=True, check=False)
    info = json.loads(completed.stdout.strip().splitlines()[-1])
    if not info.get("started") and info.get("reason") != "health_timeout":
        raise SystemExit(f"start failed: {info} {completed.stderr[-500:]}")
    deadline = time.perf_counter() + wait_s
    while not healthy(port):
        if time.perf_counter() > deadline:
            raise SystemExit(f"service not healthy after {wait_s}s: {info}")
        time.sleep(0.5)
    pid = listener_pid(port)
    if pid is None or pid != int(info["process_id"]):
        raise SystemExit(f"listener pid {pid} does not match started pid {info}")
    return pid, round(time.perf_counter() - t0, 1)


def stop(pid: int, port: int) -> None:
    memory = ProcessMemory(pid)
    memory.terminate()
    memory.close()
    deadline = time.time() + 15
    while listener_pid(port) is not None and time.time() < deadline:
        time.sleep(0.3)


def tree_sizes(data: Path) -> dict[str, object]:
    def size(path: Path) -> tuple[int, int]:
        if path.is_file():
            return path.stat().st_size, 1
        total = count = 0
        for item in path.rglob("*"):
            if item.is_file():
                total += item.stat().st_size
                count += 1
        return total, count
    out: dict[str, object] = {}
    for child in sorted(data.iterdir()):
        total, count = size(child)
        out[child.name] = {"mb": round(total / 1048576, 2), "files": count}
    for rel in ("cache", "reports/.training_diagnosis"):
        base = data / rel
        if base.is_dir():
            for child in sorted(base.iterdir()):
                total, count = size(child)
                out[f"{rel}/{child.name}"] = {"mb": round(total / 1048576, 2), "files": count}
    for item in sorted((data / "databases").iterdir()):
        out[f"databases/{item.name}"] = {"mb": round(item.stat().st_size / 1048576, 2), "files": 1}
    return out


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--workload", type=Path, required=True)
    parser.add_argument("--label", required=True)
    parser.add_argument("--port", type=int, default=8091)
    parser.add_argument("--rounds", nargs="+", default=["cold", "warm", "restart"],
                        choices=["cold", "warm", "restart"])
    parser.add_argument("--mem-limit-mb", type=float, default=7000)
    parser.add_argument("--min-free-mb", type=float, default=1200)
    parser.add_argument("--timeout", type=float, default=1800)
    parser.add_argument("--startup-wait", type=float, default=900)
    parser.add_argument("--save-bodies", action="store_true")
    args = parser.parse_args()
    root = args.root.resolve()
    data = root / "data"
    if args.port in FORBIDDEN_PORTS:
        raise SystemExit("ports 8035/8036 belong to the real service and another task")
    if REAL == data or REAL in data.parents or not (data / "databases").is_dir():
        raise SystemExit(f"invalid scale root: {root}")
    out = root / "runs" / args.label
    if out.exists():
        raise SystemExit(f"run label exists: {out}")
    out.mkdir(parents=True)
    specs = load_specs(args.workload)
    summary: dict[str, object] = {"root": str(root), "label": args.label, "port": args.port,
                                  "specs": len(specs), "system_available_mb_before":
                                  round(available_mb()), "rounds": {}}
    pid = None
    for name in args.rounds:
        if name == "restart" and pid is not None:
            summary["sizes_before_restart"] = tree_sizes(data)
            stop(pid, args.port)
            pid = None
        if name == "cold":
            if pid is not None:
                raise SystemExit("cold must be the first round")
            for rel in CACHE_DIRS:
                target = (data / rel).resolve()
                if data.resolve() in target.parents and target.is_dir():
                    shutil.rmtree(target)
        if pid is None:
            pid, startup_s = start(root, args.port, args.startup_wait)
            log(f"service pid={pid} healthy after {startup_s}s")
            summary["rounds"][f"{name}_startup_s"] = startup_s
            with urllib.request.urlopen(
                    f"http://127.0.0.1:{args.port}/api/model-profiles", timeout=30) as resp:
                (out / "model_profiles_check.json").write_bytes(resp.read())
        log(f"round {name} start")
        result = replay(f"http://127.0.0.1:{args.port}", specs, pid=pid,
                        limit_mb=args.mem_limit_mb, min_free_mb=args.min_free_mb,
                        timeout=args.timeout,
                        bodies_dir=(out / f"bodies_{name}") if args.save_bodies else None)
        (out / f"round_{name}.json").write_text(json.dumps(result, ensure_ascii=False, indent=1),
                                                encoding="utf-8")
        summary["rounds"][name] = {"wall_ms": result["wall_ms"], "memory": result["memory"],
                                   "completed": result["completed"]}
        log(f"round {name} wall={result['wall_ms']}ms memory={result['memory']}")
        if result["memory"]["aborted"]:
            pid = None
            break
    if pid is not None:
        stop(pid, args.port)
    summary["sizes_final"] = tree_sizes(data)
    (out / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1),
                                      encoding="utf-8")
    log("done", out)


if __name__ == "__main__":
    main()
