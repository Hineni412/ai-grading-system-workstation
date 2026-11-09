"""Bank answer content for the lesson prototype: sections, part slicing, HTML.

Read-only: rich_content sidecar files + the shared read-only bank connection.
"""
from __future__ import annotations

import html
import re
import sqlite3
from collections import deque
from pathlib import Path

from backend.reporting.analysis_report_exporter import _report_inline_math
from backend.students.wrong_question_parts import _keep, _layout, _label_path
from question_bank.document_pipeline.legacy_exports import (
    data_root_for_database, published_math_metadata)
from question_bank.services.preview_html import block_preview_html
from question_bank.services.rich_content_service import strip_answer_question_echo

SECTION_MARK = re.compile(r"^\s*【(分析|解答|详解|解析|答案|点评|点睛)】")
IMAGE_MARK = re.compile(r"\[\[IMAGE:([^\]]+)\]\]", re.IGNORECASE | re.DOTALL)

# bid -> {"qb": [...], "sections": {"分析": [...], "解答": [...], "点评": [...]},
#         "pre": [...], "img": {path: n}, "img_paths": [...]}
_BANK_CACHE: dict[int, dict] = {}


def _register_image(entry: dict, path: str) -> str:
    path = str(path or "").strip()
    if not path:
        return ""
    idx = entry["img"].get(path)
    if idx is None:
        idx = len(entry["img_paths"])
        entry["img"][path] = idx
        entry["img_paths"].append(path)
    return f"/bank-image?q={entry['bid']}&n={idx}"


def bank_entry(bid: int, bc: sqlite3.Connection, bank_path: Path, data_root: Path) -> dict | None:
    """Fetch + parse one bank question's answer blocks (cached per bid)."""
    if bid in _BANK_CACHE:
        return _BANK_CACHE[bid]
    row = bc.execute(
        "SELECT question_text, answer_text FROM questions WHERE id=?", (bid,)).fetchone()
    if row is None:
        _BANK_CACHE[bid] = None
        return None
    meta = published_math_metadata(
        bid, data_root=data_root_for_database(bank_path),
        question_text=row["question_text"] or "", answer_text=row["answer_text"] or "")
    rich = meta.rich_content or {}
    qb = [dict(b) for b in (rich.get("question_blocks") or [])]
    ab = strip_answer_question_echo(
        qb, [dict(b) for b in (rich.get("answer_blocks") or [])], data_root=data_root)
    # Bank echo stripping is incomplete for some questions: drop every block
    # before the first block opening with a section marker, when one exists.
    first = next((i for i, b in enumerate(ab)
                  if SECTION_MARK.match(str(b.get("text") or ""))), None)
    if first:
        ab = ab[first:]
    entry = {"bid": bid, "qb": qb, "pre": [], "分析": [], "解答": [], "点评": [],
             "img": {}, "img_paths": [], "data_root": data_root,
             "path": "rich", "answer_text": row["answer_text"] or ""}
    cur = None
    for block in ab:
        text = str(block.get("text") or "")
        m = SECTION_MARK.match(text)
        if m:
            tag = m.group(1)
            cur = "分析" if tag == "分析" else \
                "解答" if tag in ("解答", "详解", "解析", "答案") else "点评"
            nb = dict(block)
            nb["text"] = text[m.end():]
            if cur == "解答":
                nb["text"] = re.sub(r"^解[：:]", "", str(nb["text"])).lstrip()
            entry[cur].append(nb)
        elif cur is not None:
            entry[cur].append(block)
        else:
            entry["pre"].append(block)
    _finalize_sections(entry)
    if not _rich_path_ok(entry):
        # Rich sidecar missing/degraded vs answer_text (e.g. s8 Q18 has only
        # analysis blocks, s5 Q14 loses formulas): rebuild from answer_text.
        entry["pre"], entry["分析"], entry["解答"], entry["点评"] = \
            _text_sections(entry, entry["answer_text"])
        _finalize_sections(entry)
        entry["path"] = "text"
    _BANK_CACHE[bid] = entry
    return entry


