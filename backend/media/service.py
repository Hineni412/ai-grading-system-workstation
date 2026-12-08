from __future__ import annotations

import hashlib
import json
import os
import threading
from collections.abc import Callable
from contextlib import ExitStack, closing, nullcontext
from dataclasses import dataclass, field
from io import BytesIO
from pathlib import Path
from typing import Any
from uuid import uuid4

from PIL import Image, ImageDraw, UnidentifiedImageError

from backend.answer_regions.answer_region_geometry import attach_region_source_image_sizes, scaled_region_bbox
from backend.media.annotation_renderer import _load_font
from backend.file_access import (
    ControlledFileError,
    ResolvedFile,
    resolve_controlled_file,
)
from backend.repositories.access import GradingRepositoryAccess, as_grading_repositories
from backend.question_id_contract import question_id_coordinates
from backend.files.session_originals import require_original_pages

IMAGE_SUFFIXES = frozenset({".bmp", ".jpeg", ".jpg", ".png", ".webp"})
_CROP_RENDER_VERSION = "review-crop-v1"
_DEFAULT_CROP_CACHE_BYTES = 256 * 1024 * 1024
_CACHE_LOCKS_GUARD = threading.Lock()


@dataclass
class _CropCacheState:
    lock: threading.RLock = field(default_factory=threading.RLock)
    prepared: bool = False
    bytes_used: int | None = None
    directory_revision: tuple[int, int] | None = None


_CACHE_STATES: dict[Path, _CropCacheState] = {}


class ReviewMediaNotFound(LookupError):
    """Raised when IDs do not identify one owned review media resource."""


class ReviewMediaUnreadable(ValueError):
    """Raised when an allowlisted image cannot be decoded."""


