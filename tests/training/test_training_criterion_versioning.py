from __future__ import annotations
import json
from pathlib import Path
import pytest
from question_bank.database.schema import connect, initialize_database
from question_bank.models.tag_schema import TaggingContext
from question_bank.training_criteria import ApprovedCriterionMissing, CriterionReviewCommand, QuestionAnalysisInput, TrainingCriteriaDraft, TrainingCriterionModule


def _seed(database: Path, count: int = 8) -> None:
    initialize_database(database)
    with connect(database) as connection:
        paper_id = connection.execute(
            """
            INSERT INTO papers (title, import_status)
            VALUES ('P4-10 合成试卷', 'completed')
            """
        ).lastrowid
        (
            connection.executemany(
                """
            INSERT INTO questions (
                id, paper_id, question_number, question_type,
                question_text, answer_text
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
                (
                    (
                        index,
                        paper_id,
                        str(index),
                        "计算题",
                        f"合成题目 {index}",
                        f"合成答案 {index}",
                    )
                    for index in range(1, count + 1)
                ),
            ),
        )


def _question(
    question_id: int,
    *,
    question_type: str = "计算题",
    text: str = "解方程 x+1=2。",
    answer: str = "x=1",
    has_images: bool = False,
) -> QuestionAnalysisInput:
    return QuestionAnalysisInput(
        question_id=question_id,
        tagging_context=TaggingContext(
            question_text=text,
            answer_text=answer,
            question_type=question_type,
            question_number=str(question_id),
            has_images=has_images,
        ),
    )


def _draft(
    question: QuestionAnalysisInput,
    *,
    points: list[dict[str, object]] | None = None,
) -> TrainingCriteriaDraft:
    return TrainingCriteriaDraft.from_model_dict(
        {
            "schema_version": "training-criteria-draft-v1",
            "question_id": question.question_id,
            "points": points
            or [
                {
                    "point_id": "p-relation",
                    "target": "建立等量关系",
                    "observable_evidence": "列出正确方程",
                    "equivalent_rules": [],
                    "counterexamples": [],
                },
                {
                    "point_id": "p-answer",
                    "target": "得到结论",
                    "observable_evidence": "写出 x=1",
                    "equivalent_rules": ["1=x"],
                    "counterexamples": [],
                },
            ],
            "auxiliary_rules": ["书写清楚但不计入分母"],
            "rationale": "P4-10 合成判定点",
            "confidence": 0.9,
        },
        question=question,
    )


def _propose(
    module: TrainingCriterionModule,
    question: QuestionAnalysisInput,
    *,
    reference: str = "analysis:synthetic:1",
    expected_revision: int | None = None,
) -> dict[str, object]:
    return module.propose(
        question=question,
        draft=_draft(question),
        source_kind="backfill",
        source_reference=reference,
        actor_ref="synthetic-job",
        reason="合成回填",
        expected_revision=expected_revision,
    )


def test_content_change_blocks_freeze_without_stale_marking_on_read(
    tmp_path: Path,
) -> None:
    database = tmp_path / "question-bank.db"
    _seed(database)
    module = TrainingCriterionModule(database)
    original = _question(1)
    proposed = _propose(module, original)
    version_id = proposed["current_version"]["version_id"]
    module.review(
        CriterionReviewCommand(
            1,
            version_id,
            proposed["revision"],
            "approve",
            "local_teacher",
            "通过",
        ),
        question=original,
    )

    changed = _question(1, text="题干已经改变：解方程 x+2=3。")
    workspace = module.read(changed)

    assert workspace["available"] is True
    assert workspace["current_version"]["status"] == "approved"
    assert module.get_version(version_id)["status"] == "approved"
    confirmed = module.get_version(version_id)
    with pytest.raises(ApprovedCriterionMissing) as exc:
        module.freeze((changed,))
    assert exc.value.question_ids == (1,)

    module.propose(
        question=changed,
        draft=_draft(changed),
        source_kind="backfill",
        source_reference="analysis:synthetic:2",
        actor_ref="synthetic-job",
        reason="内容变化后重新生成",
    )
    assert module.get_version(version_id) == confirmed
    assert module.read(changed)["approved_version"] == confirmed
    assert module.freeze((changed,))[0]["version_id"] != version_id


def _current_evidence(database: Path):
    from question_bank.training_criteria.adapters import QuestionAnalysisInputLoader
    from question_bank.solution_evidence.contracts import QuestionSolutionEvidence
    from question_bank.solution_evidence.repository import SolutionEvidenceRepository
    from tests.test_api_training_routes import solution_evidence_semantics__evidence_payload as _evidence_payload, solution_evidence_semantics_Resolver as Resolver

    question = QuestionAnalysisInputLoader(db_path=database, data_root=database.parent).load((1,))[0]
    evidence = QuestionSolutionEvidence.from_model_dict(
        _evidence_payload(1), question_id=1,
        source_content_hash=question.criterion_source_content_hash, resolver=Resolver(),
    )
    identifier = SolutionEvidenceRepository(database).save(
        evidence, source_kind="combined_model", source_reference="TEST-current-evidence", created_by="TEST-model",
    )
    return question, evidence, identifier


def test_teacher_can_confirm_current_evidence_and_later_models_preserve_decision(tmp_path):
    from dataclasses import replace
    from question_bank.solution_evidence.repository import SolutionEvidenceRepository

    database = tmp_path / "TEST-teacher.db"
    _seed(database, 1)
    question, evidence, identifier = _current_evidence(database)
    module = TrainingCriterionModule(database)
    current = module.read(question)
    frozen = module.freeze((question,))[0]
    approved = module.review(
        CriterionReviewCommand(1, identifier, current["revision"], "approve", "TEST-teacher", "TEST-confirm"),
        question=question,
    )
    assert approved["approved_version"]["version_id"] == identifier
    first = evidence.parts[0]
    changed = replace(evidence, parts=(replace(first, evidence_points=(
        replace(first.evidence_points[0], target="模型后续建议"),)),))
    SolutionEvidenceRepository(database).save(
        changed, source_kind="combined_model", source_reference="TEST-later-model", created_by="TEST-model",
    )
    assert module.freeze((question,))[0]["criteria"]["points"][0]["target"] == "正确移项"
    assert frozen["criteria"]["points"][0]["target"] == "正确移项"


def test_teacher_edits_from_current_evidence_without_losing_frozen_parent(tmp_path):
    import copy

    database = tmp_path / "TEST-edit.db"
    _seed(database, 1)
    question, _, identifier = _current_evidence(database)
    module = TrainingCriterionModule(database)
    current = module.read(question)
    payload = copy.deepcopy(current["current_version"]["criteria"])
    payload["points"][0]["target"] = "教师修改的判定要求"
    edited = module.edit(
        question=question, criteria=payload, expected_revision=current["revision"],
        parent_version_id=identifier, request_token="a" * 32, actor_ref="TEST-teacher", reason="TEST-edit",
    )
    assert edited["current_version"]["criteria"]["points"][0]["target"] == "教师修改的判定要求"
    assert module.read(question)["available"] is True
    assert module.freeze((question,))[0]["criteria"]["points"][0]["target"] == "教师修改的判定要求"
    assert module.get_version(identifier)["criteria"]["points"][0]["target"] == "正确移项"
    # 题面变化后 head revision 与工作区不再一致；教师保存仍按读取到的修订号通过，
    # 保存后的修订号直接用于确认。
    from question_bank.training_criteria.adapters import QuestionAnalysisInputLoader
    with connect(database) as conn:
        conn.execute("UPDATE questions SET question_text=? WHERE id=1", ("题干已更新，判定点不变。",))
    changed = QuestionAnalysisInputLoader(db_path=database, data_root=database.parent).load((1,))[0]
    drifted = module.read(changed)
    resaved = module.edit(
        question=changed, criteria=payload, expected_revision=drifted["revision"],
        parent_version_id=edited["current_version"]["version_id"], request_token="b" * 32,
        actor_ref="TEST-teacher", reason="TEST-edit-after-drift",
    )
    approved = module.review(
        CriterionReviewCommand(1, resaved["current_version"]["version_id"], resaved["revision"],
                               "approve", "TEST-teacher", "TEST-approve"),
        question=changed,
    )
    assert approved["approved_version"]["version_id"] == resaved["current_version"]["version_id"]


def _changed_saved_draft(question, label):
    payload = _draft(question).to_dict()
    payload["points"][0]["target"] = label
    return TrainingCriteriaDraft.from_model_dict({k: payload[k] for k in ("schema_version", "question_id", "points", "auxiliary_rules", "rationale", "confidence")}, question=question)


def _saved_criterion_rows(path):
    with connect(path) as connection:
        return [dict(row) for row in connection.execute("SELECT * FROM training_criterion_versions ORDER BY version_number")]


def test_successful_model_redos_replace_one_unadopted_result_and_failed_redos_preserve_it(tmp_path, monkeypatch):
    import question_bank.training_criteria.versioning as versioning
    path = tmp_path / "TEST-one-criterion.db"; _seed(path)
    module = TrainingCriterionModule(path, data_root=tmp_path)
    question = _question(1)
    first = _propose(module, question)
    identifier = first["current_version"]["version_id"]
    second = module.propose(question=question, draft=_changed_saved_draft(question, "TEST-second-goal"),
        source_kind="backfill", source_reference="TEST-redo-2", actor_ref="TEST-model", reason="TEST-redo",
        expected_revision=first["revision"])
    assert second["current_version"]["version_id"] == identifier
    assert second["current_version"]["criteria"]["points"][0]["target"] == "TEST-second-goal"
    assert len(_saved_criterion_rows(path)) == 1
    before = _saved_criterion_rows(path)
    invalid_question = _question(1, question_type="选择题", answer="A")
    with pytest.raises(versioning.CriterionQualityError):
        module.propose(question=invalid_question, draft=_draft(invalid_question), source_kind="backfill",
            source_reference="TEST-invalid-redo", actor_ref="TEST-model", reason="TEST-invalid")
    assert _saved_criterion_rows(path) == before
    assert module.read(question)["revision"] == second["revision"]
    monkeypatch.setattr(versioning, "_event", lambda *_args, **_kwargs: (_ for _ in ()).throw(OSError("TEST-event-failure")))
    with pytest.raises(OSError, match="TEST-event-failure"):
        module.propose(question=question, draft=_changed_saved_draft(question, "TEST-third-goal"),
            source_kind="backfill", source_reference="TEST-redo-failed-save", actor_ref="TEST-model", reason="TEST-failure")
    assert _saved_criterion_rows(path) == before
    assert module.read(question)["revision"] == second["revision"]


@pytest.mark.parametrize("reference_kind", ["foreign_key", "exam_snapshot"])
def test_historical_criterion_reference_remains_unchanged_when_model_redoes(tmp_path, reference_kind):
    path = tmp_path / "TEST-frozen-criterion.db"; _seed(path)
    module = TrainingCriterionModule(path, data_root=tmp_path); question = _question(1)
    first = _propose(module, question); identifier = first["current_version"]["version_id"]
    frozen = module.get_version(identifier)
    snapshot = tmp_path / "config" / "uploaded" / "evidence_snapshot-TEST-exam.json"
    if reference_kind == "foreign_key":
        with connect(path) as connection:
            connection.execute("CREATE TABLE TEST_frozen_criteria(reference TEXT REFERENCES training_criterion_versions(version_id),snapshot_json TEXT)")
            connection.execute("INSERT INTO TEST_frozen_criteria VALUES(?,?)", (identifier, json.dumps(frozen)))
    else:
        snapshot.parent.mkdir(parents=True)
        snapshot.write_text(json.dumps({"questions": {"Q1": {"source_evidence_version_id": identifier, "criteria": frozen}}}), encoding="utf-8")
        original_snapshot = snapshot.read_bytes()
    second = module.propose(question=question, draft=_changed_saved_draft(question, "TEST-new-after-history"),
        source_kind="backfill", source_reference="TEST-after-history", actor_ref="TEST-model", reason="TEST-redo")
    assert second["current_version"]["version_id"] != identifier
    assert module.get_version(identifier) == frozen
    assert len(_saved_criterion_rows(path)) == 2
    if reference_kind == "exam_snapshot":
        assert snapshot.read_bytes() == original_snapshot
    with connect(path) as connection:
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []


def _next_model_evidence(evidence, label):
    from dataclasses import replace
    part = evidence.parts[0]
    return replace(evidence, parts=(replace(part, evidence_points=(replace(part.evidence_points[0], target=label),)),))


def test_unadopted_model_evidence_is_one_current_result_and_save_failure_rolls_back(tmp_path, monkeypatch):
    from question_bank.solution_evidence.repository import SolutionEvidenceRepository
    from question_bank.solution_evidence import knowledge_links
    path = tmp_path / "TEST-one-model-evidence.db"; _seed(path, 1)
    from tests.current_knowledge_support import install_current_knowledge
    source_release = install_current_knowledge(path)
    _question_input, original, identifier = _current_evidence(path)
    # A storage-only publication source is not adoption or frozen history.
    with connect(path) as connection:
        connection.execute("INSERT INTO knowledge_graph_releases(release_id,schema_version,taxonomy_revision,content_hash,payload_json,source_reference,created_by) "
            "VALUES('kgr_TEST-shared','knowledge-graph-release-v1',3,?,'{}','TEST-share','test')", ('f' * 64,))
        connection.execute("INSERT INTO evidence_link_release_sources(evidence_version_id,question_id,graph_release_id,source_release_id,effective_only) "
            "VALUES(?,1,'kgr_TEST-shared',?,0)", (identifier, source_release))
    repository = SolutionEvidenceRepository(path, data_root=tmp_path)
    second = _next_model_evidence(original, "TEST-second-model-result")
    updated_id = repository.save(second, source_kind="combined_model", source_reference="TEST-second-model", created_by="TEST-model")
    assert updated_id == second.version_id
    assert updated_id != identifier
    with connect(path) as connection:
        before = [dict(row) for row in connection.execute("SELECT * FROM question_solution_evidence_versions")]
        assert len(before) == 1
        assert before[0]["evidence_version_id"] == updated_id
        assert connection.execute("SELECT COUNT(*) FROM evidence_link_release_sources").fetchone()[0] == 0
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []
    monkeypatch.setattr(knowledge_links, "project_embedded_links", lambda *_a, **_kw: (_ for _ in ()).throw(OSError("TEST-projection-failure")))
    with pytest.raises(OSError, match="TEST-projection-failure"):
        repository.save(_next_model_evidence(original, "TEST-failed-third"), source_kind="combined_model",
            source_reference="TEST-failed-model-save", created_by="TEST-model")
    with connect(path) as connection:
        assert [dict(row) for row in connection.execute("SELECT * FROM question_solution_evidence_versions")] == before
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []
