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
    - 迁移失败时停止并提示回滚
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

# ── 日志 ──────────────────────────────────────────────

_LOG_FORMAT = "%(asctime)s [%(levelname)s] %(message)s"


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


def _should_skip(rel_path: Path) -> bool:
    for part in rel_path.parts:
        if part in _SKIP_DIRS:
            return True
    if rel_path.suffix.lower() in _SKIP_EXTENSIONS:
        return True
    return False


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
        raise RuntimeError("受控迁移没有返回有效结果；数据库状态需核对") from exc
    if not isinstance(result, dict) or result.get("status") not in {
        "current", "applied", "rolled_back", "failed",
    }:
        raise RuntimeError("受控迁移结果无效；数据库状态需核对")
    if completed.returncode != 0 and result["status"] in {"current", "applied"}:
        raise RuntimeError("受控迁移执行异常；数据库状态需核对")
    return result


# ── 核心逻辑 ──────────────────────────────────────────

def _apply_update(
    update_dir: Path,
    target_dir: Path,
    *,
    dry_run: bool = False,
) -> dict:
    """执行增量更新。

    Args:
        update_dir: 更新包目录
        target_dir: 工作机项目根目录
        dry_run: 只检查，不实际操作

    Returns:
        dict with result details
    """
    logger = _get_logger(target_dir)
    result = {
        "success": False,
        "old_version": "unknown",
        "new_version": "unknown",
        "code_backup_dir": None,
        "data_backup_zip": None,
        "files_updated": 0,
        "migrations_applied": 0,
        "migration_status": "not_started",
        "error": None,
    }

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

    new_version = manifest.get("app_version", "unknown")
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

    if manifest.get("format_version") == 2:
        payload_version = app_dir / "VERSION"
        if not payload_version.is_file() or payload_version.read_text(encoding="utf-8").strip() != new_version:
            raise ValueError("程序 VERSION 与更新清单不一致，未开始替换")
        stable = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)$")
        old_match, new_match = stable.fullmatch(result["old_version"]), stable.fullmatch(new_version)
        if old_match and new_match and tuple(map(int, new_match.groups())) <= tuple(map(int, old_match.groups())):
            raise ValueError("更新版本必须高于当前版本；回退请使用受保护的恢复流程")

    protected = {"user_data", "backups", "logs", "output", ".git", ".env"}
    for item in app_dir.rglob("*"):
        if item.is_file():
            rel = item.relative_to(app_dir)
            if rel.parts[0].lower() in protected or rel.name.startswith("api_profiles.json"):
                raise ValueError(f"更新包意外包含持久数据或密钥路径，未覆盖目标：{rel}")
    if not dry_run:
        try:
            with socket.create_connection(("127.0.0.1", int(os.environ.get("API_PORT", "8035"))), timeout=0.4):
                raise ValueError("系统仍在运行，请确认业务任务结束并关闭后更新")
        except (OSError, TimeoutError):
            pass
    runtime_update = (app_dir / "runtime" / "python" / "python.exe").is_file()
    if runtime_update and Path(sys.executable).resolve().is_relative_to((target_dir / "runtime" / "python").resolve()):
        raise ValueError("请使用更新包内的 更新.bat，不能替换正在执行更新的 Python")
    runtime_directories = [f"runtime/{name}" for name in ("python", "models", "tectonic", "powershell") if (app_dir / "runtime" / name).is_dir()]

    logger.info(
        "开始更新: %s -> %s (目标: %s)",
        result["old_version"], new_version, target_dir,
    )

    if dry_run:
        logger.info("[DRY-RUN] 模式，不会修改任何文件")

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

        code_backup.mkdir(parents=True, exist_ok=True)
        result["code_backup_dir"] = str(code_backup)

        for directory in ("migrations", "update_tools", *runtime_directories):
            source = target_dir / directory
            if source.is_dir():
                shutil.copytree(source, code_backup / directory)
        for item in sorted(app_dir.rglob("*")):
            if not item.is_file():
                continue
            rel = item.relative_to(app_dir)
            if _should_skip(rel):
                continue
            if any(rel.is_relative_to(Path(directory)) for directory in runtime_directories):
                continue
            if rel.as_posix() == "config/app_config.yaml" and (target_dir / rel).exists():
                continue
            current_file = target_dir / rel
            if current_file.exists():
                dest = code_backup / rel
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(current_file, dest)

        logger.info("代码备份到: %s", code_backup)
        receipt = {"migration_status": "not_started", "runtime_directories": runtime_directories,
                   "added_files": [item.relative_to(app_dir).as_posix() for item in app_dir.rglob("*") if item.is_file() and not (target_dir / item.relative_to(app_dir)).exists()]}
        (code_backup / "update_receipt.json").write_text(json.dumps(receipt, ensure_ascii=False), encoding="utf-8")
        for directory in runtime_directories:
            destination = target_dir / directory
            if not destination.resolve().is_relative_to(target_dir.resolve()):
                raise ValueError("运行环境目录指向目标之外，未替换")
            if destination.exists():
                shutil.rmtree(destination)

    # ── 4. 复制新代码 ──
    if not dry_run:
        logger.info("复制新代码...")

    files_updated = 0
    for item in sorted(app_dir.rglob("*")):
        if not item.is_file():
            continue
        rel = item.relative_to(app_dir)
        if _should_skip(rel):
            continue
        if rel.as_posix() == "config/app_config.yaml" and (target_dir / rel).exists():
            continue
        dest = target_dir / rel
        if dry_run:
            action = "覆盖" if dest.exists() else "新增"
            logger.info("[DRY-RUN] %s: %s", action, rel)
        else:
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(item, dest)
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

    # ── 5. 执行数据库迁移 ──
    if not dry_run:
        logger.info("通过受控维护执行数据库迁移...")
        receipt["migration_status"] = "unknown"
        (code_backup / "update_receipt.json").write_text(json.dumps(receipt, ensure_ascii=False), encoding="utf-8")
        try:
            migration = _run_protected_migrations(target_dir)
            result["migration_status"] = migration["status"]
            receipt["migration_status"] = migration["status"]
            (code_backup / "update_receipt.json").write_text(json.dumps(receipt, ensure_ascii=False), encoding="utf-8")
            result["migrations_applied"] = int(migration.get("migrations_applied", 0))
            result["data_backup_zip"] = migration.get("backup_path")
            if migration["status"] == "rolled_back":
                result["error"] = (
                    "数据库迁移失败，受控维护已回退本次数据库变更。\n"
                    f"代码已更新，可从此备份回滚: {result['code_backup_dir']}"
                )
            elif migration["status"] == "failed":
                result["error"] = (
                    "数据库迁移失败，自动回退未通过校验，请保持应用关闭。\n"
                    f"操作编号: {migration.get('operation_id')}\n"
                    f"代码备份: {result['code_backup_dir']}"
                )
            else:
                logger.info("数据库迁移完成，共 %d 个", result["migrations_applied"])
        except Exception as exc:
            logger.error("数据库迁移异常: %s", exc)
            result["migration_status"] = "unknown"
            result["error"] = (
                f"数据库迁移异常: {exc}\n"
                f"受控维护保留了操作状态，请保持应用关闭并核对。\n"
                f"代码备份: {result['code_backup_dir']}"
            )
    else:
        logger.info("[DRY-RUN] 将执行数据库迁移")

    if not result.get("error"):
        result["success"] = True
        logger.info(
            "更新完成: %s -> %s, 更新 %d 个文件, 迁移 %d 个",
            result["old_version"], new_version,
            files_updated, result["migrations_applied"],
        )

    return result


