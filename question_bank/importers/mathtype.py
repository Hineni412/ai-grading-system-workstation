"""Read embedded MathType equations via the installed SDK or offline MTEF.

Only the importer's in-memory Word tree changes. The source document and OLE
objects remain intact. A separate process contains native SDK failures; failed
equations keep their original picture and a paragraph-level review warning.
"""
from __future__ import annotations

import base64
import ctypes
import io
import json
import os
import struct
import subprocess
import sys
from copy import deepcopy
from pathlib import Path
from xml.sax import SAXException

from docx.oxml import parse_xml
from docx.oxml.ns import qn
from lxml import etree

_OLE = "{urn:schemas-microsoft-com:office:office}OLEObject"
_MATH_NS = "http://schemas.openxmlformats.org/officeDocument/2006/math"
_PROGRAMS = {"Equation.DSMT4", "Equation.3"}


def _sdk_path() -> Path | None:
    if sys.platform != "win32":
        return None
    bits = str(struct.calcsize("P") * 8)
    for variable in ("ProgramFiles(x86)", "ProgramFiles"):
        root = os.environ.get(variable)
        if root:
            path = Path(root) / "MathType" / "System" / bits / "MT6.dll"
            if path.is_file():
                return path
    return None


def _mtef(blob: bytes) -> bytes:
    import olefile

    with olefile.OleFileIO(io.BytesIO(blob)) as compound:
        stream = compound.openstream("Equation Native").read()
    if len(stream) < 28:
        raise ValueError("missing Equation Native header")
    offset = struct.unpack_from("<H", stream)[0]
    size = struct.unpack_from("<I", stream, 8)[0]
    if offset < 28 or size < 5 or offset + size > len(stream):
        raise ValueError("incomplete Equation Native stream")
    return stream[offset:offset + size]


