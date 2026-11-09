/* Count .qm math spans that KaTeX failed to render (no .katex inside),
 * across every card screen of the given sessions/modes. */
const path = require("path");
const { chromium } = require(path.resolve(
  "D:/AI阅卷系统_工作机版_v1.5.0/frontend/node_modules/playwright"));

const BASE = process.argv[2] || "http://127.0.0.1:4318";
const SESSIONS = (process.argv[3] || "11,8").split(",");
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

async function main() {
  const browser = await chromium.launch();
  const page = await browser.newPage({ viewport: { width: 1600, height: 900 } });
  for (const sid of SESSIONS) {
    for (const mode of ["before", "after"]) {
      await page.goto(`${BASE}/${mode}?session=${sid}`,
        { waitUntil: "domcontentloaded", timeout: 120000 });
      await page.waitForSelector(".lp-screen", { timeout: 60000 });
      await sleep(500);
      const ids = await page.evaluate(() =>
        window.__lesson.screens().filter((s) => s.type === "card").map((s) => s.id));
      let qmTotal = 0, badTotal = 0, errTotal = 0, badSamples = [];
      for (const id of ids) {
        await page.evaluate((scr) => window.__lesson.show(scr), id);
        await sleep(200);
        await page.evaluate(() => window.__lesson.revealAll());
        await sleep(150);
        const r = await page.evaluate(() => {
          const qms = [...document.querySelectorAll(
            ".lp-reveal .qm[data-latex], .lp-stem .qm[data-latex]")];
          const bad = qms.filter((q) => !q.querySelector(".katex"))
            .map((q) => (q.dataset.latex || "").slice(0, 60));
          // KaTeX throwOnError:false still emits .katex markup but marks
          // failures with .katex-error showing the raw source.
          const errs = qms.filter((q) => q.querySelector(".katex-error"))
            .map((q) => (q.dataset.latex || "").slice(0, 60));
          return { total: qms.length, bad, errs };
        });
        qmTotal += r.total; badTotal += r.bad.length; errTotal += r.errs.length;
        if (r.errs.length && badSamples.length < 6)
          badSamples.push(`${id}: ${r.errs.join(" | ")}`);
      }
      console.log(`${mode} s${sid}: qm=${qmTotal} no-katex=${badTotal} katex-errors=${errTotal}`);
      badSamples.forEach((s) => console.log("   ", s));
    }
  }
  await browser.close();
}
main().catch((e) => { console.error(e); process.exit(1); });
