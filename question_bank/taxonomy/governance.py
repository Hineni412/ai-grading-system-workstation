"""Machine-local governance for the controlled question taxonomy.

The repository catalog is immutable at runtime. Teacher decisions are kept in
one machine-local overlay so changing branches or replacing application code
cannot silently replace approved terms or the review queue.
"""

from __future__ import annotations

from question_bank.atomic_files import replace_with_retry
from question_bank.taxonomy.attribute_definitions import definition_for_attribute

import copy
import hashlib
import json
import os
import re
import shutil
import sqlite3
import tempfile
import threading
import time
import unicodedata
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import closing, contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from typing import Any

_PREPARED_TERMS: ContextVar[dict | None] = ContextVar('taxonomy_prepared_write_terms', default=None)

from path_manager import get_path_manager
from question_bank.database.paths import question_bank_db_path
from question_bank.knowledge_graph_release.contracts import KnowledgeGraphRelease
from question_bank.knowledge_graph_release.loader import (
    DEFAULT_TAXONOMY_PATH,
    load_release_for_taxonomy_revision,
    load_taxonomy_catalog_for_release,
)
from question_bank.knowledge_graph_release.repository import load_active_release, load_installed_release
from question_bank.taxonomy.curriculum_catalog import (
    curriculum_knowledge_node,
    curriculum_volume_contract,
    eligible_curriculum_knowledge_nodes,
    load_curriculum_catalog,
)

ALLOWED_DIMENSIONS = (
    "curriculum",
    "knowledge",
    "ability",
    "method",
    "thought",
    "model",
    "special_type",
)
_DIMENSION_SET = frozenset(ALLOWED_DIMENSIONS)
_ACTIVE_TERM_STATUS = "approved"
_TERM_STATUSES = frozenset({"approved", "retired"})
_PROPOSAL_STATUSES = frozenset({"pending", "approved", "merged", "rejected"})
_REVIEW_ACTIONS = frozenset(
    {"approve", "edit", "merge", "map_many", "reject", "retire"}
)
_CATALOG_PATH = DEFAULT_TAXONOMY_PATH
_PROCESS_LOCK = threading.RLock()
_LOCK_TIMEOUT_SECONDS = 10.0
_MAX_OPERATION_RECEIPTS = 5000
_MAX_TERM_NAME_LENGTH = 160

_RAW_FIELD_DIMENSIONS: dict[str, str] = {
    "curriculum": "curriculum",
    "curriculum_chapter": "curriculum",
    "textbook_chapter": "curriculum",
    "textbook_chapters": "curriculum",
    "knowledge": "knowledge",
    "knowledge_point": "knowledge",
    "knowledge_points": "knowledge",
    "canonical_knowledge_id": "knowledge",
    "prerequisite_points": "knowledge",
    "ability": "ability",
    "ability_tag": "ability",
    "ability_tags": "ability",
    "method": "method",
    "method_tag": "method",
    "method_tags": "method",
    "thought": "thought",
    "thought_tag": "thought",
    "thought_tags": "thought",
    "math_thought": "thought",
    "math_thought_tags": "thought",
    "model": "model",
    "math_model": "model",
    "math_models": "model",
    "math_model_tags": "model",
    "special_type": "special_type",
    "special_type_tag": "special_type",
    "special_type_tags": "special_type",
}
_DIMENSION_PRIMARY_FIELD: dict[str, str] = {
    "curriculum": "textbook_chapters",
    "knowledge": "knowledge_points",
    "ability": "ability_tags",
    "method": "method_tags",
    "thought": "thought_tags",
    "model": "math_model_tags",
    "special_type": "special_type_tags",
}
_LEGACY_UNCONTROLLED_FIELDS = frozenset(
    {
        "teaching_stage",
        "teaching_stages",
        "sub_skill",
        "sub_skills",
        "measured_skill",
        "measured_skills",
        "supporting_skill",
        "supporting_skills",
    }
)


class TaxonomyGovernanceError(RuntimeError):
    """Base error for controlled-taxonomy operations."""


class TaxonomyStorageError(TaxonomyGovernanceError):
    """Raised when neither the primary state nor its backup can be trusted."""


class TaxonomyValidationError(TaxonomyGovernanceError):
    """Raised when a catalog, state, or review command violates the schema."""


class TaxonomyProposalNotFound(TaxonomyValidationError):
    """Raised when a requested proposal does not exist."""


class TaxonomyTargetTermNotFound(TaxonomyValidationError):
    """Raised when a merge target is missing or belongs to another dimension."""


class TaxonomyReviewInvalid(TaxonomyValidationError):
    """Raised when a teacher review command is incomplete or contradictory."""


class TaxonomyRevisionConflict(TaxonomyGovernanceError):
    """Raised when a teacher writes against a stale taxonomy revision."""

    def __init__(self, expected: int, current: int) -> None:
        super().__init__(
            f"Taxonomy revision changed: expected {expected}, current {current}"
        )
        self.expected = expected
        self.current = current

    @property
    def current_revision(self) -> int:
        return self.current


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _text(value: object) -> str:
    return str(value or "").strip()


def _normalized_name(value: object) -> str:
    return _normalized_name_text(_text(value))


@lru_cache(maxsize=4096)
def _normalized_name_text(value: str) -> str:
    normalized = unicodedata.normalize("NFKC", value).casefold()
    return re.sub(r"[\s\W_]+", "", normalized)


_UNIQUE_ADOPT_SUFFIXES = ("及其证明", "的证明", "的性质", "的定义")
_MIN_UNIQUE_STEM_LENGTH = 4


def _name_stems(value: object) -> frozenset[str]:
    raw = _text(value)
    normalized = _normalized_name(raw)
    if not normalized:
        return frozenset()
    stems = {normalized}
    leaf = _normalized_name(raw.rsplit("｜", 1)[-1])
    if leaf:
        stems.add(leaf)
    expanded = set(stems)
    for item in list(stems):
        without_de = item.replace("的", "")
        if without_de:
            expanded.add(without_de)
        for suffix in _UNIQUE_ADOPT_SUFFIXES:
            marker = _normalized_name(suffix)
            if marker and item.endswith(marker) and len(item) > len(marker):
                stem = item[: -len(marker)]
                if stem:
                    expanded.add(stem)
                    stripped = stem.replace("的", "")
                    if stripped:
                        expanded.add(stripped)
    return frozenset(
        item for item in expanded if len(item) >= _MIN_UNIQUE_STEM_LENGTH
    )


_SECTION_NUMBER_PREFIX = re.compile(r"^\d+(?:\.\d+)*[\s.、．]+")

_CURRICULUM_VERB_PREFIXES = (
    "掌握",
    "理解",
    "了解",
    "认识",
    "探索",
    "体会",
    "经历",
    "运用",
    "会",
    "能",
)


def _sanitized_match_keys(value: object) -> frozenset[str]:
    """Normalized exact-match keys for one catalog term name.

    Knowledge display names carry the textbook path and a leading section
    number ("七年级下册｜第二章 …｜3 平行线的性质") while models and teachers
    submit the bare concept ("平行线的性质").
    """
    keys: set[str] = set()
    full = _normalized_name(value)
    if full:
        keys.add(full)
    leaf = _text(value).rsplit("｜", 1)[-1]
    leaf = _SECTION_NUMBER_PREFIX.sub("", unicodedata.normalize("NFKC", leaf))
    normalized_leaf = _normalized_name(leaf)
    if normalized_leaf:
        keys.add(normalized_leaf)
    return frozenset(keys)


def _strip_curriculum_verb(value: object) -> str:
    text = _text(value)
    for verb in _CURRICULUM_VERB_PREFIXES:
        if text.startswith(verb) and text[len(verb) :].strip():
            return text[len(verb) :]
    return text


def unique_catalog_term(
    dimension: str,
    name: object,
    terms: Sequence[Mapping[str, Any]],
    *,
    allowed_ids: set[str] | None = None,
) -> dict[str, Any] | None:
    """Adopt one existing term when a paraphrase uniquely matches it."""

    wanted_dimension = _text(dimension)
    submitted = _text(name)
    if wanted_dimension not in _DIMENSION_SET or not submitted:
        return None
    eligible: list[Mapping[str, Any]] = []
    for term in terms:
        if (
            str(term.get("dimension") or "") != wanted_dimension
            or term.get("status") != _ACTIVE_TERM_STATUS
        ):
            continue
        term_id = _text(term.get("id"))
        if not term_id:
            continue
        if allowed_ids is not None and term_id not in allowed_ids:
            continue
        eligible.append(term)
        if term_id == submitted:
            return dict(term)
    wanted = _name_stems(submitted)
    if not wanted:
        return None
    matched_ids: set[str] = set()
    by_id: dict[str, Mapping[str, Any]] = {}
    for term in eligible:
        term_id = _text(term.get("id"))
        by_id[term_id] = term
        stems = _name_stems(term.get("name"))
        if wanted & stems:
            matched_ids.add(term_id)
    if len(matched_ids) != 1:
        return None
    return dict(by_id[next(iter(matched_ids))])


def _stable_id(prefix: str, *parts: object) -> str:
    digest = hashlib.sha256(
        "\0".join(_text(part) for part in parts).encode("utf-8")
    ).hexdigest()[:16]
    return f"{prefix}-{digest}"


def _fingerprint(payload: object) -> str:
    serialized = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


def _unique_text(values: Iterable[object]) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    for value in values:
        text = _text(value)
        key = _normalized_name(text)
        if text and key and key not in seen:
            seen.add(key)
            result.append(text)
    return result


def _require_exact_keys(
    value: Mapping[str, Any],
    *,
    required: frozenset[str],
    optional: frozenset[str] = frozenset(),
    label: str,
) -> None:
    keys = frozenset(value)
    missing = required - keys
    unknown = keys - required - optional
    if missing or unknown:
        raise TaxonomyValidationError(
            f"{label} schema mismatch (missing={sorted(missing)}, "
            f"unknown={sorted(unknown)})"
        )


def _required_string(value: object, *, label: str) -> str:
    text = _text(value)
    if not isinstance(value, str) or not text:
        raise TaxonomyValidationError(f"{label} must be a non-empty string")
    return text


def _string_list(value: object, *, label: str) -> list[str]:
    if not isinstance(value, list):
        raise TaxonomyValidationError(f"{label} must be a list")
    result: list[str] = []
    for index, item in enumerate(value):
        result.append(_required_string(item, label=f"{label}[{index}]"))
    return _unique_text(result)


def _validate_term(
    raw: object,
    *,
    label: str,
    allow_metadata: bool,
) -> dict[str, Any]:
    if not isinstance(raw, Mapping):
        raise TaxonomyValidationError(f"{label} must be an object")
    optional = (
        frozenset(
            {
                "origin",
                "source_paths",
                "retrieval_hints",
                "legacy_names",
                "legacy_ids",
                "definition",
                "include_scope",
                "exclude_scope",
                "anchors",
            }
        )
        if allow_metadata
        else frozenset({"origin", "created_at", "updated_at"})
    )
    _require_exact_keys(
        raw,
        required=frozenset({"id", "dimension", "name", "aliases", "status"}),
        optional=optional,
        label=label,
    )
    term_id = _required_string(raw.get("id"), label=f"{label}.id")
    dimension = _required_string(
        raw.get("dimension"), label=f"{label}.dimension"
    )
    if dimension not in _DIMENSION_SET:
        raise TaxonomyValidationError(f"{label}.dimension is not supported")
    name = _required_string(raw.get("name"), label=f"{label}.name")
    aliases = _string_list(raw.get("aliases"), label=f"{label}.aliases")
    if len(name) > _MAX_TERM_NAME_LENGTH or any(
        len(alias) > _MAX_TERM_NAME_LENGTH for alias in aliases
    ):
        raise TaxonomyValidationError(
            f"{label} name and aliases must not exceed {_MAX_TERM_NAME_LENGTH} characters"
        )
    status = _required_string(raw.get("status"), label=f"{label}.status")
    if status not in _TERM_STATUSES:
        raise TaxonomyValidationError(f"{label}.status is not supported")
    result: dict[str, Any] = {
        "id": term_id,
        "dimension": dimension,
        "name": name,
        "aliases": [
            alias
            for alias in aliases
            if _normalized_name(alias) != _normalized_name(name)
        ],
        "status": status,
    }
    if "origin" in raw:
        result["origin"] = _required_string(
            raw.get("origin"), label=f"{label}.origin"
        )
    if allow_metadata and "source_paths" in raw:
        source_paths = raw.get("source_paths")
        if not isinstance(source_paths, list):
            raise TaxonomyValidationError(f"{label}.source_paths must be a list")
        validated_paths: list[list[str]] = []
        for index, path in enumerate(source_paths):
            validated_paths.append(
                _string_list(path, label=f"{label}.source_paths[{index}]")
            )
        result["source_paths"] = validated_paths
    if allow_metadata and "retrieval_hints" in raw:
        retrieval_hints = _string_list(
            raw.get("retrieval_hints"),
            label=f"{label}.retrieval_hints",
        )
        if any(
            len(hint) > _MAX_TERM_NAME_LENGTH for hint in retrieval_hints
        ):
            raise TaxonomyValidationError(
                f"{label}.retrieval_hints must not exceed "
                f"{_MAX_TERM_NAME_LENGTH} characters"
            )
        result["retrieval_hints"] = retrieval_hints
    if allow_metadata:
        for field in ("definition", "include_scope", "exclude_scope"):
            if field in raw:
                result[field] = _required_string(raw.get(field), label=f"{label}.{field}")
        if "anchors" in raw:
            result["anchors"] = _string_list(raw.get("anchors"), label=f"{label}.anchors")
            if not 1 <= len(result["anchors"]) <= 2:
                raise TaxonomyValidationError(f"{label}.anchors must contain one or two examples")
        for field in ("legacy_names", "legacy_ids"):
            if field not in raw:
                continue
            values = _string_list(raw.get(field), label=f"{label}.{field}")
            if any(len(value) > _MAX_TERM_NAME_LENGTH for value in values):
                raise TaxonomyValidationError(
                    f"{label}.{field} must not exceed "
                    f"{_MAX_TERM_NAME_LENGTH} characters"
                )
            result[field] = values
    if not allow_metadata:
        for field in ("created_at", "updated_at"):
            if field in raw:
                result[field] = _required_string(
                    raw.get(field), label=f"{label}.{field}"
                )
    return result


def _validate_catalog(payload: object, *, source: Path) -> dict[str, Any]:
    if not isinstance(payload, Mapping):
        raise TaxonomyValidationError(f"Catalog in {source} must be an object")
    _require_exact_keys(
        payload,
        required=frozenset(
            {
                "schema_version",
                "catalog_id",
                "revision",
                "source_snapshot",
                "classification_policy",
                "terms",
                "reference_candidates",
            }
        ),
        optional=frozenset({"expected_approved_knowledge_count"}),
        label="catalog",
    )
    if payload.get("schema_version") != 2:
        raise TaxonomyValidationError("Catalog schema_version must be 2")
    revision = payload.get("revision")
    if type(revision) is not int or revision < 1:  # bool is invalid
        raise TaxonomyValidationError("Catalog revision must be a positive integer")
    source_snapshot = payload.get("source_snapshot")
    if not isinstance(source_snapshot, Mapping):
        raise TaxonomyValidationError("Catalog source_snapshot must be an object")
    classification_policy = payload.get("classification_policy")
    if not isinstance(classification_policy, Mapping):
        raise TaxonomyValidationError(
            "Catalog classification_policy must be an object"
        )
    raw_terms = payload.get("terms")
    if not isinstance(raw_terms, list):
        raise TaxonomyValidationError("Catalog terms must be a list")
    terms = [
        _validate_term(item, label=f"catalog.terms[{index}]", allow_metadata=True)
        for index, item in enumerate(raw_terms)
    ]
    raw_candidates = payload.get("reference_candidates")
    if not isinstance(raw_candidates, list):
        raise TaxonomyValidationError("Catalog reference_candidates must be a list")
    reference_candidates: list[dict[str, Any]] = []
    for index, item in enumerate(raw_candidates):
        if not isinstance(item, Mapping):
            raise TaxonomyValidationError(
                f"catalog.reference_candidates[{index}] must be an object"
            )
        _require_exact_keys(
            item,
            required=frozenset({"name", "source_path", "reason"}),
            label=f"catalog.reference_candidates[{index}]",
        )
        reference_candidates.append(
            {
                "name": _required_string(
                    item.get("name"),
                    label=f"catalog.reference_candidates[{index}].name",
                ),
                "source_path": _string_list(
                    item.get("source_path"),
                    label=f"catalog.reference_candidates[{index}].source_path",
                ),
                "reason": _required_string(
                    item.get("reason"),
                    label=f"catalog.reference_candidates[{index}].reason",
                ),
            }
        )

    seen_ids: set[str] = set()
    aliases: dict[tuple[str, str], str] = {}
    for term in terms:
        if term["id"] in seen_ids:
            raise TaxonomyValidationError(
                f"Duplicate catalog term id: {term['id']}"
            )
        seen_ids.add(term["id"])
        for value in (term["id"], term["name"], *term["aliases"]):
            key = (term["dimension"], _normalized_name(value))
            owner = aliases.get(key)
            if owner is not None and owner != term["id"]:
                raise TaxonomyValidationError(
                    f"Ambiguous catalog alias in {term['dimension']}: {value}"
                )
            aliases[key] = term["id"]
    result = {
        "schema_version": 2,
        "catalog_id": _required_string(
            payload.get("catalog_id"), label="catalog.catalog_id"
        ),
        "revision": revision,
        "source_snapshot": copy.deepcopy(dict(source_snapshot)),
        "classification_policy": copy.deepcopy(dict(classification_policy)),
        "terms": terms,
        "reference_candidates": reference_candidates,
    }
    if "expected_approved_knowledge_count" in payload:
        expected_count = payload.get("expected_approved_knowledge_count")
        if type(expected_count) is not int or expected_count <= 0:
            raise TaxonomyValidationError(
                "Catalog expected_approved_knowledge_count must be positive"
            )
        result["expected_approved_knowledge_count"] = expected_count
    return result


