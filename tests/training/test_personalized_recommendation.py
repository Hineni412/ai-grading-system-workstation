from __future__ import annotations

import hashlib
import json
import pickle
import re
import sqlite3
from collections import Counter
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from question_bank.database.schema import connect
from question_bank.knowledge_graph_release import (
    bootstrap_release,
    load_release_for_taxonomy_revision,
)
from question_bank.knowledge_graph_release.contracts import KnowledgeGraphRelease
from question_bank.recommendation.personalized import (
    PersonalizedRecommendationConfig,
    PersonalizedRecommendationModule,
    RecommendationEditCommand,
    RecommendationEditInvalid,
    RecommendationRevisionConflict,
    _choose_practice_entries,
    _difficulty_plan,
    _draft_item,
    _estimated_minutes,
    _estimated_success,
    _gap_breakdown,
    _loss_refs,
    _personal_step_needs,
    _scaffold_rank,
    _type_reference_loss,
)
from question_bank.stored_json import encode_stored_json, load_stored_json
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


def _check_recent_result_and_difficulty():
    profile = _direct_diagnosis()["students"][0]
    point = profile["weak_points"][0]
    lost = {**point["source_question_refs"][0], "occurred_at": "2026-07-01T08:00:00+08:00"}
    lost["assessment"] = {**lost["assessment"], "part_difficulty": 1.7}
    passed = {**lost, "session_id": 2, "source_kind": "historical_exam", "occurred_at": "2026-07-08T08:00:00+08:00",
              "score_awarded": 5, "question_id": "EX2",
              "assessment": {**lost["assessment"], "part_difficulty": 6.0}}
    target = {**point, "tier": "stable", "logit_mean": 2.3, "difficulty_slope": 0.55}
    assert _loss_refs({**target, "source_question_refs": [passed, lost]}) == []
    assert _loss_refs({**target, "tier": "shaky", "source_question_refs": [passed, lost]}) == []

    returned = {**passed, "source_kind": "training", "training_activity": "TRAINING1"}
    refs = [returned, lost]
    assert _loss_refs({**target, "source_question_refs": refs}) == []
    assert _loss_refs({**target, "tier": "shaky", "source_question_refs": refs}) == [lost]

    same_exam = {**passed, "session_id": lost["session_id"], "occurred_at": lost["occurred_at"]}
    for refs in ([lost], [lost, same_exam]):
        plan = _difficulty_plan({}, profile["score_rate"], 9, {**target, "source_question_refs": refs}, profile)
        assert plan["minimum"] > 2 and plan["aim"] > 5.5
    no_model = {**target, "logit_mean": None, "source_question_refs": [lost, same_exam]}
    assert _difficulty_plan({}, profile["score_rate"], 9, no_model, profile)["aim"] == 6

    hardest = {**lost, "assessment": {**lost["assessment"], "part_difficulty": 8.5}}
    refs = [hardest, same_exam]
    assert _loss_refs({**target, "source_question_refs": refs}) == [hardest]
    plan = _difficulty_plan({}, profile["score_rate"], 9, {**target, "source_question_refs": refs}, profile)
    assert plan["aim"] >= 7.5 and plan["maximum"] >= 8.5
    assert _type_reference_loss([lost, hardest], {"reference_exam_key": ["1", lost["question_id"]]}, stable=True) == hardest

    reference = 5.5
    old = {**target, "logit_sd": 0.2, "source_question_refs": [lost]}
    shifted = {**old, "reference_difficulty": reference,
               "logit_mean": old["logit_mean"] - old["difficulty_slope"] * (reference - 3.1)}
    assert _loss_refs({**shifted, "source_question_refs": [returned, lost]}) == []
    assert _loss_refs({**shifted, "tier": "unsteady", "source_question_refs": [returned, lost]}) == [lost]
    legacy_plan, shifted_plan = (_difficulty_plan({}, profile["score_rate"], 9, variant, profile)
                                 for variant in (old, shifted))
    assert "reference_difficulty" not in shifted_plan  # Reserved for a source exam question.
    for field in ("minimum", "aim", "maximum", "uncapped_maximum"):
        assert shifted_plan[field] == pytest.approx(legacy_plan[field])
    assert _estimated_success(shifted_plan, 5) == pytest.approx(_estimated_success(old, 5))


