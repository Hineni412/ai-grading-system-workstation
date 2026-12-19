from __future__ import annotations

import hashlib
import io
import json
import os
import re
import threading
from functools import lru_cache
from pathlib import Path
from uuid import uuid4

from PIL import Image, ImageOps

ENHANCER_VERSION = "v7"
_ENHANCER_COMMENT = f"ai-grading-enhancer:{ENHANCER_VERSION}".encode("ascii")
_PNG_TEXT_KEY = "ai-grading-enhancer"


def is_standard_pdf_page(path: Path) -> bool:
    page_dir = Path(path).parent
    if page_dir.parent.name != "_pdf_pages":
        return False
    return (page_dir / "source_manifest.json").is_file()


_RENDER_LOCK = threading.Lock()


@lru_cache(maxsize=32)
def _source_digest(path: Path, size: int, modified: int, inode: int) -> str:
    # 仅缓存文件指纹，不保留卷面或已打开的 PDF。
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha1").hexdigest()


def _original_v6_page(path: Path) -> Image.Image | None:
    """只在原 PDF 能重现这张历史增白页时换用原像素。"""
    match = re.fullmatch(r"page_([0-9]{3,8})\.jpg", path.name)
    if not match or not is_standard_pdf_page(path):
        return None
    manifest = json.loads((path.parent / "source_manifest.json").read_text(encoding="utf-8-sig"))
    if not isinstance(manifest, dict) or manifest.get("enhance_images") is not True or manifest.get("enhancer_version") != "v6":
        return None
    name = manifest.get("source_pdf_name")
    if not isinstance(name, str) or Path(name).name != name or ":" in name or Path(name).suffix.lower() != ".pdf":
        return None
    folder = path.parents[2].resolve()
    pdf = (folder / name).resolve()
    if pdf.parent != folder or path.resolve().parent != path.parent or not pdf.is_file():
        return None
    stat = pdf.stat()
    if (stat.st_size != manifest.get("source_pdf_size")
            or _source_digest(pdf, stat.st_size, stat.st_mtime_ns, stat.st_ino) != manifest.get("source_pdf_sha1")):
        return None
    index = int(match[1]) - 1
    scale = float(manifest["render_scale"])
    quality = int(manifest["page_quality"])
    if not 0 < scale <= 4 or not 1 <= quality <= 100:
        return None
    import fitz

    with Image.open(path) as stored, _RENDER_LOCK, fitz.open(pdf) as doc:
        if doc.page_count != manifest.get("page_count") or not 0 <= index < doc.page_count:
            return None
        page = doc[index]
        matrix = fitz.Matrix(scale, scale)
        rect = (page.rect * matrix).irect
        if (rect.width, rect.height) != stored.size:
            return None
        pixels = page.get_pixmap(matrix=matrix, alpha=False)
        raw = Image.frombytes("RGB", stored.size, pixels.samples)
    # 同尺寸不能证明是同一份卷。核对页码、文件归属及历史处理结果，防止错页。
    with restore_legacy_enhanced_page(raw) as replica, io.BytesIO() as buf:
        replica.save(buf, format="JPEG", quality=quality, optimize=True)
        if buf.getvalue() != path.read_bytes():
            raw.close()
            return None
    return raw


def open_grading_page(path: Path) -> Image.Image:
    """仅用于本次组图。无可验证的原件时仍使用冻结页，不写回文件。"""
    path = Path(path).absolute()
    try:
        original = _original_v6_page(path)
    except (ImportError, OSError, RuntimeError, TypeError, KeyError, ValueError, OverflowError):
        original = None
    return original if original is not None else Image.open(path)


def enhance_image_file(
    source_path: Path,
    output_dir: Path | None = None,
    force: bool = False,
) -> Path:
    """Create an enhanced working copy while retaining the source image."""
    source_path = Path(source_path)
    if not source_path.is_file():
        raise FileNotFoundError(source_path)
    if _working_image_is_tagged(source_path, include_legacy=True):
        return source_path
    if is_standard_pdf_page(source_path):
        manifest = json.loads((source_path.parent / "source_manifest.json").read_text(encoding="utf-8"))
        # Compatibility: old standard pages were already whitened in place.
        if manifest.get("enhance_images"):
            return source_path

    target_dir = Path(output_dir) if output_dir is not None else source_path.parent / "_enhanced"
    target = target_dir / _enhanced_name(source_path)
    if not force and target.is_file() and _working_image_is_tagged(target):
        return target
    target_dir.mkdir(parents=True, exist_ok=True)

    tmp_path = _sidecar_temp(target, "enhancing")
    try:
        with Image.open(source_path) as image:
            enhanced = enhance_for_ai(image)
            _save_working_image(enhanced, tmp_path)
        from backend.files.storage_ledger import track_storage_files
        with track_storage_files(tmp_path, target):
            os.replace(tmp_path, target)
    finally:
        from backend.files.storage_ledger import track_storage_files
        with track_storage_files(tmp_path):
            tmp_path.unlink(missing_ok=True)
    return target