def _validate_proposal(raw: object, *, index: int) -> dict[str, Any]:
    label = f"state.proposals[{index}]"
    if not isinstance(raw, Mapping):
        raise TaxonomyValidationError(f"{label} must be an object")
    _require_exact_keys(
        raw,
        required=frozenset(
            {
                "id",
                "dimension",
                "proposed_name",
                "normalized_name",
                "edited_name",
                "aliases",
                "definition",
                "nearest_id",
                "why_not_reuse",
                "reasons",
                "models",
                "question_refs",
                "occurrences",
                "status",
                "resolved_term_id",
                "created_at",
                "updated_at",
                "reviewed_at",
            }
        ),
        optional=frozenset({"resolved_term_ids"}),
        label=label,
    )
    dimension = _required_string(
        raw.get("dimension"), label=f"{label}.dimension"
    )
    if dimension not in _DIMENSION_SET:
        raise TaxonomyValidationError(f"{label}.dimension is not supported")
    proposed_name = _required_string(
        raw.get("proposed_name"), label=f"{label}.proposed_name"
    )
    if len(proposed_name) > _MAX_TERM_NAME_LENGTH:
        raise TaxonomyValidationError(
            f"{label}.proposed_name must not exceed {_MAX_TERM_NAME_LENGTH} characters"
        )
    normalized_name = _required_string(
        raw.get("normalized_name"), label=f"{label}.normalized_name"
    )
    if normalized_name != _normalized_name(proposed_name):
        raise TaxonomyValidationError(f"{label}.normalized_name is inconsistent")
    edited_name = raw.get("edited_name")
    if edited_name is not None:
        edited_name = _required_string(edited_name, label=f"{label}.edited_name")
        if len(edited_name) > _MAX_TERM_NAME_LENGTH:
            raise TaxonomyValidationError(
                f"{label}.edited_name must not exceed {_MAX_TERM_NAME_LENGTH} characters"
            )
    status = _required_string(raw.get("status"), label=f"{label}.status")
    if status not in _PROPOSAL_STATUSES:
        raise TaxonomyValidationError(f"{label}.status is not supported")
    occurrences = raw.get("occurrences")
    if type(occurrences) is not int or occurrences < 1:
        raise TaxonomyValidationError(
            f"{label}.occurrences must be a positive integer"
        )
    resolved_term_id = raw.get("resolved_term_id")
    if resolved_term_id is not None:
        resolved_term_id = _required_string(
            resolved_term_id, label=f"{label}.resolved_term_id"
        )
    resolved_term_ids = _string_list(
        raw.get(
            "resolved_term_ids",
            [resolved_term_id] if resolved_term_id is not None else [],
        ),
        label=f"{label}.resolved_term_ids",
    )
    if resolved_term_id and resolved_term_id not in resolved_term_ids:
        resolved_term_ids.insert(0, resolved_term_id)
    reviewed_at = raw.get("reviewed_at")
    if reviewed_at is not None:
        reviewed_at = _required_string(
            reviewed_at, label=f"{label}.reviewed_at"
        )
    proposal_aliases = _string_list(
        raw.get("aliases"), label=f"{label}.aliases"
    )
    if any(len(alias) > _MAX_TERM_NAME_LENGTH for alias in proposal_aliases):
        raise TaxonomyValidationError(
            f"{label}.aliases must not exceed {_MAX_TERM_NAME_LENGTH} characters"
        )
    return {
        "id": _required_string(raw.get("id"), label=f"{label}.id"),
        "dimension": dimension,
        "proposed_name": proposed_name,
        "normalized_name": normalized_name,
        "edited_name": edited_name,
        "aliases": proposal_aliases,
        "definition": _text(raw.get("definition")),
        "nearest_id": _text(raw.get("nearest_id")),
        "why_not_reuse": _text(raw.get("why_not_reuse")),
        "reasons": _string_list(raw.get("reasons"), label=f"{label}.reasons"),
        "models": _string_list(raw.get("models"), label=f"{label}.models"),
        "question_refs": _string_list(
            raw.get("question_refs"), label=f"{label}.question_refs"
        ),
        "occurrences": occurrences,
        "status": status,
        "resolved_term_id": resolved_term_id,
        "resolved_term_ids": resolved_term_ids,
        "created_at": _required_string(
            raw.get("created_at"), label=f"{label}.created_at"
        ),
        "updated_at": _required_string(
            raw.get("updated_at"), label=f"{label}.updated_at"
        ),
        "reviewed_at": reviewed_at,
    }


def _validate_operation(raw: object, *, index: int) -> dict[str, Any]:
    label = f"state.applied_operations[{index}]"
    if not isinstance(raw, Mapping):
        raise TaxonomyValidationError(f"{label} must be an object")
    _require_exact_keys(
        raw,
        required=frozenset(
            {"request_token", "fingerprint", "result", "applied_revision"}
        ),
        label=label,
    )
    result = raw.get("result")
    if not isinstance(result, Mapping):
        raise TaxonomyValidationError(f"{label}.result must be an object")
    applied_revision = raw.get("applied_revision")
    if type(applied_revision) is not int or applied_revision < 0:
        raise TaxonomyValidationError(
            f"{label}.applied_revision must be a non-negative integer"
        )
    return {
        "request_token": _required_string(
            raw.get("request_token"), label=f"{label}.request_token"
        ),
        "fingerprint": _required_string(
            raw.get("fingerprint"), label=f"{label}.fingerprint"
        ),
        "result": copy.deepcopy(dict(result)),
        "applied_revision": applied_revision,
    }


def _empty_observation_lifecycle() -> dict[str, Any]:
    return {
        "next_source_sequence": 1,
        "evidence_revision": 0,
        "allocations": {},
        "observations": [],
    }


def _validate_observation_lifecycle(raw: object) -> dict[str, Any]:
    if raw is None:
        return _empty_observation_lifecycle()
    if not isinstance(raw, Mapping):
        raise TaxonomyValidationError(
            "State observation_lifecycle must be an object"
        )
    _require_exact_keys(
        raw,
        required=frozenset(
            {
                "next_source_sequence",
                "evidence_revision",
                "allocations",
                "observations",
            }
        ),
        label="state.observation_lifecycle",
    )
    next_sequence = raw.get("next_source_sequence")
    evidence_revision = raw.get("evidence_revision")
    allocations = raw.get("allocations")
    observations = raw.get("observations")
    if type(next_sequence) is not int or next_sequence < 1:
        raise TaxonomyValidationError(
            "State next_source_sequence must be a positive integer"
        )
    if type(evidence_revision) is not int or evidence_revision < 0:
        raise TaxonomyValidationError(
            "State evidence_revision must be a non-negative integer"
        )
    if not isinstance(allocations, Mapping) or not isinstance(observations, list):
        raise TaxonomyValidationError("State observation lifecycle is invalid")
    clean_allocations: dict[str, dict[str, int]] = {}
    seen_sequences: set[int] = set()
    for generation_id, by_question in allocations.items():
        generation = _required_string(
            generation_id, label="state.observation_lifecycle.generation_id"
        )
        if not isinstance(by_question, Mapping):
            raise TaxonomyValidationError("Observation allocation must be an object")
        clean_allocations[generation] = {}
        for question_id, sequence in by_question.items():
            question = _required_string(
                question_id, label="state.observation_lifecycle.question_id"
            )
            if type(sequence) is not int or sequence < 1:
                raise TaxonomyValidationError(
                    "Observation source_sequence must be a positive integer"
                )
            if sequence in seen_sequences:
                raise TaxonomyValidationError(
                    "Observation source_sequence must be unique"
                )
            seen_sequences.add(sequence)
            clean_allocations[generation][question] = sequence
    clean_observations: list[dict[str, Any]] = []
    current_questions: set[str] = set()
    seen_observations: set[tuple[str, str]] = set()
    for index, item in enumerate(observations):
        label = f"state.observation_lifecycle.observations[{index}]"
        if not isinstance(item, Mapping):
            raise TaxonomyValidationError(f"{label} must be an object")
        _require_exact_keys(
            item,
            required=frozenset(
                {
                    "question_id",
                    "generation_id",
                    "source_sequence",
                    "proposal_ids",
                    "completed_at",
                    "taxonomy_revision",
                    "graph_release_id",
                    "is_current",
                    "superseded_by_generation_id",
                }
            ),
            label=label,
        )
        question_id = _required_string(
            item.get("question_id"), label=f"{label}.question_id"
        )
        generation_id = _required_string(
            item.get("generation_id"), label=f"{label}.generation_id"
        )
        key = (question_id, generation_id)
        if key in seen_observations:
            raise TaxonomyValidationError("Observation identity must be unique")
        seen_observations.add(key)
        sequence = item.get("source_sequence")
        taxonomy_revision = item.get("taxonomy_revision")
        if type(sequence) is not int or sequence < 1:
            raise TaxonomyValidationError(f"{label}.source_sequence is invalid")
        if type(taxonomy_revision) is not int or taxonomy_revision < 0:
            raise TaxonomyValidationError(f"{label}.taxonomy_revision is invalid")
        is_current = item.get("is_current")
        if type(is_current) is not bool:
            raise TaxonomyValidationError(f"{label}.is_current is invalid")
        if is_current:
            if question_id in current_questions:
                raise TaxonomyValidationError(
                    "Only one current observation is allowed per question"
                )
            current_questions.add(question_id)
        superseded_by = item.get("superseded_by_generation_id")
        if superseded_by is not None:
            superseded_by = _required_string(
                superseded_by,
                label=f"{label}.superseded_by_generation_id",
            )
        clean_observations.append(
            {
                "question_id": question_id,
                "generation_id": generation_id,
                "source_sequence": sequence,
                "proposal_ids": _string_list(
                    item.get("proposal_ids"), label=f"{label}.proposal_ids"
                ),
                "completed_at": _required_string(
                    item.get("completed_at"), label=f"{label}.completed_at"
                ),
                "taxonomy_revision": taxonomy_revision,
                "graph_release_id": _text(item.get("graph_release_id")),
                "is_current": is_current,
                "superseded_by_generation_id": superseded_by,
            }
        )
    return {
        "next_source_sequence": next_sequence,
        "evidence_revision": evidence_revision,
        "allocations": clean_allocations,
        "observations": clean_observations,
    }


def _empty_state(catalog: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "schema_version": 1,
        "base_catalog_id": catalog["catalog_id"],
        "base_catalog_revision": catalog["revision"],
        "revision": 0,
        "approved_terms": [],
        "proposals": [],
        "applied_operations": [],
        "observation_lifecycle": _empty_observation_lifecycle(),
    }


def _validate_state(
    payload: object,
    *,
    catalog: Mapping[str, Any],
    source: Path,
) -> dict[str, Any]:
    if not isinstance(payload, Mapping):
        raise TaxonomyValidationError(f"Taxonomy state in {source} must be an object")
    _require_exact_keys(
        payload,
        required=frozenset(
            {
                "schema_version",
                "base_catalog_id",
                "base_catalog_revision",
                "revision",
                "approved_terms",
                "proposals",
                "applied_operations",
            }
        ),
        optional=frozenset({"observation_lifecycle"}),
        label="state",
    )
    if payload.get("schema_version") != 1:
        raise TaxonomyValidationError("State schema_version must be 1")
    if payload.get("base_catalog_id") != catalog["catalog_id"]:
        raise TaxonomyValidationError(
            "State belongs to a different base taxonomy catalog"
        )
    base_revision = payload.get("base_catalog_revision")
    revision = payload.get("revision")
    if type(base_revision) is not int or base_revision < 1:
        raise TaxonomyValidationError(
            "State base_catalog_revision must be a positive integer"
        )
    if type(revision) is not int or revision < 0:
        raise TaxonomyValidationError(
            "State revision must be a non-negative integer"
        )
    raw_terms = payload.get("approved_terms")
    raw_proposals = payload.get("proposals")
    raw_operations = payload.get("applied_operations")
    if not isinstance(raw_terms, list):
        raise TaxonomyValidationError("State approved_terms must be a list")
    if not isinstance(raw_proposals, list):
        raise TaxonomyValidationError("State proposals must be a list")
    if not isinstance(raw_operations, list):
        raise TaxonomyValidationError("State applied_operations must be a list")
    approved_terms = [
        _validate_term(item, label=f"state.approved_terms[{index}]", allow_metadata=False)
        for index, item in enumerate(raw_terms)
    ]
    proposals = [
        _validate_proposal(item, index=index)
        for index, item in enumerate(raw_proposals)
    ]
    operations = [
        _validate_operation(item, index=index)
        for index, item in enumerate(raw_operations)
    ]
    if len({term["id"] for term in approved_terms}) != len(approved_terms):
        raise TaxonomyValidationError("State approved_terms has duplicate ids")
    proposal_keys = {
        (proposal["dimension"], proposal["normalized_name"])
        for proposal in proposals
    }
    if len(proposal_keys) != len(proposals):
        raise TaxonomyValidationError(
            "State proposals has duplicate dimension/name pairs"
        )
    operation_tokens = [item["request_token"] for item in operations]
    if len(set(operation_tokens)) != len(operation_tokens):
        raise TaxonomyValidationError(
            "State applied_operations has duplicate request tokens"
        )
    return {
        "schema_version": 1,
        "base_catalog_id": catalog["catalog_id"],
        "base_catalog_revision": base_revision,
        "revision": revision,
        "approved_terms": approved_terms,
        "proposals": proposals,
        "applied_operations": operations,
        "observation_lifecycle": _validate_observation_lifecycle(
            payload.get("observation_lifecycle")
        ),
    }


def _backup_path(path: Path) -> Path:
    return path.with_name(f"{path.name}.bak")


@contextmanager
def _exclusive_state_lock(path: Path) -> Iterator[None]:
    path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = path.with_name(f"{path.name}.lock")
    with _PROCESS_LOCK:
        with lock_path.open("a+b") as handle:
            handle.seek(0, os.SEEK_END)
            if handle.tell() == 0:
                handle.write(b"\0")
                handle.flush()
            if os.name == "nt":
                import msvcrt

                deadline = time.monotonic() + _LOCK_TIMEOUT_SECONDS
                while True:
                    try:
                        handle.seek(0)
                        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                        break
                    except OSError:
                        if time.monotonic() >= deadline:
                            raise TaxonomyStorageError(
                                f"Timed out waiting for taxonomy lock: {lock_path}"
                            )
                        time.sleep(0.05)
                try:
                    yield
                finally:
                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
                try:
                    yield
                finally:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def _read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _file_signature(path: Path) -> tuple[bool, int, int, int, int]:
    try:
        stat = path.stat()
    except FileNotFoundError:
        return (False, 0, 0, 0, 0)
    return (
        True,
        stat.st_size,
        stat.st_mtime_ns,
        stat.st_ctime_ns,
        stat.st_ino,
    )



def _write_state_atomic(
    path: Path,
    state: Mapping[str, Any],
    *,
    catalog: Mapping[str, Any],
) -> None:
    validated = _validate_state(state, catalog=catalog, source=path)
    from backend.files.storage_ledger import track_storage_files
    with track_storage_files(path, _backup_path(path)) as storage_temporary:
        path.parent.mkdir(parents=True, exist_ok=True)
        descriptor, temporary_name = tempfile.mkstemp(
            prefix=f"{path.name}.", suffix=".tmp", dir=path.parent
        )
        temporary = Path(temporary_name)
        storage_temporary.append(temporary)
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                json.dump(validated, handle, ensure_ascii=False, indent=2)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            _validate_state(_read_json(temporary), catalog=catalog, source=temporary)
            if path.is_file():
                try:
                    _validate_state(_read_json(path), catalog=catalog, source=path)
                except (OSError, json.JSONDecodeError, TaxonomyValidationError):
                    pass
                else:
                    shutil.copy2(path, _backup_path(path))
            replace_with_retry(temporary, path)
        finally:
            if temporary.exists():
                temporary.unlink()


def _flatten_values(value: object) -> list[tuple[str, str]]:
    if value is None:
        return []
    if isinstance(value, str):
        return [(value.strip(), "")] if value.strip() else []
    if isinstance(value, Mapping):
        name = next(
            (
                _text(value.get(key))
                for key in ("name", "proposed_name", "value", "id")
                if _text(value.get(key))
            ),
            "",
        )
        reason = _text(value.get("reason") or value.get("rationale"))
        return [(name, reason)] if name else []
    if isinstance(value, Iterable) and not isinstance(value, (bytes, bytearray)):
        result: list[tuple[str, str]] = []
        for item in value:
            result.extend(_flatten_values(item))
        return result
    text = _text(value)
    return [(text, "")] if text else []


