/* Playwright audit for the v3 prototype: screenshots + progress counts.
 * Usage: node shots.js <baseUrl> <outDir> [session ...]
 */
const path = require("path");
const fs = require("fs");
const { chromium } = require(path.resolve(
  "D:/AI阅卷系统_工作机版_v1.5.0/frontend/node_modules/playwright"));

const BASE = process.argv[2] || "http://127.0.0.1:4318";
const OUT = process.argv[3];
const SESSIONS = (process.argv[4] || "11,8").split(",").map(Number);
const COUNTS = JSON.parse(fs.readFileSync(
  path.join(OUT, "stage_counts.json"), "utf8"));

// cards to capture per session: [cid, label-for-file]
const WANT = {
  11: { after: ["Q15", "Q20"], before: ["Q15", "Q20"] },
  8: { after: ["Q15", "Q18", "Q20"], before: ["Q15", "Q18", "Q20"] },
  5: { after: ["Q14", "Q17"], before: ["Q14", "Q17"] },
};

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

async function shot(page, name) {
  await page.screenshot({ path: path.join(OUT, name + ".png") });
  console.log("shot", name);
}

async function progressOf(page) {
  return (await page.textContent(".lp-progress").catch(() => "")) || "";
}

async function cardFlow(page, cid, tag) {
  // jump to card screen
  await page.evaluate((id) => {
    if (window.__lesson && window.__lesson.show) window.__lesson.show(id);
    else {
      // fallback: advance screens until strip matches
      const t = "第 " + id.slice(2) + " ";
    }
  }, "c:" + cid);
  await sleep(500);
  await shot(page, `${tag}-${cid}-start`);
  // a couple of reveal points
  for (let i = 0; i < 3; i++) {
    await page.keyboard.press("ArrowRight");
    await sleep(280);
  }
  await shot(page, `${tag}-${cid}-mid`);
  await page.evaluate(() => window.__lesson && window.__lesson.revealAll());
  await sleep(500);
  await shot(page, `${tag}-${cid}-full`);
  const prog = await progressOf(page);
  console.log(`${tag} ${cid} progress:`, prog.trim());
  return prog.trim();
}

async function main() {
  fs.mkdirSync(OUT, { recursive: true });
  const browser = await chromium.launch();
  const page = await browser.newPage({ viewport: { width: 1600, height: 900 } });
  const mismatches = [];
  for (const sid of SESSIONS) {
    const want = WANT[sid] || { after: [], before: [] };
    for (const mode of ["before", "after"]) {
      const url = `${BASE}/${mode}?session=${sid}`;
      await page.goto(url, { waitUntil: "domcontentloaded", timeout: 120000 });
      await page.waitForSelector(".lp-screen", { timeout: 60000 });
      await sleep(600);
      await shot(page, `${mode}-s${sid}-block`);
      const expected = (COUNTS[String(sid)] || {})[mode] || {};
      for (const cid of want[mode] || []) {
        if (!expected[cid]) { console.log(`skip ${mode} ${cid}: not in deck`); continue; }
        const prog = await cardFlow(page, cid, `${mode}-s${sid}`);
        const m = prog.match(/(\d+)\s*\/\s*(\d+)/);
        if (m && parseInt(m[2], 10) !== expected[cid]) {
          mismatches.push(`${mode} s${sid} ${cid}: player=${m[2]} index=${expected[cid]}`);
        }
      }
    }
  }
  console.log("MISMATCHES:", mismatches.length ? mismatches.join(" | ") : "none");
  await browser.close();
}

main().catch((e) => { console.error(e); process.exit(1); });
