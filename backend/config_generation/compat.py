from __future__ import annotations

from collections.abc import Callable
from typing import Any

from .orchestration import ConfigGenerationOrchestrator
from .policy import build_config_generation_policy


def allocate_grading_config_scores(
    structure_payload: dict[str, Any],
    confirmed_blocks: list[dict[str, Any]],
    doc_text: str,
    report: Any = None,
    q_images: dict[str, Any] | None = None,
    *,
    checkpoint: Callable[[dict[str, Any]], None] | None = None,
    score_rubric: Callable[[dict[str, Any], list[dict[str, Any]]], bool] | None = None,
) -> dict[str, Any]:
    """Allocate whole-paper scores over a fixed rubric structure."""

    return ConfigGenerationOrchestrator(
        build_config_generation_policy(preserve_scores=score_rubric is not None),
        report=report,
    ).allocate_scores_for_structure(
        structure_payload,
        confirmed_blocks,
        doc_text,
        q_images=q_images,
        checkpoint=checkpoint,
        score_rubric=score_rubric,
    )
