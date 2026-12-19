from __future__ import annotations
import gzip
import sqlite3
from contextlib import contextmanager, nullcontext
from pathlib import Path
import pytest
from fastapi.testclient import TestClient
from backend.files.storage_housekeeping import ReclaimPass
from question_bank.database.schema import initialize_database
from question_bank.services.question_write_service import ConfirmedQuestionTag, QuestionBankWriteService, QuestionWriteConflict

from question_bank.database.schema import connect
from question_bank.solution_evidence.link_storage import insert_own_links
from question_bank.services.question_read_service import QuestionBankReadService
from question_bank.services.question_write_service import PaperPermanentDeleteSelection
from tests.current_knowledge_support import install_current_knowledge


from question_bank.importers import batch_importer
from question_bank.importers.batch_importer import ScannedPaper
from question_bank.importers.types import ExtractedDocument


@pytest.fixture
def write_seed(
    tmp_path: Path,
) -> tuple[QuestionBankWriteService, int, str]:
    db_path = tmp_path / "question_bank.db"
    initialize_database(db_path)
    with sqlite3.connect(db_path) as conn:
        conn.execute(
            """
            INSERT INTO papers (id, title, import_status)
            VALUES (1, 'Paper', 'success')
            """
        )
        conn.execute(
            """
            INSERT INTO questions (
                id, paper_id, question_number, question_text
            ) VALUES (1, 1, '1', 'Question')
            """
        )
        conn.execute(
            """
            INSERT INTO question_tags (
                question_id, tag_type, tag_value, confidence, source, model_name
            ) VALUES (1, 'knowledge_point', '旧标签', 0.7, 'ai', 'model-x')
            """
        )
        conn.commit()
    service = QuestionBankWriteService(
        db_path,
        data_root=tmp_path / "data",
    )
    return service, 1, service.get_revision(1)


def _load_tags(db_path: Path, question_id: int) -> list[sqlite3.Row]:
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        return conn.execute(
            """
            SELECT tag_type, tag_value, confidence, source, model_name
            FROM question_tags
            WHERE question_id = ?
            ORDER BY id
            """,
            (question_id,),
        ).fetchall()
    finally:
        conn.close()


def test_replace_tags_conflicts_instead_of_overwriting_newer_state(
    write_seed,
) -> None:
    service, question_id, revision = write_seed
    service.replace_tags(
        question_id,
        expected_revision=revision,
        tags=[ConfirmedQuestionTag("knowledge_point", "一次函数", 1.0)],
    )

    with pytest.raises(QuestionWriteConflict) as caught:
        service.replace_tags(
            question_id,
            expected_revision=revision,
            tags=[ConfirmedQuestionTag("knowledge_point", "二次函数", 1.0)],
        )

    assert caught.value.current_revision != revision
    assert _load_tags(service.db_path, question_id)[0]["tag_value"] == "一次函数"

    # A reviewed essay part must survive a resumed batch and its later withdrawal.
    import json
    from question_bank.services.essay_tasks import save_tasks, task_details
    from tools.essay_task_maintenance import _rollback
    with connect(service.db_path) as conn:
        conn.execute("UPDATE questions SET question_type='解答题' WHERE id=?", (question_id,))
        layout = [{"part_id": f"part-{i}", "label": f"（{i}）", "evidence_points": []} for i in (1, 2)]
        conn.execute("INSERT INTO question_solution_evidence_versions(evidence_version_id,question_id,source_content_hash,schema_version,"
                     "content_hash,evidence_json,status,source_kind,source_reference,created_by) VALUES(?,?,?,'question-solution-evidence-v2',"
                     "?,?,'approved','combined_model','TEST-essay','test')",
                     ("e" * 64, question_id, "a" * 64, "b" * 64, json.dumps({"parts": layout})))
        def classification(part, kind, tool=""):
            return {"part_id": part["part_id"], "label": part["label"], "pending_reason": "", "tasks": [
                dict(kind=kind, object="", tool=tool, grid=False, application=False, basis="TEST-题面要求")]}
        rows = [classification(layout[0], "几何作图", "尺规"), classification(layout[1], "几何证明")]
        save_tasks(conn, service.db_path, question_id, rows, source="ai", batch="TEST-batch")
    revision = service.get_revision(question_id)
    client = _write_client(service)
    route = f"/api/question-bank/questions/{question_id}/essay-tasks"
    update = dict(expected_revision=revision, parts=[classification(layout[0], "几何作图", "仅用直尺")])
    assert client.put(route, json=update).status_code == 200
    assert client.put(route, json=update).status_code == 409
    with connect(service.db_path) as conn:
        save_tasks(conn, service.db_path, question_id, rows, source="ai", batch="TEST-batch")
        assert _rollback(conn, "TEST-batch", True)["撤回小问数"] == 1
    with connect(service.db_path) as conn:
        first, second = task_details(conn, service.db_path, question_id)
        assert first["source"] == "manual" and first["tasks"][0]["tool"] == "仅用直尺"
        assert second["pending_reason"] and not second["tasks"]
        assert not conn.execute("SELECT 1 FROM essay_task_hits WHERE whole=1 OR term='几何证明'").fetchone()
        assert conn.execute("SELECT labels FROM essay_task_hits WHERE term='几何作图|仅用直尺'").fetchone()[0] == '["（1）"]'


def _write_client(service: QuestionBankWriteService) -> TestClient:
    from backend.api.app import create_app
    from backend.api.dependencies import get_question_bank_write_service

    app = create_app()
    app.dependency_overrides[get_question_bank_write_service] = lambda: service
    return TestClient(app)


def test_question_delete_and_restore_routes(write_seed, monkeypatch) -> None:
    from backend.api.dependencies import get_question_bank_read_service
    from path_manager import get_path_manager
    from question_bank.services import similar_question_ranker
    from question_bank.services.question_projection import upgrade_read_models

    service, question_id, _ = write_seed
    paths = get_path_manager()
    monkeypatch.setattr(paths, "_taxonomy_state_path", service.data_root / "publish-taxonomy.json")
    with connect(service.db_path, data_root=service.data_root) as conn:
        other_question_id = conn.execute(
            "INSERT INTO questions(paper_id,question_number,question_text) "
            "SELECT paper_id,'2',question_text FROM questions WHERE id=? RETURNING id", (question_id,)
        ).fetchone()[0]
    monkeypatch.setattr(paths, "_taxonomy_state_path", service.data_root / "serve-taxonomy.json")
    client = _write_client(service)
    client.app.dependency_overrides[get_question_bank_read_service] = lambda: QuestionBankReadService(
        service.db_path, data_root=service.data_root,
    )
    similar_path = f"/api/question-bank/questions/{other_question_id}/similar"
    before = client.get(similar_path)
    assert before.status_code == 200
    assert [item["id"] for item in before.json()["items"]] == [question_id]

    deleted = client.request(
        "DELETE",
        f"/api/question-bank/questions/{question_id}",
        json={"expected_revision": service.get_revision(question_id)},
    )
    assert deleted.status_code == 200
    assert deleted.json()["deleted"] is True
    after_delete = client.get(similar_path)
    assert after_delete.status_code == 200
    assert after_delete.json()["items"] == []

    def unavailable_similarity(*_args, **_kwargs):
        raise OSError("TEST similarity publication interrupted")

    with monkeypatch.context() as publication:
        publication.setattr(similar_question_ranker, "maintain_similarity", unavailable_similarity)
        restored = client.post(
            f"/api/question-bank/questions/{question_id}/restore",
            json={"expected_revision": deleted.json()["revision"]},
        )

    assert restored.status_code == 200
    assert restored.json()["deleted"] is False
    pending = client.get(similar_path)
    assert pending.status_code == 503
    assert pending.json()["error"]["code"] == "question_bank_snapshot_unavailable"

    upgrade_read_models(service.db_path, service.data_root)
    after_restore = client.get(similar_path)
    assert after_restore.status_code == 200
    assert [item["id"] for item in after_restore.json()["items"]] == [question_id]
    assert after_restore.json()["items"][0]["similarity_score"] == before.json()["items"][0]["similarity_score"]
    _check_generation_recovery(client, service, question_id)


def _check_generation_recovery(client, service, question_id):
    import json
    import time
    from types import SimpleNamespace
    from unittest.mock import Mock
    from question_bank.generation.board import Board, digest
    from question_bank.generation.weduboard import Params, branch
    from backend.api.dependencies import get_question_bank_db_path, get_data_root, get_job_manager
    from backend.jobs.manager import JobManager
    from backend.jobs.question_generation import GatewayModel, register
    from backend.jobs.store import JobStore
    from tests.api_e2e.math_model import MathModel

    # Match the browser's curriculum-linked release (the legacy revision has no volume mapping).
    install_current_knowledge(service.db_path, taxonomy_revision=7)
    # Frozen full system + user messages for WeduBoard 7cdebf26, slot 2.
    original = dict(type="解答", stem="求 $x^2-6x+5$ 的最小值。", level="中等",
                    knowledgePoints=["配方法"], options=[], answer="TEST-private-answer")
    options = Params(grade="九年级", type_mix={"解答":1, "单选":1}, modifiers=["reverse","parameter"], goal="保持等式成立")
    assert digest(branch(original, options, 1, [original["stem"], "合成单选题"], 0)) == (
        "0ad95cc90bd36025490a69caf8686f0edc5f31993db7ee1b951dd50204eb2caf"
    )
    # No SDK or network. The transport must preserve the original two messages.
    wire = branch(original, options, 1, [original["stem"], "合成单选题"], 0)
    transport = Mock(return_value={"output_text":"{}", "usage":{"input_tokens":30}})
    stub = SimpleNamespace(config_gateway=SimpleNamespace(responses=transport), config_client=object())
    reply, usage = GatewayModel(stub, "TEST-only", "v1").send("question", wire, "TEST-id", lambda: False)
    assert reply == "{}" and usage["prompt_tokens"] == 30
    assert transport.call_args.kwargs["kwargs"]["input"] == wire
    assert transport.call_args.kwargs["allow_retry"] is False
    from integration.data_generation import has_version_coverage
    assert has_version_coverage(service.db_path)
    from backend.jobs.generation_models import GenerationRoutes
    from question_bank.generation.verification import matches, compare
    from question_bank.generation.weduboard import verify
    assert verify(original) == verify({**original, "answer":"TEST-other", "explanation":"TEST-secret"})
    assert "TEST-" not in json.dumps(verify(original))
    assert matches(dict(type="多选", answer="AC"), "C、A")
    assert matches(dict(type="填空", answer="0.5"), r"$\frac{1}{2}$")
    assert matches(dict(type="判断", answer="正确"), "√")
    assert not matches(dict(type="解答", answer="x=2"), "y=2")
    assert not matches(dict(type="填空", answer="2"), "1+1")
    solution = dict(blindAnswer="B", blindSteps="独立求解", wellPosed=True, scopeClean=True, agrees=True)
    assert not compare(dict(type="单选", answer="A"), solution)["passed"]
    assert not compare(dict(type="单选", answer="B"), dict(solution, scopeClean=False))["passed"]
    model = MathModel()
    general = SimpleNamespace(profile="TEST-analysis", send=Mock(side_effect=lambda *args: model.send(*args)))
    routes = GenerationRoutes(model, general)
    manager = JobManager(JobStore(service.db_path.parent / "grading.db"), max_workers=1)
    register(manager, service.db_path, service.data_root, routes)
    client.app.dependency_overrides.update({get_question_bank_db_path: lambda: service.db_path,
                                            get_data_root: lambda: service.data_root, get_job_manager: lambda: manager})
    prefix = "/api/question-generation/"
    def post(url, **body):
        response = client.post(prefix + url, json=body)
        assert response.status_code in (200, 202), response.text
        return response.json()

    def run(expected="done", **kwargs):
        plan = post("plans", **kwargs)
        first_call = len(model.calls)
        token = {"id": plan["id"], "plan_hash": plan["plan_hash"]}
        request = {**token, **post("confirm", **token), "submit_token": plan["id"]}
        job = post("runs", **request)
        assert post("runs", **request) == job
        for _ in range(300):
            state = client.get(prefix + "board").json()
            if state["runs"][0]["status"] not in ("queued", "running"):
                break
            time.sleep(.02)
        assert state["runs"][0]["status"] == expected, state["runs"][0]
        if expected == "done" and not plan["attached"]:
            assert model.calls[first_call][1] == [
                {"role": "system", "content": plan["system"]}, {"role": "user", "content": plan["preview"]}]
        return state["cards"]

    try:
        source = post("sources", id=question_id, x=50, y=90)
        params = dict(grade="九年级", type_mix={"解答": 1, "单选": 1}, modifiers=["reverse", "parameter"])
        assert client.post(prefix+"plans", json={**source, "version":1, "phase":"generate",
                           "params":dict(params, modifiers=["rephrase","reverse"])}).status_code == 422
        assert client.post(prefix+"plans", json={**source, "version":1, "phase":"generate",
                           "params":dict(params, extra="学号：TEST-private")}).status_code == 422
        assert not model.calls
        board = Board(service.db_path, service.data_root)
        assert board.source(question_id, 90, 90, [{"id":"TEST-local", "label":"配方漏减常数", "count":37,
                       "target_step":"第2步 · 配方", "correct_requirement":"等号两侧同时补入相同常数"}]) == source["card"]
        cards = run(**source, version=1, phase="generate", params=params, target="TEST-local")
        assert len(cards) == 3 and len(model.calls) == 2
        assert cards[1]["content"]["type"] == "单选"
        first, second = [m[1][1]["content"] for m in model.calls]
        assert "source_question" in first and "reference_answer" not in first
        assert "配方漏减常数" in first and "TEST-local" not in first and '"count":37' not in first
        assert "等号两侧同时补入相同常数" in first and "第2步 · 配方" in first and "learning_context" in first
        # A lesson without mapped mistakes must not reuse the previous class's targets.
        assert board.source(question_id, 90, 90, []) == source["card"]
        assert client.post(prefix+"plans", json={**source, "version":1, "phase":"generate",
                           "params":params, "target":"TEST-local"}).status_code == 409
        assert len(model.calls) == 2
        assert cards[1]["content"]["stem"] in second
        draft = {"card":cards[2]["id"], "version":1}
        post("decisions", **draft, action="review")
        checked = run(**draft, phase="check")
        assert checked[2]["result"]["passed"]
        assert checked[2]["result"]["pending"] is False
        assert [call.args[0] for call in general.send.call_args_list] == ["analysis", "links"]
        assert set(json.loads(model.calls[2][1][1]["content"].splitlines()[1])["question"]) == {"type","stem","options"}
        usage = client.get(prefix + "board").json()["runs"][0]["usage"]
        assert [(u["role"], u["model"], u["calls"], u["tokens"]) for u in usage] == [
            ("question_generation", model.profile, 1, 50), ("general", general.profile, 2, 100)]
        history = client.get(prefix+"history/"+draft["card"]).json()
        assert history["origin"]["model"] == model.profile
        assert history["versions"][0]["review"]["models"] == routes.models
        assert [stage for stage,_ in model.calls[2:]] == ["blind_verify", "analysis", "links"]
        training = checked[2]["result"]["training"]
        assert "抵消" in training["training_goal"] and training["mastery_criteria"] and not training["distractors"]
        annotation = model.calls[3][1][1]["content"]
        assert "第2步 · 配方" in annotation and "等号两侧同时补入相同常数" in annotation
        assert "TEST-local" not in annotation and '"count":37' not in annotation
        assert all("配方漏减常数" not in model.calls[i][1][1]["content"] for i in (2, 4))
        post("decisions", **draft, action="edit", draft={**cards[2]["content"], "stem": cards[2]["content"]["stem"]+" 请说明理由。"})
        assert client.get(prefix+"board").json()["cards"][2]["result"] is None
        assert client.post(prefix+"publications", json=draft).status_code == 409
        draft["version"] = 2
        assert client.post(prefix+"publications", json=draft).status_code == 409
        post("decisions", **draft, action="review")
        revised = run(**draft, phase="check")
        # Interrupt between durable response and local acceptance. Recovery cannot contact the model.
        with sqlite3.connect(service.db_path) as db:
            node = cards[2]["node_id"]
            rid = db.execute("SELECT run_id FROM generation_checks WHERE node_id=? AND version=2", (node,)).fetchone()[0]
            db.execute("DELETE FROM generation_checks WHERE run_id=?", (rid,))
            db.execute("UPDATE generation_items SET status='pending' WHERE run_id=?", (rid,))
            db.execute("UPDATE generation_runs SET status='failed' WHERE id=?", (rid,))
        assert post(f"runs/{rid}/receive") == {"received":1}
        assert len(model.calls) == 8
        published = post("publications", **draft)
        assert post("publications", **draft) == published
        saved = client.get(f"/api/question-bank/questions/{published['id']}").json()
        assert saved["generation_training"] == revised[2]["result"]["training"] == training
        assert client.get(f"/api/question-bank/questions/{question_id}").json()["generation_training"] is None
        def in_volume(volume):
            response = client.get("/api/question-bank/questions", params={
                "curriculum_volume_ids": volume, "question_ids": published["id"]})
            assert response.status_code == 200, response.text
            return [r for r in response.json()["items"] if r["id"] == published["id"]]

        assert not in_volume("bnu24-math-g8-upper")
        found = in_volume("bnu24-math-g9-upper")
        assert found and found[0]["paper_id"] is None
        assert len(model.calls) == 8
        with sqlite3.connect(service.db_path) as db:
            from question_bank.generation.training import published_training
            assert published_training(db, saved) == training
            assert published_training(db, {**saved, "answer_text": "TEST 修订"}) is None
            assert db.execute("SELECT id,paper_id FROM questions WHERE origin_type='ai_variant'").fetchall() == [(published["id"],None)]
            assert db.execute("SELECT count(*) FROM generation_attempts WHERE status='received'").fetchone()[0] == 8
            formula, score = db.execute("""SELECT d.formula_difficulty, q.difficulty
                       FROM question_part_difficulty_features d JOIN questions q ON d.question_id=q.id
                       WHERE q.id=? AND d.is_active=1""", (published["id"],)).fetchone()
            assert round(formula, 1) == float(score) == revised[2]["result"]["tags"]["difficulty"]
        assert client.get(prefix+"history/"+draft["card"]).json()["origin"]["slot"] == 1
        # A grandchild can use a retained, unpublished parent without publishing it.
        parent = {"card":cards[1]["id"], "version":1}
        post("decisions", **parent, action="keep")
        mix = dict(params, type_mix={k:1 for k in ("解答", "填空", "判断", "多选", "单选")})
        tree = run(**parent, phase="generate", params=mix)
        assert [c["content"]["type"] for c in tree[-5:]] == ["单选", "多选", "填空", "判断", "解答"]
        assert not tree[1]["question_id"] and all(c["parent_id"] == tree[1]["node_id"] for c in tree[-5:])
        assert all('"source_depth":1' in m[1][1]["content"] for m in model.calls[-5:])
        from question_bank.services.assembly_workspace_service import AssemblyWorkspaceService
        basket = AssemblyWorkspaceService(service.data_root)
        before = basket.load_draft()
        basket.add_questions(expected_revision=before.revision, question_ids=[question_id])

        def adopt_and_wait(c, token):
            payload = dict(card=c["id"], version=c["version"], model=routes.profile, basket=True, submit_token=token*32)
            job = post("adoptions", **payload)
            manager.wait(job["job_id"], timeout=10)
            assert post("adoptions", **payload) == job
            state = client.get(prefix+"board").json()
            return next(x for x in state["cards"] if x["id"]==c["id"])

        start = len(model.calls)
        adopted = adopt_and_wait(tree[-1], "a")
        assert adopted["question_id"] and adopted["result"]["passed"] and adopted["reviewed"]
        assert list(basket.load_draft().order_ids)[-2:] == [question_id,adopted["question_id"]]
        assert len(model.calls) == start + 3
        assert client.post(prefix+"adoptions", json=dict(card=adopted["id"], version=1, model=routes.profile,
                           basket=True, submit_token="b"*32)).status_code == 409
        bad = tree[-2]
        post("decisions", card=bad["id"], version=1, action="edit", draft=dict(bad["content"],answer="错误"))
        rejected = adopt_and_wait({**bad, "version":2}, "c")
        assert not rejected["result"]["passed"] and not rejected["question_id"]
        assert len(model.calls) == start + 4 and basket.load_draft().order_ids[-1] == adopted["question_id"]
        # A malformed analysis must not consume a linking call or poison a retry of this version.
        original_send = model.send
        def bad_analysis(phase, *args):
            result = original_send(phase, *args)
            return ('{"parts":[]}', result[1]) if phase == "analysis" else result

        model.send = bad_analysis
        incomplete = adopt_and_wait(tree[-3], "d")
        assert not incomplete["question_id"] and not incomplete["result"]
        model.send = original_send
        resumed = adopt_and_wait(tree[-3], "e")
        assert resumed["question_id"] and resumed["result"]["passed"]
        assert [s for s, _ in model.calls[start+4:]] == ["blind_verify", "analysis", "analysis", "links"]
        # Never publish a correct option as a distractor. Retry only the failed stages.
        def wrong_option(phase, *args):
            reply, usage = original_send(phase, *args)
            if phase == "analysis":
                payload = json.loads(reply)
                payload["training"]["distractors"][0]["label"] = "C"
                reply = json.dumps(payload)
            return reply, usage

        model.send = wrong_option
        before_option = len(model.calls)
        invalid = adopt_and_wait(tree[-4], "f")
        assert not invalid["question_id"] and not invalid["result"]
        assert "干扰项" in client.get(prefix+"board").json()["runs"][0]["items"][0]["error"]
        model.send = original_send
        multiple = adopt_and_wait(tree[-4], "1")
        assert multiple["question_id"] and multiple["content"]["answer"] == "CD"
        assert [d["label"] for d in multiple["result"]["training"]["distractors"]] == ["A", "B"]
        assert "training_context" in model.calls[before_option+1][1][1]["content"]
        assert "配方漏减常数" not in model.calls[before_option+1][1][1]["content"]
        assert [s for s, _ in model.calls[before_option:]] == ["blind_verify", "analysis", "analysis", "links"]
        # A figure is part of the frozen question, including across redraw, adoption and export.
        from question_bank.generation import figures
        from question_bank.exporters.paper_docx_exporter import export_question_paper_docx
        from zipfile import ZipFile
        import base64
        import hashlib
        geom = dict(version=1, kind="geometry", points=[dict(id=k,at=v) for k,v in
                    zip("ABC", [[0,0],[1,0],[1,1]])], items=[dict(type="angle",vertex="A",**{"from":"B","to":"C","right":True})])
        with pytest.raises(figures.FigureError, match="直角"):
            figures.render(original, "stem", geom)
        with pytest.raises(figures.FigureError, match="题干"):
            figures.render(original, "stem", {**geom, "items":[dict(type="segment",**{"from":"B","to":"C","label":"885"})]})
        start = len(model.calls)
        illustrated = run(**parent, phase="generate", params=dict(params, type_mix={"单选":1},
                          stem_figure="required",explanation_figure="required"))[-1]
        assert [p for p,_ in model.calls[start:]] == ["question","figure_stem","figure_explanation"]
        drawn = illustrated["content"]["figures"]
        assert drawn["explanation"]["reference"] == drawn["stem"]["sha"]
        assert "previous_spec" in model.calls[-1][1][1]["content"]
        card_id = illustrated["id"]
        edited = run(card=card_id,version=1,phase="figure",figure_target="explanation",instruction="标出顶点")[-1]
        assert edited["version"] == 2 and edited["node_id"] == illustrated["node_id"]
        old = client.get(prefix+"history/"+card_id).json()["versions"]
        assert len(old)==2 and old[1]["content"]["figures"] == drawn
        drawn = edited["content"]["figures"]
        images = {k: client.get(prefix+"figures/"+item["sha"]).content for k,item in drawn.items()}
        assert images["stem"] != images["explanation"] and all(b.startswith(b"\x89PNG") for b in images.values())
        start = len(model.calls)
        with_image = adopt_and_wait(edited, "8")
        assert with_image["question_id"] and with_image["result"]["passed"], client.get(prefix+"board").json()["runs"][0]
        verify_stage, verify_input = model.calls[start]
        assert verify_stage == "blind_verify"
        text, pic = verify_input[1]["content"]
        assert base64.b64decode(pic["image_url"]["url"].split(",")[1]) == images["stem"]
        assert not any(word in text["text"] for word in ("spec", "answer", "explanation", "figure_conditions"))
        qid = with_image["question_id"]
        assert board.source(qid, 0, 0) == card_id
        detail = client.get(f"/api/question-bank/questions/{qid}").json()
        assert detail["generation_training"]
        for group, role in (("question_blocks", "stem"), ("answer_blocks", "explanation")):
            urls = [url for block in detail["rich_content"][group] for url in block["asset_urls"]]
            assert len(urls) == 1 and client.get(urls[0]).content == images[role]
        # An explanation-only task must remain text-only for the independent solve.
        answer_only = run(**parent,phase="generate",params=dict(params,type_mix={"单选":1},
                          stem_figure="off",explanation_figure="required"))[-1]
        assert set(answer_only["content"]["figures"]) == {"explanation"}
        before_solve = len(model.calls)
        only = adopt_and_wait(answer_only, "7")
        assert only["question_id"] and only["result"]["passed"]
        assert model.calls[before_solve][0] == "blind_verify"
        assert isinstance(model.calls[before_solve][1][1]["content"], str)
        # Export from a reopened synthetic database using the installed data-root layout.
        export_db = service.data_root / "databases" / "question_bank.db"
        export_db.parent.mkdir(parents=True, exist_ok=True)
        from contextlib import closing
        with closing(sqlite3.connect(service.db_path)) as src, closing(sqlite3.connect(export_db)) as dst:
            src.backup(dst)
        for teacher in (False, True):
            doc = export_question_paper_docx(export_db, [qid], service.data_root / "test_exams",
                title=f"TEST-fig-{int(teacher)}", include_answer=teacher, ensure_previews=False)
            with ZipFile(doc) as z:
                hashes = {hashlib.sha256(z.read(key)).hexdigest() for key in z.namelist() if key.startswith("word/media/")}
            assert drawn["stem"]["sha"] in hashes
            assert (drawn["explanation"]["sha"] in hashes) == teacher
            single = export_question_paper_docx(export_db, [only["question_id"]], service.data_root / "test_exams",
                title=f"TEST-explanation-{int(teacher)}", include_answer=teacher, ensure_previews=False)
            with ZipFile(single) as z:
                media = [k for k in z.namelist() if k.startswith("word/media/")]
                assert len(media) == int(teacher)
                if teacher:
                    assert hashlib.sha256(z.read(media[0])).hexdigest() == only["content"]["figures"]["explanation"]["sha"]
        parent_preview = post("plans",card=card_id,version=2,phase="generate",params=dict(params,send_figure=True))
        assert base64.b64decode(parent_preview["image"].split(",")[1]) == images["stem"]
        # Missing mandatory drawings never reach grading. A failed drawing can be repaired on its own.
        def invalid_drawing(stage, msgs, attempt_id, cancelled):
            if stage == "figure_stem":
                model.calls.append((stage,msgs))
                return json.dumps({"spec":geom}), {}
            return original_send(stage, msgs, attempt_id, cancelled)
        model.send = invalid_drawing
        invalid = run(**parent,phase="generate",params=dict(params,type_mix={"单选":1},stem_figure="required"))[-1]
        assert "直角" in invalid["content"]["figureErrors"]["stem"] and not invalid["question_id"]
        count = len(model.calls)
        missing = dict(card=invalid["id"],version=1,model=routes.profile,basket=False,submit_token="9"*32)
        assert client.post(prefix+"adoptions",json=missing).status_code == 422
        assert len(model.calls)==count
        model.send = original_send
        redrawn = run(card=invalid["id"],version=1,phase="figure",figure_target="stem")[-1]
        assert redrawn["version"]==2 and not redrawn["content"]["figureErrors"]
        assert redrawn["content"]["figures"]["stem"]["target"] == "stem"
        assert len(model.calls)==count+1
        post("decisions",card=redrawn["id"],version=2,action="edit",
             draft=dict(redrawn["content"],stem="如图，在新题面中求 m 的值。"))
        assert "figures" not in client.get(prefix+"board").json()["cards"][-1]["content"]
        assert client.post(prefix+"adoptions",json=dict(missing,version=3)).status_code==422
        # New plans use one switch. Only the author decides if the solution needs an illustration.
        def choose_explanation(stage, msgs, attempt_id, cancelled):
            response, usage = original_send(stage, msgs, attempt_id, cancelled)
            if stage == "question":
                assert "needsExplanationFigure" in msgs[0]["content"]
                response = json.dumps(dict(json.loads(response), needsFigure=False, needsExplanationFigure=True),
                                      ensure_ascii=False)
            return response, usage
        model.send = choose_explanation
        count = len(model.calls)
        auto = run(**parent,phase="generate",params=dict(params,type_mix={"单选":1},figure_mode="auto"))[-1]
        assert set(auto["content"]["figures"]) == {"explanation"}
        assert [p for p,_ in model.calls[count:]] == ["question", "figure_explanation"]
        model.send = original_send
        disabled = post("plans", **parent, phase="generate", params=dict(params,type_mix={"单选":1},
                        figure_mode="off",figure_instruction="不再提交的要求"))
        assert disabled["limit"] == 1 and disabled["figure_plan"]["figure_instruction"] == ""
        assert disabled["figure_plan"]["stem_figure"] == disabled["figure_plan"]["explanation_figure"] == "off"
        # Simulate a provider disconnect after dispatch. Neither reopen nor receive can retry it.
        model.send = Mock(side_effect=TimeoutError)
        run(**parent, phase="generate", params=params, expected="unknown")
        unknown = client.get(prefix+"board").json()["runs"][0]
        assert unknown["calls"] == 1 and unknown["status"] == "unknown"
        assert post(f"runs/{unknown['id']}/receive") == {"received":0}
        model.send.assert_called_once()
    finally:
        manager.shutdown()


