from __future__ import annotations

from functools import partial

from .local_facts import (
    apply_local_question_facts,
    attach_reference_answer_images,
)
from .normalization import (
    force_payload_total_score,
    normalize_new_generated_config_payload,
    validate_generated_config,
    validate_image_semantic_inputs,
)
from .orchestration import ConfigGenerationPolicy
from .quality import refresh_generated_config_quality_warnings


def build_config_generation_policy(*, preserve_scores: bool = False) -> ConfigGenerationPolicy:
    """Keep legacy score policy separate from validation of allocated scores."""
    return ConfigGenerationPolicy(
        validate_image_inputs=validate_image_semantic_inputs,
        normalize_payload=normalize_new_generated_config_payload,
        apply_local_question_facts=apply_local_question_facts,
        attach_reference_answer_images=attach_reference_answer_images,
        refresh_quality_warnings=refresh_generated_config_quality_warnings,
        validate_final_payload=partial(
            validate_generated_config, normalize=not preserve_scores, enforce_score_policy=not preserve_scores,
        ),
        force_total_score=force_payload_total_score,
    )