def apply_update(update_dir: Path, target_dir: Path, *, dry_run: bool = False) -> dict:
    update_dir, target_dir = update_dir.resolve(), target_dir.resolve()
    if update_dir == target_dir or update_dir.is_relative_to(target_dir):
        return {"success": False, "error": "更新包必须放在原安装文件夹之外，未执行更新"}
    before_backups = set(target_dir.glob("app_backup_*"))
    try:
        return _apply_update(update_dir, target_dir, dry_run=dry_run)
    except (OSError, ValueError, RuntimeError) as exc:
        for backup in set(target_dir.glob("app_backup_*")) - before_backups:
            receipt_path = backup / "update_receipt.json"
            if receipt_path.is_file():
                receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
                if receipt.get("migration_status") == "not_started":
                    try:
                        recovery = rollback(target_dir, backup.name)
                    except (OSError, ValueError, RuntimeError) as recovery_error:
                        return {"success": False, "code_backup_dir": str(backup), "migration_status": "not_started",
                                "error": f"程序复制未完成：{exc}；自动回退未完成：{recovery_error}。请保持关闭并保留备份。"}
                    if recovery["success"]:
                        return {"success": False, "code_backup_dir": str(backup), "migration_status": "not_started",
                                "error": f"程序复制未完成：{exc}。已恢复原程序，业务数据未改动。"}
        return {"success": False, "error": f"更新未完成：{exc}。保留已有代码备份；不要用初始数据覆盖当前数据。"}


