from __future__ import annotations
import hashlib
import json
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
import pytest
from question_bank.database.schema import connect
from question_bank.knowledge_graph_release import bootstrap_release, load_release_for_taxonomy_revision
from question_bank.knowledge_graph_release.contracts import KnowledgeGraphRelease
from question_bank.recommendation.personalized import PersonalizedRecommendationConfig, PersonalizedRecommendationModule, RecommendationEditCommand, RecommendationEditInvalid, RecommendationRevisionConflict
from question_bank.stored_json import load_stored_json
from question_bank.training_criteria import QuestionAnalysisInputLoader


NOW = datetime(2026, 7, 30, 8, 0, tzinfo=UTC)


LOCAL_ONE = "ki_00000000000000000000000000000001"


LOCAL_TWO = "ki_00000000000000000000000000000002"


BNU_CHAPTER4 = "kp_bnu24_math_g7_lower_4"


BNU_TARGET = "sk_bnu24_math_g7_lower_4_2_101"


BNU_PREREQ_NEAR = "sk_bnu24_math_g7_lower_4_1_101"


BNU_PREREQ_EARLIER = "sk_bnu24_math_g7_lower_4_1_102"


BNU_TRANSFER_SIBLING = "sk_bnu24_math_g7_lower_4_3_101"


BNU_TRANSFER_OTHER = "sk_bnu24_math_g7_lower_4_1_01"


BNU_OTHER_CHAPTER = "sk_bnu24_math_g7_lower_5_1_101"


SK_LINEAR = "sk_alg_linear_equation"


SK_CONGRUENCE = "sk_geo_triangle_congruence"


SK_CONSTRUCTION = "sk_geo_construction"


SK_FUN_LINEAR = "sk_fun_linear"


SK_PARENTS = {
    SK_LINEAR: "kp_bnu24_math_g7_upper_5_2_1",
    SK_CONGRUENCE: "kp_bnu24_math_g7_lower_4_3_9",
    SK_CONSTRUCTION: "kp_bnu24_math_g7_lower_4_3_4",
    SK_FUN_LINEAR: "kp_bnu24_math_g8_upper_4_2_2",
}


def _install_release_with_skills(
    db_path: Path, *, revision: int, skill_parents: dict[str, str]
) -> None:
    """Bootstrap a test release that adds synthetic skill nodes under parents."""
    release = load_release_for_taxonomy_revision(revision)
    payload = release.to_dict()
    payload.pop("content_hash", None)
    source_id = str(payload["sources"][0]["source_id"])
    payload["release_id"] = f"{payload['release_id']}-skill-test"
    for node in payload["core_nodes"]:
        node.setdefault("exclude_scope", "无排除范围")
    existing_keys = {str(node["stable_key"]) for node in payload["core_nodes"]}
    payload["core_nodes"] = [
        *payload["core_nodes"],
        *(
            {
                "stable_key": key,
                "display_name": f"合成技能 {key}",
                "aliases": [],
                "node_kind": "skill",
                "status": "active",
                "definition": "合成测试技能",
                "include_scope": "合成测试技能范围",
                "exclude_scope": "无排除范围",
                "curriculum_anchors": [f"合成锚点/{key}"],
                "observable_evidence": "合成技能证据",
                "rationale": "合成技能节点",
                "evidence_source_ids": [source_id],
            }
            for key in skill_parents
        ),
        *(
            {
                "stable_key": parent,
                "display_name": f"合成主题 {parent}",
                "aliases": [],
                "node_kind": "core",
                "status": "active",
                "definition": "合成测试主题",
                "include_scope": "合成测试主题范围",
                "exclude_scope": "无排除范围",
                "curriculum_anchors": [f"合成锚点/{parent}"],
                "observable_evidence": "合成主题证据",
                "rationale": "合成主题节点",
                "evidence_source_ids": [source_id],
            }
            for parent in set(skill_parents.values())
            if parent not in existing_keys
        ),
    ]
    payload["relations"] = [
        *payload["relations"],
        *(
            {
                "relation_key": hashlib.sha256(
                    f"rel-skill-{key}".encode()
                ).hexdigest(),
                "source_key": key,
                "target_key": parent,
                "relation_type": "parent",
                "rationale": "合成技能归属",
                "basis_kind": "curriculum_structure",
                "strength": "required",
                "evidence_source_ids": [source_id],
                "source_locator": "合成来源定位",
            }
            for key, parent in skill_parents.items()
        ),
    ]
    bootstrap_release(
        Path(db_path),
        KnowledgeGraphRelease.from_mapping(payload),
        actor_ref="test-suite",
        source_reference="synthetic-skill-test-release",
        reason="install skill test release",
    )




@pytest.mark.parametrize("mismatch", ["missing", "version"])
def test_unaligned_exam_source_does_not_borrow_current_question_meaning(mismatch):
    module = object.__new__(PersonalizedRecommendationModule)
    source = {"bank_question_id": 900, "evidence_version_id": "frozen-version",
              "evidence_part_id": "part1", "direct_keys": [BNU_TARGET],
              "target_facets": [{"part_id": "part1", "direct_keys": [BNU_TARGET]}],
              "practice_observations_by_key": {}, "direct_fine_terms": []}
    if mismatch != "missing":
        source[{"version": "evidence_version_id", "part": "evidence_part_id",
                "question": "bank_question_id"}[mismatch]] = "other"
    metadata = {900: {"direct_keys": [BNU_PREREQ_NEAR], "parts": [],
        "exam_sources": {} if mismatch == "missing" else {"1": {"EX": source}}}}
    ref = {"session_id": 1, "question_id": "EX", "bank_question_id": 900,
           "source_kind": "current_exam", "assessment": {"part_id": "exam-part",
               "evidence_part_id": "part1", "evidence_version_id": "frozen-version"},
           "direct_keys": [BNU_PREREQ_NEAR], "target_facets": [{"direct_keys": [BNU_PREREQ_NEAR]}]}
    enriched = module._enrich_source_ref(ref, metadata)
    assert enriched["direct_keys"] == [] and enriched["target_facets"] == []
    assert enriched["practice_observations_by_key"] == {}
    assert enriched["task_evidence_version_matches"] is False
    assert enriched["source_alignment_reason"] == (
        "frozen_source_missing" if mismatch == "missing" else "frozen_source_mismatch")


@pytest.fixture()
def bnu24_difficulty_module(
    tmp_path: Path,
    question_bank_database,
) -> PersonalizedRecommendationModule:
    data_root = tmp_path / "data"
    # Match the application layout for services that receive only the database path.
    db_path = data_root / "databases" / "question_bank.db"
    question_bank_database(db_path, taxonomy_revision=7)
    _seed_bnu24_difficulty_sources(db_path, data_root)
    return PersonalizedRecommendationModule(
        db_path=db_path,
        data_root=data_root,
        clock=lambda: NOW,
    )


