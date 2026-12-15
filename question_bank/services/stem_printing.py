"""Remove printing from the stem only, after question/answer boundaries are known."""

from __future__ import annotations

import re

from docx.oxml import parse_xml
from docx.oxml.ns import qn


# A paper occurrence can have a different number from its canonical question.
# A decimal, a list of numbers and a reference to another question are content.
_NUMBER = re.compile(
    r"(?:\d{1,3}[ \t]*[.．、。](?!\d)|第[ \t]*\d{1,3}[ \t]*[题題](?:[.．、:：]|(?=\s|[（(]))"
    r"|[Qq]\d{1,3}[:：.．、)])\s*"
)
_SCORE = re.compile(
    r"[（(][^\S\r\n]*(?P<kind>本小?题(?:满分|共)?|满分|每小?[题问]|共)?[^\S\r\n]*"
    r"(?P<points>\d+(?:[.．]\d+)?)[^\S\r\n]*分"
    r"(?:[^\S\r\n]*[，,][^\S\r\n]*(?:共|总分)[^\S\r\n]*(?P<total>\d+(?:[.．]\d+)?)[^\S\r\n]*分)?"
    r"[^\S\r\n]*[）)]"
)
_HEAD = re.compile(r"\s*(?:计算(?:下列各[题式])?|化简(?:下列各式)?|解(?:下列)?(?:方程|不等式)(?:组)?)[：:]?[ \t　]*")
_PART = r"[（(][ \t　]*(\d{1,2})[ \t　]*[）)]"
_PART_START = re.compile(r"(?:^|(?<=[\s；;。:：]))" + _PART)
_PART_LABEL = re.compile(_PART)
_PART_BODY = re.compile(r"[ \t　]*[\u3400-\u9fff\ufffcA-Za-z\d]")
_SPACE = re.compile(r"\s*")
_TOKENS = re.compile(
    r"<span\b[^>]*\bdata-latex=[^>]*>(?P<formula>.*?)</span>"
    r"|(?P<style></?(?:span|b|strong|i|em|u)\b[^>]*>)"
    r"|(?P<break></?(?:p|div|br)\b[^>]*>)"
    r"|(?P<image>\[\[IMAGE:[^\]]+\]\]|<img\b[^>]*>)"
    r"|<(?P<opaque>table|sup|sub)\b[^>]*>.*?</(?P=opaque)>"
    r"|\$\$.*?\$\$|\$[^$\n]+\$|\\\(.*?\\\)|\\\[.*?\\\]", re.I | re.S,
)


def _math_placeholder(value: str) -> str:
    # Some equations include their own label. Expose it for comparison
    # with a preceding standalone label, without editing the equation.
    value = value.lstrip()
    label = _PART_LABEL.match(value)
    if label and not value[label.end():].lstrip().startswith(("+", "×", "÷", "/", "^", "=")):
        return label[0] + "\ufffc"
    return "\ufffc"


def _visible(text: str) -> tuple[str, list[int]]:
    """Map printed characters back to runs without editing styling, media or math."""
    pieces, offsets = [], []
    cursor = 0
    for token in _TOKENS.finditer(text):
        pieces.append(text[cursor:token.start()])
        offsets.extend(range(cursor, token.start()))
        if token.lastgroup not in ("style", "image"):
            if token.lastgroup == "break":
                placeholder = "\n"
            elif token.lastgroup == "opaque":
                placeholder = "\ufffc"
            else:
                formula = token["formula"] if token.lastgroup == "formula" else token[0]
                placeholder = _math_placeholder(formula.lstrip("$").removeprefix(r"\(").removeprefix(r"\["))
            pieces.append(placeholder)
            offsets.extend([-1] * len(placeholder))
        cursor = token.end()
    pieces.append(text[cursor:])
    offsets.extend(range(cursor, len(text)))
    return "".join(pieces), offsets


def _prefix(text: str) -> tuple[int, float | None]:
    start = pos = _SPACE.match(text).end()
    points = None
    numbered = False
    while True:
        if not numbered and (number := _NUMBER.match(text, pos)):
            numbered = True
            pos = number.end()
        elif score := _SCORE.match(text, pos):
            value = score["total"] or (score["points"] if not (score["kind"] or "").startswith("每") else None)
            if value and points is None:
                points = float(value.replace("．", "."))
            pos = _SPACE.match(text, score.end()).end()
        else:
            return (pos if pos > start else 0), points


def printed_stem_points(text: str) -> float | None:
    """The whole-question value only. Never promote a part's points to the total."""
    visible, _ = _visible(text)
    pos, points = _prefix(visible)
    if points is None and (head := _HEAD.match(visible, pos)) and (score := _SCORE.match(visible, head.end())):
        _, points = _prefix(visible[score.start():])
    return points


