import assert from "node:assert/strict";
import test from "node:test";


async function verifyDraftSaveLifecycle() {
  const { createRequire } = await import("node:module");
  const { fileURLToPath } = await import("node:url");
  const packagePath = fileURLToPath(new URL("../../frontend/package.json", import.meta.url));
  const { createJiti } = createRequire(packagePath)("jiti");
  const jiti = createJiti(packagePath, { fsCache: false, moduleCache: true });
  const originalFetch = globalThis.fetch;
  const region = { region_uuid: "test-q1", page: "front", region_order: 1,
    x: 40, y: 100, w: 400, h: 180, mapped_question_id: "Q1", mapping_status: "manual",
    is_confirmed: false, multi_region_confirmed: false };
  const template = { session_id: 7, template_id: 1, template_fingerprint: "test-template",
    first_page_role: "front", is_confirmed: false, regions_snapshot_pending: false,
    pages: { front: { url: "/api/sessions/7/template/pages/front", width: 2000, height: 1400 },
      back: { url: "/api/sessions/7/template/pages/back", width: 2000, height: 1400 } } };
  let draft = { status: "compatible", revision: 1, regions: [region] };
  let formal = [];
  let templateReady = false;
  let snapshotPending = false;
  let snapshotExpired = false;
  let expiredQuestion = false;
  let failNext = true;
  let holdNext = false;
  let release;
  let commits = 0;
  let workspaceReads = 0;
  const writes = [];
  const confirmationRevisions = [];
  const obsoleteBinding = { code: "unknown_question_id", message: "当前评分依据没有题号 Q2，请重新绑定该题框。",
    question_id: "Q2", region_uuid: "test-q2" };
  const issuesFor = (regions) => expiredQuestion && regions.some(item => item.mapped_question_id === "Q2")
    ? [obsoleteBinding] : [];
  const response = (body, status = 200) => new Response(JSON.stringify(body), {
    status, headers: { "content-type": "application/json" },
  });
  const conflict = (code, request) => {
    const requestId = new Headers(request.headers).get("x-request-id");
    return new Response(JSON.stringify({error: { code, message: code, details: {}, request_id: requestId }}), {
      status: 409, headers: { "content-type": "application/json", "x-request-id": requestId },
    });
  };
  const save = (body) => {
    assert.equal(body.expected_revision, draft.revision);
    draft = { status: "compatible", revision: body.revision, regions: structuredClone(body.regions) };
    return response({ status: "compatible", session_id: 7, template_id: 1,
      template_fingerprint: "test-template", draft: { revision: draft.revision, regions: draft.regions },
      reason: null, issues: issuesFor(draft.regions) });
  };
  globalThis.fetch = async (path, request) => {
    if (path.endsWith("/readiness")) return response({ session_id: 7, scoring_configured: true,
      template_present: true, template_ready: templateReady });
    if (path.endsWith("/workspace")) {
      workspaceReads += 1;
      return response({ session_id: 7,
        template: { ...template, is_confirmed: templateReady || snapshotPending,
          regions_snapshot_pending: snapshotPending }, formal_regions: formal,
        draft: { ...draft, needs_template_check: false },
        automatic_candidates: expiredQuestion ? ["Q1"] : ["Q1", "Q2"], manual_question_options: [],
        issues: issuesFor(draft.regions), template_ready: templateReady });
    }
    if (path.endsWith("/draft") && request.method === "PUT") {
      const body = JSON.parse(request.body);
      writes.push(body);
      if (snapshotPending) return conflict("region_snapshot_pending", request);
      if (failNext) { failNext = false; throw new TypeError("synthetic offline"); }
      if (holdNext) { holdNext = false; return new Promise(done => { release = () => done(save(body)); }); }
      return save(body);
    }
    if (path.endsWith("/snapshot/retry")) {
      assert.equal(snapshotExpired, true);
      return response({ committed: false, snapshot_pending: false, error: null, issues: [], region_count: 0 });
    }
    if (path.endsWith("/commit")) {
      const body = JSON.parse(request.body);
      confirmationRevisions.push(body.expected_draft_revision);
      if (body.expected_draft_revision !== draft.revision) return conflict("region_draft_revision_conflict", request);
      commits += 1;
      formal = body.regions;
      templateReady = true;
      draft = { status: "missing", revision: 0, regions: [] };
      return response({ committed: true, snapshot_pending: false, error: null, issues: [], region_count: formal.length });
    }
    throw new Error(`Unexpected request ${path}`);
  };
  let store;
  try {
    const { createPinia } = jiti("pinia");
    const { useTemplateRegionStore } = await jiti.import(fileURLToPath(new URL("../../frontend/src/stores/template-regions.ts", import.meta.url)));
    store = useTemplateRegionStore(createPinia());
    await store.load(7);
    store.continueDraft();
    const manual = { ...region, region_uuid: "test-q2", region_order: 2, mapped_question_id: "Q2", y: 400 };
    store.updateEditor({ revision: 2, regions: [region, manual] });
    await store.flushDraft();
    assert.equal(store.saveState, "error");
    assert.ok(store.errorMessage);
    await store.flushDraft();
    assert.equal(store.saveState, "saved");
    assert.equal(store.errorMessage, "");
    assert.deepEqual(draft.regions.map(item => item.mapped_question_id), ["Q1", "Q2"]);
    holdNext = true;
    store.updateEditor({ revision: 3, regions: [region, { ...manual, y: 410 }] });
    const saving = store.flushDraft();
    const completing = store.commit();
    await new Promise(done => setTimeout(done, 10));
    assert.equal(commits, 0);
    store.updateEditor({ revision: 4, regions: [region, { ...manual, y: 420 }] });
    release();
    await Promise.all([saving, completing]);
    assert.equal(commits, 1);
    assert.deepEqual(writes.map(item => item.expected_revision), [1, 1, 2, 3]);
    assert.equal(formal.find(item => item.mapped_question_id === "Q2").y, 420);
    assert.deepEqual(confirmationRevisions, [4]);
    assert.equal(store.readOnly, true);
    assert.equal(store.errorMessage, "");

    await store.startEditingConfirmed();
    assert.equal(store.saveState, "saved");
    const newerRegions = [region, { ...manual, x: 81 }];
    draft = { status: "compatible", revision: 2, regions: newerRegions };
    assert.equal(await store.commit(), null);
    assert.equal(store.saveState, "conflict");
    assert.deepEqual(confirmationRevisions, [4, 1]);
    assert.equal(commits, 1);
    assert.deepEqual(draft.regions, newerRegions);
    await store.load(7);
    store.continueDraft();
    assert.equal(store.editorState.regions[1].x, 81);

    snapshotPending = true;
    templateReady = false;
    store.updateEditor({ revision: 3, regions: [region, { ...manual, x: 120 }] });
    await store.flushDraft();
    assert.equal(store.snapshotPending, true);
    assert.equal(store.hasUnsavedEdits, true);
    snapshotPending = false;
    snapshotExpired = true;
    expiredQuestion = true;
    const readsBeforeRetry = workspaceReads;
    assert.equal(await store.retrySnapshot(), false);
    assert.equal(workspaceReads, readsBeforeRetry + 1);
    assert.equal(store.snapshotPending, false);
    assert.equal(store.readOnly, false);
    assert.equal(store.saveState, "saved");
    assert.equal(store.hasUnsavedEdits, false);
    assert.equal(store.hasBindingIssues, true);
    assert.deepEqual(store.workspace.issues, [obsoleteBinding]);
    assert.equal(draft.revision, 3);
    assert.equal(draft.regions[1].x, 120);
    assert.equal(formal[1].y, 420);
    assert.equal(commits, 1);
  } finally {
    store?.$dispose();
    globalThis.fetch = originalFetch;
  }
}

test("draft saves preserve edits through retry and completion", verifyDraftSaveLifecycle);
