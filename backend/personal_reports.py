"""按考试和学生读取一份已保存个人报告，页面准备只保留临时内存结果。"""
from __future__ import annotations

import logging
import threading
from collections import OrderedDict
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from backend.report_results import (
    PersonalReportStore,
    resolve_result_state,
)
from backend.session_analysis import assemble_session_analysis, infer_data_root, split_session_analysis_by_class
from integration.result_cache import ResultCache, get_or_compute_versioned

_class_knowledge = ResultCache(8, max_bytes=32 * 1024 * 1024)
_context_lock = threading.RLock()
_semester_summaries: OrderedDict = OrderedDict()
_status_inputs: OrderedDict = OrderedDict()
_context_flights: dict = {}
_page_images: OrderedDict = OrderedDict()
_page_lock = threading.Lock()
RELEASED_SHOT_NOTE = "原卷已释放，无法显示作答图；分数与批语不受影响"


def _cached_context(cache, key, compute):
    """Share one preparation per key without blocking unrelated exams."""
    flight_key = (id(cache), key)
    while True:
        with _context_lock:
            if key in cache:
                cache.move_to_end(key)
                return cache[key]
            flight = _context_flights.get(flight_key)
            owner = flight is None
            if owner:
                flight = {'event': threading.Event(), 'error': None}
                _context_flights[flight_key] = flight
        if not owner:
            flight['event'].wait()
            if flight['error'] is not None:
                raise flight['error']
            continue
        try:
            result = compute()
        except BaseException as error:
            with _context_lock:
                _context_flights.pop(flight_key, None)
                flight['error'] = error
                flight['event'].set()
            raise
        with _context_lock:
            cache[key] = result
            cache.move_to_end(key)
            while len(cache) > 2:
                cache.popitem(last=False)
            _context_flights.pop(flight_key, None)
            flight['event'].set()
        return result


def _report_assignment_state(repositories, session_id: int) -> tuple[str, set[int]]:
    rows = [row for row in repositories.sessions.get_session_attendance(session_id)
            if row.get('source_reason') in {'教师解除错误答卷关联', '教师认领已批改答卷'}]
    return (max((str(row.get('created_at') or '') for row in rows), default=''),
            {int(row['student_id']) for row in rows if row['attendance_status'] == 'absent'})


def _student_change_times(repositories, session_id: int, assignment_changed_at: str = '') -> dict[int, str]:
    """只读取本场评分和教师确认时间，提醒不限制旧报告使用。"""
    changed = {}
    for row in [*repositories.results.get_session_results(int(session_id), include_raw_json=False),
                *repositories.reviews.list_teacher_score_locks(int(session_id))]:
        student_id = int(row.get('student_id') or 0)
        timestamp = str(row.get('updated_at') or row.get('graded_at') or '').replace('T', ' ')
        if student_id and (timestamp or assignment_changed_at):
            changed[student_id] = max(changed.get(student_id, ''), timestamp, assignment_changed_at)
    return changed


def _report_inputs(repositories, session_id: int, data=None) -> dict:
    if data is None:
        data = assemble_session_analysis(
            repositories, session_id,
            data_root=infer_data_root(repositories.db_path), page_only=True,
            include_question_details=False,
        )
    from backend.score_import.context import is_import_session_data_root

    assignment_changed_at, revoked = _report_assignment_state(repositories, session_id)
    return dict(
        session_id=session_id,
        session_name=data.session_name,
        graded_at=data.graded_at,
        max_score=data.full_score,
        scores={student.student_id: student.student_score for student in data.students},
        skipped={int(item['student_id']): item['reason'] for item in data.skipped},
        revoked=revoked,
        changed_at=_student_change_times(repositories, session_id, assignment_changed_at),
        score_revisions=repositories.reports.score_revisions(session_id),
        imported=is_import_session_data_root(infer_data_root(repositories.db_path), session_id),
    )