def _removed(text: str) -> set[int]:
    visible, offsets = _visible(text)
    pos, _ = _prefix(visible)
    removed = set(offsets[:pos])
    body = visible[pos:]
    if head := _HEAD.match(body):
        if score := _SCORE.match(body, head.end()):
            removed.update(offsets[pos + score.start():pos + score.end()])

    for match in _PART_START.finditer(body):
        # A merged question can have its own paragraph label immediately
        # before the identical printed label. Keep the one beside the formula.
        score = _SCORE.match(body, _SPACE.match(body, match.end()).end())
        after = _SPACE.match(body, (score or match).end()).end()
        repeat = _PART_LABEL.match(body, after)
        if repeat and repeat[1] == match[1]:
            second_score = _SCORE.match(body, _SPACE.match(body, repeat.end()).end())
            if score or second_score or "\n" in body[match.end():after] or _PART_BODY.match(body, repeat.end()):
                removed.update(offsets[pos + match.start():pos + after])
                score = second_score
        if score:
            removed.update(offsets[pos + score.start():pos + score.end()])
    removed.discard(-1)
    return removed


def clean_stem_text(text: str) -> str:
    removed = _removed(text)
    return _without(text, removed).strip() if removed else text


def prepare_stem_for_import(text: str, blocks: list[dict] | None = None) -> tuple[str, dict]:
    """Keep original analysis material separate from the reusable bank stem."""
    stem = clean_stem_text(text)
    source = {"source_question_text": text} if stem != text else {}
    points = printed_stem_points(text)
    if points is None and blocks:
        points = printed_stem_points("\n".join(str(b.get("text") or "") for b in blocks))
    if points is not None:
        source["source_points"] = points
    return stem, source


def _word_runs(node):
    """Word may split one label across styled runs. Treat actual formulas as objects."""
    if node.tag == qn("w:t"):
        yield node, node.text or ""
    elif node.tag in (qn("m:oMath"), qn("m:oMathPara")):
        runs = list(node.iter(qn("m:t")))
        literal = "".join(run.text or "" for run in runs)
        if re.fullmatch(r"[\d()（）.．\s]+", literal) and not any(
            el.tag in {qn("m:f"), qn("m:rad"), qn("m:d"), qn("m:sSup"), qn("m:sSub")}
            for el in node.iter()
        ):
            for run in runs:
                yield run, run.text or ""
        else:
            yield None, _math_placeholder(literal)
    elif node.tag in (qn("w:br"), qn("w:cr"), qn("w:tab")):
        yield node, "\t" if node.tag == qn("w:tab") else "\n"
    elif node.tag in (qn("w:drawing"), qn("w:pict"), qn("w:object")):
        return
    else:
        for child in node:
            yield from _word_runs(child)


def _block_edits(values: list[str]) -> list[set[int]]:
    removed = _removed("\n".join(values))
    offset = 0
    edits = []
    for value in values:
        edits.append({i for i in range(len(value)) if offset + i in removed} if removed else set())
        offset += len(value) + 1
    return edits


def _without(value: str, removed: set[int]) -> str:
    return "".join(c for i, c in enumerate(value) if i not in removed)


def clean_stem_blocks(blocks: list[dict]) -> list[dict]:
    """Clean copies before generating HTML, inline segments or a new document."""
    if not blocks:
        return []
    texts = [str(b.get("text") or "") for b in blocks]
    edits = _block_edits(texts)
    html_edits = _block_edits([b.get("html") or text for b, text in zip(blocks, texts)]) if any(
        b.get("html") for b in blocks
    ) else None

    # Compute XML offsets separately. The text transcription can spell a
    # formula differently or contain a label absent from the Word paragraph.
    roots, runs, word_texts = {}, {}, list(texts)
    for i, block in enumerate(blocks):
        xml = str(block.get("xml") or "")
        if not xml.strip():
            continue
        root = parse_xml(xml.encode("utf-8"))
        if root.tag == qn("w:tbl"):
            word_texts[i] = "\ufffc"
            edits[i].clear()
            continue
        roots[i] = root
        runs[i] = list(_word_runs(root))
        word_texts[i] = "".join(value for _, value in runs[i])
    word_edits = _block_edits(word_texts) if roots else edits
    result = []
    for i, source in enumerate(blocks):
        block = dict(source)
        if edits[i]:
            block["text"] = _without(texts[i], edits[i])
        if html_edits and block.get("html") and html_edits[i]:
            block["html"] = _without(block["html"], html_edits[i])
        if i in roots and word_edits[i]:
            offset = 0
            for node, value in runs[i]:
                if node is not None:
                    kept = "".join(c for j, c in enumerate(value, offset) if j not in word_edits[i])
                    if kept != value:
                        if node.tag in (qn("w:t"), qn("m:t")):
                            node.text = kept
                        else:
                            node.getparent().remove(node)
                offset += len(value)
            block["xml"] = roots[i].xml
        if (edits[i] or word_edits[i]) and not str(block.get("text") or "").strip():
            has_media = block.get("image_relationships") or block.get("_asset_paths")
            if not has_media and (i not in roots or not roots[i].xpath(
                ".//w:t[normalize-space()] | .//m:t[normalize-space()] | .//w:drawing | .//w:pict | .//w:object"
            )):
                continue
        result.append(block)
    return result