class ReviewMediaService:
    def __init__(
        self,
        db: GradingRepositoryAccess,
        *,
        data_root: Path,
        exams_dir: Path,
        templates_dir: Path,
        crop_cache_dir: Path | None = None,
        max_crop_cache_bytes: int = _DEFAULT_CROP_CACHE_BYTES,
        enable_crop_cache: bool = True,
    ) -> None:
        self.db = as_grading_repositories(db)
        self.data_root = Path(data_root)
        self.exams_dir = Path(exams_dir)
        self.templates_dir = Path(templates_dir)
        self.crop_cache_dir = Path(
            crop_cache_dir or self.data_root / "cache" / "review_crops"
        )
        if int(max_crop_cache_bytes) <= 0:
            raise ValueError("max_crop_cache_bytes must be positive")
        self.max_crop_cache_bytes = int(max_crop_cache_bytes)
        self.enable_crop_cache = bool(enable_crop_cache)
        self._crop_cache = _cache_state(self.crop_cache_dir)

    def resolve_result_page(
        self,
        session_id: int,
        result_id: int,
        page: str,
    ) -> ResolvedFile:
        require_original_pages(self.data_root, session_id)
        normalized_page = str(page or "").strip().lower()
        if normalized_page not in {"front", "back"}:
            raise ReviewMediaNotFound("Review media resource was not found.")

        context = self.db.results.get_result_context(int(result_id))
        if context is None or int(context["session_id"]) != int(session_id):
            raise ReviewMediaNotFound("Review media resource was not found.")

        from backend.score_import.context import is_import_session_data_root

        if is_import_session_data_root(self.data_root, session_id):
            from backend.score_import.cards import filename_metadata
            from backend.score_import.diagnosis_repository import ImportDiagnosisRepository

            pages = ImportDiagnosisRepository(self.db.db_path).pages(
                session_id, int(context["student_id"]),
            )
            matching = [item for item in pages if filename_metadata(item)["card_side"] == normalized_page]
            if len(matching) != 1:
                raise ReviewMediaNotFound("该学生的这一面答题卡尚未唯一归卷，请到导入成绩页面核对。")
            return self._resolve_page_source(matching[0]["image_path"])[0]

        return self._resolve_page_source(context[f"{normalized_page}_image"])[0]

    def _resolve_page_source(self, path_value: object) -> tuple[ResolvedFile, bool]:
        """Resolve through the archive alias; report whether a compressed page was used."""
        from backend.files.page_archive import archived_page_path

        alias = archived_page_path(self.data_root, path_value)
        return (
            resolve_controlled_file(
                alias if alias is not None else path_value,
                root=self.exams_dir,
                data_root=self.data_root,
                allowed_suffixes=IMAGE_SUFFIXES,
            ),
            alias is not None,
        )

    def render_detail_crop(
        self,
        session_id: int,
        result_id: int,
        detail_id: int,
        *,
        outline: bool = True,
    ) -> bytes:
        require_original_pages(self.data_root, session_id)
        context = self.db.reviews.get_review_media_context(
            int(session_id),
            int(result_id),
            int(detail_id),
        )
        if context is None:
            raise ReviewMediaNotFound("Review media resource was not found.")

        regions = self._find_regions(
            int(session_id),
            str(context.get("question_id") or ""),
            student_id=context.get("student_id"),
        )
        if not regions:
            raise ReviewMediaNotFound("Review media resource was not found.")

        def resolve_source(region: dict[str, Any]) -> tuple[Path, bool]:
            if region.get("source_key"):
                source_file = resolve_controlled_file(
                    region["source_path"],
                    root=self.data_root,
                    data_root=self.data_root,
                    allowed_suffixes=IMAGE_SUFFIXES,
                )
                source, archived = source_file, False
            else:
                page = "back" if str(region.get("page") or "").lower() == "back" else "front"
                source, archived = self._resolve_page_source(context[f"{page}_image"])
            return source.path, archived

        return _combine_region_crops(
            self._render_region_crops(regions, resolve_source, outline=outline))

    def detail_crop_layout(
        self,
        session_id: int,
        result_id: int,
        detail_id: int,
        *,
        classroom: bool = False,
    ) -> list[dict[str, Any]] | None:
        """裁剪图每段在原页中的窗口与在成品裁剪图中的位置（比例）。

        只取页面尺寸表头，不解码整图；供步骤框映射使用。
        """
        if classroom:
            require_original_pages(self.data_root, session_id)
        context = self.db.reviews.get_review_media_context(
            int(session_id),
            int(result_id),
            int(detail_id),
        )
        if context is None:
            return None
        regions = self._find_regions(
            int(session_id),
            str(context.get("question_id") or ""),
            student_id=context.get("student_id") if classroom else None,
        )
        if not regions:
            return None
        # An imported per-student source has no matching template identity geometry.
        if classroom and any(region.get("source_key") for region in regions):
            return None
        size_by_page: dict[str, tuple[int, int]] = {}
        for region in regions:
            page = "back" if str(region.get("page") or "").lower() == "back" else "front"
            if page in size_by_page:
                continue
            try:
                source = self._resolve_page_source(context[f"{page}_image"])[0]
                with Image.open(source.path) as opened:
                    size_by_page[page] = opened.size
            except (
                KeyError,
                OSError,
                UnidentifiedImageError,
                ControlledFileError,
                ReviewMediaNotFound,
            ):
                return None
        segments = self._crop_layout_segments(regions, size_by_page.get)
        if classroom and segments:
            identities = self._regions_with_template_sizes(int(session_id))
            for segment in segments:
                page = segment["page"]
                width, height = size_by_page[page]
                # Name/number headers can be present even on templates without identity boxes.
                masks = [{"page": page, "x": 0, "y": 0, "w": 1, "h": .18}]
                for region in identities:
                    if str(region.get("page") or "front").lower() != page:
                        continue
                    key = _region_question_id(region).casefold()
                    if key not in {"__student_name__", "student_name", "name", "姓名", "姓名区域",
                                   "student_id", "student_code", "student_number", "barcode", "qr_code",
                                   "学号", "考号", "准考证号", "座号", "条形码", "二维码"}:
                        continue
                    left, top, right, bottom = scaled_region_bbox(region, width, height)
                    masks.append(dict(page=page, x=left / width, y=top / height,
                                      w=(right - left) / width, h=(bottom - top) / height))
                segment["identity_masks"] = masks
        return segments

    def preflight_crop_layout(
        self,
        session_id: int,
        question_id: str,
        *,
        source_region_id: int | None = None,
        front_source: Path | None,
        back_source: Path | None,
    ) -> list[dict[str, Any]] | None:
        """preflight 裁剪图的分段布局，与 render_preflight_crop 同一几何。"""
        regions = self._find_regions(
            int(session_id),
            str(question_id or "").strip(),
            source_region_id=source_region_id,
        )
        if not regions:
            return None
        size_by_page: dict[str, tuple[int, int]] = {}
        for page, source in (("front", front_source), ("back", back_source)):
            if source is None:
                continue
            try:
                with Image.open(source) as opened:
                    size_by_page[page] = opened.size
            except (OSError, UnidentifiedImageError):
                return None
        return self._crop_layout_segments(
            regions,
            lambda page: size_by_page.get(page),
        )

    @staticmethod
    def _crop_layout_segments(
        regions: list[dict[str, Any]],
        size_for: Any,
    ) -> list[dict[str, Any]] | None:
        segments: list[dict[str, Any]] = []
        sizes: list[tuple[int, int]] = []
        for region in regions:
            page = "back" if str(region.get("page") or "").lower() == "back" else "front"
            size = size_for(page)
            if size is None:
                return None
            img_w, img_h = size
            if img_w <= 0 or img_h <= 0:
                return None
            left, top, right, bottom = _crop_window(region, img_w, img_h)
            segments.append(
                {
                    "page": page,
                    "x": round(left / img_w, 6),
                    "y": round(top / img_h, 6),
                    "w": round((right - left) / img_w, 6),
                    "h": round((bottom - top) / img_h, 6),
                }
            )
            sizes.append((right - left, bottom - top))
        if len(segments) == 1:
            segments[0].update({"left": 0.0, "top": 0.0, "width": 1.0, "height": 1.0})
            return segments
        combined_w = max(w for w, _ in sizes)
        font_size = max(18, min(32, combined_w // 45))
        label_height = font_size + 18
        combined_h = sum(h + label_height for _, h in sizes)
        offset = 0
        for segment, (seg_w, seg_h) in zip(segments, sizes):
            segment.update(
                {
                    "left": round((combined_w - seg_w) / 2 / combined_w, 6),
                    "top": round((offset + label_height) / combined_h, 6),
                    "width": round(seg_w / combined_w, 6),
                    "height": round(seg_h / combined_h, 6),
                }
            )
            offset += seg_h + label_height
        return segments

    def render_preflight_crop(
        self,
        session_id: int,
        question_id: str,
        *,
        source_region_id: int | None = None,
        front_source: Path,
        back_source: Path | None,
        outline: bool = True,
    ) -> bytes:
        """Render all areas of one teacher-grading question before AI results."""
        require_original_pages(self.data_root, session_id)

        regions = self._find_regions(
            int(session_id),
            str(question_id or "").strip(),
            source_region_id=source_region_id,
        )
        if not regions:
            raise ReviewMediaNotFound("Review media resource was not found.")
        from backend.files.page_archive import archived_page_path

        sources = {"front": front_source, "back": back_source}

        def resolve_source(region: dict[str, Any]) -> tuple[Path, bool]:
            source = sources.get(_region_source_key(region))
            if source is None:
                raise ReviewMediaNotFound("Review media resource was not found.")
            return Path(source), archived_page_path(self.data_root, source) is not None

        return _combine_region_crops(
            self._render_region_crops(regions, resolve_source, outline=outline))

    def _render_region_crops(
        self,
        regions: list[dict[str, Any]],
        resolve_source: Callable[[dict[str, Any]], tuple[Path, bool]],
        *,
        outline: bool = True,
    ) -> list[tuple[str, bytes]]:
        """Read one page at a time while retaining the original segment order."""
        by_page: dict[str, list[int]] = {}
        for index, region in enumerate(regions):
            page = _region_source_key(region)
            by_page.setdefault(page, []).append(index)
        crops: list[tuple[int, str, bytes]] = []
        for page, indexes in by_page.items():
            path, archived = resolve_source(regions[indexes[0]])
            rendered = self._render_source_crops(
                path, [regions[index] for index in indexes], page,
                use_cache=self.enable_crop_cache and not archived, outline=outline,
            )
            crops.extend((index, page, payload) for index, payload in zip(indexes, rendered, strict=True))
        crops.sort(key=lambda item: item[0])
        return [(page, crop) for _index, page, crop in crops]

    def _render_source_crops(
        self, path: Path, regions: list[dict[str, Any]], page: str, *, use_cache: bool, outline: bool,
    ) -> list[bytes]:
        try:
            with path.open("rb") as source:
                original = os.fstat(source.fileno()) if use_cache else None
                digest = hashlib.file_digest(source, "sha256").hexdigest() if use_cache else None
                # Keep at most one decoded cacheable page alive per cache directory.
                lock = self._crop_cache.lock if use_cache else nullcontext()
                with lock, ExitStack() as images:
                    image = None

                    def render(region: dict[str, Any]) -> bytes:
                        nonlocal image
                        if image is None:
                            source.seek(0)
                            image = images.enter_context(closing(Image.open(source)))
                            image.load()
                            if original is not None:
                                current = os.fstat(source.fileno())
                                if (current.st_size, current.st_mtime_ns, current.st_ctime_ns) != (
                                    original.st_size, original.st_mtime_ns, original.st_ctime_ns,
                                ):
                                    raise ReviewMediaUnreadable("Review media resource changed during reading.")
                        return _render_crop_from_image(image, region, outline=outline)

                    if digest is None:
                        return [render(region) for region in regions]
                    self._prepare_crop_cache()
                    return [self._cached_crop(digest, region, page, render, outline=outline) for region in regions]
        except (OSError, UnidentifiedImageError) as exc:
            raise ReviewMediaUnreadable("Review media resource could not be decoded.") from exc

    def _cached_crop(
        self, source_digest: str, region: dict[str, Any], page: str,
        render: Callable[[dict[str, Any]], bytes],
        *, outline: bool = True,
    ) -> bytes:
        cache_key = _crop_cache_key(source_digest, region, page, outline)
        cache_path = self.crop_cache_dir / f"{cache_key}.jpg"
        cached = _read_valid_jpeg(cache_path)
        if cached is not None:
            return cached
        rendered = render(region)
        self._publish_crop_cache(cache_path, rendered)
        return rendered

    def clear_detail_crop_cache(self) -> int:
        """Remove only rebuildable review crop derivatives."""
        from backend.files.storage_ledger import track_storage_files
        with track_storage_files(self.crop_cache_dir):
            with self._crop_cache.lock:
                self._crop_cache.bytes_used = None
                if not self.crop_cache_dir.exists():
                    return 0
                removed = 0
                for path in self.crop_cache_dir.iterdir():
                    if path.is_file() and (
                        path.suffix.lower() == ".jpg" or path.name.endswith(".tmp")
                    ):
                        try:
                            path.unlink()
                        except FileNotFoundError:
                            continue
                        removed += 1
                return removed

    def _prepare_crop_cache(self) -> None:
        """Repair bounded derivative-cache state once per process start."""
        if self._crop_cache.prepared:
            return
        if self.crop_cache_dir.exists():
            try:
                candidates = tuple(self.crop_cache_dir.iterdir())
            except OSError:
                candidates = ()
            for path in candidates:
                if path.is_file() and path.name.endswith(".tmp"):
                    try:
                        from backend.files.storage_ledger import track_storage_files
                        with track_storage_files(path):
                            path.unlink()
                    except OSError:
                        pass
        self._refresh_crop_cache_size(max_bytes=self.max_crop_cache_bytes)
        self._crop_cache.prepared = True

    def _refresh_crop_cache_size(self, *, max_bytes: int, keep: Path | None = None) -> None:
        state = self._crop_cache
        state.bytes_used = _trim_cache(self.crop_cache_dir, max_bytes=max_bytes, keep=keep)
        state.directory_revision = _crop_cache_revision(self.crop_cache_dir)

    def _publish_crop_cache(self, cache_path: Path, payload: bytes) -> None:
        from backend.files.storage_ledger import track_storage_files
        if len(payload) > self.max_crop_cache_bytes:
            return
        state = self._crop_cache
        revision = _crop_cache_revision(self.crop_cache_dir)
        if state.bytes_used is None or state.directory_revision != revision:
            self._refresh_crop_cache_size(max_bytes=self.max_crop_cache_bytes)
        with track_storage_files(cache_path) as storage_temporary:
            temp_path = cache_path.with_name(
                f".{cache_path.stem}.{uuid4().hex}.tmp"
            )
            storage_temporary.append(temp_path)
            try:
                try:
                    previous_size = cache_path.stat().st_size
                except FileNotFoundError:
                    previous_size = 0
                self.crop_cache_dir.mkdir(parents=True, exist_ok=True)
                temp_path.write_bytes(payload)
                os.replace(temp_path, cache_path)
            except OSError:
                state.bytes_used = None
                return
            finally:
                try:
                    temp_path.unlink(missing_ok=True)
                except OSError:
                    pass
            if state.bytes_used is not None:
                state.bytes_used += len(payload) - previous_size
            if state.bytes_used is None or state.bytes_used > self.max_crop_cache_bytes:
                # Reclaim a batch so subsequent writes can use the byte count.
                trim_target = max(len(payload), self.max_crop_cache_bytes * 9 // 10)
                self._refresh_crop_cache_size(max_bytes=trim_target, keep=cache_path)
            else:
                state.directory_revision = _crop_cache_revision(self.crop_cache_dir)

    def _find_regions(
        self,
        session_id: int,
        question_id: str,
        *,
        source_region_id: int | None = None,
        student_id: int | None = None,
    ) -> list[dict[str, Any]]:
        regions = sorted(
            self._regions_with_template_sizes(session_id),
            key=lambda region: (
                str(region.get("page") or "front").lower() == "back",
                int(region.get("region_order") or 0),
                float(region.get("y") or 0),
                float(region.get("x") or 0),
            ),
        )
        if not regions:
            regions = self._import_page_regions(session_id, student_id)

        if source_region_id is not None:
            try:
                requested_region_id = int(source_region_id)
            except (TypeError, ValueError):
                return []
            if requested_region_id <= 0:
                return []
            selected = next(
                (region for region in regions if int(region.get("id") or 0) == requested_region_id),
                None,
            )
            if selected is None:
                return []
            if not (
                _region_matches_question(selected, question_id)
                or _is_unique_child_for_parent(regions, selected, question_id)
            ):
                return []
            selected_identity = question_id_coordinates(_region_question_id(selected))
            if selected_identity is not None:
                return [
                    region for region in regions
                    if question_id_coordinates(_region_question_id(region)) == selected_identity
                ]
            return [
                region for region in regions
                if _region_question_id(region) == _region_question_id(selected)
            ]

        requested_identity = question_id_coordinates(question_id)
        if requested_identity is not None:
            exact = [
                region for region in regions
                if question_id_coordinates(_region_question_id(region)) == requested_identity
            ]
            if exact:
                return exact

            requested_parent, requested_part = requested_identity
            if requested_part is not None:
                return [
                    region for region in regions
                    if question_id_coordinates(_region_question_id(region)) == (requested_parent, None)
                ]
            else:
                child_regions = [
                    region
                    for region in regions
                    if (
                        (identity := question_id_coordinates(
                            _region_question_id(region)
                        ))
                        is not None
                        and identity[0] == requested_parent
                        and identity[1] is not None
                    )
                ]
                child_identities = {
                    question_id_coordinates(_region_question_id(region))
                    for region in child_regions
                }
                if len(child_identities) == 1:
                    return child_regions
            return []

        normalized_question_id = str(question_id or "").strip()
        exact_values = {
            normalized_question_id,
            (
                normalized_question_id[1:]
                if normalized_question_id.upper().startswith("Q")
                else f"Q{normalized_question_id}"
            ),
        }
        return [region for region in regions if _region_question_id(region) in exact_values]

    def _regions_with_template_sizes(self, session_id: int) -> list[dict[str, Any]]:
        regions = [dict(region) for region in self.db.templates.list_answer_regions(session_id)]
        template = self.db.templates.get_session_template(session_id)
        if not template:
            return regions

        page_sizes: dict[str, tuple[int, int]] = {}
        for page in ("front", "back"):
            try:
                template_file = resolve_controlled_file(
                    template.get(f"{page}_template_path"),
                    root=self.templates_dir,
                    data_root=self.data_root,
                    allowed_suffixes=IMAGE_SUFFIXES,
                )
                with Image.open(template_file.path) as image:
                    page_sizes[page] = (int(image.width), int(image.height))
            except (ControlledFileError, OSError, UnidentifiedImageError):
                continue
        return attach_region_source_image_sizes(regions, page_sizes)

    def _import_page_regions(
        self,
        session_id: int,
        student_id: int | None,
    ) -> list[dict[str, Any]]:
        """成绩导入场次：每张答题卡页的 regions_json 本身就是判题区。"""
        from backend.score_import.diagnosis_repository import ImportDiagnosisRepository

        rows = ImportDiagnosisRepository(self.db.db_path).pages(
            int(session_id), int(student_id or 0),
        )
        regions: list[dict[str, Any]] = []
        for row in rows:
            entries = row.get("regions")
            if not isinstance(entries, list):
                continue
            for index, entry in enumerate(entries):
                if not isinstance(entry, dict):
                    continue
                regions.append({
                    "page": "front",
                    "region_order": int(row.get("page_number") or 0) * 100 + index,
                    "x": entry.get("x"), "y": entry.get("y"),
                    "w": entry.get("w"), "h": entry.get("h"),
                    "mapped_question_id": str(entry.get("question_id") or ""),
                    "source_key": f"card:{row['id']}",
                    "source_path": str(row["image_path"]),
                    "source_width": int(row.get("width") or 0),
                    "source_height": int(row.get("height") or 0),
                })
        regions.sort(key=lambda r: (float(r["y"] or 0), float(r["x"] or 0), r["region_order"]))
        return regions


def _region_source_key(region: dict[str, Any]) -> str:
    if region.get("source_key"):
        return str(region["source_key"])
    return "back" if str(region.get("page") or "").lower() == "back" else "front"


def _region_question_id(region: dict[str, Any]) -> str:
    return str(
        region.get("mapped_question_id")
        or region.get("detected_question_id")
        or ""
    ).strip()


def _region_matches_question(
    region: dict[str, Any],
    question_id: str,
) -> bool:
    requested = question_id_coordinates(question_id)
    mapped = question_id_coordinates(_region_question_id(region))
    if requested is not None and mapped is not None:
        if requested == mapped:
            return True
        requested_parent, requested_part = requested
        mapped_parent, mapped_part = mapped
        return (
            requested_parent == mapped_parent
            and requested_part is not None
            and mapped_part is None
        )

    normalized_question_id = str(question_id or "").strip()
    exact_values = {
        normalized_question_id,
        (
            normalized_question_id[1:]
            if normalized_question_id.upper().startswith("Q")
            else f"Q{normalized_question_id}"
        ),
    }
    return _region_question_id(region) in exact_values


def _is_unique_child_for_parent(
    regions: list[dict[str, Any]],
    selected_region: dict[str, Any],
    question_id: str,
) -> bool:
    requested = question_id_coordinates(question_id)
    selected = question_id_coordinates(
        _region_question_id(selected_region)
    )
    if (
        requested is None
        or selected is None
        or requested[1] is not None
        or selected[0] != requested[0]
        or selected[1] is None
    ):
        return False
    child_regions = [
        region
        for region in regions
        if (
            (identity := question_id_coordinates(
                _region_question_id(region)
            ))
            is not None
            and identity[0] == requested[0]
            and identity[1] is not None
        )
    ]
    return (
        {question_id_coordinates(_region_question_id(region)) for region in child_regions} == {selected}
        and any(
            int(region.get("id") or 0) == int(selected_region.get("id") or 0)
            for region in child_regions
        )
    )


def _cache_state(cache_dir: Path) -> _CropCacheState:
    key = Path(cache_dir).resolve()
    with _CACHE_LOCKS_GUARD:
        state = _CACHE_STATES.get(key)
        if state is None:
            state = _CACHE_STATES[key] = _CropCacheState()
        return state


def _crop_cache_revision(cache_dir: Path) -> tuple[int, int] | None:
    try:
        info = cache_dir.stat()
        return info.st_ino, info.st_mtime_ns
    except OSError:
        return None


def _crop_cache_key(
    source_digest: str,
    region: dict[str, Any],
    page: str,
    outline: bool = True,
) -> str:
    geometry = json.dumps(
        {
            "page": page,
            "region": region,
            **({"outline": False} if not outline else {}),
            "render_version": _CROP_RENDER_VERSION,
        },
        ensure_ascii=True,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )
    return hashlib.sha256(
        source_digest.encode("ascii") + b"\0" + geometry.encode("utf-8")
    ).hexdigest()


def _read_valid_jpeg(path: Path) -> bytes | None:
    try:
        payload = path.read_bytes()
        with Image.open(BytesIO(payload)) as image:
            if image.format != "JPEG":
                return None
            image.verify()
        return payload
    except (FileNotFoundError, OSError, UnidentifiedImageError):
        return None


def _crop_window(
    region: dict[str, Any],
    image_width: int,
    image_height: int,
) -> tuple[int, int, int, int]:
    """裁剪图实际覆盖的页面像素窗口（区域框 + 边距 + 边界裁剪）。"""
    x, y, region_right, region_bottom = scaled_region_bbox(
        region,
        image_width,
        image_height,
    )
    pad = max(18, min(image_width, image_height) // 70)
    left = max(0, x - pad)
    top = max(0, y - pad)
    right = min(image_width, region_right + pad)
    bottom = min(image_height, region_bottom + pad)
    return left, top, right, bottom


def _render_crop_from_image(
    image: Image.Image,
    region: dict[str, Any],
    *,
    outline: bool = True,
) -> bytes:
    x, y, region_right, region_bottom = scaled_region_bbox(
        region,
        image.width,
        image.height,
    )
    left, top, right, bottom = _crop_window(region, image.width, image.height)
    crop = image.crop((left, top, right, bottom))
    try:
        if crop.mode != "RGB":
            converted = crop.convert("RGB")
            crop.close()
            crop = converted
        if outline:
            draw = ImageDraw.Draw(crop)
            line_width = max(3, crop.width // 220)
            draw.rectangle(
                [
                    x - left,
                    y - top,
                    min(crop.width - 1, region_right - left),
                    min(crop.height - 1, region_bottom - top),
                ],
                outline=(220, 38, 38),
                width=line_width,
            )
        output = BytesIO()
        crop.save(output, format="JPEG", quality=90)
        return output.getvalue()
    finally:
        crop.close()


def _combine_region_crops(crops: list[tuple[str, bytes]]) -> bytes:
    if len(crops) == 1:
        return crops[0][1]
    sizes = []
    for _page, payload in crops:
        with Image.open(BytesIO(payload)) as source:
            sizes.append(source.size)
    width = max(crop_width for crop_width, _height in sizes)
    font_size = max(18, min(32, width // 45))
    label_height = font_size + 18
    height = sum(crop_height + label_height for _width, crop_height in sizes)
    with closing(Image.new("RGB", (width, height), "white")) as combined:
        draw = ImageDraw.Draw(combined)
        font = _load_font(font_size)
        top = 0
        for index, (page, payload) in enumerate(crops, start=1):
            draw.rectangle((0, top, width, top + label_height), fill=(241, 245, 249))
            draw.text(
                (10, top + 7),
                f"作答区域 {index} · {'反面' if page == 'back' else '正面'}",
                font=font,
                fill=(51, 65, 85),
            )
            with closing(Image.open(BytesIO(payload))) as image:
                combined.paste(image, ((width - image.width) // 2, top + label_height))
                top += image.height + label_height
        output = BytesIO()
        combined.save(output, format="JPEG", quality=90)
        return output.getvalue()


def _trim_cache(cache_dir: Path, *, max_bytes: int, keep: Path | None) -> int | None:
    entries: list[tuple[int, str, int]] = []
    total = 0
    try:
        with os.scandir(cache_dir) as candidates:
            for entry in candidates:
                if not entry.name.lower().endswith(".jpg"):
                    continue
                try:
                    if not entry.is_file(follow_symlinks=False):
                        continue
                    info = entry.stat(follow_symlinks=False)
                except FileNotFoundError:
                    continue
                total += info.st_size
                entries.append((info.st_mtime_ns, entry.name, info.st_size))
    except FileNotFoundError:
        return 0
    except OSError:
        return None
    if total <= max_bytes:
        return total
    from backend.files.storage_ledger import track_storage_files
    for _modified, name, size in sorted(entries):
        path = cache_dir / name
        if path == keep:
            continue
        try:
            with track_storage_files(path):
                path.unlink(missing_ok=True)
        except OSError:
            continue
        total -= int(size)
        if total <= max_bytes:
            break
    return total