# ── 回滚 ──────────────────────────────────────────────

def rollback(target_dir: Path, backup_name: str | None = None) -> dict:
    """回滚到上一个代码备份。"""
    logger = _get_logger(target_dir)
    result = {"success": False, "error": None, "restored_from": None}

    # 查找最新的 app_backup
    if backup_name:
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
    if not backup_dir.resolve().is_relative_to(target_dir.resolve()):
        result["error"] = "代码备份必须位于目标文件夹内"
        return result
    receipt_path = backup_dir / "update_receipt.json"
    receipt = json.loads(receipt_path.read_text(encoding="utf-8")) if receipt_path.is_file() else {}
    if receipt.get("runtime_directories") and Path(sys.executable).resolve().is_relative_to((target_dir / "runtime" / "python").resolve()):
        result["error"] = "请从原更新包的 回退.bat 执行，不能替换正在运行回退工具的 Python"
        return result
    if receipt.get("migration_status") in {"applied", "failed", "unknown"}:
        result["error"] = "数据库已经迁移或状态待核对，未恢复旧数据或旧程序。请保留最新数据，通过受保护维护核对恢复。"
        return result

    logger.info("开始回滚，从备份: %s", backup_dir.name)
    result["restored_from"] = str(backup_dir)

    for directory in ("migrations", "update_tools", *receipt.get("runtime_directories", [])):
        source = backup_dir / directory
        destination = target_dir / directory
        if not destination.resolve().is_relative_to(target_dir.resolve()):
            raise ValueError("恢复目标指向安装目录之外")
        if destination.exists() and (source.is_dir() or directory in receipt.get("runtime_directories", [])):
            shutil.rmtree(destination)
        if source.is_dir():
            shutil.copytree(source, destination)

    for name in receipt.get("added_files", []):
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
        if rel.parts[0] in {"migrations", "update_tools"} or rel.name == "update_receipt.json" or any(rel.is_relative_to(Path(directory)) for directory in receipt.get("runtime_directories", [])):
            continue
        dest = target_dir / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(item, dest)
        count += 1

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

        # 列出可用备份
        backups = sorted(
            [d for d in target.iterdir()
             if d.is_dir() and d.name.startswith("app_backup_")],
            key=lambda d: d.stat().st_mtime,
            reverse=True,
        )
        if not backups:
            print("\n  未找到任何代码备份。")
            return 1

        print("\n  可用的代码备份:")
        for i, b in enumerate(backups, 1):
            mtime = datetime.fromtimestamp(b.stat().st_mtime).strftime("%Y-%m-%d %H:%M:%S")
            print(f"    {i}. {b.name}  ({mtime})")

        r = rollback(target, args.backup_name)
        if r["success"]:
            print(f"\n  [OK] 已从 {Path(r['restored_from']).name} 恢复代码")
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
        print(f"  模式:   DRY-RUN（不修改文件）")

    r = apply_update(update_dir, target, dry_run=args.dry_run)

    print(f"\n  {'─' * 56}")
    print(f"  版本变更:   {r.get('old_version', 'unknown')} -> {r.get('new_version', 'unknown')}")
    print(f"  更新文件:   {r.get('files_updated', 0)} 个")
    print(f"  数据库迁移: {r.get('migrations_applied', 0)} 个")

    if r.get("code_backup_dir"):
        print(f"  代码备份:   {Path(r['code_backup_dir']).name}")
    if r.get("data_backup_zip"):
        print(f"  数据备份:   {Path(r['data_backup_zip']).name}")

    if r.get("error"):
        print(f"\n  [ERROR] {r['error']}")
        print(f"\n  回滚方法:")
        print(f"  python update_tools/apply_update.py --rollback")
        return 1

    if r["success"] and not args.dry_run:
        print(f"\n  [OK] 更新完成!")
    elif args.dry_run:
        print(f"\n  [DRY-RUN] 以上操作将在实际更新时执行")

    print("\n" + "=" * 60)
    return 0


if __name__ == "__main__":
    sys.exit(main())
