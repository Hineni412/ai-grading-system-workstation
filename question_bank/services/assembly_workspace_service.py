from __future__ import annotations

import json
import os
import re
import tempfile
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path
from uuid import uuid4

from backend.file_access import (
    ControlledFileExpired,
    ControlledFileForbidden,
    ControlledFileTypeError,
    ResolvedFile,
    resolve_controlled_file,
)
from question_bank.services.assembly_basket_state import normalize_question_ids

MAX_ASSEMBLY_QUESTIONS = 500
_LAYOUT_MODES = frozenset({"sequential", "grouped_by_type", "sections"})
_PREVIEW_MODES = frozenset({"student", "teacher"})
_SECTION_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


class AssemblyDraftConflict(RuntimeError):
    def __init__(self, current_revision: str) -> None:
        super().__init__("Assembly draft has changed")
        self.current_revision = current_revision


class AssemblyRecordFileExpired(FileNotFoundError):
    pass


class AssemblyRecordFileForbidden(PermissionError):
    pass


class AssemblyRecordFileTypeError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class AssemblySection:
    id: str
    title: str
    question_ids: tuple[int, ...]

    def to_payload(self) -> dict[str, object]:
        return {
            "id": self.id,
            "title": self.title,
            "question_ids": list(self.question_ids),
        }


@dataclass(frozen=True, slots=True)
class AssemblyDraft:
    basket_ids: tuple[int, ...]
    order_ids: tuple[int, ...]
    sections: tuple[AssemblySection, ...]
    title: str
    header_text: str
    include_answer: bool
    layout_mode: str
    preview_mode: str
    revision: str
    practice_rules: dict | None = None
    assembly_context: dict | None = None
    print_layout: dict | None = None

    def to_payload(self) -> dict[str, object]:
        return {
            "schema_version": 2,
            "revision": self.revision,
            "basket_ids": list(self.basket_ids),
            "order_ids": list(self.order_ids),
            "sections": [section.to_payload() for section in self.sections],
            "title": self.title,
            "header_text": self.header_text,
            "include_answer": self.include_answer,
            "layout_mode": self.layout_mode,
            "preview_mode": self.preview_mode,
            **({"practice_rules": self.practice_rules} if self.practice_rules else {}),
            **({"assembly_context": self.assembly_context} if self.assembly_context is not None else {}),
            **({"print_layout": self.print_layout} if self.print_layout is not None else {}),
        }


@dataclass(frozen=True, slots=True)
class AssemblyRecord:
    id: str
    title: str
    question_ids: tuple[int, ...]
    order_ids: tuple[int, ...]
    sections: tuple[AssemblySection, ...]
    output_path: str
    export_format: str
    filename: str
    include_answer: bool
    created_at: str
    question_count: int
    question_type_summary: dict[str, int]
    # 组卷来源：None=人工组卷，"ai"=AI 组卷；旧记录缺字段按 None 处理。
    source: str | None = None

    def to_payload(self) -> dict[str, object]:
        return {
            "id": self.id,
            "title": self.title,
            "question_ids": list(self.question_ids),
            "order_ids": list(self.order_ids),
            "sections": [section.to_payload() for section in self.sections],
            "output_path": self.output_path,
            "export_format": self.export_format,
            "filename": self.filename,
            "include_answer": self.include_answer,
            "created_at": self.created_at,
            "question_count": self.question_count,
            "question_type_summary": dict(self.question_type_summary),
            "source": self.source,
        }

    def to_public_payload(self) -> dict[str, object]:
        return {
            "id": self.id,
            "title": self.title,
            "question_ids": list(self.question_ids),
            "order_ids": list(self.order_ids),
            "sections": [section.to_payload() for section in self.sections],
            "export_format": self.export_format,
            "filename": self.filename,
            "include_answer": self.include_answer,
            "created_at": self.created_at,
            "question_count": self.question_count,
            "question_type_summary": dict(self.question_type_summary),
            "source": self.source,
        }


@dataclass(frozen=True, slots=True)
class AssemblyRecordCreate:
    title: str
    draft: AssemblyDraft
    output_path: str | Path
    export_format: str
    question_type_summary: Mapping[str, int] | None = None
    created_at: str | None = None
    source: str | None = None


