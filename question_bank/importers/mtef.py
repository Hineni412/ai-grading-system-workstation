"""Strict, offline MTEF 5 reader for embedded equations. No OLE activation.

Only convert a complete expression with known semantics. Never substitute
best-effort text for an unsupported glyph or template.
"""
from __future__ import annotations

from lxml import etree as ET


class _Reader:
    def __init__(self, data: bytes):
        self.data = data
        self.pos = 0

    def take(self, count):
        end = self.pos + count
        if end > len(self.data):
            raise ValueError("truncated MTEF")
        buf = self.data[self.pos:end]
        self.pos = end
        return buf

    def byte(self):
        return self.take(1)[0]

    def integer(self):
        x = self.byte()
        return int.from_bytes(self.take(2), "little") if x == 255 else x

    def string(self):
        self.pos = self.data.index(b"\0", self.pos) + 1

    def preferences(self):
        if self.byte():
            raise ValueError("unknown preferences")
        for _ in range(2):
            left = self.byte()
            while left > 0:
                pair = self.byte()
                left -= (pair >> 4 == 15) + (pair & 15 == 15)
        for _ in range(self.byte()):
            if self.integer():
                self.byte()

    def read(self):
        if len(self.data) > 65536 or self.take(5)[0] != 5:
            raise ValueError("unsupported MTEF")
        self.string()
        if self.byte() > 1:
            raise ValueError("equation flags")
        rows = self.sequence(0)
        if self.pos != len(self.data) or len(rows) != 1:
            raise ValueError("incomplete equation")
        return rows[0]

    def sequence(self, depth):
        if depth > 40:
            raise ValueError("nesting limit")
        result = []
        while tag := self.byte():
            if tag >= 100:
                self.take(self.integer())
            elif tag == 19:
                self.string()
            elif tag == 17:
                self.integer()
                self.string()
            elif tag == 18:
                self.preferences()
            elif tag == 16:
                flags = self.byte()
                self.take(8 if flags & 1 else 6)
                if flags & 4:
                    self.string()
            elif tag == 15:
                self.integer()
            elif 10 <= tag <= 14:
                continue
            elif tag == 9:
                self.take({100: 3, 101: 2}.get(self.byte(), 1))
            elif tag == 8:
                self.integer()
                self.byte()
            elif tag == 7:
                self.take(self.byte() * 3)
            elif tag in (1, 2, 3, 4, 5, 6):
                flags = self.byte()
                if flags & ~{1: 15, 2: 63, 3: 8, 4: 10, 5: 8, 6: 8}[tag]:
                    raise ValueError("unknown object flags")
                if flags & 8 and self.take(2) == b"\x80\x80":
                    self.take(4)
                if tag == 1:
                    if flags & 4:
                        self.take(2)
                    # An embedded ruler starts with the tab-stop count,
                    # unlike a freestanding record (tag 7).
                    if flags & 2:
                        self.take(self.byte() * 3)
                    result.append(("line", [] if flags & 1 else self.sequence(depth + 1)))
                elif tag == 2:
                    face = self.byte()
                    if face == 255:
                        self.take(2)
                    if flags & 32:
                        raise ValueError("no MTCode")
                    code = int.from_bytes(self.take(2), "little")
                    self.take(int(bool(flags & 4)) + 2 * int(bool(flags & 16)))
                    accents = self.sequence(depth + 1) if flags & 1 else []
                    result.append(("char", code, face, accents))
                elif tag == 3:
                    kind, variant = self.byte(), self.byte()
                    if variant & 128:
                        variant = (variant & 127) | self.byte() << 8
                    result.append(("template", kind, variant, self.byte(), self.sequence(depth + 1)))
                elif tag == 4:
                    result.append(("pile", self.take(2), self.sequence(depth + 1)))
                elif tag == 5:
                    self.take(3)
                    rows, cols = self.byte(), self.byte()
                    if not rows or not cols or any(self.take((rows + 4) // 4 + (cols + 4) // 4)):
                        raise ValueError("partitioned matrix")
                    result.append(("matrix", rows, cols, self.sequence(depth + 1)))
                else:
                    result.append(("accent", self.byte()))
            else:
                raise ValueError(f"unknown record {tag}")
        return result


_NS = "http://schemas.openxmlformats.org/officeDocument/2006/math"


def _node(tag, *nodes, val=None):
    item = ET.Element(f"{{{_NS}}}{tag}", nsmap={"m": _NS})
    if val is not None:
        item.set(f"{{{_NS}}}val", val)
    item.extend(nodes)
    return item


def _require(condition):
    if not condition:
        raise ValueError("unsupported or ambiguous expression")


def _run(item):
    _, code, face, accents = item
    # MathType's space style uses private-use codes. These are spacing,
    # never operators. Do not guess the meaning of other private glyphs.
    if face == 152 and code in (0xEF02, 0xEF04):
        code = 0x2009 if code == 0xEF02 else 0x2003
    _require(32 <= code < 0xD800 or 0xF900 <= code < 0xFFFD)
    _require(accents in ([], [("accent", 5)], [("accent", 6)]))
    text = _node("t")
    text.text = chr(code) + ("′" if accents == [("accent", 5)] else "″" if accents else "")
    if chr(code).isspace():
        text.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
    if face in (129, 130, 140):
        return _node("r", _node("rPr", _node("nor")), text)
    return _node("r", text)


def _slot(name, item):
    _require(item[0] == "line" and item[1])
    return _node(name, *_render(item[1]))


def _template(item, preceding):
    _, kind, variant, options, parts = item
    _require(not options or (kind <= 7 and options <= 2))
    if kind <= 7:
        left, right = ("⟨⟩", "()", "{}", "[]", "||", "‖‖", "⌊⌋", "⌈⌉")[kind]
        _require(variant in (1, 2, 3) and len(parts) == 1 + variant.bit_count())
        _require(all(x[0] == "char" and not x[3] for x in parts[1:]))
        props = _node("dPr", _node("begChr", val=left if variant & 1 else ""),
                      _node("endChr", val=right if variant & 2 else ""))
        return _node("d", props, _slot("e", parts[0]))
    _require(len(parts) == 2 and all(x[0] == "line" for x in parts))
    a, b = parts
    if kind == 10:
        _require(variant in (0, 1) and bool(b[1]) == bool(variant))
        props = _node("radPr", _node("degHide", val="0" if variant else "1"))
        return _node("rad", props, _slot("deg", b) if variant else _node("deg"), _slot("e", a))
    if kind == 11 and variant == 0:
        return _node("f", _slot("num", a), _slot("den", b))
    _require(kind in (27, 28, 29) and variant == 0 and preceding)
    _require(bool(a[1]) == (kind != 28) and bool(b[1]) == (kind != 27))
    base = _node("e", preceding.pop())
    scripts = [_slot(name, slot) for name, slot in (("sub", a), ("sup", b)) if slot[1]]
    return _node({27: "sSub", 28: "sSup", 29: "sSubSup"}[kind], base, *scripts)


def _render(items):
    result = []
    for item in items:
        if item[0] == "char":
            result.append(_run(item))
        elif item[0] == "template":
            result.append(_template(item, result))
        elif item[0] == "matrix":
            _, rows, cols, slots = item
            _require(len(slots) == rows * cols and cols <= 63)
            result.append(_node("m", *(_node("mr", *(_slot("e", v) for v in slots[i:i + cols]))
                                         for i in range(0, len(slots), cols))))
        else:
            raise ValueError("unsupported MTEF object")
    return result


def editable_equation(payload: bytes) -> str:
    """Return a complete Word equation or let the caller retain the preview."""
    try:
        record = _Reader(payload).read()
        xml = _slot("oMath", record)
        _require("".join(xml.itertext()).strip())
        return ET.tostring(xml, encoding="unicode")
    except (ValueError, IndexError, TypeError, OverflowError):
        return ""