def enhance_for_ai(image: Image.Image) -> Image.Image:
    import cv2
    import numpy as np

    gray = np.asarray(ImageOps.exif_transpose(image).convert("L"))
    paper = cv2.morphologyEx(gray, cv2.MORPH_CLOSE, np.ones((51, 51), np.uint8))
    paper = cv2.GaussianBlur(paper.astype(np.float32), (0, 0), 8.5)
    norm = np.clip(gray.astype(np.float32) / np.maximum(paper, 1), 0, 1)
    del paper
    value = 255 * norm

    # Morphology computes protection weights, never replacement strokes.
    local = cv2.GaussianBlur(value, (0, 0), 1.6) - value
    nearby = cv2.dilate(local, np.ones((21, 21), np.uint8))
    keep = _smoothstep(14, 30, nearby)
    del local, nearby
    narrow = np.maximum(cv2.GaussianBlur(value, (0, 0), 0.9) - value, 0)
    del value
    response = np.zeros_like(norm)
    for angle in np.arange(0, np.pi, np.pi / 12):
        kernel = np.zeros((9, 9), np.uint8)
        dx = int(round(4 * np.cos(angle)))
        dy = int(round(4 * np.sin(angle)))
        cv2.line(kernel, (4 - dx, 4 - dy), (4 + dx, 4 + dy), 1, 1)
        response = np.maximum(response, cv2.morphologyEx(narrow, cv2.MORPH_OPEN, kernel))
    line_keep = cv2.dilate(_smoothstep(0.9, 3.5, response), np.ones((5, 5), np.uint8))
    keep = cv2.GaussianBlur(np.maximum(keep, line_keep), (0, 0), 0.8)
    del narrow, response, line_keep

    darkness = 255 * (1 - norm)
    del norm
    reduced_noise = darkness * darkness / (darkness + 2)
    protected = 255 * (1 - np.power(1 - reduced_noise / 255, 1.20))
    protected += reduced_noise * np.exp(-reduced_noise / 25)
    background = 0.10 * darkness * darkness / (darkness + 5)
    foreground = keep * protected + (1 - keep) * background
    result = np.rint(255 - np.clip(foreground, 0, 255)).astype(np.uint8)
    return Image.fromarray(result).convert("RGB")


def _smoothstep(lo: float, hi: float, value):
    import numpy as np

    value = np.clip((value - lo) / (hi - lo), 0, 1)
    return value * value * (3 - 2 * value)


def restore_legacy_enhanced_page(image: Image.Image) -> Image.Image:
    """Rebuild a missing historical v6 page without mixing enhancer versions."""
    return _whiten_paper_only(ImageOps.exif_transpose(image).convert("RGB"))


def _whiten_paper_only(image: Image.Image) -> Image.Image:
    import numpy as np

    arr = np.asarray(image).astype("float32")
    luma = arr[:, :, 0] * 0.299 + arr[:, :, 1] * 0.587 + arr[:, :, 2] * 0.114
    result = arr.copy()

    # Historical v6 rendering only; new opt-in processing uses enhance_for_ai.
    paper_mask = luma >= 140
    white_mask = luma >= 198
    lift = ((luma - 140) / 58).clip(0, 1) ** 0.60
    add = ((255 - luma) * lift)[:, :, None]
    result[paper_mask] = np.minimum(255, result[paper_mask] + add[paper_mask])
    result[white_mask] = 255

    return Image.fromarray(result.clip(0, 255).astype("uint8"), mode="RGB")


def _enhanced_name(source_path: Path) -> str:
    digest = hashlib.sha1(str(source_path.resolve()).encode("utf-8")).hexdigest()[:10]
    return f"{digest}_{ENHANCER_VERSION}.jpg"


def _sidecar_temp(source_path: Path, purpose: str) -> Path:
    return source_path.with_name(f".{uuid4().hex}.{purpose}")


def _working_image_is_tagged(path: Path, *, include_legacy: bool = False) -> bool:
    versions = {ENHANCER_VERSION, "v6"} if include_legacy else {ENHANCER_VERSION}
    try:
        with Image.open(path) as image:
            comment = image.info.get("comment")
            if isinstance(comment, bytes):
                if comment.rstrip(b"\x00") in {
                    f"ai-grading-enhancer:{version}".encode("ascii") for version in versions
                }:
                    return True
            elif isinstance(comment, str) and comment.rstrip("\x00") in {
                f"ai-grading-enhancer:{version}" for version in versions
            }:
                return True
            png_tag = image.info.get(_PNG_TEXT_KEY)
            if png_tag is None:
                png_tag = (getattr(image, "text", {}) or {}).get(_PNG_TEXT_KEY)
            if str(png_tag or "") in versions:
                return True
    except Exception:
        return False
    return False


def _save_working_image(image: Image.Image, dest: Path) -> None:
    from backend.files.storage_ledger import track_storage_files
    with track_storage_files(dest):
        image.save(
            dest,
            format="JPEG",
            quality=96,
            subsampling=0,
            optimize=True,
            comment=_ENHANCER_COMMENT,
        )