def _seed_recommendation_sources(db_path: Path, data_root: Path) -> None:
    questions = (
        (1, "1", "单项选择题", "坐标基础选择题", "4"),
        (2, "2", "填空题", "代数基础填空题", "3"),
        (3, "3", "计算题", "解一元一次方程", "5"),
        (4, "4", "证明题", "证明两个三角形全等", "6"),
        (5, "5", "作图题", "尺规作图", "5"),
        (6, "6", "计算题", "解另一道一元一次方程", "7"),
        (7, "7", "计算题", "解第三道一元一次方程", "8"),
        # 难度天花板下的保底简单题：薄弱学生也应配到合适难度。
        # 题型错开：同一细点同一题型一卷只出一道。
        (8, "8", "计算题", "解基础一元一次方程", "4"),
        (9, "9", "填空题", "再解一道基础一元一次方程", "4"),
        (10, "10", "证明题", "基础全等三角形证明", "4"),
    )
    stable_keys = {
        1: LOCAL_ONE,
        2: LOCAL_TWO,
        3: SK_LINEAR,
        4: SK_CONGRUENCE,
        5: SK_CONSTRUCTION,
        6: SK_LINEAR,
        7: SK_LINEAR,
        8: SK_LINEAR,
        9: SK_LINEAR,
        10: SK_CONGRUENCE,
    }
    with connect(db_path) as connection:
        connection.execute(
            "INSERT INTO papers (id, title, import_status) VALUES (1, '合成题源', 'ready')"
        )
        for stable_key, name in (
            (LOCAL_ONE, "合成基础一"),
            (LOCAL_TWO, "合成基础二"),
        ):
            connection.execute(
                """
                INSERT INTO knowledge_tag_identities (
                    stable_key, display_name, origin, status
                ) VALUES (?, ?, 'local', 'active')
                """,
                (stable_key, name),
            )
        for question_id, number, question_type, text, difficulty in questions:
            connection.execute(
                """
                INSERT INTO questions (
                    id, paper_id, question_number, question_type,
                    question_text, answer_text, difficulty
                ) VALUES (?, 1, ?, ?, ?, '合成答案', ?)
                """,
                (
                    question_id,
                    number,
                    question_type,
                    text,
                    difficulty,
                ),
            )
            tag = connection.execute(
                """
                INSERT INTO question_tags (
                    question_id, tag_type, tag_value, source
                ) VALUES (?, 'knowledge_point', ?, 'synthetic')
                """,
                (question_id, stable_keys[question_id]),
            )
            connection.execute(
                """
                INSERT INTO knowledge_tag_identity_mappings (
                    question_tag_id, stable_key, source_value_snapshot,
                    mapping_source
                ) VALUES (?, ?, ?, 'teacher')
                """,
                (
                    int(tag.lastrowid),
                    stable_keys[question_id],
                    stable_keys[question_id],
                ),
            )
        _insert_relation(
            connection,
            "rel-linear-prerequisite",
            SK_LINEAR,
            LOCAL_TWO,
            "prerequisite",
        )
        _insert_relation(
            connection,
            "rel-congruence-prerequisite",
            SK_CONGRUENCE,
            LOCAL_ONE,
            "prerequisite",
        )
        _insert_relation(
            connection,
            "rel-construction-related",
            SK_CONSTRUCTION,
            SK_CONGRUENCE,
            "related",
        )
        _insert_relation(
            connection,
            "rel-function-prerequisite",
            SK_FUN_LINEAR,
            SK_LINEAR,
            "prerequisite",
        )
        _insert_relation(
            connection,
            "rel-function-related",
            SK_FUN_LINEAR,
            SK_CONSTRUCTION,
            "related",
        )

    _approve_synthetic_criteria(
        db_path,
        data_root,
        tuple(item[0] for item in questions),
    )


def _insert_bnu24_questions(
    connection,
    questions: tuple[tuple[int, str, str, str, str, str], ...],
) -> None:
    connection.execute(
        "INSERT OR IGNORE INTO papers (id, title, import_status)"
        " VALUES (1, 'BNU24合成题源', 'ready')"
    )
    for (
        question_id,
        number,
        question_type,
        text,
        difficulty,
        stable_key,
    ) in questions:
        connection.execute(
            """
            INSERT INTO questions (
                id, paper_id, question_number, question_type,
                question_text, answer_text, difficulty
            ) VALUES (?, 1, ?, ?, ?, '合成答案', ?)
            """,
            (question_id, number, question_type, text, difficulty),
        )
        connection.execute(
            """
            INSERT INTO question_tags (
                question_id, tag_type, tag_value, source
            ) VALUES (?, 'knowledge_point', ?, 'synthetic')
            """,
            (question_id, stable_key),
        )


def _seed_bnu24_difficulty_sources(db_path: Path, data_root: Path) -> None:
    questions = (
        (31, "31", "填空题", "全等三角形性质基础填空", "2", BNU_TARGET),
        (32, "32", "填空题", "全等三角形性质中档填空", "5", BNU_TARGET),
        (33, "33", "填空题", "全等三角形性质拔高填空", "8", BNU_TARGET),
        (41, "41", "填空题", "分割全等图形填空一", "4", BNU_TRANSFER_SIBLING),
        (42, "42", "填空题", "分割全等图形填空二", "5", BNU_TRANSFER_SIBLING),
        (43, "43", "填空题", "分割全等图形填空三", "6", BNU_TRANSFER_SIBLING),
        (44, "44", "填空题", "分割全等图形填空四", "7", BNU_TRANSFER_SIBLING),
        (45, "45", "填空题", "分割全等图形填空五", "8", BNU_TRANSFER_SIBLING),
        (46, "46", "填空题", "分割全等图形填空六", "9", BNU_TRANSFER_SIBLING),
        (51, "51", "填空题", "全等三角形概念基础填空", "3", BNU_PREREQ_NEAR),
        (52, "52", "填空题", "全等三角形概念中档填空", "6", BNU_PREREQ_NEAR),
    )
    with connect(db_path) as connection:
        _insert_bnu24_questions(connection, questions)
    _approve_synthetic_criteria(
        db_path,
        data_root,
        tuple(item[0] for item in questions),
    )