def _student_report_state(inputs: dict, student_id: int, saved: dict | None) -> dict:
    if student_id in inputs['revoked']:
        return dict(status='unavailable', generated_at=None, read_error=None, can_generate=False,
                    reason='缺考')
    state = resolve_result_state(
        saved, 'personal_report',
        current_changed_at=inputs['changed_at'].get(student_id),
        current_score_revision=inputs['score_revisions'].get(student_id, 0),
    )
    read_error = (saved or {}).get('read_error')
    can_generate = not inputs['imported'] and student_id in inputs['scores']
    reason = read_error
    if state['status'] == 'missing' and not can_generate:
        if not read_error:
            state = dict(status='unavailable', generated_at=None)
        reason = read_error or ('导入的考试不生成个人报告' if inputs['imported'] else inputs['skipped'].get(student_id))
    return dict(status=state['status'], generated_at=state['generated_at'], reason=reason,
                read_error=read_error, can_generate=can_generate)


def personal_report_states(repositories, session_id: int, reports_dir: Path, *, data=None,
                           include_generation_scope: bool = False) -> dict:
    """已存正文可读；当前没有可用成绩时不安排生成。"""
    if data is None:
        inputs = _cached_context(
            _status_inputs, (str(repositories.db_path), session_id, _grading_generation(repositories)),
            lambda: _report_inputs(repositories, session_id),
        )
    else:
        inputs = _report_inputs(repositories, session_id, data)
    store = PersonalReportStore(Path(reports_dir))
    saved = {student_id: _student_report_state(inputs, student_id, entry)
             for student_id, entry in store.iter_entries(session_id)}
    student_ids = dict.fromkeys([*inputs['scores'], *inputs['skipped'], *sorted(inputs['revoked']), *saved])
    students = []
    for student_id in student_ids:
        state = saved.get(student_id)
        if state is None:
            state = _student_report_state(inputs, student_id, None)
        students.append(dict(student_id=student_id, **state))
    result = dict(session_id=session_id, students=students)
    if not include_generation_scope:
        for student in result['students']:
            student.pop('can_generate')
    return result


def pending_personal_report_ids(states: list[dict], *, regenerate_existing: bool) -> set[int]:
    return {
        row['student_id'] for row in states
        if row['can_generate'] and (regenerate_existing or
                                   (row['status'] == 'missing' and not row['read_error']))
    }


def personal_report_summary(repositories, session_id: int, reports_dir: Path) -> dict[str, int]:
    """Use the same read-only status rules as the personal report list."""
    counts = dict(current=0, stale=0, old_prompt=0, missing=0)
    for student in personal_report_states(repositories, session_id, reports_dir)["students"]:
        status = student["status"]
        if status == 'missing' and student.get('read_error'):
            continue
        if status in counts:
            counts[status] += 1
    return counts


def _grading_generation(repositories):
    """历次考试列表只依赖阅卷库；不读题库与报告目录。"""
    from integration.data_generation import commit_generation, data_version_token
    return (
        data_version_token(repositories.db_path, "results")
        or commit_generation(repositories.db_path),
    )


def student_personal_report_exams(repositories, student_id: int, reports_dir: Path, volume_id=None) -> dict:
    """历次考试按保存归属读取，当前成绩不可用也保留已存正文入口。"""
    key = (str(repositories.db_path), volume_id, _grading_generation(repositories))

    def prepare():
        return [
            _report_inputs(repositories, int(row['id']))
            for row in repositories.sessions.list_grading_sessions()
            if not row.get('is_deleted') and
            (volume_id is None or str(row.get('curriculum_volume_id') or '') == volume_id)
        ]

    store = PersonalReportStore(Path(reports_dir))
    items = []
    for entry in _cached_context(_semester_summaries, key, prepare):
        saved = store.load(entry['session_id'], student_id)
        if saved is None and all(student_id not in entry[key] for key in ('scores', 'skipped', 'revoked')):
            continue
        state = _student_report_state(entry, student_id, saved)
        state.pop('can_generate')
        items.append(dict(**{key: entry[key] for key in ('session_id', 'session_name', 'graded_at', 'max_score')},
                          score=entry['scores'].get(student_id), **state))
    items.sort(key=lambda item: (item['graded_at'] or '', item['session_id']))
    return dict(student_id=student_id, sessions=items)


