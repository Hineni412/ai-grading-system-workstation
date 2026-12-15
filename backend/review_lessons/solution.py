"""Bank-authored solution content for lesson decks (read-only).

Parses question-bank answer blocks (rich sidecar or ``answer_text`` fallback),
slices them to exam sub-questions, aligns solution blocks to deck steps and
renders controlled HTML. Bank images are emitted as
``<img class="lp-asset" data-lesson-asset="bank:{bid}:{n}">`` and their bytes
are returned as data URIs under the same key so the deck can embed them in
each card's content file. No writes, no model calls.
"""
from __future__ import annotations

import base64
import html
import re
from collections import deque
from pathlib import Path

from backend.file_access import ControlledFileForbidden, resolve_controlled_path
from backend.reporting.analysis_report_exporter import _report_inline_math
from backend.students.wrong_question_parts import _keep, _layout
from question_bank.document_pipeline.legacy_exports import (
    data_root_for_database, published_math_metadata)
from question_bank.services.calculation_layout import reflow_calculation_markup
from question_bank.services.preview_html import block_preview_html
from question_bank.services.rich_content_service import load_question_rich_content, strip_answer_question_echo
from question_bank.services.stem_printing import clean_stem_blocks

SECTION_MARK = re.compile(r"^\s*【(分析|解答|详解|解析|答案|点评|点睛)】")
IMAGE_MARK = re.compile(r"\[\[IMAGE:([^\]]+)\]\]", re.IGNORECASE | re.DOTALL)
ASSET_KEY = re.compile(r'data-lesson-asset="([^"]+)"')

_MIMES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
          ".gif": "image/gif", ".webp": "image/webp", ".bmp": "image/bmp"}


def _image_data_uri(entry: dict, path: str) -> str:
    try:
        root = entry.get("data_root")
        p = resolve_controlled_path(path, root=root, data_root=root) if root is not None else Path(path)
        if not p.is_file():
            return ""
        mime = _MIMES.get(p.suffix.lower())
        if mime is None:
            return ""
        return "data:" + mime + ";base64," + \
            base64.b64encode(p.read_bytes()).decode("ascii")
    except (ControlledFileForbidden, OSError):
        return ""


def _register_image(entry: dict, path: str) -> str:
    """Register one bank image; return its ``bank:{bid}:{n}`` asset key."""
    path = str(path or "").strip()
    if not path:
        return ""
    key = entry["img"].get(path)
    if key is None:
        key = f"{entry.get('asset_prefix', 'bank')}:{entry['bid']}:{len(entry['img_paths'])}"
        entry["img"][path] = key
        entry["img_paths"].append(path)
        entry["assets"][key] = _image_data_uri(entry, path)
    return key


def stem_preview(bid, bank_path, data_root, *, bank_entry=None):
    """Use the question bank's Word preview markup and freeze its images."""
    if bank_entry is not None:
        blocks = bank_entry["qb"]
    else:
        root = data_root_for_database(bank_path) / "question_bank" / "rich_content"
        rich = load_question_rich_content(bid, root=root) or {}
        blocks = rich.get("question_blocks") or []
    entry = {"bid": bid, "data_root": data_root, "asset_prefix": "bank-stem", "is_stem": True,
             "img": {}, "img_paths": [], "assets": {}}
    markup = section_html(entry, clean_stem_blocks(blocks))
    keys = set(ASSET_KEY.findall(markup))
    assets = {key: entry["assets"][key] for key in keys if entry["assets"].get(key)}
    # A draft may still have the frozen exam images when a bank asset is missing.
    if keys != assets.keys():
        return {"stem_html": "", "assets": {}}
    return {"stem_html": markup if keys else reflow_calculation_markup(markup), "assets": assets}


def bank_entry(bid: int, row: dict, bank_path: Path, data_root: Path,
               cache: dict | None = None) -> dict | None:
    """Parse one bank question's answer blocks.

    ``cache`` is a plain per-build dict (bid -> entry) created by the
    caller; entries hold their image data URIs in ``entry["assets"]``.
    ``row`` carries ``question_text`` / ``answer_text`` from the questions
    table (fetched in one IN (...) query by the caller).
    """
    cache = cache if cache is not None else {}
    if bid in cache:
        return cache[bid]
    row = row or {}
    meta = published_math_metadata(
        bid, data_root=data_root_for_database(Path(bank_path)),
        question_text=str(row.get("question_text") or ""),
        answer_text=str(row.get("answer_text") or ""))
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
             "img": {}, "img_paths": [], "assets": {},
             "data_root": data_root, "path": "rich",
             "answer_text": str(row.get("answer_text") or "")}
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
        # Rich sidecar missing/degraded vs answer_text: rebuild from lines.
        entry["pre"], entry["分析"], entry["解答"], entry["点评"] = \
            _text_sections(entry, entry["answer_text"])
        _finalize_sections(entry)
        entry["path"] = "text"
    cache[bid] = entry
    return entry