def _check_mastery_reference_and_evidence():
    from integration.semester_mastery_store import _VALUE_PREFIX, _read_value
    from question_bank.mastery.current import (
        CurrentMasteryCalculator,
        mastery_fit_basis,
        representative_difficulties,
    )
    from question_bank.mastery.model import (
        MasteryParameters,
        classify_evidence,
        week_of,
    )

    def row(student, key, activity, item, level, score, **extra):
        occurred = NOW + timedelta(days=activity)
        return dict(student=student, item=(activity, item), activity=("exam", activity), source="exam",
                    occurred_at=occurred, week=week_of(occurred), d=level, y=score, links={key: 1.}, **extra)

    resolver = SimpleNamespace(relations=(), nodes=(), node=lambda key: None, release_id="synthetic",
                               resolve=lambda key: [SimpleNamespace(stable_key=key)] if key else [])
    with sqlite3.connect(":memory:") as bank:
        bank.executescript("""
            CREATE TABLE questions(id INTEGER PRIMARY KEY, difficulty REAL, is_deleted INTEGER);
            CREATE TABLE question_tags(id INTEGER PRIMARY KEY, question_id INTEGER, tag_type TEXT, tag_value TEXT);
            INSERT INTO questions VALUES (1, NULL, 0), (2, NULL, 0), (3, 3, 0), (4, 9, 1), (5, 4, 0);
            INSERT INTO question_tags VALUES (1, 1, 'knowledge_point', 'basic'), (2, 2, 'knowledge_point', 'stretch'),
                                             (3, 3, 'knowledge_point', 'single'), (4, 4, 'knowledge_point', 'single'),
                                             (5, 5, 'knowledge_point', 'recover');
        """)
        calculator = CurrentMasteryCalculator(Path("synthetic.db"), resolver, read_connection=bank)
        assert calculator.bank_difficulty_medians() == {"single": 3.0, "recover": 4.0}
        bank.executescript("""
            CREATE TABLE question_part_difficulty_features(question_id INTEGER, part_id TEXT, formula_difficulty REAL, is_active INTEGER);
            INSERT INTO question_part_difficulty_features VALUES (1, 'p1', 3, 1), (1, 'p2', 5, 1),
                                                                 (1, 'p2', 9, 0), (2, 'p1', 6, 1), (4, 'p1', 10, 1);
        """)
        priors = calculator.bank_difficulty_medians()
        assert priors == {"single": 3.0, "basic": 4.0, "stretch": 6.0, "recover": 4.0}

    sparse = [row(student, "basic", 1, 1, 6., 1) for student in ("one", "two", "three")]
    dense = [row("one", "stretch", activity, 1, level, 1) for activity, level in enumerate((7., 9., 8.))]
    references = representative_difficulties([*sparse, *dense], {"basic": "parent", "stretch": "parent"}, priors)
    assert references["basic"] == pytest.approx((6 + 2 * 4) / 3)
    assert references["stretch"] == 6.0
    assert references["parent"] == pytest.approx((references["basic"] + 6) / 2)
    assert representative_difficulties(sparse, {}, {})["basic"] == 4.0
    params = MasteryParameters()
    inputs = (None, params, params.formula_version, "synthetic", sparse, [("basic", "Basic")], [], {}, priors)
    changed = (*inputs[:8], {**priors, "basic": 5.0})
    assert mastery_fit_basis(inputs) != mastery_fit_basis(changed)
    assert mastery_fit_basis(inputs[:8]) is not None
    later = [row("one", "basic", activity, 1, level, 1) for activity, level in ((2, 4.), (3, 5.))]
    full_inputs = (*inputs[:4], [*sparse, *later], *inputs[5:])
    changed_full = (*full_inputs[:8], changed[8])
    assert mastery_fit_basis(full_inputs) == mastery_fit_basis(changed_full)
    cutoff = sparse[0]["occurred_at"]
    assert mastery_fit_basis(full_inputs, cutoff=cutoff, observed_only=True) != mastery_fit_basis(
        changed_full, cutoff=cutoff, observed_only=True)

    observed = []
    for item in range(30):
        level = 3 + item % 5
        observed.extend([row("strong", "anchor", 0, item, level, 1), row("support", "anchor", 0, item, level, 0),
                         row("control", "anchor", 0, item, level, int(level < 5))])
    observed += [row("strong", "single", 1, 1, 3., 1), row("support", "basic", 1, 1, 4., 0),
                 row("support", "basic", 2, 1, 4., 0), row("support", "stretch", 1, 2, 6., 0),
                 row("support", "stretch", 2, 2, 6., 0), row("strong", "recover", 1, 3, 4., 0),
                 row("strong", "recover", 2, 3, 4., 1), row("strong", "recover", 3, 3, 4., 1),
                 row("strong", "mixed", 1, 4, 4., 0), row("strong", "mixed", 2, 4, 4., 0),
                 row("strong", "single", 1, 5, 3., 0, learning_impact="local")]
    results = CurrentMasteryCalculator(Path("synthetic.db"), resolver).calculate(
        {}, prepared_observations=observed, bank_difficulties=priors, include_unobserved=False)
    single = results["strong", "single"]
    assert (single.observation_count, single.tier) == (1, "stable") and single.interval_low >= .70
    mixed = results["strong", "mixed"]
    assert mixed.value >= .75 and mixed.tier == "weak" and "2 条评分记录失分且最近仍错" in mixed.reason
    assert mixed.response_counts == dict(parts=2, lost_parts=2, exams=2, failed_exams=2,
                                         trainings=0, failed_trainings=0)
    assert results["strong", "recover"].response_counts == dict(
        parts=3, lost_parts=1, exams=3, failed_exams=1, trainings=0, failed_trainings=0)
    assert single.response_counts["lost_parts"] == 0
    assert results["support", "anchor"].response_counts["lost_parts"] == 30
    assert results["support", "anchor"].response_counts["failed_exams"] == 1
    assert results["strong", "recover"].tier == "stable"
    assert results["support", "basic"].focus_priority == "priority"
    stretch = results["support", "stretch"]
    assert stretch.focus_priority == "stretch" and stretch.reference_difficulty == 6.0
    assert pickle.loads(pickle.dumps(stretch)) == stretch
    fields = stretch.__reduce__()[1]
    packed = _VALUE_PREFIX + pickle.dumps((0, fields[2:6] + fields[7:-3]))
    legacy = _read_value(packed, ((fields[0], fields[1], fields[6]),))
    assert legacy == replace(stretch, reference_difficulty=None, focus_priority=None, response_counts=None)

    for estimate, low, n, correct, lost_activities, streak, expected in (
        (.8, .5, 2, 2, 0, 2, "stable"), (.79, .5, 2, 2, 0, 2, "insufficient"),
        (.74, .5, 3, 2, 1, 2, "unsteady"), (.9, .75, 2, 1, 1, 1, "stable"),
        (.9, .7, 3, 1, 2, 1, "unsteady"), (.54, .3, 1, 0, 1, 0, "weak"),
        (.55, .3, 1, 0, 1, 0, "unsteady"), (.75, .3, 1, 0, 1, 0, "insufficient"),
    ):
        tier, _ = classify_evidence(estimate, low, 5.5, observations=n, full_correct=correct,
                                    failed_activities=lost_activities, correct_streak=streak)
        assert tier == expected


