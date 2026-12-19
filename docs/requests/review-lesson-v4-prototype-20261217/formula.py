"""Complete bare formula fragments before using the report's existing math pipeline."""

import html
import re

from backend.review_lessons import solution

_AUTHORED = re.compile(r"(\$\$.*?\$\$|(?<!\\)\$[^$]+?\$|\\\(.*?\\\)|\\\[.*?\\\])", re.DOTALL)
_TOKEN = re.compile(
    r"\\begin\{cases\}.*?\\end\{cases\}|"
    r"[A-Za-z0-9+\-−－﹣±∓²³×÷=＝±<≥≤>≠≈·⋅√∠△⊥∥°∵∴∣|∶{}\\()\[\]^_*/.]+"
    r"(?:[ \t]+[A-Za-z0-9+\-−±×÷=＝√{\\(\[][\w.+\-−±×÷=＝√{}\\()\[\]^_*/|]*)*",
    re.ASCII,
)
_TRIGGER = re.compile(r"\\[A-Za-z]+|[＝=√²³∠△⊥∥°±×÷≤≥≠≈]|_{2,}")
_PLAIN_ANSWER = re.compile(r"[a-zA-Z0-9+.,;:/^(){}\[\]|\\=√×÷·°∠±∓−²³\s-]+")
_DIGITS = str.maketrans("０１２３４５６７８９＝－﹣−", "0123456789=---")


def _pretty(source):
    source = source.translate(_DIGITS)
    source = re.sub(r"√\(([^()]+)\)", r"\\sqrt{\1}", source)
    source = re.sub(r"√(\d+(?:\.\d+)?|[a-zA-Z])", r"\\sqrt{\1}", source)
    return re.sub(r"(?<![\w.}/])(\d+)/(\d+)(?![\w./])", r"\\frac{\1}{\2}", source)


def markup(text, *, answer=False):
    raw = str(text or "").strip()
    if answer and _PLAIN_ANSWER.fullmatch(raw) and len(raw) <= 110 and re.search(r"\d|[=√]", raw):
        return solution.inline_math_html("$" + _pretty(raw) + "$")

    def wrap(match):
        token = match[0]
        if not _TRIGGER.search(token):
            return token
        return "$" + _pretty(token) + "$"

    parts = _AUTHORED.split(raw)
    for i in range(0, len(parts), 2):
        parts[i] = _TOKEN.sub(wrap, parts[i].translate(_DIGITS))
    return solution.inline_math_html("".join(parts))


def rich_markup(fragment):
    # The Word reader may emit plain text next to its own math spans. Only transform
    # text nodes, leaving already rendered math, image references and attributes intact.
    def convert(m):
        if m[1]:
            return m[1]
        value = html.unescape(m[2])
        if not _TRIGGER.search(value):
            return m[2]
        return markup(value)

    return re.sub(
        r'(<span\b[^>]*data-latex="[^"]*"[^>]*>.*?</span>|<[^>]+>)|([^<]+)',
        convert,
        fragment,
        flags=re.DOTALL,
    )
