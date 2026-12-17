from __future__ import annotations

import json
import os
from pathlib import Path

from backend.answer_regions.answer_region_geometry import answer_regions_with_template_source_sizes
from backend.llm.api_profiles import get_api_profile_store, resolve_profile_for_task
from backend.repositories.access import GradingRepositoryAccess, as_grading_repositories
from backend.scan_grading.grading_run_identity import AGENT_MODEL, grading_config_fingerprint
from path_manager import resolve_stored_file_path


def session_grading_config_fingerprint(
    *,
    db: GradingRepositoryAccess,
    data_root: Path,
    session_id: int,
    grading_mode: str,
    grading_model: str | None = None,
    external_agent: bool = False,
) -> str:
    db = as_grading_repositories(db)
    session = db.sessions.get_grading_session(int(session_id))
    if session is None:
        raise ValueError("grading session was not found")
    rubric_path = resolve_stored_file_path(
        session.get("rubric_path"),
        data_root=Path(data_root),
    )
    answer_key_path = resolve_stored_file_path(
        session.get("answer_key_path"),
        data_root=Path(data_root),
    )
    rubric = _read_object(rubric_path, "rubric")
    answer_key = _read_object(answer_key_path, "answer key")
    regions = answer_regions_with_template_source_sizes(
        db,
        int(session_id),
        data_root=Path(data_root),
    )
    profile = {} if external_agent else resolve_profile_for_task(get_api_profile_store(), "grading")
    model = grading_model or profile.get("grading_model") or os.getenv("LLM_GRADING_MODEL") or "gpt-4o"
    return grading_config_fingerprint(
        rubric=rubric,
        answer_key=answer_key,
        answer_regions=regions,
        grading_mode=(
            grading_mode
            if grading_mode in {"ai", "hybrid_batch", "full_paper"}
            else "ai"
        ),
        grading_model=AGENT_MODEL if external_agent else model,
        external_agent=external_agent,
        reasoning_effort=profile.get("reasoning_effort"),
    )


def _read_object(path: Path, label: str) -> dict:
    try:
        payload = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"{label} is unavailable") from exc
    if not isinstance(payload, dict):
        raise ValueError(f"{label} must contain an object")
    return payload
