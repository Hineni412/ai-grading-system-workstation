"""增量更新应用工具 — 在工作机上执行更新包。

用法:
    python update_tools/apply_update.py <更新包目录> [目标目录]
    python update_tools/apply_update.py <更新包目录> [目标目录] --dry-run
    python update_tools/apply_update.py --rollback [目标目录]

执行流程:
    1. 读取 update_manifest.json 验证更新包
    2. 备份当前代码、迁移和更新工具
    3. 从更新包复制代码、迁移和更新工具
    4. 通过受控离线维护协调器执行数据库迁移
    5. 输出更新结果

安全规则:
    - 不覆盖 user_data/databases/
    - 不覆盖 user_data/exams/
    - 不删除任何用户数据
    - 根据数据库结果说明可用的程序回退方式
    - 所有操作写入 logs/backup.log
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import re
import shutil
import socket
import subprocess
import sys
from datetime import datetime
from pathlib import Path

# 确保必要路径在 sys.path
_SCRIPT_DIR = Path(__file__).resolve().parent
_PROJECT_ROOT = _SCRIPT_DIR.parent
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))
if not (_PROJECT_ROOT / "backend").is_dir() and (_PROJECT_ROOT / "app" / "backend").is_dir():
    sys.path.insert(0, str(_PROJECT_ROOT / "app"))

from backend.ops.lock import OpsLockBusy, OpsOperationLock
from update_tools.application_build import (
    BUILD_MANIFEST,
    PENDING_UPDATE,
    PROGRAM_STATE_DIR,
    program_fingerprints,
    validate_build,
)

# ── 日志 ──────────────────────────────────────────────

_LOG_FORMAT = "%(asctime)s [%(levelname)s] %(message)s"

_DATABASE_ROLLBACK_BLOCKS = {
    "applied": "数据库已升级。",
    "failed": "数据库升级失败，自动恢复未通过校验。",
    "unknown": "数据库状态待核对。",
}
_DATABASE_MESSAGES = {
    "not_started": "本次未开始数据库升级。",
    "current": "数据库无需升级。",
    "rolled_back": "数据库升级失败，已回退到升级前的状态。",
    **_DATABASE_ROLLBACK_BLOCKS,
}
_CHECK_WITH_MAINTENANCE = "请保留当前数据和备份，由受保护维护核对。"


def _get_logger(target_dir: Path) -> logging.Logger:
    logger = logging.getLogger("apply_update")
    if not logger.handlers:
        logger.setLevel(logging.DEBUG)
        log_dir = target_dir / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        fh = logging.FileHandler(log_dir / "backup.log", encoding="utf-8")
        fh.setLevel(logging.DEBUG)
        fh.setFormatter(logging.Formatter(_LOG_FORMAT))
        logger.addHandler(fh)
        ch = logging.StreamHandler()
        ch.setLevel(logging.INFO)
        ch.setFormatter(logging.Formatter(_LOG_FORMAT))
        logger.addHandler(ch)
    return logger


# ── 排除规则 ──────────────────────────────────────────

_SKIP_DIRS = {"__pycache__", ".git", ".venv", ".mypy_cache"}
_SKIP_EXTENSIONS = {".pyc", ".pyo", ".tmp", ".log"}
_RUNTIME_DIRECTORIES = tuple(f"runtime/{name}" for name in ("python", "models", "tectonic", "powershell"))
_WHOLE_DIRECTORIES = ("migrations", "update_tools")
_FRONTEND_DIST = "frontend/dist"
_LAUNCHER = "运行.bat"
_BACKUP_NAME = re.compile(r"app_backup_[A-Za-z0-9._-]+")


def _should_skip(rel_path: Path) -> bool:
    for part in rel_path.parts:
        if part in _SKIP_DIRS:
            return True
    if rel_path.suffix.lower() in _SKIP_EXTENSIONS:
        return True
    return False


def _read_update_receipt(backup_dir: Path) -> dict:
    try:
        receipt = json.loads((backup_dir / "update_receipt.json").read_text(encoding="utf-8"))
    except FileNotFoundError:
        # 旧版程序备份没有更新回执。
        return {}
    except (OSError, ValueError):
        return {"migration_status": "unknown"}
    if not isinstance(receipt, dict):
        return {"migration_status": "unknown"}
    status = receipt.get("migration_status")
    if not isinstance(status, str) or status not in _DATABASE_MESSAGES:
        receipt["migration_status"] = "unknown"
    return receipt


def _read_pending_update(target: Path) -> dict | None:
    try:
        pending = json.loads((target / PENDING_UPDATE).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        raise ValueError("更新或回退记录无法读取。" + _CHECK_WITH_MAINTENANCE) from exc
    if (not isinstance(pending, dict) or pending.get("action") not in ("update", "rollback")
            or not isinstance(pending.get("backup"), str) or not _BACKUP_NAME.fullmatch(pending["backup"])):
        raise ValueError("更新或回退记录无效。" + _CHECK_WITH_MAINTENANCE)
    return pending


def _write_update_record(path: Path, contents: dict) -> None:
    staged = path.with_suffix(".tmp")
    with staged.open("w", encoding="utf-8") as handle:
        json.dump(contents, handle, ensure_ascii=False)
        handle.flush()
        os.fsync(handle.fileno())
    staged.replace(path)


def _require_stopped() -> None:
    try:
        with socket.create_connection(("127.0.0.1", int(os.environ.get("API_PORT", "8035"))), timeout=0.4):
            raise ValueError("系统仍在运行，请确认业务任务结束并关闭后再操作")
    except OSError:
        pass


def _run_protected_migrations(target_dir: Path) -> dict:
    interpreter = target_dir / "runtime" / "python" / "python.exe"
    from path_manager import _load_yaml_simple
    config = _load_yaml_simple(target_dir / "config" / "app_config.yaml")
    def configured(key: str, default: str) -> str:
        value = Path(config.get(key, default))
        return str(value if value.is_absolute() else (target_dir / value).resolve())
    environment = os.environ.copy()
    for key in ("AI_GRADING_WORKTREE_DATA_DIR", "AI_GRADING_DATA_DIR", "AI_GRADING_OPS_STATE_DIR", "AI_GRADING_API_PROFILES_PATH", "AI_GRADING_TAXONOMY_STATE_PATH"):
        environment.pop(key, None)
    environment.update({"AI_GRADING_WORKTREE_DATA_DIR": configured("DATA_DIR", "user_data"),
                        "AI_GRADING_DATA_DIR": configured("DATA_DIR", "user_data"),
                        "AI_GRADING_OPS_STATE_DIR": configured("OPS_STATE_DIR", "user_data/runtime_state/ops"), "PYTHONUTF8": "1"})
    completed = subprocess.run(
        [
            str(interpreter if interpreter.is_file() else Path(sys.executable)),
            str(target_dir / "tools" / "run_project_module.py"),
            "backend.ops.offline", "--apply-confirmed-migrations",
        ],
        cwd=target_dir,
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=environment,
    )
    try:
        result = json.loads(completed.stdout.strip())
    except ValueError as exc:
        raise RuntimeError("受保护维护没有返回有效结果") from exc
    if not isinstance(result, dict) or result.get("status") not in {
        "current", "applied", "rolled_back", "failed",
    }:
        raise RuntimeError("受保护维护返回了无效结果")
    if completed.returncode != 0 and result["status"] in {"current", "applied"}:
        raise RuntimeError("受保护维护执行异常")
    return result


# ── 核心逻辑 ──────────────────────────────────────────

def _apply_update(update_dir: Path, target_dir: Path, *, dry_run: bool, result: dict) -> dict:
    logger = _get_logger(target_dir)
    pending = _read_pending_update(target_dir)

    # ── 1. 验证更新包 ──
    manifest_path = update_dir / "update_manifest.json"
    if not manifest_path.exists():
        result["error"] = f"未找到 update_manifest.json: {manifest_path}"
        logger.error(result["error"])
        return result

    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except Exception as exc:
        result["error"] = f"读取 manifest 失败: {exc}"
        logger.error(result["error"])
        return result

    if not isinstance(manifest, dict):
        raise ValueError("更新清单无效，未开始替换")
    new_version = manifest.get("app_version", "unknown")
    if not isinstance(new_version, str):
        raise ValueError("更新版本无效，未开始替换")
    result["new_version"] = new_version

    # 获取当前版本
    old_version_file = target_dir / "VERSION"
    if old_version_file.exists():
        result["old_version"] = old_version_file.read_text(encoding="utf-8").strip()
    else:
        result["old_version"] = "0.0.0"

    app_dir = update_dir / "app"
    if not app_dir.exists():
        result["error"] = "更新包中缺少 app/ 目录"
        logger.error(result["error"])
        return result

    format_version = manifest.get("format_version", 1)
    if format_version not in (1, 2, 3):
        raise ValueError("更新清单格式不受支持，未开始替换")
    paired = format_version == 3
    if not paired and ((app_dir / BUILD_MANIFEST).exists() or (target_dir / BUILD_MANIFEST).exists()):
        raise ValueError("请使用带前后端配套清单的更新包，未开始替换")
    if format_version in (2, 3):
        payload_version = app_dir / "VERSION"
        if not payload_version.is_file() or payload_version.read_text(encoding="utf-8").strip() != new_version:
            raise ValueError("程序 VERSION 与更新清单不一致，未开始替换")
        stable = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)$")
        old_match, new_match = stable.fullmatch(result["old_version"]), stable.fullmatch(new_version)
        if not pending and old_match and new_match and tuple(map(int, new_match.groups())) <= tuple(map(int, old_match.groups())):
            raise ValueError("更新版本必须高于当前版本；回退请使用受保护的恢复流程")

    protected = {"user_data", "data", "backups", "logs", "output", ".git", PROGRAM_STATE_DIR}
    payload_files = sorted(item.relative_to(app_dir) for item in app_dir.rglob("*") if item.is_file())
    for rel in payload_files:
        if rel.parts[0].lower() in protected or rel.name.lower().startswith(("api_profiles.json", ".env")):
            raise ValueError(f"更新包意外包含持久数据或密钥路径，未覆盖目标：{rel}")
    payload_files = [rel for rel in payload_files if not _should_skip(rel)]
    if paired:
        build_id = manifest.get("build_id")
        if not isinstance(build_id, str):
            raise ValueError("更新包缺少构建编号，未开始替换")
        build = validate_build(app_dir, expected_build_id=build_id)
        program = build["program_files"]
        if _LAUNCHER not in program or not all((update_dir / directory).is_dir() for directory in _WHOLE_DIRECTORIES):
            raise ValueError("更新包缺少配套启动入口、迁移或更新工具")
        if program_fingerprints(update_dir) != {
            name: digest for name, digest in program.items()
            if name.startswith(("migrations/", "update_tools/"))
        }:
            raise ValueError("更新包附带的迁移或更新工具与程序构建不一致")
    if pending:
        backup = target_dir / pending["backup"]
        receipt = _read_update_receipt(backup) if backup.resolve() == backup else {}
        status = receipt.get("migration_status")
        if (paired and pending["action"] == "update" and status in {"current", "applied"}
                and receipt.get("updated_build_id") == build_id):
            validate_build(target_dir, expected_build_id=build_id)
            if not dry_run:
                _require_stopped()
                (target_dir / PENDING_UPDATE).unlink()
            result.update(success=True, program_status="verified", migration_status=status,
                          migrations_applied=receipt.get("migrations_applied", 0), code_backup_dir=str(backup))
            return result
        raise ValueError(f"上次更新或回退尚未完成（{pending['backup']}）。请先使用原更新包的 回退.bat 或按回执处理。")
    if not dry_run:
        _require_stopped()
    runtime_update = (app_dir / "runtime" / "python" / "python.exe").is_file()
    if runtime_update and Path(sys.executable).resolve().is_relative_to((target_dir / "runtime" / "python").resolve()):
        raise ValueError("请使用更新包内的 更新.bat，不能替换正在执行更新的 Python")
    runtime_directories = [name for name in _RUNTIME_DIRECTORIES if (app_dir / name).is_dir()]
    app_directories = [*runtime_directories, _FRONTEND_DIST] if paired else runtime_directories

    logger.info(
        "开始更新: %s -> %s (目标: %s)",
        result["old_version"], new_version, target_dir,
    )

    if dry_run:
        logger.info("[DRY-RUN] 只预览程序更换范围")

    # ── 3. 备份当前代码 ──
    if not dry_run:
        logger.info("备份当前代码、迁移和更新工具...")
        backup_name = "app_backup_" + re.sub(r"[^A-Za-z0-9._-]", "_", result["old_version"])
        code_backup = target_dir / backup_name
        # 如果已有同名备份，加时间戳
        if code_backup.exists():
            ts = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
            backup_name += "_" + ts
            code_backup = target_dir / backup_name

        code_backup.mkdir()
        for directory in (*_WHOLE_DIRECTORIES, *app_directories):
            source = target_dir / directory
            if not source.resolve().is_relative_to(target_dir):
                raise ValueError("程序目录指向目标之外，未替换")
            if source.is_dir():
                shutil.copytree(source, code_backup / directory)
        for rel in payload_files:
            if any(rel.is_relative_to(Path(directory)) for directory in app_directories):
                continue
            if rel.as_posix() == "config/app_config.yaml" and (target_dir / rel).exists():
                continue
            current_file = target_dir / rel
            if current_file.exists():
                dest = code_backup / rel
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(current_file, dest)

        receipt = {"migration_status": "not_started", "runtime_directories": runtime_directories,
                   "added_files": [rel.as_posix() for rel in payload_files if not (target_dir / rel).exists()]}
        if paired:
            receipt.update(paired_build=True, updated_build_id=build_id)
        receipt_path = code_backup / "update_receipt.json"
        _write_update_record(receipt_path, receipt)
        _require_stopped()
        if paired:
            _write_update_record(target_dir / PENDING_UPDATE, {"backup": code_backup.name, "action": "update"})
        result["code_backup_dir"] = str(code_backup)
        result["program_status"] = "copying"
        logger.info("代码备份到: %s", code_backup)
        if paired:
            # 先安装带中断检查的入口，旧便携包也能在替换期间停止启动。
            staged_launcher = (target_dir / PENDING_UPDATE).with_name("launcher.tmp")
            shutil.copy2(app_dir / _LAUNCHER, staged_launcher)
            staged_launcher.replace(target_dir / _LAUNCHER)
        for directory in app_directories:
            destination = target_dir / directory
            if not destination.resolve().is_relative_to(target_dir.resolve()):
                raise ValueError("运行环境目录指向目标之外，未替换")
            if destination.exists():
                shutil.rmtree(destination)

    # ── 4. 复制新代码 ──
    if not dry_run:
        logger.info("复制新代码...")

    files_updated = 0
    for rel in payload_files:
        if paired and not dry_run and rel.as_posix() == _LAUNCHER:
            files_updated += 1
            continue
        if rel.as_posix() == "config/app_config.yaml" and (target_dir / rel).exists():
            continue
        dest = target_dir / rel
        if dry_run:
            action = "覆盖" if dest.exists() else "新增"
            logger.info("[DRY-RUN] %s: %s", action, rel)
        else:
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(app_dir / rel, dest)
        files_updated += 1

    result["files_updated"] = files_updated
    logger.info("%s %d 个代码文件", "将更新" if dry_run else "已更新", files_updated)

    # 复制 migrations/
    migrations_src = update_dir / "migrations"
    if migrations_src.exists():
        if dry_run:
            logger.info("[DRY-RUN] 将复制 migrations/ 目录")
        else:
            migrations_dst = target_dir / "migrations"
            if not migrations_dst.resolve().is_relative_to(target_dir.resolve()):
                raise ValueError("迁移目录指向目标之外")
            if migrations_dst.exists():
                shutil.rmtree(migrations_dst)
            shutil.copytree(
                migrations_src, migrations_dst,
                ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
            )
            logger.info("已复制 migrations/ 目录")

    # 复制 update_tools/（使用更新包中的更新工具覆盖旧版）
    ut_src = update_dir / "update_tools"
    if ut_src.exists():
        if dry_run:
            logger.info("[DRY-RUN] 将更新 update_tools/ 目录")
        else:
            ut_dst = target_dir / "update_tools"
            if not ut_dst.resolve().is_relative_to(target_dir.resolve()):
                raise ValueError("更新工具目录指向目标之外")
            if ut_dst.exists():
                shutil.rmtree(ut_dst)
            shutil.copytree(
                ut_src, ut_dst,
                ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
            )
            logger.info("已更新 update_tools/ 目录")

    if dry_run:
        result["success"] = True
        return result

    # ── 5. 执行数据库迁移 ──
    if paired:
        validate_build(target_dir, expected_build_id=build_id)
    result["program_status"] = "copied"
    logger.info("通过受保护维护检查数据库升级...")
    receipt["migration_status"] = "unknown"
    _write_update_record(receipt_path, receipt)
    result["migration_status"] = "unknown"
    try:
        migration = _run_protected_migrations(target_dir)
        count = int(migration.get("migrations_applied", 0))
    except Exception as exc:
        logger.debug("数据库迁移异常: %s", exc)
        result["error"] = str(exc)
        return result

    status = migration["status"]
    result.update(
        migration_status=status,
        migrations_applied=count,
        data_backup_zip=migration.get("backup_path"),
        operation_id=migration.get("operation_id"),
    )
    receipt.update(migration_status=status, migrations_applied=count)
    try:
        _write_update_record(receipt_path, receipt)
    except OSError as exc:
        result["receipt_migration_status"] = _read_update_receipt(code_backup).get("migration_status", "unknown")
        result["error"] = f"保存更新回执失败（{exc}）"
        logger.debug(result["error"])
        return result

    if status in {"current", "applied"}:
        if paired:
            try:
                (target_dir / PENDING_UPDATE).unlink()
            except OSError as exc:
                result["error"] = f"无法结束程序更新记录（{exc}）"
                return result
        result["success"] = True
    else:
        result["error"] = _DATABASE_MESSAGES[status]
    logger.debug(
        "更新结果 %s -> %s：程序已复制 %d 个文件。%s",
        result["old_version"], result["new_version"], files_updated, _DATABASE_MESSAGES[status],
    )
    return result


def apply_update(update_dir: Path, target_dir: Path, *, dry_run: bool = False) -> dict:
    update_dir, target_dir = update_dir.resolve(), target_dir.resolve()
    result = {
        "success": False,
        "old_version": "unknown",
        "new_version": "unknown",
        "code_backup_dir": None,
        "data_backup_zip": None,
        "files_updated": 0,
        "migrations_applied": 0,
        "migration_status": "not_started",
        "program_status": "not_started",
        "error": None,
    }
    if update_dir == target_dir or update_dir.is_relative_to(target_dir):
        result["error"] = "更新包必须放在原安装文件夹之外"
        return result
    try:
        if dry_run:
            return _apply_update(update_dir, target_dir, dry_run=True, result=result)
        with OpsOperationLock(target_dir / PROGRAM_STATE_DIR, timeout_seconds=0).acquire():
            return _apply_with_recovery(update_dir, target_dir, result=result)
    except OpsLockBusy:
        result["error"] = "请结束应用或其他维护操作后再更新。"
    except (OSError, ValueError, RuntimeError) as exc:
        result["error"] = str(exc)
    return result


def _apply_with_recovery(update_dir: Path, target_dir: Path, *, result: dict) -> dict:
    try:
        return _apply_update(update_dir, target_dir, dry_run=False, result=result)
    except (OSError, ValueError, RuntimeError) as exc:
        if not result["code_backup_dir"]:
            result["error"] = str(exc)
            return result
        backup = Path(result["code_backup_dir"])
        phase = "程序复制未完成" if result["program_status"] == "copying" else "未能开始数据库升级"
        result["error"] = f"{phase}（{exc}）。"
        try:
            recovery = _rollback(target_dir, backup.name, before_migration=True)
        except (OSError, ValueError, RuntimeError) as recovery_error:
            recovery = {"success": False, "error": str(recovery_error)}
        if recovery.get("migration_status") in _DATABASE_ROLLBACK_BLOCKS:
            result["receipt_migration_status"] = recovery["migration_status"]
            return result
        if recovery["success"]:
            result["program_status"] = "restored"
            result["error"] += "已恢复原程序。"
        else:
            result["program_status"] = "restore_failed"
            result["error"] += f"自动回退未完成（{recovery['error']}）。"
        return result


# ── 回滚 ──────────────────────────────────────────────

def rollback(target_dir: Path, backup_name: str | None = None) -> dict:
    target_dir = target_dir.resolve()
    try:
        with OpsOperationLock(target_dir / PROGRAM_STATE_DIR, timeout_seconds=0).acquire():
            return _rollback(target_dir, backup_name)
    except OpsLockBusy:
        return {"success": False, "error": "请结束应用或其他维护操作后再回退。"}
    except (OSError, RuntimeError, ValueError) as exc:
        return {"success": False, "error": str(exc)}


def _rollback(target_dir: Path, backup_name: str | None, *, before_migration: bool = False) -> dict:
    """回滚到上一个代码备份。"""
    logger = _get_logger(target_dir)
    result = {"success": False, "error": None, "restored_from": None}

    pending = _read_pending_update(target_dir)
    if pending:
        if backup_name and backup_name != pending["backup"]:
            raise ValueError(f"请使用本次未完成操作的程序备份（{pending['backup']}）。")
        backup_name = pending["backup"]
    if backup_name:
        if not _BACKUP_NAME.fullmatch(backup_name):
            raise ValueError("程序备份名称无效")
        backup_dir = target_dir / backup_name
    else:
        backups = sorted(
            [d for d in target_dir.iterdir()
             if d.is_dir() and d.name.startswith("app_backup_")],
            key=lambda d: d.stat().st_mtime,
            reverse=True,
        )
        if not backups:
            result["error"] = "未找到任何代码备份（app_backup_* 目录）"
            logger.error(result["error"])
            return result
        backup_dir = backups[0]

    if not backup_dir.exists():
        result["error"] = f"备份目录不存在: {backup_dir}"
        logger.error(result["error"])
        return result
    if backup_dir.resolve() != backup_dir:
        result["error"] = "代码备份必须位于目标文件夹内"
        return result
    receipt = _read_update_receipt(backup_dir)
    status = receipt.get("migration_status")
    # 自动恢复只接受本次更新写入的未开始记录。手动入口保留旧版无回执备份。
    if before_migration and status != "not_started":
        status = "unknown"
    blocked = _DATABASE_ROLLBACK_BLOCKS.get(status)
    if blocked:
        result["migration_status"] = status
        result["error"] = f"{blocked} {_CHECK_WITH_MAINTENANCE}"
        return result
    runtime_directories = receipt.get("runtime_directories", [])
    if not isinstance(runtime_directories, list) or any(name not in _RUNTIME_DIRECTORIES for name in runtime_directories):
        raise ValueError("程序备份的运行环境清单无效")
    if runtime_directories and Path(sys.executable).resolve().is_relative_to((target_dir / "runtime" / "python").resolve()):
        result["error"] = "请从原更新包的 回退.bat 执行，不能替换正在运行回退工具的 Python"
        return result

    paired = receipt.get("paired_build") is True
    if not paired and (pending or (target_dir / BUILD_MANIFEST).exists()):
        raise ValueError("请使用包含配套前端成品的本次程序备份。")
    _require_stopped()
    if paired:
        _write_update_record(target_dir / PENDING_UPDATE, {"backup": backup_dir.name, "action": "rollback"})

    logger.info("开始回滚，从备份: %s", backup_dir.name)
    result["restored_from"] = str(backup_dir)

    directories = (*_WHOLE_DIRECTORIES, *runtime_directories)
    if paired:
        directories = (*directories, _FRONTEND_DIST)
    for directory in directories:
        source = backup_dir / directory
        destination = target_dir / directory
        if not destination.resolve().is_relative_to(target_dir.resolve()):
            raise ValueError("恢复目标指向安装目录之外")
        if destination.exists() and (paired or source.is_dir() or directory in runtime_directories):
            shutil.rmtree(destination)
        if source.is_dir():
            shutil.copytree(source, destination)

    added_files = receipt.get("added_files", [])
    for name in added_files:
        if paired and name == _LAUNCHER:
            continue
        destination = target_dir / name
        if not destination.resolve().is_relative_to(target_dir.resolve()) or Path(name).parts[0] in {"user_data", "backups", ".git"}:
            raise ValueError("恢复清单包含非程序路径")
        if destination.is_file():
            destination.unlink()

    # 复制备份文件回项目根
    count = 0
    for item in sorted(backup_dir.rglob("*")):
        if not item.is_file():
            continue
        rel = item.relative_to(backup_dir)
        if _should_skip(rel) or rel.name == "update_receipt.json" or any(rel.is_relative_to(Path(directory)) for directory in directories):
            continue
        if paired and rel.as_posix() == _LAUNCHER:
            continue
        dest = target_dir / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(item, dest)
        count += 1

    if paired:
        original_launcher = backup_dir / _LAUNCHER
        if original_launcher.is_file():
            staged_launcher = (target_dir / PENDING_UPDATE).with_name("launcher.tmp")
            shutil.copy2(original_launcher, staged_launcher)
            staged_launcher.replace(target_dir / _LAUNCHER)
        elif _LAUNCHER in added_files:
            (target_dir / _LAUNCHER).unlink(missing_ok=True)
        if (backup_dir / BUILD_MANIFEST).is_file():
            validate_build(target_dir)
        (target_dir / PENDING_UPDATE).unlink()
    logger.info("已从备份恢复 %d 个文件", count)
    result["success"] = True
    return result


# ── CLI ───────────────────────────────────────────────

def main() -> int:
    parser = argparse.ArgumentParser(
        description="AI 阅卷系统 — 增量更新应用工具",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "示例:\n"
            "  python update_tools/apply_update.py <更新包目录> <原安装目录>\n"
            "  python update_tools/apply_update.py <更新包目录> <原安装目录> --dry-run\n"
            "  python update_tools/apply_update.py --rollback --target-dir <原安装目录>\n"
            "  python update_tools/apply_update.py --rollback --target-dir <原安装目录> --backup-name <备份目录名>\n"
        ),
    )
    parser.add_argument(
        "update_dir",
        nargs="?",
        default=None,
        help="更新包目录路径",
    )
    parser.add_argument(
        "target_dir",
        nargs="?",
        default=None,
        help="工作机项目根目录（默认: 当前脚本的上级目录）",
    )
    parser.add_argument("--dry-run", action="store_true", help="只检查，不实际操作")
    parser.add_argument("--rollback", action="store_true", help="回滚到上一个代码备份")
    parser.add_argument("--backup-name", default=None, help="指定回滚的备份目录名")
    parser.add_argument("--target-dir", default=None, dest="target_override", help="明确指定更新或回退的目标文件夹")
    args = parser.parse_args()

    target_argument = args.target_override or args.target_dir or (args.update_dir if args.rollback else None)
    target = Path(target_argument).resolve() if target_argument else _PROJECT_ROOT

    print("=" * 60)

    if args.rollback:
        print("  AI 阅卷系统 — 代码回滚")
        print("=" * 60)

        # 列出备份，所选备份的回退资格由回退入口判断。
        backups = sorted(
            [d for d in target.iterdir()
             if d.is_dir() and d.name.startswith("app_backup_")],
            key=lambda d: d.stat().st_mtime,
            reverse=True,
        )
        if not backups:
            print("\n  未找到任何代码备份。")
            return 1

        print("\n  找到的代码备份:")
        for i, b in enumerate(backups, 1):
            mtime = datetime.fromtimestamp(b.stat().st_mtime).strftime("%Y-%m-%d %H:%M:%S")
            print(f"    {i}. {b.name}  ({mtime})")

        r = rollback(target, args.backup_name)
        if r["success"]:
            print(f"\n  [OK] 已从 {Path(r['restored_from']).name} 恢复程序。已保留当前业务数据。")
        else:
            print(f"\n  [ERROR] {r['error']}")
            return 1
        print("\n" + "=" * 60)
        return 0

    # 正常更新流程
    print("  AI 阅卷系统 — 应用增量更新")
    print("=" * 60)

    if not args.update_dir:
        print("\n  请指定更新包目录路径。")
        print("  用法: python update_tools/apply_update.py <更新包目录> [目标目录]")
        return 1

    update_dir = Path(args.update_dir).resolve()
    if not update_dir.exists():
        print(f"\n  [ERROR] 更新包目录不存在: {update_dir}")
        return 1

    print(f"\n  更新包: {update_dir}")
    print(f"  目标:   {target}")
    if args.dry_run:
        print("  模式:   预览程序更换范围")

    r = apply_update(update_dir, target, dry_run=args.dry_run)

    print(f"\n  {'─' * 56}")
    if r["new_version"] != "unknown":
        print(f"  更新包版本 {r['new_version']}（原安装版本 {r['old_version']}）")
    if args.dry_run and r["success"]:
        print(f"  本次预览列出 {r['files_updated']} 个待更换的程序文件。")
        print("  实际更新时会检查数据库是否需要升级。")
        return 0

    program = r["program_status"]
    if program == "not_started":
        print("  尚未更换程序。")
    elif program == "copied":
        print(f"  程序复制完成。本次复制 {r['files_updated']} 个更新包程序文件。")
    elif program == "verified":
        print("  已核对上次更新的程序和页面成品。")
    database_status = r["migration_status"]
    database_message = _DATABASE_MESSAGES[database_status]
    print(f"  {database_message}")
    if database_status == "applied":
        print(f"  共应用 {r['migrations_applied']} 项数据库迁移。")

    if r.get("code_backup_dir"):
        print(f"  代码备份 {Path(r['code_backup_dir']).name}")
    if r.get("data_backup_zip"):
        print(f"  数据备份 {Path(r['data_backup_zip']).name}")
    if r.get("operation_id"):
        print(f"  数据库维护操作编号 {r['operation_id']}")

    if r["error"] and r["error"] != database_message:
        print(f"\n  [ERROR] {r['error']}")

    rollback_status = r.get("receipt_migration_status", database_status)
    if _DATABASE_ROLLBACK_BLOCKS.get(rollback_status):
        if not r["success"]:
            print("  请保持应用关闭。")
        if "receipt_migration_status" in r:
            print("  当前回执无法确认可回退。")
        print(f"  当前不能直接回退程序。{_CHECK_WITH_MAINTENANCE}")
    elif r["code_backup_dir"] and program != "restored":
        if program == "restore_failed":
            print("  请保持应用关闭并保留备份。排除错误后，从原更新包双击 回退.bat 重试。")
        else:
            print("  如需回退程序，请关闭应用，再双击原更新包中的 回退.bat。")
        print("  回退只恢复程序和配套运行环境，保留当前业务数据。")

    if r["success"]:
        print("\n  [OK] 更新完成。请从原安装文件夹双击 运行.bat。")
    else:
        print("\n  [ERROR] 更新未完成。")
    print("\n" + "=" * 60)
    return 0 if r["success"] else 1


if __name__ == "__main__":
    sys.exit(main())