class AssemblyWorkspaceService:
    def __init__(self, data_root: str | Path) -> None:
        self.data_root = Path(data_root)
        self.workspace_root = self.data_root / "question_bank"
        self.draft_path = self.workspace_root / "assembly_draft.json"
        self.lock_path = self.workspace_root / ".assembly-workspace.lock"
        self.records_root = self.workspace_root / "assembly_records"
        self.exports_root = self.workspace_root / "assembly_exports"

    def load_draft(self) -> AssemblyDraft:
        payload = self._read_draft_payload()
        if "revision" not in payload and self.draft_path.exists():
            payload = {**payload, "revision": str(self.draft_path.stat().st_mtime_ns)}
        return _normalize_draft(payload)

    def normalize_draft(self, draft: Mapping[str, object]) -> AssemblyDraft:
        return _normalize_draft(draft)

    def paper_copies(self, *, save_revision: str | None = None, remove: str | None = None) -> dict:
        """Named print drafts contain references only. Never replace the active basket here."""
        path = self.workspace_root / "assembly_paper_copies.json"
        if not path.exists() and save_revision is None:
            return {}
        self.workspace_root.mkdir(parents=True, exist_ok=True)
        with _exclusive_file_lock(self.lock_path):
            copies = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
            if save_revision is not None:
                current = self.load_draft()
                if current.revision != save_revision:
                    raise AssemblyDraftConflict(current.revision)
                payload = current.to_payload()
                if not any(item["revision"] == current.revision for item in copies.values()):
                    copies[uuid4().hex] = payload
                    _atomic_write_json(path, copies)
            elif remove in copies:
                del copies[remove]
                _atomic_write_json(path, copies)
            return copies

    def save_draft(
        self,
        *,
        expected_revision: str,
        draft: Mapping[str, object],
    ) -> AssemblyDraft:
        normalized = _normalize_draft(draft)
        self.workspace_root.mkdir(parents=True, exist_ok=True)
        with _exclusive_file_lock(self.lock_path):
            current = self.load_draft()
            if {**normalized.to_payload(), "revision": current.revision} == current.to_payload():
                return current
            if str(expected_revision) != current.revision:
                raise AssemblyDraftConflict(current.revision)
            normalized = replace(normalized, revision=str(int(current.revision) + 1))
            _atomic_write_json(self.draft_path, normalized.to_payload())
        return normalized

    def add_questions(
        self,
        *,
        expected_revision: str,
        question_ids: object,
    ) -> AssemblyDraft:
        additions = normalize_question_ids(question_ids)
        self.workspace_root.mkdir(parents=True, exist_ok=True)
        with _exclusive_file_lock(self.lock_path):
            current = self.load_draft()
            if set(additions).issubset(current.basket_ids):
                return current
            if str(expected_revision) != current.revision:
                raise AssemblyDraftConflict(current.revision)
            basket = list(current.basket_ids)
            for question_id in additions:
                if question_id not in basket:
                    basket.append(question_id)
            if len(basket) > MAX_ASSEMBLY_QUESTIONS:
                raise ValueError(
                    f"Assembly basket supports at most {MAX_ASSEMBLY_QUESTIONS} questions"
                )
            next_payload = current.to_payload()
            next_payload["basket_ids"] = basket
            next_payload["order_ids"] = [*current.order_ids, *additions]
            next_payload["revision"] = str(int(current.revision) + 1)
            normalized = _normalize_draft(next_payload)
            _atomic_write_json(self.draft_path, normalized.to_payload())
        return normalized

    def clear_if_revision(self, expected_revision: str) -> bool:
        self.workspace_root.mkdir(parents=True, exist_ok=True)
        with _exclusive_file_lock(self.lock_path):
            current = self.load_draft()
            if current.revision != str(expected_revision):
                return False
            cleared = _normalize_draft({"revision": str(int(current.revision) + 1)})
            _atomic_write_json(self.draft_path, cleared.to_payload())
        return True

    def create_record(self, create: AssemblyRecordCreate) -> AssemblyRecord:
        export_format = str(create.export_format or "").strip().casefold()
        if export_format not in {"docx", "markdown", "pdf"}:
            raise ValueError("Assembly export format is not supported")
        output_path = Path(create.output_path)
        filename = output_path.name
        expected_suffix = {"docx": ".docx", "markdown": ".md", "pdf": ".pdf"}[export_format]
        if output_path.suffix.casefold() != expected_suffix:
            raise ValueError("Assembly record file type does not match export format")
        stored_path = output_path.resolve().relative_to(self.exports_root.resolve()).as_posix()
        record = AssemblyRecord(
            id=datetime.now().strftime("%Y%m%d_%H%M%S_") + uuid4().hex[:8],
            title=_clean_text(create.title, limit=120) or "未命名组卷",
            question_ids=create.draft.basket_ids,
            order_ids=create.draft.order_ids,
            sections=create.draft.sections,
            output_path=stored_path,
            export_format=export_format,
            filename=filename,
            include_answer=create.draft.include_answer,
            created_at=(
                str(create.created_at).strip()
                if create.created_at
                else datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            ),
            question_count=len(create.draft.order_ids),
            question_type_summary=_clean_summary(create.question_type_summary),
            source=_clean_source(create.source),
        )
        self.records_root.mkdir(parents=True, exist_ok=True)
        with _exclusive_file_lock(self.lock_path):
            _atomic_write_json(self._record_path(record.id), record.to_payload())
        return record

    def list_records(self, *, limit: int = 100) -> list[AssemblyRecord]:
        bounded_limit = max(1, min(int(limit), 100))
        try:
            paths = sorted(self.records_root.glob("*.json"), reverse=True)
        except OSError:
            return []
        records: list[AssemblyRecord] = []
        for path in paths:
            record = self._load_record(path)
            if record is not None:
                records.append(record)
            if len(records) >= bounded_limit:
                break
        return records

    def get_record(self, record_id: str) -> AssemblyRecord | None:
        path = self._record_path(record_id)
        return self._load_record(path)

    def delete_record(self, record_id: str) -> bool:
        path = self._record_path(record_id)
        from backend.files.storage_ledger import track_storage_files
        with _exclusive_file_lock(self.lock_path), track_storage_files(path):
            try:
                path.unlink()
            except FileNotFoundError:
                return False
        return True

    def resolve_record_file(self, record_id: str) -> ResolvedFile:
        record = self.get_record(record_id)
        if record is None or not record.output_path.strip():
            raise AssemblyRecordFileExpired("Assembly record is unavailable")
        try:
            return resolve_controlled_file(
                record.output_path,
                root=self.exports_root,
                data_root=self.data_root,
                allowed_suffixes=(".docx", ".md", ".pdf"),
            )
        except ControlledFileExpired as exc:
            raise AssemblyRecordFileExpired("Assembly export file is unavailable") from exc
        except ControlledFileForbidden as exc:
            raise AssemblyRecordFileForbidden(
                "Assembly export file is outside the allowed storage boundary"
            ) from exc
        except ControlledFileTypeError as exc:
            raise AssemblyRecordFileTypeError("Assembly export file type is not supported") from exc

    def _read_draft_payload(self) -> Mapping[str, object]:
        try:
            payload = json.loads(self.draft_path.read_text(encoding="utf-8"))
        except (FileNotFoundError, OSError, json.JSONDecodeError):
            return {}
        return payload if isinstance(payload, dict) else {}

    def _record_path(self, record_id: str) -> Path:
        safe_id = "".join(
            character
            for character in str(record_id or "")
            if character.isalnum() or character in "-_"
        )
        if not safe_id or safe_id != str(record_id or ""):
            return self.records_root / "__invalid__.json"
        return self.records_root / f"{safe_id}.json"

    def _load_record(self, path: Path) -> AssemblyRecord | None:
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (FileNotFoundError, OSError, json.JSONDecodeError):
            return None
        if not isinstance(payload, Mapping):
            return None
        question_ids = normalize_question_ids(payload.get("question_ids"))
        order_ids = [
            question_id
            for question_id in normalize_question_ids(
                payload.get("order_ids") or question_ids
            )
            if question_id in question_ids
        ]
        order_ids.extend(
            question_id for question_id in question_ids if question_id not in order_ids
        )
        sections = _normalize_sections(payload.get("sections"), order_ids)
        if sections:
            order_ids = [
                question_id
                for section in sections
                for question_id in section.question_ids
            ]
        output_path = str(payload.get("output_path") or "")
        export_format = str(payload.get("export_format") or "").strip().casefold()
        if export_format not in {"docx", "markdown", "pdf"}:
            export_format = {".md": "markdown", ".pdf": "pdf"}.get(
                Path(output_path).suffix.casefold(), "docx"
            )
        filename = _clean_text(payload.get("filename"), limit=255) or Path(output_path).name
        return AssemblyRecord(
            id=str(payload.get("id") or path.stem),
            title=_clean_text(payload.get("title"), limit=120) or "未命名组卷",
            question_ids=tuple(question_ids),
            order_ids=tuple(order_ids),
            sections=tuple(sections),
            output_path=output_path,
            export_format=export_format,
            filename=filename,
            include_answer=bool(payload.get("include_answer")),
            created_at=_clean_text(payload.get("created_at"), limit=40),
            question_count=int(payload.get("question_count") or len(order_ids)),
            question_type_summary=_clean_summary(
                payload.get("question_type_summary")
                if isinstance(payload.get("question_type_summary"), Mapping)
                else None
            ),
            source=_clean_source(payload.get("source")),
        )


