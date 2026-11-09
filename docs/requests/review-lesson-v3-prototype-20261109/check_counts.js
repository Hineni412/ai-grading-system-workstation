/* Verify every card's final progress equals the dumped stage counts. */
const path = require("path");
const fs = require("fs");
const { chromium } = require(path.resolve(
  "D:/AI阅卷系统_工作机版_v1.5.0/frontend/node_modules/playwright"));

const BASE = process.argv[2] || "http://127.0.0.1:4318";
const OUT = process.argv[3];
const SESSIONS = (process.argv[4] || "11,8").split(",");
const COUNTS = JSON.parse(fs.readFileSync(
  path.join(OUT, "stage_counts.json"), "utf8"));
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

async function main() {
  const browser = await chromium.launch();
  const page = await browser.newPage({ viewport: { width: 1600, height: 900 } });
  const bad = [];
  for (const sid of SESSIONS) {
    for (const mode of ["before", "after"]) {
      await page.goto(`${BASE}/${mode}?session=${sid}`,
        { waitUntil: "domcontentloaded", timeout: 120000 });
      await page.waitForSelector(".lp-screen", { timeout: 60000 });
      await sleep(500);
      const ids = await page.evaluate(() =>
        window.__lesson.screens().filter((s) => s.type === "card").map((s) => s.id));
      for (const id of ids) {
        const cid = id.slice(2);
        await page.evaluate((scr) => window.__lesson.show(scr), id);
        await sleep(250);
        await page.evaluate(() => window.__lesson.revealAll());
        await sleep(200);
        const prog = (await page.textContent(".lp-progress") || "").trim();
        const m = prog.match(/(\d+)\s*\/\s*(\d+)/);
        const expected = ((COUNTS[sid] || {})[mode] || {})[cid];
        const got = m ? parseInt(m[2], 10) : null;
        const ok = expected != null && got === expected;
        console.log(`${mode} s${sid} ${cid}: player=${prog} index=${expected} ${ok ? "OK" : "MISMATCH"}`);
        if (!ok) bad.push(`${mode} s${sid} ${cid} player=${prog} index=${expected}`);
      }
    }
  }
  console.log("TOTAL MISMATCHES:", bad.length ? bad.join(" | ") : "none");
  await browser.close();
}
main().catch((e) => { console.error(e); process.exit(1); });