def _approve_synthetic_criteria(
    db_path: Path,
    data_root: Path,
    question_ids: tuple[int, ...],
) -> None:
    loader = QuestionAnalysisInputLoader(
        db_path=db_path,
        data_root=data_root,
    )
    loaded = loader.load(question_ids)
    from question_bank.current_knowledge import CurrentKnowledgeResolver

    resolver = CurrentKnowledgeResolver.from_active_database(db_path)
    with connect(db_path, data_root=data_root) as connection:
        for question in loaded:
            keys = sorted(
                {
                    identity.stable_key
                    for tag in connection.execute(
                        "SELECT tag_value FROM question_tags WHERE question_id = ? AND tag_type IN ('knowledge_point', 'canonical_knowledge_id')",
                        (question.question_id,),
                    ).fetchall()
                    for identity in resolver.resolve(tag["tag_value"])
                }
            )
            kind = connection.execute(
                "SELECT question_type FROM questions WHERE id = ?",
                (question.question_id,),
            ).fetchone()[0]
            version_id = hashlib.sha256(
                f"criterion:{question.question_id}".encode()
            ).hexdigest()
            criteria = {
                "schema_version": "training-criteria-draft-v1",
                "question_id": question.question_id,
                "source_content_hash": question.criterion_source_content_hash,
                "question_type": question.question_type_group,
                "points": [
                    {
                        "point_id": "p1",
                        "target": "完成题目要求",
                        "observable_evidence": "答案中有可核对结果",
                        "equivalent_rules": [],
                        "counterexamples": [],
                    }
                ],
                "auxiliary_rules": [],
                "rationale": "合成测试判定点",
                "confidence": 1.0,
                "source_kind": "confirmed_rubric_adapter",
                "solution_evidence": {
                    "parts": [
                        {
                            "part_id": "part1",
                            "response_mode": "exact_objective"
                            if any(word in kind for word in ("选择", "填空"))
                            else "process_required",
                            "evidence_points": [
                                {
                                    "target": "计算并说明数量关系",
                                    "observable_evidence": "写出等式、依据和单位",
                                    "fine_term_links": [
                                        {
                                            "fine_term_id": key,
                                            "role": "direct",
                                            "core_resolution": {
                                                "status": "resolved",
                                                "stable_keys": [key],
                                            },
                                        }
                                        for key in keys
                                    ],
                                }
                            ],
                        }
                    ]
                },
            }
            criteria_json = json.dumps(
                criteria,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            )
            connection.execute(
                """
                INSERT INTO training_criterion_versions (
                    version_id, question_id, version_number,
                    source_content_hash, schema_version, status,
                    source_kind, source_reference, criteria_json,
                    criteria_hash, quality_status, created_by,
                    decision_by, decision_note, decided_at
                ) VALUES (?, ?, 1, ?, 'training-criteria-draft-v1',
                          'approved', 'teacher_manual', ?, ?, ?,
                          'passed', 'synthetic', 'teacher-1',
                          'synthetic approval', datetime('now','localtime'))
                """,
                (
                    version_id,
                    question.question_id,
                    question.criterion_source_content_hash,
                    f"synthetic:{question.question_id}",
                    criteria_json,
                    hashlib.sha256(criteria_json.encode()).hexdigest(),
                ),
            )
            connection.execute(
                """
                INSERT INTO training_criterion_heads (
                    question_id, current_version_id, approved_version_id,
                    current_source_hash, revision
                ) VALUES (?, ?, ?, ?, 1)
                """,
                (
                    question.question_id,
                    version_id,
                    version_id,
                    question.criterion_source_content_hash,
                ),
            )


def _insert_relation(
    connection,
    relation_id: str,
    source_key: str,
    target_key: str,
    relation_type: str,
) -> None:
    if relation_type == "related" and source_key > target_key:
        source_key, target_key = target_key, source_key
    connection.execute(
        """
        INSERT INTO knowledge_relations (
            relation_id, source_key, target_key, relation_type,
            status, source_kind, rationale, decision_by,
            decision_note, decided_at
        ) VALUES (?, ?, ?, ?, 'confirmed', 'teacher',
                  '合成已确认关系', 'teacher-1',
                  '合成确认', datetime('now','localtime'))
        """,
        (relation_id, source_key, target_key, relation_type),
    )


def _diagnosis(
    *,
    student_ids: tuple[str, ...] = (
        "SYN-S01",
        "SYN-S02",
        "SYN-S03",
        "SYN-S04",
        "SYN-S05",
    ),
) -> dict[str, object]:
    weaknesses = {
        "SYN-S01": "一元一次方程",
        "SYN-S02": "三角形全等",
        "SYN-S03": "尺规作图",
        "SYN-S04": "一次函数",
    }
    students = []
    for index, student_id in enumerate(student_ids, start=1):
        weak = weaknesses.get(student_id)
        students.append(
            {
                "student_id": student_id,
                "student_code": f"S{index:02d}",
                "student_name": f"合成学生{index}",
                "class_id": "SYN-C01",
                "weak_points": (
                    []
                    if weak is None
                    else [
                        {
                            "knowledge_key": {
                                "一元一次方程": SK_LINEAR,
                                "三角形全等": SK_CONGRUENCE,
                                "尺规作图": SK_CONSTRUCTION,
                                "一次函数": SK_FUN_LINEAR,
                            }[weak],
                            "knowledge_point": weak,
                            "mastery": 0.35 + index / 100,
                            "evidence_count": 2,
                            "source_question_refs": [
                                {
                                    "session_id": 1,
                                    "question_id": f"EX-{index}",
                                    "score_awarded": 4,
                                    "full_score": 10,
                                    "source_kind": "current_exam",
                                    "question_difficulty": 6
                                    if student_id == "SYN-S02"
                                    else 5,
                                    "direct_fine_terms": [
                                        {
                                            "一元一次方程": SK_LINEAR,
                                            "三角形全等": SK_CONGRUENCE,
                                            "尺规作图": SK_CONSTRUCTION,
                                            "一次函数": SK_FUN_LINEAR,
                                        }[weak]
                                    ],
                                }
                            ],
                            "actionable_reasons": ["合成掌握证据偏弱"],
                        }
                    ]
                ),
            }
        )
    return {
        "students": students,
        "exam_scope": {"mode": "current", "session_ids": [1]},
        "_mastery_session_times": {"1": "2026-07-20T08:00:00+08:00"},
    }


@pytest.fixture()
def direct_module(bnu24_difficulty_module):
    module = bnu24_difficulty_module
    rows = [
        (
            100 + i,
            str(100 + i),
            "填空题",
            f"合成直角三角形长度应用：已知一边{i + 20}，列式求另一边",
            str(7 + i % 2),
            BNU_TARGET,
        )
        for i in range(14)
    ]
    rows += [
        (
            200 + i,
            str(200 + i),
            "解答题",
            f"合成全等对应边长度：已知一边{i + 30}，求对应边",
            "5",
            BNU_PREREQ_NEAR,
        )
        for i in range(4)
    ]
    rows += [
        (300, "300", "填空题", "判定三角形是否为直角三角形", "7", BNU_TARGET),
        (301, "301", "填空题", "利用面积差求阴影面积", "7", BNU_TARGET),
    ]
    rows += [
        (400 + i, str(400 + i), "填空题", text, "8", BNU_TARGET)
        for i, text in enumerate(
            [
                "由折叠纸片后的重合位置推算动点范围",
                "在坐标系中分析路径的最短长度",
                "利用池塘里的芦苇弯折建立方程",
                "根据斜坡倾斜角分析道路之间的距离",
            ]
        )
    ]
    with connect(module.db_path) as conn:
        _insert_bnu24_questions(
            conn,
            tuple(
                rows
                + [
                    (
                        900,
                        "17",
                        "解答题",
                        "合成错题：折断树高，列直角三角形方程求长度",
                        "8",
                        BNU_TARGET,
                    ),
                    (
                        901,
                        "18",
                        "解答题",
                        "合成错题：全等三角形对应边求值",
                        "5",
                        BNU_PREREQ_NEAR,
                    ),
                ]
            ),
        )
        for qid, *_ in rows:
            method = (
                "直角三角形列式求长度"
                if qid < 200
                else "全等对应边"
                if qid < 300
                else "逆定理判定"
                if qid == 300
                else "面积计算"
            )
            conn.execute(
                "INSERT INTO question_tags(question_id,tag_type,tag_value,source) VALUES (?,'method',?,'synthetic')",
                (qid, method),
            )
        for qid, method in ((900, "直角三角形列式求长度"), (901, "全等对应边")):
            conn.execute(
                "INSERT INTO question_tags(question_id,tag_type,tag_value,source) VALUES (?,'method',?,'synthetic')",
                (qid, method),
            )
    _approve_synthetic_criteria(
        module.db_path, module.data_root, tuple(row[0] for row in rows)
    )
    return module