def _check_phase_two_evidence(module, monkeypatch):
    from types import SimpleNamespace

    from question_bank.training_criteria import TrainingCriterionModule

    for count in (4, 12):
        assert PersonalizedRecommendationConfig(question_count=count).question_count == count
    for count in (3, 13):
        with pytest.raises(ValueError, match="between 4 and 12"):
            PersonalizedRecommendationConfig(question_count=count)

    fill = {"question_type": "填空题", "difficulty": 4}
    easy = {**fill, "question_type": "选择题", "difficulty": 2}
    base = {**fill, "question_type": "解答题", "difficulty": 8}
    written = {**base, "part_assessment": {"parts": [{"part_id": "p1", "difficulty": 4},
                                                       {"part_id": "p2", "difficulty": 8}]},
               "difficulty_features": [{"part_id": "p2", "features": {"reasoning": 3, "computation": 3,
                                                                           "cases": 2, "hidden": 2, "context": 2}}]}
    assert _estimated_minutes(easy, {}) < _estimated_minutes(fill, {}) < _estimated_minutes(base, {})
    assert _estimated_minutes(base, {}) < _estimated_minutes(written, {"exam_standing_tier": "top"})
    assert _estimated_minutes(written, {"exam_standing_tier": "top"}) < _estimated_minutes(written, {"exam_standing_tier": "support"})

    def response(n, level, score, kind="historical_exam"):
        return {"source_kind": kind, "session_id": n, "question_id": str(n),
                "occurred_at": f"2026-07-0{n}T12:00:00+00:00",
                "score_awarded": score, "full_score": 5,
                "assessment": {"eligible": True, "granularity": "part", "part_difficulty": level}}

    def plan(*attempts):
        target = {"source_question_refs": attempts, "tier": "stable", "value": .82,
                  "logit_mean": 2.3, "difficulty_slope": .55}
        return _difficulty_plan({}, .81, 10, target, {"weak_points": [{"evidence_count": 4}]})

    basic, mid, advanced = response(1, 2, 5), response(2, 5, 5), response(3, 8, 2)
    assert plan(basic, mid, advanced)["mastery_level_label"] == "基础稳 · 压轴未过"
    assert plan(basic, response(2, 5, 1))["mastery_level_label"] == "中档待稳"
    assert plan(response(1, 2, 1))["mastery_level_label"] == "基础待固"
    assert plan(basic, mid, response(3, 8, 5))["mastery_level_label"] == "各档已稳"
    repeat = response(4, 8, 1, "training")
    after = plan(basic, mid, advanced, repeat)
    assert after["repeated_stall"]
    assert .5 <= plan(basic, mid, advanced)["aim"] - after["aim"] <= 1
    assert not plan(basic, mid, repeat).get("repeated_stall")
    assert not plan(basic, mid, advanced, repeat, response(5, 8, 5, "training")).get("repeated_stall")

    typ, step = "kp_bnu24_math_g8_upper_4_2_t01", BNU_TARGET
    profile = {"student_id": "SYN", "score_rate": .7, "practice_evidence": {
        "loss_types": [], "step_attempts": {typ: {step: [(basic["occurred_at"], True), (mid["occurred_at"], True)]}}}}
    stalled = set()
    losses, needs = _personal_step_needs(profile, {}, stalled_types=stalled)
    assert losses == stalled == {typ}
    assert needs == {typ: {step}}
    training_part = {"source_kind": "training", "activity_id": "training:SYN:1:P1", "training_type_keys": [typ],
                     "task_evidence_version_matches": True, "occurred_at": advanced["occurred_at"],
                     "assessment": {"point_observations": [{"observed_step": True, "achieved": 1}]}}
    trained = {step: {"source_question_refs": [training_part]}}
    assert _personal_step_needs(profile, trained)[1] == {}
    training_part["assessment"]["point_observations"][0]["observed_step"] = False
    assert _personal_step_needs(profile, trained)[1] == needs
    training_part["assessment"]["point_observations"] = [
        {"observed_step": True, "achieved": 1}, {"observed_step": True, "achieved": 0}]
    assert _personal_step_needs(profile, trained)[1] == needs
    candidate = {"question_id": 11, "question_number": "1", "question_type": "填空题", "difficulty": 3.5,
                 "question_text": "合成列式题", "stable_keys": [typ], "stable_names": {typ: "合成题型"},
                 "practice_tags": {"knowledge_point": [typ]}, "source_paper": "合成卷",
                 "target_facets": [{"part_id": "p1", "type_keys": [typ], "direct_keys": [typ, step]}],
                 "criterion_version_id": "syn", "criterion_point_count": 1}
    unaligned = {**candidate, "question_id": 12, "criterion_point_count": 3}
    evidence_point = {"evidence_point_id": "point1", "fine_term_links": [
        {"role": "direct", "core_resolution": {"status": "resolved", "stable_keys": [step]}}]}
    version = {"version_id": "syn", "status": "approved", "quality_status": "passed", "source_content_hash": "hash",
               "criteria": {"points": [{"point_id": "point1"}], "solution_evidence": {
                   "parts": [{"part_id": "p1", "evidence_points": [evidence_point]}]}}}
    unaligned_version = {**version, "criteria": {"points": [{"point_id": "other"}]}}
    with monkeypatch.context() as mock:
        mock.setattr(module, "_exam_reference_candidates", lambda candidates: candidates)
        mock.setattr(QuestionAnalysisInputLoader, "load", lambda self, ids, **kwargs: [
            SimpleNamespace(question_id=qid, criterion_source_content_hash="hash") for qid in ids])
        mock.setattr(TrainingCriterionModule, "read_many", lambda *args, **kwargs: {
            11: {"versions": [version]}, 12: {"versions": [unaligned_version]}})
        facts = module._step_candidate_facts([candidate, unaligned], "training", {"SYN": (losses, needs)})
        handout = module._step_candidate_facts([candidate, unaligned], "handout", {"SYN": (losses, needs)})
        assert handout[12][2] == {step} and facts[12][2] == set()
        assert facts[11][2] == {step}
        entries, _ = module._candidate_entries(profile=profile, targets=({
            "stable_key": typ, "loss_step_keys": [step], "repeated_step_loss": True,
            "response_counts": dict(parts=3, lost_parts=2, exams=3, failed_exams=2, trainings=0, failed_trainings=0),
            "source_question_refs": [response(2, 3.5, 2)]},),
            candidates=[candidate, unaligned], metadata={}, config=PersonalizedRecommendationConfig(question_count=4),
            supplement_keys=(), recent=set(), excluded=set(), step_facts=facts)

        # The bank lookup is covered by the publication case. Exercise both
        # selection paths with one example and a distinct, directly linked topic.
        mock.setattr("question_bank.recommendation.personalized.singleton_type_sources",
                     lambda *args: {typ: (10, "section", {"topic"})})
        related = {**candidate, "stable_keys": [step], "target_facets": [
            {"part_id": "p1", "section_keys": ["section"], "direct_keys": ["topic"]}]}
        candidates = [related, dict(related, question_id=12), dict(related, question_id=13, difficulty=10),
                      dict(related, question_id=10), dict(related, question_id=14, target_facets=[
                          {"section_keys": ["section"], "topic_keys": ["topic"], "direct_keys": []}])]
        for window in (None, ""):
            selected, _ = module._candidate_entries(profile=profile, targets=({
                "stable_key": typ, "source_question_refs": [response(2, 3.5, 2)]},),
                candidates=candidates, metadata={}, config=PersonalizedRecommendationConfig(
                    question_count=4, difficulty_max=8), supplement_keys=(), recent={12}, excluded=set(),
                core_only=window is not None, assembly_window=window)
            assert [(row["candidate"]["question_id"], row["match_label"]) for row in selected] == [
                (11, "同小节同知识点")]
            from question_bank.recommendation.personalized import _remediation_keys
            match = selected[0]
            assert match["matched_key"] == "topic" and not _remediation_keys(selected)
            assert match["practice_role"] == "supplement" and match["task_evidence_level"] == "target_only"
            draft = _draft_item(related, stage="direct", slot=1, student_id="SYN", target=match["target"],
                                matched_key=match["matched_key"], maintenance=False, match_details=match)
            assert draft["matched_key"] == "topic" and draft["target"]["stable_key"] == typ
        strict, _ = module._candidate_entries(profile=profile, targets=({
            "stable_key": typ, "source_question_refs": [response(2, 3.5, 2)]},),
            candidates=[related], metadata={}, config=PersonalizedRecommendationConfig(
                purpose="handout", loss_step_matching="required", question_count=4),
            supplement_keys=(), recent=set(), excluded=set())
        assert not strict
    aligned, fallback = entries
    assert _scaffold_rank(aligned) < _scaffold_rank(fallback)
    items = [_draft_item(e["candidate"], stage="direct", slot=index, student_id="SYN",
                         target=e["target"], matched_key=typ, maintenance=False,
                         match_details=e, practice_entries=[e]) for index, e in enumerate(entries, 1)]
    assert items[0]["practice_role"] == "step_practice" and items[0]["step_match_keys"] == [step]
    assert items[0]["target"]["practice_priority"]["pattern"] == "repeated"
    assert "有 2 场失分，共 2 个小问" in items[0]["reason"]
    assert "回收后可逐点核对" in items[0]["reason"] and "对应尚未确认" not in items[0]["reason"]
    assert "反复卡点 · 建议面批" in items[0]["reason"]
    assert "本题涉及失分步骤" in items[1]["reason"] and "训练判定点暂按整题型回收" in items[1]["reason"]

    row = {"question_id": 1, "type_key": typ, "required_keys": [typ], "criteria_ready": True,
           "difficulty": 4, "effective_min_volume_order": 1, "original_key": None}
    rows = [{**row, "criteria_ready": False}, {**row, "question_id": 2, "required_keys": [typ, "unlearned"]},
            {**row, "question_id": 3, "difficulty": 9}, {**row, "question_id": 4},
            {**row, "question_id": 11}, {**row, "question_id": 6}]
    quota = PersonalizedRecommendationConfig(question_count=4, max_questions_per_skill=1)
    assert _gap_breakdown(rows, types={typ}, selections=[{**candidate, "question_id": 10}],
                         pool=entries, recent={4}, rejections={(typ, 6): "difficulty"}, config=quota,
                         allowed=frozenset({typ}), pair_memo={}) == {
        "missing_criteria": 1, "beyond_progress": 1, "difficulty": 2, "recent": 1, "quota": 1,
    }


