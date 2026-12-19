from __future__ import annotations

import json
import re
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass, field
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from fastapi import FastAPI
from fastapi.testclient import TestClient
from openpyxl import load_workbook
from PIL import Image, ImageDraw

from backend.api.app import create_app
from backend.api.dependencies import (
    get_backups_dir,
    get_data_root,
    get_exams_dir,
    get_grading_db,
    get_job_file_service,
    get_job_manager,
    get_ops_write_service,
    get_outputs_dir,
    get_reports_dir,
    get_templates_dir,
    get_upload_config_dir,
)
from backend.files.service import JobFileService
from backend.jobs.config_generation import run_config_generation_job
from backend.jobs.default_handlers import register_default_job_handlers
from backend.jobs.manager import JobManager
from backend.jobs.scan_analysis import run_scan_analysis
from backend.jobs.store import JobStore
from backend.reporting.report import ReportGenerator
from backend.repositories.grading_database import open_grading_repositories


@dataclass
class E2EControls:
    scan_failures_remaining: int = 0
    fake_llm_calls: list[str] = field(default_factory=list)
    failed_grading_students: set[tuple[int, int]] = field(default_factory=set)
    grading_gates: dict[int, threading.Event] = field(default_factory=dict)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def record_fake_llm_call(self, call: str) -> None:
        with self._lock:
            self.fake_llm_calls.append(call)

    def begin_scanner_analysis(self) -> bool:
        with self._lock:
            if self.scan_failures_remaining <= 0:
                return False
            self.scan_failures_remaining -= 1
            return True

@dataclass(frozen=True)
class E2EPaths:
    data_root: Path
    db_path: Path
    qb_db_path: Path
    reports_dir: Path
    exams_dir: Path
    templates_dir: Path
    annotated_dir: Path
    outputs_dir: Path
    backups_dir: Path
    upload_config_dir: Path
    bootstrap_rubric: Path
    bootstrap_answer: Path
    template_front: Path
    template_back: Path
    scan_pdf: Path

    @property
    def project_root(self) -> Path:
        return self.data_root.parent

    @property
    def migration_project_root(self) -> Path:
        return Path(__file__).resolve().parents[2]


class FakeLLM:
    _BATCH_QUESTION_IDS = re.compile(
        r"^BATCH_QUESTION_IDS_JSON=(\[.*\])$",
        re.MULTILINE,
    )

    def __init__(self, controls: E2EControls) -> None:
        self.controls = controls
        self.settings = SimpleNamespace(
            config_model=None,
            ocr_model=None,
            grading_model=None,
        )

    def json_from_text(
        self,
        prompt: str,
        model: str | None = None,
        **_kwargs: Any,
    ) -> dict[str, Any]:
        del model
        if "SCORE_QUESTION_IDS_JSON=" in prompt:
            self.controls.record_fake_llm_call("score_allocation")
            return _fake_score_allocation()
        match = self._BATCH_QUESTION_IDS.search(prompt)
        if match is None:
            raise AssertionError("unexpected synthetic config-generation prompt")
        question_ids = json.loads(match.group(1))
        if (
            not isinstance(question_ids, list)
            or not question_ids
            or any(
                not isinstance(question_id, str)
                or re.fullmatch(r"Q\d+", question_id) is None
                for question_id in question_ids
            )
        ):
            raise AssertionError("unexpected synthetic config-generation question ids")
        for question_id in question_ids:
            self.controls.record_fake_llm_call(f"question:{question_id}")
        payloads = [_fake_single_question_payload(question_id) for question_id in question_ids]
        return {
            "rubric": {
                "questions": [
                    question
                    for payload in payloads
                    for question in payload["rubric"]["questions"]
                ]
            },
            "answer_key": {
                "questions": [
                    question
                    for payload in payloads
                    for question in payload["answer_key"]["questions"]
                ]
            },
        }

    def json_from_text_once(
        self,
        prompt: str,
        model: str | None = None,
        **kwargs: Any,
    ) -> dict[str, Any]:
        return self.json_from_text(prompt, model=model, **kwargs)

    def json_from_images(
        self,
        prompt: str,
        _images: list[bytes],
        model: str | None = None,
        **kwargs: Any,
    ) -> dict[str, Any]:
        return self.json_from_text(prompt, model=model, **kwargs)

    def json_from_images_once(self, prompt: str, images: list[bytes], **kwargs: Any) -> dict:
        """Replace only the remote reply; request building and scoring stay real."""
        if "QUESTION_PAYLOAD_JSON:\n" not in prompt:
            return self.json_from_images(prompt, images, **kwargs)
        payload = json.loads(prompt.split("QUESTION_PAYLOAD_JSON:\n", 1)[1])
        manifest = json.JSONDecoder().raw_decode(
            kwargs["dynamic_prompt"].split("【本批次清单 (BATCH_MANIFEST_JSON)】：\n", 1)[1]
        )[0]
        session_id = int(manifest["session_id"])
        entry = manifest["items"][0]
        student_id = int(entry["student_id"])
        question_id = payload["question_id"]
        self.controls.record_fake_llm_call(f"grading:{session_id}:{student_id}:{question_id}")
        gate = self.controls.grading_gates.get(session_id)
        if gate is not None and not gate.wait(30):
            raise TimeoutError("TEST model reply was not released")
        if (session_id, student_id) in self.controls.failed_grading_students:
            raise OSError("TEST model transport failure")
        scores = (12, 17, 17, 16, 16, 7) if student_id == 1 else (10, 12, 12, 12, 11, 13)
        score = scores[int(question_id[1:]) - 1]
        return {"question_id": question_id, "items": [{
            "paper_key": entry["paper_key"], "student_id": student_id,
            "grading_details": [{"question_id": entry["target_detail_question_ids"][0], "score_awarded": score,
                "observed_answer": "TEST visible working and answer",
                "deduction_reason": "TEST teacher review" if student_id == 1 and question_id == "Q1" else "TEST grading",
                "confidence_score": 50 if student_id == 1 and question_id == "Q1" else 100}],
        }]}


