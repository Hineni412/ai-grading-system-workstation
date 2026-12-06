"""Run the invariant audit against this checkout with synthetic local data."""
from __future__ import annotations

import gc
import os
import socket
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(HERE))

import path_manager
from integration.data_generation import reset_commit_generations


def reject_network(*_args, **_kwargs):
    raise AssertionError("Invariant probes must not open network connections")


def main() -> None:
    from check_grading import check_grading
    from check_model_and_build import check_model_and_build
    from check_training import check_training

    with TemporaryDirectory(prefix="SYN-invariants-") as directory:
        root = Path(directory)
        paths = path_manager.PathManager()
        paths._data_root = root / "data"
        paths._logs_root = root / "logs"
        paths._api_profiles_path = root / "config" / "profiles.json"
        paths._ops_state_dir = root / "ops"
        with (
            patch.object(path_manager, "_instance", paths),
            patch.dict(os.environ, {"AI_GRADING_DATA_DIR": str(paths.data_root)}),
            patch.object(socket.socket, "connect", reject_network),
            patch.object(socket.socket, "connect_ex", reject_network),
        ):
            paths.ensure_directories()
            try:
                check_grading(root / "grading")
                check_training(root / "training")
                check_model_and_build(root / "local")
            finally:
                reset_commit_generations()
                gc.collect()


if __name__ == "__main__":
    main()