def _check_precise_remediation(module, monkeypatch):
    typ = "kp_bnu24_math_g8_upper_4_2_t01"
    other_type = "kp_bnu24_math_g8_upper_4_2_t02"
    loss = {"source_kind": "historical_exam", "question_id": "SYN-LOSS", "session_id": 1,
            "occurred_at": "2026-07-01T00:00:00+00:00", "score_awarded": 0, "full_score": 4,
            "assessment": {"part_difficulty": 5.3, "granularity": "part", "eligible": True}}
    passed = {**loss, "session_id": 2, "occurred_at": "2026-07-02T00:00:00+00:00", "score_awarded": 4}
    target = {"stable_key": typ, "value": .38, "tier": "unsteady", "logit_mean": 0.,
              "difficulty_slope": .55, "source_question_refs": [loss]}
    pupil = {"student_id": "SYN", "score_rate": .6, "weak_points": [{"evidence_count": 1}],
             "practice_evidence": {"step_results": {typ: {BNU_TARGET: [loss["occurred_at"], True]}}}}
    rules = PersonalizedRecommendationConfig(question_count=6, max_questions_per_skill=2, max_written_questions=2,
                                              difficulty_max=6, remediation_only=True)

    def question(qid, key, text, difficulty=5.):
        return {"question_id": qid, "question_type": "解答题", "question_text": text,
                "stable_keys": [key], "difficulty": difficulty, "target_facets": []}

    with monkeypatch.context() as mock:
        from question_bank.recommendation import personalized
        mock.setattr(personalized, "is_training_target", lambda key, *_: key in {typ, other_type})
        mock.setattr(module, "_exam_reference_candidates", lambda values: values)
        mock.setattr(module, "_source_practice_metadata", lambda *args, **kwargs: {})
        mock.setattr(module, "_links_for_metadata", lambda metadata: {})
        latest = {**target, "tier": "stable", "value": .955, "source_question_refs": [loss, passed]}
        result = module.evaluate_candidates(diagnosis={"students": [pupil]}, config=rules, candidates=[],
                                            mastery={("SYN", typ): latest}, recent={"SYN": set()})
        row, = result["targets"]["SYN"]
        assert _loss_refs(row) == []
        assert not row.get("loss_step_keys") and not result["step_needs"]
        assert not row.get("repeated_stall")

        within = question(4, typ, "合成多边形应用", 5.8)
        over_cap = question(5, typ, "合成方程求交点", 6.1)
        on_level = question(6, typ, "合成图形计算", 4.2)

        def options(candidates, profile=pupil):
            return module._candidate_entries(profile=profile, targets=[target], candidates=candidates,
                                             metadata={}, config=rules, supplement_keys=(), recent=set(), excluded=set())[0]

        only, = options([within, over_cap])
        assert only["candidate"] == within
        assert only["target"]["difficulty_plan"]["maximum"] == 6
        assert "常规窗口无候选，上限放宽至失分题难度 + 1 级" in only["difficulty_basis"]
        assert [entry["candidate"] for entry in options([within, on_level])] == [on_level]
        assert not options([within], {**pupil, "exam_standing_tier": "support"})

    def entry(qid, key, text, step):
        return {"candidate": question(qid, key, text), "key": key, "matched_key": key,
                "student_id": "SYN", "selection_kind": "direct", "practice_purpose": "remediation",
                "distance": 0., "preference": 0., "loss": 1., "reference_radius": 1, "match_level": 1,
                "reference_stem_similarity": 0., "prefer_type_match": True,
                "practice_role": "step_practice" if step else "type_practice",
                "task_evidence_level": "observed_step" if step else "target_only"}

    options = [entry(1, typ, "用图形构造辅助线的测试", True),
               entry(2, typ, "合成正方形的投影关系", True),
               entry(3, other_type, "设出速度与距离的关系", False)]
    paper = _choose_practice_entries(options, 6, rules)
    assert {row["key"] for _, group in paper for row in group} == {typ, other_type}
    from question_bank.recommendation.personalized import _practice_priority
    def need(failed, losses, trend=None):
        counts = dict(parts=4, lost_parts=losses, exams=3, failed_exams=failed, trainings=0, failed_trainings=0)
        return {"practice_priority": _practice_priority({"response_counts": counts, "recent_trend": trend})}
    brief = {**options[1], "target": need(1, 1)}
    long = {**options[0], "target": need(1, 1), "candidate": {**options[0]["candidate"], "criterion_point_count": 5}}
    other = {**entry(3, other_type, "合成列式题", True), "target": need(2, 2)}
    assert _choose_practice_entries([long, brief], 1, rules)[0][0]["candidate"]["question_id"] == 2
    assert _choose_practice_entries([brief, other], 1, rules)[0][0]["key"] == other_type
    other["target"] = need(2, 2, "最近做对了")
    assert _choose_practice_entries([brief, other], 1, rules)[0][0]["key"] == typ


def _check_training_supplements(module, monkeypatch):
    rows = (
        (469, "469", "填空题", "合成图案对称轴", "1.7", BNU_PREREQ_NEAR),
        (470, "470", "填空题", "合成路径比较短答", "5.2", BNU_TRANSFER_SIBLING),
        (471, "471", "填空题", "合成图形平移坐标", "4.8", BNU_TRANSFER_SIBLING),
        (472, "472", "填空题", "合成面积关系推断", "6.5", BNU_PREREQ_EARLIER),
        (473, "473", "解答题", "合成直角三角形综合证明", "7.5", BNU_TARGET),
        (474, "474", "填空题", "合成角度关系进阶应用", "7.2", BNU_TARGET),
        (475, "475", "填空题", "合成旋转动点超出个人难度窗口", "7.7", BNU_TRANSFER_SIBLING),
        (476, "476", "填空题", "合成线段长度比较", "6.0", BNU_TRANSFER_OTHER),
    )
    with connect(module.db_path) as conn:
        _insert_bnu24_questions(conn, rows)
        conn.execute("INSERT INTO papers (id, title, exam_type, import_status) VALUES (2, '合成中考题源', '中考', 'ready')")
        conn.executemany("UPDATE questions SET paper_id=2 WHERE id=?", [(r[0],) for r in rows])
        conn.execute("""INSERT INTO question_part_difficulty_features
            (question_id, part_id, features_json, formula_difficulty, formula_version, is_active)
            VALUES (900, 'part1', '{}', 2.5, 'synthetic', 0), (900, 'part1', '{}', 7.3, 'synthetic', 1)""")
    _approve_synthetic_criteria(module.db_path, module.data_root, tuple(row[0] for row in rows))

    diagnosis = _direct_diagnosis()
    point = diagnosis["students"][0]["weak_points"][0]
    source = point["source_question_refs"][0]
    enriched = module._enrich_source_ref(source, module._source_practice_metadata(diagnosis))
    assert enriched["assessment"]["part_difficulty"] == 7.3
    assert "part_difficulty" not in source["assessment"]

    part_id = "part1"
    evidence_version = hashlib.sha256(b"synthetic frozen exam evidence").hexdigest()
    evidence = {"parts": [{"part_id": part_id, "evidence_points": []}]}
    with connect(module.db_path) as conn:
        conn.execute("""INSERT INTO question_solution_evidence_versions
            (evidence_version_id, question_id, source_content_hash, schema_version, content_hash, evidence_json,
             status, source_kind, source_reference, created_by, graph_release_id, evidence_semantic_version_id)
            VALUES (?, 900, ?, 'question-solution-evidence-v2', ?, ?, 'approved', 'combined_model',
                    'synthetic exam evidence', 'synthetic', ?, ?)""",
            (evidence_version, evidence_version, evidence_version, encode_stored_json(json.dumps(evidence)),
             module.current_knowledge.release_id, evidence_version))
    frozen = {"bank_question_id": 900, "evidence_version_id": evidence_version, "evidence_part_id": part_id}
    frozen_ref = {**source, "source_kind": "historical_exam",
                  "assessment": {**source["assessment"], "evidence_version_id": evidence_version, "evidence_part_id": part_id}}
    point["source_question_refs"] = [frozen_ref]
    diagnosis["_exam_source_metadata"] = {"1": {source["question_id"]: frozen}}
    metadata = module._source_practice_metadata(diagnosis)
    assert module._enrich_source_ref(frozen_ref, metadata)["assessment"]["part_difficulty"] == 7.3
    assert "part_difficulty" not in frozen_ref["assessment"]
    point["source_question_refs"] = [source]
    diagnosis.pop("_exam_source_metadata")

    source["score_awarded"] = source["full_score"]
    stable = {**point, "tier": "stable", "value": 0.95}
    unmeasured = {"value": None, "evidence_count": 0, "source_question_refs": []}
    mastery = {
        ("A", BNU_TARGET): {**stable, "stable_key": BNU_TARGET, "logit_mean": 4.2, "difficulty_slope": 0.55},
        ("A", BNU_TRANSFER_OTHER): {**stable, "stable_key": BNU_TRANSFER_OTHER, "logit_mean": 2.4, "difficulty_slope": 0.55},
        **{("A", key): {**unmeasured, "stable_key": key, "logit_mean": 3.6, "difficulty_slope": 0.8}
           for key in (BNU_TRANSFER_SIBLING, BNU_PREREQ_NEAR)},
        ("A", BNU_PREREQ_EARLIER): {**unmeasured, "stable_key": BNU_PREREQ_EARLIER, "logit_mean": 2.4, "difficulty_slope": 0.55},
    }
    settings = {"remediation_only": True, "difficulty_max": 8, "source_exam_types": ("中考",),
                "target_keys": tuple(key for _, key in mastery), "max_written_questions": 1}

    with monkeypatch.context() as patch:
        patch.setattr(module, "_mastery_snapshot", lambda *args, **kwargs: mastery)
        draft = _make_direct(module, diagnosis=diagnosis, token="0", max_questions_per_skill=3,
            max_unmeasured_questions=4, max_consolidation_questions=2, **settings)
        limit_two_new = _make_direct(module, diagnosis=diagnosis, token="1", max_questions_per_skill=1,
            max_unmeasured_questions=2, **settings)
        limit_one_new = _make_direct(module, diagnosis=diagnosis, token="8", max_questions_per_skill=1,
            max_unmeasured_questions=1, **settings)

    student = draft["students"][0]
    fresh = [item for item in student["items"] if item["practice_purpose"] == "new"]
    assert {item["question_id"] for item in fresh} == {469, 470, 471, 472}
    assert {item["question_id"] for item in fresh if "下限放宽" in item["reason"]} == {469, 470, 471}
    assert all(re.search(r"目标难度 \d+\.\d 级", item["reason"]) for item in fresh)
    assert {item["question_id"] for item in student["items"] if item["practice_purpose"] == "consolidation"} == {473, 476}
    assert student["coverage"]["loss_target_count"] == 0
    assert {item["question_id"] for item in limit_two_new["students"][0]["items"]} == {470, 472}
    assert [item["question_id"] for item in limit_one_new["students"][0]["items"]] == [472]
    assert module.get(draft["draft_id"]) == draft