def _finalize_sections(entry: dict) -> None:
    """No-marker -> all 解答; 考查 notes -> 点评 (both paths)."""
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
    ^()/ _(), merge adjacent scripts, [[IMAGE:]] -> asset <img>)."""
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
        if entry is not None:
            key = _register_image(entry, m.group(1))
            if key:
                out.append(f'<img class="lp-asset" data-lesson-asset="{key}" alt="图">')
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


def part_slice(entry: dict, section: str, labels: dict, part_id):
    """This part's blocks for one section, or None when slicing fails.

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
    keys = []
    rels = block.get("image_relationships") or {}
    for path in rels.values():
        key = _register_image(entry, path)
        if key and key not in keys:
            keys.append(key)
    for path in IMAGE_MARK.findall(str(block.get("text") or "")):
        key = _register_image(entry, path)
        if key and key not in keys:
            keys.append(key)
    return keys


def _img_tag(key: str) -> str:
    return f'<img class="lp-asset" data-lesson-asset="{key}" alt="图">'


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
        key = _register_image(entry, path)
        if key:
            rel_urls[str(rel_id)] = "asset:" + key
    # _units blocks carry flattened text next to formula-preserving XML;
    # skip the text/xml drift check for them so the XML renders.
    expected = "" if block.get("_units") else text
    html_out = block_preview_html(xml, rel_urls, expected_text=expected) if xml.strip() else None
    if html_out is not None:
        # Section markers survive inside the Word XML; strip them from the
        # rendered HTML (they are labels, not teaching text).
        if not entry.get("is_stem"):
            html_out = re.sub(r"【(?:分析|解答|详解|解析|答案|点评|点睛)】", "", html_out)
            html_out = re.sub(r"(^|>)\s*解[：:]", r"\1", html_out, count=1)
        # preview emits <img src="asset:bank:..">; swap src for the asset key.
        html_out = re.sub(r'src="asset:((?:bank|bank-stem):[^"]+)"',
                          r'data-lesson-asset="\1"', html_out)
    if html_out is None:
        html_out = wrap_left_scripts(_report_inline_math(
            IMAGE_MARK.sub("", text).strip().replace("⋅", "·").replace("﹣", "−")))
        # Fallback path: emit every image explicitly (rels + markers, deduped).
        seen = set()
        extra = ""
        for key in _block_image_urls(entry, block):
            if key in seen:
                continue
            seen.add(key)
            extra += _img_tag(key)
        block["_inner"] = f"{html_out}{extra}"
        return block["_inner"]
    # preview_html emits rel images from the Word drawing; [[IMAGE:]] markers
    # whose path is not a relationship still need a manual <img>.
    rel_paths = {str(p).strip() for p in rels.values()}
    extra = ""
    for path in IMAGE_MARK.findall(text):
        if str(path).strip() in rel_paths:
            continue
        key = _register_image(entry, path)
        if key:
            extra += _img_tag(key)
    block["_inner"] = html_out + extra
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
    """A single 解答 block whose HTML is <br>-separated lines -> pseudo-blocks."""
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


def _norm_anchor(html_frag: str) -> str:
    text = re.sub(r"<[^>]+>", "", str(html_frag or ""))
    text = re.sub(r"\[\[IMAGE:[^\]]*\]\]", "", text)
    text = re.sub(r"\s+", "", text)
    for a, b in (("＝", "="), ("﹣", "-"), ("−", "-"), ("－", "-"),
                 ("（", "("), ("）", ")"), ("，", ","), ("；", ";"), ("：", ":"),
                 ("＋", "+"), ("×", "*"), ("·", "*"), ("⋅", "*"),
                 ("¹", "1"), ("²", "2"), ("³", "3"), ("⁴", "4")):
        text = text.replace(a, b)
    # ^/_ wrappers come from sup/sub conversion in rendered fallback text;
    # strip them so they carry no matching signal either.
    text = text.replace("_", "").replace("^", "")
    # Parentheses carry no matching signal (bank linearizes (AD+6)2 and 9(dm)
    # differently from deck anchors); drop them on both sides.
    return text.replace("(", "").replace(")", "")


