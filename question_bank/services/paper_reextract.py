"""Preview original paper stems against current IDs, then update a checked subset in place."""
from __future__ import annotations

import base64
import hashlib
import io
import json
import re
import tempfile
from collections import Counter
from dataclasses import dataclass
from difflib import SequenceMatcher
from pathlib import Path
from xml.etree import ElementTree

from docx.oxml.ns import qn

from integration.data_generation import suspend_generation_connections
from question_bank.atomic_files import write_bytes_atomic
from question_bank.database.schema import connect
from question_bank.importers.batch_importer import ScannedPaper, import_scanned_papers
from question_bank.services.asset_path_service import resolve_question_bank_asset_path
from question_bank.services.import_notes import read_notes
from question_bank.services.paper_proof import (
    StaleProof, _IMAGE, _assets, _material, _paper, _rows, _snapshot, _source,
    _transaction, _visible, _write_material,
)
from question_bank.services.preview_html import block_preview_html
from question_bank.services.rich_content_service import analysis_stem, stem_display_key
from question_bank.services.question_write_service import QuestionBankWriteService, _next_paper_updated_at


def _digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def _remap(value, names):
    if isinstance(value, dict):
        return {key: _remap(v, names) for key, v in value.items()}
    if isinstance(value, list):
        return [_remap(v, names) for v in value]
    if not isinstance(value, str):
        return value
    if value in names:
        return names[value]
    return _IMAGE.sub(lambda m: m[0].replace(m[1], names[m[1].strip()]), value)


@dataclass
class Stem:
    text: str
    blocks: list[dict]
    paths: list[str]
    images: dict[str, bytes]
    source: dict

    @property
    def formulas(self):
        return sum(len(re.findall(r"<m:oMath[\s>]", b.get("xml", ""))) for b in self.blocks)

    def signature(self):
        return _digest([self.text, self.blocks, self.paths, list(self.images)])

    def view(self):
        # Render trusted Word markup in the same way as the question card. Do
        # not return filesystem paths, XML, or temporary asset URLs to the UI.
        paths = list(self.images)
        return {
            "text": _visible(self.text, paths),
            "formulas": self.formulas,
            "blocks": [{"text": _visible(b["text"], paths),
                        "html": block_preview_html(b.get("xml", ""), {}, expected_text=b["text"]) or ""}
                       for b in self.blocks],
            "pictures": [_thumbnail(blob) for blob in self.images.values()],
        }


def _thumbnail(blob):
    from PIL import Image
    if blob:
        try:
            with Image.open(io.BytesIO(blob)) as picture:
                if picture.width * picture.height <= 16_000_000:
                    picture.thumbnail((600, 400))
                    buf = io.BytesIO()
                    picture.convert("RGBA").save(buf, format="PNG")
                    return base64.b64encode(buf.getvalue()).decode("ascii")
        except (OSError, ValueError, Image.DecompressionBombError):
            pass
    return ""


def _stem(service, row, rich, *, fresh=False):
    # Compare bytes instead of temporary filenames. Only carry stem assets out
    # of staging. Companion answers, including their own images, stay untouched.
    blocks = rich.get("question_blocks", [])
    paths = json.loads(row["image_paths"] or "[]")
    assets = _assets({**dict(row), "answer_text": ""}, {"question_blocks": blocks, "answer_blocks": []})
    names, images = {}, {}
    for stored in assets:
        try:
            file = resolve_question_bank_asset_path(stored, data_root=service.data_root,
                search_subdirs=("question_bank/extracted_images", "question_bank/document_pages"))
            relative = file.resolve().relative_to(service.data_root.resolve())
            if relative.parts[:2] not in {("question_bank", "extracted_images"),
                                          ("question_bank", "document_pages"), ("question_bank", "previews")}:
                raise ValueError("配图不在资源目录")
            blob = file.read_bytes()
            key = f"question_bank/extracted_images/stem_{hashlib.sha256(blob).hexdigest()}{file.suffix.lower()}"
        except (ValueError, OSError):
            if fresh:
                raise ValueError("提取的配图不完整") from None
            key, blob = "missing_" + _digest(stored), b""
        names[stored] = key
        images[key] = blob
    source = {k: rich[k] for k in ("source_question_text", "source_points") if k in rich}
    return Stem(_remap(row["question_text"], names), _remap(blocks, names),
                _remap(paths, names), images, _remap(source, names))