def test_saved_lock_replace_exclude_and_revision_guard(direct_module, monkeypatch):
    _check_recent_result_and_difficulty()
    _check_mastery_reference_and_evidence()
    _check_phase_two_evidence(direct_module, monkeypatch)
    _check_precise_remediation(direct_module, monkeypatch)
    draft = _make_direct(direct_module, difficulty_max=10)
    item = next(
        q for q in draft["students"][0]["items"] if q["question_id"] in range(100, 114)
    )
    assert item["target"]["difficulty_plan"]["evidence_count"] == 1
    assert "原题整体难度 8.0 级" in item["reason"]
    assert re.search(r"目标 \d+\.\d 级", item["reason"])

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
    from question_bank.services.question_read_service import (
        QuestionBankSnapshotUnavailable,
    )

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
    assert removed["students"][0]["estimated_minutes"] == sum(q["estimated_minutes"] for q in removed["students"][0]["items"])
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
    _check_training_supplements(direct_module, monkeypatch)








def _printed_original_variants(data_root):
    import numpy as np
    from PIL import Image, ImageChops, ImageDraw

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

    from question_bank.services.question_projection import (
        projection_path,
        upgrade_read_models,
    )
    from question_bank.services.question_read_service import (
        QuestionBankReadService,
        QuestionReadFilters,
    )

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
    _check_class_matching(module, client, class_scope, rules, diagnosis)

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


