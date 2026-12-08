"""Projector-safe fragments and deduplicated, self-contained image assets."""
from __future__ import annotations

import re
from hashlib import sha256
from html import escape
from html.parser import HTMLParser


_IMAGE = re.compile(r"data:image/(?:png|jpeg|jpg|webp|gif|bmp);base64,[A-Za-z0-9+/=]+")
_TAGS = set("b br div em i img li ol p s small span strong sub sup table tbody td th thead tr u ul".split())
_VOID = {"br", "img"}
_STYLE = set("height width max-width min-width margin margin-left margin-right padding "
             "font-size font-family font-weight font-style color background-color "
             "text-align vertical-align white-space letter-spacing".split())
_LABELED_ID = re.compile(r"((?:姓名|学号|考号|准考证号|座号)\s*[:：]\s*)[^，。；、,;<> \t\r\n]+")


class PresentationAssets:
    def __init__(self, context):
        names = sorted(set(context.get("redact", ())), key=len, reverse=True)
        codes = sorted(set(context.get("codes", ())), key=len, reverse=True)
        self._names = re.compile("|".join(map(re.escape, names)), re.I) if names else None
        self._codes = self._code_pattern(codes)
        self._long_codes = self._code_pattern([code for code in codes if not code.isdigit() or len(code) >= 4])
        self.images = {}
        self._sources = {}

    @staticmethod
    def _code_pattern(codes):
        return re.compile(r"(?<![A-Za-z0-9])(?:" + "|".join(map(re.escape, codes))
                          + r")(?![A-Za-z0-9])", re.I) if codes else None

    def text(self, value, *, student=False):
        text = _LABELED_ID.sub(r"\1〔已隐去〕", str(value or ""))
        if self._names:
            text = self._names.sub("〔已隐去〕", text)
        codes = self._codes if student else self._long_codes
        return codes.sub("〔已隐去〕", text) if codes else text

    def image(self, uri):
        if uri in self._sources:
            return self._sources[uri]
        if isinstance(uri, str) and _IMAGE.fullmatch(uri):
            key = "image-" + sha256(uri.encode("ascii")).hexdigest()[:24]
            self.images[key] = uri
            self._sources[uri] = key
            return key
        return None

    def fragment(self, value, images=None, *, student=False):
        if not value:
            return ""
        parser = _PresentationFragment(self, images or {}, student)
        parser.feed(str(value))
        parser.close()
        return "".join(parser.parts)


class _PresentationFragment(HTMLParser):
    def __init__(self, assets, images, student):
        super().__init__()
        self.assets, self.images, self.student = assets, images, student
        self.parts = []
        self.hidden = []

    def handle_starttag(self, tag, attrs):
        if tag in {"script", "style", "iframe", "object", "svg"}:
            self.hidden.append(tag)
        if self.hidden or tag not in _TAGS:
            return
        attrs = dict(attrs)
        output = {}
        if tag == "img":
            uri = self.images.get(attrs.get("data-lesson-asset")) or attrs.get("src")
            key = self.assets.image(uri)
            if not key:
                return
            output.update({"data-lesson-asset": key, "alt": "题图"})
        for attr in ("class", "data-latex", "colspan", "rowspan"):
            if attrs.get(attr):
                output[attr] = self.assets.text(attrs[attr], student=self.student and attr == "data-latex")
        style = []
        for declaration in (attrs.get("style") or "").split(";"):
            name, _, value = declaration.partition(":")
            if name.strip() in _STYLE and re.fullmatch(r"[a-zA-Z0-9 #%.,+\-]+", value.strip()):
                style.append(f"{name.strip()}:{value.strip()}")
        if style:
            output["style"] = ";".join(style)
        properties = "".join(f' {name}="{escape(value, quote=True)}"' for name, value in output.items())
        self.parts.append(f"<{tag}{properties}>")

    def handle_endtag(self, tag):
        if self.hidden:
            if tag == self.hidden[-1]:
                self.hidden.pop()
        elif tag in _TAGS - _VOID:
            self.parts.append(f"</{tag}>")

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(escape(self.assets.text(data, student=self.student), quote=False))
