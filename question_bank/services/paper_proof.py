"""Teacher proofreading of one paper. Uploaded files are immutable."""
from __future__ import annotations

import base64
import hashlib
import io
import json
import re
from contextlib import contextmanager
from pathlib import Path
from zipfile import BadZipFile

from question_bank.atomic_files import write_bytes_atomic
from question_bank.database.schema import connect
from question_bank.services.import_notes import notes_path, read_notes, write_notes
from question_bank.services.question_read_service import _ordered_question_assets
from question_bank.services.question_revision import question_revisions
from question_bank.services.rich_content_service import (
    load_question_rich_content, rich_content_path, save_question_rich_content,
)

_IMAGE = re.compile(r"\[\[IMAGE:([^\]|]*?)(?:\|[^\]]*)?\]\]", re.I)
_SLOT = re.compile(r"【图(\d+)】")


class StaleProof(ValueError):
    pass


def _paper(conn, paper_id):
    row = conn.execute("""SELECT id,title,source_file,updated_at,import_status FROM papers
        WHERE id=? AND COALESCE(import_status,'') <> 'deleted'""", (paper_id,)).fetchone()
    if not row:
        raise LookupError("试卷已不在目录中")
    return row


def _source(service, paper):
    try:
        source = service._import_archive_path(str(paper["source_file"] or ""))
        if source.is_file():
            return source
    except (ValueError, OSError):
        pass
    return None


def original(service, paper_id, page=0):
    with connect(service.db_path, update_read_models=False) as conn:
        source = _source(service, _paper(conn, paper_id))
    if not source:
        raise LookupError("没有可读取的原卷")
    if source.suffix.lower() == ".pdf":
        import fitz
        with fitz.open(source) as doc:
            if not page:
                return {"kind": "pdf", "pages": len(doc)}
            if not 1 <= page <= len(doc):
                raise LookupError("原页不存在")
            sheet = doc[page-1]
            scale = min(2.5, 2400 / max(sheet.rect.width, sheet.rect.height, 1))
            return sheet.get_pixmap(matrix=fitz.Matrix(scale, scale), alpha=False).tobytes("png")
    if page:
        raise LookupError("Word 原稿没有固定页码")
    from question_bank.importers.docx_importer import import_docx
    from PIL import Image
    # Read the archived paragraphs, tables and inline pictures without Word,
    # macros, external resources or writing another copy of the document.
    pictures = {}
    def collect(path, data):
        try:
            with Image.open(io.BytesIO(data)) as image:
                image.thumbnail((1050, 1200))
                buf = io.BytesIO()
                image.convert("RGBA").save(buf, format="PNG")
            pictures[str(path)] = base64.b64encode(buf.getvalue()).decode("ascii")
        except (OSError, ValueError):
            pass

    try:
        doc = import_docx(source, asset_root=Path("images"), asset_root_is_output_dir=True, keep_original_equations=True,
                          write_created_file=collect)
    except BadZipFile:
        raise ValueError("无法读取原卷") from None
    lines = []
    for paragraph in doc.rich_paragraphs:
        text = paragraph["text"]
        images = list(dict.fromkeys([*_IMAGE.findall(text), *paragraph.get("image_relationships", {}).values()]))
        images = [path for path in images if path in pictures]
        def marker(match):
            return f"【图{images.index(match[1])+1}】" if match[1] in images else "【原图不可读】"
        lines.append({"text": _IMAGE.sub(marker, text),
                      "images": [pictures[path] for path in images]})
    return {"kind": "docx", "lines": lines}