def _check_class_matching(module, client, scope, rules, diagnosis):
    from backend.api.routers import assembly
    from question_bank.recommendation.personalized import _class_fit_weight
    from question_bank.services.assembly_assistant import compose_class_paper
    from question_bank.services.assembly_ranking import (
        filter_reason,
        fold_similar,
        rank_candidate,
        source_signals,
    )

    _check_peer_comparisons()
    _check_assembly_optimizer(module)
    _check_class_draft_api(module, scope, rules, diagnosis)

    plan = {"minimum": 4., "maximum": 6.}
    weights = [_class_fit_weight(plan, level, "") for level in (6., 6.1, 6.25, 6.4, 6.5)]
    assert weights == sorted(weights, reverse=True)
    assert weights[0] == 1 and weights[1] > .8 and weights[2] == .5 and weights[-1] == 0
    assert _class_fit_weight(plan, 3., "easier") > 0 == _class_fit_weight(plan, 3., "harder")
    assert _class_fit_weight(plan, 7., "harder") > 0 == _class_fit_weight(plan, 7., "")
    # A correct step in the same part must never become a direct hit.
    frozen = {"frozen_step_keys": {"failed": [BNU_TARGET], "correct": [BNU_PREREQ_NEAR]}}
    ref = {"task_evidence_version_matches": True, "causes": [{"category": "审题与条件"}],
           "assessment": {"point_observations": [{"point_id": "failed", "achieved": 0},
                                                   {"point_id": "correct", "achieved": 1}]},
           "practice_observations_by_key": {BNU_TARGET: [{"response_mode": "process_required",
               "evidence_points": [{"evidence_point_id": pid} for pid in ("failed", "correct")]}]}}
    steps, causes, written = source_signals({("A", BNU_TARGET): {"source_question_refs": [ref]}}, frozen)
    assert written and steps[BNU_TARGET] == {BNU_TARGET}
    ranked = []
    for qid in (1, 2, 3, 4, 5):
        terms = [BNU_TARGET] if qid == 1 else [BNU_PREREQ_NEAR]
        candidate = {"question_id": qid, "difficulty": 4, "question_type": "解答题",
                     "practice_observations_by_key": {BNU_TARGET: [{"evidence_points": [{"task_terms": terms}]}]},
                     "exam_reference": {"status": "matched" if qid == 4 else "ordinary"},
                     "error_patterns": [{"category": "审题与条件"}] if qid == 5 else []}
        entry = {"candidate": candidate, "fit_weight": 1., "distance": .2, "preference": .5,
                 "practice_purpose": "remediation"}
        item = {"question_id": qid, "target_keys": [BNU_TARGET], "task_labels": []}
        order = rank_candidate(item, {"A": entry}, steps=steps, causes=causes, written=written, focused=True,
                               similarity={"method": 1.} if qid == 2 else {}, frequency=.7 if qid == 4 else None,
                               checked=False, resolver=module.current_knowledge, class_size=1)
        ranked.append((order, item["match_tier"], qid))
    assert [(tier, qid) for _, tier, qid in sorted(ranked)] == [(1, 1), (2, 2), (3, 4), (3, 5), (3, 3)]
    assert filter_reason(candidate, relative="easier", source_level=None, single=False,
                         shenzhen=False, entrance=True) == "entrance"
    assert filter_reason({**candidate, "target_facets": [{}, {}]}, relative="", source_level=None,
                         single=True, shenzhen=False, entrance=False) == "single"

    rows, _, _ = module._source_snapshot(question_ids=[100, 101, 200, 300, 301, 1000])
    by_id = {row["question_id"]: row for row in rows}
    heads, variants = fold_similar(
        [{"question_id": qid, "teacher_checked": qid == 101, "exam_frequency": None} for qid in (100, 101)],
        by_id, {qid: (1, False, False, False, qid) for qid in (100, 101)})
    assert [q["question_id"] for q in heads] == [101] and variants[0]["question_id"] == 100
    # With a single written slot the first target must use its objective alternative.
    pools = {BNU_TARGET: {qid: ((1, n, False), {"key": "first"}) for n, qid in enumerate((1000, 300, 301))},
             BNU_PREREQ_NEAR: {200: ((1, 0, False), {"key": "scarce"})}}
    limits = {**rules, "purpose": "handout", "max_written_questions": 1, "max_questions_per_skill": 2,
              "question_count": 3}
    additions = compose_class_paper(module, [], limits, list(pools), pools, Counter())
    assert [a["question_id"] for a in additions] == [200, 300, 301]
    assert [a["question_id"] for a in compose_class_paper(module, [300], limits, list(pools), pools, Counter())] == [200, 301]

    path = "/api/question-assembly/assistant/"
    body = {**scope, "target_keys": [BNU_TARGET], "source_exam_item": {"session_id": 1, "question_id": "Q900"}}
    fallback = client.post(path + "candidates", json={**body, "relative_difficulty": "easier"}).json()
    assert fallback["source_match"]["kind"] == "target_reference" and fallback["candidates"]
    assert all(sum(q["coverage_by_tier"].values()) == q["suitable_student_count"] for q in fallback["candidates"])
    assert all(q["core_count"] + q["buffer_count"] + q["extended_count"] == q["suitable_student_count"]
               for q in fallback["candidates"])
    # No keyword family is needed. One direct hit must leave other variants
    # visible, and each candidate uses the selected roster's semester standing.
    with pytest.MonkeyPatch.context() as patch:
        source = diagnosis["students"][0]["weak_points"][0]["source_question_refs"][0]
        patch.setitem(source, "assessment", {**source["assessment"], "part_difficulty": 7.,
            "evidence_version_id": "frozen", "evidence_part_id": "part1",
            "point_observations": [{"point_id": "geometry", "achieved": 0}]})
        patch.setitem(diagnosis, "_exam_standing_tiers", {"A": "lower"})
        patch.setitem(diagnosis, "_exam_source_metadata", {"1": {"Q900": {
            "bank_question_id": 900, "evidence_version_id": "frozen", "evidence_part_id": "part1",
            "frozen_step_keys": {"geometry": [BNU_PREREQ_NEAR]},
            "direct_keys": [BNU_TARGET], "target_facets": by_id[300]["target_facets"],
            "practice_observations_by_key": {BNU_TARGET: [{"part_id": "part1", "response_mode": "process_required",
                "evidence_points": [{"evidence_point_id": "geometry", "target": "合成几何判定"}]}]}}}})
        direct = {**by_id[300], "practice_observations_by_key": {BNU_TARGET: [
            {"part_id": "part1", "response_mode": "exact_objective", "evidence_points": [
                {"evidence_point_id": "different-id", "task_terms": [BNU_PREREQ_NEAR]}]}]}}
        patch.setattr(module, "_source_snapshot", lambda **kw: ([by_id[301], direct], [], ""))
        result = client.post(path + "candidates", json=body).json()
        assert result["source_match"]["kind"] == "question" and result["source_match"]["difficulty"] == 7
        assert [c["question_id"] for c in result["candidates"]] == [300, 301]
        first, other = result["candidates"]
        assert first["match_tier"] == 1 and other["match_tier"] in (2, 3)
        assert first["coverage_by_tier"] == {"lower": 1}
        assert not client.post(path + "candidates", json={**body, "relative_difficulty": "harder"}).json()["candidates"]
    gaps = client.post(path + "candidates", json={**body, "shenzhen_only": True}).json()
    assert not gaps["candidates"] and gaps["selection_summary"]["gap_breakdown"]["shenzhen"] > 0
    assert gaps["selection_summary"]["gap_breakdown"]["beyond_progress"] > 0
    assert client.post(path + "quick-draft", json={**scope, "rules": rules, "ordered_target_keys": []}).json()["question_ids"] == []
    with pytest.MonkeyPatch.context() as patch:
        calls = []
        def candidates(**kwargs):
            calls.append(kwargs)
            return {"candidates": []}
        patch.setattr(assembly, "compute_assistant_candidates", candidates)
        generations = iter([1, 2])
        patch.setattr(assembly, "commit_generation", lambda _: next(generations))
        draft = client.post(path + "quick-draft", json={**scope, "rules": rules, "use_global_limit": True,
            "chapter_id": "bnu24-math-g7-lower-c04", "sort": "priority", "ordered_target_keys": [BNU_TARGET]})
        assert draft.status_code == 409
        assert calls[0]["source_exam_item"] == (1, "Q900") and calls[0]["difficulty_max"] == rules["difficulty_max"]
        assert calls[0]["chapter_id"] == "bnu24-math-g7-lower-c04"


def _check_peer_comparisons():
    from question_bank.services.assembly_peer import compare_exams

    # All 25 historical scores tie. Retaining the boundary tie makes 15/25 exactly 60%.
    roster = [str(i) for i in range(26)]
    scores = {(1, str(i)): {s: (1, 2) for s in roster} for i in range(8)}
    scores.update({(2, str(i)): {s: (int(s != "0"), 1) for s in roster} for i in range(8)})
    answers = {s: int(s) > 10 for s in roster}
    attempts = {(i, "a"): answers for i in (1, 2, 3, 4)}
    for n in (7, 8, 11, 12):
        attempts[2, str(n)] = {str(j): bool(j) for j in range(n + 1)}
    dates = {4: "2026-03-04", 2: "2026-03-02", 3: "2026-03-02", 1: "2026-03-01"}
    result = compare_exams(dates, scores, attempts)
    assert not result[1, "a"].avoidable
    assert result[2, "a"].selected({"0"}).avoidable == {"0"}
    assert result[2, "a"] == result[3, "a"] and "0" not in result[4, "a"].avoidable
    assert not result[2, "7"].low_confidence
    for n in ("8", "11"):
        assert result[2, n].low_confidence == {"0"} and not result[2, n].avoidable
    assert result[2, "12"].avoidable == {"0"} and not result[2, "12"].low_confidence
    assert not compare_exams(dates, {k: v for k, v in scores.items() if k[1] != "7"}, attempts)[2, "a"].avoidable
    # Altering the current and all later scores cannot change either simultaneous exam.
    assert compare_exams(dates, {k: v for k, v in scores.items() if k[0] == 1}, attempts)[2, "a"] == result[2, "a"]
    # Keeping all four gives a .25 gap. The last three give a 1/6 gap.
    history = {(n, str(i)): {s: (int(n > 2 or s != "0"), 1) for s in roster}
               for n in range(1, 5) for i in range(8)}
    recent = compare_exams({n: f"2026-04-{n:02d}" for n in range(1, 6)}, history, {(5, "a"): answers})
    assert "0" in recent[5, "a"].avoidable