def _finalize_sections(entry: dict) -> None:
    """No-marker -> all 解答; trailing 考查 notes -> 点评 (both paths)."""
    if not entry["分析"] and not entry["解答"] and not entry["点评"] and entry["pre"]:
        entry["解答"], entry["pre"] = entry["pre"], []
        if entry["解答"]:
            first = dict(entry["解答"][0])
            first["text"] = re.sub(r"^解[：:]", "", str(first["text"])).lstrip()
            entry["解答"][0] = first
    keep, moved = [], []
    for b in entry["解答"]:
        t = re.sub(r"<[^>]+>", "", str(b.get("text") or "")).strip()
        t = re.sub(r"^(?:【[^】]*】\s*)?(?:（\d+）\s*[①-⑳]?\s*)?(?:解[：:]\s*)?", "", t)
        if re.match(r"^(?:本题|此题)(?:主要)?考查", t):
            moved.append(b)
        else:
            keep.append(b)
    if moved:
        entry["解答"] = keep
        entry["点评"] = moved + entry["点评"]


_MATH_HINT = re.compile(r"[√^=＝]")


def _plain_len(blocks: list[dict]) -> int:
    n = 0
    for b in blocks:
        t = re.sub(r"\[\[IMAGE:[^\]]*\]\]", "", str(b.get("text") or ""))
        t = re.sub(r"<[^>]+>", "", t)
        n += len(re.sub(r"\s+", "", t))
    return n


def _answer_text_len(text: str) -> int:
    t = re.sub(r"\[\[IMAGE:[^\]]*\]\]", "", str(text or ""))
    t = re.sub(r"<[^>]+>", "", t)
    t = re.sub(r"【[^】]*】", "", t)
    return len(re.sub(r"\s+", "", t))


def _rich_path_ok(entry: dict) -> bool:
    """Rich path only when it covers >=60% of answer_text and every block
    containing linear math renders at least one data-latex span."""
    blocks = entry["分析"] + entry["解答"] + entry["点评"]
    alen = _answer_text_len(entry.get("answer_text") or "")
    if alen and _plain_len(blocks) < 0.6 * alen:
        return False
    for b in blocks:
        t = str(b.get("text") or "")
        if _MATH_HINT.search(t) and re.search(r"[0-9A-Za-z]", t) \
                and "data-latex" not in block_html(entry, b):
            return False
    return True


_SUPSUB = re.compile(r"<su([bp])>(.*?)</su\1>", re.IGNORECASE | re.DOTALL)
_SMALLQ = re.compile(r"^【小题\s*[（(]?\s*([0-9０-９]+)\s*[）)]?\s*】")
_SMALLQ_MID = re.compile(r"【小题\s*[（(]?\s*[0-9０-９]+\s*[）)]?\s*】")
_QNUM = re.compile(
    r"^\s*(?:\d{1,3}\s*[.．、。]|[（(]\d{1,3}[）)]|第\s*\d{1,3}\s*题)\s*(?=【|解|答)")
_ANSWER_LEAD = re.compile(r"^(（\d+）\s*[①-⑳]?\s*)?解[：:]\s*")
_FW_DIGITS = str.maketrans("０１２３４５６７８９", "0123456789")


def _smallq_digits(m: re.Match) -> str:
    return m.group(1).translate(_FW_DIGITS)


def _supsub_repl(m: re.Match) -> str:
    inner = re.sub(r"<[^>]+>", "", html.unescape(m.group(2))).strip()
    return ("^(" if m.group(1).lower() == "p" else "_(") + inner + ")"


_QM_SPAN = re.compile(r'<span class="qm"[\s\S]*?</span>')
# Script notation left in plain text: the report tokenizer only wraps runs
# containing an operator, so a lone "y_(1)" would otherwise stay raw.
_LEFT_SCRIPT = re.compile(
    r"[A-Za-z0-9][A-Za-z0-9.]*(?:_\([^()]*\)|_[A-Za-z0-9]|"
    r"\^\([^()]*\)|\^[A-Za-z0-9])")


def wrap_left_scripts(fragment: str) -> str:
    """Wrap leftover x_(..)/x^(..)/x_n/x^n runs outside .qm spans."""
    parts = _QM_SPAN.split(fragment)
    spans = _QM_SPAN.findall(fragment)
    out = []
    for i, seg in enumerate(parts):
        out.append(_LEFT_SCRIPT.sub(
            lambda m: '<span class="qm" data-latex="'
                      + html.escape(m.group(0), quote=True) + '">'
                      + m.group(0) + "</span>", seg))
        if i < len(spans):
            out.append(spans[i])
    return "".join(out)


