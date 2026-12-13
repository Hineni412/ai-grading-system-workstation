"""Read-only local OCR suggestions for the existing answer-region draft editor."""
from __future__ import annotations

from pathlib import Path
import re
from statistics import median
from typing import Any
from uuid import uuid4

import numpy as np
from PIL import Image

from backend.answer_regions.answer_region_models import MIN_REGION_SIZE, QuestionBindingCatalog, normalize_regions
from backend.document_parsing.calculation_section import calculation_sections, main_numbers
from backend.reporting.original_paper_exporter import printed_question_candidates, read_ocr_lines
from backend.question_id_contract import question_id_coordinates

NAME_ID = "__student_name__"
_COMPLETE_ANCHOR_CONFIDENCE = 0.90
_NAME_FOLLOWING_LABELS = ("班级", "考号", "学号", "座号")
_PAGE_HEADING = re.compile(
    r"^(?:[一二三四五六七八九十\d]+[、.．])?"
    r"(?:选择题|填空题|解答题|计算题|判断题|证明题|综合题)|^第\d+页"
)
_PAGE_TITLE = re.compile(
    r"(?:试卷|答卷|答题卡).*(?:正面|反面)[）)]?$|(?:试卷|答卷|答题卡)$"
    r"|第\d+页(?:共\d+页)?$"
)


