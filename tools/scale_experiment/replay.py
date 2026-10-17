"""TEST scale experiment: replay recorded read requests serially and time them.

A response carrying ``X-Data-Refreshing`` is a stale page result; the replay
keeps polling like the frontend (50 ms doubling to 3 s) and records both the
first response time and the time until a fresh response. A memory guard
samples the service process and terminates it when the machine runs short.
"""
from __future__ import annotations

import ctypes
import json
import threading
import time
import urllib.error
import urllib.request
from ctypes import wintypes
from pathlib import Path


class _PMC(ctypes.Structure):
    _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD),
                ("PeakWorkingSetSize", ctypes.c_size_t), ("WorkingSetSize", ctypes.c_size_t),
                ("QuotaPeakPagedPoolUsage", ctypes.c_size_t), ("QuotaPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                ("PagefileUsage", ctypes.c_size_t), ("PeakPagefileUsage", ctypes.c_size_t),
                ("PrivateUsage", ctypes.c_size_t)]


class _MemStatus(ctypes.Structure):
    _fields_ = [("dwLength", wintypes.DWORD), ("dwMemoryLoad", wintypes.DWORD),
                ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]


_K32 = ctypes.WinDLL("kernel32", use_last_error=True)
_PSAPI = ctypes.WinDLL("psapi", use_last_error=True)
_K32.OpenProcess.restype = wintypes.HANDLE
_K32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
_K32.TerminateProcess.argtypes = (wintypes.HANDLE, wintypes.UINT)
_K32.CloseHandle.argtypes = (wintypes.HANDLE,)
_PSAPI.GetProcessMemoryInfo.argtypes = (wintypes.HANDLE, ctypes.POINTER(_PMC), wintypes.DWORD)
_MB = 1024 * 1024


def available_mb() -> float:
    status = _MemStatus()
    status.dwLength = ctypes.sizeof(status)
    _K32.GlobalMemoryStatusEx(ctypes.byref(status))
    return status.ullAvailPhys / _MB


class ProcessMemory:
    def __init__(self, pid: int) -> None:
        self.pid = pid
        self.handle = _K32.OpenProcess(0x1000 | 0x0010 | 0x0001, False, pid)
        if not self.handle:
            raise OSError(f"cannot open process {pid}")

    def read(self) -> dict[str, float]:
        counters = _PMC()
        counters.cb = ctypes.sizeof(counters)
        if not _PSAPI.GetProcessMemoryInfo(self.handle, ctypes.byref(counters), counters.cb):
            return {}
        return {"ws_mb": counters.WorkingSetSize / _MB,
                "peak_ws_mb": counters.PeakWorkingSetSize / _MB,
                "private_mb": counters.PrivateUsage / _MB,
                "peak_private_mb": counters.PeakPagefileUsage / _MB}

    def terminate(self) -> None:
        _K32.TerminateProcess(self.handle, 1)

    def close(self) -> None:
        _K32.CloseHandle(self.handle)


class MemoryGuard(threading.Thread):
    def __init__(self, pid: int, limit_mb: float, min_free_mb: float) -> None:
        super().__init__(daemon=True)
        self.memory = ProcessMemory(pid)
        self.limit_mb = limit_mb
        self.min_free_mb = min_free_mb
        self.stop_event = threading.Event()
        self.max_private_mb = 0.0
        self.max_ws_mb = 0.0
        self.min_available_mb = available_mb()
        self.aborted: str | None = None

    def run(self) -> None:
        while not self.stop_event.wait(0.5):
            sample = self.memory.read()
            if not sample:
                continue
            self.max_private_mb = max(self.max_private_mb, sample["private_mb"])
            self.max_ws_mb = max(self.max_ws_mb, sample["ws_mb"])
            free = available_mb()
            self.min_available_mb = min(self.min_available_mb, free)
            if sample["private_mb"] > self.limit_mb or free < self.min_free_mb:
                self.aborted = (f"memory guard: private={sample['private_mb']:.0f}MB "
                                f"available={free:.0f}MB")
                self.memory.terminate()
                return

    def finish(self) -> dict[str, object]:
        self.stop_event.set()
        self.join(timeout=2)
        final = self.memory.read()
        self.memory.close()
        return {"max_private_mb": round(self.max_private_mb), "max_ws_mb": round(self.max_ws_mb),
                "min_system_available_mb": round(self.min_available_mb),
                "process_peak_ws_mb": round(final.get("peak_ws_mb", 0)),
                "process_peak_private_mb": round(final.get("peak_private_mb", 0)),
                "aborted": self.aborted}


def _request(base: str, spec: dict, timeout: float) -> tuple[int, bool, bytes]:
    body = spec.get("body")
    request = urllib.request.Request(
        base + spec["path"], method=spec["method"],
        data=body.encode("utf-8") if body else None,
        headers={"content-type": "application/json"} if body else {})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return (response.status, bool(response.headers.get("x-data-refreshing")),
                    response.read())
    except urllib.error.HTTPError as error:
        return error.code, bool(error.headers.get("x-data-refreshing")), error.read()


def replay(base: str, specs: list[dict], *, pid: int, limit_mb: float, min_free_mb: float,
           timeout: float, bodies_dir: Path | None = None) -> dict[str, object]:
    guard = MemoryGuard(pid, limit_mb, min_free_mb)
    guard.start()
    results = []
    started = time.perf_counter()
    for index, spec in enumerate(specs):
        if guard.aborted:
            break
        t0 = time.perf_counter()
        row = {"index": index, "step": spec["step"], "method": spec["method"],
               "path": spec["path"], "body_len": len(spec.get("body") or "")}
        try:
            status, refreshing, payload = _request(base, spec, timeout)
            row["first_ms"] = round((time.perf_counter() - t0) * 1000)
            polls, delay = 0, 0.05
            while refreshing and time.perf_counter() - t0 < timeout and not guard.aborted:
                time.sleep(delay)
                delay = min(delay * 2, 3.0)
                polls += 1
                status, refreshing, payload = _request(base, spec, timeout)
            row.update(fresh_ms=round((time.perf_counter() - t0) * 1000), status=status,
                       polls=polls, still_refreshing=refreshing, bytes=len(payload))
            if bodies_dir is not None:
                bodies_dir.mkdir(parents=True, exist_ok=True)
                (bodies_dir / f"{index:03d}.json").write_bytes(payload)
        except Exception as error:  # noqa: BLE001 - recorded per request
            row.update(fresh_ms=round((time.perf_counter() - t0) * 1000),
                       error=f"{type(error).__name__}: {error}"[:300])
        results.append(row)
    memory = guard.finish()
    return {"wall_ms": round((time.perf_counter() - started) * 1000), "memory": memory,
            "completed": len(results), "planned": len(specs), "results": results}


def load_specs(path: Path) -> list[dict]:
    return json.loads(path.read_text(encoding="utf-8"))["specs"]
