from __future__ import annotations

from pathlib import Path

from path_manager import current_data_root


def project_data_root(project_root: Path | None = None) -> Path:
    if project_root is not None:
        return project_root / "data"
    return current_data_root()


def question_bank_db_path(project_root: Path | None = None) -> Path:
    data_root = project_root / "user_data" if project_root is not None else current_data_root()
    return data_root / "databases" / "question_bank.db"
