"""Shared synthetic question-bank fixtures for API and browser tests."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from question_bank.stored_json import encode_stored_json

from question_bank.models.question import QuestionCreate
from question_bank.models.tag_schema import TagAnalysis
from question_bank.services.question_read_service import QuestionBankReadService
from question_bank.services.question_write_service import QuestionBankWriteService


class QuestionBankTestStore:
    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.reader = QuestionBankReadService(self.db_path, data_root=self.db_path.parent)
        self.writer = QuestionBankWriteService(
            self.db_path,
            data_root=self.db_path.parent,
        )

    def add_question(self, question: QuestionCreate) -> int:
        return self.writer.add_question(question)

    def get_question(self, question_id: int):
        return self.reader.get_question(question_id)

    def save_tag_analysis(self, question_id: int, analysis: TagAnalysis, **kwargs):
        return self.writer.save_tag_analysis(question_id, analysis, **kwargs)

    def delete_question(self, question_id: int) -> bool:
        revision = self.writer.get_revision(question_id)
        self.writer.set_deleted(
            question_id,
            expected_revision=revision,
            deleted=True,
        )
        return True


__all__ = ["QuestionBankTestStore"]


def _font(size: int):
    from PIL import ImageFont

    for family in ("arial.ttf", "DejaVuSans.ttf"):
        try:
            return ImageFont.truetype(family, size)
        except OSError:
            continue
    return ImageFont.load_default()


def _seed_visual_assets(asset_path: Path, preview_path: Path) -> None:
    from PIL import Image, ImageDraw

    asset = Image.new("RGB", (960, 360), "#f8fafc")
    draw = ImageDraw.Draw(asset)
    draw.rounded_rectangle(
        (12, 12, 947, 347),
        radius=22,
        fill="#ffffff",
        outline="#2563eb",
        width=4,
    )
    draw.text(
        (48, 42),
        "ANONYMOUS FORMULA ASSET",
        fill="#1e3a5f",
        font=_font(30),
    )
    draw.text(
        (48, 108),
        "f(x) = sum[(x_k^2 + 2x_k y_k + y_k^2) / (1 + k^2)]",
        fill="#111827",
        font=_font(24),
    )
    draw.line((70, 290, 890, 290), fill="#64748b", width=3)
    draw.line((480, 190, 480, 325), fill="#64748b", width=3)
    points = []
    for x in range(-180, 181, 4):
        screen_x = 480 + x
        screen_y = 292 - int((x / 28) ** 2)
        points.append((screen_x, screen_y))
    draw.line(points, fill="#b04444", width=5)
    asset.save(asset_path, format="PNG", optimize=True)

    preview = Image.new("RGB", (1200, 1600), "#e5e7eb")
    draw = ImageDraw.Draw(preview)
    draw.rounded_rectangle(
        (70, 50, 1130, 1550),
        radius=18,
        fill="#ffffff",
        outline="#cbd5e1",
        width=4,
    )
    draw.text(
        (120, 105),
        "ANONYMOUS QUESTION PREVIEW",
        fill="#1e3a5f",
        font=_font(42),
    )
    draw.line((120, 178, 1080, 178), fill="#2563eb", width=5)
    draw.text((120, 230), "QUESTION 1", fill="#111827", font=_font(34))
    draw.multiline_text(
        (120, 305),
        (
            "LONG_FORMULA\n"
            "Let f(x) = sum from k=1 to 120 of\n"
            "(x_k^2 + 2x_k y_k + y_k^2) / (1 + k^2).\n"
            "Prove that the function has a unique minimum."
        ),
        fill="#20242a",
        font=_font(28),
        spacing=18,
    )
    draw.rounded_rectangle(
        (120, 600, 1080, 1070),
        radius=12,
        fill="#f8fafc",
        outline="#94a3b8",
        width=3,
    )
    draw.line((180, 950, 1010, 950), fill="#64748b", width=3)
    draw.line((595, 650, 595, 1015), fill="#64748b", width=3)
    points = []
    for x in range(-300, 301, 5):
        screen_x = 595 + x
        screen_y = 950 - int((x / 34) ** 2)
        points.append((screen_x, screen_y))
    draw.line(points, fill="#b04444", width=6)
    draw.text(
        (120, 1130),
        "Show the complete reasoning and verify the minimum.",
        fill="#374151",
        font=_font(28),
    )
    for y in range(1215, 1460, 55):
        draw.line((120, y, 1080, y), fill="#d1d5db", width=2)
    preview.save(preview_path, format="PNG", optimize=True)


def _seed_question_bank(paths) -> None:
    from backend.repositories.db_manager import DBManager
    from question_bank.database.schema import initialize_database

    DBManager(paths.db_path).initialize()
    initialize_database(paths.qb_db_path)
    asset_root = paths.data_root / "question_bank" / "extracted_images"
    preview_root = paths.data_root / "question_bank" / "previews"
    rich_root = paths.data_root / "question_bank" / "rich_content"
    asset_root.mkdir(parents=True, exist_ok=True)
    preview_root.mkdir(parents=True, exist_ok=True)
    rich_root.mkdir(parents=True, exist_ok=True)
    _seed_visual_assets(
        asset_root / "formula.png",
        preview_root / "question-1.png",
    )

    long_formula = (
        "LONG_FORMULA：设 f(x)=∑_{k=1}^{120} "
        "(x_k²+2x_ky_k+y_k²)/(1+k²)，证明在给定约束下函数取得唯一最小值。"
    )
    with sqlite3.connect(paths.qb_db_path) as conn:
        conn.execute(
            """
            INSERT INTO papers (
                id, title, source_file, year, province, city, exam_type,
                grade, semester, import_status, content_fingerprint
            ) VALUES (
                1, '匿名九年级期末试卷', 'anonymous.docx', '2025', '广东省',
                '深圳市', '期末', '九年级', '下学期', 'success', 'browser-fixture'
            )
            """
        )
        rows = []
        for question_id in range(1, 106):
            text = long_formula if question_id == 1 else (
                f"匿名验收题目 {question_id}：计算并说明完整推理过程。"
            )
            answer = f"匿名答案 {question_id}"
            if question_id == 3:
                text = "用配方法求二次函数 $y=x^2-4x+6$ 的最小值，并写出此时 $x$ 的值。"
                answer = "$y=(x-2)^2+2$，当 $x=2$ 时最小值为 $2$。"
            image_paths = json.dumps(
                ["question_bank/extracted_images/formula.png"]
                if question_id == 1
                else []
            )
            rows.append(
                (
                    question_id,
                    1,
                    str(question_id),
                    "解答题" if question_id % 2 else "填空题",
                    text,
                    answer,
                    "1",
                    image_paths,
                    str((question_id % 10) + 1),
                    int(question_id == 1),
                )
            )
        conn.executemany(
            """
            INSERT INTO questions (
                id, paper_id, question_number, question_type, question_text,
                answer_text, page_range, image_paths, difficulty, has_images
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            rows,
        )
        conn.executemany(
            """
            INSERT INTO question_tags (
                question_id, tag_type, tag_value, confidence, source
            ) VALUES (?, ?, ?, ?, 'manual')
            """,
            [
                (1, "knowledge_point", "函数最值", 0.95),
                (1, "ability", "运算能力", 0.90),
                (1, "method", "配方法", 0.90),
                (1, "exam_scope", "期末", 1.0),
            ],
        )
        conn.execute(
            """
            INSERT INTO question_previews (
                question_id, preview_type, image_path, page_number, status
            ) VALUES (
                1, 'question', 'question_bank/previews/question-1.png', 1, 'ready'
            )
            """
        )
        conn.commit()

    rich_root.joinpath("question_1.json").write_text(
        json.dumps(
            {
                "version": 3,
                "question_id": 1,
                "question_blocks": [
                    {
                        "text": long_formula,
                        "image_relationships": {
                            "rId1": "question_bank/extracted_images/formula.png"
                        },
                    }
                ],
                "answer_blocks": [
                    {
                        "text": "匿名答案：先配方，再比较边界条件。",
                        "image_relationships": {},
                    }
                ],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    (paths.data_root.parent / "anonymous-import.docx").write_bytes(
        b"anonymous browser fixture"
    )


def _seed_skill_browsing(paths) -> None:
    from tests.current_knowledge_support import install_current_knowledge
    from question_bank.database.schema import connect
    from question_bank.taxonomy.curriculum_catalog import curriculum_volume
    from question_bank.training_criteria import QuestionAnalysisInputLoader, solution_evidence_source_content_hash
    install_current_knowledge(paths.qb_db_path, taxonomy_revision=7)
    with connect(paths.qb_db_path) as conn:
        volume = curriculum_volume(volume_id='bnu24-math-g8-upper')
        conn.execute('UPDATE papers SET grade=?,semester=?,textbook_version=? WHERE id=1', (volume['grade'], volume['semester'], volume['textbook_version']))
        release = conn.execute("SELECT release_id FROM knowledge_graph_releases WHERE status='active'").fetchone()[0]
        nodes = conn.execute("SELECT stable_key,display_name FROM knowledge_graph_node_profiles WHERE release_id=? AND status='active' AND stable_key LIKE 'sk_bnu24_math_g8_upper_1_1_%' ORDER BY stable_key LIMIT 2", (release,)).fetchall()
    inputs = QuestionAnalysisInputLoader(db_path=paths.qb_db_path, data_root=paths.data_root).load([1, 2, 4, 5, 6, 7, 8])
    with connect(paths.qb_db_path) as conn:
        for question in inputs:
            qid = question.question_id
            source_hash = solution_evidence_source_content_hash(question)
            version = f'{qid:064x}'
            points = [{ 'evidence_point_id': f'p{number}', 'target': target, 'observable_evidence': target, 'equivalent_rules': [], 'counterexamples': [], 'fine_term_links': [{'fine_term_id': node['stable_key'], 'fine_term_name': node['display_name'], 'role': 'direct', 'core_resolution': { 'status': 'resolved', 'stable_keys': [node['stable_key']], 'reason': 'TEST' }}] if qid != 4 else [] } for number, (target, node) in enumerate(zip(['列式并确定数量关系', '计算并检验结论'], nodes), 1)]
            payload = { 'schema_version': 'question-solution-evidence-v2', 'question_id': qid, 'source_content_hash': source_hash, 'content_hash': version, 'version_id': version, 'parts': [{ 'part_id': 'part-1', 'label': '本题', 'response_mode': 'process_required', 'canonical_answer': 'TEST-合成答案', 'accepted_forms': [], 'full_answer': 'TEST-合成解析', 'proof_obligations': [], 'visual_requirements': [], 'deduction_policy': [], 'allow_alternative_methods': True, 'evidence_points': points }], 'auxiliary_rules': [], 'rationale': 'TEST-页面验收', 'confidence': .9 }
            conn.execute("INSERT INTO question_solution_evidence_versions(evidence_version_id,question_id,source_content_hash,schema_version,content_hash,evidence_json,status,source_kind,source_reference,created_by,graph_release_id,evidence_semantic_version_id) VALUES(?,?,?,'question-solution-evidence-v2',?,?,'approved','combined_model','TEST','TEST',?,?)", (version, qid, source_hash, version, encode_stored_json(json.dumps(payload, ensure_ascii=False)), release, version))
            if qid != 4:
                from question_bank.solution_evidence.link_storage import insert_own_links
                insert_own_links(conn, (
                    (version, qid, 'part-1', f'p{number}', release, 'direct', node['stable_key'],
                     node['stable_key'], 'resolved', 1.0, 'link_job', '', None)
                    for number, node in enumerate(nodes, 1)
                ))