def _context_mapping(context: object) -> dict[str, Any]:
    if context is None:
        return {}
    if isinstance(context, Mapping):
        return dict(context)
    to_dict = getattr(context, "to_dict", None)
    if callable(to_dict):
        values = to_dict()
        if isinstance(values, Mapping):
            return dict(values)
    return {"text": _text(context)}


def _search_text(value: object, *, depth: int = 0) -> str:
    if depth > 3 or value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, Mapping):
        return " ".join(_search_text(item, depth=depth + 1) for item in value.values())
    if isinstance(value, Iterable) and not isinstance(value, (bytes, bytearray)):
        return " ".join(_search_text(item, depth=depth + 1) for item in value)
    return _text(value)


def _bigrams(value: object) -> set[str]:
    text = _normalized_name(value)
    if len(text) < 2:
        return {text} if text else set()
    return {text[index : index + 2] for index in range(len(text) - 1)}


def _term_phrase_features(
    term: Mapping[str, Any],
) -> tuple[tuple[str, set[str], int, int], ...]:
    """Precomputed (normalized phrase, bigrams, weights) for one term.

    Question-independent half of the prompt-contract scoring; the
    (exact_weight, overlap_weight) pairs are ordered as name, aliases,
    retrieval hints, legacy names, then joined source paths.
    """
    phrases = (
        [(term["name"], 1000, 20)]
        + [(alias, 850, 16) for alias in term.get("aliases", [])]
        + [(hint, 550, 10) for hint in term.get("retrieval_hints", [])]
        + [(legacy, 700, 12) for legacy in term.get("legacy_names", [])]
        + [(" ".join(path), 240, 4) for path in term.get("source_paths", [])]
    )
    return tuple(
        (normalized, _bigrams(normalized), exact_weight, overlap_weight)
        for phrase, exact_weight, overlap_weight in phrases
        for normalized in [_normalized_name(phrase)]
    )


def _catalog_release(
    db_path: Path, taxonomy_revision: int, *, database_exists: bool,
) -> tuple[KnowledgeGraphRelease, str]:
    active = load_active_release(db_path) if database_exists else None
    if active is not None and active.taxonomy_revision != taxonomy_revision:
        raise TaxonomyStorageError(
            "Active knowledge release and taxonomy catalog revisions do not match"
        )
    release = active or load_release_for_taxonomy_revision(taxonomy_revision)
    # An existing bank with no active release uses the fallback terms only.
    return release, release.release_id if active is not None or not database_exists else ""


def _knowledge_release_prompt_contract(
    db_path: Path,
    *,
    taxonomy_revision: int,
) -> dict[str, Any]:
    """Return the compact, immutable knowledge catalog shared by a batch."""

    database_exists = Path(db_path).is_file()
    prepared = _PREPARED_TERMS.get()
    prepared_key = None
    if prepared is not None:
        identity = None
        if database_exists:
            with closing(sqlite3.connect(Path(db_path).resolve().as_uri() + '?mode=ro', uri=True)) as connection:
                try:
                    identity = connection.execute(
                        "SELECT release_id,content_hash,taxonomy_revision FROM knowledge_graph_releases WHERE status='active'"
                    ).fetchone()
                except sqlite3.OperationalError:
                    pass
        prepared_key = ('knowledge_release', str(db_path), tuple(identity) if identity else None, taxonomy_revision)
        if prepared_key in prepared:
            return prepared[prepared_key]
    release, release_id = _catalog_release(db_path, taxonomy_revision, database_exists=database_exists)
    payload = release.payload
    node_names = {
        str(item["stable_key"]): str(item["display_name"])
        for item in payload.get("core_nodes", [])
        if isinstance(item, Mapping)
    }
    targets: dict[str, list[str]] = {}
    for item in payload.get("mappings", []):
        if not isinstance(item, Mapping):
            continue
        fine_term_id = str(item.get("fine_term_id") or "").strip()
        target_name = node_names.get(str(item.get("stable_key") or ""), "")
        if fine_term_id and target_name:
            targets.setdefault(fine_term_id, []).append(target_name)
    parent_of = {
        str(item["source_key"]): str(item["target_key"])
        for item in payload.get("relations", [])
        if isinstance(item, Mapping)
        and str(item.get("relation_type") or "") == "parent"
    }
    skill_terms: dict[str, dict[str, Any]] = {}
    for item in payload.get("core_nodes", []):
        if not isinstance(item, Mapping):
            continue
        stable_key = str(item.get("stable_key") or "").strip()
        if str(item.get("node_kind") or "") != "skill" or not stable_key or item.get('status') != 'active':
            continue
        section_key = parent_of.get(stable_key, "")
        section_meta = curriculum_knowledge_node(section_key) or {}
        skill_terms[stable_key] = {
            "definition": str(item.get('definition') or ''),
            "include_scope": str(item.get('include_scope') or ''),
            "exclude_scope": str(item.get('exclude_scope') or ''),
            "observable_evidence": str(item.get('observable_evidence') or ''),
            "section_id": section_key,
            "chapter_id": parent_of.get(
                section_key, str(section_meta.get("parent_id") or "")
            ),
            "volume_id": str(section_meta.get("volume_id") or ""),
            "volume_order": int(section_meta.get("volume_order") or 0),
        }
    terms: dict[str, dict[str, str]] = {}
    for item in payload.get("fine_term_dispositions", []):
        if not isinstance(item, Mapping):
            continue
        fine_term_id = str(item.get("fine_term_id") or "").strip()
        disposition = str(item.get("disposition") or "").strip()
        anchors = item.get("curriculum_anchors")
        topic = "初中数学"
        if isinstance(anchors, list) and anchors:
            topic = str(anchors[0]).removeprefix("第四学段/")
        usage = disposition
        if disposition == "wrong_dimension":
            usage = "do_not_use_as_knowledge"
        row = {
            "topic": topic,
            "usage": usage,
        }
        mapped_names = targets.get(fine_term_id, [])
        if fine_term_id.startswith('sk_') and fine_term_id not in skill_terms:
            row['usage'] = 'retrieval_only'
        elif fine_term_id in skill_terms:
            row.update({key: skill_terms[fine_term_id][key] for key in
                        ('definition', 'include_scope', 'exclude_scope', 'observable_evidence')})
        if mapped_names:
            row["core"] = "/".join(mapped_names)
        if str(item.get("review_priority") or "") == "high_impact":
            row["boundary"] = str(item.get("exclude_scope") or "")[:72]
        terms[fine_term_id] = row
    result = {
        "release_id": release_id,
        "taxonomy_revision": release.taxonomy_revision,
        "terms": terms,
        "skill_terms": skill_terms,
        "type_terms": {str(node["stable_key"]): {
            "id": str(node["stable_key"]), "name": str(node["display_name"]), "usage": "mapped",
            "parent_id": parent_of.get(str(node["stable_key"]), ""),
            **({"aliases": list(node["aliases"])} if node.get("aliases") else {}),
            **{key: str(node.get(key) or "") for key in ("definition", "include_scope", "exclude_scope", "observable_evidence")},
        } for node in payload.get("core_nodes", []) if re.fullmatch(r"kp_[a-z0-9_]+_t\d{2}", str(node.get("stable_key") or ""))
            and node.get("status") == "active"},
    }
    if prepared_key is not None:
        prepared[prepared_key] = result
    return result


def _scoped_volume_contract(values: Mapping[str, Any]) -> tuple[bool, dict[str, Any] | None]:
    """The question's volume contract; entrance papers expand to every volume."""

    from question_bank.services.exam_reference import is_entrance_paper
    entrance = bool(is_entrance_paper(values))
    volume_contract = curriculum_volume_contract(values.get("curriculum_volume_id"))
    if entrance and volume_contract is not None:
        contracts = [curriculum_volume_contract(v["id"]) for v in load_curriculum_catalog()["volumes"]]
        volume_contract = {**volume_contract,
            "chapters": [c for contract in contracts for c in contract["chapters"]],
            "sections": [s for contract in contracts for s in contract["sections"]],
            "eligible_knowledge_volume_ids": contracts[-1]["eligible_knowledge_volume_ids"],
            "eligible_knowledge_count": contracts[-1]["eligible_knowledge_count"]}
    return entrance, volume_contract


def _type_candidate_rows(
    values: Mapping[str, Any],
    volume_contract: Mapping[str, Any] | None,
    knowledge_release: Mapping[str, Any],
) -> list[dict[str, Any]]:
    type_terms = knowledge_release.get("type_terms") or {}
    section_ids = {str(row.get("knowledge_id") or row.get("id") or "")
                   for row in (volume_contract or {}).get("sections", [])}
    eligible_volumes = set((volume_contract or {}).get('eligible_knowledge_volume_ids', []))
    # Revision tasks often revisit earlier content. The paper's volume and the
    # student's learned scope are unchanged; only the offered type list expands.
    section_ids.update(str(row.get('knowledge_id') or row.get('id') or '')
        for volume_id in eligible_volumes
        for row in (curriculum_volume_contract(volume_id) or {}).get('sections', []))
    if _text(values.get("type_candidate_scope")) == "junior":
        # 跨册题型候选：只有题型候选范围扩到全初中已发布小节，
        # 教材归属与知识点候选不变。
        section_ids |= {
            str(row.get("knowledge_id") or row.get("id") or "")
            for volume in load_curriculum_catalog()["volumes"]
            for row in (curriculum_volume_contract(volume["id"]) or {}).get("sections", [])
        }
    return [dict(row) for row in type_terms.values() if row.get("parent_id") in section_ids]


def _term_public(term: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "id": term["id"],
        "dimension": term["dimension"],
        "name": term["name"],
        "aliases": list(term.get("aliases", [])),
        "status": "active" if term["status"] == _ACTIVE_TERM_STATUS else "retired",
    }


def _proposal_ref_question_id(value: object) -> int | None:
    try:
        question_id = int(str(value).strip())
    except (TypeError, ValueError):
        return None
    return question_id if question_id > 0 else None


def _proposal_public(proposal: Mapping[str, Any]) -> dict[str, Any]:
    question_refs: list[int] = []
    for value in proposal.get("question_refs", []):
        try:
            question_id = int(value)
        except (TypeError, ValueError):
            continue
        if question_id > 0 and question_id not in question_refs:
            question_refs.append(question_id)
    reasons = [
        _text(value)
        for value in proposal.get("reasons", [])
        if _text(value)
    ]
    return {
        "id": proposal["id"],
        "dimension": proposal["dimension"],
        "proposed_name": proposal["proposed_name"],
        "edited_name": proposal.get("edited_name"),
        "definition": _text(proposal.get("definition")),
        "reason": "；".join(reasons),
        "nearest_id": _text(proposal.get("nearest_id")),
        "why_not_reuse": _text(proposal.get("why_not_reuse")),
        "question_refs": question_refs,
        "status": proposal["status"],
        "created_at": proposal.get("created_at"),
        "updated_at": proposal.get("updated_at"),
    }


def _proposal_public_extended(proposal: Mapping[str, Any]) -> dict[str, Any]:
    result = _proposal_public(proposal)
    result["resolved_term_ids"] = _unique_text(
        proposal.get("resolved_term_ids")
        or (
            [proposal.get("resolved_term_id")]
            if proposal.get("resolved_term_id")
            else []
        )
    )
    return result