def _direct_diagnosis(entries=(("A", 0.9, 900, BNU_TARGET),)):
    return {
        "exam_scope": {"mode": "current", "session_ids": [1]},
        "students": [
            {
                "student_id": sid,
                "student_name": f"合成学生{sid}",
                "class_id": "synthetic",
                "score_rate": rate,
                "weak_points": [
                    {
                        "knowledge_key": key,
                        "knowledge_point": key,
                        "mastery": 0.8 if rate is None else rate,
                        "evidence_count": 1,
                        "source_question_refs": [
                            {
                                "session_id": 1,
                                "question_id": f"Q{source}",
                                "bank_question_id": source,
                                "full_score": 5,
                                "score_awarded": 4,
                                "score_rate": 0.8,
                                "source_kind": "current_exam",
                                "assessment": {
                                    "granularity": "part",
                                    "part_id": "part1",
                                    "eligible": True,
                                    "evidence_weight": 1,
                                },
                            }
                        ],
                    }
                ],
            }
            for sid, rate, source, key in entries
        ],
    }


def _make_direct(module, *, diagnosis=None, token="a", **settings):
    return module.create(
        request_token=token * 32,
        diagnosis=diagnosis or _direct_diagnosis(),
        config=PersonalizedRecommendationConfig(
            **{"question_count": 8, "scope_keys": (BNU_CHAPTER4,),
               "max_questions_per_skill": 8, **settings}
        ),
        actor_ref="synthetic",
    )




def test_saved_lock_replace_exclude_and_revision_guard(direct_module, monkeypatch):
    draft = _make_direct(direct_module, difficulty_max=10)
    item = next(
        q for q in draft["students"][0]["items"] if q["question_id"] in range(100, 114)
    )

    def command(action, token, revision, replacement=None):
        return RecommendationEditCommand(
            request_token=token * 32,
            expected_revision=revision,
            action=action,
            student_id="A",
            item_id=item["item_id"],
            actor_ref="synthetic",
            reason="合成验收",
            replacement_question_id=replacement,
        )

    lock = command("lock", "b", 1)
    locked = direct_module.edit(draft["draft_id"], lock)
    with pytest.raises(RecommendationRevisionConflict):
        direct_module.edit(draft["draft_id"], lock)
    with pytest.raises(RecommendationEditInvalid):
        direct_module.edit(draft["draft_id"], command("replace", "c", 2))
    with pytest.raises(RecommendationEditInvalid):
        direct_module.edit(draft["draft_id"], command("exclude", "c", 2))
    from question_bank.services.question_read_service import QuestionBankSnapshotUnavailable

    def unavailable(*args, **kwargs):
        raise QuestionBankSnapshotUnavailable("TEST candidate index unavailable")

    with monkeypatch.context() as source:
        source.setattr(direct_module, "_source_snapshot", unavailable)
        unlocked = direct_module.edit(draft["draft_id"], command("unlock", "d", 2))
    assert unlocked["revision"] == 3
    assert direct_module.get(draft["draft_id"]) == unlocked
    assert not next(q for q in unlocked["students"][0]["items"] if q["item_id"] == item["item_id"])["locked"]
    with pytest.raises(RecommendationEditInvalid):
        direct_module.edit(draft["draft_id"], command("replace", "e", 3, 46))
    other = next(q for q in draft["students"][0]["items"] if q["question_id"] == 300)
    with pytest.raises(RecommendationEditInvalid):
        direct_module.edit(
            draft["draft_id"],
            RecommendationEditCommand(
                request_token="9" * 32,
                expected_revision=3,
                action="replace",
                student_id="A",
                item_id=other["item_id"],
                actor_ref="synthetic",
                reason="不能换入已选题的数字变式",
                replacement_question_id=102,
            ),
        )
    replaced = direct_module.edit(draft["draft_id"], command("replace", "f", 3))
    replacement = next(
        q for q in replaced["students"][0]["items"] if q["item_id"] == item["item_id"]
    )
    assert replacement["question_id"] != item["question_id"]
    assert (
        replacement["target"]["target_difficulty"]
        == item["target"]["target_difficulty"]
    )
    assert replacement["replacement_history"] and replacement["difficulty"] in (7, 8)
    items = replaced["students"][0]["items"]
    assert [q["difficulty"] for q in items] == sorted(q["difficulty"] for q in items)
    assert [q["item_order"] for q in items] == list(range(1, len(items) + 1))
    assert direct_module.get(draft["draft_id"]) == replaced
    assert replaced["students"][0]["coverage"] == draft["students"][0]["coverage"]
    removed = direct_module.edit(draft["draft_id"], command("exclude", "1", 4))
    assert (
        len(removed["students"][0]["items"]) == len(draft["students"][0]["items"]) - 1
    )
    assert direct_module.get(draft["draft_id"]) == removed
    assert [q["item_order"] for q in removed["students"][0]["items"]] == list(
        range(1, len(items))
    )

    remaining = removed["students"][0]["items"][0]
    updated = direct_module.edit(
        draft["draft_id"],
        RecommendationEditCommand(
            request_token="8" * 32,
            expected_revision=5,
            action="exclude",
            student_id="A",
            item_id=remaining["item_id"],
            actor_ref="synthetic",
            reason="移除题目后更新题量说明",
        ),
    )
    assert (
        len(updated["students"][0]["items"]) == len(removed["students"][0]["items"]) - 1
    )
    assert direct_module.get(draft["draft_id"]) == updated
    assert _make_direct(direct_module, difficulty_max=10) == updated
    with connect(direct_module.db_path) as connection:
        saved_history = connection.execute(
            """SELECT e.action, e.before_json, e.after_json, r.draft_json
               FROM personalized_recommendation_events e
               JOIN personalized_recommendation_revisions r
                 ON r.draft_id = e.draft_id AND r.revision = e.resulting_revision
               WHERE e.draft_id = ? ORDER BY e.event_id""",
            (draft["draft_id"],),
        ).fetchall()
    assert [load_stored_json(row["draft_json"]) for row in saved_history] == [
        draft, locked, unlocked, replaced, removed, updated,
    ]
    assert json.loads(saved_history[1]["before_json"])["locked"] is False
    assert json.loads(saved_history[1]["after_json"])["locked"] is True
    with connect(direct_module.db_path) as connection:
        assert {
            str(row[0])
            for row in connection.execute(
                "SELECT DISTINCT typeof(draft_json) "
                "FROM personalized_recommendation_revisions"
            )
        } == {"blob"}

    measured_correct = _direct_diagnosis()
    measured_correct["students"][0]["weak_points"][0]["source_question_refs"][0]["score_awarded"] = 5
    probe = _make_direct(direct_module, diagnosis=measured_correct, token="6",
        remediation_only=True, max_unmeasured_questions=1, difficulty_max=10)
    assert len(probe["students"][0]["items"]) == 1
    novel = probe["students"][0]["items"][0]
    assert novel["practice_purpose"] == "new"
    changed = direct_module.edit(probe["draft_id"], RecommendationEditCommand(
        request_token="7" * 32, expected_revision=1, action="replace", student_id="A",
        item_id=novel["item_id"], actor_ref="synthetic", reason="合成未测目标换题"))
    assert changed["students"][0]["items"][0]["question_id"] != novel["question_id"]
    assert changed["students"][0]["items"][0]["practice_purpose"] == "new"
    assert changed["students"][0]["structure"]["new_practice_count"] == 1
    assert direct_module.get(probe["draft_id"]) == changed

    one_question = _make_direct(direct_module, token="2", purpose="handout", question_count=1,
                                max_questions_per_skill=1, max_written_questions=1, difficulty_max=8,
                                remediation_only=True, loss_step_matching="preferred")
    student = one_question["students"][0]
    assert len(student["items"]) == student["coverage"]["covered_count"] == 1
    empty = direct_module.edit(one_question["draft_id"], RecommendationEditCommand(
        request_token="3" * 32, expected_revision=1, action="exclude", student_id="A",
        item_id=student["items"][0]["item_id"], actor_ref="synthetic", reason="排除唯一补弱题"))
    assert empty["students"][0]["items"] == []
    assert empty["students"][0]["coverage"]["covered_count"] == 0
    assert empty["students"][0]["coverage"]["loss_target_count"] == 1
    assert empty["config"]["loss_step_matching"] == "preferred"
    missing = empty["students"][0]["coverage"]["uncovered"]
    assert [entry["stable_key"] for entry in missing] == [BNU_TARGET]
    assert any(missing[0]["display_name"] in warning for warning in empty["students"][0]["warnings"])
    assert any(missing[0]["display_name"] in warning for warning in empty["warnings"])
    assert direct_module.get(one_question["draft_id"]) == empty

    retained, target = updated["students"][0]["items"][:2]
    with connect(direct_module.db_path) as connection:
        connection.execute("UPDATE questions SET is_deleted=1, updated_at='2030-01-01' WHERE id=?",
                           (retained["question_id"],))
    failed_replace = direct_module.edit(draft["draft_id"], RecommendationEditCommand(
        request_token="4" * 32, expected_revision=updated["revision"], action="replace", student_id="A",
        item_id=target["item_id"], actor_ref="synthetic", reason="保留题来源失效时尝试换题"))
    assert failed_replace == {**updated, "needs_update": True}
    assert direct_module.get(draft["draft_id"]) == failed_replace








