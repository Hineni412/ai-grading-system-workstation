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
  let failNext = true;
  let holdNext = false;
  let release;
  let commits = 0;
  const writes = [];
  const response = (body, status = 200) => new Response(JSON.stringify(body), {
    status, headers: { "content-type": "application/json" },
  });
  const save = (body) => {
    assert.equal(body.expected_revision, draft.revision);
    draft = { status: "compatible", revision: body.revision, regions: structuredClone(body.regions) };
    return response({ status: "compatible", session_id: 7, template_id: 1,
      template_fingerprint: "test-template", draft: { revision: draft.revision, regions: draft.regions }, reason: null });
  };
  globalThis.fetch = async (path, request) => {
    if (path.endsWith("/readiness")) return response({ session_id: 7, scoring_configured: true,
      template_present: true, template_ready: formal.length > 0 });
    if (path.endsWith("/workspace")) return response({ session_id: 7,
      template: { ...template, is_confirmed: formal.length > 0 }, formal_regions: formal, draft,
      automatic_candidates: ["Q1", "Q2"], manual_question_options: [], issues: [], template_ready: formal.length > 0 });
    if (path.endsWith("/draft") && request.method === "PUT") {
      const body = JSON.parse(request.body);
      writes.push(body);
      if (failNext) { failNext = false; throw new TypeError("synthetic offline"); }
      if (holdNext) { holdNext = false; return new Promise(done => { release = () => done(save(body)); }); }
      return save(body);
    }
    if (path.endsWith("/commit")) {
      commits += 1;
      formal = JSON.parse(request.body).regions;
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
    assert.equal(store.readOnly, true);
    assert.equal(store.errorMessage, "");
  } finally {
    store?.$dispose();
    globalThis.fetch = originalFetch;
  }
}

test("draft saves preserve edits through retry and completion", verifyDraftSaveLifecycle);
