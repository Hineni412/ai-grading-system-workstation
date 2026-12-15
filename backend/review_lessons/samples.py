"""Prepare answer-region images and map saved step evidence onto their crops."""
from __future__ import annotations

import base64
from io import BytesIO
from math import ceil, floor

from PIL import Image, ImageDraw


def _in_segment(box, segment):
    if not box or box["page"] != segment["page"]:
        return None
    left = max(box["x"], segment["x"])
    top = max(box["y"], segment["y"])
    right = min(box["x"] + box["w"], segment["x"] + segment["w"])
    bottom = min(box["y"] + box["h"], segment["y"] + segment["h"])
    if left >= right or top >= bottom:
        return None
    sx = segment["width"] / segment["w"]
    sy = segment["height"] / segment["h"]
    return (segment["left"] + (left - segment["x"]) * sx,
            segment["top"] + (top - segment["y"]) * sy, (right - left) * sx, (bottom - top) * sy)


def _masked_crop(blob, layout):
    output = BytesIO()
    with Image.open(BytesIO(blob)) as image:
        with image.convert("RGB") as pixels:
            width, height = pixels.size
            draw = ImageDraw.Draw(pixels)
            for segment in layout:
                for box in segment["identity_masks"]:
                    rect = _in_segment(box, segment)
                    if not rect:
                        continue
                    x, y, w, h = rect
                    # The decoded crop is JPEG. Include the surrounding blocks in the mask.
                    draw.rectangle((floor(x * width) - 8, floor(y * height) - 8,
                                    ceil((x + w) * width) + 8, ceil((y + h) * height) + 8), fill="white")
            pixels.thumbnail((2000, 2000), Image.Resampling.LANCZOS)
            pixels.save(output, format="JPEG", quality=88)
    return "data:image/jpeg;base64," + base64.b64encode(output.getvalue()).decode("ascii")


def sample_image(media, session_id, sample_key):
    """Only a question-area crop with known redaction geometry may reach the player."""
    try:
        result_id, detail_id = (int(x) for x in sample_key.split(":"))
        layout = media.detail_crop_layout(session_id, result_id, detail_id, classroom=True)
        if layout:
            blob = media.render_detail_crop(session_id, result_id, detail_id, outline=False)
            return _masked_crop(blob, layout), layout
    except (OSError, ValueError, LookupError, RuntimeError):
        pass
    return None, []


def sample_marks(marks, layout, text):
    output = []
    for mark in marks:
        boxes = [rect for segment in layout if (rect := _in_segment(mark.get("box"), segment))]
        brief = text(mark.get("brief"), student=True)[:96]
        if brief or boxes:
            output.append(dict(step=mark["step"], brief=brief, boxes=boxes,
                               tone="warning" if mark.get("tone") == "warning" else "danger"))
    return output