def align_groups(steps: list[dict], blocks: list[dict],
                 text_of) -> tuple[list[dict] | None, list[bool]]:
    """Group deck steps with answer-block ranges via normalized anchor match.

    A matched step closes a group = pending unmatched steps + itself, covering
    blocks from the cursor through its match. Leftover pending steps join the
    final group. Returns (groups, matched-flags); groups is None when no step
    matched at all. Group dicts carry step indices and block index ranges.
    """
    norms = [_norm_anchor(text_of(b)) for b in blocks]
    groups: list[dict] = []
    pending: list[int] = []
    matched = [False] * len(steps)
    cursor = 0
    for si, step in enumerate(steps):
        anchors = [a for a in (_norm_anchor(r) for r in step.get("results_html") or ()) if a]
        found = -1
        if anchors:
            for bi in range(cursor, len(blocks)):
                if any(a in norms[bi] for a in anchors):
                    found = bi
                    break
        if found < 0:
            pending.append(si)
            continue
        matched[si] = True
        groups.append({"steps": pending + [si],
                       "blocks": list(range(cursor, found + 1))})
        pending, cursor = [], found + 1
    if pending:
        if cursor < len(blocks):
            groups.append({"steps": pending,
                           "blocks": list(range(cursor, len(blocks)))})
        elif groups:
            groups[-1]["steps"] += pending
    return (groups if any(matched) else None), matched


_HTML_LIMIT = 20000


def _split_html(html_all: str, n: int) -> list[str]:
    if n <= 1:
        return [html_all]
    target = max(1000, len(html_all) // n)
    parts = re.split(r"(?<=</div>)", html_all)
    chunks, cur = [], ""
    for p in parts:
        if cur and len(cur) + len(p) > target and len(chunks) < n - 1:
            chunks.append(cur)
            cur = p
        else:
            cur += p
    chunks.append(cur)
    while len(chunks) < n:
        chunks.append("")
    if len(chunks) > n:
        chunks = chunks[:n - 1] + ["".join(chunks[n - 1:])]
    return chunks[:n]


def _assign_html(group_steps: list[dict], html_all: str, *, title: str) -> None:
    """Explanation html on the group's last step; oversized html is split
    across the group's steps so no plan field nears the 24000-char limit."""
    for s in group_steps:
        s["task_html"] = ""
        s["results_html"] = []
        s["title"] = ""
    if len(html_all) <= _HTML_LIMIT:
        group_steps[-1]["task_html"] = html_all
        group_steps[-1]["title"] = title
        return
    for s, chunk in zip(group_steps, _split_html(html_all, len(group_steps))):
        s["task_html"] = chunk
    group_steps[-1]["title"] = title


def apply_item(item: dict, *, is_obj: bool, entry: dict | None,
               labels: dict | None, ep, item_count: int, tier: str) -> dict:
    """Write bank explanation into the item's steps (prototype _item_bank +
    stage-plan field mapping). Mutates steps; returns a status dict."""
    if entry is None:
        return {"status": "no_entry"}
    steps = [s for p in item["parts"] for s in p["steps"]]
    if not steps:
        return {"status": "empty", "entry": entry}
    labels = labels or {}
    single = item_count == 1
    multi = (not single) and (len(labels) > 1 or not labels)
    target = ep if ep in labels else \
        (next(iter(labels)) if len(labels) == 1 else None)

    def pick(section: str):
        if single or not labels:
            return list(entry.get(section) or [])
        return part_slice(entry, section, labels, target)

    if is_obj:
        fenxi, jieda = pick("分析"), pick("解答")
        if multi and (fenxi is None or jieda is None):
            return {"status": "sliced_failed", "entry": entry}
        fenxi, jieda = fenxi or [], jieda or []
        if not jieda:
            return {"status": "empty", "entry": entry}
        steps[-1]["hint_html"] = section_html(entry, fenxi) if fenxi else ""
        _assign_html(steps, section_html(entry, jieda), title="")
        return {"status": "ok", "entry": entry}

    jieda = pick("解答")
    if multi and jieda is None:
        return {"status": "sliced_failed", "entry": entry}
    jieda = split_br_blocks(entry, jieda or [])
    if not jieda:
        return {"status": "empty", "entry": entry}
    if tier == "精讲":
        groups, _matched = align_groups(
            steps, jieda, lambda b: match_text(entry, b))
        if groups:
            for g in groups:
                names = []
                for si in g["steps"]:
                    for t in steps[si].get("keys") or ():
                        nm = str(t.get("name") or "")
                        if nm and nm not in names:
                            names.append(nm)
                title = ("关键步骤：" + "、".join(names)) if names \
                    else f"第 {g['steps'][0] + 1} 步"
                gst = [steps[si] for si in g["steps"]]
                _assign_html(gst, section_html(
                    entry, [jieda[i] for i in g["blocks"]]), title=title)
            return {"status": "ok", "entry": entry}
        # No anchor matched: whole-part 解答 on the last step.
    _assign_html(steps, section_html(entry, jieda), title="本问解答")
    return {"status": "ok", "entry": entry}

