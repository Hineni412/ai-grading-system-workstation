from __future__ import annotations

import hashlib
import json
import mmap
import os
import re
import sys
import threading
from functools import lru_cache
from importlib.util import find_spec
from pathlib import Path


_DICT_VERSION = b"__version__ = '0.55.0'"
_CHARACTERS = "5f294c01e6c6c0a1c8e329c79335a3f8e0b27d06bf1de7a99244b765892d1e5b"
_PHRASES = "a45ff140a6b631ca9c82127b280a2f414e0aba6bb2824a0e9d1e77fff359c665"
_ENTRY = re.compile(rb'^"([^"\r\n]+)": ', re.MULTILINE)
_TONE_MARKS = str.maketrans({
    variant: plain
    for plain, variants in (("a", "āáǎà"), ("e", "ēéěè"), ("i", "īíǐì"), ("o", "ōóǒò"), ("u", "ūúǔù"),
                            ("v", "üǖǘǚǜ"), ("n", "ńňǹ"), ("m", "ḿ"), ("ê", "ếề"))
    for variant in variants
})
_TONE_MARKS.update(dict.fromkeys(map(ord, "\u0300\u0301\u0304\u030c")))
_LOAD_DICTIONARY = threading.Lock()


class _ReadingsTable:
    """Binary-search the keys in the sorted, line-oriented bundled JSON."""

    def __init__(self, path: Path, checksum: str, *, numeric_keys: bool = False) -> None:
        with path.open("rb") as stream:
            data = mmap.mmap(stream.fileno(), 0, access=mmap.ACCESS_READ)
        if hashlib.sha256(data).hexdigest() != checksum:
            data.close()
            raise ValueError("pinyin dictionary differs from the bundled version")
        self.data = data
        self.end = data.rfind(b"}")
        self.numeric_keys = numeric_keys

    def get(self, key: int | bytes):
        low, high = 0, self.end
        while low < high:
            middle = (low + high) // 2
            entry = _ENTRY.search(self.data, middle)
            if entry is None or entry.start() >= high:
                high = middle
                continue
            encoded = entry[1]
            found = int(encoded) if self.numeric_keys else encoded
            if found < key:
                low = entry.end()
            elif found > key:
                high = entry.start()
            else:
                start = entry.end()
                next_entry = _ENTRY.search(self.data, start)
                stop = next_entry.start() if next_entry is not None else self.end
                return json.loads(self.data[start:stop].rstrip(b", \r\n"))
        return None


class _NameDictionary:
    def __init__(self, root: Path) -> None:
        self.characters = _ReadingsTable(root / "pinyin_dict.json", _CHARACTERS, numeric_keys=True)
        self.phrases = None if os.getenv("PYPINYIN_NO_PHRASES") else _ReadingsTable(root / "phrases_dict.json", _PHRASES)

    def keys(self, name: str) -> tuple[str, str]:
        initials, full = [], []
        start = 0
        while start < len(name):
            char = name[start]
            if char.isascii():
                initials.append(char)
                full.append(char)
                start += 1
                continue
            phrase = self._phrase_at(name, start)
            if phrase is not None:
                for syllable in phrase:
                    normalized = syllable[0].translate(_TONE_MARKS)
                    initials.append(normalized[:1])
                    full.append(normalized)
                start += len(phrase)
                continue

            reading = self.characters.get(ord(char))
            if reading is not None:
                char = reading.split(",", 1)[0].translate(_TONE_MARKS)
            initials.append(char[:1])
            full.append(char)
            start += 1
        return "".join(initials).casefold(), "".join(full).casefold()

    def _phrase_at(self, name: str, start: int) -> list[list[str]] | None:
        table = self.phrases
        if table is None:
            return None
        # The checksummed phrase file contains entries of two to ten characters.
        for stop in range(min(len(name), start + 10), start + 1, -1):
            key = name[start:stop].encode("utf-8", errors="surrogatepass")
            reading = table.get(key)
            if reading is not None:
                return reading
        return None


@lru_cache(maxsize=1)
def _load_dictionary() -> _NameDictionary | None:
    try:
        spec = find_spec("pypinyin")
        if spec is not None and spec.origin is not None:
            package = Path(spec.origin)
            if _DICT_VERSION in package.read_bytes().splitlines():
                return _NameDictionary(package.parent)
    except (ImportError, OSError, ValueError):
        pass
    return None


def _library_key(text: str, *, initials: bool) -> str:
    from pypinyin import Style, lazy_pinyin

    style = Style.FIRST_LETTER if initials else Style.NORMAL
    return "".join(lazy_pinyin(text, style=style, strict=False)).casefold()


def _dictionary_keys(text: str) -> tuple[str, str] | None:
    with _LOAD_DICTIONARY:
        dictionary = _load_dictionary()
    return dictionary.keys(text) if dictionary is not None else None


_cached_keys = lru_cache(maxsize=1024)(_dictionary_keys)


def _name_key(name: object, *, initials: bool) -> str:
    text = str(name or "").strip()
    if not text or text.isascii():
        return text.casefold()
    # A caller that has loaded pypinyin may use its custom dictionaries.
    if "pypinyin" not in sys.modules:
        keys = _cached_keys(text) if len(text) <= 64 else _dictionary_keys(text)
        if keys is not None:
            return keys[0 if initials else 1]
    return _library_key(text, initials=initials)


def student_name_initials(name: object) -> str:
    return _name_key(name, initials=True)


def student_name_pinyin(name: object) -> str:
    return _name_key(name, initials=False)