def _check_assembly_optimizer(module):
    from random import Random

    from question_bank.recommendation.personalized import (
        _candidate_training_keys,
        paper_similarity_allowed,
        paper_task_duplicates,
    )
    from question_bank.services.assembly_optimizer import (
        Coverage,
        _conflicts,
        _prepare,
        optimize_paper,
    )

    questions = {i: {"question_id": i, "stable_keys": [str(i)], "training_target_keys": [str(i)],
                     "difficulty": float(i), "question_type": "填空题", "question_text": text}
                 for i, text in enumerate(("求直角边", "比较根式", "分解因式", "计算体积", "求函数值"), 1)}
    rules = {"question_count": 1, "max_written_questions": 1, "max_questions_per_skill": 1}
    options = {1: Coverage(31, 1, 3, 15), 2: Coverage(15, 7, 3, 7), 3: Coverage(7, 7, 7, 7),
               4: Coverage(15, 15, 1, 15), 5: Coverage(3, 0, 0, 3, 3)}

    def choose(mode, pool=options):
        return optimize_paper(pool, questions, [], rules, mode)[0][0]["question_id"]

    assert choose("consolidate") == 2  # M-1 gains V, preserves H.
    assert choose("consolidate", {1: options[1], 4: options[4]}) == 1
    assert choose("consolidate", {1: options[1], 2: Coverage(15, 1, 3, 7, 0, 999)}) == 1
    assert choose("reduce_loss") == 4 and choose("stretch") == 5
    rules["question_count"] = 2
    pool = {1: Coverage(7, 3, 1, 1), 2: Coverage(14, 6, 2, 6), 3: Coverage(3, 1, 0, 3)}
    for quota in (1, 2):
        rules["max_questions_per_skill"] = quota
        rows, summary = optimize_paper(pool, questions, [], rules, "consolidate")
        assert [r["marginal_count"] for r in rows] == [3, 1]
        assert summary == {"covered_count": 4, "avoidable_loss_count": 3, "core_count": 3,
                           "buffer_count": 1, "step_count": 2}
        assert optimize_paper(pool, questions, [1], rules, "consolidate")[0] == rows[1:]
    questions[2]["training_target_keys"] = questions[1]["training_target_keys"]
    rules["max_questions_per_skill"] = 1
    assert not optimize_paper({2: pool[2]}, questions, [1], rules, "consolidate")[0]
    questions[3]["question_type"] = "解答题"
    rules["max_written_questions"] = 0
    assert not optimize_paper({3: pool[3]}, questions, [], rules, "consolidate")[0]

    # A stronger equivalent cannot replace a backup when it conflicts with
    # the only feasible partner. A truly dominated third option can go.
    rules.update(max_written_questions=1)
    questions[1]["practice_identity"] = questions[3]["practice_identity"] = "same"
    questions[4]["training_target_keys"] = questions[1]["training_target_keys"]
    variants = {1: Coverage(7, 1, 2, 7, 0, 10), 2: Coverage(7, 1, 2, 7, 0, 8),
                3: Coverage(8, 8, 8, 8), 4: Coverage(1, 0, 0, 1)}
    prepared = _prepare(variants, questions, [], rules, "consolidate")
    assert set(prepared.ids) == {1, 2, 3}
    rows, summary = optimize_paper(variants, questions, [], rules, "consolidate")
    assert [a["question_id"] for a in rows] == [2, 3] and summary["covered_count"] == 4
    assert not module.paper_rule_violations([2, 3], rules, _candidate_cache=questions)
    rules["max_questions_per_skill"] = 2
    relaxed = _prepare(variants, questions, [], rules, "consolidate")
    assert {qid for i, qid in enumerate(relaxed.ids) if not relaxed.single_excluded & (1 << i)} == set(prepared.ids)
    assert len(optimize_paper({1: variants[1], 2: variants[2]}, questions, [], rules, "consolidate")[0]) == 2

    examples = list(questions.values()) + [
        {**questions[2], "question_id": i, "question_text": f"求边长为{i}的正方形的面积"}
        for i in (6, 7)]
    examples.extend({**questions[i], "question_id": i + 8,
                     "question_text": "合成重复试题的完整文字" * 4, "solution_observable": "合成完整解题过程" * 4}
                    for i in (2, 5))
    masks = _conflicts(examples, [_candidate_training_keys(q) for q in examples])
    for i, left in enumerate(examples):
        for j, right in enumerate(examples[:i]):
            conflict = any(not paper_similarity_allowed(a, [b]) or paper_task_duplicates(a, [b])
                           for a, b in ((left, right), (right, left)))
            assert bool(masks[i] & (1 << j)) == bool(masks[j] & (1 << i)) == conflict

    # The reference run exercises two roster words and the full 48-way pair neighbourhood.
    rng = Random(41)
    def draw(n):
        return sum(1 << j for j in rng.sample(range(91), n))
    bank, large = {}, {}
    for i in range(450):
        fit = draw(rng.randint(5, 32))
        large[i] = Coverage(fit, fit & draw(30), fit & draw(20), fit & draw(80), 0, i)
        bank[i] = {"question_id": i, "stable_keys": [str(i % 38)], "training_target_keys": [str(i % 38)],
                   "question_text": "合成" + chr(0x5000 + i) * 15, "question_type": "解答题" if i % 3 == 0 else "选择题",
                   "difficulty": 2 + i % 4}
    rules.update(question_count=10, max_written_questions=2, max_questions_per_skill=1)
    rows, summary = optimize_paper(large, bank, [], rules, "consolidate")
    ids = [a["question_id"] for a in rows]
    assert ids == [152, 272, 173, 281, 42, 70, 35, 259, 343, 359]
    assert not module.paper_rule_violations(ids, rules, _candidate_cache=bank)
    assert (summary["covered_count"], summary["avoidable_loss_count"], summary["step_count"],
            sum(large[i].quality for i in ids)) == (90, 63, 71, 1986)
    assert sum(a["marginal_count"] for a in rows) == 90