def test_teacher_type_edit_updates_all_current_point_copies_and_keeps_other_links(write_seed, monkeypatch):
    import json
    from tests.current_knowledge_support import install_current_knowledge
    from question_bank.current_knowledge import CurrentKnowledgeResolver
    from question_bank.question_types import is_type_key
    from question_bank.database.schema import connect
    from question_bank.services.question_write_service import sync_question_type_labels
    from question_bank.solution_evidence.knowledge_links import load_point_links
    service, qid, _ = write_seed
    release_id = install_current_knowledge(service.db_path, taxonomy_revision=11)
    resolver = CurrentKnowledgeResolver.from_active_database(service.db_path)
    types = [node.stable_key for node in resolver.nodes if is_type_key(node.stable_key)][:2]
    from question_bank.taxonomy.curriculum_catalog import curriculum_volume
    from question_bank.training_criteria import QuestionAnalysisInputLoader, solution_evidence_source_content_hash
    volume = curriculum_volume(volume_id='bnu24-math-g8-upper')
    with connect(service.db_path, data_root=service.data_root) as conn:
        conn.execute('UPDATE papers SET grade=?,semester=?,textbook_version=? WHERE id=1', (volume['grade'], volume['semester'], volume['textbook_version']))
        conn.execute("UPDATE questions SET answer_text='TEST-参考答案' WHERE id=?", (qid,))
    question = QuestionAnalysisInputLoader(db_path=service.db_path, data_root=service.data_root).load([qid])[0]
    source_hash = solution_evidence_source_content_hash(question)
    # A successful no-match survives reopening and unrelated standard releases.
    # It is reconsidered only when the question or offered type definitions change.
    from dataclasses import replace
    from types import SimpleNamespace
    from question_bank.services.repair_preview import with_type_contracts, _current_type_review, repair_preview
    from question_bank.taxonomy.governance import TaxonomyGovernance
    from question_bank.training_criteria.adapters import ExistingTagProjectionWriter, OpenAICombinedAnalysisGateway
    from question_bank.training_criteria import CombinedAnalysisRepository, CombinedQuestionAnalysisModule, QuestionAnalysisWorkItem
    governance = TaxonomyGovernance(state_path=service.data_root / 'taxonomy_state.json',
                                    knowledge_graph_db_path=service.db_path)
    scoped_question = replace(question, tagging_context=replace(question.tagging_context, curriculum_volume_id=volume['id']))
    typed_question = with_type_contracts([scoped_question], service.db_path, governance)[0]
    tag_writer = ExistingTagProjectionWriter(write_service=service, tagging_service=SimpleNamespace())
    no_match = {'primary_type_id': '', 'secondary_type_ids': [],
                'reason': 'TEST-当前候选不覆盖本题核心任务'}
    model_calls = []
    from backend.jobs.store import JobStore
    recovery_store = JobStore(service.data_root / 'TEST-recovery-jobs.db')
    source_job = recovery_store.create_job('question_bank_repair', {'question_ids': [qid]})
    root_operation = f'tagging-sync:{source_job.id}'
    volume_operation = f"{root_operation}:volume:{volume['id']}"

    def analyze_type_response(payload, operation_id, work_question=None):
        from question_bank.training_criteria.repository import AnalysisResponseArchive
        archive = AnalysisResponseArchive(service.data_root)
        def respond(**kwargs):
            assert kwargs['allow_retry'] is False
            response_format = kwargs['kwargs']['text']['format']
            item_shape = response_format['schema']['properties']['results']['items']
            assert set(item_shape['properties']) == {'question_id', 'question_type_labels'}
            model_calls.append(kwargs['request_id'])
            current = ({'results': [{'question_id': qid, 'question_type_labels': no_match}]}
                       if operation_id == volume_operation else payload)
            return SimpleNamespace(output_text=json.dumps(current),
                                   usage={'prompt_tokens': 7, 'completion_tokens': 3, 'total_tokens': 10})
        module = CombinedQuestionAnalysisModule(
            repository=CombinedAnalysisRepository(service.db_path),
            gateway=OpenAICombinedAnalysisGateway(
                protocol_adapter=SimpleNamespace(responses=respond), model_name='TEST-model',
                response_archive=archive, type_only_question_ids=[qid], max_auto_retries=3),
            tag_writer=tag_writer, repair_missing_only=True)
        if operation_id == volume_operation:
            import sqlite3
            finish = module.repository.record_request_finished
            def fail_after_return(**kwargs):
                import sys
                from question_bank.atomic_files import write_json_atomic
                from question_bank.training_criteria.analysis import AnalysisRecoveryError
                assert kwargs['status'] == 'succeeded', repr(sys.exception())
                request_id = kwargs['request_id']
                path = archive._path(operation_id + ':tag', request_id)
                single_file = json.loads(path.read_bytes())
                assert single_file['request_id'] == request_id
                assert archive.state(single_file) == 'outcome_unknown'  # Guard seen after a downgrade.
                record = archive.load(operation_id + ':tag', request_id)
                assert archive.state(record) == 'received'
                path.unlink()  # The input alone cannot prove that this paid request was never sent.
                assert archive.state(archive.load(operation_id + ':tag', request_id)) == 'outcome_unknown'
                with pytest.raises(AnalysisRecoveryError, match="不会自动重发"):
                    archive.prepare_request(operation_id=operation_id + ':tag', request_id=request_id,
                        projection=record['projection'], model_name=record['requested_model_name'],
                        request=record['request'], taxonomy_contracts=record['taxonomy_contracts'],
                        question_sources=record['question_sources'])
                # Reopen an actual legacy standalone receipt, including its older output format.
                record['request']['text']['format'] = {'name': 'question_bank_tag_projection_v4'}
                record['raw_response'] = json.dumps(payload)
                write_json_atomic(path, record)
                path.with_suffix('.input').unlink()
                raise sqlite3.OperationalError('database is locked')
            module.repository.record_request_finished = fail_after_return
            with pytest.raises(sqlite3.OperationalError, match='locked'):
                module.analyze_work_items(operation_id=operation_id, work_items=[QuestionAnalysisWorkItem(
                    question=typed_question, analyze_tag=True, analyze_solution_evidence=False,
                    tag_persistence='question_types')])
            assert len(model_calls) == 1
            assert module.gateway.max_auto_retries == 0
            saved = archive.records(operation_id + ':tag')
            assert len(saved) == 1 and json.loads(saved[0]['raw_response']) == payload
            assert saved[0]['state'] == 'received'
            module.repository.record_request_finished = finish
            restarted = CombinedQuestionAnalysisModule(repository=CombinedAnalysisRepository(service.db_path),
                gateway=None, tag_writer=tag_writer, repair_missing_only=True)
            restored = restarted.recover_saved_results(operation_id=operation_id + ':tag',
                questions=[typed_question], response_archive=archive)
            assert restored['model_calls'] == 0 and len(model_calls) == 1
            assert restored['remaining'] == []
            assert restored['request_count'] == 1
            assert restored['usage']['total_tokens'] == 10
            assert saved[0]['type_only_question_ids'] == [qid]
            # A second local recovery does not rewrite or request the completed item.
            again = restarted.recover_saved_results(operation_id=operation_id + ':tag',
                questions=[typed_question], response_archive=archive, type_only_question_ids=[qid])
            assert again['recovered_question_ids'] == [] and len(model_calls) == 1
            # Recovery is a separate job route and never builds a paid service.
            import backend.api.app
            from backend.api.routers.question_bank import recover_tagging_job
            from backend.api.schemas.question_bank import QuestionJobRetryRequest
            from backend.api.app import ApiError
            from backend.jobs.manager import JobContext
            from backend.jobs.default_handlers import _build_tagging_sync_handler
            assert module.repository.operation_ids(root_operation) == [operation_id + ':tag']
            route_manager = SimpleNamespace(store=recovery_store, submit=recovery_store.create_job)
            with pytest.raises(ApiError):
                recover_tagging_job(source_job.id, QuestionJobRetryRequest(), manager=route_manager)
            recovery_store.finish(source_job.id, 'failed')
            with pytest.raises(ApiError):
                recover_tagging_job(source_job.id, QuestionJobRetryRequest(question_ids=[qid + 100]), manager=route_manager)
            local_job = recover_tagging_job(source_job.id, QuestionJobRetryRequest(), manager=route_manager)
            assert recover_tagging_job(source_job.id, QuestionJobRetryRequest(), manager=route_manager).id == local_job.id
            handler = _build_tagging_sync_handler(question_bank_db_path=service.db_path,
                data_root=service.data_root, taxonomy_governance=governance,
                tagging_sync_runner=lambda **kw: pytest.fail('本地恢复不能进入付费分析入口'),
                ai_service_factory=lambda: pytest.fail('本地恢复不能构造模型服务'))
            local_result = handler(JobContext(local_job.id, 'tagging_sync', dict(local_job.payload), recovery_store))
            assert local_result['model_calls'] == 0 and len(model_calls) == 1
            assert local_result['failed_count'] == len(local_result['failures'])
            assert {row['question_id'] for row in local_result['failures']} == set(local_result['failed_question_ids'])
            return restored
        return module.analyze_work_items(operation_id=operation_id, work_items=[
            QuestionAnalysisWorkItem(question=work_question or typed_question, analyze_tag=True,
                analyze_solution_evidence=False, tag_persistence='question_types')])

    # Historical provider shape: array, result wrapper, nested labels and null blanks.
    outcome = analyze_type_response([{'question_id': qid, 'result': {'tag_analysis': {
        'question_type_labels': {**no_match, 'primary_type_id': None, 'proposed_type_name': None,
                                 'confidence': 0.91}}}}],
        volume_operation)
    assert outcome['items'][0]['tag_status'] == 'succeeded'
    assert len(model_calls) == 1
    with connect(service.db_path, data_root=service.data_root) as conn:
        saved = json.loads(conn.execute("SELECT tag_value FROM question_tags WHERE question_id=? AND tag_type='tag_status'", (qid,)).fetchone()[0])
        assert saved['reason'] == no_match['reason']
        assert saved['review_source'] == 'model_result'
        assert saved['operation_id'] == volume_operation + ':tag'
        saved['release_id'] = 'TEST-previous-release-with-same-types'
        conn.execute("UPDATE question_tags SET tag_value=? WHERE question_id=? AND tag_type='tag_status'", (json.dumps(saved), qid))
    evidence = {'parts': [{'part_id': 'part-1', 'evidence_points': [
        {'evidence_point_id': 'p1', 'target': '原判定点一'}, {'evidence_point_id': 'p2', 'target': '原判定点二'}]}]}
    first_batch_ids = [qid + 1, qid + 2]
    with connect(service.db_path, data_root=service.data_root) as conn:
        conn.executemany("INSERT INTO questions (id, paper_id, question_number, question_text, question_type, answer_text) "
                         "VALUES (?, 1, ?, ?, '选择题', 'B')",
                         [(member, str(member), f'TEST-选择题 {member} 计算1+1=（ ） A.3 B.2 C.5 D.6')
                          for member in first_batch_ids])
        conn.execute('UPDATE questions SET difficulty=? WHERE id=?', ('5', qid))
        conn.execute("INSERT INTO question_part_difficulty_features(question_id,part_id,features_json,"
                     "formula_difficulty,formula_version,source_content_hash) VALUES(?,'part-1','{}',5,'TEST',?)",
                     (qid, source_hash))
        conn.execute('INSERT INTO question_scope_summary(question_id,primary_section_id,direct_section_ids_json) VALUES(?,?,?)', (qid, types[0].rsplit('_t', 1)[0], '[]'))
        conn.execute("INSERT INTO question_solution_evidence_versions(evidence_version_id,question_id,source_content_hash,schema_version,content_hash,evidence_json,status,source_kind,source_reference,created_by,graph_release_id) VALUES(?,?,?,'question-solution-evidence-v2','cccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccc',?,'approved','combined_model','TEST-type-edit','test',?)",
            ('a' * 64, qid, source_hash, json.dumps(evidence), release_id))
        insert_own_links(conn, (
            ('a' * 64, qid, 'part-1', point, release_id, 'direct', 'sk_TEST', 'sk_TEST',
             'resolved', .75, 'link_job', '', None) for point in ('p1', 'p2')
        ))

    # A shared format defect in the combined batch holds the later type-only work.
    # The teacher can continue just that unsent work without replacing evidence.
    from copy import deepcopy
    from question_bank.training_criteria.repository import AnalysisResponseArchive
    from tests.test_api_config_editor import _exam_flow__a_item
    originals = {}
    paths = {}
    for index, member in enumerate(first_batch_ids):
        item = _exam_flow__a_item(member)
        item['question_type_labels'] = no_match
        item['reference_assessment_reason'] = 'TEST-' + '长' * 65_000
        points = item['solution_evidence']['parts'][0]['evidence_points']
        points.append(deepcopy(points[0]))
        points[index]['answerKind'] = points[index].pop('answer_kind')
        points[index]['justification'] = f'TEST-原题答案 {member}'
        originals[member] = item
        paths[member] = f'solution_evidence.parts[0].evidence_points[{index}]'

    paid_requests = []

    def combined_reply(**options):
        assert options['allow_retry'] is False
        prompt = json.loads(options['kwargs']['input'][-1]['content'][0]['text'])
        sent = prompt['questions']
        paid_requests.append([entry['question_id'] for entry in sent])
        if len(paid_requests) == 2:
            for entry in sent:
                member = entry['question_id']
                repair = entry['repair_context']
                assert repair['previous_result'] == originals[member]
                assert repair['allowed_changes'] == [paths[member] + '.answer_kind', paths[member] + '.answerKind']
        return SimpleNamespace(output_text=json.dumps({'results': list(originals.values())}, ensure_ascii=False),
                               usage={'prompt_tokens': 7, 'completion_tokens': 3, 'total_tokens': 10})

    archive = AnalysisResponseArchive(service.data_root)
    repository = CombinedAnalysisRepository(service.db_path)
    module = CombinedQuestionAnalysisModule(repository=repository, tag_writer=tag_writer,
        gateway=OpenAICombinedAnalysisGateway(protocol_adapter=SimpleNamespace(responses=combined_reply),
            model_name='TEST-model', response_archive=archive, deferred_links=True,
            type_only_question_ids=[qid], repair_budget=1))
    first_questions = with_type_contracts(QuestionAnalysisInputLoader(db_path=service.db_path,
        data_root=service.data_root).load(first_batch_ids, curriculum_volume_id=volume['id']), service.db_path, governance)
    stopped = module.analyze_work_items(operation_id='TEST-type-match-paused', work_items=[
        *[QuestionAnalysisWorkItem(question=member, analyze_tag=True, analyze_solution_evidence=True)
          for member in first_questions],
        QuestionAnalysisWorkItem(question=typed_question, analyze_tag=True, analyze_solution_evidence=False,
                                 tag_persistence='question_types'),
    ])
    assert paid_requests == [first_batch_ids, first_batch_ids]
    assert stopped['not_sent_question_ids'] == [qid]
    assert [(row['question_id'], row['tag_error_category']) for row in stopped['items']] == [
        *[(member, 'result_validation') for member in first_batch_ids], (qid, 'first_batch_rejected')]
    combined_operation = stopped['operation_ids']['both']
    assert [(row['state'], row['attempt']) for row in archive.records(combined_operation)] == [('received', 1)] * 2
    assert repository.operation_summary(combined_operation)['usage']['total_tokens'] == 20
    assert archive.records(stopped['operation_ids']['tag']) == []

    outcome = analyze_type_response({'results': [{'question_id': qid, 'question_type_labels': {
        **no_match, 'primary_type_id': types[1]}}]}, 'TEST-type-match')
    assert outcome['items'][0]['tag_status'] == 'succeeded'
    assert len(model_calls) == 2
    with connect(service.db_path, data_root=service.data_root) as conn:
        assert conn.execute("SELECT tag_value FROM question_tags WHERE question_id=? AND tag_type='knowledge_point' AND tag_value LIKE '%_t%'", (qid,)).fetchone()[0] == types[1]
        assert conn.execute("SELECT COUNT(*) FROM question_tags WHERE question_id=? AND tag_type='tag_status'", (qid,)).fetchone()[0] == 0
    revision = service.get_revision(qid)
    response = _write_client(service).put(f'/api/question-bank/questions/{qid}/question-types', json={
        'expected_revision': revision, 'primary_type_key': types[0], 'secondary_type_keys': [types[1]]})
    assert response.status_code == 200
    assert response.json()['revision'] != revision
    with connect(service.db_path, data_root=service.data_root) as conn:
        assert conn.execute("SELECT COUNT(*) FROM question_tags WHERE question_id=? AND tag_type='tag_status'", (qid,)).fetchone()[0] == 0
        links = load_point_links(service.db_path, ['a' * 64], release_id, connection=conn)['a' * 64]
        assert all({link.stable_key for link in point_links} == {'sk_TEST', types[0]} for point_links in links.values())
        assert all(next(link.weight for link in point_links if link.stable_key == 'sk_TEST') == pytest.approx(0.75 / 1.75) for point_links in links.values())
        assert json.loads(conn.execute('SELECT evidence_json FROM question_solution_evidence_versions').fetchone()[0]) == evidence
        assert conn.execute('SELECT COUNT(*) FROM question_solution_evidence_versions').fetchone()[0] == 1
        sync_question_type_labels(conn, qid, types[1], [], resolver, source='ai')
        assert conn.execute("SELECT tag_value FROM question_tags WHERE tag_type='knowledge_point' AND tag_value LIKE '%_t%' ").fetchone()[0] == types[0]
    conflict = _write_client(service).put(f'/api/question-bank/questions/{qid}/question-types', json={
        'expected_revision': revision, 'primary_type_key': types[1], 'secondary_type_keys': []})
    assert conflict.status_code == 409
    invalid = _write_client(service).put(f'/api/question-bank/questions/{qid}/question-types', json={
        'expected_revision': response.json()['revision'], 'primary_type_key': types[0], 'secondary_type_keys': [types[0]]})
    assert invalid.status_code == 422

    with connect(service.db_path, data_root=service.data_root) as conn:
        conn.execute("UPDATE question_solution_evidence_versions SET source_content_hash=? WHERE evidence_version_id=?", ('f' * 64, 'a' * 64))
        conn.execute("INSERT INTO question_solution_evidence_versions(evidence_version_id,question_id,source_content_hash,schema_version,content_hash,evidence_json,status,source_kind,source_reference,created_by,graph_release_id) SELECT ?,question_id,?,schema_version,content_hash,evidence_json,'proposed',source_kind,'TEST-current-proposed',created_by,graph_release_id FROM question_solution_evidence_versions WHERE evidence_version_id=?", ('d' * 64, source_hash, 'a' * 64))
        old = [tuple(row) for row in conn.execute('SELECT * FROM own_evidence_point_knowledge_links WHERE evidence_version_id=?', ('a' * 64,))]
        old_versions = [tuple(row) for row in conn.execute('SELECT * FROM question_solution_evidence_versions')]
    updated = _write_client(service).put(f'/api/question-bank/questions/{qid}/question-types', json={
        'expected_revision': service.get_revision(qid), 'primary_type_key': types[1], 'secondary_type_keys': []})
    assert updated.status_code == 200, updated.text
    new_links = load_point_links(service.db_path, ['d' * 64], release_id)['d' * 64]
    assert all({link.stable_key for link in rows} == {types[1]} for rows in new_links.values())
    with connect(service.db_path, data_root=service.data_root) as conn:
        assert [row[0] for row in conn.execute("SELECT tag_value FROM question_tags WHERE tag_type='knowledge_point' AND tag_value LIKE '%_t%' ORDER BY tag_value")] == [types[1]]
        assert [tuple(row) for row in conn.execute('SELECT * FROM own_evidence_point_knowledge_links WHERE evidence_version_id=?', ('a' * 64,))] == old
        assert [tuple(row) for row in conn.execute('SELECT * FROM question_solution_evidence_versions')] == old_versions

    with connect(service.db_path, data_root=service.data_root) as conn:
        protected_before = [tuple(row) for row in conn.execute("SELECT tag_type,tag_value,confidence,source,model_name FROM question_tags WHERE tag_type IN ('knowledge_point','secondary_type','prerequisite') ORDER BY tag_type,tag_value")]
        links_before = [tuple(row) for row in conn.execute('SELECT * FROM evidence_point_knowledge_links')]
    service.replace_tags(qid, expected_revision=service.get_revision(qid), tags=[
        ConfirmedQuestionTag('ability', '运算能力'), ConfirmedQuestionTag('knowledge_point', 'TEST-非法整题知识点')])
    with connect(service.db_path, data_root=service.data_root) as conn:
        assert [tuple(row) for row in conn.execute("SELECT tag_type,tag_value,confidence,source,model_name FROM question_tags WHERE tag_type IN ('knowledge_point','secondary_type','prerequisite') ORDER BY tag_type,tag_value")] == protected_before
        assert [tuple(row) for row in conn.execute('SELECT * FROM evidence_point_knowledge_links')] == links_before
        assert conn.execute('SELECT difficulty FROM questions WHERE id=?', (qid,)).fetchone()[0] == '5'
        assert tuple(conn.execute('SELECT formula_difficulty,is_active FROM question_part_difficulty_features '
                                  'WHERE question_id=?', (qid,)).fetchone()) == (5, 1)

    _check_partial_intake(service, governance, first_questions)