def _printed_original_variants(data_root):
    from PIL import Image, ImageChops, ImageDraw
    import numpy as np

    folder = data_root / "question_bank" / "extracted_images"
    folder.mkdir(parents=True, exist_ok=True)
    drawing = Image.new("RGB", (160, 100), "white")
    pen = ImageDraw.Draw(drawing)
    pen.line([(20, 15), (20, 80), (130, 80), (20, 15)], fill="black", width=2)
    pen.text((3, 10), "A", fill="black")
    pen.text((65, 83), "12", fill="black")
    background = Image.new("RGB", drawing.size, "white")
    ImageDraw.Draw(background).text((35, 32), "SYNTHETIC", fill=(205, 220, 235))
    # Same contours with channel-rounding noise across the entire picture.
    # A few dark pixels also have the small tint produced by image encoders.
    encoded_pixels = np.array(drawing)
    encoded_pixels[:, :, 0] = np.maximum(encoded_pixels[:, :, 0].astype(int) - 1, 0)
    encoded_pixels[16, 20] = (11, 20, 8)
    encoded = Image.fromarray(encoded_pixels)
    pale = Image.new("RGB", drawing.size, "white")
    ImageDraw.Draw(pale).text((40, 55), "PRINT", fill=(249, 252, 255))
    encoded = ImageChops.darker(encoded, pale)
    changed = drawing.copy()
    ImageDraw.Draw(changed).line((20, 80, 100, 20), fill="black", width=2)
    label = drawing.copy()
    ImageDraw.Draw(label).rectangle((62, 82, 90, 99), fill="white")
    ImageDraw.Draw(label).text((65, 83), "13", fill="black")
    for name, picture in (
        ("original", drawing),
        ("printed", ImageChops.darker(drawing, background)),
        ("encoded", encoded),
        ("changed", changed),
        ("label", label),
    ):
        picture.save(folder / f"{name}.png")
    stem = "如图，两根竖直杆高分别为9米、4米，杆底相距12米，求两杆顶端的距离。"

    def row(number, name, text=stem):
        path = f"question_bank/extracted_images/{name}.png"
        return {
            "question_number": str(number),
            "question_text": f"{number}. {text}[[IMAGE:{path}]]",
            "has_images": True,
            "image_paths": [path],
        }

    return {
        "original": row(17, "original"),
        "printed": row(39, "printed", "（3分）" + stem),
        "encoded": row(44, "encoded", "（6分）" + stem),
        "numbers": row(40, "printed", stem.replace("12米", "13米")),
        "drawing": row(41, "changed"),
        "label": row(42, "label"),
        "missing": row(43, "missing"),
    }


