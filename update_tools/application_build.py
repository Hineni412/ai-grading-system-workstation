"""Record and verify the program and browser files prepared together."""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from pathlib import Path


BUILD_MANIFEST = ".app-build.json"
FRONTEND_BUILD_ID = ".build-id"
PROGRAM_STATE_DIR = ".program-state"
PENDING_UPDATE = Path(PROGRAM_STATE_DIR) / "pending-update.json"
_ENTRY_FILES = {"path_manager.py", "backend/api/launcher.py", "tools/run_project_module.py", "运行.bat"}


class ApplicationBuildError(RuntimeError):
    pass


class ProgramUpdatePending(RuntimeError):
    pass


def require_no_pending_update(project: Path) -> None:
    if (project / PENDING_UPDATE).exists():
        raise ProgramUpdatePending("程序更新或回退尚未完成。请使用原更新包中的 回退.bat，或按更新回执处理。")


def _program_files(project: Path) -> dict[str, Path]:
    paths = [project / "path_manager.py", project / "tools" / "run_project_module.py", project / "运行.bat"]
    for directory in ("backend", "integration", "question_bank", "update_tools"):
        paths.extend((project / directory).rglob("*.py"))
    paths.extend((project / "backend" / "current_schema").glob("*.json"))
    paths.extend((project / "migrations").rglob("*.sql"))
    return {path.relative_to(project).as_posix(): path for path in paths if path.is_file()}


def _frontend_files(dist: Path) -> dict[str, Path]:
    files = {
        path.relative_to(dist).as_posix(): path
        for path in dist.rglob("*")
        if path.is_file() and path != dist / FRONTEND_BUILD_ID
    }
    if "index.html" not in files or not any(name.startswith("assets/") and name.endswith(".js") for name in files):
        raise ApplicationBuildError("前端成品缺少 index.html 或 JavaScript 文件。")
    return files


def file_sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def program_fingerprints(project: Path) -> dict[str, str]:
    return {name: file_sha256(path) for name, path in _program_files(project).items()}


def write_build_manifest(
    project: Path,
    dist: Path,
    manifest_path: Path,
    *,
    frontend_inputs: dict[str, str] | None = None,
) -> dict:
    build_id = uuid.uuid4().hex
    manifest = {
        "format_version": 1,
        "app_version": (project / "VERSION").read_text(encoding="utf-8").strip(),
        "build_id": build_id,
        "program_files": program_fingerprints(project),
        "frontend_files": {name: file_sha256(path) for name, path in _frontend_files(dist).items()},
    }
    if frontend_inputs is not None:
        manifest["frontend_inputs"] = frontend_inputs
    (dist / FRONTEND_BUILD_ID).write_text(build_id, encoding="ascii")
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, sort_keys=True), encoding="utf-8")
    return manifest


def validate_build(project: Path, *, expected_build_id: str | None = None) -> dict:
    """Read the paired artifacts without building or touching application data."""
    dist = project / "frontend" / "dist"
    try:
        manifest = json.loads((project / BUILD_MANIFEST).read_text(encoding="utf-8"))
        if not isinstance(manifest, dict) or manifest.get("format_version") != 1:
            raise ApplicationBuildError("程序构建清单无效。")
        build_id = manifest.get("build_id")
        if not isinstance(build_id, str) or not re.fullmatch(r"[0-9a-f]{32}", build_id):
            raise ApplicationBuildError("程序构建编号无效。")
        if expected_build_id is not None and build_id != expected_build_id:
            raise ApplicationBuildError("程序构建编号与更新包不一致。")
        if (dist / FRONTEND_BUILD_ID).read_text(encoding="ascii").strip() != build_id:
            raise ApplicationBuildError("前后端来自不同的构建。")
        version = (project / "VERSION").read_text(encoding="utf-8").strip()
        if not version or manifest.get("app_version") != version:
            raise ApplicationBuildError("程序版本号与构建清单不一致。")

        frontend, program = _frontend_files(dist), _program_files(project)
        expected_frontend = manifest.get("frontend_files")
        expected_program = manifest.get("program_files")
        if not isinstance(expected_frontend, dict) or frontend.keys() != expected_frontend.keys():
            raise ApplicationBuildError("前端成品的文件清单不一致。")
        if not isinstance(expected_program, dict) or not _ENTRY_FILES <= expected_program.keys() <= program.keys():
            raise ApplicationBuildError("程序文件清单不完整。")
        for files, expected in ((frontend, expected_frontend), (program, expected_program)):
            for name, digest in expected.items():
                if file_sha256(files[name]) != digest:
                    raise ApplicationBuildError(f"文件与构建清单不一致（{name}）。")
    except (OSError, ValueError) as exc:
        raise ApplicationBuildError("构建清单或配套成品缺失，或文件无法读取。") from exc
    return manifest


def require_current_source_program(project: Path, manifest: dict) -> None:
    if _program_files(project).keys() != manifest["program_files"].keys():
        raise ApplicationBuildError("后端源码文件发生变化。")