def _check_class_draft_api(module, scope, rules, diagnosis):
    from types import SimpleNamespace

    from backend.api.routers import assembly
    from backend.api.schemas.assembly import AssemblyQuickDraftRequest
    from integration.diagnosis_profile_service import DiagnosisProfileService
    from question_bank.services import assembly_ranking
    from question_bank.services.assembly_peer import ItemLoss

    q = {"key": "1:Q900", "session_id": 1, "question_id": "Q900", "class_rate": .6,
         "bank_question_id": 900, "skill_keys": [BNU_TARGET]}
    basis = SimpleNamespace(view=lambda _: {"exams": [{"session_id": 1, "questions": [q]}]},
                            selected_losses=lambda _: {(1, "Q900"): ItemLoss(frozenset({"A"}), frozenset({"A"}))})
    service = object.__new__(DiagnosisProfileService)
    service.cache_identity = None
    source = {"bank_question_id": 900, "evidence_version_id": "v1", "evidence_part_id": "part"}
    old = {"_exam_source_metadata": {"1": {"Q900": source}}}
    projected = {**source, "frozen_step_keys": {"point": ["sk_synthetic"]}}
    service._tag_projections = lambda _: {1: SimpleNamespace(items=[
        SimpleNamespace(item_ref="Q900", source_practice_metadata=projected)])}
    recovered = service.with_assembly_draft_steps(old, {BNU_TARGET: [q]})
    assert recovered["_exam_source_metadata"]["1"]["Q900"]["frozen_step_keys"] == projected["frozen_step_keys"]
    projected["evidence_version_id"] = "v2"
    assert service.with_assembly_draft_steps(old, {BNU_TARGET: [q]}) == old and "frozen_step_keys" not in source
    service.build_assembly_profiles = lambda **_: diagnosis
    service.published_mastery_for = lambda _: None
    service.graded_activities = lambda _: []
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(assembly, "_assembly_publication", lambda *args: None)
        patch.setattr(assembly, "_exam_basis", lambda *args: basis)
        def draft(**kwargs):
            body = AssemblyQuickDraftRequest(**scope, rules=rules, **kwargs)
            return assembly.quick_draft(body, service, None, module)
        assert draft()["draft_limit"] == draft(mode="reduce_loss")["draft_limit"] == 5
        assert draft(use_global_limit=True)["draft_limit"] == rules["difficulty_max"]
        with pytest.MonkeyPatch.context() as batch:
            read = assembly_ranking._read_connection
            opens = []
            def counted(path):
                opens.append(path)
                return read(path)
            batch.setattr(assembly_ranking, "_read_connection", counted)
            second = {**q, "key": "1:Q901", "question_id": "Q901", "bank_question_id": 901}
            batch.setattr(basis, "view", lambda _: {"exams": [{"session_id": 1, "questions": [q, second]}]})
            batch.setattr(basis, "selected_losses", lambda _: {
                (1, name): ItemLoss(frozenset({"A"}), frozenset({"A"})) for name in ("Q900", "Q901")})
            preview = draft(mode="stretch", coverage_only=True)
            assert not opens
            first = assembly._exam_view_with_counts(basis, ["甲"])["default_loss_counts"]
            assert first == {BNU_TARGET: {"attempted_loss_student_count": 1, "avoidable_loss_count": 1}}
            assert draft(mode="stretch")["target_metrics"] == preview["target_metrics"]
            assert len(opens) == 1
        ids = {300, 301}
        combined = assembly_ranking.read_ranking_batch(module, scope["curriculum_volume_id"], ids | {200}, {900, 901})
        for source_id in (900, 901):
            separate, freq, checked = assembly_ranking.ranking_signals(
                module, scope["curriculum_volume_id"], ids, source_id)
            assert combined.similarities(ids, source_id) == separate
            assert {i: combined.frequencies.get(i) for i in ids} == {i: freq.get(i) for i in ids}
            assert combined.checked.intersection(ids) == checked.intersection(ids)
        assert preview["draft_limit"] == rules["difficulty_max"] and not preview["additions"]
        assert preview["target_metrics"][BNU_TARGET] == {
            "attempted_loss_student_count": 1, "avoidable_loss_count": 1, "max_fit_count": 1}
        result = draft(mode="stretch")
        assert result["coverage"]["covered_count"] == result["coverage"]["avoidable_loss_count"] == 1
        assert sum(a["marginal_count"] for a in result["additions"]) == 1
        assert "student_id" not in str(result)
        existing = draft(question_ids=result["question_ids"][:1], ordered_target_keys=[], mode="stretch")
        assert not existing["additions"] and existing["coverage"]["covered_count"] == 1
        picked = result["question_ids"][0]
        changes = {picked: None, 900: picked, 901: None}
        counts = draft(mode="stretch", coverage_only=True, question_ids=[picked], preview_changes=changes)
        assert counts["basket_coverage"] == {"current": 1, "after": {picked: 1, 900: 0, 901: 1}}
        assert "student_id" not in str(counts) and "fit_by_question" not in str(counts)
        assert draft()["draft_limit"] == 5
        generations = iter([7, 8])
        patch.setattr(assembly, "commit_generation", lambda _: next(generations))
        with pytest.raises(assembly.ApiError) as conflict:
            draft()
        assert conflict.value.code == "assembly_source_changed"

    # A request for just one pupil's class still uses the other class's scores.
    roster = [{"id": i, "class_name": "甲" if i == 1 else "乙"} for i in range(1, 14)]
    exams = [{"id": i, "created_at": f"2026-02-0{i}", "curriculum_volume_id": scope["curriculum_volume_id"]}
             for i in (1, 2)]
    rubric = {"questions": [{"question_id": f"Q{i}", "question_type": "choice", "max_score": 1}
                            for i in range(8)]}
    def synthetic_rows(*, student_ids, **_):
        return [{"session_id": n, "student_id": s, "question_id": f"Q{i}",
                 "score_awarded": int(n == 1 or s != 1), "teacher_final_max_score": 1}
                for s in student_ids for n in (1, 2) for i in range(8)]
    service.materialized_mastery = False
    service.question_bank_db_path = module.db_path
    service.db = SimpleNamespace(students=SimpleNamespace(list_students=lambda: roster),
        sessions=SimpleNamespace(list_grading_sessions=lambda: exams),
        results=SimpleNamespace(_load_session_rubric=lambda _: rubric, get_active_assessment_rows=synthetic_rows,
            _load_rubric_maps_for_session=lambda *a, **kw: {"score": {}}, get_session_combined_scores=lambda _: {}))
    single = service.assembly_exam_basis(class_ids=["甲"], volume_id=scope["curriculum_volume_id"],
        prepared_causes=({}, {}), prepared_projections={n: SimpleNamespace(items=()) for n in (1, 2)})
    view = single.view(["甲"])
    assert view["student_count"] == 1 and view["exams"][0]["questions"][0]["avoidable_loss_count"] == 1
    assert "student_id" not in str(view) and not single.view(["乙"])["exams"]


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
    from types import SimpleNamespace

    from fastapi.testclient import TestClient

    from backend.api.app import create_app
    from backend.api.dependencies import (
        get_assembly_workspace_service,
        get_personalized_recommendation_module,
        get_question_bank_read_service,
        get_question_bank_write_service,
        get_request_diagnosis_profile_service,
        get_request_personalized_recommendation_module,
    )
    from question_bank.services.assembly_workspace_service import (
        AssemblyWorkspaceService,
    )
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
    from question_bank.services.source_question_link_service import (
        SourceQuestionLinkService,
    )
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
    # Missing cause analysis does not turn a zero on a graded objective
    # question into a blank. A confirmed blank remains excluded.
    rubric_path.write_text(json.dumps({"questions": [
        {"question_id": "Q1", "question_type": "choice", "max_score": 10}
    ]}), encoding="utf-8")
    with grading_db._connect() as conn:
        conn.execute("UPDATE grading_sessions SET curriculum_volume_id=? WHERE id=7", (config.curriculum_volume_id,))
        conn.execute("UPDATE session_details SET score_awarded=0 WHERE result_id=7001")
    basis_args = {"class_ids": ["合成班"], "volume_id": config.curriculum_volume_id,
                  "prepared_projections": {7: SimpleNamespace(items=())}}
    def attempted(availability, causes):
        view = diagnosis_service.assembly_exam_basis(**basis_args, prepared_causes=(availability, causes)).view(["合成班"])
        return view["exams"][0]["questions"][0]["attempted_loss_student_count"]
    assert attempted({}, {}) == 1
    assert attempted({(7, "Q1"): {"status": "current"}}, {(7, 12, "Q1"): [{"category": "未作答"}]}) == 0

    # One exam attendee still blocks the original for twenty pupils. One
    # practice attendee does not, but two (exactly ten percent) do.
    ids = tuple(map(str, range(20)))
    activities = [{"session_id": 7, "student_id": "12", "occurred_at": "2026-04-05"}]
    recent, _ = direct_module.assembly_recent(ids, graded_activities=activities)
    assert 900 in recent["12"]
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(direct_module, "_recent_question_ids", lambda owners, **kw: {
            sid: ({300, 301} if sid == "1" else {301} if sid == "2" else set()) for sid in owners})
        recent, counts = direct_module.assembly_recent(ids)
        assert counts[300] == 1 and recent["1"] == {301}
        assert direct_module.assembly_recent(ids[:10])[0]["1"] == {300, 301}
        assert not any(direct_module.assembly_recent(ids[3:])[0].values())
