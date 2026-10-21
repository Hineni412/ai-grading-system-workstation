from __future__ import annotations

from pydantic import BaseModel


class CropLayoutSegment(BaseModel):
    page: str
    x: float
    y: float
    w: float
    h: float
    left: float
    top: float
    width: float
    height: float


class ReviewMediaLinksResponse(BaseModel):
    originals_available: bool = True
    crop_url: str | None = None
    original_front_url: str | None = None
    original_back_url: str | None = None
    crop_layout_url: str | None = None
