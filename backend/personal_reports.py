"""按考试和学生读取一份已保存个人报告，页面准备只保留临时内存结果。"""
from __future__ import annotations

import copy
import json
import threading
from collections import OrderedDict
from pathlib import Path

from backend.report_results import (
    PersonalReportStore,
    resolve_result_state,
)
from backend.session_analysis import assemble_session_analysis, infer_data_root, split_session_analysis_by_class

_context_lock = threading.RLock()
_contexts: OrderedDict = OrderedDict()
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
        if student_id and timestamp:
            changed[student_id] = max(changed.get(student_id, ''), timestamp, assignment_changed_at)
    return changed


def personal_report_states(repositories, session_id: int, reports_dir: Path, *, data=None) -> dict:
    """已存正文可读；教师解除错误归属后的原学生报告停止使用。"""
    from integration.data_generation import commit_generation, data_version_token

    def prepare():
        assignment_changed_at, revoked = _report_assignment_state(repositories, session_id)
        source = assemble_session_analysis(
            repositories, int(session_id),
            data_root=infer_data_root(repositories.db_path), page_only=True,
        )
        return dict(student_ids=[student.student_id for student in source.students],
                    skipped=source.skipped, revoked=revoked,
                    changed_at=_student_change_times(repositories, session_id, assignment_changed_at))

    if data is not None:
        assignment_changed_at, revoked = _report_assignment_state(repositories, session_id)
        inputs = dict(student_ids=[student.student_id for student in data.students], skipped=data.skipped,
                      revoked=revoked, changed_at=_student_change_times(repositories, session_id, assignment_changed_at))
    else:
        key = (str(repositories.db_path), int(session_id),
               data_version_token(repositories.db_path, "results")
               or commit_generation(repositories.db_path))
        inputs = _cached_context(_status_inputs, key, prepare)
    saved = PersonalReportStore(Path(reports_dir)).list(int(session_id))
    skipped = {int(item['student_id']): item for item in inputs['skipped']}
    student_ids = dict.fromkeys([*inputs['student_ids'], *skipped, *saved])
    students = []
    for student_id in student_ids:
        state = resolve_result_state(saved.get(student_id), 'personal_report',
                                     current_changed_at=inputs['changed_at'].get(student_id))
        read_error = (saved.get(student_id) or {}).get('read_error')
        reason = read_error or None
        if student_id in inputs['revoked']:
            state = dict(status='unavailable', generated_at=None)
            reason = '缺考'
            read_error = None
        elif state['status'] == 'missing' and student_id in skipped:
            state = dict(status='unavailable', generated_at=None)
            reason = skipped[student_id]['reason']
        students.append(dict(student_id=student_id, status=state['status'],
                             generated_at=state['generated_at'], reason=reason, read_error=read_error))
    return dict(session_id=session_id, students=students)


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


def _read_generation(repositories, root: Path, reports_dir: Path):
    """渲染上下文的失效输入：成绩、题库资料与班级整理；掌握度改读报告内快照。"""
    from integration.data_generation import commit_generation, data_version_token
    from integration.diagnosis_profile_service import _dir_generation
    bank = root / "databases" / "question_bank.db"
    return (
        data_version_token(repositories.db_path, "results")
        or commit_generation(repositories.db_path),
        data_version_token(bank, "materials") or commit_generation(bank)
        if bank.is_file()
        else None,
        _dir_generation(reports_dir / ".class_analysis"))


def _grading_generation(repositories):
    """历次考试列表只依赖阅卷库；不读题库与报告目录。"""
    from integration.data_generation import commit_generation, data_version_token
    return (
        data_version_token(repositories.db_path, "results")
        or commit_generation(repositories.db_path),
    )


