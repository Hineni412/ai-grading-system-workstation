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


def propose_page(page, rubric, roster, data_root):
    from backend.answer_regions.answer_region_auto_proposal import propose_answer_regions
    from backend.answer_regions.answer_region_models import QuestionBindingCatalog
    from backend.reporting.original_paper_exporter import read_ocr_lines
    from backend.document_parsing.local_ocr import get_local_ocr
    import numpy as np
    qids = tuple(q['question_id'] for q in rubric.get('questions', []))
    path = Path(data_root) / page['image_path']
    engine = get_local_ocr()
    proposal = propose_answer_regions({'front': path}, QuestionBindingCatalog(qids, (), frozenset(qids)), ocr_engine=engine)
    regions = [{'question_id': r['mapped_question_id'], 'x': r['x'], 'y': r['y'], 'w': r['w'], 'h': r['h']}
               for r in proposal['regions'] if r['mapped_question_id'] in qids]
    with Image.open(path) as image:
        lines = read_ocr_lines(np.asarray(image.convert('RGB'))[:, :, ::-1].copy(), page='front', ocr_engine=engine)
    text = ' '.join(str(line['text']) for line in lines)
    # Exact unique name/number is a suggestion. The teacher confirms page ownership.
    candidates = [s for s in roster if (str(s.get('name') or '') and
                  (str(s['name']) in text or str(s['name']) in page['filename'])) or
                  (str(s.get('student_code') or '') and re.search(r'(?<![\w])' + re.escape(str(s['student_code'])) + r'(?![\w])', text))]
    return {'regions': regions, 'student_id': candidates[0]['id'] if len(candidates) == 1 else None,
            'candidates': [{'id': s['id'], 'name': s['name'], 'class_name': s.get('class_name')} for s in candidates],
            'message': '请核对学生和题区后保存；跨页作答可在多页选择同一题号。'}


def validate_regions(regions, page, question_ids):
    for region in regions:
        if region['question_id'] not in question_ids:
            raise ValueError('题区题号不属于本次试卷')
        x, y, w, h = (region[key] for key in ('x', 'y', 'w', 'h'))
        if not (0 <= x < x + w <= page['width'] and 0 <= y < y + h <= page['height']):
            raise ValueError('题区坐标必须位于当前原图内')
