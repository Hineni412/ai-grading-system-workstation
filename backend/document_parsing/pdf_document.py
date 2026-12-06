from collections.abc import Iterator
from contextlib import contextmanager

import fitz


@contextmanager
def open_pdf(source: bytes | fitz.Document) -> Iterator[fitz.Document]:
    """Borrow an open document or own a temporary document for byte-based callers."""
    if isinstance(source, fitz.Document):
        yield source
    else:
        with fitz.open(stream=source, filetype="pdf") as document:
            yield document