class TaxonomyGovernance:
    """Deep boundary for catalog lookup, AI constraints, and teacher decisions."""

    @contextmanager
    def read_batch(self):
        """Prepare shared vocabulary indexes only for this explicit write batch."""
        token = _PREPARED_TERMS.set({})
        try:
            yield
        finally:
            _PREPARED_TERMS.reset(token)

    def __init__(
        self,
        *,
        catalog_path: Path | None = None,
        state_path: Path | None = None,
        knowledge_graph_db_path: Path | None = None,
    ) -> None:
        self.state_path = Path(
            state_path or get_path_manager().taxonomy_state_path
        )
        self.knowledge_graph_db_path = Path(
            knowledge_graph_db_path or question_bank_db_path()
        )
        self.catalog_path = Path(catalog_path or _CATALOG_PATH)
        self._catalog_is_explicit = catalog_path is not None
        try:
            if catalog_path is not None:
                catalog_payload = _read_json(self.catalog_path)
            else:
                active_release = (
                    load_active_release(self.knowledge_graph_db_path)
                    if self.knowledge_graph_db_path.is_file()
                    else None
                )
                catalog_payload = (
                    load_taxonomy_catalog_for_release(active_release)
                    if active_release is not None
                    else _read_json(self.catalog_path)
                )
            self._catalog = _validate_catalog(
                catalog_payload, source=self.catalog_path
            )
        except (
            OSError,
            ValueError,
            json.JSONDecodeError,
            TaxonomyValidationError,
        ) as exc:
            raise TaxonomyStorageError(
                f"Controlled taxonomy catalog is unavailable: {self.catalog_path}"
            ) from exc
        self._catalogs_by_revision: dict[int, dict[str, Any]] = {
            int(self._catalog["revision"]): self._catalog
        }
        self._state_cache_key: tuple[Any, ...] | None = None
        self._state_cache: dict[str, Any] | None = None

    def _catalog_for_revision(self, revision: int) -> dict[str, Any]:
        cached = self._catalogs_by_revision.get(revision)
        if cached is not None:
            return cached
        try:
            installed = load_installed_release(self.knowledge_graph_db_path, taxonomy_revision=revision)
            release = installed or load_release_for_taxonomy_revision(revision)
            catalog = _validate_catalog(
                load_taxonomy_catalog_for_release(release),
                source=Path(f"taxonomy-revision-{revision}"),
            )
        except (
            OSError,
            ValueError,
            json.JSONDecodeError,
            TaxonomyValidationError,
        ) as exc:
            raise TaxonomyStorageError(
                f"Controlled taxonomy revision {revision} is unavailable"
            ) from exc
        self._catalogs_by_revision[revision] = catalog
        return catalog

    def _prompt_catalog(self) -> dict[str, Any]:
        if (
            self._catalog_is_explicit
            or not self.knowledge_graph_db_path.is_file()
        ):
            return self._catalog
        with closing(sqlite3.connect(self.knowledge_graph_db_path.resolve().as_uri() + '?mode=ro', uri=True)) as connection:
            try:
                row = connection.execute(
                    "SELECT taxonomy_revision FROM knowledge_graph_releases WHERE status='active'").fetchone()
            except sqlite3.OperationalError:
                row = None
        if row is None:
            return self._catalog
        return self._catalog_for_revision(int(row[0]))

    def _read_state_unlocked(
        self,
        *,
        catalog: Mapping[str, Any] | None = None,
        loaded: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        selected_catalog = catalog or self._catalog
        if not self.state_path.exists():
            return _empty_state(selected_catalog)
        failures: list[Exception] = []
        for candidate in (self.state_path, _backup_path(self.state_path)):
            if not candidate.is_file():
                continue
            try:
                return _validate_state(
                    loaded if candidate == self.state_path and loaded is not None else _read_json(candidate),
                    catalog=selected_catalog,
                    source=candidate,
                )
            except (OSError, json.JSONDecodeError, TaxonomyValidationError) as exc:
                failures.append(exc)
        raise TaxonomyStorageError(
            "Taxonomy state and backup are both unavailable or invalid"
        ) from (failures[-1] if failures else None)

    def _read_state(
        self,
        *,
        catalog: Mapping[str, Any] | None = None,
        approved_terms_only: bool = False,
        read_only: bool = False,
        operation_tokens: Iterable[str] = (),
    ) -> dict[str, Any]:
        with _PROCESS_LOCK:
            selected_catalog = catalog or self._catalog
            cache_key = (
                _file_signature(self.state_path),
                _file_signature(_backup_path(self.state_path)),
                selected_catalog.get("catalog_id"),
                selected_catalog.get("revision"),
            )
            if self._state_cache is None or cache_key != self._state_cache_key:
                self._state_cache = self._read_state_unlocked(catalog=selected_catalog)
                if self._state_cache["approved_terms"]:
                    # Validate overlay aliases once when that saved state changes.
                    self._combined_terms(self._state_cache, catalog=selected_catalog,
                                         include_details=False)
                self._state_cache_key = (
                    _file_signature(self.state_path),
                    _file_signature(_backup_path(self.state_path)),
                    selected_catalog.get("catalog_id"),
                    selected_catalog.get("revision"),
                )
            if approved_terms_only:
                return {"approved_terms": copy.deepcopy(self._state_cache["approved_terms"]),
                        "revision": self._state_cache['revision']}
            if read_only:
                state = {key: value for key, value in self._state_cache.items()
                         if key not in {"proposals", "applied_operations", "observation_lifecycle"}}
                state['proposals'] = [{key: proposal[key] for key in ('dimension', 'normalized_name', 'status')}
                                      for proposal in self._state_cache['proposals']]
                tokens = set(operation_tokens)
                state['applied_operations'] = [
                    operation for operation in self._state_cache['applied_operations']
                    if operation['request_token'] in tokens
                ] if tokens else []
                return copy.deepcopy(state)
            return copy.deepcopy(self._state_cache)

    def _combined_terms(
        self,
        state: Mapping[str, Any],
        *,
        catalog: Mapping[str, Any] | None = None,
        include_details: bool = True,
        dimensions: set[str] | None = None,
        index_names: bool = True,
        borrow_details: bool = False,
    ) -> tuple[
        list[dict[str, Any]],
        dict[tuple[str, str], dict[str, Any]],
        dict[tuple[str, str], dict[str, Any]],
    ]:
        selected_catalog = catalog or self._catalog
        prepared = _PREPARED_TERMS.get()
        prepared_key = (id(self), selected_catalog['catalog_id'], selected_catalog['revision'],
               state.get('revision', id(state)), include_details,
               None if dimensions is None else frozenset(dimensions), index_names, borrow_details)
        if prepared is not None and prepared_key in prepared:
            return prepared[prepared_key]
        def copy_term(term):
            if include_details:
                return dict(term) if borrow_details else copy.deepcopy(term)
            # Name lookup does not use definitions, examples or source bodies.
            return {key: term[key] for key in (
                "id", "dimension", "name", "aliases", "status", "legacy_names", "legacy_ids"
            ) if key in term}
        overridden_dimensions = {term["id"]: term["dimension"] for term in state["approved_terms"]}
        by_id = {
            term["id"]: copy_term(term)
            for term in selected_catalog["terms"]
            if dimensions is None or overridden_dimensions.get(term["id"], term["dimension"]) in dimensions
        }
        for term in state["approved_terms"]:
            if dimensions is not None and term["dimension"] not in dimensions:
                continue
            # Keep catalog-only retrieval metadata when a teacher overlay changes
            # aliases/status for an existing base term.
            combined = copy_term(by_id.get(term["id"], {}))
            combined.update(copy_term(term))
            by_id[term["id"]] = combined
        terms = sorted(
            by_id.values(),
            key=lambda item: (
                ALLOWED_DIMENSIONS.index(item["dimension"]),
                item["name"],
                item["id"],
            ),
        )
        if not index_names:
            if prepared is not None:
                prepared[prepared_key] = (terms, {}, {})
            return terms, {}, {}
        canonical_owners = {
            (term["dimension"], _normalized_name(term["name"])): term["id"]
            for term in terms
            if term["status"] == _ACTIVE_TERM_STATUS
        }
        alias_index: dict[tuple[str, str], dict[str, Any]] = {}
        legacy_candidates: dict[
            tuple[str, str], list[dict[str, Any]]
        ] = {}
        for term in terms:
            if term["status"] != _ACTIVE_TERM_STATUS:
                continue
            for position, value in enumerate(
                (term["id"], term["name"], *term["aliases"])
            ):
                key = (term["dimension"], _normalized_name(value))
                # A newer catalog canonical name wins over an alias retained in
                # an older machine-local overlay. The state file stays untouched.
                canonical_owner = canonical_owners.get(key)
                if position >= 2 and canonical_owner not in (None, term["id"]):
                    continue
                owner = alias_index.get(key)
                if owner is not None and owner["id"] != term["id"]:
                    raise TaxonomyStorageError(
                        f"Ambiguous approved taxonomy alias: {value}"
                    )
                alias_index[key] = term
            for value in (
                *term.get("legacy_names", []),
                *term.get("legacy_ids", []),
            ):
                normalized = _normalized_name(value)
                if normalized:
                    key = (term["dimension"], normalized)
                    legacy_candidates.setdefault(key, []).append(term)
        legacy_index = {
            key: owners[0]
            for key, owners in legacy_candidates.items()
            if len({owner["id"] for owner in owners}) == 1
        }
        result = terms, alias_index, legacy_index
        if prepared is not None:
            prepared[prepared_key] = result
        return result

    def snapshot(
        self,
        *,
        knowledge_catalog_revision: int | None = None,
    ) -> dict[str, Any]:
        if (
            knowledge_catalog_revision is not None
            and type(knowledge_catalog_revision) is not int
        ):
            raise TaxonomyValidationError(
                "knowledge_catalog_revision must be an integer"
            )
        catalog = (
            self._catalog_for_revision(knowledge_catalog_revision)
            if knowledge_catalog_revision is not None
            else self._prompt_catalog()
        )
        state = self._read_state(catalog=catalog, read_only=True)
        terms, _, _ = self._combined_terms(
            state, catalog=catalog, include_details=False, index_names=False,
        )
        active_by_dimension = {
            dimension: [
                _term_public(term)
                for term in terms
                if term["dimension"] == dimension
                and term["status"] == _ACTIVE_TERM_STATUS
            ]
            for dimension in ALLOWED_DIMENSIONS
        }
        retired = [
            _term_public(term)
            for term in terms
            if term["status"] == "retired"
        ]
        return {
            "schema_version": 1,
            "revision": state["revision"],
            "base_catalog_id": catalog["catalog_id"],
            "base_catalog_revision": catalog["revision"],
            "allowed_dimensions": list(ALLOWED_DIMENSIONS),
            "terms_by_dimension": active_by_dimension,
            "retired_terms": retired,
            "pending_proposal_count": sum(
                proposal["status"] == "pending"
                for proposal in state["proposals"]
            ),
            "reference_candidate_count": len(
                catalog["reference_candidates"]
            ),
        }

    def catalog(self) -> dict[str, Any]:
        """Return the public controlled catalog used by the review UI."""

        snapshot = self.snapshot()
        return {
            "schema_version": 1,
            "catalog_id": snapshot["base_catalog_id"],
            "revision": snapshot["revision"],
            "dimensions": snapshot["terms_by_dimension"],
        }

    def resolve_term(
        self,
        dimension: str,
        value: object,
        *,
        knowledge_catalog_revision: int | None = None,
    ) -> dict[str, Any] | None:
        dimension = _text(dimension)
        if dimension not in _DIMENSION_SET:
            return None
        if (
            knowledge_catalog_revision is not None
            and type(knowledge_catalog_revision) is not int
        ):
            raise TaxonomyValidationError(
                "knowledge_catalog_revision must be an integer"
            )
        catalog = (
            self._catalog_for_revision(knowledge_catalog_revision)
            if knowledge_catalog_revision is not None
            else self._catalog
        )
        state = self._read_state(catalog=catalog)
        terms, alias_index, legacy_index = self._combined_terms(
            state,
            catalog=catalog,
            include_details=False,
        )
        key = (dimension, _normalized_name(value))
        term = alias_index.get(key)
        if term is None:
            term = legacy_index.get(key)
        if term is None:
            term = unique_catalog_term(dimension, value, terms)
        return _term_public(term) if term is not None else None

    def resolve_teacher_term(
        self, dimension: str, value: object
    ) -> dict[str, Any] | None:
        """Resolve only an active term explicitly created by teacher review."""

        wanted_dimension = _text(dimension)
        normalized = _normalized_name(value)
        if wanted_dimension not in _DIMENSION_SET or not normalized:
            return None
        state = self._read_state()
        for term in state["approved_terms"]:
            if (
                term.get("origin") != "teacher"
                or term.get("status") != _ACTIVE_TERM_STATUS
                or term.get("dimension") != wanted_dimension
            ):
                continue
            if normalized in {
                _normalized_name(term.get("id")),
                _normalized_name(term.get("name")),
                *(
                    _normalized_name(alias)
                    for alias in term.get("aliases", [])
                ),
            }:
                return _term_public(term)
        return None

    def identity_lookup(self) -> dict[str, dict[str, str]]:
        """Return internal same-dimension lookup values for stored tags.

        Hidden legacy names and IDs are included for local reads and filters,
        but this map is never returned by the catalog API or sent to the model.
        """

        state = self._read_state(approved_terms_only=True)
        _, alias_index, legacy_index = self._combined_terms(state, include_details=False)
        lookup = {dimension: {} for dimension in ALLOWED_DIMENSIONS}
        for index in (alias_index, legacy_index):
            for (dimension, normalized), term in index.items():
                lookup[dimension][normalized] = term["name"]
        return lookup

    def identity_and_teacher_lookup(
        self,
    ) -> tuple[dict[str, dict[str, str]], dict[str, dict[str, str]]]:
        """Build every question-read lookup from one state snapshot."""

        state = self._read_state(approved_terms_only=True)
        _, alias_index, legacy_index = self._combined_terms(state, include_details=False)
        identity = {dimension: {} for dimension in ALLOWED_DIMENSIONS}
        for index in (alias_index, legacy_index):
            for (dimension, normalized), term in index.items():
                identity[dimension][normalized] = term["name"]
        teacher = {dimension: {} for dimension in ALLOWED_DIMENSIONS}
        for term in state["approved_terms"]:
            dimension = str(term.get("dimension") or "")
            if (
                dimension not in teacher
                or term.get("origin") != "teacher"
                or term.get("status") != _ACTIVE_TERM_STATUS
            ):
                continue
            values = [term.get("id"), term.get("name"), *term.get("aliases", [])]
            for value in values:
                normalized = _normalized_name(value)
                if normalized:
                    teacher[dimension][normalized] = str(term["name"])
        return identity, teacher

    def snapshot_and_identity_lookup(
        self,
        *,
        taxonomy_revision: int | None = None,
    ) -> tuple[dict[str, Any], dict[str, dict[str, str]]]:
        """Return the public taxonomy and stored-tag lookup from one read."""

        catalog = (
            self._catalog_for_revision(taxonomy_revision)
            if taxonomy_revision is not None and not self._catalog_is_explicit
            else self._prompt_catalog()
        )
        state = self._read_state(catalog=catalog)
        terms, alias_index, legacy_index = self._combined_terms(
            state,
            catalog=catalog,
        )
        active_by_dimension = {
            dimension: [
                _term_public(term)
                for term in terms
                if term["dimension"] == dimension
                and term["status"] == _ACTIVE_TERM_STATUS
            ]
            for dimension in ALLOWED_DIMENSIONS
        }
        snapshot = {
            "schema_version": 1,
            "revision": state["revision"],
            "base_catalog_id": catalog["catalog_id"],
            "base_catalog_revision": catalog["revision"],
            "allowed_dimensions": list(ALLOWED_DIMENSIONS),
            "terms_by_dimension": active_by_dimension,
            "retired_terms": [
                _term_public(term)
                for term in terms
                if term["status"] == "retired"
            ],
            "pending_proposal_count": sum(
                proposal["status"] == "pending"
                for proposal in state["proposals"]
            ),
            "reference_candidate_count": len(catalog["reference_candidates"]),
        }
        identity = {dimension: {} for dimension in ALLOWED_DIMENSIONS}
        for index in (alias_index, legacy_index):
            for (dimension, normalized), term in index.items():
                identity[dimension][normalized] = term["name"]
        return snapshot, identity

    def expand_filter_values(
        self, dimension: str, canonical_values: Iterable[object]
    ) -> tuple[str, ...]:
        dimension = _text(dimension)
        if dimension not in _DIMENSION_SET:
            return ()
        state = self._read_state()
        _, alias_index, legacy_index = self._combined_terms(state)
        expanded: list[str] = []
        for value in canonical_values:
            term = alias_index.get((dimension, _normalized_name(value)))
            if term is None:
                term = legacy_index.get(
                    (dimension, _normalized_name(value))
                )
            if term is None:
                text = _text(value)
                if text:
                    expanded.append(text)
                continue
            expanded.extend(
                [
                    term["id"],
                    term["name"],
                    *term["aliases"],
                    *term.get("legacy_names", []),
                    *term.get("legacy_ids", []),
                ]
            )
        return tuple(_unique_text(expanded))

    def prompt_contracts(
        self,
        contexts: Mapping[object, object],
        *, knowledge_ids: Mapping[object, set[str]] | None = None,
    ) -> dict[object, dict[str, Any]]:
        """Build isolated per-question candidate contracts from one snapshot."""

        catalog = self._prompt_catalog()
        state = self._read_state(catalog=catalog, read_only=True)
        terms, _alias_index, _legacy_index = self._combined_terms(
            state,
            catalog=catalog,
            index_names=False,
            borrow_details=True,
        )
        active_by_dimension = {
            dimension: [
                term
                for term in terms
                if term["dimension"] == dimension
                and term["status"] == _ACTIVE_TERM_STATUS
            ]
            for dimension in ALLOWED_DIMENSIONS
        }
        knowledge_release = _knowledge_release_prompt_contract(
            self.knowledge_graph_db_path,
            taxonomy_revision=int(catalog["revision"]),
        )
        fixed_scope = all(bool(_scoped_volume_contract(_context_mapping(context))[1])
                          for context in contexts.values())
        # Term phrase features are question-independent; compute them once per
        # snapshot so every context only scores against its own queries.
        term_features = {
            dimension: [
                _term_phrase_features(term) for term in terms_list
                if dimension != "knowledge" or not fixed_scope or term["id"] in knowledge_release.get("skill_terms", {})
            ]
            for dimension, terms_list in active_by_dimension.items()
        }
        phrases: list[tuple[str, str, int, int]] = []
        postings: dict[str, list[int]] = {}
        short_phrases: list[int] = []
        for dimension, terms_list in active_by_dimension.items():
            scored = [term for term in terms_list if dimension != "knowledge" or not fixed_scope
                      or term["id"] in knowledge_release.get("skill_terms", {})]
            for term, features in zip(scored, term_features[dimension]):
                for text, pairs, exact, overlap in features:
                    if not text:
                        continue
                    position = len(phrases)
                    phrases.append((term['id'], text, exact, overlap))
                    if len(text) < 2:
                        short_phrases.append(position)
                    for pair in pairs:
                        postings.setdefault(pair, []).append(position)
        prepared_queries: dict[str, dict[str, int]] = {}

        def query_scores(query: str) -> Mapping[str, int]:
            if query not in prepared_queries:
                hits: dict[int, int] = {}
                for pair in _bigrams(query):
                    for position in postings.get(pair, ()):
                        hits[position] = hits.get(position, 0) + 1
                scores: dict[str, int] = {}
                for position in hits.keys() | set(short_phrases):
                    term_id, text, exact, overlap = phrases[position]
                    score = hits.get(position, 0) * overlap
                    if text in query:
                        score = max(score, exact)
                    if score > scores.get(term_id, 0):
                        scores[term_id] = score
                prepared_queries[query] = scores
            return prepared_queries[query]

        return {
            key: self._prompt_contract_from_snapshot(
                context,
                revision=state["revision"],
                active_by_dimension=active_by_dimension,
                query_scores=query_scores,
                knowledge_release=knowledge_release,
                knowledge_ids=knowledge_ids.get(key) if knowledge_ids is not None else None,
            )
            for key, context in contexts.items()
        }

    def prompt_contract(self, context: object = None) -> dict[str, Any]:
        return self.prompt_contracts({"single": context})["single"]

    def complete_attribute_candidates(self) -> dict[str, list[dict[str, Any]]]:
        """Unranked published attributes, with the same boundaries as round A."""
        catalog = self._prompt_catalog()
        state = self._read_state(catalog=catalog, read_only=True)
        terms, _, _ = self._combined_terms(state, catalog=catalog, index_names=False,
                                         borrow_details=True)
        return {dimension: [{"id": term['id'], "name": term['name'],
            **definition_for_attribute(term['name']), **{key: copy.deepcopy(term[key])
                for key in ('definition', 'include_scope', 'exclude_scope', 'anchors') if key in term}}
            for term in terms if term['dimension'] == dimension and term['status'] == _ACTIVE_TERM_STATUS]
            for dimension in ('ability', 'method', 'thought', 'model', 'special_type')}

    def type_candidates(
        self,
        contexts: Mapping[object, object],
    ) -> dict[object, list[dict[str, Any]]]:
        """Type rows prompt_contracts would offer per context, without term scoring."""

        catalog = self._prompt_catalog()
        knowledge_release = _knowledge_release_prompt_contract(
            self.knowledge_graph_db_path,
            taxonomy_revision=int(catalog["revision"]),
        )
        by_scope: dict[tuple, list[dict[str, Any]]] = {}
        result: dict[object, list[dict[str, Any]]] = {}
        for key, context in contexts.items():
            values = _context_mapping(context)
            entrance, volume_contract = _scoped_volume_contract(values)
            scope = (str((volume_contract or {}).get("id") or ""), entrance,
                     _text(values.get("type_candidate_scope")))
            if scope not in by_scope:
                by_scope[scope] = _type_candidate_rows(values, volume_contract, knowledge_release)
            result[key] = [dict(row) for row in by_scope[scope]]
        return result

    def _prompt_contract_from_snapshot(
        self,
        context: object,
        *,
        revision: int,
        active_by_dimension: Mapping[str, list[dict[str, Any]]],
        query_scores: Callable[[str], Mapping[str, int]],
        knowledge_release: Mapping[str, Any],
        knowledge_ids: set[str] | None = None,
    ) -> dict[str, Any]:
        values = _context_mapping(context)
        entrance, volume_contract = _scoped_volume_contract(values)
        scoped_knowledge_nodes = (
            eligible_curriculum_knowledge_nodes(load_curriculum_catalog()["volumes"][-1]["id"] if entrance else volume_contract["id"])
            if volume_contract is not None
            else ()
        )
        scoped_knowledge_by_id = {
            str(item["id"]): item for item in scoped_knowledge_nodes
        }
        if volume_contract is not None:
            allowed_volumes = set(volume_contract.get('eligible_knowledge_volume_ids', []))
            if entrance:
                allowed_volumes = {v['id'] for v in load_curriculum_catalog()['volumes']}
            for term in active_by_dimension['knowledge']:
                node = curriculum_knowledge_node(term['id'])
                if node and node['volume_id'] in allowed_volumes:
                    scoped_knowledge_by_id.setdefault(term['id'], node)
        question_text = _text(values.get("question_text") or values.get("text"))
        answer_text = _text(values.get("answer_text"))
        question_type = _text(values.get("question_type"))
        grade_text = " ".join(
            filter(
                None,
                (
                    _text(values.get("grade")),
                    _text(values.get("semester")),
                    _text(values.get("exam_type")),
                ),
            )
        )
        weighted_queries = tuple(
            (query, weight, _bigrams(query))
            for query, weight in (
                (_normalized_name(question_text), 5),
                (_normalized_name(answer_text), 3),
                (_normalized_name(question_type), 2),
                (_normalized_name(grade_text), 2),
            )
        )
        has_query = any(query for query, _weight, _pairs in weighted_queries)
        query_weights = [(query_scores(query), weight)
                         for query, weight, _pairs in weighted_queries if query]

        def term_score(term_id: str) -> int:
            return max((scores.get(term_id, 0) * weight for scores, weight in query_weights), default=0)

        candidates: dict[str, list[dict[str, Any]]] = {}
        allowed_term_ids: dict[str, list[str]] = {}
        truncated: dict[str, bool] = {}
        ranked_knowledge_ids = None
        if scoped_knowledge_by_id:
            selected_volume_order = max(
                (int(item.get("volume_order") or 0) for item in scoped_knowledge_by_id.values()),
                default=0,
            )
            ranked_knowledge_ids = set(scoped_knowledge_by_id)
            ranked_knowledge_ids.update(
                key for key, item in (knowledge_release.get("skill_terms") or {}).items()
                if int(item.get("volume_order") or 0) <= selected_volume_order
            )
        for dimension in ALLOWED_DIMENSIONS:
            ranked_terms = active_by_dimension[dimension]
            if dimension == 'knowledge' and ranked_knowledge_ids is not None and any(
                    term.get('origin') == 'xkw_bnu_curriculum_2026_08_05'
                    and term['id'] in scoped_knowledge_by_id for term in ranked_terms):
                # Other curriculum nodes and later skills cannot enter this
                # question's selected ids. Do not rank those discarded terms.
                ranked_terms = [term for term in ranked_terms if term['id'] in ranked_knowledge_ids]
            ranked = sorted(
                (
                    (term_score(term['id']) if dimension != "knowledge"
                     or ranked_knowledge_ids is None or term["id"] in ranked_knowledge_ids else 0, term)
                    for term in ranked_terms
                ),
                key=lambda item: (-item[0], item[1]["name"], item[1]["id"]),
            )
            if dimension == "curriculum" and volume_contract is not None:
                allowed_chapter_ids = {
                    str(item["id"])
                    for item in volume_contract["chapters"]
                }
                eligible = [
                    item for item in ranked if item[1]["id"] in allowed_chapter_ids
                ]
            elif dimension == "knowledge":
                release_term_ids = set(knowledge_release["terms"])
                eligible = [
                    item
                    for item in ranked
                    if item[1]["id"] in release_term_ids
                    or item[1].get("origin") == "teacher"
                ]
                governed_curriculum_ids = {
                    term["id"]
                    for _score, term in eligible
                    if term.get("origin")
                    == "xkw_bnu_curriculum_2026_08_05"
                }
                if governed_curriculum_ids:
                    if volume_contract is None:
                        eligible = [
                            item
                            for item in eligible
                            if item[1].get("origin") == "teacher"
                        ]
                    else:
                        allowed_knowledge_ids = set(scoped_knowledge_by_id)
                        eligible = [
                            item
                            for item in eligible
                            if item[1]["id"] in allowed_knowledge_ids
                        ]
            elif dimension in {
                "ability",
                "method",
                "thought",
                "model",
                "special_type",
            }:
                eligible = ranked
            elif not has_query:
                eligible = []
            else:
                eligible = [item for item in ranked if item[0] > 0]
            if dimension == "knowledge" and scoped_knowledge_by_id:
                term_by_id = {term["id"]: term for _score, term in eligible}
                selected = [
                    term_by_id[node_id]
                    for node_id in scoped_knowledge_by_id
                    if node_id in term_by_id
                ]
                skill_terms = knowledge_release.get("skill_terms") or {}
                selected.extend(
                    term
                    for _score, term in ranked
                    if int(
                        (
                            skill_terms.get(term["id"]) or {}
                        ).get("volume_order")
                        or 0
                    )
                    <= selected_volume_order
                    and term["id"] in skill_terms
                )
            else:
                selected = [
                    term
                    for _score, term in (
                        eligible[:8] if dimension == "curriculum" else eligible
                    )
                ]
            truncated[dimension] = len(eligible) > len(selected)
            if dimension == "knowledge":
                release_terms = knowledge_release["terms"]
                skill_terms = knowledge_release.get("skill_terms") or {}
                volume_id = (
                    str(volume_contract["id"])
                    if volume_contract is not None
                    else ""
                )
                knowledge_candidates: list[dict[str, Any]] = []
                for term in selected:
                    if knowledge_ids is not None and term['id'] not in knowledge_ids:
                        continue
                    metadata = scoped_knowledge_by_id.get(term["id"])
                    skill_meta = skill_terms.get(term["id"])
                    item = {
                        "id": term["id"],
                        "name": term["name"],
                        **dict(
                            release_terms.get(
                                term["id"],
                                {
                                    "topic": "教师确认的新词观察",
                                    "usage": "temporary_observation",
                                },
                            )
                        ),
                    }
                    if metadata is not None and '_c' in str(term['id']) and metadata['level'] == 3:
                        metadata = {**metadata, 'label': term['name'].rsplit('知识点·', 1)[-1]}
                    if metadata is not None:
                        item.update(
                            {
                                "volume_id": metadata["volume_id"],
                                "level": metadata["level"],
                                "parent_id": metadata["parent_id"],
                                "label": metadata["label"],
                            }
                        )
                    elif skill_meta is not None:
                        item.update(
                            {
                                "volume_id": skill_meta["volume_id"],
                                "level": 4,
                                "parent_id": skill_meta["section_id"],
                                "label": term["name"],
                            }
                        )
                    if metadata is not None and int(metadata.get("level") or 0) >= 2:
                        if item.get("usage") not in {"do_not_use_as_knowledge", "temporary_observation"}:
                            item["usage"] = "mapped"
                        item["allowed_roles"] = (
                            ["direct", "supporting_prerequisite"]
                            if entrance or metadata.get("level") == 3 or str(metadata.get("volume_id") or "") == volume_id
                            else ["supporting_prerequisite"]
                        )
                    knowledge_candidates.append(item)
                candidates[dimension] = knowledge_candidates
            else:
                candidates[dimension] = [
                    {"id": term["id"], "name": term["name"], **definition_for_attribute(term["name"]), **{
                        key: copy.deepcopy(term[key]) for key in
                        ("definition", "include_scope", "exclude_scope", "anchors") if key in term
                    }}
                    for term in selected
                ]
            allowed_term_ids[dimension] = [term["id"] for term in selected]

        fingerprint = _fingerprint(
            {
                "revision": revision,
                "attribute_definition_revision": 12,
                "knowledge_graph_release_id": knowledge_release["release_id"],
                "allowed_term_ids": allowed_term_ids,
            }
        )
        retrieval_status = (
            "ok" if candidates["knowledge"] else "insufficient"
        )
        result = {
            "schema_version": 1,
            "attribute_definition_revision": 12,
            "taxonomy_revision": revision,
            "knowledge_graph_release_id": knowledge_release["release_id"],
            "knowledge_catalog_revision": knowledge_release[
                "taxonomy_revision"
            ],
            "candidate_fingerprint": fingerprint,
            "retrieval_status": retrieval_status,
            "allowed_dimensions": list(ALLOWED_DIMENSIONS),
            "candidates": candidates,
            "allowed_term_ids": allowed_term_ids,
            "truncated": truncated,
            "rules": {
                "selection": (
                    "每道题只能从它自己的对应维度候选词中选择；"
                    "不得跨维度混放。"
                ),
                "curriculum": "教材归属只选择年级上下册及章，不自由描述教学阶段。",
                "special_type": (
                    "特殊题型/考法描述可复用的呈现方式，不等同于选择、填空等基本题型。"
                ),
                "knowledge": (
                    "知识点只能从教师所选册别及以前册别的教材路径候选中选择；"
                    "优先选择能够可靠确定的最深节点，不能确定时选择最近的父节点。"
                ),
                "method": "只选本题实际使用的具体解题程序或构造办法。",
                "thought": "只选跨知识主题复用的通用思考策略，不与具体方法混放。",
                "model": "只选题目满足明确条件的稳定结构，不按图形外观或网络绰号自由命名。",
                "unknown": (
                    "各字段确无合适候选时可返回 proposed_tags；每个字段每题最多1个，仅保存到分类储备。"
                    "本地会先与完整正式词表匹配，仍未知才进入教师审核。"
                ),
                "forbidden_dimensions": [
                    "sub_skill",
                    "measured_skill",
                    "supporting_skill",
                ],
            },
            "output_shape": {
                "curriculum": ["term-id"],
                "knowledge": ["term-id"],
                "ability": ["term-id"],
                "method": ["term-id"],
                "thought": ["term-id"],
                "model": ["term-id"],
                "special_type": ["term-id"],
                "proposed_tags": [
                    {"dimension": "knowledge", "name": "新词", "reason": "原因"}
                ],
            },
        }
        if volume_contract is not None:
            result["curriculum_volume"] = volume_contract
            result['type_candidate_scope'] = 'cumulative'
            result["rules"]["curriculum"] = (
                "中考真题的教材归属从全初中已就绪目录的小节稳定 ID 中选择；模型返回 curriculum_sections，本地程序派生所属章节。"
                if entrance else
                "教材归属只能从当前册别的小节稳定 ID 中选择；"
                "模型返回 curriculum_sections，本地程序据此派生所属章节。"
            )
            result["output_shape"]["curriculum_sections"] = ["section-id"]
        if _text(values.get("type_candidate_scope")) == "junior":
            result["type_candidate_scope"] = "junior"
        selected_types = _type_candidate_rows(values, volume_contract, knowledge_release)
        if selected_types:
            result["candidates"]["knowledge"].extend(row for row in selected_types
                if knowledge_ids is None or row['id'] in knowledge_ids)
            result["allowed_term_ids"]["knowledge"].extend(row["id"] for row in selected_types)
            result["question_type_mode"] = True
            result["candidate_fingerprint"] = _fingerprint({"release_id": knowledge_release["release_id"],
                "allowed_term_ids": result["allowed_term_ids"]})
        return result

    def _classify(
        self,
        raw_analysis: Mapping[str, Any],
        *,
        state: Mapping[str, Any],
        allowed_term_ids: Mapping[str, object] | None = None,
        catalog: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        selected_catalog = catalog or self._catalog
        dimensions = {_RAW_FIELD_DIMENSIONS[field] for field, value in raw_analysis.items()
                      if value and field in _RAW_FIELD_DIMENSIONS}
        if any(raw_analysis.get(field) for field in ("proposed_tags", "proposed_terms")):
            dimensions.update(ALLOWED_DIMENSIONS)
        if "method" in dimensions:
            dimensions.add("thought")
        terms, alias_index, legacy_index = (
            self._combined_terms(state, catalog=selected_catalog, include_details=False,
                                 dimensions=dimensions, index_names=False)
            if dimensions else ([], {}, {})
        )
        prepared = _PREPARED_TERMS.get()
        canonical_key = ('canonical_names', id(terms))
        canonical_index = prepared.get(canonical_key) if prepared is not None else None
        if canonical_index is None:
            canonical_index = {(term['dimension'], term['name']): term for term in terms
                               if term['status'] == _ACTIVE_TERM_STATUS}
            if prepared is not None:
                prepared[canonical_key] = canonical_index
        names_indexed = False

        def index_names() -> None:
            nonlocal alias_index, legacy_index, names_indexed
            if not names_indexed:
                _, alias_index, legacy_index = self._combined_terms(
                    state, catalog=selected_catalog, include_details=False, dimensions=dimensions)
                names_indexed = True
        accepted_terms = {dimension: [] for dimension in ALLOWED_DIMENSIONS}
        accepted_fields: dict[str, list[str]] = {}
        unknown_by_key: dict[tuple[str, str], dict[str, str]] = {}
        retrieval_misses: list[dict[str, str]] = []
        proposal_overflow: list[dict[str, str]] = []
        local_adoptions: list[dict[str, str]] = []
        free_keys: set[tuple[str, str]] = set()
        ignored_fields: list[str] = []
        restricted = isinstance(allowed_term_ids, Mapping)
        allowed_ids: dict[str, set[str]] = {
            dimension: {
                _text(value)
                for value in (
                    allowed_term_ids.get(dimension, [])
                    if restricted
                    else []
                )
                if _text(value)
            }
            for dimension in ALLOWED_DIMENSIONS
        }
        scoped_leaf_index = None

        def scoped_leaf(key):
            nonlocal scoped_leaf_index
            if scoped_leaf_index is None:
                scoped_leaf_candidates: dict[
                    tuple[str, str], list[dict[str, Any]]
                ] = {}
                if restricted:
                    for term in terms:
                        dimension = str(term.get("dimension") or "")
                        if (
                            term.get("status") != _ACTIVE_TERM_STATUS
                            or dimension != "knowledge"
                            or dimension not in allowed_ids
                            or str(term.get("id") or "") not in allowed_ids[dimension]
                        ):
                            continue
                        leaf_name = str(term.get("name") or "").rsplit("｜", 1)[-1].strip()
                        key = (dimension, _normalized_name(leaf_name))
                        if key[1]:
                            scoped_leaf_candidates.setdefault(key, []).append(term)
                scoped_leaf_index = {
                    key: owners[0]
                    for key, owners in scoped_leaf_candidates.items()
                    if len({str(owner.get("id") or "") for owner in owners}) == 1
                }

            return scoped_leaf_index.get(key)

        def nearest_term(dimension: str, name: str) -> dict[str, Any] | None:
            wanted = _bigrams(name)
            if not wanted:
                return None
            ranked: list[tuple[float, str, dict[str, Any]]] = []
            for candidate in terms:
                if (
                    candidate["dimension"] != dimension
                    or candidate["status"] != _ACTIVE_TERM_STATUS
                ):
                    continue
                candidate_pairs = _bigrams(candidate["name"])
                union = wanted | candidate_pairs
                similarity = (
                    len(wanted & candidate_pairs) / len(union)
                    if union
                    else 0.0
                )
                ranked.append(
                    (similarity, candidate["name"], candidate)
                )
            if not ranked:
                return None
            similarity, _name, candidate = max(
                ranked,
                key=lambda item: (item[0], item[1]),
            )
            return candidate if similarity >= 0.2 else None

        def reserve_free_slot(
            key: tuple[str, str],
            *,
            dimension: str,
            name: str,
            source_field: str,
        ) -> bool:
            if key in free_keys:
                return True
            limit = 1 if restricted else 2
            used = sum(item[0] == dimension for item in free_keys) if restricted else len(free_keys)
            if used >= limit:
                proposal_overflow.append(
                    {
                        "dimension": dimension,
                        "name": name,
                        "source_field": source_field,
                    }
                )
                return False
            free_keys.add(key)
            return True

        def accept(
            dimension: str,
            term: Mapping[str, Any],
            *,
            source_field: str,
        ) -> None:
            if not any(
                existing["id"] == term["id"]
                for existing in accepted_terms[dimension]
            ):
                accepted_terms[dimension].append(_term_public(term))
            output_field = source_field
            source_dimension = _RAW_FIELD_DIMENSIONS.get(source_field)
            if source_dimension is not None and source_dimension != dimension:
                output_field = _DIMENSION_PRIMARY_FIELD[dimension]
            accepted_fields.setdefault(output_field, [])
            if term["name"] not in accepted_fields[output_field]:
                accepted_fields[output_field].append(term["name"])

        def exact_composite_terms(
            dimension: str,
            name: str,
        ) -> list[dict[str, Any]]:
            if dimension != "curriculum":
                return []
            parts = [
                part.strip()
                for part in re.split(r"[,，、;；\n]+", name)
                if part.strip()
            ]
            if len(parts) < 2:
                return []
            resolved: list[dict[str, Any]] = []
            for part in parts:
                term = alias_index.get((dimension, _normalized_name(part)))
                if term is None:
                    return []
                if not any(existing["id"] == term["id"] for existing in resolved):
                    resolved.append(term)
            return resolved if len(resolved) >= 2 else []

        sanitized_scopes: dict[
            str, list[tuple[dict[str, Any], frozenset[str]]]
        ] = {}

        def sanitized_candidates(
            dimension: str,
        ) -> list[tuple[dict[str, Any], frozenset[str]]]:
            # Deterministic pre-merge rules only ever look inside the same
            # candidate scope the model was given: in restricted mode that is
            # the teacher-selected allowed_term_ids boundary.
            if dimension not in sanitized_scopes:
                entries: list[tuple[dict[str, Any], frozenset[str]]] = []
                if not restricted or allowed_ids[dimension]:
                    scope = allowed_ids[dimension] if restricted else None
                    entries = [
                        (term, _sanitized_match_keys(term["name"]))
                        for term in terms
                        if term["dimension"] == dimension
                        and term["status"] == _ACTIVE_TERM_STATUS
                        and (scope is None or term["id"] in scope)
                    ]
                sanitized_scopes[dimension] = entries
            return sanitized_scopes[dimension]

        def local_rule_match(
            dimension: str,
            name: str,
        ) -> tuple[dict[str, Any] | None, str]:
            # Three deterministic layers, each adopting only an unambiguous
            # hit: sanitized catalog name, curriculum-verb stripping, then
            # unique containment with a minimum stem length.  Only knowledge
            # proposals use them: path-prefixed display names and
            # curriculum-standard verb prefixes are knowledge-specific, and
            # composite curriculum expressions must never be partially
            # adopted through containment.
            if dimension != "knowledge":
                return None, ""
            entries = sanitized_candidates(dimension)
            if not entries:
                return None, ""
            normalized = _normalized_name(name)
            exact_hits = {
                term["id"]: term
                for term, keys in entries
                if normalized in keys
            }
            if len(exact_hits) == 1:
                return next(iter(exact_hits.values())), "sanitized_name"
            if exact_hits:
                return None, ""
            stripped = _normalized_name(_strip_curriculum_verb(name))
            if stripped and stripped != normalized:
                verb_hits = {
                    term["id"]: term
                    for term, keys in entries
                    if stripped in keys
                }
                if len(verb_hits) == 1:
                    return next(iter(verb_hits.values())), "verb_stripped"
                if verb_hits:
                    return None, ""
            containment_hits: dict[str, dict[str, Any]] = {}
            for term, keys in entries:
                for key in keys:
                    shorter, longer = sorted((normalized, key), key=len)
                    if (
                        shorter != longer
                        and len(shorter) >= _MIN_UNIQUE_STEM_LENGTH
                        and shorter in longer
                    ):
                        containment_hits[term["id"]] = term
                        break
            if len(containment_hits) == 1:
                return next(iter(containment_hits.values())), (
                    "unique_containment"
                )
            return None, ""

        def classify_one(
            dimension: str,
            name: str,
            reason: str,
            *,
            source_field: str,
            definition: str = "",
            nearest_id: str = "",
            why_not_reuse: str = "",
        ) -> None:
            key = (dimension, _normalized_name(name))
            if not key[1]:
                return
            term = canonical_index.get((dimension, name))
            if term is None:
                index_names()
                term = alias_index.get(key)
            if term is None:
                term = legacy_index.get(key)
            if term is None:
                # Curriculum knowledge candidates are intentionally shown to
                # the model as concise leaf labels while the controlled
                # vocabulary stores their full tree path.  Within the closed
                # per-question scope, a unique leaf is an exact stable-ID
                # match, not a new taxonomy proposal.
                term = scoped_leaf(key)
            if term is None and dimension == "method":
                thought_key = ("thought", key[1])
                term = alias_index.get(thought_key)
                if term is None:
                    term = legacy_index.get(thought_key)
            if term is not None:
                resolved_dimension = term["dimension"]
                within_candidates = (
                    not restricted
                    or term["id"] in allowed_ids[resolved_dimension]
                )
                if not within_candidates:
                    retrieval_misses.append(
                        {
                            "dimension": resolved_dimension,
                            "submitted_name": name,
                            "canonical_id": term["id"],
                            "canonical_name": term["name"],
                            "source_field": source_field,
                        }
                    )
                    if (
                        resolved_dimension == "knowledge"
                        and int(selected_catalog["revision"]) >= 4
                    ):
                        return
                accept(resolved_dimension, term, source_field=source_field)
                return
            adopted = unique_catalog_term(
                dimension,
                name,
                terms,
                allowed_ids=(
                    allowed_ids[dimension]
                    if restricted and allowed_ids[dimension]
                    else None
                ),
            )
            if adopted is None and restricted and allowed_ids[dimension]:
                adopted = unique_catalog_term(dimension, name, terms)
            if adopted is None and dimension == "method":
                adopted = unique_catalog_term(
                    "thought",
                    name,
                    terms,
                    allowed_ids=(
                        allowed_ids["thought"]
                        if restricted and allowed_ids["thought"]
                        else None
                    ),
                )
                if adopted is None and restricted and allowed_ids["thought"]:
                    adopted = unique_catalog_term("thought", name, terms)
            if adopted is not None:
                resolved_dimension = str(adopted.get("dimension") or dimension)
                within_candidates = (
                    not restricted
                    or adopted["id"] in allowed_ids[resolved_dimension]
                )
                if not within_candidates:
                    retrieval_misses.append(
                        {
                            "dimension": resolved_dimension,
                            "submitted_name": name,
                            "canonical_id": adopted["id"],
                            "canonical_name": adopted["name"],
                            "source_field": source_field,
                        }
                    )
                    if (
                        resolved_dimension == "knowledge"
                        and int(selected_catalog["revision"]) >= 4
                    ):
                        return
                accept(resolved_dimension, adopted, source_field=source_field)
                return
            # A value known in another controlled dimension is misplaced model
            # output, not a new term.  The only intentional cross-dimension
            # compatibility is the old combined method field handled above.
            if any(
                alias_index.get((other_dimension, key[1])) is not None
                or legacy_index.get((other_dimension, key[1])) is not None
                for other_dimension in ALLOWED_DIMENSIONS
                if other_dimension != dimension
            ):
                return
            composite_terms = exact_composite_terms(dimension, name)
            if composite_terms:
                for composite_term in composite_terms:
                    accept(
                        dimension,
                        composite_term,
                        source_field=source_field,
                    )
                return
            # Deterministic local pre-merge: adopt an existing term only when
            # one layered rule hits exactly one candidate in scope. Ambiguous
            # or short-stem matches keep the current pending-proposal path.
            rule_term, rule_name = local_rule_match(dimension, name)
            if rule_term is not None:
                accept(dimension, rule_term, source_field=source_field)
                local_adoptions.append(
                    {
                        "dimension": dimension,
                        "submitted_name": name,
                        "rule": rule_name,
                        "canonical_id": rule_term["id"],
                        "canonical_name": rule_term["name"],
                        "source_field": source_field,
                    }
                )
                return
            # A per-question model contract is closed for every optional
            # semantic dimension.  The compressed catalog deliberately sends
            # all method/thought/model/special-type choices, so an out-of-list
            # value is model drift rather than a new vocabulary proposal.
            # Knowledge keeps the single controlled escape hatch needed when
            # local retrieval misses a legitimate concept.
            if restricted and (dimension == 'curriculum' or (dimension != 'knowledge' and source_field != 'proposed_tags')):
                return
            if not reserve_free_slot(
                key,
                dimension=dimension,
                name=name,
                source_field=source_field,
            ):
                return
            nearest = nearest_term(dimension, name)
            unknown = unknown_by_key.get(key)
            if unknown is None:
                unknown_by_key[key] = {
                    "dimension": dimension,
                    "name": name,
                    "reason": reason,
                    "source_field": source_field,
                    "definition": definition,
                    "nearest_id": nearest_id
                    or (nearest["id"] if nearest is not None else ""),
                    "why_not_reuse": why_not_reuse,
                }
                return
            for field_name, replacement in (
                ("reason", reason),
                ("definition", definition),
                ("nearest_id", nearest_id),
                ("why_not_reuse", why_not_reuse),
            ):
                if replacement and not unknown[field_name]:
                    unknown[field_name] = replacement

        for field, value in raw_analysis.items():
            if field in _LEGACY_UNCONTROLLED_FIELDS:
                ignored_fields.append(field)
                continue
            dimension = _RAW_FIELD_DIMENSIONS.get(field)
            if dimension is not None:
                for name, reason in _flatten_values(value):
                    classify_one(
                        dimension, name, reason, source_field=field
                    )

        for proposal_field in ("proposed_tags", "proposed_terms"):
            proposed_terms = raw_analysis.get(proposal_field)
            if not isinstance(proposed_terms, Iterable) or isinstance(
                proposed_terms, (str, bytes, bytearray, Mapping)
            ):
                continue
            for item in proposed_terms:
                if not isinstance(item, Mapping):
                    continue
                dimension = _text(item.get("dimension"))
                if dimension not in _DIMENSION_SET:
                    continue
                values = _flatten_values(item)
                for name, reason in values:
                    classify_one(
                        dimension,
                        name,
                        reason,
                        source_field="proposed_tags",
                        definition=_text(item.get("definition")),
                        nearest_id=_text(item.get("nearest_id")),
                        why_not_reuse=_text(item.get("why_not_reuse")),
                    )

        accepted_analysis = {
            dimension: [term["name"] for term in accepted_terms[dimension]]
            for dimension in ALLOWED_DIMENSIONS
        }
        return {
            "accepted_analysis": accepted_analysis,
            "accepted_terms": accepted_terms,
            "accepted_fields": accepted_fields,
            "unknown": list(unknown_by_key.values()),
            "retrieval_misses": retrieval_misses,
            "proposal_overflow": proposal_overflow,
            "local_adoptions": local_adoptions,
            "ignored_legacy_fields": sorted(set(ignored_fields)),
        }

    def constrain(
        self,
        raw_analysis: Mapping[str, Any],
        context: object = None,
    ) -> dict[str, Any]:
        if not isinstance(raw_analysis, Mapping):
            raise TaxonomyValidationError("raw_analysis must be an object")
        context_values = _context_mapping(context)
        persist = bool(context_values.get("persist_proposals", False))
        allowed_term_ids = context_values.get("allowed_term_ids")
        catalog_revision = context_values.get("knowledge_catalog_revision")
        if catalog_revision is not None and type(catalog_revision) is not int:
            raise TaxonomyValidationError(
                "knowledge_catalog_revision must be an integer"
            )
        catalog = (
            self._catalog_for_revision(catalog_revision)
            if catalog_revision is not None
            else self._catalog
        )
        if not persist:
            state = self._read_state(catalog=catalog, read_only=True)
            classified = self._classify(
                raw_analysis,
                state=state,
                allowed_term_ids=(
                    allowed_term_ids
                    if isinstance(allowed_term_ids, Mapping)
                    else None
                ),
                catalog=catalog,
            )
            suppressed_keys = {
                (item["dimension"], item["normalized_name"])
                for item in state["proposals"]
                if item["status"] != "pending"
            }
            proposals = [
                {
                    "id": _stable_id(
                        "proposal", item["dimension"], _normalized_name(item["name"])
                    ),
                    "dimension": item["dimension"],
                    "proposed_name": item["name"],
                    "definition": item["definition"],
                    "reason": item["reason"],
                    "nearest_id": item["nearest_id"],
                    "why_not_reuse": item["why_not_reuse"],
                    "status": "unpersisted",
                }
                for item in classified["unknown"]
                if (
                    item["dimension"],
                    _normalized_name(item["name"]),
                )
                not in suppressed_keys
            ]
            return self._constraint_result(
                classified, proposals=proposals, revision=state["revision"]
            )

        question_ref = _text(
            context_values.get("question_ref")
            or context_values.get("question_id")
        )
        model = _text(context_values.get("model"))
        expected_revision = context_values.get("expected_revision")
        if expected_revision is not None and type(expected_revision) is not int:
            raise TaxonomyValidationError("expected_revision must be an integer")
        operation_payload = {
            "kind": "constrain",
            "raw_analysis": dict(raw_analysis),
            "question_ref": question_ref,
            "model": model,
            "knowledge_catalog_revision": catalog_revision,
            "allowed_term_ids": (
                {
                    dimension: sorted(
                        {
                            _text(value)
                            for value in allowed_term_ids.get(
                                dimension, []
                            )
                            if _text(value)
                        }
                    )
                    for dimension in ALLOWED_DIMENSIONS
                }
                if isinstance(allowed_term_ids, Mapping)
                else None
            ),
        }
        operation_fingerprint = _fingerprint(operation_payload)
        request_token = _text(context_values.get("request_token"))
        if not request_token:
            request_token = f"auto-constrain-{operation_fingerprint[:24]}"

        with _exclusive_state_lock(self.state_path):
            state = self._read_state(catalog=catalog, read_only=True, operation_tokens=(request_token,))
            classified = self._classify(
                raw_analysis,
                state=state,
                allowed_term_ids=(
                    allowed_term_ids
                    if isinstance(allowed_term_ids, Mapping)
                    else None
                ),
                catalog=catalog,
            )
            replay = self._operation_replay(
                state, request_token, operation_fingerprint
            )
            if replay is not None:
                return replay
            if not classified["unknown"]:
                return self._constraint_result(
                    classified, proposals=[], revision=state["revision"]
                )
            state = self._read_state(catalog=catalog)
            # Machine observations are merged under the file lock against the
            # latest state. A teacher decision made while the model was running
            # must not cause another paid model request or a stale-write failure.
            proposal_index = {
                (item["dimension"], item["normalized_name"]): item
                for item in state["proposals"]
            }
            now = _now()
            persisted: list[dict[str, Any]] = []
            state_changed = False
            for unknown in classified["unknown"]:
                proposal_changed = False
                normalized = _normalized_name(unknown["name"])
                key = (unknown["dimension"], normalized)
                proposal = proposal_index.get(key)
                if proposal is not None and proposal["status"] != "pending":
                    continue
                if proposal is None:
                    proposal = {
                        "id": _stable_id(
                            "proposal", unknown["dimension"], normalized
                        ),
                        "dimension": unknown["dimension"],
                        "proposed_name": unknown["name"],
                        "normalized_name": normalized,
                        "edited_name": None,
                        "aliases": [],
                        "definition": unknown["definition"],
                        "nearest_id": unknown["nearest_id"],
                        "why_not_reuse": unknown["why_not_reuse"],
                        "reasons": [],
                        "models": [],
                        "question_refs": [],
                        "occurrences": 0,
                        "status": "pending",
                        "resolved_term_id": None,
                        "resolved_term_ids": [],
                        "created_at": now,
                        "updated_at": now,
                        "reviewed_at": None,
                    }
                    state["proposals"].append(proposal)
                    proposal_index[key] = proposal
                    proposal_changed = True
                observation_ref = question_ref or f"request:{request_token}"
                if observation_ref not in proposal["question_refs"]:
                    proposal["question_refs"].append(observation_ref)
                    proposal["occurrences"] += 1
                    proposal_changed = True
                next_reasons = _unique_text(
                    [*proposal["reasons"], unknown["reason"]]
                )
                if next_reasons != proposal["reasons"]:
                    proposal["reasons"] = next_reasons
                    proposal_changed = True
                if unknown["definition"]:
                    if proposal["definition"] != unknown["definition"]:
                        proposal["definition"] = unknown["definition"]
                        proposal_changed = True
                if unknown["nearest_id"]:
                    if proposal["nearest_id"] != unknown["nearest_id"]:
                        proposal["nearest_id"] = unknown["nearest_id"]
                        proposal_changed = True
                if unknown["why_not_reuse"]:
                    if proposal["why_not_reuse"] != unknown["why_not_reuse"]:
                        proposal["why_not_reuse"] = unknown["why_not_reuse"]
                        proposal_changed = True
                next_models = _unique_text(
                    [*proposal["models"], model]
                )
                if next_models != proposal["models"]:
                    proposal["models"] = next_models
                    proposal_changed = True
                if proposal_changed:
                    proposal["updated_at"] = now
                    state_changed = True
                persisted.append(copy.deepcopy(proposal))
            if not persisted:
                return self._constraint_result(
                    classified,
                    proposals=[],
                    revision=state["revision"],
                )
            if not state_changed:
                return self._constraint_result(
                    classified,
                    proposals=persisted,
                    revision=state["revision"],
                )
            next_revision = state["revision"] + 1
            state["revision"] = next_revision
            result = self._constraint_result(
                classified, proposals=persisted, revision=next_revision
            )
            self._remember_operation(
                state, request_token, operation_fingerprint, result
            )
            state["base_catalog_revision"] = catalog["revision"]
            _write_state_atomic(
                self.state_path, state, catalog=catalog
            )
            return result

    @staticmethod
    def _constraint_result(
        classified: Mapping[str, Any],
        *,
        proposals: list[dict[str, Any]],
        revision: int,
    ) -> dict[str, Any]:
        accepted_count = sum(
            len(values)
            for values in classified["accepted_analysis"].values()
        )
        status = (
            "needs_review"
            if proposals
            else ("accepted" if accepted_count else "empty")
        )
        retrieval_misses = copy.deepcopy(
            classified.get("retrieval_misses", [])
        )
        proposal_overflow = copy.deepcopy(
            classified.get("proposal_overflow", [])
        )
        local_adoptions = copy.deepcopy(
            classified.get("local_adoptions", [])
        )
        notes: list[str] = []
        if retrieval_misses:
            notes.append(
                f"本题有 {len(retrieval_misses)} 个正式标签未被本地候选召回，"
                "已按当前知识目录边界处理并保留审计记录。"
            )
        if proposal_overflow:
            notes.append(
                f"模型返回的候选外标签超过2个，已忽略 "
                f"{len(proposal_overflow)} 个多余值。"
            )
        if local_adoptions:
            notes.append(
                f"本题有 {len(local_adoptions)} 个标签经本地确定性规则"
                "并入现有规范词，命中规则与目标词已保留审计记录。"
            )
        return {
            "accepted_analysis": copy.deepcopy(classified["accepted_analysis"]),
            "accepted_terms": copy.deepcopy(classified["accepted_terms"]),
            "accepted_fields": copy.deepcopy(classified["accepted_fields"]),
            "proposals": copy.deepcopy(proposals),
            "retrieval_misses": retrieval_misses,
            "proposal_overflow": proposal_overflow,
            "local_adoptions": local_adoptions,
            "ignored_legacy_fields": list(
                classified["ignored_legacy_fields"]
            ),
            "notes": notes,
            "status": status,
            "taxonomy_revision": revision,
        }

    def allocate_observation_sequences(
        self,
        *,
        generation_id: str,
        question_ids: Iterable[object],
    ) -> dict[str, int]:
        """Allocate immutable ordering before a full tag analysis starts."""

        generation = _required_string(generation_id, label="generation_id")
        questions = _unique_text(question_ids)
        if not questions:
            return {}
        with _exclusive_state_lock(self.state_path):
            state = self._read_state_unlocked()
            lifecycle = state["observation_lifecycle"]
            allocation = lifecycle["allocations"].setdefault(generation, {})
            changed = False
            for question_id in questions:
                if question_id in allocation:
                    continue
                allocation[question_id] = lifecycle["next_source_sequence"]
                lifecycle["next_source_sequence"] += 1
                changed = True
            if changed:
                _write_state_atomic(
                    self.state_path, state, catalog=self._catalog
                )
            return {
                question_id: int(allocation[question_id])
                for question_id in questions
            }

    def record_successful_observation(
        self,
        *,
        question_id: object,
        generation_id: str,
        proposal_ids: Iterable[object],
        taxonomy_revision: int,
        graph_release_id: str = "",
    ) -> dict[str, Any]:
        """Publish one complete successful observation, including an empty one."""

        question = _required_string(question_id, label="question_id")
        generation = _required_string(generation_id, label="generation_id")
        proposals = _unique_text(proposal_ids)
        if type(taxonomy_revision) is not int or taxonomy_revision < 0:
            raise TaxonomyValidationError(
                "taxonomy_revision must be a non-negative integer"
            )
        with _exclusive_state_lock(self.state_path):
            state = self._read_state_unlocked()
            lifecycle = state["observation_lifecycle"]
            sequence = (
                lifecycle["allocations"].get(generation, {}).get(question)
            )
            if type(sequence) is not int:
                raise TaxonomyValidationError(
                    "Observation sequence must be allocated before analysis"
                )
            proposal_ids_in_state = {
                str(item["id"]) for item in state["proposals"]
            }
            if not set(proposals).issubset(proposal_ids_in_state):
                raise TaxonomyValidationError(
                    "Observation contains an unknown proposal"
                )
            for observation in lifecycle["observations"]:
                if (
                    observation["question_id"] == question
                    and observation["generation_id"] == generation
                ):
                    if (
                        observation["proposal_ids"] != proposals
                        or observation["taxonomy_revision"] != taxonomy_revision
                        or observation["graph_release_id"]
                        != _text(graph_release_id)
                    ):
                        raise TaxonomyValidationError(
                            "Observation identity was reused with different content"
                        )
                    return copy.deepcopy(observation)

            current = next(
                (
                    item
                    for item in lifecycle["observations"]
                    if item["question_id"] == question and item["is_current"]
                ),
                None,
            )
            becomes_current = (
                current is None
                or int(sequence) > int(current["source_sequence"])
            )
            if becomes_current and current is not None:
                current["is_current"] = False
                current["superseded_by_generation_id"] = generation
            observation = {
                "question_id": question,
                "generation_id": generation,
                "source_sequence": int(sequence),
                "proposal_ids": proposals,
                "completed_at": _now(),
                "taxonomy_revision": taxonomy_revision,
                "graph_release_id": _text(graph_release_id),
                "is_current": becomes_current,
                "superseded_by_generation_id": None,
            }
            lifecycle["observations"].append(observation)
            if becomes_current:
                lifecycle["evidence_revision"] += 1
            _write_state_atomic(
                self.state_path, state, catalog=self._catalog
            )
            return copy.deepcopy(observation)

    def observation_snapshot(self) -> dict[str, Any]:
        catalog = self._prompt_catalog()
        state = self._read_state(catalog=catalog)
        lifecycle = state["observation_lifecycle"]
        # Counting current references requires the verified release identity,
        # not the full prompt with every skill, type and mapping.
        _, release_id = _catalog_release(
            self.knowledge_graph_db_path, int(catalog["revision"]),
            database_exists=self.knowledge_graph_db_path.is_file(),
        )
        refs_by_proposal: dict[str, list[int]] = {}
        for observation in lifecycle["observations"]:
            if not observation["is_current"]:
                continue
            if (release_id and observation.get("graph_release_id")
                    and observation["graph_release_id"] != release_id):
                # 换标准后的旧整题新词仅保留历史，不能当作当前待办。
                continue
            try:
                question_id = int(observation["question_id"])
            except (TypeError, ValueError):
                continue
            if question_id <= 0:
                continue
            for proposal_id in observation["proposal_ids"]:
                refs_by_proposal.setdefault(proposal_id, []).append(question_id)
        return {
            "evidence_revision": int(lifecycle["evidence_revision"]),
            "taxonomy_revision": int(state["revision"]),
            "graph_release_id": str(release_id or ""),
            "current_question_refs": {
                proposal_id: sorted(set(question_ids))
                for proposal_id, question_ids in refs_by_proposal.items()
            },
        }

    def pending_proposal_reference_summary(self) -> dict[str, Any]:
        """Return only the current question references needed for a count."""

        state = self._read_state()
        current_refs = self.observation_snapshot()["current_question_refs"]
        pending_ids = {
            str(proposal["id"])
            for proposal in state["proposals"]
            if proposal["status"] == "pending"
        }
        refs_by_proposal = {proposal_id: current_refs.get(proposal_id, []) for proposal_id in pending_ids}
        return {
            "revision": int(state["revision"]),
            "evidence_revision": int(
                state["observation_lifecycle"]["evidence_revision"]
            ),
            "question_refs_by_proposal": {
                proposal_id: sorted(set(question_ids))
                for proposal_id, question_ids in refs_by_proposal.items()
            },
        }

    def prune_proposals_for_deleted_questions(
        self,
        question_ids: Iterable[int],
        *,
        question_exists: Callable[[int], bool],
        request_token: str | None = None,
        dry_run: bool = False,
    ) -> dict[str, int]:
        """Trim permanently deleted questions out of proposal references.

        Only proposals referring to these questions are changed. A pending
        proposal with no remaining live reference is removed; resolved
        proposals retain their decision history. Approved terms are untouched.
        With ``dry_run=True`` only the impact counts are returned.
        """

        deleted_ids = {
            value for value in (int(item) for item in question_ids) if value > 0
        }

        def plan(
            state: Mapping[str, Any],
        ) -> tuple[list[dict[str, Any]], dict[str, int], bool]:
            now = _now()
            kept: list[dict[str, Any]] = []
            removed_pending = 0
            trimmed_refs = 0
            changed = False
            for proposal in state["proposals"]:
                remaining: list[str] = []
                trimmed = 0
                for ref in proposal["question_refs"]:
                    ref_id = _proposal_ref_question_id(ref)
                    if ref_id is not None and ref_id in deleted_ids:
                        trimmed += 1
                    else:
                        remaining.append(ref)
                if not trimmed:
                    kept.append(proposal)
                    continue
                if proposal["status"] == "pending" and not any(
                    (ref_id := _proposal_ref_question_id(ref)) is not None
                    and question_exists(ref_id) for ref in remaining
                ):
                    removed_pending += 1
                    changed = True
                    continue
                proposal = copy.deepcopy(proposal)
                proposal["question_refs"] = remaining
                proposal["occurrences"] = max(
                    int(proposal["occurrences"]) - trimmed, 1
                )
                proposal["updated_at"] = now
                trimmed_refs += trimmed
                changed = True
                kept.append(proposal)
            return kept, {
                "removed_pending_proposals": removed_pending,
                "trimmed_question_refs": trimmed_refs,
            }, changed

        if dry_run:
            state = self._read_state()
            _kept, counts, _changed = plan(state)
            return {**counts, "revision": int(state["revision"])}

        token = _text(request_token)
        if not token:
            raise TaxonomyValidationError(
                "prune_proposals_for_deleted_questions requires a request_token"
            )
        fingerprint = _fingerprint(
            {
                "kind": "prune_proposals_for_deleted_questions",
                "question_ids": sorted(deleted_ids),
            }
        )
        with _exclusive_state_lock(self.state_path):
            try:
                raw = _read_json(self.state_path)
            except (OSError, json.JSONDecodeError):
                raw = None
            if (isinstance(raw, Mapping) and raw.get('schema_version') == 1
                    and raw.get('base_catalog_id') == self._catalog['catalog_id']
                    and type(raw.get('revision')) is int and raw['revision'] >= 0
                    and isinstance(raw.get('proposals'), list)
                    and isinstance(raw.get('applied_operations'), list)
                    and all(isinstance(operation, Mapping) and operation.get('request_token') != token
                            for operation in raw['applied_operations'])
                    and all(isinstance(proposal, Mapping) and isinstance(proposal.get('question_refs'), list)
                            and all(isinstance(ref, str) for ref in proposal['question_refs'])
                            for proposal in raw['proposals'])
                    and not any(_proposal_ref_question_id(ref) in deleted_ids
                                for proposal in raw['proposals'] for ref in proposal['question_refs'])):
                return {'removed_pending_proposals': 0, 'trimmed_question_refs': 0, 'revision': raw['revision']}
            state = self._read_state_unlocked(loaded=raw if isinstance(raw, Mapping) else None)
            replay = self._operation_replay(state, token, fingerprint)
            if replay is not None:
                return replay
            kept, counts, changed = plan(state)
            if not changed:
                return {**counts, "revision": int(state["revision"])}
            state["proposals"] = kept
            state["revision"] += 1
            result = {**counts, "revision": int(state["revision"])}
            self._remember_operation(state, token, fingerprint, result)
            state["base_catalog_revision"] = self._catalog["revision"]
            _write_state_atomic(self.state_path, state, catalog=self._catalog)
            return result

    def read_audit_history(
        self,
        *,
        question_id: object | None = None,
    ) -> dict[str, Any]:
        state = self._read_state()
        wanted = _text(question_id)
        observations = [
            copy.deepcopy(item)
            for item in state["observation_lifecycle"]["observations"]
            if not wanted or item["question_id"] == wanted
        ]
        observations.sort(
            key=lambda item: (item["source_sequence"], item["generation_id"]),
            reverse=True,
        )
        return {
            "evidence_revision": state["observation_lifecycle"][
                "evidence_revision"
            ],
            "items": observations,
        }

    def legacy_observation_reconciliation_preview(self) -> dict[str, Any]:
        """Keep unproven legacy refs in audit only; never guess current state."""

        state = self._read_state()
        observed = {
            proposal_id
            for item in state["observation_lifecycle"]["observations"]
            for proposal_id in item["proposal_ids"]
        }
        items = [
            {
                "proposal_id": proposal["id"],
                "historical_question_refs": _proposal_public(proposal)[
                    "question_refs"
                ],
                "classification": "historical_unproven",
            }
            for proposal in state["proposals"]
            if proposal["id"] not in observed and proposal["question_refs"]
        ]
        return {
            "read_only": True,
            "evidence_revision": state["observation_lifecycle"][
                "evidence_revision"
            ],
            "items": items,
        }

    def list_proposals(
        self,
        *,
        status: str | None = "pending",
        dimension: str | None = None,
    ) -> dict[str, Any]:
        if status is not None and status not in _PROPOSAL_STATUSES:
            raise TaxonomyValidationError("Unsupported proposal status")
        if dimension is not None and dimension not in _DIMENSION_SET:
            raise TaxonomyValidationError("Unsupported proposal dimension")
        state = self._read_state()
        items = [
            copy.deepcopy(proposal)
            for proposal in state["proposals"]
            if (status is None or proposal["status"] == status)
            and (dimension is None or proposal["dimension"] == dimension)
        ]
        items.sort(
            key=lambda proposal: (
                proposal["updated_at"],
                proposal["id"],
            ),
            reverse=True,
        )
        if not items:
            return {
                "revision": state["revision"],
                "evidence_revision": state["observation_lifecycle"][
                    "evidence_revision"
                ],
                "items": [],
                "counts": {
                    "pending": sum(
                        item["status"] == "pending"
                        for item in state["proposals"]
                    )
                },
            }
        observation = self.observation_snapshot()
        public_items = []
        for item in items:
            public = _proposal_public(item)
            current_refs = observation["current_question_refs"].get(
                public["id"], []
            )
            public["active_question_refs"] = current_refs
            public_items.append(public)
        return {
            "revision": state["revision"],
            "evidence_revision": observation["evidence_revision"],
            "items": public_items,
            "counts": {
                "pending": sum(
                    item["status"] == "pending"
                    for item in state["proposals"]
                )
            },
        }

    def get_proposal(self, proposal_id: str) -> dict[str, Any] | None:
        wanted = _required_string(proposal_id, label="proposal_id")
        state = self._read_state()
        for proposal in state["proposals"]:
            if proposal["id"] == wanted:
                return _proposal_public(proposal)
        return None

    def review_proposal(
        self,
        *,
        proposal_id: str,
        decision: str,
        expected_revision: int,
        request_token: str,
        edited_name: str | None = None,
        target_term_id: str | None = None,
        target_term_ids: Iterable[object] = (),
        include_extended: bool = False,
    ) -> dict[str, Any]:
        """Apply the UI review contract without exposing state-file details."""

        normalized_target_ids = _unique_text(
            [*target_term_ids, target_term_id]
        )
        action = "approve" if decision == "edit" else decision
        if action == "merge" and len(normalized_target_ids) > 1:
            action = "map_many"
        if decision == "edit" and not _text(edited_name):
            raise TaxonomyReviewInvalid(
                "edited_name is required when approving a renamed term"
            )
        try:
            result = self.review(
                proposal_id,
                action,
                expected_revision=expected_revision,
                request_token=request_token,
                name=edited_name if decision == "edit" else None,
                target_term_id=target_term_id,
                target_term_ids=normalized_target_ids,
            )
        except TaxonomyRevisionConflict:
            raise
        except TaxonomyValidationError as exc:
            message = str(exc)
            if "Proposal does not exist" in message:
                raise TaxonomyProposalNotFound(message) from exc
            if "Merge target" in message:
                raise TaxonomyTargetTermNotFound(message) from exc
            raise TaxonomyReviewInvalid(message) from exc
        proposal = result.get("proposal")
        if not isinstance(proposal, Mapping):
            raise TaxonomyStorageError(
                "Taxonomy review completed without a proposal result"
            )
        approved_terms = [
            dict(item)
            for item in result.get("terms", [])
            if isinstance(item, Mapping)
        ]
        approved_term = result.get("term")
        if isinstance(approved_term, Mapping) and not approved_terms:
            approved_terms = [dict(approved_term)]
        response = {
            "revision": int(result["taxonomy_revision"]),
            "proposal": (
                _proposal_public_extended(proposal)
                if include_extended
                else _proposal_public(proposal)
            ),
            "approved_term": (
                dict(approved_term)
                if isinstance(approved_term, Mapping)
                else None
            ),
        }
        if include_extended:
            response["approved_terms"] = approved_terms
        return response

    def read_batch_commits(self, request_tokens: Iterable[str]) -> dict[str, dict[str, Any]]:
        """Find committed word-list reviews when the application receipt lags."""
        state = self._read_state(catalog=self._prompt_catalog(), read_only=True, operation_tokens=request_tokens)
        return {
            operation["request_token"]: {
                "operation_id": operation["result"]["operation_id"],
                "taxonomy_revision": operation["applied_revision"],
            }
            for operation in state["applied_operations"]
            if "decisions" in operation["result"]
        }

    def review_batch(
        self,
        *,
        commands: Iterable[Mapping[str, Any]],
        expected_revision: int,
        request_token: str,
    ) -> dict[str, Any]:
        """Apply a frozen group of proposal decisions with one revision step."""

        if type(expected_revision) is not int:
            raise TaxonomyValidationError("expected_revision must be an integer")
        token = _required_string(request_token, label="request_token")
        normalized: list[dict[str, Any]] = []
        seen: set[str] = set()
        for raw in commands:
            if not isinstance(raw, Mapping):
                raise TaxonomyReviewInvalid("Batch decision must be an object")
            proposal_id = _required_string(
                raw.get("proposal_id"), label="proposal_id"
            )
            if proposal_id in seen:
                raise TaxonomyReviewInvalid(
                    "A proposal can only be decided once per batch"
                )
            seen.add(proposal_id)
            decision = _required_string(raw.get("decision"), label="decision")
            if decision not in {"merge", "approve", "reject"}:
                raise TaxonomyReviewInvalid("Unsupported batch decision")
            normalized.append(
                {
                    "proposal_id": proposal_id,
                    "decision": decision,
                    "target_term_ids": _unique_text(
                        raw.get("target_term_ids", [])
                    ),
                    "edited_name": _text(raw.get("edited_name")),
                }
            )
        if not normalized:
            raise TaxonomyReviewInvalid("Batch has no decisions")
        operation_payload = {
            "kind": "review_batch",
            "expected_revision": expected_revision,
            "commands": normalized,
        }
        fingerprint = _fingerprint(operation_payload)
        with _exclusive_state_lock(self.state_path):
            catalog = self._prompt_catalog()
            state = self._read_state_unlocked(catalog=catalog)
            replay = self._operation_replay(state, token, fingerprint)
            if replay is not None:
                return replay
            if expected_revision != state["revision"]:
                raise TaxonomyRevisionConflict(
                    expected_revision, state["revision"]
                )
            terms, alias_index, _legacy_index = self._combined_terms(state, catalog=catalog)
            terms_by_id = {term["id"]: term for term in terms}
            proposals_by_id = {
                proposal["id"]: proposal for proposal in state["proposals"]
            }
            for command in normalized:
                proposal = proposals_by_id.get(command["proposal_id"])
                if proposal is None or proposal["status"] != "pending":
                    raise TaxonomyProposalNotFound(
                        "Batch proposal is not currently pending"
                    )
                targets = [
                    terms_by_id.get(target_id)
                    for target_id in command["target_term_ids"]
                ]
                if command["decision"] == "merge":
                    if len(targets) != 1:
                        raise TaxonomyReviewInvalid(
                            "Batch merge requires exactly one target"
                        )
                    target = targets[0]
                    if (
                        target is None
                        or target["status"] != _ACTIVE_TERM_STATUS
                        or target["dimension"] != proposal["dimension"]
                    ):
                        raise TaxonomyTargetTermNotFound(
                            "Batch merge target must be active and in the same dimension"
                        )
                elif command["target_term_ids"]:
                    raise TaxonomyReviewInvalid(
                        "Only a merge decision may contain a target"
                    )

            before = {
                "approved_terms": copy.deepcopy(state["approved_terms"]),
                "proposals": copy.deepcopy(state["proposals"]),
                "base_catalog_revision": catalog["revision"],
            }
            now = _now()
            results: list[dict[str, Any]] = []
            for command in normalized:
                proposal = proposals_by_id[command["proposal_id"]]
                approved_terms: list[dict[str, Any]] = []
                if command["decision"] == "merge":
                    target_id = command["target_term_ids"][0]
                    overlay = self._merge_review_term(
                        state, proposal, terms_by_id[target_id], (), alias_index, now
                    )
                    terms_by_id[target_id] = overlay
                    for value in (overlay["name"], *overlay["aliases"]):
                        alias_index[
                            (overlay["dimension"], _normalized_name(value))
                        ] = overlay
                    proposal["status"] = "merged"
                    proposal["resolved_term_id"] = target_id
                    proposal["resolved_term_ids"] = [target_id]
                    approved_terms = [_term_public(overlay)]
                elif command["decision"] == "approve":
                    approved_name = _required_string(
                        command["edited_name"] or proposal["proposed_name"],
                        label="approved_name",
                    )
                    if alias_index.get(
                        (proposal["dimension"], _normalized_name(approved_name))
                    ) is not None:
                        raise TaxonomyReviewInvalid(
                            "An active term already matches this name; use merge"
                        )
                    term = {
                        "id": _stable_id(
                            "local",
                            proposal["dimension"],
                            _normalized_name(approved_name),
                        ),
                        "dimension": proposal["dimension"],
                        "name": approved_name,
                        "aliases": [
                            value
                            for value in _unique_text(
                                [proposal["proposed_name"], proposal["edited_name"]]
                            )
                            if _normalized_name(value)
                            != _normalized_name(approved_name)
                        ],
                        "status": "approved",
                        "origin": "teacher",
                        "created_at": now,
                        "updated_at": now,
                    }
                    self._assert_aliases_available(term, alias_index)
                    self._upsert_overlay_term(state, term)
                    terms_by_id[term["id"]] = term
                    for value in (term["name"], *term["aliases"]):
                        alias_index[
                            (term["dimension"], _normalized_name(value))
                        ] = term
                    proposal["status"] = "approved"
                    proposal["resolved_term_id"] = term["id"]
                    proposal["resolved_term_ids"] = [term["id"]]
                    approved_terms = [_term_public(term)]
                else:
                    proposal["status"] = "rejected"
                    proposal["resolved_term_id"] = None
                    proposal["resolved_term_ids"] = []
                proposal["reviewed_at"] = proposal["updated_at"] = now
                results.append(
                    {
                        "proposal": _proposal_public_extended(proposal),
                        "approved_terms": approved_terms,
                    }
                )
            operation_id = _stable_id("taxonomy-batch", token)
            result = {
                "operation_id": operation_id,
                "decisions": results,
                "_undo": before,
            }
            return self._finish_review(state, catalog, token, fingerprint, result)

    def undo_review_batch(
        self,
        *,
        operation_id: str,
        expected_revision: int,
        request_token: str,
    ) -> dict[str, Any]:
        wanted = _required_string(operation_id, label="operation_id")
        token = _required_string(request_token, label="request_token")
        fingerprint = _fingerprint(
            {
                "kind": "undo_review_batch",
                "operation_id": wanted,
                "expected_revision": expected_revision,
            }
        )
        with _exclusive_state_lock(self.state_path):
            catalog = self._prompt_catalog()
            state = self._read_state_unlocked(catalog=catalog)
            source = None
            for item in reversed(state["applied_operations"]):
                result = item["result"]
                if result.get("operation_id") != wanted:
                    continue
                if result.get("undone") and item["applied_revision"] == expected_revision + 1:
                    return copy.deepcopy(result)
                if "decisions" in result:
                    source = item
                    break
            self._operation_replay(state, token, fingerprint)
            if source is None:
                raise TaxonomyProposalNotFound("Batch operation does not exist")
            if (
                state["revision"] != expected_revision
                or source["applied_revision"] != expected_revision
            ):
                raise TaxonomyRevisionConflict(
                    expected_revision, state["revision"]
                )
            undo = source["result"].get("_undo")
            if not isinstance(undo, Mapping):
                raise TaxonomyReviewInvalid("Batch operation cannot be undone")
            if undo.get("base_catalog_revision", catalog["revision"]) != catalog["revision"]:
                raise TaxonomyReviewInvalid("The active standard changed after this review")
            state["approved_terms"] = copy.deepcopy(undo["approved_terms"])
            state["proposals"] = copy.deepcopy(undo["proposals"])
            result = {
                "operation_id": wanted,
                "undone": True,
            }
            return self._finish_review(state, catalog, token, fingerprint, result)

    def undo_committed(self, operation_id: str, *, expected_revision: int) -> bool:
        """Look for a committed reversal using the original batch identity."""
        with _PROCESS_LOCK:
            state = self._read_state_unlocked(catalog=self._prompt_catalog())
            return any(
                item["result"].get("operation_id") == operation_id
                and item["result"].get("undone") is True
                and item["applied_revision"] == expected_revision + 1
                for item in state["applied_operations"]
            )

    def review(
        self,
        item_id: str,
        action: str,
        *,
        expected_revision: int,
        request_token: str,
        name: str | None = None,
        aliases: Iterable[object] = (),
        target_term_id: str | None = None,
        target_term_ids: Iterable[object] = (),
    ) -> dict[str, Any]:
        item_id = _required_string(item_id, label="item_id")
        action = _required_string(action, label="action")
        if action not in _REVIEW_ACTIONS:
            raise TaxonomyValidationError("Unsupported taxonomy review action")
        if type(expected_revision) is not int:
            raise TaxonomyValidationError("expected_revision must be an integer")
        request_token = _required_string(
            request_token, label="request_token"
        )
        alias_values = _unique_text(aliases)
        normalized_target_ids = _unique_text(
            [*target_term_ids, target_term_id]
        )
        operation_payload = {
            "kind": "review",
            "item_id": item_id,
            "action": action,
            "expected_revision": expected_revision,
            "name": _text(name),
            "aliases": alias_values,
            "target_term_id": _text(target_term_id),
            "target_term_ids": normalized_target_ids,
        }
        operation_fingerprint = _fingerprint(operation_payload)
        with _exclusive_state_lock(self.state_path):
            catalog = self._prompt_catalog()
            state = self._read_state_unlocked(catalog=catalog)
            replay = self._operation_replay(
                state, request_token, operation_fingerprint
            )
            if replay is not None:
                return replay
            if expected_revision != state["revision"]:
                raise TaxonomyRevisionConflict(
                    expected_revision, state["revision"]
                )
            terms, alias_index, _legacy_index = self._combined_terms(state, catalog=catalog)
            terms_by_id = {term["id"]: term for term in terms}
            proposals_by_id = {
                proposal["id"]: proposal for proposal in state["proposals"]
            }
            now = _now()
            result: dict[str, Any]

            if action == "retire":
                target = terms_by_id.get(item_id)
                if target is None:
                    raise TaxonomyValidationError("Term to retire does not exist")
                overlay = copy.deepcopy(target)
                overlay["status"] = "retired"
                overlay["origin"] = "teacher"
                overlay.setdefault("created_at", now)
                overlay["updated_at"] = now
                self._upsert_overlay_term(state, overlay)
                result = {
                    "action": action,
                    "term": _term_public(overlay),
                    "proposal": None,
                }
            else:
                proposal = proposals_by_id.get(item_id)
                if proposal is None:
                    raise TaxonomyValidationError("Proposal does not exist")
                if action == "edit":
                    edited_name = _required_string(name, label="name")
                    proposal["edited_name"] = edited_name
                    proposal["aliases"] = alias_values
                    proposal["updated_at"] = now
                    if proposal["status"] != "pending":
                        proposal["status"] = "pending"
                        proposal["resolved_term_id"] = None
                        proposal["resolved_term_ids"] = []
                        proposal["reviewed_at"] = None
                    result = {
                        "action": action,
                        "term": None,
                        "proposal": copy.deepcopy(proposal),
                    }
                elif action == "reject":
                    proposal["status"] = "rejected"
                    proposal["resolved_term_id"] = None
                    proposal["resolved_term_ids"] = []
                    proposal["reviewed_at"] = now
                    proposal["updated_at"] = now
                    result = {
                        "action": action,
                        "term": None,
                        "proposal": copy.deepcopy(proposal),
                    }
                elif action in {"merge", "map_many"}:
                    if action == "merge" and len(normalized_target_ids) != 1:
                        raise TaxonomyValidationError(
                            "Merge requires exactly one target term"
                        )
                    if action == "map_many" and len(normalized_target_ids) < 2:
                        raise TaxonomyValidationError(
                            "Multi-target merge requires at least two target terms"
                        )
                    targets = [
                        terms_by_id.get(target_id)
                        for target_id in normalized_target_ids
                    ]
                    if any(
                        target is None
                        or target["status"] != _ACTIVE_TERM_STATUS
                        or target["dimension"] != proposal["dimension"]
                        for target in targets
                    ):
                        raise TaxonomyValidationError(
                            "Merge target must be an approved term in the same dimension"
                        )
                    public_targets: list[dict[str, Any]] = []
                    for target in targets:
                        assert target is not None
                        if action == "merge":
                            overlay = self._merge_review_term(
                                state, proposal, target, alias_values, alias_index, now
                            )
                            public_targets.append(_term_public(overlay))
                        else:
                            public_targets.append(_term_public(target))
                    proposal["status"] = "merged"
                    proposal["resolved_term_id"] = normalized_target_ids[0]
                    proposal["resolved_term_ids"] = normalized_target_ids
                    proposal["reviewed_at"] = now
                    proposal["updated_at"] = now
                    result = {
                        "action": action,
                        "term": public_targets[0],
                        "terms": public_targets,
                        "proposal": copy.deepcopy(proposal),
                    }
                else:  # approve
                    approved_name = _text(name or proposal["edited_name"])
                    if not approved_name:
                        approved_name = proposal["proposed_name"]
                    approved_name = _required_string(
                        approved_name, label="name"
                    )
                    existing = alias_index.get(
                        (
                            proposal["dimension"],
                            _normalized_name(approved_name),
                        )
                    )
                    if existing is not None:
                        raise TaxonomyValidationError(
                            "An approved term already matches this name; use merge"
                        )
                    term = {
                        "id": _stable_id(
                            "local",
                            proposal["dimension"],
                            _normalized_name(approved_name),
                        ),
                        "dimension": proposal["dimension"],
                        "name": approved_name,
                        "aliases": _unique_text(
                            [
                                proposal["proposed_name"],
                                proposal["edited_name"],
                                *proposal["aliases"],
                                *alias_values,
                            ]
                        ),
                        "status": "approved",
                        "origin": "teacher",
                        "created_at": now,
                        "updated_at": now,
                    }
                    term["aliases"] = [
                        alias
                        for alias in term["aliases"]
                        if _normalized_name(alias)
                        != _normalized_name(approved_name)
                    ]
                    self._assert_aliases_available(term, alias_index)
                    self._upsert_overlay_term(state, term)
                    proposal["status"] = "approved"
                    proposal["resolved_term_id"] = term["id"]
                    proposal["resolved_term_ids"] = [term["id"]]
                    proposal["reviewed_at"] = now
                    proposal["updated_at"] = now
                    result = {
                        "action": action,
                        "term": _term_public(term),
                        "proposal": copy.deepcopy(proposal),
                    }

            return self._finish_review(state, catalog, request_token, operation_fingerprint, result)

    def _merge_review_term(
        self,
        state: dict[str, Any],
        proposal: Mapping[str, Any],
        target: dict[str, Any],
        aliases: Iterable[str],
        alias_index: Mapping[tuple[str, str], Mapping[str, Any]],
        now: str,
    ) -> dict[str, Any]:
        overlay = copy.deepcopy(target)
        overlay["aliases"] = _unique_text([
            *target["aliases"], proposal["proposed_name"], proposal["edited_name"],
            *proposal["aliases"], *aliases,
        ])
        overlay["origin"] = "teacher"
        overlay.setdefault("created_at", now)
        overlay["updated_at"] = now
        self._assert_aliases_available(overlay, alias_index, owner_id=target["id"])
        self._upsert_overlay_term(state, overlay)
        return overlay

    def _finish_review(
        self,
        state: dict[str, Any],
        catalog: Mapping[str, Any],
        token: str,
        fingerprint: str,
        result: dict[str, Any],
    ) -> dict[str, Any]:
        state["revision"] += 1
        state["base_catalog_revision"] = catalog["revision"]
        result["taxonomy_revision"] = state["revision"]
        self._remember_operation(state, token, fingerprint, result)
        _write_state_atomic(self.state_path, state, catalog=catalog)
        return copy.deepcopy(result)

    @staticmethod
    def _upsert_overlay_term(
        state: dict[str, Any], term: Mapping[str, Any]
    ) -> None:
        stored = {
            key: copy.deepcopy(term[key])
            for key in (
                "id",
                "dimension",
                "name",
                "aliases",
                "status",
                "origin",
                "created_at",
                "updated_at",
            )
            if key in term
        }
        for index, existing in enumerate(state["approved_terms"]):
            if existing["id"] == term["id"]:
                state["approved_terms"][index] = stored
                return
        state["approved_terms"].append(stored)

    @staticmethod
    def _assert_aliases_available(
        term: Mapping[str, Any],
        alias_index: Mapping[tuple[str, str], Mapping[str, Any]],
        *,
        owner_id: str | None = None,
    ) -> None:
        allowed_owner = owner_id or term["id"]
        for value in (term["name"], *term["aliases"]):
            existing = alias_index.get(
                (term["dimension"], _normalized_name(value))
            )
            if existing is not None and existing["id"] != allowed_owner:
                raise TaxonomyValidationError(
                    f"Alias already belongs to another approved term: {value}"
                )

    @staticmethod
    def _operation_replay(
        state: Mapping[str, Any],
        request_token: str,
        operation_fingerprint: str,
    ) -> dict[str, Any] | None:
        for operation in state["applied_operations"]:
            if operation["request_token"] != request_token:
                continue
            if operation["fingerprint"] != operation_fingerprint:
                raise TaxonomyValidationError(
                    "request_token was already used for a different operation"
                )
            return copy.deepcopy(operation["result"])
        return None

    @staticmethod
    def _remember_operation(
        state: dict[str, Any],
        request_token: str,
        operation_fingerprint: str,
        result: Mapping[str, Any],
    ) -> None:
        state["applied_operations"].append(
            {
                "request_token": request_token,
                "fingerprint": operation_fingerprint,
                "result": copy.deepcopy(dict(result)),
                "applied_revision": state["revision"],
            }
        )
        if len(state["applied_operations"]) > _MAX_OPERATION_RECEIPTS:
            state["applied_operations"] = state["applied_operations"][
                -_MAX_OPERATION_RECEIPTS:
            ]


@lru_cache(maxsize=1)
def get_taxonomy_governance() -> TaxonomyGovernance:
    """Return the process-wide controlled-taxonomy boundary."""

    return TaxonomyGovernance()


_GOVERNANCE_BY_DB: dict[tuple[Path, Path], TaxonomyGovernance] = {}
_GOVERNANCE_LOCK = threading.Lock()


def governance_for_database(db_path: Path) -> TaxonomyGovernance:
    """One long-lived governance per state file and question-bank database."""
    current = get_taxonomy_governance()
    db_path = Path(db_path).resolve()
    if current.knowledge_graph_db_path.resolve() == db_path:
        return current
    state_path = current.state_path.resolve()
    key = (state_path, db_path)
    with _GOVERNANCE_LOCK:
        if key not in _GOVERNANCE_BY_DB:
            _GOVERNANCE_BY_DB[key] = TaxonomyGovernance(
                state_path=state_path, knowledge_graph_db_path=db_path)
        return _GOVERNANCE_BY_DB[key]
