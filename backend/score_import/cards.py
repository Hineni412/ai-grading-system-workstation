"""Page-based original attachments; never replaces a scan batch or scores."""
from __future__ import annotations

import hashlib
import io
import re
import unicodedata
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from PIL import Image, ImageOps

from backend.files.data_transfer_service import ensure_controlled_path
from backend.files.page_archive import JPEG_PAGE_OPTIONS
from backend.files.session_cleanup import session_lifecycle_guard
from backend.score_import.context import score_import_dir
from backend.score_import.diagnosis_repository import ImportDiagnosisRepository


_FILENAME_MATCH_BOUNDARIES = {
    'name': re.compile(r'[^A-Za-z\u3400-\u9fff]'),
    'student_code': re.compile(r'[^A-Za-z0-9]'),
}


def attach_cards(db_path, data_root, session_id, filename, content: bytes | Path):
    from backend.files.storage_ledger import track_storage_paths
    if isinstance(content, Path):
        with content.open('rb') as source:
            upload_id = hashlib.file_digest(source, 'sha256').hexdigest()
    else:
        upload_id = hashlib.sha256(content).hexdigest()
    data_root = Path(data_root)
    repository = ImportDiagnosisRepository(db_path)
    with session_lifecycle_guard(session_id):
        existing = repository.pages(session_id, upload_id=upload_id)
        if existing:
            return existing
        root = score_import_dir(data_root, session_id) / 'cards' / upload_id
        ensure_controlled_path(root, data_root)
        if root.exists():
            # A prior interrupted upload can leave files without a database row.
            root = root.with_name(f'{upload_id}-{uuid4().hex}')
        temp_root = data_root / 'temp'
        ensure_controlled_path(temp_root, data_root)
        temp_root.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(prefix='card-pages-', dir=temp_root) as temporary:
            staged = Path(temporary) / 'pages'
            staged.mkdir()
            dimensions = _write_card_pages(staged, filename, content)
            rows = [
                (session_id, upload_id, filename, number,
                 str((root / f'page-{number}.jpg').relative_to(data_root)), width, height)
                for number, (width, height) in enumerate(dimensions, start=1)
            ]
            root.parent.mkdir(parents=True, exist_ok=True)
            with track_storage_paths(data_root, root):
                staged.rename(root)
                try:
                    repository.add_pages(rows)
                except Exception:
                    if not repository.pages(session_id, upload_id=upload_id):
                        root.rename(staged)
                    raise
        return repository.pages(session_id, upload_id=upload_id)


def _write_card_pages(directory: Path, filename: str, content: bytes | Path) -> list[tuple[int, int]]:
    dimensions = []
    if Path(filename).suffix.lower() == '.pdf':
        import fitz

        document = (fitz.open(filename=content, filetype='pdf') if isinstance(content, Path)
                    else fitz.open(stream=content, filetype='pdf'))
        with document:
            if not 0 < len(document) <= 1000:
                raise ValueError('答题卡 PDF 页数须在 1 至 1000 页之间')
            for number, page in enumerate(document, start=1):
                pixmap = page.get_pixmap(matrix=fitz.Matrix(1.5, 1.5), alpha=False)
                size = (pixmap.width, pixmap.height)
                with Image.frombytes('RGB', size, pixmap.samples_mv) as image:
                    image.save(directory / f'page-{number}.jpg', 'JPEG', **JPEG_PAGE_OPTIONS)
                del pixmap
                dimensions.append(size)
    else:
        with Image.open(content if isinstance(content, Path) else io.BytesIO(content)) as source:
            for index in range(getattr(source, 'n_frames', 1)):
                source.seek(index)
                with ImageOps.exif_transpose(source).convert('RGB') as image:
                    image.save(directory / f'page-{index + 1}.jpg', 'JPEG', **JPEG_PAGE_OPTIONS)
                    dimensions.append(image.size)
    return dimensions


def _student_id_from_stem(stem, indices):
    clues = []
    for boundary, values, lengths in indices:
        separators = [match.start() for match in boundary.finditer(stem)]
        ends = {*separators, len(stem)}
        found = set()
        for start in (0, *(separator + 1 for separator in separators)):
            for length in lengths:
                end = start + length
                if end in ends:
                    found.update(values.get(stem[start:end], ()))
        if found:
            clues.append(found)
    matches = set.intersection(*clues) if clues else set()
    return next(iter(matches)) if len(matches) == 1 else None


