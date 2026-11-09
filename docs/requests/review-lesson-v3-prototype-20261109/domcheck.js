/* DOM-level verification for the v3 prototype (no screenshots needed).
 * Dumps stage titles, forbidden strings, image/math load stats per card.
 */
const path = require("path");
const { chromium } = require(path.resolve(
  "D:/AI阅卷系统_工作机版_v1.5.0/frontend/node_modules/playwright"));

const BASE = process.argv[2] || "http://127.0.0.1:4318";
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

const FORBIDDEN = ["整理错因", "判定反例", "预测", "人失分", "作答为",
  "与标准答案一致", "下一步做什么", "未关联题库"];

async function inspectCard(page, cid, mode) {
  await page.evaluate((id) => window.__lesson.show("c:" + id), cid);
  await sleep(400);
  await page.evaluate(() => window.__lesson.revealAll());
  await sleep(600);
  return page.evaluate((forbidden) => {
    const stages = [...document.querySelectorAll(".lp-reveal .lp-stage")]
      .filter((s) => s.classList.contains("lp-on"));
    const titles = stages.map((s) => {
      const t = s.querySelector(".lp-stage-title");
      return t ? t.textContent.trim().slice(0, 40) : "(no title)";
    });
    const text = document.querySelector(".lp-reveal").innerText || "";
    const hits = forbidden.filter((f) => text.includes(f));
    const imgs = [...document.querySelectorAll(".lp-reveal img, .lp-stem img")];
    const imgStats = imgs.map((i) => ({
      cls: i.className, ok: i.complete && i.naturalWidth > 0,
      w: i.naturalWidth, src: (i.getAttribute("src") || "").slice(0, 60),
    }));
    const badImgs = imgStats.filter((i) => !i.ok);
    const qm = document.querySelectorAll(".lp-reveal .qm, .lp-stem .qm").length;
    const katex = document.querySelectorAll(".lp-reveal .katex, .lp-stem .katex").length;
    const figCount = document.querySelectorAll(".lp-fig").length;
    const ansFigCount = document.querySelectorAll(".ans-fig").length;
    const strip = (document.querySelector(".lp-strip") || {}).innerText || "";
    const prog = (document.querySelector(".lp-progress") || {}).textContent || "";
    return { titles, hits, imgTotal: imgs.length, badImgs,
      qm, katex, figCount, ansFigCount, strip, prog: prog.trim() };
  }, FORBIDDEN);
}

async function main() {
  const browser = await chromium.launch();
  const page = await browser.newPage({ viewport: { width: 1600, height: 900 } });
  const jobs = [
    ["after", 11, ["Q15", "Q20"]],
    ["before", 11, ["Q15", "Q20"]],
    ["after", 8, ["Q15", "Q18", "Q20"]],
    ["before", 8, ["Q15", "Q18", "Q20"]],
    ["after", 5, ["Q14", "Q17"]],
    ["before", 5, ["Q14", "Q17"]],
  ];
  for (const [mode, sid, cards] of jobs) {
    await page.goto(`${BASE}/${mode}?session=${sid}`,
      { waitUntil: "domcontentloaded", timeout: 120000 });
    await page.waitForSelector(".lp-screen", { timeout: 60000 });
    await sleep(800);
    // block screen summary
    const block = await page.evaluate(() => {
      const rows = [...document.querySelectorAll(".lp-block-card")].map((r) =>
        r.innerText.replace(/\s+/g, " ").trim());
      const total = (document.querySelector(".lp-block-total") || {}).innerText || "";
      return { rows, total: total.trim() };
    });
    console.log(`\n### ${mode} s${sid} BLOCK rows=${block.rows.length} total="${block.total}"`);
    block.rows.forEach((r) => console.log("   ", r));
    for (const cid of cards) {
      const r = await inspectCard(page, cid, mode);
      console.log(`\n### ${mode} s${sid} ${cid} prog="${r.prog}" strip="${r.strip.replace(/\s+/g, " ").slice(0, 120)}"`);
      console.log("   titles:", JSON.stringify(r.titles));
      console.log(`   imgs=${r.imgTotal} bad=${r.badImgs.length} qm=${r.qm} katex=${r.katex} figs=${r.figCount} ansFigs=${r.ansFigCount}`);
      if (r.badImgs.length) console.log("   BAD:", JSON.stringify(r.badImgs));
      if (r.hits.length) console.log("   FORBIDDEN:", r.hits.join(","));
    }
  }
  await browser.close();
}
main().catch((e) => { console.error(e); process.exit(1); });