def personal_render_context(
    repositories, session_id: int, *, student_id: int | None = None,
    student_scope_id: int | None = None,
) -> dict:
    from backend.reporting.analysis_report_exporter import load_session_regions

    root = infer_data_root(repositories.db_path)
    return dict(
        data=assemble_session_analysis(
            repositories, session_id, data_root=root, page_only=True,
            include_answer_evidence=student_id is not None, answer_student_id=student_id,
            student_scope_id=student_scope_id,
        ),
        root=root,
        regions=load_session_regions(repositories, session_id, data_root=root),
    )


def crop_personal_report_shot(image_path: Path, region) -> bytes | None:
    """同一答卷的多个题框复用解码结果；仅在内存保留最多两页、128 MiB。

    全局锁只覆盖缓存读写与 PIL crop；缩放与 JPEG 编码在锁外完成。
    """
    from PIL import Image
    from backend.answer_regions.answer_region_geometry import scaled_region_bbox
    from backend.reporting.analysis_report_exporter import _SHOT_PADDING, _encode_shot_jpeg
    state = image_path.stat()
    key = (str(image_path), state.st_dev, state.st_ino, state.st_size, state.st_mtime_ns)
    oversized = False
    with _page_lock:
        image = _page_images.get(key)
        if image is None:
            with Image.open(image_path) as source:
                image = source.copy()
            size = image.width * image.height * len(image.getbands())
            if size > 128 * 1024 * 1024:
                oversized = True
            else:
                _page_images[key] = image
                while len(_page_images) > 2 or sum(i.width * i.height * len(i.getbands()) for i in _page_images.values()) > 128 * 1024 * 1024:
                    _page_images.popitem(last=False)[1].close()
        else:
            _page_images.move_to_end(key)
        try:
            bbox = (
                scaled_region_bbox(region, image.width, image.height, padding=_SHOT_PADDING)
                if region is not None else (0, 0, image.width, image.height)
            )
            cropped = image.crop(bbox)
        except Exception:
            cropped = None
    if cropped is None:
        if oversized:
            image.close()
        return None
    try:
        return _encode_shot_jpeg(cropped)
    except Exception:
        return None
    finally:
        if oversized:
            image.close()


def render_personal_report(repositories, session_id: int, student_id: int, reports_dir: Path,
                           *, narrative_mode="auto", review_links=False, online=True) -> str:
    return "".join(personal_report_html_parts(
        repositories, session_id, student_id, reports_dir,
        narrative_mode=narrative_mode, review_links=review_links, online=online,
    ))


def _report_class(data, student_id):
    row = next((s for s in data.students if s.student_id == student_id), None)
    if row is None:
        return None, None
    group = split_session_analysis_by_class(data, class_names=[row.class_name])[row.class_name]
    return group, next(s for s in group.students if s.student_id == student_id)


def _score_snapshot(group, student):
    return (student.result_id, student.class_name, student.student_name, student.needs_review,
            group.full_score, group.session_name, group.subject,
            [(s.student_id, s.student_score) for s in group.students])


