"""Prepare a checked frontend for a source checkout or release package."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from update_tools.application_build import (
    BUILD_MANIFEST,
    PROGRAM_STATE_DIR,
    ApplicationBuildError,
    file_sha256,
    program_fingerprints,
    require_current_source_program,
    require_no_pending_update,
    validate_build,
    write_build_manifest,
)


class SourceChangedDuringBuild(ApplicationBuildError):
    def __init__(self, name: str) -> None:
        super().__init__(f"源码在构建期间发生变化（{name}），本次构建结果已丢弃。")


def _require_unchanged(before: dict[str, str], after: dict[str, str]) -> None:
    if before != after:
        changed = min(name for name in before.keys() | after.keys() if before.get(name) != after.get(name))
        raise SourceChangedDuringBuild(changed)


def frontend_inputs(project: Path) -> dict[str, str]:
    frontend = project / "frontend"
    paths = [
        path for path in frontend.iterdir()
        if path.is_file() and (
            path.suffix in {".json", ".ts", ".mts", ".cts", ".js", ".mjs", ".cjs", ".html"}
            or path.name.startswith(".env") or path.name == ".npmrc"
        )
    ]
    for directory in (frontend / "src", frontend / "public", frontend / "scripts",
                      project / "components" / "answer_region_editor"):
        if directory.is_dir():
            paths.extend(directory.rglob("*"))
    # npm refreshes its installed-dependency inventory after install/update/ci.
    paths.extend([frontend / "node_modules" / ".package-lock.json", Path(__file__),
                  project / "backend" / "step-annotations.css"])
    modules = frontend / "node_modules"
    if modules.is_dir():
        paths.extend(modules.glob("*/package.json"))
        paths.extend(modules.glob("@*/*/package.json"))
        paths.extend(modules.glob(".bin/*"))
    return {
        path.relative_to(project).as_posix(): file_sha256(path)
        for path in sorted(set(paths))
        if path.is_relative_to(project) and path.is_file()
    }


def validate_prepared_application(project: Path) -> None:
    require_no_pending_update(project)
    manifest = validate_build(project)
    if "frontend_inputs" in manifest or (project / "frontend" / "package.json").is_file():
        if manifest.get("frontend_inputs") != frontend_inputs(project):
            raise ApplicationBuildError("前端源码或依赖发生变化。")
        require_current_source_program(project, manifest)


def build_frontend(project: Path, dist: Path) -> None:
    frontend = project / "frontend"
    npm = shutil.which("npm.cmd" if os.name == "nt" else "npm")
    node = shutil.which("node")
    vite = frontend / "node_modules" / "vite" / "bin" / "vite.js"
    if not npm or not node or not vite.is_file():
        raise ApplicationBuildError("构建前端需要 Node.js、npm 和已安装的前端依赖，请按源码环境准备说明安装。")
    subprocess.run([npm, "--offline", "--no-update-notifier", "run", "typecheck"], cwd=frontend, check=True)
    subprocess.run(
        [node, str(vite), "build", "--configLoader", "runner", "--outDir", str(dist)],
        cwd=frontend, check=True,
    )
    subprocess.run([node, "scripts/check-js-bundle-budget.mjs", str(dist)], cwd=frontend, check=True)


def ensure_frontend(project: Path) -> bool:
    """Reuse or rebuild the frontend while the launcher holds the program lock."""
    project = project.resolve()
    frontend = project / "frontend"
    try:
        validate_prepared_application(project)
        return False
    except ApplicationBuildError as exc:
        if not (frontend / "package.json").is_file():
            raise
        print(f"{exc} 正在构建前端…", flush=True)

    state = project / PROGRAM_STATE_DIR
    inputs = frontend_inputs(project)
    program = program_fingerprints(project)
    version = (project / "VERSION").read_bytes()
    dist = frontend / "dist"
    with TemporaryDirectory(prefix="frontend-", dir=state) as workspace:
        staged = Path(workspace)
        built_dist = staged / "dist"
        manifest_path = staged / BUILD_MANIFEST
        build_frontend(project, built_dist)
        manifest = write_build_manifest(project, built_dist, manifest_path, frontend_inputs=inputs)
        _require_unchanged(program, manifest["program_files"])
        if (project / "VERSION").read_bytes() != version:
            raise SourceChangedDuringBuild("VERSION")
        _require_unchanged(inputs, frontend_inputs(project))
        previous = staged / "previous-dist"
        if dist.exists():
            dist.rename(previous)
        try:
            built_dist.rename(dist)
            manifest_path.replace(project / BUILD_MANIFEST)
        except BaseException:
            if dist.exists():
                dist.rename(staged / "unpublished-dist")
            if previous.exists():
                previous.rename(dist)
            raise
    return True
