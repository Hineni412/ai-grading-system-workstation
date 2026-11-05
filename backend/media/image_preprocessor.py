from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from uuid import uuid4

from PIL import Image, ImageOps

ENHANCER_VERSION = "v6"
_ENHANCER_COMMENT = f"ai-grading-enhancer:{ENHANCER_VERSION}".encode("ascii")
_PNG_TEXT_KEY = "ai-grading-enhancer"


def is_standard_pdf_page(path: Path) -> bool:
    page_dir = Path(path).parent
    if page_dir.parent.name != "_pdf_pages":
        return False
    return (page_dir / "source_manifest.json").is_file()


def enhance_image_file(
    source_path: Path,
    output_dir: Path | None = None,
    force: bool = False,
) -> Path:
    """Create an enhanced working copy while retaining the source image."""
    source_path = Path(source_path)
    if not source_path.is_file():
        raise FileNotFoundError(source_path)
    if _working_image_is_tagged(source_path):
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
    rgb = ImageOps.exif_transpose(image).convert("RGB")
    return _whiten_paper_only(rgb)


def _whiten_paper_only(image: Image.Image) -> Image.Image:
    import numpy as np

    arr = np.asarray(image).astype("float32")
    luma = arr[:, :, 0] * 0.299 + arr[:, :, 1] * 0.587 + arr[:, :, 2] * 0.114
    result = arr.copy()

    # Do not touch dark/mid-dark pixels: printed text, handwriting, diagrams,
    # pencil strokes and anti-aliased text edges stay exactly as scanned.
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


def _working_image_is_tagged(path: Path) -> bool:
    try:
        with Image.open(path) as image:
            comment = image.info.get("comment")
            if isinstance(comment, bytes):
                if comment.rstrip(b"\x00") == _ENHANCER_COMMENT:
                    return True
            elif isinstance(comment, str) and comment.rstrip("\x00") == (
                _ENHANCER_COMMENT.decode("ascii")
            ):
                return True
            png_tag = image.info.get(_PNG_TEXT_KEY)
            if png_tag is None:
                png_tag = (getattr(image, "text", {}) or {}).get(_PNG_TEXT_KEY)
            if str(png_tag or "") == ENHANCER_VERSION:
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