def _check_partial_intake(service, governance, questions):
    """Classification gaps do not invalidate the solution or erase a previously checked dimension."""
    import json
    from dataclasses import replace
    from types import SimpleNamespace
    from question_bank.current_knowledge import CurrentFineTermResolver
    from question_bank.database.schema import connect
    from question_bank.models.tag_schema import predicted_pattern_categories
    from question_bank.solution_evidence import SolutionEvidenceProjectionWriter, SolutionEvidenceRepository
    from question_bank.training_criteria import (
        CombinedAnalysisRepository, CombinedQuestionAnalysisModule, ExistingTagProjectionWriter,
        OpenAICombinedAnalysisGateway, QuestionAnalysisWorkItem, TrainingCriterionModule,
    )
    from question_bank.training_criteria.repository import AnalysisResponseArchive
    from tests.test_api_config_editor import _exam_flow__a_item

    db, root = service.db_path, service.data_root
    contracts = governance.prompt_contracts({q.question_id: q.tagging_context.to_dict() for q in questions})
    questions = [replace(q, taxonomy_contract=contracts[q.question_id]) for q in questions]
    first = questions[0].question_id
    with connect(db, data_root=root) as conn:
        conn.execute("INSERT INTO question_tags(question_id,tag_type,tag_value,confidence,source) "
                     "VALUES(?,'thought','TEST-保留',1.0,'ai')", (first,))
        from question_bank.services.predicted_error_patterns import record_predicted_patterns
        assert record_predicted_patterns(conn, first, [
            dict(category=predicted_pattern_categories()[0], pattern="保留原错法",
                 explanation="原有候选", trigger_kind="option", trigger_value="C"),
        ]) == 1
    sent = []

    def respond(**options):
        prompt = json.loads(options["kwargs"]["input"][-1]["content"][0]["text"])
        results = []
        for row in prompt["questions"]:
            qid = row["question_id"]
            sent.append(qid)
            item = _exam_flow__a_item(qid)
            item.pop("reference_assessment_reason")
            tags = item["tag_analysis"]
            tags.pop("thought_tags")
            tags["ability_tags"] = [contracts[qid]["candidates"]["ability"][0]["id"]]
            tags["predicted_error_patterns"] = [dict(category=predicted_pattern_categories()[0],
                pattern="TEST-选A", explanation="TEST-算错", trigger_kind="option", trigger_value="A")]
            if qid == first:
                item["solution_evidence"]["parts"][0].pop("features")
                tags["predicted_error_patterns"].extend([
                    {**tags["predicted_error_patterns"][0], "pattern": "", "trigger_value": "C"},
                    {**tags["predicted_error_patterns"][0], "pattern": "option", "trigger_value": "D"},
                ])
            results.append(item)
        return SimpleNamespace(output_text=json.dumps({"results": results}, ensure_ascii=False))

    module = CombinedQuestionAnalysisModule(
        repository=CombinedAnalysisRepository(db),
        gateway=OpenAICombinedAnalysisGateway(protocol_adapter=SimpleNamespace(responses=respond),
            model_name="TEST-partial", response_archive=AnalysisResponseArchive(root), deferred_links=True,
            repair_budget=1),
        tag_writer=ExistingTagProjectionWriter(write_service=service,
            tagging_service=SimpleNamespace(taxonomy_governance=governance), allow_classification_gaps=True),
        evidence_writer=SolutionEvidenceProjectionWriter(mapping_repository=CurrentFineTermResolver.from_active_database(db),
            evidence_repository=SolutionEvidenceRepository(db), taxonomy_governance=governance),
        criterion_module=TrainingCriterionModule(db))
    result = module.analyze_work_items(operation_id="TEST-partial", work_items=[
        QuestionAnalysisWorkItem(question=q, analyze_tag=True, analyze_solution_evidence=True) for q in questions])
    assert sorted(sent) == sorted(q.question_id for q in questions)
    assert all(item["criteria_status"] == item["tag_status"] == "succeeded" for item in result["items"])
    with connect(db, data_root=root) as conn:
        assert conn.execute("SELECT tag_value FROM question_tags WHERE question_id=? AND tag_type='thought'",
                            (first,)).fetchone()[0] == "TEST-保留"
        assert conn.execute("SELECT 1 FROM question_tags WHERE question_id=? AND tag_type='ability'", (first,)).fetchone()
        assert [tuple(row) for row in conn.execute(
            "SELECT trigger_value,pattern FROM question_error_patterns WHERE question_id=? ORDER BY trigger_value",
            (first,))] == [("A", "TEST-选A"), ("C", "保留原错法")]
        assert not conn.execute("SELECT difficulty FROM questions WHERE id=?", (first,)).fetchone()[0]
        assert conn.execute("SELECT difficulty FROM questions WHERE id=?", (questions[1].question_id,)).fetchone()[0]



