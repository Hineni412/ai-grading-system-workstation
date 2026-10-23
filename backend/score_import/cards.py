"""Page-based original attachments; never replaces a scan batch or scores."""
from __future__ import annotations

import hashlib
import io
import re
from pathlib import Path

from PIL import Image, ImageOps

from backend.score_import.context import score_import_dir
from backend.score_import.diagnosis_repository import ImportDiagnosisRepository


def attach_cards(db_path, data_root, session_id, filename, content):
    repository = ImportDiagnosisRepository(db_path)
    upload_id = hashlib.sha256(content).hexdigest()
    existing = [p for p in repository.pages(session_id) if p['upload_id'] == upload_id]
    if existing:
        return existing
    root = score_import_dir(data_root, session_id) / 'cards' / upload_id
    root.mkdir(parents=True, exist_ok=True)
    rows = []
    suffix = Path(filename).suffix.lower()
    if suffix == '.pdf':
        import fitz
        with fitz.open(stream=content, filetype='pdf') as document:
            if not 0 < len(document) <= 1000:
                raise ValueError('答题卡 PDF 页数须在 1 至 1000 页之间')
            for i, page in enumerate(document):
                pixmap = page.get_pixmap(matrix=fitz.Matrix(1.5, 1.5), alpha=False)
                path = root / f'page-{i + 1}.png'
                path.write_bytes(pixmap.tobytes('png'))
                rows.append((session_id, upload_id, filename, i + 1,
                    str(path.relative_to(data_root)), pixmap.width, pixmap.height))
    else:
        with Image.open(io.BytesIO(content)) as source:
            for index in range(getattr(source, 'n_frames', 1)):
                source.seek(index)
                image = ImageOps.exif_transpose(source).convert('RGB')
                path = root / f'page-{index + 1}.png'
                image.save(path)
                rows.append((session_id, upload_id, filename, index + 1,
                    str(path.relative_to(data_root)), image.width, image.height))
    repository.add_pages(rows)
    return [p for p in repository.pages(session_id) if p['upload_id'] == upload_id]


def _student_candidates(page, lines, roster):
    """Intersect independent identity clues; an ambiguous name is never a guess."""
    filename = page['filename']
    header = ' '.join(line['text'] for line in lines
                      if line['confidence'] >= .55 and line['y'] < page['height'] * .3)
    text = ' '.join(line['text'] for line in lines if line['confidence'] >= .55)
    clues = []
    for source, field in ((filename, 'name'), (header, 'name'),
                          (filename, 'student_code'), (text, 'student_code')):
        found = set()
        for student in roster:
            value = str(student.get(field) or '').strip()
            if not value:
                continue
            if field == 'student_code':
                matched = re.search(r'(?<![A-Za-z0-9])' + re.escape(value) + r'(?![A-Za-z0-9])', source)
            else:
                matched = value in source
            if matched:
                found.add(student['id'])
        if found:
            clues.append(found)
    matches = set.intersection(*clues) if clues else set()
    candidates = matches or (set.union(*clues) if clues else set())
    return (next(iter(matches)) if len(matches) == 1 else None,
            [s for s in roster if s['id'] in candidates])


def _reuse_layout(page, lines, layouts, qids):
    """Reuse aligned scans only when printed question numbers AND positions agree."""
    from backend.reporting.original_paper_exporter import printed_question_candidates
    anchors = printed_question_candidates(lines, set(qids))
    found = {a['question_id'] for a in anchors}
    for source in layouts:
        regions = source['regions']
        if source['id'] == page['id'] or not regions:
            continue
        if abs((page['width'] / page['height']) / (source['width'] / source['height']) - 1) > .02:
            continue
        # Same size alone cannot distinguish the front and back of a card.
        if found != {r['question_id'] for r in regions} or len(found) != len(regions):
            continue
        if not all(any(a['question_id'] == r['question_id']
                       and r['x'] / source['width'] - .01 <= a['x'] / page['width']
                       <= (r['x'] + r['w'] * .3) / source['width']
                       and abs(a['y'] / page['height'] - r['y'] / source['height'] - .02) <= .035
                       for a in anchors) for r in regions):
            continue
        copied = []
        for r in regions:
            x = round(r['x'] / source['width'] * page['width'])
            y = round(r['y'] / source['height'] * page['height'])
            right = round((r['x'] + r['w']) / source['width'] * page['width'])
            bottom = round((r['y'] + r['h']) / source['height'] * page['height'])
            copied.append(dict(question_id=r['question_id'], x=x, y=y,
                               w=max(1, right - x), h=max(1, bottom - y)))
        validate_regions(copied, page, set(qids))
        return copied, source['id']
    return None


def propose_page(page, rubric, roster, data_root, *, layouts=(), keep_regions=False):
    from backend.answer_regions.answer_region_auto_proposal import propose_answer_regions
    from backend.answer_regions.answer_region_models import QuestionBindingCatalog
    from backend.reporting.original_paper_exporter import read_ocr_lines
    from backend.document_parsing.local_ocr import get_local_ocr
    import numpy as np
    qids = tuple(q['question_id'] for q in rubric.get('questions', []))
    path = Path(data_root) / page['image_path']
    engine = get_local_ocr()
    with Image.open(path) as image:
        lines = read_ocr_lines(np.asarray(image.convert('RGB'))[:, :, ::-1].copy(), page='front', ocr_engine=engine)
    source_id = None
    if keep_regions and page['regions']:
        regions = page['regions']
    elif reused := _reuse_layout(page, lines, layouts, qids):
        regions, source_id = reused
    else:
        proposal = propose_answer_regions({'front': path}, QuestionBindingCatalog(qids, (), frozenset(qids)), ocr_engine=engine)
        regions = [{'question_id': r['mapped_question_id'], 'x': r['x'], 'y': r['y'], 'w': r['w'], 'h': r['h']}
                   for r in proposal['regions'] if r['mapped_question_id'] in qids]
    student_id, candidates = _student_candidates(page, lines, roster)
    return {'regions': regions, 'student_id': student_id, 'layout_source_id': source_id,
            'candidates': [{'id': s['id'], 'name': s['name'], 'class_name': s.get('class_name')} for s in candidates],
            'message': '学生身份不明确，请选择本页学生。' if student_id is None else
                       '未识别到题区，请选择已有版式或手动标注。' if not regions else ''}


def validate_regions(regions, page, question_ids):
    for region in regions:
        if region['question_id'] not in question_ids:
            raise ValueError('题区题号不属于本次试卷')
        x, y, w, h = (region[key] for key in ('x', 'y', 'w', 'h'))
        if not (0 <= x < x + w <= page['width'] and 0 <= y < y + h <= page['height']):
            raise ValueError('题区坐标必须位于当前原图内')