def student_personal_report_exams(repositories, student_id: int, reports_dir: Path, volume_id=None) -> dict:
    """历次考试按保存归属读取，当前成绩不可用也保留已存正文入口。"""
    root = infer_data_root(repositories.db_path)
    key = (str(repositories.db_path), volume_id, _grading_generation(repositories))
    def prepare():
        summaries = []
        for row in repositories.sessions.list_grading_sessions():
            if row.get('is_deleted') or (volume_id is not None and str(row.get('curriculum_volume_id') or '') != volume_id):
                continue
            sid = int(row['id'])
            data = assemble_session_analysis(repositories, sid, data_root=root, page_only=True)
            summaries.append(dict(session_id=sid, session_name=data.session_name, graded_at=data.graded_at,
                max_score=data.full_score, scores={student.student_id: student.student_score for student in data.students},
                skipped={int(item['student_id']): item['reason'] for item in data.skipped},
                changed_at=_student_change_times(repositories, sid)))
        return summaries

    store = PersonalReportStore(Path(reports_dir))
    items = []
    for entry in _cached_context(_semester_summaries, key, prepare):
        saved = store.load(entry['session_id'], student_id)
        state = resolve_result_state(saved, 'personal_report',
                                     current_changed_at=entry['changed_at'].get(student_id))
        score = entry['scores'].get(student_id)
        if state['status'] == 'missing':
            if student_id in entry['skipped']:
                state = dict(status='unavailable', generated_at=None, reason=entry['skipped'][student_id])
            elif student_id not in entry['scores']:
                continue
        items.append(dict(**{key: entry[key] for key in ('session_id', 'session_name', 'graded_at', 'max_score')},
                          score=score, status=state['status'],
                          generated_at=state.get('generated_at'), reason=(saved or {}).get('read_error') or state.get('reason'),
                          read_error=(saved or {}).get('read_error')))
    items.sort(key=lambda item: (item['graded_at'] or '', item['session_id']))
    return dict(student_id=student_id, sessions=items)


def personal_render_context(repositories, session_id: int, reports_dir: Path) -> dict:
    from backend.reporting.analysis_report_exporter import _load_student_histories, load_session_regions, _load_personal_error_histories
    from backend.class_analysis import ClassAnalysisStateStore, build_cause_inputs
    from backend.session_analysis import enrich_personal_questions, enrich_personal_knowledge
    root = infer_data_root(repositories.db_path)
    store = ClassAnalysisStateStore(reports_dir)
    try:
        mtime = store._path(session_id).stat().st_mtime_ns
    except OSError:
        mtime = 0
    # 原卷状态与其他场次成绩同样影响页面；读取不写缓存文件。
    from backend.files.session_originals import originals_state
    sessions = repositories.sessions.list_grading_sessions()
    snapshot_stamp = None
    if root is not None:
        snapshot = root / "config" / "uploaded" / f"evidence_snapshot-{session_id}.json"
        try:
            snapshot_stat = snapshot.stat()
            snapshot_stamp = (snapshot_stat.st_mtime_ns, snapshot_stat.st_size)
        except OSError:
            pass
    key = (str(repositories.db_path), session_id, mtime, originals_state(root, session_id),
           tuple((s.get('id'), s.get('name'), s.get('graded_at'), s.get('is_deleted')) for s in sessions), _read_generation(repositories, root, reports_dir), snapshot_stamp)
    def prepare():
        data = assemble_session_analysis(repositories, session_id, data_root=root)
        enrich_personal_questions(repositories, data, root)
        # 掌握度在生成时随报告保存；读取只做知识点归属解析，不重算学期掌握度。
        enrich_personal_knowledge(repositories, data, root, include_mastery=False)
        context = dict(data=data, root=root,
            groups=split_session_analysis_by_class(data), histories=_load_student_histories(repositories, data, root),
            regions=load_session_regions(repositories, session_id, data_root=root),
            error_state=store.load(session_id) or {}, error_sources=build_cause_inputs(data))
        context["error_histories"] = _load_personal_error_histories(repositories, context["histories"], session_id, reports_dir, root)
        from backend.session_analysis import question_bank_db_path
        bank_path = question_bank_db_path(Path(repositories.db_path))
        context['step_diagnoses'] = {}
        if bank_path is not None:
            from backend.step_diagnosis import build_session_step_diagnosis
            context['step_diagnoses'] = build_session_step_diagnosis(
                repositories, session_id, student_ids=[student.student_id for student in data.students],
                question_bank_path=bank_path,
            ).students
        return context

    return _cached_context(_contexts, key, prepare)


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
    if student_id in _report_assignment_state(repositories, session_id)[1]:
        raise ValueError('personal_report_unavailable')
    from backend.reporting.analysis_report_exporter import (_render_personal_html, lost_question_shot_specs,
        capture_lost_question_shots)
    from backend.class_analysis import student_error_map
    from backend.files.session_originals import originals_state
    saved = PersonalReportStore(Path(reports_dir)).load(session_id, student_id)
    narrative = saved.get('narrative') if isinstance(saved, dict) else None
    if narrative_mode == 'auto' and not isinstance(narrative, dict):
        if isinstance(saved, dict) and saved.get('read_error'):
            raise ValueError('personal_report_read_error')
        raise ValueError('personal_report_missing')
    context = personal_render_context(repositories, session_id, reports_dir)
    matched = next(((g, s) for g in context["groups"].values()
                    for s in g.students if s.student_id == student_id), None)
    if matched is None:
        if isinstance(narrative, dict) and narrative_mode == 'auto':
            from backend.reporting.analysis_report_exporter import render_saved_narrative
            source = saved.get('source') if isinstance(saved.get('source'), dict) else {}
            session = repositories.sessions.get_grading_session(session_id) or {}
            return render_saved_narrative(narrative, title='个人报告',
                owner=source.get('student_name') or f'学生编号 {student_id}',
                session_name=source.get('session_name') or session.get('name') or f'考试编号 {session_id}',
                generated_at=saved.get('generated_at'))
        raise ValueError("personal_report_unavailable")
    group, student = matched
    # 其他学生只参与已经算出的匿名统计；单生渲染不复制全班步骤与历次证据。
    group = copy.deepcopy(group, {id(s): s for s in group.students})
    student = copy.deepcopy(student)
    # 掌握度随报告生成时保存；旧报告没有快照时保留本卷范围并注明，不重算。
    knowledge = saved.get("knowledge") if isinstance(saved, dict) else None
    if isinstance(knowledge, dict):
        if isinstance(knowledge.get("structure"), dict):
            group.knowledge_structure = knowledge["structure"]
        if isinstance(knowledge.get("mastery"), dict):
            student.knowledge_mastery = knowledge["mastery"]
        if isinstance(knowledge.get("portrait"), dict):
            student.portrait_mastery = knowledge["portrait"]
    else:
        group.knowledge_structure = {
            **(group.knowledge_structure or {}),
            "note": "生成个人报告后显示当时的掌握度；下方保留本卷考查范围与得分。",
        }
    released = originals_state(context["root"], session_id) in {"clearing", "cleared"}
    page_assets: dict | None = None
    kwargs = dict(regions=context["regions"], data_root=context["root"], include_full=True)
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
    error_map = student_error_map(context["error_state"], student, context["error_sources"], context["data"])
    error_history = context["error_histories"].get(student_id)
    return _render_personal_html(group, student, narrative if narrative_mode == "auto" else None, shots,
        history=context["histories"].get(student_id, []), error_map=error_map, error_history=error_history,
        online=online, review_links=review_links, originals_released=released,
        step_diagnoses=context["step_diagnoses"].get(student_id),
        page_assets=None if online else page_assets,
        narrative_saved_at=saved.get("generated_at") if isinstance(saved, dict) else None)