def test_type_proposal_requires_teacher_publication_and_reuses_paid_return(write_seed, monkeypatch):
    from tests.current_knowledge_support import install_current_knowledge
    from question_bank.training_criteria import QuestionAnalysisInputLoader, solution_evidence_source_content_hash
    service, _, _ = write_seed
    install_current_knowledge(service.db_path, taxonomy_revision=11)
    from types import SimpleNamespace
    from question_bank.services.repair_preview import with_type_contracts, repair_preview
    from question_bank.taxonomy.governance import TaxonomyGovernance
    from question_bank.taxonomy.curriculum_catalog import curriculum_volume_contract
    import contextlib
    import json
    from types import SimpleNamespace
    from tests.current_knowledge_support import install_current_knowledge
    from backend.jobs.manager import JobContext
    from backend.jobs.pool_types import run_pool_type_job, run_pool_type_publish_job
    from question_bank.services.repair_preview import with_type_contracts, repair_preview
    from question_bank.database.schema import connect
    from question_bank.knowledge_graph_release.repository import load_active_release
    from question_bank.question_types import is_type_key, type_candidate_fingerprint
    from question_bank.services.pool_type_service import (
        PoolTypeInvalid, load_pool_question_rows, pool_model_payload, validate_pool_result)
    from question_bank.taxonomy.curriculum_catalog import curriculum_volume, curriculum_volume_contract
    from question_bank.taxonomy.governance import TaxonomyGovernance
    # 新题型储备：AI 整理一次请求、教师勾选发布、未发布的题留在储备。
    service, _, _ = write_seed
    release_id = load_active_release(service.db_path).release_id
    from question_bank.current_knowledge import CurrentKnowledgeResolver
    resolver = CurrentKnowledgeResolver.from_active_database(service.db_path)
    from question_bank.taxonomy.curriculum_catalog import curriculum_knowledge_node
    kp_node = next(n.stable_key for n in resolver.nodes
                   if not is_type_key(n.stable_key)
                   and (lambda d: d is not None and d['level'] == 3)(curriculum_knowledge_node(n.stable_key)))
    sk_node = next(n.stable_key for n in resolver.nodes if n.stable_key.startswith('sk_'))
    volume = curriculum_volume(volume_id='bnu24-math-g8-upper')
    _type_sections = {r['target_key'] for r in load_active_release(service.db_path).payload['relations']
                      if r['relation_type'] == 'parent' and is_type_key(str(r['source_key']))}
    _section_row = next(s for s in curriculum_volume_contract(volume['id'])['sections']
                        if s['knowledge_id'] in _type_sections)
    section_id = _section_row['knowledge_id']
    from question_bank.recommendation.target_matching import (
        target_index, singleton_type_sources, singleton_type_match)
    locations = target_index(resolver)
    kp_node = next(key for key, entry in locations.items()
                   if entry['kind'] == 'topic' and resolver.node(key)
                   and curriculum_knowledge_node(key)['volume_order'] == 5)
    later_section = locations[kp_node]['section']
    section_tag = str(_section_row['id'])
    with connect(service.db_path, data_root=service.data_root) as conn:
        conn.execute('UPDATE papers SET grade=?,semester=?,textbook_version=? WHERE id=1',
                     (volume['grade'], volume['semester'], volume['textbook_version']))
    governance = TaxonomyGovernance(knowledge_graph_db_path=service.db_path)

    def seed_pool_question(qid: int, number: str) -> None:
        evidence = {'parts': [{'part_id': 'part-1', 'evidence_points': [
            {'evidence_point_id': f'{number}p1', 'target': 'TEST-储备题判定点'}]}]}
        if qid == 10:
            # The same question asks for a process and an independent final answer.
            # Completing its classifications must not budget a skill request for the blank.
            evidence['parts'].append({'part_id': 'part-2', 'response_mode': 'short_answer_points',
                'evidence_points': [{'evidence_point_id': '10-result', 'target': 'TEST-填入一个解'}]})
        with connect(service.db_path, data_root=service.data_root) as conn:
            conn.execute("INSERT INTO questions (id, paper_id, question_number, question_text, answer_text, difficulty) "
                         "VALUES (?, 1, ?, ?, 'TEST-参考答案', 5)", (qid, number, f'TEST-储备题{number}'))
            for tag_type, value in (('ability', '运算能力'), ('curriculum_section', section_tag),
                                    ('knowledge_point', 'TEST-知识点')):
                conn.execute("INSERT INTO question_tags (question_id, tag_type, tag_value, confidence, source) "
                             "VALUES (?, ?, ?, 1.0, 'ai')", (qid, tag_type, value))
        loaded = QuestionAnalysisInputLoader(db_path=service.db_path, data_root=service.data_root).load(
            [qid], curriculum_volume_id=volume['id'])[0]
        version_id = f'{qid + 100:064x}'
        with connect(service.db_path, data_root=service.data_root) as conn:
            conn.execute("INSERT INTO question_solution_evidence_versions(evidence_version_id,question_id,"
                "source_content_hash,schema_version,content_hash,evidence_json,status,source_kind,source_reference,"
                "created_by,graph_release_id) VALUES(?,?,?,'question-solution-evidence-v2',?,?,'approved',"
                "'combined_model','TEST-pool','test',?)",
                (version_id, qid, solution_evidence_source_content_hash(loaded), version_id,
                 json.dumps(evidence), release_id))
            point_links = [('part-1', f'{number}p1', kp_node)]
            if qid == 10:
                point_links.append(('part-2', '10-result', kp_node))
            if qid != 20:
                point_links.append(('part-1', f'{number}p1', sk_node))
            insert_own_links(conn, (
                (version_id, qid, part_id, point_id, release_id, 'direct', key, key,
                 'resolved', 1.0, 'link_job', '', None) for part_id, point_id, key in point_links
            ))
        with connect(service.db_path, data_root=service.data_root) as conn:
            conn.execute("INSERT OR REPLACE INTO question_scope_summary "
                         "(question_id, primary_section_id, direct_section_ids_json) VALUES (?, ?, '[]')",
                         (qid, section_id))
        typed = with_type_contracts([loaded], service.db_path, governance, junior_ids={qid})[0]
        review = {'status': 'type_unclassified', 'review_source': 'model_result',
                  'operation_id': 'TEST-pool-seed',
                  'release_id': typed.taxonomy_snapshot.knowledge_graph_release_id,
                  'source_hash': typed.source_content_hash,
                  'type_candidate_fingerprint': type_candidate_fingerprint(typed.taxonomy_contract),
                  'reason': 'TEST-全初中无合适题型'}
        with connect(service.db_path, data_root=service.data_root) as conn:
            conn.execute("INSERT INTO question_tags(question_id,tag_type,tag_value,source,model_name) "
                         "VALUES(?,'tag_status',?,'taxonomy',NULL)",
                         (qid, json.dumps(review, ensure_ascii=False, sort_keys=True)))

    qids = [10, 11, 12, 13, 14, 15, 16, 17]
    for qid in qids:
        seed_pool_question(qid, str(qid))
    from question_bank.services.intake_classification import build_completion_work
    work, _ = build_completion_work(service.db_path, service.data_root, [10], governance)
    assert [(unit['field'], unit['point_id']) for item in work for unit in item['units']] == [('types', '')]
    read_service = QuestionBankReadService(service.db_path, data_root=service.data_root)
    preview = repair_preview(read_service, 'all')
    from question_bank.services.question_projection import projection_path
    with contextlib.closing(sqlite3.connect(projection_path(service.db_path, service.data_root))) as cache, cache:
        cache.execute('UPDATE repair_row_basis SET basis=json(basis) WHERE id=1')
    assert repair_preview(read_service, 'all') == preview
    assert not set(qids).intersection(item['id'] for item in preview['items'])
    assert all(row['workflow'] == 'complete' for row in repair_preview(
        read_service, 'all', qids)['completion_by_question'].values())
    preview = repair_preview(read_service, 'all', qids, response_mode='reserve')
    pool_items = {item['id']: item for item in preview['items'] if item['id'] in qids}
    assert sorted(pool_items) == qids
    for item in pool_items.values():
        assert item['missing'] == ['types'] and 'types' in item['no_match'] and item['blocked_reason']

    rows = load_pool_question_rows(service.db_path, service.data_root, qids)
    payload = pool_model_payload(load_active_release(service.db_path), rows)
    existing_name = next(node['display_name'].rsplit('题型·', 1)[-1]
                         for node in load_active_release(service.db_path).payload['core_nodes']
                         if is_type_key(str(node.get('stable_key') or '')))
    base_type = {'type_id': 'new_pool_a', 'name': 'TEST-新题型甲', 'definition': 'd',
                 'include_scope': 'i', 'exclude_scope': 'e', 'section_id': section_id,
                 'anchors': ['q10', 'q11']}
    base_assign = [{'question_ref': f'q{q}', 'primary_type_id': 'new_pool_a'} for q in (10, 11, 12)]
    with pytest.raises(PoolTypeInvalid):
        validate_pool_result({'types': [base_type], 'assignments': base_assign[:2]}, payload)
    with pytest.raises(PoolTypeInvalid):
        validate_pool_result({'types': [{**base_type, 'section_id': 'bad'}], 'assignments': base_assign}, payload)
    with pytest.raises(PoolTypeInvalid):
        validate_pool_result({'types': [{**base_type, 'name': existing_name}], 'assignments': base_assign}, payload)
    with pytest.raises(PoolTypeInvalid):
        validate_pool_result({'types': [{**base_type, 'anchors': ['q17']}], 'assignments': base_assign}, payload)

    response = {'types': [base_type,
                          {'type_id': 'new_pool_b', 'name': 'TEST-新题型乙', 'definition': 'd',
                           'include_scope': 'i', 'exclude_scope': 'e', 'section_id': section_id,
                           'anchors': ['q14']}],
                'assignments': [{'question_ref': f'q{q}', 'primary_type_id': 'new_pool_a'}
                                for q in (10, 11, 12, 13)]
                            + [{'question_ref': f'q{q}', 'primary_type_id': 'new_pool_b'}
                               for q in (14, 15, 16)]}
    calls = []
    gateway = SimpleNamespace(organize_pool_types=lambda request: (calls.append(request), response)[1])
    store = SimpleNamespace(update_progress=lambda *a, **k: None,
                            is_cancel_requested=lambda job_id: False)
    job_ctx = JobContext(job_id=910, job_type='question_type_pool', store=store,
                         payload={'curriculum_volume_id': volume['id'], 'question_ids': qids,
                                  'input_fingerprint': 'f' * 64, 'client_request_token': 'a' * 32})
    result = run_pool_type_job(context=job_ctx, question_bank_db_path=service.db_path,
                               data_root=service.data_root, ai_service_factory=lambda: gateway)
    assert result['outcome'] == 'ready_for_review' and len(calls) == 1 and result['model_calls'] == 1
    assert result['unassigned_question_ids'] == [17]
    assert {t['type_id'] for t in result['proposal']['types']} == {'new_pool_a', 'new_pool_b'}
    rerun = run_pool_type_job(context=job_ctx, question_bank_db_path=service.db_path,
                              data_root=service.data_root,
                              ai_service_factory=lambda: pytest.fail('不应再调用'))
    assert rerun['outcome'] == 'ready_for_review' and len(calls) == 1

    with connect(service.db_path, data_root=service.data_root) as conn:
        conn.execute("UPDATE questions SET question_text='TEST-改动后的题干' WHERE id IN (13, 14)")
    pub_ctx = JobContext(job_id=911, job_type='question_type_pool_publish', store=store,
                         payload={'source_job_id': 910, 'type_ids': ['new_pool_a', 'new_pool_b'],
                                  'curriculum_volume_id': volume['id']})
    summary = run_pool_type_publish_job(context=pub_ctx, question_bank_db_path=service.db_path,
                                        data_root=service.data_root,
                                        publication_guard=contextlib.nullcontext)
    assert summary['outcome'] == 'published'
    assert [t['type_id'] for t in summary['published_types']] == ['new_pool_a']
    assert sorted(summary['excluded'], key=lambda row: row['id']) == [
        {'id': 13, 'reason': '题目或判定资料已变化'}, {'id': 14, 'reason': '题目或判定资料已变化'}]
    assert summary['dropped_types'] == [{'type_id': 'new_pool_b', 'name': 'TEST-新题型乙',
                                         'reason': '可归类题目不足 3 道'}]
    assert summary['assigned_count'] == 3
    assert sorted(summary['remaining_pool_ids']) == [13, 14, 15, 16, 17]
    new_key = summary['published_types'][0]['stable_key']
    active = load_active_release(service.db_path)
    node = next(n for n in active.payload['core_nodes'] if n['stable_key'] == new_key)
    assert node['status'] == 'active'
    parent = next(r for r in active.payload['relations']
                  if r['source_key'] == new_key and r['relation_type'] == 'parent')
    assert parent['target_key'] == section_id
    with connect(service.db_path, data_root=service.data_root) as conn:
        for qid in (10, 11, 12):
            assert conn.execute("SELECT 1 FROM question_tags WHERE question_id=? AND tag_type='knowledge_point' "
                                "AND tag_value=? AND source='taxonomy'", (qid, new_key)).fetchone()
    after = repair_preview(read_service, 'all', qids, response_mode='reserve')
    by_id = {item['id']: item for item in after['items']}
    for qid in (15, 16, 17):
        assert 'types' in by_id[qid]['no_match'] and by_id[qid]['blocked_reason'], (qid, by_id[qid])
    for qid in (13, 14):
        assert by_id[qid]['blocked_kind'] != 'type_pool'
    again = run_pool_type_publish_job(context=pub_ctx, question_bank_db_path=service.db_path,
                                      data_root=service.data_root,
                                      publication_guard=contextlib.nullcontext)
    assert again == summary

    # The mounted classification flow also reopens a paid task without starting another request.
    from fastapi import Response
    from backend.api.app import ApiError
    from backend.api.routers.question_bank import find_submitted_question_bank_job, organize_classification_reserve
    from backend.api.schemas.question_bank import ClassificationOrganizeRequest
    from backend.jobs.classifications import classification_state_path
    from backend.jobs.manager import JobManager
    from backend.jobs.store import JobStore
    from question_bank.atomic_files import write_json_atomic

    job_store = JobStore(service.db_path.parent / "classification-jobs.db")
    manager = JobManager(job_store, cleanup_interrupted=False)
    original = {"field": "types", "item_keys": ["old"], "question_ids": [10, 11, 12],
                "client_request_token": "1" * 32, "input_fingerprint": "a" * 64}
    job, created = job_store.register_classification_request(original, create=True)
    assert created
    try:
        handoff = ClassificationOrganizeRequest(
            field="types", item_keys=["new"], client_request_token="2" * 32, input_fingerprint="b" * 64,
        )
        returned = organize_classification_reserve(handoff, service, None, manager)
        assert returned.id == job.id
        assert returned.payload["question_ids"] == [10, 11, 12]
        assert returned.payload["classification_request_refs"][handoff.client_request_token] == {
            "disposition": "existing_field", "input_fingerprint": "b" * 64, "item_keys": ["new"],
        }
        assert job_store.mark_running(job.id)
        job_store.finish(job.id, "failed", error="interrupted after response")
        held_result = {"outcome": "ready_for_review", "field": "types", "groups": [], "model_calls": 1}
        write_json_atomic(classification_state_path(service.data_root, job.id),
                          {"status": "ready_for_review", "result": held_result})
        equal = ClassificationOrganizeRequest(
            field="types", item_keys=["old"], client_request_token="3" * 32, input_fingerprint="a" * 64,
            recover_only=True,
        )
        with pytest.raises(ApiError) as failure:
            organize_classification_reserve(equal, service, None, manager)
        assert failure.value.status_code == 404
        response = Response()
        found = find_submitted_question_bank_job("classification_organize", handoff.client_request_token, response, manager)
        assert found.status == "failed" and found.result == {}
        assert response.headers["cache-control"] == "no-store"
        with pytest.raises(ApiError) as miss:
            find_submitted_question_bank_job("classification_organize", equal.client_request_token, Response(), manager)
        assert miss.value.status_code == 404

        newer, created = job_store.register_classification_request(
            {**original, "item_keys": ["newer"], "client_request_token": "4" * 32, "input_fingerprint": "d" * 64},
            create=True,
        )
        assert created and job_store.mark_running(newer.id)
        job_store.finish(newer.id, "succeeded", result={"outcome": "no_suggestions"})
        reused = organize_classification_reserve(equal.model_copy(update={"recover_only": False}), service, None, manager)
        assert reused.id == job.id and reused.result == held_result
        found = find_submitted_question_bank_job("classification_organize", equal.client_request_token, Response(), manager)
        assert found.payload["classification_request_refs"][equal.client_request_token]["disposition"] == "same_input"
        with pytest.raises(ApiError) as conflict:
            organize_classification_reserve(handoff.model_copy(update={"item_keys": ["other"]}), service, None, manager)
        assert conflict.value.status_code == 409
        restored = organize_classification_reserve(equal, service, None, manager)
        assert restored.id == job.id and restored.payload["client_request_token"] == original["client_request_token"]
        new_scope = handoff.model_copy(update={
            "item_keys": ["remaining"], "client_request_token": "5" * 32, "input_fingerprint": "e" * 64,
        })
        found = organize_classification_reserve(new_scope, service, None, manager)
        assert found.id == job.id and found.payload["question_ids"] == original["question_ids"]
        assert found.payload["classification_request_refs"][new_scope.client_request_token]["disposition"] == "existing_field"
        assert job_store.list_jobs(job_types=("classification_organize",))[1] == 2
    finally:
        manager.shutdown()

    # An interrupted review of saved classification suggestions reopens by its original operation.
    from backend.api.dependencies import (
        get_job_manager, get_question_bank_read_service, get_skill_candidate_service,
        get_taxonomy_review_service, get_taxonomy_suggestion_service,
    )
    from question_bank.services import taxonomy_review_service as review_module
    from question_bank.services.skill_candidates import SkillCandidateService
    from question_bank.services.taxonomy_review_service import TaxonomyReviewService
    from question_bank.services.taxonomy_review_suggestions import TaxonomySuggestionService
    from question_bank.services.question_revision import question_revisions

    governance = TaxonomyGovernance(
        state_path=service.db_path.parent / "TEST-taxonomy-review.json",
        knowledge_graph_db_path=service.db_path,
    )
    review = TaxonomyReviewService(
        review_state_path=service.db_path.parent / "TEST-review-receipts.json",
        governance=governance, write_service=service,
    )
    reader = QuestionBankReadService(service.db_path, data_root=service.data_root)
    skills = SkillCandidateService(
        state_path=service.db_path.parent / "TEST-skills.json", db_path=service.db_path, read_service=reader,
    )
    write_json_atomic(skills.state_path, {
        "schema_version": 1, "revision": 0, "runs": {}, "requests": {}, "dismissed": {}, "approved_skills": {},
        "suggestions": {"processed": {"curriculum_volume_id": volume["id"], "status": "rejected"}},
    })
    suggestions = TaxonomySuggestionService(
        state_path=service.db_path.parent / "TEST-suggestions.json", governance=governance,
        question_loader=reader.get_questions,
    )
    target = next(term for term in governance.catalog()["dimensions"]["ability"] if term["name"] == "运算能力")
    names = ["TEST-定位代数变形切入处", "TEST-计算过程中比较中间量"]
    proposal_by_question = {}
    for qid, name in zip((11, 1), names, strict=True):
        drafted = governance.constrain(
            {"proposed_tags": [{"dimension": "ability", "name": name}]},
            {"persist_proposals": True, "question_ref": str(qid)},
        )
        proposal_id = drafted["proposals"][0]["id"]
        proposal_by_question[qid] = proposal_id
        governance.allocate_observation_sequences(generation_id=f"TEST-{qid}", question_ids=[str(qid)])
        governance.record_successful_observation(
            question_id=str(qid), generation_id=f"TEST-{qid}", proposal_ids=[proposal_id],
            taxonomy_revision=drafted["taxonomy_revision"], graph_release_id=active.release_id,
        )
    snapshot = governance.observation_snapshot()
    with connect(service.db_path, update_read_models=False) as conn:
        approved_revisions = question_revisions(conn, [1, 11])
    original_run_id = "a" * 32
    run = {"run_id": original_run_id, **snapshot, "items": [
        {"status": "suggested", "proposal_id": proposal_id, "question_refs": [qid], "suggestion": {}}
        for qid, proposal_id in proposal_by_question.items()
    ]}
    monkeypatch.setattr(suggestions, "get_run", lambda run_id: run)
    manager = JobManager(job_store, cleanup_interrupted=False)
    client = _write_client(service)
    client.app.dependency_overrides.update({
        get_job_manager: lambda: manager,
        get_question_bank_read_service: lambda: reader,
        get_skill_candidate_service: lambda: skills,
        get_taxonomy_review_service: lambda: TaxonomyReviewService(
            review_state_path=review.review_state_path, governance=governance, write_service=service,
        ),
        get_taxonomy_suggestion_service: lambda: suggestions,
    })
    taxonomy_path = "/api/question-bank/taxonomy"
    overview_path = "/api/question-bank/classification-reserve"
    operation_path = f"{taxonomy_path}/review-operations"
    original_token = "b" * 32
    body = {
        "base_revision": snapshot["taxonomy_revision"], "request_token": original_token,
        "accepted_manual_decisions": [
            {"proposal_id": proposal_id, "decision": "merge", "target_term_ids": [target["id"]]}
            for proposal_id in proposal_by_question.values()
        ],
    }

    def fail_receipt_write(status, *, after_question=False):
        def write(path, value):
            operation = next(reversed(value["receipts"].values()))["result"]
            if operation["status"] == status and (
                not after_question or operation["outbox"][0]["status"] == "applied"
            ):
                raise OSError("TEST-receipt write interrupted")
            write_json_atomic(path, value)
        return write

    try:
        with monkeypatch.context() as failure:
            failure.setattr(review_module, "_write_json_atomic", fail_receipt_write("applying"))
            failed = client.post(f"{taxonomy_path}/suggestions/{original_run_id}/apply", json=body)
        assert failed.status_code == 503, failed.text
        committed_revision = snapshot["taxonomy_revision"] + 1
        assert governance.snapshot()["revision"] == committed_revision
        for name in names:
            assert governance.resolve_teacher_term("ability", name)["id"] == target["id"]
        assert _load_tags(service.db_path, 1)[0]["tag_value"] == "旧标签"
        disk_before_read = review.review_state_path.read_bytes()
        overview = client.get(overview_path)
        assert overview.status_code == 200, overview.text
        assert overview.json()["legacy_skill_reviews"] == [{"volume_id": volume["id"], "proposal_count": 0}]
        [original_receipt] = overview.json()["taxonomy_review_operations"]
        operation_id = original_receipt["operation_id"]
        operation_url = f"{operation_path}/{operation_id}"
        assert original_receipt == {
            "operation_id": operation_id, "taxonomy_revision": committed_revision,
            "status": "applying", "applied_question_count": 0, "remaining_question_count": 2,
            "undo_status": "available",
        }
        assert client.get(operation_url).json()["status"] == "applying"
        assert review.review_state_path.read_bytes() == disk_before_read

        # Older prepared receipts only have the original suggestion run.
        saved = json.loads(disk_before_read)
        result = saved["receipts"][original_token]["result"]
        for field in ("question_refs", "question_revisions", "require_saved_question_revision"):
            result.pop(field)
        write_json_atomic(review.review_state_path, saved)
        missing_scope = client.post(f"{operation_url}/continue")
        assert missing_scope.status_code == 409
        assert missing_scope.json()["error"]["code"] == "taxonomy_review_scope_unavailable"
        assert client.get(operation_url).json()["status"] == "applying"
        saved_run = {**run, "question_revisions": {str(qid): rev for qid, rev in approved_revisions.items()}}
        write_json_atomic(suggestions.state_path, {"schema_version": 1, "requests": {}, "runs": {original_run_id: saved_run}})
        governance.allocate_observation_sequences(generation_id="TEST-after-review", question_ids=["12"])
        governance.record_successful_observation(
            question_id="12", generation_id="TEST-after-review",
            proposal_ids=[proposal_by_question[1]], taxonomy_revision=committed_revision,
            graph_release_id=active.release_id,
        )
        later_question_revision = service.get_revision(12)

        # SQLite commits the first question, then the application receipt write is interrupted.
        with monkeypatch.context() as failure:
            failure.setattr(review_module, "_write_json_atomic", fail_receipt_write("applying", after_question=True))
            failed = client.post(f"{operation_url}/continue")
        assert failed.status_code == 503, failed.text
        revision_after_first_write = service.get_revision(1)
        assert any(row["model_name"] == operation_id for row in _load_tags(service.db_path, 1))

        with sqlite3.connect(service.db_path) as conn:
            conn.execute("CREATE TRIGGER test_pause_second_review BEFORE INSERT ON taxonomy_review_applications "
                         "WHEN NEW.question_id = 11 BEGIN SELECT RAISE(ABORT, 'TEST temporary write error'); END")
        partial = client.post(f"{operation_url}/continue")
        assert partial.status_code == 200, partial.text
        assert partial.json()["status"] == "partial"
        assert partial.json()["application"]["applied_question_ids"] == [1]
        assert [row["question_id"] for row in partial.json()["application"]["failures"]] == [11]
        assert service.get_revision(1) == revision_after_first_write
        assert client.post(f"{taxonomy_path}/review-applications/retry", json={
            "application_token": original_token, "request_token": "c" * 32, "question_ids": [11],
        }).status_code == 404
        with sqlite3.connect(service.db_path) as conn:
            conn.execute("DROP TRIGGER test_pause_second_review")
        continued = client.post(f"{operation_url}/continue")
        assert continued.status_code == 200, continued.text
        assert continued.json()["operation_id"] == operation_id
        assert continued.json()["application"] == {
            "status": "applied", "applied_question_ids": [1, 11], "failures": [],
        }
        assert service.get_revision(12) == later_question_revision
        assert client.post(f"{operation_url}/continue").json() == continued.json()
        assert client.get(overview_path).json()["taxonomy_review_operations"][0]["status"] == "applied"
        with connect(service.db_path, update_read_models=False) as conn:
            applied_rows = conn.execute(
                "SELECT question_id, preexisting, undo_status FROM taxonomy_review_applications "
                "WHERE operation_id = ? ORDER BY question_id", (operation_id,),
            ).fetchall()
            after_apply = question_revisions(conn, [1, 11])
        assert [tuple(row) for row in applied_rows] == [(1, 0, "available"), (11, 1, "available")]
        assert after_apply[1] == revision_after_first_write

        undo = {"expected_revision": committed_revision, "request_token": "d" * 32}
        with sqlite3.connect(service.db_path) as conn:
            conn.execute("CREATE TRIGGER test_pause_review_undo BEFORE DELETE ON question_tags "
                         "WHEN OLD.source='taxonomy_review' BEGIN SELECT RAISE(ABORT, 'TEST undo interrupted'); END")
        failed_undo = client.post(f"{operation_url}/undo", json=undo)
        assert failed_undo.status_code == 503, failed_undo.text
        assert governance.snapshot()["revision"] == committed_revision + 1
        assert client.get(operation_url).json()["status"] == "undoing"
        assert client.post(f"{operation_url}/continue").status_code == 409
        assert any(row["model_name"] == operation_id for row in _load_tags(service.db_path, 1))
        with sqlite3.connect(service.db_path) as conn:
            conn.execute("DROP TRIGGER test_pause_review_undo")
        undone = client.post(f"{operation_url}/undo", json={**undo, "request_token": "e" * 32})
        assert undone.status_code == 200, undone.text
        assert undone.json()["status"] == "undone"
        assert undone.json()["undo_taxonomy_revision"] == committed_revision + 1
        assert client.post(f"{operation_url}/continue").json() == undone.json()
        assert all(row["model_name"] != operation_id for row in _load_tags(service.db_path, 1))
        assert any(row["tag_value"] == target["name"] and row["source"] == "ai"
                   for row in _load_tags(service.db_path, 11))
        assert client.get(overview_path).json()["taxonomy_review_operations"] == []

        # Reopen the same proposal decisions and interrupt before vocabulary undo.
        run.update(governance.observation_snapshot())
        second = client.post(f"{taxonomy_path}/suggestions/{original_run_id}/apply", json={
            **body, "base_revision": run["taxonomy_revision"], "request_token": "f" * 32,
        })
        assert second.status_code == 200, second.text
        second_receipt = second.json()
        second_url = f"{operation_path}/{second_receipt['operation_id']}"
        undo_second = {"expected_revision": second_receipt["taxonomy_revision"], "request_token": "1" * 32}

        def interrupt_before_governance(**_):
            raise OSError("TEST-stop before vocabulary undo")

        with monkeypatch.context() as failure:
            failure.setattr(governance, "undo_review_batch", interrupt_before_governance)
            assert client.post(f"{second_url}/undo", json=undo_second).status_code == 503
        assert client.get(second_url).json()["status"] == "undoing"
        newer_taxonomy = governance.constrain(
            {"ability_tags": ["TEST-核对中间表达式"]},
            {"persist_proposals": True, "question_ref": "1"},
        )
        tags_before_conflict = [tuple(row) for row in _load_tags(service.db_path, 1)]
        assert client.post(f"{second_url}/undo", json={**undo_second, "request_token": "2" * 32}).status_code == 409
        assert client.get(second_url).json()["status"] == "applied"
        assert governance.snapshot()["revision"] == newer_taxonomy["taxonomy_revision"]
        assert [tuple(row) for row in _load_tags(service.db_path, 1)] == tags_before_conflict
    finally:
        client.close()
        manager.shutdown()

    # Independent requests frozen before either write must converge on one standard type.
    from question_bank.services.intake_classification import apply_completion, complete_candidates
    from question_bank.taxonomy.governance import governance_for_database
    from backend.jobs.knowledge_link_job import _completion_request
    db, root = service.db_path, service.data_root
    work, catalogs = build_completion_work(db, root, [15, 16, 17], governance_for_database(db))
    request = _completion_request(work, catalogs)
    assert section_id in request['textbook_sections'] and 'skills' not in request['candidate_catalogs']
    assert len(work) == 3
    proposal = dict(name='用辅助线判断角的关系', section_id=later_section,
                    definition='通过构造辅助线判断角之间的关系', include_scope='需要新构造辅助线',
                    exclude_scope='只用已有角直接计算')
    keys = []
    for index, item in enumerate(work[:2]):
        if index:
            proposal['name'] = '利用辅助线判断角的关系'
        result = apply_completion(db, root, item, [dict(field='types', point_id='', term_ids=[],
            role='direct', reason='目录中没有要求构造辅助线的此类任务', new_type=proposal)], catalogs, job_id=801+index)
        assert result[0]['state'] == 'matched', result
        with connect(db, data_root=root) as conn:
            keys.append(conn.execute("SELECT tag_value FROM question_tags WHERE question_id=? "
                "AND tag_type='knowledge_point' AND tag_value LIKE '%_t__'", (item['question_id'],)).fetchone()[0])
        if not index:
            current = CurrentKnowledgeResolver.from_active_database(db)
            source = singleton_type_sources(db, current, keys)[keys[0]]
            assert source[0] == item['question_id'] and source[1] == later_section
            facet = {'section_keys': [later_section], 'direct_keys': [kp_node], 'part_id': 'part-1'}
            candidate = {'question_id': 16, 'target_facets': [facet]}
            assert singleton_type_match(source, candidate)['matched_topic_keys'] == [kp_node]
            assert singleton_type_match(source, dict(candidate, question_id=source[0])) is None
            assert not singleton_type_match(source, dict(candidate, target_facets=[
                dict(facet, direct_keys=[]), dict(facet, section_keys=[section_id])]))
    assert keys[0] == keys[1] and keys[0] not in {row['id'] for row in catalogs['types']}
    latest = governance_for_database(db)
    assert not singleton_type_sources(db, CurrentKnowledgeResolver.from_active_database(db), keys)
    ninth = latest.prompt_contract({'curriculum_volume_id': 'bnu24-math-g9-lower'})
    first_round = {term['id']: term for term in ninth['candidates']['knowledge']}
    assert keys[0] in first_round and 'direct' in first_round[kp_node]['allowed_roles']
    from question_bank.training_criteria.adapters import _prompt_candidate_contract
    assert proposal['name'] in json.dumps(_prompt_candidate_contract(ninth, include_knowledge=False), ensure_ascii=False)
    assert any(term['id'].startswith(section_id + '_t') for term in first_round.values())
    # A provisional in-volume label cannot suppress the six-book check when
    # the solution uses a later volume. Keep a higher floor than the matched type.
    from question_bank.services.question_progress import save_progress_floor_tag
    with connect(db, data_root=root) as conn:
        conn.execute("INSERT INTO question_tags(question_id,tag_type,tag_value,source,model_name) "
                     "VALUES(17,'knowledge_point',?,'taxonomy','')", (new_key,))
        conn.execute("INSERT INTO question_tags(question_id,tag_type,tag_value,source,model_name) "
                     "VALUES(17,'secondary_type',?,'taxonomy','')", (keys[0],))
        save_progress_floor_tag(conn, 17, 'ai', {'required_min_volume_id': 'bnu24-math-g9-lower',
            'concepts': ['辅助线'], 'reason': 'TEST-另有后册操作'})
    work, catalogs = build_completion_work(db, root, [17], latest)
    assert len(work) == 1
    node = next(n for n in load_active_release(db).payload['core_nodes'] if n['stable_key'] == keys[0])
    assert proposal['name'] in node['aliases']
    later = next(r for r in catalogs['types'] if r['id'] == keys[0])
    point = next(unit for unit in work[0]['units'] if unit['field'] == 'knowledge')
    assert work[0]['previous_type'] == new_key and work[0]['beyond_volume_solution']
    result = apply_completion(db, root, work[0], [
        dict(field='types', point_id='', term_ids=[later['id']], role='direct',
             reason='已有后册题型', new_type=None),
        dict(field='knowledge', point_id=point['point_id'], term_ids=[kp_node],
             role='direct', reason='实际考查后册细项', new_type=None)], catalogs, job_id=803)
    assert [item['state'] for item in result] == ['matched', 'matched']
    assert not build_completion_work(db, root, [17], latest)[0]
    with connect(db, data_root=root) as conn:
        floor = conn.execute("SELECT tag_value FROM question_tags WHERE question_id=17 "
                             "AND tag_type='teaching_progress_floor'").fetchone()
        assert json.loads(floor[0])['required_min_volume_id'] == 'bnu24-math-g9-lower'
        assert not conn.execute("SELECT 1 FROM question_tags WHERE question_id=17 AND tag_type='secondary_type' "
                                "AND tag_value=?", (later['id'],)).fetchone()
        from question_bank.services.question_progress import _effective_floor
        lower = json.dumps({'required_min_volume_id': 'bnu24-math-g8-lower', 'concepts': ['辅助线'], 'reason': '合成题型'})
        assert _effective_floor({'ai': lower}, [], '', '用圆周角定理', 3)['effective_min_volume_order'] == 6
        assert _effective_floor({'ai': lower, 'manual': 'bnu24-math-g8-upper'}, [], '', '圆周角', 3)['effective_min_volume_order'] == 3
        assert conn.execute("SELECT 1 FROM question_tags WHERE question_id=17 AND tag_value=?",
                            (later['id'],)).fetchone()
        assert conn.execute("SELECT 1 FROM effective_evidence_point_knowledge_links "
                            "WHERE question_id=17 AND stable_key=? AND role='direct' AND weight>0",
                            (kp_node,)).fetchone()

    # Freeze two requests before either worker can publish, then let SQLite
    # serialize the writers. A concurrent manual edit must win over the reply.
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    release_id = load_active_release(db).release_id
    governance = governance_for_database(db)
    for qid in (18, 19, 20):
        seed_pool_question(qid, str(qid))
    batch, frozen = build_completion_work(db, root, [18, 19, 20], governance)
    assert len(batch) == 3
    by_question = {item['question_id']: item for item in batch}
    answer = [dict(field='types', point_id='', role='direct', term_ids=[],
                   reason='现有题型均不要求比较两种构造方法',
                   new_type={**proposal, 'name': '比较两种辅助线构造方法'})]
    barrier = Barrier(2)

    from question_bank.services.classification_publish import _type_spelling
    assert len({_type_spelling(x) for x in ('求x²的值', '求x₂的值', '求x2的值')}) == 3
    for bad in (None, {**proposal, 'exclude_scope': ''}, {**proposal, 'name': '第12题小明的解法'}):
        rows = apply_completion(db, root, by_question[20], [{**answer[0], 'new_type': bad}], frozen, job_id=20)
        assert rows[0]['state'] == 'invalid' and load_active_release(db).release_id == release_id

    def accept(qid):
        barrier.wait(timeout=20)
        return apply_completion(db, root, by_question[qid], answer, frozen, job_id=qid,
                                taxonomy_governance=governance)

    with ThreadPoolExecutor(max_workers=2) as workers:
        assert [rows[0]['state'] for rows in workers.map(accept, [18, 19])] == ['matched', 'matched']
    with connect(db, data_root=root) as conn:
        assigned = conn.execute("SELECT tag_value FROM question_tags WHERE question_id IN (18,19) "
            "AND tag_type='knowledge_point' AND tag_value LIKE '%_t__'").fetchall()
        assert len(assigned) == 2 and assigned[0][0] == assigned[1][0] != keys[0]
        assert conn.execute("SELECT COUNT(*) FROM knowledge_graph_releases WHERE predecessor_release_id=?",
                            (release_id,)).fetchone()[0] == 1
        insert_own_links(conn, [(by_question[20]['evidence_version_id'], 20, 'part-1', '20p1',
            load_active_release(db).release_id, 'supporting_prerequisite', section_id, section_id,
            'resolved', 1.0, 'teacher', '', None)])
    assert not apply_completion(db, root, by_question[20], answer, frozen, job_id=20)
    assert not build_completion_work(db, root, [20], governance_for_database(db))[0]
    assert not repair_preview(read_service, 'all', [20])['items']
    with connect(db, data_root=root) as conn:
        assert conn.execute("SELECT 1 FROM own_evidence_point_knowledge_links WHERE question_id=20 "
                            "AND source_kind='teacher'").fetchone()



question_bank_paper_trash__CURRENT_PAPER_QUESTION_FK_CHILDREN = {
    ("authoring_works", "questions", "source_question_id"),
    ("lineage_nodes", "questions", "question_id"),
    ("essay_task_records", "questions", "question_id"),
    ("evidence_point_knowledge_links", "questions", "question_id"),
    ("evidence_link_release_sources", "questions", "question_id"),
    ("grading_question_links", "questions", "bank_question_id"),
    ("paper_question_occurrences", "papers", "paper_id"),
    ("paper_question_occurrences", "questions", "question_id"),
    ("question_analysis_items", "questions", "question_id"),
    ("question_content_index", "questions", "question_id"),
    ("question_content_revisions", "questions", "question_id"),
    ("question_document_items", "questions", "bank_question_id"),
    ("question_document_publications", "papers", "paper_id"),
    ("question_duplicate_links", "questions", "question_id"),
    ("question_duplicate_links", "questions", "duplicate_of_question_id"),
    ("question_error_patterns", "questions", "question_id"),
    ("question_fingerprints", "questions", "question_id"),
    ("question_frequency_cache", "questions", "question_id"),
    ("question_part_difficulty_features", "questions", "question_id"),
    ("question_previews", "questions", "question_id"),
    ("question_scope_summary", "questions", "question_id"),
    ("question_solution_evidence_versions", "questions", "question_id"),
    ("question_tags", "questions", "question_id"),
    ("questions", "papers", "paper_id"),
    ("taxonomy_review_applications", "questions", "question_id"),
    ("training_criterion_backfill_items", "questions", "question_id"),
    ("training_criterion_events", "questions", "question_id"),
    ("training_criterion_heads", "questions", "question_id"),
    ("training_criterion_versions", "questions", "question_id"),
    ("training_set_items", "questions", "question_id"),
    ("training_task_items", "questions", "bank_question_id"),
}


def question_bank_paper_trash__paper_question_fk_children(conn) -> set[tuple[str, str, str]]:
    tables = [
        str(row[0])
        for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
        ).fetchall()
    ]
    return {
        (table, str(foreign_key[2]), str(foreign_key[3]))
        for table in tables
        for foreign_key in conn.execute(
            f'PRAGMA foreign_key_list("{table}")'
        ).fetchall()
        if str(foreign_key[2]) in {"papers", "questions"}
    }


def question_bank_paper_trash__seed_complete_analysis_dependencies(
    conn,
    *,
    paper_id: int,
    question_id: int,
) -> None:
    tag_id = int(
        conn.execute(
            "SELECT id FROM question_tags WHERE question_id = ? ORDER BY id LIMIT 1",
            (question_id,),
        ).fetchone()[0]
    )
    stable_key = str(
        conn.execute(
            "SELECT stable_key FROM knowledge_tag_identities ORDER BY stable_key LIMIT 1"
        ).fetchone()[0]
    )
    conn.execute(
        """
        INSERT INTO knowledge_tag_identity_mappings (
            question_tag_id, stable_key, source_value_snapshot
        ) VALUES (?, ?, '全等三角形')
        """,
        (tag_id, stable_key),
    )
    conn.execute(
        """
        INSERT INTO question_fingerprints (
            question_id, base_fingerprint
        ) VALUES (?, 'synthetic-fingerprint')
        """,
        (question_id,),
    )
    conn.execute(
        "INSERT INTO question_frequency_cache (question_id) VALUES (?)",
        (question_id,),
    )
    conn.execute(
        "INSERT INTO authoring_works (work_id, kind, source_question_id, source_snapshot_json) "
        "VALUES ('TEST-kept-authoring', 'adapt', ?, '{\"question\":\"TEST-frozen-source\"}')",
        (question_id,),
    )
    conn.execute(
        """
        INSERT INTO question_previews (
            question_id, preview_type, source_file, image_path
        ) VALUES (?, 'image', 'question_bank/raw_papers/source.docx',
                  'question_bank/previews/q1.png')
        """,
        (question_id,),
    )
    conn.execute(
        """
        INSERT INTO grading_question_links (
            grading_session_id, source_question_id, bank_question_id,
            link_method, status
        ) VALUES ('synthetic-session', 'Q1', ?, 'manual', 'confirmed')
        """,
        (question_id,),
    )

    training_set_id = int(
        conn.execute(
            "INSERT INTO training_sets (name) VALUES ('完整分析测试训练集')"
        ).lastrowid
    )
    conn.execute(
        """
        INSERT INTO training_set_items (training_set_id, question_id)
        VALUES (?, ?)
        """,
        (training_set_id, question_id),
    )
    task_id = int(
        conn.execute(
            "INSERT INTO training_tasks (task_code) VALUES ('delete-snapshot-task')"
        ).lastrowid
    )
    variant_id = int(
        conn.execute(
            """
            INSERT INTO training_variants (
                task_id, variant_key, variant_type
            ) VALUES (?, 'student-variant', 'individual')
            """,
            (task_id,),
        ).lastrowid
    )
    conn.execute(
        """
        INSERT INTO training_task_items (
            variant_id, task_item_code, bank_question_id, stage,
            question_snapshot_json
        ) VALUES (?, 'delete-snapshot-item', ?, 'direct', '{"question":"snapshot"}')
        """,
        (variant_id, question_id),
    )
    conn.execute(
        """
        INSERT INTO training_attempts (task_item_code, student_id)
        VALUES ('delete-snapshot-item', 'synthetic-student')
        """
    )

    analysis_operation = "delete-complete-analysis"
    conn.execute(
        """
        INSERT INTO question_analysis_operations (
            operation_id, input_fingerprint, contract_version,
            requested_projection, status
        ) VALUES (?, ?, 'combined-v2', 'both', 'succeeded')
        """,
        (analysis_operation, "1" * 64),
    )
    conn.execute(
        """
        INSERT INTO question_analysis_items (
            operation_id, question_id, source_content_hash,
            tag_status, criteria_status, tag_payload_hash,
            criteria_payload_json
        ) VALUES (?, ?, ?, 'succeeded', 'succeeded', ?, '{}')
        """,
        (analysis_operation, question_id, "2" * 64, "3" * 64),
    )
    conn.execute(
        """
        INSERT INTO question_analysis_requests (
            request_id, operation_id, projection, batch_hash,
            question_ids_json, status
        ) VALUES (?, ?, 'both', ?, ?, 'succeeded')
        """,
        ("4" * 64, analysis_operation, "5" * 64, f"[{question_id}]"),
    )

    criterion_version_id = "6" * 64
    conn.execute(
        """
        INSERT INTO training_criterion_versions (
            version_id, question_id, version_number, source_content_hash,
            schema_version, status, source_kind, source_reference,
            criteria_json, criteria_hash, quality_status, created_by,
            decision_by, decided_at
        ) VALUES (?, ?, 1, ?, 'training-criteria-draft-v1', 'approved',
                  'combined_model', 'synthetic-analysis', '{}', ?, 'passed',
                  'test', 'teacher', '2026-08-09 10:00:00')
        """,
        (criterion_version_id, question_id, "7" * 64, "8" * 64),
    )
    conn.execute(
        """
        INSERT INTO training_criterion_heads (
            question_id, current_version_id, approved_version_id,
            current_source_hash
        ) VALUES (?, ?, ?, ?)
        """,
        (question_id, criterion_version_id, criterion_version_id, "7" * 64),
    )
    conn.execute(
        """
        INSERT INTO training_criterion_events (
            question_id, version_id, event_type, actor_ref, reason,
            to_status, resulting_revision
        ) VALUES (?, ?, 'approved', 'teacher', 'synthetic approval',
                  'approved', 1)
        """,
        (question_id, criterion_version_id),
    )
    backfill_run_id = "9" * 64
    conn.execute(
        """
        INSERT INTO training_criterion_backfill_runs (
            run_id, request_token, input_fingerprint, question_ids_json,
            status
        ) VALUES (?, ?, ?, ?, 'succeeded')
        """,
        (backfill_run_id, "a" * 32, "b" * 64, f"[{question_id}]"),
    )
    conn.execute(
        """
        INSERT INTO training_criterion_backfill_items (
            run_id, question_id, status, version_id, attempt_count
        ) VALUES (?, ?, 'succeeded', ?, 1)
        """,
        (backfill_run_id, question_id, criterion_version_id),
    )

    publication_operation = "delete-document-publication"
    conn.execute(
        """
        INSERT INTO question_document_publications (
            operation_id, source_revision, snapshot_revision, state,
            manifest_sha256, paper_id, question_ids_json
        ) VALUES (?, ?, ?, 'published', ?, ?, ?)
        """,
        (
            publication_operation,
            "c" * 64,
            "d" * 64,
            "e" * 64,
            paper_id,
            f"[{question_id}]",
        ),
    )
    conn.execute(
        """
        INSERT INTO question_document_items (
            operation_id, source_question_id, content_revision,
            bank_question_id, rich_content_path, asset_paths_json, state
        ) VALUES (?, 'Q1', ?, ?,
                  'question_bank/rich_content/question_1.json',
                  '["question_bank/rich_content/question_1.png"]',
                  'published')
        """,
        (publication_operation, "f" * 64, question_id),
    )
    conn.execute(
        """
        INSERT INTO question_content_revisions (
            question_id, content_revision, source_revision,
            source_regions_json, rich_content_path
        ) VALUES (?, ?, ?, '[]',
                  'question_bank/rich_content/question_1.json')
        """,
        (question_id, "f" * 64, "c" * 64),
    )
    conn.execute(
        """
        INSERT INTO question_document_publication_outbox (
            outbox_id, operation_id, payload_sha256, payload_json,
            status
        ) VALUES (?, ?, ?, '{}', 'delivered')
        """,
        ("0" * 64, publication_operation, "1" * 64),
    )
    conn.execute(
        """
        INSERT INTO taxonomy_review_applications (
            operation_id, proposal_id, question_id, question_tag_id,
            tag_type, tag_value, write_status, undo_status
        ) VALUES ('delete-taxonomy-operation', 'proposal-1', ?, ?,
                  'knowledge_point', '全等三角形', 'written', 'available')
        """,
        (question_id, tag_id),
    )
    conn.execute(
        """
        INSERT INTO question_solution_evidence_versions (
            evidence_version_id, question_id, source_content_hash,
            schema_version, content_hash, evidence_json, status,
            source_kind, source_reference, created_by,
            decision_by, decided_at
        ) VALUES (?, ?, ?, 'question-solution-evidence-v2', ?, '{}',
                  'approved', 'combined_model', 'synthetic-analysis', 'test',
                  'teacher', '2026-08-09 10:00:00')
        """,
        ("2" * 64, question_id, "3" * 64, "4" * 64),
    )
    conn.executemany(
        "INSERT INTO knowledge_graph_releases(release_id,schema_version,taxonomy_revision,content_hash,payload_json,source_reference,created_by) "
        "VALUES(?,'knowledge-graph-release-v1',1,?,'{}','TEST-delete-shared-links','test')",
        [("kgr_TEST-delete-source", "5" * 64), ("kgr_TEST-delete-target", "6" * 64)],
    )
    insert_own_links(conn, [
        ("2" * 64, question_id, 'part-1', 'point-1', 'kgr_TEST-delete-source',
         'direct', 'TEST-key', 'TEST-key', 'resolved', 1.0, 'teacher', '', None),
    ])
    conn.execute(
        "INSERT INTO evidence_link_release_sources(evidence_version_id,question_id,graph_release_id,source_release_id,effective_only) "
        "VALUES(?,?,'kgr_TEST-delete-target','kgr_TEST-delete-source',0)", ("2" * 64, question_id),
    )
    conn.execute(
        """
        INSERT INTO question_part_difficulty_features (
            question_id, part_id, features_json, formula_difficulty,
            formula_version, source_content_hash
        ) VALUES (?, 'part-1', '{}', 3.0, 'std-difficulty-v1', 'synthetic')
        """,
        (question_id,),
    )
    kept_question_id = int(
        conn.execute(
            "INSERT INTO questions (question_number, question_text) "
            "VALUES ('kept-outside-paper', '独立保留的合成题目')"
        ).lastrowid
    )
    other_deleted_id = int(
        conn.execute(
            "SELECT id FROM questions WHERE paper_id = ? AND id != ? ORDER BY id LIMIT 1",
            (paper_id, question_id),
        ).fetchone()[0]
    )
    # Cover both foreign-key directions with the other endpoint outside the paper.
    conn.executemany(
        "INSERT INTO question_duplicate_links "
        "(question_id, duplicate_of_question_id, signature) VALUES (?, ?, 'synthetic')",
        [(question_id, kept_question_id), (kept_question_id, other_deleted_id)],
    )
    conn.execute(
        """
        INSERT INTO question_content_index (question_id, content_key)
        VALUES (?, 'synthetic-content-key')
        """,
        (question_id,),
    )
    conn.execute(
        """
        INSERT INTO paper_question_occurrences (
            paper_id, question_id, question_number, signature
        ) VALUES (?, ?, '9', 'synthetic-content-key')
        """,
        (paper_id, question_id),
    )


def question_bank_paper_trash__seed_paper(
    tmp_path: Path,
) -> tuple[QuestionBankWriteService, QuestionBankReadService, int, str, Path]:
    data_root = tmp_path / "data"
    db_path = data_root / "databases" / "question_bank.db"
    initialize_database(db_path)
    install_current_knowledge(db_path)
    source_path = data_root / "question_bank" / "raw_papers" / "source.docx"
    source_path.parent.mkdir(parents=True, exist_ok=True)
    source_path.write_bytes(b"source-stays")
    with connect(db_path) as conn:
        paper_id = int(
            conn.execute(
                """
                INSERT INTO papers (
                    title, source_file, import_status, updated_at
                ) VALUES (?, ?, 'completed', ?)
                """,
                ("测试卷", str(source_path), "2026-07-29 12:00:00.000000"),
            ).lastrowid
        )
        first_id = int(
            conn.execute(
                """
                INSERT INTO questions (
                    paper_id, question_number, question_text, is_deleted
                ) VALUES (?, '1', '第一题', 0)
                """,
                (paper_id,),
            ).lastrowid
        )
        conn.execute(
            """
            INSERT INTO questions (
                paper_id, question_number, question_text, is_deleted
            ) VALUES (?, '2', '第二题', 0)
            """,
            (paper_id,),
        )
        previously_deleted_id = int(
            conn.execute(
                """
                INSERT INTO questions (
                    paper_id, question_number, question_text,
                    is_deleted, deleted_at
                ) VALUES (?, '3', '此前单独删除的题', 1, ?)
                """,
                (paper_id, "2026-07-28 09:00:00"),
            ).lastrowid
        )
        conn.execute(
            """
            INSERT INTO question_tags (
                question_id, tag_type, tag_value, source
            ) VALUES (?, 'knowledge_point', '全等三角形', 'manual')
            """,
            (first_id,),
        )
    return (
        QuestionBankWriteService(db_path, data_root=data_root),
        QuestionBankReadService(db_path, data_root=data_root),
        paper_id,
        "2026-07-29 12:00:00.000000",
        source_path,
    )