def _normalize_draft(payload: Mapping[str, object]) -> AssemblyDraft:
    basket = normalize_question_ids(payload.get("basket_ids"))
    if len(basket) > MAX_ASSEMBLY_QUESTIONS:
        raise ValueError(f"Assembly basket supports at most {MAX_ASSEMBLY_QUESTIONS} questions")

    requested_order = normalize_question_ids(payload.get("order_ids"))
    ordered = [question_id for question_id in requested_order if question_id in basket]
    ordered.extend(question_id for question_id in basket if question_id not in ordered)

    sections = _normalize_sections(payload.get("sections"), ordered)
    # Custom sections stay available when a teacher switches back to free sorting.
    if sections and payload.get("layout_mode") not in ("sequential", "grouped_by_type"):
        ordered = [
            question_id
            for section in sections
            for question_id in section.question_ids
        ]

    layout_mode = str(payload.get("layout_mode") or "").strip()
    if layout_mode not in _LAYOUT_MODES:
        layout_mode = "sections" if sections else "sequential"
    if layout_mode == "sections" and not sections:
        layout_mode = "sequential"

    preview_mode = str(payload.get("preview_mode") or "").strip()
    if preview_mode not in _PREVIEW_MODES:
        preview_mode = "teacher"

    normalized_payload: dict[str, object] = {
        "schema_version": 2,
        "basket_ids": basket,
        "order_ids": ordered,
        "sections": [section.to_payload() for section in sections],
        "title": _clean_text(payload.get("title"), limit=120),
        "header_text": _clean_text(payload.get("header_text"), limit=200),
        "include_answer": bool(payload.get("include_answer", True)),
        "layout_mode": layout_mode,
        "preview_mode": preview_mode,
    }
    if payload.get("practice_rules"):
        from question_bank.recommendation.personalized import PersonalizedRecommendationConfig
        rules = payload["practice_rules"]
        config = PersonalizedRecommendationConfig(**({"purpose": "handout"} if rules is True else rules))
        normalized_payload["practice_rules"] = {key: config.to_dict()[key] for key in
            ('purpose', 'question_count', 'difficulty_max', 'max_questions_per_skill', 'max_written_questions', 'recent_activity_count')}
    if isinstance(payload.get("assembly_context"), Mapping):
        normalized_payload["assembly_context"] = dict(payload["assembly_context"])
        if not basket and payload["assembly_context"].get("title_generated"):
            normalized_payload["title"] = ""
            normalized_payload["assembly_context"] = None
    if isinstance(payload.get("print_layout"), Mapping):
        layout = dict(payload["print_layout"])
        items = layout.get("items")
        layout["items"] = {str(q): items[str(q)] for q in basket if str(q) in items} if isinstance(items, Mapping) else {}
        normalized_payload["print_layout"] = layout
    return AssemblyDraft(
        basket_ids=tuple(basket),
        order_ids=tuple(ordered),
        sections=tuple(sections),
        title=str(normalized_payload["title"]),
        header_text=str(normalized_payload["header_text"]),
        include_answer=bool(normalized_payload["include_answer"]),
        layout_mode=layout_mode,
        preview_mode=preview_mode,
        revision=str(payload.get("revision") or "0"),
        practice_rules=normalized_payload.get("practice_rules"),
        assembly_context=normalized_payload.get("assembly_context"),
        print_layout=normalized_payload.get("print_layout"),
    )


