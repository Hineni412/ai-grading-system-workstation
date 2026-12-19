"""Disk-backed, versioned read models for the exam entry pages.

Only writers publish. Reads always open the file and check live input revisions.
A missing, obsolete or incomplete publication falls through to the normal reader.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import stat
from time import perf_counter
from pathlib import Path
from typing import Any

from fastapi import Request, Response
from fastapi.routing import APIRoute
from starlette.concurrency import run_in_threadpool

from backend.config_workspace.secure_fs import SecureRootFilesystem
from integration.data_generation import data_version_token, read_live_rows
from path_manager import resolve_stored_file_path

_FORMAT = 2
_LIMIT = 24 * 1024 * 1024
_CONFIG = "/api/sessions/{session_id}/config/workspace"
_HOME = "/api/workbench/initial"
_LIST = "/api/sessions"


def _request_key(request: Request, path: str) -> tuple[str, int, str] | None:
    params = request.query_params
    if path == _LIST:
        return ("sessions", 0, "") if not params else None
    if path == _CONFIG:
        if params:
            return None
        raw = request.path_params["session_id"]
    else:
        if (params.get("landing") != "true" or len(params) != len(params.multi_items())
                or params.keys() - {"session_id", "curriculum_volume_id", "landing"}):
            return None
        raw = params.get("session_id", "")
    if not re.fullmatch(r"[1-9][0-9]{0,18}", raw):
        return None
    return ("config" if path == _CONFIG else "home", int(raw), params.get("curriculum_volume_id", ""))


class ExamPageRoute(APIRoute):
    """Use the published representation only for the three default read forms."""

    def get_route_handler(self):
        original = super().get_route_handler()
        if self.path not in (_CONFIG, _HOME, _LIST) or self.methods != {"GET"} or self.dependencies:
            return original

        async def serve(request: Request) -> Response:
            pages = getattr(request.app.state, "exam_pages", None)
            if pages is not None:
                key = _request_key(request, self.path)
                if key is not None:
                    started = perf_counter()
                    body = await run_in_threadpool(pages.read, key)
                    if body is not None:
                        return Response(body, media_type="application/json", headers={
                            "Cache-Control": "no-store", "X-Exam-Publication": "1",
                            "Server-Timing": f"exam-read;dur={(perf_counter() - started) * 1000:.2f}",
                        })
            return await original(request)

        return serve


def _attributes(info: os.stat_result) -> tuple[int, ...]:
    if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise ValueError("linked exam input")
    return info.st_mode, info.st_ino, info.st_size, info.st_mtime_ns


def _file_revisions(root: Path, inputs: list[str]) -> list[Any]:
    """Track absent inputs too. Do not traverse links or accept paths outside the data directory."""
    checked = {}
    result = []
    for item in inputs:
        relative = item.rstrip("/")
        if not relative or ":" in relative or "\\" in relative or any(
            part in ("", ".", "..") for part in relative.split("/")
        ):
            raise ValueError("invalid exam input")
        current = str(root)
        try:
            for part in relative.split("/"):
                current = os.path.join(current, part)
                if current not in checked:
                    checked[current] = _attributes(os.lstat(current))
            if item.endswith("/"):
                with os.scandir(current) as entries:
                    result.append(sorted((entry.name, _attributes(entry.stat(follow_symlinks=False)))
                                         for entry in entries if not entry.is_dir(follow_symlinks=False)))
            else:
                result.append(checked[current])
        except FileNotFoundError:
            result.append(None)
    return result


def _job_revisions(db: Path, kind: str, session_id: int, inputs: list[str]) -> list[tuple]:
    # jobs is intentionally outside the grading version triggers. Only the latest
    # attempt for each source revision or scan batch can affect these views.
    if kind == "config":
        source = next((item.strip("/").split("/")[-1] for item in inputs if item.endswith("/")), None)
        if source is None:
            return []
        rows = read_live_rows(db, """
            WITH latest AS MATERIALIZED (
                SELECT MAX(id) AS id FROM jobs WHERE job_type = 'config_generation'
                  AND CASE WHEN json_valid(payload_json) THEN
                    CAST(json_extract(payload_json,'$.session_id') AS INTEGER) = ?
                    AND json_extract(payload_json,'$.source_id') = ?
                    AND json_extract(payload_json,'$.generation_mode') = 'batched'
                    AND json_extract(payload_json,'$.mode') IN ('generate','retry','regenerate_questions')
                  ELSE 1 END
                GROUP BY json_extract(payload_json,'$.source_revision')
            )
            SELECT * FROM jobs WHERE id IN (
                SELECT id FROM latest UNION ALL
                SELECT json_extract(payload_json,'$.source_job_id') FROM jobs
                WHERE id IN (SELECT id FROM latest) AND json_extract(payload_json,'$.scoring_candidate_id') IS NOT NULL
            ) ORDER BY id""", (session_id, source))
    else:
        rows = read_live_rows(db, """
            SELECT id, status, cancel_requested,
                   json_extract(payload_json,'$.session_id','$.scan_batch_id'),
                   json_extract(result_json,'$.state','$.outcome','$.last_event.run_id','$.summary','$.cancelled_run_id')
            FROM jobs WHERE id IN (
                SELECT MAX(id) FROM jobs WHERE job_type = 'grading_run' AND json_valid(payload_json)
                GROUP BY json_extract(payload_json,'$.session_id'), json_extract(payload_json,'$.scan_batch_id')
            ) ORDER BY id""", ())
    return [tuple(row) for row in rows]


class ExamPageStore:
    def __init__(self, paths: Any):
        self.paths = paths
        self.files = SecureRootFilesystem(paths.data_root)
        self.root = self.files.root
        self.folder = self.root / "cache" / "exam-pages"
        # Anchor the reader at the physical directory. No page is opened at startup.
        self.reader = SecureRootFilesystem(self.folder) if self.folder.is_dir() else self.files

    def _path(self, key: tuple[str, int, str]) -> Path:
        kind, session_id, volume = key
        if kind == "config":
            return self.folder / f"config-{session_id}.page"
        # Only the latest overview can be current after a grading write.
        return self.folder / ("scoped.page" if volume else f"{kind}.page")

    def inputs(self, session_id: int, *, config: bool) -> list[str]:
        paths = self.paths
        names: set[str] = set()

        def add(path: Path, directory: bool = False) -> None:
            names.add(path.relative_to(self.root).as_posix() + ("/" if directory else ""))

        rows = read_live_rows(paths.db_path,
            "SELECT id, rubric_path, answer_key_path FROM grading_sessions WHERE is_deleted = 0"
            + (" AND id = ?" if config else ""), (session_id,) if config else ())
        for row in rows:
            sid = int(row["id"])
            for field in ("rubric_path", "answer_key_path"):
                if row[field]:
                    add(resolve_stored_file_path(row[field], data_root=self.root))
            if not config:
                add(paths.templates_dir / f"session_{sid}", True)
        add(paths.upload_config_dir / f"evidence_snapshot-{session_id}.json")
        if config:
            folder = paths.upload_config_dir / "config_sources" / f"session-{session_id}"
            active = folder / "active.json"
            add(active)
            if active.is_file():
                source_id = json.loads(self.files.read_bytes(active, max_bytes=8192))["source_id"]
                if not re.fullmatch(r"[0-9a-f]{32}", source_id):
                    raise ValueError("invalid active source")
                add(folder / source_id, True)
        else:
            reports = paths.reports_dir
            add(reports / ".personal_reports" / f"session_{session_id}", True)
            add(reports / ".analysis_narrative_cache" / "personal_index" / f"session_{session_id}.json")
            add(reports / ".class_analysis" / f"{session_id}.json")
        return sorted(names)

    def revision(self, key: tuple[str, int, str], inputs: list[str]) -> str:
        db = self.paths.db_path
        grades = data_version_token(db, "results", include_file_identity=True)
        bank = data_version_token(self.paths.qb_db_path, "materials", "taxonomy", include_file_identity=True)
        if not grades or not bank:
            raise ValueError("unversioned exam inputs")
        jobs = _job_revisions(db, key[0], key[1], inputs)
        return hashlib.sha256(repr((grades, bank, jobs, _file_revisions(self.root, inputs))).encode()).hexdigest()

    def write(self, key: tuple[str, int, str], inputs: list[str], revision: str, body: bytes) -> None:
        header = json.dumps([_FORMAT, key, inputs, revision], separators=(",", ":")).encode()
        content = header + b"\n" + body
        if len(content) + 32 > _LIMIT:
            raise ValueError("large exam page")
        self.files.ensure_directory(self.folder)
        self.files.atomic_write_bytes(self._path(key), hashlib.sha256(content).digest() + content)

    def read(self, key: tuple[str, int, str]) -> bytes | None:
        try:
            path = self._path(key)
            if not path.is_file():
                return None
            raw = self.reader.read_bytes(path, max_bytes=_LIMIT)
            content = raw[32:]
            if raw[:32] != hashlib.sha256(content).digest():
                return None
            header, body = content.split(b"\n", 1)
            version, stored, inputs, revision = json.loads(header)
            if version == _FORMAT and stored == list(key) and revision == self.revision(key, inputs):
                return body
        except Exception:
            # The canonical readers retain their own error and recovery semantics.
            return None
        return None