def personal_report_html_parts(repositories, session_id: int, student_id: int, reports_dir: Path,
                               *, narrative_mode="auto", review_links=False, online=True,
                               streaming=False) -> Iterator[str]:
    if student_id in _report_assignment_state(repositories, session_id)[1]:
        raise ValueError('personal_report_unavailable')
    from backend.reporting.analysis_report_exporter import (
        _load_student_histories, _personal_report_start, _personal_report_opening, personal_report_narrative,
        render_saved_narrative,
    )
    saved = PersonalReportStore(Path(reports_dir)).load(session_id, student_id) if narrative_mode == 'auto' else None
    narrative = saved.get('narrative') if isinstance(saved, dict) else None
    if narrative_mode == 'auto' and not isinstance(narrative, dict):
        if isinstance(saved, dict) and saved.get('read_error'):
            raise ValueError('personal_report_read_error')
        raise ValueError('personal_report_missing')
    narrative = personal_report_narrative(narrative) if narrative_mode == 'auto' else None
    from backend.learning_portrait import report_exam
    from backend.reporting.analysis_report_exporter import load_session_regions

    root = infer_data_root(repositories.db_path)
    if streaming:
        # Same final scores and class ranking as the roster, without reading answer evidence.
        overview = assemble_session_analysis(
            repositories, session_id, data_root=root, page_only=True, include_question_details=False,
        )
        group, student = _report_class(overview, student_id)
    else:
        exams, index, data = report_exam(repositories, reports_dir, session_id, root)
        group, student = _report_class(data, student_id)
    if student is None:
        if isinstance(narrative, dict) and narrative_mode == 'auto':
            source = saved.get('source') if isinstance(saved.get('source'), dict) else {}
            session = repositories.sessions.get_grading_session(session_id) or {}
            yield render_saved_narrative(narrative, title='个人报告',
                owner=source.get('student_name') or f'学生编号 {student_id}',
                session_name=source.get('session_name') or session.get('name') or f'考试编号 {session_id}',
                generated_at=saved.get('generated_at'))
            return
        raise ValueError("personal_report_unavailable")

    if streaming:
        snapshot = _score_snapshot(group, student)
        yield _personal_report_start(group, student, online=online, streaming=True)
    try:
        if streaming:
            exams, index, data = report_exam(repositories, reports_dir, session_id, root)
            group, student = _report_class(data, student_id)
            if student is None or snapshot != _score_snapshot(group, student):
                raise ValueError("personal_report_scores_changed")
        histories = _load_student_histories(repositories, data, root, student_ids={student_id})
        if streaming:
            yield _personal_report_opening(
                group, student, narrative, histories.get(student_id, []), online=online, streaming=True,
            )
        context = dict(data=data, root=root, index=index, exams=exams,
                       regions=load_session_regions(repositories, session_id, data_root=root))
        yield from _render_current_personal_report(
            repositories, session_id, reports_dir, context, group, student, narrative, histories,
            narrative_saved_at=(saved or {}).get("generated_at"), online=online,
            review_links=review_links, streaming=streaming,
        )
    except Exception as exc:
        if not streaming:
            raise
        logging.getLogger(__name__).warning("personal report details could not be read (%s)", type(exc).__name__)
        yield (
            '</div></div><script>document.getElementById("report-details-loading").textContent='
            '"报告详情暂时无法读取，请重新打开这份报告。";</script></body></html>'
        )