def reread_material(service, reader, paper_id: int, *, page: int, question: int, image: int):
    """Local suggestion only. Saving is an independent teacher action."""
    import tempfile
    import fitz
    from question_bank.importers.mineru_parse import _run_mineru, _collect_records

    with connect(service.db_path, update_read_models=False) as conn:
        source = _source(service, _paper(conn, paper_id))
        if question and not any(row["id"] == question for row in _rows(conn, paper_id)):
            raise LookupError("题目不属于本卷")
    with tempfile.TemporaryDirectory(prefix="paper-read-") as directory:
        target = Path(directory) / "selection.pdf"
        with fitz.open() as selected:
            if question and image >= 0 and not page:
                from PIL import Image
                path = reader.resolve_asset(question, image).path
                with Image.open(path) as pic:
                    if pic.width * pic.height > 16_000_000:
                        raise ValueError("图片过大")
                    buf = io.BytesIO()
                    pic.convert("RGBA").save(buf, format="PNG")
                    scale = min(4, 1200 / max(pic.size))
                    sheet = selected.new_page(width=pic.width * scale + 40, height=pic.height * scale + 40)
                    sheet.insert_image(sheet.rect + (20, 20, -20, -20), stream=buf.getvalue())
            elif not question and image < 0 and page and source and source.suffix.lower() == ".pdf":
                with fitz.open(source) as doc:
                    if not 1 <= page <= len(doc):
                        raise LookupError("原页不存在")
                    selected.insert_pdf(doc, from_page=page-1, to_page=page-1, links=False, annots=False)
            else:
                raise ValueError("请选择原卷页或配图")
            selected.save(target)
        result = _run_mineru(target)
        if result is None:
            raise ValueError("本机识别暂不可用")
        parts = [block.text.strip() for block in _collect_records(result)
                 if block.kind != "image" and block.text.strip()]
        return {"text": "\n".join(parts)}


def _rows(conn, paper_id):
    rows = conn.execute("""
        SELECT q.*, q.image_paths AS _image_paths, q.question_number AS number, NULL AS occurrence
        FROM questions q WHERE q.paper_id=? AND q.is_deleted=0
        UNION ALL
        SELECT q.*, q.image_paths AS _image_paths, o.question_number AS number, o.id AS occurrence
        FROM paper_question_occurrences o JOIN questions q ON q.id=o.question_id
        WHERE o.paper_id=? AND q.is_deleted=0
    """, (paper_id, paper_id)).fetchall()
    return sorted(rows, key=lambda r: (int(r["number"]) if r["number"].isdecimal() else 10**9, r["number"], r["id"]))


def _assets(row, rich):
    return _ordered_question_assets(row, rich or None)[0]


def _visible(text, assets):
    return _IMAGE.sub(lambda m: f"【图{assets.index(m[1].strip())+1}】"
                      if m[1].strip() in assets else "", text or "")


def _material(service, row):
    return load_question_rich_content(row["id"], root=service.data_root / "question_bank" / "rich_content",
                                      strict=True) or {}


def _snapshot(service, conn, paper_id):
    paper = _paper(conn, paper_id)
    notes = read_notes(service.data_root, paper_id)
    rows = _rows(conn, paper_id)
    versions = question_revisions(conn, [row["id"] for row in rows])
    revision = hashlib.sha256(json.dumps([paper["updated_at"], notes,
        [(r["number"], r["occurrence"], versions[r["id"]]) for r in rows]], sort_keys=True).encode()).hexdigest()
    return paper, notes, rows, revision


def proof(service, paper_id):
    with connect(service.db_path, update_read_models=False) as conn:
        conn.execute("BEGIN")
        paper, notes, rows, revision = _snapshot(service, conn, paper_id)
        questions = []
        for row in rows:
            rich = _material(service, row)
            assets = _assets(row, rich)
            questions.append({"id": row["id"], "number": row["number"],
                "type": row["question_type"] or "", "page": notes["pages"].get(row["number"], 0),
                "stem": _visible(row["question_text"], assets),
                "answer": _visible(row["answer_text"], assets),
                "images": len(assets)})
        return {"id": paper_id, "title": paper["title"], "revision": revision,
                "source": bool(_source(service, paper)), "issues": notes["issues"], "questions": questions,
                "info": notes.get("info", "")}