def iter_filename_metadata(pages, roster=()):
    """Resolve filename hints using one roster index for all pages."""
    values_by_field = {field: {} for field in _FILENAME_MATCH_BOUNDARIES}
    for student in roster:
        for field, values in values_by_field.items():
            value = str(student.get(field) or '').strip()
            if value:
                values.setdefault(value, set()).add(student['id'])
    indices = [
        (_FILENAME_MATCH_BOUNDARIES[field], values, {len(value) for value in values})
        for field, values in values_by_field.items() if values
    ]
    student_ids = {}
    for page in pages:
        filename = unicodedata.normalize('NFKC', page['filename'].replace('\\', '/').rsplit('/', 1)[-1])
        path = Path(filename)
        stem = path.stem
        side_match = re.search(r'\(([12])\)$', stem)
        side = None
        if side_match and path.suffix.lower() != '.pdf' and page.get('page_number', 1) == 1:
            side = 'front' if side_match[1] == '1' else 'back'
        if stem not in student_ids:
            student_ids[stem] = _student_id_from_stem(stem, indices)
        yield {'card_side': side, 'filename_student_id': student_ids[stem]}


def filename_metadata(page, roster=()):
    """The exporting system's name and (1)/(2) suffix define ownership and side."""
    return next(iter_filename_metadata((page,), roster))


def same_named_layout(page, source):
    side = filename_metadata(page)['card_side']
    return bool(side and side == filename_metadata(source)['card_side']
                and abs((page['width'] / page['height']) / (source['width'] / source['height']) - 1) <= .02)


def scaled_regions(source, page):
    copied = []
    for r in source['regions']:
        x = round(r['x'] / source['width'] * page['width'])
        y = round(r['y'] / source['height'] * page['height'])
        right = round((r['x'] + r['w']) / source['width'] * page['width'])
        bottom = round((r['y'] + r['h']) / source['height'] * page['height'])
        copied.append(dict(question_id=r['question_id'], x=x, y=y, w=max(1, right-x), h=max(1, bottom-y)))
    return copied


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
        copied = scaled_regions(source, page)
        validate_regions(copied, page, set(qids))
        return copied, source['id']
    return None


def propose_page(page, rubric, roster, data_root, *, layouts=(), keep_regions=False):
    qids = tuple(q['question_id'] for q in rubric.get('questions', []))
    identity = filename_metadata(page, roster)
    source = next((p for p in layouts if p['id'] != page['id'] and p['regions'] and same_named_layout(page, p)), None)
    source_id = None
    if keep_regions and page['regions']:
        regions = page['regions']
    elif source:
        regions, source_id = scaled_regions(source, page), source['id']
    else:
        import numpy as np
        from backend.document_parsing.local_ocr import get_local_ocr
        from backend.score_import.card_regions import propose_card_frames
        from backend.answer_regions.answer_region_auto_proposal import propose_answer_regions
        from backend.answer_regions.answer_region_models import QuestionBindingCatalog
        from backend.reporting.original_paper_exporter import read_ocr_lines
        engine = get_local_ocr()
        from backend.files.page_archive import resolve_archived_page_path
        path = resolve_archived_page_path(Path(data_root), page['image_path'])
        with Image.open(path) as image:
            pixels = np.asarray(image.convert('RGB'))[:, :, ::-1].copy()
        regions = propose_card_frames(pixels, rubric, ocr_engine=engine)
        if not regions:
            lines = read_ocr_lines(pixels, page='front', ocr_engine=engine)
            reused = _reuse_layout(page, lines, layouts, qids)
            if reused:
                regions, source_id = reused
            else:
                proposal = propose_answer_regions({'front': path}, QuestionBindingCatalog(qids, (), frozenset(qids)), ocr_engine=engine)
                regions = [{'question_id': r['mapped_question_id'], 'x': r['x'], 'y': r['y'], 'w': r['w'], 'h': r['h']}
                           for r in proposal['regions'] if r['mapped_question_id'] in qids]
    validate_regions(regions, page, set(qids))
    return {'regions': regions, 'student_id': identity['filename_student_id'], 'layout_source_id': source_id,
            **identity, 'message': '文件名无法唯一对应学生，请为此文件选择学生。' if identity['filename_student_id'] is None else
                       '未找到题框，可在调整题框中补充。' if not regions else ''}


def validate_regions(regions, page, question_ids):
    for region in regions:
        if region['question_id'] not in question_ids:
            raise ValueError('题区题号不属于本次试卷')
        x, y, w, h = (region[key] for key in ('x', 'y', 'w', 'h'))
        if not (0 <= x < x + w <= page['width'] and 0 <= y < y + h <= page['height']):
            raise ValueError('题区坐标必须位于当前原图内')