class SyntheticOCR:
    """Fixed recognizer output for synthetic grey pages; matching stays real."""

    name_prefix = ""

    def __call__(self, image):
        return [], 0.0

    def character_columns(self, characters):
        self.characters = list(characters)
        return {character: index for index, character in enumerate(self.characters)}

    def line_probabilities(self, image, columns, *, detect=True):
        import numpy as np

        if list(columns) == [0]:
            return [("", 0.0, np.ones((1, 1)))]
        name = "Synthetic Student A" if np.median(image) < 216 else "Synthetic Student B"
        recognized = self.name_prefix + name
        probabilities = np.full((len(recognized) * 2 + 1, len(self.characters)), 1e-8)
        probabilities[:, 0] = 0.99
        for index, character in enumerate(recognized):
            probabilities[index * 2 + 1, 0] = 1e-8
            probabilities[index * 2 + 1, self.characters.index(character)] = 0.99
        return [(recognized, 0.99, probabilities), ("", 0.0, probabilities)]


def _fake_single_question_payload(question_id: str) -> dict[str, Any]:
    part_id = question_id
    step_id = "S1"
    return {
        "rubric": {
            "questions": [
                {
                    "question_id": question_id,
                    "question_type": "comprehensive",
                    "max_score": 1,
                    "parts": [
                        {
                            "part_id": part_id,
                            "part_score": 1,
                            "response_mode": "short_answer_points",
                            "visual_requirements": [],
                            "steps": [
                                {
                                    "step_id": step_id,
                                    "step_score": 1,
                                    "core_goal": "synthetic answer",
                                    "required_elements": ["synthetic evidence"],
                                    "allow_alternative_methods": True,
                                }
                            ],
                        }
                    ],
                }
            ]
        },
        "answer_key": {
            "questions": [
                {
                    "question_id": question_id,
                    "canonical_answer": f"synthetic answer {question_id}",
                    "accepted_forms": [f"synthetic answer {question_id}"],
                    "method_variants": [],
                    "parts": [
                        {
                            "part_id": part_id,
                            "answer": f"synthetic answer {question_id}",
                            "accepted_forms": [],
                            "analysis": "synthetic analysis",
                            "step_milestones": ["synthetic evidence"],
                        }
                    ],
                }
            ]
        },
    }


def _fake_score_allocation() -> dict[str, Any]:
    question_scores = []
    for index, score in enumerate([17, 17, 17, 17, 17, 15], start=1):
        question_id = f"Q{index}"
        part_id = question_id
        question_scores.append(
            {
                "question_id": question_id,
                "max_score": score,
                "parts": [
                    {
                        "part_id": part_id,
                        "part_score": score,
                        "steps": [
                            {
                                "step_id": "S1",
                                "step_score": score,
                            }
                        ],
                    }
                ],
            }
        )
    return {"question_scores": question_scores}


def make_scan_runner(controls: E2EControls):
    def scan_runner(**kwargs: Any) -> dict[str, object]:
        if controls.begin_scanner_analysis():
            raise RuntimeError("synthetic scan failure")
        return run_scan_analysis(**kwargs)
    return scan_runner