def test_permanent_delete_handles_every_current_fk_child_of_a_complete_analysis(
    tmp_path: Path,
    monkeypatch,
) -> None:
    import json
    writer, _reader, paper_id, version, source_path = question_bank_paper_trash__seed_paper(tmp_path)
    with connect(writer.db_path) as conn:
        question_id = int(
            conn.execute(
                "SELECT id FROM questions WHERE paper_id = ? ORDER BY id LIMIT 1",
                (paper_id,),
            ).fetchone()[0]
        )
        assert question_bank_paper_trash__paper_question_fk_children(conn) == (
            question_bank_paper_trash__CURRENT_PAPER_QUESTION_FK_CHILDREN
        )
        conn.execute("INSERT INTO lineage_nodes(id,root_id,question_id,origin_type,published) "
                     "VALUES('TEST-node','TEST-node',?,'legacy',1)", (question_id,))
        conn.execute("INSERT INTO question_content_versions(node_id,version,content,digest) "
                     "VALUES('TEST-node',1,'{}','TEST-snapshot')")
        question_bank_paper_trash__seed_complete_analysis_dependencies(
            conn,
            paper_id=paper_id,
            question_id=question_id,
        )
    with connect(writer.db_path) as conn:
        other_question_id = int(
            conn.execute(
                "SELECT id FROM questions WHERE paper_id = ? AND id <> ? "
                "ORDER BY id LIMIT 1",
                (paper_id, question_id),
            ).fetchone()[0]
        )
    rich_content_path = (
        writer.data_root / "question_bank" / "rich_content" / "question_1.json"
    )
    rich_content_path.parent.mkdir(parents=True, exist_ok=True)
    rich_content_path.write_text('{"type":"doc"}', encoding="utf-8")
    other_sidecar_json = rich_content_path.with_name(
        f"question_{other_question_id}.json"
    )
    other_sidecar_gz = rich_content_path.with_name(
        f"question_{other_question_id}.json.gz"
    )
    other_sidecar_json.write_text('{"type":"doc"}', encoding="utf-8")
    from docx import Document
    original = Document()
    saved_source = gzip.compress(json.dumps({
        "version": 3, "question_id": other_question_id,
        "question_blocks": [
            {"text": line, "xml": original.add_paragraph(line)._p.xml}
            for line in ("6. （2分）第二题富文本", "（1）", "（1）1.5 分钟", "（2）（4分）", "（2）投中一次得2分")
        ],
        "answer_blocks": [{"text": "1. （2分）评分说明"}],
    }, ensure_ascii=False).encode(), mtime=0)
    other_sidecar_gz.write_bytes(saved_source)
    gz_item = _reader.get_question(other_question_id)
    assert [block["text"] for block in gz_item["rich_content"]["question_blocks"]] == [
        "第二题富文本", "（1）1.5 分钟", "（2）投中一次得2分"]
    assert gz_item["rich_content"]["answer_blocks"][0]["text"] == "1. （2分）评分说明"
    assert other_sidecar_gz.read_bytes() == saved_source
    publication_asset_path = rich_content_path.with_suffix(".png")
    publication_asset_path.write_bytes(b"published-asset")
    unshared_asset_path = writer.data_root / "question_bank" / "extracted_images" / publication_asset_path.name
    unshared_asset_path.parent.mkdir(parents=True, exist_ok=True)
    unshared_asset_path.write_bytes(b"TEST-independent-image")
    newly_shared_asset = unshared_asset_path.with_name('TEST-new-reference.png')
    newly_shared_asset.write_bytes(b'TEST-reference-added-during-cleanup')
    new_reference = newly_shared_asset.relative_to(writer.data_root).as_posix()
    with connect(writer.db_path) as conn:
        conn.execute("UPDATE questions SET image_paths=? WHERE id=?", (
            json.dumps([str(publication_asset_path).upper().replace('\\', '/'),
                        'Z:/old/user_data/question_bank/extracted_images/' + unshared_asset_path.name,
                        new_reference]),
            question_id,
        ))
        before_preview = conn.execute('SELECT domain,version FROM data_versions ORDER BY domain').fetchall()

    impact = writer.preview_paper_permanent_delete(
        [PaperPermanentDeleteSelection(paper_id, version)]
    )
    with connect(writer.db_path) as conn:
        assert [tuple(row) for row in conn.execute('SELECT domain,version FROM data_versions ORDER BY domain')] == [tuple(row) for row in before_preview]
    from question_bank.services import question_projection
    def unavailable_display(*_args, **_kwargs):
        raise OSError('TEST-projection-publication-unavailable')
    publication_calls = 0

    @contextmanager
    def publish_asset_reference():
        nonlocal publication_calls
        publication_calls += 1
        if publication_calls == 2:
            with connect(writer.db_path, update_read_models=False) as conn:
                conn.execute("UPDATE questions SET image_paths=? WHERE question_number='kept-outside-paper'",
                             (json.dumps([new_reference]),))
        yield True

    result = writer.permanently_delete_papers(
        [PaperPermanentDeleteSelection(paper_id, version)],
        confirmation_phrase="彻底删除 1 份试卷",
        request_token="f" * 32,
    )

    assert impact.question_count == 3
    assert impact.retained_shared_question_count == 0
    assert result.deleted_paper_ids == (paper_id,)
    assert result.deleted_question_count == impact.question_count
    assert result.deleted_tag_count == 1
    assert result.deleted_analysis_record_count == 6
    assert result.removed_training_link_count == 2
    assert result.removed_knowledge_graph_link_count == 1
    assert result.post_delete_updates_pending is True
    assert result.storage_cleanup_pending is True
    assert source_path.exists() and unshared_asset_path.exists()
    with connect(writer.db_path) as conn:
        assert conn.execute('SELECT 1 FROM papers WHERE id=?', (paper_id,)).fetchone() is None
    restarted = QuestionBankWriteService(writer.db_path, data_root=writer.data_root)
    with monkeypatch.context() as publication:
        publication.setattr(question_projection, 'maintain_read_models', unavailable_display)
        retry = ReclaimPass()
        assert not restarted.finish_paper_deletions(plan=retry, asset_gate=publish_asset_reference)
        assert retry.failed == {'f' * 32}
        assert source_path.exists() and newly_shared_asset.exists()
    assert restarted.finish_paper_deletions(plan=ReclaimPass(), asset_gate=lambda: nullcontext(True))
    assert not source_path.exists()
    assert not other_sidecar_json.exists()
    assert not other_sidecar_gz.exists()
    assert not unshared_asset_path.exists()
    assert newly_shared_asset.read_bytes() == b'TEST-reference-added-during-cleanup'
    assert rich_content_path.read_text(encoding="utf-8") == '{"type":"doc"}'
    assert publication_asset_path.read_bytes() == b"published-asset"
    with connect(writer.db_path) as conn:
        assert conn.execute("SELECT question_id FROM lineage_nodes WHERE id='TEST-node'").fetchone()[0] is None
        assert conn.execute("SELECT digest FROM question_content_versions WHERE node_id='TEST-node'").fetchone()[0] == "TEST-snapshot"
        assert conn.execute('SELECT COUNT(*) FROM paper_delete_cleanup').fetchone()[0] == 0
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM papers WHERE id = ?", (paper_id,)
            ).fetchone()[0]
            == 0
        )
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM questions WHERE paper_id = ?", (paper_id,)
            ).fetchone()[0]
            == 0
        )
        assert (
            conn.execute(
                "SELECT bank_question_id FROM training_task_items "
                "WHERE task_item_code = 'delete-snapshot-item'"
            ).fetchone()[0]
            is None
        )
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM training_attempts "
                "WHERE task_item_code = 'delete-snapshot-item'"
            ).fetchone()[0]
            == 1
        )
        assert (
            conn.execute(
                "SELECT bank_question_id FROM question_document_items "
                "WHERE operation_id = 'delete-document-publication'"
            ).fetchone()[0]
            is None
        )
        assert (
            conn.execute(
                "SELECT paper_id FROM question_document_publications "
                "WHERE operation_id = 'delete-document-publication'"
            ).fetchone()[0]
            is None
        )
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM question_part_difficulty_features"
            ).fetchone()[0]
            == 0
        )
        assert (
            conn.execute("SELECT COUNT(*) FROM question_duplicate_links").fetchone()[0]
            == 0
        )
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM questions WHERE question_number = 'kept-outside-paper'"
            ).fetchone()[0]
            == 1
        )
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
        authoring = conn.execute(
            "SELECT source_question_id, source_snapshot_json FROM authoring_works "
            "WHERE work_id='TEST-kept-authoring'"
        ).fetchone()
        assert tuple(authoring) == (None, '{"question":"TEST-frozen-source"}')