def personal_report_knowledge_candidates(reports_dir: Path, session_id: int) -> list[int]:
    """Saved report files that have a narrative but no knowledge snapshot yet."""
    session_dir = PersonalReportStore(Path(reports_dir))._session_dir(session_id)
    candidates = []
    try:
        files = sorted(session_dir.glob("*.json"))
    except OSError:
        return candidates
    for file in files:
        try:
            payload = json.loads(file.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            continue
        if not (isinstance(payload, dict) and isinstance(payload.get("narrative"), dict)):
            continue
        if "knowledge" in payload:
            continue
        try:
            candidates.append(int(file.stem))
        except ValueError:
            continue
    return candidates


def backfill_personal_report_knowledge(
    repositories, session_id: int, reports_dir: Path,
) -> dict:
    """Attach the generation-time knowledge snapshot to saved reports lacking it.

    Read path never writes; this explicit maintenance routine assembles the
    session once and reuses the same enrich call as report generation.
    """
    store = PersonalReportStore(Path(reports_dir))
    candidates = personal_report_knowledge_candidates(reports_dir, session_id)
    result = {"candidates": len(candidates), "attached": 0, "missing": []}
    if not candidates:
        return result
    root = infer_data_root(repositories.db_path)
    data = assemble_session_analysis(repositories, int(session_id), data_root=root)
    from backend.session_analysis import enrich_personal_knowledge
    enrich_personal_knowledge(
        repositories, data, root, student_ids=set(candidates), include_mastery=True,
    )
    by_student = {student.student_id: student for student in data.students}
    from backend.reporting.analysis_report_exporter import personal_knowledge_snapshot
    for student_id in candidates:
        student = by_student.get(student_id)
        if student is None:
            result["missing"].append(student_id)
            continue
        if store.attach_knowledge(
            session_id, student_id, personal_knowledge_snapshot(data, student)
        ):
            result["attached"] += 1
    return result