def _iter_strings(value: Any) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for key, item in value.items():
            yield from _iter_strings(key)
            yield from _iter_strings(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _iter_strings(item)


class ApiE2EHarness:
    TERMINAL = frozenset({"succeeded", "failed", "cancelled"})

    def __init__(
        self,
        client: TestClient,
        db: Any,
        manager: Any,
        paths: E2EPaths,
        controls: E2EControls,
    ) -> None:
        self.client = client
        self.db = db
        self.manager = manager
        self.paths = paths
        self.controls = controls

    def poll_job(
        self,
        job_id: int,
        expected_status: str,
        timeout: float = 5.0,
    ) -> dict[str, Any]:
        deadline = time.monotonic() + timeout
        last: dict[str, Any] = {}
        while time.monotonic() < deadline:
            response = self.client.get(f"/api/jobs/{job_id}")
            assert response.status_code == 200
            last = response.json()
            for value in _iter_strings(last):
                assert "api_key" not in value.casefold(), (
                    "job response exposed an API key field or value"
                )
            if last["status"] in self.TERMINAL:
                assert last["status"] == expected_status, last
                return last
            time.sleep(0.01)
        raise AssertionError(f"job {job_id} did not reach a terminal state: {last}")

    def create_configured_session(self, *, upload: bool = True, name: str = "Synthetic E2E Exam") -> int:
        created = self.client.post(
            "/api/sessions",
            json={
                "name": name,
                "rubric_path": str(self.paths.bootstrap_rubric),
                "answer_key_path": str(self.paths.bootstrap_answer),
            },
        )
        assert created.status_code == 201, created.text
        session_id = int(created.json()["id"])

        configured = self.client.put(
            f"/api/sessions/{session_id}/config",
            json=self.config_payload(),
        )
        assert configured.status_code == 200, configured.json()

        committed = self.bind_and_commit_template(session_id)
        snapshots = list(
            (
                self.paths.templates_dir / f"session_{session_id}"
            ).glob("regions_confirmed_*.json")
        )
        assert len(snapshots) == 1
        snapshot_path = snapshots[0]
        assert snapshot_path.is_file()
        snapshot_path.resolve().relative_to(
            (self.paths.templates_dir / f"session_{session_id}").resolve()
        )
        assert committed == {
            "committed": True,
            "snapshot_pending": False,
            "issues": [],
            "region_count": 6,
            "error": None,
        }

        if upload:
            self.upload_scans(session_id)
        return session_id

    def upload_scans(self, session_id: int, content: bytes | None = None) -> dict:
        if content is None:
            content = self.paths.scan_pdf.read_bytes()
        response = self.client.post(f"/api/sessions/{session_id}/scan-uploads", content=content,
            headers={"content-type": "application/pdf", "x-upload-filename": "TEST-class-scans.pdf"})
        assert response.status_code == 201, response.text
        batch = self.client.get(f"/api/sessions/{session_id}/grading-workspace").json()["upload_batch"]
        frozen = self.client.post(f"/api/sessions/{session_id}/scan-uploads/freeze",
            json={"expected_revision": batch["revision"]})
        assert frozen.status_code == 200, frozen.text
        return frozen.json()

    def scan(self, session_id: int) -> dict[str, Any]:
        submitted = self.client.post(
            f"/api/sessions/{session_id}/scan/analyze",
            json={"enhance_images": False},
        )
        assert submitted.status_code == 202
        return self.poll_job(submitted.json()["id"], "succeeded")

    def grade(
        self,
        session_id: int,
        *,
        failed_only: bool = False,
        confirm_pending_issues: bool = False,
    ) -> dict[str, Any]:
        base = f"/api/sessions/{session_id}"
        workspace = self.client.get(base + "/grading-workspace").json()
        if failed_only:
            submitted = self.client.post(base + f"/grading/runs/{workspace['grading_run']['run_id']}/retry-failed")
        else:
            preflight = self.client.get(base + "/scan/preflight").json()
            submitted = self.client.post(base + "/grading/run", json={"grading_mode": "ai",
                "upload_revision": workspace["upload_batch"]["revision"],
                "decision_revision": preflight["revision"], "confirm_pending_issues": confirm_pending_issues})
        assert submitted.status_code == 202, submitted.text
        return self.poll_job(submitted.json()["id"], "succeeded", timeout=15)

    @staticmethod
    def xlsx_score(content: bytes, student_code: str) -> float:
        workbook = load_workbook(
            BytesIO(content),
            read_only=True,
            data_only=True,
        )
        try:
            sheet = workbook["成绩与小题明细"]
            rows = sheet.iter_rows(values_only=True)
            headers = {
                str(value): index
                for index, value in enumerate(next(rows))
                if value is not None
            }
            code_index = headers["学号"]
            score_index = headers["总分"]
            for row in rows:
                if str(row[code_index]) == str(student_code):
                    return float(row[score_index])
            raise AssertionError(
                f"student {student_code!r} was not found in the downloaded report"
            )
        finally:
            workbook.close()

    @staticmethod
    def config_payload() -> dict[str, Any]:
        rubric_questions: list[dict[str, Any]] = []
        answer_questions: list[dict[str, Any]] = []
        for index, score in enumerate((17, 17, 17, 16, 16, 17), start=1):
            question_id = f"Q{index}"
            payload = _fake_single_question_payload(question_id)
            question = payload["rubric"]["questions"][0]
            question["max_score"] = score
            part = question["parts"][0]
            part["part_score"] = score
            part["steps"][0]["step_score"] = score
            rubric_questions.append(question)
            answer_questions.append(payload["answer_key"]["questions"][0])
        return {
            "rubric": {
                "exam_title": "Synthetic E2E Exam",
                "total_score": 100,
                "questions": rubric_questions,
            },
            "answer_key": {"questions": answer_questions},
            "meta": {"warnings": []},
        }

    def bind_and_commit_template(self, session_id: int) -> dict[str, Any]:
        bound = self.client.put(
            f"/api/sessions/{session_id}/template",
            json={
                "front_template_path": str(self.paths.template_front),
                "back_template_path": str(self.paths.template_back),
            },
        )
        assert bound.status_code == 200
        regions = [{
            "region_uuid": f"session-{session_id}-q{index}-region",
            "page": "front" if index <= 3 else "back",
            "region_order": index,
            "x": 10,
            "y": 10 + ((index - 1) % 3) * 45,
            "w": 80,
            "h": 40,
            "mapped_question_id": f"Q{index}",
            "mapping_status": "manual",
            "is_confirmed": True,
        } for index in range(1, 7)]
        draft = self.client.put(
            f"/api/sessions/{session_id}/regions/draft",
            json={"revision": 1, "regions": regions},
        )
        assert draft.status_code == 200
        committed = self.client.post(
            f"/api/sessions/{session_id}/regions/commit",
            json={
                "regions": regions,
                "image_sizes": {"front": [120, 160], "back": [120, 160]},
                "template_matches": True,
                "expected_template_fingerprint": draft.json()[
                    "template_fingerprint"
                ],
            },
        )
        assert committed.status_code == 200
        return committed.json()

    def paper_statuses(self, session_id: int) -> list[str]:
        with self.db._connect() as connection:
            rows = connection.execute(
                "SELECT processing_status FROM exam_papers "
                "WHERE session_id = ? ORDER BY processing_status, id",
                (session_id,),
            ).fetchall()
        return [str(row["processing_status"]) for row in rows]

    def result_scores(self, session_id: int) -> dict[str, float]:
        with self.db._connect() as connection:
            rows = connection.execute(
                "SELECT s.student_code, sr.student_score "
                "FROM session_results sr "
                "JOIN students s ON s.id = sr.student_id "
                "WHERE sr.session_id = ? ORDER BY s.student_code",
                (session_id,),
            ).fetchall()
        return {
            str(row["student_code"]): float(row["student_score"])
            for row in rows
        }

    def result_ids(self, session_id: int) -> dict[str, int]:
        with self.db._connect() as connection:
            rows = connection.execute(
                "SELECT s.student_code, sr.id "
                "FROM session_results sr "
                "JOIN students s ON s.id = sr.student_id "
                "WHERE sr.session_id = ? ORDER BY s.student_code",
                (session_id,),
            ).fetchall()
        return {str(row["student_code"]): int(row["id"]) for row in rows}

    def result_review_flags(self, session_id: int) -> dict[str, bool]:
        with self.db._connect() as connection:
            rows = connection.execute(
                "SELECT s.student_code, sr.needs_human_review "
                "FROM session_results sr "
                "JOIN students s ON s.id = sr.student_id "
                "WHERE sr.session_id = ? ORDER BY s.student_code",
                (session_id,),
            ).fetchall()
        return {
            str(row["student_code"]): bool(row["needs_human_review"])
            for row in rows
        }

    def result_details(
        self,
        session_id: int,
    ) -> dict[str, list[tuple[str, float]]]:
        with self.db._connect() as connection:
            rows = connection.execute(
                "SELECT s.student_code, sd.question_id, sd.score_awarded "
                "FROM session_details sd "
                "JOIN session_results sr ON sr.id = sd.result_id "
                "JOIN students s ON s.id = sr.student_id "
                "WHERE sr.session_id = ? "
                "ORDER BY s.student_code, sd.id",
                (session_id,),
            ).fetchall()
        details: dict[str, list[tuple[str, float]]] = {}
        for row in rows:
            details.setdefault(str(row["student_code"]), []).append(
                (str(row["question_id"]), float(row["score_awarded"]))
            )
        return details

def settle_semester_mastery(worker):
    """Drive one scheduler check and wait for an actual publication, if needed."""
    worker.tick()
    job_id = worker._job_id
    if job_id is None:
        return None
    assert worker._job_done.wait(timeout=20)
    job = worker.manager.get(job_id)
    assert job is not None and job.status == "succeeded", job
    worker.tick()
    assert not worker.store.pending()
    return job.result


def build_paths(tmp_path: Path, *, prepared: bool = False) -> E2EPaths:
    data_root = tmp_path / "synthetic_data"
    databases_dir = data_root / "databases"
    reports_dir = data_root / "reports"
    exams_dir = data_root / "exams"
    templates_dir = data_root / "templates"
    annotated_dir = data_root / "annotated"
    outputs_dir = data_root / "outputs"
    backups_dir = data_root / "backups"
    upload_config_dir = data_root / "config" / "uploaded"
    paths = E2EPaths(
        data_root=data_root,
        db_path=databases_dir / "grading_system.db",
        qb_db_path=databases_dir / "question_bank.db",
        reports_dir=reports_dir,
        exams_dir=exams_dir,
        templates_dir=templates_dir,
        annotated_dir=annotated_dir,
        outputs_dir=outputs_dir,
        backups_dir=backups_dir,
        upload_config_dir=upload_config_dir,
        bootstrap_rubric=upload_config_dir / "bootstrap_rubric.json",
        bootstrap_answer=upload_config_dir / "bootstrap_answer.json",
        template_front=templates_dir / "template_front.png",
        template_back=templates_dir / "template_back.png",
        scan_pdf=exams_dir / "TEST-class-scans.pdf",
    )
    if prepared:
        return paths

    for directory in (
        databases_dir,
        reports_dir,
        exams_dir,
        templates_dir,
        annotated_dir,
        outputs_dir,
        backups_dir,
        upload_config_dir,
    ):
        directory.mkdir(parents=True, exist_ok=True)

    for path in (paths.bootstrap_rubric, paths.bootstrap_answer):
        path.write_text(json.dumps({}), encoding="utf-8")

    image_assets = (
        (paths.template_front, "white"),
        (paths.template_back, "white"),
        (exams_dir / "SYN-001_front.png", "lightgray"),
        (exams_dir / "SYN-001_back.png", "lightgray"),
        (exams_dir / "SYN-002_front.png", "gainsboro"),
        (exams_dir / "SYN-002_back.png", "gainsboro"),
    )
    for path, color in image_assets:
        with Image.new("RGB", (120, 160), color=color) as image:
            print_area = ImageDraw.Draw(image)
            if path.stem.endswith("_front"):
                print_area.text((12, 6), "MATH / FRONT", fill="black")
                print_area.rectangle((13, 20, 100, 35), outline="black")
                print_area.text((18, 22), "Name", fill="black")
                print_area.text((15, 57), "1. Solve for x", fill="black")
                print_area.text((15, 103), "3. Find the area", fill="black")
            else:
                print_area.text((60, 15), "BACK / 2", fill="black")
                print_area.text((23, 44), "4. Plot the graph", fill="black")
                print_area.line([(66, 69), (95, 69), (66, 90), (66, 69)], fill="black", width=2)
                print_area.text((27, 121), "6. Explain", fill="black")
            image.save(path, format="PNG")

    import fitz
    with fitz.open() as document:
        for code in ("SYN-001", "SYN-002"):
            for side in ("front", "back"):
                page = document.new_page(width=120, height=160)
                page.insert_image(page.rect, filename=str(exams_dir / f"{code}_{side}.png"))
        document.save(paths.scan_pdf)

    return paths


def build_job_manager(paths: E2EPaths, *, controls: E2EControls) -> JobManager:
    from tests.api_e2e.math_model import MathModel
    manager = JobManager(JobStore(paths.db_path), max_workers=1)
    try:
        register_default_job_handlers(
            manager,
            db_path=paths.db_path,
            reports_dir=paths.reports_dir,
            exams_dir=paths.exams_dir,
            templates_dir=paths.templates_dir,
            data_root=paths.data_root,
            question_bank_db_path=paths.qb_db_path,
            upload_config_dir=paths.upload_config_dir,
            report_generator_factory=ReportGenerator,
            scan_runner=make_scan_runner(controls),
            config_generation_runner=run_config_generation_job,
            llm_client_factory=lambda: FakeLLM(controls),
            generation_model=MathModel(),
        )
    except Exception:
        manager.shutdown()
        raise
    return manager


def install_dependency_overrides(
    app: FastAPI,
    *,
    db: Any,
    manager: JobManager,
    paths: E2EPaths,
) -> None:
    # The lifespan must attach committed task notifications to the same
    # isolated manager that handles API writes, including during preparation.
    app.state.job_manager = manager
    job_files = JobFileService(
        paths.reports_dir,
        assembly_outputs_dir=paths.data_root / "question_bank" / "assembly_exports",
        backups_dir=paths.backups_dir,
        ops_outputs_dir=paths.outputs_dir / "ops",
    )
    inert_ops_service = SimpleNamespace()
    app.dependency_overrides.update(
        {
            get_grading_db: lambda: db,
            get_job_manager: lambda: manager,
            get_upload_config_dir: lambda: paths.upload_config_dir,
            get_templates_dir: lambda: paths.templates_dir,
            get_data_root: lambda: paths.data_root,
            get_exams_dir: lambda: paths.exams_dir,
            get_reports_dir: lambda: paths.reports_dir,
            get_outputs_dir: lambda: paths.outputs_dir,
            get_backups_dir: lambda: paths.backups_dir,
            get_job_file_service: lambda: job_files,
            get_ops_write_service: lambda: inert_ops_service,
        }
    )


def _seed_import_diagnosis(sid: int) -> list[str]:
    import base64
    import os

    from PIL import Image

    from backend.repositories.grading_database import open_grading_repositories
    from backend.score_import.cards import attach_cards
    from backend.score_import.diagnosis import diagnosis_source_revision, load_exam
    from backend.score_import.diagnosis_repository import (
        ImportDiagnosisRepository,
        diagnosis_request_id,
        diagnosis_response_path,
        save_diagnosis_response,
    )
    from question_bank.solution_evidence.evidence_snapshot import (
        SNAPSHOT_SCHEMA_VERSION,
        snapshot_path,
    )

    root = Path(os.environ["AI_GRADING_WORKTREE_DATA_DIR"]).resolve() / "synthetic_data"
    assert ".test-runs" in root.parts
    repo = ImportDiagnosisRepository(root / "databases" / "grading_system.db")
    with repo.factory.session(read_only=True) as s:
        student = s.connection.execute(
            "SELECT id FROM students WHERE student_code='SYN-001'"
        ).fetchone()[0]
    b = BytesIO()
    Image.new("RGB", (300, 400), "white").save(b, format="PNG")
    page = attach_cards(
        root / "databases" / "grading_system.db",
        root,
        sid,
        "TEST-card.png",
        b.getvalue(),
    )[0]
    repo.update_page(
        sid,
        page["id"],
        page["revision"],
        student,
        [{"question_id": "Q1", "x": 0, "y": 0, "w": 200, "h": 200}],
    )
    criteria = {
        "evidence": {
            "parts": [
                {
                    "part_id": "Q1",
                    "evidence_points": [
                        {
                            "evidence_point_id": "P1",
                            "target": "TEST visible step",
                            "depends_on": [],
                        }
                    ],
                }
            ]
        }
    }
    criteria.update(usable=True, source_evidence_version_id="TEST-browser")
    config_dir = root / "config" / "uploaded"
    snapshot_path(config_dir, sid).write_text(
        json.dumps(
            {"schema_version": SNAPSHOT_SCHEMA_VERSION, "questions": {"Q1": criteria}}
        ),
        encoding="utf-8",
    )
    db = open_grading_repositories(root / "databases" / "grading_system.db")
    rubric, answers, _ = load_exam(db, sid, root, config_dir)
    question = next(q for q in rubric["questions"] if q["question_id"] == "Q1")
    source = repo.page(sid, page["id"])
    source_revision = diagnosis_source_revision(
        [source], question, answers["Q1"], criteria
    )
    task = {
        "session_id": sid,
        "student_id": student,
        "question_id": "Q1",
        "question_type": question["question_type"],
        "source_revision": source_revision,
        "sources": [source],
        "criteria": criteria,
        "expected_revision": None,
    }
    revision, _ = repo.claim(task, 9999)
    request_id = diagnosis_request_id(sid, student, "Q1", source_revision, 9999)
    body = {
        "answer_state": "uncertain",
        "recognized_answer": "TEST ambiguous writing",
        "points": [
            {
                "evidence_point_id": "P1",
                "state": "uncertain",
                "error_kind": "none",
                "depends_on": [],
                "evidence": "",
                "page": 1,
                "bbox": [10, 10, 80, 80],
            }
        ],
    }
    save_diagnosis_response(
        diagnosis_response_path(root, sid, request_id),
        request_id,
        json.dumps(body),
        "stop",
        None,
    )
    repo.finish_request(
        sid,
        student,
        "Q1",
        source_revision,
        revision,
        9999,
        state="response_saved",
        reason="原返回已保存",
    )
    uploads = []
    for shade in (250, 245, 240, 235):
        b = BytesIO()
        Image.new("RGB", (300, 400), (shade, shade, shade)).save(b, format="PNG")
        uploads.append(base64.b64encode(b.getvalue()).decode())
    return uploads


def _inspect_score_export(path: Path) -> dict:
    from openpyxl import load_workbook

    book = load_workbook(path, read_only=True, data_only=True)
    try:
        rows = list(book["AI与人工分对比"].iter_rows(values_only=True))
        headers = list(rows[2])
        student_column = headers.index("学号")
        return {
            "total": ApiE2EHarness.xlsx_score(path.read_bytes(), "SYN-001"),
            "columns": headers,
            "rows": [dict(zip(headers, row)) for row in rows[3:] if row[student_column] == "SYN-001"],
        }
    finally:
        book.close()


def _seed_classroom_round_two(session_id: int) -> None:
    import base64
    import os
    from copy import deepcopy
    from io import BytesIO

    from PIL import Image, ImageDraw

    from backend.review_lessons.errors import _card
    from backend.review_lessons.plan import default_plan
    from backend.review_lessons.store import (
        LessonStore,
        new_source_id,
        write_json_atomic,
    )

    paths = build_paths(Path(os.environ["AI_GRADING_WORKTREE_DATA_DIR"]).resolve(), prepared=True)
    if not os.environ.get("AI_GRADING_REVIEW_ARTIFACTS") or not paths.scan_pdf.is_file():
        raise RuntimeError("The synthetic browser fixture has not been prepared")
    store = LessonStore(paths.reports_dir, session_id)
    draft = store.load()
    deck = store.source_deck(draft["source_id"])
    contents = {cid: store.draft_content(draft, cid) for cid in deck["card_order"]}
    member = next(int(sid) for sid, student in deck["classroom"]["roster"].items()
                  if student["name"] == "Synthetic Student B")
    theme = {"key": "test-condition", "kind": "cause", "title": "忽略已知条件", "student_ids": [member]}
    proof = deck["cards"]["Q1"]
    first = proof["items"][0]
    first["label"] = first["parts"][0]["label"] = "1（1）"
    first["topics"] = [theme]
    first["answer_html"] = "第一问参考值"
    first["parts"][0]["steps"][0]["results_html"] = ["第一问独立推导"]
    first["errors_unplaced"] = [
        _card("syn-cause", source="整理错因", predicted=False, title="漏写等量依据", count=1,
              details=["Synthetic Student B 直接列式，未核对给定等式"])
    ]
    second = deepcopy(first)
    second["id"] = "Q1(P2)"
    second["label"] = second["parts"][0]["label"] = "1（2）"
    second["answer_html"] = "第二问参考值"
    second["parts"][0]["steps"][0]["results_html"] = ["第二问独立推导"]
    proof["items"] = [first, second]

    choice = deck["cards"]["Q6"]
    choice["kind"] = "choice"
    objective = choice["items"][0]
    objective.update(kind="choice", answer_html="C", topics=[theme], distribution={
        "correct": 1, "total": 2, "answer_html": "C",
        "groups": [{"answer": "A", "answer_html": "A", "count": 1, "blank": False, "matches_answer": False,
                        "note": {"category": "审题", "pattern": "把充分条件当成必要条件", "explanation": "把推理方向倒置"}}],
    })
    steps = objective["parts"][0]["steps"]
    if not steps:
        steps.append({"id": "syn-choice", "part_no": 1, "prompt_html": "", "hint_html": "", "task_html": "",
                          "title": "", "counts": None, "keys": [], "errors": [], "evidence_point_ids": []})
    steps[0]["results_html"] = ["由已知条件逐项验证"]

    with Image.new("RGB", (960, 1440), "white") as image:
        ImageDraw.Draw(image).polygon([(110, 970), (515, 180), (830, 970)], outline="#234b95", width=7)
        buffer = BytesIO()
        image.save(buffer, format="JPEG")
    contents["Q1"]["stem_html"] = ('<p style="font-size:11px">合成大屏题干</p>'
                                  '<img data-lesson-asset="test-figure" alt="图">')
    contents["Q1"]["assets"]["test-figure"] = "data:image/jpeg;base64," + base64.b64encode(buffer.getvalue()).decode()
    for card in deck["cards"].values():
        card["tier"] = "精讲" if card["id"] in {"Q1", "Q6"} else "不讲"
        card["arranged"] = card["tier"] == "精讲"
        for item in card["items"]:
            for part in item["parts"]:
                part["included"] = card["arranged"]
    # Mirror the synthetic evidence in the same frozen projection used by both V4 outputs.
    stage = deck["stage"]
    by_id = {q["id"]: q for q in stage["questions"]}
    q1 = by_id["Q1"]
    q1["stem"] = '<p>合成大屏题干</p><img data-lesson-asset="image-000000000000000000000001" alt="图">'
    stage["images"]["image-000000000000000000000001"] = contents["Q1"]["assets"]["test-figure"]
    q1["steps"][0]["goal"] = "第一问独立推导"
    q1["answer"] = first["answer_html"]
    q2 = deepcopy(q1)
    q2.update(id="Q1(P2)", label="第 1（2）题", answer=second["answer_html"])
    q2["steps"][0]["goal"] = "第二问独立推导"
    stage["questions"].insert(1, q2)
    stage["pools"][q2["id"]] = []
    second["studio"]["samples"] = []
    audience = stage["audience"]
    index = next(i for i, name in enumerate(audience["roster"]) if name.endswith("Synthetic Student B"))
    group = len(stage["groups"])
    stage["groups"].extend([{"count": 1, "people": [index]}, {"count": 1, "people": [1-index]}])
    q6 = by_id["Q6"]
    row = {"group": group, "text": "A", "reason": "把推理方向倒置"}
    q6.update(segment="choice", objective=True, answer="C", bars=[row], answers=[row], steps=[],
              correct=group+1, lost=group, other=None, compact=[], stem="合成判断题")
    objective["studio"].update(segment="choice", chart=True, steps=False, samples=[])
    stage["pools"]["Q6"] = []
    audience["losses"]["Q6"] = {index: {"score": 0, "max": 16, "partial": False, "blank": False, "tag": "方法问题"}}
    audience["topicCases"] = [{index: ["Q1", "Q6"]}]
    stage["topics"] = [{"title": theme["title"], "axis": "kind", "lost": group, "repeat": group,
                        "again": None, "cells": [{"q": "Q1"}, {"q": "Q6"}]}]
    plan = default_plan(deck)
    plan["view"] = "themes"
    plan["settings"]["praise_names"] = True
    plan["settings"]["recap"] = True
    source_id = new_source_id()
    store.publish_source(source_id, deck, contents)
    write_json_atomic(store.path, {**draft, "source_id": source_id, "content_source_id": source_id,
                                   "revision": draft["revision"] + 1, "plan": plan})


def serve_browser_review() -> None:
    """Serve real application paths with only recognizer/model replies replaced."""
    import argparse
    import os
    from unittest.mock import patch

    import uvicorn

    import path_manager
    from backend.llm.diagnostics import JsonlDiagnosticJournal
    from tests.question_bank_support import _seed_question_bank, _seed_skill_browsing

    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--prepare-only", action="store_true")
    modes.add_argument("--prepared", action="store_true")
    modes.add_argument("--inspect-score-export", type=Path)
    modes.add_argument("--seed-import-diagnosis", type=int)
    modes.add_argument("--seed-classroom-round-two", type=int)
    parser.add_argument("--request-metrics", action="store_true")
    args = parser.parse_args()
    if args.inspect_score_export is not None:
        print(json.dumps(_inspect_score_export(args.inspect_score_export), ensure_ascii=False))
        return
    if args.seed_import_diagnosis is not None:
        print(json.dumps(_seed_import_diagnosis(args.seed_import_diagnosis)))
        return
    if args.seed_classroom_round_two is not None:
        _seed_classroom_round_two(args.seed_classroom_round_two)
        return
    if not args.prepare_only and args.port is None:
        parser.error("--port is required when serving")
    if args.request_metrics and not args.prepared:
        parser.error("--request-metrics requires --prepared")
    sandbox = Path(os.environ["AI_GRADING_WORKTREE_DATA_DIR"]).resolve()
    fixture_file = sandbox / "browser-fixture.json"
    if args.prepared and not fixture_file.is_file():
        parser.error("prepared browser fixture is missing")
    paths = build_paths(sandbox, prepared=args.prepared)
    application_paths = path_manager.get_path_manager()
    application_paths._project_root = sandbox
    application_paths._data_root = paths.data_root
    application_paths._logs_root = sandbox / "logs"
    db = open_grading_repositories(paths.db_path)
    if not args.prepared:
        from backend.repositories.students import StudentRecord

        _seed_question_bank(paths)
        _seed_skill_browsing(paths)
        from question_bank.generation.board import Board
        Board(paths.qb_db_path, paths.data_root).source(3, 100, 105, [
            dict(id="synthetic-completing", part="配方", count=12, label="配方时漏减补入的常数",
                 target_step="第 1 步 · 将一般式化为顶点式", correct_requirement="补入完全平方项时减去相同的常数，保证等式恒成立"),
            dict(id="synthetic-sign", part="读顶点", count=7, label="顶点横坐标符号判断错误",
                 target_step="第 2 步 · 确定顶点横坐标", correct_requirement="令括号内的一次式为零，再求出横坐标"),
            dict(id="synthetic-min", part="求最值", count=4, label="未写出取得最小值时的自变量",
                 target_step="第 3 步 · 表述最值结论", correct_requirement="同时写出最小值和取到最小值时的自变量"),
        ])
        db.students.upsert_students([
            StudentRecord("SYN-001", "Synthetic Student A", "Synthetic Class"),
            StudentRecord("SYN-002", "Synthetic Student B", "Synthetic Class"),
        ])
    sink = None
    if args.request_metrics:
        from tools.performance.page_report import RequestMetricsFile

        sink = RequestMetricsFile(sandbox / "request-metrics.jsonl")
    controls = E2EControls()
    manager = build_job_manager(paths, controls=controls)
    try:
        app = create_app(path_manager=paths, performance_sink=sink)
        install_dependency_overrides(app, db=db, manager=manager, paths=paths)
        # The router can be imported before the harness redirects the log root.
        # Bind reads explicitly to this run, including the prepared-browser path.
        with (
            patch("backend.document_parsing.local_ocr.get_local_ocr", SyntheticOCR),
            patch(
                "backend.api.routers.ai_diagnostics._JOURNAL",
                JsonlDiagnosticJournal(sandbox / "logs" / "llm_diagnostics.jsonl"),
            ),
        ):
            if args.prepared:
                uvicorn.run(app, host="127.0.0.1", port=args.port, access_log=False)
                return
            with TestClient(app) as client:
                harness = ApiE2EHarness(client, db, manager, paths, controls)
                _serve_seeded_browser(app, harness, port=args.port,
                                      fixture_file=fixture_file if args.prepare_only else None)
    finally:
        for gate in controls.grading_gates.values():
            gate.set()
        manager.shutdown()


def _serve_seeded_browser(
    app: FastAPI,
    harness: ApiE2EHarness,
    *,
    port: int | None,
    fixture_file: Path | None,
) -> None:
    import uvicorn

    db, paths, controls = harness.db, harness.paths, harness.controls
    session_id = harness.create_configured_session()
    harness.scan(session_id)
    harness.grade(session_id)
    if fixture_file is not None:
        with db._connect() as connection:
            counts = {
                table: int(connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
                for table in ("grading_sessions", "students", "exam_papers", "session_details")
            }
        fixture_file.write_text(json.dumps({"session_id": session_id, "counts": counts}), encoding="utf-8")
        return

    # These controls exist only on this isolated test server. Browser
    # requests under /api still use production routes and persistence.
    @app.post("/__test__/grading-scenarios")
    def create_scenario(body: dict) -> dict:
        from uuid import uuid4
        sid = harness.create_configured_session(upload=False, name=f"TEST-browser-{uuid4().hex}")
        if body.get("fail_second_student"):
            controls.failed_grading_students.add((sid, 2))
        if body.get("hold"):
            controls.grading_gates[sid] = threading.Event()
        return {"session_id": sid, "scan_file": str(paths.scan_pdf)}

    @app.get("/__test__/grading-scenarios/{sid}/calls")
    def model_calls(sid: int) -> dict:
        with db._connect() as connection:
            failures = [dict(row) for row in connection.execute(
                "SELECT student_id,error_message FROM exam_papers WHERE session_id=? AND processing_status='failed'", (sid,))]
        return {"calls": [call for call in controls.fake_llm_calls if call.startswith(f"grading:{sid}:")],
            "failures": failures}

    @app.post("/__test__/grading-scenarios/{sid}/release")
    def release_model(sid: int) -> dict:
        controls.failed_grading_students.discard((sid, 2))
        gate = controls.grading_gates.get(sid)
        if gate is not None:
            gate.set()
        return {"released": True}

    uvicorn.run(app, host="127.0.0.1", port=port)


if __name__ == "__main__":
    serve_browser_review()