def _normalize_sections(
    raw_sections: object,
    ordered_ids: list[int],
) -> list[AssemblySection]:
    if not isinstance(raw_sections, (list, tuple)) or not raw_sections:
        return []
    allowed = set(ordered_ids)
    seen_questions: set[int] = set()
    seen_section_ids: set[str] = set()
    sections: list[AssemblySection] = []
    for index, raw in enumerate(raw_sections):
        if not isinstance(raw, Mapping):
            continue
        title = _clean_text(raw.get("title"), limit=80)
        ids = [
            question_id
            for question_id in normalize_question_ids(raw.get("question_ids"))
            if question_id in allowed and question_id not in seen_questions
        ]
        if not title:
            continue
        section_id = _clean_section_id(raw.get("id"), index, seen_section_ids)
        seen_section_ids.add(section_id)
        seen_questions.update(ids)
        sections.append(
            AssemblySection(
                id=section_id,
                title=title,
                question_ids=tuple(ids),
            )
        )

    missing = [question_id for question_id in ordered_ids if question_id not in seen_questions]
    if missing:
        section_id = _clean_section_id("unassigned", len(sections), seen_section_ids)
        sections.append(
            AssemblySection(
                id=section_id,
                title="未分节",
                question_ids=tuple(missing),
            )
        )
    return sections