def inline_math_html(text: str, entry: dict | None = None) -> str:
    """Plain text -> HTML with .qm math spans (unescape, <sup>/<sub> ->
    ^()/ _(), merge adjacent scripts, [[IMAGE:]] -> registered <img>)."""
    s = html.unescape(str(text or ""))
    # ⋅ (U+22C5) is absent from the report tokenizer's math set and would split
    # one formula into two spans; · (U+00B7) is supported end to end.
    s = s.replace("⋅", "·").replace("﹣", "−")
    s = _SUPSUB.sub(_supsub_repl, s)
    prev = None
    while prev != s:
        prev = s
        s = re.sub(r"_\(([^()]*)\)_\(([^()]*)\)", r"_(\1\2)", s)
        s = re.sub(r"\^\(([^()]*)\)\^\(([^()]*)\)", r"^(\1\2)", s)
    out, pos = [], 0
    for m in IMAGE_MARK.finditer(s):
        out.append(_report_inline_math(s[pos:m.start()]))
        url = _register_image(entry, m.group(1)) if entry is not None else ""
        if url:
            out.append(f'<img class="qimg qimg--block" src="{url}" alt="图">')
        pos = m.end()
    out.append(_report_inline_math(s[pos:]))
    return wrap_left_scripts("".join(out))


def _text_sections(entry: dict, answer_text: str):
    """answer_text -> section block lists (one block per line).

    【小题N】 becomes （N） for _layout slicing — at line start, right after a
    section marker, or mid-line (the tail is re-queued as its own line). A bare
    part marker rides forward to the next content line.
    """
    sections = {"pre": [], "分析": [], "解答": [], "点评": []}
    cur = None
    pending = ""
    first = True
    lines = deque(str(answer_text or "").splitlines())
    while lines:
        line = html.unescape(str(lines.popleft())).strip()
        if not line:
            continue
        if first:
            # answer_text may open with the question number ("18.【答案】…").
            line = _QNUM.sub("", line, count=1).strip()
            first = False
            if not line:
                continue
        pm = _SMALLQ.match(line)
        if pm:
            pending = f"（{_smallq_digits(pm)}）"
            line = line[pm.end():].strip()
            if not line:
                continue
        # A 【小题N】 marker mid-line splits the line: head stays, tail re-queues.
        while True:
            mm = _SMALLQ_MID.search(line)
            if not mm:
                break
            lines.appendleft(line[mm.start():])
            line = line[:mm.start()].rstrip("，,；;：:。 ")
            if not line:
                break
        if not line:
            continue
        m = SECTION_MARK.match(line)
        if m:
            tag = m.group(1)
            cur = "分析" if tag == "分析" else \
                "解答" if tag in ("解答", "详解", "解析", "答案") else "点评"
            rest = line[m.end():].strip()
            if cur == "解答":
                rest = re.sub(r"^解[：:]", "", rest).lstrip()
            line = pending + rest
            pending = ""
        else:
            line = pending + line
            pending = ""
        line = _ANSWER_LEAD.sub(lambda mm: mm.group(1) or "", line)
        # A bare part marker rides forward to the next content line so the
        # label heads the text (same look as the rich path's （N） prefix).
        if re.fullmatch(r"[（(]\d+[）)]", line.strip()):
            pending = line.strip()
            continue
        if not line.strip():
            continue
        block = {"text": line, "xml": "",
                 "_html": inline_math_html(line, entry)}
        (sections[cur] if cur is not None else sections["pre"]).append(block)
    return sections["pre"], sections["分析"], sections["解答"], sections["点评"]


def norm_label(label: str) -> str:
    label = re.sub(r"\s+", "", str(label or ""))
    if re.fullmatch(r"\d+", label):
        label = f"（{label}）"
    return label


def part_slice(entry: dict, section: str, labels: dict[str, str], part_id: str):
    """Return this part's blocks for one section, or None when slicing fails.

    labels: {part_id: printed label} for every part of the bank question.
    Single-part questions return the whole section unchanged.
    """
    blocks = entry.get(section) or []
    if not blocks or not labels:
        return list(blocks)
    if len(labels) <= 1:
        return list(blocks)
    if part_id not in labels:
        return None
    for variant in (labels, {k: norm_label(v) for k, v in labels.items()}):
        try:
            layout = _layout(blocks, variant)
        except Exception:
            layout = None
        if layout is None:
            continue
        groups, _paths = layout
        return [dict(b, _units=True) for b in _keep(layout, {part_id})]
    return None


def _block_image_urls(entry: dict, block: dict) -> list[str]:
    urls = []
    rels = block.get("image_relationships") or {}
    for path in rels.values():
        url = _register_image(entry, path)
        if url:
            urls.append(url)
    for path in IMAGE_MARK.findall(str(block.get("text") or "")):
        url = _register_image(entry, path)
        if url and url not in urls:
            urls.append(url)
    return urls


