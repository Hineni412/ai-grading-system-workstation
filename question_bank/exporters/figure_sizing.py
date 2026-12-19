"""Paper-only image sizing. Never change the stored pixels or the source document."""

from __future__ import annotations

import math
import re

from question_bank.document_pipeline.word_renderer import answer_space_lines, asks_to_plot


def question_figure_scale(width_mm: float, height_mm: float, column_mm: float, question: dict) -> float:
    """Limit ink area, not just width, so tall figures don't dominate a question."""
    if min(width_mm, height_mm, column_mm) <= 0:
        return 1.
    stem = str(question.get("question_text") or "")
    if asks_to_plot(stem) or re.search(r"作图|(?:在|于)[^。；\n]{0,16}(?:图|方格|网格|坐标系)中[^。；\n]{0,12}(?:画|作|标)", stem):
        # A grid for the student's drawing is itself an answer area.
        return min(1., column_mm / width_mm)

    objective = answer_space_lines(question.get("question_type"), stem) == 0
    # On A4, aim for a 40 mm square for short questions and 50 mm for solutions.
    # Allow more width for long diagrams, especially charts with text labels.
    side = (40 if objective else 50) * min(1., math.sqrt(column_mm / 174))
    ratio = width_mm / height_mm
    area = side * side * min(2.5, max(1., ratio / 1.6))
    max_height = min(55 if objective else 60, column_mm * .41)
    return min(1., math.sqrt(area / (width_mm * height_mm)),
               max_height / height_mm, column_mm * .84 / width_mm)
