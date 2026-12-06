"""Build a private portable folder from the prepared local runtime; no downloads."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone, timedelta
import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import sys

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from tools.ensure_frontend import build_frontend, frontend_inputs
from update_tools.application_build import (
    BUILD_MANIFEST,
    ApplicationBuildError,
    program_fingerprints,
    require_no_pending_update,
    validate_build,
    write_build_manifest,
)

PRODUCTION_DIRS = ("backend", "integration", "question_bank", "migrations", "update_tools")
ROOT_FILES = (".gitignore", "VERSION", "CHANGELOG.md", "CONTEXT.md", "ARCHITECTURE.md", "path_manager.py", "requirements.txt", "constraints.txt", "docx2pdf.ps1")
TOOLS = ("run_project_module.py", "stop_service.ps1", "start_service.py", "assistant_tasks.py", "ensure_frontend.py", "package_release.py")
DOCUMENTS = ("product", "security", "assets", "ui")
MAINTENANCE_DOCS = ("packaging.md", "storage-policy.md", "assistant-operations.md", "portable-guide.md")
RUNTIME_EXTRAS = ("models", "tectonic", "powershell")
_IGNORE = shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo", ".pytest_cache", "node_modules", ".git")
_PROGRAM_IGNORE = shutil.ignore_patterns(
    "__pycache__", "*.pyc", "*.pyo", ".pytest_cache", "node_modules", ".git",
    "*.db", "*.db-*", "*.sqlite", "*.sqlite-*", "*.sqlite3", "*.sqlite3-*", ".env", ".env.*", "api_profiles.json*",
)


def read_version(root: Path) -> str:
    version = (root / "VERSION").read_text(encoding="utf-8").strip()
    if not re.fullmatch(r"(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)(?:-[a-zA-Z0-9.-]+)?", version):
        raise ValueError("VERSION 必须使用 2.0.0 这样的版本号")
    return version


def build_identity(root: Path, *, version: str, package_type: str) -> dict:
    def git(*args: str) -> str | None:
        try:
            return subprocess.check_output(["git", "-C", str(root), *args], text=True, encoding="utf-8", stderr=subprocess.DEVNULL).strip()
        except (OSError, subprocess.CalledProcessError):
            return None
    changes = git("status", "--porcelain", "--untracked-files=normal")
    return {"app_version": version, "package_type": package_type,
            "build_time": datetime.now(timezone(timedelta(hours=8))).isoformat(timespec="seconds"),
            "source_commit": git("rev-parse", "HEAD"),
            "source_dirty": bool(changes) if changes is not None else None,
            "builder": "tools/package_release.py"}


def _copy_file(source: Path, target: Path) -> None:
    if not source.is_file():
        raise FileNotFoundError(f"打包资源缺失：{source}")
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, target)


def _copy_tree(source: Path, target: Path, *, ignore=_IGNORE) -> None:
    if os.name != "nt":
        shutil.copytree(source, target, ignore=ignore)
        return

    def extended(path: Path) -> Path:
        absolute = str(path.resolve())
        if absolute.startswith("\\\\?\\"):
            return Path(absolute)
        if absolute.startswith("\\\\"):
            return Path("\\\\?\\UNC\\" + absolute[2:])
        return Path("\\\\?\\" + absolute)

    source = source.resolve()
    source_long = extended(source)

    def ignored(directory: str, names: list[str]):
        relative = Path(directory).relative_to(source_long)
        return ignore(str(source / relative), names)

    shutil.copytree(source_long, extended(target), ignore=ignored)


def copy_frontend_dist(root: Path, target: Path) -> None:
    dist = target / "frontend" / "dist"
    if (root / "frontend" / "package.json").is_file():
        build_frontend(root, dist)
    else:
        _copy_tree(root / "frontend" / "dist", dist)


def copy_sources(root: Path, target: Path, version: str) -> dict:
    require_no_pending_update(root)
    if read_version(root) != version:
        raise ApplicationBuildError("发布版本与源码 VERSION 不一致。")
    from_source = (root / "frontend" / "package.json").is_file()
    inputs = frontend_inputs(root) if from_source else None
    program = program_fingerprints(root) if from_source else None
    prepared = validate_build(root) if not from_source else None
    for name in ROOT_FILES:
        _copy_file(root / name, target / name)
    for name in PRODUCTION_DIRS:
        _copy_tree(root / name, target / name, ignore=_PROGRAM_IGNORE)
    for name in DOCUMENTS:
        if (root / "docs" / name).is_dir():
            _copy_tree(root / "docs" / name, target / "docs" / name)
    for name in MAINTENANCE_DOCS:
        _copy_file(root / "docs" / "maintenance" / name, target / "docs" / "maintenance" / name)
    for name in TOOLS:
        _copy_file(root / "tools" / name, target / "tools" / name)
    write_launchers(root, target)
    _copy_file(root / "docs" / "maintenance" / "portable-guide.md", target / "README.md")
    _copy_file(root / "docs" / "maintenance" / "assistant-operations.md", target / "AGENTS.md")
    (target / "CLAUDE.md").write_text("业务操作先读取 AGENTS.md。\n", encoding="utf-8")
    (target / "config").mkdir(exist_ok=True)
    (target / "config" / "app_config.yaml").write_text(
        "DATA_DIR: user_data\nLOGS_DIR: logs\n"
        "API_PROFILES_PATH: user_data/config/api_profiles.json\n"
        "TAXONOMY_STATE_PATH: user_data/config/taxonomy_state_v2.json\n"
        "OPS_STATE_DIR: user_data/runtime_state/ops\n", encoding="utf-8")
    copy_frontend_dist(root, target)
    if (root / "frontend" / "third-party").is_dir():
        _copy_tree(root / "frontend" / "third-party", target / "frontend" / "third-party")
    (target / "VERSION").write_text(version + "\n", encoding="utf-8")
    if from_source:
        if frontend_inputs(root) != inputs or program_fingerprints(root) != program or read_version(root) != version:
            raise ApplicationBuildError("源码在打包期间发生变化，请重新生成包。")
        build = write_build_manifest(target, target / "frontend" / "dist", target / BUILD_MANIFEST)
        if build["program_files"] != program:
            raise ApplicationBuildError("打包的后端文件与准备时的源码不一致。")
        return build
    _copy_file(root / BUILD_MANIFEST, target / BUILD_MANIFEST)
    return validate_build(target, expected_build_id=prepared["build_id"])


def write_launchers(root: Path, target: Path) -> None:
    for name in ("运行.bat", "关闭系统.bat", "助手工具.bat"):
        _copy_file(root / name, target / name)


def copy_runtime_extras(root: Path, target: Path) -> list[str]:
    for name in RUNTIME_EXTRAS:
        source = root / "runtime" / name
        if name == "powershell" and not source.is_dir():
            source = Path(os.environ.get("ProgramFiles", "C:/Program Files")) / "PowerShell" / "7"
        if not source.is_dir() or not any(source.iterdir()):
            raise RuntimeError(f"随包资源缺失：runtime/{name}")
        _copy_tree(source, target / "runtime" / name)
    return list(RUNTIME_EXTRAS)


def copy_runtime(source: Path, target: Path) -> None:
    if not (source / "python.exe").is_file():
        raise RuntimeError("缺少已准备好的 runtime/python/python.exe；打包不自动下载依赖")
    destination = target / "runtime" / "python"
    _copy_tree(source, destination)
    # Embed Python resolves these paths relative to its own executable.
    for pth in destination.glob("python*._pth"):
        archive = pth.stem + ".zip"
        pth.write_text(f"{archive}\n.\nLib/site-packages\n../..\nimport site\n", encoding="utf-8")


def runtime_identity(root: Path) -> dict:
    interpreter = root / "runtime" / "python" / "python.exe"
    command = "import sys,json,importlib.metadata as m; print(json.dumps({'python_version':sys.version.split()[0],'packages':{d.metadata['Name']:d.version for d in m.distributions() if d.metadata['Name']}}))"
    return json.loads(subprocess.check_output([str(interpreter), "-c", command], text=True, encoding="utf-8", timeout=45))


def _dir_stats(path: Path) -> dict:
    count = size = 0
    for here, _, files in os.walk(path):
        for name in files:
            count += 1
            size += (Path(here) / name).stat().st_size
    return {"files": count, "size_MiB": round(size / 1048576, 1)}


def check_sources(root: Path) -> None:
    required = [*(root / name for name in ROOT_FILES), *(root / "tools" / name for name in TOOLS),
                *(root / "docs" / "maintenance" / name for name in MAINTENANCE_DOCS),
                *(root / name for name in ("运行.bat", "关闭系统.bat", "助手工具.bat")),
                root / "update_tools" / "更新.bat", root / "update_tools" / "回退.bat", root / "runtime" / "python" / "python.exe"]
    missing = [str(path.relative_to(root)) for path in required if not path.is_file()]
    for name in RUNTIME_EXTRAS:
        source = root / "runtime" / name
        if name == "powershell" and not source.is_dir():
            source = Path(os.environ.get("ProgramFiles", "C:/Program Files")) / "PowerShell" / "7"
        if not source.is_dir() or not any(source.iterdir()):
            missing.append("runtime/" + name)
    if (root / "frontend" / "package.json").is_file():
        if not shutil.which("node") or not (root / "frontend/node_modules/vite/bin/vite.js").is_file():
            missing.append("源码构建所需的 Node.js / frontend/node_modules")
    elif not (root / "frontend/dist/index.html").is_file():
        missing.append("frontend/dist/index.html")
    if missing:
        raise RuntimeError("缺少打包资源：" + "、".join(missing))
    subprocess.run([str(root / "runtime/python/python.exe"), "-c",
                    "import fastapi,openai,cv2,fitz,docx; print('运行依赖导入通过')"], check=True, timeout=45)
    print("打包入口和本地资源检查通过；未生成包、未复制数据。")


def _source_paths(root: Path, data_dir: Path | None = None) -> tuple[Path, Path, Path]:
    from path_manager import PathManager
    paths = PathManager(project_root=root)
    data = (data_dir or Path(os.environ.get("AI_GRADING_WORKTREE_DATA_DIR") or root / "user_data")).resolve()
    profile = Path(os.environ.get("AI_GRADING_API_PROFILES_PATH") or data / "config" / "api_profiles.json")
    if not profile.is_file() and paths.api_profiles_path.is_file():
        profile = paths.api_profiles_path
    return data, profile, paths.taxonomy_state_path


def copy_private_data(root: Path, target: Path, *, include_api: bool, data_dir: Path | None = None) -> None:
    data, profile, taxonomy = _source_paths(root, data_dir)
    from update_tools.backup_core import _is_storage_ledger_member

    def ignore(directory: str, names: list[str]) -> set[str]:
        result = set(_IGNORE(directory, names)) | {name for name in names if name == "logs"}
        if Path(directory) == data / "runtime_state":
            result.update(name for name in names
                          if _is_storage_ledger_member(Path("user_data/runtime_state") / name))
        if not include_api:
            result.update(name for name in names if name.startswith("api_profiles.json"))
        return result
    if data.exists():
        _copy_tree(data, target / "user_data", ignore=ignore)
    else:
        (target / "user_data").mkdir()
    if include_api:
        for source, name in ((profile, "api_profiles.json"), (profile.with_name(profile.name + ".bak"), "api_profiles.json.bak")):
            if source.is_file():
                _copy_file(source, target / "user_data" / "config" / name)
    from update_tools.backup_core import taxonomy_backup_members
    from types import SimpleNamespace
    for member, source in taxonomy_backup_members(SimpleNamespace(taxonomy_state_path=taxonomy)).items():
        if source.is_file():
            from update_tools.backup_core import taxonomy_backup_target
            destination = taxonomy_backup_target(SimpleNamespace(taxonomy_state_path=target / "user_data" / "config" / "taxonomy_state_v2.json"), member)
            _copy_file(source, destination)


def build_package(args: argparse.Namespace) -> Path:
    root = Path(args.source_dir).resolve()
    version = read_version(root)
    stamp = datetime.now(timezone(timedelta(hours=8))).strftime("%Y%m%d_%H%M%S")
    output = Path(args.output_dir).resolve() if args.output_dir else root / "output" / "releases"
    target = output / f"AI阅卷系统_{version}_{stamp}"
    if target.exists():
        raise FileExistsError(f"已存在同名目录，未覆盖：{target}")
    if args.include_api_config and not args.include_data:
        raise ValueError("携带 API 配置时必须同时指定 --include-data")
    plan = {"version": version, "output": str(target), "data_included": args.include_data,
            "api_config_included": args.include_api_config, "runtime_included": not args.skip_runtime}
    if args.include_data:
        data, profile, taxonomy = _source_paths(root, Path(args.data_dir) if args.data_dir else None)
        plan.update(data_source=str(data), api_config_source=str(profile) if args.include_api_config else None,
                    taxonomy_state_source=str(taxonomy))
    if args.plan:
        print(json.dumps(plan, ensure_ascii=False, indent=2))
        return target
    if args.include_data and not args.confirm_private_data:
        raise ValueError("复制现有数据须明确提供 --confirm-private-data；日常使用打包.bat 完成确认")
    for port in (args.port, 8036):
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                raise RuntimeError("系统或助手通道仍在运行，请确认任务结束并关闭两个窗口后再打包")
        except (ConnectionRefusedError, TimeoutError, OSError):
            pass
    output.mkdir(parents=True, exist_ok=True)
    target.mkdir()
    print(f"正在生成：{target}", flush=True)
    try:
        build = copy_sources(root, target, version)
        if args.include_data:
            copy_private_data(root, target, include_api=args.include_api_config,
                              data_dir=Path(args.data_dir) if args.data_dir else None)
        else:
            (target / "user_data").mkdir()
        runtime = {"included": not args.skip_runtime}
        if not args.skip_runtime:
            print("复制已准备好的 Python 和本地模型，不下载依赖。", flush=True)
            runtime.update(runtime_identity(root))
            copy_runtime(root / "runtime" / "python", target)
            runtime["extras"] = copy_runtime_extras(root, target)
        manifest = build_identity(root, version=version, package_type="private_portable" if args.include_data else "portable")
        manifest.update({"build_id": build["build_id"], "data": {"included": args.include_data, "api_profiles_included": args.include_api_config}, "runtime": runtime})
        (target / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
        manifest["package_stats"] = _dir_stats(target)
        (target / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"打包完成：{target}", flush=True)
        return target
    except BaseException:
        # Preserve diagnostics and the unfinished output; never erase existing deliveries.
        (target / "打包未完成.txt").write_text("本目录打包失败，不是可交付版本。源数据保持原样。\n", encoding="utf-8")
        raise


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="生成便携文件夹，默认不携带真实数据，不下载依赖")
    parser.add_argument("--source-dir", default=str(PROJECT_ROOT))
    parser.add_argument("--output-dir")
    parser.add_argument("--include-data", action="store_true")
    parser.add_argument("--include-api-config", action="store_true")
    parser.add_argument("--confirm-private-data", action="store_true")
    parser.add_argument("--data-dir")
    parser.add_argument("--skip-runtime", action="store_true", help="仅供合成目录检查；不能交付")
    parser.add_argument("--port", type=int, default=int(os.environ.get("API_PORT", "8035")))
    parser.add_argument("--plan", action="store_true", help="只显示版本、范围和预计目录，不生成包")
    parser.add_argument("--check", action="store_true", help="只检查本地资源和运行依赖，不生成包")
    try:
        args = parser.parse_args(argv)
        if args.check:
            check_sources(Path(args.source_dir).resolve())
        else:
            build_package(args)
        return 0
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        print(f"打包未完成：{exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