@contextmanager
def _transaction(service):
    """Restore overwritten sidecars before releasing the SQLite writer lock."""
    with connect(service.db_path, data_root=service.data_root, projection_write_kind="materials") as conn:
        conn.execute("BEGIN IMMEDIATE")
        backups = {}
        def remember(path):
            if path not in backups:
                backups[path] = path.read_bytes() if path.is_file() else None
        try:
            yield conn, remember
            conn.commit()
        except Exception:
            from backend.files.storage_ledger import track_storage_files
            for path, old in backups.items():
                if old is None:
                    with track_storage_files(path):
                        path.unlink(missing_ok=True)
                else:
                    write_bytes_atomic(path, old)
            raise


def _detach(conn, row):
    """A correction belongs only to this appearance, including on the first paper."""
    if row["occurrence"]:
        conn.execute("DELETE FROM paper_question_occurrences WHERE id=?", (row["occurrence"],))
        return True
    other = conn.execute("""SELECT id,paper_id,question_number FROM paper_question_occurrences
                          WHERE question_id=? ORDER BY id LIMIT 1""", (row["id"],)).fetchone()
    if not other:
        return False
    conn.execute("UPDATE questions SET paper_id=?,question_number=? WHERE id=?",
                 (other["paper_id"], other["question_number"], row["id"]))
    conn.execute("DELETE FROM paper_question_occurrences WHERE id=?", (other["id"],))
    return True


def _decode(text, assets):
    if re.search(r"\[\[\s*IMAGE\s*:", text, re.I):
        raise ValueError("不能输入文件路径")
    def marker(match):
        index = int(match[1]) - 1
        if not 0 <= index < len(assets):
            raise ValueError("图片编号无效")
        return f"[[IMAGE:{assets[index]}]]"
    return _SLOT.sub(marker, text.strip())


def _edited_blocks(text, previous, *, exclude):
    # Keep unchanged paragraphs with their native equations and Word runs.
    by_line = {}
    for block in previous:
        by_line.setdefault(block.get("text", ""), []).append(block)
    result = []
    for line in text.splitlines():
        matches = by_line.get(line)
        result.append(matches.pop(0) if matches and not exclude else {"text": line})
    # Floating drawings sometimes have no inline marker in the plain text.
    retained = {p for b in result for p in b.get("image_relationships", {}).values()}
    for block in previous:
        for path in block.get("image_relationships", {}).values():
            if path and path not in exclude and path not in retained and path not in text:
                result.append({"text": f"[[IMAGE:{path}]]"})
                retained.add(path)
    return result


def _save_question(service, conn, remember, paper, number, stem, answer, *, row=None, rich=None,
                   extra_images=(), question_type=None, replaced=None, moved=()):
    if not stem.strip():
        raise ValueError("题干不能为空")
    rich = rich or {}
    previous = json.loads(row["image_paths"]) if row else []
    exclude = set(moved)
    if replaced:
        exclude.add(replaced)
    paths = list(dict.fromkeys(p for p in [*previous, *extra_images, *_IMAGE.findall(stem)] if p not in exclude))
    if row and row["question_text"] == stem and not replaced:
        question_blocks = rich.get("question_blocks", [])
    else:
        # Never reuse stale Word XML after an edit. Retain figures without
        # text markers (notably floating Word drawings) in the new material.
        previous_assets = _assets(row, rich) if row else []
        question_blocks = _edited_blocks(stem, rich.get("question_blocks", []), exclude=exclude)
        retained = {p for b in question_blocks for p in [
            *b.get("image_relationships", {}).values(), *_IMAGE.findall(b.get("text", ""))]}
        missing = [p for p in previous_assets if p not in exclude and p not in retained and p not in answer
                   and p not in (row["answer_text"] or "")
                   and not any(p in b.get("image_relationships", {}).values() for b in rich.get("answer_blocks", []))]
        question_blocks.extend({"text": f"[[IMAGE:{p}]]"} for p in missing)
        paths = list(dict.fromkeys([*paths, *missing]))
    answer_blocks = (rich.get("answer_blocks", []) if row and (row["answer_text"] or "") == answer and not replaced
                     else _edited_blocks(answer, rich.get("answer_blocks", []), exclude=exclude))
    values = (number, stem, answer or None, json.dumps(paths, ensure_ascii=False), int(bool(paths)))
    if row is None or _detach(conn, row):
        cursor = conn.execute("""INSERT INTO questions
            (question_number,question_text,answer_text,image_paths,has_images,paper_id,source_file,
             question_type,origin_type,page_range) VALUES (?,?,?,?,?,?,?,?,?,?)""",
            (*values, paper["id"], paper["source_file"], row["question_type"] if row else question_type,
             "teacher_adapted" if row else "teacher_original", row["page_range"] if row else None))
        qid = cursor.lastrowid
    else:
        qid = row["id"]
        conn.execute("""UPDATE questions SET question_number=?,question_text=?,answer_text=?,image_paths=?,
            has_images=?,updated_at=strftime('%Y-%m-%d %H:%M:%f','now','localtime') WHERE id=?""", (*values, qid))
    if row and row["question_text"] != stem:
        rich = {**rich, "reextract_source": None}
    _write_material(service, conn, remember, qid, question_blocks, answer_blocks, rich)
    return qid