@pytest.mark.parametrize("shared", [True])
def test_printed_duplicates_are_excluded_from_generation_and_replacement(
    direct_module, shared
):
    from question_bank.recommendation.personalized import _paper_diversity_allowed

    variants = _printed_original_variants(direct_module.data_root)
    rows = [(910, "original"), (911, "encoded"), (912, "drawing")]
    with connect(direct_module.db_path) as conn:
        _insert_bnu24_questions(
            conn,
            tuple(
                (
                    qid,
                    str(qid),
                    "解答题",
                    variants[name]["question_text"],
                    "7",
                    BNU_TARGET,
                )
                for qid, name in rows
            ),
        )
        for qid, name in rows:
            variant = variants[name]
            conn.execute(
                "UPDATE questions SET question_number=?,has_images=1,image_paths=? WHERE id=?",
                (variant["question_number"], json.dumps(variant["image_paths"]), qid),
            )
    _approve_synthetic_criteria(
        direct_module.db_path, direct_module.data_root, (910, 911, 912)
    )
    candidates, _, _ = direct_module._source_snapshot()
    by_id = {q["question_id"]: q for q in candidates}
    assert by_id[910]["duplicate_identity"] != by_id[911]["duplicate_identity"]
    assert by_id[910]["practice_identity"] == by_id[911]["practice_identity"]
    relaxed_skill_cap = PersonalizedRecommendationConfig(max_questions_per_skill=5)
    assert not _paper_diversity_allowed(by_id[911], [by_id[910]], relaxed_skill_cap)
    # Same stem text folds even when the drawing itself differs.
    assert not _paper_diversity_allowed(by_id[912], [by_id[910]], relaxed_skill_cap)
    diagnosis = _direct_diagnosis(
        (("A", 0.9, 900, BNU_TARGET), ("B", 0.9, 900, BNU_TARGET))
    )
    draft = _make_direct(
        direct_module,
        diagnosis=diagnosis,
        paper_mode="shared" if shared else "individual",
        loss_step_matching="required",
    )
    assert draft["config"]["loss_step_matching"] == "preferred"
    for student in draft["students"]:
        chosen = {q["question_id"] for q in student["items"]}
        assert len(chosen & {910, 911, 912}) == 1
    student = draft["students"][0]
    chosen = {q["question_id"] for q in student["items"]}
    duplicate = next(qid for qid in (910, 911, 912) if qid not in chosen)
    other = next(q for q in student["items"] if q["question_id"] not in {910, 911, 912})
    message = (
        "shared paper questions cannot be edited"
        if shared
        else "no approved replacement"
    )
    with pytest.raises(RecommendationEditInvalid, match=message):
        direct_module.edit(
            draft["draft_id"],
            RecommendationEditCommand(
                request_token="c" * 32,
                expected_revision=1,
                action="replace",
                student_id=student["student_id"],
                item_id=other["item_id"],
                actor_ref="synthetic",
                reason="合成重复题换题验证",
                replacement_question_id=duplicate,
            ),
        )
    assert direct_module.get(draft["draft_id"]) == draft


def _seed_handout_pool(module, count=120):
    rows = tuple((1000+i, str(1000+i), "解答题" if i % 5 == 0 else "填空题",
                  f"测例{i:03d}", "7", BNU_TARGET) for i in range(count))
    with connect(module.db_path) as conn:
        _insert_bnu24_questions(conn, rows)
    _approve_synthetic_criteria(module.db_path, module.data_root, tuple(row[0] for row in rows))


def _check_teaching_progress(module, diagnosis, config, client, read_service, rules):
    import sqlite3
    from contextlib import closing
    from question_bank.services.question_projection import projection_path, upgrade_read_models
    from question_bank.services.question_read_service import QuestionBankReadService, QuestionReadFilters

    stems = {
        1100: "过动点作平行线并计算阴影面积",
        1101: "求折叠后两个顶点之间的距离",
        1102: "求两条公共边之间的夹角",
        1103: "两幅图类似，指出图形的相似之处和圆圆的标记",
        1104: "根据测量图求两根支架之间的距离",
        1105: "根据点的坐标求线段长度",
        1106: "求鱼池边缘两处标记之间的距离",
    }
    with connect(module.db_path) as conn:
        _insert_bnu24_questions(conn, tuple((qid, str(qid), "填空题", stem, "7", BNU_TARGET)
                                           for qid, stem in stems.items()))
        conn.execute("UPDATE papers SET grade='八年级',semester='上学期' WHERE id=1")
        conn.executemany(
            "INSERT INTO papers(id,title,grade,semester,import_status) VALUES (?,?,?,?,'ready')",
            [(2, "九下合成卷", "九年级", "下学期"), (3, "合成中考真题", None, None)],
        )
        conn.execute("INSERT INTO question_tags(question_id,tag_type,tag_value,source) "
                     "VALUES (1100,'model','相似三角形模型','synthetic')")
        conn.executemany("UPDATE questions SET paper_id=?,answer_text=? WHERE id=?", [
            (1, "连接两点，得 △BPD∽△APC。", 1101),
            (1, "线段 EF 是这个三角形的中位线。", 1102),
            (1, "先用三角形中位线，再用圆周角求长度。", 1104),
            (2, "使用圆周角定理。", 1105),
            (3, "使用圆周角定理。", 1106),
        ])
    _approve_synthetic_criteria(module.db_path, module.data_root, tuple(stems))

    filters = QuestionReadFilters(question_ids=tuple(stems))
    strict = replace(filters, teaching_progress_chapter="bnu24-math-g8-upper-c01")
    ordinary = read_service.list_questions(filters).items
    assert {item["id"]: item["teaching_progress"]["effective_min_volume_order"] for item in ordinary} == {
        1100: 5, 1101: 5, 1102: 4, 1103: 1, 1104: 6, 1105: 1, 1106: 1,
    }
    assert {item["id"] for item in read_service.list_questions(strict).items} == {1103, 1105, 1106}
    strict_volume = replace(filters, scope_mode="strict", curriculum_volume_ids=("bnu24-math-g8-upper",))
    assert {item["id"] for item in read_service.list_questions(strict_volume).items} == {1103}
    above = {1100, 1101, 1102, 1104}

    def candidates(scope):
        items, _, _ = module._source_snapshot(question_ids=tuple(stems), candidate_config=scope)
        return {item["question_id"] for item in items}

    assert candidates(config) == set(stems) - above
    assert candidates(replace(config, curriculum_volume_id="bnu24-math-g9-lower")) == set(stems)
    for token, purpose, paper_mode in (("8", "training", "individual"), ("9", "handout", "individual"),
                                       ("a", "training", "shared")):
        profiles = (_direct_diagnosis((("A", .9, 900, BNU_TARGET), ("B", .9, 900, BNU_TARGET)))
                    if paper_mode == "shared" else diagnosis)
        draft = module.create(request_token=token * 32,
            diagnosis=profiles, actor_ref="synthetic", graded_activities=[],
            config=replace(config, purpose=purpose, paper_mode=paper_mode,
                           teaching_progress_chapter_id="bnu24-math-g7-lower-c04"))
        chosen = {item["question_id"] for item in draft["students"][0]["items"]}
        assert chosen and not above.intersection(chosen), (purpose, paper_mode, chosen)
        if purpose == "training" and paper_mode == "individual":
            student = draft["students"][0]
            with pytest.raises(RecommendationEditInvalid, match="no approved replacement"):
                module.edit(draft["draft_id"], RecommendationEditCommand(
                    request_token="b" * 32, expected_revision=draft["revision"], action="replace",
                    student_id=student["student_id"], item_id=student["items"][0]["item_id"],
                    actor_ref="synthetic", reason="核对换题时的教学进度", replacement_question_id=1101))

    class_scope = {"class_ids": ["合成班"], "session_ids": [1], "curriculum_volume_id": config.curriculum_volume_id}
    shortlist = client.post("/api/question-assembly/assistant/candidates", json={
        **class_scope, "chapter_id": "bnu24-math-g7-lower-c04", "target_keys": [BNU_TARGET]})
    assert shortlist.status_code == 200, shortlist.text
    assert shortlist.json()["candidates"]
    assert not above.intersection(qid for item in shortlist.json()["candidates"]
                                  for qid in (item["question_id"], *item["similar_question_ids"]))
    quick = client.post("/api/question-assembly/assistant/quick-draft", json={**class_scope, "rules": rules})
    assert quick.status_code == 200, quick.text
    assert quick.json()["question_ids"] and not above.intersection(quick.json()["question_ids"])

    url = "/api/question-bank/questions/1100"
    detail = client.get(url).json()
    assert detail["teaching_progress"]["evidence"] == ["模型标签：相似三角形模型"]
    progress_url = f"{url}/teaching-progress"
    before = detail["revision"]
    set_volume = client.put(progress_url, json={"expected_revision": before, "mode": "set",
                                              "min_volume_id": "bnu24-math-g8-lower"})
    assert set_volume.status_code == 200, set_volume.text
    manually_set = set_volume.json()
    assert manually_set["teaching_progress"]["source"] == "teacher"
    assert manually_set["teaching_progress"]["effective_min_volume_id"] == "bnu24-math-g8-lower"
    assert client.put(progress_url, json={"expected_revision": before, "mode": "release"}).status_code == 409
    released = client.put(progress_url, json={"expected_revision": manually_set["revision"], "mode": "release"})
    assert released.status_code == 200, released.text
    assert released.json()["teaching_progress"]["released"] is True
    assert 1100 in candidates(config)
    assert {item["id"] for item in read_service.list_questions(strict).items} == {1100, 1103, 1105, 1106}
    retagged = client.put(f"{url}/tags", json={"expected_revision": released.json()["revision"],
                           "tags": [{"tag_type": "model", "tag_value": "相似三角形模型"}]})
    assert retagged.status_code == 200, retagged.text
    assert client.get(url).json()["teaching_progress"]["released"] is True
    rebuild_root = module.data_root / "rebuild"
    old_projection = projection_path(module.db_path, rebuild_root)
    old_projection.parent.mkdir(parents=True)
    with closing(sqlite3.connect(old_projection)) as cache:
        cache.execute("PRAGMA user_version=17")
    upgrade_read_models(module.db_path, rebuild_root)
    rebuilt = QuestionBankReadService(module.db_path, data_root=rebuild_root)
    assert rebuilt.get_question(1100)["teaching_progress"] == released.json()["teaching_progress"]
    restored = client.put(progress_url, json={"expected_revision": retagged.json()["revision"], "mode": "auto"})
    assert restored.status_code == 200, restored.text
    assert restored.json()["teaching_progress"] == detail["teaching_progress"]
    assert 1100 not in candidates(config)
    assert {item["id"] for item in read_service.list_questions(strict).items} == {1103, 1105, 1106}