def propose_answer_regions(
    page_paths: dict[str, Path], catalog: QuestionBindingCatalog, *, ocr_engine: Any = None,
) -> dict[str, Any]:
    """Compute suggestions without changing templates, drafts or the database."""
    if ocr_engine is None:
        from backend.document_parsing.local_ocr import get_local_ocr

        ocr_engine = get_local_ocr()
    bindings = {}
    for value in catalog.automatic_candidates:
        coordinates = question_id_coordinates(value)
        if coordinates is not None:
            parent = f"Q{coordinates[0]}"
            bindings[parent] = parent if parent in catalog.parent_question_ids else value
    parents = set(bindings)
    pages = {}
    for page in ("front", "back"):
        path = page_paths.get(page)
        if path is None:
            continue
        image = _load_page_image(path)
        height, width = image.shape[:2]
        lines = read_ocr_lines(image, page=page, ocr_engine=ocr_engine)
        candidates = printed_question_candidates(lines, parents)
        columns = _columns(candidates, width)
        if len(columns) < 3 and width > height:
            # A column of continuation text has no new printed question number.
            body = [line for line in lines if line["y"] >= 12 and line["confidence"] >= 0.55
                    and not _PAGE_HEADING.search(re.sub(r"\s+", "", line["text"]))
                    and not _PAGE_TITLE.search(re.sub(r"\s+", "", line["text"]))
                    and not any(value in line["text"] for value in ("姓名", *_NAME_FOLLOWING_LABELS))]
            # A row of parenthesized expressions can span a single wide question.
            # Their left edges are not evidence of separate reading columns.
            if calculation_sections([line["text"] for line in sorted(lines, key=lambda item: item["y"])]):
                body = [line for line in body if not re.match(r"^\s*[（(]\s*\d+\s*[)）]", line["text"])]
            inferred = _columns(body, width)
            if len(inferred) > len(columns) and all(
                sum(left <= line["x"] <= left + (right - left) * 0.25 for line in body) >= 2
                for left, right in inferred
            ):
                columns = inferred
        # Narrow crops truncate header text; retain the whole-page OCR for the name area.
        if page == "front" and not any("姓名" in line["text"] and line["confidence"] >= 0.55 for line in lines):
            lines.extend(read_ocr_lines(
                image[:max(1, height // 4)].copy(), page=page, ocr_engine=ocr_engine,
                source_size=(width, height),
            ))
        pages[page] = {"size": (width, height), "lines": lines, "columns": columns, "candidates": candidates}
        del image

    ordered_candidates = _ordered_candidates(pages)
    anchors = _increasing_anchors(ordered_candidates)
    # Supplemental OCR is needed for gaps, ambiguous numbers and low-confidence anchors.
    if (len(ordered_candidates) != len(parents) or len(anchors) != len(parents)
            or any(item["confidence"] < _COMPLETE_ANCHOR_CONFIDENCE for item in anchors)):
        for page, data in pages.items():
            image = _load_page_image(page_paths[page])
            width, height = data["size"]
            for left, right in data["columns"]:
                strip_right = min(width, left + round((right - left) * 0.35))
                strip_lines = read_ocr_lines(
                    image[:, left:strip_right].copy(), page=page, ocr_engine=ocr_engine,
                    source_size=(width, height), offset=(left, 0),
                )
                data["candidates"].extend(printed_question_candidates(strip_lines, parents))
            del image
        anchors = _increasing_anchors(_ordered_candidates(pages))
    anchors = _recover_circled_anchors(anchors, pages, parents)
    anchors = _include_calculation_sections(anchors, pages, parents, catalog.parent_question_ids)
    regions = []
    for page, data in pages.items():
        _, height = data["size"]
        margin = max(12, round(height * 0.02))
        for column, (left, right) in enumerate(data["columns"]):
            group = [item for item in anchors if item["page"] == page and item["column"] == column]
            if not group:
                continue
            for index, anchor in enumerate(group):
                top = anchor["y"] - margin
                bottom = group[index + 1]["y"] + margin if index + 1 < len(group) else height
                regions.append(_region(anchor, bindings[anchor["question_id"]],
                                       (left, top, right, bottom), data["size"]))

    _append_continuation_regions(regions, anchors, pages, bindings)
    regions.sort(key=lambda item: (item["page"] == "back", item["x"], item["y"]))
    name = _name_region(pages.get("front"), anchors)
    if name is not None and anchors:
        regions.insert(0, name)
    found = {item["mapped_question_id"] for item in regions}
    expected = [bindings[parent] for parent in sorted(parents, key=lambda parent: int(parent[1:]))]
    return {
        "regions": normalize_regions(regions),
        "missing_question_ids": [value for value in [*expected, NAME_ID] if value not in found],
    }


def _include_calculation_sections(anchors, pages, parents, multipart):
    """Bind unnumbered parents in reading order, before translating printed numbers."""
    def position(item):
        return item["page"] == "back", item["column"], item["y"], item["x"]

    lines = []
    for data in pages.values():
        for column, (left, right) in enumerate(data["columns"]):
            lines.extend(dict(line, column=column) for line in data["lines"]
                         if left <= line["x"] < right and line["confidence"] >= .55)
    lines.sort(key=position)
    sections = calculation_sections([item["text"] for item in lines])
    if not sections:
        return anchors

    combined = list(anchors)
    for index, parts in sections.items():
        heading = lines[index]
        labels = {int(n) for i in parts for n in re.findall(r"[（(]\s*(\d+)\s*[)）]", lines[i]["text"])}
        combined.append(dict(heading, question_id=None, labels=labels))
    combined.sort(key=position)
    printed = [int(a["question_id"][1:]) if a["question_id"] else None for a in combined]
    mapped = [f"Q{n}" for n in main_numbers(printed)]
    result = []
    for item, qid in zip(combined, mapped):
        if item["question_id"] is None:
            # A weak heading or incompatible rubric must not shift later answers.
            if (not {1, 2} <= item["labels"] or not set(mapped) <= parents
                    or (qid not in multipart and set(mapped) != parents)):
                break
        result.append(dict(item, question_id=qid))
    return result


def _columns(candidates: list[dict[str, Any]], width: int) -> list[tuple[int, int]]:
    clusters: list[list[int]] = []
    for item in sorted(candidates, key=lambda item: item["x"]):
        x = item["x"]
        if clusters and x - median(clusters[-1]) <= width * 0.08:
            clusters[-1].append(x)
        else:
            clusters.append([x])
    left_groups = [group for group in clusters if median(group) <= width * 0.25]
    three = [next((g for g in clusters if low * width <= median(g) <= high * width), None)
             for low, high in ((0, .18), (.28, .45), (.60, .78))]
    if all(three) and all(len(g) >= 2 for g in three):
        margin = min(median(three[0]), width * .06)
        cuts = [0, round(median(three[1]) - margin), round(median(three[2]) - margin), width]
        if not any(item['x'] + item['w'] > cuts[column + 1] + width * .04
                   for column in range(2) for item in candidates
                   if abs(item['x'] - median(three[column])) < width * .06):
            return list(zip(cuts, cuts[1:]))
    right_groups = [group for group in clusters if width * 0.42 <= median(group) <= width * 0.75]
    if left_groups and right_groups:
        left = max(left_groups, key=len)
        right = max(right_groups, key=len)
        if median(right) - median(left) >= width * 0.28:
            split = round(median(right) - min(median(left), width * 0.08))
            left_lines = [item for item in candidates if abs(item["x"] - median(left)) <= width * 0.08]
            # A full-width question line rules out a body number masquerading as a right column.
            if not any(item["x"] + item["w"] > split + width * 0.04 for item in left_lines):
                return [(0, split), (split, width)]
    return [(0, width)]


def _load_page_image(path: Path) -> np.ndarray:
    with Image.open(path) as source:
        return np.asarray(source.convert("RGB"))[:, :, ::-1].copy()


def _ordered_candidates(pages: dict[str, Any]) -> list[dict[str, Any]]:
    ordered = []
    for data in pages.values():
        for column, (left, right) in enumerate(data["columns"]):
            group = [dict(item, column=column) for item in data["candidates"]
                     if left <= item["x"] <= left + (right - left) * 0.25]
            merged = []
            for item in sorted(group, key=lambda item: (-item["confidence"], item["x"])):
                if any(item["question_id"] == other["question_id"]
                       and abs(item["y"] - other["y"]) <= max(12, item["h"], other["h"])
                       for other in merged):
                    continue
                merged.append(item)
            ordered.extend(sorted(merged, key=lambda item: (item["y"], item["x"])))
    return ordered


def _increasing_anchors(candidates: list[dict[str, Any]]) -> list[dict[str, Any]]:
    # Longest strictly increasing sequence in page/column reading order.
    chains: list[list[dict[str, Any]]] = []
    for item in candidates:
        number = int(item["question_id"][1:])
        preceding = [chain for chain in chains if int(chain[-1]["question_id"][1:]) < number]
        best = max(preceding, key=_chain_quality, default=[])
        chains.append([*best, item])
    return max(chains, key=_chain_quality, default=[])


def _recover_circled_anchors(anchors: list[dict[str, Any]], pages: dict[str, Any],
                             expected: set[str]) -> list[dict[str, Any]]:
    """Recover one circled misread only when adjacent printed numbers identify it."""
    recovered = []
    for previous, following in zip(anchors, anchors[1:]):
        number = int(previous["question_id"][1:]) + 1
        if (f"Q{number}" not in expected or previous["page"] != following["page"]
            or int(following["question_id"][1:]) != number + 1):
            continue
        data = pages[previous["page"]]
        matches = []
        for column in range(previous["column"], following["column"] + 1):
            left, right = data["columns"][column]
            peers = [item for item in anchors if item["page"] == previous["page"] and item["column"] == column]
            if not peers:
                continue
            reference_x = median(item["x"] for item in peers)
            start = previous["y"] + previous["h"] if column == previous["column"] else 0
            stop = following["y"] if column == following["column"] else data["size"][1]
            for line in data["lines"]:
                # Circled subparts are normally indented. Require a printed-number
                # margin, a delimiter, a substantial text line and a unique match.
                if (line["confidence"] >= 0.7 and len(line["text"].strip()) >= 8
                    and re.match(r"^\s*[①-⑳❶-❿]\s*[.．、:：]\s*\S", line["text"])
                    and left <= line["x"] < right
                    and abs(line["x"] - reference_x) <= max(6, min(line["h"] * .5, (right-left) * .025))
                    and start <= line["y"] and line["y"] + line["h"] <= stop
                    and line["w"] >= max(40, line["h"] * 4)):
                    matches.append({**{key: value for key, value in line.items() if key != "text"},
                                    "column": column, "question_id": f"Q{number}", "kind": "ocr-context",
                                    "confidence": min(.8, line["confidence"])})
        if len(matches) == 1:
            recovered.extend(matches)
    return sorted([*anchors, *recovered], key=lambda item: (item["page"] == "back", item["column"], item["y"]))


def _chain_quality(chain: list[dict[str, Any]]) -> tuple[int, float, int]:
    return len(chain), sum(item["confidence"] for item in chain), -sum(item["x"] for item in chain)


def _region(anchor: dict[str, Any], binding: str, bounds: tuple[float, float, float, float],
            size: tuple[int, int]) -> dict[str, Any]:
    width, height = size
    left, top, right, bottom = [round(value) for value in bounds]
    left = max(0, min(width - MIN_REGION_SIZE, left))
    top = max(0, min(height - MIN_REGION_SIZE, top))
    right = max(left + MIN_REGION_SIZE, min(width, right))
    bottom = max(top + MIN_REGION_SIZE, min(height, bottom))
    return {
        "region_uuid": str(uuid4()), "page": anchor["page"], "region_order": 0,
        "x": left, "y": top, "w": right - left, "h": bottom - top,
        "mapped_question_id": binding, "mapping_status": "auto", "is_confirmed": False,
        "multi_region_confirmed": False, "detected_question_id": anchor.get("question_id", binding),
        "confidence": anchor["confidence"],
    }


def _name_region(data: dict[str, Any] | None, anchors: list[dict[str, Any]]) -> dict[str, Any] | None:
    if data is None:
        return None
    lines = data["lines"]
    labels = [line for line in lines if "姓名" in line["text"] and line["confidence"] >= 0.55]
    if not labels:
        return None
    label = min(labels, key=lambda line: (line["y"], -line["confidence"]))
    width, height = data["size"]
    margin_y = max(12, label["h"])
    margin_x = max(24, round(width * 0.04))
    column, (left, right) = next(((index, bounds) for index, bounds in enumerate(data["columns"])
                                  if bounds[0] <= label["x"] < bounds[1]), (0, (0, width)))
    first_question_y = min((item["y"] for item in anchors
                            if item["page"] == "front" and item["column"] == column), default=height)
    label_bottom = label["y"] + label["h"]
    header_stop = min(first_question_y, label_bottom + label["h"])
    header = [line for line in lines if left <= line["x"] < right
              and line["x"] + line["w"] <= right
              and line["y"] < header_stop and line["confidence"] >= 0.55
              and (line["y"] <= label_bottom
                   or any(value in line["text"] for value in _NAME_FOLLOWING_LABELS))
              and not _PAGE_HEADING.search(re.sub(r"\s+", "", line["text"]))]
    header.append(label)
    header_bottom = max(line["y"] + line["h"] for line in header)
    bottom = header_bottom + margin_y
    if first_question_y > header_bottom:
        bottom = min(bottom, max(header_bottom, first_question_y - 4))
    return _region(label, NAME_ID,
                   (max(left, min(line["x"] for line in header) - margin_x),
                    min(line["y"] for line in header) - margin_y,
                    min(right, max(line["x"] + line["w"] for line in header) + margin_x),
                    bottom),
                   data["size"])


def _append_continuation_regions(regions: list[dict[str, Any]], anchors: list[dict[str, Any]],
                                 pages: dict[str, Any], bindings: dict[str, str]) -> None:
    last = None
    for page, data in pages.items():
        height = data["size"][1]
        margin = max(12, round(height * 0.02))
        for column, (left, right) in enumerate(data["columns"]):
            group = [item for item in anchors if item["page"] == page and item["column"] == column]
            stop = group[0]["y"] if group else height
            lines = [line for line in data["lines"] if left <= line["x"] < right
                     and line["y"] + line["h"] <= stop and line["y"] >= 12
                     and line["confidence"] >= 0.55
                     and not any(value in line["text"] for value in ("姓名", *_NAME_FOLLOWING_LABELS))
                     and not _PAGE_HEADING.search(re.sub(r"\s+", "", line["text"]))
                     and not _PAGE_TITLE.search(re.sub(r"\s+", "", line["text"]))]
            if last is not None and lines:
                regions.append(_region(dict(last, page=page), bindings[last["question_id"]],
                                       (left, min(line["y"] for line in lines) - margin,
                                        right, stop + margin), data["size"]))
            if group:
                last = group[-1]