def _inner_html(entry: dict, block: dict) -> str:
    """Inner HTML of one block (no .pb wrapper); cached on the block dict."""
    if "_inner" in block:
        return block["_inner"]
    if block.get("_html") is not None:  # pseudo block from split_br_blocks
        block["_inner"] = str(block["_html"])
        return block["_inner"]
    xml = str(block.get("xml") or "")
    text = str(block.get("text") or "")
    rels = block.get("image_relationships") or {}
    rel_urls = {}
    for rel_id, path in rels.items():
        url = _register_image(entry, path)
        if url:
            rel_urls[str(rel_id)] = url
    # _units blocks carry flattened text next to formula-preserving XML;
    # skip the text/xml drift check for them so the XML renders.
    expected = "" if block.get("_units") else text
    html = block_preview_html(xml, rel_urls, expected_text=expected) if xml.strip() else None
    if html is not None:
        # Section markers survive inside the Word XML; strip them from the
        # rendered HTML (they are labels, not teaching text).
        html = re.sub(r"【(?:分析|解答|详解|解析|答案|点评|点睛)】", "", html)
        html = re.sub(r"(^|>)\s*解[：:]", r"\1", html, count=1)
    if html is None:
        html = wrap_left_scripts(_report_inline_math(
            IMAGE_MARK.sub("", text).strip().replace("⋅", "·").replace("﹣", "−")))
        # Fallback path: emit every image explicitly (rels + markers, deduped).
        seen = set()
        extra = ""
        for url in _block_image_urls(entry, block):
            if url in seen:
                continue
            seen.add(url)
            extra += f'<img class="qimg qimg--block" src="{url}" alt="图">'
        block["_inner"] = f"{html}{extra}"
        return block["_inner"]
    # preview_html emits rel images from the Word drawing; [[IMAGE:]] markers
    # whose path is not a relationship still need a manual <img>.
    rel_paths = {str(p).strip() for p in rels.values()}
    extra = ""
    for path in IMAGE_MARK.findall(text):
        if str(path).strip() in rel_paths:
            continue
        url = _register_image(entry, path)
        if url:
            extra += f'<img class="qimg qimg--block" src="{url}" alt="图">'
    block["_inner"] = html + extra
    return block["_inner"]


def block_html(entry: dict, block: dict) -> str:
    """One answer block -> controlled HTML (.qm spans the player renders)."""
    if "_rendered" in block:
        return block["_rendered"]
    inner = _inner_html(entry, block)
    out = f'<div class="pb">{inner}</div>' if inner.strip() else ""
    block["_rendered"] = out
    return out


def match_text(entry: dict, block: dict) -> str:
    """Tag-stripped rendered HTML used for step/block alignment matching."""
    if "_match" not in block:
        block["_match"] = re.sub(r"<[^>]+>", "", block_html(entry, block))
    return block["_match"]


def split_br_blocks(entry: dict, blocks: list[dict]) -> list[dict]:
    """s8 format: a single 解答 block whose HTML is <br>-separated lines.

    Split the rendered inner HTML at <br> into pseudo-blocks so step alignment
    can match each line separately.
    """
    if len(blocks) != 1:
        return blocks
    inner = _inner_html(entry, blocks[0])
    if "<br" not in inner.lower():
        return blocks
    parts = re.split(r"<br\s*/?>", inner, flags=re.IGNORECASE)
    if len(parts) < 2:
        return blocks
    out = []
    for frag in parts:
        frag = frag.strip()
        text = re.sub(r"<[^>]+>", "", frag).strip()
        if not text and "<img" not in frag.lower():
            continue
        out.append({"text": text, "_html": frag, "pseudo": True})
    return out or blocks


def section_html(entry: dict, blocks: list[dict]) -> str:
    return "".join(block_html(entry, b) for b in blocks)


def image_bytes(bid: int, n: int) -> tuple[bytes, str] | None:
    entry = _BANK_CACHE.get(bid)
    if not entry or not (0 <= n < len(entry["img_paths"])):
        return None
    path = Path(entry["img_paths"][n])
    if not path.is_absolute() and entry.get("data_root"):
        path = Path(entry["data_root"]) / path
    if not path.is_file():
        return None
    suffix = path.suffix.lower()
    mime = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
            ".gif": "image/gif", ".webp": "image/webp", ".bmp": "image/bmp"}.get(suffix)
    if mime is None:
        return None
    return path.read_bytes(), mime


def reset_cache() -> None:
    _BANK_CACHE.clear()