def _write_material(service, conn, remember, qid, question_blocks, answer_blocks, rich, *, layout_only=False):
    from backend.files.storage_ledger import track_storage_files
    from question_bank.services.question_write_service import refresh_question_content_source
    from question_bank.services.duplicate_analysis_copy_service import exact_question_key, upsert_content_index

    root = service.data_root / "question_bank" / "rich_content"
    remember(rich_content_path(qid, root))
    remember(root / f"question_{qid}.json")
    path = save_question_rich_content(qid, root=root, question_blocks=question_blocks, answer_blocks=answer_blocks,
        reextract_source=rich.get("reextract_source"),
        source_points=rich.get("source_points"), source_question_text=rich.get("source_question_text"))
    if path is None:
        # Plain text can replace the last rich block. Do not display obsolete XML.
        for file in (rich_content_path(qid, root), root / f"question_{qid}.json"):
            with track_storage_files(file):
                file.unlink(missing_ok=True)
    if not layout_only:
        refresh_question_content_source(conn, service.db_path, service.data_root, qid)
    saved = dict(conn.execute("SELECT * FROM questions WHERE id=?", (qid,)).fetchone())
    key = exact_question_key(saved, data_root=service.data_root, rich_content={
        "question_blocks": question_blocks, "answer_blocks": answer_blocks})
    upsert_content_index(conn, question_id=qid, key=key)


def _store_picture(service, encoded, remember):
    from PIL import Image
    with Image.open(io.BytesIO(base64.b64decode(encoded, validate=True)), formats=["PNG", "JPEG", "WEBP"]) as image:
        if image.width * image.height > 16_000_000:
            raise ValueError("图片过大")
        buffer = io.BytesIO()
        image.convert("RGBA").save(buffer, format="PNG")
    data = buffer.getvalue()
    path = service.data_root / "question_bank" / "extracted_images" / f"proof_{hashlib.sha256(data).hexdigest()}.png"
    if not path.is_file():
        remember(path)
        write_bytes_atomic(path, data)
    return str(path.relative_to(service.data_root).as_posix())