def _clean_section_id(
    value: object,
    index: int,
    seen: set[str],
) -> str:
    candidate = str(value or "").strip()
    if not _SECTION_ID_PATTERN.fullmatch(candidate) or candidate in seen:
        candidate = f"section-{index + 1}"
    suffix = 2
    unique = candidate
    while unique in seen:
        unique = f"{candidate}-{suffix}"
        suffix += 1
    return unique


def _clean_text(value: object, *, limit: int) -> str:
    return str(value or "").replace("\x00", "").strip()[:limit]


def _clean_source(value: object) -> str | None:
    """来源标记只接受已定义取值；旧记录缺字段或未知取值按 None 处理。"""

    text = str(value or "").strip().casefold()
    return text if text in {"ai"} else None


def _clean_summary(value: Mapping[str, int] | None) -> dict[str, int]:
    summary: dict[str, int] = {}
    for raw_key, raw_count in (value or {}).items():
        key = _clean_text(raw_key, limit=40)
        try:
            count = int(raw_count)
        except (TypeError, ValueError):
            continue
        if key and count > 0:
            summary[key] = count
    return summary


def _atomic_write_json(path: Path, payload: Mapping[str, object]) -> None:
    from backend.files.storage_ledger import track_storage_files
    with track_storage_files(path) as storage_temporary:
        path.parent.mkdir(parents=True, exist_ok=True)
        handle = tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        )
        temporary = Path(handle.name)
        storage_temporary.append(temporary)
        try:
            with handle:
                json.dump(payload, handle, ensure_ascii=False, indent=2)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)


@contextmanager
def _exclusive_file_lock(path: Path) -> Iterator[None]:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as handle:
        handle.seek(0)
        if handle.read(1) == b"":
            handle.seek(0)
            handle.write(b"\0")
            handle.flush()
        handle.seek(0)
        if os.name == "nt":
            import msvcrt

            msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
            try:
                yield
            finally:
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


__all__ = [
    "AssemblyDraft",
    "AssemblyDraftConflict",
    "AssemblyRecord",
    "AssemblyRecordCreate",
    "AssemblyRecordFileExpired",
    "AssemblyRecordFileForbidden",
    "AssemblyRecordFileTypeError",
    "AssemblySection",
    "AssemblyWorkspaceService",
    "MAX_ASSEMBLY_QUESTIONS",
    "ResolvedAssemblyFile",
]