def _prepare_personal_knowledge(repositories, session_id, group, student_id, root):
    from backend.reporting.personal_portrait import read_student_key_steps
    from backend.repositories.reporting import load_session_report_knowledge
    from backend.session_analysis import enrich_personal_knowledge, question_bank_db_path
    from path_manager import get_path_manager
    from backend.step_diagnosis import build_session_step_diagnosis, session_step_diagnosis_token
    from integration.data_generation import file_state
    from integration.question_tag_projection_service import QuestionTagProjectionService
    from question_bank.solution_evidence.part_assessments import reading

    bank_path = question_bank_db_path(Path(repositories.db_path))
    class_step_diagnosis = None
    student_key_steps: dict = {}
    if bank_path is not None:
        members = tuple(s.student_id for s in group.students)

        def version():
            token = session_step_diagnosis_token(repositories, session_id, bank_path)
            if token is None:
                return None
            return token, file_state(bank_path.parent.parent / "templates" / f"session_{session_id}" / "import_context.json")

        def prepare():
            with reading(bank_path) as connection:
                projection = QuestionTagProjectionService(bank_path, external_connection=connection).project_session(
                    grading_session_id=session_id, rubric=group.rubric,
                )
            backfill, assessments = load_session_report_knowledge(
                bank_path, session_id, group.rubric, projection=projection,
            )
            diagnosis = build_session_step_diagnosis(
                repositories, session_id, student_ids=list(members), question_bank_path=bank_path,
                question_projection=projection,
            )
            return backfill, assessments, diagnosis

        group.knowledge_backfill, group.question_assessments, class_step_diagnosis = get_or_compute_versioned(
            _class_knowledge, (str(repositories.db_path), str(bank_path), session_id, members), version, prepare,
        )
        session_row = repositories.sessions.get_grading_session(int(session_id)) or {}
        volume = str(session_row.get("curriculum_volume_id") or "").strip()
        if volume:
            student_key_steps = read_student_key_steps(bank_path, volume, student_id)
    # 正式发布模式只读本人。未发布的本地计算沿用批量导出的班级范围，
    # 让学情服务自身按同一版本复用学期诊断，不在报告层缓存掌握度或正文。
    published = getattr(get_path_manager(), "materialized_mastery", False)
    enrich_personal_knowledge(repositories, group, root, student_ids={student_id} if published else None)
    return class_step_diagnosis, student_key_steps


def _render_current_personal_report(
    repositories, session_id, reports_dir, context, group, student, narrative, histories,
    *, narrative_saved_at, online, review_links, streaming,
) -> Iterator[str]:
    from backend.class_analysis import student_error_map
    from backend.files.session_originals import originals_state
    from backend.reporting.analysis_report_exporter import (
        _load_personal_error_histories, _personal_report_detail_parts, _render_personal_html,
        capture_lost_question_shots, lost_question_shot_specs,
    )
    from backend.session_analysis import enrich_personal_questions

    root = context["root"]
    student_id = student.student_id
    # These read the source paper and the knowledge publication independently.
    with ThreadPoolExecutor(max_workers=1) as reader:
        questions_ready = reader.submit(enrich_personal_questions, repositories, group, root)
        class_step_diagnosis, student_key_steps = _prepare_personal_knowledge(
            repositories, session_id, group, student_id, root,
        )
        questions_ready.result()
    step_diagnoses = (
        class_step_diagnosis.students.get(student_id)
        if class_step_diagnosis is not None else None
    )
    released = originals_state(root, session_id) in {"clearing", "cleared"}
    page_assets: dict | None = None
    kwargs = dict(regions=context["regions"], data_root=root, include_full=True)
    if released:
        shots = {}
    elif online:
        from urllib.parse import quote
        shots = {spec["key"]: dict(spec, src=f"/api/sessions/{session_id}/personal-reports/{student_id}/shots/{quote(spec['key'])}")
                 for spec in lost_question_shot_specs(repositories, group, student, **kwargs)}
    else:
        page_assets = {}
        shots = capture_lost_question_shots(repositories, group, student,
                                            page_assets=page_assets, **kwargs)
    from backend.reporting.analysis_report_exporter import local_error_state

    data, index = context["data"], context["index"]
    error_map = student_error_map({}, student, None, data, _prepared=index)

    def read_history():
        return _load_personal_error_histories(
            repositories, histories, data, reports_dir, root, student_ids={student_id}, index=index,
            current_exams=context["exams"],
        ).get(student_id)

    error_state = local_error_state(index)
    render_options = dict(
        history=histories.get(student_id, []), error_map=error_map,
        online=online, review_links=review_links, originals_released=released,
        step_diagnoses=step_diagnoses, class_step_diagnosis=class_step_diagnosis,
        student_key_steps=student_key_steps, error_state=error_state,
        narrative_saved_at=narrative_saved_at,
    )
    if streaming:
        yield from _personal_report_detail_parts(
            group, student, narrative, shots, **render_options, streaming=True, read_history=read_history,
        )
    else:
        yield _render_personal_html(group, student, narrative, shots, **render_options,
                                    error_history=read_history(), page_assets=page_assets)