def _extract(path, digest):
    # A new, private destination bypasses library deduplication without
    # deleting the existing paper or attaching anything to the live bank.
    with (tempfile.TemporaryDirectory(prefix="paper-reextract-") as directory,
          suspend_generation_connections(Path(directory) / "databases" / "question_bank.db")):
        root = Path(directory)
        source = root / ("original" + path.suffix.lower())
        raw = path.read_bytes()
        if hashlib.sha256(raw).hexdigest() != digest:
            raise StaleProof
        source.write_bytes(raw)
        database = root / "databases" / "question_bank.db"
        service = QuestionBankWriteService(database, data_root=root)
        item = import_scanned_papers(
            [ScannedPaper(str(source), source.suffix[1:], title="原卷", as_paper=True)],
            database, data_root=root, archive_sources=False,
        ).files[0]
        if not item.imported or not item.question_count:
            raise ValueError("未取得题面")
        notes = read_notes(root, item.paper_id)
        with connect(database, update_read_models=False) as conn:
            result = {}
            for row in _rows(conn, item.paper_id):
                number = row["number"]
                if number in result:
                    result[number] = None
                    continue
                rich = _material(service, row)
                if source.suffix == ".docx" and not rich.get("question_blocks"):
                    raise ValueError("Word 题面不完整")
                stem = _stem(service, row, rich, fresh=True)
                if directory in json.dumps([stem.blocks, stem.source], ensure_ascii=False).replace("\\\\", "\\"):
                    raise ValueError("原卷存在未归档的资源")
                result[number] = stem
            return result, notes["issues"]


def _printing_text(text):
    # Two legacy converters emit different widths for the same MathType space.
    return text.replace("\u2004", "\u2003").replace("<sup>′</sup>", "′")


def _math_tokens(node):
    """Ignore transparent Word wrappers, never flatten fractions, powers or roots."""
    tag = node.tag.rsplit("}", 1)[-1]
    if tag in {"rPr", "ctrlPr"}:
        return ()
    if tag == "t":
        return tuple(_printing_text(node.text or ""))
    if tag == "box" and len(node) == 1 and node[0].tag == qn("m:e") and not node.attrib:
        return _math_tokens(node[0])[1:-1]
    if tag == "sSup" and len(node) == 2 and node[1].tag == qn("m:sup"):
        if _math_tokens(node[1]) == (("sup", ()), "′", "/sup") and node[0].tag == qn("m:e"):
            return (*_math_tokens(node[0])[1:-1], "′")
    children = list(node)
    if tag == "rad" and children and children[0].tag == qn("m:radPr"):
        props = children[0]
        if len(props) == 1 and props[0].tag == qn("m:degHide") and len(children) == 3:
            degree = children[1]
            if degree.tag == qn("m:deg") and props[0].get(qn("m:val")) == ("0" if len(degree) else "1"):
                children = children[1:] if len(degree) else children[2:]
    tokens = tuple(part for child in children for part in _math_tokens(child))
    if tag == "r":
        return tokens
    return ((tag, tuple(sorted(node.attrib.items()))), *tokens, "/" + tag)


def _word_signature(block, prefix):
    if not block.get("xml"):
        return None
    root = ElementTree.fromstring(block["xml"])
    # Preserve where each formula, script and image appears in the text.
    structure, words = [], []
    for element in root.iter():
        if element.tag == qn("w:t"):
            words.extend(element.text or "")
        elif element.tag == qn("m:oMath"):
            words.append("\0")
            structure.append(_math_tokens(element))
        elif element.tag in {qn("w:vertAlign"), qn("w:tr"), qn("w:tc"), qn("w:drawing"), qn("w:pict")}:
            words.append("\0")
            structure.append((element.tag, element.get(qn("w:val"))))
    return (prefix.sub("", _printing_text("".join(words)), count=1), structure)


def _layout_only(number, before, after):
    if (not before.blocks or len(before.blocks) != len(after.blocks) or before.source != after.source
            or before.paths != after.paths
            or _printing_text(before.text) != _printing_text(after.text)
            or list(before.images) != list(after.images) or not all(before.images.values())):
        return False
    for index, (old, new) in enumerate(zip(before.blocks, after.blocks)):
        prefix = re.compile(r"^\s*" + re.escape(number) + r"[.．、]\s+") if not index else re.compile(r"(?!)")
        if (prefix.sub("", _printing_text(old["text"])) != prefix.sub("", _printing_text(new["text"]))
                or list(old.get("image_relationships", {}).values()) != list(new.get("image_relationships", {}).values())
                or not old.get("xml") or _word_signature(old, prefix) != _word_signature(new, prefix)):
            return False
    return True