def _translate_batch(equations: dict[str, bytes]) -> dict[str, str]:
    """Return successful MathML results; SDK absence/failure leaves pictures."""
    sdk = _sdk_path()
    if not equations or sdk is None:
        return {}
    payload = {key: base64.b64encode(value).decode("ascii") for key, value in equations.items()}
    try:
        completed = subprocess.run(
            [sys.executable, "-B", "-m", "question_bank.importers.mathtype", str(sdk)],
            input=json.dumps(payload), capture_output=True, encoding="utf-8",
            cwd=Path(__file__).resolve().parents[2], timeout=60,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        if completed.returncode != 0:
            return {}
        result = json.loads(completed.stdout)
        return {key: value for key, value in result.items()
                if key in equations and isinstance(value, str) and value.strip()}
    except (OSError, subprocess.TimeoutExpired, ValueError, AttributeError):
        return {}


def read_equations(document) -> dict[str, str]:
    """Relationship id → converted OMML, or empty string for a failed formula."""
    ids = dict.fromkeys(
        node.get(qn("r:id"), "") for node in document.element.body.iter(_OLE)
        if node.get("ProgID") in _PROGRAMS
    )
    if not ids:
        return {}
    encoded: dict[str, bytes] = {}
    representatives: dict[bytes, str] = {}
    aliases: dict[str, str] = {}
    for relationship_id in ids:
        try:
            payload = _mtef(document.part.related_parts[relationship_id].blob)
            representative = representatives.setdefault(payload, relationship_id)
            aliases[relationship_id] = representative
            if representative == relationship_id:
                encoded[representative] = payload
        except (KeyError, OSError, ValueError, struct.error):
            pass
    translated = _translate_batch(encoded)
    result = dict.fromkeys(ids, "")
    for relationship_id, mathml in translated.items():
        try:
            import mathml2omml
            # The installed translator emits numeric character references.
            # mathml2omml retains fractions, roots, scripts and matrix rows.
            converted = mathml2omml.convert(mathml)
            wrapper = parse_xml(f'<root xmlns:m="{_MATH_NS}">{converted}</root>')
            if len(wrapper) != 1 or wrapper[0].tag != qn("m:oMath"):
                continue
            result[relationship_id] = etree.tostring(wrapper[0], encoding="unicode")
        except (ImportError, ValueError, TypeError, KeyError, NotImplementedError, SAXException, etree.XMLSyntaxError):
            pass
    from .mtef import editable_equation
    for key, payload in encoded.items():
        if not result[key]:
            result[key] = editable_equation(payload)
    # Reuse only within this document, including failures. Each original OLE
    # relationship keeps its own position and original-picture fallback.
    return {key: result[aliases.get(key, key)] for key in ids}


def replace_equations(paragraph, equations: dict[str, str]) -> list[str]:
    """Replace complete equation runs in the copied paragraph, in source order."""
    if not equations:
        return []
    warnings: list[str] = []
    for run in list(paragraph.iter(qn("w:r"))):
        if not any(node.get("ProgID") in _PROGRAMS for node in run.iter(_OLE)):
            continue
        # OMML is a sibling of Word runs. Split mixed text/object runs so the
        # resulting XML remains editable in Word as well as in the preview.
        empty_run = deepcopy(run)
        for child in list(empty_run):
            if child.tag != qn("w:rPr"):
                empty_run.remove(child)
        fragment = deepcopy(empty_run)
        replacements = []
        for child in run:
            if child.tag == qn("w:rPr"):
                continue
            ole = next((node for node in child.iter(_OLE)
                        if node.get("ProgID") in _PROGRAMS), None)
            xml = equations.get(ole.get(qn("r:id"), "")) if ole is not None else None
            if xml and child.tag == qn("w:object"):
                if any(node.tag != qn("w:rPr") for node in fragment):
                    replacements.append(fragment)
                replacements.append(parse_xml(xml))
                fragment = deepcopy(empty_run)
            else:
                if ole is not None and not any(
                    node.tag in (qn("a:blip"), "{urn:schemas-microsoft-com:vml}imagedata")
                    for node in child.iter()
                ):
                    warnings.append("旧式公式未能转换且缺少预览图，请对照原卷。")
                fragment.append(deepcopy(child))
        if not replacements:
            continue
        if any(node.tag != qn("w:rPr") for node in fragment):
            replacements.append(fragment)
        parent, position = run.getparent(), run.getparent().index(run)
        parent.remove(run)
        for offset, piece in enumerate(replacements):
            parent.insert(position + offset, piece)
    return list(dict.fromkeys(warnings))


def _native_mathml(sdk_path: str, equations: dict[str, str]) -> dict[str, str]:
    """SDK ABI: MTEF memory input (-3,4), translated text output (-3,7)."""
    sdk = ctypes.WinDLL(sdk_path)
    sdk.MTAPIConnect.argtypes = [ctypes.c_short, ctypes.c_short]
    sdk.MTAPIConnect.restype = ctypes.c_int
    sdk.MTAPIDisconnect.restype = ctypes.c_int
    sdk.MTXFormReset.restype = ctypes.c_int
    sdk.MTXFormSetTranslator.argtypes = [ctypes.c_ushort, ctypes.c_char_p]
    sdk.MTXFormSetTranslator.restype = ctypes.c_int
    sdk.MTXFormEqn.argtypes = [
        ctypes.c_short, ctypes.c_short, ctypes.c_void_p, ctypes.c_int,
        ctypes.c_short, ctypes.c_short, ctypes.c_void_p, ctypes.c_int,
        ctypes.c_char_p, ctypes.c_void_p,
    ]
    sdk.MTXFormEqn.restype = ctypes.c_int
    sdk.MTXFormGetStatus.argtypes = [ctypes.c_short]
    sdk.MTXFormGetStatus.restype = ctypes.c_int
    if sdk.MTAPIConnect(1, 10) != 0:
        return {}
    result: dict[str, str] = {}
    try:
        if sdk.MTXFormReset() != 0:
            return result
        if sdk.MTXFormSetTranslator(0, b"MathML2 (namespace attr).tdl") != 0:
            return result
        for key, encoded in equations.items():
            raw = base64.b64decode(encoded)
            source = ctypes.create_string_buffer(raw)
            destination = ctypes.create_string_buffer(65536)
            dimensions = ctypes.create_string_buffer(64)
            # This SDK version dereferences dstPath even for memory output;
            # pass an empty string, never a null pointer.
            status = sdk.MTXFormEqn(-3, 4, source, len(raw), -3, 7,
                                   destination, len(destination), b"", dimensions)
            if status == -9:
                required = sdk.MTXFormGetStatus(-1)
                if required > len(destination):
                    destination = ctypes.create_string_buffer(required + 1)
                    status = sdk.MTXFormEqn(-3, 4, source, len(raw), -3, 7,
                                           destination, len(destination), b"", dimensions)
            if status == 0:
                text = destination.value.decode("utf-8").strip()
                start = text.find("<math")
                if start >= 0:
                    result[key] = text[start:]
    finally:
        sdk.MTAPIDisconnect()
    return result


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stdin.reconfigure(encoding="utf-8")
    json.dump(_native_mathml(sys.argv[1], json.load(sys.stdin)), sys.stdout, ensure_ascii=True)