def test_paper_delete_rehomes_canonical_question_to_surviving_paper(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A canonical question referenced by another paper is never deleted."""
    import base64
    import json
    from contextlib import closing
    from types import SimpleNamespace
    from unittest.mock import Mock

    from backend.ops import offline
    from integration.data_generation import reset_commit_generations

    writer, _reader, paper_id, version, source_path = question_bank_paper_trash__seed_paper(tmp_path)
    shared_image = writer.data_root / 'question_bank/extracted_images/TEST-shared.png'
    shared_image.parent.mkdir(parents=True, exist_ok=True)
    shared_image.write_bytes(base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII='))
    with connect(writer.db_path) as conn:
        canonical_id = int(
            conn.execute(
                "SELECT id FROM questions WHERE paper_id = ? ORDER BY id LIMIT 1",
                (paper_id,),
            ).fetchone()[0]
        )
        conn.execute("UPDATE questions SET question_text=? WHERE paper_id=? AND is_deleted=0",
                     ('计算直角三角形的边长并说明理由', paper_id))
        surviving_paper_id = int(
            conn.execute(
                """
                INSERT INTO papers (
                    title, source_file, import_status, updated_at
                ) VALUES ('2025深圳中考留存卷', 'question_bank/raw_papers/TEST-surviving.docx', 'completed', ?)
                """,
                ("2026-07-30 12:00:00.000000",),
            ).lastrowid
        )
        conn.execute(
            """
            INSERT INTO paper_question_occurrences (
                paper_id, question_id, question_number, signature
            ) VALUES (?, ?, '7', 'shared-content-key')
            """,
            (surviving_paper_id, canonical_id),
        )
        conn.execute('UPDATE questions SET source_file=?,image_paths=?,answer_text=? WHERE id=?', (
            source_path.relative_to(writer.data_root).as_posix(),
            json.dumps([shared_image.relative_to(writer.data_root).as_posix()]),
            'TEST-共用参考答案', canonical_id,
        ))
        question_bank_paper_trash__seed_complete_analysis_dependencies(
            conn, paper_id=paper_id, question_id=canonical_id,
        )
        before_evidence = tuple(conn.execute(
            'SELECT evidence_version_id,evidence_json FROM question_solution_evidence_versions WHERE question_id=?',
            (canonical_id,),
        ).fetchone())
        before_criteria = tuple(conn.execute('SELECT * FROM training_criterion_heads WHERE question_id=?', (canonical_id,)).fetchone())
        before_tags = [tuple(row) for row in conn.execute('SELECT tag_type,tag_value FROM question_tags WHERE question_id=? ORDER BY id', (canonical_id,))]

    shared_rich = writer.data_root / f'question_bank/rich_content/question_{canonical_id}.json.gz'
    shared_rich.parent.mkdir(parents=True, exist_ok=True)
    shared_rich.write_bytes(gzip.compress(json.dumps({
        'version': 3, 'question_id': canonical_id,
        'question_blocks': [{'text': 'TEST-共用题完整题面'}],
        'answer_blocks': [{'text': 'TEST-共用参考答案'}],
    }, ensure_ascii=False).encode('utf-8'), mtime=0))
    saved_rich = shared_rich.read_bytes()
    saved_image = shared_image.read_bytes()

    starred = writer.set_exam_reference(surviving_paper_id,
        expected_updated_at="2026-07-30 12:00:00.000000", starred=True)
    assert writer.set_exam_reference(surviving_paper_id,
        expected_updated_at="2026-07-30 12:00:00.000000", starred=True) == starred
    # Reopening the library retains the star, inferred year and paper occurrence.
    reopened = QuestionBankReadService(writer.db_path, data_root=writer.data_root)
    reference = reopened.entrance_exam_profile()
    assert reference["paper_count"] == 1
    assert reference["papers"][0]["year"] == 2025
    assert reopened.exam_references().assess(canonical_id)["status"] == "reference"

    # The storage-only link migration changes SQLite's schema version without changing question data.
    similar_before = reopened.find_similar_questions(canonical_id, limit=1)
    assert similar_before
    reset_commit_generations()

    def migrate_link_storage(_target, *, db_path, **_kwargs):
        with closing(sqlite3.connect(db_path)) as conn:
            conn.execute('VACUUM')
        return SimpleNamespace(error=None, results=[
            SimpleNamespace(name='067_compact_evidence_link_groups', status='applied'),
        ])

    with monkeypatch.context() as migration:
        migration.setattr(offline, 'run_migrations', migrate_link_storage)
        offline._apply_migrations(
            paths=SimpleNamespace(qb_db_path=writer.db_path, data_root=writer.data_root, project_root=tmp_path),
            manifest=SimpleNamespace(parameters={'target': 'question_bank'}, operation_id='TEST-link-compaction'),
            journal=Mock(),
        )
    assert reopened.find_similar_questions(canonical_id, limit=2) == similar_before

    from question_bank.taxonomy.governance import TaxonomyGovernance
    governance = TaxonomyGovernance(state_path=writer.data_root / 'TEST-taxonomy.json',
                                    knowledge_graph_db_path=writer.db_path)
    with connect(writer.db_path) as conn:
        deleted_ids = tuple(int(row[0]) for row in conn.execute(
            'SELECT id FROM questions WHERE paper_id=? AND id<>? ORDER BY id', (paper_id, canonical_id)))
        deleted_id = deleted_ids[0]
    exclusive_rich = shared_rich.with_name(f'question_{deleted_id}.json')
    exclusive_rich.write_bytes(b'{"TEST":"exclusive-material"}')
    state = governance._read_state()
    def proposal(name, refs):
        return {'id': name, 'dimension': 'ability', 'proposed_name': name, 'normalized_name': name,
                'edited_name': None, 'aliases': [], 'definition': '', 'nearest_id': '',
                'why_not_reuse': '', 'reasons': [], 'models': [], 'question_refs': refs,
                'occurrences': len(refs), 'status': 'pending', 'resolved_term_id': None,
                'resolved_term_ids': [], 'created_at': '2026-11-05T01:00:00',
                'updated_at': '2026-11-05T01:00:00', 'reviewed_at': None}
    shared_proposal = proposal('共用资料建议', [str(canonical_id)])
    unrelated_proposal = proposal('其他资料建议', ['999999'])
    state['proposals'] = [shared_proposal, proposal('独有资料建议', [str(deleted_id)]),
                          proposal('共同资料建议', [str(canonical_id), str(deleted_id)]), unrelated_proposal]
    governance.state_path.write_text(json.dumps(state, ensure_ascii=False), encoding='utf-8')
    writer = QuestionBankWriteService(writer.db_path, data_root=writer.data_root,
                                     taxonomy_governance=governance)
    impact = writer.preview_paper_permanent_delete([PaperPermanentDeleteSelection(paper_id, version)])
    assert (impact.question_count, impact.retained_shared_question_count) == (2, 1)
    result = writer.permanently_delete_papers(
        [PaperPermanentDeleteSelection(paper_id, version)],
        confirmation_phrase=impact.permanent_delete_phrase, request_token='a' * 32,
    )
    assert result.deleted_question_count == 2
    assert result.post_delete_updates_pending is True
    assert result.storage_cleanup_pending is True
    blocked = ReclaimPass()
    assert writer.finish_paper_deletions(plan=blocked, asset_gate=lambda: nullcontext(False))
    assert set(blocked.deadlines) == {'a' * 32}
    assert exclusive_rich.exists()
    assert not writer.finish_paper_deletions(plan=ReclaimPass(), asset_gate=lambda: nullcontext(True))
    assert not exclusive_rich.exists()
    assert source_path.read_bytes() == b'source-stays'
    assert shared_rich.read_bytes() == saved_rich
    assert shared_image.read_bytes() == saved_image
    kept_proposals = {item['proposed_name']: item for item in
                      json.loads(governance.state_path.read_text(encoding='utf-8'))['proposals']}
    assert set(kept_proposals) == {'共用资料建议', '共同资料建议', '其他资料建议'}
    assert kept_proposals['共用资料建议'] == shared_proposal
    assert kept_proposals['其他资料建议'] == unrelated_proposal
    assert kept_proposals['共同资料建议']['question_refs'] == [str(canonical_id)]
    kept_state = governance.state_path.read_bytes()
    replay = governance.prune_proposals_for_deleted_questions(deleted_ids,
        question_exists=writer._live_question_exists, request_token='a' * 32)
    assert (replay['removed_pending_proposals'], replay['trimmed_question_refs']) == (1, 1)
    unchanged = governance.prune_proposals_for_deleted_questions([999998],
        question_exists=writer._live_question_exists, request_token='d' * 32)
    assert (unchanged['removed_pending_proposals'], unchanged['trimmed_question_refs']) == (0, 0)
    assert governance.state_path.read_bytes() == kept_state
    direct_reopened = QuestionBankReadService(writer.db_path, data_root=writer.data_root)
    shared_question = direct_reopened.get_question(canonical_id)
    assert shared_question['answer_text'] == 'TEST-共用参考答案'
    assert shared_question['rich_content']['question_blocks'][0]['text'] == 'TEST-共用题完整题面'
    with connect(writer.db_path) as conn:
        row = conn.execute(
            "SELECT paper_id, question_number, is_deleted FROM questions WHERE id = ?",
            (canonical_id,),
        ).fetchone()
        assert int(row["paper_id"]) == surviving_paper_id
        assert str(row["question_number"]) == "7"
        assert int(row["is_deleted"] or 0) == 0
        assert tuple(conn.execute('SELECT evidence_version_id,evidence_json FROM question_solution_evidence_versions WHERE question_id=?', (canonical_id,)).fetchone()) == before_evidence
        assert tuple(conn.execute('SELECT * FROM training_criterion_heads WHERE question_id=?', (canonical_id,)).fetchone()) == before_criteria
        assert [tuple(row) for row in conn.execute('SELECT tag_type,tag_value FROM question_tags WHERE question_id=? ORDER BY id', (canonical_id,))] == before_tags
        final_paper_id = int(conn.execute(
            "INSERT INTO papers(title,source_file,import_status,updated_at) VALUES('TEST-最终留存卷','question_bank/raw_papers/TEST-final.docx','completed','2026-11-05 01:00:00')",
        ).lastrowid)
        conn.execute("INSERT INTO paper_question_occurrences(paper_id,question_id,question_number) VALUES(?,?,'8')", (final_paper_id, canonical_id))
        surviving_version = str(conn.execute('SELECT updated_at FROM papers WHERE id=?', (surviving_paper_id,)).fetchone()[0])

    trashed = writer.set_paper_deleted(surviving_paper_id, expected_updated_at=surviving_version, deleted=True)

    result = writer.permanently_delete_papers(
        [PaperPermanentDeleteSelection(surviving_paper_id, trashed.updated_at)],
        confirmation_phrase="彻底删除 1 份试卷",
        request_token="b" * 32,
    )
    assert result.deleted_paper_ids == (surviving_paper_id,)
    assert result.deleted_question_count == 0
    writer.finish_paper_deletions(plan=ReclaimPass(), asset_gate=lambda: nullcontext(True))
    assert governance.state_path.read_bytes() == kept_state
    assert shared_image.read_bytes() == saved_image
    assert shared_rich.read_bytes() == saved_rich
    with connect(writer.db_path) as conn:
        row = conn.execute(
            "SELECT paper_id, question_number FROM questions WHERE id = ?",
            (canonical_id,),
        ).fetchone()
        assert row is not None, "canonical question must survive its host paper"
        assert int(row["paper_id"]) == final_paper_id
        assert str(row["question_number"]) == "8"
        assert (
            conn.execute("SELECT COUNT(*) FROM paper_question_occurrences").fetchone()[
                0
            ]
            == 0
        )
        assert (
            conn.execute(
                "SELECT COUNT(*) FROM questions WHERE paper_id = ?",
                (paper_id,),
            ).fetchone()[0]
            == 0
        )

    with connect(writer.db_path) as conn:
        last_reference_id = int(conn.execute(
            "INSERT INTO papers(title,source_file,import_status,updated_at) VALUES('TEST-同批删除引用卷','question_bank/raw_papers/TEST-last-reference.docx','completed','2026-11-05 02:00:00')",
        ).lastrowid)
        conn.execute("INSERT INTO paper_question_occurrences(paper_id,question_id,question_number) VALUES(?,?,'9')", (last_reference_id, canonical_id))
        last_sources = tuple(PaperPermanentDeleteSelection(int(row[0]), str(row[1])) for row in conn.execute(
            'SELECT id,updated_at FROM papers WHERE id IN (?,?) ORDER BY id', (final_paper_id, last_reference_id),
        ))
    final_impact = writer.preview_paper_permanent_delete(last_sources)
    assert (final_impact.question_count, final_impact.retained_shared_question_count) == (1, 0)
    final_result = writer.permanently_delete_papers(last_sources,
        confirmation_phrase=final_impact.permanent_delete_phrase, request_token='c' * 32)
    assert final_result.deleted_question_count == 1
    writer.finish_paper_deletions(plan=ReclaimPass(), asset_gate=lambda: nullcontext(True))
    assert json.loads(governance.state_path.read_text(encoding='utf-8'))['proposals'] == [unrelated_proposal]
    assert not shared_image.exists()
    assert not shared_rich.exists()
    assert not source_path.exists()
    with connect(writer.db_path) as conn:
        assert conn.execute('SELECT id FROM questions WHERE id=?', (canonical_id,)).fetchone() is None
        assert conn.execute("SELECT COUNT(*) FROM training_attempts WHERE task_item_code='delete-snapshot-item'").fetchone()[0] == 1
        assert conn.execute('PRAGMA foreign_key_check').fetchall() == []


question_import_duplicates_QUESTION_TEXT = "这是长度足够的测试题目"


question_import_duplicates_ANSWER_TEXT = "42"


question_import_duplicates_PAPER_TEXT = f"1. {question_import_duplicates_QUESTION_TEXT}\n答案：\n1. {question_import_duplicates_ANSWER_TEXT}"


def question_import_duplicates__fake_extract(text: str):
    def extract(path, **_kwargs):
        return ExtractedDocument(
            source_file=str(path),
            page_range="document",
            text=text,
        )

    return extract


def question_import_duplicates__import_paper(
    tmp_path: Path,
    db_path: Path,
    data_root: Path,
    *,
    name: str,
    text: str,
    content: bytes | None = None,
) -> batch_importer.PaperImportFileResult:
    source = tmp_path / name
    source.write_bytes(content if content is not None else f"content-of-{name}".encode("utf-8"))
    result = batch_importer.import_scanned_papers(
        [
            ScannedPaper(
                source_file=str(source), file_type="docx", title=Path(name).stem
            )
        ],
        db_path,
        data_root=data_root,
        archive_sources=False,
    )
    assert result.failed_files == 0
    assert len(result.files) == 1
    return result.files[0]


def question_import_duplicates__single_question_id(db_path: Path, paper_title: str) -> int:
    with connect(db_path) as conn:
        row = conn.execute(
            """
            SELECT q.id
            FROM questions q
            JOIN papers p ON p.id = q.paper_id
            WHERE p.title = ?
            """,
            (paper_title,),
        ).fetchone()
    assert row is not None
    return int(row["id"])


def question_import_duplicates__seed_tags(db_path: Path, question_id: int) -> None:
    with connect(db_path) as conn:
        conn.execute(
            """
            INSERT INTO question_tags (question_id, tag_type, tag_value, confidence, source)
            VALUES (?, 'knowledge_point', '一元一次方程', 0.9, 'test'),
                   (?, 'ability', '运算能力', 0.8, 'test'),
                   (?, 'exam_scope', '中考', 0.7, 'test')
            """,
            (question_id, question_id, question_id),
        )
        conn.execute(
            "UPDATE questions SET difficulty = '4', reason = '基础题' WHERE id = ?",
            (question_id,),
        )


@pytest.fixture()
def question_import_duplicates_bank(tmp_path: Path) -> dict[str, Path]:
    data_root = tmp_path / "user_data"
    db_path = data_root / "databases" / "question_bank.db"
    initialize_database(db_path)
    return {"db": db_path, "data_root": data_root}


def test_identical_stem_with_different_answer_preserves_both_sources_for_review(
    question_import_duplicates_bank: dict[str, Path],
    tmp_path: Path,
    monkeypatch,
) -> None:
    from io import BytesIO
    from docx import Document
    from docx.oxml import parse_xml
    from docx.opc.packuri import PackURI
    from docx.opc.part import Part
    from docx.opc.constants import RELATIONSHIP_TYPE
    from question_bank.importers import mathtype
    from question_bank.importers.mtef import editable_equation
    # MTEF 5 synthetic x² / √3. The empty slot is significant.
    prefix = b"\x05\x01\x00\x06\x09DSMT4\0\x01\x0a\x01\0"
    def digit(value):
        return b"\x02\0\x88" + value.encode("utf-16-le")
    top = b"\x01\0\x02\0\x83x\0\x03\0\x1c\0\0\x01\x01\x01\0" + digit("2") + b"\0\0\0"
    bottom = b"\x01\0\x03\0\x0a\0\0\x01\0" + digit("3") + b"\0\x01\x01\0\0"
    raw = prefix + b"\x03\0\x0b\0\0" + top + bottom + b"\0\0\0"
    native = parse_xml(editable_equation(raw))
    assert native.findtext(".//m:num/m:sSup/m:e/m:r/m:t", namespaces=native.nsmap) == "x"
    assert native.findtext(".//m:num/m:sSup/m:sup/m:r/m:t", namespaces=native.nsmap) == "2"
    assert native.findtext(".//m:den/m:rad/m:e/m:r/m:t", namespaces=native.nsmap) == "3"
    assert not editable_equation(raw[:-1])
    assert not editable_equation(prefix + b"\x03\0\x7f\0\0\0\0\0")
    from PIL import Image

    drawing = BytesIO()
    Image.new("RGB", (48, 40), "black").save(drawing, format="PNG")

    # Exercise the real Word import and persistence. Only the installed native
    # translator is replaced; the saved answer must remain searchable text.
    monkeypatch.setattr(mathtype, "_mtef", lambda blob: blob)
    monkeypatch.setattr(mathtype, "_translate_batch", lambda values: {
        key: f'<math xmlns="http://www.w3.org/1998/Math/MathML"><mn>{value.decode()}</mn></math>'
        for key, value in values.items()
    })

    def word_with_formula_answer(answer: str, *, inline: bool = False) -> bytes:
        document = Document()

        def add_formula(paragraph, value):
            part = Part(PackURI(f"/word/embeddings/equation{len(document.part.rels)}.bin"),
                        "application/vnd.openxmlformats-officedocument.oleObject", value.encode())
            relationship_id = document.part.relate_to(part, RELATIONSHIP_TYPE.OLE_OBJECT)
            paragraph.add_run()._r.append(parse_xml(
                '<w:object xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
                'xmlns:o="urn:schemas-microsoft-com:office:office" '
                'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
                f'<o:OLEObject ProgID="Equation.DSMT4" r:id="{relationship_id}"/>'
                '</w:object>'
            ))

        header = document.add_paragraph("1. ")
        if inline:
            header.add_run("（3.")
            header.add_run("5 分）")
        header.add_run(question_import_duplicates_QUESTION_TEXT)
        formula_paragraph = document.add_paragraph()
        add_formula(formula_paragraph, "102.56")
        formula_paragraph.add_run().add_picture(BytesIO(drawing.getvalue()))
        if inline:
            formula_paragraph.add_run("【答")
            formula_paragraph.add_run("案】")
            add_formula(formula_paragraph, answer)
        else:
            document.add_paragraph("答案：")
            add_formula(document.add_paragraph("1. "), answer)
        output = BytesIO()
        document.save(output)
        return output.getvalue()

    first_content = word_with_formula_answer("42")
    question_import_duplicates__import_paper(
        tmp_path, question_import_duplicates_bank["db"], question_import_duplicates_bank["data_root"],
        name="a.docx", text=question_import_duplicates_PAPER_TEXT, content=first_content,
    )
    source_id = question_import_duplicates__single_question_id(question_import_duplicates_bank["db"], "a")
    question_import_duplicates__seed_tags(question_import_duplicates_bank["db"], source_id)

    changed = f"1. {question_import_duplicates_QUESTION_TEXT}\n答案：\n1. 43"
    second = question_import_duplicates__import_paper(
        tmp_path, question_import_duplicates_bank["db"], question_import_duplicates_bank["data_root"],
        name="b.docx", text=changed, content=word_with_formula_answer("43", inline=True),
    )

    assert second.question_count == 1
    assert second.exact_duplicate_count == 0
    hint = second.near_duplicate_hints[0]
    assert hint["match_kind"] == "answer_conflict"
    assert hint["matched_paper_title"] == "a"
    assert hint["matched_question_number"] == "1"
    new_id = question_import_duplicates__single_question_id(question_import_duplicates_bank["db"], "b")
    assert hint["question_id"] == new_id
    with connect(question_import_duplicates_bank["db"]) as conn:
        occurrence = conn.execute(
            """
            SELECT occ.question_id
            FROM paper_question_occurrences occ
            JOIN papers p ON p.id = occ.paper_id
            WHERE p.title = 'b'
            """,
        ).fetchone()
        tags = conn.execute(
            "SELECT COUNT(*) AS n FROM question_tags WHERE question_id = ?",
            (source_id,),
        ).fetchone()
    # 答案冲突不能悄悄用旧答案覆盖新来源，也不能传播尚未核对的分析。
    assert occurrence is None
    assert int(tags["n"]) == 3
    with connect(question_import_duplicates_bank["db"]) as conn:
        assert (
            conn.execute(
                "SELECT answer_text FROM questions WHERE id=?", (source_id,)
            ).fetchone()[0]
            == "42"
        )
        imported = conn.execute(
            "SELECT q.answer_text,q.needs_review FROM questions q JOIN papers p ON q.paper_id=p.id WHERE p.title='b'"
        ).fetchone()
        assert tuple(imported) == ("【答案】43", 1)
    assert (tmp_path / "a.docx").read_bytes() == first_content
    reopened = QuestionBankReadService(question_import_duplicates_bank["db"],
                                      data_root=question_import_duplicates_bank["data_root"])
    assert reopened.get_question_for_preview(source_id)["answer_text"] == "42"
    imported_question = reopened.get_question_for_preview(new_id)
    assert imported_question["question_text"] == question_import_duplicates_QUESTION_TEXT + "\n102.56"
    assert imported_question["answer_text"] == "【答案】43"
    from question_bank.services.rich_content_service import load_question_rich_content
    rich = load_question_rich_content(
        new_id, root=question_import_duplicates_bank["data_root"] / "question_bank" / "rich_content",
    )
    assert len(rich["question_blocks"]) == 2
    assert rich["source_points"] == 3.5
    assert rich["question_blocks"][0]["text"] == question_import_duplicates_QUESTION_TEXT
    assert parse_xml(rich["question_blocks"][0]["xml"]).text == question_import_duplicates_QUESTION_TEXT
    assert rich["question_blocks"][1]["text"].startswith("102.56[[IMAGE:")
    assert len(parse_xml(rich["question_blocks"][1]["xml"]).xpath('.//*[local-name()="blip"]')) == 1
    assert not parse_xml(rich["answer_blocks"][0]["xml"]).xpath('.//*[local-name()="blip"]')
    assert [block["text"] for block in rich["answer_blocks"]] == ["【答案】43"]
    assert "<m:t>43</m:t>" not in rich["question_blocks"][1]["xml"]
    assert "<m:t>102.56</m:t>" not in rich["answer_blocks"][0]["xml"]
    from question_bank.services.question_read_service import QuestionReadFilters
    matches = reopened.list_questions(QuestionReadFilters(keyword="102.56"))
    assert {item["id"] for item in matches.items} == {source_id, new_id}

    # Confirmed corrections preserve both sources and rich blocks. A conflict
    # on either answer must leave the entire correction unapplied.
    from question_bank.services.question_projection import attach_projection
    from question_bank.services.question_revision import question_revisions
    from question_bank.services.question_write_service import QuestionWriteConflict
    with connect(question_import_duplicates_bank['db']) as conn:
        revisions = question_revisions(conn, [source_id, new_id])
        original_rows = {row['id']: dict(row) for row in conn.execute(
            'SELECT * FROM questions WHERE id IN (?,?)', (source_id, new_id))}
        assert original_rows[new_id]["question_text"].startswith(question_import_duplicates_QUESTION_TEXT)
        assert "3.5 分" not in original_rows[new_id]["question_text"]
        attach_projection(conn, question_import_duplicates_bank['db'], question_import_duplicates_bank['data_root'])
        print_versions = dict(conn.execute('SELECT question_id,version FROM proj.question_print_version'))
        assert source_id in print_versions and new_id in print_versions
    writer = QuestionBankWriteService(question_import_duplicates_bank['db'],
        data_root=question_import_duplicates_bank['data_root'])
    corrected_answer = 'TEST-核对答案43'
    corrections = {source_id: 'TEST-核对答案42',
                   new_id: f'{imported_question["question_text"]}\n{corrected_answer}'}
    # The seeded difficulty on the source stands for a pre-feature analysis.
    # The conflicting import did not inherit that difficulty.
    assert original_rows[source_id]['difficulty'] == '4'
    assert not original_rows[new_id]['difficulty']
    with pytest.raises(QuestionWriteConflict):
        writer.replace_reference_answers(corrections,
            expected_revisions={**revisions, new_id: 'outdated'})
    assert reopened.get_question_for_preview(source_id)['answer_text'] == '42'
    saved_revisions = writer.replace_reference_answers(corrections, expected_revisions=revisions)
    assert saved_revisions != revisions
    assert writer.replace_reference_answers(corrections,
        expected_revisions=revisions) == saved_revisions
    with connect(question_import_duplicates_bank['db']) as conn:
        for row in conn.execute('SELECT * FROM questions WHERE id IN (?,?)', (source_id, new_id)):
            assert row['answer_text'] == corrections[row['id']]
            assert row['difficulty'] is None
            changed_fields = {'answer_text', 'updated_at', 'difficulty'}
            assert {key: row[key] for key in row.keys() if key not in changed_fields} == {
                key: value for key, value in original_rows[row['id']].items()
                if key not in changed_fields}
        assert conn.execute('SELECT COUNT(*) FROM question_tags WHERE question_id=?',
                            (source_id,)).fetchone()[0] == 3
        attach_projection(conn, question_import_duplicates_bank['db'], question_import_duplicates_bank['data_root'])
        assert dict(conn.execute('SELECT question_id,version FROM proj.question_print_version')) == print_versions
    assert {item['id'] for item in reopened.list_questions(QuestionReadFilters(keyword='核对答案43')).items} == {new_id}
    assert not reopened.list_questions(QuestionReadFilters(keyword='【答案】43')).items
    assert {item['id'] for item in reopened.list_questions(QuestionReadFilters(keyword='102.56')).items} == {source_id, new_id}
    assert reopened.get_question_for_preview(new_id)['answer_text'] == corrections[new_id]
    assert load_question_rich_content(new_id,
        root=question_import_duplicates_bank['data_root'] / 'question_bank' / 'rich_content') == rich

    from question_bank.document_pipeline.legacy_exports import published_math_metadata
    from question_bank.exporters.paper_docx_exporter import export_question_paper_docx

    question = reopened.get_questions_for_export([new_id])[0]
    metadata = published_math_metadata(
        new_id, data_root=writer.data_root, question_text=question['question_text'],
        answer_text=question['answer_text'], question_number=question['question_number'],
        prefer_saved_answer=True,
    )
    handout = export_question_paper_docx(
        writer.db_path, [new_id], tmp_path, title='TEST-修订答案讲义', include_answer=True,
        strip_answer_echo=True, prepared_questions=[question], prepared_metadata={new_id: metadata},
    )
    printed = [paragraph.text for paragraph in Document(handout).paragraphs]
    assert "3.5 分" not in "\n".join(printed)
    assert sum(line.count("1. ") for line in printed if question_import_duplicates_QUESTION_TEXT in line) == 1
    answers = '\n'.join(printed[printed.index('答案') + 1:])
    assert corrected_answer in answers
    assert question_import_duplicates_QUESTION_TEXT not in answers
    assert '【答案】43' not in answers

    # The Q19 answer starts with numbered material before its analysis label.
    # The plain-text answer and rich blocks must keep the same main boundary.
    material = Document()
    material.add_paragraph('TEST-答案边界与图片角色')
    material.add_paragraph('18. TEST-题干图')
    material.add_picture(BytesIO(drawing.getvalue()))
    material.add_paragraph('19. TEST-只有答案图')
    material.add_paragraph('20. TEST-两侧都有图')
    material.add_picture(BytesIO(drawing.getvalue()))
    material.add_paragraph('21. TEST-缺少必需题干图')
    material.add_paragraph('参考答案')
    material.add_paragraph('18. 【答案】TEST-A18')
    material.add_paragraph('【分析】TEST-分析18')
    material.add_paragraph('19. TEST-材料19')
    material.add_paragraph('1. TEST-材料内部一')
    material.add_paragraph('2. TEST-材料内部二')
    material.add_table(rows=1, cols=1).cell(0, 0).text = 'TEST-表格19'
    material.add_paragraph('【分析】TEST-分析19')
    material.add_paragraph('【答案】TEST-A19')
    material.add_picture(BytesIO(drawing.getvalue()))
    material.add_paragraph('20. 【答案】TEST-A20')
    material.add_picture(BytesIO(drawing.getvalue()))
    material.add_paragraph('21. 【答案】TEST-A21')
    material.add_picture(BytesIO(drawing.getvalue()))
    material_bytes = BytesIO()
    material.save(material_bytes)
    imported_material = question_import_duplicates__import_paper(
        tmp_path, question_import_duplicates_bank['db'], question_import_duplicates_bank['data_root'],
        name='TEST-numbered-material.docx', text='', content=material_bytes.getvalue())
    assert imported_material.question_count == 4
    with connect(question_import_duplicates_bank['db']) as conn:
        material_rows = {row['question_number']: dict(row) for row in conn.execute(
            'SELECT id,question_number,answer_text FROM questions WHERE paper_id=?',
            (imported_material.paper_id,))}
        conn.execute('UPDATE questions SET has_images=1 WHERE id=?', (material_rows['21']['id'],))
    assert 'TEST-A18' in material_rows['18']['answer_text']
    assert 'TEST-材料19' not in material_rows['18']['answer_text']
    assert 'TEST-材料内部二' in material_rows['19']['answer_text']
    assert 'TEST-表格19' in material_rows['19']['answer_text']
    assert 'TEST-A19' in material_rows['19']['answer_text']
    assert 'TEST-A20' not in material_rows['19']['answer_text']
    answer_rich = load_question_rich_content(material_rows['19']['id'],
        root=question_import_duplicates_bank['data_root'] / 'question_bank' / 'rich_content')
    assert 'TEST-A19' in '\n'.join(block['text'] for block in answer_rich['answer_blocks'])
    from question_bank.training_criteria.adapters import QuestionAnalysisInputLoader
    image_inputs = QuestionAnalysisInputLoader(db_path=question_import_duplicates_bank['db'],
        data_root=question_import_duplicates_bank['data_root']).load([material_rows[n]['id'] for n in ('18','19','20','21')])
    assert {image.role for image in image_inputs[0].images} == {'question'}
    assert {image.role for image in image_inputs[1].images} == {'answer'}
    assert not image_inputs[1].tagging_context.has_images and image_inputs[1].has_required_images
    from dataclasses import replace
    previous_answer_only = replace(image_inputs[1],
        tagging_context=replace(image_inputs[1].tagging_context, has_images=True))
    assert previous_answer_only.source_content_hash == image_inputs[1].source_content_hash
    assert {image.role for image in image_inputs[2].images} == {'question', 'answer'}
    assert image_inputs[2].has_required_images
    assert {image.role for image in image_inputs[3].images} == {'answer'}
    assert image_inputs[3].tagging_context.has_images and not image_inputs[3].has_required_images

    # Re-importing the same supplied answer must still find an older paper
    # when its identical figure has since switched to compact PNG storage.
    import fitz
    from backend.document_parsing.pdf_material import _material_png

    key = tmp_path / "companion.pdf"
    with fitz.open() as document:
        document.new_page().insert_text((36, 50), "1. Answer 42, with figure")
        document.save(key)
    pixels = bytes((50, 50, 50) * (16 * 20))
    pixmap = fitz.Pixmap(fitz.csRGB, 16, 20, pixels, False)
    legacy_png = tmp_path / "companion-legacy.png"
    compact_png = tmp_path / "companion-compact.png"
    legacy_png.write_bytes(pixmap.tobytes("png"))
    compact_png.write_bytes(_material_png(pixmap))
    assert legacy_png.read_bytes() != compact_png.read_bytes()

    def import_companion(figure):
        value = f"42\n[[IMAGE:{figure}]]"
        return batch_importer.import_scanned_papers(
            [ScannedPaper(str(tmp_path / "a.docx"), "Legacy picture companion")],
            question_import_duplicates_bank["db"],
            data_root=question_import_duplicates_bank["data_root"],
            source_answers={"1": {"answer_text": value, "answer_blocks": [{"text": value}], "source_file": str(key)}},
        ).files[0]

    legacy_companion = import_companion(legacy_png)
    assert legacy_companion.imported, legacy_companion.message
    assets = question_import_duplicates_bank["data_root"] / "question_bank" / "extracted_images"
    files_before = {item.name for item in assets.iterdir()}
    compact_companion = import_companion(compact_png)
    assert (compact_companion.status, compact_companion.paper_id) == ("duplicate", legacy_companion.paper_id)
    assert {item.name for item in assets.iterdir()} == files_before


def test_exact_duplicate_entries_report_matched_paper_and_number(
    question_import_duplicates_bank: dict[str, Path],
    tmp_path: Path,
    monkeypatch,
) -> None:
    from unittest.mock import Mock

    from backend.jobs.manager import JobContext
    from backend.jobs.question_import import run_question_import_job
    from backend.jobs.store import JobStore

    from io import BytesIO
    from docx import Document
    from question_bank.importers.paper_roles import document_role
    paired_root = tmp_path / "TEST-paired"
    paired_db = paired_root / "databases" / "question_bank.db"
    paired_db.parent.mkdir(parents=True)
    paired_service = QuestionBankWriteService(paired_db, data_root=paired_root)
    def stage(name, lines):
        file = Document()
        for line in lines:
            file.add_paragraph(line)
        buf = BytesIO()
        file.save(buf)
        part = paired_service.stage_upload(filename=name, content=buf.getvalue())
        return paired_service.create_import_request(upload_id=part.upload_id).request_id
    paper_key = stage("TEST 试卷.docx", ["TEST 数学练习", "1. 计算 123+333 的结果。", "2. 计算 21+34 的结果。"])
    answer_key = stage("TEST 参考答案.docx", ["TEST 数学参考答案", "1. 456", "2. 55"])
    assert document_role(paired_service.load_import_resource(answer_key).source_path) == "answer"
    paired_jobs = JobStore(tmp_path / "paired-jobs.db")
    def import_source(params):
        record = paired_jobs.create_job("question_import", params)
        return run_question_import_job(context=JobContext(record.id, "question_import", params, paired_jobs),
            question_bank_db_path=paired_db, data_root=paired_root, write_service=paired_service)
    skipped = import_source({"request_id": answer_key})
    assert skipped["files"][0]["status"] == "auxiliary" and not skipped["imported_paper_ids"]
    matched = import_source({"request_id": paper_key, "answer_request_id": answer_key})
    assert matched["files"][0]["companion"] == "matched"
    from question_bank.services.paper_proof import proof as check_paired
    paired = check_paired(QuestionBankWriteService(paired_db, data_root=paired_root), matched["imported_paper_ids"][0])
    assert [q["answer"].strip() for q in paired["questions"]] == ["456", "55"]

    # A new parse must match existing IDs, never import a second paper or
    # overwrite companion answers. Even a failed write must restore Word XML.
    from types import SimpleNamespace
    from question_bank.services import paper_reextract
    from question_bank.services.paper_proof import save_proof, StaleProof
    from question_bank.services.rich_content_service import rich_content_path
    paper_id = paired["id"]
    first, second = paired["questions"]
    def edit_stem(paper, question, stem):
        return save_proof(paired_service, paper_id, SimpleNamespace(
            revision=paper["revision"], action="edit", id=question["id"], number=question["number"],
            stem=stem, answer=question["answer"]))
    def preview_stems():
        return paper_reextract.reextract(paired_service, paper_id)
    def apply_stems(plan, *items):
        return paper_reextract.reextract(paired_service, paper_id, SimpleNamespace(
            revision=plan["revision"], question_ids=[item["id"] for item in items]))
    edited = edit_stem(paired, first, first["stem"] + "（修改）")
    plan = preview_stems()
    assert [q["state"] for q in plan["items"]] == ["review", "same"]
    assert check_paired(paired_service, paper_id) == edited
    with pytest.raises(ValueError):
        apply_stems(plan, first, second)
    edited = edit_stem(edited, second, second["stem"] + "（修改）")
    with pytest.raises(StaleProof):
        apply_stems(plan, first)
    path = rich_content_path(first["id"], paired_root / "question_bank/rich_content")
    snapshot = path.read_bytes()
    plan = preview_stems()
    original_writer = paper_reextract._write_material
    def fail_after_write(*args, **kwargs):
        original_writer(*args, **kwargs)
        raise OSError("TEST disk error")
    with monkeypatch.context() as patch:
        patch.setattr(paper_reextract, "_write_material", fail_after_write)
        with pytest.raises(OSError):
            apply_stems(plan, first, second)
    assert path.read_bytes() == snapshot and check_paired(paired_service, paper_id) == edited
    assert apply_stems(plan, first)["updated"] == 1
    reopened = check_paired(QuestionBankWriteService(paired_db, data_root=paired_root), paper_id)
    assert reopened["questions"] == [first, edited["questions"][1]]
    assert [q["state"] for q in preview_stems()["items"]] == ["same", "review"]

    # Old Word saves kept a redundant label in the XML. Replacing that
    # layout must not invalidate the source used by an earlier analysis.
    from question_bank.services.rich_content_service import load_question_rich_content, save_question_rich_content
    from question_bank.solution_evidence.part_assessments import current_inputs
    from question_bank.training_criteria.analysis import question_content_hash
    from docx.oxml import parse_xml
    from docx.oxml.ns import qn
    from lxml import etree
    def input_hash():
        with connect(paired_db, update_read_models=False) as conn:
            material = current_inputs(paired_db, [first["id"]], conn, data_root=paired_root)
            return question_content_hash(material[first["id"]])
    rich = load_question_rich_content(first["id"], root=path.parent)
    block = dict(rich["question_blocks"][0])
    root = parse_xml(block["xml"].encode())
    run = next(root.iter(qn("w:t")))
    run.text = "1. " + run.text
    block.update(text="1. " + block["text"], xml=etree.tostring(root, encoding="unicode"))
    save_question_rich_content(first["id"], question_blocks=[block], answer_blocks=rich["answer_blocks"],
                               root=path.parent)
    before_hash = input_hash()
    plan = preview_stems()
    assert plan["items"][0]["state"] == "match"
    assert apply_stems(plan, first)["updated"] == 1
    assert input_hash() == before_hash
    assert load_question_rich_content(first["id"], root=path.parent)["question_blocks"] == rich["question_blocks"]
    edit_stem(check_paired(paired_service, paper_id), first, first["stem"] + "（有改动）")
    assert input_hash() != before_hash

    def math_block(tag):
        xml = ('<w:p xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
               'xmlns:m="http://schemas.openxmlformats.org/officeDocument/2006/math">'
               f'<m:oMath><m:{tag}><m:e><m:r><m:t>x</m:t></m:r></m:e>'
               f'<m:{tag[1:].lower()}><m:r><m:t>2</m:t></m:r></m:{tag[1:].lower()}>'
               f'</m:{tag}></m:oMath></w:p>')
        return paper_reextract.Stem("x2", [{"text": "x2", "xml": xml}], [], {}, {})
    # A flattened x2 does not prove that a superscript is interchangeable with a subscript.
    assert not paper_reextract._layout_only("1", math_block("sSup"), math_block("sSub"))

    monkeypatch.setattr(batch_importer, "_extract_paper", question_import_duplicates__fake_extract(question_import_duplicates_PAPER_TEXT))
    question_import_duplicates__import_paper(
        tmp_path, question_import_duplicates_bank["db"], question_import_duplicates_bank["data_root"], name="a.docx", text=question_import_duplicates_PAPER_TEXT
    )
    source_id = question_import_duplicates__single_question_id(question_import_duplicates_bank["db"], "a")

    data_root = question_import_duplicates_bank["data_root"]
    db_path = question_import_duplicates_bank["db"]
    service = QuestionBankWriteService(db_path, data_root=data_root)
    # Windows 可能在文件写完后暂时占用上传目录。只重试发布，不重复导入。
    import os
    original_replace = os.replace
    interrupted = False

    def interrupt_first_upload(source, destination, *args, **kwargs):
        nonlocal interrupted
        if not interrupted and Path(source).name.startswith(".upload-"):
            interrupted = True
            raise PermissionError("synthetic upload directory in use")
        return original_replace(source, destination, *args, **kwargs)

    with monkeypatch.context() as occupied:
        occupied.setattr(os, "replace", interrupt_first_upload)
        upload = service.stage_upload(filename="b.docx", content=b"synthetic-paper-b")
    assert interrupted
    request = service.create_import_request(upload_id=upload.upload_id)
    staged_source = service.load_import_resource(request.request_id).source_path
    store = JobStore(tmp_path / "jobs.db")
    payload = {"request_id": request.request_id}
    import hashlib
    from question_bank.services.question_write_service import QuestionImportUploadNotFound
    resumed = b"TEST interrupted file"
    args = ("TEST.docx", len(resumed), hashlib.sha256(resumed).hexdigest())
    token = service.upload_part(*args, "", 0, b"")["token"]
    assert service.upload_part(*args, token, 0, resumed[:5])["offset"] == 5
    with pytest.raises(QuestionImportUploadNotFound):
        service.create_import_request(upload_id=token)
    reopened_upload = QuestionBankWriteService(db_path, data_root=data_root)
    assert reopened_upload.upload_part(*args, token, 0, b"")["offset"] == 5
    assert reopened_upload.upload_part(*args, token, 0, resumed[:5])["offset"] == 5
    reopened_upload.upload_part(*args, token, 5, resumed[5:])
    uploaded = service.create_import_request(upload_id=token)
    assert service.load_import_resource(uploaded.request_id).source_path.read_bytes() == resumed
    failed_job = store.create_job("question_import", payload)
    with monkeypatch.context() as failing:
        failing.setattr(batch_importer, "_extract_paper", Mock(side_effect=RuntimeError("synthetic import failure")))
        failed = run_question_import_job(
            context=JobContext(failed_job.id, "question_import", payload, store),
            question_bank_db_path=db_path, data_root=data_root, write_service=service,
        )
    assert failed["outcome"] == "failed"
    assert failed["retryable"] is True
    assert staged_source.read_bytes() == b"synthetic-paper-b"
    assert service.load_import_resource(request.request_id).source_path == staged_source

    for filename, text, needs_ocr, file_status in (
        ("TEST-scan.pdf", "", True, "needs_ocr"),
        ("TEST-cover.pdf", "Mathematics practice cover", False, "no_questions"),
    ):
        import fitz

        with fitz.open() as pdf:
            pdf.new_page().insert_text((36, 60), text or "TEST scan fixture")
            content = pdf.tobytes()
        pending_upload = service.stage_upload(filename=filename, content=content)
        pending_request = service.create_import_request(upload_id=pending_upload.upload_id)
        pending_payload = {"request_id": pending_request.request_id}
        pending_job = store.create_job("question_import", pending_payload)
        with monkeypatch.context() as extracting:
            extracting.setattr(batch_importer, "_extract_paper", lambda path, **_: ExtractedDocument(
                source_file=str(path), page_range="1", text=text,
                needs_ocr=needs_ocr, ocr_applied=needs_ocr,
            ))
            pending = run_question_import_job(
                context=JobContext(pending_job.id, "question_import", pending_payload, store),
                question_bank_db_path=db_path, data_root=data_root, write_service=service,
            )
        assert pending["outcome"] == "failed"
        assert pending["imported_papers"] == pending["question_count"] == 0
        assert pending["successful_question_ids"] == pending["duplicate_papers"] == []
        assert [item["status"] for item in pending["files"]] == [file_status]
        assert service.load_import_resource(pending_request.request_id).source_path.read_bytes() == content

    retry_job = store.create_job("question_import", payload)
    second = run_question_import_job(
        context=JobContext(retry_job.id, "question_import", payload, store),
        question_bank_db_path=db_path, data_root=data_root, write_service=service,
    )

    assert second["outcome"] == "complete"
    assert second["files"][0]["status"] == "imported"
    assert second["files"][0]["answer_match_count"] == 1
    assert second["files"][0]["questions_needing_review"] == 0
    assert second["exact_duplicate_count"] == 1
    assert second["exact_duplicates"] == [
        {
            "question_number": "1",
            "matched_question_id": source_id,
            "matched_paper_title": "a",
            "matched_question_number": "1",
        }
    ]
    assert not staged_source.exists()
    reopened_service = QuestionBankWriteService(db_path, data_root=data_root)
    resource = reopened_service.load_import_resource(request.request_id)
    assert resource.source_path.parent == data_root / "question_bank" / "raw_papers"
    assert resource.source_path.read_bytes() == b"synthetic-paper-b"
    assert resource.filename == "b.docx"
    assert reopened_service.create_import_request(upload_id=upload.upload_id) == request
    read_service = QuestionBankReadService(db_path, data_root=data_root)
    assert read_service.import_task_filename(request.request_id) == "b.docx"
    with connect(db_path) as conn:
        imported_source = conn.execute(
            "SELECT source_file FROM papers WHERE id = ?",
            (second["imported_paper_ids"][0],),
        ).fetchone()[0]
    assert (data_root / imported_source).read_bytes() == b"synthetic-paper-b"
    preview = read_service.get_question_for_preview(source_id)
    assert Path(preview["source_file"]).read_bytes() == b"content-of-a.docx"

    replay_job = store.create_job("question_import", payload)
    with monkeypatch.context() as replaying:
        extraction = Mock(side_effect=AssertionError("completed import must not extract again"))
        replaying.setattr(batch_importer, "_extract_paper", extraction)
        replay = run_question_import_job(
            context=JobContext(replay_job.id, "question_import", payload, store),
            question_bank_db_path=db_path, data_root=data_root, write_service=reopened_service,
        )
    assert replay["outcome"] == "complete"
    assert replay["imported_papers"] == 0
    assert replay["files"][0]["status"] == "duplicate"
    assert replay["imported_paper_ids"] == second["imported_paper_ids"]
    assert replay["successful_question_ids"] == second["successful_question_ids"] == [source_id]
    extraction.assert_not_called()

    # 教师确认异题时，即使自动查重会复用，另一场考试也有独立题目记录。
    from backend.config_workspace.sources import QuestionDecision
    from backend.jobs.config_generation import _intake_confirmed_duplicates

    separate_upload = service.stage_upload(filename="c.docx", content=b"synthetic-paper-c")
    separate_request = service.create_import_request(upload_id=separate_upload.upload_id)
    separate_payload = {
        "request_id": separate_request.request_id,
        "confirmed_duplicates": _intake_confirmed_duplicates([
            QuestionDecision(question_id="Q1", excluded=False, bank_match="different"),
        ]),
    }
    separate_job = store.create_job("question_import", separate_payload)
    separate = run_question_import_job(
        context=JobContext(separate_job.id, "question_import", separate_payload, store),
        question_bank_db_path=db_path, data_root=data_root, write_service=service,
    )
    assert separate["outcome"] == "complete"
    assert separate["exact_duplicates"] == []
    separate_id = question_import_duplicates__single_question_id(db_path, "c")
    assert separate_id != source_id and separate["successful_question_ids"] == [separate_id]

    # 校对只改当前试卷的这一处，同题来源、旧答案和原始附件仍可重新打开。
    from backend.api.schemas.question_bank import PaperProofChange
    from question_bank.services.paper_proof import StaleProof, original, proof, save_proof
    target = second["imported_paper_ids"][0]
    before = proof(service, target)
    item = before["questions"][0]
    change = PaperProofChange(action="edit", id=item["id"], number=item["number"],
        revision=before["revision"], stem="TEST 修订后的题面", answer="TEST 新答案")
    saved = save_proof(service, target, change)
    assert saved["questions"][0]["id"] != source_id
    assert proof(reopened_service, target)["questions"][0]["stem"] == "TEST 修订后的题面"
    assert proof(reopened_service, target)["questions"][0]["answer"] == "TEST 新答案"
    with pytest.raises(StaleProof):
        save_proof(service, target, change)
    with connect(db_path) as conn:
        assert conn.execute("SELECT question_text FROM questions WHERE id=?", (source_id,)).fetchone()[0] == item["stem"]
    assert (data_root / imported_source).read_bytes() == b"synthetic-paper-b"

    # 保留真实 PDF 定位与裁图，只替换可能调用模型的提取入口。
    for filename in ("missing-last-page.pdf", "joined-questions.pdf"):
        fixture = Path(__file__).parent / "fixtures" / "pdf_layout" / filename
        upload_pdf = service.stage_upload(filename="TEST 同名.pdf", content=fixture.read_bytes())
        request_pdf = service.create_import_request(upload_id=upload_pdf.upload_id)
        spec = {"request_id": request_pdf.request_id}
        job = store.create_job("question_import", spec)
        with monkeypatch.context() as pdf_extract:
            pdf_extract.setattr(batch_importer, "_extract_paper", lambda path, **_: ExtractedDocument(
                source_file=str(path), page_range="1", text=""))
            result = run_question_import_job(context=JobContext(job.id, "question_import", spec, store),
                question_bank_db_path=db_path, data_root=data_root, write_service=service)
        assert result["outcome"] == "complete" and result["imported_papers"] == 1
        pid = result["imported_paper_ids"][0]
        reopened = proof(reopened_service, pid)
        assert reopened["issues"] and reopened["questions"]
        assert original(reopened_service, pid, 1).startswith(b"\x89PNG")
        from question_bank.importers import mineru_parse
        from question_bank.services.paper_proof import reread_material
        from types import SimpleNamespace
        with monkeypatch.context() as local:
            import fitz
            def one_page(path):
                with fitz.open(path) as pdf:
                    assert len(pdf) == 1
                return object()
            local.setattr(mineru_parse, "_run_mineru", one_page)
            local.setattr(mineru_parse, "_collect_records", lambda _: [SimpleNamespace(kind="text", text="TEST 识别建议")])
            assert reread_material(service, None, pid, page=1, question=0, image=-1)["text"] == "TEST 识别建议"
            assert proof(reopened_service, pid) == reopened
        save_proof(service, pid, PaperProofChange(action="resolve", revision=reopened["revision"], issue=0))
        assert proof(reopened_service, pid)["issues"] == reopened["issues"][1:]

    # OCR 分节重新编号时不猜测独立答案归属。短算式和缺答案的题均可编辑。
    with monkeypatch.context() as scan:
        scan.setattr(batch_importer, "_extract_paper", lambda path, **_: ExtractedDocument(
            source_file=str(path), page_range="1", ocr_applied=True,
            text="一、计算题\n1. 2+3=\n二、填空题\n1. 5-3=____\n参考答案\n1. 5\n1. 2"))
        staged = service.stage_upload(filename="TEST-分节.pdf", content=b"TEST-ocr-sections")
        spec = {"request_id": service.create_import_request(upload_id=staged.upload_id).request_id}
        job = store.create_job("question_import", spec)
        result = run_question_import_job(context=JobContext(job.id, "question_import", spec, store),
            question_bank_db_path=db_path, data_root=data_root, write_service=service)
    pid = result["imported_paper_ids"][0]
    data = proof(service, pid)
    assert [q["number"] for q in data["questions"]] == ["1", "2"]
    assert all(not q["answer"] for q in data["questions"])
    assert len(data["issues"]) == 1 and "连续编号" in data["issues"][0]["message"]
    added = save_proof(service, pid, PaperProofChange(action="add", revision=data["revision"],
        new_number="3", stem="TEST-left TEST-right", answer="A"))
    qid = added["questions"][-1]["id"]
    split = save_proof(service, pid, PaperProofChange(action="split", revision=added["revision"],
        number="3", id=qid, new_number="4", stem="TEST-left", answer="A", second_stem="TEST-right", second_answer="B"))
    assert [q["stem"] for q in split["questions"][2:]] == ["TEST-left", "TEST-right"]
    save_proof(service, pid, PaperProofChange(action="merge", revision=split["revision"], number="3", id=qid))
    merged = proof(reopened_service, pid)["questions"]
    assert len(merged) == 3 and merged[-1]["stem"] == "TEST-left\nTEST-right" and merged[-1]["answer"] == "A\nB"
    import base64
    import io
    from PIL import Image

    for index, color in ((None, "red"), (0, "blue")):
        output = io.BytesIO()
        Image.new("RGB", (9, 7), color).save(output, format="PNG")
        save_proof(service, pid, PaperProofChange(action="picture", revision=proof(service, pid)["revision"],
            number="3", id=qid, image=index, picture=base64.b64encode(output.getvalue()).decode()))
    assert proof(reopened_service, pid)["questions"][-1]["images"] == 1
    asset = QuestionBankReadService(db_path, data_root=data_root).resolve_asset(qid, 0)
    with Image.open(asset.path) as image:
        assert image.convert("RGB").getpixel((0, 0)) == (0, 0, 255)
    final = proof(reopened_service, pid)
    with monkeypatch.context() as interrupt:
        interrupt.setattr("question_bank.services.paper_proof.write_notes", Mock(side_effect=OSError("TEST")))
        with pytest.raises(OSError):
            save_proof(service, pid, PaperProofChange(action="edit", revision=final["revision"],
                number="3", id=qid, stem="TEST-rollback", answer="INVALID"))
    assert proof(reopened_service, pid) == final

    # 超过 30 天未归档的上传副本由后台回收；上传说明与请求记录保留，
    # 之后的重试走既有的“未找到”路径而不是 500。
    import json
    import os
    import time

    from question_bank.services.question_write_service import (
        QuestionImportUploadNotFound,
    )

    uploads_root = data_root / "question_bank" / "import_staging" / "uploads"
    stale_upload = service.stage_upload(filename="stale.docx", content=b"stale-paper")
    stale_request = service.create_import_request(upload_id=stale_upload.upload_id)
    stale_dir = uploads_root / stale_upload.upload_id
    stale_source = stale_dir / "source.docx"
    old_stamp = time.time() - 31 * 24 * 60 * 60
    os.utime(stale_source, (old_stamp, old_stamp))
    fresh_upload = service.stage_upload(filename="fresh.docx", content=b"fresh-paper")
    fresh_source = uploads_root / fresh_upload.upload_id / "source.docx"
    recent_stamp = time.time() - 29 * 24 * 60 * 60
    os.utime(fresh_source, (recent_stamp, recent_stamp))

    recycled = service.recycle_stale_import_uploads()
    assert [item["upload_id"] for item in recycled] == [stale_upload.upload_id]
    assert recycled[0]["freed_bytes"] == len(b"stale-paper")
    assert not stale_source.exists()
    stale_manifest = json.loads((stale_dir / "upload.json").read_text(encoding="utf-8"))
    assert stale_manifest["upload_id"] == stale_upload.upload_id
    assert stale_manifest["payload_recycled_at"]
    assert (stale_dir.parent.parent / "requests" / f"{stale_request.request_id}.json").exists()
    assert fresh_source.read_bytes() == b"fresh-paper"
    assert "payload_recycled_at" not in json.loads(
        (uploads_root / fresh_upload.upload_id / "upload.json").read_text(encoding="utf-8")
    )
    # 已归档上传不含待回收副本，说明保持原样。
    archived_manifest = json.loads(
        (uploads_root / upload.upload_id / "upload.json").read_text(encoding="utf-8")
    )
    assert archived_manifest["archived_source"]
    assert "payload_recycled_at" not in archived_manifest

    with pytest.raises(QuestionImportUploadNotFound):
        service.load_import_resource(stale_request.request_id)
    recycle_retry_job = store.create_job(
        "question_import", {"request_id": stale_request.request_id}
    )
    with pytest.raises(ValueError, match="question import request is unavailable"):
        run_question_import_job(
            context=JobContext(
                recycle_retry_job.id,
                "question_import",
                {"request_id": stale_request.request_id},
                store,
            ),
            question_bank_db_path=db_path,
            data_root=data_root,
            write_service=service,
        )