def _compare(row, before, after, *, shared, repeated, warned, layout_only):
    if shared:
        return "skip", "多卷共用，保留原题"
    if repeated:
        return "skip", "题号重复，无法唯一匹配"
    if not after or not after.text.strip():
        return "skip", "原卷未找到对应题"
    if before.signature() == after.signature():
        return "same", "题面一致"
    if row["origin_type"] in ("teacher_original", "teacher_adapted"):
        return "skip", "教师新增或改编题"
    if after.formulas < before.formulas or len(after.images) < len(before.images):
        return "skip", "公式或配图减少，保留原题"
    old, new = (re.sub(r"\s+", "", _IMAGE.sub("", s.text)) for s in (before, after))
    if old != new:
        if SequenceMatcher(None, old, new).ratio() < 0.55:
            return "skip", "题文差异过大，不能仅按题号替换"
        return "review", "题文有变化，请逐题核对"
    if warned or not old:
        return "review", "提取有疑点，请逐题核对"
    if list(before.images) != list(after.images):
        return "review", "配图有变化，请逐题核对"
    if layout_only:
        return "match", "仅排版变化，保留原分析"
    return "review", "公式或版式有变化，请逐题核对"


def _compare_paper(service, conn, paper_id, extraction, digest, *, preview):
    fresh, issues = extraction
    paper, _, rows, version = _snapshot(service, conn, paper_id)
    path = _source(service, paper)
    if path is None or hashlib.sha256(path.read_bytes()).hexdigest() != digest:
        raise StaleProof
    repeated = Counter(row["number"] for row in rows)
    shared = {r[0] for r in conn.execute(
        "SELECT question_id FROM paper_question_occurrences WHERE question_id IN "
        "(SELECT id FROM questions WHERE paper_id=?)", (paper_id,))}
    warned = {item["number"] for item in issues}
    changes, items = {}, []
    identity = [paper_id, paper["source_file"], version, digest, issues,
                {n: [s.signature(), s.source] if s else None for n, s in fresh.items()}]
    for row in rows:
        qid, number = row["id"], row["number"]
        rich = _material(service, row)
        before = _stem(service, row, rich)
        after = fresh.get(number)
        layout_only = bool(after and _layout_only(number, before, after))
        state, reason = _compare(row, before, after,
            shared=bool(row["occurrence"]) or qid in shared,
            repeated=repeated[number] != 1 or (number in fresh and after is None),
            warned=number in warned or "" in warned, layout_only=layout_only)
        identity.append([qid, number, state, before.signature(), _digest(rich)])
        if state in {"match", "review"}:
            if layout_only:
                text, blocks = analysis_stem(rich, row["question_text"])
                if blocks is rich.get("question_blocks"):
                    text, blocks = before.text, before.blocks
                source = {
                    "text": text, "blocks": blocks, "display_key": stem_display_key(after.text, after.blocks)}
            else:
                source = None
            changes[qid] = (after, rich, source)
        if preview:
            items.append({"id": qid, "number": number, "state": state, "reason": reason,
                          "layout_only": layout_only,
                          "before": before.view(), "after": after.view() if after else None})
    return {"revision": _digest(identity), "title": paper["title"], "items": items,
            "extra": [n for n in fresh if n not in repeated]}, changes, paper


def reextract(service, paper_id, change=None):
    with connect(service.db_path, update_read_models=False) as conn:
        path = _source(service, _paper(conn, paper_id))
    if not path:
        raise FileNotFoundError
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    extraction = _extract(path, digest)
    if change is None:
        with connect(service.db_path, update_read_models=False) as conn:
            conn.execute("BEGIN")
            return _compare_paper(service, conn, paper_id, extraction, digest, preview=True)[0]

    # The client submits only IDs and a revision. Rebuild the candidate from
    # the archive outside the write lock, then check both sides inside it.
    with _transaction(service) as (conn, remember):
        plan, changes, paper = _compare_paper(service, conn, paper_id, extraction, digest, preview=False)
        if plan["revision"] != change.revision:
            raise StaleProof
        ids = set(change.question_ids)
        if not ids or len(ids) != len(change.question_ids) or not ids.issubset(changes):
            raise ValueError("所选题不在可更新范围内")
        for qid in sorted(ids):
            stem, rich, source = changes[qid]
            for relative, blob in stem.images.items():
                target = service.data_root / relative
                target.resolve().relative_to(service.data_root.resolve())
                if target.is_file():
                    if target.read_bytes() != blob:
                        raise ValueError("配图校验失败")
                else:
                    remember(target)
                    write_bytes_atomic(target, blob)
            conn.execute("""UPDATE questions SET question_text=?,image_paths=?,has_images=?,
                updated_at=strftime('%Y-%m-%d %H:%M:%f','now','localtime')
                WHERE id=? AND paper_id=? AND is_deleted=0""",
                (stem.text, json.dumps(stem.paths, ensure_ascii=False), int(bool(stem.images)), qid, paper_id))
            _write_material(service, conn, remember, qid, stem.blocks, rich.get("answer_blocks", []),
                            {**stem.source, "reextract_source": source}, layout_only=source is not None)
        conn.execute("UPDATE papers SET updated_at=? WHERE id=?",
                     (_next_paper_updated_at(paper["updated_at"]), paper_id))
    return {"updated": len(ids)}
