"""TEST scale experiment: find where slow requests spend time.

Starts the API in this process on an isolated scale root (same environment as
run.py, caches removed = cold), replays the whole workload serially in order,
and samples every thread's Python stack every few milliseconds. Samples taken
while a target request is in flight are aggregated per request: inclusive time
per function, self time per source line, and project-only call paths. Threads
that are idle (waiting on a queue, lock, event or selector) are not counted.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import threading
import time
from collections import Counter, defaultdict
from pathlib import Path

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from tools.scale_experiment.replay import _request, available_mb, load_specs
from tools.scale_experiment.run import CACHE_DIRS, FORBIDDEN_PORTS, REAL, service_env

PROJECT = Path(__file__).resolve().parents[2]
PROJECT_DIRS = tuple(str(PROJECT / d) for d in ("backend", "question_bank", "integration"))
IDLE = {
    ("threading.py", "wait"), ("threading.py", "_wait_for_tstate_lock"),
    ("threading.py", "join"), ("threading.py", "acquire"), ("queue.py", "get"),
    ("selectors.py", "select"), ("selectors.py", "_select"),
    ("windows_events.py", "select"), ("windows_events.py", "_poll"),
    ("thread.py", "_worker"), ("_asyncio.py", "run"), ("socket.py", "accept"),
}


def _short(filename: str) -> str:
    for base in (str(PROJECT) + os.sep, os.path.dirname(os.__file__) + os.sep):
        if filename.startswith(base):
            return filename[len(base):].replace("\\", "/")
    return filename.replace("\\", "/").rsplit("/site-packages/", 1)[-1]


class Sampler(threading.Thread):
    def __init__(self, interval: float, skip: set[int]) -> None:
        super().__init__(daemon=True, name="TEST-sampler")
        self.interval = interval
        self.skip = skip
        self.current: int | None = None
        self.stop_event = threading.Event()
        self.seconds: dict[int, float] = defaultdict(float)
        self.inclusive: dict[int, Counter] = defaultdict(Counter)
        self.self_lines: dict[int, Counter] = defaultdict(Counter)
        self.paths: dict[int, Counter] = defaultdict(Counter)
        self.threads: dict[int, Counter] = defaultdict(Counter)
        self.aborted: str | None = None

    def run(self) -> None:
        self.skip.add(threading.get_ident())
        last = time.perf_counter()
        while not self.stop_event.wait(self.interval):
            now = time.perf_counter()
            weight, last = now - last, now
            index = self.current
            if index is None:
                continue
            names = {t.ident: t.name for t in threading.enumerate()}
            for ident, frame in sys._current_frames().items():
                if ident in self.skip:
                    continue
                code = frame.f_code
                if (os.path.basename(code.co_filename), code.co_name) in IDLE:
                    continue
                stack = []
                walker = frame
                while walker is not None:
                    c = walker.f_code
                    stack.append((_short(c.co_filename), c.co_name))
                    walker = walker.f_back
                self.seconds[index] += weight
                name = names.get(ident, "?").split("_")[0].rstrip("0123456789-")
                self.threads[index][name] += weight
                self.self_lines[index][f"{_short(code.co_filename)}:{frame.f_lineno} {code.co_name}"] += weight
                for item in set(stack):
                    self.inclusive[index][f"{item[0]} {item[1]}"] += weight
                own = [f"{f.rsplit('/', 1)[-1]}:{n}" for f, n in reversed(stack)
                       if f.startswith(("backend/", "question_bank/", "integration/"))]
                if own:
                    self.paths[index][" > ".join(own[-7:])] += weight
            if available_mb() < 400:
                self.aborted = "memory guard: system available below 400 MB"
                os._exit(3)


def drive(base: str, specs: list[dict], sampler: Sampler, timeout: float,
          results: list[dict], server) -> None:
    sampler.skip.add(threading.get_ident())
    while not server.started:
        time.sleep(0.1)
    for index, spec in enumerate(specs):
        sampler.current = index
        t0 = time.perf_counter()
        row = {"index": index, "method": spec["method"], "path": spec["path"]}
        try:
            status, refreshing, payload = _request(base, spec, timeout)
            delay = 0.05
            while refreshing and time.perf_counter() - t0 < timeout:
                time.sleep(delay)
                delay = min(delay * 2, 3.0)
                status, refreshing, payload = _request(base, spec, timeout)
            row.update(status=status, bytes=len(payload))
        except Exception as error:  # noqa: BLE001 - recorded per request
            row["error"] = f"{type(error).__name__}: {error}"[:200]
        row["ms"] = round((time.perf_counter() - t0) * 1000)
        sampler.current = None
        results.append(row)
        print(time.strftime("%H:%M:%S"), f"#{index} {row['ms']}ms {spec['path'][:70]}", flush=True)
    server.should_exit = True


def top(counter: Counter, n: int) -> list[list]:
    return [[key, round(value, 2)] for key, value in counter.most_common(n)]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--workload", type=Path, required=True)
    parser.add_argument("--label", required=True)
    parser.add_argument("--targets", type=int, nargs="+", required=True)
    parser.add_argument("--port", type=int, default=8092)
    parser.add_argument("--interval-ms", type=float, default=5.0)
    parser.add_argument("--timeout", type=float, default=1800)
    parser.add_argument("--keep-caches", action="store_true",
                        help="keep disk caches from earlier runs (restart scenario)")
    args = parser.parse_args()
    root = args.root.resolve()
    data = root / "data"
    if args.port in FORBIDDEN_PORTS or REAL == data or REAL in data.parents:
        raise SystemExit("refusing: real port or real data")
    out = root / "profiles" / args.label
    if out.exists():
        raise SystemExit(f"label exists: {out}")
    out.mkdir(parents=True)
    for rel in () if args.keep_caches else CACHE_DIRS:
        target = (data / rel).resolve()
        if data.resolve() in target.parents and target.is_dir():
            shutil.rmtree(target)
    for key in [k for k in os.environ if "API_KEY" in k.upper() or k.upper() == "AUTHORIZATION"]:
        os.environ.pop(key)
    os.environ.update(service_env(root))
    os.chdir(PROJECT)
    from backend.schema_migrations import ensure_application_schema
    from path_manager import get_path_manager
    ensure_application_schema(get_path_manager())
    import uvicorn
    server = uvicorn.Server(uvicorn.Config("backend.api.app:app", host="127.0.0.1",
                                           port=args.port, log_level="warning"))
    sampler = Sampler(args.interval_ms / 1000, {threading.get_ident()})
    specs = load_specs(args.workload)
    results: list[dict] = []
    driver = threading.Thread(target=drive, daemon=True, name="TEST-driver", args=(
        f"http://127.0.0.1:{args.port}", specs, sampler, args.timeout, results, server))
    sampler.start()
    driver.start()
    server.run()
    sampler.stop_event.set()
    report = {"root": str(root), "interval_ms": args.interval_ms, "results": results,
              "targets": {}}
    for index in args.targets:
        report["targets"][str(index)] = {
            "request": results[index] if index < len(results) else None,
            "active_thread_seconds": round(sampler.seconds[index], 2),
            "threads": top(sampler.threads[index], 10),
            "inclusive": top(sampler.inclusive[index], 60),
            "self_lines": top(sampler.self_lines[index], 40),
            "paths": top(sampler.paths[index], 25)}
    (out / "profile.json").write_text(json.dumps(report, ensure_ascii=False, indent=1),
                                      encoding="utf-8")
    print("done", out / "profile.json")


if __name__ == "__main__":
    main()