def test_fixed_class_assembly_preserves_all_members_order_and_idempotency(direct_module, tmp_path):
    """Teacher selection reuses freezing while retaining evidence-free members."""
    _seed_handout_pool(direct_module, count=8)
    diagnosis = _direct_diagnosis((("A", .6, 900, BNU_TARGET),))
    diagnosis['students'].append({'student_id': 'NO-EVIDENCE', 'class_id': '合成班', 'weak_points': []})
    order = [1007, 1001, 1003, 1002, 1006, 1004, 1005, 1000]
    snapshot = {'source': '班级组卷 · 全班', 'revision': 'a'*64, 'class_ids': ['合成班'],
                'session_ids': [7], 'question_ids': order, 'title': 'TEST-固定全班卷'}
    config = PersonalizedRecommendationConfig(paper_mode='shared', question_count=8,
        target_keys=(BNU_TARGET,),
        curriculum_volume_id='bnu24-math-g7-lower', max_questions_per_skill=8,
        max_written_questions=8, recent_activity_count=0)
    create = lambda token: direct_module.create(request_token=token*32, diagnosis=diagnosis,
        config=config, actor_ref='test', assembly_snapshot=snapshot, graded_activities=[])
    first = create('1')
    assert create('1') == create('2') == first
    assert {s['student_id'] for s in first['students']} == {'A', 'NO-EVIDENCE'}
    assert first['config']['assembly_source'] == snapshot
    for student in first['students']:
        assert [i['question_id'] for i in student['items']] == order
        assert all(i['locked'] for i in student['items'])
    assert direct_module.ensure_current(first['draft_id']) == first
    with connect(direct_module.db_path) as conn:
        assert conn.execute('SELECT COUNT(*) FROM personalized_recommendation_drafts').fetchone()[0] == 1
        receipts = conn.execute("""SELECT e.request_token, e.after_json, r.draft_json
            FROM personalized_recommendation_events e
            JOIN personalized_recommendation_revisions r
              ON r.draft_id=e.draft_id AND r.revision=e.resulting_revision
            ORDER BY e.event_id""").fetchall()
        assert [row['request_token'] for row in receipts] == ['1'*32, '2'*32]
        assert [load_stored_json(row['draft_json']) for row in receipts] == [first, first]
        assert json.loads(receipts[1]['after_json']) == snapshot
        stored = conn.execute("""SELECT typeof(d.request_json), typeof(r.draft_json),
            d.assembly_revision, d.assembly_class_ids
            FROM personalized_recommendation_drafts d
            JOIN personalized_recommendation_revisions r USING (draft_id, revision)""").fetchone()
        assert tuple(stored) == ('blob', 'blob', snapshot['revision'], json.dumps(snapshot['class_ids'], ensure_ascii=False, separators=(',', ':')))
    # A migrated legacy row keeps TEXT bodies and its backfilled lookup columns.
    legacy_id = 'e' * 64
    legacy_snapshot = {'source': '班级组卷 · 全班', 'revision': 'b' * 64, 'class_ids': ['旧班'],
                       'session_ids': [], 'question_ids': order, 'title': 'TEST-旧卷'}
    legacy_request = json.dumps({'assembly_snapshot': legacy_snapshot}, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
    legacy_draft = json.dumps({'draft_id': legacy_id, 'revision': 1, 'students': [],
                               'config': {'assembly_source': legacy_snapshot}}, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
    with connect(direct_module.db_path) as conn:
        conn.execute("""INSERT INTO personalized_recommendation_drafts
            (draft_id, request_token, input_fingerprint, result_version, engine_version,
             source_version, request_json, assembly_revision, assembly_class_ids,
             status, revision, created_by)
            VALUES (?, ?, ?, ?, '', ?, ?, ?, ?, 'draft', 1, 'TEST')""",
            (legacy_id, '5' * 32, '0' * 64, legacy_id, legacy_id, legacy_request,
             'b' * 64, '["旧班"]'))
        conn.execute('INSERT INTO personalized_recommendation_revisions (draft_id, revision, draft_json) VALUES (?, 1, ?)',
            (legacy_id, legacy_draft))
    reused = direct_module.create(request_token='6' * 32, diagnosis=diagnosis,
        config=config, actor_ref='test', assembly_snapshot=legacy_snapshot, graded_activities=[])
    assert reused == json.loads(legacy_draft)
    with connect(direct_module.db_path) as conn:
        assert conn.execute("SELECT typeof(request_json) FROM personalized_recommendation_drafts WHERE draft_id=?", (legacy_id,)).fetchone()[0] == 'text'
    from fastapi.testclient import TestClient
    from types import SimpleNamespace
    from backend.api.app import create_app
    from backend.api.dependencies import (
        get_assembly_workspace_service, get_personalized_recommendation_module,
        get_question_bank_read_service, get_question_bank_write_service,
        get_request_diagnosis_profile_service, get_request_personalized_recommendation_module,
    )
    from question_bank.services.assembly_workspace_service import AssemblyWorkspaceService
    from question_bank.services.question_read_service import QuestionBankReadService
    from question_bank.services.question_write_service import QuestionBankWriteService
    workspace = AssemblyWorkspaceService(direct_module.data_root)
    saved = workspace.save_draft(expected_revision=workspace.load_draft().revision,
        draft={'basket_ids':order,'order_ids':order,'title':'TEST-入口卷','practice_rules':{
            key:config.to_dict()[key] for key in ('purpose','question_count','difficulty_max','max_questions_per_skill','max_written_questions','recent_activity_count')},
            'assembly_context':{'class_ids':['合成班'],'session_ids':[7],'curriculum_volume_id':config.curriculum_volume_id,'sources':{}}})
    app = create_app()
    app.dependency_overrides[get_assembly_workspace_service] = lambda: workspace
    app.dependency_overrides[get_personalized_recommendation_module] = lambda: direct_module
    app.dependency_overrides[get_request_personalized_recommendation_module] = lambda: direct_module
    app.dependency_overrides[get_request_diagnosis_profile_service] = lambda: SimpleNamespace(
        build_profiles=lambda **_: diagnosis, graded_activities=lambda _: [],
        assembly_exam_questions=lambda **_: {"exams": [{"session_id": 1, "questions": [
            {"key": "Q900", "session_id": 1, "question_id": "Q900", "class_rate": .6, "skill_keys": [BNU_TARGET]},
        ]}]},
    )
    read_service = QuestionBankReadService(direct_module.db_path, data_root=direct_module.data_root)
    app.dependency_overrides[get_question_bank_read_service] = lambda: read_service
    app.dependency_overrides[get_question_bank_write_service] = lambda: QuestionBankWriteService(
        direct_module.db_path, data_root=direct_module.data_root)
    client = TestClient(app)
    body = {'class_ids':['合成班'],'draft_revision':saved.revision,'rules':saved.practice_rules}
    response = client.post('/api/training/personalized-drafts/from-assembly', json=body)
    assert response.status_code == 200, response.text
    result = response.json()
    assert {s['student_id'] for s in result['students']} == {'A','NO-EVIDENCE'}
    assert [i['question_id'] for i in result['students'][0]['items']] == order
    assert client.post('/api/training/personalized-drafts/from-assembly', json=body).json() == result
    assert client.post('/api/training/personalized-drafts/from-assembly', json={**body,'draft_revision':'0'*64}).status_code == 409
    _check_teaching_progress(direct_module, diagnosis, config, client, read_service, saved.practice_rules)
    client.close()

    # Draft saves recompute recent original ids on every call; the memoized
    # result must stay equal until graded evidence or links commit.
    from backend.repositories.db_manager import DBManager
    from integration.diagnosis_profile_service import DiagnosisProfileService
    from question_bank.services.source_question_link_service import SourceQuestionLinkService
    db_dir = tmp_path / "databases"
    db_dir.mkdir()
    grading_db_path = db_dir / "grading.db"
    grading_db = DBManager(grading_db_path)
    grading_db.initialize()
    rubric_path = tmp_path / "rubric.json"
    rubric_path.write_text(json.dumps(
        {"questions": [{"question_id": "Q1", "max_score": 10}]}, ensure_ascii=False),
        encoding="utf-8")
    with grading_db._connect() as conn:
        conn.execute(
            "INSERT INTO students (id, student_code, name, class_name) VALUES (12, 'S12', '学生甲', '合成班')")
        conn.execute(
            "INSERT INTO grading_sessions (id, session_name, rubric_path, answer_key_path, status, is_deleted)"
            " VALUES (7, '合成考试', ?, '', 'completed', 0)", (str(rubric_path),))
        conn.execute(
            "INSERT INTO exam_papers (id, session_id, front_image, back_image, student_id, match_status, processing_status)"
            " VALUES (701, 7, '', '', 12, 'matched', 'graded')")
        conn.execute(
            "INSERT INTO session_results (id, session_id, student_id, paper_id, total_score, student_score, needs_human_review, raw_json)"
            " VALUES (7001, 7, 12, 701, 10, 6, 0, '{}')")
        conn.execute(
            "INSERT INTO session_details (result_id, question_id, score_awarded, deduction_reason, knowledge_ids, error_category, error_summary, secondary_errors_json)"
            " VALUES (7001, 'Q1', 6, '缺少辅助线', '[\"UNKNOWN\"]', '逻辑断裂', '辅助线思路缺失', '[]')")
    links = SourceQuestionLinkService(direct_module.db_path)
    links.confirm_link(grading_session_id=7, source_question_id='Q1', bank_question_id=900,
                       link_method='paper_question_number')
    diagnosis_service = DiagnosisProfileService(grading_db_path, direct_module.db_path)
    context = {'class_ids': ['合成班'], 'session_ids': [7]}
    rules = {'recent_activity_count': 3, 'purpose': 'handout'}
    first = diagnosis_service.assembly_recent_question_ids(direct_module, context, rules)
    assert 900 in first
    assert diagnosis_service.assembly_recent_question_ids(direct_module, context, rules) == first
    # A newly committed graded result must be reflected on the next call.
    with grading_db._connect() as conn:
        conn.execute(
            "INSERT INTO grading_sessions (id, session_name, rubric_path, answer_key_path, status, is_deleted)"
            " VALUES (8, '合成考试二', ?, '', 'completed', 0)", (str(rubric_path),))
        conn.execute(
            "INSERT INTO exam_papers (id, session_id, front_image, back_image, student_id, match_status, processing_status)"
            " VALUES (801, 8, '', '', 12, 'matched', 'graded')")
        conn.execute(
            "INSERT INTO session_results (id, session_id, student_id, paper_id, total_score, student_score, needs_human_review, raw_json)"
            " VALUES (8001, 8, 12, 801, 10, 7, 0, '{}')")
        conn.execute(
            "INSERT INTO session_details (result_id, question_id, score_awarded, deduction_reason, knowledge_ids, error_category, error_summary, secondary_errors_json)"
            " VALUES (8001, 'Q1', 7, '', '[\"UNKNOWN\"]', NULL, NULL, '[]')")
    links.confirm_link(grading_session_id=8, source_question_id='Q1', bank_question_id=901,
                       link_method='paper_question_number')
    updated = diagnosis_service.assembly_recent_question_ids(direct_module, context, rules)
    assert first <= updated
    assert 901 in updated