def save_proof(service, paper_id, change):
    from question_bank.services.question_write_service import _next_paper_updated_at
    with _transaction(service) as (conn, remember):
        paper, notes, rows, revision = _snapshot(service, conn, paper_id)
        if revision != change.revision:
            raise StaleProof("试卷已更新，请重新打开")
        issues = notes["issues"]
        pages = notes["pages"]
        number = change.number
        action = change.action
        if action == "resolve":
            if change.issue is None or not 0 <= change.issue < len(issues):
                raise ValueError("提示不存在")
            issues.pop(change.issue)
        else:
            index = next((i for i, r in enumerate(rows)
                          if r["id"] == change.id and r["number"] == number), None)
            if index is None and action != "add":
                raise StaleProof("题目已更改")
            if action in {"add", "split", "renumber"}:
                new = change.new_number.strip()
                if not re.fullmatch(r"[1-9]\d{0,4}", new) or any(r["number"] == new for r in rows):
                    raise ValueError("请使用未占用的题号")
            if action == "add":
                _save_question(service, conn, remember, paper, new, _decode(change.stem, []),
                               _decode(change.answer, []), question_type=change.kind)
            elif action == "renumber":
                row = rows[index]
                if row["occurrence"]:
                    conn.execute("UPDATE paper_question_occurrences SET question_number=? WHERE id=?",
                                 (new, row["occurrence"]))
                else:
                    conn.execute("UPDATE questions SET question_number=? WHERE id=?", (new, row["id"]))
                if number in pages:
                    pages[new] = pages.pop(number)
                for item in issues:
                    if item["number"] == number:
                        item["number"] = new
            else:
                row = rows[index]
                rich = _material(service, row)
                assets = _assets(row, rich)
                stem, answer = row["question_text"], row["answer_text"] or ""
                extra = []
                moved = set()
                replaced = None
                if action in {"edit", "split"}:
                    if change.stem != _visible(stem, assets):
                        stem = _decode(change.stem, assets)
                    if change.answer != _visible(answer, assets):
                        answer = _decode(change.answer, assets)
                    if action == "split":
                        second_stem = _decode(change.second_stem, assets)
                        second_answer = _decode(change.second_answer, assets)
                        moved = {p for p in assets if (p in second_stem or p in second_answer)
                                 and p not in stem and p not in answer}
                        _save_question(service, conn, remember, paper, new,
                            second_stem, second_answer,
                            question_type=row["question_type"])
                        if number in pages:
                            pages[new] = pages[number]
                elif action == "merge":
                    if index+1 >= len(rows):
                        raise ValueError("没有下一题")
                    other = rows[index+1]
                    if other["id"] == row["id"]:
                        raise ValueError("同题的两次出现不能合并")
                    extra = _assets(other, _material(service, other))
                    stem += "\n" + other["question_text"]
                    stem += "".join(f"\n[[IMAGE:{p}]]" for p in extra
                                    if p not in stem and p not in (other["answer_text"] or ""))
                    answer = "\n".join(filter(None, [answer, other["answer_text"]]))
                    if not _detach(conn, other):
                        conn.execute("UPDATE questions SET is_deleted=1,deleted_at=datetime('now','localtime') WHERE id=?",
                                     (other["id"],))
                    pages.pop(other["number"], None)
                    for item in issues:
                        if item["number"] == other["number"]:
                            item["number"] = number
                elif action == "picture":
                    path = _store_picture(service, change.picture, remember)
                    if change.image is not None:
                        if not 0 <= change.image < len(assets):
                            raise ValueError("原图不存在")
                        replaced = assets[change.image]
                        if path == replaced:
                            replaced = None
                    if replaced:
                        stem = stem.replace(replaced, path)
                        answer = answer.replace(replaced, path)
                    if path not in stem and path not in answer:
                        stem += f"\n[[IMAGE:{path}]]"
                else:
                    raise ValueError("未知校对操作")
                _save_question(service, conn, remember, paper, number, stem, answer,
                               row=row, rich=rich, extra_images=extra, replaced=replaced, moved=moved)

        remember(notes_path(service.data_root, paper_id))
        write_notes(service.data_root, paper_id, notes)
        status = paper["import_status"]
        if status == "needs_review" and not issues:
            status = "imported"
        conn.execute("UPDATE papers SET updated_at=?,import_status=? WHERE id=?",
                     (_next_paper_updated_at(paper["updated_at"]), status, paper_id))
    return proof(service, paper_id)
