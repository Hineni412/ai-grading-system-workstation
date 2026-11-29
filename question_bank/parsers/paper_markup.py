"""Read the visible text of stored Word and exam source paragraphs."""

from __future__ import annotations

import html
import re
from typing import Any


INLINE_IMAGE_MARKER = re.compile(r"\[\[IMAGE:(?P<path>.+?)\]\]")


def rich_block_text(block: Any) -> str:
    return str(block.get("text") or "") if isinstance(block, dict) else str(block or "")


def rich_blocks_plain_text(blocks: list[Any]) -> str:
    return strip_inline_html(
        INLINE_IMAGE_MARKER.sub("", "\n".join(rich_block_text(b) for b in blocks))
    )


def strip_inline_html(value: str) -> str:
    text = str(value or "")
    text = re.sub(
        r"<sup\b[^>]*>(.*?)</sup>",
        lambda match: f"^({match.group(1)})" if match.group(1).strip() else "",
        text,
        flags=re.IGNORECASE | re.DOTALL,
    )
    text = re.sub(
        r"<sub\b[^>]*>(.*?)</sub>",
        lambda match: f"_({match.group(1)})" if match.group(1).strip() else "",
        text,
        flags=re.IGNORECASE | re.DOTALL,
    )
    text = re.sub(
        r"<u\b[^>]*>(.*?)</u>",
        lambda match: f"____{match.group(1)}____",
        text,
        flags=re.IGNORECASE | re.DOTALL,
    )
    text = re.sub(r"<br\b[^>]*>", "\n", text, flags=re.IGNORECASE)
    text = re.sub(r"</(?:td|th)\s*>", " | ", text, flags=re.IGNORECASE)
    text = re.sub(r"</tr\s*>", "\n", text, flags=re.IGNORECASE)
    # Bare < and > are mathematical comparisons, not HTML. Removing everything
    # between them can silently eat several lines, including question headings.
    text = re.sub(r"</?(?:p|span|div|table|tbody|thead|tr|td|th|b|strong|i|em|img|sup|sub|u)\b[^>]*>", "", text, flags=re.I)
    return html.unescape(text)
