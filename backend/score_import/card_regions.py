"""Printed answer-card frames and question labels; never interpret answers."""
from __future__ import annotations

import re

import cv2
import numpy as np

from backend.reporting.original_paper_exporter import read_ocr_lines

OBJECTIVE_TYPES = {'choice', 'single_choice', 'multi_choice', 'multiple_choice',
                   'fill_blank', 'direct_answer', 'judgement', 'true_false'}


def _bands(values):
    groups = []
    for value in values:
        if groups and value - groups[-1][-1] <= 5:
            groups[-1].append(value)
        else:
            groups.append([value])
    return [round(sum(group) / len(group)) for group in groups]


def printed_frames(image):
    """Join thin scanned rules without transforming or registering the image."""
    height, width = image.shape[:2]
    # Red annotations disappear in the red channel; black printed rules remain.
    dark = cv2.threshold(image[:, :, 2], 210, 255, cv2.THRESH_BINARY_INV)[1]
    horizontal = cv2.morphologyEx(cv2.dilate(dark, np.ones((5, 1), np.uint8)),
        cv2.MORPH_OPEN, np.ones((1, max(30, round(width * .05))), np.uint8)) > 0
    vertical = cv2.morphologyEx(cv2.dilate(dark, np.ones((1, 5), np.uint8)),
        cv2.MORPH_OPEN, np.ones((max(30, round(height * .04)), 1), np.uint8)) > 0
    columns = _bands(np.flatnonzero(vertical.sum(axis=0) >= height * .10))
    frames = []
    for left in columns:
        for right in columns:
            span = right - left
            if not width * .18 <= span <= width * .55:
                continue
            # Red grading strokes can erase one end of a rule. Underlines stop short
            # of both sides, so require one border contact and near-full coverage.
            rows = []
            for y in _bands(np.flatnonzero(horizontal[:, left:right].sum(axis=1) >= span * .75)):
                band = horizontal[max(0, y-6):y+7, left:right].any(axis=0)
                if (band.mean() >= .85 and band[:max(12, round(span*.10))].any()
                        and band[-max(12, round(span*.10)):].any()
                        and (band[:12].any() or band[-12:].any())
                        and np.diff(np.flatnonzero(band)).max(initial=0) <= span*.10):
                    rows.append(y)
            for top, bottom in zip(rows, rows[1:]):
                if bottom - top < height * .035:
                    continue
                if all(vertical[top:bottom, max(0, x-5):min(width, x+6)].any(axis=1).mean() >= .40
                       for x in (left, right)):
                    frames.append(dict(x=left, y=top, w=span, h=bottom-top))
    # A diagram's vertical line can create a smaller apparent rectangle inside a frame.
    frames = [r for r in frames if not any(other != r and other['x'] <= r['x']
              and other['y'] <= r['y'] and other['x']+other['w'] >= r['x']+r['w']
              and other['y']+other['h'] >= r['y']+r['h'] for other in frames)]
    return sorted(frames, key=lambda r: (r['x'], r['y']))


def _number(text):
    match = re.match(r'^\s*(?:第\s*|Q\s*)?(\d{1,3})\s*(?:题|[.．、:：]|[（(]|\[?[ABCD]|$)', text, re.I)
    return f'Q{int(match[1])}' if match else None


def propose_card_frames(image, rubric, *, ocr_engine):
    """A shared objective block may serve several questions, with no inferred answers."""
    questions = {q['question_id']: q for q in rubric.get('questions', [])}
    frames = printed_frames(image)
    if not frames:
        return []
    lines = read_ocr_lines(image, page='front', ocr_engine=ocr_engine)
    regions = []
    for box in frames:
        x, y, w, h = (box[key] for key in ('x', 'y', 'w', 'h'))
        inside = [line for line in lines if line['confidence'] >= .55
                  and x-12 <= line['x'] < x+w and y-12 <= line['y'] < y+h]
        if any(re.search('姓名|班级|准考证|注意事项|答题前|填涂|缺考', line['text']) for line in inside):
            continue
        anchors = [(line, _number(line['text'])) for line in inside]
        anchors = [(line, qid) for line, qid in anchors if qid in questions]
        # A compact corner crop recovers labels merged with handwriting in full-page OCR.
        if not anchors:
            crop = image[max(0, y-3):y+min(h, 85), max(0, x-12):x+max(65, round(w*.12))]
            extra = read_ocr_lines(crop, page='front', ocr_engine=ocr_engine,
                                   source_size=(image.shape[1], image.shape[0]), offset=(max(0, x-12), max(0, y-3)))
            anchors = [(line, _number(line['text'])) for line in extra
                       if line['confidence'] >= .55 and _number(line['text']) in questions]
        if not anchors:
            continue
        objective = [(line, qid) for line, qid in anchors
                     if questions[qid].get('question_type') in OBJECTIVE_TYPES]
        types = {questions[qid].get('question_type') for _, qid in objective}
        covered = set()
        for kind in types:
            numbers = [int(qid[1:]) for _, qid in objective
                       if questions[qid].get('question_type') == kind and qid[1:].isdigit()]
            if numbers:
                covered.update(f'Q{n}' for n in range(min(numbers), max(numbers)+1)
                               if questions.get(f'Q{n}', {}).get('question_type') == kind)
        expected = {qid for qid, question in questions.items()
                    if question.get('question_type') in types}
        if expected - covered and h <= max(120, image.shape[0] * .15):
            # Full-page OCR can turn a clear "13." into "3". Read the compact
            # objective frame before reusing its layout for other students.
            extra = read_ocr_lines(image[y:y+h, x:x+w], page='front', ocr_engine=ocr_engine,
                                   source_size=(image.shape[1], image.shape[0]), offset=(x, y))
            for line in extra:
                qid = _number(line['text'])
                if line['confidence'] < .55 or qid not in questions:
                    continue
                nearby = next((i for i, (old, _) in enumerate(anchors)
                               if abs(old['x']-line['x']) <= max(old['w'], line['w'])/2+8
                               and abs(old['y']-line['y']) <= max(old['h'], line['h'])/2+8), None)
                if nearby is None:
                    anchors.append((line, qid))
                elif line['confidence'] > anchors[nearby][0]['confidence']:
                    anchors[nearby] = (line, qid)
        solutions = [(line, qid) for line, qid in anchors
                     if questions[qid].get('question_type') not in OBJECTIVE_TYPES and line['x'] <= x+w*.15]
        if solutions:
            qids = [min(solutions, key=lambda item: item[0]['y'])[1]]
        else:
            objective = {qid for _, qid in anchors if questions[qid].get('question_type') in OBJECTIVE_TYPES}
            if not objective:
                continue
            numbers = [int(qid[1:]) for qid in objective if qid[1:].isdigit()]
            qids = [f'Q{n}' for n in range(min(numbers), max(numbers)+1)
                    if questions.get(f'Q{n}', {}).get('question_type') in OBJECTIVE_TYPES] if numbers else sorted(objective)
        for qid in qids:
            if not any(r['question_id'] == qid for r in regions):
                regions.append(dict(question_id=qid, **box))
    return sorted(regions, key=lambda r: int(r['question_id'][1:]) if r['question_id'][1:].isdigit() else 999)
