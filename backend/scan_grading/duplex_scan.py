from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import cv2
import numpy as np
from PIL import Image

PageSide = Literal["front", "back"]

_LAYOUT_SIZE = 352
_INK_CONTRAST = 16
_MIN_INK_PIXELS = 120
_MAX_SHIFT = 12
_MAX_ASPECT_DIFFERENCE = 0.10
_MIN_LAYOUT_SCORE = 0.62
_MIN_LAYOUT_LEAD = 0.09
_INK_TOLERANCE = np.ones((3, 3), dtype=np.uint8)


@dataclass(frozen=True)
class PageLayout:
    side: PageSide
    upside_down: bool


@dataclass(frozen=True)
class _Reference:
    layout: PageLayout
    aspect: float
    ink: np.ndarray
    nearby_ink: np.ndarray
    ink_count: int


class DuplexTemplate:
    def __init__(self, front: Path, back: Path) -> None:
        self._references = _references(front, "front") + _references(back, "back")

    def identify(self, path: Path) -> PageLayout | None:
        ink, aspect = _read_ink(path)
        ink_count = int(ink.sum())
        if ink_count < _MIN_INK_PIXELS:
            return None
        padded = _pad(ink)
        padded_nearby = _pad(cv2.dilate(ink, _INK_TOLERANCE))
        candidates = []
        for reference in self._references:
            if abs(aspect - reference.aspect) / max(aspect, reference.aspect) > _MAX_ASPECT_DIFFERENCE:
                continue
            # Prefer coverage of the sample's print while tolerating added handwriting.
            printed = cv2.matchTemplate(padded_nearby, reference.ink, cv2.TM_CCORR) / reference.ink_count
            observed = cv2.matchTemplate(padded, reference.nearby_ink, cv2.TM_CCORR) / ink_count
            score = float((0.7 * printed + 0.3 * observed).max())
            candidates.append((score, reference.layout))
        candidates.sort(key=lambda candidate: candidate[0], reverse=True)
        if not candidates:
            return None
        score, layout = candidates[0]
        runner_up = candidates[1][0] if len(candidates) > 1 else 0.0
        return layout if score >= _MIN_LAYOUT_SCORE and score - runner_up >= _MIN_LAYOUT_LEAD else None


def _read_ink(path: Path) -> tuple[np.ndarray, float]:
    with Image.open(path) as image:
        aspect = image.width / image.height
        gray = np.asarray(image.convert("L").resize((_LAYOUT_SIZE, _LAYOUT_SIZE), Image.Resampling.LANCZOS))
    local_paper = cv2.GaussianBlur(gray, (0, 0), sigmaX=5)
    ink = (cv2.subtract(local_paper, gray) >= _INK_CONTRAST).astype(np.uint8)
    # Ignore dark scanner edges independently of the paper's orientation.
    border = _MAX_SHIFT
    ink[:border, :] = ink[-border:, :] = 0
    ink[:, :border] = ink[:, -border:] = 0
    return ink, aspect


def _pad(ink: np.ndarray) -> np.ndarray:
    return np.pad(ink, _MAX_SHIFT)


def _references(path: Path, side: PageSide) -> list[_Reference]:
    ink, aspect = _read_ink(path)
    count = int(ink.sum())
    if count < _MIN_INK_PIXELS:
        return []
    near = cv2.dilate(ink, _INK_TOLERANCE)
    return [
        _Reference(PageLayout(side, False), aspect, ink, near, count),
        _Reference(PageLayout(side, True), aspect, ink[::-1, ::-1].copy(), near[::-1, ::-1].copy(), count),
    ]


def plan_duplex_pairs(
    pages: Sequence[tuple[int, PageLayout | None]],
) -> tuple[list[tuple[int, int]], set[int]]:
    """Return proven front/back index pairs and indices with a possible partner."""
    count = len(pages)
    edges = [
        right_number == left_number + 1 and (
            left is None or right is None or left.side != right.side
        )
        for (left_number, left), (right_number, right) in zip(pages, pages[1:])
    ]
    before = _pair_counts(edges, count)
    after = _pair_counts(edges[::-1], count)[::-1]
    maximum = before[count]
    possible = [
        allowed and before[index] + 1 + after[index + 2] == maximum
        for index, allowed in enumerate(edges)
    ]

    pairs = []
    possibly_paired = set()
    for index, allowed in enumerate(possible):
        if not allowed:
            continue
        possibly_paired.update((index, index + 1))
        # A missing page can shift the rest of the file. Accept an edge only if
        # every best pairing uses it, including alternatives with an unreadable side.
        if before[index] + after[index + 1] == maximum or (index > 0 and possible[index - 1]):
            continue
        left, right = pages[index][1], pages[index + 1][1]
        if left is not None and right is not None:
            pairs.append((index, index + 1) if left.side == "front" else (index + 1, index))
    return pairs, possibly_paired


def _pair_counts(edges: list[bool], page_count: int) -> list[int]:
    counts = [0] * (page_count + 1)
    for end, allowed in enumerate(edges, start=2):
        counts[end] = max(counts[end - 1], counts[end - 2] + 1) if allowed else counts[end - 1]
    return counts
